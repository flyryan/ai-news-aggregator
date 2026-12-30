#!/usr/bin/env python3
"""Set one key in the admin service's env files, on the host.

  sudo deploy/set_admin_key.py NAME [admin] [hero]

It asks for the value without showing it, or reads one line from a pipe. The
value is never an argument, so it reaches no shell history and no process list.
The files (/etc/aatf-admin/admin.env by default) keep their owner and mode.
After a change to admin.env the admin service is restarted and checked.
"""

import getpass
import os
import re
import stat
import subprocess
import sys
import time
import urllib.request

# The overrides exist for tests/admin_key_test.py.
FOLDER = os.environ.get("SET_ADMIN_KEY_DIR", "/etc/aatf-admin")
PORT = os.environ.get("SET_ADMIN_KEY_PORT", "8200")
WAIT_SECONDS = int(os.environ.get("SET_ADMIN_KEY_WAIT", "30"))

USAGE = "usage: set_admin_key.py NAME [admin] [hero]   (it asks for the value)"


def updated(text, name, value):
    lines, written = [], False
    for line in text.splitlines():
        if line.startswith(f"{name}="):
            if written:
                continue  # systemd uses the last one, so keep only one
            line, written = f"{name}={value}", True
        lines.append(line)
    if not written:
        lines.append(f"{name}={value}")
    return "\n".join(lines) + "\n"


def replace(path, text):
    """Write beside the file and rename, so it is never half written."""
    old = os.stat(path)
    new = f"{path}.new"
    if os.path.exists(new):
        os.unlink(new)
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as file:
        os.fchown(fd, old.st_uid, old.st_gid)
        os.fchmod(fd, stat.S_IMODE(old.st_mode))
        file.write(text)
    os.replace(new, path)


def healthy():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        time.sleep(1)
        try:
            with opener.open(f"http://127.0.0.1:{PORT}/api/health", timeout=5):
                return True
        except OSError:
            pass
    return False


def main(args):
    if not args or not re.fullmatch(r"[A-Z][A-Z0-9_]*", args[0]) or set(args[1:]) - {"admin", "hero"}:
        print(USAGE, file=sys.stderr)
        return 2
    name, files = args[0], args[1:] or ["admin"]
    paths = [f"{FOLDER}/{file}.env" for file in dict.fromkeys(files)]

    try:
        texts = [open(path).read() for path in paths]
    except OSError as exc:
        print(f"Nothing was changed: {exc}", file=sys.stderr)
        return 1

    if sys.stdin.isatty():
        value = getpass.getpass(f"Value for {name} (hidden): ").strip()
    else:
        value = sys.stdin.readline().strip()
    # Quotes, backslashes and spaces mean something in a systemd env file.
    if not re.fullmatch(r"[!#-&(-\[\]-~]+", value):
        print("Nothing was changed: the value is empty, or has a space, a quote, "
              "a backslash or a non-ASCII character in it.", file=sys.stderr)
        return 1

    for path, text in zip(paths, texts):
        replace(path, updated(text, name, value))
        print(f"{name} is set in {path} ({len(value)} characters).")

    if "admin" in files:
        restart = subprocess.run(["systemctl", "restart", "aatf-admin.service"])
        if restart.returncode != 0 or not healthy():
            print("The admin service did not come back. See: journalctl -u aatf-admin", file=sys.stderr)
            return 1
        print("The admin service is healthy.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
