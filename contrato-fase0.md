# Contrato Técnico: Chat Distribuído

Documento da Fase 0. Define o que P1 (backend/Redis) e P2 (SSE/infra) esperam um do outro.
Qualquer mudança aqui deve ser combinada entre os dois e commitada neste arquivo.

## 1. Versões

| Item | Versão |
|---|---|
| Python | 3.15.2 |
| Flask | 3.1.3 |
| redis-py | 8.12.1 |
| Redis (imagem) | `redis:8.12-alpine` |
| Servidor | gunicorn 27 + worker `gevent` |
| Docker | _(preencher com a versão instalada)_ |
| Kubernetes / cluster | Minikube _(preencher versão)_ |



## 2. Variáveis de ambiente

| Variável | Padrão | Uso |
|---|---|---|
| `REDIS_HOST` | `localhost` | No K8s: `redis` (nome do Service) |
| `REDIS_PORT` | `6379` | |
| `HISTORY_SIZE` | `A decidir` | Tamanho máximo do histórico por sala |
| `PRESENCE_TIMEOUT` | `A decidir` | Segundos sem heartbeat até marcar offline |
| `HEARTBEAT_INTERVAL` | `A decidir` | Segundos entre heartbeats (usado pelo front) |
| `IDEMPOTENCY_TTL` | `A decidir` | TTL das chaves de idempotência (segundos) |

## 3. Formato JSON

### 3.1 Sala

```json
{"id": "a1b2c3", "name": "Geral", "created_at": 1733300000}
```

- ID: 6 caracteres hexadecimais (`uuid4().hex[:6]`).
- `created_at`: timestamp Unix em segundos.

### 3.2 Mensagem

```json
{
  "msg_id": 12,
  "seq": 12,
  "room_id": "a1b2c3",
  "user": "felipe",
  "text": "oi",
  "ts": 1733300123,
  "deleted": false
}
```

Mensagem apagada (tombstone): mantém `id`, `seq`, `room_id`, `user` e `ts`, e muda:

```json
{"deleted": true, "text": null, "delete_seq": 15}
```

`id = seq`. O `delete_seq` é o seq do evento de exclusão (ver seção 6).

### 3.3 Erro (formato único)

```json
{"error": "forbidden", "message": "só o autor pode apagar"}
```

Códigos de `error`: `bad_request` (400), `forbidden` (403), `not_found` (404), `unprocessable` (422).

### 3.4 Limites de validação

| Campo | Máximo |
|---|---|
| Nome da sala | 50 caracteres |
| Usuário | 30 caracteres |
| Texto | 1000 caracteres |

Campos vazios ou ausentes retornam 400.

## 4. Rotas

### Salas

| Rota | Corpo | Resposta |
|---|---|---|
| `POST /rooms` | `{"name": "Geral"}` | 201 + sala |
| `GET /rooms` | n/a | 200 + `{"rooms": [sala, ...]}` |

### Mensagens

| Rota | Corpo / parâmetros | Resposta |
|---|---|---|
| `POST /rooms/{id}/messages` | `{"user": "ana", "text": "oi"}`; cabeçalho opcional `Idempotency-Key` | 201 mensagem nova; 200 repetição idempotente (mesma chave e mesmo corpo, devolve a mensagem original); 422 mesma chave com corpo diferente; 404 sala inexistente |
| `GET /rooms/{id}/messages?after_seq=N&limit=50` | `after_seq` padrão 0; `limit` padrão 50, máximo 200 | 200 + `{"messages": [...], "last_seq": 12}` |
| `DELETE /rooms/{id}/messages/{msg_id}?user=ana` | `user` na query string | 200 + tombstone; 403 se não for o autor; 404 se não existir |

Observações:

- A repetição idempotente **não** retorna 201. O teste de carga conta os 201 e compara com o número de mensagens armazenadas.
- DELETE de mensagem já apagada retorna 200 com o mesmo tombstone, sem gerar novo evento.
- `last_seq` é o maior seq retornado (ou o `after_seq` recebido, se a lista vier vazia).

### Presença

| Rota | Corpo | Resposta |
|---|---|---|
| `POST /rooms/{id}/heartbeat` | `{"user": "ana"}` | 200 + `{"ok": true}` |
| `GET /rooms/{id}/presence` | n/a | 200 + `{"users": ["ana", "bob"]}` |

O primeiro heartbeat de um usuário que não estava no ZSET publica o evento `presence` com `status: "online"`.

### Saúde

| Rota | Comportamento |
|---|---|
| `GET /healthz` | Liveness. Responde 200 **sem** consultar o Redis. |
| `GET /readyz` | Readiness. Faz `PING` no Redis; responde 200 ou 503. |

### SSE

`GET /rooms/{id}/events?after_seq=N` (ver seção 7).

## 5. Chaves do Redis

| Chave | Tipo | Conteúdo |
|---|---|---|
| `rooms` | ZSET | membro = id da sala, score = `created_at` |
| `room:{id}` | HASH | `name`, `created_at` |
| `room:{id}:seq` | STRING | contador global da sala (`INCR`), compartilhado por mensagens e exclusões |
| `room:{id}:history` | ZSET | score = seq da mensagem, membro = JSON da mensagem |
| `room:{id}:presence` | ZSET | membro = usuário, score = timestamp do último heartbeat |
| `idem:{room}:{key}` | STRING com TTL | JSON `{"body_hash": "...", "message": {...}}` |

