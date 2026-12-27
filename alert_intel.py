"""Alert details from the alert's own subject/preview/sender: environment, region, resource,
alert kind, metric, recommended first steps, and related Jira tickets. Rule-based and local:
nothing is sent anywhere. Recommendations are generic starting points, not instructions.
"""
import re

ENV_ORDER = ["Production", "Staging", "UAT", "QA", "Dev", "CICD", "Infra", "Resold", "Unknown"]
ENV_SHORT = {"Production": "PROD", "Staging": "STG", "UAT": "UAT", "QA": "QA", "Dev": "DEV", "CICD": "CICD", "Infra": "INFRA", "Resold": "RESOLD", "Unknown": "ENV?"}

# Dashboard categories (what you scan for) and which alert kinds fall in each.
FAMILY_ORDER = ["Disk space", "Memory", "CPU", "Pods", "EKS / nodes", "Databases", "Availability",
                "Certificates", "Network / DNS", "Security", "Other"]
FAMILY_OF = {
    "disk": "Disk space", "memory": "Memory", "cpu": "CPU", "k8s_pod": "Pods", "k8s_node": "EKS / nodes",
    "db_log_full": "Databases", "db_tempdb": "Databases", "db_blocking": "Databases", "db_backup": "Databases",
    "db_job": "Databases", "db_replication": "Databases", "db_conn": "Databases",
    "down": "Availability", "cert": "Certificates", "network": "Network / DNS", "security": "Security",
    "other": "Other",
}

# Built-in environment patterns; the user's own map (Settings) is checked first.
ENV_RULES = [
    ("Production", r"(?<![a-z])(prd|prod|production|live)(?![a-z])"),
    ("Staging", r"(?<![a-z])(stg|stage|staging|preprod|pre-prod)(?![a-z])"),
    ("UAT", r"(?<![a-z])uat(?![a-z])"),
    ("QA", r"(?<![a-z])(qa|qat|test)(?![a-z])"),
    ("Dev", r"(?<![a-z])(dev|development|sandbox|sbx)(?![a-z])"),
]
REGION_RE = re.compile(r"\b((?:us|eu|ap|sa|ca|me|af|il|mx)-(?:north|south|east|west|central|northeast|southeast|southwest|northwest)-\d)\b", re.I)
REGION_NAMES = {
    "us east (n. virginia)": "us-east-1", "us east (ohio)": "us-east-2", "us west (oregon)": "us-west-2",
    "us west (n. california)": "us-west-1", "asia pacific (singapore)": "ap-southeast-1",
    "asia pacific (sydney)": "ap-southeast-2", "asia pacific (mumbai)": "ap-south-1",
    "asia pacific (tokyo)": "ap-northeast-1", "asia pacific (hong kong)": "ap-east-1",
    "europe (ireland)": "eu-west-1", "eu (ireland)": "eu-west-1", "europe (london)": "eu-west-2",
    "europe (frankfurt)": "eu-central-1", "middle east (uae)": "me-central-1",
}
ACCOUNT_RE = re.compile(r"(?<!\d)(\d{12})(?!\d)")
HOST_RE = re.compile(r"\b([A-Za-z]{2,6}(?:-[A-Za-z0-9]{2,12}){1,5})\b")
EC2_RE = re.compile(r"\b(i-[0-9a-f]{8,17})\b")
DRIVE_RE = re.compile(r"(?:\bdrive\s+([C-Z])\b|\b([C-Z]):(?:\\|\s|$)|\b([C-Z]):\s*(?:drive|space|volume))", re.I)
PCT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s?%")
NOT_HOSTS = {"re-", "fw-", "us-east", "us-west", "eu-west", "ap-southeast"}
DOMAIN_RE = re.compile(r"\b((?:[a-z0-9-]+\.)+[a-z]{2,24})\b", re.I)
KIND_FLOOR = {"down": "Critical", "db_log_full": "High", "db_replication": "High", "db_backup": "High",
              "k8s_pod": "High", "k8s_node": "High", "security": "High", "db_blocking": "Warning",
              "db_job": "Warning", "db_tempdb": "Warning", "disk": "Warning", "db_conn": "Warning"}


