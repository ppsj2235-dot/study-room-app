# -*- coding: utf-8 -*-
"""보안 헤더 · 쿠키 Secure 자동 적용 · 관리자 2차 비밀번호(로그인 잠금 해제).

2차 비밀번호는 코드에 적지 않고, 관리자가 '보안 설정' 화면에서 직접 정하면
암호화(해시)해서 DB(app_settings)에만 저장합니다. (소스코드가 공개 저장소라서
코드에 적으면 누구나 볼 수 있기 때문입니다)

쓰임새: 누군가 관리자 아이디로 일부러 로그인을 여러 번 틀려서 15분 동안 잠겼을 때,
관리자가 2차 비밀번호를 넣으면 잠금만 풀립니다. (로그인 자체는 원래 비밀번호가 있어야 합니다)
2차 비밀번호를 무작위로 대입하지 못하도록 전체 5회 실패하면 30분간 시도를 막습니다.
"""
import os
import threading
import time

from flask import flash, redirect, render_template, request, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import models
import models_push as mp
import students

UNLOCK_KEY = "admin_unlock_hash"
UNLOCK_MAX_FAILS = 5
UNLOCK_WINDOW = 30 * 60

_unlock_fails = []
_unlock_lock = threading.Lock()

# 화면이 쓰는 외부 주소는 구글 폰트뿐이라 그것만 허용합니다. (인라인 스타일·스크립트는
# 기존 화면들이 쓰고 있어서 허용하되, 다른 사이트의 스크립트·프레임·폼 전송은 막습니다)
CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline'",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com data:",
    "img-src 'self' data: blob:",
    "connect-src 'self'",
    "frame-ancestors 'self'",
    "base-uri 'self'",
    "form-action 'self'",
    "object-src 'none'",
])


def _unlock_blocked():
    now = time.time()
    with _unlock_lock:
        _unlock_fails[:] = [t for t in _unlock_fails if now - t < UNLOCK_WINDOW]
        return len(_unlock_fails) >= UNLOCK_MAX_FAILS


def _unlock_add_fail():
    with _unlock_lock:
        _unlock_fails.append(time.time())


def register(app, *, admin_required, check_csrf):
    # Render(운영 서버)에서는 로그인 쿠키에 Secure 표시를 자동으로 붙입니다.
    # (Render가 항상 켜두는 RENDER 환경변수로 판단하므로 따로 설정할 필요가 없어요)
    if os.environ.get("RENDER"):
        app.config["SESSION_COOKIE_SECURE"] = True

    @app.after_request
    def security_headers(resp):
        h = resp.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "SAMEORIGIN")  # 알림장 미리보기(같은 사이트 안의 프레임)는 허용
        h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
        h.setdefault("Content-Security-Policy", CSP)
        if request.is_secure or request.headers.get("X-Forwarded-Proto", "").lower() == "https":
            h.setdefault("Strict-Transport-Security", "max-age=15552000")
        return resp

    # ---- 로그인 잠금 해제 (관리자 2차 비밀번호) ----
    @app.route("/login/unlock", methods=["POST"])
    def login_unlock():
        check_csrf()
        username = request.form.get("username", "").strip()
        code = request.form.get("unlock_code", "")
        target = models.get_user_by_username(username) if username else None

        def fail(message, show=True):
            flash(message, "error")
            return render_template("login_locked.html", username=username, show_unlock=show), 400

        if target is None or not target.is_admin:
            return fail("이 계정은 2차 비밀번호로 풀 수 없어요. 15분 뒤에 다시 시도해 주세요.", show=False)
        if _unlock_blocked():
            return fail("2차 비밀번호를 여러 번 틀려서 30분 동안 막혔어요. 잠시 뒤 다시 시도해 주세요.", show=False)
        stored = mp.get_setting(UNLOCK_KEY)
        if not stored:
            return fail("2차 비밀번호가 아직 설정되어 있지 않아요. 15분 뒤에 다시 시도해 주세요.", show=False)
        if not check_password_hash(stored, code):
            _unlock_add_fail()
            return fail("2차 비밀번호가 맞지 않아요.")
        students.clear_fails_for(username)
        flash("로그인 잠금이 풀렸어요. 비밀번호로 다시 로그인해 주세요.", "success")
        return redirect(url_for("login"))

    # ---- 관리자: 2차 비밀번호 설정 ----
    @app.route("/admin/security", methods=["GET", "POST"])
    @admin_required
    def admin_security():
        from flask import g

        configured = bool(mp.get_setting(UNLOCK_KEY))
        if request.method == "POST":
            check_csrf()
            current = request.form.get("current_password", "")
            code1 = request.form.get("unlock_code", "")
            code2 = request.form.get("unlock_code2", "")
            errors = []
            if not models.verify_password(g.user, current):
                errors.append("현재 로그인 비밀번호가 맞지 않아요.")
            if len(code1) < 4:
                errors.append("2차 비밀번호는 4자 이상으로 정해주세요.")
            if code1 != code2:
                errors.append("2차 비밀번호 두 칸이 서로 달라요.")
            if code1 and code1 == current:
                errors.append("로그인 비밀번호와 다른 값으로 정해주세요.")
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_template("admin_security.html", configured=configured), 400
            mp.set_setting(UNLOCK_KEY, generate_password_hash(code1))
            flash("2차 비밀번호가 저장되었어요.", "success")
            return redirect(url_for("admin_security"))
        return render_template("admin_security.html", configured=configured)
