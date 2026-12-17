"""트레이딩뷰 '차트 데이터 내보내기' CSV 파싱·검증·저장."""
import bisect
import calendar
import datetime as dt
import io
import json
import re
import time

import pandas as pd

from . import analyze, db

MAX_FILE_BYTES = 5 * 1024 * 1024
TIMEFRAMES = ("1M", "1W", "1D", "240", "60")
MERGE_WINDOW = 12 * 3600  # 빠진 주기를 나중에 올리면 12시간 안의 같은 종목 업로드에 합친다

_INTERVALS = {"1M": "1M", "M": "1M", "1W": "1W", "W": "1W", "1D": "1D", "D": "1D", "240": "240", "60": "60"}
_SECONDS = {"60": 3600, "240": 14400, "1D": 86400, "1W": 604800}
# 예: "CME_MINI_DL_MES1, 240.csv", 브라우저가 붙인 " (1)"도 허용
_NAME = re.compile(r"^(?P<symbol>[^,/\\]+?),\s*(?P<interval>\w+)(?:\s*\(\d+\))?\.csv$", re.IGNORECASE)


class CsvError(ValueError):
    pass


def parse_filename(name):
    m = _NAME.match((name or "").strip())
    if not m:
        raise CsvError("파일 이름에서 종목·주기를 읽을 수 없습니다 (예: CME_MINI_DL_MES1, 240.csv)")
    tf = _INTERVALS.get(m["interval"].upper())
    if tf is None:
        raise CsvError(f"지원하지 않는 주기입니다: {m['interval']} (1M, 1W, 1D, 240, 60만 받습니다)")
    return m["symbol"].strip(), tf


def _bar_gap_ok(times, tf):
    """봉 간격으로 파일 이름의 주기를 한 번 더 확인한다. 가장 많이 나온 간격을 본다.
    1시간·4시간봉은 장 마감·주말 공백(12시간 이상)을 빼고 본다(주식·미니코스피 정규장)."""
    gaps = times.diff().dropna()
    if tf in ("60", "240"):
        gaps = gaps[gaps < 12 * 3600]
        if gaps.empty:
            return False
    gap = int(gaps.mode().iloc[0])
    if tf == "1M":
        return 28 * 86400 <= gap <= 31 * 86400
    return gap == _SECONDS[tf]


def parse_csv(data, tf):
    """CSV 바이트 → (time, open, high, low, close, volume DataFrame, 경고 목록). 문제가 있으면 CsvError."""
    if len(data) > MAX_FILE_BYTES:
        raise CsvError("파일이 5MB를 넘습니다")
    try:
        raw = pd.read_csv(io.BytesIO(data), encoding="utf-8-sig")
    except Exception as e:  # 깨진 파일, 인코딩 문제 등
        raise CsvError(f"CSV를 읽을 수 없습니다: {e}") from None

    # 지표 열(Plot 등)은 무시하고 기본 열만 쓴다. 이름이 겹치면 처음 나온 열.
    cols = {}
    for c in raw.columns:
        key = str(c).strip().lower()
        if key in ("time", "open", "high", "low", "close", "volume") and key not in cols:
            cols[key] = c
    missing = [k for k in ("time", "open", "high", "low", "close") if k not in cols]
    if missing:
        raise CsvError("필수 열이 없습니다: " + ", ".join(missing))

    df = pd.DataFrame({k: pd.to_numeric(raw[cols[k]], errors="coerce") for k in ("open", "high", "low", "close")})
    t = pd.to_numeric(raw[cols["time"]], errors="coerce")
    if t.isna().any():  # 내보내기에서 ISO 시간 형식을 고른 경우
        t = pd.to_datetime(raw[cols["time"]], utc=True, errors="coerce")
        if t.isna().any():
            raise CsvError("time 열에 읽을 수 없는 값이 있습니다")
        t = (t - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=1)
    df.insert(0, "time", t.astype("int64"))

    warnings = []
    if "volume" in cols:
        df["volume"] = pd.to_numeric(raw[cols["volume"]], errors="coerce")
        if df["volume"].isna().all():
            warnings.append("Volume 값이 비어 있어 거래량 지표는 빠집니다")
    else:
        df["volume"] = float("nan")
        warnings.append("Volume 열이 없어 거래량 지표는 빠집니다 (차트에 거래량 지표를 띄우고 내보내세요)")

    if len(df) < 2:
        raise CsvError("봉이 2개 미만입니다")
    bad = df[["open", "high", "low", "close"]].isna().any(axis=1)
    if bad.any():
        raise CsvError(f"가격이 숫자가 아닌 봉이 {int(bad.sum())}개 있습니다")
    bad = df["high"] < df["low"]
    if bad.any():
        raise CsvError(f"고가가 저가보다 낮은 봉이 {int(bad.sum())}개 있습니다")

    df = df.sort_values("time").reset_index(drop=True)
    if df["time"].duplicated().any():
        raise CsvError("같은 시각의 봉이 두 번 들어 있습니다")
    if not _bar_gap_ok(df["time"], tf):
        raise CsvError(f"파일 이름의 주기({tf})와 봉 간격이 맞지 않습니다")
    if len(df) < 300 and tf != "1M":
        warnings.append(f"봉이 {len(df)}개입니다. 300개 이상 불러온 뒤 내보내는 것을 권장합니다")
    return df, warnings


KST = dt.timezone(dt.timedelta(hours=9))
REOPEN_HOUR = 7  # 주말 뒤 가장 먼저 열리는 CME가 월요일 07:00(한국시간, 서머타임)에 개장
DELAY = 20 * 60  # 트레이딩뷰 지연 시세(KRX 20분, CME 10분)만큼 늦게 끝난 것으로 본다


