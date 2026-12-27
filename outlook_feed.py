"""Read-only Outlook feed: categorised mail (alerts by severity) and today's calendar.

Source: files that two Power Automate flows write into a OneDrive folder, which the
OneDrive client syncs to this Mac (see FLOWS-OUTLOOK.md). Mission Control never holds a
Microsoft credential, never sends, replies, moves or deletes mail. It only reads these
files and offers "open in Outlook / join meeting / open Jira ticket" links.

  <feed>/mail/*.json      one small JSON per email (metadata + short preview)
  <feed>/calendar.json    events for today and tomorrow, overwritten every 15 min
"""
import hashlib
import json
import re
import time

import alert_intel
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

MAX_FILES = 3000
MAX_FILE_BYTES = 64 * 1024
PREVIEW_CHARS = 240
KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,9}-\d{1,7})\b")
SAFE_LINK_HOSTS = ("outlook.office.com", "outlook.office365.com", "outlook.live.com", "teams.microsoft.com",
                   "teams.live.com")
SEV_ORDER = ["Critical", "High", "Warning", "Info", "Resolved"]

# Built-in rules, checked after the user's own rules. First match wins for category.
DEFAULT_RULES = [
    # category, sub-category, where (from|subject|any), pattern (regex, case-insensitive)
    ["Jira", "", "from", r"jira@|atlassian\.net|jira\b"],
    ["Code", "Pull request", "any", r"\bpull request\b|\[gitea\]|git\.example\.com|merge request"],
    ["Code", "CI/CD", "any", r"jenkins|pipeline|build (failed|succeeded|fixed)|github actions|argocd|flux"],
    ["Alert", "Database", "any", r"\b(sql ?server|mssql|postgres|mysql|rds|aurora|oracle|database|db\d*|deadlock|tempdb|log ?shipping|always ?on|replication|backup job|dbcc|sql agent|agent job|transaction log)\b"],
    ["Alert", "Kubernetes", "subject", r"\[firing(:\d+)?\]|kubepod|crashloop|oomkilled"],
    ["Alert", "Disk", "any", r"\b(disk|drive|volume|free space|space low|low space|storage)\b"],
    ["Alert", "CPU / Memory", "any", r"\b(cpu|memory|ram|oom|load average|high utili[sz]ation)\b"],
    ["Alert", "Network / DNS", "any", r"\b(network|dns|route ?53|latency|packet loss|vpn|ssl|certificate|tls|ping)\b"],
    ["Alert", "AWS", "any", r"cloudwatch|aws notifications|amazon web services|guardduty|security hub|\bALARM:"],
    ["Alert", "Kubernetes", "any", r"\b(eks|kubernetes|k8s|pod|node ?group|crashloop|prometheus|alertmanager|grafana)\b"],
    ["Alert", "Monitoring", "any", r"datadog|pagerduty|opsgenie|zabbix|nagios|solarwinds|site24x7|new relic|uptime|statuscake|pingdom|\balert\b|\balarm\b|\bincident\b|\bis down\b|\boutage\b"],
    ["Alert", "Monitoring", "subject", r"^\s*(\*\*\s*)?(critical|warning|problem|resolved|recovery|down|ok)\s*[:!\]-]"],
    ["Calendar", "Invite", "subject", r"^(invitation|updated invitation|accepted|declined|tentative|canceled|cancelled)\b|^meeting\b"],
    ["Newsletter", "", "any", r"unsubscribe|newsletter|digest|webinar|noreply@.*marketing"],
]
SEVERITY_RULES = [
    ("Resolved", r"\b(resolved|recovered|recovery|back to normal|ok:|\bOK\b|cleared|is up|restored|closed)\b"),
    ("Critical", r"\b(critical|crit|sev ?1|p1|fatal|emergency|down|outage|unreachable|failed over|failover|panic)\b|ALARM:"),
    ("High", r"\b(high|sev ?2|p2|error|failed|failure|major|urgent)\b"),
    ("Warning", r"\b(warn|warning|sev ?3|p3|degraded|minor|threshold)\b"),
]


def _compile(rules):
    out = []
    for r in rules:
        try:
            out.append((r[0], r[1], r[2], re.compile(r[3], re.I)))
        except (re.error, IndexError, TypeError):
            continue
    return out


_SEV = [(s, re.compile(p, re.I)) for s, p in SEVERITY_RULES]


