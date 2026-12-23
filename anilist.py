import calendar
import datetime
import hashlib
import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request

URL = "https://graphql.anilist.co"
UA = "ANIKIR/1.0 (personal anime tracker)"
TTL = 20 * 60
TTL_SCHEDULE = 10 * 60
TTL_MONTH = 60 * 60
TTL_YEAR = 6 * 3600
TTL_LISTS = 60 * 60
TTL_RELATIONS = 3 * 3600
TTL_CHARACTERS = 7 * 86400
TTL_SHARED = 10 * 60
WARM_EVERY = 45 * 60
MEDIA_FIELDS = "id idMal title{english romaji} format episodes status seasonYear genres averageScore popularity coverImage{extraLarge large} bannerImage nextAiringEpisode{episode airingAt} startDate{year month day} trailer{id site thumbnail}"
_SCHED_ITEM = f"episode airingAt media{{{MEDIA_FIELDS} isAdult}}"
MONTH_QUERY = (
    "query($a1:Int,$am:Int,$b1:Int,$d0:FuzzyDateInt,$d1:FuzzyDateInt){"
    f"pr:Page(page:1,perPage:50){{media(type:ANIME,isAdult:false,sort:POPULARITY_DESC,startDate_greater:$d0,startDate_lesser:$d1){{{MEDIA_FIELDS} startDate{{year month day}}}}}} "
    + " ".join(f"a{i}:Page(page:{i},perPage:50){{airingSchedules(airingAt_greater:$a1,airingAt_lesser:$am,sort:TIME){{{_SCHED_ITEM}}}}}" for i in range(1, 6))
    + " "
    + " ".join(f"b{i}:Page(page:{i},perPage:50){{airingSchedules(airingAt_greater:$am,airingAt_lesser:$b1,sort:TIME){{{_SCHED_ITEM}}}}}" for i in range(1, 6))
    + "}"
)
YEAR_QUERY = (
    "query($y:Int){"
    f"w:Page(page:1,perPage:40){{media(type:ANIME,isAdult:false,season:WINTER,seasonYear:$y,sort:POPULARITY_DESC){{{MEDIA_FIELDS} startDate{{year month day}}}}}} "
    f"sp:Page(page:1,perPage:40){{media(type:ANIME,isAdult:false,season:SPRING,seasonYear:$y,sort:POPULARITY_DESC){{{MEDIA_FIELDS} startDate{{year month day}}}}}} "
    f"su:Page(page:1,perPage:40){{media(type:ANIME,isAdult:false,season:SUMMER,seasonYear:$y,sort:POPULARITY_DESC){{{MEDIA_FIELDS} startDate{{year month day}}}}}} "
    f"f:Page(page:1,perPage:40){{media(type:ANIME,isAdult:false,season:FALL,seasonYear:$y,sort:POPULARITY_DESC){{{MEDIA_FIELDS} startDate{{year month day}}}}}}"
    "}"
)
DISC_QUERY = (
    "query($page:Int,$perPage:Int,$sort:[MediaSort],$genres:[String],$sdg:FuzzyDateInt,$sdl:FuzzyDateInt,$format:MediaFormat,$search:String,$status:MediaStatus,$season:MediaSeason,$seasonYear:Int)"
    "{Page(page:$page,perPage:$perPage){pageInfo{hasNextPage} media(type:ANIME,isAdult:false,sort:$sort,genre_in:$genres,startDate_greater:$sdg,startDate_lesser:$sdl,format:$format,search:$search,status:$status,season:$season,seasonYear:$seasonYear){"
    f"{MEDIA_FIELDS}}}}}}}"
)
STALE_MAX = 7 * 86400
MAX_ENTRIES = 800
MAX_DISK = 20_000
MAX_QUERY = 20_000
MAX_SHARE = 1_000_000
WAIT_MAX = 3
WANTED_SECS = 180
MAX_TEXT = 20_000
PIC_HOSTS = ("anilist.co", "anili.st", "ytimg.com", "youtube.com", "youtube-nocookie.com", "dmcdn.net", "dailymotion.com")
VOLATILE = {"popularity", "trending", "favourites", "averageScore", "meanScore", "timeUntilAiring"}

