/* 客服助手：客服的首页。左边和助手对话（说顾客怎么回复、问问题），助手把能做的事整理好，客服点“确认”才写入；
   右边是要联系的顾客（先联系、后记回复），以及这一周的进度。 */
const DK = { data: null, busy: false, idle: null, sig: '' };

async function renderDesk() {
  if (S.view !== 'desk') return;
  if (!$('#deskRoot')) {
    $('#viewRoot').innerHTML = `<div id="deskRoot" class="agent-grid desk-grid">
      <section class="agent-main dk-list">
        <section class="card" id="dkCarry"></section>
        <section class="card" id="dkTodo"></section>
        <section class="card" id="dkGoal"></section>
        <section class="card" id="dkWeek"></section>
      </section>
      <aside class="agent-side dk-rail"><section class="card"><div id="dkHead"></div><div id="dkFlow" class="ag-flow dk-flow"></div>
        <div id="dkFocus"></div><div class="ag-compose"><textarea id="dkText" rows="1" placeholder="如：A0044 选第 2 个…"></textarea><button class="btn primary" id="dkSend" type="button">发送</button></div></section></aside>
    </div>`;
    const ta = $('#dkText');
    ta.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); deskSend(); } });
    $('#dkSend').addEventListener('click', () => deskSend());
    DK.sig = '';
  }
  await deskRefresh();
  if (S.deskPrefill && $('#dkText')) { $('#dkText').value = S.deskPrefill; S.deskPrefill = ''; $('#dkText').focus(); }
}

async function deskRefresh() {
  try { DK.data = (await api('/api/desk?store=' + encodeURIComponent(S.store))).data; } catch (e) { $('#dkFlow').innerHTML = `<div class="need">${esc(e.message)}</div>`; return; }
  if (S.view !== 'desk' || !$('#deskRoot')) return;
  const sig = JSON.stringify(DK.data);
  if (sig !== DK.sig) {
    DK.sig = sig;
    try { drawDesk(); } catch (e) {
      console.error(e);
      const box = $('#dkFlow'); if (box) box.innerHTML = `<div class="need">这一块没加载出来：${esc(e.message)}。点右上角刷新。</div>`;
    }
  }
  // Harness 那边整理好的回复卡是异步进来的：空闲时每 5 秒看一眼
  clearTimeout(DK.idle);
  if (S.view === 'desk') DK.idle = setTimeout(() => { if (S.view === 'desk') deskRefresh(); }, 5000);
}

function deskList() {
  const d = S.data || {};
  return [...(d.notices || []), ...(d.incoming || [])];
}

