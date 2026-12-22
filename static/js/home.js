/* 首页：方块渲染 + 30 秒刷新（页面不可见时暂停） */
/* 注意：字符串里绝不要写入连续三个星号的脱敏字面量，否则会被工具层替换 */
var _timer = null;
var HOME_MODAL_SEQ = 0;   // 账号设置弹窗序号：迟到响应不能写入后开的账号

function driveDisplayName(d){
  if(d === 'quark') return '夸克网盘';
  if(d === 'pan123') return '123网盘';
  if(d === '115') return '115网盘';
  if(d === 'guangya') return '光鸭云盘';
  if(d === 'cloud189') return '天翼云盘';
  if(d === 'baidu') return '百度网盘';
  if(d === 'alipan') return '阿里云盘';
  return d || '';
}

function blockIcon(b){
  // 官方 app 图标（本地静态资源，不依赖外链）
  // 多账号后 id 是账号 id，图标按网盘类型取
  var t = b.drive_type || (b.type !== 'drive' ? b.type : b.id);
  if(t === 'quark'){
    return '<img class="block-logo" src="static/img/quark.png?v=1" alt="夸克网盘" draggable="false">';
  }
  if(t === 'pan123'){
    return '<img class="block-logo" src="static/img/pan123.png?v=1" alt="123网盘" draggable="false">';
  }
  if(t === '115'){
    return '<img class="block-logo" src="static/img/115.png?v=1" alt="115网盘" draggable="false">';
  }
  if(t === 'guangya'){
    return '<img class="block-logo" src="static/img/guangya.svg?v=1" alt="光鸭云盘" draggable="false">';
  }
  if(t === 'baidu'){
    return '<img class="block-logo" src="static/img/baidu.png?v=1" alt="百度网盘" draggable="false">';
  }
  if(t === 'cloud189'){
    return '<img class="block-logo" src="static/img/cloud189.svg?v=1" alt="天翼云盘" draggable="false">';
  }
  if(t === 'alipan'){
    return '<img class="block-logo" src="static/img/alipan.png?v=1" alt="阿里云盘" draggable="false">';
  }
  if(t === 'search') return '<span class="block-emoji">🔍</span>';
  if(b.type === 'feature') return '🔁';
  return '📦';
}

function vipBadgeHtml(vip, cls, short, type){
  if(!vip || !vip.label || vip.label === '非会员') return '';
  var none = false;
  var shortMap = {'超级会员': 'SVIP', 'VIP会员': 'VIP', '会员': 'VIP',
                  '小会员': '迷你VIP', '非会员': '普通'};
  var label = short ? (shortMap[vip.label] || vip.label) : vip.label;
  var tier = /超级|SVIP|铂金/i.test(vip.label) ? 'svip' : 'vip';
  var tcls = type ? (' vip-' + type) : '';
  var title = ' title="' + esc(vip.label) + (vip.expire ? '，到期：' + vip.expire : '') + '"';
  return '<span class="' + (cls || 'block-vip') + ' ' + tier + tcls + '"' + title + '>'
    + esc(label) + '</span>';
}

var DRIVE_KEYS = ['quark', 'pan123', 'guangya', '115', 'baidu', 'cloud189', 'alipan'];
var DRIVE_NAMES = {quark:'夸克网盘', pan123:'123 网盘', '115':'115 网盘', guangya:'光鸭云盘', baidu:'百度网盘', cloud189:'天翼云盘', alipan:'阿里云盘'};
var HOME_HIDDEN_DRIVES = [];
var HOME_ORDER = [];
var HOME_LAST_BLOCKS = [];
var ACCOUNT_ORDER = [];

function loadHiddenDrives(){
  return fetch('api/home/hidden_blocks')
    .then(function(r){ return r.json(); })
    .then(function(d){
      HOME_HIDDEN_DRIVES = (d && Array.isArray(d.hidden)) ? d.hidden : [];
      return HOME_HIDDEN_DRIVES;
    })
    .catch(function(){ HOME_HIDDEN_DRIVES = []; return []; });
}

function loadBlockOrder(){
  return fetch('api/home/block_order')
    .then(function(r){ return r.json(); })
    .then(function(d){
      HOME_ORDER = (d && Array.isArray(d.order)) ? d.order.map(String) : [];
      return HOME_ORDER;
    })
    .catch(function(){ HOME_ORDER = []; return []; });
}

/* 主页「+」卡片：添加网盘（第二步接入添加弹窗，暂用右上角设置兜底） */
function openAddDrive(){
  if(typeof window.openAddDrivePicker === 'function') window.openAddDrivePicker();
  else openHomeCards();
}

function openHomeCards(){
  var m = $('homeCardsModal');
  var body = $('homeCardsBody');
  if(!m || !body) return;
  body.innerHTML = '<div class="hc-tip">加载中…</div>';
  m.classList.add('active');
  if(typeof bindFloatFocus === 'function') bindFloatFocus(m);
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
  var tmdbBtn = $('tmdbAccountBtn');
  if(tmdbBtn) tmdbBtn.onclick = function(){ openTmdbModal(); };
  var save = $('homeCardsSave');
  if(save) save.onclick = function(){ saveHomeHidden(save); };
  Promise.all([fetchAccounts(), loadHiddenDrives(), loadAccountOrder()])
    .then(function(res){ renderHomeCardsBody(sortAccounts(res[0] || [])); })
    .catch(function(e){
      body.innerHTML = '<div class="hc-tip">账号加载失败：' + esc(e && e.message || e) + '</div>';
    });
}

function loadAccountOrder(){
  return fetch('api/home/account_order')
    .then(function(r){ return r.json(); })
    .then(function(d){
      ACCOUNT_ORDER = (d && Array.isArray(d.order)) ? d.order.map(String) : [];
      return ACCOUNT_ORDER;
    })
    .catch(function(){ ACCOUNT_ORDER = []; return []; });
}

function sortAccounts(accounts){
  var pos = {};
  ACCOUNT_ORDER.forEach(function(id, i){ pos[id] = i; });
  return (accounts || []).slice().sort(function(a, b){
    var pa = pos.hasOwnProperty(a.id) ? pos[a.id] : 9999;
    var pb = pos.hasOwnProperty(b.id) ? pos[b.id] : 9999;
    return pa - pb;
  });
}

function fetchAccounts(){
  return fetch('api/accounts', {cache: 'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(d){ return (d && d.accounts) || []; });
}

function saveHomeHidden(save){
  if(save) save.disabled = true;
  fetch('api/home/hidden_blocks', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({hidden: HOME_HIDDEN_DRIVES})})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      if(save) save.disabled = false;
      if(!res.ok){ showToast('保存失败', 'danger'); return; }
      var m = $('homeCardsModal');
      if(m) m.classList.remove('active');
      loadHiddenDrives().then(function(){ loadSummary(); });
    })
    .catch(function(e){ if(save) save.disabled = false; showToast('保存失败：' + e, 'danger'); });
}

function renderHomeCardsBody(accounts){
  var body = $('homeCardsBody');
  if(!body) return;
  var html = '<div class="acc-sec-title">网盘账号</div><div class="acc-grid">';
  accounts.forEach(function(a){
    var ok = !!(a.status && a.status.ok);
    // 未登录/登录失败：主页不显示，勾选框灰显且不可改
    var on = ok && HOME_HIDDEN_DRIVES.indexOf(a.id) < 0;
    html += '<div class="acc-card" data-aid="' + esc(a.id) + '">'
      + '<div class="acc-card-top">'
      + '<img class="acc-card-ico" src="' + driveIconUrl(a.type) + '" alt="">'
      + '<div class="acc-card-title">'
      + '<div class="acc-card-name"><span class="acc-type">' + esc(driveDisplayName(a.type))
      + '</span>' + vipBadgeHtml(a.vip, 'acc-vip', true, a.type) + '</div>'
      + '<div class="acc-card-acc">' + esc(a.name || '') + '</div>'
      + '</div></div>'
      + '<div class="acc-card-status' + (ok ? ' ok' : '') + '">' + (ok ? '已登录' : '未登录') + '</div>'
      + '<div class="acc-card-ops">'
      + '<button class="acc-btn" type="button" data-op="rename" data-aid="' + esc(a.id) + '">备注</button>'
      + '<button class="acc-btn" type="button" data-op="login" data-aid="' + esc(a.id) + '">'
      + (ok ? '设置' : '登录') + '</button>'
      + '<button class="acc-btn danger" type="button" data-op="delete" data-aid="' + esc(a.id) + '">删除</button>'
      + '</div>'
      + '<label class="acc-card-show' + (ok ? '' : ' disabled') + '" title="主页显示"><input type="checkbox" class="hc-chk" data-drive="'
      + esc(a.id) + '"' + (on ? ' checked' : '') + (ok ? '' : ' disabled') + '></label>'
      + '</div>';
  });
  // 「+」卡片一直存在，点击选择添加哪种网盘
  html += '<div class="acc-add-card" id="homeAddDriveBtn" title="添加网盘">'
    + '<span>+</span><em>添加网盘</em></div>';
  html += '</div><div class="hc-tip">右上角勾选决定账号是否显示在主页；隐藏不影响登录状态和已有任务。</div>';
  body.innerHTML = html;

  body.querySelectorAll('.hc-chk').forEach(function(cb){
    cb.onchange = function(){
      var k = cb.getAttribute('data-drive');
      var idx = HOME_HIDDEN_DRIVES.indexOf(k);
      if(cb.checked){ if(idx >= 0) HOME_HIDDEN_DRIVES.splice(idx, 1); }
      else if(idx < 0){ HOME_HIDDEN_DRIVES.push(k); }
    };
  });
  body.querySelectorAll('.acc-btn').forEach(function(btn){
    btn.onclick = function(){
      var aid = btn.getAttribute('data-aid');
      var acc = null;
      accounts.forEach(function(x){ if(x.id === aid) acc = x; });
      if(!acc) return;
      var op = btn.getAttribute('data-op');
      if(op === 'rename') accountRename(acc);
      else if(op === 'login') accountLogin(acc);
      else if(op === 'delete') accountDelete(acc);
    };
  });
  var add = $('homeAddDriveBtn');
  if(add) add.onclick = openAddDrivePicker;
  bindAccountCardDrag();
}

/* 网盘管理里拖动账号卡片排序：参考主页卡片拖动（占位块 + 克隆跟手 + FLIP 让位） */
var _accDragAC = null;
function bindAccountCardDrag(){
  var grid = document.querySelector('#homeCardsBody .acc-grid');
  if(!grid) return;
  if(_accDragAC) _accDragAC.abort();
  _accDragAC = new AbortController();
  var _sig = _accDragAC.signal;

  var pressTimer = null, dragEl = null, ghost = null, ph = null;
  var sx = 0, sy = 0, gdx = 0, gdy = 0, active = false;

  function clearPress(){ if(pressTimer){ clearTimeout(pressTimer); pressTimer = null; } }
  function cards(){
    return Array.prototype.slice.call(grid.querySelectorAll('.acc-card[data-aid]'));
  }
  function addCard(){ return grid.querySelector('.acc-add-card'); }
  function flip(mutate){
    var list = cards();
    var first = list.map(function(c){
      var r = c.getBoundingClientRect();
      return {el: c, left: r.left, top: r.top};
    });
    mutate();
    first.forEach(function(f){
      var el = f.el;
      if(!el.isConnected || el === dragEl) return;
      var r = el.getBoundingClientRect();
      var dx = f.left - r.left, dy = f.top - r.top;
      if(!dx && !dy) return;
      el.style.transition = 'none';
      el.style.transform = 'translate(' + dx + 'px,' + dy + 'px)';
      requestAnimationFrame(function(){
        requestAnimationFrame(function(){
          el.style.transition = 'transform .3s cubic-bezier(.32,.72,.28,1)';
          el.style.transform = '';
        });
      });
    });
  }
  function startDrag(el, ev){
    active = true; dragEl = el;
    var r = el.getBoundingClientRect();
    gdx = ev.clientX - r.left;
    gdy = ev.clientY - r.top;

    ph = document.createElement('div');
    ph.className = 'acc-card-placeholder';
    ph.style.width = r.width + 'px';
    ph.style.height = r.height + 'px';

    ghost = el.cloneNode(true);
    ghost.className = el.className.replace('dragging', '') + ' acc-card-ghost';
    ghost.style.width = r.width + 'px';
    ghost.style.height = r.height + 'px';
    ghost.style.left = r.left + 'px';
    ghost.style.top = r.top + 'px';
    document.body.appendChild(ghost);

    var host = el.parentNode;
    flip(function(){
      host.insertBefore(ph, el);
      if(el.parentNode) el.parentNode.removeChild(el);
    });
    if(ev.cancelable) ev.preventDefault();
  }
  function endDrag(){
    if(!dragEl){ active = false; return; }
    var el = dragEl;
    var phEl = ph;
    var near = null;
    if(phEl && phEl.parentNode) near = phEl.nextSibling;

    el.classList.remove('dragging');
    el.style.transition = 'none';
    if(phEl && phEl.parentNode && near && near !== addCard()){
      phEl.parentNode.insertBefore(el, near);
    } else if(phEl && phEl.parentNode){
      phEl.parentNode.insertBefore(el, phEl);
    } else {
      grid.insertBefore(el, addCard());
    }
    if(ghost && ghost.parentNode) ghost.parentNode.removeChild(ghost);
    if(phEl && phEl.parentNode) phEl.parentNode.removeChild(phEl);

    ghost = null; ph = null; active = false; dragEl = null;
    requestAnimationFrame(function(){
      el.style.transition = 'transform .3s cubic-bezier(.32,.72,.28,1)';
      el.style.transform = '';
      setTimeout(function(){ el.style.transition = ''; el.style.transform = ''; }, 320);
    });

    var ids = cards().map(function(x){ return x.getAttribute('data-aid'); }).filter(Boolean);
    ACCOUNT_ORDER = ids;
    fetch('api/home/account_order', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({order: ids})
    })
      .then(function(r){ return r.json(); })
      .then(function(res){
        if(!res || !res.ok){ showToast('排序保存失败', 'danger'); }
      })
      .catch(function(e){ showToast('排序保存失败：' + e, 'danger'); });
  }
  function onMove(ev){
    if(!active){
      if(pressTimer && (Math.abs(ev.clientX - sx) > 8 || Math.abs(ev.clientY - sy) > 8)) clearPress();
      return;
    }
    if(!dragEl || !ghost) return;
    if(ev.cancelable) ev.preventDefault();
    ghost.style.left = (ev.clientX - gdx) + 'px';
    ghost.style.top = (ev.clientY - gdy) + 'px';
    if(!ph) return;

    var gcx = ev.clientX - gdx + ghost.offsetWidth / 2;
    var gcy = ev.clientY - gdy + ghost.offsetHeight / 2;
    var list = cards();
    var anchor = null;
    for(var i = 0; i < list.length; i++){
      var c = list[i];
      var r = c.getBoundingClientRect();
      var cx = r.left + r.width / 2;
      var cy = r.top + r.height / 2;
      var before = (Math.abs(gcy - cy) < r.height * 0.55) ? (gcx < cx) : (gcy < cy);
      if(before){ anchor = c; break; }
    }
    if(ph === anchor) return;
    if(anchor === null && ph === addCard().previousElementSibling) return;
    flip(function(){ grid.insertBefore(ph, anchor || addCard()); });
  }
  function onUp(){
    clearPress();
    endDrag();
  }
  function onDown(ev){
    if(ev.pointerType === 'mouse' && ev.button !== 0) return;
    var el = ev.target.closest && ev.target.closest('.acc-card[data-aid]');
    if(!el) return;
    if(ev.target.closest && ev.target.closest('button, input, label')) return;
    sx = ev.clientX; sy = ev.clientY;
    clearPress();
    pressTimer = setTimeout(function(){
      pressTimer = null;
      startDrag(el, ev);
      try{ el.setPointerCapture(ev.pointerId); }catch(e){}
    }, 350);
  }

  grid.addEventListener('pointerdown', onDown, {signal: _sig});
  document.addEventListener('pointermove', onMove, {signal: _sig});
  document.addEventListener('pointerup', onUp, {signal: _sig});
  document.addEventListener('pointercancel', onUp, {signal: _sig});
}

function accountLogin(acc){
  // 不关闭网盘管理弹窗：登录弹窗关闭后仍回到账号列表
  var ok = !!(acc.status && acc.status.ok);
  openDriveSettings({
    id: acc.id, type: acc.type, name: driveDisplayName(acc.type),
    alias: acc.name, account: (acc.status || {}).account,
    phone: acc.phone || '',
    status: ok ? 'ok' : 'need_login'
  });
}

function accountRename(acc){
  var cur = acc.name || '';
  confirmAction(
    '<div class="form-row"><label>备注</label>'
    + '<input id="accNewName" type="text" value="' + esc(acc.alias || '') + '" placeholder="留空使用登录用户名（' + esc(cur) + '）'
    + '" style="width:100%;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px"></div>'
    + '<div class="hc-tip" style="margin-top:8px">备注用于区分同类型账号；留空则使用网盘登录拉取的用户名。</div>',
    {title: '设置备注', okText: '保存'})
  .then(function(yes){
    if(!yes) return;
    var el = $('accNewName');
    var v = el ? String(el.value || '').trim() : '';
    fetch('api/accounts/' + encodeURIComponent(acc.id), {
      method:'PATCH', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({alias: v})
    })
      .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
      .then(function(res){
        if(!res.ok){ showToast('备注保存失败', 'danger'); return; }
        showToast('已保存', 'success');
        loadSummary();
        openHomeCards();
      })
      .catch(function(e){ showToast('备注保存失败：' + e, 'danger'); });
  });
}

function accountDelete(acc){
  var _t = acc.type || acc.id;
  var _title = driveDisplayName(_t);
  var _label = acc.alias || acc.account || acc.name || '';
  var _who = (_label && _label !== _title) ? '（' + esc(_label) + '）' : '';
  confirmAction('确定删除「' + esc(_title) + _who + '」吗？',
    {title: '删除账号', okText: '删除', okCls: 'danger'})
  .then(function(yes){
    if(!yes) return;
    function _del(force){
      var url = 'api/accounts/' + encodeURIComponent(acc.id) + (force ? '?force=1' : '');
      return fetch(url, {method:'DELETE'})
        .then(function(r){ return r.json().then(function(d){ return {status:r.status, d:d}; }); });
    }
    function _done(msg){
      showToast(msg, 'success');
      loadSummary();
      openHomeCards();
    }
    _del(false)
      .then(function(res){
        if(res.status === 409){
          var det = (res.d && res.d.detail) || {};
          var total = det.total || 0;
          var msg = '该账号关联 <b>' + total + '</b> 个任务（含未完成的下载/转存/上传记录）。<br>'
            + '<span style="font-size:12px;color:#999">删除账号会一并清除这些任务记录，磁盘上已下载完成的文件保留。</span>'
            + '<br><br>确定继续吗？';
          confirmAction(msg, {title:'删除账号并清理任务', okText:'清除并删除', okCls:'danger'})
            .then(function(yes2){
              if(!yes2) return;
              _del(true)
                .then(function(res2){
                  if(res2.status >= 400){ showToast('删除失败', 'danger'); return; }
                  _done('账号已删除，关联任务已清理');
                })
                .catch(function(e){ showToast('删除失败：' + e, 'danger'); });
            });
          return;
        }
        if(res.status >= 400){ showToast('删除失败', 'danger'); return; }
        _done('账号已删除');
      })
      .catch(function(e){ showToast('删除失败：' + e, 'danger'); });
  });
}

function openAddDrivePicker(){
  var old = $('addDrivePicker');
  if(old && old.parentNode) old.parentNode.removeChild(old);
  var items = DRIVE_KEYS.map(function(t){
    return '<button class="add-drive-item" type="button" data-type="' + t + '">'
      + '<img src="' + driveIconUrl(t) + '" alt="">'
      + '<span>' + esc(DRIVE_NAMES[t] || t) + '</span></button>';
  }).join('');
  var mask = document.createElement('div');
  mask.className = 'modal-mask';
  mask.id = 'addDrivePicker';
  mask.innerHTML = '<div class="modal add-drive-modal">'
    + '<div class="modal-head"><span>添加网盘</span><button class="modal-x" type="button" title="关闭">×</button></div>'
    + '<div class="modal-body"><div class="add-drive-grid">' + items + '</div>'
    + '<div class="hc-tip">选择网盘类型后进入登录，登录成功才会显示到主页。</div></div>'
    + '<div class="modal-foot"><button class="btn" type="button" id="addDriveCancel">取消</button></div>'
    + '</div>';
  document.body.appendChild(mask);
  mask.classList.add('active');
  if(typeof bringFloatFront === 'function') bringFloatFront(mask);
  function close(){ if(mask.parentNode) mask.parentNode.removeChild(mask); }
  mask.querySelector('.modal-x').onclick = close;
  var cancel = $('addDriveCancel');
  if(cancel) cancel.onclick = close;
  mask.querySelectorAll('.add-drive-item').forEach(function(btn){
    btn.onclick = function(){
      var t = btn.getAttribute('data-type');
      btn.disabled = true;
      // 这里不创建账号：只有扫码/填 Cookie 成功后才由后端创建
      fetch('api/accounts', {cache: 'no-store'})
        .then(function(r){ return r.json(); })
        .then(function(d){
          var used = {};
          ((d && d.accounts) || []).forEach(function(a){ used[a.id] = true; });
          var aid = t, i = 2;
          while(used[aid]){ aid = t + '_' + i; i++; }
          btn.disabled = false;
          close();
          var hm = $('homeCardsModal');
          if(hm) hm.classList.remove('active');
          openDriveSettings({
            id: aid, type: t, name: driveDisplayName(t),
            alias: '', account: null, status: 'need_login'
          });
        })
        .catch(function(e){ btn.disabled = false; showToast('添加失败：' + e, 'danger'); });
    };
  });
}

function _tmdbApiError(d, fallback){
  try{
    if(d && d.detail){
      if(typeof d.detail === 'string') return zhText(d.detail);
      if(d.detail.message) return zhText(d.detail.message);
    }
  }catch(e){}
  return fallback;
}

var TMDB_VIEW = { masked: '', revealed: false, dirty: false };

function tmdbSetEye(visible){
  var btn = $('tmdbEyeBtn');
  if(!btn) return;
  var on = btn.querySelector('.eye-on');
  var off = btn.querySelector('.eye-off');
  if(on) on.style.display = visible ? 'none' : '';
  if(off) off.style.display = visible ? '' : 'none';
  btn.title = visible ? '隐藏' : '显示明文';
  btn.setAttribute('aria-label', btn.title);
}

function tmdbToggleEye(){
  var keyEl = $('tmdbApiKey');
  if(!keyEl) return;
  // 用户正在输入：切换明文/密文显示
  if(TMDB_VIEW.dirty){
    var show = keyEl.type === 'password';
    keyEl.type = show ? 'text' : 'password';
    tmdbSetEye(show);
    return;
  }
  // 已保存且未修改：眼睛请求明文
  if(TMDB_VIEW.revealed){
    keyEl.value = TMDB_VIEW.masked;
    TMDB_VIEW.revealed = false;
    tmdbSetEye(false);
    return;
  }
  fetch('api/movie/config?reveal=1', {cache: 'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(d){
      keyEl.value = (d && d.api_key) || '';
      TMDB_VIEW.revealed = true;
      tmdbSetEye(true);
    })
    .catch(function(){ showToast('读取 API Key 失败', 'danger'); });
}

function openTmdbModal(){
  var m = $('tmdbModal');
  if(!m) return;
  var keyEl = $('tmdbApiKey'), proxyEl = $('tmdbProxy');
  TMDB_VIEW = { masked: '', revealed: false, dirty: false };
  if(keyEl){ keyEl.value = ''; keyEl.type = 'text'; }
  if(proxyEl) proxyEl.value = '';
  tmdbSetEye(false);
  fetch('api/movie/config', {cache: 'no-store'}).then(function(r){ return r.json(); }).then(function(d){
    TMDB_VIEW.masked = (d && d.api_key) || '';
    TMDB_VIEW.dirty = false;
    TMDB_VIEW.revealed = false;
    if(keyEl) keyEl.value = TMDB_VIEW.masked;
    if(proxyEl) proxyEl.value = (d && d.proxy) || '';
    tmdbSetEye(false);
  }).catch(function(){});
  if(keyEl){
    // 掩码时聚焦自动全选，直接粘贴即可替换，不会误清空
    keyEl.onfocus = function(){
      if(this.value && this.value.indexOf('•') >= 0) this.select();
    };
    // 掩码状态下开始输入：先清掉圆点占位
    keyEl.onbeforeinput = function(){
      if(TMDB_VIEW.dirty) return;
      if(this.value && this.value.indexOf('•') >= 0) this.value = '';
      TMDB_VIEW.dirty = true;
    };
    keyEl.oninput = function(){ TMDB_VIEW.dirty = true; };
  }
  var eye = $('tmdbEyeBtn');
  if(eye) eye.onclick = tmdbToggleEye;
  m.classList.add('active');
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
  var save = $('tmdbSaveBtn');
  if(save){ save.disabled = false; save.onclick = saveTmdbConfig; }
  var cancel = $('tmdbClearBtn');
  if(cancel) cancel.onclick = clearTmdbAccount;
  var help = $('tmdbHelpBtn');
  if(help) help.onclick = function(){
    var hm = $('tmdbHelpModal');
    if(!hm) return;
    hm.classList.add('active');
    if(typeof bringFloatFront === 'function') bringFloatFront(hm);
  };
}

/* 供其他模块（视频站搜索主页）复用同一个 TMDB 账号弹窗 */
window.openTmdbModal = openTmdbModal;

function clearTmdbAccount(){
  var m = $('tmdbModal');
  confirmAction('确定清空已保存的 API Key 吗？代理地址会保留，清空后需要重新填写 API Key 才能查询电影年份。',
    {title: '清空 API Key', okText: '清空', okCls: 'danger'})
    .then(function(yes){
      if(!yes) return;
      fetch('api/movie/config', {method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({api_key: ''})})
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
        .then(function(res){
          if(!res.ok){ showToast(_tmdbApiError(res.d, '清空失败'), 'danger'); return; }
          var keyEl = $('tmdbApiKey');
          if(keyEl){ keyEl.value = ''; keyEl.type = 'text'; }
          TMDB_VIEW = { masked: '', revealed: false, dirty: false };
          tmdbSetEye(false);
          showToast('已清空 API Key', 'success');
        })
        .catch(function(e){ showToast('清空失败：' + e, 'danger'); });
    });
}

function saveTmdbConfig(){
  var m = $('tmdbModal');
  var save = $('tmdbSaveBtn');
  var keyEl = $('tmdbApiKey'), proxyEl = $('tmdbProxy');
  var key = keyEl ? keyEl.value.trim() : '';
  var proxy = proxyEl ? proxyEl.value.trim() : '';
  var dirty = !!TMDB_VIEW.dirty;
  if(!m || !save) return;
  save.disabled = true;

  function done(ok, msg){
    save.disabled = false;
    if(!ok){ showToast(msg || '保存失败', 'danger'); return; }
    m.classList.remove('active');
    var tip = 'TMDB 账号已保存';
    if(dirty && !key && !proxy) tip = '已保存（API Key 与代理均为空）';
    else if(dirty && !key) tip = '已保存代理地址（API Key 为空）';
    showToast(tip, 'success');
    if(typeof window.CatalogView === 'object' && window.CatalogView && window.CatalogView.reload){
      try { window.CatalogView.reload(); } catch(e) {}
    }
    // 从刮削中心跳过来配置 TMDB：保存成功后自动打开刮削中心
    if(window.__scrapeAfterTmdb && typeof window.openScrapeCenter === 'function'){
      window.__scrapeAfterTmdb = false;
      setTimeout(function(){ window.openScrapeCenter(); }, 350);
    }
  }

  function persist(){
    var payload = {proxy: proxy};
    // 只有输入框被真正修改过才提交 api_key，避免掩码占位覆盖已保存的值
    if(dirty) payload.api_key = key;
    fetch('api/movie/config', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(payload)})
      .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
      .then(function(res){
        if(!res.ok){ done(false, _tmdbApiError(res.d, '保存失败')); return; }
        done(true);
      })
      .catch(function(e){ done(false, '保存失败：' + zhText(e)); });
  }

  // key 为空（未配置或主动清空）：直接保存，不做连接测试
  if(!key){ persist(); return; }

  // 未修改时用已保存的 key 测试（后端回退到存储值）
  var testKey = dirty ? key : '';

  fetch('api/movie/test', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({api_key: testKey, proxy: proxy})})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      if(!res.ok){ done(false, _tmdbApiError(res.d, 'API Key 验证失败')); return; }
      persist();
    })
    .catch(function(e){ done(false, '验证失败：' + zhText(e)); });
}

function _blockStatus(b){
  var cls = 'st-plan', txt = '待开发';
  if(b.type === 'search'){ cls = 'st-search'; txt = '在线搜索'; }
  else if(b.status === 'ok'){ cls = 'st-ok'; txt = '已连接'; }
  else if(b.status === 'need_login'){ cls = 'st-need'; txt = '未登录'; }
  else if(b.status === 'loading'){ cls = 'st-loading'; txt = '查询中…'; }
  return {cls: cls, txt: txt};
}

function patchBlockCard(el, b){
  var st = _blockStatus(b);
  var stEl = el.querySelector('.block-status');
  if(stEl){
    stEl.className = 'block-status ' + st.cls;
    stEl.innerHTML = '<span class="dot"></span>' + st.txt;
  }
  var nameEl = el.querySelector('.block-name');
  if(nameEl && b.name) nameEl.innerHTML = esc(b.name) + vipBadgeHtml(b.vip, null, false, b.drive_type);
  var box = nameEl ? nameEl.parentNode : null;
  if(box){
    var acc = box.querySelector('.block-acc');
    if(!acc){ acc = document.createElement('div'); acc.className = 'block-acc'; box.appendChild(acc); }
    acc.textContent = b.alias || b.account || '';
  }
  var qbar = el.querySelector('.qbar');
  var qtext = el.querySelector('.qtext');
  if(b.type === 'drive'){
    var used = 0, total = 0, pct = 0;
    var hasQ = !!(b.quota && b.quota.total);
    if(hasQ){
      used = Number(b.quota.used || 0);
      total = Number(b.quota.total || 0);
      pct = total > 0 ? Math.min(100, used / total * 100) : 0;
    }
    if(!qbar && stEl){
      qbar = document.createElement('div');
      qbar.className = 'qbar';
      qbar.innerHTML = '<i style="width:0%"></i>';
      stEl.insertAdjacentElement('afterend', qbar);
    }
    if(!qtext && qbar){
      qtext = document.createElement('div');
      qtext.className = 'qtext';
      qbar.insertAdjacentElement('afterend', qtext);
    }
    if(qbar && qbar.firstElementChild) qbar.firstElementChild.style.width = fmtPct(pct);
    if(qtext) qtext.innerHTML = hasQ
      ? '<span>' + fmtSize(used) + '</span><span>' + fmtSize(total) + '</span>'
      : '<span>—</span><span>—</span>';
  }
  el.onclick = function(){ onBlockClick(b); };
  var gear = el.querySelector('.block-gear');
  if(gear) gear.onclick = function(ev){ ev.stopPropagation(); openDriveSettings(b); };
  var sign = el.querySelector('.block-sign');
  if(sign){
    sign.className = 'block-sign' + (b.sign && b.sign.alert ? ' alert' : '');
    sign.setAttribute('data-tip', '夸克签到：领取会员空间');
    sign.onclick = function(ev){ ev.stopPropagation(); openQuarkSign(b); };
  }
}

function patchBlocks(blocks){
  var host = $('blocks');
  if(!host) return;
  var want = (blocks || []).filter(function(b){
    if(b.type === 'search') return false;
    return !(b.type === 'drive' && HOME_HIDDEN_DRIVES.indexOf(b.id) >= 0);
  });
  if(!want.length){ renderBlocks(blocks); return; }
  var cur = Array.prototype.slice.call(host.querySelectorAll('.block[data-block-id]'));
  if(!cur.length){ renderBlocks(blocks); return; }
  var curMap = {};
  cur.forEach(function(el){ curMap[el.getAttribute('data-block-id')] = el; });
  var missing = want.some(function(b){ return !curMap[b.id]; });
  if(missing){ renderBlocks(blocks); return; }
  var wantIds = want.map(function(b){ return b.id; });
  cur.forEach(function(el){
    var id = el.getAttribute('data-block-id');
    if(wantIds.indexOf(id) < 0 && el.parentNode) el.parentNode.removeChild(el);
  });
  var alive = cur.filter(function(el){ return el.parentNode; })
    .map(function(el){ return el.getAttribute('data-block-id'); });
  var sameOrder = alive.length === wantIds.length && alive.every(function(id, i){ return id === wantIds[i]; });
  want.forEach(function(b){
    var el = curMap[b.id];
    if(!el) return;
    patchBlockCard(el, b);
    if(!sameOrder) host.appendChild(el);
  });
}

function homeSkeletonKeys(){
  var out = [];
  (HOME_ORDER || []).forEach(function(k){
    if(DRIVE_KEYS.indexOf(k) >= 0 && out.indexOf(k) < 0) out.push(k);
  });
  DRIVE_KEYS.forEach(function(k){ if(out.indexOf(k) < 0) out.push(k); });
  return out;
}

function _homeCardsCacheRead(){
  try{
    var d = JSON.parse(localStorage.getItem('home_cards_v1') || 'null');
    return (Array.isArray(d) && d.length) ? d : null;
  }catch(e){ return null; }
}

function _homeCardsCacheSave(blocks){
  try{
    localStorage.setItem('home_cards_v1', JSON.stringify((blocks || []).map(function(b){
      return {id: b.id, type: b.type, drive_type: b.drive_type, name: b.name,
              alias: b.alias, account: b.account};
    })));
  }catch(e){}
}

function renderHomeSkeleton(){
  // 先用上次成功的账号列表渲染骨架卡（不发任何请求），登录态/空间随后补齐
  var cached = _homeCardsCacheRead();
  if(cached){
    var cachedBlocks = cached.map(function(a){
      return {id: a.id, type: 'drive', drive_type: a.drive_type,
              name: a.name, alias: a.alias || '', status: 'loading',
              account: a.account || null, quota: null};
    });
    if(!HOME_LAST_BLOCKS.length) renderBlocks(cachedBlocks);
    return;
  }
  // 第一次打开没有缓存：用 fast 接口（只读本地配置）先渲染
  fetch('api/accounts?fast=1', {cache: 'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(d){
      if(HOME_LAST_BLOCKS.length) return;   // summary 已经先到了
      var list = ((d && d.accounts) || []).filter(function(a){ return a.likely; });
      var pos = {};
      (HOME_ORDER || []).forEach(function(k, i){ pos[k] = i; });
      list.sort(function(a, b){
        var pa = pos.hasOwnProperty(a.id) ? pos[a.id] : 9999;
        var pb = pos.hasOwnProperty(b.id) ? pos[b.id] : 9999;
        return pa - pb;
      });
      var blocks = list.map(function(a){
        return {id: a.id, type: 'drive', drive_type: a.type,
                name: driveDisplayName(a.type), alias: a.name || '',
                status: 'loading', account: null, quota: null};
      });
      if(!HOME_LAST_BLOCKS.length) renderBlocks(blocks);
    })
    .catch(function(){});
}

function bootHome(){
  renderHomeSearchFab();
  renderHomeFab({id: 'share_tasks', name: '转存下载', status: 'planned'});
  renderHomeTaskFab();
  renderHomeAddFab();
  Promise.all([loadHiddenDrives(), loadBlockOrder()]).then(function(){
    if(!HOME_LAST_BLOCKS.length) renderHomeSkeleton();
    loadSummary();
  });
}

function renderBlocks(blocks){
  var host = $('blocks');
  if(!host) return;
  host.innerHTML = '';
  blocks = (blocks || []).filter(function(b){
    if(b.type === 'search') return false;
    if(b.type === 'drive') return HOME_HIDDEN_DRIVES.indexOf(b.id) < 0;
    return true;
  });
  if(!blocks.length){
    var add = document.createElement('div');
    add.className = 'block block-add';
    add.setAttribute('data-tip', '添加网盘');
    add.innerHTML = '<div class="block-add-plus">+</div>';
    add.onclick = function(){ openAddDrive(); };
    host.appendChild(add);
    return;
  }
  blocks.forEach(function(b, i){
    var el = document.createElement('div');
    el.className = 'block n';
    el.dataset.blockId = b.id;
    el.style.setProperty('--i', i);

    var stCls = 'st-plan', stTxt = '待开发';
    if(b.type === 'search'){ stCls = 'st-search'; stTxt = '在线搜索'; }
    else if(b.status === 'ok'){ stCls = 'st-ok'; stTxt = '已连接'; }
    else if(b.status === 'need_login'){ stCls = 'st-need'; stTxt = '未登录'; }
    else if(b.status === 'loading'){ stCls = 'st-loading'; stTxt = '查询中…'; }

    var inner = '<div class="block-top">'
      + '<div class="block-ico">' + blockIcon(b) + '</div>'
      + '<div><div class="block-name">' + esc(b.name) + vipBadgeHtml(b.vip, null, false, b.drive_type) + '</div>'
      + '<div class="block-acc">' + esc(b.alias || b.account || '') + '</div>'
      + '</div></div>'
      + '<div class="block-status ' + stCls + '"><span class="dot"></span>' + stTxt + '</div>';

    if(b.type === 'drive' && b.quota && b.quota.total){
      var used = Number(b.quota.used || 0), total = Number(b.quota.total || 0);
      var pct = total > 0 ? Math.min(100, used / total * 100) : 0;
      inner += '<div class="qbar"><i style="width:' + fmtPct(pct) + '"></i></div>'
        + '<div class="qtext"><span>' + fmtSize(used) + '</span><span>' + fmtSize(total) + '</span></div>';
    } else if(b.type === 'drive' && b.status === 'loading'){
      inner += '<div class="qbar"><i style="width:0%"></i></div>'
        + '<div class="qtext"><span>—</span><span>—</span></div>';
    } else if(b.type === 'feature' && b.stats){
      inner += '<div class="block-stats">'
        + (b.stats.total || 0) + ' 个任务 · ' + (b.stats.running || 0) + ' 个运行中<br>'
        + '下次运行：' + (b.stats.next_run || '—')
        + '</div>';
    }

    if(b.type === 'drive'){
      var gear = document.createElement('button');
      gear.className = 'block-gear';
      gear.setAttribute('data-tip', '登陆设置');
      gear.textContent = '⚙';
      el.appendChild(gear);
      if((b.drive_type || b.type) === 'quark'){
        var sign = document.createElement('button');
        sign.className = 'block-sign' + (b.sign && b.sign.alert ? ' alert' : '');
        sign.setAttribute('data-tip', '夸克签到：领取会员空间');
        sign.textContent = '签';
        el.appendChild(sign);
      }
    }

    el.insertAdjacentHTML('beforeend', inner);
    el.onclick = function(){ onBlockClick(b); };
    if(b.type === 'drive'){
      el.querySelector('.block-gear').onclick = function(ev){
        ev.stopPropagation();
        openDriveSettings(b);
      };
      if((b.drive_type || b.type) === 'quark'){
        el.querySelector('.block-sign').onclick = function(ev){
          ev.stopPropagation();
          openQuarkSign(b);
        };
      }
    }
    host.appendChild(el);
  });
}


