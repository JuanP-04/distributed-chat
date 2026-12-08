"""Fixtures compartilhadas pelos testes.

Dois modos de execução:

- **Local (padrão):** a aplicação sobe dentro do pytest, num servidor HTTP de verdade
  (werkzeug com threads), apontando para o Redis de ``REDIS_HOST:REDIS_PORT``
  (padrão ``localhost:6379``, ex.: ``docker compose up -d redis``). O worker de presença
  fica desligado e ``HISTORY_SIZE`` é reduzido para o limite do histórico ser exercitado.
- **Remoto:** com ``CHAT_URL`` definido, os testes falam com um servidor já no ar
  (docker compose ou cluster). ``CHAT_URL_2`` liga os testes entre réplicas, e
  ``HISTORY_SIZE`` deve ser o mesmo do servidor (padrão 200). Os testes que precisam
  de acesso direto ao Redis (marcador ``redis``) são pulados.
"""
import json
import logging
import os
import threading
import time
import uuid

import pytest
import redis
import requests
from werkzeug.serving import make_server

from app import create_app, keys
from app.config import Config

CHAT_URL = os.getenv("CHAT_URL", "").rstrip("/")
CHAT_URL_2 = os.getenv("CHAT_URL_2", "").rstrip("/")
REMOTE = bool(CHAT_URL)

HTTP_TIMEOUT = 10
SSE_TIMEOUT = 5


class LocalTestConfig(Config):
    HISTORY_SIZE = 50
    START_PRESENCE_WORKER = False


def pytest_collection_modifyitems(config, items):
    if not REMOTE:
        return
    skip = pytest.mark.skip(reason="precisa de acesso direto ao Redis (rodando com CHAT_URL)")
    for item in items:
        if "redis" in item.keywords:
            item.add_marker(skip)


class Api:
    """Cliente HTTP fino sobre requests, com a URL base e timeout padrão."""

    def __init__(self, base_url: str):
        self.base_url = base_url
        self.session = requests.Session()

    def request(self, method: str, path: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", HTTP_TIMEOUT)
        return self.session.request(method, self.base_url + path, **kwargs)

    def get(self, path: str, **kwargs) -> requests.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs) -> requests.Response:
        return self.request("POST", path, **kwargs)

    def delete(self, path: str, **kwargs) -> requests.Response:
        return self.request("DELETE", path, **kwargs)

    def put(self, path: str, **kwargs) -> requests.Response:
        return self.request("PUT", path, **kwargs)

    def close(self) -> None:
        self.session.close()


# ---------------------------------------------------------------- servidor


def _pattern_subscribers(r: redis.Redis) -> int:
    # PUBSUB NUMPAT conta padrões *únicos*: se outras réplicas (ex.: docker compose)
    # já assinam room:*:events, o número não muda quando o servidor do teste se inscreve.
    # Por isso soma o psub de cada cliente conectado.
    return sum(int(c.get("psub", 0)) for c in r.client_list())


def _wait_pubsub_ready(r: redis.Redis, before: int) -> None:
    # o PSUBSCRIBE do worker roda em outra thread; sem esperar, o primeiro evento
    # publicado nos testes de SSE pode sair antes de a réplica estar inscrita
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if _pattern_subscribers(r) > before:
            return
        time.sleep(0.05)
    pytest.exit("o worker de Pub/Sub não se inscreveu no Redis em 5s", returncode=1)


@pytest.fixture(scope="session")
def _local_app():
    if REMOTE:
        yield None
        return

    probe = redis.Redis(
        host=LocalTestConfig.REDIS_HOST,
        port=LocalTestConfig.REDIS_PORT,
        socket_connect_timeout=2,
    )
    try:
        numpat_before = _pattern_subscribers(probe)
    except redis.RedisError as exc:
        pytest.exit(
            f"Redis inacessível em {LocalTestConfig.REDIS_HOST}:{LocalTestConfig.REDIS_PORT} "
            f"({exc}). Suba com 'docker compose up -d redis' ou use CHAT_URL.",
            returncode=1,
        )

    app = create_app(LocalTestConfig)
    # o log de cada requisição do werkzeug só polui a saída do teste de carga
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, name="test-server", daemon=True)
    thread.start()

    _wait_pubsub_ready(probe, numpat_before)
    probe.close()

    yield app, f"http://127.0.0.1:{server.server_port}"

    server.shutdown()


@pytest.fixture(scope="session")
def base_url(_local_app) -> str:
    if not REMOTE:
        return _local_app[1]

    try:
        resp = requests.get(CHAT_URL + "/readyz", timeout=HTTP_TIMEOUT)
    except requests.RequestException as exc:
        pytest.exit(f"{CHAT_URL} não respondeu ({exc})", returncode=1)
    if resp.status_code != 200:
        pytest.exit(f"{CHAT_URL}/readyz respondeu {resp.status_code}", returncode=1)
    return CHAT_URL


