/* ---------- 任务面板（首页 / 文件管理器共用） ---------- */
/* 依赖 ui.js 提供：$ / esc / showToast / confirmAction */
/* 容器：#confirmActionModal  #confirmActionMsg  #confirmActionExtra */

var _taskTimer = null;

var _tkTab = 'download';    // 当前标签页：upload / download
var _tkFilter = 'running';
var _tkPage = 1;
var _tkDriveFilter = {download: 'all', upload: 'all'};   // 网盘筛选（列表 + 实时速度）
var TK_PAGE_SIZE = 50;      // 进行中 / 已完成 / 失败（展开的子项不计入）

function _tkDriveFilterGet(){
  return _tkDriveFilter[_tkTab] || 'all';
}
function _tkDriveFilterSet(v){
  _tkDriveFilter[_tkTab] = v || 'all';
}

var _tkHostId = 'confirmActionMsg';
var _tkActiveHost = null;
var TK_HOSTS = {};        // hostId -> {root, state}
var TK_ACTIVE = null;
function _tkRoot(){
  if(TK_ACTIVE && TK_HOSTS[TK_ACTIVE]) return TK_HOSTS[TK_ACTIVE].root;
  return document.getElementById(_tkHostId) || document.getElementById('confirmActionMsg');
}
function _tkQS(sel){ var r = _tkRoot(); return r ? r.querySelectorAll(sel) : []; }
function tkEl(id){ var r = _tkRoot(); return r ? r.querySelector('#' + id) : null; }
function tkSnapshot(){
  return {
    tab: _tkTab, filter: _tkFilter, page: _tkPage,
    driveFilter: {download: _tkDriveFilter.download, upload: _tkDriveFilter.upload},
    snap: _tkSnap, driveSel: _tkDriveSel, lastSig: _tkLastSig, hold: _tkHold,
    acc: _tkAcc
  };
}
function tkRestore(st){
  if(!st) return;
  _tkTab = st.tab || 'download';
  _tkFilter = st.filter || 'running';
  _tkPage = st.page || 1;
  _tkDriveFilter = {download: (st.driveFilter && st.driveFilter.download) || 'all',
                    upload: (st.driveFilter && st.driveFilter.upload) || 'all'};
  _tkSnap = st.snap || null;
  _tkDriveSel = st.driveSel || null;
  _tkLastSig = st.lastSig || '';
  _tkHold = st.hold || 0;
  _tkAcc = st.acc || {open: {}, tree: {}};
}
function tkActivateHost(hostId, root){
  if(TK_ACTIVE === hostId){
    if(root){
      if(!TK_HOSTS[hostId]) TK_HOSTS[hostId] = {root: root, state: null};
      else TK_HOSTS[hostId].root = root;
    }
    _tkHostId = hostId;
    return;
  }
  if(TK_ACTIVE && TK_HOSTS[TK_ACTIVE]) TK_HOSTS[TK_ACTIVE].state = tkSnapshot();
  var h = TK_HOSTS[hostId];
  if(!h){ h = TK_HOSTS[hostId] = {root: root, state: null}; }
  else if(root) h.root = root;
  TK_ACTIVE = hostId;
  _tkHostId = hostId;
  _tkActiveHost = h.root || null;
  tkRestore(h.state);
  if(h.root){
    h.root.onpointerdown = h.root.onpointerdown || function(){ tkActivateHost(hostId); };
  }
  if(_taskTimer){ clearInterval(_taskTimer); _taskTimer = null; }
  tkStartTimer(h);
}

/* 启动当前宿主的面板轮询（0.5 秒一次，宿主不可见就自停） */
function tkStartTimer(h){
  if(_taskTimer){ clearInterval(_taskTimer); _taskTimer = null; }
  _taskTimer = setInterval(function(){
    var _host = _tkActiveHost || (h && h.root);
    var _visible = _host && _host.isConnected
      && _host.getClientRects && _host.getClientRects().length > 0;
    if(!tkEl('tkList') || !_visible){
      clearInterval(_taskTimer); _taskTimer = null; return;
    }
    refreshTaskPanel();
  }, 500);
}

function openTaskPanel(fresh, tab){
  _openTaskPanel('confirmActionMsg', fresh, tab, null, true);
}

function openTaskPanelIn(hostId, fresh, tab, drive){
  _openTaskPanel(hostId, fresh, tab, drive, false);
}

/* 停止任务面板轮询。
   hostId 可选：只停止指定宿主，避免关闭文件管理器/切换左侧导航时
   把另一个仍开着的「传输任务中心」弹窗轮询一起停掉。 */
function stopTaskPanel(hostId){
  if(hostId && TK_ACTIVE !== hostId) return false;
  if(_taskTimer){ clearInterval(_taskTimer); _taskTimer = null; return true; }
  return false;
}

/* 文件管理器关闭/切页后，如果独立的任务中心弹窗还开着，恢复它的轮询 */
function tkResumeVisiblePanel(){
  if(_taskTimer) return;
  var host = document.getElementById('confirmActionMsg');
  if(!host || !host.querySelector('#tkList')) return;
  if(!host.isConnected || !host.getClientRects || host.getClientRects().length === 0) return;
  if(TK_ACTIVE === 'confirmActionMsg'){
    _tkActiveHost = host;
    tkStartTimer(null);
  } else {
    tkActivateHost('confirmActionMsg', host);
  }
}

function _openTaskPanel(hostId, fresh, tab, drive, modal){
  stopTaskPanel();
  var host = document.getElementById(hostId);
  if(!host) return;
  _tkActiveHost = host;
  tkActivateHost(hostId, host);
  if(fresh){
    _tkTab = (tab === 'upload') ? 'upload' : (tab === 'cross' ? 'cross' : 'download');
    _tkFilter = 'running';
    _tkPage = 1;
    _tkDriveFilter = {download: drive || 'all', upload: drive || 'all', cross: drive || 'all'};
    _tkAccReset();
    _tkLastSig = '';
    _tkHold = 0;
  }
  var html =
    '<div style="text-align:left;width:' + (modal ? '100%' : '1120px') + ';max-width:100%;min-width:0">'
    + '<div class="tk-tabs">'
    + '<button class="tk-tab" data-tab="download">下载任务</button>'
    + '<button class="tk-tab" data-tab="upload">上传任务</button>'
    + '<button class="tk-tab" data-tab="cross">跨盘转存任务</button>'
    + '</div>'
    + '<div id="tkSettings" style="display:flex;gap:8px;align-items:center;margin:10px 0;flex-wrap:wrap"></div>'
    + '<div class="tk-subtabs">'
    + '<button class="tk-sub" data-f="all">全部</button>'
    + '<button class="tk-sub" data-f="running">进行中</button>'
    + '<button class="tk-sub" data-f="done">已完成</button>'
    + '<button class="tk-sub" data-f="failed">失败</button>'
    + '<span id="tkActionBar" style="margin-left:auto;display:inline-flex;gap:8px;align-items:center">'
    + '<span class="tk-batch" id="tkBatchBar" style="display:none">'
    + '<button class="btn" id="tkStartAll" title="按列表顺序全部开始，超出的排队">全部开始</button>'
    + '<button class="btn" id="tkPauseAll" title="暂停所有进行中的任务">全部暂停</button>'
    + '</span>'
    + '<span class="tk-batch" id="tkRetryAllBar" style="display:none">'
    + '<button class="btn danger" id="tkRetryAll" title="重试当前类型下所有失败任务">全部重试</button>'
    + '</span>'
    + '<span id="tkClearWrap" style="display:inline-flex;align-items:center">'
    + '<button class="btn danger" id="tkClear" style="padding:5px 12px;font-size:12px">清空记录</button>'
    + '</span>'
    + '</span>'
    + '</div>'
    + '<div id="tkList" class="tk-list-fixed" style="border:1px solid #eee;border-radius:8px;overflow-y:auto;overflow-x:hidden"></div>'
    + '<div class="pager" id="tkPager">'
    + '<button class="pg-arrow" data-pg="prev" title="上一页">‹</button>'
    + '<div class="pg-nums" id="tkPgNums"></div>'
    + '<button class="pg-arrow" data-pg="next" title="下一页">›</button>'
    + '<span class="pg-info" id="tkPgInfo"></span>'
    + '</div>';
  html += '</div>';

  if(modal){
    $('confirmActionTitle').textContent = '传输任务中心';
    var ok = $('confirmActionOkBtn');
    ok.style.display = 'none';
    // 左下角按钮
    $('confirmActionExtra').style.display = 'none';
    $('confirmActionExtra').innerHTML = '';
    document.querySelector('#confirmActionModal .modal').classList.add('modal-tall');
    var cm = $('confirmActionModal');
    cm.classList.add('active');
    cm.classList.add('task-float');
    if(typeof bindFloatFocus === 'function') bindFloatFocus(cm);
    if(typeof bindModalDrag === 'function'){
      bindModalDrag(cm, cm.querySelector('.modal'), cm.querySelector('.modal-head'), 'task_modal_pos');
    }
    if(typeof bringFloatFront === 'function') bringFloatFront(cm);
  }
  host.innerHTML = html;
  if(typeof updBatchBar === 'function') updBatchBar();

  // 标签切换
  _tkQS('.tk-tab').forEach(function(b){
    b.classList.toggle('active', b.dataset.tab === _tkTab);
    b.onclick = function(){
      _tkTab = b.dataset.tab;
      // 切换大标签时不要把子标签筛成 all（界面上没有「全部」这一项），
      // 无效值一律回落到「进行中」，避免清空记录误删全部
      if(_tkFilter !== 'all' && _tkFilter !== 'running' && _tkFilter !== 'done' && _tkFilter !== 'failed'){
        _tkFilter = 'running';
      }
      _tkQS('.tk-tab').forEach(function(x){
        x.classList.toggle('active', x.dataset.tab === _tkTab);
      });
      // 三类任务的 id 来自不同表，会撞号；切换大标签必须清掉展开树/签名/分页
      _tkAccReset();
      _tkLastSig = '';
      _tkPage = 1;
      _tkSnapList = [];
      _tkDriveSel = null;
      tkRenderSettings();
      refreshTaskPanel();
    };
  });

  // 子标签切换
  _tkQS('.tk-sub').forEach(function(b){
    b.onclick = function(){
      if(_tkFilter === b.dataset.f) return;   // 同一子标签重复点击不重新拉
      _tkFilter = b.dataset.f;
      _tkPage = 1;
      // 三个子标签各自显示不同状态的树，切换时必须丢弃缓存的旧树，
      // 否则进行中/已完成/失败展开出来是同一份内容。
      _tkAccReset();
      // 立刻反馈：先高亮子标签 + 清空列表显示加载态，不等网络
      _tkQS('.tk-sub').forEach(function(x){
        x.classList.toggle('active', x.dataset.f === _tkFilter);
      });
      var _h = tkEl('tkList');
      if(_h) _h.innerHTML = '<div class="tk-empty">加载中…</div>';
      if(typeof updBatchBar === 'function') updBatchBar();
      // 重置轮询计时，避免切换瞬间有在途请求和新请求互相覆盖
      if(_taskTimer){ clearInterval(_taskTimer); _taskTimer = null; }
      if(tkEl('tkList')){
        _taskTimer = setInterval(function(){
          if(!tkEl('tkList')){ clearInterval(_taskTimer); _taskTimer = null; return; }
          refreshTaskPanel();
        }, 500);
      }
      refreshTaskPanel(true);
    };
  });

  // 首次打开：先按当前 _tkFilter 高亮一次（refreshTaskPanel 返回前也不会没选中）
  if(_tkFilter !== 'all' && _tkFilter !== 'running' && _tkFilter !== 'done' && _tkFilter !== 'failed'){
    _tkFilter = 'running';
  }
  _tkQS('.tk-sub').forEach(function(x){
    x.classList.toggle('active', x.dataset.f === _tkFilter);
  });

  // 批量控制（仅"进行中"子标签显示）
  function updBatchBar(){
    var bar = tkEl('tkBatchBar');
    if(bar) bar.style.display = (_tkFilter === 'running') ? 'inline-flex' : 'none';
    var rb = tkEl('tkRetryAllBar');
    if(rb) rb.style.display = (_tkFilter === 'failed') ? 'inline-flex' : 'none';
  }
  function batchCall(action, label, confirmMsg){
    var go = function(){
      var btn = $('tk' + action);
      if(btn){ btn.disabled = true; }
      var ep = {'StartAll':'start_all','PauseAll':'pause_all'}[action] || action;
      var revertAll = _tkOptimisticBatch(action === 'PauseAll');
      _tkBeginCtl();
      fetch('api/task/batch/' + ep + '?kind=' + _tkTab, {method: 'POST'})
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
        .then(function(res){
          if(btn){ btn.disabled = false; }
          _tkEndCtl();
          if(!res.ok){
            if(revertAll) revertAll(false);
            var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '操作失败';
            showToast(String(m), 'danger');
            return;
          }
          if(revertAll) revertAll(true);
          var pasteWord = {'StartAll':'已开始','PauseAll':'已暂停'}[action] || label;
          showToast(pasteWord + '：' + (res.d.count || 0) + ' 条', 'success');
          _tkPage = 1;
          var roots = _tkOpenRootIds();
          if(roots.length){
            refreshTreesFor(roots, function(){ refreshTaskPanel(); });
          } else {
            refreshTaskPanel();
          }
        })
        .catch(function(e){
          if(btn){ btn.disabled = false; }
          _tkEndCtl();
          if(revertAll) revertAll(false);
          showToast('请求失败：' + e, 'danger');
        });
    };
    if(confirmMsg){
      confirmAction(confirmMsg, {title: label, okText: label, okCls: 'danger'})
        .then(function(yes){ if(yes) go(); });
    } else {
      go();
    }
  }

  tkEl('tkStartAll').onclick = function(){ batchCall('StartAll', '全部开始'); };
  tkEl('tkPauseAll').onclick = function(){ batchCall('PauseAll', '全部暂停'); };
  tkEl('tkRetryAll').onclick = function(){
    var isUp = (_tkTab === 'upload');
    var word = isUp ? '上传' : '下载';
    var desc = isUp
      ? '失败的哈希会重新计算，上传失败的会重新上传。'
      : '会清理下载了一半的文件和 .aria2，再按原队列位置重新下载。';
    confirmAction(
      '确定重试全部失败' + word + '任务吗？<br>'
      + '<span style="font-size:12px;color:#999">' + desc + '</span>',
      {title: '全部重试', okText: '全部重试', okCls: 'danger'}
    ).then(function(yes){
      if(!yes) return;
      var btn = tkEl('tkRetryAll');
      if(btn) btn.disabled = true;
      _tkBeginCtl();
      fetch('api/task/batch/retry_all?kind=' + encodeURIComponent(_tkTab),
            {method: 'POST'})
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
        .then(function(res){
          if(btn) btn.disabled = false;
          _tkEndCtl();
          if(!res.ok){
            var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '重试失败';
            showToast(String(m), 'danger');
            return;
          }
          showToast('已重试 ' + (res.d.count || 0) + ' 条', 'success');
          _tkPage = 1;
          _tkAccReset();
          refreshTaskPanel(true);
        })
        .catch(function(e){
          if(btn) btn.disabled = false;
          _tkEndCtl();
          showToast('请求失败：' + e, 'danger');
        });
    });
  };

  tkEl('tkClear').onclick = function(){
    // 清空范围跟随当前子标签；"进行中" 也允许清空（会先停止任务）
    var scope = (_tkFilter === 'running' || _tkFilter === 'done' || _tkFilter === 'failed')
              ? _tkFilter : 'all';
    var scopeText = scope === 'running' ? '进行中（会停止任务）'
                  : scope === 'done' ? '已完成'
                  : scope === 'failed' ? '失败'
                  : '全部';
    var isUp = (_tkTab === 'upload');
    var titleLine, desc;
    if(isUp){
      titleLine = '确定清空「' + scopeText + '」的上传记录吗？';
      desc = '只删除上传任务记录，不影响已上传到网盘的文件。';
    } else if(scope === 'done'){
      titleLine = '确定清空「已完成」的下载记录吗？';
      desc = '只删除任务记录，已下载好的文件保留。';
    } else if(scope === 'failed'){
      titleLine = '确定清空「失败」的下载记录吗？';
      desc = '删除「失败」记录，并删除下载了一半的文件和 .aria2 校验文件。';
    } else if(scope === 'running'){
      titleLine = '确定清空「进行中」的全部任务吗？';
      desc = '已下载的部分会被删除，重新下载需从头下载';
    } else {
      titleLine = '确定清空「全部」的下载记录吗？';
      desc = '删除全部记录：已完成的文件保留，未完成的半成品删除。';
    }
    confirmAction(titleLine
      + '<br><span style="font-size:12px;color:#999">' + desc + '</span>',
      {title:'清空记录', okText:'确认清空', okCls:'danger'})
      .then(function(yes){
        if(!yes) return;
        // 清空期间暂停轮询，避免旧的在途轮询把列表又刷回来
        _tkBeginCtl();
        _tkHold = Date.now() + 30000;
        // 先把列表瞬间清空，不等后端
        var host = tkEl('tkList');
        if(host){
          host.innerHTML = '<div style="padding:24px;text-align:center;color:#999;font-size:13px">已清空</div>';
        }
        var nums = tkEl('tkPgNums');
        if(nums){ nums.innerHTML = ''; nums.dataset.sig = ''; }
        _tkPage = 1;
        var loadingToast = showToast('正在清空…', 'success', 1200);
        function clearTip(msg, type){
          if(loadingToast && loadingToast.parentNode) loadingToast.remove();
          loadingToast = null;
          showToast(msg, type);
        }

        fetch('api/task/clear?kind=' + _tkTab + '&status=' + scope, {method: 'DELETE'})
          .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
          .then(function(res){
            if(!res.ok){
              var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '清空失败';
              clearTip(String(m), 'danger');
              _tkEndCtl();
              refreshTaskPanel(true);
              return;
            }
            clearTip('已清空 ' + (res.d.removed || 0) + ' 条记录', 'success');
            _tkAccReset();
            _tkPage = 1;
            _tkEndCtl();
            refreshTaskPanel(true);
          })
          .catch(function(e){
            clearTip('清空失败：' + zhText(e), 'danger');
            _tkEndCtl();
            refreshTaskPanel(true);
          });
      });
  };

  // 先把子标签数字清掉，避免拿上一次会话的旧 stats 闪一下
  _tkQS('.tk-sub').forEach(function(x){
    var k = x.dataset.f;
    x.textContent = (k === 'all' ? '全部' : k === 'running' ? '进行中' : k === 'done' ? '已完成' : '失败');
  });
  tkRenderSettings();
  applySnapshot();
  refreshTaskPanel(fresh ? true : undefined);
  if(typeof updBatchBar === 'function') updBatchBar();
  tkStartTimer(null);
}

