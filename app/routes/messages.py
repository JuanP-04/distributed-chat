from flask import Blueprint, current_app, jsonify, request

from app.errors import ValidationError
from app.redis_client import get_redis
from app.services import messages as messages_service
from app.validation import MAX_TEXT_LEN, MAX_USER_LEN, get_json_object, required_str

messages_bp = Blueprint("messages", __name__)

MAX_IDEMPOTENCY_KEY_LEN = 128


def _parse_int_query(name: str, default: int, min_val: int, max_val: int | None = None) -> int:
    raw = request.args.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValidationError(f"parâmetro '{name}' deve ser um inteiro") from exc

    if value < min_val:
        raise ValidationError(f"parâmetro '{name}' deve ser >= {min_val}")
    if max_val is not None and value > max_val:
        raise ValidationError(f"parâmetro '{name}' deve ser <= {max_val}")
    return value


@messages_bp.post("/rooms/<room_id>/messages")
def post_message(room_id: str):
    payload = get_json_object()
    user = required_str(payload, "user", MAX_USER_LEN, "usuário")
    text = required_str(payload, "text", MAX_TEXT_LEN, "texto", allow_whitespace=True)

    raw_idem = request.headers.get("Idempotency-Key")
    idem_key = raw_idem.strip() if isinstance(raw_idem, str) and raw_idem.strip() else None
    if idem_key and len(idem_key) > MAX_IDEMPOTENCY_KEY_LEN:
        raise ValidationError(
            f"Idempotency-Key deve ter no máximo {MAX_IDEMPOTENCY_KEY_LEN} caracteres"
        )

    msg, created = messages_service.send_message(
        r=get_redis(),
        room_id=room_id,
        user=user,
        text=text,
        history_size=current_app.config["HISTORY_SIZE"],
        idempotency_ttl=current_app.config["IDEMPOTENCY_TTL"],
        idempotency_key=idem_key,
    )
    return jsonify(msg), (201 if created else 200)


@messages_bp.get("/rooms/<room_id>/messages")
def list_messages(room_id: str):
    after_seq = _parse_int_query("after_seq", default=0, min_val=0)
    limit = _parse_int_query("limit", default=50, min_val=1, max_val=200)

    result = messages_service.get_messages(
        r=get_redis(),
        room_id=room_id,
        after_seq=after_seq,
        limit=limit,
    )
    return jsonify(result), 200


@messages_bp.delete("/rooms/<room_id>/messages/<int:msg_id>")
def delete_message(room_id: str, msg_id: int):
    user = required_str({"user": request.args.get("user")}, "user", MAX_USER_LEN, "usuário") # verifica se o usuário foi informado na URL (a autoria é conferida no delete_message.lua)

    tombstone = messages_service.delete_message(
        r=get_redis(),
        room_id=room_id,
        msg_id=msg_id,
        user=user,
    )
    return jsonify(tombstone), 200