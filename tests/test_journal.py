import datetime as dt
import json

from test_app import client, files_for  # noqa: F401

KST = dt.timezone(dt.timedelta(hours=9))
PLAN = {
    "direction": "up", "confidence": "medium", "trade": "go", "trade_reason": "",
    "scenarios": [{"side": "long", "role": "primary", "condition": "", "entry_low": 100, "entry_high": 102,
                   "stop": 98, "target1": 106, "target2": 108, "invalidation": "", "rr": 2.0}],
    "trend_follow": {"strength": "moderate", "approach": "trend_follow", "reason": ""},
    "rationale": {}, "conflicts": [],
}


def kst(*args):
    return int(dt.datetime(*args, tzinfo=KST).timestamp())


def add_plan(symbol, created_at, plan=PLAN):
    from app import db

    with db.connect() as con:
        con.execute("INSERT INTO uploads (id, symbol, status, created_at, updated_at) VALUES (99, ?, 'ready', 0, 0)"
                    " ON CONFLICT DO NOTHING", (symbol,))
        cur = con.execute(
            "INSERT INTO plans (upload_id, symbol, date, status, plan, created_at, updated_at)"
            " VALUES (99, ?, '2026-12-11', 'done', ?, ?, ?)",
            (symbol, json.dumps(plan), created_at, created_at),
        )
        return cur.lastrowid


def trade(**kw):
    body = {"symbol": "MES", "side": "long", "qty": 2, "point_value": 5,
            "entry_time": kst(2026, 12, 11, 23, 0), "entry_price": 101, "stop": 98, "target": 106}
    body.update(kw)
    return body


def codes(t):
    return [v["code"] for v in t["violations"]]


def test_weekday_seconds():
    from app.journal import weekday_seconds

    # 금 17:00 → 월 09:00: 금요일 7시간 + 월요일 9시간
    assert weekday_seconds(kst(2026, 12, 11, 17, 0), kst(2026, 12, 14, 9, 0)) == 16 * 3600


def test_planned_trade_and_stats(client):
    plan_id = add_plan("MES", kst(2026, 12, 11, 8, 0))
    r = client.post("/api/trades", json=trade())
    t = r.json()
    assert r.status_code == 200 and t["plan_id"] == plan_id and not t["impulsive"] and t["violations"] == []

    t = client.patch(f"/api/trades/{t['id']}", json={"stop": 99}).json()  # 유리한 쪽 이동은 괜찮음
    assert not t["impulsive"] and len(t["stop_changes"]) == 1
    t = client.patch(f"/api/trades/{t['id']}", json={"exit_time": kst(2026, 12, 12, 1, 0), "exit_price": 107}).json()
    assert t["pnl"] == 60 and t["r_multiple"] == 2.0  # (107-101)*2*5, R은 진입 때 손절 98 기준

    got = client.get("/api/trades", params={"from": "2026-12-11", "to": "2026-12-11"}).json()
    assert got["stats"]["planned"] == {"count": 1, "closed": 1, "win_rate": 1.0, "avg_r": 2.0, "total_r": 2.0}
    assert client.get("/api/trades", params={"from": "2026-12-12"}).json()["trades"] == []


def test_impulsive_rules(client):
    # 계획서 없음 + 손절 미설정
    t = client.post("/api/trades", json=trade(stop=None)).json()
    assert codes(t) == ["no_plan", "stop_missing"] and t["impulsive"]

    add_plan("MES", kst(2026, 12, 11, 8, 0))
    assert codes(client.post("/api/trades", json=trade(side="short", stop=104, target=96)).json()) == ["opposite"]
    assert codes(client.post("/api/trades", json=trade(entry_price=103.5)).json()) == ["outside_zone"]
    assert codes(client.post("/api/trades", json=trade(stop=97)).json()) == ["stop_wider"]

    t = client.post("/api/trades", json=trade()).json()
    t = client.patch(f"/api/trades/{t['id']}", json={"stop": 96}).json()
    assert codes(t) == ["stop_moved_away"] and t["impulsive"]

    # 24시간 지나면 계획 없음, 주말은 빼고 셈
    assert codes(client.post("/api/trades", json=trade(entry_time=kst(2026, 12, 12, 9, 0))).json()) == []
    assert codes(client.post("/api/trades", json=trade(entry_time=kst(2026, 12, 15, 9, 0))).json()) == ["no_plan"]

    stats = client.get("/api/trades").json()["stats"]
    assert stats["impulsive"]["count"] == 6 and stats["violations"]["stop_wider"] == 1
    assert len(client.get("/api/trades", params={"impulsive": "true"}).json()["trades"]) == 6


