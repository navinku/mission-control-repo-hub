#!/usr/bin/env python3
"""Host-side Kiro usage summary for Mission Control. Runs on the Mac (it needs your AWS profile; the container
never gets AWS credentials). Downloads the daily user-report CSVs, aggregates them for ONE user plus anonymous
team medians, and writes ~/.config/repo-hub/data/kiro-usage.json, which the container mounts read-only.

  python3 kiro_usage_sync.py [--profile dev] [--email you@corp.com] [--months 2]

Env overrides: KIRO_USAGE_PROFILE, KIRO_USAGE_EMAIL, KIRO_USAGE_BUCKET, KIRO_USAGE_PREFIX.
"""
import argparse, csv, datetime as dt, json, os, statistics, subprocess, sys
from collections import defaultdict
from pathlib import Path

BUCKET = os.environ.get("KIRO_USAGE_BUCKET", "kiro-usage-tracking")
PREFIX = os.environ.get("KIRO_USAGE_PREFIX", "")  # e.g. kiro-usage/AWSLogs/<account>/KiroLogs/user_report/us-east-1
OUT = Path.home() / ".config/repo-hub/data/kiro-usage.json"
CACHE = Path.home() / ".config/repo-hub/kiro-cache"
# rough price rank so suggestions can say "cheaper model" (rate vs auto = 1.0)
RATE = {"haiku": .06, "sonnet": 1.3, "opus": 2.0, "auto": 1.0, "gpt": .6, "luna": .6}


def num(v):
    try:
        return float(v or 0)
    except ValueError:
        return 0.0


def sync(profile, months):
    today = dt.date.today()
    ms = []
    y, m = today.year, today.month
    for _ in range(months):
        ms.append((y, m)); m -= 1
        if m == 0: y, m = y - 1, 12
    for y, m in ms:
        dest = CACHE / f"{y}{m:02d}"; dest.mkdir(parents=True, exist_ok=True)
        subprocess.run(["aws", "--profile", profile, "s3", "sync", f"s3://{BUCKET}/{PREFIX}/{y}/{m:02d}/", str(dest), "--quiet"],
                       check=True, timeout=600)
    return ms


def model_of(col):  # "claude_sonnet_5.5_messages" -> "claude_sonnet_5.5"
    return col.rsplit("_", 1)[0]


def build(email, months, cur):
    users = defaultdict(lambda: {"credits": 0.0, "msgs": 0.0, "days": set(), "convs": 0.0, "models": defaultdict(float), "edits": 0.0, "tools": 0.0, "clients": set()})
    mine = {"days": defaultdict(lambda: defaultdict(float)), "models": defaultdict(lambda: [0.0, 0.0]),
            "clients": defaultdict(lambda: [0.0, 0.0, 0.0]), "tools": defaultdict(float), "limit": 0, "tier": "", "overage": 0.0,
            "convs": 0.0, "msgs": 0.0, "credits": 0.0}
    for y, m in months:
        for f in sorted((CACHE / f"{y}{m:02d}").rglob("*.csv")):
            with open(f, newline="", encoding="utf-8-sig") as fh:
                for r in csv.DictReader(fh):
                    day = (r.get("Date") or "")[:10]; who = (r.get("User_Email") or r.get("UserId") or "?").lower()
                    cr, ms_, cv = num(r.get("Credits_Used")), num(r.get("Total_Messages")), num(r.get("Chat_Conversations"))
                    if day.startswith(cur):
                        u = users[who]; u["credits"] += cr; u["msgs"] += ms_; u["convs"] += cv; u["days"].add(day)
                        u["clients"].add(r.get("Client_Type") or "?")
                        for k, v in r.items():
                            if k.endswith("_credits") and k not in ("Credits_Used", "Overage_Credits_Used"): u["models"][model_of(k)] += num(v)
                            elif k.endswith("_tool_calls") and not k.endswith("_client"):
                                u["tools"] += num(v)
                                if k in ("fs_write_tool_calls", "str_replace_tool_calls", "fs_append_tool_calls"): u["edits"] += num(v)
                    if who != email.lower(): continue
                    mine["days"][day]["credits"] += cr; mine["days"][day]["msgs"] += ms_
                    if not day.startswith(cur): continue  # everything below is current-month only
                    mine["credits"] += cr; mine["msgs"] += ms_; mine["convs"] += cv
                    mine["limit"] = max(mine["limit"], num(r.get("Usage_Limit"))); mine["tier"] = r.get("Subscription_Tier") or mine["tier"]
                    mine["overage"] += num(r.get("Overage_Credits_Used"))
                    c = mine["clients"][r.get("Client_Type") or "?"]; c[0] += cr; c[1] += ms_; c[2] += cv
                    for k, v in r.items():
                        if k.endswith("_messages") and k != "Total_Messages": mine["models"][model_of(k)][0] += num(v)
                        elif k.endswith("_credits") and k not in ("Credits_Used", "Overage_Credits_Used"): mine["models"][model_of(k)][1] += num(v)
                        elif k.endswith("_tool_calls") and not k.endswith("_client"): mine["tools"][k[:-11]] += num(v)
    return users, mine


