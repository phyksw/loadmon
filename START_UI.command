#!/bin/sh
# lensrestore: opens the program's page in the web browser (macOS: double-click START_UI.command; Linux: sh start_ui.sh).
# The first time it makes a Python environment (.venv) in this folder; the page then installs the packages.
# Without 64-bit Python 3.12 or newer it asks, then downloads Python into this folder (.python): a python-build-standalone
# build (the portable CPython that uv uses), checked against its published SHA-256. Nothing is installed on the computer.
cd "$(dirname "$0")" || exit 1
unset PYTHONHOME PYTHONPATH
PY=.venv/bin/python
NEED='import sys, struct; sys.exit(0 if sys.version_info >= (3, 12) and struct.calcsize("P") == 8 else 1)'
# Intel Macs: the program's packages exist for Python 3.12 only
[ "$(uname -s)-$(uname -m)" = Darwin-x86_64 ] && NEED='import sys, struct; sys.exit(0 if sys.version_info[:2] == (3, 12) and struct.calcsize("P") == 8 else 1)'
PBS_URL=https://github.com/astral-sh/python-build-standalone/releases/download/20261201
PBS_PY=3.12.16+20261201
healthy() { [ -x "$PY" ] && "$PY" -c "import pip; $NEED" >/dev/null 2>&1; }
give_up() {
  for line in "$@"; do echo "$line"; done
  printf "Press Enter to close. "
  read -r _
  exit 1
}
unlock() { rmdir .setup.lock 2>/dev/null; }
make_venv() {    # $1 = a Python; true when the new environment works, otherwise the new .venv is removed
  echo "Making the Python environment (.venv) with $1 ..."
  if "$1" -m venv .venv && healthy; then return 0; fi
  rm -rf .venv
  return 1
}
own_build() {    # the build for this computer: "<target> <sha256>"; nothing when there is none
  case "$(uname -s)-$(uname -m)" in
    Darwin-arm64) echo "aarch64-apple-darwin 36a3944fac60849b70a557f7b3ae6bbe71ffd8776a903b836e9517067de83f65" ;;
    Darwin-x86_64) echo "x86_64-apple-darwin 67787e702e1deee0e5b718668371b122ae3df669298890c47a5a1b03874b1607" ;;
    Linux-x86_64) echo "x86_64-unknown-linux-gnu 9c494efad4224aa6f6ed2e0083ff26abd2a743c6698451fd99758974b453a617" ;;
    Linux-aarch64|Linux-arm64) echo "aarch64-unknown-linux-gnu 75e8448caee1ad84d8ed3b923e7f48046da746b5f944acc9ff0834b5d27d4f67" ;;
  esac
}
sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  elif command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1" | cut -d' ' -f1
  fi
}
fetch() {        # $1 = address, $2 = file
  if command -v curl >/dev/null 2>&1; then curl -fL --retry 2 -o "$2" "$1"
  elif command -v wget >/dev/null 2>&1; then wget -O "$2" "$1"
  else echo "Neither curl nor wget is on this computer."; return 1
  fi
}
get_python() {   # downloads the program's own Python into .python
  set -- $(own_build)
  [ -n "$1" ] || give_up "64-bit Python 3.12 or newer was not found, and there is no Python download for this computer ($(uname -s) $(uname -m))." \
    "Install Python 3.12 (https://www.python.org/downloads/), then run this again."
  echo
  echo "64-bit Python 3.12 or newer was not found on this computer."
  echo "The program can download its own Python ${PBS_PY%%+*} (python-build-standalone, about 30 MB, from github.com) into this folder (.python)."
  echo "The file is checked against its published SHA-256. Nothing is installed on the computer itself."
  printf "Download it now? [Y/n] "
  read -r answer
  case "$answer" in [nN]*) give_up "Install Python 3.12 (https://www.python.org/downloads/), then run this again." ;; esac
  rm -rf .python.part
  mkdir .python.part || give_up "This folder cannot be written to. Copy the program to a folder you can write to, then run this again."
  url="$PBS_URL/cpython-$(echo "$PBS_PY" | sed 's/+/%2B/')-$1-install_only_stripped.tar.gz"
  echo "Downloading $url ..."
  if ! fetch "$url" .python.part/python.tar.gz; then
    rm -rf .python.part
    give_up "Python could not be downloaded. Check the internet connection (and the proxy, if your company uses one)," \
      "or install Python 3.12 (https://www.python.org/downloads/), then run this again."
  fi
  got=$(sha256_of .python.part/python.tar.gz)
  if [ "$got" != "$2" ]; then
    rm -rf .python.part
    give_up "The downloaded file is not the expected one (its SHA-256 is ${got:-unknown}). Install Python 3.12 instead, then run this again."
  fi
  echo "Unpacking ..."
  if ! { tar -xzf .python.part/python.tar.gz -C .python.part && [ -x .python.part/python/bin/python3 ]; }; then
    rm -rf .python.part
    give_up "Python could not be unpacked in this folder."
  fi
  if ! .python.part/python/bin/python3 -c "$NEED" >/dev/null 2>&1; then
    rm -rf .python.part
    give_up "The downloaded Python does not run on this computer. Install Python 3.12 (https://www.python.org/downloads/), then run this again."
  fi
  mv .python.part/python .python || { rm -rf .python.part; give_up "Python could not be put in place in this folder."; }
  rm -rf .python.part
}
[ -f lensrestore/__main__.py ] || give_up "The program's files are not next to this file. Unpack the whole download first," \
  "then run this again in the unpacked folder."
