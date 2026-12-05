/* 听澜 · 门店排班工作台（v2） */
const TOKEN = localStorage.getItem('tinglan.token') || '';
if (!TOKEN) location.replace('/login');
const S = {
  base: String(localStorage.getItem('tinglan.store') || 'S01').slice(0, 3),
  week: '',
  weeks: [],
  store: '',
  role: localStorage.getItem('tinglan.role') || 'manager',
  view: 'agent',
  data: null,
  gapText: '',
  busy: false,
  aiExpanded: false,
  aiBusy: false,
  importFile: null,
  logFilter: 'all',
  logQuery: '',
  trail: null,
  trailSel: null,
  trailTab: 'roster',
  trailOnlyChg: false,
  trailQ: '',
  chat: [],
  confirmMode: false,
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const isMgr = () => S.role === 'manager';

const VIEW_TITLE = { desk: '顾客服务', agent: '排班智能体', dashboard: '班表', gaps: '排班缺口', notices: '改约通知', log: '记录', imports: '导入记录', metrics: '经营看板' };
const SHIFT_CLASS = { '全班': 'full', '早班': 'morning', '中班': 'mid', '休息': 'off', '请假': 'leave' };
const ACTION_LABEL = { leave: '请假', add: '新增预约', late: '顾客迟到', overrun: '项目超时', room: '工位不可用', cancel: '顾客取消' };
const LOG_CAT = { '排班': 'C1', '导入': 'C1', '发布': 'C1', '缺口处理': 'C2', '临时变动': 'C3', '改约通知': 'C4' };
const CAT_NAME = { C1: '周排班', C2: '缺口处理', C3: '临时变动', C4: '改约通知' };
const ICON = {
  cal: '<svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/></svg>',
  ok: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/></svg>',
  warn: '<svg viewBox="0 0 24 24"><path d="M12 3 2.8 20h18.4L12 3Z"/><path d="M12 9v5M12 17.2v.1"/></svg>',
  clock: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
  send: '<svg viewBox="0 0 24 24"><path d="M4 12 20 4l-6 16-3-7-7-1Z"/></svg>',
  expand: '<svg viewBox="0 0 24 24"><path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/></svg>',
  close: '<svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg>',
};

function wdOf(date) {
  const d = new Date(date + 'T00:00:00');
  return '周' + '日一二三四五六'[d.getDay()];
}
function slot(v) {
  if (!v) return '—';
  if (String(v).includes('|')) { const [d, t] = String(v).split('|'); return `${wdOf(d)} ${d.slice(5)} ${t}`; }
  return String(v).replace(/(\d{4}-\d{2}-\d{2})/g, (d) => `${wdOf(d)} ${d.slice(5)}`);
}
function toast(msg, isErr = false) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast show' + (isErr ? ' err' : '');
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.className = 'toast'; }, 3200);
}
async function api(path) {
  const res = await fetch(path, { headers: { 'Authorization': 'Bearer ' + TOKEN } });
  const data = await res.json().catch(() => ({ ok: false, error: '服务器返回异常' }));
  if (!res.ok || data.ok === false) { const err = new Error(data.error || ('HTTP ' + res.status)); err.status = res.status; throw err; }
  return data;
}
async function post(path, body) {
  const res = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + TOKEN }, body: JSON.stringify(body) });
  return { status: res.status, data: await res.json().catch(() => ({ ok: false, error: '服务器返回异常' })) };
}

/* ---------------- 加载 ---------------- */
async function loadStores() {
  try {
    const r = await api('/api/stores');
    const sel = $('#storeSelect');
    sel.innerHTML = r.stores.map((x) => `<option value="${esc(x.id)}">${esc(x.id)} · 社区听力门店</option>`).join('');
    if (!r.stores.find((x) => x.id === S.base)) S.base = r.stores[0].id;
    sel.value = S.base;
  } catch (e) { /* 由 load 统一处理 */ }
}
/* 周选择器：默认“下周”；同一次打开里记住选过的周 */
async function loadWeeks(keepWeek = true) {
  const r = await api('/api/weeks?store=' + encodeURIComponent(S.base));
  S.weeks = r.weeks; S.thisMonday = r.this; S.nextMonday = r.default;
  S.weekSig = JSON.stringify(r.weeks.map((w) => [w.week, w.status, w.inboxNew]));
  let last = ''; try { last = localStorage.getItem('tinglan.lastWeek.' + S.base) || ''; } catch (e) { /* 忽略 */ }
  let want = keepWeek ? (S.week || sessionStorage.getItem('tinglan.week.' + S.base) || last) : '';
  if (!S.weeks.find((w) => w.week === want)) want = r.default;
  S.week = want;
  const w = S.weeks.find((x) => x.week === S.week);
  S.store = w.dataset;
  try { sessionStorage.setItem('tinglan.week.' + S.base, S.week); localStorage.setItem('tinglan.lastWeek.' + S.base, S.week); } catch (e) { /* 忽略 */ }
  const sel = $('#weekSelect');
  sel.innerHTML = S.weeks.map((x) => `<option value="${esc(x.week)}">${esc(x.label)}${x.tag ? ' · ' + esc(x.tag) : ''} · ${esc(x.status)}</option>`).join('');
  sel.value = S.week;
}
function loadChat() {
  try { S.chat = JSON.parse(sessionStorage.getItem('tinglan.chat.' + S.store) || '[]'); } catch (e) { S.chat = []; }
}
function saveChat() {
  try { sessionStorage.setItem('tinglan.chat.' + S.store, JSON.stringify(S.chat.slice(-40))); } catch (e) { /* 忽略 */ }
}
async function load(showToast = false) {
  if (S.busy) return;
  S.busy = true;
  S.gapText = '';
  S.trail = null;
  try {
    const r = await api('/api/overview?store=' + encodeURIComponent(S.store));
    if (!r.data) { S.data = null; S.emptyMsg = r.empty || '这一周还没有排班'; renderEmpty(S.emptyMsg); return; }
    S.data = r.data;
    S.sig = JSON.stringify(r.data);
    S.syncedAt = new Date().toTimeString().slice(0, 8);
    render();
    if (showToast) toast('已刷新');
  } catch (e) {
    if (e.status === 401) { localStorage.removeItem('tinglan.token'); location.replace('/login'); return; }
    S.data = null;
    renderEmpty(e.message);
  } finally {
    S.busy = false;
  }
}
function renderEmpty(message) {
  $('#pageTitle').textContent = VIEW_TITLE[S.view];
  $('#crumbStore').textContent = S.base;
  topButtons();
  if (S.view === 'agent' || S.view === 'desk' || S.view === 'log' || S.view === 'imports' || S.view === 'metrics') { $('#navGaps').textContent = '0'; $('#navNotices').textContent = '0'; $('#statusBadge').textContent = '未排班'; $('#statusBadge').className = 'status draft'; $('#topPublish').disabled = true; return ({ desk: renderDesk, agent: renderAgent, log: renderTrail, imports: renderImports, metrics: renderMetrics })[S.view](); }
  $('#navGaps').textContent = '0';
  $('#navNotices').textContent = '0';
  $('#statusBadge').textContent = '未排班';
  $('#statusBadge').className = 'status draft';
  $('#topPublish').disabled = true;
  $('#viewRoot').innerHTML = `
    <section class="card"><div class="empty" style="padding:48px 20px">
      <b>${esc(S.base)} 这一周还没有排班</b>${esc(message)}<br><br>
      ${isMgr() ? '<button class="btn primary" id="emptySchedule">用这份预约排出 V1 草稿</button> <button class="btn ghost" id="emptyImport">导入新的预约表</button><div class="hint" style="margin-top:10px">排班规则：按顾客登记的先后顺序（先约先得）分配员工和工位。</div>' : '请联系店长排班。'}
    </div></section>`;
  const b = $('#emptyImport'); if (b) b.addEventListener('click', openImport);
  const sc = $('#emptySchedule');
  if (sc) sc.addEventListener('click', async () => {
    sc.disabled = true; sc.textContent = '排班中…';
    const { data } = await post('/api/schedule', { store: S.store });
    if (!data.ok) { sc.disabled = false; sc.textContent = '按先约先得排出 V1 草稿'; return toast(data.error || data.output || '排班失败', true); }
    toast('已排出 V1 草稿');
    await load();
  });
}
function statusClass(d) {
  if (d.published && !d.dirty) return 'status';
  if (d.kpi.gaps > 0) return 'status warn';
  return 'status draft';
}

function render() {
  const d = S.data;
  if (!d) return;
  $('#crumbStore').textContent = S.base;
  $('#pageTitle').textContent = VIEW_TITLE[S.view];
  topButtons();
  applyNav();
  const sb = $('#statusBadge'); sb.textContent = d.status; sb.className = statusClass(d);
  const ng = $('#navGaps'); ng.textContent = d.kpi.gaps; ng.classList.toggle('hot', d.kpi.gaps > 0);
  const nn = $('#navNotices'); nn.textContent = d.notices.length; nn.classList.toggle('hot', d.notices.length > 0);
  $('#userRole').textContent = isMgr() ? '店长' : '客服';
  $('#aiTopBtn').disabled = !isMgr();
  $('#importBtn').disabled = !isMgr();
  const pub = $('#topPublish');
  const nothing = d.published && !d.dirty;
  const blocked = d.kpi.gaps > 0 || d.kpi.pending > 0 || (d.kpi.toInform || 0) > 0;   // W5：结果落在这一周的单都处理完才能发布；改到下周或以后的不挡
  pub.disabled = !isMgr() || nothing || blocked;
  pub.textContent = nothing ? `已发布 V${d.pubVer}` : `发布 V${d.ver}`;
  pub.title = !isMgr() ? '只有店长可以发布' : nothing ? '没有新的改动' : blocked ? `这一周的单还没处理完：缺口 ${d.kpi.gaps} 个、等顾客选这周时间的 ${d.kpi.pending} 条，都处理完才能发布（改到下周或以后的不挡发布）` : '发布前请核对名单和特殊情况';
  if (S.view === 'dashboard' && S.confirmMode) { renderConfirmView(); return; }
  ({ desk: renderDesk, agent: renderAgent, dashboard: renderDashboard, gaps: renderGaps, notices: renderNotices, log: renderTrail, imports: renderImports, metrics: renderMetrics })[S.view]();
}
/* 智能体首页不需要手动导入和 AI 侧栏，这两个按钮只在手动模式里出现 */
function topButtons() {
  const manual = S.view !== 'agent' && S.view !== 'desk' && S.view !== 'metrics';
  $('#importBtn').hidden = !manual;
  $('#aiTopBtn').hidden = true;
  $('#topPublish').hidden = !isMgr() || S.view === 'dashboard' || S.view === 'metrics';
}
function applyNav() {
  const mgr = isMgr();
  $('#navDesk').hidden = mgr;
  $('#navDashboard').hidden = !mgr;
  $('#navLog').hidden = !mgr;
  $('#navMetrics').hidden = !mgr;
  $('#navAgent').hidden = !mgr;
  $('#navGapsItem').hidden = true;
  $('#navNoticesItem').hidden = true;
  $('#navImports').hidden = true;
  $('#navManual').hidden = true;
}
function go(view) {
  S.view = view;
  if (view === 'dashboard') S.confirmMode = false;
  if (view === 'metrics') MX.data = null;      // 每次进来都重新算，拿到最新的决定
  $$('#nav .nav-item').forEach((x) => x.classList.toggle('active', x.dataset.view === view));
  if (S.data) render(); else renderEmpty(S.emptyMsg || '');
  window.scrollTo(0, 0);
}

