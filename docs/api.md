# 웹페이지용 API 명세

웹페이지 개발을 백엔드와 같이 진행할 수 있도록 전체 API를 먼저 정합니다. "단계"는 설계 문서의 개발 단계이고, 모든 단계의 API가 동작합니다(4단계는 API 변경 없음).

## 공통

- 모든 요청에 `Authorization: Bearer <API_TOKEN>` 헤더를 붙입니다. 틀리면 `401`.
- 시각은 모두 UNIX 초(UTC)입니다. Lightweight Charts의 `time`에 그대로 넣을 수 있습니다.
- 오류는 `{"detail": "사유"}` 형식입니다.
- 주기 값: `1M`(월), `1W`(주), `1D`(일), `240`(4시간), `60`(1시간).
- 아래 JSON의 숫자는 모양을 보여 주는 예시입니다.

| 단계 | 메서드 | 경로 | 용도 |
|---|---|---|---|
| 1 | POST | `/api/upload` | 트레이딩뷰 CSV 업로드 |
| 1 | GET | `/api/uploads/{id}` | 업로드 상태와 계산 결과 |
| 1 | GET | `/api/uploads/{id}/bars?timeframe=` | 차트용 봉 데이터 |
| 2 | POST | `/api/analyze` | AI 계획서 작성 요청 |
| 2 | GET | `/api/plans?date=&symbol=` | 계획서 목록 |
| 2 | GET | `/api/plans/{id}` | 계획서 하나 (작성 중 상태 확인) |
| 2 | POST | `/api/elliott` | 엘리엇 카운트 등록·검증 |
| 3 | GET | `/api/updates?since=` | 2초 폴링 |
| 3 | GET | `/api/instruments` | 종목 목록과 최근 계획 요약 |
| 3 | GET, POST | `/api/trades` | 매매일지 목록·통계, 매매 기록 |
| 3 | POST | `/api/trades/check` | 저장 전 계획 대비 확인 |
| 3 | PATCH | `/api/trades/{id}` | 청산, 손절가 변경, 복기 메모 |
| 5 | POST | `/api/webhook/tradingview` | 트레이딩뷰 알림 수신 (웹페이지용 아님) |
| 5 | GET | `/api/alerts?limit=` | 최근 트레이딩뷰 알림 |
| 6 | GET, POST | `/api/chats` | 분석 대화 목록, 새 대화 |
| 6 | GET, POST | `/api/chats/{id}/messages?since=` | 메시지 보내기, 답 조각 조회 |
| 6 | GET, POST, PATCH, DELETE | `/api/drawings` | 작도 |

## 1단계 (동작함)

### POST /api/upload

`multipart/form-data`로 `files` 필드에 CSV를 여러 개 넣습니다(한 번에 50개, 파일당 5MB까지).

- 종목·주기는 파일 이름에서 읽습니다. 트레이딩뷰가 붙여 주는 이름(`CME_MINI_DL_MES1, 240.csv`)을 바꾸지 말고 올립니다.
- 종목마다 5개 주기가 모이면 바로 기술분석을 계산하고 `status`가 `ready`가 됩니다.
- 빠진 주기는 12시간 안에 따로 올리면 같은 업로드에 합쳐집니다. 같은 주기를 다시 올리면 바뀝니다.
- 필수 열(time, open, high, low, close)이 없거나, 가격이 숫자가 아니거나, 고가가 저가보다 낮은 봉이 있거나, 봉 간격이 파일 이름의 주기와 다르면 그 파일은 `rejected`로 돌려줍니다.

응답:

```json
{
  "results": [
    {
      "upload_id": 12,
      "symbol": "CME_MINI_DL_MES1",
      "status": "incomplete",
      "created_at": 1797294000,
      "files": [
        {"timeframe": "240", "filename": "CME_MINI_DL_MES1, 240.csv", "bar_count": 300,
         "first_time": 1790758800, "last_time": 1796814000, "dropped_last": false, "warnings": []}
      ],
      "missing": ["60"]
    }
  ],
  "rejected": [{"filename": "chart.csv", "error": "파일 이름에서 종목·주기를 읽을 수 없습니다 (예: CME_MINI_DL_MES1, 240.csv)"}]
}
```

`warnings` 예: Volume 열이 없음, 봉이 300개 미만.

