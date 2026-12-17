"""FastAPI 앱, 웹페이지용 API."""
import datetime as dt
import hmac
import json
import os
import time
import uuid

from dotenv import load_dotenv

load_dotenv()

from fastapi import BackgroundTasks, Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel, Field, ValidationError, field_validator  # noqa: E402

from . import ai, analyze, chat, db, journal, upload  # noqa: E402

API_TOKEN = os.environ.get("API_TOKEN", "")
if len(API_TOKEN) < 32:
    raise RuntimeError("API_TOKEN 환경변수(32자 이상)를 .env에 넣어 주세요")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")  # 비우면 웹훅을 받지 않음
if WEBHOOK_SECRET and len(WEBHOOK_SECRET) < 32:
    raise RuntimeError("WEBHOOK_SECRET은 32자 이상이어야 합니다")
# 트레이딩뷰 웹훅 발신 IP (https://www.tradingview.com/support/solutions/43000529348)
TV_IPS = {"52.89.214.238", "34.212.75.30", "54.218.53.128", "52.32.178.7"}
MAX_WEBHOOK_BYTES = 4096
MAX_FILES = 50
KST = dt.timezone(dt.timedelta(hours=9))

app = FastAPI(title="ChartAnalyzerAI")
if os.environ.get("WEB_ORIGIN"):
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[os.environ["WEB_ORIGIN"]],
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
db.init()


def auth(authorization: str = Header(default="")):
    if not hmac.compare_digest(authorization.encode(), f"Bearer {API_TOKEN}".encode()):
        raise HTTPException(status_code=401, detail="인증 실패")


@app.post("/api/upload", dependencies=[Depends(auth)])
def post_upload(files: list[UploadFile] = File(...)):
    if len(files) > MAX_FILES:
        raise HTTPException(status_code=400, detail=f"한 번에 {MAX_FILES}개까지 올릴 수 있습니다")
    accepted, rejected = [], []
    for f in files:
        try:
            symbol, tf = upload.parse_filename(f.filename)
            df, warnings = upload.parse_csv(f.file.read(upload.MAX_FILE_BYTES + 1), tf)
        except upload.CsvError as e:
            rejected.append({"filename": f.filename, "error": str(e)})
            continue
        accepted.append((symbol, tf, f.filename, df, warnings))
    return {"results": upload.save(accepted) if accepted else [], "rejected": rejected}


@app.get("/api/uploads/{upload_id}", dependencies=[Depends(auth)])
def get_upload(upload_id: int):
    with db.connect() as con:
        out = upload.upload_summary(con, upload_id, with_analysis=True)
    if out is None:
        raise HTTPException(status_code=404, detail="업로드가 없습니다")
    return out


@app.get("/api/uploads/{upload_id}/bars", dependencies=[Depends(auth)])
def get_bars(upload_id: int, timeframe: str):
    with db.connect() as con:
        row = con.execute(
            "SELECT id, dropped_last FROM upload_files WHERE upload_id = ? AND timeframe = ?",
            (upload_id, timeframe),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="해당 주기 파일이 없습니다")
        bars = [dict(b) for b in db.load_bars(con, row["id"])]
    return {"timeframe": timeframe, "dropped_last": bool(row["dropped_last"]), "bars": bars}


class AnalyzeIn(BaseModel):
    upload_id: int
    note: str | None = Field(default=None, max_length=2000)


class ElliottIn(BaseModel):
    upload_id: int
    timeframe: str
    prices: list[float] = Field(min_length=3, max_length=6)


def _plan_out(row):
    out = {
        "plan_id": row["id"],
        "upload_id": row["upload_id"],
        "symbol": row["symbol"],
        "date": row["date"],
        "status": row["status"],
        "note": row["note"],
        "error": row["error"],
        "created_at": row["created_at"],
    }
    if row["plan"]:
        out.update(json.loads(row["plan"]))
    return out


