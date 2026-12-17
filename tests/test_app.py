import calendar
import datetime as dt
import importlib

import numpy as np
import pytest

TOKEN = "t" * 40
KST = dt.timezone(dt.timedelta(hours=9))
STEP = {"60": 3600, "240": 14400, "1D": 86400, "1W": 604800}



def kst(*args):
    return int(dt.datetime(*args, tzinfo=KST).timestamp())


def make_csv(tf, n=300, end=1_796_800_000, seed=1, volume=True):
    """트레이딩뷰 내보내기와 같은 모양의 CSV (지표 열 Plot 중복 포함)."""
    rng = np.random.default_rng(seed)
    if tf == "1M":
        times = [calendar.timegm((2018 + m // 12, m % 12 + 1, 1, 0, 0, 0)) for m in range(n)]
    else:
        times = [end - STEP[tf] * (n - 1 - i) for i in range(n)]
    close = 100 + np.cumsum(rng.normal(0, 1, n))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + rng.uniform(0, 1, n)
    low = np.minimum(open_, close) - rng.uniform(0, 1, n)
    head = "time,open,high,low,close" + (",Volume" if volume else "") + ",Plot,Plot\n"
    rows = [
        f"{t},{o:.2f},{h:.2f},{lo:.2f},{c:.2f}" + (",1000" if volume else "") + ",1,2"
        for t, o, h, lo, c in zip(times, open_, high, low, close)
    ]
    return (head + "\n".join(rows)).encode()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("API_TOKEN", TOKEN)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    from fastapi.testclient import TestClient

    from app import db, main

    importlib.reload(db)
    importlib.reload(main)
    return TestClient(main.app, headers={"Authorization": f"Bearer {TOKEN}"})


def files_for(symbol, tfs):
    return [("files", (f"{symbol}, {tf}.csv", make_csv(tf), "text/csv")) for tf in tfs]


def test_parse_filename():
    from app.upload import CsvError, parse_filename

    assert parse_filename("CME_MINI_DL_MES1, 240.csv") == ("CME_MINI_DL_MES1", "240")
    assert parse_filename("BINANCE_BTCUSDT.P, 1D (1).csv") == ("BINANCE_BTCUSDT.P", "1D")
    with pytest.raises(CsvError):
        parse_filename("CME_MINI_DL_MES1, 15.csv")
    with pytest.raises(CsvError):
        parse_filename("chart.csv")


def test_parse_csv_rejects_bad_rows():
    from app.upload import CsvError, parse_csv

    good = make_csv("60").decode().splitlines()
    t, o, h, lo, c, *rest = good[5].split(",")
    good[5] = ",".join([t, o, lo, h, c, *rest])  # 고가 < 저가
    with pytest.raises(CsvError, match="고가"):
        parse_csv("\n".join(good).encode(), "60")
    with pytest.raises(CsvError, match="봉 간격"):
        parse_csv(make_csv("60"), "240")
    with pytest.raises(CsvError, match="필수 열"):
        parse_csv(b"time,open,high\n1,2,3\n", "60")


def test_parse_csv_without_volume_warns():
    from app.upload import parse_csv

    df, warnings = parse_csv(make_csv("1D", volume=False), "1D")
    assert len(df) == 300 and df["volume"].isna().all()
    assert any("Volume" in w for w in warnings)


def cme_times(first, last):
    """CME 선물 모양: 일요일 23:00 UTC 개장, 매일 22:00 UTC 1시간 휴장, 금요일 22:00 UTC 마감. 일봉은 세션 시작 시각."""
    t60, t1d = [], []
    t = calendar.timegm(first.timetuple())
    while t <= calendar.timegm(last.timetuple()):
        d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
        closed = d.weekday() == 5 or (d.weekday() == 4 and d.hour >= 22) or (d.weekday() == 6 and d.hour < 23)
        if not closed and d.hour != 22:
            t60.append(t)
            if d.hour == 23:
                t1d.append(t)
        t += 3600
    return t60, t1d


def krx_times(first, last):
    """미니코스피 모양: 전 거래일 18:00~05:00 야간장 + 08:45~15:45 주간장. 일봉은 전날 18:00 시작."""
    t60, t1d = [], []
    day = first
    while day <= last:
        if day.weekday() < 5:
            prev = day - dt.timedelta(days=3 if day.weekday() == 0 else 1)
            night = kst(prev.year, prev.month, prev.day, 18, 0)
            t1d.append(night)
            t60 += [night + 3600 * i for i in range(11)]
            t60 += [kst(day.year, day.month, day.day, 8, 45) + 3600 * i for i in range(8)]
        day += dt.timedelta(days=1)
    return t60, t1d


def check_bars(t60, t1d, t1w, t1m, data_until, upload):
    from app.upload import unfinished_last_bars

    t60 = [t for t in t60 if t <= data_until]
    times = {"60": t60, "240": [t60[-1]], "1D": [t for t in t1d if t <= data_until], "1W": [t1w], "1M": [t1m]}
    got = unfinished_last_bars(times, dict.fromkeys(times, upload))
    return "".join("진" if got[tf] else "완" for tf in ("60", "240", "1D", "1W", "1M"))


def test_unfinished_last_bars():
    utc = lambda *a: calendar.timegm(a + (0,) * (6 - len(a)))  # noqa: E731
    # CME: 금요일 마감(22:00 UTC) 뒤 토요일 08:00 한국시간. 10월 월봉은 9/30 22:00 UTC에 찍힘
    t60, t1d = cme_times(dt.date(2026, 10, 4), dt.date(2026, 10, 31))
    oct_ = utc(2026, 9, 30, 22)
    assert check_bars(t60, t1d, utc(2026, 10, 25, 23), oct_, utc(2026, 10, 31), kst(2026, 10, 31, 8)) == "완완완완완"
    # 같은 주말이라도 다음 월요일이 같은 달이면 월봉은 진행 중, 월요일 개장 전(06:30)도 주말
    t60, t1d = cme_times(dt.date(2026, 10, 25), dt.date(2026, 11, 15))
    nov = utc(2026, 10, 31, 23)
    assert check_bars(t60, t1d, utc(2026, 11, 8, 23), nov, utc(2026, 11, 14), kst(2026, 11, 14, 8)) == "완완완완진"
    assert check_bars(t60, t1d, utc(2026, 11, 8, 23), nov, utc(2026, 11, 14), kst(2026, 11, 16, 6, 30)) == "완완완완진"
    # 평일 휴장 시간(22:00 UTC)에 올리면 일봉까지 완성, 장중이면 전부 진행 중
    data = utc(2026, 11, 11, 21)
    assert check_bars(t60, t1d, utc(2026, 11, 8, 23), nov, data, data + 3600 + 1500) == "완완완진진"
    assert check_bars(t60, t1d, utc(2026, 11, 8, 23), nov, data, data + 3600) == "진진진진진"  # 20분 지연 안

    # 미니코스피: 15:45 마지막 봉 + 지연 20분 뒤(17:05)부터 일봉 완성
    t60, t1d = krx_times(dt.date(2026, 11, 23), dt.date(2026, 12, 16))
    week, dec = kst(2026, 12, 11, 18), kst(2026, 11, 30, 18)
    assert check_bars(t60, t1d, week, dec, kst(2026, 12, 16, 16), kst(2026, 12, 16, 17, 10)) == "완완완진진"
    assert check_bars(t60, t1d, week, dec, kst(2026, 12, 16, 16), kst(2026, 12, 16, 16, 30)) == "진진진진진"
    # 새벽(야간장 뒤)에 올리면 야간장만 든 일봉은 진행 중
    assert check_bars(t60, t1d, week, dec, kst(2026, 12, 16, 4), kst(2026, 12, 16, 7)) == "완완진진진"
    # 토요일: 금요일 18시부터는 다음 주 월요일 일봉·다음 주 주봉이라 진행 중
    assert check_bars(t60, t1d, week, dec, kst(2026, 12, 12, 4), kst(2026, 12, 12, 10)) == "완완진진진"


def test_upload_flow(client):
    sym = "BINANCE_BTCUSDT.P"
    r = client.post("/api/upload", files=files_for(sym, ["1M", "1W", "1D", "240"]))
    res = r.json()["results"][0]
    assert res["status"] == "incomplete" and res["missing"] == ["60"]

    # 빠진 1시간봉을 나중에 올리면 같은 업로드에 합쳐지고 계산까지 끝난다
    r = client.post("/api/upload", files=files_for(sym, ["60"]) + [("files", ("x.csv", b"a", "text/csv"))])
    body = r.json()
    assert body["rejected"][0]["filename"] == "x.csv"
    res = body["results"][0]
    assert res["upload_id"] == 1 and res["status"] == "ready" and res["missing"] == []

    full = client.get("/api/uploads/1").json()
    tfs = full["analysis"]["timeframes"]
    assert set(tfs) == {"1M", "1W", "1D", "240", "60"}
    assert tfs["60"]["candidates"]["long"]["stops"]
    assert tfs["1D"]["levels"] == sorted(tfs["1D"]["levels"], key=lambda lv: lv["price"])

    bars = client.get("/api/uploads/1/bars", params={"timeframe": "60"}).json()
    assert len(bars["bars"]) == 300 and set(bars["bars"][0]) == {"time", "open", "high", "low", "close", "volume"}


def test_auth_required(client):
    r = client.get("/api/uploads/1", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401


def test_check_elliott():
    from app.analyze import check_elliott

    ok = check_elliott([100, 110, 104, 125, 118])
    assert ok["valid"] and ok["next"]["wave"] == 5
    bad = check_elliott([100, 110, 99, 107, 104, 120])
    assert not bad["valid"] and len(bad["violations"]) == 3
    with pytest.raises(ValueError):
        check_elliott([100, 110, 112])


def test_analyze_flow(client, monkeypatch):
    from app import ai

    sym = "BINANCE_BTCUSDT.P"
    client.post("/api/upload", files=files_for(sym, ["1M", "1W", "1D"]))
    assert client.post("/api/analyze", json={"upload_id": 1}).status_code == 400  # 주기가 덜 모임
    client.post("/api/upload", files=files_for(sym, ["240", "60"]))

    r = client.post("/api/elliott", json={"upload_id": 1, "timeframe": "60", "prices": [100, 110, 104]})
    assert r.json()["valid"] and r.json()["next"]["wave"] == 3

    analysis = client.get("/api/uploads/1").json()["analysis"]
    p = sorted(set(ai.allowed_prices(analysis, [])))
    stop, lo, hi, t1, t2 = p[len(p) // 2: len(p) // 2 + 5]
    plan = {
        "direction": "up", "confidence": "medium", "trade": "go", "trade_reason": "",
        "scenarios": [{"side": "long", "role": "primary", "condition": "", "entry_low": lo, "entry_high": hi,
                       "stop": stop, "target1": t1, "target2": t2, "invalidation": ""}],
        "trend_follow": {"strength": "moderate", "approach": "trend_follow", "reason": ""},
        "rationale": dict.fromkeys(["trend", "indicators", "patterns", "fibonacci", "harmonic", "elliott"], ""),
        "conflicts": [],
    }
    prompts = []
    monkeypatch.setattr(ai, "call_claude", lambda prompt: prompts.append(prompt) or plan)

    r = client.post("/api/analyze", json={"upload_id": 1, "note": "3파 진행으로 봄"})
    assert r.json() == {"plan_id": 1, "status": "running"}
    got = client.get("/api/plans/1").json()
    assert got["status"] == "done" and got["scenarios"][0]["rr"] > 0
    assert "3파 진행으로 봄" in prompts[0] and "[본인 엘리엇 카운트" in prompts[0]
    assert [x["plan_id"] for x in client.get("/api/plans", params={"symbol": sym}).json()] == [1]


def session_times(tf, n, opens, end_day, tz_hours):
    """평일 정규장만 있는 시장의 봉 시각. opens: 그 거래소 시간으로 하루 안의 봉 시작 (시, 분)."""
    tz = dt.timezone(dt.timedelta(hours=tz_hours))
    day, out = end_day, []
    while len(out) < n:
        if day.weekday() < 5:
            if tf == "1D":
                out.append(calendar.timegm(day.timetuple()))
            else:
                out += [int(dt.datetime(day.year, day.month, day.day, h, m, tzinfo=tz).timestamp())
                        for h, m in reversed(opens)]
        day -= dt.timedelta(days=1)
    return sorted(out[:n])


def csv_from_times(times, seed=3):
    rng = np.random.default_rng(seed)
    n = len(times)
    close = 400 + np.cumsum(rng.normal(0, 2, n))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + rng.uniform(0, 1, n)
    low = np.minimum(open_, close) - rng.uniform(0, 1, n)
    rows = [f"{t},{o:.2f},{h:.2f},{lo:.2f},{c:.2f},100" for t, o, h, lo, c in zip(times, open_, high, low, close)]
    return ("time,open,high,low,close,Volume\n" + "\n".join(rows)).encode()


def test_regular_session_markets(client):
    """주말·장 마감 공백이 있는 미니코스피 정규장(08:45~15:45)과 미국 주식 정규장 모양 CSV."""
    end = dt.date(2026, 12, 11)  # 금요일
    sessions = {  # 종목: (거래소 시간대, 1시간봉 시작, 4시간봉 시작)
        "KRX_MKI1": (9, [(8 + i, 45) for i in range(7)], [(8, 45), (12, 45)]),
        "NASDAQ_AAPL": (-5, [(9 + i, 30) for i in range(7)], [(9, 30), (13, 30)]),
    }
    for sym, (tz_hours, opens60, opens240) in sessions.items():
        weeks = [calendar.timegm((2026, 12, 7, 0, 0, 0)) - 604800 * i for i in range(299, -1, -1)]
        months = [calendar.timegm((2002 + m // 12, m % 12 + 1, 1, 0, 0, 0)) for m in range(300)]
        files = {
            "60": session_times("60", 300, opens60, end, tz_hours),
            "240": session_times("240", 300, opens240, end, tz_hours),
            "1D": session_times("1D", 300, [], end, tz_hours),
            "1W": weeks,
            "1M": months,
        }
        upload = [("files", (f"{sym}, {tf}.csv", csv_from_times(t), "text/csv")) for tf, t in files.items()]
        r = client.post("/api/upload", files=upload)
        assert r.status_code == 200 and r.json()["rejected"] == [], r.json()
        res = r.json()["results"][0]
        assert res["status"] == "ready", res
        a = client.get(f"/api/uploads/{res['upload_id']}").json()["analysis"]
        assert set(a["timeframes"]) == {"1M", "1W", "1D", "240", "60"}
        assert a["timeframes"]["60"]["candidates"]


def test_harmonics_json():
    """numpy 값이 섞여도 JSON으로 저장할 수 있어야 함 (in_prz가 numpy bool이라 저장이 실패하던 문제)."""
    import json

    from app.analyze import harmonics

    times = np.arange(10) * 3600
    pivots = [(1, 100.0, "low"), (3, 200.0, "high"), (5, 138.0, "low"), (7, 169.0, "high")]
    out = harmonics(pivots, times, np.float64(130.0))
    assert out and out[0]["pattern"] == "gartley"
    json.dumps(out)


def test_web_pages(client):
    # 웹 화면은 토큰 없이 열리고, /api는 그대로 토큰이 필요하다
    for path in ["/", "/upload.html", "/plan.html", "/chat.html", "/journal.html", "/settings.html",
                 "/common.js", "/chart.js", "/style.css", "/vendor/lightweight-charts.standalone.production.js"]:
        r = client.get(path, headers={"Authorization": ""})
        assert r.status_code == 200, path
    assert "ChartAnalyzerAI" in client.get("/").text
    assert client.get("/api/instruments", headers={"Authorization": ""}).status_code == 401
    assert client.get("/api/instruments").status_code == 200
