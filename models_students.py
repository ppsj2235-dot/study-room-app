# -*- coding: utf-8 -*-
"""학생 고유 코드 + 학부모 계정 연결 관련 DB 함수.

학생 코드 형식: NR + 등록 연도 2자리 + 순번 3자리 (예: NR26001)
- 한 번 부여된 코드는 이름/학년이 바뀌어도, 계정이 삭제되어도 바뀌지 않고
  다른 학생에게 다시 쓰이지도 않습니다. (학생 행을 지우지 않기 때문에 순번이 항상 이어집니다)
- 코드는 관리자 화면에서만 보여주고, 학부모 화면에는 내보내지 않습니다.
"""
import math
import re
import time
from datetime import datetime, timedelta, timezone

from werkzeug.security import generate_password_hash

import models
from db import db_cursor

KST = timezone(timedelta(hours=9))
CODE_PREFIX = "NR"

# 임시 비밀번호(생년월일)를 바꾸지 않아도 되는 기간. 이 기간이 지나면 계정이 잠깁니다.
TEMP_DAYS = 14


def _year2():
    return datetime.now(KST).strftime("%y")


def next_code():
    prefix = CODE_PREFIX + _year2()
    with db_cursor() as cur:
        cur.execute("SELECT code FROM students WHERE code LIKE ?", (prefix + "%",))
        nums = []
        for r in cur.fetchall():
            m = re.fullmatch(prefix + r"(\d+)", r["code"])
            if m:
                nums.append(int(m.group(1)))
    return f"{prefix}{(max(nums) + 1 if nums else 1):03d}"


def create_student(name, grade=None):
    """학생을 등록하고 새 코드를 돌려줍니다. (동시에 두 명이 등록되어 코드가 겹치면 다시 시도)"""
    last = None
    for _ in range(6):
        code = next_code()
        try:
            with db_cursor(commit=True) as cur:
                cur.execute(
                    "INSERT INTO students (code, name, grade) VALUES (?, ?, ?)",
                    (code, name, grade),
                )
            return code
        except Exception as e:  # SQLite/PostgreSQL의 중복 오류 종류가 달라서 문구로 구분
            msg = str(e).lower()
            if "unique" in msg or "duplicate" in msg:
                last = e
                continue
            raise
    raise last


def delete_student(code):
    """등록 도중 오류가 났을 때만 쓰는 정리용 함수 (정상 운영에서는 학생 행을 지우지 않습니다)."""
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM students WHERE code = ?", (code,))


def find_same(name, grade):
    """같은 학년에 같은 이름의 학생이 이미 있으면 그 코드를 돌려줍니다."""
    with db_cursor() as cur:
        if grade is None:
            cur.execute("SELECT code FROM students WHERE name = ? AND grade IS NULL", (name,))
        else:
            cur.execute("SELECT code FROM students WHERE name = ? AND grade = ?", (name, grade))
        row = cur.fetchone()
        return row["code"] if row else None


def find_same_parent(name, grade, parent_name):
    """같은 학년·같은 이름의 학생 중, 같은 학부모 이름으로 이미 계정이 있는 학생의 코드.
    (동명이인 표시(O)가 있는 줄을 같은 파일로 다시 올렸을 때 중복으로 또 등록되는 것을 막는 용도)"""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT s.code FROM students s
            JOIN users u ON u.student_code = s.code AND u.role = 'parent'
            WHERE s.name = ? AND s.grade = ? AND u.name = ?
            """,
            (name, grade, parent_name),
        )
        row = cur.fetchone()
        return row["code"] if row else None


def pick_username(name, code):
    """아이디는 학생 이름. 이미 같은 아이디가 있으면(동명이인) 이름_코드 로 만듭니다."""
    if not models.username_exists(name):
        return name
    candidate = f"{name}_{code}"
    return candidate


def list_students():
    """학생 코드 목록 (학부모 계정이 연결되어 있으면 같이). 관리자 화면 전용."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT s.code, s.name, s.grade, s.status, s.created_at,
                   u.id AS user_id, u.username, u.name AS parent_name,
                   u.must_change_password AS must_change_password,
                   u.temp_password_at AS temp_password_at
            FROM students s
            LEFT JOIN users u ON u.student_code = s.code AND u.role = 'parent'
            ORDER BY s.code, u.id
            """
        )
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        r["pw_label"] = pw_label(r["must_change_password"], r["temp_password_at"])
    return rows


def temp_days_left(temp_at):
    """임시 비밀번호 기한이 며칠(소수) 남았는지. 시작 시각이 없으면 None."""
    if not temp_at:
        return None
    return TEMP_DAYS - (time.time() - int(temp_at)) / 86400


def pw_label(must_change, temp_at):
    """관리자 화면에 보여줄 비밀번호 상태 문구."""
    if not must_change:
        return "변경 완료"
    left = temp_days_left(temp_at)
    if left is None:
        return "변경 전(임시)"
    if left <= 0:
        return "잠김(기한 지남)"
    return f"변경 전(임시, {math.ceil(left)}일 남음)"


def count_locked():
    """임시 비밀번호를 바꾸지 않아 기한이 지난(잠긴) 학부모 계정 수."""
    cutoff = int(time.time()) - TEMP_DAYS * 86400
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) AS n FROM users
            WHERE role = 'parent' AND must_change_password = 1
              AND temp_password_at IS NOT NULL AND temp_password_at < ?
            """,
            (cutoff,),
        )
        row = cur.fetchone()
        return int(row["n"]) if row else 0


def start_temp_clock(user_id):
    """예전에 만든 임시 비밀번호 계정(시작 시각이 비어 있는 계정)에 14일 시계를 지금부터 시작."""
    with db_cursor(commit=True) as cur:
        cur.execute(
            "UPDATE users SET temp_password_at = ? WHERE id = ? AND temp_password_at IS NULL",
            (int(time.time()), user_id),
        )


def any_admin_exists():
    with db_cursor() as cur:
        cur.execute("SELECT 1 AS x FROM users WHERE role = 'admin'")
        return cur.fetchone() is not None


def set_username(user_id, new_username):
    with db_cursor(commit=True) as cur:
        cur.execute("UPDATE users SET username = ? WHERE id = ?", (new_username, user_id))


def mark_must_change(user_id, flag=True):
    """임시 비밀번호 상태로 표시(관리자가 비밀번호를 재설정했을 때). 14일 시계도 새로 시작합니다."""
    with db_cursor(commit=True) as cur:
        cur.execute(
            "UPDATE users SET must_change_password = ?, temp_password_at = ? WHERE id = ?",
            (1 if flag else 0, int(time.time()) if flag else None, user_id),
        )


def set_password(user_id, new_password):
    """학부모가 직접 비밀번호를 바꿀 때: 새 비밀번호 저장 + 임시 비밀번호 표시 해제."""
    with db_cursor(commit=True) as cur:
        cur.execute(
            "UPDATE users SET password_hash = ?, must_change_password = 0, temp_password_at = NULL WHERE id = ?",
            (generate_password_hash(new_password), user_id),
        )


def backfill():
    """이미 만들어져 있던 학부모 계정(학생 이름만 있고 코드가 없는 계정)에 코드를 붙여줍니다.
    여러 번 실행해도 이미 코드가 있는 계정은 건드리지 않습니다."""
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT id, student_name FROM users
            WHERE role = 'parent' AND student_name IS NOT NULL AND student_name <> ''
              AND (student_code IS NULL OR student_code = '')
            ORDER BY id
            """
        )
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        code = create_student(r["student_name"], None)
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE users SET student_code = ? WHERE id = ?", (code, r["id"]))
    return len(rows)