def _write_plan(plan_id):
    with db.connect() as con:
        row = db.get_plan(con, plan_id)
        up = db.get_upload(con, row["upload_id"])
        elliott = db.latest_elliott(con, row["upload_id"])
    try:
        plan, error = ai.make_plan(up["symbol"], json.loads(up["analysis"]), elliott, row["note"])
    except Exception as e:  # 작성 중 예외가 나도 running으로 남지 않게
        plan, error = None, f"내부 오류: {e}"
    now = int(time.time())
    with db.connect() as con:
        db.finish_plan(con, plan_id, plan, error, now)
        db.add_event(con, "plan", {"plan_id": plan_id, "symbol": row["symbol"],
                                   "status": "done" if plan else "failed"}, now)


@app.post("/api/analyze", dependencies=[Depends(auth)])
def post_analyze(body: AnalyzeIn, tasks: BackgroundTasks):
    with db.connect() as con:
        up = db.get_upload(con, body.upload_id)
        if up is None:
            raise HTTPException(status_code=404, detail="업로드가 없습니다")
        if up["status"] != "ready":
            raise HTTPException(status_code=400, detail="5개 주기 CSV가 모두 올라와야 분석할 수 있습니다")
        if db.running_plan(con, up["id"]):
            raise HTTPException(status_code=409, detail="이미 작성 중인 계획서가 있습니다")
        now = int(time.time())
        today = dt.datetime.now(KST).date().isoformat()
        plan_id = db.create_plan(con, up["id"], up["symbol"], today, body.note, now)
        db.add_event(con, "plan", {"plan_id": plan_id, "symbol": up["symbol"], "status": "running"}, now)
    tasks.add_task(_write_plan, plan_id)
    return {"plan_id": plan_id, "status": "running"}


@app.get("/api/plans", dependencies=[Depends(auth)])
def get_plans(date: str | None = None, symbol: str | None = None):
    with db.connect() as con:
        return [_plan_out(r) for r in db.list_plans(con, date, symbol)]


@app.get("/api/plans/{plan_id}", dependencies=[Depends(auth)])
def get_plan(plan_id: int):
    with db.connect() as con:
        row = db.get_plan(con, plan_id)
    if row is None:
        raise HTTPException(status_code=404, detail="계획서가 없습니다")
    return _plan_out(row)


@app.post("/api/elliott", dependencies=[Depends(auth)])
def post_elliott(body: ElliottIn):
    if body.timeframe not in upload.TIMEFRAMES:
        raise HTTPException(status_code=400, detail="주기는 1M, 1W, 1D, 240, 60 중 하나입니다")
    try:
        result = analyze.check_elliott(body.prices)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    with db.connect() as con:
        if db.get_upload(con, body.upload_id) is None:
            raise HTTPException(status_code=404, detail="업로드가 없습니다")
        db.add_elliott(con, body.upload_id, body.timeframe, body.prices, result, int(time.time()))
    return result


class TradeIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=100)
    side: str
    qty: float = Field(gt=0)
    point_value: float = Field(default=1, gt=0)
    entry_time: int = Field(gt=0)
    entry_price: float = Field(gt=0)
    stop: float | None = Field(default=None, gt=0)
    target: float | None = Field(default=None, gt=0)
    reason: str | None = Field(default=None, max_length=2000)
    emotion: str | None = Field(default=None, max_length=2000)
    snapshot_url: str | None = Field(default=None, max_length=500)

    @field_validator("side")
    @classmethod
    def _side(cls, v):
        if v not in ("long", "short"):
            raise ValueError("side는 long 또는 short")
        return v

    @field_validator("snapshot_url")
    @classmethod
    def _url(cls, v):
        if v and not v.startswith("https://"):
            raise ValueError("스냅샷 링크는 https://로 시작해야 합니다")
        return v or None


class TradePatch(BaseModel):
    exit_time: int | None = Field(default=None, gt=0)
    exit_price: float | None = Field(default=None, gt=0)
    stop: float | None = Field(default=None, gt=0)
    review: str | None = Field(default=None, max_length=2000)


def _check_prices(side, entry, stop, target):
    sign = 1 if side == "long" else -1
    if stop is not None and sign * (entry - stop) <= 0:
        raise HTTPException(status_code=400, detail="손절가가 진입가의 반대쪽에 있어야 합니다")
    if target is not None and sign * (target - entry) <= 0:
        raise HTTPException(status_code=400, detail="익절가가 진입가보다 유리한 쪽에 있어야 합니다")


