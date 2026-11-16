import getpass
import sys

import db


def _find(username):
    for u in db.list_users():
        if u["username"].lower() == username.lower():
            return u
    sys.exit(f"No user called {username}.")


def _ask_password():
    pw = getpass.getpass("Password (at least 6 characters): ")
    if getpass.getpass("Same password again: ") != pw:
        sys.exit("The passwords don't match. Nothing changed.")
    return pw


def main(args):
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__.strip())
        return
    cmd, rest = args[0], args[1:]
    try:
        if cmd == "list":
            users = db.list_users()
            for u in users:
                print(f"{u['username']:<24} {u['display_name'] or '':<24} last sign-in: {u['last_login'] or 'never'}")
            print(f"{len(users)} user{'' if len(users) == 1 else 's'} · data: {db.DATA_DIR}")
        elif cmd == "add" and rest:
            db.validate_new_user(rest[0], "x" * 6)
            db.create_user(rest[0], _ask_password(), " ".join(rest[1:]))
            print(f"Added {rest[0]}.")
        elif cmd == "password" and rest:
            u = _find(rest[0])
            db.set_password(u["id"], _ask_password())
            print(f"New password set for {u['username']}.")
        elif cmd == "rename" and len(rest) >= 2:
            u = _find(rest[0])
            db.rename_user(u["id"], " ".join(rest[1:]))
            print(f"{u['username']} is now shown as {' '.join(rest[1:])}.")
        elif cmd == "delete" and rest:
            u = _find(rest[0])
            if input(f"Delete {u['username']} and their whole list? Type the username to confirm: ").strip() != u["username"]:
                sys.exit("Not deleted.")
            db.delete_user(u["id"])
            print(f"Deleted {u['username']}.")
        else:
            print(__doc__.strip())
            sys.exit(1)
    except db.UserError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main(sys.argv[1:])
