const $ = (s) => document.querySelector(s);
const chat = $("#chat"), input = $("#input"), form = $("#composer");
const modeSel = $("#mode"), webBox = $("#web"), sendBtn = $("#send");
const welcomeHTML = $("#welcome").outerHTML;

let conversationId = null;
let busy = false;

const md = (text) => DOMPurify.sanitize(marked.parse(text));
// Los enlaces de las respuestas se abren fuera (navegador), no dentro de Mimir.
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A" && /^https?:/i.test(node.getAttribute("href") || "")) {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
});

function setThinking(on, label) {
  document.querySelectorAll(".core").forEach((c) => c.classList.toggle("thinking", on));
  $("#status").textContent = label || (on ? "Procesando…" : "En línea");
}

function addMessage(role, content) {
  $("#welcome")?.remove();
  const el = document.createElement("div");
  el.className = `msg ${role}`;
  el.innerHTML = `<div class="who">${role === "user" ? "Tú" : "M"}</div><div class="body"></div>`;
  const body = el.querySelector(".body");
  if (role === "user") body.textContent = content;
  else body.innerHTML = md(content);
  chat.appendChild(el);
  chat.scrollTop = chat.scrollHeight;
  return body;
}

// ---------------------------------------------------------------- acceso remoto (celular)

let isRemote = false;

function enableRemoteMode() {
  isRemote = true;
  document.body.classList.add("remote");
  // Si la sesión caduca, de vuelta al login.
  const orig = window.fetch.bind(window);
  window.fetch = async (...args) => {
    const r = await orig(...args);
    if (r.status === 401 && !String(args[0]).includes("/api/remote/login")) location.replace("/login");
    return r;
  };
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  if (window.matchMedia("(max-width: 760px)").matches) $("#input").placeholder = "Escríbele a Mimir…";
  // En el celular, el botón de concentración es una llamada de voz con Mimir.
  const fb = $("#focus-btn");
  fb.textContent = "📞";
  fb.title = "Llamada con Mimir: conversación de voz continua";
}

// Dictado del celular: usa el reconocimiento de voz de Android (Chrome), no el micrófono del PC.
let phoneRec = null;
function phoneListen() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) { $("#status").textContent = "Este navegador no permite dictado: usa el micrófono del teclado."; return; }
  if (phoneRec) { phoneRec.stop(); return; }
  stopSpeaking();
  const rec = new SR();
  rec.lang = "es-MX"; rec.interimResults = true; rec.continuous = false;
  let finalText = "";
  rec.onstart = () => setMic("listening");
  rec.onresult = (e) => {
    let interim = ""; finalText = "";
    for (const r of e.results) (r.isFinal ? (finalText += r[0].transcript) : (interim += r[0].transcript));
    input.value = (finalText + interim).trim();
    input.dispatchEvent(new Event("input"));
  };
  rec.onerror = (e) => { if (e.error !== "no-speech" && e.error !== "aborted") $("#status").textContent = `Dictado: ${e.error}`; };
  rec.onend = () => {
    phoneRec = null;
    setMic("idle");
    const text = finalText.trim();
    if (!text) return;
    if (busy || voiceSettings?.review_before_send) { input.focus(); return; } // se queda para revisarlo
    input.value = ""; input.dispatchEvent(new Event("input"));
    send(text, { voice: true });
  };
  phoneRec = rec;
  rec.start();
}

async function loadInfo() {
  const info = await (await fetch("/api/info")).json();
  if (info.remote && !isRemote) enableRemoteMode();
  for (const [k, label] of Object.entries(info.modes)) {
    modeSel.add(new Option(label, k));
  }
  modeSel.value = localStorage.getItem("mimir-mode") || "general";
  webBox.checked = localStorage.getItem("mimir-web") === "1";
  $("#model-info").textContent = `Cerebro: ${info.model}`;
  voiceOwner = info.voice_owner || "main";
  if (info.user) $("#greeting").textContent = `A su servicio, ${info.user}.`;
  // Arranque en perfil Concentración: modo investigación con la web activada.
  if (info.start_ui) {
    modeSel.value = info.start_ui.mode; modeSel.onchange?.();
    webBox.checked = !!info.start_ui.web; webBox.onchange?.();
  }
  if (!info.has_key) {
    addMessage("assistant", "⚠️ **Falta la clave de Gemini.** Abre el archivo `.env`, pega tu `GEMINI_API_KEY` (gratis en https://aistudio.google.com/apikey) y reinicia Mimir.");
  }
}

// Etapa de entrenamiento: un solo chat. Ya no hay lista de conversaciones.
function loadConversations() {}

async function loadMainChat() {
  const data = await (await fetch("/api/chat/main?limit=120")).json();
  conversationId = data.conversation_id;
  if (!data.messages.length) return; // se queda la bienvenida
  chat.innerHTML = "";
  data.messages.forEach((m) => addMessage(m.role, m.content));
  chat.scrollTop = chat.scrollHeight;
}

// "Limpiar pantalla": despeja la vista; el historial sigue guardado y Mimir lo recuerda.
function newChat() {
  if (busy) return;
  chat.innerHTML = welcomeHTML;
  loadInfo.greeting && ($("#greeting").textContent = loadInfo.greeting);
  input.focus();
}

async function send(text, opts = {}) {
  stopSpeaking();
  busy = true;
  sendBtn.disabled = true;
  addMessage("user", text);
  const body = addMessage("assistant", "");
  body.classList.add("cursor");
  setThinking(true, webBox.checked ? "Investigando…" : "Procesando…");

  let reply = "", sources = [], resumeHandled = false;
  // Se libera el chat en cuanto termina la respuesta, aunque Mimir siga aprendiendo.
  let unlocked = false;
  const unlock = () => {
    if (unlocked) return;
    unlocked = true;
    body.classList.remove("cursor");
    setThinking(false);
    busy = false;
    sendBtn.disabled = false;
    loadConversations();
    refreshReminderCount(); // por si Mimir creó o canceló un recordatorio
    if (!call.on) input.focus(); // en llamada no abrimos el teclado del celular
  };
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: text, conversation_id: conversationId, mode: modeSel.value,
        web_search: webBox.checked, conversation: !!(opts.conversation || opts.call),
      }),
    });
    if (!res.ok) throw new Error(`Error del servidor (${res.status})`);
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        const ev = JSON.parse(line);
        if (ev.type === "meta") conversationId = ev.conversation_id;
        else if (ev.type === "text") reply += ev.text;
        else if (ev.type === "sources") sources = ev.sources;
        else if (ev.type === "notice") $("#status").textContent = ev.message;
        else if (ev.type === "reply_end") {
          unlock();
          lastReply = reply;
          if (opts.call) {
            // Llamada desde el celular: Mimir contesta hablando y vuelve a escuchar.
            resumeHandled = true;
            callReply(reply);
          } else if (opts.conversation) {
            // Modo concentración: responde hablando y después vuelve a escuchar.
            resumeHandled = true;
            if (voiceOn()) {
              setFocusState("speaking");
              speak(reply).then(resumeConversation);
            } else resumeConversation();
          } else if (opts.voice && voiceOn()) {
            // Manos libres: al terminar de hablar (sin interrupción), vuelve a escuchar.
            speak(reply).then((completed) => {
              if (completed && voiceSettings.hands_free) startListening();
            });
          }
          continue;
        }
        else if (ev.type === "memory") { showMemoryNote(body, ev); continue; }
        else if (ev.type === "done") continue;
        else if (ev.type === "error") reply += `\n\n<span class="error">⚠️ ${ev.message}</span>`;
        let shown = reply;
        if (sources.length) shown += "\n\n**Fuentes:**\n" + sources.map((s) => `- [${s.title}](${s.url})`).join("\n");
        body.innerHTML = md(shown);
        chat.scrollTop = chat.scrollHeight;
      }
    }
  } catch (err) {
    body.innerHTML = `<span class="error">⚠️ ${err.message}</span>`;
  } finally {
    unlock();
    // Si hubo un error en modo concentración, no dejamos la conversación en pausa.
    if (opts.conversation && !resumeHandled) resumeConversation();
    if (opts.call && !resumeHandled) callListen();
  }
}

