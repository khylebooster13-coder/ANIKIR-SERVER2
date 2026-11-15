import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anilist
import db
import news

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE / "kir_workspace"
SETTINGS = db.DATA_DIR / "kir_settings.json"
OC_LOG = db.DATA_DIR / "opencode.log"
OC_PORT = 4096
OC_URL = f"http://127.0.0.1:{OC_PORT}"
OC_PACKAGE = "opencode-ai@1.19.6"
ANILIST = "https://graphql.anilist.co"
MAX_ROUNDS = 6
TURN_TIMEOUT = 150


class KirError(Exception):
    pass


DEFAULTS = {"provider": "opencode", "model": "big-pickle", "rotation": "on_limit", "exhausted": {}}
ROTATIONS = {"on_limit": "When a model runs out", "every": "Every message (spread usage)"}
_log = print


def set_logger(fn):
    global _log
    _log = fn


def _settings():
    try:
        return {**DEFAULTS, **json.loads(SETTINGS.read_text("utf-8"))}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def _save_settings(**changes):
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    s = {**_settings(), **changes}
    s["exhausted"] = {k: v for k, v in s.get("exhausted", {}).items() if v > time.time()}
    SETTINGS.write_text(json.dumps(s), "utf-8")
    _status_cache["t"] = 0


def set_model(provider, model):
    _save_settings(provider=provider, model=model, preferred=f"{provider}/{model}")


def set_rotation(mode):
    if mode in ROTATIONS:
        _save_settings(rotation=mode)


def current_model_label():
    s = _settings()
    return f"{s['provider']} / {s['model']}"


_proc = None
_status_cache = {"t": 0, "v": None}


def _exe():
    for name in ("opencode.cmd", "opencode") if os.name == "nt" else ("opencode",):
        local = HERE / "node_modules" / ".bin" / name
        if local.exists():
            return str(local)
    found = shutil.which("opencode")
    if found:
        return found
    cand = Path(os.environ.get("APPDATA", "")) / "npm" / "opencode.cmd"
    return str(cand) if cand.exists() else None