_lock = threading.Lock()
_db_lock = threading.Lock()
_cache = {}
_inflight = {}
_wanted = {}
_pending = {}
_net = threading.Semaphore(2)
_state = {"blocked_until": 0.0, "puts": 0}
_db = None
stats = {"hits": 0, "misses": 0, "limited": 0, "stale": 0, "busy": 0, "shared": 0, "share_wait": 0, "disk": 0}
log = lambda msg: None


class AniListError(Exception):
    def __init__(self, msg, status=502, busy=False):
        super().__init__(msg)
        self.status = status
        self.busy = busy


def init(data_dir):
    global _db
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        _db = sqlite3.connect(str(data_dir / "anilist_cache.db"), check_same_thread=False, timeout=10)
        _db.execute("PRAGMA journal_mode=WAL")
        _db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, exp REAL, body BLOB, used REAL, shared INTEGER)")
        _db.commit()
    except sqlite3.Error:
        _db = None


def _key(query, variables):
    return hashlib.sha256((query + "\n" + json.dumps(variables or {}, sort_keys=True)).encode()).hexdigest()


def ttl_for(query):
    if "pr:Page(" in query and "airingSchedules" in query:
        return TTL_MONTH
    if "w:Page(" in query and "sp:Page(" in query and "season:WINTER" in query:
        return TTL_YEAR
    if "airingSchedules" in query:
        return TTL_SCHEDULE
    if "characters(" in query and "media(" not in query:
        return TTL_CHARACTERS
    if "relations{" in query.replace(" ", "") and "description" not in query:
        return TTL_RELATIONS
    if "idMal_in" not in query and "search:" not in query and "Page(" in query and "sort:" in query:
        return TTL_LISTS
    return TTL


def _cacheable(status, body):
    return status == 200 and b'"errors"' not in body


