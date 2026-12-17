import json
import sys

import pytest

from app import ai, analyze, upload
from test_app import make_csv


@pytest.fixture(scope="module")
def result():
    frames = {tf: upload.parse_csv(make_csv(tf), tf)[0] for tf in upload.TIMEFRAMES}
    return analyze.analyze("BINANCE_BTCUSDT.P", frames, 0)


def good_plan(result):
    """계산 레벨에서 연속된 5개 가격으로 만든 롱 계획서."""
    p = sorted(set(ai.allowed_prices(result, [])))
    stop, lo, hi, t1, t2 = p[len(p) // 2: len(p) // 2 + 5]
    return {
        "direction": "up", "confidence": "medium", "trade": "go", "trade_reason": "추세 상승",
        "scenarios": [{"side": "long", "role": "primary", "condition": "", "entry_low": lo, "entry_high": hi,
                       "stop": stop, "target1": t1, "target2": t2, "invalidation": "손절 이탈"}],
        "trend_follow": {"strength": "moderate", "approach": "trend_follow", "reason": ""},
        "rationale": dict.fromkeys(["trend", "indicators", "patterns", "fibonacci", "harmonic", "elliott"], ""),
        "conflicts": [],
    }


def test_validate(result):
    plan = good_plan(result)
    assert ai.validate(plan, result, []) == []
    assert plan["scenarios"][0]["rr"] > 0

    wrong = good_plan(result)
    s = wrong["scenarios"][0]
    s["stop"], s["target1"] = s["target1"], s["stop"]
    assert "순서" in ai.validate(wrong, result, [])[0]

    made_up = good_plan(result)
    made_up["scenarios"][0]["target2"] += 10_000
    assert "레벨 근처" in ai.validate(made_up, result, [])[0]

    no_primary = good_plan(result)
    no_primary["scenarios"][0]["role"] = "alternative"
    assert "primary" in ai.validate(no_primary, result, [])[0]


def test_make_plan_retries_once(result, monkeypatch):
    bad = good_plan(result)
    bad["scenarios"][0]["target2"] += 10_000
    answers = [bad, good_plan(result)]
    prompts = []
    monkeypatch.setattr(ai, "call_claude", lambda prompt: prompts.append(prompt) or answers.pop(0))
    plan, error = ai.make_plan("BTC", result, [], "메모")
    assert error is None and plan["trade"] == "go"
    assert "이전 답의 문제" in prompts[1] and "메모" in prompts[0]

    monkeypatch.setattr(ai, "call_claude", lambda prompt: json.loads(json.dumps(bad)))
    plan, error = ai.make_plan("BTC", result, [], None)
    assert plan is None and error.startswith("검증 실패")


def test_call_claude_uses_stdin_without_tools(tmp_path, monkeypatch):
    log = tmp_path / "log.json"
    fake = tmp_path / "fake_claude.py"
    fake.write_text(
        "import json, os, sys\n"
        f"open({str(log)!r}, 'w').write(json.dumps({{'argv': sys.argv[1:], 'stdin': sys.stdin.read(), 'api_key': os.environ.get('ANTHROPIC_API_KEY'), 'oauth': os.environ.get('CLAUDE_CODE_OAUTH_TOKEN')}}))\n"
        "print(json.dumps({'type': 'result', 'is_error': False, 'result': '', 'structured_output': {'ok': 1}}))\n"
    )
    wrapper = tmp_path / "claude"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {fake} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(wrapper))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")  # 있어도 claude에는 넘기지 않아야 함(구독만 사용)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth-test")

    assert ai.call_claude("프롬프트; rm -rf /") == {"ok": 1}
    seen = json.loads(log.read_text())
    assert seen["stdin"] == "프롬프트; rm -rf /"
    assert seen["argv"][seen["argv"].index("--tools") + 1] == ""
    assert seen["api_key"] is None and seen["oauth"] == "oauth-test"

    wrapper.write_text("#!/bin/sh\necho 'limit reached' >&2\nexit 1\n")
    with pytest.raises(ai.ClaudeError, match="limit reached"):
        ai.call_claude("x")