function drawDesk() {
  const d = S.data || {}, D = DK.data || { messages: [] };
  const L = deskList();
  const toContact = L.filter((n) => !n.sent), toReply = L.filter((n) => n.sent);
  $('#dkHead').innerHTML = `<div class="ag-head"><div class="ag-avatar dk-avatar">客</div>
    <div class="ag-title"><b>顾客服务</b><span>${esc(S.base)} · ${esc(weekText(d))} · 帮你联系顾客、听懂顾客的回复、回答问题</span></div>
    <div class="ag-actions">${D.harness ? '<span class="tag">Harness 智能体</span>' : (/大模型/.test(D.mode || '') ? `<span class="tag">已接 ${esc(D.mode)}</span>` : '<span class="tag warn" title="启动时没有填大模型 Key">未接大模型 · 本地规则</span>')}</div></div>`;
  const cp = document.querySelector('#deskRoot .ag-compose');
  if (D.harness && cp && cp.dataset.harness !== '1') {
    cp.dataset.harness = '1';
    cp.innerHTML = '<div class="hint">这一版在 Harness 窗口里对话：告诉它“A0004 联系上了，顾客选第 2 个”或“A0001 顾客说下周二下午两三点”。它整理好会出现在下面，点“确认”才记下。</div>';
  }
  // 正在跟进的这一位：后面不用再说编号；点“确认”记下顾客回复后自动结束
  const F = D.focus, fb = $('#dkFocus');
  if (fb) {
    fb.innerHTML = F ? `<div class="dk-focus"><div><b>正在跟进 ${esc(F.id)}</b> · 顾客 ${esc(F.customer)} · ${esc(F.proj)}${F.sent ? '' : ' · <span class="badge-wait">还没联系</span>'}
        <div class="muted">${esc((F.line || '').split(' · ').slice(2, -1).join(' · '))}</div>
        <div class="muted">接着说就行，不用再说编号；点“确认”记下顾客的回复后自动结束。</div></div>
        <button class="btn ghost sm" data-unfocus="1">结束 / 换人</button></div>` : '';
    $$('#dkFocus [data-unfocus]').forEach((b) => b.addEventListener('click', async () => { await post('/api/desk/focus', { store: S.store, id: '' }); await deskRefresh(); }));
  }
  const ta0 = $('#dkText');
  if (ta0) ta0.placeholder = F ? `接着说 ${F.id}，如：顾客选第 2 个…` : '如：A0044 选第 2 个…';
  const greet = deskGreeting(toContact, toReply);
  $('#dkFlow').innerHTML = `<div class="dk-msg assistant"><div class="dk-who">助手</div><div class="dk-text">${greet}</div></div>` +
    (D.messages || []).map(deskMsg).join('');
  const f = $('#dkFlow'); f.scrollTop = f.scrollHeight;
  $$('#dkFlow [data-apply]').forEach((b) => b.addEventListener('click', () => deskApply(b.dataset.apply, b.dataset.decision)));
  $$('#dkFlow [data-say]').forEach((b) => b.addEventListener('click', () => { $('#dkText').value = b.dataset.say; $('#dkText').focus(); }));

  $('#dkTodo').innerHTML = `<div class="card-head"><div><h3>要联系的顾客</h3><div class="sub">先联系顾客（发通知或打电话），再记顾客怎么说。也可以直接告诉右边的助手</div></div>
      <span class="status ${L.length ? 'warn' : ''}">${toContact.length} 位待联系 · ${toReply.length} 位等回复</span></div>
    <div class="card-body">${L.length ? deskOneByOne(L, toContact)
      : '<div class="empty"><b>现在没有要联系的顾客</b>店长把缺口交给客服问顾客后，会自动出现在这里。</div>'}</div>`;
  $$('#dkTodo [data-dsel]').forEach((el) => el.addEventListener('click', () => { S.dkSel = el.dataset.dsel; DK.sig = ''; drawDesk(); const c = $('#dkTodo .dk-card'); if (c) c.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); }));
  const log = [...(d.noticeLog || [])].reverse().slice(0, 6);
  const cin = d.carriedIn || [];
  const carry = $('#dkCarry');
  carry.hidden = !cin.length;
  carry.innerHTML = cin.length ? `<div class="card-head"><div><h3>上周顺延来的顾客</h3><div class="sub">为什么转过来 · 这周排上没有 · 要问顾客什么</div></div><span class="status warn">${cin.length} 位</span></div>
    <div class="card-body list">${cin.map((x) => `<div class="mini"><div class="id">${esc(x.id)}</div><div class="meta"><b>原 ${esc(x.from)} · 顾客 ${esc(x.customer)}</b><br>${esc(x.why || '')}<br><span class="muted">${esc(x.ask || '')}</span></div><span class="badge">${esc(x.result || '')}</span></div>`).join('')}</div>` : '';
  $('#dkWeek').innerHTML = `<div class="card-head"><div><h3>这一周</h3><div class="sub">${esc(d.status || '')}</div></div></div>
    <div class="card-body">
      <div class="ag-kpis"><div class="${toContact.length ? 'warm' : ''}"><b>${toContact.length}</b><span>待联系</span></div><div><b>${toReply.length}</b><span>已联系等回复</span></div><div><b>${(d.kpi || {}).gaps || 0}</b><span>缺口（店长处理）</span></div><div><b>${cin.length}</b><span>上周顺延来</span></div></div>
      ${log.length ? `<div class="dk-log"><b>最近记录</b>${log.map((r) => `<div><span>${esc((r['时间'] || '').slice(11, 16))}</span>${esc(r['内容'])}</div>`).join('')}</div>` : ''}
    </div>`;
  drawGoal();
  bindNoticeButtons('#dkTodo');
  $$('#dkTodo [data-dcopy]').forEach((el) => el.addEventListener('click', () => {
    const n = deskList().find((x) => x.id === el.dataset.dcopy && (x.src || '') === el.dataset.src);
    copyText(noticeText(n)).then(() => toast('通知已复制，发给顾客或打完电话后点“已联系顾客”')).catch(() => toast('复制失败', true));
  }));
}

