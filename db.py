import base64
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import config

DATA_DIR = config.DATA_DIR
DB_PATH = DATA_DIR / "anikir.db"
SESSION_DAYS = 30
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")
MODE = "turso" if config.TURSO_URL and config.TURSO_TOKEN and config.DB_MODE in ("", "turso") else "local"
WHERE = "Turso (" + re.sub(r"^\w+://", "", config.TURSO_URL) + ")" if MODE == "turso" else str(DB_PATH)

_lock = threading.Lock()
_tok_cache = {}
TOKEN_CACHE_SECS = 30


class _Row(dict):
    pass


class _Cur:
    def __init__(self, rows, lastrowid=None, rowcount=0):
        self.rows, self.lastrowid, self.rowcount = rows, lastrowid, rowcount

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


def _arg(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(bytes(v)).decode()}
    return {"type": "text", "value": str(v)}


def _val(v):
    t = v.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(v["value"])
    if t == "float":
        return float(v["value"])
    if t == "blob":
        return base64.b64decode(v.get("base64") or "")
    return v.get("value")


class _Turso:
    def __init__(self, url, token):
        host = re.sub(r"^(libsql|https?|wss?)://", "", url.strip()).rstrip("/")
        scheme = "http" if url.startswith("http://") else "https"
        self.endpoint = f"{scheme}://{host}/v2/pipeline"
        self.token = token

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        return self.run([(sql, params)])[0]

    def executescript(self, script):
        self.run([(s.strip(), ()) for s in script.split(";") if s.strip()])

    def run(self, stmts):
        body = {"requests": [{"type": "execute", "stmt": {"sql": sql, "args": [_arg(p) for p in params]}}
                             for sql, params in stmts] + [{"type": "close"}]}
        data = json.dumps(body).encode()
        for attempt in range(4):
            req = urllib.request.Request(self.endpoint, data=data, headers={
                "Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    reply = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    raise sqlite3.OperationalError("Turso refused the key (check ANIKIR_TURSO_TOKEN).")
                if attempt == 3 or e.code < 500:
                    raise sqlite3.OperationalError(f"Turso answered {e.code}.")
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt == 3:
                    raise sqlite3.OperationalError("Can't reach Turso.")
            time.sleep(1 + attempt)
        out = []
        for res in reply.get("results", [])[: len(stmts)]:
            if res.get("type") == "error":
                msg = (res.get("error") or {}).get("message", "database error")
                if "UNIQUE" in msg or "CONSTRAINT" in msg.upper():
                    raise sqlite3.IntegrityError(msg)
                raise sqlite3.OperationalError(msg)
            r = res["response"]["result"]
            cols = [c.get("name") for c in r.get("cols", [])]
            rows = [_Row(zip(cols, [_val(v) for v in row])) for row in r.get("rows", [])]
            last = r.get("last_insert_rowid")
            out.append(_Cur(rows, int(last) if last not in (None, "") else None, r.get("affected_row_count") or 0))
        return out


def _connect():
    if MODE == "turso":
        return _Turso(config.TURSO_URL, config.TURSO_TOKEN)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    return con


_con = _connect()

SCHEMA = """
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
CREATE TABLE IF NOT EXISTS pw_resets (
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  code_hash TEXT NOT NULL,
  expires REAL NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL
)
"""


def init():
    with _lock, _con:
        _con.executescript(SCHEMA)
        add_user_cols(_con)


def add_user_cols(con):
    cols = {r["name"] for r in con.execute("PRAGMA table_info(users)")}
    if "avatar" not in cols:
        con.execute("ALTER TABLE users ADD COLUMN avatar TEXT")
    if "email" not in cols:
        con.execute("ALTER TABLE users ADD COLUMN email TEXT")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_email ON users (email COLLATE NOCASE) WHERE email IS NOT NULL")


def _forget_tokens():
    _tok_cache.clear()


def _hash_pw(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 240_000).hex()


def _check_pw(password: str, salt: str, expected: str) -> bool:
    return hmac.compare_digest(_hash_pw(password, salt), expected)


class UserError(ValueError):
    pass


PASSWORD_RULE = "Password needs at least 8 characters and 1 capital letter."


def password_problem(password: str):
    pw = password or ""
    if len(pw) < 8 or not any(c.isupper() for c in pw):
        return PASSWORD_RULE
    return None


def validate_new_user(username: str, password: str):
    if not USERNAME_RE.match(username or ""):
        raise UserError("Username must be 3 to 32 letters, numbers, dots, dashes or underscores.")
    if password_problem(password):
        raise UserError(PASSWORD_RULE)


EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")


def clean_email(email):
    email = (email or "").strip()
    if not email:
        raise UserError("Enter an email address.")
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise UserError("Enter a valid email address.")
    return email


def email_taken(email, but_id=None):
    with _lock:
        r = _con.execute("SELECT id FROM users WHERE email = ? COLLATE NOCASE", (email,)).fetchone()
    return bool(r) and r["id"] != but_id


def set_email(user_id: int, email):
    email = clean_email(email)
    if email_taken(email, user_id):
        raise UserError("That email already has an account.")
    try:
        with _lock, _con:
            _con.execute("UPDATE users SET email=? WHERE id=?", (email, user_id))
    except sqlite3.IntegrityError:
        raise UserError("That email already has an account.")
    _forget_tokens()
    return email


def create_user(username: str, password: str, display_name: str = "", email: str = None) -> int:
    username = (username or "").strip()
    validate_new_user(username, password)
    email = clean_email(email)
    if email_taken(email):
        raise UserError("That email already has an account.")
    salt = secrets.token_hex(16)
    try:
        with _lock, _con:
            cur = _con.execute(
                "INSERT INTO users (username, display_name, pw_salt, pw_hash, created, email) VALUES (?,?,?,?,?,?)",
                (username, (display_name or username).strip()[:60], salt, _hash_pw(password, salt), time.time(), email),
            )
            return cur.lastrowid
    except sqlite3.IntegrityError as e:
        if "email" in str(e).lower():
            raise UserError("That email already has an account.")
        raise UserError(f'The username "{username}" is already taken.')


def list_users():
    with _lock:
        rows = _con.execute(
            """SELECT u.id, u.username, u.display_name, u.email, u.created, u.last_login,
                      d.updated AS data_updated, length(d.doc) AS data_size
               FROM users u LEFT JOIN user_data d ON d.user_id = u.id
               ORDER BY u.username COLLATE NOCASE"""
        ).fetchall()
    return [dict(r) for r in rows]


def set_password(user_id: int, password: str):
    if password_problem(password):
        raise UserError(PASSWORD_RULE)
    salt = secrets.token_hex(16)
    with _lock, _con:
        _con.execute("UPDATE users SET pw_salt=?, pw_hash=? WHERE id=?", (salt, _hash_pw(password, salt), user_id))
        _con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    _forget_tokens()


def change_password(user_id: int, old: str, new: str, keep_token: str = None) -> bool:
    if password_problem(new):
        raise UserError("The new password needs at least 8 characters and 1 capital letter.")
    with _lock:
        r = _con.execute("SELECT pw_salt, pw_hash FROM users WHERE id=?", (user_id,)).fetchone()
    if not r or not _check_pw(old or "", r["pw_salt"], r["pw_hash"]):
        return False
    salt = secrets.token_hex(16)
    with _lock, _con:
        _con.execute("UPDATE users SET pw_salt=?, pw_hash=? WHERE id=?", (salt, _hash_pw(new, salt), user_id))
        _con.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (user_id, _tok_hash(keep_token or "")))
    _forget_tokens()
    return True


def rename_user(user_id: int, display_name: str):
    with _lock, _con:
        _con.execute("UPDATE users SET display_name=? WHERE id=?", ((display_name or "").strip()[:60] or "User", user_id))
    _forget_tokens()


def delete_user(user_id: int):
    with _lock, _con:
        _con.execute("DELETE FROM pw_resets WHERE user_id=?", (user_id,))
        _con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        _con.execute("DELETE FROM user_data WHERE user_id=?", (user_id,))
        _con.execute("DELETE FROM users WHERE id=?", (user_id,))
    _forget_tokens()


RESET_TTL_SECS = 900
RESET_COOLDOWN_SECS = 120
RESET_MAX_ATTEMPTS = 5


def _reset_hash(code: str, salt: str) -> str:
    return salt + ":" + hashlib.sha256((salt + ":" + code).encode()).hexdigest()


def _reset_match(code: str, stored: str) -> bool:
    if ":" not in (stored or ""):
        return False
    salt, _ = stored.split(":", 1)
    return hmac.compare_digest(_reset_hash(code, salt), stored)


def create_reset_code(email: str):
    em = (email or "").strip()
    if not em:
        return None
    now = time.time()
    with _lock:
        u = _con.execute("SELECT id, username, email FROM users WHERE email = ? COLLATE NOCASE", (em,)).fetchone()
        if not u:
            return None
        prev = _con.execute("SELECT created FROM pw_resets WHERE user_id=?", (u["id"],)).fetchone()
        if prev and now - prev["created"] < RESET_COOLDOWN_SECS:
            return None
    code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash = _reset_hash(code, secrets.token_hex(8))
    with _lock, _con:
        _con.execute(
            "INSERT OR REPLACE INTO pw_resets (user_id, code_hash, expires, attempts, created) VALUES (?,?,?,?,?)",
            (u["id"], code_hash, now + RESET_TTL_SECS, 0, now),
        )
    return u["email"], u["username"], code


def reset_password_with_code(email: str, code: str, new_password: str):
    em = (email or "").strip()
    cd = (code or "").strip()
    if not em or not EMAIL_RE.match(em):
        raise UserError("Enter a valid email address.")
    if not re.match(r"^\d{6}$", cd):
        raise UserError("Enter the 6-digit code from your email.")
    if password_problem(new_password):
        raise UserError("The new password needs at least 8 characters and 1 capital letter.")
    now = time.time()
    with _lock:
        u = _con.execute("SELECT id, username FROM users WHERE email = ? COLLATE NOCASE", (em,)).fetchone()
        if not u:
            raise UserError("Invalid or expired reset code.")
        row = _con.execute("SELECT code_hash, expires, attempts FROM pw_resets WHERE user_id=?", (u["id"],)).fetchone()
    if not row or row["expires"] < now or row["attempts"] >= RESET_MAX_ATTEMPTS:
        with _lock, _con:
            _con.execute("DELETE FROM pw_resets WHERE user_id=?", (u["id"],))
        raise UserError("Invalid or expired reset code.")
    if not _reset_match(cd, row["code_hash"]):
        with _lock, _con:
            if row["attempts"] + 1 >= RESET_MAX_ATTEMPTS:
                _con.execute("DELETE FROM pw_resets WHERE user_id=?", (u["id"],))
            else:
                _con.execute("UPDATE pw_resets SET attempts = attempts + 1 WHERE user_id=?", (u["id"],))
        raise UserError("Invalid or expired reset code.")
    salt = secrets.token_hex(16)
    with _lock, _con:
        _con.execute("UPDATE users SET pw_salt=?, pw_hash=? WHERE id=?", (salt, _hash_pw(new_password, salt), u["id"]))
        _con.execute("DELETE FROM sessions WHERE user_id=?", (u["id"],))
        _con.execute("DELETE FROM pw_resets WHERE user_id=?", (u["id"],))
    _forget_tokens()
    return u["username"]


def get_user(user_id: int):
    with _lock:
        r = _con.execute("SELECT id, username, avatar FROM users WHERE id=?", (user_id,)).fetchone()
    return {"id": r["id"], "username": r["username"], "display_name": r["username"], "avatar": r["avatar"]} if r else None


AVATAR_RE = re.compile(r"^(https://s4\.anilist\.co/file/anilistcdn/(character/(large|medium)|media/anime/(banner|cover/(large|extraLarge|medium)))"
                       r"/[A-Za-z0-9._-]{1,120}(#p=\d{1,3},\d{1,3},\d(\.\d{1,2})?)?"
                       r"|data:image/(webp|png|jpeg);base64,[A-Za-z0-9+/=]+)$")
AVATAR_MAX = 200_000


def set_profile(user_id: int, display_name: str, avatar):
    if avatar is not None and (not isinstance(avatar, str) or len(avatar) > AVATAR_MAX or not AVATAR_RE.match(avatar)):
        raise UserError("That picture can't be used. Try a smaller JPG or PNG.")
    with _lock, _con:
        r = _con.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()
        if not r:
            raise UserError("User not found.")
        _con.execute("UPDATE users SET display_name=?, avatar=? WHERE id=?", (r["username"], avatar, user_id))
    _forget_tokens()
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
    return token, {"id": r["id"], "username": r["username"], "display_name": r["username"], "avatar": r["avatar"]}


def user_for_token(token: str):
    if not token:
        return None
    h = _tok_hash(token)
    now = time.time()
    hit = _tok_cache.get(h)
    if hit and hit[0] > now:
        return dict(hit[1]) if hit[1] else None
    with _lock:
        r = _con.execute(
            """SELECT u.id, u.username, u.display_name, u.avatar FROM sessions s JOIN users u ON u.id = s.user_id
               WHERE s.token_hash=? AND s.expires > ?""",
            (h, now),
        ).fetchone()
    user = {"id": r["id"], "username": r["username"], "display_name": r["username"], "avatar": r["avatar"]} if r else None
    if MODE == "turso":
        if len(_tok_cache) > 500:
            _tok_cache.clear()
        _tok_cache[h] = (now + TOKEN_CACHE_SECS, user)
    return dict(user) if user else None


def logout(token: str):
    with _lock, _con:
        _con.execute("DELETE FROM sessions WHERE token_hash=?", (_tok_hash(token or ""),))
    _tok_cache.pop(_tok_hash(token or ""), None)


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


def _insert_new(user_id, raw, now):
    cur = _con.execute(
        "INSERT INTO user_data (user_id, doc, updated) VALUES (?,?,?) ON CONFLICT(user_id) DO NOTHING",
        (user_id, raw, now),
    )
    return cur.rowcount == 1


def _update_if(user_id, raw, now, base):
    cur = _con.execute(
        "UPDATE user_data SET doc=?, updated=? WHERE user_id=? AND abs(updated - ?) <= 0.001",
        (raw, now, user_id, float(base)),
    )
    return cur.rowcount == 1


def put_data(user_id: int, doc: dict) -> float:
    raw = _encode(doc)
    now = time.time()
    with _lock, _con:
        _con.execute(
            "INSERT INTO user_data (user_id, doc, updated) VALUES (?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET doc=excluded.doc, updated=excluded.updated",
            (user_id, raw, now),
        )
    return now


def save_data(user_id: int, doc: dict, base):
    raw = _encode(doc)
    now = time.time()
    with _lock, _con:
        if isinstance(base, (int, float)) and not isinstance(base, bool):
            if _update_if(user_id, raw, now, base):
                return now
            exists = _con.execute("SELECT 1 FROM user_data WHERE user_id=?", (user_id,)).fetchone()
            if exists:
                return None
        return now if _insert_new(user_id, raw, now) else None


def modify_data(user_id: int, fn):
    for _ in range(8):
        with _lock:
            r = _con.execute("SELECT doc, updated FROM user_data WHERE user_id=?", (user_id,)).fetchone()
        old = json.loads(r["doc"]) if r else None
        doc = fn(old)
        raw = _encode(doc)
        now = time.time()
        with _lock, _con:
            ok = _update_if(user_id, raw, now, r["updated"]) if r else _insert_new(user_id, raw, now)
        if ok:
            return doc, now
        time.sleep(0.05)
    raise UserError("Your list changed somewhere else while saving. Try again.")


def turso_test(url, token):
    con = _Turso(url, token)
    con.executescript(SCHEMA)
    return con.execute("SELECT count(*) AS n FROM users").fetchone()["n"]


def copy_local_to_turso(url=None, token=None, force=False):
    url, token = url or config.TURSO_URL, token or config.TURSO_TOKEN
    if not url or not token:
        raise UserError("Turso isn't set up: add its address and key first.")
    if not DB_PATH.exists():
        raise UserError(f"No local database at {DB_PATH}.")
    dst = _Turso(url, token)
    dst.executescript(SCHEMA)
    add_user_cols(dst)
    if not force and dst.execute("SELECT count(*) AS n FROM users").fetchone()["n"]:
        raise UserError("Turso already has accounts. Copy anyway with --force (accounts with the same id are replaced).")
    src = sqlite3.connect(DB_PATH)
    src.row_factory = sqlite3.Row
    src_cols = {r["name"] for r in src.execute("PRAGMA table_info(users)")}
    user_cols = "id, username, display_name, pw_salt, pw_hash, created, last_login" + "".join(
        f", {c}" for c in ("avatar", "email") if c in src_cols)
    counts = {}
    for table, cols in (("users", user_cols),
                        ("user_data", "user_id, doc, updated"),
                        ("sessions", "token_hash, user_id, created, expires")):
        rows = src.execute(f"SELECT {cols} FROM {table}").fetchall()
        names = [c.strip() for c in cols.split(",")]
        marks = ",".join("?" * len(names))
        for i in range(0, len(rows), 20):
            dst.run([(f"INSERT OR REPLACE INTO {table} ({cols}) VALUES ({marks})", tuple(row[n] for n in names))
                     for row in rows[i:i + 20]])
        counts[table] = len(rows)
    src.close()
    _forget_tokens()
    return counts

ERROR = ""
try:
    init()
except sqlite3.Error as e:
    if MODE != "turso":
        raise
    ERROR = str(e)
