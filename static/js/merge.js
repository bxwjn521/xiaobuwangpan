/* 音轨合并中心：任务化列表 + 田字型添加/编辑弹窗 */
(function () {
  'use strict';

  var API = 'api/merge';
  var ACTIVE_ST = { pending: 1, queued: 1, running: 1, paused: 1, failed: 1, cancelled: 1 };
  var LANG_CODES = ['chi', 'zho', 'eng', 'yue', 'jpn', 'kor', 'und'];

  var MG = {
    tab: 'unfinished',
    tasks: [],
    batches: [],
    timer: null,
    polling: false,
    opened: false,
    editing: null,       // null=新建；数字=编辑任务 id
    draft: null,
    expandedBatch: null, // 当前展开的批次 id（手风琴，同时只展开一个）
    batchTasks: {},      // bid -> {tasks, total}
    batchLoading: false,
    lastBatchPoll: 0
  };

  // 批量添加弹窗状态
  var MB = {
    picDir: '',
    subs: [],            // [{dir, lang}]
    outDir: '',
    mismatch: false,
    categories: null,    // 上次预检得到的类别
    scanTimer: null,
    scanJob: null,
    scanResult: null,
    scanStatus: '',
    scanReady: false,    // 用户已点「预检完成」，主弹窗可添加任务
    scanning: false
  };

  var MO = { batch: null, cats: [] };   // 批次排序弹窗

  function $(id) { return document.getElementById(id); }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function fmtSize(n) {
    n = Number(n) || 0;
    var u = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i === 0 ? Math.round(n) : n.toFixed(1)) + ' ' + u[i];
  }

  function fmtDur(sec) {
    sec = Math.max(0, Math.round(Number(sec) || 0));
    var h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
    function p(x) { return x < 10 ? '0' + x : '' + x; }
    return (h ? h + ':' + p(m) : m + ':') + ':' + p(s);
  }

  function fmtTime(ts) {
    if (!ts) return '';
    var d = new Date(ts * 1000);
    function p(x) { return x < 10 ? '0' + x : '' + x; }
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) +
      ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  function basename(p) {
    p = String(p || '');
    var i = p.lastIndexOf('/');
    return i >= 0 ? p.slice(i + 1) : p;
  }

  function dirname(p) {
    p = String(p || '');
    var i = p.lastIndexOf('/');
    return i > 0 ? p.slice(0, i) : p;
  }

  function api(path, body, method) {
    var opt = { method: method || (body === undefined ? 'GET' : 'POST') };
    if (body !== undefined) {
      opt.headers = { 'Content-Type': 'application/json' };
      opt.body = JSON.stringify(body);
    }
    return fetch(API + path, opt).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) {
          var msg = (d && d.detail && (d.detail.message || d.detail)) || ('HTTP ' + r.status);
          throw new Error(msg);
        }
        return d;
      });
    });
  }

  function toast(msg, kind) {
    if (typeof showToast === 'function') showToast(msg, kind || 'info');
    else console.warn('[merge]', msg);
  }

  // ---------------- 首页按钮 ----------------

  function renderMergeFab() {
    var host = $('homeScrapeFab');
    if (!host || host.querySelector('.fab-merge-home')) return;
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'fab-share fab-merge-home';
    btn.setAttribute('data-tip', '音轨合并中心：把多个视频合成一条多音轨');
    btn.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
      'stroke-linecap="round" stroke-linejoin="round">' +
      '<path d="M4 7h9"/><path d="M4 12h7"/><path d="M4 17h9"/>' +
      '<path d="M17 9.5v5l4-2.5z" fill="currentColor" stroke="none"/>' +
      '</svg>';
    btn.onclick = openMergeCenter;
    var sc = host.querySelector('.fab-scrape-home');
    if (sc) host.insertBefore(btn, sc);
    else host.appendChild(btn);
  }

  // ---------------- 主弹窗 ----------------

  function openMergeCenter() {
    var m = $('mergeModal');
    if (!m) return;
    MG.opened = true;
    m.classList.add('active');
    if (typeof bringFloatFront === 'function') bringFloatFront(m);
    mgRender();
    mgPollOnce();
    mgStartPoll();
  }

  function closeMergeCenter() {
    var m = $('mergeModal');
    MG.opened = false;
    if (m) m.classList.remove('active');
    mgStopPoll();
  }

  function mgRender() {
    var body = $('mergeBody'), foot = $('mergeFoot');
    if (!body || !foot) return;
    var tabs =
      '<div class="mg-tabs">' +
      '<button type="button" class="mg-tab' + (MG.tab === 'unfinished' ? ' active' : '') +
      '" data-tab="unfinished">正在进行</button>' +
      '<button type="button" class="mg-tab' + (MG.tab === 'records' ? ' active' : '') +
      '" data-tab="records">合并记录</button>' +
      '</div>';
    body.innerHTML = tabs + (MG.tab === 'unfinished' ? mgUnfinishedHtml() : mgRecordsHtml());
    foot.innerHTML = MG.tab === 'unfinished'
      ? '<button class="btn primary" id="mgBatchAddBtn">批量添加</button>' +
        '<span style="flex:1"></span><button class="btn primary" id="mgAddTaskBtn">添加任务</button>'
      : '<span style="flex:1"></span><button class="btn danger" id="mgClearBtn">清空单任务记录</button>';
    mgBind(body);
    mgBindFoot(foot);
    MG.lastListSig = mgStateSignature();
  }

  function mgActiveCount() {
    var n = 0;
    MG.tasks.forEach(function (t) {
      if (t.status === 'queued' || t.status === 'running') n++;
    });
    MG.batches.forEach(function (b) { n += (b.running || 0); });
    return n;
  }

  function mgStatusWord(t) {
    var m = {
      pending: '待开始', queued: '排队中', running: '合并中 ' + (t.progress || 0) + '%',
      paused: '已暂停', done: '已完成', failed: '失败', cancelled: '已取消'
    };
    return m[t.status] || t.status;
  }

  function mgUnfinishedHead() {
    return '<div class="mg-list-head">' +
      '<span class="mg-list-actions">' +
      '<button type="button" class="btn" data-act="start_all">全部开始</button>' +
      '<button type="button" class="btn" data-act="pause_all">全部暂停</button>' +
      '</span></div>';
  }

  function mgBatchStatusWord(b) {
    if (b.status === 'running') return '进行中';
    if (b.status === 'done') return '已完成';
    if (b.status === 'failed') return '有失败';
    if (b.status === 'paused') return '已暂停';
    if (b.status === 'empty') return '空批次';
    return '待开始';
  }

  function mgSingleCard(t, record) {
    var failed = t.status === 'failed';
    var pct = t.status === 'done' ? 100 : (t.progress || 0);
    var canStart = ['pending', 'paused', 'failed', 'cancelled'].indexOf(t.status) >= 0;
    var canPause = t.status === 'queued' || t.status === 'running';
    var canEdit = !record && ['pending', 'paused', 'failed', 'cancelled'].indexOf(t.status) >= 0;
    return '<li class="mg-task" data-id="' + t.id + '">' +
      '<div class="mg-task-top">' +
      '<span class="mg-task-name" title="' + esc(t.output_path) + '">' + esc(t.name) + '</span>' +
      '<span class="mg-task-status mg-st-' + t.status + '">' +
      (record ? '已完成' : esc(mgStatusWord(t))) + '</span>' +
      '</div>' +
      '<div class="mg-bar' + (failed ? ' mg-bar-failed' : '') + '">' +
      '<span style="width:' + (failed ? 100 : pct) + '%"></span></div>' +
      '<div class="mg-task-meta"><span>' + t.files.length + ' 个文件 · ' +
      (t.tracks || []).length + ' 条音轨' +
      (t.duration ? ' · 耗时 ' + fmtDur(t.duration) : '') +
      (record ? ' · ' + fmtTime(t.created_at) : '') + '</span></div>' +
      '<div class="mg-task-sub">' + esc(t.message || t.stage || '') + '</div>' +
      '<div class="mg-task-ops">' +
      '<button class="btn primary" data-op="start" data-id="' + t.id + '" style="' +
      (canStart ? '' : 'display:none') + '">开始</button>' +
      '<button class="btn" data-op="pause" data-id="' + t.id + '" style="' +
      (canPause ? '' : 'display:none') + '">暂停</button>' +
      (record ? '' : '<button class="btn" data-op="edit" data-id="' + t.id + '" style="' +
        (canEdit ? '' : 'display:none') + '">编辑</button>') +
      '<button class="btn danger" data-op="del" data-id="' + t.id + '">' +
      (record ? '删除记录' : '删除') + '</button>' +
      '</div></li>';
  }

  function mgBatchCard(b) {
    var expanded = MG.expandedBatch === b.id;
    var pct = b.total ? Math.round(b.done / b.total * 100) : 0;
    var canStart = b.status !== 'done' && b.status !== 'empty' && b.status !== 'running';
    var canPause = b.running > 0;
    return '<li class="mg-task mg-batch" data-bid="' + b.id + '">' +
      '<div class="mg-task-top" title="双击展开/收起子任务">' +
      '<span class="mg-task-name" title="' + esc(b.picture_dir) + '">' + esc(b.name) +
      ' <span class="mg-batch-tag">批量</span></span>' +
      '<span class="mg-batch-count">' + b.done + '/' + b.total + ' 集</span>' +
      '<span class="mg-task-status mg-st-' + b.status + '">' +
      esc(mgBatchStatusWord(b)) + '</span>' +
      '</div>' +
      '<div class="mg-bar' + (b.failed ? ' mg-bar-failed' : '') + '">' +
      '<span style="width:' + (b.failed && !b.done ? 100 : pct) + '%"></span></div>' +
      '<div class="mg-task-meta"><span>' + b.total + ' 集 · ' +
      (b.sub_dirs || []).length + ' 个副音轨文件夹' +
      (b.failed ? ' · 失败 ' + b.failed : '') +
      (b.running ? ' · 运行 ' + b.running : '') +
      ' · ' + fmtTime(b.created_at) + '</span></div>' +
      '<div class="mg-task-sub">' + esc(b.output_dir) + '</div>' +
      '<div class="mg-task-ops">' +
      '<button class="btn primary" data-bop="start" data-bid="' + b.id + '" style="' +
      (canStart ? '' : 'display:none') + '">全部开始</button>' +
      '<button class="btn" data-bop="pause" data-bid="' + b.id + '" style="' +
      (canPause ? '' : 'display:none') + '">全部暂停</button>' +
      '<button class="btn" data-bop="order" data-bid="' + b.id + '">音轨排序</button>' +
      '<button class="btn danger" data-bop="del" data-bid="' + b.id + '">删除批次</button>' +
      '</div>' +
      (expanded ? mgBatchTasksHtml(b) : '') +
      '</li>';
  }

  function mgBatchTasksHtml(b) {
    var pack = MG.batchTasks[b.id];
    if (!pack) return '<div class="mg-subtasks"><div class="mg-subtip">正在加载…</div></div>';
    var tasks = pack.tasks || [];
    var h = '<div class="mg-subtasks">';
    if (!tasks.length) {
      h += '<div class="mg-subtip">没有子任务</div>';
    } else {
      tasks.forEach(function (t) {
        var pct = t.status === 'done' ? 100 : (t.progress || 0);
        var canStart = ['pending', 'paused', 'failed', 'cancelled'].indexOf(t.status) >= 0;
        var canPause = t.status === 'queued' || t.status === 'running';
        h += '<div class="mg-subtask" data-id="' + t.id + '">' +
          '<span class="mg-sub-name" title="' + esc(t.output_path) + '">' + esc(t.name) + '</span>' +
          '<span class="mg-task-status mg-st-' + t.status + '">' + esc(mgStatusWord(t)) + '</span>' +
          '<button class="btn" data-sop="start" data-id="' + t.id + '" style="' +
          (canStart ? '' : 'display:none') + '">开始</button>' +
          '<button class="btn" data-sop="pause" data-id="' + t.id + '" style="' +
          (canPause ? '' : 'display:none') + '">暂停</button>' +
          '<button class="btn danger" data-sop="del" data-id="' + t.id + '">删除</button>' +
          '<div class="mg-subbar"><span style="width:' + pct + '%"></span></div>' +
          '</div>';
      });
    }
    h += '</div>';
    return h;
  }

  function mgSortedItems(kind) {
    var items = [];
    if (kind === 'unfinished') {
      MG.batches.forEach(function (b) {
        if (b.status !== 'done' && b.status !== 'empty') items.push({ kind: 'batch', t: b });
      });
      MG.tasks.forEach(function (t) {
        if (t.status !== 'done') items.push({ kind: 'task', t: t });
      });
    } else {
      MG.batches.forEach(function (b) {
        if (b.status === 'done') items.push({ kind: 'batch', t: b });
      });
      MG.tasks.forEach(function (t) {
        if (t.status === 'done') items.push({ kind: 'task', t: t });
      });
    }
    items.sort(function (a, b) { return (b.t.created_at || 0) - (a.t.created_at || 0); });
    return items;
  }

  function mgListHtml(kind) {
    var items = mgSortedItems(kind);
    if (!items.length) {
      if (kind === 'unfinished') {
        return '<div class="mg-empty"><div class="mg-empty-icon">📋</div>' +
          '<div class="mg-empty-title">暂无合并音轨任务</div>' +
          '<div class="mg-empty-sub">点右下角「添加任务」或「批量添加」创建任务</div></div>';
      }
      return '<div class="mg-empty"><div class="mg-empty-icon">📄</div>' +
        '<div class="mg-empty-title">暂无合并记录</div>' +
        '<div class="mg-empty-sub">任务完成后会出现在这里，保留全部记录</div></div>';
    }
    var h = '<ul class="mg-tasks">';
    items.forEach(function (it) {
      if (it.kind === 'batch') h += mgBatchCard(it.t);
      else h += mgSingleCard(it.t, kind === 'records');
    });
    h += '</ul>';
    return h;
  }

  function mgUnfinishedList() { return mgListHtml('unfinished'); }
  function mgListBodyHtml() { return MG.tab === 'unfinished' ? mgUnfinishedList() : mgListHtml('records'); }
  function mgScrollWrap(inner) { return '<div class="mg-list-scroll" id="mgListScroll">' + inner + '</div>'; }
  function mgUnfinishedHtml() { return mgUnfinishedHead() + mgScrollWrap(mgUnfinishedList()); }
  function mgRecordsHtml() { return mgScrollWrap(mgListHtml('records')); }

  function mgBind(body) {
    body.querySelectorAll('[data-tab]').forEach(function (b) {
      b.onclick = function () {
        MG.tab = b.getAttribute('data-tab');
        mgRender();
        if (MG.tab === 'records') mgPollOnce();
      };
    });
    body.querySelectorAll('[data-act]').forEach(function (b) {
      b.onclick = function () {
        var act = b.getAttribute('data-act');
        var p = act === 'start_all' ? api('/start_all', {}) : api('/pause_all', {});
        p.then(function (d) {
          toast(act === 'start_all'
            ? ('已开始 ' + (d.started || 0) + ' 个任务')
            : ('已暂停 ' + (d.paused || 0) + ' 个任务'), 'success');
          mgPollOnce();
        }).catch(function (e) { toast('操作失败：' + e.message, 'danger'); });
      };
    });
    // 批次卡片：整个区域双击展开/收起（按钮除外）
    body.querySelectorAll('.mg-batch').forEach(function (li) {
      var bid = Number(li.getAttribute('data-bid'));
      li.addEventListener('dblclick', function (ev) {
        if (ev.target && ev.target.closest && ev.target.closest('button')) return;
        ev.preventDefault();
        mgToggleBatch(bid);
      });
    });
    body.querySelectorAll('[data-bop]').forEach(function (b) {
      b.onclick = function () {
        var bid = Number(b.getAttribute('data-bid'));
        var op = b.getAttribute('data-bop');
        if (op === 'start') {
          api('/batches/' + bid + '/start', {}).then(function (d) {
            toast('已开始 ' + (d.started || 0) + ' 集', 'success');
            mgPollOnce();
          }).catch(function (e) { toast('开始失败：' + e.message, 'danger'); });
        } else if (op === 'pause') {
          api('/batches/' + bid + '/pause', {}).then(function (d) {
            toast('已暂停 ' + (d.paused || 0) + ' 集', 'success');
            mgPollOnce();
          }).catch(function (e) { toast('暂停失败：' + e.message, 'danger'); });
        } else if (op === 'order') {
          var batch = MG.batches.filter(function (x) { return x.id === bid; })[0];
          if (batch) mgOpenOrder(batch);
        } else if (op === 'del') {
          confirmAction('删除整个批次？未完成的子任务会删除记录和半成品，已完成的视频文件会保留。', {
            title: '删除批次', okText: '删除', okCls: 'danger'
          }).then(function (ok) {
            if (!ok) return;
            api('/batches/' + bid, undefined, 'DELETE').then(function () {
              if (MG.expandedBatch === bid) MG.expandedBatch = null;
              delete MG.batchTasks[bid];
              mgPollOnce();
            }).catch(function (e) { toast('删除失败：' + e.message, 'danger'); });
          });
        }
      };
    });
    body.querySelectorAll('[data-sop]').forEach(function (b) {
      b.onclick = function () {
        var id = Number(b.getAttribute('data-id'));
        var op = b.getAttribute('data-sop');
        if (op === 'start') {
          api('/tasks/' + id + '/start', {}).then(function () { mgPollOnce(); })
            .catch(function (e) { toast('开始失败：' + e.message, 'danger'); });
        } else if (op === 'pause') {
          api('/tasks/' + id + '/pause', {}).then(function () { mgPollOnce(); })
            .catch(function (e) { toast('暂停失败：' + e.message, 'danger'); });
        } else if (op === 'del') {
          confirmAction('删除这一集的合并任务？未完成的会删除半成品，已完成的视频文件保留。', {
            title: '删除子任务', okText: '删除', okCls: 'danger'
          }).then(function (ok) {
            if (!ok) return;
            api('/tasks/' + id, undefined, 'DELETE').then(function () { mgPollOnce(); })
              .catch(function (e) { toast('删除失败：' + e.message, 'danger'); });
          });
        }
      };
    });
    body.querySelectorAll('[data-op]').forEach(function (b) {
      b.onclick = function () {
        var id = Number(b.getAttribute('data-id'));
        var op = b.getAttribute('data-op');
        if (op === 'start') {
          api('/tasks/' + id + '/start', {}).then(function () { mgPollOnce(); })
            .catch(function (e) { toast('开始失败：' + e.message, 'danger'); });
        } else if (op === 'pause') {
          api('/tasks/' + id + '/pause', {}).then(function () { mgPollOnce(); })
            .catch(function (e) { toast('暂停失败：' + e.message, 'danger'); });
        } else if (op === 'edit') {
          var t = MG.tasks.filter(function (x) { return x.id === id; })[0];
          if (t) mgOpenEdit(t);
        } else if (op === 'del') {
          var delRecord = b.textContent.indexOf('记录') >= 0;
          var tip = delRecord
            ? '只删除这条记录，已生成的视频文件会保留。'
            : '删除任务？会同时删除未完成的半成品文件和任务记录。';
          confirmAction(tip, {
            title: delRecord ? '删除记录' : '删除任务',
            okText: '删除', okCls: 'danger'
          }).then(function (ok) {
            if (!ok) return;
            api('/tasks/' + id, undefined, 'DELETE').then(function () { mgPollOnce(); })
              .catch(function (e) { toast('删除失败：' + e.message, 'danger'); });
          });
        }
      };
    });
  }

  function mgBindFoot(foot) {
    var add = $('mgAddTaskBtn');
    if (add) add.onclick = function () { mgOpenEdit(null); };
    var badd = $('mgBatchAddBtn');
    if (badd) badd.onclick = openBatchModal;
    var cl = $('mgClearBtn');
    if (cl) cl.onclick = function () {
      confirmAction('清空全部单任务合并记录？只删记录，不删已生成的视频文件；批次记录请在批次卡片上删除。', {
        title: '清空全部记录', okText: '清空', okCls: 'danger'
      }).then(function (ok) {
        if (!ok) return;
        api('/clear', {}).then(function (d) {
          toast('已清空 ' + (d.cleared || 0) + ' 条记录', 'success');
          mgPollOnce();
        }).catch(function (e) { toast('清空失败：' + e.message, 'danger'); });
      });
    };
  }

  // ---------------- 轮询 ----------------

  function mgStartPoll() {
    mgStopPoll();
    MG.timer = setInterval(function () {
      if (!MG.opened) return;
      mgPollOnce();
    }, 1000);
  }

  function mgStopPoll() {
    if (MG.timer) { clearInterval(MG.timer); MG.timer = null; }
  }

  function mgPollOnce() {
    if (MG.polling) return;
    MG.polling = true;
    var jobs = [
      api('/tasks').then(function (d) { MG.tasks = d.tasks || []; }),
      api('/batches').then(function (d) { MG.batches = d.batches || []; })
    ];
    Promise.all(jobs).then(function () {
      if (!MG.opened) return null;
      if (!MG.expandedBatch) return null;
      return mgFetchBatchTasks(MG.expandedBatch, 0, false).catch(function () {});
    }).then(function () {
      if (!MG.opened) return;
      // 结构/状态没变时只改进度，避免每秒重建上千条 DOM
      var sig = mgStateSignature();
      if (sig !== MG.lastListSig) {
        MG.lastListSig = sig;
        mgRefreshList();
      } else {
        mgPatchProgress();
      }
    }).catch(function () {}).then(function () { MG.polling = false; });
  }

  function mgStateSignature() {
    // 只看结构（任务/批次增删、展开状态），状态和进度变化走增量更新，避免重绘导致滚动跳回
    var p = [MG.tab, MG.expandedBatch || 0];
    MG.batches.forEach(function (b) {
      p.push('b' + b.id + ':' + ((b.status === 'done' || b.status === 'empty') ? 'x' : 'a'));
    });
    MG.tasks.forEach(function (t) {
      p.push('t' + t.id + ':' + (t.status === 'done' ? 'x' : 'a'));
    });
    var pack = MG.batchTasks[MG.expandedBatch];
    if (pack) (pack.tasks || []).forEach(function (t) { p.push(t.id); });
    return p.join('|');
  }

  function mgPatchProgress() {
    var body = $('mergeBody');
    if (!body) return;
    var list = body.querySelector('.mg-tasks');
    if (!list) return;
    MG.batches.forEach(function (b) {
      var li = list.querySelector('.mg-batch[data-bid="' + b.id + '"]');
      if (!li) return;
      var top = li.querySelector('.mg-task-top');
      var st = top ? top.querySelector('.mg-task-status') : null;
      if (st) {
        st.className = 'mg-task-status mg-st-' + b.status;
        st.textContent = mgBatchStatusWord(b);
      }
      var cnt = li.querySelector('.mg-batch-count');
      if (cnt) cnt.textContent = b.done + '/' + b.total + ' 集';
      var bar = li.querySelector('.mg-bar > span');
      if (bar) {
        var pct = b.total ? Math.round(b.done / b.total * 100) : 0;
        bar.style.width = (b.failed && !b.done ? 100 : pct) + '%';
      }
      var meta = li.querySelector('.mg-task-meta > span');
      if (meta) {
        meta.textContent = b.total + ' 集 · ' + (b.sub_dirs || []).length +
          ' 个副音轨文件夹' +
          (b.failed ? ' · 失败 ' + b.failed : '') +
          (b.running ? ' · 运行 ' + b.running : '') +
          ' · ' + fmtTime(b.created_at);
      }
      var canStart = b.status !== 'done' && b.status !== 'empty' && b.status !== 'running';
      var canPause = b.running > 0;
      li.querySelectorAll('[data-bop="start"]').forEach(function (el) {
        el.style.display = canStart ? '' : 'none';
      });
      li.querySelectorAll('[data-bop="pause"]').forEach(function (el) {
        el.style.display = canPause ? '' : 'none';
      });
      var pack = MG.batchTasks[b.id];
      if (MG.expandedBatch !== b.id || !pack) return;
      (pack.tasks || []).forEach(function (t) {
        var row = li.querySelector('.mg-subtask[data-id="' + t.id + '"]');
        if (!row) return;
        var sst = row.querySelector('.mg-task-status');
        if (sst) {
          sst.className = 'mg-task-status mg-st-' + t.status;
          sst.textContent = mgStatusWord(t);
        }
        var sb = row.querySelector('.mg-subbar > span');
        if (sb) sb.style.width = (t.status === 'done' ? 100 : (t.progress || 0)) + '%';
        var cs = ['pending', 'paused', 'failed', 'cancelled'].indexOf(t.status) >= 0;
        var cp = t.status === 'queued' || t.status === 'running';
        var bStart = row.querySelector('[data-sop="start"]');
        if (bStart) bStart.style.display = cs ? '' : 'none';
        var bPause = row.querySelector('[data-sop="pause"]');
        if (bPause) bPause.style.display = cp ? '' : 'none';
      });
    });
    MG.tasks.forEach(function (t) {
      var li = list.querySelector('li.mg-task[data-id="' + t.id + '"]:not(.mg-batch)');
      if (!li) return;
      var top = li.querySelector('.mg-task-top');
      var st = top ? top.querySelector('.mg-task-status') : null;
      if (st && t.status !== 'done') {
        st.className = 'mg-task-status mg-st-' + t.status;
        st.textContent = mgStatusWord(t);
      }
      var bar = li.querySelector('.mg-bar > span');
      if (bar) bar.style.width = (t.status === 'done' ? 100 : (t.progress || 0)) + '%';
      var sub = li.querySelector('.mg-task-sub');
      if (sub) sub.textContent = t.message || t.stage || '';
      var cs = ['pending', 'paused', 'failed', 'cancelled'].indexOf(t.status) >= 0;
      var cp = t.status === 'queued' || t.status === 'running';
      var bStart = li.querySelector('[data-op="start"]');
      if (bStart) bStart.style.display = cs ? '' : 'none';
      var bPause = li.querySelector('[data-op="pause"]');
      if (bPause) bPause.style.display = cp ? '' : 'none';
      var bEdit = li.querySelector('[data-op="edit"]');
      if (bEdit) bEdit.style.display = cs ? '' : 'none';
    });
  }

  function mgRefreshList() {
    var body = $('mergeBody');
    if (!body) return;
    var old = body.querySelector('.mg-list-scroll');
    var sc = old ? old.scrollTop : 0;
    var tabsEl = body.querySelector('.mg-tabs');
    var tabsHtml = tabsEl ? tabsEl.outerHTML : '';
    var headHtml = MG.tab === 'unfinished' ? mgUnfinishedHead() : '';
    body.innerHTML = tabsHtml + headHtml + mgScrollWrap(mgListBodyHtml());
    mgBind(body);
    var ns = body.querySelector('.mg-list-scroll');
    if (ns) {
      ns.scrollTop = sc;
      requestAnimationFrame(function () {
        var el = body.querySelector('.mg-list-scroll');
        if (el) el.scrollTop = sc;
      });
    }
    mgBindFoot($('mergeFoot'));
    MG.lastListSig = mgStateSignature();
  }

  function mgFetchBatchTasks(bid, offset, append) {
    // limit=0：一次返回全部子任务，不再分页「加载更多」
    return api('/batches/' + bid + '/tasks?offset=0&limit=0')
      .then(function (d) {
        MG.batchTasks[bid] = { tasks: d.tasks || [], total: d.total || 0 };
        return d;
      });
  }

  function mgLoadBatchTasks(bid, offset) {
    offset = offset || 0;
    return mgFetchBatchTasks(bid, offset, offset > 0)
      .then(function () { if (MG.expandedBatch === bid) mgRefreshList(); })
      .catch(function (e) { toast('加载子任务失败：' + e.message, 'danger'); });
  }

  function mgToggleBatch(bid) {
    if (MG.expandedBatch === bid) {
      MG.expandedBatch = null;
      mgRefreshList();
      return;
    }
    MG.expandedBatch = bid;
    MG.batchTasks[bid] = null;
    mgRefreshList();
    mgLoadBatchTasks(bid, 0);
  }

  // ---------------- 添加 / 编辑弹窗（田字型） ----------------

  function mgDraftFiles() {
    var d = MG.draft;
    var arr = [];
    if (d.picFile) arr.push(d.picFile);
    (d.audioFiles || []).forEach(function (f) { arr.push(f); });
    return arr;
  }

  function mgOpenEdit(task) {
    MG.editing = task ? task.id : null;
    if (task) {
      var files = (task.files || []).map(function (f) { return Object.assign({}, f); });
      var p = task.picture_index || 0;
      var picFile = files[p] || null;
      var audioFiles = files.filter(function (_, i) { return i !== p; });
      // 旧文件索引 → 新索引（0 = 主画面，1.. = 副音轨）
      var map = {};
      var ni = 1;
      files.forEach(function (f, i) {
        if (i === p) map[i] = 0;
        else map[i] = ni++;
      });
      var tracks = (task.tracks || []).map(function (t) {
        var nf = (map[t.f] !== undefined) ? map[t.f] : 0;
        return { f: nf, a: t.a, title: t.title, language: t.language };
      });
      MG.draft = {
        picFile: picFile,
        audioFiles: audioFiles,
        tracks: tracks,
        outDir: dirname(task.output_path),
        outName: basename(task.output_path),
        mismatch: true
      };
    } else {
      MG.draft = { picFile: null, audioFiles: [], tracks: [], outDir: '', outName: '', mismatch: true };
    }
    var m = $('mergeEditModal');
    if (!m) return;
    $('mgEditTitle').textContent = task ? '编辑任务' : '添加任务';
    $('mgEditSave').textContent = task ? '保存' : '添加任务';
    mgRenderEdit();
    m.classList.add('active');
    if (typeof bringFloatFront === 'function') bringFloatFront(m);
  }

  function mgCloseEdit() {
    var m = $('mergeEditModal');
    if (m) m.classList.remove('active');
    MG.editing = null;
  }

  function mgMarkTrackPaths() {
    var files = mgDraftFiles();
    (MG.draft.tracks || []).forEach(function (t) {
      if (!t._path) t._path = (files[t.f] || {}).path || '';
    });
  }

  function mgRebuildTracks() {
    var d = MG.draft;
    var files = mgDraftFiles();
    var old = {};
    (d.tracks || []).forEach(function (t) {
      var p = t._path || ((files[t.f] || {}).path);
      if (p) old[p + '#' + t.a] = t;
    });
    var tracks = [];
    files.forEach(function (f, fi) {
      (f.audios || []).forEach(function (a, ai) {
        var o = old[f.path + '#' + ai];
        tracks.push({
          f: fi, a: ai,
          title: (o && o.title) || f.title || ('音轨 ' + (ai + 1)),
          language: (o && o.language) || f.language || 'und',
          _path: f.path
        });
      });
    });
    d.tracks = tracks;
  }

  function mgRenderEdit() {
    var body = $('mgEditBody');
    if (!body) return;
    var d = MG.draft;
    var pic = d.picFile || null;
    var audioFiles = d.audioFiles || [];
    var allFiles = mgDraftFiles();

    var picHtml = pic
      ? '<div class="mg-file-card">' +
        '<div class="mg-file-info">' +
        '<div class="mg-file-name" title="' + esc(pic.path) + '">' + esc(pic.name) + '</div>' +
        '<div class="mg-file-meta">' + (pic.video ? pic.video.width + '×' + pic.video.height : '无视频') +
        ' · ' + fmtDur(pic.duration) + ' · ' + (pic.audios || []).length + ' 条音轨</div>' +
        '</div>' +
        '<button type="button" class="btn danger mg-file-change" id="mgPickPic">更换</button>' +
        '</div>'
      : '<div class="mg-file-empty"><span>还没有选择主画面</span>' +
        '<button type="button" class="btn primary" id="mgPickPic">选择主画面文件</button></div>';

    var audioHtml = '';
    if (!audioFiles.length) {
      audioHtml = '<div class="mg-file-empty"><span>还没有添加副音轨文件</span>' +
        '<button type="button" class="btn primary" id="mgAddAudioEmpty">添加副音轨文件</button></div>';
    } else {
      audioHtml = '<ul class="mg-file-list">';
      audioFiles.forEach(function (f, i) {
        audioHtml += '<li class="mg-file-card">' +
          '<div class="mg-file-info">' +
          '<div class="mg-file-name" title="' + esc(f.path) + '">' + esc(f.name) + '</div>' +
          '<div class="mg-file-meta">' + (f.video ? f.video.width + '×' + f.video.height : '无视频') +
          ' · ' + fmtDur(f.duration) + ' · ' + (f.audios || []).length + ' 条音轨</div>' +
          '</div>' +
          '<button type="button" class="btn danger mg-file-change" data-rmfile="' + i + '">删除</button>' +
          '</li>';
      });
      audioHtml += '</ul>';
    }

    var tracksHtml = '';
    if (!d.tracks.length) {
      tracksHtml = '<div class="mg-file-empty"><span>选择文件后，这里显示最终音轨顺序</span></div>';
    } else {
      tracksHtml = '<ul class="mg-track-list" id="mgTrackList">';
      d.tracks.forEach(function (t, i) {
        var f = allFiles[t.f] || { name: '?' };
        tracksHtml += '<li class="mg-track" draggable="true" data-i="' + i + '">' +
          '<span class="mg-grip">⋮⋮</span>' +
          '<span class="mg-idx' + (i === 0 ? ' def' : '') + '">' + (i === 0 ? '默认' : i + 1) + '</span>' +
          '<span class="mg-track-src" title="' + esc(f.name) + '">' + esc(f.name) + '</span>' +
          '<input class="mg-input" data-tk="title" data-i="' + i + '" data-history-kind="ui:merge_track_title" value="' + esc(t.title) + '" placeholder="音轨名">' +
          '<button type="button" class="mg-del" data-rmtrack="' + i + '" title="移除音轨">×</button>' +
          '</li>';
      });
      tracksHtml += '</ul>';
    }

    body.innerHTML =
      '<div class="mg-quad">' +
      '<div class="mg-q mg-q-tl"><div class="mg-q-title">主画面文件</div>' +
      '<div class="mg-q-body">' + picHtml + '</div></div>' +
      '<div class="mg-q mg-q-tr"><div class="mg-q-title">副音轨文件' +
      '<button type="button" class="btn primary" id="mgAddAudio" style="margin-left:auto;padding:2px 10px;font-size:12px">添加</button></div>' +
      '<div class="mg-q-body">' + audioHtml + '</div></div>' +
      '<div class="mg-q mg-q-bl"><div class="mg-q-title">音轨排序 <span>第一条为默认音轨</span></div>' +
      '<div class="mg-q-body">' + tracksHtml + '</div></div>' +
      '<div class="mg-q mg-q-br"><div class="mg-q-title">输出设置</div>' +
      '<div class="mg-q-body mg-set-body">' +
      '<div class="tr-field"><label>输出目录</label><div class="tr-path">' +
      '<input id="mgEditDir" class="tr-input tr-dir-input" value="' + esc(d.outDir) + '">' +
      '<button type="button" class="btn" id="mgEditPickDir">选择</button></div></div>' +
      '<div class="tr-field"><label>文件名</label>' +
      '<input id="mgEditName" class="tr-input" value="' + esc(d.outName) + '" placeholder="留空自动"></div>' +
      '<label class="mg-check mg-check-bottom"><input type="checkbox" id="mgEditMismatch"' + (d.mismatch ? ' checked' : '') + '> 忽略时长差异</label>' +
      '</div></div>' +
      '</div>';

    mgBindEdit(body);
  }

  function mgBindEdit(body) {
    var d = MG.draft;
    var pickPic = $('mgPickPic');
    if (pickPic) pickPic.onclick = function () {
      if (typeof pickNasPath !== 'function') { toast('本地文件选择器不可用', 'danger'); return; }
      pickNasPath({
        mode: 'files', okText: '选择', title: '选择主画面文件',
        fileOnly: true, single: true,
        onPick: function (arr) {
          var f = (arr || []).filter(function (x) { return x && !x.is_dir && VIDEO_RX.test(x.name); })[0];
          if (!f) { toast('请选择一个视频文件', 'danger'); return; }
          api('/probe?path=' + encodeURIComponent(f.path)).then(function (info) {
            if (!info.video) { toast('该文件没有视频画面，不能作为主画面', 'danger'); return; }
            info.title = info.suggest_title || '';
            info.language = info.suggest_language || 'und';
            mgMarkTrackPaths();
            d.picFile = info;
            mgRebuildTracks();
            mgRenderEdit();
          }).catch(function (e) { toast('读取失败：' + e.message, 'danger'); });
        }
      });
    };

    var addAudio = function () {
      if (typeof pickNasPath !== 'function') { toast('本地文件选择器不可用', 'danger'); return; }
      pickNasPath({
        mode: 'files', okText: '添加', title: '选择副音轨文件',
        fileOnly: true,
        onPick: function (arr) {
          var picked = (arr || []).filter(function (x) { return x && !x.is_dir && VIDEO_RX.test(x.name); });
          picked = picked.filter(function (x) { return x.path !== (d.picFile || {}).path; });
          var exist = {};
          mgDraftFiles().forEach(function (f) { exist[f.path] = 1; });
          picked = picked.filter(function (x) { return !exist[x.path]; });
          if (!picked.length) { toast('没有可添加的文件', 'info'); return; }
          var room = MAX_FILES - mgDraftFiles().length;
          if (room <= 0) { toast('最多 ' + MAX_FILES + ' 个文件', 'danger'); return; }
          picked = picked.slice(0, room);
          toast('正在读取文件信息…', 'info');
          Promise.all(picked.map(function (x) {
            return api('/probe?path=' + encodeURIComponent(x.path)).then(function (info) {
              info.title = info.suggest_title || '';
              info.language = info.suggest_language || 'und';
              return info;
            }, function (e) {
              toast('读取失败：' + x.name + '（' + e.message + '）', 'danger');
              return null;
            });
          })).then(function (list) {
            list.forEach(function (info) {
              if (!info) return;
              if (!(info.audios || []).length) {
                toast(info.name + ' 没有音轨，已跳过', 'warning');
                return;
              }
              d.audioFiles.push(info);
            });
            mgRebuildTracks();            if (!d.outDir && d.picFile) d.outDir = dirname(d.picFile.path);
            mgRenderEdit();
          });
        }
      });
    };
    ['mgAddAudio', 'mgAddAudioEmpty'].forEach(function (_aid) {
      var _ab = $(_aid);
      if (_ab) _ab.onclick = addAudio;
    });

    body.querySelectorAll('[data-rmfile]').forEach(function (b) {
      b.onclick = function () {
        var i = Number(b.getAttribute('data-rmfile'));
        mgMarkTrackPaths();
        d.audioFiles.splice(i, 1);
        mgRebuildTracks();
        mgRenderEdit();
      };
    });

    body.querySelectorAll('[data-rmtrack]').forEach(function (b) {
      b.onclick = function () {
        var i = Number(b.getAttribute('data-rmtrack'));
        d.tracks.splice(i, 1);
        mgRenderEdit();
      };
    });

    body.querySelectorAll('input[data-tk]').forEach(function (inp) {
      inp.oninput = function () {
        var i = Number(inp.getAttribute('data-i'));
        var k = inp.getAttribute('data-tk');
        if (d.tracks[i]) d.tracks[i][k] = inp.value;
      };
    });

    var tl = $('mgTrackList');
    if (tl) {
      var dragFrom = -1;
      tl.querySelectorAll('.mg-track').forEach(function (li) {
        var i = Number(li.getAttribute('data-i'));
        li.addEventListener('dragstart', function (e) {
          dragFrom = i; li.classList.add('dragging');
          if (e.dataTransfer) e.dataTransfer.effectAllowed = 'move';
        });
        li.addEventListener('dragend', function () { dragFrom = -1; li.classList.remove('dragging'); });
        li.addEventListener('dragover', function (e) { e.preventDefault(); li.classList.add('dragover'); });
        li.addEventListener('dragleave', function () { li.classList.remove('dragover'); });
        li.addEventListener('drop', function (e) {
          e.preventDefault(); li.classList.remove('dragover');
          var to = Number(li.getAttribute('data-i'));
          if (dragFrom < 0 || dragFrom === to) return;
          var moved = d.tracks.splice(dragFrom, 1)[0];
          d.tracks.splice(to, 0, moved);
          mgRenderEdit();
        });
      });
    }

    var ed = $('mgEditDir');
    if (ed) ed.oninput = function () { d.outDir = ed.value; };
    var en = $('mgEditName');
    if (en) en.oninput = function () { d.outName = en.value; };
    var em = $('mgEditMismatch');
    if (em) em.onchange = function () { d.mismatch = em.checked; };
    var pd = $('mgEditPickDir');
    if (pd) pd.onclick = function () {
      if (typeof pickNasPath !== 'function') { toast('本地目录选择器不可用', 'danger'); return; }
      pickNasPath({
        mode: 'dir', okText: '选择', title: '选择输出目录',
        onPick: function (path) { d.outDir = path || ''; mgRenderEdit(); }
      });
    };
  }

  function mgSaveEdit() {
    var d = MG.draft;
    if (!d || !d.picFile) { toast('请选择主画面文件', 'danger'); return; }
    if (!d.picFile.video) { toast('主画面文件没有视频画面', 'danger'); return; }
    if (!d.audioFiles.length) { toast('至少需要 1 个副音轨文件', 'danger'); return; }
    if (!d.tracks.length) { toast('没有可用音轨', 'danger'); return; }
    var outDir = (d.outDir || '').trim() || dirname(d.picFile.path);
    var outName = (d.outName || '').trim();
    if (!outName) {
      outName = basename(d.picFile.name).replace(/\.[^.]+$/, '') + ' - 多音轨.mkv';
    }
    var files = [d.picFile].concat(d.audioFiles);
    var payload = {
      files: files.map(function (f) {
        return { path: f.path, title: f.title || '', language: f.language || '' };
      }),
      picture_index: 0,
      tracks: d.tracks.map(function (t) {
        return { f: t.f, a: t.a, title: t.title || '', language: t.language || '' };
      }),
      output_dir: outDir,
      output_name: outName,
      confirm_mismatch: !!d.mismatch
    };
    var btn = $('mgEditSave');
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    var req = MG.editing
      ? api('/tasks/' + MG.editing, payload, 'PUT')
      : api('/tasks', payload);
    req.then(function () {
      toast(MG.editing ? '任务已保存' : '任务已添加', 'success');
      btn.disabled = false;
      mgCloseEdit();
      MG.tab = 'unfinished';
      mgRender();
      mgPollOnce();
    }).catch(function (e) {
      var msg = e.message || '未知错误';
      if (msg.indexOf('时长不一致') >= 0) {
        // 时长校验失败：用项目统一确认弹窗提示，避免只闪一下 toast
        confirmAction(msg, {
          title: '文件时长不一致',
          okText: '知道了',
          hideCancel: true,
          tone: 'warn'
        });
      } else {
        toast('保存失败：' + msg, 'danger');
      }
      if (btn) { btn.disabled = false; btn.textContent = MG.editing ? '保存' : '添加任务'; }
    });
  }

  // ==================== 批量合并 ====================

  function mgSameDir(a, b) {
    a = String(a || '').replace(/\/+$/, '');
    b = String(b || '').replace(/\/+$/, '');
    return !!a && a === b;
  }

  var MG_LANG_NAMES = { chi: '中文', zho: '中文', eng: '英文', yue: '粤语', jpn: '日语', kor: '韩语', und: '未标注' };

  function mgLangOptions(selected) {
    var h = '';
    LANG_CODES.forEach(function (c) {
      h += '<option value="' + c + '"' + (c === selected ? ' selected' : '') + '>' +
        (MG_LANG_NAMES[c] || c) + '</option>';
    });
    // 预检自动识别出的非常用代码（如 tha）保留为选项，避免换成 select 后丢失
    if (selected && LANG_CODES.indexOf(selected) < 0) {
      h += '<option value="' + esc(selected) + '" selected>' + esc(selected) + '</option>';
    }
    return h;
  }

  // 语言选择统一用原生 select：下拉里只有选项，不出现浏览器历史记录
  function mgLangSelect(attrs, value, emptyLabel) {
    var v = String(value || '').trim();
    var h = '<select class="mg-input mg-lang" ' + attrs + '>';
    if (emptyLabel) {
      h += '<option value=""' + (v ? '' : ' selected') + '>' + esc(emptyLabel) + '</option>';
    }
    return h + mgLangOptions(v) + '</select>';
  }

  function mgCatLabel(c, batch) {
    if (c.source === 'pic') return '主画面 · 第 ' + (c.index + 1) + ' 音轨';
    var dirs = (batch && batch.sub_dirs) || (MB.subs || []).map(function (s) { return s.dir; });
    var d = dirs[c.index] || '';
    return '副音轨 · ' + (basename(d) || ('文件夹 ' + (c.index + 1)));
  }

  function openBatchModal() {
    MB = {
      picDir: '', subs: [], outDir: '', mismatch: true, categories: null,
      scanTimer: null, scanJob: null, scanResult: null, scanStatus: '',
      scanReady: false, scanning: false, scanProgress: null
    };
    mgRenderBatch();
    var m = $('mergeBatchModal');
    if (!m) return;
    m.classList.add('active');
    if (typeof bringFloatFront === 'function') bringFloatFront(m);
  }

  function closeBatchModal() {
    var m = $('mergeBatchModal');
    if (m) m.classList.remove('active');
  }

  function mgRenderBatch() {
    var body = $('mgBatchBody');
    if (!body) return;
    var pic = MB.picDir
      ? '<div class="mg-file-card"><div class="mg-file-info">' +
        '<div class="mg-file-name" title="' + esc(MB.picDir) + '">' + esc(basename(MB.picDir)) + '</div>' +
        '<div class="mg-file-meta">' + esc(MB.picDir) + '</div></div>' +
        '<button type="button" class="btn danger mg-file-change" id="mgBatchPickPic">更换</button></div>'
      : '<div class="mg-file-empty"><span>选择主画面所在的文件夹</span>' +
        '<button type="button" class="btn primary" id="mgBatchPickPic">选择主画面文件夹</button></div>';

    var subsHtml = '';
    if (!MB.subs.length) {
      subsHtml = '<div class="mg-file-empty"><span>还没有添加副音轨文件夹</span>' +
        '<button type="button" class="btn primary mg-add-sub" id="mgBatchAddSub">添加副音轨文件夹</button></div>';
    } else {
      subsHtml = '<ul class="mg-file-list">';
      MB.subs.forEach(function (s, i) {
        subsHtml += '<li class="mg-dir-row">' +
          '<div class="mg-dir-info"><div class="mg-dir-name" title="' + esc(s.dir) + '">' +
          esc(basename(s.dir)) + '</div><div class="mg-dir-path">' + esc(s.dir) + '</div></div>' +
          mgLangSelect('data-sublang="' + i + '"', s.lang, '自动识别') +
          '<button type="button" class="mg-del" data-rmsub="' + i + '" title="移除">×</button>' +
          '</li>';
      });
      subsHtml += '</ul>';
    }

    var catsHtml;
    if (!MB.categories) {
      catsHtml = '<div class="mg-file-empty"><span>预检通过后，这里显示音轨类别</span>' +
        '<small>每条音轨管全部集的文件，不是每集一条音轨</small></div>';
    } else {
      catsHtml = '<ul class="mg-cat-list" id="mgCatList">';
      MB.categories.forEach(function (c, i) {
        catsHtml += '<li class="mg-cat" data-ci="' + i + '">' +
          '<span class="mg-grip" draggable="true" title="拖动调整顺序">⋮⋮</span>' +
          '<span class="mg-idx' + (i === 0 ? ' def' : '') + '">' + (i === 0 ? '默认' : i + 1) + '</span>' +
          '<span class="mg-track-src" title="' + esc(mgCatLabel(c)) + '">' + esc(mgCatLabel(c)) + '</span>' +
          '<input class="mg-input mg-cat-title" data-cattitle="' + i + '" maxlength="80" value="' +
          esc(c.title || '') + '" placeholder="音轨名" title="修改后整批所有集的这条音轨都使用该名称">' +
          '<span class="mg-cat-lang">' + esc(c.lang) + '</span>' +
          '<span class="mg-cat-count">管 ' + c.count + ' 个文件</span>' +
          '</li>';
      });
      catsHtml += '</ul>';
      catsHtml += '<div class="mg-cat-tip">拖动左侧 ⋮⋮ 调整顺序，第一条为默认音轨；音轨名会批量应用到整批</div>';
    }

    body.innerHTML =
      '<div class="mg-quad">' +
      '<div class="mg-q mg-q-tl"><div class="mg-q-title">主画面文件夹</div>' +
      '<div class="mg-q-body">' + pic + '</div></div>' +
      '<div class="mg-q mg-q-tr"><div class="mg-q-title">副音轨文件夹' +
      '<button type="button" class="btn primary mg-add-sub" id="mgBatchAddSubTop"' +
      ' style="margin-left:auto;padding:2px 10px;font-size:12px">添加</button></div>' +
      '<div class="mg-q-body">' + subsHtml + '</div></div>' +
      '<div class="mg-q mg-q-bl"><div class="mg-q-title">音轨类别 <span>每条音轨管 N 个文件</span></div>' +
      '<div class="mg-q-body">' + catsHtml + '</div></div>' +
      '<div class="mg-q mg-q-br"><div class="mg-q-title">输出设置</div>' +
      '<div class="mg-q-body mg-set-body">' +
      '<div class="tr-field"><label>输出目录</label><div class="tr-path">' +
      '<input id="mgBatchDir" class="tr-input tr-dir-input" value="' + esc(MB.outDir) + '" readonly placeholder="不能与输入文件夹相同">' +
      '<button type="button" class="btn" id="mgBatchPickDir">选择</button></div></div>' +
      '<div class="mg-set-note">输出名为「主画面文件名.mkv」，同名直接覆盖</div>' +
      '<label class="mg-check mg-check-bottom"><input type="checkbox" id="mgBatchMismatch"' +
      (MB.mismatch ? ' checked' : '') + '> 忽略时长差异</label>' +
      '</div></div>' +
      '</div>';

    mgBindBatch(body);
    mgBindCatSort();
    mgRefreshBatchFoot();
  }

  // 音轨类别拖拽排序 + 音轨名批量编辑
  function mgBindCatSort() {
    var list = $('mgCatList');
    if (!list || !MB.categories) return;
    var from = -1;
    list.querySelectorAll('.mg-cat').forEach(function (li) {
      var i = Number(li.getAttribute('data-ci'));
      var grip = li.querySelector('.mg-grip');
      if (grip) {
        grip.addEventListener('dragstart', function (e) {
          from = i;
          li.classList.add('dragging');
          if (e.dataTransfer) {
            e.dataTransfer.effectAllowed = 'move';
            try { e.dataTransfer.setData('text/plain', String(i)); } catch (x) {}
          }
        });
        grip.addEventListener('dragend', function () {
          from = -1;
          li.classList.remove('dragging');
        });
      }
      li.addEventListener('dragover', function (e) {
        e.preventDefault();
        li.classList.add('dragover');
      });
      li.addEventListener('dragleave', function () { li.classList.remove('dragover'); });
      li.addEventListener('drop', function (e) {
        e.preventDefault();
        li.classList.remove('dragover');
        var to = Number(li.getAttribute('data-ci'));
        if (from < 0 || from === to) return;
        var moved = MB.categories.splice(from, 1)[0];
        MB.categories.splice(to, 0, moved);
        mgRenderBatch();
      });
      var inp = li.querySelector('[data-cattitle]');
      if (inp) {
        inp.addEventListener('input', function () {
          var idx = Number(inp.getAttribute('data-cattitle'));
          if (MB.categories[idx]) MB.categories[idx].title = inp.value;
        });
      }
    });
  }

  // 主弹窗底部按钮：预检通过后变「添加任务」
  function mgRefreshBatchFoot() {
    var bs = $('mgBatchScan');
    if (!bs) return;
    var ready = !!(MB.scanReady && MB.categories && MB.scanResult && MB.scanResult.ok);
    bs.textContent = ready ? '添加任务' : '开始预检';
    bs.disabled = false;
  }

  function mgResetScan() {
    MB.scanReady = false;
    MB.categories = null;
    MB.scanResult = null;
    MB.scanJob = null;
    MB.scanProgress = null;
  }

  function mgBindBatch(body) {
    var pp = $('mgBatchPickPic');
    if (pp) pp.onclick = function () {
      if (typeof pickNasPath !== 'function') { toast('本地目录选择器不可用', 'danger'); return; }
      pickNasPath({
        mode: 'dir', okText: '选择', title: '选择主画面文件夹', dirsOnly: true,
        onPick: function (path) {
          path = String(path || '');
          if (!path) return;
          if (MB.subs.some(function (s) { return mgSameDir(s.dir, path); }) ||
              mgSameDir(MB.outDir, path)) {
            toast('主画面文件夹不能与副音轨/输出文件夹相同', 'danger');
            return;
          }
          MB.picDir = path;
          mgResetScan();
          mgRenderBatch();
        }
      });
    };

    var addSub = function () {
      if (typeof pickNasPath !== 'function') { toast('本地目录选择器不可用', 'danger'); return; }
      pickNasPath({
        mode: 'dir', okText: '添加', title: '选择副音轨文件夹', dirsOnly: true,
        onPick: function (path) {
          path = String(path || '');
          if (!path) return;
          if (mgSameDir(path, MB.picDir) ||
              MB.subs.some(function (s) { return mgSameDir(s.dir, path); }) ||
              mgSameDir(path, MB.outDir)) {
            toast('该文件夹与主画面/其它副音轨/输出文件夹相同，已拒绝', 'danger');
            return;
          }
          MB.subs.push({ dir: path, lang: '' });
          mgResetScan();
          mgRenderBatch();
        }
      });
    };
    // 标题栏「添加」和空态「添加副音轨文件夹」是两个按钮，必须都绑定
    body.querySelectorAll('.mg-add-sub').forEach(function (b) {
      b.onclick = addSub;
    });

    body.querySelectorAll('[data-rmsub]').forEach(function (b) {
      b.onclick = function () {
        MB.subs.splice(Number(b.getAttribute('data-rmsub')), 1);
        mgResetScan();
        mgRenderBatch();
      };
    });
    body.querySelectorAll('[data-sublang]').forEach(function (inp) {
      inp.onchange = function () {
        var i = Number(inp.getAttribute('data-sublang'));
        if (MB.subs[i]) MB.subs[i].lang = inp.value.trim();
        mgResetScan();
        mgRenderBatch();
      };
    });

    var pd = $('mgBatchPickDir');
    if (pd) pd.onclick = function () {
      if (typeof pickNasPath !== 'function') { toast('本地目录选择器不可用', 'danger'); return; }
      pickNasPath({
        mode: 'dir', okText: '选择', title: '选择输出目录', dirsOnly: true,
        onPick: function (path) {
          path = String(path || '');
          if (!path) return;
          if (mgSameDir(path, MB.picDir) ||
              MB.subs.some(function (s) { return mgSameDir(s.dir, path); })) {
            toast('输出目录不能是主画面或副音轨文件夹本身', 'danger');
            return;
          }
          MB.outDir = path;
          mgRenderBatch();
        }
      });
    };

    var em = $('mgBatchMismatch');
    if (em) em.onchange = function () { MB.mismatch = em.checked; mgResetScan(); mgRenderBatch(); };
  }

  // -------- 预检 --------

  function mgStartScan() {
    if (!MB.picDir) { toast('请选择主画面文件夹', 'danger'); return; }
    if (!MB.subs.length) { toast('请至少添加 1 个副音轨文件夹', 'danger'); return; }
    if (!MB.outDir) { toast('请选择输出目录', 'danger'); return; }
    if (MB.subs.some(function (s) { return !s.dir; })) {
      toast('有副音轨文件夹未选择', 'danger'); return;
    }
    var ov = {};
    MB.subs.forEach(function (s, i) {
      if (String(s.lang || '').trim()) ov['sub:' + i] = String(s.lang).trim();
    });
    MB.scanReady = false;
    MB.categories = null;
    MB.scanResult = null;
    var scanBtn = $('mgBatchScan');
    if (scanBtn) { scanBtn.disabled = true; scanBtn.textContent = '预检中…'; }
    api('/batch/scan', {
      picture_dir: MB.picDir,
      sub_dirs: MB.subs.map(function (s) { return s.dir; }),
      ignore_mismatch: !!MB.mismatch,
      lang_overrides: ov
    }).then(function (d) {
      if (scanBtn) { scanBtn.disabled = false; scanBtn.textContent = '重新预检'; }
      MB.scanJob = d.job;
      MB.scanResult = null;
      MB.scanProgress = { status: 'running', phase: '扫描目录', total: 0, scanned: 0 };
      MB.scanning = true;
      openScanModal();
      mgPollScan();
    }).catch(function (e) {
      if (scanBtn) { scanBtn.disabled = false; scanBtn.textContent = '开始预检'; }
      toast('预检启动失败：' + e.message, 'danger');
    });
  }

  function openScanModal() {
    var m = $('mergeScanModal');
    if (!m) return;
    m.classList.add('active');
    if (typeof bringFloatFront === 'function') bringFloatFront(m);
    mgRenderScan();
  }

  function closeScanModal(keep) {
    if (MB.scanTimer) { clearTimeout(MB.scanTimer); MB.scanTimer = null; }
    if (!keep && MB.scanning && MB.scanJob) {
      api('/batch/scan/' + MB.scanJob + '/cancel', {}).catch(function () {});
    }
    MB.scanning = false;
    var m = $('mergeScanModal');
    if (m) m.classList.remove('active');
    mgRefreshBatchFoot();
  }

  function mgPollScan() {
    if (!MB.scanJob) return;
    api('/batch/scan/' + MB.scanJob).then(function (d) {
      MB.scanProgress = d;
      MB.scanStatus = d.status;
      if (d.status === 'running') {
        mgRenderScan();
        MB.scanTimer = setTimeout(mgPollScan, 700);
      } else {
        MB.scanning = false;
        MB.scanResult = d.result || null;
        if (d.ok && d.result) MB.categories = d.result.categories;
        mgRenderScan();
      }
    }).catch(function (e) {
      MB.scanning = false;
      MB.scanProgress = { status: 'error', error: e.message, phase: '预检失败' };
      mgRenderScan();
    });
  }

  function mgScanLines(arr, fn, limit) {
    limit = limit || 20;
    return arr.slice(0, limit).map(fn);
  }

  function mgScanResultHtml(r) {
    var h = '<div class="mg-scan-summary">' +
      '<div class="mg-scan-num"><b>' + (r.matched || 0) + '</b><span>可合并集数</span></div>' +
      '<div class="mg-scan-num"><b>' + (r.total || 0) + '</b><span>主画面视频数</span></div>' +
      '<div class="mg-scan-num"><b>' + (r.categories || []).length + '</b><span>音轨类别</span></div>' +
      '</div>';

    if ((r.missing || []).length) {
      h += '<div class="mg-scan-group bad"><div class="mg-scan-gt">副音轨文件夹缺少文件</div>' +
        '<div class="mg-scan-lines">' + r.missing.map(function (m) {
          return esc(basename(m.dir)) + '：缺 ' + m.count + ' 个' +
            (m.stems.length ? '（' + m.stems.slice(0, 10).map(esc).join('、') + '…）' : '');
        }).join('<br>') + '</div></div>';
    }
    if ((r.extra || []).length) {
      h += '<div class="mg-scan-group bad"><div class="mg-scan-gt">副音轨文件夹多出文件</div>' +
        '<div class="mg-scan-lines">' + r.extra.map(function (m) {
          return esc(basename(m.dir)) + '：多 ' + m.count + ' 个' +
            (m.stems.length ? '（' + m.stems.slice(0, 10).map(esc).join('、') + '…）' : '');
        }).join('<br>') + '</div></div>';
    }
    if ((r.duplicates || []).length) {
      h += '<div class="mg-scan-group bad"><div class="mg-scan-gt">同名视频重复</div>' +
        '<div class="mg-scan-lines">' + mgScanLines(r.duplicates, function (d) {
          return esc(d.where) + '：' + esc(d.stem) + '（' + d.count + ' 个文件）';
        }).join('<br>') + '</div></div>';
    }
    if (r.duration_mismatch_count) {
      h += '<div class="mg-scan-group bad"><div class="mg-scan-gt">时长不一致 <span>' +
        r.duration_mismatch_count + ' 集</span></div>' +
        '<div class="mg-scan-lines">' + mgScanLines(r.duration_mismatch || [], function (d) {
          return esc(d.stem) + '：' + d.items.map(function (x) {
            return esc(x.name) + ' ' + x.seconds + ' 秒';
          }).join(' / ');
        }).join('<br>') + '</div></div>';
    }
    if ((r.lang_failed || []).length) {
      h += '<div class="mg-scan-group bad"><div class="mg-scan-gt">语言代码识别失败' +
        ' <span>选择正确语言后直接创建，无需重新预检</span></div>';
      r.lang_failed.forEach(function (m) {
        var cur = (MB.subs[m.sub] && MB.subs[m.sub].lang) || '';
        h += '<div class="mg-scan-lang"><span title="' + esc(m.dir) + '">' +
          esc(basename(m.dir)) + '</span>' +
          mgLangSelect('data-scanlang="' + m.sub + '"', cur, '请选择') + '</div>';
      });
      h += '</div>';
    }
    if ((r.no_video || []).length) {
      h += '<div class="mg-scan-group bad"><div class="mg-scan-gt">主画面文件没有视频流</div>' +
        '<div class="mg-scan-lines">' + mgScanLines(r.no_video, function (x) {
          return esc(x.stem);
        }, 20).join('、') + '</div></div>';
    }
    if ((r.no_audio || []).length) {
      h += '<div class="mg-scan-group bad"><div class="mg-scan-gt">副音轨文件没有音轨</div>' +
        '<div class="mg-scan-lines">' + mgScanLines(r.no_audio, function (x) {
          return esc(basename(x.path));
        }, 20).join('、') + '</div></div>';
    }
    if ((r.probe_failed || []).length) {
      h += '<div class="mg-scan-group bad"><div class="mg-scan-gt">无法读取的媒体文件</div>' +
        '<div class="mg-scan-lines">' + mgScanLines(r.probe_failed, function (x) {
          return esc(basename(x.path)) + '：' + esc(x.error);
        }, 20).join('<br>') + '</div></div>';
    }

    if ((r.categories || []).length) {
      h += '<div class="mg-scan-group"><div class="mg-scan-gt">音轨类别</div>' +
        '<div class="mg-scan-cats">' + r.categories.map(function (c) {
          return '<span class="mg-scan-cat">' + esc(mgCatLabel(c)) + ' · ' +
            esc(c.lang) + ' · 管 ' + c.count + ' 个文件</span>';
        }).join('') + '</div></div>';
    }
    return h;
  }

  // 除「语言代码识别失败」外全部通过：可手动指定语言后直接创建，无需重新扫描
  function mgScanLangFixable(r) {
    if (!r || !(r.lang_failed || []).length) return false;
    if (!(r.matched > 0) || r.matched !== r.total) return false;
    return !(r.missing || []).length && !(r.extra || []).length &&
      !(r.duplicates || []).length && !r.duration_mismatch_count &&
      !(r.probe_failed || []).length && !(r.no_video || []).length &&
      !(r.no_audio || []).length;
  }

  function mgRenderScan() {
    var body = $('mgScanBody'), foot = $('mgScanFoot');
    if (!body || !foot) return;
    var j = MB.scanProgress || {};
    var h = '';
    if (j.status === 'running' || MB.scanning) {
      var pct = j.total ? Math.min(100, Math.round((j.scanned || 0) / j.total * 100)) : 0;
      h = '<div class="mg-scan-running">' +
        '<div class="mg-scan-phase">' + esc(j.phase || '扫描中') + '</div>' +
        '<div class="mg-bar"><span style="width:' + pct + '%"></span></div>' +
        '<div class="mg-scan-progress">' + (j.scanned || 0) + ' / ' + (j.total || 0) + ' 个文件</div>' +
        '<div class="mg-scan-tip">正在读取媒体信息，集数多时需要一些时间；可以取消。</div>' +
        '</div>';
      foot.innerHTML = '<span style="flex:1"></span><button class="btn" id="mgScanCancel">取消预检</button>';
    } else if (j.status === 'error') {
      h = '<div class="mg-scan-group bad"><div class="mg-scan-gt">预检失败</div>' +
        '<div class="mg-scan-lines">' + esc(j.error || j.phase || '未知错误') + '</div></div>';
      foot.innerHTML = '<span style="flex:1"></span><button class="btn" id="mgScanBack">返回修改</button>';
    } else if (MB.scanResult) {
      h = mgScanResultHtml(MB.scanResult);
      if (MB.scanResult.ok || mgScanLangFixable(MB.scanResult)) {
        foot.innerHTML = '<span style="flex:1"></span>' +
          '<button class="btn" id="mgScanBack">返回修改</button>' +
          '<button class="btn primary" id="mgScanCreate">预检完成</button>';
      } else {
        foot.innerHTML = '<span style="flex:1"></span>' +
          '<button class="btn" id="mgScanBack">返回修改</button>' +
          '<button class="btn primary" id="mgScanRetry">重新预检</button>';
      }
    }
    body.innerHTML = h;

    var bc = $('mgScanCancel');
    if (bc) bc.onclick = function () { closeScanModal(false); };
    var bb = $('mgScanBack');
    if (bb) bb.onclick = function () { mgApplyScanLangs(); closeScanModal(true); mgRenderBatch(); };
    var br = $('mgScanRetry');
    if (br) br.onclick = function () { mgApplyScanLangs(); closeScanModal(true); mgStartScan(); };
    var bcr = $('mgScanCreate');
    if (bcr) bcr.onclick = mgScanDone;

    body.querySelectorAll('[data-scanlang]').forEach(function (inp) {
      inp.onchange = function () {
        var i = Number(inp.getAttribute('data-scanlang'));
        if (MB.subs[i]) MB.subs[i].lang = String(inp.value || '').trim();
      };
    });
  }

  function mgApplyScanLangs() {
    var body = $('mgScanBody');
    if (!body) return;
    body.querySelectorAll('[data-scanlang]').forEach(function (inp) {
      var i = Number(inp.getAttribute('data-scanlang'));
      if (MB.subs[i]) {
        MB.subs[i].lang = String(inp.value || '').trim();
      }
    });
  }

  // 预检完成：处理手动语言后关闭预检弹窗，回到批量添加主弹窗排序
  function mgScanDone() {
    var failed = (MB.scanResult && MB.scanResult.lang_failed) || [];
    var finish = function () {
      MB.scanReady = true;
      MB.categories = ((MB.scanResult && MB.scanResult.categories) || []).slice();
      closeScanModal(true);
      mgRenderBatch();
    };
    if (failed.length) {
      var ov = {}, missing = 0;
      failed.forEach(function (m) {
        var inp = document.querySelector('[data-scanlang="' + m.sub + '"]');
        var v = inp ? String(inp.value || '').trim() : '';
        if (v) { ov['sub:' + m.sub] = v; } else { missing++; }
      });
      if (missing) {
        toast('还有 ' + missing + ' 个副音轨文件夹没有指定语言代码', 'danger');
        return;
      }
      var lb = $('mgScanCreate');
      if (lb) { lb.disabled = true; lb.textContent = '校验中…'; }
      api('/batch/scan/' + MB.scanJob + '/langs', { lang_overrides: ov }).then(function (d) {
        MB.scanResult = d.result || MB.scanResult;
        mgApplyScanLangs();
        if (!MB.scanResult.ok) {
          mgRenderScan();
          toast('指定语言后仍有未通过项，请按提示处理', 'danger');
          return;
        }
        finish();
      }).catch(function (e) {
        var b = $('mgScanCreate');
        if (b) { b.disabled = false; b.textContent = '预检完成'; }
        toast('指定语言失败：' + e.message, 'danger');
      });
      return;
    }
    finish();
  }

  function mgCreateBatch() {
    var cats = (MB.categories || []).slice();
    if (!cats.length) { toast('请先完成预检', 'danger'); return; }
    var btn = $('mgBatchScan');
    if (btn) { btn.disabled = true; btn.textContent = '创建中…'; }
    api('/batch', {
      scan_id: MB.scanJob, categories: cats,
      output_dir: MB.outDir
    }).then(function (d) {
      var b = d.batch;
      toast('已创建 ' + b.total + ' 条合并任务', 'success');
      closeScanModal(true);
      closeBatchModal();
      MG.expandedBatch = b.id;
      MG.batchTasks[b.id] = null;
      MG.tab = 'unfinished';
      mgRender();
      mgPollOnce();
      mgLoadBatchTasks(b.id, 0);
    }).catch(function (e) {
      if (btn) { btn.disabled = false; btn.textContent = '添加任务'; }
      toast('创建失败：' + e.message, 'danger');
    });
  }

  // -------- 批次音轨排序 --------

  function mgOpenOrder(batch) {
    MO.batch = batch;
    MO.cats = (batch.categories || []).map(function (c) { return Object.assign({}, c); });
    mgRenderOrder();
    var m = $('mergeOrderModal');
    if (!m) return;
    m.classList.add('active');
    if (typeof bringFloatFront === 'function') bringFloatFront(m);
  }

  function mgRenderOrder() {
    var body = $('mgOrderBody');
    if (!body || !MO.batch) return;
    var h = '<div class="mg-order-tip">拖动调整顺序，第一条为默认音轨；语言和标题会同步到整批所有集。</div>' +
      '<ul class="mg-track-list" id="mgOrderList">';
    MO.cats.forEach(function (c, i) {
      h += '<li class="mg-track" draggable="true" data-i="' + i + '">' +
        '<span class="mg-grip">⋮⋮</span>' +
        '<span class="mg-idx' + (i === 0 ? ' def' : '') + '">' + (i === 0 ? '默认' : i + 1) + '</span>' +
        '<span class="mg-track-src" title="' + esc(mgCatLabel(c, MO.batch)) + '">' +
        esc(mgCatLabel(c, MO.batch)) + '</span>' +
        mgLangSelect('data-oc="lang" data-i="' + i + '"', c.lang, '') +
        '<input class="mg-input" data-oc="title" data-i="' + i +
        '" value="' + esc(c.title || '') + '" placeholder="音轨名">' +
        '<span class="mg-cat-count">' + (c.count || 0) + ' 个文件</span>' +
        '</li>';
    });
    h += '</ul>';
    body.innerHTML = h;

    body.querySelectorAll('[data-oc]').forEach(function (inp) {
      inp.onchange = function () {
        var i = Number(inp.getAttribute('data-i'));
        var k = inp.getAttribute('data-oc');
        if (MO.cats[i]) MO.cats[i][k] = inp.value.trim();
      };
    });

    var tl = $('mgOrderList');
    if (tl) {
      var dragFrom = -1;
      tl.querySelectorAll('.mg-track').forEach(function (li) {
        var i = Number(li.getAttribute('data-i'));
        li.addEventListener('dragstart', function (e) {
          dragFrom = i; li.classList.add('dragging');
          if (e.dataTransfer) e.dataTransfer.effectAllowed = 'move';
        });
        li.addEventListener('dragend', function () { dragFrom = -1; li.classList.remove('dragging'); });
        li.addEventListener('dragover', function (e) { e.preventDefault(); li.classList.add('dragover'); });
        li.addEventListener('dragleave', function () { li.classList.remove('dragover'); });
        li.addEventListener('drop', function (e) {
          e.preventDefault(); li.classList.remove('dragover');
          var to = Number(li.getAttribute('data-i'));
          if (dragFrom < 0 || dragFrom === to) return;
          var moved = MO.cats.splice(dragFrom, 1)[0];
          MO.cats.splice(to, 0, moved);
          mgRenderOrder();
        });
      });
    }
  }

  function mgSaveOrder() {
    if (!MO.batch) return;
    var btn = $('mgOrderSave');
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    api('/batches/' + MO.batch.id + '/order', { categories: MO.cats }, 'PUT')
      .then(function () {
        toast('音轨顺序已同步到整批', 'success');
        if (btn) { btn.disabled = false; btn.textContent = '保存'; }
        var m = $('mergeOrderModal');
        if (m) m.classList.remove('active');
        mgPollOnce();
      }).catch(function (e) {
        if (btn) { btn.disabled = false; btn.textContent = '保存'; }
        toast('保存失败：' + e.message, 'danger');
      });
  }

  var VIDEO_RX = /\.(mkv|mp4|avi|mov|ts|m2ts|wmv|flv|webm|rmvb|m4v)$/i;

  // ---------------- 启动 ----------------

  function boot() {
    renderMergeFab();
    setTimeout(renderMergeFab, 400);
    setTimeout(renderMergeFab, 1500);
    setTimeout(bindClose, 0);
    setTimeout(bindClose, 600);
  }

  function bindClose() {
    var m = $('mergeModal');
    if (m) {
      m.querySelectorAll('[data-close="mergeModal"]').forEach(function (btn) {
        btn.onclick = function (ev) { ev.stopPropagation(); closeMergeCenter(); };
      });
    }
    var em = $('mergeEditModal');
    if (em) {
      em.querySelectorAll('[data-close="mergeEditModal"]').forEach(function (btn) {
        btn.onclick = function (ev) { ev.stopPropagation(); mgCloseEdit(); };
      });
    }
    var save = $('mgEditSave');
    if (save) save.onclick = mgSaveEdit;
    var cancel = $('mgEditCancel');
    if (cancel) cancel.onclick = mgCloseEdit;

    var bm = $('mergeBatchModal');
    if (bm) {
      bm.querySelectorAll('[data-close="mergeBatchModal"]').forEach(function (btn) {
        btn.onclick = function (ev) { ev.stopPropagation(); closeBatchModal(); };
      });
    }
    var bc = $('mgBatchCancel');
    if (bc) bc.onclick = closeBatchModal;
    var bs = $('mgBatchScan');
    if (bs) bs.onclick = function () {
      if (MB.scanReady && MB.categories && MB.scanResult && MB.scanResult.ok) mgCreateBatch();
      else mgStartScan();
    };

    var sm = $('mergeScanModal');
    if (sm) {
      sm.querySelectorAll('[data-close="mergeScanModal"]').forEach(function (btn) {
        btn.onclick = function (ev) { ev.stopPropagation(); closeScanModal(false); };
      });
    }

    var om = $('mergeOrderModal');
    if (om) {
      om.querySelectorAll('[data-close="mergeOrderModal"]').forEach(function (btn) {
        btn.onclick = function (ev) { ev.stopPropagation(); om.classList.remove('active'); };
      });
    }
    var os = $('mgOrderSave');
    if (os) os.onclick = mgSaveOrder;
  }

  window.openMergeCenter = openMergeCenter;
  window.closeMergeCenter = closeMergeCenter;
  window.renderMergeFab = renderMergeFab;

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
