"""Scaling trends from alert emails.

Reads the classified alert items (see outlook_feed.items_from_rows), keeps the ones that mean "a limit was hit"
(disk, CPU, memory, database space and connections, out-of-memory pods, node pressure), builds a daily trend for
each resource and says what kind of scaling would help. Everything is rule-based and local. The input is alert
emails only, so it shows where limits are being hit, not real utilisation.
"""
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

import alert_intel

# Alert kinds that point at a capacity limit, and the plain name of the limit.
CAPACITY = {"disk": "Disk space", "cpu": "CPU", "memory": "Memory", "db_tempdb": "Database temp space",
            "db_log_full": "Database log space", "db_conn": "Database connections", "k8s_node": "Cluster nodes",
            "k8s_pod": "Pod memory"}
OOM_RE = re.compile(r"oomkill|out of memory|\boom\b|evicted|memory limit", re.I)
DB_RE = re.compile(r"(?<![a-z])(db|sql|mssql|rds|postgres|pg|mysql|aurora|oracle|trdb|rdb)(?![a-z])|mssql|sqlserver", re.I)
K8S_RE = re.compile(r"eks|k8s|kube|\bpod\b|node|ecs|fargate", re.I)
POD_RE = re.compile(r"\bpod[/ :]+([a-z0-9][a-z0-9.-]{3,})", re.I)
EPISODE_GAP = timedelta(hours=6)
SEV_RANK = {"Critical": 0, "High": 1, "Warning": 2, "Info": 3, "Resolved": 9}

# What kind of scaling, in plain words.
TYPES = {
    "storage": "Add storage",
    "vertical": "Bigger machine (scale up)",
    "horizontal": "More machines (scale out)",
    "scheduled": "Scale on a schedule",
    "limits": "Raise limits",
    "tune": "Tune first, then size",
    "none": "No scaling needed yet",
}


def _pct(it):
    m = alert_intel.PCT_RE.search(f"{it.get('subject', '')}\n{it.get('preview', '')}")
    if not m:
        return None
    v = float(m.group(1))
    return v if 0 < v <= 100 else None


def _slope(points):
    """Least-squares slope of (x, y) pairs; None with fewer than 4 points or no spread in x."""
    n = len(points)
    if n < 4:
        return None, None
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points)
    if not sxx:
        return None, None
    b = sum((x - mx) * (y - my) for x, y in points) / sxx
    return b, my - b * mx


def collect(items, env_map=(), account_of=None):
    """Capacity alerts as flat records, newest first. account_of(item) -> account name."""
    out = []
    for it in items:
        if it.get("category") != "Alert":
            continue
        e = alert_intel.enrich(it, env_map, ())
        kind = e["kind"]
        if kind not in CAPACITY:
            continue
        text = f"{it.get('subject', '')}\n{it.get('preview', '')}"
        if kind == "k8s_pod" and not OOM_RE.search(text):
            continue  # a crashing pod is a bug, not a capacity problem
        if it["severity"] != "Resolved" and SEV_RANK.get(it["severity"], 3) > SEV_RANK.get(e["floor"], 3):
            it = {**it, "severity": e["floor"]}
        res = e["resource"]
        if kind == "k8s_pod":
            res = next((m.group(1) for m in POD_RE.finditer(text)
                        if not re.fullmatch(r"oomkilled|evicted|crashloopbackoff|failed|restarting|status", m.group(1), re.I)), res)
        out.append({
            "t": datetime.fromisoformat(it["received"]), "kind": kind, "env": e["env"], "res": res,
            "pct": _pct(it), "sev": it["severity"], "subject": it["subject"], "link": it.get("link", ""),
            "acct": (account_of(it) if account_of else "") or "", "text": text,
        })
    out.sort(key=lambda r: r["t"])
    return out


def _episodes(recs):
    """Group firing alerts that are less than 6 h apart; a Resolved mail closes the episode."""
    eps, cur = [], None
    for r in recs:
        if r["sev"] == "Resolved":
            if cur and not cur["end"]:
                cur["end"] = r["t"]
            continue
        if cur and (cur["end"] is None and r["t"] - cur["last"] <= EPISODE_GAP):
            cur["last"] = r["t"]; cur["n"] += 1
            cur["peak_pct"] = max([v for v in (cur["peak_pct"], r["pct"]) if v is not None], default=None)
            continue
        cur = {"start": r["t"], "last": r["t"], "end": None, "n": 1, "peak_pct": r["pct"]}
        eps.append(cur)
    return eps


