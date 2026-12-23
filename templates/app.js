/* 轻享前端逻辑 —— 模板可直接编辑 */
const $ = (id) => document.getElementById(id);
const state = {
  user: null, net: {}, title: '轻享', path: '', items: [], selected: new Set(), copyUrl: '',
  tab: 'files', logOffset: 0, logLimit: 20, logTotal: 0, users: [], config: null, fw: null,
  lanIps: [], port: 0, shareRev: null, shareDirty: false, renaming: null
};

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
/* ==== QR-BEGIN ====
   精简二维码生成器：Byte 模式 / 纠错 L / 版本 1–5（最多 106 字节，够装局域网地址）。
   只为实现"扫码打开管理页"，故不支持中文模式、数字模式与更高纠错级别。
   正确性由 tests/qr_check.js 与 Python qrcode 库逐模块比对保证，改动算法后必须重跑。
   ==== QR-END ==== */
const QRMini = (function () {
  // 版本 1–5 / 纠错 L：总码字、数据码字、纠错码字、对齐图案中心坐标
  const CAP = [
    { data: 19,  ecc: 7,  align: [] },
    { data: 34,  ecc: 10, align: [6, 18] },
    { data: 55,  ecc: 15, align: [6, 22] },
    { data: 80,  ecc: 20, align: [6, 26] },
    { data: 108, ecc: 26, align: [6, 30] }
  ];
  const EXP = new Uint8Array(512), LOG = new Uint8Array(256);
  (function () {
    let x = 1;
    for (let i = 0; i < 255; i++) { EXP[i] = x; LOG[x] = i; x <<= 1; if (x & 0x100) x ^= 0x11d; }
    for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
  })();
  const mul = (a, b) => (a === 0 || b === 0) ? 0 : EXP[LOG[a] + LOG[b]];

  function genPoly(deg) {
    let p = [1];
    for (let i = 0; i < deg; i++) {
      const n = new Array(p.length + 1).fill(0);
      for (let j = 0; j < p.length; j++) { n[j] ^= p[j]; n[j + 1] ^= mul(p[j], EXP[i]); }
      p = n;
    }
    return p;
  }
  function eccBytes(data, deg) {
    const gen = genPoly(deg), res = new Uint8Array(deg);
    for (let i = 0; i < data.length; i++) {
      const f = data[i] ^ res[0];
      for (let j = 0; j < deg - 1; j++) res[j] = res[j + 1] ^ mul(gen[j + 1], f);
      res[deg - 1] = mul(gen[deg], f);
    }
    return res;
  }
  function toBytes(text) {
    const out = [];
    for (let i = 0; i < text.length; i++) {
      const c = text.charCodeAt(i);
      if (c < 0x80) out.push(c);
      else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 63));
      else out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    }
    return out;
  }
  function chooseVersion(n) {
    for (let v = 1; v <= CAP.length; v++) {
      if (4 + 8 + 8 * n + 4 <= CAP[v - 1].data * 8) return v;
    }
    return 0;
  }
  function encode(bytes, ver) {
    const cap = CAP[ver - 1], bits = [];
    const push = (v, len) => { for (let k = len - 1; k >= 0; k--) bits.push((v >> k) & 1); };
    push(4, 4);                       // 模式指示符：Byte
    push(bytes.length, 8);            // 版本 1–9 的字符计数是 8 位
    for (const b of bytes) push(b, 8);
    const capBits = cap.data * 8;
    for (let i = 0; i < 4 && bits.length < capBits; i++) bits.push(0);   // 终止符
    while (bits.length % 8) bits.push(0);
    const out = [];
    for (let i = 0; i < bits.length; i += 8) {
      let v = 0;
      for (let j = 0; j < 8; j++) v = (v << 1) | bits[i + j];
      out.push(v);
    }
    for (let i = 0; out.length < cap.data; i++) out.push(i % 2 ? 0x11 : 0xec);  // 填充码字
    return out;
  }
  // 纠错级别 L(01) + 掩码 0，走 BCH(15,5) 再异或 0x5412
  function formatBits(mask) {
    const data = (1 << 3) | mask;
    let rem = data;
    for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
    return ((data << 10) | rem) ^ 0x5412;
  }

  function build(text) {
    const bytes = toBytes(text);
    const ver = chooseVersion(bytes.length);
    if (!ver) return null;                                  // 超长就不画，页面仍显示文字地址
    const cap = CAP[ver - 1];
    const all = encode(bytes, ver).concat(Array.from(eccBytes(encode(bytes, ver), cap.ecc)));
    const size = ver * 4 + 17;
    const mod = new Uint8Array(size * size);
    const fn = new Uint8Array(size * size);                 // 1 = 功能图案，数据填充要跳过
    const set = (r, c, dark) => {
      if (r < 0 || c < 0 || r >= size || c >= size) return;
      mod[r * size + c] = dark ? 1 : 0;
      fn[r * size + c] = 1;
    };
    // 三个定位图案 + 分隔符
    for (const [or_, oc] of [[0, 0], [0, size - 7], [size - 7, 0]]) {
      for (let r = -1; r <= 7; r++) for (let c = -1; c <= 7; c++) {
        const ring = (r >= 0 && r <= 6 && (c === 0 || c === 6)) || (c >= 0 && c <= 6 && (r === 0 || r === 6));
        const core = r >= 2 && r <= 4 && c >= 2 && c <= 4;
        set(or_ + r, oc + c, (ring || core) ? 1 : 0);
      }
    }
    // 定时图案
    for (let t = 8; t < size - 8; t++) { set(6, t, t % 2 === 0 ? 1 : 0); set(t, 6, t % 2 === 0 ? 1 : 0); }
    // 对齐图案（跳过与定位图案重叠的三处）
    const al = cap.align;
    for (const ar of al) for (const ac of al) {
      if ((ar <= 8 && ac <= 8) || (ar <= 8 && ac >= size - 9) || (ar >= size - 9 && ac <= 8)) continue;
      for (let dr = -2; dr <= 2; dr++) for (let dc = -2; dc <= 2; dc++) {
        set(ar + dr, ac + dc, Math.max(Math.abs(dr), Math.abs(dc)) !== 1 ? 1 : 0);
      }
    }
    set(size - 8, 8, 1);                                    // 固定暗模块
    // 格式信息占位（先占住位置，避免数据写进来）
    // 注意：格式信息是"沿定位图案外缘"铺开的，第一副本在列 8 的上段 + 行 8 的左段，
    // 写成 [行, 列]，顺序对应 bit0→bit14。
    const fmtPos = [];
    for (let i = 0; i <= 5; i++) fmtPos.push([i, 8]);              // bit0..5：行 0..5，列 8
    fmtPos.push([7, 8], [8, 8], [8, 7]);                           // bit6, bit7, bit8
    for (let i = 9; i <= 14; i++) fmtPos.push([8, 14 - i]);        // bit9..14：行 8，列 5..0
    for (let i = 0; i <= 7; i++) fmtPos.push([8, size - 1 - i]);   // 第二副本 bit0..7：行 8，右侧往左
    for (let i = 8; i <= 14; i++) fmtPos.push([size - 15 + i, 8]); // 第二副本 bit8..14：列 8，下方往上
    for (const p of fmtPos) set(p[0], p[1], 0);
    // 数据按两列一组蛇形填充，掩码 0：(行+列) 为偶数则翻转
    let idx = 0;
    const total = all.length * 8;
    const rest = [];                                        // 余位（凑不满一个码字的位置）
    for (let right = size - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;                           // 跳过垂直定时列
      for (let vert = 0; vert < size; vert++) {
        for (let j = 0; j < 2; j++) {
          const col = right - j;
          const row = ((right + 1) & 2) === 0 ? size - 1 - vert : vert;
          if (fn[row * size + col]) continue;
          if (idx < total) {
            const bit = (all[idx >> 3] >> (7 - (idx & 7))) & 1;
            mod[row * size + col] = bit ^ (((row + col) % 2 === 0) ? 1 : 0);
            idx++;
          } else {
            // 余位：规范要求保持亮、且不参与掩码（python-qrcode 会给余位也套掩码，
            // 那不影响解码，但逐个模块比对时要排除）
            rest.push([row, col]);
          }
        }
      }
    }
    // 写回格式信息（两处副本各 15 位，低位在前）
    const fbits = formatBits(0);
    for (let m = 0; m < fmtPos.length; m++) {
      const p = fmtPos[m];
      mod[p[0] * size + p[1]] = (fbits >> (m % 15)) & 1;
    }
    return { size, version: ver, modules: mod, codewords: all, remainder: rest };
  }

  function draw(canvas, text, px) {
    const q = build(text);
    if (!q || !canvas) return false;
    const margin = 4, total = q.size + margin * 2;
    const scale = Math.max(2, Math.floor((px || 148) / total));
    canvas.width = canvas.height = total * scale;
    canvas.style.width = canvas.style.height = (total * scale) + 'px';
    const g = canvas.getContext('2d');
    g.fillStyle = '#ffffff';
    g.fillRect(0, 0, canvas.width, canvas.height);
    g.fillStyle = '#111827';
    for (let r = 0; r < q.size; r++) for (let c = 0; c < q.size; c++) {
      if (q.modules[r * q.size + c]) g.fillRect((c + margin) * scale, (r + margin) * scale, scale, scale);
    }
    return true;
  }

  return { build, draw };
})();
/* QR-END */