/* 12-16：一次只展开一位顾客的卡片，下面是全部顾客的一张总表（参考店长的缺口总表），点一行换人 */
const dkKey = (n) => n.id + '|' + (n.src || '');
function deskOneByOne(L, toContact) {
  let cur = L.find((n) => dkKey(n) === S.dkSel) || toContact[0] || L[0];
  S.dkSel = dkKey(cur);
  const i = L.indexOf(cur);
  const prev = L[i - 1], next = L[i + 1];
  const nav = `<div class="dk-nav"><span class="status">第 ${i + 1} / ${L.length} 位</span><span class="grow"></span>
    <button class="btn ghost sm" ${prev ? `data-dsel="${esc(dkKey(prev))}"` : 'disabled'}>← 上一位</button><button class="btn ghost sm" ${next ? `data-dsel="${esc(dkKey(next))}"` : 'disabled'}>下一位 →</button></div>`;
  const rows = L.map((n) => `<tr class="${dkKey(n) === S.dkSel ? 'dk-on' : ''}" data-dsel="${esc(dkKey(n))}">
      <td><b>${esc(n.id)}</b><small>顾客 ${esc(n.c)}</small></td>
      <td>${n.from ? esc(slot(n.from)) : '—'}<small>${esc(n.proj || '')}</small></td>
      <td>${noticeKind(n)}</td>
      <td>${n.sent ? '<span class="badge-wait">已联系 · 等顾客回复</span>' : '<span class="dk-todo-dot">待联系</span>'}</td>
      <td class="gt-act">${dkKey(n) === S.dkSel ? '<span class="muted">正在看</span>' : '<button class="btn ghost sm" type="button">处理</button>'}</td></tr>`).join('');
  return `${nav}${deskCard(cur)}
    <div class="gt-h dk-all">全部 ${L.length} 位 · 点一行切换</div>
    <table class="gt dk-table"><thead><tr><th>预约</th><th>原来约的</th><th>怎么处理</th><th>进度</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
}

/* 客服的一张卡：分成 ① 联系顾客、② 顾客怎么说 两步；时段一行一个，“顾客选这个”就放在那一行 */
function deskCard(n) {
  const o = noticeOpts(n), sent = !!n.sent;
  const idAttr = `data-reply="${esc(n.id)}"${n.src ? ` data-src="${esc(n.src)}"` : ''}`;
  const btn = (answer, label, cls, title) => `<button class="btn ${cls} sm" ${idAttr} data-answer="${answer}"${title ? ` title="${esc(title)}"` : ''}>${label}</button>`;
  const pick = !['ask', 'inform', 'back', 'next'].includes(n.kind);
  const slotsLabel = n.kind === 'ask' ? '' : pick ? (o.length > 1 ? `给顾客选的时段（${o.length} 个）` : '建议改到') : n.kind === 'back' ? '候补的时间空出来了' : n.kind === 'inform' ? '已经排好的时间' : '建议改到';
  const slots = n.kind === 'ask' ? '<div class="dk-askline">这周排不开，问顾客哪些时间方便</div>'
    : `<ol class="cf-slots dk-slots${sent ? '' : ' compact'}">${o.map((x, i) => `<li><span class="n">${i + 1}</span><span class="t">${n.kind === 'next' && !n.pref ? '下周 ' : ''}${esc(slot(x))}</span>${sent && pick ? btn(i + 1, o.length > 1 ? '顾客选这个' : '顾客同意', 'soft') : ''}</li>`).join('')}</ol>`;
  // ② 顾客怎么说：主要答案 + 其他情况
  let main = '', other = [];
  if (n.kind === 'ask') { main = btn('pref', '顾客说了方便的时间', 'primary'); other = [btn('no', '顾客不约了', 'ghost')]; }
  else if (n.kind === 'inform') { main = btn(1, '顾客说可以', 'primary'); other = [btn('pref', '顾客说了别的方便时间', 'ghost'), btn('no', '顾客说这个时间不行', 'ghost')]; }
  else if (n.kind === 'back') { main = btn(1, '顾客还来', 'primary'); other = [btn('no', '顾客不来了', 'ghost')]; }
  else if (n.kind === 'next') { main = btn(1, '顾客同意', 'primary'); other = [btn('pref', '顾客说了别的方便时间', 'ghost'), btn('no', '顾客不要这个时间', 'ghost')]; }
  else {
    other = [btn('pref', '顾客说了别的方便时间', 'ghost'), btn('no', '都不方便', 'ghost')];
    if (!n.noWait) other.push(btn('wait', '愿意等原来的时间（候补）', 'ghost', '给的几个时间都不行，但顾客愿意等原来约的那个时间；一有人取消空出来，就先排回给他'));
  }
  const step1 = sent
    ? `<div class="dk-step done"><span class="dk-step-n">✓ 第一步</span><div class="dk-step-b"><div class="dk-step-t">已联系顾客 <small>${esc(String(n.sent).slice(11))}</small></div>
        <div class="dk-step-a"><button class="btn ghost sm" data-dcopy="${esc(n.id)}" data-src="${esc(n.src || '')}">再复制一次通知</button><details class="dk-note"><summary>看通知文字</summary><div class="note-text">${esc(noticeText(n))}</div></details></div></div></div>`
    : `<div class="dk-step now"><span class="dk-step-n">第一步</span><div class="dk-step-b"><div class="dk-step-t">联系顾客：复制通知发给顾客，或者打电话</div>
        <div class="dk-step-a"><button class="btn ghost sm" data-dcopy="${esc(n.id)}" data-src="${esc(n.src || '')}">复制通知</button><details class="dk-note"><summary>看通知文字</summary><div class="note-text">${esc(noticeText(n))}</div></details>
        <button class="btn primary sm dk-sent" data-sent="${esc(n.id)}${n.src ? `" data-src="${esc(n.src)}` : ''}">联系上了</button></div></div></div>`;
  const step2 = sent
    ? `<div class="dk-step now"><span class="dk-step-n">第二步</span><div class="dk-step-b"><div class="dk-step-t">顾客怎么说？${pick && o.length > 1 ? '<small>在上面的时段旁点“顾客选这个”</small>' : ''}</div>
        ${main ? `<div class="dk-step-a">${main}</div>` : ''}
        <div class="dk-other"><span>其他情况：</span>${other.join('')}</div></div></div>`
    : '<div class="dk-step later"><span class="dk-step-n">第二步</span><div class="dk-step-b"><div class="dk-step-t">顾客怎么说 <small>联系上顾客之后再记</small></div></div></div>';
  return `<article class="notice-card dk-card">
    <div class="dk-card-h"><div class="dk-card-id"><b>${esc(n.id)}</b><span>顾客 ${esc(n.c)}</span>${noticeKind(n)}${n.src ? `<small>来自 ${esc(n.src.slice(4, 8))}-${esc(n.src.slice(8))} 那周</small>` : ''}</div>${noticeState(n)}</div>
    <div class="dk-orig">${n.from ? `<span>原来约的</span><b>${esc(slot(n.from))}</b>` : ''}<span class="dk-proj">${esc(n.proj || '')}</span>${n.noWait ? '<span class="dk-warn" title="那天是公众假期、门店闭店，不能候补原时间">假期闭店 · 不能候补</span>' : ''}</div>
    ${rejNote(n)}${carryNote(n)}
    ${!sent && n.kind !== 'ask' && o.length ? `<details class="dk-fold"><summary>${n.kind === 'back' ? '空出来的时间' : n.kind === 'inform' ? '排好的时间' : '可选时段'} ${o.length} 个 · 点开看</summary>${slots}</details>` : `${slotsLabel ? `<div class="dk-lab">${slotsLabel}</div>` : ''}${slots}`}
    <div class="dk-steps">${step1}${step2}</div>
  </article>`;
}

/* 客服智能体的目标和进度（程序算的）：处理到哪了、卡在哪、待办、下一位 */
function drawGoal() {
  const g = (DK.data || {}).progress;
  const box = $('#dkGoal');
  if (!g) { box.innerHTML = ''; box.hidden = true; return; }
  box.hidden = false;
  const pct = g.total ? Math.round(100 * g.done / g.total) : 100;
  box.innerHTML = `<div class="card-head"><div><h3>这一周的目标</h3><div class="sub">${esc(g.goal)}</div></div></div>
    <div class="card-body">
      <div class="dk-bar"><i style="width:${pct}%"></i></div>
      <div class="dk-prog">要联系 <b>${g.total}</b> 位：处理完 <b>${g.done}</b> · 等回复 <b>${g.waiting}</b> · 待联系 <b>${g.toContact}</b>${g.stuck.length ? ` · <span class="bad">卡住 ${g.stuck.length}</span>` : ''}</div>
      ${g.stuck.length ? `<div class="dk-stuck"><b>卡住的</b>${g.stuck.map((x) => `<div>${esc(x.id)}：${esc(x.why)}</div>`).join('')}</div>` : ''}
      ${g.todo.length ? `<div class="dk-stuck todo"><b>智能体发现的待办</b>${g.todo.map((x) => `<div>${esc(x)}</div>`).join('')}</div>` : ''}
      ${g.next ? `<div class="dk-next">下一位：<b>${esc(g.next.id)}</b>（顾客 ${esc(g.next.customer)}）<button class="chip" data-say="下一个">带出下一位</button></div>` : '<div class="dk-next">这一周要联系的顾客都处理完了。</div>'}
    </div>`;
  $$('#dkGoal [data-say]').forEach((b) => b.addEventListener('click', () => { $('#dkText').value = b.dataset.say; deskSend(); }));
}

/* 上一周顺延来的那单：在客服这边也说清楚来龙去脉，打电话时心里有数 */
function carryNote(n) {
  const a = ((S.data || {}).carriedIn || []).find((x) => x.id === n.id);
  return a ? `<div class="carry-line">↩ 上周 ${esc(a.from)} 顺延来：${esc(a.why)}。${esc(a.ask)}</div>` : '';
}

function deskGreeting(toContact, toReply) {
  if (!toContact.length && !toReply.length) return '你好！这一周现在没有要联系的顾客。有问题可以直接问我，比如“A0035 为什么要改约？”“周五谁上班？”';
  const first = toContact[0] || toReply[0];
  const names = toContact.slice(0, 4).map((n) => `${esc(n.id)}（顾客 ${esc(n.c)}）`).join('、');
  return `你好！这一周${toContact.length ? `有 <b>${toContact.length} 位</b>顾客要联系：${names}${toContact.length > 4 ? ' 等' : ''}` : ''}${toReply.length ? `${toContact.length ? '；' : ''}<b>${toReply.length} 位</b>已经联系过、在等顾客回话` : ''}。<br>
    先从 <b>${esc(first.id)}</b> 开始：通知在右边，复制发给顾客或打电话。联系上了直接告诉我顾客怎么说，我整理好给你确认，确认了就记上；顾客同意的时间会直接排进草稿。
    <div class="dk-chips"><button class="chip" data-say="${esc(first.id)} 打过电话了，顾客选第 1 个">${esc(first.id)} 顾客选第 1 个</button><button class="chip" data-say="${esc(first.id)} 顾客说周四上午方便，你们安排">顾客说了方便的时间</button><button class="chip" data-say="${esc(first.id)} 为什么要改约？">${esc(first.id)} 为什么要改约？</button><button class="chip" data-say="${esc(first.id)} 的通知怎么写">通知怎么写</button></div>`;
}

function deskMsg(m) {
  if (m.role === 'user') return `<div class="ag-user"><span>你</span>${esc(m.text)}</div>`;
  const st = m.staged || [];
  const card = st.length ? `<div class="dk-staged ${m.status}">
      <ul>${st.map((x) => `<li><b>${esc(x.id)}</b>${x.customer ? ` 顾客 ${esc(x.customer)}` : ''} · ${x.type === 'contact' ? '<span class="badge-wait">记为已联系</span>' : `<span class="${/^\d$/.test(x.answer) ? 'badge-ok' : 'badge-wait'}">${esc(x.label)}</span>${x.needContact ? ' <span class="muted">（先记为已联系）</span>' : ''}${/^\d$/.test(x.answer) ? ' <span class="muted">→ 直接排进草稿</span>' : ''}${x.said ? `<div class="pref-lines"><div><span>客服说</span>${esc(x.said)}</div><div><span>${x.byAI ? 'AI 理解成' : '程序理解成'}</span>${esc(x.meaning || x.pref || '')}</div><div class="${x.warn ? 'bad' : 'ok'}"><span>程序查过</span>${esc(x.check || '')}${x.warn ? '<br>顾客坚持就点“确认”照记，店长再想办法；最好先问顾客换不换。' : ''}</div></div>`
        : x.check ? `<div class="pref-res ${x.warn ? 'bad' : 'ok'}">${esc(x.check)}${x.warn ? '<br>顾客坚持就点“确认”照记，店长再想办法；最好先问顾客换不换。' : ''}</div>` : ''}`}</li>`).join('')}</ul>
      ${m.status === 'open' ? `<div class="todo-btns"><button class="btn ghost sm" data-apply="${esc(m.id)}" data-decision="reject">不对，不记</button><button class="btn primary sm" data-apply="${esc(m.id)}" data-decision="accept">确认</button></div>`
        : `<div class="muted" style="font-size:0.875rem">${{ done: '已记录', partial: '部分记上了', cancelled: '没记' }[m.status] || ''}</div>`}</div>` : '';
  return `<div class="dk-msg assistant"><div class="dk-who">助手${m.source ? ` · ${esc(m.source)}` : ''}</div><div class="dk-text">${esc(m.text).replace(/\n/g, '<br>')}</div>${m.steps && m.steps.length ? `<div class="dk-steps">查了：${m.steps.map(esc).join(' · ')}</div>` : ''}${card}</div>`;
}

async function deskSend() {
  const ta = $('#dkText'), text = (ta.value || '').trim();
  if (!text || DK.busy) return;
  DK.busy = true; $('#dkSend').disabled = true; $('#dkSend').textContent = '想一想…';
  ta.value = '';
  DK.data.messages = [...(DK.data.messages || []), { role: 'user', text }, { role: 'assistant', text: '正在看……' }];
  drawDesk();
  const { data } = await post('/api/desk/chat', { store: S.store, text });
  DK.busy = false; $('#dkSend').disabled = false; $('#dkSend').textContent = '发送';
  if (!data.ok) toast(data.error || '没理解', true);
  await deskRefresh();
}

async function deskApply(mid, decision) {
  $$('#dkFlow [data-apply]').forEach((b) => { b.disabled = true; });
  const { data } = await post('/api/desk/apply', { store: S.store, mid, decision });
  if (data.error) toast(data.error, true);
  else if (decision === 'accept') toast(data.applied ? '已记录，店长那边同步看到' : '有几条没记上，看助手的说明', !data.applied);
  await load();
}
