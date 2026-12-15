"""SQLite 테이블과 조회."""
import json
import os
import sqlite3

DB_PATH = os.environ.get("DB_PATH", "chart.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,          -- 파일 이름 앞부분 (예: CME_MINI_DL_MES1)
    status TEXT NOT NULL,          -- incomplete: 주기 빠짐, ready: 계산 완료
    analysis TEXT,                 -- 계산 결과 JSON
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS upload_files (
    id INTEGER PRIMARY KEY,
    upload_id INTEGER NOT NULL REFERENCES uploads(id) ON DELETE CASCADE,
    timeframe TEXT NOT NULL,       -- 1M 1W 1D 240 60
    filename TEXT NOT NULL,
    bar_count INTEGER NOT NULL,
    first_time INTEGER NOT NULL,
    last_time INTEGER NOT NULL,
    dropped_last INTEGER NOT NULL DEFAULT 0,  -- 진행 중인 마지막 봉을 분석에서 뺐는지
    warnings TEXT NOT NULL DEFAULT '[]',
    uploaded_at INTEGER NOT NULL,
    UNIQUE (upload_id, timeframe)
);
CREATE TABLE IF NOT EXISTS bars (
    file_id INTEGER NOT NULL REFERENCES upload_files(id) ON DELETE CASCADE,
    time INTEGER NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL,
    PRIMARY KEY (file_id, time)
);
CREATE INDEX IF NOT EXISTS uploads_symbol ON uploads (symbol, created_at);
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY,
    upload_id INTEGER NOT NULL REFERENCES uploads(id),
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,            -- 작성일 (한국시간 YYYY-MM-DD)
    status TEXT NOT NULL,          -- running, done, failed
    note TEXT,
    plan TEXT,                     -- 계획서 JSON
    error TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS plans_date ON plans (date, symbol);
CREATE TABLE IF NOT EXISTS elliott_counts (
    id INTEGER PRIMARY KEY,
    upload_id INTEGER NOT NULL REFERENCES uploads(id),
    timeframe TEXT NOT NULL,
    prices TEXT NOT NULL,          -- 0파 시작점부터 파동 끝 가격 JSON
    result TEXT NOT NULL,          -- 규칙 검증 결과 JSON
    created_at INTEGER NOT NULL
);
"""


def connect():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init():
    with connect() as con:
        con.execute("PRAGMA journal_mode = WAL")
        con.executescript(SCHEMA)
        # 서버가 꺼지면서 끝나지 못한 계획서 작성은 실패로 돌린다
        con.execute("UPDATE plans SET status = 'failed', error = '서버 재시작으로 중단됨' WHERE status = 'running'")


def find_open_upload(con, symbol, since):
    """같은 종목에서 주기가 아직 다 안 모인 업로드 (since 이후 생성)."""
    row = con.execute(
        "SELECT id FROM uploads WHERE symbol = ? AND status = 'incomplete' AND created_at >= ?"
        " ORDER BY id DESC LIMIT 1",
        (symbol, since),
    ).fetchone()
    return row["id"] if row else None


def create_upload(con, symbol, now):
    cur = con.execute(
        "INSERT INTO uploads (symbol, status, created_at, updated_at) VALUES (?, 'incomplete', ?, ?)",
        (symbol, now, now),
    )
    return cur.lastrowid


def replace_file(con, upload_id, timeframe, filename, df, warnings, now):
    """같은 주기 파일이 있으면 지우고 새로 넣는다."""
    con.execute("DELETE FROM upload_files WHERE upload_id = ? AND timeframe = ?", (upload_id, timeframe))
    cur = con.execute(
        "INSERT INTO upload_files (upload_id, timeframe, filename, bar_count, first_time, last_time,"
        " warnings, uploaded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (upload_id, timeframe, filename, len(df), int(df["time"].iloc[0]), int(df["time"].iloc[-1]),
         json.dumps(warnings, ensure_ascii=False), now),
    )
    file_id = cur.lastrowid
    vol = df["volume"].astype(object).where(df["volume"].notna(), None)
    con.executemany(
        "INSERT INTO bars (file_id, time, open, high, low, close, volume) VALUES (?, ?, ?, ?, ?, ?, ?)",
        zip([file_id] * len(df), df["time"].astype(int).tolist(), df["open"].tolist(), df["high"].tolist(),
            df["low"].tolist(), df["close"].tolist(), vol.tolist()),
    )
    con.execute("UPDATE uploads SET updated_at = ? WHERE id = ?", (now, upload_id))


def list_files(con, upload_id):
    return con.execute(
        "SELECT * FROM upload_files WHERE upload_id = ? ORDER BY id", (upload_id,)
    ).fetchall()


def load_bars(con, file_id):
    return con.execute(
        "SELECT time, open, high, low, close, volume FROM bars WHERE file_id = ? ORDER BY time", (file_id,)
    ).fetchall()


def set_analysis(con, upload_id, analysis, dropped, now):
    """dropped: {timeframe: bool}"""
    for tf, flag in dropped.items():
        con.execute(
            "UPDATE upload_files SET dropped_last = ? WHERE upload_id = ? AND timeframe = ?",
            (int(flag), upload_id, tf),
        )
    con.execute(
        "UPDATE uploads SET status = 'ready', analysis = ?, updated_at = ? WHERE id = ?",
        (json.dumps(analysis, ensure_ascii=False), now, upload_id),
    )


def get_upload(con, upload_id):
    return con.execute("SELECT * FROM uploads WHERE id = ?", (upload_id,)).fetchone()


def create_plan(con, upload_id, symbol, date, note, now):
    cur = con.execute(
        "INSERT INTO plans (upload_id, symbol, date, status, note, created_at, updated_at)"
        " VALUES (?, ?, ?, 'running', ?, ?, ?)",
        (upload_id, symbol, date, note, now, now),
    )
    return cur.lastrowid


def finish_plan(con, plan_id, plan, error, now):
    con.execute(
        "UPDATE plans SET status = ?, plan = ?, error = ?, updated_at = ? WHERE id = ?",
        ("done" if plan else "failed", json.dumps(plan, ensure_ascii=False) if plan else None, error, now, plan_id),
    )


def running_plan(con, upload_id):
    row = con.execute("SELECT id FROM plans WHERE upload_id = ? AND status = 'running'", (upload_id,)).fetchone()
    return row["id"] if row else None


def get_plan(con, plan_id):
    return con.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()


def list_plans(con, date=None, symbol=None):
    sql, args = "SELECT * FROM plans WHERE 1 = 1", []
    if date:
        sql, args = sql + " AND date = ?", args + [date]
    if symbol:
        sql, args = sql + " AND symbol = ?", args + [symbol]
    return con.execute(sql + " ORDER BY id DESC", args).fetchall()


def add_elliott(con, upload_id, timeframe, prices, result, now):
    con.execute(
        "INSERT INTO elliott_counts (upload_id, timeframe, prices, result, created_at) VALUES (?, ?, ?, ?, ?)",
        (upload_id, timeframe, json.dumps(prices), json.dumps(result, ensure_ascii=False), now),
    )


def latest_elliott(con, upload_id):
    """업로드에 등록된 엘리엇 카운트 중 주기마다 가장 최근 것."""
    rows = con.execute(
        "SELECT * FROM elliott_counts WHERE id IN"
        " (SELECT MAX(id) FROM elliott_counts WHERE upload_id = ? GROUP BY timeframe) ORDER BY timeframe",
        (upload_id,),
    ).fetchall()
    return [{"timeframe": r["timeframe"], "prices": json.loads(r["prices"]), "result": json.loads(r["result"])}
            for r in rows]
