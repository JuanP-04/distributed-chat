"""Testes da API REST: salas, mensagens, exclusão (tombstone), presença, saúde e SSE."""
import re
import threading

import pytest
import requests

from app import keys
from app.services import presence as presence_service
from app.services import pubsub
from conftest import fetch_all_messages, open_sse, read_sse, send, track_room


def assert_error(resp: requests.Response, status: int, code: str) -> dict:
    assert resp.status_code == status, resp.text
    assert resp.headers["Content-Type"].startswith("application/json")
    body = resp.json()
    assert body["error"] == code
    assert isinstance(body["message"], str) and body["message"]
    return body


# ---------------------------------------------------------------- saúde e erros


def test_healthz(api):
    resp = api.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_readyz(api):
    resp = api.get("/readyz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ready"}


def test_unknown_route_returns_json_404(api):
    assert_error(api.get("/nao-existe"), 404, "not_found")


def test_method_not_allowed_returns_json_405(api):
    assert_error(api.put("/rooms", json={"name": "x"}), 405, "method_not_allowed")


# ---------------------------------------------------------------- salas


def test_create_room(make_room):
    room = make_room("  Geral  ")  # make_room já confere o 201
    assert set(room) == {"id", "name", "created_at"}
    assert re.fullmatch(r"[0-9a-f]{6}", room["id"])
    assert room["name"] == "Geral"  # strip
    assert isinstance(room["created_at"], int)


def test_list_rooms_contains_created_room(api, room):
    resp = api.get("/rooms")
    assert resp.status_code == 200
    rooms = resp.json()["rooms"]
    assert room in rooms


def test_room_name_with_accents_is_kept(api, make_room):
    room = make_room("Conversa sobre Ação")
    assert room["name"] == "Conversa sobre Ação"
    # ensure_ascii = False: o acento sai em UTF-8, sem ç
    assert "Ação".encode("utf-8") in api.get("/rooms").content


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": ""},
        {"name": "   "},
        {"name": 123},
        {"name": None},
        {"name": "x" * 51},
        ["Geral"],
        "Geral",
    ],
    ids=["ausente", "vazio", "so-espacos", "numero", "null", "longo", "lista", "string"],
)
def test_create_room_invalid_body(api, body):
    assert_error(api.post("/rooms", json=body), 400, "bad_request")


def test_create_room_invalid_json(api):
    resp = api.post("/rooms", data="{nao é json", headers={"Content-Type": "application/json"})
    assert_error(resp, 400, "bad_request")


def test_create_room_without_content_type(api):
    # o Content-Type não é exigido
    resp = api.post("/rooms", data='{"name": "pytest-sem-header"}')
    assert resp.status_code == 201
    track_room(resp.json()["id"])


def test_room_name_max_length_is_accepted(api, make_room):
    assert make_room("x" * 50)["name"] == "x" * 50


# ---------------------------------------------------------------- envio de mensagens


def test_send_message(api, room):
    resp = send(api, room["id"], user=" ana ", text=" oi ")
    assert resp.status_code == 201
    msg = resp.json()
    assert set(msg) == {"id", "seq", "room_id", "user", "text", "ts", "deleted"}
    assert msg["id"] == msg["seq"] == 1
    assert msg["room_id"] == room["id"]
    assert msg["user"] == "ana" and msg["text"] == "oi"  # strip
    assert isinstance(msg["ts"], int)
    assert msg["deleted"] is False


def test_seq_is_sequential_per_room(api, make_room):
    a, b = make_room(), make_room()
    assert [send(api, a["id"]).json()["seq"] for _ in range(3)] == [1, 2, 3]
    # cada sala tem o próprio contador
    assert send(api, b["id"]).json()["seq"] == 1
    assert send(api, a["id"]).json()["seq"] == 4


def test_send_message_room_not_found(api):
    assert_error(send(api, "ffffff0"), 404, "not_found")


@pytest.mark.parametrize(
    "body",
    [
        {"text": "oi"},
        {"user": "ana"},
        {"user": "", "text": "oi"},
        {"user": "ana", "text": "   "},
        {"user": "ana", "text": 10},
        {"user": "a" * 31, "text": "oi"},
        {"user": "ana", "text": "x" * 1001},
        [],
    ],
    ids=["sem-user", "sem-text", "user-vazio", "text-espacos", "text-numero",
         "user-longo", "text-longo", "lista"],
)
def test_send_message_invalid_body(api, room, body):
    assert_error(api.post(f"/rooms/{room['id']}/messages", json=body), 400, "bad_request")
    # nada foi gravado nem consumiu seq
    assert send(api, room["id"]).json()["seq"] == 1


def test_send_message_max_lengths_are_accepted(api, room):
    resp = send(api, room["id"], user="u" * 30, text="t" * 1000)
    assert resp.status_code == 201


