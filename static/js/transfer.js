/* 转存下载任务中心 */
var _HOVER_TIP = null;
function hoverTipShow(ev, text){
  if(!_HOVER_TIP){
    _HOVER_TIP = document.createElement('div');
    _HOVER_TIP.id = 'hoverTip';
    document.body.appendChild(_HOVER_TIP);
  }
  _HOVER_TIP.textContent = text || '';
  _HOVER_TIP.style.display = text ? 'block' : 'none';
  hoverTipMove(ev);
}
function hoverTipMove(ev){
  if(!_HOVER_TIP || _HOVER_TIP.style.display === 'none') return;
  var x = ev.clientX + 14, y = ev.clientY + 14;
  var w = _HOVER_TIP.offsetWidth || 0, h = _HOVER_TIP.offsetHeight || 0;
  if(x + w > window.innerWidth - 8) x = ev.clientX - w - 14;
  if(y + h > window.innerHeight - 8) y = ev.clientY - h - 14;
  _HOVER_TIP.style.left = x + 'px';
  _HOVER_TIP.style.top = y + 'px';
}
function hoverTipHide(){ if(_HOVER_TIP) _HOVER_TIP.style.display = 'none'; }
function bindHoverTip(el, text){
  if(!el || !text) return;
  el.addEventListener('mouseenter', function(ev){ hoverTipShow(ev, text); });
  el.addEventListener('mousemove', hoverTipMove);
  el.addEventListener('mouseleave', hoverTipHide);
}

var TR = {
  view: 'list',
  tasks: [], counts: {}, cron: '', nextRun: null,
  timer: null, detailTimer: null, logTimer: null,
  editId: null,
  form: null,
  cloud: null,
  libraries: null,
  librariesErr: '',
  mediaConfigured: null,
  settings: null,
  detail: null,
  filterDrive: '',
  filterStatus: '',
  filterKind: '',
  sortField: '',
  sortDir: '',
  listTab: 'series',
  movieTasks: [],
  movieFilterDrive: '',
  movieFilterStatus: '',
  sampleToken: 0,
};

var TR_PRESET_EPISODE = {
  rule: '^(?:.*?(?:[Ss]\\d{1,3}[Ee]|第\\s*|[Ee][Pp]?\\s*|(?:^|[.\\-_\\s])))(?!19\\d{2}|20\\d{2})(\\d{1,5})(?=[.\\-_\\s集话期]|$).*?(?=\\.\\w+$|$)',
  repl: '{task} - S{season:02d}E{episode:02d}'
};
var TR_PRESET_EPISODE_LEGACY_REPL = '剧集名称 - S01E$1';
var TR_PRESET_EPISODE_LEGACY = [
  '^.*?(?:S\\d+E|E|第)?(\\d+).*?(\\.\\w+)$',
  '^(?:.*?(?:[Ss]\\d{1,3}[Ee]|第\\s*|[Ee][Pp]?\\s*|(?:^|[.\\-_\\s])))(?!19\\d{2}|20\\d{2})(\\d{1,4})(?=[.\\-_\\s集话期]|$).*$',
  '^(?:.*?(?:[Ss]\\d{1,3}[Ee]|第\\s*|[Ee][Pp]?\\s*|(?:^|[.\\-_\\s])))(?!19\\d{2}|20\\d{2})(\\d{1,4})(?=[.\\-_\\s集话期]|$).*?(?=\\.\\w+$|$)'
];
var TR_DEFAULT_EXCLUDE_SUFFIX = 'zip,rar,7z,tar,gz,bz2,xz,tgz,tbz2,txz,zst,lz,lzma,cab,arj,lzh,ace,jpg,jpeg,png,gif,webp,bmp,tif,tiff,heic,heif,avif,svg,ico,jfif,jp2,jxl,tga,psd,ai,eps,xcf,cr2,nef,arw,dng,raf,orf,rw2,pef,srw,torrent,url,webloc,website,htm,html,xhtml,shtml,mht,mhtml,webarchive,doc,docx,docm,dot,dotx,dotm,xls,xlsx,xlsm,xlsb,xlt,xltx,xltm,ppt,pptx,pptm,pot,potx,pps,ppsx,csv,rtf,odt,ods,odp,wps,et,dps,pdf,epub,mobi,azw3,js,txt,md,log,nfo,tbn,sfv,md5,sha1,lnk';
var TR_PRESET_DATE = {
  rule: '^(\\d{4})\\.(\\d{2})\\.(\\d{2})(?:-?期)?(\\.[^.]+)$',
  repl: '$1$2$3$4',
  filter: '^\\d{4}\\.\\d{2}\\.\\d{2}(?:-?期)?\\.[^.]+$'
};
/* 综艺任务默认正则（仅展示；smart 模式由后端综艺库识别） */
var TR_PRESET_VARIETY = {
  rule: '^(\\d{4})[._-](\\d{1,2})[._-](\\d{1,2})(?:\\s*第?\\s*\\d{1,3}\\s*期)?(.*)$',
  repl: '{task}-S{season:02d}E{episode:02d}-{date}期-第{period}期{part}'
};

function trIsOldVarietyRepl(v){
  v = String(v || '').trim();
  if(!v) return true;
  if(v === '{date}-期{part}' || v === '{date}-期') return true;
  if(v === '{task} - S{season:02d}E{episode:02d} - {date}期') return true;
  return /^.+\s-\sS\{season:02d\}E\{episode:02d\}\s-\s\{date\}期$/.test(v);
}

function trApi(method, url, body, opts){
  var opt = {method: method, headers: {'Content-Type': 'application/json'}};
  if(body !== undefined) opt.body = JSON.stringify(body);
  if(opts && typeof opts === 'object'){
    Object.keys(opts).forEach(function(k){ opt[k] = opts[k]; });
  }
  return fetch(url, opt).then(function(r){
    return r.text().then(function(t){
      var d = null;
      try { d = t ? JSON.parse(t) : null; } catch(e){ d = {message: t}; }
      return {ok: r.ok, status: r.status, data: d || {}};
    });
  });
}

function trMsg(res){
  var d = (res && res.data) || {};
  var det = d.detail;
  if(det && typeof det === 'object') return det.message || det.code || JSON.stringify(det);
  if(det) return String(det);
  return d.message || d.error || ('HTTP ' + (res && res.status));
}

function trVal(id){
  var el = $(id);
  return el ? String(el.value || '').trim() : '';
}

function trNum(id){
  var v = trVal(id);
  if(v === '') return '';
  var n = Number(v);
  return isNaN(n) ? '' : n;
}

function trExtractPwd(url){
  var m = String(url || '').match(/[?&#](?:pwd|password)=([A-Za-z0-9]+)/i);
  return m ? m[1] : '';
}

function trSetFoot(html, leftHtml){
  var f = $('transferFoot');
  if(!f) return;
  if(leftHtml !== undefined){
    f.classList.add('has-left');
    f.innerHTML = '<div class="tr-foot-left">' + leftHtml + '</div>'
      + '<div class="tr-foot-right">' + html + '</div>';
  } else {
    f.classList.remove('has-left');
    f.innerHTML = html;
  }
}

function trStopListTimer(){
  if(TR.timer){ clearInterval(TR.timer); TR.timer = null; }
}

function trStopDetailTimers(){
  if(TR.detailTimer){ clearInterval(TR.detailTimer); TR.detailTimer = null; }
  if(TR.logTimer){ clearInterval(TR.logTimer); TR.logTimer = null; }
}

function trStartListTimer(){
  trStopListTimer();
  TR.timer = setInterval(function(){
    var m = $('transferModal');
    if(!m || !m.classList.contains('active')){ trStopListTimer(); return; }
    var ae = document.activeElement;
    if(ae && ae.classList && ae.classList.contains('tr-th-select')) return;
    if(TR.view === 'list') loadTransferTasks();
  }, 5000);
}

function trBindDrag(){
  var m = $('transferModal');
  if(!m) return;
  if(typeof bindModalDrag === 'function'){
    bindModalDrag(m, m.querySelector('.modal'), m.querySelector('.modal-head'), 'transfer_modal_pos');
  }
  if(typeof bindFloatFocus === 'function') bindFloatFocus(m);
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
}

function openTransferCenter(){
  var m = $('transferModal');
  if(!m) return;
  var dlg = m.querySelector('.modal');
  m.classList.add('active');
  if(dlg) dlg.style.transform = '';
  trBindDrag();
  TR.view = 'list';
  TR.editId = null;
  TR.tasks = []; TR.counts = {};
  renderTransferList();
  loadTransferTasks();
  trStartListTimer();
}

function trClearFormTemp(){
  // 关闭/返回后丢弃本次任务里的临时改名和手动过滤清单，新建任务时恢复默认
  if(!TR.form) return;
  TR.form.rename_overrides = {};
  TR.form.force_include_ids = [];
  TR.form.force_exclude_ids = [];
}

function closeTransferCenter(){
  var m = $('transferModal');
  if(m) m.classList.remove('active');
  trClearFormTemp();
  trStopListTimer();
  trStopDetailTimers();
}

/* ---------- 鼠标侧键：详情/编辑返回列表 ---------- */
var _trSideAt = 0;
function trSideGuard(){
  var now = Date.now();
  if(now - _trSideAt < 80) return false;
  _trSideAt = now;
  return true;
}
function trSideTarget(){
  var m = $('transferModal');
  if(!m || !m.classList.contains('active')) return '';
  var sub = (TR.view === 'detail') || (TR.view === 'form' && TR.editId);
  if(!sub) return '';
  var active = document.querySelectorAll('.modal-mask.active');
  if(active.length > 1) return 'block';
  return 'back';
}
function trSubViewBack(){
  trStopDetailTimers();
  if(TR.view === 'form') trClearFormTemp();
  TR.view = 'list';
  TR.editId = null;
  loadTransferTasks();
}
(function initTransferSideButtons(){
  document.addEventListener('mouseup', function(ev){
    if(ev.button !== 3 && ev.button !== 4) return;
    var mode = trSideTarget();
    if(!mode) return;
    ev.preventDefault();
    ev.stopPropagation();
    // 前进侧键不处理；有其他浮层时只拦截浏览器默认后退
    if(mode !== 'back' || ev.button !== 3) return;
    if(!trSideGuard()) return;
    trSubViewBack();
  }, true);
  // 部分浏览器会同时派发 popstate
  window.addEventListener('popstate', function(){
    var mode = trSideTarget();
    if(mode !== 'back') return;
    if(!trSideGuard()) return;
    trSubViewBack();
  });
})();

function trTaskKind(t){
  if(!t) return 'cloud';
  var dl = !(t.download_local === false || t.download_local === 0);
  var other = !!Number(t.other_enabled || 0) && !!String(t.other_cloud_drive || '').trim();
  if(other) return dl ? 'cross_nas' : 'cross';
  return dl ? 'nas' : 'cloud';
}

function trKindText(k){
  if(k === 'nas') return '转存并下载';
  if(k === 'cross') return '跨盘转存';
  if(k === 'cross_nas') return '跨盘转存并下载';
  return '转存到网盘';
}

function trStatusBadge(t){
  if(trLinkInvalid(t)) return '<span class="tr-badge exp">链接失效</span>';
  if(t.status === 'queued') return '<span class="tr-badge idle">排队中</span>';
  if(t.status === 'paused') return '<span class="tr-badge off">已暂停</span>';
  if(t.status === 'expired') return '<span class="tr-badge exp">链接失效</span>';
  if(t.status === 'running') return '<span class="tr-badge run">运行中</span>';
  if(t.status === 'downloading'){
    var _ms = (t.latest_run && t.latest_run.merge_status) || '';
    if(_ms === 'waiting') return '<span class="tr-badge run">等待副任务</span>';
    if(_ms === 'merging') return '<span class="tr-badge run">合并中</span>';
    return '<span class="tr-badge dl">下载中</span>';
  }
  if(!t.enabled) return '<span class="tr-badge off">已暂停</span>';
  if(t.status === 'stopped') return '<span class="tr-badge off">已停机</span>';
  return '<span class="tr-badge idle">待机</span>';
}

function trDriveName(d){
  if(typeof driveAccountName === 'function') return driveAccountName(d);
  if(d === 'quark') return '夸克网盘';
  if(d === 'pan123') return '123 网盘';
  if(d === '115') return '115 网盘';
  if(d === 'guangya') return '光鸭云盘';
  if(d === 'cloud189') return '天翼云盘';
  if(d === 'baidu') return '百度网盘';
  if(d === 'alipan') return '阿里云盘';
  return d || '';
}

function trDriveShortName(d){
  var a = (typeof DRIVE_ACCOUNTS_MAP !== 'undefined') ? DRIVE_ACCOUNTS_MAP[d] : null;
  var type = a ? a.type : d;
  var shortMap = {quark:'夸克', pan123:'123', '115':'115', guangya:'光鸭',
                  baidu:'百度', cloud189:'天翼', alipan:'阿里'};
  var short = shortMap[type] || (typeof driveTypeName === 'function' ? driveTypeName(type) : type);
  var acc = a ? (a.name || '') : '';
  if(!acc && typeof DRIVE_ACCOUNTS !== 'undefined' && DRIVE_ACCOUNTS){
    // 旧任务 drive 存类型名：取该类型第一个账号昵称
    for(var i = 0; i < DRIVE_ACCOUNTS.length; i++){
      if(DRIVE_ACCOUNTS[i].type === d){ acc = DRIVE_ACCOUNTS[i].name || ''; break; }
    }
  }
  return acc ? (short + '：' + acc) : (short || d || '');
}

function trDriveIcon(d){
  var a = (typeof DRIVE_ACCOUNTS_MAP !== 'undefined') ? DRIVE_ACCOUNTS_MAP[d] : null;
  return driveIconUrl(a ? a.type : d);
}

function trCloudDisplayPath(f){
  // 只显示所选父目录，目标文件夹名单独由预览拼接，避免重复
  var base = String((f && f.cloud_parent_path) || '').trim().replace(/\/+$/, '');
  return base || '根目录';
}

/* 其他网盘已选账号时，在标签后显示「· 夸克网盘（账号A）」 */
function trOtherDriveLabel(f){
  if(!f || !f.other_enabled) return '';
  var id = f.other_cloud_drive;
  if(!id) return '';
  var name = (typeof driveAccountName === 'function') ? driveAccountName(id) : '';
  if(!name) return '';
  return ' <span class="tr-other-drive">· ' + esc(name) + '</span>';
}

/* 主网盘切换后，若已选的其他网盘与当前网盘相同则清空，避免转存到自己 */
function trDropConflictingOtherDrive(drive){
  var f = TR.form;
  if(!f || !f.other_cloud_drive) return false;
  if(String(f.other_cloud_drive) !== String(drive || '')) return false;
  f.other_cloud_drive = '';
  f.other_cloud_parent_id = '';
  f.other_cloud_parent_path = '';
  f.other_enabled = false;
  showToast('其他网盘不能与当前任务网盘相同，已清空', 'warning');
  return true;
}

function trStripTargetSuffix(path, tf){
  var p = String(path || '').trim().replace(/\/+$/, '');
  var t = String(tf || '').trim().replace(/^\/+|\/+$/g, '');
  if(!t || !p) return p;
  if(p === t) return '';
  var suffix = '/' + t;
  if(p.length > suffix.length && p.slice(-suffix.length) === suffix){
    return p.slice(0, -suffix.length);
  }
  return p;
}

function trLangName(f){
  if(!f || !f.lang_folder_enabled) return '';
  var n = trCleanFolderName(String(f.lang_folder_name || '').trim().replace(/^\/+|\/+$/g, ''));
  return n || '国语';
}

function trSeasonName(f){
  if(!f || !f.season_folder_enabled) return '';
  var n = trCleanFolderName(String(f.season_folder_name || '').trim().replace(/^\/+|\/+$/g, ''));
  return n || 'S01';
}

/* 网盘目录名不能包含的字符：冒号换全角，* ? " < > | 换空格。
   与后端 transfer.clean_folder_name 保持一致，网盘/本地目录名相同。 */
function trCleanFolderName(name){
  var s = String(name == null ? '' : name);
  s = s.replace(/:/g, '：').replace(/[*?"<>|\u0000-\u001f]/g, ' ');
  s = s.replace(/\s{2,}/g, ' ').replace(/^[\s.]+|[\s.]+$/g, '');
  return s;
}

function trCloudPath(t){
  var p = (t.cloud_parent_path || '根目录');
  if(p === '根目录' || p === '/') p = '';
  var join = !(t.cloud_join_target === 0 || t.cloud_join_target === false);
  var tf = join ? trCleanFolderName(t.target_folder || '') : '';
  var lang = (join && tf) ? trLangName(t) : '';
  var season = (join && tf) ? trSeasonName(t) : '';
  return (p ? p.replace(/\/$/, '') + '/' : '') + tf
    + (lang ? '/' + lang : '') + (season ? '/' + season : '');
}

function trLocalPath(t){
  if(t && (t.download_local === 0 || t.download_local === false)) return '仅转存网盘';
  var p = (t.local_parent || '').replace(/\/$/, '');
  var join = !(t.local_join_target === 0 || t.local_join_target === false);
  var tf = join ? trCleanFolderName(t.target_folder || '') : '';
  var lang = (join && tf) ? trLangName(t) : '';
  var season = (join && tf) ? trSeasonName(t) : '';
  return (p ? p + '/' : '') + tf
    + (lang ? '/' + lang : '') + (season ? '/' + season : '');
}

function trShortTime(sec){
  if(!sec) return '—';
  var d = new Date(Number(sec) * 1000);
  if(isNaN(d.getTime())) return '—';
  function p(n){ return n < 10 ? '0' + n : '' + n; }
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
    + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}

function trTime(sec){
  return sec ? fmtTime(Number(sec) * 1000) : '—';
}

function trTaskErr(t){
  if(trLinkInvalid(t)) return t.last_error || '分享链接已失效';
  return t.last_error || '';
}

function trErrShort(t){
  // 列表里显示的短原因：能归并的归并（如飞牛库刷新），否则取错误第一句并截断
  var msg = String((t && t.last_error) || '').trim();
  if(!msg) return '';
  if(trLinkInvalid(t)) return '链接失效';
  var s = zhText(msg)
    .replace(/^[A-Za-z_][A-Za-z0-9_.]*Error[:：]\s*/, '')
    .replace(/^\[[^\]]{1,20}\]\s*/, '')
    .trim();
  if(/媒体库刷新失败|飞牛影视库|飞牛库|飞牛影视/.test(s)) return '飞牛库刷新失败';
  s = s.split(/[；;。\n]/)[0].trim();
  if(s.length > 18) s = s.slice(0, 18) + '…';
  return s;
}

function trNameErrHtml(t){
  // 与「链接失效」同一位置：任务名后、同一行、括号包裹，悬停看完整原因
  if(trLinkInvalid(t)) return '<span class="tr-link-invalid">（链接失效）</span>';
  var short = trErrShort(t);
  if(!short) return '';
  return '<span class="tr-link-invalid" title="' + esc(zhText(t.last_error || '')) + '">（' + esc(short) + '）</span>';
}

function trCronOn(t){
  if(!t || !String(t.cron || '').trim()) return false;
  return !(t.cron_enabled === 0 || t.cron_enabled === '0' || t.cron_enabled === false);
}

function trStateCls(t){
  // 列表状态圆点：出错(灰) > 已停用(深红) > 定时任务(绿) / 手动任务(蓝)
  // 链接失效时后端会自动置 enabled=0，仍按出错显示灰色
  if(trLinkInvalid(t) || String((t && t.last_error) || '').trim()) return 'err';
  if(!t || !t.enabled) return 'off';
  return trCronOn(t) ? 'cron' : 'manual';
}

function trStateTitle(t){
  var cls = trStateCls(t);
  if(cls === 'err') {
    if(trLinkInvalid(t)) return '出错：链接失效';
    var why = trErrShort(t);
    return why ? ('出错：' + why) : '运行出错';
  }
  if(cls === 'off') return '已停用';
  return cls === 'cron' ? '定时任务' : '手动任务';
}

function trLinkInvalid(t){
  if(!t) return false;
  if(t.link_invalid != null) return !!t.link_invalid;
  if(t.status === 'expired' || t.last_error_kind === 'share_invalid') return true;
  var msg = t.last_error || '';
  return /取消.{0,8}分享|分享.{0,8}(取消|失效|过期|屏蔽|删除|不存在)|分享链接.{0,8}(失效|过期|无效|不存在)|链接已?(失效|过期)|提取码|stoken|无法识别.{0,10}分享/i.test(msg);
}

var _trLoadFailAt = 0;

function trLoadFailToast(msg){
  // 服务重启/网关短暂 404 时，列表 5 秒轮询会连续弹提示；15 秒内只提示一次
  var now = Date.now();
  if(now - _trLoadFailAt < 15000) return;
  _trLoadFailAt = now;
  showToast(msg, 'danger');
}

function loadTransferTasks(){
  if(TR.view === 'list' && !TR.timer) trStartListTimer();
  var tab = TR.listTab || 'series';
  if(tab === 'movie'){ loadMovieTasks(); return; }
  trApi('GET', 'api/transfer/tasks?task_type=' + encodeURIComponent(tab === 'variety' ? 'variety' : 'series')).then(function(res){
    if(!res.ok){ trLoadFailToast('加载任务失败：' + trMsg(res)); return; }
    _trLoadFailAt = 0;
    TR.tasks = (res.data.tasks || []);
    TR.counts = res.data.counts || {};
    TR.cron = res.data.cron || '';
    TR.nextRun = res.data.next_run || null;
    if(TR.view === 'list') renderTransferList();
  }).catch(function(e){ trLoadFailToast('加载任务失败：' + e); });
}

function loadMovieTasks(){
  trApi('GET', 'api/movie-tasks/tasks').then(function(res){
    if(!res.ok){ trLoadFailToast('加载电影任务失败：' + trMsg(res)); return; }
    _trLoadFailAt = 0;
    TR.movieTasks = res.data.tasks || [];
    if(TR.view === 'list') renderTransferList();
  }).catch(function(e){ trLoadFailToast('加载电影任务失败：' + e); });
}

function trListTabsHtml(){
  var tab = TR.listTab || 'series';
  return '<div class="tr-list-head">'
    + '<div class="tr-tabs tr-list-tabs">'
    + '<button type="button" class="tr-tab' + (tab === 'series' ? ' active' : '')
    + '" data-listtab="series">剧集任务</button>'
    + '<button type="button" class="tr-tab' + (tab === 'variety' ? ' active' : '')
    + '" data-listtab="variety">综艺任务</button>'
    + '<button type="button" class="tr-tab' + (tab === 'movie' ? ' active' : '')
    + '" data-listtab="movie">电影任务</button>'
    + '</div>'
    + '<button type="button" class="btn primary tr-list-new" id="trHeadNew">新建任务</button>'
    + '</div>';
}

function bindListTabs(){
  document.querySelectorAll('#transferBody .tr-tab[data-listtab]').forEach(function(b){
    b.onclick = function(){
      var t = b.getAttribute('data-listtab');
      if((TR.listTab || 'series') === t) return;
      TR.listTab = t;
      TR.tasks = []; TR.movieTasks = [];
      renderTransferList();
      loadTransferTasks();
    };
  });
  var nb = $('trHeadNew');
  if(nb) nb.onclick = function(){ showNewTaskKindPicker(); };
}

/* 新建任务：统一弹出「剧集 / 综艺 / 电影」三选一 */
function showNewTaskKindPicker(){
  var m = document.getElementById('trKindModal');
  if(!m){
    m = document.createElement('div');
    m.className = 'modal-mask';
    m.id = 'trKindModal';
    m.innerHTML = '<div class="modal sr-kind-modal">'
      + '<div class="modal-head"><span>新建任务</span><button class="modal-x" type="button" title="关闭">×</button></div>'
      + '<div class="modal-body">'
      + '<div class="sr-kind-tip">要创建哪种任务？三种任务的识别规则和保存方式不同。</div>'
      + '<div class="sr-kind-list">'
      + '<button type="button" class="sr-kind-card" data-newkind="series">'
      + '<b>剧集任务</b><span>按 SxxEyy / 第N集识别，可定时追新集</span></button>'
      + '<button type="button" class="sr-kind-card" data-newkind="variety">'
      + '<b>综艺任务</b><span>按日期 / 第N期识别正片，自动排除加更、花絮、预告</span></button>'
      + '<button type="button" class="sr-kind-card" data-newkind="movie">'
      + '<b>电影任务</b><span>只运行一次，按「片名 (年份)」建文件夹</span></button>'
      + '</div></div>'
      + '<div class="modal-foot"><button class="btn" type="button" id="trKindCancel">取消</button></div>'
      + '</div>';
    document.body.appendChild(m);
    m.querySelector('.modal-x').onclick = function(){ m.classList.remove('active'); };
    var cancel = document.getElementById('trKindCancel');
    if(cancel) cancel.onclick = function(){ m.classList.remove('active'); };
    m.querySelectorAll('[data-newkind]').forEach(function(b){
      b.onclick = function(){
        var kind = b.getAttribute('data-newkind');
        m.classList.remove('active');
        TR.listTab = kind === 'movie' ? 'movie' : (kind === 'variety' ? 'variety' : 'series');
        openTaskForm(null, kind);
      };
    });
  }
  m.classList.add('active');
}

function trMovieStatusBadge(t){
  if(trLinkInvalid(t)) return '<span class="tr-badge exp">链接失效</span>';
  var s = (t && t.status) || 'idle';
  if(s === 'queued') return '<span class="tr-badge idle">排队中</span>';
  if(s === 'paused') return '<span class="tr-badge off">已暂停</span>';
  if(s === 'running') return '<span class="tr-badge run">运行中</span>';
  if(s === 'downloading') return '<span class="tr-badge dl">下载中</span>';
  if(s === 'done') return '<span class="tr-badge ok">已完成</span>';
  if(s === 'failed') return '<span class="tr-badge exp">失败</span>';
  if(s === 'expired') return '<span class="tr-badge exp">链接失效</span>';
  if(s === 'stopped') return '<span class="tr-badge off">已停止</span>';
  return '<span class="tr-badge idle">待运行</span>';
}

function renderMovieList(){
  var box = $('transferBody');
  if(!box) return;
  box.classList.add('tr-list-mode');
  var _rows0 = box.querySelector('.tr-rows');
  var sc = _rows0 ? _rows0.scrollTop : box.scrollTop;
  var all = TR.movieTasks || [];
  var fDrive = TR.movieFilterDrive || '';
  var fStatus = TR.movieFilterStatus || '';

  var driveSeen = {};
  var driveOpts = '<option value="">全部网盘</option>';
  all.forEach(function(t){
    if(!t.drive || driveSeen[t.drive]) return;
    driveSeen[t.drive] = 1;
    driveOpts += '<option value="' + esc(t.drive) + '">' + esc(trDriveName(t.drive)) + '</option>';
  });
  if(fDrive && !driveSeen[fDrive]){ fDrive = ''; TR.movieFilterDrive = ''; }

  var statusOpts = '<option value="">全部状态</option>'
    + '<option value="idle">待运行</option>'
    + '<option value="queued">排队中</option>'
    + '<option value="running">运行中</option>'
    + '<option value="done">已完成</option>'
    + '<option value="failed">失败</option>';

  var tasks = all.filter(function(t){
    if(fDrive && t.drive !== fDrive) return false;
    if(fStatus){
      var st = t.status || 'idle';
      if(fStatus === 'running' && st !== 'running' && st !== 'downloading') return false;
      if(fStatus === 'failed' && st !== 'failed' && st !== 'expired') return false;
      if(fStatus === 'idle' && st !== 'idle' && st !== 'stopped') return false;
      if(fStatus === 'queued' && st !== 'queued') return false;
      if(fStatus === 'done' && st !== 'done') return false;
    }
    return true;
  });

  var html = trListTabsHtml();
  html += '<div class="tr-list tr-movie-list">'
    + '<div class="tr-th">'
    + '<div><select id="mvFilterDrive" class="tr-th-select" title="筛选网盘">' + driveOpts + '</select></div>'
    + '<div>任务名称</div>'
    + '<div>完成时间</div>'
    + '<div style="text-align:center"><select id="mvFilterStatus" class="tr-th-select" title="筛选状态">' + statusOpts + '</select></div>'
    + '<div style="text-align:center">操作</div></div>'
    + '<div class="tr-rows">';
  if(!tasks.length){
    html += '<div class="tr-empty">' + (all.length
      ? '没有符合筛选条件的任务。'
      : '暂无电影任务。点右上角「新建任务」创建第一条。') + '</div>';
  } else {
    tasks.forEach(function(t){
      var ico = trDriveIcon(t.drive);
      var run = t.latest_run || null;
      var fin = t.last_finish_at || (run ? run.finished_at : null);
      var busy = (t.status === 'running' || t.status === 'downloading');
      var canStop = busy || t.status === 'paused' || t.status === 'queued';
      html += '<div class="tr-row' + (t.status === 'failed' || trLinkInvalid(t) ? ' has-err' : '') + '">'
        + '<div class="tr-drive" title="' + esc(trDriveName(t.drive)) + '">' + (ico ? '<img class="tr-drive-ico" src="' + ico + '" alt="">' : '') + '<span>' + esc(trDriveShortName(t.drive)) + '</span></div>'
        + '<div style="min-width:0"><div class="tr-name-line"><div class="tr-name" data-act="mv-detail" data-id="' + t.id + '" title="' + esc(t.share_url || '') + '">' + esc(t.name || ('任务 #' + t.id)) + '</div>' + trNameErrHtml(t) + '</div></div>'
        + '<div class="tr-time">' + esc(trShortTime(fin)) + '</div>'
        + '<div style="text-align:center">' + trMovieStatusBadge(t) + '</div>'
        + '<div class="tr-ops">'
        + '<button class="btn primary" data-mv-act="run" data-id="' + t.id + '"' + (busy ? ' disabled' : '') + '>运行</button>'
        + (canStop ? '<button class="btn danger" data-mv-act="stop" data-id="' + t.id + '">停止</button>' : '')
        + '<button class="btn" data-mv-act="detail" data-id="' + t.id + '">详情</button>'
        + '<button class="btn" data-mv-act="edit" data-id="' + t.id + '">编辑</button>'
        + '<button class="btn danger" data-mv-act="del" data-id="' + t.id + '">删除</button>'
        + '</div></div>';
    });
  }
  html += '</div></div>';
  box.innerHTML = html;
  var _rows = box.querySelector('.tr-rows');
  if(_rows) _rows.scrollTop = sc;
  bindListTabs();

  if($('mvFilterDrive')){
    $('mvFilterDrive').value = fDrive;
    $('mvFilterDrive').onchange = function(){ TR.movieFilterDrive = this.value; renderTransferList(); };
  }
  if($('mvFilterStatus')){
    $('mvFilterStatus').value = fStatus;
    $('mvFilterStatus').onchange = function(){ TR.movieFilterStatus = this.value; renderTransferList(); };
  }

  var movieFootLeft = (fDrive || fStatus)
    ? '共 <b>' + tasks.length + '</b> / ' + all.length + ' 条'
    : '共 <b>' + all.length + '</b> 条';
  trSetFoot('<button class="btn danger" id="trMovieClearAll">清空全部记录</button>', movieFootLeft);
  if($('trMovieClearAll')) $('trMovieClearAll').onclick = function(){
    confirmAction('确定清空全部电影任务吗？<br><span style="color:#999">只删除服务端任务、运行历史和日志；云端和本地文件保留。</span>',
      {okText: '清空', okCls: 'danger'}).then(function(yes){
      if(!yes) return;
      trApi('DELETE', 'api/movie-tasks/tasks').then(function(res){
        if(!res.ok){ showToast(trMsg(res), 'danger'); return; }
        showToast('已清空全部电影任务', 'success');
        loadMovieTasks();
      });
    });
  };

  box.querySelectorAll('[data-mv-act]').forEach(function(el){
    el.onclick = function(ev){
      ev.stopPropagation();
      trMovieAction(el.getAttribute('data-mv-act'), Number(el.getAttribute('data-id')));
    };
  });
  box.querySelectorAll('[data-act="mv-detail"]').forEach(function(el){
    el.onclick = function(){ openTaskDetail(Number(el.getAttribute('data-id')), 'movie'); };
  });
}

function trMovieAction(act, id){
  if(act === 'run'){
    trApi('POST', 'api/movie-tasks/tasks/' + id + '/run').then(function(res){
      if(!res.ok){ showToast(trMsg(res), 'danger'); return; }
      if(res.data && res.data.queued){
        showToast('已加入队列，等待前面的任务完成', 'success');
      }else{
        showToast('已开始运行', 'success');
      }
      loadMovieTasks();
    });
    return;
  }
  if(act === 'stop'){
    trApi('POST', 'api/movie-tasks/tasks/' + id + '/stop').then(function(res){
      if(!res.ok){ showToast(trMsg(res), 'danger'); return; }
      showToast(res.data && res.data.stopped ? '已请求停止' : '没有正在运行的任务', 'success');
      loadMovieTasks();
    });
    return;
  }
  if(act === 'detail'){ openTaskDetail(id, 'movie'); return; }
  if(act === 'edit'){ openTaskForm(id, 'movie'); return; }
  if(act === 'del'){
    confirmAction('确定删除这个电影任务吗？<br><span style="color:#999">只删除服务端任务、运行历史和日志；云端和本地文件保留。</span>',
      {okText: '删除', okCls: 'danger'}).then(function(yes){
      if(!yes) return;
      trApi('DELETE', 'api/movie-tasks/tasks/' + id).then(function(res){
        if(!res.ok){ showToast(trMsg(res), 'danger'); return; }
        showToast('已删除', 'success');
        loadMovieTasks();
      });
    });
  }
}

function trSortHead(field, label){
  var active = TR.sortField === field && (TR.sortDir === 'asc' || TR.sortDir === 'desc');
  var cls = 'tr-sort' + (field === 'name' ? ' tr-sort-name' : '') + (active ? (' active ' + TR.sortDir) : '');
  return '<button type="button" class="' + cls + '" data-sort="' + field + '" title="点击按' + esc(label) + '排序">'
    + esc(label) + '<span class="tr-sort-arrow"></span></button>';
}

function trSortValue(t, field){
  if(field === 'name') return String((t && t.name) || '').trim();
  if(field === 'last'){
    // 按「最近更新」列实际显示的文本（YYYY-MM-DD HH:mm）排序；显示“—”视为无值
    var run = (t && t.latest_run) || null;
    var ts = run ? (run.finished_at || run.started_at) : (t && (t.last_finish_at || t.last_run_at));
    return ts ? trShortTime(ts) : null;
  }
  if(field === 'next'){
    // 与「下次更新」列显示一致：已停用(2) / 仅手动(1) 也和具体时间一起参与排序
    if(t && !t.enabled) return { rank: 2, ts: 0 };
    if(t && trCronOn(t) && t.next_run) return { rank: 0, ts: Number(t.next_run) };
    return { rank: 1, ts: 0 };
  }
  if(field === 'added'){
    // 按「最近新增」列实际显示的结果排序：显示“链接失效”或“—”视为无值
    if(trLinkInvalid(t)) return null;
    var r = (t && t.latest_run) || null;
    return r ? Number(r.saved || 0) : null;
  }
  return null;
}

function renderTransferList(){
  if((TR.listTab || 'series') === 'movie'){ renderMovieList(); return; }
  var box = $('transferBody');
  if(!box) return;
  box.classList.add('tr-list-mode');
  var _rows0 = box.querySelector('.tr-rows');
  var sc = _rows0 ? _rows0.scrollTop : box.scrollTop;
  var counts = TR.counts || {};
  var all = TR.tasks || [];
  var fDrive = TR.filterDrive || '';
  var fStatus = TR.filterStatus || '';
  var fKind = TR.filterKind || '';

  var driveSeen = {};
  var driveOpts = '<option value="">全部网盘</option>';
  all.forEach(function(t){
    if(!t.drive || driveSeen[t.drive]) return;
    driveSeen[t.drive] = 1;
    driveOpts += '<option value="' + esc(t.drive) + '">' + esc(trDriveName(t.drive)) + '</option>';
  });
  if(fDrive && !driveSeen[fDrive]){ fDrive = ''; TR.filterDrive = ''; }

  var statusOpts = '<option value="">全部状态</option>'
    + '<option value="cron">定时任务</option>'
    + '<option value="manual">手动任务</option>'
    + '<option value="off">已停用</option>'
    + '<option value="err">出错</option>';

  var tasks = all.filter(function(t){
    if(fDrive && t.drive !== fDrive) return false;
    if(fStatus){
      var cls = trStateCls(t);
      if(cls !== fStatus) return false;
    }
    if(fKind){
      var k = trTaskKind(t);
      if(k !== fKind) return false;
    }
    return true;
  });

  if(TR.sortField && TR.sortDir){
    var sf = TR.sortField;
    var sdir = TR.sortDir === 'desc' ? -1 : 1;
    tasks = tasks.slice().sort(function(a, b){
      var va = trSortValue(a, sf), vb = trSortValue(b, sf);
      if(sf === 'name' || sf === 'last'){
        va = String(va || ''); vb = String(vb || '');
        if(!va && !vb) return 0;
        if(!va) return 1;
        if(!vb) return -1;
        return va.localeCompare(vb, 'zh-CN', {numeric: true}) * sdir;
      }
      if(sf === 'next'){
        if(va.rank !== vb.rank) return (va.rank - vb.rank) * sdir;
        return (va.ts - vb.ts) * sdir;
      }
      if(va == null && vb == null) return 0;
      if(va == null) return 1;
      if(vb == null) return -1;
      return (va - vb) * sdir;
    });
  }

  var html = trListTabsHtml();
  html += '<div class="tr-list">'
    + '<div class="tr-th">'
    + '<div><select id="trFilterDrive" class="tr-th-select" title="筛选网盘">' + driveOpts + '</select></div>'
    + '<div><select id="trFilterKind" class="tr-th-select" title="筛选任务类型">'
    +   '<option value="">全部类型</option>'
    +   '<option value="cloud">转存到网盘</option>'
    +   '<option value="nas">转存并下载</option>'
    +   '<option value="cross">跨盘转存</option>'
    +   '<option value="cross_nas">跨盘转存并下载</option>'
    + '</select></div>'
    + '<div>' + trSortHead('name', '任务名称') + '</div>'
    + '<div>' + trSortHead('added', '最近新增') + '</div>'
    + '<div>' + trSortHead('last', '最近更新') + '</div>'
    + '<div>' + trSortHead('next', '下次更新') + '</div>'
    + '<div style="text-align:center"><select id="trFilterStatus" class="tr-th-select" title="筛选状态">' + statusOpts + '</select></div>'
    + '<div style="text-align:center">操作</div></div>'
    + '<div class="tr-rows">';
  if(!tasks.length){
    html += '<div class="tr-empty">' + (all.length
      ? '没有符合筛选条件的任务。'
      : '暂无任务。点右上角「新建任务」创建第一条转存下载任务。') + '</div>';
  } else {
    tasks.forEach(function(t){
      var err = trTaskErr(t);
      var run = t.latest_run || null;
      var lastTs = run ? (run.finished_at || run.started_at) : (t.last_finish_at || t.last_run_at);
      var added = run ? Number(run.saved || 0) : null;
      var dotCls = trStateCls(t);
      var dotTitle = trStateTitle(t);
      var ico = trDriveIcon(t.drive);
      var addedHtml = trLinkInvalid(t)
        ? '<span class="tr-added-err" title="' + esc(zhText(err) || '分享链接已失效') + '">链接失效</span>'
        : (added === null ? '—' : '<span class="' + (added > 0 ? 'tr-added' : 'tr-time') + '">+' + added + ' 项</span>');
      var nextHtml = !t.enabled ? '已停用' : (trCronOn(t) ? trShortTime(t.next_run || 0) : '仅手动');
      var busy = (t.status === 'running' || t.status === 'downloading');
      var isPaused = (t.status === 'paused');
      var canPause = busy;
      var canStop = busy || isPaused || t.status === 'queued';
      var mtag = '';
      if(t.merge_enabled){
        mtag = (t.merge_role === 'sub')
          ? '<span class="tr-badge idle" title="副音轨任务">副</span>'
          : '<span class="tr-badge idle" title="主画面主音轨任务">主</span>';
        var _ms = run ? (run.merge_status || '') : '';
        if(_ms === 'waiting') mtag += '<span class="tr-badge run">等副任务</span>';
        else if(_ms === 'merging') mtag += '<span class="tr-badge run">合并中</span>';
        else if(_ms === 'skipped') mtag += '<span class="tr-badge exp">合并跳过</span>';
        else if(_ms === 'failed') mtag += '<span class="tr-badge exp">合并失败</span>';
        else if(_ms === 'merged') mtag += '<span class="tr-badge idle">已合并</span>';
      }
      html += '<div class="tr-row' + (trLinkInvalid(t) ? ' has-err' : '') + '">'
        + '<div class="tr-drive" title="' + esc(trDriveName(t.drive)) + '">' + (ico ? '<img class="tr-drive-ico" src="' + ico + '" alt="">' : '') + '<span>' + esc(trDriveShortName(t.drive)) + '</span></div>'
        + '<div class="tr-kind">' + esc(trKindText(trTaskKind(t))) + '</div>'
        + '<div style="min-width:0"><div class="tr-name-line"><div class="tr-name" data-act="detail" data-id="' + t.id + '" title="' + esc(t.share_url || '') + '">' + esc(t.name || ('任务 #' + t.id)) + '</div>' + trNameErrHtml(t) + '</div>' + mtag + '</div>'
        + '<div class="tr-added-cell">' + addedHtml + '</div>'
        + '<div class="tr-time">' + esc(trShortTime(lastTs)) + '</div>'
        + '<div class="tr-time">' + esc(nextHtml) + '</div>'
        + '<div style="text-align:center"><span class="tr-dot ' + dotCls + '" data-tip="' + esc(dotTitle) + '" aria-label="' + esc(dotTitle) + '"></span></div>'
        + '<div class="tr-ops">'
        + (isPaused
            ? '<button class="btn" data-act="run" data-restart="1" data-id="' + t.id + '" title="停止当前暂停的运行并重新开始（会重新扫描/转存）">重新开始</button>'
            : '<button class="btn primary" data-act="run" data-id="' + t.id + '" title="手动运行任务，立即更新"' + ((t.status === 'running' || t.status === 'downloading') ? ' disabled' : '') + '>运行</button>')
        + '<button class="btn" data-act="detail" data-id="' + t.id + '">详情</button>'
        + '<button class="btn" data-act="edit" data-id="' + t.id + '">编辑</button>'
        + (isPaused
            ? '<button class="btn primary" data-act="resume" data-id="' + t.id + '" title="继续当前这次运行（不重新扫描/转存）">开始</button>'
            : '<button class="btn" data-act="pause" data-id="' + t.id + '" title="暂停当前这次运行，可点「开始」继续"' + (canPause ? '' : ' disabled') + '>暂停</button>')
        + '<button class="btn danger" data-act="stop" data-id="' + t.id + '" title="终止本次运行，删除未完成的下载队列和半成品文件；定时任务等下一周期"' + (canStop ? '' : ' disabled') + '>停止</button>'
        + (t.enabled
            ? '<button class="btn success-light" data-act="disable" data-id="' + t.id + '"' + (busy ? ' disabled title="任务正在运行，请先停止"' : '') + '>停用</button>'
            : '<button class="btn danger-light" data-act="enable" data-id="' + t.id + '"' + (busy ? ' disabled title="任务正在运行，请先停止"' : '') + '>启用</button>')
        + '<button class="btn danger" data-act="del" data-id="' + t.id + '">删除</button>'
        + '</div></div>';
    });
  }
  html += '</div></div>';

  box.innerHTML = html;
  var _rows = box.querySelector('.tr-rows');
  if(_rows) _rows.scrollTop = sc;

  var totalN = counts.total || all.length;
  var footLeft = (fDrive || fStatus)
    ? '共 <b>' + tasks.length + '</b> / ' + totalN + ' 条'
    : '共 <b>' + totalN + '</b> 条';
  trSetFoot('', footLeft);

  var fd = $('trFilterDrive');
  if(fd){
    fd.value = fDrive;
    fd.onchange = function(){ TR.filterDrive = this.value; renderTransferList(); };
  }
  var fs = $('trFilterStatus');
  if(fs){
    fs.value = fStatus;
    fs.onchange = function(){ TR.filterStatus = this.value; renderTransferList(); };
  }
  var fk = $('trFilterKind');
  if(fk){
    fk.value = fKind;
    fk.onchange = function(){ TR.filterKind = this.value; renderTransferList(); };
  }
  box.querySelectorAll('.tr-sort').forEach(function(b){
    b.onclick = function(){
      var sf = b.getAttribute('data-sort');
      if(TR.sortField !== sf){ TR.sortField = sf; TR.sortDir = 'asc'; }
      else { TR.sortDir = (TR.sortDir === 'asc') ? 'desc' : 'asc'; }
      renderTransferList();
    };
  });

  bindListTabs();
  box.querySelectorAll('button[data-act]').forEach(function(b){
    b.onclick = function(ev){
      ev.stopPropagation();
      var id = Number(b.getAttribute('data-id'));
      var act = b.getAttribute('data-act');
      trTaskAction(act, id, b.getAttribute('data-restart') === '1');
    };
  });
  box.querySelectorAll('[data-act="detail"]').forEach(function(el){
    el.onclick = function(){ openTaskDetail(Number(el.getAttribute('data-id'))); };
  });
}

function trTaskAction(act, id, restart){
  if(act === 'detail'){ openTaskDetail(id); return; }
  if(act === 'run'){
    var doRun = function(){
      trApi('POST', 'api/transfer/tasks/' + id + '/run').then(function(res){
        if(!res.ok){ showToast(trMsg(res), 'danger'); return; }
        if(res.data && res.data.queued){
          showToast('已加入队列，等待前面的任务完成', 'success');
        }else{
          showToast('已开始运行', 'success');
        }
        loadTransferTasks();
      });
    };
    if(restart){
      confirmAction('确定停止当前暂停的运行并重新开始吗？<br><span style="font-size:12px;color:#999">会先停止当前暂停的运行，再重新扫描、转存、刮削；目标盘已存在的文件按增量跳过。</span>', {
        title: '重新开始', okText: '重新开始', okCls: 'danger'
      }).then(function(yes){ if(yes) doRun(); });
    } else {
      doRun();
    }
    return;
  }
  if(act === 'pause' || act === 'resume'){
    // 先给出即时反馈，避免等接口返回才变按钮
    var pbtn = document.querySelector('button[data-act="' + act + '"][data-id="' + id + '"]');
    if(pbtn){
      pbtn.disabled = true;
      pbtn.textContent = act === 'pause' ? '暂停中…' : '开始中…';
    }
    trApi('POST', 'api/transfer/tasks/' + id + '/' + act).then(function(res){
      if(!res.ok){ showToast(trMsg(res), 'danger'); loadTransferTasks(); return; }
      var ok = res.data && (act === 'pause' ? res.data.paused : res.data.resumed);
      showToast(ok ? (act === 'pause' ? '已暂停本次运行' : '已继续本次运行') : '没有可操作的运行', 'success');
      loadTransferTasks();
    }).catch(function(e){
      showToast(String(e), 'danger');
      loadTransferTasks();
    });
    return;
  }
  if(act === 'stop'){
    trApi('POST', 'api/transfer/tasks/' + id + '/stop').then(function(res){
      if(!res.ok){ showToast(trMsg(res), 'danger'); return; }
      showToast(res.data && res.data.stopped ? '已停止本次运行，并清理未完成的下载' : '没有正在运行的任务', 'success');
      loadTransferTasks();
    });
    return;
  }
  if(act === 'enable' || act === 'disable'){
    trApi('POST', 'api/transfer/tasks/' + id + '/' + act).then(function(res){
      if(!res.ok){ showToast(trMsg(res), 'danger'); return; }
      showToast(act === 'enable' ? '已启用' : '已停用', 'success');
      loadTransferTasks();
    });
    return;
  }
  if(act === 'edit'){ openTaskForm(id); return; }
  if(act === 'logs'){ openTaskDetail(id); return; }
  if(act === 'del'){
    confirmAction('确定删除这个任务吗？<br><span style="color:#999">只删除服务端任务、历史、日志；云端和本地文件保留。</span>',
      {okText: '删除', okCls: 'danger'}).then(function(yes){
      if(!yes) return;
      trApi('DELETE', 'api/transfer/tasks/' + id).then(function(res){
        if(!res.ok){ showToast(trMsg(res), 'danger'); return; }
        showToast('已删除', 'success');
        loadTransferTasks();
      });
    });
  }
}

/* ---------- 新建/编辑任务 ---------- */
function trDefaultForm(taskType){
  var tt = (taskType === 'movie' || taskType === 'variety') ? taskType : 'series';
  return {
    id: null,
    name: '', drive: '', share_url: '', share_code: '', cron: '',
    source_folder_id: '0', source_folder_name: '根目录', source_folder_path: '根目录', recursive: true,
    cloud_parent_id: '0', cloud_parent_path: '',
    local_parent: '', download_local: false, save_mode: 'full',
    other_enabled: false, other_cloud_drive: '', other_cloud_parent_id: '0',
    other_cloud_parent_path: '', other_save_mode: 'full',
    cloud_join_target: true, local_join_target: true, target_folder: '',
    lang_folder_enabled: false, lang_folder_name: '国语',
    season_folder_enabled: false, season_folder_name: 'S01',
    filter: {mtime: false, mtime_after: '', mtime_before: '', suffix: true, suffix_mode: 'exclude', suffixes: TR_DEFAULT_EXCLUDE_SUFFIX, suffixes_exclude: TR_DEFAULT_EXCLUDE_SUFFIX, suffixes_include: '',
             episode: false, episode_min: '', episode_max: '',
             name: false, name_pattern: '', size: false, size_min_mb: '', size_max_mb: ''},
    rename_enabled: true, rename_mode: 'smart', rename_rule: '', rename_repl: tt === 'variety' ? TR_PRESET_VARIETY.repl : TR_PRESET_EPISODE_LEGACY_REPL, rename_full: true, episode_regex: tt === 'variety' ? TR_PRESET_VARIETY.rule : TR_PRESET_EPISODE.rule,
    media_library_guid: '', media_library_name: '',
    keep_langs: [], keep_ids: [], merge_versions: true, force_include_ids: [], force_exclude_ids: [], rename_overrides: {}, merge_pick: 'best',
    merge_enabled: false, merge_role: '', merge_pair_task_id: 0,
    merge_output_dir: '', merge_cloud_temp_parent_id: '0',
    merge_cloud_temp_parent_path: '', merge_sources: [],
    merge_main_options: null, merge_main_loading: false,
    enabled: true,
    cron_enabled: true,
    unzip_enabled: false, unzip_password: '',
    task_type: tt, parsed_once: false, movie_files: [],
    movie_tree: [], movie_sel: {},
    share_ctx: null, share_stack: [{id: '0', name: '根目录'}], share_folders: [],
    share_err: '', preview: null, sample_file: '', mapping: '',
    _finalItems: null,
    scrape_enabled: false, scrape_category: tt === 'variety' ? 'variety' : '', scrape_tmdb_id: 0,
    scrape_tmdb_kind: '', scrape_tmdb_title: '', scrape_tmdb_year: '',
    scrape_tmdb_poster: '', scrape_overwrite: true, scrape_thumb: true,
    scrape_trace: false, scrape_trace_count: 10,
    scrape_meta_id: 0, scrape_season: -1,
    scrape_seasons: [], scrape_seasons_tid: 0,
    scrape_seasons_loading: false, scrape_seasons_err: '',
    scrape_results: [], scrape_query: '', scrape_err: '', scrape_searching: false,
  };
}

function openTaskFormPrefilled(opts){
  opts = opts || {};
  var m = $('transferModal');
  if(!m) return;
  m.classList.add('active');
  var dlg = m.querySelector('.modal');
  if(dlg) dlg.style.transform = '';
  if(typeof trBindDrag === 'function') trBindDrag();
  trStopListTimer();
  trStopDetailTimers();
  var f = trDefaultForm(opts.task_type);
  f.task_type = (String(opts.task_type || '') === 'movie') ? 'movie'
    : (String(opts.task_type || '') === 'variety' ? 'variety' : 'series');
  f.scrape_category = (f.task_type === 'movie') ? 'movie'
    : (f.task_type === 'variety' ? 'variety' : 'tv');
  f.name = String(opts.name || '');
  f.drive = String(opts.drive || 'quark');
  f.share_url = String(opts.share_url || '');
  f.share_code = String(opts.share_code || '');
  if(!f.target_folder) f.target_folder = trCleanFolderName(f.name);
  TR.form = f;
  TR.view = 'form';
  TR.editId = null;
  renderTaskForm();
  var body = $('transferBody');
  if(body) body.scrollTop = 0;   // 已开着表单时也回到顶部，避免停在旧位置
  function markTargetAuto(){
    var tf = $('trTargetFolder');
    if(tf){
      tf.dataset.auto = f.name ? '1' : '';
      tf.dataset.manual = '';
    }
  }
  markTargetAuto();
  trAutoResolve();
  loadMediaLibraries(function(){
    if(TR.view === 'form'){
      // 先收集用户已经输入的内容，避免媒体库晚到把整表重绘成旧值
      collectForm();
      renderTaskForm();
      markTargetAuto();
    }
  });
}

function openTaskForm(taskId, kind){
  trStopDetailTimers();
  TR.view = 'form';
  TR.editId = taskId || null;
  // 每次打开表单递增 token：慢请求返回时不能覆盖后来打开的表单
  TR.formToken = (TR.formToken || 0) + 1;
  var formToken = TR.formToken;
  // 新建任务由三选一弹窗决定类型；编辑时按任务类型固定
  var isMovie = (kind === 'movie');
  var isVariety = (kind === 'variety');
  if(!taskId){
    TR.form = trDefaultForm(kind);
    TR.form.task_type = isMovie ? 'movie' : (isVariety ? 'variety' : 'series');
    TR.form.scrape_category = isMovie ? 'movie' : (isVariety ? 'variety' : 'tv');
    TR.listTab = isMovie ? 'movie' : (isVariety ? 'variety' : 'series');
    renderTaskForm();
    loadMediaLibraries(function(){ if(TR.view === 'form'){ collectForm(); renderTaskForm(); } });
    return;
  }
  if(isMovie){
    trApi('GET', 'api/movie-tasks/tasks/' + taskId).then(function(res){
      if(formToken !== TR.formToken || TR.view !== 'form') return;
      if(!res.ok){ showToast('读取任务失败：' + trMsg(res), 'danger'); TR.view = 'list'; loadTransferTasks(); return; }
      var t = res.data || {};
      var f = trDefaultForm('movie');
      f.id = t.id; f.task_type = 'movie';
      f.name = t.name || ''; f.drive = t.drive || 'quark';
      f.share_url = t.share_url || ''; f.share_code = t.share_code || '';
      f.cloud_parent_id = t.cloud_parent_id || '0';
      f.cloud_parent_path = t.cloud_parent_path || '根目录';
      f.target_folder = trCleanFolderName(t.target_folder || '');
      f.local_parent = t.local_parent || '';
      f.download_local = (t.download_local === undefined || t.download_local === null) ? true : !!t.download_local;
      f.save_mode = (t.save_mode === 'incremental') ? 'incremental' : 'full';
      f.other_enabled = !!t.other_enabled;
      f.other_cloud_drive = t.other_cloud_drive || '';
      f.other_cloud_parent_id = t.other_cloud_parent_id || '0';
      f.other_cloud_parent_path = t.other_cloud_parent_path || '';
      f.other_save_mode = (t.other_save_mode === 'incremental') ? 'incremental' : 'full';
      f.media_library_guid = t.media_library_guid || '';
      f.media_library_name = t.media_library_name || '';
      f.parsed_once = true;
      trLoadScrapeFields(f, t);
      try{
        var mf = typeof t.movie_files === 'string' ? JSON.parse(t.movie_files || '[]') : t.movie_files;
        f.movie_files = Array.isArray(mf) ? mf : [];
      }catch(e){ f.movie_files = []; }
      f.movie_sel = {};
      f.movie_files.forEach(function(x){
        if(!x || !x.id) return;
        f.movie_sel[x.id] = {
          id: x.id, name: x.name || '', new_name: x.new_name || '',
          size: x.size || 0, path: x.path || '',
          tmdb_id: Number(x.tmdb_id || 0) || 0,
          tmdb_title: x.tmdb_title || '', tmdb_year: x.tmdb_year || '',
          tmdb_poster: x.tmdb_poster || ''
        };
      });
      TR.form = f;
      renderTaskForm();
      loadMediaLibraries(function(){ if(TR.view === 'form'){ collectForm(); renderTaskForm(); } });
      trAutoResolveMovie();
    });
    return;
  }
  trApi('GET', 'api/transfer/tasks/' + taskId).then(function(res){
    if(formToken !== TR.formToken || TR.view !== 'form') return;
    if(!res.ok){ showToast('读取任务失败：' + trMsg(res), 'danger'); TR.view = 'list'; loadTransferTasks(); return; }
    var t = res.data;
    var f = trDefaultForm(t.task_type);
    f.id = t.id;
    f.name = t.name || '';
    f.drive = t.drive || 'quark';
    f.share_url = t.share_url || '';
    f.share_code = t.share_code || '';
    f.cron = t.cron || '';
    f.cron_enabled = (t.cron_enabled === undefined || t.cron_enabled === null) ? true : !!t.cron_enabled;
    f.source_folder_id = t.source_folder_id || '0';
    f.source_folder_name = t.source_folder_name || '根目录';
    f.source_folder_path = t.source_folder_path || t.source_folder_name || '根目录';
    f.recursive = !!t.recursive;
    f.unzip_enabled = !!t.unzip_enabled;
    f.unzip_password = t.unzip_password || '';
    f.cloud_parent_id = t.cloud_parent_id || '0';
    f.cloud_parent_path = t.cloud_parent_path || '根目录';
    f.local_parent = t.local_parent || '';
    f.download_local = (t.download_local === undefined || t.download_local === null) ? true : !!t.download_local;
    f.save_mode = (t.save_mode === 'incremental') ? 'incremental' : 'full';
    f.other_enabled = !!t.other_enabled;
    f.other_cloud_drive = t.other_cloud_drive || '';
    f.other_cloud_parent_id = t.other_cloud_parent_id || '0';
    f.other_cloud_parent_path = t.other_cloud_parent_path || '';
    f.other_save_mode = (t.other_save_mode === 'incremental') ? 'incremental' : 'full';
    f.cloud_join_target = (t.cloud_join_target === undefined || t.cloud_join_target === null) ? true : !!t.cloud_join_target;
    f.local_join_target = (t.local_join_target === undefined || t.local_join_target === null) ? true : !!t.local_join_target;
    f.target_folder = trCleanFolderName(t.target_folder || '');
    f.lang_folder_enabled = !!t.lang_folder_enabled;
    f.lang_folder_name = t.lang_folder_name || '国语';
    f.season_folder_enabled = !!t.season_folder_enabled;
    f.season_folder_name = t.season_folder_name || 'S01';
    var flt = t.filter || {};
    var fltSuffix = Array.isArray(flt.suffixes) ? flt.suffixes.join(',') : (flt.suffixes || '');
    var fltMode = (flt.suffix_mode === 'exclude') ? 'exclude' : (flt.suffix_mode === 'include' ? 'include' : 'include');
    var fltEx = (flt.suffixes_exclude != null) ? flt.suffixes_exclude : TR_DEFAULT_EXCLUDE_SUFFIX;
    var fltInc = (flt.suffixes_include != null) ? flt.suffixes_include : ((fltMode === 'include') ? fltSuffix : '');
    f.filter = {
      mtime: !!(flt.mtime_after || flt.mtime_before),
      mtime_after: flt.mtime_after || '', mtime_before: flt.mtime_before || '',
      suffix: !!fltSuffix,
      suffix_mode: fltMode,
      suffixes: fltSuffix,
      suffixes_exclude: fltEx,
      suffixes_include: fltInc,
      episode: !!(flt.episode_min || flt.episode_max),
      episode_min: flt.episode_min == null ? '' : flt.episode_min,
      episode_max: flt.episode_max == null ? '' : flt.episode_max,
      name: !!flt.name_pattern, name_pattern: flt.name_pattern || '',
      size: !!(flt.size_min_mb || flt.size_max_mb),
      size_min_mb: flt.size_min_mb == null ? '' : flt.size_min_mb,
      size_max_mb: flt.size_max_mb == null ? '' : flt.size_max_mb,
    };
    f.rename_rule = t.rename_rule || '';
    f.rename_repl = t.rename_repl || '';
    f.rename_full = !!t.rename_full;
    f.rename_mode = (String(t.rename_mode || '').toLowerCase() === 'regex') ? 'regex' : 'smart';
    f.episode_regex = t.episode_regex || t.rename_rule || '';
    if(TR_PRESET_EPISODE_LEGACY.indexOf(f.episode_regex) >= 0){
      f.episode_regex = TR_PRESET_EPISODE.rule;
      f.rename_rule = TR_PRESET_EPISODE.rule;
    }
    var oldRepl = String(f.rename_repl || '').trim();
    if(f.task_type === 'variety'){
      if(trIsOldVarietyRepl(oldRepl)){
        f.rename_repl = TR_PRESET_VARIETY.repl;
      }
    } else if(!oldRepl || /\{(?:task|title|season|episode|year)/.test(oldRepl)){
      f.rename_repl = TR_PRESET_EPISODE_LEGACY_REPL;
    }
    f.rename_enabled = !!t.rename_rule;
    f.media_library_guid = t.media_library_guid || '';
    f.media_library_name = t.media_library_name || '';
    f.task_type = (String(t.task_type || '') === 'movie') ? 'movie'
      : (String(t.task_type || '') === 'variety' ? 'variety' : 'series');
    f.parsed_once = !!t.parsed_once;
    trLoadScrapeFields(f, t);
    try{
      var mf = typeof t.movie_files === 'string' ? JSON.parse(t.movie_files || '[]') : t.movie_files;
      f.movie_files = Array.isArray(mf) ? mf : [];
    }catch(e){ f.movie_files = []; }
    f.movie_sel = {};
    f.movie_files.forEach(function(x){
      if(!x || !x.id) return;
      f.movie_sel[x.id] = {
        id: x.id, name: x.name || '', new_name: x.new_name || '',
        size: x.size || 0, path: x.path || '',
        tmdb_id: Number(x.tmdb_id || 0) || 0,
        tmdb_title: x.tmdb_title || '', tmdb_year: x.tmdb_year || '',
        tmdb_poster: x.tmdb_poster || ''
      };
    });
    f.enabled = !!t.enabled;
    f.mapping = t.mapping || '';
    f.keep_langs = (function(v){
      if(Array.isArray(v)) return v;
      try{ var x = JSON.parse(v || '[]'); return Array.isArray(x) ? x : []; }catch(e){ return []; }
    })(t.keep_langs);
    f.keep_ids = (function(v){
      if(Array.isArray(v)) return v;
      try{ var x = JSON.parse(v || '[]'); return Array.isArray(x) ? x : []; }catch(e){ return []; }
    })(t.keep_ids);
    f.force_include_ids = (function(v){
      if(Array.isArray(v)) return v;
      try{ var x = JSON.parse(v || '[]'); return Array.isArray(x) ? x : []; }catch(e){ return []; }
    })(t.force_include_ids);
    f.force_exclude_ids = (function(v){
      if(Array.isArray(v)) return v;
      try{ var x = JSON.parse(v || '[]'); return Array.isArray(x) ? x : []; }catch(e){ return []; }
    })(t.force_exclude_ids);
    f.rename_overrides = (t.rename_overrides && typeof t.rename_overrides === 'object')
      ? t.rename_overrides : {};
    f.merge_pick = (String(t.merge_pick || '').toLowerCase() === 'worst') ? 'worst' : 'best';
    f.merge_versions = (t.merge_versions === undefined || t.merge_versions === null)
      ? true : !!t.merge_versions;
    f.merge_enabled = !!t.merge_enabled;
    f.merge_role = (t.merge_role === 'main') ? 'main' : '';
    f.merge_pair_task_id = 0;
    f.merge_output_dir = t.merge_output_dir || '';
    f.merge_cloud_temp_parent_id = String(t.merge_cloud_temp_parent_id || '0');
    f.merge_cloud_temp_parent_path = t.merge_cloud_temp_parent_path || '';
    f.merge_sources = (Array.isArray(t.merge_sources) ? t.merge_sources : [])
      .map(trMergeSourceFromServer);
    var _legacySub = (t.merge_role === 'sub');
    if(_legacySub){
      // 旧的副任务方式已下线：打开时按普通任务处理
      f.merge_enabled = false;
      f.merge_role = '';
      f.merge_output_dir = '';
      f.merge_cloud_temp_parent_id = '0';
      f.merge_cloud_temp_parent_path = '';
    }
    TR.form = f;
    renderTaskForm();
    if(_legacySub){
      showToast('旧「副音轨任务」方式已下线，请在主任务的「音轨合并设置」里添加副音轨链接', 'warning');
    }
    loadMediaLibraries(function(){ if(TR.view === 'form') renderTaskForm(); });
    trAutoResolve();
  });
}

function trUpdateFilterDots(){
  var box = $('transferBody');
  if(!box) return;
  var on = {
    name: !!trVal('trNamePat'),
    episode: !!(trVal('trEpMin') || trVal('trEpMax')),
    mtime: !!trVal('trAfter'),
    suffix: !!trVal('trSuffixes'),
    size: !!(trVal('trSizeMin') || trVal('trSizeMax'))
  };
  box.querySelectorAll('.tr-filter-item').forEach(function(el){
    var dot = el.querySelector('.tr-filter-dot');
    if(!dot) return;
    dot.classList.toggle('on', !!on[el.getAttribute('data-filter')]);
  });
}

function trFilterHtml(f, prefix){
  f = f || (TR.form && TR.form.filter) || {};
  var p = prefix || 'tr';
  var fid = function(n){ return p + n; };
  var suffixMode = (f.suffix_mode === 'include') ? 'include' : 'exclude';
  var isVariety = (TR.form && TR.form.task_type === 'variety');
  return '<div class="tr-checkline">'
    + '<button type="button" class="btn primary" id="' + fid('FilterPreviewBtn') + '" style="margin-right:10px">自动过滤预览</button>'
    + '<span class="tr-filter-item" data-filter="name">文件名<span class="tr-filter-dot"></span></span>'
    + (isVariety ? '' : '<span class="tr-filter-item" data-filter="episode">集数<span class="tr-filter-dot"></span></span>')
    + '<span class="tr-filter-item" data-filter="mtime">时间<span class="tr-filter-dot"></span></span>'
    + '<span class="tr-filter-item" data-filter="suffix">后缀<span class="tr-filter-dot"></span></span>'
    + '<span class="tr-filter-item" data-filter="size">大小<span class="tr-filter-dot"></span></span>'
    + '</div>'
    + '<div class="tr-grid">'
    + '<div class="tr-field"><label>文件名正则<span class="tr-label-tip">（如果仅想保存文件名含有特殊字段如 4K 的文件，填入4K即可）</span></label><input id="' + fid('NamePat') + '" class="tr-input" value="' + esc(f.name_pattern || '') + '" placeholder="^S\\d+.*\\.mkv$"></div>'
    + (isVariety ? '' : '<div class="tr-field"><label>集数范围</label><div style="display:flex;gap:6px"><input id="' + fid('EpMin') + '" class="tr-input" value="' + esc(f.episode_min == null ? '' : f.episode_min) + '" placeholder="最小"><input id="' + fid('EpMax') + '" class="tr-input" value="' + esc(f.episode_max == null ? '' : f.episode_max) + '" placeholder="最大"></div></div>')
    + '<div style="grid-column:span 2;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:14px;align-items:flex-start">'
    + '<div style="display:flex;gap:14px;align-items:flex-start;min-width:0">'
    + '<div class="tr-field" style="flex:1;min-width:0"><label>创建时间/修改时间 <span class="tr-hint" style="font-weight:400;margin-left:6px">该日期当天及之后</span></label><span class="tr-date-wrap"><input id="' + fid('After') + '" class="tr-input" type="date" value="' + esc(f.mtime_after || '') + '"><span class="tr-date-clear-wrap"><button type="button" class="tr-date-clear btn primary" id="' + fid('DateClear') + '" title="清空日期">清空</button></span><button type="button" class="tr-date-pick" id="' + fid('DatePick') + '" title="选择日期">📅</button></span></div>'
    + '<div class="tr-field" style="flex:1;min-width:0"><label>文件大小</label><div style="display:flex;gap:6px;align-items:center"><span class="tr-size-wrap"><input id="' + fid('SizeMin') + '" class="tr-input" value="' + esc(f.size_min_mb == null ? '' : f.size_min_mb) + '" placeholder="最小"><span class="tr-size-unit">MB</span></span><span class="tr-size-wrap"><input id="' + fid('SizeMax') + '" class="tr-input" value="' + esc(f.size_max_mb == null ? '' : f.size_max_mb) + '" placeholder="最大"><span class="tr-size-unit">MB</span></span></div></div>'
    + '</div>'
    + '<div class="tr-field" style="min-width:0"><label style="position:relative;font-weight:400;color:#000"><span style="visibility:hidden">后缀</span><span style="position:absolute;left:0;top:50%;transform:translateY(-50%);display:flex;align-items:center;gap:6px"><button type="button" class="tr-suffix-btn ' + (suffixMode === 'exclude' ? 'active' : '') + '" id="' + fid('SuffixExclude') + '">后缀（排除）</button><button type="button" class="tr-suffix-btn ' + (suffixMode === 'include' ? 'active' : '') + '" id="' + fid('SuffixInclude') + '">后缀（仅允许）</button></span></label><div class="tr-suffix-input-wrap"><input id="' + fid('Suffixes') + '" class="tr-input" value="' + esc(suffixMode === 'include' ? (f.suffixes_include || '') : (f.suffixes_exclude || '')) + '" placeholder=""><span class="tr-suffix-hint">逗号分隔</span></div></div>'
    + '</div>'
    + '</div>';
}

function trRenameHtml(f, prefix){
  f = f || TR.form || {};
  var p = prefix || 'tr';
  var fid = function(n){ return p + n; };
  return '<div style="display:flex;gap:8px;margin-bottom:10px">'
    + '<button type="button" class="btn ' + (f.rename_mode === 'regex' ? '' : 'primary') + '" id="' + fid('ModeSmart') + '" style="flex:1">默认正则</button>'
    + '<button type="button" class="btn ' + (f.rename_mode === 'regex' ? 'primary' : '') + '" id="' + fid('ModeRegex') + '" style="flex:1">手动正则</button>'
    + '</div>'
    + '<div id="' + fid('RegexFields') + '">'
    + '<div class="tr-grid">'
    + '<div class="tr-field"><label>提取正则</label><input id="' + fid('EpisodeRegex') + '" class="tr-input" value="' + esc(f.episode_regex || '') + '" placeholder="(\\d+)"' + ((f.rename_enabled && f.rename_mode === 'regex') ? '' : ' disabled') + '></div>'
    + '<div class="tr-field"><label>重命名正则</label><input id="' + fid('RenameRepl') + '" class="tr-input" value="' + esc(f.rename_repl || '') + '"' + (f.rename_enabled ? '' : ' disabled') + '></div>'
    + '</div>'
    + '</div>'
    + (p === 'tr' ? '<div class="tr-hint" id="trRenameHint" style="margin-top:8px"></div>' : '')
    + '<div style="margin-top:8px;display:flex;align-items:center;gap:8px"><button class="btn primary" id="' + fid('RegexHelp') + '">如何获取正则</button><button class="btn primary" id="' + fid('MappingBtn') + '" style="margin-left:auto"' + (f.rename_enabled ? '' : ' disabled') + '>映射表</button><button class="btn primary" id="' + fid('PreviewBtn') + '">预览</button></div>';
}

function trCloneFilter(src){
  var f = src || {};
  var def = TR_DEFAULT_EXCLUDE_SUFFIX;
  return {
    mtime: !!f.mtime,
    mtime_after: f.mtime_after || '',
    mtime_before: f.mtime_before || '',
    suffix: f.suffix !== false,
    suffix_mode: f.suffix_mode === 'include' ? 'include' : 'exclude',
    suffixes: f.suffixes || def,
    suffixes_exclude: (f.suffixes_exclude == null ? def : f.suffixes_exclude),
    suffixes_include: f.suffixes_include || '',
    episode: !!f.episode,
    episode_min: f.episode_min == null ? '' : f.episode_min,
    episode_max: f.episode_max == null ? '' : f.episode_max,
    name: !!f.name,
    name_pattern: f.name_pattern || '',
    size: !!f.size,
    size_min_mb: f.size_min_mb == null ? '' : f.size_min_mb,
    size_max_mb: f.size_max_mb == null ? '' : f.size_max_mb
  };
}

function trShareSummaryHtml(){
  var f = TR.form || {};
  var path = String(f.source_folder_path || f.source_folder_name || '根目录').trim() || '根目录';
  var rec = f.recursive !== false;
  var tip = f.share_ctx ? '点「解析链接」可重新选择来源文件夹'
                        : '未解析时使用分享根目录；点「解析链接」可选择来源文件夹';
  return '<div class="tr-src-summary">'
    + '<span>来源目录：<b title="' + esc(path) + '">' + esc(path) + '</b></span>'
    + '<span>扫描方式：<b>' + (rec ? '递归扫描子文件夹' : '仅当前目录') + '</b></span>'
    + '<span class="tr-hint">' + esc(tip) + '</span>'
    + '</div>'
    + '<div style="margin-top:8px;background:#fafcff;border:1px solid #eef2f7;border-radius:8px;padding:8px 10px">'
    + '<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">'
    + '<label style="display:inline-flex;align-items:center;gap:6px;margin:0;font-size:12.5px;color:#222;cursor:pointer;white-space:nowrap">'
    + '<input type="checkbox" id="trUnzipEnabled"' + (f.unzip_enabled ? ' checked' : '') + '> 自动解压 ZIP（需 SVIP）</label>'
    + '<input id="trUnzipPassword" class="tr-input" style="width:220px;flex:0 0 220px" maxlength="60" value="' + esc(f.unzip_password || '') + '" placeholder="解压密码"' + (f.unzip_enabled ? '' : ' disabled') + '>'
    + '<span style="font-size:11px;color:#999;margin-left:auto">留空表示压缩包没有密码</span>'
    + '</div>'
    + '<div style="font-size:11px;color:#999;line-height:1.6;margin-top:6px">勾选后先把分享里的压缩包转存到网盘并云解压，再用包内文件参与过滤和重命名；解压成功后删除原压缩包。</div>'
    + '</div>';
}

function trShareBrowserHtml(){
  var f = TR.form;
  if(!f.share_ctx){
    return '<div class="tr-hint"' + (f.share_err ? ' style="color:#cf1322"' : '') + '>'
      + (f.share_err ? '解析失败：' + esc(f.share_err)
                     : '不解析时默认使用分享根目录（当前选择：' + esc(f.source_folder_name || '根目录') + '）；点「解析链接」可重新选择来源文件夹。')
      + '</div>';
  }
  var stack = f.share_stack || [];
  var cur = stack[stack.length - 1] || {id: '0', name: '根目录'};
  var crumbs = stack.map(function(x, i){
    return '<button class="btn" style="padding:2px 7px;font-size:11px" data-share-jump="' + i + '">' + esc(x.name) + '</button>';
  }).join('<span style="color:#bbb">›</span>');
  var rows = '';
  (f.share_folders || []).forEach(function(x){
    rows += '<div class="tr-dir-row">'
      + '<span class="tr-dir-name" data-share-enter="' + esc(x.id) + '" data-share-name="' + esc(x.name) + '">📁 ' + esc(x.name) + '</span>'
      + '<button class="btn" data-share-pick="' + esc(x.id) + '" data-share-name="' + esc(x.name) + '">选此目录</button>'
      + '</div>';
  });
  if(!rows) rows = '<div class="tr-hint" style="padding:10px">（当前目录没有子文件夹）</div>';
  return (f.share_err ? '<div class="tr-hint" style="color:#cf1322;margin-bottom:6px">解析失败：' + esc(f.share_err) + '</div>' : '')
    + '<div class="tr-path" style="margin-bottom:8px;flex-wrap:wrap">'
    + '<button class="btn" data-share-root="1" style="padding:3px 8px;font-size:11px">根目录</button>'
    + (stack.length > 1 ? '<button class="btn" data-share-up="1" style="padding:3px 8px;font-size:11px">上一级</button>' : '')
    + '<span style="font-size:11.5px;color:#999">' + crumbs + '</span>'
    + '<span style="margin-left:auto;font-size:11.5px;color:#666">当前选择：<b>' + esc(f.source_folder_name || '根目录') + '</b></span>'
    + '<button class="btn primary" data-share-pick="' + esc(cur.id) + '" data-share-name="' + esc(cur.name) + '">选当前目录</button>'
    + '</div>'
    + '<div class="tr-dir-list">' + rows + '</div>'
    + '<div style="margin-top:8px"><label class="tr-hint"><input type="checkbox" id="trRecursive"' + (f.recursive ? ' checked' : '') + '> 递归扫描子文件夹（不勾选只处理当前目录的直接文件）</label></div>';
}

function trPreviewHtml(){
  var p = TR.form.preview;
  if(!p) return '';
  if(p.error){
    return '<div class="tr-preview"><div class="tr-preview-note" style="color:#cf1322">预览失败：' + esc(zhText(p.error)) + '</div></div>';
  }
  var rows = '';
  (p.items || []).forEach(function(x){
    rows += '<tr><td>' + esc(x.name) + '</td><td>' + esc(x.new_name || x.name) + '</td><td>' + (x.episode == null ? '—' : x.episode) + '</td><td class="' + (x.keep ? 'tr-keep' : 'tr-skip') + '">' + (x.keep ? '命中' : '跳过') + (x.reason ? ' · ' + esc(x.reason) : '') + '</td><td>' + fmtSize(x.size) + '</td><td>' + trTime((x.mtime || 0) / 1000) + '</td></tr>';
  });
  var zipErr = '';
  (p.zip_errors || []).forEach(function(x){
    zipErr += '<div class="tr-preview-note" style="color:#cf1322">压缩包读取失败：' + esc(x.name || '') + '（' + esc(zhText(x.error || '')) + '）</div>';
  });
  if((p.zip_skipped || []).length){
    zipErr += '<div class="tr-preview-note" style="color:#ad6800">另有 ' + (p.zip_skipped || []).length
      + ' 个压缩包未读取（包名集数范围不匹配，已跳过），执行任务时也不会处理。</div>';
  }
  return '<div class="tr-preview"><div class="tr-preview-note">共扫描 ' + (p.scanned || p.total || 0) + ' 个，命中 ' + (p.matched || 0) + ' 个，下面展示前 ' + (p.items || []).length + ' 个</div>'
    + zipErr
    + '<table><thead><tr><th>原名</th><th>新名</th><th>集数</th><th>结果</th><th>大小</th><th>修改时间</th></tr></thead><tbody>' + rows + '</tbody></table></div>';
}

function trLibOptions(){
  var f = TR.form;
  var html = '<option value="">不刷新</option>';
  (TR.libraries || []).forEach(function(x){
    html += '<option value="' + esc(x.guid) + '" data-name="' + esc(x.name) + '"' + (f.media_library_guid === x.guid ? ' selected' : '') + '>' + esc(x.name) + '</option>';
  });
  return html;
}

function trRegexPresetValue(f){
  if(!f) return 'custom';
  if(f.episode_regex === TR_PRESET_EPISODE.rule) return 'episode';
  if(f.episode_regex === TR_PRESET_DATE.rule) return 'date';
  return 'custom';
}

function trWeekdayName(d){
  return ({0:'日',1:'一',2:'二',3:'三',4:'四',5:'五',6:'六',7:'日'})[d] || '';
}

function trParseCron(expr){
  var parts = String(expr || '').trim().split(/\s+/);
  if(parts.length !== 5) return null;
  if(parts[2] !== '*' || parts[3] !== '*') return null;
  var minute = parseInt(parts[0], 10);
  var hour = parseInt(parts[1], 10);
  if(isNaN(minute) || isNaN(hour) || minute < 0 || minute > 59 || hour < 0 || hour > 23) return null;
  var week = parts[4];
  if(week === '*') return {mode:'daily', hour:hour, minute:minute, days:[]};
  if(week === '1-5') return {mode:'weekdays', hour:hour, minute:minute, days:[1,2,3,4,5]};
  var days = [];
  var ok = true;
  week.split(',').forEach(function(x){
    var n = parseInt(x, 10);
    if(isNaN(n) || n < 0 || n > 7){ ok = false; return; }
    if(n === 7) n = 0;
    if(days.indexOf(n) < 0) days.push(n);
  });
  if(!ok || !days.length) return null;
  return {mode:'custom', hour:hour, minute:minute, days:days};
}

function trScheduleDesc(expr){
  var s = trParseCron(expr);
  if(!s) return expr ? ('自定义定时：' + expr) : '未设置定时，仅手动运行';
  function p(n){ return n < 10 ? '0' + n : '' + n; }
  var t = p(s.hour) + ':' + p(s.minute);
  if(s.mode === 'daily') return '每天 ' + t + ' 自动进行任务';
  if(s.mode === 'weekdays') return '每周一至周五 ' + t + ' 自动进行任务';
  var names = s.days.map(function(d){ return trWeekdayName(d); });
  if(names.length === 1) return '每周' + names[0] + ' ' + t + ' 自动进行任务';
  return '每' + names.map(function(n){ return '周' + n; }).join('、') + ' ' + t + ' 自动进行任务';
}

function trTimeText(n, unit){
  return (n < 10 ? '0' + n : '' + n) + unit;
}

function trUpdateTimeCols(){
  var s = TR.schedule;
  if(!s) return;
  function setCol(id, max, val, unit){
    var el = $(id);
    if(!el) return;
    var n = max + 1;
    var prev = el.querySelector('.tr-time-prev');
    var cur = el.querySelector('.tr-time-cur');
    var next = el.querySelector('.tr-time-next');
    if(prev) prev.textContent = trTimeText((val - 1 + n) % n, unit);
    if(cur) cur.innerHTML = '<span class="tr-time-num">' + trTimeText(val, '') + '</span><span class="tr-time-unit">' + unit + '</span>';
    if(next) next.textContent = trTimeText((val + 1) % n, unit);
  }
  setCol('trHourCol', 23, s.hour, '时');
  setCol('trMinuteCol', 59, s.minute, '分');
}

function trBindTimeWheel(el, key){
  if(!el) return;
  var acc = 0;
  el.onwheel = function(ev){
    ev.preventDefault();
    var dy = ev.deltaY;
    if(ev.deltaMode === 1) dy *= 16;
    else if(ev.deltaMode === 2) dy *= 100;
    if((acc > 0 && dy < 0) || (acc < 0 && dy > 0)) acc = 0;
    acc += dy;
    var step = 80;
    var max = key === 'hour' ? 23 : 59;
    var n = max + 1;
    var steps = Math.floor(Math.abs(acc) / step);
    if(steps < 1) return;
    steps = Math.min(steps, 3);
    var dir = acc > 0 ? 1 : -1;
    acc -= dir * steps * step;
    if(acc > 2000) acc = 2000;
    if(acc < -2000) acc = -2000;
    TR.schedule[key] = (TR.schedule[key] + dir * steps + n * steps) % n;
    trUpdateTimeCols();
    var cur = el.querySelector('.tr-time-cur');
    if(cur){
      cur.classList.remove('tick');
      void cur.offsetWidth;
      cur.classList.add('tick');
    }
  };
}

function trBuildTimeCols(){
  var hc = $('trHourCol'), mc = $('trMinuteCol');
  if(!hc || !mc || !TR.schedule) return;
  hc.innerHTML = '<div class="tr-time-prev"></div><div class="tr-time-cur"></div><div class="tr-time-next"></div>';
  mc.innerHTML = '<div class="tr-time-prev"></div><div class="tr-time-cur"></div><div class="tr-time-next"></div>';
  trBindTimeWheel(hc, 'hour');
  trBindTimeWheel(mc, 'minute');
  trUpdateTimeCols();
}

function trRenderScheduleModal(){
  var s = TR.schedule;
  if(!s) return;
  document.querySelectorAll('#trScheduleModal .tr-sched-tab').forEach(function(b){
    b.classList.toggle('active', b.getAttribute('data-mode') === s.mode);
  });
  var de = $('trSchedDays');
  if(de) de.classList.toggle('show', s.mode === 'custom');
  document.querySelectorAll('#trScheduleModal .tr-sched-day').forEach(function(b){
    var d = Number(b.getAttribute('data-day'));
    b.classList.toggle('active', s.days.indexOf(d) >= 0);
  });
  var er = $('trScheduleErr');
  if(er) er.textContent = '';
}

function trScheduleHintText(f){
  if(!f) return '';
  if(!f.enabled) return '当前任务已停用，自动定时不会触发；可在列表点「启用」恢复。';
  if(f.cron_enabled === false || f.cron_enabled === 0){
    return String(f.cron || '').trim()
      ? '已关闭定时，任务改为仅手动运行；之前设置的定时会保留，重新勾选即可恢复。'
      : '已关闭定时，任务仅手动运行。';
  }
  if(!String(f.cron || '').trim()) return '尚未设置定时，点「设置定时」配置；未设置时仅手动运行。';
  return '按已设置的定时自动运行；取消勾选「启用定时」后改为仅手动运行，定时设置会保留。';
}

function openScheduleModal(opts){
  var custom = !!(opts && typeof opts === 'object'
    && Object.prototype.hasOwnProperty.call(opts, 'cron'));
  var currentCron = '';
  if(custom){
    currentCron = String(opts.cron || '');
    TR.scheduleOnSave = (typeof opts.onSave === 'function') ? opts.onSave : null;
  } else {
    collectForm();
    var f = TR.form;
    if(!f) return;
    currentCron = f.cron || '';
    TR.scheduleOnSave = function(expr){
      f.cron = expr;
      f.cron_enabled = true;
      var st = $('trScheduleText');
      if(st) st.value = trScheduleDesc(expr);
      var ce = $('trScheduleEnabled');
      if(ce) ce.checked = true;
      var hint = $('trScheduleHint');
      if(hint) hint.textContent = trScheduleHintText(f);
    };
  }
  var parsed = trParseCron(currentCron);
  TR.schedule = {
    mode: parsed ? parsed.mode : 'daily',
    hour: parsed ? parsed.hour : 23,
    minute: parsed ? parsed.minute : 30,
    days: parsed ? parsed.days.map(function(d){ return d === 0 ? 7 : d; }) : []
  };
  if(TR.schedule.mode === 'weekdays' && !TR.schedule.days.length){
    TR.schedule.days = [1,2,3,4,5];
  }
  trBuildTimeCols();
  trRenderScheduleModal();
  var m = $('trScheduleModal');
  if(!m) return;
  m.classList.add('active');
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
  document.querySelectorAll('#trScheduleModal .tr-sched-tab').forEach(function(b){
    b.onclick = function(){
      TR.schedule.mode = b.getAttribute('data-mode');
      trRenderScheduleModal();
    };
  });
  document.querySelectorAll('#trScheduleModal .tr-sched-day').forEach(function(b){
    b.onclick = function(){
      var d = Number(b.getAttribute('data-day'));
      var i = TR.schedule.days.indexOf(d);
      if(i >= 0) TR.schedule.days.splice(i, 1);
      else TR.schedule.days.push(d);
      trRenderScheduleModal();
    };
  });
  var sv = $('trScheduleSave');
  if(sv) sv.onclick = trSaveScheduleModal;
  var cc = $('trScheduleCancel');
  if(cc) cc.onclick = closeScheduleModal;
}

function closeScheduleModal(){
  var m = $('trScheduleModal');
  if(m) m.classList.remove('active');
}

function trSaveScheduleModal(){
  var s = TR.schedule;
  if(!s) return;
  if(s.mode === 'custom' && (!s.days || !s.days.length)){
    var er = $('trScheduleErr');
    if(er) er.textContent = '请至少选择一个星期';
    showToast('请至少选择一个星期', 'warning');
    return;
  }
  var week;
  if(s.mode === 'daily') week = '*';
  else if(s.mode === 'weekdays') week = '1-5';
  else {
    week = s.days.slice().sort(function(a, b){ return a - b; })
      .map(function(d){ return d === 7 ? 0 : d; }).join(',');
  }
  var expr = s.minute + ' ' + s.hour + ' * * ' + week;
  if(typeof TR.scheduleOnSave === 'function') TR.scheduleOnSave(expr);
  closeScheduleModal();
  showToast('定时已设置', 'success');
}

function trMovieTreeHtml(){
  var f = TR.form || {};
  var tree = f.movie_tree || [];
  if(!tree.length){
    if(f._resolvingKey){
      return '<div class="tr-movie-empty">正在解析链接，请稍候…</div>';
    }
    if(f.movie_err){
      return '<div class="tr-movie-empty" style="color:#cf1322">解析失败：' + esc(f.movie_err) + '<br>请检查链接或提取码</div>';
    }
    var mf = f.movie_files || [];
    if(mf.length){
      tree = mf.map(function(x){
        var p = String(x.path || '');
        return {id: x.id, name: x.name, is_dir: 0, size: x.size || 0,
                path: p, depth: p.split('/').filter(Boolean).length};
      });
    }else{
      return '<div class="tr-movie-empty">请点击上方「解析链接」，解析后在这里勾选要保存的文件</div>';
    }
  }
  var sel = f.movie_sel || {};
  var html = '';
  tree.forEach(function(it){
    var pad = Math.max(0, Number(it.depth) || 0) * 18;
    if(it.is_dir){
      html += '<div class="tr-mf-row dir" style="padding-left:' + (8 + pad) + 'px">'
        + '<span class="tr-mf-ico">📁</span>'
        + '<span class="tr-mf-name" title="' + esc(it.name) + '">' + esc(it.name) + '</span></div>';
      return;
    }
    var on = !!sel[it.id];
    var nm = on ? (sel[it.id].new_name || '') : '';
    var tid = on ? Number(sel[it.id].tmdb_id || 0) : 0;
    var stitle = on ? String(sel[it.id].tmdb_title || '') : '';
    var syear = on ? String(sel[it.id].tmdb_year || '') : '';
    var stt = tid ? ('已选 TMDB：' + stitle + (syear ? ' (' + syear + ')' : '')) : '为这部电影选择 TMDB 条目';
    html += '<div class="tr-mf-row" style="padding-left:' + (8 + pad) + 'px" data-id="' + esc(it.id) + '">'
      + '<input type="checkbox" class="tr-mf-chk"' + (on ? ' checked' : '') + '>'
      + '<span class="tr-mf-ico">' + fileTypeIcon(it.name, false) + '</span>'
      + '<span class="tr-mf-name" title="' + esc(it.name) + '">' + esc(it.name) + '</span>'
      + '<button type="button" class="btn tr-mf-scrape' + (tid ? ' active' : '') + '"'
      + ' data-id="' + esc(it.id) + '" title="' + esc(stt) + '"' + (on ? '' : ' hidden') + '>刮削</button>'
      + '<input type="text" class="tr-mf-input" value="' + esc(nm) + '"' + (on ? '' : ' hidden') + ' placeholder="重命名">'
      + '<span class="tr-mf-size">' + esc(fmtSize(Number(it.size) || 0)) + '</span>'
      + '</div>';
  });
  return html;
}

function bindMovieTree(){
  var f = TR.form;
  if(!f) return;
  document.querySelectorAll('#trMovieFiles .tr-mf-row[data-id]').forEach(function(row){
    var id = row.getAttribute('data-id');
    var chk = row.querySelector('.tr-mf-chk');
    var inp = row.querySelector('.tr-mf-input');
    var scrapeBtn = row.querySelector('.tr-mf-scrape');
    var item = null;
    (f.movie_tree || []).forEach(function(x){ if(String(x.id) === id) item = x; });
    if(!item) item = (f.movie_sel && f.movie_sel[id]) || {id: id, name: '', size: 0, path: ''};
    if(chk) chk.onchange = function(){
      if(this.checked){
        var def = String(f.name || '').trim();
        f.movie_sel[id] = {id: id, name: item.name || '', new_name: def,
                           size: item.size || 0, path: item.path || '',
                           tmdb_id: 0, tmdb_title: '', tmdb_year: '',
                           tmdb_poster: ''};
        if(inp){ inp.hidden = false; inp.value = def; }
        if(scrapeBtn){ scrapeBtn.hidden = false; scrapeBtn.classList.remove('active'); }
      }else{
        delete f.movie_sel[id];
        if(inp) inp.hidden = true;
        if(scrapeBtn) scrapeBtn.hidden = true;
      }
      trUpdateTargetHints();
    };
    if(inp) inp.oninput = function(){
      if(f.movie_sel[id]) f.movie_sel[id].new_name = this.value;
      trUpdateTargetHints();
    };
    if(scrapeBtn) scrapeBtn.onclick = function(ev){
      if(ev){ ev.preventDefault(); ev.stopPropagation(); }
      collectForm();
      if(!f.movie_sel || !f.movie_sel[id]){
        showToast('请先勾选这部电影', 'warning');
        return;
      }
      openTmdbPickForScrape(id);
    };
  });
}

function trMovieSelected(){
  var f = TR.form || {};
  var sel = f.movie_sel || {};
  var arr = [];
  Object.keys(sel).forEach(function(id){
    var it = sel[id];
    if(!it) return;
    var name = String(it.name || '');
    var dot = name.lastIndexOf('.');
    var ext = dot > 0 ? name.slice(dot + 1) : '';
    var base = String(it.new_name || '').trim();
    if(ext && base.toLowerCase().endsWith('.' + ext.toLowerCase())){
      base = base.slice(0, -(ext.length + 1));
    }
    var full = base + (ext ? '.' + ext : '');
    arr.push({id: id, name: name, new_name: base, full_name: full,
              size: it.size || 0, path: it.path || '',
              tmdb_id: Number(it.tmdb_id || 0) || 0,
              tmdb_title: String(it.tmdb_title || ''),
              tmdb_year: String(it.tmdb_year || ''),
              tmdb_poster: String(it.tmdb_poster || ''),
              scrape_meta_id: Number(it.scrape_meta_id || 0) || 0});
  });
  return arr;
}

function resolveMovieShare(){
  collectForm();
  var f = TR.form;
  if(!f.share_url){ showToast('请先填写分享链接', 'warning'); return; }
  var btn = $('trMovieResolveBtn');
  if(btn){ btn.disabled = true; btn.textContent = '解析中…'; }
  trApi('POST', 'api/transfer/movie/resolve', {
    drive: f.drive, share_url: f.share_url, share_code: f.share_code
  }).then(function(res){
    if(!res.ok){
      if(btn){ btn.disabled = false; btn.textContent = '解析链接'; }
      showToast('解析失败：' + trMsg(res), 'danger');
      return;
    }
    f.movie_tree = res.data.files || [];
    f.movie_sel = {};
    f.parsed_once = true;
    f.movie_err = '';
    f._resolveKey = trShareKey(f);
    renderTaskForm();
    showToast('解析完成：共 ' + f.movie_tree.length + ' 项', 'success');
  }).catch(function(e){
    if(btn){ btn.disabled = false; btn.textContent = '解析链接'; }
    showToast('解析失败：' + e, 'danger');
  });
}

function showYearWhy(){
  confirmAction(
    '<div style="line-height:1.9">'
    + '<p>电影经常有同名翻拍，比如：</p>'
    + '<p style="color:#666">倩女幽魂（1960 / 1987 / 2011）<br>小丑（2014 / 2019）</p>'
    + '<p>只靠文件名刮削时，飞牛无法判断是哪一部，容易配错海报、简介和演员。</p>'
    + '<p>目录名写成「影片名 (年份)」后，刮削会直接按「标题 + 年份」去 TMDB 匹配，识别准确率会高很多。</p>'
    + '<p style="color:#999;font-size:12.5px">这里的「查年份」只读取 TMDB 的年份，片名仍然用你填写的任务名。</p>'
    + '</div>',
    {title: '为什么要用「文件夹名 + 年份」', okText: '知道了', hideCancel: true});
}

function openTmdbPickChecked(){
  var btn = $('trYearPick');
  if(btn){ btn.disabled = true; btn.textContent = '检测中…'; }
  function restore(){
    if(btn){ btn.disabled = false; btn.textContent = '查年份'; }
  }
  function needSetup(msg){
    restore();
    if(msg) showToast(msg, 'warning');
    if(typeof openTmdbModal === 'function') openTmdbModal();
  }
  fetch('api/movie/config', {cache: 'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(cfg){
      if(!cfg || !cfg.configured){
        needSetup('请先填写 TMDB API Key');
        return null;
      }
      return fetch('api/movie/test', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: '{}'
      }).then(function(r){
        return r.json().catch(function(){ return {}; }).then(function(d){
          return {ok: r.ok, d: d};
        });
      });
    })
    .then(function(res){
      if(!res) return;
      if(!res.ok || !(res.d && res.d.ok)){
        var msg = 'TMDB 连接失败，请检查 API Key 或代理';
        try{
          var det = res.d && res.d.detail;
          if(det) msg = typeof det === 'string' ? det : (det.message || msg);
        }catch(e){}
        needSetup(msg);
        return;
      }
      restore();
      openTmdbPick();
    })
    .catch(function(){
      needSetup('TMDB 连接失败，请检查 API Key 或代理');
    });
}

function openTmdbPick(opts){
  opts = opts || {};
  collectForm();
  TR.tmdbPick = {
    mode: opts.mode === 'scrape' ? 'scrape' : 'year',
    fileId: opts.fileId || null,
    selected: null,
    results: []
  };
  TR.tmdbSeq = (TR.tmdbSeq || 0) + 1;
  var m = $('tmdbPickModal');
  if(!m) return;
  var titleEl = $('tmdbPickTitle');
  if(titleEl) titleEl.textContent = TR.tmdbPick.mode === 'scrape' ? '选择刮削影片' : '选择电影';
  var q = String(opts.query || TR.form.name || '').trim();
  var inp = $('tmdbPickQuery');
  if(inp) inp.value = q;
  var grid = $('tmdbPickGrid');
  if(grid) grid.innerHTML = '<div class="tmdb-pick-empty">输入片名后点击搜索</div>';
  m.classList.add('active');
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
  if($('tmdbPickSearch')) $('tmdbPickSearch').onclick = searchTmdbYear;
  if($('tmdbPickConfirm')) $('tmdbPickConfirm').onclick = trTmdbPickConfirm;
  if($('tmdbPickEditMeta')){
    $('tmdbPickEditMeta').onclick = trMoviePickEditMeta;
    $('tmdbPickEditMeta').style.display = TR.tmdbPick.mode === 'scrape' ? '' : 'none';
  }
  if(inp) inp.onkeydown = function(ev){
    if(ev.key === 'Enter'){ ev.preventDefault(); searchTmdbYear(); }
  };
  if(q) searchTmdbYear();
}

function trMovieScrapeQuery(it){
  var s = String((it && it.name) || '');
  s = s.replace(/\.[A-Za-z0-9]{1,8}$/, '');
  s = s.replace(/[\[\(（【][^\]\)）】]*[\]\)）】]/g, ' ');
  s = s.replace(/[\s._-]+(?:19|20)\d{2}[\s._-].*$/, ' ');
  s = s.replace(/[\s._-]+(?:4k|8k|2160p|1080p|720p|web[-_. ]?dl|webrip|bluray|blu[-_. ]?ray|bdrip|remux|h\.?26[45]|hevc|avc|aac|ac3|dts|国语|粤语|中英|双语|中字|蓝光|高清).*$/i, ' ');
  s = s.replace(/[\s._-]+/g, ' ').trim();
  return s || String((it && it.new_name) || '') || String(TR.form.name || '');
}

function openTmdbPickForScrape(id){
  collectForm();
  var it = TR.form && TR.form.movie_sel && TR.form.movie_sel[id];
  if(!it){ showToast('请先勾选这部电影', 'warning'); return; }
  var q = trMovieScrapeQuery(it);
  openTmdbPick({mode: 'scrape', fileId: id, query: q});
}

function searchTmdbYear(){
  var grid = $('tmdbPickGrid');
  var q = $('tmdbPickQuery') ? String($('tmdbPickQuery').value || '').trim() : '';
  if(!q){ showToast('请输入电影名', 'warning'); return; }
  if(grid) grid.innerHTML = '<div class="tmdb-pick-empty">搜索中…</div>';
  if(TR.tmdbPick) TR.tmdbPick.selected = null;
  var mySeq = (TR.tmdbSeq = (TR.tmdbSeq || 0) + 1);
  fetch('api/movie/lookup', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({query: q})})
    .then(function(r){ return r.json().then(function(d){ return {ok: r.ok, d: d}; }); })
    .then(function(res){
      if(mySeq !== TR.tmdbSeq) return;
      if(!res.ok){
        var msg = '搜索失败';
        try{
          if(res.d && res.d.detail) msg = typeof res.d.detail === 'string' ? res.d.detail : (res.d.detail.message || msg);
        }catch(e){}
        if(grid) grid.innerHTML = '<div class="tmdb-pick-empty">' + esc(zhText(msg)) + '</div>';
        showToast(msg, 'danger');
        return;
      }
      var list = (res.d && res.d.results) || [];
      if(TR.tmdbPick) TR.tmdbPick.results = list;
      renderTmdbPick(list);
    })
    .catch(function(e){
      if(mySeq !== TR.tmdbSeq) return;
      if(grid) grid.innerHTML = '<div class="tmdb-pick-empty">搜索失败：' + esc(zhText(String(e))) + '</div>';
    });
}

function renderTmdbPick(list){
  var grid = $('tmdbPickGrid');
  if(!grid) return;
  if(!list.length){
    grid.innerHTML = '<div class="tmdb-pick-empty">未找到，可换个名字再试</div>';
    return;
  }
  grid.innerHTML = list.map(function(it, idx){
    var title = String(it.title || '');
    var year = String(it.year || '');
    var label = title + (year ? ' (' + year + ')' : '');
    var poster = it.poster
      ? '<img src="' + esc(it.poster) + '" alt="" loading="lazy" onerror="this.style.display=\'none\'">'
      : '<div class="tmdb-pick-ph">无海报</div>';
    return '<button type="button" class="tmdb-card" data-idx="' + idx + '">'
      + '<div class="tmdb-card-cover">' + poster + '</div>'
      + '<div class="tmdb-card-name" title="' + esc(label) + '">' + esc(label) + '</div>'
      + '</button>';
  }).join('');
  grid.querySelectorAll('.tmdb-card').forEach(function(btn){
    btn.onclick = function(){
      var idx = Number(btn.getAttribute('data-idx') || -1);
      var it = list[idx];
      if(!it) return;
      TR.tmdbPick.selected = it;
      var f0 = TR.form || {};
      var row0 = f0.movie_sel && f0.movie_sel[TR.tmdbPick.fileId];
      if(row0 && Number(row0.scrape_meta_id || 0)
         && Number(row0.tmdb_id || 0) !== Number(it.id || 0)){
        trScrapeDropMeta(Number(row0.scrape_meta_id) || 0);
        row0.scrape_meta_id = 0;
        row0.meta_title = '';
        row0.meta_year = '';
      }
      grid.querySelectorAll('.tmdb-card').forEach(function(x){
        x.classList.toggle('selected', x === btn);
      });
    };
  });
}

function trMoviePickEditMeta(){
  var d = TR.tmdbPick || {};
  var it = d.selected;
  if(!it){ showToast('请先选择一部电影', 'warning'); return; }
  var f = TR.form || {};
  var row = f.movie_sel && f.movie_sel[d.fileId];
  if(!row){ showToast('文件已取消勾选，请重新选择', 'warning'); return; }
  if(typeof scMetaOpenExternal !== 'function'){
    showToast('页面资源未加载完整，请刷新后重试', 'warning');
    return;
  }
  var key = 'movie-' + trScrapeMetaKey(f) + '-' + String(d.fileId || '');
  var title = String(row.meta_title || it.title || row.tmdb_title || '');
  var year = String(row.meta_year || it.year || row.tmdb_year || '');
  var scope = {
    source_type: 'transfer', drive: '', source_id: key,
    kind: 'movie', path: 'transfer:' + key,
    name: title, year: year,
    tmdb_id: Number(it.id || 0) || 0, tmdb_kind: 'movie', seasons: []
  };
  var item = {
    kind: 'movie', path: scope.path, name: title, year: year,
    tmdb_id: scope.tmdb_id, tmdb_kind: 'movie', seasons: []
  };
  var result = {
    id: scope.tmdb_id, kind: 'movie', title: title, year: year,
    poster: String(it.poster || row.tmdb_poster || '')
  };
  function apply(res){
    if(!res) return;
    if(res.id) row.scrape_meta_id = Number(res.id) || 0;
    var fl = res.fields || {};
    if(fl.title){
      row.meta_title = String(fl.title);
      row.tmdb_title = String(fl.title);
      it.title = String(fl.title);
    }
    if(fl.year){
      row.meta_year = String(fl.year);
      row.tmdb_year = String(fl.year);
      it.year = String(fl.year);
    }
    // 卡片海报：编辑元信息设过自定义海报就优先显示，清除后回 TMDB 原图
    if(!it._tmdbPoster) it._tmdbPoster = it.poster || '';
    var psrc = trScrapeMetaPosterSrc((res && res.override) || {});
    it.poster = psrc || it._tmdbPoster || '';
    if(typeof renderTmdbPick === 'function' && TR.tmdbPick && TR.tmdbPick.results){
      renderTmdbPick(TR.tmdbPick.results);
      var grid2 = $('tmdbPickGrid');
      if(grid2 && TR.tmdbPick.selected){
        var at = (TR.tmdbPick.results || []).indexOf(TR.tmdbPick.selected);
        var btn2 = at >= 0 ? grid2.querySelectorAll('.tmdb-card')[at] : null;
        if(btn2) btn2.classList.add('selected');
      }
    }
  }
  scMetaOpenExternal({
    item: item, result: result, scope: scope,
    meta_id: Number(row.scrape_meta_id || 0) || 0,
    onLoaded: apply,
    onSaved: function(res){
      apply(res);
      var ov = (res && res.override) || {};
      if(ov.title){ row.tmdb_title = ov.title; it.title = ov.title; }
      showToast('刮削信息已保存', 'success');
    }
  });
}

function trTmdbPickConfirm(){
  var d = TR.tmdbPick || {};
  var it = d.selected;
  if(!it){ showToast('请先选择一部电影', 'warning'); return; }
  var m = $('tmdbPickModal');
  if(d.mode === 'year'){
    var year = String(it.year || '');
    if(!year){ showToast('这部影片没有年份信息，换一个吧', 'warning'); return; }
    var name = String(TR.form.name || '').trim();
    var base = (name || it.title || '').replace(/\s*[(（]\d{4}[)）]\s*$/, '').trim();
    var target = trCleanFolderName(base + ' (' + year + ')');
    TR.form.target_folder = target;
    var tf = $('trTargetFolder');
    if(tf){
      tf.value = target;
      // 手动填入年份目录后，后续改任务名不能再自动覆盖它
      tf.dataset.auto = '';
      tf.dataset.manual = '1';
    }
    if(m) m.classList.remove('active');
    trUpdateTargetHints();
    showToast('已填入：' + target, 'success');
    return;
  }
  var f = TR.form || {};
  var row = f.movie_sel && f.movie_sel[d.fileId];
  if(!row){ showToast('文件已取消勾选，请重新选择', 'warning'); return; }
  row.tmdb_id = Number(it.id || 0) || 0;
  row.tmdb_title = String(row.meta_title || it.title || '');
  row.tmdb_year = String(row.meta_year || it.year || '');
  row.tmdb_poster = String(it.poster || '');
  f.scrape_category = 'movie';
  f.scrape_enabled = Object.keys(f.movie_sel || {}).some(function(k){
    var x = f.movie_sel[k];
    return !!(x && Number(x.tmdb_id || 0));
  });
  if(m) m.classList.remove('active');
  renderTaskForm();
  showToast('已关联 TMDB：' + (it.title || '') + (it.year ? ' (' + it.year + ')' : ''), 'success');
}

function renderMovieForm(){
  var f = TR.form;
  if(!f) return;
  var box = $('transferBody');
  if(!box) return;
  box.classList.remove('tr-list-mode');
  var sc = box.scrollTop;
  var mediaHtml = TR.mediaConfigured === false
    ? '<div style="display:flex;justify-content:center;padding:2px 0"><button type="button" class="btn primary" id="trMediaLogin" style="padding:5px 18px;font-size:13px">登录</button></div>'
    : '<div class="tr-media-row"><select id="trMediaLib" class="tr-input">' + trLibOptions() + '</select><button class="btn" id="trReloadLibs">刷新库列表</button></div>';

  var html = '<div class="tr-form">'
    + '<div class="tr-sec">'
    + '<div class="tr-grid">'
    + '<div class="tr-field" style="grid-column:1;grid-row:1"><label>任务名</label><input id="trName" class="tr-input" autocomplete="off" data-history-kind="transfer_name" value="' + esc(f.name || '') + '" placeholder="例如：流浪地球2"></div>'
    + '<div class="tr-field" style="grid-column:1;grid-row:2"><label>网盘</label><select id="trDrive" data-drive-logo="1" style="width:100%">'
    + '<option value="">请选择网盘</option>' + driveAccountOptions(f.drive || '')
    + '</select></div>'
    + '<div class="tr-field tr-split" style="grid-column:1;grid-row:3"><div class="tr-split-row"><div class="tr-split-main"><label>分享链接</label><input id="trUrl" class="tr-input" value="' + esc(f.share_url || '') + '" placeholder="分享链接"></div><div class="tr-split-code"><label>提取码</label><input id="trCode" class="tr-input" style="text-align:center" value="' + esc(f.share_code || '') + '" placeholder="可留空"></div></div></div>'
    + '<div class="tr-big-logo"><img src="static/img/logo-512.png?v=3" alt=""></div>'
    + '<div class="tr-field" style="grid-column:1;grid-row:4"><button class="btn primary" id="trMovieResolveBtn" style="width:100%">解析链接</button></div>'
    + '</div>'

    + '<div class="tr-sec-group"><div class="tr-sec-group-title">目标目录</div>'
    + '<div class="tr-grid">'
    + '<div class="tr-field" style="grid-row:1;grid-column:1"><label>目标文件夹名 <span class="tr-year-why" id="trYearWhy" title="为什么要用文件夹名 + 年份">?</span></label><div class="tr-path">'
    + '<input id="trTargetFolder" class="tr-input tr-dir-input" value="' + esc(f.target_folder || '') + '" placeholder="可留空，留空则直接保存到上面的目录">'
    + '<button type="button" class="btn" id="trYearPick">查年份</button>'
    + '<button type="button" class="btn" id="trTargetFolderClear" title="清空">清空</button></div>'
    + '<div class="tr-hint">填写后会在保存目录下新建这一层文件夹</div><div class="tr-hint" id="trFolderHint"></div></div>'
    + '<div class="tr-field" style="grid-row:1;grid-column:2"><label>保存到网盘目录</label><div class="tr-path">'
    + '<input id="trCloudPath" class="tr-input tr-dir-input" value="' + esc(trCloudDisplayPath(f)) + '"><button class="btn" id="trPickCloud">选择</button></div>'
    + '<div class="tr-hint" id="trCloudFinal" style="margin-top:5px"></div></div>'
    + '<div class="tr-field" style="grid-row:2;grid-column:1"><label class="tr-check-label"><input type="checkbox" id="trDownloadLocal"' + (f.download_local === false ? '' : ' checked') + '> 下载到本地硬盘</label><div class="tr-path">'
    + '<input id="trLocalPath" class="tr-input tr-dir-input" value="' + esc(f.local_parent || '') + '"' + (f.download_local === false ? ' disabled' : '') + '>'
    + '<button class="btn" id="trPickLocal"' + (f.download_local === false ? ' disabled' : '') + '>选择</button>'
    + '</div><div class="tr-hint" id="trLocalFinal" style="margin-top:5px"></div></div>'
    + '<div class="tr-field" style="grid-row:2;grid-column:2"><label class="tr-check-label"><input type="checkbox" id="trOtherEnabled"' + (f.other_enabled ? ' checked' : '') + '> 跨盘转存' + trOtherDriveLabel(f) + '</label><div class="tr-path">'
    + '<input id="trOtherCloudPath" class="tr-input tr-dir-input" value="' + esc(f.other_cloud_parent_path || '') + '" placeholder="勾选后选择目标网盘目录"' + (f.other_enabled ? '' : ' disabled') + '>'
    + '<button class="btn" id="trPickOtherCloud"' + (f.other_enabled ? '' : ' disabled') + '>选择</button>'
    + '</div><div class="tr-hint" id="trOtherFinal" style="margin-top:5px"></div></div>'
    + '</div></div>'

    + '<div class="tr-sec-group"><div class="tr-sec-group-title">飞牛影视库 <span>下载完成后刷新所选媒体库</span><button type="button" class="btn" id="trMediaSettings" style="margin-left:auto;padding:3px 10px;font-size:12px">设置</button></div>'
    + mediaHtml + '</div>'

    + '<div class="tr-sec-group"><div class="tr-sec-group-title">文件列表 <span>勾选要保存的文件，可单独重命名；多部电影会按 TMDB 标题 (年份) 自动分文件夹</span></div>'
    + '<div id="trMovieFiles" class="tr-movie-files">' + trMovieTreeHtml() + '</div>'
    + '</div>'
    + '</div></div>';

  box.innerHTML = html;
  box.scrollTop = sc;
  trSetFoot('<button class="btn" id="trFormBack">返回</button>'
    + '<button class="btn primary" id="trFormSaveRun">保存</button>');

  bindTrTabs();
  $('trFormBack').onclick = function(){ trClearFormTemp(); TR.view = 'list'; loadTransferTasks(); };
  $('trFormSaveRun').onclick = function(){ saveTask(false); };
  $('trMovieResolveBtn').onclick = resolveMovieShare;
  ['trUrl', 'trCode'].forEach(function(id){
    var el = $(id);
    if(el) el.onblur = function(){ trAutoResolveMovie(true); };
  });
  var mvDrive = $('trDrive');
  if(mvDrive) mvDrive.onchange = function(){
    collectForm();
    TR.form.drive = this.value;
    var conflict = trDropConflictingOtherDrive(this.value);
    TR.form._resolveKey = '';
    TR.form._resolvingKey = '';
    TR.form.movie_err = '';
    if(conflict){ renderTaskForm(); return; }
    trAutoResolveMovie(true);
  };
  bindMovieTree();
  $('trPickCloud').onclick = function(){
    collectForm();
    var fm = TR.form;
    pickCloudDir(fm.drive, function(id, path){
      fm.cloud_parent_id = id;
      fm.cloud_parent_path = path;
      TR.view = 'form';
      renderTaskForm();
      showToast('已选择云端目录', 'success');
    });
  };
  $('trPickLocal').onclick = function(){
    collectForm();
    if(typeof pickNasDir !== 'function'){ showToast('本地目录选择器不可用', 'danger'); return; }
    pickNasDir(function(path){ TR.form.local_parent = path || ''; renderTaskForm(); });
  };
  $('trTargetFolderClear').onclick = function(){
    TR.form.target_folder = '';
    var el = $('trTargetFolder'); if(el) el.value = '';
    trUpdateTargetHints();
  };
  var mvTf = $('trTargetFolder');
  if(mvTf) mvTf.oninput = function(){
    TR.form.target_folder = this.value;
    trUpdateTargetHints();
  };
  ['trCloudPath', 'trLocalPath'].forEach(function(id){
    var el = $(id);
    if(el) el.oninput = function(){
      if(id === 'trCloudPath'){
        TR.form.cloud_parent_path = this.value;
        TR.form.cloud_parent_id = '';
      }else{
        TR.form.local_parent = this.value;
      }
      trUpdateTargetHints();
    };
  });
  var mvOtherPath = $('trOtherCloudPath');
  if(mvOtherPath) mvOtherPath.oninput = function(){
    TR.form.other_cloud_parent_path = this.value;
    trUpdateTargetHints();
  };
  $('trPickOtherCloud').onclick = function(){
    collectForm();
    var fm = TR.form;
    if(!String(fm.drive || '').trim()){
      showToast('请先选择网盘', 'warning');
      return;
    }
    pickOtherCloudDrive(fm.drive, function(acc){
      pickCloudDir(acc.id, function(id, path){
        fm.other_cloud_drive = acc.id;
        fm.other_cloud_parent_id = id;
        fm.other_cloud_parent_path = path;
        TR.view = 'form';
        renderTaskForm();
        showToast('已选择其他网盘目录', 'success');
      });
    });
  };
  var mvOtherCb = $('trOtherEnabled');
  if(mvOtherCb) mvOtherCb.onchange = function(){
    var on = !!this.checked;
    TR.form.other_enabled = on;
    var inp = $('trOtherCloudPath'); if(inp) inp.disabled = !on;
    var pb = $('trPickOtherCloud'); if(pb) pb.disabled = !on;
    trUpdateTargetHints();
  };
  if($('trYearPick')) $('trYearPick').onclick = openTmdbPickChecked;
  if($('trYearWhy')) $('trYearWhy').onclick = showYearWhy;
  var dlCb = $('trDownloadLocal');
  if(dlCb) dlCb.onchange = function(){
    var on = !!this.checked;
    TR.form.download_local = on;
    var lp = $('trLocalPath'); if(lp) lp.disabled = !on;
    var pl = $('trPickLocal'); if(pl) pl.disabled = !on;
    trUpdateTargetHints();
  };
  if($('trMediaSettings')) $('trMediaSettings').onclick = openSettings;
  if($('trReloadLibs')) $('trReloadLibs').onclick = function(){
    loadMediaLibraries(function(){ if(TR.view === 'form') renderTaskForm(); });
  };
  if($('trMediaLogin')) $('trMediaLogin').onclick = openSettings;
  trUpdateTargetHints();
}

function trTabsHtml(){
  // 新建任务不再显示子标签，由列表所在的总标签决定打开哪种表单
  return '';
}

function bindTrTabs(){
  document.querySelectorAll('#transferBody .tr-tab').forEach(function(b){
    b.onclick = function(){
      if(b.disabled) return;
      var t = b.getAttribute('data-type');
      if((TR.form.task_type || 'series') === t) return;
      collectForm();
      TR.form.task_type = (t === 'movie') ? 'movie' : (t === 'variety' ? 'variety' : 'series');
      renderTaskForm();
    };
  });
}

/* ---------- 自动刮削设置 ---------- */
var TR_SCRAPE_CATS = [['tv', '剧集'], ['anime', '动漫'], ['variety', '综艺']];

function trLoadScrapeFields(f, t){
  t = t || {};
  f.scrape_enabled = !!t.scrape_enabled;
  var cat = String(t.scrape_category || '').toLowerCase();
  f.scrape_category = (f.task_type === 'movie') ? 'movie'
    : (f.task_type === 'variety' ? 'variety'
      : ((cat === 'anime' || cat === 'variety') ? cat : 'tv'));
  f.scrape_tmdb_id = Number(t.scrape_tmdb_id || 0) || 0;
  f.scrape_tmdb_kind = t.scrape_tmdb_kind || '';
  f.scrape_tmdb_title = t.scrape_tmdb_title || '';
  f.scrape_tmdb_year = t.scrape_tmdb_year || '';
  f.scrape_tmdb_poster = t.scrape_tmdb_poster || '';
  f.scrape_meta_id = Number(t.scrape_meta_id || 0) || 0;
  var _sel = (t.scrape_season === undefined || t.scrape_season === null || t.scrape_season === '')
    ? -1 : Number(t.scrape_season);
  f.scrape_season = (isFinite(_sel) && _sel >= 0 && Math.floor(_sel) === _sel) ? _sel : -1;
  f.scrape_seasons = [];
  f.scrape_seasons_tid = 0;
  f.scrape_seasons_loading = false;
  f.scrape_seasons_err = '';
  f.scrape_overwrite = true;
  f.scrape_thumb = true;
  f.scrape_trace = !!(t.scrape_trace !== undefined && t.scrape_trace !== null && Number(t.scrape_trace));
  var traceN = parseInt(t.scrape_trace_count, 10);
  f.scrape_trace_count = (!traceN || traceN < 1) ? 10 : Math.min(9999, traceN);
  f.scrape_results = [];
  f.scrape_query = '';
  f.scrape_err = '';
}

function trScrapeKind(f){
  return (f.task_type === 'movie') ? 'movie' : 'tv';
}

function trScrapeSelSeason(f){
  if(!f || f.task_type === 'movie') return -1;
  var v = f.scrape_season;
  if(v === undefined || v === null || v === '') return -1;
  var n = Number(v);
  return (isFinite(n) && n >= 0 && Math.floor(n) === n) ? n : -1;
}

function trScrapeSeasonName(f){
  var sel = trScrapeSelSeason(f);
  if(sel >= 0) return 'S' + trPad2(sel);
  return trSeasonName(f);
}

function trScrapeSeasonOptionLabel(s){
  var no = Number(s && s.season);
  if(!isFinite(no)) no = 0;
  var base = (no === 0) ? '特别篇' : ('第 ' + no + ' 季');
  var nm = String((s && s.name) || '').trim();
  if(nm && nm !== base && nm !== ('第' + no + '季')
     && nm !== ('第 ' + no + ' 季')
     && !/^Season\s*0*\d+$/i.test(nm) && nm !== 'Specials'){
    base += ' · ' + nm;
  }
  var cnt = parseInt((s && s.episode_count), 10);
  if(cnt > 0) base += '（' + cnt + ' 集）';
  return base;
}

function trScrapePoster(src){
  if(!src) return '';
  if(String(src).indexOf('api/scrape/image') === 0) return src;
  if(String(src).indexOf('api/scrape/override/image') === 0) return src;
  return 'api/scrape/image?url=' + encodeURIComponent(src);
}

/* 编辑元信息里的自定义海报：与刮削中心共用 scMetaPosterSrc 的规则 */
function trScrapeMetaPosterSrc(ov){
  if(!ov) return '';
  if(typeof scMetaPosterSrc === 'function') return scMetaPosterSrc(ov);
  return '';
}

function trScrapeResultsHtml(f){
  var rows = f.scrape_results || [];
  if(f.scrape_searching) return '<div class="tr-scrape-hint">搜索中…</div>';
  if(!rows.length){
    return '<div class="tr-scrape-hint">' + (f.scrape_err ? esc(f.scrape_err) : '输入关键词后搜索，选中正确的 TMDB 条目') + '</div>';
  }
  return rows.map(function(r, i){
    var img = trScrapePoster(r.poster);
    return '<button type="button" class="tr-scrape-card" data-scrape-idx="' + i + '">'
      + '<span class="tr-scrape-poster">' + (img ? '<img src="' + esc(img) + '" alt="">' : '') + '</span>'
      + '<span class="tr-scrape-name" title="' + esc(r.title || '') + '">' + esc(r.title || '') + '</span>'
      + '<span class="tr-scrape-year">' + esc(r.year || '—') + '</span></button>';
  }).join('');
}

function trScrapeSelectedHtml(f){
  if(!Number(f.scrape_tmdb_id || 0)){
    return '<div class="tr-scrape-selected empty">尚未选定 TMDB 条目</div>';
  }
  var img = trScrapePoster(f.scrape_meta_poster || f.scrape_tmdb_poster);
  var html = '<div class="tr-scrape-selected">'
    + (img ? '<img src="' + esc(img) + '" alt="">' : '')
    + '<div class="tr-scrape-sel-text"><b>' + esc(f.scrape_tmdb_title || '已绑定 TMDB') + '</b>'
    + '<span>' + esc(f.scrape_tmdb_year || '') + ' · TMDB ' + esc(String(f.scrape_tmdb_id)) + '</span></div>'
    + (f.task_type === 'movie' ? ''
      : '<button type="button" class="btn" id="trScrapeEditMeta" style="margin-left:auto;padding:2px 8px;font-size:11.5px">编辑元信息</button>')
    + '<button type="button" class="btn" id="trScrapeResearch" style="' + (f.task_type === 'movie' ? 'margin-left:auto;' : 'margin-left:6px;') + 'padding:2px 8px;font-size:11.5px">重新搜索</button>'
    + '</div>';
  if(f.task_type === 'movie') return html;
  var sel = trScrapeSelSeason(f);
  var seasonRow = '<div class="tr-scrape-season"><label for="trScrapeSeason">匹配季</label>';
  if(f.scrape_seasons_loading){
    seasonRow += '<span class="tr-scrape-season-tip">加载季列表…</span>';
  } else {
    var rows = (f.scrape_seasons || []).slice().sort(function(a, b){
      return Number(a && a.season) - Number(b && b.season);
    });
    var hasSel = rows.some(function(x){ return Number(x && x.season) === sel; });
    seasonRow += '<select id="trScrapeSeason" class="tr-input">'
      + '<option value=""' + (sel < 0 ? ' selected' : '') + '>自动识别（按文件名/目录，保持原样）</option>'
      + (sel >= 0 && !hasSel
          ? '<option value="' + sel + '" selected>' + esc((sel === 0 ? '特别篇' : ('第 ' + sel + ' 季')) + '（当前设置）') + '</option>'
          : '')
      + rows.map(function(x){
          var no = Number(x && x.season);
          return '<option value="' + no + '"' + (hasSel && no === sel ? ' selected' : '') + '>'
            + esc(trScrapeSeasonOptionLabel(x)) + '</option>';
        }).join('')
      + '</select>';
    if(f.scrape_seasons_err){
      seasonRow += '<span class="tr-scrape-season-tip bad">' + esc(f.scrape_seasons_err) + '</span>';
    } else if(!rows.length){
      seasonRow += '<span class="tr-scrape-season-tip">该条目暂无季信息</span>';
    }
  }
  seasonRow += '</div>';
  return html + seasonRow;
}

function trScrapeIsSeasonDir(name){
  var t = String(name || '').trim();
  if(!t) return false;
  if(/^(?:S\d{1,2}|Season[\s._-]*\d{1,2}|第\s*[0-9零〇一二两三四五六七八九十百]+\s*[季部]|(?:19|20)\d{2})$/i.test(t)) return true;
  return /(?:^|[\s._-])S\d{1,2}(?:[\s._-]*E\d+)?$/i.test(t);
}

function trScrapeJoin(root, name, join){
  var r = String(root || '').replace(/\/+$/g, '');
  var n = String(name || '').replace(/^\/+|\/+$/g, '');
  return (r ? r + '/' : '') + (join && n ? n : '');
}

function trSaveFinalItems(items){
  var f = TR.form;
  if(!f) return;
  f._finalItems = (items || []).filter(function(x){
    return x && x._included !== false;
  }).map(function(x){
    return {
      name: x.name || '',
      new_name: x._newName || x.new_name || '',
      season: x.season == null ? null : Number(x.season),
      episode: x.episode == null ? null : Number(x.episode),
      date: x.date || '',
      is_daily: !!x.is_daily
    };
  });
  if(typeof trScrapeUpdateExample === 'function') trScrapeUpdateExample();
}

function trScrapeAnchor(items){
  var best = null;
  (items || []).forEach(function(x){
    var ep = Number(x.episode);
    if(!(ep > 0)) return;
    var se = Number(x.season) || 1;
    if(!best || se < best.season || (se === best.season && ep < best.episode)){
      best = {season: se, episode: ep,
              new_name: x.new_name || x.name || '',
              date: x.date || '', is_daily: !!x.is_daily};
    }
  });
  if(best) return best;
  var dated = (items || []).filter(function(x){
    return x.date || /20\d{2}[.\-_年]\d{1,2}[.\-_月]\d{1,2}/.test(x.name || '');
  });
  if(!dated.length) return null;
  dated.sort(function(a, b){
    return String(a.date || a.name || '').localeCompare(String(b.date || b.name || ''));
  });
  var x = dated[0];
  return {season: Number(x.season) || 1, episode: null,
          new_name: x.new_name || x.name || '',
          date: x.date || '', is_daily: true};
}

function trPad2(n){
  n = Number(n) || 0;
  return n < 10 ? '0' + n : String(n);
}

function trDateMinusDays(yyyymmdd, days){
  var s = String(yyyymmdd || '').replace(/\D/g, '').slice(0, 8);
  if(s.length !== 8) return '';
  var dt = new Date(Date.UTC(+s.slice(0, 4), +s.slice(4, 6) - 1,
                              +s.slice(6, 8)));
  dt.setUTCDate(dt.getUTCDate() - (Number(days) || 0));
  return dt.toISOString().slice(0, 10);
}

function trReplaceDateInName(name, newDate){
  var src = String(name || '');
  var out = src.replace(/(20\d{2})[.\-_年](\d{1,2})[.\-_月](\d{1,2})/,
    function(){ return newDate; });
  if(out !== src) return out;
  out = src.replace(/20\d{6}/, newDate.replace(/-/g, ''));
  return out;
}

function trReplaceEpisodeInName(name, season, episode){
  var src = String(name || '');
  var target = 'S' + trPad2(season) + 'E' + trPad2(episode);
  var out = src.replace(/S\d{1,3}E\d{1,5}/i, target);
  return out !== src ? out : '';
}

function trScrapeUpdatePath(anchor, targetPath, fallbackName, traceCount){
  if(!anchor) return '';
  var n = Number(traceCount) || 10;
  var base = String(targetPath || '').replace(/\/+$/g, '');
  if(anchor.episode){
    var start = Number(anchor.episode) - (n - 1);
    var season = Number(anchor.season) || 1;
    if(start >= 1){
      var nm = trReplaceEpisodeInName(anchor.new_name || fallbackName,
                                      season, start);
      if(!nm) nm = fallbackName + ' - S' + trPad2(season) + 'E' + trPad2(start);
      return base + '/' + nm.replace(/\.[^.]+$/, '');
    }
    var prev = Math.max(0, season - 1);
    var prevSeason = 'S' + trPad2(prev);
    var parent = base.replace(/\/S\d{1,2}$/i, '');
    var dir = (parent ? parent + '/' : '') + prevSeason;
    return dir + '/' + fallbackName + ' - ' + prevSeason + 'E01';
  }
  if(anchor.date){
    var d = trDateMinusDays(anchor.date, n - 1);
    if(d){
      var nm2 = trReplaceDateInName(anchor.new_name || fallbackName, d);
      if(!nm2) nm2 = fallbackName + ' - ' + d;
      return base + '/' + nm2.replace(/\.[^.]+$/, '');
    }
  }
  return '';
}

function trScrapeExampleOne(label, targetPath, showRoot, f){
  var cat = f.scrape_category || (f.task_type === 'movie' ? 'movie' : (f.task_type === 'variety' ? 'variety' : 'tv'));
  var nameEl = $('trName');
  var name = String(nameEl ? nameEl.value : (f.name || '')).trim() || '示例剧名';
  var traceOn = f.task_type !== 'movie' && !!f.scrape_trace;
  var traceCount = parseInt(f.scrape_trace_count, 10);
  if(!traceCount || traceCount < 1) traceCount = 10;
  if(traceCount > 9999) traceCount = 9999;
  var selSeason = trScrapeSelSeason(f);
  var padEp = function(n){
    n = Number(n) || 0;
    return n < 10 ? '0' + n : String(n);
  };
  var lines = [];
  if(f.task_type === 'movie'){
    lines.push(targetPath + '/' + name + '.nfo');
    lines.push(targetPath + '/poster.jpg');
    lines.push(targetPath + '/fanart.jpg');
  } else {
    var ep = traceOn ? traceCount : 1;
    var anchor = trScrapeAnchor((TR.form && TR.form._finalItems) || []);
    if(!anchor && traceOn){
      // 没打开过预览：用占位锚点，仍能展示更新示例的同季/跨季格式
      anchor = {season: (selSeason >= 0 ? selSeason : 1), episode: ep, new_name: '', date: ''};
    }
    if(anchor && selSeason >= 0){
      anchor = Object.assign({}, anchor, {season: selSeason});
      if(anchor.new_name){
        anchor.new_name = String(anchor.new_name).replace(
          /S\d{1,3}E(\d{1,5})/i,
          function(_m, e){ return 'S' + padEp(selSeason) + 'E' + padEp(e); });
      }
    }
    var showSeason = (selSeason >= 0) ? selSeason : 1;
    var stem = (anchor && anchor.new_name)
      ? String(anchor.new_name).replace(/\.[^.]+$/, '')
      : ((cat === 'variety')
          ? name + ' - S' + padEp(showSeason) + 'E' + padEp(ep) + ' - 示例集标题'
          : name + ' - S' + padEp(showSeason) + 'E' + padEp(ep));
    lines.push(showRoot + '/tvshow.nfo');
    lines.push(showRoot + '/poster.jpg');
    lines.push(showRoot + '/fanart.jpg');
    lines.push(targetPath + '/' + stem + '.nfo');
    if(f.scrape_thumb) lines.push(targetPath + '/' + stem + '-thumb.jpg');
    if(traceOn){
      var up = trScrapeUpdatePath(anchor, targetPath, name, traceCount);
      if(up){
        lines.push('更新示例：' + up + '.nfo');
        if(f.scrape_thumb) {
          lines.push('更新缩略图：' + up + '-thumb.jpg');
        }
      }
    }
  }
  return '<div class="tr-scrape-ex"><b>' + esc(label) + '：</b>' + lines.map(function(x){
    return '<span>' + esc(x.replace(/\/{2,}/g, '/')) + '</span>';
  }).join('') + '</div>';
}

function trScrapeExampleHtml(f){
  var tfEl = $('trTargetFolder');
  var tf = trCleanFolderName(String(tfEl ? tfEl.value : (f.target_folder || '')).trim());
  var cloudEl = $('trCloudPath');
  var cloudRoot = String(cloudEl ? cloudEl.value : (f.cloud_parent_path || '')).trim() || '根目录';
  var localEl = $('trLocalPath');
  var localRoot = String(localEl ? localEl.value : (f.local_parent || '')).trim();
  var otherEl = $('trOtherCloudPath');
  var otherRoot = String(otherEl ? otherEl.value : (f.other_cloud_parent_path || '')).trim();
  var langDir = f.lang_folder_enabled ? trLangName(f) : '';
  var seasonDir = trScrapeSeasonName(f);
  var seasonName = trScrapeIsSeasonDir(tf) || !!seasonDir;
  var withSeason = function(base, join){
    var p = base;
    if(langDir && join && tf) p = trScrapeJoin(p, langDir, true);
    if(seasonDir && join && tf) p = trScrapeJoin(p, seasonDir, true);
    return p;
  };
  var parentOf = function(p){
    p = String(p || '').replace(/\/+$/g, '');
    var i = p.lastIndexOf('/');
    return i > 0 ? p.slice(0, i) : (i === 0 ? '/' : '');
  };
  var cloudJoin = f.cloud_join_target !== false;
  var localJoin = f.local_join_target !== false;
  var cloudTarget = withSeason(trScrapeJoin(cloudRoot, tf, cloudJoin), cloudJoin) || '根目录';
  var cloudShow = (seasonName && cloudJoin) ? (parentOf(cloudTarget) || cloudRoot) : cloudTarget;
  var html = '<div class="tr-scrape-ex-title">元信息保存位置（示例，实际以任务重命名为准）</div>';
  html += trScrapeExampleOne('网盘', cloudTarget, cloudShow, f);
  if(f.download_local !== false && localRoot){
    var localTarget = withSeason(trScrapeJoin(localRoot, tf, localJoin), localJoin);
    var localShow = (seasonName && localJoin) ? (parentOf(localTarget) || localRoot) : localTarget;
    html += trScrapeExampleOne('本地', localTarget, localShow, f);
  }
  if(f.other_enabled && otherRoot){
    var otherTarget = withSeason(trScrapeJoin(otherRoot, tf, cloudJoin), cloudJoin);
    var otherShow = (seasonName && cloudJoin) ? (parentOf(otherTarget) || otherRoot) : otherTarget;
    html += trScrapeExampleOne('跨盘', otherTarget, otherShow, f);
  }
  return html;
}

function trScrapeUpdateExample(){
  var f = TR.form;
  if(!f) return;
  var box = $('trScrapeExample');
  if(box) box.innerHTML = trScrapeExampleHtml(f);
}

function trScrapePanelHtml(f){
  var enabled = !!f.scrape_enabled;
  var cat = f.scrape_category || (f.task_type === 'movie' ? 'movie' : (f.task_type === 'variety' ? 'variety' : 'tv'));
  var typeHtml = '';
  if(f.task_type === 'movie'){
    typeHtml = '<div class="tr-scrape-type"><span class="tr-scrape-type-fixed">电影</span></div>';
  } else if(f.task_type === 'variety'){
    typeHtml = '<div class="tr-scrape-type"><span class="tr-scrape-type-fixed">综艺</span></div>';
  } else {
    typeHtml = '<div class="tr-scrape-type">' + TR_SCRAPE_CATS.map(function(x){
      return '<button type="button" class="' + (cat === x[0] ? 'active' : '')
        + '" data-scrape-cat="' + x[0] + '">' + x[1] + '</button>';
    }).join('') + '</div>';
  }
  var query = f.scrape_query || f.name || '';
  return '<div class="tr-scrape-panel">'
    + '<div class="tr-scrape-head"><span>刮削</span>'
    + '<label class="tr-scrape-switch"><input type="checkbox" id="trScrapeEnabled"' + (enabled ? ' checked' : '') + '> 启用</label></div>'
    + '<div class="tr-scrape-body' + (enabled ? '' : ' off') + '" id="trScrapeBody">'
    + typeHtml
    + '<div class="tr-scrape-search"><input id="trScrapeQuery" class="tr-input" value="' + esc(query) + '" placeholder="搜索 TMDB，可改关键词">'
    + '<button type="button" class="btn primary" id="trScrapeSearchBtn">搜索</button></div>'
    + '<div id="trScrapeSelected">' + trScrapeSelectedHtml(f) + '</div>'
    + '<div class="tr-scrape-results" id="trScrapeResults">' + trScrapeResultsHtml(f) + '</div>'
    + '<div class="tr-scrape-opts">'
    + (f.task_type === 'movie' ? '' :
        '<label><input type="checkbox" id="trScrapeTrace"' + (f.scrape_trace ? ' checked' : '') + '> 更新以往剧集</label>'
        + '<label class="tr-scrape-trace-count"' + (f.scrape_trace ? '' : ' style="display:none"') + '>更新 '
        + '<input type="number" id="trScrapeTraceCount" min="1" max="9999" value="'
        + esc(String(f.scrape_trace_count || 10)) + '" style="width:66px;height:26px;margin:0 4px;padding:0 6px;border:1px solid #d5dbe3;border-radius:6px"> 集</label>')
    + '<button type="button" class="tr-scrape-tpl" id="trScrapeTplBtn">综艺模板</button></div>'
    + '<div class="tr-scrape-examples" id="trScrapeExample">' + trScrapeExampleHtml(f) + '</div>'
    + '</div></div>';
}

function trScrapeLoadSeasons(tid){
  var f = TR.form;
  if(!f) return;
  tid = Number(tid || 0);
  if(!tid || f.task_type === 'movie'){
    f.scrape_seasons = [];
    f.scrape_seasons_tid = 0;
    f.scrape_seasons_loading = false;
    f.scrape_seasons_err = '';
    return;
  }
  if(Number(f.scrape_seasons_tid || 0) === tid
     && (f.scrape_seasons_loading || (f.scrape_seasons || []).length)){
    return;
  }
  f.scrape_seasons = [];
  f.scrape_seasons_tid = tid;
  f.scrape_seasons_loading = true;
  f.scrape_seasons_err = '';
  trScrapeRefreshSelected();
  trApi('POST', 'api/scrape/tmdb/detail', {
    kind: 'tv', tmdb_id: tid
  }).then(function(res){
    if(TR.form !== f || Number(f.scrape_tmdb_id || 0) !== tid
       || Number(f.scrape_seasons_tid || 0) !== tid) return;
    f.scrape_seasons_loading = false;
    if(!res.ok){
      f.scrape_seasons = [];
      f.scrape_seasons_err = '季列表加载失败：' + trMsg(res);
    } else {
      var arr = ((res.data && res.data.seasons) || []).slice();
      arr.sort(function(a, b){
        return Number(a && a.season) - Number(b && b.season);
      });
      f.scrape_seasons = arr;
      f.scrape_seasons_err = arr.length ? '' : '该条目暂无季信息';
    }
    trScrapeRefreshSelected();
  }).catch(function(e){
    if(TR.form !== f || Number(f.scrape_tmdb_id || 0) !== tid
       || Number(f.scrape_seasons_tid || 0) !== tid) return;
    f.scrape_seasons_loading = false;
    f.scrape_seasons = [];
    f.scrape_seasons_err = '季列表加载失败：' + String(e);
    trScrapeRefreshSelected();
  });
}

function trScrapeSearch(auto){
  var f = TR.form;
  if(!f) return;
  var input = $('trScrapeQuery');
  var q = input ? String(input.value || '').trim() : String(f.scrape_query || f.name || '').trim();
  if(!q){ showToast('请输入搜索关键词', 'warning'); return; }
  f.scrape_query = q;
  f.scrape_searching = true;
  f.scrape_err = '';
  f._scrapeSearchSeq = (f._scrapeSearchSeq || 0) + 1;
  var _scrapeSeq = f._scrapeSearchSeq;
  var box = $('trScrapeResults');
  if(box) box.innerHTML = trScrapeResultsHtml(f);
  trApi('POST', 'api/scrape/tmdb/search', {
    kind: trScrapeKind(f), query: q, limit: 8
  }).then(function(res){
    if(TR.form !== f || _scrapeSeq !== f._scrapeSearchSeq) return;
    f.scrape_searching = false;
    if(!res.ok){
      f.scrape_results = [];
      f.scrape_err = trMsg(res);
    } else {
      f.scrape_results = (res.data && res.data.results) || [];
      f.scrape_err = '';
      if(auto) f._scrapeAutoKey = q + '|' + trScrapeKind(f);
    }
    var nb = $('trScrapeResults');
    if(nb) nb.innerHTML = trScrapeResultsHtml(f);
    trBindScrapeCards();
  }).catch(function(e){
    if(TR.form !== f || _scrapeSeq !== f._scrapeSearchSeq) return;
    f.scrape_searching = false;
    f.scrape_results = [];
    f.scrape_err = String(e);
    var nb = $('trScrapeResults');
    if(nb) nb.innerHTML = trScrapeResultsHtml(f);
  });
}

function trBindScrapeCards(){
  var f = TR.form;
  if(!f) return;
  document.querySelectorAll('[data-scrape-idx]').forEach(function(el){
    el.onclick = function(){
      var i = Number(el.getAttribute('data-scrape-idx'));
      var r = (f.scrape_results || [])[i];
      if(!r) return;
      var oldTid = Number(f.scrape_tmdb_id || 0);
      var oldMeta = Number(f.scrape_meta_id || 0);
      if(oldMeta && Number(r.id || 0) !== oldTid){
        trScrapeDropMeta(oldMeta);
        f.scrape_meta_id = 0;
        f._scrapeMetaKey = '';
      }
      var newTid = Number(r.id || 0) || 0;
      if(newTid !== oldTid){
        f.scrape_season = -1;
        f.scrape_seasons = [];
        f.scrape_seasons_tid = 0;
        f.scrape_seasons_loading = false;
        f.scrape_seasons_err = '';
      }
      f.scrape_tmdb_id = newTid;
      f.scrape_tmdb_kind = r.kind || trScrapeKind(f);
      f.scrape_tmdb_title = r.title || '';
      f.scrape_tmdb_year = String(r.year || '');
      f.scrape_tmdb_poster = r.poster || '';
      f.scrape_meta_poster = '';
      var sel = $('trScrapeSelected');
      if(sel){
        // 重建后“重新搜索”按钮是新节点，必须重新绑定
        sel.innerHTML = trScrapeSelectedHtml(f);
        trBindScrapeCards();
      }
      document.querySelectorAll('[data-scrape-idx]').forEach(function(x){
        x.classList.toggle('active', Number(x.getAttribute('data-scrape-idx')) === i);
      });
      if(f.task_type !== 'movie'){
        trScrapeLoadSeasons(newTid);
      }
      trRefreshScrapeDependent();
      showToast('已选定：' + (r.title || ''), 'success');
    };
  });
  var rs = $('trScrapeResearch');
  if(rs) rs.onclick = function(){ trScrapeSearch(false); };
  var em = $('trScrapeEditMeta');
  if(em) em.onclick = function(){ trScrapeEditMeta(); };
  var ss = $('trScrapeSeason');
  if(ss) ss.onchange = function(){
    var v = String(this.value == null ? '' : this.value).trim();
    if(v === ''){ f.scrape_season = -1; }
    else {
      var n = parseInt(v, 10);
      f.scrape_season = isNaN(n) || n < 0 ? -1 : n;
    }
    trScrapeUpdateExample();
    trRefreshScrapeDependent();
  };
}

function trScrapeMetaKey(f){
  if(f.id) return 'task-' + f.id;
  if(!f._scrapeMetaKey){
    f._scrapeMetaKey = 'draft-' + Math.random().toString(36).slice(2, 10)
      + Date.now().toString(36);
  }
  return f._scrapeMetaKey;
}

function trScrapeDropMeta(metaId){
  if(!Number(metaId || 0)) return;
  trApi('POST', 'api/scrape/meta/remove', {meta_id: Number(metaId) || 0})
    .catch(function(){});
}

function trScrapeRefreshSelected(){
  if(!TR.form) return;
  var sel = $('trScrapeSelected');
  if(sel){
    sel.innerHTML = trScrapeSelectedHtml(TR.form);
    trBindScrapeCards();
  }
}

function trScrapeEditMeta(){
  var f = TR.form;
  if(!f || !Number(f.scrape_tmdb_id || 0)){
    showToast('请先选定 TMDB 条目', 'warning');
    return;
  }
  if(typeof scMetaOpenExternal !== 'function'){
    showToast('页面资源未加载完整，请刷新后重试', 'warning');
    return;
  }
  var kind = f.task_type === 'movie' ? 'movie' : 'tv';
  var key = trScrapeMetaKey(f);
  var scope = {
    source_type: 'transfer', drive: '', source_id: key,
    kind: kind, path: 'transfer:' + key,
    name: f.name || f.scrape_tmdb_title || '',
    year: String(f.scrape_tmdb_year || ''),
    tmdb_id: Number(f.scrape_tmdb_id) || 0,
    tmdb_kind: f.scrape_tmdb_kind || kind,
    seasons: []
  };
  var item = {
    kind: kind, path: scope.path, name: scope.name, year: scope.year,
    tmdb_id: scope.tmdb_id, tmdb_kind: scope.tmdb_kind, seasons: []
  };
  var result = {
    id: scope.tmdb_id, kind: scope.tmdb_kind,
    title: f.scrape_tmdb_title || scope.name,
    year: String(f.scrape_tmdb_year || ''),
    poster: f.scrape_tmdb_poster || ''
  };
  scMetaOpenExternal({
    item: item, result: result, scope: scope,
    meta_id: Number(f.scrape_meta_id || 0) || 0,
    onLoaded: function(res){
      if(res && res.id) f.scrape_meta_id = Number(res.id) || 0;
      if(res && res.fields && res.fields.title){
        f.scrape_tmdb_title = res.fields.title;
      }
      f.scrape_meta_poster = trScrapeMetaPosterSrc(res && res.override);
      trScrapeRefreshSelected();
      trRefreshScrapeDependent();
    },
    onSaved: function(res){
      if(res && res.id) f.scrape_meta_id = Number(res.id) || 0;
      var ov = (res && res.override) || {};
      if(ov.title) f.scrape_tmdb_title = ov.title;
      f.scrape_meta_poster = trScrapeMetaPosterSrc(ov);
      trScrapeRefreshSelected();
      trRefreshScrapeDependent();
      showToast('刮削信息已保存', 'success');
    }
  });
}

function trBindScrapePanel(){
  var f = TR.form;
  if(!f) return;
  var sw = $('trScrapeEnabled');
  if(sw) sw.onchange = function(){
    f.scrape_enabled = !!this.checked;
    var body = $('trScrapeBody');
    if(body) body.classList.toggle('off', !f.scrape_enabled);
    trRefreshScrapeDependent();
    if(f.scrape_enabled && !Number(f.scrape_tmdb_id || 0)
       && !(f.scrape_results || []).length && !f._scrapeAutoKey){
      var q = String(f.name || '').trim();
      if(q) trScrapeSearch(true);
    }
  };
  document.querySelectorAll('[data-scrape-cat]').forEach(function(el){
    el.onclick = function(){
      f.scrape_category = el.getAttribute('data-scrape-cat') || 'tv';
      document.querySelectorAll('[data-scrape-cat]').forEach(function(x){
        x.classList.toggle('active', x === el);
      });
      trScrapeUpdateExample();
      trRefreshScrapeDependent();
    };
  });
  var sb = $('trScrapeSearchBtn');
  if(sb) sb.onclick = function(){ trScrapeSearch(false); };
  var q = $('trScrapeQuery');
  if(q) q.onkeydown = function(e){
    if(e && e.key === 'Enter'){ e.preventDefault(); trScrapeSearch(false); }
  };
  var trace = $('trScrapeTrace');
  if(trace) trace.onchange = function(){
    f.scrape_trace = !!this.checked;
    var box = document.querySelector('.tr-scrape-trace-count');
    if(box) box.style.display = this.checked ? '' : 'none';
    trScrapeUpdateExample();
  };
  var traceN = $('trScrapeTraceCount');
  var traceNInput = function(force){
    var n = parseInt(this.value, 10);
    if(!n || n < 1) n = 1;
    if(n > 9999) n = 9999;
    if(force) this.value = String(n);
    f.scrape_trace_count = n;
    trScrapeUpdateExample();
  };
  if(traceN){
    traceN.oninput = function(){ traceNInput.call(this, false); };
    traceN.onchange = function(){ traceNInput.call(this, true); };
  }
  var tpl = $('trScrapeTplBtn');
  if(tpl) tpl.onclick = function(){
    if(typeof window.openScrapeTemplates === 'function') window.openScrapeTemplates();
    else showToast('请打开刮削中心修改模板', 'warning');
  };
  trBindScrapeCards();
  // 编辑已有绑定时加载季列表（选中条目后才显示匹配季下拉）
  if(f.task_type !== 'movie' && Number(f.scrape_tmdb_id || 0)
     && Number(f.scrape_seasons_tid || 0) !== Number(f.scrape_tmdb_id || 0)){
    trScrapeLoadSeasons(f.scrape_tmdb_id);
  }
  // 打开表单时按任务名自动搜一次
  if(f.scrape_enabled && !Number(f.scrape_tmdb_id || 0)
     && !(f.scrape_results || []).length && !f._scrapeAutoKey
     && String(f.name || '').trim()){
    f._scrapeAutoKey = 'pending';
    setTimeout(function(){ if(TR.form === f) trScrapeSearch(true); }, 200);
  }
}

function trMergeSourceFromServer(s){
  s = s || {};
  var filt = trCloneFilter(s.filter);
  var arr = function(v){ return Array.isArray(v) ? v.slice() : []; };
  var obj = function(v){ return (v && typeof v === 'object' && !Array.isArray(v)) ? v : {}; };
  return {
    drive: s.drive || '',
    share_url: s.share_url || '',
    share_code: s.share_code || '',
    filter: filt,
    rename_enabled: (s.rename_enabled === undefined || s.rename_enabled === null)
      ? true : !!Number(s.rename_enabled),
    rename_mode: (String(s.rename_mode || '').toLowerCase() === 'regex') ? 'regex' : 'smart',
    rename_rule: s.rename_rule || '',
    rename_repl: s.rename_repl || '',
    rename_full: true,
    episode_regex: s.episode_regex || '',
    mapping: s.mapping || '',
    merge_versions: (s.merge_versions === undefined || s.merge_versions === null)
      ? true : !!Number(s.merge_versions),
    merge_pick: (String(s.merge_pick || '').toLowerCase() === 'worst') ? 'worst' : 'best',
    keep_langs: arr(s.keep_langs),
    keep_ids: arr(s.keep_ids),
    force_include_ids: arr(s.force_include_ids),
    force_exclude_ids: arr(s.force_exclude_ids),
    rename_overrides: obj(s.rename_overrides)
  };
}

function trDefaultMergeSource(f){
  f = f || {};
  return {
    drive: f.drive || '',
    share_url: '',
    share_code: '',
    filter: trCloneFilter(f.filter),
    rename_enabled: f.rename_enabled !== false,
    rename_mode: f.rename_mode === 'regex' ? 'regex' : 'smart',
    rename_rule: f.rename_rule || '',
    rename_repl: f.rename_repl || '',
    rename_full: true,
    episode_regex: f.episode_regex || '',
    mapping: f.mapping || '',
    merge_versions: f.merge_versions !== false,
    merge_pick: f.merge_pick === 'worst' ? 'worst' : 'best',
    keep_langs: (f.keep_langs || []).slice(),
    keep_ids: [],
    force_include_ids: [],
    force_exclude_ids: [],
    rename_overrides: {}
  };
}

function trMergeSummary(f){
  if(!f) return '';
  if(!f.merge_enabled) return '未启用';
  var p = ['角色：主画面主音轨'];
  p.push('副音轨：' + ((f.merge_sources || []).length
    ? (f.merge_sources.length + ' 条链接') : '未添加'));
  p.push('临时文件：最终落盘目录下的隐藏临时子目录，完成后自动删除');
  p.push('成品：' + (f.download_local ? '本地 + 网盘' : '仅网盘（本地不落盘）'));
  return p.join(' · ');
}

function trSourceUpdateDots(root, src, p){
  var get = function(n){ var el = root.querySelector('#' + p + n); return el ? String(el.value || '').trim() : ''; };
  var on = {
    name: !!get('NamePat'),
    episode: !!(get('EpMin') || get('EpMax')),
    mtime: !!get('After'),
    suffix: !!get('Suffixes'),
    size: !!(get('SizeMin') || get('SizeMax'))
  };
  root.querySelectorAll('.tr-filter-item').forEach(function(el){
    var dot = el.querySelector('.tr-filter-dot');
    if(dot) dot.classList.toggle('on', !!on[el.getAttribute('data-filter')]);
  });
}

function trBindSourceFilterRename(root, src, p, opts){
  opts = opts || {};
  src.filter = src.filter || trCloneFilter();
  var q = function(n){ return root.querySelector('#' + p + n); };
  var get = function(n){ var el = q(n); return el ? String(el.value == null ? '' : el.value).trim() : ''; };

  function collect(){
    var f = src.filter = src.filter || trCloneFilter();
    var suffix = get('Suffixes');
    var after = get('After');
    f.mtime = !!after;
    f.mtime_after = after;
    f.mtime_before = '';
    f.suffix = !!suffix;
    f.suffixes = suffix;
    if(f.suffix_mode === 'include') f.suffixes_include = suffix;
    else f.suffixes_exclude = suffix;
    var epMin = get('EpMin'), epMax = get('EpMax');
    f.episode = !!(epMin || epMax);
    f.episode_min = epMin;
    f.episode_max = epMax;
    var namePat = get('NamePat');
    f.name = !!namePat;
    f.name_pattern = namePat;
    var sMin = get('SizeMin'), sMax = get('SizeMax');
    f.size = !!(sMin || sMax);
    f.size_min_mb = sMin;
    f.size_max_mb = sMax;

    var ren = q('RenameEnabled');
    src.rename_enabled = !!(ren && ren.checked);
    src.episode_regex = get('EpisodeRegex');
    var repl = q('RenameRepl');
    src.rename_repl = repl ? String(repl.value || '') : '';
    src.rename_rule = src.rename_enabled ? src.episode_regex : '';
    src.rename_mode = src.rename_mode === 'regex' ? 'regex' : 'smart';
    src.rename_full = true;
    return src;
  }

  function setSuffixMode(m){
    var el = q('Suffixes');
    if(el){
      if(src.filter.suffix_mode === 'include') src.filter.suffixes_include = el.value;
      else src.filter.suffixes_exclude = el.value;
    }
    src.filter.suffix_mode = (m === 'include') ? 'include' : 'exclude';
    if(el) el.value = src.filter.suffix_mode === 'include'
      ? (src.filter.suffixes_include || '')
      : (src.filter.suffixes_exclude || '');
    var ex = q('SuffixExclude'), inc = q('SuffixInclude');
    if(ex) ex.className = 'tr-suffix-btn ' + (src.filter.suffix_mode === 'exclude' ? 'active' : '');
    if(inc) inc.className = 'tr-suffix-btn ' + (src.filter.suffix_mode === 'include' ? 'active' : '');
    trSourceUpdateDots(root, src, p);
  }

  function setRenameMode(mode){
    var m = (mode === 'regex') ? 'regex' : 'smart';
    src.rename_mode = m;
    var sm = q('ModeSmart'), mr = q('ModeRegex');
    if(sm) sm.className = 'btn ' + (m === 'smart' ? 'primary' : '');
    if(mr) mr.className = 'btn ' + (m === 'regex' ? 'primary' : '');
    var r = q('EpisodeRegex'), repl = q('RenameRepl');
    if(m === 'regex'){
      if(r && !String(r.value || '').trim()) r.value = TR_PRESET_EPISODE.rule;
      if(repl && (!String(repl.value || '').trim()
          || /\{(?:task|title|season|episode|year)/.test(repl.value))){
        repl.value = TR_PRESET_EPISODE_LEGACY_REPL;
      }
    }
    var en = q('RenameEnabled');
    var enabled = !!(en && en.checked);
    if(r) r.disabled = !(enabled && m === 'regex');
    if(repl) repl.disabled = !enabled;
    var mb = q('MappingBtn');
    if(mb) mb.disabled = !enabled;
  }

  ['NamePat', 'EpMin', 'EpMax', 'After', 'Suffixes', 'SizeMin', 'SizeMax'].forEach(function(n){
    var el = q(n);
    if(el) el.oninput = function(){ trSourceUpdateDots(root, src, p); };
  });
  var dc = q('DateClear');
  if(dc) dc.onclick = function(){
    var d = q('After');
    if(d) d.value = '';
    trSourceUpdateDots(root, src, p);
  };
  var dp = q('DatePick');
  if(dp) dp.onclick = function(){
    var d = q('After');
    if(!d) return;
    if(typeof d.showPicker === 'function'){ try{ d.showPicker(); }catch(e){ d.focus(); } }
    else { d.focus(); d.click(); }
  };
  var ex = q('SuffixExclude'), inc = q('SuffixInclude');
  if(ex) ex.onclick = function(){ setSuffixMode('exclude'); };
  if(inc) inc.onclick = function(){ setSuffixMode('include'); };
  var sm = q('ModeSmart'), mr = q('ModeRegex');
  if(sm) sm.onclick = function(){ setRenameMode('smart'); };
  if(mr) mr.onclick = function(){ setRenameMode('regex'); };
  var ren = q('RenameEnabled');
  if(ren) ren.onchange = function(){
    src.rename_enabled = !!this.checked;
    var r = q('EpisodeRegex'), repl = q('RenameRepl'), mb = q('MappingBtn');
    if(r) r.disabled = !(this.checked && src.rename_mode === 'regex');
    if(repl) repl.disabled = !this.checked;
    if(mb) mb.disabled = !this.checked;
  };
  var rh = q('RegexHelp');
  if(rh) rh.onclick = function(){ if(typeof openRegexHelp === 'function') openRegexHelp(); };
  var mb = q('MappingBtn');
  if(mb) mb.onclick = function(){ collect(); if(opts.mapping) opts.mapping(src); };
  var pv = q('PreviewBtn');
  if(pv) pv.onclick = function(){ collect(); if(opts.preview) opts.preview(src); };
  var fpv = q('FilterPreviewBtn');
  if(fpv) fpv.onclick = function(){ collect(); if(opts.filterPreview) opts.filterPreview(src); };

  trSourceUpdateDots(root, src, p);
  return collect;
}

function trSourceFilterPayload(src){
  var f = (src && src.filter) || {};
  var out = {};
  if(f.mtime){
    if(f.mtime_after) out.mtime_after = f.mtime_after;
    if(f.mtime_before) out.mtime_before = f.mtime_before;
  }
  if(f.suffix && f.suffixes){
    out.suffixes = f.suffixes;
    out.suffix_mode = f.suffix_mode === 'include' ? 'include' : 'exclude';
  }
  if(f.episode){
    if(f.episode_min !== '') out.episode_min = f.episode_min;
    if(f.episode_max !== '') out.episode_max = f.episode_max;
  }
  if(f.name && f.name_pattern) out.name_pattern = f.name_pattern;
  if(f.size){
    if(f.size_min_mb !== '') out.size_min_mb = f.size_min_mb;
    if(f.size_max_mb !== '') out.size_max_mb = f.size_max_mb;
  }
  return out;
}

function trMergeSourcePreviewPayload(src){
  var f = TR.form || {};
  return {
    drive: src.drive || f.drive || '',
    name: f.name || '',
    share_url: src.share_url || '',
    share_code: src.share_code || '',
    source_folder_id: '0',
    source_folder_name: '根目录',
    recursive: true,
    filter: trSourceFilterPayload(src),
    rename_enabled: src.rename_enabled !== false,
    rename_rule: src.rename_enabled !== false ? (src.episode_regex || '') : '',
    rename_repl: src.rename_repl || '',
    rename_full: true,
    rename_mode: src.rename_mode === 'regex' ? 'regex' : 'smart',
    episode_regex: src.episode_regex || '',
    mapping: src.mapping || '',
    keep_langs: src.keep_langs || [],
    keep_ids: src.keep_ids || [],
    force_include_ids: src.force_include_ids || [],
    force_exclude_ids: src.force_exclude_ids || [],
    rename_overrides: src.rename_overrides || {},
    merge_versions: src.merge_versions !== false,
    merge_pick: src.merge_pick === 'worst' ? 'worst' : 'best',
    download_local: true,
    task_type: 'series'
  };
}

function trOpenMergeSourcePreview(src, filterMode){
  var f = TR.form || {};
  if(!f.name){ showToast('请先填写任务名，重命名预览需要用到', 'warning'); return; }
  var payload = trMergeSourcePreviewPayload(src);
  var keepFinal = f._finalItems;
  if(filterMode) payload.include_excluded = true;
  var after = function(){ try{ f._finalItems = keepFinal; }catch(e){} };
  if(filterMode){
    _trFilterSort = { key: '', dir: 'asc' };
    openPreviewModal('副音轨过滤预览', payload, renderFilterPreview,
                     {wide: true, afterRender: after});
  } else {
    openPreviewModal('副音轨重命名预览', payload, renderRenamePreview,
                     {afterRender: after});
  }
}

function openMergeSourceEditor(srcs, index, onSaved){
  var f = TR.form || {};
  var src = JSON.parse(JSON.stringify(srcs[index] || trDefaultMergeSource(f)));
  var old = document.getElementById('mergeSourceEditor');
  if(old && old.parentNode) old.parentNode.removeChild(old);
  var p = 'mgs';
  var mask = document.createElement('div');
  mask.className = 'modal-mask';
  mask.id = 'mergeSourceEditor';
  mask.innerHTML = '<div class="modal" style="width:1040px;max-width:97vw">'
    + '<div class="modal-head"><span>副音轨 ' + (index + 1) + '</span><button class="modal-x" type="button" title="关闭">×</button></div>'
    + '<div class="modal-body" style="max-height:74vh;overflow:auto;padding-bottom:10px">'
    + '<div class="tr-field" style="margin-bottom:10px"><label>网盘</label>'
    + '<select id="mgsDrive" class="tr-input" style="max-width:340px" data-drive-logo="1">'
    + '<option value="">请选择网盘</option>' + driveAccountOptions(src.drive || f.drive || '')
    + '</select>'
    + '<div class="tr-hint">副音轨可以使用与主任务不同的网盘；跨网盘时会在该网盘根目录建临时目录，任务结束自动删除。</div></div>'
    + '<div class="tr-field" style="margin-bottom:12px"><label>分享链接 / 提取码</label>'
    + '<div style="display:flex;gap:8px;align-items:center">'
    + '<input id="mgsUrl" class="tr-input" style="flex:1;min-width:0" value="' + esc(src.share_url || '') + '" placeholder="粘贴网盘分享链接">'
    + '<input id="mgsCode" class="tr-input" style="flex:0 0 110px;width:110px" value="' + esc(src.share_code || '') + '" placeholder="提取码">'
    + '<button class="btn primary" type="button" id="mgsResolve" style="flex:0 0 auto">解析链接</button>'
    + '</div>'
    + '<div class="tr-hint" id="mgsResolveHint">选好网盘后粘贴分享链接，点「解析链接」递归扫描整个分享。</div></div>'
    + '<div class="tr-sec-group"><div class="tr-sec-group-title">过滤条件 <span>过滤结果=同时满足所有勾选的条件的视频</span></div>'
    + trFilterHtml(src.filter, p) + '</div>'
    + '<div class="tr-sec-group"><div class="tr-sec-group-title">重命名 <label class="tr-hint" style="display:inline-flex;align-items:center;gap:5px;font-weight:400"><input type="checkbox" id="mgsRenameEnabled"' + (src.rename_enabled !== false ? ' checked' : '') + '> 启用</label></div>'
    + trRenameHtml(src, p) + '</div>'
    + '</div>'
    + '<div class="modal-foot"><button class="btn" type="button" id="mgsCancel">取消</button><button class="btn primary" type="button" id="mgsSave">保存</button></div>'
    + '</div>';
  document.body.appendChild(mask);
  mask.classList.add('active');
  if(typeof bringFloatFront === 'function') bringFloatFront(mask);

  function close(){ if(mask.parentNode) mask.parentNode.removeChild(mask); }
  function collectAll(){
    src.drive = String((document.getElementById('mgsDrive') || {}).value || '').trim();
    src.share_url = String((document.getElementById('mgsUrl') || {}).value || '').trim();
    src.share_code = String((document.getElementById('mgsCode') || {}).value || '').trim();
    collectFR();
  }
  var collectFR = trBindSourceFilterRename(mask, src, p, {
    preview: function(s){ trOpenMergeSourcePreview(s, false); },
    filterPreview: function(s){ trOpenMergeSourcePreview(s, true); },
    mapping: function(s){
      openMappingModal(s);
    }
  });

  document.getElementById('mgsResolve').onclick = function(){
    collectAll();
    if(!src.share_url){ showToast('请先填写分享链接', 'warning'); return; }
    var hint = document.getElementById('mgsResolveHint');
    if(hint) hint.textContent = '解析中…';
    trApi('POST', 'api/transfer/preview', trMergeSourcePreviewPayload(src)).then(function(res){
      if(!res.ok){
        if(hint) hint.textContent = '解析失败：' + (trMsg(res) || '');
        return;
      }
      var d = res.data || {};
      if(d.ok === false){
        if(hint) hint.textContent = '解析失败：' + (d.error || '');
        return;
      }
      if(hint){
        hint.textContent = '解析成功：扫描 ' + (d.total || 0) + ' 个文件，当前过滤命中 '
          + (d.matched || 0) + ' 个';
      }
    }).catch(function(e){
      if(hint) hint.textContent = '解析失败：' + String(e);
    });
  };
  mask.querySelector('.modal-x').onclick = close;
  document.getElementById('mgsCancel').onclick = close;
  document.getElementById('mgsSave').onclick = function(){
    collectAll();
    if(!src.share_url){ showToast('请填写分享链接', 'warning'); return; }
    srcs[index] = src;
    close();
    if(onSaved) onSaved();
  };
}

function trMergeExampleNames(f){
  var src = [];
  if(f && f._finalItems && f._finalItems.length){
    src = f._finalItems;
  } else if(f && f.preview && Array.isArray(f.preview.items)){
    src = f.preview.items.filter(function(x){
      return x && x.keep !== false && x.included !== false;
    });
  }
  var out = [];
  src.forEach(function(x){
    if(!x) return;
    var nm = String(x.new_name || x._newName || x.name || '').trim();
    if(nm && out.indexOf(nm) < 0) out.push(nm);
  });
  return out.slice(0, 3);
}

function trMergeTreeHtml(f, names){
  var joinCloud = f.cloud_join_target !== false;
  var joinLocal = f.local_join_target !== false;
  var folderEl = $('trTargetFolder');
  var folder = trCleanFolderName(String(folderEl ? folderEl.value : (f.target_folder || '')).trim());
  var localEl = $('trLocalPath');
  var localRoot = String(localEl ? localEl.value : (f.local_parent || '')).trim();
  var cloudEl = $('trCloudPath');
  var cloudRoot = String(cloudEl ? cloudEl.value : (f.cloud_parent_path || '')).trim() || '根目录';
  var lang = f.lang_folder_enabled ? trLangName(f) : '';
  var season = f.season_folder_enabled ? trSeasonName(f) : '';
  var useLocal = f.download_local !== false && !!localRoot;
  var root = useLocal ? localRoot : cloudRoot;
  var join = useLocal ? joinLocal : joinCloud;
  var baseParts = [];
  if(join && folder) baseParts.push(folder);
  if(lang) baseParts.push(lang);
  if(season) baseParts.push(season);
  if(!names || !names.length){
    return '<div class="tr-hint" style="padding:4px 0">暂无最终文件示例；请先在任务表单点击「预览」。</div>';
  }
  var tree = {};
  names.forEach(function(nm){
    var parts = baseParts.concat([nm]);
    var cur = tree;
    parts.forEach(function(seg){
      if(!cur[seg]) cur[seg] = { __children: {} };
      cur = cur[seg].__children;
    });
  });
  var lines = [];
  (function walk(node, prefix){
    var keys = Object.keys(node);
    keys.forEach(function(k, i){
      var last = i === keys.length - 1;
      var child = node[k];
      var isFile = !Object.keys(child.__children).length;
      lines.push(prefix + (last ? '└─ ' : '├─ ') + k + (isFile ? '' : '/'));
      if(!isFile) walk(child.__children, prefix + (last ? '   ' : '│  '));
    });
  })(tree, '');
  var title = useLocal ? '本地最终落盘示例（前 3 条）' : '网盘最终落盘示例（前 3 条）';
  return '<div class="tr-hint" style="font-weight:600;color:#333;margin-bottom:4px">' + esc(title) + '</div>'
    + '<div class="tr-hint" style="font-family:monospace;color:#555;margin-bottom:2px">' + esc(root) + '</div>'
    + '<pre style="margin:0;padding:8px 10px;background:#fafafa;border-radius:8px;font-size:12px;line-height:1.7;color:#333;overflow:auto;white-space:pre">'
    + esc(lines.join('\n')) + '</pre>';
}

function trRefreshMergeExample(f, box){
  if(!box || !f) return;
  var names = trMergeExampleNames(f);
  if(names.length){
    box.innerHTML = trMergeTreeHtml(f, names);
    return;
  }
  if(!f.share_url || !f.drive){
    box.innerHTML = trMergeTreeHtml(f, []);
    return;
  }
  box.innerHTML = '<div class="tr-hint" style="padding:4px 0">正在加载最终文件名示例…</div>';
  var payload = null;
  try{ payload = formPayload(); }catch(e){ payload = null; }
  if(!payload){ box.innerHTML = trMergeTreeHtml(f, []); return; }
  trApi('POST', 'api/transfer/preview', payload).then(function(res){
    if(!document.body.contains(box)) return;
    var items = (res.ok && res.data && res.data.items) || [];
    var list = [];
    items.forEach(function(x){
      if(!x || x.keep === false || x.included === false) return;
      var nm = String(x.new_name || x.name || '').trim();
      if(nm && list.indexOf(nm) < 0) list.push(nm);
    });
    box.innerHTML = trMergeTreeHtml(f, list.slice(0, 3));
  }).catch(function(){
    if(document.body.contains(box)) box.innerHTML = trMergeTreeHtml(f, []);
  });
}

function openMergeSettings(){
  var f = TR.form;
  if(!f) return;
  try{ if(typeof collectForm === 'function' && $('trName')) collectForm(); }catch(e){}
  var old = document.getElementById('mergeSettingsModal');
  if(old && old.parentNode) old.parentNode.removeChild(old);

  var srcs = (f.merge_sources || []).map(function(x){ return JSON.parse(JSON.stringify(x)); });

  var mask = document.createElement('div');
  mask.className = 'modal-mask';
  mask.id = 'mergeSettingsModal';
  mask.innerHTML = '<div class="modal" style="width:900px;max-width:96vw">'
    + '<div class="modal-head"><span>音轨合并设置</span><button class="modal-x" type="button" title="关闭">×</button></div>'
    + '<div class="modal-body" style="padding-bottom:10px">'
    + '<div id="mgExampleTree" style="margin-bottom:12px"></div>'
    + '<div style="display:flex;gap:8px;margin-bottom:12px">'
    + '<button class="btn primary" type="button" id="mgTabSub">副音轨 <span id="mgSubCount">0</span></button>'
    + '</div>'
    + '<div id="mgPanelSub">'
    + '<div class="tr-field"><label>副音轨链接</label>'
    + '<div id="mgSourceList"></div>'
    + '<div style="margin-top:8px"><button class="btn primary" type="button" id="mgSourceAdd">+ 添加副音轨</button></div>'
    + '<div class="tr-hint" style="margin-top:6px">每条副音轨用自己的过滤条件和重命名规则；合并时按最终文件名逐集配对，对不上一律跳过合并。</div>'
    + '</div>'
    + '</div>'
    + '</div>'
    + '<div class="modal-foot"><button class="btn" type="button" id="mgCancel">取消</button><button class="btn primary" type="button" id="mgSave">保存</button></div>'
    + '</div>';
  document.body.appendChild(mask);
  mask.classList.add('active');
  if(typeof bringFloatFront === 'function') bringFloatFront(mask);

  var exBox = document.getElementById('mgExampleTree');
  trRefreshMergeExample(f, exBox);

  function close(){ if(mask.parentNode) mask.parentNode.removeChild(mask); }
  function renderSources(){
    var box = document.getElementById('mgSourceList');
    var cnt = document.getElementById('mgSubCount');
    if(cnt) cnt.textContent = String(srcs.length);
    if(!box) return;
    if(!srcs.length){
      box.innerHTML = '<div class="tr-hint" style="padding:8px 0">还没有副音轨，点下面「添加副音轨」。</div>';
      return;
    }
    box.innerHTML = srcs.map(function(s, i){
      var url = String(s.share_url || '');
      var drv = s.drive || f.drive || '';
      return '<div style="display:flex;gap:6px;margin-bottom:6px;align-items:center">'
        + '<span class="tr-hint" style="flex:0 0 82px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="' + esc(trDriveName(drv)) + '">'
        + esc(trDriveName(drv) || '未选网盘') + '</span>'
        + '<input class="tr-input" style="flex:1;min-width:0" readonly value="' + esc(url) + '" placeholder="未填写链接，请点「编辑」" title="' + esc(url) + '">'
        + '<button class="btn" type="button" data-mg-edit="' + i + '">编辑</button>'
        + '<button class="btn danger" type="button" data-mg-del="' + i + '">删除</button>'
        + '</div>';
    }).join('');
    box.querySelectorAll('[data-mg-edit]').forEach(function(el){
      el.onclick = function(){
        openMergeSourceEditor(srcs, Number(el.getAttribute('data-mg-edit')), renderSources);
      };
    });
    box.querySelectorAll('[data-mg-del]').forEach(function(el){
      el.onclick = function(){
        var i = Number(el.getAttribute('data-mg-del'));
        confirmAction('确定删除这条副音轨吗？<br><span style="font-size:12px;color:#999">保存设置后才会生效。</span>', {
          title: '删除副音轨',
          okText: '删除',
          okCls: 'danger'
        }).then(function(yes){
          if(!yes) return;
          if(!document.body.contains(mask)) return;
          srcs.splice(i, 1);
          renderSources();
        });
      };
    });
  }
  renderSources();

  mask.querySelector('.modal-x').onclick = close;
  document.getElementById('mgCancel').onclick = close;
  document.getElementById('mgSourceAdd').onclick = function(){
    srcs.push(trDefaultMergeSource(f));
    renderSources();
  };
  document.getElementById('mgSave').onclick = function(){
    var emptyN = 0;
    var kept = [];
    srcs.forEach(function(s){
      if(String((s && s.share_url) || '').trim()) kept.push(s);
      else emptyN += 1;
    });
    srcs = kept;
    if(emptyN) showToast('已忽略 ' + emptyN + ' 条未填写链接的副音轨', 'warning');
    f.merge_output_dir = '';
    f.merge_cloud_temp_parent_id = '0';
    f.merge_cloud_temp_parent_path = '';
    f.merge_sources = srcs;
    f.merge_role = 'main';
    f.merge_pair_task_id = 0;
    f.merge_enabled = true;
    close();
    renderTaskForm();
  };
}

function trSyncReplTaskName(name){
  name = String(name || '').trim();
  var r = $('trRenameRepl');
  if(!r || !TR.form) return;
  var old = String(TR.form._replTaskName || '').trim();
  var v = String(r.value || '');
  var changed = false;
  var replName = name || '{task}';
  if(v.indexOf('{task}') >= 0){
    v = v.split('{task}').join(replName);
    changed = true;
  }
  if(v.indexOf('剧集名称') >= 0){
    v = v.split('剧集名称').join(replName);
    changed = true;
  }
  if(old && old !== name && old !== '{task}' && v.indexOf(old) >= 0){
    v = v.split(old).join(replName);
    changed = true;
  }
  TR.form._replTaskName = name || '';
  if(changed){
    r.value = v;
    TR.form.rename_repl = v;
  }
}

function renderTaskForm(){
  var f = TR.form;
  if(!f) return;
  if(f.task_type === 'movie'){ renderMovieForm(); return; }
  if(f.name && f.rename_repl){
    var _tname = String(f.name).trim();
    if(f.rename_repl.indexOf('{task}') >= 0){
      f.rename_repl = f.rename_repl.split('{task}').join(_tname);
    }
    if(f.rename_repl.indexOf('剧集名称') >= 0){
      f.rename_repl = f.rename_repl.split('剧集名称').join(_tname);
    }
    f._replTaskName = _tname;
  }
  var box = $('transferBody');
  if(box) box.classList.remove('tr-list-mode');
  var sc = box ? box.scrollTop : 0;
  var presetVal = trRegexPresetValue(f);
  var mergeSub = (f.merge_role === 'sub');
  var isVariety = (f.task_type === 'variety');
  var langFolderHtml = isVariety ? '' : '<span class="tr-season-opt"><label class="tr-join-opt"><input type="checkbox" id="trLangEnabled"' + (f.lang_folder_enabled ? ' checked' : '') + '> 语种</label><input id="trLangName" class="tr-season-input" maxlength="40" value="' + esc(f.lang_folder_name || '国语') + '"' + (f.lang_folder_enabled ? '' : ' disabled') + '></span>';
  var html = '<div class="tr-form">'
    + '<div class="tr-sec">'
    + '<div class="tr-grid">'
    + '<div class="tr-field" style="grid-column:1;grid-row:1"><label>任务名</label><input id="trName" class="tr-input" autocomplete="off" data-history-kind="transfer_name" value="' + esc(f.name || '') + '" placeholder="例如：每日追番"></div>'
    + '<div class="tr-field" style="grid-column:1;grid-row:2"><label>网盘</label><select id="trDrive" data-drive-logo="1" style="width:100%">'
    + '<option value="">请选择网盘</option>' + driveAccountOptions(f.drive || '')
    + '</select></div>'
    + '<div class="tr-field tr-split" style="grid-column:1;grid-row:3"><div class="tr-split-row"><div class="tr-split-main"><label>分享链接</label><input id="trUrl" class="tr-input" value="' + esc(f.share_url || '') + '" placeholder="分享链接"></div><div class="tr-split-code"><label>提取码</label><input id="trCode" class="tr-input" style="text-align:center" value="' + esc(f.share_code || '') + '" placeholder="可留空"></div></div></div>'
    + trScrapePanelHtml(f)
    + '<div class="tr-field" style="grid-column:1;grid-row:4"><button class="btn primary" id="trResolveBtn" style="width:100%">解析链接</button>'
    + trShareSummaryHtml()
    + '</div>'
    + '</div>'
    + '<div class="tr-sec-group"><div class="tr-sec-group-title">过滤条件 <span>过滤结果=同时满足所有勾选的条件的视频</span></div>' + trFilterHtml(f.filter, 'tr') + '</div>'
    + '<div class="tr-sec-group"><div class="tr-sec-group-title">重命名 <label class="tr-hint" style="display:inline-flex;align-items:center;gap:5px;font-weight:400"><input type="checkbox" id="trRenameEnabled"' + (f.rename_enabled ? ' checked' : '') + '> 启用</label></div>'
    + trRenameHtml(f, 'tr')
    + '</div>'
    + '<div class="tr-sec-group"><div class="tr-sec-group-title">目标目录</div>'
    + '<div class="tr-grid">'
    + '<div class="tr-field" style="grid-column:1;grid-row:1"><label>目标文件夹名 <span class="tr-join-opts"><label class="tr-join-opt"><input type="checkbox" id="trJoinCloud"' + (f.cloud_join_target === false ? '' : ' checked') + '> 网盘</label><label class="tr-join-opt"><input type="checkbox" id="trJoinLocal"' + (f.local_join_target === false ? '' : ' checked') + '> 本地</label>' + langFolderHtml + '<span class="tr-season-opt"><label class="tr-join-opt"><input type="checkbox" id="trSeasonEnabled"' + (f.season_folder_enabled ? ' checked' : '') + '> 季文件夹</label><input id="trSeasonName" class="tr-season-input" maxlength="40" value="' + esc(f.season_folder_name || 'S01') + '"' + (f.season_folder_enabled ? '' : ' disabled') + '></span></span></label><span class="tr-folder-wrap"><input id="trTargetFolder" class="tr-input" value="' + esc(f.target_folder || '') + '"><button type="button" class="tr-folder-clear btn primary" id="trTargetFolderClear" title="清空">清空</button></span><div class="tr-hint" id="trFolderHint"></div></div>'
    + '<div class="tr-field" style="grid-column:2;grid-row:1"><label>转存到网盘目录</label><div class="tr-path">'
    + '<input id="trCloudPath" class="tr-input tr-dir-input" value="' + esc(trCloudDisplayPath(f)) + '"><button class="btn" id="trPickCloud">选择</button>'
    + '<button type="button" class="tr-mode-btn" id="trSaveModeBtn" data-mode="' + (f.save_mode === 'incremental' ? 'incremental' : 'full') + '">'
    + (f.save_mode === 'incremental' ? '增量' : '全新') + '</button></div><div class="tr-hint" id="trCloudFinal" style="margin-top:5px"></div></div>'
    + '<div class="tr-field" style="grid-column:1;grid-row:2"><label class="tr-check-label"><input type="checkbox" id="trDownloadLocal"' + (f.download_local === false ? '' : ' checked') + '> 下载到本地硬盘</label><div class="tr-path">'
    + '<input id="trLocalPath" class="tr-input tr-dir-input" value="' + esc(f.local_parent || '') + '"' + (f.download_local === false ? ' disabled' : '') + '>'
    + '<button class="btn" id="trPickLocal"' + (f.download_local === false ? ' disabled' : '') + '>选择</button>'
    + '</div><div class="tr-hint" id="trLocalFinal" style="margin-top:5px"></div></div>'
    + '<div class="tr-field" style="grid-column:2;grid-row:2"><label class="tr-check-label"><input type="checkbox" id="trOtherEnabled"' + (f.other_enabled ? ' checked' : '') + (mergeSub ? ' disabled' : '') + '> 跨盘转存' + trOtherDriveLabel(f) + (mergeSub ? ' <span class="tr-hint">（由主任务执行）</span>' : '') + '</label><div class="tr-path">'
    + '<input id="trOtherCloudPath" class="tr-input tr-dir-input" value="' + esc(f.other_cloud_parent_path || '') + '" placeholder="勾选后选择目标网盘目录"' + (f.other_enabled && !mergeSub ? '' : ' disabled') + '>'
    + '<button class="btn" id="trPickOtherCloud"' + (f.other_enabled && !mergeSub ? '' : ' disabled') + '>选择</button>'
    + '<button type="button" class="tr-mode-btn" id="trOtherSaveModeBtn" data-mode="' + (f.other_save_mode === 'incremental' ? 'incremental' : 'full') + '"' + (f.other_enabled && !mergeSub ? '' : ' disabled') + '>'
    + (f.other_save_mode === 'incremental' ? '增量' : '全新') + '</button>'
    + '</div><div class="tr-hint" id="trOtherFinal" style="margin-top:5px"></div></div>'
    + '</div>'
    + '</div>'
    + '<div class="tr-double-row">'
    + '<div class="tr-sec-group"><div class="tr-sec-group-title">定时</div>'
    + '<div class="tr-field"><label class="tr-check-label"><input type="checkbox" id="trScheduleEnabled"' + (f.cron_enabled !== false ? ' checked' : '') + '> 启用定时</label>'
    + '<span class="tr-schedule-wrap" style="margin-top:8px;display:flex"><input id="trScheduleText" class="tr-input" readonly value="' + esc(trScheduleDesc(f.cron)) + '"><span class="tr-schedule-note">定时相同的不同任务，定时触发后按照列表顺序依次执行</span></span></div>'
    + '<div style="margin-top:8px"><button type="button" class="btn primary" id="trScheduleBtn">设置定时</button></div>'
    + '<div class="tr-hint" id="trScheduleHint" style="margin-top:6px">' + esc(trScheduleHintText(f)) + '</div>'
    + '</div>'
    + (isVariety ? '' : '<div class="tr-sec-group"><div class="tr-sec-group-title">音轨合并 <span>主任务自动下载副音轨链接并合并</span>'
    + '<label class="tr-check-label" style="margin-left:auto"><input type="checkbox" id="trMergeEnabled"'
    + (f.merge_enabled ? ' checked' : '')
    + '> 启用</label>'
    + '<button type="button" class="btn" id="trMergeSettings" style="padding:3px 10px;font-size:12px">设置</button></div>'
    + '<div class="tr-hint" id="trMergeSummary">' + trMergeSummary(f) + '</div>'
    + '</div>')
    + '</div>'
    + '</div>'
    + '<div class="tr-sec"><div class="tr-sec-title">飞牛影视库 <span>下载完成后刷新所选媒体库</span>' + (mergeSub ? '<span class="tr-hint">（由主任务执行）</span>' : '') + '<button type="button" class="btn" id="trMediaSettings" style="margin-left:auto;padding:3px 10px;font-size:12px"' + (mergeSub ? ' disabled' : '') + '>设置</button></div>'
    + (TR.mediaConfigured === false
        ? '<div style="display:flex;justify-content:center;padding:4px 0 6px"><button type="button" class="btn primary" id="trMediaLogin" style="padding:5px 18px;font-size:13px"' + (mergeSub ? ' disabled' : '') + '>登录</button></div>'
        : '<div class="tr-media-row"><select id="trMediaLib" class="tr-input"' + (mergeSub ? ' disabled' : '') + '>' + trLibOptions() + '</select><button class="btn" id="trReloadLibs"' + (mergeSub ? ' disabled' : '') + '>刷新库列表</button></div>')
    + '</div>'
    + '</div>';

  box.innerHTML = html;
  box.scrollTop = sc;
  trSetFoot('<button class="btn" id="trFormBack">返回</button>'
    + '<button class="btn primary" id="trFormSaveRun">保存</button>');

  bindTrTabs();
  $('trFormBack').onclick = function(){ trClearFormTemp(); TR.view = 'list'; loadTransferTasks(); };
  $('trFormSaveRun').onclick = function(){ saveTask(false); };
  trBindScrapePanel();
  $('trResolveBtn').onclick = function(){ resolveShareForForm(false); };
  $('trPickCloud').onclick = function(){
    collectForm();
    var f = TR.form;
    pickCloudDir(f.drive, function(id, path){
      f.cloud_parent_id = id;
      f.cloud_parent_path = path;
      TR.view = 'form';
      renderTaskForm();
      showToast('已选择云端目录', 'success');
    });
  };
  var modeBtn = $('trSaveModeBtn');
  if(modeBtn){
    var modeTipText = function(){
      return modeBtn.getAttribute('data-mode') === 'incremental'
        ? '当前：增量（保留已存在文件，只转存新增）。点击切换为全新'
        : '当前：全新（每次清空目标目录重新转存）。点击切换为增量';
    };
    modeBtn.onclick = function(){
      var next = modeBtn.getAttribute('data-mode') === 'incremental' ? 'full' : 'incremental';
      modeBtn.setAttribute('data-mode', next);
      modeBtn.textContent = next === 'incremental' ? '增量' : '全新';
      TR.form.save_mode = next;
    };
    modeBtn.addEventListener('mouseenter', function(ev){ hoverTipShow(ev, modeTipText()); });
    modeBtn.addEventListener('mousemove', hoverTipMove);
    modeBtn.addEventListener('mouseleave', hoverTipHide);
  }
  ['trJoinCloud', 'trJoinLocal'].forEach(function(id){
    var el = $(id);
    if(el) el.onchange = function(){
      collectForm();
      trUpdateTargetHints();
    };
  });
  var langChk = $('trLangEnabled'), langInput = $('trLangName');
  if(langChk) langChk.onchange = function(){
    TR.form.lang_folder_enabled = !!this.checked;
    if(langInput) langInput.disabled = !this.checked;
    trSyncJoinDisabled();
    trUpdateTargetHints();
  };
  if(langInput) langInput.oninput = function(){
    TR.form.lang_folder_name = String(this.value || '').trim();
    trUpdateTargetHints();
  };
  var seasonChk = $('trSeasonEnabled'), seasonInput = $('trSeasonName');
  if(seasonChk) seasonChk.onchange = function(){
    TR.form.season_folder_enabled = !!this.checked;
    if(seasonInput) seasonInput.disabled = !this.checked;
    trSyncJoinDisabled();
    trUpdateTargetHints();
  };
  if(seasonInput) seasonInput.oninput = function(){
    TR.form.season_folder_name = String(this.value || '').trim();
    trUpdateTargetHints();
  };
  var tfInput = $('trTargetFolder');
  if(tfInput){
    tfInput.oninput = function(){
      TR.form.target_folder = this.value;
      trUpdateTargetHints();
      trSyncJoinDisabled();
    };
    trSyncJoinDisabled();
  }
  ['trCloudPath', 'trLocalPath'].forEach(function(id){
    var el = $(id);
    if(el) el.oninput = function(){
      if(id === 'trCloudPath'){
        TR.form.cloud_parent_path = this.value;
        TR.form.cloud_parent_id = '';
      }else{
        TR.form.local_parent = this.value;
      }
      trUpdateTargetHints();
    };
  });
  var otherCloudEl = $('trOtherCloudPath');
  if(otherCloudEl) otherCloudEl.oninput = function(){
    TR.form.other_cloud_parent_path = this.value;
    trUpdateTargetHints();
  };
  var otherCb = $('trOtherEnabled');
  if(otherCb) otherCb.onchange = function(){
    var on = !!this.checked;
    TR.form.other_enabled = on;
    var inp = $('trOtherCloudPath'); if(inp) inp.disabled = !on;
    var pb = $('trPickOtherCloud'); if(pb) pb.disabled = !on;
    var mb = $('trOtherSaveModeBtn'); if(mb) mb.disabled = !on;
    trUpdateTargetHints();
  };
  $('trPickOtherCloud').onclick = function(){
    collectForm();
    var fm = TR.form;
    if(!String(fm.drive || '').trim()){
      showToast('请先选择网盘', 'warning');
      return;
    }
    pickOtherCloudDrive(fm.drive, function(acc){
      pickCloudDir(acc.id, function(id, path){
        fm.other_cloud_drive = acc.id;
        fm.other_cloud_parent_id = id;
        fm.other_cloud_parent_path = path;
        TR.view = 'form';
        renderTaskForm();
        showToast('已选择其他网盘目录', 'success');
      });
    });
  };
  var otherModeBtn = $('trOtherSaveModeBtn');
  if(otherModeBtn){
    otherModeBtn.onclick = function(){
      var next = otherModeBtn.getAttribute('data-mode') === 'incremental' ? 'full' : 'incremental';
      otherModeBtn.setAttribute('data-mode', next);
      otherModeBtn.textContent = next === 'incremental' ? '增量' : '全新';
      TR.form.other_save_mode = next;
    };
    otherModeBtn.addEventListener('mouseenter', function(ev){
      hoverTipShow(ev, otherModeBtn.getAttribute('data-mode') === 'incremental'
        ? '当前：增量（保留已存在文件，只转存新增）。点击切换为全新'
        : '当前：全新（每次清空目标目录重新转存）。点击切换为增量');
    });
    otherModeBtn.addEventListener('mousemove', hoverTipMove);
    otherModeBtn.addEventListener('mouseleave', hoverTipHide);
  }
  var dlCbTip = $('trDownloadLocal');
  if(dlCbTip) bindHoverTip(dlCbTip, '勾选=网盘转存后，把影视文件下载到本地NAS\n不勾选=网盘转存后任务结束');
  $('trPickLocal').onclick = function(){
    collectForm();
    if(typeof pickNasDir !== 'function'){ showToast('本地目录选择器不可用', 'danger'); return; }
    pickNasDir(function(path){
      TR.form.local_parent = path || '';
      renderTaskForm();
    });
  };
  var dlCb = $('trDownloadLocal');
  if(dlCb) dlCb.onchange = function(){
    var on = !!this.checked;
    TR.form.download_local = on;
    var lp = $('trLocalPath'); if(lp) lp.disabled = !on;
    var pl = $('trPickLocal'); if(pl) pl.disabled = !on;
    var mc = $('trMergeEnabled');
    if(mc) mc.disabled = false;
    var ms = $('trMergeSummary');
    if(ms) ms.innerHTML = trMergeSummary(TR.form);
    trUpdateTargetHints();
  };
  $('trRegexHelp').onclick = openRegexHelp;
  $('trMappingBtn').onclick = function(){ openMappingModal(); };
  $('trPreviewBtn').onclick = openRenamePreview;
  $('trFilterPreviewBtn').onclick = openFilterPreview;
  var sfxEx = $('trSuffixExclude'), sfxIn = $('trSuffixInclude');
  function setSuffixMode(m){
    TR.form.filter = TR.form.filter || {};
    var inp = $('trSuffixes');
    var oldMode = (TR.form.filter.suffix_mode === 'include') ? 'include' : 'exclude';
    if(inp){
      if(oldMode === 'include') TR.form.filter.suffixes_include = inp.value;
      else TR.form.filter.suffixes_exclude = inp.value;
    }
    TR.form.filter.suffix_mode = (m === 'include') ? 'include' : 'exclude';
    if(inp){
      inp.value = (TR.form.filter.suffix_mode === 'include'
        ? (TR.form.filter.suffixes_include || '')
        : (TR.form.filter.suffixes_exclude || ''));
    }
    if(sfxEx) sfxEx.className = 'tr-suffix-btn ' + (TR.form.filter.suffix_mode === 'exclude' ? 'active' : '');
    if(sfxIn) sfxIn.className = 'tr-suffix-btn ' + (TR.form.filter.suffix_mode === 'include' ? 'active' : '');
    trUpdateFilterDots();
  }
  if(sfxEx) sfxEx.onclick = function(){ setSuffixMode('exclude'); };
  if(sfxIn) sfxIn.onclick = function(){ setSuffixMode('include'); };
  $('trScheduleBtn').onclick = openScheduleModal;
  var scEn = $('trScheduleEnabled');
  if(scEn) scEn.onchange = function(){
    if(!TR.form) return;
    collectForm();
    TR.form.cron_enabled = !!this.checked;
    var hint = $('trScheduleHint');
    if(hint) hint.textContent = trScheduleHintText(TR.form);
  };
  var uzEl = $('trUnzipEnabled');
  if(uzEl){
    uzEl.onchange = function(){
      var p = $('trUnzipPassword');
      if(p) p.disabled = !this.checked;
      collectForm();
    };
    var uzPwd = $('trUnzipPassword');
    if(uzPwd) uzPwd.oninput = function(){ collectForm(); };
  }
  function setRenameMode(mode){
    var m = (mode === 'regex') ? 'regex' : 'smart';
    TR.form.rename_mode = m;
    collectForm();
    var ms = $('trModeSmart'), mr = $('trModeRegex');
    if(ms) ms.className = 'btn ' + (m === 'smart' ? 'primary' : '');
    if(mr) mr.className = 'btn ' + (m === 'regex' ? 'primary' : '');
    var r = $('trEpisodeRegex'), p = $('trRenameRepl');
    if(m === 'regex'){
      if(r && !String(r.value || '').trim()) r.value = TR_PRESET_EPISODE.rule;
      if(p && (!String(p.value || '').trim() || /\{(?:task|title|season|episode|year)/.test(p.value))){
        p.value = TR_PRESET_EPISODE_LEGACY_REPL;
      }
    }
    var en = $('trRenameEnabled');
    var enabled = !!(en && en.checked);
    if(r) r.disabled = !(enabled && m === 'regex');
    if(p) p.disabled = !enabled;
    var mb = $('trMappingBtn');
    if(mb) mb.disabled = !!(en && !en.checked);
    trUpdateRenameHint();
    trComputeSeriesSampleName();
  }
  var modeSmartEl = $('trModeSmart'), modeRegexEl = $('trModeRegex');
  if(modeSmartEl) modeSmartEl.onclick = function(){ setRenameMode('smart'); };
  if(modeRegexEl) modeRegexEl.onclick = function(){ setRenameMode('regex'); };
  var presetSel = $('trRegexPreset');
  if(presetSel){
    presetSel.onchange = function(){
      var v = this.value;
      var r = $('trEpisodeRegex'), p = $('trRenameRepl');
      if(v === 'episode'){
        if(r) r.value = TR_PRESET_EPISODE.rule;
        if(p) p.value = TR_PRESET_EPISODE.repl;
        var np = $('trNamePat');
        if(np && np.value === TR_PRESET_DATE.filter){
          np.value = '';
        }
        trUpdateFilterDots();
        trUpdateRenameHint();
      } else if(v === 'date'){
        if(r) r.value = TR_PRESET_DATE.rule;
        if(p) p.value = TR_PRESET_DATE.repl;
        if($('trNamePat')) $('trNamePat').value = TR_PRESET_DATE.filter;
        trUpdateFilterDots();
        trUpdateRenameHint();
      } else if(v === 'custom'){
        if(r) r.value = '';
        if(p) p.value = '';
        trUpdateRenameHint();
      }
    };
  }
  function renameRuleChanged(){
    // 正则变化后，如果之前没找到示例，允许重新扫描
    if(TR.form && !TR.form.sample_file){
      TR.form.sample_scanned = false;
      TR.form._sampleScanning = false;
    }
    trUpdateRenameHint();
    trComputeSeriesSampleName();
  }
  var epRuleEl = $('trEpisodeRegex');
  if(epRuleEl) epRuleEl.oninput = function(){
    var ps = $('trRegexPreset');
    if(ps) ps.value = 'custom';
    renameRuleChanged();
  };
  var epReplEl = $('trRenameRepl');
  if(epReplEl) epReplEl.oninput = renameRuleChanged;
  trUpdateRenameHint();
  trUpdateTargetHints();
  var reloadLibs = $('trReloadLibs');
  if(reloadLibs) reloadLibs.onclick = function(){ loadMediaLibraries(function(){ if(TR.view === 'form') renderTaskForm(); }); };
  $('trMediaSettings').onclick = openSettings;
  var _mergeCb = $('trMergeEnabled');
  if(_mergeCb) _mergeCb.onchange = function(){
    TR.form.merge_enabled = !!this.checked;
    var _sm = $('trMergeSummary');
    if(_sm) _sm.innerHTML = trMergeSummary(TR.form);
  };
  var _mergeSet = $('trMergeSettings');
  if(_mergeSet) _mergeSet.onclick = openMergeSettings;
  var mediaLogin = $('trMediaLogin');
  if(mediaLogin) mediaLogin.onclick = openSettings;
  ['trUrl', 'trCode'].forEach(function(id){
    var el = $(id);
    if(el) el.onblur = function(){ trAutoResolve(); };
  });
  $('trDrive').onchange = function(){
    collectForm();
    TR.form.drive = $('trDrive').value;
    trDropConflictingOtherDrive(TR.form.drive);
    if(TR.form.merge_cloud_temp_parent_path){
      TR.form.merge_cloud_temp_parent_id = '0';
      TR.form.merge_cloud_temp_parent_path = '';
      showToast('网盘已更换，请重新选择音轨合并的网盘中转目录', 'warning');
    }
    TR.form.share_ctx = null;
    TR.form.share_stack = [{id: '0', name: '根目录'}];
    TR.form.share_folders = [];
    TR.form.source_folder_id = '0';
    TR.form.source_folder_name = '根目录';
    TR.form.source_folder_path = '根目录';
    TR.form._resolveKey = '';
    TR.form._resolveErr = '';
    TR.form._resolvingKey = '';
    trClearSampleState(TR.form);
    renderTaskForm();
    trAutoResolve();
  };
  var ren = $('trRenameEnabled');
  if(ren){
    ren.onchange = function(){
      TR.form.rename_enabled = this.checked;
      var a = $('trEpisodeRegex'), b = $('trRenameRepl'), mb = $('trMappingBtn'), ps = $('trRegexPreset');
      var canEdit = this.checked && TR.form.rename_mode === 'regex';
      if(a) a.disabled = !canEdit;
      if(b) b.disabled = !this.checked;
      if(mb) mb.disabled = !this.checked;
      if(ps) ps.disabled = !this.checked;
      trUpdateRenameHint();
      trComputeSeriesSampleName();
    };
  }
  if($('trName')){
    $('trName').onchange = function(){
      var name = this.value.trim();
      TR.form.name = name;
      trSyncReplTaskName(name);
      trUpdateRenameHint();
      trComputeSeriesSampleName();
    };
    $('trName').oninput = function(){
      var name = this.value.trim();
      TR.form.name = name;
      trSyncReplTaskName(name);
      trUpdateRenameHint();
      trComputeSeriesSampleName();
      var tf = $('trTargetFolder');
      if(!tf || tf.dataset.manual === '1') return;
      if(tf.dataset.auto === '1' || (!tf.value && name)){
        var cleaned = trCleanFolderName(name);
        tf.value = cleaned;
        tf.dataset.auto = cleaned ? '1' : '';
        TR.form.target_folder = cleaned;
        var ce = $('trCloudPath');
        if(ce) ce.value = trCloudDisplayPath(TR.form);
        trUpdateTargetHints();
        trSyncJoinDisabled();
      }
    };
    var tfEl = $('trTargetFolder');
    if(tfEl) tfEl.oninput = function(){
      tfEl.dataset.auto = '';
      tfEl.dataset.manual = '1';
      TR.form.target_folder = tfEl.value;
      var ce = $('trCloudPath');
      if(ce) ce.value = trCloudDisplayPath(TR.form);
      trUpdateTargetHints();
      trSyncJoinDisabled();
    };
    var cloudDirEl = $('trCloudPath');
    if(cloudDirEl){
      cloudDirEl.oninput = trUpdateTargetHints;
      cloudDirEl.onchange = function(){
        var typed = String(this.value || '').trim();
        typed = trStripTargetSuffix(typed, TR.form.target_folder);
        var norm = typed.replace(/^\/+|\/+$/g, '');
        if(!norm || norm === '根目录'){
          TR.form.cloud_parent_id = '0';
          TR.form.cloud_parent_path = '';
          this.value = trCloudDisplayPath(TR.form);
          trUpdateTargetHints();
          return;
        }
        var last = String(TR.form.cloud_parent_path || '').replace(/^\/+|\/+$/g, '');
        // oninput 会清空 cloud_parent_id，必须一起判断，否则永远不解析
        if(norm === last && TR.form.cloud_parent_id){
          this.value = trCloudDisplayPath(TR.form);
          return;
        }
        var self = this;
        trResolveCloudPath(norm, function(res){
          if(!res){
            showToast('网盘目录不存在或不可达：' + norm, 'danger');
            self.value = trCloudDisplayPath(TR.form);
            return;
          }
          TR.form.cloud_parent_id = res.id;
          TR.form.cloud_parent_path = res.path;
          self.value = trCloudDisplayPath(TR.form);
          trUpdateTargetHints();
        });
      };
    }
    var localDirEl = $('trLocalPath');
    if(localDirEl){
      localDirEl.oninput = function(){ trUpdateTargetHints(); };
      localDirEl.onchange = function(){
        var typed = String(this.value || '').trim();
        if(!typed){ trUpdateTargetHints(); return; }
        var self = this;
        trCheckLocalPath(typed, function(res){
          if(!res.ok){
            showToast('本地目录不存在或不可达：' + (res.message || typed), 'danger');
            self.value = TR.form.local_parent || '';
            return;
          }
          TR.form.local_parent = res.path;
          self.value = res.path;
          trUpdateTargetHints();
        });
      };
    }
    var tfc = $('trTargetFolderClear');
    if(tfc) tfc.onclick = function(){
      var tf = $('trTargetFolder');
      if(!tf) return;
      tf.value = '';
      tf.dataset.auto = '';
      tf.dataset.manual = '1';
      TR.form.target_folder = '';
      trUpdateTargetHints();
    };
  }
  // 编辑已有任务时也要能清空目标文件夹（原来只在新建立分支绑定）
  var tfcEdit = $('trTargetFolderClear');
  if(tfcEdit) tfcEdit.onclick = function(){
    var tf = $('trTargetFolder');
    if(!tf) return;
    tf.value = '';
    tf.dataset.auto = '';
    tf.dataset.manual = '1';
    TR.form.target_folder = '';
    trUpdateTargetHints();
  };
  var urlEl = $('trUrl'), codeEl = $('trCode');
  function autoFillCode(){
    if(!urlEl || !codeEl) return;
    var pwd = trExtractPwd(urlEl.value);
    if(pwd && (!codeEl.value || codeEl.dataset.auto === '1')){
      codeEl.value = pwd;
      codeEl.dataset.auto = '1';
    }
  }
  if(codeEl){
    if(f.share_code) codeEl.dataset.auto = '';
    codeEl.oninput = function(){ codeEl.dataset.auto = ''; };
  }
  if(urlEl){
    urlEl.oninput = autoFillCode;
    urlEl.onchange = function(){
      var u = this.value.trim();
      // 先把用户输入写回表单模型：下面重置后会重绘表单，重绘用 f.share_url 渲染输入框，
      // 不同步的话新链接会被旧链接覆盖（编辑任务改分享链接时必现）
      TR.form.share_url = u;
      TR.form.share_code = trVal('trCode');
      var ctxUrl = (TR.form.share_ctx && TR.form.share_ctx.share_url) || '';
      if(u && ctxUrl && u !== ctxUrl){
        TR.form.share_ctx = null;
        TR.form.share_stack = [{id: '0', name: '根目录'}];
        TR.form.share_folders = [];
        TR.form.share_err = '';
        TR.form.source_folder_id = '0';
        TR.form.source_folder_name = '根目录';
        TR.form.source_folder_path = '根目录';
        TR.form.sample_file = '';
        renderTaskForm();
        // 重绘会移除原输入框，onblur 不一定会再触发，这里主动用新链接解析
        trAutoResolve();
      }
    };
  }
  autoFillCode();
  ['trNamePat', 'trEpMin', 'trEpMax', 'trAfter', 'trSuffixes', 'trSizeMin', 'trSizeMax'].forEach(function(id){
    var el = $(id);
    if(el) el.oninput = trUpdateFilterDots;
  });
  var dateClear = $('trDateClear');
  if(dateClear) dateClear.onclick = function(){
    var d = $('trAfter');
    if(d) d.value = '';
    trUpdateFilterDots();
  };
  var datePick = $('trDatePick');
  if(datePick) datePick.onclick = function(){
    var d = $('trAfter');
    if(!d) return;
    if(typeof d.showPicker === 'function'){
      try{ d.showPicker(); }catch(e){ d.focus(); }
    } else {
      d.focus(); d.click();
    }
  };
  trUpdateFilterDots();
  bindShareBrowser();
}

function bindShareBrowser(){
  var box = $('transferBody');
  if(!box) return;
  box.querySelectorAll('[data-share-enter]').forEach(function(el){
    el.onclick = function(){
      collectForm();
      var id = el.getAttribute('data-share-enter');
      var name = el.getAttribute('data-share-name') || id;
      TR.form.share_stack = (TR.form.share_stack || []).concat([{id: id, name: name}]);
      loadShareFolders(id);
    };
  });
  box.querySelectorAll('[data-share-pick]').forEach(function(el){
    el.onclick = function(){
      collectForm();
      TR.form.source_folder_id = el.getAttribute('data-share-pick') || '0';
      TR.form.source_folder_name = el.getAttribute('data-share-name') || '根目录';
      var _st = TR.form.share_stack || [];
      var _names = _st.map(function(x){ return String(x.name || '').trim(); }).filter(Boolean);
      var _pickName = String(TR.form.source_folder_name || '').trim();
      if(_pickName && _names[_names.length - 1] !== _pickName) _names.push(_pickName);
      TR.form.source_folder_path = _names.join('/') || '根目录';
      renderTaskForm();
      showToast('已选择来源文件夹：' + TR.form.source_folder_name, 'success');
    };
  });
  var root = box.querySelector('[data-share-root]');
  if(root) root.onclick = function(){ collectForm(); TR.form.share_stack = [{ id: '0', name: '根目录' }]; loadShareFolders('0'); };
  var up = box.querySelector('[data-share-up]');
  if(up) up.onclick = function(){
    collectForm();
    var st = TR.form.share_stack || [];
    if(st.length <= 1) return;
    st.pop();
    TR.form.share_stack = st;
    loadShareFolders(st[st.length - 1].id || '0');
  };
  box.querySelectorAll('[data-share-jump]').forEach(function(el){
    el.onclick = function(){
      collectForm();
      var i = Number(el.getAttribute('data-share-jump'));
      var st = (TR.form.share_stack || []).slice(0, i + 1);
      TR.form.share_stack = st;
      loadShareFolders(st[st.length - 1].id || '0');
    };
  });
}

function collectForm(){
  var f = TR.form;
  if(!f) return;
  var name = $('trName');
  if(!name) return;
  f.name = trVal('trName');
  f.drive = $('trDrive') ? $('trDrive').value : f.drive;
  f.share_url = trVal('trUrl');
  f.share_code = trVal('trCode');
  f.cron = TR.form.cron || '';
  if($('trScheduleEnabled')) f.cron_enabled = !!$('trScheduleEnabled').checked;
  f.target_folder = trCleanFolderName(trVal('trTargetFolder'));
  var tfInput = $('trTargetFolder');
  if(tfInput && tfInput.value !== f.target_folder) tfInput.value = f.target_folder;
  var ocpEl = $('trOtherCloudPath');
  if(ocpEl) f.other_cloud_parent_path = ocpEl.value.trim();
  if($('trOtherEnabled')) f.other_enabled = !!$('trOtherEnabled').checked;
  if($('trJoinCloud')) f.cloud_join_target = !!$('trJoinCloud').checked;
  if($('trJoinLocal')) f.local_join_target = !!$('trJoinLocal').checked;
  if($('trLangEnabled')) f.lang_folder_enabled = !!$('trLangEnabled').checked;
  if($('trLangName')) f.lang_folder_name = trCleanFolderName($('trLangName').value || '') || '国语';
  if($('trSeasonEnabled')) f.season_folder_enabled = !!$('trSeasonEnabled').checked;
  if($('trSeasonName')) f.season_folder_name = trCleanFolderName($('trSeasonName').value || '') || 'S01';
  if($('trDownloadLocal')) f.download_local = !!$('trDownloadLocal').checked;
  if($('trMergeEnabled')) f.merge_enabled = !!$('trMergeEnabled').checked;
  var modeBtn = $('trSaveModeBtn');
  if(modeBtn) f.save_mode = modeBtn.getAttribute('data-mode') === 'incremental' ? 'incremental' : 'full';
  f.recursive = $('trRecursive') ? !!$('trRecursive').checked : f.recursive;
  if($('trUnzipEnabled')){
    f.unzip_enabled = !!$('trUnzipEnabled').checked;
    f.unzip_password = $('trUnzipPassword') ? String($('trUnzipPassword').value || '') : '';
  }
  f.episode_regex = trVal('trEpisodeRegex');
  f.rename_enabled = $('trRenameEnabled') ? !!$('trRenameEnabled').checked : (f.rename_enabled !== false);
  f.rename_mode = (TR.form.rename_mode === 'regex') ? 'regex' : 'smart';
  f.rename_rule = f.rename_enabled ? f.episode_regex : '';
  f.rename_repl = trVal('trRenameRepl');
  f.rename_full = true;
  f.mapping = TR.form.mapping || '';
  // 启用/停用由列表按钮单独控制；编辑表单只编辑定时（cron），保存时保留原启用状态

  if($('trMediaLib')){
    f.media_library_guid = $('trMediaLib').value || '';
    var opt = $('trMediaLib').selectedOptions && $('trMediaLib').selectedOptions[0];
    f.media_library_name = opt ? (opt.getAttribute('data-name') || '') : '';
  }
  f.task_type = (f.task_type === 'movie') ? 'movie'
    : (f.task_type === 'variety' ? 'variety' : 'series');
  f.parsed_once = !!f.parsed_once;
  // 刮削设置（电影/剧集共用）
  if($('trScrapeEnabled')) f.scrape_enabled = !!$('trScrapeEnabled').checked;
  f.scrape_overwrite = true;
  f.scrape_thumb = true;
  if($('trScrapeTrace')) f.scrape_trace = !!$('trScrapeTrace').checked;
  if($('trScrapeTraceCount')){
    var _tn = parseInt($('trScrapeTraceCount').value, 10);
    f.scrape_trace_count = (!_tn || _tn < 1) ? 1 : Math.min(9999, _tn);
  }
  if($('trScrapeQuery')) f.scrape_query = String($('trScrapeQuery').value || '').trim();
  if($('trScrapeSeason')){
    var _sv = String($('trScrapeSeason').value == null ? '' : $('trScrapeSeason').value).trim();
    var _sn = _sv === '' ? -1 : parseInt(_sv, 10);
    f.scrape_season = (isNaN(_sn) || _sn < 0) ? -1 : _sn;
  }
  if(f.task_type === 'movie'){
    f.scrape_category = 'movie';
    // 电影按文件单独刮削：只有勾选且选了 TMDB 的文件才算启用
    f.scrape_enabled = Object.keys(f.movie_sel || {}).some(function(id){
      var x = f.movie_sel[id];
      return !!(x && Number(x.tmdb_id || 0));
    });
    f.scrape_tmdb_id = 0;
    f.scrape_tmdb_kind = '';
    f.scrape_tmdb_title = '';
    f.scrape_tmdb_year = '';
    f.scrape_tmdb_poster = '';
    f.scrape_meta_poster = '';
    f.scrape_season = -1;
    f.scrape_seasons = [];
    f.scrape_seasons_tid = 0;
    f.scrape_seasons_loading = false;
    f.scrape_seasons_err = '';
  } else if(f.task_type === 'variety'){
    f.scrape_category = 'variety';
  } else {
    var catBtn = document.querySelector('[data-scrape-cat].active');
    f.scrape_category = catBtn ? (catBtn.getAttribute('data-scrape-cat') || 'tv') : (f.scrape_category || 'tv');
  }
  // 电影任务只有通用字段，跳过剧集专有字段，避免切换标签时覆盖剧集草稿
  if(f.task_type === 'movie') return;
  var fpName = trVal('trNamePat');
  var fpSuffix = trVal('trSuffixes');
  var fpAfter = trVal('trAfter');
  var fpEpMin = trNum('trEpMin'), fpEpMax = trNum('trEpMax');
  var fpSizeMin = trNum('trSizeMin'), fpSizeMax = trNum('trSizeMax');
  f.filter = {
    mtime: !!fpAfter,
    mtime_after: fpAfter, mtime_before: '',
    suffix: !!fpSuffix,
    suffix_mode: (TR.form.filter && TR.form.filter.suffix_mode === 'include') ? 'include' : 'exclude',
    suffixes: fpSuffix,
    suffixes_exclude: ((TR.form.filter && TR.form.filter.suffix_mode === 'include')
      ? (TR.form.filter.suffixes_exclude || '') : fpSuffix),
    suffixes_include: ((TR.form.filter && TR.form.filter.suffix_mode === 'include')
      ? fpSuffix : (TR.form.filter.suffixes_include || '')),
    episode: (fpEpMin !== '' || fpEpMax !== ''),
    episode_min: fpEpMin, episode_max: fpEpMax,
    name: !!fpName,
    name_pattern: fpName,
    size: (fpSizeMin !== '' || fpSizeMax !== ''),
    size_min_mb: fpSizeMin, size_max_mb: fpSizeMax,
  };
}

function trFilterPayload(){
  var f = TR.form.filter || {};
  var out = {};
  if(f.mtime){
    if(f.mtime_after) out.mtime_after = f.mtime_after;
    if(f.mtime_before) out.mtime_before = f.mtime_before;
  }
  if(f.suffix && f.suffixes){ out.suffixes = f.suffixes; out.suffix_mode = f.suffix_mode === 'include' ? 'include' : 'exclude'; }
  if(f.episode){
    if(f.episode_min !== '') out.episode_min = f.episode_min;
    if(f.episode_max !== '') out.episode_max = f.episode_max;
  }
  if(f.name && f.name_pattern) out.name_pattern = f.name_pattern;
  if(f.size){
    if(f.size_min_mb !== '') out.size_min_mb = f.size_min_mb;
    if(f.size_max_mb !== '') out.size_max_mb = f.size_max_mb;
  }
  return out;
}

function formPayload(){
  var f = TR.form;
  return {
    name: f.name || '未命名任务',
    drive: f.drive,
    share_url: f.share_url,
    share_code: f.share_code,
    cron: f.cron || '',
    cron_enabled: f.cron_enabled !== false,
    source_folder_id: f.source_folder_id || '0',
    source_folder_name: f.source_folder_name || '根目录',
    source_folder_path: f.source_folder_path || f.source_folder_name || '根目录',
    recursive: f.recursive,
    unzip_enabled: !!f.unzip_enabled,
    unzip_password: f.unzip_password || '',
    cloud_parent_id: f.cloud_parent_id || '0',
    cloud_parent_path: f.cloud_parent_path || '根目录',
    local_parent: f.local_parent || '',
    download_local: f.download_local !== false,
    merge_enabled: !!f.merge_enabled,
    merge_role: f.merge_role || '',
    merge_pair_task_id: Number(f.merge_pair_task_id || 0) || 0,
    merge_output_dir: f.merge_output_dir || '',
    merge_cloud_temp_parent_id: String(f.merge_cloud_temp_parent_id || '0'),
    merge_cloud_temp_parent_path: f.merge_cloud_temp_parent_path || '',
    merge_sources: (f.merge_sources || []).map(function(s){
      return {
        drive: s.drive || '',
        share_url: s.share_url || '',
        share_code: s.share_code || '',
        filter: trSourceFilterPayload(s),
        rename_enabled: s.rename_enabled !== false,
        rename_mode: s.rename_mode === 'regex' ? 'regex' : 'smart',
        rename_rule: (s.rename_enabled !== false) ? (s.episode_regex || '') : '',
        rename_repl: s.rename_repl || '',
        rename_full: true,
        episode_regex: s.episode_regex || '',
        mapping: s.mapping || '',
        merge_versions: s.merge_versions !== false,
        merge_pick: s.merge_pick === 'worst' ? 'worst' : 'best',
        keep_langs: Array.isArray(s.keep_langs) ? s.keep_langs : [],
        keep_ids: Array.isArray(s.keep_ids) ? s.keep_ids : [],
        force_include_ids: Array.isArray(s.force_include_ids) ? s.force_include_ids : [],
        force_exclude_ids: Array.isArray(s.force_exclude_ids) ? s.force_exclude_ids : [],
        rename_overrides: (s.rename_overrides && typeof s.rename_overrides === 'object')
          ? s.rename_overrides : {}
      };
    }),
    save_mode: f.save_mode === 'incremental' ? 'incremental' : 'full',
    other_enabled: !!f.other_enabled,
    other_cloud_drive: f.other_cloud_drive || '',
    other_cloud_parent_id: f.other_cloud_parent_id || '0',
    other_cloud_parent_path: f.other_cloud_parent_path || '',
    other_save_mode: f.other_save_mode === 'incremental' ? 'incremental' : 'full',
    cloud_join_target: f.cloud_join_target !== false,
    local_join_target: f.local_join_target !== false,
    lang_folder_enabled: !!f.lang_folder_enabled,
    lang_folder_name: f.lang_folder_name || '国语',
    season_folder_enabled: !!f.season_folder_enabled,
    season_folder_name: f.season_folder_name || 'S01',
    target_folder: f.target_folder || '',
    filter: trFilterPayload(),
    rename_rule: f.rename_rule || '',
    rename_repl: f.rename_repl || '',
    rename_full: !!f.rename_full,
    rename_mode: f.rename_mode === 'regex' ? 'regex' : 'smart',
    episode_regex: f.episode_regex || '',
    mapping: f.mapping || '',
    media_library_guid: f.media_library_guid || '',
    media_library_name: f.media_library_name || '',
    task_type: f.task_type === 'movie' ? 'movie'
      : (f.task_type === 'variety' ? 'variety' : 'series'),
    movie_files: f.task_type === 'movie' ? trMovieSelected() : [],
    keep_langs: Array.isArray(f.keep_langs) ? f.keep_langs : [],
    keep_ids: Array.isArray(f.keep_ids) ? f.keep_ids : [],
    force_include_ids: Array.isArray(f.force_include_ids) ? f.force_include_ids : [],
    force_exclude_ids: Array.isArray(f.force_exclude_ids) ? f.force_exclude_ids : [],
    rename_overrides: (f.rename_overrides && typeof f.rename_overrides === 'object') ? f.rename_overrides : {},
    merge_pick: f.merge_pick === 'worst' ? 'worst' : 'best',
    merge_versions: f.merge_versions !== false,
    parsed_once: !!f.parsed_once,
    enabled: !!f.enabled,
    scrape_enabled: !!f.scrape_enabled,
    scrape_category: f.task_type === 'movie' ? 'movie'
      : (f.task_type === 'variety' ? 'variety' : (f.scrape_category || 'tv')),
    scrape_tmdb_id: Number(f.scrape_tmdb_id || 0) || 0,
    scrape_tmdb_kind: f.scrape_tmdb_kind || '',
    scrape_tmdb_title: f.scrape_tmdb_title || '',
    scrape_tmdb_year: f.scrape_tmdb_year || '',
    scrape_tmdb_poster: f.scrape_tmdb_poster || '',
    scrape_meta_id: Number(f.scrape_meta_id || 0) || 0,
    scrape_overwrite: true,
    scrape_thumb: true,
    scrape_trace: !!f.scrape_trace,
    scrape_trace_count: Number(f.scrape_trace_count || 10) || 10,
    scrape_season: (f.task_type === 'movie' ? -1 : trScrapeSelSeason(f)),
  };
}

function resolveShareForForm(silent){
  collectForm();
  var f = TR.form;
  if(!f.share_url){ if(!silent) showToast('请先填写分享链接', 'warning'); return; }
  if(!f.drive){
    if(!silent) showToast('请先选择网盘', 'warning');
    return;
  }
  if(!silent) showToast('解析中…', 'success', 1200);
  trApi('POST', 'api/share/' + encodeURIComponent(f.drive) + '/resolve',
        {url: f.share_url, code: f.share_code}).then(function(res){
    if(!res.ok){
      TR.form.share_err = trMsg(res);
      TR.form.share_folders = [];
      renderTaskForm();
      if(!silent) showToast('解析失败：' + trMsg(res), 'danger');
      return;
    }
    TR.form.share_ctx = res.data.share_ctx;
    TR.form.share_stack = [{id: '0', name: '根目录'}];
    TR.form.share_folders = [];
    TR.form.share_err = '';
    TR.form.parsed_once = true;
    TR.form._finalItems = null;
    TR.form._resolveErr = '';
    TR.form._resolveKey = trShareKey(TR.form);
    trEnsureSample();
    if(!silent){
      openSourceModal();
      showToast('解析成功', 'success');
    }else if(TR.view === 'form'){
      renderTaskForm();
    }
  }).catch(function(e){
    TR.form.share_err = String(e);
    if(!silent) showToast('解析失败：' + e, 'danger');
  });
}

function loadShareFolders(fid, cb){
  var f = TR.form;
  if(!f || !f.share_ctx) return;
  trApi('POST', 'api/share/list', {
    drive: f.drive, share_ctx: f.share_ctx, folder_id: fid || '0'
  }).then(function(res){
    if(!res.ok){
      f.share_err = trMsg(res);
      renderTaskForm();
      showToast('读取分享目录失败：' + trMsg(res), 'danger');
      return;
    }
    var items = (res.data.items || []).filter(function(x){ return x.is_dir; });
    f.share_folders = items;
    f.share_err = '';
    renderTaskForm();
    if(cb) cb();
  }).catch(function(e){ f.share_err = String(e); renderTaskForm(); showToast('读取分享目录失败：' + e, 'danger'); });
}

function openSourceModal(){
  var f = TR.form;
  if(!f || !f.share_ctx) return;
  TR.source = {
    stack: [{id: '0', name: '根目录'}],
    items: [],
    err: '',
    loading: false,
    recursive: !!f.recursive,
  };
  loadSourceItems('0');
  var m = $('trSourceModal');
  if(m){
    m.classList.add('active');
    if(typeof bringFloatFront === 'function') bringFloatFront(m);
  }
}

function closeSourceModal(){
  var m = $('trSourceModal');
  if(m) m.classList.remove('active');
}

function sourceCur(){
  var s = TR.source;
  var st = (s && s.stack) || [];
  return st[st.length - 1] || {id: '0', name: '根目录'};
}

function sourceFileType(x){
  if(x && x.is_dir) return '文件夹';
  var name = String((x && x.name) || '');
  var i = name.lastIndexOf('.');
  if(i <= 0 || i === name.length - 1) return '未知文件';
  return name.slice(i + 1).toLowerCase();
}

function sourceIsVideoName(name){
  var ext = String(name || '').split('.').pop().toLowerCase();
  return ['mp4','mkv','avi','mov','wmv','flv','ts','m2ts','rmvb','webm','mpg','mpeg','m4v','3gp'].indexOf(ext) >= 0;
}

function sourceFirstVideo(items){
  for(var i = 0; i < (items || []).length; i++){
    var x = items[i];
    if(x && !x.is_dir && sourceIsVideoName(x.name)) return x.name;
  }
  return '';
}

function findFirstVideoInDir(fid, cb, budget){
  var f = TR.form;
  if(!f || !f.share_ctx){ cb(''); return; }
  trApi('POST', 'api/share/list', {
    drive: f.drive, share_ctx: f.share_ctx, folder_id: fid || '0'
  }).then(function(res){
    if(!res.ok){ cb(''); return; }
    var items = res.data.items || [];
    var v = sourceFirstVideo(items);
    if(v){ cb(v); return; }
    var dirs = items.filter(function(x){ return x.is_dir; });
    var idx = 0;
    (function next(){
      if(idx >= dirs.length || (budget && budget.n >= 20)){ cb(''); return; }
      if(budget) budget.n++;
      findFirstVideoInDir(dirs[idx++].id, function(name){
        if(name) cb(name); else next();
      }, budget);
    })();
  }).catch(function(){ cb(''); });
}

function loadSourceItems(fid){
  var f = TR.form, s = TR.source;
  if(!f || !s || !f.share_ctx) return;
  s.loading = true;
  s.items = [];
  s.err = '';
  renderSourceModal();
  trApi('POST', 'api/share/list', {
    drive: f.drive, share_ctx: f.share_ctx, folder_id: fid || '0'
  }).then(function(res){
    if(!res.ok){
      s.loading = false;
      s.err = trMsg(res);
      renderSourceModal();
      return;
    }
    var items = res.data.items || [];
    items.sort(function(a, b){
      if(!!a.is_dir !== !!b.is_dir) return a.is_dir ? -1 : 1;
      return String(a.name || '').localeCompare(String(b.name || ''), 'zh-Hans-CN', {numeric:true, sensitivity:'base'});
    });
    var firstFile = null, firstVideo = null;
    for(var i = 0; i < items.length; i++){
      if(items[i].is_dir) continue;
      if(!firstFile) firstFile = items[i];
      if(!firstVideo && sourceIsVideoName(items[i].name)) firstVideo = items[i];
    }
    // 示例只取视频文件；目录里只有图片/字幕时不要拿它们当重命名示例
    s.sample = firstVideo ? firstVideo.name : '';
    s.items = items;
    s.loading = false;
    s.err = '';
    renderSourceModal();
  }).catch(function(e){
    s.loading = false;
    s.err = String(e);
    renderSourceModal();
  });
}

function renderSourceModal(){
  var s = TR.source;
  var body = $('trSourceBody'), foot = $('trSourceFoot');
  if(!s || !body || !foot) return;
  var srcDirs = 0;
  (s.items || []).forEach(function(x){ if(x && x.is_dir) srcDirs++; });
  var srcFiles = (s.items || []).length - srcDirs;
  var srcCount = '<span class="tr-src-count">共 ' + srcFiles + ' 个文件 · ' + srcDirs + ' 个文件夹</span>';
  var rows = '';
  if(s.stack.length > 1){
    rows += '<tr class="tr-src-dir" data-src-up="1"><td><span class="tr-src-name">📁 ..</span></td><td>—</td><td>—</td><td>上级目录</td></tr>';
  }
  (s.items || []).forEach(function(x){
    var isDir = !!x.is_dir;
    rows += '<tr class="' + (isDir ? 'tr-src-dir' : '') + '"' + (isDir ? ' data-src-enter="' + esc(x.id) + '" data-src-name="' + esc(x.name) + '"' : '') + '>'
      + '<td><span class="tr-src-name">' + fileTypeIcon(x.name, isDir) + ' ' + esc(x.name || '') + '</span>'
      + (isDir ? '' : '<button class="btn tr-src-copy" data-src-copy="' + esc(x.name || '') + '" title="复制文件名">复制文件名</button>')
      + '</td>'
      + '<td>' + (isDir ? '—' : esc(fmtSize(Number(x.size) || 0))) + '</td>'
      + '<td>' + esc(trShortTime((Number(x.mtime) || 0) / 1000)) + '</td>'
      + '<td>' + esc(sourceFileType(x)) + '</td>'
      + '</tr>';
  });
  if(!rows){
    rows = '<tr><td colspan="4" class="tr-src-empty">这个目录是空的</td></tr>';
  }
  body.innerHTML = (s.err ? '<div class="tr-err-banner">' + esc(zhText(s.err)) + '</div>' : '')
    + (s.loading
      ? '<div class="tr-src-empty">加载中…</div>'
      : '<table class="tr-src-table"><thead><tr><th>文件名' + srcCount + '</th><th style="width:110px">大小</th><th style="width:150px">修改日期</th><th style="width:100px">文件类型</th></tr></thead><tbody>' + rows + '</tbody></table>');
  foot.innerHTML = '<label class="tr-hint" style="margin-right:auto;white-space:nowrap"><input type="checkbox" id="trSrcRecursive"' + (s.recursive ? ' checked' : '') + '> 递归扫描子文件夹</label>'
    + '<button class="btn" id="trSrcClose">关闭</button>'
    + '<button class="btn primary" id="trSrcUse">使用当前位置</button>';
  var rec = $('trSrcRecursive');
  if(rec) rec.onchange = function(){ s.recursive = this.checked; };
  body.querySelectorAll('[data-src-enter]').forEach(function(el){
    el.onclick = function(){
      var id = el.getAttribute('data-src-enter');
      var name = el.getAttribute('data-src-name') || id;
      s.stack = (s.stack || []).concat([{id: id, name: name}]);
      loadSourceItems(id);
    };
  });
  body.querySelectorAll('[data-src-copy]').forEach(function(el){
    el.onclick = function(ev){
      ev.stopPropagation();
      var name = el.getAttribute('data-src-copy') || '';
      if(typeof copyTextValue === 'function') copyTextValue(name, '文件名已复制');
      else showToast('复制失败，请手动选择文件名复制', 'danger');
    };
  });
  var up = body.querySelector('[data-src-up]');
  if(up) up.onclick = function(){
    if(!s.stack || s.stack.length <= 1) return;
    s.stack.pop();
    loadSourceItems(sourceCur().id || '0');
  };
  $('trSrcClose').onclick = function(){ closeSourceModal(); };
  $('trSrcUse').onclick = function(){
    var f = TR.form;
    if(!f) return;
    var c = sourceCur();
    f.source_folder_id = String(c.id || '0');
    f.source_folder_name = c.name || '根目录';
    var _names = (s.stack || []).map(function(x){ return String(x.name || '').trim(); }).filter(Boolean);
    f.source_folder_path = _names.join('/') || '根目录';
    f.recursive = !!s.recursive;
    TR.sampleToken = (TR.sampleToken || 0) + 1;
    var immediateVideo = sourceFirstVideo(s.items || []);
    f.sample_file = s.recursive ? immediateVideo : (s.sample || '');
    f.sample_candidates = [];
    f.sample_success = '';
    f.sample_scanned = false;
    f._seriesSampleFileName = '';
    closeSourceModal();
    renderTaskForm();
    showToast('已选择来源目录', 'success');
    trScanSample();
    trComputeSeriesSampleName();
  };
}

function openMappingModal(target){
  var m = $('trMappingModal');
  if(!m) return;
  var obj = target || TR.form;
  var ta = $('trMappingText');
  if(ta) ta.value = (obj && obj.mapping) || '';
  m.classList.add('active');
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
  var save = $('trMappingSave');
  if(save) save.onclick = function(){
    var v = ($('trMappingText') && $('trMappingText').value) || '';
    if(obj) obj.mapping = v;
    m.classList.remove('active');
    if(!target && typeof trUpdateRenameHint === 'function') trUpdateRenameHint();
    showToast('映射表已保存', 'success');
  };
  var close = $('trMappingClose');
  if(close) close.onclick = function(){ m.classList.remove('active'); };
}

/* ---------- 重命名预览：排序 / 缺集 / 多语种合并 ---------- */
var _trPrev = {
  items: [], missing: [], langs: [],
  chosen: {}, initial: {}, excluded: {}, onlyMiss: false,
  sort: { key: '', dir: 'asc' }, jump: 0, hasUnmarked: false,
  seriesName: ''
};

function trPrevKey(it, i){
  return it && it.id ? String(it.id) : ('i' + i);
}

function trPrevInit(data){
  var st = _trPrev;
  st.items = (data.items || []).map(function(it, i){
    it._k = trPrevKey(it, i);
    // 后端单季剧集 season 为 null，统一成 1，避免缺集行位置错乱
    it.season = Number(it.season) || 0;
    if(it.episode != null && !it.season) it.season = 1;
    return it;
  });
  st.missing = (data.missing || []).map(function(m){
    return {season: Number(m.season) || 1, episode: Number(m.episode)};
  });
  st.langs = (data.langs || []).slice();
  st.hasUnmarked = st.items.some(function(it){ return !it.lang; });
  st.seriesName = String(data.series_name || (TR.form && TR.form.name) || '').trim();
  st.chosen = {};
  st.items.forEach(function(it){ if(it.recommended) st.chosen[it._k] = 1; });
  st.initial = Object.assign({}, st.chosen);
  st.excluded = {};
  st.onlyMiss = false;
  st.sort = { key: '', dir: 'asc' };
  st.jump = 0;
}

function trPrevLangName(l){ return l || '未标记'; }

function trPrevPad(n){ return String(n).padStart(2, '0'); }

function trPrevGroupKey(it){
  return (it.season || 0) + '-' + it.episode + '-' + (it.lang || '');
}

function trPrevCmpStr(a, b){
  return String(a || '').localeCompare(String(b || ''),
    'zh-Hans-CN', {numeric: true, sensitivity: 'base'});
}

// 缺集行没有真实最终文件名，用「剧集名 - SxxEyy」当排序键，跟文件一起参与排序
function trPrevMissingKey(m){
  var label = 'S' + trPrevPad(m.season) + 'E' + trPrevPad(m.episode);
  return _trPrev.seriesName ? (_trPrev.seriesName + ' - ' + label) : label;
}

function trPrevRowKey(r){
  if(r.type === 'miss') return trPrevMissingKey(r);
  var it = r.it;
  return String(_trPrev.sort.key === 'name' ? (it.name || '') : (it.new_name || ''));
}

function trPrevBuildRows(){
  var st = _trPrev;
  var rows = st.items.map(function(it){
    return {type: 'file', it: it, s: it.season || 1, e: it.episode};
  });
  st.missing.forEach(function(m){
    rows.push({type: 'miss', s: m.season, e: m.episode,
               season: m.season, episode: m.episode});
  });
  if(st.sort.key){
    // 缺集行与文件行按同一排序键排序，不再整段沉底
    var dir = st.sort.dir === 'desc' ? -1 : 1;
    rows.sort(function(a, b){
      var c = trPrevCmpStr(trPrevRowKey(a), trPrevRowKey(b));
      if(!c && a.type === 'file' && b.type === 'file'){
        c = trPrevCmpStr(a.it.name, b.it.name);
      }
      if(!c){
        c = ((a.s || 1) - (b.s || 1))
          || ((a.e == null ? 99999 : a.e) - (b.e == null ? 99999 : b.e));
      }
      return c * dir;
    });
  } else {
    // 默认：按季、集，同集内画质高的在前
    rows.sort(function(a, b){
      return ((a.s || 1) - (b.s || 1))
        || ((a.e == null ? 99999 : a.e) - (b.e == null ? 99999 : b.e))
        || (((b.it && b.it.score) || 0) - ((a.it && a.it.score) || 0));
    });
  }
  if(st.onlyMiss) return rows.filter(function(r){ return r.type === 'miss'; });
  return rows;
}

function trPrevRenderPanel(){
  var st = _trPrev;
  var items = [];
  if(st.missing.length){
    var names = st.missing.slice(0, 8).map(function(m){
      return 'S' + trPrevPad(m.season) + 'E' + trPrevPad(m.episode);
    }).join('、');
    var text = st.missing.length > 8
      ? (names + ' 等 ' + st.missing.length + ' 集') : names;
    items.push('<div class="tr-miss-item danger"><span class="ico">⚠</span><span><b>缺少：</b>'
      + esc(text) + '</span>'
      + (st.missing.length > 1
          ? '<button class="tr-miss-jump" type="button" id="trPrevJump">定位第 1 个缺口</button>'
          : '')
      + '</div>');
  }
  var el = $('trPrevPanel');
  if(el) el.innerHTML = items.join('');
  var jb = $('trPrevJump');
  if(jb) jb.onclick = function(){ trPrevJumpToNext(); };
}

/* 拆分最终文件名：只把短后缀当扩展名（.mp4/.srt 等），其余原样返回 */
function trFinalParts(name){
  var s = String(name || '');
  var i = s.lastIndexOf('.');
  if(i <= 0 || i >= s.length - 1) return {base: s, ext: ''};
  var ext = s.slice(i);
  if(!/^\.[A-Za-z0-9]{1,8}$/.test(ext)) return {base: s, ext: ''};
  return {base: s.slice(0, i), ext: ext};
}

/* 同集多语种重名时用的短语种标记，和 app/media_parser.language_tag 对齐 */
function trLangTag(lang){
  var s = String(lang || '').toLowerCase();
  if(!s) return '';
  if(s.indexOf('国粤') >= 0) return '国粤双语';
  if(s.indexOf('国英') >= 0 || s.indexOf('中英') >= 0) return '中英双语';
  if(s.indexOf('粤英') >= 0) return '粤英双语';
  if(s.indexOf('双语') >= 0 || s.indexOf('双音轨') >= 0
     || s.indexOf('双语音') >= 0 || s.indexOf('dual') >= 0) return '双语';
  if(/国语|普通话|国配|中配|mandarin/.test(s)) return '国';
  if(/粤语|广东话|港配|cantonese/.test(s)) return '粤';
  if(/台配|台语|台湾配音/.test(s)) return '台';
  if(/英语|英文|english|eng/.test(s)) return '英';
  if(/日语|日配|japanese|jpn/.test(s)) return '日';
  if(/韩语|韩配|korean|kor/.test(s)) return '韩';
  return '';
}

/* 最终文件名：点击标签变输入框，只能改主名（后缀固定），回车/失焦保存到 rename_overrides */
function trBindFinalEdit(container, items){
  container.querySelectorAll('.tr-final-edit').forEach(function(span){
    span.onclick = function(){
      if(this.querySelector('input')) return;
      var self = this;
      var id = this.getAttribute('data-id') || '';
      if(!id) return;
      var auto = this.getAttribute('data-auto') || '';
      var old = this.textContent || '';
      var parts = trFinalParts(old);
      var ext = parts.ext;
      var inp = document.createElement('input');
      inp.type = 'text';
      inp.className = 'tr-final-input';
      inp.value = parts.base;
      self.textContent = '';
      self.appendChild(inp);
      inp.focus();
      inp.select();
      var done = false;
      function finish(save){
        if(done) return;
        done = true;
        var val = old;
        if(save){
          var raw = String(inp.value || '').trim();
          if(!raw){
            val = old;
          } else {
            // 用户自己带上了后缀就不再重复拼；否则固定拼回原后缀
            var tail = ext ? raw.slice(-ext.length) : '';
            val = (ext && tail.toLowerCase() === ext.toLowerCase())
              ? raw : (raw + ext);
          }
        }
        var ov = (TR.form.rename_overrides && typeof TR.form.rename_overrides === 'object')
          ? TR.form.rename_overrides : (TR.form.rename_overrides = {});
        if(!val || val === auto){
          delete ov[id];
          val = auto;
        } else {
          ov[id] = val;
        }
        for(var i = 0; i < items.length; i++){
          if(String(items[i].id || '') === id){
            items[i].new_name = val;
            if('_newName' in items[i]) items[i]._newName = val;
            items[i].manual_name = !!ov[id];
            break;
          }
        }
        self.textContent = val;
        // 手动改完立即刷新下面的保存示例
        if(typeof trUpdateTargetHints === 'function') trUpdateTargetHints();
        if(typeof trUpdateRenameHint === 'function') trUpdateRenameHint();
      }
      inp.onblur = function(){ finish(true); };
      inp.onkeydown = function(ev){
        if(ev.key === 'Enter'){ ev.preventDefault(); inp.blur(); }
        else if(ev.key === 'Escape'){ ev.preventDefault(); inp.value = parts.base; inp.blur(); }
      };
      inp.onclick = function(ev){ ev.stopPropagation(); };
    };
  });
}

function trPrevRenderRows(){
  var st = _trPrev;
  var tb = $('trPrevTbody');
  if(!tb) return;
  var rows = trPrevBuildRows();
  var html = '';
  rows.forEach(function(r){
    if(r.type === 'miss'){
      var prefix = _trPrev.seriesName ? (esc(_trPrev.seriesName) + ' - ') : '';
      html += '<tr class="tr-miss-line" data-miss="' + r.s + '-' + r.e + '">'
        + '<td></td><td class="miss-cell">⚠ 缺少 ' + prefix
        + 'S' + trPrevPad(r.s) + 'E' + trPrevPad(r.e) + '</td><td></td></tr>';
      return;
    }
    var it = r.it;
    var lockedPrev = !!it._lockName;
    html += '<tr>'
      + '<td>' + esc(it.name || '') + '</td>'
      + '<td><span class="tr-rename-final' + (lockedPrev ? '' : ' tr-final-edit')
      + '" title="' + (lockedPrev ? '自动刮削按刮削模板命名' : '点击修改文件名（后缀固定不可改）')
      + '" data-id="' + esc(String(it.id || '')) + '" data-auto="'
      + esc(it.auto_name || '') + '">'
      + esc(it.new_name || '') + '</span></td>'
      + '<td style="text-align:right">' + esc(fmtSize(Number(it.size) || 0)) + '</td></tr>';
  });
  if(!rows.length){
    html = '<tr><td colspan="3"><div class="tr-src-empty">'
      + (_trPrev.onlyMiss ? '没有缺失的集数' : '没有可显示的文件')
      + '</div></td></tr>';
  }
  tb.innerHTML = html;
  trBindFinalEdit(tb, _trPrev.items);
  var ths = document.querySelectorAll('#trRenamePreviewBody .tr-sort-th');
  ths.forEach(function(th){
    var k = th.getAttribute('data-sort');
    var on = st.sort.key === k;
    th.classList.toggle('on', on);
    th.setAttribute('data-dir', on ? st.sort.dir : '');
  });
}

function trPrevRenderAll(){
  var st = _trPrev;
  trPrevRenderPanel();
  trPrevRenderRows();
  var c = $('trPrevCount');
  if(c) c.textContent = '共命中 ' + st.items.length + ' 条，显示全部';
}

function trPrevJumpToNext(){
  var st = _trPrev;
  if(!st.missing.length) return;
  var m = st.missing[st.jump % st.missing.length];
  var tr = document.querySelector('#trPrevTbody .tr-miss-line[data-miss="'
    + m.season + '-' + m.episode + '"]');
  if(tr) tr.scrollIntoView({block: 'center', behavior: 'smooth'});
  st.jump = (st.jump + 1) % st.missing.length;
  var jb = $('trPrevJump');
  if(jb) jb.textContent = '定位第 ' + (st.jump + 1) + ' 个缺口';
}

/* 重命名预览：过滤后的文件 + 正则/映射表处理后的最终文件名 */
function openRenamePreview(){
  collectForm();
  var f = TR.form;
  if(!f || !f.share_url){ showToast('请先填写分享链接', 'warning'); return; }
  // 过滤预览的数据还在、且扫描相关字段没变：直接本地算，不再请求后端
  if(_trFilterData && _trFilterDataKey && _trFilterDataKey === trPreviewKey()){
    openPreviewModal('重命名预览', null, renderRenamePreview,
                     {preData: trRenameDataFromFilter(_trFilterData)});
    return;
  }
  // 没有可复用的数据：自动先跑一遍过滤预览（勾选 ZIP 时带进度），再渲染重命名预览
  var payload = formPayload();
  payload.include_excluded = true;
  _trFilterSort = { key: '', dir: 'asc' };
  openPreviewModal('重命名预览', payload, function(d, body){
    _trFilterData = d;
    _trFilterDataKey = trPreviewKey();
    renderRenamePreview(trRenameDataFromFilter(d), body);
  });
}

/* 用过滤预览的数据生成本地重命名结果（保留手动勾选、改名覆盖、语种选优） */
function trRenameDataFromFilter(d){
  // 深拷贝一份再算，避免重命名预览的临时字段（_k / season 归一）污染过滤预览缓存
  var src = Object.assign({}, d, {
    items: (d.items || []).map(function(x){ return Object.assign({}, x); })
  });
  var items = trComputeFilterLocal(src).filter(function(x){ return x._included; });
  items.forEach(function(x){
    if(x._newName) x.new_name = x._newName;
  });
  return Object.assign({}, d, {items: items});
}

/* 过滤预览：保留 + 被排除的文件，标出命中的过滤规则和最终文件名 */
function openFilterPreview(){
  collectForm();
  var f = TR.form;
  if(!f || !f.share_url){ showToast('请先填写分享链接', 'warning'); return; }
  var payload = formPayload();
  payload.include_excluded = true;
  _trFilterSort = { key: '', dir: 'asc' };
  openPreviewModal('自动过滤预览', payload, renderFilterPreview, {wide: true});
}

function openPreviewModal(title, payload, render, opts){
  var m = $('trRenamePreviewModal'), body = $('trRenamePreviewBody');
  if(!m || !body) return;
  var modalBox = m.querySelector('.modal');
  if(modalBox) modalBox.classList.toggle('tr-preview-wide', !!(opts && opts.wide));
  var head = m.querySelector('.modal-head span');
  if(head) head.textContent = title;
  body.innerHTML = '<div class="tr-src-empty">预览中…'
    + (TR.form && TR.form.unzip_enabled
       ? '<br><span class="tr-hint">已勾选自动解压 ZIP：需要先把压缩包转存到网盘再读取清单，大包可能要 1-2 分钟，请稍候</span>'
       : '')
    + '</div>';
  m.classList.add('active');
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
  var closeBtn = $('trRenamePreviewClose');
  if(closeBtn) closeBtn.onclick = function(){ m.classList.remove('active'); };
  var mx = m.querySelector('.modal-x');
  if(mx) mx.onclick = function(){ m.classList.remove('active'); };
  if(opts && opts.preData){
    render(opts.preData, body);
    return;
  }
  if(payload && payload.unzip_enabled){
    trPreviewJob(payload, render, body, opts);
    return;
  }
  trApi('POST', 'api/transfer/preview', payload).then(function(res){
    if(!res.ok){ body.innerHTML = '<div class="tr-err-banner">' + esc(zhText(trMsg(res))) + '</div>'; return; }
    var d = res.data || {};
    if(d.ok === false){ body.innerHTML = '<div class="tr-err-banner">' + esc(zhText(d.error) || '预览失败') + '</div>'; return; }
    render(d, body);
    if(opts && typeof opts.afterRender === 'function'){
      try{ opts.afterRender(d); }catch(e){}
    }
  }).catch(function(e){
    body.innerHTML = '<div class="tr-err-banner">' + esc(zhText(String(e))) + '</div>';
  });
}

/* 勾选自动解压 ZIP 时的预览：后台任务 + SSE 进度（大包转存要几十秒到几分钟） */
function trPreviewJob(payload, render, body, opts){
  var es = null;
  function stop(){ try{ if(es) es.close(); }catch(e){} es = null; }
  function fail(msg){
    stop();
    body.innerHTML = '<div class="tr-err-banner">' + esc(zhText(msg || '预览失败')) + '</div>';
  }
  function showProgress(d){
    var total = Number(d.total || 0);
    var done = Number(d.done || 0);
    var pct = total > 0 ? Math.min(100, Math.round(done * 100 / total)) : 0;
    body.innerHTML = '<div style="padding:28px 22px;max-width:640px">'
      + '<div style="font-size:13.5px;color:#222;margin-bottom:10px">' + esc(d.message || '正在处理…') + '</div>'
      + (total > 0
          ? '<div style="height:8px;background:#f0f0f0;border-radius:4px;overflow:hidden">'
            + '<i style="display:block;height:100%;background:#1677ff;width:' + pct + '%;transition:width .3s"></i></div>'
            + '<div style="font-size:12px;color:#666;margin-top:6px;text-align:right">' + done + ' / ' + total + '</div>'
          : '<div style="height:8px;background:#f0f0f0;border-radius:4px;overflow:hidden">'
            + '<i style="display:block;height:100%;width:100%;background:#cfe3ff"></i></div>')
      + '<div class="tr-hint" style="margin-top:12px">压缩包需要先转存到网盘才能读取包内文件名，包越大越慢，请保持页面打开</div>'
      + '</div>';
  }
  function loadResult(jobId){
    trApi('GET', 'api/transfer/preview/job/' + jobId + '/result').then(function(r2){
      if(!r2.ok) return fail(trMsg(r2));
      var dd = r2.data || {};
      if(dd.ok === false) return fail(dd.error || '预览失败');
      render(dd, body);
      if(opts && typeof opts.afterRender === 'function'){
        try{ opts.afterRender(dd); }catch(e){}
      }
    }).catch(function(e){ fail(String(e)); });
  }
  trApi('POST', 'api/transfer/preview/job', payload).then(function(res){
    if(!res.ok) return fail(trMsg(res));
    var jobId = (res.data && res.data.job_id) || '';
    if(!jobId) return fail('预览任务创建失败');
    es = new EventSource('api/transfer/preview/job/' + jobId + '/stream');
    es.onmessage = function(ev){
      var d;
      try{ d = JSON.parse(ev.data); }catch(e){ return; }
      if(d.state === 'error' || d.error){ return fail(d.error || d.message); }
      if(d.finished){ stop(); loadResult(jobId); return; }
      showProgress(d);
    };
    es.onerror = function(){
      stop();
      fetch('api/transfer/preview/job/' + jobId + '/status')
        .then(function(r){ return r.ok ? r.json() : null; })
        .then(function(st){
          if(st && st.state === 'error') return fail(st.error || '预览失败');
          if(st && st.finished) return loadResult(jobId);
          fail('预览进度连接中断，请重新点击预览');
        }).catch(function(){ fail('预览进度连接中断，请重新点击预览'); });
    };
  }).catch(function(e){ fail(String(e)); });
}

function renderRenamePreview(d, body){
  var items = d.items || [];
  trSaveFinalItems(items);
  if(!items.length){
    body.innerHTML = '<div class="tr-src-empty">没有匹配的文件，检查过滤条件。</div>';
    return;
  }
  trPrevInit(d);
  var showMissing = !d.is_daily_program;
  body.innerHTML = '<div class="tr-preview-top">'
    + '<div class="tr-hint" id="trPrevCount"></div>'
    + (showMissing
        ? '<label class="tr-onlymiss"><input type="checkbox" id="trPrevOnlyMiss"> 只看缺失</label>'
        : '')
    + '</div>'
    + (showMissing ? '<div class="tr-miss-panel" id="trPrevPanel"></div>' : '')
    + '<div class="tr-preview-scroll">'
    + '<table class="tr-src-table tr-rename-preview-table">'
    + '<colgroup><col><col><col class="c-size"></colgroup>'
    + '<thead><tr><th>原文件名</th>'
    + '<th class="tr-sort-th" data-sort="new_name">最终文件名'
    + '<span class="strm-sort-ico"><i class="up"></i><i class="down"></i></span></th>'
    + '<th style="text-align:right">大小</th></tr></thead>'
    + '<tbody id="trPrevTbody"></tbody></table></div>';
  var om = $('trPrevOnlyMiss');
  if(om) om.onchange = function(){ _trPrev.onlyMiss = this.checked; trPrevRenderAll(); };
  var th = body.querySelector('.tr-sort-th');
  if(th) th.onclick = function(){
    var st = _trPrev;
    if(st.sort.key === 'new_name'){
      st.sort.dir = st.sort.dir === 'asc' ? 'desc' : 'asc';
    } else {
      st.sort.key = 'new_name';
      st.sort.dir = 'asc';
    }
    trPrevRenderAll();
  };
  trPrevRenderAll();
}

function trFilterIn(id){
  var arr = (TR.form && TR.form.force_include_ids) || [];
  return arr.indexOf(String(id || '')) >= 0;
}

function trFilterOut(id){
  var arr = (TR.form && TR.form.force_exclude_ids) || [];
  return arr.indexOf(String(id || '')) >= 0;
}

/* 工具栏切换后重新请求过滤预览（保持排序） */
function trRefreshFilterPreview(){
  var body = $('trRenamePreviewBody');
  if(!body || !_trFilterData) return;
  renderFilterPreview(_trFilterData, body);
}
var _trFilterData = null;
var _trFilterDataKey = '';

/* 影响「扫描结果」的字段指纹：变了就不能复用过滤预览数据 */
function trPreviewKey(){
  var p;
  try{ p = formPayload(); }catch(e){ return ''; }
  return JSON.stringify({
    url: p.share_url || '', code: p.share_code || '',
    sf: p.source_folder_id || '0', rec: !!p.recursive,
    unzip: !!p.unzip_enabled, pwd: p.unzip_password || '',
    filter: p.filter || {},
    rule: p.rename_rule || '', repl: p.rename_repl || '',
    mode: p.rename_mode || '', ep: p.episode_regex || '',
    map: p.mapping || '',
    scrape: p.scrape_enabled ? [
      p.task_type || '', p.name || '', p.scrape_category || '',
      p.scrape_tmdb_id || 0, p.scrape_meta_id || 0,
      p.scrape_season == null ? -1 : p.scrape_season,
      p.scrape_tmdb_title || '', p.scrape_tmdb_year || '',
      !!p.season_folder_enabled, !!p.lang_folder_enabled,
      p.lang_folder_name || ''
    ] : ''
  });
}

/* 本地计算自动过滤预览：语种勾选 + 同集选优 + 手动覆盖，不再请求后端 */
function trComputeFilterLocal(d){
  var items = (d.items || []).slice();
  var isVariety = (TR.form && TR.form.task_type === 'variety');
  var raw = isVariety ? [] : (TR.form.keep_langs || []).slice();
  var noneLang = raw.indexOf('__none__') >= 0;
  var keep = raw.filter(function(x){ return x !== '__none__'; });
  var pick = TR.form.merge_pick === 'worst' ? 'worst' : 'best';
  var incIds = (TR.form.force_include_ids || []).map(String);
  var excIds = (TR.form.force_exclude_ids || []).map(String);

  items.forEach(function(x){
    var id = String(x.id || '');
    x._auto = !!x.base_included;
    x._reason = x.base_reason || '';
    x._forced = incIds.indexOf(id) >= 0;
    x._forcedExclude = excIds.indexOf(id) >= 0;
  });

  // 语种勾选（手动保留不受影响；综艺任务不参与语种过滤）
  if(!isVariety){
    items.forEach(function(x){
      if(!x._auto || x._forced) return;
      var lang = x.lang || '';
      if(lang && (noneLang || (keep.length && keep.indexOf(lang) < 0))){
        x._auto = false;
        x._reason = '语种未勾选';
      }
    });
  }

  // 同集选优：综艺按日期+上/中/下或「第N期」，剧集按季/集/语种
  var groups = {};
  items.forEach(function(x){
    if(!x._auto && !x._forced) return;
    var k = '';
    if(isVariety){
      if(x.date){
        k = 'd-' + x.date + '-' + (x.part || '');
      } else if(x.variety_period != null){
        k = 'p-' + x.variety_period + '-' + (x.part || '');
      } else {
        return;
      }
    } else {
      if(x.episode == null) return;
      k = (x.season || 1) + '-' + x.episode + '-' + (x.lang || '');
    }
    (groups[k] = groups[k] || []).push(x);
  });
  Object.keys(groups).forEach(function(k){
    var arr = groups[k];
    // 手动保留的版本额外保留；同组其余非手动版本仍选一个最优（与执行端一致）
    var rest = arr.filter(function(x){ return !x._forced; });
    if(!rest.length) return;
    var best = rest.slice().sort(function(a, b){
      var c = ((a.score || 0) - (b.score || 0)) || ((a.size || 0) - (b.size || 0));
      return pick === 'worst' ? c : -c;
    })[0];
    rest.forEach(function(x){
      if(x !== best){
        x._auto = false;
        x._reason = pick === 'worst' ? '同集已选更低画质' : '同集已选更高画质';
      }
    });
  });

  // 手动覆盖
  items.forEach(function(x){
    if(x._forcedExclude){ x._included = false; x._reason = '手动排除'; }
    else if(x._forced){ x._included = true; x._reason = ''; }
    else { x._included = x._auto; }
  });

  // 勾选自动刮削：最终文件名按刮削模板落盘，不受转存重命名/手动改名影响
  var scrapeOn = !!(TR.form && TR.form.scrape_enabled
    && TR.form.task_type !== 'movie');
  if(scrapeOn){
    items.forEach(function(x){
      var sn = String(x.scrape_name || '');
      x._lockName = !!sn;
      if(sn){
        x._autoName = sn;
        x._newName = sn;
        x.new_name = sn;
        x.auto_name = sn;
      }
    });
    return items;
  }

  // 语种只用于过滤/合并，最终文件名一律按规则生成、不带语种后缀
  var ovMap = TR.form.rename_overrides || {};
  items.forEach(function(x){
    var autoName = x._forced
      ? (x.forced_name_no_lang || x.name_no_lang)
      : x.name_no_lang;
    autoName = autoName || x.new_name;
    var ov = ovMap[String(x.id || '')];
    x._autoName = autoName;
    x._newName = ov || autoName;
  });
  // 与后端一致：同集多语种去掉语种后缀后重名，按原文件名排序补语种备注，
  // 如（国）（日）（中英双语）（国粤双语）
  var nameGroups = {};
  items.forEach(function(x){
    if(!x._included) return;
    var nm = x._newName || '';
    if(!nm) return;
    (nameGroups[nm] = nameGroups[nm] || []).push(x);
  });
  Object.keys(nameGroups).forEach(function(nm){
    var arr = nameGroups[nm];
    if(arr.length < 2) return;
    arr.sort(function(a, b){
      var A = String(a.name || ''), B = String(b.name || '');
      return A < B ? -1 : (A > B ? 1 : 0);
    });
    var parts = trFinalParts(nm);
    var used = {};
    arr.forEach(function(x){
      var tag = trLangTag(x.lang);
      if(!tag) tag = '原声' + (x.quality ? ' ' + x.quality : '');
      var label = tag;
      if(used[label]){
        if(x.quality && tag.indexOf(x.quality) < 0) label = tag + ' ' + x.quality;
        if(used[label]){
          used[tag] = (used[tag] || 1) + 1;
          label = tag + ' ' + used[tag];
        }
      }
      used[label] = used[label] || 1;
      x._newName = parts.base + '（' + label + '）' + parts.ext;
      x._autoName = x._newName;
    });
  });
  return items;
}

var _trFilterSort = { key: '', dir: 'asc' };

function trFilterRowOn(x){
  return !!x._included;
}

/* 过滤预览排序值：按当前渲染出来的数据取（排除行不显示最终文件名，值为空） */
function trFilterSortValue(x, key){
  if(key === 'new_name'){
    return trFilterRowOn(x)
      ? String(x._newName || x.new_name || '') : '';
  }
  if(key === 'name') return String(x.name || '');
  return '';
}

function trFilterSortItems(items){
  var key = _trFilterSort.key;
  if(!key) return items.slice();
  var dir = _trFilterSort.dir === 'desc' ? -1 : 1;
  var arr = items.slice();
  arr.sort(function(a, b){
    if(key === 'status'){
      var cs = (trFilterRowOn(a) ? 0 : 1) - (trFilterRowOn(b) ? 0 : 1);
      if(!cs) cs = trPrevCmpStr(a.name, b.name);
      return cs * dir;
    }
    var av = trFilterSortValue(a, key);
    var bv = trFilterSortValue(b, key);
    // 空条目（未显示最终文件名的排除行）不参与排序，彼此视为相同、始终排最后
    if(!av && !bv) return 0;
    if(!av) return 1;
    if(!bv) return -1;
    var c = trPrevCmpStr(av, bv);
    if(!c) c = trPrevCmpStr(a.name, b.name);
    return c * dir;
  });
  return arr;
}

function renderFilterPreview(d, body){
  _trFilterData = d;
  _trFilterDataKey = trPreviewKey();
  var sc0 = body.querySelector('.tr-preview-scroll');
  var keepTop = sc0 ? sc0.scrollTop : 0;
  var items = trComputeFilterLocal(d);
  trSaveFinalItems(items);
  if(!items.length){
    body.innerHTML = '<div class="tr-src-empty">没有扫描到文件。</div>';
    return;
  }
  var ico = '<span class="strm-sort-ico"><i class="up"></i><i class="down"></i></span>';
  var rows = '';
  trFilterSortItems(items).forEach(function(x){
    var id = String(x.id || '');
    var on = trFilterRowOn(x);
    var tag = x._forcedExclude ? '手动排除'
      : (x._forced ? '手动保留' : (x._auto ? '保留' : '排除'));
    rows += '<tr class="' + (on ? '' : 'tr-filter-excluded') + '">'
      + '<td><input type="checkbox" class="tr-filter-chk" data-id="' + esc(id) + '"'
      + (on ? ' checked' : '') + '></td>'
      + '<td><span class="tr-inc-tag ' + (on ? 'ok' : 'no') + '">'
      + tag + '</span></td>'
      + '<td>' + esc(x.name || '') + '</td>'
      + '<td>' + (on
          ? ('<span class="tr-rename-final' + (x._lockName ? '' : ' tr-final-edit')
            + '" title="' + (x._lockName ? '自动刮削按刮削模板命名' : '点击修改文件名（后缀固定不可改）')
            + '" data-id="' + esc(id) + '" data-auto="'
            + esc(x._autoName || x.auto_name || '') + '">'
            + esc(x._newName || x.new_name || '') + '</span>')
          : '') + '</td>'
      + '<td class="tr-mtime">' + esc(trShortTime((Number(x.mtime) || 0) / 1000)) + '</td>'
      + '<td style="text-align:right">' + esc(fmtSize(Number(x.size) || 0)) + '</td>'
      + '<td class="tr-filter-reason">'
      + esc(on ? '' : (x._reason || '')) + '</td></tr>';
  });
  var pick = (TR.form.merge_pick === 'worst') ? 'worst' : 'best';
  var isVariety = (TR.form && TR.form.task_type === 'variety');
  var langs = isVariety ? [] : (d.langs || []);
  var selected = TR.form.keep_langs || [];
  var noneOn = selected.indexOf('__none__') >= 0;
  var allOn = !selected.length || noneOn;
  var langHtml = isVariety ? '' : '<span class="tr-lang-pick-lbl">语种：</span>';
  if(isVariety){
    // 综艺任务不显示语种勾选
  } else if(langs.length){
    langs.forEach(function(l){
      var on = noneOn ? false : (allOn || selected.indexOf(l) >= 0);
      langHtml += '<label class="tr-lang-pick"><input type="checkbox" data-lang="'
        + esc(l) + '"' + (on ? ' checked' : '') + '> ' + esc(l) + '</label>';
    });
  } else {
    langHtml = '<span class="tr-lang-pick-lbl">未识别到语种</span>';
  }
  var toolbar = '<div class="tr-filter-toolbar">'
    + '<button type="button" class="btn primary" id="trMergePickBtn">'
    + (pick === 'worst' ? '同一集保存最低画质' : '同一集保存最高画质') + '</button>'
    + langHtml + '</div>';

  var matchedLocal = items.filter(function(x){ return x._included; }).length;
  var excludedLocal = items.length - matchedLocal;
  var zipNotice = '';
  (d.zip_errors || []).forEach(function(x){
    zipNotice += '<div class="tr-hint" style="color:#cf1322;margin-bottom:6px">压缩包读取失败：'
      + esc(x.name || '') + '（' + esc(zhText(x.error || '')) + '）</div>';
  });
  if((d.zip_skipped || []).length){
    zipNotice += '<div class="tr-hint" style="color:#ad6800;margin-bottom:6px">另有 '
      + (d.zip_skipped || []).length + ' 个压缩包未读取（包名集数范围不匹配，已跳过），执行任务时也不会处理。</div>';
  }
  body.innerHTML = toolbar
    + zipNotice
    + '<div class="tr-hint" style="margin-bottom:8px">共扫描 '
    + Number(d.total || 0) + ' 条，保留 <b>' + matchedLocal
    + '</b> 条，排除 <b>' + excludedLocal
    + '</b> 条。勾选框可以手动保留或取消保留。</div>'
    + '<div class="tr-preview-scroll">'
    + '<table class="tr-src-table tr-filter-preview-table">'
    + '<colgroup><col class="c-chk"><col class="c-state"><col><col><col class="c-mtime"><col class="c-size"><col class="c-reason"></colgroup>'
    + '<thead><tr><th></th>'
    + '<th class="tr-sort-th" data-sort="status">状态' + ico + '</th>'
    + '<th class="tr-sort-th" data-sort="name">原文件名' + ico + '</th>'
    + '<th class="tr-sort-th" data-sort="new_name">最终文件名' + ico + '</th>'
    + '<th>修改时间</th>'
    + '<th style="text-align:right">大小</th><th>过滤说明</th></tr></thead>'
    + '<tbody>' + rows + '</tbody></table></div>';
  var pickBtn = document.getElementById('trMergePickBtn');
  if(pickBtn) pickBtn.onclick = function(){
    TR.form.merge_pick = (TR.form.merge_pick === 'worst') ? 'best' : 'worst';
    trRefreshFilterPreview();
  };
  body.querySelectorAll('.tr-lang-pick input').forEach(function(cb){
    cb.onchange = function(){
      var all = langs.slice();
      var checked = [];
      body.querySelectorAll('.tr-lang-pick input').forEach(function(x){
        if(x.checked) checked.push(x.getAttribute('data-lang'));
      });
      if(checked.length === all.length) TR.form.keep_langs = [];
      else if(checked.length === 0) TR.form.keep_langs = ['__none__'];
      else TR.form.keep_langs = checked;
      trRefreshFilterPreview();
    };
  });
  body.querySelectorAll('.tr-filter-preview-table .tr-sort-th').forEach(function(th){
    th.onclick = function(){
      var k = this.getAttribute('data-sort');
      if(_trFilterSort.key === k){
        _trFilterSort.dir = _trFilterSort.dir === 'asc' ? 'desc' : 'asc';
      } else {
        _trFilterSort.key = k;
        _trFilterSort.dir = 'asc';
      }
      renderFilterPreview(d, body);
    };
  });
  body.querySelectorAll('.tr-filter-preview-table .tr-sort-th').forEach(function(th){
    var k = th.getAttribute('data-sort');
    var on = _trFilterSort.key === k;
    th.classList.toggle('on', on);
    th.setAttribute('data-dir', on ? _trFilterSort.dir : '');
  });
  trBindFinalEdit(body, items);
  body.querySelectorAll('.tr-filter-chk').forEach(function(cb){
    cb.onchange = function(){
      var id = this.getAttribute('data-id') || '';
      if(!id) return;
      var item = items.find(function(y){ return String(y.id || '') === id; });
      var on = this.checked;
      var inc = ((TR.form.force_include_ids) || []).slice();
      var exc = ((TR.form.force_exclude_ids) || []).slice();
      if(on){
        if(inc.indexOf(id) < 0) inc.push(id);
        var i = exc.indexOf(id);
        if(i >= 0) exc.splice(i, 1);
      } else {
        var j = inc.indexOf(id);
        if(j >= 0) inc.splice(j, 1);
        if(item && item._auto){
          if(exc.indexOf(id) < 0) exc.push(id);
        } else {
          var k = exc.indexOf(id);
          if(k >= 0) exc.splice(k, 1);
        }
      }
      TR.form.force_include_ids = inc;
      TR.form.force_exclude_ids = exc;
      renderFilterPreview(d, body);
    };
  });
  var sc1 = body.querySelector('.tr-preview-scroll');
  if(sc1) sc1.scrollTop = keepTop;
}

function trPadEpisode(v){
  if(!/^\d+$/.test(v || '')) return v || '';
  var n = parseInt(v, 10);
  var w = n < 100 ? 2 : (n < 1000 ? 3 : String(n).length);
  var s = String(n);
  while(s.length < w) s = '0' + s;
  return s;
}

function trRenamePreview(name, rule, repl){
  if(!name || !rule || !repl) return '';
  try{
    var re = new RegExp(rule);
    if(!re.test(name)) return 'NOMATCH';
    var tmpl = String(repl).replace(/\\(\d+)/g, function(m, n){ return '$' + n; });
    var out = name.replace(re, function(){
      var args = arguments;
      return tmpl.replace(/\$(\d+)/g, function(m, n){
        var v = args[Number(n)];
        if(v === undefined || v === null) v = '';
        return Number(n) === 1 ? trPadEpisode(v) : v;
      });
    });
    out = (out || '').trim();
    return out || name;
  }catch(e){
    return 'ERR:' + zhText(e.message);
  }
}

function trParseMapping(text){
  var out = Object.create(null);
  String(text || '').split(/\r?\n/).forEach(function(line){
    line = line.trim();
    if(!line || line.charAt(0) === '#') return;
    var i = line.indexOf('=');
    if(i < 0) return;
    var k = line.slice(0, i).trim();
    var v = line.slice(i + 1).trim();
    if(k && v) out[k] = v;
  });
  return out;
}

function trApplyMapping(name, mapping, original){
  if(!mapping) return name;
  if(Object.prototype.hasOwnProperty.call(mapping, name)) return mapping[name];
  if(original && Object.prototype.hasOwnProperty.call(mapping, original)) return mapping[original];
  return name;
}

function trJoinTargetPath(parent, folder){
  var p = String(parent || '').replace(/\/+$/, '');
  var f = String(folder || '').trim().replace(/^\/+|\/+$/g, '');
  if(!p) return f;
  if(!f) return p;
  return p + '/' + f;
}

/* 目标文件夹名 + 可选语种/季文件夹：顺序为 目标/语种/季 */
function trTargetPathWithSeason(parent, folder, join, lang, season){
  var p = trJoinTargetPath(parent, join ? folder : '');
  if(lang && join && String(folder || '').trim()){
    p = trJoinTargetPath(p, lang);
  }
  if(season && join && String(folder || '').trim()){
    p = trJoinTargetPath(p, season);
  }
  return p;
}

/* 电影任务示例：取第一个勾选文件的最终文件名（优先重命名值，未填用原名） */
function trMovieSampleFile(){
  var f = TR.form || {};
  var sel = f.movie_sel || {};
  var ids = Object.keys(sel);
  if(!ids.length) return '';
  var it = sel[ids[0]] || {};
  var name = String(it.name || '');
  var slash = Math.max(name.lastIndexOf('/'), name.lastIndexOf('\\'));
  var dot = name.lastIndexOf('.');
  var hasExt = dot > slash + 1;
  var ext = hasExt ? name.slice(dot + 1) : '';
  var base = String(it.new_name || '').trim();
  if(ext && base.toLowerCase().endsWith('.' + ext.toLowerCase())){
    base = base.slice(0, -(ext.length + 1));
  }
  if(!base){
    base = hasExt ? name.slice(slash + 1, dot) : name.slice(slash + 1);
  }
  return base + (ext ? '.' + ext : '');
}

function trJoinPathFile(base, file){
  var p = String(base || '').replace(/\/+$/, '');
  var n = String(file || '').trim();
  if(!n) return p ? p + '/' : '';
  return (p ? p + '/' : '') + n;
}

function trSyncJoinDisabled(){
  var empty = !trCleanFolderName((TR.form && TR.form.target_folder) || '').trim();
  ['trJoinCloud', 'trJoinLocal'].forEach(function(id){
    var el = $(id);
    if(!el) return;
    el.disabled = empty;
    el.title = empty ? '填写目标文件夹名后生效' : '';
  });
  var langChk = $('trLangEnabled'), langInput = $('trLangName');
  if(langChk){
    langChk.disabled = empty;
    langChk.title = empty ? '填写目标文件夹名后生效' : '';
  }
  if(langInput){
    langInput.disabled = empty || !(langChk && langChk.checked);
    langInput.title = empty ? '填写目标文件夹名后生效'
      : ((langChk && langChk.checked) ? '可编辑，例如 国语 / 粤语' : '勾选「语种」后可编辑');
  }
  var seasonChk = $('trSeasonEnabled'), seasonInput = $('trSeasonName');
  if(seasonChk){
    seasonChk.disabled = empty;
    seasonChk.title = empty ? '填写目标文件夹名后生效' : '';
  }
  if(seasonInput){
    seasonInput.disabled = empty || !(seasonChk && seasonChk.checked);
    seasonInput.title = empty ? '填写目标文件夹名后生效'
      : ((seasonChk && seasonChk.checked) ? '可编辑，例如 S01 / Season 1' : '勾选「季文件夹」后可编辑');
  }
}

function trUpdateTargetHints(){
  var f = TR.form;
  if(!f) return;
  var folderEl = $('trTargetFolder');
  var rawFolder = String(folderEl ? folderEl.value : (f.target_folder || ''));
  var folder = trCleanFolderName(rawFolder);
  var folderHint = $('trFolderHint');
  if(folderHint){
    if(folder !== rawFolder.trim()){
      if(folder){
        folderHint.textContent = '网盘不允许 : * ? " < > |，已自动替换为「' + folder + '」';
      }else{
        folderHint.textContent = '目标文件夹名不能只包含 : * ? " < > | 这类字符';
      }
      folderHint.style.color = '#d46b08';
    }else{
      folderHint.textContent = '';
      folderHint.style.color = '';
    }
  }
  var joinCloud = f.cloud_join_target !== false;
  var joinLocal = f.local_join_target !== false;
  var cloudEl = $('trCloudPath'), localEl = $('trLocalPath');
  var cloud = cloudEl ? String(cloudEl.value || '').trim() : (f.cloud_parent_path || '');
  var local = localEl ? String(localEl.value || '').trim() : (f.local_parent || '');
  var otherEl = $('trOtherCloudPath');
  var otherOn = !!f.other_enabled;
  var other = otherOn ? (otherEl ? String(otherEl.value || '').trim() : (f.other_cloud_parent_path || '')) : '';
  var lang = trLangName(f);
  var season = trSeasonName(f);
  var ce = $('trCloudFinal'), le = $('trLocalFinal'), oe = $('trOtherFinal');
  if(f.task_type === 'movie'){
    var file = trMovieSampleFile();
    var cloudFinal = trJoinPathFile(trTargetPathWithSeason(cloud || '根目录', folder, joinCloud, lang, season), file);
    var localFinal = trJoinPathFile(trTargetPathWithSeason(local, folder, joinLocal, lang, season), file);
    var otherFinal = other ? trJoinPathFile(trTargetPathWithSeason(other, folder, true, lang, season), file) : '';
    if(ce) ce.textContent = '最终保存示例：' + (cloudFinal || '—');
    if(le) le.textContent = '最终保存示例：' + (localFinal || '—');
    if(oe) oe.textContent = '最终保存示例：' + (otherFinal || '—');
    trScrapeUpdateExample();
    return;
  }
  var seriesFile = trSeriesSampleFileName();
  var useScrapePath = !!(f.scrape_enabled && f.task_type !== 'movie'
    && f._seriesScrapeName && f._seriesSampleFileName);
  var scrapeRel = String(f._seriesScrapeRelDir || '').replace(/^\/+|\/+$/g, '');
  function _finalPath(root, join){
    if(useScrapePath){
      return trJoinPathFile(trJoinTargetPath(root, scrapeRel), seriesFile);
    }
    return trJoinPathFile(trTargetPathWithSeason(root, folder, join, lang, season), seriesFile);
  }
  var cloudFinal2 = _finalPath(cloud || '根目录', joinCloud);
  var localFinal2 = _finalPath(local, joinLocal);
  var otherFinal2 = other ? _finalPath(other, joinCloud) : '';
  if(ce) ce.textContent = '最终保存示例：' + (cloudFinal2 || '—');
  if(le) le.textContent = '最终保存示例：' + (localFinal2 || '—');
  if(oe) oe.textContent = '最终保存示例：' + (otherFinal2 || '—');
  trScrapeUpdateExample();
}

function trResolveCloudPath(path, cb){
  var f = TR.form;
  if(!f){ cb(null); return; }
  var raw = String(path || '').trim().replace(/^\/+|\/+$/g, '');
  if(!raw || raw === '根目录'){ cb({id: '0', path: ''}); return; }
  var parts = raw.split('/').filter(Boolean);
  if(parts[0] === '根目录') parts.shift();
  if(!parts.length){ cb({id: '0', path: ''}); return; }
  var idx = 0, cur = '0';
  (function next(){
    if(idx >= parts.length){ cb({id: cur, path: parts.join('/')}); return; }
    var name = parts[idx++];
    trApi('GET', 'api/drive/' + encodeURIComponent(f.drive) + '/list?folder_id=' + encodeURIComponent(cur)).then(function(res){
      if(!res.ok){ cb(null); return; }
      var items = res.data.items || [];
      var hit = null;
      for(var i = 0; i < items.length; i++){
        var x = items[i];
        if(x && x.is_dir && String(x.name || '') === name){ hit = x; break; }
      }
      if(!hit){ cb(null); return; }
      cur = String(hit.id);
      next();
    }).catch(function(){ cb(null); });
  })();
}

function trEnsureCloudPath(cb){
  var f = TR.form;
  if(!f){ cb(false); return; }
  var input = $('trCloudPath');
  var typed = input ? String(input.value || '').trim() : String(f.cloud_parent_path || '');
  typed = trStripTargetSuffix(typed, f.target_folder);
  var norm = typed.replace(/^\/+|\/+$/g, '');
  if(!norm || norm === '根目录'){
    f.cloud_parent_id = '0';
    f.cloud_parent_path = '';
    if(input) input.value = '';
    cb(true);
    return;
  }
  var last = String(f.cloud_parent_path || '').replace(/^\/+|\/+$/g, '');
  if(norm === last && f.cloud_parent_id){
    if(input) input.value = f.cloud_parent_path || '';
    cb(true);
    return;
  }
  trResolveCloudPath(norm, function(res){
    if(!res){
      showToast('网盘目录不存在或无法解析：' + norm, 'danger');
      if(input) input.value = f.cloud_parent_path || '';
      cb(false);
      return;
    }
    f.cloud_parent_id = res.id;
    f.cloud_parent_path = res.path;
    if(input) input.value = trCloudDisplayPath(f);
    trUpdateTargetHints();
    cb(true);
  });
}

function trCheckLocalPath(path, cb){
  var p = String(path || '').trim();
  if(!p){ cb({ok: false, message: '本地目录不能为空'}); return; }
  trApi('GET', 'api/nas/check?path=' + encodeURIComponent(p)).then(function(res){
    if(!res.ok){ cb({ok: false, message: trMsg(res)}); return; }
    cb({ok: true, path: (res.data && res.data.path) || p});
  }).catch(function(e){ cb({ok: false, message: String(e)}); });
}

function trEnsureLocalPath(cb){
  var f = TR.form;
  if(!f){ cb(false); return; }
  var input = $('trLocalPath');
  var typed = input ? String(input.value || '').trim() : String(f.local_parent || '').trim();
  if(!typed){ showToast('请选择或填写本地目录', 'warning'); cb(false); return; }
  if(typed === String(f.local_parent || '').trim()){ cb(true); return; }
  trCheckLocalPath(typed, function(res){
    if(!res.ok){
      showToast('本地目录不存在或不可达：' + (res.message || typed), 'danger');
      if(input) input.value = f.local_parent || '';
      cb(false);
      return;
    }
    f.local_parent = res.path;
    if(input) input.value = res.path;
    trUpdateTargetHints();
    cb(true);
  });
}

function trScanSample(){
  var f = TR.form;
  if(!f || !f.share_ctx) return;
  if(f._sampleScanning) return;
  var token = TR.sampleToken = (TR.sampleToken || 0) + 1;
  f._sampleScanning = true;
  f.sample_scanned = false;
  f.sample_success = '';
  trUpdateRenameHint();

  function ask(recursive){
    return trApi('POST', 'api/transfer/find_sample', {
      drive: f.drive, share_ctx: f.share_ctx,
      source_folder_id: f.source_folder_id || '0',
      source_folder_name: f.source_folder_name || '',
      recursive: !!recursive,
      task_name: trVal('trName') || '',
      task_type: f.task_type || 'series',
      rule: trVal('trEpisodeRegex') || '',
      repl: trVal('trRenameRepl') || '',
      full: true, mode: 'smart',
      filter: trFilterPayload(),
      force_exclude_ids: (TR.form.force_exclude_ids || []).slice()
    });
  }

  function finish(sample){
    f._sampleScanning = false;
    f.sample_scanned = true;
    f.sample_success = sample || '';
    if(sample && !f.sample_file) f.sample_file = sample;
    trUpdateRenameHint();
    trComputeSeriesSampleName();
  }

  // 先看当前目录（分享根目录）的第一个视频；没有就递归找第一个
  ask(false).then(function(res){
    if(TR.sampleToken !== token) return;
    if(res.ok && res.data && res.data.found){ finish(res.data.sample); return; }
    return ask(true).then(function(res2){
      if(TR.sampleToken !== token) return;
      finish(res2.ok && res2.data && res2.data.found ? res2.data.sample : '');
    });
  }).catch(function(){
    if(TR.sampleToken !== token) return;
    finish('');
  });
}

/* ---------- 分享链接自动解析 + 示例跟随 ---------- */
function trShareKey(f){
  if(!f) return '';
  return [f.drive || '', String(f.share_url || '').trim(), String(f.share_code || '').trim()].join('|');
}

function trClearSampleState(f){
  if(!f) return;
  TR.sampleToken = (TR.sampleToken || 0) + 1;
  f.sample_file = '';
  f.sample_success = '';
  f.sample_candidates = [];
  f.sample_scanned = false;
  f._sampleScanning = false;
  f._seriesSampleFileName = '';
}

/* 示例文件被当前「后缀」过滤规则排除时，不拿它当示例 */
function trSampleSuffixExcluded(name){
  var p = trFilterPayload();
  var raw = p.suffixes;
  if(!raw) return false;
  var sufs = Array.isArray(raw) ? raw : String(raw).split(/[,，\s]+/);
  var allowed = sufs.map(function(x){
    return String(x || '').trim().toLowerCase().replace(/^\./, '');
  }).filter(Boolean);
  if(!allowed.length) return false;
  var ext = String(name || '').split('.').pop().toLowerCase();
  if(p.suffix_mode === 'include') return allowed.indexOf(ext) < 0;
  return allowed.indexOf(ext) >= 0;
}

/* 链接已经解析好且还没有示例时，自动去扫描 */
function trEnsureSample(){
  var f = TR.form;
  if(!f || !f.share_ctx) return;
  // 旧的示例文件如果现在被后缀规则排除了，清掉并重新找
  if(f.sample_file && trSampleSuffixExcluded(f.sample_file)) f.sample_file = '';
  if(f.sample_success && trSampleSuffixExcluded(f.sample_success)) f.sample_success = '';
  if(f.sample_file || f.sample_success){ trUpdateRenameHint(); return; }
  if(f._sampleScanning) return;
  trScanSample();
}

/* 剧集任务：链接填好（打开 / 离开输入框）就静默解析，再自动找示例 */
function trAutoResolve(){
  var f = TR.form;
  if(!f) return;
  if(f.task_type === 'movie'){ trAutoResolveMovie(); return; }
  if(!f.drive) return;   // 还没选网盘，别发空 drive 请求

  var urlEl = $('trUrl'), codeEl = $('trCode');
  if(urlEl) f.share_url = String(urlEl.value || '').trim();
  if(codeEl) f.share_code = String(codeEl.value || '').trim();
  var url = String(f.share_url || '').trim();
  if(!url) return;

  var key = trShareKey(f);
  if(f._resolveKey === key && f.share_ctx){ trEnsureSample(); return; }
  if(f._resolvingKey === key) return;

  // 只有链接真的换了，才重置来源目录和示例；初次打开保留已保存的选择
  var prevKey = f._resolveKey || '';
  if(prevKey && prevKey !== key){
    f.source_folder_id = '0';
    f.source_folder_name = '根目录';
    f.source_folder_path = '根目录';
    trClearSampleState(f);
  }
  f._resolvingKey = key;
  f._resolveErr = '';
  f.share_ctx = null;
  f.share_folders = [];
  f.share_err = '';
  trUpdateRenameHint();

  trApi('POST', 'api/share/' + encodeURIComponent(f.drive) + '/resolve',
        {url: f.share_url, code: f.share_code}).then(function(res){
    if(TR.form !== f) return;
    f._resolvingKey = '';
    if(!res.ok){
      f._resolveErr = trMsg(res);
      f.share_err = f._resolveErr;
      f.sample_scanned = true;
      trUpdateRenameHint();
      return;
    }
    f.share_ctx = res.data.share_ctx;
    f.share_stack = [{id: '0', name: '根目录'}];
    f.share_err = '';
    f._resolveErr = '';
    f._resolveKey = key;
    trEnsureSample();
  }).catch(function(e){
    if(TR.form !== f) return;
    f._resolvingKey = '';
    f._resolveErr = String(e);
    f.share_err = f._resolveErr;
    trUpdateRenameHint();
  });
}

/* 电影任务：链接填好就自动解析，直接出文件列表 */
function trAutoResolveMovie(force){
  var f = TR.form;
  if(!f) return;
  if(!f.drive) return;   // 还没选网盘，别发空 drive 请求
  var urlEl = $('trUrl'), codeEl = $('trCode');
  if(urlEl) f.share_url = String(urlEl.value || '').trim();
  if(codeEl) f.share_code = String(codeEl.value || '').trim();
  var url = String(f.share_url || '').trim();
  if(!url) return;

  var key = trShareKey(f);
  if(!force && f._resolveKey === key) return;
  if(f._resolvingKey === key) return;
  if(!force && f.parsed_once && ((f.movie_tree || []).length || (f.movie_files || []).length)){
    f._resolveKey = key;
    return;
  }

  var prevKey = f._resolveKey || '';
  if(prevKey && prevKey !== key){
    f.movie_tree = [];
    f.movie_sel = {};
    f.movie_files = [];
    f.parsed_once = false;
  }
  f._resolvingKey = key;
  f.movie_err = '';
  var box = $('trMovieFiles');
  if(box) box.innerHTML = '<div class="tr-movie-empty">正在解析链接…</div>';

  trApi('POST', 'api/transfer/movie/resolve', {
    drive: f.drive, share_url: f.share_url, share_code: f.share_code
  }).then(function(res){
    if(TR.form !== f) return;
    f._resolvingKey = '';
    if(!res.ok){
      f.movie_err = trMsg(res);
      if(TR.view === 'form'){ collectForm(); renderTaskForm(); }
      return;
    }
    f.movie_err = '';
    f.movie_tree = res.data.files || [];
    f.movie_sel = {};
    f.parsed_once = true;
    f._resolveKey = key;
    if(TR.view === 'form'){ collectForm(); renderTaskForm(); }
  }).catch(function(e){
    if(TR.form !== f) return;
    f._resolvingKey = '';
    f.movie_err = String(e);
    if(TR.view === 'form'){ collectForm(); renderTaskForm(); }
  });
}

var _renameHintToken = 0;
/* 缓存剧集任务「最终保存」示例文件名：smart/regex 重命名后、未启用重命名时的原名 */
var _seriesSampleNameToken = 0;
/* 手动重命名过的文件：取一个作为保存示例（优先当前样例文件对应的那条） */
function trSeriesManualSample(){
  var f = TR.form || {};
  var ov = (f.rename_overrides && typeof f.rename_overrides === 'object')
    ? f.rename_overrides : {};
  var ids = Object.keys(ov);
  if(!ids.length) return '';
  var sid = f.sample_id != null ? String(f.sample_id) : '';
  if(sid && ov[sid]) return String(ov[sid] || '').trim();
  return String(ov[ids[0]] || '').trim();
}

function trSeriesSampleFileName(){
  var f = TR.form || {};
  if(f.task_type === 'movie') return '';
  var scrapeLocked = !!(f.scrape_enabled && f._seriesScrapeName);
  var manual = scrapeLocked ? '' : trSeriesManualSample();
  if(manual) return manual;
  if(f._seriesSampleFileName) return f._seriesSampleFileName;
  var en = $('trRenameEnabled');
  var rawSample = f.sample_file || '';
  if(rawSample && trSampleSuffixExcluded(rawSample)) rawSample = '';
  if(en && !en.checked){
    return rawSample;
  }
  if(f.rename_mode === 'regex'){
    var rule = trVal('trEpisodeRegex');
    var repl = trVal('trRenameRepl');
    if(rule && repl && rawSample){
      var out = trRenamePreview(rawSample, rule, repl);
      if(out && out !== 'NOMATCH' && out.indexOf('ERR:') !== 0) return out;
    }
  }
  return '';
}
function trIsDefaultSeriesRepl(v, name){
  v = String(v || '').trim();
  var n = String(name || '').trim();
  if(!v) return true;
  if(v === TR_PRESET_EPISODE_LEGACY_REPL || v === TR_PRESET_EPISODE.repl) return true;
  if(n && v === (n + ' - S01E$1')) return true;
  if(n && v === (n + ' - S{season:02d}E{episode:02d}')) return true;
  return false;
}

/* 识别到日期类节目时把重命名模板切成 {date}-期，普通剧集时切回默认模板 */
function trAutoFillRepl(isDaily){
  var el = $('trRenameRepl');
  if(!el || !TR.form) return;
  var cur = String(el.value || '').trim();
  var name = trVal('trName') || '';
  var daily = '{date}-期{part}';
  var dailyOld = '{date}-期';
  var series = TR_PRESET_EPISODE_LEGACY_REPL.replace('剧集名称', name);
  if(TR.form.task_type === 'variety'){
    var variety = TR_PRESET_VARIETY.repl;
    if(name) variety = variety.split('{task}').join(name);
    var curOk = (cur === variety) || (cur === TR_PRESET_VARIETY.repl)
      || (name && cur === TR_PRESET_VARIETY.repl.split('{task}').join(name));
    if(!curOk && (trIsOldVarietyRepl(cur) || cur === daily || cur === dailyOld
        || trIsDefaultSeriesRepl(cur, name) || !cur)){
      el.value = variety;
      TR.form.rename_repl = variety;
      TR.form._replTaskName = name;
    }
    return;
  }
  if(isDaily){
    if(cur !== daily && (cur === dailyOld || trIsDefaultSeriesRepl(cur, name))){
      el.value = daily;
      TR.form.rename_repl = daily;
    }
  } else if(cur === daily || cur === dailyOld){
    el.value = series;
    TR.form.rename_repl = series;
  }
}

/* 自动刮削预览参数：供示例 / 最终保存示例按最终落盘规则计算 */
function trScrapePreviewInfo(){
  var f = TR.form || {};
  if(!f.scrape_enabled || f.task_type === 'movie') return null;
  return {
    scrape_enabled: true,
    task_type: f.task_type === 'variety' ? 'variety' : 'series',
    scrape_category: f.task_type === 'variety'
      ? 'variety' : (f.scrape_category || 'tv'),
    scrape_tmdb_id: Number(f.scrape_tmdb_id || 0) || 0,
    scrape_tmdb_kind: f.scrape_tmdb_kind || '',
    scrape_tmdb_title: f.scrape_tmdb_title || '',
    scrape_tmdb_year: String(f.scrape_tmdb_year || ''),
    scrape_meta_id: Number(f.scrape_meta_id || 0) || 0,
    scrape_season: (typeof trScrapeSelSeason === 'function'
      ? trScrapeSelSeason(f) : -1),
    season_folder_enabled: !!f.season_folder_enabled,
    lang_folder_enabled: !!f.lang_folder_enabled,
    lang_folder_name: f.lang_folder_name || '国语',
    name: String(f.name || '').trim() || String(f.scrape_tmdb_title || '') || '未命名任务'
  };
}

function trRefreshScrapeDependent(){
  var f = TR.form;
  if(!f) return;
  f._seriesScrapeName = '';
  f._seriesScrapeRelDir = '';
  _trFilterDataKey = '';
  if(typeof trUpdateRenameHint === 'function') trUpdateRenameHint();
  if(typeof trComputeSeriesSampleName === 'function') trComputeSeriesSampleName();
  if(typeof trUpdateTargetHints === 'function') trUpdateTargetHints();
}

if(typeof window !== 'undefined'){
  window.trOnScrapeTemplatesSaved = function(){
    if(typeof trScrapeUpdateExample === 'function') trScrapeUpdateExample();
    trRefreshScrapeDependent();
  };
}

function trComputeSeriesSampleName(){
  var f = TR.form || {};
  if(f.task_type === 'movie') return;
  var sp = trScrapePreviewInfo();
  if(sp){
    f._seriesScrapeName = '';
    f._seriesScrapeRelDir = '';
    var rawSampleS = f.sample_file || '';
    if(rawSampleS && trSampleSuffixExcluded(rawSampleS)) rawSampleS = '';
    if(!rawSampleS){
      rawSampleS = f.sample_success || '';
      if(rawSampleS && trSampleSuffixExcluded(rawSampleS)) rawSampleS = '';
    }
    if(!rawSampleS || !sp.scrape_tmdb_id){
      f._seriesSampleFileName = '';
      f._seriesSampleNameToken = (++_seriesSampleNameToken);
      trUpdateTargetHints();
      return;
    }
    var tokenS = ++_seriesSampleNameToken;
    var parentsS = [];
    if(f.source_folder_id && f.source_folder_id !== '0' && f.source_folder_name){
      parentsS = [f.source_folder_name];
    }
    trApi('POST', 'api/transfer/name_preview', {
      names: [rawSampleS], name: rawSampleS, parents: parentsS,
      task_name: trVal('trName') || '',
      task_type: f.task_type || 'series',
      rule: trVal('trEpisodeRegex') || '',
      repl: trVal('trRenameRepl') || '', mode: 'smart', scrape: sp
    }).then(function(res){
      if(tokenS !== _seriesSampleNameToken) return;
      var d = (res.ok && res.data) || {};
      var sn = d.scrape_name || '';
      f._seriesSampleNameToken = tokenS;
      if(sn){
        f._seriesSampleFileName = sn;
        f._seriesScrapeName = sn;
        f._seriesScrapeRelDir = d.scrape_rel_dir || '';
      } else {
        f._seriesSampleFileName = d.new_name || rawSampleS;
        f._seriesScrapeName = '';
        f._seriesScrapeRelDir = '';
      }
      trUpdateTargetHints();
    }).catch(function(){
      if(tokenS !== _seriesSampleNameToken) return;
      f._seriesSampleNameToken = tokenS;
      f._seriesSampleFileName = rawSampleS;
      f._seriesScrapeName = '';
      f._seriesScrapeRelDir = '';
      trUpdateTargetHints();
    });
    return;
  }
  f._seriesScrapeName = '';
  f._seriesScrapeRelDir = '';
  var en = $('trRenameEnabled');
  var rawSample0 = f.sample_file || '';
  if(rawSample0 && trSampleSuffixExcluded(rawSample0)) rawSample0 = '';
  if(en && !en.checked){
    // 关闭重命名：用 sample_file 原文件名（与老代码行为一致）
    f._seriesSampleFileName = rawSample0;
    f._seriesSampleNameToken = (_seriesSampleNameToken = _seriesSampleNameToken + 1);
    trUpdateTargetHints();
    return;
  }
  if(f.rename_mode === 'regex'){
    // 手动正则：与老代码 trUpdateRenameHint 的 regex 分支完全一致，用 sample_file
    var rule = trVal('trEpisodeRegex');
    var repl = trVal('trRenameRepl');
    var sf = rawSample0;
    if(rule && repl && sf){
      var out = trRenamePreview(sf, rule, repl);
      if(out && out !== 'NOMATCH' && out.indexOf('ERR:') !== 0){
        f._seriesSampleFileName = out;
        f._seriesSampleNameToken = (_seriesSampleNameToken = _seriesSampleNameToken + 1);
        trUpdateTargetHints();
        return;
      }
    }
    // 正则未匹配或没示例：留空（与老代码显示「正则未匹配示例文件」对应，不回退原文件名）
    f._seriesSampleFileName = '';
    f._seriesSampleNameToken = (_seriesSampleNameToken = _seriesSampleNameToken + 1);
    trUpdateTargetHints();
    return;
  }
  // smart 模式：严格只用 sample_success（能成功重命名的文件），不 fallback 到 sample_file
  // 老代码 smart 分支在 sample_success 为空时显示「没有找到可成功重命名的文件」
  var succ = f.sample_success || '';
  if(succ && trSampleSuffixExcluded(succ)) succ = '';
  if(!succ){
    f._seriesSampleFileName = '';
    f._seriesSampleNameToken = (_seriesSampleNameToken = _seriesSampleNameToken + 1);
    trUpdateTargetHints();
    return;
  }
  var token = ++_seriesSampleNameToken;
  var parents = [];
  if(f.source_folder_id && f.source_folder_id !== '0' && f.source_folder_name){
    parents = [f.source_folder_name];
  }
  trApi('POST', 'api/transfer/name_preview', {
    names: [succ], name: succ, parents: parents,
    task_name: trVal('trName') || '',
    task_type: f.task_type || 'series',
    rule: trVal('trEpisodeRegex') || '',
    repl: trVal('trRenameRepl') || '', mode: 'smart'
  }).then(function(res){
    if(token !== _seriesSampleNameToken) return;
    var info = (res.ok && res.data && res.data.info) || null;
    if(info) trAutoFillRepl(!!info.is_daily || !!info.is_variety_episode);
    var useSample = (res.ok && res.data && (res.data.sample || succ)) || succ;
    var raw = (res.ok && res.data && res.data.new_name) || '';
    var mapping = trParseMapping(f.mapping);
    var nn = trApplyMapping(raw, mapping, useSample);
    if(!nn || nn === useSample) nn = useSample;
    f._seriesSampleFileName = nn;
    f._seriesSampleNameToken = token;
    trUpdateTargetHints();
  }).catch(function(){
    if(token !== _seriesSampleNameToken) return;
    f._seriesSampleFileName = succ;
    f._seriesSampleNameToken = token;
    trUpdateTargetHints();
  });
}
function trUpdateScrapeRenameHint(el, sp){
  var f = TR.form || {};
  var sample = f.sample_file || '';
  if(sample && trSampleSuffixExcluded(sample)) sample = '';
  if(!sample){
    sample = f.sample_success || '';
    if(sample && trSampleSuffixExcluded(sample)) sample = '';
  }
  if(!sample){
    if(f._sampleScanning){
      el.style.color = '';
      el.textContent = '正在扫描来源目录，寻找示例…';
      return;
    }
    if(f.share_ctx && !f.sample_scanned && !f._sampleScanning){
      el.style.color = '';
      el.textContent = '正在扫描来源目录，寻找示例…';
      trScanSample();
      return;
    }
    el.style.color = '';
    el.textContent = f.sample_scanned
      ? '来源目录里没有找到可用的示例文件。'
      : '选择来源目录后，这里显示最终落盘文件名示例。';
    return;
  }
  if(!sp.scrape_tmdb_id){
    el.style.color = '';
    el.textContent = '已启用刮削，选定 TMDB 条目后这里显示最终落盘文件名示例。';
    return;
  }
  var token = ++_renameHintToken;
  var parents = [];
  if(f.source_folder_id && f.source_folder_id !== '0' && f.source_folder_name){
    parents = [f.source_folder_name];
  }
  el.style.color = '';
  el.textContent = '正在按最终落盘规则计算示例…';
  trApi('POST', 'api/transfer/name_preview', {
    names: [sample], name: sample, parents: parents,
    task_name: trVal('trName') || '',
    task_type: f.task_type || 'series',
    rule: trVal('trEpisodeRegex') || '',
    repl: trVal('trRenameRepl') || '', mode: 'smart', scrape: sp
  }).then(function(res){
    if(token !== _renameHintToken) return;
    var e2 = $('trRenameHint'); if(!e2) return;
    if(!res.ok || !res.data){ e2.style.color = '#cf1322'; e2.textContent = '示例计算失败'; return; }
    var useSample = res.data.sample || sample;
    var sn = res.data.scrape_name || '';
    e2.style.color = '';
    if(sn){
      e2.innerHTML = '示例：' + esc(useSample) + ' → <span class="tr-rename-final">' + esc(sn) + '</span>';
      return;
    }
    var raw = res.data.new_name || '';
    var mapping = trParseMapping(f.mapping);
    var nn = trApplyMapping(raw, mapping, useSample);
    if(!nn || nn === useSample){
      e2.textContent = '未匹配到 TMDB 集，沿用转存文件名：' + useSample;
    } else {
      e2.innerHTML = '示例：' + esc(useSample) + ' → <span class="tr-rename-final">' + esc(nn) + '</span>';
    }
  }).catch(function(e){
    if(token !== _renameHintToken) return;
    var e2 = $('trRenameHint');
    if(e2){ e2.style.color = '#cf1322'; e2.textContent = '示例计算失败：' + zhText(e); }
  });
}

function trUpdateRenameHint(){
  var el = $('trRenameHint');
  if(!el) return;
  if(TR.form && TR.form._resolvingKey){
    el.style.color = '';
    el.textContent = '正在解析链接…';
    return;
  }
  if(TR.form && TR.form._resolveErr){
    el.style.color = '#cf1322';
    el.textContent = '链接解析失败：' + zhText(TR.form._resolveErr);
    return;
  }
  var scrapePreview = trScrapePreviewInfo();
  if(scrapePreview){
    trUpdateScrapeRenameHint(el, scrapePreview);
    return;
  }
  var en = $('trRenameEnabled');
  if(en && !en.checked){
    el.style.color = '';
    el.textContent = '未启用重命名，将按原文件名转存到网盘。';
    return;
  }
  var mode = (TR.form && TR.form.rename_mode) || 'smart';
  var sample = TR.form && TR.form.sample_file;
  var manualN = (TR.form && TR.form.rename_overrides
    && typeof TR.form.rename_overrides === 'object')
    ? Object.keys(TR.form.rename_overrides).length : 0;
  if(manualN){
    el.style.color = '';
    el.textContent = '已手动重命名 ' + manualN + ' 个文件，最终保存示例已按手动文件名更新。';
    return;
  }
  if(mode !== 'regex'){
    var succ = (TR.form && TR.form.sample_success) || '';
    if(succ && trSampleSuffixExcluded(succ)) succ = '';
    if(!succ){
      if(TR.form && TR.form._sampleScanning){
        el.style.color = '';
        el.textContent = '正在扫描来源目录，寻找成功示例…';
        return;
      }
      if(TR.form && TR.form.share_ctx && !TR.form.sample_scanned && !TR.form._sampleScanning){
        el.style.color = '';
        el.textContent = '正在扫描来源目录，寻找成功示例…';
        trScanSample();
        return;
      }
      el.style.color = '';
      if(TR.form && TR.form.sample_scanned){
        el.textContent = '来源目录里没有找到可成功重命名的文件。';
      } else {
        el.textContent = '选择来源目录后，这里显示成功示例。';
      }
      return;
    }
    var token = ++_renameHintToken;
    var parents = [];
    if(TR.form && TR.form.source_folder_id && TR.form.source_folder_id !== '0' && TR.form.source_folder_name){
      parents = [TR.form.source_folder_name];
    }
    el.style.color = '';
    el.textContent = '正在识别示例…';
    trApi('POST', 'api/transfer/name_preview', {
      names: [succ], name: succ, parents: parents,
      task_name: trVal('trName') || '',
      task_type: (TR.form && TR.form.task_type) || 'series',
      rule: trVal('trEpisodeRegex') || '',
      repl: trVal('trRenameRepl') || '', mode: 'smart'
    }).then(function(res){
      if(token !== _renameHintToken) return;
      var e2 = $('trRenameHint'); if(!e2) return;
      if(!res.ok || !res.data){ e2.style.color='#cf1322'; e2.textContent='示例计算失败'; return; }
      var useSample = res.data.sample || succ;
      var raw = res.data.new_name || '';
      var mapping = trParseMapping(TR.form && TR.form.mapping);
      var nn = trApplyMapping(raw, mapping, useSample);
      e2.style.color = '';
      if(!nn || nn === useSample){
        e2.textContent = '识别不出集数，保留原名：' + useSample;
      } else {
        e2.innerHTML = '示例：' + esc(useSample) + ' → <span class="tr-rename-final">' + esc(nn) + '</span>';
      }
    }).catch(function(e){
      if(token !== _renameHintToken) return;
      var e2 = $('trRenameHint'); if(e2){ e2.style.color='#cf1322'; e2.textContent='示例计算失败：' + zhText(e); }
    });
    return;
  }
  var rule = trVal('trEpisodeRegex');
  var repl = trVal('trRenameRepl');
  el.style.color = '';
  if(!rule && !repl){
    el.textContent = '填写两个正则后，这里显示重命名后的文件名示例。';
    return;
  }
  if(!rule || !repl){
    el.textContent = '两个框都填写后，这里显示重命名后的文件名示例。';
    return;
  }
  if(!sample){
    if(TR.form && TR.form._sampleScanning){
      el.style.color = '';
      el.textContent = '正在扫描来源目录，寻找示例…';
      return;
    }
    // 手动正则模式下也要自动扫描示例，避免必须来回切换模式才出现
    if(TR.form && TR.form.share_ctx && !TR.form.sample_scanned && !TR.form._sampleScanning){
      el.style.color = '';
      el.textContent = '正在扫描来源目录，寻找示例…';
      trScanSample();
      return;
    }
    el.textContent = '已填写正则；解析链接并选择来源目录后，这里显示该目录第一个文件的示例。';
    return;
  }
  var out = trRenamePreview(sample, rule, repl);
  if(out.indexOf('ERR:') === 0){
    el.style.color = '#cf1322';
    el.textContent = '正则无效：' + out.slice(4);
    return;
  }
  if(out === 'NOMATCH'){
    el.style.color = '#cf1322';
    el.textContent = '正则未匹配示例文件（' + sample + '），重命名后文件名不会变化。';
    return;
  }
  var mapping = trParseMapping(TR.form && TR.form.mapping);
  var finalName = trApplyMapping(out, mapping, sample);
  el.innerHTML = '示例：' + esc(sample) + ' → <span class="tr-rename-final">' + esc(finalName) + '</span>';
}

function openRegexHelp(){
  var m = $('trRegexModal');
  if(!m) return;
  m.classList.add('active');
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
  var cl = $('trRegexCloseBtn');
  if(cl) cl.onclick = function(){ m.classList.remove('active'); };
}

function doPreview(){
  collectForm();
  var p = formPayload();
  if(!p.share_url){ showToast('请先填写分享链接', 'warning'); return; }
  showToast('预览中…', 'success', 1200);
  trApi('POST', 'api/transfer/preview', p).then(function(res){
    if(!res.ok){
      TR.form.preview = {error: trMsg(res)};
    } else if(res.data && res.data.ok === false){
      TR.form.preview = {error: res.data.error || '预览失败'};
    } else {
      TR.form.preview = res.data || {};
    }
    renderTaskForm();
  }).catch(function(e){ TR.form.preview = {error: String(e)}; renderTaskForm(); });
}

function saveTask(runNow){
  collectForm();
  var f = TR.form;
  if(!String(f.name || '').trim()){ showToast('任务名不能为空', 'warning'); return; }
  if(!String(f.drive || '').trim()){ showToast('请先选择网盘', 'warning'); return; }
  if(!f.share_url){ showToast('请填写分享链接', 'warning'); return; }
  if(f.task_type === 'movie'){
    f.movie_files = trMovieSelected();
    if(!Array.isArray(f.movie_files) || !f.movie_files.length){
      showToast('请先解析链接并勾选要保存的文件', 'warning');
      return;
    }
    var seen = {}, dup = '';
    f.movie_files.forEach(function(it){
      var full = String((it && it.full_name) || '').trim();
      if(!full){
        var nm = String((it && it.name) || '');
        var ext = nm.indexOf('.') >= 0 ? nm.split('.').pop() : '';
        var base = String((it && it.new_name) || nm.split('.')[0] || nm);
        full = base + (ext ? '.' + ext : '');
      }
      var tid = Number((it && it.tmdb_id) || 0);
      var gkey = tid > 0 ? ('t' + tid) : ('n' + String((it && it.new_name) || '').trim().toLowerCase());
      var dkey = gkey + '|' + full;
      if(seen[dkey]) dup = full;
      seen[dkey] = 1;
    });
    if(dup){ showToast('同一部电影内文件名重复：' + dup + '，请修改后保存', 'danger'); return; }
  }
  var downloadLocal = f.download_local !== false;
  if(downloadLocal && !String(f.local_parent || '').trim()){
    showToast('已勾选下载到本地，请选择本地目录', 'warning'); return;
  }
  if(f.other_enabled){
    if(!String(f.other_cloud_drive || '').trim()){
      showToast('已勾选跨盘转存，请选择目标网盘', 'warning'); return;
    }
    if(!String(f.other_cloud_parent_path || '').trim()){
      showToast('已勾选跨盘转存，请选择目标目录', 'warning'); return;
    }
    if(String(f.other_cloud_drive) === String(f.drive)){
      showToast('跨盘转存不能选择当前任务网盘', 'warning'); return;
    }
  }
  if(f.task_type === 'series' && f.merge_enabled){
    if(!(f.merge_sources || []).some(function(s){ return String((s && s.share_url) || '').trim(); })){
      showToast('请在「音轨合并 → 设置」里添加副音轨链接', 'warning'); return;
    }
  }
  if(f.task_type !== 'movie' && f.scrape_enabled && !Number(f.scrape_tmdb_id || 0)){
    showToast('已启用刮削，请先搜索并选定正确的 TMDB 条目', 'warning');
    var q = $('trScrapeQuery');
    if(q && q.focus) q.focus();
    return;
  }
  var proceed = function(){
    collectForm();
    var doubts = [];
    if(TR.form.share_err) doubts.push('分享链接上次解析失败：' + TR.form.share_err);
    if(TR.form.task_type !== 'movie' && downloadLocal && TR.form.rename_enabled &&
       (!String(TR.form.episode_regex || '').trim() || !String(TR.form.rename_repl || '').trim())){
      doubts.push('已启用正则重命名，但提取正则或重命名正则未填写');
    }
    if(downloadLocal && TR.form.media_library_guid && TR.mediaConfigured === false){
      doubts.push('已选择媒体库，但媒体库未登录/不可用，下载后无法刷新');
    }
    if(doubts.length){
      confirmAction('检测到以下项可能不会生效：<br><ul style="margin:8px 0 0 18px;padding:0">'
        + doubts.map(function(x){ return '<li>' + esc(x) + '</li>'; }).join('')
        + '</ul><br>是否仍然保存？',
        {title:'请确认', okText:'仍然保存', cancelText:'返回修改'})
        .then(function(yes){ if(yes) doSaveTask(runNow); });
    } else {
      doSaveTask(runNow);
    }
  };
  // 保存只写数据库：不在这里解析云端路径、不探测本地目录，
  // 目录/权限在“选择”阶段校验，云端目录等运行时再创建
  proceed();
}

function doSaveTask(runNow, retried){
  if(TR.saving) return;
  TR.saving = true;
  collectForm();
  var f = TR.form;
  var payload = formPayload();
  var isMovie = (f.task_type === 'movie');
  var base = isMovie ? 'api/movie-tasks/tasks' : 'api/transfer/tasks';
  var p;
  if(f.id){
    p = trApi('PUT', base + '/' + f.id, payload).then(function(res){
      if(res.ok && runNow){
        return trApi('POST', base + '/' + f.id + '/run').then(function(rr){
          if(!rr.ok) res._runFailed = trMsg(rr);
          return res;
        });
      }
      return res;
    });
  } else {
    payload.run_now = !!runNow;
    p = trApi('POST', base, payload);
  }
  p.then(function(res){
    TR.saving = false;
    if(!res.ok){
      var det = res.data && res.data.detail;
      if(det && det.code === 'need_auth' && !retried && window.PanAuthDirs){
        PanAuthDirs.handleNeedAuth(det, function(){ doSaveTask(runNow, true); })
          .catch(function(){});
        return;
      }
      showToast(trMsg(res), 'danger'); return;
    }
    if(TR.form !== f) return;   // 保存期间已切到别的任务，不要用旧结果改界面
    showToast(res._runFailed ? ('已保存，但启动失败：' + res._runFailed)
                              : (runNow ? '已保存并开始运行' : '已保存'),
              res._runFailed ? 'warning' : 'success');
    TR.view = 'list';
    TR.editId = null;
    TR.listTab = (f.task_type === 'movie') ? 'movie'
      : (f.task_type === 'variety' ? 'variety' : 'series');
    loadTransferTasks();
  }).catch(function(e){ TR.saving = false; showToast('保存失败：' + e, 'danger'); });
}

function trShowMenu(x, y, items){
  var old = document.getElementById('trCtxMenu');
  if(old && old.parentNode) old.parentNode.removeChild(old);
  var menu = document.createElement('div');
  menu.id = 'trCtxMenu';
  menu.className = 'ctx-menu';
  menu.style.left = x + 'px';
  menu.style.top = y + 'px';
  (items || []).forEach(function(it){
    var b = document.createElement('div');
    b.className = 'ctx-item' + (it.cls ? (' ' + it.cls) : '');
    b.textContent = it.label;
    b.onclick = function(ev){
      ev.stopPropagation();
      closeMenu();
      if(it.act) it.act();
    };
    menu.appendChild(b);
  });
  document.body.appendChild(menu);
  var _docHandler = null;
  function closeMenu(){
    if(menu.parentNode) menu.parentNode.removeChild(menu);
    if(_docHandler){
      document.removeEventListener('mousedown', _docHandler, true);
      _docHandler = null;
    }
  }
  setTimeout(function(){
    _docHandler = function(ev){
      if(!menu.contains(ev.target)) closeMenu();
    };
    document.addEventListener('mousedown', _docHandler, true);
  }, 0);
}

/* ---------- 跨盘秒传能力表（来源盘 × 目标盘） ---------- */
var CROSS_MATRIX = null;
function loadCrossMatrix(){
  if(CROSS_MATRIX) return Promise.resolve(CROSS_MATRIX);
  return fetch('api/task/cross/instant-matrix', {cache: 'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(d){ CROSS_MATRIX = d || null; return CROSS_MATRIX; })
    .catch(function(){ return null; });
}

function crossInstantSupported(matrix, srcType, dstType){
  if(!matrix || !srcType || !dstType) return null;
  var row = (matrix.support || {})[srcType];
  if(!row || row[dstType] === undefined) return null;
  return row[dstType] === true;
}

/* 选择目标网盘时不支持秒传的确认：true=下一步，false=返回上一步 */
function crossAskNoInstant(){
  return confirmAction('以当前网盘到目标网盘的传输不支持秒传，是否继续？', {
    title: '提示', okText: '下一步', cancelText: '返回上一步', okCls: 'primary'
  });
}

/* ---------- 其他网盘选择弹窗（排除当前任务已用的账号） ---------- */
function pickOtherCloudDrive(exceptId, onPick){
  var accounts = (typeof DRIVE_ACCOUNTS !== 'undefined' && DRIVE_ACCOUNTS) ? DRIVE_ACCOUNTS : null;
  if(!accounts || !accounts.length){
    showToast('还没有已登录的网盘账号', 'warning');
    return;
  }
  var list = accounts.filter(function(a){ return String(a.id) !== String(exceptId || ''); });
  // 来源盘（有的话）用于秒传能力矩阵判定
  var srcType = '';
  if(exceptId){
    for(var si = 0; si < accounts.length; si++){
      if(String(accounts[si].id) === String(exceptId)){ srcType = accounts[si].type || ''; break; }
    }
  }
  var oldMask = document.getElementById('otherDriveModal');
  if(oldMask && oldMask.parentNode) oldMask.parentNode.removeChild(oldMask);
  var rows = list.map(function(a){
    return '<div class="nas-row" data-pick="' + esc(a.id) + '" data-dtype="' + esc(a.type || '') + '" style="cursor:pointer">'
      + '<span class="nas-ico"><img src="' + esc(driveIconUrl(a.type)) + '" alt="" style="width:18px;height:18px;border-radius:4px;vertical-align:middle"></span>'
      + '<span class="nas-nm">' + esc(driveTypeName(a.type)) + '（' + esc(a.name || '') + '）</span>'
      + '<span class="od-cap"></span>'
      + '</div>';
  }).join('');
  if(!rows) rows = '<div class="nas-empty" style="padding:24px 0;text-align:center">没有可选的其他网盘账号</div>';
  var mask = document.createElement('div');
  mask.className = 'modal-mask';
  mask.id = 'otherDriveModal';
  mask.innerHTML = '<div class="modal" style="width:440px;max-width:92vw">'
    + '<div class="modal-head"><span>选择其他网盘</span><button class="modal-x" type="button" title="关闭">×</button></div>'
    + '<div class="modal-body" style="padding-bottom:8px"><div class="nas-list mode-list" style="max-height:44vh;overflow:auto">' + rows + '</div></div>'
    + '<div class="modal-foot"><button class="btn" type="button" id="odCancel">取消</button></div>'
    + '</div>';
  document.body.appendChild(mask);
  mask.classList.add('active');
  if(typeof bringFloatFront === 'function') bringFloatFront(mask);
  function close(){ if(mask.parentNode) mask.parentNode.removeChild(mask); }
  mask.querySelector('.modal-x').onclick = close;
  document.getElementById('odCancel').onclick = close;
  // 来源盘已知时，右侧显示每个目标盘是否支持秒传
  if(srcType){
    loadCrossMatrix().then(function(m){
      if(!m || !mask.parentNode) return;
      mask.querySelectorAll('[data-pick]').forEach(function(el){
        var cap = el.querySelector('.od-cap');
        var dt = el.getAttribute('data-dtype');
        if(!cap || !dt) return;
        var ok = crossInstantSupported(m, srcType, dt);
        if(ok === null) return;
        cap.textContent = ok ? '支持秒传' : '不支持秒传';
        cap.className = 'od-cap ' + (ok ? 'ok' : 'no');
      });
    });
  }
  mask.querySelectorAll('[data-pick]').forEach(function(el){
    el.onclick = function(){
      var id = el.getAttribute('data-pick');
      var acc = null;
      for(var i = 0; i < list.length; i++){
        if(String(list[i].id) === String(id)){ acc = list[i]; break; }
      }
      close();
      if(!acc) return;
      loadCrossMatrix().then(function(m){
        var ok = crossInstantSupported(m, srcType, acc.type);
        if(ok !== false){
          if(typeof onPick === 'function') onPick(acc);
          return;
        }
        crossAskNoInstant().then(function(yes){
          if(yes){
            if(typeof onPick === 'function') onPick(acc);
          } else {
            // 返回上一步：重新打开目标网盘选择
            pickOtherCloudDrive(exceptId, onPick);
          }
        });
      });
    };
  });
}

/* ---------- 云端目录选择弹窗（样式同 NAS 目录选择器） ---------- */
function pickCloudDir(drive, onPick, title, opts){
  if(!drive){ showToast('请先选择网盘', 'warning'); return; }
  opts = opts || {};
  var showLocalDir = !!opts.localDir;
  var oldMask = document.getElementById('cloudPickerModal');
  if(oldMask && oldMask.parentNode) oldMask.parentNode.removeChild(oldMask);
  var stack = [{id: '0', name: '根目录'}];
  var items = [];
  var selected = null;
  var isIcon = (typeof getFileViewMode === 'function' ? getFileViewMode() : 'icon') === 'icon';
  var cache = {};
  var loading = false;
  var loadSeq = 0;
  var mask = document.createElement('div');
  mask.className = 'modal-mask';
  mask.id = 'cloudPickerModal';
  mask.innerHTML = '<div class="modal modal-fixed">'
    + '<div class="modal-head"><span>' + (title || '选择转存目录') + '</span><button class="modal-x" type="button" title="关闭">×</button></div>'
    + '<div class="modal-body"><div class="nas-wrap">'
    + '<div class="nas-head"><div class="nas-path path-bar crumbs" id="cpPath"></div>'
    + '<button class="nas-icon-btn" type="button" id="cpViewToggle" title="切换视图">' + (isIcon ? '≡' : '▦') + '</button></div>'
    + '<div id="cpUpWrap"></div>'
    + '<div class="nas-list ' + (isIcon ? 'mode-icon' : 'mode-list') + '" id="cpList"></div>'
    + '</div></div>'
    + '<div class="modal-foot"' + (showLocalDir ? ' style="align-items:center"' : '') + '>'
    + (showLocalDir
        ? '<label class="cp-local-dir" style="display:inline-flex;align-items:center;gap:6px;margin-right:auto;cursor:pointer;font-size:13px;color:#333"><input type="checkbox" id="cpLocalDir" style="margin:0;cursor:pointer"><span id="cpLocalText">本地目录</span></label>'
        : '')
    + '<button class="btn" type="button" id="cpCancel">取消</button><button class="btn primary" type="button" id="cpOk">选择当前目录</button></div>'
    + '</div>';
  document.body.appendChild(mask);
  mask.classList.add('active');
  if(typeof bringFloatFront === 'function') bringFloatFront(mask);

  function cur(){ return stack[stack.length - 1]; }
  function close(){ if(mask.parentNode) mask.parentNode.removeChild(mask); }

  function render(){
    var path = document.getElementById('cpPath');
    var list = document.getElementById('cpList');
    var upWrap = document.getElementById('cpUpWrap');
    if(!path || !list || !upWrap) return;
    path.innerHTML = '';
    var head = path.parentNode;
    if(head){
      var rb = head.querySelector('.crumb-refresh');
      if(!rb){
        rb = makeCrumbRefresh();
        head.insertBefore(rb, path);
      }
      rb.onclick = function(ev){
        ev.preventDefault();
        ev.stopPropagation();
        var c = cur();
        delete cache[String(c.id || '0')];
        load();
      };
    }
    stack.forEach(function(x, i){
      if(i > 0){
        var sep = document.createElement('span');
        sep.textContent = '›';
        sep.style.color = '#bbb';
        sep.style.padding = '0 2px';
        path.appendChild(sep);
      }
      var last = i === stack.length - 1;
      var c = document.createElement('span');
      c.className = 'crumb' + (last ? ' cur' : '');
      c.textContent = x.name;
      c.setAttribute('data-jump', String(i));
      if(!last){
        c.onclick = function(){
          stack = stack.slice(0, i + 1);
          selected = null;
          load();
        };
      }
      path.appendChild(c);
    });
    if(stack.length > 1){
      upWrap.innerHTML = '<button type="button" class="nas-up-btn" id="cpUp" title="返回上一级">↩</button>';
      document.getElementById('cpUp').onclick = function(){ stack.pop(); selected = null; load(); };
    }else{
      upWrap.innerHTML = '';
    }
    list.className = 'nas-list ' + (isIcon ? 'mode-icon' : 'mode-list') + ((loading || !items.length) ? ' is-empty' : '');
    var toggle = document.getElementById('cpViewToggle');
    if(toggle){
      toggle.textContent = isIcon ? '≡' : '▦';
      toggle.title = isIcon ? '切换到详细信息' : '切换到图标';
      toggle.onclick = function(){
        isIcon = !isIcon;
        if(typeof setFileViewMode === 'function') setFileViewMode(isIcon ? 'icon' : 'list');
        render();
      };
    }
    var html = '';
    (items || []).forEach(function(x){
      var sel = selected && String(selected.id) === String(x.id);
      html += '<div class="nas-row' + (sel ? ' sel' : '') + '" data-enter="' + esc(x.id) + '" data-name="' + esc(x.name) + '">'
        + '<span class="nas-ico">📁</span><span class="nas-nm">' + esc(x.name) + '</span></div>';
    });
    if(loading){
      html = '<div class="nas-empty">加载中…</div>';
    }else if(!html){
      html = '<div class="nas-empty">（此目录为空）</div>';
    }
    list.innerHTML = html;
    list.querySelectorAll('[data-enter]').forEach(function(el){
      el.onclick = function(){
        selected = {id: el.getAttribute('data-enter'), name: el.getAttribute('data-name') || ''};
        list.querySelectorAll('.nas-row.sel').forEach(function(x){ x.classList.remove('sel'); });
        el.classList.add('sel');
      };
      el.ondblclick = function(){
        var id = el.getAttribute('data-enter');
        var name = el.getAttribute('data-name') || id;
        stack.push({id: id, name: name});
        selected = null;
        load();
      };
    });
  }

  function load(){
    var c = cur();
    var cid = String(c.id || '0');
    var seq = ++loadSeq;
    if(cache[cid]){
      items = cache[cid];
      loading = false;
      render();
      return;
    }
    items = [];
    loading = true;
    render();
    trApi('GET', 'api/drive/' + encodeURIComponent(drive) + '/list?folder_id=' + encodeURIComponent(cid), undefined, {cache: 'no-store'}).then(function(res){
      if(seq !== loadSeq || String(cur().id || '0') !== cid) return;
      loading = false;
      if(!res.ok){ items = []; render(); showToast(trMsg(res), 'danger'); return; }
      items = (res.data.items || []).filter(function(x){ return x.is_dir; });
      cache[cid] = items;
      render();
    }).catch(function(e){ if(seq !== loadSeq) return; loading = false; items = []; render(); showToast(String(e), 'danger'); });
  }

  if(showLocalDir){
    var localTip = '勾选后，哈希值未命中时优先在所选本地目录查找同名文件直接上传，找不到再从来源网盘下载中转';
    bindHoverTip(document.getElementById('cpLocalDir'), localTip);
    bindHoverTip(document.getElementById('cpLocalText'), localTip);
  }

  mask.querySelector('.modal-x').onclick = close;
  document.getElementById('cpCancel').onclick = close;
  document.getElementById('cpOk').onclick = function(){
    var target = selected || cur();
    var names = stack.map(function(x){ return x.name; });
    if(selected) names.push(selected.name);
    var path = names.join('/').replace(/\/{2,}/g, '/');
    var localCb = showLocalDir ? document.getElementById('cpLocalDir') : null;
    var wantLocal = !!(localCb && localCb.checked);
    var done = function(localDir){
      if(typeof onPick === 'function') onPick(String(target.id || '0'), path, localDir || '');
      close();
    };
    if(wantLocal){
      if(typeof pickNasDir !== 'function'){ showToast('本地目录选择器不可用', 'danger'); return; }
      close();
      pickNasDir(function(lp){ done(lp); },
                 {title: '选择本地目录', okText: '选择'});
      return;
    }
    done('');
  };

  var cpl = document.getElementById('cpList');
  if(cpl){
    // 点击列表/弹窗空白处清空选中，OK 按钮回到“选择当前目录”
    var clearCloudPick = function(ev){
      if(ev.target.closest && ev.target.closest('.nas-row')) return;
      if(ev.target.closest && ev.target.closest('button')) return;
      if(ev.target.closest && ev.target.closest('.crumb,.nas-path,.nas-head,.nas-up-btn')) return;
      if(!selected) return;
      selected = null;
      cpl.querySelectorAll('.nas-row.sel').forEach(function(x){ x.classList.remove('sel'); });
    };
    cpl.addEventListener('click', clearCloudPick);
    var _cpWrap = mask.querySelector('.nas-wrap');
    if(_cpWrap) _cpWrap.addEventListener('click', clearCloudPick);
    var _cpBody = mask.querySelector('.modal-body');
    if(_cpBody) _cpBody.addEventListener('click', clearCloudPick);
    cpl.oncontextmenu = function(ev){
      if(ev.target.closest('.nas-row')) return;
      ev.preventDefault();
      var c = cur();
      trShowMenu(ev.clientX, ev.clientY, [
        {label: '新建文件夹', act: function(){
          askInput({title: '新建文件夹', label: '文件夹名称', value: '新建文件夹', okText: '创建', secondary: true}).then(function(name){
            if(!name) return;
            trApi('POST', 'api/file/' + encodeURIComponent(drive) + '/mkdir', {parent_id: c.id || '0', name: name}).then(function(res){
              if(!res.ok){ showToast(trMsg(res), 'danger'); return; }
              delete cache[String(c.id || '0')];
              showToast('已创建', 'success');
              load();
            });
          });
        }},
        {label: '刷新', act: function(){
          delete cache[String(c.id || '0')];
          load();
        }}
      ]);
    };
  }
  load();
}

/* ---------- 云端目录选择 ---------- */
function openCloudPicker(){
  TR.view = 'cloud';
  TR.cloud = {drive: TR.form.drive, stack: [{id: '0', name: '根目录'}], items: [], err: ''};
  loadCloudFolders('0');
}

function loadCloudFolders(fid){
  var c = TR.cloud;
  if(!c) return;
  trApi('GET', 'api/drive/' + encodeURIComponent(c.drive) + '/list?folder_id=' + encodeURIComponent(fid || '0')).then(function(res){
    if(!res.ok){
      c.items = []; c.err = trMsg(res); renderCloudPicker(); return;
    }
    c.items = (res.data.items || []).filter(function(x){ return x.is_dir; });
    c.err = '';
    renderCloudPicker();
  }).catch(function(e){ c.err = String(e); renderCloudPicker(); });
}

function renderCloudPicker(){
  var c = TR.cloud;
  if(!c) return;
  var box = $('transferBody');
  if(box) box.classList.remove('tr-list-mode');
  var stack = c.stack || [];
  var cur = stack[stack.length - 1] || {id: '0', name: '根目录'};
  var crumbs = stack.map(function(x, i){
    return '<button class="btn" style="padding:2px 7px;font-size:11px" data-cloud-jump="' + i + '">' + esc(x.name) + '</button>';
  }).join('<span style="color:#bbb">›</span>');
  var rows = '';
  (c.items || []).forEach(function(x){
    rows += '<div class="tr-dir-row"><span class="tr-dir-name" data-cloud-enter="' + esc(x.id) + '" data-cloud-name="' + esc(x.name) + '">📁 ' + esc(x.name) + '</span><button class="btn" data-cloud-pick="' + esc(x.id) + '" data-cloud-name="' + esc(x.name) + '">选此目录</button></div>';
  });
  if(!rows) rows = '<div class="tr-hint" style="padding:10px">（当前目录没有子文件夹）</div>';
  var html = '<div class="tr-summary"><span class="tr-summary-title">选择云端父目录</span><span class="tr-chip">' + esc(trDriveName(c.drive)) + '</span></div>'
    + '<div class="tr-path" style="flex-wrap:wrap;margin-bottom:10px">'
    + '<button class="btn" data-cloud-root="1" style="padding:3px 8px;font-size:11px">根目录</button>'
    + (stack.length > 1 ? '<button class="btn" data-cloud-up="1" style="padding:3px 8px;font-size:11px">上一级</button>' : '')
    + '<span style="font-size:11.5px;color:#999">' + crumbs + '</span>'
    + '<button class="btn primary" style="margin-left:auto" data-cloud-pick="' + esc(cur.id) + '" data-cloud-name="' + esc(cur.name) + '">选此目录</button>'
    + '<button class="btn" id="trCloudMkdir">新建文件夹</button>'
    + '</div>'
    + (c.err ? '<div class="tr-err-banner">' + esc(zhText(c.err)) + '</div>' : '')
    + '<div class="tr-dir-list" style="max-height:52vh">' + rows + '</div>';
  box.innerHTML = html;
  trSetFoot('<button class="btn" id="trCloudBack">返回表单</button><button class="btn" id="trCloudRefresh">刷新</button>');
  $('trCloudBack').onclick = function(){ TR.view = 'form'; renderTaskForm(); };
  $('trCloudRefresh').onclick = function(){ loadCloudFolders(cur.id || '0'); };
  $('trCloudMkdir').onclick = function(){
    askInput({title: '新建文件夹', label: '文件夹名称', value: '新建文件夹', okText: '创建'}).then(function(name){
      if(!name) return;
      trApi('POST', 'api/file/' + encodeURIComponent(c.drive) + '/mkdir', {parent_id: cur.id || '0', name: name}).then(function(res){
        if(!res.ok){ showToast('创建失败：' + trMsg(res), 'danger'); return; }
        showToast('已创建', 'success');
        loadCloudFolders(cur.id || '0');
      });
    });
  };
  box.querySelectorAll('[data-cloud-enter]').forEach(function(el){
    el.onclick = function(){
      var id = el.getAttribute('data-cloud-enter');
      var name = el.getAttribute('data-cloud-name') || id;
      c.stack = (c.stack || []).concat([{id: id, name: name}]);
      loadCloudFolders(id);
    };
  });
  box.querySelectorAll('[data-cloud-pick]').forEach(function(el){
    el.onclick = function(){
      var id = el.getAttribute('data-cloud-pick') || '0';
      var name = el.getAttribute('data-cloud-name') || '根目录';
      var names = (c.stack || []).map(function(x){ return x.name; });
      if(names[names.length - 1] !== name) names.push(name);
      TR.form.cloud_parent_id = id;
      TR.form.cloud_parent_path = names.join('/').replace(/^根目录\/?/, '') || '根目录';
      TR.view = 'form';
      renderTaskForm();
      showToast('已选择云端目录', 'success');
    };
  });
  var root = box.querySelector('[data-cloud-root]');
  if(root) root.onclick = function(){ c.stack = [{id: '0', name: '根目录'}]; loadCloudFolders('0'); };
  var up = box.querySelector('[data-cloud-up]');
  if(up) up.onclick = function(){
    var st = c.stack || [];
    if(st.length <= 1) return;
    st.pop(); c.stack = st; loadCloudFolders(st[st.length - 1].id || '0');
  };
  box.querySelectorAll('[data-cloud-jump]').forEach(function(el){
    el.onclick = function(){
      var i = Number(el.getAttribute('data-cloud-jump'));
      c.stack = (c.stack || []).slice(0, i + 1);
      loadCloudFolders(c.stack[c.stack.length - 1].id || '0');
    };
  });
}

/* ---------- 媒体库 ---------- */
function loadMediaLibraries(cb){
  trApi('GET', 'api/transfer/media/libraries').then(function(res){
    if(!res.ok){
      TR.libraries = TR.libraries || [];
      TR.librariesErr = zhText(trMsg(res));
    } else {
      TR.libraries = res.data.libraries || [];
      TR.mediaConfigured = res.data.configured !== false;
      TR.librariesErr = '';
    }
    if(cb) cb();
  }).catch(function(e){
    TR.libraries = TR.libraries || [];
    TR.librariesErr = zhText(String(e));
    if(cb) cb();
  });
}

/* ---------- 任务详情 / 日志 ---------- */
function openTaskDetail(taskId, kind){
  trStopDetailTimers();
  TR.view = 'detail';
  TR.detail = {taskId: taskId, kind: (kind === 'movie') ? 'movie' : 'series',
               runId: null, afterId: 0, logs: [], runs: [], task: null,
               bodyScroll: 0, runScroll: 0, logScroll: 0, logAtBottom: true};
  _detailToken++;
  _logToken++;
  var _tb = $('transferBody');
  if(_tb) _tb.innerHTML = '<div class="tr-log-empty" style="padding:24px">加载中…</div>';
  loadTaskDetail(true);
  // 运行记录与日志都按 100ms 轮询，和刮削中心一致
  TR.detailTimer = setInterval(function(){
    var m = $('transferModal');
    if(!m || !m.classList.contains('active') || TR.view !== 'detail'){ trStopDetailTimers(); return; }
    loadTaskDetail(false);
  }, 100);
  TR.logTimer = setInterval(function(){
    var m = $('transferModal');
    if(!m || !m.classList.contains('active') || TR.view !== 'detail'){ trStopDetailTimers(); return; }
    var d = TR.detail;
    if(!d || !d.runId) return;
    var rs = (d.runs || []).filter(function(x){ return x.id === d.runId; })[0];
    if(!rs) return;
    if(rs.status === 'running' || rs.status === 'downloading'){
      d._lastRunStatus = rs.status;
      loadRunLogs(false);
    } else if(d._lastRunStatus && d._lastRunStatus !== rs.status){
      // 运行刚结束：补拉一次，确保最后几条日志不丢
      d._lastRunStatus = rs.status;
      loadRunLogs(false);
    }
  }, 100);
}

var _detailToken = 0;
var _logToken = 0;

function loadTaskDetail(initial){
  var d = TR.detail;
  if(!d) return;
  // 100ms 轮询：上一次还没回来就跳过这一拍，避免请求堆积
  if(d.busy) return;
  d.busy = true;
  var token = ++_detailToken;
  var taskId = d.taskId;
  var base = (d.kind === 'movie') ? 'api/movie-tasks/tasks/' : 'api/transfer/tasks/';
  Promise.all([
    trApi('GET', base + taskId),
    trApi('GET', base + taskId + '/runs?limit=200&brief=5')
  ]).then(function(arr){
    d.busy = false;
    if(token !== _detailToken || TR.detail !== d || d.taskId !== taskId) return;
    var tr = arr[0], rr = arr[1];
    var bodyEl = $('transferBody'), logEl = $('trLogPanel');
    var runEl = bodyEl ? bodyEl.querySelector('.tr-run-list') : null;
    if(!initial && bodyEl) d.bodyScroll = bodyEl.scrollTop;
    if(!initial && runEl) d.runScroll = runEl.scrollTop;
    if(!initial && logEl){
      d.logScroll = logEl.scrollTop;
      d.logAtBottom = (logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 24);
    }
    if(tr.ok) d.task = tr.data;
    if(rr.ok) d.runs = rr.data.runs || [];
    if(!d.runId || !d.runs.some(function(x){ return x.id === d.runId; })){
      d.runId = d.runs.length ? d.runs[0].id : null;
      d.afterId = 0;
      d.logs = [];
      d.logAtBottom = true;
      d.logScroll = 0;
    }
    // 数据没变就不重绘，避免 100ms 一次把 DOM 重建
    var sig = JSON.stringify([d.task, d.runs, d.runId]);
    if(initial || sig !== d._sig){
      d._sig = sig;
      renderTaskDetail();
      var nb = $('transferBody');
      if(nb && d.bodyScroll != null) nb.scrollTop = d.bodyScroll;
      var nr = nb ? nb.querySelector('.tr-run-list') : null;
      if(nr && d.runScroll != null) nr.scrollTop = d.runScroll;
      var nl = $('trLogPanel');
      if(nl){
        if(d.logAtBottom) nl.scrollTop = nl.scrollHeight;
        else nl.scrollTop = d.logScroll || 0;
      }
    }
    if(d.runId) loadRunLogs(initial);
  }).catch(function(e){
    d.busy = false;
    showToast('读取详情失败：' + e, 'danger');
  });
}

function trRunStatus(s){
  return {running: '运行中', downloading: '下载中', done: '成功', failed: '失败', stopped: '已停止', skipped: '已跳过'}[s] || s || '—';
}

function trScrapeWinText(w){
  if(!w || !w.length) return '';
  var a = w[0], b = w[w.length - 1];
  return 'S' + String(a.season || 0).padStart(2, '0') + 'E' + String(a.episode || 0).padStart(2, '0')
    + ' ~ S' + String(b.season || 0).padStart(2, '0') + 'E' + String(b.episode || 0).padStart(2, '0');
}

function trScrapeResultHtml(r){
  if(!r) return '';
  var raw = r.scrape_json;
  var d = null;
  if(raw && typeof raw === 'object') d = raw;
  else if(raw){
    try{ d = JSON.parse(raw); }catch(e){ d = null; }
  }
  if(!d && !r.scrape_status) return '';
  var rows = [];
  if(d){
    rows.push(d);
    (d.sites || []).forEach(function(x){ rows.push(x); });
  }
  var parts = [];
  rows.forEach(function(x){
    if(!x || typeof x !== 'object' || (!x.site && !x.scanned)) return;
    var win = trScrapeWinText(x.window || []);
    var line = '<div class="tr-scrape-result-row"><b>' + esc(x.site || '刮削') + '</b>'
      + '<span>扫描 ' + esc(String(x.scanned || 0)) + ' 个</span>'
      + (win ? '<span>' + (x.trace === false ? '本次 ' : '更新 ') + esc(win) + '</span>' : '')
      + '<span>改名 ' + esc(String((x.renamed || []).length)) + '</span>'
      + '<span>写文件 ' + esc(String(x.files || 0)) + '</span>'
      + ((x.failed || []).length ? '<span class="bad">失败 ' + esc(String((x.failed || []).length)) + '</span>' : '')
      + '</div>';
    if((x.renamed || []).length){
      line += '<div class="tr-scrape-result-list">' + x.renamed.map(function(y){
        return '<div>' + esc(y.old || '') + ' → ' + esc(y.new || '') + '</div>';
      }).join('') + '</div>';
    }
    if((x.failed || []).length){
      line += '<div class="tr-scrape-result-list bad">' + x.failed.map(function(y){
        return '<div>' + esc(y.name || '') + '：' + esc(zhText(y.error || '')) + '</div>';
      }).join('') + '</div>';
    }
    parts.push(line);
  });
  if(r.scrape_status === 'failed' || r.scrape_error){
    parts.unshift('<div class="tr-scrape-result-row bad"><b>刮削失败</b><span>' + esc(zhText(r.scrape_error || '')) + '</span></div>');
  }
  if(!parts.length) return '';
  return '<div class="tr-scrape-result"><div class="tr-scrape-result-title">刮削结果</div>' + parts.join('') + '</div>';
}

function trDlItemsFiltered(items){
  return (items || []).filter(function(x){
    return x && x.status !== 'done' && x.status !== 'failed';
  }).slice(0, 20);
}

function trDlItemParts(x){
  var pct = x.size > 0
    ? Math.min(100, Math.round((x.downloaded || 0) * 100 / x.size))
    : Math.round(x.progress || 0);
  var sp = '';
  if((x.speed || 0) > 0) sp = fmtSize(x.speed) + '/s';
  else if(x.status === 'pending' || x.status === 'queueing') sp = '排队中';
  else sp = '0 B/s';
  var sizeTxt = '';
  if((x.size || 0) > 0){
    var got = Math.max(0, Math.min(Number(x.downloaded || 0), Number(x.size)));
    sizeTxt = fmtSize(got) + ' / ' + fmtSize(x.size);
  }
  return {size: sizeTxt, speed: sp, pct: pct + '%'};
}

function trDlListHtml(items){
  var list = trDlItemsFiltered(items);
  if(!list.length) return '';
  return '<div class="tr-dl-list">' + list.map(function(x){
    var p = trDlItemParts(x);
    return '<div class="tr-dl-item' + (x.status === 'running' ? ' running' : '') + '" data-dl-id="' + esc(String(x.id == null ? '' : x.id)) + '">'
      + '<span class="tr-dl-name" title="' + esc(x.name) + '">' + esc(x.name) + '</span>'
      + '<span class="tr-dl-size" title="已完成 / 总大小">' + esc(p.size) + '</span>'
      + '<span class="tr-dl-speed">' + esc(p.speed) + '</span>'
      + '<span class="tr-dl-pct">' + esc(p.pct) + '</span></div>';
  }).join('') + '</div>';
}

/* 只更新已渲染下载项的进度/速度/大小文本，不重建节点，避免打断左侧列表滚动 */
function trUpdateDlList(root, items){
  var list = trDlItemsFiltered(items);
  var box = root ? root.querySelector('.tr-dl-list') : null;
  if(!list.length) return !box;
  if(!box) return false;
  var nodes = box.querySelectorAll('.tr-dl-item');
  if(nodes.length !== list.length) return false;
  for(var i = 0; i < list.length; i++){
    var x = list[i], el = nodes[i];
    if(!el || el.getAttribute('data-dl-id') !== String(x.id == null ? '' : x.id)) return false;
    var p = trDlItemParts(x);
    var running = x.status === 'running';
    if(el.classList.contains('running') !== running) el.classList.toggle('running', running);
    var sz = el.querySelector('.tr-dl-size');
    var sp = el.querySelector('.tr-dl-speed');
    var pc = el.querySelector('.tr-dl-pct');
    if(sz) sz.textContent = p.size;
    if(sp) sp.textContent = p.speed;
    if(pc) pc.textContent = p.pct;
  }
  return true;
}

function trMergeRunHtml(r){
  if(!r || !r.merge_status) return '';
  var map = {waiting:'等待副任务', merging:'合并中', skipped:'已跳过',
             merged:'已完成', failed:'失败', stopped:'已停止',
             submitted:'已提交主任务'};
  var txt = map[r.merge_status] || r.merge_status;
  var extra = r.merge_skip || r.merge_error || '';
  var color = (r.merge_status === 'failed') ? '#cf1322'
    : (r.merge_status === 'skipped' ? '#d46b08' : '');
  return '<div class="tr-run-sum"' + (color ? ' style="color:' + color + '"' : '')
    + '>音轨合并：' + esc(txt) + (extra ? ' · ' + esc(zhText(extra)) : '') + '</div>';
}

function trRunListHtml(d){
  var t = d.task || {};
  var runs = d.runs || [];
  if(!runs.length) return '<div class="tr-log-empty">暂无运行记录</div>';
  var html = '';
  runs.forEach(function(r){
    var dur = r.finished_at ? Math.max(0, Math.round(r.finished_at - r.started_at)) + 's' : '';
    html += '<div class="tr-run-row' + (r.id === d.runId ? ' active' : '') + '" data-run-id="' + r.id + '">'
      + '<div class="tr-run-top"><span>' + esc(trTime(r.started_at)) + '</span>' + (r.id === d.runId ? '<span class="tr-badge ' + (r.status === 'done' ? 'idle' : r.status === 'failed' ? 'exp' : r.status === 'downloading' ? 'dl' : 'run') + '">' + esc(trRunStatus(r.status)) + '</span>' : '') + '</div>'
      + '<div class="tr-run-sum">触发：' + esc(r.trigger || 'manual') + ' · 命中 ' + (r.matched || 0) + ' · 转存 ' + (r.saved || 0) + ' · 跳过 ' + (r.skipped || 0) + ' · 下载 ' + (r.downloaded || 0) + (dur ? ' · ' + dur : '') + '</div>'
      + (r.id === d.runId && r.status === 'downloading' && t.progress ? trDlListHtml(t.progress.items) : '')
      + (r.id === d.runId ? trScrapeResultHtml(r) : '')
      + (r.id === d.runId ? trMergeRunHtml(r) : '')
      + (r.media_status ? '<div class="tr-run-sum">媒体库：' + esc(r.media_status === 'done' ? '刷新完成' : r.media_status === 'failed' ? '刷新失败' : r.media_status) + (r.media_error ? ' · ' + esc(zhText(r.media_error)) : '') + '</div>' : '')
      + (r.error ? '<div class="tr-run-err">' + esc(zhText(r.error)) + '</div>' : '') + '</div>';
  });
  return html;
}

/* 左侧列表结构签名：不包含下载进度/速度等实时数值，只有结构变化才重建列表 */
function trRunListStructSig(d){
  var runs = (d.runs || []).map(function(r){
    var cur = (r.id === d.runId);
    return [r.id, r.status, r.trigger, r.started_at, r.finished_at,
      r.matched, r.saved, r.skipped, r.downloaded,
      r.media_status || '', r.media_error || '', r.error || '',
      cur ? (r.scrape_json == null ? '' : r.scrape_json) : '',
      cur ? (r.scrape_status || '') : '', cur ? (r.scrape_error || '') : '',
      cur ? (r.merge_status || '') : '', cur ? (r.merge_skip || '') : '', cur ? (r.merge_error || '') : ''];
  });
  var t = d.task || {};
  var dl = [];
  if(t.progress && t.progress.items){
    dl = trDlItemsFiltered(t.progress.items).map(function(x){
      return [x.id, x.name || '', Number(x.size || 0)];
    });
  }
  return JSON.stringify([d.kind, d.runId, runs, dl]);
}

function renderTaskDetail(){
  var d = TR.detail;
  if(!d) return;
  var t = d.task || {};
  var box = $('transferBody');
  if(!box) return;
  box.classList.remove('tr-list-mode');

  // 骨架只建一次：保留 .tr-run-list 和日志面板节点，避免 100ms 轮询重建 DOM 打断左侧滚动
  var headEl = box.querySelector('#trDetailHead');
  var runListEl = box.querySelector('#trRunList');
  var logPanel = box.querySelector('#trLogPanel');
  if(!headEl || !runListEl || !logPanel){
    box.innerHTML = '<div class="tr-detail-head" id="trDetailHead"></div>'
      + '<div class="tr-detail-grid"><div class="tr-run-list" id="trRunList"></div>'
      + '<div class="tr-log-panel" id="trLogPanel"></div></div>';
    headEl = box.querySelector('#trDetailHead');
    runListEl = box.querySelector('#trRunList');
    logPanel = box.querySelector('#trLogPanel');
  }

  var headHtml = '<div style="min-width:0">'
    + '<div class="tr-detail-title">' + esc(t.name || ('任务 #' + d.taskId)) + '</div>'
    + '<div class="tr-detail-meta">' + esc(trDriveName(t.drive)) + ((d.kind === 'movie') ? ' · 电影任务' : (' · 来源 ' + esc(t.source_folder_path || t.source_folder_name || '根目录') + (t.recursive ? '（递归）' : ''))) + (t.unzip_enabled ? ' · 自动解压 ZIP' : '') + '<br>云端：' + esc(trCloudPath(t)) + '<br>本地：' + esc(trLocalPath(t)) + (t.media_library_name ? '<br>媒体库：' + esc(t.media_library_name) : '') + (t.merge_enabled ? '<br>音轨合并：' + (t.merge_role === 'sub' ? '副音轨 · 配对主任务 #' + esc(String(t.merge_pair_task_id || '')) : '主画面主音轨 · 临时文件写入最终目录隐藏子目录，完成后自动删除') : '') + '</div>'
    + '</div><div class="tr-detail-actions">' + (d.kind === 'movie' ? trMovieStatusBadge(t) : trStatusBadge(t))
    + (t.last_error ? '<span class="tr-badge exp" title="' + esc(t.last_error) + '">' + esc(zhText(t.last_error || '').slice(0, 40)) + '</span>' : '')
    + '</div>';
  if(d._headHtml !== headHtml){
    d._headHtml = headHtml;
    headEl.innerHTML = headHtml;
  }

  // 左侧运行记录：实时进度/速度只原地更新文本；结构变化才重建并恢复滚动位置
  var listSig = trRunListStructSig(d);
  if(d._listSig !== listSig || !runListEl.firstChild){
    d._listSig = listSig;
    runListEl.innerHTML = trRunListHtml(d);
    if(d.runScroll != null) runListEl.scrollTop = d.runScroll;
  } else {
    var curRun = (d.runs || []).filter(function(x){ return x.id === d.runId; })[0];
    if(curRun && curRun.status === 'downloading' && t.progress){
      if(!trUpdateDlList(runListEl, t.progress.items)){
        runListEl.innerHTML = trRunListHtml(d);
        if(d.runScroll != null) runListEl.scrollTop = d.runScroll;
      }
    }
  }

  // 日志面板：同一个 run 保留原节点与内容，避免滚动位置和已选中的文字被清掉
  var runKey = String(d.runId || '');
  if(logPanel.getAttribute('data-run') !== runKey || !logPanel.firstChild){
    logPanel.setAttribute('data-run', runKey);
    logPanel.innerHTML = '';
    renderLogPanel();
  }

  var _selRun = (d.runs || []).filter(function(x){ return x.id === d.runId; })[0];
  if(_selRun && _selRun.media_status === 'failed' && d._mediaToastRun !== _selRun.id){
    d._mediaToastRun = _selRun.id;
    showToast('飞牛媒体库刷新失败：' + zhText(_selRun.media_error || ''), 'warning', 6000);
  }
  // 100ms 重绘时底部按钮不重建，避免刚按下就被替换导致点不动
  if(!d._footReady){
    trSetFoot('<button class="btn" id="trDetailBack">返回列表</button>'
      + (d.kind === 'movie' ? '' : '<button class="btn danger" id="trDetailClear">清空该任务历史</button>')
      + '<button class="btn" id="trDetailRefresh">刷新</button>');
    $('trDetailBack').onclick = function(){ trStopDetailTimers(); TR.view = 'list'; loadTransferTasks(); };
    $('trDetailRefresh').onclick = function(){
      d.logs = []; d.afterId = 0;
      d.busy = false; d.logBusy = false; _detailToken++; _logToken++;
      loadTaskDetail(true);
    };
    if($('trDetailClear')) $('trDetailClear').onclick = function(){
      confirmAction('确定清空这个任务的全部运行历史和日志吗？<br><span style="color:#999">会同时删除未完成的下载记录和半成品文件；不会删除任务本身、云端文件和已下载完成的文件。</span>',
        {okText: '清空', okCls: 'danger'}).then(function(yes){
        if(!yes) return;
        trApi('POST', 'api/transfer/history/clear', {task_id: d.taskId}).then(function(res){
          if(!res.ok){ showToast(trMsg(res), 'danger'); return; }
          showToast('已清空', 'success');
          d.runs = []; d.runId = null; d.logs = []; d.afterId = 0;
          d.busy = false; d.logBusy = false; _detailToken++; _logToken++;
          loadTaskDetail(true);
        });
      });
    };
    d._footReady = true;
  }
  // 用事件委托绑定运行记录行，列表节点复用也不影响点击
  box.onclick = function(ev){
    var el = ev.target && ev.target.closest ? ev.target.closest('[data-run-id]') : null;
    if(!el) return;
    var rid = Number(el.getAttribute('data-run-id'));
    if(!rid || rid === d.runId) return;
    d.runId = rid;
    d.logs = []; d.afterId = 0;
    d.runScroll = 0;
    d.logAtBottom = true; d.logScroll = 0;
    d.logBusy = false; _logToken++;
    renderTaskDetail();
    loadRunLogs(true);
  };
}

function renderLogPanel(){
  var d = TR.detail;
  var panel = $('trLogPanel');
  if(!panel || !d) return;
  panel.setAttribute('data-run', String(d.runId || ''));
  if(!d.logs.length){
    panel.innerHTML = '<div class="tr-log-empty">' + (d.runId ? '暂无日志' : '还没有运行记录') + '</div>';
    return;
  }
  panel.innerHTML = '';
  appendLogs(d.logs, true);
}

function loadRunLogs(reset){
  var d = TR.detail;
  if(!d || !d.runId) return;
  // 100ms 轮询：上一次请求没回来就跳过这一拍
  if(d.logBusy) return;
  d.logBusy = true;
  var token = ++_logToken;
  var runId = d.runId;
  var after = reset ? 0 : (d.afterId || 0);
  var logBase = (d.kind === 'movie') ? 'api/movie-tasks/runs/' : 'api/transfer/runs/';
  trApi('GET', logBase + runId + '/logs?after_id=' + after + '&limit=5000').then(function(res){
    d.logBusy = false;
    // 切换任务/运行后旧请求直接丢弃，避免日志串台
    if(token !== _logToken || TR.detail !== d || d.runId !== runId) return;
    if(!res.ok) return;
    var logs = res.data.logs || [];
    if(reset){ d.logs = []; d.afterId = 0; }
    if(!logs.length){
      if(reset && d.logs.length === 0) renderLogPanel();
      return;
    }
    var seen = {};
    (d.logs || []).forEach(function(x){ if(x && x.id) seen[x.id] = 1; });
    logs.forEach(function(x){
      if(!x || !x.id || seen[x.id]) return;
      seen[x.id] = 1;
      d.logs.push(x);
      d.afterId = Math.max(d.afterId, x.id || 0);
    });
    appendLogs(logs, reset);
  }).catch(function(){ d.logBusy = false; });
}

function appendLogs(logs, reset){
  var panel = $('trLogPanel');
  if(!panel) return;
  var d = TR.detail || {};
  var nearBottom = panel.scrollTop + panel.clientHeight >= panel.scrollHeight - 24;
  if(reset && d.logAtBottom === false) nearBottom = false;
  if(reset) panel.innerHTML = '';
  else if(panel.querySelector('.tr-log-empty')) panel.innerHTML = '';
  logs.forEach(function(x){
    var line = document.createElement('div');
    line.className = 'tr-log-line' + (x.level === 'warn' ? ' warn' : x.level === 'error' ? ' error' : '');
    var t = document.createElement('span'); t.className = 'tr-log-t'; t.textContent = fmtTime(Number(x.ts || 0) * 1000).replace(/^\d{4}-/, '');
    var s = document.createElement('span'); s.className = 'tr-log-step'; s.textContent = x.step || '';
    var m = document.createElement('span'); m.className = 'tr-log-msg'; m.textContent = zhText(x.message) || '';
    line.appendChild(t); line.appendChild(s); line.appendChild(m);
    panel.appendChild(line);
  });
  if(nearBottom) panel.scrollTop = panel.scrollHeight;
  else if(reset && d.logScroll != null) panel.scrollTop = d.logScroll;
}

/* ---------- 设置 ---------- */
function openSettings(){
  if(TR.form && $('trName')) collectForm();
  TR.settingsFromForm = !!(TR.form && $('trName'));
  TR.view = 'settings';
  trApi('GET', 'api/transfer/settings').then(function(res){
    if(!res.ok){ showToast('读取设置失败：' + trMsg(res), 'danger'); return; }
    TR.settings = res.data;
    renderSettings();
    loadMediaLibraries(function(){ if(TR.view === 'settings') renderSettings(); });
  });
}

function renderSettings(){
  var s = TR.settings || {};
  var m = s.media || {};
  var libs = TR.libraries || [];
  var libHtml = '';
  if(TR.librariesErr){
    libHtml = '<div class="tr-err-banner" style="margin-top:8px">' + esc(TR.librariesErr) + '</div>';
  } else if(!libs.length){
    libHtml = '<div class="tr-hint" style="margin-top:8px">暂无媒体库；请先登录飞牛影视。</div>';
  } else {
    libHtml = '<div class="tr-lib-list">' + libs.map(function(x){
      return '<div class="tr-lib"><b>' + esc(x.name) + '</b>' + (x.category ? '<span>' + esc(x.category) + '</span>' : '') + '<span>' + esc((x.dir_list || []).join('、')) + '</span></div>';
    }).join('') + '</div>';
  }
  var html = '<div class="tr-summary"><span class="tr-summary-title">任务中心设置</span><span class="tr-chip">定时在每条任务里单独设置</span></div>'
    + '<div class="tr-settings">'
    + '<div class="tr-sec"><div class="tr-sec-title">飞牛影视登录 <span>用于下载完成后刷新媒体库</span></div>'
    + '<div class="tr-grid">'
    + '<div class="tr-field" style="grid-column:span 2"><label>媒体服务器地址</label><input id="trMediaUrl" class="tr-input" value="' + esc(m.base_url || '') + '" placeholder="http://192.168.1.2:5666"></div>'
    + '<div class="tr-field"><label>用户名</label><input id="trMediaUser" class="tr-input" value="' + esc(m.username || '') + '"></div>'
    + '<div class="tr-field"><label>密码</label><input id="trMediaPass" class="tr-input" type="password" value="' + esc(m.password || '') + '" placeholder="已保存则显示 ******"></div>'
    + '</div>'
    + '<div style="display:flex;gap:8px;margin-top:10px"><button class="btn primary" id="trMediaTest">登录</button><button class="btn" id="trMediaReload">刷新媒体库</button></div>'
    + '<div class="tr-settings-note" style="margin-top:8px">只需填写地址、用户名和密码；登录时会自动获取签名参数，获取失败自动使用内置默认值。</div>'
    + libHtml + '</div>'
    + '</div>';
  var box = $('transferBody');
  if(box){ box.classList.remove('tr-list-mode'); box.innerHTML = html; }
  trSetFoot('<button class="btn" id="trSetBack">返回任务</button><button class="btn primary" id="trSetSave">保存设置</button>');
  $('trSetBack').onclick = function(){
    if(TR.settingsFromForm && TR.form){ TR.view = 'form'; renderTaskForm(); }
    else { TR.view = 'list'; loadTransferTasks(); }
  };
  $('trSetSave').onclick = saveSettings;
  $('trMediaTest').onclick = testMediaLogin;
  $('trMediaReload').onclick = function(){ loadMediaLibraries(function(){ if(TR.view === 'settings') renderSettings(); }); };
}

function mediaPatchFromForm(){
  return {
    base_url: trVal('trMediaUrl'),
    username: trVal('trMediaUser'),
    password: ($('trMediaPass') ? $('trMediaPass').value : ''),
  };
}

function saveSettings(){
  var body = {media: mediaPatchFromForm()};
  trApi('PUT', 'api/transfer/settings', body).then(function(res){
    if(!res.ok){ showToast(trMsg(res), 'danger'); return; }
    TR.settings = res.data;
    showToast('设置已保存', 'success');
    loadMediaLibraries(function(){ if(TR.view === 'settings') renderSettings(); });
  });
}

function testMediaLogin(){
  showToast('登录中…', 'success', 1200);
  trApi('POST', 'api/transfer/media/test', mediaPatchFromForm()).then(function(res){
    if(!res.ok){ showToast('登录失败：' + trMsg(res), 'danger'); return; }
    TR.libraries = res.data.libraries || [];
    TR.librariesErr = '';
    TR.mediaConfigured = true;
    showToast('登录成功，已读取 ' + TR.libraries.length + ' 个媒体库', 'success');
    renderSettings();
  });
}

/* ---------- 初始化 ---------- */
(function(){
  function boot(){
    var m = $('transferModal');
    if(m){
      var x = m.querySelector('.modal-x');
      if(x) x.onclick = function(ev){ ev.stopPropagation(); closeTransferCenter(); };
      trBindDrag();
    }
  }
  if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
