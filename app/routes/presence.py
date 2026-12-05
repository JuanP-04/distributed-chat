from flask import Blueprint, jsonify

from app.redis_client import get_redis
from app.services import presence as presence_service
from app.validation import MAX_USER_LEN, get_json_object, required_str

presence_bp = Blueprint("presence", __name__)


@presence_bp.post("/rooms/<room_id>/heartbeat")
def post_heartbeat(room_id: str):
    payload = get_json_object()
    user = required_str(payload, "user", MAX_USER_LEN, "usuário")

    presence_service.heartbeat(get_redis(), room_id, user)
    return jsonify({"ok": True}), 200


@presence_bp.get("/rooms/<room_id>/presence")
def get_presence(room_id: str):
    users = presence_service.list_online(get_redis(), room_id)
    return jsonify({"users": users}), 200