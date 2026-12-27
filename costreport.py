"""Turn a saved cost-report email (.eml, .html or plain text) into tables the Costs page can chart.

Nothing leaves this process: the text is parsed with the standard library only and the result is kept in the
container's data volume, so it survives restarts and is never sent anywhere.
"""
import email
import email.policy
import email.utils
import html
import json
import re
import time
from html.parser import HTMLParser

MAX_TABLES, MAX_ROWS, MAX_COLS, MAX_TEXT = 40, 400, 30, 8000
NUM_RE = re.compile(r"^\(?[-+]?\s*(?:[A-Z]{3}\s*|[$€£¥]\s*)?\(?-?\d[\d,]*(?:\.\d+)?\)?\s*(?:%|[KkMmBb]|USD|usd)?\)?$")


def num(cell):
    """'$1,234.50' -> 1234.5, '(12)' -> -12, '8.5%' -> 8.5, '1.2K' -> 1200. None if the cell is not a number."""
    s = (cell or "").strip().replace("\u2212", "-").replace("\xa0", " ")
    if not s or not NUM_RE.match(s):
        return None
    neg = s.startswith("(") or bool(re.match(r"^[^\d]*-", s))
    mult = 1.0
    m = re.search(r"\d\s*([KkMmBb])\s*\)?$", s)
    if m:
        mult = {"k": 1e3, "m": 1e6, "b": 1e9}[m.group(1).lower()]
    digits = re.sub(r"[^\d.]", "", re.sub(r"[KkMmBb]\s*\)?$", "", s))
    try:
        v = float(digits) * mult
    except ValueError:
        return None
    return -v if neg else v


class _Tables(HTMLParser):
    """Collects <table> rows (outermost tables only) and the visible text of the whole message."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.text = [], []
        self._depth = 0
        self._row = self._cell = None
        self._skip = 0
        self._prev = ""

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag == "table":
            self._depth += 1
            if self._depth == 1:
                self.tables.append([])
        elif self._depth >= 1 and tag == "tr":
            self._row = []
        elif self._depth >= 1 and tag in ("td", "th"):
            self._cell = []
        elif tag in ("br", "p", "div", "li", "h1", "h2", "h3", "tr"):
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self._skip = max(0, self._skip - 1)
        elif tag == "table":
            self._depth = max(0, self._depth - 1)
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
            self.text.append("\t")
        elif tag == "tr" and self._row is not None:
            if any(self._row) and self._depth <= 1 and self.tables:
                self.tables[-1].append(self._row)
            self._row = None
            self.text.append("\n")

    def handle_data(self, data):
        if self._skip:
            return
        if self._cell is not None:
            self._cell.append(data)
        self.text.append(data)


def _plain_tables(text):
    """No HTML tables: lines like 'EC2   $1,234.50' or 'Total: $9,876' become a two-column table."""
    rows = []
    for line in text.splitlines():
        line = line.strip()
        m = re.match(r"^(.{2,70}?)[\s:.\-–|]{1,}\s*((?:[A-Z]{3}\s*|[$€£¥]\s*)-?\d[\d,]*(?:\.\d+)?\s*[KkMm]?)(?:\s+\(?([-+]?\d+(?:\.\d+)?%)\)?)?\s*$", line)
        if m:
            rows.append([m.group(1).strip(" -:|"), m.group(2).strip()] + ([m.group(3)] if m.group(3) else []))
    if len(rows) < 2:
        return []
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    return [rows]


def _shape(raw_rows, name=""):
    rows = [r[:MAX_COLS] for r in raw_rows if any(c.strip() for c in r)][: MAX_ROWS + 1]
    if len(rows) < 2:
        return None
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    first_is_header = not any(num(c) is not None for c in rows[0][1:]) or all(num(c) is None for c in rows[0])
    headers = rows[0] if first_is_header else [""] * width
    body = rows[1:] if first_is_header else rows
    if not body:
        return None
    return {"name": name, "headers": headers, "rows": body, "nums": [[num(c) for c in r] for r in body]}


def parse(content, filename=""):
    raw = content if isinstance(content, str) else content.decode("utf-8", "replace")
    subject = date = sender = ""
    body_html, body_text = "", ""
    if re.match(r"^\s*(From|Received|Return-Path|MIME-Version|Date|Subject|Message-ID|Content-Type):", raw, re.I):
        msg = email.message_from_string(raw, policy=email.policy.default)
        subject, date, sender = str(msg.get("subject") or ""), str(msg.get("date") or ""), str(msg.get("from") or "")
        h = msg.get_body(preferencelist=("html",))
        t = msg.get_body(preferencelist=("plain",))
        body_html = h.get_content() if h else ""
        body_text = t.get_content() if t else ""
    elif re.search(r"<\s*(html|table|body|div)\b", raw, re.I):
        body_html = raw
    else:
        body_text = raw
    tables, text = [], body_text
    if body_html:
        p = _Tables()
        try:
            p.feed(body_html)
        except Exception:
            pass
        tables = p.tables
        text = html.unescape("".join(p.text))
        text = re.sub(r"[ \t\xa0]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()
    shaped = [s for s in (_shape(t) for t in tables[:MAX_TABLES]) if s]
    if not shaped:
        shaped = [s for s in (_shape(t) for t in _plain_tables(text or body_text)) if s]
    for i, t in enumerate(shaped, 1):
        t["name"] = t["name"] or f"Table {i}"
    if not subject:
        m = re.search(r"AWS Cost Report[^\n]{0,80}", text or "")
        subject = m.group(0).strip() if m else (filename or "Cost report")
    received = 0
    if date:
        try:
            received = int(email.utils.parsedate_to_datetime(date).timestamp())
        except (TypeError, ValueError):
            received = 0
    return {"title": subject[:160], "from": sender[:160], "date": date[:60], "saved": int(time.time()), "received": received,
            "tables": shaped, "text": (text or "")[:MAX_TEXT]}


KEEP = 12  # reports kept for the week-by-week trend


def _read(path):
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return {"history": []}
    if "tables" in d:                      # an older single-report file
        d = {"history": [d]}
    return {"history": [h for h in d.get("history", []) if isinstance(h, dict) and h.get("tables")]}


def add(path, report):
    """Keep this report (newest last). A report with the same received time replaces the old copy, so loading the
    same email twice does not add a second point to the trend."""
    d = _read(path)
    key = report.get("received") or 0
    hist = [h for h in d["history"] if not (key and h.get("received") == key)]
    hist.append(report)
    hist.sort(key=lambda h: (h.get("received") or h.get("saved") or 0))
    hist = hist[-KEEP:]
    for h in hist[:-1]:
        h["text"] = ""                     # only the newest report keeps its email text
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"history": hist}))
    tmp.replace(path)


def clear(path):
    path.unlink(missing_ok=True)


def load(path):
    """{'report': newest, 'previous': the one before, 'history': all, oldest first}"""
    h = _read(path)["history"]
    return {"report": h[-1] if h else None, "previous": h[-2] if len(h) > 1 else None, "history": h}