def peers(email, users):
    """Rank this user among active teammates and describe how the most efficient one works."""
    act = {w: u for w, u in users.items() if u["msgs"] >= 300 and len(u["days"]) >= 5}
    me = users.get(email.lower())
    if not me or not act: return None
    cpm = lambda u: u["credits"] / u["msgs"]
    eff = sorted(act, key=lambda w: cpm(act[w]))                  # lowest credits per message first
    spend = sorted(act, key=lambda w: -act[w]["credits"])
    def prof(w):
        u = users[w]; tot = sum(u["models"].values()) or 1
        top = sorted(u["models"].items(), key=lambda kv: -kv[1])[:3]
        return {"who": w.split("@")[0], "credits": round(u["credits"]), "messages": int(u["msgs"]), "cpm": round(cpm(u), 2),
                "msgs_per_conv": round(u["msgs"] / u["convs"], 1) if u["convs"] else 0, "active_days": len(u["days"]),
                "edits_per_100": round(u["edits"] / u["msgs"] * 100, 1), "tools_per_msg": round(u["tools"] / u["msgs"], 2),
                "clients": sorted(u["clients"]), "models": [{"model": k, "share": round(v / tot * 100)} for k, v in top]}
    n = len(eff); mw = email.lower()
    in_pool = mw in act
    rank = eff.index(mw) + 1 if in_pool else None
    best = prof(eff[0]); top5 = [prof(w) for w in eff[:5]]
    mine = prof(mw)
    tips = []
    if best["cpm"] < mine["cpm"] * .8:
        tips.append(f"{best['who']} pays {best['cpm']} credits per message. You pay {mine['cpm']}.")
    bm, mm = best["models"][0], mine["models"][0]
    if bm["model"] != mm["model"] or abs(bm["share"] - mm["share"]) > 20:
        tips.append(f"Most of their credits go to {bm['model']} ({bm['share']}%). Yours go to {mm['model']} ({mm['share']}%). Choosing the model to fit each task is the biggest saving.")
    if best["msgs_per_conv"] and abs(best["msgs_per_conv"] - mine["msgs_per_conv"]) > 3:
        tips.append(f"Their chats run {best['msgs_per_conv']} messages on average, yours {mine['msgs_per_conv']}.")
    if best["edits_per_100"] > mine["edits_per_100"] * 1.3:
        tips.append(f"They get {best['edits_per_100']} file edits per 100 messages, you get {mine['edits_per_100']}. Asking for specific changes works better than open questions.")
    if mine["tools_per_msg"] < best["tools_per_msg"] * .7:
        tips.append(f"Kiro takes {best['tools_per_msg']} actions per message for them and {mine['tools_per_msg']} for you. Letting Kiro run commands itself saves back-and-forth.")
    if not tips: tips.append("Your habits are close to the most efficient teammate's.")
    return {"pool": n, "rank_efficiency": rank, "rank_spend": spend.index(mw) + 1 if mw in spend else None,
            "percentile": round((n - rank) / max(1, n - 1) * 100) if rank else None, "me": mine, "best": best, "top": top5, "tips": tips}