def _first(rx, text):
    m = rx.search(text)
    return next((g for g in m.groups() if g), None) if m else None


# kind: (label, detect regex, recommended steps). First match wins; order matters.
KINDS = [
    ("db_log_full", "Transaction log full", r"transaction log|log (file )?(is )?full|log space|log_reuse_wait|9002", [
        "Check why the log can't truncate: SELECT name, log_reuse_wait_desc FROM sys.databases;",
        "If LOG_BACKUP: run or fix the log backup job; if ACTIVE_TRANSACTION: find the open transaction (DBCC OPENTRAN).",
        "If AVAILABILITY_REPLICA: check the secondary's health and redo queue before anything else.",
        "Add space to the log drive if needed; avoid shrinking the log as a routine fix.",
    ]),
    ("db_tempdb", "tempdb pressure", r"tempdb", [
        "Find sessions using tempdb: sys.dm_db_session_space_usage / sys.dm_db_task_space_usage.",
        "Check version store growth (long-running snapshot/RCSI transactions): sys.dm_tran_active_snapshot_database_transactions.",
        "Kill or tune the offending query only after confirming the owner; restart is a last resort.",
        "Longer term: equal-size tempdb data files, enough headroom on the tempdb drive.",
    ]),
    ("db_blocking", "Blocking / deadlock", r"deadlock|blocking|blocked process|lock timeout|long[- ]running", [
        "See who blocks whom: sp_WhoIsActive or sys.dm_exec_requests (blocking_session_id).",
        "Deadlocks: pull the graph from the system_health Extended Events session.",
        "Identify the head blocker's query and owner before killing anything.",
        "Recurring: index the predicate, shorten transactions, or consider RCSI.",
    ]),
    ("db_backup", "Backup failed", r"backup.*(fail|error|did not)|(fail|error).*backup|missed backup", [
        "Open SQL Agent job history (msdb.dbo.sysjobhistory) for the exact error.",
        "Check the backup target: free space, path/share permissions, S3/URL credential expiry.",
        "Re-run the backup manually once fixed and confirm restore chain (msdb.dbo.backupset).",
    ]),
    ("db_job", "Agent / scheduled job failed", r"job .*fail|failed job|sql agent|agent job|job failure", [
        "Read the failing step's message in job history; note the step and time.",
        "Check what changed: credentials, linked servers, file paths, recent deploys.",
        "Re-run the job step manually after fixing; confirm downstream consumers.",
    ]),
    ("db_replication", "Replication / AG / log shipping", r"availability group|\bag\b|always ?on|replica|log shipping|replication|redo queue|synchroniz", [
        "Check the AG dashboard or sys.dm_hadr_database_replica_states (synchronization_state, redo/log send queue).",
        "Verify network between replicas and that the secondary isn't out of disk.",
        "Don't fail over or remove databases from the AG until the cause is known.",
    ]),
    ("db_conn", "Connection / login failures", r"login failed|cannot connect|connection (refused|timeout|failed)|too many connections|18456", [
        "Check the error state code (e.g. 18456 state) to tell wrong password vs disabled/locked account.",
        "Look for a recently rotated secret or changed connection string in the app.",
        "Check connection pool exhaustion and max connections on the server.",
    ]),
    ("disk", "Disk space", r"disk|drive|volume|free space|space low|low space|storage|filesystem|inode", [
        "Find what grew: Windows: TreeSize or Get-ChildItem -Recurse | sort Length; Linux: du -xh --max-depth=1 | sort -h.",
        "Database servers: check data/log file growth (DBCC SQLPERF(LOGSPACE)) and old backups on the same drive.",
        "Clean safe targets first: old logs, temp files, stale backups already copied off-box.",
        "If it is real growth: extend the EBS volume (aws ec2 modify-volume), then extend the partition/filesystem.",
    ]),
    ("cert", "Certificate expiry", r"certificate|\bssl\b|\btls\b|expir", [
        "Confirm the expiry date and which hostnames use the cert (openssl s_client -connect host:443 | openssl x509 -noout -dates).",
        "Renew in ACM / your CA, or check why auto-renewal (DNS validation record) failed.",
        "Deploy to every listener (ALB/CloudFront/IIS) and verify the new chain.",
    ]),
    ("k8s_pod", "Kubernetes pod failing", r"crashloop|oomkilled|imagepullbackoff|pod .*(fail|restart)|back-?off|evicted", [
        "kubectl -n <ns> describe pod <pod>  and  kubectl -n <ns> logs <pod> --previous",
        "Check recent rollouts: kubectl -n <ns> rollout history deploy/<name>; roll back if it started after a deploy.",
        "OOMKilled: compare memory limit vs actual; ImagePullBackOff: check image tag and registry access.",
    ]),
    ("k8s_node", "Kubernetes node / cluster", r"node .*(notready|not ready|pressure)|nodegroup|kubelet|cluster autoscaler|eks", [
        "kubectl get nodes; kubectl describe node <node> (look at Conditions: Disk/Memory/PID pressure).",
        "Check the node group / ASG activity in the AWS console for failed launches.",
        "Cordon and drain a bad node if workloads are affected; let the ASG replace it.",
    ]),
    ("cpu", "High CPU", r"\bcpu\b|processor|load average", [
        "Find the top consumer: Windows Task Manager/perfmon, Linux top -o %CPU; SQL: sys.dm_exec_query_stats by total_worker_time.",
        "Correlate with deploys, batch jobs or traffic spikes at the alert time.",
        "Sustained: tune the query/process or scale the instance; check CPU credits on T-class instances.",
    ]),
    ("memory", "High memory", r"memory|\bram\b|\boom\b|swap|page file", [
        "Find the top consumer: Linux ps aux --sort=-rss | head; Windows Task Manager (Commit/Working set).",
        "SQL Server: check max server memory setting and memory grants pending.",
        "Look for a leak (steady growth since last restart) before resizing.",
    ]),
    ("down", "Service down / unreachable", r"\bdown\b|unreachable|not responding|health ?check|5\d\d\b|outage|unavailable|timeout", [
        "Confirm from outside: curl -sv the endpoint; check the load balancer target health.",
        "Check service/pod status and the last 15 minutes of logs.",
        "If it started after a deploy, roll back first and investigate after.",
    ]),
    ("network", "Network / DNS", r"\bdns\b|route ?53|latency|packet loss|\bvpn\b|network", [
        "Test resolution and path: dig <name>, traceroute/mtr to the target.",
        "Check Route 53 health checks / recent record changes and VPN tunnel status.",
    ]),
    ("security", "Security finding", r"guardduty|security hub|unauthori[sz]ed|brute force|malware|suspicious|iam", [
        "Open the finding; note the resource, principal and source IP.",
        "Contain first if credentials may be exposed (disable key, isolate instance), then investigate.",
        "Follow the security incident runbook; don't delete evidence.",
    ]),
]
_KINDS = [(k, l, re.compile(rx, re.I), steps) for k, l, rx, steps in KINDS]
GENERIC = ("other", "Alert", ["Open the alert source and confirm it is still firing.",
                              "Check what changed around the alert time (deploys, jobs, traffic).",
                              "Link or create a Jira ticket if it needs follow-up."])