// ---------------------------------------------------------------- voz

let lastReply = "";
const micBtn = $("#mic"), voiceBox = $("#voice-out");
const voiceOn = () => voiceBox.checked;

// Convierte Markdown en texto natural para leerlo en voz alta.
function speakable(text) {
  return text
    .replace(/<[^>]+>/g, " ")
    .replace(/\*\*Fuentes:\*\*[\s\S]*$/i, "")
    .replace(/```[\s\S]*?```/g, " Te dejé el código en pantalla. ")
    .replace(/^\|.*\|$/gm, "")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/[*_`#>~]+/g, "")
    .replace(/^\s*[-•]\s+/gm, "")
    .replace(/\n{2,}/g, ". ")
    .replace(/\s+/g, " ")
    .trim();
}

// Trozos de ~1-3 frases: el primero suena enseguida mientras se generan los demás.
function chunks(text, max = 280) {
  const sentences = text.match(/[^.!?¡¿]+[.!?]+|\S[^.!?]*$/g) || [text];
  const out = [];
  let cur = "";
  for (const s of sentences) {
    if ((cur + s).length > max && cur) { out.push(cur.trim()); cur = ""; }
    cur += s;
  }
  if (cur.trim()) out.push(cur.trim());
  return out;
}

let speechToken = 0, currentAudio = null;

// Devuelve true si terminó de hablar sin que lo interrumpieran.
async function speak(text) {
  stopSpeaking();
  const token = ++speechToken;
  const parts = chunks(speakable(text));
  if (!parts.length) return false;
  const fetchAudio = (t) =>
    fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: t }) })
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error("tts"))));
  document.body.classList.add("speaking");
  try {
    let next = fetchAudio(parts[0]);
    for (let i = 0; i < parts.length; i++) {
      const blob = await next;
      if (token !== speechToken) return false;
      if (i + 1 < parts.length) next = fetchAudio(parts[i + 1]); // precarga el siguiente
      await new Promise((resolve) => {
        currentAudio = new Audio(URL.createObjectURL(blob));
        currentAudio.onended = currentAudio.onerror = resolve;
        currentAudio.play().catch(resolve);
      });
      if (token !== speechToken) return false;
    }
    return true;
  } catch {
    $("#status").textContent = "No pude generar la voz (¿sin internet? prueba el motor Piper)";
    return false;
  } finally {
    if (token === speechToken) document.body.classList.remove("speaking");
  }
}

function stopSpeaking() {
  speechToken++;
  if (currentAudio) { currentAudio.pause(); currentAudio = null; }
  document.body.classList.remove("speaking");
}

const MODE_LABELS = { general: "General", desarrollo: "Desarrollo", investigacion: "Investigación", emprendimiento: "Emprendimiento" };

// Ejecuta un comando de voz reconocido en local. Devuelve una confirmación breve.
function runCommand(c) {
  switch (c.action) {
    case "mode":
      modeSel.value = c.value; modeSel.onchange();
      return `Modo ${MODE_LABELS[c.value] || c.value}.`;
    case "web":
      webBox.checked = c.value; webBox.onchange();
      return c.value ? "Búsqueda web activada." : "Búsqueda web desactivada.";
    case "new_chat":
      newChat(); return "Pantalla limpia.";
    case "memory":
      if (c.value) $("#open-memory").click(); else $("#memory-modal").hidden = true;
      return "";
    case "stop_speaking":
      stopSpeaking(); return "";
    case "repeat":
      if (lastReply) speak(lastReply); return "";
    case "voice":
      voiceBox.checked = c.value; voiceBox.onchange();
      return c.value ? "Voz activada." : "";
    case "hide":
      fetch("/api/desktop/hide", { method: "POST" }); return "";
    case "cancel":
      stopSpeaking(); return "";
    case "conversation":
      setConversation(c.value);
      return c.value ? "Modo concentración." : "Fin del modo concentración.";
    case "music":
      return c.result || ""; // ya ejecutado en el servidor (Spotify)
    case "night_review":
      $("#status").textContent = "🌙 Preparando tu luz nocturna…";
      return ""; // la respuesta llega por voz (evento "speak")
  }
  return "";
}

function setMic(state, message) {
  micBtn.classList.toggle("listening", state === "listening");
  micBtn.classList.toggle("transcribing", state === "transcribing");
  if (state === "listening") setThinking(false, "🎙️ Escuchando… (habla; me detengo al notar silencio)");
  else if (state === "transcribing") setThinking(true, "Transcribiendo…");
  else if (!busy) setThinking(false, message || "En línea");
}

let voiceOwner = "main";

function onVoiceText(ev) {
  if (ev.client === "orb") return; // lo atiende el orbe de la esquina
  const confirmations = ev.commands.map(runCommand).filter(Boolean);
  if (ev.conversation) {
    // Modo concentración: fluye sin revisión. Las confirmaciones solo se muestran
    // (si las dijera en voz alta, el micrófono abierto las volvería a oír).
    if (ev.message) {
      // Si lo interrumpiste mientras aún escribía la respuesta anterior, espera a que acabe.
      const go = () => (busy ? setTimeout(go, 300) : send(ev.message, { voice: true, conversation: true }));
      go();
    } else if (confirmations.length) $("#status").textContent = confirmations.join(" ");
    return;
  }
  if (ev.message) {
    // Ocupado, o el usuario quiere revisar: lo dejamos en el cuadro para editar/enviar.
    if (busy || voiceSettings.review_before_send) {
      input.value = ev.message;
      input.dispatchEvent(new Event("input"));
      input.focus();
      $("#status").textContent = "Revisa la frase y pulsa Enter para enviarla.";
      return;
    }
    send(ev.message, { voice: true });
  } else if (confirmations.length) {
    $("#status").textContent = confirmations.join(" ");
    if (voiceOn()) speak(confirmations.join(" "));
  } else if (!ev.commands.length) {
    $("#status").textContent = "No entendí lo que dijiste.";
  }
}

// Mensajes que Mimir dice SOLO en voz alta, sin escribirlos en el chat (p. ej. Luz Nocturna).
async function speakOnly(ev) {
  $("#status").textContent = ev.kind === "night" ? "🌙 Luz nocturna" : "Mimir está hablando…";
  if (ev.conversation_id) conversationId = ev.conversation_id; // para seguir hablando del tema
  await speak(ev.text);
  if (ev.resume) resumeConversation();
  if (!busy) setThinking(false);
}

function startListening() {
  if (isRemote) return phoneListen();
  stopSpeaking();
  fetch("/api/voice/listen", { method: "POST" });
}
micBtn.onclick = startListening;

// Avisos sonoros cortos (generados, sin archivos): doble al oír "Mimir",
// simple y suave cuando el micrófono ya está abierto.
function chime(soft = false) {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    (soft ? [[1046, 0]] : [[880, 0], [1320, 0.11]]).forEach(([freq, at]) => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = freq;
      g.gain.setValueAtTime(0.0001, ctx.currentTime + at);
      g.gain.exponentialRampToValueAtTime(0.15, ctx.currentTime + at + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + at + 0.16);
      o.connect(g).connect(ctx.destination);
      o.start(ctx.currentTime + at);
      o.stop(ctx.currentTime + at + 0.18);
    });
  } catch {}
}
voiceBox.checked = localStorage.getItem("mimir-voice") !== "0";
voiceBox.onchange = () => {
  localStorage.setItem("mimir-voice", voiceBox.checked ? "1" : "0");
  if (!voiceBox.checked) stopSpeaking();
};

// Eventos en vivo del servidor (voz desde el atajo global, etc.).
function connectEvents() {
  const es = new EventSource("/api/events");
  es.onmessage = (e) => {
    const ev = JSON.parse(e.data);
    if (isRemote && ["voice_state", "voice_text", "wake", "wake_state", "conversation_state", "speak",
                     "voice_owner", "barge_in", "mic_level", "mic_yield"].includes(ev.type)) return;
    if (ev.type === "voice_state") {
      setMic(ev.state, ev.message);
      if (ev.ready) chime(true); // micrófono abierto: ya puedes hablar
    }
    else if (ev.type === "voice_text") onVoiceText(ev);
    else if (ev.type === "wake") { stopSpeaking(); chime(); $("#status").textContent = "👂 Te escucho…"; }
    else if (ev.type === "wake_state") $("#wake-badge").hidden = !ev.on;
    else if (ev.type === "mic_yield") {
      $("#yield-badge").hidden = !ev.on;
      if (ev.on) $("#yield-badge").title = `${ev.apps} está usando el micrófono; Mimir lo retomará al terminar`;
    }
    else if (ev.type === "conversation_state") onConversationState(ev);
    else if (ev.type === "notification") showNotification(ev);
    else if (ev.type === "voice_owner") voiceOwner = ev.owner;
    else if (ev.type === "speak" && ev.client !== "orb") speakOnly(ev);
    else if (ev.type === "chat_message") onChatMessage(ev);
    else if (ev.type === "skills_changed") { if (!$("#skills-modal").hidden) renderSkills(); }
    else if (ev.type === "training_changed") { $("#training-modal").hidden ? refreshTrainingPct() : renderTraining(); }
    else if (ev.type === "barge_in") stopSpeaking();
  };
  es.onerror = () => { es.close(); setTimeout(connectEvents, 3000); };
}
connectEvents();

// ---------------------------------------------------------------- modo concentración

const FOCUS_LABELS = {
  preparing: "Preparando el micrófono…",
  listening: "Te escucho… habla con normalidad",
  transcribing: "Entendiendo…",
  thinking: "Pensando…",
  speaking: "Respondiendo…",
  muted: "Micrófono silenciado",
};
let focusMuted = false;

function setFocusState(state) {
  const bar = $("#focus-bar");
  bar.dataset.state = state;
  $("#focus-state").textContent = FOCUS_LABELS[state] || "";
}

function onConversationState(ev) {
  const on = !!ev.on && voiceOwner !== "orb"; // si conversa el orbe, la ventana no muestra la barra
  document.body.classList.toggle("focus", on);
  $("#focus-bar").hidden = !on;
  if (on) {
    setFocusState(ev.state);
  } else {
    focusMuted = false;
    $("#focus-mute").textContent = "🔇 Silenciar";
    setThinking(false);
  }
}

function setConversation(on) {
  stopSpeaking();
  fetch("/api/voice/conversation", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ on }),
  });
}

function resumeConversation() {
  fetch("/api/voice/conversation/resume", { method: "POST" });
}

$("#focus-btn").onclick = () => {
  if (isRemote) return call.on ? endCall() : startCall();
  setConversation(!document.body.classList.contains("focus"));
};
$("#focus-end").onclick = () => (isRemote ? endCall() : setConversation(false));
$("#focus-mute").onclick = () => {
  if (isRemote) return muteCall(!call.muted);
  focusMuted = !focusMuted;
  $("#focus-mute").textContent = focusMuted ? "🎙️ Activar micro" : "🔇 Silenciar";
  fetch("/api/voice/conversation/mute", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ muted: focusMuted }),
  });
};

// ---------------------------------------------------------------- llamada desde el celular
// Modo concentración en el teléfono: conversación de voz continua, como una llamada.
// El audio se graba en el celular y lo transcribe el Whisper de Mimir (/api/transcribe),
// así funciona en cualquier navegador. Nunca usa el micrófono del PC.

const call = {
  on: false, muted: false, state: "", stream: null, ctx: null, analyser: null, buf: null,
  rec: null, parts: [], timer: 0, wakeLock: null,
  noise: 0.01, loudSince: 0, lastLoud: 0, speechStart: 0, listenSince: 0,
};
const CALL = { silenceMs: 1100, minSpeechMs: 350, maxClipMs: 30000, idleRestartMs: 25000, bargeMs: 280 };

function callLevel() {
  call.analyser.getFloatTimeDomainData(call.buf);
  let s = 0;
  for (const v of call.buf) s += v * v;
  return Math.sqrt(s / call.buf.length);
}

function callSetState(state) {
  call.state = state;
  setFocusState(call.muted ? "muted" : state);
}

function callMime() {
  for (const t of ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm"]) {
    if (window.MediaRecorder?.isTypeSupported?.(t)) return t;
  }
  return "";
}

// Empieza a grabar un turno (el grabador ya corre mientras esperamos, para no cortar la primera sílaba).
function callStartRecorder() {
  if (call.rec && call.rec.state !== "inactive") call.rec.stop();
  const mime = callMime();
  const rec = new MediaRecorder(call.stream, mime ? { mimeType: mime } : undefined);
  call.parts = [];
  rec.ondataavailable = (e) => { if (e.data.size) call.parts.push(e.data); };
  call.rec = rec;
  rec.start(250);
}

function callListen() {
  if (!call.on) return;
  call.speechStart = 0; call.loudSince = 0; call.lastLoud = 0;
  call.listenSince = performance.now();
  callStartRecorder();
  callSetState("listening");
}

async function callFinishTurn() {
  const rec = call.rec;
  if (!rec) return;
  callSetState("transcribing");
  const blob = await new Promise((resolve) => {
    rec.onstop = () => resolve(new Blob(call.parts, { type: rec.mimeType || "audio/webm" }));
    rec.stop();
  });
  call.rec = null;
  if (!call.on) return;
  let text = "";
  try {
    const r = await fetch("/api/transcribe", { method: "POST", headers: { "Content-Type": blob.type }, body: blob });
    if (r.ok) text = ((await r.json()).text || "").trim();
  } catch {}
  if (!call.on) return;
  if (!text) return callListen(); // ruido o nada claro: seguimos escuchando
  callSetState("thinking");
  send(text, { call: true });
}

async function callReply(reply) {
  if (!call.on) return;
  callSetState("speaking");
  call.loudSince = 0;
  await speak(reply); // si lo interrumpes hablando, speak() termina antes
  if (call.on && call.state === "speaking") callListen();
}

function callTick() {
  if (!call.on || call.muted) return;
  const lvl = callLevel(), now = performance.now();
  const start = Math.max(0.02, call.noise * 3), barge = Math.max(0.06, call.noise * 6);

  if (call.state === "listening") {
    if (lvl < start) call.noise = call.noise * 0.97 + lvl * 0.03; // se adapta al ruido del lugar
    if (lvl >= start) {
      call.lastLoud = now;
      if (!call.speechStart) call.speechStart = now;
    }
    const spoke = call.speechStart && now - call.speechStart >= CALL.minSpeechMs;
    if (spoke && (now - call.lastLoud > CALL.silenceMs || now - call.speechStart > CALL.maxClipMs)) {
      callFinishTurn();
    } else if (call.speechStart && !spoke && now - call.lastLoud > CALL.silenceMs) {
      call.speechStart = 0; // un golpe suelto, no era voz
    } else if (!call.speechStart && now - call.listenSince > CALL.idleRestartMs) {
      callListen(); // silencio largo: descarta lo grabado para no acumular audio
    }
  } else if (call.state === "speaking") {
    // Interrumpir a Mimir: si hablas fuerte un momento mientras responde, se calla y te escucha.
    if (lvl >= barge) {
      call.loudSince ||= now;
      if (now - call.loudSince >= CALL.bargeMs) {
        stopSpeaking();
        callListen();
        call.speechStart = now; call.lastLoud = now;
      }
    } else call.loudSince = 0;
  }
}

async function startCall() {
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    $("#status").textContent = "Este navegador no permite llamadas de voz.";
    return;
  }
  try {
    call.stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch {
    addMessage("assistant", "🎙️ Necesito permiso para usar el micrófono del celular. Actívalo en el candado de la barra de direcciones y vuelve a tocar 📞.");
    return;
  }
  call.ctx = new (window.AudioContext || window.webkitAudioContext)();
  const src = call.ctx.createMediaStreamSource(call.stream);
  call.analyser = call.ctx.createAnalyser();
  call.analyser.fftSize = 1024;
  call.buf = new Float32Array(call.analyser.fftSize);
  src.connect(call.analyser);
  call.on = true; call.muted = false; call.noise = 0.01;
  document.body.classList.add("focus");
  $("#focus-bar").hidden = false;
  $("#focus-mute").textContent = "🔇 Silenciar";
  try { call.wakeLock = await navigator.wakeLock?.request("screen"); } catch {} // pantalla encendida
  chime(true);
  call.timer = setInterval(callTick, 50);
  callListen();
}

function endCall() {
  if (!call.on) return;
  call.on = false;
  clearInterval(call.timer);
  if (call.rec && call.rec.state !== "inactive") { call.rec.onstop = null; call.rec.stop(); }
  call.rec = null;
  call.stream?.getTracks().forEach((t) => t.stop());
  call.ctx?.close().catch(() => {});
  call.wakeLock?.release().catch(() => {});
  call.stream = call.ctx = call.wakeLock = null;
  stopSpeaking();
  document.body.classList.remove("focus");
  $("#focus-bar").hidden = true;
  setThinking(false);
}

function muteCall(muted) {
  if (!call.on) return;
  call.muted = muted;
  call.stream.getAudioTracks().forEach((t) => (t.enabled = !muted));
  $("#focus-mute").textContent = muted ? "🎙️ Activar micro" : "🔇 Silenciar";
  if (muted) {
    if (call.rec && call.rec.state !== "inactive") { call.rec.onstop = null; call.rec.stop(); }
    call.rec = null;
    setFocusState("muted");
  } else if (call.state === "listening" || call.state === "transcribing") callListen();
  else callSetState(call.state);
}

// Si el celular bloquea la pantalla, el sistema suelta el wake lock: lo pedimos de nuevo al volver.
document.addEventListener("visibilitychange", async () => {
  if (call.on && document.visibilityState === "visible") {
    try { call.wakeLock = await navigator.wakeLock?.request("screen"); } catch {}
    call.ctx?.resume?.();
  }
});

// ---------------------------------------------------------------- avisos (notificaciones)

const TOAST_ICONS = { reminder: "⏰", mail: "📧", music: "🎵", news: "📰" };

function toastButton(label, onClick) {
  const b = document.createElement("button");
  b.textContent = label;
  b.onclick = onClick;
  return b;
}

function showNotification(ev) {
  const el = document.createElement("div");
  el.className = `toast ${ev.kind}`;
  el.innerHTML = `<div class="t-head"><span class="t-title"></span><button class="icon-btn" title="Cerrar">✕</button></div>
    <div class="t-body"></div><div class="t-actions"></div>`;
  el.querySelector(".t-title").textContent = ev.title;
  el.querySelector(".t-body").textContent = ev.body;
  const close = () => el.remove();
  el.querySelector(".icon-btn").onclick = close;
  const actions = el.querySelector(".t-actions");

  if (ev.kind === "reminder" && ev.data?.id) {
    const snooze = (min) => async () => {
      const r = await (await fetch(`/api/reminders/${ev.data.id}/snooze`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ minutes: min }),
      })).json();
      $("#status").textContent = `Pospuesto: ${r.when}`;
      close(); refreshReminderCount();
    };
    actions.append(toastButton("Posponer 10 min", snooze(10)), toastButton("1 hora", snooze(60)),
                   toastButton("Hecho ✓", close));
  }
  if (ev.kind === "commitment" && ev.data?.id) {
    const act = (body) => async () => { await commitmentAction(ev.data.id, body); close(); };
    actions.append(toastButton("Hecho ✓", act({ estado: "hecho" })),
                   toastButton("Mañana", act({ estado: "movido", dias: 1 })),
                   toastButton("Descartar", act({ estado: "descartado" })));
  }
  if (ev.kind === "reentry") {
    actions.append(toastButton("Ver resumen", () => { close(); chat.scrollTop = chat.scrollHeight; }));
  }
  if (ev.kind === "drift" && ev.title.includes("listo")) {
    actions.append(toastButton("Ver balance", () => { close(); chat.scrollTop = chat.scrollHeight; }));
  }
  if (ev.kind === "news" && ev.url) {
    actions.append(toastButton("Leer noticia", () => window.open(ev.url, "_blank")),
                   toastButton("¿Qué opinas?", () => { close(); send(`¿Qué opinas de esta noticia y cómo me afecta? ${ev.title} — ${ev.url}`); }));
  }
  if (ev.kind === "mail") {
    if (ev.url) actions.append(toastButton("Abrir en Gmail", () => window.open(ev.url, "_blank")));
    const it = ev.data;
    if (it?.uid) {
      actions.append(toastButton("Resúmelo", () => {
        close();
        send(`Resúmeme el correo de ${it.de} con asunto «${it.asunto}» (uid ${it.uid}) y dime si requiere que haga algo.`);
      }));
    } else if (it?.items) {
      actions.append(toastButton("¿Qué me llegó?", () => { close(); send("Revisa mis correos nuevos de la bandeja principal y dime cuáles importan."); }));
    }
  }
  $("#toasts").prepend(el);
  // Los recordatorios se quedan hasta que los atiendas; el resto se va solo.
  if (ev.kind !== "reminder" && ev.kind !== "commitment") setTimeout(close, 15000);
  // En modo concentración no habla el aviso: el micrófono abierto lo volvería a oír.
  if (ev.speak && voiceOn() && voiceOwner !== "orb" && !document.body.classList.contains("focus") && !busy) speak(ev.speak);
  if (ev.kind === "reminder") refreshReminderCount();
}

// ---------------------------------------------------------------- panel de habilidades

async function refreshReminderCount() {
  try {
    const d = await (await fetch("/api/skills")).json();
    $("#rem-count").textContent = d.reminders.length ? `(${d.reminders.length})` : "";
    return d;
  } catch { return null; }
}

async function commitmentAction(id, body) {
  const r = await fetch(`/api/commitments/${id}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!r.ok) { $("#status").textContent = "No se pudo actualizar el compromiso"; return null; }
  const d = await r.json();
  $("#status").textContent = d.compromiso?.estado === "pending" ? `Movido: ${d.compromiso.para}` : "Compromiso actualizado";
  if (!$("#skills-modal").hidden) renderCommitments();
  return d;
}