def suggestions(mine, users, month_key, days_elapsed, days_in_month):
    s = []; cr, ms_, cv = mine["credits"], mine["msgs"], mine["convs"]
    cpm = cr / ms_ if ms_ else 0
    meds = [u["credits"] / u["msgs"] for u in users.values() if u["msgs"] > 50]
    med = statistics.median(meds) if meds else 0
    if mine["limit"] and days_elapsed:
        proj = cr / days_elapsed * days_in_month
        if proj > mine["limit"] * .9:
            s.append(("high", f"At this pace you will use about {proj:,.0f} of your {mine['limit']:,.0f} credits this month",
                      "Try the lighter Haiku model for quick edits and lookups, and save Sonnet or Opus for the hard problems."))
    if mine["overage"] > 0:
        s.append(("high", f"You have gone {mine['overage']:,.0f} credits over your plan", "Extra credits are billed. Send fewer messages or ask for a higher limit."))
    tot = sum(v[1] for v in mine["models"].values()) or 1
    for name, (m_, c_) in sorted(mine["models"].items(), key=lambda kv: -kv[1][1]):
        share = c_ / tot
        if name == "auto" and share > .8:
            s.append(("med", f"{share:.0%} of your credits go to the Auto model",
                      "Auto chooses the model for you, and it often picks a pricier one than the task needs. Choose Haiku yourself for quick tasks and Sonnet for coding."))
        if "opus" in name and share > .25:
            s.append(("med", f"{share:.0%} of your credits go to {name}", "Opus costs about twice as much as Auto. Keep it for design work and hard bugs."))
        break
    if cv and ms_ / cv < 4:
        s.append(("med", f"Your chats are short, only {ms_ / cv:.1f} messages on average", "Each new chat starts by sending the background again, which costs credits. Keep going in one chat when the work is related."))
    if cv and ms_ / cv > 40:
        s.append(("med", f"Your chats are very long, {ms_ / cv:.0f} messages on average", "Long chats resend a lot of history with every message. Start a fresh chat for each new task."))
    if med and cpm > med * 1.2:
        s.append(("med", f"Each message costs you {cpm:.2f} credits, the typical teammate pays {med:.2f}", "Check which model you are using and how much context the chat carries."))
    for name, (c_cr, c_m, _) in mine["clients"].items():
        if c_m > 50 and c_cr / c_m > 1.0:
            s.append(("low", f"Messages in {name} cost {c_cr / c_m:.2f} credits each", "That is where you spend the most per message. Try a cheaper model there."))
    if not s: s.append(("ok", "You are using Kiro efficiently", "Your cost per message and model choice are in line with the team."))
    return [{"level": a, "title": b, "action": c} for a, b, c in s], cpm, med


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default=os.environ.get("KIRO_USAGE_PROFILE", "dev"))
    ap.add_argument("--email", default=os.environ.get("KIRO_USAGE_EMAIL") or subprocess.run(["git", "config", "user.email"], capture_output=True, text=True).stdout.strip())
    ap.add_argument("--months", type=int, default=2)
    a = ap.parse_args()
    if not a.email: sys.exit("need --email (or git config user.email)")
    ms = sync(a.profile, a.months)
    today = dt.date.today(); cur = today.strftime("%Y-%m")
    users, mine = build(a.email, ms, cur)
    # current-month view for the headline numbers
    cm = {d: v for d, v in mine["days"].items() if d.startswith(cur)}
    cur_cr = sum(v["credits"] for v in cm.values()); cur_ms = sum(v["msgs"] for v in cm.values())
    dim = (dt.date(today.year + (today.month == 12), today.month % 12 + 1, 1) - dt.timedelta(days=1)).day
    sug, cpm, med = suggestions(mine, users, cur, today.day, dim)
    json.dump({
        "generated": dt.datetime.now().isoformat(timespec="seconds"), "user": a.email, "month": cur, "tier": mine["tier"],
        "limit": mine["limit"], "month_credits": round(cur_cr, 1), "month_messages": int(cur_ms), "overage": round(mine["overage"], 1),
        "projected": round(cur_cr / today.day * dim, 0), "credits_per_message": round(cpm, 3), "team_median_cpm": round(med, 3),
        "conversations": int(mine["convs"]), "msgs_per_conversation": round(mine["msgs"] / mine["convs"], 1) if mine["convs"] else 0,
        "active_days": len([d for d, v in mine["days"].items() if v["credits"] > 0 and d.startswith(cur)]), "team_users": len(users),
        "models": sorted(({"model": k, "messages": int(v[0]), "credits": round(v[1], 1)} for k, v in mine["models"].items() if v[0] or v[1]), key=lambda x: -x["credits"]),
        "clients": [{"client": k, "credits": round(v[0], 1), "messages": int(v[1]), "conversations": int(v[2])} for k, v in mine["clients"].items()],
        "tools": sorted(({"tool": k, "calls": int(v)} for k, v in mine["tools"].items() if v), key=lambda x: -x["calls"])[:8],
        "daily": [{"date": d, "credits": round(v["credits"], 1), "messages": int(v["msgs"])} for d, v in sorted(mine["days"].items())][-31:],
        "peers": peers(a.email, users), "suggestions": sug,
    }, (OUT.parent.mkdir(parents=True, exist_ok=True) or open(OUT, "w")), indent=1)
    OUT.chmod(0o600)
    print(f"wrote {OUT}: {cur_cr:,.0f} credits this month for {a.email}")


if __name__ == "__main__":
    main()
