#!/usr/bin/env python3
"""Sign this computer in to Fastfold.

    python3 connect.py login     open a browser page to approve, then save an API key
    python3 connect.py whoami    show the account and workspace the saved key belongs to
    python3 connect.py logout    forget the saved key

The key is saved to ~/.fastfold/credentials.json, readable by you only. The Fastfold
Python SDK, the fastfold-cli command and the Fastfold agent skills read it from there.
FASTFOLD_API_KEY, when set, takes priority over the saved key.

This file uses the Python standard library only, so it runs without installing anything.
The same file ships in the SDK as fastfold/connect.py and is served at
https://fastfold.ai/connect.py.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import socket
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

VERSION = "1.0.0"
DEFAULT_API_URL = "https://api.fastfold.ai"
APP_URL = "https://fastfold.ai"
# How to sign in, as told to the user: this file run on its own, or the SDK command.
LOGIN_COMMAND = (
    "curl -fsSL https://fastfold.ai/connect.py | python3 - login" if __name__ == "__main__" else "fastfold-cli login"
)


# ── Saved credentials ────────────────────────────────────────────────────────


def credentials_path() -> Path:
    override = os.environ.get("FASTFOLD_CREDENTIALS_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".fastfold" / "credentials.json"


def load_credentials() -> Dict[str, Any]:
    """The saved credentials, or an empty dict when there are none."""
    try:
        data = json.loads(credentials_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_credentials(data: Dict[str, Any]) -> Path:
    path = credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    # Create the file readable by the owner only before the key is written to it.
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def delete_credentials() -> bool:
    try:
        credentials_path().unlink()
    except FileNotFoundError:
        return False
    return True


def resolve_api_key(explicit: Optional[str] = None) -> Optional[str]:
    """The key to use: an explicit one, then FASTFOLD_API_KEY, then the saved one."""
    for candidate in (explicit, os.environ.get("FASTFOLD_API_KEY"), load_credentials().get("api_key")):
        value = str(candidate or "").strip()
        if value:
            return value
    return None


def resolve_api_url(explicit: Optional[str] = None) -> str:
    for candidate in (
        explicit,
        os.environ.get("FASTFOLD_BASE_URL"),
        os.environ.get("FASTFOLD_API_URL"),
        load_credentials().get("api_url"),
    ):
        value = str(candidate or "").strip()
        if value:
            return value.rstrip("/")
    return DEFAULT_API_URL


# ── HTTP ─────────────────────────────────────────────────────────────────────


class ConnectError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def _request(
    method: str,
    url: str,
    body: Optional[Dict[str, Any]] = None,
    api_key: Optional[str] = None,
    client: Optional[str] = None,
    timeout: float = 30.0,
) -> Tuple[int, Dict[str, Any]]:
    agent = "fastfold-connect/%s" % VERSION
    if client:
        agent += " (%s)" % client
    headers = {"Accept": "application/json", "User-Agent": agent}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = "Bearer %s" % api_key
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            raw = response.read()
    except urllib.error.HTTPError as error:
        status = error.code
        raw = error.read()
    except (urllib.error.URLError, socket.timeout, OSError) as error:
        raise ConnectError("Could not reach %s: %s" % (url, getattr(error, "reason", error)))
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        payload = {}
    return status, payload if isinstance(payload, dict) else {}


def _message(payload: Dict[str, Any], fallback: str) -> str:
    return str(payload.get("message") or payload.get("description") or fallback)


# ── Commands ─────────────────────────────────────────────────────────────────


def detect_client() -> str:
    """Name of the agent running this, when its environment says so."""
    env = os.environ
    if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_ENTRYPOINT"):
        return "Claude Code"
    if env.get("CURSOR_AGENT") or env.get("CURSOR_TRACE_ID"):
        return "Cursor"
    if any(name.startswith("CODEX_") for name in env):
        return "Codex"
    if env.get("SANDWALK_SESSION_ID") or env.get("SANDWALK_HOME"):
        return "Sandwalk"
    return "Terminal"


def device_label() -> str:
    try:
        user = getpass.getuser()
    except Exception:
        user = ""
    host = platform.node() or "computer"
    system = {"Darwin": "macOS"}.get(platform.system(), platform.system())
    name = "%s@%s" % (user, host) if user else host
    return ("%s (%s)" % (name, system) if system else name)[:200]


def whoami(api_key: Optional[str] = None, api_url: Optional[str] = None, client: Optional[str] = None) -> Dict[str, Any]:
    """The account and workspace a key belongs to. Raises ConnectError when the key does not work."""
    key = resolve_api_key(api_key)
    if not key:
        raise ConnectError("Not signed in. Run: %s" % LOGIN_COMMAND, status=401)
    status, payload = _request(
        "GET", resolve_api_url(api_url) + "/v1/agent-connect/whoami", api_key=key, client=client
    )
    if status in (401, 403):
        raise ConnectError("This key is not valid any more. Run: %s" % LOGIN_COMMAND, status=status)
    if status != 200:
        raise ConnectError(_message(payload, "Fastfold answered %s" % status), status=status)
    return payload


def describe(identity: Dict[str, Any]) -> str:
    workspace = identity.get("workspace") or {}
    if workspace.get("type") == "team":
        where = "team %s" % (workspace.get("name") or workspace.get("team_id") or "")
    else:
        where = "personal workspace"
    lines = ["Signed in as %s (%s)" % (identity.get("email") or identity.get("user_id"), where.strip())]
    if identity.get("plan"):
        lines.append("Plan: %s" % identity["plan"])
    if identity.get("credit_balance_usd") is not None:
        lines.append("Credits: $%s" % identity["credit_balance_usd"])
    return "\n".join(lines)


def login(
    api_url: Optional[str] = None,
    client: Optional[str] = None,
    open_browser: bool = True,
    timeout: float = 600.0,
    out: Any = None,
) -> Dict[str, Any]:
    """Ask the user to approve in the browser, then save the key. Returns the saved credentials."""
    out = out or sys.stderr
    base = resolve_api_url(api_url)
    name = client or detect_client()

    status, started = _request(
        "POST",
        base + "/v1/agent-connect/start",
        body={"client": name, "device_label": device_label()},
        client=name,
    )
    if status == 429:
        raise ConnectError("Too many sign-in attempts from this network. Try again in a few minutes.", status=status)
    if status != 200 or not started.get("auth_url") or not started.get("claim_token"):
        raise ConnectError(_message(started, "Could not start sign-in (%s)" % status), status=status)

    url = str(started["auth_url"])
    print("", file=out)
    print("Open this page to connect Fastfold:", file=out)
    print("", file=out)
    print("  %s" % url, file=out)
    print("", file=out)
    if started.get("user_code"):
        print("Type this code on the page: %s" % started["user_code"], file=out)
        print("", file=out)
    opened = False
    if open_browser:
        try:
            opened = bool(webbrowser.open(url))
        except Exception:
            opened = False
    print(
        "Waiting for you to approve%s..." % (" in the browser window that just opened" if opened else ""),
        file=out,
    )
    out.flush()

    interval = max(1.0, float(started.get("interval") or 2))
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(interval)
        try:
            status, claimed = _request(
                "POST", base + "/v1/agent-connect/claim", body={"claim_token": started["claim_token"]}, client=name
            )
        except ConnectError:
            continue  # A dropped connection while waiting is not a refusal.
        if status == 200 and claimed.get("api_key"):
            saved: Dict[str, Any] = {
                "api_key": claimed["api_key"],
                "api_url": base,
                "team_id": claimed.get("team_id"),
                "client": name,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            path = save_credentials(saved)
            print("Connected. The key is saved in %s" % path, file=out)
            return saved
        if status == 409:
            continue
        if status == 429:
            interval = min(interval * 2, 10.0)
            continue
        raise ConnectError(_message(claimed, "Sign-in did not complete (%s)" % status), status=status)
    raise ConnectError("Nobody approved the request in time. Run the command again.")


def logout() -> bool:
    return delete_credentials()


# ── Command line ─────────────────────────────────────────────────────────────


def add_login_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--client", help="Name shown on the approval page, for example 'Claude Code'.")
    parser.add_argument("--no-browser", action="store_true", help="Print the link without opening a browser.")
    parser.add_argument("--base-url", help="API base URL (default %s)." % DEFAULT_API_URL)
    parser.add_argument("--wait", type=float, default=600.0, help="Seconds to wait for approval (default 600).")


def run_login(args: argparse.Namespace) -> int:
    saved = login(
        api_url=args.base_url, client=args.client, open_browser=not args.no_browser, timeout=args.wait
    )
    try:
        print(describe(whoami(api_key=saved["api_key"], api_url=saved["api_url"], client=saved.get("client"))))
    except ConnectError as error:
        print("Saved the key, but could not confirm it: %s" % error, file=sys.stderr)
    return 0


def run_whoami(args: argparse.Namespace) -> int:
    identity = whoami(api_url=getattr(args, "base_url", None), client=load_credentials().get("client"))
    if getattr(args, "json", False):
        print(json.dumps(identity, indent=2))
    else:
        print(describe(identity))
    return 0


def run_logout(_args: argparse.Namespace) -> int:
    if logout():
        print("Signed out. The saved key was removed from this computer.")
        print("To disable the key itself, revoke it at %s/api-keys" % APP_URL)
    else:
        print("There was no saved key.")
    if os.environ.get("FASTFOLD_API_KEY"):
        print("FASTFOLD_API_KEY is still set in this shell and will keep working.")
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="connect.py", description="Sign this computer in to Fastfold.")
    commands = parser.add_subparsers(dest="command", required=True)
    add_login_arguments(commands.add_parser("login", help="Approve in the browser and save an API key."))
    who = commands.add_parser("whoami", help="Show the account the saved key belongs to.")
    who.add_argument("--base-url", help="API base URL (default %s)." % DEFAULT_API_URL)
    who.add_argument("--json", action="store_true", help="Print the full answer as JSON.")
    commands.add_parser("logout", help="Forget the saved key.")
    args = parser.parse_args(argv)
    try:
        if args.command == "login":
            return run_login(args)
        if args.command == "whoami":
            return run_whoami(args)
        return run_logout(args)
    except ConnectError as error:
        print("Error: %s" % error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
