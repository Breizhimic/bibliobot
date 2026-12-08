/* Service worker BiblioBot.
   Role : rendre l'app installable et afficher l'interface meme PC eteint.

   Strategie « reseau d'abord » pour l'interface : quand le PC repond, on prend
   toujours la version fraiche (et on met le cache a jour) ; le cache ne sert
   que hors connexion. La premiere version servait le cache d'abord : une app
   installee sur l'ecran d'accueil gardait alors l'ancienne interface
   indefiniment apres une mise a jour.

   Les donnees (/api/) ne passent jamais par le cache : un catalogue perime
   serait pire qu'un message d'erreur. */
'use strict';

const CACHE = 'bibliobot-v4';   // changer ce nom purge les anciens caches
const COQUILLE = [
  '/',
  '/static/style.css',
  '/static/app.js',
  '/static/icon-192.png',
  '/static/icon-180.png',
  '/manifest.webmanifest',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE).then((c) => c.addAll(COQUILLE)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((noms) => Promise.all(noms.filter((n) => n !== CACHE).map((n) => caches.delete(n))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/')) return;

  event.respondWith(
    fetch(event.request)
      .then((reponse) => {
        if (reponse.ok && COQUILLE.includes(url.pathname)) {
          const copie = reponse.clone();
          caches.open(CACHE).then((c) => c.put(event.request, copie));
        }
        return reponse;
      })
      .catch(() => caches.match(event.request).then((r) => r || caches.match('/')))
  );
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((liste) => {
      for (const client of liste) {
        if ('focus' in client) return client.focus();
      }
      return self.clients.openWindow('/');
    })
  );
});