# Alert mailboxes are named <env>-<region>-<what>, e.g. prod-usea1-alertmanager@... . The first two parts name the account.
SENDER_PREFIX_RE = re.compile(r"(?<![a-z0-9-])(prod|prd|stg|stage|uat|qa|dev|cicd|infra)-([a-z]{2,6}\d+)(?![a-z0-9])", re.I)
SENDER_ENV = {"prod": "Production", "prd": "Production", "stg": "Staging", "stage": "Staging", "uat": "UAT", "qa": "QA",
              "dev": "Dev", "cicd": "CICD", "infra": "Infra"}


def sender_prefix(msg):
    """'prod-usea1' from prod-usea1-alertmanager@example.com (address or display name), else ''."""
    m = SENDER_PREFIX_RE.search(f"{msg.get('from') or ''}\n{msg.get('from_name') or ''}")
    return f"{m.group(1)}-{m.group(2)}".lower() if m else ""


def environment(text, user_map=(), body=None, sender=""):
    """Order: your own rules, then what the alert itself says (host, subject, text), and only then the sender's
    name. A host called mssql-uat-01 is UAT even when it reports through a prod mailbox."""
    explicit = [r[:2] for r in user_map if len(r) == 2]
    derived = [r[:2] for r in user_map if len(r) == 3]

    def first(rules, t):
        for pat, env in rules:
            try:
                if re.search(pat, t, re.I):
                    return env
            except re.error:
                continue
        return ""

    def builtin(t):
        low = t.lower()
        return next((env for env, rx in ENV_RULES if re.search(rx, low)), "")

    own = body if body is not None else text
    from_sender = f"{sender}\n{text}" if sender else text
    m = SENDER_PREFIX_RE.search(sender or "")
    return (first(explicit, text) or builtin(own) or first(derived, from_sender)
            or (SENDER_ENV.get(m.group(1).lower(), "") if m else "") or builtin(from_sender) or "Unknown")


