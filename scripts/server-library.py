"""Back up or restore an always-on server's library, and set up its library
folder (scripts/server.sh).

Runs inside the api container (`python - backup|inspect|restore|result|folder
... < this file`), and talks to the api there like the desktop app's Settings >
Backup does (apps/desktop/src/backup.js). Paths are the container's.
"""

import json
import sys
import time
import urllib.error
import urllib.request

API = "http://127.0.0.1:8000/api"


def call(route, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(f"{API}/{route}", data, {"content-type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as res:
            return json.load(res)
    except urllib.error.HTTPError as err:
        try:
            detail = json.load(err)["detail"]
        except (ValueError, KeyError):
            detail = None
        sys.exit(f"FAIL: {detail if isinstance(detail, str) else f'Kotoba answered {err.code}'}")


def follow(goal):
    """Waits for the running job to reach the state `goal`."""
    while True:
        status = call("backup/status")
        if status["state"] == goal:
            return status
        if status["state"] != "running":
            sys.exit(f"FAIL: {status['error'] or status['state']}")
        time.sleep(0.5)


def main(command, path=None, *flags):
    if command == "backup":
        call("backup/create", {"path": path, "include_audio": "--audio" in flags, "include_library": True})
        for name in follow("done")["library_unreadable"]:
            print(f"Left out, it can't be read: {name}", file=sys.stderr)
    elif command == "inspect":
        info = call("backup/inspect", {"path": path})
        audio = "with" if info["audio"] else "without"
        print(f"Made {info['created_at']} by Kotoba {info['app_version']}: {info['books']} books, {audio} prepared audio,")
        print(f"{info['voices']} voices of your own, {info['library_files']} files from the library folder.")
        print(f"This server has {call('backup/estimate')['books']} books now.")
    elif command == "restore":
        folder = call("backup/inspect", {"path": path})["library_folder"]
        call("backup/restore", {"path": path, "library_folder": folder})
        follow("ready")
    elif command == "folder":  # a new server's: books put there show up by themselves
        if not call("settings")["library_folder_path"]:
            call("settings", {"library_folder_path": path}, "PUT")
    elif command == "result":  # after the restart
        if call("backup/status")["last_restore"] != "ok":
            sys.exit("FAIL: the restored library couldn't be opened, so the old one is back. See the logs.")


main(*sys.argv[1:])
