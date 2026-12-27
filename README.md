<div align="center">

```
 ███╗   ███╗██╗███████╗███████╗██╗ ██████╗ ███╗   ██╗
 ████╗ ████║██║██╔════╝██╔════╝██║██╔═══██╗████╗  ██║
 ██╔████╔██║██║███████╗███████╗██║██║   ██║██╔██╗ ██║
 ██║╚██╔╝██║██║╚════██║╚════██║██║██║   ██║██║╚██╗██║
 ██║ ╚═╝ ██║██║███████║███████║██║╚██████╔╝██║ ╚████║
 ╚═╝     ╚═╝╚═╝╚══════╝╚══════╝╚═╝ ╚═════╝ ╚═╝  ╚═══╝
          ▸▸  C O N T R O L  ·  local ops console  ◂◂
```

**`[ SYSTEMS ONLINE ]`** &nbsp;·&nbsp; agents: `git` `gitea` `jira` `outlook` &nbsp;·&nbsp; node: **this Mac only**

*Every repo, pull request, Jira ticket, production alert and meeting on one HUD.<br>
Nothing leaves the laptop except calls to your own Gitea and Jira.*

</div>

---

## `>_` MISSION BRIEFING

Mission Control is a self-hosted operations console for one engineer on one Mac.

- **Local-only node.** It answers on `127.0.0.1` only, and only to a browser holding your Keychain client certificate.
- **No cloud dependency.** Outlook is read from the Mac's own local copy. No Microsoft 365 tenant, admin consent, Graph API or Power Automate is involved.
- **Your own tokens.** The only outbound traffic is HTTPS to your Gitea and Jira sites, with tokens you supply.
- **Read-only by design.** It never sends, replies to, moves or deletes mail, and never changes your calendar.

Once the Mac is set up, open **`/setup`** in the console. It shows a live system check, the architecture diagram and the full boot and org-switch sequence.

---

## `◈` SYSTEM MODULES

```
┌──────────────────────┬────────────────────────────┬──────────────────────────────────────────────┐
│ MODULE               │ FEED                       │ OUTPUT                                       │
├──────────────────────┼────────────────────────────┼──────────────────────────────────────────────┤
│ ▮ REPO GRID          │ your repo folder           │ branch · behind/ahead · dirty · last commit  │
│                      │                            │ open PRs · fetch · pull --ff-only · open IDE │
│ ▮ JIRA LINK          │ Jira REST API              │ your open tickets ↔ repos that mention them  │
│ ▮ INBOX RADAR        │ Outlook.sqlite via helper  │ 7 days of mail: Alert · Jira · Code · …      │
│ ▮ ALERT INTEL        │ same                       │ env · type · resource · metric · severity    │
│                      │                            │ grouped, auto-closed by OK/RESOLVED mail     │
│ ▮ ALERT → JIRA       │ Jira REST API              │ similar tickets first, then one assigned to  │
│                      │                            │ you, created only when you click             │
│ ▮ CHRONO / CALENDAR  │ Outlook scripting via      │ next 7 days · recurring expanded · LIVE now  │
│                      │ helper                     │ · Teams Join                                 │
│ ▮ RED ALERT          │ browser                    │ klaxon + flash + pop-up for new Production   │
│                      │                            │ alerts; chime at T-5 min and at start        │
│ ▮ AGENT FEED         │ every module               │ timestamped activity ticker                  │
│ ▮ WORLD CLOCKS       │ browser                    │ IST · UTC · CST (China) · Texas (US Central) │
└──────────────────────┴────────────────────────────┴──────────────────────────────────────────────┘
```

<details>
<summary><b>Module details</b></summary>

- **Repo grid.** Repos are grouped by category (top-level folder). Fetch, pull and PR checks run per repo, per group or for all. Repos that are behind and need a pull get their own colour.
- **Inbox radar.** Mail is sorted into Alert, Jira, Code, Personal, Calendar invites, Newsletter and Other. Your own rules are applied first.
- **Alert intel.** Alerts are grouped into Disk space, Memory, CPU, Pods, EKS/nodes, Databases, Availability, Certificates, Network/DNS and Security. Each alert gets:
  - an environment tag: Production, Staging, UAT, QA, Dev, CICD, Infra, Resold or Unknown
  - a severity, the affected resource, region and account, and a count with first and last seen
  - related Jira tickets and generic first steps
- **Alert → Jira.** **+ Jira** searches your alert project for tickets from the last 180 days, open and closed, that mention the same resource or alert type. It then opens an editable ticket. If an open ticket already covers the resource, the button reads **Create anyway**.
- **Red alert.** Turn it on with **🔊 Alerts on** in the header. When the tab is in the background, you get desktop notifications instead. Sounds are synthesised in the browser, with no audio files. Each event fires once, even across page reloads.
- **Live refresh.** Every 10 seconds the page asks the helper whether mail or the calendar changed, and reloads only what did.

