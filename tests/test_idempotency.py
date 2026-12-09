"""Testes de idempotência do envio (cabeçalho Idempotency-Key)."""
import threading
import uuid

import pytest

from app import keys
from conftest import Api, fetch_all_messages, send


def new_key() -> str:
    return uuid.uuid4().hex


def run_concurrently(base_url: str, workers: int, task) -> list:
    """Roda ``task(api, i)`` em ``workers`` threads liberadas juntas por uma barreira."""
    barrier = threading.Barrier(workers)
    results: list = [None] * workers
    errors: list[BaseException] = []

    def run(i: int):
        client = Api(base_url)  # requests.Session não é thread-safe, uma por thread
        try:
            barrier.wait()
            results[i] = task(client, i)
        except BaseException as exc:
            errors.append(exc)
            barrier.abort()  # não deixa as outras threads presas esperando na barreira
        finally:
            client.close()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]  # a primeira é a causa; as demais são BrokenBarrierError
    return results


# ---------------------------------------------------------------- sequencial


def test_same_key_same_body_returns_original(api, room):
    key = new_key()
    first = send(api, room["id"], text="oi", key=key)
    second = send(api, room["id"], text="oi", key=key)

    assert first.status_code == 201
    # repetição não é 201 (o teste de carga conta os 201)
    assert second.status_code == 200
    assert second.json() == first.json()

    assert fetch_all_messages(api, room["id"]) == [first.json()]
    # a repetição não consumiu seq
    assert send(api, room["id"]).json()["seq"] == 2


def test_same_key_equivalent_body_after_strip(api, room):
    key = new_key()
    first = send(api, room["id"], user="ana", text="oi", key=key)
    # o hash é calculado depois da normalização, então não é corpo diferente
    second = send(api, room["id"], user="  ana ", text=" oi  ", key=key)
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json() == first.json()


def test_same_key_different_body_returns_422(api, room):
    key = new_key()
    first = send(api, room["id"], text="oi", key=key)
    other_text = send(api, room["id"], text="outro texto", key=key)
    other_user = send(api, room["id"], user="bob", text="oi", key=key)

    assert first.status_code == 201
    for resp in (other_text, other_user):
        assert resp.status_code == 422
        assert resp.json()["error"] == "unprocessable"

    # nada novo foi gravado e nenhum seq foi consumido
    assert fetch_all_messages(api, room["id"]) == [first.json()]
    assert send(api, room["id"]).json()["seq"] == 2


def test_without_key_is_not_deduplicated(api, room):
    a = send(api, room["id"], text="oi")
    b = send(api, room["id"], text="oi")
    assert a.status_code == b.status_code == 201
    assert a.json()["id"] != b.json()["id"]


def test_empty_key_is_ignored(api, room):
    a = send(api, room["id"], text="oi", key="")
    b = send(api, room["id"], text="oi", key="")
    assert a.status_code == b.status_code == 201
    assert len(fetch_all_messages(api, room["id"])) == 2


def test_different_keys_create_different_messages(api, room):
    a = send(api, room["id"], text="oi", key=new_key())
    b = send(api, room["id"], text="oi", key=new_key())
    assert a.status_code == b.status_code == 201
    assert [a.json()["seq"], b.json()["seq"]] == [1, 2]


def test_same_key_in_different_rooms_is_independent(api, make_room):
    key = new_key()
    a, b = make_room(), make_room()
    ra = send(api, a["id"], key=key)
    rb = send(api, b["id"], key=key)
    assert ra.status_code == rb.status_code == 201
    assert ra.json()["room_id"] == a["id"]
    assert rb.json()["room_id"] == b["id"]


def test_key_too_long_returns_400(api, room):
    resp = send(api, room["id"], key="k" * 129)
    assert resp.status_code == 400
    assert resp.json()["error"] == "bad_request"
    assert send(api, room["id"], key="k" * 128).status_code == 201


def test_key_on_missing_room_returns_404(api):
    resp = send(api, "ffffff0", key=new_key())
    assert resp.status_code == 404


def test_replay_after_delete_returns_original_message(api, room):
    """A repetição devolve a mensagem como foi criada, não o estado atual."""
    key = new_key()
    first = send(api, room["id"], user="ana", key=key).json()
    api.delete(f"/rooms/{room['id']}/messages/{first['id']}", params={"user": "ana"})

    replay = send(api, room["id"], user="ana", key=key)
    assert replay.status_code == 200
    assert replay.json() == first
    assert replay.json()["deleted"] is False


def test_replay_after_message_left_history(api, room, history_size):
    key = new_key()
    first = send(api, room["id"], text="primeira", key=key).json()
    for i in range(history_size):
        send(api, room["id"], text=f"m{i}")
    assert fetch_all_messages(api, room["id"])[0]["seq"] > first["seq"]

    replay = send(api, room["id"], text="primeira", key=key)
    assert replay.status_code == 200
    assert replay.json() == first


@pytest.mark.redis
def test_key_has_ttl(api, room, r):
    key = new_key()
    send(api, room["id"], key=key)
    ttl = r.ttl(keys.idempotency(room["id"], key))
    assert 0 < ttl <= 86400


@pytest.mark.redis
def test_expired_key_allows_new_message(api, room, r):
    key = new_key()
    first = send(api, room["id"], key=key)
    # simula o TTL vencendo
    r.delete(keys.idempotency(room["id"], key))
    second = send(api, room["id"], key=key)
    assert first.status_code == second.status_code == 201
    assert second.json()["seq"] == first.json()["seq"] + 1


# ---------------------------------------------------------------- concorrente


def test_concurrent_same_key_same_body(base_url, api, room):
    """Vários retries simultâneos da mesma requisição: só um cria, o resto recebe a original."""
    key = new_key()
    workers = 20
    results = run_concurrently(
        base_url, workers, lambda c, i: send(c, room["id"], text="mesma", key=key)
    )

    statuses = sorted(r.status_code for r in results)
    assert statuses == [200] * (workers - 1) + [201]
    assert len({r.json()["id"] for r in results}) == 1
    assert len(fetch_all_messages(api, room["id"])) == 1


def test_concurrent_same_key_different_bodies(base_url, api, room):
    """Mesma chave com corpos diferentes ao mesmo tempo: um vence, os outros recebem 422."""
    key = new_key()
    workers = 20
    results = run_concurrently(
        base_url, workers, lambda c, i: send(c, room["id"], text=f"corpo {i}", key=key)
    )

    statuses = sorted(r.status_code for r in results)
    assert statuses == [201] + [422] * (workers - 1)

    stored = fetch_all_messages(api, room["id"])
    winner = next(r.json() for r in results if r.status_code == 201)
    assert stored == [winner]


def test_concurrent_many_keys_with_retries(base_url, api, room):
    """Cada mensagem enviada 2 vezes ao mesmo tempo (cliente refazendo): N criadas, N repetidas."""
    messages = 15
    keys_ = [new_key() for _ in range(messages)]
    results = run_concurrently(
        base_url,
        messages * 2,
        lambda c, i: send(c, room["id"], text=f"msg {i // 2}", key=keys_[i // 2]),
    )

    statuses = [r.status_code for r in results]
    assert statuses.count(201) == messages
    assert statuses.count(200) == messages

    # as duas respostas de cada chave apontam para a mesma mensagem
    for k in range(messages):
        pair = results[2 * k], results[2 * k + 1]
        assert pair[0].json() == pair[1].json()

    stored = fetch_all_messages(api, room["id"])
    assert [m["seq"] for m in stored] == list(range(1, messages + 1))