/* 按当前标签页渲染设置区（并发 + 对应限速） */
var _tkSnap = null;

var _tkDriveSel = null;

/* 只显示已登录且未在主页隐藏的网盘账号（网盘类型本身不是可选项） */
function _tkVisibleAccounts(){
  var accs = (typeof DRIVE_ACCOUNTS !== 'undefined' && DRIVE_ACCOUNTS) ? DRIVE_ACCOUNTS : [];
  var hidden = (typeof HOME_HIDDEN_DRIVES !== 'undefined' && HOME_HIDDEN_DRIVES) ? HOME_HIDDEN_DRIVES : [];
  return accs.filter(function(a){ return hidden.indexOf(a.id) < 0; });
}

function _tkDriveLimits(settings){
  var dl = (settings && settings.drive_limits) || null;
  var out = {};
  _tkVisibleAccounts().forEach(function(a){
    var n = parseInt((dl || {})[a.id], 10);
    out[a.id] = isNaN(n) ? 5 : Math.min(10, Math.max(1, n));
  });
  return out;
}
function _tkTotalDriveLimits(settings){
  var dl = _tkDriveLimits(settings);
  return Object.keys(dl).reduce(function(a,k){ return a + dl[k]; }, 0);
}
function tkRenderSettings(){
  var rootEl = _tkActiveHost || _tkRoot();
  var host = rootEl ? rootEl.querySelector('#tkSettings') : null;
  if(!host) return;
  if((typeof DRIVE_ACCOUNTS === 'undefined' || DRIVE_ACCOUNTS === null)
     && typeof loadDriveAccounts === 'function'){
    loadDriveAccounts().then(function(){ tkRenderSettings(); });
    return;
  }
  var inline = (_tkHostId !== 'confirmActionMsg');
  var isUp = (_tkTab === 'upload');
  var opts = '';
  for(var n=1;n<=10;n++){ opts += '<option value="'+n+'">'+n+'</option>'; }

  var _dl0 = _tkDriveLimits(_tkSnap && _tkSnap.settings);
  var _drives0 = Object.keys(_dl0);
  var _accs = _tkVisibleAccounts();
  var _filterKeys = _accs.map(function(a){ return a.id; });
  var _filt = _tkDriveFilterGet();
  if(!inline && _filt !== 'all' && _filterKeys.indexOf(_filt) < 0){
    _tkDriveFilterSet('all');
    _filt = 'all';
  }
  var filterSel = '';
  if(!inline){
    var fopts = '<option value="all">全部</option>';
    if(_accs.length){
      _accs.forEach(function(a){
        fopts += '<option value="'+esc(a.id)+'">'+esc(driveTypeName(a.type)+'（'+(a.name||'')+'）')+'</option>';
      });
    } else {
      fopts = '<option value="all">（还没有已登录的网盘）</option>';
    }
    filterSel = '<select id="tkDriveFilter" data-drive-logo="1" style="width:88px;padding:4px 6px;border:1px solid #e8e8e8;border-radius:6px">'+fopts+'</select>';
  }

  if(_tkTab === 'cross'){
    var _cl0 = ((_tkSnap && _tkSnap.settings) || {}).cross_down_limit_mb || 0;
    var _cu0 = ((_tkSnap && _tkSnap.settings) || {}).cross_up_limit_mb || 0;
    host.innerHTML =
      '<span style="font-size:12px;color:#666;margin-left:4px">下载限速</span>'
      + '<span class="limit-wrap"><input id="tkLimitDown" type="number" min="0" placeholder="不限" value="' + (_cl0 > 0 ? _cl0 : '') + '"><span class="suffix">MB/s</span></span>'
      + '<span style="font-size:12px;color:#666;margin-left:8px">上传限速</span>'
      + '<span class="limit-wrap"><input id="tkLimitUp" type="number" min="0" placeholder="不限" value="' + (_cu0 > 0 ? _cu0 : '') + '"><span class="suffix">MB/s</span></span>'
      + '<span id="tkCrossNet" style="font-size:12px;color:#1890ff;margin-left:8px;font-variant-numeric:tabular-nums"></span>';
  } else if(isUp){
    host.innerHTML =
      filterSel
      + '<span style="font-size:12px;color:#666;margin-left:4px">上传限速</span>'
      + '<span class="limit-wrap"><input id="tkLimit" type="number" min="0" placeholder="不限"><span class="suffix">MB/s</span></span>'
      + '<span id="tkNet" style="font-size:12px;color:#1890ff;margin-left:6px;font-variant-numeric:tabular-nums"></span>'
      + '<span style="font-size:12px;color:#666;margin-left:auto">并行</span>'
      + '<select id="tkConc" data-kind="upload" style="width:60px;padding:4px 6px;border:1px solid #e8e8e8;border-radius:6px">'+opts+'</select>';
  } else {
    var dl = _dl0;
    if(inline){
      _tkDriveSel = (_filt === 'all') ? (_drives0[0] || '')
        : (_drives0.indexOf(_filt) >= 0 ? _filt : (_drives0[0] || ''));
      host.innerHTML =
        '<span style="font-size:12px;color:#666;margin-left:4px">下载限速</span>'
        + '<span class="limit-wrap"><input id="tkLimit" type="number" min="0" placeholder="不限"><span class="suffix">MB/s</span></span>'
        + '<span id="tkNet" style="font-size:12px;color:#1890ff;margin-left:6px;font-variant-numeric:tabular-nums"></span>'
        + '<span style="font-size:12px;color:#666;margin-left:auto">并行</span>'
        + '<select id="tkDriveLimit"' + (_drives0.length ? '' : ' disabled') + ' style="width:60px;padding:4px 6px;border:1px solid #e8e8e8;border-radius:6px">'+opts+'</select>';
    } else {
      var drives = _drives0;
      if(!_tkDriveSel || drives.indexOf(_tkDriveSel) < 0) _tkDriveSel = drives[0];
      var dopts = '';
      drives.forEach(function(d){
        dopts += '<option value="'+esc(d)+'">'+esc(tkDriveAccountLabel(d))+'</option>';
      });
      host.innerHTML =
        filterSel
        + '<span style="font-size:12px;color:#666;margin-left:4px">下载限速</span>'
        + '<span class="limit-wrap"><input id="tkLimit" type="number" min="0" placeholder="不限"><span class="suffix">MB/s</span></span>'
        + '<span id="tkNet" style="font-size:12px;color:#1890ff;margin-left:6px;font-variant-numeric:tabular-nums"></span>'
        + '<span style="font-size:12px;color:#666;margin-left:auto">总并行：</span>'
        + '<b id="tkTotal" style="font-size:13px;color:#333;font-variant-numeric:tabular-nums">'+_tkTotalDriveLimits(_tkSnap && _tkSnap.settings)+'</b>'
        + '<select id="tkDrive" data-drive-logo="1"' + (drives.length ? '' : ' disabled') + ' style="width:88px;padding:4px 6px;border:1px solid #e8e8e8;border-radius:6px">'+dopts+'</select>'
        + '<select id="tkDriveLimit"' + (drives.length ? '' : ' disabled') + ' style="width:60px;padding:4px 6px;border:1px solid #e8e8e8;border-radius:6px">'+opts+'</select>';
      var driveEl = host.querySelector('#tkDrive');
      if(driveEl){
        driveEl.value = _tkDriveSel;
        driveEl.onchange = function(){
          _tkDriveSel = driveEl.value;
          var nowDl = _tkDriveLimits(_tkSnap && _tkSnap.settings);
          var dlEl = host.querySelector('#tkDriveLimit');
          if(dlEl) dlEl.value = String(nowDl[_tkDriveSel] || 5);
        };
      }
    }
    var driveLimEl = host.querySelector('#tkDriveLimit');
    if(driveLimEl){
      var nowDl0 = _tkDriveLimits(_tkSnap && _tkSnap.settings);
      driveLimEl.value = String(nowDl0[_tkDriveSel] || 5);
      driveLimEl.onchange = function(){
        var nowDl = _tkDriveLimits(_tkSnap && _tkSnap.settings);
        nowDl[_tkDriveSel] = parseInt(driveLimEl.value, 10) || 5;
        var totalEl = host.querySelector('#tkTotal');
        if(totalEl){
          totalEl.textContent = String(Object.keys(nowDl).reduce(function(a,k){ return a + nowDl[k]; }, 0));
        }
        saveTaskSettings();
      };
    }
  }

  var filtEl = host.querySelector('#tkDriveFilter');
  if(filtEl){
    filtEl.value = _filt;
    filtEl.onchange = function(){
      _tkDriveFilterSet(filtEl.value);
      _tkPage = 1;
      _tkAccReset();
      _tkLastSig = '';
      refreshTaskPanel(true);
      applySnapshot();
    };
  }

  if(_tkTab === 'cross'){
    var limDown = host.querySelector('#tkLimitDown');
    var limUp = host.querySelector('#tkLimitUp');
    var saveCrossLimits = function(){
      var dv = parseInt(limDown && limDown.value, 10) || 0;
      var uv = parseInt(limUp && limUp.value, 10) || 0;
      fetch('api/task/cross/settings', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({down_limit_mb: dv, up_limit_mb: uv})
      }).then(function(r){ return r.json(); })
        .then(function(d){
          if(_tkSnap && _tkSnap.settings){
            _tkSnap.settings.cross_down_limit_mb = (d && d.cross_down_limit_mb) || 0;
            _tkSnap.settings.cross_up_limit_mb = (d && d.cross_up_limit_mb) || 0;
          }
          showToast('已保存跨盘限速', 'success');
        }).catch(function(){});
    };
    [limDown, limUp].forEach(function(el){
      if(!el) return;
      el.onblur = saveCrossLimits;
      el.onkeydown = function(ev){ if(ev.key === 'Enter'){ el.blur(); } };
    });
  } else {
    var lim = host.querySelector('#tkLimit');
    if(lim){
      lim.onblur = function(){ saveTaskSettings(); };
      lim.onkeydown = function(ev){ if(ev.key === 'Enter'){ lim.blur(); } };
    }
  }
  var conc = host.querySelector('#tkConc');
  if(conc) conc.onblur = function(){ saveTaskSettings(); };
  applySnapshot();
}

function tkFmtSpeed(b){
  b = Number(b || 0);
  return (b > 0 ? (b / 1024 / 1024).toFixed(2) : '0.00') + ' MB/s';
}

/* 删除确认：文件处理对齐当前子标签的清空规则；已完成额外提供勾选框 */
function confirmDeleteRow(name, scope){
  var html = '确定删除「' + esc(name || '') + '」吗？';
  if(scope === 'done'){
    html += '<div style="margin-top:10px;font-size:13px;color:#555">'
      + '<label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer">'
      + '<input type="checkbox" id="delLocalChk"> 同时删除已下载文件</label></div>';
  } else if(scope === 'failed'){
    html += '<br><span style="font-size:12px;color:#999">会删除该任务下载了一半的文件和 .aria2 校验文件。</span>';
  } else {
    html += '<br><span style="font-size:12px;color:#999">会删除半成品文件，并停止该任务的 aria2 下载。</span>';
  }
  return confirmAction(html, {title: '删除任务', okText: '删除', okCls: 'danger'})
    .then(function(yes){
      if(!yes) return null;
      var c = document.getElementById('delLocalChk');
      return {removeFiles: !!(c && c.checked)};
    });
}

/* 重新下载确认：会删除已下载文件，任务按原队列位置重新下载 */
function confirmRedownload(name){
  var html = '确定重新下载「' + esc(name || '') + '」吗？'
    + '<br><span style="font-size:12px;color:#999">已下载的文件会被删除，任务会重新加入进行中，并保持原来的队列位置。</span>';
  return confirmAction(html, {title: '重新下载', okText: '重新下载', okCls: 'primary'});
}

function applySnapshot(){
  var host = _tkActiveHost || _tkRoot();
  var s = _tkSnap && _tkSnap.settings;
  if(!s){
    var el0 = host ? host.querySelector('#tkNet') : null;
    if(el0){ el0.textContent = '0.00 MB/s'; el0.style.display = ''; }
    return;
  }
  var isUp = (_tkTab === 'upload');
  var netEl = (_tkActiveHost || document).querySelector('#tkNet');
  if(netEl){
    var net = s.net || {};
    var filt = _tkDriveFilterGet();
    var _accIds = (typeof DRIVE_ACCOUNTS !== 'undefined' && DRIVE_ACCOUNTS) ? DRIVE_ACCOUNTS.map(function(a){ return a.id; }) : null;
    var validDrives = (_accIds && _accIds.length) ? _accIds : Object.keys(_tkDriveLimits(s));
    if(filt !== 'all' && validDrives.indexOf(filt) < 0){
      _tkDriveFilterSet('all');
      filt = 'all';
    }
    var byDrive = isUp ? (net.upload_speed_by_drive || {})
                       : (net.download_speed_by_drive || {});
    var totalSp = isUp ? (net.upload_speed || 0) : (net.download_speed || 0);
    var sp = filt === 'all' ? totalSp : (byDrive[filt] || 0);
    netEl.textContent = tkFmtSpeed(sp);
    netEl.style.display = '';
  }
  if(_tkTab === 'cross' && host){
    var cnEl = host.querySelector('#tkCrossNet');
    if(cnEl){
      var cnNet = s.net || {};
      cnEl.textContent = '↓ ' + tkFmtSpeed(cnNet.down || 0)
        + '  ↑ ' + tkFmtSpeed(cnNet.up || 0);
    }
  }
  var ae = document.activeElement;
  if(ae && (ae.id === 'tkLimit' || ae.id === 'tkLimitDown'
            || ae.id === 'tkLimitUp' || ae.id === 'tkConc'
            || ae.id === 'tkDrive' || ae.id === 'tkDriveLimit')) return;

  if(_tkTab === 'cross'){
    var _cl = Number(s.cross_down_limit_mb || 0);
    var _cu = Number(s.cross_up_limit_mb || 0);
    var _clEl = host.querySelector('#tkLimitDown');
    var _cuEl = host.querySelector('#tkLimitUp');
    if(_clEl) _clEl.value = _cl > 0 ? _cl : '';
    if(_cuEl) _cuEl.value = _cu > 0 ? _cu : '';
    return;
  }

  if(isUp){
    if(host.querySelector('#tkConc')){
      host.querySelector('#tkConc').value = String(s.upload_concurrent || 3);
    }
  } else {
    var dl = _tkDriveLimits(s);
    var drives = Object.keys(dl);
    if(!_tkDriveSel || drives.indexOf(_tkDriveSel) < 0) _tkDriveSel = drives[0];
    var driveEl = host.querySelector('#tkDrive');
    if(driveEl){
      var have = {};
      for(var i=0;i<driveEl.options.length;i++){ have[driveEl.options[i].value] = true; }
      drives.forEach(function(d){
        if(!have[d]){
          var op = document.createElement('option');
          op.value = d; op.textContent = tkDriveAccountLabel(d);
          driveEl.appendChild(op);
        }
      });
      driveEl.value = _tkDriveSel;
    }
    var totalEl = host.querySelector('#tkTotal');
    if(totalEl){
      totalEl.textContent = String(drives.reduce(function(a,k){ return a + dl[k]; }, 0));
    }
    var dlimEl = host.querySelector('#tkDriveLimit');
    if(dlimEl) dlimEl.value = String(dl[_tkDriveSel] || 5);
  }
  if(host.querySelector('#tkLimit')){
    var v2 = isUp ? (s.upload_limit_mb || 0) : (s.download_limit_mb || 0);
    host.querySelector('#tkLimit').value = v2 > 0 ? v2 : '';
  }
}

