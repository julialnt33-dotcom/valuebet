// ValueBet : application hors ligne + notifications
// Changer le numéro de CACHE dès qu'une affiche ou une police change : elles sont lues dans la copie locale.
const CACHE = "valuebet-verrou-1";
const NOTIFS = "vb-notifs";        // notifications reçues : relisibles dans « À jouer » (une notification touchée disparaît)
const SHELL = ["./", "./index.html", "./manifest.webmanifest", "./icon-192.png", "./icon-512.png", "./badge.png",
  "./shrikhand.woff2", "./bricolage.woff2", "./fond-play-m.webp", "./fond-statpicks-m.webp", "./fond-combos-m.webp", "./fond-boost-m.webp", "./fond-learn-m.webp"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE && k !== NOTIFS).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
// Données : toujours le réseau d'abord (cotes fraîches), la dernière copie si hors ligne.
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin) return;
  const page = u.origin + u.pathname;      // sans « ?t=… » : une seule copie de chaque fichier, la plus récente
  const net = () => fetch(e.request).then(r => {
    if (r.ok) { const copy = r.clone(); caches.open(CACHE).then(c => c.put(page, copy)); }
    return r;
  });
  if (/\.(woff2|webp)$/.test(u.pathname)) e.respondWith(caches.match(page).then(r => r || net()));
  else e.respondWith(net().catch(() => caches.match(page).then(r => r || Response.error())));
});

self.addEventListener("push", e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = {body: e.data && e.data.text()}; }
  e.waitUntil(Promise.all([
    self.registration.showNotification(d.title || "ValueBet", {
      body: d.body || "", icon: "icon-192.png", badge: "badge.png", tag: d.tag || undefined,
      renotify: !!d.tag, data: {url: d.url || "./#play"}
    }),
    keep({at: new Date().toISOString(), title: d.title || "ValueBet", body: d.body || ""}).catch(() => {})
  ]).then(() => self.clients.matchAll({type: "window", includeUncontrolled: true}))
    .then(ws => ws.forEach(w => w.postMessage({type: "notif"}))));
});
async function keep(item){
  const c = await caches.open(NOTIFS), r = await c.match("notifs.json");
  let L = r ? await r.json() : [];
  L = [item, ...L].filter(n => Date.now() - Date.parse(n.at) < 48 * 3600e3).slice(0, 30);
  await c.put("notifs.json", new Response(JSON.stringify(L), {headers: {"Content-Type": "application/json"}}));
}
self.addEventListener("notificationclick", e => {
  e.notification.close();
  const url = new URL((e.notification.data && e.notification.data.url) || "./#play", self.registration.scope).href;
  e.waitUntil(self.clients.matchAll({type: "window", includeUncontrolled: true}).then(ws => {
    for (const w of ws) { if (w.url.startsWith(self.registration.scope)) { w.navigate(url); return w.focus(); } }
    return self.clients.openWindow(url);
  }));
});
