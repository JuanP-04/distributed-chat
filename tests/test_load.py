"""Teste de carga: envios em paralelo para a mesma sala.

Confere que não há lacunas nem duplicatas na sequência (respeitando o limite do
histórico) e que o número de respostas 201 bate com o número de mensagens armazenadas.

Configurável por variável de ambiente:

- ``LOAD_MESSAGES``: mensagens por cenário (padrão: 2 x HISTORY_SIZE, para passar do limite)
- ``LOAD_WORKERS``: threads enviando ao mesmo tempo (padrão 20)
- ``LOAD_SSE_CLIENTS``: conexões SSE abertas no teste de entrega dos eventos (padrão 6)

Contra o cluster, usar a URL do Service (``minikube service chat --url``) para as
conexões serem distribuídas entre os pods.
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import CHAT_URL_2, Api, fetch_all_messages, open_sse, read_sse, send

pytestmark = pytest.mark.load

LOAD_WORKERS = int(os.getenv("LOAD_WORKERS", "20"))
SSE_CLIENTS = int(os.getenv("LOAD_SSE_CLIENTS", "6"))


def load_messages(history_size: int) -> int:
    return int(os.getenv("LOAD_MESSAGES", str(2 * history_size)))


def parallel_send(base_url: str, jobs: list[tuple[str, str]], workers: int = LOAD_WORKERS) -> list[tuple[int, dict]]:
    """Envia ``jobs`` (room_id, texto) em paralelo e devolve [(status, corpo)] na ordem dos jobs."""
    local = threading.local()
    clients: list[Api] = []
    lock = threading.Lock()

    def client() -> Api:
        # um Session por thread: conexões separadas, que o Service espalha entre os pods
        if not hasattr(local, "api"):
            local.api = Api(base_url)
            with lock:
                clients.append(local.api)
        return local.api

    def job(item: tuple[str, str]) -> tuple[int, dict]:
        room_id, text = item
        resp = send(client(), room_id, user="carga", text=text)
        return resp.status_code, resp.json()

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(job, jobs))
    finally:
        for c in clients:
            c.close()


def check_room(api: Api, room_id: str, results: list[tuple[int, dict]], history_size: int) -> None:
    total = len(results)
    created = [body for status, body in results if status == 201]

    # todas as requisições foram aceitas, e cada uma ganhou um seq diferente
    assert len(created) == total, {s for s, _ in results}
    seqs = sorted(m["seq"] for m in created)
    assert seqs == list(range(1, total + 1)), "lacuna ou duplicata nos seq devolvidos"

    stored = fetch_all_messages(api, room_id)
    stored_seqs = [m["seq"] for m in stored]
    kept = min(total, history_size)

    # sem duplicatas e sem lacunas no que ficou guardado: as `kept` últimas, em ordem
    assert len(stored_seqs) == len(set(stored_seqs)), "seq duplicado no histórico"
    assert stored_seqs == list(range(total - kept + 1, total + 1)), "lacuna no histórico"

    # 201 == armazenadas (+ as descartadas pelo limite do histórico)
    assert len(created) == len(stored) + (total - kept)
    last = api.get(f"/rooms/{room_id}/messages", params={"after_seq": total - 1}).json()
    assert last["last_seq"] == len(created)

    # o que foi guardado é exatamente o que cada 201 devolveu
    by_seq = {m["seq"]: m for m in created}
    for msg in stored:
        assert msg == by_seq[msg["seq"]]


def test_parallel_sends_within_history_limit(base_url, api, room, history_size):
    total = min(load_messages(history_size), history_size)
    results = parallel_send(base_url, [(room["id"], f"msg {i}") for i in range(total)])
    check_room(api, room["id"], results, history_size)
    assert len(fetch_all_messages(api, room["id"])) == total


def test_parallel_sends_beyond_history_limit(base_url, api, room, history_size):
    total = load_messages(history_size)
    if total <= history_size:
        pytest.skip(f"LOAD_MESSAGES={total} não passa do HISTORY_SIZE={history_size}")

    start = time.monotonic()
    results = parallel_send(base_url, [(room["id"], f"msg {i}") for i in range(total)])
    elapsed = time.monotonic() - start
    print(f"\n{total} envios com {LOAD_WORKERS} threads em {elapsed:.2f}s ({total / elapsed:.0f} msg/s)")

    check_room(api, room["id"], results, history_size)
    assert len(fetch_all_messages(api, room["id"])) == history_size


def test_parallel_sends_to_several_rooms(base_url, api, make_room, history_size):
    """Salas diferentes ao mesmo tempo: cada uma com a própria sequência, sem misturar."""
    rooms = [make_room() for _ in range(4)]
    per_room = min(load_messages(history_size) // 2, history_size)
    jobs = [(rm["id"], f"msg {i}") for i in range(per_room) for rm in rooms]

    results = parallel_send(base_url, jobs)

    for rm in rooms:
        mine = [res for job, res in zip(jobs, results) if job[0] == rm["id"]]
        assert all(body["room_id"] == rm["id"] for _, body in mine)
        check_room(api, rm["id"], mine, history_size)


def test_parallel_sends_with_deletes(base_url, api, room, history_size):
    """Exclusões no meio dos envios também consomem seq, mas nunca repetem um."""
    total = min(load_messages(history_size), history_size) // 2
    first = parallel_send(base_url, [(room["id"], f"msg {i}") for i in range(total)])
    to_delete = [body["id"] for _, body in first[::3]]

    def delete(msg_id: int) -> int:
        c = Api(base_url)
        try:
            return c.delete(f"/rooms/{room['id']}/messages/{msg_id}", params={"user": "carga"}).status_code
        finally:
            c.close()

    # os deletes rodam ao mesmo tempo que a segunda leva de envios
    with ThreadPoolExecutor(max_workers=LOAD_WORKERS) as pool:
        futures = [pool.submit(delete, msg_id) for msg_id in to_delete]
        second = parallel_send(base_url, [(room["id"], f"segunda {i}") for i in range(total)])
        statuses = [f.result() for f in futures]
    assert set(statuses) == {200}

    stored = fetch_all_messages(api, room["id"])
    assert len(stored) == 2 * total

    # seq das mensagens e dos deletes juntos: 1..N sem buraco nem repetição
    all_seqs = [m["seq"] for m in stored] + [m["delete_seq"] for m in stored if m["deleted"]]
    assert sorted(all_seqs) == list(range(1, 2 * total + len(to_delete) + 1))
    assert sum(m["deleted"] for m in stored) == len(to_delete)
    assert sum(1 for s, _ in first + second if s == 201) == len(stored)


def test_sse_clients_receive_every_event_under_load(base_url, api, room, history_size):
    """Envios em paralelo com vários SSE abertos: cada cliente recebe todos os eventos.

    Os clientes ficam repartidos entre as réplicas (``CHAT_URL`` e ``CHAT_URL_2``, se houver)
    e cada um deve receber cada seq uma única vez, em ordem crescente, igual ao que o
    201 correspondente devolveu.
    """
    total = min(load_messages(history_size), history_size)
    urls = [base_url] + ([CHAT_URL_2] if CHAT_URL_2 else [])
    streams = [open_sse(urls[i % len(urls)], room["id"]) for i in range(SSE_CLIENTS)]

    try:
        with ThreadPoolExecutor(max_workers=SSE_CLIENTS) as readers:
            # o replay não entra (sem after_seq): só eventos ao vivo, a partir de agora
            futures = [readers.submit(read_sse, stream, total) for stream in streams]
            results = parallel_send(base_url, [(room["id"], f"msg {i}") for i in range(total)])
            received = [f.result(timeout=30) for f in futures]
    finally:
        for stream in streams:
            stream.close()

    created = {body["seq"]: body for status, body in results if status == 201}
    assert sorted(created) == list(range(1, total + 1))

    for events in received:
        assert [e["event"] for e in events] == ["message"] * total
        assert [e["id"] for e in events] == list(range(1, total + 1)), "evento perdido, repetido ou fora de ordem"
        assert {e["id"]: e["data"] for e in events} == created
