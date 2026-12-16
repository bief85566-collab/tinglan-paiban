/* 听澜 · 经营看板（排得值不值）
   指标全部由后端 paiban.dashboard 算；这里只负责显示，以及“单价可调”时把 次数 × 单价 重新加一遍。
   页面只标“模拟数据”“金额为估算”“基础成本”“风险估算”；工资来源、文献、计算过程留在项目组内部资料（成本单价依据.md、表格、paiban.py），不在页面上展示。
   2026-11-27 改版：经营概况 → 顾客 / 人力 → 排班处理 → 成本估算（可折叠），成本参数放进“成本参数设置”折叠面板。
   2026-11-28 改版（老师意见：分层展示、AI 优化效果是重点、要看得到计算过程）：
     拆成标签页，一页只讲一件事；每个数字外面写公式和结果，点开看代入的数字、自动核对和对应的预约编号。计算口径不变。 */
const MX = { data: null, params: null, open: {}, costOpen: true, setOpen: false, tab: 'overview', fSel: null, reg: {}, flowSel: null };
const MX_TABS = [['overview', '总览'], ['ai', 'AI 优化效果'], ['customer', '顾客'], ['labor', '人力'], ['cost', '成本']];   // 客户展示
const MX_TABS_IN = [['manager', '店长工作量'], ['settings', '参数设置']];                                                // 内部管理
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
const MX_FATE = [['原时间排上', '#257de0'], ['换人，时间不变', '#008a17'], ['本周改到别的时间', '#f2a600'], ['顺延到以后', '#ee7fac'],
  ['顾客主动取消', '#6a4ce2'], ['不接（顾客取消）', '#ec4647'], ['还没处理完', '#b8c0c8']];
const MX_SCEN_LABEL = { low: '低流失', default: '默认流失', high: '高流失' };

const MX_WD = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
const mxDate = (d) => (d ? `${d}（${MX_WD[new Date(d + 'T00:00:00').getDay()]}）` : '');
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
    <div class="mx-banner"><span class="mx-chip">模拟数据 · 非真实门店数据</span><span class="mx-chip est">金额为估算</span>
      <span class="mx-banner-txt">${picked ? '' : `所选的周（${esc(S.week)}）还没有排班数据，下面显示最近一周。`}统计周期：<b>${mxDate(w.days[0])} 至 ${mxDate(w.days[1])}</b>${w.updated ? ` · 数据更新：${esc(w.updated)}` : ''}${w.published ? '' : ' · 班表尚未正式发布，数据以当前方案计算'}</span></div>
    ${mxTabs(changed)}
    <div class="mx-page">${mxTabBody(w, D, prices, cost, scNow, changed)}</div>
  </div>`;
  mxFoldNotes(root);
  mxBind();
  mxTips();
}

/* 12-12：一个图下面最多留两行字，多出来的说明收进“点开看” */
const MX_NOTE_OPEN = new Set();
function mxFoldNotes(root) {
  const isNote = (el) => el.tagName === 'DIV' && el.matches('.mx-s,.mx-ck-line') && !el.matches('.mx-fsel *');
  const lines = (el) => Math.max(1, Math.ceil((el.textContent || '').trim().length / 70));
  const parents = new Set();
  root.querySelectorAll('div.mx-s,div.mx-ck-line').forEach((el) => {
    if (el.closest('.mx-sec-h,.mx-stat,.mx-cmp-card,.mx-pcard,.mx-kpi,.mx-ev,details.mx-more,.mx-orow,.mx-crow')) return;
    if (el.parentElement) parents.add(el.parentElement);
  });
  parents.forEach((par) => {
    const kids = [...par.children];
    let i = 0;
    while (i < kids.length) {
      if (!isNote(kids[i]) && !kids[i].matches('.mx-fsel')) { i++; continue; }
      let j = i; const run = [];
      while (j < kids.length && (isNote(kids[j]) || kids[j].matches('.mx-fsel'))) { run.push(kids[j]); j++; }
      let budget = 2; const hide = [];
      run.forEach((el) => {
        if (el.matches('.mx-fsel')) { budget -= 1; return; }           // 点图出来的结果一直显示
        const n = lines(el);
        if (budget >= n && !el.matches('.mx-ck-line')) budget -= n; else hide.push(el);
      });
      if (hide.length) {
        const key = (hide[0].textContent || '').slice(0, 24);
        const d = document.createElement('details');
        d.className = 'mx-more'; if (MX_NOTE_OPEN.has(key)) d.open = true;
        d.innerHTML = `<summary>${hide.some((e) => e.matches('.mx-ck-line')) ? '核对与说明' : '说明'} · 点开看</summary>`;
        run[run.length - 1].after(d); hide.forEach((e) => d.appendChild(e));
        d.addEventListener('toggle', () => { if (d.open) MX_NOTE_OPEN.add(key); else MX_NOTE_OPEN.delete(key); });
      }
      i = j;
    }
  });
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
      <div class="mx-k">原预约时间满足率</div>
      <div class="mx-kpi-big">${mxPct(c.satisfy, 1)}</div>
      <div class="mx-s">${c.atOrig} / ${c.total} 张按原预约时间排上${delta == null ? '' : `；比上周 ${delta >= 0 ? '+' : '−'}${mxNum(Math.abs(delta) * 100, 1)} 个百分点`}</div>
    </div>
    <div class="card mx-kpi">
      <div class="mx-k">排班变动</div>
      <div class="mx-kpi-big">${changes}<small> 次</small></div>
      <div class="mx-evs">${chip('rebook', '改约', n.rebook)}${chip('carry', '顺延', n.carry)}${chip('move', '换人', n.move)}${chip('shift', '改班', n.shift)}${chip('recall', '叫回', n.recall)}</div>
    </div>
    <div class="card mx-kpi mx-kpi-money">
      <div class="mx-k">预计经济影响 <span class="mx-tag">${scNow ? MX_SCEN_LABEL[scNow] + '情景' : '自定义参数'}</span></div>
      <div class="mx-kpi-big">${mxMoney(cost.amount)}</div>
      <div class="mx-stack mx-hit" data-tip="基础成本 ${mxMoney(cost.base)} + 风险估算 ${mxMoney(cost.risk)}"><i style="width:${share * 100}%;background:${MX_COLOR.base}"></i><i style="width:${(1 - share) * 100}%;background:${MX_COLOR.risk}"></i></div>
      <div class="mx-legend sm"><span><i style="background:${MX_COLOR.base}"></i>基础成本 ${mxMoney(cost.base)}</span><span><i style="background:${MX_COLOR.risk}"></i>风险估算 ${mxMoney(cost.risk)}</span></div>
      <div class="mx-weight">排班优化权重分数 <b>${mxNum(k.weighted, 0)}</b>：排班程序选方案用的分数，不是金额</div>
    </div>
  </section>`;
}

/* ---------- AI 排班模拟优化效果：AI 优化前（系统初排） vs AI 优化后 ----------
   AI 优化前（系统初排） = 程序第一次按预约表自动排出的结果（BASE），不是门店真实人工排班；没有真实人工排班数据，不算节省金额和 ROI。
   摘要三句话全部由本页数据按固定规则拼出来，不调用大模型。 */