def _get(key):
    with _lock:
        e = _cache.get(key)
        if e:
            e[2] = time.time()
            return e
    if _db is None:
        return None
    try:
        with _db_lock:
            row = _db.execute("SELECT exp, body, used, shared FROM cache WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    e = [row[0], bytes(row[1]), time.time(), row[3]]
    with _lock:
        _cache[key] = e
        _trim()
    stats["disk"] += 1
    return e


def _trim():
    if len(_cache) > MAX_ENTRIES:
        for k, _ in sorted(_cache.items(), key=lambda kv: kv[1][2])[: len(_cache) - MAX_ENTRIES]:
            _cache.pop(k, None)


def _put(key, body, ttl, shared=0):
    now = time.time()
    with _lock:
        _cache[key] = [now + ttl, body, now, shared]
        _trim()
    if _db is None:
        return
    try:
        with _db_lock:
            _db.execute("INSERT OR REPLACE INTO cache (key, exp, body, used, shared) VALUES (?,?,?,?,?)",
                        (key, now + ttl, body, now, shared))
            _state["puts"] += 1
            if _state["puts"] % 500 == 0:
                _db.execute("DELETE FROM cache WHERE exp < ?", (now - STALE_MAX,))
                _db.execute("DELETE FROM cache WHERE key IN (SELECT key FROM cache ORDER BY used DESC LIMIT -1 OFFSET ?)",
                            (MAX_DISK,))
            _db.commit()
    except sqlite3.Error:
        pass


def _check(query, variables):
    if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY:
        raise AniListError("Bad query", 400)
    if query.lstrip().lower().startswith("mutation"):
        raise AniListError("Only read queries are allowed", 400)
    if variables is not None and not isinstance(variables, dict):
        raise AniListError("Bad variables", 400)


def fetch(query, variables=None, fresh=False, wait=WAIT_MAX):
    _check(query, variables)
    key = _key(query, variables)
    while True:
        e = None if fresh else _get(key)
        if e and e[0] > time.time():
            stats["hits"] += 1
            return 200, e[1]
        with _lock:
            ev = _inflight.get(key)
            mine = ev is None
            if mine:
                ev = _inflight[key] = threading.Event()
        if mine:
            break
        ev.wait(wait + 25)
        fresh = False
    try:
        status, body = _ask(query, variables, wait)
        if _cacheable(status, body):
            _put(key, body, ttl_for(query))
            with _lock:
                _wanted.pop(key, None)
        stats["misses"] += 1
        return status, body
    except AniListError as err:
        e = _get(key)
        if e and e[0] > time.time() - STALE_MAX:
            stats["stale"] += 1
            return 200, e[1]
        if err.busy:
            stats["busy"] += 1
            with _lock:
                now = time.time()
                _wanted[key] = now + WANTED_SECS
                if len(_wanted) > 2000:
                    for k in [k for k, t in _wanted.items() if t < now]:
                        _wanted.pop(k, None)
        raise
    finally:
        with _lock:
            _inflight.pop(key, None)
        ev.set()


def _ask(query, variables, wait_max):
    data = json.dumps({"query": query, "variables": variables or {}}).encode()
    for attempt in range(4):
        wait = _state["blocked_until"] - time.time()
        if wait > 0:
            if wait > wait_max:
                raise AniListError("AniList is busy. Try again in a minute.", 429, busy=True)
            time.sleep(wait)
        req = urllib.request.Request(URL, data=data, headers={
            "Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA})
        try:
            with _net, urllib.request.urlopen(req, timeout=20) as r:
                body = r.read()
                left = r.headers.get("X-RateLimit-Remaining")
            if left and left.isdigit() and int(left) <= 2:
                _state["blocked_until"] = max(_state["blocked_until"], time.time() + 3)
            return 200, body
        except urllib.error.HTTPError as e:
            if e.code == 429:
                stats["limited"] += 1
                ra = e.headers.get("Retry-After") or ""
                secs = int(ra) if ra.isdigit() else 30
                until = time.time() + min(max(secs, 1), 90)
                if until > _state["blocked_until"] + 1:
                    log(f"AniList limit reached: waiting {int(until - time.time())}s before asking again.")
                _state["blocked_until"] = max(_state["blocked_until"], until)
                continue
            return e.code, e.read()
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt >= 2:
                raise AniListError("AniList didn't respond.", 502)
            time.sleep(2)
    raise AniListError("AniList is busy. Try again in a minute.", 429, busy=True)


def _keys(v, out):
    if isinstance(v, dict):
        for k, x in v.items():
            out.add(k)
            _keys(x, out)
    elif isinstance(v, list):
        for x in v:
            _keys(x, out)
    return out


def _host_ok(s):
    m = re.match(r"https://([^/?#:]+)(?::\d+)?(?:[/?#]|$)", s)
    if not m:
        return False
    h = m.group(1).lower()
    return any(h == d or h.endswith("." + d) for d in PIC_HOSTS)


def _values_ok(v, key=""):
    if isinstance(v, dict):
        return all(_values_ok(x, k) for k, x in v.items())
    if isinstance(v, list):
        return all(_values_ok(x, key) for x in v)
    if isinstance(v, str):
        if len(v) > MAX_TEXT:
            return False
        if key == "color":
            return v == "" or bool(re.fullmatch(r"#[0-9A-Fa-f]{3,8}", v))
        if key in ("url", "siteUrl"):
            return bool(re.match(r"https?://", v)) and not re.search(r"[\s\"'<>]", v)
        if re.match(r"(?i)\s*(https?:|//|javascript:|data:)", v):
            return _host_ok(v)
        return True
    return v is None or isinstance(v, (bool, int, float))


def _fingerprint(data):
    def strip(v, key=""):
        if key in VOLATILE:
            return None
        if isinstance(v, dict):
            return {k: strip(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [strip(x, key) for x in v]
        return v
    return hashlib.sha256(json.dumps(strip(data), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _agreed(pairs):
    pairs = list(pairs)
    for i, (u1, a1) in enumerate(pairs):
        for u2, a2 in pairs[i + 1:]:
            if u1 != u2 and a1 != a2:
                return True
    return False


def share(query, variables, payload, who=None, ip=None):
    _check(query, variables)
    key = _key(query, variables)
    now = time.time()
    with _lock:
        if _wanted.get(key, 0) < now:
            raise AniListError("Not needed", 409)
    if not isinstance(payload, dict) or "errors" in payload or not isinstance(payload.get("data"), dict):
        raise AniListError("Bad answer", 400)
    data = payload["data"]
    if not data or any(not re.search(r"(?<![\w$])" + re.escape(k) + r"(?![\w$])", query) for k in _keys(data, set())):
        raise AniListError("Answer doesn't match the question", 400)
    if not _values_ok(data):
        raise AniListError("Answer has values AniList wouldn't send", 400)
    body = json.dumps({"data": data}, separators=(",", ":")).encode()
    if len(body) > MAX_SHARE:
        raise AniListError("Answer too large", 413)
    fp = _fingerprint(data)
    with _lock:
        if len(_pending) > 2000:
            for k in [k for k, p in _pending.items() if p["exp"] < now]:
                _pending.pop(k, None)
        p = _pending.get(key)
        if not p or p["exp"] < now:
            p = _pending[key] = {"exp": now + WANTED_SECS, "votes": {}}
        v = p["votes"].setdefault(fp, {"from": set(), "body": body})
        v["from"].add((who, ip))
        if not _agreed(v["from"]):
            stats["share_wait"] += 1
            return False
        _pending.pop(key, None)
        _wanted.pop(key, None)
        body = v["body"]
    _put(key, body, min(ttl_for(query), TTL_SHARED), shared=1)
    stats["shared"] += 1
    return True


def query(q, variables=None, fresh=False):
    status, body = fetch(q, variables, fresh, wait=20)
    try:
        j = json.loads(body)
    except ValueError:
        raise AniListError(f"AniList returned an error ({status}).")
    if j.get("errors"):
        raise AniListError("AniList: " + str(j["errors"][0].get("message", "error")), status)
    if status != 200:
        raise AniListError(f"AniList returned an error ({status}).", status)
    return j.get("data") or {}


_warm_stop = threading.Event()
_warm_thread = None


def _month_vars(y, m):
    a1 = calendar.timegm((y, m, 1, 0, 0, 0)) - 86400
    am = calendar.timegm((y, m, 16, 0, 0, 0))
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    b1 = calendar.timegm((ny, nm, 2, 0, 0, 0))
    d0 = y * 10000 + m * 100
    d1 = ny * 10000 + nm * 100 + 1
    return {"a1": a1, "am": am, "b1": b1, "d0": d0, "d1": d1}


def _cur_season(now):
    return ("WINTER", "SPRING", "SUMMER", "FALL")[(now.month - 1) // 3], now.year


def warm_schedule(force=False):
    now = datetime.datetime.now(datetime.timezone.utc)
    cur_s, cur_y = _cur_season(now)
    targets = [
        (MONTH_QUERY, _month_vars(now.year, now.month), "month"),
        (YEAR_QUERY, {"y": now.year}, "year"),
        (DISC_QUERY, {"page": 1, "perPage": 16, "sort": ["TRENDING_DESC"]}, "discover-trending"),
        (DISC_QUERY, {"page": 1, "perPage": 16, "sort": ["POPULARITY_DESC"], "season": cur_s, "seasonYear": cur_y}, "discover-season"),
        (DISC_QUERY, {"page": 1, "perPage": 30, "sort": ["POPULARITY_DESC"], "status": "RELEASING"}, "discover-airing"),
    ]
    warmed = 0
    for q, v, label in targets:
        k = _key(q, v)
        if not force:
            e = _get(k)
            if e and e[0] > time.time() + 120:
                continue
        try:
            fetch(q, v, fresh=force, wait=5)
            warmed += 1
        except AniListError as err:
            log(f"Warm ({label}) skipped: {err}")
    return warmed


def start_warmer():
    global _warm_thread
    if _warm_thread and _warm_thread.is_alive():
        return
    _warm_stop.clear()

    def run():
        if _warm_stop.wait(2):
            return
        while not _warm_stop.is_set():
            warm_schedule()
            if _warm_stop.wait(WARM_EVERY):
                return

    _warm_thread = threading.Thread(target=run, name="anikir-anilist-warm", daemon=True)
    _warm_thread.start()


def stop_warmer():
    _warm_stop.set()
