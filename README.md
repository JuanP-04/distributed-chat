# Chat Distribuído

Projeto final de Sistemas Distribuídos: plataforma de chat em tempo real com Flask, Redis, Docker e Kubernetes.

A aplicação roda em várias réplicas ao mesmo tempo, todas ligadas ao mesmo Redis. Uma mensagem enviada a uma réplica chega em tempo real (via SSE) a quem está conectado em qualquer outra réplica. O mesmo vale para exclusões e para a lista de usuários online.

```
Clientes (navegador / curl)
            |
      Service "chat"
        /        \
 Pod chat-1    Pod chat-2     (Deployment + HPA)
        \        /
      Service "redis"
            |
        Pod redis
```

## Versões

| Item | Versão |
|---|---|
| Python | 3.12.16 (imagem `python:3.12.16-slim`) |
| Flask | 3.1.3 |
| redis-py | 8.2.0 |
| Redis | 8.12 (imagem `redis:8.12-alpine`) |
| Servidor | gunicorn 27.0.1 com worker gevent 26.9.0 |
| Docker | 29.7.2 |
| Minikube | v1.39.0 (driver `docker`) |
| Kubernetes | v1.37.0 (kubectl v1.36.1) |

## Como rodar localmente (docker compose)

```bash
docker compose up --build
```

Sobem três containers: o Redis e duas cópias da aplicação, cada uma numa porta:

- http://localhost:5001 (`chat-1`)
- http://localhost:5002 (`chat-2`)

As duas apontam para o mesmo Redis (`REDIS_HOST=redis`, o nome do serviço na rede do compose). Abrindo uma aba em cada porta, na mesma sala, dá para ver a mensagem de uma aparecer na outra.

Para parar: `docker compose down`.

## Como rodar no Kubernetes (Minikube)

Pré-requisitos: Docker, Minikube e kubectl.

```bash
minikube start --driver=docker
minikube addons enable metrics-server     # o HPA precisa das métricas de CPU

minikube image build -t distributed-chat:1.0 .
kubectl apply -f k8s/
kubectl get pods,svc,hpa
```

A imagem é construída direto dentro do Minikube, por isso o Deployment usa `imagePullPolicy: Never` (não existe registry). Depois de mudar o código, é só rodar o `minikube image build` de novo e `kubectl rollout restart deploy/chat`.

**Acesso pelo Service** (as conexões são distribuídas entre os pods):

```bash
minikube service chat --url
```

No Windows com o driver `docker` esse comando abre um túnel e precisa ficar com o terminal aberto enquanto a URL estiver em uso.

**Duas abas em pods diferentes.** Pelo Service não dá para escolher o pod, então para a demonstração cada aba fala com um pod direto:

```bash
kubectl get pods -l app=chat
kubectl port-forward pod/<pod-1> 5001:5000
kubectl port-forward pod/<pod-2> 5002:5000      # em outro terminal
```

E abre http://localhost:5001 e http://localhost:5002, como no modo local.

**Logs de cada réplica:** `kubectl logs <pod>`. Ao subir, cada uma registra `Pub/Sub inscrito em room:*:events`.

Para remover tudo: `kubectl delete -f k8s/`.

### Recursos no cluster

| Recurso | Arquivo | Detalhes |
|---|---|---|
| Deployment `chat` | `k8s/chat-deployment.yaml` | 2 réplicas; startup e liveness em `/healthz`, readiness em `/readyz` (Redis respondendo e Pub/Sub inscrito); `requests.cpu: 100m` (base do cálculo do HPA) |
| Service `chat` | `k8s/chat-service.yaml` | `NodePort`, porta 80 → 5000; ponto de entrada dos clientes |
| HPA `chat` | `k8s/chat-hpa.yaml` | 2 a 5 réplicas, alvo de 70% de CPU. O Deployment declara `replicas: 2`, então um novo `kubectl apply -f k8s/` volta para 2 mesmo que o HPA tenha subido; evite reaplicar durante uma demonstração de escalonamento |
| Deployment `redis` | `k8s/redis-deployment.yaml` | 1 réplica num Pod próprio, estratégia `Recreate`, AOF ligado |
| Service `redis` | `k8s/redis-service.yaml` | `ClusterIP`; a aplicação acessa o Redis pelo nome `redis` |
| ConfigMap `chat-config` | `k8s/configmap.yaml` | Endereço do Redis, tamanho do histórico, timeouts |

