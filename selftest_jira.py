"""In-process Jira test with FAKE tickets (no Jira call, no real token). Uses a throwaway Keychain item."""
import json
import os
import re
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ["REPO_HUB_CONFIG_DIR"] = os.environ.get("KIROCREW_SCRATCH", "/tmp") + "/j"
sys.argv = ["x"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app  # noqa: E402
import jira_link  # noqa: E402

app.ARGS = type("A", (), {"root": [str(Path.home() / "workrepos")]})()
app.load_settings()
app.rescan()
app.Handler.log_message = lambda *a: None

# fake creds + tickets: store is a throwaway keychain service, network calls are stubbed
app.JIRA = jira_link.JiraStore(lambda account: app.Keychain(account=account, service=b"repo-hub-selftest"), False)
app.JIRA.set("x" * 40)
app.SETTINGS["jira_email"] = "me@example.com"
app.SETTINGS["jira_site"] = "example.atlassian.net"
fake = [
    {"key": "DEVOPS-2493", "summary": "Allow quicksight snapshot render to write to dev reports bucket"},
    {"key": "IN-8553", "summary": "Increase jenkins main data volume"},
    {"key": "IN-8799", "summary": "F: space low on PRD-EX-DB-030"},
    {"key": "IN-9001", "summary": "Helm charts upgrade for eks nodegroup migrator"},
]
for t in fake:
    t.update(status="In Progress", status_cat="indeterminate", priority="High", type="Task", updated="2026-12-24",
             labels=[], components=[], project="X", url=f"https://example.atlassian.net/browse/{t['key']}")
jira_link.my_open_tickets = lambda *a, **k: [dict(t) for t in fake]

srv = ThreadingHTTPServer(("127.0.0.1", 8791), app.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
B = "http://127.0.0.1:8791"
T = re.search(r'TOKEN = "([^"]+)"', urllib.request.urlopen(B + "/").read().decode()).group(1)


def call(path, body=None):
    req = urllib.request.Request(B + path, headers={"X-Token": T}, method="POST" if body is not None else "GET",
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


c, d = call("/api/jira")
print("jira", c, "tickets", len(d["tickets"]), "repos", len(d["repos"]))
for t in d["tickets"]:
    print(f"  {t['key']:12} ->", [(d["repos"][s["repo"]]["group"] + "/" + d["repos"][s["repo"]]["name"], s["score"], s["why"][:2])
                                   for s in t["suggestions"]] or "no match")
# Use any two repos found on this machine; the test does not depend on specific repo names.
_keys = list(d["repos"])
assert len(_keys) >= 2, "scan found fewer than two repos; set REPO_HUB_ROOTS to a folder with repos"
aws, cicd = _keys[0], _keys[1]
print("link 1", call("/api/jira/link", {"ticket": "IN-8799", "repo": aws}))
print("link 2", call("/api/jira/link", {"ticket": "IN-8799", "repo": cicd}))
print("dup   ", call("/api/jira/link", {"ticket": "IN-8799", "repo": cicd}))
print("bad repo", call("/api/jira/link", {"ticket": "IN-8799", "repo": "evil/x"}))
print("bad key ", call("/api/jira/link", {"ticket": "x;rm", "repo": aws}))
repo_row = next(r for r in call("/api/repos")[1]["repos"] if r.get("key") == aws)
print("repo row jira chips:", repo_row["jira"])
print("unlink", call("/api/jira/link", {"ticket": "IN-8799", "repo": aws, "action": "remove"}))
s = call("/api/settings")[1]
print("settings jira:", s["jira"], "| token in payload:", ("x" * 40) in json.dumps(s))
print("saved file has token:", ("x" * 40) in app.SETTINGS_FILE.read_text(), "| links:", json.loads(app.SETTINGS_FILE.read_text())["jira_links"])
print("bad site", call("/api/jira/creds", {"site": "evil.com/path?x", "email": "a@b.c", "token": "y" * 40}))
print("bad site2", call("/api/jira/creds", {"site": "http://u:p@evil.com:8080", "email": "a@b.c", "token": "y" * 40}))
app.JIRA.clear()
print("cleared", not app.JIRA.has())
srv.shutdown()
