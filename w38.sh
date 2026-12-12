#!/bin/bash
# w38.sh: week 38's kit (classic Lambda vs Lambda Web Functions: who pays for the wait). See lwf38.py for every step.
#   bash w38.sh venv          .venv for the kit's own Python: boto3 1.44.22 (the first with lambda-web), certifi, pyarrow
#   bash w38.sh setup         Claude Code for the builds, k6, the AWS profile, the quotas, your Max sign-in
#   bash w38.sh up            the table (seeded), the code bucket and the stand-in model on AWS (us-east-2)
#   bash w38.sh build         Claude Code builds the API (Web Function), then ports a copy (classic); both deployed + checked
#   bash w38.sh probe         2 minutes per lane on both sides, metered: the check before the full runs
#   bash w38.sh runs          3 lanes x 3 runs x 10 min on both sides at once, plus the quiet hour alongside
#   bash w38.sh meter | summary | bill | status | usage | down --yes     (see lwf38.py)
# AWS keys live only in ~/.config/coderlog/w38/ (never in ~/.aws, never printed). k6 from Homebrew: brew install k6
cd "$(dirname "$0")" || exit 1
PY=.venv/bin/python
case "$1" in
  venv)
    [ -x "$PY" ] || python3 -m venv .venv || exit 1
    "$PY" -m pip install -q --upgrade pip >/dev/null
    "$PY" -m pip install -q "boto3==1.44.22" certifi pyarrow && \
      "$PY" -c "import boto3, pyarrow; boto3.Session().get_available_services().index('lambda-web'); print('venv ok, boto3', boto3.__version__, 'with lambda-web; pyarrow', pyarrow.__version__)"
    ;;
  "")
    [ -x "$PY" ] && exec "$PY" lwf38.py || exec python3 lwf38.py
    ;;
  *)
    [ -x "$PY" ] || bash "$0" venv || exit 1
    export SSL_CERT_FILE="$("$PY" -c 'import certifi; print(certifi.where())')"
    if command -v caffeinate >/dev/null; then exec caffeinate -i "$PY" lwf38.py "$@"; fi
    exec "$PY" lwf38.py "$@"
    ;;
esac
