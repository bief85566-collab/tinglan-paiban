/* 听澜 · 智能体首页：它自己干活的过程 + 待你确认 + 这一周的结果 */
const AG = { data: null, timer: null, idle: null, sig: '', autoTried: {}, busy: false, dirty: false, wasRunning: false };

const STEP_ICON = {
  skill: '<svg viewBox="0 0 24 24"><path d="M4 5a2 2 0 0 1 2-2h12v16H6a2 2 0 0 0-2 2z"/><path d="M8 7h7M8 11h5"/></svg>',
  tool: '<svg viewBox="0 0 24 24"><path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-.6-.6-2.4z"/></svg>',
  think: '<svg viewBox="0 0 24 24"><circle cx="12" cy="10" r="6"/><path d="M9 20h6M10 16v4M14 16v4"/></svg>',
  propose: '<svg viewBox="0 0 24 24"><path d="M9 11.5 11 13.5 15.5 9"/><rect x="4" y="4" width="16" height="16" rx="3"/></svg>',
  ask: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6v.6M12 17.2v.1"/></svg>',
  guard: '<svg viewBox="0 0 24 24"><path d="M12 3 4 6v6c0 4.5 3.4 8 8 9 4.6-1 8-4.5 8-9V6z"/></svg>',
  say: '<svg viewBox="0 0 24 24"><path d="M4 5h16v11H9l-5 4z"/></svg>',
};
const STEP_NAME = { skill: '技能', tool: '工具', think: '思考', propose: '交给你', ask: '提问', guard: '护栏', say: '结论' };

function agentUrl() { return `/api/agent?store=${encodeURIComponent(S.base)}&week=${encodeURIComponent(S.week)}`; }

function setupAgentCompose() {
  const c = $('#agCompose'); if (!c) return;
  c.innerHTML = isMgr()
    ? `<div class="ag-topicbar" id="agTopicBar" hidden></div><textarea id="agText" rows="1" placeholder="有变动直接告诉我，如：E01 周四请假…"></textarea><button class="btn primary" id="agSend" type="button">发送</button>`
    : `<div class="hint">客服账号只能查看智能体的进度；问顾客、记顾客回复请到“顾客服务”，那里有客服助手。</div>`;
  const ta = $('#agText');
  if (ta) {
    ta.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); agentSend(); } });
    const b = $('#agSend'); if (b) b.addEventListener('click', () => agentSend());
  }
}

async function renderAgent() {
  if (S.view !== 'agent') return;
  if (!$('#agentRoot')) {
    $('#viewRoot').innerHTML = `<div id="agentRoot" class="agent-grid">
      <section class="card agent-main"><div id="agHead"></div><div id="agFlow" class="ag-flow"></div><div id="agAsk"></div>
        <div class="ag-compose" id="agCompose"></div></section>
      <aside class="agent-side"><section class="card" id="agTodo"></section><section class="card" id="agResult"></section><section class="card" id="agDesk" hidden></section><section class="card" id="agDone"></section></aside>
    </div>`;
    AG.sig = '';
    setupAgentCompose();
  }
  await agentRefresh();
  // 不再一打开就自动开工：店长先在左上角选好要排哪一周，再点“开始排这一周”
}

/* 店长工作台的右栏：班表旁边直接跟智能体说话、点待确认 */
function initAgentRail() {
  if (!$('#wsRail') || !$('#agHead')) return;
  if (!$('#agText')) setupAgentCompose();
  AG.sig = '';
  agentRefresh();
}

async function agentRefresh() {
  const onAgent = S.view === 'agent' && $('#agentRoot');
  const onBoard = S.view === 'dashboard' && $('#wsRail');
  if (!onAgent && !onBoard) return;
  let r;
  try { r = await api(agentUrl()); } catch (e) {
    const box = $('#agFlow'); if (box) box.innerHTML = `<div class="need">${esc(e.message)}</div>`;
    return;
  }
  if ((S.view === 'agent' && !$('#agentRoot')) || (S.view === 'dashboard' && !$('#wsRail'))) return;
  const sig = JSON.stringify(r.data);
  const was = AG.wasRunning;
  AG.data = r.data;
  if (sig !== AG.sig) {
    AG.sig = sig;
    try { drawAgent(); } catch (e) {
      console.error(e);
      const box = $('#agFlow');
      if (box) box.innerHTML = `<div class="need">这一块没加载出来：${esc(e.message)}。点右上角刷新，或把这句话发我。</div>`;
    }
  }
  AG.wasRunning = !!AG.data.running;
  if (AG.data.running) agentPoll();
  else if (S.view === 'agent') await agentSettled();
  if (!AG.data.running && was && S.view === 'dashboard') {
    AG.wasRunning = false;
    await load();          // 跑完后刷新班表；load 会重新搭右栏
    return;
  }
  // Harness 那边提交的建议是异步进来的：网页空闲时每 5 秒看一眼，不用手动刷新
  clearTimeout(AG.idle);
  if ((S.view === 'agent' || S.view === 'dashboard') && !AG.data.running) {
    AG.idle = setTimeout(() => { if (S.view === 'agent' || S.view === 'dashboard') agentRefresh(); }, 5000);
  }
}

/* 智能体在跑：每 0.9 秒看一次；跑完后刷新班表数据和周选择器 */
function agentPoll() {
  AG.dirty = true;
  clearTimeout(AG.timer);
  AG.timer = setTimeout(async () => {
    if (S.view !== 'agent' && S.view !== 'dashboard') return;
    await agentRefresh();
  }, 900);
}
async function agentSettled() {
  if (S.view !== 'agent') return;
  if (!AG.dirty || !AG.data || AG.data.running) return;
  AG.dirty = false;
  try { await loadWeeks(true); } catch (e) { /* 忽略 */ }
  S.data = null;
  await load();
}

/* 顶部只放“现在进行到哪一步”；智能体说的话放在下面的对话里 */
function progressLine(A, openN) {
  const k = A.kpi;
  if (!k) return '';
  const parts = [k.status];
  if (k.gaps) parts.push(`缺口 ${k.gaps}`);
  if (k.pending) parts.push(`等客服问顾客 ${k.pending}`);
  if (k.toInform) parts.push(`等客服告诉顾客时间 ${k.toInform}`);
  if (k.deskUnacked) parts.push(`客服记下的待你核对 ${k.deskUnacked}`);
  parts.push(openN ? `待你确认 ${openN} 件` : '没有要你确认的事');
  return parts.join(' · ');
}

function notStarted(A) {
  const f = (A.inbox || []).filter((x) => x.ok);
  if (A.harness) return `在 Harness 窗口里对话；网页这边只负责看板和拍板。`;
  if (A.kpi) {
    const k = A.kpi;
    return `这一周已排好：${k.status}。有 ${k.gaps} 个缺口、${k.pending} 条等顾客回复。直接说“处理缺口”“E02 周四请假”或“发布”。`;
  }
  if (!isMgr()) return `这一周还没排。只有店长能开始排班；客服账号请在“顾客服务”里处理顾客回复。`;
  if (f.length) return `这一周还没排。收件箱里有 ${f[f.length - 1].file}；点右上角“开始排这一周”，或在下面直接说“帮我排这一周”。`;
  const bad = (A.inbox || []).filter((x) => !x.ok);
  if (bad.length) return `这一周还没排：收件箱里的 ${bad[bad.length - 1].file} 有问题，先按上面的提示改好表，保存后系统会自动重新读。`;
  return `这一周还没排，收件箱里也没有 ${A.label} 的预约表。先在顶部“导入预约表”上传。`;
}

