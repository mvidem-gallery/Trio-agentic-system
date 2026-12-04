#!/bin/sh
# Hook launcher: run a Trio script with Python 3 on any machine.
# Prefers python3; skips the Windows Store stub (…/WindowsApps/python3), which exists on PATH but only opens the Store.
# Falls back to python (the usual name on Windows). Exit codes pass through unchanged (exit 2 still blocks).
py=$(command -v python3 2>/dev/null)
case "$py" in
  "" | *WindowsApps*) py=$(command -v python 2>/dev/null) ;;
esac
if [ -z "$py" ]; then
  echo "Trio: no Python 3 found on PATH (tried python3 and python). Trio's hooks are not running." >&2
  exit 1
fi
exec "$py" "$@"