function mxOptimize(w, cost) {
  const b = w.baseline, c = w.customer, l = w.labor, n = w.cost.counts;
  if (!b) return '';
  const changes = (n.rebook || 0) + (n.carry || 0) + (n.move || 0) + (n.shift || 0) + (n.recall || 0);
  const pct = (x, t) => (t ? mxPct(x / t, 1) : '—');
  const dir = (better) => (better == null ? '' : better ? '<span class="mx-up">改善</span>' : '<span class="mx-dn">下降</span>');
  const rows = [
    ['未解决预约', `${b.open} 张`, `${c.open} 张`, c.open < b.open ? true : c.open > b.open ? false : null, 'AI 优化前排不上的单；AI 优化后还没处理完的单'],
    ['本周排期率', `${pct(b.booked, b.total)}（${b.booked}/${b.total}）`, `${pct(c.booked, c.total)}（${c.booked}/${c.total}）<small class="mx-pp">${mxPP(b.booked / b.total, c.booked / c.total)}</small>`, c.booked / c.total > b.booked / b.total ? true : c.booked / c.total < b.booked / b.total ? false : null, '本周有时间、有人接待的预约占比'],
    ['原预约时间满足率', `${pct(b.atOrig, b.total)}（${b.atOrig}/${b.total}）`, `${pct(c.atOrig, c.total)}（${c.atOrig}/${c.total}）<small class="mx-pp">${mxPP(b.atOrig / b.total, c.atOrig / c.total)}</small>`, c.atOrig > b.atOrig ? true : c.atOrig < b.atOrig ? false : null, '按顾客原来约的时间排上的占比；改约会让它下降'],
    ['含顺延最终安排率', `${pct(b.booked, b.total)}`, `${pct(c.arranged, c.total)}`, c.arranged > b.booked ? true : null, '已经分配到具体预约时间的占比（本周排上 + 已顺延到以后几周的新时间）；只表示时间已定，不代表服务已完成'],
    ['排班变动次数', '0 次（基准）', `${changes} 次`, null, `改约 ${n.rebook} · 顺延 ${n.carry} · 换人 ${n.move} · 改班 ${n.shift} · 叫回 ${n.recall}`],
    ['工时利用率（接预约岗位）', mxPct(b.util), mxPct(l.util), l.util > b.util ? true : l.util < b.util ? false : null, '接预约时长 ÷ 排班工时；是资源利用改善，不等于现金节省'],
    ['预计经济影响', '不适用（未处理缺口，未估算）', `${mxMoney(cost.amount)}（基础 ${mxMoney(cost.base)} + 风险 ${mxMoney(cost.risk)}）`, null, '处理排班问题产生的预计经济影响（估算值）。AI 优化前没有处理缺口，所以没有对应金额；两栏不能相减，不代表节省或增加成本'],
  ];
  const lines = mxSummary(w, cost);
  return `<section class="card mx-sec mx-opt">
    <div class="mx-sec-h"><h3>AI 排班模拟优化效果</h3><span class="mx-chip">模拟数据</span><span class="mx-s">AI 优化前（系统初排） vs AI 优化后 · 同一周 ${mxDate(w.days[0])} 至 ${mxDate(w.days[1])}</span></div>
    <div class="mx-scope">
      <div><b>AI 优化前（系统初排）</b><span>统计时点：程序第一次按预约表自动排班时。数据范围：本周 ${b.total} 张预约、当时的员工排班和请假。<br>当时有 <b>${b.gapsAtStart} 张</b>预约没排上；之后发生的临时变动（如员工请假）还没有出现。</span></div>
      <div><b>AI 优化后</b><span>统计时点：目前已发布的最新版本。数据范围：同样 ${b.total} 张预约，但已包含之后新增的临时变动。<br>临时变动又影响了 <b>${b.laterEvents} 张</b>预约，累计 <b>${w.beforeAfter.before} 张</b>受影响预约，都在这一版里处理。</span></div>
      <div class="mx-scope-note">两种方案面对的约束条件不完全相同：AI 优化后要多处理 ${b.laterEvents} 张临时变动波及的预约。下表只对照两个时点的结果，不是同条件下的优劣比较。</div>
    </div>
    <div class="mx-sum">${lines.map(([t, x]) => `<div><b>${t}</b><span>${x}</span></div>`).join('')}</div>
    <div class="mx-otable" role="table">
      <div class="mx-orow head" role="row"><div>指标</div><div>AI 优化前（系统初排）</div><div>AI 优化后</div><div></div></div>
      ${rows.map(([k, x, y, better, tip]) => `<div class="mx-orow mx-hit" role="row" data-tip="${esc(tip)}"><div>${k}</div><div>${x}</div><div><b>${y}</b></div><div>${dir(better)}</div></div>`).join('')}
    </div>
    <div class="mx-s mx-gap">“AI 优化前（系统初排）”是程序第一次按预约表自动排出的结果，不是门店真实的人工排班。</div>
    <div class="mx-s mx-gap"><b>关于 ${mxMoney(cost.amount)}：</b>这是为处理排班问题（改约、顺延、换人、改班、叫回）产生的预计经济影响，是估算值。它不能和AI 优化前那一栏比较，不代表 AI 方案节省或增加了成本。目前没有门店真实的人工排班对照数据，不能计算真实节省金额和投资回报率；取得真实对照数据后再加入。</div>
  </section>`;
}
/* 本周摘要：按固定规则从本页数据生成 */
function mxSummary(w, cost) {
  const c = w.customer, n = w.cost.counts, ba = w.beforeAfter;
  const done = ba.before - ba.after;
  const s1 = ba.before ? `${w.baseline && w.baseline.laterEvents ? `AI 优化前 ${w.baseline.gapsAtStart} 张未安排，之后临时变动又影响 ${w.baseline.laterEvents} 张，累计 ` : ''}${ba.before} 张受影响预约，已处理 ${done} 张，${ba.after ? `还有 ${ba.after} 张未解决。` : '目前没有未解决预约。'}` : '这周没有受影响的预约。';
  const b = w.baseline;
  const moved = n.rebook + n.carry;
  const detail = `本周内改约 ${n.rebook} 张，顺延 ${n.carry} 张${n.cancel ? `，取消 ${n.cancel} 张` : ''}`;
  let s2;
  if (!b || !b.total) s2 = `原预约时间满足率 ${mxPct(c.satisfy, 1)}；${detail}。`;
  else {
    const b0 = b.booked / b.total, b1 = c.booked / c.total, o0 = b.atOrig / b.total, o1 = c.atOrig / c.total;
    const head = `本周排期率 ${mxPct(b0, 1)} → ${mxPct(b1, 1)}（${mxPP(b0, b1)}），原预约时间满足率 ${mxPct(o0, 1)} → ${mxPct(o1, 1)}（${mxPP(o0, o1)}）。`;
    if (!moved && Math.abs(b1 - b0) < 0.0005) s2 = `${head}和AI 优化前一样，没有顾客需要改变原预约时间。`;
    else if (b1 > b0 && o1 < o0) s2 = `${head}更多预约获得了安排，但有 ${moved} 位顾客需要改变原预约时间（${detail}）。`;
    else s2 = `${head}${moved ? `有 ${moved} 位顾客需要改变原预约时间（${detail}）。` : '没有顾客需要改变原预约时间。'}`;
  }
  const riskShare = cost.amount ? cost.risk / cost.amount : 0;
  const s3 = cost.amount ? `处理这些排班问题的预计经济影响 ${mxMoney2(cost.amount)}（基础 ${mxMoney2(cost.base)} + 风险 ${mxMoney2(cost.risk)}），不是实际节省金额。${riskShare > 0.5 ? '风险估算占比较高，主要取决于顾客流失和时段补位的假设，建议优先向门店收集这两类数据。' : '主要是员工和客服的时间成本。'}` : '这周没有排班变动，估算成本为 S$0。';
  return [['预约处理', s1], ['安排与改时', s2], ['经营影响', s3]];
}

