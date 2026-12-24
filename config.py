import os
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load_env_file(path):
    try:
        text = path.read_text("utf-8")
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        os.environ.setdefault(key, val)


_load_env_file(HERE / ".env")


def _dir(name, default):
    p = Path(os.environ.get(name, "").strip() or default)
    return (p if p.is_absolute() else HERE / p).resolve()


def _flag(name, default=False):
    v = os.environ.get(name, "").strip().lower()
    return default if not v else v in ("1", "true", "yes", "on")


def _int(name, default):
    try:
        return int(os.environ.get(name, "").strip())
    except ValueError:
        return default


_web = os.environ.get("ANIKIR_WEB_DIR", "").strip()
WEB_DIR = None if _web.lower() == "none" else _dir("ANIKIR_WEB_DIR", "../client/dist")

DATA_DIR = _dir("ANIKIR_DATA_DIR", "data")

PORT = _int("PORT", 0) or _int("ANIKIR_PORT", 8000)

TRUST_PROXY = max(0, _int("ANIKIR_TRUST_PROXY", 0))

SECURE_COOKIE = _flag("ANIKIR_SECURE_COOKIE")

START_OPENCODE = _flag("ANIKIR_OPENCODE")

SITE_URL = os.environ.get("ANIKIR_SITE_URL", "").strip()

DB_MODE = os.environ.get("ANIKIR_DB", "").strip().lower()

TURSO_URL = os.environ.get("ANIKIR_TURSO_URL", "").strip()

TURSO_TOKEN = os.environ.get("ANIKIR_TURSO_TOKEN", "").strip()

DB_SYNC = _flag("ANIKIR_DB_SYNC")

NO_VIDEO_PROXY = _flag("ANIKIR_NO_VIDEO_PROXY")

RESEND_KEY = os.environ.get("ANIKIR_RESEND_KEY", "").strip()

EMAIL_FROM = os.environ.get("ANIKIR_EMAIL_FROM", "").strip() or "ANIKIR <noreply@mail.khria.tech>"


ENV_FILE = HERE / ".env"


def save_env(**values):
    lines = ENV_FILE.read_text("utf-8").splitlines() if ENV_FILE.exists() else []
    done = set()
    for i, line in enumerate(lines):
        key = line.partition("=")[0].strip()
        if key in values:
            lines[i] = f"{key}={values[key]}"
            done.add(key)
    lines += [f"{k}={v}" for k, v in values.items() if k not in done]
    ENV_FILE.write_text("\n".join(lines) + "\n", "utf-8")
