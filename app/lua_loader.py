from pathlib import Path
import redis
from redis.commands.core import Script

_LUA_DIR = Path(__file__).resolve().parent / "lua"
_CACHE: dict[str, Script] = {}


def get_script(r: redis.Redis, filename: str) -> Script:
    script = _CACHE.get(filename)
    if script is None:
        source = (_LUA_DIR / filename).read_text(encoding="utf-8")
        script = r.register_script(source)
        _CACHE[filename] = script
    return script