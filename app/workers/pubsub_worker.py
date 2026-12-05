import logging
import threading
import time

from flask import Flask
from redis.exceptions import RedisError

from app import keys
from app.redis_client import create_pubsub_redis
from app.services import pubsub

logger = logging.getLogger(__name__)

ESPERA_MAXIMA = 10


def _run_loop(host: str, port: int) -> None:
    espera = 1
    while True:
        ps = None
        try:
            ps = create_pubsub_redis(host, port).pubsub()
            # um PSUBSCRIBE so pra replica inteira, em vez de um por conexao SSE
            ps.psubscribe(keys.ROOM_EVENTS_PATTERN)
            inscricoes = 0

            while True:
                msg = ps.get_message(timeout=1.0)
                if not msg:
                    continue
                if msg["type"] == "pmessage":
                    pubsub.distribuir(msg["channel"], msg["data"])
                elif msg["type"] == "psubscribe":
                    inscricoes += 1
                    espera = 1
                    logger.info("Pub/Sub inscrito em %s", keys.ROOM_EVENTS_PATTERN)
                    # o redis-py reconecta e se inscreve de novo sozinho, sem dar erro.
                    # se chegou uma segunda confirmacao, teve queda e pode ter perdido evento
                    if inscricoes > 1:
                        logger.warning("Pub/Sub reconectou, fechando as conexoes SSE")
                        pubsub.fechar_todas()

        except RedisError as exc:
            logger.warning("Pub/Sub perdeu o Redis (%s), tentando de novo em %ss", exc, espera)
        except Exception:
            logger.exception("Erro inesperado no worker de Pub/Sub")
        finally:
            if ps is not None:
                try:
                    ps.close()
                except Exception:
                    pass

        # o que foi publicado durante a queda nao chega mais por aqui
        pubsub.fechar_todas()
        time.sleep(espera)
        espera = min(espera * 2, ESPERA_MAXIMA)


def start_pubsub_worker(app: Flask) -> threading.Thread:
    worker = threading.Thread(
        target=_run_loop,
        args=(app.config["REDIS_HOST"], app.config["REDIS_PORT"]),
        name="pubsub-worker",
        daemon=True,
    )
    worker.start()
    return worker
