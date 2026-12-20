/* 网盘资源搜索：全屏面板 + 上游聚合 + 手动测活 */
(function(){
  'use strict';

  var CLOUD_META = {
    baidu:   {name: '百度',     color: '#2b6cf6'},
    aliyun:  {name: '阿里云盘', color: '#ff6a00'},
    quark:   {name: '夸克',     color: '#6b6bff'},
    guangya: {name: '光鸭',     color: '#16b8a6'},
    tianyi:  {name: '天翼',     color: '#e4393c'},
    uc:      {name: 'UC',       color: '#ff8a00'},
    mobile:  {name: '移动',     color: '#00a4e4'},
    '115':   {name: '115',      color: '#2f7dff'},
    pikpak:  {name: 'PikPak',   color: '#7a5cff'},
    xunlei:  {name: '迅雷',     color: '#2b8cf6'},
    '123':   {name: '123',      color: '#3a9bdc'},
    magnet:  {name: '磁力',     color: '#e05a2b'},
    ed2k:    {name: '电驴',     color: '#4b8f3a'},
    others:  {name: '其他',     color: '#8a8f99'}
  };
  var TYPE_ORDER = ['quark', 'aliyun', 'baidu', '115', '123', 'guangya', 'tianyi', 'uc', 'mobile', 'xunlei', 'pikpak', 'magnet', 'ed2k', 'others'];

  /* 搜索分类 -> 首页网盘 id；只保留已登录且勾选显示在主页的网盘分类 */
  var TYPE_DRIVE = {
    quark: 'quark',
    aliyun: 'alipan',
    baidu: 'baidu',
    '115': '115',
    '123': 'pan123',
    guangya: 'guangya',
    tianyi: 'cloud189'
  };
  var ALLOWED_TYPES = null;   // null=未加载，加载失败时保持 null 不过滤
  /* 首页网盘的默认顺序（拖拽排序后以 /api/home/block_order 为准） */
  var DRIVE_ORDER = ['quark', 'pan123', 'guangya', '115', 'baidu', 'cloud189', 'alipan'];
  var DRIVE_TO_TYPE = {
    quark: 'quark',
    pan123: '123',
    guangya: 'guangya',
    '115': '115',
    baidu: 'baidu',
    cloud189: 'tianyi',
    alipan: 'aliyun'
  };
  var ORDERED_TYPES = null;   // 搜索分类标签顺序，跟随主页

  var S = {
    built: false,
    settings: null,
    data: null,
    kw: '',
    tab: '',
    loading: false,
    pansouPending: false,
    seq: 0,
    history: [],
    skipHistoryFocus: false,
    checkMap: {},
    checkBusy: {},
    batchCheck: null,
    panFollow: null
  };

  function el(id){ return document.getElementById(id); }

  function escHtml(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }

  function toast(msg, type){
    if(typeof showToast === 'function') showToast(msg, type || 'info');
  }

  function typeMeta(t){
    return CLOUD_META[t] || {name: t || '其他', color: '#8a8f99'};
  }

  function typeName(t){ return typeMeta(t).name; }

  function sortByDate(items){
    return items.slice().sort(function(a, b){
      var x = String(a.datetime || ''), y = String(b.datetime || '');
      if(x === y) return 0;
      return x < y ? 1 : -1;
    });
  }

  /* ---------- 面板构建 ---------- */
  function build(){
    if(S.built) return;
    S.built = true;
    var wrap = document.createElement('div');
    wrap.className = 'search-overlay';
    wrap.id = 'searchOverlay';
    wrap.innerHTML =
      '<div class="search-shell">' +
        '<div class="search-head">' +
          '<div class="search-title">资源搜索</div>' +
          '<div class="search-head-actions">' +
            '<button type="button" class="search-chip" id="searchPansouBtn">搜索设置</button>' +
            '<button type="button" class="search-close" id="searchClose" title="关闭">×</button>' +
          '</div>' +
        '</div>' +
        '<div class="search-bar">' +
          '<div class="search-input-wrap">' +
            '<input id="searchInput" type="text" placeholder="输入影视 / 资源关键词，回车搜索" autocomplete="off" spellcheck="false">' +
            '<button type="button" class="search-clear" id="searchClear" title="清除" style="display:none">×</button>' +
          '</div>' +
          '<button type="button" class="search-go" id="searchGo">搜索</button>' +
          '<div class="search-history" id="searchHistory"></div>' +
        '</div>' +
        '<div class="search-toolbar">' +
          '<div class="search-tabs" id="searchTabs"></div>' +
        '</div>' +
        '<div class="search-meta" id="searchMeta"></div>' +
        '<div class="search-catalog" id="searchCatalog" style="display:none"></div>' +
        '<div class="search-results" id="searchResults"></div>' +
      '</div>';
    document.body.appendChild(wrap);

    el('searchClose').onclick = close;
    el('searchGo').onclick = function(){ doSearch(); };
    el('searchPansouBtn').onclick = openPansouModal;
    el('searchClear').onclick = function(){
      var inp = el('searchInput');
      if(!inp) return;
      inp.value = '';
      toggleSearchClear('');
      hideHistory();
      showCatalog();
      inp.focus();
    };
    el('searchInput').addEventListener('keydown', function(ev){
      if(ev.key === 'Enter'){ ev.preventDefault(); doSearch(); }
    });
    el('searchInput').addEventListener('focus', function(){
      if(S.skipHistoryFocus){ S.skipHistoryFocus = false; return; }
      renderHistory(true);   // 重新进入搜索框时展开全部历史，不按当前输入筛选
    });
    el('searchInput').addEventListener('click', function(){ renderHistory(true); });
    el('searchInput').addEventListener('input', function(){
      toggleSearchClear(this.value);
      renderHistory();
      if(!String(this.value || '').trim()) showCatalog();
    });
    el('searchInput').addEventListener('blur', function(){ hideHistory(); });
    el('searchHistory').addEventListener('mousedown', function(ev){
      // 保持输入框焦点，避免选择/删除历史时历史面板因失焦先关闭
      ev.preventDefault();
      var del = ev.target.closest && ev.target.closest('[data-del]');
      if(del){ ev.stopPropagation(); removeHistory(del.getAttribute('data-del')); return; }
      var clear = ev.target.closest && ev.target.closest('[data-clear]');
      if(clear){ clearHistory(); return; }
      var it = ev.target.closest && ev.target.closest('[data-kw]');
      if(it){
        var kw = it.getAttribute('data-kw') || '';
        el('searchInput').value = kw;
        toggleSearchClear(kw);
        hideHistory();
        doSearch();
      }
    });
    el('searchTabs').addEventListener('click', function(ev){
      var b = ev.target.closest && ev.target.closest('[data-tab]');
      if(!b) return;
      var nt = b.getAttribute('data-tab');
      if(nt !== S.tab) cancelBatchCheck();
      S.tab = nt;
      renderTabs();
      renderResults();
      renderMeta();
    });
    el('searchMeta').addEventListener('click', function(ev){
      var b = ev.target.closest && ev.target.closest('[data-act="check-all"]');
      if(b) batchCheck();
    });
    el('searchResults').addEventListener('click', function(ev){
      var btn = ev.target.closest && ev.target.closest('[data-act]');
      if(!btn) return;
      var row = btn.closest('.sr-item');
      if(!row) return;
      var url = row.getAttribute('data-url') || '';
      var pwd = row.getAttribute('data-pwd') || '';
      var type = row.getAttribute('data-type') || '';
      var act = btn.getAttribute('data-act');
      if(act === 'copy') copyLink(url, pwd, type);
      else if(act === 'open') openSearchPreview(url, pwd, type);
      else if(act === 'check') checkOne(url, pwd, type, row);
      else if(act === 'transfer') transferFromResult(url, pwd, type);
    });
    document.addEventListener('keydown', function(ev){
      if(ev.key === 'Escape' && wrap.classList.contains('active')) close();
    });
    /* 历史记录只在输入框聚焦时显示：点击输入框和历史区域以外的任何地方立即关闭 */
    document.addEventListener('pointerdown', function(ev){
      var input = el('searchInput');
      var hist = el('searchHistory');
      if(!input || !hist) return;
      var t = ev.target;
      if(t === input || input.contains(t) || hist.contains(t)) return;
      hideHistory();
    }, true);
    window.addEventListener('blur', hideHistory);

    /* 按住标题栏拖动整个搜索面板 */
    var shell = wrap.querySelector('.search-shell');
    var head = wrap.querySelector('.search-head');
    var sDrag = null;
    if(shell && head){
      head.addEventListener('pointerdown', function(ev){
        if(ev.button !== 0) return;
        if(ev.target.closest && ev.target.closest('button,input,textarea,select,a,[contenteditable="true"]')) return;
        var r = shell.getBoundingClientRect();
        shell.style.position = 'fixed';
        shell.style.margin = '0';
        shell.style.transform = 'none';
        shell.style.left = r.left + 'px';
        shell.style.top = r.top + 'px';
        sDrag = {dx: ev.clientX - r.left, dy: ev.clientY - r.top};
        ev.preventDefault();
      });
      document.addEventListener('pointermove', function(ev){
        if(!sDrag) return;
        var w = shell.offsetWidth, h = shell.offsetHeight;
        var left = ev.clientX - sDrag.dx;
        var top = ev.clientY - sDrag.dy;
        left = Math.max(-w + 120, Math.min(left, window.innerWidth - 120));
        top = Math.max(0, Math.min(top, window.innerHeight - 60));
        shell.style.left = left + 'px';
        shell.style.top = top + 'px';
      });
      document.addEventListener('pointerup', function(){ sDrag = null; });
    }
  }

  /* ---------- 搜索分类可见性：已登录且首页勾选显示的网盘 ---------- */
  function typeAllowed(t){
    if(!ALLOWED_TYPES) return true;
    return !!ALLOWED_TYPES[t];
  }

  function loadAllowedTypes(){
    return Promise.all([
      fetch('api/home/summary', {cache: 'no-store'})
        .then(function(r){ return r.json(); }).catch(function(){ return null; }),
      fetch('api/home/hidden_blocks', {cache: 'no-store'})
        .then(function(r){ return r.json(); }).catch(function(){ return null; }),
      fetch('api/home/block_order', {cache: 'no-store'})
        .then(function(r){ return r.json(); }).catch(function(){ return null; })
    ]).then(function(res){
      var d = res[0], h = res[1], o = res[2];
      if(!d || !Array.isArray(d.blocks)) return ALLOWED_TYPES;   // 接口异常时保持原状态，避免误隐藏
      var hidden = (h && Array.isArray(h.hidden)) ? h.hidden.map(String) : [];
      var logged = {};
      d.blocks.forEach(function(b){
        if(b.type === 'drive' && b.status === 'ok') logged[b.id] = true;
      });
      var allowed = {};
      Object.keys(TYPE_DRIVE).forEach(function(t){
        var id = TYPE_DRIVE[t];
        if(logged[id] && hidden.indexOf(id) < 0) allowed[t] = true;
      });
      ALLOWED_TYPES = allowed;
      // 分类标签顺序跟随主页网盘卡片的拖拽顺序
      var orderIds = (o && Array.isArray(o.order)) ? o.order.map(String) : [];
      var ids = orderIds.slice();
      DRIVE_ORDER.forEach(function(id){ if(ids.indexOf(id) < 0) ids.push(id); });
      var ordered = [];
      ids.forEach(function(id){
        var t = DRIVE_TO_TYPE[id];
        if(t && ordered.indexOf(t) < 0) ordered.push(t);
      });
      ORDERED_TYPES = ordered;
      return allowed;
    }).catch(function(){ return ALLOWED_TYPES; });
  }

  function openSearchPanel(){
    build();
    var wrap = el('searchOverlay');
    wrap.classList.add('active');
    if(window.ModalLayer) window.ModalLayer.raise(wrap);
    document.body.classList.add('search-open');
    // 打开面板时自动聚焦，但不展开历史；用户点击输入框或输入时才显示
    S.skipHistoryFocus = true;
    randomizeSearchName();
    setTimeout(function(){ var i = el('searchInput'); if(i) i.focus(); }, 30);
    if(!S.settings) loadSettings();
    loadHistory();
    hideHistory();
    renderTabs();
    renderResults();
    var _initKw = String((el('searchInput') || {}).value || '');
    toggleSearchClear(_initKw);
    if(!_initKw.trim()) showCatalog();
    else hideCatalog();
    loadAllowedTypes().then(function(){
      renderTabs();
      renderResults();
      renderMeta();
    });
  }

  function toggleSearchClear(v){
    var b = el('searchClear');
    if(!b) return;
    b.style.display = String(v == null ? '' : v).length ? 'flex' : 'none';
  }

  /* ---------- 空闲态榜单 ---------- */
  function randomizeSearchName(){
    var i = el('searchInput');
    if(i) i.setAttribute('name', 'kw_' + Math.random().toString(36).slice(2, 10));
  }

  function showCatalog(){
    var cat = el('searchCatalog');
    if(!cat) return;
    cat.style.display = '';
    var meta = el('searchMeta'); if(meta) meta.style.display = 'none';
    var res = el('searchResults'); if(res) res.style.display = 'none';
    if(window.CatalogView) window.CatalogView.mount(cat, {onPick: pickCatalog});
  }

  function hideCatalog(){
    var cat = el('searchCatalog');
    if(cat) cat.style.display = 'none';
    var meta = el('searchMeta'); if(meta) meta.style.display = '';
    var res = el('searchResults'); if(res) res.style.display = '';
  }

  function pickCatalog(title){
    var input = el('searchInput');
    if(input) input.value = title;
    toggleSearchClear(title);
    hideHistory();
    hideCatalog();
    doSearch();
  }

  function close(){
    cancelBatchCheck();
    stopPansouFollow();
    hideHistory();
    var inp = el('searchInput');
    if(inp) inp.blur();
    var wrap = el('searchOverlay');
    if(wrap){
      wrap.classList.remove('active');
      var shell = wrap.querySelector('.search-shell');
      if(shell){
        shell.style.position = '';
        shell.style.left = '';
        shell.style.top = '';
        shell.style.margin = '';
        shell.style.transform = '';
      }
    }
    document.body.classList.remove('search-open');
  }

  /* ---------- 设置 ---------- */
  function loadSettings(){
    return fetch('api/search/settings')
      .then(function(r){ return r.json(); })
      .then(function(d){ S.settings = d; renderMeta(); })
      .catch(function(){ S.settings = null; });
  }

  /* ---------- 搜索 ---------- */
  function doSearch(){
    var kw = (el('searchInput').value || '').trim();
    if(!kw){ toast('请输入搜索关键词', 'warning'); return; }
    addHistory(kw);
    hideHistory();
    hideCatalog();
    if(!S.settings){
      loadSettings().then(function(){
        if(!S.settings){ toast('设置加载失败，请重试', 'danger'); return; }
        doSearch();
      });
      return;
    }
    cancelBatchCheck();
    stopPansouFollow();
    var seq = ++S.seq;
    var hasUpstream = !!((S.settings && S.settings.upstreams) || []).length;
    // 先查本地资源站并立刻显示；盘搜结果异步加载后合并
    S.kw = kw;
    S.loading = true;
    S.pansouPending = false;
    S.data = null;
    S.tab = '';
    S.checkMap = {};
    S._resultSig = '';
    renderTabs();
    renderResults();
    renderMeta();

    fetch('api/search/search', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({kw: kw, refresh: true, mode: 'local'})
    })
      .then(function(r){ return r.json().then(function(d){ return {ok: r.ok, d: d}; }); })
      .then(function(res){
        if(seq !== S.seq) return;
        S.loading = false;
        if(!res.ok || !res.d || res.d.ok === false){
          S.data = res.d || null;
          renderTabs();
          renderResults();
          renderMeta();
          if(res.d && res.d.error) toast(res.d.error, 'danger');
          return;
        }
        S.data = res.d;
        S.pansouPending = hasUpstream;
        renderTabs();
        renderResults();
        renderMeta();
        if(hasUpstream) loadPansou(kw, seq);
      })
      .catch(function(e){
        if(seq !== S.seq) return;
        S.loading = false;
        S.data = {ok: false, error: '搜索失败：' + zhText(e)};
        renderTabs();
        renderResults();
        renderMeta();
      });
  }

  /* 盘搜结果异步拉取：本地结果已先渲染，返回后与本地结果合并 */
  function loadPansou(kw, seq){
    fetch('api/search/search', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({kw: kw, refresh: true, mode: 'pansou'})
    })
      .then(function(r){ return r.json().then(function(d){ return {ok: r.ok, d: d}; }); })
      .then(function(res){
        if(seq !== S.seq) return;
        S.pansouPending = false;
        if(!res.ok || !res.d){
          renderTabs();
          renderResults(true);
          renderMeta();
          return;
        }
        var pan = res.d;
        if(pan.ok === false){
          // 盘搜失败时保留已显示的本地结果，只补充上游失败信息
          if(S.data){
            S.data.sources = pan.sources || [];
            S.data._panError = pan.error || '盘搜搜索失败';
          }
          renderTabs();
          renderResults(true);
          renderMeta();
          if(!Number(S.data && S.data.total)){
            toast(zhText(pan.error || '盘搜搜索失败'), 'danger');
          }
          return;
        }
        S.data = mergeSearchData(S.data, pan);
        renderTabs();
        renderResults(true);
        renderMeta();
        startPansouFollow(kw, seq);
      })
      .catch(function(){
        if(seq !== S.seq) return;
        S.pansouPending = false;
        renderTabs();
        renderResults(true);
        renderMeta();
      });
  }

  /* 盘搜网页会先返回首批结果，后台插件/TG 频道仍在补齐；
     这里按同样思路持续续查缓存，直到连续 2 次无新增或满 60 秒 */
  function stopPansouFollow(){
    if(S.panFollow){
      S.panFollow.active = false;
      if(S.panFollow.timer) clearTimeout(S.panFollow.timer);
      S.panFollow = null;
    }
  }

  function mergePansouFollowUpdate(pan){
    if(!S.data || !pan || !pan.merged_by_type) return 0;
    S.data.merged_by_type = S.data.merged_by_type || {};
    var map = S.data.merged_by_type;
    var seen = {};
    Object.keys(map).forEach(function(t){
      (map[t] || []).forEach(function(it){
        if(it && it.url) seen[String(it.url)] = 1;
      });
    });
    var added = 0;
    Object.keys(pan.merged_by_type).forEach(function(t){
      var list = pan.merged_by_type[t];
      if(!Array.isArray(list)) return;
      list.forEach(function(it){
        if(!it) return;
        var url = String(it.url || '');
        if(url && seen[url]) return;
        if(url) seen[url] = 1;
        if(!map[t]) map[t] = [];
        map[t].push(it);
        added++;
      });
    });
    if(!added) return 0;
    var counts = {}, total = 0;
    Object.keys(map).forEach(function(t){
      if(!map[t] || !map[t].length){ delete map[t]; return; }
      counts[t] = map[t].length;
      total += counts[t];
    });
    S.data.counts = counts;
    S.data.total = total;
    if(pan.sources) S.data.sources = pan.sources;
    if(pan.elapsed_ms) S.data.elapsed_ms = Math.max(Number(S.data.elapsed_ms || 0), Number(pan.elapsed_ms || 0));
    return added;
  }

  function startPansouFollow(kw, seq){
    stopPansouFollow();
    var follow = {seq: seq, kw: kw, timer: null, idle: 0, rounds: 0,
                  startedAt: Date.now(), active: true};
    S.panFollow = follow;
    renderMeta();
    function finish(){
      if(S.panFollow === follow){
        follow.active = false;
        follow.timer = null;
        S.panFollow = null;
        renderMeta();
      } else {
        follow.active = false;
      }
    }
    function schedule(ms){
      if(!follow.active || S.panFollow !== follow) return;
      if(Date.now() - follow.startedAt >= 60000){ finish(); return; }
      var wait = Math.min(ms, Math.max(0, 60000 - (Date.now() - follow.startedAt)));
      follow.timer = setTimeout(run, wait);
    }
    function run(){
      if(!follow.active || S.panFollow !== follow || S.seq !== seq || S.kw !== kw) return;
      if(Date.now() - follow.startedAt >= 60000){ finish(); return; }
      follow.rounds++;
      fetch('api/search/search', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({kw: kw, refresh: false, mode: 'pansou'})
      })
        .then(function(r){ return r.json(); })
        .then(function(pan){
          if(!follow.active || S.panFollow !== follow || S.seq !== seq || S.kw !== kw) return;
          if(pan && pan.ok !== false){
            var added = mergePansouFollowUpdate(pan);
            if(added > 0){
              follow.idle = 0;
              renderTabs();
              renderResults(true);
              renderMeta();
            } else {
              follow.idle++;
            }
          } else {
            follow.idle++;
          }
          if(follow.idle >= 2){ finish(); return; }
          if(Date.now() - follow.startedAt >= 60000){ finish(); return; }
          schedule(3000);
        })
        .catch(function(){
          if(!follow.active || S.panFollow !== follow || S.seq !== seq || S.kw !== kw) return;
          follow.idle++;
          if(follow.idle >= 2){ finish(); return; }
          if(Date.now() - follow.startedAt >= 60000){ finish(); return; }
          schedule(3000);
        });
    }
    schedule(3000);
  }

  /* 合并本地与盘搜结果：同链接只保留先出现的（本地优先） */
  function mergeSearchData(local, pan){
    local = local || {};
    pan = pan || {};
    var merged = {}, seen = {};
    function addMap(map){
      Object.keys(map || {}).forEach(function(t){
        var list = map[t];
        if(!Array.isArray(list)) return;
        list.forEach(function(it){
          if(!it) return;
          var url = String(it.url || '');
          if(url && seen[url]) return;
          if(url) seen[url] = 1;
          if(!merged[t]) merged[t] = [];
          merged[t].push(it);
        });
      });
    }
    addMap(local.merged_by_type);
    addMap(pan.merged_by_type);
    var counts = {}, total = 0;
    Object.keys(merged).forEach(function(t){
      if(!merged[t].length){ delete merged[t]; return; }
      counts[t] = merged[t].length;
      total += counts[t];
    });
    return {
      ok: (local.ok !== false) || total > 0,
      kw: pan.kw || local.kw || S.kw,
      total: total,
      counts: counts,
      merged_by_type: merged,
      sources: pan.sources || local.sources || [],
      elapsed_ms: Number(local.elapsed_ms || 0) + Number(pan.elapsed_ms || 0),
      error: ''
    };
  }

  /* ---------- 渲染 ---------- */
  function currentItems(){
    if(!S.data || !S.data.merged_by_type) return [];
    var map = S.data.merged_by_type;
    var out = [];
    if(!S.tab || !typeAllowed(S.tab)) return [];
    (map[S.tab] || []).forEach(function(it){ out.push({type: S.tab, item: it}); });
    return sortRowsSmart(out);
  }

  /* 解析 datetime：支持 Z / +08:00 / 纳秒，零值与非法值返回 0 */
  function parseTime(s){
    var v = String(s || '').trim();
    if(!v || /^0001-/.test(v)) return 0;
    v = v.replace(/Z$/i, '+00:00');
    v = v.replace(/(\.\d{3})\d+/, '$1');   // Date.parse 只支持毫秒
    var ms = Date.parse(v);
    return isNaN(ms) ? 0 : ms;
  }

  /* 搜索结果排序：两轮排序叠加，杂项直接垫底
     第一轮：标题包含完整搜索词（去空格标点、分词后全部命中）的排前面
     第二轮：更新类（更新/更至 N 集、全 N 集、N 集全、全集、更新中、完结）排前面
     最终顺序：① 完整命中 + 更新类 → ② 完整命中 → ③ 更新类 → ④ 其他杂项
     同段内按发布时间倒序 */
  var UPDATE_RX = /(?:(?:更新|更至|更到|已更新|已更|新更)\s*(?:至|到|第)?\s*\d{1,5}\s*集?)/;
  var UPDATE_WORD_RX = /(?:全\s*\d{1,5}\s*集|\d{1,5}\s*集\s*(?:全|完)|全集|完结|更新中|持续更新|连载中)/;

  function normText(s){
    return String(s || '').toLowerCase()
      .replace(/[\s\u3000\-_.,，。、:：;；!！?？()（）\[\]【】<>《》"'“”‘’·|/\\]+/g, '');
  }

  function kwTerms(){
    var kw = String(S.kw || '').trim();
    if(!kw) return [];
    return kw.split(/[\s\u3000\-_.,，。、:：;；()（）\[\]【】]+/)
      .map(normText).filter(Boolean);
  }

  function sortRowsSmart(rows){
    if(!rows.length) return rows;
    var terms = kwTerms();
    rows.forEach(function(r){
      var title = String((r.item && (r.item.note || r.item.title)) || '');
      var nt = normText(title);
      var full = terms.length > 0;
      for(var i = 0; i < terms.length; i++){
        if(nt.indexOf(terms[i]) < 0){ full = false; break; }
      }
      var upd = UPDATE_RX.test(title) || UPDATE_WORD_RX.test(title);
      r._rankA = full ? 0 : 1;   // 第一轮：完整搜索字段
      r._rankB = upd ? 0 : 1;    // 第二轮：更新类
      r._ts = parseTime(r.item && r.item.datetime);
    });
    rows.sort(function(a, b){
      var ra = (a.item && a.item.relay) ? 1 : 0;
      var rb = (b.item && b.item.relay) ? 1 : 0;
      if(ra !== rb) return rb - ra;   // 资源站 命中置顶
      if(a._rankA !== b._rankA) return a._rankA - b._rankA;
      if(a._rankB !== b._rankB) return a._rankB - b._rankB;
      return (b._ts || 0) - (a._ts || 0);
    });
    return rows;
  }

  function seenCounts(){
    var counts = (S.data && S.data.counts) || {};
    var out = {};
    Object.keys(counts).forEach(function(t){
      var n = Number(counts[t] || 0);
      if(n > 0 && typeAllowed(t)) out[t] = n;
    });
    return out;
  }

  function renderTabs(){
    var host = el('searchTabs');
    if(!host) return;
    var counts = seenCounts();
    var baseOrder = ORDERED_TYPES || TYPE_ORDER;
    var order = baseOrder.filter(function(t){ return counts[t]; });
    Object.keys(counts).forEach(function(t){ if(order.indexOf(t) < 0) order.push(t); });

    if(!order.length){
      S.tab = '';
      host.innerHTML = '';
      return;
    }
    if(order.indexOf(S.tab) < 0) S.tab = order[0];   // 只留网盘标签，默认选中第一个

    var html = '';
    order.forEach(function(t){ html += tabHtml(t, typeName(t), counts[t]); });
    host.innerHTML = html;
  }

  function tabHtml(tab, name, count){
    var active = S.tab === tab ? ' active' : '';
    return '<button type="button" class="search-tab' + active + '" data-tab="' + escHtml(tab) + '">'
      + escHtml(name) + '<i>' + count + '</i></button>';
  }

  function renderMeta(){
    var host = el('searchMeta');
    if(!host) return;
    var d = S.data;
    if(S.loading){
      host.innerHTML = '<span class="sm-loading">正在搜索本地资源站「' + escHtml(S.kw) + '」…</span>';
      return;
    }
    if(!d){ host.innerHTML = ''; return; }
    if(d.ok === false){
      host.innerHTML = '<span class="sm-err">' + escHtml(zhText(d.error || '搜索失败')) + '</span>';
      return;
    }
    var srcOk = 0, srcTotal = (d.sources || []).length;
    (d.sources || []).forEach(function(s){ if(s.ok) srcOk++; });
    var seen = seenCounts();
    var curTotal = S.tab ? Number(seen[S.tab] || 0) : 0;
    var html = '<span>共 <b>' + curTotal + '</b> 条</span>';
    if(srcTotal > 0){
      html += '<span>来源 ' + srcOk + '/' + srcTotal + ' 成功</span>';
    } else if(!((S.settings && S.settings.upstreams) || []).length){
      html += '<span>仅内置资源站</span>';
    }
    html += '<span>' + (d.elapsed_ms || 0) + ' ms</span>';
    if(S.pansouPending){
      html += '<span class="sm-loading sm-pansou-pending">盘搜搜索中…</span>';
    } else if(S.panFollow && S.panFollow.seq === S.seq && S.panFollow.active){
      html += '<span class="sm-loading sm-pansou-pending">盘搜持续搜索中…</span>';
    }
    var failed = (d.sources || []).filter(function(s){ return !s.ok; });
    if(failed.length){
      html += '<span class="sm-warn" title="' + escHtml(failed.map(function(s){ return s.base + '：' + zhText(s.error || '失败'); }).join('\n')) + '">'
        + failed.length + ' 个上游失败</span>';
    } else if(d._panError){
      html += '<span class="sm-warn" title="' + escHtml(zhText(d._panError)) + '">盘搜失败</span>';
    }
    var batchActive = !!(S.batchCheck && S.batchCheck.seq === S.seq && !S.batchCheck.stopped);
    if(currentItems().length || batchActive){
      var batchLabel = batchActive
        ? ('测活中 ' + Number(S.batchCheck.done || 0) + '/' + Number(S.batchCheck.total || 0))
        : '测活当前列表';
      html += '<button type="button" class="sm-check-all' + (batchActive ? ' checking' : '')
        + '" data-act="check-all">' + batchLabel + '</button>';
    }
    host.innerHTML = html;
  }

  function renderResults(keepScroll){
    var host = el('searchResults');
    if(!host) return;
    var keepTop = host.scrollTop;
    if(S.loading){
      host.innerHTML = '<div class="sr-state"><div class="sr-spinner"></div><div>正在搜索本地资源站…</div></div>';
      return;
    }
    if(!S.data){
      host.innerHTML = '<div class="sr-state"><div class="sr-empty-ico">🔍</div>'
        + '<div>输入关键词开始搜索</div></div>';
      return;
    }
    if(S.data.ok === false){
      host.innerHTML = '<div class="sr-state sr-state-err"><div class="sr-empty-ico">⚠</div><div>'
        + escHtml(zhText(S.data.error || '搜索失败')) + '</div>'
        + '<div class="sr-hint">点右上角「搜索设置」，检查盘搜地址是否填写正确。</div></div>';
      return;
    }
    var rows = currentItems();
    if(!rows.length){
      if(S.pansouPending){
        host.innerHTML = '<div class="sr-state"><div class="sr-spinner"></div><div>盘搜正在搜索中....</div>'
          + '<div class="sr-hint">本地资源站暂无结果，盘搜结果出来后会自动显示在这里。</div></div>';
        return;
      }
      var noDrive = !!(ALLOWED_TYPES && !Object.keys(ALLOWED_TYPES).length);
      var noUpstream = !((S.settings && S.settings.upstreams) || []).length;
      host.innerHTML = '<div class="sr-state"><div class="sr-empty-ico">📭</div><div>'
        + (noDrive ? '没有可显示的网盘结果' : '没有找到资源') + '</div>'
        + '<div class="sr-hint">'
        + (noDrive
            ? '请先在首页登录网盘，并在「主页显示设置」里勾选显示。'
            : (noUpstream
                ? '未填写盘搜地址，当前只搜索内置资源站；可在右上角「搜索设置」填写盘搜地址。'
                : '换个关键词试试。'))
        + '</div></div>';
      return;
    }
    var html = '';
    rows.forEach(function(row, i){      var it = row.item || {};
      var t = row.type;
      var meta = typeMeta(t);
      var url = String(it.url || '');
      var pwd = String(it.password || '');
      var note = String(it.note || '').trim() || '(无标题)';
      var source = String(it.source || '');
      var date = String(it.datetime || '').slice(0, 10);
      var chk = S.checkMap[url];
      html += '<div class="sr-item" data-url="' + escHtml(url) + '" data-pwd="' + escHtml(pwd) + '" data-type="' + escHtml(t) + '">'
        + '<div class="sr-main">'
        + '<div class="sr-title">' + escHtml(note) + '</div>'
        + '<div class="sr-sub">'
        + '<span class="sr-badge" style="--c:' + meta.color + '">' + escHtml(meta.name) + '</span>'
        + (it.dyyj ? '<span class="sr-relay sr-dyyj">电影云集</span>'
            : (it.panres ? '<span class="sr-relay sr-panres">Github</span>'
            : (it.panzi ? '<span class="sr-relay sr-panzi">盘子影视</span>'
            : (it.relay ? '<span class="sr-relay">资源站</span>' : ''))))
        + (source && !it.relay ? '<span class="sr-source">' + escHtml(source) + '</span>' : '')
        + (date ? '<span class="sr-date">' + escHtml(date) + '</span>' : '')
        + (pwd ? '<span class="sr-pwd">提取码 ' + escHtml(pwd) + '</span>' : '')
        + '<span class="sr-check' + (chk ? ' ' + chk.status : '') + '">' + (chk ? escHtml(chk.label) : '') + '</span>'
        + '</div>'
        + '<div class="sr-url" title="' + escHtml(url) + '">' + escHtml(url) + '</div>'
        + '</div>'
        + '<div class="sr-acts">'
        + '<button type="button" data-act="transfer">一键转存</button>'
        + '<button type="button" data-act="copy">复制</button>'
        + '<button type="button" data-act="open">打开</button>'
        + '<button type="button" data-act="check">测活</button>'
        + '</div>'
        + '</div>';
    });
    var sig = rows.map(function(r){ return String((r.item || {}).url || ''); }).join('\n');
    var keep = !!keepScroll || (S._resultSig === sig);
    host.innerHTML = html
      + (S.pansouPending
          ? '<div class="sr-pending"><span class="sr-pending-spin"></span>盘搜正在搜索中....</div>'
          : '');
    S._resultSig = sig;
    host.scrollTop = keep ? keepTop : 0;
  }

  /* ---------- 搜索历史（服务端保存） ---------- */
  var HISTORY_MAX = 500;

  function loadHistory(){
    return fetch('api/search/history', {cache: 'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(d){
        S.history = (d && Array.isArray(d.items)) ? d.items : [];
        return S.history;
      })
      .catch(function(){ return S.history || []; });
  }

  function addHistory(kw){
    kw = String(kw || '').trim();
    if(!kw) return;
    var list = (S.history || []).filter(function(x){ return x !== kw; });
    list.unshift(kw);
    S.history = list.slice(0, HISTORY_MAX);
    fetch('api/search/history', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({kw: kw})
    })
      .then(function(r){ return r.json(); })
      .then(function(d){ if(d && Array.isArray(d.items)) S.history = d.items; })
      .catch(function(){});
  }

  function removeHistory(kw){
    S.history = (S.history || []).filter(function(x){ return x !== kw; });
    renderHistory();
    fetch('api/search/history?kw=' + encodeURIComponent(kw), {method: 'DELETE'})
      .then(function(r){ return r.json(); })
      .then(function(d){ if(d && Array.isArray(d.items)) S.history = d.items; })
      .catch(function(){});
  }

  function clearHistory(){
    S.history = [];
    renderHistory();
    fetch('api/search/history', {method: 'DELETE'})
      .then(function(r){ return r.json(); })
      .then(function(d){ if(d && Array.isArray(d.items)) S.history = d.items; })
      .catch(function(){});
  }

  function hideHistory(){
    var host = el('searchHistory');
    if(host){ host.classList.remove('active'); host.innerHTML = ''; }
  }

  function renderHistory(all){
    var host = el('searchHistory');
    var input = el('searchInput');
    if(!host || !input) return;
    // 只有输入框持有焦点时才允许展开历史记录
    if(document.activeElement !== input){ hideHistory(); return; }
    var kw = all ? '' : String(input.value || '').trim().toLowerCase();
    var list = (S.history || []).filter(function(x){
      return !kw || String(x).toLowerCase().indexOf(kw) >= 0;
    });
    var html = '<div class="sh-list">';
    if(!list.length){
      html += '<div class="sh-empty">无历史记录</div>';
    }else{
      list.forEach(function(x){
        html += '<div class="sh-item" data-kw="' + escHtml(x) + '">'
          + '<span class="sh-text">' + escHtml(x) + '</span>'
          + '<button type="button" class="sh-del" data-del="' + escHtml(x) + '" title="删除">×</button></div>';
      });
    }
    html += '</div><div class="sh-foot"><button type="button" data-clear>清空历史</button></div>';
    var prevList = host.querySelector('.sh-list');
    var keepTop = prevList ? prevList.scrollTop : 0;
    host.innerHTML = html;
    var nextList = host.querySelector('.sh-list');
    if(nextList) nextList.scrollTop = keepTop;
    host.classList.add('active');
  }

  /* ---------- 复制 ---------- */
  function copyLink(url, pwd, type){
    var text = url + (pwd ? ' 提取码：' + pwd : '');
    function done(){ toast('已复制链接' + (pwd ? '（含提取码）' : ''), 'success'); }
    if(navigator.clipboard && navigator.clipboard.writeText){
      navigator.clipboard.writeText(text).then(done).catch(function(){ fallbackCopy(text, done); });
    } else {
      fallbackCopy(text, done);
    }
    // 复制的同时后台测活：行内显示有效/已失效，失效同样写入屏蔽名单
    if(type){ checkAlive(url, pwd, type, true); }
  }

  function fallbackCopy(text, done){
    try{
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
      done();
    }catch(e){ toast('复制失败，请手动选择链接', 'danger'); }
  }

  /* ---------- 一键转存 ---------- */
  var TRANSFER_DRIVE = {
    quark: 'quark', '123': 'pan123', '115': '115', guangya: 'guangya',
    tianyi: 'cloud189', baidu: 'baidu', aliyun: 'alipan'
  };

  // 类型名 → 实际账号 id：多账号时优先已登录的第一个账号
  function transferAccount(type){
    var want = TRANSFER_DRIVE[type] || type;
    var arr = (window.DRIVE_ACCOUNTS || []);
    var same = arr.filter(function(a){
      return a && (a.type === want || a.id === want);
    });
    var ok = same.filter(function(a){
      return a.status && a.status.ok;
    });
    return (ok[0] || same[0] || {}).id || want;
  }

  function updateRowCheck(url, res){
    var node = document.querySelector('.sr-item[data-url="' + cssEsc(url) + '"] .sr-check');
    if(!node) return;
    node.className = 'sr-check ' + res.status;
    node.textContent = res.label || res.status;
    node.title = res.message || '';
  }

  /* 点击操作前先测活：失效弹提示，其余继续 */
  function checkAlive(url, pwd, type, silent){
    return fetch('api/search/check', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({items: [{disk_type: type, url: url, password: pwd || ''}]})
    })
      .then(function(r){ return r.json(); })
      .then(function(d){
        var res = (d && d.results && d.results[0]) || null;
        if(res){ S.checkMap[url] = res; updateRowCheck(url, res); }
        if(res && res.status === 'invalid'){
          if(!silent){
            if(typeof confirmAction === 'function'){
              confirmAction('<div class="sub-tone-row">'
                  + '<span class="sub-tone-ico">!</span>'
                  + '<div><div class="sub-tone-main">' + escHtml(zhText(res.message || '链接已失效')) + '</div>'
                  + '<div class="sub-tone-desc">链接可能已过期、被删除或提取码有误，换个资源试试。</div></div>'
                  + '</div>',
                {title: '链接已失效', okText: '知道了', hideCancel: true, tone: 'warn'});
            }else{
              toast(res.message || '链接已失效', 'danger');
            }
          }
          return false;
        }
        return true;
      })
      .catch(function(){ return true; });
  }

  function transferFromResult(url, pwd, type){
    var drive = TRANSFER_DRIVE[type];
    if(!drive){ toast('该网盘暂不支持一键转存', 'warning'); return; }
    if(typeof openTaskFormPrefilled !== 'function'){ toast('转存功能不可用', 'danger'); return; }
    checkAlive(url, pwd, type).then(function(alive){
      if(!alive) return;
      openKindPicker(drive, url, pwd);
    });
  }

  /* 选择创建「剧集任务」还是「电影任务」 */
  var KIND_PICK = {drive: '', url: '', pwd: ''};

  function ensureKindPicker(){
    if(document.getElementById('spKindModal')) return;
    var mask = document.createElement('div');
    mask.className = 'modal-mask';
    mask.id = 'spKindModal';
    mask.innerHTML = '<div class="modal sr-kind-modal">'
      + '<div class="modal-head"><span>一键转存</span><button class="modal-x" type="button" title="关闭">×</button></div>'
      + '<div class="modal-body">'
      + '<div class="sr-kind-tip">这条分享要创建哪种任务？三种任务的识别规则和保存方式不同。</div>'
      + '<div class="sr-kind-list">'
      + '<button type="button" class="sr-kind-card" data-kind="series">'
      + '<b>剧集任务</b><span>可定时更新、按集数正则重命名，适合连载剧集 / 动漫</span></button>'
      + '<button type="button" class="sr-kind-card" data-kind="variety">'
      + '<b>综艺任务</b><span>按日期 / 第N期识别正片，自动排除加更、花絮、预告</span></button>'
      + '<button type="button" class="sr-kind-card" data-kind="movie">'
      + '<b>电影任务</b><span>只运行一次，按「片名 (年份)」建文件夹，适合电影</span></button>'
      + '</div>'
      + '</div>'
      + '<div class="modal-foot"><button class="btn" type="button" id="spKindCancel">取消</button></div>'
      + '</div>';
    document.body.appendChild(mask);
    mask.querySelector('.modal-x').onclick = closeKindPicker;
    var cancel = document.getElementById('spKindCancel');
    if(cancel) cancel.onclick = closeKindPicker;
    mask.querySelectorAll('[data-kind]').forEach(function(b){
      b.onclick = function(){
        var kind = b.getAttribute('data-kind');
        if(kind !== 'variety' && kind !== 'movie') kind = 'series';
        var p = KIND_PICK;
        closeKindPicker();
        openTaskFormPrefilled({
          name: currentKeyword(),
          drive: transferAccount(p.drive),
          share_url: p.url,
          share_code: p.pwd || '',
          task_type: kind
        });
      };
    });
  }

  function openKindPicker(drive, url, pwd){
    KIND_PICK = {drive: drive, url: url, pwd: pwd || ''};
    ensureKindPicker();
    var m = document.getElementById('spKindModal');
    if(m) m.classList.add('active');
  }

  // 任务名取搜索框里当前填写的内容（不要求已点搜索），并清理路径非法字符
  function currentKeyword(){
    var i = el('searchInput');
    var kw = i ? String(i.value || '').trim() : '';
    kw = kw.replace(/[\\/]/g, ' ').replace(/\s+/g, ' ').trim();
    if(!kw) kw = String(S.kw || '').replace(/[\\/]/g, ' ').replace(/\s+/g, ' ').trim();
    return kw;
  }

  function closeKindPicker(){
    var m = document.getElementById('spKindModal');
    if(m) m.classList.remove('active');
  }

  /* ---------- 分享内容预览（复用转存的解析逻辑） ---------- */
  var PREVIEW = { drive:'', url:'', pwd:'', type:'', ctx:null, stack:[], items:[], loading:false, err:'' };
  var PREVIEW_SEQ = 0;

  function spFileType(x){
    if(x && x.is_dir) return '文件夹';
    var n = String((x && x.name) || '');
    var i = n.lastIndexOf('.');
    if(i <= 0 || i === n.length - 1) return '未知文件';
    return n.slice(i + 1).toLowerCase();
  }

  /* 分享目录排序：文件夹在前，其余按文件名自然排序（01 < 02 < 10 < 11） */
  function spSortItems(items){
    return (items || []).slice().sort(function(a, b){
      if(!!a.is_dir !== !!b.is_dir) return a.is_dir ? -1 : 1;
      return String(a.name || '').localeCompare(String(b.name || ''), 'zh-Hans-CN', {numeric:true, sensitivity:'base'});
    });
  }

  function spCountHtml(items){
    var dirs = 0;
    (items || []).forEach(function(x){ if(x && x.is_dir) dirs++; });
    var files = (items || []).length - dirs;
    return '<span class="tr-src-count">共 ' + files + ' 个文件 · ' + dirs + ' 个文件夹</span>';
  }

  function ensurePreviewModal(){
    if(document.getElementById('searchPreviewModal')) return;
    var mask = document.createElement('div');
    mask.className = 'modal-mask';
    mask.id = 'searchPreviewModal';
    mask.innerHTML = '<div class="modal tr-source-modal">'
      + '<div class="modal-head"><span>分享内容</span><button class="modal-x" type="button" title="关闭">×</button></div>'
      + '<div class="modal-body" id="spBody"></div>'
      + '<div class="modal-foot" id="spFoot"></div>'
      + '</div>';
    document.body.appendChild(mask);
    mask.querySelector('.modal-x').onclick = closePreview;
  }

  function closePreview(){
    var m = document.getElementById('searchPreviewModal');
    if(m) m.classList.remove('active');
  }

  function openSearchPreview(url, pwd, type){
    var drive = TRANSFER_DRIVE[type];
    if(!drive){ toast('该网盘暂不支持预览', 'warning'); return; }
    var seq = ++PREVIEW_SEQ;
    checkAlive(url, pwd, type).then(function(alive){
      if(seq !== PREVIEW_SEQ) return;
      if(!alive) return;
      PREVIEW = {drive:drive, url:url, pwd:pwd, type:type, ctx:null, stack:[{id:'0', name:'根目录'}], items:[], loading:true, err:''};
      var pv = PREVIEW;
      ensurePreviewModal();
      var m = document.getElementById('searchPreviewModal');
      if(m) m.classList.add('active');
      renderPreview();
      trApi('POST', 'api/share/' + encodeURIComponent(drive) + '/resolve', {url: url, code: pwd || ''})
        .then(function(res){
          if(PREVIEW !== pv || seq !== PREVIEW_SEQ) return;
          if(!res.ok){ PREVIEW.loading = false; PREVIEW.err = trMsg(res); renderPreview(); return; }
          PREVIEW.ctx = res.data.share_ctx;
          loadPreviewItems('0');
        })
        .catch(function(e){
          if(PREVIEW !== pv || seq !== PREVIEW_SEQ) return;
          PREVIEW.loading = false; PREVIEW.err = String(e); renderPreview();
        });
    });
  }

  function loadPreviewItems(fid){
    var p = PREVIEW;
    if(!p.ctx) return;
    p.loading = true;
    p.err = '';
    renderPreview();
    trApi('POST', 'api/share/list', {drive: p.drive, share_ctx: p.ctx, folder_id: fid || '0'})
      .then(function(res){
        if(PREVIEW !== p) return;
        p.loading = false;
        if(!res.ok){ p.items = []; p.err = trMsg(res); renderPreview(); return; }
        p.items = spSortItems(res.data.items || []);
        renderPreview();
      })
      .catch(function(e){
        if(PREVIEW !== p) return;
        p.loading = false; p.err = String(e); renderPreview();
      });
  }

  function renderPreview(){
    var p = PREVIEW;
    var body = document.getElementById('spBody');
    var foot = document.getElementById('spFoot');
    if(!body || !foot) return;
    var rows = '';
    if(p.stack.length > 1){
      rows += '<tr class="tr-src-dir" data-sp-up="1"><td><span class="tr-src-name">📁 ..</span></td><td>—</td><td>—</td><td>上级目录</td></tr>';
    }
    (p.items || []).forEach(function(x){
      var isDir = !!x.is_dir;
      rows += '<tr class="' + (isDir ? 'tr-src-dir' : '') + '"' + (isDir ? ' data-sp-enter="' + escHtml(x.id) + '" data-sp-name="' + escHtml(x.name || '') + '"' : '') + '>'
        + '<td><span class="tr-src-name">' + fileTypeIcon(x.name, isDir) + ' ' + escHtml(x.name || '') + '</span></td>'
        + '<td>' + (isDir ? '—' : escHtml(fmtSize(Number(x.size) || 0))) + '</td>'
        + '<td>' + escHtml(trShortTime((Number(x.mtime) || 0) / 1000)) + '</td>'
        + '<td>' + escHtml(spFileType(x)) + '</td>'
        + '</tr>';
    });
    if(!rows) rows = '<tr><td colspan="4" class="tr-src-empty">这个目录是空的</td></tr>';
    body.innerHTML = (p.err ? '<div class="tr-err-banner">' + escHtml(zhText(p.err)) + '</div>' : '')
      + (p.loading
        ? '<div class="tr-src-empty">加载中…</div>'
        : '<table class="tr-src-table"><thead><tr><th>文件名' + spCountHtml(p.items) + '</th><th style="width:110px">大小</th><th style="width:150px">修改日期</th><th style="width:100px">文件类型</th></tr></thead><tbody>' + rows + '</tbody></table>');
    foot.innerHTML = '<button class="btn primary" type="button" id="spTransfer">一键转存</button>'
      + '<button class="btn" type="button" id="spClose" style="margin-left:auto">关闭</button>';
    body.querySelectorAll('[data-sp-enter]').forEach(function(el){
      el.onclick = function(){
        var id = el.getAttribute('data-sp-enter');
        var name = el.getAttribute('data-sp-name') || id;
        p.stack.push({id: id, name: name});
        loadPreviewItems(id);
      };
    });
    var up = body.querySelector('[data-sp-up]');
    if(up) up.onclick = function(){
      if(p.stack.length <= 1) return;
      p.stack.pop();
      loadPreviewItems(p.stack[p.stack.length - 1].id || '0');
    };
    var tBtn = document.getElementById('spTransfer');
    if(tBtn) tBtn.onclick = function(){ closePreview(); transferFromResult(p.url, p.pwd, p.type); };
    document.getElementById('spClose').onclick = closePreview;
  }

  /* ---------- 测活 ---------- */
  function checkOne(url, pwd, type, row){
    if(S.checkBusy[url]) return;
    S.checkBusy[url] = true;
    var chk = row ? row.querySelector('.sr-check') : null;
    if(chk){ chk.className = 'sr-check unknown'; chk.textContent = '检测中…'; }
    fetch('api/search/check', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({items: [{disk_type: type, url: url, password: pwd}]})
    })
      .then(function(r){ return r.json(); })
      .then(function(d){
        S.checkBusy[url] = false;
        var res = (d && d.results && d.results[0]) || null;
        if(!res){ if(chk){ chk.className = 'sr-check unknown'; chk.textContent = '测活失败'; } return; }
        S.checkMap[url] = res;
        if(chk){
          chk.className = 'sr-check ' + res.status;
          chk.textContent = res.label || res.status;
          chk.title = res.message || '';
        }
      })
      .catch(function(){
        S.checkBusy[url] = false;
        if(chk){ chk.className = 'sr-check unknown'; chk.textContent = '测活失败'; }
      });
  }

  function cancelBatchCheck(){
    if(S.batchCheck){
      S.batchCheck.stopped = true;
      S.batchCheck = null;
    }
  }

  /* 批量测活发现失效时：从当前结果和计数中移除该条（单条测活不调用） */
  function removeInvalidResult(type, url){
    if(!S.data || !S.data.merged_by_type) return;
    var arr = S.data.merged_by_type[type];
    var removed = false;
    if(Array.isArray(arr)){
      var nextArr = arr.filter(function(it){
        return String((it || {}).url || '') !== url;
      });
      removed = nextArr.length !== arr.length;
      if(nextArr.length) S.data.merged_by_type[type] = nextArr;
      else delete S.data.merged_by_type[type];
      if(removed){
        S.data.counts = S.data.counts || {};
        if(nextArr.length) S.data.counts[type] = nextArr.length;
        else delete S.data.counts[type];
        S.data.total = Math.max(0, Number(S.data.total || 0) - (arr.length - nextArr.length));
      }
    }
    var rowNode = document.querySelector('.sr-item[data-url="' + cssEsc(url) + '"]');
    if(rowNode && rowNode.parentNode) rowNode.parentNode.removeChild(rowNode);
    if(removed){
      var prevTab = S.tab;
      renderTabs();
      if(S.tab !== prevTab || !currentItems().length) renderResults();
      renderMeta();
    }
  }

  /* 串行测活当前分类全部结果：一条完成再下一条，不阻塞其他按钮；失效条目直接移除并拉黑 */
  function batchCheck(){
    if(S.batchCheck) return;
    var rows = currentItems();
    if(!rows.length){ toast('当前列表没有可检测的链接', 'info'); return; }
    var pending = rows.filter(function(r){ return !S.checkMap[r.item.url]; });
    if(!pending.length){ toast('当前列表已检测完', 'info'); return; }
    var batch = {total: pending.length, done: 0, seq: S.seq, stopped: false};
    S.batchCheck = batch;
    renderMeta();
    toast('开始串行测活 ' + batch.total + ' 条链接…', 'info');
    var idx = 0, ok = 0, bad = 0, unknown = 0;
    function finish(){
      if(S.batchCheck === batch) S.batchCheck = null;
      renderTabs();
      renderResults(true);
      renderMeta();
      toast('测活完成：有效 ' + ok + '，失效 ' + bad + '，未知 ' + unknown, 'success');
    }
    function next(){
      if(batch.stopped || S.batchCheck !== batch || S.seq !== batch.seq) return;
      if(idx >= pending.length){ finish(); return; }
      var row = pending[idx++];
      var url = String(row.item.url || '');
      var pwd = String(row.item.password || '');
      var type = row.type;
      if(!url){ setTimeout(next, 300); return; }
      var chk = document.querySelector('.sr-item[data-url="' + cssEsc(url) + '"] .sr-check');
      if(chk){ chk.className = 'sr-check unknown'; chk.textContent = '检测中…'; }
      S.checkBusy[url] = true;
      fetch('api/search/check', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({items: [{disk_type: type, url: url, password: pwd}]})
      })
        .then(function(r){ return r.json(); })
        .then(function(d){
          S.checkBusy[url] = false;
          if(batch.stopped || S.batchCheck !== batch || S.seq !== batch.seq) return;
          var res = (d && d.results && d.results[0]) || null;
          batch.done++;
          if(!res){
            unknown++;
            var node = document.querySelector('.sr-item[data-url="' + cssEsc(url) + '"] .sr-check');
            if(node){ node.className = 'sr-check unknown'; node.textContent = '测活失败'; }
          } else {
            S.checkMap[url] = res;
            if(res.status === 'invalid'){
              bad++;
              removeInvalidResult(type, url);
            } else {
              if(res.status === 'valid') ok++; else unknown++;
              updateRowCheck(url, res);
            }
          }
          if(batch.stopped || S.batchCheck !== batch || S.seq !== batch.seq) return;
          renderMeta();
          setTimeout(next, 300);
        })
        .catch(function(){
          S.checkBusy[url] = false;
          if(batch.stopped || S.batchCheck !== batch || S.seq !== batch.seq) return;
          batch.done++;
          unknown++;
          var node = document.querySelector('.sr-item[data-url="' + cssEsc(url) + '"] .sr-check');
          if(node){ node.className = 'sr-check unknown'; node.textContent = '测活失败'; }
          renderMeta();
          setTimeout(next, 300);
        });
    }
    next();
  }

  function cssEsc(s){
    if(window.CSS && CSS.escape) return CSS.escape(s);
    return String(s).replace(/["\\]/g, '\\$&');
  }

  function makeModal(title, bodyHtml, onSave, saveText){
    var mask = document.createElement('div');
    mask.className = 'modal-mask search-modal-mask';
    mask.innerHTML = '<div class="modal search-modal">'
      + '<div class="modal-head"><span>' + escHtml(title) + '</span>'
      + '<button class="modal-x" type="button" title="关闭">×</button></div>'
      + '<div class="modal-body">' + bodyHtml + '</div>'
      + '<div class="modal-foot">'
      + '<button class="btn" type="button" data-cancel>取消</button>'
      + '<button class="btn primary" type="button" data-save>' + escHtml(saveText || '保存') + '</button>'
      + '</div></div>';
    document.body.appendChild(mask);
    mask.classList.add('active');
    var x = mask.querySelector('.modal-x');
    function closeMe(){ if(mask.parentNode) mask.parentNode.removeChild(mask); }
    x.onclick = closeMe;
    mask.querySelector('[data-cancel]').onclick = closeMe;
    mask.querySelector('[data-save]').onclick = function(){
      var btn = this;
      btn.disabled = true;
      onSave(function(ok, msg){
        btn.disabled = false;
        if(ok){ closeMe(); toast(msg || '已保存', 'success'); }
        else toast(msg || '保存失败', 'danger');
      });
    };
    return mask;
  }

  /* ---------- PanSou 地址 / 部署教程弹窗 ---------- */
  var PANSOU_COMPOSE = [
    'services:',
    '  pansou:',
    '    image: ghcr.io/fish2018/pansou-web:latest',
    '    container_name: pansou',
    '    restart: unless-stopped',
    '    ports:',
    '      - "8899:80"  # 左边是宿主机端口，被占用可改成其他端口',
    '    environment:',
    '      - TZ=Asia/Shanghai',
    '      - CACHE_PATH=/app/data/cache',
    '      - LOG_PATH=/app/data/logs',
    '    volumes:',
    '      - ./config:/app/config',
    '      - ./data:/app/data'
  ].join('\n');

  function openPansouModal(){
    build();
    loadSettings().then(function(){
      var cur = (S.settings && S.settings.upstreams && S.settings.upstreams[0]) || '';
      var body = '<div class="search-modal-tip">本应用搜索功能依赖于盘搜服务，请先部署好盘搜，填入地址后才能正常使用</div>'
        + '<input id="searchPansouInput" class="search-textarea" style="height:auto;padding:10px 12px" type="url" spellcheck="false" placeholder="http://NAS地址:compose文件里填写的端口号">'
        + '<div class="search-modal-tip" style="margin-top:16px;color:#8a93a5">内置资源站每天 12:00、23:00 自动刷新，命中的资源会排在搜索结果最上方。</div>';
      var mask = makeModal('搜索设置', body, function(done){
        var addr = (el('searchPansouInput').value || '').trim().replace(/\/+$/, '');
        if(addr && !/^https?:\/\//i.test(addr)){ done(false, '地址需要以 http:// 或 https:// 开头'); return; }
        fetch('api/search/settings', {
          method: 'PUT',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({upstreams: addr ? [addr] : []})
        })
          .then(function(r){ return r.json(); })
          .then(function(d){
            if(!d.ok){ done(false, d.error || '保存失败'); return; }
            S.settings = {'upstreams': d.settings.upstreams, 'timeout': d.settings.timeout,
                          'relay1_url': d.settings.relay1_url};
            renderMeta();
            done(true, addr ? '已保存设置' : '已清空盘搜地址');
          })
          .catch(function(e){ done(false, '保存失败：' + zhText(e)); });
      }, '保存');
      var foot = mask.querySelector('.modal-foot');
      var cancelBtn = foot.querySelector('[data-cancel]');
      if(cancelBtn) cancelBtn.style.display = 'none';
      var help = document.createElement('button');
      help.type = 'button';
      help.className = 'btn primary';
      help.id = 'searchPansouHelp';
      help.textContent = '盘搜配置教程';
      foot.insertBefore(help, foot.firstChild);
      help.onclick = openPansouTutorial;
      var refreshBtn = document.createElement('button');
      refreshBtn.type = 'button';
      refreshBtn.className = 'btn primary';
      refreshBtn.id = 'searchRelayFetch';
      refreshBtn.textContent = '刷新资源站';
      refreshBtn.style.marginLeft = '8px';
      refreshBtn.style.marginRight = 'auto';
      foot.insertBefore(refreshBtn, help.nextSibling);
      refreshBtn.onclick = function(){
        if(refreshBtn.disabled) return;
        refreshBtn.disabled = true;
        refreshBtn.textContent = '刷新中…';
        function one(url){
          return fetch(url, {method: 'POST'})
            .then(function(r){ return r.json(); })
            .catch(function(e){ return {ok: false, error: String(e)}; });
        }
        Promise.all([
          one('api/search/relay/fetch'),
          one('api/search/flowus/fetch'),
          one('api/search/dyyj/fetch'),
          one('api/search/panres/fetch'),
          one('api/search/panzi/fetch')
        ]).then(function(res){
          refreshBtn.disabled = false;
          refreshBtn.textContent = '刷新资源站';
          var a = res[0] || {}, f = res[1] || {}, b = res[2] || {}, c = res[3] || {}, d = res[4] || {};
          var parts = [];
          parts.push(a.ok ? '资源站 ' + Number(a.count || 0) + ' 条'
                          : '资源站失败：' + (a.error || '未知错误'));
          parts.push(f.ok ? '资源站 ' + Number(f.count || 0) + ' 条'
                          : '资源站失败：' + (f.error || '未知错误'));
          parts.push(b.ok ? '电影云集 ' + Number(b.count || 0) + ' 条'
                          : '电影云集失败：' + (b.error || '未知错误'));
          parts.push(c.ok ? 'Github ' + Number(c.count || 0) + ' 条'
                          : 'Github失败：' + (c.error || '未知错误'));
          parts.push(d.ok ? '盘子影视 ' + Number(d.count || 0) + ' 条'
                          : '盘子影视失败：' + (d.error || '未知错误'));
          var allOk = !!(a.ok && f.ok && b.ok && c.ok && d.ok);
          toast((allOk ? '刷新完成：' : '部分失败：') + parts.join('，'),
                allOk ? 'success' : 'danger');
        });
      };
      var blocked = document.createElement('button');
      blocked.type = 'button';
      blocked.className = 'btn danger';
      blocked.id = 'searchInvalidBtn';
      blocked.textContent = '已屏蔽链接';
      blocked.style.marginLeft = '8px';
      foot.insertBefore(blocked, refreshBtn.nextSibling);
      blocked.onclick = openInvalidList;
      el('searchPansouInput').value = cur;
    });
  }

  /* 已屏蔽的失效链接：查看 / 清空 */
  function openInvalidList(){
    fetch('api/search/invalid', {cache: 'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(d){
        var count = Number((d && d.count) || 0);
        var body = '<div class="search-modal-tip">测活确认已失效的链接会记录在服务器，之后的搜索结果里不再出现。误屏蔽时可以清空记录，下次搜索会重新出现并在测活时重新检测。</div>'
          + '<div style="font-size:13px;color:#1f2430;margin:14px 0 4px">已屏蔽 <b>' + count + '</b> 条链接</div>';
        var mask = makeModal('已屏蔽链接', body, null, '关闭');
        var foot = mask.querySelector('.modal-foot');
        var cancel = foot.querySelector('[data-cancel]');
        if(cancel) cancel.style.display = 'none';
        var save = foot.querySelector('[data-save]');
        if(save) save.onclick = function(){ if(mask.parentNode) mask.parentNode.removeChild(mask); };
        var clear = document.createElement('button');
        clear.type = 'button';
        clear.className = 'btn danger';
        clear.textContent = '清空记录';
        clear.style.marginRight = 'auto';
        clear.onclick = function(){
          if(!count){ toast('没有可清空的记录', 'info'); return; }
          confirmAction('确定清空全部的已屏蔽链接？清空后下次搜索会重新出现，并在测活时重新检测。', {
            title: '清空屏蔽记录',
            okText: '清空',
            okCls: 'danger',
            tone: 'danger'
          }).then(function(ok){
            if(!ok) return;
            fetch('api/search/invalid', {method: 'DELETE'})
              .then(function(r){ return r.json(); })
              .then(function(){
                if(mask.parentNode) mask.parentNode.removeChild(mask);
                toast('已清空屏蔽记录', 'success');
              })
              .catch(function(){ toast('清空失败', 'danger'); });
          });
        };
        foot.insertBefore(clear, foot.firstChild);
      })
      .catch(function(){ toast('读取屏蔽记录失败', 'danger'); });
  }

  function openPansouTutorial(){
    var mask = document.createElement('div');
    mask.className = 'modal-mask search-modal-mask';
    mask.innerHTML = '<div class="modal search-modal search-tutorial">'
      + '<div class="modal-head"><span>如何配置盘搜？</span>'
      + '<button class="modal-x" type="button" title="关闭">×</button></div>'
      + '<div class="modal-body">'
      + '<div class="search-modal-tip">本应用用盘搜作为搜索后端。无需额外配置。按下面步骤在飞牛上部署，然后把地址填回上一页即可。</div>'
      + '<div class="stp"><b>1. 打开飞牛「Docker」应用</b></div>'
      + '<div class="stp"><b>2. 新建项目</b><br>在 Docker 左侧菜单进入「compose」，点击右上角「新建项目」。</div>'
      + '<div class="stp"><b>3. 填写项目信息</b><br>项目名称：pansou<br>存储路径：选择你自定义的 Docker 存储空间（例如 Docker/pansou）<br>Compose 内容：粘贴下面的配置</div>'
      + '<div class="stp-code"><button type="button" class="btn" data-copy>复制</button><pre>' + escHtml(PANSOU_COMPOSE) + '</pre></div>'
      + '<div class="stp">填写完成后勾选左下角「创建项目后立即启动」</div>'
      + '<div class="stp"><b>4. 部署</b><br>点击右下角「确认」，等待容器状态变为「运行中」。</div>'
      + '<div class="stp"><b>5. 验证</b><br>浏览器打开 http://NAS地址:8899，能看到 PanSou 的搜索页面就说明部署成功。</div>'
      + '<div class="stp"><b>6. 填回地址</b><br>回到搜索面板，点「搜索设置」按钮，填入：<br><code>http://NAS地址:compose文件里填写的端口号</code></div>'
      + '</div>'
      + '<div class="modal-foot"><button class="btn primary" type="button" data-ok>知道了</button></div>'
      + '</div>';
    document.body.appendChild(mask);
    mask.classList.add('active');
    function closeMe(){ if(mask.parentNode) mask.parentNode.removeChild(mask); }
    mask.querySelector('.modal-x').onclick = closeMe;
    mask.querySelector('[data-ok]').onclick = closeMe;
    mask.querySelector('[data-copy]').onclick = function(){
      var ta = document.createElement('textarea');
      ta.value = PANSOU_COMPOSE;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try{ document.execCommand('copy'); toast('已复制 Compose 配置', 'success'); }
      catch(e){ toast('复制失败，请手动选择', 'danger'); }
      document.body.removeChild(ta);
    };
  }

  window.openSearchPanel = openSearchPanel;
})();
