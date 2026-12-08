#!/bin/bash
# Double-click this file in Finder to start Pawn Hub.
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "First run: setting things up (a minute or two)…"
  command -v brew >/dev/null || { echo "Homebrew is needed first: https://brew.sh"; read -r; exit 1; }
  command -v stockfish >/dev/null || brew install stockfish
  brew list python-tk@3.12 >/dev/null 2>&1 || brew install python@3.12 python-tk@3.12
  "$(brew --prefix)/bin/python3.12" -m venv .venv
fi
# Installs anything new (quick when nothing changed)
.venv/bin/pip install -q -r requirements.txt
exec .venv/bin/python app.py
