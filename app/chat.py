"""분석 대화: 대화마다 Claude 세션 하나. 답 조각을 DB에 쌓고 웹은 폴링으로 받는다."""
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid

from . import ai, db, upload

TIMEOUT = 900  # 초
FLUSH_SECONDS = 0.5  # 답 조각을 DB에 쓰는 간격
MAX_SUGGESTIONS = 10
POINTS = {"hline": 1, "trendline": 2, "zone": 2, "wave_label": 1}  # 작도 종류별 점 개수

INSTRUCTIONS = """너는 {symbol} 차트를 사용자와 같이 보며 기술분석을 의논하는 상대다.
- 가격·지표 숫자는 아래 [계산 결과], [계획서], [현재 작도]에 있는 값만 근거로 쓰고, 없는 값은 지어내지 않는다.
- 시황·뉴스는 다루지 않는다. 한국어로 답한다.
- 차트에 선을 제안할 때만 답 맨 끝에 아래 형식의 블록을 붙인다. 블록은 화면에서 떼어 내 차트에 '제안'으로 그린다.
```drawings
[{{"kind": "hline", "points": [{{"time": 1797429600, "price": 26400}}], "label": "저항"}}]
```
kind: hline(점 1개), trendline(점 2개), zone(두 점의 가격 사이 구간, 점 2개), wave_label(점 1개, label에 파동 번호).
time은 UNIX 초, 한 번에 {max_suggestions}개까지."""

_BLOCK = re.compile(r"\n?```drawings\s*\n(.*?)\n?```\s*$", re.DOTALL)


class ResumeMissing(Exception):
    """Claude 세션 파일이 없어 --resume을 못 함."""


def _drawings_text(con, symbol):
    rows = db.list_drawings(con, symbol=symbol)
    return json.dumps([{"id": r["id"], "kind": r["kind"], "points": json.loads(r["points"]), "label": r["label"],
                        "state": r["state"]} for r in rows], ensure_ascii=False)


def _context(con, chat):
    """새 세션 첫 메시지에 넣을 맥락: 지시, 계획서, 계산 결과, 올린 CSV 요약, 엘리엇 카운트."""
    parts = [INSTRUCTIONS.format(symbol=chat["symbol"], max_suggestions=MAX_SUGGESTIONS)]
    upload_id = None
    if chat["plan_id"]:
        plan = db.get_plan(con, chat["plan_id"])
        upload_id = plan["upload_id"]
        if plan["plan"]:
            parts += ["[계획서]", plan["plan"]]
    else:
        row = con.execute("SELECT id FROM uploads WHERE symbol = ? AND status = 'ready' ORDER BY id DESC LIMIT 1",
                          (chat["symbol"],)).fetchone()
        upload_id = row["id"] if row else None
    if upload_id:
        summary = upload.upload_summary(con, upload_id, with_analysis=True)
        analysis = summary.pop("analysis", None)
        parts += ["[올린 CSV]", json.dumps(summary, ensure_ascii=False)]
        if analysis:
            parts += ["[계산 결과]", json.dumps(analysis, ensure_ascii=False)]
        elliott = db.latest_elliott(con, upload_id)
        if elliott:
            parts += ["[본인 엘리엇 카운트와 규칙 검증]", json.dumps(elliott, ensure_ascii=False)]
    return parts


def build_prompt(con, chat, content, fresh, before_id):
    """fresh면 새 세션이라 맥락과 지금까지의 대화 기록을 같이 넣는다. 메시지마다 현재 작도를 붙인다."""
    parts = []
    if fresh:
        parts += _context(con, chat)
        history = [m for m in db.list_messages(con, chat["id"]) if m["id"] < before_id and m["status"] == "done"]
        if history:
            parts += ["[지금까지의 대화]"] + [f"{'사용자' if m['role'] == 'user' else 'Claude'}: {m['content']}"
                                            for m in history]
    parts += ["[현재 작도]", _drawings_text(con, chat["symbol"]), "[사용자]", content]
    return "\n".join(parts)


def parse_drawings(text):
    """답 끝의 작도 블록을 떼어 낸다. → (블록 뺀 본문, 작도 목록). 형식이 틀리면 본문 그대로."""
    m = _BLOCK.search(text)
    if not m:
        return text, []
    try:
        items = json.loads(m.group(1))
    except json.JSONDecodeError:
        return text, []
    out = []
    for d in items if isinstance(items, list) else []:
        try:
            kind, pts = d["kind"], d["points"]
            if kind not in POINTS or len(pts) != POINTS[kind]:
                continue
            points = [{"time": int(p["time"]), "price": float(p["price"])} for p in pts]
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"kind": kind, "points": points, "label": str(d.get("label", ""))[:100]})
    return text[:m.start()].rstrip(), out[:MAX_SUGGESTIONS]


