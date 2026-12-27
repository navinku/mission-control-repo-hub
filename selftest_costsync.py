"""Self-test: the container side of reading the cost-report email through a (fake) helper.  python3 selftest_costsync.py"""
import json, os, tempfile, time
from pathlib import Path
import app, costreport

HTML = ("<html><body><table><tr><th>Account</th><th>Cost</th></tr><tr><td>prod-usea1</td><td>$600</td></tr>"
        "<tr><td>dev</td><td>$300</td></tr></table></body></html>")
app.COST_FILE = Path(tempfile.mkdtemp()) / "costreport.json"
calls = []


def fake(path, body=None, timeout=10, auth=True):
    calls.append(path)
    return fake.answer


app.helper_call = fake
app._outlook_state["paired"] = True

fake.answer = (200, {"raw": "From: awscostalert@example.com\nSubject: AWS Cost Report: Last 7 Days\nContent-Type: text/html\n\n" + HTML,
                     "received": 1798000000, "from": "awscostalert@example.com", "subject": "AWS Cost Report: Last 7 Days", "how": "file(Message Sources)"})
app._cost_fetch()
p = app.cost_payload()
assert p["sync"]["state"] == "ok" and p["report"]["received"] == 1798000000 and len(p["history"]) == 1, p["sync"]
assert "subject=AWS%20Cost%20Report%3A%20Last%207%20Days" in calls[0] and "sender=&" in calls[0] and "skip=0" in calls[0], calls[0]

app._cost_fetch()                                    # the same email again must not add a second point
assert len(app.cost_payload()["history"]) == 1

fake.answer = (200, {"raw": HTML, "received": 1798600000, "from": "awscostalert@example.com", "subject": "AWS Cost Report: Last 7 Days", "how": "scripting"})
app._cost_fetch()
p = app.cost_payload()
assert len(p["history"]) == 2 and p["previous"]["received"] == 1798000000

for code, body, state in [(404, {"error": "No matching message in the last 21 days"}, "none"), (403, {"error": "not allowed"}, "error"),
                          (401, {}, "not paired"), (502, {"error": "Outlook is not running", "hint": "x"}, "error")]:
    fake.answer = (code, body); app._outlook_state["paired"] = True; app._cost_fetch()
    assert app._cost["state"] == state, (code, app._cost)
fake.answer = (200, {"raw": "nothing numeric here", "received": 1}); app._cost_fetch()
assert app._cost["state"] == "error"

app._outlook_state["paired"] = False; app._cost["at"] = 0; app.cost_sync(True)
assert app._cost["state"] == "not paired"
# first run reads the older weekly reports too (skip=1,2,3), each a different email
app.COST_FILE = Path(tempfile.mkdtemp()) / "costreport.json"; app._cost["backfill_at"] = 0; app._outlook_state["paired"] = True
import re as _re
def by_skip(path, body=None, timeout=10, auth=True):
    k = int(_re.search(r"skip=(\d+)", path).group(1))
    if k > 2:
        return 404, {"error": "No older report"}
    return 200, {"raw": HTML, "received": 1798000000 - k * 604800, "from": "a@b.c", "subject": "AWS Cost Report: Last 7 Days", "how": "file"}
app.helper_call = by_skip
app._cost_fetch()
p = app.cost_payload()
assert [h["received"] for h in p["history"]] == [1798000000 - 2 * 604800, 1798000000 - 604800, 1798000000], [h["received"] for h in p["history"]]
assert p["names"] == {k: v for k, v in app.SETTINGS["alert_account_names"].items() if k.isdigit() and len(k) == 12}
print("costsync selftest ok")
