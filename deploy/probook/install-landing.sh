#!/usr/bin/env bash
set -euo pipefail
umask 022

stage=${1:?Path to staged RoadVision landing release}
domain=roadvision-ai.rexcorp.space
vhost=/etc/nginx/sites-available/$domain.conf
candidate=$stage/$domain.conf
web=/var/www/roadvision-ai-public
expected_config=${2:?SHA-256 of the current production vhost}
test "$(sha256sum "$vhost" | cut -d' ' -f1)" = "$expected_config"

install -d -m 0755 "$web/releases"
release=$(mktemp -d "$web/releases/release.XXXXXX")
install -d -m 0755 "$release/landing"
tar -xzf "$stage/landing.tar.gz" --no-same-owner --no-same-permissions -C "$release/landing"
test -s "$release/landing/index.html"
test -s "$release/landing/demo.js"
chmod 0755 "$release"
chmod -R a+rX "$release/landing"

prior=$(readlink "$web/current" || true)
backup=$(mktemp -d /root/backups/roadvision-landing.XXXXXX)
cp -a "$vhost" "$backup/vhost.conf"
changed=0
switched=0
nginx_reloaded=0
link=$web/.current-${release##*.}

rollback() {
    status=$?
    trap - EXIT
    if (( status == 0 )); then return; fi
    if (( switched )); then
        if [[ -n "$prior" ]]; then
            ln -s "$prior" "$link"
            mv -Tf "$link" "$web/current"
        else
            unlink "$web/current"
        fi
    fi
    if (( changed )); then cp -a "$backup/vhost.conf" "$vhost"; fi
    if (( nginx_reloaded )); then nginx -t && systemctl reload nginx; fi
    echo "Landing rollback. Backup: $backup" >&2
    exit "$status"
}
trap rollback EXIT

if ! cmp -s "$candidate" "$vhost"; then
    changed=1
    install -m 0644 "$candidate" "$vhost"
    nginx -t
fi
ln -s "$release" "$link"
mv -Tf "$link" "$web/current"
switched=1
if (( changed )); then
    nginx_reloaded=1
    systemctl reload nginx
fi

probe() {
    curl --noproxy '*' --max-time 5 --resolve "$domain:443:127.0.0.1" -sS "$@"
}
status_at() { probe -o /dev/null -w '%{http_code}' "https://$domain$1"; }
for attempt in {1..10}; do
    if [[ $(status_at /) == 200 ]]; then break; fi
    sleep 1
done
probe -f "https://$domain/" -o "$backup/landing.html"
cmp "$backup/landing.html" "$release/landing/index.html"
test "$(status_at /landing/)" = 308
test "$(status_at /landing/demo.js)" = 200
test "$(status_at /landing/missing-file)" = 404
test "$(status_at /cabinet/)" = 302
probe -D - -o /dev/null "https://$domain/cabinet/" | tr -d '\r' | grep -Ei '^location: https://id\.rexcorp\.space/rexid/\?.*%2Fcabinet%2F' >/dev/null
probe -D - -o /dev/null "https://$domain/?view=surveys&source=test" | tr -d '\r' | grep -Fxi "location: https://$domain/cabinet/?view=surveys&source=test" >/dev/null
test "$(status_at /api/v1/trips)" = 401
echo "Landing deployed. Release: $release. Backup: $backup"
