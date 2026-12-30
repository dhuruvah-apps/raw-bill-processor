"""Command line for the API: `gst-api serve` runs the server, `gst-api create-admin` makes the first user, and
`gst-api reset-totp` turns off a user's two-factor sign-in."""
import argparse
import getpass
import sys

from gst_auto.api import security
from gst_auto.api.users import SqliteUserStore
from gst_auto.core.bootstrap import ensure_workspace_files
from gst_auto.core.log_config import audit, setup_logging
from gst_auto.core.network import force_ipv4
from gst_auto.core.secrets import load_secrets_if_available

DEFAULT_HOST = "127.0.0.1"  # not reachable from other machines until you choose a host (or put a reverse proxy in front)
DEFAULT_PORT = 8000


def serve(host: str, port: int, *, behind_proxy: bool) -> int:
    import uvicorn

    ensure_workspace_files()
    setup_logging("api")
    force_ipv4()
    load_secrets_if_available()
    uvicorn.run(
        "gst_auto.api.app:create_app", factory=True, host=host, port=port, workers=1,  # one process: see api/deps.py
        proxy_headers=behind_proxy, forwarded_allow_ips="*" if behind_proxy else None, log_config=None,
    )
    return 0


def create_admin(username: str, password: str | None) -> int:
    ensure_workspace_files()
    setup_logging("api")
    secret = password or getpass.getpass("Password: ")
    if password is None and getpass.getpass("Repeat the password: ") != secret:
        print("The passwords do not match.", file=sys.stderr)
        return 1
    try:
        user = SqliteUserStore().create_user(username, secret, "admin")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    audit("user created", user=user.username, role="admin", by="command line")
    print(f"Admin '{user.username}' created.")
    if security.totp_required_for("admin"):
        print("Admins must set up two-factor sign-in with an authenticator app on first sign-in (POST /auth/totp/setup).")
    return 0


def reset_totp(username: str) -> int:
    """For an admin who has lost their phone and recovery codes, when no other admin can reset them through the API."""
    ensure_workspace_files()
    setup_logging("api")
    store = SqliteUserStore()
    if store.get(username) is None:
        print(f"There is no user '{username}'.", file=sys.stderr)
        return 1
    store.disable_totp(username)
    audit("totp reset", user=username.strip().lower(), by="command line")
    print(f"Two-factor sign-in is off for '{username.strip().lower()}'. They can set it up again after signing in.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gst-api", description="Raw Bill Processor REST API")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("serve", help="run the API server")
    run.add_argument("--host", default=DEFAULT_HOST)
    run.add_argument("--port", type=int, default=DEFAULT_PORT)
    run.add_argument("--behind-proxy", action="store_true", help="trust X-Forwarded-* headers from a reverse proxy on this machine")
    admin = commands.add_parser("create-admin", help="create an admin user")
    admin.add_argument("username")
    admin.add_argument("--password", help="the password (asked for when left out, which keeps it out of your shell history)")
    reset = commands.add_parser("reset-totp", help="turn off a user's two-factor sign-in (lost phone and recovery codes)")
    reset.add_argument("username")
    args = parser.parse_args(argv)
    if args.command == "serve":
        return serve(args.host, args.port, behind_proxy=args.behind_proxy)
    if args.command == "reset-totp":
        return reset_totp(args.username)
    return create_admin(args.username, args.password)


if __name__ == "__main__":
    sys.exit(main())
