"""Reassign + Teams message, with Jira and Teams faked (no network, nothing saved)."""
import json
import jira_link, teams_notify

# --- webhook URL validation
good = "https://prod-12.westeurope.logic.azure.com:443/workflows/0123456789abcdef0123456789abcdef/triggers/manual/paths/invoke?api-version=2016-06-01&sig=abc"
assert teams_notify.clean_url(good) == good
assert teams_notify.clean_url("https://contoso.webhook.office.com/webhookb2/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee@ffff/IncomingWebhook/xyz/abc")
for bad in ["http://x.logic.azure.com/" + "a" * 40, "https://evil.example.com/" + "a" * 40, "https://user:pw@x.logic.azure.com/" + "a" * 40,
            "https://x.logic.azure.com:8443/" + "a" * 40, "https://127.0.0.1/" + "a" * 40, "https://logic.azure.com.evil.com/" + "a" * 40, "nope"]:
    try:
        teams_notify.clean_url(bad); raise SystemExit("accepted " + bad)
    except ValueError:
        pass
assert teams_notify.where(good) == "prod-12.westeurope.logic.azure.com"

# --- human message
seen = set()
for k in ("IN-8799", "IN-8801", "IN-8802", "IN-1"):
    m = teams_notify.draft("Navin Kumar", "Sample Person", k, "Disk space on PRD-EX-DB-030 (F: 98%)", "Critical", "In Progress", "I already cleared old logs")
    assert "@Sample Person" in m and k in m and "Navin" in m and "Critical" in m and "soon" in m and "already cleared" in m, m
    seen.add(m.split(".")[0][:12])
m2 = teams_notify.draft("Navin", "Sample Person", "IN-5", "Cert renewal", "Minor", "To Do")
assert "Minor priority and sitting in To Do" in m2 and "soon" not in m2, m2
print("sample:", m)

# --- card and mention
c = teams_notify.card("Hey @Sample Person, take <b>this</b>", "Sample Person", "sample@example.com", "IN-8799", "https://x.atlassian.net/browse/IN-8799", "High", "To Do")
card = c["attachments"][0]["content"]
assert "<at>Sample Person</at>" in card["body"][0]["text"] and "<b>" not in card["body"][0]["text"]
ent = card["msteams"]["entities"][0]
assert ent["text"] == "<at>Sample Person</at>" and ent["mentioned"] == {"id": "sample@example.com", "name": "Sample Person"}
assert card["actions"][0]["url"].endswith("IN-8799")
c2 = teams_notify.card("Hey @Sample Person", "Sample Person", "", "IN-1", "", "", "")["attachments"][0]["content"]
assert "entities" not in c2["msteams"]
c3 = teams_notify.card("plain @ text", "", "", "", "")["attachments"][0]["content"]
assert "<at>" not in c3["body"][0]["text"]
json.dumps(c)

# --- the server side
import app
app.save_settings = lambda: None
app._jira_ctx = lambda: ("tok", "x.atlassian.net", "me@x.com")
calls = {"assign": [], "comment": [], "post": []}
jira_link.my_open_tickets = lambda *a, **k: [{"key": "IN-8799", "summary": "Disk space on PRD-EX-DB-030", "priority": "Major", "status": "In Progress"},
                                              {"key": "IN-8800", "summary": "Other", "priority": "Minor", "status": "To Do"}]
jira_link.assign_issue = lambda site, email, tok, key, uid: calls["assign"].append((key, uid))
jira_link.add_comment = lambda site, email, tok, key, text: calls["comment"].append((key, text))
jira_link.assignable_users = lambda *a, **k: [{"id": "acc-1", "name": "Sample Person", "email": ""}]
app._jira_cache["tickets"] = None
class FakeStore:
    def __init__(self, v): self.v = v
    def get(self): return self.v
    def has(self): return bool(self.v)
fake = FakeStore(None)
app.init_teams = lambda: fake
teams_notify.post = lambda hook, payload, timeout=20: (calls["post"].append(payload) or (True, "Posted to Teams"))
app.SETTINGS["owner_name"] = "Navin"

code, d = app.jira_assignees("IN-8799", "pri"); assert code == 200 and d["users"][0]["id"] == "acc-1" and d["teams"] is False
code, d = app.jira_assignees("IN-9999", ""); assert code == 404
code, d = app.jira_reassign({"key": "IN-9999", "id": "acc-1", "name": "Sample Person"}); assert code == 404
code, d = app.jira_reassign({"key": "IN-8799", "id": "bad id!", "name": "Sample"}); assert code == 400
code, d = app.jira_reassign({"key": "IN-8799", "id": "acc-1", "name": "Sample Person", "email": "not-an-email"}); assert code == 400

# Jira works, Teams not set up
code, d = app.jira_reassign({"key": "IN-8799", "id": "acc-1", "name": "Sample Person", "email": "sample@x.com", "note": "Check the F: drive", "notify": True})
assert code == 200 and calls["assign"] == [("IN-8799", "acc-1")] and calls["comment"] and d["teams"]["sent"] is False, d
assert app.SETTINGS["reassign_recent"][0]["name"] == "Sample Person" and app.SETTINGS["teams_emails"]["acc-1"] == "sample@x.com"
assert [t["key"] for t in app._jira_cache["tickets"]] == ["IN-8800"], "ticket must leave my list"
code, d = app.jira_assignees("IN-8800", ""); assert d["users"][0]["email"] == "sample@x.com", "saved email is filled in"

# Teams set up: tagged message
fake.v = good
code, d = app.jira_reassign({"key": "IN-8800", "id": "acc-1", "name": "Sample Person", "email": "sample@x.com", "notify": True})
assert d["teams"]["sent"] and d["teams"]["tagged"] and calls["post"], d
ent = calls["post"][-1]["attachments"][0]["content"]["msteams"]["entities"][0]
assert ent["mentioned"]["id"] == "sample@x.com"
# no email: posts but says it could not tag
app._jira_cache["tickets"] = [{"key": "IN-8801", "summary": "S", "priority": "Minor", "status": "To Do"}]
code, d = app.jira_reassign({"key": "IN-8801", "id": "acc-2", "name": "Sam Lee", "notify": True})
assert d["teams"]["sent"] and not d["teams"]["tagged"] and "not tagged" in d["teams"]["message"], d
# Teams fails, Jira stands, resend works
teams_notify.post = lambda hook, payload, timeout=20: (False, "Teams refused the message (HTTP 404).")
app._jira_cache["tickets"] = [{"key": "IN-8802", "summary": "S", "priority": "Minor", "status": "To Do"}]
code, d = app.jira_reassign({"key": "IN-8802", "id": "acc-3", "name": "Al Jones", "email": "al@x.com", "notify": True})
assert code == 200 and d["jira"] and d["teams"]["sent"] is False
n = len(calls["assign"])
teams_notify.post = lambda hook, payload, timeout=20: (True, "Posted to Teams")
code, d = app.jira_reassign({"key": "IN-8802", "id": "acc-3", "name": "Al Jones", "email": "al@x.com", "notify": True, "resend": True})
assert code == 200 and d["teams"]["sent"] and len(calls["assign"]) == n, "resend must not assign again"
code, d = app.jira_reassign({"key": "IN-8802", "id": "acc-9", "name": "Other", "notify": True, "resend": True}); assert code == 404
code, d = app.jira_reassign_draft({"key": "IN-8802", "name": "Al Jones", "note": "hi"}); assert code == 200 and "@Al Jones" in d["message"]
print("reassign ok")
