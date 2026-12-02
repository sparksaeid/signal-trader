#!/bin/sh
# Migrations run before the app, every time. There is no create_all() anywhere
# in this codebase and there never will be.
set -eu

echo "==> alembic upgrade head"
alembic upgrade head

echo "==> starting: $*"
exec "$@"