async function renderCommitments() {
  let d;
  try { d = await (await fetch("/api/commitments")).json(); } catch { return; }
  const s = d.stats;
  $("#com-rate").textContent = s.tasa_cumplimiento != null
    ? `· últimos 30 días: ${s.cumplidos}/${s.evaluados} cumplidos (${s.tasa_cumplimiento}%)` : "";
  const box = $("#com-list");
  box.innerHTML = d.pending.length || d.closed.length ? "" : `<div class="empty">Sin compromisos todavía. Dile a Mimir qué vas a hacer y para cuándo.</div>`;
  const icon = { done: "✅", dropped: "✕", pending: "📌" };
  for (const c of [...d.pending, ...d.closed]) {
    const row = document.createElement("div");
    row.className = "rem" + (c.vencido ? " overdue" : "") + (c.estado !== "pending" ? " closed" : "");
    row.innerHTML = `<span></span><span class="txt"></span><span class="when"></span><span class="acts"></span>`;
    row.children[0].textContent = c.vencido ? "⚠️" : icon[c.estado];
    row.querySelector(".txt").textContent = c.texto + (c.proyecto ? ` · ${c.proyecto}` : "");
    if (c.evidencia) row.querySelector(".txt").title = c.evidencia;
    row.querySelector(".when").textContent = c.estado === "pending"
      ? (c.vencido ? `vencido (${c.para})` : c.para) + (c.movido ? ` · movido ${c.movido}×` : "")
      : (c.estado === "done" ? "cumplido" : "descartado");
    const acts = row.querySelector(".acts");
    const btn = (label, title, body) => {
      const b = document.createElement("button");
      b.className = "icon-btn"; b.textContent = label; b.title = title;
      b.onclick = () => commitmentAction(c.id, body);
      acts.appendChild(b);
    };
    if (c.estado === "pending") {
      btn("✓", "Hecho", { estado: "hecho" });
      btn("+1d", "Mover a mañana", { estado: "movido", dias: 1 });
      btn("✕", "Descartar", { estado: "descartado" });
    } else {
      btn("↺", "Volver a pendiente", { estado: "pendiente" });
    }
    box.appendChild(row);
  }
}

