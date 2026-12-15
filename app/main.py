"""FastAPI 앱, 웹페이지용 API."""
import hmac
import os

from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, File, Header, HTTPException, UploadFile  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from . import db, upload  # noqa: E402

API_TOKEN = os.environ.get("API_TOKEN", "")
if len(API_TOKEN) < 32:
    raise RuntimeError("API_TOKEN 환경변수(32자 이상)를 .env에 넣어 주세요")
MAX_FILES = 50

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