function toast(msg, ms = 2400) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.remove('hidden');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add('hidden'), ms);
}
/* 局域网是 http，navigator.clipboard 常被浏览器禁用；失败时回退到 execCommand */
async function copyText(text, okMsg) {
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(text);
    else {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      document.body.removeChild(ta);
      if (!ok) throw new Error('execCommand 失败');
    }
    toast(okMsg + text);
  } catch (e) { toast('复制失败，请手动选中复制：' + text); }
}
async function api(path, options = {}) {
  const opt = { credentials: 'same-origin', ...options };
  if (opt.json !== undefined) {
    opt.body = JSON.stringify(opt.json);
    opt.headers = { 'Content-Type': 'application/json', ...(opt.headers || {}) };
    delete opt.json;
  }
  const res = await fetch(path, opt);
  let data;
  try { data = await res.json(); } catch (e) { data = { ok: false, error: '服务器响应格式错误' }; }
  if (res.status === 401 && state.user) showLogin();
  if (!res.ok || data.ok === false) throw new Error(data.error || ('请求失败 ' + res.status));
  return data;
}

/* ---------------- 登录与主界面 ---------------- */
function showLogin() {
  state.user = null;
  hideWelcome();
  hideMiniStatus();
  $('appView').classList.add('hidden');
  $('loginView').classList.remove('hidden');
  $('loginErr').textContent = '';
}
function hideWelcome() {
  const w = $('welcomeCard');
  if (w) w.classList.add('hidden');
}
function hideMiniStatus() {
  document.querySelectorAll('.sb-status').forEach(el => el.classList.add('hidden'));
}
/* 首启卡片关掉后，地址 / 服务状态 / 密码入口收缩成侧栏（手机端在正文顶部）常驻条 */
function renderMiniStatus(force) {
  const pw = (state.net && state.net.initial_password) || '';
  const local = !!state.net.local_admin;
  const url = lanUrl().replace(/^https?:\/\//, '').replace(/\/$/, '');
  document.querySelectorAll('.sb-status').forEach(el => {
    const u = el.querySelector('.mini-url');
    if (u) u.textContent = url;
    const p = el.querySelector('.mini-pw');
    if (p) p.innerHTML = local
      ? (pw ? '访问密码：' + esc(pw)
            : '你已修改登录密码' +
              '<button class="mini-help" type="button">忘记密码怎么办？</button>')
      : '';
    // 非本机管理员（如手机登录的同事账号）：密码行整行隐藏。
    // 对方已用自己的密码登录，不存在"向管理员索取访问密码"这回事。
    const row2 = p && p.closest('.row2');
    if (row2) row2.classList.toggle('hidden', !local);
    const b = el.querySelector('.mini-copy');
    if (b) b.classList.toggle('hidden', !pw);
  });
  const show = force === true || !state.net.first_run;
  document.querySelectorAll('.sb-status').forEach(el => el.classList.toggle('hidden', !show));
}
function enterApp(user, title, net) {
  state.user = user;
  state.net = net || {};
  state.title = title || state.title;
  $('loginView').classList.add('hidden');
  $('appView').classList.remove('hidden');
  $('siteTitle').textContent = state.title;
  const localAdmin = !!state.net.local_admin;
  $('userChip').textContent = user.username + (user.is_admin ? ' · 管理员' : '') +
    (localAdmin ? ' · 本机免密' : '');
  // 本机免密时"退出登录"没有意义（刷新就又是管理员），直接藏起来
  $('btnLogout').classList.toggle('hidden', localAdmin);
  state.copyUrl = lanUrl();
  document.querySelectorAll('.admin-only').forEach(el => el.classList.toggle('hidden', !user.is_admin));
  applyPerms();
  switchTab('files');
  loadFiles('');
  if (user.is_admin) { loadUsers(); loadLogs(); loadConfig(); }
  if (state.net.first_run) { hideMiniStatus(); renderWelcome(state.net); }
  else { hideWelcome(); renderMiniStatus(); }
  // 支持 ?tab=settings 之类的直达链接（支持同事时可以直接发"设置页"给对方看）
  const want = new URLSearchParams(location.search).get('tab');
  if (want && ['users', 'logs', 'settings'].indexOf(want) >= 0 && user.is_admin) switchTab(want);
  maybeHandleShareIntent();
}

/* 统一计算局域网访问地址（带尾斜杠）。优先用已缓存的 state，其次用传入的 net */
function lanUrl(net) {
  const n = net || state.net || {};
  const ip = ((n.lan_ips || state.lanIps) || [])[0];
  const port = (n.port || state.port) || location.port;
  return ip ? 'http://' + ip + ':' + port + '/' : location.origin + '/';
}

/* ---------------- 首启引导 ---------------- */
function renderWelcome(net) {
  const url = lanUrl(net);
  const pw = net.initial_password || '';
  $('welcomeUrl').textContent = url;
  $('welcomePw').textContent = pw || '已修改登录密码';
  $('welcomePwTip').textContent = pw
    ? '把以上的初始密码，输入手机浏览器登录页'
    : '你已修改登录密码；忘记时请找到电脑右下角任务栏托盘的轻享图标，点击鼠标右键选择「重置管理员密码」。';
  $('btnCopyWelcomePw').classList.toggle('hidden', !pw);
  $('welcomeCard').classList.remove('hidden');
  QRMini.draw($('welcomeQr'), url, 190);
  renderFw({ present: !!(net.firewall && net.firewall.ok), state: net.firewall });
  renderWelcomeFwHint(net);
}
/* 引导卡防火墙提示：必须按每次传入的真实状态刷新，否则移除规则后会残留"已放行"旧文案 */
function renderWelcomeFwHint(net) {
  const el = $('welcomeFwHint');
  const fw = net && net.firewall;
  el.textContent = fw && fw.ok
    ? '防火墙已放行，手机可以连接了。'
    : '防火墙尚未放行，手机暂时连不上；点上方按钮放行一次即可。';
}
/* 点击二维码：弹出居中大图，方便远一点或对不准时扫码 */
function openQrZoom(text) {
  showModal('手机扫码，打开登录页',
    '<div class="qr-zoom"><canvas id="zoomQr" class="qr-canvas" width="300" height="340"></canvas>' +
    '<p class="sub">用手机相机或微信扫一扫</p></div>',
    async () => {}, true);
  QRMini.draw($('zoomQr'), text, 340);
}
document.addEventListener('click', e => {
  const hit = e.target.closest('.qr-frame, .qr-canvas.zoomable');
  if (hit) openQrZoom(lanUrl());
});
$('btnWelcomeFw').addEventListener('click', () => $('btnFwApply').click());
$('btnCopyWelcomeUrl').addEventListener('click', () => copyText($('welcomeUrl').textContent, '已复制：'));
$('btnCopyWelcomePw').addEventListener('click', () => copyText($('welcomePw').textContent, '已复制访问密码：'));
document.addEventListener('click', e => {
  const b = e.target.closest('.mini-copy');
  if (b) {
    const pw = (state.net && state.net.initial_password) || '';
    if (pw) copyText(pw, '已复制访问密码：');
    return;
  }
  if (e.target.closest('.mini-help')) {
    showModal('忘记登录密码怎么办？',
      '<p>请找到电脑右下角任务栏托盘的轻享图标，点击鼠标右键选择「重置管理员密码」。</p>',
      async () => {}, true);
  }
});
$('btnWelcomeDone').addEventListener('click', async () => {
  hideWelcome();
  state.net.first_run = false;
  renderMiniStatus();
  try { await api('/api/welcome/dismiss', { method: 'POST', json: {} }); } catch (e) { /* 忽略 */ }
});
function applyPerms() {
  const p = state.user;
  const canUpload = p.is_admin || p.perm_upload;
  // 核心能力保留可见但置灰，让人知道功能存在；破坏性按钮（删除）才隐藏
  const dim = (id, ok, tip) => {
    const el = $(id);
    el.classList.remove('hidden');
    el.classList.toggle('perm-off', !ok);
    el.disabled = !ok;
    if (!ok) el.title = tip || '你的账号无此权限';
    else el.removeAttribute('title');
  };
  dim('btnUpload', canUpload, '你的账号没有上传权限');
  dim('btnMkdir', canUpload, '你的账号没有上传权限');
  dim('btnDownload', p.is_admin || p.perm_read, '你的账号没有读取权限');
  // 文件夹上传还要看浏览器能力（FR-19）：不支持时连置灰入口也不露
  const canDir = canUpload && ('webkitdirectory' in document.createElement('input'));
  dim('btnUploadDir', canDir, '你的账号没有上传权限');
  $('btnUploadDir').classList.toggle('hidden', !canDir);
  $('btnDelete').classList.toggle('hidden', !(p.is_admin || p.perm_delete));
}
function switchTab(tab) {
  state.tab = tab;
  if ($('welcomeCard') && !$('welcomeCard').classList.contains('hidden')) {
    if (tab !== 'files') { hideWelcome(); renderMiniStatus(true); }
    else hideMiniStatus();
  }
  document.querySelectorAll('[data-tab]').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  ['files', 'users', 'logs', 'settings'].forEach(t =>
    $('tab-' + t).classList.toggle('hidden', t !== tab));
  // 在其他页收到过「共享内容有更新」：切回文件页时自动拉取最新列表，不用手动刷新
  if (tab === 'files' && state.shareDirty && state.user) {
    state.shareDirty = false;
    showFileUpdateBar(false);
    markFilesNews(false);
    loadFiles(state.path);
  }
}
document.querySelectorAll('[data-tab]').forEach(b => b.addEventListener('click', () => switchTab(b.dataset.tab)));

/* ---------------- 文件共享 ---------------- */
async function loadFiles(path) {
  try {
    const d = await api('/api/list?p=' + encodeURIComponent(path));
    state.path = path;
    state.items = d.items;
    state.renaming = null;
    if (typeof d.rev === 'number') state.shareRev = d.rev;
    state.shareDirty = false;
    showFileUpdateBar(false);
    markFilesNews(false);
    state.selected.clear();
    renderFiles();
    renderCrumb();
    renderRootBadge();
  } catch (e) { toast(e.message); }
}
/* 共享根标识：管理员看完整路径，同事看文件夹名（来源 /api/session.share_root_name） */
function renderRootBadge() {
  const el = $('rootBadge');
  if (!el) return;
  const cfgRoot = state.config && state.config.share_dir;
  const full = !!(state.user && state.user.is_admin && cfgRoot);
  const label = full ? cfgRoot : ((state.net && state.net.share_root_name) || '');
  el.classList.toggle('hidden', !label);
  $('rootPath').textContent = label;
  if (full) el.title = '完整路径：' + cfgRoot;
  else el.removeAttribute('title');
}
function renderCrumb() {
  const parts = state.path.split('/').filter(Boolean);
  let html = '<a data-path="">全部文件</a>';
  let acc = '';
  parts.forEach(p => {
    acc += (acc ? '/' : '') + p;
    html += '<span>›</span><a data-path="' + esc(acc) + '">' + esc(p) + '</a>';
  });
  $('crumb').innerHTML = html;
  $('crumb').querySelectorAll('a').forEach(a =>
    a.addEventListener('click', () => loadFiles(a.dataset.path)));
}
function can(perm) { return state.user.is_admin || state.user['perm_' + perm]; }
function renderFiles() {
  const rows = state.items.map(it => {
    const ico = it.is_dir ? '📁' : (/\.(zip|rar|7z|tar|gz)$/i.test(it.name) ? '🗜' :
      /\.(png|jpg|jpeg|gif|webp|bmp)$/i.test(it.name) ? '🖼' :
      /\.(doc|docx|pdf|txt|md|xls|xlsx|ppt|pptx)$/i.test(it.name) ? '📄' : '📎');
    const r = state.renaming && state.renaming.name === it.name ? state.renaming : null;
    let nameHtml, opsHtml;
    if (r) {
      // 行内重命名：只编辑主名，后缀固定展示、不可改动（与 Windows 隐藏扩展名时的行为一致）
      nameHtml = '<div class="rename-box">' +
        '<span class="file-ico">' + ico + '</span>' +
        '<input class="rename-input" id="renameInput" value="' + esc(r.base) + '" ' +
        'spellcheck="false" autocomplete="off" aria-label="新名称">' +
        (r.ext ? '<span class="rename-ext">' + esc(r.ext) + '</span>' : '') +
        '</div>';
      opsHtml = '<button class="row-btn rename-act" data-rename="ok" type="button">保存</button>' +
        '<button class="row-btn rename-act" data-rename="cancel" type="button">取消</button>';
    } else {
      nameHtml = '<div class="file-name" data-open="' + esc(it.name) + '" data-dir="' + it.is_dir + '">' +
        '<span class="file-ico">' + ico + '</span><span>' + esc(it.name) + '</span></div>';
      const ops = [];
      if (!it.is_dir) ops.push('<button class="row-btn" data-op="download" data-name="' + esc(it.name) + '">下载</button>');
      if (can('rename')) ops.push('<button class="row-btn" data-op="rename" data-name="' + esc(it.name) + '" data-dir="' + it.is_dir + '">重命名</button>');
      if (can('delete')) ops.push('<button class="row-btn del" data-op="delete" data-name="' + esc(it.name) + '">删除</button>');
      opsHtml = ops.join('');
    }
    return '<tr' + (r ? ' class="renaming"' : '') + '>' +
      '<td><input type="checkbox" class="row-check" data-name="' + esc(it.name) + '"></td>' +
      '<td>' + nameHtml + '</td>' +
      '<td class="col-size">' + esc(it.size_text) + '</td><td class="col-time">' + esc(it.mtime) + '</td>' +
      '<td class="col-ops">' + opsHtml + '</td></tr>';
  }).join('');
  $('fileBody').innerHTML = rows;
  const canDir = 'webkitdirectory' in document.createElement('input');
  const cta = can('upload')
    ? '<div class="empty-cta">' +
      '<button class="btn primary" data-op="upload">⬆ 上传文件</button>' +
      (canDir ? '<button class="btn" data-op="uploaddir">📂 上传文件夹</button>' : '') +
      '<button class="btn" data-op="mkdir">📁 新建文件夹</button></div>'
    : '';
  const empty = $('fileEmpty');
  empty.innerHTML = '<div style="font-size:26px;margin-bottom:6px">📂</div>' +
    '<div style="font-weight:600;color:var(--text-700);margin-bottom:2px">这里还空着</div>' +
    '<div class="sub">' + (can('upload')
      ? '上传文件，或新建文件夹开始共享（支持多选、文件夹；4MB 以上分块，断后重选同一文件续传）'
      : '你没有上传权限') + '</div>' + cta;
  empty.classList.toggle('hidden', state.items.length > 0);
  $('checkAll').checked = false;
  updateSelectedHint();
}
function updateSelectedHint() { $('selectedHint').textContent = '已选 ' + state.selected.size + ' 项'; }
$('fileBody').addEventListener('change', e => {
  if (!e.target.classList.contains('row-check')) return;
  if (e.target.checked) state.selected.add(e.target.dataset.name);
  else state.selected.delete(e.target.dataset.name);
  updateSelectedHint();
});
$('checkAll').addEventListener('change', e => {
  document.querySelectorAll('.row-check').forEach(c => { c.checked = e.target.checked; });
  state.selected = new Set(e.target.checked ? state.items.map(i => i.name) : []);
  updateSelectedHint();
});
$('fileBody').addEventListener('click', e => {
  const ren = e.target.closest('[data-rename]');
  if (ren) {
    renameActPending = false;
    if (ren.dataset.rename === 'ok') commitRename();
    else cancelRename();
    return;
  }
  if (state.renaming) return;   // 正在行内重命名：避免误触其它操作，失焦会先自动保存
  const btn = e.target.closest('[data-op]');
  const opener = e.target.closest('[data-open]');
  if (btn) {
    const name = btn.dataset.name;
    if (btn.dataset.op === 'download') doDownload([name]);
    if (btn.dataset.op === 'rename') startRename(name, btn.dataset.dir === 'true');
    if (btn.dataset.op === 'delete') doDelete([name]);
  } else if (opener) {
    const name = opener.dataset.open;
    if (opener.dataset.dir === 'true') loadFiles(state.path ? state.path + '/' + name : name);
    else doDownload([name]);
  }
});
/* 行内重命名：Enter 保存、Esc 取消、失去焦点即保存（同 Windows 资源管理器）；中文输入法回车不误提交 */
let renameActPending = false;
$('fileBody').addEventListener('pointerdown', e => {
  if (e.target.closest && e.target.closest('.rename-act')) {
    renameActPending = true;
    setTimeout(() => { renameActPending = false; }, 600);
  }
});
$('fileBody').addEventListener('keydown', e => {
  if (!e.target.classList.contains('rename-input')) return;
  if (e.isComposing || e.keyCode === 229) return;
  if (e.key === 'Enter') { e.preventDefault(); commitRename(); }
  else if (e.key === 'Escape') { e.preventDefault(); cancelRename(); }
});
$('fileBody').addEventListener('focusout', e => {
  if (!e.target.classList.contains('rename-input')) return;
  const r = state.renaming;
  if (!r || r.busy || renameActPending) return;
  const next = e.relatedTarget;
  if (next && next.closest && next.closest('.rename-act')) return;
  setTimeout(() => {
    if (state.renaming !== r || r.busy || renameActPending) return;
    const inp = $('renameInput');
    if (inp && document.activeElement === inp) return;
    commitRename();
  }, 0);
});
/* 空状态按钮直接复用工具栏行为，不新增上传逻辑 */
$('fileEmpty').addEventListener('click', e => {
  const b = e.target.closest('[data-op]');
  if (!b) return;
  if (b.dataset.op === 'upload') $('btnUpload').click();
  if (b.dataset.op === 'uploaddir') $('btnUploadDir').click();
  if (b.dataset.op === 'mkdir') $('btnMkdir').click();
});
function doDownload(names) {
  if (!names.length) return toast('请先选择文件');
  toast(names.length > 1 ? '正在打包，请稍候…' : '正在准备下载…');
  window.location.href = '/api/download?p=' + encodeURIComponent(state.path) +
    '&items=' + encodeURIComponent(JSON.stringify(names));
}
$('btnDownload').addEventListener('click', () => doDownload([...state.selected]));
$('btnUp').addEventListener('click', () => {
  const parts = state.path.split('/').filter(Boolean);
  loadFiles(parts.slice(0, -1).join('/'));
});
$('btnRefresh').addEventListener('click', () => loadFiles(state.path));
$('btnUpdateReload').addEventListener('click', () => loadFiles(state.path));

$('btnUpload').addEventListener('click', () => $('fileInput').click());
$('btnUploadDir').addEventListener('click', () => $('dirInput').click());
$('fileInput').addEventListener('change', e => uploadFiles([...e.target.files]));
$('dirInput').addEventListener('change', e => uploadFiles([...e.target.files]));
/* 拖拽上传：绑到整个页面，任何位置松手都能上传；不再受文件列表高度影响。
   document 级别拦截默认行为，防止浏览器把拖进来的 PDF/图片直接新窗口打开。 */
const dz = $('tableWrap');
let dragDepth = 0;
function clearDrag() { dragDepth = 0; dz.classList.remove('drag'); document.body.classList.remove('file-dragging'); }
function hasFiles(e) { return !!(e.dataTransfer && e.dataTransfer.types && [...e.dataTransfer.types].includes('Files')); }
document.addEventListener('dragenter', e => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  if (state.tab === 'files' && can('upload')) { dragDepth++; dz.classList.add('drag'); document.body.classList.add('file-dragging'); }
});
document.addEventListener('dragover', e => { if (hasFiles(e)) e.preventDefault(); });
document.addEventListener('dragleave', e => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  if (--dragDepth <= 0) clearDrag();
});
document.addEventListener('drop', e => {
  if (!hasFiles(e)) return;
  e.preventDefault(); clearDrag();
  if (state.tab !== 'files') return toast('请切到「文件共享」再拖入上传');
  if (!can('upload')) return toast('你没有上传权限');
  if (e.dataTransfer.files && e.dataTransfer.files.length) uploadFiles([...e.dataTransfer.files]);
});
/* 兜底：文件拖出浏览器窗口/松手在窗口外时，阻止浏览器打开文件 */
window.addEventListener('dragover', e => { if (hasFiles(e)) e.preventDefault(); });
window.addEventListener('drop', e => { if (hasFiles(e)) { e.preventDefault(); clearDrag(); } });

