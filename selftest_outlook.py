"""End-to-end test of the dashboard's Outlook side against a FAKE helper (fake mail, no Outlook).
Checks: pairing handshake + code, bearer auth, categories, alert grouping/severity, folder
exclusion, link safety, calendar shaping. Prints counts and labels only."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ["REPO_HUB_CONFIG_DIR"] = os.environ.get("KIROCREW_SCRATCH", "/tmp") + "/o"
os.environ["REPO_HUB_OUTLOOK_HELPER"] = "http://127.0.0.1:47699"
sys.argv = ["x"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app  # noqa: E402
from pathlib import Path  # noqa: E402

now = int(time.time())
FAKE_MAIL = [
    {"received": now - 60, "from_name": "SQL Monitor", "from": "sqlalerts@example.com", "subject": "CRITICAL: tempdb full on PRD-EX-DB-01", "preview": "Disk 98%", "is_read": False, "folder": "Inbox", "ews_id": "AAMkAD" + "x" * 40 + "/+="},
    {"received": now - 3600, "from_name": "SQL Monitor", "from": "sqlalerts@example.com", "subject": "CRITICAL: tempdb full on PRD-EX-DB-01", "preview": "Disk 97%", "is_read": True, "folder": "Inbox", "ews_id": "AAMkAD" + "y" * 40},
    {"received": now - 120, "from_name": "AWS Notifications", "from": "no-reply@sns.amazonaws.com", "subject": "ALARM: \"cpu-high\" in US East", "preview": "", "is_read": False, "folder": "Alerts", "ews_id": "AAMkAD" + "z" * 40},
    {"received": now - 30, "from_name": "AWS Notifications", "from": "no-reply@sns.amazonaws.com", "subject": "OK: \"cpu-high\" in US East", "preview": "", "is_read": False, "folder": "Alerts", "ews_id": "AAMkAD" + "w" * 40},
    {"received": now - 500, "from_name": "Jira", "from": "jira@example.atlassian.net", "subject": "[JIRA] (IN-8799) F: space low", "preview": "status changed", "is_read": False, "folder": "Inbox", "ews_id": "AAMkAD" + "j" * 40},
    {"received": now - 900, "from_name": "Gitea", "from": "gitea@git.example.com", "subject": "[devops/sample-infra] Pull request #498 opened", "preview": "", "is_read": True, "folder": "Inbox", "ews_id": "AAMkAD" + "g" * 40},
    {"received": now - 1000, "from_name": "Sample Person", "from": "sample.person@example.com", "subject": "Lunch?", "preview": "", "is_read": False, "folder": "Inbox", "ews_id": "AAMkAD" + "p" * 40},
    {"received": now - 1100, "from_name": "Someone", "from": "x@y.com", "subject": "deleted thing", "preview": "", "is_read": True, "folder": "Deleted Items", "ews_id": "AAMkAD" + "d" * 40},
]
FAKE_CAL = [
    {"subject": "Standup IN-8799", "start": now - 600, "end": now + 600, "location": "Teams", "all_day": False, "join_url": "https://teams.microsoft.com/l/meetup-join/abc"},
    {"subject": "Phish", "start": now + 3600, "end": now + 7200, "location": "", "all_day": False, "join_url": "https://evil.example/teams"},
]
state = {"secret_hash": None}
VAULT = {}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _authed(self):
        a = self.headers.get("Authorization", "")
        return state["secret_hash"] and a == "Bearer " + state["secret_hash"]

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"ok": True})
        if self.headers.get("X-Mission-Control") != "1" or not self._authed():
            return self._send(401, {"error": "not paired"})
        if self.path.startswith("/mail"):
            return self._send(200, {"mail": FAKE_MAIL})
        if self.path.startswith("/calendar"):
            return self._send(200, {"events": FAKE_CAL, "updated": 1, "refreshing": False})
        if self.path.startswith("/changes"):
            return self._send(200, {"mail": f"{len(FAKE_MAIL)}", "calendar": "c1", "calendar_updated": 1})
        if self.path.startswith("/secret?name="):
            v = VAULT.get(self.path.split("=", 1)[1])
            return self._send(200, {"value": v}) if v else self._send(404, {"error": "not stored"})
        self._send(404, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/secret":
            if not self._authed():
                return self._send(401, {})
            VAULT[body["name"]] = body["value"]
            return self._send(200, {"ok": True})
        state["secret_hash"] = body["secret"]  # fake helper: auto-allow
        self._send(200, {"paired": True})


fake = ThreadingHTTPServer(("127.0.0.1", 47699), Fake)
threading.Thread(target=fake.serve_forever, daemon=True).start()
app.ARGS = type("A", (), {"root": [str(Path.home() / "workrepos/sandbox")]})()
app.load_settings()

p = app.outlook_payload()
print("before pairing:", p["helper"], "paired" if p.get("paired") else "not paired", "code", p["code"], "code stable", p["code"] == app.outlook_pair_code())
print("pair:", app.outlook_pair())
p = app.outlook_payload(refresh=True)
print("counts:", p["counts"], "| unread:", p["unread"], "| open_by_sev:", p["open_by_sev"])
for g in p["alerts"]:
    print(f"  alert [{g['sub']}] worst={g['worst']} latest={g['severity']} open={g['open']} count={g['count']} link_ok={g['latest']['link'].startswith('https://outlook.office.com/mail/deeplink/read/')}")
print("deleted folder excluded:", all(m["folder"] != "Deleted Items" for m in p["mail"]))
print("jira chip on Jira mail:", [m["tickets"] for m in p["mail"] if m["category"] == "Jira"])
print("calendar:", [(e["subject"], bool(e["join"])) for e in p["calendar"]["events"]])
v1 = app.outlook_version()["v"]
FAKE_MAIL.append({"received": now, "from_name": "Pager", "from": "p@x.com", "subject": "CRITICAL: QA-SQL-02 down", "preview": "", "is_read": False, "folder": "Inbox", "ews_id": "AAMkAD" + "n" * 40})
v2 = app.outlook_version()["v"]
p2 = app.outlook_payload()
print("live: version changed on new mail:", v1 != v2, "| new alert visible without manual refresh:", any("QA-SQL-02" in g["subject"] for g in p2["alerts"]))

# --- vault: simulate Docker mode, a container restart, and re-pairing
import tempfile  # noqa: E402
import jira_link  # noqa: E402

tmp = Path(tempfile.mkdtemp(dir=os.environ.get("KIROCREW_SCRATCH")))
app.IN_DOCKER = True
jira_link.JIRA_TOKEN_FILE = tmp / "jira_token"
app.TOKEN_FILE = tmp / "gitea_token"
app.JIRA = jira_link.JiraStore(app.Keychain, True)
app.JIRA.set("J" * 40)
print("push on pair (RAM -> helper Keychain):", app.sync_vault(), "| vault has jira:", VAULT.get("jira") == "J" * 40)
(tmp / "jira_token").unlink()  # container restart wipes RAM
app._outlook_state["paired"] = False
print("after restart, token present:", bool(app.JIRA.get()))
print("re-pair:", app.outlook_pair())
print("after re-pair, token restored:", app.JIRA.get() == "J" * 40, "| file mode:", oct((tmp / "jira_token").stat().st_mode & 0o777))
fake.shutdown()
import shutil  # noqa: E402
shutil.rmtree(tmp)
