'use strict';

const $ = id => document.getElementById(id);
const S = {
  cfg: {}, cur: 'root', items: [], tasks: [], tab: 'browse',
  stack: [{id: 'root', name: '我的云盘'}],
  filter: '', history: [], peak: 0, account: null, mode: 'authorization',
  lastAccount: null, version: null, lastStatus: {}, logTimer: null, logDebounce: null,
  syncs: [], editingSync: null, prefs: readUiPrefs(), mounts: [],
  syncStep: 1, syncCrumb: [{id: 'root', name: '全部文件'}], syncPick: '/', syncItems: [],
  syncPlan: {mode: 'interval', at: '21:00', weekday: 0, catchUp: true, runNow: true, cron: '0 3 * * *'},
  syncDirId: 'root', syncOffset: 0, syncTotal: 0, syncHasMore: false,
};

function readUiPrefs() {
  try {
    const v = JSON.parse(localStorage.getItem('uiPrefs') || '{}');
    return {
      theme: ['light', 'dark', 'auto'].includes(v.theme) ? v.theme : 'light',
      defaultTab: ['browse', 'tasks', 'sync', 'speed', 'share'].includes(v.defaultTab) ? v.defaultTab : 'browse',
    };
  } catch (e) { return {theme: 'light', defaultTab: 'browse'}; }
}

function saveUiPrefs(patch) {
  S.prefs = Object.assign({}, S.prefs, patch);
  try { localStorage.setItem('uiPrefs', JSON.stringify(S.prefs)); } catch (e) { /* 隐私模式忽略 */ }
}

function isDarkTheme(theme) {
  return theme === 'dark' || (theme === 'auto' &&
    !!(window.matchMedia && matchMedia('(prefers-color-scheme: dark)').matches));
}

function applyTheme(theme) {
  const dark = isDarkTheme(theme);
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', dark ? '#0b1220' : '#ffffff');
  document.querySelectorAll('[data-theme-set]').forEach(b =>
    b.classList.toggle('active', b.dataset.themeSet === theme));
}

function setTheme(theme) {
  saveUiPrefs({theme});
  applyTheme(theme);
}

// ---------------- 登录（账号密码） ----------------
// 面板只有「账号 + 密码登录」这一条入口：登录后由服务端下发 HttpOnly cookie，
// 前端不再保存任何令牌，也不再支持把口令拼在链接或请求头里。
let loginPending = false;

function showLogin(message, tone) {
  const gate = $('loginGate');
  if (!gate) return;
  gate.hidden = false;
  document.body.classList.add('locked');
  const err = $('loginError');
  if (message) {
    err.textContent = message;
    err.hidden = false;
    err.classList.toggle('info', tone === 'info');
  } else {
    err.hidden = true;
    err.textContent = '';
    err.classList.remove('info');
  }
  const user = $('loginUser');
  if (user && !user.value) user.value = 'admin';
  applyLoginHints();
}

// 首次使用时切换到设置表单；完成设置后再显示账号密码登录。
let loginSessionCache = null;

async function applyLoginHints() {
  const foot = $('loginFoot');
  const loginFields = $('loginFields');
  const setupFields = $('setupFields');
  if (!foot) return;
  let setupPending = false;
  let recovery = null;
  try {
    const s = await api('/session');
    loginSessionCache = s;
    setupPending = !!(s && (s.setup_pending || s.initial_password_pending));
    recovery = s && s.recovery;
  } catch (e) { /* 拿不到状态时保守显示登录表单 */ }
  if (loginFields) loginFields.hidden = setupPending;
  if (setupFields) setupFields.hidden = !setupPending;
  if (setupPending) {
    foot.textContent = '首次使用需要先设置面板密码；设置完成后会自动进入。';
    try { $('setupPass').focus(); } catch (e) { /* 忽略焦点异常 */ }
  } else {
    foot.textContent = recovery && recovery.enabled
      ? '已配置邮箱找回；也可点「忘记密码？」查看 NAS 本地重置方式。'
      : '未配置邮箱找回；忘记密码需按提示在 NAS 本地重置。';
    try { $('loginPass').focus(); } catch (e) { /* 忽略焦点异常 */ }
  }
  renderRecoveryLogin(recovery);
}

function renderRecoveryLogin(recovery) {
  const box = $('recoveryLogin');
  if (!box) return;
  const enabled = !!(recovery && recovery.enabled);
  box.hidden = !enabled;
  if (!enabled) return;
  $('resetEmail').value = recovery.email || '';
  $('recoveryStep1').hidden = false;
  $('recoveryStep2').hidden = true;
  $('resetCode').value = '';
  $('resetNewPass').value = '';
  $('resetConfirmPass').value = '';
}

function hideLogin() {
  const gate = $('loginGate');
  if (gate) gate.hidden = true;
  document.body.classList.remove('locked');
}

async function toggleForgotBox() {
  const box = $('forgotBox');
  const recoveryBox = $('recoveryLogin');
  if (!box) return;
  if (!box.hidden) { box.hidden = true; return; }
  box.textContent = '正在读取重置方式…';
  box.hidden = false;
  try {
    const r = await fetch('/api/reset-help', {credentials: 'same-origin'});
    const d = await r.json();
    const ol = document.createElement('ol');
    (d.steps || []).forEach(txt => {
      const li = document.createElement('li');
      li.textContent = String(txt).replace(/^\d+\.\s*/, '');
      ol.appendChild(li);
    });
    box.textContent = '';
    box.appendChild(ol);
    if (d.note) {
      const note = document.createElement('div');
      note.className = 'lh-note';
      note.textContent = d.note;
      box.appendChild(note);
    }
    const enabled = !!(d.recovery && d.recovery.enabled);
    if (recoveryBox) recoveryBox.hidden = !enabled;
    if (enabled) {
      $('resetEmail').value = d.recovery.email || '';
      $('recoveryStep1').hidden = false;
      $('recoveryStep2').hidden = true;
      $('resetCode').value = '';
      $('resetNewPass').value = '';
      $('resetConfirmPass').value = '';
    }
  } catch (e) {
    box.textContent = '读取失败：' + (e.message || '网络异常');
  }
}

async function sendRecoveryCode() {
  const email = ($('resetEmail').value || '').trim();
  if (!email) { toast('请填写已配置的找回邮箱', true); return; }
  const btn = $('sendCodeBtn');
  btn.disabled = true;
  try {
    await api('/recovery/start', {method: 'POST', body: JSON.stringify({email})});
    $('recoveryStep1').hidden = true;
    $('recoveryStep2').hidden = false;
    $('resetCode').focus();
    toast('验证码已发送，请查收邮箱');
  } catch (e) {
    toast(e.message || '验证码发送失败', true);
  } finally {
    btn.disabled = false;
  }
}

async function verifyRecoveryReset() {
  const email = ($('resetEmail').value || '').trim();
  const code = ($('resetCode').value || '').trim();
  const password = $('resetNewPass').value || '';
  const confirm = $('resetConfirmPass').value || '';
  if (!email || !code) { toast('请填写邮箱和验证码', true); return; }
  if (password !== confirm) { toast('两次输入的新密码不一致', true); return; }
  const btn = $('resetSubmitBtn');
  btn.disabled = true;
  try {
    await api('/recovery/verify', {
      method: 'POST',
      body: JSON.stringify({
        email,
        code,
        new_password: password,
        confirm_password: confirm
      })
    });
    toast('密码已重置，请使用新密码登录');
    $('recoveryLogin').hidden = true;
    $('loginPass').value = '';
    $('loginPass').focus();
    await applyLoginHints();
  } catch (e) {
    toast(e.message || '重置失败', true);
  } finally {
    btn.disabled = false;
  }
}

async function submitSetup(ev) {
  if (ev) ev.preventDefault();
  if (loginPending) return;
  const pass = $('setupPass').value || '';
  const confirm = $('setupConfirmPass').value || '';
  const err = $('loginError');
  const btn = $('setupSubmit');
  if (!pass || !confirm) {
    err.textContent = '请填写密码并确认';
    err.hidden = false;
    return;
  }
  if (pass !== confirm) {
    err.textContent = '两次输入的密码不一致';
    err.hidden = false;
    return;
  }
  loginPending = true;
  if (btn) { btn.disabled = true; btn.textContent = '设置中…'; }
  try {
    const r = await fetch('/api/setup', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({password: pass, confirm_password: confirm}),
    });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.detail || ('HTTP ' + r.status));
    err.hidden = true;
    $('setupPass').value = '';
    $('setupConfirmPass').value = '';
    hideLogin();
    await boot();
  } catch (e) {
    err.textContent = e.message || '首次设置失败';
    err.hidden = false;
    $('setupPass').select();
  } finally {
    loginPending = false;
    if (btn) { btn.disabled = false; btn.textContent = '设置并进入'; }
  }
}

async function submitLogin(ev) {
  if (ev) ev.preventDefault();
  if (loginPending) return;
  const user = ($('loginUser').value || '').trim();
  const pass = $('loginPass').value || '';
  const err = $('loginError');
  const btn = $('loginSubmit');
  if (!user || !pass) {
    err.textContent = '账号和密码都要填';
    err.hidden = false;
    return;
  }
  loginPending = true;
  if (btn) { btn.disabled = true; btn.textContent = '登录中…'; }
  try {
    const r = await fetch('/api/login', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({username: user, password: pass}),
    });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) {
      if (r.status === 409 && body.detail && String(body.detail).includes('首次设置')) {
        await applyLoginHints();
        throw new Error(body.detail);
      }
      throw new Error(body.detail || ('HTTP ' + r.status));
    }
    err.hidden = true;
    $('loginPass').value = '';
    hideLogin();
    await boot();
  } catch (e) {
    err.textContent = e.message || '登录失败';
    err.hidden = false;
    $('loginPass').select();
  } finally {
    loginPending = false;
    if (btn) { btn.disabled = false; btn.textContent = '登录'; }
  }
}

async function api(path, opts = {}) {
  const headers = Object.assign({'Content-Type': 'application/json'}, opts.headers || {});
  let r;
  try {
    r = await fetch('/api' + path, Object.assign({}, opts, {headers, credentials: 'same-origin'}));
  } catch (e) {
    throw new Error('网络请求失败，面板服务是否在运行？');
  }
  const body = await r.json().catch(() => ({}));
  if (r.status === 401) {
    const code = body.code || '';
    if (code === 'login_required') {
      showLogin('登录已失效，请重新输入密码');
      throw new Error('请先登录');
    }
    throw new Error(body.detail || '没有权限');
  }
  if (!r.ok) throw new Error(body.detail || body.message || ('HTTP ' + r.status));
  return body;
}

function fmtSize(n) {
  n = Number(n || 0);
  if (n <= 0) return '—';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n : n.toFixed(n < 10 ? 2 : 1)) + u[i];
}
function fmtSpeed(n) { return n > 0 ? fmtSize(n) + '/s' : '—'; }
function fmtEta(s) {
  if (!s || s <= 0) return '';
  if (s < 60) return s + ' 秒';
  if (s < 3600) return Math.round(s / 60) + ' 分';
  return (s / 3600).toFixed(1) + ' 小时';
}
function fmtTime(t) {
  if (!t) return '—';
  // 后端统一给秒级时间戳，毫秒值（>1e12）直接透传，避免出现 1970
  const ms = typeof t === 'number' ? (t < 1e12 ? t * 1000 : t) : t;
  const d = new Date(ms);
  if (isNaN(d.getTime())) return String(t).slice(0, 16).replace('T', ' ');
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function fmtDate(ms) {
  if (!ms) return '—';
  const d = new Date(ms);
  if (isNaN(d.getTime())) return '—';
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}

let toastTimer = null;
function toast(msg, isErr) {
  const el = $('toast');
  el.textContent = msg;
  el.className = 'toast show' + (isErr ? ' err' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, isErr ? 5000 : 2400);
}

const ICON = {
  folder: '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4l2 2.5h9A1.5 1.5 0 0 1 21 10v8A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z"/></svg>',
  file: '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h7l5 5v13H6z"/><path d="M13 3v5h5"/></svg>',
  dl: '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v10"/><path d="m7.5 10 4.5 4.5 4.5-4.5"/><path d="M5 19h14"/></svg>',
};

// ---------------- tabs ----------------
function switchTab(tab, updateUrl = true) {
  S.tab = tab;
  document.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tab));
  for (const name of ['browse', 'tasks', 'sync', 'speed', 'share']) {
    const sec = $('tab-' + name);
    if (sec) sec.hidden = name !== tab;
  }
  if (updateUrl) {
    const url = new URL(location.href);
    url.searchParams.set('tab', tab);
    history.replaceState(null, '', url);
  }
  if (tab === 'tasks') loadTasks();
  if (tab === 'speed') { loadTasks(); drawChart(); }
  if (tab === 'sync') loadSyncs();
  if (tab === 'share') loadShares();
}