function lockBanner(A) {
  const b = (A.block || [])[0];
  if (!b) return '';
  return `<div class="ag-lock" style="margin:10px 0;color:#b42318;background:#fef3f2;border:1px solid #fda29b;border-radius:10px;padding:12px 14px;line-height:1.6">
    <b>这一周先暂停：预约表 ${esc(b.file)} 有问题</b><br>${(b.errors || []).map((e) => esc(e)).join('<br>')}
    <br><span style="color:#475467">表有问题时不排班、不出缺口建议，下面的旧草稿只能看，不能采纳、不能发布。请把预约表改好并保存，系统会自动重新读、重新排。</span></div>`;
}

function drawAgent() {
  const A = AG.data, run = A.run;
  const locked = (A.block || []).length > 0;
  const openN = locked ? 0 : (A.proposals || []).length;
  const cp = $('#agCompose');
  if (A.harness && cp && cp.dataset.harness !== '1') {
    cp.dataset.harness = '1';
    cp.innerHTML = '<div class="hint">这一版在 Harness 窗口里对话：说“帮我排这一周”“处理缺口”“E02 周四请假”都行。这里只显示进度、结果和要你拍板的事。</div>';
  }
  const mode = A.harness ? '<span class="tag">Harness 智能体</span>'
    : A.llm.on ? `<span class="tag">已接 ${esc(A.llm.provider)}</span>`
      : '<span class="tag warn" title="启动时没有填大模型 Key">未接大模型 · 按固定流程</span>';
  $('#agHead').innerHTML = `
    <div class="ag-head">
      <div class="ag-avatar">听</div>
      <div class="ag-title"><b>听澜排班智能体</b><span>${esc(A.store)} · ${esc(A.label)} · 自己读表、自己排班、你来拍板</span></div>
      <div class="ag-actions">${mode}${A.harness || !isMgr() ? '' : (A.kpi ? `<button class="btn ghost sm" id="agRerun" ${A.running || locked ? 'disabled' : ''}>${A.kpi.gaps ? '生成处理建议' : '让智能体看一遍'}</button>` : `<button class="btn primary sm" id="agStart" ${A.running || locked ? 'disabled' : ''}>开始排这一周</button>`)}</div>
    </div>
    ${lockBanner(A)}
    ${isMgr() && openN ? `<div class="ag-confirm-bar"><button class="btn primary" id="agConfirmTop">有 ${openN} 件待确认 · 点开处理</button></div>` : ''}
    ${A.harness ? '<div class="ag-llm-hint">这一版由 Harness 窗口里的智能体负责对话和提建议。在那边说“帮我排这一周”“处理缺口”，这里只显示进度和待你确认的事。</div>'
      : (A.llm.on || !isMgr() ? '' : '<div class="ag-llm-hint">这次没接 DeepSeek：关掉终端，重新双击“启动.command”，按提示粘贴 DeepSeek Key（只存钥匙串）。没 Key 也能先按固定流程跑。</div>')}
    <div class="ag-status ${A.running ? 'run' : ''}">${A.running ? '<span class="spin"></span>正在处理…' : esc(progressLine(A, openN) || (run && run.final) || notStarted(A))}</div>`;
  const st0 = $('#agStart'); if (st0) st0.addEventListener('click', async () => { const { data } = await post('/api/agent/run', { store: S.base, week: S.week, trigger: 'manual' }); if (data.started) { toast('智能体开始排 ' + A.label); agentPoll(); setTimeout(agentRefresh, 200); } else toast(data.reason || '没有启动', true); });
  const gc = $('#agConfirmTop'); if (gc) gc.addEventListener('click', goConfirm);
  const rr = $('#agRerun'); if (rr) rr.addEventListener('click', async () => { const { data } = await post('/api/agent/run', { store: S.base, week: S.week, trigger: 'manual' }); if (data.started) { toast('智能体开始重新检查'); agentPoll(); setTimeout(agentRefresh, 200); } else toast(data.reason || '没有启动', true); });

  if (locked) {
    $('#agFlow').innerHTML = '<div class="empty"><b>这一周暂停中，没有排班</b>预约表改好并保存后，系统会自动重新读表、重新排班，排班过程和缺口会显示在这里。</div>';
    $('#agAsk').innerHTML = '';
    drawTodo(A); drawResult(A);
    $('#agDeskDone') && ($('#agDeskDone').innerHTML = '');
    $('#agDone') && ($('#agDone').innerHTML = '');
    return;
  }
  const steps = (run && run.steps) || [];
  const user = run && run.trigger === 'message' && run.text ? `<div class="ag-user"><span>你</span>${esc(run.text)}</div>` : '';
  // 前面几轮的对话（你说的 / 智能体的结论）放在上面，最新这一轮的步骤在下面
  const hist = (A.chat || []).slice();
  if (user) { const iu = hist.map((m) => m.role === 'user' && m.text === run.text).lastIndexOf(true); if (iu >= 0) hist.splice(iu); }
  const histHtml = hist.slice(-8).map((m) => (m.role === 'user' ? `<div class="ag-user"><span>你</span>${esc(m.text)}</div>`
    : `<div class="ag-reply"><span>智能体</span>${esc(m.text)}</div>`)).join('');
  const pastHtml = (A.topics || []).map((t) => `<div class="ag-past"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5 10 17 19 7"/></svg><b>${esc(t.title || '排这一周')}</b>${t.summary ? `<span>${esc(t.summary)}</span>` : ''}</div>`).join('');
  drawTopicBar(A);
  $('#agFlow').innerHTML = pastHtml + histHtml + (steps.length || user ? user + `<ol class="ag-steps">${steps.map((s, i) => `
      <li class="ag-step k-${esc(s.kind)} ${s.ok ? '' : 'bad'}">
        <div class="ag-ico">${STEP_ICON[s.kind] || STEP_ICON.tool}</div>
        <div class="ag-body"><div class="ag-line"><span class="ag-kind">${esc(STEP_NAME[s.kind] || s.kind)}</span><b>${esc(s.title)}</b><time>${esc(s.t)}</time></div>
          ${s.detail ? `<div class="ag-detail ${s.kind === 'skill' ? 'skill' : ''}">${esc(s.detail)}</div>` : ''}</div>
      </li>`).join('')}${A.running ? '<li class="ag-step pending"><div class="ag-ico"><span class="spin"></span></div><div class="ag-body"><b>下一步…</b></div></li>' : ''}</ol>`
    : (A.kpi ? '' : `<div class="empty"><b>智能体还没开始这一周</b>${isMgr() ? '点右上角“开始排这一周”，或在下面说“帮我排这一周”。' : ''}</div>`));
  { const fl = $('#agFlow'); if (fl) fl.scrollTop = fl.scrollHeight; }

  const q = A.question;
  $('#agAsk').innerHTML = q && isMgr() && !A.running ? `<div class="ag-question"><b>它在问你</b><div>${esc(q.text)}</div>
      ${(q.options || []).length ? `<div class="quick-row">${q.options.map((o) => `<button class="btn ghost sm" data-answer="${esc(o)}">${esc(o)}</button>`).join('')}</div>` : ''}</div>` : '';
  $$('#agAsk [data-answer]').forEach((b) => b.addEventListener('click', () => agentSend((A.chat.filter((m) => m.role === 'user').slice(-1)[0]?.text || '') + '；' + b.dataset.answer)));

  drawTodo(A);
  drawResult(A);
  drawDeskDone(A);
  drawDone(A);
}