if ! healthy; then
  [ -w . ] || give_up "This folder cannot be written to. Copy the program to a folder you can write to, then run this again."
  # setting up: one window at a time
  mkdir .setup.lock 2>/dev/null || give_up "The program is being set up in another window. Wait until that window opens the page, then run this again." \
    "(If no other window is open, delete the folder .setup.lock in this folder.)"
  trap unlock EXIT
  trap 'exit 1' HUP INT TERM
  if ! healthy; then     # another window may have finished meanwhile
    if [ -e .venv ]; then
      echo "The Python environment in .venv does not work (its Python was removed or moved, or it is older than 3.12)."
      [ -e .venv.broken ] && give_up "Delete the folders .venv and .venv.broken in this folder, then run this again."
      echo "It is kept as .venv.broken and a new one is made."
      mv .venv .venv.broken || give_up "Delete the folder .venv in this folder, then run this again."
    fi
    ok=""
    for c in python3.12 python3.13 python3 python /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 \
             /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 /Library/Frameworks/Python.framework/Versions/3.13/bin/python3; do
      p=$(command -v "$c" 2>/dev/null) || continue
      # macOS without the Command Line Tools: /usr/bin/python3 only offers to install them (a system window)
      if [ "$p" = /usr/bin/python3 ] && [ "$(uname -s)" = Darwin ] && ! xcode-select -p >/dev/null 2>&1; then continue; fi
      if "$p" -c "$NEED" >/dev/null 2>&1; then
        if make_venv "$p"; then ok=1; break; fi
        echo "Python $c could not make the environment here (on Debian or Ubuntu its venv module is a separate package)."
      fi
    done
    if [ -z "$ok" ]; then
      if [ ! -x .python/bin/python3 ]; then
        [ -e .python ] && give_up "The folder .python in this folder is not complete. Delete it, then run this again."
        get_python
      fi
      make_venv .python/bin/python3 || give_up "The program's own Python (.python) could not make the environment in this folder." \
        "Delete the folder .python here and run this again (it is downloaded again), or copy the program to a folder you can write to."
    fi
  fi
  unlock
  trap - EXIT HUP INT TERM
fi
exec "$PY" -m lensrestore ui "$@"