def _role(res, kind, text):
    if kind in ("k8s_node", "k8s_pod"):
        return "k8s"
    if kind.startswith("db_") or DB_RE.search(res or "") or DB_RE.search(text):
        return "db"
    if K8S_RE.search(res or "") or K8S_RE.search(text):
        return "k8s"
    return "app"


def _fmt_days(d):
    return "less than a day" if d < 1 else f"about {round(d)} day{'s' if round(d) != 1 else ''}"


def _advise(c):
    """c: candidate facts. Returns (type key, headline, plain reasons list, urgency 0-3)."""
    kind, role, eps, days = c["kind"], c["role"], c["episodes"], c["active_days"]
    trend, why, n = c["trend"], [], c["alerts"]
    rising = trend in ("rising", "new")
    long_eps = sum(1 for e in c["ep_hours"] if e >= 2)
    urgency = 0
    key, head = "none", ""

    if kind == "disk":
        key = "storage"
        if c["to_full"] is not None:
            why.append(f"The disk is filling by about {c['slope']:.2f} points a day. At that speed it is full in {_fmt_days(c['to_full'])}.")
            urgency = 3 if c["to_full"] < 14 else 2 if c["to_full"] < 45 else 1
            for f in (0.25, 0.5, 1.0):
                lasts = ((1 + f) * 100 - c["last_pct"]) / c["slope"]
                if lasts >= 90 or f == 1.0:
                    why.append(f"Extending the volume by {int(f * 100)}% would last {_fmt_days(lasts)} at this speed.")
                    break
            head = "Extend the volume, and find what is growing"
        else:
            head = "Extend the volume if cleaning up does not free enough"
            why.append(f"It alerted {n} time{'s' if n != 1 else ''} on {days} day{'s' if days != 1 else ''}"
                       + (f", up to {c['peak']:.0f}% full." if c["peak"] else "."))
            urgency = 2 if (rising or days >= 3) else 1
        why.append("Clear old logs, temp files and backups first. If the space comes back within weeks, it is real growth and needs more disk.")
    elif kind == "cpu":
        if role == "db":
            key, head = "vertical", "Move the database to a bigger instance class, and check the top queries"
            why.append("A database is a single machine, so more CPU means a bigger instance (or a read replica for read-heavy load).")
        elif role == "k8s":
            key, head = "horizontal", "Add replicas or nodes, and set an autoscaling rule on CPU"
            why.append("Work in a cluster can be spread out, so more pods or nodes (HPA and cluster autoscaler) is the usual fix.")
        else:
            key, head = "horizontal", "Put the service behind an Auto Scaling group with a CPU rule, or add one more instance"
            why.append("Application servers can usually share the load, so adding a machine beats growing a single one.")
        if c["peak_hours"] and days >= 3:
            key, head = "scheduled", "Scale on a schedule around the busy hours"
            why.append(f"The alerts cluster around {c['peak_hours_text']}, so extra capacity only needs to be there then.")
        if long_eps:
            why.append(f"{long_eps} of {len(eps)} episodes lasted 2 hours or more, so it is sustained load, not a short spike.")
            urgency = max(urgency, 2)
        elif eps:
            why.append("Most episodes are short. A job or one heavy query may be the cause, so look at that before buying capacity.")
            if key != "scheduled":
                key, head = "tune", "Find the job or query behind the spikes before adding capacity"
        urgency = max(urgency, 2 if rising and days >= 3 else 1)
    elif kind == "memory":
        if role == "db":
            key, head = "vertical", "Move to an instance with more memory, and review the memory limit setting"
            why.append("Databases keep what they can in memory, so a bigger memory size is the direct fix.")
        elif role == "k8s":
            key, head = "limits", "Raise the pod memory request and limit"
            why.append("In a cluster, memory is set per pod. Raise it, then add replicas if the load keeps growing.")
        else:
            key, head = "vertical", "Move to an instance with more memory, or restart to rule out a leak"
            why.append("If memory climbs steadily after each restart it is a leak, so fix that before resizing.")
        if c["slope"] and c["slope"] > 0.3:
            why.append(f"Usage is rising by about {c['slope']:.1f} points a day.")
        urgency = 2 if (rising or days >= 3) else 1
    elif kind == "k8s_pod":
        key, head = "limits", "Raise the memory limit of the pod that gets killed"
        why.append("Pods are being killed for running out of memory. Compare actual use with the limit and raise the limit with some headroom.")
        urgency = 2 if days >= 2 else 1
    elif kind == "k8s_node":
        key, head = "horizontal", "Add nodes: raise the node group maximum or let the autoscaler grow it"
        why.append("Node pressure or autoscaler messages mean the cluster has too little room. More nodes, or larger ones if single pods are big, gives it room.")
        urgency = 2 if (rising or days >= 2) else 1
    elif kind == "db_tempdb":
        key, head = "storage", "Give tempdb more files and disk space, then find the heavy queries"
        why.append("Add equal-sized tempdb files and room on its drive. If one query causes it, fixing that is cheaper.")
        urgency = 2 if days >= 2 else 1
    elif kind == "db_log_full":
        key, head = "storage", "Fix the log backup first, then give the log drive more room"
        why.append("A full log is usually a missed log backup. Add disk only if the log is large even with working backups.")
        urgency = 3 if days >= 2 else 2
    elif kind == "db_conn":
        key, head = "horizontal", "Use a connection pool or RDS Proxy, and add a read replica for read-heavy traffic"
        why.append("Connection failures mean too many clients for one server. Pooling and read replicas spread the load before a bigger instance is needed.")
        urgency = 2 if days >= 2 else 1

    if len(eps) <= 1 and days <= 1 and key not in ("none",) and urgency < 3:
        why.append("It happened only once so far. Watch it before spending money.")
        urgency = min(urgency, 1)
        if kind in ("cpu", "memory"):
            key, head = "none", "Watch it. One alert is not a trend"
    if c["open"] and urgency < 3 and c["worst"] in ("Critical", "High"):
        urgency += 1
        why.append("It is still open now at " + c["worst"] + " level.")
    if key == "none":
        urgency = min(urgency, 1)
    if c["env"] != "Production":
        urgency = min(urgency, 2)  # only production gets "act now"
    return key, head, why, min(urgency, 3)


