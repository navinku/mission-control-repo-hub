#!/usr/bin/env bash
# Checks that the Gitea token is NOT in the image, the container config, or the data volume.
# Run after ./run-docker.sh. Never prints the token.
set -uo pipefail
IMG=navins-mission-control:latest
CTR=navins-mission-control
VOL=repo-hub_mission-control-data   # compose prefixes the project name; adjust if yours differs

cd "$(dirname "$0")"
TOKEN="${GITEA_TOKEN:-$(python3 -c 'import sys; sys.argv=["x"]; sys.path.insert(0, "."); import app; sys.stdout.write(app.KEYCHAIN.get() or "")')}"
[ -n "$TOKEN" ] || { echo "No token found in Keychain or \$GITEA_TOKEN: nothing to look for." >&2; exit 1; }
JTOKEN="$(python3 -c 'import sys; sys.argv=["x"]; sys.path.insert(0, "."); import app; sys.stdout.write(app.Keychain(account=b"jira-token").get() or "")')"
TWEB="$(python3 -c 'import sys; sys.argv=["x"]; sys.path.insert(0, "."); import app; sys.stdout.write(app.Keychain(account=b"teams-webhook").get() or "")')"
needle() { printf '%s\n' "$TOKEN"; [ -n "$JTOKEN" ] && printf '%s\n' "$JTOKEN"; [ -n "$TWEB" ] && printf '%s\n' "$TWEB"; }

check() {  # name, command that streams bytes to scan
  if eval "$2" | grep -aqF -f <(needle); then echo "FAIL  a secret (Gitea token, Jira token or Teams webhook) found in: $1"; FAILED=1; else echo "ok    not in: $1"; fi
}
FAILED=0

check "image layers (docker save)"        "docker save $IMG"
check "image metadata (history)"          "docker history --no-trunc $IMG; docker inspect $IMG"
check "container config (docker inspect)" "docker inspect $CTR"
check "container environment"             "docker exec $CTR env"
check "data volume"                       "docker run --rm -v $VOL:/v:ro --entrypoint sh $IMG -c 'cat /v/* 2>/dev/null'"
check "container logs"                    "docker logs $CTR 2>&1"

# Positive control: the token IS available in RAM-only tmpfs for the app (expected).
if docker exec "$CTR" sh -c 'test -s /run/secrets/gitea_token'; then
  echo "info  token present in /run/secrets (tmpfs, RAM only): expected"
  docker exec "$CTR" sh -c 'mount | grep -q "on /run/secrets type tmpfs"' && echo "ok    /run/secrets is tmpfs" || { echo "FAIL  /run/secrets is not tmpfs"; FAILED=1; }
fi
exit $FAILED