function propHead(p) {
  if (p.kind === 'resolve') return p.choice === 'back' ? `<b>${esc(p.appointment)}</b> ${esc(p.desc)}` : (parseDesc(p.desc) ? `<b>${esc(p.appointment)}</b> 排不上` : `<b>${esc(p.appointment)}</b> 排不上 · ${esc(p.desc)}`);
  if (p.kind === 'apply') return `<b>临时变动</b> · ${esc(p.label)}`;
  if (p.kind === 'reject') return `<b>驳回 ${esc(p.appointment)}</b> · 客服记下的：${esc(p.result || '')}`;
  if (p.kind === 'urgent') return `<b>加急插单</b> · 顾客 ${esc(p.customer || '')} · ${esc(p.proj)}`;
  if (p.kind === 'publish') return `<b>可以发布了</b> · ${esc(p.status_text || '')}`;
  if (p.kind === 'event_open') return `<b>临时变动还没处理</b> · ${esc(p.label)}`;
  if (p.kind === 'review') return `<b>${esc(p.appointment)}</b> 客服记下的处理 · ${esc(p.result || '')}`;
  if (p.kind === 'reimport') return `<b>收件箱里的表变了</b> · ${esc(p.file)}`;
  return '';
}

// ---- 待确认卡片：把程序写的一长句拆成结构化的几块（只改显示，不改数据） ----
function splitTop(str, chars) {
  // 在括号外找第一个分隔符，返回 [前, 后]；括号里的“，；：”不算
  let d = 0;
  for (let i = 0; i < str.length; i++) {
    const c = str[i];
    if (c === '（' || c === '(') d++;
    else if (c === '）' || c === ')') d = Math.max(0, d - 1);
    else if (d === 0 && chars.includes(c)) return [str.slice(0, i), str.slice(i + 1)];
  }
  return [str, ''];
}
function splitAllTop(str, ch) {
  const out = []; let rest = str;
  while (rest) { const [a, b] = splitTop(rest, ch); if (a.trim()) out.push(a.trim()); if (!b && a === rest) break; rest = b; }
  return out;
}
function parseOpt(text) {
  const raw = String(text || '');
  const [act0, cost = ''] = raw.split('｜');
  let act = act0.trim(), slots = [];
  const m = act.match(/（((?:\d+\.\s*[^；（）]+；?)+)）/);
  if (m) { slots = m[1].split('；').map((x) => x.replace(/^\d+\.\s*/, '').trim()).filter(Boolean); act = act.replace(m[0], ''); }
  let head, rest;
  const [h1, r1] = splitTop(act, '：');
  if (r1) { head = h1; rest = r1; } else { const [h2, r2] = splitTop(act, '，；'); head = h2; rest = r2; }
  const notes = splitAllTop(rest, '；').map((x) => x.replace(/^[，,]/, ''));
  const c = cost.match(/估算约\s*S\$([\d.]+)(?:（基础\s*S\$([\d.]+)\s*\+\s*风险\s*S\$([\d.]+)(?:；(.+))?）)?/);
  return { raw, head: head.trim().replace('下周周', '下周'), notes, slots, total: c ? c[1] : '', base: c ? c[2] : '', risk: c ? c[3] : '', costNote: c && c[4] ? c[4] : '' };
}
function parseDesc(desc) {
  const m = String(desc || '').match(/^(周.)\s+(\S+)\s+(.+?)\s+顾客\s+(\S+)(?:\s+登记\s+(.+))?$/);
  if (!m) return null;
  let date = '';
  try {
    const i = '一二三四五六日'.indexOf(m[1].slice(1));
    if (i >= 0 && S.week) { const d = new Date(S.week + 'T00:00:00'); d.setDate(d.getDate() + i); date = String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); }
  } catch (e) { /* 算不出日期就只写星期 */ }
  return { wd: m[1], date, time: m[2], proj: m[3], cust: m[4], reg: (m[5] || '').replace(/^\d{4}-/, '') };
}
function factsHtml(f) {
  if (!f) return '';
  return `<div class="cf-facts">
    <div class="cf-fact"><span>时间</span><b>${esc(f.wd)}${f.date ? ' ' + esc(f.date) : ''}</b><em>${esc(f.time)}</em></div>
    <div class="cf-fact"><span>项目</span><b>${esc(f.proj)}</b></div>
    <div class="cf-fact"><span>顾客</span><b>${esc(f.cust)}</b></div>
    ${f.reg ? `<div class="cf-fact"><span>登记时间</span><b>${esc(f.reg)}</b></div>` : ''}
  </div>`;
}
function optBody(o) {
  const x = parseOpt(o.text);
  const notes = x.notes.slice();
  const lead = x.slots.length && notes.length ? notes.shift() : '';
  return `${lead ? `<div class="cf-lead">${esc(lead)}</div>` : ''}
    ${x.slots.length ? `<ul class="cf-notes cf-slotlist">${x.slots.map((t, i) => `<li>时段 ${i + 1}：${esc(t)}${i === 0 && x.slots.length > 1 ? '<span class="cf-hold">顾客选好之前，先替他占着这个时间</span>' : ''}</li>`).join('')}</ul>` : ''}
    ${notes.length ? `<ul class="cf-notes">${notes.map((t) => `<li>${esc(t)}</li>`).join('')}</ul>` : ''}
    ${x.total ? `<div class="cf-cost"><div class="cf-cost-total"><span>估算成本</span><b>S$${esc(x.total)}</b></div>${x.base ? `<div class="cf-cost-parts"><span>人工 S$${esc(x.base)}</span><i>+</i><span>爽约、流失风险 S$${esc(x.risk)}</span></div>` : ''}${x.costNote ? `<div class="cf-cost-note">${esc(x.costNote)}</div>` : ''}</div>` : ''}`;
}
function optTitle(o) {
  if (o.key === 'skip') return '这单不接（顾客要取消）';
  return parseOpt(o.text).head || String(o.text || '').slice(0, 40);
}
/* 缺口卡右边两个数：顾客流失概率（和成本用同一套参数）+ 估算成本 */
function churnOf(o) {
  const c = (AG.data && AG.data.churn) || {};
  const t = String(o.key || '') + ' ' + String(o.text || '');
  let k = '';
  if (o.key === 'skip' || /取消|不接/.test(t)) k = 'cancel';
  else if (/顺延/.test(t)) k = 'carry';
  else if (/改约|问顾客|客服/.test(t)) k = 'rebook';
  return k && typeof c[k] === 'number' ? c[k] : null;
}
function optNums(o, x) {
  const ch = churnOf(o);
  if (ch === null && !x.total) return '';
  return `<span class="cf-nums">${ch !== null ? `<span class="cf-num"><small>流失概率</small><b class="${ch >= 0.1 ? 'hi' : ch >= 0.05 ? 'mid' : 'lo'}">${Math.round(ch * 1000) / 10}%</b></span>` : ''}${x.total ? `<span class="cf-num"><small>估算成本</small><b>S$${esc(x.total)}</b></span>` : ''}</span>`;
}
function optTags(o, recKey) {
  return `${o.rec || o.key === recKey ? '<span class="tag">程序推荐</span>' : ''}${o.declined ? '<span class="tag warn">顾客拒绝过</span>' : ''}${o.bad ? '<span class="tag warn">违反硬规则</span>' : ''}`;
}
function resolveHtml(p) {
  const opts = (p.options || []).length ? p.options : [{ key: p.choice, text: p.text, rec: p.rec }];
  const cur = p.choice || (opts[0] && opts[0].key);
  const why0 = p.why ? splitTop(String(p.why), '；')[0] : '';
  const reason = p.reason || (/推荐|比较/.test(why0) ? '' : why0);
  const list = opts.map((o) => {
    const x = parseOpt(o.text);
    const sel = o.key === cur;
    return `<label class="cf-opt${sel ? ' sel' : ''}" data-key="${esc(o.key)}">
      ${opts.length > 1 ? `<input type="radio" name="cfOpt" value="${esc(o.key)}" ${sel ? 'checked' : ''}>` : ''}
      <div class="cf-opt-main">
        <div class="cf-opt-h"><span class="cf-opt-t">${esc(optTitle(o))}</span>${optTags(o)}${optNums(o, x)}</div>
        <div class="cf-opt-body">${o.key === 'skip' ? `<ul class="cf-notes"><li>客服已联系顾客、顾客要取消时才选这个</li></ul>${x.total ? optBody({ text: '｜' + o.text.split('｜')[1] }) : ''}` : optBody(o)}</div>
      </div></label>`;
  }).join('');
  return `${factsHtml(parseDesc(p.desc))}
    ${reason ? `<div class="cf-sec"><div class="cf-sec-l">为什么排不上</div><div class="cf-reason">${esc(reason)}</div></div>` : ''}
    <div class="cf-sec"><div class="cf-sec-l">怎么处理${opts.length > 1 ? `<small>共 ${opts.length} 种做法，点一下可以换${AG.data && AG.data.churn && AG.data.churn.rebook !== undefined ? '；先看流失概率，再看成本' : ''}</small>` : ''}</div>
      <div class="cf-opts">${list}</div>
      <div class="cf-detail"><div class="cf-detail-h">这个做法的细节</div>${opts.map((o) => { const x = parseOpt(o.text); return `<div data-body="${esc(o.key)}" class="${o.key === cur ? 'on' : ''}">${o.key === 'skip' ? `<ul class="cf-notes"><li>客服已联系顾客、顾客要取消时才选这个</li></ul>${x.total ? optBody({ text: '｜' + o.text.split('｜')[1] }) : ''}` : optBody(o)}</div>`; }).join('')}</div>
      <input type="hidden" id="cfAlt" value="${esc(cur)}"></div>`;
}

