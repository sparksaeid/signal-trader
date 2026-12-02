#!/usr/bin/env bash
# Ship the committed tree and the built Mini App to the Linux VPS, then install.
#
#   deploy/linux/deploy.sh root@154.211.2.201                   # a release
#   deploy/linux/deploy.sh root@154.211.2.201 --env path/.env   # first time: the .env too
#
# What ships is `git archive HEAD` -- committed code only, so what runs on the
# box is always a revision that exists -- plus src/api/static/miniapp, which is
# build output and gitignored. Nothing else from the working tree: not .env, not
# corpus/, not backups/.
set -euo pipefail

TARGET="${1:?usage: deploy.sh user@host [--env FILE]}"
shift
ENV_FILE=""
while [ $# -gt 0 ]; do
    case "$1" in
        --env) ENV_FILE="$2"; shift 2 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done

KEY="${SST_SSH_KEY:-$HOME/.ssh/sst_vps}"
SSH=(ssh -i "$KEY" -o BatchMode=yes)
SCP=(scp -i "$KEY" -o BatchMode=yes -q)

cd "$(dirname "$0")/../.."

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "uncommitted changes -- commit first; the archive is HEAD" >&2
    exit 1
fi
[ -f src/api/static/miniapp/index.html ] || {
    echo "no Mini App build -- npm --prefix miniapp run build" >&2
    exit 1
}

rev="$(git rev-parse --short HEAD)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# autocrlf off: a shell script checked out with CRLF does not run on Linux.
git -c core.autocrlf=false archive --format=tar -o "$tmp/sst.tar" HEAD
tar --append -f "$tmp/sst.tar" src/api/static/miniapp
gzip -9 "$tmp/sst.tar"
echo "==> uploading $rev ($(du -h "$tmp/sst.tar.gz" | cut -f1))"
"${SCP[@]}" "$tmp/sst.tar.gz" "$TARGET:/tmp/sst-$rev.tar.gz"

if [ -n "$ENV_FILE" ]; then
    echo "==> uploading .env"
    "${SSH[@]}" "$TARGET" 'install -d /opt/sst && (umask 077 && cat >/opt/sst/.env)' <"$ENV_FILE"
fi

"${SSH[@]}" "$TARGET" "set -e
d=\$(mktemp -d)
tar -xzf /tmp/sst-$rev.tar.gz -C \$d deploy/linux/install.sh
bash \$d/deploy/linux/install.sh /tmp/sst-$rev.tar.gz $rev
rm -rf \$d /tmp/sst-$rev.tar.gz"
