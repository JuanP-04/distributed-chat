import json
import queue

from flask import Blueprint, Response, request

from app.errors import NotFoundError, ValidationError
from app.redis_client import get_redis
from app.services import messages as messages_service
from app.services import pubsub
from app.services import rooms as rooms_service

events_bp = Blueprint("events", __name__)

# ping a cada 15s pra proxy nao matar a conexao parada
PING_A_CADA = 15
RETRY_MS = 3000


def _ponto_de_retomada() -> int | None:
    # Last-Event-ID (o navegador manda sozinho ao reconectar) tem prioridade sobre after_seq
    nome = "Last-Event-ID"
    bruto = request.headers.get(nome)
    if not bruto:
        nome = "after_seq"
        bruto = request.args.get(nome)
    if bruto is None or bruto == "":
        return None

    try:
        valor = int(bruto)
    except ValueError as exc:
        raise ValidationError(f"{nome} deve ser um inteiro") from exc
    if valor < 0:
        raise ValidationError(f"{nome} deve ser >= 0")
    return valor


def _formatar(evento: dict) -> str:
    linhas = []
    # presenca nao tem seq, entao vai sem id (e o navegador mantem o ultimo id que viu)
    if evento.get("seq") is not None:
        linhas.append(f"id: {evento['seq']}")
    linhas.append(f"event: {evento['type']}")
    linhas.append("data: " + json.dumps(evento["data"], ensure_ascii=False))
    return "\n".join(linhas) + "\n\n"


@events_bp.get("/rooms/<room_id>/events")
def stream(room_id: str):
    retomar = _ponto_de_retomada()

    # assina antes do replay, senao perde o que for publicado no meio dos dois
    assinatura = pubsub.assinar(room_id)

    # tudo que pode dar erro fica aqui fora do gerador, assim o 404/503 ainda sai em JSON
    try:
        r = get_redis()
        if retomar is None:
            if not rooms_service.room_exists(r, room_id):
                raise NotFoundError("sala não encontrada")
            replay = []
        else:
            replay = messages_service.events_after(r, room_id, retomar)
    except Exception:
        pubsub.cancelar(assinatura)
        raise

    def gerar():
        ultimo_seq = retomar or 0
        try:
            yield f"retry: {RETRY_MS}\n\n"

            for evento in replay:
                yield _formatar(evento)
                ultimo_seq = evento["seq"]

            while not assinatura.fechada:
                try:
                    evento = assinatura.fila.get(timeout=PING_A_CADA)
                except queue.Empty:
                    yield ": ping\n\n"
                    continue

                # None = pubsub mandou fechar (Redis caiu ou reconectou)
                if evento is None or assinatura.fechada:
                    break

                seq = evento.get("seq")
                if seq is not None:
                    # pode ja ter ido no replay, porque a assinatura comecou antes dele
                    if seq <= ultimo_seq:
                        continue
                    ultimo_seq = seq

                yield _formatar(evento)
        finally:
            # cai aqui tambem quando o cliente fecha a aba
            pubsub.cancelar(assinatura)

    resposta = Response(
        gerar(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
    # o finally do gerador so roda se ele chegou a comecar; se o cliente sair antes
    # disso, e aqui que a assinatura e removida (cancelar pode rodar mais de uma vez)
    resposta.call_on_close(lambda: pubsub.cancelar(assinatura))
    return resposta
