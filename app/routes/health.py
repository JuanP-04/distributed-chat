from flask import Blueprint, jsonify
from redis.exceptions import RedisError
from app.redis_client import get_redis

health_bp = Blueprint("health", __name__)


@health_bp.get("/healthz")
def healthz():
    return jsonify({"status": "ok"}), 200


@health_bp.get("/readyz")
def readyz():
    try:
        get_redis().ping()
        return jsonify({"status": "ready"}), 200
    except RedisError:
        return jsonify({"error": "unavailable", "message": "redis indisponível"}), 503