#!/usr/bin/env bash
set -euo pipefail
umask 077

stage=${1:?Path to staged RoadVision web release}
domain=roadvision-ai.rexcorp.space
authelia=/etc/authelia/configuration.yml
available=/etc/nginx/sites-available/$domain.conf
enabled=/etc/nginx/sites-enabled/$domain.conf
token_conf=/etc/nginx/roadvision-ai-operator-auth.conf
web=/var/www/roadvision-ai
test -f "$stage/web.tar.gz"
test -f "$stage/$domain.conf"
test -r /etc/roadvision/runtime.env
tar -tzf "$stage/web.tar.gz" | grep -Fx './index.html' >/dev/null
if test -L "$enabled" && test "$(readlink "$enabled")" != "$available"; then
    echo 'Unexpected existing RoadVision web vhost' >&2
    exit 1
fi

install -d -m 0700 /root/backups
backup=$(mktemp -d /root/backups/roadvision-web.XXXXXX)
cp -a "$authelia" "$backup/configuration.yml"
for path in "$available" "$enabled" "$token_conf" "$web/current"; do
    if test -e "$path" || test -L "$path"; then
        cp -a "$path" "$backup/$(basename "${path%/*}")-$(basename "$path")"
    fi
done

python3 - "$authelia" "$backup/candidate.yml" <<'PY'
import re
import sys
from pathlib import Path

source = Path(sys.argv[1]).read_text(encoding="utf-8")
match = re.search(r"^access_control:\n(?:(?:[ \t].*|#[^\n]*|)\n)*?^  rules:\n", source, re.MULTILINE)
if not match:
    raise SystemExit("Cannot locate existing Authelia rule list")
item = re.search(r"^([ \t]+)-\s", source[match.end():], re.MULTILINE)
if not item:
    raise SystemExit("Cannot determine the indentation of the Authelia rule list")
rules = "".join(item.group(1) + line + "\n" for line in (
    "# RoadVision AI operator site",
    "- domain: roadvision-ai.rexcorp.space",
    "  subject: 'user:rexadmin'",
    "  policy: two_factor",
    "- domain: roadvision-ai.rexcorp.space",
    "  policy: deny",
))
if rules not in source:
    if "roadvision-ai.rexcorp.space" in source:
        raise SystemExit("RoadVision policy exists with a different configuration")
    source = source[:match.end()] + rules + source[match.end():]
Path(sys.argv[2]).write_text(source, encoding="utf-8")
PY
(
    set -a
    . /etc/authelia/secrets.env
    set +a
    /usr/bin/authelia config validate --config "$backup/candidate.yml"
) > "$backup/validation.log" 2>&1 || {
    echo "Authelia rejected the candidate. Validation log: $backup/validation.log" >&2
    exit 1
}

operator_key=$(sed -n 's/^ROADVISION_DEVICE_TOKEN=//p' /etc/roadvision/runtime.env)
if [[ ! $operator_key =~ ^[[:xdigit:]]{64}$ ]]; then
    echo 'Unexpected RoadVision operator key format' >&2
    exit 1
fi
install -d -m 0755 "$web" "$web/releases"
release=$(mktemp -d "$web/releases/release.XXXXXX")
tar -xzf "$stage/web.tar.gz" --no-same-owner --no-same-permissions -C "$release"
chmod -R a+rX "$release"

authelia_changed=0
nginx_reloaded=0
rollback() {
    status=$?
    trap - EXIT
    if (( status == 0 )); then return; fi
    for path in "$available" "$enabled" "$token_conf" "$web/current"; do
        prior="$backup/$(basename "${path%/*}")-$(basename "$path")"
        if test -e "$prior" || test -L "$prior"; then
            cp -aT --remove-destination "$prior" "$path"
        elif test -f "$path" || test -L "$path"; then
            unlink "$path"
        fi
    done
    if (( authelia_changed == 1 )); then
        cp -a "$backup/configuration.yml" "$authelia"
        systemctl restart authelia.service
    fi
    if (( nginx_reloaded == 1 )); then
        nginx -t && systemctl reload nginx
    fi
    echo "Rolled back the RoadVision web changes. Backup: $backup" >&2
    exit "$status"
}
trap rollback EXIT

printf 'proxy_set_header Authorization "Bearer %s";\n' "$operator_key" > "$token_conf"
chmod 0600 "$token_conf"
unset operator_key
install -m 0644 "$stage/$domain.conf" "$available"
if ! test -L "$enabled"; then ln -s "$available" "$enabled"; fi
nginx -t

if ! cmp -s "$authelia" "$backup/candidate.yml"; then
    authelia_changed=1
    install -o root -g authelia -m 0640 "$backup/candidate.yml" "$authelia"
    systemctl restart authelia.service
fi
curl --noproxy '*' --retry 5 --retry-connrefused --max-time 3 -fsS http://127.0.0.1:9091/api/health >/dev/null

link="$web/.current-${release##*.}"
ln -s "$release" "$link"
mv -Tf "$link" "$web/current"
nginx_reloaded=1
systemctl reload nginx
for attempt in {1..12}; do
    code=$(curl -sS --noproxy '*' --max-time 4 --resolve "$domain:443:127.0.0.1" -o /dev/null -w '%{http_code}' "https://$domain/cabinet/")
    api_code=$(curl -sS --noproxy '*' --max-time 4 --resolve "$domain:443:127.0.0.1" -o "$backup/api-probe.json" -w '%{http_code}' "https://$domain/api/v1/trips")
    if test "$api_code" = 200; then
        echo 'Anonymous API protected-route check unexpectedly succeeded' >&2
        exit 1
    fi
    if test "$code" = 302 && test "$api_code" = 401; then break; fi
    sleep 1
done
echo "Origin probe: page $code, anonymous trips $api_code"
test "$code" = 302
test "$api_code" = 401
grep -Fq 'rex_id_required' "$backup/api-probe.json"
echo "RoadVision cabinet responds on https://$domain/cabinet/ (page $code, anonymous trips $api_code). Backup: $backup"
