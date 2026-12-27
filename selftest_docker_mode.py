"""Simulates the container's env vars and checks the Docker-mode code paths. No Docker needed."""
import json
import os
import re
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer

home = os.path.expanduser("~")
os.environ.update(
    REPO_HUB_DOCKER="1",
    REPO_HUB_BASE=f"{home}/workrepos",
    REPO_HUB_CONFIG_DIR=os.environ.get("KIROCREW_SCRATCH", "/tmp") + "/dk",
    REPO_HUB_PATH_MAP=f"{home}/workrepos=/Users/navinkumar/workrepos-host",
)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.argv = ["app.py"]
import app  # noqa: E402

app.ARGS = type("A", (), {"root": None})()
app.load_settings()
app.rescan()
print("roots", app.SETTINGS["roots"], len(app.REPOS), "repos")
srv = ThreadingHTTPServer(("127.0.0.1", 8795), app.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
b = "http://127.0.0.1:8795"
print("healthz", urllib.request.urlopen(b + "/healthz").read())
tok = re.search(r'TOKEN = "([^"]+)"', urllib.request.urlopen(b + "/").read().decode()).group(1)


def get(p):
    return json.load(urllib.request.urlopen(urllib.request.Request(b + p, headers={"X-Token": tok})))


print("config", get("/api/config"))
r = get("/api/repos")["repos"][0]
print(r["path"], "->", r["host_path"])
d = get("/api/settings")
print("docker", d["docker"], "keychain_ok", d["token"]["keychain_ok"])
srv.shutdown()