Algumas escolhas:

- **O Redis não fica no Pod do chat (sidecar).** Se ficasse, cada réplica teria o seu próprio Redis e o estado deixaria de ser compartilhado.
- **Estratégia `Recreate` no Redis.** Numa atualização o Pod antigo é removido antes de o novo subir, para nunca existirem dois Redis com estados diferentes ao mesmo tempo.
- **As duas probes testam coisas diferentes.** A readiness consulta o Redis: se ele cair, os pods saem do Service, mas continuam vivos. A liveness não consulta o Redis. Se consultasse, uma queda do Redis faria o Kubernetes reiniciar todos os pods do chat sem que o problema fosse deles.
- **Startup probe.** Na primeira subida do cluster, com a CPU disputada, o worker do gunicorn levou mais de 40 s para responder, e a liveness reiniciou o pod antes de ele terminar de subir. A `startupProbe` dá até 60 s para a subida, e só depois disso as outras duas probes começam a valer. Com o cluster já aquecido, o pod fica pronto em ~15 s.

### Por que Minikube

O enunciado deixava a escolha entre kind, k3s e Minikube. Ficamos com o Minikube porque:

- roda local e sem custo, em cima do Docker Desktop que já usávamos para o compose (Windows e Linux);
- comporta várias réplicas do Flask mesmo com um nó só, que é o que o projeto precisa;
- tem o `metrics-server` como addon (`minikube addons enable metrics-server`), necessário para o HPA, sem instalar nada à parte;
- `minikube image build` coloca a imagem direto no cluster, sem precisar de registry;
- `minikube service` expõe o Service para o navegador com um comando.

O k3s é mais pensado para Linux (no Windows precisaria de uma VM ou do WSL). O kind serviria, mas o metrics-server teria que ser instalado e configurado manualmente.

## Backend

### Arquitetura do backend

As réplicas do Flask **não guardam estado**: salas, mensagens, contadores, presença e chaves de idempotência ficam todos no Redis. Por isso qualquer réplica atende qualquer requisição, e o Kubernetes pode criar ou matar pods à vontade. A única coisa em memória são as filas das conexões SSE abertas naquela réplica.

O código é dividido em três camadas:

| Camada | Onde | O que faz |
|---|---|---|
| Rotas | `app/routes/` | Lê e valida a requisição (`app/validation.py`), chama o serviço e monta a resposta |
| Serviços | `app/services/` | Regras de negócio. Funções puras que recebem o cliente Redis, sem thread nem estado global, e por isso dá para testar direto |
| Scripts Lua | `app/lua/` | As operações que precisam ser atômicas (criação de sala, envio, exclusão, heartbeat e expiração de presença) |

As threads em segundo plano (worker de presença e subscriber do Pub/Sub) ficam em `app/workers/`, separadas da lógica.

**Erros.** Os serviços só lançam exceções (`ValidationError`, `ForbiddenError`, `NotFoundError`, `UnprocessableError`, em `app/errors.py`), e os handlers do `create_app` transformam tudo em JSON no formato `{"error": "...", "message": "..."}`, inclusive 404, 405 e 500. Se o Redis estiver fora, qualquer `RedisError` vira 503 `unavailable`.

**Rotas da API:**

| Rota | Resposta |
|---|---|
| `POST /rooms` `{"name"}` | 201 + sala (`id` de 6 caracteres hexadecimais) |
| `GET /rooms` | 200 + `{"rooms": [...]}` |
| `POST /rooms/{id}/messages` `{"user", "text"}` | 201 nova; 200 repetição idempotente; 422 mesma chave com outro corpo; 404 sala inexistente |
| `GET /rooms/{id}/messages?after_seq=N&limit=50` | 200 + `{"messages": [...], "last_seq": N}` (`limit` até 200) |
| `DELETE /rooms/{id}/messages/{msg_id}?user=ana` | 200 + tombstone; 403 se não for o autor; 404 se não existir |
| `POST /rooms/{id}/heartbeat` `{"user"}` | 200 + `{"ok": true}` |
| `GET /rooms/{id}/presence` | 200 + `{"users": [...]}` em ordem alfabética |

