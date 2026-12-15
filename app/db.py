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