def _bucket(t, tz_min):
    return (t + timedelta(minutes=tz_min))


def analyze(recs, days=30, tz_min=0, now=None):
    """tz_min: minutes to ADD to UTC to get the viewer's local time (IST = 330)."""
    now = now or datetime.now(timezone.utc)
    start_day = (_bucket(now, tz_min) - timedelta(days=days - 1)).date()
    day_list = [start_day + timedelta(days=i) for i in range(days)]
    didx = {d: i for i, d in enumerate(day_list)}
    recs = [r for r in recs if _bucket(r["t"], tz_min).date() in didx]

    groups = {}
    for r in recs:
        groups.setdefault((r["env"], r["res"] or "(no name in the email)", r["kind"]), []).append(r)

    fleet_daily = {k: [0] * days for k in CAPACITY}
    hours = [0] * 24
    for r in recs:
        if r["sev"] == "Resolved":
            continue
        fleet_daily[r["kind"]][didx[_bucket(r["t"], tz_min).date()]] += 1
        hours[_bucket(r["t"], tz_min).hour] += 1

    cands = []
    for (env, res, kind), rs in groups.items():
        firing = [r for r in rs if r["sev"] != "Resolved"]
        if not firing:
            continue
        daily = [0] * days
        pct_by_day = {}
        for r in firing:
            i = didx[_bucket(r["t"], tz_min).date()]
            daily[i] += 1
            if r["pct"] is not None:
                pct_by_day[i] = max(pct_by_day.get(i, 0), r["pct"])
        half = days // 2
        a, b = sum(daily[:half]), sum(daily[half:])
        trend = ("new" if a == 0 and b > 0 and sum(1 for x in daily if x) >= 2
                 else "rising" if b >= max(2, a * 1.5) and b - a >= 2
                 else "falling" if a >= max(2, b * 1.5) and a - b >= 2
                 else "steady")
        if len(firing) == 1:
            trend = "once"
        slope, icpt = _slope(sorted(pct_by_day.items()))
        last_pct = pct_by_day[max(pct_by_day)] if pct_by_day else None
        to_full = None
        if slope and slope > 0.05 and last_pct:
            fit_now = max(last_pct, icpt + slope * (days - 1))
            to_full = max(0.0, (100 - min(fit_now, 100)) / slope)
        eps = _episodes(rs)
        ep_hours = [((e["end"] or e["last"]) - e["start"]).total_seconds() / 3600 for e in eps]
        hh = Counter(_bucket(r["t"], tz_min).hour for r in firing)
        peak = []
        if len(firing) >= 5:
            top = [h for h, c in hh.most_common() if c >= max(2, 0.25 * len(firing))]
            if top and sum(hh[h] for h in top) >= 0.6 * len(firing) and len(top) <= 8:
                peak = sorted(top)
        latest = rs[-1]
        is_open = latest["sev"] != "Resolved"
        worst = min((r["sev"] for r in firing), key=lambda s: SEV_RANK.get(s, 5))
        role = _role(res if not res.startswith("(") else "", kind, " ".join(r["text"] for r in firing[-3:]))
        acct = Counter(r["acct"] for r in rs if r["acct"]).most_common(1)
        c = {"env": env, "res": res, "kind": kind, "label": CAPACITY[kind], "role": role, "account": acct[0][0] if acct else "",
             "alerts": len(firing), "episodes": eps, "active_days": sum(1 for x in daily if x), "daily": daily,
             "trend": trend, "slope": slope if slope and slope > 0 else None, "to_full": to_full, "last_pct": last_pct,
             "peak": max(pct_by_day.values()) if pct_by_day else None, "ep_hours": ep_hours, "peak_hours": peak,
             "peak_hours_text": _hours_text(peak), "open": is_open, "worst": worst}
        key, head, why, urgency = _advise(c)
        cands.append({
            "env": env, "env_short": alert_intel.ENV_SHORT.get(env, "ENV?"), "resource": res, "kind": kind, "label": CAPACITY[kind],
            "account": c["account"], "role": role, "alerts": c["alerts"], "episodes": len(eps), "active_days": c["active_days"],
            "daily": daily, "trend": trend, "open": is_open, "worst": worst, "peak_pct": c["peak"],
            "growth_per_day": round(c["slope"], 2) if c["slope"] else None,
            "days_to_full": round(to_full, 1) if to_full is not None else None,
            "longest_hours": round(max(ep_hours), 1) if ep_hours else 0, "busy_hours": c["peak_hours_text"],
            "type": key, "type_label": TYPES[key], "headline": head, "why": why, "urgency": urgency,
            "first": min(r["t"] for r in firing).isoformat(), "last": max(r["t"] for r in firing).isoformat(),
            "latest_subject": latest["subject"], "latest_link": latest["link"],
        })
    cands.sort(key=lambda c: (-c["urgency"], {"Production": 0}.get(c["env"], 1), -c["alerts"]))

    firing_all = [r for r in recs if r["sev"] != "Resolved"]
    types = Counter(c["type"] for c in cands if c["type"] != "none")
    return {
        "days": days, "day_labels": [d.isoformat() for d in day_list], "hours": hours,
        "fleet_daily": {CAPACITY[k]: v for k, v in fleet_daily.items() if any(v)},
        "totals": {"alerts": len(firing_all), "resources": len({(c["env"], c["resource"]) for c in cands}),
                   "act_now": sum(1 for c in cands if c["urgency"] >= 3), "plan": sum(1 for c in cands if c["urgency"] == 2),
                   "rising": sum(1 for c in cands if c["trend"] in ("rising", "new")),
                   "prod": sum(1 for c in cands if c["env"] == "Production")},
        "types": [{"type": k, "label": TYPES[k], "count": v} for k, v in types.most_common()],
        "candidates": cands, "summary": _summary(cands, firing_all, hours, days),
    }


