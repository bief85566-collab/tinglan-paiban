/* 听澜 · 经营看板（排得值不值）
   指标全部由后端 paiban.dashboard 算；这里只负责显示，以及“单价可调”时把 次数 × 单价 重新加一遍。
   页面只标“模拟数据”“金额为估算”“基础成本”“风险估算”；工资来源、文献、计算过程留在项目组内部资料（成本单价依据.md、表格、paiban.py），不在页面上展示。
   2026-11-27 改版：经营概况 → 顾客 / 人力 → 排班处理 → 成本估算（可折叠），成本参数放进“成本参数设置”折叠面板。 */
const MX = { data: null, params: null, open: {}, costOpen: true, setOpen: false };
const MX_KIND = { '法规': 'law', '文献': 'lit', '公开资料': 'pub', '假设': 'asm', '本项目设定': 'own', '待企业确认': 'ent' };
const MX_KIND_OVERRIDE = { cac_usd: '行业参考＋项目假设' }; // 只改页面标签，参数和公式不变
const MX_KIND_SHORT = { '法规': '法规参考', '文献': '文献', '公开资料': '公开资料', '假设': '项目假设', '本项目设定': '项目设定', '待企业确认': '待企业确认' };
const MX_EVENT_ORDER = ['shift', 'recall', 'move', 'rebook', 'carry', 'cancel'];
const MX_EVENT_SHORT = { shift: '改班', recall: '叫回', move: '换人', rebook: '本周内改约', carry: '顺延到以后', cancel: '顾客取消' };
const MX_REASON_ORDER = ['公众假期闭店', '工位不够', '人手不够', '员工请假', '关门前做不完', '临时新增预约', '工位不可用', '项目超时', '顾客迟到', '其他'];
const MX_HOW_ORDER = ['原时间排上', '换人，时间不变', '本周改到别的时间', '顺延到以后', '顾客取消', '还没处理完'];
/* 全页面统一配色：同一种数据只用一种颜色 */
const MX_COLOR = {
  base: '#00b894', risk: '#6a4ce2',                       // 基础成本 / 风险估算
  hours: '#257de0', service: '#f47230',                   // 排班工时 / 接预约时长
  rebook: '#f2a600', carry: '#ee7fac', move: '#008a17',   // 本周内改约 / 顺延 / 换人
  shift: '#5b6b7a', recall: '#3d4a57', cancel: '#ec4647', // 改班 / 叫回 / 取消
  kept: '#6aabf1', open: '#b8c0c8',                       // 原时间排上 / 还没处理完
};
const MX_HOW_COLOR = { '原时间排上': MX_COLOR.kept, '换人，时间不变': MX_COLOR.move, '本周改到别的时间': MX_COLOR.rebook, '顺延到以后': MX_COLOR.carry, '顾客取消': MX_COLOR.cancel, '还没处理完': MX_COLOR.open };
const MX_SCEN_LABEL = { low: '低流失', default: '默认流失', high: '高流失' };

const mxPct = (v, d = 0) => (v == null ? '—' : (v * 100).toFixed(d) + '%');
const mxNum = (v, d = 1) => (v == null ? '—' : (Math.round(v * 10 ** d) / 10 ** d).toLocaleString('en-US', { maximumFractionDigits: d }));
const mxMoney = (v) => 'S$' + Math.round(v).toLocaleString('en-US');
const mxMoney2 = (v) => 'S$' + (Math.round(v * 100) / 100).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function mxPrices(params) {
  const p = {}; params.forEach((x) => { p[x.key] = Number(x.value) || 0; });
  const val = (m) => (m.startsWith('1-') ? 1 - p[m.slice(2)] : p[m]);   // 1-refill：乘 (1 − 时段补位率)
  const out = {};
  MX.data.events.forEach((ev) => {
    const terms = ev.terms.map((t) => {
      let v = t.coef; t.mul.forEach((m) => { v *= val(m); }); t.div.forEach((d) => { v /= (p[d] || 1); });
      return { label: t.label, layer: t.layer, value: v };
    });
    const base = terms.filter((t) => t.layer === 'base').reduce((s, t) => s + t.value, 0);
    const risk = terms.filter((t) => t.layer === 'risk').reduce((s, t) => s + t.value, 0);
    out[ev.key] = { name: ev.name, weight: ev.weight, terms, base, risk, total: base + risk };
  });
  return out;
}
/* 次数 × 单价：基础成本、风险估算、合计 */
function mxCost(counts, prices) {
  const base = MX_EVENT_ORDER.reduce((s, k) => s + (counts[k] || 0) * (prices[k] ? prices[k].base : 0), 0);
  const risk = MX_EVENT_ORDER.reduce((s, k) => s + (counts[k] || 0) * (prices[k] ? prices[k].risk : 0), 0);
  return { base, risk, amount: base + risk };
}
function mxAmount(counts, prices) { return mxCost(counts, prices).amount; }
/* 某个风险情景：只换三个流失概率，其余参数用页面上现在的值 */
function mxScenarioParams(key, from) {
  const sc = MX.data.scenarios[key] || {};
  return (from || MX.params).map((x) => (x.key in sc && x.key !== 'name' ? { ...x, value: sc[x.key] } : x));
}
function mxScenarioNow() {
  const now = {}; MX.params.forEach((x) => { now[x.key] = Number(x.value); });
  return Object.keys(MX.data.scenarios).find((k) => ['churn_rebook', 'churn_carry', 'churn_cancel'].every((x) => now[x] === MX.data.scenarios[k][x])) || '';
}
function mxRecallPending() { return !Number((MX.params.find((x) => x.key === 'recall_days') || {}).value); }
function mxWeek() {
  const ws = MX.data.weeks;
  return ws.find((w) => w.week === S.week) || ws[ws.length - 1];
}
function mxRerender() { const y = window.scrollY; renderMetrics(); window.scrollTo(0, y); }