`dropped_last`는 계산할 때 진행 중인 마지막 봉을 뺐는지입니다. 트레이딩뷰 지연 시세(최대 20분)를 감안해, 1시간봉 마지막 봉이 시작하고 80분이 안 지났으면 장중으로 보고 모든 주기의 마지막 봉을 뺍니다. 장이 닫혀 있으면 1시간·4시간봉은 완성이고, 일봉은 마지막 1시간봉이 평소 그날의 마지막 봉일 때만 완성입니다(미니코스피 일봉은 전날 18시 야간장부터라, 새벽이나 주말에 올리면 야간장만 든 일봉을 뺍니다). 주봉·월봉은 기간이 지났는지 보고, 주말(한국시간 토요일~월요일 07시)에 일봉까지 끝난 상태면 그 주의 주봉은 완성, 다음 월요일이 다음 달이면 월봉도 완성으로 봅니다.

### GET /api/uploads/{id}

위 `results` 항목 하나에 `analysis`가 붙습니다(`ready`가 아니면 `null`).

```json
{
  "upload_id": 12, "symbol": "CME_MINI_DL_MES1", "status": "ready", "missing": [], "files": [],
  "analysis": {
    "symbol": "CME_MINI_DL_MES1",
    "computed_at": 1797294000,
    "timeframes": {
      "240": {
        "bars": 299, "last_time": 1796799600, "close": 7226.25, "atr": 38.86,
        "trend": {"ma": {"20": 7269.5, "60": 7306.4, "120": 7349.3}, "ma_order": "bear",
                  "adx": 25.1, "plus_di": 15.2, "minus_di": 29.7, "swing": "mixed"},
        "indicators": {
          "rsi": 37.3,
          "macd": {"macd": -31.0, "signal": -28.0, "hist": -3.0},
          "bollinger": {"upper": 7354.5, "middle": 7269.5, "lower": 7184.6},
          "stochastic": {"k": 10.2, "d": 15.5},
          "volume": {"last": 58686, "ma20": 245536.7},
          "rsi_divergence": [{"type": "bullish", "times": [1796295600, 1796670000]}]
        },
        "patterns": [{"name": "engulfing", "time": 1796799600, "value": 100}],
        "swings": [{"time": 1796310000, "price": 7431.75, "kind": "high"}],
        "swing_pending": {"time": 1796670000, "price": 7209.5, "kind": "low"},
        "fibonacci": {"from": {"time": 1796310000, "price": 7431.75},
                      "to": {"time": 1796670000, "price": 7209.5, "confirmed": false},
                      "direction": "down",
                      "retracements": {"0.382": 7294.4, "0.5": 7320.6, "0.618": 7346.9, "0.786": 7384.2},
                      "extensions": {"1.272": 7149.0, "1.618": 7072.1}},
        "harmonics": [{"pattern": "gartley", "direction": "bullish", "points": {"X": {}, "A": {}, "B": {}, "C": {}},
                       "ratios": {"ab_xa": 0.62, "bc_ab": 0.5}, "prz": [7150.0, 7180.0], "in_prz": false}],
        "levels": [{"price": 7184.58, "source": "bb_lower"}, {"price": 7209.5, "source": "swing_low_pending"}],
        "candidates": {
          "reference_price": 7226.25,
          "long": {"stops": [{"price": 7209.5, "source": "swing_low"}, {"price": 7167.96, "source": "atr_1.5"}],
                   "targets": [{"price": 7269.53, "source": "ma20", "r": 2.58}]},
          "short": {"stops": [{"price": 7431.75, "source": "swing_high"}, {"price": 7284.54, "source": "atr_1.5"}],
                    "targets": [{"price": 7184.58, "source": "bb_lower", "r": 0.2}]}
        }
      }
    }
  }
}
```

- `ma_order`: `bull`(20>60>120), `bear`(20<60<120), `mixed`, 봉이 모자라면 `null`.
- `swing`: 최근 고점 2개·저점 2개가 모두 높아지면 `up`, 모두 낮아지면 `down`, 아니면 `mixed`.
- 스윙은 고점·저점에서 ATR(14)의 2배 이상 되돌리면 확정합니다. `swing_pending`은 아직 확정 안 된 현재 극점입니다.
- `patterns`: TA-Lib 캔들 패턴 61종 중 최근 3봉 안에서 나온 것. `value` 양수는 상승, 음수는 하락 신호.
- `harmonics`: 최근 확정 스윙 4점(X, A, B, C) 비율이 맞는 패턴과 D가 올 반전 예상 구간(`prz`).
- `levels`: 이동평균, 볼린저, 스윙, 피보나치, PRZ 가격을 모은 목록. Claude는 이 목록의 가격만 인용합니다.
- `candidates`: 일봉·4시간봉·1시간봉에만 있습니다. 마지막 종가 기준 손절 후보와 익절 후보(가까운 레벨 3개)이고, `r`은 첫 번째 손절 후보 기준 손익비입니다.