/* ---------- 12-16 图表小件：环形图、进度圈、柱状图（自己画 SVG，不引图表库） ---------- */
function mxDonut(segs, center, sub, size = 160, thick = 6) {
  const items = segs.filter((x) => x.v > 0);
  const tot = items.reduce((t, x) => t + x.v, 0) || 1;
  let acc = 0;
  const arcs = items.map((x) => {
    const len = (x.v / tot) * 100, off = 25 - acc; acc += len;
    const gap = items.length > 1 ? 0.6 : 0;
    return `<circle cx="21" cy="21" r="15.9155" fill="none" stroke="${x.color}" stroke-width="${thick}" stroke-dasharray="${Math.max(0, len - gap)} ${100 - Math.max(0, len - gap)}" stroke-dashoffset="${off}"
      class="mx-hit mx-arc ${x.flow && MX.flowSel === x.flow ? 'sel' : ''}" ${x.flow ? `data-flow="${esc(x.flow)}"` : ''} data-tip="${esc(x.label)}：${x.v} 张（${mxPct(x.v / tot)}）"/>`;
  }).join('');
  return `<div class="mx-donut"><svg style="width:${size}px;height:${size}px;flex:none" viewBox="0 0 42 42" role="img" aria-label="${esc(sub || '')}"><circle cx="21" cy="21" r="15.9155" fill="none" stroke="#EEF1EF" stroke-width="${thick}"/>${arcs}
    <text x="21" y="${sub ? 20.5 : 23}" text-anchor="middle" class="mx-dn-c">${esc(center)}</text>${sub ? `<text x="21" y="26.5" text-anchor="middle" class="mx-dn-s">${esc(sub)}</text>` : ''}</svg>
    <ul class="mx-dlg">${items.map((x) => `<li${x.flow ? ` data-flow="${esc(x.flow)}" class="${MX.flowSel === x.flow ? 'sel' : ''}"` : ''}><i style="background:${x.color}"></i>${esc(x.label)}<b>${x.v} 张 · ${mxPct(x.v / tot)}</b></li>`).join('')}</ul></div>`;
}
function mxRing(label, v, sub, color) {
  const p = Math.max(0, Math.min(1, v || 0)) * 100;
  return `<div class="mx-ring"><svg width="76" height="76" viewBox="0 0 42 42" aria-hidden="true"><circle cx="21" cy="21" r="15.9155" fill="none" stroke="#EEF1EF" stroke-width="5"/>
    <circle cx="21" cy="21" r="15.9155" fill="none" stroke="${color}" stroke-width="5" stroke-linecap="round" stroke-dasharray="${p} ${100 - p}" stroke-dashoffset="25"/></svg>
    <span class="mx-ring-t"><span class="mx-ring-l">${label}</span><b>${mxPct(v, 1)}</b><small>${sub}</small></span></div>`;
}
function mxRings(c) {
  return `<div class="mx-rings">${mxRing('原预约时间满足率', c.atOrig / c.total, `${c.atOrig} / ${c.total} 张`, '#1F6F66')}${mxRing('本周排期率', c.booked / c.total, `${c.booked} / ${c.total} 张，含改到本周其他时间`, '#3E7BD6')}${mxRing('含顺延最终安排率', c.arranged / c.total, `${c.arranged} / ${c.total} 张`, '#E08AAE')}</div>`;
}
/* 每种处理一次多少钱：柱子分“基础 + 风险”两段，下面标这周几次 */
function mxPriceColumns(prices, n) {
  const W = 960, H = 280, L = 52, B = 56, T = 34;
  const ks = MX_EVENT_ORDER;
  const max = Math.max(10, ...ks.map((k) => prices[k].total));
  const step = Math.pow(10, Math.floor(Math.log10(max))) * (max / Math.pow(10, Math.floor(Math.log10(max))) > 5 ? 1 : 0.5);
  const top = Math.ceil(max / step) * step;
  const y = (v) => T + (1 - v / top) * (H - T - B);
  const cw = (W - L) / ks.length, bw = Math.min(72, cw * 0.46);
  const grid = Array.from({ length: Math.round(top / step) + 1 }, (_, i) => i * step).map((v) => `<line x1="${L}" x2="${W}" y1="${y(v)}" y2="${y(v)}" class="mx-grid"/><text x="${L - 8}" y="${y(v) + 4}" text-anchor="end" class="mx-axis">${v}</text>`).join('');
  const bars = ks.map((k, i) => {
    const p = prices[k], x = L + i * cw + (cw - bw) / 2, c = n[k] || 0;
    const pend = k === 'recall' && mxRecallPending();
    return `<g class="mx-hit" data-tip="${MX_EVENT_SHORT[k]}：每次 ${mxMoney2(p.total)} = 基础 ${mxMoney2(p.base)} + 风险 ${mxMoney2(p.risk)}${pend ? '（额外出勤工资待确认，暂未计入）' : ''}；这周 ${c} 次">
      <rect x="${x}" y="${y(p.base)}" width="${bw}" height="${y(0) - y(p.base)}" fill="${MX_COLOR.base}" rx="2"/>
      <rect x="${x}" y="${y(p.total)}" width="${bw}" height="${y(p.base) - y(p.total)}" fill="${MX_COLOR.risk}" rx="2"/>
      <text x="${x + bw / 2}" y="${y(p.total) - 8}" text-anchor="middle" class="mx-col-v">${mxMoney2(p.total)}</text>
      <text x="${x + bw / 2}" y="${H - 32}" text-anchor="middle" class="mx-col-n">${MX_EVENT_SHORT[k]}${pend ? ' *' : ''}</text>
      <text x="${x + bw / 2}" y="${H - 12}" text-anchor="middle" class="mx-col-c ${c ? 'on' : ''}">这周 ${c} 次</text></g>`;
  }).join('');
  return `<svg class="mx-svg mx-cols" viewBox="0 0 ${W} ${H}" role="img" aria-label="每种处理一次多少钱">${grid}${bars}</svg>
    <div class="mx-legend sm"><span><i style="background:${MX_COLOR.base}"></i>基础成本</span><span><i style="background:${MX_COLOR.risk}"></i>风险估算</span></div>`;
}