var _tkEditing = false;   // 用户正在编辑限速/并发时，暂停回填

function saveTaskSettings(){
  var host = _tkActiveHost || _tkRoot();
  var limEl = host ? host.querySelector('#tkLimit') : null;
  if(!limEl) return;
  var isUp = (_tkTab === 'upload');
  var raw = (limEl.value || '').trim();
  var lim = raw === '' ? 0 : parseInt(raw, 10);
  if(isNaN(lim) || lim < 0) lim = 0;

  var body = {};
  if(isUp){
    var concEl = host.querySelector('#tkConc');
    if(!concEl) return;
    var conc = parseInt(concEl.value || '3', 10);
    if(isNaN(conc) || conc < 1) conc = 1;
    if(conc > 10) conc = 10;
    body.upload_concurrent = conc;
    body.upload_limit_mb = lim;
  } else {
    var driveEl = host.querySelector('#tkDrive'), driveLimEl = host.querySelector('#tkDriveLimit');
    if(!driveLimEl) return;
    var drive = driveEl ? driveEl.value : (_tkDriveSel || _tkDriveFilterGet());
    if(!drive || drive === 'all') return;
    var dl = parseInt(driveLimEl.value || '5', 10);
    if(isNaN(dl) || dl < 1) dl = 1;
    if(dl > 10) dl = 10;
    _tkDriveSel = drive;
    body.drive = drive;
    body.drive_limit = dl;
    body.download_limit_mb = lim;
  }

  fetch('api/task/settings', {
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify(body)
  })
    .then(function(r){ return r.json(); })
    .then(function(d){
      if(_tkSnap) _tkSnap.settings = d; else _tkSnap = {settings: d};
      if(limEl === document.activeElement || host.querySelector('#tkDrive') === document.activeElement
         || host.querySelector('#tkDriveLimit') === document.activeElement
         || host.querySelector('#tkConc') === document.activeElement) return;
      applySnapshot();
    })
    .catch(function(e){ showToast('保存设置失败：' + e, 'danger'); });
}

function pageSeq(cur, total){
  var out = [];
  function add(v){ if(out[out.length-1] !== v) out.push(v); }
  if(total <= 9){ for(var i=1;i<=total;i++) add(i); return out; }
  add(1);
  var s = Math.max(2, cur-2), e = Math.min(total-1, cur+2);
  if(s > 2) add('…');
  for(var j=s;j<=e;j++) add(j);
  if(e < total-1) add('…');
  add(total);
  return out;
}

function renderPager(cur, total, countOnPage, totalCount){
  var nums = tkEl('tkPgNums');
  var info = tkEl('tkPgInfo');
  if(!nums) return;

  // 分页按钮：仅在页数或当前页变化时重建
  var sig = cur + '/' + total;
  if(nums.dataset.sig !== sig){
    nums.dataset.sig = sig;
    nums.innerHTML = '';
    pageSeq(cur, total).forEach(function(v){
      if(v === '…'){
        var s = document.createElement('span');
        s.className = 'pg-gap'; s.textContent = '…';
        nums.appendChild(s); return;
      }
      var b = document.createElement('button');
      b.className = 'pg-num' + (v === cur ? ' active' : '');
      b.textContent = v;
      b.title = '第 ' + v + ' 页';
      b.onclick = function(){ if(v === cur) return; _tkPage = v; refreshTaskPanel(); };
      nums.appendChild(b);
    });
  } else {
    // 只更新高亮
    nums.querySelectorAll('.pg-num').forEach(function(b){
      b.classList.toggle('active', b.textContent === String(cur));
    });
  }

  var _pager = tkEl('tkPager');
  if(_pager) _pager.querySelectorAll('[data-pg]').forEach(function(b){
    var isPrev = (b.dataset.pg === 'prev');
    b.disabled = isPrev ? (cur <= 1) : (cur >= total);
    b.onclick = function(){
      if(isPrev){
        if(_tkPage > 1){ _tkPage--; refreshTaskPanel(); }
      } else {
        if(_tkPage < total){ _tkPage++; refreshTaskPanel(); }
      }
    };
  });

  // 页码输入框：只创建一次，之后只更新显示值
  if(info){
    var inp = tkEl('tkPgInput');
    if(!inp){
      info.innerHTML = '第 <input id="tkPgInput" class="tk-pg-input" type="number" min="1" max="' + total + '" value="' + cur + '"> 页  共 <span id="tkPgTotal">' + total + '</span> 页';
      inp = tkEl('tkPgInput');
      if(inp){
        inp.onblur = function(){
          var maxP = parseInt(inp.getAttribute('max') || '1', 10);
          var v = parseInt((inp.value || '1'), 10);
          if(isNaN(v) || v < 1) v = 1;
          if(v > maxP) v = maxP;
          var curNow = parseInt(inp.dataset.cur || '1', 10);
          if(v !== curNow){ _tkPage = v; refreshTaskPanel(); }
          else { inp.value = v; }
        };
        inp.onkeydown = function(ev){ if(ev.key === 'Enter'){ inp.blur(); } };
      }
    }
    // 焦点在这个输入框上时，绝不覆盖它的值
    var focused = (document.activeElement === inp);
    if(!focused){
      if(inp.value !== String(cur)) inp.value = cur;
    }
    inp.dataset.cur = String(cur);
    inp.setAttribute('max', String(total));
    var tot = tkEl('tkPgTotal');
    if(tot) tot.textContent = total;
  }
}

var _tkReqSeq = 0;          // 请求序号：只认最新一次请求的结果
var _tkForceSeq = 0;        // 用户手动操作（展开/切标签/翻页）专用，永不被轮询覆盖

