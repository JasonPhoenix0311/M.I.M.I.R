// Orbe de Mimir: presencia mínima en la esquina de la pantalla.
// Dibuja una forma generativa que reacciona al estado (escuchando, pensando, hablando)
// y hace de "cliente de voz" sin ventana: envía lo que dices y reproduce las respuestas.

const canvas = document.getElementById("orb");
const ctx = canvas.getContext("2d");

// ---------------------------------------------------------------- estado

let state = "preparing";   // preparing | listening | transcribing | thinking | speaking | muted
let micLevel = 0;          // nivel de tu voz (lo envía el servidor)
let voiceLevel = 0;        // nivel de la voz de Mimir (analizador de audio)
let conversationId = null;
let mode = "general", web = false;
let closing = false;

const COLORS = {
  preparing:    [80, 110, 140],
  listening:    [53, 208, 255],
  transcribing: [120, 160, 255],
  thinking:     [150, 120, 255],
  speaking:     [255, 181, 71],
  muted:        [255, 107, 107],
};
let color = [...COLORS.preparing];

// ---------------------------------------------------------------- dibujo

function resize() {
  const dpr = window.devicePixelRatio || 1;
  canvas.width = innerWidth * dpr;
  canvas.height = innerHeight * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}
addEventListener("resize", resize);
resize();

// Ruido suave a base de senos superpuestos: deforma el contorno de forma orgánica.
function wobble(angle, t, energy) {
  return (
    Math.sin(angle * 3 + t * 1.3) * 0.5 +
    Math.sin(angle * 5 - t * 2.1) * 0.3 +
    Math.sin(angle * 7 + t * 0.7) * 0.2
  ) * energy;
}

