import hashlib
import json
from typing import cast

import redis

from app import keys
from app.errors import ForbiddenError, NotFoundError, UnprocessableError
from app.lua_loader import get_script
from app.services import rooms as rooms_service


def _hash_payload(user: str, text: str) -> str:
    canonical = json.dumps({"user": user, "text": text}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def send_message(
    r: redis.Redis,
    room_id: str,
    user: str,
    text: str,
    history_size: int,
    idempotency_ttl: int,
    idempotency_key: str | None = None,
) -> tuple[dict, bool]:
    """Retorna (mensagem, created). created=True -> 201; created=False -> 200 (replay)."""
    idem_redis_key = keys.idempotency(room_id, idempotency_key) if idempotency_key else ""
    body_hash = _hash_payload(user, text) if idempotency_key else ""

    script = get_script(r, "send_message.lua")
    result = cast(
        list[str],
        script(
            keys=[
                keys.room_seq(room_id),
                keys.room_history(room_id),
                idem_redis_key,
                keys.ROOMS_KEY,
            ],
            args=[
                room_id,
                user,
                text,
                history_size,
                body_hash,
                idempotency_ttl,
                keys.room_events_channel(room_id),
            ],
            client=r,
        ),
    )

    status, payload_json = result[0], result[1]
    if status == "NOT_FOUND":
        raise NotFoundError("sala não encontrada")
    if status == "CONFLICT":
        raise UnprocessableError("Idempotency-Key já utilizada com corpo diferente")

    return json.loads(payload_json), (status == "CREATED")


def get_messages(
    r: redis.Redis,
    room_id: str,
    after_seq: int = 0,
    limit: int = 50,
) -> dict:
    if not rooms_service.room_exists(r, room_id):
        raise NotFoundError("sala não encontrada")

    raw_entries = cast(
        list[str],
        r.zrangebyscore(
            keys.room_history(room_id),
            f"({after_seq}",
            "+inf",
            start=0,
            num=limit,
        ),
    )

    messages = [json.loads(entry) for entry in raw_entries]
    last_seq = messages[-1]["seq"] if messages else after_seq

    return {
        "messages": messages,
        "last_seq": last_seq,
    }


def delete_message(
    r: redis.Redis,
    room_id: str,
    msg_id: int,
    user: str,
) -> dict:
    script = get_script(r, "delete_message.lua")
    result = cast(
        list[str],
        script(
            keys=[
                keys.room_seq(room_id),
                keys.room_history(room_id),
                keys.ROOMS_KEY,
            ],
            args=[
                room_id,
                msg_id,
                user,
                keys.room_events_channel(room_id),
            ],
            client=r,
        ),
    )

    status, payload_json = result[0], result[1]
    if status == "ROOM_NOT_FOUND":
        raise NotFoundError("sala não encontrada")
    if status == "MSG_NOT_FOUND":
        raise NotFoundError("mensagem não encontrada")
    if status == "FORBIDDEN":
        raise ForbiddenError("só o autor pode apagar")

    return json.loads(payload_json)


def events_after(r: redis.Redis, room_id: str, after_seq: int) -> list[dict]:
    """Lê o histórico e devolve eventos (message e delete) com seq > after_seq para replay SSE.

    IMPORTANTE (SSE): deve ser chamada na view ANTES de retornar Response(generator),
    para que NotFoundError resulte em HTTP 404 antes de iniciar o stream.
    """
    if not rooms_service.room_exists(r, room_id):
        raise NotFoundError("sala não encontrada")

    raw_entries = cast(list[str], r.zrange(keys.room_history(room_id), 0, -1))
    events: list[dict] = []

    for entry in raw_entries:
        msg = json.loads(entry)
        if msg["seq"] > after_seq:
            events.append(
                {
                    "type": "message",
                    "seq": msg["seq"],
                    "data": msg,
                }
            )
        delete_seq = msg.get("delete_seq")
        if msg.get("deleted") and isinstance(delete_seq, int) and delete_seq > after_seq:
            events.append(
                {
                    "type": "delete",
                    "seq": delete_seq,
                    "data": {
                        "id": msg["id"],
                        "room_id": msg["room_id"],
                    },
                }
            )

    events.sort(key=lambda ev: ev["seq"])
    return events