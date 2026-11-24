<p align="center">
  <img src="assets/anikir-mark-96.png" width="64" alt="ANIKIR">
</p>

<h1 align="center">ANIKIR server</h1>

<p align="center">
  <b>The API behind ANIKIR, and a channel that's always on air.</b><br>
  Sign-in, everyone's lists, a shared AniList cache, anime news and KIR, the built-in assistant,<br>
  in one Python server with no packages to install.
</p>

<p align="center">
  <img src="screenshots/on-air.webp" alt="The ON AIR page at the server's address">
</p>

---

## The ON AIR page

Open the server's own address and you don't get a blank "OK". ANIKIR is a TV channel, and the server is
broadcasting **Episode ∞: The Server Awakens**.

<p align="center"><img src="screenshots/on-air-phone.webp" alt="ON AIR page on a phone" width="300"></p>

| Piece | What it does |
|---|---|
| **The broadcast** | Channel logo in the corner, a live clock and a glowing red **ON AIR** lamp, scanlines and film grain over the picture. Dark TV static plays until the picture arrives. |
| **Tonight's still** | The background is a trending show's trailer still (1280×720, sharp on any screen), a different one on every visit, with a slow camera drift. |
| **Title card** | *EPISODE ∞* in a caption box and **THE SERVER AWAKENS** in huge ink-stroked type. The runtime is the server's real uptime, counting live. |
| **今夜 Tonight's lineup** | The next three trending shows as slanted manga-panel TV-guide cards: the first marked **NOW**, the others with the day and local time their next episode airs. On phones they fan out like a hand of cards. |
| **KIR** | ANIKIR's assistant steps in through a manga panel with speed lines and screentone, a ドン！ sound effect and a speech bubble: *"Server's awake! Come watch with me."* |
| **Open ANIKIR** | The way out is unmistakable: a solid orange arrow with a play button, under a small *To be continued →*. |
| **放送中 LIVE ticker** | A news crawl along the bottom: what's airing, how long it's been on air, and tonight's still. |

On load the parts cut in one after another, like an opening: the title card, then the lineup, then KIR with a
ドン！ and her line. Everything is plain HTML and CSS inside `server.py`. The pictures come straight from AniList
and YouTube in the visitor's browser, so the page costs the server nothing.

The page shows only when the server runs on its own (`ANIKIR_WEB_DIR=none`). On a PC that also serves the
website, the address opens ANIKIR itself.

---

## What the server does

- **Accounts:** sign-in with a 30-day session cookie (HttpOnly, SameSite, Secure online). Passwords are PBKDF2,
  session tokens are stored hashed, and sign-in is rate-limited. Anyone can sign up (`POST /api/register`, at most 5 new accounts per
  address per hour); passwords need at least 6 characters and 1 capital letter. The owner can also add accounts.
- **Lists:** each person's list is one document, saved with a version check, so two devices can't overwrite each
  other. Edits merge field by field.
- **AniList for everyone:** one shared cache (memory plus SQLite) with a lifetime per kind of question: 10 minutes
  for schedules, an hour for discovery lists, up to 7 days for characters. Old answers are kept for when AniList is
  down. When AniList is busy, the visitor's browser can fetch the answer itself and share it back, and the server
  checks it before keeping it.
- **News:** Anime News Network, MyAnimeList and Anime Corner feeds. Pictures are downloaded once, checked and
  served from the server, with sharper versions where the feed has them.
- **KIR:** the built-in assistant runs on [OpenCode](https://opencode.ai). It can read and update your list, look
  up shows, schedules and news, and set reminders. When one model runs out of free use, it switches to another.
- **Database:** a local SQLite file, or [Turso](https://turso.tech) so a PC and an online server share the same
  accounts and lists.
- **Fast by default:** gzip, a year-long cache for built files, and a 60-second timeout so a stalled visitor
  can't hold a thread.

## Run it

Python 3.12, standard library only.

```bash
python server.py --port 8000            # API (+ the website if ../client/dist exists)
python server.py --port 8000 --opencode # with KIR
python users.py add <username>          # add an account
```

On Windows, `gui.py` is a control window: start and stop, users, KIR's model, database choice and a live log.

| Setting | Meaning |
|---|---|
| `ANIKIR_WEB_DIR` | Folder of the built website, or `none` for API only (shows the ON AIR page) |
| `ANIKIR_SITE_URL` | Where *Open ANIKIR* leads |
| `ANIKIR_DB` | `local` or `turso` |
| `ANIKIR_TURSO_URL` / `ANIKIR_TURSO_TOKEN` | The Turso database |
| `ANIKIR_DB_SYNC` | `1` with `local`: keep the PC's file in sync with Turso both ways, every minute |
| `ANIKIR_TRUST_PROXY` | How many proxies stand in front (for the real visitor address) |
| `ANIKIR_SECURE_COOKIE` | `1` on https |
| `ANIKIR_OPENCODE` | `1` to start KIR with the server |
| `PORT` / `ANIKIR_PORT` | Port |

Settings can go in a `.env` file next to `server.py` (see `.env.example`). Real environment variables win.

## Deploy on Render

This repo carries a Blueprint (`render.yaml`): a free Python web service in Singapore, health-checked at
`/api/health`, with OpenCode installed at build time. Paste the two Turso values into Render's Environment page.
Point the website's `/api/*` at the service, and the service's own address shows the ON AIR page.

| Route | |
|---|---|
| `GET /` | The ON AIR page |
| `GET /api/health` | `{ok, app, server}` |
| `POST /api/login` · `/api/logout` · `GET /api/me` | Sessions |
| `GET/PUT /api/data` | Your list (PUT needs the version you started from) |
| `POST /api/anilist` · `/api/anilist/share` | Shared AniList cache |
| `GET /api/news` · `/api/news/img` | News and its pictures |
| `POST /api/kir` · `/api/kir/stop` · `GET /api/kir/status` · `/api/kir/progress` | KIR |
| `POST /api/profile` · `/api/password` | Your profile and password |

Every write needs the `X-ANIKIR: 1` header.

---

<p align="center">Made by <a href="https://github.com/KhyleMendoza">Khyle</a> · © 2026 ANIKIR</p>
