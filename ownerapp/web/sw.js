// The push is empty. It wakes this script, which asks our own server what happened.
self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()))

self.addEventListener('push', e => e.waitUntil((async () => {
  let a = null
  try { a = (await (await fetch('/api/alarm', { credentials: 'same-origin' })).json()).alert } catch {}
  const n = a || { id: '', title: 'New alert', text: 'Open the app to see it.', urgent: true }
  await self.registration.showNotification(n.title, {
    body: n.text, icon: '/icon-192.png', badge: '/icon-192.png', tag: n.id || 'alert', renotify: true,
    requireInteraction: n.urgent, vibrate: n.urgent ? [600, 200, 600, 200, 600, 200, 1200] : [200],
    data: { id: n.id, urgent: n.urgent },
  })
})()))

self.addEventListener('notificationclick', e => {
  e.notification.close()
  const url = '/' + (e.notification.data.id ? '#' + e.notification.data.id : '')
  e.waitUntil((async () => {
    const open = (await self.clients.matchAll({ type: 'window', includeUncontrolled: true }))[0]
    if (open) { await open.navigate(url).catch(() => {}); return open.focus() }
    return self.clients.openWindow(url)
  })())
})
