import redis
from flask import current_app

_pool: redis.ConnectionPool | None = None


def init_redis(app) -> redis.Redis:
    pool = redis.BlockingConnectionPool(
        host=app.config["REDIS_HOST"],
        port=app.config["REDIS_PORT"],
        decode_responses=True,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
        max_connections=100,
        timeout=2,
    )
    client = redis.Redis(connection_pool=pool)
    app.extensions["redis"] = client
    return client


def get_redis() -> redis.Redis:
    return current_app.extensions["redis"]


def create_pubsub_redis(host: str, port: int) -> redis.Redis:
    return redis.Redis(
        host=host,
        port=port,
        decode_responses=True,
        socket_connect_timeout=2.0,
        socket_timeout=None,
        health_check_interval=30,
    )