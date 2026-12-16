# ChartAnalyzerAI
Chart Analysis for Stocks &amp; Crypto

트레이딩뷰에서 내보낸 CSV로 기술분석을 계산하고, Claude가 다음날 대응 계획서를 만들고, 매매일지에서 계획 대비 뇌동매매를 판정하는 백엔드입니다. 웹페이지는 별도로 개발하고 이 저장소의 API를 호출합니다. API는 [docs/api.md](docs/api.md)에 있습니다.

## 실행

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # API_TOKEN을 채웁니다
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## CSV 내보내기

트레이딩뷰 차트 메뉴의 "차트 데이터 내보내기"로 종목마다 월·주·일·4시간·1시간봉 5개를 내보내고, 파일 이름을 바꾸지 않고 `POST /api/upload`로 올립니다. 그 시장의 일봉이 마감된 뒤에 내보내고, 주기마다 봉을 300개 이상 불러온 상태에서 내보냅니다.

선물 연결 시세(`NQ1!`, `MES1!`, `KRX:MKI1!` 등)는 차트 아래 **B-ADJ**(월물 조정)를 켜고 내보냅니다. 끄고 내보내면 월물이 바뀌는 날 가격이 끊겨 스윙·피보나치 계산이 틀어집니다.

장중에 내보내도 진행 중인 마지막 봉만 빼고 계산합니다. 다만 지연 시세 때문에 마지막 1시간봉이 시작하고 80분이 지나기 전에는 장중으로 보므로, 장 마감 직후에 내보내면 그날 일봉까지 빠집니다. 미니코스피는 17:05 이후(야간장 중에는 언제든), 미국 주식은 마감 50분 뒤부터 내보냅니다.

## 테스트

```bash
pip install -r requirements-dev.txt
python -m pytest
```
