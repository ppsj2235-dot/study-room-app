# -*- coding: utf-8 -*-
"""학생 고유 코드 + 학부모 계정 연결 관련 DB 함수.

학생 코드 형식: NR + 등록 연도 2자리 + 순번 3자리 (예: NR26001)
- 한 번 부여된 코드는 이름/학년이 바뀌어도, 계정이 삭제되어도 바뀌지 않고
  다른 학생에게 다시 쓰이지도 않습니다. (학생 행을 지우지 않기 때문에 순번이 항상 이어집니다)
- 코드는 관리자 화면에서만 보여주고, 학부모 화면에는 내보내지 않습니다.
"""
import re
from datetime import datetime, timedelta, timezone

from werkzeug.security import generate_password_hash

import models
from db import db_cursor

KST = timezone(timedelta(hours=9))
CODE_PREFIX = "NR"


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
                   u.must_change_password AS must_change_password
            FROM students s
            LEFT JOIN users u ON u.student_code = s.code AND u.role = 'parent'
            ORDER BY s.code, u.id
            """
        )
        return [dict(r) for r in cur.fetchall()]


def mark_must_change(user_id, flag=True):
    with db_cursor(commit=True) as cur:
        cur.execute(
            "UPDATE users SET must_change_password = ? WHERE id = ?",
            (1 if flag else 0, user_id),
        )


def set_password(user_id, new_password):
    """학부모가 직접 비밀번호를 바꿀 때: 새 비밀번호 저장 + 임시 비밀번호 표시 해제."""
    with db_cursor(commit=True) as cur:
        cur.execute(
            "UPDATE users SET password_hash = ?, must_change_password = 0 WHERE id = ?",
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