async function renderMetrics() {
  $('#pageTitle').textContent = '经营看板';
  $('#statusBadge').textContent = '模拟数据'; $('#statusBadge').className = 'status draft';
  const root = $('#viewRoot');
  if (!isMgr()) { root.innerHTML = '<section class="card"><div class="empty" style="padding:40px">经营看板只有店长能看。</div></section>'; return; }
  if (!MX.data || MX.data.store !== S.base) {
    root.innerHTML = '<section class="card"><div class="empty" style="padding:40px">正在计算指标…</div></section>';
    try { MX.data = (await api('/api/metrics?store=' + encodeURIComponent(S.base))).data; } catch (e) {
      root.innerHTML = `<section class="card"><div class="empty" style="padding:40px">读不到指标：${esc(e.message)}</div></section>`; return;
    }
    MX.params = MX.data.params.map((x) => ({ ...x }));
  }
  if (S.view !== 'metrics') return;
  const D = MX.data;
  if (!D.weeks.length) { root.innerHTML = `<section class="card"><div class="empty" style="padding:40px">${esc(S.base)} 还没有排过班的周，排完再来看。</div></section>`; return; }
  const w = mxWeek();
  const picked = w.week === S.week;
  const prices = mxPrices(MX.params);
  const cost = mxCost(w.cost.counts, prices);
  const scNow = mxScenarioNow();
  const changed = MX.params.some((x, i) => Number(x.value) !== Number(D.params[i].value));
  root.innerHTML = `
  <div class="mx">
    <div class="mx-banner"><span class="mx-chip">模拟数据</span><span class="mx-chip est">金额为估算</span>
      <span class="mx-banner-txt">${picked ? '' : `所选的周（${esc(S.week.slice(5))}）还没排班，显示最近一周。`}<b>${esc(w.days[0].slice(5))} 至 ${esc(w.days[1].slice(5))}</b> · ${esc(w.status)}</span></div>
    ${mxOverview(w, cost, scNow)}
    ${mxOptimize(w, cost)}
    <div class="mx-two">
      ${mxCustomer(w, D.weeks)}
      ${mxLabor(w)}
    </div>
    ${mxHandling(w)}
    ${mxCostSection(w, prices, cost, scNow)}
    ${mxSettings(changed)}
  </div>`;
  mxBind();
  mxTips();
}

function mxKindTag(key, kind) {
  const label = MX_KIND_OVERRIDE[key] || MX_KIND_SHORT[kind] || kind;
  const cls = MX_KIND_OVERRIDE[key] ? 'asm' : (MX_KIND[kind] || '');
  return `<span class="mx-kind ${cls}">${esc(label)}</span>`;
}
const mxPP = (a, b) => { const d = (b - a) * 100; return Math.abs(d) < 0.05 ? '持平' : `${d > 0 ? '增加' : '下降'} ${mxNum(Math.abs(d), 1)} 个百分点`; };

/* ---------- 1. 经营概况 ---------- */
function mxOverview(w, cost, scNow) {
  const k = w.cost, c = w.customer;
  const n = k.counts;
  const changes = (n.rebook || 0) + (n.carry || 0) + (n.move || 0) + (n.shift || 0) + (n.recall || 0);
  const share = cost.amount ? cost.base / cost.amount : 0;
  const prev = MX.data.weeks[MX.data.weeks.indexOf(w) - 1];
  const delta = prev ? c.satisfy - prev.customer.satisfy : null;
  const chip = (key, label, v) => `<span class="mx-ev"><i style="background:${MX_COLOR[key]}"></i>${label} <b>${v}</b></span>`;
  return `<section class="mx-kpis">
    <div class="card mx-kpi">
      <div class="mx-k">受影响预约</div>
      <div class="mx-kpi-big">${w.beforeAfter.before}<span class="mx-arrow">→</span><span class="${w.beforeAfter.after ? 'warn' : 'ok'}">${w.beforeAfter.after}</span></div>
      <div class="mx-s">处理前（缺口 + 临时变动波及）→ 处理后还没解决</div>
    </div>
    <div class="card mx-kpi">
      <div class="mx-k">顾客满足率</div>
      <div class="mx-kpi-big">${mxPct(c.satisfy, 1)}</div>
      <div class="mx-s">${c.atOrig} / ${c.total} 张按原预约时间排上${delta == null ? '' : `；比上周 ${delta >= 0 ? '+' : '−'}${mxNum(Math.abs(delta) * 100, 1)} 个百分点`}</div>
    </div>
    <div class="card mx-kpi">
      <div class="mx-k">排班变动</div>
      <div class="mx-kpi-big">${changes}<small> 次</small></div>
      <div class="mx-evs">${chip('rebook', '改约', n.rebook)}${chip('carry', '顺延', n.carry)}${chip('move', '换人', n.move)}${chip('shift', '改班', n.shift)}${chip('recall', '叫回', n.recall)}</div>
    </div>
    <div class="card mx-kpi mx-kpi-money">
      <div class="mx-k">估算经济影响 <span class="mx-tag">${scNow ? MX_SCEN_LABEL[scNow] + '情景' : '自定义参数'}</span></div>
      <div class="mx-kpi-big">${mxMoney(cost.amount)}</div>
      <div class="mx-stack mx-hit" data-tip="基础成本 ${mxMoney(cost.base)} + 风险估算 ${mxMoney(cost.risk)}"><i style="width:${share * 100}%;background:${MX_COLOR.base}"></i><i style="width:${(1 - share) * 100}%;background:${MX_COLOR.risk}"></i></div>
      <div class="mx-legend sm"><span><i style="background:${MX_COLOR.base}"></i>基础成本 ${mxMoney(cost.base)}</span><span><i style="background:${MX_COLOR.risk}"></i>风险估算 ${mxMoney(cost.risk)}</span></div>
      <div class="mx-weight">排班优化权重分数 <b>${mxNum(k.weighted, 0)}</b>：排班程序选方案用的分数，不是金额</div>
    </div>
  </section>`;
}

