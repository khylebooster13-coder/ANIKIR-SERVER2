import getpass
import sys

import db

USAGE = """python users.py list
python users.py add <username> <email> [display name]
python users.py email <username> <email>
python users.py password <username>
python users.py rename <username> <display name>
python users.py delete <username>
python users.py copy-to-turso [--force]   (copies this PC's local accounts and lists into Turso)"""


def _find(username):
    for u in db.list_users():
        if u["username"].lower() == username.lower():
            return u
    sys.exit(f"No user called {username}.")


def _ask_password():
    pw = getpass.getpass("Password (at least 8 characters, 1 capital letter): ")
    if getpass.getpass("Same password again: ") != pw:
        sys.exit("The passwords don't match. Nothing changed.")
    return pw


def main(args):
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE)
        return
    cmd, rest = args[0], args[1:]
    try:
        if cmd == "list":
            users = db.list_users()
            for u in users:
                print(f"{u['username']:<24} {u['display_name'] or '':<24} {u.get('email') or '(no email)':<32} last sign-in: {u['last_login'] or 'never'}")
            print(f"{len(users)} user{'' if len(users) == 1 else 's'} · database: {db.WHERE}")
        elif cmd == "add" and rest:
            if len(rest) < 2:
                sys.exit("Give the email too: python users.py add <username> <email> [display name]")
            db.validate_new_user(rest[0], "Xxxxxx")
            email = db.clean_email(rest[1])
            if db.email_taken(email):
                sys.exit("That email already has an account.")
            db.create_user(rest[0], _ask_password(), " ".join(rest[2:]), email)
            print(f"Added {rest[0]}.")
        elif cmd == "email" and len(rest) >= 2:
            u = _find(rest[0])
            print(f"Email for {u['username']} set to {db.set_email(u['id'], rest[1])}.")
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
        elif cmd == "copy-to-turso":
            counts = db.copy_local_to_turso(force="--force" in rest)
            print("Copied to Turso: " + ", ".join(f"{n} {t}" for t, n in counts.items()))
        else:
            print(USAGE)
            sys.exit(1)
    except db.UserError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main(sys.argv[1:])