// ---------------- config / settings ----------------
async function loadConfig() {
  S.cfg = await api('/config');
  $('cfgDownload').value = S.cfg.download_root || '';
  $('cfgMaxTasks').value = S.cfg.max_tasks || 2;
  $('cfgThreads').value = S.cfg.threads || 8;
  $('cfgConflict').value = S.cfg.name_conflict || 'rename';
  $('cfgReserve').value = S.cfg.reserve_gb ?? 1;
  $('cfgSpeedLimit').value = S.cfg.speed_limit_mbps ?? 0;
  $('cfgRetry').value = S.cfg.retry_count ?? 3;
  $('cfgRetryInterval').value = S.cfg.retry_interval ?? 30;
  $('cfgMaxHistory').value = S.cfg.max_history ?? 200;
  $('cfgSyncInterval').value = S.cfg.sync_interval_min ?? 60;
  $('cfgSyncMax').value = S.cfg.sync_max_per_run ?? 50;
  $('cfgSyncLocal').value = S.cfg.sync_local_dir || '139同步';
  $('cfgNotify').checked = !!S.cfg.notify_browser;
  $('cfgAuto').checked = S.cfg.auto_start !== false;
  $('cfgAuth').placeholder = S.cfg.authorization_set
    ? '已保存授权串，留空表示不修改' : '粘贴 Basic 后面那段 base64';
  $('cfgCookies').placeholder = S.cfg.mail_cookies_set
    ? '已保存 Cookie，留空表示不修改' : 'mail.10086.cn 的完整 Cookie';
  $('cfgUser').value = S.cfg.username || '';
  if (S.cfg.authorization_set) selectMode('authorization');
  else if (S.cfg.mail_cookies_set) selectMode('cookies');
  $('destPath').textContent = S.cfg.download_root || '/downloads';
  try { await loadMounts(); } catch (e) { /* 挂载点读不到不影响其它设置展示 */ }
}

// 容器内真实可选的目录：用户最容易把宿主路径（/vol3/...）填进来，先摆出可选项
// 下载目录被自动回退时（多半是授权被撤销）在页面上说一声，别让人以为文件下到了别处
async function checkDownloadFallback() {
  try {
    const st = await api('/status?fallback=1');
    const fb = st && st.download_root_fallback;
    if (!fb || !fb.from) return;
    const el = $('cfgDownload');
    if (el) el.value = fb.to || '';
    toast(`原下载目录 ${fb.from} 已不可用（授权可能被撤销），已回退到 ${fb.to}`, true);
  } catch (e) { /* 状态接口失败不影响主流程 */ }
}

async function loadMounts() {
  const sel = $('cfgDownloadSel');
  if (!sel) return;
  try {
    const data = await api('/mounts');
    S.mounts = data.mounts || [];
    renderStorage(data.storage);
  } catch (e) { S.mounts = []; }
  const current = ($('cfgDownload').value || '').trim();
  sel.innerHTML = '';
  S.mounts.forEach(m => {
    const o = document.createElement('option');
    o.value = m.path;
    if (m.kind === 'appdata') {
      // 应用数据卷（系统卷）能写，但存大文件会把系统盘写满，只读展示不给选
      o.textContent = `${m.path}（应用数据卷，不建议当下载目录）`;
      o.disabled = m.path !== current;   // 已经选着它了，至少能显示出来再改
    } else if (m.state === 'missing') {
      // 授权了但这台机器没把它挂进容器：列出来解释原因，但不让选
      o.textContent = `${m.path}（旧版授权目录，本版不再自动挂载）`;
      o.disabled = true;
    } else {
      const size = m.free_gb == null ? '' : `，剩余 ${m.free_gb}GB`;
      // 选项只放容器路径（手机上够短），宿主路径放到下面的说明里
      o.textContent = `${m.path}（${m.writable ? '可写' : '只读'}${size}）`;
      if (!m.writable) o.disabled = true;
    }
    sel.appendChild(o);
  });
  const custom = document.createElement('option');
  custom.value = '__custom__';
  custom.textContent = S.mounts.length ? '自定义路径…' : '（没读到挂载点，手动填写）';
  sel.appendChild(custom);
  const hit = S.mounts.find(m => m.path === current);
  sel.value = hit ? hit.path : '__custom__';
  toggleCustomDir();
  renderDownloadHint();
}

// 只有选「自定义路径」时才露出输入框：平时就一个下拉，选完即用
function toggleCustomDir() {
  const sel = $('cfgDownloadSel');
  const input = $('cfgDownload');
  if (!sel || !input) return;
  const custom = sel.value === '__custom__';
  input.classList.toggle('is-hidden', !custom);
  if (!custom && sel.value) input.value = sel.value;
  return custom;
}

function renderStorage(storage) {
  const box = $('storageCheck');
  const rows = $('storageRows');
  if (!box || !rows) return;
  const items = (storage && storage.items) || [];
  if (!items.length) { box.hidden = true; rows.innerHTML = ''; return; }
  box.hidden = false;
  rows.innerHTML = items.map(it => {
    const state = it.mounted === false ? '<span class="s-bad">未挂载</span>'
      : it.writable ? '<span class="s-ok">可写</span>' : '<span class="s-bad">只读</span>';
    const free = it.free_gb == null ? '' : `剩余 ${it.free_gb}GB`;
    const src = it.share_path || it.mount_source || '—';
    const meta = [free, it.fstype].filter(Boolean).join(' · ');
    let hint = '';
    if (it.mounted === false) {
      hint = `<span class="s-hint">${esc(it.hint || '')}</span>`;
    } else if (!it.writable) {
      hint = `<span class="s-hint">${esc(it.write_error || '')}${it.hint ? '｜' + esc(it.hint) : ''}</span>`;
    }
    return `<div class="storage-row">
      <span class="s-path">${esc(it.path)}</span>${state}
      <span class="s-meta">来源 ${esc(src)}${meta ? ' · ' + esc(meta) : ''}</span>${hint}
    </div>`;
  }).join('');
}

