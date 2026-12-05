import time
import uuid
from typing import cast

import redis

from app import keys


def create_room(r: redis.Redis, name: str) -> dict:
    created_at = int(time.time())

    for _ in range(5):
        room_id = uuid.uuid4().hex[:6]
        if not r.exists(keys.room_meta(room_id)):
            break
    else:
        raise RuntimeError("Falha ao gerar identificador único para a sala")

    pipe = r.pipeline()
    pipe.hset(
        keys.room_meta(room_id),
        mapping={"name": name, "created_at": created_at},
    )
    pipe.zadd(keys.ROOMS_KEY, {room_id: created_at})
    pipe.execute()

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