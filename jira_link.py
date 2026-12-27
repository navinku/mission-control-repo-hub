"""Jira integration: credentials, my open tickets, ticket-to-repo matching.

Credentials are entered only on the Settings page.
  * Native macOS: token in the login Keychain (service repo-hub, account jira-token).
  * Docker: token in a RAM-only tmpfs file (/run/secrets/jira_token), gone on stop.
No environment variable is read for the Jira token. The token is never returned by the
API, never logged, and only sent over HTTPS to the configured Jira site.
Site and email (not secret) are kept in settings.json.
"""
import base64
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,9}-\d{1,7})\b")
SITE_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
JIRA_TOKEN_FILE = Path(os.environ.get("REPO_HUB_JIRA_TOKEN_FILE", "/run/secrets/jira_token"))
STOP = set("""a an and are as at be by for from in into is it of on or the to with without via not no
new add added update updated fix fixed issue issues task ticket please need needs when where after before
low high space disk server servers prod dev qa uat env environment test tests change changes request
error errors failed failure enable disable set setup create allow support use using""".split())
SCAN_TTL = 600  # seconds to cache git key scans per repo


class JiraStore:
    """Holds the Jira token in the Keychain (native) or tmpfs (Docker)."""

    def __init__(self, keychain_cls, in_docker):
        self.in_docker = in_docker
        self.kc = None if in_docker else keychain_cls(account=b"jira-token")

    def get(self):
        if self.in_docker:
            try:
                return JIRA_TOKEN_FILE.read_text().strip() or None
            except OSError:
                return None
        return self.kc.get() if self.kc and self.kc.ok else None

    def has(self):
        return bool(self.get()) if self.in_docker else bool(self.kc and self.kc.ok and self.kc.has())

    def available(self):
        return self.in_docker or bool(self.kc and self.kc.ok)

    def set(self, token):
        if self.in_docker:
            fd = os.open(JIRA_TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(token)
        else:
            self.kc.set(token)

    def clear(self):
        if self.in_docker:
            try:
                JIRA_TOKEN_FILE.unlink()
            except OSError:
                pass
        elif self.kc:
            self.kc.clear()


def clean_site(site):
    s = re.sub(r"^https://", "", str(site or "").strip().lower()).rstrip("/")
    if any(c in s for c in "/?#@:\\ "):
        raise ValueError("Jira site must be only a hostname, e.g. yourcompany.atlassian.net (no path, port or credentials)")
    if not SITE_RE.match(s) or len(s) > 253:
        raise ValueError("Jira site must be a hostname such as yourcompany.atlassian.net")
    return s


def clean_email(email):
    e = str(email or "").strip()
    if e and not re.match(r"^[^@\s]{1,64}@[^@\s]{1,253}$", e):
        raise ValueError("That does not look like an email address")
    return e


def _auth_headers(email, token):
    if email:  # Jira Cloud: email + API token (Basic)
        raw = base64.b64encode(f"{email}:{token}".encode()).decode()
        return {"Authorization": f"Basic {raw}"}
    return {"Authorization": f"Bearer {token}"}  # Jira Data Center personal access token


def _get(site, path, email, token, timeout=20):
    url = f"https://{site}{path}"
    req = urllib.request.Request(url, headers={**_auth_headers(email, token), "Accept": "application/json",
                                               "User-Agent": "repo-hub"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _post(site, path, email, token, body, timeout=30):
    req = urllib.request.Request(f"https://{site}{path}", data=json.dumps(body).encode(), method="POST",
                                 headers={**_auth_headers(email, token), "Accept": "application/json",
                                          "Content-Type": "application/json", "User-Agent": "repo-hub"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _put(site, path, email, token, body, timeout=30):
    req = urllib.request.Request(f"https://{site}{path}", data=json.dumps(body).encode(), method="PUT",
                                 headers={**_auth_headers(email, token), "Accept": "application/json",
                                          "Content-Type": "application/json", "User-Agent": "repo-hub"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        return json.loads(raw) if raw.strip() else {}


ACCOUNT_RE = re.compile(r"^[A-Za-z0-9:_.@-]{2,128}$")


def assignable_users(site, email, token, key, query="", limit=15):
    """People the ticket can be assigned to, from Jira itself. Cloud gives accountId, Data Center a user name."""
    if not KEY_RE.fullmatch(key):
        raise ValueError("bad ticket key")
    q = urllib.parse.urlencode({"issueKey": key, ("query" if email else "username"): query[:60], "maxResults": limit})
    data = _get(site, f"/rest/api/{_api(email)}/user/assignable/search?{q}", email, token)
    out = []
    for u in data if isinstance(data, list) else []:
        if u.get("active") is False or (u.get("accountType") not in (None, "atlassian")):
            continue  # skip deactivated people and app/bot accounts
        ident = u.get("accountId") if email else (u.get("name") or u.get("key"))
        if ident and ACCOUNT_RE.match(str(ident)):
            out.append({"id": str(ident), "name": str(u.get("displayName") or ident)[:80], "email": str(u.get("emailAddress") or "")[:120]})
    return out


def assign_issue(site, email, token, key, user_id):
    if not KEY_RE.fullmatch(key) or not ACCOUNT_RE.match(user_id or ""):
        raise ValueError("bad ticket key or person")
    _put(site, f"/rest/api/{_api(email)}/issue/{key}/assignee", email, token,
         {"accountId": user_id} if email else {"name": user_id})


def add_comment(site, email, token, key, text):
    body = {"body": _adf(text)} if email else {"body": text}
    _post(site, f"/rest/api/{_api(email)}/issue/{key}/comment", email, token, body)


def _adf(text):
    """Plain text -> Atlassian Document Format: one paragraph per line, '- ' lines as a bullet list."""
    content, bullets = [], []

    def flush():
        if bullets:
            content.append({"type": "bulletList", "content": [
                {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": b}]}]}
                for b in bullets]})
            bullets.clear()
    for line in text.splitlines():
        s = line.rstrip()
        if s.startswith("- "):
            bullets.append(s[2:][:2000])
            continue
        flush()
        if s:
            content.append({"type": "paragraph", "content": [{"type": "text", "text": s[:2000]}]})
    flush()
    return {"type": "doc", "version": 1, "content": content or [{"type": "paragraph", "content": []}]}


def create_issue(site, email, token, project, summary, description, labels=(), priority=None, issuetype="Task"):
    """Creates the issue assigned to the token's own user. Returns (key, url, note)."""
    me = _get(site, f"/rest/api/{_api(email)}/myself", email, token)
    fields = {"project": {"key": project}, "summary": summary[:250], "issuetype": {"name": issuetype},
              "labels": [re.sub(r"[^A-Za-z0-9_.-]", "-", l)[:60] for l in labels if l]}
    if email:  # Cloud
        fields["description"] = _adf(description)
        fields["assignee"] = {"accountId": me.get("accountId")}
    else:      # Data Center
        fields["description"] = description
        fields["assignee"] = {"name": me.get("name")}
    note = ""
    if priority:
        fields["priority"] = {"name": priority}
    try:
        res = _post(site, f"/rest/api/{_api(email)}/issue", email, token, {"fields": fields})
    except urllib.error.HTTPError as e:
        if priority and e.code == 400:  # priority not on this project's screen/scheme: retry without it
            fields.pop("priority", None)
            res = _post(site, f"/rest/api/{_api(email)}/issue", email, token, {"fields": fields})
            note = f"priority '{priority}' was not accepted, created without it"
        else:
            raise
    key = res["key"]
    return key, f"https://{site}/browse/{key}", note


def _api(email):
    return "3" if email else "2"


def verify(site, email, token):
    try:
        me = _get(site, f"/rest/api/{_api(email)}/myself", email, token)
        return True, f"Signed in to Jira as {me.get('displayName') or me.get('name') or '?'}"
    except urllib.error.HTTPError as e:
        return False, "Jira rejected these credentials" if e.code in (401, 403) else f"Jira answered HTTP {e.code}"
    except Exception as e:
        return False, f"Could not reach {site} ({type(getattr(e, 'reason', e)).__name__})"


def my_open_tickets(site, email, token, limit=100):
    jql = "assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC"
    fields = "summary,status,priority,updated,labels,components,project,issuetype"
    q = urllib.parse.urlencode({"jql": jql, "fields": fields, "maxResults": limit})
    path = f"/rest/api/3/search/jql?{q}" if email else f"/rest/api/2/search?{q}"
    data = _get(site, path, email, token)
    out = []
    for it in data.get("issues", []):
        f = it.get("fields", {})
        out.append({
            "key": it["key"],
            "summary": f.get("summary") or "",
            "status": (f.get("status") or {}).get("name", ""),
            "status_cat": ((f.get("status") or {}).get("statusCategory") or {}).get("key", ""),
            "priority": (f.get("priority") or {}).get("name", ""),
            "type": (f.get("issuetype") or {}).get("name", ""),
            "updated": (f.get("updated") or "")[:10],
            "labels": f.get("labels") or [],
            "components": [c.get("name", "") for c in f.get("components") or []],
            "project": (f.get("project") or {}).get("name", ""),
            "url": f"https://{site}/browse/{it['key']}",
        })
    return out


def _jql_id(t):
    """A host/instance/alarm name for an exact phrase search. Hyphens, dots and underscores are kept on purpose:
    Jira matches "dev-usea1-mssql-01" as written, but finds nothing once the hyphens are turned into spaces."""
    return re.sub(r'[\\"\x00-\x1f]', "", str(t or "")).strip()[:90]


def _jql_phrase(t):
    """User/alert text -> a safe JQL text phrase (no quotes, backslashes or Lucene operators)."""
    t = re.sub(r'[\\"+\-&|!(){}\[\]^~*?:/]', " ", str(t or ""))
    return re.sub(r"\s+", " ", t).strip()[:80]


def _search(site, email, token, jql, limit):
    fields = "summary,status,priority,assignee,created,updated,resolutiondate,labels"
    q = urllib.parse.urlencode({"jql": jql, "fields": fields, "maxResults": limit})
    path = f"/rest/api/3/search/jql?{q}" if email else f"/rest/api/2/search?{q}"
    return _get(site, path, email, token).get("issues", [])


def _row(site, it, why):
    f = it.get("fields", {}); st = f.get("status") or {}
    return {"key": it["key"], "summary": f.get("summary") or "", "status": st.get("name", ""),
            "open": (st.get("statusCategory") or {}).get("key") != "done",
            "priority": (f.get("priority") or {}).get("name", ""),
            "assignee": (f.get("assignee") or {}).get("displayName", "Unassigned"),
            "created": (f.get("created") or "")[:10], "updated": (f.get("updated") or "")[:10],
            "resolved": (f.get("resolutiondate") or "")[:10], "why": why, "url": f"https://{site}/browse/{it['key']}"}


def similar_tickets(site, email, token, project, ids=(), kind="", env="", days=365, limit=10, others=5):
    """Earlier tickets in `project` about THIS alert: they mention its server, instance, alarm name or domain
    (summary, description or comments). Returns {"same": [...], "others": [...]}. `others` are tickets of the
    same alert type that do not mention it; they are kept apart and never mixed into `same`. Read-only."""
    proj = re.sub(r"[^A-Z0-9_]", "", project.upper())
    ids = [x for x in dict.fromkeys(_jql_id(i) for i in ids) if len(x) >= 5][:4]
    if not proj:
        return {"same": [], "others": []}
    base = f'project = "{proj}" AND updated >= -{int(days)}d'
    order = "ORDER BY statusCategory ASC, updated DESC"
    same, seen = [], set()
    if ids:
        terms = " OR ".join(f'text ~ "\\"{i}\\""' for i in ids)
        for it in _search(site, email, token, f"{base} AND ({terms}) {order}", limit):
            low = (it.get("fields", {}).get("summary") or "").lower()
            hit = next((i for i in ids if i.lower() in low), None)
            why = f"{hit} is in the title" if hit else "named in the description or comments"
            same.append(_row(site, it, why)); seen.add(it["key"])
    oth = []
    knd = _jql_phrase(kind)
    if knd and others:
        for it in _search(site, email, token, f'{base} AND summary ~ "\\"{knd}\\"" {order}', others + len(seen)):
            if it["key"] in seen:
                continue
            f_env = f"[{env.lower()}]" in (it.get("fields", {}).get("summary") or "").lower() if env else False
            oth.append(_row(site, it, "same type of alert" + (", same environment" if f_env else "")))
            if len(oth) >= others:
                break
    return {"same": same, "others": oth}


# ---------------------------------------------------------------- matching
_scan_cache = {}
_scan_lock = threading.Lock()


def repo_keys(path, git):
    """Jira keys mentioned in branch names and recent commit subjects. Cached for SCAN_TTL."""
    now = time.time()
    with _scan_lock:
        hit = _scan_cache.get(str(path))
        if hit and now - hit[0] < SCAN_TTL:
            return hit[1]
    found = {}
    _, refs = git(path, "for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes")
    for ref in refs.splitlines():
        for k in KEY_RE.findall(ref.upper()):
            found.setdefault(k, {"branches": set(), "commits": 0})["branches"].add(ref)
    _, log = git(path, "log", "--all", "--since=180.days", "-n", "400", "--format=%s")
    for line in log.splitlines():
        for k in set(KEY_RE.findall(line)):
            found.setdefault(k, {"branches": set(), "commits": 0})["commits"] += 1
    with _scan_lock:
        _scan_cache[str(path)] = (now, found)
    return found


def _tokens(text):
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if len(t) >= 3 and not t.isdigit() and t not in STOP}


def suggest(tickets, repos, git, pr_cache, top=3):
    """repos: list of dicts with key, name, path. Returns {ticket_key: [suggestion, ...]}."""
    with ThreadPoolExecutor(max_workers=8) as ex:
        scans = dict(zip([r["key"] for r in repos], ex.map(lambda r: repo_keys(Path(r["path"]), git), repos)))
    name_tokens = {r["key"]: _tokens(r["name"]) for r in repos}
    df = {}
    for toks in name_tokens.values():
        for t in toks:
            df[t] = df.get(t, 0) + 1
    n = max(len(repos), 1)
    idf = {t: math.log(1 + n / c) for t, c in df.items()}

    result = {}
    for t in tickets:
        text = " ".join([t["summary"], " ".join(t["labels"]), " ".join(t["components"])])
        ttoks, low = _tokens(text), text.lower()
        cands = []
        for r in repos:
            score, why = 0.0, []
            ev = scans.get(r["key"], {}).get(t["key"])
            if ev:
                if ev["branches"]:
                    score += 15
                    why.append("branch " + sorted(ev["branches"])[0])
                if ev["commits"]:
                    score += min(14, 9 + ev["commits"])
                    why.append(f"{ev['commits']} commit(s) mention {t['key']}")
            for pr in pr_cache.get(r["path"], []):
                if t["key"] in (pr.get("title", "") + " " + pr.get("from", "")).upper():
                    score += 12
                    why.append(f"open PR #{pr.get('number')}")
                    break
            common = ttoks & name_tokens[r["key"]]
            if common:
                s = sum(idf.get(c, 1) for c in common)
                score += s
                why.append("words: " + ", ".join(sorted(common)))
            if len(r["name"]) >= 4 and r["name"].lower() in low:
                score += 3
                why.append(f"summary names '{r['name']}'")
            if score >= 1.5:
                cands.append({"repo": r["key"], "score": round(score, 1), "why": why,
                              "strong": bool(ev) or any(w.startswith("open PR") for w in why)})
        cands.sort(key=lambda c: (not c["strong"], -c["score"]))
        result[t["key"]] = cands[:top]
    return result
