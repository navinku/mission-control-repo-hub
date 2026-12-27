#!/usr/bin/env bash
# Creates the browser client certificate for Navin's Mission Control (mutual TLS).
#   * private key goes ONLY into your macOS login Keychain, imported as NON-EXTRACTABLE
#   * ~/.config/repo-hub/tls gets public files only: client.pem (pinned cert) and client-ca.pem (mkcert root cert)
#   * temporary files are created in a private folder and deleted
# Run once:  ./make-client-cert.sh      Re-run to rotate (then remove the old identity in Keychain Access).
set -euo pipefail
TLS="$HOME/.config/repo-hub/tls"
NAME="navin-mission-control-client"
command -v mkcert >/dev/null || { echo "mkcert not found (brew install mkcert)" >&2; exit 1; }
CAROOT="$(mkcert -CAROOT)"
[ -f "$CAROOT/rootCA.pem" ] || { echo "Run 'mkcert -install' first" >&2; exit 1; }
mkdir -p "$TLS"; chmod 700 "$TLS"

TMP="$(mktemp -d)"; chmod 700 "$TMP"
cleanup() { rm -P "$TMP"/* 2>/dev/null || true; rm -rf "$TMP"; }
trap cleanup EXIT

( cd "$TMP" && mkcert -client -pkcs12 -p12-file client.p12 "$NAME" >/dev/null 2>&1 )
# mkcert's PKCS#12 password is "changeit"; the file never leaves $TMP.
openssl pkcs12 -in "$TMP/client.p12" -clcerts -nokeys -passin pass:changeit -out "$TMP/client.pem" 2>/dev/null \
  || openssl pkcs12 -legacy -in "$TMP/client.p12" -clcerts -nokeys -passin pass:changeit -out "$TMP/client.pem"

APPS=()
for a in "/Applications/Safari.app" "/Applications/Google Chrome.app" "/Applications/Microsoft Edge.app"; do
  [ -d "$a" ] && APPS+=(-T "$a")
done
# -x: private key cannot be exported from the Keychain later.
security import "$TMP/client.p12" -k "$HOME/Library/Keychains/login.keychain-db" -P changeit -x "${APPS[@]}"

install -m 644 "$TMP/client.pem" "$TLS/client.pem"
install -m 644 "$CAROOT/rootCA.pem" "$TLS/client-ca.pem"
echo
echo "Done. Keychain now holds the identity '$NAME' (key non-exportable)."
echo "Public files: $TLS/client.pem, $TLS/client-ca.pem"
echo "SHA-256 pin: $(openssl x509 -in "$TLS/client.pem" -noout -fingerprint -sha256 | cut -d= -f2)"
echo "Next: ./run-docker.sh rebuild, then open https://navin-missioncontrol.com and pick '$NAME' if asked."