/* ---------- AI 排班模拟优化效果：初始排班草稿 vs AI 优化后 ----------
   初始排班草稿 = 程序第一次按预约表自动排出的结果（BASE），不是门店真实人工排班；没有真实人工排班数据，不算节省金额和 ROI。
   摘要三句话全部由本页数据按固定规则拼出来，不调用大模型。 */
function mxOptimize(w, cost) {
  const b = w.baseline, c = w.customer, l = w.labor, n = w.cost.counts;
  if (!b) return '';
  const changes = (n.rebook || 0) + (n.carry || 0) + (n.move || 0) + (n.shift || 0) + (n.recall || 0);
  const pct = (x, t) => (t ? mxPct(x / t, 1) : '—');
  const dir = (better) => (better == null ? '' : better ? '<span class="mx-up">改善</span>' : '<span class="mx-dn">下降</span>');
  const rows = [
    ['未解决预约', `${b.open} 张`, `${c.open} 张`, c.open < b.open ? true : c.open > b.open ? false : null, '初始草稿排不上的单；AI 优化后还没处理完的单'],
    ['本周排上率（不论时间）', `${pct(b.booked, b.total)}（${b.booked}/${b.total}）`, `${pct(c.booked, c.total)}（${c.booked}/${c.total}）<small class="mx-pp">${mxPP(b.booked / b.total, c.booked / c.total)}</small>`, c.booked / c.total > b.booked / b.total ? true : c.booked / c.total < b.booked / b.total ? false : null, '本周有时间、有人接待的预约占比'],
    ['原时间满足率', `${pct(b.atOrig, b.total)}（${b.atOrig}/${b.total}）`, `${pct(c.atOrig, c.total)}（${c.atOrig}/${c.total}）<small class="mx-pp">${mxPP(b.atOrig / b.total, c.atOrig / c.total)}</small>`, c.atOrig > b.atOrig ? true : c.atOrig < b.atOrig ? false : null, '按顾客原来约的时间排上的占比；改约会让它下降'],
    ['最终已分配预约时间率（含顺延）', `${pct(b.booked, b.total)}`, `${pct(c.arranged, c.total)}`, c.arranged > b.booked ? true : null, '已经分配到具体预约时间的占比（本周排上 + 已顺延到以后几周的新时间）；只表示时间已定，不代表服务已完成'],
    ['排班变动次数', '0 次（基准）', `${changes} 次`, null, `改约 ${n.rebook} · 顺延 ${n.carry} · 换人 ${n.move} · 改班 ${n.shift} · 叫回 ${n.recall}`],
    ['工时利用率（接预约岗位）', mxPct(b.util), mxPct(l.util), l.util > b.util ? true : l.util < b.util ? false : null, '接预约时长 ÷ 排班工时；是资源利用改善，不等于现金节省'],
    ['排班变动估算成本', '不适用（未处理缺口，未估算）', `${mxMoney(cost.amount)}（基础 ${mxMoney(cost.base)} + 风险 ${mxMoney(cost.risk)}）`, null, '处理排班问题产生的预期经济影响（估算）。初始草稿没有处理缺口，所以没有对应金额；两栏不能相减，不代表节省或增加成本'],
  ];
  const lines = mxSummary(w, cost);
  return `<section class="card mx-sec mx-opt">
    <div class="mx-sec-h"><h3>AI 排班模拟优化效果</h3><span class="mx-chip">模拟数据</span><span class="mx-s">初始排班草稿 vs AI 优化后 · 同一周 ${esc(w.days[0].slice(5))} 至 ${esc(w.days[1].slice(5))}</span></div>
    <div class="mx-scope">
      <div><b>初始排班草稿</b><span>统计时点：程序第一次按预约表自动排班时。数据范围：本周 ${b.total} 张预约、当时的员工排班和请假。<br>当时有 <b>${b.gapsAtStart} 张</b>预约没排上；之后发生的临时变动（如员工请假）还没有出现。</span></div>
      <div><b>AI 优化后</b><span>统计时点：目前已发布的最新版本。数据范围：同样 ${b.total} 张预约，但已包含之后新增的临时变动。<br>临时变动又影响了 <b>${b.laterEvents} 张</b>预约，累计 <b>${w.beforeAfter.before} 张</b>受影响预约，都在这一版里处理。</span></div>
      <div class="mx-scope-note">两种方案面对的约束条件不完全相同：AI 优化后要多处理 ${b.laterEvents} 张临时变动波及的预约。下表只对照两个时点的结果，不是同条件下的优劣比较。</div>
    </div>
    <div class="mx-sum">${lines.map(([t, x]) => `<div><b>${t}</b><span>${x}</span></div>`).join('')}</div>
    <div class="mx-otable" role="table">
      <div class="mx-orow head" role="row"><div>指标</div><div>初始排班草稿</div><div>AI 优化后</div><div></div></div>
      ${rows.map(([k, x, y, better, tip]) => `<div class="mx-orow mx-hit" role="row" data-tip="${esc(tip)}"><div>${k}</div><div>${x}</div><div><b>${y}</b></div><div>${dir(better)}</div></div>`).join('')}
    </div>
    <div class="mx-s mx-gap">“初始排班草稿”是程序第一次按预约表自动排出的结果，不是门店真实的人工排班。</div>
    <div class="mx-s mx-gap"><b>关于 ${mxMoney(cost.amount)}：</b>这是为处理排班问题（改约、顺延、换人、改班、叫回）产生的预期经济影响，是估算值。它不能和初始草稿那一栏比较，不代表 AI 方案节省或增加了成本。目前没有门店真实的人工排班对照数据，不能计算真实节省金额和投资回报率；取得真实对照数据后再加入。</div>
  </section>`;
}
/* 本周摘要：按固定规则从本页数据生成 */
function mxSummary(w, cost) {
  const c = w.customer, n = w.cost.counts, ba = w.beforeAfter;
  const done = ba.before - ba.after;
  const s1 = ba.before ? `${w.baseline && w.baseline.laterEvents ? `初始草稿 ${w.baseline.gapsAtStart} 张未安排，之后临时变动又影响 ${w.baseline.laterEvents} 张，累计 ` : ''}${ba.before} 张受影响预约，已处理 ${done} 张，${ba.after ? `还有 ${ba.after} 张未解决。` : '目前没有未解决预约。'}` : '这周没有受影响的预约。';
  const b = w.baseline;
  const moved = n.rebook + n.carry;
  const detail = `本周内改约 ${n.rebook} 张，顺延 ${n.carry} 张${n.cancel ? `，取消 ${n.cancel} 张` : ''}`;
  let s2;
  if (!b || !b.total) s2 = `原预约时间满足率 ${mxPct(c.satisfy, 1)}；${detail}。`;
  else {
    const b0 = b.booked / b.total, b1 = c.booked / c.total, o0 = b.atOrig / b.total, o1 = c.atOrig / c.total;
    const head = `本周排上率 ${mxPct(b0, 1)} → ${mxPct(b1, 1)}（${mxPP(b0, b1)}），原时间满足率 ${mxPct(o0, 1)} → ${mxPct(o1, 1)}（${mxPP(o0, o1)}）。`;
    if (!moved && Math.abs(b1 - b0) < 0.0005) s2 = `${head}和初始草稿一样，没有顾客需要改变原预约时间。`;
    else if (b1 > b0 && o1 < o0) s2 = `${head}更多预约获得了安排，但有 ${moved} 位顾客需要改变原预约时间（${detail}）。`;
    else s2 = `${head}${moved ? `有 ${moved} 位顾客需要改变原预约时间（${detail}）。` : '没有顾客需要改变原预约时间。'}`;
  }
  const riskShare = cost.amount ? cost.risk / cost.amount : 0;
  const s3 = cost.amount ? `处理这些排班问题的预期经济影响估算 ${mxMoney(cost.amount)}（基础 ${mxMoney(cost.base)} + 风险 ${mxMoney(cost.risk)}），不是节省金额。${riskShare > 0.5 ? '风险估算占比较高，主要取决于顾客流失和时段补位的假设，建议优先向门店收集这两类数据。' : '主要是员工和客服的时间成本。'}` : '这周没有排班变动，估算成本为 S$0。';
  return [['预约处理', s1], ['安排与改时', s2], ['经营影响', s3]];
}

