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
    # vale para o worker inteiro (nao so para cada ciclo do loop externo): toda confirmacao
    # depois da primeira significa que houve uma janela sem assinatura
    ja_inscrito = False
    while True:
        ps = None
        try:
            ps = create_pubsub_redis(host, port).pubsub()
            # um PSUBSCRIBE so pra replica inteira, em vez de um por conexao SSE
            ps.psubscribe(keys.ROOM_EVENTS_PATTERN)

            while True:
                msg = ps.get_message(timeout=1.0)
                if not msg:
                    continue
                if msg["type"] == "pmessage":
                    pubsub.distribuir(msg["channel"], msg["data"])
                elif msg["type"] == "psubscribe":
                    espera = 1
                    logger.info("Pub/Sub inscrito em %s", keys.ROOM_EVENTS_PATTERN)
                    pubsub.marcar_inscrito(True)
                    # vale para os dois caminhos: o redis-py reconectando e assinando de
                    # novo sozinho, e um ciclo novo do loop externo. Os clientes que
                    # reconectaram durante a janela sem assinatura (o /events aceita
                    # enquanto o worker ainda espera o backoff) podem ter perdido eventos:
                    # fecha todos e eles refazem o replay com Last-Event-ID
                    if ja_inscrito:
                        logger.warning("Pub/Sub reassinou, fechando as conexoes SSE")
                        pubsub.fechar_todas()
                    ja_inscrito = True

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
        pubsub.marcar_inscrito(False)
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
