"""지표·봉패턴·피보나치·하모닉·엘리엇 검증·손절익절 후보.

가격이 들어가는 값은 전부 여기서 계산하고, Claude는 이 결과만 근거로 판단한다.
"""
import numpy as np
import pandas as pd
import talib

ZIGZAG_ATR = 2.0  # 고점·저점에서 ATR(14)의 2배 이상 되돌리면 스윙 확정
FIB_RETRACE = (0.382, 0.5, 0.618, 0.786)
FIB_EXTEND = (1.272, 1.618)
PATTERN_LOOKBACK = 3
CANDIDATE_TIMEFRAMES = ("1D", "240", "60")
PATTERN_FUNCS = talib.get_function_groups()["Pattern Recognition"]

# 하모닉: AB/XA 범위, D 위치(XA 기준 되돌림·확장 범위), CD/BC 범위. BC/AB는 공통 0.382~0.886
HARMONICS = {
    "gartley": ((0.58, 0.66), (0.786, 0.786), (1.272, 1.618)),
    "bat": ((0.382, 0.5), (0.886, 0.886), (1.618, 2.618)),
    "butterfly": ((0.75, 0.82), (1.27, 1.618), (1.618, 2.24)),
    "crab": ((0.382, 0.618), (1.618, 1.618), (2.24, 3.618)),
}
HARMONIC_BC = (0.382, 0.886)


def _r(x, nd=4):
    if x is None:
        return None
    x = float(x)
    return round(x, nd) if np.isfinite(x) else None


def _last(arr):
    return _r(arr[-1]) if len(arr) else None


def _point(times, i, price):
    return {"time": int(times[i]), "price": _r(price)}


def zigzag(high, low, atr, k=ZIGZAG_ATR):
    """확정된 스윙 [(index, price, 'high'|'low')]와 아직 확정 안 된 현재 극점."""
    finite = np.flatnonzero(np.isfinite(atr))
    if len(finite) == 0:
        return [], None
    s = finite[0]
    pivots, hi, lo, trend = [], s, s, 0
    for i in range(s + 1, len(high)):
        th = k * atr[i]
        if trend == 0:
            if high[i] > high[hi]:
                hi = i
            if low[i] < low[lo]:
                lo = i
            if high[hi] - low[lo] >= th:
                if lo < hi:
                    pivots.append((lo, low[lo], "low"))
                    trend = 1
                else:
                    pivots.append((hi, high[hi], "high"))
                    trend = -1
        elif trend == 1:
            if high[i] >= high[hi]:
                hi = i
            elif high[hi] - low[i] >= th:
                pivots.append((hi, high[hi], "high"))
                trend, lo = -1, i
        else:
            if low[i] <= low[lo]:
                lo = i
            elif high[i] - low[lo] >= th:
                pivots.append((lo, low[lo], "low"))
                trend, hi = 1, i
    pending = (hi, high[hi], "high") if trend == 1 else (lo, low[lo], "low") if trend == -1 else None
    return pivots, pending


def swing_trend(pivots):
    """최근 고점 2개·저점 2개가 높아지면 up, 낮아지면 down."""
    highs = [p for _, p, k in pivots if k == "high"][-2:]
    lows = [p for _, p, k in pivots if k == "low"][-2:]
    if len(highs) < 2 or len(lows) < 2:
        return None
    hh, hl = highs[1] > highs[0], lows[1] > lows[0]
    return "up" if hh and hl else "down" if not hh and not hl else "mixed"


def rsi_divergence(pivots, rsi, times):
    out = []
    highs = [p for p in pivots if p[2] == "high"][-2:]
    lows = [p for p in pivots if p[2] == "low"][-2:]
    if len(highs) == 2 and highs[1][1] > highs[0][1] and rsi[highs[1][0]] < rsi[highs[0][0]]:
        out.append({"type": "bearish", "times": [int(times[highs[0][0]]), int(times[highs[1][0]])]})
    if len(lows) == 2 and lows[1][1] < lows[0][1] and rsi[lows[1][0]] > rsi[lows[0][0]]:
        out.append({"type": "bullish", "times": [int(times[lows[0][0]]), int(times[lows[1][0]])]})
    return out


def fibonacci(pivots, pending, times):
    """최근 스윙 한 구간(A→B)의 되돌림과 확장. 진행 중인 극점이 있으면 마지막 확정 스윙 → 그 극점 구간."""
    pts = pivots + [pending] if pending else pivots
    if len(pts) < 2:
        return None
    (ia, a, _), (ib, b, _) = pts[-2], pts[-1]
    d = b - a
    return {
        "from": _point(times, ia, a),
        "to": {**_point(times, ib, b), "confirmed": pending is None},
        "direction": "up" if d > 0 else "down",
        "retracements": {str(r): _r(b - r * d) for r in FIB_RETRACE},
        "extensions": {str(e): _r(a + e * d) for e in FIB_EXTEND},
    }


