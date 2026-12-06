const PAGINA = '/kbot-mobil/';

self.addEventListener('install', v_eveniment => {
  v_eveniment.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', v_eveniment => {
  v_eveniment.waitUntil(self.clients.claim());
});

self.addEventListener('push', v_eveniment => {
  let tag = 'kbot-mobil';
  if (v_eveniment.data) {
    try {
      const date = v_eveniment.data.json();
      if (/^[0-9a-f]{32}$/.test(date?.tag)) tag = date.tag;
    } catch (v_eroare) {
      console.warn('KbotMobil: datele notificării nu au putut fi citite.', v_eroare.name);
    }
  }
  v_eveniment.waitUntil(self.registration.showNotification('KBOT Mobil', {
    body: 'Ai documente de semnat în KBOT',
    icon: `${PAGINA}icon-192.png`,
    tag,
  }));
});

self.addEventListener('notificationclick', v_eveniment => {
  v_eveniment.notification.close();
  v_eveniment.waitUntil(deschideLista());
});

async function deschideLista() {
  const adresa = new URL(PAGINA, self.location.origin).href;
  const ferestre = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  const existenta = ferestre.find(v_fereastra => v_fereastra.url === adresa);
  if (existenta) {
    await existenta.focus();
    existenta.postMessage({ actiune: 'reincarca-documente' });
  } else {
    await self.clients.openWindow(adresa);
  }
}