/* 文件夹上传：用浏览器给的 webkitRelativePath 保留目录结构 */
function relName(f) {
  return (f.webkitRelativePath || f.name || '').replace(/\\/g, '/');
}

/* 同名冲突三选一（FR-17），本次上传统一按同一策略 */
function askConflict(conflicts) {
  return new Promise(resolve => {
    const list = conflicts.slice(0, 6).map(n => '<span class="tag">' + esc(n) + '</span>').join('');
    const more = conflicts.length > 6 ? '<span class="tag">…共 ' + conflicts.length + ' 个</span>' : '';
    $('modalTitle').textContent = '发现同名文件';
    $('modalBody').innerHTML =
      '<p>当前目录已有以下同名文件：</p><div>' + list + more + '</div>' +
      '<div style="margin-top:12px">' +
      '<label class="check-line"><input type="radio" name="cfl" value="rename" checked> 保留两者（新文件自动改名 <code>名称_1.docx</code>）</label>' +
      '<label class="check-line"><input type="radio" name="cfl" value="overwrite"> 覆盖原文件（原文件被替换）</label>' +
      '<label class="check-line"><input type="radio" name="cfl" value="skip"> 跳过（不上传，保留原文件）</label>' +
      '</div>' +
      '<p class="sub">本次所有同名文件都按此方式处理。</p>';
    $('modalErr').textContent = '';
    $('modalCancel').classList.remove('hidden');
    $('modal').classList.remove('hidden');
    const done = v => { $('modal').classList.add('hidden'); resolve(v); };
    $('modalCancel').onclick = () => done(null);
    $('modal').onclick = e => { if (e.target === $('modal')) done(null); };
    $('modalOk').onclick = () => {
      const sel = document.querySelector('input[name="cfl"]:checked');
      done(sel ? sel.value : 'rename');
    };
  });
}