function fmtMin(m) { return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}` : `${m} min`; }

async function renderDrift() {
  let d;
  try { d = await (await fetch("/api/drift")).json(); } catch { return; }
  const c = d.compare, act = c.actividad;
  const box = $("#drift-box");
  box.innerHTML = "";
  const total = Object.values(act.minutos_por_proyecto).reduce((a, b) => a + b, 0);
  const head = document.createElement("div");
  head.className = "hint";
  head.textContent = `Últimos 7 días: ${fmtMin(total)} en VS Code · ${act.dias_con_actividad} día(s) · ` +
    `${Object.values(act.commits).flat().length} commit(s)` +
    (act.minutos_sin_identificar ? ` · ${fmtMin(act.minutos_sin_identificar)} sin identificar (área de trabajo múltiple)` : "");
  box.appendChild(head);
  const bar = (label, real, target, mins, warn) => {
    const row = document.createElement("div");
    row.className = "drift-row" + (warn ? " warn" : "");
    row.innerHTML = `<span class="lbl"></span><span class="track"><span class="fill"></span><span class="goal"></span></span><span class="num"></span>`;
    row.querySelector(".lbl").textContent = label;
    row.querySelector(".fill").style.width = `${Math.min(real, 100)}%`;
    const g = row.querySelector(".goal");
    if (target != null) g.style.left = `${Math.min(target, 100)}%`; else g.remove();
    row.querySelector(".num").textContent = `${real}%` + (target != null ? ` / ${target}%` : "") + ` · ${fmtMin(mins)}`;
    box.appendChild(row);
  };
  if (c.hay_prioridades) {
    for (const p of c.prioridades) bar(`🎯 ${p.prioridad}`, p.porcentaje_real, p.peso_objetivo, p.minutos, p.desvio <= -25);
    for (const [k, v] of Object.entries(c.fuera_de_prioridades)) bar(k, total ? Math.round(100 * v / total) : 0, null, v, false);
    if (c.fuera_del_codigo.length) {
      const f = document.createElement("div"); f.className = "hint";
      f.textContent = `Fuera del código: ${c.fuera_del_codigo.join(", ")}`; box.appendChild(f);
    }
  } else {
    for (const [k, v] of Object.entries(act.minutos_por_proyecto)) bar(k, total ? Math.round(100 * v / total) : 0, null, v, false);
    const e = document.createElement("div"); e.className = "empty";
    e.textContent = "Aún no hay prioridades declaradas. Díselas a Mimir en el chat.";
    box.appendChild(e);
  }
  if (d.last_report) {
    const l = document.createElement("div"); l.className = "hint";
    l.textContent = `Último balance: ${new Date(d.last_report.created_at * 1000).toLocaleString()}`; box.appendChild(l);
  }
  $("#k-drift").checked = d.settings.drift_weekly;
  $("#k-drift").onchange = (e) => saveVoice({ drift_weekly: e.target.checked });
  $("#k-drift-day").value = String(Math.round(d.settings.drift_day));
  $("#k-drift-day").onchange = (e) => saveVoice({ drift_day: Number(e.target.value) });
  $("#drift-now").onclick = async () => {
    $("#drift-now").disabled = true;
    await fetch("/api/drift/report", { method: "POST" });
    $("#status").textContent = "📊 Preparando tu balance…";
    setTimeout(() => { $("#drift-now").disabled = false; }, 8000);
  };
  $("#drift-clear").onclick = async () => {
    if (!confirm("¿Borrar las prioridades guardadas?")) return;
    await fetch("/api/drift/priorities", { method: "DELETE" }); renderDrift();
  };
}

// Mensajes que Mimir escribe por iniciativa propia (balance semanal, compromisos vencidos).
function onChatMessage(ev) {
  if (ev.conversation_id && conversationId && ev.conversation_id !== conversationId) return;
  if (busy) { setTimeout(() => onChatMessage(ev), 1500); return; }
  addMessage(ev.role || "assistant", ev.text);
}

function setHTML(el, html) { el.innerHTML = html; return el; }

async function renderSkills() {
  const d = await refreshReminderCount();
  if (!d) return;

  // Recordatorios
  const rl = $("#rem-list");
  rl.innerHTML = d.reminders.length ? "" : `<div class="empty">No hay recordatorios pendientes.</div>`;
  for (const r of d.reminders) {
    const row = document.createElement("div");
    row.className = "rem";
    row.innerHTML = `<span>⏰</span><span class="txt"></span><span class="when"></span><button class="icon-btn" title="Cancelar">✕</button>`;
    row.querySelector(".txt").textContent = r.text;
    row.querySelector(".when").textContent = r.when + (r.recurrence ? ` · ${r.recurrence}` : "");
    row.querySelector("button").onclick = async () => { await fetch(`/api/reminders/${r.id}`, { method: "DELETE" }); renderSkills(); };
    rl.appendChild(row);
  }

  await renderCommitments();
  await renderDrift();

  // Noticias
  await loadVoiceSettings();
  $("#k-news").checked = voiceSettings.news_notify;
  $("#k-reentry").checked = voiceSettings.reentry_brief;
  $("#k-reentry").onchange = (e) => saveVoice({ reentry_brief: e.target.checked });
  $("#k-reentry-h").value = Math.round(voiceSettings.reentry_hours);
  $("#k-reentry-h").onchange = (e) => saveVoice({ reentry_hours: Math.max(1, Number(e.target.value) || 12) });
  $("#k-news").onchange = (e) => saveVoice({ news_notify: e.target.checked });
  $("#k-news-topics").value = voiceSettings.news_topics || "";
  $("#k-news-topics").onchange = (e) => saveVoice({ news_topics: e.target.value });

  // Bitácora de trabajo
  try {
    const w = await (await fetch("/api/work")).json();
    $("#k-work").checked = w.enabled;
    $("#k-work").onchange = (e) => saveVoice({ work_tracking: e.target.checked });
    const wl = $("#work-list");
    wl.innerHTML = w.sessions.length ? "" : `<div class="empty">Hoy aún no hay sesiones de trabajo registradas.</div>`;
    for (const s of w.sessions) {
      const box = document.createElement("div");
      box.className = "rem";
      box.style.display = "block";
      const t = (ts) => new Date(ts * 1000).toTimeString().slice(0, 5);
      const head = document.createElement("div");
      head.innerHTML = `<b></b> <span class="when"></span>`;
      head.querySelector("b").textContent = `${t(s.start)} – ${s.end ? t(s.end) : "en curso"}`;
      head.querySelector(".when").textContent = ` ${s.minutes} min al frente · ` +
        (Object.entries(s.projects).map(([p, m]) => `${p} ${m}′`).join(" · ") || "sin proyecto detectado");
      box.appendChild(head);
      for (const n of s.notes) {
        const p = document.createElement("div");
        p.className = "hint";
        p.style.whiteSpace = "pre-wrap";
        p.textContent = n;
        box.appendChild(p);
      }
      wl.appendChild(box);
    }
  } catch {}

  // Gmail
  const m = d.mail, mb = $("#mail-box");
  if (!m.configured) {
    setHTML(mb, `<div class="skill-status"><span class="pill off">Sin configurar</span></div>
      <ol class="steps">
        <li>Activa la <b>verificación en 2 pasos</b> de tu cuenta de Google (si no la tienes).</li>
        <li>Entra en <a href="https://myaccount.google.com/apppasswords" target="_blank">myaccount.google.com/apppasswords</a>, crea una contraseña llamada «Mimir» y cópiala (16 letras).</li>
        <li>En el archivo <code>.env</code> de Mimir añade:<br><code>GMAIL_ADDRESS=tu_correo@gmail.com</code><br><code>GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx</code></li>
        <li>Reinicia Mimir.</li>
      </ol>
      <p class="hint">La contraseña de aplicación solo da acceso al correo, se guarda solo en tu PC y puedes revocarla cuando quieras. Mimir nunca envía ni borra correos.</p>`);
  } else {
    const st = m.ok === false ? `<span class="pill err">Error</span>` : m.ok ? `<span class="pill ok">Conectado</span>` : `<span class="pill off">Comprobando…</span>`;
    setHTML(mb, `<div class="skill-status">${st}<span class="hint"></span></div>
      <div class="hint err-line" style="color:var(--danger)"></div>
      <label class="check"><input type="checkbox" id="k-mail-notify"> <span><b>Avisarme de correos nuevos</b> en la bandeja Principal</span></label>
      <div class="row"><label>Revisar cada <select id="k-mail-min">
        <option value="1">1 minuto</option><option value="3">3 minutos</option><option value="5">5 minutos</option>
        <option value="15">15 minutos</option><option value="30">30 minutos</option></select></label></div>
      <div class="skill-actions"><button class="btn-ghost" id="k-mail-check">Revisar ahora</button></div>`);
    const last = m.last_check ? new Date(m.last_check * 1000).toLocaleTimeString().slice(0, 5) : "—";
    mb.querySelector(".hint").textContent = `${m.address} · ${m.unread} sin leer en Principal · última revisión ${last}`;
    mb.querySelector(".err-line").textContent = m.error || "";
    $("#k-mail-notify").checked = d.settings.mail_notify;
    $("#k-mail-notify").onchange = (e) => saveVoice({ mail_notify: e.target.checked });
    $("#k-mail-min").value = String(Math.round(d.settings.mail_check_minutes));
    $("#k-mail-min").onchange = (e) => saveVoice({ mail_check_minutes: +e.target.value });
    $("#k-mail-check").onclick = async (e) => {
      e.target.disabled = true; e.target.textContent = "Revisando…";
      const r = await fetch("/api/mail/check", { method: "POST" });
      const j = await r.json();
      $("#status").textContent = r.ok ? (j.new ? `${j.new} correo(s) nuevo(s)` : "Sin correos nuevos") : (j.detail || "Error");
      renderSkills();
    };
  }

  // Spotify
  const s = d.spotify, sb = $("#spotify-box");
  if (!s.configured) {
    setHTML(sb, `<div class="skill-status"><span class="pill off">Sin configurar</span></div>
      <ol class="steps">
        <li>Entra en <a href="https://developer.spotify.com/dashboard" target="_blank">developer.spotify.com/dashboard</a> con tu cuenta Premium y pulsa <b>Create app</b>.</li>
        <li>Nombre: «Mimir». En <b>Redirect URIs</b> pon exactamente: <code>${s.redirect_uri}</code></li>
        <li>En «Which API/SDKs are you planning to use?» marca <b>Web API</b> y guarda.</li>
        <li>Copia el <b>Client ID</b> y añádelo al archivo <code>.env</code>: <code>SPOTIFY_CLIENT_ID=…</code></li>
        <li>Reinicia Mimir y vuelve aquí para pulsar «Conectar Spotify».</li>
      </ol>`);
  } else if (!s.connected) {
    setHTML(sb, `<div class="skill-status"><span class="pill off">No conectado</span></div>
      <p class="hint">Se abrirá Spotify en tu navegador para que autorices a Mimir. Después vuelve aquí.</p>
      <div class="skill-actions"><a class="btn-primary" href="/api/spotify/login" target="_blank">Conectar Spotify</a></div>`);
  } else {
    const now = s.now ? `${s.now.sonando ? "▶" : "⏸"} ${s.now.cancion} — ${s.now.artistas}` : "No está sonando nada";
    setHTML(sb, `<div class="skill-status"><span class="pill ok">Conectado</span><span class="hint now"></span></div>
      <div class="hint err-line" style="color:var(--danger)"></div>
      <label class="check"><input type="checkbox" id="k-music"> <span><b>Que Mimir sepa qué escuchas</b> y lo comente o lo use para recomendarte</span></label>
      <p class="hint">Prueba: «recomiéndame música para programar según lo que escucho», «hazme una playlist con eso», «pon algo para concentrarme», «siguiente canción».</p>
      <div class="skill-actions"><button class="btn-ghost" id="k-sp-out">Desconectar</button></div>`);
    sb.querySelector(".now").textContent = now;
    sb.querySelector(".err-line").textContent = s.error || "";
    $("#k-music").checked = d.settings.music_suggestions;
    $("#k-music").onchange = (e) => saveVoice({ music_suggestions: e.target.checked });
    $("#k-sp-out").onclick = async () => { await fetch("/api/spotify/logout", { method: "POST" }); renderSkills(); };
  }
}

// ---------------------------------------------------------------- entrenamiento y carpetas

const TRAIN_PILL = { pendiente: ["off", "Pendiente"], en_curso: ["", "En curso"], cubierto: ["ok", "Cubierto"] };

async function refreshTrainingPct() {
  try {
    const d = await (await fetch("/api/training")).json();
    $("#train-pct").textContent = d.progress ? `(${d.progress}%)` : "";
    return d;
  } catch { return null; }
}

function startTraining(text) {
  if (busy) return;
  modeSel.value = "entrenamiento"; modeSel.onchange();
  $("#training-modal").hidden = true;
  send(text);
}

async function renderTraining() {
  const d = await refreshTrainingPct();
  if (!d) return;
  $("#train-progress").style.width = `${d.progress}%`;
  const covered = d.areas.filter((a) => a.status === "cubierto").length;
  $("#train-progress-label").textContent = `${d.progress}% · ${covered} de ${d.areas.length} temas cubiertos`;
  $("#train-start").textContent = d.progress ? "▶ Continuar entrenamiento" : "▶ Empezar entrenamiento";
  $("#train-start").onclick = () => startTraining(d.progress
    ? "Sigamos con el entrenamiento donde lo dejamos."
    : "Empecemos el entrenamiento. Pregúntame lo que necesites para conocerme a fondo.");

  const box = $("#train-areas");
  box.innerHTML = "";
  for (const a of d.areas) {
    const row = document.createElement("div");
    row.className = "train-area";
    const [cls, label] = TRAIN_PILL[a.status] || TRAIN_PILL.pendiente;
    row.innerHTML = `<span></span><div class="ta-body"><b></b> <span class="pill ${cls}">${label}</span><small></small></div>
      <div class="ta-actions"><button class="btn-ghost talk" title="Hablar de este tema">💬</button></div>`;
    row.querySelector("span").textContent = a.emoji;
    row.querySelector("b").textContent = a.title;
    row.querySelector("small").textContent = a.summary || a.goal;
    row.querySelector(".talk").onclick = () => startTraining(`Entrenemos el tema «${a.title}».`);
    if (a.status !== "pendiente") {
      const reset = document.createElement("button");
      reset.className = "btn-ghost"; reset.textContent = "↺"; reset.title = "Marcar como pendiente";
      reset.onclick = async () => { await fetch(`/api/training/${a.id}`, { method: "DELETE" }); renderTraining(); };
      row.querySelector(".ta-actions").appendChild(reset);
    }
    box.appendChild(row);
  }
  renderDocFolders(d.docs);
}

function renderDocFolders(docs) {
  const box = $("#doc-folders");
  box.innerHTML = docs.folders.length ? "" : `<div class="empty">Aún no hay carpetas autorizadas.</div>`;
  for (const f of docs.folders) {
    const row = document.createElement("div");
    row.className = "doc-folder";
    row.innerHTML = `<span>📁</span><span class="path"></span><span class="when"></span><button class="icon-btn" title="Quitar permiso">✕</button>`;
    row.querySelector(".path").textContent = f.path;
    row.querySelector(".when").textContent = !f.exists ? "no encontrada"
      : f.files ? `${f.readable} documentos indexados` : (docs.indexing ? "indexando…" : "en cola");
    row.querySelector("button").onclick = async () => {
      if (!confirm(`¿Quitar el permiso de lectura de\n${f.path}?`)) return;
      const r = await fetch("/api/docs/folders", { method: "DELETE", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: f.path }) });
      renderDocFolders(await r.json());
    };
    box.appendChild(row);
  }
  if (docs.indexing) setTimeout(() => !$("#training-modal").hidden && renderTraining(), 4000);
}

async function addFolder(payload) {
  $("#doc-error").textContent = payload.pick ? "Elige la carpeta en la ventana de Windows…" : "";
  const r = await fetch("/api/docs/folders", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  const j = await r.json();
  $("#doc-error").textContent = r.ok ? "" : (j.detail || "No se pudo añadir");
  if (r.ok && !j.cancelled) { $("#doc-path").value = ""; setTimeout(renderTraining, 1500); }
  renderTraining();
}

$("#doc-pick").onclick = () => addFolder({ pick: true });
$("#doc-add").onclick = () => $("#doc-path").value.trim() && addFolder({ path: $("#doc-path").value });
$("#doc-reindex").onclick = async () => { await fetch("/api/docs/reindex", { method: "POST" }); setTimeout(renderTraining, 1500); };
$("#open-training").onclick = () => {
  $("#training-modal").hidden = false;
  $("#sidebar").classList.remove("open");
  renderTraining();
};
$("#close-training").onclick = () => ($("#training-modal").hidden = true);
$("#training-modal").onclick = (e) => { if (e.target.id === "training-modal") e.target.hidden = true; };
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#training-modal").hidden = true; });
refreshTrainingPct();

$("#open-skills").onclick = async () => {
  $("#skills-modal").hidden = false;
  $("#sidebar").classList.remove("open");
  renderSkills();
};
$("#close-skills").onclick = () => ($("#skills-modal").hidden = true);
$("#skills-modal").onclick = (e) => { if (e.target.id === "skills-modal") e.target.hidden = true; };
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#skills-modal").hidden = true; });
refreshReminderCount();

// ---------------------------------------------------------------- panel de voz

let voiceSettings = {}, voiceOptions = {};

async function loadVoiceSettings() {
  const data = await (await fetch("/api/settings")).json();
  voiceSettings = data.settings;
  voiceOptions = data.options;
  $("#wake-badge").hidden = !data.wake_running;
  return data;
}

function fillSelect(sel, entries, value) {
  sel.innerHTML = "";
  for (const [k, label] of entries) sel.add(new Option(label, k));
  if (value !== undefined) sel.value = value;
}

function renderVoicePanel() {
  const s = voiceSettings, o = voiceOptions;
  $("#s-engine").value = s.tts_engine;
  const voices = s.tts_engine === "piper" ? o.piper_voices : o.edge_voices;
  fillSelect($("#s-voice"), Object.entries(voices), s.tts_engine === "piper" ? s.piper_voice : s.edge_voice);
  const fmt = {
    speed: (v) => `${(+v).toFixed(2)}×`,
    pitch: (v) => `${v > 0 ? "+" : ""}${(+v).toFixed(1)} semitonos`,
    effect: (v) => `${Math.round(v * 100)}%`,
    reverb: (v) => `${Math.round(v * 100)}%`,
  };
  for (const k of ["speed", "pitch", "effect", "reverb"]) {
    $(`#s-${k}`).value = s[`voice_${k}`];
    $(`#v-${k}`).textContent = fmt[k](s[`voice_${k}`]);
    $(`#s-${k}`).oninput = (e) => ($(`#v-${k}`).textContent = fmt[k](e.target.value));
    $(`#s-${k}`).onchange = (e) => saveVoice({ [`voice_${k}`]: +e.target.value });
  }
  const presetNames = { natural: "Natural", mimir: "✦ Mimir", oraculo: "Oráculo", sintetica: "Sintética" };
  const box = $("#s-presets");
  box.innerHTML = "";
  for (const [k, vals] of Object.entries(o.presets)) {
    const b = document.createElement("button");
    b.textContent = presetNames[k] || k;
    b.onclick = async () => { await saveVoice(vals); renderVoicePanel(); testVoice(); };
    box.appendChild(b);
  }
  fillSelect($("#s-mic"), [["", "Predeterminado de Windows"], ...o.mics.map((m) => [m.name, m.name])], s.mic_device);
  fillSelect($("#s-stt"), Object.entries(o.stt_models), s.stt_model);
  $("#s-wake").checked = s.wake_word;
  $("#s-yield").checked = s.mic_yield;
  $("#s-review").checked = s.review_before_send;
  $("#s-handsfree").checked = s.hands_free;
  $("#s-vocab").value = s.vocabulary;
  $("#s-interrupt").checked = s.conversation_interrupt;
  $("#s-silence").value = s.conversation_silence;
  $("#v-silence").textContent = `${(+s.conversation_silence).toFixed(1)} s`;
  $("#s-silence").oninput = (e) => ($("#v-silence").textContent = `${(+e.target.value).toFixed(1)} s`);
}

