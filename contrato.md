# Contrato Técnico: Chat Distribuído
 
Documento da Fase 0. Define o que P1 (backend/Redis) e P2 (SSE/infra) esperam um do outro.
Qualquer mudança aqui deve ser combinada entre os dois e commitada neste arquivo.
 
## 1. Versões
 
| Item | Versão |
|---|---|
| Python | 3.12.16 (imagem `python:3.12.16-slim`) |
| Flask | 3.1.3 |
| redis-py | 8.2.0 |
| Redis (imagem) | `redis:8.12-alpine` |
| Servidor | gunicorn 27 + worker `gevent` (sem `--preload`) |
| Docker | 29.10.1 (Docker Desktop, backend WSL 2) |
| Kubernetes / cluster | Minikube v1.39.0 (driver `docker`), Kubernetes v1.37.0, kubectl v1.36.1 |
 
O manifesto do Redis no K8s (`k8s/redis-deployment.yaml`) deve usar a **mesma imagem** do `docker-compose.yml`. O `requirements.txt` deve refletir as versões desta tabela.
 
## 2. Variáveis de ambiente
 
| Variável | Padrão | Uso |
|---|---|---|
| `REDIS_HOST` | `localhost` | No K8s: `redis` (nome do Service) |
| `REDIS_PORT` | `6379` | |
| `HISTORY_SIZE` | `200` | Tamanho máximo do histórico por sala |
| `PRESENCE_TIMEOUT` | `30` | Segundos sem heartbeat até marcar offline |
| `PRESENCE_CHECK_INTERVAL` | `2` | Segundos entre verificações de expiração (aceita fracionário) |
| `START_PRESENCE_WORKER` | `true` | Liga o worker de expiração de presença; `false` nos testes |
| `HEARTBEAT_INTERVAL` | `10` | Segundos entre heartbeats (usado pelo front) |
| `IDEMPOTENCY_TTL` | `86400` | TTL das chaves de idempotência (segundos) |
 