def _judge_new(con, body):
    plan_row = journal.link_plan(con, db, body.symbol, body.entry_time)
    violations, sc = journal.judge(plan_row, body.side, body.entry_price, body.stop)
    return plan_row, violations, sc


def _trade_out(con, row):
    out = dict(row)
    out["impulsive"] = bool(row["impulsive"])
    out["violations"] = json.loads(row["violations"])
    out["pnl"], out["r_multiple"] = journal.pnl_r(row)
    out["stop_changes"] = [dict(c) for c in db.stop_changes(con, row["id"])]
    return out


@app.post("/api/trades/check", dependencies=[Depends(auth)])
def post_trade_check(body: TradeIn):
    """저장하지 않고 계획 대비 확인만."""
    _check_prices(body.side, body.entry_price, body.stop, body.target)
    with db.connect() as con:
        plan_row, violations, sc = _judge_new(con, body)
    plan = None
    if plan_row:
        p = json.loads(plan_row["plan"])
        plan = {"plan_id": plan_row["id"], "created_at": plan_row["created_at"], "trade": p["trade"],
                "direction": p["direction"]}
    return {"plan": plan, "scenario": sc, "impulsive": bool(violations), "violations": violations}


@app.post("/api/trades", dependencies=[Depends(auth)])
def post_trade(body: TradeIn):
    _check_prices(body.side, body.entry_price, body.stop, body.target)
    now = int(time.time())
    with db.connect() as con:
        plan_row, violations, _ = _judge_new(con, body)
        values = body.model_dump()
        values.update(stop_at_entry=body.stop, plan_id=plan_row["id"] if plan_row else None,
                      impulsive=int(bool(violations)), violations=json.dumps(violations, ensure_ascii=False))
        trade_id = db.add_trade(con, values, now)
        return _trade_out(con, db.get_trade(con, trade_id))


@app.patch("/api/trades/{trade_id}", dependencies=[Depends(auth)])
def patch_trade(trade_id: int, body: TradePatch):
    sent = body.model_fields_set
    now = int(time.time())
    with db.connect() as con:
        row = db.get_trade(con, trade_id)
        if row is None:
            raise HTTPException(status_code=404, detail="매매 기록이 없습니다")
        values = {}
        if "exit_time" in sent or "exit_price" in sent:
            if (body.exit_time is None) != (body.exit_price is None):
                raise HTTPException(status_code=400, detail="청산 시각과 청산가를 같이 넣어 주세요")
            if body.exit_time is not None and body.exit_time < row["entry_time"]:
                raise HTTPException(status_code=400, detail="청산 시각이 진입 시각보다 앞입니다")
            values.update(exit_time=body.exit_time, exit_price=body.exit_price)
        if "stop" in sent and body.stop != row["stop"]:
            if row["exit_price"] is not None:
                raise HTTPException(status_code=400, detail="청산한 매매는 손절가를 바꿀 수 없습니다")
            _check_prices(row["side"], row["entry_price"], body.stop, None)
            db.add_stop_change(con, trade_id, row["stop"], body.stop, now)
            values["stop"] = body.stop
            changes = [(c["old_stop"], c["new_stop"]) for c in db.stop_changes(con, trade_id)]
            plan_row = db.get_plan(con, row["plan_id"]) if row["plan_id"] else None
            violations, _ = journal.judge(plan_row, row["side"], row["entry_price"], row["stop_at_entry"], changes)
            values.update(impulsive=int(bool(violations)), violations=json.dumps(violations, ensure_ascii=False))
        if "review" in sent:
            values["review"] = body.review
        if values:
            db.update_trade(con, trade_id, values, now)
        return _trade_out(con, db.get_trade(con, trade_id))


def _kst_day_start(day):
    try:
        d = dt.date.fromisoformat(day)
    except ValueError:
        raise HTTPException(status_code=400, detail="날짜는 YYYY-MM-DD") from None
    return int(dt.datetime.combine(d, dt.time(), KST).timestamp())


@app.get("/api/trades", dependencies=[Depends(auth)])
def get_trades(symbol: str | None = None, impulsive: bool | None = None,
               date_from: str | None = Query(default=None, alias="from"),
               date_to: str | None = Query(default=None, alias="to")):
    start = _kst_day_start(date_from) if date_from else None
    end = _kst_day_start(date_to) + 86400 if date_to else None
    with db.connect() as con:
        items = [_trade_out(con, r) for r in db.list_trades(con, start, end, symbol)]
    shown = items if impulsive is None else [t for t in items if t["impulsive"] == impulsive]
    return {"trades": shown, "stats": journal.stats(items)}