async function saveVoice(changes) {
  const r = await fetch("/api/settings", {
    method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(changes),
  });
  voiceSettings = (await r.json()).settings;
}

function testVoice() {
  speak($("#s-sample").value || "A su servicio.");
}

$("#s-engine").onchange = async (e) => { await saveVoice({ tts_engine: e.target.value }); renderVoicePanel(); };
$("#s-voice").onchange = (e) =>
  saveVoice(voiceSettings.tts_engine === "piper" ? { piper_voice: e.target.value } : { edge_voice: e.target.value });
$("#s-mic").onchange = (e) => saveVoice({ mic_device: e.target.value });
$("#s-stt").onchange = (e) => saveVoice({ stt_model: e.target.value });
$("#s-wake").onchange = (e) => saveVoice({ wake_word: e.target.checked });
$("#s-yield").onchange = (e) => saveVoice({ mic_yield: e.target.checked });
$("#s-review").onchange = (e) => saveVoice({ review_before_send: e.target.checked });
$("#s-handsfree").onchange = (e) => saveVoice({ hands_free: e.target.checked });
$("#s-interrupt").onchange = (e) => saveVoice({ conversation_interrupt: e.target.checked });
$("#s-silence").onchange = (e) => saveVoice({ conversation_silence: +e.target.value });
$("#s-vocab").onchange = (e) => saveVoice({ vocabulary: e.target.value });
$("#s-test").onclick = testVoice;

