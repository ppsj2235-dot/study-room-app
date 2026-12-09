/* '알림 켜기' 카드 - 학부모/관리자 화면에서 이 기기의 알림을 켜고 끕니다. */
(function () {
  var box = document.getElementById('push-box');
  if (!box) return;
  var msgEl = document.getElementById('push-msg');
  var btn = document.getElementById('push-btn');
  var keyB64 = box.getAttribute('data-key') || '';
  var csrf = box.getAttribute('data-csrf') || '';
  var installUrl = box.getAttribute('data-install') || '/install';

  var ua = navigator.userAgent || '';
  var isIOS = /iphone|ipad|ipod/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  var standalone = (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) || navigator.standalone === true;
  var supported = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;

  function show(text, html) { if (html) msgEl.innerHTML = text; else msgEl.textContent = text; }
  function setBtn(label, handler, hidden) {
    btn.hidden = !!hidden;
    btn.textContent = label || '';
    btn.onclick = handler || null;
    btn.disabled = false;
  }
  function urlB64ToUint8Array(b64) {
    var padding = '='.repeat((4 - b64.length % 4) % 4);
    var base64 = (b64 + padding).replace(/-/g, '+').replace(/_/g, '/');
    var raw = atob(base64);
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }
  function post(path, body) {
    return fetch(path, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify(body)
    }).then(function (r) { if (!r.ok) throw new Error('server ' + r.status); return r.json(); });
  }

  function renderOn(sub) {
    show('이 기기에서 알림이 켜져 있어요.');
    setBtn('알림 끄기', function () {
      btn.disabled = true;
      var endpoint = sub.endpoint;
      sub.unsubscribe().then(function () { return post('/push/unsubscribe', { endpoint: endpoint }); })
        .then(function () { renderOff(); })
        .catch(function () { show('알림을 끄지 못했어요. 잠시 후 다시 시도해 주세요.'); btn.disabled = false; });
    });
  }

  function renderOff() {
    show('알림장이 올라오거나 원비 납부일이 되면 알려드려요.');
    setBtn('알림 켜기', function () {
      btn.disabled = true;
      // 아이폰은 '직접 눌러은 동작' 안에서만 허용 창이 뜨기 때문에 여기서 바로 요청합니다.
      Notification.requestPermission().then(function (perm) {
        if (perm !== 'granted') {
          show('알림이 허용되지 않았어요. 휴대폰 설정에서 이 앱의 알림을 허용해 주세요.');
          btn.disabled = false;
          return;
        }
        return navigator.serviceWorker.ready.then(function (reg) {
          return reg.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: urlB64ToUint8Array(keyB64)
          });
        }).then(function (sub) {
          return post('/push/subscribe', sub.toJSON()).then(function () { renderOn(sub); });
        });
      }).catch(function (e) {
        show('알림을 켜지 못했어요. 잠시 후 다시 시도해 주세요.');
        btn.disabled = false;
        if (window.console) console.error(e);
      });
    });
  }

  if (!supported) {
    setBtn('', null, true);
    if (isIOS && !standalone) {
      show('아이폰에서는 <b>홈 화면에 추가</b>한 앱에서만 알림을 켤 수 있어요. <a href="' + installUrl + '">설치 방법 보기</a>', true);
    } else if (isIOS) {
      show('이 아이폰은 앱 알림을 지원하지 않아요. iOS 16.4 이상으로 업데이트해 주세요.');
    } else {
      show('이 브라우저는 알림을 지원하지 않아요. 크롬이나 삼성 인터넷으로 열어주세요.');
    }
    return;
  }
  if (Notification.permission === 'denied') {
    setBtn('', null, true);
    show('알림이 차단되어 있어요. 휴대폰 설정에서 이 앱의 알림을 허용한 뒤 다시 열어주세요.');
    return;
  }
  navigator.serviceWorker.ready.then(function (reg) {
    return reg.pushManager.getSubscription();
  }).then(function (sub) {
    if (sub) {
      // 같은 기기가 서버에 이 계정으로 등록되어 있도록 한 번 더 맞춰둡니다.
      post('/push/subscribe', sub.toJSON()).catch(function () {});
      renderOn(sub);
    } else {
      renderOff();
    }
  }).catch(function () { show('알림 상태를 확인하지 못했어요.'); });
})();