/* ---------- 2. 顾客经营情况 ---------- */
function mxStat(label, v, sub, tip) {
  return `<div class="mx-stat ${tip ? 'mx-hit' : ''}" ${tip ? `data-tip="${esc(tip)}"` : ''}><div class="mx-stat-v">${v}</div><div class="mx-stat-l">${label}${tip ? ' <span class="mx-q" aria-label="说明">?</span>' : ''}</div>${sub ? `<div class="mx-s">${sub}</div>` : ''}</div>`;
}
function mxCustomer(w, weeks) {
  const c = w.customer, k = w.cost;
  return `<section class="card mx-sec">
    <div class="mx-sec-h"><h3>顾客经营情况</h3></div>
    <div class="mx-stats">
      ${mxStat('预约满足率', mxPct(c.satisfy, 1), `${c.atOrig} / ${c.total} 张`)}
      ${mxStat('本周内改约率', mxPct(c.rebookRate, 1), `${Math.round(c.rebookRate * c.total)} 张`)}
      ${mxStat('顺延率', mxPct(c.carryRate, 1), `${k.counts.carry} 张`)}
      ${mxStat('取消率', mxPct(c.cancelRate, 1), `${k.counts.cancel} 张`)}
      ${mxStat('平均改约次数', mxNum(c.avgTimes, 1), '每张被改动的单联系几次')}
      ${mxStat('上周顺延来的', `${c.carryInBooked} / ${c.carryIn}`, '已排上 / 共几张')}
    </div>
    <h4>受影响预约的处理方式</h4>
    ${mxHowStack(w.handling)}
    <h4>缺口原因</h4>
    ${mxBars(w.reasons, MX_REASON_ORDER)}
    <h4>每周预约满足率</h4>
    ${weeks.length >= 3 ? mxTrend(weeks) : mxCompare(weeks, w)}
  </section>`;
}
function mxHowStack(obj) {
  const keys = MX_HOW_ORDER.filter((x) => obj && obj[x]);
  if (!keys.length) return '<div class="mx-empty">这周没有缺口，也没有临时变动</div>';
  const total = keys.reduce((s, x) => s + obj[x], 0);
  return `<div class="mx-hstack">${keys.map((x) => `<div class="mx-hseg mx-hit" style="flex:${obj[x]};background:${MX_HOW_COLOR[x]}" data-tip="${esc(x)}：${obj[x]} 张（${mxPct(obj[x] / total)}）"><span>${obj[x]}</span></div>`).join('')}</div>
    <div class="mx-legend">${keys.map((x) => `<span><i style="background:${MX_HOW_COLOR[x]}"></i>${esc(x)} ${obj[x]} 张 · ${mxPct(obj[x] / total)}</span>`).join('')}</div>`;
}
/* 横条：一个系列，数量和占比直接标在条后面 */
function mxBars(obj, order) {
  const keys = Object.keys(obj || {}).sort((a, b) => ((order.indexOf(a) + 1) || 99) - ((order.indexOf(b) + 1) || 99));
  if (!keys.length) return '<div class="mx-empty">这周没有缺口，也没有临时变动</div>';
  const max = Math.max(...keys.map((x) => obj[x]));
  const total = keys.reduce((s, x) => s + obj[x], 0);
  return `<div class="mx-bars">${keys.map((x) => `<div class="mx-bar-row mx-hit" data-tip="${esc(x)}：${obj[x]} 张（${mxPct(obj[x] / total)}）">
    <div class="mx-bar-name">${esc(x)}</div><div class="mx-bar-track"><div class="mx-bar" style="width:${(obj[x] / max) * 100}%"></div></div><div class="mx-bar-val">${obj[x]} 张 · ${mxPct(obj[x] / total)}</div></div>`).join('')}</div>`;
}
/* 周数不够时，不画只有两个点的折线：改成逐周对比卡片 */
function mxCompare(weeks, cur) {
  return `<div class="mx-cmp">${weeks.map((x, i) => {
    const prev = weeks[i - 1];
    const d = prev ? x.customer.satisfy - prev.customer.satisfy : null;
    return `<div class="mx-cmp-card ${x === cur ? 'cur' : ''}"><div class="mx-k">${esc(x.days[0].slice(5))} 那周${x === cur ? ' · 正在看' : ''}</div><div class="mx-stat-v">${mxPct(x.customer.satisfy, 1)}</div><div class="mx-s">${x.customer.atOrig} / ${x.customer.total} 张${d == null ? '' : `；${d >= 0 ? '+' : '−'}${mxNum(Math.abs(d) * 100, 1)} 个百分点`}</div></div>`;
  }).join('')}</div><div class="mx-s mx-gap">目前只有 ${weeks.length} 周数据，先做逐周对比；满 3 周后显示趋势图。</div>`;
}
function mxTrend(weeks) {
  const W = 520, H = 190, L = 44, R = 20, T = 26, B = 30;
  const n = weeks.length;
  const x = (i) => L + i * (W - L - R) / (n - 1);
  const y = (v) => T + (1 - v) * (H - T - B);
  const grid = [0, 0.5, 1].map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="mx-grid"/><text x="${L - 8}" y="${y(v) + 4}" class="mx-axis" text-anchor="end">${v * 100}%</text>`).join('');
  const pts = weeks.map((w, i) => [x(i), y(w.customer.satisfy)]);
  const path = pts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ',' + p[1].toFixed(1)).join('');
  return `<svg class="mx-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="每周预约满足率">${grid}<path d="${path}" class="mx-line"/>${weeks.map((w, i) => `<g class="mx-hit" data-tip="${esc(w.days[0].slice(5))} 那周：${mxPct(w.customer.satisfy, 1)}（${w.customer.atOrig}/${w.customer.total}）"><rect x="${x(i) - 20}" y="${T}" width="40" height="${H - T - B}" fill="transparent"/><circle cx="${pts[i][0]}" cy="${pts[i][1]}" r="5" class="mx-dot"/><text x="${x(i)}" y="${H - 8}" text-anchor="middle" class="mx-axis">${esc(w.days[0].slice(5))}</text></g>`).join('')}</svg>`;
}

