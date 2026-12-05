from flask import request
from app.errors import ValidationError

MAX_ROOM_NAME_LEN = 50
MAX_USER_LEN = 30
MAX_TEXT_LEN = 1000


def get_json_object() -> dict:
    payload = request.get_json(silent=True, force=True)
    if not isinstance(payload, dict):
        raise ValidationError("o corpo deve ser um objeto JSON")
    return payload


def required_str(payload: dict, field: str, max_len: int, label: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{label} é obrigatório")
    value = value.strip()
    if len(value) > max_len:
        raise ValidationError(f"{label} deve ter no máximo {max_len} caracteres")
    return value