def _oc(method, path, body=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(OC_URL + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raise KirError(f"OpenCode returned {e.code}: {e.read()[:200].decode('utf-8', 'replace')}")
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        raise KirError("KIR is offline. Ask the person running the ANIKIR server to start OpenCode.")


def _models():
    try:
        prov = _oc("GET", "/config/providers", timeout=3)
    except KirError:
        return []
    out = []
    for p in prov.get("providers", []):
        for mid, m in (p.get("models") or {}).items():
            out.append({"provider": p["id"], "model": mid, "label": f"{p['id']} / {mid}",
                        "name": (m or {}).get("name") or mid})
    return out


def status():
    now = time.time()
    if _status_cache["v"] and now - _status_cache["t"] < 4:
        return _status_cache["v"]
    installed = bool(_exe())
    models = _models() if installed else []
    running = bool(models)
    s = _settings()
    v = {"installed": installed, "running": running, "models": models, "provider": s["provider"],
         "model": s["model"], "model_label": f"{s['provider']} / {s['model']}" if running else None,
         "exhausted": sorted(exhausted_models()), "rotation": s.get("rotation", "on_limit"),
         "exhausted_until": exhausted_models()}
    _status_cache.update(t=now, v=v)
    return v


def start(log=print):
    global _proc
    if status().get("running"):
        return
    exe = _exe()
    if not exe:
        raise KirError("OpenCode isn't installed.")
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    logf = open(OC_LOG, "ab")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    _proc = subprocess.Popen([exe, "serve", "--port", str(OC_PORT), "--hostname", "127.0.0.1"], cwd=WORKSPACE,
                             stdout=logf, stderr=logf, stdin=subprocess.DEVNULL, creationflags=flags)
    for _ in range(60):
        time.sleep(0.5)
        _status_cache["t"] = 0
        if status().get("running"):
            return
        if _proc.poll() is not None:
            raise KirError(f"OpenCode stopped right away. See {OC_LOG}")
    raise KirError("OpenCode didn't start within 30 seconds.")


def stop():
    global _proc
    if _proc and _proc.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(_proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            _proc.terminate()
            try:
                _proc.wait(5)
            except subprocess.TimeoutExpired:
                _proc.kill()
    _proc = None
    _status_cache["t"] = 0


def install(log=print):
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        raise KirError("npm wasn't found. Install Node.js from nodejs.org first.")
    p = subprocess.Popen([npm, "install", "-g", OC_PACKAGE], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for line in p.stdout:
        if line.strip():
            log("npm: " + line.strip())
    if p.wait() != 0:
        raise KirError("npm install failed.")
    _status_cache["t"] = 0


MEDIA = ("id idMal title{english romaji} format episodes status season seasonYear genres averageScore popularity "
         "coverImage{extraLarge large} bannerImage nextAiringEpisode{episode airingAt}")
TYPE = {"TV": "TV", "TV_SHORT": "TV", "MOVIE": "Movie", "OVA": "OVA", "ONA": "ONA", "SPECIAL": "Special", "MUSIC": "Music"}
_items = {}


def gql(query, variables=None):
    try:
        return anilist.query(query, variables)
    except anilist.AniListError as e:
        raise KirError(str(e))


def to_item(m):
    t = m.get("title") or {}
    it = {"id": f"m{m.get('idMal')}", "mal": m.get("idMal"), "title": t.get("english") or t.get("romaji"),
          "alt": t.get("romaji") if t.get("english") and t.get("romaji") != t.get("english") else "",
          "type": TYPE.get(m.get("format"), "TV"), "year": m.get("seasonYear"), "total": m.get("episodes"),
          "genres": m.get("genres") or [], "img": (m.get("coverImage") or {}).get("extraLarge") or (m.get("coverImage") or {}).get("large"),
          "banner": m.get("bannerImage"), "score": m.get("averageScore"), "status": m.get("status"),
          "next": m.get("nextAiringEpisode"), "pop": m.get("popularity")}
    if it["mal"]:
        _items[it["mal"]] = it
    return it


class Clock:
    def __init__(self, tz_offset_min):
        try:
            off = -int(tz_offset_min)
        except (TypeError, ValueError):
            off = 0
        self.tz = timezone(timedelta(minutes=max(-840, min(840, off))))

    def when(self, ts):
        d = datetime.fromtimestamp(ts, self.tz)
        return d.strftime("%A, %b %d, ") + d.strftime("%I:%M %p").lstrip("0")

    @staticmethod
    def until(ts):
        s = ts - time.time()
        past, s = s < 0, abs(s)
        d, h, m = int(s // 86400), int(s % 86400 // 3600), int(s % 3600 // 60)
        txt = f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{max(1, m)}m"
        return f"{txt} ago" if past else f"in {txt}"

    def today(self):
        return datetime.now(self.tz).strftime("%A, %B %d, %Y")


STATUSES = ["watching", "completed", "plan", "hold", "dropped"]
_live = {}


_MISSING = object()


def merge3(b, s, l):
    if l == b:
        return s
    if s == b or s == l:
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


class Library:
    def __init__(self, user, clock):
        self.user, self.clock = user, clock
        doc, self.updated = db.get_data(user["id"])
        self.doc = doc or {"version": 1, "anime": [], "sites": [], "meta": {}}
        self.doc.setdefault("anime", [])
        self.orig = {str(x.get("id")): json.dumps(x, sort_keys=True) for x in self.doc["anime"] if isinstance(x, dict)}
        self.changed = False
        self._live = None
        self.touched = {}
        self.added = set()
        self.hist_new = []
        self.hist_trim = []

    @staticmethod
    def _hist_match(h, a, si):
        s = (a.get("seasons") or [{}])[si] if 0 <= si < len(a.get("seasons") or []) else {}
        return str(h.get("e")) == str(a.get("id")) and (h.get("mal") == s.get("mal") if s.get("mal") else h.get("si") == si)

    @staticmethod
    def _part_label(a, si):
        ss = a.get("seasons") or []
        if len(ss) < 2:
            return ""
        t = ss[si].get("type") or ("TV" if si else a.get("type"))
        if t in ("Movie", "OVA", "Special"):
            return t
        return "Season " + str(sum(1 for x in ss[:si + 1] if (x.get("type") or "TV") not in ("Movie", "OVA", "Special")))

    def log_progress(self, a, si, frm, to):
        if to == frm:
            return
        if to > frm:
            now = int(time.time() * 1000)
            s = a["seasons"][si]
            self.hist_new.append({"id": f"h{now:x}k{len(self.hist_new)}", "t": now, "e": a["id"], "mal": s.get("mal"),
                                  "si": si, "n": a.get("title"), "l": self._part_label(a, si), "from": frm, "to": to})
        else:
            self.hist_trim.append((a, si, to))
            self._trim(self.hist_new, a, si, to)

    def _trim(self, hist, a, si, to):
        for k in range(len(hist) - 1, max(-1, len(hist) - 61), -1):
            h = hist[k]
            if not self._hist_match(h, a, si):
                continue
            if h.get("from", 0) >= to:
                hist.pop(k)
            else:
                h["to"] = min(h.get("to", 0), to)
                break

    def history(self):
        return [h for h in (self.doc.get("history") or []) if isinstance(h, dict)] + self.hist_new

    def touch(self, a, added=False):
        self.touched[str(a["id"])] = a
        if added:
            self.added.add(str(a["id"]))
        self.changed = True

    def save(self):
        if not self.changed:
            return

        def merge(fresh):
            if not isinstance(fresh, dict):
                fresh = {"version": 1, "anime": [], "sites": [], "meta": {}}
            if not isinstance(fresh.get("anime"), list):
                fresh["anime"] = []
            lst = fresh["anime"]
            ids = {str(x.get("id")) for x in lst}
            for eid, ent in self.touched.items():
                i = next((k for k, x in enumerate(lst) if str(x.get("id")) == eid), None)
                if i is not None:
                    base = self.orig.get(eid)
                    if base and json.dumps(lst[i], sort_keys=True) != base:
                        lst[i] = merge3(json.loads(base), lst[i], ent)
                    else:
                        lst[i] = ent
                elif eid in self.added:
                    mal = (ent.get("seasons") or [{}])[0].get("mal")
                    if mal and any(s.get("mal") == mal for x in lst for s in x.get("seasons", [])):
                        continue
                    while str(ent["id"]) in ids:
                        ent["id"] += 1
                    ids.add(str(ent["id"]))
                    lst.insert(0, ent)
            hist = fresh.get("history") if isinstance(fresh.get("history"), list) else []
            for a, si, to in self.hist_trim:
                self._trim(hist, a, si, to)
            have = {h.get("id") for h in hist if isinstance(h, dict)}
            hist += [h for h in self.hist_new if h["id"] not in have and h["to"] > h["from"]]
            fresh["history"] = hist[-3000:]
            return fresh

        self.doc, self.updated = db.modify_data(self.user["id"], merge)

    def by_ref(self, ref):
        m = re.match(r"^lib:(\d+)$", str(ref or "").strip())
        if not m:
            return None
        return next((a for a in self.doc["anime"] if str(a.get("id")) == m.group(1)), None)

    def on_list(self, mal):
        return next((a for a in self.doc["anime"] if any(s.get("mal") == mal for s in a.get("seasons", []))), None)

    @staticmethod
    def cur(a):
        ss = a.get("seasons") or [{"watched": 0, "total": 0}]
        i = a.get("cur", 0)
        return ss[i] if 0 <= i < len(ss) else ss[0]

    def live(self):
        if self._live is not None:
            return self._live
        cached = _live.get(self.user["id"])
        ids = sorted({s.get("mal") for a in self.doc["anime"] for s in a.get("seasons", []) if s.get("mal")})
        if cached and time.time() - cached[0] < 600 and set(ids) <= set(cached[1]):
            self._live = cached[1]
            return self._live
        out = {}
        try:
            for i in range(0, len(ids), 50):
                d = gql(f"query($ids:[Int]){{Page(perPage:50){{media(idMal_in:$ids,type:ANIME){{{MEDIA}}}}}}}", {"ids": ids[i:i + 50]})
                for m in d["Page"]["media"]:
                    it = to_item(m)
                    if it["mal"] not in out or it["status"] == "RELEASING":
                        out[it["mal"]] = it
        except KirError:
            self._live = cached[1] if cached else {}
            return self._live
        _live[self.user["id"]] = (time.time(), out)
        self._live = out
        return out

    def _lv(self, s):
        return self.live().get(s.get("mal")) or {} if s.get("mal") else {}

    @staticmethod
    def _done(s):
        return bool(s.get("total")) and (s.get("watched") or 0) >= s["total"]

    def part_status(self, a, i):
        x = a["seasons"][i]
        if x.get("status"):
            return x["status"]
        if self._done(x) and self._lv(x).get("status") != "RELEASING":
            return "completed"
        if i == (a.get("cur") or 0) and a.get("status") and a["status"] != "completed":
            return a["status"]
        if (x.get("watched") or 0) > 0:
            return "watching"
        return "plan"

    def _counts(self, x):
        return x.get("status") != "new" and not (self._lv(x).get("status") == "NOT_YET_RELEASED" and not x.get("watched"))

    def auto_part(self, x):
        w = x.get("watched") or 0
        if self._done(x) and self._lv(x).get("status") != "RELEASING":
            x["status"] = "completed"
        elif w > 0 and x.get("status") in (None, "plan", "new", "completed"):
            x["status"] = "watching"
        elif w == 0 and x.get("status") == "completed":
            x["status"] = "plan"

    def fix_status(self, a):
        ss = a.get("seasons") or []
        if not ss:
            return
        st = lambda i: self.part_status(a, i)
        c = a.get("cur") or 0
        if not (0 <= c < len(ss) and self._counts(ss[c]) and st(c) not in ("completed", "dropped")):
            k = next((i for i, x in enumerate(ss) if self._counts(x) and st(i) in ("watching", "hold")), None)
            if k is None:
                k = next((i for i, x in enumerate(ss) if self._counts(x) and st(i) == "plan"), None)
            if k is not None:
                a["cur"] = k
        idx = [i for i, x in enumerate(ss) if self._counts(x)]
        if not idx:
            return
        al = [st(i) for i in idx]
        if all(v == "completed" for v in al) or (all(v in ("completed", "dropped") for v in al) and "completed" in al):
            a["status"] = "completed"
        elif all(v == "dropped" for v in al):
            a["status"] = "dropped"
        elif "watching" in al:
            a["status"] = "watching"
        elif "hold" in al:
            a["status"] = "hold"
        else:
            a["status"] = "watching" if "completed" in al else "plan"

    def next_ep(self, a):
        L = self.live().get(self.cur(a).get("mal"))
        n = L and L.get("status") == "RELEASING" and L.get("next")
        return n if n and n["airingAt"] > time.time() else None

    @staticmethod
    def remind_only(a):
        return bool(a.get("remind")) and a.get("status") not in ("watching", "hold", "dropped")

    def new_eps(self, a):
        rem = self.remind_only(a)
        if not rem and a.get("status") not in ("watching", "hold"):
            return 0
        L = self.live().get(self.cur(a).get("mal"))
        if not L or L.get("status") != "RELEASING" or not L.get("next"):
            return 0
        nx, now = L["next"], time.time()
        aired = nx["episode"] if nx["airingAt"] <= now else nx["episode"] - 1
        behind = aired - (self.cur(a).get("watched") or 0)
        if behind <= 0:
            return 0
        last_at = nx["airingAt"] if nx["airingAt"] <= now else nx["airingAt"] - 7 * 86400
        since = ((a.get("remindAt") if rem else a.get("progressAt")) or a.get("updated") or 0) / 1000
        if last_at > now or last_at <= since:
            return 0
        return min(behind, int((last_at - since) // (7 * 86400)) + 1)

    def behind(self, a):
        L = self.live().get(self.cur(a).get("mal"))
        if not L or L.get("status") != "RELEASING" or not L.get("next"):
            return 0
        nx = L["next"]
        aired = nx["episode"] if nx["airingAt"] <= time.time() else nx["episode"] - 1
        return max(0, aired - (self.cur(a).get("watched") or 0))

    def next_info(self, nx):
        return {"episode": nx["episode"], "airs": self.clock.when(nx["airingAt"]), "in": self.clock.until(nx["airingAt"])} if nx else None

    def site_ids(self, a):
        ids = a.get("sites") if isinstance(a.get("sites"), list) else ([a["site"]] if a.get("site") else [])
        known = {x.get("id") for x in self.doc.get("sites", [])}
        return [i for i in ids if i in known]

    def site(self, a):
        names = {x.get("id"): x.get("name") for x in self.doc.get("sites", [])}
        out = [names[i] for i in self.site_ids(a)]
        return ", ".join(out) if out else None

    def entry(self, a):
        return {"ref": f"lib:{a['id']}", "title": a.get("title"), "alt_title": a.get("alt") or None, "type": a.get("type"),
                "status": a.get("status"), "current_season": (a.get("cur") or 0) + 1,
                "seasons": [{"season": i + 1, "watched": s.get("watched", 0), "total": s.get("total"), "score": s.get("rating")}
                            for i, s in enumerate(a.get("seasons", []))],
                "score": a.get("rating"),
                "site": self.site(a), "genres": a.get("genres", []),
                "new_episodes_available": self.new_eps(a), "episodes_behind": self.behind(a),
                "next_episode": self.next_info(self.next_ep(a)),
                "reminder": bool(a.get("remind")), "notes": a.get("notes") or None}

    def add_item(self, it, status="plan", watched=0):
        total = it.get("total") or ((it.get("next") or {}).get("episode", 1) - 1) or 12
        new_id = int(time.time() * 1000)
        used = {str(x.get("id")) for x in self.doc["anime"]}
        while str(new_id) in used:
            new_id += 1
        a = {"id": new_id, "img": it.get("img"), "banner": it.get("banner"),
             "title": it.get("title"), "alt": it.get("alt"), "type": it.get("type"), "year": it.get("year"),
             "status": status, "genres": it.get("genres", []),
             "site": next((s.get("id") for s in self.doc.get("sites", [])), None),
             "sites": [s.get("id") for s in self.doc.get("sites", []) if s.get("id")], "urls": {},
             "url": "", "rating": None, "cur": 0, "seasons": [{"mal": it.get("mal"), "watched": 0, "total": total}],
             "updated": int(time.time() * 1000), "progressAt": int(time.time() * 1000), "notes": "",
             "grouped": False}
        a["seasons"][0]["watched"] = total if status == "completed" else max(0, min(total, int(watched or 0)))
        self.doc["anime"].insert(0, a)
        self.touch(a, added=True)
        if self._live is not None and it.get("mal"):
            self._live[it["mal"]] = it
        return a


def _item_out(it, lib):
    nx = it.get("next")
    nx = nx if nx and nx["airingAt"] > time.time() else None
    on = lib.on_list(it["mal"])
    return {"ref": f"mal:{it['mal']}", "title": it["title"], "alt_title": it.get("alt") or None, "type": it["type"],
            "year": it.get("year"), "episodes": it.get("total"), "airing_status": (it.get("status") or "").lower().replace("_", " "),
            "anilist_score": round(it["score"] / 10, 1) if it.get("score") else None, "genres": it.get("genres", [])[:4],
            "next_episode": lib.next_info(nx), "in_library": f"lib:{on['id']}" if on else False}


def _search(q, n=6):
    d = gql(f"query($q:String,$n:Int){{Page(perPage:$n){{media(search:$q,type:ANIME,isAdult:false){{{MEDIA}}}}}}}", {"q": q, "n": n})
    return [to_item(m) for m in d["Page"]["media"] if m.get("idMal")]


def _resolve_item(args):
    m = re.match(r"^mal:(\d+)$", str(args.get("ref") or "").strip())
    if m:
        mal = int(m.group(1))
        if mal in _items:
            return _items[mal]
        d = gql(f"query($id:Int){{Media(idMal:$id,type:ANIME){{{MEDIA}}}}}", {"id": mal})
        return to_item(d["Media"]) if d.get("Media") else None
    if args.get("query"):
        r = _search(str(args["query"]), 3)
        return r[0] if r else None
    return None


def _season_now(offset=0):
    d = datetime.now(timezone.utc)
    idx = (d.month - 1) // 3 + offset
    year = d.year + idx // 4
    return ["WINTER", "SPRING", "SUMMER", "FALL"][idx % 4], year


def run_tool(name, args, lib):
    a = args if isinstance(args, dict) else {}
    if name == "get_library":
        st = a.get("status") or "all"
        items = [x for x in lib.doc["anime"] if st == "all" or x.get("status") == st]
        return {"count": len(items), "titles": [lib.entry(x) for x in items]}
    if name == "new_episodes":
        out, soon = [], []
        for x in lib.doc["anime"]:
            n = lib.new_eps(x)
            if n:
                out.append({"ref": f"lib:{x['id']}", "title": x["title"], "new_episodes": n,
                            "next_to_watch": f"season {(x.get('cur') or 0) + 1} episode {lib.cur(x).get('watched', 0) + 1}", "site": lib.site(x),
                            **({"reminder": True, "latest_episode_out": lib.behind(x) + (lib.cur(x).get("watched") or 0)}
                               if lib.remind_only(x) else {})})
            nx = lib.next_ep(x)
            if nx and nx["airingAt"] - time.time() < 7 * 86400 and x.get("status") in ("watching", "plan", "hold"):
                soon.append((nx["airingAt"], {"ref": f"lib:{x['id']}", "title": x["title"], **lib.next_info(nx)}))
        return {"out_now": out, "upcoming_7_days": [s for _, s in sorted(soon, key=lambda s: s[0])]}
    if name == "search_anime":
        if not a.get("query"):
            return {"error": "query is required"}
        return {"results": [_item_out(it, lib) for it in _search(str(a["query"]))]}
    if name == "anime_details":
        it = _resolve_item(a)
        if not it:
            return {"error": "Not found on AniList."}
        d = gql("query($id:Int){Media(idMal:$id,type:ANIME){description(asHtml:false) studios(isMain:true){nodes{name}} season seasonYear duration source}}", {"id": it["mal"]})["Media"] or {}
        desc = re.sub(r"<[^>]+>", "", d.get("description") or "").strip()
        return {**_item_out(it, lib), "synopsis": desc[:900], "studio": ", ".join(n["name"] for n in (d.get("studios") or {}).get("nodes", [])) or None,
                "season": f"{(d.get('season') or '').title()} {d.get('seasonYear') or ''}".strip() or None,
                "episode_minutes": d.get("duration"), "source": (d.get("source") or "").replace("_", " ").lower() or None}
    if name == "airing_schedule":
        days = max(1, min(7, int(a.get("days") or 7)))
        end = time.time() + days * 86400
        if (a.get("scope") or "library") == "library":
            eps = []
            for x in lib.doc["anime"]:
                nx = lib.next_ep(x)
                if nx and nx["airingAt"] < end and x.get("status") in ("watching", "plan", "hold"):
                    eps.append((nx["airingAt"], {"ref": f"lib:{x['id']}", "title": x["title"], **lib.next_info(nx)}))
            return {"window_days": days, "episodes": [e for _, e in sorted(eps, key=lambda e: e[0])]}
        d = gql(f"query($a:Int,$b:Int){{Page(perPage:50){{airingSchedules(airingAt_greater:$a,airingAt_lesser:$b,sort:TIME){{episode airingAt media{{{MEDIA} isAdult}}}}}}}}",
                {"a": int(time.time()), "b": int(end)})
        rows = [s for s in d["Page"]["airingSchedules"] if not s["media"].get("isAdult") and s["media"].get("idMal")]
        rows = sorted(rows, key=lambda s: -(s["media"].get("popularity") or 0))[:25]
        return {"window_days": days, "episodes": [{**_item_out(to_item(s["media"]), lib), "episode": s["episode"],
                "airs": lib.clock.when(s["airingAt"]), "in": lib.clock.until(s["airingAt"])} for s in sorted(rows, key=lambda s: s["airingAt"])]}
    if name == "find_anime":
        kind = a.get("kind") or "this_season"
        var = {"g": a.get("genre") or None}
        if kind in ("this_season", "next_season"):
            season, year = _season_now(1 if kind == "next_season" else 0)
            q = f"query($s:MediaSeason,$y:Int,$g:String){{Page(perPage:15){{media(season:$s,seasonYear:$y,genre:$g,type:ANIME,isAdult:false,sort:POPULARITY_DESC){{{MEDIA}}}}}}}"
            var.update(s=season, y=year)
            label = f"{season.title()} {year}"
        else:
            sort = {"trending": "TRENDING_DESC", "top": "SCORE_DESC"}.get(kind, "TRENDING_DESC")
            q = f"query($g:String){{Page(perPage:15){{media(genre:$g,type:ANIME,isAdult:false,sort:{sort},popularity_greater:20000){{{MEDIA}}}}}}}"
            label = kind
        d = gql(q, var)
        return {"list": label, "genre": a.get("genre"), "anime": [_item_out(to_item(m), lib) for m in d["Page"]["media"] if m.get("idMal")]}
    if name == "recommendations":
        mine = {s.get("mal") for x in lib.doc["anime"] for s in x.get("seasons", []) if s.get("mal")}
        if a.get("genre"):
            d = gql(f"query($g:String){{Page(perPage:25){{media(type:ANIME,genre:$g,sort:SCORE_DESC,popularity_greater:30000,isAdult:false){{{MEDIA}}}}}}}", {"g": a["genre"]})
            its = [to_item(m) for m in d["Page"]["media"] if m.get("idMal") and m["idMal"] not in mine]
            return {"genre": a["genre"], "recommendations": [_item_out(it, lib) for it in its[:10]]}
        seeds = []
        if a.get("based_on"):
            q = str(a["based_on"]).lower()
            seeds = [x for x in lib.doc["anime"] if q in (x.get("title") or "").lower() or q in (x.get("alt") or "").lower()][:1]
            if not seeds:
                found = _search(str(a["based_on"]), 1)
                ids = [found[0]["mal"]] if found else []
            else:
                ids = [next((s["mal"] for s in seeds[0]["seasons"] if s.get("mal")), None)]
        else:
            seeds = sorted([x for x in lib.doc["anime"] if x.get("rating") and any(s.get("mal") for s in x.get("seasons", []))],
                           key=lambda x: -(x.get("rating") or 0))[:5]
            if not seeds:
                seeds = [x for x in lib.doc["anime"] if x.get("status") in ("completed", "watching")
                         and any(s.get("mal") for s in x.get("seasons", []))][:5]
            ids = [next(s["mal"] for s in x["seasons"] if s.get("mal")) for x in seeds]
        ids = [i for i in ids if i]
        if not ids:
            return {"error": "Nothing rated yet to base recommendations on. Try a genre."}
        d = gql(f"query($ids:[Int]){{Page(perPage:10){{media(idMal_in:$ids,type:ANIME){{recommendations(sort:RATING_DESC,perPage:12){{nodes{{rating mediaRecommendation{{{MEDIA} isAdult}}}}}}}}}}}}", {"ids": ids})
        score = {}
        for m in d["Page"]["media"]:
            for i, n in enumerate(m["recommendations"]["nodes"]):
                r = n.get("mediaRecommendation")
                if not r or r.get("isAdult") or not r.get("idMal") or r["idMal"] in mine:
                    continue
                e = score.setdefault(r["idMal"], [to_item(r), 0.0])
                e[1] += (n.get("rating") or 0) ** 0.5 + (12 - i) / 12
        best = [e[0] for e in sorted(score.values(), key=lambda e: -e[1])][:10]
        return {"based_on": [x["title"] for x in seeds] or a.get("based_on"), "recommendations": [_item_out(it, lib) for it in best]}
    if name == "watch_history":
        days = max(1, min(365, int(a.get("days") or 7)))
        since = (time.time() - days * 86400) * 1000
        ev = sorted((h for h in lib.history() if h.get("t", 0) >= since and h.get("to", 0) > h.get("from", 0)),
                    key=lambda h: -h["t"])
        shows = {}
        for h in ev:
            k = (str(h.get("e")), h.get("l") or "")
            s = shows.setdefault(k, {"title": h.get("n"), "part": h.get("l") or None, "episodes": 0, "eps": [],
                                     "last_watched": lib.clock.when(h["t"] / 1000), "ref": f"lib:{h['e']}" if lib.by_ref(f"lib:{h['e']}") else None})
            s["episodes"] += h["to"] - h["from"]
            s["eps"] += list(range(h["from"] + 1, h["to"] + 1))
        out = []
        for s in shows.values():
            e = sorted(set(s.pop("eps")))
            s["episode_numbers"] = f"{e[0]}–{e[-1]}" if len(e) > 1 else str(e[0])
            out.append(s)
        total = sum(h["to"] - h["from"] for h in ev)
        if not ev:
            return {"days": days, "episodes": 0, "note": "Nothing logged in this period. History only counts episodes marked watched since the history feature was added."}
        return {"days": days, "episodes": total, "shows_count": len(out), "approx_hours": round(total * 24 / 60, 1), "shows": out[:40]}
    if name == "anime_news":
        items = news.search(a.get("query") or "", 8)
        return {"query": a.get("query") or "latest", "articles": [{"title": i["title"], "source": i["source"], "when": Clock.until(i["date"]),
                "summary": i["summary"], "link": i["link"]} for i in items] or "No matching news right now."}
    if name == "update_library_entry":
        x = lib.by_ref(a.get("ref"))
        if not x:
            return {"error": "No library entry with that ref. Call get_library first."}
        si = int(a["season"]) - 1 if a.get("season") else (x.get("cur") or 0)
        ss = x.get("seasons", [])
        if not 0 <= si < len(ss):
            return {"error": f"{x['title']} has {len(ss)} season(s)."}
        s = ss[si]
        was = s.get("watched") or 0
        cap = s.get("total") or 9999
        if a.get("episodes_watched") is not None:
            s["watched"] = max(0, min(cap, int(a["episodes_watched"])))
            x["cur"] = si
        if a.get("add_episodes") is not None:
            s["watched"] = max(0, min(cap, (s.get("watched") or 0) + int(a["add_episodes"])))
            x["cur"] = si
        if a.get("status") in STATUSES:
            s["status"] = a["status"]
            L = lib._lv(s)
            if a["status"] == "completed" and L.get("status") == "RELEASING":
                nx = L.get("next") or {}
                aired = (nx["episode"] if nx.get("airingAt", 0) <= time.time() else nx["episode"] - 1) if nx.get("episode") else None
                if aired and aired > (s.get("watched") or 0):
                    s["watched"] = aired
                    a = {**a, "add_episodes": 0}
                s["status"] = "watching"
                x["cur"] = si
            elif a["status"] == "completed" and s.get("total"):
                s["watched"] = s["total"]
            if a["status"] in ("watching", "hold"):
                x["cur"] = si
        elif a.get("episodes_watched") is not None or a.get("add_episodes") is not None:
            lib.auto_part(s)
        if s.get("total") and s.get("watched") == s["total"] and not a.get("status"):
            if si < len(ss) - 1:
                x["cur"] = si + 1
        lib.fix_status(x)
        if a.get("score") is not None:
            n = max(0, min(10, int(a["score"])))
            s["rating"] = n or None
            x["rateMigrated"] = True
            rated = [p.get("rating") for p in ss if (p.get("rating") or 0) > 0]
            x["rating"] = round(sum(rated) / len(rated), 1) if rated else None
        if a.get("notes") is not None:
            x["notes"] = str(a["notes"])[:1000]
        x["updated"] = int(time.time() * 1000)
        if a.get("episodes_watched") is not None or a.get("add_episodes") is not None:
            x["progressAt"] = x["updated"]
            lib.log_progress(x, si, was, s.get("watched") or 0)
        lib.touch(x)
        return {"updated": lib.entry(x)}
    if name == "add_to_library":
        it = _resolve_item(a)
        if not it:
            return {"error": "Unknown anime. Use a mal ref from search_anime, find_anime or recommendations."}
        ex = lib.on_list(it["mal"])
        if ex:
            return {"already_in_library": lib.entry(ex)}
        st = a.get("status") if a.get("status") in STATUSES else "plan"
        return {"added": lib.entry(lib.add_item(it, st, a.get("episodes_watched") or 0))}
    if name == "set_reminder":
        x = lib.by_ref(a.get("ref"))
        if not x:
            it = None
            if a.get("query") and not a.get("ref"):
                found = _search(str(a["query"]), 6)
                it = next((f for f in found if f.get("status") in ("RELEASING", "NOT_YET_RELEASED")), found[0] if found else None)
            it = it or _resolve_item(a)
            if not it:
                return {"error": "Unknown anime."}
            x = lib.on_list(it["mal"]) or lib.add_item(it, "plan")
        x["remind"] = a.get("on", True) not in (False, "false", "off", 0)
        x["updated"] = int(time.time() * 1000)
        if x["remind"]:
            x["remindAt"] = x["updated"]
        else:
            x.pop("remindAt", None)
        lib.touch(x)
        nx = lib.next_ep(x)
        return {"reminder": x["remind"], "title": x["title"], "ref": f"lib:{x['id']}", "next_episode": lib.next_info(nx)}
    return {"error": f"Unknown tool {name}"}


TOOL_LABELS = {
    "get_library": "Read your watch list", "new_episodes": "Checked new episodes", "search_anime": "Searched AniList",
    "anime_details": "Looked up details", "airing_schedule": "Checked the schedule", "find_anime": "Browsed anime",
    "recommendations": "Found recommendations", "update_library_entry": "Updated your list", "add_to_library": "Added to your list",
    "set_reminder": "Set a reminder", "anime_news": "Read the latest news", "watch_history": "Checked your watch history", "webfetch": "Read a web page", "websearch": "Searched the web"}


def _label(name, args):
    a = args or {}
    if name == "search_anime" and a.get("query"):
        return f"Searched AniList for “{str(a['query'])[:40]}”"
    if name == "find_anime":
        return {"this_season": "Browsed this season", "next_season": "Browsed next season", "trending": "Browsed trending",
                "top": "Browsed top rated"}.get(a.get("kind"), "Browsed anime") + (f" · {a['genre']}" if a.get("genre") else "")
    return TOOL_LABELS.get(name, name)


SESSIONS_FILE = db.DATA_DIR / "kir_sessions.json"
SESSIONS_KEEP = 500
_lock = threading.Lock()


def _load_sessions():
    try:
        raw = json.loads(SESSIONS_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for k, v in (raw.items() if isinstance(raw, dict) else []):
        uid, _, chat = str(k).partition("|")
        if uid.isdigit() and chat and isinstance(v, str):
            out[(int(uid), chat)] = v
    return out


def _save_sessions():
    keep = list(_sessions.items())[-SESSIONS_KEEP:]
    try:
        SESSIONS_FILE.write_text(json.dumps({f"{u}|{c}": s for (u, c), s in keep}), "utf-8")
    except OSError:
        pass


_sessions = _load_sessions()
_checked = set()


def _session_alive(ses):
    if ses in _checked:
        return True
    try:
        _oc("GET", f"/session/{ses}", timeout=5)
    except KirError:
        return False
    _checked.add(ses)
    return True
TOOL_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)
SHOW_RE = re.compile(r"<show>\s*(\[.*?\])\s*</show>", re.S)


def _assistant_msgs(ses):
    msgs = _oc("GET", f"/session/{ses}/message", timeout=20) or []
    return [m for m in msgs if (m.get("info") or {}).get("role") == "assistant"]


class ModelLimit(KirError):
    def __init__(self, msg, until):
        super().__init__(msg)
        self.until = until


class Stopped(KirError):
    pass


_active = {}
_progress = {}
_HIDE_RE = re.compile(r"<(tool_call|tool_result|show)\b", re.I)


def _visible(text):
    t = text or ""
    m = _HIDE_RE.search(t)
    if m:
        t = t[:m.start()]
    lt = t.rfind("<")
    if lt >= 0 and ">" not in t[lt:] and len(t) - lt < 16:
        t = t[:lt]
    return t.strip()


def progress(user, chat_id):
    p = _progress.get(_chat_key(user, chat_id))
    if not p:
        return {"active": False, "text": "", "tools": []}
    return {"active": True, "text": p["text"], "tools": list(p["tools"])}


def _chat_key(user, chat_id):
    return user["id"], str(chat_id or "default")[:40]


def stop_turn(user, chat_id):
    ev = _active.get(_chat_key(user, chat_id))
    if ev:
        ev.set()
    return {"ok": True, "stopping": bool(ev)}


def _is_free(key):
    return key[0] == "opencode" and ("free" in key[1] or key[1] == "big-pickle")


_rr = {"i": 0}


def _exhausted():
    now = time.time()
    return {k: v for k, v in _settings().get("exhausted", {}).items() if v > now}


def _mark_exhausted(key, until):
    ex = _exhausted()
    ex[key] = until
    _save_settings(exhausted=ex)


def _candidates():
    st = _settings()
    ex = _exhausted()
    models = _models()
    pref = st.get("preferred") or f"{st['provider']}/{st['model']}"
    keys = [tuple(pref.split("/", 1)), (st["provider"], st["model"])]
    keys += [(m["provider"], m["model"]) for m in models if m["provider"] == "opencode" and "free" in m["model"]]
    keys += [(m["provider"], m["model"]) for m in models if m["provider"] == "opencode"]
    keys += [(m["provider"], m["model"]) for m in models]
    seen, out = set(), []
    for k in keys:
        if k in seen or f"{k[0]}/{k[1]}" in ex:
            continue
        seen.add(k)
        out.append(k)
    return out


def exhausted_models():
    return _exhausted()


def _rotate_active(failed_key, out_of):
    st = _settings()
    if f"{st['provider']}/{st['model']}" != failed_key:
        return
    nxt = next(((p, m) for p, m in _candidates() if f"{p}/{m}" != failed_key), None)
    if nxt:
        _save_settings(provider=nxt[0], model=nxt[1])
        _log(f"KIR: {out_of} hit its limit, switched to {nxt[1]}.")
    else:
        _log(f"KIR: {out_of} hit its limit and no other model is available right now.")


PROBE_EVERY = 10 * 60
_probe = {"t": 0.0}


def _prompt_any(ses, text, deadline, log, stop, on_text=None):
    tried = []
    order = _candidates()
    if not order and time.time() - _probe["t"] > PROBE_EVERY:
        _probe["t"] = time.time()
        st = _settings()
        order = [tuple((st.get("preferred") or f"{st['provider']}/{st['model']}").split("/", 1))]
    if _settings().get("rotation") == "every" and len(order) > 1:
        free = [k for k in order if _is_free(k)] or order
        k = _rr["i"] % len(free)
        _rr["i"] += 1
        first = free[k]
        order = [first] + [x for x in order if x != first]
    free_resets = []
    skip = set()
    for provider, model in order:
        if time.time() > deadline - 10:
            break
        if (provider, model) in skip:
            continue
        try:
            msg = _prompt(ses, text, deadline, provider, model, stop, on_text)
            ex = _exhausted()
            if f"{provider}/{model}" in ex:
                _save_settings(exhausted={k: v for k, v in ex.items() if k != f"{provider}/{model}"})
                _log(f"KIR: {model} answers again.")
            st = _settings()
            if (provider, model) != (st["provider"], st["model"]) and st.get("rotation") != "every":
                back = f"{provider}/{model}" == st.get("preferred")
                _save_settings(provider=provider, model=model)
                _log(f"KIR: {'back on' if back else 'now using'} {model}.")
            return msg, f"{provider}/{model}"
        except ModelLimit as e:
            _mark_exhausted(f"{provider}/{model}", e.until)
            tried.append(model)
            if _is_free((provider, model)):
                free_resets.append(e.until)
                if len(free_resets) >= 2 and abs(free_resets[-1] - free_resets[-2]) < 300:
                    for k in order:
                        if _is_free(k) and k != (provider, model):
                            _mark_exhausted(f"{k[0]}/{k[1]}", e.until)
                            skip.add(k)
                    log.append({"name": "switch", "label": "OpenCode's free models share one daily limit and it's used up", "error": True})
            _rotate_active(f"{provider}/{model}", model)
            if not skip:
                log.append({"name": "switch", "label": f"{model} is out of free usage, switching model", "error": True})
            _wait_idle(ses, 8)
    raise KirError("Every available AI model is out of free usage right now"
                   + (f" (tried {', '.join(tried)})" if tried else "")
                   + ". The server owner can connect a provider in OpenCode, or try again later.")


def _wait_idle(ses, secs):
    end = time.time() + secs
    while time.time() < end:
        s = (_oc("GET", "/session/status", timeout=5) or {}).get(ses)
        if not s or s.get("type") == "idle":
            return
        time.sleep(0.5)


def _prompt(ses, text, deadline, provider, model, stop, on_text=None):
    before = len(_assistant_msgs(ses))
    _oc("POST", f"/session/{ses}/prompt_async", {"agent": "kir", "model": {"providerID": provider, "modelID": model},
                                                  "parts": [{"type": "text", "text": text}]})
    saw_busy = False
    while True:
        if stop.is_set():
            _abort(ses)
            raise Stopped("Stopped.")
        if time.time() > deadline:
            _abort(ses)
            raise KirError("KIR took too long to answer. Try again.")
        s = (_oc("GET", "/session/status", timeout=10) or {}).get(ses)
        if s and s.get("type") == "retry":
            act = s.get("action") or {}
            msg = (s.get("message") or "").lower()
            used_up = act.get("reason") == "free_tier_limit" or "usage exceeded" in msg or "quota" in msg
            if used_up or "limit" in msg:
                _abort(ses)
                nxt = s.get("next")
                fallback = time.time() + (3 * 3600 if used_up else 600)
                until = nxt / 1000 if isinstance(nxt, (int, float)) and nxt > time.time() * 1000 else fallback
                raise ModelLimit("model limit reached", until)
            if (s.get("attempt") or 0) >= 3:
                _abort(ses)
                raise KirError(f"The AI model isn't responding: {s.get('message') or 'unknown error'}")
        if s and s.get("type") not in (None, "idle"):
            saw_busy = True
            if on_text:
                try:
                    msgs = _assistant_msgs(ses)
                except KirError:
                    msgs = []
                if len(msgs) > before:
                    on_text("\n".join(p.get("text", "") for p in (msgs[-1].get("parts") or []) if p.get("type") == "text"))
        elif saw_busy or time.time() > deadline - TURN_TIMEOUT + 4:
            msgs = _assistant_msgs(ses)
            if len(msgs) > before:
                last = msgs[-1]
                err = (last.get("info") or {}).get("error")
                if err:
                    raise KirError("The AI model returned an error: " + str((err.get("data") or {}).get("message") or err.get("name") or err)[:200])
                return {**last, "_steps": msgs[before:]}
        time.sleep(0.8)


def _abort(ses):
    try:
        _oc("POST", f"/session/{ses}/abort", timeout=5)
    except KirError:
        pass


def chat(user, payload):
    if not status().get("running"):
        raise KirError("KIR is offline. Ask the person running the ANIKIR server to start OpenCode.")
    message = str(payload.get("message") or "").strip()[:4000]
    if not message:
        raise KirError("Type a message first.")
    key = _chat_key(user, payload.get("chat_id"))
    for _ in range(40):
        with _lock:
            ev = _active.get(key)
            if not ev:
                stop = _active[key] = threading.Event()
                break
        if not ev.is_set():
            raise KirError("KIR is still answering in this chat. Wait for it, or press Stop.")
        time.sleep(0.25)
    else:
        raise KirError("KIR is still stopping. Try again in a moment.")
    try:
        return _chat_turn(user, payload, message, key, stop)
    except Stopped:
        return {"reply": "", "stopped": True, "cards": [], "tools": [], "changed": False, "data_updated": None, "model": None}
    finally:
        with _lock:
            _active.pop(key, None)
            _progress.pop(key, None)


def _chat_turn(user, payload, message, key, stop):
    clock = Clock(payload.get("tz_offset"))
    lib = Library(user, clock)
    with _lock:
        ses = _sessions.get(key)
    if ses and not _session_alive(ses):
        ses = None
    first = ses is None
    if first:
        s = _oc("POST", "/session", {"title": f"ANIKIR · {user['username']}"})
        ses = s["id"]
        _checked.add(ses)
        with _lock:
            _sessions.pop(key, None)
            _sessions[key] = ses
            _save_sessions()
    header = ""
    if first:
        hist = payload.get("history") or []
        past = "\n".join(f"{'User' if h.get('role') == 'me' else 'KIR'}: {str(h.get('text') or '')[:600]}" for h in hist[-8:])
        header = (f"ANIKIR CONTEXT\nUser: {user['display_name']}\nToday: {clock.today()} (user's local time)\n"
                  f"Library: {len(lib.doc['anime'])} titles\n" + (f"Earlier in this chat:\n{past}\n" if past else "") + "\n")
    text = f"{header}USER: {message}"
    deadline = time.time() + TURN_TIMEOUT
    tools_log = []
    reply = ""
    used_model = None
    prog = _progress[key] = {"text": "", "tools": tools_log}

    def on_text(t):
        v = _visible(t)
        if v:
            prog["text"] = v

    for _round in range(MAX_ROUNDS):
        msg, used_model = _prompt_any(ses, text, deadline, tools_log, stop, on_text)
        parts = msg.get("parts") or []
        for step in msg.get("_steps") or [msg]:
            for p in step.get("parts") or []:
                if p.get("type") == "tool" and p.get("tool") in ("webfetch", "websearch"):
                    tools_log.append({"name": p["tool"], "label": TOOL_LABELS[p["tool"]], "error": (p.get("state") or {}).get("status") == "error"})
        reply = "\n".join(p.get("text", "") for p in parts if p.get("type") == "text").strip()
        calls = TOOL_RE.findall(reply)
        if not calls:
            break
        results = []
        for raw in calls[:6]:
            try:
                c = json.loads(raw)
                name, args = c.get("name"), c.get("args") or {}
                res = run_tool(name, args, lib)
                err = isinstance(res, dict) and "error" in res
            except KirError as e:
                name, args, res, err = locals().get("name") or "tool", {}, {"error": str(e)}, True
            except Exception as e:
                name, args, res, err = "tool", {}, {"error": f"Invalid tool call: {e}"}, True
            tools_log.append({"name": name, "label": _label(name, args), "error": err})
            results.append(f'<tool_result name="{name}">{json.dumps(res, ensure_ascii=False)[:12000]}</tool_result>')
        text = "TOOL RESULTS\n" + "\n".join(results)
    else:
        reply = reply or "I got stuck looking that up. Try asking a different way."
    if stop.is_set():
        raise Stopped("Stopped.")
    lib.save()

    cards = []
    m = SHOW_RE.search(reply)
    if m:
        try:
            refs = json.loads(m.group(1))
        except ValueError:
            refs = []
        for r in refs[:8]:
            r = str(r).strip()
            if r.startswith("lib:") and lib.by_ref(r):
                cards.append({"lib": int(r[4:])})
            elif r.startswith("mal:") and r[4:].isdigit():
                mal = int(r[4:])
                on = lib.on_list(mal)
                if on:
                    cards.append({"lib": on["id"]})
                elif mal in _items:
                    cards.append({"it": _items[mal]})
    clean = SHOW_RE.sub("", TOOL_RE.sub("", reply)).strip()
    clean = re.sub(r"</?(tool_call|tool_result|show)[^>]*>", "", clean).strip()
    return {"reply": clean or "Done.", "cards": cards, "tools": tools_log, "changed": lib.changed,
            "data_updated": lib.updated, "model": used_model}