$("#open-voice").onclick = async () => {
  await loadVoiceSettings();
  renderVoicePanel();
  $("#voice-modal").hidden = false;
  $("#sidebar").classList.remove("open");
};
$("#close-voice").onclick = () => ($("#voice-modal").hidden = true);
$("#voice-modal").onclick = (e) => { if (e.target.id === "voice-modal") e.target.hidden = true; };
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#voice-modal").hidden = true; });
loadVoiceSettings();

// ---------------------------------------------------------------- memoria

// Aviso de aprendizaje: cuadro plegado debajo de la respuesta (se despliega o se descarta).
function showMemoryNote(body, ev) {
  const groups = [["Aprendí", ev.added], ["Actualicé", ev.updated], ["Olvidé", ev.deleted],
                  ["📌 Compromiso", ev.commitments], ["📌 Cerré", ev.commitments_closed]]
    .filter(([, items]) => items?.length);
  if (!groups.length) return;
  const onlyCommit = groups.every(([l]) => l.startsWith("📌"));
  const total = groups.reduce((n, [, items]) => n + items.length, 0);
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  let summaryText;
  if (onlyCommit) summaryText = ev.commitments?.length ? `Anoté ${plural(ev.commitments.length, "compromiso", "compromisos")}` : "Actualicé tus compromisos";
  else if (groups.length > 1) summaryText = `Actualicé mi memoria (${plural(total, "cambio", "cambios")})`;
  else if (groups[0][0] === "Aprendí") summaryText = `Aprendí ${plural(total, "cosa nueva", "cosas nuevas")}`;
  else summaryText = `${groups[0][0]} ${plural(total, "recuerdo", "recuerdos")}`;

  const note = document.createElement("details");
  note.className = "memory-note";
  note.innerHTML = `<summary><span>🧠 </span><span class="sum"></span>
    <button class="dismiss" title="Quitar aviso">✕</button></summary><div class="items"></div>`;
  note.querySelector(".sum").textContent = summaryText;
  const box = note.querySelector(".items");
  for (const [label, items] of groups) {
    for (const t of items) {
      const line = document.createElement("div");
      line.innerHTML = `<b></b> `;
      line.querySelector("b").textContent = `${label}:`;
      line.append(t);
      box.appendChild(line);
    }
  }
  note.querySelector(".dismiss").onclick = (e) => { e.preventDefault(); note.remove(); };
  // Dentro de la burbuja de la respuesta (debajo del texto), no a su lado.
  body.appendChild(note);
  loadFactCount();
  if (!$("#memory-modal").hidden) renderFacts();
}

