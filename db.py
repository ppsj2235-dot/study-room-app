"""
DB 접근 헬퍼.

기본은 SQLite(파일 DB)를 쓰지만, 환경변수 DATABASE_URL이 설정되어 있으면
PostgreSQL(Neon 등 무료 호스팅)을 대신 사용합니다. Render 같은 배포 환경에서는
재배포할 때마다 SQLite 파일이 초기화되기 때문에, 실제 운영에서는 DATABASE_URL을
설정해서 PostgreSQL을 쓰는 걸 권장합니다.

models.py / models_newsletter.py / models_scores.py는 이 파일이 제공하는
db_cursor()만 사용하고, SQLite와 PostgreSQL의 차이(플레이스홀더 `?` vs `%s`,
새로 생성된 id를 가져오는 방식)는 전부 이 파일 안에서만 처리합니다. 즉, 위
파일들의 쿼리 코드는 두 DB 어디에서 실행되든 그대로 동작합니다.
"""
import os
import sqlite3
import threading
from contextlib import contextmanager

DATABASE_URL = os.environ.get("DATABASE_URL")  # 설정되어 있으면 PostgreSQL 사용
IS_PG = bool(DATABASE_URL)

DB_PATH = os.environ.get(
    "DATABASE_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "app.db"),
)

if IS_PG:
    import psycopg2
    import psycopg2.extras
    import psycopg2.pool

    # Neon 같은 원격 PostgreSQL은 매번 새로 연결을 맺을 때(TCP+TLS+인증)
    # 1~3초 가까이 걸릴 수 있습니다. 화면 하나를 열 때마다 쿼리를 2~3번씩 날리는데
    # 그때마다 새 연결을 맺으면 페이지 하나 여는 데 수 초씩 걸리게 됩니다.
    # 그래서 연결을 몇 개 미리 만들어두고 재사용하는 커넥션 풀을 씁니다.
    _pg_pool = None
    _pg_pool_lock = threading.Lock()

    def _get_pool():
        global _pg_pool
        if _pg_pool is None:
            with _pg_pool_lock:
                if _pg_pool is None:
                    _pg_pool = psycopg2.pool.ThreadedConnectionPool(
                        1,
                        int(os.environ.get("DB_POOL_MAX", "5")),
                        dsn=DATABASE_URL,
                        cursor_factory=psycopg2.extras.RealDictCursor,
                    )
        return _pg_pool


class _PGCursor:
    """PostgreSQL용 커서 래퍼.

    - SQLite 스타일 플레이스홀더(`?`)를 PostgreSQL 스타일(`%s`)로 자동 변환합니다.
    - INSERT 문에는 자동으로 `RETURNING id`를 붙이고, 실행 결과를 `lastrowid`로
      노출해서 sqlite3의 `cursor.lastrowid`와 동일하게 쓸 수 있게 합니다.
    - 풀에서 받은 연결이 죽어있는 경우(Neon 같은 서버리스 Postgres가 오래
      쓰이지 않아 컴퓨트를 일시 정지시킨 경우 등), 처음 한 번의 실행에 한해
      풀에서 새 연결을 받아 조용히 재시도합니다. (이미 한 번 살아있다고
      확인된 뒤 다시 실패하면 더 재시도하지 않고 그대로 에러를 올립니다 -
      autocommit 모드라 문장 하나하나가 독립적으로 커밋되므로, 실패한 문장만
      새 연결에서 다시 실행해도 안전합니다.)
    """

    def __init__(self, pool, conn):
        self._pool = pool
        self.conn = conn
        self._cur = conn.cursor()
        self.lastrowid = None
        self._retried = False

    def execute(self, sql, params=()):
        translated = sql.replace("?", "%s")
        stripped = translated.strip().upper()
        is_insert = stripped.startswith("INSERT INTO")
        if is_insert and "RETURNING" not in stripped:
            translated = translated.rstrip().rstrip(";") + " RETURNING id"
        try:
            self._cur.execute(translated, params)
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            if self._retried:
                raise
            self._retried = True
            self._pool.putconn(self.conn, close=True)
            self.conn = self._pool.getconn()
            self.conn.autocommit = True
            self._cur = self.conn.cursor()
            self._cur.execute(translated, params)
        if is_insert:
            row = self._cur.fetchone()
            self.lastrowid = row["id"] if row else None
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def __getattr__(self, name):
        return getattr(self._cur, name)