### GET /api/uploads/{id}/bars?timeframe=60

```json
{"timeframe": "60", "dropped_last": true,
 "bars": [{"time": 1796796000, "open": 7230.0, "high": 7236.5, "low": 7221.25, "close": 7226.25, "volume": 10234}]}
```

올린 봉 전체를 돌려줍니다. `dropped_last`가 `true`면 마지막 봉은 분석에 쓰지 않은 진행 중 봉입니다. Volume이 없던 파일은 `volume`이 `null`입니다.

## 2단계 (동작함)

### POST /api/analyze

요청 `{"upload_id": 12, "note": "본인 메모(선택, 2000자까지)"}` → 응답 `{"plan_id": 7, "status": "running"}`.

- 5개 주기가 모두 올라온(`ready`) 업로드만 받습니다. 아니면 `400`, 같은 업로드로 작성 중인 계획서가 있으면 `409`.
- 백그라운드에서 `claude -p`로 작성합니다. 보통 수십 초에서 몇 분 걸리고, 끝나면 `/api/updates`에 `plan` 이벤트가 옵니다.
- 그 업로드에 등록한 엘리엇 카운트(주기마다 가장 최근 것)와 메모를 같이 넘깁니다.

### GET /api/plans?date=2026-12-15&symbol=CME_MINI_DL_MES1, GET /api/plans/{id}

목록은 최신순 배열, `{id}`는 항목 하나입니다. `date`는 작성일(한국시간)이고 둘 다 생략할 수 있습니다.

```json
{
  "plan_id": 7, "upload_id": 12, "symbol": "CME_MINI_DL_MES1", "date": "2026-12-15", "status": "done",
  "note": "3파 진행으로 봄", "error": null, "created_at": 1797294000,
  "direction": "down", "confidence": "medium",
  "trade": "wait", "trade_reason": "…",
  "scenarios": [
    {"side": "short", "role": "primary", "condition": "", "entry_low": 7269.53, "entry_high": 7294.4,
     "stop": 7320.63, "target1": 7209.5, "target2": 7184.58, "invalidation": "…", "rr": 2.41},
    {"side": "long", "role": "alternative", "condition": "7,184 지지 확인 후", "entry_low": 7184.58, "entry_high": 7209.5,
     "stop": 7167.96, "target1": 7269.53, "target2": 7306.44, "invalidation": "…", "rr": 2.85}
  ],
  "trend_follow": {"strength": "weak", "approach": "counter_trend", "reason": "…"},
  "rationale": {"trend": "…", "indicators": "…", "patterns": "…", "fibonacci": "…", "harmonic": "…", "elliott": "…"},
  "conflicts": ["…"]
}
```

- `status`: `running`(작성 중), `done`, `failed`(이유는 `error`). 계획서 필드는 `done`일 때만 붙습니다.
- `direction`: `up`·`down`·`neutral`, `confidence`: `low`·`medium`·`high`, `trade`: `go`(진행)·`wait`(관망).
- `scenarios`: `role`이 `primary`(주 시나리오)·`alternative`(대안). `rr`은 진입 구간 가운데 기준 익절1 손익비로 백엔드가 계산합니다.
- `trend_follow.strength`: `weak`·`moderate`·`strong`, `approach`: `trend_follow`·`counter_trend`·`none`.
- 백엔드 검증: 롱은 손절 < 진입 < 익절1 ≤ 익절2(숏은 반대), 모든 가격이 계산한 레벨에서 1시간봉 ATR의 0.5배 안. 틀리면 문제를 알려주고 한 번 더 요청하고, 또 틀리면 `failed`.

### POST /api/elliott

요청 `{"upload_id": 12, "timeframe": "240", "prices": [6898, 7438.25, 7315.5]}`(0파 시작점부터 파동 끝 가격 3~6개) → 응답

