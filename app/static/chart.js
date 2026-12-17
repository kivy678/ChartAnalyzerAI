// 계획서·분석 대화 화면의 차트: 봉, 이평선, 볼린저, 피보나치, 하모닉 PRZ, 계획 레벨, 작도
const LC = LightweightCharts;
const KIND_NAME = {hline: '수평선', trendline: '추세선', zone: '구간', wave_label: '파동 번호'};
const KIND_POINTS = {hline: 1, trendline: 2, zone: 2, wave_label: 1};

function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

function sma(bars, n) {
  const out = [];
  let sum = 0;
  for (let i = 0; i < bars.length; i++) {
    sum += bars[i].close;
    if (i >= n) sum -= bars[i - n].close;
    if (i >= n - 1) out.push({time: bars[i].time, value: sum / n});
  }
  return out;
}

function bollinger(bars, n = 20, k = 2) {
  const upper = [], lower = [];
  for (let i = n - 1; i < bars.length; i++) {
    const w = bars.slice(i - n + 1, i + 1).map(b => b.close);
    const m = w.reduce((a, b) => a + b, 0) / n;
    const sd = Math.sqrt(w.reduce((a, b) => a + (b - m) ** 2, 0) / n);
    upper.push({time: bars[i].time, value: m + k * sd});
    lower.push({time: bars[i].time, value: m - k * sd});
  }
  return {upper, lower};
}

