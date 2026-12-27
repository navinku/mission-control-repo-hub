"""Checks the Host-header allowlist in-process (no Docker, no DNS needed)."""
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ["REPO_HUB_CONFIG_DIR"] = os.environ.get("KIROCREW_SCRATCH", "/tmp") + "/h"
sys.argv = ["x"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app  # noqa: E402

app.ARGS = type("A", (), {"root": [str(Path.home() / "workrepos/sandbox")]})()
app.load_settings()
app.rescan()
app.Handler.log_message = lambda *a: None
srv = ThreadingHTTPServer(("127.0.0.1", 8794), app.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
for h in ["navin-missioncontrol.com", "navin-missioncontrol.com.evil.com", "mission-control.localhost", "MISSION-CONTROL.localhost:80", "127.0.0.1:8794",
          "evil.example.com", "mission-control.localhost.evil.com"]:
    try:
        code = urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8794/", headers={"Host": h})).status
    except urllib.error.HTTPError as e:
        code = e.code
    print(f"{h:40} {code}")
srv.shutdown()