/* ---------------- 工作台 ---------------- */
/* 一律写具体日期，不写“本周” */
function weekText(d) {
  const days = (d && d.days) || [];
  return days.length ? `${days[0].date.slice(5)} 至 ${days[days.length - 1].date.slice(5)}` : '';
}
function nextStep(d) {
  if (d.kpi.gaps > 0) return { cls: '', text: `<b>${d.kpi.gaps} 张预约还没排上</b>。处理建议已经放进“排班智能体”的“待你确认”。`, btn: isMgr() ? '去处理' : '', go: 'agent' };
  if (d.kpi.pending > 0) return { cls: '', text: `<b>${d.kpi.pending} 条改约</b>在等顾客选这一周的时间；客服记下后才能发布。`, btn: '' };
  if ((d.kpi.toInform || 0) > 0) return { cls: '', text: `<b>${d.kpi.toInform} 位顾客</b>已经排进这一周（上周顺延来的 / 加急），客服还没告诉他们确切时间；客服告诉顾客、记下顾客说可以，你核对后才能发布。`, btn: '' };
  if ((d.kpi.deskUnacked || 0) > 0 && (!d.published || d.dirty)) return { cls: '', text: `<b>客服记下的 ${d.kpi.deskUnacked} 单</b>等你确认：在“排班智能体”的“待你确认”里一件件同意或驳回（驳回的退回给客服重新处理），也可以在下面点“全部确认”。都确认后才能发布。`, btn: isMgr() ? '去确认' : '', go: 'agent' };
  if (!d.published || d.dirty) return { cls: '', text: `<b>V${d.ver} 草稿还没发布</b>，发布后员工才能看到。`, btn: isMgr() ? `发布 V${d.ver}` : '', pub: true };
  return { cls: 'ok', text: `<b>已发布 V${d.pubVer}</b>，${weekText(d)} 的排班已生效。临时有变动，到“排班智能体”直接说。` };
}
function renderDashboard() {
  const d = S.data;
  const maxH = Math.max(...d.staff.map((s) => s.hours), 0);
  const ns = nextStep(d);
  const kpi = [
    { icon: ICON.cal, label: weekText(d) + ' 预约', value: d.kpi.total, unit: '张', hint: '按先约先得排入' },
    { icon: ICON.ok, label: '已排定', value: d.kpi.assigned, unit: '张', key: (d.kpi.carried || d.kpi.waitlist || d.kpi.cancelled) ? 'carried' : '', more: '点开看是哪几单 ›', hint: `待顾客确认 ${d.kpi.pending}${d.kpi.waitlist ? ' · 候补 ' + d.kpi.waitlist : ''}${d.kpi.carried ? ' · 已顺延下周 ' + d.kpi.carried : ''}${d.kpi.cancelled ? ' · 已取消 ' + d.kpi.cancelled : ''}` },
    { icon: ICON.warn, label: '待处理缺口', value: d.kpi.gaps, unit: '单', hint: d.kpi.gaps ? '排不上的预约' : '全部已安排', alert: d.kpi.gaps > 0 },
    { icon: ICON.clock, label: '最高周工时', value: maxH, unit: 'h', hint: `上限 ${(d.settings && d.settings.weekCap) || 44} 小时` },
  ];
  const counts = {};
  d.appointments.forEach((a) => { counts[a.date] = (counts[a.date] || 0) + 1; });
  const svc = (s) => /听力师|验配师/.test(s.role);
  $('#viewRoot').innerHTML = `
    <div class="notice-bar ${ns.cls}">${ns.cls ? ICON.ok : ICON.warn}<span>${ns.text}</span>${ns.btn ? `<button class="btn ${ns.pub ? 'primary' : 'ghost'} sm" id="nsBtn">${ns.btn}</button>` : ''}</div>
    <section class="kpi-grid">
      ${kpi.map((k) => `<div class="kpi ${k.alert ? 'alert' : ''} ${k.key ? 'kpi-click' : ''}" ${k.key ? `data-kpi="${k.key}" title="${esc(k.more)}"` : ''}><div class="kpi-ico">${k.icon}</div><div><div class="label">${k.label}</div><div class="value num">${k.value}<em>${k.unit}</em></div><div class="hint">${esc(k.hint)}</div>${k.key ? `<div class="kpi-more">${esc(k.more)}</div>` : ''}</div></div>`).join('')}
    </section>
    <div class="dash-grid no-ai">
      <div class="dash-main">
      <section class="card board-card">
        <div class="card-head">
          <div><h3>${esc(weekText(d))} 班表</h3><div class="sub">点格子查看当天全部预约；班次和分配都由排班程序算出</div></div>
          <div class="legend"><span><i style="background:var(--teal-soft)"></i>全班</span><span><i style="background:var(--blue-soft)"></i>早班</span><span><i style="background:var(--violet-soft)"></i>中班</span><span><i style="background:#f1f3f5"></i>休息</span><span><i style="background:var(--amber-soft)"></i>待顾客确认</span></div>
        </div>
        <div class="board-wrap">
          <table class="board">
            <thead><tr><th>员工</th>${d.days.map((x) => `<th>${esc(x.wd)} <small>${esc(x.date.slice(5))} · ${counts[x.date] || 0} 张</small>${x.holiday ? `<small class="holiday">公众假期：${esc(x.holiday)}</small>` : ''}</th>`).join('')}</tr></thead>
            <tbody>
              ${d.staff.map((s) => `
                <tr class="${svc(s) ? '' : 'nosvc'}">
                  <td><div class="who"><div class="avatar">${esc(s.id.slice(1))}</div><div><b>${esc(s.id)}</b><i>${esc(s.role)}</i><div class="hrs num">${s.hours} h</div></div></div></td>
                  ${d.days.map((x) => {
                    const c = d.board[x.date][s.id];
                    const shown = c.appts.slice(0, 3);
                    return `<td><div class="cell" data-cell="${esc(x.date)}" data-staff="${esc(s.id)}">
                      <div class="cell-top"><span class="shift ${SHIFT_CLASS[c.shift] || 'off'}">${esc(c.shift)}</span>${c.leave ? `<span class="shift leave">${esc(c.leave)}</span>` : ''}${c.appts.length ? `<span class="cnt">${c.appts.length} 张</span>` : ''}</div>
                      ${shown.length ? `<ul class="items">${shown.map((a) => `<li class="item ${a.res === '待顾客确认' ? 'wait' : ''} ${a.carry ? 'carry' : ''}" title="${esc(a.id + ' ' + a.occ + ' ' + a.proj + (a.carry ? '\n' + a.carry : ''))}"><b>${esc(a.occ.split('–')[0])}</b>${a.carry ? '<span class="carry-tag">上周</span>' : ''}${esc(a.proj)}</li>`).join('')}</ul>` : ''}
                      ${c.appts.length > 3 ? `<div class="more">+${c.appts.length - 3} 张</div>` : ''}
                    </div></td>`;
                  }).join('')}
                </tr>`).join('')}
            </tbody>
          </table>
        </div>
        <div class="board-foot"><span>周一到周五 ${esc(d.closing.weekday)} 关门 · 周六 ${esc(d.closing.sat)} 关门 · 9 项规则由程序检查</span><span>${esc(d.status)}</span></div>
      </section>
      ${dashRecords(d)}
      </div>
    </div>
`;
  $$('#viewRoot [data-cell]').forEach((el) => el.addEventListener('click', () => openDrawer(el.dataset.cell, el.dataset.staff)));
  $$('#viewRoot [data-go]').forEach((el) => el.addEventListener('click', () => go(el.dataset.go)));
  const nb = $('#nsBtn'); if (nb) nb.addEventListener('click', () => (ns.pub ? openPublish() : ns.go === 'ack' ? (($('#deskDoneMain') || {}).scrollIntoView || (() => {})).call($('#deskDoneMain'), { behavior: 'smooth' }) : go(ns.go)));
  bindReject('#deskDoneMain'); bindAck('#deskDoneMain');
  $$('#viewRoot [data-kpi="carried"]').forEach((el) => el.addEventListener('click', () => openCarried(d)));
  initAgentRail();
}

function agentRailShell() {
  return `<aside class="agent-rail-wrap">
    <div class="card ai-card agent-rail" id="wsRail">
      <div id="agHead"></div>
      <div id="agTodo"></div>
      <div id="agFlow" class="ag-flow"></div>
      <div id="agAsk"></div>
      <div id="agResult" hidden></div>
      <div id="agDone"></div>
    </div>
    <div id="agCompose" class="ag-compose rail-compose"></div>
  </aside>`;
}

/* ---------------- AI 对话 ---------------- */
function aiPanel() {
  const src = [...S.chat].reverse().find((m) => m.nl && m.nl.source);
  return `
    <aside class="card ai-card ${S.aiExpanded ? 'expanded' : ''}">
      <div class="ai-head">
        <div class="ai-title"><div class="ai-orb">AI</div><div><h3>AI 调度助手</h3><div class="sub">说一句变动，程序算方案，您来拍板</div></div></div>
        <div style="display:flex;gap:6px;align-items:center">${S.llm && S.llm.on ? `<span class="tag" title="${esc(S.llm.model || '')}">已接 ${esc(S.llm.provider)}</span>` : '<span class="tag warn" title="启动时没有填大模型 Key">大模型未接入</span>'}
          <button class="icon-btn" id="aiClear" type="button" title="清空对话">${ICON.close}</button>
          <button class="icon-btn" id="aiExpand" type="button" title="放大">${ICON.expand}</button></div>
      </div>
      <div class="ai-thread" id="aiThread">${threadHtml()}</div>
      <div class="ai-compose">
        <div class="chips">
          <button class="chip" data-example="E02 周四全天请假">E02 周四请假</button>
          <button class="chip" data-example="A0037 迟到 20 分钟">A0037 迟到 20 分钟</button>
          <button class="chip" data-example="周三 14:00 新增复测">周三 14:00 加复测</button>
          <button class="chip" data-example="W01 周五不能用">W01 周五不可用</button>
        </div>
        <div class="compose-row">
          <textarea class="ai-input" id="aiText" rows="1" placeholder="${isMgr() ? '例如：E01 周四全天请假' : '只有店长可以发起临时变动'}" ${isMgr() ? '' : 'disabled'}></textarea>
          <button class="btn primary icon" id="aiRun" type="button" title="发送" ${isMgr() ? '' : 'disabled'}>${ICON.send}</button>
        </div>
        <div class="compose-hint">回车发送，Shift+回车换行 · 方案只写入草稿，发布后才生效</div>
      </div>
    </aside>`;
}
function threadHtml() {
  if (!S.chat.length && !S.aiBusy) {
    return `<div class="ai-welcome"><div class="ai-orb" style="margin:0 auto">AI</div><b>直接说一句，我来帮您重排</b>请假、迟到、超时、加单、工位坏了都可以。<br>大模型只负责听懂，排班和规则检查由程序完成。<div class="ai-steps"><span>① 听懂</span><span>② 程序算方案</span><span>③ 您确认</span></div></div>`;
  }
  const lastPlan = S.chat.map((m, i) => (m.nl && m.nl.plans && m.nl.plans.length ? i : -1)).filter((i) => i >= 0).pop();
  return S.chat.map((m, i) => {
    if (m.r === 'u') return `<div class="msg u"><div class="bubble">${esc(m.text)}</div></div>`;
    if (m.r === 'sys') return `<div class="msg sys"><div class="bubble">${esc(m.text)}</div></div>`;
    if (m.r === 'err') return `<div class="msg err"><div class="who-line">AI 助手</div><div class="bubble">${esc(m.text)}</div></div>`;
    return `<div class="msg a"><div class="who-line">AI 助手${m.nl && m.nl.source ? ' · ' + esc(m.nl.source) : ''}</div><div class="bubble rich">${nlHtml(m.nl, i, i === lastPlan && !m.applied)}</div></div>`;
  }).join('') + (S.aiBusy ? `<div class="msg a"><div class="who-line">AI 助手</div><div class="bubble">正在理解并计算方案…</div></div>` : '');
}
function nlHtml(r, idx, live) {
  const it = (r && r.intent) || {};
  const bits = [it.staff, it.date ? slot(it.date) : null, it.part, it.time, it.project, it.appointment, it.minutes ? it.minutes + ' 分钟' : null, it.room].filter(Boolean);
  const head = `<div class="parse-line"><span class="k">${esc(ACTION_LABEL[it.action] || it.action || '未识别')}</span>${bits.map((b) => `<span>${esc(b)}</span>`).join('')}</div>`;
  const note = r.llmNote ? `<div class="llm-note">大模型这次没用上：${esc(r.llmNote)}。下面是本地规则的结果。</div>` : '';
  if (r.need) {
    const lastMsg = idx === S.chat.length - 1;
    const quick = (r.quick || []).length && lastMsg && isMgr()
      ? `<div class="quick-row">${r.quick.map((q) => `<button class="btn ${q.rec ? 'primary' : 'ghost'} sm" data-quick="${esc(q.say)}">${esc(q.label)}</button>`).join('')}</div>` : '';
    return note + head + (r.judge ? `<div class="judge">${esc(r.judge)}</div>` : esc(r.clarify || '信息不全，请补充一下。')) + quick;
  }
  const plans = r.plans || [];
  if (!plans.length) return note + head + esc((r.output || '').split('\n').slice(-2).join(' ') || '没有算出方案。');
  const hasRec = plans.some((p) => 'rec' in p);
  const min = Math.min(...plans.map((p) => p.cost));
  const isRec = (p) => (hasRec ? !!p.rec : p.cost === min);
  const verify = r.verify ? `<div class="verify ${/不推荐任何一个|不能保证/.test(r.verify) ? 'warn' : ''}"><b>${/不推荐任何一个|不能保证/.test(r.verify) ? '检验没通过' : '✓ 已检验'}</b>${esc(r.verify)}</div>` : '';
  return note + head + `我理解的是：<b>${esc(ACTION_LABEL[it.action] || '')}</b>。程序算出 ${plans.length} 个方案：` +
    plans.map((p) => `
      <div class="plan ${isRec(p) ? 'rec' : ''} ${p.bad ? 'bad' : ''}">
        <div class="plan-top"><span class="plan-key">${esc(p.key)}</span><span class="plan-cost">${p.money ? esc(p.money.split('（')[0]) : '约 S$' + p.cost}${p.weight != null ? ' · 权重 ' + p.weight : ''}</span>${isRec(p) ? '<span class="tag">推荐 · 最低成本</span>' : ''}${p.bad ? '<span class="tag warn">违反硬规则</span>' : ''}</div>
        <div class="plan-content">${esc(p.content.replace(/；?违反硬规则：[^。]+/, ''))}</div>
        ${p.bad ? `<div class="plan-note">会违反：${esc(p.bad)}，不建议采用</div>` : ''}
        ${p.consent ? '<div class="plan-note">这个方案要改员工班次，请先征得员工同意</div>' : ''}
        ${live && isMgr() ? `<button class="btn ${isRec(p) ? 'primary' : 'ghost'} sm" style="width:100%" data-plan="${esc(p.key)}" data-msg="${idx}">采用方案 ${esc(p.key)}</button>` : ''}
      </div>`).join('') + verify + (r.stab ? `<div class="verify stab"><b>稳不稳</b>${esc(r.stab)}</div>` : '') + (live ? '' : `<div class="hint">${r.appliedPlan ? '已采用方案 ' + esc(r.appliedPlan) : '已有更新的方案，这一组不能再采用'}</div>`);
}
function bindAi() {
  $$('#viewRoot [data-example]').forEach((el) => el.addEventListener('click', () => { const t = $('#aiText'); if (t && !t.disabled) { t.value = el.dataset.example; t.focus(); } }));
  const run = $('#aiRun'); if (run) run.addEventListener('click', runNl);
  const ta = $('#aiText');
  if (ta) ta.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); runNl(); } });
  const ex = $('#aiExpand'); if (ex) ex.addEventListener('click', () => toggleAi());
  const cl = $('#aiClear'); if (cl) cl.addEventListener('click', () => { S.chat = []; saveChat(); refreshThread(); });
  $$('#aiThread [data-plan]').forEach((el) => el.addEventListener('click', () => applyNlPlan(el.dataset.plan, +el.dataset.msg)));
  $$('#aiThread [data-quick]').forEach((el) => el.addEventListener('click', () => { const t = $('#aiText'); if (t) { t.value = el.dataset.quick; runNl(); } }));
  const th = $('#aiThread'); if (th) th.scrollTop = th.scrollHeight;
}
function refreshThread() {
  const th = $('#aiThread'); if (!th) return;
  th.innerHTML = threadHtml();
  $$('#aiThread [data-plan]').forEach((el) => el.addEventListener('click', () => applyNlPlan(el.dataset.plan, +el.dataset.msg)));
  $$('#aiThread [data-quick]').forEach((el) => el.addEventListener('click', () => { const t = $('#aiText'); if (t) { t.value = el.dataset.quick; runNl(); } }));
  th.scrollTop = th.scrollHeight;
}
async function runNl() {
  if (!isMgr()) return toast('只有店长可以发起临时变动', true);
  if (S.aiBusy) return;
  const ta = $('#aiText');
  const text = (ta?.value || '').trim();
  if (!text) return toast('先说一句要改什么', true);
  ta.value = '';
  // 上一轮是在追问缺的信息，就把上一句和这一句合起来再理解（简单的上下文）
  const lastA = [...S.chat].reverse().find((m) => m.r === 'a' || m.r === 'err');
  const lastU = [...S.chat].reverse().find((m) => m.r === 'u');
  // 新的一句里自己就带着“请假/迟到/新增…”这类动作，说明是新的一件事，不再拼上一句
  // 只说“上午请假”“20 分钟”这类补充、没带员工/预约/工位编号的，算补充上一句（例如回答“E03 周五晚点到”的追问）
  const isNew = /请假|休假|迟到|超时|拖堂|新增|加约|加一个|不可用|坏了|维修中/.test(text) && /E\d{2}|A\d{4}|W\d{2}/i.test(text);
  const say = !isNew && lastA && lastA.nl && lastA.nl.need && lastU ? (lastU.say || lastU.text) + '；' + text : text;
  S.chat.push({ r: 'u', text, say });
  S.aiBusy = true;
  refreshThread();
  try {
    const { data } = await post('/api/nl', { store: S.store, text: say });
    if (!data.ok && !data.need) throw new Error(data.error || data.output || '解析失败');
    S.chat.push({ r: 'a', nl: data });
  } catch (e) {
    S.chat.push({ r: 'err', text: e.message });
  } finally {
    S.aiBusy = false;
    saveChat();
    if (S.view === 'dashboard') refreshThread();
  }
}
function applyNlPlan(plan, idx) {
  if (!isMgr()) return toast('只有店长可以采用方案', true);
  const m = S.chat[idx];
  const p = (m?.nl?.plans || []).find((x) => x.key === plan);
  confirmDialog(`确认采用方案 ${plan}`,
    `${p ? esc(p.content) : ''}<br><br>采用后只写入草稿，发布后才生效${p?.consent ? '。<b>这个方案要改员工班次，请确认员工已经同意。</b>' : '。'}`,
    async () => {
      const { data } = await post('/api/nl/apply', { store: S.store, plan });
      if (!data.ok) throw new Error(data.error || data.output || '写入失败');
      closeModal();
      if (m) { m.applied = true; m.nl.appliedPlan = plan; }
      const line = (data.output || '').split('\n')[0] || `已采用方案 ${plan}`;
      S.chat.push({ r: 'sys', text: line + '\n发布后才生效。' });
      saveChat();
      toast('已写入草稿，发布后生效');
      await load();
    });
}
function toggleAi(force) {
  const card = $('.ai-card');
  if (!card) return;
  const open = typeof force === 'boolean' ? force : !card.classList.contains('expanded');
  card.classList.toggle('expanded', open);
  $('#aiBackdrop').classList.toggle('show', open);
  document.body.style.overflow = open ? 'hidden' : '';
  S.aiExpanded = open;
  const th = $('#aiThread'); if (th) th.scrollTop = th.scrollHeight;
  if (open) setTimeout(() => { const t = $('#aiText'); if (t && !t.disabled) t.focus(); }, 30);
}