function frame(ms) {
  const t = ms / 1000;
  const w = innerWidth, h = innerHeight, cx = w / 2, cy = h / 2;
  const R = Math.min(w, h) * 0.27;

  // Transición suave de color entre estados.
  const target = COLORS[state] || COLORS.listening;
  color = color.map((c, i) => c + (target[i] - c) * 0.08);
  const [r, g, b] = color.map(Math.round);
  const rgba = (a) => `rgba(${r},${g},${b},${a})`;

  const level = state === "speaking" ? voiceLevel : state === "listening" ? micLevel : 0;
  const breathe = state === "muted" ? 0 : Math.sin(t * (state === "thinking" ? 4 : 1.6)) * 0.04;
  const energy = 0.05 + level * 0.35 + (state === "thinking" ? 0.08 : 0);

  ctx.clearRect(0, 0, w, h);
  const bg = ctx.createRadialGradient(cx, cy, 0, cx, cy, Math.max(w, h) * 0.75);
  bg.addColorStop(0, "#0b1a2e");
  bg.addColorStop(1, "#050b14");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, w, h);

  // Halo exterior (se desvanece antes del borde para no dejar un cuadrado visible)
  const halo = ctx.createRadialGradient(cx, cy, R * 0.6, cx, cy, Math.min(R * 2.1, Math.min(w, h) / 2 - 2));
  halo.addColorStop(0, rgba(0.35 + level * 0.4));
  halo.addColorStop(1, rgba(0));
  ctx.fillStyle = halo;
  ctx.fillRect(0, 0, w, h);

  // Capas de contorno generativo (varias, desfasadas: efecto de energía viva)
  for (let layer = 3; layer >= 0; layer--) {
    const scale = 1 + layer * 0.13 + breathe + level * 0.25;
    ctx.beginPath();
    for (let i = 0; i <= 96; i++) {
      const a = (i / 96) * Math.PI * 2;
      const rad = R * scale * (1 + wobble(a, t + layer * 1.7, energy * (1 + layer * 0.4)));
      const x = cx + Math.cos(a) * rad, y = cy + Math.sin(a) * rad;
      i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
    }
    ctx.closePath();
    ctx.strokeStyle = rgba(0.55 - layer * 0.12);
    ctx.lineWidth = layer === 0 ? 2.2 : 1.2;
    ctx.stroke();
  }

  // Núcleo
  const core = ctx.createRadialGradient(cx, cy, 0, cx, cy, R * (0.85 + level * 0.3));
  core.addColorStop(0, `rgba(255,255,255,${0.85})`);
  core.addColorStop(0.25, rgba(0.95));
  core.addColorStop(1, rgba(0));
  ctx.fillStyle = core;
  ctx.beginPath();
  ctx.arc(cx, cy, R * (0.85 + level * 0.3), 0, Math.PI * 2);
  ctx.fill();

  // Partículas orbitando mientras piensa o entiende
  if (state === "thinking" || state === "transcribing") {
    for (let i = 0; i < 8; i++) {
      const a = t * 2.2 + (i / 8) * Math.PI * 2;
      const rr = R * 1.45;
      ctx.fillStyle = rgba(0.9 - i * 0.08);
      ctx.beginPath();
      ctx.arc(cx + Math.cos(a) * rr, cy + Math.sin(a) * rr, 2.4, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  // Silenciado: barra cruzada discreta
  if (state === "muted") {
    ctx.strokeStyle = "rgba(255,107,107,.9)";
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.moveTo(cx - R * 0.5, cy + R * 0.5);
    ctx.lineTo(cx + R * 0.5, cy - R * 0.5);
    ctx.stroke();
  }

  micLevel *= 0.85; // cae solo si no llegan nuevos niveles
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

// ---------------------------------------------------------------- voz de Mimir

let audioCtx = null, analyser = null, currentAudio = null, speechToken = 0;

function speakable(text) {
  return text
    .replace(/<[^>]+>/g, " ")
    .replace(/\*\*Fuentes:\*\*[\s\S]*$/i, "")
    .replace(/```[\s\S]*?```/g, " Te dejé el código en la ventana de Mimir. ")
    .replace(/^\|.*\|$/gm, "")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/[*_`#>~]+/g, "")
    .replace(/^\s*[-•]\s+/gm, "")
    .replace(/\n{2,}/g, ". ")
    .replace(/\s+/g, " ")
    .trim();
}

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

function trackLevel(audio) {
  try {
    audioCtx = audioCtx || new AudioContext();
    const src = audioCtx.createMediaElementSource(audio);
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 512;
    src.connect(analyser);
    analyser.connect(audioCtx.destination);
    const data = new Uint8Array(analyser.fftSize);
    const tick = () => {
      if (audio.paused || audio.ended) { voiceLevel *= 0.8; if (voiceLevel > 0.01) requestAnimationFrame(tick); return; }
      analyser.getByteTimeDomainData(data);
      let sum = 0;
      for (const v of data) sum += ((v - 128) / 128) ** 2;
      voiceLevel = Math.min(1, Math.sqrt(sum / data.length) * 4);
      requestAnimationFrame(tick);
    };
    tick();
  } catch {}
}

async function speak(text) {
  const token = ++speechToken;
  const parts = chunks(speakable(text));
  const fetchAudio = (t) =>
    fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: t }) })
      .then((r) => (r.ok ? r.blob() : Promise.reject()));
  try {
    let next = parts.length ? fetchAudio(parts[0]) : null;
    for (let i = 0; i < parts.length; i++) {
      const blob = await next;
      if (token !== speechToken) return;
      if (i + 1 < parts.length) next = fetchAudio(parts[i + 1]);
      state = "speaking";
      await new Promise((resolve) => {
        currentAudio = new Audio(URL.createObjectURL(blob));
        currentAudio.onended = currentAudio.onerror = resolve;
        trackLevel(currentAudio);
        currentAudio.play().catch(resolve);
      });
    }
  } catch {}
}

function stopSpeaking() {
  speechToken++;
  if (currentAudio) { currentAudio.pause(); currentAudio = null; }
}

// ---------------------------------------------------------------- conversación

const post = (url, body) => fetch(url, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
});

async function ask(message) {
  state = "thinking";
  let reply = "";
  // Si el cerebro no responde en 90 s, abortamos en vez de quedarnos "pensando".
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 90000);
  try {
    const res = await fetch("/api/chat", {
      signal: ctrl.signal,
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, conversation_id: conversationId, mode, web_search: web, conversation: true }),
    });
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    outer: while (true) {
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
        else if (ev.type === "error") reply += " " + ev.message;
        else if (ev.type === "reply_end") break outer; // el aprendizaje sigue en el servidor
      }
    }
    reader.cancel().catch(() => {});
    if (reply.trim()) await speak(reply);
  } catch (e) {
    await speak(e.name === "AbortError"
      ? "Los modelos están saturados y no me responden. Dame un momento y vuelve a intentarlo."
      : "Perdona, se me cortó la conexión con el cerebro. Inténtalo de nuevo.");
  } finally {
    clearTimeout(timer);
    post("/api/voice/conversation/resume");
    if (state === "speaking" || state === "thinking") state = "listening";
  }
}

function runCommand(c) {
  switch (c.action) {
    case "mode": mode = c.value; break;
    case "web": web = !!c.value; break;
    case "new_chat": conversationId = null; break;
    case "stop_speaking": case "cancel": stopSpeaking(); break;
    case "conversation": if (!c.value) close(); break;
    case "hide": close(); break;
    case "night_review": state = "thinking"; break;
    case "music":
      // Ya se ejecutó en el servidor; si falló, lo decimos (si salió bien, ya suena la música).
      if (c.result && !/^[▶⏸⏭⏮🔊]/u.test(c.result)) speak(c.result);
      break;
  }
}

function close() {
  if (closing) return;
  closing = true;
  stopSpeaking();
  post("/api/desktop/orb/close");
}

// ---------------------------------------------------------------- eventos del servidor

function connect() {
  const es = new EventSource("/api/events");
  es.onmessage = (e) => {
    const ev = JSON.parse(e.data);
    if (ev.type === "conversation_state") {
      if (!ev.on) { if (ev.state === "off") setTimeout(close, 600); return; }
      if (ev.state !== "listening" || state !== "speaking") state = ev.state;
    } else if (ev.type === "mic_level") {
      micLevel = Math.max(micLevel, Math.min(1, ev.v * 12));
    } else if (ev.type === "voice_text" && ev.client === "orb") {
      ev.commands.forEach(runCommand);
      if (ev.message && !closing) ask(ev.message);
    } else if (ev.type === "barge_in") {
      stopSpeaking();
    } else if (ev.type === "speak" && ev.client === "orb") {
      // Luz Nocturna y otros mensajes que Mimir solo dice en voz alta.
      if (ev.conversation_id) conversationId = ev.conversation_id;
      speak(ev.text).finally(() => {
        if (ev.resume) post("/api/voice/conversation/resume");
        if (state === "speaking") state = "listening";
      });
    }
  };
  es.onerror = () => { es.close(); if (!closing) setTimeout(connect, 2000); };
}

fetch("/api/info").then((r) => r.json()).then((info) => {
  mode = info.last_mode || "general";
  web = !!info.last_web;
  if (info.conversation_state && info.conversation_state !== "off") state = info.conversation_state;
});
connect();

// ---------------------------------------------------------------- interacción

let clickTimer = null;
document.body.addEventListener("click", (e) => {
  if (e.target.id === "close") return;
  clearTimeout(clickTimer);
  clickTimer = setTimeout(() => {   // clic simple: silenciar / activar micro
    const muted = state !== "muted";
    post("/api/voice/conversation/mute", { muted });
    state = muted ? "muted" : "listening";
  }, 250);
});
document.body.addEventListener("dblclick", () => {  // doble clic: ventana completa
  clearTimeout(clickTimer);
  post("/api/desktop/show");
});
document.getElementById("close").addEventListener("click", close);
