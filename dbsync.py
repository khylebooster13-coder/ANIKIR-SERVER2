import json
import re
import sqlite3
import threading
import time

import config
import db

EVERY = 60
LISTS = ("anime", "sites", "history", "chats")
USER_COLS = ("id", "username", "display_name", "pw_salt", "pw_hash", "created", "last_login", "avatar")
_MISSING = object()

_run_lock = threading.Lock()
_stop = threading.Event()
_wake = threading.Event()
_thread = None
_status = {"at": None, "ok": None, "text": "Not synced yet.", "busy": False}
log = print


def enabled():
    return db.MODE == "local" and config.DB_SYNC and bool(config.TURSO_URL and config.TURSO_TOKEN)


def status():
    return dict(_status)


def _j(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"))


def merge3(b, s, l):
    if _j(l) == _j(b):
        return s
    if _j(s) == _j(b) or _j(s) == _j(l):
        return l
    if isinstance(b, dict) and isinstance(s, dict) and isinstance(l, dict):
        out = {}
        for k in list(s) + [k for k in l if k not in s]:
            v = merge3(b.get(k, _MISSING), s.get(k, _MISSING), l.get(k, _MISSING))
            if v is not _MISSING:
                out[k] = v
        return out
    if isinstance(b, list) and isinstance(s, list) and isinstance(l, list) and len(b) == len(s) == len(l):
        return [merge3(x, y, z) for x, y, z in zip(b, s, l)]
    return l


def _items(v):
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def merge_list(remote, local, base):
    known = {str(x.get("id")): _j(x) for x in _items(base)}
    mine = {str(x.get("id")): x for x in _items(local)}
    there = {str(x.get("id")) for x in _items(remote)}
    out = []
    for x in _items(remote):
        k = str(x.get("id"))
        m = mine.get(k)
        if m is None:
            if k not in known:
                out.append(x)
            continue
        kb, mj, xj = known.get(k), _j(m), _j(x)
        if kb == mj or mj == xj:
            out.append(x)
        elif kb is not None and kb != xj:
            out.append(merge3(json.loads(kb), x, m))
        elif kb is None:
            out.append(m if (m.get("updated") or 0) > (x.get("updated") or 0) else x)
        else:
            out.append(m)
    added = [x for x in _items(local) if str(x.get("id")) not in there and str(x.get("id")) not in known]
    return added + out


def merge_docs(base, remote, local):
    base = base if isinstance(base, dict) else {}
    remote = remote if isinstance(remote, dict) else {}
    local = local if isinstance(local, dict) else {}
    out = {}
    for k in list(remote) + [k for k in local if k not in remote]:
        if k in LISTS:
            out[k] = merge_list(remote.get(k), local.get(k), base.get(k))
        else:
            v = merge3(base.get(k, _MISSING), remote.get(k, _MISSING), local.get(k, _MISSING))
            if v is not _MISSING:
                out[k] = v
    if isinstance(out.get("history"), list):
        out["history"] = sorted(out["history"], key=lambda h: h.get("t") or 0)[-3000:]
    if isinstance(out.get("chats"), list):
        out["chats"] = out["chats"][:40]
    out.setdefault("anime", [])
    return out


def _local_init():
    with db._lock, db._con:
        db._con.execute("CREATE TABLE IF NOT EXISTS sync_base (kind TEXT NOT NULL, id INTEGER NOT NULL, "
                        "data TEXT NOT NULL, PRIMARY KEY (kind, id))")
        db._con.execute("CREATE TABLE IF NOT EXISTS sync_meta (key TEXT PRIMARY KEY, value TEXT)")
        target = re.sub(r"^\w+://", "", config.TURSO_URL).rstrip("/")
        r = db._con.execute("SELECT value FROM sync_meta WHERE key='turso'").fetchone()
        if not r or r["value"] != target:
            db._con.execute("DELETE FROM sync_base")
            db._con.execute("INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('turso', ?)", (target,))


def _remote():
    rem = db._Turso(config.TURSO_URL, config.TURSO_TOKEN)
    rem.executescript(db.SCHEMA)
    if "avatar" not in {r["name"] for r in rem.execute("PRAGMA table_info(users)")}:
        rem.execute("ALTER TABLE users ADD COLUMN avatar TEXT")
    return rem


def _bases(kind):
    with db._lock:
        rows = db._con.execute("SELECT id, data FROM sync_base WHERE kind=?", (kind,)).fetchall()
    return {r["id"]: json.loads(r["data"]) for r in rows}


def _set_base(kind, i, data):
    with db._lock, db._con:
        if data is None:
            db._con.execute("DELETE FROM sync_base WHERE kind=? AND id=?", (kind, i))
        else:
            db._con.execute("INSERT OR REPLACE INTO sync_base (kind, id, data) VALUES (?,?,?)", (kind, i, _j(data)))


def _row(r):
    return {c: r[c] for c in USER_COLS}


def _local_users():
    with db._lock:
        return {r["id"]: _row(r) for r in db._con.execute(f"SELECT {', '.join(USER_COLS)} FROM users").fetchall()}


def _remote_users(rem):
    return {r["id"]: _row(r) for r in rem.execute(f"SELECT {', '.join(USER_COLS)} FROM users").fetchall()}


def _merge_user(b, r, l):
    if b is None:
        out = dict(r)
    else:
        out = {c: merge3(b.get(c), r.get(c), l.get(c)) for c in USER_COLS}
    out["last_login"] = max(r.get("last_login") or 0, l.get("last_login") or 0) or None
    return out


_SET = ", ".join(f"{c}=?" for c in USER_COLS[1:])
_INS = f"INSERT INTO users ({', '.join(USER_COLS)}) VALUES ({','.join('?' * len(USER_COLS))})"


def _put_local_user(u, new):
    vals = tuple(u[c] for c in USER_COLS)
    with db._lock, db._con:
        if new:
            db._con.execute(_INS, vals)
        else:
            db._con.execute(f"UPDATE users SET {_SET} WHERE id=?", vals[1:] + (u["id"],))


def _put_remote_user(rem, u, new):
    vals = tuple(u[c] for c in USER_COLS)
    if new:
        rem.execute(_INS, vals)
    else:
        rem.execute(f"UPDATE users SET {_SET} WHERE id=?", vals[1:] + (u["id"],))


def _sync_users(rem, notes):
    loc, remu, bases = _local_users(), _remote_users(rem), _bases("user")
    names_l = {u["username"].lower(): i for i, u in loc.items()}
    names_r = {u["username"].lower(): i for i, u in remu.items()}
    both = []
    for i in sorted(set(loc) | set(remu)):
        l, r, b = loc.get(i), remu.get(i), bases.get(i)
        try:
            if l and r:
                if l["username"].lower() != r["username"].lower() and b is None:
                    notes.append(f"account #{i} is {l['username']} here but {r['username']} on Turso (skipped)")
                    continue
                m = _merge_user(b, r, l)
                if _j(m) != _j(l):
                    _put_local_user(m, False)
                    if m["pw_hash"] != l["pw_hash"]:
                        with db._lock, db._con:
                            db._con.execute("DELETE FROM sessions WHERE user_id=?", (i,))
                    notes.append(f"{m['username']} updated here")
                if _j(m) != _j(r):
                    _put_remote_user(rem, m, False)
                    notes.append(f"{m['username']} updated on Turso")
                _set_base("user", i, m)
                both.append(i)
            elif l:
                if b is not None:
                    db.delete_user(i)
                    _set_base("user", i, None)
                    _set_base("doc", i, None)
                    notes.append(f"{l['username']} removed here (deleted on Turso)")
                elif names_r.get(l["username"].lower()) not in (None, i):
                    notes.append(f"{l['username']} exists on Turso with another id (skipped)")
                else:
                    _put_remote_user(rem, l, True)
                    _set_base("user", i, l)
                    both.append(i)
                    notes.append(f"{l['username']} added to Turso")
            elif r:
                if b is not None:
                    rem.run([("DELETE FROM sessions WHERE user_id=?", (i,)), ("DELETE FROM user_data WHERE user_id=?", (i,)),
                             ("DELETE FROM users WHERE id=?", (i,))])
                    _set_base("user", i, None)
                    _set_base("doc", i, None)
                    notes.append(f"{r['username']} removed from Turso (deleted here)")
                elif names_l.get(r["username"].lower()) not in (None, i):
                    notes.append(f"{r['username']} exists here with another id (skipped)")
                else:
                    _put_local_user(r, True)
                    _set_base("user", i, r)
                    both.append(i)
                    notes.append(f"{r['username']} added here")
        except sqlite3.IntegrityError as e:
            notes.append(f"account #{i}: {e} (skipped)")
    db._forget_tokens()
    return both


def _remote_doc(rem, uid):
    r = rem.execute("SELECT doc, updated FROM user_data WHERE user_id=?", (uid,)).fetchone()
    return (json.loads(r["doc"]), r["updated"]) if r else (None, None)


def _write_remote(rem, uid, doc, base_upd):
    raw, now = db._encode(doc), time.time()
    if base_upd is None:
        cur = rem.execute("INSERT INTO user_data (user_id, doc, updated) VALUES (?,?,?) ON CONFLICT(user_id) DO NOTHING",
                          (uid, raw, now))
    else:
        cur = rem.execute("UPDATE user_data SET doc=?, updated=? WHERE user_id=? AND abs(updated - ?) <= 0.001",
                          (raw, now, uid, float(base_upd)))
    return now if cur.rowcount == 1 else None


def _write_local(uid, doc, base_upd):
    raw, now = db._encode(doc), time.time()
    with db._lock, db._con:
        ok = db._update_if(uid, raw, now, base_upd) if base_upd is not None else db._insert_new(uid, raw, now)
    return now if ok else None


def _same(a, b):
    return a is not None and b is not None and abs(a - b) <= 0.001


def _sync_doc(rem, uid, name, b, notes):
    ldoc, lu = db.get_data(uid)
    rdoc, ru = _remote_doc(rem, uid)
    if ldoc is None and rdoc is None:
        return
    lch = b is None or not _same(lu, b["lu"])
    rch = b is None or not _same(ru, b["ru"])
    if b is not None and not lch and not rch:
        return
    if b is not None and lch and not rch:
        merged = ldoc
    elif b is not None and rch and not lch:
        merged = rdoc
    elif ldoc is None:
        merged = rdoc
    elif rdoc is None:
        merged = ldoc
    else:
        merged = merge_docs(b["doc"] if b else None, rdoc, ldoc)
    new_ru, new_lu = ru, lu
    if rdoc is None or _j(merged) != _j(rdoc):
        new_ru = _write_remote(rem, uid, merged, ru)
        if new_ru is None:
            return
        notes.append(f"{name}'s list sent to Turso")
    if ldoc is None or _j(merged) != _j(ldoc):
        new_lu = _write_local(uid, merged, lu)
        if new_lu is None:
            return
        notes.append(f"{name}'s list updated here")
    _set_base("doc", uid, {"doc": merged, "lu": new_lu, "ru": new_ru})


def sync_now():
    if not (config.TURSO_URL and config.TURSO_TOKEN):
        raise db.UserError("Turso isn't set up: add its address and key first.")
    if db.MODE != "local":
        raise db.UserError("Sync is for Local file mode; in Turso mode there's nothing to sync.")
    with _run_lock:
        _status["busy"] = True
        notes = []
        try:
            _local_init()
            rem = _remote()
            ids = _sync_users(rem, notes)
            docs = _bases("doc")
            names = {i: u["username"] for i, u in _local_users().items()}
            for uid in ids:
                _sync_doc(rem, uid, names.get(uid, f"#{uid}"), docs.get(uid), notes)
            text = "; ".join(notes) if notes else "Everything was already the same."
            _status.update(at=time.time(), ok=True, text=text)
            if notes:
                log("Sync with Turso: " + text)
            return notes
        except (sqlite3.Error, db.UserError, OSError, ValueError) as e:
            _status.update(at=time.time(), ok=False, text=str(e))
            raise
        finally:
            _status["busy"] = False


def _loop():
    while not _stop.is_set():
        try:
            sync_now()
        except Exception as e:
            log(f"Sync with Turso failed: {e}")
        _wake.wait(EVERY)
        _wake.clear()


def start(logger=None):
    global _thread, log
    if logger:
        log = logger
    if not enabled() or (_thread and _thread.is_alive()):
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="anikir-dbsync", daemon=True)
    _thread.start()


def stop():
    _stop.set()
    _wake.set()


def poke():
    _wake.set()
