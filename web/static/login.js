const ROLE_NAME = { manager: '店长', staff: '客服' };
// 通过公开网址打开时，口令不是 11，提示改成“向发链接的人要口令”
if (!/^(127\.0\.0\.1|localhost)$/.test(location.hostname)) {
  const h = document.getElementById('codeHint');
  if (h) h.textContent = '访问口令请向发链接给你的人要（6 位数字）';
}
let role = 'manager';

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function setRole(r) {
  role = r;
  $$('#roles .role').forEach((x) => x.classList.toggle('active', x.dataset.role === r));
  $('#submit').textContent = `以${ROLE_NAME[r]}身份进入`;
  $('#error').textContent = '';
}
$$('#roles .role').forEach((b) => b.addEventListener('click', () => { setRole(b.dataset.role); $('#code').focus(); }));

// 记住上次选的门店和身份（只记在这台电脑的浏览器里）
try {
  const last = localStorage.getItem('tinglan.lastStore');
  if (last && $('#store').querySelector(`option[value="${last}"]`)) $('#store').value = last;
  const lr = localStorage.getItem('tinglan.lastRole');
  if (lr === 'manager' || lr === 'staff') setRole(lr);
} catch (e) { /* 忽略 */ }

async function login() {
  const store = $('#store').value;
  const code = $('#code').value.trim();
  const err = $('#error');
  const btn = $('#submit');
  if (!code) { err.textContent = '请输入访问口令'; $('#code').focus(); return; }
  btn.disabled = true;
  btn.textContent = '正在验证…';
  err.textContent = '';
  try {
    // 这台电脑上原来登录的身份先退出，避免两个身份混在一起
    const old = localStorage.getItem('tinglan.token');
    if (old) { try { await fetch('/api/logout', { method: 'POST', headers: { Authorization: 'Bearer ' + old } }); } catch (e) { /* 忽略 */ } }
    const res = await fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ role, store, code }) });
    const data = await res.json().catch(() => ({ ok: false, error: '服务器返回异常' }));
    if (!res.ok || !data.ok) throw new Error(data.error || '登录失败');
    localStorage.setItem('tinglan.token', data.token);
    localStorage.setItem('tinglan.role', data.role);
    localStorage.setItem('tinglan.store', data.store);
    localStorage.setItem('tinglan.lastStore', data.store);
    localStorage.setItem('tinglan.lastRole', data.role);
    // 新登录一律从“下周”开始看
    Object.keys(sessionStorage).filter((k) => k.startsWith('tinglan.week.') || k.startsWith('tinglan.chat.')).forEach((k) => sessionStorage.removeItem(k));
    location.href = '/';
  } catch (e) {
    btn.disabled = false;
    setRole(role);                 // 先恢复按钮文字（它会清空提示），再显示错误
    err.textContent = e.message;
  }
}

$('#submit').addEventListener('click', login);
$('#code').addEventListener('keydown', (e) => { if (e.key === 'Enter') login(); });

// 已经登录过：不自动跳走，只在按钮下面给一个“继续”的入口
const existing = localStorage.getItem('tinglan.token');
if (existing) {
  fetch('/api/session', { headers: { Authorization: 'Bearer ' + existing } })
    .then((r) => (r.ok ? r.json() : null))
    .then((sess) => {
      if (!sess) { ['tinglan.token', 'tinglan.role', 'tinglan.store'].forEach((k) => localStorage.removeItem(k)); return; }
      const b = $('#resume');
      b.textContent = `继续以 ${ROLE_NAME[sess.role] || sess.role} · ${sess.store} 进入 →`;
      b.hidden = false;
      b.addEventListener('click', () => { location.href = '/'; });
    })
    .catch(() => {});
}