Validação: nome da sala até 50 caracteres, usuário até 30 e texto até 1000. Os campos passam por `strip()`, e vazios, de outro tipo ou com caracteres de controle retornam 400 (no texto, só quebra de linha e tab são aceitos). O corpo da requisição é limitado a `MAX_CONTENT_LENGTH` (64 KB por padrão); acima disso a resposta é 413.

`GET /config` devolve `{"heartbeat_interval": 10, "presence_timeout": 30}`; a interface usa o primeiro valor para saber de quanto em quanto tempo mandar o heartbeat.

**Variáveis de ambiente** (no ConfigMap e no `docker-compose.yml`; os padrões estão em `app/config.py`):

| Variável | Padrão | Efeito |
|---|---|---|
| `REDIS_HOST` / `REDIS_PORT` | `localhost` / `6379` | Onde está o Redis (no cluster, o nome do Service `redis`) |
| `HISTORY_SIZE` | 200 | Mensagens guardadas por sala |
| `PRESENCE_TIMEOUT` | 30 | Segundos sem heartbeat até o usuário ficar offline |
| `HEARTBEAT_INTERVAL` | 10 | Intervalo do heartbeat que a interface usa (via `/config`) |
| `PRESENCE_CHECK_INTERVAL` | 2 | Segundos entre as verificações de expiração |
| `IDEMPOTENCY_TTL` | 86400 | Vida da chave de idempotência, em segundos |
| `MAX_CONTENT_LENGTH` | 65536 | Tamanho máximo do corpo, em bytes |
| `START_PRESENCE_WORKER` | `true` | `false` desliga o worker de presença (usado nos testes locais) |

### Chaves do Redis

| Chave | Tipo | Conteúdo |
|---|---|---|
| `rooms` | ZSET | id das salas, com score = `created_at` (a listagem sai em ordem de criação) |
| `room:{id}` | HASH | `name` e `created_at` |
| `room:{id}:seq` | STRING | Contador da sala (`INCR`), compartilhado por mensagens e exclusões |
| `room:{id}:history` | ZSET | JSON de cada mensagem, com score = seq |
| `room:{id}:presence` | ZSET | Usuários online, com score = horário (do Redis) do último heartbeat |
| `idem:{room}:{key}` | STRING com TTL | `{"body_hash": ..., "message": {...}}` |
| `room:{id}:events` | canal Pub/Sub | Eventos `message`, `delete` e `presence` |

O histórico é um ZSET com o seq como score porque assim as três operações de que ele precisa são diretas:

- `after_seq`: `ZRANGEBYSCORE history (N +inf`;
- limite de tamanho: `ZREMRANGEBYRANK history 0 -(HISTORY_SIZE+1)` descarta as mais antigas;
- achar a mensagem para o tombstone: `ZRANGEBYSCORE history seq seq`.

### Atomicidade no envio

Enviar uma mensagem são vários passos: conferir a sala, conferir a idempotência, gerar o seq, gravar no histórico, cortar o histórico e publicar o evento. Se isso fosse feito em Python, com uma chamada ao Redis por passo, duas réplicas poderiam se intercalar, ou uma réplica poderia cair no meio, deixando a mensagem gravada sem o evento publicado (ou o contrário).

Por isso cada operação é **um script Lua** (`app/lua/send_message.lua` e companhia). O Redis executa um script por vez, do começo ao fim, então:

- cada mensagem recebe um seq único, sem lacunas nem repetições, não importa quantas réplicas estejam enviando ao mesmo tempo;
- "gravou no histórico" e "publicou o evento" nunca divergem;
- os eventos chegam no canal na mesma ordem do seq.

