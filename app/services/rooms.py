import time
import uuid
from typing import cast

import redis

from app import keys
from app.lua_loader import get_script


def create_room(r: redis.Redis, name: str) -> dict:
    created_at = int(time.time())

    script = get_script(r, "create_room.lua")
    for _ in range(5):
        room_id = uuid.uuid4().hex[:6]
        # o script confere se o id está livre e grava a sala num passo só
        created = script(
            keys=[keys.ROOMS_KEY, keys.room_meta(room_id)],
            args=[room_id, name, created_at],
            client=r,
        )
        if created == 1:
            break
    else:
        raise RuntimeError("Falha ao gerar identificador único para a sala")

    return {
        "id": room_id,
        "name": name,
        "created_at": created_at,
    }


def list_rooms(r: redis.Redis) -> list[dict]:
    room_ids = cast(list[str], r.zrange(keys.ROOMS_KEY, 0, -1))
    if not room_ids:
        return []

    pipe = r.pipeline()
    for rid in room_ids:
        pipe.hgetall(keys.room_meta(rid))
    metas = cast(list[dict], pipe.execute())

    rooms = []
    for rid, meta in zip(room_ids, metas):
        if meta:
            rooms.append(
                {
                    "id": rid,
                    "name": meta["name"],
                    "created_at": int(meta["created_at"]),
                }
            )
    return rooms


def room_exists(r: redis.Redis, room_id: str) -> bool:
    return r.zscore(keys.ROOMS_KEY, room_id) is not None