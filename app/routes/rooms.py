from flask import Blueprint, jsonify

from app.redis_client import get_redis
from app.services import rooms
from app.validation import MAX_ROOM_NAME_LEN, get_json_object, required_str

rooms_bp = Blueprint("rooms", __name__)


@rooms_bp.post("/rooms")
def create_room():
    payload = get_json_object()
    name = required_str(payload, "name", MAX_ROOM_NAME_LEN, "nome da sala")
    return jsonify(rooms.create_room(get_redis(), name)), 201


@rooms_bp.get("/rooms")
def get_rooms():
    return jsonify({"rooms": rooms.list_rooms(get_redis())}), 200