def _bar_month(ts):
    """월봉 시각이 전달 마지막 거래일 저녁(미니코스피 야간장 18:00 등)으로 찍혀도 그 달로 읽히게 15일 민다."""
    d = dt.datetime.fromtimestamp(ts + 15 * 86400, dt.timezone.utc)
    return d.year, d.month


def _next_month(ts):
    y, m = _bar_month(ts)
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return calendar.timegm((y, m, 1, 0, 0, 0))


def _weekend_monday(ts):
    """ts가 주말(한국시간 토 00:00 ~ 월 07:00)이면 그 주말 뒤 월요일 날짜, 아니면 None."""
    d = dt.datetime.fromtimestamp(ts, KST)
    wd = d.weekday()
    if wd < 5 and not (wd == 0 and d.hour < REOPEN_HOUR):
        return None
    return d.date() + dt.timedelta(days=(7 - wd) % 7)


def _day_end_hours(t60, t1d):
    """과거에 일봉의 마지막 1시간봉이었던 봉의 시각(UTC 하루 안의 초). 다음 1시간봉이 새 일봉에 들어가면 마지막 봉."""
    return {a % 86400 for a, b in zip(t60, t60[1:])
            if bisect.bisect_right(t1d, b) > bisect.bisect_right(t1d, a)}


def unfinished_last_bars(times, uploaded_at):
    """주기별 마지막 봉이 아직 진행 중인지. times: {주기: 봉 시각 목록(오름차순)}.

    1시간봉 마지막 봉이 끝나기 전(지연 시세 20분 포함)에 올렸으면 장이 열려 있는 것으로 보고 모든 주기의 마지막 봉을 뺀다.
    장이 닫혀 있으면 1시간·4시간봉은 완성. 일봉은 마지막 1시간봉이 평소 일봉의 마지막 봉인 시각일 때만 완성
    (미니코스피 일봉은 전날 18시 야간장부터라, 새벽에 올리면 야간장만 든 일봉은 진행 중).
    주봉·월봉은 기간이 지났는지로 보고, 일봉이 끝난 주말(토~월 개장 전)이면 그 주의 주봉은 완성,
    월봉은 다음 월요일이 다음 달이면 완성으로 본다.
    """
    t60 = times["60"]
    live = t60[-1] + 3600 + DELAY > uploaded_at["60"]
    day_done = not live and t60[-1] % 86400 in _day_end_hours(t60, times["1D"])
    result = {}
    for tf, ts in times.items():
        t, up = ts[-1], uploaded_at[tf]
        monday = _weekend_monday(up) if day_done else None
        if tf == "1D":
            result[tf] = not day_done
        elif tf == "1W":
            result[tf] = live or (t + _SECONDS["1W"] > up and monday is None)
        elif tf == "1M":
            month_over = monday is not None and (monday.year, monday.month) > _bar_month(t)
            result[tf] = live or (_next_month(t) > up and not month_over)
        else:
            result[tf] = live
    return result


def save(files, now=None):
    """files: [(symbol, tf, filename, df, warnings)]. 종목별로 묶어 저장하고, 5개 주기가 모이면 계산한다."""
    now = int(now or time.time())
    by_symbol = {}
    for symbol, tf, filename, df, warnings in files:
        by_symbol.setdefault(symbol, []).append((tf, filename, df, warnings))

    results = []
    with db.connect() as con:
        for symbol, items in by_symbol.items():
            upload_id = db.find_open_upload(con, symbol, now - MERGE_WINDOW) or db.create_upload(con, symbol, now)
            for tf, filename, df, warnings in items:
                db.replace_file(con, upload_id, tf, filename, df, warnings, now)
            _analyze_if_complete(con, upload_id, symbol, now)
            summary = upload_summary(con, upload_id)
            db.add_event(con, "upload", {"upload_id": upload_id, "symbol": symbol, "status": summary["status"]}, now)
            results.append(summary)
    return results


def _analyze_if_complete(con, upload_id, symbol, now):
    rows = {r["timeframe"]: r for r in db.list_files(con, upload_id)}
    if any(tf not in rows for tf in TIMEFRAMES):
        return
    frames = {tf: pd.DataFrame([dict(b) for b in db.load_bars(con, r["id"])]) for tf, r in rows.items()}
    dropped = unfinished_last_bars(
        {tf: df["time"].tolist() for tf, df in frames.items()}, {tf: r["uploaded_at"] for tf, r in rows.items()}
    )
    frames = {tf: df.iloc[:-1] if dropped[tf] else df for tf, df in frames.items()}
    db.set_analysis(con, upload_id, analyze.analyze(symbol, frames, now), dropped, now)


def upload_summary(con, upload_id, with_analysis=False):
    up = db.get_upload(con, upload_id)
    if up is None:
        return None
    files = [
        {
            "timeframe": r["timeframe"],
            "filename": r["filename"],
            "bar_count": r["bar_count"],
            "first_time": r["first_time"],
            "last_time": r["last_time"],
            "dropped_last": bool(r["dropped_last"]),
            "warnings": json.loads(r["warnings"]),
        }
        for r in db.list_files(con, upload_id)
    ]
    have = {f["timeframe"] for f in files}
    out = {
        "upload_id": up["id"],
        "symbol": up["symbol"],
        "status": up["status"],
        "created_at": up["created_at"],
        "files": files,
        "missing": [tf for tf in TIMEFRAMES if tf not in have],
    }
    if with_analysis:
        out["analysis"] = json.loads(up["analysis"]) if up["analysis"] else None
    return out