def region(text):
    m = REGION_RE.search(text)
    if m:
        return m.group(1).lower()
    low = text.lower()
    for name, code in REGION_NAMES.items():
        if name in low:
            return code
    return ""


QUOTED_RE = re.compile(r"[\"'\u201c\u2018]([A-Za-z0-9][A-Za-z0-9_.:/\-]{5,90})[\"'\u201d\u2019]")
ALARM_RE = re.compile(r"(?:alarm|monitor|check|rule|trigger)\s*(?:name)?\s*[:=]\s*([A-Za-z0-9][A-Za-z0-9_.:/\-]{5,90})", re.I)


def identifiers(text, res):
    """What makes this alert THIS alert: the server, instance, alarm name or domain. Used to find earlier tickets
    about the same thing, never just the same type of alert."""
    ids = []
    for v in [res] + [m.group(1) for m in ALARM_RE.finditer(text)] + [m.group(1) for m in QUOTED_RE.finditer(text)]:
        v = (v or "").strip(" .:-")
        if len(v) >= 6 and v.lower() not in [i.lower() for i in ids] and not REGION_RE.fullmatch(v):
            ids.append(v)
    return ids[:4]


def resource(text):
    ec2 = EC2_RE.search(text)
    if ec2:
        return ec2.group(1)
    for m in HOST_RE.finditer(text):
        h = m.group(1)
        if REGION_RE.fullmatch(h) or h.lower() in NOT_HOSTS or re.fullmatch(r"[A-Z][A-Z0-9]{1,9}-\d+", h):
            continue  # skip regions and Jira keys
        if sum(c.isdigit() for c in h) or h.isupper():
            return h
    return ""


