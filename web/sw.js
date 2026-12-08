// Service worker de Mimir: hace la app instalable y muestra una página amable sin conexión.
// No guarda en caché el chat ni la API: todo viene siempre de tu Mimir.
const SHELL = "mimir-shell-v1";
const OFFLINE = `<!doctype html><html lang="es"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Mimir sin conexión</title>
<body style="background:#050b14;color:#cfe8ff;font-family:system-ui;display:grid;place-items:center;height:100vh;margin:0;text-align:center">
<div><div style="font-size:48px">🔌</div><h2>No llego a Mimir</h2>
<p style="opacity:.75;max-width:300px">Revisa que tu PC (o servidor) esté encendido y que Tailscale esté conectado en este teléfono.</p>
<button onclick="location.reload()" style="padding:10px 18px;border-radius:8px;border:0;background:#35d0ff;color:#04111c;font-weight:600">Reintentar</button></div>`;

self.addEventListener("install", (e) => { self.skipWaiting(); });
self.addEventListener("activate", (e) => { e.waitUntil(self.clients.claim()); });
self.addEventListener("fetch", (e) => {
  if (e.request.mode !== "navigate") return; // la API y los archivos van directo a la red
  e.respondWith(fetch(e.request).catch(() => new Response(OFFLINE, { headers: { "Content-Type": "text/html; charset=utf-8" } })));
});