let factCategories = {};

async function loadFactCount() {
  const data = await (await fetch("/api/facts")).json();
  factCategories = data.categories;
  $("#fact-count").textContent = data.facts.length ? `(${data.facts.length})` : "";
  return data;
}

const SARCASM_LABELS = ["Serio", "Ligero", "Sarcástico", "Sin filtro"];

function renderRelationship(r, p) {
  $("#rel-emoji").textContent = r.emoji;
  $("#rel-name").textContent = r.name;
  $("#rel-stats").textContent =
    `${r.known_days} día(s) conociéndoos · ${r.active_days} día(s) hablando · ${r.messages} mensajes tuyos`;
  $("#rel-progress").style.width = `${r.progress}%`;
  $("#rel-next").textContent = r.next ? `${r.progress}% hacia «${r.next}»` : "Etapa máxima alcanzada";
  const sl = $("#p-sarcasm");
  sl.value = Math.round(p.sarcasm);
  $("#v-sarcasm").textContent = SARCASM_LABELS[sl.value];
  sl.oninput = () => ($("#v-sarcasm").textContent = SARCASM_LABELS[sl.value]);
  sl.onchange = () => saveVoice({ sarcasm: +sl.value });
  $("#p-evolve").checked = p.evolve_relationship;
  $("#p-evolve").onchange = (e) => saveVoice({ evolve_relationship: e.target.checked });
}

