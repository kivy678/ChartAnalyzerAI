# ChartAnalyzerAI
Chart Analysis for Stocks &amp; Crypto

트레이딩뷰에서 내보낸 CSV로 기술분석을 계산하고, Claude가 다음날 대응 계획서를 만들고, 매매일지에서 계획 대비 뇌동매매를 판정하고, Claude와 대화하며 분석합니다. 웹 화면(`app/static`)도 같은 서버에서 열리고, API는 [docs/api.md](docs/api.md)에 있습니다.

## 실행

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # API_TOKEN을 채웁니다
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

브라우저에서 `http://127.0.0.1:8000/`을 열면 대시보드, CSV 올리기, 계획서, 분석 대화, 매매일지, 설정 화면이 나옵니다. 처음 한 번 `.env`의 `API_TOKEN` 값을 넣으면 그 브라우저에 저장됩니다. 차트는 [TradingView Lightweight Charts](https://github.com/tradingview/lightweight-charts)(Apache 2.0, `app/static/vendor`)로 그립니다.

Claude는 API 키가 아니라 Claude 구독(Pro/Max)으로 호출합니다. 서버 PC에서 `claude`를 실행해 구독 계정으로 로그인하거나, `claude setup-token`으로 만든 토큰을 `.env`의 `CLAUDE_CODE_OAUTH_TOKEN`에 넣습니다. `ANTHROPIC_API_KEY`가 환경변수나 `.env`에 있으면 claude가 그것을 먼저 써서 API 요금이 나가므로, claude를 부를 때 빼고 넘깁니다.

## 윈도우 실행 파일 빌드

Python 3.11 이상이 필요합니다. 저장소 폴더에서 PowerShell로 실행합니다.

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

- 결과는 `dist\ChartAnalyzerAI\` 폴더입니다. 폴더째 옮겨서 씁니다.
- 그 폴더의 `.env.example`을 `.env`로 복사하고 `API_TOKEN`을 채운 뒤 `ChartAnalyzerAI.exe`를 실행하고, 브라우저에서 `http://127.0.0.1:8000/`을 엽니다.
- `.env`와 `chart.db`는 실행한 폴더(현재 폴더) 기준입니다. 다른 폴더에서 실행하면 거기서 찾습니다.
- `claude` CLI는 따로 설치합니다. npm으로 설치한 `claude.cmd`는 실행 파일에서 호출되지 않으니, 네이티브 설치(`claude.exe`)를 쓰거나 `.env`의 `CLAUDE_BIN`에 `claude.exe` 전체 경로를 적습니다.

## CSV 내보내기

트레이딩뷰 차트 메뉴의 "차트 데이터 내보내기"로 종목마다 월·주·일·4시간·1시간봉 5개를 내보내고, 파일 이름을 바꾸지 않고 `POST /api/upload`로 올립니다. 그 시장의 일봉이 마감된 뒤에 내보내고, 주기마다 봉을 300개 이상 불러온 상태에서 내보냅니다.

선물 연결 시세(`NQ1!`, `MES1!`, `KRX:MKI1!` 등)는 차트 아래 **B-ADJ**(월물 조정)를 켜고 내보냅니다. 끄고 내보내면 월물이 바뀌는 날 가격이 끊겨 스윙·피보나치 계산이 틀어집니다.

장중에 내보내도 진행 중인 마지막 봉만 빼고 계산합니다. 다만 지연 시세 때문에 마지막 1시간봉이 시작하고 80분이 지나기 전에는 장중으로 보므로, 장 마감 직후에 내보내면 그날 일봉까지 빠집니다. 미니코스피는 17:05 이후(야간장 중에는 언제든), 미국 주식은 마감 50분 뒤부터 내보냅니다.

## 트레이딩뷰 웹훅 알림

트레이딩뷰는 외부에서 접속되는 HTTPS(443) 주소로만 알림을 보내고, 계정에 2단계 인증이 켜져 있어야 웹훅을 쓸 수 있습니다.

1. `.env`에 `WEBHOOK_SECRET`(32자 이상)을 넣습니다.
2. nginx·Caddy 같은 리버스 프록시로 HTTPS를 받아 이 서버로 넘기고, 실제 발신 IP를 읽도록 uvicorn을 이렇게 띄웁니다.
   `uvicorn app.main:app --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1`
3. 트레이딩뷰 알림의 웹훅 URL에 `https://<주소>/api/webhook/tradingview`를 넣고, 메시지 칸에 `docs/api.md`의 JSON을 넣습니다.

## 테스트

```bash
pip install -r requirements-dev.txt
python -m pytest
```