def run_claude(prompt, session_id, resume, on_text):
    """claude -p를 스트리밍으로 실행한다. on_text(지금까지의 답)를 조각마다 부른다. → 최종 답."""
    cmd = [os.environ.get("CLAUDE_BIN") or "claude", "-p",
           "--output-format", "stream-json", "--verbose", "--include-partial-messages",
           "--tools", "", "--autocompact", "auto",
           "--resume" if resume else "--session-id", session_id]
    cwd = os.path.dirname(os.path.abspath(db.DB_PATH))  # --resume은 같은 폴더에서 해야 세션을 찾는다
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as err:
        try:  # 윈도우 기본 cp949가 아니라 UTF-8로 주고받음
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                    encoding="utf-8", errors="replace", cwd=cwd, env=ai.claude_env())
        except FileNotFoundError:
            raise RuntimeError("claude 명령을 찾을 수 없습니다 (Claude Code 설치 또는 CLAUDE_BIN 확인)") from None
        timer = threading.Timer(TIMEOUT, proc.kill)
        timer.start()
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
            text, result = "", None
            for line in proc.stdout:
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "stream_event":
                    e = ev.get("event") or {}
                    delta = e.get("delta") or {}
                    if e.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                        text += delta.get("text", "")
                        on_text(text)
                elif ev.get("type") == "result":
                    result = ev
            proc.wait()
        finally:
            timer.cancel()
        err.seek(0)
        stderr = err.read().strip()
    if result is None:
        raise RuntimeError(f"claude가 답을 끝내지 못했습니다 (코드 {proc.returncode}): {stderr[:500]}")
    if result.get("startup_failure_reason") == "resume_target_not_found":
        raise ResumeMissing()
    if result.get("is_error"):
        reason = result.get("result") or "; ".join(result.get("errors") or []) or stderr
        raise RuntimeError(f"claude 오류: {str(reason)[:500]}")
    return result.get("result") or text


def reply(chat_id, message_id, content):
    """assistant 메시지(message_id)를 채운다. BackgroundTasks에서 실행."""
    with db.connect() as con:
        chat = db.get_chat(con, chat_id)
        resume = bool(chat["started"])
        session_id = chat["session_id"] if resume else str(uuid.uuid4())
        prompt = build_prompt(con, chat, content, not resume, message_id)

    last = [0.0]

    def on_text(text):
        if time.monotonic() - last[0] >= FLUSH_SECONDS:
            last[0] = time.monotonic()
            with db.connect() as c:
                db.update_message(c, message_id, text, "writing", None, int(time.time()))

    try:
        try:
            answer = run_claude(prompt, session_id, resume, on_text)
        except ResumeMissing:  # 서버의 세션 파일이 지워졌으면 DB 기록으로 새 세션을 만든다
            session_id = str(uuid.uuid4())
            with db.connect() as con:
                prompt = build_prompt(con, chat, content, True, message_id)
            answer = run_claude(prompt, session_id, False, on_text)
    except Exception as e:  # 사용량 한도, 시간 초과 등: 실패로 남기고 같은 대화에서 다시 보내면 된다
        now = int(time.time())
        with db.connect() as con:
            row = con.execute("SELECT content FROM chat_messages WHERE id = ?", (message_id,)).fetchone()
            db.update_message(con, message_id, row["content"], "failed", str(e), now)
            db.add_event(con, "chat_message", {"chat_id": chat_id, "message_id": message_id, "status": "failed"}, now)
        return

    text, suggestions = parse_drawings(answer)
    now = int(time.time())
    with db.connect() as con:
        db.set_chat_session(con, chat_id, session_id, True, now)
        db.update_message(con, message_id, text, "done", None, now)
        for d in suggestions:
            db.add_drawing(con, chat["symbol"], chat["plan_id"], chat_id, d["kind"], d["points"], d["label"],
                           "suggested", now)
        db.add_event(con, "chat_message", {"chat_id": chat_id, "message_id": message_id, "status": "done",
                                           "drawings": len(suggestions)}, now)
