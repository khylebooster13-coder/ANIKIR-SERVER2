import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import config

DATA_DIR = config.DATA_DIR
DB_PATH = DATA_DIR / "anikir.db"
SESSION_DAYS = 30
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")

_lock = threading.Lock()


def _connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    return con


_con = _connect()


def init():
    with _lock, _con:
        _con.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              username TEXT NOT NULL UNIQUE COLLATE NOCASE,
              display_name TEXT NOT NULL,
              pw_salt TEXT NOT NULL,
              pw_hash TEXT NOT NULL,
              created REAL NOT NULL,
              last_login REAL
            );
            CREATE TABLE IF NOT EXISTS sessions (
              token_hash TEXT PRIMARY KEY,
              user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
              created REAL NOT NULL,
              expires REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS user_data (
              user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
              doc TEXT NOT NULL,
              updated REAL NOT NULL
            );
            """
        )
        cols = {r["name"] for r in _con.execute("PRAGMA table_info(users)")}
        if "avatar" not in cols:
            _con.execute("ALTER TABLE users ADD COLUMN avatar TEXT")


def _hash_pw(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 240_000).hex()


def _check_pw(password: str, salt: str, expected: str) -> bool:
    return hmac.compare_digest(_hash_pw(password, salt), expected)


class UserError(ValueError):
    pass


def validate_new_user(username: str, password: str):
    if not USERNAME_RE.match(username or ""):
        raise UserError("Username must be 3 to 32 letters, numbers, dots, dashes or underscores.")
    if len(password or "") < 6:
        raise UserError("Password must be at least 6 characters.")


def create_user(username: str, password: str, display_name: str = "") -> int:
    username = (username or "").strip()
    validate_new_user(username, password)
    salt = secrets.token_hex(16)
    try:
        with _lock, _con:
            cur = _con.execute(
                "INSERT INTO users (username, display_name, pw_salt, pw_hash, created) VALUES (?,?,?,?,?)",
                (username, (display_name or username).strip()[:60], salt, _hash_pw(password, salt), time.time()),
            )
            return cur.lastrowid
    except sqlite3.IntegrityError:
        raise UserError(f'The username "{username}" is already taken.')


def list_users():
    with _lock:
        rows = _con.execute(
            """SELECT u.id, u.username, u.display_name, u.created, u.last_login,
                      d.updated AS data_updated, length(d.doc) AS data_size
               FROM users u LEFT JOIN user_data d ON d.user_id = u.id
               ORDER BY u.username COLLATE NOCASE"""
        ).fetchall()
    return [dict(r) for r in rows]


def set_password(user_id: int, password: str):
    if len(password or "") < 6:
        raise UserError("Password must be at least 6 characters.")
    salt = secrets.token_hex(16)
    with _lock, _con:
        _con.execute("UPDATE users SET pw_salt=?, pw_hash=? WHERE id=?", (salt, _hash_pw(password, salt), user_id))
        _con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


def change_password(user_id: int, old: str, new: str, keep_token: str = None) -> bool:
    if len(new or "") < 6:
        raise UserError("The new password must be at least 6 characters.")
    with _lock:
        r = _con.execute("SELECT pw_salt, pw_hash FROM users WHERE id=?", (user_id,)).fetchone()
    if not r or not _check_pw(old or "", r["pw_salt"], r["pw_hash"]):
        return False
    salt = secrets.token_hex(16)
    with _lock, _con:
        _con.execute("UPDATE users SET pw_salt=?, pw_hash=? WHERE id=?", (salt, _hash_pw(new, salt), user_id))
        _con.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (user_id, _tok_hash(keep_token or "")))
    return True


def rename_user(user_id: int, display_name: str):
    with _lock, _con:
        _con.execute("UPDATE users SET display_name=? WHERE id=?", ((display_name or "").strip()[:60] or "User", user_id))


def delete_user(user_id: int):
    with _lock, _con:
        _con.execute("DELETE FROM users WHERE id=?", (user_id,))


def get_user(user_id: int):
    with _lock:
        r = _con.execute("SELECT id, username, display_name, avatar FROM users WHERE id=?", (user_id,)).fetchone()
    return dict(r) if r else None


AVATAR_RE = re.compile(r"^(https://s4\.anilist\.co/file/anilistcdn/(character/(large|medium)|media/anime/(banner|cover/(large|extraLarge|medium)))"
                       r"/[A-Za-z0-9._-]{1,120}(#p=\d{1,3},\d{1,3},\d(\.\d{1,2})?)?"
                       r"|data:image/(webp|png|jpeg);base64,[A-Za-z0-9+/=]+)$")
AVATAR_MAX = 200_000


def set_profile(user_id: int, display_name: str, avatar):
    name = (display_name or "").strip()[:60]
    if not name:
        raise UserError("Enter a display name.")
    if avatar is not None and (not isinstance(avatar, str) or len(avatar) > AVATAR_MAX or not AVATAR_RE.match(avatar)):
        raise UserError("That picture can't be used. Try a smaller JPG or PNG.")
    with _lock, _con:
        _con.execute("UPDATE users SET display_name=?, avatar=? WHERE id=?", (name, avatar, user_id))
    return get_user(user_id)


def _tok_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(username: str, password: str):
    with _lock:
        r = _con.execute("SELECT * FROM users WHERE username=?", ((username or "").strip(),)).fetchone()
    if not r or not _check_pw(password or "", r["pw_salt"], r["pw_hash"]):
        return None, None
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _lock, _con:
        _con.execute("DELETE FROM sessions WHERE expires < ?", (now,))
        _con.execute(
            "INSERT INTO sessions (token_hash, user_id, created, expires) VALUES (?,?,?,?)",
            (_tok_hash(token), r["id"], now, now + SESSION_DAYS * 86400),
        )
        _con.execute("UPDATE users SET last_login=? WHERE id=?", (now, r["id"]))
    return token, {"id": r["id"], "username": r["username"], "display_name": r["display_name"], "avatar": r["avatar"]}


def user_for_token(token: str):
    if not token:
        return None
    with _lock:
        r = _con.execute(
            """SELECT u.id, u.username, u.display_name, u.avatar FROM sessions s JOIN users u ON u.id = s.user_id
               WHERE s.token_hash=? AND s.expires > ?""",
            (_tok_hash(token), time.time()),
        ).fetchone()
    return dict(r) if r else None


def logout(token: str):
    with _lock, _con:
        _con.execute("DELETE FROM sessions WHERE token_hash=?", (_tok_hash(token or ""),))


MAX_DOC_BYTES = 5_000_000


def get_data(user_id: int):
    with _lock:
        r = _con.execute("SELECT doc, updated FROM user_data WHERE user_id=?", (user_id,)).fetchone()
    if not r:
        return None, None
    return json.loads(r["doc"]), r["updated"]


def _encode(doc):
    raw = json.dumps(doc, separators=(",", ":"))
    if len(raw) > MAX_DOC_BYTES:
        raise UserError("Library is too large to save.")
    return raw


def _write(user_id, raw):
    now = time.time()
    _con.execute(
        "INSERT INTO user_data (user_id, doc, updated) VALUES (?,?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET doc=excluded.doc, updated=excluded.updated",
        (user_id, raw, now),
    )
    return now


def put_data(user_id: int, doc: dict) -> float:
    raw = _encode(doc)
    with _lock, _con:
        return _write(user_id, raw)


def save_data(user_id: int, doc: dict, base):
    raw = _encode(doc)
    with _lock, _con:
        r = _con.execute("SELECT updated FROM user_data WHERE user_id=?", (user_id,)).fetchone()
        if r and not (isinstance(base, (int, float)) and abs(base - r["updated"]) <= 0.001):
            return None
        return _write(user_id, raw)


def modify_data(user_id: int, fn):
    with _lock, _con:
        r = _con.execute("SELECT doc FROM user_data WHERE user_id=?", (user_id,)).fetchone()
        doc = fn(json.loads(r["doc"]) if r else None)
        return doc, _write(user_id, _encode(doc))


init()
