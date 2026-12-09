import json
import logging
import queue
import threading

logger = logging.getLogger(__name__)

# cada conexao SSE tem uma fila; se encher e porque o cliente ta lento demais
TAMANHO_FILA = 500


class Assinatura:
    def __init__(self, room_id: str):
        self.room_id = room_id
        self.fila: queue.Queue = queue.Queue(maxsize=TAMANHO_FILA)
        self.fechada = False


# True enquanto o PSUBSCRIBE dessa replica está ativo. O /readyz olha isso: um pod que
# ainda não assinou o canal não pode receber conexões SSE (perderiam eventos)
_inscrito = threading.Event()


def marcar_inscrito(valor: bool) -> None:
    if valor:
        _inscrito.set()
    else:
        _inscrito.clear()


def esta_inscrito() -> bool:
    return _inscrito.is_set()


# room_id -> conexoes SSE abertas nessa replica
_assinaturas: dict[str, set[Assinatura]] = {}
_lock = threading.Lock()


def assinar(room_id: str) -> Assinatura:
    assinatura = Assinatura(room_id)
    with _lock:
        _assinaturas.setdefault(room_id, set()).add(assinatura)
    return assinatura


def cancelar(assinatura: Assinatura) -> None:
    with _lock:
        conjunto = _assinaturas.get(assinatura.room_id)
        if conjunto is not None:
            conjunto.discard(assinatura)
            if not conjunto:
                del _assinaturas[assinatura.room_id]


def _room_do_canal(canal: str) -> str | None:
    # canal tem o formato room:<id>:events
    partes = canal.split(":")
    if len(partes) != 3 or partes[0] != "room" or partes[2] != "events":
        return None
    return partes[1]


def distribuir(canal: str, payload: str) -> None:
    room_id = _room_do_canal(canal)
    if room_id is None:
        return

    try:
        evento = json.loads(payload)
    except ValueError:
        logger.warning("evento invalido no canal %s: %r", canal, payload)
        return

    # copia pra nao segurar o lock enquanto mexe nas filas
    with _lock:
        destinos = list(_assinaturas.get(room_id, ()))

    for assinatura in destinos:
        try:
            assinatura.fila.put_nowait(evento)
        except queue.Full:
            # derruba o cliente lento, ele reconecta e pega o resto pelo replay
            logger.warning("fila cheia na sala %s, fechando conexao SSE", room_id)
            assinatura.fechada = True
            cancelar(assinatura)


def fechar_todas() -> None:
    # usado quando cai a conexao com o Redis: os eventos desse intervalo se perderam,
    # entao fecha tudo e deixa o EventSource reconectar com Last-Event-ID
    with _lock:
        todas = [a for conjunto in _assinaturas.values() for a in conjunto]
        _assinaturas.clear()
    for assinatura in todas:
        assinatura.fechada = True
        # None acorda o SSE que ta parado no fila.get()
        try:
            assinatura.fila.put_nowait(None)
        except queue.Full:
            pass  # cheia ja acorda sozinho
