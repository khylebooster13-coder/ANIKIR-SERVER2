import hashlib
import html
import json
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, wait as _wait
from email.utils import parsedate_to_datetime

FEEDS = [
    {"key": "ann", "name": "Anime News Network", "url": "https://www.animenewsnetwork.com/all/rss.xml?ann-edition=w"},
    {"key": "mal", "name": "MyAnimeList", "url": "https://myanimelist.net/rss/news.xml"},
    {"key": "corner", "name": "Anime Corner", "url": "https://animecorner.me/feed/"},
]
CACHE_SECS = 20 * 60
UA = "Mozilla/5.0 (ANIKIR anime tracker; news reader)"
NS = {
    "media": "http://search.yahoo.com/mrss/",
    "content": "http://purl.org/rss/1.0/modules/content/",
    "dc": "http://purl.org/dc/elements/1.1/",
}
_lock = threading.Lock()
_cache = {"t": 0, "items": [], "errors": {}}
PER_SOURCE = 45
OG_FILE = None
IMG_DIR = None
_og = {}
_known = {}
_net = threading.Semaphore(6)
_save_lock = threading.Lock()
IMG_KEEP = 400


SIZE_FILE = None
_sizes = {}
MEASURE_TOP = 12
_measure_pool = ThreadPoolExecutor(max_workers=6)


