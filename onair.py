import json
import random
import shutil
import sys
import urllib.request
from pathlib import Path

DIR = Path(__file__).resolve().parent / "assets" / "onair"
SETS = 3
UA = {"User-Agent": "ANIKIR/1.0", "Content-Type": "application/json", "Accept": "application/json"}
QUERY = ("{Page(perPage:30){media(type:ANIME,sort:TRENDING_DESC,isAdult:false){bannerImage coverImage{medium} "
         "title{english romaji} nextAiringEpisode{episode airingAt} trailer{id site}}}}")


def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]}), timeout=20) as r:
        return r.read()


def _width(jpg):
    i = 2
    while i < len(jpg) - 9:
        if jpg[i] != 0xFF:
            i += 1
            continue
        if jpg[i + 1] in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(jpg[i + 7:i + 9], "big")
        i += 2 + int.from_bytes(jpg[i + 2:i + 4], "big")
    return 0


def _yt(x, size):
    t = x.get("trailer") or {}
    return f"https://i.ytimg.com/vi/{t['id']}/{size}.jpg" if t.get("site") == "youtube" and t.get("id") else None


def _name(m):
    return m["title"]["english"] or m["title"]["romaji"]


def save():
    req = urllib.request.Request("https://graphql.anilist.co", json.dumps({"query": QUERY}).encode(), UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        media = [m for m in json.load(r)["data"]["Page"]["media"] if m.get("bannerImage")]
    stills = []
    for m in media[:15]:
        u = _yt(m, "maxresdefault")
        if not u:
            continue
        try:
            b = _get(u)
        except OSError:
            continue
        if _width(b) >= 1000:
            stills.append((m, b))
        if len(stills) == SETS:
            break
    for m in media:
        if len(stills) == SETS:
            break
        if all(m is not s[0] for s in stills):
            stills.append((m, _get(m["bannerImage"])))
    rest = [m for m in media if all(m is not s[0] for s in stills)]
    rest.sort(key=lambda m: _yt(m, "x") is None)
    tmp = DIR.with_name("onair.new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    sets = []
    deck = random.sample(rest[:12], min(12, len(rest)))
    for n, (m, b) in enumerate(stills, 1):
        (tmp / f"s{n}.jpg").write_bytes(b)
        pick = deck[(n - 1) * 3:(n - 1) * 3 + 3]
        cards = []
        for i, c in enumerate(pick, 1):
            (tmp / f"c{n}{i}.jpg").write_bytes(_get(_yt(c, "mqdefault") or c["bannerImage"]))
            (tmp / f"p{n}{i}.jpg").write_bytes(_get((c.get("coverImage") or {}).get("medium") or c["bannerImage"]))
            a = c.get("nextAiringEpisode") or {}
            cards.append({"title": _name(c), "bn": f"/onair/c{n}{i}.jpg", "cv": f"/onair/p{n}{i}.jpg",
                          "at": a.get("airingAt"), "ep": a.get("episode")})
        sets.append({"still": {"u": f"/onair/s{n}.jpg", "title": _name(m)}, "cards": cards})
    (tmp / "onair.json").write_text(json.dumps(sets, ensure_ascii=False, indent=1), "utf-8")
    shutil.rmtree(DIR, ignore_errors=True)
    tmp.rename(DIR)
    _load.cache = None
    return sets


def _load():
    if _load.cache is None:
        try:
            d = json.loads((DIR / "onair.json").read_text("utf-8"))
            _load.cache = d if isinstance(d, list) else [d]
        except (OSError, ValueError):
            _load.cache = []
    return _load.cache


_load.cache = None


def load():
    sets = _load()
    return random.choice(sets) if sets else None


def picture(name):
    if not name or "/" in name or "\\" in name or not name.endswith(".jpg") or name.startswith("."):
        return None
    try:
        return (DIR / name).read_bytes()
    except OSError:
        return None


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for s in save():
        print("Saved:", s["still"]["title"], "+", ", ".join(c["title"] for c in s["cards"]))
