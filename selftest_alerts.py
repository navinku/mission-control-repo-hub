"""Alert enrichment on FAKE alert subjects: environment, kind, resource, metric, grouping, related Jira."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import outlook_feed  # noqa: E402

now = int(time.time())
subjects = [
    ("CRITICAL: F: drive space low on PRD-EX-DB-030 (98% used)", "sqlmon@x.com", 60),
    ("WARNING: F: drive space low on PRD-EX-DB-030 (91% used)", "sqlmon@x.com", 7200),
    ("ALARM: \"tempdb-usage\" in Asia Pacific (Singapore) PRD-EX-DB-01", "no-reply@sns.amazonaws.com", 300),
    ("SQL Agent job failed: Nightly-Index-Maint on QA-SQL-01", "sqlagent@x.com", 900),
    ("Deadlock detected on DEV-APP-DB02", "sqlmon@x.com", 1200),
    ("[FIRING:1] KubePodCrashLooping prod-usea1-eks payments-api CrashLoopBackOff", "alertmanager@x.com", 400),
    ("SSL certificate for api.example.com expires in 7 days", "monitor@x.com", 5000),
    ("ALARM: \"cpu-high\" in US East (N. Virginia) account 100000000002", "no-reply@sns.amazonaws.com", 600),
    ("OK: \"cpu-high\" in US East (N. Virginia) account 100000000002", "no-reply@sns.amazonaws.com", 100),
    ("Transaction log full: database Orders on STG-SQL-03 (error 9002)", "sqlmon@x.com", 2000),
]
rows = [{"received": now - age, "from_name": "", "from": frm, "subject": s, "preview": "", "is_read": False,
         "folder": "Inbox", "ews_id": "AAMkAD" + "x" * 40} for s, frm, age in subjects]
tickets = [{"key": "IN-8799", "summary": "F: space low on PRD-EX-DB-030"},
           {"key": "IN-8800", "summary": "H: space low on PRD-EX-DB-01"}]
p = outlook_feed.from_helper(rows, [], [], "", set(), (), [["100000000002", "Dev"]], tickets)
print("open by category:", p["open_by_family"])
print("open by env:", p["open_by_env"], "| open by sev:", p["open_by_sev"])
for fam in p["families"]:
    gs = [g for g in p["alerts"] if g["family"] == fam]
    if gs:
        print(f"[{fam}]", " | ".join(f"{g['env_short']} {g['worst'] if g['open'] else 'Resolved'} {g['resource'] or g['kind_label']} {g['metric']}".strip() for g in gs))
print()
for g in p["alerts"]:
    print(f"{g['env']:10} {('open' if g['open'] else 'closed'):6} {g['worst']:8} {g['kind_label']:28} "
          f"res={g['resource'] or '-':22} metric={g['metric'] or '-':8} region={g['region'] or '-':14} "
          f"acct={g['account'] or '-':12} x{g['count']} related={g['related']} steps={len(g['steps'])}")