/* ---------- 获取 Cookie 教程（二级弹窗） ---------- */
var COOKIE_TUTORIAL_HTML =
  '<div style="text-align:left;line-height:1.9;font-size:13.5px">'
  + '<div style="margin-bottom:10px">按下面步骤获取夸克网盘的 Cookie：</div>'
  + '<ol style="padding-left:20px;margin:0">'
  + '<li>打开 <a href="https://pan.quark.cn" target="_blank" rel="noopener" style="color:#2f6bff">夸克网盘</a> 并登录你的账号</li>'
  + '<li>按 <b>F12</b> 打开开发者工具，然后<b>刷新页面</b></li>'
  + '<li>在右侧找到 <b>Network</b> 标签</li>'
  + '<li>刷新后在列表里找以 <b>sort</b> 开头的请求项</li>'
  + '<li>点击该项，右侧面板里找到 <b>Cookie</b></li>'
  + '<li>把 Cookie 整段复制</li>'
  + '<li>回到这里粘贴到输入框，点「保存 Cookie」</li>'
  + '</ol>'
  + '<div style="margin-top:12px;padding:10px 12px;background:#fff7e6;border:1px solid #ffd591;'
  + 'border-radius:8px;color:#874d00;font-size:12.5px">'
  + '提示：Cookie 等同于登录凭证，请勿分享给他人。</div>'
  + '</div>';

var BAIDU_COOKIE_TUTORIAL_HTML =
  '<div style="text-align:left;line-height:1.9;font-size:13.5px">'
  + '<div style="margin-bottom:10px">按下面步骤获取百度网盘 Cookie：</div>'
  + '<ol style="padding-left:20px;margin:0">'
  + '<li>打开 <b>pan.baidu.com</b> 并登录你的账号</li>'
  + '<li>按 <b>F12</b> 打开开发者工具，切到 <b>Network</b> 并刷新页面</li>'
  + '<li>在请求列表里点任意一个 <b>pan.baidu.com</b> 的请求</li>'
  + '<li>在右侧 <b>Headers</b> 里找到 <b>Cookie</b></li>'
  + '<li>整段复制，至少需要包含 <b>BDUSS</b> 和 <b>STOKEN</b></li>'
  + '<li>回到这里粘贴，点「保存 Cookie」</li>'
  + '</ol>'
  + '<div style="margin-top:12px;padding:10px 12px;background:#fff7e6;border:1px solid #ffd591;'
  + 'border-radius:8px;color:#874d00;font-size:12.5px">'
  + '提示：Cookie 等同于登录凭证，请勿分享给他人。</div>'
  + '</div>';

var CLOUD189_COOKIE_TUTORIAL_HTML =
  '<div style="text-align:left;line-height:1.9;font-size:13.5px">'
  + '<div style="margin-bottom:10px">按下面步骤获取天翼云盘网页 Cookie：</div>'
  + '<ol style="padding-left:20px;margin:0">'
  + '<li>打开 <a href="https://cloud.189.cn" target="_blank" rel="noopener" style="color:#2f6bff">cloud.189.cn</a> 并登录你的账号</li>'
  + '<li>按 <b>F12</b> 打开开发者工具</li>'
  + '<li>切到 <b>Application / 存储</b> → <b>Cookies</b> → <b>cloud.189.cn</b></li>'
  + '<li>找到 <b>COOKIE_LOGIN_USER</b>，复制它的值</li>'
  + '<li>回到这里粘贴到输入框，点「保存 Cookie」</li>'
  + '</ol>'
  + '<div style="margin-top:12px;padding:10px 12px;background:#fff7e6;border:1px solid #ffd591;'
  + 'border-radius:8px;color:#874d00;font-size:12.5px">'
  + '提示：只需填 COOKIE_LOGIN_USER 的值，整段 Cookie 也可以；Cookie 等同于登录凭证，请勿分享给他人。</div>'
  + '</div>';

function openCookieTutorial(drive){
  var t = $('tutTitle'), b = $('tutBody'), m = $('tutModal');
  if(!m){ return; }
  if(drive === 'baidu'){
    t.textContent = '如何获取百度网盘 Cookie';
    b.innerHTML = BAIDU_COOKIE_TUTORIAL_HTML;
  } else if(drive === 'cloud189'){
    t.textContent = '如何获取天翼云盘 Cookie';
    b.innerHTML = CLOUD189_COOKIE_TUTORIAL_HTML;
  } else {
    t.textContent = '如何获取夸克 Cookie';
    b.innerHTML = COOKIE_TUTORIAL_HTML;
  }
  m.classList.add('active');
  if(typeof bindFloatFocus === 'function') bindFloatFocus(m);
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
}

function resetConfirmModalPos(){
  var m = document.querySelector('#confirmActionModal .modal');
  if(!m) return;
  m.style.position = '';
  m.style.left = '';
  m.style.top = '';
  m.style.margin = '';
  m.style.transform = '';
}

/* ---------- 卡片设置：重新扫码 / 手动填 cookie ---------- */
function openDriveSettings(b){
  _resetConfirmBoxStyles();
  var t = b.drive_type || (b.type !== 'drive' ? b.type : b.id);
  if(t === 'pan123'){ openPan123Settings(b); return; }
  if(t === 'guangya'){ openGuangYaSettings(b); return; }
  if(t === 'cloud189'){ openCloud189Settings(b); return; }
  if(t === 'baidu'){ openBaiduSettings(b); return; }
  if(t === 'alipan'){ openAliyunSettings(b); return; }
  if(t === '115'){
    /* 未登录：直接弹二维码；已登录：走设置弹窗（重新登录方块 + 退出登录） */
    if(b.status !== 'ok'){ openLogin('115', b.id); return; }
    open115Settings(b);
    return;
  }
  if(t !== 'quark'){
    showToast('该网盘登录方式尚未实现', 'warning');
    return;
  }
  /* 未登录：直接弹二维码，不再多一步「扫码登录」按钮 */
  if(b.status !== 'ok'){ openLogin('quark', b.id); return; }
  var html = '<div style="text-align:left">'
    + '<div style="margin-bottom:12px;font-size:13px;color:#666">夸克网盘已登录'
    + (b.account ? '：<b>' + esc(String(b.account)) + '</b>' : '') + '</div>'
    + '<div class="login-tiles" style="grid-template-columns:1fr">'
    + '<button type="button" class="login-tile" id="btnRescan">'
    + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
    + '<rect x="3" y="3" width="7" height="7" rx="1.2"/><rect x="14" y="3" width="7" height="7" rx="1.2"/>'
    + '<rect x="3" y="14" width="7" height="7" rx="1.2"/><path d="M14 14h3v3h-3z"/>'
    + '<path d="M20 14.5v.01M14.5 20v.01M20 20v.01M17.5 17.5v.01"/></svg>'
    + '<span class="lt-title">重新扫码登录</span>'
    + '<span class="lt-sub">用夸克 App 扫码</span>'
    + '</button>'
    + '</div>'
    + '</div>';

  $('confirmActionTitle').textContent = '夸克网盘';
  $('confirmActionMsg').innerHTML = html;
  var ok = $('confirmActionOkBtn');
  var cancel = $('confirmActionCancelBtn');
  ok.style.display = 'none';
  ok.onclick = null;
  if(cancel){ cancel.style.display = ''; cancel.textContent = '关闭'; cancel.onclick = function(){ resetHomeModal(); }; }
  var extra = $('confirmActionExtra');
  extra.style.display = '';
  extra.innerHTML = '<button class="btn" id="btnLogout" style="color:#ff4d4f;border-color:#ffccc7">删除网盘</button>';
  $('btnLogout').onclick = function(){ logoutFromHome(b); };
  // 清掉任务面板残留在同一个容器上的尺寸类，否则设置弹窗会被撑到 640px 高
  var _box = document.querySelector('#confirmActionModal .modal');
  if(_box){ _box.classList.remove('modal-tall'); _box.classList.remove('modal-fixed'); }

  resetConfirmModalPos();
  $('confirmActionModal').classList.add('active');
  bindFloatFocus($('confirmActionModal'));
  bringFloatFront($('confirmActionModal'));
  $('btnRescan').onclick = function(){
    resetHomeModal();
    openLogin('quark', b.id);
  };

}

function logoutFromHome(b){
  resetHomeModal();
  /* 退出登录 = 彻底删除账号（与网盘管理里的「删除」一致，任务会二次确认清理） */
  var t = b.drive_type;
  if(!t || t === 'drive'){ t = (b.type && b.type !== 'drive') ? b.type : String(b.id || '').split('_')[0]; }
  accountDelete({
    id: b.id, type: t,
    name: b.name || '',
    alias: b.alias || '',
    account: b.account || b.nickname || ''
  });
}

function openPan123Settings(b){
  var _mseq = ++HOME_MODAL_SEQ;
  var DID = (b && b.id) || 'pan123';
  var _cm1 = $('confirmActionModal');
  _resetConfirmBoxStyles();
  if(b && b.status === 'ok'){
    /* 已登录：显示方块样式的重新登录，而不是直接铺开账号密码表单 */
    $('confirmActionTitle').textContent = '123网盘';
    var _acc = b.account || b.alias || '';
    $('confirmActionMsg').innerHTML =
      '<div style="text-align:left">'
      + '<div style="margin-bottom:12px;font-size:13px;color:#666">123 网盘已登录'
      + (_acc ? '：<b>' + esc(String(_acc)) + '</b>' : '') + '</div>'
      + '<div class="login-tiles" style="grid-template-columns:1fr">'
      + '<button type="button" class="login-tile" id="p123Relogin">'
      + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
      + '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/></svg>'
      + '<span class="lt-title">重新登录</span>'
      + '<span class="lt-sub">重新输入账号密码</span>'
      + '</button>'
      + '</div>'
      + '</div>';
    var _ok = $('confirmActionOkBtn'), _cancel = $('confirmActionCancelBtn');
    _ok.style.display = 'none'; _ok.onclick = null;
    if(_cancel){ _cancel.style.display = ''; _cancel.textContent = '关闭'; _cancel.onclick = function(){ resetHomeModal(); }; }
    $('confirmActionExtra').style.display = '';
    $('confirmActionExtra').innerHTML = '<button class="btn" id="p123Logout" style="color:#ff4d4f;border-color:#ffccc7">删除网盘</button>';
    resetConfirmModalPos();
    $('confirmActionModal').classList.add('active');
    bindFloatFocus($('confirmActionModal'));
    bringFloatFront($('confirmActionModal'));
    $('p123Logout').onclick = function(){ logoutFromHome(b); };
    $('p123Relogin').onclick = function(){
      /* 用副本，不能改原始 b.status，否则下次打开设置会直接进表单 */
      openPan123Settings(Object.assign({}, b, {status: 'need_login'}));
    };
    return;
  }
  var html =
    '<div style="text-align:left">'
    + '<div class="form-row"><label>账号</label>'
    + '<input type="text" id="p123User" autocomplete="username" style="width:100%;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px"></div>'
    + '<div class="form-row"><label>密码</label>'
    + '<div style="position:relative">'
    + '<input type="password" id="p123Pass" autocomplete="current-password" style="width:100%;padding:8px 38px 8px 10px;border:1px solid #e8e8e8;border-radius:8px">'
    + '<button type="button" id="p123Eye" title="显示密码" style="position:absolute;right:3px;top:50%;transform:translateY(-50%);border:0;background:transparent;cursor:pointer;font-size:16px;line-height:1;color:#8b93a1;padding:4px 6px">👁</button>'
    + '</div></div>'
    + '</div>';

  $('confirmActionTitle').textContent = '登录123网盘';
  $('confirmActionMsg').innerHTML = html;
  fetch('api/drive/' + encodeURIComponent(DID) + '/credentials', {cache: 'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(d){
      if(_mseq !== HOME_MODAL_SEQ) return;
      if($('p123User') && d) $('p123User').value = d.passport || '';
      if($('p123Pass') && d) $('p123Pass').value = d.password || '';
    })
    .catch(function(){});
  if($('p123Eye')){
    $('p123Eye').onclick = function(){
      var p = $('p123Pass');
      if(!p) return;
      var show = p.type === 'password';
      p.type = show ? 'text' : 'password';
      this.textContent = show ? '🙈' : '👁';
      this.title = show ? '隐藏密码' : '显示密码';
    };
  }
  var ok = $('confirmActionOkBtn');
  var cancel = $('confirmActionCancelBtn');
  ok.style.display = '';
  ok.textContent = '登录';
  ok.className = 'btn primary';
  ok.onclick = function(){
    var u = ($('p123User') || {}).value || '';
    var pw = ($('p123Pass') || {}).value || '';
    u = u.trim();
    if(!u || !pw){ showToast('账号和密码都要填', 'warning'); return; }
    ok.disabled = true;
    fetch('api/drive/' + encodeURIComponent(DID) + '/credentials', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({passport: u, password: pw})
    })
      .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
      .then(function(res){
        ok.disabled = false;
        if(!res.ok){
          var msg = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '登录失败';
          showToast(String(msg), 'danger');
          return;
        }
        var st = res.d.status || {};
        if(st.ok){
          showToast('123 网盘登录成功' + (st.account ? '：' + st.account : ''), 'success');
          resetHomeModal();
          loadSummary();
        } else {
          showToast('登录失败：' + (st.reason || '未知'), 'danger');
        }
      })
      .catch(function(e){ ok.disabled = false; showToast('请求失败：' + e, 'danger'); });
  };
  if(cancel){ cancel.textContent = '关闭'; cancel.onclick = function(){ resetHomeModal(); }; }
  $('confirmActionExtra').style.display = '';
  $('confirmActionExtra').innerHTML = '<button class="btn" id="btnLogout" style="color:#ff4d4f;border-color:#ffccc7">删除网盘</button>';
  // 清掉任务面板残留在同一个容器上的尺寸类，否则设置弹窗会被撑到 640px 高
  var _box = document.querySelector('#confirmActionModal .modal');
  if(_box){ _box.classList.remove('modal-tall'); _box.classList.remove('modal-fixed'); }

  resetConfirmModalPos();
  $('confirmActionModal').classList.add('active');
  bindFloatFocus($('confirmActionModal'));
  bringFloatFront($('confirmActionModal'));
  $('btnLogout').onclick = function(){ logoutFromHome(b); };
}

function resetHomeModal(){
  stopPoll();
  var _cm = $('confirmActionModal');
  if(_cm){
    _cm.classList.remove('task-float');
    var _box = _cm.querySelector('.modal');
    if(_box) _box.classList.remove('modal-share');
  }
  $('confirmActionModal').classList.remove('active');
  var ok = $('confirmActionOkBtn');
  var cancel = $('confirmActionCancelBtn');
  ok.style.display = '';
  ok.onclick = null;
  if(cancel){ cancel.onclick = null; cancel.textContent = '取消';
              cancel.style.display = ''; }
}

/* ---------- 夸克签到（多账号） ---------- */
var SIGN = {
  accounts: [],
  summary: {total:0, signed:0, pending:0, error:0, alert:false, alert_id:'', stamp:0},
  selected: null,
  filter: 'all',
  search: '',
  detail: null,
  ctx: 'pane'
};

function signPaneEl(){
  // 多账号工作台时优先取当前窗口里的签到面板，避免签到到第一个窗口
  try{
    if(FM_CUR && FM_CUR.root){
      var el = FM_CUR.root.querySelector('#signPaneRoot');
      if(el) return el;
    }
  }catch(e){}
  return $('signPaneRoot');
}

function signRoot(){
  if(SIGN.ctx === 'modal') return $('signModal');
  return signPaneEl();
}

function signEl(id){
  var root = signRoot();
  if(!root) return null;
  return root.querySelector('[data-sign="' + id + '"]') || root.querySelector('#' + id);
}

function _signRow(k, vHtml, cls){
  return '<div class="sign-row"><div class="k">' + esc(k) + '</div>'
    + '<div class="v ' + (cls || '') + '">' + vHtml + '</div></div>';
}

function _signStatusCls(a){
  return a.status === 'error' ? 'error' : (a.status === 'signed' ? 'ok' : 'pending');
}

function _signStatusText(a){
  if(a.status === 'error') return '异常';
  if(a.status === 'signed') return '今日已签';
  return '待签到';
}

function _signAccSub(a){
  if(a.status === 'error'){
    return a.params_ok === false ? '参数失效，请更新' : (a.last_error || '签到失败');
  }
  if(a.status === 'signed'){
    return a.last_reward ? ('今日已签 +' + fmtSize(a.last_reward)) : '今日已签';
  }
  if(a.next_at) return '下次 ' + fmtTime(a.next_at * 1000);
  return '待签到';
}

function _signErrMsg(res){
  var d = res && res.d;
  return zhText((d && d.detail && (d.detail.message || d.detail)) || (d && d.error) || '请求失败');
}

function _signFetch(url, opts){
  return fetch(url, opts).then(function(r){
    return r.json().then(function(d){ return {ok:r.ok, d:d}; });
  });
}

function signConfirm(msg, opts){
  // v758：层级由 ModalLayer 按打开顺序分配，不再手工抬 z-index
  return confirmAction(msg, opts);
}

function signAskInput(opts){
  return askInput(opts);
}

function setupSignPane(){
  SIGN.ctx = 'pane';
  var root = signPaneEl();
  if(!root) return;
  var title = root.querySelector('#signTitle');
  if(title) title.textContent = '夸克签到';
  var close = root.querySelector('#signFootClose');
  if(close) close.onclick = function(){ closeFilesModal(); };
  var search = root.querySelector('#signSearch');
  if(search){
    search.value = SIGN.search;
    search.oninput = function(){
      SIGN.search = this.value || '';
      renderSignList();
    };
  }
  root.querySelectorAll('.sign-filter').forEach(function(btn){
    btn.classList.toggle('active', btn.getAttribute('data-filter') === SIGN.filter);
    btn.onclick = function(){
      SIGN.filter = this.getAttribute('data-filter') || 'all';
      root.querySelectorAll('.sign-filter').forEach(function(x){
        x.classList.toggle('active', x === btn);
      });
      renderSignList();
    };
  });
  var add = root.querySelector('#signAddBtn');
  if(add) add.onclick = showSignAddForm;
  loadSignAccounts(null, true);
}

function openQuarkSign(b){
  SIGN.ctx = 'modal';
  var m = $('signModal');
  if(!m) return;
  var title = m.querySelector('[data-sign="signTitle"]');
  if(title) title.textContent = '夸克签到';
  var close = m.querySelector('[data-sign="signFootClose"]');
  if(close) close.onclick = function(){ m.classList.remove('active'); };
  var x = m.querySelector('.modal-x');
  if(x) x.onclick = function(ev){ ev.stopPropagation(); m.classList.remove('active'); };
  var search = m.querySelector('[data-sign="signSearch"]');
  if(search){
    search.value = SIGN.search;
    search.oninput = function(){
      SIGN.search = this.value || '';
      renderSignList();
    };
  }
  m.querySelectorAll('.sign-filter').forEach(function(btn){
    btn.classList.toggle('active', btn.getAttribute('data-filter') === SIGN.filter);
    btn.onclick = function(){
      SIGN.filter = this.getAttribute('data-filter') || 'all';
      m.querySelectorAll('.sign-filter').forEach(function(x){
        x.classList.toggle('active', x === btn);
      });
      renderSignList();
    };
  });
  var add = m.querySelector('[data-sign="signAddBtn"]');
  if(add) add.onclick = showSignAddForm;
  m.classList.add('active');
  if(typeof bindFloatFocus === 'function') bindFloatFocus(m);
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
  loadSignAccounts(null, true);
}

function loadSignAccounts(selectId, preferAlert){
  var list = signEl('signAccList');
  if(list && !SIGN.accounts.length){
    list.innerHTML = '<div class="sign-loading">加载中…</div>';
  }
  _signFetch('api/drive/quark/sign/accounts')
    .then(function(res){
      if(!res.ok){
        if(list) list.innerHTML = '<div class="sign-err">' + esc(_signErrMsg(res)) + '</div>';
        return;
      }
      var d = res.d || {};
      SIGN.accounts = d.accounts || [];
      SIGN.summary = d.summary || {total:0, signed:0, pending:0, error:0, alert:false, alert_id:'', stamp:0};
      renderSignSummary();
      var want = selectId
        || (preferAlert ? SIGN.summary.alert_id : null)
        || SIGN.selected;
      if(!want || !SIGN.accounts.some(function(a){ return a.id === want; })){
        want = SIGN.accounts.length ? SIGN.accounts[0].id : null;
      }
      SIGN.selected = want;
      renderSignList();
      if(want) loadSignDetail(want);
      else renderSignEmpty();
    })
    .catch(function(e){
      if(list) list.innerHTML = '<div class="sign-err">加载失败：' + esc(zhText(e)) + '</div>';
    });
}

function renderSignSummary(){
  var el = signEl('signSummary');
  if(!el) return;
  var s = SIGN.summary || {};
  if(!s.total){ el.textContent = '暂无签到账号'; return; }
  el.textContent = '已签 ' + (s.signed || 0) + ' · 待签 ' + (s.pending || 0)
    + ' · 异常 ' + (s.error || 0);
}

function renderSignList(){
  var list = signEl('signAccList');
  if(!list) return;
  if(!SIGN.accounts.length){
    list.innerHTML = '<div class="sign-empty-small">还没有签到账号</div>';
    return;
  }
  var q = (SIGN.search || '').trim().toLowerCase();
  var arr = SIGN.accounts.filter(function(a){
    if(q && (a.name || '').toLowerCase().indexOf(q) < 0) return false;
    if(SIGN.filter === 'pending' && a.status !== 'pending') return false;
    if(SIGN.filter === 'error' && a.status !== 'error') return false;
    return true;
  });
  if(!arr.length){
    list.innerHTML = '<div class="sign-empty-small">没有匹配的账号</div>';
    return;
  }
  var html = '';
  arr.forEach(function(a){
    html += '<div class="sign-acc' + (a.id === SIGN.selected ? ' active' : '')
      + '" data-id="' + esc(a.id) + '">'
      + '<span class="sign-dot ' + _signStatusCls(a) + '"></span>'
      + '<div class="sign-acc-main">'
      + '<div class="sign-acc-name">' + esc(a.name || '未命名') + '</div>'
      + '<div class="sign-acc-sub">' + esc(_signAccSub(a)) + '</div>'
      + '</div></div>';
  });
  list.innerHTML = html;
  list.querySelectorAll('.sign-acc').forEach(function(el){
    el.onclick = function(){
      var id = el.getAttribute('data-id');
      if(!id) return;
      SIGN.selected = id;
      renderSignList();
      loadSignDetail(id);
    };
  });
}

function renderSignEmpty(){
  var d = signEl('signDetail');
  if(!d) return;
  d.innerHTML = '<div class="sign-empty">'
    + '<div>还没有签到账号</div>'
    + '<button class="btn primary" id="signEmptyAdd">添加第一个账号</button>'
    + '</div>';
  var btn = signEl('signEmptyAdd');
  if(btn) btn.onclick = showSignAddForm;
}

function loadSignDetail(id){
  var d = signEl('signDetail');
  if(!d) return;
  var _seq = (SIGN._detailSeq || 0) + 1;
  SIGN._detailSeq = _seq;
  d.innerHTML = '<div class="sign-loading">正在读取账号信息…</div>';
  _signFetch('api/drive/quark/sign/account/' + encodeURIComponent(id))
    .then(function(res){
      if(_seq !== SIGN._detailSeq || SIGN.selected !== id) return;
      if(!res.ok){
        d.innerHTML = '<div class="sign-err">' + esc(_signErrMsg(res)) + '</div>';
        return;
      }
      SIGN.detail = res.d || {};
      renderSignDetail();
    })
    .catch(function(e){
      if(_seq !== SIGN._detailSeq || SIGN.selected !== id) return;
      d.innerHTML = '<div class="sign-err">读取失败：' + esc(zhText(e)) + '</div>';
    });
}

function _signDetailInfoHtml(p){
  var a = p.account || {};
  var g = p.growth;
  var html = '';
  if(p.error) html += '<div class="sign-err">' + esc(zhText(p.error)) + '</div>';
  if(a.last_error && a.last_error !== p.error){
    html += '<div class="sign-err">' + esc(zhText(a.last_error)) + '</div>';
  }
  html += '<div class="sign-rows">';
  if(g){
    var signed = !!g.sign_daily;
    html += _signRow('今日状态', signed
      ? ('已签到 +' + fmtSize(g.sign_daily_reward))
      : '未签到', signed ? 'ok' : 'bad');
    html += _signRow('连签进度', (Number(g.sign_progress) || 0) + ' / ' + (Number(g.sign_target) || 0));
    html += _signRow('会员类型', esc(g.member_name || g.member_type || '—'));
    html += _signRow('总空间', fmtSize(g.total_capacity));
    html += _signRow('累计签到空间', fmtSize(g.sign_reward));
  }else{
    html += _signRow('今日状态', a.signed_today ? '今日已签到' : '未签到',
      a.signed_today ? 'ok' : 'bad');
  }
  if(a.next_at) html += _signRow('下次自动签到', fmtTime(a.next_at * 1000));
  if(a.last_result) html += _signRow('最近结果', esc(a.last_result));
  if(a.last_error) html += _signRow('最近错误', esc(zhText(a.last_error)), 'bad');
  html += '</div>';
  return html;
}

function renderSignDetail(){
  var host = signEl('signDetail');
  if(!host) return;
  var p = SIGN.detail || {};
  var a = p.account || {};
  if(!a.id){
    host.innerHTML = '<div class="sign-err">账号不存在或已删除</div>';
    return;
  }
  var g = p.growth;
  var signed = g ? !!g.sign_daily : !!a.signed_today;
  var canSign = !signed && a.params_ok !== false;

  var html = '<div class="sign-detail-head">'
    + '<div>'
    + '<div class="sign-detail-name">' + esc(a.name || '未命名') + '</div>'
    + '<div class="sign-detail-status ' + _signStatusCls(a) + '">' + _signStatusText(a) + '</div>'
    + '</div>'
    + '<div class="sign-actions">'
    + '<button class="btn primary" id="signNowBtn"' + (canSign ? '' : ' disabled') + '>'
    + (signed ? '今日已签' : '立即签到') + '</button>'
    + '<button class="btn" id="signHistBtn">历史记录</button>'
    + '<button class="btn" id="signUpdateBtn">更新参数</button>'
    + '<button class="btn" id="signRenameBtn">重命名</button>'
    + '<button class="btn danger" id="signDeleteBtn">删除</button>'
    + '</div></div>';
  html += _signDetailInfoHtml(p);
  html += '<div class="sign-detail-foot"><button class="btn" id="signRefreshOne">刷新当前账号</button></div>';
  host.innerHTML = html;

  var now = signEl('signNowBtn');
  if(now) now.onclick = function(){ signNow(a.id); };
  var hist = signEl('signHistBtn');
  if(hist) hist.onclick = function(){ openSignHistory(a); };
  var up = signEl('signUpdateBtn');
  if(up) up.onclick = function(){ showSignParamForm('update', a); };
  var re = signEl('signRenameBtn');
  if(re) re.onclick = function(){ renameSignAccount(a); };
  var del = signEl('signDeleteBtn');
  if(del) del.onclick = function(){ deleteSignAccount(a); };
  var ref = signEl('signRefreshOne');
  if(ref) ref.onclick = function(){ loadSignDetail(a.id); };
}

var SIGN_HIST = {id:'', name:'', data:null};

function _histStatusText(s){
  if(s === 'success') return '成功';
  if(s === 'already') return '已签';
  if(s === 'failed') return '失败';
  return '无记录';
}

function _histTriggerText(t){
  if(t === 'auto') return '自动';
  if(t === 'manual') return '手动';
  if(t === 'check') return '检测';
  return t || '';
}

function _histTime(ms){
  var d = new Date(Number(ms));
  if(isNaN(d.getTime())) return '—';
  function p(n){ return n < 10 ? '0' + n : '' + n; }
  return p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' '
    + p(d.getHours()) + ':' + p(d.getMinutes());
}

function openSignHistory(a){
  SIGN_HIST.id = a.id;
  SIGN_HIST.name = a.name || '未命名';
  $('signHistTitle').textContent = '签到历史 · ' + SIGN_HIST.name;
  $('signHistRefresh').onclick = loadSignHistory;
  $('signHistClose').onclick = function(){ $('signHistModal').classList.remove('active'); };
  $('signHistModal').classList.add('active');
  if(typeof bindFloatFocus === 'function') bindFloatFocus($('signHistModal'));
  if(typeof bringFloatFront === 'function') bringFloatFront($('signHistModal'));
  var hb = $('signHistBody');
  if(hb) hb.scrollTop = 0;
  loadSignHistory();
}

function loadSignHistory(){
  if(!SIGN_HIST.id) return;
  var body = $('signHistBody');
  if(!body) return;
  var keepTop = body.scrollTop;
  body.innerHTML = '<div class="sign-loading">正在读取签到历史…</div>';
  _signFetch('api/drive/quark/sign/account/' + encodeURIComponent(SIGN_HIST.id) + '/history?days=30')
    .then(function(res){
      if(!res.ok){
        body.innerHTML = '<div class="sign-err">' + esc(_signErrMsg(res)) + '</div>';
        return;
      }
      SIGN_HIST.data = res.d || {};
      renderSignHistory(SIGN_HIST.data, keepTop);
    })
    .catch(function(e){
      body.innerHTML = '<div class="sign-err">读取失败：' + esc(zhText(e)) + '</div>';
    });
}

function renderSignHistory(d, keepTop){
  var body = $('signHistBody');
  if(!body) return;
  d = d || {};
  var s = d.summary || {};
  var statusMap = d.day_status || {};
  var range = d.range || [];

  var summary = '<div class="sign-hist-summary">最近 ' + (d.days || 30) + ' 天：成功 '
    + (s.success_days || 0) + ' 天 · 已签 ' + (s.already_days || 0)
    + ' 天 · 失败 ' + (s.failed_days || 0) + ' 天 · 共 ' + (s.attempts || 0) + ' 次尝试</div>';

  var grid = '<div class="sign-hist-grid">';
  range.forEach(function(date){
    var st = statusMap[date] || '';
    var cls = st ? (' ' + st) : '';
    if(date === d.today) cls += ' today';
    grid += '<span class="sign-hist-cell' + cls + '" title="'
      + esc(date + ' ' + _histStatusText(st)) + '"></span>';
  });
  grid += '</div>';

  var legend = '<div class="sign-hist-legend">'
    + '<span><i style="background:#52c41a"></i>成功</span>'
    + '<span><i style="background:#1890ff"></i>已签</span>'
    + '<span><i style="background:#ff4d4f"></i>失败</span>'
    + '<span><i style="background:#f0f0f0;border:1px solid #e8e8e8"></i>无记录</span>'
    + '</div>';

  var list = '';
  var recs = d.records || [];
  if(!recs.length){
    list = '<div class="sign-hist-empty">最近 30 天暂无签到记录</div>';
  }else{
    list = '<div class="sign-hist-list">';
    recs.forEach(function(r){
      var st = r.status || '';
      var badge = st === 'success' ? '<span class="sign-hist-badge ok">成功</span>'
        : (st === 'already' ? '<span class="sign-hist-badge info">已签</span>'
        : '<span class="sign-hist-badge bad">失败</span>');
      var line = badge;
      if((st === 'success' || st === 'already') && r.reward){
        line += ' <span class="sign-hist-reward">+' + fmtSize(r.reward) + '</span>';
      }
      line += ' <span class="sign-hist-tag">' + esc(_histTriggerText(r.trigger)) + '</span>';
      var sub = '';
      if(r.target){
        sub = '连签 ' + (Number(r.progress) || 0) + ' / ' + (Number(r.target) || 0);
      }
      var err = '';
      if(st === 'failed' && r.error){
        err = '<div class="sign-hist-err">' + esc(zhText(r.error)) + '</div>';
      }
      list += '<div class="sign-hist-row">'
        + '<div class="sign-hist-time">' + esc(_histTime((Number(r.at) || 0) * 1000)) + '</div>'
        + '<div class="sign-hist-main">'
        + '<div class="sign-hist-line">' + line + '</div>'
        + (sub ? '<div class="sign-hist-sub">' + sub + '</div>' : '')
        + err
        + '</div></div>';
    });
    list += '</div>';
  }
  body.innerHTML = summary + grid + legend + list;
  if(typeof keepTop === 'number') body.scrollTop = keepTop;
}

var SIGN_TUT_PROMPT = `你是一名熟悉 Android ADB 和网络抓包的工程师。请直接在我的电脑上操作，帮我完成一次夸克 App 签到参数抓包，并在抓完后恢复环境。

【目标】
从安卓手机/模拟器上的夸克 App 抓取签到接口请求，提取 kps、sign、vcode 三个参数，保存到电脑桌面文件里，供我在另一个网页里配置签到使用。

【前置检查】
1. 检查电脑是否已安装 adb；没有就使用可信来源安装。
2. 确认手机已开启开发者选项和 USB 调试，或模拟器已开启 ADB 调试；连接电脑后执行 adb devices 能看到设备并已授权。
3. 检查手机/模拟器是否有 root 权限，因为需要把 mitmproxy 证书装成系统证书。没有 root 就停止，并告诉我继续需要 root 或改用其他方案。
4. 确认手机/模拟器已安装并登录夸克 App。

【抓包环境】
1. 在电脑临时目录创建抓包工作目录，例如 Windows 使用 %TEMP%/quark_capture，macOS/Linux 使用 ~/quark_capture。
2. 安装并启动 mitmproxy（mitmdump），监听 127.0.0.1:9000；写一个只记录 drive-member.quark.cn 和 drive-m.quark.cn 请求的脚本，把完整 URL 追加到工作目录的 captured_urls.log。
3. 生成 mitmproxy CA 证书，计算 Android 系统证书需要的 <hash>.0 文件名，安装到手机系统证书目录；安装前记录变更，方便恢复。
4. 执行 adb reverse tcp:9000 tcp:9000。
5. 设置手机全局代理：adb shell settings put global http_proxy 127.0.0.1:9000。
6. 告诉我环境已就绪，让我在手机上打开“夸克 App → 我的 → 签到/领空间”，并停留几秒。

【抓取和产物】
1. 等待 captured_urls.log 出现包含 kps、sign、vcode 的 capacity/growth/info 或 act/growth/reward 请求。
2. 取最新的一条完整 URL，保存到电脑桌面文件：
   - Windows: C:/Users/你的用户名/Desktop/quark_sign_params.txt
   - macOS/Linux: ~/Desktop/quark_sign_params.txt
3. 文件内容格式：
   完整URL=...
   kps=...
   sign=...
   vcode=...
4. 保存后只告诉我文件路径和“抓取成功”，不要在聊天里直接打印 kps、sign、vcode。

【抓完后必须恢复环境】
1. 清除手机全局代理：adb shell settings put global http_proxy :0
2. 移除反向隧道：adb reverse --remove tcp:9000
3. 停止 mitmdump 进程。
4. 从手机系统证书目录移除刚才安装的 mitmproxy 证书；如果不能安全移除，告诉我并让我重启手机。
5. 断开 ADB 连接；如果之前开启了无线 ADB，关闭相关设置。
6. 删除工作目录里的脚本、日志、证书私钥等临时文件，只保留桌面上的 quark_sign_params.txt。
7. 最后逐项确认：代理已清、反向隧道已移除、mitmdump 已停止、证书已移除、ADB 已断开、临时文件已删除。

【安全要求】
- 不要安装来源不明的软件，不要修改与抓包无关的文件。
- 遇到没有 root、证书校验失败、USB 调试未授权等情况，立即停止并告诉我原因。
- 不要把我的 kps/sign/vcode 发到聊天里，只写入桌面文件。`;

function openSignTut(){
  var t = $('tutTitle'), b = $('tutBody'), m = $('tutModal');
  if(!t || !b || !m) return;
  t.textContent = 'ADB 抓包教程';
  var html = '<div style="text-align:left;line-height:1.8;font-size:13px">'
    + '<div class="sign-tut-section"><b>前置条件</b>'
    + '<ul>'
    + '<li>Android 手机/模拟器（推荐 MuMu 模拟器）上已安装并登录夸克 App。</li>'
    + '<li>手机建议有 root；安装系统证书需要 root，没有 root 可能抓不到夸克。</li>'
    + '<li>手机开启开发者选项和 USB 调试，USB 连接电脑并授权。</li>'
    + '<li>电脑安装豆包桌面版（可执行命令的版本），并安装 adb。</li>'
    + '</ul></div>'
    + '<div class="sign-tut-section"><b>操作步骤</b><ol>'
    + '<li>手机连接电脑（模拟器确认 ADB 已开启），先在终端执行 <b>adb devices</b>，确认设备在线。</li>'
    + '<li>在豆包新建对话，把下面的提示词完整发给豆包。</li>'
    + '<li>按豆包提示，在手机上打开「夸克 App → 我的 → 签到/领空间」，停留几秒。</li>'
    + '<li>豆包抓完后会把参数保存到电脑桌面 <b>quark_sign_params.txt</b>，并自动恢复代理、证书等环境。</li>'
    + '<li>回到本页面，把文件内容粘贴到下方「签到参数」输入框，点「验证并添加」。</li>'
    + '</ol></div>'
    + '<div class="sign-tut-head"><b>给豆包的提示词</b>'
    + '<button class="btn primary" id="signTutCopy">复制提示词</button></div>'
    + '<pre class="sign-tut-prompt">' + esc(SIGN_TUT_PROMPT) + '</pre>'
    + '<div class="sign-tut-section" style="margin-top:12px"><b>抓完之后把数据放在哪里</b><br>'
    + '打开桌面上的 <b>quark_sign_params.txt</b>，把完整 URL 或 kps/sign/vcode 复制到'
    + '「添加签到账号」的「签到参数」输入框，点「验证并添加」。</div>'
    + '<div class="sign-tut-note">如果豆包提示没有 root 或证书校验失败，先不要继续；'
    + '需要换有 root 的手机/模拟器，或改用 Reqable 手动抓包。</div>'
    + '</div>';
  b.innerHTML = html;
  var copy = document.getElementById('signTutCopy');
  if(copy) copy.onclick = function(){ copyTextValue(SIGN_TUT_PROMPT, '提示词已复制'); };
  m.classList.add('active');
  if(typeof bindFloatFocus === 'function') bindFloatFocus(m);
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
}