def init(data_dir):
    global OG_FILE, IMG_DIR, SIZE_FILE, _og, _sizes
    OG_FILE = data_dir / "news_images.json"
    SIZE_FILE = data_dir / "news_sizes.json"
    IMG_DIR = data_dir / "news_img"
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        _og = json.loads(OG_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        _og = {}
    try:
        _sizes = json.loads(SIZE_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        _sizes = {}


OG_RE = re.compile(r'<meta[^>]+(?:property|name)=["\x27](?:og:image|twitter:image)["\x27][^>]+content=["\x27]([^"\x27]+)', re.I)
OG_RE2 = re.compile(r'<meta[^>]+content=["\x27]([^"\x27]+)["\x27][^>]+(?:property|name)=["\x27](?:og:image|twitter:image)', re.I)
ANN_SMALL = re.compile(r"(animenewsnetwork\.com/thumbnails/)crop600x315[^/]*/")
ANN_THUMB = re.compile(r"(animenewsnetwork\.com/)thumbnails/[^/]+/")


def _dims(b):
    if b[:8] == b"\x89PNG\r\n\x1a\n" and len(b) >= 24:
        return int.from_bytes(b[16:20], "big")
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return int.from_bytes(b[6:8], "little")
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        kind = b[12:16]
        if kind == b"VP8X":
            return 1 + int.from_bytes(b[24:27], "little")
        if kind == b"VP8 ":
            return int.from_bytes(b[26:28], "little") & 0x3FFF
        if kind == b"VP8L":
            return 1 + (int.from_bytes(b[21:25], "little") & 0x3FFF)
    if b[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(b):
            if b[i] != 0xFF:
                i += 1
                continue
            mk = b[i + 1]
            if 0xC0 <= mk <= 0xCF and mk not in (0xC4, 0xC8, 0xCC):
                return int.from_bytes(b[i + 7:i + 9], "big")
            i += 2 + int.from_bytes(b[i + 2:i + 4], "big")
    return None


def _measure(it):
    link = it["link"]
    if link in _sizes:
        return
    url = it.get("image") or _og_image(link)
    if not url:
        return
    it["image"] = url
    try:
        req = urllib.request.Request(ANN_THUMB.sub(r"\1images/", url),
                                     headers={"User-Agent": UA, "Range": "bytes=0-131071", "Referer": link})
        with _net, urllib.request.urlopen(req, timeout=12) as r:
            w = _dims(r.read(131_072))
    except Exception:
        return
    if w:
        _sizes[link] = w
        it["pw"] = w


def _measure_top(items):
    for it in items:
        if it["link"] in _sizes:
            it["pw"] = _sizes[it["link"]]
    todo = [it for it in items[:MEASURE_TOP] if it["link"] not in _sizes]
    if todo:
        futs = [_measure_pool.submit(_measure, it) for it in todo]

        def saved(_f=None):
            if any(not f.done() for f in futs):
                return
            if SIZE_FILE:
                with _save_lock:
                    try:
                        SIZE_FILE.write_text(json.dumps({k: v for k, v in _sizes.items() if k in _known}), "utf-8")
                    except OSError:
                        pass
            _save_og()
        for f in futs:
            f.add_done_callback(saved)
        _wait(futs, timeout=3)
    for it in items:
        if it["link"] in _sizes:
            it["pw"] = _sizes[it["link"]]


def _og_image(link):
    if link in _og:
        return _og[link]
    img = ""
    try:
        req = urllib.request.Request(link, headers={"User-Agent": UA, "Accept": "text/html"})
        with _net, urllib.request.urlopen(req, timeout=12) as r:
            head = r.read(120_000).decode("utf-8", "replace")
        m = OG_RE.search(head) or OG_RE2.search(head)
        if m:
            img = html.unescape(m.group(1))
            if img.startswith("//"):
                img = "https:" + img
    except Exception:
        img = None
    if img is not None:
        _og[link] = img
    return img or None

IMG_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.I)
TAG_RE = re.compile(r"<[^>]+>")


def _clean(text, limit=260):
    t = html.unescape(TAG_RE.sub(" ", text or ""))
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"(The post .* appeared first on .*\.?)$", "", t).strip()
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return t


def _image(item, desc, content):
    for path in ("media:thumbnail", "media:content"):
        el = item.find(path, NS)
        if el is not None and (el.get("url") or (el.text or "").strip().startswith("http")):
            return el.get("url") or el.text.strip()
    enc = item.find("enclosure")
    if enc is not None and (enc.get("type") or "").startswith("image") and enc.get("url"):
        return enc.get("url")
    for blob in (content, desc):
        m = IMG_RE.search(blob or "")
        if m:
            return html.unescape(m.group(1))
    return None


def _bigger(url):
    if not url:
        return url
    url = re.sub(r"/r/\d+x\d+/", "/", url)
    url = re.sub(r"-\d{2,4}x\d{2,4}(\.(?:jpe?g|png|webp))", r"\1", url)
    return url


def _fetch(feed):
    req = urllib.request.Request(feed["url"], headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml"})
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read()
    root = ET.fromstring(raw)
    out = []
    for it in root.iter("item"):
        title = _clean(it.findtext("title"), 200)
        link = (it.findtext("link") or "").strip()
        if not title or not link.startswith("http"):
            continue
        desc = it.findtext("description") or ""
        content = it.findtext("content:encoded", default="", namespaces=NS)
        try:
            ts = parsedate_to_datetime(it.findtext("pubDate") or "").timestamp()
        except (TypeError, ValueError):
            ts = time.time()
        cats = [c.text.strip() for c in it.findall("category") if c.text]
        out.append({
            "id": f"{feed['key']}:{link}",
            "title": title,
            "link": link,
            "source": feed["name"],
            "src": feed["key"],
            "date": ts,
            "summary": _clean(desc or content),
            "image": _bigger(_image(it, desc, content)),
            "thumb": _image(it, desc, content),
            "tags": cats[:4],
        })
    return out


MIN_REFRESH = 60


def get_news(force=False):
    with _lock:
        age = time.time() - _cache["t"]
        if _cache["items"] and (age < MIN_REFRESH or (not force and age < CACHE_SECS)):
            return _cache
    items, errors = [], {}
    with ThreadPoolExecutor(max_workers=len(FEEDS)) as ex:
        futures = {ex.submit(_fetch, f): f for f in FEEDS}
        for fut, f in futures.items():
            try:
                items.extend(fut.result())
            except Exception as e:
                errors[f["key"]] = type(e).__name__
    seen, uniq, per, pool = set(), [], {}, []
    for it in sorted(items, key=lambda x: -x["date"]):
        k = re.sub(r"\W+", "", it["title"].lower())[:60]
        if k in seen:
            continue
        seen.add(k)
        pool.append(it)
        if per.get(it["src"], 0) >= PER_SOURCE:
            continue
        per[it["src"]] = per.get(it["src"], 0) + 1
        uniq.append(it)
    for it in pool:
        if not it["image"] and _og.get(it["link"]):
            it["image"] = _og[it["link"]]
    _known.update({it["link"]: it for it in pool})
    _measure_top(uniq)
    with _lock:
        if uniq or not _cache["items"]:
            _cache.update(t=time.time(), items=uniq[:120], all=pool, errors=errors)
        else:
            _cache["errors"] = errors
        return _cache


def _save_og():
    if not OG_FILE:
        return
    with _save_lock:
        try:
            OG_FILE.write_text(json.dumps({k: v for k, v in _og.items() if k in _known}), "utf-8")
        except OSError:
            pass


def _sniff(data):
    if data[:3] == bytes([0xFF, 0xD8, 0xFF]):
        return "image/jpeg"
    if data[:4] == bytes([0x89]) + b"PNG":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"GIF8":
        return "image/gif"
    if data[4:12] in (b"ftypavif", b"ftypavis"):
        return "image/avif"
    return None


def picture(link, small=False):
    if not _known:
        get_news()
    it = _known.get(link)
    if not it or not IMG_DIR:
        return None
    url = it.get("image")
    if not url:
        url = _og_image(link)
        if not url:
            return None
        it["image"] = url
        _save_og()
    if small:
        big = (it.get("thumb") or url).replace("cdn.myanimelist.net/s/", "cdn.myanimelist.net/r/400x400/s/")
    else:
        big = ANN_SMALL.sub(r"\1crop1200x630/", url)
    f = IMG_DIR / hashlib.sha1(big.encode()).hexdigest()
    try:
        data = f.read_bytes()
        return data, _sniff(data) or "image/jpeg"
    except OSError:
        pass
    data = ctype = None
    for u in dict.fromkeys((big, url)):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA, "Accept": "image/avif,image/webp,image/*", "Referer": link})
            with _net, urllib.request.urlopen(req, timeout=15) as r:
                data = r.read(6_000_001)
        except Exception:
            continue
        ctype = _sniff(data)
        if ctype and len(data) <= 6_000_000:
            break
        data = ctype = None
    if not ctype:
        return None
    try:
        f.write_bytes(data)
        files = sorted(IMG_DIR.iterdir(), key=lambda x: x.stat().st_mtime)
        for old in files[:-IMG_KEEP]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
    return data, ctype


def search(query="", limit=8):
    data = get_news()
    q = [w for w in re.findall(r"\w+", (query or "").lower()) if len(w) > 2]
    items = data.get("all") or data["items"]
    if q:
        items = [i for i in items if all(w in (i["title"] + " " + i["summary"]).lower() for w in q)]
    return items[:limit]
