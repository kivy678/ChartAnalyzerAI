"""FastAPI 앱, 웹페이지용 API."""
import datetime as dt
import hmac
import json
import os
import time

from dotenv import load_dotenv

load_dotenv()

from fastapi import BackgroundTasks, Depends, FastAPI, File, Header, HTTPException, UploadFile  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from . import ai, analyze, db, upload  # noqa: E402

API_TOKEN = os.environ.get("API_TOKEN", "")
if len(API_TOKEN) < 32:
    raise RuntimeError("API_TOKEN 환경변수(32자 이상)를 .env에 넣어 주세요")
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
    plan, error = ai.make_plan(up["symbol"], json.loads(up["analysis"]), elliott, row["note"])
    with db.connect() as con:
        db.finish_plan(con, plan_id, plan, error, int(time.time()))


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
        today = dt.datetime.now(KST).date().isoformat()
        plan_id = db.create_plan(con, up["id"], up["symbol"], today, body.note, int(time.time()))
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
