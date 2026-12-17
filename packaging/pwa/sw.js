// Gemmer appens egne filer, så den virker uden internet. Dine data ligger i IndexedDB, ikke her.
const C = 'aktieportefolje-__VERSION__';
const FILES = ['./', 'index.html', 'app.html', 'manifest.webmanifest', 'ikon-180.png', 'ikon-192.png', 'ikon-512.png'];
self.addEventListener('install', e => { e.waitUntil(caches.open(C).then(c => c.addAll(FILES)).then(() => self.skipWaiting())); });
self.addEventListener('activate', e => { e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== C).map(k => caches.delete(k)))).then(() => self.clients.claim())); });
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (u.origin !== location.origin || e.request.method !== 'GET') return;
  // tekstgenkendelsen er stor og ændrer sig ikke: gemt kopi først
  if (u.pathname.includes('/ocr/')) { e.respondWith(caches.match(e.request).then(r => r || fetch(e.request).then(r2 => { const cp = r2.clone(); caches.open(C).then(c => c.put(e.request, cp)); return r2; }))); return; }
  // net først, så nye versioner kommer med det samme; gemt kopi uden net
  e.respondWith(fetch(e.request).then(r => { const cp = r.clone(); caches.open(C).then(c => c.put(e.request, cp)); return r; })
    .catch(() => caches.match(e.request).then(r => r || caches.match('index.html'))));
});
