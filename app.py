#!/usr/bin/env python3
"""Repo Hub: local-only web UI to list git repos, pull, and check open PRs.

Run:  python3 app.py [--root DIR ...] [--port 8765]
Binds to 127.0.0.1 only. Stdlib only, no installs.

Settings page (/settings):
  * Gitea token, stored in the macOS login Keychain (encrypted, this Mac only).
    It is never written to a file, never returned by any API, never logged, and
    is only ever sent over HTTPS to the configured Gitea host.
  * Folders to scan, and folders / categories to exclude.
    Stored in ~/.config/repo-hub/settings.json (no secrets, mode 0600).
"""
import argparse
import ctypes
import json
import os
import re
import hashlib
import secrets
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import alert_intel
import certcheck
import costreport
import jira_link
import outlook_feed
import scaling
import teams_notify

HERE = Path(__file__).resolve().parent
HOME = Path.home().resolve()
IN_DOCKER = os.environ.get("REPO_HUB_DOCKER") == "1"
BASE_ENV = os.environ.get("REPO_HUB_BASE")  # folder all scan roots must live in (set in Docker)
BASE = Path(BASE_ENV).resolve() if BASE_ENV else HOME
BIND = os.environ.get("REPO_HUB_BIND", "127.0.0.1")
# Names the browser may use. Anything else is refused (blocks DNS-rebinding from other sites).
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "mission-control.localhost", "navin-missioncontrol.com"} | {
    h.strip().lower() for h in os.environ.get("REPO_HUB_HOSTNAMES", "").split(",") if h.strip()}
# "/repos=/Users/me/workrepos": container path -> host path, so IDE links use real host paths
PATH_MAP = [tuple(x.split("=", 1)) for x in os.environ.get("REPO_HUB_PATH_MAP", "").split(",") if "=" in x]
SETTINGS_DIR = Path(os.environ.get("REPO_HUB_CONFIG_DIR", HOME / ".config" / "repo-hub"))
SETTINGS_FILE = SETTINGS_DIR / "settings.json"
COST_FILE = SETTINGS_DIR / "costreport.json"      # latest cost-report email, parsed (no credentials)
MAX_COST_BODY = 2_000_000
SKIP_DIRS = {"node_modules", ".terraform", "vendor", ".venv", "venv", "__pycache__", "dist", "build"}
MAX_DEPTH = 4
MAX_BODY = 8192
GIT_ENV = {
    **os.environ,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=10",
    "LC_ALL": "C",
}
SESSION_TOKEN = secrets.token_urlsafe(24)
LOCK = threading.Lock()
REPOS = {}  # id (absolute path str) -> Path
DEFAULTS = {"roots": [], "excludes": [], "gitea_host": "",
            "jira_site": "", "jira_email": "", "jira_links": {},
            "jira_alert_project": "IN", "alert_tickets": {}, "owner_name": os.environ.get("REPO_HUB_OWNER", "Me"),
            "jira_prio_map": {"Critical": "Critical", "High": "Major", "Warning": "Significant", "Info": "Minor"},
            "outlook_feed": "", "outlook_days": 7, "outlook_me": "", "outlook_rules": [],
            "outlook_exclude_folders": [], "cert_hosts": certcheck.DEFAULT_HOSTS,
            "cost_subject": "AWS Cost Report: Last 7 Days", "cost_sender": "",
            # [pattern, environment] checked before the built-in prd/qa/dev detection. Empty by default.
            "alert_env_map": [],
            # AWS account ID, or sender address / display name -> friendly name shown on alerts. Empty by default.
            # Format: "123456789012": "my-account", "alerts@example.com": "my-account-2", "Team Alerts-* DC": "ops-*"
            "alert_account_names": {}}
SETTINGS = dict(DEFAULTS)
ARGS = None
IDES = {"kiro": "Kiro", "vscode": "Visual Studio Code"}  # fixed allowlist for "Open in"


# ---------------------------------------------------------------- keychain
class Keychain:
    """macOS login Keychain via the Security framework (no argv, no files)."""

    SERVICE = b"repo-hub"

    def __init__(self, account=b"gitea-token", service=None):
        self.account = account
        self.service = service or self.SERVICE
        self.ok = False
        self._cache = None
        try:
            if sys.platform != "darwin":
                raise OSError("not macOS")
            s = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
            cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            u32, vp, cp = ctypes.c_uint32, ctypes.c_void_p, ctypes.c_char_p
            s.SecKeychainAddGenericPassword.argtypes = [vp, u32, cp, u32, cp, u32, cp, ctypes.POINTER(vp)]
            s.SecKeychainFindGenericPassword.argtypes = [
                vp, u32, cp, u32, cp, ctypes.POINTER(u32), ctypes.POINTER(vp), ctypes.POINTER(vp)]
            s.SecKeychainItemFreeContent.argtypes = [vp, vp]
            s.SecKeychainItemDelete.argtypes = [vp]
            cf.CFRelease.argtypes = [vp]
            for f in (s.SecKeychainAddGenericPassword, s.SecKeychainFindGenericPassword,
                      s.SecKeychainItemFreeContent, s.SecKeychainItemDelete):
                f.restype = ctypes.c_int32
            self._s, self._cf = s, cf
            self.ok = True
        except Exception:
            self.ok = False

    def _find(self, want_item=False):
        ln, data, item = ctypes.c_uint32(0), ctypes.c_void_p(), ctypes.c_void_p()
        rc = self._s.SecKeychainFindGenericPassword(
            None, len(self.service), self.service, len(self.account), self.account,
            ctypes.byref(ln), ctypes.byref(data), ctypes.byref(item) if want_item else None)
        return rc, ln.value, data, item

    def get(self):
        if not self.ok:
            return None
        if self._cache is not None:
            return self._cache
        rc, ln, data, _ = self._find()
        if rc != 0:
            return None
        try:
            self._cache = ctypes.string_at(data, ln).decode()
        finally:
            self._s.SecKeychainItemFreeContent(None, data)
        return self._cache

    def has(self):
        if not self.ok:
            return False
        if self._cache is not None:
            return True
        rc, _, data, _ = self._find()
        if rc == 0:
            self._s.SecKeychainItemFreeContent(None, data)
        return rc == 0

    def clear(self):
        self._cache = None
        if not self.ok:
            return
        rc, _, data, item = self._find(want_item=True)
        if rc == 0:
            self._s.SecKeychainItemFreeContent(None, data)
            self._s.SecKeychainItemDelete(item)
            self._cf.CFRelease(item)

    def set(self, value):
        if not self.ok:
            raise RuntimeError("Keychain unavailable")
        self.clear()
        raw = value.encode()
        rc = self._s.SecKeychainAddGenericPassword(
            None, len(self.service), self.service, len(self.account), self.account,
            len(raw), raw, None)
        if rc != 0:
            raise RuntimeError(f"Keychain write failed (OSStatus {rc})")
        self._cache = value


KEYCHAIN = Keychain()
JIRA = None  # set in init_jira() once IN_DOCKER is known
PR_CACHE = {}  # repo path -> last open PR list (titles/branches feed Jira matching)
_ident_cache = {}
_jira_cache = {"at": 0, "tickets": None}
JIRA_TTL = 300


TEAMS = None  # set in init_teams()


def init_teams():
    global TEAMS
    if TEAMS is None:
        TEAMS = teams_notify.TeamsStore(Keychain, IN_DOCKER)
    return TEAMS


def init_jira():
    global JIRA
    if JIRA is None:
        JIRA = jira_link.JiraStore(Keychain, IN_DOCKER)
    return JIRA


def repo_ident(path):
    """Stable key for a repo across runs and Docker: host/owner/repo from origin, else its path."""
    s = str(path)
    if s not in _ident_cache:
        _, remote = git(path, "remote", "get-url", "origin")
        parsed = parse_remote(remote)
        _ident_cache[s] = "/".join(parsed) if parsed else s
    return _ident_cache[s]


def jira_links_for(key):
    return sorted(t for t, repos in SETTINGS.get("jira_links", {}).items() if key in repos)


TOKEN_FILE = Path(os.environ.get("REPO_HUB_TOKEN_FILE", "/run/secrets/gitea_token"))


def _token_from_file():
    """Docker mode: a RAM-only tmpfs file that run-docker.sh fills after start (not in env, image or volume)."""
    try:
        return TOKEN_FILE.read_text().strip() or None
    except OSError:
        return None


def gitea_token():
    """Keychain (native), then the tmpfs token file (Docker), then GITEA_TOKEN env (headless fallback)."""
    return KEYCHAIN.get() or _token_from_file() or os.environ.get("GITEA_TOKEN")


def strip_credentials(url):
    """Drop user:password@ from a remote URL so it can never reach the page or logs."""
    return re.sub(r"^([a-z+]+://)[^/@]*@", r"\1", url or "") if "://" in (url or "") and not (url or "").startswith("ssh://") else (url or "")


# ---------------------------------------------------------------- settings
def load_settings():
    s = dict(DEFAULTS)
    try:
        d = json.loads(SETTINGS_FILE.read_text())
        for k in DEFAULTS:
            if k in d:
                s[k] = d[k]
    except (OSError, json.JSONDecodeError):
        pass
    if not s["roots"]:
        s["roots"] = ARGS.root if ARGS and ARGS.root else [str(BASE if BASE_ENV else HOME / "workrepos")]
    SETTINGS.clear()
    SETTINGS.update(s)


