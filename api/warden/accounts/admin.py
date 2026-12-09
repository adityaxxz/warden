"""Admin commands until the admin page exists (4.3). Run on the VM:

docker compose exec -T api python -m warden.accounts.admin allow|waitlist|block <login>
docker compose exec -T api python -m warden.accounts.admin signout <login>
docker compose exec -T api python -m warden.accounts.admin pause|resume|status
"""

import argparse

from warden.accounts import capacity, store
from warden.auth import sessions
from warden.config import get_settings

STATUSES = {"allow": "allowed", "waitlist": "waitlist", "block": "blocked"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="warden.accounts.admin")
    parser.add_argument("command", choices=[*STATUSES, "signout", "pause", "resume", "status"])
    parser.add_argument("login", nargs="?")
    args = parser.parse_args(argv)
    if args.command in STATUSES:
        if not args.login:
            parser.error(f"{args.command} needs a GitHub login")
        row = store.set_beta_status(args.login, STATUSES[args.command])
        if row is None:
            print(f"no account with login {args.login} (they must sign in once first)")
            return 1
        print(f"{row.login}: {row.beta_status}")
        return 0
    if args.command == "signout":
        account = store.find_account(args.login or "")
        if account is None:
            print(f"no account with login {args.login}")
            return 1
        print(f"{account.login}: ended {sessions.end_all(account.id)} session(s)")
        return 0
    if args.command in ("pause", "resume"):
        capacity.set_paused(args.command == "pause", "cli")
    settings = get_settings()
    print(
        f"user jobs paused: {capacity.is_paused()}; sign-ups open: {settings.signups_open}; "
        f"user pool: {capacity.user_slots(settings)} jobs a day"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
