// tempo real vem todo pelo EventSource (SSE); o fetch e so pra enviar coisas

// intervalo do heartbeat: o servidor informa em GET /config (HEARTBEAT_INTERVAL); 10 s e o plano B
let heartbeatMs = 10000;

const $ = (id) => document.getElementById(id);
const esperar = (ms) => new Promise((ok) => setTimeout(ok, ms));

let salaAtual = null;
let usuario = ""; // nome fixado ao entrar na sala; editar o campo depois so vale na proxima entrada
let fonte = null; // EventSource da sala aberta
let timerHeartbeat = null;
let idsVistos = new Set();
let ultimoSeq = 0;
let online = new Set();

// mostra a replica que serviu a pagina, ajuda a ver que sao 2 copias
$("servidor").textContent = "servidor: " + location.host;
$("nome").value = localStorage.getItem("nome") || "";

function nomeDigitado() {
  return $("nome").value.trim();
}

async function carregarConfig() {
  try {
    const { heartbeat_interval } = await api("GET", "/config");
    if (heartbeat_interval > 0) heartbeatMs = heartbeat_interval * 1000;
  } catch (err) {
    // mantem o padrao
  }
}

async function api(metodo, caminho, corpo, headers = {}) {
  const opcoes = { method: metodo, headers: { ...headers } };
  if (corpo !== undefined) {
    opcoes.headers["Content-Type"] = "application/json";
    opcoes.body = JSON.stringify(corpo);
  }
  const resp = await fetch(caminho, opcoes);
  const dados = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(dados.message || "erro " + resp.status);
  return dados;
}

function novaChave() {
  // randomUUID so existe em https/localhost; no minikube (http + IP) precisa do plano B
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return Date.now() + "-" + Math.random().toString(16).slice(2);
}

// ---------- salas

async function carregarSalas() {
  let rooms;
  try {
    ({ rooms } = await api("GET", "/rooms"));
  } catch (err) {
    // Redis fora do ar (503) ou servidor inalcancavel: avisa em vez de deixar a lista vazia
    $("erro-salas").textContent = "serviço indisponível, tente atualizar em instantes";
    return;
  }
  $("erro-salas").textContent = "";
  const ul = $("lista-salas");
  ul.replaceChildren();
  for (const sala of rooms) {
    const li = document.createElement("li");
    li.textContent = sala.name;
    li.title = "id " + sala.id;
    if (salaAtual && sala.id === salaAtual.id) li.classList.add("ativa");
    li.onclick = () => entrar(sala);
    ul.append(li);
  }
}

$("atualizar-salas").onclick = carregarSalas;

$("form-sala").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const sala = await api("POST", "/rooms", { name: $("nome-sala").value });
    $("nome-sala").value = "";
    entrar(sala);
  } catch (err) {
    alert(err.message);
  }
};

// ---------- entrar na sala

function entrar(sala) {
  if (!nomeDigitado()) {
    alert("Digite seu nome antes de entrar");
    return;
  }
  usuario = nomeDigitado();
  localStorage.setItem("nome", usuario);

  if (fonte) fonte.close();
  clearInterval(timerHeartbeat);

  salaAtual = sala;
  idsVistos = new Set();
  ultimoSeq = 0;
  online = new Set();
  $("mensagens").replaceChildren();
  $("lista-online").replaceChildren();
  $("titulo-sala").textContent = sala.name;
  $("texto").disabled = false;
  $("enviar").disabled = false;
  $("texto").focus();
  carregarSalas();

  // after_seq=0: o replay ja traz o historico inteiro, com os deletes
  abrirStream(0);

  heartbeat();
  timerHeartbeat = setInterval(heartbeat, heartbeatMs);
}

