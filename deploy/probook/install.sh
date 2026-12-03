#!/usr/bin/env bash
set -euo pipefail
umask 077

stage=${1:?Path to staged RoadVision release}
home=/opt/roadvision
data=/var/lib/roadvision
conf=/etc/roadvision
test -f "$stage/application.tar.gz"
tar -tzf "$stage/application.tar.gz" | grep -Fx 'contracts/archive-v1.schema.json' >/dev/null
test -f "$stage/model.onnx"
test -f /usr/share/postgresql/18/extension/postgis.control
if { test -e "$home" || id roadvision >/dev/null 2>&1; } && ! test -f "$conf/managed"; then
    echo 'RoadVision path or user exists without the deployment marker' >&2
    exit 1
fi

if ! id roadvision >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "$data" --shell /usr/sbin/nologin roadvision
fi
install -d -m 0755 "$home" "$home/app"
install -d -m 0700 "$conf"
install -d -o roadvision -g roadvision -m 0700 "$data"
touch "$conf/managed"

if ! runuser -u postgres -- psql -Atqc "SELECT 1 FROM pg_roles WHERE rolname='roadvision'" | grep -qx 1; then
    runuser -u postgres -- createuser roadvision
fi
if runuser -u postgres -- psql -Atqc "SELECT 1 FROM pg_database WHERE datname='roadvision'" | grep -qx 1; then
    install -d -m 0700 "$conf/backups"
    backup="$conf/backups/roadvision-$(date -u +%Y%m%dT%H%M%SZ).dump"
    runuser -u postgres -- pg_dump -Fc roadvision > "$backup"
    pg_restore -l "$backup" >/dev/null
else
    runuser -u postgres -- createdb -O roadvision roadvision
fi
runuser -u postgres -- psql -q -v ON_ERROR_STOP=1 -d roadvision -c 'CREATE EXTENSION IF NOT EXISTS postgis'

tar -xzf "$stage/application.tar.gz" --no-same-owner --no-same-permissions -C "$home/app"
chmod -R a+rX "$home/app"
install -m 0644 "$stage/model.onnx" "$home/model.onnx"
echo '2542dea76ebab22d337c47a4d9f7993a391f666a227129e78c8617115f7126fe  /opt/roadvision/model.onnx' | sha256sum -c -
if ! test -x "$home/venv/bin/python"; then
    /usr/local/bin/uv venv --python /usr/bin/python3.14 "$home/venv"
fi
UV_HTTP_TIMEOUT=120 /usr/local/bin/uv pip install --only-binary=:all: --python "$home/venv/bin/python" -r "$home/app/requirements.txt"
chmod -R a+rX "$home/venv"

if ! test -f "$conf/runtime.env"; then
    {
        printf 'ROADVISION_DATABASE_URL=postgresql+psycopg:///roadvision\n'
        printf 'ROADVISION_STORAGE_DIR=%s/storage\n' "$data"
        printf 'ROADVISION_DEVICE_TOKEN=%s\n' "$(openssl rand -hex 32)"
    } > "$conf/runtime.env"
fi
printf 'ROADVISION_PORT=18280\nROADVISION_UPLOAD_ONLY=1\n' > "$conf/intake.env"
printf 'ROADVISION_PORT=18281\nROADVISION_UPLOAD_ONLY=0\n' > "$conf/operator.env"

cd "$home/app"
runuser -u roadvision -- env ROADVISION_DATABASE_URL=postgresql+psycopg:///roadvision \
    "$home/venv/bin/python" -m alembic upgrade head

install -m 0644 "$stage/roadvision-api@.service" "$stage/roadvision-worker.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable roadvision-api@intake.service roadvision-api@operator.service roadvision-worker.service
systemctl reset-failed roadvision-api@intake.service roadvision-api@operator.service roadvision-worker.service
systemctl restart roadvision-api@intake.service roadvision-api@operator.service roadvision-worker.service
curl --max-time 4 --retry 5 --retry-connrefused -fsS http://127.0.0.1:18280/api/v1/health

site=roadvision.rexcorp.space.conf
install -m 0644 "$stage/$site" "/etc/nginx/sites-available/$site"
if ! test -e "/etc/nginx/sites-enabled/$site"; then
    ln -s "/etc/nginx/sites-available/$site" "/etc/nginx/sites-enabled/$site"
    if ! nginx -t; then
        unlink "/etc/nginx/sites-enabled/$site"
        exit 1
    fi
else
    nginx -t
fi
systemctl reload nginx
curl --noproxy '*' --max-time 6 --retry 4 --retry-all-errors \
    --resolve roadvision.rexcorp.space:443:127.0.0.1 -fsS \
    https://roadvision.rexcorp.space/api/v1/health
