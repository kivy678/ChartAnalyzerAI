// 모든 화면이 같이 쓰는 것: 테마, API 토큰, API 호출, 상단 메뉴, 2초 폴링, 표기
document.documentElement.dataset.theme = localStorage.getItem('theme') || 'light';

const TFS = ['1M', '1W', '1D', '240', '60'];
const TF_SHORT = {'1M': '월', '1W': '주', '1D': '일', '240': '4시간', '60': '1시간'};
const TF_LONG = {'1M': '월봉', '1W': '주봉', '1D': '일봉', '240': '4시간봉', '60': '1시간봉'};
const SIDE = {long: '롱', short: '숏'};
const SIDE_CLASS = {long: 'up', short: 'down'};
const DIRECTION = {up: '상승 우세', down: '하락 우세', neutral: '중립'};
const TRADE = {go: '진행', wait: '관망'};
const CONFIDENCE = {low: '낮음', medium: '중간', high: '높음'};
const PLAN_STATUS = {running: '작성 중', done: '완료', failed: '실패'};

function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}
function $(sel) { return document.querySelector(sel); }
function param(name) { return new URLSearchParams(location.search).get(name); }
function enc(v) { return encodeURIComponent(v); }

// ---- API ----
async function api(path, opts = {}) {
  const headers = {Authorization: 'Bearer ' + (localStorage.getItem('apiToken') || '')};
  let body = opts.body;
  if (body !== undefined && !(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(body);
  }
  const res = await fetch(path, {method: opts.method || (body !== undefined ? 'POST' : 'GET'), headers, body});
  if (res.status === 401) {
    showTokenBar('API 토큰이 없거나 틀립니다. .env의 API_TOKEN 값을 넣어 주세요.');
    throw new Error('인증 실패');
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(errorText(data) || `오류 ${res.status}`);
  return data;
}
function errorText(data) {
  const d = data && data.detail;
  if (!d) return '';
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map(e => String(e.msg || '').replace(/^Value error, /, '')).join(', ');
  return JSON.stringify(d);
}

// ---- 상단 메뉴, 토큰 입력 ----
const PAGES = [['index.html', '대시보드'], ['upload.html', 'CSV 올리기'], ['plan.html', '계획서'],
               ['chat.html', '분석 대화'], ['journal.html', '매매일지'], ['settings.html', '설정']];

function renderHeader() {
  const here = location.pathname.split('/').pop() || 'index.html';
  const el = document.createElement('header');
  el.className = 'top';
  el.innerHTML = `<div><a class="brand" href="index.html">ChartAnalyzerAI</a><nav aria-label="주 메뉴">${
    PAGES.map(([href, name]) => `<a href="${href}"${href === here ? ' aria-current="page"' : ''}>${name}</a>`).join('')
  }</nav></div><span class="status" id="status">연결 중</span>`;
  document.body.prepend(el);
  if (!localStorage.getItem('apiToken')) showTokenBar('처음 한 번 API 토큰을 넣어 주세요. .env의 API_TOKEN 값입니다.');
}

function showTokenBar(message) {
  if (document.getElementById('tokenbar')) return;
  const bar = document.createElement('form');
  bar.id = 'tokenbar';
  bar.className = 'tokenbar';
  bar.innerHTML = `<span>${esc(message)}</span>
    <input type="password" placeholder="API_TOKEN" autocomplete="off" aria-label="API 토큰">
    <button class="primary">저장</button>`;
  bar.onsubmit = e => {
    e.preventDefault();
    localStorage.setItem('apiToken', bar.querySelector('input').value.trim());
    location.reload();
  };
  document.querySelector('header.top').after(bar);
}

// ---- 2초 폴링 (/api/updates) ----
const eventListeners = [];
let cursor = null;
let lastOk = 0;

function onEvents(fn) { eventListeners.push(fn); }

async function poll() {
  try {
    const r = await api('/api/updates' + (cursor === null ? '' : '?since=' + cursor));
    if (cursor !== null && r.events.length) eventListeners.forEach(fn => fn(r.events));
    cursor = r.cursor;
    lastOk = Date.now();
  } catch (e) {
    // 연결 상태 표시로 알림
  }
  setTimeout(poll, 2000);
}

function showStatus() {
  const el = document.getElementById('status');
  if (!el) return;
  if (!lastOk) el.textContent = '연결 중';
  else if (Date.now() - lastOk > 6000) el.textContent = '연결 끊김 · 서버가 켜져 있는지 확인하세요';
  else el.textContent = `연결됨 · ${Math.round((Date.now() - lastOk) / 1000)}초 전 갱신`;
}

function startPage() {
  renderHeader();
  poll();
  setInterval(showStatus, 1000);
}

// ---- 시각 (모두 한국시간) ----
const KST_OFFSET = 9 * 3600;
function pad(n) { return String(n).padStart(2, '0'); }
function kst(ts) { return new Date((ts + KST_OFFSET) * 1000); }
function fmtDate(ts) { const d = kst(ts); return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`; }
function fmtMD(ts) { const d = kst(ts); return `${pad(d.getUTCMonth() + 1)}/${pad(d.getUTCDate())}`; }
function fmtHM(ts) { const d = kst(ts); return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`; }
function fmtTime(ts) { return ts ? `${fmtMD(ts)} ${fmtHM(ts)}` : '—'; }
function todayKst() { return fmtDate(Date.now() / 1000); }
function nowTs() { return Math.floor(Date.now() / 1000); }

// 일·주·월봉 시각은 세션 시작이라 시장마다 다르다.
// CME는 전날 22~23시(UTC), 미니코스피는 전날 18시(한국시간, UTC 9시)라 다음 날이 그 봉의 날짜이고,
// 코인(UTC 0시)과 미국 주식(UTC 13~14시)은 그날이다.
function sessionDay(ts) {
  const h = new Date(ts * 1000).getUTCHours();
  const next = h >= 20 || (h >= 6 && h < 12);
  return new Date((ts + (next ? 86400 : 0)) * 1000);
}
function fmtBar(tf, ts) {
  if (!ts) return '—';
  if (tf === '60' || tf === '240') return fmtTime(ts);
  const d = sessionDay(ts);
  if (tf === '1M') {
    const m = new Date(d.getTime() + 10 * 86400000);
    return `${m.getUTCFullYear()}-${pad(m.getUTCMonth() + 1)}`;
  }
  const md = `${pad(d.getUTCMonth() + 1)}/${pad(d.getUTCDate())}`;
  return tf === '1W' ? `${md} 주` : md;
}

// datetime-local 값(한국시간) ↔ UNIX 초
function kstInputValue(ts) { const d = kst(ts); return d.toISOString().slice(0, 16); }
function kstInputTs(value) { return value ? Math.floor(Date.parse(value + ':00Z') / 1000) - KST_OFFSET : null; }

// ---- 숫자 ----
// 가격은 100 이상이면 소수 둘째 자리, 그 아래는 넷째 자리까지
function priceDigits(p) { return Math.abs(p) >= 100 ? 2 : 4; }
function roundP(p) { return Number(Number(p).toFixed(priceDigits(p))); }
function fmtP(p) { return p === null || p === undefined ? '—' : roundP(p).toLocaleString('en-US', {maximumFractionDigits: 4}); }
function signed(v, digits) {
  const s = Math.abs(v).toLocaleString('en-US', {minimumFractionDigits: digits, maximumFractionDigits: digits});
  return (v > 0 ? '+' : v < 0 ? '−' : '') + s;
}
function fmtR(r) { return r === null || r === undefined ? '—' : signed(r, 1) + 'R'; }
function fmtZone(lo, hi) { return lo === null || lo === undefined ? '—' : `${fmtP(lo)}–${fmtP(hi)}`; }

// ---- 종목 이름 (파일 이름의 '거래소_티커') ----
const NAMES = {
  NQ: '나스닥100', MNQ: '나스닥100 마이크로', ES: 'S&P500', MES: 'S&P500 마이크로',
  RTY: '러셀2000', M2K: '러셀2000 마이크로', YM: '다우', MYM: '다우 마이크로',
  GC: '금', MGC: '금 마이크로', SI: '은', CL: 'WTI 원유', MCL: 'WTI 원유 마이크로',
  ZN: '미국채 10년', ZB: '미국채 30년', ZF: '미국채 5년', MKI: '미니코스피200', K2I: '코스피200',
  BTCUSDT: '비트코인', BTCUSD: '비트코인',
};
function symGroup(sym) {
  const ex = sym.split('_')[0];
  if (ex === 'KRX') return '국내';
  if (/^(CME|COMEX|NYMEX|CBOT)/.test(ex)) return '미국 선물';
  if (/^(BINANCE|BYBIT|OKX|BITGET|COINBASE|BITSTAMP|KRAKEN|DERIBIT|UPBIT|BITHUMB)/.test(ex)) return '코인';
  return '미국 주식';
}
function symTicker(sym) { return sym.split('_').pop(); }
function symName(sym) {
  const t = symTicker(sym);
  let root = t.replace(/\.P$/, '');
  if (symGroup(sym) !== '미국 주식') root = root.replace(/\d+!?$/, '');
  const name = NAMES[root];
  return name ? `${name} ${t}` : t;
}
const GROUP_ORDER = ['국내', '미국 선물', '미국 주식', '코인'];

// ---- 계획서 ----
function chatTitle(sym) { return `${symName(sym)} ${fmtTime(nowTs())}`; }
function primaryScenario(plan) {
  const s = plan && plan.scenarios || [];
  return s.find(x => x.role === 'primary') || s[0] || null;
}