/* ---------- 3. 员工人力情况 ---------- */
function mxLabor(w) {
  const l = w.labor;
  const serve = l.staff.filter((x) => x.serves), other = l.staff.filter((x) => !x.serves);
  const max = Math.max(1, ...serve.map((x) => x.hours));
  return `<section class="card mx-sec">
    <div class="mx-sec-h"><h3>员工人力情况</h3></div>
    <div class="mx-stats four">
      ${mxStat('工时利用率', mxPct(l.util), `只算接预约岗位：${mxNum(l.service)} / ${mxNum(l.hours)} h`, '排的班里有多少时间真的在接预约（含准备时间）。越高说明排班越贴合预约量；只算听力师、验配师，是资源利用改善，不等于现金节省。')}
      ${mxStat('工时均衡度', mxPct(l.balance), `同岗位工作量是否平均（100% = 完全平均）。口径：每人排班工时 ÷ 可上班工时，再算 1 − 变异系数，按人数加权。${Object.entries(l.balanceByRole || {}).map(([r, v]) => `${r} ${mxPct(v)}`).join('、') || '每个岗位不到 2 人'}`, '同一岗位的人，工作量是否平均。先算每人“排班工时 ÷ 可上班工时”（已扣请假、假期），再看彼此差多少：100% = 完全平均，越高越平均。它不代表成本高低。')}
      ${mxStat('改班次数', String(l.shiftChanges), '同一天改了班次')}
      ${mxStat('叫回次数', String(l.recalls), '原来休息、被叫回')}
    </div>
    <h4>接预约岗位的工时</h4>
    <div class="mx-legend"><span><i style="background:${MX_COLOR.hours}"></i>排班工时</span><span><i style="background:${MX_COLOR.service}"></i>实际接预约服务时长（含准备时间）</span></div>
    <div class="mx-bars">${serve.map((x) => `<div class="mx-st-row mx-hit" data-tip="${esc(x.id)}（${esc(x.role)}）：排班 ${mxNum(x.hours)} h，接预约 ${mxNum(x.service)} h，利用率 ${mxPct(x.util)}">
      <div class="mx-bar-name">${esc(x.id)}<small>${esc(x.role)} · 利用率 ${mxPct(x.util)}</small></div>
      <div class="mx-st-bars"><div class="mx-st"><div class="mx-bar" style="width:${(x.hours / max) * 85}%;background:${MX_COLOR.hours}"></div><span>${mxNum(x.hours)} h</span></div>
      <div class="mx-st"><div class="mx-bar" style="width:${(x.service / max) * 85}%;background:${MX_COLOR.service}"></div><span>${mxNum(x.service)} h</span></div></div></div>`).join('')}</div>
    ${other.length ? `<div class="mx-other"><b>不接预约的岗位</b>（不计算利用率）：${other.map((x) => `${esc(x.id)} ${esc(x.role)} 排班 ${mxNum(x.hours)} h`).join('；')}</div>` : ''}
  </section>`;
}