</details>

---

## `⌬` ARCHITECTURE

```
   ╔══════════════╗   HTTPS + client cert    ╔═════════════════════╗   paired secret    ╔════════════════════╗
   ║  🌐 BROWSER  ║ ═══════ 127.0.0.1 ══════▶║  🐳 CONTAINER       ║ ══ 127.0.0.1 ════▶║  🔒 HOST HELPER    ║
   ║  Keychain ID ║                          ║  read-only FS       ║      :47615        ║  Full Disk Access  ║
   ╚══════════════╝                          ║  tokens in RAM only ║                    ║  no network        ║
                                             ╚═════════╤═══════════╝                    ╚═════════╤══════════╝
                                                       │ HTTPS                                    │ read-only
                                         ┌─────────────┴─────────────┐                 ┌──────────┴──────────┐
                                         ▼                           ▼                 ▼                     ▼
                                   ┌──────────┐               ┌──────────┐      Outlook.sqlite      Outlook scripting
                                   │  GITEA   │               │   JIRA   │      (mail headers)      (meeting titles)
                                   │ git, PRs │               │ tickets  │
                                   └──────────┘               └──────────┘
```

| Unit | What it is | Guarantees |
|---|---|---|
| **Container** (`app.py`, Python standard library only) | Serves the pages and API | Read-only filesystem, all capabilities dropped, 256 MB cap, loopback-only ports. Tokens live in a RAM-only tmpfs. |
| **Host helper** (`helper/OutlookHelper.swift`) | Small signed binary, started by launchd | The only program with Full Disk Access. Fixed read-only queries, no outbound connections, nothing stored on disk. Keeps tokens in the Keychain. Serves nothing until you click **Allow** on its pairing dialog. |
| **Docker Desktop** | Container runtime | Never gets Full Disk Access, so no container can mount Outlook's files. |

---

## `⚙` REQUIREMENTS

```
[✓] macOS + Docker Desktop
[✓] Xcode command-line tools      xcode-select --install
[✓] mkcert                        brew install mkcert
[✓] Classic Outlook for Mac       "New Outlook" toggle OFF, account synced
[ ] Gitea token (repo read)       optional
[ ] Jira API token                optional
```

New Outlook stores data in an undocumented format (`HxStore.hxd`), so only classic Outlook can be read.

---

## `▶` BOOT SEQUENCE · first run

Run every command from the repo folder.

```sh
# ── 01 · LOCAL CERTIFICATES + HOST NAME ───────────────────────────────
mkcert -install
echo '127.0.0.1 my-missioncontrol.com' | sudo tee -a /etc/hosts
mkdir -p ~/.config/repo-hub/tls && chmod 700 ~/.config/repo-hub/tls
mkcert -cert-file ~/.config/repo-hub/tls/cert.pem \
       -key-file  ~/.config/repo-hub/tls/key.pem  my-missioncontrol.com

# ── 02 · BROWSER CLIENT CERTIFICATE (private key: Keychain, non-exportable)
./make-client-cert.sh

# ── 03 · OUTLOOK HOST HELPER ──────────────────────────────────────────
./helper/setup-signing.sh     # local signing identity: permissions survive rebuilds
./helper/build.sh             # -> ~/.config/repo-hub/bin/mission-outlook-helper
./helper/install-agent.sh     # launchd: starts at login, restarts if it stops

# ── 04 · LAUNCH ───────────────────────────────────────────────────────
REPO_ROOT=~/workrepos HOSTNAMES=my-missioncontrol.com ./run-docker.sh rebuild
```

```
05 ▸ System Settings → Privacy & Security → Full Disk Access → + → mission-outlook-helper → ON
06 ▸ Open https://my-missioncontrol.com → pick the client certificate
07 ▸ Click PAIR OUTLOOK → check the code in the macOS dialog matches → Allow
08 ▸ /settings → Gitea host + token · Jira site + email + token
09 ▸ /settings → You and your organisation: name · Jira project · priority names
10 ▸ /settings → Alert environments:   123456789012 => Production
11 ▸ Header → 🔊 Alerts on   (allow notifications when the browser asks)
```

---

## `⇄` ORG SWITCH PROTOCOL