Escolhemos Lua em vez de `MULTI/EXEC` porque o envio e a exclusão precisam **decidir com base no que leram** (a chave de idempotência já existe? o usuário é o autor?). Num `MULTI` os comandos só rodam no `EXEC` e não dá para usar o resultado de um no outro. Seria preciso `WATCH` e tentar de novo em caso de conflito. No Lua a leitura, a decisão e a escrita são um passo só, e ainda numa única ida ao servidor.

Os cinco scripts:

| Script | Passos |
|---|---|
| `create_room.lua` | id livre? (senão devolve 0 e o serviço sorteia outro) → `HSET` da sala → `ZADD rooms` |
| `send_message.lua` | sala existe? → idempotência → `INCR seq` → `ZADD history` → `ZREMRANGEBYRANK` → `SET idem EX` → `PUBLISH message` |
| `delete_message.lua` | sala existe? → acha a mensagem → é o autor? → já apagada? (devolve sem publicar) → `INCR seq` → troca pelo tombstone (mesmo score) → `PUBLISH delete` |
| `heartbeat.lua` | sala existe? → `TIME` → `ZADD presence` → se o usuário é novo, `PUBLISH online` |
| `expire_presence.lua` | `TIME` → usuários vencidos → para cada um, `ZREM` e, se removeu, `PUBLISH offline` |

Os scripts não lançam erro por regra de negócio. Devolvem um status (`CREATED`, `REPLAY`, `CONFLICT`, `FORBIDDEN`...) que o serviço converte na exceção certa. Eles são carregados uma vez por processo (`app/lua_loader.py`) e chamados por `EVALSHA`.

**Exclusão (tombstone).** A mensagem não some do histórico: o JSON é trocado por `{"deleted": true, "text": null, "delete_seq": N}`, mantendo `id`, `user` e `ts`. Só o autor apaga (403 para os outros), e apagar de novo devolve o mesmo tombstone sem publicar outro evento. O delete ganha um **seq próprio** (`delete_seq`), tirado do mesmo contador. Se reaproveitasse o seq da mensagem, um cliente que reconectasse com `Last-Event-ID` maior que ele nunca receberia a exclusão. A consequência é que a sequência das mensagens tem buracos onde houve exclusões.

### Idempotência

O cliente pode mandar o cabeçalho `Idempotency-Key` no `POST /messages`. Se a requisição for repetida (retry depois de um timeout, duplo clique), a mensagem não é criada duas vezes:

| Situação | Resposta |
|---|---|
| Chave nova | 201 + mensagem nova; a chave é gravada em `idem:{room}:{key}` com TTL de 24 h (`IDEMPOTENCY_TTL`) |
| Mesma chave, mesmo corpo | 200 + a mensagem original (não cria outra, não consome seq) |
| Mesma chave, corpo diferente | 422 `unprocessable` |
| Sem chave | Sempre cria |

- O "corpo" é comparado por um hash SHA-256 de `user` e `text` calculado **depois** do `strip()`, então `" ana "` e `"ana"` são a mesma requisição.
- O enunciado sugere `SET NX` para requisições concorrentes com a mesma chave, mas como a checagem e a criação da chave estão dentro do `send_message.lua`, elas já são um passo só: duas requisições simultâneas com a mesma chave são serializadas pelo Redis, a primeira cria e a segunda encontra a chave. O `SET NX` separado só seria necessário se a checagem ficasse fora do script.
- A chave é por sala (a mesma chave em salas diferentes não conflita) e guarda a própria mensagem. A repetição devolve a mensagem **como foi criada**, mesmo que depois ela tenha sido apagada ou já tenha saído do histórico.
- A repetição responde 200, e não 201. Assim o teste de carga pode contar os 201 e comparar com as mensagens armazenadas.

### Presença