@app.get("/api/instruments", dependencies=[Depends(auth)])
def get_instruments():
    out = []
    with db.connect() as con:
        for up in db.latest_ready_uploads(con):
            last = json.loads(up["analysis"])["timeframes"]["60"]
            plan = db.latest_plan(con, up["symbol"])
            p = json.loads(plan["plan"]) if plan and plan["plan"] else {}
            out.append({
                "symbol": up["symbol"],
                "last_close": last["close"],
                "last_time": last["last_time"],
                "upload_id": up["id"],
                "plan": {"plan_id": plan["id"], "date": plan["date"], "status": plan["status"],
                         "trade": p.get("trade"), "direction": p.get("direction")} if plan else None,
            })
    return out


@app.get("/api/updates", dependencies=[Depends(auth)])
def get_updates(since: int | None = None):
    with db.connect() as con:
        if since is None:
            return {"cursor": db.last_event_id(con), "events": []}
        rows = db.list_events(con, since)
    events = [{"id": r["id"], "type": r["type"], "data": json.loads(r["data"]), "created_at": r["created_at"]}
              for r in rows]
    return {"cursor": events[-1]["id"] if events else since, "events": events}


class AlertIn(BaseModel):
    secret: str
    symbol: str = Field(default="", max_length=100)
    price: float | None = None
    message: str = Field(default="", max_length=500)


@app.post("/api/webhook/tradingview")
async def post_webhook(request: Request):
    """트레이딩뷰 알림 수신. 헤더를 못 붙이므로 본문의 secret과 발신 IP로 막는다."""
    if not WEBHOOK_SECRET or request.client is None or request.client.host not in TV_IPS:
        raise HTTPException(status_code=403, detail="허용되지 않은 요청")
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise HTTPException(status_code=413, detail="알림 메시지가 너무 깁니다")
    try:
        alert = AlertIn.model_validate_json(body)
    except ValidationError:
        raise HTTPException(status_code=400, detail="알림 메시지는 secret이 든 JSON이어야 합니다") from None
    if not hmac.compare_digest(alert.secret.encode(), WEBHOOK_SECRET.encode()):
        raise HTTPException(status_code=403, detail="허용되지 않은 요청")
    now = int(time.time())
    with db.connect() as con:
        alert_id = db.add_alert(con, alert.symbol, alert.price, alert.message, now)
        db.add_event(con, "alert", {"alert_id": alert_id, "symbol": alert.symbol, "price": alert.price,
                                    "message": alert.message}, now)
    return {"ok": True}


@app.get("/api/alerts", dependencies=[Depends(auth)])
def get_alerts(limit: int = Query(default=20, ge=1, le=200)):
    with db.connect() as con:
        return [dict(r) for r in db.list_alerts(con, limit)]


class ChatIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=100)
    plan_id: int | None = None
    title: str = Field(default="", max_length=200)


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=20000)


class Point(BaseModel):
    time: int
    price: float


class DrawingIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=100)
    plan_id: int | None = None
    chat_id: int | None = None
    kind: str
    points: list[Point]
    label: str = Field(default="", max_length=100)


class DrawingPatch(BaseModel):
    points: list[Point] | None = None
    label: str | None = Field(default=None, max_length=100)
    state: str | None = None


def _chat_out(row):
    return {"chat_id": row["id"], "symbol": row["symbol"], "plan_id": row["plan_id"], "title": row["title"],
            "created_at": row["created_at"], "updated_at": row["updated_at"]}


def _drawing_out(row):
    out = dict(row)
    out["points"] = json.loads(row["points"])
    return out


@app.get("/api/chats", dependencies=[Depends(auth)])
def get_chats(symbol: str | None = None):
    with db.connect() as con:
        return [_chat_out(r) for r in db.list_chats(con, symbol)]