function showSignAddForm(){
  var host = signEl('signDetail');
  if(!host) return;
  SIGN.detail = null;
  host.innerHTML = '<div class="sign-detail-head">'
    + '<div><div class="sign-detail-name">添加签到账号</div>'
    + '<div class="sign-detail-status">手机 App 抓包获取参数</div></div>'
    + '<div class="sign-actions"><button class="btn danger" id="signTutBtn">如何获取参数</button></div>'
    + '</div>'
    + '<div class="sign-form">'
    + '<label>备注名（可选）</label>'
    + '<input id="signAddName" type="text" placeholder="不填自动使用「账号 N」">'
    + '<label>签到参数</label>'
    + '<textarea id="signAddText" rows="5" placeholder="粘贴完整请求 URL，或 kps=...&amp;sign=...&amp;vcode=..."></textarea>'
    + '<div class="sign-form-actions">'
    + '<button class="btn" id="signAddCancel">取消</button>'
    + '<button class="btn primary" id="signAddSave">验证并添加</button>'
    + '</div></div>';
  var cancel = signEl('signAddCancel');
  if(cancel) cancel.onclick = function(){
    var id = SIGN.selected || (SIGN.accounts[0] && SIGN.accounts[0].id);
    if(id) loadSignDetail(id); else renderSignEmpty();
  };
  var save = signEl('signAddSave');
  if(save) save.onclick = saveSignAdd;
  var tut = signEl('signTutBtn');
  if(tut) tut.onclick = openSignTut;
}

function saveSignAdd(){
  var nameEl = signEl('signAddName');
  var textEl = signEl('signAddText');
  var btn = signEl('signAddSave');
  var text = (textEl && textEl.value || '').trim();
  if(!text){ showToast('请先粘贴签到参数', 'warning'); return; }
  btn.disabled = true;
  btn.textContent = '验证中…';
  _signFetch('api/drive/quark/sign/accounts', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({name: (nameEl && nameEl.value || '').trim(), text: text})
  }).then(function(res){
    btn.disabled = false;
    btn.textContent = '验证并添加';
    if(!res.ok){ showToast(_signErrMsg(res), 'danger'); return; }
    var id = res.d && res.d.account && res.d.account.id;
    showToast('账号已添加', 'success');
    SIGN.selected = id || null;
    loadSignAccounts(id);
    loadSummary();
  }).catch(function(e){
    btn.disabled = false;
    btn.textContent = '验证并添加';
    showToast('请求失败：' + e, 'danger');
  });
}

function showSignParamForm(mode, a){
  var host = signEl('signDetail');
  if(!host) return;
  if(!a){ a = (SIGN.detail && SIGN.detail.account) || {}; }
  var title = '更新「' + esc(a.name || '') + '」的参数';
  host.innerHTML = '<div class="sign-detail-head"><div>'
    + '<div class="sign-detail-name">' + title + '</div>'
    + '<div class="sign-detail-status">重新抓包后粘贴，验证通过才替换</div></div></div>'
    + '<div class="sign-form">'
    + '<label>签到参数</label>'
    + '<textarea id="signParamText" rows="5" placeholder="粘贴完整请求 URL，或 kps=...&amp;sign=...&amp;vcode=..."></textarea>'
    + '<div class="sign-form-actions">'
    + '<button class="btn" id="signParamCancel">取消</button>'
    + '<button class="btn primary" id="signParamSave">保存并验证</button>'
    + '</div></div>';
  var cancel = signEl('signParamCancel');
  if(cancel) cancel.onclick = function(){
    if(a && a.id) loadSignDetail(a.id); else renderSignEmpty();
  };
  var save = signEl('signParamSave');
  if(save) save.onclick = function(){
    var textEl = signEl('signParamText');
    var text = (textEl && textEl.value || '').trim();
    if(!text){ showToast('请先粘贴签到参数', 'warning'); return; }
    save.disabled = true;
    save.textContent = '验证中…';
    _signFetch('api/drive/quark/sign/account/' + encodeURIComponent(a.id), {
      method: 'PATCH',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text: text})
    }).then(function(res){
      save.disabled = false;
      save.textContent = '保存并验证';
      if(!res.ok){ showToast(_signErrMsg(res), 'danger'); return; }
      showToast('参数已更新', 'success');
      SIGN.detail = res.d || {};
      loadSignAccounts(a.id);
      loadSummary();
    }).catch(function(e){
      save.disabled = false;
      save.textContent = '保存并验证';
      showToast('请求失败：' + e, 'danger');
    });
  };
}

function renameSignAccount(a){
  signAskInput({
    title: '重命名账号',
    label: '备注名',
    value: a.name || '',
    placeholder: '例如：主号、备用号',
    okText: '保存'
  }).then(function(name){
    if(!name) return;
    _signFetch('api/drive/quark/sign/account/' + encodeURIComponent(a.id), {
      method: 'PATCH',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: name})
    }).then(function(res){
      if(!res.ok){ showToast(_signErrMsg(res), 'danger'); return; }
      showToast('已重命名', 'success');
      loadSignAccounts(a.id);
    }).catch(function(e){ showToast('请求失败：' + e, 'danger'); });
  });
}

function deleteSignAccount(a){
  signConfirm('确定删除「' + esc(a.name || '未命名') + '」吗？<br>'
    + '<span style="font-size:12px;color:#999">删除后该账号不再自动签到，参数同时清除。</span>',
    {title: '删除签到账号', okText: '删除', okCls: 'danger', cancelText: '取消'}
  ).then(function(yes){
    if(!yes) return;
    _signFetch('api/drive/quark/sign/account/' + encodeURIComponent(a.id), {method: 'DELETE'})
      .then(function(res){
        if(!res.ok){ showToast(_signErrMsg(res), 'danger'); return; }
        showToast('已删除账号', 'success');
        SIGN.selected = null;
        SIGN.detail = null;
        loadSignAccounts();
        loadSummary();
      }).catch(function(e){ showToast('请求失败：' + e, 'danger'); });
  });
}

function signNow(id){
  var btn = signEl('signNowBtn');
  if(btn){ btn.disabled = true; btn.textContent = '签到中…'; }
  _signFetch('api/drive/quark/sign/account/' + encodeURIComponent(id) + '/sign', {method: 'POST'})
    .then(function(res){
      if(!res.ok){
        showToast(_signErrMsg(res), 'danger');
        loadSignDetail(id);
        return;
      }
      var d = res.d || {};
      var msg = d.already ? '今日已签到' : ('签到成功' + (d.reward ? ' +' + fmtSize(d.reward) : ''));
      showToast(msg, 'success');
      SIGN.detail = d;
      renderSignDetail();
      loadSignAccounts(id);
      loadSummary();
      watchSignStatus();
    })
    .catch(function(e){
      showToast('请求失败：' + e, 'danger');
      if(btn){ btn.disabled = false; btn.textContent = '立即签到'; }
    });
}

var _signStamp = null;
function watchSignStatus(){
  if(document.hidden) return;
  fetch('api/drive/quark/sign/badge')
    .then(function(r){ return r.json(); })
    .then(function(d){
      var stamp = Number(d && d.stamp || 0);
      if(_signStamp !== null && stamp && stamp !== _signStamp){ loadSummary(); }
      _signStamp = stamp;
      var btn = document.querySelector('.block-sign');
      if(btn) btn.classList.toggle('alert', !!(d && d.alert));
    })
    .catch(function(){});
}
setInterval(watchSignStatus, 30000);
setTimeout(watchSignStatus, 5000);
document.addEventListener('visibilitychange', function(){
  if(!document.hidden) watchSignStatus();
});

function onBlockClick(b){
  if(b.type === 'search'){
    if(typeof window.openSearchPanel === 'function') window.openSearchPanel();
    return;
  }
  if(b.type === 'drive'){
    if(b.status !== 'ok'){
      var t = b.drive_type || (b.type !== 'drive' ? b.type : b.id);
      if(t === 'quark' || t === '115'){ showToast('请先登录 ' + b.name, 'warning'); openLogin(t, b.id); }
      else if(t === 'guangya'){ showToast('请先登录 ' + b.name, 'warning'); openGuangYaLogin(b); }
      else if(t === 'cloud189'){ showToast('请先登录 ' + b.name, 'warning'); openCloud189Settings(b); }
      else if(t === 'alipan'){ showToast('请先登录 ' + b.name, 'warning'); openAliyunSettings(b); }
      else { openDriveSettings(b); }
      return;
    }
    openFilesModal(b.id);
    return;
  }
  if(b.type === 'feature'){
    showToast('转存下载模块尚未开发（P4 起）', 'warning');
  }
}

var _pollTimer = null;

function openLogin(drive, aid){
  aid = aid || drive;
  if(drive === 'cloud189'){
    loadCloud189QR(aid);
    return;
  }
  if(drive === '115'){
    qrDialogOpen('登录115网盘', '正在获取二维码…', {drive:'115', aid:aid});
    load115QR(aid);
    return;
  }
  if(drive === 'alipan'){
    qrDialogOpen('登录阿里云盘', '正在获取二维码…', {drive:'alipan', aid:aid});
    loadAliyunQR(aid);
    return;
  }
  if(drive !== 'quark'){
    showToast('该网盘登录方式尚未实现', 'warning');
    return;
  }
  loadQuarkQR(aid);
}

function loadQuarkQR(aid){
  aid = aid || 'quark';
  qrDialogOpen('登录夸克网盘', '正在获取二维码…', {aid:aid});
  var box = $('qrBox');
  if(box){ box.classList.remove('qr-failed'); box.innerHTML = ''; }
  fetch('api/login/quark/qrcode?aid=' + encodeURIComponent(aid), {method:'POST'})
    .then(function(r){ return r.json(); })
    .then(function(d){
      if(!d || !d.qr_token){
        qrBoxFail('二维码获取失败，点击刷新', function(){ loadQuarkQR(aid); });
        return;
      }
      var box2 = $('qrBox');
      if(box2){ box2.classList.remove('qr-failed'); box2.innerHTML = ''; }
      renderQR($('qrBox'), d.qr_image);
      var tip = $('qrTip');
      if(tip) tip.textContent = '请用夸克 App 扫码登录…';
      pollQR(d.qr_token, aid);
    })
    .catch(function(){ qrBoxFail('二维码获取失败，点击刷新', function(){ loadQuarkQR(aid); }); });
}

/* 打开二维码弹窗：隐藏"确认"，只留"关闭"（必须手动绑事件） */
function _resetConfirmBoxStyles(){
  var mask = $('confirmActionModal');
  if(mask) mask.classList.remove('task-float');
  var box = mask ? mask.querySelector('.modal') : null;
  if(box) box.classList.remove('modal-tall', 'modal-fixed', 'modal-share');
  var cancel = $('confirmActionCancelBtn');
  if(cancel) cancel.style.display = '';
}

function qrDialogOpen(title, tip, opts){
  opts = opts || {};
  var _cm2 = $('confirmActionModal');
  _resetConfirmBoxStyles();
  $('confirmActionTitle').textContent = title || '登录夸克网盘';
  $('confirmActionMsg').innerHTML =
    '<div style="text-align:center">'
    + '<div id="qrReason" style="display:none;margin-bottom:10px;padding:8px 10px;'
    + 'border-radius:8px;background:#fff7e6;border:1px solid #ffd591;'
    + 'color:#874d00;font-size:12.5px;text-align:left;line-height:1.6"></div>'
    + '<div id="qrBox" style="display:flex;justify-content:center;margin-bottom:12px"></div>'
    + '<div id="qrTip" style="font-size:13px">' + esc(tip || '请用夸克 App 扫码登录…') + '</div>'
    + '</div>';
  var ok = $('confirmActionOkBtn');
  var cancel = $('confirmActionCancelBtn');
  ok.style.display = 'none';
  ok.onclick = null;
  if(cancel){ cancel.textContent = '关闭'; cancel.onclick = function(){ qrDialogClose(); }; }
  resetConfirmModalPos();
  var extra = $('confirmActionExtra');
  if(opts.drive === '115'){
    extra.style.display = 'none';
    extra.innerHTML = '';
    fetch('api/drive/' + encodeURIComponent(opts.aid || '115') + '/status', {cache: 'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(d){
        var cm = $('confirmActionModal');
        if(!d || !d.status || !cm || !cm.classList.contains('active')) return;
        if(d.status.ok){
          extra.style.display = '';
          extra.innerHTML = '<button class="btn" id="qrLogoutBtn" style="color:#ff4d4f;border-color:#ffccc7">删除网盘</button>';
          var b = $('qrLogoutBtn');
          if(b) b.onclick = function(){ qrLogout115(opts.aid); };
          return;
        }
        /* 登录失效时把真实原因带出来（例如「该账号于20:10在115生活_网页端扫描登录」） */
        var reason = String(d.status.reason || '').trim();
        var el = $('qrReason');
        if(el && reason){
          el.textContent = '原来的登录已失效：' + reason;
          el.style.display = '';
        }
      })
      .catch(function(){});
  } else {
    extra.style.display = 'none';
    extra.innerHTML = '';
  }
  var _qcm = $('confirmActionModal');
  _qcm.classList.add('active');
  bindFloatFocus(_qcm);
  bringFloatFront(_qcm);
  var _x = _qcm.querySelector('.modal-x');
  if(_x) _x.onclick = function(ev){ ev.stopPropagation(); qrDialogClose(); };
}

function qrDialogClose(){
  stopPoll();
  $('confirmActionModal').classList.remove('active');
  var ok = $('confirmActionOkBtn');
  var cancel = $('confirmActionCancelBtn');
  ok.style.display = '';
  ok.onclick = null;
  if(cancel) cancel.onclick = null;
  if(cancel) cancel.textContent = '取消';
  var extra = $('confirmActionExtra');
  if(extra){ extra.style.display = 'none'; extra.innerHTML = ''; }
  var _cm = $('confirmActionModal');
  var _x = _cm && _cm.querySelector('.modal-x');
  if(_x) _x.onclick = function(ev){
    ev.stopPropagation();
    if(_cm) _cm.classList.remove('active');
  };
}

function qrLogout115(aid){
  stopPoll();
  qrDialogClose();
  /* 与「删除网盘」语义一致：删除整个 115 账号 */
  logoutFromHome({id: aid || '115', drive_type: '115', name: '115网盘'});
}

function load115QR(aid){
  aid = aid || '115';
  var box = $('qrBox');
  if(box){ box.classList.remove('qr-failed'); box.innerHTML = ''; }
  var tip = $('qrTip');
  if(tip) tip.textContent = '正在获取二维码…';
  fetch('api/login/115/qrcode?aid=' + encodeURIComponent(aid), {method:'POST'})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      if(!res.ok){
        qrBoxFail('二维码获取失败，点击刷新', function(){ load115QR(aid); });
        return;
      }
      var d = res.d || {};
      var box2 = $('qrBox');
      if(box2){ box2.classList.remove('qr-failed'); box2.innerHTML = ''; }
      renderQR($('qrBox'), d.qr_image);
      var tip2 = $('qrTip');
      if(tip2) tip2.textContent = '请用 115 App 扫码登录…';
      pollQR115(d.uid, d.time, d.sign, aid);
    })
    .catch(function(){ qrBoxFail('二维码获取失败，点击刷新', function(){ load115QR(aid); }); });
}

function qrBoxFail(text, onRefresh){
  stopPoll();
  var tip = $('qrTip');
  if(tip) tip.textContent = text || '二维码已过期，请刷新后再试';
  var box = $('qrBox');
  if(!box) return;
  box.classList.add('qr-failed');
  var ov = box.querySelector('.qr-refresh');
  if(!ov){
    ov = document.createElement('div');
    ov.className = 'qr-refresh';
    ov.textContent = '点击刷新';
    box.appendChild(ov);
  }
  ov.onclick = function(ev){
    ev.stopPropagation();
    if(typeof onRefresh === 'function') onRefresh();
  };
}

function stopPoll(){
  if(_pollTimer){ clearInterval(_pollTimer); clearTimeout(_pollTimer); _pollTimer = null; }
}

function pollQR(token, aid){
  stopPoll();
  var url = 'api/login/quark/poll?qr_token=' + encodeURIComponent(token)
    + '&aid=' + encodeURIComponent(aid || 'quark');
  _pollTimer = setInterval(function(){
    if(!$('confirmActionModal').classList.contains('active')){ stopPoll(); return; }
    fetch(url)
      .then(function(r){ return r.json(); })
      .then(function(d){
        if(!$('confirmActionModal').classList.contains('active')){ stopPoll(); return; }
        var tip = $('qrTip');
        if(d.status === 'confirmed'){
          stopPoll();
          qrDialogClose();
          showToast('夸克登录成功' + (d.account ? '：' + d.account : ''), 'success');
          loadSummary();
        } else if(d.status === 'scanned'){
          if(tip) tip.textContent = '已扫码，请在手机上确认…';
        } else if(d.status === 'expired'){
          qrBoxFail('二维码已过期，请刷新后再试', function(){ loadQuarkQR(aid); });
        }
      })
      .catch(function(){});
  }, 1500);
}

function loadCloud189QR(aid){
  aid = aid || 'cloud189';
  qrDialogOpen('登录天翼云盘', '正在获取二维码…');
  var box = $('qrBox');
  if(box){ box.classList.remove('qr-failed'); box.innerHTML = ''; }
  fetch('api/login/cloud189/qrcode?aid=' + encodeURIComponent(aid), {method:'POST'})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      if(!res.ok){ qrBoxFail('二维码获取失败，点击刷新', function(){ loadCloud189QR(aid); }); return; }
      var d = res.d || {};
      var box2 = $('qrBox');
      if(box2){ box2.classList.remove('qr-failed'); box2.innerHTML = ''; }
      renderQR($('qrBox'), d.qr_image);
      var tip = $('qrTip');
      if(tip) tip.textContent = '请用天翼云盘 App 扫码登录…';
      pollQR189(d.handle, aid);
    })
    .catch(function(){ qrBoxFail('二维码获取失败，点击刷新', function(){ loadCloud189QR(aid); }); });
}

function pollQR189(handle, aid){
  aid = aid || 'cloud189';
  stopPoll();
  var fails = 0;
  _pollTimer = setInterval(function(){
    if(!$('confirmActionModal').classList.contains('active')){ stopPoll(); return; }
    fetch('api/login/cloud189/qrcode/poll?aid=' + encodeURIComponent(aid), {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify({handle: handle})})
      .then(function(r){ return r.json(); })
      .then(function(d){
        if(!$('confirmActionModal').classList.contains('active')){ stopPoll(); return; }
        var tip = $('qrTip');
        var st = d && d.status;
        if(st === 'confirmed'){
          stopPoll();
          qrDialogClose();
          showToast('天翼云盘登录成功' + (d.account ? '：' + d.account : ''), 'success');
          loadSummary();
        } else if(st === 'scanned'){
          fails = 0;
          if(tip) tip.textContent = '已扫码，请在手机上确认…';
        } else if(st === 'expired'){
          qrBoxFail('二维码已过期，请刷新后再试', function(){ loadCloud189QR(aid); });
        } else if(st === 'waiting'){
          fails = 0;
        } else {
          fails++;
          if(fails >= 3) qrBoxFail('天翼二维码服务连接失败，点击刷新', function(){ loadCloud189QR(aid); });
        }
      })
      .catch(function(){
        fails++;
        if(fails >= 3) qrBoxFail('天翼二维码服务连接失败，点击刷新', function(){ loadCloud189QR(aid); });
      });
  }, 1500);
}

function pollQR115(uid, t, sign, aid){
  stopPoll();
  var fails = 0;
  var url = 'api/login/115/poll?uid=' + encodeURIComponent(uid)
    + '&time=' + encodeURIComponent(t) + '&sign=' + encodeURIComponent(sign)
    + '&aid=' + encodeURIComponent(aid || '115');
  _pollTimer = setInterval(function(){
    if(!$('confirmActionModal').classList.contains('active')){ stopPoll(); return; }
    fetch(url)
      .then(function(r){ return r.json(); })
      .then(function(d){
        if(!$('confirmActionModal').classList.contains('active')){ stopPoll(); return; }
        var tip = $('qrTip');
        var st = Number(d && d.status);
        if(isNaN(st) || st === -3){
          fails++;
          if(fails >= 3){
            qrBoxFail('115 二维码服务连接超时，点击刷新', function(){ load115QR(aid); });
          } else if(tip){
            tip.textContent = '115 二维码状态查询失败，重试中…';
          }
          return;
        }
        fails = 0;
        if(st === 2){
          stopPoll();
          fetch('api/login/115/qrcode/login?aid=' + encodeURIComponent(aid || '115'), {
            method:'POST', headers:{'Content-Type':'application/json'},
            body: JSON.stringify({uid: uid})
          })
            .then(function(r){ return r.json().then(function(x){ return {ok:r.ok, d:x}; }); })
            .then(function(res){
              if(!res.ok){
                var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '登录失败';
                showToast(String(m), 'danger');
                return;
              }
              qrDialogClose();
              showToast('115 登录成功' + (res.d.account ? '：' + res.d.account : ''), 'success');
              loadSummary();
            })
            .catch(function(e){ showToast('登录失败：' + e, 'danger'); });
        } else if(st === 1){
          if(tip) tip.textContent = '已扫码，请在手机上确认…';
        } else if(st === -1){
          qrBoxFail('二维码已过期，请刷新后再试', function(){ load115QR(aid); });
        } else if(st === -2){
          stopPoll();
          if(tip) tip.textContent = '已取消登录';
        }
      })
      .catch(function(){
        fails++;
        if(fails >= 3){
          qrBoxFail('115 二维码服务连接失败，点击刷新', function(){ load115QR(aid); });
        }
      });
  }, 1500);
}

function renderQR(host, url){
  var img = document.createElement('img');
  img.width = 200; img.height = 200;
  img.alt = '二维码';
  img.src = url;
  host.appendChild(img);
}



function openCloud189Settings(b){
  var _mseq = ++HOME_MODAL_SEQ;
  var DID = (b && b.id) || 'cloud189';
  var _cm = $('confirmActionModal');
  _resetConfirmBoxStyles();
  $('confirmActionTitle').textContent = '登录天翼云盘';
  var state = {view: 'choose', loginId: '', mobile: '', captcha: '', phone: ''};

  function bindCommon(){
    var ok = $('confirmActionOkBtn');
    if(ok){ ok.style.display = 'none'; ok.onclick = null; ok.disabled = false; }
    var cancel = $('confirmActionCancelBtn');
    if(cancel) cancel.style.display = 'none';
    var extra = $('confirmActionExtra');
    extra.style.display = '';
    extra.innerHTML = '';
  }

  function setFooter(okText, okHandler, backView){
    var ok = $('confirmActionOkBtn');
    if(ok){
      ok.style.display = '';
      ok.disabled = false;
      ok.textContent = okText;
      ok.className = 'btn primary';
      ok.onclick = okHandler;
    }
    var extra = $('confirmActionExtra');
    if(backView){
      extra.innerHTML = '<button class="btn" id="c189BackStep">返回</button>';
      $('c189BackStep').onclick = function(){ state.view = backView; render(); };
    } else {
      extra.innerHTML = '<button class="btn" id="c189Logout" style="color:#ff4d4f;border-color:#ffccc7">删除网盘</button>';
      $('c189Logout').onclick = function(){ logoutFromHome(b); };
    }
    extra.style.display = 'flex';
    extra.style.alignItems = 'center';
  }

  function handleLoginState(d){
    if(d.status === 'ok'){
      resetHomeModal();
      showToast('天翼云盘登录成功' + (d.account ? '：' + d.account : ''), 'success');
      loadSummary();
      return;
    }
    if(d.status === 'need_captcha'){
      state.view = 'sms_captcha';
      state.loginId = d.login_id || '';
      state.captcha = d.captcha_image || '';
      render();
      if(!state.captcha) showToast('图形验证码获取失败', 'danger');
      return;
    }
    if(d.status === 'need_sms'){
      state.loginId = d.login_id || '';
      state.mobile = d.mobile || '';
      if(state.view !== 'sms'){ state.view = 'sms'; render(); }
      var tip = $('c189Tip');
      if(tip) tip.textContent = '验证码已发送，请查收短信';
      return;
    }
    if(d.status === 'need_web_verify'){
      confirmAction('短时间内发送了太多次验证码<br>请改用扫码登录',
        {title:'需要安全验证', okText:'去扫码登录', cancelText:'取消'})
        .then(function(yes){
          if(yes){ resetHomeModal(); openLogin('cloud189', DID); }
        });
      return;
    }
    showToast('登录状态异常', 'danger');
  }

  function post(url, body, btn){
    if(btn) btn.disabled = true;
    fetch(url, {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(body)})
      .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
      .then(function(res){
        if(btn) btn.disabled = false;
        if(!res.ok){
          var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '请求失败';
          showToast(String(m), 'danger'); return;
        }
        handleLoginState(res.d);
      })
      .catch(function(e){ if(btn) btn.disabled = false; showToast('请求失败：' + e, 'danger'); });
  }

  function render(){
    var html = '<div style="text-align:left">';
    if(state.view === 'choose'){
      var _isOk = b.status === 'ok';
      if(_isOk){
        html += '<div style="margin-bottom:12px;font-size:13px;color:#666">天翼云盘已登录'
          + (b.account ? '：<b>' + esc(String(b.account)) + '</b>' : '') + '</div>';
      }
      html += '<div class="login-tiles">'
        + '<button type="button" class="login-tile" id="c189ScanBtn">'
        + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
        + '<rect x="3" y="3" width="7" height="7" rx="1.2"/><rect x="14" y="3" width="7" height="7" rx="1.2"/>'
        + '<rect x="3" y="14" width="7" height="7" rx="1.2"/><path d="M14 14h3v3h-3z"/>'
        + '<path d="M20 14.5v.01M14.5 20v.01M20 20v.01M17.5 17.5v.01"/></svg>'
        + '<span class="lt-title">' + (_isOk ? '重新扫码登录' : '扫码登录') + '</span>'
        + '<span class="lt-sub">用天翼云盘 App 扫码</span>'
        + '</button>'
        + '<button type="button" class="login-tile" id="c189SmsTab">'
        + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
        + '<rect x="6" y="2.5" width="12" height="19" rx="2.4"/><path d="M10.5 18.5h3"/>'
        + '<path d="M9 7h6M9 10.5h4"/></svg>'
        + '<span class="lt-title">' + (_isOk ? '重新验证码登录' : '验证码登录') + '</span>'
        + '<span class="lt-sub">手机号收短信验证</span>'
        + '</button></div>';
    } else if(state.view === 'sms'){
      html += '<div class="form-row"><label>手机号</label>'
        + '<input type="tel" id="c189Phone" value="' + esc(state.phone || '') + '" autocomplete="tel" style="width:100%;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px" placeholder="请输入手机号"></div>'
        + '<div class="form-row" style="margin-top:10px"><label>验证码</label>'
        + '<div style="display:flex;gap:8px">'
        + '<input type="text" id="c189Sms" autocomplete="one-time-code" style="flex:1;min-width:0;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px" placeholder="请输入验证码">'
        + '<button class="btn primary" id="c189SendSms" style="white-space:nowrap">获取验证码</button>'
        + '</div></div>'
        + '<div class="tr-hint" id="c189Tip" style="margin-top:8px"></div>';
    } else if(state.view === 'sms_captcha'){
      html += '<div class="form-row"><label>图形验证码</label>'
        + '<img src="' + state.captcha + '" style="display:block;max-width:240px;border:1px solid #eee;border-radius:8px;margin-bottom:10px">'
        + '<input id="c189Cap" style="width:100%;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px" placeholder="请输入图形验证码"></div>'
        + '<div class="tr-hint" style="margin-top:8px">请输入图中验证码，点右下角「发送短信验证码」</div>';
    }
    html += '</div>';
    $('confirmActionMsg').innerHTML = html;
    bindCommon();
    if(state.view === 'choose'){
      $('c189ScanBtn').onclick = function(){ resetHomeModal(); openLogin('cloud189', DID); };
      $('c189SmsTab').onclick = function(){ state.view = 'sms'; render(); };
      if(b.status === 'ok'){
        var extra = $('confirmActionExtra');
        extra.style.display = '';
        extra.innerHTML = '<button class="btn" id="c189Logout" style="color:#ff4d4f;border-color:#ffccc7">删除网盘</button>';
        $('c189Logout').onclick = function(){ logoutFromHome(b); };
      }
      var cancel = $('confirmActionCancelBtn');
      if(cancel){
        cancel.style.display = '';
        cancel.textContent = '关闭';
        cancel.onclick = function(){ resetHomeModal(); };
      }
    } else if(state.view === 'sms'){
      $('c189SendSms').onclick = function(){
        var p = (($('c189Phone') || {}).value || '').trim();
        if(!/^1\d{10}$/.test(p)){ showToast('请输入 11 位手机号', 'warning'); return; }
        state.phone = p;
        post('api/login/cloud189/sms/start?aid=' + encodeURIComponent(DID), {phone: p}, this);
      };
      setFooter('登录', function(){
        var code = (($('c189Sms') || {}).value || '').trim();
        if(!state.loginId){ showToast('请先获取验证码', 'warning'); return; }
        if(!code){ showToast('请输入验证码', 'warning'); return; }
        post('api/login/cloud189/sms/verify?aid=' + encodeURIComponent(DID), {login_id: state.loginId, code: code}, $('confirmActionOkBtn'));
      }, 'choose');
    } else if(state.view === 'sms_captcha'){
      setFooter('发送短信验证码', function(){
        var code = (($('c189Cap') || {}).value || '').trim();
        if(!code){ showToast('请输入图形验证码', 'warning'); return; }
        post('api/login/cloud189/sms/send?aid=' + encodeURIComponent(DID), {login_id: state.loginId, code: code}, $('confirmActionOkBtn'));
      }, 'sms');
    }
  }

  resetConfirmModalPos();
  $('confirmActionModal').classList.add('active');
  bindFloatFocus($('confirmActionModal'));
  bringFloatFront($('confirmActionModal'));
  render();
}

function openAliyunSettings(b){
  var DID = (b && b.id) || 'alipan';
  b = b || {id:'alipan', name:'阿里云盘', status:'need_login'};
  /* 未登录：直接弹扫码，不再有 Token 导入入口 */
  if(b.status !== 'ok'){ openLogin('alipan', DID); return; }
  _resetConfirmBoxStyles();
  $('confirmActionTitle').textContent = '阿里云盘';
  var acc = b.account || b.nickname || '';
  $('confirmActionMsg').innerHTML =
    '<div style="text-align:left">'
    + '<div style="margin-bottom:12px;font-size:13px;color:#666">阿里云盘已登录'
    + (acc ? '：<b>' + esc(String(acc)) + '</b>' : '') + '</div>'
    + '<div class="login-tiles" style="grid-template-columns:1fr">'
    + '<button type="button" class="login-tile" id="aliRelogin">'
    + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
    + '<rect x="3" y="3" width="7" height="7" rx="1.2"/><rect x="14" y="3" width="7" height="7" rx="1.2"/>'
    + '<rect x="3" y="14" width="7" height="7" rx="1.2"/><path d="M14 14h3v3h-3z"/>'
    + '<path d="M20 14.5v.01M14.5 20v.01M20 20v.01M17.5 17.5v.01"/></svg>'
    + '<span class="lt-title">重新扫码登录</span>'
    + '<span class="lt-sub">用阿里云盘 App 扫码</span>'
    + '</button>'
    + '</div>'
    + '</div>';
  var ok = $('confirmActionOkBtn'), cancel = $('confirmActionCancelBtn');
  ok.style.display = 'none';
  ok.onclick = null;
  /* 关闭时顺手清掉底部“退出登录”，避免残留到下一个确认弹窗 */
  function _closeAli(){
    var ex = $('confirmActionExtra');
    if(ex){ ex.style.display = 'none'; ex.innerHTML = ''; }
    resetHomeModal();
  }
  if(cancel){ cancel.textContent = '关闭'; cancel.onclick = _closeAli; }
  var extra = $('confirmActionExtra');
  extra.style.display = '';
  extra.innerHTML = '<button class="btn" id="aliLogout" style="color:#ff4d4f;border-color:#ffccc7">删除网盘</button>';
  $('aliLogout').onclick = function(){ logoutFromHome({id:DID, name:'阿里云盘', account: acc}); };
  $('aliRelogin').onclick = function(){
    /* 重新登录不先退出：直接扫码，成功后新 token 覆盖旧 token */
    resetHomeModal();
    openLogin('alipan', DID);
  };
  resetConfirmModalPos();
  $('confirmActionModal').classList.add('active');
  bindFloatFocus($('confirmActionModal'));
  bringFloatFront($('confirmActionModal'));
  var _x = $('confirmActionModal').querySelector('.modal-x');
  if(_x) _x.onclick = function(ev){ ev.stopPropagation(); _closeAli(); };
}

function loadAliyunQR(aid){
  aid = aid || 'alipan';
  qrDialogOpen('登录阿里云盘', '正在获取二维码…');
  var box = $('qrBox');
  if(box){ box.classList.remove('qr-failed'); box.innerHTML = ''; }
  fetch('api/login/alipan/qrcode?aid=' + encodeURIComponent(aid), {method:'POST'})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      if(!res.ok){ qrBoxFail('二维码获取失败，点击刷新', function(){ loadAliyunQR(aid); }); return; }
      var d = res.d || {};
      var box2 = $('qrBox');
      if(box2){ box2.classList.remove('qr-failed'); box2.innerHTML = ''; }
      renderQR($('qrBox'), d.qr_image);
      var tip = $('qrTip');
      if(tip) tip.textContent = '请用阿里云盘 App 扫码登录…';
      pollAliyunQR(d.qr_token, aid);
    })
    .catch(function(){ qrBoxFail('二维码获取失败，点击刷新', function(){ loadAliyunQR(aid); }); });
}

function pollAliyunQR(token, aid){
  aid = aid || 'alipan';
  stopPoll();
  var fails = 0;
  var url = 'api/login/alipan/qrcode/poll?qr_token=' + encodeURIComponent(token) + '&aid=' + encodeURIComponent(aid);
  _pollTimer = setInterval(function(){
    if(!$('confirmActionModal').classList.contains('active')){ stopPoll(); return; }
    fetch(url)
      .then(function(r){ return r.json(); })
      .then(function(d){
        if(!$('confirmActionModal').classList.contains('active')){ stopPoll(); return; }
        var tip = $('qrTip');
        var st = d && d.status;
        if(st === 'confirmed'){
          stopPoll();
          qrDialogClose();
          showToast('阿里云盘登录成功' + (d.account ? '：' + d.account : ''), 'success');
          loadSummary();
        } else if(st === 'scanned'){
          fails = 0;
          if(tip) tip.textContent = '已扫码，请在手机上确认…';
        } else if(st === 'expired' || st === 'canceled'){
          qrBoxFail('二维码已过期，点击刷新', function(){ loadAliyunQR(aid); });
        } else if(st === 'waiting'){
          fails = 0;
          if(tip) tip.textContent = '等待扫码或手机端确认…';
        } else {
          fails++;
          if(fails >= 3) qrBoxFail('阿里云盘二维码服务连接失败，点击刷新', function(){ loadAliyunQR(aid); });
        }
      })
      .catch(function(){
        fails++;
        if(fails >= 3) qrBoxFail('阿里云盘二维码服务连接失败，点击刷新', function(){ loadAliyunQR(aid); });
      });
  }, 1500);
}

function open115Settings(b){
  var DID = (b && b.id) || '115';
  _resetConfirmBoxStyles();
  $('confirmActionTitle').textContent = '115 网盘';
  var html = '<div style="text-align:left">'
    + '<div style="margin-bottom:12px;font-size:13px;color:#666">115 网盘已登录'
    + (b.account ? '：<b>' + esc(String(b.account)) + '</b>' : '') + '</div>'
    + '<div class="login-tiles" style="grid-template-columns:1fr">'
    + '<button type="button" class="login-tile" id="p115Relogin">'
    + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
    + '<rect x="3" y="3" width="7" height="7" rx="1.2"/><rect x="14" y="3" width="7" height="7" rx="1.2"/>'
    + '<rect x="3" y="14" width="7" height="7" rx="1.2"/><path d="M14 14h3v3h-3z"/>'
    + '<path d="M20 14.5v.01M14.5 20v.01M20 20v.01M17.5 17.5v.01"/></svg>'
    + '<span class="lt-title">重新登录</span>'
    + '<span class="lt-sub">扫码重新登录 115 网盘</span>'
    + '</button>'
    + '</div>'
    + '</div>';
  $('confirmActionMsg').innerHTML = html;
  var ok = $('confirmActionOkBtn'), cancel = $('confirmActionCancelBtn');
  ok.style.display = 'none'; ok.onclick = null;
  if(cancel){ cancel.style.display = ''; cancel.textContent = '关闭'; cancel.onclick = function(){ resetHomeModal(); }; }
  var extra = $('confirmActionExtra');
  extra.style.display = '';
  extra.innerHTML = '<button class="btn" id="p115Logout" style="color:#ff4d4f;border-color:#ffccc7">删除网盘</button>';
  $('p115Logout').onclick = function(){ logoutFromHome(b); };
  resetConfirmModalPos();
  $('confirmActionModal').classList.add('active');
  bindFloatFocus($('confirmActionModal'));
  bringFloatFront($('confirmActionModal'));
  $('p115Relogin').onclick = function(){ resetHomeModal(); openLogin('115', DID); };
}

