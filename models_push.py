"""앱 설정, 푸시 구독, 개인정보 동의 기록용 DB 함수."""
from db import db_cursor


# ---------------------------------------------------------------------------
# 앱 설정 (key/value)
# ---------------------------------------------------------------------------
def get_setting(key, default=None):
    with db_cursor() as cur:
        cur.execute("SELECT svalue FROM app_settings WHERE skey = ?", (key,))
        row = cur.fetchone()
        if row is None or row["svalue"] is None:
            return default
        return row["svalue"]


def set_setting(key, value):
    with db_cursor(commit=True) as cur:
        cur.execute("SELECT id FROM app_settings WHERE skey = ?", (key,))
        row = cur.fetchone()
        if row:
            cur.execute(
                "UPDATE app_settings SET svalue = ?, updated_at = CURRENT_TIMESTAMP WHERE skey = ?",
                (value, key),
            )
        else:
            cur.execute(
                "INSERT INTO app_settings (skey, svalue) VALUES (?, ?)", (key, value)
            )


def get_settings(keys):
    return {k: get_setting(k, "") for k in keys}


# ---------------------------------------------------------------------------
# 푸시 구독
# ---------------------------------------------------------------------------
def save_subscription(user_id, endpoint, p256dh, auth, user_agent=""):
    """같은 기기(endpoint)가 이미 있으면 내용과 소유자를 갱신합니다.
    (한 휴대폰에서 다른 계정으로 로그인해 다시 켜면 그 계정으로 옮겨집니다.)"""
    with db_cursor(commit=True) as cur:
        cur.execute("SELECT id FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
        row = cur.fetchone()
        if row:
            cur.execute(
                "UPDATE push_subscriptions SET user_id = ?, p256dh = ?, auth = ?, user_agent = ? WHERE endpoint = ?",
                (user_id, p256dh, auth, user_agent[:300], endpoint),
            )
        else:
            cur.execute(
                """
                INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth, user_agent)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, endpoint, p256dh, auth, user_agent[:300]),
            )


def remove_subscription(endpoint, user_id=None):
    with db_cursor(commit=True) as cur:
        if user_id is None:
            cur.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
        else:
            cur.execute(
                "DELETE FROM push_subscriptions WHERE endpoint = ? AND user_id = ?",
                (endpoint, user_id),
            )


def list_subscriptions(role=None, user_id=None):
    """role='parent'이면 학부모 기기만, user_id를 주면 그 사용자 기기만."""
    sql = (
        "SELECT s.id, s.user_id, s.endpoint, s.p256dh, s.auth "
        "FROM push_subscriptions s JOIN users u ON u.id = s.user_id WHERE 1=1"
    )
    params = []
    if role:
        sql += " AND u.role = ?"
        params.append(role)
    if user_id is not None:
        sql += " AND s.user_id = ?"
        params.append(user_id)
    with db_cursor() as cur:
        cur.execute(sql, tuple(params))
        return [dict(r) for r in cur.fetchall()]


def count_subscribed_parents():
    with db_cursor() as cur:
        cur.execute(
            "SELECT COUNT(DISTINCT s.user_id) AS n FROM push_subscriptions s "
            "JOIN users u ON u.id = s.user_id WHERE u.role = 'parent'"
        )
        row = cur.fetchone()
        return int(row["n"]) if row else 0


# ---------------------------------------------------------------------------
# 개인정보 동의
# ---------------------------------------------------------------------------
def has_consent(user_id, version):
    with db_cursor() as cur:
        cur.execute(
            "SELECT 1 FROM consents WHERE user_id = ? AND version = ?", (user_id, version)
        )
        return cur.fetchone() is not None


def add_consent(user_id, version):
    if has_consent(user_id, version):
        return
    with db_cursor(commit=True) as cur:
        cur.execute(
            "INSERT INTO consents (user_id, version) VALUES (?, ?)", (user_id, version)
        )


# ---------------------------------------------------------------------------
# 중복 발송 방지 로그
# ---------------------------------------------------------------------------
def log_once(key):
    """처음 기록하면 True, 이미 있으면 False. (True일 때만 알림을 보내면 됩니다.)"""
    with db_cursor() as cur:
        cur.execute("SELECT 1 FROM push_log WHERE log_key = ?", (key,))
        if cur.fetchone():
            return False
    try:
        with db_cursor(commit=True) as cur:
            cur.execute("INSERT INTO push_log (log_key) VALUES (?)", (key,))
    except Exception:
        return False  # 동시에 다른 곳에서 먼저 기록한 경우
    return True