/* ---------- 2. 顾客经营情况 ---------- */
function mxStat(label, v, sub, tip) {
  return `<div class="mx-stat ${tip ? 'mx-hit' : ''}" ${tip ? `data-tip="${esc(tip)}"` : ''}><div class="mx-stat-v">${v}</div><div class="mx-stat-l">${label}${tip ? ' <span class="mx-q" aria-label="说明">?</span>' : ''}</div>${sub ? `<div class="mx-s">${sub}</div>` : ''}</div>`;
}
function mxCustomer(w, weeks) {
  const c = w.customer, k = w.cost;
  return `<section class="card mx-sec">
    <div class="mx-sec-h"><h3>顾客经营情况</h3></div>
    <div class="mx-stats nine">
      ${mxStat('原预约时间满足率', mxPct(c.satisfy, 1), `${c.atOrig} / ${c.total} 张，按顾客原来约的时间`)}
      ${mxStat('本周排期率', mxR(c.booked, c.total), `${c.booked} / ${c.total} 张，含改到本周其他时间`)}
      ${mxStat('含顺延最终安排率', mxR(c.arranged, c.total), `${c.arranged} / ${c.total} 张，再加顺延到以后的`)}
      ${mxStat('本周内改约率', mxPct(c.rebookRate, 1), `${Math.round(c.rebookRate * c.total)} 张`)}
      ${mxStat('顺延率', mxPct(c.carryRate, 1), `${k.counts.carry} 张`)}
      ${mxStat('取消率', mxPct(c.cancelRate, 1), `${k.counts.cancel} 张`)}
      ${mxStat('平均改约次数', mxNum(c.avgTimes, 1), '每张被改动的单联系几次')}
      ${mxStat('上周顺延来的', `${c.carryInBooked} / ${c.carryIn}`, '已排上 / 共几张')}
      ${mxStat('空出时段补位率', c.freed ? mxPct(c.refillRate, 0) : '—',
        c.freed ? `${c.refilled} / ${c.freed} 个时段补上了` : '本周没有顾客取消已排好的预约',
        '顾客取消已排好的预约后，空出的时段有没有让候补或缺口顾客补进来。顾客主动取消不算排班变动成本。成本估算里的“时段补位率”仍按 0（保守情景）算，攒够实际数据后可以改用这个数。')}
    </div>
    <div class="mx-pair">
      <div class="mx-panel"><h4>受影响预约的处理方式</h4>${mxHowDonut(w.handling)}</div>
      <div class="mx-panel"><h4>AI 优化前没排上的原因</h4>${mxReasonDonut(w.reasons)}</div>
    </div>
    ${weeks.length >= 3 ? `<h4>每周原预约时间满足率</h4>${mxTrend(weeks)}` : ''}
  </section>`;
}
function mxHowDonut(obj) {
  const keys = MX_HOW_ORDER.filter((x) => obj && obj[x]);
  if (!keys.length) return '<div class="mx-empty">这周没有缺口，也没有临时变动</div>';
  const tot = keys.reduce((t, x) => t + obj[x], 0);
  return mxDonut(keys.map((x) => ({ label: x, v: obj[x], color: MX_HOW_COLOR[x] })), `${tot} 张`, '', 150, 7);
}
function mxReasonDonut(obj) {
  const keys = Object.keys(obj || {}).sort((a, b) => ((MX_REASON_ORDER.indexOf(a) + 1) || 99) - ((MX_REASON_ORDER.indexOf(b) + 1) || 99));
  if (!keys.length) return '<div class="mx-empty">这周没有缺口，也没有临时变动</div>';
  const pal = ['#1F6F66', '#E0A93B', '#3E7BD6', '#E08AAE', '#6C5CE0', '#98A2A8'];
  const tot = keys.reduce((t, x) => t + obj[x], 0);
  return mxDonut(keys.map((x, i) => ({ label: x, v: obj[x], color: pal[i % pal.length] })), `${tot} 张`, '', 150, 7);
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
    return `<div class="mx-cmp-card ${x === cur ? 'cur' : ''}"><div class="mx-k">${mxDate(x.days[0])} 那周${x === cur ? ' · 正在看' : ''}</div><div class="mx-stat-v">${mxPct(x.customer.satisfy, 1)}</div><div class="mx-s">${x.customer.atOrig} / ${x.customer.total} 张${d == null ? '' : `；${d >= 0 ? '+' : '−'}${mxNum(Math.abs(d) * 100, 1)} 个百分点`}</div></div>`;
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
  return `<svg class="mx-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="每周原预约时间满足率">${grid}<path d="${path}" class="mx-line"/>${weeks.map((w, i) => `<g class="mx-hit" data-tip="${mxDate(w.days[0])} 那周：${mxPct(w.customer.satisfy, 1)}（${w.customer.atOrig}/${w.customer.total}）"><rect x="${x(i) - 20}" y="${T}" width="40" height="${H - T - B}" fill="transparent"/><circle cx="${pts[i][0]}" cy="${pts[i][1]}" r="5" class="mx-dot"/><text x="${x(i)}" y="${H - 8}" text-anchor="middle" class="mx-axis">${esc(w.days[0].slice(5))}</text></g>`).join('')}</svg>`;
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
    <div class="mx-sec-h mx-fold" data-fold="cost" role="button" tabindex="0"><h3>预计经济影响</h3><span class="mx-s">${mxMoney2(cost.amount)}（估算值）</span><span class="mx-chev">${MX.costOpen ? '收起 ▴' : '展开 ▾'}</span></div>
    ${MX.costOpen ? `
    <div class="mx-scen-bar">
      <span class="mx-k">风险情景</span>
      <div class="mx-seg">${['low', 'default', 'high'].map((key) => `<button class="${scNow === key ? 'on' : ''}" data-scen="${key}">${MX_SCEN_LABEL[key]}</button>`).join('')}</div>
    </div>
    <div class="mx-formula-row">
      <div class="mx-formula">${(() => { const ks = MX_EVENT_ORDER.filter((k) => n[k]); const zs = MX_EVENT_ORDER.filter((k) => !n[k]);
        return `${ks.map((k) => `${MX_EVENT_SHORT[k]} <b>${n[k]}</b> 次 × ${mxMoney2(prices[k].total)}`).join(' + ') || '这周没有变动'}${zs.length ? `<span class="mx-fz">（${zs.map((k) => MX_EVENT_SHORT[k]).join('、')} 这周 0 次）</span>` : ''}
        <div class="mx-formula-eq">= 基础 ${mxMoney2(cost.base)} + 风险 ${mxMoney2(cost.risk)} = <b>${mxMoney2(cost.amount)}</b></div>`; })()}</div>
      <div class="mx-notecard"><b>怎么算的</b><span><i style="background:${MX_COLOR.base}"></i>基础成本：员工和客服处理变动花的工时。</span><span><i style="background:${MX_COLOR.risk}"></i>风险估算：顾客改期后爽约、流失的损失，随上面的情景变。</span><span>是估算值，不是实际节省金额。</span></div>
    </div>
    <h4>每种处理一次要多少钱</h4>
    ${mxPriceColumns(prices, n)}
    <h4>敏感性：每个参数单独上下浮动 50%，预计经济影响怎么变</h4>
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
    <div class="mx-pcard-h"><span>${MX_EVENT_SHORT[key]}${pending ? '<sup class="mx-sup mx-hit" data-tip="已计入：店长协调成本；额外出勤工资待确认，暂未计入">注</sup>' : ''}</span><span class="mx-chev">${open ? '−' : '+'}</span></div>
    <div class="mx-pcard-v">${mxMoney2(p.total)}<small> / 次</small></div>
    <div class="mx-stack sm"><i style="width:${(p.base / tot) * 100}%;background:${MX_COLOR.base}"></i><i style="width:${(p.risk / tot) * 100}%;background:${MX_COLOR.risk}"></i></div>
    <div class="mx-pcard-s">基础 ${money(p.base)} · 风险 ${money(p.risk)}</div>
    <div class="mx-pcard-n">这周 ${n} 次 → ${mxMoney2(n * p.total)}</div>
    ${open ? `<div class="mx-pcard-d">${part('base', '基础成本', p.base)}${part('risk', '风险估算', p.risk)}${pending ? '<div class="mx-term"><span>注：额外出勤工资待确认，暂未计入</span></div>' : ''}</div>` : ''}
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
    <div class="mx-tor-row head"><div></div><div class="mx-tor-val l">降 50%</div><div class="mx-tor-center">当前 ${mxMoney2(base)}</div><div class="mx-tor-val r">升 50%</div></div>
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


/* ================= 2026-11-28：标签页 + 公式卡 ================= */
function mxTabs(changed) {
  const btn = ([k, t]) => `<button role="tab" aria-selected="${MX.tab === k}" class="${MX.tab === k ? 'on' : ''}" data-tab="${k}">${t}${k === 'ai' ? '<span class="mx-star">重点</span>' : ''}${k === 'settings' && changed ? '<span class="mx-star chg">已修改</span>' : ''}</button>`;
  return `<nav class="mx-tabs" role="tablist"><span class="mx-tgroup">客户展示</span>${MX_TABS.map(btn).join('')}<span class="grow"></span><span class="mx-tgroup in">内部管理</span>${MX_TABS_IN.map(btn).join('')}</nav>
    ${MX_TABS_IN.some(([k]) => k === MX.tab) ? '<div class="mx-internal">内部管理页面：供门店和项目组使用，不作为客户展示内容。</div>' : ''}`;
}
function mxTabBody(w, D, prices, cost, scNow, changed) {
  switch (MX.tab) {
    case 'ai': return mxAiTab(w, prices, cost);
    case 'customer': return mxCustomer(w, D.weeks);
    case 'labor': return `<div class="mx-fgrid one">${mxUtilCard(w)}</div>${mxDetail(['u-'])}${mxLabor(w)}`;
    case 'manager': return mxHandling(w);
    case 'cost': MX.costOpen = true; return mxCostSection(w, prices, cost, scNow);
    case 'settings': MX.setOpen = true; return mxSettings(changed);
    default: return mxOverviewTab(w, prices, cost, scNow);
  }
}
const mxR = (a, b, d = 1) => (b ? mxPct(a / b, d) : '—');
const mxIds = (ids) => (ids || []).map((i) => `<code>${esc(i)}</code>`).join('');
/* 公式卡：卡片上是名字、结果、公式和核对结果；点卡片，代入的数字、核对过程、对应的预约显示在这排卡片下面（一次只开一张） */
function mxF(o) {
  if (o.sub && !o._subMoved) { o.note = o.note ? `${o.sub}。${o.note}` : o.sub; o._subMoved = true; }   // 灰色小字不放卡片上，点开算式再看
  MX.reg[o.key] = o;
  const on = MX.fSel === o.key;
  const ck = o.check ? `<span class="mx-ck ${o.check.ok ? 'ok' : 'bad'}">${o.check.ok ? '✓ 核对通过' : '✗ 核对不一致'}</span>` : '';
  return `<button class="card mx-f ${on ? 'sel' : ''}" data-f="${o.key}" aria-expanded="${on}">
      <span class="mx-f-name">${o.name}</span>
      <span class="mx-f-val">${o.value}</span>
      <span class="mx-f-formula">${o.formula}</span>
      <span class="mx-f-foot">${ck}<span class="mx-f-more">${on ? '收起算式 ▴' : '看算式 ▾'}</span></span>
    </button>`;
}
/* 这排卡片下面的算式面板：只在被点开的卡片属于这排时显示 */
function mxDetail(prefixes) {
  const o = MX.fSel && prefixes.some((p) => MX.fSel.startsWith(p)) ? MX.reg[MX.fSel] : null;
  if (!o) return '';
  return `<section class="card mx-detail">
    <div class="mx-sec-h"><h3>算式：${o.name}</h3><span class="mx-s">${o.formula}</span><button class="btn ghost sm" data-f="${o.key}">收起</button></div>
    <table class="mx-calc"><tbody>${o.rows.map((r) => `<tr><th>${r[0]}</th><td>${r[1]}</td><td>${r[2] == null ? '' : `<b>${r[2]}</b>`}</td></tr>`).join('')}</tbody></table>
    ${o.check ? `<div class="mx-ck-line ${o.check.ok ? 'ok' : 'bad'}">核对：${o.check.text} ${o.check.ok ? '✓' : '✗'}</div>` : ''}
    ${(o.ids || []).filter((x) => x[1] && x[1].length).map(([l, ids]) => `<div class="mx-idrow"><span>${l}（${ids.length}）</span><div>${mxIds(ids)}</div></div>`).join('')}
    ${o.note ? `<div class="mx-s mx-gap">${o.note}</div>` : ''}
  </section>`;
}
function mxFateCount(w) { const f = w.fate || {}; const o = {}; MX_FATE.forEach(([k]) => { o[k] = (f[k] || []).length; }); return o; }

/* ---------- 总览：4 个结论 + 3 句话 ---------- */
function mxOverviewTab(w, prices, cost, scNow) {
  const b = w.baseline || {}, c = w.customer, l = w.labor, n = w.cost.counts;
  const f = w.fate || {};
  const lines = mxSummary(w, cost);
  const evN = MX_EVENT_ORDER.filter((k) => n[k]);
  return `<div class="mx-fgrid">
    ${mxF({ key: 'o-open', name: '未解决预约', value: `${b.open ?? '—'} <span class="mx-arrow">→</span> <span class="${c.open ? 'warn' : 'ok'}">${c.open}</span>`, sub: 'AI 优化前 → AI 优化后',
      formula: '未解决 = 本周预约 − 本周已排期 − 已顺延 − 已取消',
      rows: [['AI 优化前', `${b.total} − ${b.booked} − 0 − 0`, `${b.open} 张`], ['AI 优化后', `${c.total} − ${c.booked} − ${c.arranged - c.booked} − ${(f['不接（顾客取消）'] || []).length + (f['顾客主动取消'] || []).length}`, `${c.open} 张`]],
      check: { ok: b.total - b.booked === b.open, text: `AI 优化前 ${b.total} − ${b.booked} = ${b.total - b.booked}，与未解决 ${b.open} 张一致` },
      ids: [['AI 优化前没排上', Object.keys(b.gapIds || {})], ['现在还没处理完', f['还没处理完']]] })}
    ${mxF({ key: 'o-rate', name: '预约安排情况（AI 优化后）',
      value: `<span class="mx-r3"><span><b>${mxR(c.atOrig, c.total)}</b><small>原时间满足</small></span><span><b>${mxR(c.booked, c.total)}</b><small>本周排期</small></span><span><b>${mxR(c.arranged, c.total)}</b><small>含顺延</small></span></span>`,
      sub: `分母都是本周预约 ${c.total} 张，三个口径一个比一个宽`,
      formula: '原时间排上 ÷ 预约 ｜ 本周已排期 ÷ 预约 ｜（本周已排期 + 顺延）÷ 预约',
      rows: [['原预约时间满足率', `${c.atOrig} ÷ ${c.total}`, mxR(c.atOrig, c.total)], ['本周排期率', `${c.booked} ÷ ${c.total}`, mxR(c.booked, c.total)],
        ['含顺延最终安排率', `（${c.booked} + ${c.arranged - c.booked}）÷ ${c.total}`, mxR(c.arranged, c.total)],
        ['AI 优化前（系统初排）', `${b.atOrig} ÷ ${b.total}（三个口径相同，当时没有改期和顺延）`, mxR(b.atOrig, b.total)]],
      check: { ok: c.atOrig <= c.booked && c.booked <= c.arranged && c.arranged <= c.total && c.booked - c.atOrig === (f['本周改到别的时间'] || []).length + 0,
        text: `原时间排上 ${c.atOrig} + 改到本周其他时间 ${c.booked - c.atOrig} = 本周已排期 ${c.booked}；再加顺延 ${c.arranged - c.booked} = ${c.arranged}` },
      note: '原预约时间满足率：顾客按自己约的时间就诊；本周排期率：本周有时间、有人接待（含改到本周其他时间）；含顺延最终安排率：再加上已约到以后几周的新时间，只表示时间已定，不代表服务已完成。' })}
    ${mxF({ key: 'o-util', name: '工时利用率', value: `${mxPct(b.util)} <span class="mx-arrow">→</span> ${mxPct(l.util)}`, sub: '只算接预约的岗位',
      formula: '工时利用率 = 接预约时长 ÷ 排班工时',
      rows: [['AI 优化前', `${mxNum(b.service)} h ÷ ${mxNum(b.hours)} h`, mxPct(b.util, 1)], ['AI 优化后', `${mxNum(l.service)} h ÷ ${mxNum(l.hours)} h`, mxPct(l.util, 1)]],
      check: mxUtilCheck(l), note: '是资源利用的改善，不等于现金节省。每个人的工时在“人力”页。' })}
    ${mxF({ key: 'o-cost', name: '预计经济影响（估算）', value: mxMoney2(cost.amount), sub: `基础成本 ${mxMoney2(cost.base)} + 风险估算 ${mxMoney2(cost.risk)} · ${scNow ? MX_SCEN_LABEL[scNow] + '情景' : '自定义参数'} · 不是实际节省金额`,
      formula: '预计经济影响 = Σ（每类变动次数 × 每次单价）',
      rows: evN.map((k) => [MX_EVENT_SHORT[k], `${n[k]} 次 × ${mxMoney2(prices[k].total)}`, mxMoney2(n[k] * prices[k].total)]).concat([['合计', '', mxMoney2(cost.amount)]]),
      check: mxCostCheck(w, prices, cost), note: '基础成本：员工和客服处理这些变动花的工时；风险估算：顾客改期后可能爽约、流失带来的损失。这是处理排班问题的预计经济影响，是估算值，不是实际节省金额。逐项算式在“AI 优化效果”页，单价依据在“成本”页。' })}
  </div>
  ${mxDetail(['o-'])}
  <section class="card mx-sec"><div class="mx-sec-h"><h3>本周一句话</h3><span class="mx-s">根据本页数据自动生成</span></div>
    <div class="mx-sum">${lines.map(([t, x]) => `<div><b>${t}</b><span>${x}</span></div>`).join('')}</div>
    <div class="mx-gap"><button class="btn ghost sm" data-tab="ai">看 AI 优化效果的计算过程 →</button></div>
  </section>`;
}
function mxUtilCheck(l) {
  const s = l.staff.filter((x) => x.serves);
  const h = s.reduce((t, x) => t + x.hours, 0), v = s.reduce((t, x) => t + x.service, 0);
  return { ok: Math.abs(h - l.hours) < 0.05 && Math.abs(v - l.service) < 0.05, text: `每个人的排班工时加起来 ${mxNum(h)} h、接预约时长加起来 ${mxNum(v)} h，与合计一致` };
}
function mxCostCheck(w, prices, cost) {
  const n = w.cost.counts;
  const sum = MX_EVENT_ORDER.reduce((t, k) => t + (n[k] || 0) * prices[k].total, 0);
  const dflt = MX.params.every((x, i) => Number(x.value) === Number(MX.data.params[i].value));
  const ok = Math.abs(sum - cost.amount) < 0.01 && (!dflt || Math.abs(sum - w.cost.amount) < 0.5);
  const diff = Math.abs(sum - w.cost.amount);
  return { ok, text: `逐项相加 ${mxMoney2(sum)}${dflt ? `，与后端算出的 ${mxMoney2(w.cost.amount)} 一致${diff >= 0.005 ? `（相差 ${mxMoney2(diff)}，是每次单价四舍五入到分造成的，不是算错）` : ''}` : '（参数已改，只核对逐项相加）'}` };
}

/* ---------- AI 优化效果（重点） ---------- */
function mxAiTab(w, prices, cost) {
  const b = w.baseline;
  if (!b) return '<section class="card mx-sec"><div class="mx-empty">这周还没有AI 优化前数据。</div></section>';
  return `<section class="card mx-sec mx-opt">
      <div class="mx-sec-h"><h3>AI 排班模拟优化效果</h3><span class="mx-chip">模拟数据</span><span class="mx-s">${mxDate(w.days[0])} 至 ${mxDate(w.days[1])}</span></div>
      <h4>① ${b.total} 张预约分别去了哪里</h4>
      ${mxFlow(w)}
    </section>
    <h4 class="mx-h4out">② 指标怎么算（点卡片展开算式）</h4>
    <div class="mx-fgrid three">${mxAiCards(w)}</div>
    ${mxDetail(['a-', 'u-'])}
    ${mxCostCalc(w, prices, cost)}
    <div class="mx-s mx-gap">“AI 优化前（系统初排）”不是门店真实的人工排班；两个时点面对的临时变动不一样，只对照结果，不是同条件下的优劣比较。没有真实人工排班数据，所以不算节省金额和投资回报率。</div>`;
}
/* 去向图：两条 100% 横条，每一段可以点开看是哪几张 */
function mxFlow(w) {
  const b = w.baseline, tot = b.total || 1;
  const gap = Object.keys(b.gapIds || {});
  const reasons = {}; gap.forEach((i) => { const r = b.gapIds[i]; (reasons[r] = reasons[r] || []).push(i); });
  const seg = (key, label, ids, color) => (ids.length ? `<button class="mx-fseg ${MX.flowSel === key ? 'sel' : ''}" data-flow="${key}" style="flex:${ids.length};background:${color}" aria-label="${esc(label)} ${ids.length} 张" title="${esc(label)} ${ids.length} 张"><span>${ids.length / tot >= 0.06 ? ids.length : ''}</span></button>` : '');
  const fate = w.fate || {};
  const segs = {
    'b:排上': ['AI 优化前 · 按原时间排上', b.bookedIds || []],
    ...Object.fromEntries(Object.entries(reasons).map(([r, ids]) => ['b:' + r, ['AI 优化前 · 没排上（' + r + '）', ids]])),
    ...Object.fromEntries(MX_FATE.map(([k]) => ['f:' + k, ['AI 优化后 · ' + k, fate[k] || []]])),
  };
  const gapColor = ['#b8c0c8', '#9aa4ae', '#d0d6dc'];
  const fsum = MX_FATE.reduce((t, [k]) => t + (fate[k] || []).length, 0);
  const sel = segs[MX.flowSel];
  return `<div class="mx-flow">
    <div class="mx-frow"><div class="mx-flabel">AI 优化前（系统初排）<small>${b.booked} 排上 · ${gap.length} 没排上</small></div>
      <div class="mx-fbar">${seg('b:排上', '按原时间排上', b.bookedIds || [], '#257de0')}${Object.entries(reasons).map(([r, ids], i) => seg('b:' + r, '没排上：' + r, ids, gapColor[i % 3])).join('')}</div></div>
    <div class="mx-farrow">AI 处理：改约、顺延、换人、改班……</div>
    <div class="mx-frow"><div class="mx-flabel">AI 优化后<small>${w.customer.booked} 本周排期 · ${(fate['顺延到以后'] || []).length} 顺延 · ${w.customer.open} 未解决</small></div>
      <div class="mx-fbar">${MX_FATE.map(([k, c]) => seg('f:' + k, k, fate[k] || [], c)).join('')}</div></div>
    <div class="mx-legend">${Object.entries(reasons).map(([r, ids], i) => `<span><i style="background:${gapColor[i % 3]}"></i>没排上：${esc(r)} ${ids.length}</span>`).join('')}${MX_FATE.filter(([k]) => (fate[k] || []).length).map(([k, c]) => `<span><i style="background:${c}"></i>${esc(k)} ${(fate[k] || []).length}</span>`).join('')}</div>
    ${sel ? `<div class="mx-fsel"><b>${esc(sel[0])}</b>（${sel[1].length} 张）：${mxIds(sel[1])}</div>` : ''}
    <div class="mx-ck-line ${fsum === b.total ? 'ok' : 'bad'}">核对：AI 优化后各去向 ${MX_FATE.filter(([k]) => (fate[k] || []).length).map(([k]) => (fate[k] || []).length).join(' + ')} = ${fsum} 张，${fsum === b.total ? '等于' : '不等于'}本周预约 ${b.total} 张 ${fsum === b.total ? '✓' : '✗'}；AI 优化前 ${b.booked} + ${gap.length} = ${b.booked + gap.length} ${b.booked + gap.length === b.total ? '✓' : '✗'}</div>
  </div>`;
}
/* 三个比率：AI 优化前 vs 后，分组柱状图 */
function mxRateColumns(w) {
  const b = w.baseline, c = w.customer;
  const rows = [['原预约时间满足率', b.atOrig / b.total, c.atOrig / c.total], ['本周排期率', b.booked / b.total, c.booked / c.total], ['含顺延最终安排率', b.booked / b.total, c.arranged / c.total]];
  const W = 760, H = 250, L = 46, B = 34, T = 30;
  const y = (v) => T + (1 - v) * (H - T - B);
  const gw = (W - L) / rows.length, bw = 64;
  const grid = [0, 0.25, 0.5, 0.75, 1].map((v) => `<line x1="${L}" x2="${W}" y1="${y(v)}" y2="${y(v)}" class="mx-grid"/><text x="${L - 8}" y="${y(v) + 4}" text-anchor="end" class="mx-axis">${v * 100}%</text>`).join('');
  const g = rows.map(([name, v0, v1], i) => {
    const x0 = L + i * gw + gw / 2 - bw - 4, x1 = L + i * gw + gw / 2 + 4;
    return `<g class="mx-hit" data-tip="${name}：AI 优化前 ${mxPct(v0, 1)} → AI 优化后 ${mxPct(v1, 1)}">
      <rect x="${x0}" y="${y(v0)}" width="${bw}" height="${y(0) - y(v0)}" fill="#C3CBD0" rx="3"/><rect x="${x1}" y="${y(v1)}" width="${bw}" height="${y(0) - y(v1)}" fill="#1F6F66" rx="3"/>
      <text x="${x0 + bw / 2}" y="${y(v0) - 7}" text-anchor="middle" class="mx-col-c on">${mxPct(v0, 1)}</text><text x="${x1 + bw / 2}" y="${y(v1) - 7}" text-anchor="middle" class="mx-col-v">${mxPct(v1, 1)}</text>
      <text x="${L + i * gw + gw / 2}" y="${H - 10}" text-anchor="middle" class="mx-col-n">${name}</text></g>`;
  }).join('');
  return `<svg class="mx-svg mx-cols" viewBox="0 0 ${W} ${H}" role="img" aria-label="三个比率 AI 优化前后对比">${grid}${g}</svg>
    <div class="mx-legend sm"><span><i style="background:#C3CBD0"></i>AI 优化前（系统初排）</span><span><i style="background:#1F6F66"></i>AI 优化后</span></div>`;
}
/* 三个比率：细进度条（顾客页用，和环形图错开） */
function mxRateBars(c) {
  const r = [['原预约时间满足率', c.atOrig, '#1F6F66'], ['本周排期率', c.booked, '#3E7BD6'], ['含顺延最终安排率', c.arranged, '#E08AAE']];
  return `<div class="mx-rates">${r.map(([l, v, col]) => `<div class="mx-rate"><span class="mx-rate-l">${l}</span><b>${mxPct(v / c.total, 1)}</b><span class="mx-rate-t"><i style="width:${(v / c.total) * 100}%;background:${col}"></i></span><small>${v} / ${c.total} 张</small></div>`).join('')}</div>`;
}
function mxAiCards(w) {
  const b = w.baseline, c = w.customer, l = w.labor, n = w.cost.counts, f = w.fate || {};
  const L = (k) => (f[k] || []).length;
  const changes = (n.rebook || 0) + (n.carry || 0) + (n.move || 0) + (n.shift || 0) + (n.recall || 0);
  const rebookN = L('本周改到别的时间');
  const twoRows = (num0, den0, num1, den1, unit = '') => [['AI 优化前', `${num0}${unit} ÷ ${den0}${unit}`, mxR(num0, den0)], ['AI 优化后', `${num1}${unit} ÷ ${den1}${unit}`, mxR(num1, den1)], ['变化', '', mxPP(num0 / den0, num1 / den1)]];
  const shiftIds = (l.changes || []).map((x) => `${x.e} ${x.date} ${x.from}→${x.to}`);
  return [
    mxF({ key: 'a-open', name: '未解决预约', value: `${b.open} → ${c.open} 张`, formula: '未解决 = 还没有安排时间、也没取消的预约',
      rows: [['AI 优化前', '没排上的单', `${b.open} 张`], ['AI 优化后', '还没处理完的单', `${c.open} 张`]],
      check: { ok: L('还没处理完') === c.open, text: `去向图里“还没处理完” ${L('还没处理完')} 张 = ${c.open} 张` }, ids: [['AI 优化前没排上', Object.keys(b.gapIds || {})], ['现在还没处理完', f['还没处理完']]] }),
    mxF({ key: 'a-book', name: '本周排期率', value: `${mxR(b.booked, b.total)} → ${mxR(c.booked, c.total)}`, formula: '本周排期率 = 本周已排期（含改到本周其他时间） ÷ 本周预约',
      rows: twoRows(b.booked, b.total, c.booked, c.total),
      check: { ok: c.booked === L('原时间排上') + L('换人，时间不变') + rebookN, text: `已排上 ${c.booked} = 原时间排上 ${L('原时间排上')} + 换人 ${L('换人，时间不变')} + 本周改时间 ${rebookN}` },
      ids: [['本周改到别的时间', f['本周改到别的时间']]] }),
    mxF({ key: 'a-orig', name: '原预约时间满足率', value: `${mxR(b.atOrig, b.total)} → ${mxR(c.atOrig, c.total)}`, formula: '原预约时间满足率 = 按顾客原来约的时间排上 ÷ 本周预约',
      rows: twoRows(b.atOrig, b.total, c.atOrig, c.total),
      check: { ok: c.atOrig === L('原时间排上') + L('换人，时间不变'), text: `原时间排上 ${c.atOrig} = 原时间、原接待人 ${L('原时间排上')} + 原时间、换了接待人 ${L('换人，时间不变')}` },
      note: '改约能让更多顾客排上，但会让这个比例下降，两个指标要一起看。' }),
    mxF({ key: 'a-arr', name: '含顺延最终安排率', value: `${mxR(b.booked, b.total)} → ${mxR(c.arranged, c.total)}`, formula: '含顺延最终安排率 = （本周已排期 + 顺延到以后几周的新时间） ÷ 本周预约',
      rows: [['AI 优化前', `${b.booked} ÷ ${b.total}`, mxR(b.booked, b.total)], ['AI 优化后', `（${c.booked} + ${c.arranged - c.booked}） ÷ ${c.total}`, mxR(c.arranged, c.total)]],
      check: { ok: c.arranged - c.booked === L('顺延到以后'), text: `顺延 ${c.arranged - c.booked} 张 = 去向图里“顺延到以后” ${L('顺延到以后')} 张` },
      ids: [['顺延到以后', f['顺延到以后']]], note: '只表示时间已定，不代表服务已完成。' }),
    mxUtilCard(w),
    mxF({ key: 'a-chg', name: '排班变动次数', value: `${changes} 次`, formula: '变动次数 = 改约 + 顺延 + 换人 + 改班 + 叫回',
      rows: [['AI 优化后', `${n.rebook} + ${n.carry} + ${n.move} + ${n.shift} + ${n.recall}`, `${changes} 次`]],
      check: { ok: (w.cost.ids.rebook || []).length === n.rebook && (w.cost.ids.carry || []).length === n.carry && (w.cost.ids.move || []).length === n.move && (l.changes || []).length === n.shift + n.recall,
        text: '每一类的次数都和下面的编号清单条数一致' },
      ids: [['改约', w.cost.ids.rebook], ['顺延', w.cost.ids.carry], ['换人', w.cost.ids.move], ['改班 / 叫回', shiftIds]], note: '同一张单可能先改约、后来又换人，两次都算。' }),
  ].join('');
}
function mxUtilCard(w) {
  const b = w.baseline || {}, l = w.labor;
  const s = l.staff.filter((x) => x.serves);
  return mxF({ key: 'u-util', name: '工时利用率（接预约岗位）', value: b.util != null ? `${mxPct(b.util)} → ${mxPct(l.util)}` : mxPct(l.util),
    formula: '工时利用率 = 接预约时长（含准备时间） ÷ 排班工时',
    rows: (b.util != null ? [['AI 优化前', `${mxNum(b.service)} h ÷ ${mxNum(b.hours)} h`, mxPct(b.util, 1)]] : []).concat([['AI 优化后', `${mxNum(l.service)} h ÷ ${mxNum(l.hours)} h`, mxPct(l.util, 1)]])
      .concat(s.map((x) => [`　${x.id}（${x.role}）`, `${mxNum(x.service)} h ÷ ${mxNum(x.hours)} h`, mxPct(x.util, 1)])),
    check: mxUtilCheck(l), note: '店长、客服不接预约，不算进来。是资源利用的改善，不等于现金节省。' });
}
/* 成本算式表：次数 × 单价 = 基础 + 风险 = 小计 */
function mxCostCalc(w, prices, cost) {
  const n = w.cost.counts, ids = w.cost.ids, l = w.labor;
  const shiftIds = (k) => (l.changes || []).filter((x) => (k === 'recall') === (x.from === '休息')).map((x) => `${x.e} ${x.date} ${x.from}→${x.to}`);
  const idOf = { rebook: ids.rebook, carry: ids.carry, move: ids.move, cancel: ids.cancel, shift: shiftIds('shift'), recall: shiftIds('recall') };
  const ck = mxCostCheck(w, prices, cost);
  return `<section class="card mx-sec">
    <div class="mx-sec-h mx-fold" data-fold="calc" role="button" tabindex="0" aria-expanded="${!!MX.calcOpen}"><h3>③ 预计经济影响怎么算</h3><span class="mx-s">合计 ${mxMoney2(cost.amount)}${MX.calcOpen ? '' : ' · 点开看逐项算式'}</span><span class="mx-chev">${MX.calcOpen ? '收起 ▴' : '展开 ▾'}</span></div>
    ${MX.calcOpen ? `
    <div class="mx-ctable" role="table">
      <div class="mx-crow head" role="row"><div>变动</div><div>次数</div><div>× 每次单价（基础 + 风险）</div><div>= 基础</div><div>+ 风险</div><div>= 小计</div></div>
      ${MX_EVENT_ORDER.map((k) => { const p = prices[k], v = n[k] || 0; return `<div class="mx-crow ${v ? '' : 'zero'}" role="row">
        <div><i class="mx-dotc" style="background:${MX_COLOR[k]}"></i>${MX_EVENT_SHORT[k]}</div><div><b>${v}</b></div>
        <div>× ${mxMoney2(p.total)}（${mxMoney2(p.base)} + ${mxMoney2(p.risk)}）</div><div>${mxMoney2(v * p.base)}</div><div>${mxMoney2(v * p.risk)}</div><div><b>${mxMoney2(v * p.total)}</b></div>
        ${v && (idOf[k] || []).length ? `<div class="mx-cids">${mxIds(idOf[k])}</div>` : ''}</div>`; }).join('')}
      <div class="mx-crow total" role="row"><div>合计</div><div>${MX_EVENT_ORDER.reduce((t, k) => t + (n[k] || 0), 0)}</div><div></div><div>${mxMoney2(cost.base)}</div><div>${mxMoney2(cost.risk)}</div><div><b>${mxMoney2(cost.amount)}</b></div></div>
    </div>
    <div class="mx-stack"><i style="width:${cost.amount ? (cost.base / cost.amount) * 100 : 0}%;background:${MX_COLOR.base}"></i><i style="width:${cost.amount ? (cost.risk / cost.amount) * 100 : 0}%;background:${MX_COLOR.risk}"></i></div>
    <div class="mx-legend sm"><span><i style="background:${MX_COLOR.base}"></i>基础成本 ${mxMoney2(cost.base)}（${mxR(cost.base, cost.amount, 0)}）</span><span><i style="background:${MX_COLOR.risk}"></i>风险估算 ${mxMoney2(cost.risk)}（${mxR(cost.risk, cost.amount, 0)}）</span></div>
    <div class="mx-ck-line ${ck.ok ? 'ok' : 'bad'}">核对：${ck.text} ${ck.ok ? '✓' : '✗'}</div>
    <div class="mx-s mx-gap">这是处理排班问题的预计经济影响（估算值），不是实际节省金额。改了“参数设置”页的单价，这张表会跟着重算。</div>` : ''}
  </section>`;
}

/* ---------- 交互 ---------- */
function mxBind() {
  $$('#viewRoot [data-tab]').forEach((el) => el.addEventListener('click', () => { MX.tab = el.dataset.tab; MX.fSel = null; renderMetrics(); window.scrollTo(0, 0); }));
  $$('#viewRoot [data-f]').forEach((el) => el.addEventListener('click', () => { MX.fSel = MX.fSel === el.dataset.f ? null : el.dataset.f; mxRerender(); }));
  $$('#viewRoot [data-flow]').forEach((el) => el.addEventListener('click', () => { MX.flowSel = MX.flowSel === el.dataset.flow ? null : el.dataset.flow; mxRerender(); }));
  $$('#viewRoot [data-param]').forEach((el) => el.addEventListener('change', () => {
    const v = parseFloat(el.value);
    const pm = MX.params[+el.dataset.param];
    if (!Number.isFinite(v) || v < 0 || (pm.unit === '概率' && v > 1)) { el.value = pm.value; toast(pm.unit === '概率' ? '概率请填 0 到 1 之间的数，比如 0.05 = 5%' : '请填不小于 0 的数字', true); return; }
    pm.value = v;
    mxRerender();
  }));
  $$('#viewRoot [data-scen]').forEach((el) => el.addEventListener('click', () => { MX.params = mxScenarioParams(el.dataset.scen); mxRerender(); }));
  $$('#viewRoot [data-fold]').forEach((el) => {
    const t = () => { const k = { cost: 'costOpen', calc: 'calcOpen' }[el.dataset.fold] || 'setOpen'; MX[k] = !MX[k]; mxRerender(); };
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