function openBaiduSettings(b){
  var DID = (b && b.id) || 'baidu';
  _resetConfirmBoxStyles();
  $('confirmActionTitle').textContent = '百度网盘';
  var logged = b.status === 'ok';
  var html = '<div style="text-align:left">';
  if(logged){
    html += '<div style="margin-bottom:12px;font-size:13px;color:#666">百度网盘已登录'
      + (b.account ? '：<b>' + esc(String(b.account)) + '</b>' : '') + '</div>';
  }
  html += '<div class="login-tiles">'
    + '<button type="button" class="login-tile" id="bdAuthBtn">'
    + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
    + '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/></svg>'
    + '<span class="lt-title">' + (logged ? '重新授权' : '授权登录') + '</span>'
    + '<span class="lt-sub">百度页面登录 自动保存</span>'
    + '</button>'
    + '<button type="button" class="login-tile" id="bdScanBtn">'
    + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
    + '<rect x="3" y="3" width="7" height="7" rx="1.2"/><rect x="14" y="3" width="7" height="7" rx="1.2"/>'
    + '<rect x="3" y="14" width="7" height="7" rx="1.2"/><path d="M14 14h3v3h-3z"/>'
    + '<path d="M20 14.5v.01M14.5 20v.01M20 20v.01M17.5 17.5v.01"/></svg>'
    + '<span class="lt-title">' + (logged ? '重新扫码' : '网页扫码') + '</span>'
    + '<span class="lt-sub">' + (logged ? '扫码更新网页 Cookie' : '扫码获取网页 Cookie') + '</span>'
    + '</button>'
    + '</div>';
  html += '</div>';
  $('confirmActionMsg').innerHTML = html;
  var ok = $('confirmActionOkBtn'), cancel = $('confirmActionCancelBtn');
  ok.style.display = 'none'; ok.onclick = null;
  if(cancel){ cancel.style.display = ''; cancel.textContent = '关闭'; cancel.onclick = function(){ resetHomeModal(); }; }
  var extra = $('confirmActionExtra');
  if(logged){
    extra.style.display = '';
    extra.innerHTML = '<button class="btn" id="bdLogout" style="color:#ff4d4f;border-color:#ffccc7">删除网盘</button>';
    $('bdLogout').onclick = function(){ logoutFromHome(b); };
  } else {
    extra.style.display = 'none';
    extra.innerHTML = '';
  }
  resetConfirmModalPos();
  $('confirmActionModal').classList.add('active');
  bindFloatFocus($('confirmActionModal'));
  bringFloatFront($('confirmActionModal'));
  $('bdScanBtn').onclick = function(){ resetHomeModal(); openBaiduQRLogin(false, DID); };
  $('bdAuthBtn').onclick = function(){
    var btn = this; btn.disabled = true;
    fetch('api/login/baidu/auth_url?aid=' + encodeURIComponent(DID), {cache: 'no-store'})
      .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
      .then(function(res){
        btn.disabled = false;
        if(!res.ok || !res.d || !res.d.url || !res.d.session_id){
          var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '获取授权链接失败';
          showToast(String(m), 'danger'); return;
        }
        var w = window.open(res.d.url, 'baiduAuth',
          'width=980,height=760,menubar=no,toolbar=no,location=yes,resizable=yes,scrollbars=yes');
        var sid = res.d.session_id;
        if(window._bdAuthTimer){ clearInterval(window._bdAuthTimer); window._bdAuthTimer = null; }
        var tries = 0;
        window._bdAuthTimer = setInterval(function(){
          tries++;
          if(tries > 120){ clearInterval(window._bdAuthTimer); window._bdAuthTimer = null; return; }
          fetch('api/login/baidu/oauth/status?session_id=' + encodeURIComponent(sid)
              + '&aid=' + encodeURIComponent(DID), {cache: 'no-store'})
            .then(function(r){ return r.json(); })
            .then(function(d){
              if(!d) return;
              if(d.status === 'success'){
                clearInterval(window._bdAuthTimer); window._bdAuthTimer = null;
                try{ if(w && !w.closed) w.close(); }catch(e){}
                resetHomeModal();
                showToast('百度网盘授权成功' + (d.account ? '：' + d.account : ''), 'success');
                loadSummary();
              } else if(d.status === 'error'){
                clearInterval(window._bdAuthTimer); window._bdAuthTimer = null;
                showToast('授权失败：' + (d.message || '未知错误'), 'danger');
              }
            })
            .catch(function(){});
        }, 2000);
      })
      .catch(function(e){ btn.disabled = false; showToast('请求失败：' + e, 'danger'); });
  };
}

function openGuangYaLogin(b){
  var DID = (b && b.id) || 'guangya';
  var _cm = $('confirmActionModal');
  _resetConfirmBoxStyles();
  $('confirmActionTitle').textContent = '登录光鸭云盘';
  var gLogged = !!(b && b.status === 'ok');
  if(gLogged){
    /* 已登录：显示方块样式的重新登录，而不是直接铺开手机号表单 */
    $('confirmActionTitle').textContent = '光鸭云盘';
    var _gacc = (b && (b.account || b.alias)) || '';
    $('confirmActionMsg').innerHTML =
      '<div style="text-align:left">'
      + '<div style="margin-bottom:12px;font-size:13px;color:#666">光鸭云盘已登录'
      + (_gacc ? '：<b>' + esc(String(_gacc)) + '</b>' : '') + '</div>'
      + '<div class="login-tiles" style="grid-template-columns:1fr">'
      + '<button type="button" class="login-tile" id="gypRelogin">'
      + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
      + '<rect x="6" y="2.5" width="12" height="19" rx="2.4"/><path d="M10.5 18.5h3"/>'
      + '<path d="M9 7h6M9 10.5h4"/></svg>'
      + '<span class="lt-title">重新登录</span>'
      + '<span class="lt-sub">手机号验证码登录</span>'
      + '</button>'
      + '</div>'
      + '</div>';
    var _gok = $('confirmActionOkBtn'), _gcancel = $('confirmActionCancelBtn');
    _gok.style.display = 'none'; _gok.onclick = null;
    if(_gcancel){ _gcancel.style.display = ''; _gcancel.textContent = '关闭'; _gcancel.onclick = function(){ resetHomeModal(); }; }
    $('confirmActionExtra').style.display = '';
    $('confirmActionExtra').innerHTML = '<button class="btn" id="gypLogout" style="color:#ff4d4f;border-color:#ffccc7">删除网盘</button>';
    resetConfirmModalPos();
    $('confirmActionModal').classList.add('active');
    bindFloatFocus($('confirmActionModal'));
    bringFloatFront($('confirmActionModal'));
    $('gypLogout').onclick = function(){ logoutFromHome(b); };
    $('gypRelogin').onclick = function(){
      /* 用副本，不能改原始 b.status，否则下次打开设置会直接进表单 */
      openGuangYaLogin(Object.assign({}, b, {status: 'need_login'}));
    };
    return;
  }
  var gPhone = String((b && b.phone) || '').replace(/^\+86\s*/, '');
  $('confirmActionMsg').innerHTML =
    '<div style="text-align:left">'
    + '<div class="form-row"><label>手机号</label>'
    + '<input type="tel" id="gypPhone" value="' + esc(gPhone) + '" style="width:100%;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px"></div>'
    + '<div class="form-row" style="margin-top:10px"><label>验证码</label>'
    + '<div style="display:flex;gap:8px"><input type="text" id="gypCode" autocomplete="one-time-code" style="flex:1;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px">'
    + '<button class="btn" id="gypSend" style="white-space:nowrap">发送验证码</button></div></div>'
    + '<div class="tr-hint" id="gypTip" style="margin-top:8px"></div>'
    + '</div>';
  var ok = $('confirmActionOkBtn'), cancel = $('confirmActionCancelBtn');
  ok.style.display = ''; ok.textContent = '登录'; ok.className = 'btn primary';
  ok.onclick = function(){
    var phone = (($('gypPhone') || {}).value || '').trim();
    var code = (($('gypCode') || {}).value || '').trim();
    if(!phone || !code){ showToast('手机号和验证码都要填', 'warning'); return; }
    ok.disabled = true;
    fetch('api/login/guangya/login?aid=' + encodeURIComponent(DID), {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({phone: phone, code: code})})
      .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
      .then(function(res){
        ok.disabled = false;
        if(!res.ok){
          var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '登录失败';
          showToast(String(m), 'danger'); return;
        }
        resetHomeModal();
        showToast('光鸭登录成功' + (res.d.account ? '：' + res.d.account : ''), 'success');
        loadSummary();
      })
      .catch(function(e){ ok.disabled = false; showToast('请求失败：' + e, 'danger'); });
  };
  if(cancel){ cancel.style.display = 'none'; cancel.onclick = null; }
  $('confirmActionExtra').style.display = '';
  $('confirmActionExtra').innerHTML = '<button class="btn" id="gypLogout" style="color:#ff4d4f;border-color:#ffccc7">删除网盘</button>';
  resetConfirmModalPos();
  $('confirmActionModal').classList.add('active');
  bindFloatFocus($('confirmActionModal'));
  bringFloatFront($('confirmActionModal'));
  $('gypLogout').onclick = function(){ logoutFromHome(b); };
  $('gypSend').onclick = function(){
    var phone = (($('gypPhone') || {}).value || '').trim();
    if(!phone){ showToast('请先填手机号', 'warning'); return; }
    var btn = this; btn.disabled = true;
    fetch('api/login/guangya/send_code?aid=' + encodeURIComponent(DID), {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({phone: phone})})
      .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
      .then(function(res){
        if(!res.ok){
          btn.disabled = false;
          var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '发送失败';
          showToast(String(m), 'danger'); return;
        }
        var tip = $('gypTip'); if(tip) tip.textContent = '验证码已发送，请查收短信';
        var left = 60; btn.textContent = left + 's';
        var t = setInterval(function(){
          left--;
          if(left <= 0){ clearInterval(t); btn.disabled = false; btn.textContent = '发送验证码'; }
          else { btn.textContent = left + 's'; }
        }, 1000);
      })
      .catch(function(e){ btn.disabled = false; showToast('请求失败：' + e, 'danger'); });
  };
}

function openGuangYaSettings(b){ openGuangYaLogin(b); }

var DRIVE_CAPS = {};
var DRIVE_STATUS = {};
var DRIVE_TYPES = {};
function loadDriveCaps(){
  return fetch('api/drive/drives').then(function(r){ return r.json(); }).then(function(d){
    DRIVE_CAPS = {};
    DRIVE_STATUS = {};
    DRIVE_TYPES = {};
    // 账号级（多账号按 id 取自己的能力和状态）
    (d.accounts || []).forEach(function(x){
      DRIVE_CAPS[x.id] = x.capabilities || {};
      DRIVE_STATUS[x.id] = x.status || {};
      DRIVE_TYPES[x.id] = x.type;
    });
    // 类型级兼容：老代码按类型取第一个账号
    (d.drives || []).forEach(function(x){
      if(!DRIVE_CAPS[x.key]) DRIVE_CAPS[x.key] = x.capabilities || {};
      if(!DRIVE_STATUS[x.key]) DRIVE_STATUS[x.key] = x.status || {};
      DRIVE_TYPES[x.key] = x.key;
    });
  }).catch(function(){});
}

function applyDriveCaps(drive, root){
  function apply(){
    var cap = DRIVE_CAPS[drive] || {};
    var shareEl = root.querySelector('.ws-nav-item[data-ws="share"]');
    var trashEl = root.querySelector('.ws-nav-item[data-ws="trash"]');
    if(shareEl) shareEl.style.display = cap.share ? '' : 'none';
    if(trashEl) trashEl.style.display = cap.trash ? '' : 'none';
  }
  if(DRIVE_CAPS[drive]) apply();
  else loadDriveCaps().then(apply);
}



function renderBaiduAuthExpired(host, msg){
  host.innerHTML = '<div class="ws-placeholder" style="display:flex;flex-direction:column;align-items:center;justify-content:center;padding:48px 0">'
    + '<div style="margin-bottom:14px;color:#666">' + esc(msg || '百度网页登录态已失效，请重新扫描登录') + '</div>'
    + '<button class="btn primary" id="baiduRescanBtn">重新扫描</button></div>';
  host.querySelector('#baiduRescanBtn').onclick = function(){ openBaiduQRLogin(true, WS_DRIVE); };
}

function openBaiduQRLogin(skipConfirm, aid){
  function run(){ loadBaiduQR(aid); }
  if(skipConfirm){ run(); return; }
  confirmAction('此处登录只实现分享和回收站功能，是否继续？',
    {title:'扫描登录百度网页版', okText:'继续', cancelText:'取消'}).then(function(yes){
    if(yes) run();
  });
}

function loadBaiduQR(aid){
  aid = aid || 'baidu';
  qrDialogOpen('扫描登录百度网盘', '正在获取二维码…');
  var box = $('qrBox');
  if(box){ box.classList.remove('qr-failed'); box.innerHTML = ''; }
  fetch('api/login/baidu/qrcode?aid=' + encodeURIComponent(aid), {method:'POST'})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      if(!res.ok){ qrBoxFail('二维码获取失败，点击刷新', function(){ loadBaiduQR(aid); }); return; }
      var d = res.d || {};
      var box2 = $('qrBox');
      if(box2){ box2.classList.remove('qr-failed'); box2.innerHTML = ''; }
      renderQR($('qrBox'), 'api/login/baidu/qrcode/image?sign=' + encodeURIComponent(d.sign) + '&aid=' + encodeURIComponent(aid));
      var tip = $('qrTip');
      if(tip) tip.textContent = '请用百度 App 扫码登录…';
      pollBaiduQR(d.sign, d.gid, aid);
    })
    .catch(function(){ qrBoxFail('二维码获取失败，点击刷新', function(){ loadBaiduQR(aid); }); });
}

function pollBaiduQR(sign, gid, aid){
  aid = aid || 'baidu';
  stopPoll();
  function tick(){
    if(!$('confirmActionModal').classList.contains('active')){ stopPoll(); return; }
    fetch('api/login/baidu/qrcode/poll?sign=' + encodeURIComponent(sign) + '&gid=' + encodeURIComponent(gid) + '&aid=' + encodeURIComponent(aid))
      .then(function(r){ return r.json(); })
      .then(function(d){
        if(!$('confirmActionModal').classList.contains('active')){ stopPoll(); return; }
        var tip = $('qrTip');
        var st = Number(d.status);
        if(st === 2){
          stopPoll();
          fetch('api/login/baidu/qrcode/login?aid=' + encodeURIComponent(aid), {method:'POST', headers:{'Content-Type':'application/json'},
            body: JSON.stringify({sign: sign, gid: gid, v: d.v || '', u: d.u || ''})})
            .then(function(r){ return r.json().then(function(x){ return {ok:r.ok, d:x}; }); })
            .then(function(res){
              if(!res.ok){
                var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '登录失败';
                showToast(String(m), 'danger'); return;
              }
              qrDialogClose();
              showToast('百度网页版登录成功，分享/回收站已可用', 'success');
              loadDriveCaps().then(function(){
                if(WS_PANE === 'share') loadSharePane();
                else if(WS_PANE === 'trash') loadTrashPane();
              });
            })
            .catch(function(e){ showToast('登录失败：' + e, 'danger'); });
          return;
        }
        if(st === 1){ if(tip) tip.textContent = '已扫码，请在手机上确认…'; }
        else if(st === -1){ qrBoxFail('二维码已过期，请刷新后再试', function(){ loadBaiduQR(aid); }); return; }
        _pollTimer = setTimeout(tick, 1500);
      })
      .catch(function(){ _pollTimer = setTimeout(tick, 3000); });
  }
  tick();
}

/* 主页 summary 已经拿到已登录账号，直接同步给下拉框缓存，避免再请求一次 */
function _syncDriveAccountsFromBlocks(blocks){
  if(typeof DRIVE_ACCOUNTS === 'undefined') return;
  DRIVE_ACCOUNTS = (blocks || []).filter(function(b){ return b.type === 'drive'; })
    .map(function(b){
      return {id: b.id, type: b.drive_type, name: b.alias || b.account || '',
              status: {ok: true, account: b.account}};
    });
  DRIVE_ACCOUNTS_MAP = {};
  DRIVE_ACCOUNTS.forEach(function(a){ DRIVE_ACCOUNTS_MAP[a.id] = a; });
}

function loadSummary(){
  return fetch('api/home/summary', {cache: 'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(d){
      if(d && d.title){
        document.title = d.title;
        var h1 = document.querySelector('.home-head h1');
        if(h1) h1.textContent = d.title;
      }
      var blocks = (d.blocks || []).filter(function(b){ return b.type !== 'search'; });
      HOME_LAST_BLOCKS = blocks;
      _homeCardsCacheSave(blocks);
      _syncDriveAccountsFromBlocks(blocks);
      patchBlocks(blocks);
      renderHomeFab(d.fab);
      renderHomeTaskFab();
      renderHomeAddFab();
      var sub = $('homeSub');
      if(sub) sub.textContent = blocks.length
        ? ('共 ' + blocks.length + ' 个网盘')
        : '还没有添加网盘';
      loadDriveCaps();
    })
    .catch(function(e){
      var sub = $('homeSub');
      if(sub) sub.textContent = '加载失败：' + zhText(e);
    });
}

/* 自动刷新已取消：首页只在进入时加载一次，切回标签页也不再重载 */
(function(){
  var b = document.getElementById('homeCardsBtn');
  if(b) b.onclick = openHomeCards;
})();
bootHome();



/* ---------- 首页左侧：资源搜索按钮（样式同左下角转存按钮） ---------- */
function renderHomeSearchFab(){
  var host = $('homeSearchFab');
  if(!host) return;
  if(host.querySelector('button.fab-search-home')) return;
  host.innerHTML = '';
  var btn = document.createElement('button');
  btn.className = 'fab-share fab-search-home';
  btn.setAttribute('data-tip', '资源搜索：搜索网盘资源');
  btn.innerHTML = '<svg viewBox="0 0 24 24" width="72" height="72" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4.3-4.3"/></svg>';
  btn.onclick = function(){
    if(typeof window.openSearchPanel === 'function') window.openSearchPanel();
  };
  host.appendChild(btn);
}

/* ---------- 首页左下角下载任务按钮（样式同转存按钮） ---------- */
function renderHomeTaskFab(){
  var host = $('homeTaskFab');
  if(!host) return;
  if(host.querySelector('button.fab-task-home:not(.fab-add-home)')) return;
  host.innerHTML = '';
  var btn = document.createElement('button');
  btn.className = 'fab-share fab-task-home';
  btn.setAttribute('data-tip', '下载任务：打开任务列表');
  btn.innerHTML = '<svg viewBox="0 0 24 24" width="72" height="72" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v11"/><path d="M6 9.5l6 6 6-6"/><path d="M5 20h14"/></svg>';
  btn.onclick = function(){
    var cm = $('confirmActionModal');
    var tl = $('tkList');
    if(cm && cm.classList.contains('active') && tl){
      bindFloatFocus(cm);
      bringFloatFront(cm);
      return;
    }
    openTaskPanel(true);
  };
  host.appendChild(btn);
}

/* ---------- 首页右下角：添加任务入口（随时可点） ---------- */
function addBusyNotice(msg, title){
  confirmAction(msg || '请等待当前任务添加完成再次添加',
    {title: title || '请稍后', okText: '知道了', hideCancel: true});
}

var CROSS_SCAN = null;   // 旧的扫描轮询状态；active 表示新的流式扫描进行中

/* 流式扫描 + 建任务：先扫描再入队 */
function runCrossScan(body, label){
  if(typeof tpOpen !== 'function'){ showToast('进度窗口不可用', 'danger'); return; }
  if(CROSS_SCAN && CROSS_SCAN.active){
    if(typeof tpShow === 'function') tpShow();
    return;
  }
  var ac = new AbortController();
  CROSS_SCAN = {active: true, abort: ac};
  tpOpen('cross');
  var ca = $('tpCancelBtn');
  if(ca){
    ca.style.display = '';
    ca.textContent = '终止任务';
    ca.onclick = function(ev){
      ev.stopPropagation();
      ac.abort();
      CROSS_SCAN = null;
      if(typeof tpClose === 'function') tpClose();
      showToast('已终止扫描，未创建任务', 'success', 1800);
    };
  }
  $('tpTitle').textContent = '正在扫描源目录';
  $('tpText').textContent = label + '：准备中…';
  $('tpFill').classList.add('indeterminate');
  var finished = false;

  function finish(ret){
    if(finished) return;
    finished = true;
    CROSS_SCAN = null;
    if(typeof tpClose === 'function') tpClose();
    if(ret && ret.error){
      showToast('扫描失败：' + ret.error, 'danger');
      return;
    }
    if(!ret) return;
    var n = Number(ret.files || 0);
    var msg = '已加入跨盘转存队列：' + esc(label)
      + (n ? '，共 ' + n + ' 个文件' : '') + '。<br>'
      + (ret.truncated
          ? '<span style="font-size:12px;color:#d48806">'
            + esc(ret.reason || '扫描结果不完整') + '</span>'
          : '<span style="font-size:12px;color:#999">是否打开任务列表？</span>');
    confirmAction(msg, {
      title: ret.truncated ? '添加任务完成（部分）' : '添加任务完成',
      okText: '打开任务列表', cancelText: '关闭', okCls: 'primary'
    }).then(function(yes){
      if(yes && typeof openTaskPanel === 'function') openTaskPanel(true, 'cross');
    });
  }

  function handleEvent(ev){
    if(!ev) return;
    if(ev.event === 'progress'){
      $('tpText').textContent = label + '：已扫描 '
        + Number(ev.directories || 0) + ' 个目录、'
        + Number(ev.files || 0) + ' 个文件';
    } else if(ev.event === 'end'){
      finish(ev);
    } else if(ev.event === 'error'){
      finish({error: ev.message || '扫描失败'});
    }
  }

  fetch('api/task/cross/scan', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
    signal: ac.signal
  }).then(function(resp){
    if(!resp.ok || !resp.body) throw new Error('请求失败（' + resp.status + '）');
    var reader = resp.body.getReader();
    var dec = new TextDecoder();
    var buf = '';
    function pump(){
      return reader.read().then(function(r){
        if(r.done){
          if(buf.trim()) handleEvent(JSON.parse(buf.trim()));
          if(!finished) finish(null);
          return;
        }
        buf += dec.decode(r.value, {stream: true});
        var idx;
        while((idx = buf.indexOf('\n')) >= 0){
          var line = buf.slice(0, idx).trim();
          buf = buf.slice(idx + 1);
          if(line){
            try{ handleEvent(JSON.parse(line)); }catch(e){}
          }
        }
        if(finished) return;
        return pump();
      });
    }
    return pump();
  }).catch(function(e){
    if(e && e.name === 'AbortError') return;
    finish({error: String(e)});
  });
}

var CROSS_PROGRESS = null;   // {tid, name, timer}

/* 跨盘转存圆圈：和上传/下载一样，只查看「正在添加」的进度，不再新建任务 */
function showCrossProgressOrNew(){
  if(CROSS_SCAN && CROSS_SCAN.active){
    if(typeof tpShow === 'function') tpShow();
    return;
  }
  if(CROSS_PROGRESS && CROSS_PROGRESS.tid){
    if(typeof tpShow === 'function') tpShow();
    return;
  }
  fetch('api/task/progress?kind=cross&group=running&page=1&page_size=50',
        {cache: 'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(d){
      var t = (d && d.tasks || []).find(function(x){
        return x && x.status === 'scanning';
      });
      if(t) showCrossScanProgress(t.id, t.file_name || '');
      else addBusyNotice('当前没有进行中的跨盘转存添加任务', '提示');
    })
    .catch(function(){
      addBusyNotice('当前没有进行中的跨盘转存添加任务', '提示');
    });
}

function showCrossScanProgress(tid, name){
  if(typeof tpOpen !== 'function') return;
  if(CROSS_PROGRESS && CROSS_PROGRESS.timer) clearInterval(CROSS_PROGRESS.timer);
  CROSS_PROGRESS = {tid: tid, name: name, timer: null};
  tpOpen('cross');
  var ca = $('tpCancelBtn');
  if(ca){
    ca.style.display = '';
    ca.textContent = '终止任务';
    ca.onclick = function(ev){
      ev.stopPropagation();
      crossTerminateTask();
    };
  }
  $('tpTitle').textContent = '正在扫描源目录';
  $('tpText').textContent = name + '：已处理 0 条';
  $('tpFill').classList.add('indeterminate');
  CROSS_PROGRESS.timer = setInterval(pollCrossScan, 500);
}

function crossTerminateTask(){
  if(!CROSS_PROGRESS || !CROSS_PROGRESS.tid) return;
  var tid = CROSS_PROGRESS.tid;
  confirmAction('终止后不会保留任何记录和缓存，相当于从未创建过该任务。确定终止？',
    {title: '终止任务', okText: '终止', okCls: 'danger'}).then(function(yes){
    if(!yes) return;
    fetch('api/task/cross/' + encodeURIComponent(tid), {method: 'DELETE'})
      .then(function(r){ return r.json(); })
      .then(function(){
        if(CROSS_PROGRESS && CROSS_PROGRESS.timer) clearInterval(CROSS_PROGRESS.timer);
        CROSS_PROGRESS = null;
        if(typeof tpClose === 'function') tpClose();
        showToast('已终止并删除记录', 'success', 1800);
      })
      .catch(function(e){ showToast('终止失败：' + e, 'danger'); });
  });
}

function pollCrossScan(){
  if(!CROSS_PROGRESS || !CROSS_PROGRESS.tid) return;
  var tid = CROSS_PROGRESS.tid;
  var name = CROSS_PROGRESS.name;
  fetch('api/task/progress?kind=cross&group=all&page=1&page_size=50',
        {cache: 'no-store'})
    .then(function(r){ return r.json(); })
    .then(function(d){
      if(!CROSS_PROGRESS || String(CROSS_PROGRESS.tid) !== String(tid)) return;
      var t = (d && d.tasks || []).find(function(x){
        return String(x.id) === String(tid);
      });
      if(!t){ finishCrossScan(tid, name, null); return; }
      if(t.status === 'scanning' || t.status === 'pending'){
        $('tpText').textContent = name + '：已处理 '
          + Number(t.files_total || 0) + ' 条';
        return;
      }
      finishCrossScan(tid, name, t);
    })
    .catch(function(){});
}

function finishCrossScan(tid, name, t){
  if(CROSS_PROGRESS && CROSS_PROGRESS.timer) clearInterval(CROSS_PROGRESS.timer);
  CROSS_PROGRESS = null;
  if(typeof tpClose === 'function') tpClose();
  var n = t ? Number(t.files_total || 0) : 0;
  var failed = t && t.status === 'failed';
  var msg = failed
    ? ('跨盘任务创建后执行失败：' + esc(name) + '。<br>'
       + '<span style="font-size:12px;color:#999">可在任务面板查看原因。</span>')
    : ('已加入跨盘转存队列：' + esc(name)
       + (n ? '，共 ' + n + ' 个文件' : '') + '。<br>'
       + '<span style="font-size:12px;color:#999">是否打开任务列表？</span>');
  confirmAction(msg, {
    title: failed ? '添加任务失败' : '添加任务完成',
    okText: '打开任务列表', cancelText: '关闭', okCls: 'primary'
  }).then(function(yes){
    if(yes && typeof openTaskPanel === 'function') openTaskPanel(true, 'cross');
  });
}

function openAddChooser(){
  var old = $('addChooserOverlay');
  if(old && old.parentNode){
    old.parentNode.removeChild(old);
    return;
  }
  var upActive = !!(TP_STATE && TP_STATE.jobId && TP_STATE.kind === 'upload');
  var downActive = !!(TP_STATE && TP_STATE.jobId && TP_STATE.kind === 'download');
  function circle(kind, active){
    var up = kind === 'upload';
    var isCross = kind === 'cross';
    var title = up ? '上传任务添加进度'
              : (isCross ? '跨盘转存任务' : '下载任务添加进度');
    var svg = isCross
      ? '<svg viewBox="0 0 24 24" width="72" height="72" fill="none" '
        + 'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        + 'stroke-linejoin="round"><path d="M4 9h12l-3-3"/><path d="M20 15H8l3 3"/></svg>'
      : '<svg viewBox="0 0 24 24" width="72" height="72" fill="none" '
        + 'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        + 'stroke-linejoin="round"><path d="M12 3v11"/>'
        + '<path d="M6 9.5l6 6 6-6"/><path d="M5 20h14"/></svg>';
    return '<div class="add-circle ' + (up ? 'up' : (isCross ? 'cross' : 'down'))
      + (active ? '' : ' idle') + '" data-kind="' + kind + '">'
      + '<div class="add-circle-ico' + (up ? ' flip' : '') + '">' + svg + '</div>'
      + '<div class="add-circle-title">' + title + '</div>'
      + '</div>';
  }
  var html = '<div class="add-chooser-overlay" id="addChooserOverlay">'
    + '<div class="add-chooser-wrap">'
    + circle('upload', upActive)
    + circle('download', downActive)
    + circle('cross', true)
    + '</div></div>';
  document.body.insertAdjacentHTML('beforeend', html);
  var box = $('addChooserOverlay');
  if(box && typeof bringFloatFront === 'function') bringFloatFront(box);
  function closeChooser(){
    if(box && box.parentNode) box.parentNode.removeChild(box);
  }
  if(box){
    box.onclick = function(ev){
      if(ev.target && ev.target.closest && ev.target.closest('.add-circle')) return;
      closeChooser();
    };
    box.querySelectorAll('.add-circle').forEach(function(el){
      el.onclick = function(ev){
        ev.stopPropagation();
        var kind = el.getAttribute('data-kind');
        if(kind === 'cross'){
          closeChooser();
          showCrossProgressOrNew();
          return;
        }
        if(kind === 'upload'){
          if(!upActive){
            closeChooser();
            addBusyNotice('当前没有进行中的上传添加任务', '提示');
            return;
          }
        } else if(kind === 'download'){
          if(!downActive){
            closeChooser();
            addBusyNotice('当前没有进行中的下载添加任务', '提示');
            return;
          }
        }
        tpRestore();
      };
    });
  }
}

function renderHomeAddFab(){
  var host = $('homeAddFab');
  if(!host) return;
  if(host.querySelector('button.fab-add-home')) return;
  host.innerHTML = '';
  var btn = document.createElement('button');
  btn.className = 'fab-share fab-task-home fab-add-home';
  btn.setAttribute('data-tip', '查看添加任务进度');
  btn.innerHTML = '<svg viewBox="0 0 24 24" width="72" height="72" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14"/><path d="M5 12h14"/></svg>';
  btn.disabled = false;
  btn.onclick = openAddChooser;
  host.appendChild(btn);
}

/* ---------- 首页左下角转存入口（替代原转存卡片） ---------- */
function renderHomeFab(fab){
  var host = $('homeFab');
  if(!host) return;
  if(!fab){ host.innerHTML = ''; host.style.display = 'none'; return; }
  host.style.display = '';
  if(host.querySelector('button.fab-share')) return;
  host.innerHTML = '';
  var btn = document.createElement('button');
  btn.className = 'fab-share';
  btn.setAttribute('data-tip', '任务中心：转存 / 下载任务');
  btn.innerHTML = '<svg viewBox="0 0 24 24" width="72" height="72" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5h11"/><path d="M9 12h11"/><path d="M9 19h11"/><path d="M4 5h.01"/><path d="M4 12h.01"/><path d="M4 19h.01"/></svg>';
  btn.onclick = function(){
    if(typeof openTransferCenter === 'function') openTransferCenter();
    else showToast('任务中心暂不可用', 'danger');
  };
  host.appendChild(btn);
}

/* ---------- 弹窗右上角 X 关闭 ---------- */
function initModalClose(){
  document.querySelectorAll('.modal-x').forEach(function(btn){
    btn.onclick = function(ev){
      ev.stopPropagation();
      var id = btn.getAttribute('data-close');
      if(id === 'transferModal' && typeof closeTransferCenter === 'function'){
        closeTransferCenter();
        return;
      }
      if(id === 'scrapeModal' && typeof closeScrapeCenter === 'function'){
        closeScrapeCenter();
        return;
      }
      if(id === 'confirmActionModal' && typeof resetHomeModal === 'function'){
        resetHomeModal();
        return;
      }
      var m = document.getElementById(id);
      if(m) m.classList.remove('active');
      if(id === 'subConfirmModal' && typeof window.__nasNavUnbind === 'function'){
        try{ window.__nasNavUnbind(); }catch(e){}
      }
    };
  });
  document.querySelectorAll('[data-close]:not(.modal-x)').forEach(function(btn){
    btn.onclick = function(ev){
      ev.stopPropagation();
      var id = btn.getAttribute('data-close');
      if(id === 'transferModal' && typeof closeTransferCenter === 'function'){
        closeTransferCenter();
        return;
      }
      if(id === 'scrapeModal' && typeof closeScrapeCenter === 'function'){
        closeScrapeCenter();
        return;
      }
      var m = document.getElementById(id);
      if(m) m.classList.remove('active');
    };
  });
}
function initTmdbCopy(){
  document.querySelectorAll('.tmdb-copy').forEach(function(btn){
    btn.onclick = function(ev){
      ev.stopPropagation();
      var wrap = btn.parentNode;
      var box = wrap ? wrap.querySelector('.tmdb-snippet') : null;
      var val = box ? box.textContent : '';
      if(typeof copyTextValue === 'function') copyTextValue(val, '已复制');
    };
  });
}
if(document.readyState === 'loading'){
  document.addEventListener('DOMContentLoaded', function(){ initModalClose(); initTmdbCopy(); });
}else{
  initModalClose();
  initTmdbCopy();
}


/* ---------- 弹窗版文件管理器 ---------- */
var CLIP = null;   // 剪贴板：{mode:'copy'|'cut', ids:[], names:[], drive}
var FM_WINDOWS = {};          // drive -> {drive, root, state, pane, hist, hidx, trash, transferHost}
var FM_CUR = null;            // 当前激活的工作台窗口
var FM_BASE = null;           // 原始工作台模板（用于克隆第二个窗口）
var WS_DRIVE = null;
var WS_PANE = 'files';
var FLOAT_Z = 5000;
var BK_TIMER = null;
function bringFloatFront(mask){
  // v758：统一交给 ModalLayer，保证「后打开的在最上面」
  if(!mask) return;
  if(window.ModalLayer) ModalLayer.raise(mask);
}
function fmRoot(){ return FM_CUR ? FM_CUR.root : null; }
function fmEl(id){
  var r = fmRoot();
  return r ? r.querySelector('[data-fm="' + id + '"]') || r.querySelector('#' + id) : null;
}
function fmState(){ return FM_CUR ? FM_CUR.state : null; }
function fmWin(){ return FM_CUR; }
function fmActivate(win){
  if(!win) return;
  FM_CUR = win;
  WS_DRIVE = win.drive;
  WS_PANE = win.pane || 'files';
  bringFloatFront(win.root);
}

function bindFloatFocus(mask){
  // v758：点击提层由 ModalLayer 统一处理，这里保留空实现兼容旧调用
}
function bindModalDrag(mask, modal, head, key){
  // v758：拖动统一由 modal-drag.js（ModalLayer）处理，这里保留空实现兼容旧调用
}

function wsDriveName(d){ return driveDisplayName(d); }

function wsSwitch(pane){
  var win = FM_CUR;
  if(typeof stopBackupTimer === 'function') stopBackupTimer();
  if(!win || !win.state) return;
  WS_DRIVE = win.drive;
  if(pane === 'sign' && driveTypeOf(win.drive) !== 'quark') pane = 'files';
  var ok = ['files','transfer','backup','share','direct','trash','settings','sign'];
  if(ok.indexOf(pane) < 0) pane = 'files';
  win.pane = pane;
  WS_PANE = pane;
  // 只停文件管理器自己的传输面板；独立的任务中心弹窗要恢复轮询
  if(typeof stopTaskPanel === 'function') stopTaskPanel(win.transferHost && win.transferHost.id);
  if(typeof tkResumeVisiblePanel === 'function') tkResumeVisiblePanel();
  win.root.querySelectorAll('.ws-nav-item[data-ws]').forEach(function(b){
    b.classList.toggle('active', b.getAttribute('data-ws') === pane);
  });
  win.root.querySelectorAll('.ws-pane').forEach(function(p){
    p.classList.toggle('active', p.getAttribute('data-pane') === pane);
  });
  if(pane === 'files'){
    if(fmState()){ fmRenderBreadcrumb(); }
  } else if(pane === 'transfer'){
    openTaskPanelIn(win.transferHost.id, true, 'download', win.drive);
  } else if(pane === 'settings'){
    fmClearOtherPane('.ws-pane[data-pane="settings"] > div');
    renderDriveSettingsInline(win.drive, win.root.querySelector('#wsSettingsPane-' + win.drive));
  } else if(pane === 'trash'){
    fmClearOtherPane('.ws-pane[data-pane="trash"] > div');
    win.trash = null;
    loadTrashPane();
  } else if(pane === 'share'){
    fmClearOtherPane('.ws-pane[data-pane="share"] > div');
    loadSharePane();
  } else if(pane === 'backup'){
    fmClearOtherPane('.ws-pane[data-pane="backup"] > div');
    loadBackupPane();
  } else if(pane === 'direct'){
    fmClearOtherPane('.ws-pane[data-pane="direct"] > div');
    loadDirectPane();
  } else if(pane === 'sign'){
    setupSignPane();
  }
}

function bindWorkspaceNavFor(win){
  win.root.querySelectorAll('.ws-nav-item[data-ws]').forEach(function(b){
    b.onclick = function(){ fmActivate(win); wsSwitch(b.getAttribute('data-ws')); };
  });
}
function bindWorkspaceNav(){ if(FM_CUR) bindWorkspaceNavFor(FM_CUR); }

