# Mission Control in Docker

See README.md for the full setup.

    ./run-docker.sh            # build + start, then open https://<your host name>
    ./run-docker.sh logs       # follow logs
    ./run-docker.sh down       # stop

Plain docker: `docker build -t navins-mission-control .`

Notes
- Published on 127.0.0.1 only. Repos are bind-mounted from $REPO_ROOT (default ~/workrepos) at /repos.
- Token: not stored by the container. run-docker.sh reads it from the Mac Keychain (or $GITEA_TOKEN) at start.
- Git: fetch/pull to the Gitea host use HTTPS with the Gitea token (askpass.sh reads it from RAM); no ssh-agent or private keys reach the container.
- Kiro/VS Code buttons are `kiro://` and `vscode://` links that open the repo on the Mac.
- Settings (folders, exclusions) persist in the `mission-control-data` volume.

HTTPS (mkcert)
    brew install mkcert && mkcert -install
    mkdir -p ~/.config/repo-hub/tls
    mkcert -cert-file ~/.config/repo-hub/tls/cert.pem -key-file ~/.config/repo-hub/tls/key.pem my-missioncontrol.com
The cert folder is mounted read-only at /tls. It is never copied into the image.

Client certificate (mutual TLS, required in Docker)
    ./make-client-cert.sh     # key goes into the macOS Keychain as non-exportable; only public certs land in ~/.config/repo-hub/tls
Requests without the pinned client certificate get 403 (only /healthz answers). Missing files = container refuses to start.