def _hours_text(hs):
    if not hs:
        return ""
    runs, run = [], [hs[0]]
    for h in hs[1:]:
        if h == run[-1] + 1:
            run.append(h)
        else:
            runs.append(run); run = [h]
    runs.append(run)
    return ", ".join(f"{r[0]:02d}:00-{(r[-1] + 1) % 24:02d}:00" for r in runs)


def _summary(cands, firing, hours, days):
    out = []
    if not firing:
        return [f"No capacity alerts in the last {days} days, so nothing points to scaling right now."]
    out.append(f"{len(firing)} capacity alert{'s' if len(firing) != 1 else ''} in the last {days} days, from {len({(c['env'], c['resource']) for c in cands})} resource(s).")
    now_ = [c for c in cands if c["urgency"] >= 3]
    if now_:
        top = now_[0]
        out.append(f"Act now: {len(now_)} item(s). Most urgent is {top['resource']} ({top['env_short']}), {top['label'].lower()}: {top['headline'].lower()}.")
    rising = [c for c in cands if c["trend"] in ("rising", "new") and c["urgency"] >= 1]
    if rising:
        out.append("Getting worse: " + ", ".join(f"{c['resource']} ({c['label'].lower()})" for c in rising[:4]) + ".")
    soon = [c for c in cands if c["days_to_full"] is not None and c["days_to_full"] < 45]
    if soon:
        s = min(soon, key=lambda c: c["days_to_full"])
        out.append(f"Soonest to run out: {s['resource']} in {_fmt_days(s['days_to_full'])}.")
    if sum(hours) >= 8:
        busy = max(range(24), key=lambda h: hours[h])
        share = sum(hours[(busy + d) % 24] for d in range(-1, 2)) / sum(hours)
        if share >= 0.4:
            out.append(f"{round(share * 100)}% of the alerts land between {(busy - 1) % 24:02d}:00 and {(busy + 2) % 24:02d}:00 (your time), so scheduled scaling may fit.")
    return out
