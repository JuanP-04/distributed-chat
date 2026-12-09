#!/usr/bin/env bash
# Demo do chat distribuido pela linha de comando (fluxo pedido na especificacao):
# cria sala, abre 2 SSE (uma em cada replica), envia pela replica 1 e confere na 2,
# exclui a mensagem, manda heartbeats e espera o evento de offline.
# Cada evento e conferido na replica oposta a que recebeu a requisicao.
#
# uso: ./scripts/demo.sh [URL_REPLICA_1] [URL_REPLICA_2]
# padrao: http://localhost:5001 e http://localhost:5002
#   - docker compose: chat-1 e chat-2 ja ficam nessas portas
#   - kubernetes: kubectl port-forward pod/<pod-1> 5001:5000 e pod/<pod-2> 5002:5000
# so precisa de bash e curl (sem jq)

set -u

URL1=${1:-http://localhost:5001}
URL2=${2:-http://localhost:5002}
TMP=$(mktemp -d)
PIDS=()
FALHAS=0

limpar() {
    # mata os curl do SSE que ficaram rodando em background
    for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null; done
    rm -rf "${TMP:?}"
}
trap limpar EXIT

passo()  { printf '\n\033[1m%s\033[0m\n' "$1"; }
ok()     { printf '  \033[32m[OK]\033[0m %s\n' "$1"; }
falhou() { printf '  \033[31m[FALHOU]\033[0m %s\n' "$1"; FALHAS=$((FALHAS + 1)); }
info()   { printf '       %s\n' "$1"; }

# http METODO URL [CORPO] -> deixa a resposta em $CORPO e o codigo em $STATUS
http() {
    local args=(-s -w '\n%{http_code}' -X "$1" "$2" -H 'Content-Type: application/json')
    [ -n "${3:-}" ] && args+=(-d "$3")
    local resp
    resp=$(curl "${args[@]}")
    STATUS=${resp##*$'\n'}
    CORPO=${resp%$'\n'*}
}

# esperar SEGUNDOS comando... -> repete o comando ate dar certo ou estourar o tempo
esperar() {
    local fim=$((SECONDS + $1))
    shift
    until "$@"; do
        [ "$SECONDS" -ge "$fim" ] && return 1
        sleep 0.5
    done
}

# campo "id" do JSON da resposta (sem jq: o Flask devolve tudo numa linha so)
id_texto()  { sed -n 's/.*"id": *"\([^"]*\)".*/\1/p' <<< "$CORPO"; }
id_numero() { sed -n 's/.*"id": *\([0-9]*\).*/\1/p' <<< "$CORPO"; }

# olha o arquivo onde o curl do SSE ta escrevendo
tem_id()       { grep -q "^id: $2\$" "$1"; }
tem_delete()   { grep -A1 '^event: delete' "$1" | grep -q "\"id\": $2[,}]"; }
tem_presenca() { grep -A1 '^event: presence' "$1" | grep -q "\"user\": \"$2\", \"status\": \"$3\"\|\"status\": \"$3\", \"user\": \"$2\""; }

# ------------------------------------------------------------------

passo "0. Replicas"
for url in "$URL1" "$URL2"; do
    http GET "$url/readyz"
    if [ "$STATUS" != "200" ]; then
        falhou "$url nao respondeu (status $STATUS). Subiu o docker compose ou o port-forward?"
        exit 1
    fi
done
ok "as duas replicas responderam ($URL1 e $URL2)"

passo "1. Criar sala (pela replica 1)"
http POST "$URL1/rooms" '{"name": "demo"}'
SALA=$(id_texto)
[ "$STATUS" = "201" ] && [ -n "$SALA" ] && ok "sala criada: $SALA" || { falhou "nao criou a sala ($STATUS $CORPO)"; exit 1; }

passo "2. Abrir duas conexoes SSE, uma em cada replica"
curl -sN "$URL1/rooms/$SALA/events?after_seq=0" > "$TMP/sse1.txt" & PIDS+=($!)
curl -sN "$URL2/rooms/$SALA/events?after_seq=0" > "$TMP/sse2.txt" & PIDS+=($!)
if esperar 5 grep -q '^retry:' "$TMP/sse1.txt" && esperar 5 grep -q '^retry:' "$TMP/sse2.txt"; then
    ok "SSE aberto na replica 1 e na replica 2"
else
    falhou "SSE nao abriu nas duas replicas"; exit 1
fi

passo "3. Enviar pela replica 1 e receber na replica 2"
http POST "$URL1/rooms/$SALA/messages" '{"user": "ana", "text": "oi, mandei pela replica 1"}'
MSG=$(id_numero)
[ "$STATUS" = "201" ] && ok "ana enviou a mensagem $MSG pela replica 1" || falhou "envio deu $STATUS: $CORPO"
if esperar 5 tem_id "$TMP/sse2.txt" "$MSG"; then
    ok "mensagem $MSG chegou no SSE da replica 2"
    grep -A2 "^id: $MSG\$" "$TMP/sse2.txt" | sed 's/^/         /'
else
    falhou "mensagem $MSG NAO chegou na replica 2"
fi

passo "4. Excluir pela replica 1 e receber na replica 2"
http DELETE "$URL1/rooms/$SALA/messages/$MSG?user=ana"
[ "$STATUS" = "200" ] && ok "ana apagou a mensagem $MSG (tombstone)" || falhou "exclusao deu $STATUS: $CORPO"
esperar 5 tem_delete "$TMP/sse2.txt" "$MSG" && ok "evento delete chegou na replica 2" || falhou "delete NAO chegou na replica 2"

passo "5. Heartbeats pela replica 2 e offline na replica 1"
for i in 1 2; do
    http POST "$URL2/rooms/$SALA/heartbeat" '{"user": "bruno"}'
    [ "$STATUS" = "200" ] || falhou "heartbeat $i deu $STATUS"
    [ "$i" -lt 2 ] && sleep 2
done
ok "bruno mandou 2 heartbeats pela replica 2"

info "bruno parou de mandar heartbeat, esperando o timeout (30s)..."
INICIO=$SECONDS
until tem_presenca "$TMP/sse1.txt" bruno offline; do
    if [ $((SECONDS - INICIO)) -ge 45 ]; then break; fi
    printf '\r       %2ds' $((SECONDS - INICIO))
    sleep 1
done
printf '\r'
tem_presenca "$TMP/sse1.txt" bruno offline && ok "offline do bruno chegou na replica 1 (~$((SECONDS - INICIO))s)" || falhou "offline NAO chegou na replica 1"

passo "Resultado"
if [ "$FALHAS" -eq 0 ]; then
    printf '  \033[32mtudo certo\033[0m\n'
else
    printf '  \033[31m%d verificacao(oes) falharam\033[0m\n' "$FALHAS"
fi
exit $((FALHAS > 0))