function abrirStream(afterSeq) {
  const sala = salaAtual;
  fonte = new EventSource(`/rooms/${sala.id}/events?after_seq=${afterSeq}`);

  fonte.addEventListener("message", (e) => {
    if (eventoNovo(e)) mostrarMensagem(JSON.parse(e.data));
  });
  fonte.addEventListener("delete", (e) => {
    if (eventoNovo(e)) marcarApagada(JSON.parse(e.data).id);
  });
  fonte.addEventListener("presence", (e) => atualizarPresenca(JSON.parse(e.data)));

  fonte.onopen = () => {
    $("status").textContent = "conectado";
    // presenca nao entra no replay, entao busca a lista toda a cada (re)conexao
    carregarOnline(sala);
  };

  fonte.onerror = () => {
    $("status").textContent = "reconectando...";
    // queda de rede o navegador reconecta sozinho (com Last-Event-ID).
    // mas se o servidor responder erro (ex: 503) ele desiste, ai reabre na mao
    if (fonte.readyState === EventSource.CLOSED && salaAtual === sala) {
      setTimeout(() => {
        if (salaAtual === sala) abrirStream(ultimoSeq);
      }, 3000);
    }
  };
}

// o cliente ignora id que ja recebeu (pode repetir depois de reconectar)
function eventoNovo(e) {
  const seq = Number(e.lastEventId);
  if (idsVistos.has(seq)) return false;
  idsVistos.add(seq);
  ultimoSeq = Math.max(ultimoSeq, seq);
  return true;
}

// ---------- mensagens

function mostrarMensagem(msg) {
  const li = document.createElement("li");
  li.id = "msg-" + msg.id;

  const autor = document.createElement("b");
  autor.textContent = msg.user + ": ";
  const texto = document.createElement("span");
  texto.className = "texto";
  // textContent e nao innerHTML, senao da pra injetar html pelo chat
  texto.textContent = msg.text;
  li.append(autor, texto);

  if (msg.user === usuario) {
    const btn = document.createElement("button");
    btn.className = "apagar";
    btn.textContent = "apagar";
    btn.onclick = () => apagar(msg.id);
    li.append(btn);
  }

  const lista = $("mensagens");
  lista.append(li);
  if (msg.deleted) marcarApagada(msg.id);
  lista.scrollTop = lista.scrollHeight;
}

function marcarApagada(id) {
  const li = $("msg-" + id);
  if (!li) return; // a mensagem ja saiu do historico
  li.classList.add("apagada");
  li.querySelector(".texto").textContent = "mensagem apagada";
  const btn = li.querySelector(".apagar");
  if (btn) btn.remove();
}

$("form-msg").onsubmit = async (e) => {
  e.preventDefault();
  const texto = $("texto").value;
  if (!texto.trim()) return;
  $("texto").value = "";

  // mesma chave em todas as tentativas: se a primeira chegou e so a resposta
  // se perdeu, o servidor devolve a mesma mensagem em vez de duplicar
  const chave = novaChave();
  for (let tentativa = 1; tentativa <= 3; tentativa++) {
    try {
      await api(
        "POST",
        `/rooms/${salaAtual.id}/messages`,
        { user: usuario, text: texto },
        { "Idempotency-Key": chave }
      );
      return; // a mensagem aparece quando chegar pelo SSE
    } catch (err) {
      // TypeError = falha de rede, vale tentar de novo. erro HTTP (400, 404...) nao
      if (!(err instanceof TypeError) || tentativa === 3) {
        alert("Não foi possível enviar: " + err.message);
        $("texto").value = texto;
        return;
      }
      await esperar(1000 * tentativa);
    }
  }
};

async function apagar(id) {
  try {
    await api("DELETE", `/rooms/${salaAtual.id}/messages/${id}?user=${encodeURIComponent(usuario)}`);
  } catch (err) {
    alert(err.message);
  }
}

// ---------- presenca

async function heartbeat() {
  try {
    await api("POST", `/rooms/${salaAtual.id}/heartbeat`, { user: usuario });
  } catch (err) {
    // se falhar o proximo tenta de novo, nao precisa avisar
  }
}

async function carregarOnline(sala) {
  try {
    const { users } = await api("GET", `/rooms/${sala.id}/presence`);
    if (salaAtual !== sala) return;
    online = new Set(users);
    desenharOnline();
  } catch (err) {
    // tenta de novo na proxima reconexao
  }
}

function atualizarPresenca(p) {
  if (p.status === "online") online.add(p.user);
  else online.delete(p.user);
  desenharOnline();
}

function desenharOnline() {
  const ul = $("lista-online");
  ul.replaceChildren();
  for (const user of [...online].sort()) {
    const li = document.createElement("li");
    li.textContent = user === usuario ? user + " (você)" : user;
    ul.append(li);
  }
}

carregarConfig();
carregarSalas();