/* ---------- 4. 排班处理情况 ---------- */
function mxHandling(w) {
  const n = w.cost.counts, g = w.manager;
  const rows = [['rebook', '本周内改约', n.rebook, '张'], ['carry', '顺延到以后', n.carry, '张'], ['move', '换人（时间不变）', n.move, '次'], ['shift', '改班', n.shift, '次'], ['recall', '叫回', n.recall, '次']];
  const max = Math.max(1, ...rows.map((r) => r[2]));
  return `<section class="card mx-sec">
    <div class="mx-sec-h"><h3>排班处理情况</h3><span class="mx-s">处理前 ${w.beforeAfter.before} 张受影响 → 处理后 ${w.beforeAfter.after} 张没解决</span></div>
    <div class="mx-handle">
      <div class="mx-bars">${rows.map(([key, label, v, u]) => `<div class="mx-bar-row mx-hit" data-tip="${label}：${v} ${u}">
        <div class="mx-bar-name">${label}</div><div class="mx-bar-track"><div class="mx-bar" style="width:${(v / max) * 100}%;background:${MX_COLOR[key]}"></div></div><div class="mx-bar-val">${v} ${u}</div></div>`).join('')}</div>
      <div class="mx-mgr">
        <div class="mx-k">店长确认</div>
        <div class="mx-mgr-row"><span>AI 建议采纳率</span><b>${mxPct(g.adoptRate)}</b></div>
        <div class="mx-mgr-row"><span>待拍板</span><b>${g.pending} 件</b></div>
        <div class="mx-mgr-row"><span>${g.gateLogged ? '店长已确认事项（系统记录）' : '估算需人工处理事项'}</span><b>${g.gateItems} 项</b></div>
        <div class="mx-s">${g.gateLogged ? `按网页操作记录统计，实际点击 ${g.gateClicks} 次（一键确认算 1 次）。` : `这周没有网页操作记录，按已拍板的 AI 建议 ${g.aiDecided} 件 + 客服记录 ${g.reviews} 件推算，是估算值，不是计时。`}${w.beforeAfter.before ? `共涉及 ${w.beforeAfter.before} 张预约。` : ''}</div>
      </div>
    </div>
  </section>`;
}