- **Heartbeat.** A interface manda `POST /rooms/{id}/heartbeat` a cada 10 s. O `heartbeat.lua` grava o usuário no ZSET `room:{id}:presence` com o horário atual como score. Se o `ZADD` devolver 1 (o usuário não estava lá), o mesmo script publica `{"user": ..., "status": "online"}`. Dois heartbeats simultâneos do mesmo usuário não geram dois `online`, porque só um `ZADD` devolve 1.
- **Expiração.** Cada réplica tem um worker (`app/workers/presence_worker.py`) que, a cada 2 s (`PRESENCE_CHECK_INTERVAL`), roda o `expire_presence.lua` em todas as salas. O script busca quem está há mais de 30 s (`PRESENCE_TIMEOUT`) sem heartbeat e faz `ZREM` de cada um. O `offline` é publicado **só pela réplica cujo `ZREM` removeu o usuário**: as outras recebem 0 e não publicam. Assim, mesmo com várias réplicas verificando ao mesmo tempo, sai um único `offline`.
- **Por que a busca e a remoção ficam no mesmo script.** Se fossem dois comandos em Python, um heartbeat que chegasse entre eles derrubaria um usuário ativo.
- **Relógio.** O score é o horário do **Redis** (`TIME`), tanto no heartbeat quanto no corte da expiração. Se cada pod usasse o próprio relógio, uma diferença entre eles poderia expirar usuários antes da hora.
- Com os valores padrão, o `offline` sai entre 30 e 32 s depois do último heartbeat. O `GET /presence` lê o ZSET, então um usuário vencido pode aparecer por até 2 s, até a próxima verificação.

## Tempo real com SSE

A entrega em tempo real usa Server-Sent Events: o cliente abre `GET /rooms/{id}/events` e o servidor mantém a resposta aberta (`Content-Type: text/event-stream`), escrevendo os eventos conforme acontecem. Não há polling.

Cada evento tem o `id` (o seq do evento), o tipo e o corpo em JSON:

```
id: 4
event: message
data: {"id": 4, "seq": 4, "room_id": "a1b2c3", "user": "ana", "text": "oi", "ts": 1796513056, "deleted": false}

id: 5
event: delete
data: {"id": 2, "room_id": "a1b2c3"}

event: presence
data: {"user": "bob", "status": "offline"}

: ping
```

Eventos de presença não têm `id`, porque não entram no histórico nem no replay. A cada 15 segundos sem eventos o servidor manda um comentário `: ping`, para a conexão não ser derrubada por inatividade.

### Caminho de uma mensagem

1. O cliente faz `POST /rooms/{id}/messages` em qualquer réplica.
2. A réplica executa um script Lua que, num passo só, atribui o seq, grava no histórico e faz `PUBLISH` no canal `room:{id}:events`.
3. Cada réplica tem **um único** `PSUBSCRIBE room:*:events` (`app/workers/pubsub_worker.py`), e não um por conexão. Quando chega um evento, ela coloca uma cópia na fila de cada conexão SSE aberta naquela sala (`app/services/pubsub.py`).
4. Cada conexão SSE (`app/routes/events.py`) tira os eventos da sua fila e escreve para o navegador.

### Reconexão e replay

O ponto de retomada vem, nesta ordem de prioridade:

1. do cabeçalho `Last-Event-ID`, que o navegador manda sozinho ao reconectar;
2. do parâmetro `?after_seq=N`, usado na primeira conexão;
3. sem nenhum dos dois, só eventos ao vivo.

Com um ponto de retomada N, o servidor reenvia tudo que veio depois de N e depois segue ao vivo:

- **A assinatura é feita antes do replay.** Se fosse depois, um evento publicado enquanto o histórico é lido não chegaria por nenhum dos dois caminhos. Como pode chegar em dobro (no replay e ao vivo), os eventos ao vivo com seq menor ou igual ao último enviado são descartados.
- **O replay lê o histórico inteiro.** A exclusão ganha um seq próprio (maior que o da mensagem), então uma mensagem antiga pode ter um delete novo que o cliente ainda não viu.
- O cliente também descarta eventos cujo `id` já recebeu.

A interface abre o stream com `after_seq=0`, e o replay já entrega o histórico com as exclusões. A lista de online é buscada de novo a cada reconexão, porque presença não tem replay.

### Detalhes de funcionamento

- **Servidor:** gunicorn com worker `gevent` (1 worker por pod, até 1000 conexões). Cada conexão SSE é uma greenlet, e não uma thread do sistema. O `create_app` roda dentro do worker (sem `--preload`), para que as threads de background também virem greenlets.
- **Cliente lento:** cada conexão tem uma fila de até 500 eventos. Se encher, a conexão é fechada e o navegador reconecta pelo replay, em vez de a réplica acumular memória.
- **Ao parar um pod**, as conexões SSE nunca terminam sozinhas, então o gunicorn espera só 5 s (`--graceful-timeout 5`) antes de encerrar. Os navegadores reconectam em outra réplica.

