"""Alert -> Jira ticket: payload shape sent to Jira (captured by a stub, nothing is created),
ADF conversion, validation, duplicate protection, priority fallback."""
import io
import json
import os
import sys
import urllib.error

os.environ["REPO_HUB_CONFIG_DIR"] = os.environ.get("KIROCREW_SCRATCH", "/tmp") + "/ja"
sys.argv = ["x"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app  # noqa: E402
import jira_link  # noqa: E402
from pathlib import Path  # noqa: E402

app.ARGS = type("A", (), {"root": [str(Path.home() / "workrepos/sandbox")]})()
app.load_settings()
sent = []


def fake_get(site, path, email, token, timeout=20):
    assert path.endswith("/myself")
    return {"accountId": "acc-123", "displayName": "Me"}


def fake_post(site, path, email, token, body, timeout=30):
    sent.append((site, path, body))
    if "priority" in body["fields"] and body["fields"]["priority"]["name"] == "Significant":
        raise urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b'{"errors":{"priority":"invalid"}}'))
    return {"key": f"IN-{9000 + len(sent)}"}


jira_link._get, jira_link._post = fake_get, fake_post
app.JIRA = type("S", (), {"get": lambda s: "t" * 30, "has": lambda s: True})()
app.SETTINGS.update(jira_site="example.atlassian.net", jira_email="me@example.com", alert_tickets={})
desc = "Environment: Production\nSuggested first steps:\n- check disk\n- extend volume"
r = app.jira_from_alert({"sig": "0123456789abcdef", "summary": "[PROD] Disk space F: 98% on PRD-EX-DB-030",
                         "description": desc, "priority": "Critical", "labels": ["production", "disk-space"]})
print("create:", r)
f = sent[-1][2]["fields"]
print("project:", f["project"], "| type:", f["issuetype"], "| assignee:", f["assignee"], "| priority:", f.get("priority"))
print("labels:", f["labels"], "| ADF blocks:", [c["type"] for c in f["description"]["content"]])
print("duplicate:", app.jira_from_alert({"sig": "0123456789abcdef", "summary": "again", "description": ""}))
print("priority fallback:", app.jira_from_alert({"sig": "fedcba9876543210", "summary": "[DEV] Blocking on DEV-APP-DB02",
                                                 "description": "x", "priority": "Significant"}))
print("bad sig:", app.jira_from_alert({"sig": "../x", "summary": "hello", "description": ""})[0],
      "| bad priority:", app.jira_from_alert({"sig": "1111111111111111", "summary": "hello", "description": "", "priority": "P0"})[0])
print("saved mapping:", app.SETTINGS["alert_tickets"])
