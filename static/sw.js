/* 서비스워커 - 푸시 알림을 받아서 보여주고, 알림을 누르면 해당 화면을 엽니다.
   화면 내용을 저장(캐시)하지 않기 때문에 사이트를 고치면 앱에도 바로 반영됩니다. */
self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (event) { event.waitUntil(self.clients.claim()); });

self.addEventListener('push', function (event) {
  var data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) {
    data = { title: '알림', body: event.data ? event.data.text() : '' };
  }
  var title = data.title || '알림';
  var options = {
    body: data.body || '',
    icon: '/icons/icon-192.png',
    tag: data.tag || undefined,
    data: { url: data.url || '/dashboard' }
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', function (event) {
  event.notification.close();
  var url = (event.notification.data && event.notification.data.url) || '/';
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
      for (var i = 0; i < list.length; i++) {
        var c = list[i];
        if ('focus' in c) {
          if ('navigate' in c) { try { c.navigate(url); } catch (e) {} }
          return c.focus();
        }
      }
      return self.clients.openWindow(url);
    })
  );
});
