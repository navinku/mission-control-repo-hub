"""Runs INSIDE the container: ./run-docker.sh doctor. Prints status only, never the token."""
import json
import os
import socket
import ssl
import sys
import urllib.error
import urllib.request

HOST = "git.example.com"
try:
    HOST = json.load(open(os.path.join(os.environ.get("REPO_HUB_CONFIG_DIR", "/data"), "settings.json"))).get("gitea_host", HOST)
except Exception:
    pass
TOKEN_FILE = os.environ.get("REPO_HUB_TOKEN_FILE", "/run/secrets/gitea_token")


def line(ok, msg):
    print(("ok    " if ok else "FAIL  ") + msg)
    return ok


tok = None
try:
    tok = open(TOKEN_FILE).read().strip()
except OSError as e:
    pass
tok = tok or os.environ.get("GITEA_TOKEN")
good = line(bool(tok), f"token available ({'file' if os.path.exists(TOKEN_FILE) else 'env' if tok else 'none'}, {len(tok or '')} chars)")
try:
    ip = socket.gethostbyname(HOST)
    good &= line(True, f"DNS {HOST} -> {ip}")
except OSError as e:
    good &= line(False, f"DNS {HOST}: {e.strerror or e}  (VPN/corporate DNS reachable from Docker?)")
    sys.exit(1)
try:
    with socket.create_connection((HOST, 443), timeout=8) as s:
        with ssl.create_default_context().wrap_socket(s, server_hostname=HOST) as t:
            good &= line(True, f"TLS ok, {t.version()}, issuer {dict(x[0] for x in t.getpeercert()['issuer']).get('organizationName', '?')}")
except ssl.SSLCertVerificationError as e:
    good &= line(False, f"TLS certificate not trusted: {e.verify_message}. The server uses an internal CA that the image lacks.")
except OSError as e:
    good &= line(False, f"TCP/TLS to {HOST}:443: {e.strerror or e}")
if tok:
    try:
        req = urllib.request.Request(f"https://{HOST}/api/v1/user", headers={"Authorization": f"token {tok}", "User-Agent": "diag"})
        with urllib.request.urlopen(req, timeout=10) as r:
            good &= line(True, f"API auth ok as {json.load(r).get('login', '?')}")
    except urllib.error.HTTPError as e:
        good &= line(False, f"API answered HTTP {e.code} ({'token rejected' if e.code in (401, 403) else 'unexpected'})")
    except Exception as e:
        good &= line(False, f"API call failed: {type(e).__name__}")
sys.exit(0 if good else 1)
