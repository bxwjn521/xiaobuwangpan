/* 弹窗 / toast 基础库（移植自项目2 static/js/app.js） */
function $(id){ return document.getElementById(id); }
function esc(s){
  return String(s==null?'':s).replace(/[&<>"']/g,function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}

/* ---------- 提示文本中文化 ---------- */
/* 浏览器 fetch 异常、后端 Python 异常、HTTP 状态码等常是英文，
   这里统一转成中文，避免右上角 toast 出现英文。 */
var ZH_TEXT_RULES = [
  [/Server disconnected without sending a response\.?/gi, '服务器未返回任何响应就断开了连接'],
  [/peer closed connection without sending complete message body[^\n]*/gi, '服务器提前断开了连接'],
  [/Failed to fetch/gi, '网络连接失败（无法访问服务）'],
  [/NetworkError when attempting to fetch resource\.?/gi, '网络连接失败（无法访问服务）'],
  [/Network request failed/gi, '网络连接失败（无法访问服务）'],
  [/Load failed/gi, '网络连接失败（无法访问服务）'],
  [/The network connection was lost\.?/gi, '网络连接中断'],
  [/The Internet connection appears to be offline\.?/gi, '设备已离线，请检查网络'],
  [/The operation was aborted due to timeout[^\n。]*/gi, '请求超时'],
  [/The operation was aborted\.?|The user aborted a request\.?/gi, '请求已取消'],
  [/signal timed out/gi, '请求超时'],
  [/All connection attempts failed/gi, '无法建立连接（目标不可达）'],
  [/Connection reset by peer/gi, '连接被对方重置'],
  [/Connection refused/gi, '连接被拒绝（目标未开放）'],
  [/Name or service not known|Temporary failure in name resolution|getaddrinfo failed/gi, '域名解析失败'],
  [/CERTIFICATE_VERIFY_FAILED/gi, 'HTTPS 证书校验失败'],
  [/ReadTimeout|Read timeout|read timed out/gi, '读取超时'],
  [/ConnectTimeout|Connect timeout|connect timed out/gi, '连接超时'],
  [/Connection timed out/gi, '连接超时'],
  [/timed out/gi, '超时'],
  [/No route to host|Host is unreachable/gi, '目标主机不可达'],
  [/Max retries exceeded[^\n]*/gi, '重试次数过多，请求失败'],
  [/Too Many Requests/gi, '请求过于频繁'],
  [/Unauthorized/gi, '未授权'],
  [/Forbidden/gi, '禁止访问'],
  [/\b(TypeError|SyntaxError|ReferenceError|RangeError|Error):\s*/g, ''],
  [/RemoteProtocolError|ConnectError|ReadError|ProtocolError/gi, '连接异常'],
  [/Expecting value: line 1 column 1 \(char 0\)/gi, '返回内容不是有效数据'],
  [/Unexpected token[^\n]*?is not valid JSON/gi, '返回内容不是有效 JSON'],
  [/Unexpected token .* in JSON at position \d+|Unexpected end of JSON input|JSON\.parse: unexpected character[^\n]*/gi, '返回内容不是有效 JSON'],
  [/is not valid JSON/gi, '不是有效 JSON'],
  [/field required/gi, '缺少必填参数'],
  [/value is not a valid[^\n]*/gi, '参数格式不正确'],
  [/Client error '(\d{3})[^']*' for url[^\n]*/gi, '服务返回 $1（请求错误）'],
  [/Server error '(\d{3})[^']*' for url[^\n]*/gi, '服务返回 $1（服务器错误）'],
  [/\bExpected (\d{3}) but got (\d{3})\b/gi, '预期状态码 $1，实际 $2'],
  [/HTTPS?ConnectionPool[^\n]*/gi, '网络连接失败（无法访问目标）'],
  [/AbortError/gi, '请求被中止'],
  [/Invalid URL/gi, '地址格式不正确'],
  [/No such file or directory/gi, '文件或目录不存在'],
  [/Permission denied/gi, '没有操作权限'],
  [/Internal Server Error/gi, '服务器内部错误'],
  [/Bad Gateway/gi, '网关错误'],
  [/Service Unavailable/gi, '服务暂不可用'],
  [/Gateway Timeout/gi, '网关超时']
];

function zhText(msg){
  var s = String(msg == null ? '' : msg);
  if(!s) return s;
  s = s.replace(/\[object Object\]/g, '未知错误');
  for(var i = 0; i < ZH_TEXT_RULES.length; i++){
    s = s.replace(ZH_TEXT_RULES[i][0], ZH_TEXT_RULES[i][1]);
  }
  s = s.replace(/HTTP\s*(\d{3})/g, function(_, code){
    var n = parseInt(code, 10), kind = '请求错误';
    if(n >= 500) kind = '服务器错误';
    else if(n === 401 || n === 403) kind = '无权限';
    else if(n === 404) kind = '接口不存在';
    return '服务返回 HTTP ' + code + '（' + kind + '）';
  });
  s = s.replace(/[：:]\s*[：:]+/g, '：').replace(/\s{2,}/g, ' ').replace(/[：:]\s*$/, '').trim();
  if(!/[\u4e00-\u9fa5]/.test(s) && /[A-Za-z]{3,}/.test(s)){
    s = '操作失败：' + s;
  }
  return s;
}

/* ---------- Toast ---------- */
function showToast(msg, type, duration){
  type = type || 'info';
  var ms = Math.max(duration || 5000, 5000);
  var c = $('toast-container');
  if(!c){
    c = document.createElement('div'); c.id = 'toast-container';
    document.body.appendChild(c);
  }
  var t = document.createElement('div');
  t.className = 'toast toast-' + type;
  t.textContent = zhText(msg);
  c.appendChild(t);
  setTimeout(function(){
    t.style.opacity = '0';
    setTimeout(function(){ t.remove(); }, 300);
  }, ms);
  return t;
}

/* ---------- 弹窗（仅按钮关闭，点击空白不关闭） ---------- */
function openModal(){ var m = $('modal'); if(m) m.classList.add('active'); }
function closeModal(){ var m = $('modal'); if(m) m.classList.remove('active'); }

/* 通用确认弹窗：返回 Promise，confirm 返回 true，取消返回 false，
   opts.actions 里的额外按钮返回各自的 value */
var _CONFIRM_PENDING = null;
function confirmAction(msg, opts){
  // 单例弹窗：新确认到来时先把上一个未决 Promise 结掉，避免永远挂起
  if(_CONFIRM_PENDING){
    try{ _CONFIRM_PENDING(false); }catch(e){}
    _CONFIRM_PENDING = null;
  }
  return new Promise(function(resolve){
    _CONFIRM_PENDING = resolve;
    opts = opts || {};
    var modal = $('subConfirmModal');
    if(!modal){ _CONFIRM_PENDING = null; resolve(false); return; }

    var t = $('subConfirmTitle');
    var m = $('subConfirmMsg');
    var ok = $('subConfirmOkBtn');
    var cancel = $('subConfirmCancelBtn');
    var extra = $('subConfirmExtra');

    // 清掉上次 NAS 选择器残留的尺寸类，否则确认框会被撑高/错位
    var _box0 = modal.querySelector('.modal');
    if(_box0){
      _box0.classList.remove('modal-fixed');
      _box0.classList.remove('modal-tall');
      // 语气样式：warn（提示类，仅一个「知道了」按钮）
      _box0.classList.remove('tone-warn', 'tone-danger');
      if(opts.tone) _box0.classList.add('tone-' + opts.tone);
    }
    // 按钮每次重置，避免上次的 disabled 残留
    if(ok){ ok.disabled = false; ok.style.display = ''; }
    if(cancel){ cancel.disabled = false; cancel.style.display = ''; }
    if(extra){ extra.style.display = 'none'; }

    if(t) t.textContent = opts.title || '确认操作';
    if(m) m.innerHTML = msg;
    if(ok){
      ok.textContent = opts.okText || '确认';
      ok.className = 'btn ' + (opts.okCls || 'primary');
      ok.style.display = '';
    }
    if(cancel){
      cancel.textContent = opts.cancelText || '取消';
      cancel.style.display = (opts.hideCancel ? 'none' : '');
    }

    var extBtns = opts.actions || [];
    if(extra){
      extra.innerHTML = '';
      extBtns.forEach(function(b){
        var b2 = document.createElement('button');
        b2.className = 'btn ' + (b.cls || '');
        b2.textContent = b.label;
        b2.onclick = function(){ done(b.value !== undefined ? b.value : true); };
        extra.appendChild(b2);
      });
      extra.style.display = extBtns.length ? 'flex' : 'none';
    }

    // 弹窗宽度跟随内容：重置后由内容撑开
    var box = modal.querySelector('.modal');
    if(box) box.style.minWidth = '';

    modal.classList.add('active');
    if(typeof bringFloatFront === 'function') bringFloatFront(modal);

    function done(val){
      modal.classList.remove('active');
      if(ok) ok.onclick = null;
      if(cancel) cancel.onclick = null;
      if(_CONFIRM_PENDING === resolve) _CONFIRM_PENDING = null;
      resolve(val);
    }
    if(ok) ok.onclick = function(){ done(true); };
    if(cancel) cancel.onclick = function(){ done(false); };
    var _x = modal.querySelector('.modal-x');
    if(_x) _x.onclick = function(ev){
      if(ev) ev.stopPropagation();
      done(false);
    };
  });
}

/* 表单行标准布局 */
function formRow(label, contentHtml){
  return '<div class="form-row"><label>' + esc(label) + '</label>' + contentHtml + '</div>';
}

/* 按钮加载态 */
function btnLoading(btn, on){
  if(!btn) return;
  if(on){
    if(btn.dataset.rfLoading) return;
    btn.dataset.rfLoading = '1';
    btn.dataset.rfOrig = btn.innerHTML;
    btn.dataset.rfDisabled = btn.disabled ? '1' : '0';
    btn.innerHTML = '⏳ 刷新中...';
    btn.disabled = true;
  }else{
    if(!btn.dataset.rfLoading) return;
    btn.innerHTML = btn.dataset.rfOrig;
    btn.disabled = (btn.dataset.rfDisabled === '1');
    delete btn.dataset.rfLoading;
    delete btn.dataset.rfOrig;
    delete btn.dataset.rfDisabled;
  }
}

/* 百分比格式化：0 / 100 显示整数，其余两位小数 */
function fmtPct(n){
  n = Number(n);
  if(!isFinite(n) || n <= 0) return '0%';
  if(n >= 100) return '100%';
  var s = n.toFixed(2);
  if(parseFloat(s) >= 100) return '100%';
  return s + '%';
}

/* 文件大小格式化：0 只到个位，其余单位保留两位小数 */
function fmtSize(n){
  if(n === null || n === undefined || n === '') return '—';
  n = Number(n);
  if(!isFinite(n) || n < 0) return '—';
  if(n < 1024) return Math.round(n) + ' B';
  var u = ['KB','MB','GB','TB','PB'], i = -1;
  do { n /= 1024; i++; } while(n >= 1024 && i < u.length - 1);
  return n.toFixed(2) + ' ' + u[i];
}

/* 网盘图标（与主页网盘卡片一致） */
function driveIconUrl(d){
  if(d === 'all') return 'static/img/logo-192.png?v=3';
  if(d === 'quark') return 'static/img/quark.png?v=1';
  if(d === 'pan123') return 'static/img/pan123.png?v=1';
  if(d === '115') return 'static/img/115.png?v=1';
  if(d === 'guangya') return 'static/img/guangya.svg?v=1';
  if(d === 'cloud189') return 'static/img/cloud189.svg?v=1';
  if(d === 'baidu') return 'static/img/baidu.png?v=1';
  if(d === 'alipan') return 'static/img/alipan.png?v=1';
  return '';
}

/* 文件类型图标：视频 / 压缩包 / 图片 / 音频 / 文档 / 其他 */
function fileTypeIcon(name, isDir){
  if(isDir) return '📁';
  var n = String(name || '').toLowerCase();
  var i = n.lastIndexOf('.');
  var ext = i >= 0 ? n.slice(i + 1) : '';
  var VIDEO = ['mp4','mkv','avi','mov','wmv','flv','ts','m2ts','rmvb','webm','mpg','mpeg','m4v','3gp'];
  var ARCHIVE = ['zip','rar','7z','tar','gz','tgz','bz2','xz','zst','iso','apk'];
  var IMAGE = ['jpg','jpeg','png','gif','webp','bmp','svg','heic','avif','tif','tiff'];
  var AUDIO = ['mp3','flac','wav','aac','m4a','ogg','opus','wma','ape'];
  var DOC = ['pdf','doc','docx','xls','xlsx','ppt','pptx','txt','epub','mobi','azw3','srt','ass'];
  if(VIDEO.indexOf(ext) >= 0) return '🎬';
  if(ARCHIVE.indexOf(ext) >= 0) return '🗜️';
  if(IMAGE.indexOf(ext) >= 0) return '🖼️';
  if(AUDIO.indexOf(ext) >= 0) return '🎵';
  if(DOC.indexOf(ext) >= 0) return '📄';
  return '📄';
}

/* 面包屑左侧的刷新按钮（统一图标与尺寸） */
function makeCrumbRefresh(onClick){
  var btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'nas-icon-btn crumb-refresh';
  btn.title = '刷新当前目录';
  btn.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></svg>';
  if(onClick) btn.onclick = onClick;
  return btn;
}

/* 文件浏览器视图：图标（文件夹）模式 / 列表模式，所有弹窗共用一份 */
var FILE_VIEW_KEY = 'file_view_mode';
var FILE_VIEW_DEFAULT = 'icon';

function getFileViewMode(){
  try{
    var v = localStorage.getItem(FILE_VIEW_KEY);
    return v === 'list' ? 'list' : FILE_VIEW_DEFAULT;
  }catch(e){ return FILE_VIEW_DEFAULT; }
}
function setFileViewMode(v){
  try{ localStorage.setItem(FILE_VIEW_KEY, v === 'list' ? 'list' : 'icon'); }catch(e){}
}
(function migrateFileViewMode(){
  try{
    if(localStorage.getItem('file_view_mode_unified_v1')) return;
    // 旧版每个弹窗各自保存，现在统一到 FILE_VIEW_KEY，先清掉旧记录
    localStorage.removeItem('fm_modal_view');
    localStorage.removeItem('nas_view_upload');
    localStorage.removeItem('nas_view_download');
    localStorage.setItem('file_view_mode_unified_v1', '1');
  }catch(e){}
})();

/* 把带 data-drive-logo 的原生 select 增强成带图标的自定义下拉框 */
function _driveSelCloseAll(){
  document.querySelectorAll('.drive-sel.open').forEach(function(el){
    el.classList.remove('open');
  });
}
function _driveSelRender(sel){
  var wrap = sel.__driveWrap;
  if(!wrap) return;
  var btn = wrap.querySelector('.drive-sel-btn');
  var menu = wrap.querySelector('.drive-sel-menu');
  var opts = Array.prototype.slice.call(sel.options || []);
  var cur = sel.value, curOpt = null;
  opts.forEach(function(o){ if(o.value === cur) curOpt = o; });
  if(!curOpt) curOpt = opts[0] || null;
  var curType = curOpt ? (curOpt.getAttribute('data-type') || curOpt.value) : '';
  var icon = curType ? driveIconUrl(curType) : '';
  var txt = curOpt ? curOpt.textContent : '';
  btn.innerHTML = (icon ? '<img class="drive-sel-ico" src="' + icon + '" alt="">' : '')
    + '<span class="drive-sel-txt">' + esc(txt) + '</span>'
    + '<i class="drive-sel-caret">▾</i>';
  var html = '';
  opts.forEach(function(o){
    var ic = driveIconUrl(o.getAttribute('data-type') || o.value);
    html += '<div class="drive-sel-item' + (o.value === cur ? ' on' : '')
      + '" data-value="' + esc(o.value) + '">'
      + (ic ? '<img class="drive-sel-ico" src="' + ic + '" alt="">'
            : '<span class="drive-sel-ico drive-sel-ico-empty"></span>')
      + '<span>' + esc(o.textContent) + '</span></div>';
  });
  menu.innerHTML = html;
}
function enhanceDriveSelect(sel){
  if(!sel || sel.__driveEnhanced) return;
  sel.__driveEnhanced = true;
  var wrap = document.createElement('span');
  wrap.className = 'drive-sel';
  var btn = document.createElement('button');
  btn.type = 'button'; btn.className = 'drive-sel-btn';
  var menu = document.createElement('div');
  menu.className = 'drive-sel-menu';
  sel.parentNode.insertBefore(wrap, sel);
  wrap.appendChild(btn);
  wrap.appendChild(menu);
  wrap.appendChild(sel);
  sel.style.display = 'none';
  if(sel.style.width) wrap.style.width = sel.style.width;
  if(sel.style.maxWidth) wrap.style.maxWidth = sel.style.maxWidth;
  sel.__driveWrap = wrap;
  try{
    var proto = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
    Object.defineProperty(sel, 'value', {
      configurable: true,
      get: function(){ return proto.get.call(sel); },
      set: function(v){ proto.set.call(sel, v); _driveSelRender(sel); }
    });
  }catch(e){}
  btn.addEventListener('click', function(ev){
    ev.stopPropagation();
    var open = wrap.classList.contains('open');
    _driveSelCloseAll();
    if(!open) wrap.classList.add('open');
  });
  menu.addEventListener('click', function(ev){
    var it = ev.target && ev.target.closest ? ev.target.closest('.drive-sel-item') : null;
    if(!it) return;
    // 阻止冒泡：避免重建下拉内容时触发到外层按钮的点击，把菜单又打开
    ev.stopPropagation();
    sel.value = it.getAttribute('data-value');
    sel.dispatchEvent(new Event('change', {bubbles: true}));
    wrap.classList.remove('open');
    // 兜底：重绘后确保菜单关闭
    setTimeout(function(){ wrap.classList.remove('open'); }, 0);
  });
  sel.addEventListener('change', function(){ _driveSelRender(sel); });
  if(window.MutationObserver){
    new MutationObserver(function(){ _driveSelRender(sel); })
      .observe(sel, {childList: true});
  }
  _driveSelRender(sel);
}
function _enhanceDriveSelectsWithin(root){
  if(!root || !root.querySelectorAll) return;
  root.querySelectorAll('select[data-drive-logo]').forEach(enhanceDriveSelect);
}
function initDriveSelects(){
  _enhanceDriveSelectsWithin(document);
  if(!window.MutationObserver) return;
  new MutationObserver(function(muts){
    muts.forEach(function(m){
      Array.prototype.forEach.call(m.addedNodes || [], function(n){
        if(!n || n.nodeType !== 1) return;
        if(n.matches && n.matches('select[data-drive-logo]')) enhanceDriveSelect(n);
        _enhanceDriveSelectsWithin(n);
      });
    });
  }).observe(document.body, {childList: true, subtree: true});
}
document.addEventListener('click', _driveSelCloseAll);
if(document.readyState === 'loading'){
  document.addEventListener('DOMContentLoaded', initDriveSelects);
}else{
  initDriveSelects();
}

/* ---------- 网盘账号（多账号选择器） ---------- */
var DRIVE_TYPE_NAMES = {
  quark: '夸克网盘', pan123: '123 网盘', '115': '115 网盘',
  guangya: '光鸭云盘', baidu: '百度网盘', cloud189: '天翼云盘', alipan: '阿里云盘'
};
var DRIVE_ACCOUNTS = null;
var DRIVE_ACCOUNTS_MAP = {};

function driveTypeName(t){
  return DRIVE_TYPE_NAMES[t] || t || '';
}

/* 账号 id 或类型名 → 网盘类型（quark_2 → quark） */
function driveTypeOf(key){
  if(!key) return '';
  var a = DRIVE_ACCOUNTS_MAP[key];
  if(a && a.type) return a.type;
  if(DRIVE_TYPE_NAMES[key]) return key;
  var t = String(key).replace(/_\d+$/, '');
  if(DRIVE_TYPE_NAMES[t]) return t;
  return key;
}

function loadDriveAccounts(force){
  if(DRIVE_ACCOUNTS && !force) return Promise.resolve(DRIVE_ACCOUNTS);
  return fetch('api/accounts', {cache: 'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(d){
      var list = (d && d.accounts) || [];
      DRIVE_ACCOUNTS = list.filter(function(a){ return a.status && a.status.ok; });
      DRIVE_ACCOUNTS_MAP = {};
      DRIVE_ACCOUNTS.forEach(function(a){ DRIVE_ACCOUNTS_MAP[a.id] = a; });
      return DRIVE_ACCOUNTS;
    })
    .catch(function(){ DRIVE_ACCOUNTS = []; return []; });
}

function refreshDriveAccounts(){
  return loadDriveAccounts(true).then(function(){
    if(typeof window.onDriveAccountsUpdated === 'function'){
      try{ window.onDriveAccountsUpdated(); }catch(e){}
    }
  });
}

function driveAccountName(aid){
  var a = DRIVE_ACCOUNTS_MAP[aid];
  if(a) return driveTypeName(a.type) + '（' + (a.name || '') + '）';
  // 兼容旧任务：drive 存的是类型名
  if(DRIVE_ACCOUNTS){
    for(var i = 0; i < DRIVE_ACCOUNTS.length; i++){
      if(DRIVE_ACCOUNTS[i].type === aid){
        return driveTypeName(aid) + '（' + (DRIVE_ACCOUNTS[i].name || '') + '）';
      }
    }
  }
  return driveTypeName(aid) || aid || '';
}

function driveAccountOptions(selected, opts){
  opts = opts || {};
  var list = (DRIVE_ACCOUNTS || []).slice();
  if(opts.types) list = list.filter(function(a){ return opts.types.indexOf(a.type) >= 0; });
  var html = '', found = false;
  list.forEach(function(a){
    var sel = (a.id === selected) ? ' selected' : '';
    if(a.id === selected) found = true;
    html += '<option value="' + esc(a.id) + '" data-type="' + esc(a.type) + '"' + sel + '>'
      + esc(driveTypeName(a.type)) + '（' + esc(a.name || '') + '）</option>';
  });
  if(!found && selected && (!opts.types || opts.types.indexOf(selected) >= 0)){
    // 旧值/未加载完成时保留一个可选项
    html = '<option value="' + esc(selected) + '" data-type="' + esc(selected) + '" selected>'
      + esc(driveTypeName(selected)) + '</option>' + html;
  }
  return html;
}

(function(){
  function boot(){ loadDriveAccounts(); }
  if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();

/* 时间格式化 */
function fmtTime(ms){
  if(!ms) return '—';
  var n = Number(ms);
  if(!n) return '—';
  // 兼容秒级和毫秒级时间戳：秒级统一乘 1000
  if(Math.abs(n) < 1e12) n *= 1000;
  var d = new Date(n);
  if(isNaN(d.getTime())) return '—';
  function p(x){ return x < 10 ? '0' + x : '' + x; }
  return d.getFullYear() + '-' + p(d.getMonth()+1) + '-' + p(d.getDate()) + ' '
    + p(d.getHours()) + ':' + p(d.getMinutes());
}


/* ---------- 全局即时悬浮提示（data-tip，无延迟） ---------- */
(function(){
  var tip = null;
  function box(){
    if(!tip){
      tip = document.createElement('div');
      tip.id = 'uiTip';
      document.body.appendChild(tip);
    }
    return tip;
  }
  function show(el){
    var text = el.getAttribute('data-tip');
    if(!text) return;
    var t = box();
    t.textContent = text;
    t.style.display = 'block';
    var r = el.getBoundingClientRect();
    var w = t.offsetWidth, h = t.offsetHeight;
    var x = r.left - w - 12;
    if(x < 8) x = r.right + 12;
    if(x + w > window.innerWidth - 8) x = window.innerWidth - w - 8;
    var y = r.top + (r.height - h) / 2;
    if(y < 8) y = 8;
    if(y + h > window.innerHeight - 8) y = window.innerHeight - h - 8;
    t.style.left = Math.round(x) + 'px';
    t.style.top = Math.round(y) + 'px';
  }
  function hide(){
    if(tip) tip.style.display = 'none';
  }
  document.addEventListener('mouseover', function(e){
    var el = e.target && e.target.closest ? e.target.closest('[data-tip]') : null;
    if(el) show(el); else hide();
  }, true);
  document.addEventListener('mouseout', function(e){
    var el = e.target && e.target.closest ? e.target.closest('[data-tip]') : null;
    if(el) hide();
  }, true);
  document.addEventListener('mousedown', hide, true);
  window.addEventListener('scroll', hide, true);
  window.addEventListener('blur', hide);
})();
