"""
홈 화면 추가(앱처럼 설치) + 푸시 알림 + 개인정보 동의 기능.

app.py 맨 아래에서 "pwa.register(app, ...)" 한 줄로 연결합니다.
- 앱 설치 파일:  /manifest.webmanifest, /sw.js
- 안내 페이지:   /install (설치 방법 + QR), /privacy (개인정보처리방침)
- 학부모 동의:   /consent  (처음 로그인하면 한 번)
- 알림:          /push/subscribe, /push/unsubscribe
- 관리자:        /admin/app-settings (납부일·보호책임자·테스트 알림), 알림장 '알림 보내기'
- 자동 알림:     원비 납부일 1일 전 + 당일 오전 9시(한국시간) 이후 자동 발송
"""
import calendar
import json
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone

from flask import (
    abort,
    flash,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import base64

import models_push as mp
import pwa_icons
import webpush_lite as wp

# 한국은 서머타임이 없어서 UTC+9 고정으로 충분합니다.
KST = timezone(timedelta(hours=9))

# 개인정보처리방침/동의 문구를 고치면 이 값을 바꿔주세요. 값이 바뀌면
# 모든 학부모에게 동의 화면이 다시 한 번 나옵니다.
CONSENT_VERSION = "2026-12"

# 앱 아이콘 디자인(pwa_icons.py)을 바꾸면 이 숫자를 하나 올려주세요. 아이콘 주소 뒤에
# ?v=숫자 가 붙어서, 기기가 예전 이미지를 재사용하지 않고 새 아이콘을 받아가요.
ICON_VERSION = "2"

SITE_URL = os.environ.get("SITE_URL", "https://study-room-app-2.onrender.com")
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", SITE_URL)

# 설치 안내 페이지의 QR코드 (아래 주소의 /install 페이지로 연결).
# 사이트 주소(SITE_URL)가 아래 기본값과 다르면(예: 나중에 자기 도메인을 연결) QR은 숨겨지니,
# 그때는 QR을 새로 만들어 이 값을 바꿔주세요.
QR_URL = "https://study-room-app-2.onrender.com/install"
QR_SIZE = 33
QR_BITS = "/gCZv8Ew0xBuruErt1gktduveJLsFXG1B/qqqv4B4XwAvjZ7PhTOfZtbq9KqgoeMCdRoOO3DjOspLkkGIaSJRgnc153i2OBqTrvOossexJURx+/4A03X4Nxblu1hyhUYTXzen55y+YBZeMV/hPLq0FJdMcuqie/V1usGZuoXL9EEhk4c/qlD8QA="


def qr_svg():
    """설치 안내 QR코드를 SVG 문자열로 만들어 돌려줍니다. (이미지 파일 없이 화면에 바로 그림)"""
    if SITE_URL.rstrip("/") + "/install" != QR_URL:
        return None
    raw = base64.b64decode(QR_BITS)
    bits = "".join(f"{b:08b}" for b in raw)
    border = 4
    total = QR_SIZE + 2 * border
    rects = []
    for r in range(QR_SIZE):
        for c in range(QR_SIZE):
            if bits[r * QR_SIZE + c] == "1":
                rects.append(f'<rect x="{c + border}" y="{r + border}" width="1" height="1"/>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'shape-rendering="crispEdges" role="img" aria-label="설치 안내 페이지 QR코드">'
        f'<rect width="{total}" height="{total}" fill="#fff"/>'
        f'<g fill="#0E3B2C">{"".join(rects)}</g></svg>'
    )


# 동의 전에도 열려 있어야 하는 화면들
_CONSENT_EXEMPT = {
    "consent", "logout", "privacy", "install", "static",
    "pwa_manifest", "pwa_sw", "pwa_icon", "login", "push_subscribe", "push_unsubscribe",
    "account_password",  # 임시 비밀번호 변경 화면 (동의 화면보다 먼저 나옴)
}

_vapid_lock = threading.Lock()
_vapid_cache = None  # 한 번 읽으면 메모리에 두고 재사용 (화면마다 DB를 읽지 않도록)


# ---------------------------------------------------------------------------
# VAPID 서버 키: 환경변수가 있으면 그걸 쓰고, 없으면 처음 한 번 만들어 DB에 저장
# ---------------------------------------------------------------------------
def get_vapid_keys():
    global _vapid_cache
    if _vapid_cache:
        return _vapid_cache
    _vapid_cache = _load_vapid_keys()
    return _vapid_cache


def _load_vapid_keys():
    env_pub = os.environ.get("VAPID_PUBLIC_KEY")
    env_priv = os.environ.get("VAPID_PRIVATE_KEY")
    if env_pub and env_priv:
        return env_pub, env_priv
    pub = mp.get_setting("vapid_public")
    priv = mp.get_setting("vapid_private")
    if pub and priv:
        return pub, priv
    with _vapid_lock:
        pub = mp.get_setting("vapid_public")
        priv = mp.get_setting("vapid_private")
        if pub and priv:
            return pub, priv
        pub, priv = wp.generate_vapid_keys()
        mp.set_setting("vapid_public", pub)
        mp.set_setting("vapid_private", priv)
        return pub, priv


# ---------------------------------------------------------------------------
# 알림 보내기
# ---------------------------------------------------------------------------
def send_to_subscriptions(subs, title, body, url="/dashboard", tag=None):
    """구독 목록에 알림을 보내고 (성공 수, 실패 수)를 돌려줍니다.
    만료된 기기(앱 삭제, 알림 끔 등)는 자동으로 목록에서 지웁니다."""
    pub, priv = get_vapid_keys()
    payload = {"title": title, "body": body, "url": url}
    if tag:
        payload["tag"] = tag
    ok = fail = 0
    for s in subs:
        try:
            wp.send_push(s, payload, pub, priv, VAPID_SUBJECT)
            ok += 1
        except wp.PushGone:
            mp.remove_subscription(s["endpoint"])
            fail += 1
        except wp.PushError as e:
            print(f"[push] 전송 실패: {e}")
            fail += 1
        except Exception as e:  # 한 기기 때문에 전체가 멈추지 않도록
            print(f"[push] 예기치 않은 오류: {e}")
            fail += 1
    return ok, fail


def notify_parents(title, body, url="/dashboard", tag=None):
    return send_to_subscriptions(mp.list_subscriptions(role="parent"), title, body, url, tag)


# ---------------------------------------------------------------------------
# 원비 납부일 자동 알림
# ---------------------------------------------------------------------------
def _due_date(year, month, day):
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def payment_reminders_due(today, payment_day):
    """오늘 보내야 하는 알림 종류 목록. 예: [('D1', 납부일), ('D0', 납부일)]

    납부일 1일 전(D1)과 당일(D0)에 보냅니다. 납부일이 31일인데 그 달이 30일까지면
    그 달의 마지막 날이 납부일입니다. 월말·월초에 걸치는 경우를 위해 이번 달과 다음 달
    납부일을 모두 확인합니다."""
    result = []
    candidates = []
    y, m = today.year, today.month
    candidates.append(_due_date(y, m, payment_day))
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    candidates.append(_due_date(ny, nm, payment_day))
    for due in candidates:
        if today == due - timedelta(days=1):
            result.append(("D1", due))
        elif today == due:
            result.append(("D0", due))
    return result


def run_payment_reminders(now=None, send=True):
    """한국시간 오전 9시 이후에 오늘 보낼 납부 알림이 있으면 학부모에게 보냅니다.
    같은 알림은 DB 기록(push_log) 덕분에 하루에 한 번만 나갑니다."""
    now = now or datetime.now(KST)
    if now.hour < 9 or now.hour >= 21:
        return []
    if mp.get_setting("payment_reminder_on", "1") != "1":
        return []
    raw = mp.get_setting("payment_day", "")
    try:
        payment_day = int(raw)
    except (TypeError, ValueError):
        return []
    if not 1 <= payment_day <= 31:
        return []

    sent = []
    for kind, due in payment_reminders_due(now.date(), payment_day):
        key = f"pay-{due.isoformat()}-{kind}"
        if not mp.log_once(key):
            continue
        if kind == "D1":
            title = "내일은 원비 납부일이에요"
            body = f"{due.month}월 {due.day}일이 수강료 납부일입니다. 알림장에서 계좌와 QR을 확인해 주세요."
        else:
            title = "오늘은 원비 납부일이에요"
            body = f"{due.month}월 {due.day}일 수강료 납부일입니다. 알림장에서 계좌와 QR을 확인해 주세요."
        if send:
            ok, fail = notify_parents(title, body, url="/dashboard", tag=f"pay-{kind}")
            print(f"[push] 납부 알림 {kind} 발송: 성공 {ok} / 실패 {fail}")
        sent.append((kind, due))
    return sent


_scheduler_started = False


def start_scheduler():
    """5분마다 '오늘 보낼 알림이 있는지' 확인하는 백그라운드 스레드.
    (GitHub Actions의 keep-alive가 8분마다 사이트를 깨워두기 때문에 서버가 잠들지 않습니다.)"""
    global _scheduler_started
    if _scheduler_started:
        return
    _scheduler_started = True

    def loop():
        time.sleep(45)
        while True:
            try:
                run_payment_reminders()
            except Exception as e:
                print(f"[push] 자동 알림 확인 중 오류: {e}")
            time.sleep(300)

    threading.Thread(target=loop, daemon=True, name="payment-reminders").start()


# ---------------------------------------------------------------------------
# 라우트 등록
# ---------------------------------------------------------------------------
def register(app, *, login_required, admin_required, check_csrf, nl, academy_name):
    base_dir = os.path.dirname(os.path.abspath(__file__))

    def _settings_ctx():
        return mp.get_settings(["officer_name", "officer_contact"])

    # ---- 동의 확인 (학부모만) ----
    @app.before_request
    def require_consent():
        user = g.get("user")
        if user is None or user.is_admin:
            return None
        if request.endpoint in _CONSENT_EXEMPT or request.endpoint is None:
            return None
        if session.get("consent_v") == CONSENT_VERSION:
            return None
        if mp.has_consent(user.id, CONSENT_VERSION):
            session["consent_v"] = CONSENT_VERSION
            return None
        return redirect(url_for("consent", next=request.path))

    # ---- 앱 설치용 파일 ----
    def icon_url(name):
        return url_for("pwa_icon", name=name, v=ICON_VERSION)

    app.jinja_env.globals["icon_url"] = icon_url

    @app.route("/manifest.webmanifest")
    def pwa_manifest():
        data = {
            "name": academy_name,
            "short_name": academy_name[:12],
            "description": "학부모를 위한 성적표·알림장 확인 앱",
            "lang": "ko",
            "start_url": "/",
            "scope": "/",
            "id": "/",
            "display": "standalone",
            "orientation": "portrait",
            "background_color": "#0E3B2C",
            "theme_color": "#0E3B2C",
            "icons": [
                {"src": icon_url("icon-192.png"), "sizes": "192x192", "type": "image/png", "purpose": "any"},
                {"src": icon_url("icon-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "any"},
                {"src": icon_url("icon-maskable-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
            ],
        }
        resp = make_response(json.dumps(data, ensure_ascii=False))
        resp.headers["Content-Type"] = "application/manifest+json; charset=utf-8"
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.route("/sw.js")
    def pwa_sw():
        # 서비스워커는 사이트 전체(/)를 담당해야 하므로 static이 아닌 루트 주소로 내려줍니다.
        with open(os.path.join(base_dir, "static", "sw.js"), encoding="utf-8") as f:
            body = f.read()
        resp = make_response(body)
        resp.headers["Content-Type"] = "application/javascript; charset=utf-8"
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["Service-Worker-Allowed"] = "/"
        return resp

    @app.route("/icons/<name>")
    def pwa_icon(name):
        data = pwa_icons.icon_png(name)
        if data is None:
            abort(404)
        resp = make_response(data)
        resp.headers["Content-Type"] = "image/png"
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

    # ---- 공개 안내 페이지 ----
    @app.route("/install")
    def install():
        return render_template("install.html", site_url=SITE_URL, qr=qr_svg())

    @app.route("/privacy")
    def privacy():
        return render_template("privacy.html", consent_version=CONSENT_VERSION, **_settings_ctx())

    # ---- 학부모 동의 ----
    @app.route("/consent", methods=["GET", "POST"])
    @login_required
    def consent():
        if g.user.is_admin:
            return redirect(url_for("admin_dashboard"))
        nxt = request.args.get("next") or request.form.get("next") or ""
        if not nxt.startswith("/") or nxt.startswith("//"):
            nxt = ""
        if request.method == "POST":
            check_csrf()
            if request.form.get("agree_collect") and request.form.get("agree_child"):
                mp.add_consent(g.user.id, CONSENT_VERSION)
                session["consent_v"] = CONSENT_VERSION
                return redirect(nxt or url_for("index"))
            flash("두 항목에 모두 동의해 주셔야 서비스를 이용하실 수 있어요.", "error")
        return render_template("consent.html", next_url=nxt, **_settings_ctx())

    # ---- 푸시 구독 ----
    def _json_csrf_ok():
        token = request.headers.get("X-CSRF-Token", "")
        return bool(token) and token == session.get("csrf_token")

    @app.route("/push/subscribe", methods=["POST"])
    @login_required
    def push_subscribe():
        if not _json_csrf_ok():
            return jsonify({"ok": False, "error": "csrf"}), 400
        data = request.get_json(silent=True) or {}
        keys = data.get("keys") or {}
        endpoint = data.get("endpoint") or ""
        p256dh = keys.get("p256dh") or ""
        auth = keys.get("auth") or ""
        if not (endpoint.startswith("https://") and p256dh and auth):
            return jsonify({"ok": False, "error": "invalid"}), 400
        mp.save_subscription(g.user.id, endpoint, p256dh, auth, request.headers.get("User-Agent", ""))
        return jsonify({"ok": True})

    @app.route("/push/unsubscribe", methods=["POST"])
    @login_required
    def push_unsubscribe():
        if not _json_csrf_ok():
            return jsonify({"ok": False, "error": "csrf"}), 400
        data = request.get_json(silent=True) or {}
        endpoint = data.get("endpoint") or ""
        if endpoint:
            mp.remove_subscription(endpoint, user_id=g.user.id)
        return jsonify({"ok": True})

    @app.context_processor
    def inject_push():
        # 학부모 화면의 '알림 켜기' 카드가 쓰는 서버 공개키
        try:
            return {"vapid_public_key": get_vapid_keys()[0] if g.get("user") else ""}
        except Exception:
            return {"vapid_public_key": ""}

    # ---- 관리자: 알림장 알림 보내기 ----
    @app.route("/admin/newsletters/<int:newsletter_id>/notify", methods=["POST"])
    @admin_required
    def newsletter_notify(newsletter_id):
        check_csrf()
        data = nl.get_newsletter(newsletter_id)
        if not data:
            abort(404)
        title = f"{academy_name} 알림장이 올라왔어요"
        body = f"{data['year']}년 {data['month']}월 알림장을 확인해 주세요."
        ok, fail = notify_parents(title, body, url="/dashboard", tag="newsletter")
        if ok == 0 and fail == 0:
            flash("알림을 켠 학부모가 아직 없어요. 학부모님이 앱에서 '알림 켜기'를 해야 알림이 가요.", "error")
        else:
            msg = f"알림을 보냈어요 (성공 {ok}대"
            msg += f", 실패 {fail}대)" if fail else ")"
            flash(msg, "success")
        return redirect(url_for("newsletter_list"))

    # ---- 관리자: 앱·알림 설정 ----
    @app.route("/admin/app-settings", methods=["GET", "POST"])
    @admin_required
    def app_settings():
        if request.method == "POST":
            check_csrf()
            raw_day = request.form.get("payment_day", "").strip()
            if raw_day:
                try:
                    day = int(raw_day)
                    if not 1 <= day <= 31:
                        raise ValueError
                except ValueError:
                    flash("납부일은 1~31 사이 숫자로 입력해 주세요.", "error")
                    return redirect(url_for("app_settings"))
                mp.set_setting("payment_day", str(day))
            else:
                mp.set_setting("payment_day", "")
            mp.set_setting("payment_reminder_on", "1" if request.form.get("payment_reminder_on") else "0")
            mp.set_setting("officer_name", request.form.get("officer_name", "").strip()[:60])
            mp.set_setting("officer_contact", request.form.get("officer_contact", "").strip()[:120])
            flash("설정을 저장했어요.", "success")
            return redirect(url_for("app_settings"))
        s = mp.get_settings(["payment_day", "payment_reminder_on", "officer_name", "officer_contact"])
        if s["payment_reminder_on"] == "":
            s["payment_reminder_on"] = "1"
        return render_template(
            "admin_app_settings.html",
            s=s,
            subscribed_parents=mp.count_subscribed_parents(),
            my_devices=len(mp.list_subscriptions(user_id=g.user.id)),
        )

    @app.route("/admin/app-settings/test-push", methods=["POST"])
    @admin_required
    def app_test_push():
        check_csrf()
        subs = mp.list_subscriptions(user_id=g.user.id)
        if not subs:
            flash("이 계정으로 알림을 켠 기기가 없어요. 관리자 화면에서 '이 기기에서 알림 켜기'를 먼저 눌러주세요.", "error")
        else:
            ok, fail = send_to_subscriptions(
                subs, f"{academy_name} 테스트 알림", "알림이 잘 도착했어요!", url="/admin", tag="test"
            )
            flash(f"테스트 알림을 보냈어요 (성공 {ok}대, 실패 {fail}대)", "success" if ok else "error")
        return redirect(url_for("app_settings"))

    start_scheduler()