/* ---------------- 缺口 ---------------- */
function parseGaps(text) {
  const out = {};
  String(text).split('\n■ ').forEach((blk, i) => {
    if (i === 0 && !blk.startsWith('■')) return;
    const lines = blk.replace(/^■\s*/, '').split('\n');
    const id = (lines[0].match(/^(\S+)/) || [])[1];
    if (!id) return;
    const g = { head: lines[0].trim(), reason: '', rows: [], opts: [] };
    lines.forEach((l) => {
      let m;
      if ((m = l.match(/^\s+排不上的原因：(.+)$/))) g.reason = m[1];
      else if ((m = l.match(/^\s+- (.+?)：(可行|不可行|需问企业)；成本 ([^。（]+)(?:（(.+?)）)?(\s+← 推荐)?。依据：(.+)$/))) g.rows.push({ kind: m[1], ok: m[2], cost: m[3], calc: m[4] || '', rec: !!m[5], why: m[6] });
      else if ((m = l.match(/^\s+(r[123]|keep|later|next|ask|skip|back)\s+(.+)$/))) g.opts.push({ key: m[1], text: m[2].replace(/\s*←\s*推荐.*$/, '').trim(), rec: l.includes('推荐') });
    });
    out[id] = g;
  });
  return out;
}
/* 上周顺延来的一单：从哪来、为什么顺延、顾客要求什么（没提就写原来的要求）、这一周排上没有 */
function carryBox(ci) {
  if (!ci || !ci.from) return '';
  return `<dl class="carry-box"><div><dt>从哪来</dt><dd>上一周的 ${esc(ci.from)}（原约 ${esc(ci.fromAt)}）${ci.count > 1 ? `，已经是第 ${ci.count} 次顺延` : ''}</dd></div>
    <div><dt>为什么顺延</dt><dd>${esc(ci.why)}</dd></div>
    <div><dt>顾客的要求</dt><dd>${esc(ci.ask)}</dd></div>
    <div><dt>这一周</dt><dd class="${ci.state === 'ok' ? 'ok' : ci.state === 'gap' ? 'bad' : ''}">${esc(ci.result)}</dd></div></dl>`;
}
function carriedInCard(d) {
  const L = d.carriedIn || [];
  if (!L.length) return '';
  const ok = L.filter((x) => x.state === 'ok').length, gap = L.filter((x) => x.state === 'gap').length;
  return `<section class="card carried-in"><div class="card-head"><div><h3>上一周顺延来的顾客（${L.length} 位）</h3>
    <div class="sub">已排上 ${ok} 位${gap ? `，${gap} 位没排上、进了这一周的缺口` : ''}。每位都写着为什么顺延、顾客要求什么</div></div></div>
    <div class="table-wrap"><table class="carry-table"><thead><tr><th>这一周</th><th>从哪来</th><th>为什么顺延</th><th>顾客的要求</th><th>结果</th></tr></thead><tbody>
    ${L.map((x) => `<tr><td><b>${esc(x.id)}</b><br>顾客 ${esc(x.customer)}<br>${esc(x.proj)}</td><td>${esc(x.from)}<br>${esc(x.fromAt)}${x.count > 1 ? `<br>第 ${x.count} 次顺延` : ''}</td><td>${esc(x.why)}</td><td>${esc(x.ask)}</td>
      <td class="${x.state === 'ok' ? 'ok' : x.state === 'gap' ? 'bad' : ''}">${esc(x.result)}</td></tr>`).join('')}</tbody></table></div></section>`;
}
async function renderGaps() {
  const d = S.data;
  $('#viewRoot').innerHTML = `
    <div class="view-head"><div><h2>逐单处理</h2><p>按登记先后排列。程序比较改人、叫回、延时、借人、改约，推荐成本最低的做法；店长选定后才写入草稿。</p></div>
      <span class="status ${d.kpi.gaps ? 'warn' : ''}">${d.kpi.gaps} 单待处理</span></div>
    ${carriedInCard(d)}
    <div class="gap-list" id="gapList">${d.gaps.length ? '<div class="loading">正在计算每单的处理方案…</div>' : `<section class="card"><div class="empty"><b>没有待处理缺口</b>这周的预约都已经有归属。</div></section>`}</div>
    ${(d.waitlist || []).length ? '<div class="gap-list" id="waitList"><div class="loading">正在看候补的原时段…</div></div>' : ''}`;
  if (!d.gaps.length && !(d.waitlist || []).length) return;
  try {
    if (!S.gapText) S.gapText = (await api('/api/gaps?store=' + encodeURIComponent(S.store))).output;
  } catch (e) { $('#gapList').innerHTML = `<div class="need">${esc(e.message)}</div>`; return; }
  if (S.view !== 'gaps') return;
  const G = parseGaps(S.gapText);
  if ((d.waitlist || []).length) {
    $('#waitList').innerHTML = `<div class="hint" style="margin:4px 0 8px">候补 ${d.waitlist.length} 单：给的几个时间顾客都不行，但愿意等原来约的那个时间——那个时间一有人取消、空出来，就先排回给他（客服再问一次）。不算缺口，不挡发布。</div>` + d.waitlist.map((g) => {
      const p = G[g.id] || { opts: [] };
      const ready = p.opts.some((o) => o.key === 'back');
      const closed = p.opts.some((o) => o.key === 'next');
      return `<article class="gap-card"><div class="gap-top"><div class="g-main">
        <h4>${esc(g.id)} · 候补 ${esc(g.wd)} ${esc(g.occ)} · ${esc(g.proj)}</h4>
        <div class="g-why">${closed ? '原来那天是公众假期，门店闭店，候补等不到；建议顺延到下周（客服再问顾客一次）' : ready ? '原时段现在空出来了，可以排回去（排回后客服再跟顾客确认一次）' : '原时段还是满的，继续候补'}</div>
        <div class="g-meta"><span>顾客 ${esc(g.customer)}</span></div></div></div>
        <div class="opts">${p.opts.map((o) => `<div class="opt ${o.rec ? 'rec' : ''}"><div class="opt-key">${o.key === 'back' ? '↩' : o.key === 'next' ? '下周' : '—'}</div>
          <div class="opt-main">${o.key === 'skip' ? '这单不接（顾客不再候补）' : esc(o.text)}${o.rec ? '<span class="rec-tag">推荐</span>' : ''}</div>
          <button class="btn ${o.rec ? 'primary' : 'ghost'} sm" data-gap="${esc(g.id)}" data-choice="${esc(o.key)}" ${isMgr() ? '' : 'disabled'}>${o.key === 'skip' ? '确认不接' : o.key === 'next' ? '顺延下周' : '排回去'}</button></div>`).join('')}</div></article>`;
    }).join('');
  }
  if (!d.gaps.length) { $$('#waitList [data-choice]').forEach((el) => el.addEventListener('click', () => { const g = G[el.dataset.gap]; chooseGap(el.dataset.gap, el.dataset.choice, g ? g.opts : []); })); return; }
  $('#gapList').innerHTML = d.gaps.map((g) => {
    const p = G[g.id] || { rows: [], opts: [] };
    return `<article class="gap-card">
      <div class="gap-top"><div class="g-main">
        <h4>${esc(g.id)} · ${esc(g.wd)} ${esc(g.occ)} · ${esc(g.proj)}${g.carry ? '<span class="carry-tag">上周顺延</span>' : ''}</h4>
        ${g.carryInfo && g.carryInfo.from ? carryBox(g.carryInfo) : g.carry ? `<div class="carry-line">↩ ${esc(g.carry)}</div>` : ''}
        ${g.pref && !(g.carryInfo && g.carryInfo.from) ? `<div class="carry-line">顾客说方便：${esc(g.pref)}（只在这个时间里找）</div>` : ''}
        <div class="g-why">排不上的原因：${esc(p.reason || g.why)}</div>
        <div class="g-meta"><span>顾客 ${esc(g.customer)}</span>${p.rows.map((r) => `<span>${esc(r.kind)}：${esc(r.ok)}</span>`).join('')}</div>
        ${p.rows.length ? `<details class="why" style="margin-top:8px"><summary>为什么这样推荐 ›</summary><ul class="why-list">${p.rows.map((r) => `<li><span class="${r.ok === '可行' ? 'ok' : 'no'}">${esc(r.kind)} · ${esc(r.ok)} · 成本 ${esc(r.cost)}${r.rec ? ' · 推荐' : ''}</span><br>${esc(r.why)}</li>`).join('')}</ul></details>` : ''}
      </div></div>
      <div class="opts">${p.opts.map((o) => `
        <div class="opt ${o.rec ? 'rec' : ''}"><div class="opt-key">${o.key === 'skip' ? '—' : o.key === 'next' ? '下周' : o.key === 'later' ? '以后' : o.key === 'ask' ? '问顾客' : /^r\d$/.test(o.key) ? '改约' : esc(o.key.toUpperCase())}</div>
          <div class="opt-main">${o.key === 'skip' ? '这单不接（客服已联系顾客，顾客要取消）' : esc(o.text)}${o.rec ? '<span class="rec-tag">推荐</span>' : ''}</div>
          <button class="btn ${o.rec ? 'primary' : 'ghost'} sm" data-gap="${esc(g.id)}" data-choice="${esc(o.key)}" ${isMgr() ? '' : 'disabled'}>${o.key === 'skip' ? '确认不接' : '选这个'}</button></div>`).join('') || '<div class="hint">没有算出方案，请刷新再试。</div>'}
      </div></article>`;
  }).join('');
  $$('#gapList [data-choice], #waitList [data-choice]').forEach((el) => el.addEventListener('click', () => {
    const g = G[el.dataset.gap]; chooseGap(el.dataset.gap, el.dataset.choice, g ? g.opts : []);
  }));
}
function chooseGap(id, choice, opts) {
  const o = opts.find((x) => x.key === choice);
  const rb = /^r\d$/.test(choice) ? '<br>这一步只是交给客服：客服把这几个时段发给顾客挑，先为第 1 个留位；顾客同意了，客服记下就排进草稿。' : '';
  const tail = choice === 'later' ? '顾客已经跟客服说过这个时间方便，确认后直接排，不用再等顾客回复（那周预约表还没导入的，先记下，导入后再排）；客服再告诉顾客一声。'
    : choice === 'ask' ? '客服问顾客哪些时间方便；顾客说了，客服记下，程序当场查，能约就直接排。'
    : choice === 'skip' || choice === 'keep' ? '' : '要等客服问过顾客、顾客同意后才排上。';
  confirmDialog(`确认处理 ${id}`, `${choice === 'skip' ? '这单不接：请先确认客服已经联系过顾客、顾客同意取消。之后这张预约标为“已取消”，不再算缺口。' : choice === 'next' ? esc(o?.text || '') + '<br>这单这周不排；客服问过顾客、顾客同意后，记进顺延清单，下周导入预约表时自动加进去。' : choice === 'ask' ? '交给客服问顾客哪些时间方便。' : esc(o?.text || '')}${rb}<br><br>只写入草稿，发布后才生效。${tail}`, async () => {
    const { data } = await post('/api/resolve', { store: S.store, id, choice });
    if (!data.ok) throw new Error(data.error || data.output || '处理失败');
    closeModal();
    toast('已写入草稿，发布后生效');
    await load();
  });
}

