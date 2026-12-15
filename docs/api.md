# 웹페이지용 API 명세

웹페이지 개발을 백엔드와 같이 진행할 수 있도록 전체 API를 먼저 정합니다. "단계"는 설계 문서의 개발 단계이고, 1·2단계 API가 지금 동작합니다.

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
| 3 | GET | `/api/instruments` | 종목 목록과 오늘 계획 요약 |
| 3 | GET, POST, PATCH | `/api/trades` | 매매일지 |
| 5 | POST | `/api/webhook/tradingview` | 트레이딩뷰 알림 수신 (웹페이지용 아님) |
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

`dropped_last`는 계산할 때 진행 중인 마지막 봉을 뺐는지입니다. 1시간봉 마지막 봉이 아직 안 끝났으면 장중으로 보고 모든 주기의 마지막 봉을 빼고, 장 마감 뒤라면 주봉·월봉만 기간이 지났는지 봅니다.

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
- 백그라운드에서 `claude -p`로 작성합니다. 보통 수십 초에서 몇 분 걸리고, 3단계 전까지는 `GET /api/plans/{id}`로 `status`를 확인합니다.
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

## 3단계 (예정)

### GET /api/updates?since=0

```json
{"cursor": 105, "events": [
  {"id": 104, "type": "plan", "data": {"plan_id": 7, "status": "running"}},
  {"id": 105, "type": "plan", "data": {"plan_id": 7, "status": "done"}}
]}
```

다음 호출에 `since=cursor`를 넣습니다. `type`: `upload`, `plan`, `alert`, `chat_message`.

### GET /api/instruments

```json
[{"symbol": "CME_MINI_DL_MES1", "last_close": 7226.25, "last_time": 1796799600,
  "upload_id": 12, "plan": {"plan_id": 7, "trade": "wait", "direction": "down"}}]
```

### /api/trades

- `GET /api/trades?from=2026-12-01&to=2026-12-31&symbol=`
- `POST /api/trades` 요청 `{"symbol", "side": "long|short", "qty", "entry_time", "entry_price", "stop", "target", "reason", "emotion", "snapshot_url"}`
- `PATCH /api/trades/{id}` 청산(`exit_time`, `exit_price`), 손절가 변경, 복기 메모. 손절가 변경은 이력으로 남습니다.

응답 항목에 `plan_id`, `pnl`, `r_multiple`, `impulsive`(뇌동 여부), `violations`(위반 항목)가 붙습니다.

## 5단계 (예정)

### POST /api/webhook/tradingview

트레이딩뷰 알림 메시지 본문(JSON)에 `secret`을 넣습니다. 트레이딩뷰 발신 IP만 받고, 받은 알림은 `/api/updates`의 `alert` 이벤트로 웹에 전달합니다.

## 6단계 (예정)

### /api/chats

- `GET /api/chats?symbol=` 대화 목록
- `POST /api/chats` 요청 `{"symbol", "plan_id", "title"}` → `{"chat_id": 3}`
- `POST /api/chats/{id}/messages` 요청 `{"content": "…"}` → `{"message_id": 41}`. 답은 `status: writing`으로 바로 생기고 조각이 쌓입니다.
- `GET /api/chats/{id}/messages?since=40` → `[{"id": 41, "role": "assistant", "content": "지금까지 쓴 답", "status": "writing|done|failed"}]`

### /api/drawings

- `GET /api/drawings?plan_id=7`
- `POST /api/drawings` 요청 `{"plan_id", "chat_id", "kind": "hline|trendline|zone|wave_label", "points": [{"time", "price"}], "label"}`
- `PATCH /api/drawings/{id}` 이동(`points`), 이름(`label`), Claude 제안 채택(`state: "adopted"`)
- `DELETE /api/drawings/{id}`
