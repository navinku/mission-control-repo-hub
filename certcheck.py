"""TLS certificate expiry checks. Read-only: one TLS handshake per host, no data sent, nothing stored.

The handshake skips chain verification on purpose, so an expired or self-signed certificate can still be read.
Only the certificate's public fields (subject, issuer, SANs, validity dates) are returned.
"""
import os
import re
import socket
import ssl
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HOST_RE = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9_*-]+\.)*[A-Za-z0-9-]+(:\d{1,5})?$")
DEFAULT_HOSTS = ["www.example.com"]
# A wildcard entry (*.example.com) has no host to connect to, so these common names are tried; only the ones that
# resolve in DNS are checked. Each row shows the certificate that name really serves.
WILDCARD_PREFIXES = ["login", "app", "api", "portal", "mail", "sso", "admin", "ecs", "auth", "web"]
_cache = {"at": 0.0, "key": None, "rows": []}
TTL = 3600


def clean_hosts(raw):
    out = []
    for h in raw[:40]:
        h = str(h).strip().lower()
        if not h:
            continue
        if not HOST_RE.match(h):
            raise ValueError(f"Not a valid host name: {h[:60]}")
        if h not in out:
            out.append(h)
    return out


def _name(rdns):
    d = {}
    for rdn in rdns or ():
        for k, v in rdn:
            d.setdefault(k, v)
    return d


def _fetch(hostport, timeout=6):
    host, _, port = hostport.partition(":")
    port = int(port or 443)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=timeout) as s, ctx.wrap_socket(s, server_hostname=host) as t:
        der = t.getpeercert(binary_form=True)
    pem = ssl.DER_cert_to_PEM_cert(der)
    fd, path = tempfile.mkstemp(suffix=".pem")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(pem)
        return ssl._ssl._test_decode_cert(path)  # stdlib's own decoder; no extra dependency
    finally:
        os.unlink(path)


def check_one(hostport, now=None):
    row = {"host": hostport}
    try:
        c = _fetch(hostport)
    except Exception as e:  # unreachable, no TLS, handshake refused
        row.update(status="Unreachable", days=None, error=(type(e).__name__ + ": " + str(e))[:120])
        return row
    now = now or time.time()
    end = ssl.cert_time_to_seconds(c["notAfter"])
    days = int((end - now) // 86400)
    sans = [v for k, v in c.get("subjectAltName", ()) if k == "DNS"]
    row.update(
        days=days, expires=time.strftime("%Y-%m-%d", time.gmtime(end)),
        subject=_name(c.get("subject")).get("commonName", ""), issuer=_name(c.get("issuer")).get("organizationName", "")
        or _name(c.get("issuer")).get("commonName", ""), sans=sans[:6],
        status=("Expired" if days < 0 else "Critical" if days <= 7 else "Warning" if days <= 30 else "OK"))
    return row


def expand(hosts):
    out = []
    for h in hosts:
        if h.startswith("*."):
            base, _, port = h[2:].partition(":")
            for p in WILDCARD_PREFIXES:
                name = f"{p}.{base}"
                try:
                    socket.getaddrinfo(name, None)
                except OSError:
                    continue
                out.append(name + (":" + port if port else ""))
        else:
            out.append(h)
    return list(dict.fromkeys(out))


def check_all(hosts, refresh=False):
    key = tuple(hosts)
    hosts = expand(hosts)
    if not refresh and _cache["key"] == key and time.time() - _cache["at"] < TTL:
        return _cache["rows"], _cache["at"]
    with ThreadPoolExecutor(max_workers=8) as ex:
        rows = list(ex.map(check_one, hosts))
    order = {"Expired": 0, "Critical": 1, "Warning": 2, "Unreachable": 3, "OK": 4}
    rows.sort(key=lambda r: (order.get(r["status"], 9), r["days"] if r["days"] is not None else 1e9, r["host"]))
    _cache.update(at=time.time(), key=key, rows=rows)
    return rows, _cache["at"]