def test_wait_plan_and_check(client):
    add_plan("MES", kst(2026, 12, 11, 8, 0), {**PLAN, "trade": "wait"})
    r = client.post("/api/trades/check", json=trade()).json()
    assert r["plan"]["trade"] == "wait" and codes(r) == ["plan_wait"] and r["impulsive"]
    assert client.get("/api/trades").json()["trades"] == []  # check는 저장하지 않음


def test_trade_input_checks(client):
    assert client.post("/api/trades", json=trade(stop=103)).status_code == 400  # 롱 손절이 진입가 위
    assert client.post("/api/trades", json=trade(snapshot_url="javascript:alert(1)")).status_code == 422
    t = client.post("/api/trades", json=trade()).json()
    assert client.patch(f"/api/trades/{t['id']}", json={"exit_price": 100}).status_code == 400
    client.patch(f"/api/trades/{t['id']}", json={"exit_time": kst(2026, 12, 12, 1, 0), "exit_price": 100})
    assert client.patch(f"/api/trades/{t['id']}", json={"stop": 99}).status_code == 400  # 청산 후 손절 변경 불가
    assert client.patch("/api/trades/999", json={"review": "x"}).status_code == 404


def test_updates_and_instruments(client, monkeypatch):
    from app import ai

    assert client.get("/api/updates").json() == {"cursor": 0, "events": []}
    sym = "BINANCE_BTCUSDT.P"
    client.post("/api/upload", files=files_for(sym, ["1M", "1W", "1D", "240", "60"]))
    monkeypatch.setattr(ai, "make_plan", lambda *a: (None, "검증 실패: 테스트"))
    client.post("/api/analyze", json={"upload_id": 1})

    ev = client.get("/api/updates", params={"since": 0}).json()
    assert [(e["type"], e["data"]["status"]) for e in ev["events"]] == [
        ("upload", "ready"), ("plan", "running"), ("plan", "failed")]
    assert client.get("/api/updates", params={"since": ev["cursor"]}).json() == {"cursor": ev["cursor"], "events": []}

    inst = client.get("/api/instruments").json()
    assert inst[0]["symbol"] == sym and inst[0]["upload_id"] == 1 and inst[0]["plan"]["status"] == "failed"


def test_webhook(client, monkeypatch):
    from app import main

    secret = "s" * 40
    body = {"secret": secret, "symbol": "MNQ1!", "price": "26380.25", "message": "26,400 저항 터치"}
    url = "/api/webhook/tradingview"
    assert client.post(url, json=body).status_code == 403  # 웹훅 비밀 토큰 미설정
    monkeypatch.setattr(main, "WEBHOOK_SECRET", secret)
    assert client.post(url, json=body).status_code == 403  # 트레이딩뷰 IP 아님
    monkeypatch.setattr(main, "TV_IPS", {"testclient"})
    assert client.post(url, json={**body, "secret": "x" * 40}).status_code == 403
    assert client.post(url, content="MNQ 알림", headers={"Content-Type": "text/plain"}).status_code == 400
    assert client.post(url, json={**body, "message": "x" * 5000}).status_code == 413

    r = client.post(url, json=body, headers={"Authorization": ""})  # 웹훅은 API 토큰 없이 받음
    assert r.status_code == 200 and r.json() == {"ok": True}
    alerts = client.get("/api/alerts").json()
    assert [(a["symbol"], a["price"], a["message"]) for a in alerts] == [("MNQ1!", 26380.25, "26,400 저항 터치")]
    ev = client.get("/api/updates", params={"since": 0}).json()["events"]
    assert ev[-1]["type"] == "alert" and ev[-1]["data"]["alert_id"] == alerts[0]["id"]
    assert "secret" not in ev[-1]["data"]
