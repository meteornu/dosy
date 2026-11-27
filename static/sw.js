// Dosy service worker: only used for push reminders (no offline caching).
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("push", (e) => {
  const d = e.data ? e.data.json() : {};
  // iOS revokes the subscription if a push doesn't show a notification, so always show one.
  e.waitUntil(self.registration.showNotification(d.title || "Dosy", {
    body: d.body || "",
    tag: d.tag,
    icon: "/icon-192.png?v=2",
    data: { url: d.url || "/" },
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL(e.notification.data?.url || "/", self.location.origin).href;
  e.waitUntil((async () => {
    const [win] = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    if (!win) return self.clients.openWindow(url);
    await win.focus();
    return win.navigate(url).catch(() => {});
  })());
});
