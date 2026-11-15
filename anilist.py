import hashlib
import json
import threading
import time
import urllib.error
import urllib.request

URL = "https://graphql.anilist.co"
UA = "ANIKIR/1.0 (personal anime tracker)"
TTL = 20 * 60
TTL_SCHEDULE = 10 * 60
MAX_ENTRIES = 800
MAX_QUERY = 20_000
WAIT_MAX = 20

_lock = threading.Lock()
_cache = {}
_inflight = {}
_net = threading.Semaphore(2)
_state = {"blocked_until": 0.0}
stats = {"hits": 0, "misses": 0, "limited": 0, "stale": 0}
log = lambda msg: None


class AniListError(Exception):
    def __init__(self, msg, status=502):
        super().__init__(msg)
        self.status = status


def _key(query, variables):
    return hashlib.sha256((query + "\n" + json.dumps(variables or {}, sort_keys=True)).encode()).hexdigest()


def _cacheable(status, body):
    return status == 200 and b'"errors"' not in body


def fetch(query, variables=None, fresh=False):
    if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY:
        raise AniListError("Bad query", 400)
    if query.lstrip().lower().startswith("mutation"):
        raise AniListError("Only read queries are allowed", 400)
    if variables is not None and not isinstance(variables, dict):
        raise AniListError("Bad variables", 400)
    key = _key(query, variables)
    while True:
        with _lock:
            e = _cache.get(key)
            if e and e[0] > time.time() and not fresh:
                e[2] = time.time()
                stats["hits"] += 1
                return 200, e[1]
            ev = _inflight.get(key)
            mine = ev is None
            if mine:
                ev = _inflight[key] = threading.Event()
        if mine:
            break
        ev.wait(WAIT_MAX + 25)
        fresh = False
    try:
        status, body = _ask(query, variables)
        if _cacheable(status, body):
            with _lock:
                now = time.time()
                _cache[key] = [now + (TTL_SCHEDULE if "airingSchedules" in query else TTL), body, now]
                if len(_cache) > MAX_ENTRIES:
                    for k, _ in sorted(_cache.items(), key=lambda kv: kv[1][2])[: len(_cache) - MAX_ENTRIES]:
                        _cache.pop(k, None)
        stats["misses"] += 1
        return status, body
    except AniListError:
        with _lock:
            e = _cache.get(key)
        if e:
            stats["stale"] += 1
            return 200, e[1]
        raise
    finally:
        with _lock:
            _inflight.pop(key, None)
        ev.set()


def _ask(query, variables):
    data = json.dumps({"query": query, "variables": variables or {}}).encode()
    for attempt in range(4):
        wait = _state["blocked_until"] - time.time()
        if wait > 0:
            if wait > WAIT_MAX:
                raise AniListError("AniList is busy. Try again in a minute.", 429)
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
    raise AniListError("AniList is busy. Try again in a minute.", 429)


def query(q, variables=None, fresh=False):
    status, body = fetch(q, variables, fresh)
    try:
        j = json.loads(body)
    except ValueError:
        raise AniListError(f"AniList returned an error ({status}).")
    if j.get("errors"):
        raise AniListError("AniList: " + str(j["errors"][0].get("message", "error")), status)
    if status != 200:
        raise AniListError(f"AniList returned an error ({status}).", status)
    return j.get("data") or {}
