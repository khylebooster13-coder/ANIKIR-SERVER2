import json
import sys
import urllib.request
from pathlib import Path

DIR = Path(__file__).resolve().parent / "assets" / "onair"
UA = {"User-Agent": "ANIKIR/1.0", "Content-Type": "application/json", "Accept": "application/json"}
QUERY = ("{Page(perPage:20){media(type:ANIME,sort:TRENDING_DESC,isAdult:false){bannerImage coverImage{medium} "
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
        m = jpg[i + 1]
        if m in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(jpg[i + 7:i + 9], "big")
        i += 2 + int.from_bytes(jpg[i + 2:i + 4], "big")
    return 0


def _yt(x, size):
    t = x.get("trailer") or {}
    return f"https://i.ytimg.com/vi/{t['id']}/{size}.jpg" if t.get("site") == "youtube" and t.get("id") else None


def save():
    req = urllib.request.Request("https://graphql.anilist.co", json.dumps({"query": QUERY}).encode(), UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        media = [m for m in json.load(r)["data"]["Page"]["media"] if m.get("bannerImage")]
    still = None
    for m in media[:10]:
        u = _yt(m, "maxresdefault")
        if u:
            try:
                b = _get(u)
            except OSError:
                continue
            if _width(b) >= 1000:
                still = (m, b)
                break
    if not still:
        still = (media[0], _get(media[0]["bannerImage"]))
    DIR.mkdir(parents=True, exist_ok=True)
    (DIR / "still.jpg").write_bytes(still[1])
    cards = []
    for i, m in enumerate([m for m in media if m is not still[0]][:3], 1):
        (DIR / f"c{i}.jpg").write_bytes(_get(_yt(m, "mqdefault") or m["bannerImage"]))
        (DIR / f"p{i}.jpg").write_bytes(_get((m.get("coverImage") or {}).get("medium") or m["bannerImage"]))
        a = m.get("nextAiringEpisode") or {}
        cards.append({"title": m["title"]["english"] or m["title"]["romaji"], "bn": f"/onair/c{i}.jpg",
                      "cv": f"/onair/p{i}.jpg", "at": a.get("airingAt"), "ep": a.get("episode")})
    t = still[0]["title"]
    data = {"still": {"u": "/onair/still.jpg", "title": t["english"] or t["romaji"]}, "cards": cards}
    (DIR / "onair.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    return data


def load():
    try:
        return json.loads((DIR / "onair.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None


FILES = {"still.jpg", "c1.jpg", "c2.jpg", "c3.jpg", "p1.jpg", "p2.jpg", "p3.jpg"}


def picture(name):
    if name not in FILES:
        return None
    try:
        return (DIR / name).read_bytes()
    except OSError:
        return None


if __name__ == "__main__":
    d = save()
    sys.stdout.reconfigure(encoding="utf-8")
    print("Saved:", d["still"]["title"], "+", ", ".join(c["title"] for c in d["cards"]))