async function checkStorage(force) {
  const btn = $('storageRecheck');
  if (btn) btn.disabled = true;
  try {
    const st = await api('/storage');
    renderStorage(st);
    if (force) {
      const bad = (st.items || []).filter(i => i.mounted !== false && !i.writable);
      toast(bad.length ? `${bad.map(i => i.path).join('、')} 不能写，看下方原因` : '所有下载落点都可写', !!bad.length);
    }
  } catch (e) {
    if (force) toast(e.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderDownloadHint() {
  const hint = $('cfgDownloadHint');
  if (!hint) return;
  const value = ($('cfgDownload').value || '').trim();
  const usable = S.mounts.filter(m => m.state !== 'missing');
  const missing = S.mounts.filter(m => m.state === 'missing');
  const writable = usable.filter(m => m.writable);
  hint.classList.remove('warn-text');

  if (!S.mounts.length) {
    hint.textContent = '还没挂载下载目录：应用中心 → 139 下载器 → 设置 → 下载位置，保存后回这里刷新。';
    hint.classList.add('warn-text');
    return;
  }
  if (missing.length) {
    hint.textContent = `${missing.map(m => m.path).join('、')} 是旧版「授权目录」加的，本版不再自动挂载：到 应用设置 → 下载位置 改成容器内的挂载点。`;
    hint.classList.add('warn-text');
    return;
  }
  const under = writable.some(m => value.startsWith(m.path.replace(/\/$/, '') + '/'));
  if (value && !usable.some(m => m.path === value) && !under) {
    hint.textContent = `「${value}」不在容器里，保存会失败。可选：${writable.map(m => m.path).join('、') || '（当前没有可写挂载）'}`;
    hint.classList.add('warn-text');
    return;
  }
  const picked = usable.find(m => m.path === value)
    || usable.find(m => m.kind === 'authorized' && value.startsWith(m.path.replace(/\/$/, '') + '/'));
  const where = picked && picked.kind === 'authorized' && picked.source && picked.source !== picked.path
    ? `当前目录在宿主上是 ${picked.source}。` : '';
  hint.textContent = where + '想换目录：应用中心 → 139 下载器 → 设置 → 下载位置，保存后容器会按新路径重建。';
}

async function loadVersion() {
  try {
    const v = await api('/version');
    S.version = v;
    $('verBadge').textContent = 'v' + v.version;
    $('verBadge').title = 'Python ' + v.python;
    const fv = $('footVer'); if (fv) fv.textContent = 'v' + v.version;
    const mv = $('menuVer'); if (mv) mv.textContent = 'v' + v.version;
  } catch (e) { /* 旧后端没有 /api/version 时忽略 */ }
}

function openSettings() { $('settingsModal').classList.add('show'); loadConfig().catch(e => toast(e.message, true)); }
function closeSettings() { $('settingsModal').classList.remove('show'); }


// ---------------- 设置菜单 ----------------
function toggleSettingsMenu(force) {
  const menu = $('settingsMenu');
  const wrap = menu.closest('.menu-wrap');
  const show = force === undefined ? !menu.classList.contains('show') : !!force;
  menu.classList.toggle('show', show);
  wrap.classList.toggle('open', show);
  $('settingsBtn').setAttribute('aria-expanded', show ? 'true' : 'false');
  if (show) loadVersion().catch(() => {});
}

function closeSettingsMenu() {
  const menu = $('settingsMenu');
  if (!menu) return;
  menu.classList.remove('show');
  menu.closest('.menu-wrap').classList.remove('open');
  $('settingsBtn').setAttribute('aria-expanded', 'false');
}

function openAppearance() {
  $('prefDefaultTab').value = S.prefs.defaultTab;
  applyTheme(S.prefs.theme);
  $('appearanceModal').classList.add('show');
}

async function openSyncDefaults() {
  try { await loadConfig(); } catch (e) { toast(e.message, true); }
  $('syncDefaultsModal').classList.add('show');
}

async function saveSyncDefaults() {
  const payload = {
    sync_interval_min: Number($('cfgSyncInterval').value || 60),
    sync_max_per_run: Number($('cfgSyncMax').value || 50),
    sync_local_dir: $('cfgSyncLocal').value.trim() || '139同步',
  };
  try {
    await api('/config', {method: 'POST', body: JSON.stringify(payload)});
    toast('同步默认已保存');
    $('syncDefaultsModal').classList.remove('show');
    await loadConfig();
  } catch (e) { toast(e.message, true); }
}

const SUPPORT_IMGS = {
  wechat: {src: '/static/support-wechat.png', file: '微信赞赏码.png'},
  alipay: {src: '/static/support-alipay.png', file: '支付宝赞赏码.png'},
};

// 每种收款码下面的一句操作指引
const SUPPORT_CAPTIONS = {
  wechat: '保存收款码后，在微信中从相册扫一扫，金额随心。',
  alipay: '保存收款码后，打开支付宝「扫一扫」，金额随心。',
};

// 带版本参数，换图后不用教用户清缓存
function supportSrc(kind) {
  const conf = SUPPORT_IMGS[kind] || SUPPORT_IMGS.wechat;
  const ver = (S.version && S.version.version) ? S.version.version : '';
  return conf.src + (ver ? '?v=' + ver : '');
}

const INFO = {
  support: {
    title: '支持作者',
    body: `<p class="support-lead">如果它让你的下载省心了一点，<br>欢迎请我喝杯咖啡。</p>
      <p class="muted">你的支持，是继续维护和改进的动力。</p>
      <div class="support-box">
        <div class="support-tabs">
          <button class="support-tab active" type="button" data-support-tab="wechat">微信</button>
          <button class="support-tab" type="button" data-support-tab="alipay">支付宝</button>
        </div>
        <div class="support-stage">
          <img id="supportImg" alt="赞赏码" src="${supportSrc('wechat')}">
          <div class="support-missing" id="supportMissing" hidden>
            赞赏码还没配置：把收款码图片放到 <code>app/static/support-wechat.png</code> 与
            <code>app/static/support-alipay.png</code> 后重启容器。
          </div>
        </div>
        <p class="support-caption" id="supportCaption">${SUPPORT_CAPTIONS.wechat}</p>
        <p class="support-tip">打赏完全自愿，不打赏不影响任何功能；打赏与本项目、飞牛官方、中国移动均无关联。</p>
        <a class="support-save" id="supportSave" href="${supportSrc('wechat')}"
           download="${SUPPORT_IMGS.wechat.file}">保存收款码</a>
        <p class="support-thanks">♡ 谢谢你的支持。</p>
      </div>
      <ul class="info-list">
        <li>给 <a href="https://github.com/CFM-tx/yun139-downloader" target="_blank" rel="noopener">项目主页</a> 点一个 Star。</li>
        <li>遇到问题时提交 Issue，附上诊断包，比一句“不能用”更容易定位。</li>
      </ul>`,
  },
};

// 赞赏码切换：图片缺失时给出配置提示，而不是显示破图
function initSupport() {
  const img = $('supportImg');
  if (!img) return;
  img.onerror = () => {
    img.hidden = true;
    const miss = $('supportMissing');
    const save = $('supportSave');
    if (miss) miss.hidden = false;
    if (save) save.hidden = true;
  };
  img.onload = () => {
    img.hidden = false;
    const miss = $('supportMissing');
    const save = $('supportSave');
    if (miss) miss.hidden = true;
    if (save) save.hidden = false;
  };
  if (img.complete && img.naturalWidth === 0) img.onerror();
}

function switchSupport(kind) {
  const conf = SUPPORT_IMGS[kind] || SUPPORT_IMGS.wechat;
  document.querySelectorAll('.support-tab').forEach(b =>
    b.classList.toggle('active', b.dataset.supportTab === kind));
  const img = $('supportImg');
  const save = $('supportSave');
  const cap = $('supportCaption');
  const url = supportSrc(kind);
  if (cap) cap.textContent = SUPPORT_CAPTIONS[kind] || SUPPORT_CAPTIONS.wechat;
  if (img) {
    img.hidden = false;
    img.src = url;
  }
  if (save) {
    save.href = url;
    save.download = conf.file;
    save.hidden = false;
  }
  initSupport();
}

// ---------- 检查更新 ----------
function updateMethods(cur, latest) {
  const next = (latest && latest !== '—') ? latest.replace(/^v/, '') : '';
  return `
  <div class="up-sec">怎么更新</div>
  <div class="up-way"><b>飞牛应用中心安装的</b>
    应用中心 → 139 下载器 → 「安装」，选本地的 <code>yun139-downloader-${next || 'x.y.z'}.fpk</code>。
    <br>同版本号装不上（平台会判「已安装」），所以升级包的版本必须比当前的 v${cur} 高；这一版是 v${next || '—'}，可以直接装。数据在 <code>var/data</code>，覆盖安装不丢。
    <button class="up-copy" type="button" data-copy="1">复制校验命令</button>
    <pre class="up-cmd">sha256sum yun139-downloader-${next || 'x.y.z'}.fpk</pre>
  </div>
  <div class="up-way"><b>Docker Compose（自建部署）</b>
    <button class="up-copy" type="button" data-copy="1">复制命令</button>
    <pre class="up-cmd">cd &lt;你的 compose 目录&gt;
docker compose pull
docker compose up -d</pre>
    配置、任务、日志都在挂载的数据卷里，换镜像不会丢。
  </div>
  <div class="up-way"><b>想让它自己更新</b>
    在 compose 里启用 <code>watchtower</code> 服务（仓库 <code>docker-compose.deploy.yml</code> 里有现成写法），
    它会定时检查 <code>:latest</code> 并自动重启容器；面板里的版本号刷新即新版本。
  </div>
  <p class="up-foot muted">面板只读地检查版本，不会自己拉镜像或重建容器 —— 那需要宿主 Docker 权限，容器里拿不到，也不该拿。</p>`;
}

function upRow(label, value, cls) {
  return `<div class="up-row"><span>${label}</span><b class="${cls || ''}">${value}</b></div>`;
}

function renderUpdate(u) {
  const body = $('infoBody');
  if (!body) return;
  const latest = u.latest || '—';
  let state;
  if (u.has_update) state = `<div class="up-state up-new">有新版本 ${latest}</div>`;
  else if (u.latest) state = `<div class="up-state up-ok">已是最新版本</div>`;
  else state = `<div class="up-state up-warn">没查到版本信息${u.error ? '：' + u.error : ''}</div>`;
  body.innerHTML = `
    <p class="muted">面板只读地查一次 GitHub 上的版本标签，不改动容器和镜像。</p>
    ${upRow('当前版本', 'v' + u.current)}
    ${upRow('最新版本', latest === '—' ? '—' : (latest.startsWith('v') ? latest : 'v' + latest))}
    ${state}
    <div class="up-actions">
      <button class="primary" type="button" data-update-recheck="1">重新检查</button>
      <a class="up-link" href="${u.releases_url || 'https://github.com/CFM-tx/yun139-downloader/releases'}" target="_blank" rel="noopener">发布说明</a>
    </div>
    ${updateMethods(u.current, latest)}
    <p class="up-foot muted">版本来源：${u.source || '未获取'} · 检查结果缓存 30 分钟，强制刷新用「重新检查」。</p>`;
  body.querySelectorAll('[data-copy]').forEach(btn => {
    btn.addEventListener('click', () => {
      const pre = btn.parentElement.querySelector('.up-cmd');
      const text = pre ? pre.textContent : '';
      const done = () => { btn.textContent = '已复制'; setTimeout(() => { btn.textContent = '复制命令'; }, 1500); };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done).catch(() => toast('复制失败，请手动选择文本', true));
      } else {
        const ta = document.createElement('textarea');
        ta.value = text; document.body.appendChild(ta); ta.select();
        try { document.execCommand('copy'); done(); } catch (e) { toast('复制失败，请手动选择文本', true); }
        document.body.removeChild(ta);
      }
    });
  });
  updateMenuHint(u);
}

function updateMenuHint(u) {
  const mv = $('menuVer');
  const hint = $('updateHint');
  if (mv && u && u.has_update) {
    mv.textContent = 'v' + u.current + ' · 可更新 ' + u.latest;
    mv.classList.add('up-badge');
  }
  if (hint && u) {
    hint.textContent = u.has_update ? ('可更新到 ' + u.latest) : '已是最新版本';
  }
}

async function openUpdate(force) {
  $('infoTitle').textContent = '检查更新';
  $('infoBody').innerHTML = '<p class="muted">正在检查最新版本…</p>';
  $('infoModal').classList.add('show');
  try {
    const u = await api('/update' + (force ? '?force=1' : ''));
    renderUpdate(u);
  } catch (e) {
    $('infoBody').innerHTML = `<p class="muted">检查失败：${e.message}</p>
      <p class="muted">面板可能没有出网权限，可以手动看 github.com/CFM-tx/yun139-downloader/releases。</p>`;
  }
}

// 启动后静默查一次：有新版本只改菜单脚注，不弹窗打扰
async function silentUpdateCheck() {
  try { updateMenuHint(await api('/update')); } catch (e) { /* 无网/无权限就算了 */ }
}

function openInfo(kind) {
  const item = INFO[kind];
  if (!item) return;
  $('infoTitle').textContent = item.title;
  $('infoBody').innerHTML = item.body;
  if (kind === 'support') switchSupport('wechat');
  $('infoModal').classList.add('show');
}

function menuAction(kind) {
  closeSettingsMenu();
  if (kind === 'appearance') { openAppearance(); return; }
  if (kind === 'download') { openSettings(); return; }
  if (kind === 'sync') { openSyncDefaults(); return; }
  if (kind === 'account') { openPanelAccount(); return; }
  if (kind === 'update') { openUpdate(); return; }
  if (kind === 'logs') { openLogs(); return; }
  if (kind === 'support') { openInfo(kind); return; }
  if (kind === 'project') {
    window.open('https://github.com/CFM-tx/yun139-downloader', '_blank', 'noopener');
  }
}

async function saveSettings() {
  const payload = {
    download_root: $('cfgDownload').value.trim() || '/downloads',
    max_tasks: Number($('cfgMaxTasks').value || 2),
    threads: Number($('cfgThreads').value || 8),
    name_conflict: $('cfgConflict').value,
    reserve_gb: Number($('cfgReserve').value || 0),
    speed_limit_mbps: Number($('cfgSpeedLimit').value || 0),
    retry_count: Number($('cfgRetry').value || 0),
    retry_interval: Number($('cfgRetryInterval').value || 30),
    max_history: Number($('cfgMaxHistory').value || 0),
    notify_browser: $('cfgNotify').checked,
    auto_start: $('cfgAuto').checked,
  };
  if (payload.notify_browser && 'Notification' in window && Notification.permission === 'default') {
    try { await Notification.requestPermission(); } catch (e) { /* 忽略 */ }
  }
  // 值不在挂载点、也不是挂载点下的子目录，就等于往容器里一个不存在的路写：后端一定 400
  if (S.mounts.length) {
    const root = payload.download_root;
    const isMount = S.mounts.some(m => m.path === root);
    const underMount = S.mounts.some(m => root.startsWith(m.path.replace(/\/$/, '') + '/'));
    if (!isMount && !underMount) {
      renderDownloadHint();
      toast(`「${root}」不是容器里的挂载点，也不是其子目录，保存会失败；下拉里选一个已挂载目录`, true);
    }
  }
  try {
    await api('/config', {method: 'POST', body: JSON.stringify(payload)});
    toast('下载设置已保存');
    closeSettings();
    await loadConfig();
  } catch (e) { toast(e.message, true); }
}

// ---------------- 面板账号密码 ----------------
async function openPanelAccount() {
  closeSettings();
  $('panelAccountModal').classList.add('show');
  try { await loadConfig(); } catch (e) { toast(e.message, true); }
  $('accountName').textContent = S.cfg.panel_username || 'admin';
  const n = Number(S.cfg.panel_sessions || 0);
  $('accountSessions').textContent = n > 1
    ? `当前有 ${n} 个登录会话；改密码后其余会话会立即失效。`
    : '面板只接受账号密码登录，同一账号可在手机和电脑同时登录。';
  $('pwOld').value = '';
  $('pwNew').value = '';
  $('pwConfirm').value = '';
  await loadRecoveryConfig();
}
function closePanelAccount() { $('panelAccountModal').classList.remove('show'); }

async function loadRecoveryConfig() {
  const status = $('recoveryStatus');
  const form = $('recoveryForm');
  const toggle = $('recoveryToggle');
  if (!status) return;
  try {
    const d = await api('/recovery');
    const smtp = d.smtp || {};
    const enabled = !!d.enabled;
    status.textContent = enabled
      ? `已启用：${d.email || ''}，SMTP ${smtp.host || ''}:${smtp.port || ''}`
      : '未启用；忘记密码时只能在 NAS 本地重置。';
    $('recoveryEmail').value = d.email || '';
    $('smtpHost').value = smtp.host || '';
    $('smtpPort').value = smtp.port || 465;
    $('smtpUser').value = smtp.username || '';
    $('smtpSender').value = smtp.sender || '';
    $('smtpPass').value = '';
    $('smtpPass').placeholder = smtp.password_set ? '已保存；留空则沿用原授权码' : '请填写 SMTP 授权码';
    $('smtpSsl').checked = smtp.ssl !== false;
    $('smtpStarttls').checked = !!smtp.starttls;
    form.hidden = true;
    toggle.textContent = enabled ? '修改邮箱配置' : '配置邮箱';
  } catch (e) {
    status.textContent = '读取邮箱配置失败：' + (e.message || '网络异常');
  }
}

async function saveRecoveryConfig() {
  const payload = {
    email: $('recoveryEmail').value.trim(),
    smtp: {
      host: $('smtpHost').value.trim(),
      port: Number($('smtpPort').value),
      username: $('smtpUser').value.trim(),
      sender: $('smtpSender').value.trim(),
      ssl: $('smtpSsl').checked,
      starttls: $('smtpStarttls').checked
    }
  };
  const password = $('smtpPass').value;
  if (password) payload.password = password;
  const btn = $('recoverySave');
  btn.disabled = true;
  try {
    await api('/recovery', {method: 'PUT', body: JSON.stringify(payload)});
    toast('邮箱找回配置已保存');
    await loadRecoveryConfig();
  } catch (e) {
    toast(e.message || '保存失败', true);
  } finally {
    btn.disabled = false;
  }
}

async function clearRecoveryConfig() {
  if (!confirm('确定关闭邮箱找回？关闭后忘记密码只能在 NAS 本地重置。')) return;
  const btn = $('recoveryClear');
  btn.disabled = true;
  try {
    await api('/recovery', {method: 'DELETE'});
    toast('已关闭邮箱找回');
    await loadRecoveryConfig();
  } catch (e) {
    toast(e.message || '关闭失败', true);
  } finally {
    btn.disabled = false;
  }
}

async function savePanelPassword() {
  const old = $('pwOld').value;
  const pw = $('pwNew').value;
  const confirm = $('pwConfirm').value;
  if (!old) { toast('先填当前密码', true); return; }
  if (pw.length < 8) { toast('新密码至少 8 位', true); return; }
  if (pw !== confirm) { toast('两次输入的新密码不一致', true); return; }
  try {
    const r = await api('/panel-password', {method: 'POST', body: JSON.stringify({
      old_password: old, new_password: pw, confirm_password: confirm,
    })});
    toast(r.kicked ? `密码已更新，其它 ${r.kicked} 个会话已退出` : '密码已更新');
    closePanelAccount();
  } catch (e) { toast(e.message, true); }
}

async function panelLogout() {
  try { await api('/logout', {method: 'POST', body: '{}' }); } catch (e) { /* 会话已失效也要回到登录页 */ }
  closePanelAccount();
  $('loginPass').value = '';
  S.loggedIn = false;   // 定时器回调都有这个闸门，退出后自然停摆
  showLogin('已退出登录', 'info');
}

// ---------------- account ----------------
function selectMode(mode) {
  S.mode = mode;
  $('modeAuthBtn').classList.toggle('active', mode === 'authorization');
  $('modeCookiesBtn').classList.toggle('active', mode === 'cookies');
  $('paneAuth').classList.toggle('show', mode === 'authorization');
  $('paneCookies').classList.toggle('show', mode === 'cookies');
}

async function loadAccount() {
  try {
    const a = await api('/account');
    S.account = a;
    renderAccount();
  } catch (e) {
    S.account = null;
    renderAccount(e.message);
  }
}

function renderAccount(err) {
  const a = S.account || {};
  const ready = !!a.ready;
  $('acctState').textContent = ready ? '已登录' : (S.cfg.authorization_set ? '凭据已保存，验证失败' : '未登录');
  $('acctName').textContent = a.account || (ready ? '已登录' : '未登录');
  $('acctVip').textContent = ready ? '已授权' : '未授权';
  $('acctAvatar').textContent = (a.account || '139').replace(/[^0-9]/g, '').slice(-4) || '139';
  if (ready && a.expiry_ms) {
    const days = a.days_left;
    $('acctExpiry').textContent = `授权有效期至 ${fmtDate(a.expiry_ms)}` + (days != null ? `（剩余 ${days} 天）` : '');
  } else {
    $('acctExpiry').textContent = err ? ('状态：' + err) : '授权有效期 —';
  }
  if (a.disk && a.disk.total) {
    const used = Math.max(0, a.disk.total - a.disk.free);
    $('acctSpaceText').textContent = `${fmtSize(used)} / ${fmtSize(a.disk.total)}`;
    $('acctSpaceBar').style.width = Math.min(100, used / a.disk.total * 100).toFixed(1) + '%';
  } else {
    $('acctSpaceText').textContent = '—';
    $('acctSpaceBar').style.width = '0';
  }
  $('pwWarn').hidden = true;
}

function openAccount() {
  $('accountModal').classList.add('show');
  loadAccount();
  loadConfig().catch(() => {});
}
function closeAccount() { $('accountModal').classList.remove('show'); }

async function loginAndSave() {
  const payload = {
    mode: S.mode,
    authorization: $('cfgAuth').value.trim(),
    mail_cookies: $('cfgLoginUrl').value.trim() || $('cfgCookies').value.trim(),
    username: $('cfgUser').value.trim(),
  };
  const st = $('loginState');
  st.textContent = '正在验证…';
  try {
    const r = await api('/yun139-setup', {method: 'POST', body: JSON.stringify(payload)});
    if (!r.ok) {
      st.textContent = '失败：' + (r.message || '');
      toast('登录失败：' + (r.message || ''), true);
      return;
    }
    st.textContent = '';
    toast('登录成功，读到 ' + r.root_items + ' 个根目录项目');
    $('cfgAuth').value = '';
    $('cfgCookies').value = '';
    $('cfgLoginUrl').value = '';
    closeAccount();
    await loadConfig();
    await refreshStatus();
    await loadAccount();
    S.stack = [{id: 'root', name: '我的云盘'}];
    await browse('root');
    switchTab('browse');
  } catch (e) {
    st.textContent = '失败：' + e.message;
    toast(e.message, true);
  }
}

// ---------------- status ----------------
async function refreshStatus() {
  try {
    const o = await api('/status');
    const disk = o.disk ? `磁盘剩余 ${fmtSize(o.disk.free)}` : '磁盘剩余 —';
    $('diskHint').textContent = disk;
    if (o.account && !S.account) $('acctName').textContent = o.account;
    if (!o.ready) {
      // 未登录时文件区给出可操作提示，而不是空白
      if (S.items.length === 0 && S.tab === 'browse') {
        $('fileBody').innerHTML = '<tr><td colspan="4" class="empty">' +
          '未登录移动云盘，点右上角「账号管理」粘贴授权串后即可浏览文件。</td></tr>';
      }
    }
  } catch (e) {
    $('diskHint').textContent = '服务异常';
  }
}

// ---------------- browse ----------------
// 目录分页：单页 500 条，超大目录点「加载更多」继续拉，避免一表几万行直接卡死
const BROWSE_PAGE = 500;

function setItems(r) {
  S.cur = r.id;
  S.items = r.items || [];
  S.offset = S.items.length;
  S.total = (r.total != null) ? r.total : S.items.length;
  S.hasMore = !!r.has_more;
}

async function browse(id, append) {
  const tbody = $('fileBody');
  append = !!append;
  if (!append) {
    tbody.innerHTML = '<tr><td colspan="4" class="empty">读取中…</td></tr>';
    S.items = []; S.offset = 0; S.hasMore = false; S.total = 0;
  } else {
    const more = $('moreFilesBtn');
    if (more) { more.disabled = true; more.textContent = '加载中…'; }
  }
  try {
    const q = '/browse?id=' + encodeURIComponent(id || 'root') +
      '&offset=' + (append ? S.items.length : 0) + '&limit=' + BROWSE_PAGE;
    const r = await api(q);
    if (append) {
      S.items = S.items.concat(r.items || []);
      S.cur = r.id;
      S.offset = S.items.length;
      S.total = (r.total != null) ? r.total : S.items.length;
      S.hasMore = !!r.has_more;
    } else {
      setItems(r);
      S.filter = '';
      $('searchInput').value = '';
    }
    renderCrumb();
    renderFiles();
  } catch (e) {
    if (append) toast(e.message, true);
    else tbody.innerHTML = '<tr><td colspan="4" class="empty">' + esc(e.message) + '</td></tr>';
  }
}

function browseMore() { return browse(S.cur, true); }

function renderCrumb() {
  const el = $('crumb');
  el.innerHTML = S.stack.map((s, i) => {
    const last = i === S.stack.length - 1;
    return `<b class="${last ? 'cur' : ''}" data-crumb="${i}">${esc(s.name)}</b>` +
      (last ? '' : '<span>/</span>');
  }).join('');
}

function gotoCrumb(i) {
  i = Number(i);
  if (i >= 0 && i < S.stack.length - 1) {
    S.stack = S.stack.slice(0, i + 1);
    browse(S.stack[i].id);
  }
}

function renderFiles() {
  const tbody = $('fileBody');
  const q = S.filter.trim().toLowerCase();
  const onlyMissing = !!($('onlyMissing') && $('onlyMissing').checked);
  const list = S.items.map((it, i) => ({it, i}))
    .filter(({it}) => !q || String(it.name).toLowerCase().includes(q))
    .filter(({it}) => !onlyMissing || it.local !== 'done');
  if (!list.length) {
    tbody.innerHTML = '<tr><td colspan="4" class="empty">' +
      (S.items.length ? (onlyMissing ? '这个目录里的文件本地都已经有了' : '没有匹配的文件') : '这个目录是空的') + '</td></tr>';
    return;
  }
  tbody.innerHTML = list.map(({it, i}) => {
    const dir = it.is_dir;
    const size = dir ? '—' : fmtSize(it.size);
    const act = dir
      ? '<button class="btn-view" type="button" data-enter="' + i + '">进入</button>'
      : '<button class="btn-dl" type="button" data-dl="' + i + '">下载</button>';
    // 本地已有：同名同大小=已完成；同名不同大小=本地有另一份
    const tag = dir ? '' : it.local === 'done'
      ? '<span class="local-tag done" title="下载目录里已有同名同大小的文件">已在本地</span>'
      : it.local === 'partial'
        ? '<span class="local-tag partial" title="下载目录里有同名文件，但大小不同">本地有同名</span>' : '';
    return '<tr>' +
      '<td><div class="fname">' +
        '<span class="fico ' + (dir ? 'dir' : 'file') + '">' + (dir ? ICON.folder : ICON.file) + '</span>' +
        '<span class="nm ' + (dir ? 'dir' : '') + '" data-enter="' + i + '" title="' + esc(it.name) + '">' + esc(it.name) + '</span>' +
        tag +
      '</div></td>' +
      '<td class="cell-muted">' + size + '</td>' +
      '<td class="cell-muted">' + fmtTime(it.modified) + '</td>' +
      '<td><div class="row-actions">' + act + '</div></td></tr>';
  }).join('');
  if (S.hasMore) {
    tbody.innerHTML += '<tr><td colspan="4" class="empty more-row">' +
      '<button class="sm ghost" id="moreFilesBtn" data-more-files="1">加载更多（已显示 ' +
      S.items.length + ' / 共 ' + S.total + ' 项）</button></td></tr>';
  }
}

function enterDir(i) {
  const it = S.items[Number(i)];
  if (!it || !it.is_dir) return;
  S.stack.push({id: it.id, name: it.name});
  browse(it.id);
}

async function downloadFile(i) {
  const it = S.items[Number(i)];
  if (!it || it.is_dir) return;
  try {
    const r = await api('/tasks', {method: 'POST', body: JSON.stringify({
      files: [{file_id: it.id, name: it.name, size: it.size}],
    })});
    toast('已加入任务：' + it.name);
    switchTab('tasks');
  } catch (e) { toast(e.message, true); }
}

// ---------------- tasks ----------------
async function loadTasks() {
  let rows;
  try { rows = await api('/tasks'); } catch (e) { return; }
  S.tasks = rows || [];
  notifyTransitions(S.tasks);
  renderTasks();
  if (S.tab === 'speed') { updateSpeed(); }
  if (S.tab === 'tasks') { updateTaskSpeed(); }
}

function activeStatus(t) {
  return ['queued', 'running', 'pausing', 'paused'].includes(t.status);
}

function renderTasks() {
  const body = $('taskBody');
  const active = S.tasks.filter(activeStatus).length;
  const count = $('taskCount');
  if (count) { count.hidden = !active; count.textContent = active; }
  $('taskSummary').textContent = S.tasks.length
    ? `共 ${S.tasks.length} 个任务，${active} 个未完成` : '暂无任务';
  const failedCount = S.tasks.filter(t => t.status === 'failed').length;
  const rf = $('retryFailed');
  if (rf) {
    rf.hidden = !failedCount;
    rf.textContent = failedCount ? `重试失败（${failedCount}）` : '重试失败';
  }
  if (!S.tasks.length) {
    body.innerHTML = '<div class="empty">还没有任务，去网盘文件里挑一个下载。</div>';
    return;
  }
  body.innerHTML = S.tasks.map(t => {
    const pct = t.status === 'completed' ? 100 : Math.max(0, Math.min(100, t.percent || 0));
    const barCls = t.status === 'completed' ? 'done'
      : (['failed', 'skipped'].includes(t.status) ? 'fail' : (t.status === 'paused' ? 'pause' : ''));
    const eta = t.status === 'running' && t.eta ? '剩 ' + fmtEta(t.eta) : '';
    const acts = taskActions(t);
    const err = t.error ? `<span class="sp">·</span><span class="err">${esc(t.error)}</span>` : '';
    return `<div class="task" data-task="${esc(t.id)}">
      <div class="task-top">
        <span class="fico file">${ICON.file}</span>
        <span class="task-name" title="${esc(t.name)}">${esc(t.name)}</span>
        <span class="chip ${t.status}">${stLabel(t.status)}</span>
      </div>
      <div class="task-path">${ICON.dl}<span title="${esc(t.dest)}">${esc(t.dest)}</span></div>
      <div class="progress">
        <div class="track"><i class="${barCls}" style="width:${pct}%"></i></div>
        <div class="task-meta">
          <span>${fmtSize(t.loaded)} / ${fmtSize(t.size)}</span>
          <span class="sp">·</span><span>${pct.toFixed(1)}%</span>
          ${t.status === 'running' ? `<span class="sp">·</span><span>${fmtSpeed(t.speed)}</span>` : ''}
          ${eta ? `<span class="sp">·</span><span>${eta}</span>` : ''}
          ${err}
        </div>
      </div>
      <div class="task-acts">${acts}</div>
    </div>`;
  }).join('');
}

function stLabel(s) {
  return {queued: '排队中', running: '下载中', pausing: '暂停中', paused: '已暂停',
    completed: '已完成', failed: '失败', canceled: '已取消',
    skipped: '已跳过'}[s] || s;
}

function taskActions(t) {
  const id = esc(t.id);
  let out = '';
  if (['running', 'queued'].includes(t.status)) {
    out += `<button class="sm ghost" data-act="pause" data-id="${id}">暂停</button>`;
  }
  if (['paused', 'failed', 'pausing'].includes(t.status)) {
    out += `<button class="sm ghost" data-act="resume" data-id="${id}">${t.status === 'failed' ? '重试' : '继续'}</button>`;
  }
  if (['running', 'queued', 'paused', 'pausing', 'failed'].includes(t.status)) {
    out += `<button class="sm danger" data-act="cancel" data-id="${id}">取消</button>`;
  }
  if (['completed', 'canceled', 'skipped'].includes(t.status)) {
    out += `<button class="sm danger" data-act="delete" data-id="${id}">删除记录</button>`;
  }
  return out;
}

async function taskOp(id, action) {
  try {
    await api('/tasks/' + encodeURIComponent(id) + '/' + action, {method: 'POST'});
    await loadTasks();
  } catch (e) { toast(e.message, true); }
}

async function clearFinished() {
  if (!S.tasks.some(t => ['completed', 'canceled', 'skipped'].includes(t.status))) return;
  try { await api('/tasks/clear-finished', {method: 'POST'}); await loadTasks(); }
  catch (e) { toast(e.message, true); }
}

async function retryFailed() {
  try {
    const r = await api('/tasks/retry-failed', {method: 'POST'});
    toast(r.retried ? `${r.retried} 个失败任务已重新排队` : '没有需要重试的任务');
    await loadTasks();
  } catch (e) { toast(e.message, true); }
}

// ---------------- sync ----------------
async function loadSyncs() {
  const body = $('syncBody');
  try {
    S.syncs = await api('/syncs');
  } catch (e) {
    if (body) body.innerHTML = '<div class="empty">' + esc(e.message) + '</div>';
    return;
  }
  renderSyncs();
}

function syncChip(row) {
  if (row.status === 'disabled') return ['已停用', 'queued'];
  if (row.status === 'syncing') return ['同步中', 'running'];
  if (row.status === 'ok') return ['上次成功', 'completed'];
  if (row.status === 'error') return ['上次失败', 'failed'];
  return ['待运行', 'queued'];
}

function syncTime(ts) {
  if (!ts) return '—';
  const ms = typeof ts === 'number' ? (ts < 1e12 ? ts * 1000 : ts) : ts;
  const d = new Date(ms);
  if (isNaN(d.getTime())) return '—';
  return `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

function renderSyncs() {
  const body = $('syncBody');
  const count = $('syncCount');
  const active = S.syncs.filter(x => x.status === 'syncing').length;
  if (count) { count.hidden = !active; count.textContent = active; }
  if (!S.syncs.length) {
    body.innerHTML = '<div class="empty">还没有同步任务。新建一个，把网盘目录按计划镜像到本地。</div>';
    return;
  }
  body.innerHTML = S.syncs.map(row => {
    const [label, chip] = syncChip(row);
    const id = esc(row.id);
    const running = row.status === 'syncing';
    const due = row.enabled && row.next_run && row.next_run * 1000 <= Date.now();
    const next = !row.enabled ? '定时同步已关闭'
      : due ? (row.last_run ? '稍后自动开始' : '等待执行')
        : `下次 ${syncTime(row.next_run)}`;
    const last = row.last_run
      ? `上次 ${syncTime(row.last_run)} · 新建 ${row.last_new} · 已存在 ${row.last_exists}` +
        (row.last_changed ? ` · 大小不一致 ${row.last_changed}` : '')
      : '尚未运行';
    const err = row.last_error ? `<div class="sync-err">${esc(row.last_error)}</div>` : '';
    const prog = running && row.scan_progress && row.scan_progress.dirs
      ? `<div class="sync-meta sync-progress">正在扫描 ${row.scan_progress.dirs} 个目录 · ${row.scan_progress.files || 0} 个文件</div>`
      : '';
    return `<div class="task sync-task" data-sync="${id}">
      <div class="task-top">
        <span class="fico file">${ICON.folder}</span>
        <span class="task-name" title="${esc(row.name)}">${esc(row.name)}</span>
        <span class="chip ${chip}">${label}</span>
      </div>
      <div class="task-path">${ICON.dl}<span>${esc(row.remote_path)} → 本地 ${esc(row.local_dir)}</span></div>
      <div class="sync-meta"><span>${esc(row.schedule_text || `每 ${row.interval_min} 分钟`)}</span><span class="sp">·</span><span>单次最多 ${row.max_per_run} 个</span><span class="sp">·</span><span>${next}</span></div>
      <div class="sync-meta">${last}${row.fail_streak ? ` · 连续失败 ${row.fail_streak} 次` : ''}</div>
      ${prog}
      ${err}
      <div class="task-acts">
        <button class="sm ghost" data-sync-run="${id}" ${running ? 'disabled' : ''}>${running ? '同步中…' : '立即同步'}</button>
        <button class="sm ghost" data-sync-edit="${id}">编辑</button>
        <button class="sm ghost" data-sync-toggle="${id}">${row.enabled ? '停用' : '启用'}</button>
        ${row.last_error ? `<button class="sm ghost" data-sync-log="${id}">查看日志</button>` : ''}
        <button class="sm danger" data-sync-drop="${id}">删除</button>
      </div>
    </div>`;
  }).join('');
}

// ---------------- 同步任务向导：文件夹 → 保存位置 → 执行计划 ----------------
function syncPathOf(crumb) {
  return '/' + crumb.slice(1).map(c => c.name).join('/');
}

function renderSyncSteps() {
  document.querySelectorAll('#syncSteps .step').forEach(el => {
    const n = Number(el.dataset.step);
    el.classList.toggle('active', n === S.syncStep);
    el.classList.toggle('done', n < S.syncStep);
  });
  document.querySelectorAll('#syncModal .sync-panel').forEach(el => {
    el.hidden = Number(el.dataset.panel) !== S.syncStep;
  });
  $('syncBack').hidden = S.syncStep === 1;
  const prev = $('syncPrev');
  if (prev) prev.hidden = S.syncStep === 1;
  renderPlanUI();
  $('syncNext').textContent = S.syncStep === 1 ? '下一步：保存位置'
    : S.syncStep === 2 ? '下一步：执行计划'
      : (S.editingSync ? '保存修改' : (S.syncPlan.runNow ? '创建并开始同步' : '仅创建任务'));
  const note = $('syncStepNote');
  if (S.syncStep === 1) {
    note.textContent = S.syncPick && S.syncPick !== '/'
      ? `将同步 ${S.syncPick}（含所有子文件夹）` : '一次选择一个网盘文件夹';
  } else if (S.syncStep === 2) {
    note.textContent = '目标：' + (S.cfg.download_root || '/downloads').replace(/\/$/, '')
      + '/' + ($('syncLocal').value.trim() || '139同步');
  } else if (S.editingSync) {
    note.textContent = '保存后按新计划重排下次检查时间';
  } else if (S.syncPlan.runNow) {
    note.textContent = '创建后立即开始首次检查，之后按计划自动执行';
  } else {
    note.textContent = '只保存任务，之后在列表里手动开始';
  }
}

const WEEK_CN = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

function fillAtSelects(at) {
  const [hh, mm] = (at || '21:00').split(':');
  const hourSel = $('syncAtHour');
  const minSel = $('syncAtMin');
  if (!hourSel || !minSel) return;
  if (!hourSel.options.length) {
    hourSel.innerHTML = Array.from({ length: 24 }, (_, i) => `<option value="${pad2(i)}">${pad2(i)}</option>`).join('');
  }
  if (!minSel.options.length) {
    minSel.innerHTML = Array.from({ length: 60 }, (_, i) => `<option value="${pad2(i)}">${pad2(i)}</option>`).join('');
  }
  hourSel.value = pad2(Number(hh) || 0);
  const m = pad2(Number(mm) || 0);
  if (![...minSel.options].some(o => o.value === m)) {
    minSel.insertAdjacentHTML('beforeend', `<option value="${m}">${m}</option>`);
  }
  minSel.value = m;
}

function syncTzLabel() {
  const tz = (S.cfg && S.cfg.timezone) || '';
  const off = (S.cfg && S.cfg.timezone_offset) || '';
  return [tz, off].filter(Boolean).join(' · ') || '本地时区';
}

function pad2(n) { return String(n).padStart(2, '0'); }

// 间隔上限 7 天；整天倍数时说「每 3 天」比「每 4320 分钟」好读
function intervalLabel(raw) {
  const n = Math.max(5, Math.min(10080, Number(raw) || 60));
  if (n >= 1440 && n % 1440 === 0) return `每 ${n / 1440} 天`;
  return `每 ${n} 分钟`;
}

function fmtPlanTime(d) {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} `
    + `${WEEK_CN[(d.getDay() + 6) % 7]} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

const CRON_RANGES = [[0, 59], [0, 23], [1, 31], [1, 12], [0, 7]];

function cronVals(piece, lo, hi) {
  let vals = [];
  let wildcard = true;
  for (const raw of String(piece || '').split(',')) {
    const t = raw.trim();
    if (!t) throw new Error('Cron 表达式有空字段');
    let step = 1;
    let body = t;
    if (t.includes('/')) {
      const [b, sText] = t.split('/');
      body = b;
      step = Number(sText);
      if (!Number.isInteger(step) || step <= 0) throw new Error(`Cron 步长要写成数字：${t}`);
    }
    let start;
    let end;
    if (body === '*') { start = lo; end = hi; } else if (body.includes('-')) {
      const [a, b] = body.split('-');
      start = Number(a); end = Number(b);
    } else {
      start = Number(body);
      end = step === 1 ? start : hi;
    }
    if (!Number.isInteger(start) || !Number.isInteger(end)) throw new Error(`Cron 里有无法识别的内容：${t}`);
    if (start < lo || end > hi || start > end) throw new Error(`Cron 字段超出范围 ${lo}-${hi}：${t}`);
    if (body !== '*') wildcard = false;
    for (let v = start; v <= end; v += step) vals.push(v);
  }
  if (!vals.length) throw new Error('Cron 字段没有可用取值');
  return {vals, wildcard};
}

function parseCron(expr) {
  const parts = String(expr || '').trim().split(/\s+/).filter(Boolean);
  if (parts.length !== 5) throw new Error('Cron 要写 5 段，例如 0 3 * * *（每天 03:00）');
  const out = {expr: parts.join(' ')};
  const names = ['minute', 'hour', 'dom', 'month', 'dow'];
  parts.forEach((piece, i) => {
    const [lo, hi] = CRON_RANGES[i];
    const r = cronVals(piece, lo, hi);
    out[names[i]] = r.vals;
    out[`${names[i]}All`] = r.wildcard;
  });
  if (out.dow.includes(7)) out.dow = [...new Set(out.dow.filter(v => v !== 7).concat([0]))];
  return out;
}

function cronDayOk(c, d) {
  if (!c.month.includes(d.getMonth() + 1)) return false;
  const domOk = c.dom.includes(d.getDate());
  const dowOk = c.dow.includes(d.getDay());
  if (c.domAll && c.dowAll) return true;
  if (c.domAll) return dowOk;
  if (c.dowAll) return domOk;
  return domOk || dowOk;
}

function cronNext(c, from) {
  const day = new Date(from.getFullYear(), from.getMonth(), from.getDate());
  const hours = [...c.hour].sort((a, b) => a - b);
  const mins = [...c.minute].sort((a, b) => a - b);
  for (let i = 0; i < 366 * 5; i += 1) {
    if (cronDayOk(c, day)) {
      for (const h of hours) {
        for (const m of mins) {
          const t = new Date(day.getFullYear(), day.getMonth(), day.getDate(), h, m, 0, 0);
          if (t.getTime() > from.getTime()) return t;
        }
      }
    }
    day.setDate(day.getDate() + 1);
  }
  return null;
}

function cronNextTimes(expr, count) {
  const c = parseCron(expr);
  const out = [];
  let cur = new Date();
  for (let i = 0; i < count; i += 1) {
    const n = cronNext(c, cur);
    if (!n) break;
    out.push(n);
    cur = n;
  }
  return out;
}

function planNextTimes(plan, count) {
  const out = [];
  const now = Date.now();
  if (plan.mode === 'cron') return cronNextTimes(plan.cron, count);
  if (plan.mode === 'interval') {
    const step = Math.max(5, Number(plan.interval || 60)) * 60000;
    for (let i = 1; i <= count; i += 1) out.push(new Date(now + i * step));
    return out;
  }
  const [hh, mm] = (plan.at || '21:00').split(':').map(Number);
  const base = new Date();
  base.setHours(hh || 0, mm || 0, 0, 0);
  if (plan.mode === 'daily') {
    if (base.getTime() <= now) base.setDate(base.getDate() + 1);
    for (let i = 0; i < count; i += 1) {
      out.push(new Date(base));
      base.setDate(base.getDate() + 1);
    }
    return out;
  }
  const target = Number(plan.weekday || 0);
  let delta = (target - ((new Date().getDay() + 6) % 7) + 7) % 7;
  if (delta === 0 && base.getTime() <= now) delta = 7;
  base.setDate(base.getDate() + delta);
  for (let i = 0; i < count; i += 1) {
    out.push(new Date(base));
    base.setDate(base.getDate() + 7);
  }
  return out;
}

function renderPlanUI() {
  const plan = S.syncPlan;
  document.querySelectorAll('#syncPlanModes .plan-mode').forEach(b => {
    b.classList.toggle('active', b.dataset.plan === plan.mode);
  });
  $('syncPlanInterval').hidden = plan.mode !== 'interval';
  $('syncPlanAt').hidden = plan.mode === 'interval' || plan.mode === 'cron';
  $('syncWeekdayField').hidden = plan.mode !== 'weekly';
  $('syncPlanCron').hidden = plan.mode !== 'cron';
  $('syncTz').textContent = syncTzLabel();
  const errBox = $('syncCronErr');
  let cronErr = '';
  if (plan.mode === 'cron') {
    try {
      parseCron(plan.cron);
    } catch (e) {
      cronErr = e.message;
    }
  }
  if (errBox) {
    errBox.hidden = !cronErr;
    errBox.textContent = cronErr;
  }
  const title = plan.mode === 'interval'
    ? `${intervalLabel(plan.interval)}检查`
    : plan.mode === 'daily'
      ? `每天 ${plan.at} 检查`
      : plan.mode === 'weekly'
        ? `每${WEEK_CN[Number(plan.weekday || 0)]} ${plan.at} 检查`
        : cronErr ? 'Cron 表达式有误' : `Cron ${plan.cron} 检查`;
  $('syncPlanTitle').textContent = title;
  const tz = (S.cfg && S.cfg.timezone) || '';
  let times = [];
  if (!cronErr) {
    try { times = planNextTimes(plan, 3); } catch (e) { times = []; }
  }
  $('syncPlanNext').innerHTML = times.length
    ? times.map(d => `<li>${fmtPlanTime(d)}${tz ? ' ' + tz : ''}</li>`).join('')
    : '<li>—</li>';
  // 表达式有误时先不让提交，避免到后端才报错
  const nextBtn = $('syncNext');
  if (nextBtn && S.syncStep === 3) {
    if (plan.mode === 'cron' && cronErr) nextBtn.disabled = true;
    else if (nextBtn.textContent !== '保存中…') nextBtn.disabled = false;
  }
  const first = $('syncFirstBlock');
  if (first) first.hidden = !!S.editingSync;
}

function syncPlanFromForm() {
  const plan = S.syncPlan;
  plan.interval = Math.max(5, Math.min(10080, Number($('syncInterval').value || 60)));
  plan.at = `${$('syncAtHour').value || '21'}:${$('syncAtMin').value || '00'}`;
  plan.weekday = Number($('syncWeekday').value || 0);
  plan.catchUp = $('syncCatchUp').checked;
  plan.cron = ($('syncCron').value || '').trim();
  const first = document.querySelector('input[name="syncFirst"]:checked');
  plan.runNow = !first || first.value === 'now';
  return plan;
}

function normalizeLocalDir(raw) {
  const parts = String(raw || '').replace(/\\/g, '/').split('/')
    .map(x => x.trim()).filter(x => x && x !== '.' && x !== '..')
    .slice(0, 5)
    .map(x => x.replace(/[\x00-\x1f:*?"<>|]/g, '_').replace(/^[. ]+|[. ]+$/g, '') || '未命名')
    .filter(Boolean);
  return parts.length ? parts.join('/') : '139同步';
}

function renderLocalHint() {
  const box = $('syncLocalHint');
  const input = $('syncLocal');
  if (!box || !input) return;
  const raw = input.value;
  const clean = normalizeLocalDir(raw);
  const dirty = raw.trim() && raw.trim() !== clean;
  box.className = 'hint' + (dirty ? ' warn-text' : '');
  box.textContent = dirty
    ? `会按「${clean}」保存：相对路径只保留 5 层，绝对路径、.. 与非法字符由后端清理。`
    : '相对下载根目录，不能填绝对路径；建议单独建目录，避免和手动下载混在一起。';
}

function renderSyncCrumb() {
  const el = $('syncCrumb');
  if (!el) return;
  el.innerHTML = S.syncCrumb.map((c, i) => {
    const last = i === S.syncCrumb.length - 1;
    return `<button type="button" class="${last ? 'cur' : ''}" data-sync-crumb="${i}">${esc(c.name)}</button>`
      + (last ? '' : '<span>›</span>');
  }).join('');
}

function renderSyncDirs() {
  const box = $('syncDirList');
  if (!box) return;
  const base = syncPathOf(S.syncCrumb);
  const rows = (S.syncItems || []).map((it, i) => {
    const path = (base === '/' ? '' : base) + '/' + it.name;
    const picked = S.syncPick === path;
    return `<li class="dir-row${picked ? ' picked' : ''}">
      <button class="pick" type="button" data-sync-pick="${i}">
        <span class="dot"></span><span class="ico">📁</span><span class="nm2">${esc(it.name)}</span>
      </button>
      <button class="enter" type="button" data-sync-enter="${i}">进入 ›</button>
    </li>`;
  }).join('');
  const moreRow = S.syncHasMore
    ? `<div class="dir-more"><button type="button" id="syncMoreDirs">加载更多（已列 ${S.syncItems.length} / 共 ${S.syncTotal} 项）</button></div>`
    : '';
  box.innerHTML = (rows
    ? rows + moreRow
    : '<div class="empty">这个目录下没有子文件夹，直接按「下一步」同步当前目录即可</div>');
}

async function loadSyncDirs(id, append = false) {
  const box = $('syncDirList');
  const dirId = id || S.syncDirId || 'root';
  if (!append) {
    box.innerHTML = '<div class="empty">读取中…</div>';
    S.syncItems = [];
    S.syncOffset = 0;
  } else {
    const more = $('syncMoreDirs');
    if (more) more.disabled = true;
  }
  try {
    const r = await api('/browse?id=' + encodeURIComponent(dirId) + '&offset=' + (append ? S.syncOffset : 0) + '&limit=200');
    const dirs = (r.items || []).filter(it => it.is_dir);
    S.syncDirId = dirId;
    S.syncItems = append ? S.syncItems.concat(dirs) : dirs;
    S.syncOffset = Number(r.offset || 0) + (r.items || []).length;
    S.syncTotal = Number(r.total || S.syncItems.length);
    S.syncHasMore = !!r.has_more;
    renderSyncDirs();
  } catch (e) {
    if (!append) S.syncItems = [];
    box.innerHTML = '<div class="empty">读取失败：' + esc(e.message)
      + '<br>先在「网盘文件」页登录移动云盘，再回来选文件夹</div>';
  }
}

async function enterSyncDir(idx) {
  const it = S.syncItems[idx];
  if (!it) return;
  S.syncCrumb = S.syncCrumb.concat([{id: it.id, name: it.name}]);
  S.syncPick = syncPathOf(S.syncCrumb);
  renderSyncCrumb();
  renderSyncSteps();
  await loadSyncDirs(it.id);
}

function pickSyncDir(idx) {
  const it = S.syncItems[idx];
  if (!it) return;
  const base = syncPathOf(S.syncCrumb);
  S.syncPick = (base === '/' ? '' : base) + '/' + it.name;
  renderSyncDirs();
  renderSyncSteps();
}

async function syncCrumbGo(i) {
  i = Number(i);
  if (i < 0 || i >= S.syncCrumb.length) return;
  S.syncCrumb = S.syncCrumb.slice(0, i + 1);
  S.syncPick = syncPathOf(S.syncCrumb);
  renderSyncCrumb();
  renderSyncSteps();
  await loadSyncDirs(S.syncCrumb[i].id);
}

async function locateSyncPath(path) {
  const parts = String(path || '').split('/').filter(Boolean);
  S.syncCrumb = [{id: 'root', name: '全部文件'}];
  let id = 'root';
  for (const part of parts) {
    let items = [];
    try {
      const r = await api('/browse?id=' + encodeURIComponent(id) + '&limit=200');
      items = (r.items || []).filter(it => it.is_dir);
    } catch (e) { break; }
    const hit = items.find(it => it.name === part);
    if (!hit) break;
    S.syncCrumb.push({id: hit.id, name: hit.name});
    id = hit.id;
  }
  // 解析到一半失败也不影响：选中的路径原样保留，用户可以重新点选
  S.syncPick = path || '/';
  renderSyncCrumb();
  renderSyncSteps();
  await loadSyncDirs(id);
}

function syncStepNext() {
  if (S.syncStep === 1) {
    if (!S.syncPick) { toast('先选一个网盘文件夹', true); return; }
    S.syncStep = 2;
    // 名称留空时先按目录名带一个，比让用户自己想更省事（可随时改）
    if (!$('syncName').value.trim()) {
      const tail = String(S.syncPick || '').split('/').filter(Boolean).pop();
      if (tail) $('syncName').value = tail;
    }
    renderSyncSteps();
    $('syncLocal').focus();
    return;
  }
  if (S.syncStep === 2) {
    S.syncStep = 3;
    renderSyncSteps();
    return;
  }
  saveSync();
}

function syncStepBack() {
  if (S.syncStep > 1) {
    S.syncStep -= 1;
    renderSyncSteps();
  }
}

async function openSyncModal(row) {
  S.editingSync = row || null;
  S.syncStep = 1;
  S.syncItems = [];
  $('syncModalTitle').textContent = row ? '编辑同步任务' : '添加同步任务';
  $('syncName').value = row ? row.name : '';
  $('syncLocal').value = row ? row.local_dir : (S.cfg.sync_local_dir || '139同步');
  S.syncPlan = {
    mode: (row && row.schedule_mode) || 'interval',
    interval: row ? row.interval_min : (S.cfg.sync_interval_min || 60),
    at: (row && row.at_time) || '21:00',
    weekday: Number((row && row.weekday) || 0),
    catchUp: row ? row.catch_up !== false : true,
    runNow: true,
    cron: (row && row.cron) || '0 3 * * *',
  };
  $('syncCron').value = S.syncPlan.cron;
  $('syncInterval').value = S.syncPlan.interval;
  fillAtSelects(S.syncPlan.at);
  $('syncWeekday').value = String(S.syncPlan.weekday);
  $('syncCatchUp').checked = S.syncPlan.catchUp;
  document.querySelectorAll('input[name="syncFirst"]').forEach(r => { r.checked = r.value === 'now'; });
  $('syncMax').value = row ? row.max_per_run : (S.cfg.sync_max_per_run || 50);
  $('syncRootPath').textContent = S.cfg.download_root || '/downloads';
  S.syncCrumb = [{id: 'root', name: '全部文件'}];
  S.syncPick = row ? (row.remote_path || '/') : '/';
  renderSyncCrumb();
  renderSyncSteps();
  S.syncDirty = false;
  renderLocalHint();
  $('syncModal').classList.add('show');
  if (row && row.remote_path && row.remote_path !== '/') await locateSyncPath(row.remote_path);
  else await loadSyncDirs('root');
}

let askResolve = null;

function askConfirm(text, {title = '确认', ok = '确定', danger = false} = {}) {
  return new Promise(resolve => {
    askResolve = resolve;
    $('askTitle').textContent = title;
    $('askText').textContent = text;
    const btn = $('askOk');
    btn.textContent = ok;
    btn.classList.toggle('danger', !!danger);
    btn.classList.toggle('primary', !danger);
    $('askModal').classList.add('show');
    btn.focus();
  });
}

function settleAsk(value) {
  $('askModal').classList.remove('show');
  const fn = askResolve;
  askResolve = null;
  if (fn) fn(value);
}

async function closeSyncModal() {
  if (S.syncDirty && !(await askConfirm('这次填写还没保存，确定放弃？', {ok: '放弃'}))) return;
  $('syncModal').classList.remove('show');
  S.editingSync = null;
  S.syncDirty = false;
}

async function saveSync() {
  const plan = syncPlanFromForm();
  const payload = {
    name: $('syncName').value.trim(),
    remote_path: S.syncPick || '/',
    local_dir: $('syncLocal').value.trim() || '139同步',
    interval_min: Math.max(5, Number(plan.interval || 60)),
    schedule_mode: plan.mode,
    at_time: plan.at,
    weekday: plan.weekday,
    catch_up: plan.catchUp,
    cron: plan.cron || '',
    max_per_run: Number($('syncMax').value || 50),
    // 编辑时保留原来的启用状态；新建时按「首次同步」选择决定是否立即开跑
    enabled: S.editingSync ? !!S.editingSync.enabled : !!plan.runNow,
    run_now: S.editingSync ? false : !!plan.runNow,
  };
  const btn = $('syncNext');
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = '保存中…';
  try {
    if (S.editingSync) {
      await api('/syncs/' + encodeURIComponent(S.editingSync.id), {method: 'PATCH', body: JSON.stringify(payload)});
    } else {
      await api('/syncs', {method: 'POST', body: JSON.stringify(payload)});
    }
    $('syncModal').classList.remove('show');
    toast(S.editingSync ? '同步任务已保存' : '同步任务已创建');
    S.editingSync = null;
    S.syncDirty = false;
    await loadSyncs();
  } catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; btn.textContent = label; }
}

async function syncOp(id, action) {
  try {
    if (action === 'run') {
      await api('/syncs/' + encodeURIComponent(id) + '/run', {method: 'POST'});
      toast('已开始同步');
    } else if (action === 'toggle') {
      const row = S.syncs.find(x => x.id === id);
      await api('/syncs/' + encodeURIComponent(id), {
        method: 'PATCH', body: JSON.stringify({enabled: !row.enabled})});
      toast(row.enabled ? '已停用定时同步' : '已启用定时同步');
    } else if (action === 'drop') {
      const row = S.syncs.find(x => x.id === id) || {};
      if (!(await askConfirm('删除「' + (row.name || '该任务') + '」这个同步任务？已下载的文件和下载队列不受影响。',
        {title: '删除同步任务', ok: '删除', danger: true}))) return;
      await api('/syncs/' + encodeURIComponent(id), {method: 'DELETE'});
      toast('同步任务已删除');
    }
    await loadSyncs();
  } catch (e) { toast(e.message, true); }
}

// ---------------- speed ----------------
function totalSpeed() {
  return S.tasks.filter(t => t.status === 'running').reduce((a, t) => a + (t.speed || 0), 0);
}

function updateTaskSpeed() {
  const total = totalSpeed();
  $('taskSpeed').textContent = total > 0 ? fmtSpeed(total) : '—';
}

function updateSpeed() {
  const total = totalSpeed();
  $('speedNow').innerHTML = fmtSpeed(total) + '<small>当前总速度</small>';
  $('speedPeak').textContent = '峰值 ' + (S.peak ? fmtSpeed(S.peak) : '—');
  const running = S.tasks.filter(t => t.status === 'running');
  $('speedSub').textContent = running.length ? `${running.length} 个任务正在下载` : '暂无活动的下载任务';
  if (!running.length) {
    $('speedRows').innerHTML = '<div class="empty">开始下载后，这里会显示每个任务的速度。</div>';
    return;
  }
  const max = Math.max(...running.map(t => t.speed || 0), 1);
  $('speedRows').innerHTML = running.map(t => {
    const pct = Math.max(3, (t.speed || 0) / max * 100);
    return `<div class="speed-row">
      <span class="fico file">${ICON.file}</span>
      <span class="nm" title="${esc(t.name)}">${esc(t.name)}</span>
      <span class="bar"><i style="width:${pct}%"></i></span>
      <span class="val">${fmtSpeed(t.speed)}</span>
    </div>`;
  }).join('');
}

function pushHistory() {
  const total = totalSpeed();
  S.peak = Math.max(S.peak, total);
  S.history.push({t: Date.now(), v: total});
  const cut = Date.now() - 120000;
  S.history = S.history.filter(p => p.t >= cut);
}

function drawChart() {
  const cv = $('speedChart');
  if (!cv) return;
  const dpr = window.devicePixelRatio || 1;
  const rect = cv.getBoundingClientRect();
  if (!rect.width) return;
  cv.width = Math.round(rect.width * dpr);
  cv.height = Math.round(rect.height * dpr);
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const w = rect.width, h = rect.height;
  ctx.clearRect(0, 0, w, h);
  const padL = 42, padR = 8, padT = 8, padB = 18;
  const plotW = w - padL - padR, plotH = h - padT - padB;
  const max = Math.max(1, ...S.history.map(p => p.v));
  ctx.strokeStyle = '#e9edf4'; ctx.lineWidth = 1;
  for (let i = 0; i <= 3; i++) {
    const y = padT + plotH * i / 3;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
  }
  ctx.fillStyle = '#98a2b3'; ctx.font = '10px -apple-system,sans-serif';
  ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
  for (let i = 0; i <= 2; i++) {
    const y = padT + plotH * i / 2;
    const v = max * (1 - i / 2); ctx.fillText(v ? fmtSize(v) : '0', padL - 6, y);
  }
  if (S.history.length < 2) {
    ctx.fillStyle = '#98a2b3'; ctx.textAlign = 'center'; ctx.font = '12px -apple-system,sans-serif';
    ctx.fillText('开始下载后显示速度曲线', padL + plotW / 2, padT + plotH / 2);
    return;
  }
  const t0 = Date.now() - 120000;
  const x = ts => padL + Math.max(0, Math.min(1, (ts - t0) / 120000)) * plotW;
  const y = v => padT + plotH - (v / max) * plotH;
  const pts = S.history.map(p => [x(p.t), y(p.v)]);
  const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
  grad.addColorStop(0, 'rgba(47,107,255,.18)');
  grad.addColorStop(1, 'rgba(47,107,255,0)');
  ctx.beginPath();
  ctx.moveTo(pts[0][0], padT + plotH);
  pts.forEach(([px, py]) => ctx.lineTo(px, py));
  ctx.lineTo(pts[pts.length - 1][0], padT + plotH);
  ctx.closePath(); ctx.fillStyle = grad; ctx.fill();
  ctx.beginPath();
  pts.forEach(([px, py], i) => i ? ctx.lineTo(px, py) : ctx.moveTo(px, py));
  ctx.strokeStyle = '#2f6bff'; ctx.lineWidth = 2; ctx.lineJoin = 'round'; ctx.stroke();
  const [lx, ly] = pts[pts.length - 1];
  ctx.beginPath(); ctx.arc(lx, ly, 3, 0, Math.PI * 2); ctx.fillStyle = '#2f6bff'; ctx.fill();
}

function notifyTransitions(rows) {
  if (!S.cfg.notify_browser || !('Notification' in window) || Notification.permission !== 'granted') {
    S.lastStatus = Object.fromEntries(rows.map(t => [t.id, t.status]));
    return;
  }
  for (const t of rows) {
    const old = S.lastStatus[t.id];
    if (old && old !== t.status && ['completed', 'failed'].includes(t.status)) {
      try {
        new Notification(t.status === 'completed' ? '下载完成' : '下载失败', {
          body: t.name + (t.error ? '：' + t.error : ''),
          tag: 'yun139-' + t.id,
        });
      } catch (e) { /* 通知失败不影响主流程 */ }
    }
  }
  S.lastStatus = Object.fromEntries(rows.map(t => [t.id, t.status]));
}

// ---------------- 日志与诊断 ----------------
async function openLogs() {
  closeSettings();
  $('logsModal').classList.add('show');
  await Promise.all([refreshDiag().catch(() => {}), loadLogs()]);
  clearInterval(S.logTimer);
  S.logTimer = setInterval(() => {
    if (!$('logsModal').classList.contains('show') || document.hidden) return;
    loadLogs();
        }, 3000);
}
function closeLogs() {
  $('logsModal').classList.remove('show');
  clearInterval(S.logTimer);
  S.logTimer = null;
}

async function refreshDiag() {
  const v = S.version || {};
  // 系统识别：飞牛 / 群晖 / 威联通等能认出来就显示名字，认不出就只说 Linux
  const nas = (v.nas && v.nas.label) ? v.nas.label : '';
  $('diagEnv').textContent = [nas, v.platform || 'linux', v.uid].filter(Boolean).join(' · ');
  $('diagVer').textContent = 'v' + (v.version || '—') + (v.python ? ' · Python ' + v.python : '');
  try {
    const st = await api('/status');
    if (st.disk) {
      const used = Math.max(0, st.disk.total - st.disk.free);
      $('diagDisk').textContent = fmtSize(used) + ' / ' + fmtSize(st.disk.total);
    } else {
      $('diagDisk').textContent = '—';
    }
    $('diagAuth').textContent = st.ready ? '正常（已登录）'
      : (S.cfg.authorization_set ? '凭据已保存，验证失败' : '未登录');
  } catch (e) {
    $('diagDisk').textContent = '—';
    $('diagAuth').textContent = '异常：' + e.message;
  }
}

async function loadLogs() {
  const box = $('logList');
  const q = $('logSearch').value.trim();
  const level = $('logLevel').value;
  try {
    const r = await api('/logs?limit=500&q=' + encodeURIComponent(q) + '&level=' + encodeURIComponent(level));
    $('logCount').textContent = `${r.total} / 500 条 · 自动刷新`;
    if (!r.items.length) {
      box.innerHTML = '<div class="empty">' + (q || level ? '没有匹配的日志' : '暂无日志') + '</div>';
      return;
    }
    box.innerHTML = r.items.map(it => `<div class="log-item">
      <div class="log-top"><span>${esc(it.time)}</span><span class="lv ${esc(it.level)}">${logLevelLabel(it.level)}</span></div>
      <div class="log-title">${esc(it.title)}</div>
      ${it.detail ? `<div class="log-detail">${esc(it.detail)}</div>` : ''}
    </div>`).join('');
  } catch (e) {
    box.innerHTML = '<div class="empty">' + esc(e.message) + '</div>';
  }
}
function logLevelLabel(l) {
  return {success: '成功', warn: '警告', error: '错误', info: '信息'}[l] || l;
}

async function clearLogs() {
  if (!(await askConfirm('清空当前面板日志？诊断包也会随之变空。', {ok: '清空', danger: true}))) return;
  try { await api('/logs', {method: 'DELETE'}); await loadLogs(); toast('日志已清空'); }
  catch (e) { toast(e.message, true); }
}

async function downloadDiagnostics() {
  try {
    const r = await fetch('/api/diagnostics.zip', {credentials: 'same-origin'});
    if (r.status === 401) {
      showLogin('登录已失效，请重新输入密码');
      throw new Error('请先登录');
    }
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const blob = await r.blob();
    const cd = r.headers.get('Content-Disposition') || '';
    const m = cd.match(/filename="?([^";]+)"?/);
    const name = m ? m[1] : 'yun139-diagnostics.zip';
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 3000);
  } catch (e) { toast('诊断包下载失败：' + e.message, true); }
}

// ---------------- shares ----------------
async function addShare() {
  const link = $('shareLink').value.trim();
  if (!link) { toast('先填分享链接', true); return; }
  const password = $('sharePwd').value.trim();
  try {
    const r = await api('/share', {method: 'POST', body: JSON.stringify({link, password})});
    setItems(r);
    S.stack = [{id: 'root', name: '我的云盘'}, {id: r.id, name: '分享'}];
    S.filter = ''; $('searchInput').value = '';
    renderCrumb(); renderFiles();
    switchTab('browse');
    toast('解析成功，共 ' + S.items.length + ' 项');
    await loadShares();
  } catch (e) { toast(e.message, true); }
}

async function loadShares() {
  const box = $('shareList');
  try {
    const rows = await api('/shares');
    if (!rows.length) { box.innerHTML = '<div class="empty">暂无记录</div>'; return; }
    box.innerHTML = rows.map((s, i) =>
      `<div class="share-item">
        <span class="fico file">${ICON.file}</span>
        <span class="sl"><b>分享 ${i + 1}</b>${esc(s.link)}${s.has_password ? ' · 含提取码' : ''}</span>
        <button class="sm ghost" data-share-open="${i}">浏览</button>
        <button class="sm danger" data-share-drop="${i}">删除</button>
      </div>`).join('');
  } catch (e) { box.innerHTML = '<div class="empty">' + esc(e.message) + '</div>'; }
}

async function openShare(i) {
  try {
    const r = await api('/shares/' + i + '/open', {method: 'POST'});
    setItems(r);
    S.stack = [{id: 'root', name: '我的云盘'}, {id: r.id, name: '分享'}];
    S.filter = ''; $('searchInput').value = '';
    renderCrumb(); renderFiles(); switchTab('browse');
  } catch (e) { toast(e.message, true); }
}

async function dropShare(i) {
  try { await api('/shares?index=' + i, {method: 'DELETE'}); await loadShares(); }
  catch (e) { toast(e.message, true); }
}

// ---------------- wiring ----------------
if ($('cfgDownloadSel')) {
  $('cfgDownloadSel').addEventListener('change', () => {
    const v = $('cfgDownloadSel').value;
    const custom = toggleCustomDir();
    if (v && v !== '__custom__') $('cfgDownload').value = v;
    renderDownloadHint();
    if (custom) $('cfgDownload').focus();
  });
}
if ($('cfgDownload')) $('cfgDownload').addEventListener('input', renderDownloadHint);
['syncInterval', 'syncAtHour', 'syncAtMin', 'syncWeekday', 'syncCatchUp'].forEach(id => {
  const el = $(id);
  if (!el) return;
  const onChange = () => { syncPlanFromForm(); renderPlanUI(); };
  el.addEventListener('input', onChange);
  el.addEventListener('change', onChange);
});
document.querySelectorAll('input[name="syncFirst"]').forEach(r => r.addEventListener('change', () => {
  syncPlanFromForm();
  if (S.syncStep === 3) renderSyncSteps();
}));
if ($('syncLocal')) $('syncLocal').addEventListener('input', () => {
  renderLocalHint();
  if (S.syncStep === 2) renderSyncSteps();
});
if ($('syncName')) $('syncName').addEventListener('input', () => {
  if (S.syncStep === 2) renderSyncSteps();
});
// 间隔输完（change 而非 input）再回写钳制后的值，避免打字时数字被改
if ($('syncInterval')) $('syncInterval').addEventListener('change', () => {
  syncPlanFromForm();
  $('syncInterval').value = S.syncPlan.interval;
  renderPlanUI();
});
if ($('syncCron')) $('syncCron').addEventListener('input', () => {
  syncPlanFromForm();
  renderPlanUI();
});
if ($('askOk')) $('askOk').addEventListener('click', () => settleAsk(true));
document.querySelectorAll('#syncPlanCron .preset').forEach(btn => btn.addEventListener('click', () => {
  S.syncPlan.cron = btn.dataset.cron;
  $('syncCron').value = S.syncPlan.cron;
  S.syncDirty = true;
  renderPlanUI();
}));
// 向导里任何填写动作都算「有未保存内容」，关窗前提醒
if ($('syncModal')) {
  $('syncModal').addEventListener('click', e => {
    if (e.target.closest('[data-close],#syncNext')) return;
    S.syncDirty = true;
  });
  $('syncModal').addEventListener('input', () => { S.syncDirty = true; });
}
document.addEventListener('click', e => {
  if (!e.target.closest('.menu-wrap')) closeSettingsMenu();
  if (e.target.classList.contains('modal')) {
    if (e.target.id === 'accountModal') closeAccount();
    if (e.target.id === 'settingsModal') closeSettings();
    if (e.target.id === 'panelAccountModal') closePanelAccount();
    if (e.target.id === 'logsModal') closeLogs();
    if (e.target.id === 'syncModal') { closeSyncModal(); }
    if (e.target.id === 'askModal') { settleAsk(false); }
    if (e.target.id === 'appearanceModal') $('appearanceModal').classList.remove('show');
    if (e.target.id === 'syncDefaultsModal') $('syncDefaultsModal').classList.remove('show');
    if (e.target.id === 'infoModal') $('infoModal').classList.remove('show');
    return;
  }
  // 先找按钮：菜单项/卡片里的 <b>、<small> 是文字，必须冒泡到外层 button 才算命中，
  // 否则点到文字就没反应（只对不在按钮里的 <b> 单独兜底）
  const t = e.target.closest('button, .nm') || e.target.closest('b');
  if (!t) return;
  if (t.id === 'syncMoreDirs') { loadSyncDirs(S.syncDirId || 'root', true); return; }
  if (t.dataset.syncLog) {
    const row = S.syncs.find(x => x.id === t.dataset.syncLog);
    openLogs().then(() => {
      $('logSearch').value = (row && row.name) || '';
      loadLogs();
    });
    return;
  }
  const planBtn = e.target.closest('#syncPlanModes .plan-mode');
  if (planBtn && !planBtn.disabled) {
    S.syncPlan.mode = planBtn.dataset.plan;
    renderPlanUI();
    return;
  }
  const stepEl = e.target.closest('#syncSteps .step');
  if (stepEl && $('syncModal').classList.contains('show')) {
    S.syncStep = Number(stepEl.dataset.step);
    renderSyncSteps();
    return;
  }
  if (t.dataset.tab) { switchTab(t.dataset.tab); return; }
  if (t.dataset.dismiss) {
    const box = $(t.dataset.dismiss);
    if (box) box.hidden = true;
    return;
  }
  if (t.dataset.close) {
    if (t.dataset.close === 'askModal') { settleAsk(false); return; }
    if (t.dataset.close === 'syncModal') { closeSyncModal(); return; }
    $(t.dataset.close).classList.remove('show');
    return;
  }
  if (t.id === 'settingsBtn') { toggleSettingsMenu(); return; }
  if (t.dataset.menu) { menuAction(t.dataset.menu); return; }
  if (t.dataset.themeSet) { setTheme(t.dataset.themeSet); return; }
  if (t.id === 'syncDefaultsSave') { saveSyncDefaults(); return; }
  if (t.id === 'manageSyncBtn') { $('syncDefaultsModal').classList.remove('show'); switchTab('sync'); return; }
  if (t.id === 'settingsSave') { saveSettings(); return; }
  if (t.id === 'forgotBtn') { toggleForgotBox(); return; }
  if (t.id === 'sendCodeBtn') { sendRecoveryCode(); return; }
  if (t.id === 'resendCodeBtn') { sendRecoveryCode(); return; }
  if (t.id === 'resetSubmitBtn') { verifyRecoveryReset(); return; }
  if (t.id === 'openAccountBtn') { openPanelAccount(); return; }
  if (t.id === 'openLogsBtn' || t.id === 'logsBtn') { openLogs(); return; }
  if (t.id === 'pwSave') { savePanelPassword(); return; }
  if (t.id === 'recoveryToggle') {
    const form = $('recoveryForm');
    form.hidden = !form.hidden;
    if (!form.hidden) $('recoveryEmail').focus();
    return;
  }
  if (t.id === 'recoverySave') { saveRecoveryConfig(); return; }
  if (t.id === 'recoveryClear') { clearRecoveryConfig(); return; }
  if (t.id === 'logoutBtn') { panelLogout(); return; }
  if (t.id === 'refreshLogs') { loadLogs().then(() => toast('日志已刷新')); return; }
  if (t.id === 'clearLogs') { clearLogs(); return; }
  if (t.id === 'downloadDiag') { downloadDiagnostics(); return; }
  if (t.id === 'accountBtn') { openAccount(); return; }
  if (t.id === 'refreshAcct') { loadAccount().then(() => toast('账号信息已刷新')); return; }
  if (t.id === 'loginBtn') { loginAndSave(); return; }
  if (t.dataset.mode) { selectMode(t.dataset.mode); return; }
  if (t.id === 'refreshFiles') { browse(S.cur); return; }
  if (t.id === 'refreshTasks') { loadTasks().then(() => toast('任务已刷新')); return; }
  if (t.id === 'refreshSpeed') { loadTasks().then(drawChart); return; }
  if (t.id === 'clearFinished') { clearFinished(); return; }
  if (t.id === 'retryFailed') { retryFailed(); return; }
  if (t.id === 'storageRecheck') { checkStorage(true); return; }
  if (t.id === 'newSyncBtn') { openSyncModal(null); return; }
  if (t.id === 'refreshSyncs') { loadSyncs().then(() => toast('同步任务已刷新')); return; }
  if (t.id === 'syncSave') { saveSync(); return; }
  if (t.dataset.syncRun) { syncOp(t.dataset.syncRun, 'run'); return; }
  if (t.dataset.syncEdit) { openSyncModal(S.syncs.find(x => x.id === t.dataset.syncEdit)); return; }
  if (t.dataset.syncToggle) { syncOp(t.dataset.syncToggle, 'toggle'); return; }
  if (t.dataset.syncDrop) { syncOp(t.dataset.syncDrop, 'drop'); return; }
  if (t.id === 'syncNext') { syncStepNext(); return; }
  if (t.id === 'syncPrev') { syncStepBack(); return; }
  if (t.id === 'syncBack') { syncStepBack(); return; }
  if (t.dataset.syncPick != null) { pickSyncDir(Number(t.dataset.syncPick)); return; }
  if (t.dataset.syncEnter != null) { enterSyncDir(Number(t.dataset.syncEnter)); return; }
  if (t.dataset.syncCrumb != null) { syncCrumbGo(t.dataset.syncCrumb); return; }
  if (t.id === 'openShareBtn') { addShare(); return; }
  if (t.dataset.updateRecheck) { openUpdate(true); return; }
  if (t.dataset.supportTab) { switchSupport(t.dataset.supportTab); return; }
  if (t.dataset.moreFiles) { browseMore(); return; }
  if (t.dataset.enter != null) { enterDir(t.dataset.enter); return; }
  if (t.dataset.dl != null) { downloadFile(t.dataset.dl); return; }
  if (t.dataset.crumb != null) { gotoCrumb(t.dataset.crumb); return; }
  if (t.dataset.act) { taskOp(t.dataset.id, t.dataset.act); return; }
  if (t.dataset.shareOpen != null) { openShare(Number(t.dataset.shareOpen)); return; }
  if (t.dataset.shareDrop != null) { dropShare(Number(t.dataset.shareDrop)); return; }
});

document.addEventListener('input', e => {
  if (e.target.id === 'searchInput') {
    S.filter = e.target.value;
    renderFiles();
  }
  if (e.target.id === 'onlyMissing') {
    renderFiles();
  }
  if (e.target.id === 'logSearch') {
    clearTimeout(S.logDebounce);
    S.logDebounce = setTimeout(loadLogs, 250);
  }
});
document.addEventListener('change', e => {
  if (e.target.id === 'logLevel') loadLogs();

  if (e.target.id === 'prefDefaultTab') saveUiPrefs({defaultTab: e.target.value});
});

document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    closeSettingsMenu(); closeSettings(); closePanelAccount(); closeLogs(); closeAccount();
    if ($('askModal').classList.contains('show')) { settleAsk(false); }
    if ($('syncModal').classList.contains('show')) { closeSyncModal(); } else {
      $('syncModal').classList.remove('show');
    }
    ['appearanceModal', 'syncDefaultsModal', 'infoModal'].forEach(id => $(id).classList.remove('show'));
  }
  if (e.key === 'Enter' && (e.target.id === 'shareLink' || e.target.id === 'sharePwd')) addShare();
});

S.loggedIn = false;

async function boot() {
  await loadVersion();
  silentUpdateCheck();
  try { await loadConfig(); } catch (e) { toast(e.message, true); }
  await checkDownloadFallback();
  await refreshStatus();
  await loadAccount();
  try { await browse('root'); } catch (e) { /* 未登录时由登录页接管 */ }
  await loadTasks();
  const urlTab = new URLSearchParams(location.search).get('tab');
  const tab = urlTab || S.prefs.defaultTab;
  if (tab && ['browse', 'tasks', 'sync', 'speed', 'share'].includes(tab)) switchTab(tab, false);
}

function startTimers() {
  setInterval(() => {
    if (document.hidden || !S.loggedIn) return;
    refreshStatus();
    loadAccount();
  }, 20000);
  setInterval(() => {
    if (document.hidden || !S.loggedIn) return;
    // 任务列表只在「下载任务 / 速度」页高频刷新；停在文件、同步、分享页时降频，
    // 避免 NAS 上长时间挂着一个页面就每 2.5 秒打一次任务接口
    if (S.tab === 'tasks' || S.tab === 'speed') loadTasks();
  }, 2500);
  setInterval(() => {
    if (!document.hidden && S.loggedIn && S.tab !== 'tasks' && S.tab !== 'speed') loadTasks();
  }, 15000);
  setInterval(() => {
    if (document.hidden || !S.loggedIn || S.tab !== 'speed') return;
    pushHistory();
    updateSpeed();
    drawChart();
  }, 2000);
  setInterval(() => {
    if (!document.hidden && S.loggedIn && S.tab === 'sync') loadSyncs();
  }, 8000);
  // 同步正在跑时加密刷新，让扫描进度/下载计数能看到变化
  setInterval(() => {
    if (document.hidden || !S.loggedIn || S.tab !== 'sync') return;
    if ((S.syncs || []).some(x => x.status === 'syncing')) loadSyncs();
  }, 1500);
  setInterval(() => {
    if (!document.hidden && S.loggedIn && S.tab === 'share') loadShares();
  }, 15000);
}

(async function init() {
  applyTheme(S.prefs.theme);
  if (window.matchMedia) {
    matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
      if (S.prefs.theme === 'auto') applyTheme('auto');
    });
  }
  const form = $('loginForm');
  if (form) {
    form.addEventListener('submit', ev => {
      if (!$('setupFields') || $('setupFields').hidden) submitLogin(ev);
      else submitSetup(ev);
    });
  }
  let authed = false;
  try {
    // 只查登录状态：未登录时页面直接躺在登录层上，不先请求一堆会 401 的接口
    const r = await fetch('/api/session', {credentials: 'same-origin'});
    const st = await r.json().catch(() => ({}));
    authed = !!st.authenticated;
    if (st.username && $('loginUser')) $('loginUser').value = st.username;
    if (!st.account_ready) showLogin('面板账号文件不可用，请看应用日志');
    else if (authed) { hideLogin(); S.loggedIn = true; await boot(); }
    else showLogin('');
  } catch (e) {
    showLogin('连不上面板服务，请稍后重试');
    S.loggedIn = false;
  }
  startTimers();
})();