# ---------------------------------------------------------------- leitura do histórico


def test_get_messages(api, room):
    sent = [send(api, room["id"], text=f"m{i}").json() for i in range(1, 6)]

    resp = api.get(f"/rooms/{room['id']}/messages")
    assert resp.status_code == 200
    body = resp.json()
    assert body["messages"] == sent
    assert body["last_seq"] == 5


def test_get_messages_after_seq_and_limit(api, room):
    for i in range(1, 6):
        send(api, room["id"], text=f"m{i}")

    body = api.get(f"/rooms/{room['id']}/messages", params={"after_seq": 2}).json()
    assert [m["seq"] for m in body["messages"]] == [3, 4, 5]
    assert body["last_seq"] == 5

    body = api.get(f"/rooms/{room['id']}/messages", params={"after_seq": 1, "limit": 2}).json()
    assert [m["seq"] for m in body["messages"]] == [2, 3]
    assert body["last_seq"] == 3


def test_get_messages_empty_returns_after_seq(api, room):
    body = api.get(f"/rooms/{room['id']}/messages", params={"after_seq": 7}).json()
    assert body == {"messages": [], "last_seq": 7}


def test_get_messages_room_not_found(api):
    assert_error(api.get("/rooms/ffffff0/messages"), 404, "not_found")


@pytest.mark.parametrize(
    "params",
    [{"after_seq": -1}, {"after_seq": "abc"}, {"limit": 0}, {"limit": 201}, {"limit": "x"}],
    ids=["after-negativo", "after-texto", "limit-zero", "limit-acima", "limit-texto"],
)
def test_get_messages_invalid_params(api, room, params):
    assert_error(api.get(f"/rooms/{room['id']}/messages", params=params), 400, "bad_request")


def test_history_keeps_only_last_history_size(api, room, history_size):
    total = history_size + 5
    for i in range(total):
        assert send(api, room["id"], text=f"m{i}").status_code == 201

    stored = fetch_all_messages(api, room["id"])
    # as mais antigas foram descartadas, e o seq continua de onde parou
    assert [m["seq"] for m in stored] == list(range(6, total + 1))
    assert send(api, room["id"]).json()["seq"] == total + 1


# ---------------------------------------------------------------- exclusão (tombstone)


def test_delete_message_creates_tombstone(api, room):
    original = send(api, room["id"], user="ana", text="apagar").json()

    resp = api.delete(f"/rooms/{room['id']}/messages/{original['id']}", params={"user": "ana"})
    assert resp.status_code == 200
    tomb = resp.json()
    assert tomb["deleted"] is True
    assert tomb["text"] is None
    # mantém id, seq, room_id, user e ts
    for field in ("id", "seq", "room_id", "user", "ts"):
        assert tomb[field] == original[field]
    # o delete ganha seq próprio, do mesmo contador
    assert tomb["delete_seq"] == 2

    # o histórico guarda o tombstone no lugar da mensagem
    assert api.get(f"/rooms/{room['id']}/messages").json()["messages"] == [tomb]
    # a próxima mensagem pula o seq consumido pelo delete (buraco na sequência)
    assert send(api, room["id"]).json()["seq"] == 3


def test_delete_message_only_author(api, room):
    msg = send(api, room["id"], user="ana").json()
    resp = api.delete(f"/rooms/{room['id']}/messages/{msg['id']}", params={"user": "bob"})
    assert_error(resp, 403, "forbidden")
    # continua intacta e não consumiu seq
    assert api.get(f"/rooms/{room['id']}/messages").json()["messages"] == [msg]
    assert send(api, room["id"]).json()["seq"] == 2


def test_delete_message_twice_is_idempotent(api, room):
    msg = send(api, room["id"], user="ana").json()
    url = f"/rooms/{room['id']}/messages/{msg['id']}"
    first = api.delete(url, params={"user": "ana"})
    second = api.delete(url, params={"user": "ana"})
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    # o segundo delete não gerou outro evento (nem consumiu seq)
    assert send(api, room["id"]).json()["seq"] == 3


def test_delete_already_deleted_by_other_user_is_forbidden(api, room):
    msg = send(api, room["id"], user="ana").json()
    url = f"/rooms/{room['id']}/messages/{msg['id']}"
    api.delete(url, params={"user": "ana"})
    # autoria é checada antes de olhar se já foi apagada
    assert_error(api.delete(url, params={"user": "bob"}), 403, "forbidden")


def test_delete_message_not_found(api, room):
    send(api, room["id"])
    assert_error(api.delete(f"/rooms/{room['id']}/messages/99", params={"user": "ana"}), 404, "not_found")


def test_delete_message_room_not_found(api):
    assert_error(api.delete("/rooms/ffffff0/messages/1", params={"user": "ana"}), 404, "not_found")