/* ---------- 5. 成本估算分析 ---------- */
function mxCostSection(w, prices, cost, scNow) {
  const n = w.cost.counts;
  return `<section class="card mx-sec mx-cost">
    <div class="mx-sec-h mx-fold" data-fold="cost" role="button" tabindex="0"><h3>成本估算分析</h3><span class="mx-s">基础成本 ${mxMoney(cost.base)} + 风险估算 ${mxMoney(cost.risk)} = ${mxMoney(cost.amount)}</span><span class="mx-chev">${MX.costOpen ? '收起 ▴' : '展开 ▾'}</span></div>
    ${MX.costOpen ? `
    <div class="mx-scen-bar">
      <span class="mx-k">风险情景</span>
      <div class="mx-seg">${['low', 'default', 'high'].map((key) => `<button class="${scNow === key ? 'on' : ''}" data-scen="${key}">${MX_SCEN_LABEL[key]}</button>`).join('')}</div>
      <span class="mx-s">${scNow ? '' : '当前是自定义参数。'}只换改约、顺延、取消后的流失概率（示例值）。${Number((MX.params.find((x) => x.key === 'refill') || {}).value) ? '' : '时段补位率暂无实际数据，暂按无法补位的保守情景估算。'}</span>
      <span class="grow"></span>
      <div class="mx-legend sm"><span><i style="background:${MX_COLOR.base}"></i>基础成本</span><span><i style="background:${MX_COLOR.risk}"></i>风险估算</span></div>
    </div>
    <div class="mx-cards">${MX_EVENT_ORDER.map((key) => mxPriceCard(key, prices[key], n[key] || 0)).join('')}</div>
    <div class="mx-s mx-gap">点卡片看成本构成。</div>
    <h4>敏感性：每个参数单独上下浮动 50%，这周的估算金额怎么变</h4>
    ${mxTornado(n)}` : ''}
  </section>`;
}
function mxPriceCard(key, p, n) {
  const open = !!MX.open[key];
  const tot = p.total || 1;
  const pending = key === 'recall' && mxRecallPending();
  const money = (v) => (v < 10 ? mxMoney2(v) : mxMoney(v));
  const part = (layer, label, sum) => {
    const ts = p.terms.filter((t) => t.layer === layer);
    return ts.length ? `<div class="mx-layer"><div class="mx-layer-h"><span><i style="background:${MX_COLOR[layer]}"></i>${label}</span><span>${money(sum)}</span></div>${ts.map((t) => `<div class="mx-term"><span>${esc(t.label)}</span><span>${money(t.value)}</span></div>`).join('')}</div>` : '';
  };
  return `<div class="mx-pcard ${open ? 'open' : ''} ${pending ? 'pending' : ''}" data-card="${key}" role="button" tabindex="0" aria-expanded="${open}">
    <div class="mx-pcard-h"><span>${MX_EVENT_SHORT[key]}</span><span class="mx-chev">${open ? '−' : '+'}</span></div>
    <div class="mx-pcard-v">${mxMoney2(p.total)}<small> / 次</small></div>
    <div class="mx-stack sm"><i style="width:${(p.base / tot) * 100}%;background:${MX_COLOR.base}"></i><i style="width:${(p.risk / tot) * 100}%;background:${MX_COLOR.risk}"></i></div>
    <div class="mx-pcard-s">基础 ${money(p.base)} · 风险 ${money(p.risk)}</div>
    ${pending ? '<div class="mx-flag"><b>已计入：</b>店长协调成本<br><b>额外出勤工资待确认，暂未计入</b></div>' : ''}
    <div class="mx-pcard-n">这周 ${n} 次 → ${mxMoney(n * p.total)}</div>
    ${open ? `<div class="mx-pcard-d">${part('base', '基础成本', p.base)}${part('risk', '风险估算', p.risk)}</div>` : ''}
  </div>`;
}
/* 龙卷风图：中线是当前金额，左边是参数降 50% 后的金额，右边是升 50% 后的金额 */
function mxTornado(counts) {
  const base = mxAmount(counts, mxPrices(MX.params));
  const rows = MX.params.map((p, i) => {
    const lo = MX.params.map((x, j) => (j === i ? { ...x, value: x.value * 0.5 } : x));
    const hi = MX.params.map((x, j) => (j === i ? { ...x, value: x.value * 1.5 } : x));
    return { name: p.name.replace(/（.*?）/g, ''), key: p.key, kind: p.kind, lo: mxAmount(counts, mxPrices(lo)), hi: mxAmount(counts, mxPrices(hi)) };
  }).map((r) => ({ ...r, swing: Math.abs(r.hi - r.lo) })).filter((r) => r.swing > 0.5).sort((a, b) => b.swing - a.swing).slice(0, 7);
  if (!rows.length) return '<div class="mx-empty">这周没有变动，估算金额是 S$0，调参数也不影响。</div>';
  const span = Math.max(...rows.map((r) => Math.max(Math.abs(r.lo - base), Math.abs(r.hi - base)))) || 1;
  const half = (v) => (Math.abs(v - base) / span) * 50;
  const bar = (v) => (v <= base ? `right:50%;width:${half(v)}%` : `left:50%;width:${half(v)}%`);
  return `<div class="mx-tor">
    <div class="mx-tor-row head"><div></div><div class="mx-tor-val l">降 50%</div><div class="mx-tor-center">当前 ${mxMoney(base)}</div><div class="mx-tor-val r">升 50%</div></div>
    ${rows.map((r, i) => `<div class="mx-tor-row mx-hit ${i < 3 ? 'top' : ''}" data-tip="${esc(r.name)}：降 50% → ${mxMoney(r.lo)}；升 50% → ${mxMoney(r.hi)}">
      <div class="mx-tor-name">${esc(r.name)}${mxKindTag(r.key, r.kind)}</div>
      <div class="mx-tor-val l">${mxMoney(r.lo)}</div>
      <div class="mx-tor-track"><div class="mx-tor-mid"></div><div class="mx-tor-bar ${r.lo <= base ? 'dn' : 'up'}" style="${bar(r.lo)}"></div><div class="mx-tor-bar ${r.hi >= base ? 'up' : 'dn'}" style="${bar(r.hi)}"></div></div>
      <div class="mx-tor-val r">${mxMoney(r.hi)}</div></div>`).join('')}
    <div class="mx-s mx-gap">按影响大小排序，列前 7 个。排在前面又标“项目假设”的，最值得请企业给真实数字。</div>
  </div>`;
}