Canal Pub/Sub: `room:{id}:events`.

Racional do histórico como ZSET:

- `after_seq` = `ZRANGEBYSCORE key (N +inf`.
- Limite de tamanho = `ZREMRANGEBYRANK key 0 -(HISTORY_SIZE+1)`.
- Localizar a mensagem pelo seq (para o tombstone) = `ZRANGEBYSCORE key seq seq`.

## 6. Eventos e atomicidade

### 6.1 Formato do evento (payload do Pub/Sub)

```json
{"type": "message",  "seq": 12,   "data": { "...mensagem..." }}
{"type": "delete",   "seq": 15,   "data": {"id": 12, "room_id": "a1b2c3"}}
{"type": "presence", "seq": null, "data": {"user": "ana", "status": "online"}}
```

`status` de presença: `online` ou `offline`.

### 6.2 Regras de seq

- `msg_id = seq`.
- O **delete tem seq próprio**, obtido do mesmo `INCR` de `room:{id}:seq`. Se reaproveitasse o seq da mensagem original, um cliente reconectando com `Last-Event-ID` maior nunca receberia a exclusão.
- Consequência: a sequência de mensagens terá "buracos" onde houve exclusões. O teste de carga só envia mensagens, então a checagem de lacunas continua válida. Documentar no README.
- Eventos de **presença não têm seq**: não entram no histórico nem no replay.

### 6.3 Atomicidade (P1)

Cada operação abaixo roda em **um único script Lua** (`app/lua/`):

| Operação | Passos no script |
|---|---|
| Enviar mensagem | checar `idem:` (se houver chave) → `INCR seq` → `ZADD history` → `ZREMRANGEBYRANK` (limite) → `SET idem NX EX` → `PUBLISH` |
| Excluir mensagem | localizar no `history` → validar autoria → `INCR seq` (delete_seq) → reescrever entrada com `deleted: true` e `delete_seq` → `PUBLISH` |
| Expirar presença | `ZRANGEBYSCORE presence -inf (agora - PRESENCE_TIMEOUT)` → para cada usuário, `ZREM`; só publica `offline` se `ZREM` retornou 1 |

A verificação de presença roda em todas as réplicas; o retorno de `ZREM` garante que só uma publica o `offline`.

## 7. SSE (P2)

`GET /rooms/{id}/events` responde `Content-Type: text/event-stream`.

Formato de cada evento:

```
id: 12
event: message
data: {"id": 12, "seq": 12, ...}

```

- `id:` = `seq` do evento (omitido em eventos de presença).
- `event:` = `type` (`message`, `delete` ou `presence`).
- `data:` = apenas o campo `data` do evento, em JSON.

**Ponto de retomada:** `Last-Event-ID` (cabeçalho) tem prioridade sobre `after_seq` (query string). Sem nenhum dos dois, o servidor envia só eventos ao vivo.

**Replay:** ler `room:{id}:history` e, para cada entrada:

- emitir `message` se `seq > N`;
- emitir `delete` se `delete_seq > N`;
- ordenar tudo pelo seq do evento antes de enviar, e só depois seguir ao vivo.

Para não perder eventos na janela entre o replay e o ao vivo: assinar o canal primeiro, fazer o replay, e descartar eventos ao vivo com seq já enviado.

**Subscriber:** um único `PSUBSCRIBE room:*:events` por réplica, distribuindo para filas locais por conexão SSE (não abrir um pubsub por conexão).

**Cliente:** descarta eventos cujo `id` já foi recebido. Envia heartbeat a cada `HEARTBEAT_INTERVAL` segundos.

**Keep-alive:** enviar um comentário (`: ping`) a cada 15 segundos para manter a conexão aberta por proxies.

## 8. Comportamento se o Redis cair

Decisão: Redis como ponto único de falha (sem Sentinel).

- `/healthz` continua 200 (os pods não são reiniciados).
- `/readyz` retorna 503 (os pods saem do Service até o Redis voltar).
- Rotas de dados retornam 503 com `{"error": "unavailable", ...}`.
- O subscriber de Pub/Sub reconecta com backoff; o `EventSource` do navegador reconecta sozinho e o replay recupera os eventos perdidos (desde que o Redis não tenha perdido os dados).
- Sem persistência configurada, uma reinicialização do Redis apaga salas e histórico. Opcional: habilitar AOF no Deployment.

## 9. Responsabilidades

| Área | Dono |
|---|---|
| `routes/{rooms,messages,presence}.py`, `services/{messages,presence}.py`, `lua/`, `tests/` | P1 |
| `routes/events.py`, `services/pubsub.py`, `static/`, `k8s/`, `Dockerfile`, `scripts/` | P2 |
| `__init__.py`, `config.py`, `redis_client.py`, `keys.py`, `contrato.md`, `docker-compose.yml`, `requirements.txt` | Os dois |