def test_delete_message_requires_user(api, room):
    msg = send(api, room["id"]).json()
    assert_error(api.delete(f"/rooms/{room['id']}/messages/{msg['id']}"), 400, "bad_request")
    assert_error(api.delete(f"/rooms/{room['id']}/messages/{msg['id']}", params={"user": "  "}), 400, "bad_request")


def test_delete_message_non_integer_id(api, room):
    assert_error(api.delete(f"/rooms/{room['id']}/messages/abc", params={"user": "ana"}), 404, "not_found")


# ---------------------------------------------------------------- presença


def test_heartbeat_and_presence(api, room):
    for user in ("bob", "ana", "bob"):
        resp = api.post(f"/rooms/{room['id']}/heartbeat", json={"user": user})
        assert resp.status_code == 200
        assert resp.json() == {"ok": True}

    resp = api.get(f"/rooms/{room['id']}/presence")
    assert resp.status_code == 200
    # ordem alfabética e sem repetir o bob
    assert resp.json() == {"users": ["ana", "bob"]}


def test_presence_empty_room(api, room):
    assert api.get(f"/rooms/{room['id']}/presence").json() == {"users": []}


def test_heartbeat_room_not_found(api):
    assert_error(api.post("/rooms/ffffff0/heartbeat", json={"user": "ana"}), 404, "not_found")
    assert_error(api.get("/rooms/ffffff0/presence"), 404, "not_found")


@pytest.mark.parametrize("body", [{}, {"user": ""}, {"user": "a" * 31}, ["ana"]],
                         ids=["sem-user", "vazio", "longo", "lista"])
def test_heartbeat_invalid_body(api, room, body):
    assert_error(api.post(f"/rooms/{room['id']}/heartbeat", json=body), 400, "bad_request")


@pytest.mark.redis
def test_expire_presence(api, room, r):
    api.post(f"/rooms/{room['id']}/heartbeat", json={"user": "ana"})

    # dentro do timeout continua online
    assert presence_service.expire_room(r, room["id"], 30) == []
    assert api.get(f"/rooms/{room['id']}/presence").json() == {"users": ["ana"]}

    # timeout 0: o último heartbeat já ficou para trás
    assert presence_service.expire_room(r, room["id"], 0) == ["ana"]
    assert api.get(f"/rooms/{room['id']}/presence").json() == {"users": []}


@pytest.mark.redis
def test_presence_uses_redis_time(api, room, r):
    api.post(f"/rooms/{room['id']}/heartbeat", json={"user": "ana"})
    score = r.zscore(keys.room_presence(room["id"]), "ana")
    seconds, micros = r.time()
    assert abs((seconds + micros / 1_000_000) - score) < 5


@pytest.mark.redis
def test_expire_all_rooms(api, make_room, r):
    a, b = make_room(), make_room()
    api.post(f"/rooms/{a['id']}/heartbeat", json={"user": "ana"})
    api.post(f"/rooms/{b['id']}/heartbeat", json={"user": "bob"})

    expired = presence_service.expire_all_rooms(r, 0)
    assert expired[a["id"]] == ["ana"]
    assert expired[b["id"]] == ["bob"]