## Comportamento se o Redis cair

Decisão: o Redis é **ponto único de falha** (sem réplica nem Sentinel). O comportamento esperado durante uma queda:

| Parte | O que acontece |
|---|---|
| `/healthz` (liveness) | Continua 200: os pods do chat **não** são reiniciados |
| `/readyz` (readiness) | Responde 503: os pods saem do Service até o Redis voltar **e** o subscriber de Pub/Sub da réplica estar inscrito de novo |
| Rotas da API | Respondem 503 com `{"error": "unavailable", ...}` |
| Conexões SSE abertas | Ficam abertas sem receber nada (a interface continua mostrando "conectado"). Quando o Redis volta, o subscriber de cada réplica fecha todas as conexões a cada nova inscrição no canal, depois da primeira; o navegador reconecta com `Last-Event-ID` e recebe pelo replay o que perdeu. Isso também cobre quem reconectou antes de o subscriber reassinar (o `/events` aceita a conexão assim que o Redis responde, mas o worker pode estar esperando o backoff de até 10 s) |
| Novas conexões SSE | O `/events` responde 503 e o `EventSource` do navegador **não** tenta de novo (resposta diferente de 200 encerra o objeto). Por isso o `app.js` reabre o stream sozinho, depois de 3 s, passando o último seq recebido em `after_seq` |
| Worker de presença | Registra um aviso e tenta de novo a cada ciclo |
| Memória do Redis | No cluster ele roda com `--maxmemory 160mb --maxmemory-policy noeviction` (o limite do container é 256Mi): se encher, recusa escritas e a API responde 503, em vez de o container morrer por OOM |

**Persistência dos dados:**

- **Kubernetes:** o Redis grava com AOF (sincronizado a cada segundo, o padrão do Redis) num volume `emptyDir`. Se só o container do Redis reiniciar, os dados voltam, menos até ~1 s de escritas. Se o Pod for apagado ou recriado, o volume vai junto e salas e histórico se perdem. Para não perder, seria preciso um PersistentVolume.
- **docker compose:** um `docker compose stop`/`start` mantém os dados (o Redis salva um snapshot ao desligar e volta no mesmo container). Um `docker compose down` apaga.

**Perda de dados e abas abertas.** Se o Redis for recriado sem os dados (Pod apagado, `docker compose down`), as salas deixam de existir e o seq recomeça de 1. As abas que estavam abertas ficam tentando reconectar (o `/events` responde 404) e ainda guardam os ids antigos, então descartariam as mensagens novas. Depois de uma perda de dados, **é preciso recarregar a página** em todas as abas.

Testamos os casos acima no cluster: apagando o Pod do Redis, os pods do chat não reiniciaram e o sistema voltou a funcionar (sem os dados antigos); matando só o processo do Redis, o container reiniciou no mesmo Pod e o histórico voltou pelo AOF.

## Interface web

A própria aplicação serve a interface (`static/`, HTML e JavaScript puro, sem build): basta abrir `http://localhost:5001` (ou a URL do Service no cluster). O cabeçalho mostra o `host:porta` que serviu a página, o que ajuda a ver qual réplica é qual.

1. Digite o seu nome (até 30 caracteres) e crie uma sala ou clique numa da lista (o botão "atualizar" recarrega a lista).
2. Escreva e envie. A mensagem aparece pelo SSE, e não pela resposta do POST, então o remetente a vê chegar do mesmo jeito que os outros. O envio usa um `Idempotency-Key` e, se a rede falhar, repete até 3 vezes com a mesma chave.
3. Mensagens suas têm o botão "apagar" (vira "mensagem apagada" para todos). A coluna da direita mostra quem está online.

Comportamentos que vale conhecer:

