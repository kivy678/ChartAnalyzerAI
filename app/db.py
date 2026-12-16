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
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,            -- long, short
    qty REAL NOT NULL,
    point_value REAL NOT NULL,     -- 1포인트당 금액 (MES 5, 미니코스피 50000 등)
    entry_time INTEGER NOT NULL,
    entry_price REAL NOT NULL,
    stop_at_entry REAL,            -- 진입 때 손절가 (R 계산 기준)
    stop REAL,                     -- 현재 손절가
    target REAL,
    exit_time INTEGER,
    exit_price REAL,
    plan_id INTEGER REFERENCES plans(id),
    reason TEXT,
    emotion TEXT,
    snapshot_url TEXT,
    review TEXT,
    impulsive INTEGER NOT NULL,
    violations TEXT NOT NULL,      -- 위반 항목 JSON
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS trades_entry ON trades (entry_time);
CREATE TABLE IF NOT EXISTS trade_stop_changes (
    id INTEGER PRIMARY KEY,
    trade_id INTEGER NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    old_stop REAL,
    new_stop REAL,
    changed_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,          -- 알림 메시지의 symbol (트레이딩뷰 {{ticker}} 등)
    price REAL,
    message TEXT NOT NULL,
    received_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,
    plan_id INTEGER REFERENCES plans(id),
    title TEXT NOT NULL,
    session_id TEXT NOT NULL,      -- Claude 세션 UUID
    started INTEGER NOT NULL DEFAULT 0,  -- Claude 세션이 만들어져 --resume으로 이어갈 수 있는지
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role TEXT NOT NULL,            -- user, assistant
    content TEXT NOT NULL,
    status TEXT NOT NULL,          -- writing, done, failed
    error TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_messages_chat ON chat_messages (chat_id, id);
CREATE TABLE IF NOT EXISTS drawings (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,
    plan_id INTEGER REFERENCES plans(id),
    chat_id INTEGER REFERENCES chats(id),
    kind TEXT NOT NULL,            -- hline, trendline, zone, wave_label
    points TEXT NOT NULL,          -- [{"time", "price"}] JSON
    label TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,           -- user: 직접 그림, suggested: Claude 제안, adopted: 제안 채택
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS drawings_symbol ON drawings (symbol);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    type TEXT NOT NULL,            -- upload, plan, alert, chat_message
    data TEXT NOT NULL,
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
        con.execute("UPDATE chat_messages SET status = 'failed', error = '서버 재시작으로 중단됨' WHERE status = 'writing'")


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


def plan_before(con, symbol, t):
    """t 이전에 작성이 끝난 그 종목의 가장 최근 계획서."""
    return con.execute(
        "SELECT * FROM plans WHERE symbol = ? AND status = 'done' AND created_at <= ? ORDER BY created_at DESC LIMIT 1",
        (symbol, t),
    ).fetchone()


def latest_ready_uploads(con):
    """종목마다 계산이 끝난 가장 최근 업로드."""
    return con.execute(
        "SELECT * FROM uploads WHERE id IN (SELECT MAX(id) FROM uploads WHERE status = 'ready' GROUP BY symbol)"
        " ORDER BY symbol"
    ).fetchall()


def latest_plan(con, symbol):
    return con.execute("SELECT * FROM plans WHERE symbol = ? ORDER BY id DESC LIMIT 1", (symbol,)).fetchone()


TRADE_COLUMNS = ("symbol", "side", "qty", "point_value", "entry_time", "entry_price", "stop_at_entry", "stop",
                 "target", "exit_time", "exit_price", "plan_id", "reason", "emotion", "snapshot_url", "review",
                 "impulsive", "violations")


def add_trade(con, values, now):
    cols = ", ".join(TRADE_COLUMNS)
    marks = ", ".join("?" * len(TRADE_COLUMNS))
    cur = con.execute(
        f"INSERT INTO trades ({cols}, created_at, updated_at) VALUES ({marks}, ?, ?)",
        [values.get(c) for c in TRADE_COLUMNS] + [now, now],
    )
    return cur.lastrowid


def update_trade(con, trade_id, values, now):
    """values의 키는 TRADE_COLUMNS 안에서만."""
    keys = [k for k in values if k in TRADE_COLUMNS]
    sets = ", ".join(f"{k} = ?" for k in keys)
    con.execute(f"UPDATE trades SET {sets}, updated_at = ? WHERE id = ?",
                [values[k] for k in keys] + [now, trade_id])


def get_trade(con, trade_id):
    return con.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()


def list_trades(con, start=None, end=None, symbol=None):
    sql, args = "SELECT * FROM trades WHERE 1 = 1", []
    if start is not None:
        sql, args = sql + " AND entry_time >= ?", args + [start]
    if end is not None:
        sql, args = sql + " AND entry_time < ?", args + [end]
    if symbol:
        sql, args = sql + " AND symbol = ?", args + [symbol]
    return con.execute(sql + " ORDER BY entry_time DESC, id DESC", args).fetchall()


def add_stop_change(con, trade_id, old, new, now):
    con.execute("INSERT INTO trade_stop_changes (trade_id, old_stop, new_stop, changed_at) VALUES (?, ?, ?, ?)",
                (trade_id, old, new, now))


def stop_changes(con, trade_id):
    return con.execute(
        "SELECT old_stop, new_stop, changed_at FROM trade_stop_changes WHERE trade_id = ? ORDER BY id", (trade_id,)
    ).fetchall()


def add_event(con, type_, data, now):
    con.execute("INSERT INTO events (type, data, created_at) VALUES (?, ?, ?)",
                (type_, json.dumps(data, ensure_ascii=False), now))


def list_events(con, since, limit=200):
    return con.execute("SELECT * FROM events WHERE id > ? ORDER BY id LIMIT ?", (since, limit)).fetchall()


def last_event_id(con):
    return con.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]


def add_alert(con, symbol, price, message, now):
    cur = con.execute("INSERT INTO alerts (symbol, price, message, received_at) VALUES (?, ?, ?, ?)",
                      (symbol, price, message, now))
    return cur.lastrowid


def list_alerts(con, limit):
    return con.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def create_chat(con, symbol, plan_id, title, session_id, now):
    cur = con.execute(
        "INSERT INTO chats (symbol, plan_id, title, session_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (symbol, plan_id, title, session_id, now, now),
    )
    return cur.lastrowid


def get_chat(con, chat_id):
    return con.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()


def list_chats(con, symbol=None):
    if symbol:
        return con.execute("SELECT * FROM chats WHERE symbol = ? ORDER BY updated_at DESC", (symbol,)).fetchall()
    return con.execute("SELECT * FROM chats ORDER BY updated_at DESC").fetchall()


def set_chat_session(con, chat_id, session_id, started, now):
    con.execute("UPDATE chats SET session_id = ?, started = ?, updated_at = ? WHERE id = ?",
                (session_id, int(started), now, chat_id))


def add_message(con, chat_id, role, content, status, now):
    cur = con.execute(
        "INSERT INTO chat_messages (chat_id, role, content, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (chat_id, role, content, status, now, now),
    )
    con.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now, chat_id))
    return cur.lastrowid