/* ---------------- 上传 ---------------- */
const CHUNK_THRESHOLD = 4 * 1024 * 1024;   // ≥4MB 走分块断点续传

async function headFingerprint(file) {
  // 局域网多为 http，crypto.subtle 不可用，回退用"大小+修改时间"作指纹
  try {
    if (window.crypto && crypto.subtle && crypto.subtle.digest) {
      const buf = await file.slice(0, Math.min(262144, file.size)).arrayBuffer();
      const hash = await crypto.subtle.digest('SHA-256', buf);
      return [...new Uint8Array(hash)].slice(0, 16).map(b => b.toString(16).padStart(2, '0')).join('');
    }
  } catch (e) { /* 忽略，走回退 */ }
  return file.size + '-' + (file.lastModified || 0);
}

function setProgress(pct, label) {
  $('progressWrap').classList.remove('hidden');
  $('progressBar').style.width = Math.max(0, Math.min(100, pct)) + '%';
  const lb = $('progressLabel');
  if (lb) { lb.textContent = label || ''; lb.classList.toggle('hidden', !label); }
}

async function sendChunk(uid, index, blob) {
  let lastErr;
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const res = await fetch('/api/upload/chunk?uid=' + uid + '&i=' + index, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/octet-stream' }, body: blob
      });
      let d;
      try { d = await res.json(); } catch (e) { d = { ok: false, error: '服务器响应异常' }; }
      if (!res.ok || d.ok === false) throw new Error(d.error || ('分块上传失败 ' + res.status));
      return d;
    } catch (e) {
      lastErr = e;
      await new Promise(r => setTimeout(r, 500 * (attempt + 1)));
    }
  }
  throw lastErr;
}

async function chunkedUpload(file, name, policy, tag) {
  const init = await api('/api/upload/init', {
    method: 'POST',
    json: { p: state.path, name, size: file.size, mtime: Math.round(file.lastModified || 0),
            fingerprint: await headFingerprint(file) }
  });
  const total = init.total, size = init.chunk_size;
  const done = new Set(init.received || []);
  const resumed = done.size;
  for (let i = 0; i < total; i++) {
    const pct = Math.round(i / total * 100);
    setProgress(pct, tag + ' · ' + (i + 1) + '/' + total + ' 块' + (resumed ? '（续传，已跳过 ' + resumed + ' 块）' : ''));
    if (done.has(i)) continue;
    const start = i * size;
    await sendChunk(init.upload_id, i, file.slice(start, Math.min(file.size, start + size)));
  }
  setProgress(100, tag + ' · 正在合并…');
  return api('/api/upload/finish', { method: 'POST', json: { uid: init.upload_id, conflict: policy } });
}

function multipartUpload(files, policy, tag) {
  return new Promise((resolve, reject) => {
    const fd = new FormData();
    files.forEach(f => fd.append('files', f, relName(f)));
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/upload?p=' + encodeURIComponent(state.path) + '&conflict=' + encodeURIComponent(policy));
    xhr.upload.onprogress = e => {
      if (e.lengthComputable) setProgress(e.loaded / e.total * 100, tag + ' · ' + Math.round(e.loaded / e.total * 100) + '%');
    };
    xhr.onload = () => {
      try {
        const d = JSON.parse(xhr.responseText);
        if (!d.ok) throw new Error(d.error);
        resolve(d);
      } catch (e) { reject(e); }
    };
    xhr.onerror = () => reject(new Error('网络中断'));
    xhr.send(fd);
  });
}

async function uploadFiles(files, policy) {
  if (!files.length) return;
  if (!policy) {
    let conflicts = [];
    try {
      const names = files.map(relName);
      const chk = await api('/api/upload/check', { method: 'POST', json: { p: state.path, names } });
      conflicts = chk.conflicts || [];
    } catch (e) { return toast(e.message); }
    if (conflicts.length) {
      policy = await askConflict(conflicts);
      if (!policy) return;            // 用户取消
    } else {
      policy = 'rename';
    }
  }
  const small = files.filter(f => f.size < CHUNK_THRESHOLD);
  const big = files.filter(f => f.size >= CHUNK_THRESHOLD);
  const saved = [], skipped = [];
  try {
    if (small.length) {
      const d = await multipartUpload(small, policy, '上传 ' + small.length + ' 个小文件');
      saved.push(...(d.saved || [])); skipped.push(...(d.skipped || []));
    }
    let n = 0;
    for (const f of big) {
      n++;
      const d = await chunkedUpload(f, relName(f), policy, '大文件 ' + n + '/' + big.length + '：' + relName(f));
      saved.push(...(d.saved || [])); skipped.push(...(d.skipped || []));
    }
    setProgress(100, '完成');
    setTimeout(() => {
      $('progressWrap').classList.add('hidden');
      $('progressLabel').classList.add('hidden');
    }, 700);
  } catch (e) {
    $('progressWrap').classList.add('hidden');
    $('progressLabel').classList.add('hidden');
    $('fileInput').value = '';
    $('dirInput').value = '';
    toast('上传中断：' + e.message + (big.length ? '（重选同一文件可从断点续传）' : ''));
    loadFiles(state.path);
    return;
  }
  $('fileInput').value = '';
  $('dirInput').value = '';
  toast(skipped.length ? ('已上传 ' + saved.length + ' 项，跳过 ' + skipped.length + ' 项')
                       : ('上传成功：' + (saved.join('、') || '0 项')));
  loadFiles(state.path);
}

/* ---------------- 弹窗 ---------------- */
function showModal(title, bodyHtml, onOk, hideCancel = false) {
  $('modalTitle').textContent = title;
  $('modalBody').innerHTML = bodyHtml;
  $('modalErr').textContent = '';
  $('modalCancel').classList.toggle('hidden', hideCancel);
  $('modal').classList.remove('hidden');
  const close = () => $('modal').classList.add('hidden');
  $('modalCancel').onclick = close;
  $('modal').onclick = e => { if (e.target === $('modal')) close(); };
  $('modalOk').onclick = async () => {
    try { await onOk(); close(); }
    catch (e) { $('modalErr').textContent = e.message; }
  };
}
$('btnMkdir').addEventListener('click', () => showModal('新建文件夹',
  '<label>文件夹名称</label><input class="input" id="mName" autofocus>', async () => {
    const name = $('mName').value.trim();
    if (!name) throw new Error('请输入名称');
    await api('/api/mkdir', { method: 'POST', json: { p: state.path, name } });
    toast('已创建文件夹'); loadFiles(state.path);
  }));