def save_settings():
    SETTINGS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(SETTINGS, f, indent=2)
    os.replace(tmp, SETTINGS_FILE)


HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}$")


def clean_settings(body):
    """Validate user input; raise ValueError with a message the UI can show."""
    roots, excl = [], []
    for r in body.get("roots", []):
        p = Path(str(r)).expanduser().resolve()
        if not p.is_dir():
            raise ValueError(f"Not a folder: {r}")
        if p != BASE and BASE not in p.parents:
            raise ValueError(f"Folder must be inside {BASE}: {r}")
        if p == BASE and not BASE_ENV:
            raise ValueError("Pick a folder inside your home directory, not the home directory itself")
        if str(p) not in roots:
            roots.append(str(p))
    if not roots:
        raise ValueError("At least one folder to scan is required")
    for e in body.get("excludes", []):
        e = str(e).strip()
        if not e:
            continue
        if "/" in e:
            e = str(Path(e).expanduser().resolve())
        if e not in excl:
            excl.append(e)
    host = str(body.get("gitea_host", SETTINGS["gitea_host"])).strip().lower()
    if not HOST_RE.match(host):
        raise ValueError("Gitea host must be a plain hostname such as git.example.com")
    return {"roots": roots, "excludes": excl, "gitea_host": host}


# ---------------------------------------------------------------- scanning
ASKPASS = Path(__file__).with_name("askpass.sh")


def git_env():
    """GIT_ENV, plus (when a Gitea token is held in RAM) HTTPS instead of SSH for the Gitea host.
    The token is read by a tiny askpass script from the secrets file; it is never put in an env var,
    a git config file or a command line. This avoids exposing an ssh-agent to the container."""
    env = dict(GIT_ENV)
    host = SETTINGS.get("gitea_host")
    if host and TOKEN_FILE.exists() and ASKPASS.exists() and gitea_token():
        env.update({
            "GIT_ASKPASS": str(ASKPASS),
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": f"url.https://{host}/.insteadOf",
            "GIT_CONFIG_VALUE_0": f"git@{host}:",
            "GIT_CONFIG_KEY_1": f"url.https://{host}/.insteadOf",
            "GIT_CONFIG_VALUE_1": f"ssh://git@{host}/",
        })
    return env


def git(path, *args, timeout=60):
    p = subprocess.run(
        ["git", "-C", str(path), *args],
        capture_output=True, text=True, timeout=timeout,
        env=git_env() if args and args[0] in ("fetch", "pull", "ls-remote", "push") else GIT_ENV,
    )
    return p.returncode, (p.stdout + p.stderr).strip()


def is_excluded(path, excludes):
    return path.name in excludes or str(path) in excludes


def scan(roots, excludes):
    ex = set(excludes)
    found = []
    for root in roots:
        root = Path(root).expanduser().resolve()
        if not root.is_dir():
            continue
        base_depth = len(root.parts)
        for dirpath, dirnames, _ in os.walk(root):
            d = Path(dirpath)
            if d != root and is_excluded(d, ex):
                dirnames[:] = []
                continue
            if (d / ".git").exists():
                found.append(d)
                dirnames[:] = []
                continue
            if len(d.parts) - base_depth >= MAX_DEPTH:
                dirnames[:] = []
                continue
            dirnames[:] = [x for x in dirnames if x not in SKIP_DIRS and not x.startswith(".")]
    return sorted(set(found))


def rescan():
    found = scan(SETTINGS["roots"], SETTINGS["excludes"])
    with LOCK:
        REPOS.clear()
        REPOS.update({str(p): p for p in found})


def group_of(path):
    """Top-level folder under the scan root (e.g. prod, forkrepos)."""
    for root in SETTINGS["roots"]:
        try:
            rel = path.relative_to(Path(root).expanduser().resolve())
        except ValueError:
            continue
        return rel.parts[0] if len(rel.parts) > 1 else "(root)"
    return "(other)"


def parse_remote(url):
    """Return (host, owner, repo) from ssh or https remote, else None."""
    m = re.match(r"^(?:ssh://)?(?:[\w.-]+@)?([\w.-]+)[:/](.+?)/([^/]+?)(?:\.git)?/?$", url or "")
    if not m:
        return None
    return m.group(1), m.group(2), m.group(3)


def pr_page_url(host, owner, repo):
    if host == "github.com":
        return f"https://github.com/{owner}/{repo}/pulls"
    if host == "gitlab.com":
        return f"https://gitlab.com/{owner}/{repo}/-/merge_requests"
    return f"https://{host}/{owner}/{repo}/pulls"


def host_path(path):
    s = str(path)
    for src, dst in PATH_MAP:
        if s == src or s.startswith(src.rstrip("/") + "/"):
            return dst.rstrip("/") + s[len(src.rstrip("/")):]
    return s


def repo_info(path):
    info = {"id": str(path), "name": path.name, "path": str(path), "host_path": host_path(path),
            "group": group_of(path)}
    try:
        _, branch = git(path, "rev-parse", "--abbrev-ref", "HEAD")
        _, status = git(path, "status", "--porcelain=v1", "-b")
        lines = status.splitlines()
        head = lines[0] if lines else ""
        ahead = behind = 0
        m = re.search(r"ahead (\d+)", head)
        if m:
            ahead = int(m.group(1))
        m = re.search(r"behind (\d+)", head)
        if m:
            behind = int(m.group(1))
        _, last = git(path, "log", "-1", "--format=%h|%ad|%an|%s", "--date=short")
        lh = last.split("|", 3) + ["", "", "", ""]
        _, remote = git(path, "remote", "get-url", "origin")
        parsed = parse_remote(remote)
        info.update(
            branch=branch,
            dirty=len([x for x in lines[1:] if x.strip()]),
            ahead=ahead,
            behind=behind,
            upstream="..." in head,
            last={"hash": lh[0], "date": lh[1], "author": lh[2], "subject": lh[3]},
            remote=strip_credentials(remote) if remote and not remote.startswith("fatal") else "",
            host=parsed[0] if parsed else "",
            owner=parsed[1] if parsed else "",
            repo=parsed[2] if parsed else "",
        )
        if parsed:
            info["pr_url"] = pr_page_url(*parsed)
        info["key"] = repo_ident(path)
        info["jira"] = jira_links_for(info["key"])
    except Exception as e:  # keep one bad repo from breaking the list
        info["error"] = str(e)
    return info