function refreshTaskPanel(force){
  if(!force && Date.now() < _tkHold) return;
  var group = (_tkFilter === 'all' || _tkFilter === 'running' || _tkFilter === 'done' || _tkFilter === 'failed')
              ? _tkFilter : 'running';
  var _drv = (_tkTab === 'cross') ? 'all' : _tkDriveFilterGet();
  var url = 'api/task/progress?kind=' + encodeURIComponent(_tkTab)
          + '&group=' + encodeURIComponent(group)
          + '&page=' + _tkPage
          + '&page_size=' + TK_PAGE_SIZE
          + ((_drv && _drv !== 'all')
             ? '&drive=' + encodeURIComponent(_drv) : '');

  var _myseq, _myforce;
  if(force){
    // 用户操作：占一个独立序号，并把轮询序号推到它之后，
    // 保证这次响应一定被采纳（不会被 1 秒轮询的请求顶掉）。
    _myforce = ++_tkForceSeq;
    _myseq = ++_tkReqSeq;
  } else {
    _myforce = null;
    _myseq = ++_tkReqSeq;
  }
  var _hostAtReq = _tkHostId;
  fetch(url, {cache: 'no-store'})
    .then(function(r){
      if(!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    })
    .then(function(d){
      if(_hostAtReq !== _tkHostId) return;
      if(!d || !Array.isArray(d.tasks)) return;   // 错误 JSON 不能当空列表
      // 轮询请求：有更新的请求发出去了 → 丢弃，避免旧 group 覆盖新 group。
      // 用户操作请求：只在有更新的「用户操作」时才丢弃。
      if(_myforce !== null){
        if(_myforce !== _tkForceSeq) return;
      } else {
        if(_myseq !== _tkReqSeq) return;
        if(Date.now() < _tkHold) return;   // 控制操作期间丢弃旧轮询
      }
      var _wasNoSnap = !_tkSnap;
      _tkSnap = d;
      if(_wasNoSnap) tkRenderSettings();
      applySnapshot();

      var parts = d.stats || {};
      var cRun = parts.running || 0;
      var cDone = parts.done || 0;
      var cFail = parts.failed || 0;

      // 子标签只显示文字，不拼数量（数量放在右下角统计里）
      _tkQS('.tk-sub').forEach(function(x){
        var k = x.dataset.f;
        x.textContent = (k === 'all' ? '全部' : k === 'running' ? '进行中' : k === 'done' ? '已完成' : '失败');
        x.classList.toggle('active', x.dataset.f === _tkFilter);
      });

      var totalPages = d.pages || 1;
      if(_tkPage > totalPages) _tkPage = totalPages;
      if(_tkPage < 1) _tkPage = 1;

      // 客户端再按当前子标签过滤一次：服务器状态刚切换时立刻从当前标签移除，
      // 避免完成后还留在「进行中」，必须手动切标签才消失。
      var _list = (d.tasks || []).filter(function(t){
        var st = (t && t.status) || '';
        if(_tkFilter === 'all') return true;
        if(_tkFilter === 'done') return st === 'done';
        if(_tkFilter === 'failed') return st === 'failed';
        return st !== 'done' && st !== 'failed';
      });
      d.tasks = _list;
      _tkSnapList = _list;
      // 任务离开当前子标签（完成/失败/被删）→ 丢掉它的展开状态和树缓存，
      // 免得下次回到这个标签还用旧数据渲染
      (function(){
        var live = {};
        _list.forEach(function(t){ live[String(t.id)] = 1; });
        Object.keys(_tkAcc.tree || {}).forEach(function(id){
          if(live[id]) return;
          delete _tkAcc.tree[id];
          var p0 = 'T' + id;
          Object.keys(_tkAcc.open || {}).forEach(function(p){
            if(p === p0 || p.indexOf(p0 + '/') === 0) delete _tkAcc.open[p];
          });
        });
      })();
      var _host2 = tkEl('tkList');
      if(!_list.length){
        // 空列表：无条件直接写「暂无任务」，不走签名/增量分支。
        // 否则签名都是 '' 会落进 patch 分支（对空表什么都不做），
        // 切换时预置的「加载中…」就永远留在界面上。
        _tkLastSig = '';
        if(_host2) _host2.innerHTML = '<div class="tk-empty">暂无任务</div>';
      } else {
        var _sig = _tkSignature(_list);
        if(_sig === _tkLastSig){
          _tkPatchRows(_list);
        } else {
          _tkLastSig = _sig;
          renderTaskList(_list);
        }
      }
      renderPager(_tkPage, totalPages, _list.length, d.total || 0);

      if(tkEl('tkStats')){
        var word = _tkFilter === 'all' ? '全部'
                 : _tkFilter === 'done' ? '已完成'
                 : _tkFilter === 'failed' ? '失败' : '进行中';
        var n2 = _tkFilter === 'all' ? (parts.total || d.total || 0)
               : _tkFilter === 'done' ? cDone
               : _tkFilter === 'failed' ? cFail : cRun;
        tkEl('tkStats').innerHTML = word + ' ' + n2;
      }

      // 已展开的子树：轻量刷新各文件的速度/进度
      refreshOpenSubtrees();
      // 可见行颜色：走增量状态计数，快速更新
      refreshDirColors();
    })
    .catch(function(){});
}

/* 刷新所有已展开子树里各文件的速度/进度（轻量接口，不重拉整树） */
var _tkChildBusy = {};
var _tkColorBusy = {};
function refreshDirColors(){
  if(_tkTab !== 'download') return;   // 上传/跨盘树不走下载 colors
  var host = tkEl('tkList');
  if(!host) return;
  var byTask = {};
  host.querySelectorAll('.tk-row[data-dir="1"]:not([data-batch])').forEach(function(el){
    var rk = el.getAttribute('data-row') || '';
    var m = /^T(\d+)\/(.+)$/.exec(rk);
    if(!m) return;
    var tid = m[1];
    if(!byTask[tid]) byTask[tid] = [];
    if(byTask[tid].indexOf(m[2]) < 0) byTask[tid].push(m[2]);
  });
  var grp = (_tkFilter === 'all' || _tkFilter === 'done' || _tkFilter === 'failed') ? _tkFilter : 'running';
  Object.keys(byTask).forEach(function(tid){
    if(_tkColorBusy[tid]) return;
    _tkColorBusy[tid] = true;
    fetch('api/task/download/' + encodeURIComponent(tid)
          + '/colors?group=' + encodeURIComponent(grp)
          + '&rows=' + encodeURIComponent(JSON.stringify(byTask[tid])))
      .then(function(r){ return r.json(); })
      .then(function(d){
        _tkColorBusy[tid] = false;
        var items = (d && d.items) || {};
        var pfx = 'T' + tid + '/';
        host.querySelectorAll('.tk-row[data-row]').forEach(function(el){
          var rk = el.getAttribute('data-row') || '';
          if(rk.indexOf(pfx) !== 0) return;
          var rel = rk.slice(pfx.length);
          var st = items[rel];
          if(!st) return;
          el.setAttribute('data-status', st.status);
          el.setAttribute('data-bar-status', st.bar_status || '');
          var fill = el.querySelector('.tk-fill');
          if(fill){
            // 只更新颜色。进度条宽度/百分比统一由 refreshOpenSubtrees 的
            // children 接口写入：colors 走 folder_status 增量账本，比实时值滞后，
            // 两个接口交替写会让子文件夹行进度条来回抽动。
            fill.className = 'tk-fill ' + _tkBarClass(st, false, false);
          }
          _tkSyncToggleButton(el, st.status);
        });
      })
      .catch(function(){ _tkColorBusy[tid] = false; });
  });
}

function refreshOpenSubtrees(){
  var host = tkEl('tkList');
  if(!host) return;
  var isUp = (_tkTab === 'upload');
  var _kid = (_tkTab === 'cross') ? 'cross' : (isUp ? 'upload' : 'download');
  Object.keys(_tkAcc.open).forEach(function(path){
    var m = /^T(\d+)$/.exec(String(path));
    if(!m) return;
    var taskId = m[1];
    if(_tkChildBusy[taskId]) return;
    _tkChildBusy[taskId] = true;
    var grp = _tkDirGroup();
    var rels = _tkOpenRels(taskId);
    fetch('api/task/' + _kid + '/'
          + encodeURIComponent(taskId) + '/children?group='
          + encodeURIComponent(grp)
          + '&rels=' + encodeURIComponent(JSON.stringify(rels)))
      .then(function(r){
        if(!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function(d){
        _tkChildBusy[taskId] = false;
        var items = d && d.items;
        // 接口异常/结构不对时保留现有行，不能把整棵子树当成「已消失」删掉
        if(!items || typeof items !== 'object') return;
        applyChildState(taskId, items);
      })
      .catch(function(){ _tkChildBusy[taskId] = false; });
  });
}

/* 把子文件状态写回已渲染的树内行（data-row = "T<id>/<rel>"） */
/* 轮询/局部刷新时同步树内行的暂停/开始按钮 */
function _tkSyncToggleButton(el, status){
  el.setAttribute('data-status', status || '');
  var btn = el.querySelector('button[data-act="pause"],button[data-act="resume"],'
                           + 'button[data-act="folder_pause"],button[data-act="folder_resume"]');
  if(!btn) return;
  var shouldPause = (status === 'running' || status === 'queueing'
                     || status === 'pending' || status === 'retrying'
                     || status === 'hashing');
  var act = btn.getAttribute('data-act') || '';
  var isFolder = act.indexOf('folder_') === 0;
  var want = shouldPause ? (isFolder ? 'folder_pause' : 'pause')
                         : (isFolder ? 'folder_resume' : 'resume');
  if(act !== want && (status === 'paused' || shouldPause)){
    btn.setAttribute('data-act', want);
    btn.textContent = shouldPause ? '暂停' : '开始';
  }
}

/* 把轮询到的最新子树状态写回树缓存，避免下次整表重建时用旧进度 */
function _tkCacheChild(taskId, rel, st){
  var root = _tkAcc.tree && _tkAcc.tree[taskId];
  if(!root || !root.children) return;
  var node = root;
  var segs = String(rel || '').split('/').filter(Boolean);
  for(var i = 0; i < segs.length; i++){
    if(!node.children) return;
    node = node.children[segs[i]];
    if(!node) return;
  }
  node.status = st.status || node.status;
  if(st.progress !== undefined) node.progress = st.progress;
  if(st.hash_progress !== undefined) node.hash_progress = st.hash_progress;
  if(st.hash_speed !== undefined) node.hash_speed = st.hash_speed;
  if(st.hash_file_speed !== undefined) node.hash_file_speed = st.hash_file_speed;
  if(st.hash_status !== undefined) node.hash_status = st.hash_status;
  if(st.hash_state !== undefined) node.hash_state = st.hash_state;
  if(st.bar_progress !== undefined) node.bar_progress = st.bar_progress;
  if(st.duration_sec !== undefined) node.duration_sec = st.duration_sec;
  if(st.stage !== undefined) node.stage = st.stage;
  if(st.size_done !== undefined) node.size_done = st.size_done;
  if(st.size_total !== undefined) node.size_total = st.size_total;
  if(st.size_mode !== undefined) node.size_mode = st.size_mode;
  if(st.size_hidden !== undefined) node.size_hidden = st.size_hidden;
  if(st.speed !== undefined) node.speed = st.speed;
  if(st.size !== undefined) node.size = st.size;
  if(st.has_active !== undefined) node.has_active = !!st.has_active;
  if(st.has_stopped !== undefined) node.has_stopped = !!st.has_stopped;
  // 跨盘树行要用到的字段也要写回，否则整表重建时目录的「成功 X / 共 Y」是旧值
  if(st.files_total !== undefined) node.files_total = st.files_total;
  if(st.files_done !== undefined) node.files_done = st.files_done;
  if(st.files_skipped !== undefined) node.files_skipped = st.files_skipped;
  if(st.counts !== undefined) node.counts = st.counts;
  if(st.mode !== undefined) node.mode = st.mode;
  if(st.error !== undefined) node.error = st.error;
  if(st.empty !== undefined) node.empty = !!st.empty;
  if(st.bar_status !== undefined) node.bar_status = st.bar_status;
}

/* 子项已不在当前子标签 → 从树缓存里删掉，避免下次重建又冒出来 */
function _tkCacheDrop(taskId, rel){
  var root = _tkAcc.tree && _tkAcc.tree[taskId];
  if(!root || !root.children) return;
  var segs = String(rel || '').split('/').filter(Boolean);
  if(!segs.length) return;
  var node = root;
  for(var i = 0; i < segs.length - 1; i++){
    if(!node.children) return;
    node = node.children[segs[i]];
    if(!node) return;
  }
  if(node.children) delete node.children[segs[segs.length - 1]];
  // 父目录标为未加载：收起再展开时重新向服务端要一份，避免用少了行的旧缓存
  node.loaded = false;
}

/* 子项是否已不属于当前子标签（目录行由后端按子孙过滤，返回就保留） */
function _tkRowOutOfGroup(st, isDir){
  if(_tkFilter === 'all' || isDir) return false;
  var s0 = (st && st.status) || 'pending';
  if(_tkFilter === 'running') return (s0 === 'done' || s0 === 'failed' || s0 === 'skipped');
  if(_tkFilter === 'done') return !(s0 === 'done' || s0 === 'skipped');
  if(_tkFilter === 'failed') return s0 !== 'failed';
  return false;
}

function applyChildState(taskId, items){
  var host = tkEl('tkList');
  if(!host) return;
  var pfx = 'T' + taskId + '/';
  host.querySelectorAll('.tk-row[data-row]').forEach(function(el){
    var rk = el.getAttribute('data-row') || '';
    if(rk.indexOf(pfx) !== 0) return;
    var rel = rk.slice(pfx.length);
    var st = items[rel];
    if(st && st.is_dir === undefined){
      st.is_dir = (el.getAttribute('data-dir') === '1');
    }
    if(!st){
      // 空目录占位行不是后端真实子项，轻量轮询时不要把它当成已消失的子项删掉。
      // 只有明确知道父目录已不空时才移除，避免展开空文件夹后占位行秒消失。
      if(el.getAttribute('data-emptyhint') === '1'){
        var _pr = (rel === '__empty__') ? '' : rel.replace(/\/__empty__$/, '');
        if(_pr === '') return;
        var _pst = items[_pr];
        if(_pst && _pst.empty !== false) return;
      }
      // 当前子标签下已不属于可见范围（完成/失败/被过滤）→ 立即移除
      if(_tkTab === 'upload') _tkCacheDrop(taskId, rel);
      if(el.parentNode) el.parentNode.removeChild(el);
      return;
    }
    _tkCacheChild(taskId, rel, st);

    // 已不属于当前子标签 → 立刻从树里消失，并同步清缓存
    if(_tkRowOutOfGroup(st, el.getAttribute('data-dir') === '1')){
      _tkCacheDrop(taskId, rel);
      if(el.parentNode) el.parentNode.removeChild(el);
      return;
    }
    tkApplyRowState(el, st);
  });
}

function driveLabel(d){
  if(d === 'quark') return '夸克';
  if(d === 'pan123') return '123';
  if(d === '115') return '115';
  if(d === 'guangya') return '光鸭';
  if(d === 'cloud189') return '天翼';
  if(d === 'baidu') return '百度';
  if(d === 'alipan') return '阿里';
  return d || '—';
}

function tkDriveAccountLabel(d){
  var a = (typeof DRIVE_ACCOUNTS_MAP !== 'undefined') ? DRIVE_ACCOUNTS_MAP[d] : null;
  var t = (typeof driveTypeOf === 'function') ? driveTypeOf(d) : d;
  var short = driveLabel(t);
  var acc = a ? (a.name || '') : '';
  return acc ? (short + '：' + acc) : short;
}

function driveIconHtml(d){
  var dt = (typeof driveTypeOf === 'function') ? driveTypeOf(d) : d;
  var u = (typeof driveIconUrl === 'function') ? driveIconUrl(dt) : '';
  return u ? '<img class="tk-drive-ico" src="' + u + '" alt="">' : '';
}

/* ---------- 任务列表：整行进度条 + 文件夹树展开 ---------- */
/* ============================================================
   手风琴：单一状态表
   open: { path: true }      已展开的节点路径
   tree: { taskId: root }    已拉取的目录树数据

   路径规则（这是关键）：
     任务行（文件夹任务）  path = "T" + taskId
     树内目录              path = "T" + taskId + "/" + rel
   父组 = 路径去掉最后一段 → 同一父组内只允许展开一个。

   例：
     师兄啊师兄        path = "T428078"          parent = ""
     S 师兄            path = "T428078/S 师兄"   parent = "T428078"
     S 师兄/第1季      path = "T428078/S 师兄/第1季"  parent = "T428078/S 师兄"
   ============================================================ */
var _tkAcc = { open: {}, tree: {} };
var _tkLastSig = '';
var _tkSnapList = [];
var _tkAccBusy = false;      // 防重入：一次用户操作只处理一次
var _tkHold = 0;             // 控制操作期间暂停轮询，避免旧状态覆盖乐观更新
var _tkCtlBusy = 0;

function _tkBeginCtl(){
  _tkCtlBusy++;
  _tkHold = Date.now() + 5000;
}
function _tkEndCtl(){
  _tkCtlBusy = Math.max(0, _tkCtlBusy - 1);
  if(!_tkCtlBusy) _tkHold = 0;
}

/* 任务行路径 */
function _tkPathOfTask(taskId){
  return 'T' + String(taskId);
}

/* 树内节点路径（rel 是相对任务根目录的路径） */
function _tkPathOfRel(taskId, rel){
  var base = 'T' + String(taskId);
  return rel ? (base + '/' + rel) : base;
}

/* 父组：去掉最后一段 */
function _tkParentOf(path){
  var k = String(path);
  var cut = k.lastIndexOf('/');
  return cut >= 0 ? k.slice(0, cut) : '';
}

/* 删除某路径及其所有子孙的展开标记 */
function _tkDropSubtree(path){
  path = String(path);
  delete _tkAcc.open[path];
  var pfx = path + '/';
  Object.keys(_tkAcc.open).forEach(function(k){
    if(k.indexOf(pfx) === 0) delete _tkAcc.open[k];
  });
}

/* 展开：折叠同父组的其它节点（含其子孙）
   返回被折叠掉的 path 列表，调用方据此清理对应的 DOM 子树。 */
function _tkOpenPath(path){
  path = String(path);
  var parent = _tkParentOf(path);
  var folded = [];
  Object.keys(_tkAcc.open).forEach(function(k){
    if(k === path) return;
    if(_tkParentOf(k) === parent){
      folded.push(k);
      _tkDropSubtree(k);
    }
  });
  _tkAcc.open[path] = true;
  return folded;
}

/* 把被折叠的 path 对应的任务子树从 DOM 里摘掉（增量模式下必须手动做） */
function _tkFoldDom(folded){
  if(!folded || !folded.length) return;
  var host = tkEl('tkList');
  if(!host) return;
  folded.forEach(function(path){
    var pfx = String(path) + '/';
    var kill = [];
    host.querySelectorAll('.tk-row[data-row]').forEach(function(el){
      var rk = el.getAttribute('data-row') || '';
      if(rk.indexOf(pfx) === 0) kill.push(el);
    });
    kill.forEach(function(el){
      if(el.parentNode) el.parentNode.removeChild(el);
    });
  });
}

/* 收起：删自己 + 子孙 */
function _tkClosePath(path){
  _tkDropSubtree(String(path));
}

/* 是否已展开 */
function _tkIsOpen(path){
  return !!_tkAcc.open[String(path)];
}

/* 清空全部状态 */
function _tkAccReset(){
  _tkAcc = { open: {}, tree: {} };
  _tkLastSig = '';
  _tkAccBusy = false;
}

/* 状态列：上传任务只显示状态文案（校验中/队列中/上传中/秒传中等），速度放在 .tk-hash 列 */
function tkSpdText(t){
  var st = (t && t.status) || 'pending';
  var raw = t ? t.speed : null;
  var known = (raw !== null && raw !== undefined);
  var sp = Number(raw || 0);
  if(st === 'hashing') return '校验中';
  if(_tkTab === 'upload'){
    if(t && t.stage === 'instant') return '秒传中';
    if(st === 'running') return '上传中';
    return statusLabel(st);
  }
  if(_tkTab === 'upload' && st === 'running' && !known) return '上传中...';
  if(sp > 0 || st === 'running'){
    return (sp / 1024 / 1024).toFixed(2) + ' MB/s';
  }
  return statusLabel(st);
}

function tkFmtBytes(n){
  n = Number(n || 0);
  if(!isFinite(n) || n <= 0) return '0B';
  if(n < 1024) return Math.round(n) + 'B';
  var units = ['KB','MB','GB','TB','PB'];
  var i = -1;
  do { n /= 1024; i++; } while(n >= 1024 && i < units.length - 1);
  return n.toFixed(2) + units[i];
}

function tkSizeText(t){
  if(!t || t.size_hidden) return '';
  var mode = t.size_mode || 'total';
  var d = Number(t.size_done || 0);
  var tot = Number(t.size_total || 0);
  // 上传任务已完成页：仅未完全完成（已完成大小 < 总大小）显示「已完成/总量」，
  // 完全完成（如 3GB/3GB）只显示总量
  if(_tkTab === 'upload' && _tkFilter === 'done'){
    if(tot > 0 && d < tot) return tkFmtBytes(d) + '/' + tkFmtBytes(tot);
    return tkFmtBytes(tot || d);
  }
  if(mode === 'fraction') return tkFmtBytes(d) + '/' + tkFmtBytes(tot);
  return tkFmtBytes(tot);
}

function tkIsDirHash(t){
  return !!(_tkTab === 'upload' && t && t.is_dir && t.hash_state);
}

function tkIsFileHash(t){
  return !!(_tkTab === 'upload' && t && !t.is_dir && (t.status || '') === 'hashing');
}

function tkIsHashDisplay(t){
  return !!(_tkTab === 'upload' && t && !t.is_dir
            && ((t.status || '') === 'hashing'
                || ((t.status || '') === 'paused' && t.hash_status === 'paused')));
}

function tkHashMark(t){
  if(_tkTab !== 'upload' || (_tkFilter !== 'running' && _tkFilter !== 'all')) return '';
  return (tkIsDirHash(t) || tkIsFileHash(t)) ? '校验中' : '';
}

function tkHashSpdText(t){
  var sp = Number((t && t.hash_speed) || 0);
  return (sp / 1024 / 1024).toFixed(2) + ' MB/s';
}

/* 速度统一放在“.tk-hash”列：校验中显示“校验速度 X MB/s”，上传中显示“上传速度 X MB/s”，秒传中不显示 */
function tkHashCellParts(t, isDirHash, isFileHash){
  if(!t) return null;
  var fmt = function(v){
    return (Number(v || 0) / 1024 / 1024).toFixed(2) + ' MB/s';
  };
  if(t.is_dir){
    var hfs = (t.hash_file_speed !== null && t.hash_file_speed !== undefined)
              ? Number(t.hash_file_speed) : null;
    if(isDirHash) return (hfs === null) ? null : {label: '校验速度', val: fmt(hfs)};
    if((t.status || '') === 'running' && t.stage !== 'instant'){
      var sp = Number(t.speed || 0);
      if(sp > 0) return {label: '上传速度', val: fmt(sp)};
      if(hfs !== null) return {label: '校验速度', val: fmt(hfs)};
    }
    return null;
  }
  if(isFileHash) return {label: '校验速度', val: tkHashSpdText(t)};
  if((t.status || '') === 'running' && t.stage !== 'instant'){
    var sp2 = Number(t.speed || 0);
    if(sp2 > 0) return {label: '上传速度', val: fmt(sp2)};
  }
  return null;
}

/* 固定“标签 + 数值”两段布局，数值段定宽右对齐，避免三位数速度把文案左右顶动 */
function tkHashCellHtml(t, isDirHash, isFileHash){
  var p = tkHashCellParts(t, isDirHash, isFileHash);
  if(!p) return '';
  return '<span class="tk-hash-lbl">' + esc(p.label) + '</span>'
       + '<span class="tk-hash-val">' + esc(p.val) + '</span>';
}

function tkRowPct(t){
  if(tkIsDirHash(t)) return Math.min(100, Math.max(0, Number((t && t.hash_progress) || 0)));
  if(tkIsHashDisplay(t)) return Math.min(100, Math.max(0, Number((t && t.hash_progress) || 0)));
  return Math.min(100, Math.max(0, Number((t && t.progress) || 0)));
}

/* 进度条宽度百分比：仅上传已完成页的文件夹按文件数量比例（bar_progress），
   其他页面/行仍按原进度逻辑 */
function tkRowBarPct(t){
  if(tkIsDirHash(t) || tkIsHashDisplay(t)) return tkRowPct(t);
  if(_tkTab === 'upload' && _tkFilter === 'done' && t && t.is_dir
     && t.bar_progress !== null && t.bar_progress !== undefined){
    return Math.min(100, Math.max(0, Number(t.bar_progress)));
  }
  return tkRowPct(t);
}

function tkRowSpdText(t){
  if(tkIsDirHash(t)) return '';
  if(tkIsFileHash(t)) return tkHashSpdText(t);
  return tkSpdText(t);
}

function crossRowStatus(t){
  var st = (t && t.status) || 'pending';
  // 跨盘「已完成」分类：只有全部文件都完成（含跳过）才标记「完成」，部分完成的目录/任务状态留空
  if(_tkTab === 'cross' && _tkFilter === 'done'){
    var total = Number((t && t.files_total) || 0);
    var done = Number((t && t.files_done) || 0) + Number((t && t.files_skipped) || 0);
    var full = total > 0 ? done >= total : (st === 'done');
    return full ? '完成' : '';
  }
  if(st === 'done'){
    var _in = Number(t.instant_count || 0);
    var _re = Number(t.relay_count || 0);
    if(_in || _re){
      var parts = [];
      if(_in) parts.push('秒传 ' + _in);
      if(_re) parts.push('中转 ' + _re);
      return parts.join(' / ');
    }
    if(t.mode === 'instant') return '秒传';
    if(t.mode === 'relay') return '中转完成';
    if(t.mode === 'dir') return '';
    return '完成';
  }
  if(st === 'scanning') return '校验中';
  if(st === 'skipped') return '已跳过';
  if(st === 'pending') return '队列中';
  if(st === 'paused') return '暂停中';
  if(st === 'running'){
    var mode = (t && t.mode) || '';
    if(mode === 'instant') return '秒传中';
    if(mode === 'relay') return '上传中';
    if(mode === 'downloading') return '下载中';
    return '校验中';
  }
  if(st === 'failed') return '失败';
  return '';
}

function crossRowSpeedText(t){
  if(!t || (t.status || 'pending') !== 'running') return '';
  var mode = (t && t.mode) || '';
  if(mode === 'instant' || mode === 'checking') return '';
  var sp = Number(t.speed || 0);
  if(!(sp > 0)) return '';
  return (sp / 1024 / 1024).toFixed(2) + ' MB/s';
}

function tkApplyRowState(el, t){
  if(!el || !t) return;
  var st = t.status || 'pending';
  var isDirHash = tkIsDirHash(t);
  var isHashDisp = tkIsHashDisplay(t);
  var isFileHash = tkIsFileHash(t);
  var pct = tkRowPct(t);
  var barPct = tkRowBarPct(t) || 0;
  // 同一状态下进度只进不退（进度归 0 视为重新开始，允许复位）
  var prevSt = el.getAttribute('data-status') || '';
  var prevMode = el.getAttribute('data-mode') || '';
  var curMode = (t && t.mode) || '';
  var prevBar = el.getAttribute('data-bar-pct');
  if(prevSt === st && prevMode === curMode
     && prevBar !== null && prevBar !== '' && !isHashDisp){
    var _pb = Number(prevBar);
    if(isFinite(_pb) && barPct < _pb && barPct > 0) barPct = _pb;
  }
  el.setAttribute('data-bar-pct', String(barPct));
  var fill = el.querySelector('.tk-fill');
  if(fill){
    fill.style.width = fmtPct(barPct);
    fill.className = 'tk-fill ' + _tkBarClass(t, isDirHash, isHashDisp);
  }
  var pctEl = el.querySelector('.tk-pct');
  if(pctEl) pctEl.textContent = (pct === null || pct === undefined) ? '' : fmtPct(pct);
  var isHashCellRow = (_tkTab === 'upload')
      && (_tkFilter === 'running' || _tkFilter === 'all')
      && (isDirHash || isFileHash);
  var spdEl = el.querySelector('.tk-spd');
  if(spdEl){
    if(_tkTab === 'cross') spdEl.textContent = crossRowStatus(t);
    else if(_tkTab === 'upload') spdEl.textContent = tkSpdText(t);
    else if(isHashCellRow) spdEl.textContent = '校验中';
    else spdEl.textContent = tkRowSpdText(t);
    spdEl.style.color = (isHashCellRow || (_tkTab === 'upload' && st === 'hashing'))
      ? '#999' : '';
  }
  var xspdEl = el.querySelector('.tk-xspd');
  if(xspdEl) xspdEl.textContent = (_tkTab === 'cross') ? crossRowSpeedText(t) : '';
  var sizeEl = el.querySelector('.tk-size');
  if(sizeEl) sizeEl.textContent = tkSizeText(t);
  var durEl = el.querySelector('.tk-dur');
  if(durEl) durEl.textContent = tkDurText(t);
  var hashEl = el.querySelector('.tk-hash');
  if(hashEl){
    hashEl.innerHTML = (_tkTab === 'upload')
      ? tkHashCellHtml(t, isDirHash, isFileHash) : '';
  }
  el.setAttribute('data-status', st);
  el.setAttribute('data-mode', curMode);
  el.setAttribute('data-bar-status', t.bar_status || '');
  _tkSyncToggleButton(el, st);
}

/* 任务耗时：HH:MM:SS（超过 24 小时小时数继续累加） */
function tkFmtDur(sec){
  var n = Math.max(0, Math.floor(Number(sec || 0)));
  var p = function(x){ return (x < 10 ? '0' : '') + x; };
  var days = Math.floor(n / 86400);
  var h = Math.floor((n % 86400) / 3600);
  var m = Math.floor((n % 3600) / 60);
  var s = n % 60;
  var hms = p(h) + ':' + p(m) + ':' + p(s);
  return days > 0 ? (days + 'd ' + hms) : hms;
}

function tkDurText(t){
  var sec = Number((t && t.duration_sec) || 0);
  if(!isFinite(sec) || sec < 1) return '';
  return '任务耗时：' + tkFmtDur(sec);
}

function tkFinishedText(ts){
  var n = Number(ts || 0);
  if(!n) return '';
  var d = new Date(n * 1000);
  if(isNaN(d.getTime())) return '';
  var hh = String(d.getHours());
  if(hh.length < 2) hh = '0' + hh;
  var mm = String(d.getMinutes());
  if(mm.length < 2) mm = '0' + mm;
  return d.getFullYear() + '年' + (d.getMonth() + 1) + '月' + d.getDate()
       + '日' + hh + ' : ' + mm;
}

function _tkIsHashRow(t){
  return !!(t && !t.is_dir && (t.status || '') === 'hashing');
}

function _tkDisplayPct(t){
  if(_tkIsHashRow(t)) return Number((t && t.hash_progress) || 0);
  return Number((t && t.progress) || 0);
}

function taskRowHtml(t, depth){
  depth = depth || 0;
  var isDirRow = !!t.is_dir;
  var isUp = (_tkTab === 'upload');
  var isCross = (_tkTab === 'cross');
  var isDirHash = tkIsDirHash(t);
  var isHashDisp = tkIsHashDisplay(t);
  var isFileHash = tkIsFileHash(t);
  var _pct = tkRowPct(t);
  var pct = (_pct === null || _pct === undefined) ? 0 : _pct;
  var st = t.status || 'pending';
  // 文件夹普通进度：条宽按文件数量比例，百分比数字仍按原字节进度
  var _barPct = tkRowBarPct(t);
  var barPct = (_barPct === null || _barPct === undefined) ? 0 : _barPct;
  // 进度条颜色跟随「当前子标签」：已完成统一绿、失败统一粉
  // 哈希银灰只给具体文件行
  var fillCls = _tkBarClass(t, isDirHash, isHashDisp);
  // 文件夹任务（is_dir=1）一律可展开
  var expandable = isDirRow && !!t.task_id;
  var arrow = '';
  var indent = depth * 16;

  var isHashCellRow = isUp && (_tkFilter === 'running' || _tkFilter === 'all')
                      && (isDirHash || isFileHash);
  var spd;
  if(isCross && !isDirHash && !isFileHash) spd = crossRowStatus(t);
  else if(isUp) spd = tkSpdText(t);
  else if(isHashCellRow) spd = '校验中';
  else spd = isDirHash ? '' : (isFileHash ? tkHashSpdText(t) : tkSpdText(t));
  var crossSpeedText = isCross ? crossRowSpeedText(t) : '';
  var pctText = (_pct === null || _pct === undefined) ? '' : fmtPct(pct);
  var sizeText = tkSizeText(t);
  var hashCellHtml = isUp ? tkHashCellHtml(t, isDirHash, isFileHash) : '';
  var finText = ((_tkFilter === 'done' || _tkFilter === 'failed') && t.finished_at)
                 ? tkFinishedText(t.finished_at) : '';
  var durText = isUp ? tkDurText(t) : '';
  var driveRaw = t.drive || '';
  var _driveLabel = t.drive ? tkDriveAccountLabel(t.drive) : '';
  var driveHtml = t.drive
    ? ('<span class="tk-drive-cell" title="' + esc(_driveLabel) + '">'
       + driveIconHtml(t.drive)
       + '<span class="tk-drive-txt">' + esc(_driveLabel) + '</span></span>')
    : '';
  var crossPairHtml = '';
  if(isCross){
    var _pill = function(drv){
      if(!drv) return '';
      var label = tkDriveAccountLabel(drv);
      return '<span class="tk-cross-drive" title="' + esc(label) + '">'
        + driveIconHtml(drv)
        + '<span class="tk-cross-drive-txt">' + esc(label) + '</span></span>';
    };
    var _srcLabel = t.source_drive ? tkDriveAccountLabel(t.source_drive) : '';
    var _dstLabel = t.target_drive ? tkDriveAccountLabel(t.target_drive) : '';
    crossPairHtml = '<span class="tk-cross-pair" title="'
      + esc(_srcLabel + ' → ' + _dstLabel) + '">'
      + _pill(t.source_drive)
      + '<span class="tk-cross-arrow">→</span>'
      + _pill(t.target_drive) + '</span>';
  }
  // 两个按钮：左边「暂停/开始」互斥，右边「删除」
  // 单文件用真实任务 id；文件夹按「子树是否有活动任务」决定开始/暂停
  // 空目录展开后的「空文件夹」占位行：不显示任何按钮
  var actId = t.emptyHint ? null : (t.real_task_id || t.id);
  var actions = '';
  // 父任务有扫描失败目录时显示补扫按钮；没有失败就不出现
  if(_tkTab !== 'upload' && isDirRow && !t.folderRel
     && (_tkFilter === 'all' || _tkFilter === 'running')
     && Number(t.scan_failed_count || 0) > 0){
    var _sfc = Number(t.scan_failed_count) || 0;
    var _src = Number(t.scan_retry_count) || 0;
    actions += '<button class="tk-btn" data-act="rescan" data-id="' + esc(String(t.id)) + '"'
             + ' data-count="' + _sfc + '" data-used="' + _src + '"'
             + ' style="color:#d48806" title="补扫失败目录">补扫</button>';
  }
  if(t.is_dir && t.folderRoot){
    // 全部页：补扫（上方已加）、进行中可暂停/已暂停可开始、删除
    if(_tkFilter === 'all'){
      if(_tkTab !== 'cross' && t.has_active){
        actions += btnHtmlRel('folder_pause', t.folderRoot, '暂停', '', t.folderRel || '');
      } else if(_tkTab !== 'cross' && t.has_stopped && st === 'paused'){
        actions += btnHtmlRel('folder_resume', t.folderRoot, '开始', '', t.folderRel || '');
      } else if(_tkTab !== 'cross' && st === 'failed'){
        var _onlyScanFailAll = Number(t.scan_failed_count || 0) > 0
                               && Number(t.files_total || 0) <= 0;
        if(!_onlyScanFailAll){
          actions += btnHtmlRel('folder_retry', t.folderRoot, '重试', '', t.folderRel || '');
        }
      }
    // 已完成页：文件夹/子文件夹只给「重新下载」+「删除」
    } else if(_tkFilter === 'done'){
      if(_tkTab !== 'upload' && _tkTab !== 'cross'){
        actions += btnHtmlRel('folder_redownload', t.folderRoot, '重新下载', '', t.folderRel || '');
      }
    } else if(t.has_active){
      // 文件夹行：只要子树里有 running/queueing/pending/retrying 就显示「暂停」
      actions += btnHtmlRel('folder_pause', t.folderRoot, '暂停', '', t.folderRel || '');
    } else if(t.has_stopped){
      if(_tkFilter === 'failed'){
        // 只有扫描失败目录、没有子文件的父任务，用「补扫」而不是普通重试
        var _onlyScanFail = Number(t.scan_failed_count || 0) > 0
                            && Number(t.files_total || 0) <= 0;
        if(!_onlyScanFail){
          actions += btnHtmlRel('folder_retry', t.folderRoot, '重试', '', t.folderRel || '');
        }
      } else {
        actions += btnHtmlRel('folder_resume', t.folderRoot, '开始', '', t.folderRel || '');
      }
    }
    // 删除：顶层走单任务删除，子文件夹删除自己的子树
    if(!t.folderRel && /^\d+$/.test(String(t.folderRoot))){
      actions += btnHtml('del', t.folderRoot, '删除', '#ff4d4f');
    } else if(t.folderRel){
      actions += btnHtmlRel('folder_delete', t.folderRoot, '删除', '#ff4d4f', t.folderRel);
    }
  } else if(actId){
    if(_tkFilter === 'all'){
      // 全部页文件行：进行中/暂停中保留暂停/开始按钮，其余只保留删除
      var _allPaused = (st === 'paused');
      var _allCanToggle = (st === 'running' || st === 'queueing' || st === 'pending'
                           || st === 'paused' || st === 'retrying'
                           || st === 'hashing');
      if(_allCanToggle){
        var _allLabel = _allPaused ? '开始' : '暂停';
        var _allAct = (_allLabel === '开始') ? 'resume' : 'pause';
        actions += btnHtml(_allAct, actId, _allLabel);
      } else if(st === 'failed'){
        actions += btnHtml('retry', actId, '重试');
      }
    } else if(_tkFilter === 'done'){
      // 已完成页：下载给「重新下载」；上传的删除统一在下面追加，避免出现两个删除
      if(st === 'done' && _tkTab !== 'upload' && _tkTab !== 'cross'){
        actions += btnHtml('redownload', actId, '重新下载');
      }
    } else if(st === 'failed'){
      // 失败任务：只给「重试」和「删除」
      actions += btnHtml('retry', actId, '重试');
    } else {
      var isPausedLike = (st === 'paused');
      var canToggle = (st === 'running' || st === 'queueing' || st === 'pending'
                       || st === 'paused' || st === 'retrying'
                       || st === 'hashing');
      if(canToggle){
        // 运行/排队/哈希/重试中 -> 暂停；已暂停 -> 开始
        var label = isPausedLike ? '开始' : '暂停';
        var actName = (label === '开始') ? 'resume' : 'pause';
        actions += btnHtml(actName, actId, label);
      }
    }
    actions += btnHtml('del', actId, '删除', '#ff4d4f');
  }

  if(isCross && depth > 0){
    // 跨盘树内行：按当前子标签给操作，口径对齐上传/下载
    //   全部/已完成：只给删除
    //   失败      ：重试 + 删除
    //   进行中    ：暂停/开始 + 删除
    actions = '';
    var _crossRoot = t.folderRoot;
    var _crossRel = t.folderRel || '';
    var _isOpt = (_tkFilter === 'running');
    var _isFailTab = (_tkFilter === 'failed');
    if(isDirRow){
      if(_isOpt){
        if(st === 'paused' || st === 'done'){
          actions += btnHtmlRel('cross_folder_resume', _crossRoot, '开始');
        } else {
          actions += btnHtmlRel('cross_folder_pause', _crossRoot, '暂停');
        }
      } else if(_isFailTab || (_tkFilter === 'all' && st === 'failed')){
        actions += btnHtmlRel('cross_folder_retry', _crossRoot, '重试');
      }
      actions += btnHtmlRel('cross_folder_delete', _crossRoot, '删除', '#ff4d4f');
    } else if(t.real_task_id){
      if(_isOpt){
        if(st === 'failed'){
          actions += btnHtml('cross_file_retry', t.real_task_id, '重试');
        } else if(st === 'paused'){
          actions += btnHtml('cross_file_resume', t.real_task_id, '开始');
        } else if(st !== 'done' && st !== 'skipped'){
          actions += btnHtml('cross_file_pause', t.real_task_id, '暂停');
        }
      } else if((_isFailTab || _tkFilter === 'all') && st === 'failed'){
        actions += btnHtml('cross_file_retry', t.real_task_id, '重试');
      }
      actions += btnHtml('cross_file_delete', t.real_task_id, '删除', '#ff4d4f');
    }
  }
  return '<div class="tk-row" data-row="' + esc(String(t.rowKey || t.id)) + '"'
       + ' data-depth="' + depth + '"' + (isDirRow ? ' data-dir="1"' : '')
       + ' data-status="' + esc(String(st)) + '"'
       + ' data-mode="' + esc(t.mode || '') + '"'
       + ' data-bar-status="' + esc(t.bar_status || '') + '"'
       + (t.task_id ? ' data-batch="' + esc(String(t.task_id)) + '"' : '')
       + (driveRaw ? ' data-drive="' + esc(driveRaw) + '"' : '')
       + (isCross ? ' data-cross="1"' : '')
       + (t.emptyHint ? ' data-emptyhint="1"' : '')
       + '>'
       + '<i class="tk-fill ' + fillCls + '" style="width:' + fmtPct(barPct) + '"></i>'
       + '<div class="tk-content" style="--indent:' + indent + 'px">'
       +   '<span class="tk-arrow">' + arrow + '</span>'
       +   (!t.emptyHint && !isCross ? '<span class="tk-drive">' + driveHtml + '</span>' : '')
       +   (t.emptyHint
            ? '<span class="tk-name tk-empty-dir">' + esc(t.file_name || '') + '</span>'
            : '<span class="tk-name">' + esc(t.file_name || '') + '</span>')
       +   (isCross && !t.emptyHint ? crossPairHtml : '')
       +   (isCross && !t.emptyHint
            ? '<span class="tk-cross-count">'
              + (isDirRow && Number(t.files_total || 0) > 0
                 ? ('成功 ' + Number(t.files_done || 0)
                    + ' / 共 ' + Number(t.files_total || 0))
                 : '')
              + '</span>' : '')
       +   (finText ? '<span class="tk-fin">' + esc(finText) + '</span>' : '')
       +   (isUp ? '<span class="tk-dur">' + esc(durText) + '</span>' : '')
       +   (!t.emptyHint ? '<span class="tk-size">' + esc(sizeText) + '</span>' : '')
       +   (isCross && !t.emptyHint
            ? '<span class="tk-xspd">' + esc(crossSpeedText) + '</span>' : '')
       +   (isUp && (_tkFilter === 'running' || _tkFilter === 'all') && !t.emptyHint
            ? '<span class="tk-hash">' + hashCellHtml + '</span>' : '')
       +   '<span class="tk-pct">' + pctText + '</span>'
       +   '<span class="tk-spd"' + (isHashCellRow ? ' style="color:#999"' : '') + '>' + spd + '</span>'
       +   '<span class="tk-act">' + actions + '</span>'
       + '</div>'
       + (t.error ? '<div class="tk-err">' + esc(zhText(t.error)) + '</div>' : '')
       + '</div>';
}

function btnHtml(act, id, label, color){
  return '<button class="tk-btn" data-act="' + act + '" data-id="' + esc(String(id)) + '"'
       + (color ? ' data-color="' + color + '" style="color:' + color + '"' : '')
       + '>' + label + '</button>';
}

function btnHtmlRel(act, id, label, color, rel){
  return '<button class="tk-btn" data-act="' + act + '" data-id="' + esc(String(id)) + '"'
       + ' data-rel="' + esc(String(rel || '')) + '"'
       + (color ? ' data-color="' + color + '" style="color:' + color + '"' : '')
       + '>' + label + '</button>';
}

function treeToRows(node, depth, taskId, prefix, acc){
  var keys = Object.keys(node.children || {});
  keys.forEach(function(name){
    var ch = node.children[name];
    var rel = prefix ? (prefix + '/' + name) : name;
    var rowKey = _tkPathOfRel(taskId, rel);   // 逻辑路径 "T<id>/<rel>"
    var isD = !!ch.is_dir;
    // 「进行中」页不渲染已完成的子项（它应在「已完成」里）
    if((ch.status === 'done' || ch.status === 'skipped') && !isD
       && _tkFilter !== 'done' && _tkFilter !== 'all'){
      return;
    }
    acc.push({
      rowKey: rowKey,
      task_id: taskId,
      // 树内文件行的真实任务 id（后端已带上），按钮靠它定位
      real_task_id: ch.real_task_id || ch.file_id || ch.task_id || null,
      finished_at: ch.finished_at || null,
      file_name: name,
      is_dir: isD,
      status: ch.status,
      progress: (ch.empty && ch.status === 'done') ? 100 : (ch.progress || 0),
      hash_progress: Number(ch.hash_progress || 0),
      hash_speed: Number(ch.hash_speed || 0),
      hash_file_speed: (ch.hash_file_speed === null || ch.hash_file_speed === undefined) ? null : ch.hash_file_speed,
      hash_status: ch.hash_status || null,
      hash_state: !!ch.hash_state,
      bar_progress: (ch.bar_progress === null || ch.bar_progress === undefined) ? null : ch.bar_progress,
      duration_sec: (ch.duration_sec === null || ch.duration_sec === undefined) ? null : ch.duration_sec,
      stage: ch.stage || null,
      size_done: (ch.size_done === null || ch.size_done === undefined)
                 ? (ch.done === undefined ? null : ch.done) : ch.size_done,
      size_total: (ch.size_total === null || ch.size_total === undefined)
                  ? (ch.size === undefined ? null : ch.size) : ch.size_total,
      size_mode: ch.size_mode || 'fraction',
      size_hidden: !!ch.size_hidden,
      speed: (ch.speed === null || ch.speed === undefined) ? null : ch.speed,
      size: ch.size,
      mode: ch.mode || '',
      files_total: ch.files_total || (ch.counts && ch.counts.total) || 0,
      files_done: ch.files_done || (ch.counts && ch.counts.done) || 0,
      files_skipped: ch.files_skipped || (ch.counts && ch.counts.skipped) || 0,
      empty: !!ch.empty,
      has_active: !!ch.has_active,
      has_stopped: !!ch.has_stopped,
      has_failed: !!(ch.has_failed || ch.bar_status === 'fail' || ch.status === 'failed'),
      bar_status: ch.bar_status || '',
      error: ch.error || '',
      empty: !!ch.empty,
      counts: ch.counts || {},
      _node: ch,
      _rel: rel
    });
    if(isD){
      // 默认折叠：只有展开过的目录才继续渲染下一层
      if(!_tkIsOpen(rowKey)) return;
      // 空目录：展开后给一条灰色占位行
      if(ch.empty){
        acc.push({
          rowKey: rowKey + '/__empty__',
          task_id: null,
          file_name: '空文件夹',
          is_dir: false,
          status: 'done',
          progress: 0,
          size: 0,
          emptyHint: true,
          _node: null,
          _rel: rel + '/__empty__'
        });
        return;
      }
      treeToRows(ch, depth + 1, taskId, rel, acc);
    }
  });
}

/* 行签名：行集合或结构变化时才整表重建，否则只更新数值 */
function _tkSignature(list){
  var parts = [];
  list.forEach(function(t){
    parts.push(String(t.id) + '|' + (t.is_dir ? 'd' : 'f'));
    var _p = _tkPathOfTask(t.id);
    if(t.is_dir && _tkAcc.tree[t.id] && _tkIsOpen(_p)){
      parts.push('#open:' + _p);
      parts.push(Object.keys(_tkAcc.open).sort().join(','));
    }
  });
  return parts.join(';');
}

/* 增量更新：不重建 DOM，只改进度/速度/百分比 */
/* 进度条颜色：已完成/失败按当前子标签统一，其余按任务状态 */
function _tkFillClass(st, isHash){
  if(_tkFilter === 'done') return 'p-done';
  if(_tkFilter === 'failed') return 'p-fail';
  if(isHash) return 'p-hash';
  return st === 'done' ? 'p-done'
       : st === 'failed' ? 'p-fail'
       : st === 'paused' ? 'p-pause'
       : 'p-run';   // pending/queueing/retrying 都算已开始，保持蓝色
}

/* 全部标签：文件夹按 bar_status；文件按自身状态；哈希保持原灰/蓝逻辑 */
function _tkBarClass(t, isDirHash, isHashDisp){
  var st = (t && t.status) || 'pending';
  if(isDirHash) return _tkFillClass(st, true);
  if(isHashDisp) return 'p-hash';
  // 仅当前正在下载到本地缓存的具体文件行使用绿色进度条，任务/文件夹和其它任务保持原颜色
  if(t && !t.is_dir && st === 'running' && (t.mode || '') === 'downloading'
     && _tkFilter !== 'done' && _tkFilter !== 'failed'){
    return 'p-down';
  }
  // 扫描失败：淡粉色，和真正的下载失败区分；已完成页仍按完成绿显示
  if(t && t.is_dir && t.bar_status === 'scan' && _tkFilter !== 'done'){
    return 'p-scan';
  }
  if(_tkFilter === 'all'){
    if(t && t.is_dir){
      if(t.bar_status === 'fail') return 'p-fail';
      // 全部页里目录也要按状态上色：已完成的目录是绿色，暂停橙色，其余蓝色
      return st === 'done' ? 'p-done'
           : st === 'paused' ? 'p-pause'
           : 'p-run';
    }
    return _tkFillClass(st, false);
  }
  return _tkFillClass(st, isHashDisp);
}

function _tkPatchRows(list){
  var host = tkEl('tkList');
  if(!host) return;
  list.forEach(function(t){
    var rowKey = String(t.id);
    var el = host.querySelector('.tk-row[data-row="' + rowKey.replace(/"/g, '\\"') + '"]');
    if(!el) return;
    // 状态变化走增量更新：同步颜色、按钮、data-status、大小/校验中
    tkApplyRowState(el, t);
  });
}

/* 按钮所在行对应的根任务 id（树内行从 data-row="T<id>/..." 解析） */
function rootsForButton(b, id){
  var row = b && b.closest ? b.closest('.tk-row') : null;
  var rk = row ? (row.getAttribute('data-row') || '') : '';
  var m = /^T(\d+)(?:\/|$)/.exec(rk);
  if(m) return [Number(m[1])];
  var n = Number(id);
  return isNaN(n) ? [] : [n];
}

/* 暂停/开始：点击后立即更新按钮与状态色，失败再整表刷新回滚。
   folderRoot/folderRel 用于把同一子树里的行一起改成目标状态。 */
function _tkPaintRow(el, status, zeroSpeed){
  el.setAttribute('data-status', status);
  var fill = el.querySelector('.tk-fill');
  if(fill){
    if(el.getAttribute('data-dir') === '1' && _tkFilter !== 'done'){
      var _bs = el.getAttribute('data-bar-status') || '';
      fill.className = 'tk-fill ' + (_bs === 'fail' ? 'p-fail'
        : _bs === 'scan' ? 'p-scan'
        : _bs ? 'p-run' : _tkFillClass(status));
    } else {
      fill.className = 'tk-fill ' + _tkFillClass(status);
    }
  }
  if(zeroSpeed){
    if(_tkTab === 'cross'){
      var cst = el.querySelector('.tk-spd');
      if(cst) cst.textContent = crossRowStatus({status: status, mode: ''});
      var cxs = el.querySelector('.tk-xspd');
      if(cxs) cxs.textContent = '';
    } else {
      var spd = el.querySelector('.tk-spd');
      if(spd) spd.textContent = tkFmtSpeed(0);
    }
  }
}

function _tkSetRowToggle(el, nowPause, btns){
  var btn = el.querySelector('button[data-act="pause"],button[data-act="resume"],'
                           + 'button[data-act="folder_pause"],button[data-act="folder_resume"]');
  if(!btn) return;
  var a = btn.getAttribute('data-act') || '';
  var isFolder = a.indexOf('folder_') === 0;
  btn.setAttribute('data-act',
    nowPause ? (isFolder ? 'folder_resume' : 'resume')
             : (isFolder ? 'folder_pause' : 'pause'));
  btn.textContent = nowPause ? '开始' : '暂停';
  btn.disabled = true;
  if(btns) btns.push(btn);
}

function _tkHasActiveUnder(el, host){
  var key = el.getAttribute('data-row') || '';
  var pfx = /^T\d+/.test(key) ? (key + '/') : ('T' + key + '/');
  var found = false;
  host.querySelectorAll('.tk-row[data-row]').forEach(function(x){
    if(found) return;
    var rk = x.getAttribute('data-row') || '';
    if(rk.indexOf(pfx) !== 0) return;
    var s = x.getAttribute('data-status') || '';
    if(s === 'running' || s === 'queueing' || s === 'pending'
       || s === 'retrying' || s === 'hashing'){
      found = true;
    }
  });
  return found;
}

/* 子文件开始/暂停时，逐级刷新所有祖先目录的颜色 */
function _tkOptimisticAncestors(rows, nowPause, host, btns){
  var map = {};
  host.querySelectorAll('.tk-row[data-row]').forEach(function(el){
    map[el.getAttribute('data-row')] = el;
  });
  var anc = {};
  rows.forEach(function(r){
    var rk = r.getAttribute('data-row') || '';
    var m = /^T(\d+)(?:\/(.*))?$/.exec(rk);
    if(!m) return;
    var rootId = m[1];
    var rel = m[2] || '';
    anc['T' + rootId] = 0;
    var segs = rel ? rel.split('/').filter(Boolean) : [];
    var p = 'T' + rootId;
    for(var i = 0; i < segs.length - 1; i++){
      p += '/' + segs[i];
      anc[p] = i + 1;
    }
  });
  Object.keys(anc).sort(function(a, b){
    return (b.match(/\//g) || []).length - (a.match(/\//g) || []).length;
  }).forEach(function(key){
    var el = map[key] || map[key.replace(/^T/, '')];
    if(!el || rows.indexOf(el) >= 0) return;
    var stt = (nowPause && !_tkHasActiveUnder(el, host)) ? 'paused' : 'running';
    _tkPaintRow(el, stt, stt === 'paused');
    _tkSetRowToggle(el, stt === 'paused', btns);
  });
}

function _tkOptimisticControl(b, act, folderRoot, folderRel){
  var nowPause = (act === 'pause' || act === 'folder_pause');
  var target = nowPause ? 'paused' : 'running';
  var root = b && b.closest ? b.closest('.tk-row') : null;
  var host = tkEl('tkList');
  var rows = [];
  if(root) rows.push(root);
  if(folderRoot && host){
    var pfx = 'T' + folderRoot + '/';
    if(folderRel) pfx += folderRel;
    host.querySelectorAll('.tk-row[data-row]').forEach(function(el){
      var rk = el.getAttribute('data-row') || '';
      if((rk === pfx || rk.indexOf(pfx + '/') === 0) && rows.indexOf(el) < 0){
        rows.push(el);
      }
    });
  }
  var btns = [];
  rows.forEach(function(r){
    _tkPaintRow(r, target, nowPause);
    _tkSetRowToggle(r, nowPause, btns);
  });
  if(host && root){
    var rk0 = root.getAttribute('data-row') || '';
    if(/^T\d+/.test(rk0)) _tkOptimisticAncestors(rows, nowPause, host, btns);
  }
  return function(ok){
    btns.forEach(function(x){ x.disabled = false; });
    if(!ok) refreshTaskPanel(true);
  };
}

/* 全部暂停/全部开始时，当前页所有可切换行立即变色变按钮 */
function _tkOptimisticBatch(nowPause){
  var host = tkEl('tkList');
  if(!host) return null;
  var target = nowPause ? 'paused' : 'running';
  var btns = [];
  host.querySelectorAll('.tk-row').forEach(function(r){
    var btn = r.querySelector('button[data-act="pause"],button[data-act="resume"],'
                             + 'button[data-act="folder_pause"],button[data-act="folder_resume"]');
    if(!btn) return;
    _tkPaintRow(r, target, nowPause);
    _tkSetRowToggle(r, nowPause, btns);
  });
  return function(ok){
    btns.forEach(function(x){ x.disabled = false; });
    if(!ok) refreshTaskPanel(true);
  };
}

/* 当前展开的顶层任务 id，用于批量操作后重拉树 */
function _tkOpenRootIds(){
  var out = [];
  Object.keys(_tkAcc.open || {}).forEach(function(p){
    var m = /^T(\d+)$/.exec(String(p));
    if(m && out.indexOf(Number(m[1])) < 0) out.push(Number(m[1]));
  });
  return out;
}

/* 在懒加载树缓存里按 rel 找节点 */
function _tkFindNode(taskId, rel){
  var root = _tkAcc.tree && _tkAcc.tree[taskId];
  if(!root) return null;
  var node = root;
  var segs = String(rel || '').split('/').filter(Boolean);
  for(var i = 0; i < segs.length; i++){
    if(!node.children) return null;
    node = node.children[segs[i]];
    if(!node) return null;
  }
  return node;
}

function _tkDirGroup(){
  // 树也跟随当前子标签：进行中只给未完成、已完成只给完成、失败只给失败
  return (_tkFilter === 'all' || _tkFilter === 'done' || _tkFilter === 'failed')
         ? _tkFilter : 'running';
}

function _tkDirUrl(kind, taskId, rel){
  return 'api/task/' + kind + '/' + encodeURIComponent(taskId)
       + '/dir?rel=' + encodeURIComponent(rel || '')
       + '&group=' + encodeURIComponent(_tkDirGroup());
}

function _tkEnsureRoot(taskId){
  if(!_tkAcc.tree[taskId]){
    _tkAcc.tree[taskId] = {name: '', is_dir: true, children: {}, loaded: false};
  }
  return _tkAcc.tree[taskId];
}

/* 懒加载某个目录的直接子项，成功后写回树缓存 */
function _tkLoadDir(kind, taskId, rel, cb, force){
  var node = rel ? _tkFindNode(taskId, rel) : _tkEnsureRoot(taskId);
  if(!node){ if(cb) cb(new Error('目录缓存不存在')); return; }
  if(node.loaded && !force){ if(cb) cb(null); return; }
  fetch(_tkDirUrl(kind, taskId, rel))
    .then(function(r){ return r.json(); })
    .then(function(d){
      if(!d || !d.root){ if(cb) cb(new Error('目录为空')); return; }
      node.children = d.root.children || {};
      node.loaded = true;
      if(cb) cb(null);
    })
    .catch(function(e){ if(cb) cb(e); });
}

/* 已展开目录的 rel 列表（用于只轮询已加载的层级） */
function _tkOpenRels(taskId){
  var out = ['__root__'];
  var pfx = 'T' + String(taskId) + '/';
  Object.keys(_tkAcc.open || {}).forEach(function(p){
    if(p.indexOf(pfx) === 0){
      var rel = p.slice(pfx.length);
      if(rel && out.indexOf(rel) < 0) out.push(rel);
    }
  });
  return out.slice(0, 50);
}

/* 结构变化后按需重新拉取这些根任务的树，再刷新列表（避免展开的子树用旧缓存） */
function refreshTreesFor(ids, cb){
  ids = ids || [];
  if(!ids.length){ if(cb) cb(); return; }
  var kind = (_tkTab === 'upload') ? 'upload' : (_tkTab === 'cross' ? 'cross' : 'download');
  var n = ids.length;

  function done(){
    if(--n === 0){
      _tkLastSig = '';   // 强制整表重建，避免子树仍用旧 DOM
      if(cb) cb();
    }
  }

  function loadOne(id){
    _tkEnsureRoot(id);
    var pfx = 'T' + String(id) + '/';
    var rels = [''];
    Object.keys(_tkAcc.open || {}).forEach(function(p){
      if(p.indexOf(pfx) === 0){
        var rel = p.slice(pfx.length);
        if(rel && rels.indexOf(rel) < 0) rels.push(rel);
      }
    });
    rels.sort(function(a, b){
      return (a.match(/\//g) || []).length - (b.match(/\//g) || []).length;
    });
    var i = 0;
    function step(){
      if(i >= rels.length){ done(); return; }
      var rel = rels[i++];
      _tkLoadDir(kind, id, rel, function(){ step(); }, true);
    }
    step();
  }

  ids.forEach(loadOne);
}

function renderTaskList(list){
  var host = tkEl('tkList');
  if(!host) return;
  if(!list || !list.length){
    host.innerHTML = '<div class="tk-empty">暂无任务</div>';
    return;
  }

  var html = '';
  list.forEach(function(t){
    var rowKey = t.id;
    var isBatch = (t.is_dir === true || t.is_dir === 1);

    html += taskRowHtml({
      rowKey: rowKey,
      id: t.id,
      task_id: isBatch ? t.id : null,
      file_name: t.file_name,
      is_dir: isBatch,
      status: t.status,
      progress: t.progress,
      hash_progress: t.hash_progress,
      hash_speed: Number(t.hash_speed || 0),
      hash_file_speed: (t.hash_file_speed === null || t.hash_file_speed === undefined) ? null : t.hash_file_speed,
      hash_status: t.hash_status || null,
      hash_state: !!t.hash_state,
      bar_progress: (t.bar_progress === null || t.bar_progress === undefined) ? null : t.bar_progress,
      duration_sec: (t.duration_sec === null || t.duration_sec === undefined) ? null : t.duration_sec,
      stage: t.stage || null,
      size_done: (t.size_done === null || t.size_done === undefined) ? null : t.size_done,
      size_total: (t.size_total === null || t.size_total === undefined) ? null : t.size_total,
      size_mode: t.size_mode || 'total',
      size_hidden: !!t.size_hidden,
      speed: t.speed,
      drive: t.drive,
      source_drive: t.source_drive || '',
      target_drive: t.target_drive || '',
      mode: t.mode || '',
      instant_count: t.instant_count || 0,
      relay_count: t.relay_count || 0,
      files_done: t.files_done || 0,
      files_skipped: t.files_skipped || 0,
      error: t.error,
      files_total: t.files_total || 0,
      finished_at: t.finished_at || null,
      scan_failed_count: Number(t.scan_failed_count || 0),
      scan_retry_count: Number(t.scan_retry_count || 0),
      folderRoot: isBatch ? t.id : null,
      folderRel: '',
      has_active: !!t.has_active,
      has_stopped: !!t.has_stopped,
      has_failed: !!(t.has_failed || t.bar_status === 'fail' || t.status === 'failed'),
      bar_status: t.bar_status || '',
      counts: t.counts || {}
    }, 0);

    // 已展开：把子树渲染出来
    // 后端 root.children 里包着「源节点」这一层（名字与批次行相同），
    // 渲染时跳过它，直接展示它的直接子项，避免重复一行同名目录。
    if(isBatch && _tkAcc.tree[t.id] && _tkIsOpen(_tkPathOfTask(t.id))){
      var acc = [];
      var _root = _tkAcc.tree[t.id];
      var _tops = (_root && _root.children) || {};
      var _names = Object.keys(_tops);
      // 后端 download_task_detail 已经把「源目录同名层」剥掉了，
      // 这里 root.children 就是该目录的真实直接子项。
      // 绝不能再因为「只有一个子目录」就跳过一层 —— 那会把真实的首层目录吃掉，
      // 表现为「子文件夹展开少一层」（例：师兄啊师兄/S 师兄/xxx.mkv）。
      var _body = { children: _tops };
      treeToRows(_body, 1, t.id, '', acc);
      if(!acc.length && isBatch && !_names.length){
        acc.push({
          rowKey: _tkPathOfTask(t.id) + '/__empty__',
          task_id: null, file_name: '空文件夹', is_dir: false,
          status: 'done', progress: 0, size: 0,
          emptyHint: true, _node: null, _rel: '__empty__'
        });
      }
      acc.forEach(function(node){
        html += taskRowHtml({
          rowKey: node.rowKey,
          id: node.rowKey,
          task_id: null,          // 树内行 isTreeLeaf 标记，不绑 data-batch
          real_task_id: node.real_task_id || null,
          finished_at: node.finished_at || null,
          error: node.error || '',
          file_name: node.file_name,
          is_dir: node.is_dir,
          status: node.status,
          progress: node.progress,
          hash_progress: Number(node.hash_progress || 0),
          hash_speed: Number(node.hash_speed || 0),
          hash_file_speed: (node.hash_file_speed === null || node.hash_file_speed === undefined) ? null : node.hash_file_speed,
          hash_status: node.hash_status || null,
          hash_state: !!node.hash_state,
          bar_progress: (node.bar_progress === null || node.bar_progress === undefined) ? null : node.bar_progress,
          duration_sec: (node.duration_sec === null || node.duration_sec === undefined) ? null : node.duration_sec,
          stage: node.stage || null,
          size_done: (node.size_done === null || node.size_done === undefined) ? null : node.size_done,
          size_total: (node.size_total === null || node.size_total === undefined) ? null : node.size_total,
          size_mode: node.size_mode || 'total',
          size_hidden: !!node.size_hidden,
          speed: (node.speed === null || node.speed === undefined) ? null : node.speed,
          drive: t.drive || null,
          source_drive: t.source_drive || '',
          target_drive: t.target_drive || '',
          files_total: node.files_total || 0,
          files_done: node.files_done || 0,
          files_skipped: node.files_skipped || 0,
          mode: node.mode || '',
          folderRoot: t.id,
          folderRel: node._rel || '',
          has_active: node.has_active,
          has_stopped: node.has_stopped,
          isTreeLeaf: !node.is_dir,
          empty: !!node.empty,
          emptyHint: !!node.emptyHint
        }, 1 + (node._rel.split('/').length - 1));
      });
    }
  });

  var keepTop = host.scrollTop;
  host.innerHTML = html;
  host.scrollTop = keepTop;

  // ============================================================
  // 增量渲染工具：只操作当前行的子树 DOM，不重拉列表、不重建整表
  // ============================================================

  function accToHtml(acc, taskId, drive){
    var out = '';
    acc.forEach(function(node){
      out += taskRowHtml({
        rowKey: node.rowKey,
        id: node.rowKey,
        task_id: null,
        real_task_id: node.real_task_id || null,
        finished_at: node.finished_at || null,
        error: node.error || '',
        file_name: node.file_name,
        is_dir: node.is_dir,
        status: node.status,
        progress: node.progress,
        hash_progress: Number(node.hash_progress || 0),
        hash_speed: Number(node.hash_speed || 0),
        hash_file_speed: (node.hash_file_speed === null || node.hash_file_speed === undefined) ? null : node.hash_file_speed,
        hash_status: node.hash_status || null,
        hash_state: !!node.hash_state,
        bar_progress: (node.bar_progress === null || node.bar_progress === undefined) ? null : node.bar_progress,
        duration_sec: (node.duration_sec === null || node.duration_sec === undefined) ? null : node.duration_sec,
        stage: node.stage || null,
        size_done: (node.size_done === null || node.size_done === undefined) ? null : node.size_done,
        size_total: (node.size_total === null || node.size_total === undefined) ? null : node.size_total,
        size_mode: node.size_mode || 'total',
        size_hidden: !!node.size_hidden,
        speed: (node.speed === null || node.speed === undefined) ? null : node.speed,
        drive: drive || null,
        mode: node.mode || '',
        files_total: node.files_total || 0,
        files_done: node.files_done || 0,
        files_skipped: node.files_skipped || 0,
        folderRoot: taskId,
        folderRel: node._rel || '',
        has_active: node.has_active,
        has_stopped: node.has_stopped,
        isTreeLeaf: !node.is_dir,
        empty: !!node.empty,
        emptyHint: !!node.emptyHint
      }, 1 + (node._rel.split('/').length - 1));
    });
    return out;
  }

  /* 只生成某个目录的直接子项（懒加载展开用，不重建整任务） */
  function buildChildrenHtml(taskId, rel, drive){
    var node = rel ? _tkFindNode(taskId, rel) : _tkAcc.tree[taskId];
    if(!node || !node.loaded) return '';
    var acc = [];
    treeToRows({ children: node.children || {} }, 1, taskId, rel, acc);
    if(!acc.length && node.empty){
      acc.push({
        rowKey: _tkPathOfRel(taskId, rel) + '/__empty__',
        task_id: null, file_name: '空文件夹', is_dir: false,
        status: 'done', progress: 0, size: 0,
        emptyHint: true, _node: null, _rel: rel + '/__empty__'
      });
    }
    return accToHtml(acc, taskId, drive);
  }

  /* 生成某任务当前展开状态下应显示的树内行 HTML */
  function buildSubtreeHtml(taskId, drive){
    var root = _tkAcc.tree[taskId];
    if(!root) return '';
    var acc = [];
    treeToRows({ children: root.children || {} }, 1, taskId, '', acc);
    if(!acc.length && !Object.keys(root.children || {}).length){
      acc.push({
        rowKey: _tkPathOfTask(taskId) + '/__empty__',
        task_id: null, file_name: '空文件夹', is_dir: false,
        status: 'done', progress: 0, size: 0,
        emptyHint: true, _node: null, _rel: '__empty__'
      });
    }
    return accToHtml(acc, taskId, drive);
  }

  /* 移除某个任务行下面的全部树内行（data-row 以 "T<id>/" 开头） */
  function removeSubtree(taskId){
    var pfx = _tkPathOfTask(taskId) + '/';
    var kill = [];
    host.querySelectorAll('.tk-row[data-row]').forEach(function(el){
      var rk = el.getAttribute('data-row') || '';
      if(rk.indexOf(pfx) === 0) kill.push(el);
    });
    kill.forEach(function(el){
      if(el.parentNode) el.parentNode.removeChild(el);
    });
  }

  /* 一次性插入 HTML，避免逐行 insertBefore 造成大量 DOM 操作 */
  function insertHtmlAfter(anchor, html){
    if(!anchor || !html) return;
    var tmp = document.createElement('div');
    tmp.innerHTML = html;
    var frag = document.createDocumentFragment();
    while(tmp.firstChild) frag.appendChild(tmp.firstChild);
    if(anchor.nextSibling) host.insertBefore(frag, anchor.nextSibling);
    else host.appendChild(frag);
  }

  /* 把子树插到任务行后面，并重新绑定树内目录的双击事件 */
  function insertSubtree(taskEl, taskId, drive){
    var html = buildSubtreeHtml(taskId, drive);
    if(!html) return;
    insertHtmlAfter(taskEl, html);
    bindTreeDirEvents();
    bindRowButtons(host);   // 新增子树里的行内按钮也要绑定
  }

  function findRowEl(taskId, rel){
    if(!rel) return host.querySelector('.tk-row[data-batch="' + String(taskId) + '"]');
    var key = _tkPathOfRel(taskId, rel);
    var found = null;
    host.querySelectorAll('.tk-row[data-row]').forEach(function(el){
      if(!found && el.getAttribute('data-row') === key) found = el;
    });
    return found;
  }

  function removeDescendants(taskId, rel){
    var pfx = 'T' + String(taskId) + '/' + (rel ? String(rel) + '/' : '');
    var kill = [];
    host.querySelectorAll('.tk-row[data-row]').forEach(function(el){
      var rk = el.getAttribute('data-row') || '';
      if(rk.indexOf(pfx) === 0) kill.push(el);
    });
    kill.forEach(function(el){
      if(el.parentNode) el.parentNode.removeChild(el);
    });
  }

  /* 只在某个目录行下面插入它的直接子项，不重建整个任务子树 */
  function insertChildren(taskId, rel, drive){
    var html = buildChildrenHtml(taskId, rel, drive);
    if(!html) return;
    var anchor = findRowEl(taskId, rel);
    if(!anchor) return;
    insertHtmlAfter(anchor, html);
    bindTreeDirEvents();
    bindRowButtons(host);
  }

  /* 展开后按需滚动：
       - 该行连同其子树整块已在可视区内 → 不动
       - 超出可视区                        → 把该行滚到列表顶部
       - 下方内容不足，滚不到顶部          → 能滚多少滚多少（scrollTop 自然被 max 限制） */
  function scrollRowIfNeeded(target){
    if(!target) return;
    var list = tkEl('tkList');
    if(!list) return;
    var rowEl = target;
    // 传字符串 = 逻辑路径，需要重新查 DOM（原节点可能已被 removeSubtree 删除）
    if(typeof target === 'string'){
      var sel = '.tk-row[data-row="' + target.replace(/\\/g, '\\\\').replace(/"/g, '\\"') + '"]';
      rowEl = list.querySelector(sel);
    }
    if(!rowEl || !rowEl.parentNode) return;

    // 找该行所属子树块的最后一个元素（下一个任务行之前）
    var lastEl = rowEl;
    var n = rowEl.nextElementSibling;
    while(n){
      if(n.classList && n.classList.contains('tk-row') && n.getAttribute('data-batch')){
        break;
      }
      lastEl = n;
      n = n.nextElementSibling;
    }

    var listRect = list.getBoundingClientRect();
    var rowRect = rowEl.getBoundingClientRect();
    var lastRect = lastEl.getBoundingClientRect();

    // 整块可见 → 不动
    if(rowRect.top >= listRect.top - 1 && lastRect.bottom <= listRect.bottom + 1){
      return;
    }

    // 需要滚动：目标 = 该行对齐到列表顶部
    var delta = rowRect.top - listRect.top;
    var target = list.scrollTop + delta;

    // 下方内容不足时，浏览器会自动把 scrollTop 限制到最大值（能滚多少滚多少）
    var maxTop = list.scrollHeight - list.clientHeight;
    list.scrollTop = Math.max(0, Math.min(target, maxTop));
  }

  /* 只绑定树内目录行（不含任务行） */
  function bindTreeDirEvents(){
    host.querySelectorAll('.tk-row[data-dir="1"]:not([data-batch])').forEach(function(el){
      el.ondblclick = function(){
        var path = el.getAttribute('data-row');
        if(!path) return;
        var taskId = path.slice(1).split('/')[0];
        var rel = path.split('/').slice(1).join('/');
        var kind = (_tkTab === 'upload') ? 'upload' : (_tkTab === 'cross' ? 'cross' : 'download');

        if(_tkIsOpen(path)){
          _tkClosePath(path);
          removeDescendants(taskId, rel);
          _tkLastSig = _tkSignature(_tkSnap && _tkSnap.tasks || []);
          return;
        }

        function openNow(){
          var folded2 = _tkOpenPath(path);
          _tkFoldDom(folded2);
          var rowNow = findRowEl(taskId, rel);
          if(rowNow) insertChildren(taskId, rel, rowNow.getAttribute('data-drive'));
          _tkLastSig = _tkSignature(_tkSnapList && _tkSnapList.length ? _tkSnapList : (_tkSnap && _tkSnap.tasks || []));
          scrollRowIfNeeded(path);
        }

        var node = _tkFindNode(taskId, rel);
        if(node && node.loaded){ openNow(); return; }
        if(_tkAccBusy) return;
        _tkAccBusy = true;
        _tkLoadDir(kind, taskId, rel, function(err){
          _tkAccBusy = false;
          if(err){ showToast('读取目录失败：' + err, 'danger'); return; }
          openNow();
        });
      };
    });
  }

  // ============================================================
  // 双击文件夹任务行：展开 / 收起
  //   树已在内存 → 同步插入 DOM，零等待
  //   树不在内存 → 拉一次，拿到后同步插入
  // ============================================================
  host.querySelectorAll('.tk-row[data-dir="1"][data-batch]').forEach(function(el){
    el.ondblclick = function(){
      var taskId = el.getAttribute('data-batch');
      var path = _tkPathOfTask(taskId);
      if(!taskId || !path) return;

      // 已展开 → 收起（只移除子树 DOM）
      if(_tkIsOpen(path)){
        _tkClosePath(path);
        removeSubtree(taskId);
        delete _tkChildBusy[taskId];
        _tkLastSig = _tkSignature(_tkSnap && _tkSnap.tasks || []);
        return;
      }

      // 展开：手风琴折叠同父组，并把被折叠任务的子树从 DOM 摘掉
      var folded = _tkOpenPath(path);
      _tkFoldDom(folded);

      function afterLoad(){
        var rowNow = host.querySelector('.tk-row[data-batch="' + String(taskId) + '"]');
        if(!rowNow){
          _tkLastSig = '';
          if(_tkSnapList && _tkSnapList.length) renderTaskList(_tkSnapList);
          return;
        }
        insertSubtree(rowNow, taskId, rowNow.getAttribute('data-drive'));
        _tkLastSig = _tkSignature(_tkSnapList && _tkSnapList.length ? _tkSnapList : (_tkSnap && _tkSnap.tasks || []));
        scrollRowIfNeeded(rowNow);
      }

      // 树已在内存 → 立即插入
      var root = _tkAcc.tree[taskId];
      if(root && root.loaded){
        afterLoad();
        return;
      }

      // 没树 → 只拉第一层
      if(_tkAccBusy) return;
      _tkAccBusy = true;
      var kind = (_tkTab === 'upload') ? 'upload' : (_tkTab === 'cross' ? 'cross' : 'download');
      _tkLoadDir(kind, taskId, '', function(err){
        _tkAccBusy = false;
        if(err){
          _tkClosePath(path);
          showToast('读取目录树失败：' + err, 'danger');
          return;
        }
        afterLoad();
      });
    };
  });

  // 整表渲染时（刷新/切换子标签），把已展开的树内目录事件也绑上
  bindTreeDirEvents();

  // 行内操作按钮：整表渲染和增量插入子树都要绑定
  function bindRowButtons(root){
    (root || host).querySelectorAll('button[data-act]').forEach(function(b){
    b.onclick = function(ev){
      ev.stopPropagation();
      var id = b.getAttribute('data-id');
      var act = b.getAttribute('data-act');
      if(!id) return;

      // 上传任务：所有操作都走 upload_tasks 的数字任务 id
      if(_tkTab === 'upload'){
        var rowEl = b.closest ? b.closest('.tk-row') : null;
        var rk = rowEl ? (rowEl.getAttribute('data-row') || '') : '';
        var tid = null, top = null;
        var relAttr = b.getAttribute('data-rel') || '';
        if(/^T(\d+)(?:\/(.*))?$/.test(rk)){
          var mm = /^T(\d+)(?:\/(.*))?$/.exec(rk);
          tid = parseInt(mm[1], 10);
          top = mm[2] || null;
        } else if(/^\d+$/.test(String(id))){
          tid = parseInt(id, 10);
          top = relAttr || null;
        }
        if(tid === null || isNaN(tid)) return;
        var uact = act;
        if(act === 'folder_pause') uact = 'pause';
        else if(act === 'folder_resume') uact = 'resume';
        else if(act === 'folder_retry') uact = 'retry';
        else if(act === 'folder_delete') uact = 'del';
        var uurl, uopts;
        var qs = top ? ('?top=' + encodeURIComponent(top)) : '';
        if(uact === 'del'){
          uurl = 'api/upload/task/' + tid + qs;
          uopts = {method: 'DELETE'};
        } else {
          uurl = 'api/upload/task/' + tid + '/' + uact + qs;
          uopts = {method: 'POST'};
        }
        fetch(uurl, uopts)
          .then(function(r){ return r.json(); })
          .then(function(d){
            if(d && d.detail) showToast(d.detail.message || d.detail, 'danger');
            var rids = [tid];
            if(d && d.task_id && parseInt(d.task_id, 10) !== Number(tid)){
              rids.push(parseInt(d.task_id, 10));
            }
            refreshTreesFor(rids, function(){ refreshTaskPanel(true); });
          })
          .catch(function(e){ showToast('操作失败：' + e, 'danger'); });
        return;
      }

      // 跨盘任务：文件/文件夹子项操作
      if(_tkTab === 'cross' && (act.indexOf('cross_file_') === 0
                                || act.indexOf('cross_folder_') === 0)){
        var rowElF = b.closest ? b.closest('.tk-row') : null;
        var rkF = rowElF ? (rowElF.getAttribute('data-row') || '') : '';
        var mmF = /^T(\d+)(?:\/(.*))?$/.exec(rkF);
        if(!mmF) return;
        var ctidF = parseInt(mmF[1], 10);
        var relF = mmF[2] || '';
        var isFileAct = act.indexOf('cross_file_') === 0;
        var opF = act.replace('cross_file_', '').replace('cross_folder_', '');
        var uF = 'api/task/cross/' + ctidF + (isFileAct
          ? ('/file/' + encodeURIComponent(b.getAttribute('data-id') || ''))
          : '/folder');
        var oF = {method: 'POST'};
        if(opF === 'delete'){
          oF = {method: 'DELETE'};
          if(!isFileAct) uF += '?rel=' + encodeURIComponent(relF);
        } else {
          uF += '/' + opF;
          if(!isFileAct) uF += '?rel=' + encodeURIComponent(relF);
        }
        fetch(uF, oF)
          .then(function(r){ return r.json(); })
          .then(function(d){
            if(d && d.detail) showToast(d.detail.message || d.detail, 'danger');
            refreshTaskPanel(true);
          })
          .catch(function(e){ showToast('操作失败：' + e, 'danger'); });
        return;
      }

      // 跨盘任务：任务级暂停/开始/重试/删除
      if(_tkTab === 'cross'){
        var rowElC = b.closest ? b.closest('.tk-row') : null;
        var rkC = rowElC ? (rowElC.getAttribute('data-row') || '') : '';
        var mmC = /^T(\d+)/.exec(rkC);
        var ctid = mmC ? parseInt(mmC[1], 10) : (/^\d+$/.test(String(id)) ? parseInt(id, 10) : null);
        if(ctid === null || isNaN(ctid)) return;
        var cact = act;
        if(cact === 'folder_pause') cact = 'pause';
        else if(cact === 'folder_resume') cact = 'resume';
        else if(cact === 'folder_retry') cact = 'retry';
        else if(cact === 'folder_delete') cact = 'del';
        var curl = 'api/task/cross/' + ctid;
        var copts = {method: 'POST'};
        if(cact === 'del'){
          copts = {method: 'DELETE'};
        } else {
          curl += '/' + cact;
        }
        fetch(curl, copts)
          .then(function(r){ return r.json(); })
          .then(function(d){
            if(d && d.detail) showToast(d.detail.message || d.detail, 'danger');
            refreshTaskPanel(true);
          })
          .catch(function(e){ showToast('操作失败：' + e, 'danger'); });
        return;
      }

      // 已完成后重新下载（文件夹/子文件夹）
      if(act === 'folder_redownload'){
        if(!/^\d+$/.test(String(id))) return;
        var relR = b.getAttribute('data-rel') || '';
        var rowR = b.closest('.tk-row');
        var nmR = rowR && rowR.querySelector('.tk-name') ? rowR.querySelector('.tk-name').textContent : '';
        confirmRedownload(nmR).then(function(yes){
          if(!yes) return;
          fetch('api/task/' + id + '/redownload?rel=' + encodeURIComponent(relR),
                {method: 'POST'})
            .then(function(r){ return r.json(); })
            .then(function(d){
              if(d && d.detail) showToast(d.detail.message || d.detail, 'danger');
              refreshTreesFor([Number(id)], function(){ refreshTaskPanel(true); });
            })
            .catch(function(e){ showToast('操作失败：' + e, 'danger'); });
        });
        return;
      }

      // 文件夹子树暂停/开始/重试/删除：id=顶层任务 id，data-rel=相对该任务的子目录
      if(act === 'folder_pause' || act === 'folder_resume'
         || act === 'folder_retry' || act === 'folder_delete'){
        if(!/^\d+$/.test(String(id))) return;
        var rel = b.getAttribute('data-rel') || '';
        var rowEl = b.closest('.tk-row');
        var nm = rowEl && rowEl.querySelector('.tk-name') ? rowEl.querySelector('.tk-name').textContent : '';
        var _rowSt0 = rowEl ? (rowEl.getAttribute('data-status') || '') : '';
        var scope0 = (_tkFilter === 'done' || _tkFilter === 'failed') ? _tkFilter
                   : (_tkFilter === 'all' ? (_rowSt0 || 'running') : 'running');
        var doFetch = function(removeFiles){
          var fpath = act === 'folder_pause' ? 'folder/pause'
                    : act === 'folder_resume' ? 'folder/resume'
                    : act === 'folder_retry' ? 'folder/retry' : 'folder/delete';
          var url = 'api/task/' + id + '/' + fpath + '?rel=' + encodeURIComponent(rel);
          if(act === 'folder_delete'){
            url += '&scope=' + encodeURIComponent(scope0)
                 + '&remove_files=' + (removeFiles ? '1' : '0');
          }
          var isCtl = (act === 'folder_pause' || act === 'folder_resume');
          var revert = isCtl ? _tkOptimisticControl(b, act, Number(id), rel) : null;
          if(isCtl) _tkBeginCtl();
          fetch(url, {method: act === 'folder_delete' ? 'DELETE' : 'POST'})
            .then(function(r){ return r.json(); })
            .then(function(d){
              if(d && d.detail) showToast((d.detail.message || d.detail), 'danger');
              if(isCtl) _tkEndCtl();
              if(revert){
                revert(true);
                setTimeout(function(){ refreshTaskPanel(); }, 150);
              } else {
                refreshTreesFor([Number(id)], function(){ refreshTaskPanel(true); });
              }
            })
            .catch(function(e){
              if(isCtl) _tkEndCtl();
              if(revert) revert(false);
              showToast('操作失败：' + e, 'danger');
            });
        };
        if(act === 'folder_delete'){
          confirmDeleteRow(nm, scope0).then(function(r){ if(r) doFetch(r.removeFiles); });
        } else {
          doFetch(false);
        }
        return;
      }

      // 补扫失败目录：只重扫 scan_failed 里的目录，追加到原父任务
      if(act === 'rescan'){
        if(!/^\d+$/.test(String(id))) return;
        var _cnt = parseInt(b.getAttribute('data-count') || '0', 10) || 0;
        var _used = parseInt(b.getAttribute('data-used') || '0', 10) || 0;
        var _startRescan = function(){
          fetch('api/task/' + id + '/retry_scan', {method: 'POST'})
            .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
            .then(function(res){
              if(!res.ok){
                var msg = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '补扫启动失败';
                showToast(String(msg), 'danger');
                return;
              }
              tpOpen('download');
              TP_STATE.mode = 'rescan';
              TP_STATE.jobId = res.d.job_id;
              TP_STATE.done = function(){ refreshTaskPanel(true); };
              tpFollow(res.d.job_id, TP_STATE.done);
            })
            .catch(function(e){ showToast('补扫启动失败：' + e, 'danger'); });
        };
        if(_used >= 3){
          confirmAction(
            '已补扫 ' + _used + ' 次，仍有 ' + _cnt + ' 个目录失败。<br>'
            + '<span style="font-size:12px;color:#999">建议重新添加任务；继续补扫可能仍然失败。</span>',
            { title: '补扫失败目录', okText: '继续补扫', cancelText: '取消' }
          ).then(function(yes){ if(yes) _startRescan(); });
        } else {
          confirmAction(
            '将补扫 ' + _cnt + ' 个失败目录，只重扫失败部分，已成功的文件不会重复。',
            { title: '补扫失败目录', okText: '开始补扫', cancelText: '取消' }
          ).then(function(yes){ if(yes) _startRescan(); });
        }
        return;
      }

      // 下载任务（数字 id）
      // 树内行的 id 形如 "T428707/...", 不能直接当 task id。
      // 但 taskRowHtml 已用 real_task_id 作为 data-id，所以这里只需校验纯数字。
      if(!/^\d+$/.test(String(id))) return;
      if(act === 'del'){
        var rowEl2 = b.closest('.tk-row');
        var nm2 = rowEl2 && rowEl2.querySelector('.tk-name') ? rowEl2.querySelector('.tk-name').textContent : '';
        var _rowSt2 = rowEl2 ? (rowEl2.getAttribute('data-status') || '') : '';
        var scope2 = (_tkFilter === 'done' || _tkFilter === 'failed') ? _tkFilter
                   : (_tkFilter === 'all' ? (_rowSt2 || 'running') : 'running');
        var roots2 = rootsForButton(b, id);
        confirmDeleteRow(nm2, scope2).then(function(r){
          if(!r) return;
          fetch('api/task/' + id + '?scope=' + encodeURIComponent(scope2)
                + '&remove_files=' + (r.removeFiles ? '1' : '0'),
                {method: 'DELETE'})
            .then(function(x){ return x.json(); })
            .then(function(){ refreshTreesFor(roots2, function(){ refreshTaskPanel(true); }); })
            .catch(function(e){ showToast('操作失败：' + e, 'danger'); });
        });
        return;
      }
      if(act === 'redownload'){
        var rowD = b.closest('.tk-row');
        var nmD = rowD && rowD.querySelector('.tk-name') ? rowD.querySelector('.tk-name').textContent : '';
        var rootsD = rootsForButton(b, id);
        confirmRedownload(nmD).then(function(yes){
          if(!yes) return;
          fetch('api/task/' + id + '/redownload', {method: 'POST'})
            .then(function(r){ return r.json(); })
            .then(function(d){
              if(d && d.detail) showToast(d.detail.message || d.detail, 'danger');
              refreshTreesFor(rootsD, function(){ refreshTaskPanel(true); });
            })
            .catch(function(e){ showToast('操作失败：' + e, 'danger'); });
        });
        return;
      }
      if(act === 'retry'){
        var rootsR = rootsForButton(b, id);
        fetch('api/task/' + id + '/retry', {method: 'POST'})
          .then(function(r){ return r.json(); })
          .then(function(){ refreshTreesFor(rootsR, function(){ refreshTaskPanel(true); }); })
          .catch(function(e){ showToast('操作失败：' + e, 'danger'); });
        return;
      }
      var rootsA = rootsForButton(b, id);
      var isCtlA = (act === 'pause' || act === 'resume');
      var revertA = isCtlA ? _tkOptimisticControl(b, act, null) : null;
      if(isCtlA) _tkBeginCtl();
      fetch('api/task/' + id + '/' + act, {method: 'POST'})
        .then(function(r){ return r.json(); })
        .then(function(d){
          if(d && d.detail) showToast(d.detail.message || d.detail, 'danger');
          if(isCtlA) _tkEndCtl();
          if(revertA){
            revertA(true);
            setTimeout(function(){ refreshTaskPanel(); }, 150);
          } else {
            refreshTreesFor(rootsA, function(){ refreshTaskPanel(true); });
          }
        })
        .catch(function(e){
          if(isCtlA) _tkEndCtl();
          if(revertA) revertA(false);
          showToast('操作失败：' + e, 'danger');
        });
    };
    });
  }
  bindRowButtons(host);
}


function statusLabel(s){
  return {pending:'队列中', queueing:'队列中', running:'下载中', hashing:'校验中',
          done:'已完成', failed:'失败', paused:'已暂停', retrying:'重试中',
          removed:'已删除'}[s] || s;
}