/* ---------------- 通知 ---------------- */
function noticeOpts(n) { return (n.opts && n.opts.length) ? n.opts : [n.to]; }
function noticeText(n) {
  if (n.text) return n.text;          // 通知文字由程序生成（和客服助手、命令行同一套）
  const o = noticeOpts(n);
  if (n.kind === 'inform') return `您好！${n.why || '之前和您约好改到这一周'}，您的${n.proj}已经排好：${slot(o[0])}。到时见；如果这个时间不方便，请告诉我们。`;
  if (n.kind === 'back') return `您好！您之前候补的${slot(o[0])}的${n.proj}预约，现在有位置了。请问您还方便按这个时间来吗？方便的话回复确认即可。`;
  if (n.kind === 'next' && n.pref) return `您好！您原定于${slot(n.from)}的${n.proj}预约这周排不开，非常抱歉。您说${n.pref}方便，我们为您约在：${slot(o[0])}，可以吗？方便的话回复确认即可。给您带来不便，敬请谅解。`;
  if (n.kind === 'next' && n.checked) return `您好！您原定于${slot(n.from)}的${n.proj}预约，因为这周门店实在排不开，非常抱歉。下周的班表已经排好，我们核实过 ${slot(o[0])} 有空位，为您改到这个时间可以吗？方便的话回复确认即可。给您带来不便，敬请谅解。`;
  if (n.kind === 'next') return `您好！您原定于${slot(n.from)}的${n.proj}预约，因为这周门店实在排不开，非常抱歉。想和您商量改到下周：下周的班表还没排出来，您同意的话，我们会尽量安排在下周同一时间（${slot(o[0])}），班表排好后再告诉您确切时间。给您带来不便，敬请谅解。`;
  const body = o.length === 1 ? `我们建议改到${slot(o[0])}。` : `下面几个时间您看哪个方便：${o.map((x, i) => `${i + 1}. ${slot(x)}`).join('；')}。`;
  if (n.noWait) return `您好！您原定于${slot(n.from)}的${n.proj}预约，那天是公众假期，门店休息，非常抱歉。${body}如果都不方便，我们也可以为您改到下周同一时间。给您带来不便，敬请谅解。`;
  return `您好！您原定于${slot(n.from)}的${n.proj}预约，因门店人手安排需要调整，非常抱歉。${body}如果都不方便，我们可以为您候补原来的时间，一有空位就第一时间通知您。给您带来不便，敬请谅解。`;
}
function rejNote(n) {
  const r = n.rejected;
  const ds = n.declinedSlots || [];
  return (r ? `<div class="rej-note">店长驳回，请重新联系顾客：${esc(r.reason)}${r.advice ? '；建议：' + esc(r.advice) : ''}</div>` : '') +
    (ds.length ? `<div class="hint">这些时间不再给顾客（店长驳回过 / 顾客拒绝过）：${ds.map(esc).join('、')}</div>` : '');
}
function noticeRoute(n) { return noticeRoute0(n) + rejNote(n); }
function noticeRoute0(n) {
  const o = noticeOpts(n);
  if (n.kind === 'back') return `<b>候补</b><span class="arrow">→</span><b>${esc(slot(o[0]))}</b><span>· ${esc(n.proj)} · 原时段空出来了</span>`;
  if (n.kind === 'ask') return `<b>${esc(slot(n.from))}</b><span class="arrow">→</span><b>问顾客哪些时间方便</b><span>· ${esc(n.proj)} · 这周排不开</span>`;
  if (n.kind === 'inform') return `<b>告诉顾客时间</b><span class="arrow">→</span><b>${esc(slot(o[0]))}</b><span>· ${esc(n.proj)} · ${esc(n.why || '')}</span>`;
  if (n.kind === 'next') return `<b>${esc(slot(n.from))}</b><span class="arrow">→</span><b>${n.pref ? '' : '下周 '}${esc(slot(o[0]))}</b><span>· ${esc(n.proj)} · ${n.pref ? '按顾客说的“' + esc(n.pref) + '”约' : n.checked ? '下周班表已排好，核实过有空位' : '下周班表还没排：先问顾客同不同意，排好再告诉确切时间'}</span>`;
  return `<b>${esc(slot(n.from))}</b><span class="arrow">→</span><span class="opt-list">${o.map((x, i) => `<b>${o.length > 1 ? (i + 1) + '. ' : ''}${esc(slot(x))}</b>`).join('')}</span><span>· ${esc(n.proj)}</span>`;
}
/* 先联系、后记回复（规则 W8）：没点“已联系顾客”之前，记回复的按钮是灰的 */
/* 这一单是哪一类：客服一眼知道要问顾客什么、会有哪些按钮 */
function noticeKind(n) {
  const o = noticeOpts(n);
  const t = { ask: '问顾客哪些时间方便', inform: '告诉顾客已排好的时间', back: '候补的时间空出来了', next: '建议顺延到下周' }[n.kind]
    || (o.length > 1 ? `改约 · 给了 ${o.length} 个时段` : '改约 · 给了 1 个时段');
  return `<span class="kind-tag">${esc(t)}</span>`;
}
function replyButtons(n) {
  const o = noticeOpts(n), id = esc(n.id) + (n.src ? '" data-src="' + esc(n.src) : '');
  // 还没联系：只给“已联系顾客”一个按钮；联系上了，才出现顾客选哪个的按钮
  if (!n.sent) return `<span class="step-hint">联系上顾客之后，这里才会出现“顾客选几”的按钮</span><button class="btn primary sm" data-sent="${id}">① 已联系顾客</button>`;
  const off = '', contact = '', step = '<span class="step-hint">② 顾客怎么说：</span>';
  if (n.kind === 'ask') return `${step}<button class="btn ghost sm" data-reply="${id}" data-answer="no">顾客不约了</button><button class="btn primary sm" data-reply="${id}" data-answer="pref">顾客说了方便的时间</button>`;
  if (n.kind === 'inform') return `${step}<button class="btn ghost sm" data-reply="${id}" data-answer="pref">顾客说了别的方便时间</button><button class="btn ghost sm" data-reply="${id}" data-answer="no">顾客说这个时间不行</button><button class="btn primary sm" data-reply="${id}" data-answer="1">已告诉顾客，顾客说可以</button>`;
  if (n.kind === 'back') return `${contact}${step}<button class="btn ghost sm" data-reply="${id}" data-answer="no"${off}>顾客不来了</button><button class="btn ${n.sent ? 'primary' : 'soft'} sm" data-reply="${id}" data-answer="1"${off}>顾客还来</button>`;
  if (n.kind === 'next') return `${contact}${step}<button class="btn ghost sm" data-reply="${id}" data-answer="pref"${off}>顾客说了方便的时间</button><button class="btn ghost sm" data-reply="${id}" data-answer="no"${off}>顾客不要这个时间</button><button class="btn ${n.sent ? 'primary' : 'soft'} sm" data-reply="${id}" data-answer="1"${off}>顾客同意</button>`;
  return `${contact}${step}<button class="btn ghost sm" data-reply="${id}" data-answer="pref"${off}>顾客说了方便的时间</button><button class="btn ghost sm" data-reply="${id}" data-answer="no"${off}>都不方便</button>${n.noWait ? '<span class="step-hint" title="原来约的那天是公众假期、门店闭店，等不到原来的时间">（原来那天闭店，不能候补）</span>' : `<button class="btn ghost sm" data-reply="${id}" data-answer="wait"${off} title="候补：给的几个时间都不行，但顾客愿意等原来约的那个时间；那个时间一有人取消空出来，就先排回给他">都不方便，愿意等原来的时间（候补）</button>`}` +
    o.map((x, i) => `<button class="btn ${i === 0 && n.sent ? 'primary' : 'soft'} sm" data-reply="${id}" data-answer="${i + 1}"${off}>${o.length > 1 ? `顾客选 ${i + 1}` : '顾客同意'}</button>`).join('');
}
function noticeState(n) {
  const who = isMgr() ? '客服' : '';
  return n.sent ? `<span class="badge-ok">${who}已联系 · ${esc(n.sent.slice(11))}，等顾客回复</span>` : `<span class="badge-wait">待${who}联系顾客</span>`;
}
function incomingCard(d, desk) {
  const L = d.incoming || [];
  if (!L.length) return '';
  return `<section class="card"><div class="card-head"><div><h3>从别的周约到这周、还在等顾客回话</h3><div class="sub">顾客在哪一周回话，就在哪一周记；这里记和原来那周记是同一条，记了两边都会更新</div></div></div>
    <div class="card-body list">${L.map((n) => `<article class="notice-card">
      <div class="notice-top"><h4>${esc(n.id)} · 顾客 ${esc(n.c)} <small style="color:var(--muted)">（来自 ${esc(n.src.slice(4, 8))}-${esc(n.src.slice(8))} 那周）</small></h4></div>
      <div class="route">${noticeRoute(n)}</div>
      <div class="note-text">${esc(noticeText(n))}</div>
      ${desk ? `<div class="notice-actions">${replyButtons(n)}</div>` : '<div class="hint">等客服问顾客；顾客同意，客服记下就排进草稿。</div>'}</article>`).join('')}</div></section>`;
}

