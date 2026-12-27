"""Scaling analysis on made-up alert mail (no network, no Outlook)."""
import json
from datetime import datetime, timedelta, timezone
import outlook_feed, scaling

NOW = datetime(2026, 12, 27, 6, 0, tzinfo=timezone.utc)
rows = []
def add(days_ago, hour, subject, preview="", sender="prod-usea1-alertmanager@example.com"):
    t = (NOW - timedelta(days=days_ago)).replace(hour=hour, minute=5)
    rows.append({"received": int(t.timestamp()), "subject": subject, "preview": preview, "from": sender,
                 "from_name": sender.split("@")[0], "ews_id": f"id{len(rows)}", "folder": "Inbox", "is_read": True})
# 1. Disk filling: 70% -> 97% over 14 days on a prod DB server
for i in range(14):
    add(14 - i, 9, f"[Critical] Disk space low PRD-EX-DB-030 F: {70 + 2 * i}%", f"Drive F: is {70 + 2 * i}% full on PRD-EX-DB-030")
# 2. CPU on an app server, every weekday around 13:00-15:00, rising
for d in range(1, 29):
    if d % 7 in (0, 6): continue
    for h in (13, 14):
        for _ in range(1 if d <= 14 else 0):
            add(d, h, "[High] CPU above 90% on PRD-WEB-04", "High CPU 93% on PRD-WEB-04")
    if d > 14 and d % 4 == 0: add(d, 14, "[High] CPU above 90% on PRD-WEB-04", "High CPU 91% on PRD-WEB-04")
# 3. One-off memory alert on dev
add(3, 10, "[Warning] Memory 88% on dev-usea1-app-01", "Memory 88% on dev-usea1-app-01")
# 4. OOM pods in prod
for d in (2, 3, 5): add(d, 22, "Pod OOMKilled checkout-api-7d9f", "Pod checkout-api OOMKilled in eks prod-usea1")
# 5. Not capacity: crashloop, should be ignored
add(2, 8, "Pod CrashLoopBackOff on payments-4", "CrashLoopBackOff")
# 6. Resolved after episode
add(1, 9, "[OK] Resolved: Disk space low PRD-EX-DB-030 F: 60%", "Drive F: is 60% full on PRD-EX-DB-030")

items = outlook_feed.items_from_rows(rows, [], "", set())
recs = scaling.collect(items)
assert all(r["kind"] in scaling.CAPACITY for r in recs)
assert not any("CrashLoop" in r["subject"] for r in recs), "crashloop must be ignored"
out = scaling.analyze(recs, 30, 330, NOW)
json.dumps(out)  # must be serialisable
by = {(c["resource"], c["kind"]): c for c in out["candidates"]}
d = by[("PRD-EX-DB-030", "disk")]
assert d["type"] == "storage" and d["growth_per_day"] and 1.5 < d["growth_per_day"] < 2.5, d
assert d["days_to_full"] is not None and d["urgency"] >= 2, d
c = by[("PRD-WEB-04", "cpu")]
assert c["trend"] in ("rising", "new"), c["trend"]
assert c["type"] in ("scheduled", "horizontal"), c["type"]
assert c["busy_hours"] == "18:00-20:00", c["busy_hours"]  # 13:05 and 14:05 UTC are 18:35 and 19:35 IST
m = by[("dev-usea1-app-01", "memory")]
assert m["trend"] == "once" and m["type"] == "none", m
oom = [x for x in out["candidates"] if x["kind"] == "k8s_pod"]
assert oom and oom[0]["type"] == "limits", oom
assert len(out["day_labels"]) == 30 and all(len(v) == 30 for v in out["fleet_daily"].values())
assert out["candidates"][0]["urgency"] >= out["candidates"][-1]["urgency"]
print("scaling ok:", len(out["candidates"]), "candidates")
for x in out["candidates"]:
    print(f'  [{x["urgency"]}] {x["env_short"]:5} {x["resource"]:22} {x["label"]:14} {x["trend"]:8} {x["type_label"]:28} {x["headline"][:70]}')
for l in out["summary"]: print("  -", l)
