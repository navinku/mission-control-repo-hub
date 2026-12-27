"""In-process mutual-TLS test with a THROWAWAY PKI made by openssl in scratch (no Keychain, no mkcert)."""
import http.client
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ["REPO_HUB_CONFIG_DIR"] = os.environ.get("KIROCREW_SCRATCH", "/tmp") + "/m"
sys.argv = ["x"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app  # noqa: E402

D = Path(tempfile.mkdtemp(dir=os.environ.get("KIROCREW_SCRATCH")))


def sh(*a):
    subprocess.run(a, check=True, capture_output=True, cwd=D)


def ca(name):
    sh("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "2",
       "-subj", f"/O={name}", "-keyout", f"{name}.key", "-out", f"{name}.pem",
       "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign")


def leaf(name, issuer, eku, san=None):
    sh("openssl", "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", f"/CN={name}",
       "-keyout", f"{name}.key", "-out", f"{name}.csr")
    ext = D / f"{name}.ext"
    ext.write_text(f"extendedKeyUsage={eku}\n" + (f"subjectAltName=DNS:{san}\n" if san else ""))
    sh("openssl", "x509", "-req", "-in", f"{name}.csr", "-CA", f"{issuer}.pem", "-CAkey", f"{issuer}.key",
       "-CAcreateserial", "-days", "2", "-extfile", str(ext), "-out", f"{name}.pem")


ca("ca")
ca("otherca")
leaf("server", "ca", "serverAuth", "navin-missioncontrol.com")
leaf("pinned", "ca", "clientAuth")
leaf("unpinned", "ca", "clientAuth")
leaf("servercert_as_client", "ca", "serverAuth")
leaf("foreign", "otherca", "clientAuth")

app.ARGS = type("A", (), {"root": [str(Path.home() / "workrepos/sandbox")]})()
app.load_settings()
app.rescan()
app.Handler.log_message = lambda *a: None
app.CLIENT_PINS.update(app.load_client_pins([str(D / "pinned.pem")]))
srv = ThreadingHTTPServer(("127.0.0.1", 8790), app.Handler)
srv.socket = app.tls_context(str(D / "server.pem"), str(D / "server.key"), str(D / "ca.pem")).wrap_socket(
    srv.socket, server_side=True)
threading.Thread(target=srv.serve_forever, daemon=True).start()


def get(path, client=None):
    ctx = ssl.create_default_context(cafile=str(D / "ca.pem"))
    if client:
        ctx.load_cert_chain(str(D / f"{client}.pem"), str(D / f"{client}.key"))
    try:
        s = ctx.wrap_socket(socket.create_connection(("127.0.0.1", 8790), timeout=5),
                            server_hostname="navin-missioncontrol.com")
        c = http.client.HTTPSConnection("127.0.0.1", 8790)
        c.sock = s
        c.request("GET", path, headers={"Host": "navin-missioncontrol.com"})
        return c.getresponse().status
    except (ssl.SSLError, OSError) as e:
        return f"TLS refused ({type(e).__name__})"


print("pins loaded:", len(app.CLIENT_PINS))
for who in [None, "pinned", "unpinned", "servercert_as_client", "foreign"]:
    print(f"{str(who):22} /healthz -> {get('/healthz', who)}   / -> {get('/', who)}   /api/settings -> {get('/api/settings', who)}")
srv.shutdown()
subprocess.run(["rm", "-rf", str(D), os.environ["REPO_HUB_CONFIG_DIR"]])
