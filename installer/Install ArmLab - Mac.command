#!/bin/bash
# ArmLab one-click installer for macOS.
# Double-click this file after the zip has been extracted. It installs ArmLab
# for this user only (no admin password), puts an "ArmLab" launcher on the
# Desktop, then starts ArmLab in your browser.
#
# Written for the bash 3.2 that ships with macOS.
#
# Environment overrides (for testing):
#   ARMLAB_INSTALL_DIR        install folder            (default ~/ArmLab)
#   ARMLAB_DESKTOP_DIR        where to put the launcher (default ~/Desktop)
#   ARMLAB_FORCE_UV_DOWNLOAD  ignore a uv already on PATH
#   ARMLAB_NO_STOP            do not close an ArmLab that is already running
#   ARMLAB_NO_LAUNCH          don't start ArmLab at the end
#   ARMLAB_NO_PAUSE           don't wait for Enter on errors

set -eo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
INSTALL="${ARMLAB_INSTALL_DIR:-$HOME/ArmLab}"
DESKTOP="${ARMLAB_DESKTOP_DIR:-$HOME/Desktop}"

say()  { printf '\n \033[36m[%s/5] %s\033[0m\n' "$1" "$2"; }
fail() {
  printf '\n \033[31mERROR: %s\033[0m\n\n' "$1"
  echo " The ArmLab install did not finish. Check the wifi, then double-click"
  echo " the installer again. If it still fails, ask a workshop helper."
  if [ -z "${ARMLAB_NO_PAUSE:-}" ]; then read -r -p " Press Enter to close this window... " _ || true; fi
  exit 1
}
trap 'fail "Something unexpected went wrong (line $LINENO)."' ERR

printf '\n \033[32mArmLab installer\033[0m\n Installing to: %s\n' "$INSTALL"

if [ ! -f "$HERE/app/server/app.py" ]; then
  fail "The 'app' folder is missing next to the installer. Extract (double-click) the whole zip first, then run the installer from the extracted folder."
fi

# ------------------------------------------------------------------ 1. copy files
say 1 "Copying ArmLab..."
# An ArmLab that is still running would keep serving the old version.
if [ -z "${ARMLAB_NO_STOP:-}" ] && pgrep -f 'python.*server\.app' >/dev/null 2>&1; then
  echo "   Closing the ArmLab that is running..."
  pkill -f 'python.*server\.app' 2>/dev/null || true
  sleep 2
fi
mkdir -p "$INSTALL" || fail "Could not create $INSTALL"
# ArmLab saves the arm roles (Swap arms) in config.json: remember the old one.
if [ -f "$INSTALL/config.json" ]; then cp -f "$INSTALL/config.json" "$INSTALL/config.previous.json"; fi
# Copies over the old version and never deletes, so the user's own
# calibration and tricks (which are not in the zip) survive a re-install.
cp -R "$HERE/app/." "$INSTALL/" || fail "Could not copy the ArmLab files to $INSTALL"
# The program folders hold no user files: drop files that ArmLab no longer has.
for d in server web; do
  rsync -a --delete --exclude __pycache__ "$HERE/app/$d/" "$INSTALL/$d/" 2>/dev/null || true
done
find "$INSTALL" -name __pycache__ -prune -o -name '*.pyc' -type f -exec rm -f {} + 2>/dev/null || true
# Files from a downloaded zip are quarantined; clear that for our own copy.
if command -v xattr >/dev/null 2>&1; then
  xattr -dr com.apple.quarantine "$INSTALL" 2>/dev/null || true
fi

# ------------------------------------------------------------------ 2. uv
say 2 "Getting the uv tool (downloads Python and packages)..."
UV=""
if [ -z "${ARMLAB_FORCE_UV_DOWNLOAD:-}" ] && command -v uv >/dev/null 2>&1; then
  UV="$(command -v uv)"
  echo "   Using the uv already on this Mac: $UV"
fi
find_local_uv() {
  for c in "$INSTALL/uv/uv" "$INSTALL/uv/bin/uv"; do
    if [ -x "$c" ]; then echo "$c"; return 0; fi
  done
  return 1
}
if [ -z "$UV" ]; then
  UV="$(find_local_uv || true)"
  if [ -z "$UV" ]; then
    echo "   Downloading uv..."
    for attempt in 1 2; do
      if curl -LsSf https://astral.sh/uv/install.sh \
           | env UV_INSTALL_DIR="$INSTALL/uv" UV_NO_MODIFY_PATH=1 INSTALLER_NO_MODIFY_PATH=1 sh; then
        :
      fi
      UV="$(find_local_uv || true)"
      [ -n "$UV" ] && break
      echo "   Download failed, trying again..."
      sleep 3
    done
    [ -n "$UV" ] || fail "Could not download uv. Check the internet connection and try again. On a school or work Mac, security software may be blocking the download: ask a helper."
  fi
  echo "   uv ready: $UV"