function followCard(d) {
  const w = d.waitlist || [], c = d.carriedList || [];
  if (!w.length && !c.length) return '';
  const closed = (g) => ((d.days || []).find((x) => x.date === g.date) || {}).holiday && /闭店/.test(((d.days || []).find((x) => x.date === g.date) || {}).holiday);
  const rows = w.map((g) => `<tr><td>${esc(g.id)}</td><td>顾客 ${esc(g.customer)}</td><td>${esc(g.wd)} ${esc(g.occ)} ${esc(g.proj)}</td><td><span class="badge-wait">候补</span> ${closed(g) ? '原来那天是公众假期闭店，候补等不到；智能体已建议店长改成“顺延下周”，店长确认后客服再问顾客' : '给的时间都不行，顾客愿意等原来约的这个时间；一有人取消、空出来，智能体会提醒店长排回去，客服再问顾客一次'}</td></tr>`)
    .concat(c.map((g) => `<tr><td>${esc(g.id)}</td><td>顾客 ${esc(g.customer)}</td><td>${esc(g.wd)} ${esc(g.occ)} ${esc(g.proj)}</td><td><span class="badge-wait">${g.pref ? '按偏好约到以后' : '顺延下周'}</span> ${g.to ? '目标 ' + esc(slot(g.to.includes('|') ? g.to : g.to + '|')) + '；' : ''}${esc(g.text || '')}</td></tr>`));
  return `<section class="card"><div class="card-head"><div><h3>还在跟进的顾客</h3><div class="sub">这些顾客这周没排上，但还没结束。候补 = 给的时间都不行，但愿意等原来约的时间空出来；顺延 = 改到以后那周，真正排上之前一直列在这里</div></div></div>
    <div class="card-body"><table class="log-table"><thead><tr><th style="width:80px">预约</th><th style="width:110px">顾客</th><th style="width:220px">原时间</th><th>现在的情况</th></tr></thead><tbody>${rows.join('')}</tbody></table></div></section>`;
}

/* 店长驳回客服记下的处理（W10）：客服记下就直接排了，店长看到不合适可以驳回，这单回到缺口重新出建议 */
function deskDoneHtml(L) {
  if (!L || !L.length) return '';
  const un = L.filter((r) => !r.acked);
  return `<div class="card-head"><div><h3>客服记下的处理${un.length ? ` <span class="count">${un.length}</span>` : ''}</h3><div class="sub">客服记下顾客的回复后，系统已经按记录排了（或记下等那周导入）。你看一遍：不同意的点“驳回”（退回给客服重新联系顾客，客服记下后再回来给你确认），其余点“全部确认”。全部确认后才能发布；也可以在“待你确认”里一件件处理</div></div>
      ${isMgr() && un.length ? `<button class="btn primary sm" data-ackall="1">全部确认（${un.length}）</button>` : (un.length ? '' : '<span class="badge-ok">都确认了</span>')}</div>
    ${(() => { const row = (r) => `<div class="desk-rec ${r.acked ? 'acked' : ''}"><div><b>${esc(r.id)}</b> 顾客 ${esc(r.customer)} · ${esc(r.proj)} · <b>${esc(r.result)}</b>${r.acked ? ' <span class="badge-ok">已确认</span>' : ' <span class="badge-wait">待你确认</span>'}<div class="muted">${esc(r.text)}${r.at ? ' · ' + esc(r.at.slice(5)) : ''}</div></div>
      ${isMgr() ? `<button class="btn ghost sm" data-reject="${esc(r.id)}" data-what="${esc(r.result)}">驳回</button>` : ''}</div>`;
      const ok = L.filter((r) => r.acked);
      return `<div class="card-body list">${un.map(row).join('')}${ok.length ? `<details class="acked-list"><summary>已确认 ${ok.length} 单（点开看）</summary>${ok.map(row).join('')}</details>` : ''}</div>`; })()}`;
}
function bindAck(root, after) {
  $$(root + ' [data-ackall]').forEach((el) => el.addEventListener('click', async () => {
    el.disabled = true; el.textContent = '确认中…';
    const { data } = await post('/api/desk/ack', { store: S.store });
    if (!data.ok) { el.disabled = false; return toast(data.error || '没确认成功', true); }
    toast(data.message || '已确认');
    await load();
    if (after) await after();
  }));
}
/* 店长看“已排定”之外的几单：顺延到以后、候补、取消，各是哪一单、现在怎样 */
function carriedRows(d) {
  const c = d.carriedList || [], w = d.waitlist || [], x = (d.appointments || []).filter((a) => a.res === '已取消');
  const row = (id, cu, when, tag, what) => `<tr><td><b>${esc(id)}</b></td><td>顾客 ${esc(cu)}</td><td>${esc(when)}</td><td><span class="badge-wait">${esc(tag)}</span> ${esc(what)}</td></tr>`;
  return c.map((g) => row(g.id, g.customer, `${g.wd} ${g.occ} ${g.proj}`, g.pref ? '按偏好约到以后' : '顺延下周', (g.to ? '目标 ' + slot(g.to.includes('|') ? g.to : g.to + '|') + '；' : '') + (g.text || '')))
    .concat(w.map((g) => row(g.id, g.customer, `${g.wd} ${g.occ} ${g.proj}`, '候补', '给的时间都不行，顾客愿意等原来的时间空出来')))
    .concat(x.map((a) => row(a.id, a.c, `${a.wd} ${a.occ} ${a.proj}`, '已取消', '客服联系过，顾客不约了')));
}
/* 班表下面的“记录”区：客服记下的处理（同意 / 驳回）、没排进这周班表的单。右边对话栏只放对话和待你确认 */
function dashRecords(d) {
  const rows = carriedRows(d), L = d.deskDone || [];
  if (!rows.length && !L.length) return '';
  return `<div class="dash-records">
    ${L.length ? `<section class="card" id="deskDoneMain">${deskDoneHtml(L)}</section>` : ''}
    ${rows.length ? `<section class="card"><div class="card-head"><div><h3>没排进这周班表的单 <span class="count">${rows.length}</span></h3><div class="sub">顺延到以后、候补、取消的单；不挡这一周发布，顺延的在以后那周真正排上之前一直列在这里</div></div></div>
      <div class="card-body"><table class="log-table"><thead><tr><th style="width:70px">预约</th><th style="width:90px">顾客</th><th style="width:180px">原时间</th><th>现在的情况</th></tr></thead><tbody>${rows.join('')}</tbody></table></div></section>` : ''}
  </div>`;
}
function openCarried(d) {
  const rows = carriedRows(d);
  openModal(`
    <div class="modal-head"><div><h3>这周没排进班表的 ${rows.length} 单</h3><p>不挡这一周发布：顺延的在以后那周真正排上之前一直列在这里</p></div><button class="modal-close" data-close>×</button></div>
    <div class="modal-body"><table class="log-table"><thead><tr><th style="width:70px">预约</th><th style="width:90px">顾客</th><th style="width:190px">原时间</th><th>现在的情况</th></tr></thead><tbody>${rows.join('') || '<tr><td colspan="4">没有</td></tr>'}</tbody></table></div>
    <div class="modal-foot"><button class="btn primary" data-close>知道了</button></div>`, 'wide');
}
function bindReject(root, after) {
  $$(root + ' [data-reject]').forEach((el) => el.addEventListener('click', () => {
    const id = el.dataset.reject;
    openModal(`
      <div class="modal-head"><div><h3>驳回 ${esc(id)}</h3><p>客服记下的是：${esc(el.dataset.what || '')}</p></div><button class="modal-close" data-close>×</button></div>
      <div class="modal-body"><label class="check" style="display:block">为什么驳回？客服再联系顾客时要用
        <textarea id="rejWhy" rows="2" style="width:100%;margin-top:6px" placeholder="比如：那个时间要留给老顾客；那天 E01 要去培训"></textarea></label>
        <label class="check" style="display:block;margin-top:10px">建议（可以不写）
        <textarea id="rejAdv" rows="2" style="width:100%;margin-top:6px" placeholder="比如：改到下午；先问顾客能不能下周"></textarea></label>
        <div class="confirm-note">驳回后：这单回到没处理完的状态，不能发布；程序重新找时间（你驳回的那个时间不再给），直接退回给客服重新联系顾客，通知会先跟顾客道歉。客服记下顾客的新回复后，会再出现在你的“待你确认”里。约到以后那周的，那周的那一单先撤掉。</div></div>
      <div class="modal-foot"><button class="btn ghost" data-close>取消</button><button class="btn primary" id="rejYes">确认驳回</button></div>`);
    $('#rejYes').addEventListener('click', async () => {
      const reason = ($('#rejWhy').value || '').trim();
      if (!reason) return toast('请写一句驳回的理由', true);
      $('#rejYes').disabled = true;
      const { data } = await post('/api/reject', { store: S.store, id, reason, advice: ($('#rejAdv').value || '').trim() });
      if (!data.ok) { $('#rejYes').disabled = false; return toast(data.error || data.output || '驳回没成功', true); }
      closeModal();
      toast(`已驳回 ${id}，退回给客服重新联系顾客`);
      await load();
      if (after) await after();
    });
  }));
}

