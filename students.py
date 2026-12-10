# -*- coding: utf-8 -*-
"""학생 코드 · 학생 일괄 등록 · 학부모 비밀번호 변경 · 로그인 시도 제한.

관리자 화면(모두 관리자만 접근 가능)
  /admin/students               학생 코드 목록 + 일괄 등록 화면
  /admin/students/template.xlsx 일괄 등록 양식 내려받기 (0번 줄은 예시)
  /admin/students/import        양식 업로드 처리
  /admin/students/export.csv    학생 코드 목록 내려받기 (구글시트에 붙여넣기용)
학부모·관리자 화면
  /account/password             비밀번호 변경 (관리자는 아이디도 변경 가능)

일괄 등록 규칙
  - 아이디 = 학생 이름 (같은 이름이 이미 있으면 '이름_학생코드')
  - 처음 비밀번호 = 생년월일 8자리(YYYYMMDD). 생년월일은 비밀번호를 만드는 데만 쓰고
    저장하지 않습니다. 임시 비밀번호는 14일 안에 학부모가 직접 새 비밀번호로 바꿔야 하고,
    바꾸기 전까지 로그인하면 안내 팝업이 나옵니다. 14일이 지나면 계정이 잠깁니다.
  - 같은 학년에 같은 이름이 이미 있으면 건너뜁니다. (같은 파일을 두 번 올려도 중복 등록 방지)
    진짜 동명이인이면 양식의 '동명이인' 칸에 O 를 적으면 등록됩니다.
"""
import csv
import io
import math
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone

from flask import (
    flash,
    g,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import models
import models_students as ms

MAX_UPLOAD_BYTES = 1024 * 1024
MAX_ROWS = 300

KST = timezone(timedelta(hours=9))

# 임시 비밀번호 기한이 지난(잠긴) 계정도 열 수 있는 화면
_LOCK_GATE_EXEMPT = {
    "logout", "login", "static",
    "pwa_manifest", "pwa_sw", "pwa_icon", "privacy", "install",
}

# ---------------------------------------------------------------------------
# 양식(엑셀/CSV) 읽기
# ---------------------------------------------------------------------------
_HEADER_ALIASES = [
    ("번호", "no"), ("순서", "no"),
    ("학년", "grade"),
    ("학생이름", "name"), ("이름", "name"), ("학생", "name"),
    ("생년월일", "birth"), ("생일", "birth"),
    ("학부모이름", "parent"), ("학부모", "parent"),
    ("동명이인", "dup"),
]


def _field_for(header):
    n = re.sub(r"[\s·\-_]", "", str(header or "").strip().lower())
    if not n:
        return None
    for key, field in _HEADER_ALIASES:
        if n.startswith(key):
            return field
    return None


def read_upload(file_storage):
    """업로드된 엑셀(.xlsx)/CSV를 [{row, no, grade, name, birth, parent, dup}, ...] 로 읽습니다."""
    fname = (file_storage.filename or "").lower()
    data = file_storage.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise ValueError("파일이 비어 있어요.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("파일이 너무 커요. (1MB 이하로 올려주세요)")

    if fname.endswith(".xlsx"):
        try:
            from openpyxl import load_workbook

            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            ws = wb.worksheets[0]
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            wb.close()
        except Exception:
            raise ValueError("엑셀 파일을 읽을 수 없어요. 내려받은 양식(.xlsx)을 그대로 사용해 주세요.")
    elif fname.endswith(".csv"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp949", errors="replace")
        rows = list(csv.reader(io.StringIO(text)))
    else:
        raise ValueError("엑셀(.xlsx) 또는 CSV 파일만 올릴 수 있어요.")

    header_idx, fields = None, None
    for i, row in enumerate(rows[:10]):
        f = [_field_for(c) for c in row]
        if "name" in f and "birth" in f and "grade" in f:
            header_idx, fields = i, f
            break
    if header_idx is None:
        raise ValueError("'학년 / 학생이름 / 생년월일' 제목 줄을 찾지 못했어요. 내려받은 양식을 사용해 주세요.")

    out = []
    for j, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        rec = {"row": j}
        for k, cell in enumerate(row):
            f = fields[k] if k < len(fields) else None
            if f and f not in rec:
                rec[f] = cell
        out.append(rec)
    if len(out) > MAX_ROWS * 3:
        raise ValueError("줄 수가 너무 많아요. 300명씩 나누어 올려주세요.")
    return out


def parse_birth(v):
    """여러 형식(20160315 / 2016-03-15 / 2016.3.15 / 160315 / 엑셀 날짜)을 date 로 바꿉니다. 실패하면 None."""
    if v is None:
        return None
    if isinstance(v, datetime):
        d = v.date()
    elif isinstance(v, date):
        d = v
    else:
        s = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v).strip()
        m = re.fullmatch(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})\D*", s)
        digits = re.sub(r"\D", "", s)
        try:
            if m:
                d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            elif re.fullmatch(r"\d{8}", digits):
                d = date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
            elif re.fullmatch(r"\d{6}", digits):
                d = date(2000 + int(digits[:2]), int(digits[2:4]), int(digits[4:]))
            else:
                return None
        except ValueError:
            return None
    if d.year < 1990 or d > date.today():
        return None
    return d


def parse_grade(v):
    if v is None:
        return None
    s = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
    m = re.search(r"\d{1,2}", s)
    if not m:
        return None
    n = int(m.group(0))
    return str(n) if 1 <= n <= 12 else None


def _truthy(v):
    return str(v or "").strip().upper() in ("O", "○", "◯", "Y", "YES", "V", "1", "TRUE", "동명이인")


def process_bulk(records):
    """읽은 줄들을 실제로 등록합니다. (created 목록, skipped 목록)을 돌려줍니다."""
    created, skipped, seen, seen_parent = [], [], set(), set()
    handled = 0
    for rec in records:
        name = str(rec.get("name") or "").strip()
        if not any(str(rec.get(k) or "").strip() for k in ("grade", "name", "birth", "parent")):
            continue  # 번호만 미리 적혀 있는 빈 줄
        if str(rec.get("no") if rec.get("no") is not None else "").strip() in ("0", "0.0") or "(예시)" in name:
            continue  # 0번 줄은 예시라서 건너뜀
        handled += 1
        if handled > MAX_ROWS:
            skipped.append({"row": rec["row"], "name": name, "reason": f"한 번에 {MAX_ROWS}명까지만 등록돼요. 나머지는 다음 파일로 올려주세요."})
            continue

        def skip(reason):
            skipped.append({"row": rec["row"], "name": name or "(이름 없음)", "reason": reason})

        grade = parse_grade(rec.get("grade"))
        birth = parse_birth(rec.get("birth"))
        if not name:
            skip("학생 이름이 비어 있어요.")
            continue
        if len(name) > 30:
            skip("학생 이름이 너무 길어요.")
            continue
        if grade is None:
            skip("학년을 숫자(1~12)로 적어주세요.")
            continue
        if birth is None:
            skip("생년월일을 확인해 주세요. (예: 20160315)")
            continue

        key = (name, grade)
        existing = ms.find_same(name, grade)
        if (existing or key in seen) and not _truthy(rec.get("dup")):
            where = f"이미 {existing} 로 등록돼 있어요" if existing else "같은 파일에 한 번 더 있어요"
            skip(f"같은 학년에 같은 이름의 학생이 {where}. 다른 학생(동명이인)이 맞다면 '동명이인' 칸에 O 를 적어주세요.")
            continue

        parent_name = (str(rec.get("parent") or "").strip() or f"{name} 학부모")[:40]
        # 동명이인 표시(O)가 있어도, 같은 학부모 이름으로 이미 등록된 줄이면 중복으로 보고 건너뜁니다.
        # (같은 파일을 다시 올렸을 때 동명이인이 또 만들어지는 것을 막기 위함)
        pkey = (name, grade, parent_name)
        twin = ms.find_same_parent(name, grade, parent_name)
        if twin or pkey in seen_parent:
            skip(
                f"같은 학부모 이름({parent_name})으로 이미 등록돼 있어요"
                + (f" ({twin})" if twin else "")
                + ". 동명이인이 맞다면 '학부모 이름' 칸을 서로 다르게 적어주세요."
            )
            continue

        code = None
        try:
            code = ms.create_student(name, grade)
            username = ms.pick_username(name, code)
            models.create_user(
                username=username,
                password=birth.strftime("%Y%m%d"),
                role="parent",
                name=parent_name,
                student_name=name,
                student_code=code,
                must_change=True,
            )
        except Exception:
            if code:
                try:
                    ms.delete_student(code)
                except Exception:
                    pass
            skip("저장 중 오류가 나서 이 줄은 등록하지 못했어요. 잠시 뒤 다시 시도해 주세요.")
            continue
        seen.add(key)
        seen_parent.add(pkey)
        created.append({
            "code": code, "grade": grade, "name": name, "username": username,
            "parent_name": parent_name, "renamed": username != name,
        })
    return created, skipped


def build_template():
    """일괄 등록 양식(.xlsx)을 만들어 바이트로 돌려줍니다. 0번 줄은 예시."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "학생명단"
    headers = ["번호", "학년", "학생이름", "생년월일", "학부모 이름 (선택)", "동명이인 (해당되면 O)"]
    ws.append(headers)
    ws.append([0, 3, "홍길동(예시)", "20160315", "홍길동 어머님", ""])
    for n in range(1, 51):
        ws.append([n, None, None, None, None, None])

    head_fill = PatternFill("solid", fgColor="0B6E52")
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center", vertical="center")
    for c in ws[2]:
        c.font = Font(italic=True, color="888888")
        c.fill = PatternFill("solid", fgColor="EEEEEE")
    for r in range(2, 53):
        ws.cell(row=r, column=4).number_format = "@"  # 생년월일은 글자로 (앞자리 0·날짜 변환 방지)
        ws.cell(row=r, column=1).alignment = Alignment(horizontal="center")
        ws.cell(row=r, column=2).alignment = Alignment(horizontal="center")
        ws.cell(row=r, column=4).alignment = Alignment(horizontal="center")
        ws.cell(row=r, column=6).alignment = Alignment(horizontal="center")
    for col, w in zip("ABCDEF", (8, 8, 18, 14, 22, 22)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"

    guide = wb.create_sheet("작성 방법")
    for line in [
        "■ 학생 일괄 등록 양식 작성 방법",
        "",
        "1. '학생명단' 시트에 학생 한 명당 한 줄씩 적어주세요. 번호 0번 줄은 예시라서 지워도 되고 그대로 두어도 자동으로 건너뜁니다.",
        "2. 학년은 숫자만 (예: 3).  생년월일은 20160315 처럼 숫자 8자리 (2016-03-15 형식도 가능).",
        "3. 학부모 이름은 비워두면 '학생이름 학부모' 로 등록됩니다.",
        "4. 아이디는 학생 이름으로 자동 생성됩니다. 같은 이름이 이미 있으면 '이름_학생코드' 로 만들어집니다.",
        "5. 처음 비밀번호는 생년월일 8자리입니다. 학부모가 처음 로그인하면 새 비밀번호로 바꾸게 됩니다.",
        "6. 학생 코드(NR26001 형식)는 등록하면서 자동으로 부여됩니다. 직접 적지 않아요.",
        "7. 같은 학년에 같은 이름의 학생이 이미 등록돼 있으면 건너뜁니다. 진짜 동명이인이면 '동명이인' 칸에 O 를 적어주세요.",
        "8. 한 번에 300명까지 등록할 수 있습니다.",
    ]:
        guide.append([line])
    guide.column_dimensions["A"].width = 120
    guide["A1"].font = Font(bold=True, size=13)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 로그인 시도 제한 (생년월일처럼 짧은 숫자 비밀번호를 무차별로 대입하는 것을 막음)
# ---------------------------------------------------------------------------
_FAILS = {}
_FAILS_LOCK = threading.Lock()
LOGIN_MAX_FAILS = 8
LOGIN_WINDOW = 15 * 60


def _recent_fails(key):
    now = time.time()
    with _FAILS_LOCK:
        lst = [t for t in _FAILS.get(key, []) if now - t < LOGIN_WINDOW]
        if lst:
            _FAILS[key] = lst
        else:
            _FAILS.pop(key, None)
        return len(lst)


def _add_fail(key):
    with _FAILS_LOCK:
        _FAILS.setdefault(key, []).append(time.time())
        if len(_FAILS) > 5000:  # 메모리가 무한히 늘지 않게 오래된 기록 정리
            now = time.time()
            for k in list(_FAILS):
                _FAILS[k] = [t for t in _FAILS[k] if now - t < LOGIN_WINDOW]
                if not _FAILS[k]:
                    del _FAILS[k]


def _clear_fails(key):
    with _FAILS_LOCK:
        _FAILS.pop(key, None)


def clear_fails_for(username):
    """관리자가 2차 비밀번호로 잠금을 풀 때 쓰는 함수 (security.py에서 호출)."""
    _clear_fails("u:" + str(username).strip().lower())


# ---------------------------------------------------------------------------
# 라우트 등록
# ---------------------------------------------------------------------------
def register(app, *, login_required, admin_required, check_csrf):
    try:
        ms.backfill()  # 예전에 만든 학부모 계정에도 학생 코드를 붙임 (이미 있으면 건너뜀)
    except Exception as e:  # 시작이 막히지 않도록
        print(f"[students] backfill 건너뜀: {e}")

    # ---- 로그인 시도 제한 ----
    def _login_key():
        return "u:" + request.form.get("username", "").strip().lower()

    @app.before_request
    def throttle_login():
        if request.endpoint == "login" and request.method == "POST":
            if _recent_fails(_login_key()) >= LOGIN_MAX_FAILS:
                username = request.form.get("username", "").strip()
                target = models.get_user_by_username(username) if username else None
                # 관리자 아이디가 잠겼을 때만 2차 비밀번호로 푸는 칸을 보여줍니다.
                return render_template(
                    "login_locked.html",
                    username=username,
                    show_unlock=bool(target and target.is_admin),
                ), 429
        return None

    @app.after_request
    def track_login(resp):
        if request.endpoint == "login" and request.method == "POST":
            if resp.status_code == 401:
                _add_fail(_login_key())
            elif resp.status_code in (301, 302, 303):
                _clear_fails(_login_key())
        return resp

    # ---- 비밀번호가 바뀌면 그 전에 로그인해 둔 다른 기기의 로그인은 풀리게 함 ----
    @app.before_request
    def check_session_stamp():
        user = g.get("user")
        if user is None or request.endpoint == "static":
            return None
        tag = user.password_hash[-16:]
        seen = session.get("pwtag")
        if seen is None:
            session["pwtag"] = tag
            return None
        if seen != tag:
            session.clear()
            flash("비밀번호가 바뀌어서 다시 로그인해야 해요.", "error")
            return redirect(url_for("login"))
        return None

    # ---- 임시 비밀번호를 14일 안에 안 바꾸면 계정 잠금 ----
    @app.before_request
    def enforce_temp_password_expiry():
        user = g.get("user")
        if user is None or user.is_admin or not user.must_change_password:
            return None
        if request.endpoint in _LOCK_GATE_EXEMPT or request.endpoint is None:
            return None
        if user.temp_password_at is None:
            ms.start_temp_clock(user.id)  # 시작 시각이 비어 있던 예전 계정은 지금부터 14일
            return None
        if ms.temp_days_left(user.temp_password_at) <= 0:
            session.clear()
            flash(
                f"임시 비밀번호 사용 기간({ms.TEMP_DAYS}일)이 지나 계정이 잠겼어요. 공부방에 문의해 주세요.",
                "error",
            )
            return redirect(url_for("login"))
        return None

    # ---- 화면에 넘겨주는 값: 비밀번호 변경 안내 팝업, 관리자용 잠긴 계정 수 ----
    @app.context_processor
    def inject_account_notices():
        out = {"pw_notice": False, "pw_days_left": None, "locked_temp_count": 0}
        user = g.get("user")
        if user is None:
            return out
        endpoint = request.endpoint
        if user.is_admin:
            if endpoint in ("admin_dashboard", "admin_students", "admin_students_import"):
                try:
                    out["locked_temp_count"] = ms.count_locked()
                except Exception:
                    pass
            return out
        # 임시 비밀번호를 쓰는 동안은 로그인할 때, 그리고 하루에 한 번 안내 팝업을 보여줍니다.
        if user.must_change_password and endpoint in ("parent_dashboard", "parent_scores"):
            today = datetime.now(KST).strftime("%Y-%m-%d")
            left = ms.temp_days_left(user.temp_password_at)
            if left is not None and left > 0 and session.get("pw_notice_day") != today:
                session["pw_notice_day"] = today
                out["pw_notice"] = True
                out["pw_days_left"] = max(1, math.ceil(left))
        return out

    @app.route("/account/password", methods=["GET", "POST"])
    @login_required
    def account_password():
        is_admin = g.user.is_admin
        min_len = 10 if is_admin else 6
        forced = (not is_admin) and g.user.must_change_password
        if request.method == "POST":
            check_csrf()
            current = request.form.get("current_password", "")
            new1 = request.form.get("new_password", "")
            new2 = request.form.get("new_password2", "")
            new_username = request.form.get("new_username", "").strip() if is_admin else ""
            errors = []
            if not models.verify_password(g.user, current):
                errors.append("현재 비밀번호가 맞지 않아요.")
            if len(new1) < min_len:
                errors.append(f"새 비밀번호는 {min_len}자 이상으로 정해주세요.")
            elif len(set(new1)) == 1:
                errors.append("같은 글자만 반복한 비밀번호는 쓸 수 없어요.")
            elif is_admin and not (re.search(r"[A-Za-z]", new1) and re.search(r"\d", new1)):
                errors.append("관리자 비밀번호는 영문과 숫자를 모두 포함해 주세요.")
            if new1 != new2:
                errors.append("새 비밀번호 두 칸이 서로 달라요.")
            if new1 and new1 == current:
                errors.append("지금 비밀번호와 다른 비밀번호로 정해주세요.")
            rename = bool(new_username) and new_username != g.user.username
            if rename:
                if len(new_username) < 4:
                    errors.append("새 아이디는 4자 이상으로 정해주세요.")
                elif models.username_exists(new_username):
                    errors.append("이미 사용 중인 아이디예요.")
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_template(
                    "account_password.html", forced=forced, is_admin=is_admin, min_len=min_len
                ), 400
            ms.set_password(g.user.id, new1)
            if rename:
                ms.set_username(g.user.id, new_username)
            # 지금 쓰고 있는 기기는 계속 로그인 상태로 두고, 다른 기기의 옛 로그인은 풀리게 합니다.
            fresh = models.get_user_by_id(g.user.id)
            session["pwtag"] = fresh.password_hash[-16:]
            flash("비밀번호가 변경되었어요." + (" 아이디도 바뀌었어요." if rename else ""), "success")
            return redirect(url_for("index"))
        return render_template("account_password.html", forced=forced, is_admin=is_admin, min_len=min_len)

    # ---- 관리자: 학생 코드 목록 / 일괄 등록 ----
    @app.route("/admin/students")
    @admin_required
    def admin_students():
        return render_template("admin_students.html", students=ms.list_students(), result=None)

    @app.route("/admin/students/template.xlsx")
    @admin_required
    def admin_students_template():
        resp = make_response(build_template())
        resp.headers["Content-Type"] = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        resp.headers["Content-Disposition"] = "attachment; filename*=UTF-8''%ED%95%99%EC%83%9D_%EC%9D%BC%EA%B4%84%EB%93%B1%EB%A1%9D_%EC%96%91%EC%8B%9D.xlsx"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/admin/students/import", methods=["POST"])
    @admin_required
    def admin_students_import():
        check_csrf()
        f = request.files.get("file")
        if f is None or not f.filename:
            flash("올릴 파일을 선택해 주세요.", "error")
            return redirect(url_for("admin_students"))
        try:
            records = read_upload(f)
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("admin_students"))
        created, skipped = process_bulk(records)
        resp = make_response(render_template(
            "admin_students.html",
            students=ms.list_students(),
            result={"created": created, "skipped": skipped},
        ))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/admin/students/export.csv")
    @admin_required
    def admin_students_export():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["학생코드", "학년", "학생이름", "아이디", "학부모이름", "비밀번호 상태", "등록일"])
        for s in ms.list_students():
            state = s["pw_label"] if s["user_id"] else ""
            w.writerow([
                s["code"], s["grade"] or "", s["name"], s["username"] or "",
                s["parent_name"] or "", state, str(s["created_at"] or "")[:10],
            ])
        resp = make_response("﻿" + buf.getvalue())
        resp.headers["Content-Type"] = "text/csv; charset=utf-8"
        resp.headers["Content-Disposition"] = "attachment; filename*=UTF-8''%ED%95%99%EC%83%9D%EC%BD%94%EB%93%9C%EB%AA%A9%EB%A1%9D.csv"
        resp.headers["Cache-Control"] = "no-store"
        return resp
