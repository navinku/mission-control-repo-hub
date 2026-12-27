#!/usr/bin/env bash
# Usage: ./run-docker.sh [up|down|logs|rebuild|doctor]   (default: up)
# Env:   REPO_ROOT=~/workrepos (folder mounted at /repos)   GITEA_TOKEN (optional, else read from Keychain)
set -euo pipefail
cd "$(dirname "$0")"

# Compose v2 plugin if present, else the standalone docker-compose binary.
if docker compose version >/dev/null 2>&1; then COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then COMPOSE="docker-compose"
else echo "Neither 'docker compose' nor 'docker-compose' found." >&2; exit 1; fi

cmd="${1:-up}"
export REPO_ROOT="${REPO_ROOT:-$HOME/workrepos}"

case "$cmd" in
  down) $COMPOSE down; exit 0 ;;
  logs) $COMPOSE logs -f --tail=100; exit 0 ;;
  doctor) $COMPOSE exec -T mission-control python diag.py; exit $? ;;
esac

if ! docker info >/dev/null 2>&1; then
  echo "Docker is not running. Start Docker Desktop and retry." >&2; exit 1
fi
[ -d "$REPO_ROOT" ] || { echo "REPO_ROOT not found: $REPO_ROOT" >&2; exit 1; }
for f in cert.pem key.pem client-ca.pem client.pem; do
  [ -r "$HOME/.config/repo-hub/tls/$f" ] || { echo "Missing $HOME/.config/repo-hub/tls/$f. Run ./make-client-cert.sh (client files) or see README-DOCKER.md (server cert)." >&2; exit 1; }
done

# Token source: $GITEA_TOKEN if set, else the Keychain item. Read with the same python3 that saved it,
# because the item's access list trusts that program (the `security` CLI is not on it and is refused or prompts).
HAVE_ENV_TOKEN=0; [ -n "${GITEA_TOKEN:-}" ] && HAVE_ENV_TOKEN=1

ssh-add -l >/dev/null 2>&1 || echo "Note: ssh-agent has no keys. Run 'ssh-add' so git pull over SSH works in the container." >&2

[ "$cmd" = "rebuild" ] && $COMPOSE build --no-cache
$COMPOSE up -d --build

# Pipe the token over stdin into a RAM-only tmpfs file. It never sits in a shell variable, a file,
# the image, the volume, the compose file, the container env, argv or 'docker inspect'.
for i in 1 2 3 4 5 6 7 8 9 10; do $COMPOSE exec -T mission-control true 2>/dev/null && break; sleep 1; done
if [ "$HAVE_ENV_TOKEN" = 1 ]; then
  printf %s "$GITEA_TOKEN"
else
  python3 -c 'import sys; sys.argv=["x"]; sys.path.insert(0, "."); import app; t = app.KEYCHAIN.get(); sys.stdout.write(t or "")'
fi | $COMPOSE exec -T mission-control sh -c 'umask 077; cat > /run/secrets/gitea_token'
# Jira token (entered on the native Settings page, so it lives in the Keychain). No env var path by design.
python3 -c 'import sys; sys.argv=["x"]; sys.path.insert(0, "."); import app; t = app.Keychain(account=b"jira-token").get(); sys.stdout.write(t or "")' \
  | $COMPOSE exec -T mission-control sh -c 'umask 077; cat > /run/secrets/jira_token; [ -s /run/secrets/jira_token ] || rm -f /run/secrets/jira_token'
$COMPOSE exec -T mission-control sh -c 'test -s /run/secrets/jira_token' && echo "Jira token loaded into container memory." \
  || echo "Note: no Jira token. Add it on the Settings page (native app saves to Keychain; in Docker it is RAM only)." >&2
# Teams webhook URL (a secret: anyone holding it can post to the group). Same handling as the Jira token.
python3 -c 'import sys; sys.argv=["x"]; sys.path.insert(0, "."); import app; t = app.Keychain(account=b"teams-webhook").get(); sys.stdout.write(t or "")' \
  | $COMPOSE exec -T mission-control sh -c 'umask 077; cat > /run/secrets/teams_webhook; [ -s /run/secrets/teams_webhook ] || rm -f /run/secrets/teams_webhook'
if $COMPOSE exec -T mission-control sh -c 'test -s /run/secrets/gitea_token'; then
  echo "Gitea token loaded into container memory."
else
  echo "WARNING: no Gitea token reached the container. Add one in the native app (Settings), export GITEA_TOKEN, or paste it on the container's Settings page." >&2
fi
unset GITEA_TOKEN
NAME="navin-missioncontrol.com"
echo "Navin's Mission Control: https://$NAME/   (http:// redirects to https)"
echo "  stop: ./run-docker.sh down   logs: ./run-docker.sh logs   check: ./run-docker.sh doctor"
if ! grep -qE "^[[:space:]]*127\.0\.0\.1[[:space:]].*$NAME" /etc/hosts 2>/dev/null; then
  echo "  WARNING: $NAME is not in /etc/hosts, so it would resolve on the public internet. Add it once:" >&2
  echo "    echo '127.0.0.1 $NAME' | sudo tee -a /etc/hosts" >&2
fi
