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

O contrato técnico entre os dois integrantes (formato JSON, chaves do Redis, eventos, regras de seq) está em [`contrato.md`](contrato.md).

## Versões

| Item | Versão |
|---|---|
| Python | 3.12.16 (imagem `python:3.12.16-slim`) |
| Flask | 3.1.3 |
| redis-py | 8.2.0 |
| Redis | 8.12 (imagem `redis:8.12-alpine`) |
| Servidor | gunicorn 27.0.1 com worker gevent 26.9.0 |
| Docker | 29.10.1 |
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
| Deployment `chat` | `k8s/chat-deployment.yaml` | 2 réplicas; readiness em `/readyz`, liveness em `/healthz`; `requests.cpu: 100m` (base do cálculo do HPA) |
| Service `chat` | `k8s/chat-service.yaml` | `NodePort`, porta 80 → 5000; ponto de entrada dos clientes |
| HPA `chat` | `k8s/chat-hpa.yaml` | 2 a 5 réplicas, alvo de 70% de CPU |
| Deployment `redis` | `k8s/redis-deployment.yaml` | 1 réplica num Pod próprio, estratégia `Recreate`, AOF ligado |
| Service `redis` | `k8s/redis-service.yaml` | `ClusterIP`; a aplicação acessa o Redis pelo nome `redis` |
| ConfigMap `chat-config` | `k8s/configmap.yaml` | Endereço do Redis, tamanho do histórico, timeouts |

Algumas escolhas:

- **O Redis não fica no Pod do chat (sidecar).** Se ficasse, cada réplica teria o seu próprio Redis e o estado deixaria de ser compartilhado.
- **Estratégia `Recreate` no Redis.** Numa atualização o Pod antigo é removido antes de o novo subir, para nunca existirem dois Redis com estados diferentes ao mesmo tempo.
- **As duas probes testam coisas diferentes.** A readiness consulta o Redis: se ele cair, os pods saem do Service, mas continuam vivos. A liveness não consulta o Redis. Se consultasse, uma queda do Redis faria o Kubernetes reiniciar todos os pods do chat sem que o problema fosse deles.

### Por que Minikube

O enunciado deixava a escolha entre kind, k3s e Minikube. Ficamos com o Minikube porque:

- roda local e sem custo, em cima do Docker Desktop que já usávamos para o compose (Windows e Linux);
- comporta várias réplicas do Flask mesmo com um nó só, que é o que o projeto precisa;
- tem o `metrics-server` como addon (`minikube addons enable metrics-server`), necessário para o HPA, sem instalar nada à parte;
- `minikube image build` coloca a imagem direto no cluster, sem precisar de registry;
- `minikube service` expõe o Service para o navegador com um comando.

O k3s é mais pensado para Linux (no Windows precisaria de uma VM ou do WSL). O kind serviria, mas o metrics-server teria que ser instalado e configurado manualmente.

## Backend

_(seções a preencher pelo P1)_

### Arquitetura do backend

_(a preencher)_

### Chaves do Redis

_(a preencher)_

### Atomicidade no envio

_(a preencher)_

### Idempotência

_(a preencher)_

### Presença

_(a preencher)_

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
- **O replay lê o histórico inteiro.** A exclusão ganha um seq próprio (maior que o da mensagem), então uma mensagem antiga pode ter um delete novo que o cliente ainda não viu. Por consequência, a sequência das mensagens tem "buracos" onde houve exclusões.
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
| `/readyz` (readiness) | Responde 503: os pods saem do Service até o Redis voltar |
| Rotas da API | Respondem 503 com `{"error": "unavailable", ...}` |
| Conexões SSE abertas | Ficam abertas sem receber nada. Quando o Redis volta, o subscriber de cada réplica percebe a reconexão e fecha todas as conexões; o navegador reconecta com `Last-Event-ID` e recebe pelo replay o que perdeu |
| Worker de presença | Registra um aviso e tenta de novo a cada ciclo |

**Persistência dos dados:**

- **Kubernetes:** o Redis grava com AOF num volume `emptyDir`. Se só o container do Redis reiniciar, os dados voltam. Se o Pod for apagado ou recriado, o volume vai junto e salas e histórico se perdem. Para não perder, seria preciso um PersistentVolume.
- **docker compose:** um `docker compose stop`/`start` mantém os dados (o Redis salva um snapshot ao desligar e volta no mesmo container). Um `docker compose down` apaga.

Testamos os casos acima no cluster: apagando o Pod do Redis, os pods do chat não reiniciaram e o sistema voltou a funcionar (sem os dados antigos); matando só o processo do Redis, o container reiniciou no mesmo Pod e o histórico voltou pelo AOF.

## Demonstração pela linha de comando

O `scripts/demo.sh` executa o fluxo completo usando duas réplicas:

1. cria uma sala;
2. abre duas conexões SSE, uma em cada réplica;
3. envia mensagens por uma e confere que chegaram na outra;
4. exclui uma mensagem e confere o evento `delete` nas duas;
5. manda heartbeats e espera o evento de offline.

```bash
bash scripts/demo.sh                                # padrão: localhost:5001 e localhost:5002
bash scripts/demo.sh http://host:porta http://host:porta
```

Funciona com o docker compose (que já expõe as duas portas) e com o Kubernetes (com os dois `kubectl port-forward` da seção acima). Precisa só de bash e curl; no Windows, usar o Git Bash.

## Testes automatizados

_(a preencher pelo P1)_
