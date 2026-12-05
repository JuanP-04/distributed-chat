# app/workers/presence_worker.py
import logging
import threading
import time

import redis
from flask import Flask
from redis.exceptions import RedisError

from app.services import presence as presence_service

logger = logging.getLogger(__name__)


def _run_loop(r: redis.Redis, timeout: int, interval: float) -> None:
    while True:
        time.sleep(interval)
        try:
            expired = presence_service.expire_all_rooms(r, timeout)
            for room_id, users in expired.items():
                logger.info("Presença expirada na sala %s: %s", room_id, users)
        except RedisError as exc:
            logger.warning("Worker de presença aguardando Redis: %s", exc)
        except Exception:
            logger.exception("Erro inesperado no worker de presença")


def start_presence_worker(app: Flask) -> threading.Thread:
    r: redis.Redis = app.extensions["redis"]
    timeout: int = app.config["PRESENCE_TIMEOUT"]
    interval: float = app.config["PRESENCE_CHECK_INTERVAL"]

    worker = threading.Thread(
        target=_run_loop,
        args=(r, timeout, interval),
        name="presence-worker",
        daemon=True,
    )
    worker.start()
    return worker