Com `PRESENCE_TIMEOUT=30` e `PRESENCE_CHECK_INTERVAL=2`, o `offline` é detectado entre 30 e 32 segundos após o último heartbeat.
 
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
  "id": 12,
  "seq": 12,
  "room_id": "a1b2c3",
  "user": "ana",
  "text": "oi",
  "ts": 1733300123,
  "deleted": false
}
```
 
Mensagem apagada (tombstone): mantém `id`, `seq`, `room_id`, `user` e `ts`, e muda:
 
```json
{"deleted": true, "text": null, "delete_seq": 15}
```
 
`msg_id = seq`. O `delete_seq` é o seq do evento de exclusão (ver seção 6).
 
### 3.3 Erro (formato único)
 
```json
{"error": "forbidden", "message": "só o autor pode apagar"}
```
 
Códigos de `error`:
 
| `error` | HTTP |
|---|---|
| `bad_request` | 400 |
| `forbidden` | 403 |
| `not_found` | 404 |
| `method_not_allowed` | 405 |
| `unprocessable` | 422 |
| `internal_error` | 500 |
| `unavailable` | 503 |
 
Todas as respostas de erro (inclusive 404, 405 e 500) saem nesse formato, nunca em HTML. O JSON é emitido em UTF-8 (`ensure_ascii = False`), sem escapar acentos.
 
Implementação: `app/errors.py` define `ApiError` e as subclasses (`ValidationError`, `ForbiddenError`, `NotFoundError`, `UnprocessableError`); os serviços e rotas só lançam a exceção e os handlers do `create_app` formatam a resposta.
 
### 3.4 Limites de validação
 
| Campo | Máximo |
|---|---|
| Nome da sala | 50 caracteres |
| Usuário | 30 caracteres |
| Texto | 1000 caracteres |
 
Campos vazios, ausentes ou que não sejam string retornam 400. O corpo da requisição deve ser um objeto JSON (outro tipo retorna 400), e o `Content-Type` não é exigido.
 
**Normalização:** os campos de texto passam por `strip()` antes de validar e gravar (`" ana "` vira `"ana"`). O hash do corpo para idempotência é calculado **depois** da normalização, para que corpos equivalentes não gerem 422.
 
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
- O `GET /messages?after_seq=N` devolve apenas **mensagens** (com `deleted: true` quando já apagadas) cujo seq seja maior que N. Ele não informa exclusões de mensagens antigas; quem precisa receber exclusões perdidas usa o replay do SSE.
 
### Presença
 
| Rota | Corpo | Resposta |
|---|---|---|
| `POST /rooms/{id}/heartbeat` | `{"user": "ana"}` | 200 + `{"ok": true}` |
| `GET /rooms/{id}/presence` | n/a | 200 + `{"users": ["ana", "bob"]}` |
 
O heartbeat roda em `heartbeat.lua` (seção 6.3): grava o usuário no ZSET com o horário do Redis (`TIME`, ver seção 6.4) como score. Se o `ZADD` retornar 1 (membro novo), o usuário não estava online e o próprio script publica o evento `presence` com `status: "online"`. Sala inexistente retorna 404.
 
`GET /presence` lista os usuários do ZSET em ordem alfabética. Um usuário que já passou do timeout pode aparecer até a próxima verificação do worker (poucos segundos).
 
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
| `room:{id}:presence` | ZSET | membro = usuário, score = horário do Redis (`TIME`) do último heartbeat |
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
 
São **quatro scripts Lua**, um por arquivo em `app/lua/`. O Redis executa um script por vez, então cada um é atômico e serializa requisições concorrentes.
 
| Script | Passos |
|---|---|
| `send_message.lua` | checar se a sala existe → se houver `Idempotency-Key`: ler `idem:{room}:{key}` (mesmo hash → devolve a mensagem original; hash diferente → conflito) → `INCR seq` → `ZADD history` → `ZREMRANGEBYRANK` (limite) → `SET idem EX` (se houver chave) → `PUBLISH` |
| `delete_message.lua` | checar sala → localizar no `history` pelo seq → validar existência e **autoria** (antes de olhar se já foi apagada) → se já apagada, devolve o tombstone sem publicar → `INCR seq` (delete_seq) → `ZREM` da entrada antiga e `ZADD` do tombstone com o **mesmo score** (seq original) → `PUBLISH` |
| `heartbeat.lua` | checar sala → ler `TIME` → `ZADD presence` → se retornou 1 (membro novo), `PUBLISH online` |
| `expire_presence.lua` | ler `TIME` → `ZRANGEBYSCORE presence -inf (limite` → para cada usuário, `ZREM` e `PUBLISH offline` (só publica se o `ZREM` removeu) |
 
**Idempotência sem `SET NX`:** dentro do script a checagem e a criação são um passo só, então duas requisições concorrentes com a mesma chave são serializadas (a primeira cria, a segunda encontra a chave).
 
**Replay idempotente é a resposta original.** Um retry com a mesma `Idempotency-Key` devolve a mensagem como ela foi criada (HTTP 200), e não o estado atual dela. Se a mensagem foi apagada depois, o replay ainda traz `deleted: false`; as exclusões chegam ao cliente pelo evento `delete` do SSE. A chave guarda a própria mensagem até o TTL expirar, então o replay funciona mesmo que ela já tenha saído do histórico.
 
**Por que `heartbeat.lua`:** o `ZADD` sozinho já impede dois `online` duplicados (só um heartbeat simultâneo recebe 1). O script existe para que `ZADD` e `PUBLISH` sejam um passo só (uma queda entre os dois, em Python, deixaria o usuário no ZSET sem o `online` publicado) e para ler o `TIME` sem uma ida extra ao Redis.
 
**Por que `expire_presence.lua`:** com `ZRANGEBYSCORE` e `ZREM` separados no Python, um heartbeat chegando entre os dois derrubaria um usuário ativo. A verificação roda em todas as réplicas e, como cada usuário só é removido uma vez, só uma publica o `offline`.
 
**Retorno dos scripts:** nunca lançam erro por regra de negócio. Devolvem um par `[status, json]` (ou só o status, no heartbeat), e os serviços convertem em `NotFoundError`, `ForbiddenError` e `UnprocessableError`.
 
| Script | Status |
|---|---|
| `send_message.lua` | `CREATED`, `REPLAY`, `CONFLICT`, `NOT_FOUND` |
| `delete_message.lua` | `DELETED`, `ALREADY_DELETED`, `ROOM_NOT_FOUND`, `MSG_NOT_FOUND`, `FORBIDDEN` |
| `heartbeat.lua` | `OK`, `NOT_FOUND` |
| `expire_presence.lua` | lista dos usuários removidos |
 
**Cuidados no Lua:**
 
- `text` do tombstone e `seq` dos eventos de presença usam `cjson.null` (com `nil` o campo some do JSON).
- Para remover o tombstone antigo, usar a string exata lida do Redis, nunca um JSON remontado (o `cjson` não garante a ordem das chaves).
- Limites de score com microssegundos são montados com `string.format("%.6f", ...)`.
- Os scripts são carregados uma vez, por nome de arquivo, em `app/lua_loader.py` (`register_script` e `EVALSHA`), e chamados com `client=r`.
 
### 6.4 Relógio
 
A presença usa o horário do Redis (`TIME`, em segundos com microssegundos) tanto como score do heartbeat quanto no limite de expiração, para que diferenças de relógio entre os pods não expirem usuários antes da hora. O `ts` das mensagens (também do `TIME`, em segundos inteiros) é apenas informativo.
 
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
 
**Replay:** o P2 chama `services.messages.events_after(r, room_id, after_seq)`, que é responsabilidade do P1 e devolve a lista de eventos já no formato da seção 6.1, ordenada pelo seq do evento. Internamente, lê o histórico **inteiro** (`ZRANGE 0 -1`, no máximo `HISTORY_SIZE` entradas) e, para cada entrada:
 
- gera `message` se `seq > N`;
- gera `delete` se `delete_seq > N`.
 
O histórico é lido por inteiro porque o tombstone de uma mensagem antiga tem score baixo e não apareceria em um `ZRANGEBYSCORE (N`. O `events.py` apenas envia essa lista e depois segue ao vivo. Se o cliente estiver mais atrás do que o histórico guarda, perde o que já foi descartado pelo limite.
 
Para não perder eventos na janela entre o replay e o ao vivo: assinar o canal primeiro, fazer o replay, e descartar eventos ao vivo com seq já enviado.
 
**Subscriber:** um único `PSUBSCRIBE room:*:events` por réplica, distribuindo para filas locais por conexão SSE (não abrir um pubsub por conexão).
 
**Cliente:** descarta eventos cujo `id` já foi recebido. Envia heartbeat a cada `HEARTBEAT_INTERVAL` segundos.
 
**Keep-alive:** enviar um comentário (`: ping`) a cada 15 segundos para manter a conexão aberta por proxies.
 
## 8. Comportamento se o Redis cair
 
Decisão: Redis como ponto único de falha (sem Sentinel).
 
- `/healthz` continua 200 (os pods não são reiniciados).
- `/readyz` retorna 503 (os pods saem do Service até o Redis voltar).
- Rotas de dados retornam 503 com `{"error": "unavailable", ...}` (handler de `RedisError` no `create_app`).
- Dentro do gerador do SSE esse handler não vale, porque a resposta já começou: o `events.py` captura `RedisError`, encerra o stream e deixa o `EventSource` reconectar.
- O worker de presença captura `RedisError`, registra um aviso e tenta de novo no próximo ciclo (a thread não morre). Se o Redis perder os dados, a presença recomeça com os próximos heartbeats.
- O subscriber de Pub/Sub reconecta com backoff; o `EventSource` do navegador reconecta sozinho e o replay recupera os eventos perdidos (desde que o Redis não tenha perdido os dados).
- Sem persistência configurada, uma reinicialização do Redis apaga salas e histórico. Opcional: habilitar AOF no Deployment.
 
## 9. Responsabilidades
 
| Área | Dono |
|---|---|
| `routes/{rooms,messages,presence}.py`, `services/{rooms,messages,presence}.py`, `workers/presence_worker.py`, `validation.py`, `lua/`, `lua_loader.py`, `tests/` | P1 |
| `routes/events.py`, `services/pubsub.py`, `workers/pubsub_worker.py`, `static/`, `k8s/`, `Dockerfile`, `scripts/` | P2 |
| `__init__.py`, `config.py`, `errors.py`, `redis_client.py`, `keys.py`, `docs/contrato.md`, `docker-compose.yml`, `requirements.txt` | Os dois |
 
Estrutura de `services/`:
 
| Arquivo | Conteúdo |
|---|---|
| `rooms.py` | `create_room`, `list_rooms`, `room_exists` |
| `messages.py` | enviar, listar, apagar e `events_after` (replay) |
| `presence.py` | heartbeat, listar presença e `expire_room` / `expire_all_rooms` (funções puras: recebem o cliente Redis, sem thread nem estado global) |
| `pubsub.py` | lógica do subscriber único por réplica e fan-out para as conexões SSE |
 
### Workers em background
 
O ciclo de vida das threads fica em `app/workers/`, separado da lógica em `services/`, para que os testes chamem os serviços diretamente e não iniciem threads.
 
- `presence_worker.py` (P1): `threading.Thread(daemon=True)` que, a cada `PRESENCE_CHECK_INTERVAL` segundos, chama `presence.expire_all_rooms`. Começa com `sleep` (não consulta o Redis na subida), captura `RedisError` (Redis fora do ar) e `Exception` (para a thread não morrer em silêncio). Iniciado no `create_app` quando `START_PRESENCE_WORKER=true`, com o cliente Redis pego de `app.extensions["redis"]` (não há `current_app` fora de requisição).
- `pubsub_worker.py` (P2): mesmo padrão para o subscriber `PSUBSCRIBE room:*:events`.
 
Sob o gunicorn com worker `gevent`, as threads viram greenlets porque o monkey-patch é aplicado ao iniciar o worker. Isso exige que o `create_app` rode **dentro do worker**, portanto **não usar `--preload`**. Com mais de um worker do gunicorn (ou várias réplicas), cada um tem o seu loop de presença; é seguro, porque o `expire_presence.lua` garante que só um publica cada `offline`.
 
Logging: o `create_app` chama `logging.basicConfig(level=INFO)` para que os `logger.info` dos workers apareçam em `docker logs` e `kubectl logs`.
 