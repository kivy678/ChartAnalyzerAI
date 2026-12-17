"""매매일지: 계획서 연결, 뇌동 판정, 손익·R, 통계."""
import datetime as dt
import json

KST = dt.timezone(dt.timedelta(hours=9))
PLAN_VALID_SECONDS = 24 * 3600  # 계획서 작성 후 이 시간 안의 진입만 계획 매매 (토·일은 빼고 셈)

CODES = ("no_plan", "plan_wait", "opposite", "outside_zone", "stop_missing", "stop_wider", "stop_moved_away")
SIDE_KO = {"long": "롱", "short": "숏"}


def weekday_seconds(start, end):
    """start~end 사이에서 토·일(한국시간)을 뺀 초."""
    total, t = 0, start
    while t < end:
        d = dt.datetime.fromtimestamp(t, KST)
        midnight = dt.datetime.combine(d.date() + dt.timedelta(days=1), dt.time(), KST)
        seg_end = min(end, int(midnight.timestamp()))
        if d.weekday() < 5:
            total += seg_end - t
        t = seg_end
    return total


def link_plan(con, db, symbol, entry_time):
    """진입 전에 작성된 그 종목 계획서. 오래돼서 그날 계획으로 볼 수 없으면 None."""
    row = db.plan_before(con, symbol, entry_time)
    if row is None or entry_time - row["created_at"] > 7 * 86400:
        return None
    if weekday_seconds(row["created_at"], entry_time) > PLAN_VALID_SECONDS:
        return None
    return row


def _fmt(x):
    return f"{x:,.10g}"


def _scenario(plan, side):
    """같은 방향 시나리오. 주 시나리오를 먼저 본다."""
    same = [s for s in plan.get("scenarios", []) if s["side"] == side]
    same.sort(key=lambda s: s["role"] != "primary")
    return same[0] if same else None


def judge(plan_row, side, entry_price, stop_at_entry, changes=()):
    """뇌동 위반 항목. changes: [(old_stop, new_stop)] 보유 중 손절가 변경 이력."""
    out = []

    def add(code, message):
        out.append({"code": code, "message": message})

    plan = json.loads(plan_row["plan"]) if plan_row else None
    sc = None
    if plan is None:
        add("no_plan", "계획서 없음")
    elif plan["trade"] == "wait":
        add("plan_wait", "계획서가 관망인데 진입")
    else:
        sc = _scenario(plan, side)
        if sc is None:
            other = "·".join(sorted({SIDE_KO[s["side"]] for s in plan["scenarios"]}))
            add("opposite", f"계획과 반대 방향 (계획: {other})")
        elif not sc["entry_low"] <= entry_price <= sc["entry_high"]:
            edge = sc["entry_low"] if entry_price < sc["entry_low"] else sc["entry_high"]
            add("outside_zone", f"진입가 {_fmt(entry_price)}이 진입 구간 {_fmt(sc['entry_low'])}–"
                                f"{_fmt(sc['entry_high'])} 밖 ({entry_price - edge:+,.10g})")

    if stop_at_entry is None:
        add("stop_missing", "손절가 미설정")
    elif sc is not None:
        wider = stop_at_entry < sc["stop"] if side == "long" else stop_at_entry > sc["stop"]
        if wider:
            add("stop_wider", f"손절가 {_fmt(stop_at_entry)}이 계획 손절가 {_fmt(sc['stop'])}보다 멂")

    for old, new in changes:
        away = new is None or (old is not None and (new < old if side == "long" else new > old))
        if away:
            add("stop_moved_away", f"보유 중 손절가를 불리하게 이동 ({_fmt(old) if old is not None else '없음'}"
                                   f" → {_fmt(new) if new is not None else '없음'})")
            break
    return out, sc


def pnl_r(row):
    """청산된 매매의 손익(포인트 × 계약 수 × 포인트당 금액)과 R배수."""
    if row["exit_price"] is None:
        return None, None
    sign = 1 if row["side"] == "long" else -1
    move = sign * (row["exit_price"] - row["entry_price"])
    pnl = round(move * row["qty"] * row["point_value"], 6)
    risk = abs(row["entry_price"] - row["stop_at_entry"]) if row["stop_at_entry"] is not None else 0
    return pnl, (round(move / risk, 2) if risk else None)


def stats(items):
    """items: trade_out 결과 목록. 계획 매매와 뇌동 매매를 나눠서."""
    def group(ts):
        closed = [t for t in ts if t["pnl"] is not None]
        rs = [t["r_multiple"] for t in closed if t["r_multiple"] is not None]
        wins = sum(1 for t in closed if t["pnl"] > 0)
        return {
            "count": len(ts),
            "closed": len(closed),
            "win_rate": round(wins / len(closed), 3) if closed else None,
            "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
            "total_r": round(sum(rs), 2),
        }

    counts = dict.fromkeys(CODES, 0)
    for t in items:
        for code in {v["code"] for v in t["violations"]}:
            counts[code] += 1
    return {
        "planned": group([t for t in items if not t["impulsive"]]),
        "impulsive": group([t for t in items if t["impulsive"]]),
        "violations": counts,
    }