def classify(item, user_rules, my_address=""):
    frm = f"{item.get('from_name', '')} <{item.get('from', '')}>"
    subj = item.get("subject", "")
    text = f"{subj}\n{item.get('preview', '')}"
    cat, sub = None, ""
    for c, s, where, rx in _compile(user_rules) + _compile(DEFAULT_RULES):
        hay = frm if where == "from" else subj if where == "subject" else f"{frm}\n{text}"
        if rx.search(hay):
            cat, sub = c, s
            break
    if cat is None:
        to_me = my_address and my_address.lower() in (item.get("to", "") or "").lower()
        cat = "Personal" if (to_me or item.get("from")) and not re.search(r"no-?reply|do-?not-?reply|notification", frm, re.I) else "Other"
    sev = None
    if cat == "Alert":
        sev = "Info"
        for s, rx in _SEV:
            if rx.search(subj) or (s != "Resolved" and rx.search(item.get("preview", ""))):
                sev = s
                break
        if (item.get("importance") or "").lower() == "high" and sev in ("Info", "Warning"):
            sev = "High"
    return cat, sub, sev


def _outlook_link(message_id):
    if not message_id:
        return ""
    return "https://outlook.office.com/mail/deeplink/read/" + urllib.parse.quote(message_id, safe="")


def safe_link(url):
    """Allow only https links to Microsoft's own Outlook/Teams hosts (mail content is untrusted)."""
    try:
        u = urllib.parse.urlparse(str(url or ""))
    except ValueError:
        return ""
    host = (u.hostname or "").lower()
    if u.scheme == "https" and any(host == h or host.endswith("." + h) for h in SAFE_LINK_HOSTS):
        return u.geturl()
    return ""


def _parse_time(s):
    if not s:
        return None
    s = str(s).strip().replace("Z", "+00:00")
    s = re.sub(r"\.(\d{6})\d+", r".\1", s)  # Graph uses 7 fractional digits
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _clean(s, n=300):
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def _alert_signature(subject):
    """Group repeats: drop numbers, timestamps, ids and status words."""
    s = subject.lower()
    s = re.sub(r"\b(re|fw|fwd):\s*", "", s)
    s = re.sub(r"\b(resolved|recovered|ok|alarm|alert|critical|warning|high|firing|triggered|cleared)\b[:\-]?", "", s)
    s = re.sub(r"[0-9a-f]{8,}|\d+([.:/-]\d+)*", "#", s)
    return re.sub(r"[^a-z#]+", " ", s).strip()