async function renderFacts() {
  const data = await loadFactCount();
  renderRelationship(data.relationship, data.personality);
  const sel = $("#fact-category");
  if (!sel.options.length) {
    for (const [k, label] of Object.entries(data.categories)) sel.add(new Option(label, k));
  }
  const box = $("#fact-list");
  box.innerHTML = "";
  if (!data.facts.length) {
    box.innerHTML = `<div class="empty">Todavía no sé nada de ti. Háblame de tus proyectos y objetivos.</div>`;
    return;
  }
  for (const [cat, label] of Object.entries(data.categories)) {
    const items = data.facts.filter((f) => f.category === cat);
    if (!items.length) continue;
    const group = document.createElement("div");
    group.className = "fact-group";
    group.innerHTML = `<h3></h3>`;
    group.querySelector("h3").textContent = label;
    for (const f of items) {
      const row = document.createElement("div");
      row.className = "fact";
      row.innerHTML = `<span class="stars" title="Importancia"></span><span class="txt"></span>
        <span class="meta"></span><button class="icon-btn" title="Olvidar">✕</button>`;
      row.querySelector(".stars").textContent = "★".repeat(f.importance);
      row.querySelector(".txt").textContent = f.content;
      row.querySelector(".meta").textContent = (f.project ? f.project + " · " : "") + (f.source === "manual" ? "✍️" : "");
      row.querySelector("button").onclick = async () => {
        await fetch(`/api/facts/${f.id}`, { method: "DELETE" });
        renderFacts();
      };
      group.appendChild(row);
    }
    box.appendChild(group);
  }
}

$("#open-memory").onclick = () => {
  $("#memory-modal").hidden = false;
  $("#sidebar").classList.remove("open");
  renderFacts();
};
$("#close-memory").onclick = () => ($("#memory-modal").hidden = true);
$("#memory-modal").onclick = (e) => { if (e.target.id === "memory-modal") e.target.hidden = true; };
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#memory-modal").hidden = true; });
$("#fact-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const content = $("#fact-content").value.trim();
  if (!content) return;
  await fetch("/api/facts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ category: $("#fact-category").value, content, importance: 3 }),
  });
  $("#fact-content").value = "";
  renderFacts();
});
loadFactCount();

form.addEventListener("submit", (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text || busy) return;
  input.value = "";
  input.style.height = "auto";
  send(text);
});
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
});
input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = input.scrollHeight + "px";
});
modeSel.onchange = () => localStorage.setItem("mimir-mode", modeSel.value);
webBox.onchange = () => localStorage.setItem("mimir-web", webBox.checked ? "1" : "0");
$("#new-chat").onclick = newChat;
$("#toggle-side").onclick = (e) => { e.stopPropagation(); $("#sidebar").classList.toggle("open"); };
// En pantallas angostas el menú flota sobre el chat: tocar fuera lo cierra.
document.addEventListener("click", (e) => {
  const side = $("#sidebar");
  if (side.classList.contains("open") && !side.contains(e.target)) side.classList.remove("open");
});
$("#remote-logout").onclick = async () => {
  if (!confirm("¿Cerrar la sesión de Mimir en este dispositivo?")) return;
  await fetch("/api/remote/logout", { method: "POST" });
  location.replace("/login");
};

loadInfo().then(() => { loadInfo.greeting = $("#greeting")?.textContent; loadMainChat(); });
input.focus();
