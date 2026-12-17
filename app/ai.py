"""claude -p 호출, 계획서 스키마, 결과 검증."""
import json
import os
import subprocess

TIMEOUT = 600  # 초
LEVEL_TOLERANCE_ATR = 0.5  # 계획서 가격은 계산 레벨에서 1시간봉 ATR의 0.5배 안에 있어야 함

_TEXT = {"type": "string"}
_NUM = {"type": "number"}

PLAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["direction", "confidence", "trade", "trade_reason", "scenarios", "trend_follow", "rationale",
                 "conflicts"],
    "properties": {
        "direction": {"type": "string", "enum": ["up", "down", "neutral"]},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "trade": {"type": "string", "enum": ["go", "wait"]},
        "trade_reason": _TEXT,
        "scenarios": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["side", "role", "condition", "entry_low", "entry_high", "stop", "target1", "target2",
                             "invalidation"],
                "properties": {
                    "side": {"type": "string", "enum": ["long", "short"]},
                    "role": {"type": "string", "enum": ["primary", "alternative"]},
                    "condition": _TEXT,
                    "entry_low": _NUM,
                    "entry_high": _NUM,
                    "stop": _NUM,
                    "target1": _NUM,
                    "target2": _NUM,
                    "invalidation": _TEXT,
                },
            },
        },
        "trend_follow": {
            "type": "object",
            "additionalProperties": False,
            "required": ["strength", "approach", "reason"],
            "properties": {
                "strength": {"type": "string", "enum": ["weak", "moderate", "strong"]},
                "approach": {"type": "string", "enum": ["trend_follow", "counter_trend", "none"]},
                "reason": _TEXT,
            },
        },
        "rationale": {
            "type": "object",
            "additionalProperties": False,
            "required": ["trend", "indicators", "patterns", "fibonacci", "harmonic", "elliott"],
            "properties": {k: _TEXT for k in ("trend", "indicators", "patterns", "fibonacci", "harmonic", "elliott")},
        },
        "conflicts": {"type": "array", "items": _TEXT},
    },
}

INSTRUCTIONS = """너는 선물·코인 기술분석가다. 아래는 코드가 트레이딩뷰 CSV(월·주·일·4시간·1시간봉)로 계산한 {symbol}의 결과다.
이 결과만 근거로 다음 세션 대응 계획서를 주어진 JSON 스키마에 맞춰 작성하라.

규칙:
- 가격(진입 구간, 손절, 익절)은 계산 결과의 levels, candidates, 엘리엇 목표에 있는 가격에서 고른다. 새 가격을 지어내지 않는다.
- 롱은 손절 < 진입 하단 <= 진입 상단 < 익절1 <= 익절2, 숏은 그 반대 순서다.
- 월봉·주봉은 큰 추세와 주요 지지·저항, 일봉은 추세·구조, 4시간봉은 중기 흐름, 1시간봉은 진입 구간 판단에 쓴다.
- 목적은 뇌동매매를 막는 것이다. 근거가 엇갈려 확신이 없으면 trade는 wait로 한다.
- trade가 go면 primary 시나리오를 하나 둔다. 대안이 있으면 alternative 하나를 두고 condition에 발동 조건을 쓴다.
- rationale은 기법별로 한두 문장, conflicts에는 기법끼리 엇갈리는 점을 쓴다. 문장은 모두 한국어로 쓴다.
"""


class ClaudeError(RuntimeError):
    pass


def build_prompt(symbol, analysis, elliott, note, previous_errors=None):
    parts = [INSTRUCTIONS.format(symbol=symbol), "[계산 결과]", json.dumps(analysis, ensure_ascii=False)]
    if elliott:
        parts += ["[본인 엘리엇 카운트와 규칙 검증]", json.dumps(elliott, ensure_ascii=False)]
    if note:
        parts += ["[본인 메모]", note]
    if previous_errors:
        parts += ["[이전 답의 문제. 고쳐서 다시 작성]", "\n".join(previous_errors)]
    return "\n".join(parts)


# claude는 이 변수가 있으면 구독 로그인보다 먼저 써서 API 요금으로 나간다
API_KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


def claude_env():
    """claude에 넘길 환경. API 키 변수를 빼서 Claude 구독(claude 로그인 또는 CLAUDE_CODE_OAUTH_TOKEN)으로만 돌게 한다."""
    return {k: v for k, v in os.environ.items() if k not in API_KEY_VARS}