function renderDriveSettingsInline(drive, host){
  if(!host) return;
  // 账号 id 形如 quark_2，设置面板按类型走
  var dt = String(drive || '').replace(/_\d+$/, '');
  if(dt === 'quark'){
    host.innerHTML =
      '<div class="ws-settings-section">'
      + '<div class="ws-settings-title">夸克网盘登录</div>'
      + '<div class="ws-settings-note">重新扫码，或手动粘贴 Cookie。Cookie 等同登录凭证，请勿分享。</div>'
      + '<div class="ws-settings-actions"><button class="btn primary" id="wsRescan">扫码登录</button>'
      + '<button class="btn" id="wsCookieHelp">如何获取 Cookie？</button></div>'
      + '<div style="margin-top:16px"><div class="ws-settings-title">手动填写 Cookie</div>'
      + '<textarea id="wsCookieInput" rows="6" style="width:100%;padding:8px;border:1px solid #e8e8e8;border-radius:8px;font-size:12px;font-family:monospace;resize:vertical" placeholder=""></textarea>'
      + '<div class="ws-settings-actions"><button class="btn primary" id="wsSaveCookie">保存 Cookie</button>'
      + '<button class="btn danger" id="wsLogout">删除网盘</button></div></div>'
      + '</div>';
    host.querySelector('#wsRescan').onclick = function(){ openLogin('quark', drive); };
    host.querySelector('#wsCookieHelp').onclick = openCookieTutorial;
    fetch('api/drive/' + encodeURIComponent(drive) + '/cookie', {cache: 'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(d){
        var el = host.querySelector('#wsCookieInput');
        if(el && d && d.cookie) el.value = d.cookie;
      })
      .catch(function(){});
    host.querySelector('#wsSaveCookie').onclick = function(){
      var el = host.querySelector('#wsCookieInput');
      var ck = (el && el.value || '').trim();
      if(!ck){ showToast('Cookie 不能为空', 'warning'); return; }
      if(ck.indexOf('=') < 0){ showToast('Cookie 格式不正确', 'warning'); return; }
      var btn = host.querySelector('#wsSaveCookie'); btn.disabled = true;
      fetch('api/drive/' + encodeURIComponent(drive) + '/cookie', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({cookie:ck})})
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
        .then(function(res){
          btn.disabled = false;
          if(!res.ok){ showToast('保存失败', 'danger'); return; }
          var st = res.d.status || {};
          if(st.ok){ showToast('Cookie 已保存，登录成功', 'success'); loadSummary(); }
          else showToast('已保存但验证未通过：' + (st.reason || '未知'), 'danger');
        })
        .catch(function(e){ btn.disabled = false; showToast('请求失败：' + e, 'danger'); });
    };
    host.querySelector('#wsLogout').onclick = function(){ logoutFromHome({id:drive, name:'夸克网盘'}); };
  } else if(dt === 'pan123'){
    host.innerHTML =
      '<div class="ws-settings-section">'
      + '<div class="ws-settings-title">123 网盘登录</div>'
      + '<div class="ws-settings-note">使用账号和密码登录 123 网盘。</div>'
      + '<div class="form-row"><label>账号</label><input type="text" id="wsP123User" autocomplete="username" style="width:100%;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px"></div>'
      + '<div class="form-row"><label>密码</label><div style="position:relative"><input type="password" id="wsP123Pass" autocomplete="current-password" style="width:100%;padding:8px 38px 8px 10px;border:1px solid #e8e8e8;border-radius:8px"><button type="button" id="wsP123Eye" title="显示密码" style="position:absolute;right:3px;top:50%;transform:translateY(-50%);border:0;background:transparent;cursor:pointer;font-size:16px;line-height:1;color:#8b93a1;padding:4px 6px">👁</button></div></div>'
      + '<div class="ws-settings-actions"><button class="btn primary" id="wsP123Login">登录</button>'
      + '<button class="btn danger" id="wsP123Logout">删除网盘</button></div>'
      + '</div>';
    fetch('api/drive/' + encodeURIComponent(drive) + '/credentials', {cache:'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(d){
        var u = host.querySelector('#wsP123User');
        var p = host.querySelector('#wsP123Pass');
        if(u && d) u.value = d.passport || '';
        if(p && d) p.value = d.password || '';
      })
      .catch(function(){});
    var _p123Eye = host.querySelector('#wsP123Eye');
    if(_p123Eye) _p123Eye.onclick = function(){
      var p = host.querySelector('#wsP123Pass');
      if(!p) return;
      var show = p.type === 'password';
      p.type = show ? 'text' : 'password';
      this.textContent = show ? '🙈' : '👁';
      this.title = show ? '隐藏密码' : '显示密码';
    };
    host.querySelector('#wsP123Login').onclick = function(){
      var u = ((host.querySelector('#wsP123User') || {}).value || '').trim();
      var pw = (host.querySelector('#wsP123Pass') || {}).value || '';
      if(!u || !pw){ showToast('账号和密码都要填', 'warning'); return; }
      var btn = host.querySelector('#wsP123Login'); btn.disabled = true;
      fetch('api/drive/' + encodeURIComponent(drive) + '/credentials', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({passport:u, password:pw})})
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
        .then(function(res){
          btn.disabled = false;
          if(!res.ok){
            var msg = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '登录失败';
            showToast(String(msg), 'danger'); return;
          }
          var st = res.d.status || {};
          if(st.ok){ showToast('123 网盘登录成功' + (st.account ? '：' + st.account : ''), 'success'); loadSummary(); }
          else showToast('登录失败：' + (st.reason || '未知'), 'danger');
        })
        .catch(function(e){ btn.disabled = false; showToast('请求失败：' + e, 'danger'); });
    };
    host.querySelector('#wsP123Logout').onclick = function(){ logoutFromHome({id:drive, name:'123网盘'}); };
  }
}

function _trashErrMsg(res){
  var d = res && res.d;
  return (d && d.detail && (d.detail.message || d.detail)) || (d && d.error) || '请求失败';
}

function loadTrashPane(){
  var win = FM_CUR;
  var host = win ? win.root.querySelector('.ws-pane[data-pane="trash"] > div') : null;
  if(!host || !WS_DRIVE) return;
  if(driveTypeOf(WS_DRIVE) === 'baidu' && !DRIVE_STATUS[WS_DRIVE]){
    loadDriveCaps().then(function(){ if(WS_PANE === 'trash') loadTrashPane(); });
    return;
  }
  if(driveTypeOf(WS_DRIVE) === 'baidu' && !(DRIVE_STATUS[WS_DRIVE] || {}).web_ready){
    host.innerHTML = '<div class="ws-placeholder" style="display:flex;flex-direction:column;align-items:center;justify-content:center;padding:48px 0">'
      + '<div style="margin-bottom:14px;color:#666">回收站功能需要先扫描登录百度网页版</div>'
      + '<button class="btn primary" id="baiduWebLoginBtn">请先登录</button></div>';
    host.querySelector('#baiduWebLoginBtn').onclick = function(){ openBaiduQRLogin(true, WS_DRIVE); };
    return;
  }
  host.innerHTML = '<div class="ws-trash-loading">加载中…</div>';
  fetch('api/trash/' + encodeURIComponent(WS_DRIVE) + '?page=1&page_size=100')
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      if(!res.ok){
        var em = _trashErrMsg(res);
        if(driveTypeOf(WS_DRIVE) === 'baidu' && /登录态|重新扫描|网页登录/.test(em)){ renderBaiduAuthExpired(host, em); return; }
        host.innerHTML = '<div class="ws-placeholder">' + esc(em) + '</div>'; return;
      }
      win.trash = {
        items: res.d.items || [],
        selected: new Set(),
        can_restore: res.d.can_restore === true
      };
      var prev = FM_CUR;
      FM_CUR = win;
      renderTrashPane();
      FM_CUR = prev;
    })
    .catch(function(e){ host.innerHTML = '<div class="ws-placeholder">加载失败：' + esc(zhText(e)) + '</div>'; });
}

function trashVerifyPrompt(res, fallback){
  var d = (res && res.d && res.d.detail) || {};
  if(d.code === 'client_verify_required'){
    confirmAction(esc(zhText(d.message || '需要在百度网盘网页端或客户端完成安全验证后再试')),
      {title:'需要在百度网盘客户端操作', okText:'知道了', cancelText:''});
    return true;
  }
  return false;
}

function renderTrashPane(){
  var host = FM_CUR ? FM_CUR.root.querySelector('.ws-pane[data-pane="trash"] > div') : null;
  var s = FM_CUR ? FM_CUR.trash : null;
  if(!host || !s) return;
  var allSel = s.items.length > 0 && s.selected.size === s.items.length;
  var html = '<div class="ws-trash-head">'
    + '<div class="ws-trash-title">回收站</div>'
    + '<div class="ws-trash-actions">'
    + '<button class="btn" id="wsTrashRefresh">刷新</button>'
    + (s.can_restore ? '<button class="btn primary" id="wsTrashRestore" disabled>还原</button>' : '')
    + '<button class="btn danger" id="wsTrashPurge" disabled>彻底删除</button>'
    + (s.can_restore ? '<button class="btn danger" id="wsTrashEmpty">清空回收站</button>' : '')
    + '</div></div>';
  if(!s.items.length){
    html += '<div class="ws-placeholder"><div class="ws-ph-title">回收站为空</div><div>删除的文件会移入云端回收站</div></div>';
  } else {
    html += '<div class="ws-trash-table">'
      + '<div class="ws-trash-row ws-trash-th"><label><input type="checkbox" id="wsTrashAll"' + (allSel ? ' checked' : '') + '></label><span>名称</span><span>删除时间</span><span>大小</span></div>';
    s.items.forEach(function(it){
      var checked = s.selected.has(it.id) ? ' checked' : '';
      html += '<div class="ws-trash-row" data-id="' + esc(it.id) + '">'
        + '<label><input type="checkbox" class="wsTrashChk" data-id="' + esc(it.id) + '"' + checked + '></label>'
        + '<span class="ws-trash-name">' + fileTypeIcon(it.name, it.is_dir) + ' ' + esc(it.name || '') + '</span>'
        + '<span class="ws-trash-time">' + esc(it.deleted_at ? fmtTime(it.deleted_at) : '—') + '</span>'
        + '<span class="ws-trash-size">' + (it.is_dir ? '—' : fmtSize(it.size || 0)) + '</span>'
        + '</div>';
    });
    html += '</div>';
  }
  host.innerHTML = html;
  // 每个文件管理器窗口都克隆了同一批 id，必须在本窗口 host 内查找，
  // 否则会拿到第一个窗口的按钮，造成跨账号/跨窗口操作。
  var _tr = function(sel){ return host.querySelector(sel); };
  var _trRefresh = _tr('#wsTrashRefresh');
  if(_trRefresh) _trRefresh.onclick = loadTrashPane;
  var _trAll = _tr('#wsTrashAll');
  if(_trAll) _trAll.onchange = function(){
    s.selected = new Set(this.checked ? s.items.map(function(x){ return x.id; }) : []);
    renderTrashPane();
  };
  host.querySelectorAll('.wsTrashChk').forEach(function(cb){
    cb.onchange = function(){
      if(cb.checked) s.selected.add(cb.dataset.id); else s.selected.delete(cb.dataset.id);
      renderTrashPane();
    };
  });
  var restore = _tr('#wsTrashRestore'), purge = _tr('#wsTrashPurge');
  if(restore) restore.disabled = s.selected.size === 0;
  if(purge) purge.disabled = s.selected.size === 0;
  if(restore) restore.onclick = function(){
    var ids = Array.from(s.selected);
    confirmAction('确定还原选中的 ' + ids.length + ' 项吗？', {title:'还原', okText:'还原'})
      .then(function(yes){
        if(!yes) return;
        fetch('api/trash/' + encodeURIComponent(WS_DRIVE) + '/restore', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ids:ids})})
          .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
          .then(function(res){
            if(!res.ok){ showToast(_trashErrMsg(res), 'danger'); return; }
            showToast('已还原 ' + (res.d.count || ids.length) + ' 项', 'success');
            loadTrashPane();
          }).catch(function(e){ showToast('还原失败：' + e, 'danger'); });
      });
  };
  if(purge) purge.onclick = function(){
    var ids = Array.from(s.selected);
    confirmAction('确定彻底删除选中的 ' + ids.length + ' 项吗？<br><span style="font-size:12px;color:#999">彻底删除后不可恢复。</span>',
      {title:'彻底删除', okText:'彻底删除', okCls:'danger'})
      .then(function(yes){
        if(!yes) return;
        fetch('api/trash/' + encodeURIComponent(WS_DRIVE) + '/purge', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ids:ids})})
          .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
          .then(function(res){
            if(!res.ok){ if(!trashVerifyPrompt(res)) showToast(_trashErrMsg(res), 'danger'); return; }
            showToast('已彻底删除 ' + (res.d.count || ids.length) + ' 项', 'success');
            loadTrashPane();
          }).catch(function(e){ showToast('删除失败：' + e, 'danger'); });
      });
  };
  var _trEmpty = _tr('#wsTrashEmpty');
  if(_trEmpty) _trEmpty.onclick = function(){
    confirmAction('确定清空回收站吗？<br><span style="font-size:12px;color:#999">清空后不可恢复。</span>',
      {title:'清空回收站', okText:'清空', okCls:'danger'})
      .then(function(yes){
        if(!yes) return;
        fetch('api/trash/' + encodeURIComponent(WS_DRIVE) + '/empty', {method:'POST'})
          .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
          .then(function(res){
            if(!res.ok){ if(!trashVerifyPrompt(res)) showToast(_trashErrMsg(res), 'danger'); return; }
            showToast('回收站已清空', 'success');
            loadTrashPane();
          }).catch(function(e){ showToast('清空失败：' + e, 'danger'); });
      });
  };
}

/* ---------- 工作台窗口拖动 ---------- */
var FM_DRAG = null;
function fmDragPosKey(drive){ return 'fm_modal_pos_' + drive; }
function fmDragClamp(modal, left, top){
  var w = modal.offsetWidth || 400;
  var h = modal.offsetHeight || 300;
  var maxL = Math.max(0, window.innerWidth - 80);
  var maxT = Math.max(0, window.innerHeight - 50);
  left = Math.max(-w + 120, Math.min(left, maxL));
  top = Math.max(0, Math.min(top, maxT));
  return {left: left, top: top};
}
function fmDragApply(modal, left, top){
  var p = fmDragClamp(modal, left, top);
  modal.style.position = 'fixed';
  modal.style.margin = '0';
  modal.style.transform = 'none';
  modal.style.left = p.left + 'px';
  modal.style.top = p.top + 'px';
}
function fmBindDrag(host, drive){
  // v758：文件管理器窗口的拖动 / 提层 / 归位统一走 modal-drag.js
}

function fmClearOtherPane(selector){
  Object.keys(FM_WINDOWS).forEach(function(k){
    var w = FM_WINDOWS[k];
    if(w === FM_CUR) return;
    var el = w.root.querySelector(selector);
    if(el) el.innerHTML = '';
  });
}

function fmMakeWindow(drive){
  if(!FM_BASE){
    FM_BASE = document.getElementById('fmModal').cloneNode(true);
  }
  var root;
  if(!Object.keys(FM_WINDOWS).length && !document.getElementById('fmModal').dataset.fmWindow){
    root = document.getElementById('fmModal');
  } else {
    root = FM_BASE.cloneNode(true);
    root.id = 'fmModal_' + drive;
    document.body.appendChild(root);
  }
  root.dataset.fmWindow = drive;
  if(driveTypeOf(drive) !== 'quark'){
    var signNav = root.querySelector('#wsSignNav');
    if(signNav) signNav.remove();
    var signPane = root.querySelector('.ws-sign-pane');
    if(signPane) signPane.remove();
  }
  var win = {drive:drive, root:root, state:null, pane:'files', hist:[], hidx:-1, trash:null, transferHost:null};
  var th = root.querySelector('#wsTransferPane');
  if(th){ th.id = 'wsTransferPane-' + drive; win.transferHost = th; }
  var st = root.querySelector('#wsSettingsPane'); if(st) st.id = 'wsSettingsPane-' + drive;
  var tr = root.querySelector('#wsTrashPane'); if(tr) tr.id = 'wsTrashPane-' + drive;
  var x = root.querySelector('.modal-x');
  if(x){
    x.removeAttribute('data-close');
    x.onclick = function(ev){ ev.stopPropagation(); fmActivate(win); closeFilesModal(); };
  }
  root.addEventListener('pointerdown', function(){
    fmActivate(win);
  }, true);
  var rf = root.querySelector('#fmBtnRefresh');
  if(rf) rf.onclick = function(){ fmActivate(win); fmLoad(); };
  var vt = root.querySelector('#fmViewToggle');
  if(vt){
    var v = getFileViewMode() === 'icon' ? 'grid' : 'detail';
    vt.textContent = (v === 'grid') ? '≡' : '▦';
    vt.title = (v === 'grid') ? '切换到详细信息' : '切换到图标';
    vt.onclick = function(){ fmActivate(win); fmToggleView(); };
  }
  fmBindDrag(root, drive);
  bindFloatFocus(root);
  bindWorkspaceNavFor(win);
  return win;
}

function _shareHost(){
  return FM_CUR ? FM_CUR.root.querySelector('.ws-pane[data-pane="share"] > div') : null;
}

function loadSharePane(){
  var host = _shareHost();
  if(!host || !WS_DRIVE) return;
  if(driveTypeOf(WS_DRIVE) === 'baidu' && !DRIVE_STATUS[WS_DRIVE]){
    loadDriveCaps().then(function(){ if(WS_PANE === 'share') loadSharePane(); });
    return;
  }
  if(driveTypeOf(WS_DRIVE) === 'baidu' && !(DRIVE_STATUS[WS_DRIVE] || {}).web_ready){
    host.innerHTML = '<div class="ws-placeholder" style="display:flex;flex-direction:column;align-items:center;justify-content:center;padding:48px 0">'
      + '<div style="margin-bottom:14px;color:#666">分享功能需要先扫描登录百度网页版</div>'
      + '<button class="btn primary" id="baiduWebLoginBtn">请先登录</button></div>';
    host.querySelector('#baiduWebLoginBtn').onclick = function(){ openBaiduQRLogin(true, WS_DRIVE); };
    return;
  }
  host.innerHTML = '<div class="ws-trash-loading">加载中…</div>';
  fetch('api/share/' + encodeURIComponent(WS_DRIVE) + '/mine?page=1&page_size=100')
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
    .then(function(res){
      if(!res.ok){
        var em = _trashErrMsg(res);
        if(driveTypeOf(WS_DRIVE) === 'baidu' && /登录态|重新扫描|网页登录/.test(em)){ renderBaiduAuthExpired(host, em); return; }
        host.innerHTML = '<div class="ws-placeholder">' + esc(em) + '</div>'; return;
      }
      renderSharePane(host, res.d.items || []);
    })
    .catch(function(e){ host.innerHTML = '<div class="ws-placeholder">加载失败：' + esc(zhText(e)) + '</div>'; });
}

function renderSharePane(host, items){
  var html = '<div class="ws-trash-head"><div class="ws-trash-title">我的分享</div>'
    + '<div class="ws-trash-actions"><button class="btn" id="wsShareRefresh">刷新</button></div></div>';
  if(!items.length){
    html += '<div class="ws-placeholder"><div class="ws-ph-title">还没有分享</div><div>在文件上右键选择「创建分享…」</div></div>';
  } else {
    html += '<div class="ws-trash-table"><div class="ws-trash-row ws-trash-th"><span>名称</span><span>提取码</span><span>有效期</span><span>操作</span></div>';
    items.forEach(function(it, idx){
      html += '<div class="ws-trash-row ws-share-row" data-idx="' + idx + '">'
        + '<span class="ws-trash-name">' + esc(it.name || '') + '</span>'
        + '<span class="ws-trash-time">' + esc(it.access_code || '—') + '</span>'
        + '<span class="ws-trash-time">' + esc(it.expire_desc || '—') + '</span>'
        + '<span class="ws-share-ops"><button class="btn" data-share-copy="' + idx + '">复制链接</button>'
        + '<button class="btn danger" data-share-cancel="' + idx + '">取消分享</button></span></div>';
    });
    html += '</div>';
  }
  host.innerHTML = html;
  if(host.querySelector('#wsShareRefresh')) host.querySelector('#wsShareRefresh').onclick = loadSharePane;
  host.querySelectorAll('[data-share-copy]').forEach(function(b){
    b.onclick = function(){ var it = items[+b.getAttribute('data-share-copy')]; copyTextValue(shareCopyText(it.url, it.access_code), '链接已复制'); };
  });
  host.querySelectorAll('[data-share-cancel]').forEach(function(b){
    b.onclick = function(){
      var it = items[+b.getAttribute('data-share-cancel')];
      confirmAction('确定取消「' + esc(it.name || '') + '」的分享吗？<br><span style="font-size:12px;color:#999">取消后链接失效。</span>',
        {title:'取消分享', okText:'取消分享', okCls:'danger'}).then(function(yes){
          if(!yes) return;
          fetch('api/share/' + encodeURIComponent(WS_DRIVE) + '/cancel', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ids:[it.id]})})
            .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
            .then(function(res){
              if(!res.ok){ showToast(_trashErrMsg(res), 'danger'); return; }
              showToast('已取消分享', 'success'); loadSharePane();
            }).catch(function(e){ showToast('取消失败：' + e, 'danger'); });
        });
    };
  });
}

/* ---------- 光鸭分享设置（对齐光鸭网页端样式） ---------- */
var GY_TPL = {
  text: '',
  def: '光鸭云盘用户给你分享了：{{filename}}，点击链接或复制整段内容，打开「光鸭APP」即可获取。\n链接：{{link}}',
  loaded: false,
  drive: ''
};

function gyShareTitleHTML(title){
  return '<svg viewBox="0 0 24 24" width="18" height="18" style="vertical-align:-3px;margin-right:8px" fill="none" stroke="#111" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M22 2 11 13"/><path d="M22 2 15 22l-4-9-9-4 20-7z"/></svg>'
    + esc(title || '分享设置');
}

function gyLoadTemplate(){
  var _drv = WS_DRIVE || 'guangya';
  return fetch('api/share/' + encodeURIComponent(_drv) + '/template')
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      var d = res.d || {};
      if(!res.ok) throw new Error('模板加载失败');
      if(d.template){ GY_TPL.text = d.template; }
      if(d.default){ GY_TPL.def = d.default; }
      GY_TPL.drive = _drv;
      GY_TPL.loaded = true;
      return GY_TPL.text || GY_TPL.def;
    });
}

function gyTplLabel(){
  return ((GY_TPL.text || GY_TPL.def) === GY_TPL.def) ? '默认模板' : '自定义模板';
}

function tplChipEl(varName){
  var chip = document.createElement('span');
  chip.className = 'tpl-chip';
  chip.contentEditable = 'false';
  chip.dataset.var = varName;
  chip.textContent = varName === 'filename' ? '文件名' : '链接内容';
  return chip;
}

function tplRender(editor, tpl){
  editor.innerHTML = '';
  var re = /\{\{(filename|link)\}\}/g, last = 0, m;
  function appendText(text){
    if(!text) return;
    var parts = text.split('\n');
    for(var i = 0; i < parts.length; i++){
      if(i) editor.appendChild(document.createElement('br'));
      if(parts[i]) editor.appendChild(document.createTextNode(parts[i]));
    }
  }
  while((m = re.exec(tpl))){
    appendText(tpl.slice(last, m.index));
    editor.appendChild(tplChipEl(m[1]));
    last = m.index + m[0].length;
  }
  appendText(tpl.slice(last));
}

function tplSerialize(editor){
  var out = '';
  (function walk(node){
    for(var i = 0; i < node.childNodes.length; i++){
      var n = node.childNodes[i];
      if(n.nodeType === 3){ out += n.nodeValue; }
      else if(n.nodeName === 'BR'){ out += '\n'; }
      else if(n.nodeType === 1){
        if(n.classList && n.classList.contains('tpl-chip')){
          out += '{{' + (n.dataset.var || 'link') + '}}';
        }else if(n.nodeName === 'DIV' || n.nodeName === 'P'){
          if(out && out.charAt(out.length - 1) !== '\n') out += '\n';
          walk(n);
        }else{
          walk(n);
        }
      }
    }
  })(editor);
  return out.replace(/\u00a0/g, ' ').replace(/\n{3,}/g, '\n\n').trim();
}

function tplInsertChip(editor, varName){
  editor.focus();
  var chip = tplChipEl(varName);
  var sel = window.getSelection();
  if(sel && sel.rangeCount && editor.contains(sel.anchorNode)){
    var range = sel.getRangeAt(0);
    range.deleteContents();
    range.insertNode(chip);
    range.setStartAfter(chip);
    range.collapse(true);
    sel.removeAllRanges();
    sel.addRange(range);
  }else{
    editor.appendChild(chip);
  }
}

function openTemplateDialog(onSaved){
  var m = $('shareTemplateModal');
  var editor = $('shareTplEditor');
  if(!m || !editor) return;
  if(!editor.dataset.pasteBound){
    editor.dataset.pasteBound = '1';
    editor.addEventListener('paste', function(ev){
      ev.preventDefault();
      var text = (ev.clipboardData || window.clipboardData).getData('text/plain') || '';
      document.execCommand('insertText', false, text);
    });
    document.querySelectorAll('.tpl-insert .tpl-insert-btn').forEach(function(b){
      b.onclick = function(){ tplInsertChip(editor, b.getAttribute('data-var')); };
    });
  }
  var p = (GY_TPL.loaded && GY_TPL.drive === (WS_DRIVE || 'guangya'))
    ? Promise.resolve(GY_TPL.text || GY_TPL.def) : gyLoadTemplate();
  p.then(function(tpl){
    tplRender(editor, tpl);
    m.classList.add('active');
    if(typeof bindFloatFocus === 'function') bindFloatFocus(m);
    if(typeof bringFloatFront === 'function') bringFloatFront(m);
    var save = $('shareTplSave');
    save.onclick = function(){
      var t = tplSerialize(editor);
      if(!t){ showToast('模板内容不能为空', 'warning'); return; }
      if(t.length > 256){ showToast('模板内容超长，最多 256 个字符', 'warning'); return; }
      if(t.indexOf('{{link}}') < 0){ showToast('模板需包含链接变量', 'warning'); return; }
      save.disabled = true;
      fetch('api/share/' + encodeURIComponent(WS_DRIVE || 'guangya') + '/template', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({template:t})})
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
        .then(function(res){
          save.disabled = false;
          if(!res.ok){ showToast(_trashErrMsg(res), 'danger'); return; }
          GY_TPL.text = t; GY_TPL.loaded = true;
          showToast('模板保存成功', 'success');
          m.classList.remove('active');
          if(onSaved) onSaved(t);
        })
        .catch(function(e){ save.disabled = false; showToast('保存失败：' + e, 'danger'); });
    };
    var reset = $('shareTplReset');
    if(reset) reset.onclick = function(){
      tplRender(editor, GY_TPL.def);
      GY_TPL.text = GY_TPL.def; GY_TPL.loaded = true;
      showToast('已恢复默认模板', 'success');
      if(onSaved) onSaved(GY_TPL.def);
    };
  });
}

function openGyShareDialog(it){
  var expire = 0, mode = 'none';
  var m = $('gyShareModal');
  var body = $('gyShareBody');
  if(!m || !body) return;
  $('gyShareTitle').innerHTML = gyShareTitleHTML('分享设置');
  body.innerHTML = '<div class="gy-share">'
    + '<div class="gy-share-from">来自：<b>' + esc(it.name || '') + '</b></div>'
    + '<div class="gy-share-label">有效期</div>'
    + '<div class="gy-seg" id="gyExpireSeg">'
    + '<button type="button" class="gy-seg-btn" data-exp="1">1天</button>'
    + '<button type="button" class="gy-seg-btn" data-exp="7">7天</button>'
    + '<button type="button" class="gy-seg-btn" data-exp="30">30天</button>'
    + '<button type="button" class="gy-seg-btn active" data-exp="0">永久有效</button>'
    + '</div>'
    + '<div class="gy-share-label">提取码</div>'
    + '<div class="gy-seg" id="gyCodeSeg">'
    + '<button type="button" class="gy-seg-btn active" data-mode="none">无提取码</button>'
    + '<button type="button" class="gy-seg-btn" data-mode="random">随机生成</button>'
    + '<button type="button" class="gy-seg-btn" data-mode="custom">自定义</button>'
    + '</div>'
    + '<div class="gy-code-row" id="gyCodeRow" style="display:none">'
    + '<input id="gyShareCode" class="gy-code-input" type="text" maxlength="4" placeholder="输入 4 位字母或数字提取码">'
    + '</div>'
    + '<label class="gy-auto-code" id="gyAutoCodeRow" style="display:none"><input type="checkbox" id="gyAutoFillCode">自动填充提取码</label>'
    + '<div class="gy-share-label">分享链接模板</div>'
    + '<button type="button" class="gy-tpl-entry" id="gyTplEntry"><span class="tpl-entry-name">' + gyTplLabel() + '</span><span class="tpl-entry-arrow">›</span></button>'
    + '<button type="button" class="gy-create-btn" id="gyCreateBtn">创建链接</button>'
    + '<div class="gy-share-tip">严禁分享色情、暴力以及其他违法违规内容，否则封号处理</div>'
    + '</div>';
  m.classList.add('active');
  if(typeof bindFloatFocus === 'function') bindFloatFocus(m);
  if(typeof bringFloatFront === 'function') bringFloatFront(m);

  document.querySelectorAll('#gyExpireSeg .gy-seg-btn').forEach(function(b){
    b.onclick = function(){
      expire = parseInt(b.getAttribute('data-exp'), 10) || 0;
      document.querySelectorAll('#gyExpireSeg .gy-seg-btn').forEach(function(x){ x.classList.toggle('active', x === b); });
    };
  });
  document.querySelectorAll('#gyCodeSeg .gy-seg-btn').forEach(function(b){
    b.onclick = function(){
      mode = b.getAttribute('data-mode');
      document.querySelectorAll('#gyCodeSeg .gy-seg-btn').forEach(function(x){ x.classList.toggle('active', x === b); });
      var row = $('gyCodeRow');
      if(row) row.style.display = (mode === 'custom') ? '' : 'none';
      var autoRow = $('gyAutoCodeRow');
      if(autoRow) autoRow.style.display = (mode === 'random') ? '' : 'none';
    };
  });
  $('gyTplEntry').onclick = function(){
    openTemplateDialog(function(tpl){
      var n = $('gyTplEntry') && $('gyTplEntry').querySelector('.tpl-entry-name');
      if(n) n.textContent = (tpl === GY_TPL.def ? '默认模板' : '自定义模板');
    });
  };
  $('gyCreateBtn').onclick = function(){
    var code = ($('gyShareCode') || {}).value || '';
    if(mode === 'custom' && !/^[A-Za-z0-9]{4}$/.test(code)){
      showToast('光鸭自定义提取码需为 4 位字母或数字', 'warning'); return;
    }
    var payload = {
      file_id: it.id, name: it.name || '', expire_days: expire,
      access_mode: mode, access_code: code,
      guest_fill: false, free_extract: true, paid: false, pay_amount: 0, resource_desc: '',
      auto_fill_code: mode === 'random' && !!($('gyAutoFillCode') && $('gyAutoFillCode').checked)
    };
    var btn = $('gyCreateBtn');
    btn.disabled = true;
    fetch('api/share/' + encodeURIComponent(WS_DRIVE || 'guangya') + '/create', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)})
      .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
      .then(function(res){
        btn.disabled = false;
        if(!res.ok){ showToast(_trashErrMsg(res), 'danger'); return; }
        gyShowShareResult(payload, res.d || {});
      })
      .catch(function(e){ btn.disabled = false; showToast('创建失败：' + e, 'danger'); });
  };

  if(!GY_TPL.loaded || GY_TPL.drive !== (WS_DRIVE || 'guangya')){
    gyLoadTemplate().then(function(){
      var n = $('gyTplEntry') && $('gyTplEntry').querySelector('.tpl-entry-name');
      if(n) n.textContent = gyTplLabel();
    });
  }
}

function gyShowShareResult(payload, d){
  var tpl = GY_TPL.text || GY_TPL.def;
  var text = tpl.replace(/\{\{filename\}\}/g, '「' + (payload.name || '') + '」')
                .replace(/\{\{link\}\}/g, d.url || '');
  $('gyShareTitle').innerHTML = gyShareTitleHTML('分享创建成功');
  $('gyShareBody').innerHTML = '<div class="gy-share">'
    + '<div class="gy-result-ok">✓ 分享链接创建成功</div>'
    + '<div class="gy-share-label">分享链接</div>'
    + '<div class="gy-result-link">' + esc(d.url || '') + '</div>'
    + (d.access_code ? '<div class="gy-share-label">提取码</div><div class="gy-result-code">' + esc(d.access_code) + '</div>' : '')
    + '<div class="gy-share-label">分享文案</div>'
    + '<div class="gy-result-text">' + esc(text) + '</div>'
    + '<button type="button" class="gy-create-btn" id="gyCopyShareText">复制分享文案</button>'
    + '</div>';
  var btn = $('gyCopyShareText');
  if(btn) btn.onclick = function(){ copyTextValue(text, '分享文案已复制'); };
}

function openShareDialog(items){
  var it = (items || [])[0];
  var s = fmState();
  if(!it || !s) return;
  var drive = s.drive;
  var dt = driveTypeOf(drive);
  if(dt === 'guangya'){ openGyShareDialog(it); return; }
  var expires = dt === 'quark'
    ? [{v:1,t:'1 天'},{v:7,t:'7 天'},{v:30,t:'30 天'},{v:60,t:'60 天'},{v:100,t:'100 天'},{v:0,t:'永久有效'}]
    : [{v:1,t:'1 天'},{v:7,t:'7 天'},{v:30,t:'30 天'},{v:0,t:'永久有效'}];
  var modes;
  if(dt === 'quark'){
    modes = [{v:'none',t:'公开链接'},{v:'random',t:'私密链接（随机提取码）'}];
  }else if(dt === 'guangya'){
    modes = [{v:'none',t:'无提取码'},{v:'random',t:'随机提取码'},{v:'custom',t:'自定义提取码'}];
  }else if(dt === 'cloud189'){
    modes = [{v:'none',t:'公开链接'},{v:'random',t:'私密链接（提取码）'}];
  }else if(dt === 'alipan'){
    modes = [{v:'none',t:'无提取码'},{v:'random',t:'随机提取码'},{v:'custom',t:'自定义提取码'}];
  }else{
    modes = [{v:'none',t:'无提取码'},{v:'random',t:'随机提取码'},{v:'custom',t:'自定义提取码'},{v:'paid',t:'付费提取'}];
  }
  var expire = dt === 'quark' ? 0 : 0;
  var mode = 'none';
  var html = '<div class="share-dialog">'
    + '<div class="share-item"><span class="share-item-ico">' + fileTypeIcon(it.name, it.is_dir) + '</span><span class="share-item-name">' + esc(it.name || '') + '</span></div>'
    + '<div class="share-section"><div class="share-label">分享主题</div>'
    + '<input id="shareTitle" class="share-input" type="text" maxlength="100" value="' + esc(it.name || '') + '"></div>'
    + '<div class="share-section"><div class="share-label">有效期</div><div class="share-seg" id="shareExpireSeg" style="grid-template-columns:repeat(' + Math.min(4, expires.length) + ',1fr)">';
  expires.forEach(function(x){ html += '<button type="button" class="share-pill' + (x.v === expire ? ' active' : '') + '" data-exp="' + x.v + '">' + x.t + '</button>'; });
  html += '</div></div>'
    + '<div class="share-section"><div class="share-label">分享形式</div><div class="share-seg" id="shareModeSeg" style="grid-template-columns:repeat(' + modes.length + ',1fr)">';
  modes.forEach(function(x){ html += '<button type="button" class="share-pill' + (x.v === mode ? ' active' : '') + '" data-mode="' + x.v + '"' + (x.disabled ? ' disabled title="需在网页版开通"' : '') + '>' + x.t + '</button>'; });
  html += '</div>';
  if(dt === 'pan123' || dt === 'guangya' || dt === 'alipan'){
    var codeMax = (dt === 'guangya' || dt === 'alipan') ? 4 : 8;
    var codePh = (dt === 'guangya' || dt === 'alipan') ? '输入 4 位字母或数字提取码' : '输入 4-8 位字母或数字提取码';
    var codeHint = dt === 'guangya' ? '光鸭自定义提取码为 4 位' : (dt === 'alipan' ? '阿里云盘自定义提取码为 4 位' : '创建后由 123 云盘随机生成提取码');
    html += '<div class="share-custom" id="shareCodeRow" style="display:none">'
      + '<input id="shareCode" class="share-input" type="text" maxlength="' + codeMax + '" placeholder="' + codePh + '">'
      + '<div class="share-hint">' + codeHint + '</div></div>'
      + '<label class="gy-auto-code" id="shareAutoCodeRow" style="display:none"><input type="checkbox" id="shareAutoFillCode">自动填充提取码</label>';
  }
  if(dt === 'pan123'){
    html += '<div class="share-custom" id="sharePayRow" style="display:none">'
      + '<div class="share-label" style="margin-top:10px">付费金额（元）</div>'
      + '<input id="sharePayAmount" class="share-input" type="text" maxlength="4" placeholder="1-9999 元">'
      + '<div class="share-label" style="margin-top:10px">资源描述</div>'
      + '<textarea id="sharePayDesc" class="share-input" rows="3" maxlength="200" placeholder="描述付费资源内容，平台会审核"></textarea></div>';
  }
  html += '</div>';
  if(dt === 'pan123'){
    html += '<div class="share-section"><div class="share-label">分享流量包 <span class="share-badge">需充值</span></div>'
      + '<div class="share-checks"><label><input type="checkbox" id="shareGuest"> 游客免登录提取</label>'
      + '<label><input type="checkbox" id="shareFree" checked> 免费用户提取</label></div></div>';
  }
  html += '</div>';

  $('confirmActionTitle').textContent = dt === 'quark' ? '创建分享' : '分享链接设置';
  var cm = $('confirmActionModal'); cm.classList.remove('task-float');
  var box = cm.querySelector('.modal');
  if(box){ box.classList.remove('modal-tall'); box.classList.add('modal-share'); }
  $('confirmActionMsg').innerHTML = html;
  var ok = $('confirmActionOkBtn'), cancel = $('confirmActionCancelBtn');
  ok.style.display = ''; ok.textContent = '创建链接'; ok.className = 'btn primary';
  if(cancel){ cancel.style.display = ''; cancel.textContent = '取消'; cancel.onclick = function(){ resetHomeModal(); }; }
  $('confirmActionExtra').style.display = 'none';
  resetConfirmModalPos(); cm.classList.add('active'); bindFloatFocus(cm); bringFloatFront(cm);

  function syncMode(){
    var row = $('shareCodeRow');
    if(row) row.style.display = (mode === 'custom') ? '' : 'none';
    var payRow = $('sharePayRow');
    if(payRow) payRow.style.display = (mode === 'paid') ? '' : 'none';
    var autoCodeRow = $('shareAutoCodeRow');
    if(autoCodeRow) autoCodeRow.style.display = (mode === 'random') ? '' : 'none';
    document.querySelectorAll('#shareModeSeg .share-pill').forEach(function(b){
      b.classList.toggle('active', b.getAttribute('data-mode') === mode);
    });
  }
  document.querySelectorAll('#shareModeSeg .share-pill').forEach(function(b){
    b.onclick = function(){ if(b.disabled) return; mode = b.getAttribute('data-mode'); syncMode(); };
  });
  document.querySelectorAll('#shareExpireSeg .share-pill').forEach(function(b){
    b.onclick = function(){
      expire = parseInt(b.getAttribute('data-exp'), 10) || 0;
      document.querySelectorAll('#shareExpireSeg .share-pill').forEach(function(x){ x.classList.toggle('active', x === b); });
    };
  });
  syncMode();

  ok.onclick = function(){
    var body = {
      file_id: it.id,
      name: ($('shareTitle') || {}).value || it.name,
      expire_days: expire,
      access_mode: mode,
      access_code: ($('shareCode') || {}).value || '',
      guest_fill: !!($('shareGuest') && $('shareGuest').checked),
      free_extract: !$('shareFree') || $('shareFree').checked,
      paid: mode === 'paid',
      pay_amount: parseFloat(($('sharePayAmount') || {}).value || '0') || 0,
      resource_desc: ($('sharePayDesc') || {}).value || '',
      auto_fill_code: mode === 'random' && !!($('shareAutoFillCode') && $('shareAutoFillCode').checked),
    };
    var codeRe = (dt === 'guangya' || dt === 'alipan') ? /^[A-Za-z0-9]{4}$/ : /^[A-Za-z0-9]{4,8}$/;
    if(mode === 'custom' && !codeRe.test(body.access_code)){ showToast((dt === 'guangya' ? '光鸭' : (dt === 'alipan' ? '阿里云盘' : '')) + '自定义提取码需为 4 位字母或数字', 'warning'); return; }
    if(mode === 'paid' && !(body.pay_amount >= 1 && body.pay_amount <= 9999)){ showToast('付费金额范围 1-9999 元', 'warning'); return; }
    if(mode === 'paid' && !body.resource_desc.trim()){ showToast('请填写资源描述', 'warning'); return; }
    ok.disabled = true;
    fetch('api/share/' + encodeURIComponent(drive) + '/create', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)})
      .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
      .then(function(res){
        ok.disabled = false;
        if(!res.ok){
          var msg = _trashErrMsg(res);
          if(dt === 'alipan' && /分享次数|已达上限|上限/.test(msg)){
            confirmAction(esc(zhText(msg)), {title:'分享次数已达上限', okText:'知道了', hideCancel:true});
            return;
          }
          showToast(msg, 'danger'); return;
        }
        var d = res.d;
        $('confirmActionTitle').textContent = dt === 'quark' ? '分享创建成功' : '分享链接创建成功';
        $('confirmActionMsg').innerHTML = '<div class="share-dialog">'
          + '<div class="share-result-ok">✓ 分享链接创建成功</div>'
          + '<div class="share-result"><div class="share-result-row"><span>主题</span><b>' + esc(body.name) + '</b></div>'
          + '<div class="share-result-row"><span>链接</span><b class="share-link">' + esc(d.url) + '</b></div>'
          + (d.access_code ? '<div class="share-result-row"><span>提取码</span><b class="share-code">' + esc(d.access_code) + '</b></div>' : '')
          + '<div class="share-result-row"><span>有效期</span><b>' + esc(d.expire_desc || '') + '</b></div></div>'
          + '</div>';
        ok.textContent = '复制链接'; ok.disabled = false;
        ok.onclick = function(){ copyTextValue(shareCopyText(d.url, d.access_code), '链接已复制'); };
        if(cancel){ cancel.textContent = '完成'; cancel.onclick = function(){ resetHomeModal(); loadSharePane(); }; }
      })
      .catch(function(e){ ok.disabled = false; showToast('创建失败：' + e, 'danger'); });
  };
}