def harmonics(pivots, times, close):
    """최근 확정 스윙 4점(X, A, B, C)의 비율로 패턴 후보를 찾고 D가 올 PRZ를 계산한다."""
    if len(pivots) < 4:
        return []
    (ix, x, _), (ia, a, _), (ib, b, _), (ic, c, _) = pivots[-4:]
    xa, ab, bc = a - x, b - a, c - b
    if xa == 0 or ab == 0:
        return []
    ab_xa, bc_ab = abs(ab / xa), abs(bc / ab)
    if not HARMONIC_BC[0] <= bc_ab <= HARMONIC_BC[1]:
        return []
    out = []
    for name, ((lo, hi), (dlo, dhi), (clo, chi)) in HARMONICS.items():
        if not lo <= ab_xa <= hi:
            continue
        d_xa = [a - r * xa for r in (dlo, dhi)]
        d_cd = [c - r * bc for r in (clo, chi)]
        mid = sum(d_xa) / 2
        nearest = min(d_cd, key=lambda d: abs(d - mid))
        prz = [_r(min(d_xa + [nearest])), _r(max(d_xa + [nearest]))]
        out.append({
            "pattern": name,
            "direction": "bullish" if xa > 0 else "bearish",
            "points": {k: _point(times, i, p) for k, i, p in (("X", ix, x), ("A", ia, a), ("B", ib, b), ("C", ic, c))},
            "ratios": {"ab_xa": _r(ab_xa, 3), "bc_ab": _r(bc_ab, 3)},
            "prz": prz,
            "in_prz": bool(prz[0] <= close <= prz[1]),
        })
    return out


def candle_patterns(o, h, l, c, times):
    """TA-Lib 캔들 패턴 61종 중 최근 3봉 안에서 나온 것. value 양수=상승, 음수=하락 신호."""
    out = []
    start = max(0, len(c) - PATTERN_LOOKBACK)
    for fn in PATTERN_FUNCS:
        v = getattr(talib, fn)(o, h, l, c)
        for i in range(start, len(c)):
            if v[i]:
                out.append({"name": fn[3:].lower(), "time": int(times[i]), "value": int(v[i])})
    return sorted(out, key=lambda p: p["time"])


def stop_target_candidates(close, atr, pivots, pending, levels):
    """마지막 종가 기준 롱·숏 손절 후보(최근 스윙, ATR 1.5배)와 익절 후보(가까운 레벨 3개, 손익비 R)."""
    if atr is None:
        return None
    pts = pivots + [pending] if pending else pivots
    out = {"reference_price": close}
    for side, s in (("long", 1), ("short", -1)):
        kind = "low" if s == 1 else "high"
        stops = []
        swing = next((p for _, p, k in reversed(pts) if k == kind and s * (close - p) > 0), None)
        if swing is not None:
            stops.append({"price": _r(swing), "source": f"swing_{kind}"})
        stops.append({"price": _r(close - s * 1.5 * atr), "source": "atr_1.5"})
        risk = s * (close - stops[0]["price"])
        above = sorted((lv for lv in levels if s * (lv["price"] - close) >= 0.5 * atr),
                       key=lambda lv: s * (lv["price"] - close))
        targets = [{**lv, "r": _r(s * (lv["price"] - close) / risk, 2)} for lv in above[:3]]
        out[side] = {"stops": stops, "targets": targets}
    return out


