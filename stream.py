import base64
import ipaddress
import json
import re
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

BASE = "https://hianime.fm"
REST = BASE + "/api/theme/"
OBF_KEY = "otaku-embed-v1"
MP_KEY = b"i?LMTAx0Q6,:}50U".ljust(32, b"\x00")
MP_IV = b"W0;27ToaUpl_P%'c"
SKIP_URL = "https://api.aniskip.com/v2/skip-times"
TTL_SEARCH = 24 * 3600
TTL_EPISODES = 3600
TTL_SKIP = 7 * 86400
TTL_SKIP_EMPTY = 24 * 3600
MAX_DISK = 5000

_local = threading.local()
_cache = {}
_cache_lock = threading.Lock()
_db = None
_db_lock = threading.Lock()
_db_puts = 0


class StreamError(Exception):
    def __init__(self, msg, status=502):
        super().__init__(msg)
        self.status = status


def _deps():
    try:
        from bs4 import BeautifulSoup
        from curl_cffi import requests as creq
        return creq, BeautifulSoup
    except ImportError:
        raise StreamError("Streaming needs curl-cffi and beautifulsoup4 installed.", 503)


def _session():
    creq, _ = _deps()
    s = getattr(_local, "session", None)
    if s is None:
        s = creq.Session(impersonate="chrome124")
        s.headers.update({
            "Accept-Language": "en-US,en;q=0.9",
        })
        _local.session = s
    return s


def init(data_dir):
    global _db
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        _db = sqlite3.connect(str(data_dir / "stream_cache.db"), check_same_thread=False, timeout=10)
        _db.execute("PRAGMA journal_mode=WAL")
        _db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, exp REAL, val TEXT, used REAL)")
        _db.commit()
    except sqlite3.Error:
        _db = None