function directEnable(it){
  fetch('api/direct/' + encodeURIComponent(WS_DRIVE || 'pan123') + '/enable', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({file_id:it.id})})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
    .then(function(res){
      if(!res.ok){ showToast(_trashErrMsg(res), 'danger'); return; }
      showToast('已启用直链空间', 'success'); fmLoad();
    }).catch(function(e){ showToast('启用失败：' + e, 'danger'); });
}
function directDisable(it){
  fetch('api/direct/' + encodeURIComponent(WS_DRIVE || 'pan123') + '/disable', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({file_id:it.id})})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
    .then(function(res){
      if(!res.ok){ showToast(_trashErrMsg(res), 'danger'); return; }
      showToast('已禁用直链空间', 'success'); fmLoad();
    }).catch(function(e){ showToast('禁用失败：' + e, 'danger'); });
}
function directGetLink(it){
  fetch('api/direct/' + encodeURIComponent(WS_DRIVE || 'pan123') + '/links', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ids:[it.id], link_type:1})})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
    .then(function(res){
      if(!res.ok){ showToast(_trashErrMsg(res), 'danger'); return; }
      var x = (res.d.items || [])[0] || {};
      if(!x.url){ showToast('未返回直链地址', 'danger'); return; }
      copyTextValue(x.url, '直链已复制');
    }).catch(function(e){ showToast('获取直链失败：' + e, 'danger'); });
}
function loadDirectPane(){
  var host = FM_CUR ? FM_CUR.root.querySelector('.ws-pane[data-pane="direct"] > div') : null;
  if(!host) return;
  host.innerHTML = '<div class="ws-trash-loading">加载中…</div>';
  Promise.all([
    fetch('api/direct/' + encodeURIComponent(WS_DRIVE || 'pan123') + '/info').then(function(r){ return r.json(); }),
    fetch('api/direct/' + encodeURIComponent(WS_DRIVE || 'pan123') + '/links?page=1&page_size=100').then(function(r){ return r.json(); })
  ]).then(function(arr){
    var d = arr[0] || {}, list = arr[1] || {};
    var html = '<div class="ws-direct-page">'
      + '<div class="ws-trash-head"><div class="ws-trash-title">直链空间</div><div class="ws-trash-actions"><button class="btn" id="wsDirectRefresh">刷新</button></div></div>'
      + '<div class="ws-direct-card"><div><span>剩余直链流量</span><b>' + fmtSize(d.balanceBytes || 0) + '</b></div>'
      + '<div><span>今日已用</span><b>' + fmtSize(d.yesterdayBytes || 0) + '</b></div></div>'
      + '<div class="ws-direct-tip" style="margin-bottom:12px">在文件页右键文件夹「启用直链空间」，进入该文件夹后右键子文件「获取直链链接」。直链永久有效，文件删除后失效。</div>';
    var items = list.items || [];
    if(!items.length){
      html += '<div class="ws-placeholder"><div class="ws-ph-title">暂无直链</div><div>启用直链空间并获取链接后会显示在这里</div></div>';
    } else {
      html += '<div class="ws-trash-table"><div class="ws-trash-row ws-trash-th"><span>文件</span><span>大小</span><span></span></div>';
      items.forEach(function(it, idx){
        html += '<div class="ws-trash-row"><span class="ws-trash-name">' + esc(it.name || '') + '</span>'
          + '<span class="ws-trash-size">' + fmtSize(it.size || 0) + '</span>'
          + '<span class="ws-share-ops"><button class="btn" data-direct-copy="' + idx + '">复制直链</button></span></div>';
      });
      html += '</div>';
    }
    html += '</div>';
    host.innerHTML = html;
    if(host.querySelector('#wsDirectRefresh')) host.querySelector('#wsDirectRefresh').onclick = loadDirectPane;
    host.querySelectorAll('[data-direct-copy]').forEach(function(b){
      b.onclick = function(){ copyTextValue(items[+b.getAttribute('data-direct-copy')].url, '直链已复制'); };
    });
  }).catch(function(e){ host.innerHTML = '<div class="ws-placeholder">加载失败：' + esc(zhText(e)) + '</div>'; });
}

function _backupHost(){
  return FM_CUR ? FM_CUR.root.querySelector('.ws-pane[data-pane="backup"] > div') : null;
}
function stopBackupTimer(){ if(BK_TIMER){ clearInterval(BK_TIMER); BK_TIMER = null; } }
function loadBackupPane(){
  stopBackupTimer();
  var host = _backupHost();
  if(!host) return;
  host.innerHTML = '<div class="ws-trash-loading">加载中…</div>';
  fetch('api/backup/plans').then(function(r){ return r.json(); }).then(function(d){
    var items = d.items || [];
    var html = '<div class="ws-trash-head"><div class="ws-trash-title">备份计划</div>'
      + '<div class="ws-trash-actions"><button class="btn primary" id="wsBackupAdd">新建备份计划</button>'
      + '<button class="btn" id="wsBackupRefresh">刷新</button></div></div>';
    if(!items.length){
      html += '<div class="ws-placeholder"><div class="ws-ph-title">还没有备份计划</div><div>新建计划后，本地目录会严格镜像到云端目标目录</div></div>';
    } else {
      html += '<div class="ws-trash-table"><div class="ws-trash-row ws-trash-th"><span>名称</span><span>本地目录</span><span>云端目标</span><span>状态</span><span>操作</span></div>';
      items.forEach(function(p, idx){
        html += '<div class="ws-trash-row"><span class="ws-trash-name">' + esc(p.name || '') + '</span>'
          + '<span class="ws-trash-time">' + esc(p.local_path || '') + '</span>'
          + '<span class="ws-trash-time">' + esc((p.remote_name || p.remote_id || '') + ' / ' + (p.drive || '')) + '</span>'
          + '<span class="ws-trash-time">' + esc(p.last_status || 'idle')
          + (p.stats && Object.keys(p.stats).length ? '<br>' + esc(JSON.stringify(p.stats)) : '')
          + (p.last_error ? '<br>' + esc(zhText(p.last_error)) : '') + '</span>'
          + '<span class="ws-share-ops">'
          + '<button class="btn" data-bk-edit="' + idx + '">编辑</button>'
          + '<button class="btn" data-bk-scan="' + idx + '">扫描</button>'
          + '<button class="btn" data-bk-run="' + idx + '">运行</button>'
          + '<button class="btn" data-bk-stop="' + idx + '">停止</button>'
          + '<button class="btn danger" data-bk-del="' + idx + '">删除</button></span></div>';
      });
      html += '</div>';
    }
    host.innerHTML = html;
    if(host.querySelector('#wsBackupRefresh')) host.querySelector('#wsBackupRefresh').onclick = loadBackupPane;
    if(host.querySelector('#wsBackupAdd')) host.querySelector('#wsBackupAdd').onclick = function(){ openBackupPlanDialog(null); };
    host.querySelectorAll('[data-bk-edit]').forEach(function(b){ b.onclick = function(){ openBackupPlanDialog(items[+b.getAttribute('data-bk-edit')]); }; });
    host.querySelectorAll('[data-bk-del]').forEach(function(b){
      b.onclick = function(){
        var p = items[+b.getAttribute('data-bk-del')];
        confirmAction('确定删除备份计划「' + esc(p.name || '') + '」吗？', {title:'删除计划', okText:'删除', okCls:'danger'}).then(function(yes){
          if(!yes) return;
          fetch('api/backup/plans/' + encodeURIComponent(p.id), {method:'DELETE'}).then(function(){ loadBackupPane(); });
        });
      };
    });
    host.querySelectorAll('[data-bk-scan]').forEach(function(b){
      b.onclick = function(){
        var p = items[+b.getAttribute('data-bk-scan')];
        b.disabled = true;
        fetch('api/backup/plans/'+encodeURIComponent(p.id)+'/scan',{method:'POST'})
          .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
          .then(function(res){
            b.disabled = false;
            if(!res.ok){ showToast(_trashErrMsg(res),'danger'); return; }
            var d = res.d, sm = d.summary || {};
            var lines = [];
            Object.keys(sm).forEach(function(k){ lines.push(k + ': ' + sm[k]); });
            confirmAction('本地 ' + d.local + ' 项，云端 ' + d.remote + ' 项，共 ' + d.action_count + ' 个动作<br><br>'
              + (lines.length
                  ? lines.map(function(x){ return esc(x); }).join('<br>')
                  : '没有变化'),
              {title:'扫描结果', okText:'知道了', hideCancel:true});
          }).catch(function(e){ b.disabled=false; showToast('扫描失败：'+e,'danger'); });
      };
    });
    host.querySelectorAll('[data-bk-run]').forEach(function(b){
      b.onclick = function(){ var p=items[+b.getAttribute('data-bk-run')]; fetch('api/backup/plans/'+encodeURIComponent(p.id)+'/run',{method:'POST'}).then(loadBackupPane); };
    });
    host.querySelectorAll('[data-bk-stop]').forEach(function(b){
      b.onclick = function(){ var p=items[+b.getAttribute('data-bk-stop')]; fetch('api/backup/plans/'+encodeURIComponent(p.id)+'/stop',{method:'POST'}).then(loadBackupPane); };
    });
    if(items.some(function(p){ return p.last_status === 'running' || p.last_status === 'queued'; })){
      BK_TIMER = setInterval(loadBackupPane, 2000);
    }
  }).catch(function(e){ host.innerHTML = '<div class="ws-placeholder">加载失败：' + esc(zhText(e)) + '</div>'; });
}
function openBackupPlanDialog(plan){
  var s = fmState();
  if(!s) return;
  var cur = fmCurDir();
  var editing = !!plan;
  plan = plan || {};
  var html = '<div style="text-align:left">'
    + '<div class="form-row"><label>计划名称</label><input id="bkName" type="text" style="width:100%;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px" value="' + esc(plan.name || '') + '"></div>'
    + '<div class="form-row"><label>本地目录</label><div style="display:flex;gap:8px"><input id="bkLocal" type="text" readonly style="flex:1;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px" value="' + esc(plan.local_path || '') + '"><button class="btn" id="bkPickLocal">选择</button></div></div>'
    + '<div class="form-row"><label>云端目标</label><div style="display:flex;gap:8px"><input id="bkRemote" type="text" readonly style="flex:1;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px" value="' + esc(plan.remote_name || cur.name || '') + '"><button class="btn" id="bkUseCur">使用当前目录</button></div></div>'
    + '<div class="form-row"><label>同步间隔</label><select id="bkInterval" style="width:100%;padding:8px 10px;border:1px solid #e8e8e8;border-radius:8px">'
    + [30,60,360,720,1440].map(function(n){ return '<option value="' + n + '"' + (Number(plan.interval_minutes || 60) === n ? ' selected' : '') + '>' + (n < 60 ? n + ' 分钟' : (n / 60) + ' 小时') + '</option>'; }).join('')
    + '</select></div>'
    + '<div class="ws-settings-note">严格镜像：本地删除会移入云端回收站，本地移动/重命名会同步到云端，首次同步也会删除云端多余内容。</div></div>';
  $('confirmActionTitle').textContent = editing ? '编辑备份计划' : '新建备份计划';
  _resetConfirmBoxStyles();
  var cm = $('confirmActionModal');
  $('confirmActionMsg').innerHTML = html;
  var remote = {id: plan.remote_id || (cur.id || '0'), name: plan.remote_name || cur.name || ''};
  $('bkUseCur').onclick = function(){ remote = {id: cur.id, name: cur.name}; $('bkRemote').value = cur.name || ''; };
  $('bkPickLocal').onclick = function(){ pickNasDir(function(path){ $('bkLocal').value = path; }); };
  var ok = $('confirmActionOkBtn'), cancel = $('confirmActionCancelBtn');
  ok.style.display=''; ok.textContent='保存'; ok.className='btn primary';
  if(cancel){ cancel.textContent='取消'; cancel.onclick=function(){ resetHomeModal(); }; }
  $('confirmActionExtra').style.display='none';
  resetConfirmModalPos(); cm.classList.add('active'); bindFloatFocus(cm); bringFloatFront(cm);
  ok.onclick = function(){
    var body = {name:($('bkName')||{}).value||'',
                drive: editing ? (plan.drive || s.drive) : s.drive,
                local_path:($('bkLocal')||{}).value||'',
                remote_id:remote.id, remote_name:remote.name,
                interval_minutes:parseInt(($('bkInterval')||{}).value||'60',10)||60,
                enabled: editing ? (plan.enabled !== false) : true};
    if(!body.local_path){ showToast('请选择本地目录','warning'); return; }
    if(ok.disabled) return;   // 双击保存会创建两条计划
    ok.disabled = true;
    var url = editing ? 'api/backup/plans/'+encodeURIComponent(plan.id) : 'api/backup/plans';
    fetch(url,{method:editing?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
      .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
      .then(function(res){ ok.disabled=false; if(!res.ok){ showToast(_trashErrMsg(res),'danger'); return; } resetHomeModal(); loadBackupPane(); })
      .catch(function(e){ ok.disabled=false; showToast('保存失败：'+e,'danger'); });
  };
}

function openFilesModal(drive){
  var win = FM_WINDOWS[drive];
  if(!win){
    win = fmMakeWindow(drive);
    FM_WINDOWS[drive] = win;
  }
  fmActivate(win);
  if(!win.state){
    win.state = {
      drive: drive,
      stack: [{id:'0', name: driveAccountName(drive) || driveDisplayName(driveTypeOf(drive))}],
      items: [],
      view: (getFileViewMode() === 'icon' ? 'grid' : 'detail'),
      selected: new Set()
    };
    win.hist = [win.state.stack.slice()];
    win.hidx = 0;
  }else{
    // 所有文件浏览器共用一份视图模式：每次打开都按共享值同步
    win.state.view = (getFileViewMode() === 'icon' ? 'grid' : 'detail');
  }
  var host = win.root;
  host.classList.add('active');
  var _vt = host.querySelector('#fmViewToggle');
  if(_vt){
    _vt.textContent = (win.state.view === 'grid') ? '≡' : '▦';
    _vt.title = (win.state.view === 'grid') ? '切换到详细信息' : '切换到图标';
  }
  var _t = host.querySelector('#fmTitle');
  if(_t){
    var _ico = driveIconUrl(driveTypeOf(drive));
    var _nm = driveAccountName(drive) || driveDisplayName(driveTypeOf(drive));
    _t.innerHTML = '<img src="' + _ico + '" alt="" draggable="false"'
      + ' style="width:20px;height:20px;border-radius:5px;object-fit:contain;'
      + 'vertical-align:-4px;margin-right:6px">' + esc(_nm);
  }
  var fab = document.querySelector('#homeTaskFab .fab-task-home');
  if(fab) fab.classList.add('above-modal');
  var sn = host.querySelector('#wsSignNav');
  if(sn) sn.style.display = (driveTypeOf(drive) === 'quark') ? '' : 'none';
  var dn = host.querySelector('.ws-nav-item[data-ws="direct"]');
  if(dn) dn.style.display = (driveTypeOf(drive) === 'pan123') ? '' : 'none';
  applyDriveCaps(drive, host);
  if(win.pane && win.pane !== 'files' && win.pane !== 'settings' && win.pane !== 'transfer' && win.pane !== 'trash' && win.pane !== 'sign'){
    win.pane = 'files';
  }
  wsSwitch(win.pane || 'files');
  if(win.pane === 'files'){
    fmRenderBreadcrumb();
    fmBindSearch(win);
    fmLoad();
  }
}

function closeFilesModal(){
  var win = FM_CUR;
  if(!win) return;
  win.root.classList.remove('active');
  // 只停文件管理器自己的传输面板；独立的任务中心弹窗要恢复轮询
  if(typeof stopTaskPanel === 'function') stopTaskPanel(win.transferHost && win.transferHost.id);
  if(typeof tkResumeVisiblePanel === 'function') tkResumeVisiblePanel();
  if(typeof stopBackupTimer === 'function') stopBackupTimer();
  var other = null;
  Object.keys(FM_WINDOWS).forEach(function(k){
    var w = FM_WINDOWS[k];
    if(w !== win && w.root.classList.contains('active')) other = w;
  });
  if(other){ fmActivate(other); }
  else { WS_DRIVE = null; WS_PANE = 'files'; FM_CUR = null; }
  CLIP = null;
  if(typeof fmCloseMenu === 'function') fmCloseMenu();
}

function fmCurDir(){
  var s = fmState();
  return s ? s.stack[s.stack.length - 1] : null;
}

function fmPathText(){
  var s = fmState();
  if(!s) return '';
  return s.stack.map(function(x, i){ return i === 0 ? '根目录' : x.name; }).join(' / ');
}

/* 文件管理器底部属性栏（参考 Windows 详细信息） */
function fmRenderProps(){
  var s = fmState();
  var box = fmEl('fmProps');
  if(!s || !box) return;
  var d = fmCurDir() || {id: '0', name: '根目录'};
  var picked = s.items.filter(function(x){ return s.selected.has(x.id); });
  function row(k, v){
    return '<span class="fp"><b>' + k + '：</b>' + esc(v == null ? '—' : v) + '</span>';
  }
  function rowCopy(k, v, cls){
    var txt = (v == null ? '—' : v);
    return '<span class="fp"><b>' + k + '：</b>'
      + '<span class="props-val ' + (cls || '') + '" title="' + esc(String(txt)) + '">'
      + esc(txt) + '</span>'
      + '<button class="btn" type="button" onclick="copyPropsValue(this)">复制</button></span>';
  }
  var main = '';
  if(picked.length === 1){
    var it = picked[0];
    var typ = it.is_dir ? '文件夹' : (it.format
        || (it.name && it.name.indexOf('.') >= 0
            ? (it.name.split('.').pop().toUpperCase() + ' 文件') : '文件'));
    var _isz = it.is_dir
      ? (driveTypeOf(s.drive) === 'pan123' ? fmtSize(it.size) : '—')
      : fmtSize(it.size);
    main = rowCopy('名称', it.name, 'props-name')
         + row('类型', typ)
         + row('大小', _isz)
         + row('修改时间', it.mtime ? fmtTime(it.mtime) : '—');
  } else if(picked.length > 1){
    var total = 0, allSize = true;
    picked.forEach(function(x){
      if(x.is_dir && driveTypeOf(s.drive) !== 'pan123') allSize = false;
      else total += Number(x.size || 0);
    });
    main = row('已选择', picked.length + ' 项')
         + row('总大小', allSize ? fmtSize(total) : '—');
  } else {
    var _dsize = (d.id !== '0' && driveTypeOf(s.drive) === 'pan123' && d.size != null)
      ? fmtSize(d.size) : '—';
    main = rowCopy('名称', d.name || '根目录', 'props-name')
         + row('类型', '文件夹')
         + row('大小', _dsize)
         + row('修改时间', '—')
         + row('项目数', s.items.length + ' 项');
  }
  var idLabel = '文件夹ID', idVal = d.id || '0';
  if(picked.length === 1){
    idLabel = picked[0].is_dir ? '文件夹ID' : '文件ID';
    idVal = picked[0].id;
  }
  box.innerHTML = '<div class="fm-props-main">' + main + '</div>'
    + '<div class="fm-props-sub">'
    + '<span class="fp"><b>位置：</b><span class="props-val props-path" title="'
    + esc(fmPathText()) + '">' + esc(fmPathText()) + '</span>'
    + '<button class="btn" type="button" onclick="copyPropsValue(this)">复制</button></span>'
    + '<span class="fp"><b>' + idLabel + '：</b><span class="props-id" title="'
    + esc(String(idVal)) + '">' + esc(String(idVal)) + '</span>'
    + '<button class="btn" type="button" onclick="copyPropsId(this)">复制</button></span>'
    + '</div>';
}


/* ---------- 弹窗文件管理器：全局导航历史（Windows 风格） ---------- */
/* 历史栈按窗口保存在 win.hist / win.hidx */

function fmHistReset(){
  var s = fmState();
  if(!s) return;
  fmWin().hist = [s.stack.slice()];
  fmWin().hidx = 0;
}

function fmSearchScope(){
  try {
    return localStorage.getItem('fm_search_scope') === 'all' ? 'all' : 'current';
  } catch(e) {
    return 'current';
  }
}

function fmSearchPlaceholder(scope){
  return (scope || fmSearchScope()) === 'all' ? '搜索整个网盘…' : '搜索当前目录…';
}

function fmSyncScopeUI(){
  var v = fmSearchScope();
  document.querySelectorAll('#fmSearchScope').forEach(function(sel){ sel.value = v; });
  document.querySelectorAll('#fmSearchInput').forEach(function(inp){
    inp.placeholder = fmSearchPlaceholder(v);
  });
}

function fmScrollParent(el){
  // 列表自身就是滚动容器（.modal.fm-modal .filelist 设了 overflow-y:auto），
  // 所以从元素本身开始找，而不是从父级开始。
  var p = el;
  while(p && p !== document.body && p !== document.documentElement){
    var st = window.getComputedStyle(p);
    if(/(auto|scroll)/.test(String(st.overflowY))) return p;
    p = p.parentElement;
  }
  return window;
}

function fmSearchUrl(s, dirId, page, cursor){
  var q = s.search || {};
  return 'api/drive/' + encodeURIComponent(s.drive) + '/search?q='
    + encodeURIComponent(q.keyword || '')
    + '&folder_id=' + encodeURIComponent(dirId || '0')
    + '&page=' + encodeURIComponent(page || 1)
    + '&limit=100'
    + '&scope=' + encodeURIComponent(q.scope || 'current')
    + '&cursor=' + encodeURIComponent(cursor || '');
}

/* 所有导航（进入/上级/面包屑/侧键后退前进）都从这里走 */
function fmBindSearch(win){
  if(!win || !win.root) return;
  var input = win.root.querySelector('#fmSearchInput');
  var wrap = input ? input.parentElement : null;
  var go = win.root.querySelector('#fmSearchGo');
  var clear = win.root.querySelector('#fmSearchClear');
  var scopeSel = win.root.querySelector('#fmSearchScope');
  if(!input || input.dataset.bound === '1') return;
  input.dataset.bound = '1';
  if(scopeSel){
    scopeSel.value = fmSearchScope();
    scopeSel.onchange = function(){
      var val = scopeSel.value === 'all' ? 'all' : 'current';
      try { localStorage.setItem('fm_search_scope', val); } catch(e) {}
      fmSyncScopeUI();
      var s = fmState();
      if(s && s.search && s.search.active && input.value.trim()){
        fmDoSearch(input.value);
      }
    };
  }
  input.placeholder = fmSearchPlaceholder();
  input.addEventListener('input', function(){
    if(wrap) wrap.classList.toggle('has-val', !!input.value);
    var s = fmState();
    if(!input.value.trim() && s && s.search){ fmSearchExit(); }
  });
  input.addEventListener('keydown', function(e){
    if(e.isComposing || e.keyCode === 229) return;   // 中文输入法组合期
    if(e.key === 'Enter'){
      e.preventDefault();
      fmDoSearch(input.value);
    } else if(e.key === 'Escape'){
      input.value = '';
      if(wrap) wrap.classList.remove('has-val');
      fmSearchExit();
    }
  });
  if(go){
    go.onclick = function(){ fmDoSearch(input.value); };
  }
  if(clear){
    clear.onclick = function(){
      input.value = '';
      if(wrap) wrap.classList.remove('has-val');
      fmSearchExit();
    };
  }
  // 搜索结果滚动到底自动加载下一页
  var host = win.root.querySelector('#fmList');
  if(host && host.dataset.autoload !== '1'){
    host.dataset.autoload = '1';
    var scroller = fmScrollParent(host);
    (scroller === window ? window : scroller).addEventListener('scroll', function(){
      var st = fmState();
      if(!st || !st.search || !st.search.active) return;
      if(scroller === window){
        var doc = document.documentElement;
        if((window.scrollY || window.pageYOffset || 0) + window.innerHeight
           >= doc.scrollHeight - 200) fmLoadMore();
      } else if(scroller.scrollTop + scroller.clientHeight
                >= scroller.scrollHeight - 200){
        fmLoadMore();
      }
    }, {passive: true});
  }
}

function fmDoSearch(kw){
  var s = fmState();
  if(!s) return;
  kw = String(kw || '').trim();
  if(!kw){ fmSearchExit(); return; }
  var dir = fmCurDir() || {id: '0'};
  var scope = fmSearchScope();
  var q = {active: true, keyword: kw, items: [], total: 0, page: 1,
           cursor: '', hasMore: false, loading: true, loadingMore: false,
           scope: scope, dir_id: dir.id, _emptyRetries: 0};
  s.search = q;
  var host = fmEl('fmList');
  if(host) host.innerHTML = '<div class="fm-loading"><span class="spin"></span>搜索中…</div>';
  fmRenderProps();
  fetch(fmSearchUrl(s, dir.id, 1, ''))
    .then(function(r){ return r.json().then(function(d){ return {ok: r.ok, d: d}; }); })
    .then(function(res){
      if(s.search !== q) return;
      if(!res.ok){
        var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '搜索失败';
        q.items = [];
        q.loading = false;
        q.hasMore = false;
        if(host) host.innerHTML = '<div class="empty">' + esc(String(m)) + '</div>';
        fmRenderProps();
        return;
      }
      var d = res.d || {};
      q.items = d.items || [];
      q.total = d.total || q.items.length;
      q.hasMore = !!d.has_more;
      q.cursor = d.next_cursor || '';
      q.page = d.page || 1;
      q.loading = false;
      s.selected.clear();
      fmRender();
      fmMaybeAutoLoad();
    })
    .catch(function(e){
      if(s.search !== q) return;
      q.loading = false;
      q.hasMore = false;
      if(host) host.innerHTML = '<div class="empty">搜索失败：' + esc(zhText(String(e))) + '</div>';
      fmRenderProps();
    });
}

function fmSearchExit(){
  var s = fmState();
  if(!s) return;
  var had = !!s.search;
  var hasResult = had && ((s.search.items || []).length > 0);
  s.search = null;
  var inp = fmEl('fmSearchInput');
  if(inp){
    inp.value = '';
    if(inp.parentElement) inp.parentElement.classList.remove('has-val');
  }
  fmRenderBreadcrumb();
  if(!had) return;
  // 没有搜索结果时直接恢复已缓存的目录列表，不重新请求
  if(!hasResult){ fmRender(); return; }
  fmLoad();
}

function fmSearchGoto(it){
  var s = fmState();
  if(!s) return;
  if(driveTypeOf(s.drive) === 'baidu' && (!it.parents || !it.parents.length) && it.rel_path){
    var parentPath = it.rel_path.replace(/\/[^/]*$/, '') || '/';
    fetch('api/drive/' + encodeURIComponent(s.drive) + '/resolve?path=' + encodeURIComponent(parentPath))
      .then(function(r){ return r.json(); })
      .then(function(d){
        it.parents = (d && d.parents) || [];
        fmGotoWithParents(it);
      })
      .catch(function(){ fmGotoWithParents(it); });
    return;
  }
  fmGotoWithParents(it);
}

function fmGotoWithParents(it){
  var s = fmState();
  if(!s) return;
  var parents = it.parents || [];
  var baseStack = (driveTypeOf(s.drive) === 'quark' || driveTypeOf(s.drive) === 'guangya' || driveTypeOf(s.drive) === '115' || driveTypeOf(s.drive) === 'baidu' || driveTypeOf(s.drive) === 'cloud189' || driveTypeOf(s.drive) === 'alipan')
    ? [s.stack[0]]
    : s.stack.slice();
  var stack = baseStack.concat(parents.map(function(p){
    return {id: p.id, name: p.name || ''};
  }));
  if(it.is_dir){
    stack = stack.concat([{id: it.id, name: it.name, size: it.size}]);
  }
  s.search = null;
  var inp = fmEl('fmSearchInput');
  if(inp){
    inp.value = '';
    if(inp.parentElement) inp.parentElement.classList.remove('has-val');
  }
  fmNavigate(stack);
}

function fmNavigate(newStack){
  var s = fmState();
  if(!s) return;

  if(s.search){
    s.search = null;
    var inp = fmEl('fmSearchInput');
    if(inp){
      inp.value = '';
      if(inp.parentElement) inp.parentElement.classList.remove('has-val');
    }
  }

  // 截断前进部分（浏览器行为）
  fmWin().hist = fmWin().hist.slice(0, fmWin().hidx + 1);
  fmWin().hist.push(newStack.slice());
  fmWin().hidx = fmWin().hist.length - 1;

  s.stack = newStack.slice();
  s.selected.clear();
  var _fmHost = fmEl('fmList');
  if(_fmHost) _fmHost.scrollTop = 0;
  fmRenderBreadcrumb();
  fmLoad();
}

function fmClearSearchUI(keepInput){
  var s = fmState();
  if(s) s.search = null;
  if(keepInput) return;
  var inp = fmEl('fmSearchInput');
  if(inp){
    inp.value = '';
    if(inp.parentElement) inp.parentElement.classList.remove('has-val');
  }
}

function fmGoBack(){
  var s = fmState();
  if(!s) return false;
  if(s.search){
    // 搜索状态下按后退：退出搜索，恢复目录列表，保留搜索框关键词
    fmClearSearchUI(true);
    fmRenderBreadcrumb();
    fmLoad();
    return true;
  }
  if(fmWin().hidx <= 0) return false;
  fmClearSearchUI(true);
  fmWin().hidx--;
  s.stack = fmWin().hist[fmWin().hidx].slice();
  s.selected.clear();
  fmRenderBreadcrumb();
  fmLoad();
  return true;
}

function fmGoForward(){
  var s = fmState();
  if(!s) return false;
  if(s.search){
    fmClearSearchUI(true);
    fmRenderBreadcrumb();
    fmLoad();
    return true;
  }
  if(fmWin().hidx >= fmWin().hist.length - 1) return false;
  fmClearSearchUI(true);
  fmWin().hidx++;
  s.stack = fmWin().hist[fmWin().hidx].slice();
  s.selected.clear();
  fmRenderBreadcrumb();
  fmLoad();
  return true;
}

function fmRenderBreadcrumb(){
  var bar = fmEl('fmPathBar');
  var s = fmState();
  if(!bar || !s) return;
  bar.innerHTML = '';
  s.stack.forEach(function(node, i){
    if(i > 0){
      var sep = document.createElement('span');
      sep.textContent = '›';
      sep.style.color = '#bbb';
      bar.appendChild(sep);
    }
    var c = document.createElement('span');
    c.className = 'crumb' + (i === s.stack.length - 1 ? ' cur' : '');
    // 第 0 层是网盘根，显示「根目录」而不是网盘名
    c.textContent = (i === 0) ? '根目录' : node.name;
    c.onclick = function(){
      if(i === s.stack.length - 1) return;
      fmNavigate(s.stack.slice(0, i + 1));
    };
    bar.appendChild(c);
  });
}

function fmLoad(){
  var win = FM_CUR;
  var s = win ? win.state : null;
  if(!s) return;
  var dir = fmCurDir();
  s._loadSeq = (s._loadSeq || 0) + 1;
  var _seq = s._loadSeq;
  var host = win.root.querySelector('#fmList');
  var keepTop = host ? host.scrollTop : 0;
  if(host) host.innerHTML = '<div class="fm-loading"><span class="spin"></span>加载中…</div>';
  fmRenderProps();

  fetch('api/drive/' + encodeURIComponent(s.drive) + '/list?folder_id=' + encodeURIComponent(dir.id), {cache: 'no-store'})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      if(_seq !== s._loadSeq) return;
      if(!res.ok){
        var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '加载失败';
        if(host) host.innerHTML = '<div class="empty">' + esc(String(m)) + '</div>';
        return;
      }
      s.items = res.d.items || [];
      s.selected.clear();
      var prev = FM_CUR;
      FM_CUR = win;
      WS_DRIVE = win.drive;
      fmRender(keepTop);
      FM_CUR = prev;
    })
    .catch(function(e){
      if(_seq !== s._loadSeq) return;
      if(host) host.innerHTML = '<div class="empty">请求失败：' + esc(zhText(String(e))) + '</div>';
    });
}

function fmRender(keepTop){
  var s = fmState();
  var host = fmEl('fmList');
  if(!s || !host) return;

  var searching = !!(s.search && s.search.active);
  host.className = 'filelist fm-list' + (s.view === 'grid' ? ' grid' : '');
  host.innerHTML = '';

  var list = searching ? (s.search.items || []).slice() : s.items.slice().sort(function(a, b){
    if(!!a.is_dir !== !!b.is_dir) return a.is_dir ? -1 : 1;
    return (a.name || '').localeCompare(b.name || '', 'zh');
  });

  if(!list.length){
    var emptyMsg = '此文件夹为空';
    if(searching){
      var q0 = s.search || {};
      emptyMsg = (q0.loading || q0.loadingMore)
        ? '搜索中…' : (q0.hasMore ? '正在加载…' : '没有找到结果');
    }
    host.innerHTML = '<div class="empty">' + emptyMsg + '</div>';
    fmRenderProps();
    return;
  }

  var basePath = s.stack.map(function(x, i){ return i === 0 ? '' : x.name; }).filter(Boolean).join('/');

  var frag = document.createDocumentFragment();
  list.forEach(function(it){
    var row = document.createElement('div');
    row.className = 'row';
    row.dataset.id = it.id;
    // 剪切中的项虚化显示
    if(CLIP && CLIP.mode === 'cut' && CLIP.drive === s.drive && CLIP.ids.indexOf(it.id) >= 0){
      row.classList.add('cutting');
    }
    var ico = '<span class="ico">' + fileTypeIcon(it.name, it.is_dir) + '</span>';
    var nm = '<span class="nm">' + esc(it.name) + '</span>';
    if(searching){
      // 所有网盘的 rel_path 都从根目录构造，直接显示；不再按网盘拼接。
      var fullPath = it.rel_path || ('/' + it.name);
      if(fullPath.charAt(0) !== '/') fullPath = '/' + fullPath;
      nm += '<span class="pth" title="' + esc(fullPath) + '">' + esc(fullPath) + '</span>';
    }
    if(s.view === 'detail'){
      var _szTxt = it.is_dir
        ? (driveTypeOf(s.drive) === 'pan123' ? fmtSize(it.size) : '—')
        : fmtSize(it.size);
      row.innerHTML = ico + nm
        + '<span class="sz">' + _szTxt + '</span>'
        + '<span class="dt">' + (it.mtime ? fmtTime(it.mtime) : '') + '</span>';
    } else {
      row.innerHTML = ico + nm;
    }
    row.oncontextmenu = function(ev){
      ev.preventDefault();
      ev.stopPropagation();
      if(!s.selected.has(it.id)){
        s.selected.clear();
        s.selected.add(it.id);
      }
      host.querySelectorAll('.row').forEach(function(r){
        r.classList.toggle('selected', s.selected.has(r.dataset.id));
      });
      var curList = searching ? (s.search.items || []) : s.items;
      var picked = curList.filter(function(x){ return s.selected.has(x.id); });
      fmShowMenu(ev.clientX, ev.clientY, picked.length ? picked : [it]);
    };
    row.onclick = function(ev){
      var _lst = fmEl('fmList');
      if(_lst && _lst._suppressClick) return;   // 刚框选完，忽略
      if(ev.ctrlKey || ev.metaKey){
        // Ctrl / Cmd 点击：切换该项（反选）
        if(s.selected.has(it.id)) s.selected.delete(it.id);
        else s.selected.add(it.id);
      } else {
        s.selected.clear();
        s.selected.add(it.id);
      }
      host.querySelectorAll('.row').forEach(function(r){
        r.classList.toggle('selected', s.selected.has(r.dataset.id));
      });
    };
    // 文件夹进入：列表=单击 / 图标=双击；文件单击=选中
    if(it.is_dir){
      if(s.view === 'detail'){
        row.onclick = function(ev){
          if(fmEl('fmList') && fmEl('fmList')._suppressClick) return;   // 刚框选完，忽略
          if(ev.ctrlKey || ev.metaKey){
            // Ctrl / Cmd：反选，不进入
            if(s.selected.has(it.id)) s.selected.delete(it.id);
            else s.selected.add(it.id);
            host.querySelectorAll('.row').forEach(function(r){
              r.classList.toggle('selected', s.selected.has(r.dataset.id));
            });
            return;
          }
          // 普通单击：单选（不进入），与文件一致
          s.selected.clear();
          s.selected.add(it.id);
          host.querySelectorAll('.row').forEach(function(r){
            r.classList.toggle('selected', s.selected.has(r.dataset.id));
          });
        };
        row.ondblclick = function(){
          if(searching) fmSearchGoto(it);
          else fmNavigate(s.stack.concat([{id: it.id, name: it.name, size: it.size}]));
        };
      } else {
        row.ondblclick = function(){
          if(searching) fmSearchGoto(it);
          else fmNavigate(s.stack.concat([{id: it.id, name: it.name, size: it.size}]));
        };
      }
    } else if(searching){
      row.ondblclick = function(){ fmSearchGoto(it); };
    }
    frag.appendChild(row);
  });
  host.appendChild(frag);
  if(searching && s.search && s.search.hasMore){
    var moreEl = document.createElement('div');
    moreEl.id = 'fmSearchMore';
    moreEl.className = 'fm-search-more';
    moreEl.textContent = s.search.loadingMore ? '加载中…' : '';
    host.appendChild(moreEl);
  }
  if(typeof keepTop === 'number') host.scrollTop = keepTop;
  fmRenderProps();
}