# ---------------------------------------------------------------- PR lookup
def http_json(url, headers, timeout=15):
    if not url.startswith("https://"):
        raise ValueError("refusing non-HTTPS request")  # token never goes over plain HTTP
    req = urllib.request.Request(url, headers={**headers, "Accept": "application/json", "User-Agent": "repo-hub"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def fetch_prs(path):
    _, remote = git(path, "remote", "get-url", "origin")
    parsed = parse_remote(remote)
    if not parsed:
        return {"error": "No parseable origin remote"}
    host, owner, repo = parsed
    page = pr_page_url(host, owner, repo)
    try:
        if host == "github.com":
            tok = os.environ.get("GITHUB_TOKEN")
            if not tok:
                return {"error": "Set GITHUB_TOKEN to list PRs", "url": page}
            data = http_json(
                f"https://api.github.com/repos/{owner}/{repo}/pulls?state=open&per_page=50",
                {"Authorization": f"Bearer {tok}"},
            )
            prs = [
                {"number": p["number"], "title": p["title"], "user": p["user"]["login"],
                 "updated": p["updated_at"][:10], "url": p["html_url"],
                 "from": p["head"]["ref"], "to": p["base"]["ref"], "draft": p.get("draft", False)}
                for p in data
            ]
            return {"prs": prs, "url": page}
        if host != SETTINGS["gitea_host"]:
            return {"error": f"{host} is not the configured Gitea host", "url": page}
        tok = gitea_token()
        if not tok:
            return {"error": "Add a Gitea token in Settings", "url": page}
        base = f"https://{host}/api/v1/repos/{owner}/{repo}"
        h = {"Authorization": f"token {tok}"}
        data = http_json(f"{base}/pulls?state=open&limit=50", h)
        meta = http_json(base, h)
        prs = [
            {"number": p["number"], "title": p["title"], "user": p["user"]["login"],
             "updated": p["updated_at"][:10], "url": p["html_url"],
             "from": p["head"]["ref"], "to": p["base"]["ref"], "draft": p.get("draft", False),
             "mergeable": p.get("mergeable")}
            for p in data
        ]
        PR_CACHE[str(path)] = prs
        return {"prs": prs, "url": page, "open_issues": meta.get("open_issues_count"),
                "open_prs": meta.get("open_pr_counter", len(prs))}
    except urllib.error.HTTPError as e:
        return {"error": f"HTTP {e.code} from {host}", "url": page}
    except Exception as e:
        return {"error": "Request failed: " + safe_reason(e), "url": page}


def safe_reason(e):
    """Short, token-free reason (DNS, TLS, timeout...). Never includes headers or URLs."""
    r = getattr(e, "reason", e)
    name = type(r).__name__
    if isinstance(r, OSError) and getattr(r, "strerror", None):
        return f"{name}: {r.strerror}"[:120]
    if "CERTIFICATE_VERIFY_FAILED" in str(r):
        return "TLS certificate not trusted (CERTIFICATE_VERIFY_FAILED)"
    return f"{name}"[:120] if name != "str" else str(r)[:120]


def verify_gitea_token(host, token):
    """Return (ok, message). Sends the token only to https://<host>."""
    try:
        me = http_json(f"https://{host}/api/v1/user", {"Authorization": f"token {token}"})
        return True, f"Signed in as {me.get('login', '?')}"
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False, "The server rejected this token"
        return False, f"Server answered HTTP {e.code}"
    except Exception as e:
        return False, f"Could not reach {host} ({safe_reason(e)})"


# ---------------------------------------------------------------- settings API
def settings_payload():
    with LOCK:
        counts = {}
        for p in REPOS.values():
            counts[group_of(p)] = counts.get(group_of(p), 0) + 1
    ex = set(SETTINGS["excludes"])
    cats = []
    for root in SETTINGS["roots"]:
        try:
            for d in sorted(Path(root).iterdir()):
                if d.is_dir() and not d.name.startswith(".") and d.name not in SKIP_DIRS:
                    cats.append({"name": d.name, "root": root, "excluded": d.name in ex or str(d) in ex,
                                 "repos": counts.get(d.name, 0)})
        except OSError:
            pass
    return {
        "roots": SETTINGS["roots"], "excludes": SETTINGS["excludes"],
        "gitea_host": SETTINGS["gitea_host"], "categories": cats,
        "docker": IN_DOCKER, "base": str(BASE),
        "token": {"stored": KEYCHAIN.has() or (IN_DOCKER and bool(_token_from_file())),
                  "env": bool(os.environ.get("GITEA_TOKEN")),
                  "keychain_ok": KEYCHAIN.ok},
        "repo_count": len(REPOS),
        "cert_hosts": SETTINGS.get("cert_hosts", certcheck.DEFAULT_HOSTS),
        "cost_subject": SETTINGS.get("cost_subject", "AWS Cost Report: Last 7 Days"), "cost_sender": SETTINGS.get("cost_sender", ""),
        "alert_env_map": SETTINGS.get("alert_env_map", []), "alert_account_names": SETTINGS.get("alert_account_names", {}), "env_names": alert_intel.ENV_ORDER,
        "outlook": {"feed": str(outlook_feed_dir()), "feed_fixed": bool(OUTLOOK_FEED_ENV),
                    "days": SETTINGS.get("outlook_days", 7), "me": SETTINGS.get("outlook_me", ""),
                    "rules": SETTINGS.get("outlook_rules", []), "default_rules": outlook_feed.DEFAULT_RULES,
                    "feed_exists": outlook_feed_dir().is_dir()},
        "owner_name": SETTINGS.get("owner_name", ""), "jira_project": SETTINGS.get("jira_alert_project", "IN"),
        "jira_prio_map": SETTINGS.get("jira_prio_map", {}),
        "jira": {"site": SETTINGS.get("jira_site", ""), "email": SETTINGS.get("jira_email", ""),
                 "stored": init_jira().has(), "available": init_jira().available()},
        "teams": {"stored": init_teams().has(), "available": init_teams().available(),
                  "host": teams_notify.where(init_teams().get())},
    }


OUTLOOK_FEED_ENV = os.environ.get("REPO_HUB_OUTLOOK_FEED")  # Docker: fixed read-only mount


def outlook_feed_dir():
    if OUTLOOK_FEED_ENV:
        return Path(OUTLOOK_FEED_ENV)
    return Path(SETTINGS.get("outlook_feed") or HOME / "OneDrive - Example" / "MissionControl")


def clean_outlook(body):
    out = {}
    if "feed" in body and not OUTLOOK_FEED_ENV:
        p = Path(str(body["feed"])).expanduser().resolve()
        if HOME not in p.parents:
            raise ValueError("Feed folder must be inside your home folder")
        out["outlook_feed"] = str(p)
    if "days" in body:
        d = int(body["days"])
        if not 1 <= d <= 31:
            raise ValueError("Days must be 1-31")
        out["outlook_days"] = d
    if "owner_name" in body:
        n = re.sub(r"[^\w .'-]", "", str(body["owner_name"]), flags=re.U).strip()[:40]
        out["owner_name"] = n
    if "jira_project" in body:
        k = str(body["jira_project"]).strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,19}", k):
            raise ValueError("Jira project key must look like IN, OPS or INFRA_2")
        out["jira_alert_project"] = k
    if "jira_prio_map" in body:
        pm = {}
        for sev in ("Critical", "High", "Warning", "Info"):
            v = str((body["jira_prio_map"] or {}).get(sev, "")).strip()
            if not re.fullmatch(r"[\w ()-]{1,30}", v):
                raise ValueError(f"Jira priority for {sev} must be a priority name such as Highest or Major")
            pm[sev] = v
        out["jira_prio_map"] = pm
    if "me" in body:
        out["outlook_me"] = jira_link.clean_email(body["me"])
    if "cert_hosts" in body:
        out["cert_hosts"] = certcheck.clean_hosts(body["cert_hosts"])
    for k, label in (("cost_subject", "Subject"), ("cost_sender", "Sender")):
        if k in body:
            v = str(body[k]).strip()
            if not ((3 if k == "cost_subject" else 0) <= len(v) <= 80) or re.search(r"[\x00-\x1f<>]", v):
                raise ValueError(f"{label} must be 3 to 80 characters")
            out[k] = v
    if "env_map" in body:
        envs = []
        for r in body["env_map"][:50]:
            if not (isinstance(r, list) and len(r) == 2):
                raise ValueError("Each environment rule needs a pattern and an environment")
            pat, env = str(r[0]).strip(), str(r[1]).strip()
            env = {"prod": "Production", "prd": "Production", "production": "Production", "stg": "Staging",
                   "stage": "Staging", "staging": "Staging", "uat": "UAT", "qa": "QA", "test": "QA",
                   "dev": "Dev", "development": "Dev", "sandbox": "Dev", "cicd": "CICD", "infra": "Infra", "resold": "Resold", "resold-example": "Resold", "unknown": "Unknown"}.get(env.lower(), env)
            if env not in alert_intel.ENV_ORDER or not pat or len(pat) > 200:
                raise ValueError(f"Environment must be one of {', '.join(alert_intel.ENV_ORDER)}")
            try:
                re.compile(pat, re.I)
            except re.error as e:
                raise ValueError(f"Bad pattern '{pat}': {e}")
            envs.append([pat, env])
        out["alert_env_map"] = envs
    if "account_names" in body:
        names = {}
        for r in body["account_names"][:60]:
            if not (isinstance(r, list) and len(r) == 2):
                raise ValueError("Each account line needs an account ID and a name")
            aid, nm = str(r[0]).strip(), str(r[1]).strip()
            m = re.search(r"<([^<>@\s]+@[^<>@\s]+)>", aid)       # accepts "Name <a@b.com>" as well as a@b.com
            aid = (m.group(1) if m else aid).lower() if (m or "@" in aid) else aid
            ok_key = (re.fullmatch(r"\d{12}", aid) or re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", aid)
                      or ("@" not in aid and re.fullmatch(r"[^\n\r<>]{3,80}", aid)))   # or a sender's display name, * allowed
            if not ok_key or not nm or len(nm) > 40:
                raise ValueError("Use a 12-digit AWS account ID, the sender's email address or the sender's display name "
                                 "(* matches any one word), then a name of up to 40 characters")
            names[aid] = nm
        out["alert_account_names"] = names
    if "rules" in body:
        rules = []
        for r in body["rules"][:50]:
            if not (isinstance(r, list) and len(r) == 4):
                raise ValueError("Each rule needs category, sub-category, field, pattern")
            cat, sub, where, pat = (str(x).strip() for x in r)
            if not cat or len(cat) > 30 or len(sub) > 40 or not pat or len(pat) > 200:
                raise ValueError("Rule too long or empty")
            if where not in ("from", "subject", "any"):
                raise ValueError("Field must be from, subject or any")
            try:
                re.compile(pat, re.I)
            except re.error as e:
                raise ValueError(f"Bad pattern '{pat}': {e}")
            rules.append([cat, sub, where, pat])
        out["outlook_rules"] = rules
    return out


# ---------------------------------------------------------------- Outlook host helper client
# The helper (a separate program on the Mac, the only thing with Outlook access) serves read-only
# summaries to ONE paired client. Our pairing secret lives only in this process's memory: a
# restart means pairing again (one Allow click on the Mac).
HELPER_URL = os.environ.get("REPO_HUB_OUTLOOK_HELPER", "http://127.0.0.1:47615").rstrip("/")
OUTLOOK_SECRET = secrets.token_hex(32)
_outlook_state = {"paired": False, "cache": None, "at": 0}
OUTLOOK_TTL = 60
CALENDAR_DAYS = 7  # today + the next 6 days (the helper caps this at 7)


def outlook_pair_code():
    d = hashlib.sha256(("pair:" + OUTLOOK_SECRET).encode()).digest()
    return "%06d" % (int.from_bytes(d[:4], "big") % 1_000_000)


def helper_call(path, body=None, timeout=10, auth=True):
    h = {"X-Mission-Control": "1", "Content-Type": "application/json"}
    if auth:
        h["Authorization"] = "Bearer " + OUTLOOK_SECRET
    req = urllib.request.Request(HELPER_URL + path, headers=h, method="POST" if body is not None else "GET",
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except ValueError:
            return e.code, {}


_cal = {"events": None, "error": None, "at": 0, "busy": False}
CAL_TTL = 300
_cal_lock = threading.Lock()


def _refresh_calendar(force=False):
    """The helper answers at once with its last calendar and refreshes in the background
    (Outlook's scripting is slow), so this never blocks the page."""
    try:
        cc, cal = helper_call(f"/calendar?days={CALENDAR_DAYS}" + ("&refresh=1" if force else ""), timeout=10)
    except Exception as e:
        _cal.update(error="Calendar request failed: " + safe_reason(e))
        return
    if cc == 401:
        _outlook_state["paired"] = False
        return
    if cc != 200:
        _cal.update(error=f"Calendar request failed ({cc})")
        return
    if cal.get("updated") or cal.get("events"):
        _cal.update(events=cal.get("events") or [], at=cal.get("updated") or time.time())
    _cal.update(error=cal.get("error"), busy=bool(cal.get("refreshing")))


_seen = {"mail": None, "calendar": None, "cal_updated": None}


def outlook_version():
    """Cheap change check for the page's live refresh: new/changed mail or calendar items."""
    if not _outlook_state["paired"]:
        return {"v": "unpaired", "paired": False}
    try:
        code, ch = helper_call("/changes", timeout=4)
    except Exception as e:
        return {"v": "down", "error": safe_reason(e)}
    if code == 401:
        _outlook_state.update(paired=False, why="The helper no longer recognises this session (it was restarted). Pair again.")
        return {"v": "unpaired", "paired": False}
    if ch.get("mail") != _seen["mail"]:
        _outlook_state["at"] = 0  # rebuild mail on next load
    if ch.get("calendar") != _seen["calendar"] and _seen["calendar"] is not None:
        _refresh_calendar(force=True)  # an event was added or changed in Outlook
    if ch.get("calendar_updated") != _seen["cal_updated"]:
        _outlook_state["at"] = 0  # helper finished a calendar refresh
    _seen.update(mail=ch.get("mail"), calendar=ch.get("calendar"), cal_updated=ch.get("calendar_updated"))
    return {"v": f"{ch.get('mail')}|{ch.get('calendar_updated')}", "paired": True,
            "refreshing": bool(ch.get("calendar_refreshing"))}


def setup_status():
    """Live checklist for the Setup page. Booleans and counts only, never a token or content."""
    try:
        helper_up = helper_call("/health", auth=False, timeout=3)[0] == 200
    except Exception:
        helper_up = False
    with LOCK:
        nrepos = len(REPOS)
    jira = init_jira()
    return {
        "docker": IN_DOCKER, "https": bool(ARGS and ARGS.tls_cert), "mtls": bool(CLIENT_PINS),
        "hostnames": sorted(h for h in ALLOWED_HOSTS if "." in h and not h[0].isdigit()),
        "roots": SETTINGS.get("roots", []), "repos": nrepos,
        "gitea_host": SETTINGS.get("gitea_host", ""), "gitea_token": bool(gitea_token()),
        "jira_site": SETTINGS.get("jira_site", ""), "jira_email": bool(SETTINGS.get("jira_email")),
        "jira_token": bool(jira.get()), "jira_project": SETTINGS.get("jira_alert_project", "IN"),
        "helper": helper_up, "paired": bool(_outlook_state["paired"]),
        "env_rules": len(SETTINGS.get("alert_env_map", [])), "owner_name": SETTINGS.get("owner_name", ""),
        "jira_prio_map": SETTINGS.get("jira_prio_map", {}),
    }


def outlook_payload(refresh=False):
    base = {"jira_site": SETTINGS.get("jira_site", ""), "code": outlook_pair_code()}
    try:
        code, health = helper_call("/health", auth=False, timeout=3)
    except Exception:
        return {**base, "helper": "down"}
    if not _outlook_state["paired"]:
        return {**base, "helper": "up", "paired": False, "error": _outlook_state.get("why")}
    _refresh_calendar(force=refresh)
    if not refresh and _outlook_state["cache"] and time.time() - _outlook_state["at"] < OUTLOOK_TTL:
        return {**_outlook_state["cache"], "calendar_loading": _cal["busy"] and _cal["events"] is None}
    days = int(SETTINGS.get("outlook_days", 7))
    try:
        mc, mail = helper_call(f"/mail?days={days}&limit=5000", timeout=45)
    except Exception as e:
        return {**base, "helper": "up", "paired": True, "error": "Mail request failed: " + safe_reason(e),
                "counts": {}, "alerts": [], "mail": [], "open_by_sev": {}, "unread": 0, "calendar": {"events": []}}
    if mc == 401:
        _outlook_state.update(paired=False, why="The helper no longer recognises this session (it was restarted). Pair again.")
        return {**base, "helper": "up", "paired": False, "error": _outlook_state["why"]}
    cal = {"events": _cal["events"] or [], "error": _cal["error"]}
    known = {t["key"] for t in (_jira_cache["tickets"] or [])}
    out = outlook_feed.from_helper(mail.get("mail"), cal.get("events"), SETTINGS.get("outlook_rules", []),
                                   SETTINGS.get("outlook_me", ""), known, SETTINGS.get("outlook_exclude_folders", []),
                                   _env_rules(), _jira_cache["tickets"] or [])
    acct_names = SETTINGS.get("alert_account_names", {})
    for g in out.get("alerts", []):
        nm = _account_for_sender(g["latest"], acct_names)
        g["account_name"] = nm or acct_names.get(g.get("account") or "", "")
        g["account_from"] = "sender" if nm else ("account id" if g["account_name"] else "")
    out.update(base, helper="up", paired=True, mail_error=mail.get("error"), calendar_error=cal.get("error"),
               alert_tickets=SETTINGS.get("alert_tickets", {}), jira_ready=bool(init_jira().has()),
               jira_project=SETTINGS.get("jira_alert_project", "IN"))
    _outlook_state.update(cache=out, at=time.time())
    return {**out, "calendar_loading": _cal["busy"] and _cal["events"] is None}


_scal = {"recs": None, "at": 0, "rows": 0}
_scal_lock = threading.Lock()
SCALING_DAYS = 30
SCALING_TTL = 600
SCALING_ROWS = 5000


def scaling_payload(tz_min=0, refresh=False):
    """Scaling trends from 30 days of alert emails. The mail is read from the Outlook helper (like the dashboard)
    and kept 10 minutes; the analysis itself is cheap and runs on every call."""
    base = {"days": SCALING_DAYS}
    if not _outlook_state["paired"]:
        return {**base, "state": "not paired"}
    with _scal_lock:
        if refresh or _scal["recs"] is None or time.time() - _scal["at"] > SCALING_TTL:
            try:
                mc, mail = helper_call(f"/mail?days={SCALING_DAYS}&limit={SCALING_ROWS}", timeout=90)
            except Exception as e:
                return {**base, "state": "error", "error": "Mail request failed: " + safe_reason(e)}
            if mc == 401:
                _outlook_state.update(paired=False, why="The helper no longer recognises this session. Pair again.")
                return {**base, "state": "not paired"}
            rows = mail.get("mail") or []
            items = outlook_feed.items_from_rows(rows, SETTINGS.get("outlook_rules", []), SETTINGS.get("outlook_me", ""),
                                                 set(), SETTINGS.get("outlook_exclude_folders", []))
            names = SETTINGS.get("alert_account_names", {})
            _scal.update(recs=scaling.collect(items, _env_rules(), lambda it: _account_for_sender(it, names)),
                         at=time.time(), rows=len(rows))
    out = scaling.analyze(_scal["recs"], SCALING_DAYS, tz_min)
    out.update(state="ok", read_at=int(_scal["at"]), emails=_scal["rows"], truncated=_scal["rows"] >= SCALING_ROWS)
    return out


def _sender_pat(addr):
    """The sender's mailbox name (the part before @) as a whole word. Outlook's local database does not always
    hold the plain address for internal senders (it can be an Exchange path or only the display name), so the
    mailbox name is matched in both the address and the display name."""
    local = addr.split("@")[0]
    return re.compile(r"(?<![a-z0-9-])" + re.escape(local) + r"(?![a-z0-9-])", re.I)


def _name_pat(key):
    """A sender display name such as 'Example Cloud Alerts-US DC' as a regex; * stands for one word (captured)."""
    body = "([A-Za-z0-9]+)".join(re.escape(p).replace(r"\ ", r"\s+") for p in key.split("*"))
    return re.compile(r"(?<![a-z0-9])" + body + r"(?![a-z0-9])", re.I)


def _addr_pat(addr):
    """An exact address, plus the mailbox name alone when that is specific enough (it has a hyphen, like
    prod-usea1-devops). A generic mailbox such as noreply is only ever matched with its full address."""
    full = re.escape(addr)
    local = addr.split("@")[0]
    if "-" in local and len(local) >= 8:
        full += "|" + _sender_pat(addr).pattern
    return re.compile(full, re.I)


def _key_pat(key):
    return _addr_pat(key) if "@" in key else _name_pat(key)


def _account_for_sender(msg, names):
    """Account name for an alert's sender, first match wins:
    1) an address or display name you listed (exact ones before ones with *), 2) the sender's own
    <env>-<region> prefix, e.g. prod-usea1-alertmanager@... -> the name you gave to prod-usea1-*, else 'prod-usea1'."""
    blob = f"{msg.get('from') or ''}\n{msg.get('from_name') or ''}"
    keys = [(k, n) for k, n in names.items() if not re.fullmatch(r"\d{12}", k)]
    for k, nm in sorted(keys, key=lambda kn: "*" in kn[0]):
        if "@" in k:
            m = True if k in blob.lower() else (_addr_pat(k).search(blob) if "@" not in (msg.get("from") or "") else None)
        else:
            m = _name_pat(k).search(blob)
        if m:
            if m is not True and "*" in nm and m.groups():
                return nm.replace("*", m.group(1).lower())
            return nm
    pre = alert_intel.sender_prefix(msg)
    if not pre:
        return ""
    for key, nm in names.items():
        if "@" in key and key.split("@")[0].startswith(pre + "-"):
            return nm
    return pre


_NAME_ENV = {"prod": "Production", "prd": "Production", "production": "Production", "stg": "Staging", "stage": "Staging",
             "staging": "Staging", "uat": "UAT", "qa": "QA", "dev": "Dev", "development": "Dev", "cicd": "CICD", "infra": "Infra"}


def _env_rules():
    """Your environment rules first, then one rule per sender listed in Alert account names whose NAME holds an
    environment word (prod-apse1, ops-production-us). Your own rules always win."""
    rules = list(SETTINGS.get("alert_env_map", []))
    for key, name in SETTINGS.get("alert_account_names", {}).items():
        if re.fullmatch(r"\d{12}", key):
            continue
        env = next((_NAME_ENV[t] for t in re.split(r"[-_ ]", name.lower()) if t in _NAME_ENV), None)
        if env:
            rules.append([_key_pat(key).pattern, env, "sender"])
    return rules


# ---------------------------------------------------------------- cost report email (read via the helper)
_cost = {"state": "idle", "detail": "", "at": 0, "busy": False, "how": ""}
COST_TTL = 600
_cost_lock = threading.Lock()


def _cost_fetch_one(skip):
    """Fetch report number `skip` (0 = newest; older ones are at least 6 days apart). Returns the helper's HTTP code."""
    subj = urllib.parse.quote(SETTINGS.get("cost_subject", "AWS Cost Report: Last 7 Days"))
    sender = urllib.parse.quote(SETTINGS.get("cost_sender", ""))
    try:
        code, r = helper_call(f"/message?subject={subj}&sender={sender}&days=45&skip={skip}&spacing=6", timeout=150)
    except Exception as e:
        _cost.update(state="error", detail="The Outlook helper did not answer: " + safe_reason(e))
        return 0
    if code == 401:
        _outlook_state["paired"] = False
        _cost.update(state="not paired", detail="Connect Outlook first (the helper forgot this session).")
    elif code == 404:
        if skip == 0:
            _cost.update(state="none", detail=r.get("error") or "No matching email found")
    elif code != 200:
        _cost.update(state="error", detail=" ".join(x for x in (r.get("error"), r.get("hint")) if x) or f"Helper answered {code}. Restart the helper if it is an old version.")
    else:
        rep = costreport.parse(r.get("raw") or "", "outlook")
        rep["received"] = int(r.get("received") or rep.get("received") or 0)
        rep["from"] = r.get("from") or rep.get("from") or ""
        if r.get("subject"):
            rep["title"] = r["subject"]
        if not rep["tables"]:
            if skip == 0:
                _cost.update(state="error", detail="The email was found but holds no table with numbers (read via %s)." % r.get("how"))
        else:
            costreport.add(COST_FILE, rep)
            if skip == 0:
                _cost.update(state="ok", detail="", how=r.get("how") or "")
    return code


def _cost_fetch():
    code = _cost_fetch_one(0)
    # first run: also read the older weekly reports, so "going up or down" is known straight away
    if code == 200 and len(costreport.load(COST_FILE)["history"]) < 4 and time.time() - _cost.get("backfill_at", 0) > 6 * 3600:
        _cost["backfill_at"] = time.time()
        for k in (1, 2, 3):
            if _cost_fetch_one(k) != 200:
                break
    _cost["at"] = time.time()


def cost_sync(force=False):
    """Fetch the newest cost-report email from Outlook (in the background). Quiet when not paired."""
    if not _outlook_state["paired"]:
        _cost.update(state="not paired", detail="Connect Outlook to load the report automatically.")
        return
    with _cost_lock:
        if _cost["busy"] or (not force and time.time() - _cost["at"] < COST_TTL):
            return
        _cost["busy"] = True

    def run():
        try:
            _cost_fetch()
        finally:
            _cost["busy"] = False
    threading.Thread(target=run, daemon=True).start()


def cost_payload():
    names = {k: v for k, v in SETTINGS.get("alert_account_names", {}).items() if re.fullmatch(r"\d{12}", k)}
    return {**costreport.load(COST_FILE), "names": names, "sync": {k: _cost[k] for k in ("state", "detail", "at", "busy", "how")},
            "subject": SETTINGS.get("cost_subject", "AWS Cost Report: Last 7 Days"), "sender": SETTINGS.get("cost_sender", "")}


ALERT_PRIORITIES = {"Critical", "Major", "Significant", "Minor", "Trivial"}


def jira_from_alert(body):
    """Create an Infrastructure (IN) ticket from an alert, assigned to me. Fields come from the
    dashboard's editable preview; nothing is sent anywhere except this Jira site."""
    store = init_jira()
    tok, site, email = store.get(), SETTINGS.get("jira_site"), SETTINGS.get("jira_email", "")
    if not (tok and site):
        return 400, {"error": "Jira is not set up (Settings)"}
    sig = str(body.get("sig", ""))
    summary = re.sub(r"\s+", " ", str(body.get("summary", ""))).strip()
    desc = str(body.get("description", "")).replace("\r", "")
    prio = str(body.get("priority", "") or "")
    if not re.fullmatch(r"[0-9a-f]{16}", sig):
        return 400, {"error": "bad alert id"}
    if not 5 <= len(summary) <= 250 or len(desc) > 20000:
        return 400, {"error": "Summary must be 5-250 characters, description at most 20,000"}
    if prio and prio not in ALERT_PRIORITIES | set(SETTINGS.get("jira_prio_map", {}).values()):
        return 400, {"error": "unknown priority"}
    existing = SETTINGS.get("alert_tickets", {}).get(sig)
    if existing and not body.get("force"):
        return 409, {"error": f"A ticket was already created for this alert: {existing}", "key": existing}
    labels = ["mission-control", "alert"] + [str(x) for x in body.get("labels", [])][:5]
    try:
        key, url, note = jira_link.create_issue(site, email, tok, SETTINGS.get("jira_alert_project", "IN"),
                                                summary, desc, labels, prio or None)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            j = json.load(e)
            detail = "; ".join(list((j.get("errors") or {}).values()) + (j.get("errorMessages") or []))[:300]
        except Exception:
            pass
        return 502, {"error": f"Jira answered HTTP {e.code}" + (f": {detail}" if detail else "")}
    except Exception as e:
        return 502, {"error": "Could not reach Jira: " + safe_reason(e)}
    SETTINGS.setdefault("alert_tickets", {})[sig] = key
    save_settings()
    _jira_cache["tickets"] = None
    _outlook_state["at"] = 0
    return 200, {"ok": True, "key": key, "url": url, "note": note}


_reassigned = {}  # ticket key -> facts, so a failed Teams post can be retried after the ticket left my list


def _jira_ctx():
    store = init_jira()
    return store.get(), SETTINGS.get("jira_site"), SETTINGS.get("jira_email", "")


def _my_tickets(tok, site, email):
    if _jira_cache["tickets"] is None:
        _jira_cache.update(tickets=jira_link.my_open_tickets(site, email, tok), at=time.time())
    return _jira_cache["tickets"]


def _jira_http_error(e, what):
    detail = ""
    try:
        j = json.load(e)
        detail = "; ".join(list((j.get("errors") or {}).values()) + (j.get("errorMessages") or []))[:200]
    except Exception:
        pass
    if e.code == 403:
        return f"Jira says you are not allowed to {what}" + (f" ({detail})" if detail else "")
    if e.code == 400:
        return "Jira refused: " + (detail or "that person cannot be assigned this ticket")
    return f"Jira answered HTTP {e.code}" + (f": {detail}" if detail else "")


def jira_assignees(key, query):
    tok, site, email = _jira_ctx()
    if not (tok and site):
        return 400, {"error": "Jira is not set up (Settings)"}
    try:
        if key not in {t["key"] for t in _my_tickets(tok, site, email)}:
            return 404, {"error": "That ticket is not in your open tickets"}
        users = jira_link.assignable_users(site, email, tok, key, query)
    except urllib.error.HTTPError as e:
        return 502, {"error": _jira_http_error(e, "look up people")}
    except Exception as e:
        return 502, {"error": "Could not reach Jira: " + safe_reason(e)}
    saved = SETTINGS.get("teams_emails", {})
    for u in users:
        u["email"] = u["email"] or saved.get(u["id"], "")
    return 200, {"ok": True, "users": users, "recent": SETTINGS.get("reassign_recent", []),
                 "teams": init_teams().has(), "me": SETTINGS.get("owner_name", "")}


def jira_reassign_draft(body):
    tok, site, email = _jira_ctx()
    key = str(body.get("key", ""))
    t = next((x for x in (_jira_cache["tickets"] or []) if x["key"] == key), None) or _reassigned.get(key)
    if not t:
        return 404, {"error": "That ticket is not in your open tickets"}
    name = re.sub(r"[<>]", "", re.sub(r"\s+", " ", str(body.get("name", ""))).strip())[:80]
    if not name:
        return 400, {"error": "Pick a person first"}
    return 200, {"ok": True, "message": teams_notify.draft(SETTINGS.get("owner_name", ""), name, key, t["summary"],
                                                           t.get("priority", ""), t.get("status", ""), str(body.get("note", "")))}


def jira_reassign(body):
    """Hand one of MY open tickets to someone else in Jira, then (optionally) post a friendly, tagged message to the
    Teams group. The Jira change stands even if Teams fails; the answer says which part worked."""
    tok, site, email = _jira_ctx()
    if not (tok and site):
        return 400, {"error": "Jira is not set up (Settings)"}
    key, uid = str(body.get("key", "")), str(body.get("id", ""))
    name = re.sub(r"[<>]", "", re.sub(r"\s+", " ", str(body.get("name", ""))).strip())[:80]
    note = re.sub(r"\s+", " ", str(body.get("note", ""))).strip()[:300]
    message = str(body.get("message", "")).replace("\r", "")[:1200]
    try:
        who_email = jira_link.clean_email(body.get("email"))
    except ValueError as e:
        return 400, {"error": str(e)}
    if not (jira_link.KEY_RE.fullmatch(key) and jira_link.ACCOUNT_RE.match(uid) and name):
        return 400, {"error": "Pick a ticket and a person"}
    resend = bool(body.get("resend"))
    out = {"ok": True, "key": key, "name": name}
    if resend:
        t = _reassigned.get(key)
        if not t or t["uid"] != uid:
            return 404, {"error": "Nothing to resend for that ticket"}
    else:
        try:
            t = next((x for x in _my_tickets(tok, site, email) if x["key"] == key), None)
            if not t:
                return 404, {"error": "That ticket is not in your open tickets"}
            jira_link.assign_issue(site, email, tok, key, uid)
        except urllib.error.HTTPError as e:
            return 502, {"error": _jira_http_error(e, "assign this ticket")}
        except Exception as e:
            return 502, {"error": "Could not reach Jira: " + safe_reason(e)}
        t = {**t, "uid": uid}
        _reassigned[key] = t
        out["jira"] = f"{key} is now assigned to {name}."
        if note:
            try:
                jira_link.add_comment(site, email, tok, key, f"Handed over to {name}. Note: {note}")
            except Exception:
                out["jira"] += " (The note could not be added as a Jira comment.)"
        _jira_cache["tickets"] = [x for x in (_jira_cache["tickets"] or []) if x["key"] != key] or None
        recent = [r for r in SETTINGS.get("reassign_recent", []) if r.get("id") != uid]
        SETTINGS["reassign_recent"] = ([{"id": uid, "name": name, "email": who_email}] + recent)[:8]
        if who_email:
            SETTINGS.setdefault("teams_emails", {})[uid] = who_email
        save_settings()
    if body.get("notify"):
        hook = init_teams().get()
        if not hook:
            out["teams"] = {"sent": False, "message": "Teams is not set up yet. Add the webhook under Settings."}
        else:
            text = message or teams_notify.draft(SETTINGS.get("owner_name", ""), name, key, t["summary"], t.get("priority", ""), t.get("status", ""), note)
            ok, msg = teams_notify.post(hook, teams_notify.card(text, name, who_email, key, f"https://{site}/browse/{key}", t.get("priority", ""), t.get("status", "")))
            if ok and not who_email:
                msg = "Posted to Teams, but " + name + " is not tagged because their work email is unknown."
            out["teams"] = {"sent": ok, "tagged": bool(ok and who_email), "message": msg, "text": text}
    return 200, out


def jira_similar(body):
    store = init_jira()
    tok, site, email = store.get(), SETTINGS.get("jira_site"), SETTINGS.get("jira_email", "")
    if not (tok and site):
        return 400, {"error": "Jira is not set up (Settings)"}
    ids = [str(x)[:90] for x in (body.get("ids") or [])[:4] if isinstance(x, str)]
    args = {k: str(body.get(k, ""))[:120] for k in ("kind", "env")}
    try:
        res = jira_link.similar_tickets(site, email, tok, SETTINGS.get("jira_alert_project", "IN"), ids=ids, **args)
        return 200, {"ok": True, "tickets": res["same"], "others": res["others"], "searched": ids}
    except urllib.error.HTTPError as e:
        return 502, {"error": f"Jira answered HTTP {e.code}"}
    except Exception as e:
        return 502, {"error": "Could not reach Jira: " + safe_reason(e)}


def outlook_pair():
    """Blocks until you answer the dialog on the Mac (up to ~90 s)."""
    try:
        code, body = helper_call("/pair", {"secret": OUTLOOK_SECRET}, timeout=100, auth=False)
    except Exception as e:
        return 502, {"error": "Helper not reachable: " + safe_reason(e)}
    if code == 200 and body.get("paired"):
        _outlook_state.update(paired=True, cache=None, why=None)
        _cal.update(events=None, at=0, error=None)
        _seen.update(mail=None, calendar=None, cal_updated=None)
        _refresh_calendar(force=True)
        restored = sync_vault()
        return 200, {"ok": True, "restored": restored}
    return code, {"error": body.get("error") or f"pairing failed ({code})"}


# Docker mode keeps tokens in RAM only. To survive container restarts they are also kept in the
# macOS Keychain BY THE HELPER (items only the helper can read), reachable only while paired.
def _write_tmpfs(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value)


def vault_put(name, value):
    if not (IN_DOCKER and _outlook_state["paired"]):
        return False
    try:
        return helper_call("/secret", {"name": name, "value": value})[0] == 200
    except Exception:
        return False


def vault_get(name):
    try:
        code, body = helper_call(f"/secret?name={name}")
        return body.get("value") if code == 200 else None
    except Exception:
        return None


def vault_delete(name):
    if IN_DOCKER and _outlook_state["paired"]:
        try:
            helper_call("/secret/delete", {"name": name})
        except Exception:
            pass


def sync_vault():
    """After pairing: load tokens from the helper's Keychain into RAM, or push RAM-only ones to it."""
    if not IN_DOCKER:
        return []
    restored = []
    for name, current, write in (
        ("jira", lambda: init_jira().get(), lambda v: init_jira().set(v)),
        ("gitea", _token_from_file, lambda v: _write_tmpfs(TOKEN_FILE, v)),
        ("teams", lambda: init_teams().get(), lambda v: init_teams().set(v)),
    ):
        have = current()
        if have:
            if vault_get(name) != have:
                vault_put(name, have)
            continue
        v = vault_get(name)
        if v:
            try:
                write(v)
                restored.append(name)
            except OSError:
                pass
    if "jira" in restored:
        _jira_cache["tickets"] = None
    return restored


def jira_payload(refresh=False):
    store = init_jira()
    tok, site, email = store.get(), SETTINGS.get("jira_site"), SETTINGS.get("jira_email", "")
    if not (tok and site):
        return {"configured": False}
    if refresh or _jira_cache["tickets"] is None or time.time() - _jira_cache["at"] > JIRA_TTL:
        try:
            _jira_cache["tickets"] = jira_link.my_open_tickets(site, email, tok)
            _jira_cache["at"] = time.time()
        except urllib.error.HTTPError as e:
            return {"configured": True, "error": f"Jira answered HTTP {e.code}"}
        except Exception as e:
            return {"configured": True, "error": "Could not reach Jira: " + safe_reason(e)}
    tickets = _jira_cache["tickets"]
    with LOCK:
        paths = list(REPOS.values())
    with ThreadPoolExecutor(max_workers=8) as ex:
        keys = list(ex.map(repo_ident, paths))
    repos = [{"key": k, "name": p.name, "path": str(p), "group": group_of(p), "id": str(p)} for k, p in zip(keys, paths)]
    sugg = jira_link.suggest(tickets, repos, git, PR_CACHE)
    links = SETTINGS.get("jira_links", {})
    for t in tickets:
        t["linked"] = links.get(t["key"], [])
        t["suggestions"] = [s for s in sugg.get(t["key"], []) if s["repo"] not in t["linked"]]
    return {"configured": True, "site": site, "tickets": tickets,
            "repos": {r["key"]: {"name": r["name"], "group": r["group"], "id": r["id"]} for r in repos},
            "fetched": int(_jira_cache["at"])}


class Handler(BaseHTTPRequestHandler):
    server_version = "RepoHub"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s\n" % (fmt % args))  # request line only, bodies are never logged

    def _host_ok(self):
        return (self.headers.get("Host") or "").split(":")[0].lower() in ALLOWED_HOSTS

    def _send(self, code, body, ctype="application/json"):
        raw = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if isinstance(self.connection, ssl.SSLSocket):
            self.send_header("Strict-Transport-Security", "max-age=86400")
        self.send_header("Content-Security-Policy",
                         "default-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj))

    def _auth(self):
        return self._host_ok() and secrets.compare_digest(self.headers.get("X-Token", ""), SESSION_TOKEN)

    def _repo(self, rid):
        with LOCK:
            return REPOS.get(rid)

    def _page(self, name):
        html = (HERE / name).read_text().replace("__TOKEN__", SESSION_TOKEN)
        self._send(200, html, "text/html; charset=utf-8")

    def _client_ok(self):
        """mTLS: the browser must present a client certificate signed by the client CA AND pinned."""
        if not CLIENT_PINS:
            return True
        if not isinstance(self.connection, ssl.SSLSocket):
            return False
        der = self.connection.getpeercert(binary_form=True)
        return bool(der) and hashlib.sha256(der).hexdigest() in CLIENT_PINS

    def _deny_client(self):
        self._send(403, "<!doctype html><meta charset=utf-8><title>Client certificate required</title>"
                        "<body style='font:15px system-ui;padding:40px'><h2>Client certificate required</h2>"
                        "<p>This dashboard only answers a browser that presents Navin's Mission Control "
                        "client certificate from the macOS Keychain.</p></body>", "text/html; charset=utf-8")

    def do_GET(self):
        if not self._host_ok():
            return self._json(403, {"error": "bad host"})
        u = urlparse(self.path)
        if u.path == "/healthz":
            return self._json(200, {"ok": True})
        if not self._client_ok():
            return self._deny_client()
        if u.path == "/":
            return self._page("index.html")
        if u.path == "/settings":
            return self._page("settings.html")
        if u.path == "/setup":
            return self._page("setup.html")
        if u.path == "/costs":
            return self._page("costs.html")
        if u.path == "/scaling":
            return self._page("scaling.html")
        if u.path == "/costlogic.js":
            return self._send(200, (HERE / "costlogic.js").read_text(), "application/javascript; charset=utf-8")
        if u.path == "/api/costreport":
            if not self._auth():
                return self._json(403, {"error": "forbidden"})
            cost_sync(bool(parse_qs(u.query).get("refresh")))
            return self._json(200, cost_payload())
        if u.path in ("/assets/brand.gif", "/assets/operator.png"):  # optional images; a 404 hides them
            f = HERE / "assets" / u.path.rsplit("/", 1)[1]
            ctype = "image/gif" if f.suffix == ".gif" else "image/png"
            return self._send(200, f.read_bytes(), ctype) if f.is_file() else self._json(404, {"error": "not found"})
        if u.path == "/theme.css":
            return self._send(200, (HERE / "theme.css").read_text(), "text/css; charset=utf-8")
        if not self._auth():
            return self._json(403, {"error": "forbidden"})
        if u.path == "/api/repos":
            if parse_qs(u.query).get("rescan"):
                rescan()
            with LOCK:
                paths = list(REPOS.values())
            with ThreadPoolExecutor(max_workers=8) as ex:
                infos = list(ex.map(repo_info, paths))
            return self._json(200, {"roots": SETTINGS["roots"], "repos": infos})
        if u.path == "/api/config":
            return self._json(200, {"owner_name": SETTINGS.get("owner_name", ""),
                                    "jira_prio_map": SETTINGS.get("jira_prio_map", {}),
                                    "gitea": bool(gitea_token()), "github": bool(os.environ.get("GITHUB_TOKEN")),
                                    "open_mode": "native" if (sys.platform == "darwin" and not IN_DOCKER) else "url"})
        if u.path == "/api/settings":
            return self._json(200, settings_payload())
        if u.path == "/api/setup":
            return self._json(200, setup_status())
        if u.path == "/api/outlook/version":
            return self._json(200, outlook_version())
        if u.path == "/api/outlook":
            return self._json(200, outlook_payload(bool(parse_qs(u.query).get("refresh"))))
        if u.path == "/api/jira/assignees":
            q = parse_qs(u.query)
            return self._json(*jira_assignees(q.get("key", [""])[0], q.get("q", [""])[0]))
        if u.path == "/api/scaling":
            q = parse_qs(u.query)
            try:
                tz = max(-840, min(840, int(q.get("tz", ["0"])[0])))
            except ValueError:
                tz = 0
            return self._json(200, scaling_payload(tz, bool(q.get("refresh"))))
        if u.path == "/api/certs":
            hosts = SETTINGS.get("cert_hosts", certcheck.DEFAULT_HOSTS)
            rows, at = certcheck.check_all(hosts, bool(parse_qs(u.query).get("refresh")))
            return self._json(200, {"rows": rows, "checked": int(at)})
        if u.path == "/api/kiro":
            f = Path(os.environ.get("REPO_HUB_KIRO_USAGE", "/kiro-data/kiro-usage.json"))
            try:
                return self._json(200, json.loads(f.read_text()))
            except (OSError, ValueError):
                return self._json(200, {"missing": True})
        if u.path == "/api/jira":
            return self._json(200, jira_payload(bool(parse_qs(u.query).get("refresh"))))
        if u.path == "/api/prs":
            p = self._repo(parse_qs(u.query).get("id", [""])[0])
            if not p:
                return self._json(404, {"error": "unknown repo"})
            return self._json(200, fetch_prs(p))
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._client_ok():
            return self._json(403, {"error": "client certificate required"})
        if not self._auth():
            return self._json(403, {"error": "forbidden"})
        n = int(self.headers.get("Content-Length") or 0)
        if n > (MAX_COST_BODY if self.path == "/api/costreport" else MAX_BODY):
            return self._json(413, {"error": "body too large"})
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return self._json(400, {"error": "bad json"})

        if self.path == "/api/costreport":
            if body.get("clear"):
                costreport.clear(COST_FILE)
                return self._json(200, cost_payload())
            content = body.get("content")
            if not isinstance(content, str) or not content.strip():
                return self._json(400, {"error": "Nothing to read"})
            rep = costreport.parse(content, str(body.get("name") or "")[:120])
            if not rep["tables"]:
                return self._json(400, {"error": "No table with numbers was found in that text. Is it the report email?"})
            costreport.add(COST_FILE, rep)
            return self._json(200, cost_payload())

        if self.path == "/api/settings":
            try:
                new = clean_settings(body)
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            SETTINGS.update(new)
            save_settings()
            rescan()
            return self._json(200, settings_payload())

        if self.path == "/api/token":
            tok = str(body.get("token", "")).strip()
            if not (20 <= len(tok) <= 200) or not tok.isprintable() or " " in tok:
                return self._json(400, {"error": "That does not look like a Gitea token"})
            if not KEYCHAIN.ok and not IN_DOCKER:
                return self._json(400, {"error": "macOS Keychain is not available, so the token was not saved"})
            ok, msg = verify_gitea_token(SETTINGS["gitea_host"], tok)
            if not ok:
                return self._json(400, {"error": msg + ". Nothing was saved."})
            if IN_DOCKER:
                try:  # RAM-only tmpfs, gone when the container stops
                    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "w") as f:
                        f.write(tok)
                except OSError:
                    return self._json(500, {"error": f"Could not write {TOKEN_FILE} (is it a tmpfs mount?)"})
                kept = vault_put("gitea", tok)
                return self._json(200, {"ok": True, "message": msg + (
                    ". Held in container memory and in the macOS Keychain via the paired helper." if kept else
                    ". Held in container memory only. Pair the Outlook helper to keep it across restarts.")})
            try:
                KEYCHAIN.set(tok)
            except RuntimeError as e:
                return self._json(500, {"error": str(e)})
            return self._json(200, {"ok": True, "message": msg + ". Saved in the macOS Keychain."})

        if self.path == "/api/outlook/pair":
            code, out = outlook_pair()
            return self._json(code, out)

        if self.path == "/api/outlook/settings":
            try:
                SETTINGS.update(clean_outlook(body))
            except (ValueError, TypeError) as e:
                return self._json(400, {"error": str(e)})
            save_settings()
            return self._json(200, settings_payload())

        if self.path == "/api/jira/creds":
            store = init_jira()
            try:
                site = jira_link.clean_site(body.get("site"))
                email = jira_link.clean_email(body.get("email"))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            tok = str(body.get("token", "")).strip()
            if not tok:  # site/email change only, keep the stored token
                if not store.has():
                    return self._json(400, {"error": "Paste a Jira API token"})
                tok = store.get()
            elif not (16 <= len(tok) <= 512) or not tok.isprintable() or " " in tok:
                return self._json(400, {"error": "That does not look like a Jira API token"})
            if not store.available():
                return self._json(400, {"error": "No secure store available (macOS Keychain), nothing was saved"})
            ok, msg = jira_link.verify(site, email, tok)
            if not ok:
                return self._json(400, {"error": msg + ". Nothing was saved."})
            try:
                store.set(tok)
            except Exception:
                return self._json(500, {"error": "Could not store the token securely. Nothing was saved."})
            SETTINGS.update(jira_site=site, jira_email=email)
            save_settings()
            _jira_cache["tickets"] = None
            if not IN_DOCKER:
                where = "the macOS Keychain"
            elif vault_put("jira", tok):
                where = "container memory and in the macOS Keychain via the paired helper (kept across restarts)"
            else:
                where = "container memory only. Pair the Outlook helper on the main page to keep it across restarts"
            return self._json(200, {"ok": True, "message": f"{msg}. Token saved in {where}."})

        if self.path == "/api/jira/creds/clear":
            vault_delete("jira")
            init_jira().clear()
            _jira_cache["tickets"] = None
            return self._json(200, {"ok": True})

        if self.path == "/api/teams/creds":
            store = init_teams()
            try:
                url = teams_notify.clean_url(body.get("url"))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            if not store.available():
                return self._json(400, {"error": "No secure store available (macOS Keychain), nothing was saved"})
            try:
                store.set(url)
            except Exception:
                return self._json(500, {"error": "Could not store the webhook securely. Nothing was saved."})
            if not IN_DOCKER:
                where = "the macOS Keychain"
            elif vault_put("teams", url):
                where = "container memory and in the macOS Keychain via the paired helper (kept across restarts)"
            else:
                where = "container memory only. Pair the Outlook helper on the main page to keep it across restarts"
            return self._json(200, {"ok": True, "message": f"Teams webhook saved in {where}."})

        if self.path == "/api/teams/creds/clear":
            vault_delete("teams")
            init_teams().clear()
            return self._json(200, {"ok": True})

        if self.path == "/api/teams/test":
            hook = init_teams().get()
            if not hook:
                return self._json(400, {"error": "Save the Teams webhook first"})
            me = SETTINGS.get("owner_name", "") or "Mission Control"
            ok, msg = teams_notify.post(hook, teams_notify.card(
                f"Test message from {me}'s Mission Control. If you can read this, ticket hand-over messages will show up here. 👋", "", "", "", ""))
            return self._json(200 if ok else 502, {"ok": ok, "message": msg} if ok else {"error": msg})

        if self.path == "/api/jira/reassign/draft":
            return self._json(*jira_reassign_draft(body))

        if self.path == "/api/jira/reassign":
            return self._json(*jira_reassign(body))

        if self.path == "/api/jira/similar":
            return self._json(*jira_similar(body))

        if self.path == "/api/jira/from-alert":
            return self._json(*jira_from_alert(body))

        if self.path == "/api/jira/link":
            tkey = str(body.get("ticket", "")).upper()
            rkey = str(body.get("repo", ""))
            if not jira_link.KEY_RE.fullmatch(tkey):
                return self._json(400, {"error": "bad ticket key"})
            links = SETTINGS.setdefault("jira_links", {})
            cur = links.get(tkey, [])
            if body.get("action") == "remove":
                cur = [r for r in cur if r != rkey]
            else:
                with LOCK:
                    known = {repo_ident(p) for p in REPOS.values()}
                if rkey not in known:
                    return self._json(404, {"error": "unknown repo"})
                if rkey not in cur:
                    cur = cur + [rkey]
            if cur:
                links[tkey] = cur
            else:
                links.pop(tkey, None)
            save_settings()
            return self._json(200, {"ok": True, "linked": cur})

        if self.path == "/api/token/clear":
            if IN_DOCKER:
                vault_delete("gitea")
                try:
                    TOKEN_FILE.unlink()
                except OSError:
                    pass
            else:
                KEYCHAIN.clear()
            return self._json(200, {"ok": True})

        p = self._repo(body.get("id", ""))
        if not p:
            return self._json(404, {"error": "unknown repo"})
        if self.path == "/api/open":
            if IN_DOCKER or sys.platform != "darwin":
                return self._json(400, {"error": "use the IDE links (open_mode=url)"})
            app_name = IDES.get(body.get("app"))
            if not app_name:
                return self._json(400, {"error": "unknown app"})
            r = subprocess.run(["open", "-a", app_name, str(p)], capture_output=True, text=True, timeout=20)
            return self._json(200, {"ok": r.returncode == 0, "output": (r.stderr or r.stdout).strip()[-300:]})
        if self.path == "/api/pull":
            code, out = git(p, "pull", "--ff-only", timeout=120)
        elif self.path == "/api/fetch":
            code, out = git(p, "fetch", "--prune", timeout=120)
        else:
            return self._json(404, {"error": "not found"})
        self._json(200, {"ok": code == 0, "output": out[-2000:], "info": repo_info(p)})


class RedirectHandler(BaseHTTPRequestHandler):
    """Plain-HTTP listener that only sends allowed hosts to the HTTPS URL."""
    server_version = "RepoHub"
    https_port = 443

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if host not in ALLOWED_HOSTS:
            self.send_response(403)
            self.end_headers()
            return
        port = "" if self.https_port == 443 else f":{self.https_port}"
        path = self.path if self.path.startswith("/") else "/"
        self.send_response(301)
        self.send_header("Location", f"https://{host}{port}{path}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_HEAD = do_GET


CLIENT_PINS = set()  # SHA-256 of the allowed client certificates (DER); empty = mTLS off


def load_client_pins(paths):
    pins = set()
    for p in paths:
        try:
            pem = Path(p).read_text()
        except OSError:
            continue
        for block in re.findall(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", pem, re.S):
            pins.add(hashlib.sha256(ssl.PEM_cert_to_DER_cert(block)).hexdigest())
    return pins


def tls_context(cert, key, client_ca=None):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    if client_ca:
        # OPTIONAL at the TLS layer so the in-container health check can connect;
        # every real request is refused in the handler unless a pinned client cert was presented.
        ctx.verify_mode = ssl.CERT_OPTIONAL
        ctx.load_verify_locations(cafile=client_ca)
    return ctx


def main():
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", action="append", default=None, help="initial folder to scan (used until Settings saves its own)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("REPO_HUB_PORT", "8765")))
    ap.add_argument("--tls-cert", default=os.environ.get("REPO_HUB_TLS_CERT"), help="PEM certificate (enables HTTPS)")
    ap.add_argument("--tls-key", default=os.environ.get("REPO_HUB_TLS_KEY"), help="PEM private key")
    ap.add_argument("--redirect-port", type=int, default=int(os.environ.get("REPO_HUB_REDIRECT_PORT", "0")),
                    help="also listen on this port with plain HTTP and redirect to HTTPS")
    ap.add_argument("--client-ca", default=os.environ.get("REPO_HUB_CLIENT_CA"),
                    help="CA that signs browser client certificates (turns on mTLS)")
    ap.add_argument("--client-cert", action="append", default=None,
                    help="pinned client certificate PEM (repeatable); env REPO_HUB_CLIENT_PINS, comma-separated")
    ap.add_argument("--public-https-port", type=int, default=int(os.environ.get("REPO_HUB_PUBLIC_HTTPS_PORT", "443")),
                    help="HTTPS port the browser uses (for redirects)")
    ARGS = ap.parse_args()
    load_settings()
    rescan()
    print(f"Repo Hub: {len(REPOS)} repos under {SETTINGS['roots']}")
    print(f"Keychain: {'available' if KEYCHAIN.ok else 'unavailable'}; token stored: {KEYCHAIN.has()}")
    srv = ThreadingHTTPServer((BIND, ARGS.port), Handler)
    scheme = "http"
    if ARGS.tls_cert or ARGS.tls_key:
        if not (ARGS.tls_cert and ARGS.tls_key and os.path.isfile(ARGS.tls_cert) and os.path.isfile(ARGS.tls_key)):
            sys.exit("TLS: both --tls-cert and --tls-key must point to readable files")
        client_ca = ARGS.client_ca
        if client_ca:
            pin_files = ARGS.client_cert or [x for x in os.environ.get("REPO_HUB_CLIENT_PINS", "").split(",") if x]
            CLIENT_PINS.update(load_client_pins(pin_files))
            if not os.path.isfile(client_ca) or not CLIENT_PINS:
                sys.exit("mTLS: client CA and at least one pinned client certificate are required (fail closed)")
            print(f"mTLS on: {len(CLIENT_PINS)} pinned client certificate(s)")
        elif os.environ.get("REPO_HUB_REQUIRE_CLIENT_CERT") == "1":
            sys.exit("mTLS required but REPO_HUB_CLIENT_CA is not set (fail closed)")
        srv.socket = tls_context(ARGS.tls_cert, ARGS.tls_key, client_ca).wrap_socket(srv.socket, server_side=True)
        scheme = "https"
        if ARGS.redirect_port:
            RedirectHandler.https_port = ARGS.public_https_port
            r = ThreadingHTTPServer((BIND, ARGS.redirect_port), RedirectHandler)
            threading.Thread(target=r.serve_forever, daemon=True).start()
            print(f"HTTP redirect on {BIND}:{ARGS.redirect_port} -> https")
    print(f"Listening on {scheme}://{BIND}:{ARGS.port}" + (" (Docker: publish only on 127.0.0.1)" if IN_DOCKER else ""))
    srv.serve_forever()


if __name__ == "__main__":
    main()