/* 行内重命名辅助：后缀不进入输入框，重命名不能改后缀 */
function splitNameExt(name) {
  const i = name.lastIndexOf('.');
  if (i <= 0 || i === name.length - 1) return { base: name, ext: '' };
  return { base: name.slice(0, i), ext: name.slice(i) };
}
function startRename(name, isDir) {
  const sp = isDir ? { base: name, ext: '' } : splitNameExt(name);
  state.renaming = { name, isDir, base: sp.base, ext: sp.ext, busy: false };
  renderFiles();
  const inp = $('renameInput');
  if (inp) { inp.focus(); inp.select(); }
}
function cancelRename() {
  if (!state.renaming) return;
  state.renaming = null;
  renderFiles();
}
async function commitRename() {
  const r = state.renaming;
  if (!r || r.busy) return;
  const inp = $('renameInput');
  if (!inp) { state.renaming = null; renderFiles(); return; }
  let base = inp.value.trim();
  if (!base) { toast('请输入新名称'); inp.focus(); return; }
  // 用户若把完整文件名（含后缀）粘进来，避免变成「新名.txt.txt」
  if (r.ext && base.length > r.ext.length && base.toLowerCase().endsWith(r.ext.toLowerCase())) {
    base = base.slice(0, -r.ext.length).trim();
  }
  if (!base) { toast('请输入新名称'); inp.focus(); return; }
  const to = base + r.ext;
  if (to === r.name) { cancelRename(); return; }   // 没有改动，直接退出
  r.busy = true;
  try {
    await api('/api/rename', { method: 'POST', json: { p: state.path, from: r.name, to } });
    if (state.renaming === r) state.renaming = null;
    toast('重命名成功');
    loadFiles(state.path);
  } catch (e) {
    r.busy = false;
    if (state.renaming !== r) return;
    toast(e.message, 3200);
    const now = $('renameInput');
    if (now) now.focus();
  }
}
function delFailTags(list) {
  return list.map(f => '<span class="tag">' + esc(f.name) + '：' + esc(f.reason) + '</span>').join('');
}
async function forceDelete(names) {
  let d;
  try {
    d = await api('/api/delete', { method: 'POST', json: { p: state.path, items: names, force: true } });
  } catch (e) { toast(e.message, 3600); return; }
  loadFiles(state.path);
  const done = (d.permanent || []).length;
  if (d.failed && d.failed.length) {
    const html = '<p>以下 ' + d.failed.length + ' 项未能永久删除：</p><div>' + delFailTags(d.failed) + '</div>' +
      (done ? '<p class="sub">其余 ' + done + ' 项已永久删除。</p>' : '');
    setTimeout(() => showModal('永久删除失败', html, async () => {}, true), 80);
  } else {
    toast('已永久删除 ' + done + ' 个项目');
  }
}
async function doDelete(names) {
  if (!names.length) return toast('请先选择要删除的项目');
  let detail = [];
  try {
    const d = await api('/api/delete', { method: 'POST', json: { p: state.path, items: names, dry_run: true } });
    detail = d.items || [];
  } catch (e) { return toast(e.message); }
  const totalFiles = detail.reduce((s, x) => s + (x.files || 0), 0);
  const rows = detail.map(x => {
    if (x.missing) return '<li>「' + esc(x.name) + '」<span class="sub">（已不存在）</span></li>';
    if (x.is_dir) return '<li>文件夹「' + esc(x.name) + '」<span class="sub">含 ' + x.files + ' 个文件、' + x.dirs + ' 个子文件夹</span></li>';
    return '<li>文件「' + esc(x.name) + '」</li>';
  }).join('');
  showModal('确认删除本机文件？',
    '<p>将删除 <b>' + detail.length + '</b> 个项目，共 <b>' + totalFiles + '</b> 个文件。你电脑的本地文件将移入回收站。</p>' +
    '<ul style="margin:8px 0 0 18px;padding:0;line-height:1.9">' + rows + '</ul>', async () => {
      const d = await api('/api/delete', { method: 'POST', json: { p: state.path, items: names } });
      loadFiles(state.path);
      const failed = d.failed || [];
      const forceable = failed.filter(f => f.can_force);
      const hardFail = failed.filter(f => !f.can_force);
      const doneCount = (d.deleted || []).length;
      if (forceable.length) {
        // 无法进回收站（容量/回收站关闭/非固定盘等）：说明原因，由用户二次确认后才永久删除
        const html = '<p>以下 ' + forceable.length + ' 项无法移入回收站：</p><div>' + delFailTags(forceable) + '</div>' +
          (hardFail.length ? '<p class="sub">另有 ' + hardFail.length + ' 项未能删除：</p><div>' + delFailTags(hardFail) + '</div>' : '') +
          (doneCount ? '<p class="sub">其余 ' + doneCount + ' 项已移入回收站。</p>' : '') +
          '<p>仍要永久删除这 ' + forceable.length + ' 项吗？<b>永久删除后无法恢复。</b></p>';
        setTimeout(() => showModal('无法移入回收站，仍要删除？', html,
          async () => { await forceDelete(forceable.map(f => f.name)); }), 80);
      } else if (hardFail.length) {
        const html = '<p>以下 ' + hardFail.length + ' 项未能删除：</p><div>' + delFailTags(hardFail) + '</div>' +
          (doneCount ? '<p class="sub">其余 ' + doneCount + ' 项已移入回收站。</p>' : '');
        setTimeout(() => showModal('部分项目删除失败', html, async () => {}, true), 80);
      } else {
        toast('已移入回收站 ' + doneCount + ' 个项目');
      }
    });
}
$('btnDelete').addEventListener('click', () => doDelete([...state.selected]));

/* ---------------- 用户管理 ---------------- */
async function loadUsers() {
  try {
    const d = await api('/api/users');
    state.users = d.items;
    renderUsers();
  } catch (e) { toast(e.message); }
}
function renderUsers() {
  $('userBody').innerHTML = state.users.map(u => {
    const tags = [
      u.perm_read ? '读取' : null, u.perm_upload ? '上传' : null,
      u.perm_rename ? '重命名' : null, u.perm_delete ? '删除' : null
    ].filter(Boolean).map(t => '<span class="tag muted">' + t + '</span>').join('');
    return '<tr><td><b>' + esc(u.username) + '</b></td><td>' + (tags || '<span class="tag">无权限</span>') + '</td>' +
      '<td>' + (u.is_admin ? '<span class="tag on">管理员</span>' : '<span class="tag muted">普通用户</span>') + '</td>' +
      '<td>' + (u.disabled ? '<span class="tag">已停用</span>' : '<span class="tag on">正常</span>') + '</td>' +
      '<td class="col-ops"><button class="row-btn" data-edit="' + u.id + '">编辑</button>' +
      (u.is_admin
        ? '<span class="tag muted" title="管理员账号不可删除">不可删除</span>'
        : '<button class="row-btn del" data-del="' + u.id + '">删除</button>') +
      '</td></tr>';
  }).join('');
  renderScriptLong();     // 账号变了，用户管理页的"发给谁"下拉跟着变
}

/* ---------------- 接入：长期账号 + 临时访客 分层 ---------------- */

function _scriptLinks(ip, q) {
  // 同一个局域网地址下，生成 Windows 与 Linux 两个下载入口
  return '<a href="/api/client-setup/windows?ip=' + encodeURIComponent(ip) + q + '" download>' +
    '<b>Windows 入口文件</b><small>' + esc(ip) + ' · Win10/11 通用，双击进共享文件夹</small></a>' +
    '<a href="/api/client-setup/linux?ip=' + encodeURIComponent(ip) + q + '" download>' +
    '<b>Linux系统入口文件</b><small>' + esc(ip) + ' · 下载 .desktop 图标，双击在浏览器打开共享</small></a>';
}

function renderScriptLong() {
  const area = $('scriptLongArea');
  if (!area) return;
  const list = (state.users || []).filter(u => !u.is_admin && !u.disabled);
  const ips = state.lanIps || [];

  // 没有普通账号：引导用顶部按钮建号，不重复放建号入口
  if (!list.length) {
    area.innerHTML =
      '<div class="empty-hint">还没有同事账号。点右上角「<b>＋ 新建用户</b>」建一个（每人一个，密码自设）；' +
      '建好后在这里选人，下载入口文件发给他。</div>';
    $('scriptLongHint').innerHTML = '先建一个同事账号，才能生成入口文件。';
    const th = $('scriptTrustHint');
    if (th) th.innerHTML = '';
    return;
  }

  // 有账号：下拉选人 + 下载
  const prev = $('scriptLongUser') ? $('scriptLongUser').value : '';
  area.innerHTML =
    '<div class="acc-row"><label for="scriptLongUser">给同事哪个账号</label>' +
    '<select id="scriptLongUser" class="input">' +
    list.map(u => '<option value="' + u.id + '">' + esc(u.username) + '</option>').join('') +
    '</select></div>' +
    '<div id="clientScripts" class="script-grid">' +
    (ips.length ? ips.map(ip => _scriptLinks(ip, '&uid=' + encodeURIComponent(prev || list[0].id))).join('') : '<p class="sub">（未检测到局域网地址，请检查网络）</p>') +
    '</div>';
  const th = $('scriptTrustHint');
  if (th) th.innerHTML = 'Linux 同事首次双击 .desktop 若弹「是否信任此应用」，点一次「是 / 信任并启动」，之后双击会在浏览器里打开共享文件夹。';
  const sel = $('scriptLongUser');
  if (sel) {
    if (prev && list.some(u => String(u.id) === prev)) sel.value = prev;
    sel.addEventListener('change', () => {
      const uid = sel.value;
      $('clientScripts').innerHTML = ips.length
        ? ips.map(ip => _scriptLinks(ip, '&uid=' + encodeURIComponent(uid))).join('')
        : '<p class="sub">（未检测到局域网地址，请检查网络）</p>';
      renderScriptLongHint(uid);
    });
    renderScriptLongHint(sel.value);
  }
}