def call_claude(prompt):
    """claude -p를 도구 없이 호출해 스키마에 맞는 JSON을 돌려받는다. 프롬프트는 표준입력으로만 넘긴다."""
    cmd = [
        os.environ.get("CLAUDE_BIN") or "claude", "-p",
        "--output-format", "json",
        "--json-schema", json.dumps(PLAN_SCHEMA),
        "--tools", "",
        "--no-session-persistence",
    ]
    try:
        proc = subprocess.run(cmd, input=prompt, capture_output=True, encoding="utf-8", errors="replace",
                              timeout=TIMEOUT, env=claude_env())  # 윈도우 기본 cp949가 아니라 UTF-8로 주고받음
    except FileNotFoundError:
        raise ClaudeError("claude 명령을 찾을 수 없습니다 (Claude Code 설치 또는 CLAUDE_BIN 확인)") from None
    except subprocess.TimeoutExpired:
        raise ClaudeError(f"claude 응답이 {TIMEOUT}초 안에 오지 않았습니다") from None
    if proc.returncode != 0:
        raise ClaudeError(f"claude 실행 실패 (코드 {proc.returncode}): {proc.stderr.strip()[:500]}")
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise ClaudeError("claude 출력이 JSON이 아닙니다") from None
    if out.get("is_error"):
        raise ClaudeError(f"claude 오류: {str(out.get('result'))[:500]}")
    plan = out.get("structured_output")
    if plan is None:  # 구조화 출력 필드가 없으면 본문을 JSON으로 읽어 본다
        try:
            plan = json.loads(out.get("result") or "")
        except json.JSONDecodeError:
            raise ClaudeError("claude 답에서 계획서 JSON을 찾을 수 없습니다") from None
    return plan


def allowed_prices(analysis, elliott):
    prices = []
    for tf in analysis["timeframes"].values():
        prices += [lv["price"] for lv in tf["levels"]]
        cand = tf.get("candidates") or {}
        for side in ("long", "short"):
            for key in ("stops", "targets"):
                prices += [c["price"] for c in (cand.get(side) or {}).get(key, [])]
    for e in elliott or []:
        prices += [p for p in e["result"]["next"]["targets"].values() if p is not None]
    return [p for p in prices if p is not None]


def validate(plan, analysis, elliott):
    """계획서 검증. 문제 목록을 돌려주고, 통과한 시나리오에는 손익비(rr)를 채운다."""
    errors = []
    scenarios = plan.get("scenarios") or []
    if plan.get("trade") == "go" and not any(s["role"] == "primary" for s in scenarios):
        errors.append("trade가 go인데 primary 시나리오가 없습니다")

    atr = analysis["timeframes"]["60"]["atr"] or analysis["timeframes"]["1D"]["atr"] or 0
    tol = LEVEL_TOLERANCE_ATR * atr
    levels = allowed_prices(analysis, elliott)

    for s in scenarios:
        name = f"{s['side']} {s['role']}"
        sign = 1 if s["side"] == "long" else -1
        lo, hi = sorted((s["entry_low"], s["entry_high"]))
        near, far = (lo, hi) if sign == 1 else (hi, lo)  # 손절 쪽 경계, 익절 쪽 경계
        if not (sign * (near - s["stop"]) > 0 and sign * (s["target1"] - far) > 0
                and sign * (s["target2"] - s["target1"]) >= 0):
            errors.append(f"{name}: 손절·진입·익절 순서가 맞지 않습니다")
            continue
        for key in ("entry_low", "entry_high", "stop", "target1", "target2"):
            p = s[key]
            if not any(abs(p - lv) <= tol for lv in levels):
                errors.append(f"{name}: {key} {p}가 계산한 레벨 근처(±{round(tol, 4)})에 없습니다")
        mid = (lo + hi) / 2
        risk = abs(mid - s["stop"])
        s["rr"] = round(abs(s["target1"] - mid) / risk, 2) if risk else None
    return errors


def make_plan(symbol, analysis, elliott, note):
    """계획서 작성. 검증에 실패하면 문제를 알려주고 한 번 더 요청한다. (plan, None) 또는 (None, 오류)."""
    errors = None
    for _ in range(2):
        try:
            plan = call_claude(build_prompt(symbol, analysis, elliott, note, errors))
        except ClaudeError as e:
            return None, str(e)
        errors = validate(plan, analysis, elliott)
        if not errors:
            return plan, None
    return None, "검증 실패: " + "; ".join(errors)
