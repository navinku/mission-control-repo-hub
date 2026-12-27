#!/bin/sh
# git askpass: reads the Gitea token from the RAM-only secrets file; never stored elsewhere.
case "$1" in Username*) echo oauth2;; *) cat /run/secrets/gitea_token;; esac