function renderScriptLongHint(uid) {
  const u = (state.users || []).find(x => String(x.id) === uid);
  $('scriptLongHint').innerHTML = '会给账号「<b>' + esc(u ? u.username : '') + '</b>」生成入口文件：' +
    'Windows 同事双击进共享文件夹，Linux 同事双击在浏览器打开共享，都<b>不用输账号密码</b>，权限按这个账号的设置走。';
}

function renderScriptTemp() {
  const area = $('clientScriptsTemp');
  if (!area) return;
  const ips = state.lanIps || [];
  area.innerHTML = ips.length
    ? ips.map(ip => _scriptLinks(ip, '')).join('')
    : '<p class="sub">（未检测到局域网地址，请检查网络）</p>';
}
$('userBody').addEventListener('click', e => {
  const edit = e.target.closest('[data-edit]');
  const del = e.target.closest('[data-del]');
  if (edit) openUserModal(state.users.find(u => u.id === +edit.dataset.edit));
  if (del) {
    const u = state.users.find(x => x.id === +del.dataset.del);
    showModal('删除用户', '<p>确定删除用户「' + esc(u.username) + '」吗？</p>', async () => {
      await api('/api/users', { method: 'POST', json: { action: 'delete', id: u.id } });
      toast('已删除'); loadUsers();
    });
  }
});
function permBox(id, label, checked) {
  return '<label class="check-line"><input type="checkbox" id="' + id + '"' + (checked ? ' checked' : '') + '> ' + label + '</label>';
}
function openUserModal(u) {
  const isNew = !u;
  // 新建：不提供「管理员」选项，普通同事一律建为普通账号（管理员会拿到整个共享控制权，风险高）
  // 编辑：才允许「提为管理员」，且带安全提示
  const adminBox = isNew
    ? ''
    : permBox('uAdmin', '管理员', !!u.is_admin) +
      '<p class="sub" style="grid-column:1/-1;margin:4px 0 0">管理员可改配置、管账号、删任意文件——只给真正可信的人。</p>';
  // 停用账号：新建时没有意义（新账号必然是启用态），只在编辑时提供
  const disabledBox = isNew ? '' : permBox('uDisabled', '停用账号', !!u.disabled);
  const body = '<label>用户名</label><input class="input" id="uName" value="' + esc(u ? u.username : '') + '"' + (isNew ? '' : ' disabled') + '>' +
    '<label>' + (isNew ? '密码（至少 6 位）' : '新密码（留空不改）') + '</label><input class="input" id="uPass" type="password">' +
    '<div style="display:grid;grid-template-columns:1fr 1fr;gap:2px 12px;margin-top:10px">' +
    permBox('uRead', '读取', isNew ? true : u.perm_read) + permBox('uUpload', '上传', isNew ? true : u.perm_upload) +
    permBox('uRename', '重命名', !isNew && u.perm_rename) + permBox('uDelete', '删除', !isNew && u.perm_delete) +
    adminBox + disabledBox + '</div>';
  showModal(isNew ? '新建用户' : '编辑用户 · ' + u.username, body, async () => {
    const is_admin = isNew ? false : $('uAdmin').checked;
    // 提为管理员：二次确认（管理员可控制整个共享，风险高）
    if (!isNew && u && !u.is_admin && is_admin) {
      if (!confirm('把「' + u.username + '」提为管理员？\n\n管理员可改配置、管账号、删任意文件，请确认对方确实可信。')) {
        return;
      }
    }
    const payload = {
      action: isNew ? 'create' : 'update', id: isNew ? 0 : u.id,
      username: $('uName').value.trim(), password: $('uPass').value,
      perm_read: $('uRead').checked, perm_upload: $('uUpload').checked,
      perm_rename: $('uRename').checked, perm_delete: $('uDelete').checked,
      is_admin: is_admin, disabled: isNew ? false : $('uDisabled').checked
    };
    await api('/api/users', { method: 'POST', json: payload });
    toast(isNew ? '用户已创建' : '用户已更新');
    await loadUsers();
    // 新建后自动选中刚建的账号，方便直接下载入口文件（脚本区在用户管理页，loadUsers 已刷新）
    if (isNew) {
      const list = (state.users || []).filter(x => !x.is_admin && !x.disabled);
      const created = list[list.length - 1];
      const sel = $('scriptLongUser');
      if (created && sel) {
        sel.value = String(created.id);
        sel.dispatchEvent(new Event('change'));
      }
    }
  });
}
$('btnAddUser').addEventListener('click', () => openUserModal(null));

/* ---------------- 批量建号 ---------------- */
$('btnAddBatch').addEventListener('click', () => {
  const body = '<label>用户名（每行一个，或用逗号分隔）</label>' +
    '<textarea class="input" id="bNames" rows="6" style="resize:vertical" placeholder="张三&#10;李四&#10;王五"></textarea>' +
    '<label>统一密码（至少 6 位，所有人相同）</label><input class="input" id="bPass" type="password">' +
    '<div style="display:grid;grid-template-columns:1fr 1fr;gap:2px 12px;margin-top:10px">' +
    permBox('bRead', '读取', true) + permBox('bUpload', '上传', true) +
    permBox('bRename', '重命名', false) + permBox('bDelete', '删除', false) + '</div>' +
    '<p class="sub" style="margin-top:8px">批量创建的都是<b>普通用户</b>（非管理员）。</p>';
  showModal('批量建号', body, async () => {
    const names = $('bNames').value.trim();
    const password = $('bPass').value;
    if (!names || !password) { toast('请填写用户名和密码'); return; }
    const r = await api('/api/users', { method: 'POST', json: {
      action: 'create_batch', names, password,
      perm_read: $('bRead').checked, perm_upload: $('bUpload').checked,
      perm_rename: $('bRename').checked, perm_delete: $('bDelete').checked
    }});
    const skipped = (r.skipped && r.skipped.length) ? '，跳过已存在 ' + r.skipped.length + ' 个' : '';
    toast('已创建 ' + r.created.length + ' 个账号' + skipped); loadUsers();
  });
});

/* ---------------- 访问日志 ---------------- */
async function loadLogs() {
  try {
    const d = await api('/api/logs?limit=' + state.logLimit + '&offset=' + state.logOffset +
      '&q=' + encodeURIComponent($('logSearch').value.trim()));
    state.logTotal = d.total;
    $('logBody').innerHTML = d.items.map(r =>
      '<tr><td class="col-time">' + esc(r.ts) + '</td><td>' + esc(r.username) + '</td><td>' + esc(r.ip) + '</td>' +
      '<td>' + esc(r.action) + '</td><td>' + esc(r.path) + (r.detail ? '<br><span class="tag">' + esc(r.detail) + '</span>' : '') + '</td>' +
      '<td class="' + (r.status < 400 ? 'status-ok' : 'status-bad') + '">' + r.status + '</td></tr>').join('') ||
      '<tr><td colspan="6" class="empty">暂无日志</td></tr>';
    $('logTotal').textContent = '共 ' + d.total + ' 条记录';
    const pages = Math.max(1, Math.ceil(d.total / state.logLimit));
    const cur = Math.floor(state.logOffset / state.logLimit) + 1;
    $('logPage').textContent = cur + ' / ' + pages;
    $('logPrev').disabled = state.logOffset <= 0;
    $('logNext').disabled = state.logOffset + state.logLimit >= d.total;
  } catch (e) { toast(e.message); }
}
$('btnLogRefresh').addEventListener('click', () => loadLogs());
$('logSearch').addEventListener('keydown', e => { if (e.key === 'Enter') { state.logOffset = 0; loadLogs(); } });
$('logPrev').addEventListener('click', () => { state.logOffset = Math.max(0, state.logOffset - state.logLimit); loadLogs(); });
$('logNext').addEventListener('click', () => { state.logOffset += state.logLimit; loadLogs(); });
$('btnLogClear').addEventListener('click', () => showModal('清空日志', '<p>确定清空全部访问日志吗？</p>', async () => {
  await api('/api/logs/clear', { method: 'POST' });
  state.logOffset = 0; toast('日志已清空'); loadLogs();
}));

