import unicodedata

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


def _has_control_chars(value: str, allow_whitespace: bool) -> bool:
    for ch in value:
        if unicodedata.category(ch) == "Cc" and not (allow_whitespace and ch in "\n\r\t"):
            return True
    return False


def required_str(
    payload: dict, field: str, max_len: int, label: str, allow_whitespace: bool = False
) -> str:
    """Texto obrigatório, sem caracteres de controle (``allow_whitespace`` libera \\n, \\r e \\t)."""
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{label} é obrigatório")
    value = value.strip()
    if len(value) > max_len:
        raise ValidationError(f"{label} deve ter no máximo {max_len} caracteres")
    if _has_control_chars(value, allow_whitespace):
        raise ValidationError(f"{label} não pode ter caracteres de controle")
    return value