```
 ┌─ PERSISTS ─────────────────┐   ┌─ YOU RECONFIGURE ──────────────────┐   ┌─ AUTOMATIC ───────────────────┐
 │ Docker, certs, host name   │   │ Classic Outlook: swap the account  │   │ Tokens kept in the Keychain   │
 │ Helper + Full Disk Access  │ ▶ │ Settings: Gitea + Jira credentials │ ▶ │ Repos rescanned, PRs refetched│
 │ Alert intel and categories │   │ Settings: project, priorities, env │   │ Inbox + calendar follow       │
 │ Local Outlook reading      │   │ REPO_ROOT, if your repos moved     │   │ the Outlook account           │
 └────────────────────────────┘   └────────────────────────────────────┘   └───────────────────────────────┘
```

To purge the old tokens, press **Remove** next to each one in Settings.

---

## `⌘` OPERATOR COMMANDS

```sh
./run-docker.sh              # start (pipes tokens from the Keychain into container RAM)
./run-docker.sh rebuild      # rebuild the image after code changes
./run-docker.sh logs         # follow logs
./run-docker.sh doctor       # connectivity diagnostics inside the container
./run-docker.sh down         # stop
./helper/install-agent.sh    # restart the helper (after ./helper/build.sh)
./helper/install-agent.sh remove
./verify-no-secrets.sh       # prove the image, env and volume hold no tokens
```

> **After every container restart:** click **Pair Outlook** once. Pairing also restores the Jira and Gitea tokens.

---

## `⛨` DEFENCE GRID

| Layer | Countermeasure |
|---|---|
| **Network** | Loopback only. Mutual TLS with one pinned client certificate: every request without it gets 403, except `/healthz`. If the certificate files are missing, the container refuses to start. Each start creates a new session key, and Host headers are checked. |
| **Secrets** | Tokens never go into the image, a volume, an env var, `docker inspect` or a command line. They are piped over stdin into a RAM-only tmpfs, and the helper keeps them in the Keychain. Git uses HTTPS through `askpass.sh`, so no ssh-agent is shared with containers. |
| **Outlook data** | Only the helper reads it. It is never written to disk, logs, the image or the volume. Only summaries reach the page, and Join buttons accept only Teams links. |
| **Trust boundary** | Anything running as your macOS user, outside containers, can control Docker and the helper. This design walls off other containers, images and web pages, not your own account. |

---

## `◇` NATIVE MODE · without Docker

```sh
python3 app.py --root ~/workrepos            # http://127.0.0.1:8765
```
In this mode the Gitea and Jira tokens are stored in the login Keychain, and git uses your normal SSH setup.

## `✓` DIAGNOSTICS · self-tests

The self-tests use stand-ins for Gitea, Jira and the helper, so nothing is sent anywhere.
```sh
python3 selftest_alerts.py      python3 selftest_outlook.py      python3 selftest_jira_alert.py
python3 selftest_mtls.py        python3 selftest_tls.py          python3 helper/selftest_serve.py
```

## `▤` FILE MAP

| Path | Role |
|---|---|
| `app.py` | HTTP server, API, git, Gitea, settings |
| `index.html` · `settings.html` · `setup.html` | Console, Settings and Setup pages |
| `theme.css` | Sci-fi HUD theme shared by every page |
| `outlook_feed.py` | Mail categorisation and alert grouping |
| `alert_intel.py` | Environment, type, resource and metric detection, plus first steps |
| `jira_link.py` | Jira search, similar-ticket matching, ticket creation |
| `helper/` | Outlook host helper (Swift), with signing, build and launchd scripts |
| `run-docker.sh` · `docker-compose.yml` · `Dockerfile` | Container build and launch |
| `make-client-cert.sh` | Browser client certificate |
| `askpass.sh` | Feeds the Gitea token to git from RAM |
| `verify-no-secrets.sh` | Secret leak check |

## `⚠` KNOWN ANOMALIES

- Only classic Outlook for Mac is supported.
- If you delete a single occurrence of a recurring meeting, it may still appear.
- Alert detection is keyword- and pattern-based. Add environment rules for naming it doesn't recognise.
- Open PR counts work for Gitea only. GitHub and GitLab remotes still fetch and pull.
- Browsers slow background tabs, so a reminder can arrive up to about a minute late there.

<div align="center">

```
──────────────────────────  END OF TRANSMISSION  ──────────────────────────
```

</div>


## Cost report (Costs page and deck tile)

The newest "AWS Cost Report" email is read from Outlook through the helper (read-only) and drawn on `/costs`: who is going up or down, the trend over the weeks, and a tile on the dashboard deck. The helper only returns emails whose subject starts with a line of `~/.config/repo-hub/body-allow.txt` on the Mac (default `AWS Cost Report`; one prefix per line). The subject and sender to look for are set under Settings > Cost report email. If the helper cannot find the message source it logs the database column names it checked and the page shows them. You can also drop a saved `.eml` on the page.
