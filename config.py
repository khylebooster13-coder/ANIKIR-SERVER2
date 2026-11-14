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