def read_mail(feed, days, user_rules, my_address, known_tickets):
    d = Path(feed) / "mail"
    if not d.is_dir():
        return None, f"Feed folder not found: {d}"
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    files = sorted((p for p in d.glob("*.json") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)[:MAX_FILES]
    items, seen = [], set()
    for p in files:
        try:
            if p.stat().st_size > MAX_FILE_BYTES:
                continue
            raw = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        received = _parse_time(raw.get("received"))
        if not received or received < cutoff:
            continue
        mid = _clean(raw.get("id"), 400)
        if mid and mid in seen:
            continue
        seen.add(mid)
        it = {
            "id": mid,
            "received": received.isoformat(),
            "from": _clean(raw.get("from"), 200),
            "from_name": _clean(raw.get("from_name"), 120),
            "to": _clean(raw.get("to"), 400),
            "subject": _clean(raw.get("subject"), 300) or "(no subject)",
            "preview": _clean(raw.get("preview"), PREVIEW_CHARS),
            "importance": _clean(raw.get("importance"), 10),
            "unread": bool(raw.get("is_read") is False),
        }
        it["link"] = safe_link(raw.get("web_link")) or _outlook_link(mid)
        it["category"], it["sub"], it["severity"] = classify(it, user_rules, my_address)
        keys = sorted(set(KEY_RE.findall(it["subject"] + " " + it["preview"])))
        it["tickets"] = [k for k in keys if not known_tickets or k in known_tickets] or keys[:3]
        items.append(it)
    items.sort(key=lambda x: x["received"], reverse=True)
    return items, None


def group_alerts(items, env_map=(), jira_tickets=()):
    groups = {}
    for it in items:
        if it["category"] != "Alert":
            continue
        intel = alert_intel.enrich(it, env_map, jira_tickets)
        if it["severity"] != "Resolved" and SEV_ORDER.index(it["severity"]) > SEV_ORDER.index(intel["floor"]):
            it["severity"] = intel["floor"]
        # Same environment + kind + resource = one incident line, whatever the exact wording.
        sig = (intel["env"], intel["kind"], intel["resource"]) if intel["resource"] else \
              (intel["env"], intel["kind"], _alert_signature(it["subject"]))
        g = groups.get(sig)
        if not g:
            g = groups[sig] = {"sub": it["sub"], "subject": it["subject"], "count": 0, "first": it["received"],
                               "last": it["received"], "severity": it["severity"], "latest": it, "worst": it["severity"],
                               "items": [], **intel}
        if intel["metric"] and it["received"] >= g["last"]:
            g["metric"] = intel["metric"]
        for k in intel["related"]:
            if k not in g["related"]:
                g["related"].append(k)
        g["count"] += 1
        g["first"] = min(g["first"], it["received"])
        if it["received"] >= g["last"]:
            g["last"], g["latest"], g["severity"] = it["received"], it, it["severity"]
        if SEV_ORDER.index(it["severity"]) < SEV_ORDER.index(g["worst"]):
            g["worst"] = it["severity"]
        if len(g["items"]) < 10:
            g["items"].append({"received": it["received"], "subject": it["subject"], "severity": it["severity"], "link": it["link"]})
    out = list(groups.values())
    for g in out:
        g["open"] = g["severity"] != "Resolved"  # latest message decides
        g["sig"] = hashlib.sha1("|".join([g["env"], g["kind"], g["resource"] or _alert_signature(g["subject"])]).encode()).hexdigest()[:16]
        g["latest"] = {k: g["latest"][k] for k in ("subject", "preview", "link", "from_name", "from")}
    out.sort(key=lambda g: g["last"], reverse=True)  # newest first, then stable sort below
    out.sort(key=lambda g: (not g["open"], SEV_ORDER.index(g["worst"]), alert_intel.ENV_ORDER.index(g["env"])))
    return out


def read_calendar(feed, known_tickets):
    p = Path(feed) / "calendar.json"
    try:
        if p.stat().st_size > 2 * 1024 * 1024:
            return None, "calendar.json is too large"
        raw = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        age = time.time() - p.stat().st_mtime
    except FileNotFoundError:
        return None, f"Not found: {p}"
    except (OSError, json.JSONDecodeError) as e:
        return None, f"Could not read calendar.json ({type(e).__name__})"
    if isinstance(raw, dict):
        raw = raw.get("value") or raw.get("events") or []
    events = []
    for e in raw if isinstance(raw, list) else []:
        if not isinstance(e, dict):
            continue
        start, end = _parse_time(_v(e.get("start"))), _parse_time(_v(e.get("end")))
        if not start:
            continue
        subject = _clean(e.get("subject"), 200) or "(no title)"
        body = _clean(e.get("body_preview") or e.get("bodyPreview"), 2000)
        join = safe_link(e.get("join_url") or _v(e.get("onlineMeeting"), "joinUrl") or e.get("onlineMeetingUrl"))
        if not join:
            m = re.search(r"https://teams\.microsoft\.com/l/meetup-join/[^\s\"'<>]+", body)
            join = safe_link(m.group(0)) if m else ""
        events.append({
            "subject": subject,
            "start": start.isoformat(),
            "end": end.isoformat() if end else "",
            "all_day": bool(e.get("is_all_day") or e.get("isAllDay")),
            "location": _clean(_v(e.get("location"), "displayName") or e.get("location"), 120),
            "organizer": _clean(_v(e.get("organizer"), "emailAddress", "name") or e.get("organizer"), 120),
            "show_as": _clean(e.get("show_as") or e.get("showAs"), 20),
            "join": join,
            "link": safe_link(e.get("web_link") or e.get("webLink")),
            "cancelled": bool(e.get("is_cancelled") or e.get("isCancelled")) or subject.lower().startswith("canceled"),
            "tickets": sorted(set(KEY_RE.findall(subject + " " + body)) & known_tickets) if known_tickets
            else sorted(set(KEY_RE.findall(subject))),
        })
    events.sort(key=lambda x: x["start"])
    return {"events": events, "age_min": int(age // 60)}, None


def _v(x, *path):
    """Graph returns start as {"dateTime":..., "timeZone": "UTC"}; Power Automate may flatten it."""
    if not path:
        if isinstance(x, dict):
            return x.get("dateTime") or x.get("DateTime")
        return x
    for k in path:
        if not isinstance(x, dict):
            return None
        x = x.get(k)
    return x


DEFAULT_EXCLUDED_FOLDERS = {"deleted items", "junk email", "junk e-mail", "drafts", "outbox", "sent items",
                            "conversation history", "sync issues", "conflicts", "local failures",
                            "server failures", "trash", "spam"}


def ews_to_link(ews_id):
    """Outlook on the web deep link. REST ids are EWS ids with / -> - and + -> _."""
    if not ews_id or not re.fullmatch(r"[A-Za-z0-9+/=]{20,400}", ews_id):
        return ""
    rest = ews_id.replace("/", "-").replace("+", "_")
    return "https://outlook.office.com/mail/deeplink/read/" + urllib.parse.quote(rest, safe="")


def items_from_rows(mail_rows, user_rules, my_address, known_tickets, excluded_folders=()):
    """The helper's mail rows as classified items, newest first (shared by the dashboard and the scaling page)."""
    excl = DEFAULT_EXCLUDED_FOLDERS | {f.lower() for f in excluded_folders}
    items = []
    for r in mail_rows or []:
        if not isinstance(r, dict) or (r.get("folder") or "").lower() in excl:
            continue
        try:
            received = datetime.fromtimestamp(int(r.get("received") or 0), timezone.utc)
        except (ValueError, OverflowError, OSError):
            continue
        it = {
            "id": _clean(r.get("ews_id"), 400),
            "received": received.isoformat(),
            "from": _clean(r.get("from"), 200),
            "from_name": _clean(r.get("from_name"), 120),
            "to": _clean(r.get("to"), 400),
            "subject": _clean(r.get("subject"), 300) or "(no subject)",
            "preview": _clean(r.get("preview"), PREVIEW_CHARS),
            "importance": "high" if r.get("priority") in (1, 2) else "",
            "unread": not r.get("is_read", True),
            "folder": _clean(r.get("folder"), 80),
            "other_inbox": bool(r.get("other_inbox")),
            "attachment": bool(r.get("has_attachment")),
        }
        it["link"] = ews_to_link(r.get("ews_id"))
        it["category"], it["sub"], it["severity"] = classify(it, user_rules, my_address)
        keys = sorted(set(KEY_RE.findall(it["subject"] + " " + it["preview"])))
        it["tickets"] = [k for k in keys if k in known_tickets] if known_tickets else keys[:3]
        items.append(it)
    items.sort(key=lambda x: x["received"], reverse=True)
    return items


def from_helper(mail_rows, events, user_rules, my_address, known_tickets, excluded_folders=(),
                env_map=(), jira_tickets=()):
    """Shape the helper's rows into the same payload the dashboard renders."""
    items = items_from_rows(mail_rows, user_rules, my_address, known_tickets, excluded_folders)

    evs = []
    for e in events or []:
        if not isinstance(e, dict):
            continue
        try:
            start = datetime.fromtimestamp(float(e.get("start") or 0), timezone.utc)
            end = datetime.fromtimestamp(float(e.get("end") or 0), timezone.utc) if e.get("end") else None
        except (ValueError, OverflowError, OSError):
            continue
        subject = _clean(e.get("subject"), 200) or "(no title)"
        evs.append({
            "subject": subject, "start": start.isoformat(), "end": end.isoformat() if end else "",
            "all_day": bool(e.get("all_day")), "location": _clean(e.get("location"), 120),
            "join": safe_link(e.get("join_url")), "link": "",
            "cancelled": subject.lower().startswith(("canceled", "cancelled")),
            "tickets": sorted(set(KEY_RE.findall(subject)) & known_tickets) if known_tickets else sorted(set(KEY_RE.findall(subject))),
        })
    evs.sort(key=lambda x: x["start"])

    counts = {}
    for it in items:
        counts[it["category"]] = counts.get(it["category"], 0) + 1
    alerts = group_alerts(items, env_map, jira_tickets)
    by_env, by_family = {}, {}
    for g in alerts:
        g["env_short"] = alert_intel.ENV_SHORT.get(g["env"], "ENV?")
        if g["open"]:
            by_env[g["env"]] = by_env.get(g["env"], 0) + 1
            by_family[g["family"]] = by_family.get(g["family"], 0) + 1
    return {
        "counts": counts, "alerts": alerts, "open_by_env": by_env, "open_by_family": by_family,
        "families": alert_intel.FAMILY_ORDER,
        "open_by_sev": {s: sum(1 for g in alerts if g["open"] and g["worst"] == s) for s in SEV_ORDER[:4]},
        "mail": [it for it in items if it["category"] != "Alert"][:300],
        "unread": sum(1 for it in items if it["unread"]),
        "newest": items[0]["received"] if items else None,
        "calendar": {"events": evs, "age_min": 0},
    }


def payload(feed, days, user_rules, my_address, known_tickets):
    mail, merr = read_mail(feed, days, user_rules, my_address, known_tickets)
    cal, cerr = read_calendar(feed, known_tickets)
    out = {"feed": str(feed), "mail_error": merr, "calendar_error": cerr, "calendar": cal}
    if mail is not None:
        counts = {}
        for it in mail:
            counts[it["category"]] = counts.get(it["category"], 0) + 1
        alerts = group_alerts(mail)
        open_by_sev = {s: sum(1 for g in alerts if g["open"] and g["worst"] == s) for s in SEV_ORDER[:4]}
        out.update(counts=counts, alerts=alerts, open_by_sev=open_by_sev,
                   mail=[it for it in mail if it["category"] != "Alert"][:300],
                   newest=mail[0]["received"] if mail else None)
    return out