# Plain-words explanation per kind: (what is wrong, what to do). {r} is the resource, {m} the numbers.
PLAIN = {
    "db_log_full": ("The database's transaction log has run out of room, so writes {r}can stop working.", "Find out why the log can't clear (usually a missed log backup or a long-open transaction), fix that, then back up the log. Add disk space only as a last resort."),
    "db_tempdb": ("The temporary work area (tempdb) {r}is getting full, which slows or fails queries.", "Find the query using the most tempdb and stop or fix it. If it keeps happening, add tempdb files or space."),
    "db_blocking": ("Queries {r}are waiting on each other, so some are stuck or have been cancelled.", "Find the query at the head of the blocking chain and end or fix it. Then look at why it holds locks for so long."),
    "db_backup": ("A database backup {r}did not finish, so you may have no recent restore point.", "Read the backup job's error, fix the cause (often space, permissions or a locked file), and run the backup again today."),
    "db_job": ("A scheduled database job {r}failed.", "Open the job history to read the error, fix it, and rerun the job. Check that anything depending on it still works."),
    "db_replication": ("Database copies {r}are out of sync or one side is unhealthy.", "Check which copy is behind or disconnected and why (network, disk or a stuck process). Fix it before a failover is needed."),
    "db_conn": ("People or apps cannot log in {r}or the connection keeps failing.", "Check the error code, the account's status, and whether the server is reachable. Many failures from one source can also mean an attack."),
    "disk": ("The disk {r}{m}is almost full. When it fills up, services and databases can stop.", "Free space now (old logs, temp files, backups) or extend the volume. Then find what is growing so it does not return."),
    "cert": ("A security certificate {r}is about to expire or has expired. Users will see browser errors or connections will fail.", "Renew or replace the certificate and install it where it is used (load balancer, web server). Do it before the expiry date."),
    "k8s_pod": ("An application pod {r}keeps crashing or cannot start.", "Look at the pod's logs and events to see why (a bug, too little memory, a bad image or a missing setting), fix it, and redeploy."),
    "k8s_node": ("A Kubernetes server (node) or cluster {r}is unhealthy, so apps on it may be disrupted.", "Check the node's status and events. Replace or restart the node if it will not recover, and make sure pods move to healthy nodes."),
    "cpu": ("The server {r}{m}is working at close to its processing limit, so it may be slow.", "Find the process using the CPU. Stop or fix it, or add capacity if the load is normal growth."),
    "memory": ("The server {r}{m}is running low on memory, so it may slow down or kill programs.", "Find what is using the memory and restart or fix it. If the load is normal, give the server more memory."),
    "down": ("A service or server {r}is not responding.", "Check whether the machine and the service are running and reachable, restart the service if needed, and look at the logs from just before it stopped."),
    "network": ("There is a network or DNS problem {r}so systems may not reach each other.", "Check DNS records, routes and security rules. Find out whether it affects one system or many."),
    "security": ("A security tool reported something suspicious {r}.", "Open the finding, decide quickly whether it is real, and if so limit the damage first (disable the key or isolate the machine), then investigate."),
}
PLAIN_GENERIC = ("An alert came in {r}and needs a look.", "Open the original email, read what it says is wrong, and check the system it names.")


def plain(kind, res, metric):
    p, f = PLAIN.get(kind, PLAIN_GENERIC)
    sub = lambda t: t.replace("{r}", f"on {res} " if res else "").replace("{m}", f"({metric}) " if metric else "")
    return " ".join(sub(p).split()), " ".join(sub(f).split())


def enrich(item, user_env_map=(), jira_tickets=()):
    text = f"{item.get('subject', '')}\n{item.get('preview', '')}"
    full = f"{item.get('from_name', '')} {item.get('from', '')}\n{text}"
    kind, label, steps = GENERIC
    for k, l, rx, st in _KINDS:
        if rx.search(text):
            kind, label, steps = k, l, st
            break
    res = resource(text)
    drive = _first(DRIVE_RE, text)
    pct = PCT_RE.search(text)
    metric = " ".join(x for x in [f"{drive.upper()}:" if drive else "", f"{pct.group(1)}%" if pct else ""] if x)
    if not res and kind == "cert":
        d = DOMAIN_RE.search(text)
        res = d.group(1) if d else ""
    acct = ACCOUNT_RE.search(text)
    # Minimum severity when the sender's wording doesn't say (e.g. "[FIRING]" or no level at all).
    floor = KIND_FLOOR.get(kind, "Info")
    if pct and kind in ("disk", "cpu", "memory", "db_tempdb"):
        v = float(pct.group(1))
        floor = "Critical" if v >= 95 else "High" if v >= 85 else floor
    if kind == "cert":
        days = re.search(r"(\d+)\s*day", text, re.I)
        if days:
            floor = "Critical" if int(days.group(1)) <= 3 else "High" if int(days.group(1)) <= 14 else "Warning"
    related = []
    if res:
        rl = res.lower()
        related = [t["key"] for t in jira_tickets if rl in (t.get("summary") or "").lower()]
    return {
        "env": environment(full, user_env_map, body=text, sender=f"{item.get('from', '')} {item.get('from_name', '')}"), "region": region(text), "account": acct.group(1) if acct else "",
        "ids": identifiers(text, res), "kind": kind, "kind_label": label, "resource": res, "metric": metric, "steps": steps, "related": related,
        "plain_problem": plain(kind, res, metric)[0], "plain_fix": plain(kind, res, metric)[1],
        "os": "windows" if drive else "", "floor": floor, "family": FAMILY_OF.get(kind, "Other"),
    }