function fmSetMoreText(txt){
  var host = fmEl('fmList');
  if(!host) return;
  var el = host.querySelector('#fmSearchMore');
  if(!el){
    el = document.createElement('div');
    el.id = 'fmSearchMore';
    el.className = 'fm-search-more';
    host.appendChild(el);
  }
  el.textContent = txt || '';
}

function fmLoadMore(){
  var s = fmState();
  if(!s || !s.search || !s.search.active) return;
  var q = s.search;
  if(!q.hasMore || q.loadingMore || q.loading) return;
  q.loadingMore = true;
  fmSetMoreText('加载中…');
  var host = fmEl('fmList');
  var scroller = fmScrollParent(host);
  var keepTop = (scroller === window)
    ? (window.scrollY || window.pageYOffset || 0)
    : scroller.scrollTop;
  var nextPage = (q.page || 1) + 1;
  fetch(fmSearchUrl(s, q.dir_id || '0', nextPage, q.cursor || ''))
    .then(function(r){ return r.json().then(function(d){ return {ok: r.ok, d: d}; }); })
    .then(function(res){
      if(s.search !== q) return;
      if(!res.ok){
        q.loadingMore = false;
        fmSetMoreText('加载失败，继续滚动重试');
        return;
      }
      var d = res.d || {};
      var incoming = d.items || [];
      var seen = {};
      q.items.forEach(function(it){ seen[String(it.id)] = 1; });
      var added = [];
      incoming.forEach(function(it){
        var id = String(it.id);
        if(!seen[id]){
          seen[id] = 1;
          q.items.push(it);
          added.push(it);
        }
      });
      q.total = d.total || q.items.length;
      q.hasMore = !!d.has_more;
      q.cursor = d.next_cursor || '';
      q.page = nextPage;
      q.loadingMore = false;
      if(added.length) q._emptyRetries = 0;
      if(added.length){
        fmRender();
        if(scroller === window) window.scrollTo(0, keepTop);
        else scroller.scrollTop = keepTop;
        fmMaybeAutoLoad();
      } else if(q.hasMore && (q._emptyRetries || 0) < 2){
        q._emptyRetries = (q._emptyRetries || 0) + 1;
        setTimeout(fmLoadMore, 0);
      } else {
        fmSetMoreText(q.hasMore ? '继续滚动加载' : '没有更多了');
      }
    })
    .catch(function(){
      if(s.search !== q) return;
      q.loadingMore = false;
      fmSetMoreText('加载失败，继续滚动重试');
    });
}

function fmMaybeAutoLoad(){
  var s = fmState();
  if(!s || !s.search || !s.search.active || !s.search.hasMore
     || s.search.loadingMore || s.search.loading) return;
  setTimeout(function(){
    var st = fmState();
    if(!st || st.search !== s.search || !st.search.active
       || !st.search.hasMore || st.search.loadingMore) return;
    var host = fmEl('fmList');
    if(!host) return;
    var scroller = fmScrollParent(host);
    var viewH = (scroller === window) ? window.innerHeight : scroller.clientHeight;
    if(host.scrollHeight <= viewH + 80) fmLoadMore();
  }, 80);
}

function fmToggleView(){
  var s = fmState();
  if(!s) return;
  s.view = (s.view === 'grid') ? 'detail' : 'grid';
  setFileViewMode(s.view === 'grid' ? 'icon' : 'list');
  var b = fmEl('fmViewToggle');
  if(b){
    b.textContent = (s.view === 'grid') ? '≡' : '▦';
    b.title = (s.view === 'grid') ? '切换到详细信息' : '切换到图标';
  }
  fmRender();
}

function fmUp(){
  if(typeof fmGoBack === 'function') fmGoBack();
}


/* 弹窗版文件管理器：工具栏绑定 */
(function bindFmModal(){
  function bind(){
    var rf = fmEl('fmBtnRefresh');
    if(rf) rf.onclick = function(){ fmLoad(); };

    var vt = fmEl('fmViewToggle');
    if(vt){
      // 初始化按钮图标
      var v = getFileViewMode() === 'icon' ? 'grid' : 'detail';
      vt.textContent = (v === 'grid') ? '≡' : '▦';
      vt.title = (v === 'grid') ? '切换到详细信息' : '切换到图标';
      vt.onclick = fmToggleView;
    }

    var x = fmRoot() ? fmRoot().querySelector('.modal-x') : null;
    if(x) x.onclick = function(ev){ ev.stopPropagation(); closeFilesModal(); };

    // 列表空白处右键
    // 空白处右键：绑在 document 上，因为 fmRender 会重建 fmList 内部
    document.addEventListener('contextmenu', function(ev){
      var modal = fmRoot();
      if(!modal || !modal.classList.contains('active')) return;
      var list = fmEl('fmList');
      if(!list) return;
      if(!list.contains(ev.target)) return;                 // 不在列表区
      if(ev.target.closest && ev.target.closest('.row')) return;  // 行内交给行
      ev.preventDefault();
      ev.stopPropagation();
      if(fmState()) fmState().selected.clear();
      list.querySelectorAll('.row').forEach(function(r){ r.classList.remove('selected'); });
      fmShowMenu(ev.clientX, ev.clientY, null);
    });
  }
  if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();
})();


/* ---------- 弹窗版文件管理器：右键菜单 ---------- */
var FM_CTX = null;

function fmCloseMenu(){
  if(FM_CTX && FM_CTX.parentNode) FM_CTX.parentNode.removeChild(FM_CTX);
  FM_CTX = null;
}

/* 跨盘转存：目标网盘 → 目标目录 → 冲突策略 → 加入任务 */
function fmAskConflict(){
  return new Promise(function(resolve){
    var mask = document.createElement('div');
    mask.className = 'modal-mask active';
    mask.innerHTML = '<div class="modal" style="width:380px">'
      + '<div class="modal-head"><span>同名文件处理</span><button class="modal-x" type="button" title="关闭">×</button></div>'
      + '<div class="modal-body" style="display:flex;flex-direction:column;gap:8px;padding-bottom:10px">'
      + '<button type="button" class="btn primary" data-c="skip">跳过已存在的文件</button>'
      + '<button type="button" class="btn" data-c="rename">重命名后转存</button>'
      + '<button type="button" class="btn" data-c="overwrite">覆盖同名文件</button>'
      + '</div>'
      + '<div class="modal-foot"><button type="button" class="btn" id="fmCfCancel">取消</button></div>'
      + '</div>';
    document.body.appendChild(mask);
    function close(v){
      if(mask.parentNode) mask.parentNode.removeChild(mask);
      resolve(v || null);
    }
    mask.querySelector('.modal-x').onclick = function(){ close(null); };
    document.getElementById('fmCfCancel').onclick = function(){ close(null); };
    mask.querySelectorAll('[data-c]').forEach(function(b){
      b.onclick = function(){ close(b.getAttribute('data-c')); };
    });
  });
}

function fmCrossTransfer(items){
  var s = fmState();
  if(!s || !items || !items.length) return;
  if(typeof pickOtherCloudDrive !== 'function' || typeof pickCloudDir !== 'function'){
    showToast('网盘选择器不可用', 'danger');
    return;
  }
  pickOtherCloudDrive(s.drive, function(acc){
    if(!acc) return;
    pickCloudDir(acc.id, function(id, path, localDir){
      fmAskConflict().then(function(conflict){
        if(!conflict) return;
        var list = items.map(function(it){
          return {id: it.id, name: it.name, size: it.size || 0,
                  is_dir: !!it.is_dir};
        });
        var srcParentPath = (s.stack || []).slice(1).map(function(x){
          return x && x.name ? x.name : '';
        }).filter(Boolean).join('/');
        runCrossScan({
          source_drive: s.drive,
          source_parent_path: srcParentPath,
          items: list,
          target_drive: acc.id,
          target_parent_id: id,
          target_parent_path: path,
          local_dir: localDir || '',
          conflict: conflict
        }, list.length > 1 ? (list.length + ' 个任务') : (list[0] && list[0].name) || '');
        return;
      });
    }, undefined, {localDir: true});
  });
}

function fmShowMenu(x, y, items){
  fmCloseMenu();
  var s = fmState();
  if(!s) return;

  // 手机竖屏整页旋转时，把物理坐标换算成旋转后的画布坐标
  if(window.__fmMenuPoint){
    var _mp = window.__fmMenuPoint(x, y);
    x = _mp.x; y = _mp.y;
  }

  var menu = document.createElement('div');
  menu.className = 'ctx-menu';
  menu.style.left = x + 'px';
  menu.style.top = y + 'px';

  var entries = [];

  if(!items){
    // 空白处
    entries.push({label:'粘贴' + (CLIP ? '（' + CLIP.names.length + ' 项）' : ''),
                  disabled: !CLIP,
                  act: function(){
                    fmPaste();
                  }});
    entries.push({label:'上传文件', act: function(){ fmUpload(); }});
    entries.push({label:'新建文件夹', act: function(){ fmMkdir(); }});
    entries.push({sep:true});
    entries.push({label:'刷新', act: function(){ fmLoad(); }});
  } else {
    var it = items[0];
    var multi = items.length;
    entries.push({label:'下载到 NAS' + (multi > 1 ? ('（' + multi + ' 项）') : ''),
                  act: function(){ fmDownloadMany(items, 'nas'); }});
    if(!it.is_dir && multi === 1){
      entries.push({label:'下载到本地', act: function(){ fmDownloadLocal(it); }});
    }
    if((DRIVE_CAPS[s.drive] || {}).share){
      entries.push({label:'创建分享…', act: function(){ openShareDialog(items); }});
    }
    if(it.is_dir && it.direct_link === 2){
      entries.push({label:'启用直链空间', act: function(){ directEnable(it); }});
    } else if(it.is_dir && it.direct_link && it.direct_link !== 2){
      entries.push({label:'禁用直链空间', act: function(){ directDisable(it); }});
    } else if(!it.is_dir && it.direct_link === 1){
      entries.push({label:'获取直链链接', act: function(){ directGetLink(it); }});
    }
    entries.push({sep:true});
    entries.push({label:'复制' + (multi > 1 ? ('（' + multi + ' 项）') : ''),
                  act: function(){ fmClip('copy', items); }});
    entries.push({label:'剪切' + (multi > 1 ? ('（' + multi + ' 项）') : ''),
                  act: function(){ fmClip('cut', items); }});
    entries.push({label:'重命名', disabled: multi !== 1,
                  act: function(){ fmRename(it); }});
    entries.push({label:'跨盘转存…', act: function(){ fmCrossTransfer(items); }});
    entries.push({sep:true});
    entries.push({label:'删除' + (multi > 1 ? ('（' + multi + ' 项）') : ''),
                  cls:'danger', act: function(){ fmDelete(items); }});
  }

  entries.forEach(function(o){
    var d = document.createElement('div');
    if(o.sep){ d.className = 'ctx-sep'; menu.appendChild(d); return; }
    d.className = 'ctx-item' + (o.disabled ? ' disabled' : '') + (o.cls ? ' ' + o.cls : '');
    d.textContent = o.label;
    if(!o.disabled){
      d.onclick = function(ev){ ev.stopPropagation(); fmCloseMenu(); o.act(); };
    }
    menu.appendChild(d);
  });

  document.body.appendChild(menu);
  FM_CTX = menu;

  var mw = menu.offsetWidth;
  var mh = menu.offsetHeight;
  var vw = window.__fmViewW ? window.__fmViewW() : window.innerWidth;
  var vh = window.__fmViewH ? window.__fmViewH() : window.innerHeight;
  if(x + mw > vw - 8) menu.style.left = Math.max(8, x - mw) + 'px';
  if(y + mh > vh - 8) menu.style.top = Math.max(8, y - mh) + 'px';
}

document.addEventListener('click', fmCloseMenu);
document.addEventListener('scroll', fmCloseMenu, true);
/* 选择/框选/右键后刷新底部属性栏 */
function fmScheduleProps(){
  var m = fmRoot();
  if(m && m.classList.contains('active')) setTimeout(fmRenderProps, 0);
}
document.addEventListener('click', fmScheduleProps);
document.addEventListener('mouseup', fmScheduleProps);
document.addEventListener('contextmenu', fmScheduleProps);
document.addEventListener('keydown', function(ev){ if(ev.key === 'Escape') fmCloseMenu(); });
document.addEventListener('contextmenu', function(ev){
  // 点击别处右键时先关掉旧菜单（新菜单由目标自己开）
  if(FM_CTX && !FM_CTX.contains(ev.target)) fmCloseMenu();
}, true);

function fmClip(mode, items){
  var s = fmState();
  if(!s) return;
  var arr = Array.isArray(items) ? items : [items];
  if(!arr.length) return;
  CLIP = {
    mode: mode,
    ids: arr.map(function(x){ return x.id; }),
    names: arr.map(function(x){ return x.name; }),
    drive: s.drive
  };
  showToast((mode === 'cut' ? '已剪切 ' : '已复制 ') + arr.length + ' 项', 'success', 1500);
  fmRender();
}

function fmPaste(){
  var s = fmState();
  if(!CLIP || !s) return;
  if(CLIP.drive && CLIP.drive !== s.drive){
    showToast('不能跨网盘粘贴（当前：' + s.drive + '，剪贴板：' + CLIP.drive + '）', 'warning');
    return;
  }
  var dir = fmCurDir();
  var isCut = (CLIP.mode === 'cut');
  var url = 'api/file/' + encodeURIComponent(s.drive) + (isCut ? '/move' : '/copy');
  fetch(url, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ids: CLIP.ids, target_id: dir.id})
  })
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      if(!res.ok){
        var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '操作失败';
        showToast(String(m), 'danger');
        return;
      }
      var cnt = res.d.count || 0;
      var failed = res.d.failed || [];
      var verb = isCut ? '已移动' : '已复制';
      if(!failed.length && cnt > 0){
        showToast(verb + ' ' + cnt + ' 项', 'success');
        if(isCut) CLIP = null;
      } else if(cnt > 0 && failed.length){
        showToast(verb + ' ' + cnt + ' 项，' + failed.length + ' 项失败：'
                  + failed[0].error, 'warning', 4000);
        if(isCut) CLIP = null;
      } else {
        showToast(verb + '失败：' + (failed[0] && failed[0].error || '未知错误'), 'danger', 4000);
        return;   // 全失败时保留剪贴板，方便重试
      }
      fmLoad();
    })
    .catch(function(e){ showToast('请求失败：' + e, 'danger'); });
}

function fmMkdir(){
  var s = fmState();
  if(!s) return;
  var dir = fmCurDir();
  askInput({title:'新建文件夹', label:'文件夹名称', value:'新建文件夹', okText:'创建', secondary:true})
    .then(function(name){
      if(name === null) return;
      fetch('api/file/' + encodeURIComponent(s.drive) + '/mkdir', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({parent_id: dir.id, name: name})
      })
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
        .then(function(res){
          if(!res.ok){
            var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '创建失败';
            showToast(String(m), 'danger');
            return;
          }
          showToast('已创建：' + name, 'success');
          fmLoad();
        })
        .catch(function(e){ showToast('创建失败：' + e, 'danger'); });
    });
}

function fmRename(it){
  var s = fmState();
  if(!s || !it) return;
  askInput({title:'重命名', label:'新名称', value: it.name, okText:'重命名', secondary:true})
    .then(function(name){
      if(name === null || name === it.name) return;
      fetch('api/file/' + encodeURIComponent(s.drive) + '/rename', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({file_id: it.id, new_name: name})
      })
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
        .then(function(res){
          if(!res.ok){
            var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '重命名失败';
            showToast(String(m), 'danger');
            return;
          }
          showToast('已重命名为：' + name, 'success');
          fmLoad();
        })
        .catch(function(e){ showToast('重命名失败：' + e, 'danger'); });
    });
}

function fmDelete(items){
  var s = fmState();
  if(!s) return;
  var arr = Array.isArray(items) ? items : [items];
  if(!arr.length) return;
  var n = arr.length;
  var names = arr.slice(0, 3).map(function(x){ return x.name; }).join('、')
            + (n > 3 ? ' 等 ' + n + ' 项' : '');
  confirmAction('确定删除 ' + esc(names) + ' 吗？<br>'
      + '<span style="font-size:12px;color:#999">会移入网盘回收站，可恢复。</span>',
      {title: '删除', okText: '删除', okCls: 'danger'})
    .then(function(yes){
      if(!yes) return;
      fetch('api/file/' + encodeURIComponent(s.drive) + '/delete', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ids: arr.map(function(x){ return x.id; }),
                              parent_id: fmCurDir().id})
      })
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
        .then(function(res){
          if(!res.ok){
            var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '删除失败';
            showToast(String(m), 'danger');
            return;
          }
          showToast('已删除 ' + n + ' 项（可在回收站恢复）', 'success');
          s.selected.clear();
          fmLoad();
        })
        .catch(function(e){ showToast('删除失败：' + e, 'danger'); });
    });
}

/* 分享链接是否已自带提取码（123 的 ?pwd=、光鸭的 ?code= 等） */
function shareUrlHasCode(url){
  return /[?&#](pwd|code|passcode|password|extract_code)=/i.test(String(url || ''));
}

/* 分享复制文案：链接已自带提取码时不再追加“提取码：xxx” */
function shareCopyText(url, code){
  var text = String(url || '');
  if(code && !shareUrlHasCode(url)) text += ' 提取码：' + code;
  return text;
}

/* 复制属性栏内容 */
function copyTextValue(val, okMsg){
  val = (val || '').trim();
  if(!val){ showToast('没有可复制的内容', 'warning'); return; }
  function done(ok){
    showToast(ok ? (okMsg || '已复制') : '复制失败，请手动选中',
              ok ? 'success' : 'danger');
  }
  function fallback(){
    try{
      var ta = document.createElement('textarea');
      ta.value = val;
      ta.style.cssText = 'position:fixed;left:-9999px;top:0';
      document.body.appendChild(ta);
      ta.select();
      var ok = document.execCommand('copy');
      document.body.removeChild(ta);
      done(!!ok);
    }catch(e){ done(false); }
  }
  try{
    if(navigator.clipboard && navigator.clipboard.writeText){
      navigator.clipboard.writeText(val).then(function(){ done(true); }, fallback);
      return;
    }
  }catch(e){}
  fallback();
}

function copyPropsValue(btn){
  var row = btn && btn.parentNode;
  var span = row ? row.querySelector('.props-val') : null;
  copyTextValue(span ? span.textContent : '', '已复制');
}

function copyPropsId(btn){
  var row = btn && btn.parentNode;
  var span = row ? row.querySelector('.props-id') : null;
  copyTextValue(span ? span.textContent : '', '已复制 ID');
}

/* ---------- 弹窗文件管理器：下载 ---------- */
function fmDownloadLocal(it){
  var s = fmState();
  if(!s || !it || it.is_dir) return;
  var a = document.createElement('a');
  a.href = 'dl/' + encodeURIComponent(s.drive) + '/' + encodeURIComponent(it.id);
  a.download = it.name || '';
  a.rel = 'noopener';
  document.body.appendChild(a);
  a.click();
  a.remove();
  showToast('已开始下载', 'success', 1200);
}

function fmDownloadMany(items, mode){
  var s = fmState();
  if(!s) return;
  var arr = Array.isArray(items) ? items : [items];
  if(!arr.length) return;
  var nodes = arr.map(function(x){
    return {id: x.id, name: x.name, is_dir: !!x.is_dir, size: x.size || 0};
  });
  if(mode === 'nas'){
    pickNasDir(function(baseDir){
      submitFmTree(nodes, baseDir);
    });
  }
}




/* ---------- NAS 目录选择（完整版，作为二级弹窗） ---------- */
function pickNasPath(opts){
  opts = opts || {};
  var mode = opts.mode || 'dir';        // dir(选当前目录) / files(选文件或文件夹，多选)
  var fileOnly = !!opts.fileOnly;       // 只允许选文件，文件夹只能进入
  var dirsOnly = mode === 'dir' && !!opts.dirsOnly;  // 只显示/选择文件夹（批量添加等目录选择用）
  var single = !!opts.single;           // 单选（最多选 1 个）
  var title = opts.title || (mode === 'files' ? '选择要上传的内容' : '选择下载目录');
  var okText = opts.okText || (mode === 'files' ? '上传' : '下载');
  // 每次打开都重建：先清掉上一次残留的全局钩子，避免侧键操作旧闭包
  window.__nasBack = null;
  window.__nasForward = null;

  var cur = (window.__NAS_START_PATH !== undefined) ? window.__NAS_START_PATH : '';
  var picked = null;
  // 视图模式与文件管理器共用一份
  var nasView = getFileViewMode();
  // Windows 风格导航历史：记录完整路径栈，支持前进/后退
  var nasHist = [cur];
  var nasHistIdx = 0;
  var nasClosed = false;      // 弹窗已关闭：迟到响应不能再重开/覆盖
  var nasSeq = 0;

  function nasPush(path){
    if(path === cur) return;
    nasHist = nasHist.slice(0, nasHistIdx + 1);
    nasHist.push(path);
    nasHistIdx = nasHist.length - 1;
  }

  function nasGo(path){
    if(path === null || path === undefined || path === cur) return false;
    searchQ = '';        // 切换目录时清空搜索
    nasPush(path);
    cur = path;
    render();
    return true;
  }
  var checked = {};      // rel/path -> {path, is_dir, name}
  var searchQ = '';      // 当前目录下的递归搜索关键字
  var searchTimer = null;
  var searchSeq = 0;

  // 弹窗关闭时解绑，防止侧键操作已失效的闭包
  window.__nasNavUnbind = function(){
    window.__nasBack = null;
    window.__nasForward = null;
  };

  // 后退：回到历史栈上一条（不是简单上一级）
  window.__nasBack = function(){
    if(nasHistIdx <= 0) return false;
    nasHistIdx--;
    cur = nasHist[nasHistIdx];
    render();
    return true;
  };
  // 前进：回到历史栈下一条
  window.__nasForward = function(){
    if(nasHistIdx >= nasHist.length - 1) return false;
    nasHistIdx++;
    cur = nasHist[nasHistIdx];
    render();
    return true;
  };

  function fmtTimeShort(ms){
    if(!ms) return '';
    var d = new Date(ms);
    function p(n){ return n < 10 ? '0' + n : '' + n; }
    return d.getFullYear() + '-' + p(d.getMonth()+1) + '-' + p(d.getDate())
         + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }
  function fmtSize(n){
    n = Number(n) || 0;
    if(n < 1024) return Math.round(n) + ' B';
    if(n < 1024*1024) return (n/1024).toFixed(2) + ' KB';
    if(n < 1024*1024*1024) return (n/1024/1024).toFixed(2) + ' MB';
    return (n/1024/1024/1024).toFixed(2) + ' GB';
  }

  function checkedCount(){
    return Object.keys(checked).length;
  }
  function syncOk(){
    var ok = $('subConfirmOkBtn');
    if(!ok) return;
    if(mode === 'files'){
      ok.textContent = okText;          // 固定「上传」，不显示数量
      ok.disabled = checkedCount() === 0;
    } else {
      ok.textContent = okText;
      ok.disabled = false;
    }
  }

  // 每次重绘前把共享的二级弹窗恢复成「目录选择器」状态。
  // #subConfirmModal 同时被 confirmAction 复用，可能残留 modal-tall /
  // tone-warn（该组合会把宽度压到 420px）或上一次的按钮文案（如「继续等待」），
  // 导致目录选择弹窗有时大有时小。
  function resetPickerChrome(){
    var box = document.querySelector('#subConfirmModal .modal');
    if(box){
      box.classList.remove('modal-tall', 'tone-warn', 'tone-danger', 'modal-share');
      box.classList.add('modal-fixed');
      box.style.minWidth = '';
      box.style.width = '';
      box.style.height = '';
    }
    var ok = $('subConfirmOkBtn');
    if(ok){
      ok.style.display = '';
      ok.className = 'btn primary';
      ok.disabled = false;
      ok.textContent = okText;
    }
    var cancel = $('subConfirmCancelBtn');
    if(cancel){
      cancel.style.display = '';
      cancel.textContent = '取消';
    }
    var extra = $('subConfirmExtra');
    if(extra){ extra.style.display = 'none'; extra.innerHTML = ''; }
  }

  function render(){
    window.__nasMode = mode;
    resetPickerChrome();
    clearTimeout(searchTimer);
    searchSeq++;
    if(window.__nasRenderHook && window.__nasRenderHook(cur, nasGo, render, {mode:mode, title:title, okText:okText, getView:function(){return nasView;}, setView:function(v){nasView = (v === 'icon') ? 'icon' : 'list'; setFileViewMode(nasView);}})) return;
    var mySeq = ++nasSeq;
    fetch('api/nas/list?path=' + encodeURIComponent(cur), {cache: 'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(d){
        if(nasClosed || mySeq !== nasSeq) return;
        if(d.error || d.detail){
          if(d.detail && d.detail.code === 'need_auth' && window.PanAuthDirs){
            PanAuthDirs.handleNeedAuth(d.detail, function(){ render(); });
            return;
          }
          showToast((d.detail && (d.detail.message || d.detail)) || d.error || '读取失败', 'danger');
          return;
        }
        var dirs  = (d.dirs || []).filter(function(x){ return x.name.charAt(0) !== '.'; });
        var files = (d.files || []).filter(function(x){ return x.name.charAt(0) !== '.'; });
        if(dirsOnly) files = [];
        var isIcon = (nasView === 'icon');
        var rows = [];
        // 返回上一级：独立按钮，不再作为表格行
        var _upTarget = (d.parent && d.parent !== d.path) ? d.parent : null;
        // 挂载点这一层：上级是挂载点之外的目录（越界），返回按钮改为回到「根」层级
        if(d.is_root) _upTarget = '';
        dirs.forEach(function(x){ rows.push({p:x.path, ico:fileTypeIcon(x.name, true), nm:x.name, dt:fmtTimeShort(x.mtime), sz:'', isDir:true, path:x.path}); });
        files.forEach(function(x){ rows.push({p:null, ico:fileTypeIcon(x.name, false), nm:x.name, dt:fmtTimeShort(x.mtime), sz:fmtSize(x.size), isDir:false, path:x.path}); });

        var html = '';
        // 独立返回按钮：放在 .nas-list 外面，避免被网格当成格子
        var upHtml = '';
        // 注意：空字符串 '' 表示「返回根层级」，不能用 if(_upTarget) 判断
        if(_upTarget !== null && _upTarget !== undefined){
          upHtml = '<button type="button" class="nas-up-btn" data-up="' + esc(_upTarget) + '" data-up-root="' + (_upTarget === '' ? '1' : '0') + '" title="' + (_upTarget === '' ? '返回根目录' : '返回上一级') + '">↩</button>';
        }
        rows.forEach(function(r){
          var isChecked = r.path && checked[r.path];
          html += '<div class="nas-row' + (r.up ? ' is-up' : '') + (r.p ? '' : ' is-file') + '"'
               +  (r.p ? ' data-p="' + esc(r.p) + '"' : '')
               +  (r.path ? ' data-path="' + esc(r.path) + '" data-dir="' + (r.isDir ? '1' : '0') + '"' : '')
               +  (isChecked ? ' is-checked' : '') + '>'
               +  '<span class="nas-ico" style="flex:none">' + r.ico + '</span>'
               +  '<span class="nas-nm">' + esc(r.nm) + '</span>'
               +  (isIcon ? '' :
                   '<span class="nas-sz">' + esc(r.sz) + '</span>'
                 + '<span class="nas-dt">' + esc(r.dt) + '</span>')
               +  '</div>';
        });
        if(!rows.length) html = dirsOnly
          ? '<div class="nas-empty">（此目录下没有文件夹）</div>'
          : '<div class="nas-empty">（此目录为空）</div>';

        $('subConfirmTitle').textContent = title;
        $('subConfirmMsg').innerHTML =
          '<div class="nas-wrap">'
          + '<div class="nas-head">'
          +   '<div class="nas-path path-bar crumbs" id="nasPath"></div>'
          +   '<button class="nas-icon-btn" id="nasViewToggle" title="'
          +     (isIcon ? '切换到详细信息' : '切换到图标') + '">'
          +     (isIcon ? '≡' : '▦') + '</button>'
          + '</div>'
          + '<div class="nas-search">'
          +   '<input id="nasSearchInput" class="nas-search-input" type="text" '
          +     'placeholder="在当前目录下递归搜索' + (dirsOnly ? '文件夹' : '文件和文件夹') + '" value="' + esc(searchQ) + '">'
          +   '<button type="button" class="nas-search-clear" id="nasSearchClear" title="清空搜索">×</button>'
          + '</div>'
          + upHtml
          + '<div class="nas-list ' + (isIcon ? 'mode-icon' : 'mode-list') + '" id="nasList">'
          +   html
          + '</div>'
          + '</div>';

        var box = document.querySelector('#subConfirmModal .modal');
        box.classList.remove('modal-tall');
        box.classList.add('modal-fixed');

        var ok = $('subConfirmOkBtn');
        ok.style.display = '';
        ok.className = 'btn primary';
        // 取消：关闭弹窗并解绑侧键导航
        var _cancelBtn = $('subConfirmCancelBtn');
        if(_cancelBtn){
          _cancelBtn.textContent = '取消';
          _cancelBtn.style.display = '';
        }
        if(_cancelBtn) _cancelBtn.onclick = function(){
          nasClosed = true;
          nasSeq++;
          $('subConfirmModal').classList.remove('active');
          var _bx = document.querySelector('#subConfirmModal .modal');
          if(_bx) _bx.classList.remove('modal-fixed');
          ok.onclick = null;
          if(_cancelBtn) _cancelBtn.onclick = null;
          if(window.__nasNavUnbind) window.__nasNavUnbind();
        };
        var _extra = $('subConfirmExtra');
        _extra.style.display = 'none';
        _extra.innerHTML = '';
        $('subConfirmModal').classList.add('active');
        var _nasX = document.querySelector('#subConfirmModal .modal-x');
        if(_nasX) _nasX.addEventListener('click', function(){
          nasClosed = true;
          nasSeq++;
          if(window.__nasNavUnbind) window.__nasNavUnbind();
        }, {once: true});
        if(typeof bindFloatFocus === 'function') bindFloatFocus($('subConfirmModal'));
        if(typeof bringFloatFront === 'function') bringFloatFront($('subConfirmModal'));
        syncOk();

        // 面包屑：点击任意层级直接跳转（单击生效）
        var _pbar = $('nasPath');
        if(_pbar && window.__nasCrumbHook && window.__nasCrumbHook(cur, d, _pbar, nasGo, render)){ /* 由扩展模块接管面包屑 */ }
        else if(_pbar){
          _pbar.innerHTML = '';
          // 构建 显示名 -> 真实路径 的层级表（首层为当前挂载点）
          var _levels = [];
          var _root = (d && d.cur_root) || '';
          if(_root && (cur === _root || cur.indexOf(_root + '/') === 0)){
            _levels.push({name: (d.root_name || _root), path: _root});
            var _rest = cur.slice(_root.length).split('/').filter(function(x){ return x !== ''; });
            var _acc = _root;
            _rest.forEach(function(seg){
              _acc += '/' + seg;
              _levels.push({name: seg, path: _acc});
            });
          } else {
            var _segs0 = cur.split('/').filter(function(x){ return x !== ''; });
            var _acc0 = '';
            _segs0.forEach(function(seg){
              _acc0 += '/' + seg;
              _levels.push({name: seg, path: _acc0});
            });
          }

          _levels.forEach(function(lv, i){
            if(i > 0){
              var sep = document.createElement('span');
              sep.textContent = '›';
              sep.style.color = '#bbb';
              sep.style.padding = '0 2px';
              _pbar.appendChild(sep);
            }
            var c = document.createElement('span');
            var isLast = (i === _levels.length - 1);
            c.className = 'crumb' + (isLast ? ' cur' : '');
            c.textContent = lv.name;
            c.setAttribute('data-path', lv.path);
            if(!isLast){
              var _target = lv.path;
              c.onclick = function(ev){
                ev.preventDefault();
                ev.stopPropagation();
                nasGo(_target);
              };
            }
            _pbar.appendChild(c);
          });
        }

        // 框选：在选择弹窗里也生效（拖空白处框选多个条目）
        (function bindNasMarquee(){
          var host = $('nasList');
          if(!host || host._marqueeBound) return;
          host._marqueeBound = true;

          var dragging = false, sx = 0, sy = 0, box = null, moved = false;
          var justMarqueed = false;
          var _marqueeBase = {};   // 拖动开始时的选中快照（Ctrl 反选用）

          function clearBox(){
            if(box && box.parentNode) box.parentNode.removeChild(box);
            box = null;
          }
          function paint(){
            host.querySelectorAll('.nas-row[data-path]').forEach(function(el){
              var p = el.getAttribute('data-path');
              el.classList.toggle('is-checked', !!checked[p]);
            });
            syncOk();
          }
          function onMove(ev){
            if(!dragging || !box) return;
            var dx = Math.abs(ev.clientX - sx), dy = Math.abs(ev.clientY - sy);
            if(!moved && dx < 4 && dy < 4) return;
            if(!moved){
              // 首次越过阈值：正式进入框选，抑制松手后的 click
              ev.preventDefault();
              host._suppressClick = true;
            }
            moved = true;
            var x = Math.min(sx, ev.clientX), y = Math.min(sy, ev.clientY);
            box.style.left = x + 'px'; box.style.top = y + 'px';
            box.style.width = dx + 'px'; box.style.height = dy + 'px';

            var rect = {left:x, top:y, right:x+dx, bottom:y+dy};
            var additive = !!(ev.ctrlKey || ev.metaKey);
            if(!additive){
              checked = {};
              _marqueeBase = {};
            }
            host.querySelectorAll('.nas-row[data-path]').forEach(function(el){
              var b = el.getBoundingClientRect();
              var hit = !(b.right < rect.left || b.left > rect.right ||
                          b.bottom < rect.top || b.top > rect.bottom);
              var p = el.getAttribute('data-path');
              if(!p) return;
              if(!hit){
                // 未命中：恢复拖动开始时的状态
                if(additive && _marqueeBase[p]){
                  checked[p] = _marqueeBase[p];
                }
                return;
              }
              // 命中：Ctrl 模式下反选（原来选中的取消，原来没选的选中）
              if(additive && _marqueeBase[p]){
                delete checked[p];
              } else {
                checked[p] = {
                  path: p,
                  is_dir: el.getAttribute('data-dir') === '1',
                  name: p.split('/').pop()
                };
              }
            });
            paint();
          }
          function onUp(){
            justMarqueed = dragging && moved;
            var _wasMarquee = moved;
            dragging = false;
            clearBox();
            document.removeEventListener('mousemove', onMove);
            document.removeEventListener('mouseup', onUp);
            if(_wasMarquee){
              // 框选结束：吞掉紧随其后的 click（避免误触选中/进入）
              setTimeout(function(){ host._suppressClick = false; }, 0);
            } else {
              host._suppressClick = false;
            }
          }
          // 点击列表/弹窗空白处：清空选中（选文件、选文件夹都生效）
          var clearBlankPick = function(ev){
            if(ev.target.closest && ev.target.closest('.nas-row[data-path]')) return;
            if(ev.target.closest && ev.target.closest('button')) return;
            if(ev.target.closest && ev.target.closest('.crumb,.nas-path,.nas-head,.nas-up-btn')) return;
            if(Object.keys(checked).length === 0) return;
            checked = {};
            host.querySelectorAll('.nas-row[data-path]').forEach(function(el){
              el.classList.remove('is-checked');
            });
            syncOk();
          };
          host.addEventListener('click', clearBlankPick);
          var _nasBlankWrap = document.querySelector('#subConfirmMsg');
          if(_nasBlankWrap){
            // 每次选择器重建都替换旧闭包，避免旧 syncOk 改写后续确认框按钮
            if(_nasBlankWrap._nasBlankHandler){
              _nasBlankWrap.removeEventListener('click', _nasBlankWrap._nasBlankHandler);
            }
            _nasBlankWrap._nasBlankHandler = clearBlankPick;
            _nasBlankWrap.addEventListener('click', clearBlankPick);
          }

          host.addEventListener('mousedown', function(ev){
            if(ev.button !== 0) return;
            if(mode !== 'files' || fileOnly || single) return;   // 只有上传选择模式框选
            if(ev.target.closest && ev.target.closest('button')) return;
            // 延迟判定：行上也允许起拖，移动超过阈值才算框选；
            // 没移动就松开 → 由 click 走正常的单击选中
            if(!(ev.target.closest && ev.target.closest('.nas-row[data-path]'))){
              ev.preventDefault();                          // 空白处：阻止浏览器选中文字
            }
            // 记录拖动开始时的选中快照，Ctrl 框选据此做反选
            _marqueeBase = {};
            Object.keys(checked).forEach(function(k){ _marqueeBase[k] = checked[k]; });
            dragging = true; moved = false;
            sx = ev.clientX; sy = ev.clientY;
            box = document.createElement('div');
            box.className = 'marquee-box';
            // 初始就给定位和 0 尺寸，否则 fixed 元素默认宽高由内容决定（=0），首帧不可见
            box.style.left = sx + 'px';
            box.style.top = sy + 'px';
            box.style.width = '0px';
            box.style.height = '0px';
            document.body.appendChild(box);
            document.addEventListener('mousemove', onMove);
            document.addEventListener('mouseup', onUp);
          });
          host.addEventListener('click', function(ev){
            if(justMarqueed){ justMarqueed = false; ev.stopPropagation(); }
          }, true);
        })();

        // 当前目录下递归搜索（文件和文件夹）
        function doNasSearch(q){
          var query = String(q || '').trim();
          var list = $('nasList');
          if(!query || !list) return;
          var myS = ++searchSeq;
          list.innerHTML = '<div class="nas-empty">搜索中…</div>';
          fetch('api/nas/search?path=' + encodeURIComponent(cur)
                + '&q=' + encodeURIComponent(query) + '&limit=300', {cache: 'no-store'})
            .then(function(r){ return r.json(); })
            .then(function(d){
              if(myS !== searchSeq || nasClosed) return;
              if(d && (d.error || d.detail)){
                showToast((d.detail && (d.detail.message || d.detail)) || d.error || '搜索失败', 'danger');
                return;
              }
              var items = (d && d.items) || [];
              if(dirsOnly) items = items.filter(function(x){ return x.is_dir; });
              if(!items.length){
                list.innerHTML = dirsOnly
                  ? '<div class="nas-empty">没有找到匹配的文件夹</div>'
                  : '<div class="nas-empty">没有找到匹配的文件或文件夹</div>';
                return;
              }
              var h = '';
              items.forEach(function(x){
                var isChecked = !!checked[x.path];
                h += '<div class="nas-row' + (x.is_dir ? '' : ' is-file')
                  + (isChecked ? ' is-checked' : '') + '"'
                  + ' data-path="' + esc(x.path) + '" data-dir="' + (x.is_dir ? '1' : '0') + '">'
                  + '<span class="nas-ico" style="flex:none">' + fileTypeIcon(x.name, x.is_dir) + '</span>'
                  + '<span class="nas-nm">' + esc(x.name)
                  + '<span class="nas-rel">' + esc(x.rel) + '</span></span>'
                  + '<span class="nas-sz">' + (x.is_dir ? '' : fmtSize(x.size)) + '</span>'
                  + '<span class="nas-dt">' + esc(fmtTimeShort(x.mtime)) + '</span>'
                  + '</div>';
              });
              if(d.truncated){
                h += '<div class="nas-empty">匹配结果较多，仅显示前 ' + items.length + ' 条，请缩小搜索范围</div>';
              }
              list.innerHTML = h;
              list.querySelectorAll('.nas-row[data-path]').forEach(function(el){
                var isDir = el.getAttribute('data-dir') === '1';
                el.onclick = function(ev){
                  ev.stopPropagation();
                  if(isDir){
                    if(fileOnly) return;      // 只允许选文件：文件夹等双击打开
                    searchQ = ''; nasGo(el.getAttribute('data-path')); return;
                  }
                  if(list._suppressClick) return;
                  window.__nasTogglePick(el, !single && mode === 'files' && !!(ev.ctrlKey || ev.metaKey));
                };
                if(isDir){
                  el.ondblclick = function(ev){
                    ev.preventDefault();
                    ev.stopPropagation();
                    searchQ = '';
                    nasGo(el.getAttribute('data-path'));
                  };
                } else if(mode === 'files' && fileOnly){
                  // 搜索结果里的文件：双击直接确认（仅音轨合并的选择器）
                  el.ondblclick = function(ev){
                    ev.preventDefault();
                    ev.stopPropagation();
                    var p = el.getAttribute('data-path');
                    checked = {};
                    list.querySelectorAll('.nas-row[data-path]').forEach(function(x){
                      x.classList.remove('is-checked');
                    });
                    checked[p] = {path: p, is_dir: false, name: p.split('/').pop()};
                    el.classList.add('is-checked');
                    syncOk();
                    var _ok3 = $('subConfirmOkBtn');
                    if(_ok3 && typeof _ok3.click === 'function') _ok3.click();
                  };
                }
              });
            })
            .catch(function(){
              if(myS !== searchSeq) return;
              list.innerHTML = '<div class="nas-empty">搜索失败，请重试</div>';
            });
        }

        var _sInp = $('nasSearchInput');
        if(_sInp){
          _sInp.oninput = function(){
            searchQ = this.value;
            clearTimeout(searchTimer);
            if(!searchQ.trim()){ render(); return; }
            searchTimer = setTimeout(function(){ doNasSearch(searchQ); }, 280);
          };
          _sInp.onkeydown = function(ev){
            if(ev.key === 'Enter'){
              ev.preventDefault();
              clearTimeout(searchTimer);
              doNasSearch(this.value);
            }
          };
          var _sClr = $('nasSearchClear');
          if(_sClr) _sClr.onclick = function(){ searchQ = ''; render(); };
          if(searchQ.trim()) doNasSearch(searchQ);
        }

        $('nasViewToggle').onclick = function(){
          nasView = (nasView === 'icon') ? 'list' : 'icon';
          setFileViewMode(nasView);
          render();
        };

        // 独立返回按钮：任何模式单击生效
        var _wrap = document.querySelector('#subConfirmMsg .nas-wrap');
        var _upBtnEl = _wrap ? _wrap.querySelector('.nas-up-btn') : null;
        if(_upBtnEl){
          _upBtnEl.onclick = function(ev){
            ev.preventDefault();
            ev.stopPropagation();
            var target = _upBtnEl.getAttribute('data-up');
            // data-up 为空 = 回到「根」层级（挂载点列表）
            if(_upBtnEl.getAttribute('data-up-root') === '1'){ nasGo(''); return; }
            if(!target) return;
            nasGo(target);
          };
        }

        $('nasList').querySelectorAll('.nas-row[data-p]').forEach(function(el){
          var go = function(ev){
            if(ev){ ev.stopPropagation(); ev.preventDefault(); }
            var target = el.getAttribute('data-p');
            // 双击进入时，把第一下 click 造成的选中回滚
            if(mode === 'files'){
              el._dblClicking = true;
              setTimeout(function(){ el._dblClicking = false; }, 350);
              if(el.classList.contains('is-checked')) window.__nasTogglePick(el);
            }
            nasGo(target);
          };
          // 两种弹窗一致：双击进入文件夹（单击=选中）
          el.ondblclick = go;
        });

        {
          var _togglePick = function(el, additive){
            var p = el.getAttribute('data-path');
            var isDir = el.getAttribute('data-dir') === '1';
            // 非 Ctrl 单击：先清空其它选中（Windows 习惯）
            if(!additive){
              checked = {};
              $('nasList').querySelectorAll('.nas-row[data-path]').forEach(function(x){
                x.classList.remove('is-checked');
              });
              if(!el.classList.contains('is-checked') && !checked[p]){
                // 清空后当前项必然未选中，直接选中
                checked[p] = {path:p, is_dir:isDir, name: p.split('/').pop()};
                el.classList.add('is-checked');
                syncOk();
                return;
              }
              syncOk();
              return;
            }
            // Ctrl 单击：切换
            if(checked[p]){
              delete checked[p];
              el.classList.remove('is-checked');
            } else {
              checked[p] = {path:p, is_dir:isDir, name: p.split('/').pop()};
              el.classList.add('is-checked');
            }
            syncOk();
          };
          window.__nasTogglePick = _togglePick;
          // 上传弹窗支持 Ctrl 多选；下载弹窗只选一个目标目录，Ctrl 也按单选处理
          var _additive = function(ev){
            return mode === 'files' && !!(ev.ctrlKey || ev.metaKey);
          };
          // 文件行：单击选中；双击直接确认（选文件模式）
          $('nasList').querySelectorAll('.nas-row[data-path][data-dir="0"]').forEach(function(el){
            el.onclick = function(ev){
              ev.stopPropagation();
              if($('nasList') && $('nasList')._suppressClick) return;   // 刚框选完，忽略
              _togglePick(el, single ? false : _additive(ev));
            };
            if(mode === 'files' && fileOnly){
              el.ondblclick = function(ev){
                ev.preventDefault();
                ev.stopPropagation();
                var p = el.getAttribute('data-path');
                checked = {};
                $('nasList').querySelectorAll('.nas-row[data-path]').forEach(function(x){
                  x.classList.remove('is-checked');
                });
                checked[p] = {path: p, is_dir: false, name: p.split('/').pop()};
                el.classList.add('is-checked');
                syncOk();
                var _ok2 = $('subConfirmOkBtn');
                if(_ok2 && typeof _ok2.click === 'function') _ok2.click();
              };
            }
          });
          // 目录行：单击立即选中（无延迟）；双击进入时把这次选中回滚掉
          $('nasList').querySelectorAll('.nas-row[data-path][data-dir="1"]').forEach(function(el){
            if(fileOnly){
              // 只允许选文件：文件夹不选中，单击无动作，双击进入
              el.onclick = function(ev){ ev.stopPropagation(); };
              el.ondblclick = function(ev){
                ev.preventDefault();
                ev.stopPropagation();
                var _t = el.getAttribute('data-p');
                if(_t) nasGo(_t);
              };
              return;
            }
            el.onclick = function(ev){
              ev.stopPropagation();
              if(el._dblClicking) return;      // 双击的第二下 click，忽略
              if($('nasList') && $('nasList')._suppressClick) return;   // 刚框选完，忽略
              _togglePick(el, _additive(ev));
            };
          });
        }

        ok.onclick = function(){
          nasClosed = true;
          nasSeq++;
          if(mode === 'files'){
            var arr = Object.keys(checked).map(function(k){ return checked[k]; });
            if(fileOnly) arr = arr.filter(function(x){ return !x.is_dir; });
            if(single) arr = arr.slice(0, 1);
            if(!arr.length){
              showToast(fileOnly ? '请选择文件' : '请先选择要上传的内容', 'warning');
              return;
            }
            $('subConfirmModal').classList.remove('active');
            box.classList.remove('modal-fixed');
            ok.onclick = null;
            if(_cancelBtn) _cancelBtn.onclick = null;
            if(window.__nasNavUnbind) window.__nasNavUnbind();
            opts.onPick(arr, cur);
          } else {
            $('subConfirmModal').classList.remove('active');
            box.classList.remove('modal-fixed');
            ok.onclick = null;
            if(_cancelBtn) _cancelBtn.onclick = null;
            if(window.__nasNavUnbind) window.__nasNavUnbind();
            // 有选中文件夹 → 保存到该文件夹；没选 → 当前目录
            var _sel = Object.keys(checked);
            var _target = cur;
            if(_sel.length === 1 && checked[_sel[0]] && checked[_sel[0]].is_dir){
              _target = _sel[0];
            }
            opts.onPick(_target);
          }
        };
      })
      .catch(function(e){
        if(nasClosed || mySeq !== nasSeq) return;
        showToast('读取目录失败：' + e, 'danger');
      });
  }

  render();
}

/* 兼容旧调用：选目录 */
function pickNasDir(onPick, opts){
  opts = opts || {};
  pickNasPath({mode:'dir', okText: opts.okText || '下载',
               title: opts.title, onPick: onPick});
}



/* 把选中条目按源目录结构入队（配合 pickNasDir） */
/* ---------- 下载扫描进度弹窗 ---------- */
var TP_STATE = null;   // {jobId, kind, es, cancelled, done, hidden}
var TP_PENDING_CANCEL = false;
var TP_STORAGE_KEY = 'tpActiveJob';

function tpKindWord(st){
  if(st && st.mode === 'rescan') return '补扫';
  return ((st && st.kind) === 'upload') ? '上传' : '下载';
}

function tpRateSuffix(st){
  var rl = st && st.rate_limit;
  if(!rl || !rl.until) return '';
  var sec = Math.max(0, Math.ceil(Number(rl.until) - Date.now() / 1000));
  return ' ｜ 123 限流，等待 ' + sec + ' 秒后重试（第 ' + (rl.attempt || 1) + ' 次）';
}

function tpHide(){
  if(TP_STATE) TP_STATE.hidden = true;
  var m = $('treeProgressModal');
  if(m) m.classList.remove('active');
  renderHomeAddFab();
}

function tpShow(){
  tpBindControls();
  var m = $('treeProgressModal');
  if(m) m.classList.add('active');
  if(typeof bindFloatFocus === 'function') bindFloatFocus(m);
  if(typeof bringFloatFront === 'function') bringFloatFront(m);
  if(TP_STATE) TP_STATE.hidden = false;
  renderHomeAddFab();
}

function tpBindControls(){
  var x = $('tpCloseX');
  if(x) x.onclick = function(ev){ ev.stopPropagation(); tpHide(); };
  var bg = $('tpBgBtn');
  if(bg) bg.onclick = function(ev){ ev.stopPropagation(); tpHide(); };
  var ca = $('tpCancelBtn');
  if(ca) ca.onclick = function(ev){ ev.stopPropagation(); tpRequestCancel(); };
}


function tpOpen(kind){
  if(TP_STATE && TP_STATE.es){
    try{ TP_STATE.es.close(); }catch(e){}
  }
  TP_STATE = {jobId: null, kind: kind || 'download', es: null, cancelled: false, done: null, hidden: false};
  TP_PENDING_CANCEL = false;
  $('tpTitle').textContent = '正在处理';
  $('tpFill').style.width = '0%';
  $('tpFill').classList.remove('indeterminate');
  $('tpText').textContent = '准备中…';
  $('tpSub').textContent = '';
  var bg = $('tpBgBtn');
  if(bg) bg.style.display = '';
  var ca = $('tpCancelBtn');
  if(ca) ca.style.display = '';
  tpBindControls();
  tpShow();
}

function tpClose(){
  if(TP_STATE && TP_STATE.es){
    try{ TP_STATE.es.close(); }catch(e){}
  }
  TP_STATE = null;
  TP_PENDING_CANCEL = false;
  try{ localStorage.removeItem(TP_STORAGE_KEY); }catch(e){}
  var m = $('treeProgressModal');
  if(m) m.classList.remove('active');
  renderHomeAddFab();
}

function tpFinish(d){
  var n = (d && d.task_count) || 0;
  var kind = (d && d.kind) || (TP_STATE && TP_STATE.kind) || 'download';
  var isUp = kind === 'upload';
  var wasHidden = (!TP_STATE || TP_STATE.hidden);
  var rescan = ((d && d.mode) || (TP_STATE && TP_STATE.mode)) === 'rescan';
  var doneCb = TP_STATE && TP_STATE.done;
  if(rescan){
    var added = (d && d.added) || 0;
    var failed = (d && d.failed_count) || 0;
    var retryCount = (d && d.retry_count) || 0;
    tpClose();
    var msg = '补扫完成，新增 ' + added + ' 个文件'
      + (failed ? '，仍有 ' + failed + ' 个目录失败' : '');
    showToast(msg, failed ? 'warning' : 'success', 7000);
    if(doneCb) doneCb(d);
    if(failed && retryCount >= 3){
      confirmAction(
        '已补扫 ' + retryCount + ' 次，仍有 ' + failed + ' 个目录失败。<br>'
        + '<span style="font-size:12px;color:#999">建议重新添加任务；继续补扫可能仍然失败。</span>',
        { title: '补扫提示', okText: '知道了', hideCancel: true }
      );
    }
    return;
  }
  var failed = (d && d.failed_count) || 0;
  var failText = failed ? ('，' + failed + ' 个目录未扫描成功，可在任务面板补扫') : '';
  tpClose();
  if(n <= 0){
    if(wasHidden){
      // 后台运行：0 个文件也只轻提示，不弹确认框
      showToast(failed > 0
        ? ('后台添加完成：0 个文件，' + failed + ' 个目录扫描失败')
        : (isUp ? '没有找到可上传的内容' : '没有找到可下载的文件'),
        failed ? 'warning' : 'success');
      return;
    }
    if(failed > 0){
      confirmAction(
        '没有扫描到可下载的文件，但有 ' + failed + ' 个目录未扫描成功。<br>'
        + '<span style="font-size:12px;color:#999">可在任务面板对失败目录执行「补扫」。</span>',
        { title: '扫描完成', okText: '打开任务列表',
          cancelText: '关闭', okCls: 'primary' }
      ).then(function(yes){
        if(yes){
          openTaskPanel(true, isUp ? 'upload' : 'download');
          if(!isUp){
            setTimeout(function(){
              var b = document.querySelector('#confirmActionModal .tk-sub[data-f="failed"]');
              if(b) b.click();
            }, 80);
          }
        }
      });
    } else {
      showToast(isUp ? '没有找到可上传的内容' : '没有找到可下载的文件', 'warning');
    }
    return;
  }
  if(wasHidden){
    // 后台运行：不弹确认框，只做轻提示
    showToast('后台添加完成：' + n + ' 个文件' + failText,
              failed ? 'warning' : 'success');
    return;
  }
  confirmAction(
    (isUp ? '已加入上传队列：' : '已加入下载队列：') + n
    + ' 个文件，保留原目录结构' + failText + '。<br>'
    + '<span style="font-size:12px;color:#999">是否打开任务列表？</span>',
    { title: '添加任务完成', okText: '打开任务列表',
      cancelText: '关闭', okCls: 'primary' }
  ).then(function(yes){
    if(yes) openTaskPanel(true, isUp ? 'upload' : 'download');
  });
}

function tpRender(st){
  var phase = st.phase || 'scan';
  var done = st.done || 0, total = st.total || 0;
  var isUp = ((st.kind || (TP_STATE && TP_STATE.kind)) === 'upload');
  var rescan = ((st.mode || (TP_STATE && TP_STATE.mode)) === 'rescan');

  if(rescan){
    if(phase === 'scan'){
      $('tpTitle').textContent = '正在补扫失败目录';
      $('tpFill').classList.remove('indeterminate');
      $('tpFill').style.width = total > 0 ? fmtPct(Math.min(99, done / total * 100)) : '0%';
      $('tpText').textContent = '正在扫描：' + (st.cur || '…');
      $('tpSub').textContent = '已补扫 ' + done + ' / ' + total
        + ' 个目录，已新增 ' + (st.files || 0) + ' 个文件' + tpRateSuffix(st);
    } else if(phase === 'write'){
      $('tpTitle').textContent = '正在加入补扫任务';
      $('tpFill').classList.remove('indeterminate');
      $('tpFill').style.width = total > 0 ? fmtPct(done / total * 100) : '0%';
      $('tpText').textContent = '正在加入：' + (st.cur || '…');
      $('tpSub').textContent = done + ' / ' + total;
    } else if(phase === 'done'){
      $('tpFill').classList.remove('indeterminate');
      $('tpFill').style.width = '100%';
      $('tpText').textContent = '补扫完成，新增 ' + ((st.added || 0)) + ' 个文件';
      $('tpSub').textContent = (st.failed_count || 0) > 0
        ? ('仍有 ' + st.failed_count + ' 个目录失败')
        : '所有失败目录已补扫成功';
    }
    return;
  }

  if(phase === 'scan'){
    $('tpTitle').textContent = isUp ? '正在扫描本地文件' : '正在扫描目录';
    if(total > 0){
      $('tpFill').classList.remove('indeterminate');
      $('tpFill').style.width = fmtPct(Math.min(99, done / total * 100));
    } else {
      $('tpFill').classList.add('indeterminate');
      $('tpFill').style.width = '0%';
    }
    $('tpText').textContent = '正在扫描：' + (st.cur || '…');
    $('tpSub').textContent = isUp
      ? ('已扫描 ' + done + ' 个目录，已发现 ' + (st.files || 0) + ' 个文件')
      : ('已列目录 ' + done + ' / ' + total
         + '，已发现 ' + (st.files || 0) + ' 个文件' + tpRateSuffix(st));
  } else if(phase === 'write'){
    $('tpTitle').textContent = isUp ? '正在加入上传任务' : '正在加入任务';
    $('tpFill').classList.remove('indeterminate');
    var p2 = total > 0 ? done / total * 100 : 0;
    $('tpFill').style.width = fmtPct(p2);
    $('tpText').textContent = (isUp ? '正在加入上传任务：' : '正在加入任务：') + (st.cur || '…');
    $('tpSub').textContent = done + ' / ' + total;
  } else if(phase === 'done'){
    $('tpFill').style.width = '100%';
    $('tpText').textContent = '已完成，共加入 ' + (st.task_count || 0) + ' 个文件';
    $('tpSub').textContent = (st.failed_count || 0) > 0
      ? ('有 ' + st.failed_count + ' 个目录未扫描成功，可在任务面板补扫')
      : '正在打开任务面板…';
  }
}

/* 点「取消添加」：先暂停扫描/写入，再弹二级确认；取消等待则恢复 */
function tpRequestCancel(){
  if(!TP_STATE) return;
  var st = TP_STATE;
  var pauseP = st.jobId
    ? fetch('api/task/job/' + st.jobId + '/pause', { method: 'POST' }).catch(function(){})
    : Promise.resolve();

  pauseP.then(function(){
    var box = $('subConfirmModal');
    var resumed = false;
    function resumeOnce(){
      if(resumed) return;
      resumed = true;
      if(st.jobId){
        fetch('api/task/job/' + st.jobId + '/resume', { method: 'POST' }).catch(function(){});
      }
    }
    var obs = null;
    if(box){
      obs = new MutationObserver(function(){
        if(!box.classList.contains('active')){
          try{ obs.disconnect(); }catch(e){}
          resumeOnce();
        }
      });
      obs.observe(box, { attributes: true, attributeFilter: ['class'] });
    }
    var kw = tpKindWord(st);
    confirmAction(
      '取消后本次' + kw + '任务将被放弃，已处理的部分不会加入任务列表。<br>'
      + '<span style="font-size:12px;color:#999">确定要取消吗？</span>',
      { title: '取消' + kw + '任务', okText: '确认取消', okCls: 'danger', cancelText: '继续等待' }
    ).then(function(yes){
      if(obs){ try{ obs.disconnect(); }catch(e){} }
      if(!yes){ resumeOnce(); return; }
      st.cancelled = true;
      if(st.jobId){
        fetch('api/task/job/' + st.jobId + '/cancel', { method: 'POST' }).catch(function(){});
      }
      tpClose();
      if(!st.jobId) TP_PENDING_CANCEL = true;
      showToast('已取消本次' + kw + '任务', 'warning');
    });
  });
}

/* 提交并跟踪进度，finished 后自动关闭并打开任务面板 */
function submitFmTree(nodes, baseDir, done, retried){
  var s = fmState();
  if(TP_STATE){ addBusyNotice(); return; }
  tpOpen('download');

  fetch('api/task/create_job', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({drive: s.drive, nodes: nodes, target_dir: baseDir})
  })
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      if(!res.ok || !res.d.job_id){
        var detail = (res.d && res.d.detail) || {};
        var m = detail.message || detail || '创建任务失败';
        tpClose();
        if(detail.code === 'need_auth' && !retried && window.PanAuthDirs){
          PanAuthDirs.handleNeedAuth(detail, function(){
            submitFmTree(nodes, baseDir, done, true);
          });
          return;
        }
        if((detail.code === 'busy')
           || String(m).indexOf('请等待当前任务添加完成') >= 0){
          addBusyNotice(String(m));
        } else {
          showToast(String(m), 'danger');
        }
        return;
      }
      if(TP_PENDING_CANCEL || (TP_STATE && TP_STATE.cancelled)){
        fetch('api/task/job/' + res.d.job_id + '/cancel',
              { method: 'POST' }).catch(function(){});
        TP_PENDING_CANCEL = false;
        tpClose();
        return;
      }
      if(!TP_STATE){ return; }
      TP_STATE.jobId = res.d.job_id;
      TP_STATE.done = done || null;
      try{ localStorage.setItem(TP_STORAGE_KEY, res.d.job_id); }catch(e){}
      renderHomeAddFab();
      tpFollow(res.d.job_id, done);
    })
    .catch(function(e){
      tpClose();
      showToast('请求失败：' + e, 'danger');
    });
}