// opts: uploadId, symbol, analysis, plan, planId, chatId, tools(작도 도구 표시), onDrawings(목록)
function makeChart(box, opts) {
  const toggles = [['ma', '이평선 20·60', true], ['bb', '볼린저', false], ['fib', '피보나치', true],
                   ['harmonic', '하모닉', true], ['plan', '계획 레벨', true], ['drawings', '작도', true]];
  const show = Object.fromEntries(toggles.map(([k, , on]) => [k, on]));
  let tf = '60';
  let tool = null;
  let pending = [];
  let drawings = [];
  const barCache = {};

  box.innerHTML = `
    <div class="chartbar">
      <span class="num small muted" data-ohlc></span>
      <div class="btns tight" role="group" aria-label="봉 주기">${
        TFS.map(t => `<button type="button" data-tf="${t}" aria-pressed="${t === tf}">${TF_SHORT[t]}</button>`).join('')}</div>
    </div>
    <div class="btns" role="group" aria-label="표시 항목">${
      toggles.map(([k, name, on]) => `<button type="button" data-toggle="${k}" aria-pressed="${on}">${name}</button>`).join('')}</div>
    ${opts.tools ? `
    <div class="btns" role="toolbar" aria-label="작도 도구">
      <button type="button" data-tool="" aria-pressed="true">선택</button>
      ${Object.entries(KIND_NAME).map(([k, n]) => `<button type="button" data-tool="${k}" aria-pressed="false">${n}</button>`).join('')}
      <input data-label placeholder="이름 (선택)" aria-label="작도 이름" style="width:160px">
    </div>
    <p class="small muted" data-hint>도구를 고르고 차트를 누르면 그립니다. 지우기와 채택은 아래 작도 표에서 합니다.</p>` : ''}
    <div class="chart"></div>
    <p class="small muted" data-note></p>`;

  const el = box.querySelector('.chart');
  const color = {bg: cssVar('--bg'), ink: cssVar('--ink'), ink2: cssVar('--ink2'), ink3: cssVar('--ink3'),
                 line: cssVar('--line'), line2: cssVar('--line2'), up: cssVar('--up'), down: cssVar('--down'),
                 warn: cssVar('--warn'), ma20: cssVar('--ma20'), ma60: cssVar('--ma60')};

  const timeLabel = t => (tf === '60' || tf === '240') ? fmtTime(t) : fmtBar(tf, t);
  const chart = LC.createChart(el, {
    autoSize: true,
    layout: {background: {color: color.bg}, textColor: color.ink2, fontFamily: getComputedStyle(document.body).fontFamily},
    grid: {vertLines: {color: color.line}, horzLines: {color: color.line}},
    rightPriceScale: {borderColor: color.line2},
    timeScale: {borderColor: color.line2, timeVisible: true,
                tickMarkFormatter: (t, type) => (tf === '60' || tf === '240')
                  ? (type >= 3 ? fmtHM(t) : fmtMD(t)) : fmtBar(tf, t)},
    localization: {timeFormatter: timeLabel, priceFormatter: fmtP},
    crosshair: {mode: LC.CrosshairMode.Normal},
  });
  const line = (c, extra = {}) => chart.addSeries(LC.LineSeries, Object.assign(
    {color: c, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false}, extra));
  const candle = chart.addSeries(LC.CandlestickSeries, {
    upColor: color.up, downColor: color.down, borderUpColor: color.up, borderDownColor: color.down,
    wickUpColor: color.up, wickDownColor: color.down});
  const ma20 = line(color.ma20), ma60 = line(color.ma60);
  const bbUp = line(color.ink3, {lineStyle: LC.LineStyle.Dashed}), bbLo = line(color.ink3, {lineStyle: LC.LineStyle.Dashed});
  const markers = LC.createSeriesMarkers(candle, []);
  let priceLines = [];
  let trendSeries = [];
  let bars = [];

  async function loadBars() {
    if (!barCache[tf]) barCache[tf] = await api(`/api/uploads/${opts.uploadId}/bars?timeframe=${tf}`);
    return barCache[tf];
  }

  function snap(t) {  // 작도 점 시각을 지금 주기의 봉 시각으로 맞춘다
    let lo = 0, hi = bars.length - 1, found = bars.length ? bars[0].time : t;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (bars[mid].time <= t) { found = bars[mid].time; lo = mid + 1; } else hi = mid - 1;
    }
    return found;
  }

  function addLine(price, title, c, style = LC.LineStyle.Solid) {
    if (price === null || price === undefined) return;
    priceLines.push(candle.createPriceLine({price, color: c, lineWidth: 1, lineStyle: style, axisLabelVisible: true, title}));
  }

  function drawOverlays() {
    priceLines.forEach(l => candle.removePriceLine(l));
    priceLines = [];
    trendSeries.forEach(s => chart.removeSeries(s));
    trendSeries = [];
    const a = opts.analysis && opts.analysis.timeframes[tf];
    ma20.setData(show.ma ? sma(bars, 20) : []);
    ma60.setData(show.ma ? sma(bars, 60) : []);
    const bb = show.bb ? bollinger(bars) : {upper: [], lower: []};
    bbUp.setData(bb.upper);
    bbLo.setData(bb.lower);
    if (show.fib && a && a.fibonacci) {
      Object.entries(a.fibonacci.retracements || {}).forEach(([k, p]) => addLine(p, `피보 ${k}`, color.ink3, LC.LineStyle.Dotted));
    }
    if (show.harmonic && a) {
      (a.harmonics || []).forEach(h => {
        addLine(h.prz[0], `PRZ ${h.pattern}`, color.warn, LC.LineStyle.Dashed);
        addLine(h.prz[1], `PRZ ${h.pattern}`, color.warn, LC.LineStyle.Dashed);
      });
    }
    const s = primaryScenario(opts.plan);
    if (show.plan && s) {
      const c = s.side === 'long' ? color.up : color.down;
      addLine(s.entry_low, '진입', c, LC.LineStyle.Dotted);
      addLine(s.entry_high, '진입', c, LC.LineStyle.Dotted);
      addLine(s.stop, '손절', color.warn);
      addLine(s.target1, '익절 1', color.ink2, LC.LineStyle.Dashed);
      addLine(s.target2, '익절 2', color.ink2, LC.LineStyle.Dashed);
    }
    const marks = [];
    if (show.drawings && bars.length) {
      drawings.forEach(d => {
        const c = d.state === 'suggested' ? color.warn : color.ink;
        const style = d.state === 'suggested' ? LC.LineStyle.Dashed : LC.LineStyle.Solid;
        const name = d.label || KIND_NAME[d.kind];
        if (d.kind === 'hline') addLine(d.points[0].price, name, c, style);
        else if (d.kind === 'zone') d.points.forEach(p => addLine(p.price, name, c, style));
        else if (d.kind === 'trendline') {
          const pts = d.points.map(p => ({time: snap(p.time), value: p.price})).sort((x, y) => x.time - y.time);
          if (pts[0].time === pts[1].time) return;
          const ts = line(c, {lineWidth: 2, lineStyle: style});
          ts.setData(pts);
          trendSeries.push(ts);
        } else if (d.kind === 'wave_label') {
          marks.push({time: snap(d.points[0].time), position: 'atPriceMiddle', price: d.points[0].price,
                      shape: 'circle', color: c, text: d.label});
        }
      });
    }
    markers.setMarkers(marks.sort((x, y) => x.time - y.time));
  }

  async function render() {
    const data = await loadBars();
    bars = data.bars.map(b => ({time: b.time, open: b.open, high: b.high, low: b.low, close: b.close}));
    candle.setData(bars);
    drawOverlays();
    box.querySelector('[data-note]').textContent = data.dropped_last
      ? '마지막 봉은 진행 중이던 봉이라 분석에는 쓰지 않았습니다.' : '';
    showOhlc(bars[bars.length - 1]);
  }

  function showOhlc(b) {
    box.querySelector('[data-ohlc]').textContent = b
      ? `${timeLabel(b.time)} · 시 ${fmtP(b.open)} · 고 ${fmtP(b.high)} · 저 ${fmtP(b.low)} · 종 ${fmtP(b.close)}` : '';
  }
  chart.subscribeCrosshairMove(p => showOhlc(p.seriesData && p.seriesData.get(candle) || bars[bars.length - 1]));

  async function reloadDrawings() {
    drawings = await api(`/api/drawings?symbol=${enc(opts.symbol)}`);
    if (opts.onDrawings) opts.onDrawings(drawings);
    drawOverlays();
  }

  function hint(text) { const h = box.querySelector('[data-hint]'); if (h) h.textContent = text; }

  chart.subscribeClick(async p => {
    if (!tool || !p.point || p.time === undefined) return;
    const price = candle.coordinateToPrice(p.point.y);
    if (price === null) return;
    pending.push({time: p.time, price: roundP(price)});
    if (pending.length < KIND_POINTS[tool]) { hint('두 번째 점을 누르세요.'); return; }
    const input = box.querySelector('[data-label]');
    let label = input.value.trim();
    if (!label && tool === 'wave_label') label = String(drawings.filter(d => d.kind === 'wave_label').length);
    const body = {symbol: opts.symbol, plan_id: opts.planId || null, chat_id: opts.chatId || null,
                  kind: tool, points: pending, label};
    pending = [];
    try {
      await api('/api/drawings', {body});
      input.value = '';
      hint(`${KIND_NAME[body.kind]}을 그렸습니다. 이어서 누르면 하나 더 그립니다.`);
      await reloadDrawings();
    } catch (e) {
      hint('작도 저장 실패: ' + e.message);
    }
  });

  box.addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    if (b.dataset.tf) {
      tf = b.dataset.tf;
      box.querySelectorAll('[data-tf]').forEach(x => x.setAttribute('aria-pressed', x === b));
      render().catch(err => hint(err.message));
    } else if (b.dataset.toggle) {
      show[b.dataset.toggle] = !show[b.dataset.toggle];
      b.setAttribute('aria-pressed', show[b.dataset.toggle]);
      drawOverlays();
    } else if (b.dataset.tool !== undefined) {
      tool = b.dataset.tool || null;
      pending = [];
      box.querySelectorAll('[data-tool]').forEach(x => x.setAttribute('aria-pressed', x === b));
      hint(tool ? `${KIND_NAME[tool]}: 차트에서 ${KIND_POINTS[tool] === 2 ? '두 점을' : '한 점을'} 누르세요.`
                : '도구를 고르고 차트를 누르면 그립니다. 지우기와 채택은 아래 작도 표에서 합니다.');
    }
  });

  render().then(reloadDrawings).catch(err => { box.querySelector('[data-note]').textContent = '차트를 불러오지 못했습니다: ' + err.message; });
  return {reloadDrawings};
}
