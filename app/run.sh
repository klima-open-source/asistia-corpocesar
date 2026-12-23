#!/usr/bin/env bash
# Lanza el backend del demo AsistIA CORPOCESAR.
# Requisito previo (una sola vez):  gcloud auth application-default login
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  uv venv .venv
  uv pip install --python .venv/bin/python -r requirements.txt
fi
exec .venv/bin/python server.py