def update_message(con, message_id, content, status, error, now):
    con.execute("UPDATE chat_messages SET content = ?, status = ?, error = ?, updated_at = ? WHERE id = ?",
                (content, status, error, now, message_id))


def list_messages(con, chat_id, since=0):
    return con.execute("SELECT * FROM chat_messages WHERE chat_id = ? AND id > ? ORDER BY id",
                       (chat_id, since)).fetchall()


def writing_message(con, chat_id):
    row = con.execute("SELECT id FROM chat_messages WHERE chat_id = ? AND status = 'writing'", (chat_id,)).fetchone()
    return row["id"] if row else None


def add_drawing(con, symbol, plan_id, chat_id, kind, points, label, state, now):
    cur = con.execute(
        "INSERT INTO drawings (symbol, plan_id, chat_id, kind, points, label, state, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (symbol, plan_id, chat_id, kind, json.dumps(points), label, state, now, now),
    )
    return cur.lastrowid


def get_drawing(con, drawing_id):
    return con.execute("SELECT * FROM drawings WHERE id = ?", (drawing_id,)).fetchone()


def list_drawings(con, symbol=None, plan_id=None):
    sql, args = "SELECT * FROM drawings WHERE 1 = 1", []
    if symbol:
        sql, args = sql + " AND symbol = ?", args + [symbol]
    if plan_id:
        sql, args = sql + " AND plan_id = ?", args + [plan_id]
    return con.execute(sql + " ORDER BY id", args).fetchall()


def update_drawing(con, drawing_id, values, now):
    """values: points, label, state 중 일부."""
    keys = [k for k in values if k in ("points", "label", "state")]
    sets = ", ".join(f"{k} = ?" for k in keys)
    args = [json.dumps(values[k]) if k == "points" else values[k] for k in keys]
    con.execute(f"UPDATE drawings SET {sets}, updated_at = ? WHERE id = ?", args + [now, drawing_id])


def delete_drawing(con, drawing_id):
    con.execute("DELETE FROM drawings WHERE id = ?", (drawing_id,))
