import time

from werkzeug.security import generate_password_hash, check_password_hash

from db import db_cursor


class User:
    def __init__(self, row):
        self.id = row["id"]
        self.username = row["username"]
        self.password_hash = row["password_hash"]
        self.role = row["role"]
        self.name = row["name"]
        self.student_name = row["student_name"]
        keys = row.keys()
        # 학생 코드는 관리자 화면에서만 보여줍니다. (학부모 화면에는 노출하지 않음)
        self.student_code = row["student_code"] if "student_code" in keys else None
        self.must_change_password = bool(row["must_change_password"]) if "must_change_password" in keys else False
        self.temp_password_at = row["temp_password_at"] if "temp_password_at" in keys else None
        self.created_at = row["created_at"]

    @property
    def is_admin(self):
        return self.role == "admin"


def get_user_by_username(username):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM users WHERE username = ?", (username,))
        row = cur.fetchone()
        return User(row) if row else None


def get_user_by_id(user_id):
    with db_cursor() as cur:
        cur.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
        return User(row) if row else None


def verify_password(user, password):
    return check_password_hash(user.password_hash, password)


def create_user(username, password, role, name, student_name=None, student_code=None, must_change=False):
    password_hash = generate_password_hash(password)
    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO users (username, password_hash, role, name, student_name, student_code, must_change_password, temp_password_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (username, password_hash, role, name, student_name, student_code,
             1 if must_change else 0, int(time.time()) if must_change else None),
        )
        return cur.lastrowid


def list_parents():
    with db_cursor() as cur:
        cur.execute(
            "SELECT * FROM users WHERE role = 'parent' ORDER BY created_at DESC"
        )
        return [User(row) for row in cur.fetchall()]


def username_exists(username):
    with db_cursor() as cur:
        cur.execute("SELECT 1 FROM users WHERE username = ?", (username,))
        return cur.fetchone() is not None


def delete_user(user_id):
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM users WHERE id = ? AND role = 'parent'", (user_id,))


def reset_password(user_id, new_password):
    password_hash = generate_password_hash(new_password)
    with db_cursor(commit=True) as cur:
        cur.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (password_hash, user_id),
        )