function renderNotices() {
  const d = S.data;
  const desk = !isMgr();
  const recent = [...(d.noticeLog || [])].reverse();
  $('#viewRoot').innerHTML = `
    <div class="view-head"><div><h2>${desk ? '待发送的改约通知' : '改约通知进度'}</h2>
      <p>${desk ? '把通知发给顾客，顾客回复后在这里记录。顾客只称“您好”；不承诺门店没确认的事；时间以程序给出的为准。' : '改约由客服负责：客服发通知、接顾客电话，顾客同意了客服记下就排进草稿。店长这里只看进度，最后发布。'}</p></div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap"><span class="sync-tag" id="syncTag">实时同步${S.syncedAt ? ' · ' + S.syncedAt : ''}</span><span class="status ${d.notices.length ? 'warn' : ''}">${d.notices.length} 条待确认</span></div></div>
    ${desk ? '' : '<div class="notice-bar ok">' + ICON.ok + '<span>改约是客服的事：谁接顾客电话，谁记顾客选哪个时段，记下就排进草稿。你不用在这里操作，排完了到智能体首页发布。</span></div>'}
    ${desk ? `<div class="notice-bar ok">${ICON.ok}<span>想更快：到左边“客服助手”，直接说顾客怎么回复的（比如“A0044 打过电话了，顾客选第 2 个”），助手整理好你点确认就记上。</span></div>` : ''}
    <div class="list">${d.notices.length ? d.notices.map((n) => `
      <article class="notice-card">
        <div class="notice-top"><h4>${esc(n.id)} · 顾客 ${esc(n.c)}</h4>${noticeState(n)}</div>
        <div class="route">${noticeRoute(n)}</div>
        <div class="note-text">${esc(noticeText(n))}</div>
          ${desk ? `<div class="notice-actions">
          <button class="btn ghost sm" data-copy="${esc(n.id)}">复制通知</button>
          ${replyButtons(n)}
        </div>` : `<div class="hint">${n.sent ? '客服已经联系顾客，正在等顾客回复。' : '等客服联系顾客。'}</div>`}
      </article>`).join('') : `<section class="card"><div class="empty"><b>没有待确认的改约</b>${desk ? '店长处理缺口时选了“交给客服问顾客”，通知会自动出现在这里。' : '所有改约都已经处理完。'}</div></section>`}</div>
    ${incomingCard(d, desk)}
    ${!desk && (d.deskDone || []).length ? `<section class="card" id="deskDoneCard">${deskDoneHtml(d.deskDone)}</section>` : ''}
    ${followCard(d)}
    <section class="card">
      <div class="card-head"><div><h3>最近处理结果</h3><div class="sub">客服的每一步都会同步到这里，也会写进留痕记录</div></div></div>
      <div class="card-body">${recent.length ? `<table class="log-table"><thead><tr><th style="width:140px">时间</th><th>内容</th><th style="width:110px">版本</th></tr></thead><tbody>${recent.map((r) => `<tr><td class="num" style="color:var(--muted)">${esc(r['时间'])}</td><td>${esc(r['内容'])}</td><td style="color:var(--muted)">${esc(r['班表版本'])}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">还没有处理记录</div>'}</div>
    </section>`;
  $$('#viewRoot [data-copy]').forEach((el) => el.addEventListener('click', () => {
    const n = d.notices.find((x) => x.id === el.dataset.copy);
    copyText(noticeText(n)).then(() => toast('通知已复制，发给顾客或打完电话后点“已联系顾客”')).catch(() => toast('复制失败', true));
  }));
  bindNoticeButtons('#viewRoot');
  bindReject('#deskDoneCard');
  bindAck('#deskDoneCard');
}

function bindNoticeButtons(root) {
  $$(root + ' [data-sent]').forEach((el) => el.addEventListener('click', async () => {
    el.disabled = true;
    const { data } = await post('/api/notice/sent', { store: el.dataset.src || S.store, id: el.dataset.sent });
    if (!data.ok) { el.disabled = false; return toast(data.error || '记录失败', true); }
    toast('已记下：联系过顾客了。现在可以记顾客怎么说');
    await load();
  }));
  $$(root + ' [data-reply]').forEach((el) => el.addEventListener('click', () => reply(el.dataset.reply, el.dataset.answer, el.dataset.src)));
}
async function copyText(text) {
  if (navigator.clipboard?.writeText) return navigator.clipboard.writeText(text);
  const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
}
function reply(id, answer, src) {
  const n = (src ? (S.data.incoming || []).find((x) => x.id === id && x.src === src) : (S.data.notices || []).find((x) => x.id === id)) || {};
  const store = src || S.store;
  const o = noticeOpts(n), back = n.kind === 'back', nxt = n.kind === 'next';
  const pick = /^\d$/.test(answer);
  if (answer === 'pref') {
    // 顾客说了方便的时间：交给客服助手，先问清楚（哪天、几点、约不约得上）再交给程序
    S.deskPrefill = `${id} 顾客说 `;
    if (S.view !== 'desk') return go('desk');
    const ta = $('#dkText'); if (ta) { ta.value = S.deskPrefill; S.deskPrefill = ''; ta.focus(); }
    return;
  }
  if (nxt) {
    const t2 = pick ? (n.pref ? '记录顾客同意这个时间' : '记录顾客同意下周来') : '记录顾客不想等到下周';
    const b2 = pick ? `记下顾客同意：那周已经排了班就直接写进去，还没导入就在导入时加进去；不挤占那周已约好的顾客。确认记录？` : `${esc(id)} 回到这周的缺口，不再建议顺延；如果这周也排不上，再请客服和顾客商量取消。确认记录？`;
    return confirmDialog(t2, b2, async () => {
      const { data } = await post('/api/reply', { store, id, answer });
      if (!data.ok) throw new Error(data.error || data.output || '记录失败');
      closeModal(); toast('已记录，店长端会同步看到'); await load();
    });
  }
  const title = pick ? (back ? '记录顾客还来' : `记录顾客选了${o.length > 1 ? '第 ' + answer + ' 个' : '这个时间'}`) : answer === 'wait' ? '记录顾客愿意候补' : (back ? '记录顾客不来了' : '记录都不方便');
  const body = pick ? `记下 ${esc(id)} 的顾客要 <b>${esc(slot(o[+answer - 1]))}</b>？<br>记下就排进草稿，店长发布后生效。${+answer > 1 ? '<br>程序会再检查一次这个时段还空着。' : ''}`
    : answer === 'wait' ? `${esc(id)} 变成“候补”：不算缺口、不挡发布；原时段一空出来，智能体会提醒店长排回去。这几个建议的时段以后不再推荐。确认记录？`
    : back ? `${esc(id)} 会标为“已取消”。确认记录？`
    : `${esc(id)} 回到缺口，智能体会换别的做法；这几个时段以后不再推荐给这位顾客。确认记录？`;
  const done = async () => {
    const { data } = await post('/api/reply', { store, id, answer });
    if (!data.ok) throw new Error(data.error || data.output || '记录失败');
    closeModal();
    toast('已记录，店长端会同步看到');
    await load();
  };
  confirmDialog(title, body, done);
}

/* ---------------- 留痕：每版周排班表 + 预约分配 + 操作记录 ---------------- */
function catOf(r) { return r['环节'] === '发布' ? 'PUB' : (LOG_CAT[r['环节']] || ''); }
function catTag(r) { const c = catOf(r); return `<span class="cat ${c}">${c === 'PUB' ? '发布' : c ? c + ' ' + CAT_NAME[c] : esc(r['环节'])}</span>`; }
function trailNodes(t) {
  const list = [];
  t.cycles.forEach((c, ci) => {
    c.versions.forEach((v, vi) => list.push({ key: `${ci}:${vi}`, ci, vi, kind: 'ver', v, prev: vi > 0 ? c.versions[vi - 1] : null }));
    if (c.draft) list.push({ key: `${ci}:draft`, ci, kind: 'draft', v: c.draft, prev: c.versions[c.versions.length - 1] || null });
    if (c.discarded && c.discarded.length) list.push({ key: `${ci}:gone`, ci, kind: 'gone', v: { ops: c.discarded }, prev: null });
  });
  return list;
}
async function renderTrail() {
  $('#viewRoot').innerHTML = `<div class="loading">正在读取留痕…</div>`;
  try {
    if (!S.trail) S.trail = (await api('/api/trail?store=' + encodeURIComponent(S.store))).data;
  } catch (e) { $('#viewRoot').innerHTML = `<div class="need">${esc(e.message)}</div>`; return; }
  if (S.view !== 'log') return;
  const t = S.trail;
  const nodes = trailNodes(t);
  if (!nodes.find((n) => n.key === S.trailSel)) {
    const last = t.cycles.length - 1;
    const pick = nodes.find((n) => n.key === `${last}:draft`) || [...nodes].reverse().find((n) => n.kind === 'ver');
    S.trailSel = pick ? pick.key : null;
  }
  const lastCycle = t.cycles.length - 1;
  const lastVerKey = (() => { const c = t.cycles[lastCycle]; return c && c.versions.length ? `${lastCycle}:${c.versions.length - 1}` : null; })();
  $('#viewRoot').innerHTML = `
    <div class="view-head"><div><h2>留痕记录</h2><p>每次发布都保存当时的周排班表和预约分配，并记下从上一版到这一版之间做过的每个操作。黄色格子是和上一版不同的地方。</p></div>
      <div class="dl-row"><button class="btn ghost sm" id="zipVersions">打包下载全部版本</button></div></div>
    ${nodes.length ? `<div class="trail">
      <aside class="card trail-list">${[...t.cycles].map((c, ci) => ({ c, ci })).reverse().map(({ c, ci }) => `
        <div class="cycle">
          <div class="cycle-head"><span><b>${c.week ? esc(c.week) + ' 那一周' : '第 ' + c.no + ' 轮排班'}</b> · ${esc((c.start || '').slice(5, 10))} 开始排</span>${ci < lastCycle ? `<span class="old">${c.week && c.week !== t.cycles[ci + 1].week ? '往期' : '已被重新排班替换'}</span>` : ''}</div>
          ${nodes.filter((n) => n.ci === ci).reverse().map((n) => nodeHtml(n, n.key === lastVerKey && !(t.cycles[ci].draft))).join('')}
        </div>`).join('')}
      </aside>
      <section class="card trail-detail" id="trailDetail"></section>
    </div>` : `<section class="card"><div class="empty"><b>还没有记录</b>排班、处理缺口、发布之后，这里会留下每一版的班表和操作。</div></section>`}
    <section class="card">
      <div class="card-head"><div><h3>全部操作记录</h3><div class="sub">所有排班、缺口处理、临时变动、改约通知和发布，按时间倒序</div></div></div>
      <div class="card-body" id="allLog"></div>
    </section>`;
  $$('#viewRoot [data-node]').forEach((el) => el.addEventListener('click', () => { S.trailSel = el.dataset.node; renderTrailDetail(nodes); $$('#viewRoot [data-node]').forEach((x) => x.classList.toggle('active', x === el)); }));
  const zip = $('#zipVersions'); if (zip) zip.addEventListener('click', downloadZip);
  if (nodes.length) renderTrailDetail(nodes);
  renderAllLog(t.log || []);
}
function nodeHtml(n, isCurrent) {
  const active = n.key === S.trailSel ? 'active' : '';
  if (n.kind === 'draft') return `<button class="node draft ${active}" data-node="${n.key}"><span class="dot"></span><span class="n-main"><span class="n-title">${esc(n.v.version)} 草稿 <span class="drafttag">未发布</span></span><span class="n-sub">${n.v.ops.length} 个操作待发布</span></span></button>`;
  if (n.kind === 'gone') return `<button class="node gone ${active}" data-node="${n.key}"><span class="dot"></span><span class="n-main"><span class="n-title" style="color:var(--muted)">未发布的操作</span><span class="n-sub">${n.v.ops.length} 个，重新排班后作废</span></span></button>`;
  const note = (n.v.note || '').replace(/^发布 V\d+：/, '').replace(/^.*?改动：/, '改动：');
  return `<button class="node ${active}" data-node="${n.key}"><span class="dot"></span><span class="n-main"><span class="n-title">${esc(n.v.version)}${isCurrent ? ' <span class="cur">当前</span>' : ''}</span><span class="n-sub">${esc(n.v.time)} 发布</span><span class="n-note">${esc(note)}</span></span></button>`;
}
function rosterDiff(cur, prev) {
  const map = {};
  if (prev) prev.rows.forEach((r) => { map[r[0]] = r; });
  let n = 0;
  const rows = cur.rows.map((r) => {
    const p = map[r[0]];
    const chg = r.map((v, j) => !!(p && j >= 2 && j < r.length - 1 && p[j] !== v));
    chg.forEach((c) => { if (c) n++; });
    return { r, p, chg };
  });
  return { rows, n };
}
const ASSIGN_KEYS = ['日期', '占用时间', '员工', '工位', '状态'];
function assignDiff(cur, prev) {
  const H = cur.head, idx = (k) => H.indexOf(k);
  const map = {};
  if (prev) prev.rows.forEach((r) => { map[r[prev.head.indexOf('预约编号')]] = r; });
  let n = 0;
  const rows = cur.rows.map((r) => {
    const id = r[idx('预约编号')];
    const p = map[id];
    let chg = false, isNew = false;
    if (prev && !p) { isNew = true; chg = true; }
    if (p) chg = ASSIGN_KEYS.some((k) => r[idx(k)] !== p[prev.head.indexOf(k)]);
    if (chg) n++;
    return { r, p, chg, isNew };
  });
  return { rows, n };
}
function shiftCell(v) {
  const m = String(v).match(/^(全班|早班|中班|休息|请假)(?:（午休 (\d\d:\d\d)）)?(?:（(上午请假|下午请假)）)?$/);
  if (!m) return esc(v);
  return `<span class="shift ${SHIFT_CLASS[m[1]]}">${m[1]}</span>${m[2] ? `<span class="lunch">午休 ${m[2]}</span>` : ''}${m[3] ? `<span class="shift leave">${m[3]}</span>` : ''}`;
}
function renderTrailDetail(nodes) {
  const box = $('#trailDetail');
  if (!box) return;
  const n = nodes.find((x) => x.key === S.trailSel);
  if (!n) { box.innerHTML = '<div class="empty">选择左侧一个版本</div>'; return; }
  const v = n.v, prev = n.prev;
  const rd = v.roster ? rosterDiff(v.roster, prev && prev.roster) : null;
  const ad = v.assign ? assignDiff(v.assign, prev && prev.assign) : null;
  const ops = v.ops || [];
  if (n.kind === 'gone') S.trailTab = 'ops';
  else if (!v.roster && S.trailTab !== 'ops') S.trailTab = 'ops';
  let title, sub;
  if (n.kind === 'ver') { title = `${esc(v.version)} <span class="tag">已发布</span>`; sub = `${esc(v.time)} 发布 · ${esc((v.note || '').replace(/^发布 V\d+：/, ''))}`; }
  else if (n.kind === 'draft') { title = `${esc(v.version)} 草稿 <span class="badge-wait">未发布</span>`; sub = `当前正在编辑的版本。和 ${prev ? esc(prev.version) : '上一版'} 相比的改动已标黄，发布后才生效。`; }
  else { title = '未发布的操作'; sub = '这些操作做完后没有发布，店长随后重新排班，所以没有进入任何正式版本。保留在这里备查。'; }
  const tabs = [
    v.roster ? ['roster', '周排班表', rd && prev ? rd.n : null] : null,
    v.assign ? ['assign', '预约分配', ad && prev ? ad.n : null] : null,
    ['ops', '操作记录', ops.length],
  ].filter(Boolean);
  if (!tabs.find((x) => x[0] === S.trailTab)) S.trailTab = tabs[0][0];
  box.innerHTML = `
    <div class="td-head"><div><h3>${title}</h3><p>${sub}</p></div>
      <div class="dl-row">${n.kind === 'ver' && v.rosterFile ? `<button class="btn ghost sm" data-dl="${esc(v.rosterFile)}">下载周排班</button>` : ''}${n.kind === 'ver' && v.assignFile ? `<button class="btn ghost sm" data-dl="${esc(v.assignFile)}">下载预约分配</button>` : ''}</div></div>
    <div class="td-stats">
      ${prev && rd ? `<span class="${rd.n ? 'hl' : ''}">和 ${esc(prev.version)} 比：班次改动 <b>${rd.n}</b> 格</span>` : n.kind !== 'gone' ? '<span>本轮第一版</span>' : ''}
      ${prev && ad ? `<span class="${ad.n ? 'hl' : ''}">预约改动 <b>${ad.n}</b> 张</span>` : ''}
      ${v.assign ? `<span>预约 <b>${v.assign.rows.length}</b> 张</span>` : ''}
      <span>操作 <b>${ops.length}</b> 个</span>
    </div>
    <div class="tabs">${tabs.map(([k, l, c]) => `<button class="tab ${S.trailTab === k ? 'active' : ''}" data-tab="${k}">${l}${c != null ? `<span class="c">${c}</span>` : ''}</button>`).join('')}</div>
    <div class="td-body" id="tdBody"></div>`;
  $$('#trailDetail [data-tab]').forEach((el) => el.addEventListener('click', () => { S.trailTab = el.dataset.tab; renderTrailDetail(nodes); }));
  $$('#trailDetail [data-dl]').forEach((el) => el.addEventListener('click', () => downloadVersion('archive', el.dataset.dl)));
  const body = $('#tdBody');
  if (S.trailTab === 'roster' && rd) {
    const H = v.roster.head;
    body.innerHTML = `<div class="grid-wrap"><table class="roster"><thead><tr><th>员工</th>${H.slice(2, -1).map((h) => { const [w, dd] = h.split(' '); return `<th>${esc(w)}<small>${esc((dd || '').slice(5))}</small></th>`; }).join('')}<th>周工时</th></tr></thead>
      <tbody>${rd.rows.map(({ r, p, chg }) => `<tr><td class="staff"><b>${esc(r[0])}</b><i>${esc(r[1])}</i></td>${r.slice(2, -1).map((c, j) => `<td class="${chg[j + 2] ? 'chg' : ''}">${shiftCell(c)}${chg[j + 2] ? `<span class="was">原：${esc(p[j + 2])}</span>` : ''}</td>`).join('')}<td class="num ${p && p[r.length - 1] !== r[r.length - 1] ? 'chg' : ''}">${esc(r[r.length - 1])} h${p && p[r.length - 1] !== r[r.length - 1] ? `<span class="was">原：${esc(p[r.length - 1])} h</span>` : ''}</td></tr>`).join('')}</tbody></table></div>
      ${prev ? `<div class="diff-note"><i></i>黄色 = 和 ${esc(prev.version)} 不同；下面的小字是原来的安排。</div>` : ''}`;
  } else if (S.trailTab === 'assign' && ad) {
    const H = v.assign.head, ix = (k) => H.indexOf(k), pix = (k) => prev && prev.assign ? prev.assign.head.indexOf(k) : -1;
    const cols = ['预约编号', '星期', '日期', '占用时间', '项目', '员工', '工位', '状态', '顾客编号'];
    const q = S.trailQ.toLowerCase();
    const rows = ad.rows.filter((x) => (!S.trailOnlyChg || x.chg) && (!q || x.r.join(' ').toLowerCase().includes(q)));
    body.innerHTML = `<div class="td-tools">${prev ? `<label class="toggle"><input type="checkbox" id="onlyChg" ${S.trailOnlyChg ? 'checked' : ''}> 只看改动（${ad.n}）</label>` : ''}<span class="grow"></span><input class="log-search" id="trailQ" placeholder="查预约编号、员工、日期" value="${esc(S.trailQ)}"></div>
      <div class="grid-wrap"><table class="roster"><thead><tr>${cols.map((c) => `<th>${c}</th>`).join('')}</tr></thead>
      <tbody>${rows.map(({ r, p, chg, isNew }) => `<tr class="${chg ? 'chg' : ''} ${isNew ? 'new' : ''}">${cols.map((c) => {
        const val = r[ix(c)] ?? '';
        const old = p && pix(c) >= 0 ? p[pix(c)] : null;
        const diff = old != null && ASSIGN_KEYS.includes(c) && old !== val;
        const cell = c === '状态' ? (val === '已分配' ? '<span class="badge-ok">已分配</span>' : val === '缺口' ? '<span class="badge-gap">缺口</span>' : `<span class="badge-wait">${esc(val)}</span>`) : esc(val);
        return `<td class="${c === '预约编号' || c === '占用时间' ? 'num' : ''}">${cell}${diff ? `<span class="was">原：${esc(old)}</span>` : ''}</td>`;
      }).join('')}</tr>`).join('') || `<tr><td colspan="${cols.length}"><div class="empty">没有符合条件的预约</div></td></tr>`}</tbody></table></div>`;
    const oc = $('#onlyChg'); if (oc) oc.addEventListener('change', () => { S.trailOnlyChg = oc.checked; renderTrailDetail(nodes); });
    const tq = $('#trailQ'); if (tq) tq.addEventListener('input', () => { S.trailQ = tq.value.trim(); const pos = tq.selectionStart; renderTrailDetail(nodes); const t2 = $('#trailQ'); t2.focus(); t2.setSelectionRange(pos, pos); });
  } else {
    body.innerHTML = ops.length ? `<table class="log-table"><thead><tr><th style="width:140px">时间</th><th style="width:120px">环节</th><th>内容</th><th style="width:110px">版本</th></tr></thead>
      <tbody>${ops.map((r) => `<tr><td class="num" style="color:var(--muted)">${esc(r['时间'])}</td><td>${catTag(r)}</td><td>${esc(r['内容'])}</td><td style="color:var(--muted)">${esc(r['班表版本'])}</td></tr>`).join('')}</tbody></table>`
      : '<div class="empty">这一版之前没有其他操作</div>';
  }
}
function renderAllLog(log) {
  const rows = [...log].reverse();
  const counts = { all: rows.length, C1: 0, C2: 0, C3: 0, C4: 0 };
  rows.forEach((r) => { const c = LOG_CAT[r['环节']]; if (c) counts[c]++; });
  $('#allLog').innerHTML = `
    <div class="log-filters">
      ${['all', 'C1', 'C2', 'C3', 'C4'].map((k) => `<button class="filter ${S.logFilter === k ? 'active' : ''}" data-log-filter="${k}">${k === 'all' ? '全部' : k + ' ' + CAT_NAME[k]} <span>${counts[k]}</span></button>`).join('')}
      <input id="logSearch" class="log-search" placeholder="按单号查找，例如 A0040" value="${esc(S.logQuery)}">
    </div>
    ${rows.length ? `<table class="log-table" id="logTable"><thead><tr><th style="width:140px">时间</th><th style="width:120px">环节</th><th>内容</th><th style="width:110px">版本</th></tr></thead>
      <tbody>${rows.map((r) => `<tr data-cat="${LOG_CAT[r['环节']] || ''}" data-text="${esc(((r['时间'] || '') + ' ' + (r['内容'] || '') + ' ' + (r['班表版本'] || '')).toLowerCase())}"><td class="num" style="color:var(--muted)">${esc(r['时间'])}</td><td>${catTag(r)}</td><td>${esc(r['内容'])}</td><td style="color:var(--muted)">${esc(r['班表版本'])}</td></tr>`).join('')}</tbody>
    </table><div class="empty" id="logEmpty" style="display:none">没有符合条件的记录。</div>` : `<div class="empty">还没有操作记录</div>`}`;
  $$('#allLog [data-log-filter]').forEach((b) => b.addEventListener('click', () => {
    S.logFilter = b.dataset.logFilter;
    $$('#allLog [data-log-filter]').forEach((x) => x.classList.toggle('active', x === b));
    applyLogFilter();
  }));
  const search = $('#logSearch');
  if (search) search.addEventListener('input', () => { S.logQuery = search.value.trim(); applyLogFilter(); });
  applyLogFilter();
}
function applyLogFilter() {
  const q = (S.logQuery || '').toLowerCase();
  let visible = 0;
  $$('#logTable tbody tr').forEach((tr) => {
    const show = (S.logFilter === 'all' || tr.dataset.cat === S.logFilter) && (!q || (tr.dataset.text || '').includes(q));
    tr.style.display = show ? '' : 'none';
    if (show) visible++;
  });
  const empty = $('#logEmpty'); if (empty) empty.style.display = visible ? 'none' : 'block';
}
async function fetchBlob(url, name) {
  const res = await fetch(url, { headers: { Authorization: 'Bearer ' + TOKEN } });
  if (!res.ok) throw new Error('下载失败');
  const blob = await res.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob); a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
async function downloadZip() {
  try { await fetchBlob('/api/versions/zip?store=' + encodeURIComponent(S.store), '版本档案_' + S.store + '.zip'); } catch (e) { toast(e.message, true); }
}
async function downloadVersion(kind, file) {
  try { await fetchBlob(`/api/download?store=${encodeURIComponent(S.store)}&kind=${encodeURIComponent(kind)}&file=${encodeURIComponent(file)}`, file); } catch (e) { toast(e.message, true); }
}

/* ---------------- 导入 ---------------- */
async function renderImports() {
  let rows = [], err = '';
  try { rows = (await api('/api/imports')).imports; } catch (e) { err = e.message; }
  if (S.view !== 'imports') return;
  $('#viewRoot').innerHTML = `
    <div class="view-head"><div><h2>周预约表导入</h2><p>每一次导入（手动导入，或智能体从收件箱读取）都记在这里。</p></div>${isMgr() ? '<button class="btn primary" id="impOpen">导入预约表</button>' : ''}</div>
    <section class="card"><div class="card-body">
      ${err ? `<div class="need">${esc(err)}</div>` : rows.length ? `
        <table class="log-table"><thead><tr><th>导入时间</th><th>门店</th><th>哪一周</th><th>文件</th><th>格式</th><th>行数</th></tr></thead>
          <tbody>${rows.map((r) => `<tr><td class="num" style="color:var(--muted)">${esc(r['时间'])}</td><td><b>${esc((r['参考门店'] || r['数据集'] || '').slice(0, 3))}</b></td><td>${esc(r['周起始'])} 起</td><td>${esc(r['文件名'])}</td><td>${esc(r['格式'])}</td><td class="num">${esc(r['行数'])}</td></tr>`).join('')}</tbody>
        </table>` : `<div class="empty"><b>还没有导入记录</b>点“导入预约表”，上传第一周的 CSV 或 Excel。</div>`}
    </div></section>`;
  const io = $('#impOpen'); if (io) io.addEventListener('click', openImport);
}
function openImport() {
  if (!isMgr()) return toast('只有店长可以导入预约表', true);
  openModal(`
    <div class="modal-head"><div><h3>导入周预约表</h3><p>支持 .csv / .xlsx。系统按日期认出是哪一周（周一到周六），放进那一周并按先约先得排出 V1 草稿。平时把表放进“预约表收件箱”，智能体会自己读，不用手动导入。</p></div><button class="modal-close" data-close>×</button></div>
    <div class="modal-body">
      <div class="field"><label>导入到哪家门店</label>
        <select id="impBase"><option value="S01">S01 · 社区听力门店</option><option value="S02">S02 · 社区听力门店</option><option value="S03">S03 · 社区听力门店</option></select>
        <div class="hint">员工、工位、班次、项目口径不变，只换预约表。</div></div>
      <div class="drop" id="impDrop"><input type="file" id="impFile" accept=".csv,.xlsx" hidden><div class="drop-ico">↑</div><b>点击选择，或把文件拖到这里</b><span>CSV / Excel，表头支持“日期、开始时间、项目、顾客编号”等</span></div>
      <div id="impPreview"></div>
      <div class="confirm-note">只影响表里那一周：那一周如果已经排过，会从 V1 重来（旧版本留在留痕记录里）；别的周不受影响。原始预约表会留一份备份。</div>
    </div>
    <div class="modal-foot"><button class="btn ghost" data-close>取消</button><button class="btn primary" id="impConfirm" disabled>确认导入</button></div>`, 'wide');
  const drop = $('#impDrop'), input = $('#impFile');
  if ($('#impBase').querySelector(`option[value="${S.store.slice(0, 3)}"]`)) $('#impBase').value = S.store.slice(0, 3);
  drop.addEventListener('click', () => input.click());
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', (e) => { e.preventDefault(); drop.classList.remove('over'); if (e.dataTransfer.files[0]) handleImportFile(e.dataTransfer.files[0]); });
  input.addEventListener('change', () => { if (input.files[0]) handleImportFile(input.files[0]); });
  $('#impBase').addEventListener('change', () => { if (S.importFile) handleImportFile(S.importFile.file); });
  $('#impConfirm').addEventListener('click', confirmImport);
}
async function fileToBase64(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}
async function handleImportFile(file) {
  const preview = $('#impPreview'), confirm = $('#impConfirm');
  preview.innerHTML = '<div class="parse" style="margin-top:12px">正在解析…</div>';
  confirm.disabled = true;
  try {
    const data = await fileToBase64(file);
    const base = $('#impBase').value;
    S.importFile = { file, filename: file.name, base, data };
    const { data: res } = await post('/api/import/preview', { filename: file.name, base, data });
    if (!res.ok) { preview.innerHTML = `<div class="need" style="margin-top:12px">${(res.errors && res.errors.length ? res.errors : [res.error || '解析失败']).map(esc).join('<br>')}</div>`; return; }
    const cols = ['预约编号', '日期', '开始时间', '项目', '顾客编号'];
    preview.innerHTML = `
      <div class="imp-summary"><span class="tag">${esc((res.format || '').toUpperCase())}</span><b>${esc(res.week_start)} 周</b><span>${res.count} 行</span></div>
      <div class="imp-table-wrap"><table class="imp-table"><thead><tr>${cols.map((c) => `<th>${c}</th>`).join('')}</tr></thead><tbody>${(res.sample || []).map((r) => `<tr>${cols.map((c) => `<td>${esc(r[c])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
      <div class="hint">只预览前 8 行；确认后换进门店并重新排班。</div>`;
    confirm.disabled = false;
  } catch (e) { preview.innerHTML = `<div class="need" style="margin-top:12px">${esc(e.message)}</div>`; }
}
async function confirmImport() {
  if (!S.importFile) return;
  const btn = $('#impConfirm');
  btn.disabled = true; btn.textContent = '导入中…';
  try {
    const { data } = await post('/api/import/commit', { filename: S.importFile.filename, base: S.importFile.base, data: S.importFile.data });
    if (!data.ok) throw new Error(data.error || '导入失败');
    closeModal();
    S.base = data.store; S.week = data.week; localStorage.setItem('tinglan.store', S.base); S.importFile = null; S.trail = null;
    try { sessionStorage.setItem('tinglan.week.' + S.base, S.week); } catch (er) { /* 忽略 */ }
    await loadStores(); await loadWeeks(true); loadChat(); S.data = null; await load(); go('dashboard');
    toast(`已导入 ${data.label} 的 ${data.count} 张预约，排出 V1 草稿`);
  } catch (e) { btn.disabled = false; btn.textContent = '确认导入'; toast(e.message, true); }
}

/* ---------------- 抽屉 / 弹窗 / 发布 ---------------- */
function openDrawer(date, staffId) {
  const d = S.data, c = d.board[date][staffId], s = d.staff.find((x) => x.id === staffId);
  const rows = c.appts.length ? c.appts.map((a) => {
    const badge = a.res === '已分配' ? '<span class="badge-ok">已排定</span>' : `<span class="badge-wait">${esc(a.res)}</span>`;
    return `<div class="appt ${a.carry ? 'carry' : ''}"><div class="time">${esc(a.occ)}</div><div class="a-main"><b>${esc(a.proj)}</b><span>${esc(a.id)} · 顾客 ${esc(a.c || '—')} · 工位 ${esc(a.w || '—')}</span>${a.carry ? `<span class="carry-line">↩ ${esc(a.carry)}</span>` : ''}</div>${badge}</div>`;
  }).join('') : '<div class="empty">当天没有预约</div>';
  $('#drawerRoot').innerHTML = `
    <div class="drawer-mask" data-close-drawer></div>
    <aside class="drawer"><div class="drawer-head"><div><h3>${esc(staffId)} · ${esc(wdOf(date))} ${esc(date.slice(5))}</h3><p>${esc(s?.role || '')} · ${esc(c.shift)} · ${c.appts.length} 张预约</p></div><button class="modal-close" data-close-drawer>×</button></div>
    <div class="drawer-body">${rows}</div></aside>`;
  $$('#drawerRoot [data-close-drawer]').forEach((el) => el.addEventListener('click', closeDrawer));
}
function closeDrawer() { $('#drawerRoot').innerHTML = ''; }
function openModal(html, cls = '') {
  $('#modalRoot').innerHTML = `<div class="modal-mask" data-mask><div class="modal ${cls}">${html}</div></div>`;
  $$('#modalRoot [data-close]').forEach((el) => el.addEventListener('click', closeModal));
  $$('#modalRoot [data-mask]').forEach((el) => el.addEventListener('click', (e) => { if (e.target === el) closeModal(); }));
}
function closeModal() { $('#modalRoot').innerHTML = ''; }
function confirmDialog(title, message, onConfirm) {
  openModal(`
    <div class="modal-head"><div><h3>${esc(title)}</h3></div><button class="modal-close" data-close>×</button></div>
    <div class="modal-body"><div style="line-height:1.8;color:var(--ink-2)">${message}</div></div>
    <div class="modal-foot"><button class="btn ghost" data-close>取消</button><button class="btn primary" id="confirmYes">确认</button></div>`);
  $('#confirmYes').addEventListener('click', async () => {
    const btn = $('#confirmYes');
    btn.disabled = true; btn.textContent = '处理中…';
    try { await onConfirm(); } catch (e) { btn.disabled = false; btn.textContent = '确认'; toast(e.message, true); }
  });
}
function openPublish() {
  if (!S.data) return toast('班表还没加载好', true);
  if (!isMgr()) return toast('只有店长可以发布', true);
  const d = S.data;
  if (d.kpi.gaps > 0 || d.kpi.pending > 0 || d.kpi.toInform > 0) return toast(`这一周的单还没处理完：缺口 ${d.kpi.gaps} 个、等顾客选这周时间的 ${d.kpi.pending} 条、还没告诉顾客确切时间的 ${d.kpi.toInform || 0} 位，都处理完才能发布（改到下周或以后的不挡发布）`, true);
  openModal(`
    <div class="modal-head"><div><h3>发布 V${d.ver}</h3><p>发布后，这一版才是正式班表，员工按它上班。</p></div><button class="modal-close" data-close>×</button></div>
    <div class="modal-body">
      <label class="check"><input type="checkbox" data-pubcheck> 下周上班的人和实际一致（请假、调休都已录进系统）</label>
      <div class="check ok-line">✓ 这一周的单都处理完了：缺口 0、等顾客选这周时间的 0（系统已检查）；改到下周或以后的不挡发布</div>
      <label class="check"><input type="checkbox" data-pubcheck> 系统算不到的事店长已看过：员工本人的意愿、需要特别照顾的老顾客、还不能单独接待的新员工已安排老员工带着</label>
      <div class="confirm-note">发布前程序会再跑 9 项规则检查，不通过会拒绝发布。规则：这一周的单都处理完才能发布，改到下周或以后的不挡发布。</div>
    </div>
    <div class="modal-foot"><button class="btn ghost" data-close>取消</button><button class="btn primary" id="pubYes" disabled>确认发布</button></div>`);
  const checks = $$('#modalRoot [data-pubcheck]'), yes = $('#pubYes');
  checks.forEach((c) => c.addEventListener('change', () => { yes.disabled = !checks.every((x) => x.checked); }));
  yes.addEventListener('click', async () => {
    yes.disabled = true; yes.textContent = '发布中…';
    const { data } = await post('/api/publish', { store: S.store, confirm: true });
    if (!data.ok) { yes.disabled = false; yes.textContent = '确认发布'; toast(data.error || data.output || '发布失败', true); return; }
    closeModal();
    toast('已发布 V' + d.ver + '，已存入留痕记录');
    S.chat.push({ r: 'sys', text: `已发布 V${d.ver}。` }); saveChat();
    await load();
  });
}

/* ---------------- 初始化 ---------------- */
const queryView = new URLSearchParams(location.search).get('view');
if (['desk', 'agent', 'dashboard', 'gaps', 'notices', 'log', 'imports', 'metrics'].includes(queryView)) S.view = queryView;
$$('#nav .nav-item').forEach((b) => b.classList.toggle('active', b.dataset.view === S.view));
async function switchWeek() {
  S.trailSel = null; S.trail = null; S.data = null; loadChat();
  if ($('#agentRoot')) $('#viewRoot').innerHTML = '';
  await load();
}
$('#storeSelect').addEventListener('change', async (e) => {
  S.base = e.target.value; localStorage.setItem('tinglan.store', S.base);
  await loadWeeks(true); await switchWeek();
});
$('#weekSelect').addEventListener('change', async (e) => {
  S.week = e.target.value;
  const w = S.weeks.find((x) => x.week === S.week); S.store = w.dataset;
  try { sessionStorage.setItem('tinglan.week.' + S.base, S.week); localStorage.setItem('tinglan.lastWeek.' + S.base, S.week); } catch (er) { /* 忽略 */ }
  await switchWeek();
});
$$('#nav .nav-item').forEach((b) => b.addEventListener('click', () => go(b.dataset.view)));
$('#refreshBtn').addEventListener('click', async () => { MX.data = null; await loadWeeks(true); await load(true); });
$('#topPublish').addEventListener('click', openPublish);
$('#aiTopBtn').addEventListener('click', () => {
  if (!isMgr()) return toast('只有店长可以使用 AI 调度', true);
  go('agent');
});
$('#importBtn').addEventListener('click', openImport);
$('#logoutBtn').addEventListener('click', async () => {
  try { await fetch('/api/logout', { method: 'POST', headers: { Authorization: 'Bearer ' + TOKEN } }); } catch (e) { /* 忽略 */ }
  ['tinglan.token', 'tinglan.role', 'tinglan.store'].forEach((k) => localStorage.removeItem(k));
  location.replace('/login');
});
$('#permBtn').addEventListener('click', () => {
  const r = window.ROLE_INFO[S.role] || {};
  openModal(`<div class="modal-head"><div><h3>我的权限 · ${esc(r.name || '')}</h3><p>${esc(r.tagline || '')}。要用另一个身份操作，点左下角“切换身份”。</p></div><button class="modal-close" data-close>×</button></div>
    <div class="modal-body">${window.roleInfoHtml(S.role)}</div>
    <div class="modal-foot"><button class="btn primary" data-close>知道了</button></div>`);
});
$('#demoResetBtn').addEventListener('click', () => {
  if (!isMgr()) return;
  confirmDialog('恢复演示初始状态', '三家门店会回到刚拿到系统时的样子：<br>· 所有周的排班、留痕记录、导入记录、改约通知都清空<br>· “预约表收件箱”里的表<b>保持不动</b>：回到首页后，智能体重新读收件箱里的表并排班（表有问题就先暂停）<br><br>现在的所有数据不会删除，会整体移进“演示重置备份”文件夹，需要时可以找回。', async () => {
    const { data } = await post('/api/demo/reset', {});
    if (!data.ok) throw new Error(data.error || '复原失败');
    try { Object.keys(sessionStorage).filter((k) => k.startsWith('tinglan.chat.')).forEach((k) => sessionStorage.removeItem(k)); } catch (e) { /* 忽略 */ }
    closeModal();
    S.base = 'S01'; S.week = ''; localStorage.setItem('tinglan.store', 'S01'); S.chat = []; S.trail = null; S.gapText = '';
    try { Object.keys(sessionStorage).filter((k) => k.startsWith('tinglan.week.')).forEach((k) => sessionStorage.removeItem(k)); } catch (e) { /* 忽略 */ }
    AG.autoTried = {}; $('#viewRoot').innerHTML = '';
    await loadStores(); await loadWeeks(false); S.view = 'agent'; S.data = null; await load(); go('agent');
    toast('已恢复演示初始状态，原来的数据在“' + data.backup + '”');
  });
});
$('#aiBackdrop').addEventListener('click', () => toggleAi(false));
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { if (S.aiExpanded) toggleAi(false); closeDrawer(); } });

/* 多端同步：店长和客服各自的页面每 15 秒拉一次，有变化才刷新（正在输入或开着弹窗时不打扰） */
async function syncTick() {
  if (document.hidden || S.busy || !S.data || S.aiBusy || S.aiExpanded || S.view === 'agent') return;
  if ($('#modalRoot').innerHTML || $('#drawerRoot').innerHTML) return;
  const ae = document.activeElement;
  if (ae && /INPUT|TEXTAREA|SELECT/.test(ae.tagName)) return;
  try {
    const r = await api('/api/overview?store=' + encodeURIComponent(S.store));
    if (!r.data) return;
    S.syncedAt = new Date().toTimeString().slice(0, 8);
    const sig = JSON.stringify(r.data);
    if (sig !== S.sig) {
      S.sig = sig; S.data = r.data; S.gapText = ''; S.trail = null;
      render();
      if (S.view === 'notices' || S.view === 'dashboard' || S.view === 'desk') toast('有新的进度，已同步');
    } else {
      const tag = $('#syncTag'); if (tag) tag.textContent = '实时同步 · ' + S.syncedAt;
    }
  } catch (e) { /* 网络抖动时下次再试 */ }
}
setInterval(syncTick, 15000);

/* 收件箱自动识别：每 20 秒看一次。来了新的一周，周选择器自动多一项、弹提示；
   智能体不会自己开工，要店长选好周、点“开始排这一周” */
async function inboxTick() {
  if (document.hidden || !S.base) return;
  let r;
  try { r = await api('/api/weeks?store=' + encodeURIComponent(S.base)); } catch (e) { return; }
  const sig = JSON.stringify(r.weeks.map((w) => [w.week, w.status, w.inboxNew]));
  if (sig === S.weekSig) return;
  const known = new Set((S.weeks || []).map((w) => w.week));
  const fresh = r.weeks.filter((w) => w.inboxNew);
  const ae = document.activeElement;
  if (!(ae && ae.id === 'weekSelect')) await loadWeeks(true);
  const added = r.weeks.filter((w) => !known.has(w.week) && w.inboxNew);
  if (added.length) toast('收件箱里来了新的预约表：' + added.map((w) => w.label).join('、') + '。要排哪一周，先在左上角选好，再点“开始排这一周”');
  // 不自动开工：排哪一周由店长决定
  if (S.view === 'agent' && fresh.some((w) => w.week === S.week)) agentRefresh();
}
setInterval(inboxTick, 20000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) syncTick(); });