fi

# ------------------------------------------------------------------ 3. python
say 3 "Setting up Python (first time: downloads about 40 MB)..."
export UV_PYTHON_INSTALL_DIR="$INSTALL/python"
# Only use a Python that uv downloads itself: never probe /usr/bin/python3, which on a
# Mac without developer tools pops up an "install command line tools" dialog.
export UV_PYTHON_PREFERENCE=only-managed
# Crowded workshop wifi: be patient and retry. Trust the macOS keychain, so
# Macs with company or school TLS inspection still work.
export UV_HTTP_TIMEOUT=300 UV_HTTP_RETRIES=5 UV_SYSTEM_CERTS=1
VENV="$INSTALL/.venv"
PY="$VENV/bin/python"
if [ ! -x "$PY" ]; then
  "$UV" venv --python 3.12 "$VENV" || { echo "   Trying again..."; sleep 3; "$UV" venv --python 3.12 "$VENV" || true; }
  [ -x "$PY" ] || fail "Could not set up Python. Check the internet connection and try again."
else
  echo "   Python is already set up."
fi

# ------------------------------------------------------------------ 4. packages
say 4 "Installing the packages ArmLab needs..."
REQ="$INSTALL/requirements-runtime.txt"
"$UV" pip install --python "$PY" -r "$REQ" \
  || { echo "   Trying again..."; sleep 3; "$UV" pip install --python "$PY" -r "$REQ"; } \
  || fail "Could not install the packages. Check the internet connection and try again."
"$PY" -c 'import serial, fastapi, uvicorn, websockets' \
  || fail "The packages were installed but Python cannot load them."
if [ -f "$INSTALL/config.previous.json" ]; then
  "$PY" "$HERE/setup/keep_arm_roles.py" "$INSTALL/config.previous.json" "$INSTALL/config.json" || true
  rm -f "$INSTALL/config.previous.json"
fi

# ------------------------------------------------------------------ 5. launcher
say 5 "Adding the ArmLab launcher..."
Q_INSTALL="$(printf '%q' "$INSTALL")"
write_launcher() {
  cat > "$1" <<EOF || return 1
#!/bin/bash
# Double-click to start ArmLab. Extra options: --sim  --port /dev/cu.xxx  --http-port 8001
cd $Q_INSTALL || { echo "ArmLab is not installed in $Q_INSTALL"; read -r -p "Press Enter to close... " _; exit 1; }
echo "Starting ArmLab... your browser will open in a moment."
# Already running? Close it first and start fresh (like ArmLab.exe does on Windows).
# Two copies at once would share the arm's USB port.
if [ -z "\${ARMLAB_NO_STOP:-}" ] && pgrep -f 'python.*server\.app' >/dev/null 2>&1; then
  echo "Another ArmLab is running: restarting it..."
  pkill -f 'python.*server\.app' 2>/dev/null
  i=0
  while [ \$i -lt 50 ] && curl -s -o /dev/null --max-time 1 http://127.0.0.1:8000/; do sleep 0.2; i=\$((i+1)); done
  sleep 1
fi
echo "Keep this window open while you use ArmLab. Close it (or press Ctrl+C) to stop ArmLab."
./.venv/bin/python -m server.app "\$@"
status=\$?
# 130 = Ctrl+C, 143 = closed by a newer ArmLab starting up
if [ \$status -ne 0 ] && [ \$status -ne 130 ] && [ \$status -ne 143 ]; then
  echo
  echo "ArmLab stopped with an error. Read the message above."
  read -r -p "Press Enter to close... " _
fi
EOF
  chmod +x "$1"
}
write_launcher "$INSTALL/Start ArmLab.command"
NEXT_TIME="Next time, double-click \"Start ArmLab\" in the ArmLab folder in your home folder ($INSTALL)."
if mkdir -p "$DESKTOP" 2>/dev/null && write_launcher "$DESKTOP/ArmLab.command" 2>/dev/null; then
  echo "   Desktop launcher: $DESKTOP/ArmLab.command"
  NEXT_TIME="Next time, just double-click \"ArmLab\" on your Desktop."
else
  echo "   Could not add a launcher to the Desktop (permission was not given)."
  echo "   Start ArmLab next time by double-clicking: $INSTALL/Start ArmLab.command"
fi

trap - ERR
printf '\n \033[32mArmLab is installed.\033[0m\n'

if [ -n "${ARMLAB_NO_LAUNCH:-}" ]; then exit 0; fi
echo
echo " $NEXT_TIME"
echo
# Started by "Update now" in ArmLab: that browser page is still open and reloads itself.
if [ -n "${ARMLAB_UPDATE:-}" ]; then exec "$INSTALL/Start ArmLab.command" --no-browser; fi
exec "$INSTALL/Start ArmLab.command"