/* ---------- 成本参数设置（折叠面板） ---------- */
function mxSettings(changed) {
  return `<section class="card mx-sec mx-set">
    <div class="mx-sec-h mx-fold" data-fold="set" role="button" tabindex="0"><h3>成本参数设置</h3><span class="mx-s">修改只影响看板估算，不修改班表、门店设置和排班优化权重${changed ? ' · <b>已修改</b>' : ''}</span><span class="mx-chev">${MX.setOpen ? '收起 ▴' : '展开 ▾'}</span></div>
    ${MX.setOpen ? `<div class="mx-set-tools"><span class="mx-s">改动只在这个页面上生效；刷新页面或点“恢复默认”回到默认值</span><button class="btn ghost sm" id="mxReset" ${changed ? '' : 'disabled'}>恢复默认</button></div>
    <div class="mx-ptable">${MX.params.map((x, i) => mxParamRow(x, i)).join('')}</div>` : ''}
  </section>`;
}
function mxParamRow(p, i) {
  const d = MX.data.params[i].value;
  const note = p.key === 'noshow_uplift' ? `增加 ${mxNum(p.value * 100, 1)} 个百分点（研究对象为复诊患者）`
    : p.key === 'recall_days' && !Number(p.value) ? '待企业确认，暂不计入（不代表实际为 0）'
      : p.key === 'slot_value' ? '收入估算，不是利润'
        : p.key === 'refill' && !Number(p.value) ? '暂无实际数据，暂按无法补位的保守情景估算'
        : p.key === 'ot_mult' ? '只适用于符合法定条件的员工'
          : p.key === 'ot_hours' ? '假设改班不增加合同工时'
            : p.key === 'coord_min' ? '按听力师时薪作代理值'
              : p.unit === '概率' ? mxNum(p.value * 100, 1) + '%' : '';
  return `<div class="mx-prow ${Number(p.value) !== Number(d) ? 'chg' : ''}">
    <div class="mx-pname">${esc(p.name)}</div>
    <div class="mx-pval"><input type="number" step="any" min="0" data-param="${i}" value="${p.value}" aria-label="${esc(p.name)}"><span>${esc(p.unit)}</span></div>
    <div class="mx-pnote">${note ? esc(note) : ''}${Number(p.value) !== Number(d) ? `<small>默认 ${d}</small>` : ''}</div>
    <div>${mxKindTag(p.key, p.kind)}</div></div>`;
}

/* ---------- 交互 ---------- */
function mxBind() {
  $$('#viewRoot [data-param]').forEach((el) => el.addEventListener('change', () => {
    const v = parseFloat(el.value);
    const pm = MX.params[+el.dataset.param];
    if (!Number.isFinite(v) || v < 0 || (pm.unit === '概率' && v > 1)) { el.value = pm.value; toast(pm.unit === '概率' ? '概率请填 0 到 1 之间的数，比如 0.05 = 5%' : '请填不小于 0 的数字', true); return; }
    pm.value = v;
    mxRerender();
  }));
  $$('#viewRoot [data-scen]').forEach((el) => el.addEventListener('click', () => { MX.params = mxScenarioParams(el.dataset.scen); mxRerender(); }));
  $$('#viewRoot [data-fold]').forEach((el) => {
    const t = () => { const k = el.dataset.fold === 'cost' ? 'costOpen' : 'setOpen'; MX[k] = !MX[k]; mxRerender(); };
    el.addEventListener('click', t);
    el.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); t(); } });
  });
  $$('#viewRoot [data-card]').forEach((el) => {
    const t = () => { MX.open[el.dataset.card] = !MX.open[el.dataset.card]; mxRerender(); };
    el.addEventListener('click', t);
    el.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); t(); } });
  });
  const rs = $('#mxReset'); if (rs) rs.addEventListener('click', () => { MX.params = MX.data.params.map((x) => ({ ...x })); mxRerender(); });
}
/* 悬停提示：所有带 data-tip 的元素共用一个浮层 */
function mxTips() {
  let tip = $('#mxTip');
  if (!tip) { tip = document.createElement('div'); tip.id = 'mxTip'; tip.className = 'mx-tip'; document.body.appendChild(tip); }
  tip.style.display = 'none';
  $$('#viewRoot .mx-hit').forEach((el) => {
    el.addEventListener('mousemove', (e) => { tip.textContent = el.dataset.tip; tip.style.display = 'block'; tip.style.left = Math.min(e.clientX + 14, window.innerWidth - tip.offsetWidth - 8) + 'px'; tip.style.top = (e.clientY + 14) + 'px'; el.classList.add('hover'); });
    el.addEventListener('mouseleave', () => { tip.style.display = 'none'; el.classList.remove('hover'); });
  });
}