async function init() {
  if (!TOKEN) return;
  try {
    const res = await fetch('/api/session', { headers: { Authorization: 'Bearer ' + TOKEN } });
    if (!res.ok) throw new Error('login');
    const sess = await res.json();
    S.role = sess.role;
    S.llm = sess.llm || { on: false };
    $('#demoResetBtn').hidden = sess.role !== 'manager';
    applyNav();
    if (S.role !== 'manager' && !queryView) { S.view = 'desk'; $$('#nav .nav-item').forEach((b) => b.classList.toggle('active', b.dataset.view === 'desk')); }
    if (!localStorage.getItem('tinglan.store')) S.base = sess.store;
    $('#userRole').textContent = isMgr() ? '店长' : '客服';
  } catch (e) {
    localStorage.removeItem('tinglan.token');
    location.replace('/login');
    return;
  }
  await loadStores();
  try { await loadWeeks(true); } catch (e) { toast(e.message, true); }
  loadChat();
  await load();
  const qs = new URLSearchParams(location.search);
  if (qs.get('ai') === '1' && isMgr()) toggleAi(true);
  if (qs.get('import') === '1' && isMgr()) setTimeout(openImport, 80);
  if (qs.get('confirm') === '1' && isMgr()) setTimeout(goConfirm, 600);
}
init();