def _disk_get(key, now):
    if _db is None:
        return None
    try:
        with _db_lock:
            row = _db.execute("SELECT exp, val FROM cache WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    if not row or row[0] <= now:
        return None
    try:
        val = json.loads(row[1])
    except ValueError:
        return None
    return row[0], val


def _disk_put(key, exp, val, now):
    global _db_puts
    if _db is None:
        return
    try:
        raw = json.dumps(val, separators=(",", ":"))
    except (TypeError, ValueError):
        return
    try:
        with _db_lock:
            _db.execute("INSERT OR REPLACE INTO cache (key, exp, val, used) VALUES (?,?,?,?)", (key, exp, raw, now))
            _db_puts += 1
            if _db_puts % 200 == 0:
                _db.execute("DELETE FROM cache WHERE exp < ?", (now,))
                _db.execute("DELETE FROM cache WHERE key IN (SELECT key FROM cache ORDER BY used DESC LIMIT -1 OFFSET ?)", (MAX_DISK,))
            _db.commit()
    except sqlite3.Error:
        pass


def _cached(key, ttl, fn, persist=False):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    if persist:
        dhit = _disk_get(key, now)
        if dhit is not None:
            with _cache_lock:
                _cache[key] = dhit
            return dhit[1]
    val = fn()
    exp_ttl = ttl(val) if callable(ttl) else ttl
    exp = now + exp_ttl
    with _cache_lock:
        if len(_cache) > 512:
            _cache.clear()
        _cache[key] = (exp, val)
    if persist:
        _disk_put(key, exp, val, now)
    return val


def _b64(s):
    return base64.b64encode(s.encode("utf-8")).decode()


def _unb64(s):
    if not s:
        return ""
    try:
        return base64.b64decode(s + "=" * (-len(s) % 4)).decode("utf-8", errors="ignore")
    except Exception:
        return ""


def _is_http(url):
    return urlparse(url).scheme in ("http", "https")


def _is_public_http(url):
    p = urlparse(url or "")
    if p.scheme not in ("http", "https"):
        return False
    host = (p.hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        ip_str = info[4][0].split("%")[0]
        try:
            if not ipaddress.ip_address(ip_str).is_global:
                return False
        except ValueError:
            return False
    return True


def _proxy_url(url, ref=None, kind="seg"):
    if not url or not isinstance(url, str):
        return None
    url = url.strip()
    if url.startswith("data:"):
        return None
    if url.startswith("//"):
        url = "https:" + url
    elif url.startswith("/"):
        url = BASE + url
    if not _is_http(url):
        return None
    q = f"u={quote(_b64(url))}&t={kind}"
    if ref:
        q += f"&ref={quote(_b64(ref))}"
    return f"/api/stream/proxy?{q}"


def _get(url, referer=None, timeout=12, retries=3, stream=False, origin=None, xhr=False, public_only=False):
    headers = {"Referer": referer or (BASE + "/")}
    if origin:
        headers["Origin"] = origin
        if "strm.cx" in origin:
            headers["Sec-Fetch-Dest"] = "empty"
            headers["Sec-Fetch-Mode"] = "cors"
            headers["Sec-Fetch-Site"] = "cross-site"
    if xhr:
        headers["X-Requested-With"] = "XMLHttpRequest"
    last_err = None
    for i in range(retries):
        try:
            if public_only:
                cur = url
                r = None
                for _ in range(6):
                    if not _is_public_http(cur):
                        raise StreamError("Blocked URL", 403)
                    r = _session().get(cur, headers=headers, timeout=timeout, stream=stream, allow_redirects=False)
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("Location") or ""
                        try:
                            r.close()
                        except Exception:
                            pass
                        if not loc:
                            raise StreamError("Invalid redirect", 502)
                        cur = urljoin(cur, loc)
                        continue
                    break
                if r is not None and r.status_code == 200:
                    return r
                last_err = f"HTTP {r.status_code if r is not None else 'redirect'}"
            else:
                r = _session().get(url, headers=headers, timeout=timeout, stream=stream)
                if r.status_code == 200:
                    return r
                last_err = f"HTTP {r.status_code}"
        except StreamError:
            raise
        except Exception as e:
            last_err = str(e)
        if i < retries - 1:
            time.sleep(0.5 * (2 ** i))
    raise StreamError(f"Upstream request failed: {last_err}", 502)


def _deobfuscate(blob):
    raw = base64.b64decode(blob + "=" * (-len(blob) % 4)).decode("latin-1")
    klen = len(OBF_KEY)
    xored = "".join(chr(ord(ch) ^ ord(OBF_KEY[i % klen])) for i, ch in enumerate(raw))
    escaped = "".join(c if ord(c) < 0x80 else f"%{ord(c):02X}" for c in xored)
    return json.loads(unquote(escaped, encoding="utf-8"))


def _extract_id(href):
    m = re.search(r"-(\d+)(?:\?|$)", href or "")
    return m.group(1) if m else None


def _parse_cards(html):
    _, BeautifulSoup = _deps()
    soup = BeautifulSoup(html or "", "html.parser")
    out, seen = [], set()
    selectors = (
        ".flw-item",
        ".film_list-wrap .item",
        ".anime-card",
        ".block_area .item",
        ".swiper-slide",
        ".item",
    )

    def img_src(el):
        img = el.select_one("img") if el else None
        if not img:
            return None
        src = img.get("data-src") or img.get("data-original") or img.get("src")
        return src if isinstance(src, str) and not src.startswith("data:") else None

    for sel in selectors:
        for card in soup.select(sel):
            a = card.select_one("a[href*='/watch/'], a[href*='/anime/']")
            if not a:
                continue
            href = a.get("href")
            aid = _extract_id(href)
            if not href or not aid or aid in seen:
                continue
            title = None
            for tsel in ("h3.film-name a", ".film-name a", ".dynamic-name", ".title", "h3", "h2", ".name"):
                el = card.select_one(tsel)
                if el and el.get_text(strip=True):
                    title = el.get_text(strip=True)
                    break
            title = title or a.get("title") or a.get_text(strip=True)
            if not title or len(title) < 2:
                continue
            seen.add(aid)
            out.append({"id": aid, "title": title, "href": href, "poster": _proxy_url(img_src(card), kind="img")})
        if out:
            return out
    return out


def search(query):
    q = (query or "").strip()
    if not q:
        return []
    return _cached(f"srch:{q.lower()}", TTL_SEARCH, lambda: _parse_cards(_get(f"{BASE}/browse?keyword={quote(q)}").text), persist=True)


def _fetch_episodes(anime_id):
    _, BeautifulSoup = _deps()
    r = _get(f"{REST}episode/list/{quote(str(anime_id))}", xhr=True)
    soup = BeautifulSoup(r.json().get("html", ""), "html.parser")
    eps = []
    for a in soup.select("a.ep-item, .ep-item, [data-number], a[href*='?ep=']"):
        n = a.get("data-number")
        eid = a.get("data-id")
        href = a.get("href")
        if not n and href:
            m = re.search(r"[?&]ep=(\d+)", href)
            if m:
                n = m.group(1)
                eid = eid or n
        if n and str(n).isdigit():
            eps.append({"num": int(n), "id": str(eid or n)})
    eps.sort(key=lambda e: e["num"])
    return eps


def episodes(anime_id):
    aid = re.sub(r"[^\d]", "", str(anime_id or ""))
    if not aid:
        raise StreamError("Invalid anime id", 400)
    return _cached(f"eps:{aid}", TTL_EPISODES, lambda: _fetch_episodes(aid), persist=True)


def _fetch_skip(mal, ep):
    url = f"{SKIP_URL}/{mal}/{ep}?types[]=op&types[]=ed&episodeLength=0"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "ANIKIR/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return []
        raise StreamError("Skip lookup unavailable.", 502)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise StreamError("Skip lookup unavailable.", 502)
    out = []
    for row in data.get("results") or []:
        t = row.get("skipType")
        iv = row.get("interval") or {}
        st, en = iv.get("startTime"), iv.get("endTime")
        if t in ("op", "ed") and isinstance(st, (int, float)) and isinstance(en, (int, float)) and en > st >= 0:
            out.append({"skipType": t, "interval": {"startTime": st, "endTime": en}})
    return out


def skip_times(mal_raw, ep_raw):
    mal_s = re.sub(r"[^\d]", "", str(mal_raw or ""))
    ep_s = re.sub(r"[^\d]", "", str(ep_raw or ""))
    if not mal_s or not ep_s:
        raise StreamError("Invalid mal or ep", 400)
    mal, ep = int(mal_s), int(ep_s)
    if mal <= 0 or ep <= 0:
        raise StreamError("Invalid mal or ep", 400)
    return _cached(f"skip:{mal}:{ep}", lambda v: TTL_SKIP if v else TTL_SKIP_EMPTY, lambda: _fetch_skip(mal, ep), persist=True)


def _fetch_servers(ep_id):
    _, BeautifulSoup = _deps()
    r = _get(f"{REST}episode/servers?episodeId={quote(str(ep_id))}", xhr=True)
    soup = BeautifulSoup(r.json().get("html", ""), "html.parser")
    out = []
    for el in soup.select(".server-item"):
        embed = _unb64(el.get("data-hash") or "")
        if embed and _is_http(embed):
            out.append({
                "name": el.get("data-server-name") or "server",
                "type": el.get("data-type") or "sub",
                "embed": embed,
            })
    return out


def _decrypt_mp(enc):
    if not enc or not isinstance(enc, str):
        return None
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        return None
    try:
        b64 = enc.replace("-", "+").replace("_", "/")
        b64 += "=" * (-len(b64) % 4)
        ct = base64.b64decode(b64)
        dec = Cipher(algorithms.AES(MP_KEY), modes.CBC(MP_IV)).decryptor()
        raw = dec.update(ct) + dec.finalize()
        pad = raw[-1]
        if 1 <= pad <= 16:
            raw = raw[:-pad]
        obj = json.loads(raw.decode("utf-8"))
        return obj.get("file") if isinstance(obj, dict) else None
    except Exception:
        return None


def _resolve_mp(embed_url):
    r = _get(embed_url, referer=BASE + "/", timeout=12, retries=2)
    m = re.search(r'data-id=["\'](\d+)["\']', r.text)
    if not m:
        return None
    fid = m.group(1)
    sp = (parse_qs(urlparse(embed_url).query).get("s") or [""])[0]
    gs = f"https://megaplay.buzz/stream/getSources?id={quote(fid)}" + (f"&s={quote(sp)}" if sp else "")
    r2 = _get(gs, referer=embed_url, origin=_origin_of(embed_url), xhr=True, timeout=12, retries=2)
    obj = r2.json()
    m3u8 = _decrypt_mp(obj.get("enc"))
    if not m3u8 or not _is_http(m3u8):
        return None
    subs = []
    for t in obj.get("tracks") or []:
        if (t.get("kind") or "").lower() == "thumbnails":
            continue
        f = t.get("file") or t.get("url") or t.get("src")
        if f:
            subs.append({
                "url": f,
                "label": t.get("label") or t.get("lang") or "Sub",
                "lang": (t.get("lang") or t.get("label") or "en")[:2].lower(),
            })
    return {"m3u8": m3u8, "subtitles": subs, "mp": True, "ref": (_origin_of(embed_url) or "https://megaplay.buzz") + "/"}


def _resolve_strm(embed_url):
    r = _get(embed_url, referer="https://anikir.khria.tech/", timeout=12, retries=2)
    m = re.search(r'<script[^>]*id="strmcx-stream"[^>]*>(.*?)</script>', r.text, re.S)
    if not m:
        return None
    obj = json.loads(m.group(1))
    m3u8 = obj.get("src")
    if not m3u8 or not _is_http(m3u8):
        return None
    subs = []
    for t in obj.get("tracks") or []:
        if (t.get("kind") or "").lower() == "thumbnails":
            continue
        f = t.get("file") or t.get("url") or t.get("src")
        if f:
            subs.append({
                "url": f,
                "label": t.get("label") or t.get("lang") or "Sub",
                "lang": (t.get("lang") or t.get("label") or "en")[:2].lower(),
            })
    return {"m3u8": m3u8, "subtitles": subs, "mp": True, "ref": "https://strm.cx/"}


def _resolve_embed(embed_url):
    host = urlparse(embed_url or "").netloc.lower()
    if "megaplay.buzz" in host:
        return _resolve_mp(embed_url)
    if "strm.cx" in host:
        return _resolve_strm(embed_url)
    r = _get(embed_url, referer=BASE + "/", timeout=12, retries=2)
    m = re.search(r'window\.__P\s*=\s*"([^"]+)"', r.text)
    if not m:
        return None
    obj = _deobfuscate(m.group(1))
    m3u8 = obj.get("src")
    if not m3u8:
        return None
    edges = [h.get("base") for h in ((obj.get("edges") or {}).get("hosts") or []) if h.get("base")]
    if not m3u8.startswith("http") and edges:
        m3u8 = edges[0].rstrip("/") + "/" + m3u8.lstrip("/")
    return {"m3u8": m3u8, "subtitles": obj.get("subtitles") or [], "mp": False}


def _rewrite_manifest(text, base_url, ref):
    base_dir = base_url.rsplit("/", 1)[0] + "/"

    def rw(u):
        absu = u if u.startswith("http") else urljoin(base_dir, u)
        kind = "m3u8" if absu.split("?")[0].lower().endswith(".m3u8") else "seg"
        return _proxy_url(absu, ref=ref, kind=kind) or absu

    text = re.sub(r'URI="([^"]+)"', lambda m: f'URI="{rw(m.group(1))}"', text)
    return "\n".join(line if not line.strip() or line.strip().startswith("#") else rw(line.strip()) for line in text.splitlines())


def _origin_of(url):
    p = urlparse(url or "")
    return f"{p.scheme}://{p.netloc}" if p.scheme in ("http", "https") and p.netloc else None


def _proxy_works(m3u8_url, ref):
    origin = _origin_of(ref)
    key = f"prxok:{urlparse(m3u8_url).netloc}"
    def check():
        try:
            r = _get(m3u8_url, referer=ref, origin=origin, timeout=6, retries=1)
            return r.text.lstrip().startswith("#EXTM3U")
        except StreamError:
            return False
    return _cached(key, 300, check)


def _resolve_candidates(candidates):
    def check(s):
        try:
            res = _cached(f"res:{s['embed']}", 600, lambda u=s["embed"]: _resolve_embed(u))
            return (s, res) if res else None
        except StreamError:
            return None

    if len(candidates) <= 1:
        hits = [check(s) for s in candidates]
    else:
        with ThreadPoolExecutor(max_workers=min(6, len(candidates))) as ex:
            hits = list(ex.map(check, candidates))
    return [h for h in hits if h is not None]


def _with_s(url, sp):
    p = urlparse(url)
    q = parse_qs(p.query)
    q["s"] = [sp]
    return p._replace(query="&".join(f"{k}={quote(v[0])}" for k, v in q.items())).geturl()


def _ass_time(ts):
    parts = ts.strip().split(":")
    if len(parts) != 3:
        return ts.strip()
    h, m, s = parts
    sec, _, frac = s.partition(".")
    return f"{int(h):02d}:{int(m):02d}:{int(sec):02d}.{(frac + '000')[:3]}"


def _clean_sub_text(txt):
    t = re.sub(r"\{[^}]*\}", "", txt or "")
    t = t.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    return t


def _clean_vtt_body(vtt):
    out = []
    for line in vtt.splitlines():
        s = line.strip()
        if not s or s.upper().startswith("WEBVTT") or "-->" in s or s.startswith(("NOTE", "STYLE", "REGION")):
            out.append(line)
        else:
            out.append(_clean_sub_text(line))
    return "\n".join(out)


def _to_vtt(text):
    raw = (text or "").lstrip("\ufeff").strip()
    if not raw:
        return "WEBVTT\n"
    if raw.upper().startswith("WEBVTT"):
        return _clean_vtt_body(raw)
    if "[Script Info]" in raw[:500] or "\nDialogue:" in raw:
        cols, cues = None, []
        for line in raw.splitlines():
            if line.startswith("Format:") and cols is None and "Text" in line:
                cols = [c.strip() for c in line[7:].split(",")]
            elif line.startswith("Dialogue:"):
                c = cols or ["Layer", "Start", "End", "Style", "Name", "MarginL", "MarginR", "MarginV", "Effect", "Text"]
                vals = line[9:].split(",", len(c) - 1)
                if len(vals) < len(c):
                    continue
                row = dict(zip(c, vals))
                txt = _clean_sub_text(row.get("Text", "")).strip()
                if txt:
                    cues.append((_ass_time(row["Start"]), _ass_time(row["End"]), txt))
        cues.sort(key=lambda x: x[0])
        return "WEBVTT\n\n" + "\n\n".join(f"{a} --> {b}\n{t}" for a, b, t in cues) + "\n"
    converted = re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", raw)
    return "WEBVTT\n\n" + _clean_vtt_body(converted) + "\n"


def _extra_candidates(svs, want, mal, ep_num):
    out = []
    mp = [s for s in svs if s["type"] == want and "megaplay.buzz" in s["embed"]]
    for s in mp:
        out.append({"name": s["name"], "type": want, "embed": _with_s(s["embed"], "bcdn")})
    mid = re.sub(r"[^\d]", "", str(mal or ""))
    if not mp and mid:
        base = f"https://megaplay.buzz/stream/mal/{mid}/{ep_num}/{want}"
        out.append({"name": "mal", "type": want, "embed": base + "?s=tcdn"})
        out.append({"name": "mal", "type": want, "embed": base + "?s=bcdn"})
    if mid:
        out.append({"name": "strm", "type": want, "embed": f"https://strm.cx/stream/mal/{mid}/{ep_num}/{want}"})
    return out


def _has_extra(want, mal, ep_num):
    mid = re.sub(r"[^\d]", "", str(mal or ""))
    if not mid:
        return False
    def check():
        cands = _extra_candidates([], want, mid, ep_num)
        hits = _resolve_candidates(cands)
        return any(_proxy_works(r["m3u8"], r.get("ref") or s["embed"]) for s, r in hits)
    return _cached(f"hasx:{want}:{mid}:{ep_num}", 600, check)


_SUB_EN_RE = re.compile(r"\benglish\b|^eng\b", re.I)
_SUB_BAD_RE = re.compile(r"\bsigns?\b|\bsongs?\b|\bforced\b|\bkaraoke\b|s&s", re.I)
_SUB_DLG_RE = re.compile(r"\bdialog(?:ue)?\b|\bfull\b", re.I)


def _sub_rank(s):
    lbl = s.get("label") or ""
    lang = (s.get("lang") or "").lower()
    en = bool(_SUB_EN_RE.search(lbl)) or lang.startswith("en")
    bad = bool(_SUB_BAD_RE.search(lbl))
    dlg = bool(_SUB_DLG_RE.search(lbl))
    if en and dlg and not bad:
        return 0
    if en and not bad:
        return 1
    if en:
        return 2
    return 3


def resolve(anime_id, ep_num, want_type="sub", server_num=None, mal=None):
    eps = episodes(anime_id)
    ep = next((e for e in eps if str(e["num"]) == str(ep_num)), None)
    if not ep:
        raise StreamError("Episode not found", 404)

    svs = _cached(f"srv:{ep['id']}", 600, lambda: _fetch_servers(ep["id"]))
    want = "dub" if want_type == "dub" else "sub"
    want_svs = [s for s in svs if s["type"] == want]
    extra = _extra_candidates(svs, want, mal, ep["num"])
    candidates = want_svs + extra
    if not candidates and svs:
        candidates = svs
    if not candidates:
        raise StreamError("No streaming servers found for this episode", 404)

    working = _resolve_candidates(candidates)
    working = [(s, r) for s, r in working if not r.get("mp") or _proxy_works(r["m3u8"], r.get("ref") or s["embed"])]
    if not working and svs:
        alt = [s for s in svs if s["type"] != want]
        if alt:
            working = _resolve_candidates(alt)
            working = [(s, r) for s, r in working if not r.get("mp") or _proxy_works(r["m3u8"], r.get("ref") or s["embed"])]
    seen, uniq = set(), []
    for s, r in working:
        if r["m3u8"] in seen:
            continue
        seen.add(r["m3u8"])
        uniq.append((s, r))
    working = sorted(uniq, key=lambda x: 0 if _proxy_works(x[1]["m3u8"], x[1].get("ref") or x[0]["embed"]) else 1)
    if not working:
        raise StreamError("No playable stream found", 502)

    server_list = [{"num": i + 1, "label": f"Server {i + 1}"} for i in range(len(working))]
    idx = 0
    if server_num is not None and str(server_num).strip():
        try:
            n = int(server_num)
            if 1 <= n <= len(working):
                idx = n - 1
        except ValueError:
            idx = 0

    chosen, res = working[idx]
    stream_ref = res.get("ref") or chosen["embed"]
    can_proxy = _proxy_works(res["m3u8"], stream_ref)
    subs = []
    for s in res["subtitles"]:
        surl = s.get("url") or s.get("src") or s.get("file")
        if not surl:
            continue
        if not surl.startswith("http"):
            surl = urljoin(chosen["embed"], surl)
        u = _proxy_url(surl, ref=stream_ref, kind="sub")
        if u:
            subs.append({
                "label": s.get("label") or s.get("language") or s.get("lang") or "Sub",
                "lang": s.get("lang") or s.get("language") or "en",
                "url": u,
            })
    subs.sort(key=_sub_rank)

    has_sub = any(s["type"] == "sub" for s in svs) or any(s["type"] == "sub" for s, _ in working)
    has_dub = any(s["type"] == "dub" for s in svs) or any(s["type"] == "dub" for s, _ in working)
    if not has_dub and want == "sub" and mal:
        has_dub = _has_extra("dub", mal, ep["num"])
    elif not has_sub and want == "dub" and mal:
        has_sub = _has_extra("sub", mal, ep["num"])

    return {
        "episode": ep["num"],
        "type": chosen["type"],
        "server": idx + 1,
        "serverLabel": f"Server {idx + 1}",
        "servers": server_list,
        "mode": "hls" if can_proxy else "embed",
        "embed": None if res.get("mp") else chosen["embed"],
        "manifest": _proxy_url(res["m3u8"], ref=stream_ref, kind="m3u8") if can_proxy else None,
        "subtitles": subs if can_proxy else [],
        "hasDub": has_dub,
        "hasSub": has_sub,
    }


def fetch_proxy(u_b64, ref_b64, kind="seg"):
    url = _unb64(u_b64)
    ref = _unb64(ref_b64) or (BASE + "/")
    if not url or not _is_http(url):
        raise StreamError("Invalid URL", 400)
    if not _is_public_http(url):
        raise StreamError("Blocked URL", 403)
    if kind == "seg" and url.split("?")[0].lower().endswith(".m3u8"):
        kind = "m3u8"
    origin = None if kind == "img" else _origin_of(ref)
    r = _get(url, referer=ref, origin=origin, timeout=20, retries=2, stream=(kind in ("seg", "img")), public_only=True)
    if kind == "m3u8":
        return "application/vnd.apple.mpegurl", _rewrite_manifest(r.text, url, ref).encode("utf-8"), None
    if kind == "sub":
        return "text/vtt; charset=utf-8", _to_vtt(r.text).encode("utf-8"), None
    ctype = r.headers.get("Content-Type") or ""
    if kind == "seg" and (not ctype or ctype.lower().startswith(("text/", "image/"))):
        ctype = "video/mp2t"
    default_ctype = "image/jpeg" if kind == "img" else "video/mp2t"
    return ctype or default_ctype, None, r