```json
{"direction": "up", "valid": true, "violations": [], "next": {"wave": 3, "targets": {"w1x1.0": 7855.75, "w1x1.618": 8189.6245, "w1x2.618": 8729.8745}}}
```

규칙 위반이 있으면 `valid`가 `false`이고 `violations`에 이유가 들어갑니다. 등록한 카운트는 다음 계획서 작성 때 Claude에 같이 넘기고, `next.targets` 가격도 계획서에 쓸 수 있는 레벨로 인정합니다.

## 3단계 (동작함)

### GET /api/updates?since=105

```json
{"cursor": 107, "events": [
  {"id": 106, "type": "plan", "data": {"plan_id": 7, "symbol": "CME_MINI_DL_MES1", "status": "running"}, "created_at": 1797294000},
  {"id": 107, "type": "plan", "data": {"plan_id": 7, "symbol": "CME_MINI_DL_MES1", "status": "done"}, "created_at": 1797294090}
]}
```

- 페이지를 처음 열 때 `since` 없이 부르면 이벤트 없이 현재 `cursor`만 줍니다. 그다음부터 2초마다 `since=cursor`로 부릅니다.
- 한 번에 200개까지 주고, 더 있으면 다음 호출에 이어서 나옵니다.
- `type`: `upload`(`{"upload_id", "symbol", "status"}`, CSV를 올릴 때마다), `plan`(`{"plan_id", "symbol", "status"}`, 작성 시작·완료·실패), `alert`(`{"alert_id", "symbol", "price", "message"}`, 트레이딩뷰 알림을 받을 때마다). `chat_message`(`{"chat_id", "message_id", "status", "drawings"}`, Claude 답이 끝나거나 실패할 때. `drawings`는 이번 답의 작도 제안 수).

### GET /api/instruments

```json
[{"symbol": "CME_MINI_DL_MES1", "last_close": 7226.25, "last_time": 1796799600, "upload_id": 12,
  "plan": {"plan_id": 7, "date": "2026-12-15", "status": "done", "trade": "wait", "direction": "down"}}]
```

- 종목마다 계산이 끝난 가장 최근 업로드 기준입니다. `last_close`·`last_time`은 1시간봉 마지막 완성 봉입니다.
- `plan`은 그 종목의 가장 최근 계획서이고, 없으면 `null`입니다. `trade`·`direction`은 `done`일 때만 값이 있습니다.

### POST /api/trades

요청

```json
{"symbol": "CME_MINI_DL_MES1", "side": "long", "qty": 2, "point_value": 5,
 "entry_time": 1797346800, "entry_price": 7270.5, "stop": 7250, "target": 7310,
 "reason": "…", "emotion": "…", "snapshot_url": "https://www.tradingview.com/x/…"}
```

- `symbol`은 업로드한 CSV 파일 이름의 종목(계획서의 `symbol`)과 같아야 계획서가 연결됩니다.
- `point_value`: 1포인트당 금액(MES 5, NQ 20, 미니코스피 50000 등). 생략하면 1이고 손익 계산에만 씁니다.
- `stop`·`target`·`reason`·`emotion`·`snapshot_url`은 생략할 수 있습니다. 손절가는 진입가 반대쪽, 익절가는 유리한 쪽이어야 하고(아니면 `400`), 스냅샷 링크는 `https://`만 받습니다.

응답(목록·수정 응답의 항목도 같은 모양)

```json
{"id": 31, "symbol": "CME_MINI_DL_MES1", "side": "long", "qty": 2, "point_value": 5,
 "entry_time": 1797346800, "entry_price": 7270.5, "stop_at_entry": 7250, "stop": 7250, "target": 7310,
 "exit_time": null, "exit_price": null, "plan_id": 7, "reason": "…", "emotion": "…", "snapshot_url": "…",
 "review": null, "impulsive": true,
 "violations": [{"code": "outside_zone", "message": "진입가 7,270.5이 진입 구간 7,240–7,260 밖 (+10.5)"}],
 "pnl": null, "r_multiple": null, "stop_changes": [], "created_at": 1797346900, "updated_at": 1797346900}
```

- 계획서 연결: 진입 시각 전에 작성이 끝난 그 종목의 가장 최근 계획서를, 작성 후 24시간 안(토·일은 빼고 셈)의 진입에만 붙입니다. 공휴일은 따로 빼지 않습니다.
- `violations`의 `code`(설계 문서의 뇌동 판정 규칙):