def get_connection():
    if IS_PG:
        return _get_pool().getconn()
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db_cursor(commit=False):
    if not IS_PG:
        conn = get_connection()
        try:
            yield conn.cursor()
            if commit:
                conn.commit()
        finally:
            conn.close()
        return

    # PostgreSQL: 풀에서 연결을 빌려쓰고 끝나면 닫지 않고 풀에 반납해서 재사용합니다.
    # (연결을 새로 맺을 때마다 Neon까지 왕복하는 비용이 커서, 매번 새로 열면
    #  화면 하나 여는 데도 몇 초씩 걸립니다.)
    #
    # autocommit=True로 씁니다: 이 앱의 쓰기 작업은 전부 문장 하나짜리라
    # 트랜잭션을 직접 관리할 필요가 없고, 무엇보다 문장이 끝나자마자 바로
    # 커밋되기 때문에 "커밋도 롤백도 안 된 트랜잭션이 열린 채로" 연결이
    # 풀에 반납되는 일이 없습니다. (이런 idle-in-transaction 상태로 오래
    # 놔두면 Neon 같은 서버리스 Postgres가 해당 연결을 서버 쪽에서 끊어버릴
    # 수 있는데, 그렇게 죽은 연결을 다음 요청이 재사용하면서 로그인 등에서
    # 500 에러가 났던 게 바로 이 문제였습니다.)
    pool = _get_pool()
    conn = pool.getconn()
    conn.autocommit = True
    cur = _PGCursor(pool, conn)
    conn_is_bad = False
    try:
        yield cur
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        # 연결 자체가 끊어진 경우 - _PGCursor.execute()가 이미 한 번 재시도했는데도
        # 실패한 것이므로 더 재시도하지 않고, 풀에는 돌려주지 않고 버립니다.
        conn_is_bad = True
        raise
    finally:
        pool.putconn(cur.conn, close=conn_is_bad)


# SQLite는 "INTEGER PRIMARY KEY AUTOINCREMENT", PostgreSQL은 "SERIAL PRIMARY KEY"
_PK = "SERIAL PRIMARY KEY" if IS_PG else "INTEGER PRIMARY KEY AUTOINCREMENT"


