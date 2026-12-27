# Set up Mission Control on your own Mac

Mission Control is a local dashboard for your git repos. It shows open pull requests, lets you fetch and pull, and lists alerts and Jira tickets. It runs on your Mac and answers only on your machine. This guide covers setup without exposing any secret.

## Rules for secrets

- Never commit a token, password, private key, webhook URL or `.env` file. `.gitignore` covers `*.pem`, `*.p12`, `.env` and probe output, but check with `git status` before every commit.
- Tokens are entered in the app's **Settings** page. They are stored in your macOS Keychain, or in RAM inside the container. They never go into a file in this repo, an image layer, an environment variable or a command line.
- Your own names, hosts, account IDs and email addresses belong in your local settings, not in code. The defaults in this repo are empty on purpose.
- Before you publish a fork, run `./verify-no-secrets.sh` (Docker mode) and search the tree for your own hostnames and account IDs.

## What you need

- A Mac.
- Python 3. The app uses only the standard library. The container uses Python 3.12.
- Git.
- Optional: Docker Desktop, for the container setup.
- Optional: a Gitea token (read access to repositories) and a Jira API token. Create them in your own accounts.
- Optional: classic Outlook for Mac, for alert and calendar panels. The new Outlook is not supported.

## Option A: run natively (simplest)

```bash
git clone https://github.com/<your-user>/mission-control-repo-hub.git
cd mission-control-repo-hub
python3 app.py --root ~/workrepos
```

Open `http://127.0.0.1:8765`. Then open **Settings** and:

1. Add your Gitea host and token, if you use Gitea. Leave it blank for GitHub-only repos.
2. Add your Jira site, email and API token, if you use Jira.
3. Add your AWS account names and alert sender addresses, if you use the alert panels. The format is shown on the page.

Tokens are saved to your login Keychain.

## Option B: run in Docker (more isolated)

The container has a read-only filesystem, no extra capabilities and a memory cap. It reads your tokens from the Keychain at start and holds them in RAM only.

```bash
git clone https://github.com/<your-user>/mission-control-repo-hub.git
cd mission-control-repo-hub
REPO_ROOT=~/workrepos HOSTNAMES=mission-control.localhost ./run-docker.sh rebuild
```

Then open `https://mission-control.localhost` and pick the client certificate. Create the certificate first with:

```bash
./make-client-cert.sh
```

Useful commands:

```bash
./run-docker.sh logs      # follow logs
./run-docker.sh doctor    # connection checks
./run-docker.sh down      # stop
./verify-no-secrets.sh    # check that no token is in the image, env or volume
```

If you want a name other than `mission-control.localhost`, set `HOSTNAMES` to it and add a local certificate for that name.

## Optional: Outlook helper (macOS only)

The alert, calendar and cost panels read your Outlook mail on your Mac. The helper is the only part that needs Full Disk Access.

```bash
./helper/setup-signing.sh     # local signing identity, so permissions survive rebuilds
./helper/build.sh             # builds the helper into ~/.config/repo-hub/bin
./helper/install-agent.sh     # starts it at login
```

Then add the helper under **System Settings > Privacy & Security > Full Disk Access**. The helper reads mail read-only, and it answers only after you click **Allow** on its pairing dialog.

## Check the install

```bash
python3 selftest_alerts.py
python3 selftest_jira_alert.py
python3 selftest_tls.py
```

These use stand-in services, so nothing is sent anywhere.

## Keep your settings private

- Your alert account names, sender addresses and Jira site live in `~/.config/repo-hub/`, outside the repo.
- If you edit code to add your own defaults, keep those edits in a local branch and do not push them.
- Check the `git diff` before each push. Look for hostnames, account IDs and email addresses that are yours.
