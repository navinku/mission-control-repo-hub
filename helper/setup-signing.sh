#!/usr/bin/env bash
# One-time: create a LOCAL self-signed code-signing identity, so rebuilding the helper keeps its
# Full Disk Access (macOS then recognises the helper by this certificate, not by each build's hash).
#  * private key is imported into your login Keychain as non-exportable; temp files are deleted
#  * trusted for code signing only, for this user only (macOS asks for your password once)
set -euo pipefail
NAME="Mission Control Local Code Signing"
if security find-identity -v -p codesigning | grep -q "$NAME"; then echo "Already set up: $NAME"; exit 0; fi
TMP="$(mktemp -d)"; chmod 700 "$TMP"
trap 'rm -P "$TMP"/* 2>/dev/null; rm -rf "$TMP"' EXIT
cat > "$TMP/ext.cnf" <<CNF
[req]
distinguished_name=dn
prompt=no
[dn]
CN=$NAME
[ext]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=critical,codeSigning
CNF
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -config "$TMP/ext.cnf" -extensions ext \
  -keyout "$TMP/key.pem" -out "$TMP/cert.pem" 2>/dev/null
PASS="$(openssl rand -hex 16)"
openssl pkcs12 -export -legacy -in "$TMP/cert.pem" -inkey "$TMP/key.pem" -name "$NAME" -passout "pass:$PASS" -out "$TMP/id.p12" 2>/dev/null \
  || openssl pkcs12 -export -in "$TMP/cert.pem" -inkey "$TMP/key.pem" -name "$NAME" -passout "pass:$PASS" -out "$TMP/id.p12"
security import "$TMP/id.p12" -k "$HOME/Library/Keychains/login.keychain-db" -P "$PASS" -x -T /usr/bin/codesign
security add-trusted-cert -r trustRoot -p codeSign -k "$HOME/Library/Keychains/login.keychain-db" "$TMP/cert.pem"
security find-identity -v -p codesigning | grep "$NAME"
echo "Done. Now run ./helper/build.sh, then re-add the helper in Full Disk Access ONE last time."
