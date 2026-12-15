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


def test_unfinished_last_bars():
    from app.upload import unfinished_last_bars

    last = {"60": 10_000 - 3600, "240": 10_000 - 14400, "1D": 0, "1W": 0, "1M": 0}
    closed = unfinished_last_bars(last, dict.fromkeys(last, 10_000))  # 1시간봉 끝난 뒤 → 휴장
    assert closed == {"60": False, "240": False, "1D": False, "1W": True, "1M": True}
    live = unfinished_last_bars(last, dict.fromkeys(last, 9_000))  # 1시간봉 진행 중 → 장중
    assert all(live.values())

    # 주말에 장이 닫힌 상태로 올림 (2026-10-31 토 08:00 한국시간, 금요일 장 마감 뒤)
    up = kst(2026, 10, 31, 8, 0)
    last = {"60": kst(2026, 10, 31, 5, 0), "240": kst(2026, 10, 31, 3, 0), "1D": kst(2026, 10, 30, 9, 0),
            "1W": kst(2026, 10, 26, 8, 0), "1M": calendar.timegm((2026, 9, 30, 22, 0, 0))}  # 월봉은 전날 세션 시작으로 찍힘
    assert not any(unfinished_last_bars(last, dict.fromkeys(last, up)).values())
    # 같은 주말이라도 다음 월요일이 같은 달이면 월봉은 진행 중
    up = kst(2026, 11, 14, 8, 0)
    last = {"60": kst(2026, 11, 14, 5, 0), "240": kst(2026, 11, 14, 3, 0), "1D": kst(2026, 11, 13, 9, 0),
            "1W": kst(2026, 11, 9, 8, 0), "1M": calendar.timegm((2026, 10, 31, 22, 0, 0))}
    got = unfinished_last_bars(last, dict.fromkeys(last, up))
    assert not got["1W"] and got["1M"]
    # 월요일 개장 전(06:30)은 주말, 평일 저녁은 주봉 진행 중
    last["60"] = kst(2026, 11, 16, 5, 0)
    assert not unfinished_last_bars(last, dict.fromkeys(last, kst(2026, 11, 16, 6, 30)))["1W"]
    last["60"], last["1W"] = kst(2026, 11, 19, 5, 0), kst(2026, 11, 16, 8, 0)
    assert unfinished_last_bars(last, dict.fromkeys(last, kst(2026, 11, 19, 20, 0)))["1W"]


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