/* ---------------- 设置 ---------------- */
async function loadConfig() {
  try {
    const d = await api('/api/config');
    state.config = d.config;
    renderRootBadge();
    $('cfgTitle').value = d.config.title || '';
    $('cfgShareDir').value = d.config.share_dir || '';
    $('cfgShareHint').textContent = '当前生效：' + (d.config.share_dir || '');
    $('cfgLocalLogin').checked = d.config.local_login !== false;
    $('cfgRetention').value = d.config.log_retention;
    const lanList = (d.lan_ips || []).map(ip => 'http://' + ip + ':' + d.port);
    $('localUrls').innerHTML = '<code>' + esc(location.origin) + '</code>';
    $('lanUrls').innerHTML = lanList.length
      ? lanList.map(u => '<code>' + esc(u) + '</code>').join('')
      : '<code>（未检测到局域网地址，请检查网络）</code>';
    $('lanUnc').innerHTML = lanList.length
      ? lanList.map(u => '<code>' + esc(u) + '</code>').join('')
      : '<code>（未检测到局域网地址）</code>';
    state.lanIps = d.lan_ips || [];
    state.port = d.port || location.port;
    renderScriptLong();     // 地址就绪后，用户管理页的入口文件区跟着刷新
    renderScriptTemp();     // 设置页只渲染临时访客链接
    drawSettingsQr();
  } catch (e) { toast(e.message); }
  loadAutostart();
  loadContextMenu();
  loadFirewall();
  renderPw();
}

/* 设置页常驻二维码：换网络后地址变了，这里跟着重画 */
function drawSettingsQr() {
  QRMini.draw($('settingsQr'), lanUrl(), 170);
}

/* ---------------- 防火墙 ---------------- */
function renderFw(d) {
  const on = !!(d && (d.present !== undefined ? d.present : (d.state && d.state.ok)));
  const fuzzy = d && d.exact === false;
  const st = $('fwState'), hint = $('fwHint');
  if (!st) return;
  st.textContent = on
    ? (fuzzy ? '已放行 · 本次无法复核规则' : '已放行 · 手机和同事可以连')
    : '尚未放行 · 手机和同事连不上';
  st.className = 'auto-state' + (on ? ' on' : '');
  hint.textContent = on
    ? '规则名「轻享 LanShare」，按程序放行；删程序前可以点「移除规则」清掉，不留系统痕迹。'
    : '点「放行」会弹一次 Windows 管理员授权（只需这一次）。取消了也不影响本机使用，可随时再点。';
}
async function loadFirewall() {
  try {
    const d = await api('/api/firewall');
    state.fw = d;
    renderFw(d);
  } catch (e) {
    $('fwState').textContent = '状态检测失败';
  }
}
$('btnFwApply').addEventListener('click', async () => {
  const btn = $('btnFwApply'), label = btn.textContent;
  btn.disabled = true; btn.textContent = '等待授权…';
  $('welcomeFwHint').textContent = '请在电脑上弹出的管理员授权窗口点「是」。';
  try {
    const d = await api('/api/firewall', { method: 'POST', json: { action: 'apply' } });
    renderFw(d);
    $('welcomeFwHint').textContent = d.applied
      ? '防火墙已放行，手机可以连接了。'
      : '没有生效：可能取消了管理员授权，或安全软件拦截了。可再点一次。';
    toast(d.applied ? '已放行：现在手机能连了' : '未生效，可再试一次');
  } catch (e) { toast(e.message); }
  finally { btn.disabled = false; btn.textContent = label; }
});
$('btnFwRemove').addEventListener('click', () => showModal('移除防火墙规则',
  '<p>移除后手机和同事将无法访问，本机仍可正常使用。</p>' +
  '<p class="sub">这是本产品在系统里留下的唯一痕迹；如果不打算删程序，可以保留。</p>', async () => {
    const d = await api('/api/firewall', { method: 'POST', json: { action: 'remove' } });
    renderFw({ present: false });
    if (d.removed && state.net) {
      state.net.firewall = { ok: false };
      renderWelcomeFwHint(state.net);
    }
    toast(d.removed ? '规则已移除' : '没能移除（可能取消了授权）');
  }));

/* ---------------- 密码 ---------------- */
function renderPw() {
  const pw = (state.net && state.net.initial_password) || '';
  const st = $('pwState');
  if (!st) return;
  st.className = 'auto-state on';
  st.textContent = pw ? '当前还是初始密码' : '已修改登录密码';
  $('pwHint').innerHTML = pw
    ? '初始密码：<code>' + esc(pw) + '</code>（也写在 data\\初始密码.txt）。忘了就点右边重置，不需要旧密码。'
    : '忘了密码就点右边重置——本机操作不需要旧密码。';
  renderMiniStatus();
}
$('btnResetPw').addEventListener('click', () => showModal('重置管理员密码',
  '<p>会给 <b>admin</b> 生成一个新的 8 位密码，管理端旧密码立刻失效。</p>' +
  '<p class="sub"><b>同事账号（甲乙丙等）不受影响</b>，仍用各自的原密码；但所有人的登录状态会被清空，需要重新登录一次。本机打开管理页不需要密码。</p>',
  async () => {
    const d = await api('/api/password/reset', { method: 'POST', json: {} });
    state.net = Object.assign({}, state.net, { initial_password: d.password });
    renderPw();
    setTimeout(() => showModal('新密码',
      '<p>新的访问密码：</p><code class="path-box">' + esc(d.password) + '</code>' +
      '<p class="sub">已写入 data\\初始密码.txt。之前发给别人的「临时访客」入口文件不受影响，仍可继续使用，24 小时后会自动失效。</p>',
      async () => {}, true), 120);
  }));

/* ---------------- 共享目录：预览 → 确认 → 生效 ---------------- */
function shareConfirmHtml(d) {
  const items = [];
  items.push('<li><b>' + d.accounts + '</b> 个启用中的账号将看到这个目录里的内容</li>');
  items.push('<li>目标目录现有 <b>' + d.files + '</b> 个文件' +
    (d.truncated ? '（只统计前 5000 个）' : '') + '</li>');
  if (!d.exists) items.push('<li>该目录还不存在，确认后会自动创建</li>');
  items.push('<li>原来的目录将不再共享；同事已映射的盘会直接变成新目录，不用重连</li>');
  return '<p>共享目录将从</p><code class="path-box">' + esc(d.current) + '</code>' +
    '<p>换成</p><code class="path-box">' + esc(d.path) + '</code>' +
    '<ul class="steps">' + items.join('') + '</ul>' +
    (d.path === d.current ? '<p class="sub">当前已经是这个目录，确认不会产生变化。</p>' : '') +
    '<p class="sub warn-text">确认前想一下：这个目录里有没有不该给同事看的文件。各账号的读写权限不变。</p>';
}

async function fetchSharePreview(path) {
  const d = await api('/api/share-preview?p=' + encodeURIComponent(path));
  if (d.writable === false) throw new Error('该目录不可写，请换一个位置（可能受系统保护或为只读）');
  return d;
}

async function confirmSwitchShare(path, onApply) {
  try {
    const d = await fetchSharePreview(path);
    showModal('把共享目录换成这个？', shareConfirmHtml(d), onApply);
  } catch (e) { toast(e.message); }
}

/* 本机投递的共享请求（右键 / 拖文件夹到程序）：由管理员在这里确认 */
async function maybeHandleShareIntent() {
  const id = new URLSearchParams(location.search).get('share');
  if (!id) return;
  window.history.replaceState(null, '', location.pathname);
  if (!state.user || !state.user.is_admin) {
    toast('这个共享请求需要管理员账号确认');
    return;
  }
  try {
    const d = await api('/api/share-intent?id=' + encodeURIComponent(id));
    showModal('有人请求共享这个文件夹', shareConfirmHtml(d), async () => {
      const r = await api('/api/share-intent/apply', { method: 'POST', json: { id } });
      toast('共享目录已切换：' + r.share_dir);
      await loadConfig();
      loadFiles('');
    });
  } catch (e) { toast(e.message); }
}

/* ---------------- 右键菜单（可选） ---------------- */
async function loadContextMenu() {
  try {
    const d = await api('/api/context-menu');
    if (!d.supported) {
      $('cmState').textContent = '当前系统不支持（仅 Windows）';
      $('btnCtxMenu').classList.add('hidden');
      return;
    }
    state.cmInstalled = !!d.installed;
    renderContextMenu();
  } catch (e) {
    $('cmState').textContent = '状态检测失败';
  }
}

function renderContextMenu() {
  const on = !!state.cmInstalled;
  const st = $('cmState'), btn = $('btnCtxMenu');
  st.textContent = on ? '已安装 · 右键文件夹即可共享' : '当前未安装';
  st.className = 'auto-state' + (on ? ' on' : '');
  btn.className = 'btn' + (on ? '' : ' primary');
  btn.textContent = on ? '移除右键菜单' : '安装右键菜单';
  $('cmHint').innerHTML = on
    ? '只写当前用户注册表（HKCU），不需要管理员权限，移除后不留痕。' +
      'Windows 11 的右键菜单在「显示更多选项」里，或按 <kbd>Shift</kbd>+<kbd>F10</kbd>。'
    : '安装后不改系统设置、不装驱动、不写系统目录，随时可一键移除。';
}

$('btnCtxMenu').addEventListener('click', async () => {
  const on = !!state.cmInstalled;
  const btn = $('btnCtxMenu');
  btn.disabled = true;
  btn.textContent = on ? '正在移除…' : '正在安装…';
  try {
    const d = await api('/api/context-menu', { method: 'POST', json: { enable: !on } });
    state.cmInstalled = !!d.installed;
    renderContextMenu();
    toast(d.installed ? '右键菜单已安装：去资源管理器右键任意文件夹试试' : '右键菜单已移除');
  } catch (e) {
    renderContextMenu();
    toast(e.message);
  } finally {
    btn.disabled = false;
  }
});

$('btnPickDir').addEventListener('click', async () => {
  const btn = $('btnPickDir');
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = '选择中…';
  toast('选择窗口已在电脑上打开；若被浏览器挡住，按 Alt+Tab 或先退出全屏（F11）', 6000);
  try {
    const d = await api('/api/pick-dir', { method: 'POST' });
    if (d.path) { $('cfgShareDir').value = d.path; toast('已选择：' + d.path); }
    else toast('已取消选择');
  } catch (e) { toast(e.message, 5000); }
  finally { btn.disabled = false; btn.textContent = label; }
});

