"""Self-test for the cost-report parser (no network, no Outlook).  python3 selftest_costreport.py"""
import costreport as c

HTML = """<html><body><h2>AWS Cost Report: Last 7 Days</h2>
<table><tr><th>Service</th><th>Cost (USD)</th><th>Change</th></tr>
<tr><td>Amazon EC2</td><td>$5,000.10</td><td>+12.5%</td></tr><tr><td>Amazon RDS</td><td>$3,200.00</td><td>-4.0%</td></tr>
<tr><td>Total</td><td>$8,200.10</td><td></td></tr></table>
<table><tr><th>Date</th><th>Cost</th></tr><tr><td>2026-12-19</td><td>$1,700.00</td></tr><tr><td>2026-12-20</td><td>$1,800.00</td></tr></table>
</body></html>"""

assert c.num("$1,234.50") == 1234.5 and c.num("(12)") == -12 and c.num("-3.2%") == -3.2 and c.num("1.2K") == 1200
assert c.num("EC2") is None and c.num("2026-12-20") is None and c.num("") is None

r = c.parse(HTML)
assert r["title"].startswith("AWS Cost Report") and len(r["tables"]) == 2, r["title"]
assert r["tables"][0]["nums"][0] == [None, 5000.1, 12.5]

eml = ("From: awscostalert@example.com\nSubject: AWS Cost Report: Last 7 Days\nDate: Fri, 25 Dec 2026 06:00:00 +0000\n"
       "MIME-Version: 1.0\nContent-Type: text/html; charset=utf-8\n\n" + HTML)
r = c.parse(eml)
assert r["from"] == "awscostalert@example.com" and r["title"] == "AWS Cost Report: Last 7 Days" and len(r["tables"]) == 2

r = c.parse("AWS Cost Report: Last 7 Days\nEC2: $5,000.10 (+12.5%)\nRDS: $3,200.00 (-4.0%)\nS3 - $900.50")
assert len(r["tables"]) == 1 and len(r["tables"][0]["rows"]) == 3
assert c.parse("hello, nothing numeric here")["tables"] == []
print("costreport selftest ok")