- **O nome vale a partir da entrada na sala.** Editar o campo com a sala aberta não muda o usuário do heartbeat, do "(você)" nem dos botões "apagar"; só vale na próxima vez que entrar numa sala.
- **O intervalo do heartbeat vem do servidor** (`GET /config`, variável `HEARTBEAT_INTERVAL`).
- **Reconexão.** Em queda de rede o `EventSource` reconecta sozinho com `Last-Event-ID`. Se o servidor responder erro (por exemplo 503, com o Redis fora), o navegador desiste do objeto, e o `app.js` abre outro depois de 3 s, passando o último seq recebido em `after_seq`.
- Se `GET /rooms` falhar, a lista mostra "serviço indisponível" em vez de ficar vazia.
- Depois de o Redis perder os dados, recarregue a página (veja "Comportamento se o Redis cair").

## Demonstração pela linha de comando

O `scripts/demo.sh` executa o fluxo completo usando duas réplicas, conferindo cada evento na réplica oposta à que recebeu a requisição (9 verificações, ~35 s):

1. cria uma sala;
2. abre duas conexões SSE, uma em cada réplica;
3. envia uma mensagem pela réplica 1 e confere que chegou na réplica 2;
4. exclui a mensagem pela réplica 1 e confere o evento `delete` na réplica 2;
5. manda heartbeats pela réplica 2 e espera o evento de offline na réplica 1.

Os casos de borda (só o autor apaga, evento `online`, `offline` publicado uma vez só) ficam nos testes automatizados.

```bash
bash scripts/demo.sh                                # padrão: localhost:5001 e localhost:5002
bash scripts/demo.sh http://host:porta http://host:porta
```

Funciona com o docker compose (que já expõe as duas portas) e com o Kubernetes (com os dois `kubectl port-forward` da seção acima). Precisa só de bash e curl; no Windows, usar o Git Bash.

## Testes automatizados

Os testes usam pytest e falam com a aplicação **por HTTP de verdade** (`requests`), inclusive o SSE. Por isso os mesmos testes rodam em dois modos:

- **Local (padrão):** o próprio pytest sobe a aplicação num servidor HTTP em thread, ligada ao Redis em `localhost:6379`. Nesse modo o histórico é reduzido para 50 mensagens, para o limite ser testado sem precisar de milhares de envios, e o worker de presença fica desligado (os testes chamam a expiração diretamente).
- **Remoto:** com `CHAT_URL` definido, os testes vão para um servidor que já está no ar (docker compose ou cluster). Com `CHAT_URL_2` (outra réplica) roda também o teste entre réplicas. Os 6 testes que precisam acessar o Redis direto são pulados.

```bash
python -m venv .venv
.venv/Scripts/activate          # Linux: source .venv/bin/activate
pip install -r requirements-dev.txt     # requirements.txt é só a aplicação (a imagem Docker usa esse)

# modo local: só precisa do Redis
docker compose up -d redis
pytest

# contra as duas réplicas do docker compose
docker compose up -d --build
CHAT_URL=http://localhost:5001 CHAT_URL_2=http://localhost:5002 pytest

pytest -m load                  # só o teste de carga
pytest -m "not load"            # tudo menos o teste de carga
```

No modo local, as salas criadas pelos testes são apagadas do Redis no final. No modo remoto elas ficam no servidor, com nomes `pytest-*`, e a interface vai listá-las. Antes de apresentar, limpe o Redis (isso apaga **todos** os dados, e as abas abertas precisam ser recarregadas):

```bash
kubectl exec deploy/redis -- redis-cli FLUSHDB          # cluster
docker compose exec redis redis-cli FLUSHDB             # compose
```

**No Kubernetes.** O teste de carga deve usar a URL do Service, para as conexões serem distribuídas entre os pods. O teste entre réplicas usa um `port-forward` para cada pod:

```bash
minikube service chat --url                     # ex.: http://127.0.0.1:53210
CHAT_URL=http://127.0.0.1:53210 pytest

kubectl port-forward pod/<pod-1> 5001:5000      # em outro terminal
kubectl port-forward pod/<pod-2> 5002:5000      # em outro terminal
CHAT_URL=http://localhost:5001 CHAT_URL_2=http://localhost:5002 pytest -m "not load"
```