@pytest.mark.redis
def test_concurrent_expire_publishes_offline_once(api, base_url, room, r):
    """Várias réplicas checando ao mesmo tempo: só uma remove e publica o offline."""
    with open_sse(base_url, room["id"]) as stream:
        api.post(f"/rooms/{room['id']}/heartbeat", json={"user": "ana"})
        online = read_sse(stream, 1)
        assert online[0]["data"] == {"user": "ana", "status": "online"}

        workers = 10
        barrier = threading.Barrier(workers)
        results: list[list[str]] = []
        lock = threading.Lock()

        def expire():
            barrier.wait()
            removed = presence_service.expire_room(r, room["id"], 0)
            with lock:
                results.append(removed)

        threads = [threading.Thread(target=expire) for _ in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert sorted(results, key=len) == [[]] * (workers - 1) + [["ana"]]

        # uma mensagem depois serve de marcador: tudo que chegou antes dela
        # tem que ser exatamente um offline
        send(api, room["id"])
        events = read_sse(stream, 100, until=lambda e: e["event"] == "message")
        assert [e["event"] for e in events] == ["presence", "message"]
        assert events[0]["data"] == {"user": "ana", "status": "offline"}


# ---------------------------------------------------------------- SSE


def test_sse_headers_and_live_events(api, base_url, room):
    with open_sse(base_url, room["id"]) as stream:
        assert stream.status_code == 200
        assert stream.headers["Content-Type"].startswith("text/event-stream")
        assert stream.headers["Cache-Control"] == "no-cache"

        msg = send(api, room["id"], user="ana", text="ao vivo").json()
        api.post(f"/rooms/{room['id']}/heartbeat", json={"user": "bob"})
        api.delete(f"/rooms/{room['id']}/messages/{msg['id']}", params={"user": "ana"})

        events = read_sse(stream, 3)

    assert events[0] == {"id": 1, "event": "message", "data": msg}
    # presença vai sem id
    assert events[1] == {"id": None, "event": "presence", "data": {"user": "bob", "status": "online"}}
    assert events[2] == {"id": 2, "event": "delete", "data": {"id": 1, "room_id": room["id"]}}


def test_sse_replay_after_seq(api, base_url, room):
    for i in range(1, 4):
        send(api, room["id"], user="ana", text=f"m{i}")
    api.delete(f"/rooms/{room['id']}/messages/2", params={"user": "ana"})

    with open_sse(base_url, room["id"], after_seq=0) as stream:
        events = read_sse(stream, 4)

    assert [(e["id"], e["event"]) for e in events] == [
        (1, "message"), (2, "message"), (3, "message"), (4, "delete"),
    ]
    # no replay a mensagem 2 já vem como tombstone, e o delete vem depois
    assert events[1]["data"]["deleted"] is True
    assert events[3]["data"] == {"id": 2, "room_id": room["id"]}


def test_sse_replay_delete_of_old_message(api, base_url, room):
    """Cliente já viu a mensagem 1, mas não o delete dela (que tem seq maior)."""
    for i in range(1, 4):
        send(api, room["id"], user="ana", text=f"m{i}")
    api.delete(f"/rooms/{room['id']}/messages/1", params={"user": "ana"})
    send(api, room["id"], user="ana", text="m5")

    with open_sse(base_url, room["id"], after_seq=3) as stream:
        events = read_sse(stream, 2)

    assert [(e["id"], e["event"]) for e in events] == [(4, "delete"), (5, "message")]
    assert events[0]["data"]["id"] == 1


def test_sse_last_event_id_has_priority(api, base_url, room):
    for i in range(1, 4):
        send(api, room["id"], text=f"m{i}")

    with open_sse(base_url, room["id"], after_seq=0, last_event_id=2) as stream:
        events = read_sse(stream, 1)
        assert events[0]["id"] == 3

        # depois do replay segue ao vivo, sem repetir nada
        send(api, room["id"], text="m4")
        assert read_sse(stream, 1)[0]["id"] == 4


def test_sse_room_not_found(base_url):
    resp = open_sse(base_url, "ffffff0")
    assert_error(resp, 404, "not_found")
    resp = open_sse(base_url, "ffffff0", after_seq=0)
    assert_error(resp, 404, "not_found")


@pytest.mark.parametrize("params", [{"after_seq": -1}, {"after_seq": "x"}, {"last_event_id": "abc"}],
                         ids=["negativo", "texto", "last-event-id-texto"])
def test_sse_invalid_resume_point(base_url, room, params):
    assert_error(open_sse(base_url, room["id"], **params), 400, "bad_request")


@pytest.mark.redis  # chama fechar_todas() no mesmo processo do servidor, só vale no modo local
def test_fechar_todas_ends_streams_and_client_resumes(api, base_url, room):
    """Pub/Sub reassinou (ou o Redis caiu): o stream é encerrado e o cliente retoma pelo replay."""
    send(api, room["id"], text="antes")
    with open_sse(base_url, room["id"], after_seq=0) as stream:
        assert read_sse(stream, 1)[0]["id"] == 1

        pubsub.fechar_todas()
        assert read_sse(stream, 1) == []  # o servidor fechou a conexão

    # publicada com o cliente desconectado: só chega pelo replay
    send(api, room["id"], text="durante a queda")
    with open_sse(base_url, room["id"], last_event_id=1) as stream:
        events = read_sse(stream, 1)
    assert [e["id"] for e in events] == [2]
    assert events[0]["data"]["text"] == "durante a queda"


# ---------------------------------------------------------------- entre réplicas (CHAT_URL_2)


def test_cross_replica_message_delete_and_presence(api, base_url_2, room):
    """Envia pela réplica 1 e confere tudo chegando na réplica 2."""
    with open_sse(base_url_2, room["id"]) as stream:
        msg = send(api, room["id"], user="ana", text="pela réplica 1").json()
        api.delete(f"/rooms/{room['id']}/messages/{msg['id']}", params={"user": "ana"})
        api.post(f"/rooms/{room['id']}/heartbeat", json={"user": "ana"})
        events = read_sse(stream, 3)

    assert [e["event"] for e in events] == ["message", "delete", "presence"]
    assert events[0]["data"] == msg

    other = requests.get(f"{base_url_2}/rooms/{room['id']}/messages", timeout=10).json()
    assert other["messages"][0]["deleted"] is True
    presence = requests.get(f"{base_url_2}/rooms/{room['id']}/presence", timeout=10).json()
    assert presence == {"users": ["ana"]}
