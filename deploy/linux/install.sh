#!/usr/bin/env bash
# Put one release onto the Linux VPS. Runs on the box, as root; deploy.sh calls it.
#
#   bash install.sh /tmp/sst-<rev>.tar.gz <rev>
#
# Idempotent. The first run also creates the database, the generated secrets and
# the services; every later run swaps the code, re-syncs dependencies, migrates
# and restarts. Nothing here prints a secret.
set -euo pipefail

ARCHIVE="${1:?usage: install.sh <archive.tar.gz> [revision]}"
REV="${2:-unknown}"
APP=/opt/sst
PGENV="$APP/deploy/linux/postgres.env"
# Python and uv's cache live outside the service user's home: the unit runs with
# ProtectHome=true, and a virtualenv whose interpreter is under /home would not
# start at all.
UV=(env UV_PYTHON_INSTALL_DIR=/opt/uv/python UV_CACHE_DIR=/opt/uv/cache uv)

say() { printf '==> %s\n' "$*"; }

command -v rsync >/dev/null || apt-get install -y -qq rsync >/dev/null
id sst >/dev/null 2>&1 || useradd --system --create-home --home-dir /home/sst --shell /usr/sbin/nologin sst
install -d -o sst -g sst "$APP" /opt/uv
install -d -m 700 /var/backups/sst

say "unpacking $REV"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
tar -xzf "$ARCHIVE" -C "$stage"
# .env, the virtualenv and the database password exist only on this box, and
# --delete must never take them with it.
rsync -a --delete \
    --exclude=/.env --exclude=/.venv --exclude=/deploy/linux/postgres.env \
    "$stage"/ "$APP"/
echo "$REV" >"$APP/REVISION"

[ -f "$APP/.env" ] || { echo "no $APP/.env -- upload it first (deploy.sh --env FILE)" >&2; exit 1; }

# ---- secrets nobody needs to know: generated here, once, never printed ------
if [ ! -f "$PGENV" ]; then
    (umask 077 && printf 'POSTGRES_PASSWORD=%s\n' "$(python3 -c 'import secrets; print(secrets.token_hex(24))')" >"$PGENV")
fi

# Replace a placeholder in .env while it is still there. The value travels in
# the environment, not argv, so it never shows in the process list.
fill() {
    grep -q "$1" "$APP/.env" || return 0
    PLACEHOLDER="$1" VALUE="$2" python3 -c '
import os, pathlib
p = pathlib.Path("/opt/sst/.env")
p.write_text(p.read_text().replace(os.environ["PLACEHOLDER"], os.environ["VALUE"]))'
}
key32() { python3 -c 'import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'; }

fill __DB_PASSWORD__ "$(sed -n 's/^POSTGRES_PASSWORD=//p' "$PGENV")"
fill __JWT_SECRET__ "$(key32)"
fill __WEBHOOK_SECRET__ "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
# A fresh master key is only ever right on a fresh database: over an existing
# one it would turn every stored credential into ciphertext nobody can read.
# The placeholder is gone after the first run, so this cannot happen twice.
fill __MASTER_KEY__ "$(key32)"

chown -R sst:sst "$APP"
chmod 600 "$APP/.env" "$PGENV"

# ---- database ---------------------------------------------------------------
say "database"
docker compose --env-file "$PGENV" -f "$APP/deploy/linux/compose.postgres.yml" up -d --wait >/dev/null

# ---- application ------------------------------------------------------------
say "dependencies"
cd "$APP"
sudo -u sst "${UV[@]}" sync --locked --no-dev --quiet

say "migrations and seed"
sudo -u sst .venv/bin/alembic upgrade head
sudo -u sst .venv/bin/python scripts/seed.py >/dev/null

# ---- services ---------------------------------------------------------------
say "services"
install -m 644 deploy/linux/sst.service /etc/systemd/system/sst.service
install -m 644 deploy/linux/sst-backup.service /etc/systemd/system/sst-backup.service
install -m 644 deploy/linux/sst-backup.timer /etc/systemd/system/sst-backup.timer
install -m 644 deploy/linux/Caddyfile /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 \
    || { caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile; exit 1; }
systemctl daemon-reload
systemctl enable --quiet sst caddy sst-backup.timer
systemctl start sst-backup.timer
systemctl reload-or-restart caddy
systemctl restart sst

say "waiting for the API"
for _ in $(seq 1 60); do
    curl -fsS -o /dev/null http://127.0.0.1:8080/health 2>/dev/null && break
    sleep 2
done
# /health/ready answers 503 by design until everything is configured, and names
# what is missing -- so print the body either way instead of failing on it.
curl -sS http://127.0.0.1:8080/health/ready || true
echo
systemctl --no-pager is-active sst
