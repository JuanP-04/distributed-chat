from typing import cast
import redis

from app import keys
from app.errors import NotFoundError
from app.lua_loader import get_script
from app.services import rooms as rooms_service


def heartbeat(r: redis.Redis, room_id: str, user: str) -> None:
    script = get_script(r, "heartbeat.lua")
    status = cast(
        str,
        script(
            keys=[keys.room_presence(room_id), keys.ROOMS_KEY],
            args=[room_id, user, keys.room_events_channel(room_id)],
            client=r,
        ),
    )
    if status == "NOT_FOUND":
        raise NotFoundError("sala não encontrada")


def list_online(r: redis.Redis, room_id: str) -> list[str]:
    if not rooms_service.room_exists(r, room_id):
        raise NotFoundError("sala não encontrada")

    users = cast(list[str], r.zrange(keys.room_presence(room_id), 0, -1))
    return sorted(users)


def expire_room(r: redis.Redis, room_id: str, timeout: int) -> list[str]:
    script = get_script(r, "expire_presence.lua")
    return cast(
        list[str],
        script(
            keys=[keys.room_presence(room_id)],
            args=[timeout, keys.room_events_channel(room_id)],
            client=r,
        ),
    )


def expire_all_rooms(r: redis.Redis, timeout: int) -> dict[str, list[str]]:
    room_ids = cast(list[str], r.zrange(keys.ROOMS_KEY, 0, -1))
    expired_by_room: dict[str, list[str]] = {}

    for room_id in room_ids:
        removed = expire_room(r, room_id, timeout)
        if removed:
            expired_by_room[room_id] = removed

    return expired_by_room