def analyze_frame(df, tf):
    t = df["time"].to_numpy(np.int64)
    o, h, l, c = (df[k].to_numpy(np.float64) for k in ("open", "high", "low", "close"))
    v = pd.to_numeric(df["volume"], errors="coerce").to_numpy(np.float64)
    close = _r(c[-1])

    atr = talib.ATR(h, l, c, 14)
    ma = {n: _last(talib.SMA(c, n)) for n in (20, 60, 120)}
    if None in ma.values():
        ma_order = None
    else:
        ma_order = "bull" if ma[20] > ma[60] > ma[120] else "bear" if ma[20] < ma[60] < ma[120] else "mixed"
    rsi = talib.RSI(c, 14)
    macd, macd_sig, macd_hist = talib.MACD(c, 12, 26, 9)
    bb_up, bb_mid, bb_low = talib.BBANDS(c, 20, 2, 2)
    stoch_k, stoch_d = talib.STOCH(h, l, c, fastk_period=14, slowk_period=3, slowd_period=3)
    pivots, pending = zigzag(h, l, atr)

    fib = fibonacci(pivots, pending, t)
    harm = harmonics(pivots, t, c[-1])

    levels = []

    def add(price, source):
        if price is not None:
            levels.append({"price": _r(price), "source": source})

    for n, val in ma.items():
        add(val, f"ma{n}")
    add(_last(bb_up), "bb_upper")
    add(_last(bb_low), "bb_lower")
    for _, p, k in pivots[-6:]:
        add(p, f"swing_{k}")
    if pending:
        add(pending[1], f"swing_{pending[2]}_pending")
    if fib:
        for r, p in fib["retracements"].items():
            add(p, f"fib_{r}")
        for e, p in fib["extensions"].items():
            add(p, f"fib_ext_{e}")
    for hp in harm:
        add(hp["prz"][0], f"{hp['pattern']}_prz")
        add(hp["prz"][1], f"{hp['pattern']}_prz")
    levels.sort(key=lambda lv: lv["price"])

    has_volume = not np.isnan(v).all()
    result = {
        "bars": len(df),
        "last_time": int(t[-1]),
        "close": close,
        "atr": _last(atr),
        "trend": {
            "ma": {str(n): val for n, val in ma.items()},
            "ma_order": ma_order,
            "adx": _last(talib.ADX(h, l, c, 14)),
            "plus_di": _last(talib.PLUS_DI(h, l, c, 14)),
            "minus_di": _last(talib.MINUS_DI(h, l, c, 14)),
            "swing": swing_trend(pivots),
        },
        "indicators": {
            "rsi": _last(rsi),
            "macd": {"macd": _last(macd), "signal": _last(macd_sig), "hist": _last(macd_hist)},
            "bollinger": {"upper": _last(bb_up), "middle": _last(bb_mid), "lower": _last(bb_low)},
            "stochastic": {"k": _last(stoch_k), "d": _last(stoch_d)},
            "volume": {"last": _last(v), "ma20": _last(talib.SMA(v, 20))} if has_volume else None,
            "rsi_divergence": rsi_divergence(pivots, rsi, t),
        },
        "patterns": candle_patterns(o, h, l, c, t),
        "swings": [{**_point(t, i, p), "kind": k} for i, p, k in pivots[-8:]],
        "swing_pending": {**_point(t, pending[0], pending[1]), "kind": pending[2]} if pending else None,
        "fibonacci": fib,
        "harmonics": harm,
        "levels": levels,
    }
    if tf in CANDIDATE_TIMEFRAMES:
        result["candidates"] = stop_target_candidates(close, _last(atr), pivots, pending, levels)
    return result


def analyze(symbol, frames, now):
    """frames: {timeframe: DataFrame(time, open, high, low, close, volume)} — 진행 중인 마지막 봉은 이미 뺀 상태."""
    return {
        "symbol": symbol,
        "computed_at": int(now),
        "timeframes": {tf: analyze_frame(df, tf) for tf, df in frames.items()},
    }


def check_elliott(prices):
    """본인 엘리엇 카운트 검증. prices: 0파 시작점부터 각 파동 끝 가격(3~6개: 0, 1, 2, 3, 4, 5).

    규칙: 2파는 1파 시작점을 넘어 되돌리지 않음, 3파는 1·3·5파 중 가장 짧지 않음, 4파는 1파 가격 영역을 침범하지 않음.
    """
    p = [float(x) for x in prices]
    if not 3 <= len(p) <= 6:
        raise ValueError("가격은 3~6개(0파 시작점부터 5파 끝까지)여야 합니다")
    s = 1 if p[1] > p[0] else -1
    for i in range(1, len(p)):
        want = s if i % 2 == 1 else -s
        if want * (p[i] - p[i - 1]) <= 0:
            raise ValueError(f"{i}파의 방향이 맞지 않습니다")

    w = [abs(p[i] - p[i - 1]) for i in range(1, len(p))]  # w[0] = 1파 길이
    violations = []
    if s * (p[2] - p[0]) <= 0:
        violations.append("2파가 1파 시작점을 넘어 되돌렸습니다")
    if len(p) == 6 and w[2] < w[0] and w[2] < w[4]:
        violations.append("3파가 1·3·5파 중 가장 짧습니다")
    if len(p) >= 5 and s * (p[4] - p[1]) <= 0:
        violations.append("4파가 1파 가격 영역을 침범했습니다")

    if len(p) == 3:
        nxt = {"wave": 3, "targets": {f"w1x{r}": _r(p[2] + s * r * w[0]) for r in (1.0, 1.618, 2.618)}}
    elif len(p) == 4:
        nxt = {"wave": 4, "targets": {f"w3_retrace_{r}": _r(p[3] - s * r * w[2]) for r in (0.236, 0.382, 0.5)}}
    elif len(p) == 5:
        targets = {f"w1x{r}": _r(p[4] + s * r * w[0]) for r in (0.618, 1.0)}
        targets["w0_3x0.618"] = _r(p[4] + s * 0.618 * abs(p[3] - p[0]))
        nxt = {"wave": 5, "targets": targets}
    else:
        nxt = {"wave": "A", "targets": {f"w0_5_retrace_{r}": _r(p[5] - s * r * abs(p[5] - p[0])) for r in (0.382, 0.5, 0.618)}}
    return {"direction": "up" if s == 1 else "down", "valid": not violations, "violations": violations, "next": nxt}