def _add_column(cur, table, column, decl):
    """이미 운영 중인 DB에도 안전하게 컬럼을 하나 추가합니다. (이미 있으면 아무 일도 안 함)"""
    if IS_PG:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {decl}")
        return
    cur.execute(f"PRAGMA table_info({table})")
    if column not in [r["name"] for r in cur.fetchall()]:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def init_db():
    with db_cursor(commit=True) as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS users (
                id {_PK},
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin', 'parent')),
                name TEXT NOT NULL,
                student_name TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        # 다음 단계(알림장 / 학습 평가표)를 위해 테이블은 미리 만들어두되
        # 아직 화면/기능은 연결하지 않습니다. (요청하신 대로 로그인부터 우선 진행)
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS notices (
                id {_PK},
                title TEXT NOT NULL,
                file_path TEXT NOT NULL,
                original_filename TEXT NOT NULL,
                uploaded_by INTEGER REFERENCES users(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS reports (
                id {_PK},
                parent_id INTEGER NOT NULL REFERENCES users(id),
                title TEXT NOT NULL,
                file_path TEXT NOT NULL,
                original_filename TEXT NOT NULL,
                uploaded_by INTEGER REFERENCES users(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS newsletters (
                id {_PK},
                year INTEGER NOT NULL,
                month INTEGER NOT NULL,
                data TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        # 중간고사 / 기말고사 / 월말고사 성적 (숫자 점수) - 관리자만 등록/수정 가능
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS exam_scores (
                id {_PK},
                parent_id INTEGER NOT NULL REFERENCES users(id),
                exam_type TEXT NOT NULL,
                subject TEXT NOT NULL,
                score REAL NOT NULL,
                max_score REAL NOT NULL DEFAULT 100,
                exam_date TEXT,
                note TEXT,
                created_by INTEGER REFERENCES users(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )


        # 성적표 "04 · 총평 및 보완 포인트" 수동 수정본 - 관리자가 홈페이지에서 직접
        # 고쳐 쓴 총평이 있으면 자동 생성 문구 대신 이 테이블의 내용을 보여줍니다.
        # (exam_id + grade + student_name 조합마다 하나씩, 비어 있으면 자동 생성으로 돌아갑니다)
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS report_comments (
                id {_PK},
                exam_id TEXT NOT NULL,
                grade TEXT NOT NULL,
                student_name TEXT NOT NULL,
                comment TEXT NOT NULL,
                updated_by INTEGER REFERENCES users(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(exam_id, grade, student_name)
            )
            """
        )

        # 성적표 상단 제목 수동 수정본 - 관리자가 홈페이지에서 시험별로 직접 입력한 제목이
        # 있으면 성적표 상단 제목과 "회차별 성적" 그래프의 해당 회차 라벨에 모두 이 값을
        # 사용합니다. (exam_id마다 하나씩, 비어 있으면 자동으로 기본 제목/회차명으로 돌아갑니다)
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS exam_titles (
                id {_PK},
                exam_id TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                updated_by INTEGER REFERENCES users(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )


        # 성적표 "02 · 문제 유형(단원)별 점수"에 단원마다 표시되는 문제 유형 설명 수동 수정본 - 관리자가 홈페이지에서 직접
        # 고친 설명이 있으면 구글시트 자동 생성 문구 대신 이 테이블의 내용을 보여줍니다.
        # (exam_id + grade + unit 조합마다 하나씩, 비어 있으면 자동 생성으로 돌아갑니다)
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS unit_type_notes (
                id {_PK},
                exam_id TEXT NOT NULL,
                grade TEXT NOT NULL,
                unit TEXT NOT NULL,
                note TEXT NOT NULL,
                updated_by INTEGER REFERENCES users(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(exam_id, grade, unit)
            )
            """
        )

        # ---- 앱(홈 화면 추가) / 푸시 알림 / 개인정보 동의 ----
        # 앱 설정 값 (납부일, 개인정보 보호책임자 정보, 푸시용 서버 키 등). skey 하나당 한 줄.
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS app_settings (
                id {_PK},
                skey TEXT UNIQUE NOT NULL,
                svalue TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        # 알림을 켠 기기 목록 (한 사람이 여러 기기에서 켤 수 있음. endpoint는 기기마다 고유)
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS push_subscriptions (
                id {_PK},
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                endpoint TEXT UNIQUE NOT NULL,
                p256dh TEXT NOT NULL,
                auth TEXT NOT NULL,
                user_agent TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        # 개인정보 수집·이용 동의 기록 (누가, 어떤 버전에, 언제 동의했는지)
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS consents (
                id {_PK},
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                version TEXT NOT NULL,
                consented_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, version)
            )
            """
        )
        # 자동 알림(원비 납부일 등)을 같은 날 중복 발송하지 않기 위한 기록
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS push_log (
                id {_PK},
                log_key TEXT UNIQUE NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        # ---- 학생 고유 코드 ----
        # 학생 한 명당 한 줄. 코드(NR+연도2자리+순번3자리)는 한 번 부여되면 이름·학년이
        # 바뀌어도, 계정이 삭제되어도 바뀌거나 다른 학생에게 재사용되지 않습니다.
        # (그래서 학생 행은 지우지 않고, 그만둔 학생은 status로만 구분합니다)
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS students (
                id {_PK},
                code TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                grade TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        # 학부모 계정이 어느 학생(코드)의 자료를 보는지 / 임시 비밀번호로 로그인 중인지
        _add_column(cur, "users", "student_code", "TEXT")
        _add_column(cur, "users", "must_change_password", "INTEGER NOT NULL DEFAULT 0")
        # 임시 비밀번호를 발급한 시각(초 단위 시간값). 14일 안에 안 바꾸면 계정이 잠깁니다.
        _add_column(cur, "users", "temp_password_at", "BIGINT")