Se o `HISTORY_SIZE` do servidor não for o padrão (200), é preciso exportar o mesmo valor antes de rodar o pytest.

### O que cada arquivo testa

| Arquivo | Cobertura |
|---|---|
| `tests/test_api.py` | Saúde (`/healthz`, `/readyz`) e erros em JSON (404, 405); salas (formato, `strip`, acentos, validação); envio (seq por sala, limites, 404); leitura (`after_seq`, `limit`, `last_seq`, parâmetros inválidos, corte do histórico); exclusão (tombstone, `delete_seq` próprio, só o autor, apagar duas vezes, 404); presença (heartbeat, lista ordenada, expiração, horário do Redis, **10 threads expirando ao mesmo tempo e um único `offline` publicado**); SSE (cabeçalhos, eventos ao vivo, replay com `after_seq`, delete de mensagem antiga, prioridade do `Last-Event-ID`, 404 e 400); e, com `CHAT_URL_2`, mensagem, exclusão e presença indo de uma réplica para a outra |
| `tests/test_idempotency.py` | Mesma chave e mesmo corpo (200 com a original, sem consumir seq); corpo equivalente depois do `strip`; corpo diferente (422, nada gravado); sem chave e chave vazia; chaves diferentes; mesma chave em salas diferentes; chave longa demais; repetição depois da exclusão e depois de a mensagem sair do histórico; TTL; **concorrência**: 20 requisições simultâneas com a mesma chave (um 201, dezenove 200), com corpos diferentes (um 201, dezenove 422) e 15 mensagens enviadas em dobro ao mesmo tempo |
| `tests/test_load.py` | **Teste de carga** (detalhes abaixo) |

### Teste de carga

O `tests/test_load.py` dispara envios em paralelo (20 threads, cada uma com a sua conexão) e confere:

- todas as respostas são 201, e os seq devolvidos são exatamente `1..N`, **sem lacunas nem duplicatas**;
- o histórico guarda as `min(N, HISTORY_SIZE)` últimas, contíguas e sem repetição;
- **número de 201 = mensagens armazenadas** (+ as descartadas pelo limite do histórico, quando `N > HISTORY_SIZE`);
- cada mensagem guardada é idêntica à que o 201 dela devolveu.

São cinco cenários: dentro do limite do histórico; acima do limite (o dobro, por padrão); quatro salas ao mesmo tempo (cada uma com a sua sequência); e exclusões concorrendo com envios (mensagens e deletes juntos ocupam `1..N` sem buraco nem repetição); e, com vários clientes SSE abertos (repartidos entre as réplicas, se houver `CHAT_URL_2`), cada um recebe todos os eventos de uma rajada de envios, uma vez só e em ordem.

Variáveis: `LOAD_MESSAGES` (padrão: 2 × `HISTORY_SIZE`), `LOAD_WORKERS` (padrão 20) e `LOAD_SSE_CLIENTS` (padrão 6).

### Resultados

| Ambiente | Resultado |
|---|---|
| Local (pytest + Redis no Docker) | 88 passaram, 1 pulado (o teste entre réplicas, sem `CHAT_URL_2`), em ~5 s |
| docker compose, 2 réplicas (gunicorn + gevent) | 83 passaram, 6 pulados (acesso direto ao Redis), em ~7 s; carga: 400 envios com 20 threads em ~1,1 s |
| `scripts/demo.sh` no docker compose | As 9 verificações OK em ~35 s; `offline` em ~31 s |
| Minikube, `port-forward` para cada pod (`CHAT_URL` + `CHAT_URL_2`, sem carga) | 78 passaram, 6 pulados, em ~13 s, incluindo o teste entre réplicas |
| Minikube, pela URL do Service (`minikube service chat --url`) | 81 passaram, 7 pulados, em ~18 s; carga: 400 envios com 20 threads em ~1,7 s, distribuídos entre os 2 pods. O HPA subiu de 2 para 4 réplicas (CPU em 127% para um alvo de 70%) |
| `scripts/demo.sh` no Minikube (um `port-forward` por pod) | Todas as verificações OK; `offline` em ~33 s, publicado uma vez só |
