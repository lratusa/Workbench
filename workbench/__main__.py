"""Run Workbench on loopback. Tailscale Serve is opt-in, configured by the owner."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess

from .auth import Auth
from .config import DATA, PROJECT, load, write_private
from .push import Push
from .service import build


def new_passcode(data):
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    code = "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(4))
    Auth(data).set_passcode(code)
    Push(data).clear()
    write_private(data / "passcode.txt", code + "\n")


def check_idle(port):
    with socket.socket() as sock:
        try:
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", port))
        except OSError:
            raise SystemExit(f"Port {port} is busy. Stop this instance or select another port.") from None


def tailscale():
    binary = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        info = json.loads(subprocess.check_output([binary, "status", "--json"], timeout=10))
        me = info["Self"]
        login = info["User"][str(me["UserID"])]["LoginName"]
        name = me["DNSName"].rstrip(".").lower()
        if (info["BackendState"] != "Running" or not login.strip()
                or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+\.ts\.net", name)):
            raise ValueError("Identity unavailable")
        return login, [name, name.split(".")[0]]
    except (OSError, subprocess.SubprocessError, TypeError, KeyError, ValueError):
        raise SystemExit("Sign in to Tailscale on this PC first.") from None


def configure(root=None, data=DATA, *, port=None, remote=None, desktop=None):
    data = Path(data).resolve()
    path = data / "config.json"
    previous = load(path) if path.is_file() else None
    if root is None:
        root = previous.root if previous else PROJECT / "examples"
    if port is None:
        port = previous.port if previous else 18473
    if desktop is None:
        desktop = previous.scan_desktop if previous else False
    root = Path(root).resolve()
    if not root.is_dir() or root.is_relative_to(data) or data.is_relative_to(root):
        raise SystemExit("Choose an existing project parent separate from the Workbench data directory.")
    if not 1024 <= port <= 65535:
        raise SystemExit("Choose a port from 1024 to 65535.")
    if previous:
        check_idle(previous.port)
        if previous.root.resolve() != root:
            raise SystemExit("Use a separate WORKBENCH_DATA directory to change the project parent.")
    check_idle(port)
    if remote is None and previous:
        login, hosts = previous.owner_login, previous.hostnames
    else:
        login, hosts = tailscale() if remote else ("", [])
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Settings without a switch here, such as job_timeout, stay as the owner saved them.
    saved = json.loads(path.read_text(encoding="utf-8")) if previous else {}
    settings = dict(saved, root=str(root), owner_login=login, hostnames=hosts, port=port, scan_desktop=desktop)
    if not (data / "auth.json").exists() or (previous and previous.owner_login != login):
        new_passcode(data)
    write_private(path, json.dumps(settings, ensure_ascii=False, indent=2))


def main():
    cli = argparse.ArgumentParser(prog="python -m workbench", description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    init = commands.add_parser("setup", help="Choose a parent folder of trusted projects.")
    init.add_argument("--root", type=Path, help="First run defaults to the included examples.")
    init.add_argument("--port", type=int, help="Loopback port, initially 18473.")
    init.add_argument("--tailscale", action=argparse.BooleanOptionalAction, help="Accept your Tailscale Serve origin and login.")
    init.add_argument("--desktop", action=argparse.BooleanOptionalAction, help="Discover compatible CLI sessions in the chosen tree.")
    commands.add_parser("passcode", help="Rotate the passcode and forget all devices.")
    commands.add_parser("run", help="Start the local server.")
    args = cli.parse_args()
    path = DATA / "config.json"
    if args.command == "setup":
        configure(args.root, port=args.port, remote=args.tailscale, desktop=args.desktop)
    if not path.is_file():
        raise SystemExit("Run uv run --locked python -m workbench setup first.")
    config = load(path)
    if config.scan_desktop and config.port != 18473:
        print("The optional native terminal needs port 18473. Ordinary desktop discovery is still enabled.")
    if args.command == "passcode":
        check_idle(config.port)
        new_passcode(DATA)
    address = f"http://127.0.0.1:{config.port}"
    if args.command != "run":
        print("Private passcode file:", DATA / "passcode.txt")
        print("Start with: uv run --locked python -m workbench run")
        print("Then open", address)
        if config.site:
            print("After configuring Tailscale Serve, open https://" + config.site + "/")
        return
    import uvicorn
    if not config.root.is_dir() or not (DATA / "auth.json").is_file():
        raise SystemExit("Check your project directory and run setup again.")
    print(f"Workbench at {address}   (Ctrl+C to stop)", flush=True)
    with socket.socket() as sock:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", config.port))
        except OSError:
            raise SystemExit(f"Port {config.port} is busy. Check your configuration.") from None
        server = uvicorn.Server(uvicorn.Config(
            build(config), host="127.0.0.1", port=config.port, access_log=False, proxy_headers=False,
            server_header=False, timeout_graceful_shutdown=3,
        ))
        server.run(sockets=[sock])


if __name__ == "__main__":
    main()
