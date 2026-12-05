#!/usr/bin/env bash
# Demo do chat distribuido pela linha de comando (fluxo pedido na especificacao):
# cria sala, abre 2 SSE (uma em cada replica), envia por uma e confere na outra,
# exclui uma mensagem, manda heartbeat e espera o evento de offline.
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
tem_evento()   { grep -q "^event: $2" "$1"; }                    # arquivo tipo
tem_id()       { grep -q "^id: $2\$" "$1"; }                     # arquivo id
tem_delete()   { grep -A1 '^event: delete' "$1" | grep -q "\"id\": $2[,}]"; }
tem_presenca() { grep -A1 '^event: presence' "$1" | grep -q "\"user\": \"$2\", \"status\": \"$3\"\|\"status\": \"$3\", \"user\": \"$2\""; }

# ------------------------------------------------------------------

passo "0. Replicas"
for url in "$URL1" "$URL2"; do
    http GET "$url/readyz"
    if [ "$STATUS" = "200" ]; then
        ok "$url pronta"
    else
        falhou "$url nao respondeu (status $STATUS). Subiu o docker compose ou o port-forward?"
        exit 1
    fi
done

passo "1. Criar sala (pela replica 1)"
http POST "$URL1/rooms" '{"name": "demo"}'
SALA=$(id_texto)
[ "$STATUS" = "201" ] && [ -n "$SALA" ] && ok "sala criada: $SALA" || { falhou "nao criou a sala ($STATUS $CORPO)"; exit 1; }

passo "2. Abrir duas conexoes SSE, uma em cada replica"
curl -sN "$URL1/rooms/$SALA/events?after_seq=0" > "$TMP/sse1.txt" & PIDS+=($!)
curl -sN "$URL2/rooms/$SALA/events?after_seq=0" > "$TMP/sse2.txt" & PIDS+=($!)
esperar 5 grep -q '^retry:' "$TMP/sse1.txt" && ok "SSE 1 conectado em $URL1" || falhou "SSE 1 nao abriu"
esperar 5 grep -q '^retry:' "$TMP/sse2.txt" && ok "SSE 2 conectado em $URL2" || falhou "SSE 2 nao abriu"

passo "3. Enviar mensagens pela replica 1 e conferir que chegam na replica 2"
IDS=()
for texto in "oi, mandei pela replica 1" "essa aqui vai ser apagada"; do
    http POST "$URL1/rooms/$SALA/messages" "{\"user\": \"ana\", \"text\": \"$texto\"}"
    MSG=$(id_numero)
    IDS+=("$MSG")
    if [ "$STATUS" = "201" ]; then ok "ana enviou (id $MSG): $texto"; else falhou "envio deu $STATUS: $CORPO"; fi
done
for msg in "${IDS[@]}"; do
    esperar 5 tem_id "$TMP/sse2.txt" "$msg" && ok "mensagem $msg chegou no SSE da replica 2" || falhou "mensagem $msg NAO chegou na replica 2"
    esperar 5 tem_id "$TMP/sse1.txt" "$msg" && ok "mensagem $msg chegou no SSE da replica 1" || falhou "mensagem $msg NAO chegou na replica 1"
done
info "evento recebido na replica 2:"
grep -A2 "^id: ${IDS[0]}\$" "$TMP/sse2.txt" | sed 's/^/         /'

passo "4. Excluir uma mensagem"
APAGAR=${IDS[1]}
http DELETE "$URL1/rooms/$SALA/messages/$APAGAR?user=bob"
[ "$STATUS" = "403" ] && ok "bob tentou apagar a mensagem da ana: 403 (so o autor apaga)" || falhou "esperava 403, veio $STATUS"
http DELETE "$URL1/rooms/$SALA/messages/$APAGAR?user=ana"
[ "$STATUS" = "200" ] && ok "ana apagou a mensagem $APAGAR (tombstone)" || falhou "exclusao deu $STATUS: $CORPO"
esperar 5 tem_delete "$TMP/sse2.txt" "$APAGAR" && ok "evento delete chegou na replica 2" || falhou "delete NAO chegou na replica 2"
esperar 5 tem_delete "$TMP/sse1.txt" "$APAGAR" && ok "evento delete chegou na replica 1" || falhou "delete NAO chegou na replica 1"

passo "5. Heartbeats e evento de offline"
for i in 1 2 3; do
    http POST "$URL2/rooms/$SALA/heartbeat" '{"user": "bob"}'
    [ "$STATUS" = "200" ] || falhou "heartbeat $i deu $STATUS"
    [ "$i" -lt 3 ] && sleep 2
done
ok "bob mandou 3 heartbeats pela replica 2"
esperar 5 tem_presenca "$TMP/sse1.txt" bob online && ok "online do bob chegou na replica 1" || falhou "online NAO chegou na replica 1"
esperar 5 tem_presenca "$TMP/sse2.txt" bob online && ok "online do bob chegou na replica 2" || falhou "online NAO chegou na replica 2"

info "bob parou de mandar heartbeat, esperando o timeout (30s)..."
INICIO=$SECONDS
until tem_presenca "$TMP/sse1.txt" bob offline && tem_presenca "$TMP/sse2.txt" bob offline; do
    if [ $((SECONDS - INICIO)) -ge 45 ]; then break; fi
    printf '\r       %2ds' $((SECONDS - INICIO))
    sleep 1
done
printf '\r'
tem_presenca "$TMP/sse1.txt" bob offline && ok "offline do bob chegou na replica 1 (~$((SECONDS - INICIO))s)" || falhou "offline NAO chegou na replica 1"
tem_presenca "$TMP/sse2.txt" bob offline && ok "offline do bob chegou na replica 2" || falhou "offline NAO chegou na replica 2"
N1=$(grep -A1 '^event: presence' "$TMP/sse1.txt" | grep -c '"status": "offline"')
N2=$(grep -A1 '^event: presence' "$TMP/sse2.txt" | grep -c '"status": "offline"')
[ "$N1" = "1" ] && [ "$N2" = "1" ] && ok "um offline so em cada SSE (so uma replica publicou)" || falhou "offline repetido: $N1 e $N2"

passo "Resultado"
if [ "$FALHAS" -eq 0 ]; then
    printf '  \033[32mtudo certo\033[0m\n'
else
    printf '  \033[31m%d verificacao(oes) falharam\033[0m\n' "$FALHAS"
fi
exit $((FALHAS > 0))
