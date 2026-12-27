"""In-process HTTPS + redirect test with the mkcert cert. Trusts mkcert's CA explicitly."""
import os
import ssl
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ["REPO_HUB_CONFIG_DIR"] = os.environ.get("KIROCREW_SCRATCH", "/tmp") + "/t"
sys.argv = ["x"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app  # noqa: E402

tls = Path.home() / ".config/repo-hub/tls"
app.ARGS = type("A", (), {"root": [str(Path.home() / "workrepos/sandbox")]})()
app.load_settings()
app.rescan()
app.Handler.log_message = lambda *a: None

srv = ThreadingHTTPServer(("127.0.0.1", 8793), app.Handler)
srv.socket = app.tls_context(str(tls / "cert.pem"), str(tls / "key.pem")).wrap_socket(srv.socket, server_side=True)
threading.Thread(target=srv.serve_forever, daemon=True).start()
app.RedirectHandler.https_port = 8793
red = ThreadingHTTPServer(("127.0.0.1", 8792), app.RedirectHandler)
threading.Thread(target=red.serve_forever, daemon=True).start()

caroot = subprocess.run(["mkcert", "-CAROOT"], capture_output=True, text=True).stdout.strip()
ctx = ssl.create_default_context(cafile=os.path.join(caroot, "rootCA.pem"))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


# Connect to 127.0.0.1 but verify the cert as navin-missioncontrol.com (SNI + hostname check).
import http.client  # noqa: E402

c = http.client.HTTPSConnection("127.0.0.1", 8793, context=ctx)
c.sock = ctx.wrap_socket(__import__("socket").create_connection(("127.0.0.1", 8793)),
                         server_hostname="navin-missioncontrol.com")
ver = c.sock.version()
c.request("GET", "/", headers={"Host": "navin-missioncontrol.com"})
r = c.getresponse()
print("https verified as navin-missioncontrol.com:", r.status, "| HSTS:", r.getheader("Strict-Transport-Security"),
      "| TLS:", ver)

op = urllib.request.build_opener(NoRedirect)
for host in ["navin-missioncontrol.com", "evil.example.com"]:
    try:
        resp = op.open(urllib.request.Request("http://127.0.0.1:8792/settings", headers={"Host": host}))
        print("redirect", host, resp.status)
    except urllib.error.HTTPError as e:
        print("redirect", host, e.code, e.headers.get("Location"))
srv.shutdown()
red.shutdown()