@app.post("/api/chats", dependencies=[Depends(auth)])
def post_chat(body: ChatIn):
    now = int(time.time())
    with db.connect() as con:
        if body.plan_id is not None:
            plan = db.get_plan(con, body.plan_id)
            if plan is None or plan["symbol"] != body.symbol:
                raise HTTPException(status_code=404, detail="그 종목의 계획서가 없습니다")
        title = body.title or f"{body.symbol} {dt.datetime.now(KST):%m/%d %H:%M}"
        chat_id = db.create_chat(con, body.symbol, body.plan_id, title, str(uuid.uuid4()), now)
        return _chat_out(db.get_chat(con, chat_id))


@app.post("/api/chats/{chat_id}/messages", dependencies=[Depends(auth)])
def post_message(chat_id: int, body: MessageIn, tasks: BackgroundTasks):
    now = int(time.time())
    with db.connect() as con:
        if db.get_chat(con, chat_id) is None:
            raise HTTPException(status_code=404, detail="대화가 없습니다")
        if db.writing_message(con, chat_id):
            raise HTTPException(status_code=409, detail="답을 쓰는 중입니다")
        user_id = db.add_message(con, chat_id, "user", body.content, "done", now)
        message_id = db.add_message(con, chat_id, "assistant", "", "writing", now)
    tasks.add_task(chat.reply, chat_id, message_id, body.content)
    return {"user_message_id": user_id, "message_id": message_id}


@app.get("/api/chats/{chat_id}/messages", dependencies=[Depends(auth)])
def get_messages(chat_id: int, since: int = 0):
    with db.connect() as con:
        if db.get_chat(con, chat_id) is None:
            raise HTTPException(status_code=404, detail="대화가 없습니다")
        return [{k: r[k] for k in ("id", "role", "content", "status", "error", "created_at", "updated_at")}
                for r in db.list_messages(con, chat_id, since)]


def _check_points(kind, points):
    if kind not in chat.POINTS:
        raise HTTPException(status_code=400, detail="kind는 hline, trendline, zone, wave_label 중 하나입니다")
    if len(points) != chat.POINTS[kind]:
        raise HTTPException(status_code=400, detail=f"{kind}는 점이 {chat.POINTS[kind]}개여야 합니다")


@app.get("/api/drawings", dependencies=[Depends(auth)])
def get_drawings(symbol: str | None = None, plan_id: int | None = None):
    with db.connect() as con:
        return [_drawing_out(r) for r in db.list_drawings(con, symbol, plan_id)]


@app.post("/api/drawings", dependencies=[Depends(auth)])
def post_drawing(body: DrawingIn):
    _check_points(body.kind, body.points)
    now = int(time.time())
    with db.connect() as con:
        drawing_id = db.add_drawing(con, body.symbol, body.plan_id, body.chat_id, body.kind,
                                    [p.model_dump() for p in body.points], body.label, "user", now)
        return _drawing_out(db.get_drawing(con, drawing_id))


@app.patch("/api/drawings/{drawing_id}", dependencies=[Depends(auth)])
def patch_drawing(drawing_id: int, body: DrawingPatch):
    now = int(time.time())
    with db.connect() as con:
        row = db.get_drawing(con, drawing_id)
        if row is None:
            raise HTTPException(status_code=404, detail="작도가 없습니다")
        values = {}
        if body.points is not None:
            _check_points(row["kind"], body.points)
            values["points"] = [p.model_dump() for p in body.points]
        if body.label is not None:
            values["label"] = body.label
        if body.state is not None:
            if body.state != "adopted" or row["state"] != "suggested":
                raise HTTPException(status_code=400, detail="state는 Claude 제안을 채택할 때 adopted로만 바꿉니다")
            values["state"] = "adopted"
        if values:
            db.update_drawing(con, drawing_id, values, now)
        return _drawing_out(db.get_drawing(con, drawing_id))


@app.delete("/api/drawings/{drawing_id}", dependencies=[Depends(auth)])
def delete_drawing(drawing_id: int):
    with db.connect() as con:
        if db.get_drawing(con, drawing_id) is None:
            raise HTTPException(status_code=404, detail="작도가 없습니다")
        db.delete_drawing(con, drawing_id)
    return {"ok": True}


# 웹 화면(app/static). API 경로보다 뒤에 붙여야 /api/...가 먼저 잡힌다
app.mount("/", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static"), html=True), name="web")