function submitUploadJob(paths, drive, targetId){
  if(TP_STATE){ addBusyNotice(); return; }
  tpOpen('upload');

  fetch('api/upload/create_job', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({drive: drive, paths: paths, target_id: targetId})
  })
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      if(!res.ok || !res.d.job_id){
        var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '创建上传任务失败';
        tpClose();
        if((res.d && res.d.detail && res.d.detail.code === 'busy')
           || String(m).indexOf('请等待当前任务添加完成') >= 0){
          addBusyNotice(String(m));
        } else {
          showToast(String(m), 'danger');
        }
        return;
      }
      // 响应回来前用户已取消：必须通知后端取消刚创建的 job，否则上传继续
      if(TP_PENDING_CANCEL || (TP_STATE && TP_STATE.cancelled) || !TP_STATE){
        fetch('api/task/job/' + res.d.job_id + '/cancel',
              { method: 'POST' }).catch(function(){});
        TP_PENDING_CANCEL = false;
        tpClose();
        return;
      }
      TP_STATE.jobId = res.d.job_id;
      TP_STATE.done = null;
      try{ localStorage.setItem(TP_STORAGE_KEY, res.d.job_id); }catch(e){}
      renderHomeAddFab();
      tpFollow(res.d.job_id, null);
    })
    .catch(function(e){
      tpClose();
      showToast('请求失败：' + e, 'danger');
    });
}

function tpFollow(jobId, done){
  var st = TP_STATE;
  if(!st) return;
  if(st.es){ try{ st.es.close(); }catch(e){} }

  var es = new EventSource('api/task/job/' + jobId + '/stream');
  st.es = es;

  es.onmessage = function(ev){
    if(!TP_STATE || TP_STATE !== st || st.cancelled) return;
    var d;
    try{ d = JSON.parse(ev.data); }catch(e){ return; }
    tpRender(d);

    if(d.phase === 'cancelled'){
      try{ es.close(); }catch(e){}
      tpClose();
      showToast('已取消本次' + tpKindWord(d) + '任务', 'warning');
      return;
    }
    if(d.phase === 'error'){
      try{ es.close(); }catch(e){}
      tpClose();
      showToast('处理失败：' + (d.error || '未知错误'), 'danger');
      return;
    }
    if(d.finished){
      try{ es.close(); }catch(e){}
      setTimeout(function(){
        if(!TP_STATE || TP_STATE !== st || st.cancelled) return;
        tpFinish(d);
      }, 450);
    }
  };

  es.onerror = function(){
    try{ es.close(); }catch(e){}
    fetch('api/task/job/' + jobId + '/status')
      .then(function(r){ return r.ok ? r.json() : null; })
      .then(function(d){
        if(!TP_STATE || TP_STATE !== st) return;
        if(!d){
          tpClose();
          return;
        }
        if(d.phase === 'cancelled'){
          tpClose();
          showToast('已取消本次' + tpKindWord(d) + '任务', 'warning');
          return;
        }
        if(d.phase === 'error'){
          tpClose();
          showToast('处理失败：' + (d.error || '未知错误'), 'danger');
          return;
        }
        if(d.finished){
          tpFinish(d);
          return;
        }
        showToast('进度连接中断，任务仍在后台运行', 'warning');
        renderHomeAddFab();
      })
      .catch(function(){
        showToast('进度连接中断，任务仍在后台运行', 'warning');
        renderHomeAddFab();
      });
  };
}

/* 从后台唤起进度弹窗 */
function tpRestore(){
  if(!TP_STATE || !TP_STATE.jobId) return;
  var id = TP_STATE.jobId;
  tpShow();
  fetch('api/task/job/' + id + '/status')
    .then(function(r){ return r.ok ? r.json() : null; })
    .then(function(d){
      if(!TP_STATE || TP_STATE.jobId !== id) return;
      if(!d){ tpClose(); return; }
      if(d.kind) TP_STATE.kind = d.kind;
      if(d.phase === 'cancelled'){
        tpClose();
        showToast('已取消本次' + tpKindWord(d) + '任务', 'warning');
        return;
      }
      if(d.phase === 'error'){
        tpClose();
        showToast('处理失败：' + (d.error || '未知错误'), 'danger');
        return;
      }
      if(d.finished){ tpFinish(d); return; }
      if(d.paused){
        fetch('api/task/job/' + id + '/resume', { method: 'POST' }).catch(function(){});
      }
      tpRender(d);
      tpFollow(id, TP_STATE.done);
    })
    .catch(function(){
      showToast('读取后台任务失败', 'danger');
      renderHomeAddFab();
    });
}

/* 页面重新打开时恢复后台任务按钮 */
function tpRestoreFromStorage(){
  var id = null;
  try{ id = localStorage.getItem(TP_STORAGE_KEY); }catch(e){}
  if(!id || TP_STATE) return;
  fetch('api/task/job/' + id + '/status')
    .then(function(r){ return r.ok ? r.json() : null; })
    .then(function(d){
      if(!d){
        try{ localStorage.removeItem(TP_STORAGE_KEY); }catch(e){}
        renderHomeAddFab();
        return;
      }
      if(d.finished || d.phase === 'cancelled' || d.phase === 'error'){
        try{ localStorage.removeItem(TP_STORAGE_KEY); }catch(e){}
        renderHomeAddFab();
        return;
      }
      TP_STATE = {jobId: id, kind: d.kind || 'download', es: null, cancelled: false, done: null, hidden: true};
      if(d.paused){
        fetch('api/task/job/' + id + '/resume', { method: 'POST' }).catch(function(){});
      }
      renderHomeAddFab();
    })
    .catch(function(){ renderHomeAddFab(); });
}

tpRestoreFromStorage();

/* ---------- 统一输入弹窗（二级） ---------- */
function askInput(opts){
  return new Promise(function(resolve){
    opts = opts || {};
    // 同一个输入弹窗会用于新建文件夹/重命名等不同场景，按标题分开记历史
    var histKind = 'ask:' + String(opts.title || opts.label || '输入')
      .replace(/\s+/g, '-').slice(0, 40);
    // noHistory：该输入框不显示、不记录历史（如目录选择器里的「新建文件夹」）
    var histAttr = opts.noHistory
      ? ' data-no-input-history="1" autocomplete="off"'
      : ' data-history-kind="' + esc(histKind) + '"';
    var html = '<div style="text-align:left">'
      + formRow(opts.label || '名称',
          '<input id="askInputField" class="ask-input" type="text"'
          + histAttr + ' value="'
          + esc(opts.value || '') + '" placeholder="' + esc(opts.placeholder || '') + '">')
      + (opts.hint ? '<div class="ask-hint">' + esc(opts.hint) + '</div>' : '')
      + '</div>';

    // 独立弹窗：叠在父级（如 NAS 选择器）之上，关闭后父级仍然保留
    $('askInputTitle').textContent = opts.title || '请输入';
    $('askInputMsg').innerHTML = html;
    var ok = $('askInputOkBtn');
    ok.style.display = '';
    ok.textContent = opts.okText || '确定';
    ok.className = 'btn primary ' + (opts.okCls || '');
    var cancel = $('askInputCancelBtn');
    if(cancel) cancel.style.display = '';   // 属性弹窗可能隐藏过取消按钮
    var _aim = $('askInputModal');
    _aim.classList.add('active');
    if(typeof bringFloatFront === 'function') bringFloatFront(_aim);

    var inp = $('askInputField');
    setTimeout(function(){ if(inp){ inp.focus(); inp.select(); } }, 60);

    function finish(val){
      ok.onclick = null;
      if(cancel) cancel.onclick = null;
      $('askInputModal').classList.remove('active');
      resolve(val);
    }

    ok.onclick = function(){
      var v = (inp && inp.value || '').trim();
      if(!v && !opts.allowEmpty){ showToast('不能为空', 'warning'); return; }
      finish(v);
    };
    if(cancel) cancel.onclick = function(){ finish(null); };
    if(inp){
      inp.onkeydown = function(ev){
        if(ev.isComposing || ev.keyCode === 229) return;   // 中文输入法组合期
        if(ev.key === 'Enter'){ ok.click(); }
        else if(ev.key === 'Escape'){ finish(null); }
      };
    }
  });
}





/* ---------- 弹窗文件管理器：拖拽框选 ---------- */
(function initFmMarquee(){
  var dragging = false, sx = 0, sy = 0, boxEl = null;
  var moved = false;
  var _baseSel = null;    // 按下时的选中快照
  var _additive = false;  // 是否 Ctrl 框选（按下时锁定）

  function painted(){
    var s = fmState();
    if(!s) return;
    var host = fmEl('fmList');
    if(!host) return;
    host.querySelectorAll('.row').forEach(function(r){
      r.classList.toggle('selected', s.selected.has(r.dataset.id));
    });
  }

  function clearBox(){
    if(boxEl && boxEl.parentNode) boxEl.parentNode.removeChild(boxEl);
    boxEl = null;
  }

  function onMove(ev){
    if(!dragging || !boxEl) return;
    var dx = Math.abs(ev.clientX - sx), dy = Math.abs(ev.clientY - sy);
    if(!moved && dx < 4 && dy < 4) return;      // 抖动阈值
    if(!moved){
      // 首次越过阈值：正式进入框选
      justMarqueed = true;
      var _host0 = fmEl('fmList');
      if(_host0) _host0._suppressClick = true;
    }
    moved = true;

    var x = Math.min(sx, ev.clientX), y = Math.min(sy, ev.clientY);
    var w = dx, h = dy;
    boxEl.style.left = x + 'px';
    boxEl.style.top = y + 'px';
    boxEl.style.width = w + 'px';
    boxEl.style.height = h + 'px';

    var s = fmState();
    var host = fmEl('fmList');
    if(!s || !host) return;

    // 每帧按「按下快照 ⊕ 当前框内」重算，避免反复增删导致状态漂移
    var additive = _additive || !!(ev.ctrlKey || ev.metaKey);
    var next = new Set();
    if(additive && _baseSel){
      _baseSel.forEach(function(id){ next.add(id); });
    }
    var rect = {left: x, top: y, right: x + w, bottom: y + h};
    host.querySelectorAll('.row').forEach(function(r){
      var b = r.getBoundingClientRect();
      var hit = !(b.right < rect.left || b.left > rect.right ||
                  b.bottom < rect.top || b.top > rect.bottom);
      if(!hit) return;
      var id = r.dataset.id;
      if(additive && next.has(id)){
        next.delete(id);          // 快照里有 → 本帧取消
      } else {
        next.add(id);             // 快照没有 → 加上
      }
    });
    s.selected = next;
    painted();
  }

  var justMarqueed = false;

  function onUp(){
    var _was = dragging && moved;
    justMarqueed = _was;
    dragging = false;
    clearBox();
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('mouseup', onUp);
    var host = fmEl('fmList');
    if(host){
      if(_was){
        // 框选刚结束：吞掉紧随的 click
        setTimeout(function(){ host._suppressClick = false; }, 0);
      } else {
        host._suppressClick = false;
      }
    }
  }

  document.addEventListener('mousedown', function(ev){
    if(ev.button !== 0) return;
    var host = fmEl('fmList');
    if(!host) return;
    var modal = fmRoot();
    if(!modal || !modal.classList.contains('active')) return;
    if(!host.contains(ev.target)) return;
    // 延迟判定：行上也可起拖，移动超阈值才算框选；未移动则走 click 选中
    var _onRow = !!(ev.target.closest && ev.target.closest('.row'));
    if(!_onRow){
      ev.preventDefault();                              // 空白处：阻止浏览器选中文字
    }

    var s = fmState();
    if(!s) return;

    // 记录按下时的选中快照，Ctrl 框选据此做反选
    _baseSel = new Set(s.selected);
    _additive = !!(ev.ctrlKey || ev.metaKey);

    dragging = true;
    moved = false;
    sx = ev.clientX; sy = ev.clientY;

    boxEl = document.createElement('div');
    boxEl.className = 'marquee-box';
    boxEl.style.left = sx + 'px';
    boxEl.style.top = sy + 'px';
    boxEl.style.width = '0px';
    boxEl.style.height = '0px';
    document.body.appendChild(boxEl);

    document.addEventListener('mousemove', onMove);
    document.addEventListener('mouseup', onUp);
  });

  // 点击列表空白处：清空选中（框选刚结束的那次 click 要吞掉）
  document.addEventListener('click', function(ev){
    if(justMarqueed){ justMarqueed = false; ev.stopPropagation(); return; }
    var host = fmEl('fmList');
    var modal = fmRoot();
    if(!host || !modal || !modal.classList.contains('active')) return;
    if(!host.contains(ev.target)) return;
    if(ev.target.closest && (ev.target.closest('.row') || ev.target.closest('button'))) return;
    var s2 = fmState();
    if(!s2) return;
    if(s2.selected.size === 0) return;
    s2.selected.clear();
    painted();
  }, true);
})();


/* ---------- 弹窗文件管理器：上传（P8 未完成） ---------- */
function fmUpload(){
  var s = fmState();
  if(!s) return;
  var targetId = fmCurDir().id;
  var drive = s.drive;

  pickNasPath({
    mode: 'files',
    title: '选择要上传的内容',
    okText: '上传',
    onPick: function(arr, curDir){
      var paths = arr.map(function(x){ return x.path; });
      var names = arr.map(function(x){
        return x.name || String(x.path || '').split('/').pop();
      });

      function doUpload(){
        submitUploadJob(paths, drive, targetId);
      }

      // 上传前检查目标目录是否已有同名项，避免误合并/误覆盖
      fetch('api/drive/' + encodeURIComponent(drive)
            + '/list?folder_id=' + encodeURIComponent(targetId))
        .then(function(r){ return r.json(); })
        .then(function(d){
          var have = {};
          ((d && d.items) || []).forEach(function(it){
            if(it && it.name != null) have[String(it.name)] = it;
          });
          var conflicts = [];
          names.forEach(function(n){
            if(n && have[n] && conflicts.indexOf(n) < 0) conflicts.push(n);
          });
          if(!conflicts.length){ doUpload(); return; }
          var line = conflicts.map(function(n){ return '<b>' + esc(n) + '</b>'; }).join('、');
          confirmAction(
            '目标目录已存在同名项：' + line
            + '<br><span style="font-size:12px;color:#999">继续上传会合并到已有文件夹；同名文件可能被覆盖。是否继续？</span>',
            {title: '目标目录存在同名项', okText: '仍然上传', okCls: 'danger'}
          ).then(function(yes){ if(yes) doUpload(); });
        })
        .catch(function(){
          // 检查失败不阻塞正常上传
          doUpload();
        });
    }
  });
}

/* 取上一级路径（限制在 NAS 根内；已在根返回 null） */
function nasParentOf(p){
  var root = (typeof window.__NAS_START_PATH === 'string') ? window.__NAS_START_PATH : '';
  if(!p || p === root) return null;
  var i = p.lastIndexOf('/');
  if(i <= 0) return null;
  var up = p.slice(0, i);
  if(up.length < root.length) return null;
  return up;
}


/* ---------- 鼠标侧键 ---------- */
/* 优先级：NAS 目录选择弹窗 > 弹窗版文件管理器 > 不响应
   必须 preventDefault，否则浏览器会执行默认后退（导致跳到已删除的 /files 报 Not Found） */
(function initSideButtons(){
  var lastHandled = 0;
  // 80ms 只用于吞掉同一物理按键的重复事件（mouseup + popstate 同时派发）
  // 不能再大，否则快速连按侧键会被误吞，表现为「历史只剩一步」
  function guard(){
    var now = Date.now();
    if(now - lastHandled < 80) return false;
    lastHandled = now;
    return true;
  }

  function nasBack(){
    return window.__nasBack ? window.__nasBack() : false;
  }
  function nasForward(){
    return window.__nasForward ? window.__nasForward() : false;
  }

  function fmUp(){
    return fmGoBack();
  }

  function fmForward(){
    return fmGoForward();
  }

  // 手动导航（双击进入 / 点面包屑）会清空前进栈

  document.addEventListener('mouseup', function(ev){
    if(ev.button !== 3 && ev.button !== 4) return;
    var modal = fmRoot();
    var sub = $('subConfirmModal');
    var inFm = modal && modal.classList.contains('active');
    var inSub = sub && sub.classList.contains('active');

    // 不在这两个弹窗里：不拦截（保持浏览器默认行为）
    if(!inFm && !inSub) return;

    ev.preventDefault();
    ev.stopPropagation();
    if(!guard()) return;

    if(ev.button === 3){          // 后退
      if(inSub && nasBack()) return;
      if(inFm) fmUp();
    } else {                       // 前进
      if(inSub && nasForward()) return;
      if(inFm) fmForward();
    }
  }, true);

  // 部分浏览器会同时派发 popstate
  window.addEventListener('popstate', function(){
    var sub = $('subConfirmModal');
    var modal = fmRoot();
    if(sub && sub.classList.contains('active') && nasBack()) return;
    if(modal && modal.classList.contains('active')) fmUp();
  });
})();
