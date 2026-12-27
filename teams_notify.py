"""Tell a Microsoft Teams group that a ticket was handed to someone, in a human voice.

How it reaches Teams: a Teams webhook URL that you create once for the group or channel (Teams > Workflows >
"Post to a chat/channel when a webhook request is received", or an Incoming Webhook connector). No Entra app
registration, no Microsoft sign-in and no tokens of ours are involved. The URL IS the secret (anyone who holds it can
post), so it is stored like the Jira token: macOS Keychain (native) or a RAM-only tmpfs file (Docker), never returned
by the API, never logged. Only hosts Microsoft uses for these webhooks are accepted.
"""
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TEAMS_FILE = Path(os.environ.get("REPO_HUB_TEAMS_FILE", "/run/secrets/teams_webhook"))
HOST_OK = re.compile(r"(^|\.)(logic\.azure\.com|webhook\.office\.com|powerplatform\.com|office\.com|office365\.com)$")
URGENT = {"critical", "highest", "blocker", "major", "high"}


class TeamsStore:
    """Holds the webhook URL in the Keychain (native) or tmpfs (Docker). Same shape as jira_link.JiraStore."""

    def __init__(self, keychain_cls, in_docker):
        self.in_docker = in_docker
        self.kc = None if in_docker else keychain_cls(account=b"teams-webhook")

    def get(self):
        if self.in_docker:
            try:
                return TEAMS_FILE.read_text().strip() or None
            except OSError:
                return None
        return self.kc.get() if self.kc and self.kc.ok else None

    def has(self):
        return bool(self.get()) if self.in_docker else bool(self.kc and self.kc.ok and self.kc.has())

    def available(self):
        return self.in_docker or bool(self.kc and self.kc.ok)

    def set(self, url):
        if self.in_docker:
            fd = os.open(TEAMS_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(url)
        else:
            self.kc.set(url)

    def clear(self):
        if self.in_docker:
            try:
                TEAMS_FILE.unlink()
            except OSError:
                pass
        elif self.kc:
            self.kc.clear()


def clean_url(url):
    """Accept only an https URL on a Microsoft webhook host, on the default port, with no embedded credentials."""
    u = str(url or "").strip()
    if not (40 <= len(u) <= 1200) or any(c.isspace() for c in u):
        raise ValueError("That does not look like a Teams webhook URL")
    p = urllib.parse.urlsplit(u)
    host = (p.hostname or "").lower()
    if p.scheme != "https" or p.username or p.password or p.port not in (None, 443) or not HOST_OK.search(host):
        raise ValueError("Only https Teams webhook URLs are accepted (hosts such as *.logic.azure.com, *.webhook.office.com or *.powerplatform.com)")
    return u


def where(url):
    """Host only, safe to show: the rest of the URL is the secret."""
    return (urllib.parse.urlsplit(url).hostname or "").lower() if url else ""


def first_name(name):
    return (re.split(r"[\s,]+", (name or "").strip()) or [""])[0]


def _one_line(s, n):
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def draft(me, who, key, summary, priority="", status="", note=""):
    """A short, friendly hand-over message. Wording rotates by ticket and person so a run of them does not read
    like a template. `who` is the full display name; it is written as @Name and turned into a real tag when sent."""
    me = first_name(me) or "Someone"
    summary, note = _one_line(summary, 140), _one_line(note, 300)
    prio = _one_line(priority, 30)
    urgent = prio.lower() in URGENT
    tag = f"@{who}"
    pick = int(hashlib.sha1(f"{key}|{who}".encode()).hexdigest(), 16) % 3
    if urgent:
        weight = f"It is marked {prio}, so it would be great if you could look at it soon."
    elif prio:
        weight = f"It is {prio} priority" + (f" and sitting in {status}." if status else ".")
    else:
        weight = ""
    ask = f"Note from {me}: {note}" + ("" if note[-1] in ".!?" else ".") if note else ""
    first = [
        f"Hey {tag}, {me} just passed {key} over to you: \"{summary}\".",
        f"{tag}, quick heads-up. {key} (\"{summary}\") is yours now, handed over by {me}.",
        f"Hi {tag}, could you pick up {key}, \"{summary}\"? {me} has assigned it to you.",
    ][pick]
    close = [
        "Shout if you need more context.",
        "Let me know if anything is unclear and I will help.",
        "Thanks for taking it!",
    ][pick]
    return " ".join(x for x in (first, weight, ask, close) if x)


def card(message, who, who_email, key, url, priority="", status=""):
    """Adaptive Card with a real @mention of `who` (works when who_email is their work address in Teams)."""
    who = re.sub(r"[<>]", "", _one_line(who, 80))
    text = re.sub(r"[<>]", " ", str(message or ""))
    at = f"<at>{who}</at>"
    if who and f"@{who}" in text:
        text = text.replace(f"@{who}", at, 1)
    elif who_email:
        text = f"{at} {text}"
    body = [{"type": "TextBlock", "text": text, "wrap": True}]
    sub = " · ".join(x for x in (key, _one_line(priority, 30), _one_line(status, 40)) if x)
    if sub:
        body.append({"type": "TextBlock", "text": sub, "wrap": True, "isSubtle": True, "size": "Small", "spacing": "Small"})
    content = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4",
               "body": body, "msteams": {"width": "Full"}}
    if url:
        content["actions"] = [{"type": "Action.OpenUrl", "title": f"Open {key}", "url": url}]
    if who_email and at in text:
        content["msteams"]["entities"] = [{"type": "mention", "text": at, "mentioned": {"id": who_email, "name": who}}]
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": content}]}


def post(webhook, payload, timeout=20):
    """Returns (ok, plain message). Never includes the URL."""
    try:
        webhook = clean_url(webhook)
    except ValueError as e:
        return False, str(e)
    req = urllib.request.Request(webhook, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "repo-hub"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(400).decode("utf-8", "replace")
            if r.status in (200, 201, 202) and not re.match(r"\s*(Webhook message delivery failed|Bad payload|Invalid)", body, re.I):
                return True, "Posted to Teams"
            return False, f"Teams answered HTTP {r.status}: {_one_line(body, 120)}"
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):
            return False, f"Teams refused the message (HTTP {e.code}). The webhook may have been deleted or its flow turned off."
        if e.code in (401, 403):
            return False, f"Teams rejected the webhook (HTTP {e.code}). Create a new webhook URL and save it in Settings."
        return False, f"Teams answered HTTP {e.code}"
    except Exception as e:
        return False, f"Could not reach Teams ({type(getattr(e, 'reason', e)).__name__})"