/* ---------------- 开机自启 ---------------- */
async function loadAutostart() {
  try {
    const d = await api('/api/autostart');
    if (!d.supported) {
      $('autoState').textContent = '当前系统不支持（仅 Windows）';
      $('btnAuto').classList.add('hidden');
      return;
    }
    state.autostart = d;
    renderAutostart(!!d.enabled);
  } catch (e) {
    $('autoState').textContent = '状态检测失败';
  }
}

function renderAutostart(on) {
  const st = $('autoState'), btn = $('btnAuto');
  st.textContent = on ? '已开启 · 登录 Windows 后自动启动' : '当前未开启';
  st.className = 'auto-state' + (on ? ' on' : '');
  btn.className = 'btn' + (on ? '' : ' primary');
  btn.textContent = on ? '关闭开机自启' : '开启开机自启';
  $('autoHint').innerHTML = on
    ? '自启快捷方式存在当前用户「启动」文件夹，不改系统设置；不需要时点右侧按钮关闭。'
    : '开启后登录 Windows 自动共享，<b>不弹窗口、不弹浏览器</b>。';
}

$('btnAuto').addEventListener('click', async () => {
  const on = !!(state.autostart && state.autostart.enabled);
  const btn = $('btnAuto');
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = on ? '正在关闭…' : '正在开启…';
  try {
    const d = await api('/api/autostart', { method: 'POST', json: { enable: !on } });
    state.autostart = d;
    renderAutostart(!!d.enabled);
    toast(d.enabled ? '已开启：下次登录 Windows 会自动启动' : '已关闭开机自启');
  } catch (e) {
    btn.textContent = label;
    toast(e.message);
  } finally {
    btn.disabled = false;
  }
});
async function saveCfg(payload) {
  const d = await api('/api/config', { method: 'POST', json: payload });
  state.title = payload.title || state.title;
  $('siteTitle').textContent = state.title;
  $('cfgShareHint').textContent = '当前生效：' + (d.share_dir || '');
  toast('设置已保存');
  await loadConfig();
  loadFiles(state.path);
}

$('btnSaveCfg').addEventListener('click', async () => {
  const payload = {
    title: $('cfgTitle').value.trim(),
    local_login: $('cfgLocalLogin').checked,
    log_retention: +$('cfgRetention').value
  };
  const dir = $('cfgShareDir').value.trim();
  const cur = (state.config && state.config.share_dir) || '';
  if (!dir || dir === cur) {
    if (dir) payload.share_dir = dir;
    try { await saveCfg(payload); } catch (e) { toast(e.message); }
    return;
  }
  // 换了目录：先给影响面，确认后才写
  try {
    const d = await fetchSharePreview(dir);
    payload.share_dir = d.path;
    showModal('把共享目录换成这个？', shareConfirmHtml(d), () => saveCfg(payload));
  } catch (e) { toast(e.message); }
});
$('btnChangePass').addEventListener('click', async () => {
  const pass = $('newAdminPass').value;
  const confirm = $('newAdminPass2').value;
  if (!pass || !confirm) return toast('请填写两次新密码');
  if (pass.length < 6) return toast('密码至少 6 位');
  if (pass !== confirm) return toast('两次新密码不一致，请重新输入');
  const me = state.users.find(u => u.id === state.user.id) || state.user;
  try {
    await api('/api/users', { method: 'POST', json: {
      action: 'update', id: me.id, password: pass, perm_read: me.perm_read, perm_upload: me.perm_upload,
      perm_rename: me.perm_rename, perm_delete: me.perm_delete, is_admin: me.is_admin, disabled: false
    } });
    $('newAdminPass').value = '';
    $('newAdminPass2').value = '';
    state.net.initial_password = '';
    renderPw();
    showModal('修改成功',
      '<p>管理员密码已修改。</p><p class="sub">下次登录用新密码，当前登录状态仍有效。</p>',
      async () => {}, true);
  } catch (e) { toast(e.message); }
});
if ($('btnCopyStartup')) {
  $('btnCopyStartup').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText('shell:startup');
      toast('已复制。粘贴到「运行」窗口回车即可');
    } catch (e) {
      toast('复制失败，请手动输入：shell:startup');
    }
  });
}

$('btnShutdown').addEventListener('click', () => {
  showModal('退出轻享',
    '<p>确定关闭共享服务？</p><p class="sub">关闭后同事和手机都无法访问，程序文件夹可安全删除；共享目录里的文件不会删。</p>',
    async () => {
      try {
        await api('/api/shutdown', { method: 'POST' });
        document.body.innerHTML = '<div style="display:flex;height:100vh;align-items:center;justify-content:center;font:16px/1.8 system-ui;color:#374151;text-align:center">' +
          '<div><h2 style="margin:0 0 10px">轻享已退出</h2><p>服务已关闭，现在可安全删除程序文件夹。<br>下次使用请重新双击程序。</p></div></div>';
      } catch (e) { toast(e.message); }
    });
});

/* ---------------- 启动 ---------------- */
$('loginForm').addEventListener('submit', async e => {
  e.preventDefault();
  $('loginErr').textContent = '';
  try {
    const d = await api('/api/login', { method: 'POST', json: {
      username: $('loginUser').value.trim(), password: $('loginPass').value
    } });
    const s = await api('/api/session');
    enterApp(d.user, s.title, s);
  } catch (err) { $('loginErr').textContent = err.message; }
});
$('btnLogout').addEventListener('click', async () => {
  try { await api('/api/logout', { method: 'POST' }); } catch (e) {}
  showLogin();
});
/* ---------------- 共享内容变更提醒（复用现有 15 秒心跳，不新增轮询请求） ----------------
   服务端给文件类写操作累加 rev，心跳与目录列表都带回 rev：
   - 正在看文件列表且没有勾选/弹窗 → 静默刷新并 toast 谁做了什么；
   - 在其它页（如用户管理）→ toast + 侧栏「文件共享」红点，切回文件页时自动刷新。 */
const SHARE_VERB = {
  "上传文件": "上传了文件", "分块上传完成": "上传了文件", "WebDAV 上传": "上传了文件",
  "新建文件夹": "新建了文件夹", "WebDAV 新建文件夹": "新建了文件夹",
  "重命名": "重命名了文件", "WebDAV 重命名": "重命名了文件",
  "WebDAV 复制": "复制了文件",
  "删除": "删除了文件", "永久删除": "永久删除了文件", "WebDAV 删除": "删除了文件",
  "切换共享目录": "更换了共享位置"
};
function markFilesNews(on) {
  const nav = document.querySelector('.nav-item[data-tab="files"]');
  if (nav) nav.classList.toggle('has-news', !!on);
}
function showFileUpdateBar(on) {
  const bar = $('fileUpdateBar');
  if (bar) bar.classList.toggle('hidden', !on);
}
function shareChangeText(ch) {
  const who = ch.by && ch.by !== '-' ? ch.by + ' ' : '';
  let detail = String(ch.detail || '').replace(/^\s*\|\s*/, '').replace(/\s*\|\s*/g, ' · ').trim();
  if (detail.length > 26) detail = detail.slice(0, 25) + '…';
  const what = SHARE_VERB[ch.action] || ch.action || '内容已变化';
  return '共享内容有更新：' + who + what + (detail ? ' · ' + detail : '');
}
function onSharePing(d) {
  if (!state.user || typeof d.rev !== 'number') return;
  if (state.shareRev == null) { state.shareRev = d.rev; return; }
  if (d.rev === state.shareRev) return;
  if (d.rev < state.shareRev) { state.shareRev = d.rev; return; }   // 服务重启后版本从 0 开始，不误报
  const ch = d.change || {};
  state.shareRev = d.rev;
  if (ch.by && ch.by === state.user.username) return;   // 自己刚做的操作，当前页已经同步
  toast(shareChangeText(ch), 4500);
  const modalOpen = !$('modal').classList.contains('hidden');
  if (state.tab === 'files' && state.selected.size === 0 && !modalOpen && !state.renaming) {
    loadFiles(state.path);              // 正在看列表：静默刷新（loadFiles 会清掉更新提示）
  } else {
    state.shareDirty = true;
    showFileUpdateBar(true);
    markFilesNews(state.tab !== 'files');
  }
}
/* 页面心跳：告诉服务端"这个页面还开着"，这样再双击程序图标时不会再开新标签页 */
function startHeartbeat() {
  const beat = () => {
    fetch('/api/ping', { method: 'POST', credentials: 'same-origin' })
      .then(r => r.ok ? r.json() : null)
      .then(d => { if (d) onSharePing(d); })
      .catch(() => {});
  };
  beat();
  setInterval(beat, 15000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) beat(); });
  // 页面关闭/刷新时，通知服务端"我走了"，立即清零，避免 45 秒误判导致双击打不开
  window.addEventListener('pagehide', () => {
    try {
      navigator.sendBeacon('/api/ping?leave=1');
    } catch (e) {
      fetch('/api/ping?leave=1', { method: 'POST', credentials: 'same-origin', keepalive: true }).catch(() => {});
    }
  });
}

(async function init() {
  startHeartbeat();
  try {
    const s = await api('/api/session');
    if (s.user) enterApp(s.user, s.title, s); else showLogin();
  } catch (e) { showLogin(); }
})();