function drawTodo(A) {
  if ((A.block || []).length) {
    $('#agTodo').innerHTML = `<div class="card-head"><div><h3>待你确认 <span class="count">暂停</span></h3><div class="sub">预约表有问题，先改表</div></div></div>
      <div class="card-body"><div class="empty"><b>这一周暂停中</b>预约表改好并保存后，系统会重新读、重新排，再把要你确认的事放到这里。</div></div>`;
    return;
  }
  const ps = A.proposals || [];
  $('#agTodo').innerHTML = `
    <div class="card-head"><div><h3>待你确认 <span class="count">${ps.length}</span></h3><div class="sub">缺口汇成一张表，没问题一次同意</div></div></div>
    <div class="card-body">
      ${ps.length ? `<div class="todo-peek">${ps.slice(0, 3).map((p) => `<div>${propHead(p)}</div>`).join('')}</div>
        ${ps.length > 3 ? `<div class="hint">还有 ${ps.length - 3} 件，点上面“有 ${ps.length} 件待确认 · 点开处理”。</div>` : '<div class="hint">点上面“有 ' + ps.length + ' 件待确认 · 点开处理”。</div>'}`
      : `<div class="empty"><b>${A.running ? '智能体正在处理' : '现在没有要你确认的事'}</b>${A.kpi && A.kpi.pending ? `还有 ${A.kpi.pending} 条改约在等客服问顾客。` : ''}</div>`}
    </div>`;
}

/* 点“逐件确认”：把主屏幕换成待确认队列，一件一件处理 */
function goConfirm() {
  S.confirmMode = true;
  S.confirmFrom = S.view === 'agent' ? 'agent' : 'dashboard';
  S.view = 'dashboard';
  $$('#nav .nav-item').forEach((x) => x.classList.toggle('active', x.dataset.view === 'dashboard'));
  window.scrollTo(0, 0);
  renderConfirmView();
}

function backToBoard() {
  S.confirmMode = false;
  if (S.confirmFrom === 'agent') { S.confirmFrom = ''; $('#viewRoot').innerHTML = ''; go('agent'); return; }
  load();
}

