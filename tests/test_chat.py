import json
import sys

from test_app import client, files_for  # noqa: F401

FAKE = r'''
import json, os, sys
d = os.environ["FAKE_DIR"]
argv, stdin = sys.argv[1:], sys.stdin.read()
open(os.path.join(d, "calls.jsonl"), "a").write(json.dumps({"argv": argv, "stdin": stdin,
                                                               "api_key": os.environ.get("ANTHROPIC_API_KEY"),
                                                               "oauth": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")}) + "\n")
sessions = os.path.join(d, "sessions")
known = open(sessions).read().split() if os.path.exists(sessions) else []
if "--resume" in argv and argv[argv.index("--resume") + 1] not in known:
    print("No conversation found", file=sys.stderr)
    print(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True,
                      "startup_failure_reason": "resume_target_not_found"}))
    sys.exit(1)
if "--session-id" in argv:
    open(sessions, "a").write(argv[argv.index("--session-id") + 1] + "\n")
print(json.dumps({"type": "system", "subtype": "init"}))
if os.path.exists(os.path.join(d, "limit")):
    print(json.dumps({"type": "result", "is_error": True, "result": "Claude usage limit reached"}))
    sys.exit(0)
answer = open(os.path.join(d, "answer")).read()
for i in range(0, len(answer), 7):
    print(json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                                         "delta": {"type": "text_delta", "text": answer[i:i + 7]}}}))
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": answer}))
'''


def setup_fake(tmp_path, monkeypatch):
    (tmp_path / "fake.py").write_text(FAKE)
    wrapper = tmp_path / "claude"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {tmp_path / 'fake.py'} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(wrapper))
    monkeypatch.setenv("FAKE_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")  # 있어도 claude에는 넘기지 않아야 함(구독만 사용)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth-test")


def calls(tmp_path):
    return [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]


def test_chat_flow(client, tmp_path, monkeypatch):
    setup_fake(tmp_path, monkeypatch)
    sym = "BINANCE_BTCUSDT.P"
    client.post("/api/upload", files=files_for(sym, ["1M", "1W", "1D", "240", "60"]))
    c = client.post("/api/chats", json={"symbol": sym}).json()
    assert c["symbol"] == sym and c["title"]
    url = f"/api/chats/{c['chat_id']}/messages"

    # 1) 새 세션: 맥락(계산 결과)과 함께 --session-id, 답 끝 작도 블록은 떼어 내 제안으로 저장
    (tmp_path / "answer").write_text('100 지지가 중요합니다.\n```drawings\n'
                                     '[{"kind": "hline", "points": [{"time": 1796800000, "price": 100}], "label": "지지"},'
                                     ' {"kind": "trendline", "points": [{"time": 1}]}]\n```')
    r = client.post(url, json={"content": "질문1; rm -rf /"}).json()
    msgs = client.get(url).json()
    assert [(m["role"], m["status"]) for m in msgs] == [("user", "done"), ("assistant", "done")]
    assert msgs[1]["id"] == r["message_id"] and msgs[1]["content"] == "100 지지가 중요합니다."
    first = calls(tmp_path)[0]
    assert "--session-id" in first["argv"] and first["argv"][first["argv"].index("--tools") + 1] == ""
    assert "[계산 결과]" in first["stdin"] and first["stdin"].endswith("[사용자]\n질문1; rm -rf /")
    assert first["api_key"] is None and first["oauth"] == "oauth-test"
    drawings = client.get("/api/drawings", params={"symbol": sym}).json()
    assert [(d["kind"], d["state"], d["chat_id"]) for d in drawings] == [("hline", "suggested", c["chat_id"])]
    ev = client.get("/api/updates", params={"since": 0}).json()["events"][-1]
    assert ev["type"] == "chat_message" and ev["data"]["status"] == "done" and ev["data"]["drawings"] == 1

    # 2) 이어가기: --resume, 맥락 없이 현재 작도만
    (tmp_path / "answer").write_text("네.")
    client.post(url, json={"content": "질문2"})
    second = calls(tmp_path)[1]
    assert second["argv"][second["argv"].index("--resume") + 1] == first["argv"][first["argv"].index("--session-id") + 1]
    assert "[계산 결과]" not in second["stdin"] and '"state": "suggested"' in second["stdin"]
    assert client.get(url, params={"since": r["message_id"]}).json()[-1]["content"] == "네."

    # 3) 서버의 세션 파일이 사라지면 DB 기록으로 새 세션
    (tmp_path / "sessions").unlink()
    client.post(url, json={"content": "질문3"})
    third, fourth = calls(tmp_path)[2:4]
    assert "--resume" in third["argv"] and "--session-id" in fourth["argv"]
    assert "[지금까지의 대화]" in fourth["stdin"] and "사용자: 질문1" in fourth["stdin"] and "Claude: 네." in fourth["stdin"]
    assert client.get(url).json()[-1]["status"] == "done"

    # 4) 사용량 한도: 실패로 남고 같은 대화에서 다시 보낼 수 있음
    (tmp_path / "limit").write_text("")
    last = client.post(url, json={"content": "질문4"}).json()
    m = client.get(url).json()[-1]
    assert m["id"] == last["message_id"] and m["status"] == "failed" and "usage limit" in m["error"]
    (tmp_path / "limit").unlink()
    assert client.post(url, json={"content": "질문5"}).status_code == 200
    assert client.get(url).json()[-1]["status"] == "done"

    assert client.post("/api/chats/999/messages", json={"content": "x"}).status_code == 404
    assert [x["chat_id"] for x in client.get("/api/chats", params={"symbol": sym}).json()] == [c["chat_id"]]


def test_chat_busy_and_plan_check(client):
    from app import db

    assert client.post("/api/chats", json={"symbol": "X", "plan_id": 5}).status_code == 404
    c = client.post("/api/chats", json={"symbol": "X"}).json()
    with db.connect() as con:
        db.add_message(con, c["chat_id"], "assistant", "", "writing", 0)
    assert client.post(f"/api/chats/{c['chat_id']}/messages", json={"content": "x"}).status_code == 409


def test_drawings(client):
    from app import db

    base = {"symbol": "X", "kind": "trendline", "points": [{"time": 1, "price": 10}, {"time": 2, "price": 11}]}
    d = client.post("/api/drawings", json=base).json()
    assert d["state"] == "user" and d["points"][1] == {"time": 2, "price": 11.0}
    assert client.post("/api/drawings", json={**base, "kind": "hline"}).status_code == 400  # 점 개수
    assert client.post("/api/drawings", json={**base, "kind": "circle"}).status_code == 400
    d = client.patch(f"/api/drawings/{d['id']}", json={"points": [{"time": 1, "price": 9}, {"time": 3, "price": 12}],
                                                       "label": "추세"}).json()
    assert d["points"][0]["price"] == 9 and d["label"] == "추세"
    assert client.patch(f"/api/drawings/{d['id']}", json={"state": "adopted"}).status_code == 400  # 제안이 아님

    with db.connect() as con:
        sid = db.add_drawing(con, "X", None, None, "hline", [{"time": 1, "price": 5}], "", "suggested", 0)
    assert client.patch(f"/api/drawings/{sid}", json={"state": "adopted"}).json()["state"] == "adopted"
    assert client.delete(f"/api/drawings/{sid}").json() == {"ok": True}
    assert client.delete(f"/api/drawings/{sid}").status_code == 404
    assert [x["id"] for x in client.get("/api/drawings", params={"symbol": "X"}).json()] == [d["id"]]