@pytest.fixture(scope="session")
def base_url_2(base_url) -> str:
    if not CHAT_URL_2:
        pytest.skip("defina CHAT_URL_2 (segunda réplica) para os testes entre réplicas")
    return CHAT_URL_2


@pytest.fixture(scope="session")
def history_size() -> int:
    return Config.HISTORY_SIZE if REMOTE else LocalTestConfig.HISTORY_SIZE


@pytest.fixture(scope="session")
def r(_local_app) -> redis.Redis:
    """Cliente Redis da própria aplicação (só no modo local)."""
    if REMOTE:
        pytest.skip("precisa de acesso direto ao Redis (rodando com CHAT_URL)")
    return _local_app[0].extensions["redis"]


@pytest.fixture
def api(base_url):
    client = Api(base_url)
    yield client
    client.close()


# ---------------------------------------------------------------- salas

_created_rooms: list[str] = []


@pytest.fixture(scope="session", autouse=True)
def _cleanup_rooms(_local_app):
    yield
    # no modo remoto não há acesso ao Redis, e as salas "pytest-*" ficam no servidor
    if REMOTE or not _created_rooms:
        return
    r = _local_app[0].extensions["redis"]
    for room_id in _created_rooms:
        extra = list(r.scan_iter(match=keys.idempotency(room_id, "*"), count=500))
        r.delete(
            keys.room_meta(room_id),
            keys.room_seq(room_id),
            keys.room_history(room_id),
            keys.room_presence(room_id),
            *extra,
        )
        r.zrem(keys.ROOMS_KEY, room_id)


def track_room(room_id: str) -> None:
    """Registra uma sala criada fora do make_room para a limpeza do fim da sessão."""
    _created_rooms.append(room_id)


@pytest.fixture
def make_room(api):
    def _make(name: str | None = None) -> dict:
        resp = api.post("/rooms", json={"name": name or f"pytest-{uuid.uuid4().hex[:8]}"})
        assert resp.status_code == 201, resp.text
        room = resp.json()
        track_room(room["id"])
        return room

    return _make


@pytest.fixture
def room(make_room) -> dict:
    return make_room()


# ---------------------------------------------------------------- helpers


def send(api: Api, room_id: str, user: str = "ana", text: str = "oi", key: str | None = None):
    headers = {"Idempotency-Key": key} if key is not None else {}
    return api.post(f"/rooms/{room_id}/messages", json={"user": user, "text": text}, headers=headers)


def fetch_all_messages(api: Api, room_id: str) -> list[dict]:
    """Lê o histórico inteiro da sala, paginando pelo after_seq (limit máximo é 200)."""
    messages: list[dict] = []
    after = 0
    while True:
        resp = api.get(f"/rooms/{room_id}/messages", params={"after_seq": after, "limit": 200})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        if not body["messages"]:
            return messages
        messages.extend(body["messages"])
        after = body["last_seq"]


def open_sse(base_url: str, room_id: str, after_seq=None, last_event_id=None) -> requests.Response:
    params = {"after_seq": after_seq} if after_seq is not None else {}
    headers = {"Last-Event-ID": str(last_event_id)} if last_event_id is not None else {}
    return requests.get(
        f"{base_url}/rooms/{room_id}/events",
        params=params,
        headers=headers,
        stream=True,
        timeout=SSE_TIMEOUT,
    )


def read_sse(resp: requests.Response, count: int, until=None) -> list[dict]:
    """Lê eventos do stream até juntar ``count`` eventos (ou até ``until(evento)`` ser verdadeiro).

    Cada evento vira ``{"id": int | None, "event": str, "data": dict}``. Comentários
    (``: ping``) e o bloco ``retry:`` são ignorados. Se nada chegar em ``SSE_TIMEOUT``
    segundos, o requests lança ``ReadTimeout`` e o teste falha.
    """
    # um iterador só por stream: cada iter_lines novo perde o que o anterior tinha em buffer
    lines = getattr(resp, "_sse_lines", None)
    if lines is None:
        lines = resp.iter_lines(chunk_size=None)
        resp._sse_lines = lines

    events: list[dict] = []
    current: dict = {}
    for raw in lines:
        line = raw.decode("utf-8")
        if line == "":
            if "event" in current:
                event = {
                    "id": current.get("id"),
                    "event": current["event"],
                    "data": json.loads(current["data"]),
                }
                events.append(event)
                if len(events) >= count or (until is not None and until(event)):
                    return events
            current = {}
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "id":
            current["id"] = int(value)
        else:
            current[field] = value
    return events