async function renderConfirmView() {
  let r;
  try { r = await api(agentUrl()); } catch (e) {
    $('#viewRoot').innerHTML = `<div class="confirm-wrap"><div class="need">${esc(e.message)}</div><button class="btn ghost sm" id="cfBack">← 回班表</button></div>`;
    const b = $('#cfBack'); if (b) b.addEventListener('click', backToBoard);
    return;
  }
  const data = r.data; AG.data = data;
  if (data.running) {
    $('#viewRoot').innerHTML = `<div class="confirm-wrap"><div class="confirm-top"><button class="btn ghost sm" id="cfBack">← 回班表</button></div><div class="card confirm-card"><div class="empty"><span class="spin"></span> 智能体还在处理，稍等…</div></div></div>`;
    const b = $('#cfBack'); if (b) b.addEventListener('click', backToBoard);
    setTimeout(renderConfirmView, 1200);
    return;
  }
  const ps = (data.proposals || []).filter((p) => p.status === 'open');
  if (!ps.length) {
    $('#viewRoot').innerHTML = `<div class="confirm-wrap">
      <div class="confirm-top"><button class="btn ghost sm" id="cfBack">← 回班表</button><span class="status">0 件待确认</span></div>
      <section class="card confirm-card"><div class="empty"><b>${data.kpi && data.kpi.pending ? '已交给客服' : '都处理完了'}</b>${data.kpi && data.kpi.pending ? `${data.kpi.pending} 位顾客的改约已交给客服联系；客服记下结果后，会汇成一张表回到这里给你核对。` : '这一周没有还需要你确认的事。'}${data.kpi && data.kpi.gaps ? `还有 ${data.kpi.gaps} 个缺口在等程序重新算，回班表点“让智能体看一遍”。` : ''}</div>
      <div class="confirm-actions"><button class="btn primary" id="cfDone">回班表</button></div></section></div>`;
    const b = $('#cfBack'), d = $('#cfDone');
    if (b) b.addEventListener('click', backToBoard);
    if (d) d.addEventListener('click', backToBoard);
    return;
  }
  // 缺口 ≥2 件：先给一张缺口总表（每单已配好推荐做法），店长只看标出来的例外，一次全部同意
  const gapPs = ps.filter((x) => x.kind === 'resolve');
  const revPs = ps.filter((x) => x.kind === 'review');
  if (S.cfFocus && !ps.find((x) => x.id === S.cfFocus)) S.cfFocus = '';
  if (gapPs.length >= 1 && !S.cfFocus) return renderGapTable(data, gapPs);
  if (!gapPs.length && revPs.length >= 1 && !S.cfFocus) return renderReviewTable(data, revPs);
  const focusAny = S.cfFocus ? ps.find((x) => x.id === S.cfFocus) : null;
  const focus = focusAny && focusAny.kind === 'resolve' ? focusAny : null;     // 缺口：改做法后回总表
  const focusRev = focusAny && focusAny.kind === 'review' ? focusAny : null;   // 客服记录：在卡片里驳回或同意
  const p = focusAny || ps[0];
  const total = ps.length;
  // 一键确认：同一类待确认的有 2 件以上时，可以先看清单、再点一次全部确认（仍然是人点的确认，只是少点几次）
  const same = ps.filter((x) => x.kind === p.kind);
  const batch = !focusAny && (p.kind === 'resolve' || p.kind === 'review') && same.length >= 2 ? same : null;
  const batchHtml = batch ? `<div class="batch-box">
      <button class="btn ghost" id="cfBatch">${p.kind === 'resolve' ? `一键采纳全部推荐（${batch.length} 件缺口）` : `一键同意全部客服记录（${batch.length} 件）`}</button>
      <div id="cfBatchList" hidden>
        <div class="batch-note">${p.kind === 'resolve' ? '下面每一件都按程序推荐的做法采纳；想换做法的，先点“先不”，在上面逐件处理。' : '下面每一件客服记下的处理都同意；有不同意的，先点“先不”，在上面逐件驳回。'}</div>
        <ul class="batch-list">${batch.map((x) => { if (p.kind !== 'resolve') return `<li><b>${esc(x.appointment)}</b><span>${esc(String(x.result || '').slice(0, 70))}</span></li>`; const o = parseOpt(x.text), f = parseDesc(x.desc); return `<li><b>${esc(x.appointment)}</b><span>${f ? esc(f.wd + ' ' + f.time + ' ' + f.proj) + ' · ' : ''}${esc(x.choice === 'skip' ? '这单不接，顾客取消' : o.head)}${o.slots.length ? `（${o.slots.length} 个时段给顾客选）` : ''}</span>${o.total ? `<em>约 S$${esc(o.total)}</em>` : ''}</li>`; }).join('')}</ul>
        <div class="confirm-actions"><button class="btn ghost sm" id="cfBatchCancel">先不</button><button class="btn primary" id="cfBatchGo">确认：一次${p.kind === 'resolve' ? '采纳' : '同意'}这 ${batch.length} 件</button></div>
      </div></div>` : '';
  const isPub = p.kind === 'publish';
  const opts = (p.options || []);
  const alt = opts.length > 1 && !isPub && p.kind !== 'event_open' && p.kind !== 'resolve' && p.kind !== 'apply'
    ? `<label class="confirm-alt">换一个：<select id="cfAlt">${opts.map((o) => `<option value="${esc(o.key)}" ${o.key === (p.choice || p.plan) ? 'selected' : ''}>${esc(o.key === 'skip' ? '这单不接（顾客要取消）' : String(o.text || '').slice(0, 40))}${o.declined ? '（顾客拒绝过）' : o.rec ? '（推荐）' : ''}${o.bad ? '（违反硬规则）' : ''}</option>`).join('')}</select></label>`
    : '';
  const main = p.kind === 'resolve'
    ? resolveHtml(p)
    : p.kind === 'apply'
      ? `<div class="confirm-main cf-one">${esc(applyOneLine(p))}</div>`
      : p.kind === 'apply_old'
      ? `<div class="confirm-main">方案 ${esc(p.plan)} · ${p.money ? esc(p.money) : '约 S$' + p.cost}${p.weight != null ? ` · 权重 ${p.weight}` : ''}<div class="confirm-sub">${esc(p.content || '')}</div>${(p.items || []).length ? `<ul class="confirm-sub" style="margin:6px 0 0 18px;padding:0">${p.items.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>` : ''}</div>${p.tried && p.tried.length ? `<div class="confirm-why">${esc(p.why || '')}</div>` : ''}${p.consent ? '<div class="plan-note">要改员工班次，请先征得员工同意</div>' : ''}${p.verify ? `<div class="verify"><b>✓ 已检验</b>${esc(p.verify)}</div>` : ''}${p.stab ? `<div class="verify stab"><b>稳不稳</b>${esc(p.stab)}</div>` : ''}`
      : p.kind === 'publish'
        ? `<div class="confirm-main">发布后员工才能看到；发布后的版本只读。<div class="confirm-sub">${esc(p.status_text || '')}</div></div>
           <label class="check"><input type="checkbox" id="cfC1"> 下周上班的人和实际一致（请假、调休都已录进系统）</label>
           <label class="check"><input type="checkbox" id="cfC2"> 系统算不到的事店长已看过：员工本人的意愿、需要特别照顾的老顾客、还不能单独接待的新员工已安排老员工带着</label>`
        : p.kind === 'review'
          ? `<div class="confirm-main">顾客 ${esc(p.customer || '')} · ${esc(p.proj || '')}：<b>${esc(p.result || '')}</b></div>
             <details class="cf-more"><summary>展开看客服记下的原话和说明${p.at ? ' · ' + esc(String(p.at).slice(5)) : ''}</summary>
               <div class="confirm-sub">客服记下的：${esc(p.said || '')}</div>
               ${p.why ? `<div class="confirm-why">${esc(p.why)}</div>` : ''}</details>
             <label class="check" style="display:block">不同意的话，写一句驳回的理由（驳回后这单回到没处理完、不能发布；退回给客服重新联系顾客，这个时间不再给；客服记下后会再回到这里）
               <textarea id="cfReason" rows="2" style="width:100%;margin-top:6px" placeholder="比如：那个时间要留给老顾客；那天 E01 要去培训"></textarea></label>`
          : p.kind === 'event_open'
            ? `<div class="confirm-main">${esc(p.why || '')}</div>${(p.options || []).length ? `<div class="confirm-sub">算过的方案：${(p.options || []).map((o) => esc(o.key + '（' + String(o.text || '').slice(0, 30) + '）')).join('；')}</div>` : ''}`
            : `<div class="confirm-main">${esc(p.why || '')}</div>`;
  const yesLabel = p.kind === 'event_open' ? '重新看一遍方案' : p.kind === 'review' ? '同意' : p.kind === 'resolve' ? '采纳这个处理' : p.kind === 'apply' ? `采纳方案 ${esc(p.plan)}` : p.kind === 'publish' ? '发布' : p.kind === 'reimport' ? '重新导入' : '采纳';
  $('#viewRoot').innerHTML = `<div class="confirm-wrap">
    <div class="confirm-top"><button class="btn ghost sm" id="cfBack">${focusAny ? '← 回总表' : '← 回班表'}</button><span class="status">${focusAny ? esc(p.appointment) : `第 1 / ${total} 件`}</span></div>
    <section class="card confirm-card">
      ${p.kind === 'apply' ? '' : `<div class="confirm-kicker">${p.kind === 'review' ? '核对客服记下的处理 · 同意或驳回' : data.run && data.run.mode ? esc(data.run.mode) : '待你确认'}</div>`}
      <h2>${propHead(p)}</h2>
      ${main}
      ${alt}
      ${focus ? `<div class="confirm-actions"><button class="btn ghost" id="cfFocusBack">回缺口总表</button><button class="btn primary" id="cfFocusUse">用这个做法</button></div>` : `<div class="confirm-actions"><button class="btn ghost" id="cfNo">${p.kind === 'review' ? '驳回（退回客服重新处理）' : p.kind === 'apply' ? '不要这个，看下一个方案' : p.kind === 'event_open' ? '这件事取消了（班表不改）' : '不采纳'}</button><button class="btn primary" id="cfYes" ${isPub ? 'disabled' : ''}>${yesLabel}</button></div>`}
    </section>
    ${batchHtml}
    ${focusAny ? '' : '<div class="hint">处理完这一件，会自动带出下一件；点“回班表”可以随时回去。</div>'}
  </div>`;
  document.querySelectorAll('input[name="cfOpt"]').forEach((r) => r.addEventListener('change', () => {
    document.querySelectorAll('.cf-opt').forEach((el) => el.classList.toggle('sel', el.dataset.key === r.value));
    document.querySelectorAll('.cf-detail [data-body]').forEach((el) => el.classList.toggle('on', el.dataset.body === r.value));
    const h = $('#cfAlt'); if (h) h.value = r.value;
  }));
  if (batch) {
    const list = $('#cfBatchList'), btn = $('#cfBatch');
    btn.addEventListener('click', () => { list.hidden = false; btn.hidden = true; });
    $('#cfBatchCancel').addEventListener('click', () => { list.hidden = true; btn.hidden = false; });
    $('#cfBatchGo').addEventListener('click', async (e) => {
      e.target.disabled = true; e.target.textContent = '处理中…';
      const { data } = p.kind === 'resolve'
        ? await post('/api/agent/decide_all', { store: S.base, week: S.week })
        : await post('/api/desk/ack', { store: S.store, ids: batch.map((x) => x.appointment) });
      if (data.ok === false && data.error) toast(data.error, true); else toast((data.message || '已确认').slice(0, 80));
      await renderConfirmView();
    });
  }
  const back = $('#cfBack'); if (back) back.addEventListener('click', focusAny ? () => { S.cfFocus = ''; renderConfirmView(); } : backToBoard);
  if (focus) {
    const cur0 = (S.cfChoices || {})[p.appointment];
    if (cur0) { const r0 = document.querySelector(`input[name="cfOpt"][value="${CSS.escape(cur0)}"]`); if (r0) { r0.checked = true; r0.dispatchEvent(new Event('change')); } }
    $('#cfFocusBack').addEventListener('click', () => { S.cfFocus = ''; renderConfirmView(); });
    $('#cfFocusUse').addEventListener('click', () => {
      const v = ($('#cfAlt') || {}).value; S.cfChoices = S.cfChoices || {};
      if (v && v !== recKeyOf(p)) S.cfChoices[p.appointment] = v; else delete S.cfChoices[p.appointment];
      S.cfFocus = ''; renderConfirmView();
    });
    return;
  }
  if (isPub) {
    const c1 = $('#cfC1'), c2 = $('#cfC2'), yes = $('#cfYes');
    const sync = () => { yes.disabled = !(c1.checked && c2.checked); };
    c1.addEventListener('change', sync); c2.addEventListener('change', sync);
  }
  $('#cfNo').addEventListener('click', () => decideConfirm(p, 'reject'));
  $('#cfYes').addEventListener('click', () => decideConfirm(p, 'accept'));
}

/* ---------- 客服记录总表：店长核对客服记下的处理，和缺口总表一样，只标出要看的，一次同意 ---------- */
function reviewFlags(p) {
  const t = String(p.result || '') + ' ' + String(p.said || '');
  const f = [];
  if (/推到下周|顺延|下周/.test(String(p.result || ''))) f.push('推到下周');
  if (/取消|不约|不来|不要了/.test(t)) f.push('顾客取消');
  if (/候补/.test(t)) f.push('等原时间（候补）');
  if (/方便|自己说|提的时间|按顾客说/.test(String(p.said || '')) && !f.length) f.push('顾客自己提的时间');
  if (/冲突|不能排|排不上|没排上|^缺口/.test(String(p.result || ''))) f.push('给的时段都不行，回到缺口');
  return f;
}
function reviewRowHtml(p) {
  const fl = reviewFlags(p);
  return `<tr class="${fl.length ? 'gt-warn' : ''}">
    <td><b>${esc(p.appointment)}</b><small>顾客 ${esc(p.customer || '')}</small></td>
    <td>${esc(p.proj || '')}</td>
    <td>${esc(p.result || '')}${fl.map((t) => `<span class="tag warn">${esc(t)}</span>`).join('')}</td>
    <td class="gt-why">${p.said ? `<small style="margin:0">${esc(String(p.said).slice(0, 60))}</small>` : '—'}</td>
    <td class="gt-act"><button class="btn ghost sm" data-other="${esc(p.id)}">驳回</button></td></tr>`;
}
function renderReviewTable(data, revs) {
  const warn = revs.filter((p) => reviewFlags(p).length), ok = revs.filter((p) => !reviewFlags(p).length);
  const others = (data.proposals || []).filter((x) => x.status === 'open' && x.kind !== 'review').length;
  const head = '<thead><tr><th>预约</th><th>项目</th><th>客服记下的结果</th><th>客服记的原话</th><th></th></tr></thead>';
  $('#viewRoot').innerHTML = `<div class="confirm-wrap gt-wrap">
    <div class="confirm-top"><button class="btn ghost sm" id="cfBack">← 回班表</button><span class="status">客服记录 · ${revs.length} 件</span></div>
    <section class="card confirm-card">
      <h2>客服联系完了 ${revs.length} 位顾客，结果都已排进草稿</h2>
      <div class="gt-sub">没问题就一次全部同意；哪一单不同意，点那一行的“驳回”，写一句理由，退回客服重新联系。</div>
      ${warn.length ? `<div class="gt-h">需要你看一眼的 ${warn.length} 件</div><table class="gt">${head}<tbody>${warn.map(reviewRowHtml).join('')}</tbody></table>`
        : '<div class="gt-allok"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5 10 17 19 7"/></svg>都是顾客选了给的时段，没有需要你特别看的。</div>'}
      ${ok.length ? `<details class="gt-more"><summary>${warn.length ? '另外 ' : ''}${ok.length} 件顾客选了给的时段 · 点开查看</summary><table class="gt">${head}<tbody>${ok.map(reviewRowHtml).join('')}</tbody></table></details>` : ''}
      <div class="confirm-actions"><button class="btn primary" id="rvAll">全部同意（${revs.length} 件）</button></div>
    </section>
    ${others ? `<div class="hint">同意后还有 ${others} 件别的事（比如发布）会接着出现。</div>` : ''}
  </div>`;
  $('#cfBack').addEventListener('click', backToBoard);
  $$('[data-other]').forEach((b) => b.addEventListener('click', () => { S.cfFocus = b.dataset.other; window.scrollTo(0, 0); renderConfirmView(); }));
  $('#rvAll').addEventListener('click', async (e) => {
    e.target.disabled = true; e.target.textContent = '处理中…';
    const { data: d } = await post('/api/desk/ack', { store: S.store, ids: revs.map((x) => x.appointment) });
    if (d.ok === false && d.error) toast(d.error, true); else toast((d.message || '已全部同意').slice(0, 90));
    await renderConfirmView();
  });
}

/* 临时变动的方案：按钮上面只留一句话（谁换人、哪几单改约、多少钱、是不是最省） */
function applyOneLine(p) {
  const items = (p.items || []).length ? p.items : String(p.content || '').split('；');
  const ids = (re) => items.filter((t) => re.test(t)).map((t) => (String(t).match(/A\d{4}|E\d{2}/) || [''])[0]).filter(Boolean);
  const mv = ids(/换人|→/), gap = ids(/缺口|改约/), sh = ids(/改班|叫回/);
  const parts = [];
  if (mv.length) parts.push(`${mv.join('、')} 换人接待`);
  if (sh.length) parts.push(`${sh.join('、')} 要改员工班次（先征得员工同意）`);
  if (gap.length) parts.push(`${gap.join('、')} 交给客服问顾客改约`);
  const m = String(p.money || '').match(/S\$[\d.]+/);
  const money = m ? m[0] : (p.cost != null ? 'S$' + p.cost : '');
  const best = /就是最低/.test(String(p.verify || ''));
  return `推荐方案 ${p.plan}：${parts.join('，') || String(p.content || '').slice(0, 60)}${money ? `，估算 ${money}` : ''}${best ? '，是所有方案里最省的' : ''}。`;
}

/* ---------- 缺口总表 ---------- */
function recKeyOf(p) { const o = (p.options || []).find((x) => x.rec); return (o && o.key) || p.choice || ((p.options || [])[0] || {}).key; }
function gapRow(p) {
  const opts = (p.options || []).length ? p.options : [{ key: p.choice, text: p.text, rec: true }];
  const rk = recKeyOf(p);
  const ck = (S.cfChoices || {})[p.appointment] || rk;
  const o = opts.find((x) => x.key === ck) || opts[0] || { key: '', text: p.text || '' };
  const x = parseOpt(o.text), f = parseDesc(p.desc);
  const why0 = p.why ? splitTop(String(p.why), '；')[0] : '';
  const reason = p.reason || (/推荐|比较/.test(why0) ? '' : why0);
  const ch = churnOf(o);
  const flags = [];
  if (o.key === 'skip' || /取消|不接/.test(o.text || '')) flags.push('推荐取消');
  else if (ch !== null && ch >= 0.1) flags.push('流失概率高');
  if (o.declined) flags.push('顾客拒绝过');
  if (o.bad) flags.push('违反硬规则');
  if (!(p.options || []).length) flags.push('没有别的做法');
  return { p, o, x, f, reason, ch, flags, changed: ck !== rk };
}
function gapRowHtml(r) {
  const { p, o, x, f, reason, ch } = r;
  return `<tr class="${r.flags.length ? 'gt-warn' : ''}">
    <td><b>${esc(p.appointment)}</b>${f ? `<small>顾客 ${esc(f.cust)}</small>` : ''}</td>
    <td>${f ? `${esc(f.wd)}${f.date ? ' ' + esc(f.date) : ''}<small>${esc(f.time)} · ${esc(f.proj)}</small>` : esc(p.desc || '')}</td>
    <td class="gt-why">${esc(reason || '—')}</td>
    <td>${esc(optTitle(o))}${x.slots.length ? `<small>给顾客 ${x.slots.length} 个时段选</small>` : ''}${r.changed ? '<span class="tag">店长改过</span>' : ''}${r.flags.map((t) => `<span class="tag warn">${esc(t)}</span>`).join('')}</td>
    <td class="gt-num">${ch !== null ? `<b class="${ch >= 0.1 ? 'hi' : ch >= 0.05 ? 'mid' : 'lo'}">${Math.round(ch * 1000) / 10}%</b>` : '—'}</td>
    <td class="gt-num">${x.total ? `S$${esc(x.total)}` : '—'}</td>
    <td class="gt-act"><button class="btn ghost sm" data-other="${esc(p.id)}">其他做法</button></td></tr>`;
}
function renderGapTable(data, gaps) {
  const rows = gaps.map(gapRow);
  const warn = rows.filter((r) => r.flags.length || r.changed), ok = rows.filter((r) => !(r.flags.length || r.changed));
  const others = (data.proposals || []).filter((x) => x.status === 'open' && x.kind !== 'resolve').length;
  const head = '<thead><tr><th>预约</th><th>原时间</th><th>为什么排不上</th><th>处理做法</th><th class="gt-num">流失概率</th><th class="gt-num">估算成本</th><th></th></tr></thead>';
  const sum = rows.reduce((a, r) => a + (parseFloat(r.x.total) || 0), 0);
  $('#viewRoot').innerHTML = `<div class="confirm-wrap gt-wrap">
    <div class="confirm-top"><button class="btn ghost sm" id="cfBack">← 回班表</button><span class="status">缺口总表 · ${gaps.length} 件</span></div>
    <section class="card confirm-card">
      <h2>${gaps.length} 个缺口，智能体都配好了处理做法</h2>
      <div class="gt-sub">合计估算成本 S$${sum.toFixed(2)}。没问题就一次全部同意，改约的单会交给客服联系顾客。</div>
      ${warn.length ? `<div class="gt-h">需要你看一眼的 ${warn.length} 件</div><table class="gt">${head}<tbody>${warn.map(gapRowHtml).join('')}</tbody></table>`
        : '<div class="gt-allok"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5 10 17 19 7"/></svg>没有需要你特别看的单，全部按推荐做法处理即可。</div>'}
      ${ok.length ? `<details class="gt-more"${warn.length ? '' : ''}><summary>${warn.length ? '另外 ' : ''}${ok.length} 件按推荐做法处理 · 点开查看</summary><table class="gt">${head}<tbody>${ok.map(gapRowHtml).join('')}</tbody></table></details>` : ''}
      <div class="confirm-actions"><button class="btn primary" id="gtAll">全部同意（${gaps.length} 件）</button></div>
    </section>
    ${others ? `<div class="hint">同意后还有 ${others} 件别的事（核对客服记录、发布等）会接着出现。</div>` : ''}
  </div>`;
  $('#cfBack').addEventListener('click', backToBoard);
  $$('[data-other]').forEach((b) => b.addEventListener('click', () => { S.cfFocus = b.dataset.other; window.scrollTo(0, 0); renderConfirmView(); }));
  $('#gtAll').addEventListener('click', async (e) => {
    e.target.disabled = true; e.target.textContent = '处理中…';
    const { data: d } = await post('/api/agent/decide_all', { store: S.base, week: S.week, choices: S.cfChoices || {} });
    if (d.ok === false && d.error) toast(d.error, true); else toast((d.message || '已同意').slice(0, 90));
    S.cfChoices = {};
    await renderConfirmView();
  });
}

async function decideConfirm(p, decision) {
  const alt = $('#cfAlt');
  const choice = alt ? alt.value : null;
  const checks = p.kind === 'publish' ? !!($('#cfC1') && $('#cfC1').checked && $('#cfC2') && $('#cfC2').checked) : false;
  const reason = $('#cfReason') ? ($('#cfReason').value || '').trim() : '';
  if (p.kind === 'review' && decision === 'reject' && !reason) { toast('请写一句驳回的理由', true); const t = $('#cfReason'); if (t) t.focus(); return; }
  const { data } = await post('/api/agent/decide', { store: S.base, week: S.week, id: p.id, decision, choice, checks, reason });
  if (!data.ok && data.error) return toast(data.error, true);
  const picked = p.kind === 'resolve' && decision !== 'reject' ? ((p.options || []).find((o) => o.key === choice) || { key: choice, text: p.text }) : null;
  toast(picked ? `已采纳：${p.appointment} ${optTitle(picked)}` : p.kind === 'review' ? (decision === 'reject' ? '已驳回，退回给客服重新联系顾客；客服记下后会再回到这里' : '已同意') : decision === 'reject' ? (data.message || '已记下：不采纳').slice(0, 60) : (data.message || '已采纳').slice(0, 60));
  await renderConfirmView();
}

async function agentDecide(id, decision, choice, checks) {
  const { data } = await post('/api/agent/decide', { store: S.base, week: S.week, id, decision, choice, checks });
  if (!data.ok && data.error) return toast(data.error, true);
  toast(decision === 'reject' ? '已记下：不采纳' : (data.message || '已采纳').slice(0, 60));
  AG.dirty = true;
  if (S.view === 'dashboard') { await load(); return; }
  await agentRefresh();
}

function durfillNote(A) {
  const d = A.durfill || {};
  if (!(d.rows || []).length) return '';
  const list = d.rows.map((r) => `${esc(r.id)}（${esc(r.date.slice(5))} ${esc(r.t)} ${esc(r.proj)}）表里没填时长，已按${esc(r.proj)}标准 ${esc(r.dur)} 分钟补上`).join('<br>');
  return d.acked
    ? `<div style="margin-top:10px;color:#05603a;background:#ecfdf3;border:1px solid #abefc6;border-radius:8px;padding:8px 10px;line-height:1.6"><b>按标准时长补的 ${d.rows.length} 单，店长已核对（${esc(d.acked)}）</b><br>${list}</div>`
    : `<div style="margin-top:10px;color:#93370d;background:#fffaeb;border:1px solid #fedf89;border-radius:8px;padding:8px 10px;line-height:1.6"><b>有 ${d.rows.length} 单表里没填时长，系统按项目标准时长补上了，请核对：</b><br>${list}
      ${isMgr() ? '<div style="margin-top:6px"><button class="btn ghost sm" id="durAck">我已核对</button> <span style="color:#667085">不对就去改预约表，保存后系统会重新读</span></div>' : ''}</div>`;
}

function drawResult(A) {
  const k = A.kpi;
  const inbox = A.inbox || [];
  $('#agResult').innerHTML = `
    <div class="card-head"><div><h3>这一周的结果</h3><div class="sub">${esc(A.label)}${k ? ' · ' + esc(k.status) : ''}</div></div></div>
    <div class="card-body">
      ${(A.block || []).length ? '<div class="empty" style="padding:14px 0"><b>这一周暂停中</b>预约表有问题，没有排班，也不显示缺口。</div>' : k ? `<div class="ag-kpis"><div><b>${k.total}</b><span>预约</span></div><div><b>${k.assigned}</b><span>已排上</span></div><div class="${k.gaps ? 'hot' : ''}"><b>${k.gaps}</b><span>缺口</span></div><div class="${k.pending ? 'warm' : ''}"><b>${k.pending}</b><span>等顾客回复</span></div></div>
        <div class="ag-links"><button class="btn ghost sm" data-go="dashboard">看班表和记录</button><button class="btn ghost sm" data-go="log">留痕与下载</button>${k.pending ? '<button class="btn ghost sm" data-go="notices">改约通知</button>' : ''}</div>`
      : '<div class="empty" style="padding:14px 0">这一周还没有排班数据</div>'}
      ${durfillNote(A)}
      <div class="ag-inbox"><b>收件箱</b> 预约表收件箱/${esc(A.store)}：${inbox.length ? inbox.map((f) => `${esc(f.file)}（${f.imported ? '已读取' : f.ok ? '还没读' : '读不懂'}）`).join('，') : '没有这一周的表'}</div>
      ${inbox.filter((f) => !f.ok).map((f) => `<div class="note bad" style="margin-top:8px;color:#b42318;background:#fef3f2;border:1px solid #fecdca;border-radius:8px;padding:8px 10px"><b>${esc(f.file)} 没有导入，表里有问题：</b><br>${(f.errors || []).map((e) => esc(e)).join('<br>') || '读不懂这张表'}<br><span style="color:#667085">改好后保存，系统会重新读；改好之前继续用上一次导入的数据。</span></div>`).join('')}
    </div>`;
  $$('#agResult [data-go]').forEach((b) => b.addEventListener('click', () => go(b.dataset.go)));
  const da = $('#durAck');
  if (da) da.addEventListener('click', async () => { const { data } = await post('/api/durfill/ack', { store: S.base, week: S.week }); if (data.ok) { toast('已记录：店长核对了按标准时长补的预约'); agentRefresh(); } else toast(data.error || '没记上', true); });
}

function carriedInLine() {
  const L = (S.data || {}).carriedIn || [];
  if (!L.length) return '';
  const gap = L.filter((x) => x.state === 'gap');
  return `<div class="ag-follow"><b>上一周顺延来 ${L.length} 位</b>${L.map((x) => `<div>${esc(x.id)}（原 ${esc(x.from)}，顾客 ${esc(x.customer)}）：${esc(x.result)}</div>`).join('')}<a data-go="gaps">${gap.length ? `去处理没排上的 ${gap.length} 位 ›` : '看来龙去脉 ›'}</a></div>`;
}

function followLines() {
  const d = S.data || {}, w = d.waitlist || [], c = d.carriedList || [];
  if (!w.length && !c.length && !(d.incoming || []).length) return '';
  return `<div class="ag-follow"><b>还在跟进</b>${w.map((g) => { const h = ((d.days || []).find((x) => x.date === g.date) || {}).holiday || ''; return `<div>${esc(g.id)} 顾客 ${esc(g.customer)}：候补 ${esc(g.wd)} ${esc(g.occ)}${/闭店/.test(h) ? '（那天闭店，等不到，建议顺延下周）' : ''}</div>`; }).join('')}${c.map((g) => `<div>${esc(g.id)} 顾客 ${esc(g.customer)}：${g.stage === 'wait' ? '顺延，等顾客回复' : g.stage === 'queued' ? '顾客已同意，等那周导入' : '已进那周，还没排上'}</div>`).join('')}${(d.incoming || []).map((n) => `<div>${esc(n.id)} 顾客 ${esc(n.c)}：从别的周约到这周，等顾客回话</div>`).join('')}<a data-go="notices">去看详情 ›</a></div>`;
}

function drawDeskDone(A) {
  const L = A.deskDone || [];
  const box = $('#agDesk');
  if (!box || S.view === 'agent') { if (box) box.hidden = true; return; }   // 客服记下的处理在“班表”页          // 班表页的右栏只放对话；客服记下的处理在班表下面
  box.hidden = !L.length || !isMgr();
  box.innerHTML = deskDoneHtml(L);
  bindReject('#agDesk', async () => { AG.dirty = true; await agentRefresh(); });
  bindAck('#agDesk', async () => { AG.dirty = true; await agentRefresh(); });
}

function drawDone(A) {
  const done = [...(A.decided || [])].reverse();
  const tag = { done: '已采纳', rejected: '没采纳', stale: '已被新建议替换', failed: '没成功' };
  $('#agDone').innerHTML = done.length ? `
    <details class="fold"><summary>最近处理 <small>${done.length} 条 · 点开看</small></summary>
    <div class="card-body"><ul class="ag-done">${done.map((p) => { const h = propHead(p).replace(/<[^>]+>/g, ''); const r = p.result ? String(p.result) : ''; return `<li><span class="st ${esc(p.status)}">${tag[p.status] || esc(p.status)}</span>${r && !h.includes(r.slice(0, 20)) ? `<details><summary>${h}</summary><div class="muted">${esc(r.slice(0, 120))}</div></details>` : h}</li>`; }).join('')}</ul></div></details>` : '';
  $('#agDone').hidden = !done.length;
}

async function gotoWeek(week) {
  if (!S.weeks.find((w) => w.week === week)) {
    const end = new Date(week + 'T00:00:00'); end.setDate(end.getDate() + 5);
    const lab = `${week.slice(5)} 至 ${String(end.getMonth() + 1).padStart(2, '0')}-${String(end.getDate()).padStart(2, '0')}`;
    S.weeks.push({ week, dataset: `${S.base}-${week.replace(/-/g, '')}`, label: lab, status: '还没有预约表', tag: '' });
    S.weeks.sort((a, b) => a.week.localeCompare(b.week));
    const sel = $('#weekSelect');
    sel.innerHTML = S.weeks.map((x) => `<option value="${esc(x.week)}">${esc(x.label)}${x.tag ? ' · ' + esc(x.tag) : ''} · ${esc(x.status)}</option>`).join('');
  }
  $('#weekSelect').value = week;
  $('#weekSelect').dispatchEvent(new Event('change'));
  const w = S.weeks.find((x) => x.week === week);
  toast('已切到 ' + w.label + ' 那一周');
}

/* 正在处理的这件事 + 开始新话题：做完一件事就折起来，大模型只看当前这件 */
function drawTopicBar(A) {
  const bar = $('#agTopicBar'); if (!bar) return;
  const t = A.topic;
  const has = t && (A.chat || []).length;
  if (!has) { bar.hidden = true; bar.innerHTML = ''; return; }
  bar.hidden = false;
  bar.innerHTML = `<span class="ag-topic-now">正在处理：<b>${esc(t.title || '排这一周')}</b></span><button class="btn ghost sm" id="agNewTopic" type="button" ${A.running ? 'disabled' : ''}>＋ 开始新话题</button>`;
  $('#agNewTopic').addEventListener('click', async () => {
    const { data } = await post('/api/agent/topic', { store: S.base, week: S.week });
    if (data && data.ok === false) return toast(data.error || '没有成功', true);
    await agentRefresh();
    const ta = $('#agText'); if (ta) ta.focus();
  });
}

async function agentSend(textArg) {
  const ta = $('#agText');
  const text = (textArg || (ta && ta.value) || '').trim();
  if (!text) return;
  if (ta) ta.value = '';
  // 换周只用左上角的周选择器；输入框里的话一律交给智能体（不再按“下周”“这一周”这类字眼自动跳周）
  const { data } = await post('/api/agent/run', { store: S.base, week: S.week, trigger: 'message', text });
  if (!data.started) return toast(data.reason || data.error || '没有启动', true);
  await agentRefresh();
  agentPoll();
}
