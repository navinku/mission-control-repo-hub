# Navin's Mission Control, local-only repo dashboard.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    REPO_HUB_DOCKER=1 \
    REPO_HUB_BIND=0.0.0.0 \
    REPO_HUB_BASE=/repos \
    REPO_HUB_CONFIG_DIR=/data \
    HOME=/home/app

# git + ssh client only. safe.directory '*' because bind-mounted repos belong to another uid.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git openssh-client ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory '*' \
 && useradd -m -u 1000 app \
 && mkdir -p /data /repos /home/app/.ssh \
 && chown -R app /data /home/app

WORKDIR /app
COPY app.py jira_link.py teams_notify.py outlook_feed.py alert_intel.py scaling.py certcheck.py costreport.py kiro_usage_sync.py index.html settings.html setup.html costs.html scaling.html costlogic.js theme.css diag.py askpass.sh ./
COPY assets/ ./assets/

USER app
VOLUME /data
EXPOSE 8765 8443 8080

HEALTHCHECK --interval=30s --timeout=4s --retries=3 \
  CMD python -c "import os,ssl,urllib.request as u; p=os.environ.get('REPO_HUB_PORT','8765'); s='https' if os.environ.get('REPO_HUB_TLS_CERT') else 'http'; u.urlopen(f'{s}://127.0.0.1:{p}/healthz', timeout=3, context=ssl._create_unverified_context())"

CMD ["python", "app.py"]
