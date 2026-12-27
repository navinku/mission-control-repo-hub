"""Starts a scratch build of the helper in serve mode and checks the endpoints that need no
Outlook access and show no dialog: /health, unpaired /mail and /calendar, bad pairing input, 404.
Usage: python3 selftest_serve.py /path/to/helper-binary"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

p = subprocess.Popen([sys.argv[1], "serve"], stderr=subprocess.PIPE, stdout=subprocess.DEVNULL)
try:
    time.sleep(1.0)

    def call(path, body=None, auth=None):
        h = {"Content-Type": "application/json", "X-Mission-Control": "1"}
        if auth:
            h["Authorization"] = "Bearer " + auth
        req = urllib.request.Request("http://127.0.0.1:47615" + path, headers=h,
                                     data=None if body is None else json.dumps(body).encode(),
                                     method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    print("health          ", call("/health"))
    print("mail unpaired   ", call("/mail?days=1"))
    print("calendar unpaired", call("/calendar", auth="0" * 64))
    print("pair bad secret ", call("/pair", {"secret": "nothex"}))
    print("unknown path    ", call("/etc/passwd"))
    req = urllib.request.Request("http://127.0.0.1:47615/pair", data=b'{"secret":"' + b"a" * 64 + b'"}',
                                 headers={"Origin": "https://evil.example", "Content-Type": "text/plain"}, method="POST")
    try:
        urllib.request.urlopen(req, timeout=5)
    except urllib.error.HTTPError as e:
        print("browser-style pair", e.code)
    try:
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:47615/health",
                                                      data=b"x" * 20000, method="POST"), timeout=5)
    except urllib.error.HTTPError as e:
        print("oversized body  ", e.code)
finally:
    p.terminate()
    p.wait(timeout=5)
    print("stderr:", p.stderr.read().decode()[-400:])