| code | 뜻 |
|---|---|
| `no_plan` | 연결된 계획서 없음 |
| `plan_wait` | 계획서가 관망(`wait`)인데 진입 |
| `opposite` | 계획서에 같은 방향 시나리오가 없음 |
| `outside_zone` | 진입가가 같은 방향 시나리오(주 시나리오 우선)의 진입 구간 밖 |
| `stop_missing` | 진입 때 손절가 없음 |
| `stop_wider` | 진입 때 손절가가 계획 손절가보다 멂 |
| `stop_moved_away` | 보유 중 손절가를 불리한 쪽으로 옮기거나 지움 |

- `impulsive`는 위반이 하나라도 있으면 `true`입니다.
- `pnl` = 방향 × (청산가 − 진입가) × `qty` × `point_value`, `r_multiple` = 방향 × (청산가 − 진입가) ÷ |진입가 − `stop_at_entry`|. 청산 전에는 `null`입니다.

### POST /api/trades/check

`POST /api/trades`와 같은 요청으로, 저장하지 않고 판정만 합니다. 매매 기록 화면의 "계획 대비 확인"용입니다.

```json
{"plan": {"plan_id": 7, "created_at": 1797294090, "trade": "go", "direction": "up"},
 "scenario": {"side": "long", "role": "primary", "entry_low": 7240, "entry_high": 7260, "stop": 7230, "…": "…"},
 "impulsive": true,
 "violations": [{"code": "outside_zone", "message": "…"}]}
```

`plan`·`scenario`는 없으면 `null`입니다.

### PATCH /api/trades/{id}

보낸 필드만 바뀝니다.

- 청산: `{"exit_time": 1797357600, "exit_price": 7305}` (둘 다 같이). 다시 보내면 고칩니다.
- 손절가 변경: `{"stop": 7262}`. `null`이면 손절가를 지운 것으로 봅니다. 바뀔 때마다 `stop_changes`에 `{"old_stop", "new_stop", "changed_at"}`가 쌓이고, 불리한 쪽이면 `stop_moved_away`가 붙습니다. 청산한 매매는 바꿀 수 없습니다(`400`).
- 복기 메모: `{"review": "…"}`

### GET /api/trades?from=2026-12-01&to=2026-12-31&symbol=&impulsive=true

`from`·`to`는 진입일(한국시간) 범위이고 모두 생략할 수 있습니다. 최신순입니다.

```json
{"trades": [ … ],
 "stats": {
   "planned":   {"count": 14, "closed": 14, "win_rate": 0.571, "avg_r": 0.6, "total_r": 8.4},
   "impulsive": {"count": 9, "closed": 9, "win_rate": 0.222, "avg_r": -0.8, "total_r": -7.2},
   "violations": {"no_plan": 4, "plan_wait": 0, "opposite": 1, "outside_zone": 3, "stop_missing": 1, "stop_wider": 1, "stop_moved_away": 2}
 }}
```

- `stats`는 기간·종목 조건의 전체 매매로 계산하고, `impulsive=true|false`는 `trades` 목록만 거릅니다("뇌동만 보기").
- `win_rate`는 청산한 매매 중 손익이 0보다 큰 비율, `avg_r`·`total_r`은 R배수가 있는 청산 매매 기준입니다. 종목마다 통화가 달라서 손익 합계는 주지 않습니다.
- `violations`는 항목별 해당 매매 수입니다.

## 5단계 (동작함)

### POST /api/webhook/tradingview

트레이딩뷰가 부르는 주소이고 웹페이지는 쓰지 않습니다. `Authorization` 헤더 대신 아래 세 가지로 막습니다.

- `.env`의 `WEBHOOK_SECRET`이 비어 있으면 받지 않습니다(`403`).
- 트레이딩뷰 발신 IP 4개(52.89.214.238, 34.212.75.30, 54.218.53.128, 52.32.178.7)에서 온 요청만 받습니다(`403`).
- 본문은 4KB까지의 JSON이고 `secret`이 `WEBHOOK_SECRET`과 같아야 합니다(`400`, `403`, `413`).

트레이딩뷰 알림의 메시지 칸에 넣을 내용:

```json
{"secret": "<WEBHOOK_SECRET>", "symbol": "{{ticker}}", "price": {{close}}, "message": "26,400 저항 터치"}
```

