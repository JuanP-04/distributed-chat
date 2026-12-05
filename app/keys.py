ROOMS_KEY = "rooms"
ROOM_EVENTS_PATTERN = "room:*:events"


def room_meta(room_id: str) -> str:
    return f"room:{room_id}"


def room_seq(room_id: str) -> str:
    return f"room:{room_id}:seq"


def room_history(room_id: str) -> str:
    return f"room:{room_id}:history"


def room_presence(room_id: str) -> str:
    return f"room:{room_id}:presence"


def idempotency(room_id: str, key: str) -> str:
    return f"idem:{room_id}:{key}"


def room_events_channel(room_id: str) -> str:
    return f"room:{room_id}:events"