`symbol`(100자), `price`, `message`(500자)는 생략할 수 있고, `{{ticker}}`·`{{close}}`는 트레이딩뷰가 알림 때 채웁니다. 응답은 `{"ok": true}`이고, 받은 알림은 `/api/updates`의 `alert` 이벤트로 웹에 갑니다. `secret`은 저장하지 않습니다.

### GET /api/alerts?limit=20

최근 알림부터 `limit`개(1~200, 기본 20). 대시보드의 "트레이딩뷰 알림" 첫 화면용이고, 그 뒤로는 `alert` 이벤트로 더합니다.

```json
[{"id": 3, "symbol": "MNQ1!", "price": 26380.25, "message": "26,400 저항 터치", "received_at": 1797429600}]
```

## 6단계 (동작함)

### GET /api/chats?symbol=, POST /api/chats

새 대화: 요청 `{"symbol": "CME_MINI_DL_MNQ1", "plan_id": 7, "title": ""}` → 대화 하나. `plan_id`·`title`은 생략할 수 있고, `title`이 없으면 종목과 시각으로 붙입니다. 목록은 최근에 말한 순서입니다.

```json
{"chat_id": 3, "symbol": "CME_MINI_DL_MNQ1", "plan_id": 7, "title": "CME_MINI_DL_MNQ1 12/16 23:10", "created_at": 1797430200, "updated_at": 1797430200}
```

- 대화마다 Claude 세션 하나를 씁니다. 첫 메시지에는 계획서(`plan_id`가 있으면), 그 업로드(없으면 그 종목의 최근 업로드)의 CSV 요약·계산 결과·엘리엇 카운트를 맥락으로 넣고, 메시지마다 그 종목의 현재 작도 목록을 같이 넘깁니다.
- 두 번째 메시지부터는 같은 세션을 이어갑니다(`claude -p --resume`, 도구 없음, 긴 대화는 자동 요약). 서버의 세션 파일이 지워졌으면 DB에 남은 대화로 새 세션을 만들어 이어갑니다.

### POST /api/chats/{id}/messages

요청 `{"content": "…"}`(20000자까지) → `{"user_message_id": 41, "message_id": 42}`. `message_id`는 Claude 답이고 `status: writing`으로 바로 생깁니다. 답을 쓰는 중이면 `409`입니다.

### GET /api/chats/{id}/messages?since=40

`id`가 `since`보다 큰 메시지(생략하면 전부).

```json
[{"id": 41, "role": "user", "content": "…", "status": "done", "error": null, "created_at": 1797430210, "updated_at": 1797430210},
 {"id": 42, "role": "assistant", "content": "지금까지 쓴 답", "status": "writing", "error": null, "created_at": 1797430210, "updated_at": 1797430212}]
```

- 답을 쓰는 동안 `content`가 0.5초마다 늘어납니다. 웹은 `writing`인 메시지 앞까지를 `since`로 두고 2초마다 다시 부르면 됩니다.
- `failed`면 `error`에 이유(구독 사용량 한도, 시간 초과 등)가 있습니다. 같은 대화에서 다시 보내면 됩니다.

### /api/drawings

- `GET /api/drawings?symbol=&plan_id=`
- `POST /api/drawings` 요청 `{"symbol", "plan_id", "chat_id", "kind", "points": [{"time", "price"}], "label"}` → 작도 하나(`state: "user"`)
- `PATCH /api/drawings/{id}` 이동(`points`), 이름(`label`), Claude 제안 채택(`state: "adopted"`, `suggested`인 것만)
- `DELETE /api/drawings/{id}` → `{"ok": true}`. Claude 제안을 지울 때도 씁니다.

```json
{"id": 9, "symbol": "CME_MINI_DL_MNQ1", "plan_id": 7, "chat_id": 3, "kind": "hline",
 "points": [{"time": 1797429600, "price": 26400.0}], "label": "저항", "state": "suggested",
 "created_at": 1797430230, "updated_at": 1797430230}
```

- `kind`와 점 개수: `hline` 1개, `trendline` 2개, `zone` 2개(두 가격 사이 구간), `wave_label` 1개(`label`에 파동 번호). 틀리면 `400`.
- `state`: `user`(직접 그림), `suggested`(Claude 제안), `adopted`(제안 채택). Claude는 답 끝에 작도 블록을 붙여 제안하고, 백엔드가 블록을 떼어 내 `suggested`로 저장합니다(답 하나에 10개까지).
