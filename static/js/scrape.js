/* 刮削：一次性向导（选目录 → 选类别 → 确认作品 → 匹配 → 刮削） */
var SC = {
  step: 1,
  phase: 'wizard',      // wizard | running | result
  accounts: null,
  draft: null,
  scanning: false,
  scanFound: 0,
  rescanBusy: false,
  taskId: 0,
  task: null,
  items: [],
  pollTimer: null,
  logTimer: null,
  logFollow: true,
  logLastKey: '',
  logsOpen: false,
  logs: [],
  renameItemId: 0,
  renameActions: [],
  renameChecked: {}
};
var SC_API = 'api/scrape';
var SC_LAST_KEY = 'scrape_last_choice';

function scEsc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
    return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
  });
}

function scImg(url) {
  if (!url) return '';
  return SC_API + '/image?url=' + encodeURIComponent(url);
}

/* TMDB 网页里的图片地址（www.themoviedb.org/t/p/...）自动纠正到官方图床 */
function scNormImgUrl(url) {
  var u = String(url == null ? '' : url).trim();
  if (!u) return '';
  return u.replace(/^https?:\/\/(?:www\.)?themoviedb\.org\/t\/p\//i,
                   'https://image.tmdb.org/t/p/');
}

/* 设置预览图地址；空地址时清空而不是留一个裂图 */
function scSetThumbSrc(img, url) {
  if (!img) return;
  url = String(url == null ? '' : url).trim();
  if (!url) {
    img.removeAttribute('src');
    img.classList.remove('sc-thumb-failed');
    var n = img.nextSibling;
    if (n && n.nodeType === 1 && n.className === 'sc-thumb-err'
        && n.parentNode) n.parentNode.removeChild(n);
    return;
  }
  img.src = url;
}

/* 预览图加载失败时在旁边提示，加载成功后清除，避免只显示一个裂图 */
function scThumbWatch(img) {
  if (!img) return;
  function clearTip() {
    var n = img.nextSibling;
    if (n && n.nodeType === 1 && n.className === 'sc-thumb-err'
        && n.parentNode) {
      n.parentNode.removeChild(n);
    }
    img.classList.remove('sc-thumb-failed');
  }
  function failTip() {
    clearTip();
    img.classList.add('sc-thumb-failed');
    var sp = document.createElement('span');
    sp.className = 'sc-thumb-err';
    sp.textContent = '图片加载失败，请检查地址';
    if (img.parentNode) img.parentNode.insertBefore(sp, img.nextSibling);
  }
  img.onload = clearTip;
  img.onerror = failTip;
  // 已经加载失败的图（打开弹窗时地址就是坏的）不会再次触发 onerror
  if (img.getAttribute('src') && img.complete && !img.naturalWidth) failTip();
}

/* 当前条目的编辑数据：本次会话保存的 _metaOverride，或草稿/服务端带回的 meta_override */
function scItemOverride(it) {
  return (it && (it._metaOverride || it.meta_override)) || null;
}

/* 能否进入整理/生成：匹配了 TMDB，或手动编辑过元信息（_manual） */
function scIsReady(it) {
  return !!it && !it._skip && (!!it.tmdb_id || !!it._manual);
}

/* ---------- Digital Order（TMDB Episode Group type=4） ---------- */
/* 候选是否 Digital 来源 */
function scIsDigital(s) {
  return !!(s && s.order === 'digital' && s.group_id);
}

/* 分集缓存键：播出顺序用 tmdb_id，Digital 用 tmdb_id:group_id */
function scEpKey(id, gid) {
  return String(id || 0) + (gid ? ':' + String(gid) : '');
}

/* 当前作品是否选中的就是这个来源（避免同 id 的播出/Digital 互相误判「已采用」） */
function scSameSource(it, s) {
  if (!it || !s) return false;
  if ((parseInt(it.tmdb_id || 0, 10) || 0) !== (parseInt(s.id || 0, 10) || 0)) return false;
  var cur = String(it._orderGroup || '');
  return cur === (scIsDigital(s) ? String(s.group_id || '') : '');
}

/* 该作品已拉到的 Digital 分组 */
function scDigitalList(it, id) {
  var m = (it && it._absGroups) || {};
  return m[String(id)] || [];
}

/* 选中某条普通结果后，按需拉它的 Digital 分组（只在选中时查一次） */
function scLoadDigitalGroups(it, id) {
  if (!it || it.kind !== 'tv' || !id) return Promise.resolve([]);
  it._absGroups = it._absGroups || {};
  it._absLoading = it._absLoading || {};
  var k = String(id);
  if (it._absGroups[k] || it._absLoading[k]) {
    return Promise.resolve(scDigitalList(it, id));
  }
  it._absLoading[k] = true;
  return scApi('/tmdb/digital', {tmdb_id: id}).then(function (res) {
    delete it._absLoading[k];
    it._absGroups[k] = res.groups || [];
    return it._absGroups[k];
  }).catch(function () {
    delete it._absLoading[k];
    it._absGroups[k] = [];
    return [];
  });
}

/* 由普通结果 + 分组生成一条「Digital」候选 */
function scDigitalCandidate(base, g) {
  var o = Object.assign({}, base);
  o.order = 'digital';
  o.group_id = g.id;
  o.group_name = g.name || '';
  o.group_label = scDigitalGroupName(g.name || '');
  o.group_count = g.group_count || 0;
  o.episode_count = g.episode_count || 0;
  return o;
}

/* Digital 分组名中文化：品牌用通用写法（Netflix / B站 / Crunchyroll / Tubi…），
   说明性文字翻成中文，BiliBili 后面多余的 China 去掉；认不出的英文名退回
   「数字版分组 N」，保证界面上不出现英文分组名 */
var SC_DIG_NAME_WHOLE = {
  'pops kids': 'POPS Kids',
  'digital order': '数字版顺序',
  'digital stream order': '数字流媒体顺序',
  'digital re-screening': '数字重映',
  'digital rescreening': '数字重映',
  'taiwan web broadcast': '台湾网络播出',
  'web broadcast': '网络播出',
  'english streaming order': '英文流媒体顺序',
  'dragon ball recut (sagas)': '龙珠重剪版（篇章）',
  'dragon ball yabaï': '龙珠（法国粉丝剪辑版）',
  'kaï': '法国粉丝重剪版',
  'rebuild of naruto': '火影忍者重制版'
};
var SC_DIG_NAME_WORDS = [
  [/digital\s*re-?screening/gi, '数字重映'],
  [/digital\s*stream\s*order/gi, '数字流媒体顺序'],
  [/digital\s*order/gi, '数字版顺序'],
  [/stream\s*order/gi, '流媒体顺序'],
  [/web\s*broadcast/gi, '网络播出'],
  [/english\s*streaming\s*order/gi, '英文流媒体顺序'],
  [/episode\s*sel(?:ection)?[a-z]*/gi, '分集精选'],
  [/old\s*order/gi, '旧顺序'],
  [/new\s*order/gi, '新顺序'],
  [/story\s*arc/gi, '故事篇章'],
  [/\bdubbed\b|\bdub\b/gi, '配音版'],
  [/\bchina\b/gi, ''],
  [/\btaiwan\b/gi, '台湾'],
  [/\bbilibili\b/gi, 'B站'],
  [/\btencent\b/gi, '腾讯视频'],
  [/\bnetflix\b/gi, 'Netflix'],
  [/\bcrunchyroll\b/gi, 'Crunchyroll'],
  [/\btubi\b/gi, 'Tubi'],
  [/\bprime\s*video\b/gi, 'Prime Video'],
  [/\bdisney\s*\+?/gi, 'Disney+'],
  [/\bapple\s*tv\b/gi, 'Apple TV'],
  [/\bhulu\b/gi, 'Hulu'],
  [/\bamazon\b/gi, 'Amazon'],
  [/\bhbo\b/gi, 'HBO'],
  [/\bdigital\b/gi, '数字版']
];
var SC_DIG_KEEP = ['B站', 'Netflix', 'Crunchyroll', 'Tubi', 'POPS Kids',
  'Prime Video', 'Disney+', 'Apple TV', 'Hulu', 'Amazon', 'HBO'];

function scDigitalGroupName(name, idx) {
  var fallback = '数字版分组' + (idx != null ? ' ' + (idx + 1) : '');
  var raw = String(name || '').trim();
  if (!raw) return fallback;
  if (/[\u4e00-\u9fff]/.test(raw)) return raw;   // 已是中文名（如「原始剧情」「TV版本」）
  var s = raw.replace(/…|\.\.\./g, '').replace(/\s+/g, ' ').trim();
  var whole = SC_DIG_NAME_WHOLE[s.toLowerCase()];
  if (whole) return whole;
  SC_DIG_NAME_WORDS.forEach(function (w) { s = s.replace(w[0], w[1]); });
  s = s.replace(/\(\s*\)/g, '').replace(/（\s*）/g, '')
    .replace(/\s*\(\s*/g, '（').replace(/\s*\)\s*/g, '）')
    .replace(/\s*\/\s*/g, ' / ').replace(/\s{2,}/g, ' ')
    .replace(/^\s+|\s+$/g, '');
  // 品牌 + 空格 + 中文说明（Tubi 配音版）统一成括号写法（Tubi（配音版））
  s = s.replace(
    /^([A-Za-z][A-Za-z0-9+&.\s\/]*?)\s+(配音版|旧顺序|新顺序|分集精选|数字重映|网络播出)$/,
    '$1（$2）');
  // 剩下的英文只允许是保留的品牌名，否则用分组序号代替
  var left = s;
  SC_DIG_KEEP.forEach(function (b) {
    left = left.replace(new RegExp(b.replace(/\+/g, '\\+'), 'gi'), '');
  });
  left = left.replace(/[\u4e00-\u9fff\s\d（）()·\/、，,+\-&:：]/g, '');
  if (/[A-Za-zÀ-ÖØ-öø-ÿ]/.test(left)) return fallback;
  return s || fallback;
}

/* 某条数字版候选的显示名：能从分组列表里找到它就用序号兜底，保证和左侧
   候选行显示同一个名字 */
function scDigitalLabel(s) {
  if (!s) return '数字版';
  var it = SC.batch ? scBatchItem()
    : (SC.draft && SC.draft.items ? SC.draft.items[SC.selIdx] : null);
  var list = scDigitalList(it, s.id);
  for (var i = 0; i < list.length; i++) {
    if (String(list[i].id) === String(s.group_id)) {
      return scDigitalGroupName(list[i].name, i);
    }
  }
  return s.group_label || scDigitalGroupName(s.group_name);
}

/* 已匹配作品的兜底候选：搜索结果里没有它时（按编号匹配、换了关键词、
   结果超过一页等），右侧仍要显示当初匹配到的 TMDB 元信息。
   同一作品复用同一个对象，详情只拉一次，来回点上一条/下一条不重复请求 */
function scMatchedCandidate(it) {
  if (!it) return null;
  var tid = parseInt(it.tmdb_id, 10) || 0;
  var kind = it.tmdb_kind || it.kind || 'movie';
  var gid = String(it._orderGroup || '');
  var cur = it._matchedSel;
  if (cur && String(cur.id) === String(tid)
      && String(cur.kind || '') === String(kind)
      && String(cur.group_id || '') === gid) {
    return cur;
  }
  var o = {
    id: tid,
    kind: kind,
    title: it.tmdb_title || it.name || '',
    year: it.tmdb_year || '',
    poster: it.poster_url || '',
    overview: '',
    rating: 0,
    order: it._order || '',
    group_id: gid,
    group_name: scDigitalGroupName(it._orderName || ''),
    group_label: scDigitalGroupName(it._orderName || ''),
    _matchedFallback: true
  };
  it._matchedSel = o;
  return o;
}

/* Digital 候选行（搜索结果列表里与普通结果并列） */
function scDigitalRowHtml(base, g, active, idx) {
  var label = scDigitalGroupName(g.name, idx);
  return '<div class="sc-res-row sc-digital-row' + (active ? ' active' : '')
    + '" data-rid="' + base.id + '" data-gid="' + scEsc(g.id) + '"'
    + ' title="按数字版分组取季集（季号按分组顺序）">'
    + '<span class="nm">' + scEsc(label) + '</span>'
    + '<span class="yr">数字版</span>'
    + '<span class="cast">' + (g.episode_count || 0) + ' 集'
    + ((g.group_count || 0) > 0 ? ' · ' + g.group_count + ' 季' : '')
    + '</span></div>';
}

/* 没有 TMDB 结果时编辑元信息用的占位结果（tmdb_id=0） */
function scManualResult(it) {
  it = it || {};
  return {
    id: 0, kind: it.kind || 'tv',
    title: it.name || '', year: it.year || '',
    poster: '', poster_url: it.poster_url || ''
  };
}

/* 编辑元信息里设置的自定义海报：本地上传走 override/image，URL 走图片代理 */
function scMetaPosterSrc(ov) {
  if (!ov) return '';
  var mode = ov.poster_mode || (ov.poster_local ? 'local' : (ov.poster_url ? 'url' : 'tmdb'));
  if (mode === 'local' && ov.poster_local) return SC_API + '/override/image/' + ov.poster_local;
  if (mode === 'url' && ov.poster_url) return scImg(scNormImgUrl(ov.poster_url));
  return '';
}

/* 详情预览大图：当前预览的就是已编辑的条目时优先自定义主海报，否则回 TMDB */
function scPreviewPosterSrc(it, r, fallback) {
  var bound = !it || !r || !Number(it.tmdb_id || 0)
    || String(it.tmdb_id) === String(r.id);
  var ov = bound ? scItemOverride(it)
    : scMetaResultOverride(it, r && r.id);
  var src = scMetaPosterSrc(ov);
  if (src) return src;
  return fallback ? scImg(fallback) : '';
}

/* 某一季的自定义季海报（编辑元信息里给该季单独设过才生效） */
function scSeasonPosterSrc(it, no) {
  var ov = scItemOverride(it) || {};
  var so = (ov.seasons || {})[String(parseInt(no, 10) || 0)] || {};
  return scMetaPosterSrc(so);
}

/* 详情预览的展示字段：当前预览的就是编辑过的条目时，标题/年份/评分/时长/类型/主演/简介优先用编辑值 */
function scPreviewFields(it, r, d) {
  d = d || {};
  var bound = !it || !r || !Number(it.tmdb_id || 0)
    || String(it.tmdb_id) === String(r.id);
  var ov = bound ? (scItemOverride(it) || {})
    : (scMetaResultOverride(it, r && r.id) || {});
  function pick(key, fallback) {
    var v = ov[key];
    if (v === undefined || v === null || v === '') return fallback;
    if (Object.prototype.toString.call(v) === '[object Array]') return v.length ? v : fallback;
    return v;
  }
  function list(v) {
    if (Object.prototype.toString.call(v) === '[object Array]') return v;
    return String(v || '').split(/[、,，/|]+/).map(function (x) {
      return x.trim();
    }).filter(Boolean);
  }
  return {
    title: pick('title', d.title || r.title),
    year: pick('year', d.year || r.year),
    rating: pick('rating', d.rating || r.rating),
    runtime: pick('runtime', d.runtime || r.runtime || 0),
    genres: list(pick('genres', d.genres || r.genres || [])),
    actors: scActorNames(list(pick('actors', d.actors || r.actors || []))),
    overview: pick('plot', d.overview || r.overview || '')
  };
}

function scKindWord(k) {
  return k === 'tv' ? '剧集' : (k === 'movie' ? '电影' : '作品');
}

function scCatWord(c) {
  return {movie: '电影', tv: '剧集', mixed: '混合', variety: '综艺', anime: '剧集'}[c] || '剧集';
}

function scStatusWord(st) {
  return {
    pending: '等待中', running: '刮削中', done: '已完成',
    failed: '失败', cancelled: '已取消', paused: '已暂停'
  }[st] || st || '等待中';
}

function scApi(path, body, method) {
  var opt = {method: method || (body === undefined ? 'GET' : 'POST')};
  if (body !== undefined) {
    opt.headers = {'Content-Type': 'application/json'};
    opt.body = JSON.stringify(body);
  }
  return fetch(SC_API + path, opt).then(function (r) {
    return r.json().catch(function () { return {}; }).then(function (d) {
      if (!r.ok) {
        var msg = (d && d.detail && (d.detail.message || d.detail)) || ('HTTP ' + r.status);
        throw new Error(msg);
      }
      return d;
    });
  });
}

/* ---------- 首页按钮 ---------- */
function renderScrapeFab() {
  var host = $('homeScrapeFab');
  if (!host) return;
  if (host.querySelector('button')) return;
  var btn = document.createElement('button');
  btn.className = 'fab-share fab-scrape-home';
  btn.setAttribute('data-tip', '刮削中心：刮削影视元数据');
  btn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
    + '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/>'
    + '<path d="M8.5 4.5v15"/><path d="M15.5 4.5v15"/>'
    + '<path d="M3.5 9h5"/><path d="M3.5 15h5"/><path d="M15.5 9h5"/><path d="M15.5 15h5"/></svg>';
  btn.onclick = openScrapeCenter;
  host.appendChild(btn);
}

/* ---------- 打开 / 关闭 ---------- */
/* 连接 TMDB 状态弹窗：点击刮削中心后立即显示，实测完自动关闭 */
var SC_TMDB_CONN = { seq: 0, slowTimer: 0, timer: 0 };

function scTmdbConnClearTimers() {
  if (SC_TMDB_CONN.slowTimer) {
    clearTimeout(SC_TMDB_CONN.slowTimer);
    SC_TMDB_CONN.slowTimer = 0;
  }
  if (SC_TMDB_CONN.timer) {
    clearTimeout(SC_TMDB_CONN.timer);
    SC_TMDB_CONN.timer = 0;
  }
}

function scTmdbConnCancel() {
  SC_TMDB_CONN.seq++;
  scTmdbConnClearTimers();
}

function scTmdbConnClose() {
  var m = $('scTmdbConnModal');
  if (m) m.classList.remove('active');
}

function scTmdbConnOpen() {
  var m = $('scTmdbConnModal');
  if (!m) return null;
  m.classList.add('active');
  // 交给 ModalLayer 登记层级：后打开的窗口一定在最上面
  if (window.ModalLayer && window.ModalLayer.open) window.ModalLayer.open(m);
  if (typeof bringFloatFront === 'function') bringFloatFront(m);
  var x = m.querySelector('.modal-x');
  if (x) {
    x.onclick = function (ev) {
      ev.stopPropagation();
      scTmdbConnCancel();   // 关掉后不再自动打开刮削中心
      scTmdbConnClose();
    };
  }
  return m;
}

function scTmdbConnLoading(text) {
  var title = $('scTmdbConnTitle');
  if (title) title.textContent = '正在连接 TMDB';
  var body = $('scTmdbConnBody');
  if (body) {
    body.innerHTML = '<div class="sc-tmdb-conn">'
      + '<span class="sc-tmdb-conn-spin"></span>'
      + '<div class="sc-tmdb-conn-text">'
      + scEsc(text || '正在测试 TMDB 连通性，请稍候…') + '</div>'
      + '</div>';
  }
  var foot = $('scTmdbConnFoot');
  if (foot) {
    foot.innerHTML = '<button type="button" class="btn" id="scTmdbConnCancel">取消</button>';
    var b = $('scTmdbConnCancel');
    if (b) b.onclick = function () {
      scTmdbConnCancel();
      scTmdbConnClose();
    };
  }
}

function scTmdbConnError(msg) {
  var title = $('scTmdbConnTitle');
  if (title) title.textContent = '无法连接 TMDB';
  var body = $('scTmdbConnBody');
  if (body) {
    body.innerHTML = '<div class="sc-tmdb-conn sc-tmdb-conn-fail">'
      + '<div class="sc-tmdb-conn-err">' + scEsc(msg || '连接 TMDB 失败') + '</div>'
      + '<div class="sc-tmdb-conn-hint">刮削中心需要连接 TMDB 才能使用。'
      + '可以重试，或到 TMDB 配置里检查 API Key 和代理地址。</div>'
      + '</div>';
  }
  var foot = $('scTmdbConnFoot');
  if (foot) {
    foot.innerHTML = '<button type="button" class="btn" id="scTmdbConnCfg">去配置</button>'
      + '<button type="button" class="btn primary" id="scTmdbConnRetry">重试</button>';
    var cfg = $('scTmdbConnCfg');
    if (cfg) cfg.onclick = function () {
      scTmdbConnCancel();
      scTmdbConnClose();
      window.__scrapeAfterTmdb = true;
      if (typeof openTmdbModal === 'function') openTmdbModal();
    };
    var retry = $('scTmdbConnRetry');
    if (retry) retry.onclick = function () { scConnectTmdbThenOpen(); };
  }
}

/* 实测 TMDB：先看是否配置了 Key，再请求后端测试接口 */
function scTmdbProbe() {
  return fetch('api/movie/config', {cache: 'no-store'})
    .then(function (r) { return r.json().catch(function () { return {}; }); })
    .then(function (d) {
      if (!d || !d.configured) {
        return {ok: false, msg: '还没有配置 TMDB API Key。'};
      }
      return fetch('api/movie/test', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: '{}'
      }).then(function (r) {
        return r.json().catch(function () { return {}; })
          .then(function (j) {
            if (r.ok) return {ok: true};
            var msg = (j && j.detail && (j.detail.message || j.detail))
              || ('TMDB 测试返回 HTTP ' + r.status);
            return {ok: false, msg: msg};
          });
      });
    })
    .catch(function (e) {
      return {ok: false,
              msg: '无法连接应用服务或 TMDB 测试请求失败：'
                   + (e && e.message ? e.message : '网络异常')};
    });
}

/* 点击刮削中心：先显示连接弹窗，测试通过再打开 */
function scConnectTmdbThenOpen() {
  var seq = ++SC_TMDB_CONN.seq;
  scTmdbConnClearTimers();
  scTmdbConnOpen();
  scTmdbConnLoading();
  // TMDB 正常 <2 秒，后端实测失败最长约 25 秒；15 秒时提示「较慢」，
  // 40 秒才兜底判定超时，避免抢在后端真实原因之前报超时
  SC_TMDB_CONN.slowTimer = setTimeout(function () {
    if (seq !== SC_TMDB_CONN.seq) return;
    scTmdbConnLoading('TMDB 响应较慢，仍在尝试连接…（最多等待 40 秒）');
  }, 15000);
  SC_TMDB_CONN.timer = setTimeout(function () {
    if (seq !== SC_TMDB_CONN.seq) return;
    SC_TMDB_CONN.timer = 0;
    scTmdbConnError('连接 TMDB 超时（40 秒无响应）。');
  }, 40000);
  scTmdbProbe().then(function (res) {
    if (seq !== SC_TMDB_CONN.seq) return;   // 用户已取消或点了重试
    scTmdbConnClearTimers();
    if (!res.ok) { scTmdbConnError(res.msg); return; }
    scTmdbConnClose();
    scShowScrapeCenter();
  });
}

function scShowScrapeCenter() {
  var m = $('scrapeModal');
  if (!m) return;
  m.classList.add('active');
  if (typeof bringFloatFront === 'function') bringFloatFront(m);
  // 先显示「恢复中」占位，避免先闪一下第 1 步；
  // 恢复任务/草稿的过程异步进行，数据好了再直接渲染上次停留的页面。
  SC.restoring = true;
  resetScrape(true);
  loadScrapeAccounts();
  scResumeActive();
}

function renderScrapeRestoring() {
  scSetHeadStatus('读取中', '');
  var body = $('scrapeBody');
  if (body) body.innerHTML = '<div class="sc-empty" style="padding:60px 0">正在恢复上次进度…</div>';
  var foot = $('scrapeFoot');
  if (foot) foot.innerHTML = '';
}

function openScrapeCenter() {
  if (!$('scrapeModal')) return;
  scConnectTmdbThenOpen();
}

function scOpenRunPage(taskId) {
  SC.restoring = false;
  SC.taskId = taskId;
  SC.prog = null;
  scRememberRun(taskId);
  SC.step = 5;
  SC.phase = 'running';
  SC.run = null;
  renderScrapeRunning();
  ensureScrapePoll();
  loadScrapeRunning();
}

var SC_LAST_RUN_KEY = 'scrape_last_run';

function scRememberRun(taskId) {
  try {
    localStorage.setItem(SC_LAST_RUN_KEY, JSON.stringify({
      id: taskId, ts: Math.floor(Date.now() / 1000)
    }));
  } catch (e) {}
}

function scForgetRun() {
  try { localStorage.removeItem(SC_LAST_RUN_KEY); } catch (e) {}
}

function scResumeActive() {
  // 1) 有正在进行的任务 → 直接进运行页
  fetch('api/scrape/tasks/active', {cache: 'no-store'})
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (d && d.task) {
        SC.restoring = false;
        scOpenRunPage(d.task.id);
        return true;
      }
      // 2) 本次会话刚看过的任务（8 小时内）也回到运行页，便于撤销整理/看结果
      var last = null;
      try { last = JSON.parse(localStorage.getItem(SC_LAST_RUN_KEY) || 'null'); } catch (e) {}
      if (!last || !last.id) return false;
      if (Math.abs(Math.floor(Date.now() / 1000) - (last.ts || 0)) > 8 * 3600) {
        scForgetRun();
        return false;
      }
      return scApi('/tasks/' + last.id).then(function (dd) {
        if (dd && dd.task) {
          SC.restoring = false;
          scOpenRunPage(last.id);
          return true;
        }
        scForgetRun();
        return false;
      }).catch(function () { scForgetRun(); return false; });
    })
    .then(function (handled) {
      // 3) 没有运行中的任务 → 恢复服务端保存的向导草稿（回到之前那一步）
      if (handled) return;
      return scDraftLoad().then(function (ok) {
        if (ok) return true;
        // 没有可恢复的草稿：这时才显示第 1 步
        SC.restoring = false;
        resetScrape(false);
        return false;
      });
    })
    .catch(function () {
      if (!SC.restoring) return;
      SC.restoring = false;
      resetScrape(false);
    });
}

function resetScrape(keepLast) {
  clearScrapePoll();
  SC.phase = 'wizard';
  SC.step = 1;
  SC.scanning = false;
  SC.scanFound = 0;
  SC.taskId = 0;
  SC.task = null;
  SC.items = [];
  SC.logsOpen = false;
  SC.logs = [];
  SC.selIdx = 0;
  SC.paneLoading = false;
  SC.expandedGroup = null;
  SC.expandedItem = null;
  SC.seasonPane = null;
  SC.rnPreview = null;
  SC.rnPlanToken = null;
  SC.rnItems = null;
  SC.rnExpanded = null;
  SC.rnLoading = false;
  SC.rnPrep = null;
  SC.rnDup = [];
  SC.rnSeq = 0;
  SC.rnScroll = null;
  SC.rnCollapsed = {};
  SC.rnDirOpen = {};
  SC.run = null;
  SC.runOpen = {};
  SC.runSeasonOpen = {};
  SC.runLogs = false;
  SC.logTab = 'all';
  SC.logPage = 1;
  SC.logData = null;
  var last = {};
  if (keepLast) {
    try { last = JSON.parse(localStorage.getItem(SC_LAST_KEY) || '{}') || {}; } catch (e) {}
  }
  SC.draft = {
    source_type: last.source_type || 'cloud',
    drive: last.drive || '',
    source_path: last.source_path || '',
    source_id: last.source_id || '',
    category: last.category === 'anime' ? 'tv' : (last.category || 'tv'),
    name: '',
    overwrite: true,
    include_thumb: true,
    auto_rename: true,
    items: []
  };
  renderScrape();
}

function scDropPlan() {
  var token = SC.rnPlanToken;
  SC.rnPlanToken = null;
  if (!token) return Promise.resolve();
  return scApi('/rename/plans/' + encodeURIComponent(token), undefined, 'DELETE')
    .catch(function () {});
}

function closeScrapeCenter() {
  // 关闭弹窗 = 后台运行：任务继续执行，记录保留，重新打开可回到运行页
  // 只有还在向导阶段（未创建任务）才丢弃整理计划，已提交的任务仍需该计划
  SC.restoring = false;
  if (SC.phase === 'wizard' && !SC.taskId) scDropPlan();
  scStopLivePoll();
  scStopLogPoll();
  scSetHeadStatus('');
  var m = $('scrapeModal');
  if (m) m.classList.remove('active');
  if (SC.phase === 'wizard' && !SC.taskId) resetScrape(false);
}

/* ---------- 通用 ---------- */
function scSteps() {
  var names = ['选目录', '选类别', '匹配', '预览', '刮削'];
  var html = '<div class="sc-steps">';
  for (var i = 0; i < names.length; i++) {
    var n = i + 1;
    var cls = n < SC.step ? 'done' : (n === SC.step ? 'on' : '');
    html += '<span class="' + cls + '"><i>' + n + '</i>' + names[i] + '</span>';
  }
  return html + '</div>';
}

function renderScrape() {
  if (SC.restoring) return renderScrapeRestoring();
  if (SC.phase !== 'running') scSetHeadStatus('');
  if (SC.phase === 'running') return renderScrapeRunning();
  if (SC.phase === 'result') return renderScrapeResult();
  if (SC.step === 1) return renderStep1();
  if (SC.step === 2) return renderStep2();
  if (SC.step === 3) return renderStep3();
  if (SC.step === 4) return renderStep4();
}

function scSaveLast() {
  try {
    localStorage.setItem(SC_LAST_KEY, JSON.stringify({
      source_type: SC.draft.source_type,
      drive: SC.draft.drive,
      source_path: SC.draft.source_path,
      source_id: SC.draft.source_id,
      category: SC.draft.category
    }));
  } catch (e) {}
}

/* ---------- 向导草稿：服务端持久化（第 1-4 步） ----------
   刷新/重启/关闭重开都回到原步骤；开始刮削或实际更换
   来源/网盘/目录/类别后才清除。 */
var SC_DRAFT_TIMER = null;
var SC_DRAFT_LAST = '';
var SC_DRAFT_RESTORING = false;
var SC_DRAFT_CHAIN = Promise.resolve();
/* 当前服务端草稿对应的来源快照：只在恢复草稿、扫描完成、清除草稿时更新，
   第 1/2 步里改目录不会动它，用来判断「是否真的换了来源」 */
var SC_DRAFT_BASE = null;

function scDraftSrc(o) {
  return {
    source_type: String((o && o.source_type) || ''),
    drive: String((o && o.drive) || ''),
    source_id: String((o && o.source_id) || '0'),
    source_path: String((o && o.source_path) || ''),
    category: String((o && o.category) || '')
  };
}

function scDraftSourceChanged() {
  if (!SC_DRAFT_BASE) return false;
  var a = SC_DRAFT_BASE, b = scDraftSrc(SC.draft || {});
  return a.source_type !== b.source_type || a.drive !== b.drive
    || a.source_id !== b.source_id || a.source_path !== b.source_path
    || a.category !== b.category;
}

function scDraftSnapshot() {
  var d = SC.draft || {};
  var items = (d.items || []).map(function (it) {
    var o = {};
    Object.keys(it || {}).forEach(function (k) {
      // 搜索结果/详情/季集缓存可以重拉，不写进草稿，避免体积过大
      if (k === '_epsCache' || k === '_results' || k === '_detail'
          || k === '_selResult' || k === '_searching' || k === '_detailLoading'
          || k === '_searched' || k === '_matchedSel') return;
      o[k] = it[k];
    });
    return o;
  });
  return {
    v: 1,
    step: SC.step,
    selIdx: SC.selIdx || 0,
    expandedGroup: SC.expandedGroup || null,
    expandedItem: (typeof SC.expandedItem === 'number' ? SC.expandedItem : null),
    source_type: d.source_type || 'local',
    drive: d.drive || '',
    source_id: d.source_id || '0',
    source_path: d.source_path || '',
    category: d.category || 'tv',
    name: d.name || '',
    overwrite: true,
    include_thumb: true,
    auto_rename: !!d.auto_rename,
    items: items
  };
}

function scDraftFlush() {
  if (SC_DRAFT_TIMER) { clearTimeout(SC_DRAFT_TIMER); SC_DRAFT_TIMER = null; }
  if (SC.restoring || SC_DRAFT_RESTORING || SC.phase !== 'wizard' || SC.taskId) return;
  if (SC.step < 1 || SC.step > 4) return;
  var draft = scDraftSnapshot();
  var text;
  try { text = JSON.stringify(draft); } catch (e) { return; }
  if (text === SC_DRAFT_LAST) return;
  SC_DRAFT_LAST = text;
  // 串行发送，保证后一次保存一定覆盖前一次，避免并发请求乱序
  SC_DRAFT_CHAIN = SC_DRAFT_CHAIN.then(function () {
    return fetch(SC_API + '/draft', {
      method: 'PUT',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({payload: draft})
    });
  }).catch(function () { SC_DRAFT_LAST = ''; });
}

function scDraftSchedule(immediate) {
  if (SC.restoring || SC_DRAFT_RESTORING || SC.phase !== 'wizard' || SC.taskId) return;
  if (SC.step < 1 || SC.step > 4) return;
  if (immediate) { scDraftFlush(); return; }
  if (SC_DRAFT_TIMER) clearTimeout(SC_DRAFT_TIMER);
  SC_DRAFT_TIMER = setTimeout(scDraftFlush, 800);
}

function scDraftClear() {
  if (SC_DRAFT_TIMER) { clearTimeout(SC_DRAFT_TIMER); SC_DRAFT_TIMER = null; }
  SC_DRAFT_LAST = '';
  SC_DRAFT_BASE = null;
  // 排在所有 PUT 之后发送，避免先删后写让草稿复活
  SC_DRAFT_CHAIN = SC_DRAFT_CHAIN.then(function () {
    return fetch(SC_API + '/draft', {method: 'DELETE'});
  }).catch(function () {});
}

function scDraftLoad() {
  return fetch(SC_API + '/draft', {cache: 'no-store'})
    .then(function (r) { return r.json().catch(function () { return {}; }); })
    .then(function (d) {
      if (!d || !d.draft) return false;
      return scDraftRestore(d.draft);
    })
    .catch(function () { return false; });
}

/* 每个季按文件顺序从 1 重编号；旧草稿里 15..26 这类集号也在这里修正。
   同时把草稿/来源里按旧集号记录的条目改到新集号，避免编辑丢失。 */
function scEpFileName(e) {
  var p = String((e && (e.name || e.path)) || '');
  return p.split(/[\\/]/).pop();
}

function scEpNameCompare(a, b) {
  return scEpFileName(a).localeCompare(scEpFileName(b), 'zh-CN',
    {numeric: true, sensitivity: 'base'});
}

function scRenumberItem(it, category) {
  if (!it || it.kind !== 'tv' || !(it.seasons || []).length) return it;
  var cat = String(category || (SC.draft && SC.draft.category) || '');
  var maps = {};
  (it.seasons || []).forEach(function (s) {
    var no = parseInt(s.season, 10) || 0;
    var eps = (s.episodes || []).slice();
    var allAired = eps.length && eps.every(function (e) { return !!e.aired; });
    var explicit = eps.some(function (e) {
      return /S\d{1,2}E\d{1,2}/i.test(scEpFileName(e));
    });
    if (cat === 'variety' && allAired && !explicit) {
      eps.sort(function (a, b) {
        var x = String(a.aired || '');
        var y = String(b.aired || '');
        if (x !== y) return x < y ? -1 : 1;
        return scEpNameCompare(a, b);
      });
    } else {
      eps.sort(scEpNameCompare);
    }
    var mp = {};
    eps.forEach(function (e, i) {
      var old = parseInt(e.episode, 10) || 0;
      if (old > 0) mp[old] = i + 1;
      e.episode = i + 1;
    });
    s.episodes = eps;
    maps[no] = mp;
  });
  function mapKey(k) {
    var p = String(k == null ? '' : k).split(':');
    if (p.length < 2) return String(k);
    var no = parseInt(p[0], 10);
    var ep = parseInt(p[1], 10);
    if (isNaN(no) || isNaN(ep)) return String(k);
    var mp = maps[no] || {};
    return no + ':' + (mp[ep] || ep);
  }
  function remapEpisodes(src) {
    if (!src) return src;
    var out = {};
    var keys = Object.keys(src);
    // 已经对齐新集号的键优先保留，旧键只补空位，避免覆盖更准确的数据
    keys.forEach(function (k) {
      if (mapKey(k) === k) out[k] = src[k];
    });
    keys.forEach(function (k) {
      var nk = mapKey(k);
      if (nk !== k && out[nk] === undefined) out[nk] = src[k];
    });
    return out;
  }
  function remapList(src) {
    if (!src) return src;
    var out = [], seen = {};
    src.forEach(function (k) {
      var nk = mapKey(k);
      if (!seen[nk]) { seen[nk] = 1; out.push(nk); }
    });
    return out;
  }
  function remapOv(ov) {
    if (!ov) return ov;
    var out = Object.assign({}, ov);
    if (ov.episodes) out.episodes = remapEpisodes(ov.episodes);
    if (ov.deleted_episodes) out.deleted_episodes = remapList(ov.deleted_episodes);
    return out;
  }
  if (it._metaOverride) it._metaOverride = remapOv(it._metaOverride);
  if (it.meta_override) it.meta_override = remapOv(it.meta_override);
  if (it._metaOverrides) {
    var mos = {};
    Object.keys(it._metaOverrides).forEach(function (k) {
      mos[k] = remapOv(it._metaOverrides[k]);
    });
    it._metaOverrides = mos;
  }
  if (it._episodeSources) {
    var es = {};
    Object.keys(it._episodeSources).forEach(function (k) {
      es[mapKey(k)] = it._episodeSources[k];
    });
    it._episodeSources = es;
  }
  return it;
}

function scDraftRestore(draft) {
  if (!draft || typeof draft !== 'object') return false;
  var step = parseInt(draft.step, 10) || 1;
  if (step < 1 || step > 4) return false;
  var items = draft.items || [];
  if (step >= 3 && !items.length) return false;
  SC_DRAFT_RESTORING = true;
  var d = SC.draft || {};
  d.source_type = draft.source_type || 'local';
  d.drive = draft.drive || '';
  d.source_id = draft.source_id || '';
  d.source_path = draft.source_path || '';
  d.category = draft.category || 'tv';
  d.name = draft.name || '';
  d.overwrite = true;
  d.include_thumb = true;
  d.auto_rename = draft.auto_rename !== false;
  d.items = items.map(function (it) {
    var o = Object.assign({}, it || {});
    // 旧草稿可能还带着「已搜过」标记；结果缓存没保存，必须清掉才能自动重搜
    delete o._searched;
    delete o._searching;
    delete o._results;
    delete o._detail;
    delete o._detailLoading;
    delete o._selResult;
    delete o._matchedSel;
    o.selected = true;
    scRenumberItem(o, d.category);
    return o;
  });
  SC.draft = d;
  SC.step = step;
  SC.selIdx = d.items.length
    ? Math.max(0, Math.min(parseInt(draft.selIdx, 10) || 0, d.items.length - 1)) : 0;
  SC.expandedGroup = draft.expandedGroup || null;
  SC.expandedItem = (typeof draft.expandedItem === 'number') ? draft.expandedItem : null;
  SC.scanFound = d.items.length;
  SC.scanning = false;
  SC.paneLoading = false;
  SC.restoring = false;
  renderScrape();
  SC_DRAFT_BASE = scDraftSrc(d);
  SC_DRAFT_LAST = JSON.stringify(scDraftSnapshot());
  SC_DRAFT_RESTORING = false;
  return true;
}

function scFoot(html) {
  var foot = $('scrapeFoot');
  if (!foot) return;
  html = html || '';
  /* 前四步（选目录/选类别/匹配/预览）都在底部左侧显示「重命名模板」，第五步刮削不显示 */
  if (SC.phase === 'wizard' && SC.step <= 4 && html.indexOf('scTplBtn') < 0) {
    html = '<button class="btn" id="scTplBtn" style="margin-right:auto">重命名模板</button>' + html;
  }
  foot.innerHTML = html;
  foot.querySelectorAll('[data-close="scrapeModal"]').forEach(function (b) {
    b.onclick = closeScrapeCenter;
  });
  var tplBtn = foot.querySelector('#scTplBtn');
  if (tplBtn) tplBtn.onclick = openScrapeTemplates;
}

/* ---------- 第 1 步：选目录 ---------- */
function renderStep1() {
  var d = SC.draft;
  var body = $('scrapeBody');
  var accOpts = (SC.accounts || []).map(function (a) {
    return '<option value="' + scEsc(a.id) + '"' + (a.id === d.drive ? ' selected' : '') + '>'
      + scEsc(a.name || a.type) + '</option>';
  }).join('');
  if (!accOpts) accOpts = '<option value="">（还没有已登录的网盘）</option>';
  body.innerHTML = scSteps()
    + '<div class="sc-form">'
    + '<div class="sc-field"><label>来源</label><div class="val">'
    + '<div class="sc-seg" id="scSrcSeg">'
    + '<button data-src="cloud" class="' + (d.source_type === 'cloud' ? 'active' : '') + '">网盘</button>'
    + '<button data-src="local" class="' + (d.source_type === 'local' ? 'active' : '') + '">本机 NAS</button>'
    + '</div></div></div>'
    + (d.source_type === 'cloud'
      ? '<div class="sc-field"><label>网盘</label><div class="val"><select class="sc-select" id="scDrive" style="width:220px">' + accOpts + '</select></div></div>'
      : '')
    + '<div class="sc-field"><label>目录</label><div class="val">'
    + '<input class="sc-input flex" id="scPath" readonly placeholder="'
    + (d.source_type === 'cloud' ? '选择网盘目录' : '选择 NAS 目录') + '" value="' + scEsc(d.source_path) + '">'
    + '<button class="btn" id="scPickDir">选择</button>'
    + '</div></div>'
    + '<div class="sc-hint">刮削只读取目录，不会改动视频文件。</div>'
    + '</div>';
  scFoot('<button class="btn" data-close="scrapeModal">取消</button>'
    + '<button class="btn primary" id="scNext1">下一步</button>');

  document.querySelectorAll('#scSrcSeg button').forEach(function (b) {
    b.onclick = function () {
      d.source_type = b.getAttribute('data-src');
      d.source_path = '';
      d.source_id = '';
      renderStep1();
      scDraftSchedule();
    };
  });
  if ($('scDrive')) {
    $('scDrive').onchange = function () {
      d.drive = this.value;
      d.source_path = '';
      d.source_id = '';
      renderStep1();
      scDraftSchedule();
    };
  }
  $('scPickDir').onclick = function () {
    if (d.source_type === 'cloud') {
      if (!d.drive) { showToast('请先选择网盘', 'warning'); return; }
      if (typeof pickCloudDir !== 'function') { showToast('网盘目录选择器不可用', 'danger'); return; }
      pickCloudDir(d.drive, function (id, path) {
        d.source_id = id || '0';
        d.source_path = path || '/';
        renderStep1();
        scDraftSchedule();
      }, '选择刮削目录');
    } else {
      if (typeof pickNasDir !== 'function') { showToast('本地目录选择器不可用', 'danger'); return; }
      pickNasDir(function (path) {
        d.source_path = path || '';
        d.source_id = '';
        renderStep1();
        scDraftSchedule();
      }, {title: '选择刮削目录', okText: '选择'});
    }
  };
  $('scNext1').onclick = function () {
    if (!d.source_path) { showToast('请先选择目录', 'warning'); return; }
    if (d.source_type === 'cloud' && !d.drive) { showToast('请先选择网盘', 'warning'); return; }
    scSaveLast();
    SC.step = 2;
    renderScrape();
    scDraftSchedule(true);
  };
}

/* ---------- 第 2 步：选类别 ---------- */
function renderStep2() {
  var d = SC.draft;
  var cats = [
    {id: 'movie', name: '电影', desc: '按文件名识别，单个视频一部电影'},
    {id: 'tv', name: '剧集', desc: '按文件夹名识别，自动解析季集'},
    {id: 'mixed', name: '混合', desc: '同时识别电影和剧集，分别显示'},
    {id: 'variety', name: '综艺', desc: '支持「第N期」和日期命名'}
  ];
  var body = $('scrapeBody');
  body.innerHTML = scSteps()
    + '<div class="sc-form">'
    + '<div class="sc-cat-grid">'
    + cats.map(function (c) {
        return '<div class="sc-cat ' + (d.category === c.id ? 'on' : '') + '" data-cat="' + c.id + '">'
          + '<b>' + c.name + '</b><span>' + c.desc + '</span></div>';
      }).join('')
    + '</div></div>';
  scFoot('<button class="btn" id="scBack2">上一步</button>'
    + '<button class="btn primary" id="scNext2">下一步</button>');
  document.querySelectorAll('.sc-cat').forEach(function (el) {
    el.onclick = function () {
      d.category = el.getAttribute('data-cat');
      renderStep2();
      scDraftSchedule();
    };
  });
  $('scBack2').onclick = function () { SC.step = 1; renderScrape(); scDraftSchedule(true); };
  $('scNext2').onclick = function () {
    scSaveLast();
    var changed = scDraftSourceChanged();
    if (!changed && (SC.draft.items || []).length) {
      // 来源/目录/类别没变：回到已有的匹配结果，不重新扫描
      SC.step = 3;
      renderScrape();
      scDraftSchedule(true);
      return;
    }
    if (changed) {
      // 实际更换了来源/目录/类别：旧的匹配数据作废
      SC.draft.items = [];
      scDraftClear();
    }
    SC.step = 3;
    SC.draft.items = [];
    SC.scanFound = 0;
    renderStep3();
    doScan();
  };
}

/* ---------- 第 3 步：作品与本条刮削（左表格 + 右面板） ---------- */
function scScanInfoText() {
  var d = SC.draft || {items: []};
  var matched = d.items.filter(scIsReady).length;
  var skippedN = d.items.filter(function (x) { return x._skip; }).length;
  var movieN = d.items.filter(function (x) { return x.kind === 'movie'; }).length;
  var skippedText = skippedN ? (' · 已跳过 ' + skippedN + ' 部') : '';
  if (SC.scanning) return '正在扫描… 已发现 ' + SC.scanFound + ' 部';
  if (d.category === 'mixed') {
    return '共 ' + d.items.length + ' 部 · 电影 ' + movieN
      + ' · 剧集 ' + (d.items.length - movieN) + ' · 已匹配 ' + matched + ' 部' + skippedText;
  }
  return '共 ' + d.items.length + ' 部 · 已匹配 ' + matched + ' 部' + skippedText;
}

function scUpdateScanInfo() {
  var el = $('scScanInfo');
  if (el) el.textContent = scScanInfoText();
}

function renderStep3() {
  var d = SC.draft;
  // 旧草稿可能还带着 15..26 这类绝对集号，进入第 3 步时统一按季重编 1..N
  (d.items || []).forEach(function (it) { scRenumberItem(it); });
  SC.seasonPane = null;
  var body = $('scrapeBody');
  // 批量匹配弹窗关闭/完成会重绘整个第 3 步，先记住左列表滚动位置，
  // 重绘后恢复，避免从深处打开弹窗再关闭时自动跳回最上面
  var oldTable = body ? body.querySelector('.sc-table') : null;
  var leftTop = oldTable ? oldTable.scrollTop : 0;
  var treeState = scTreeCaptureScroll();
  var info = scScanInfoText();
  var rows = scLeftRowsHtml();
  body.innerHTML = scSteps()
    + '<div class="sc-scan-bar">'
    + '<button type="button" class="sc-season-toggle" id="scSeasonSplitToggle" title="分别刮削">分别刮削<span class="knob"></span></button>'
    + '<span id="scScanInfo">' + info + '</span>'
    + '<span class="sc-grow"></span>'
    + (d.items.length ? '<button class="btn" id="scBatchMatch">批量匹配</button>' : '')
    + (d.items.length ? '<button class="btn" id="scRescan">重新扫描</button>' : '')
    + '</div>'
    + '<div class="sc-split">'
    + '<div class="sc-left"><div class="sc-left-head">识别出的节目，点一行在右侧刮削</div>'
    + '<div class="sc-table">'
    + '<div class="sc-tr head"><span></span><span>节目</span><span>年份</span><span>季/集</span><span>状态</span></div>'
    + rows
    + '</div></div>'
    + '<div class="sc-right" id="scPane">'
    + (d.items.length ? scPaneHtml() : '<div class="sc-empty">扫描后在左侧选择节目</div>')
    + '</div></div>';
  scFoot('<button class="btn" id="scBack3">上一步</button>'
    + '<button class="btn primary" id="scNext3"' + (d.items.length ? '' : ' disabled') + '>下一步</button>');
  var newTable = body.querySelector('.sc-table');
  if (newTable) {
    newTable.scrollTop = leftTop;
    scTreeRestoreScroll(treeState);
    // 展开的分组/季行可能改变高度，下一帧再补一次
    requestAnimationFrame(function () {
      if (!document.body.contains(newTable)) return;
      newTable.scrollTop = leftTop;
      scTreeRestoreScroll(treeState);
    });
  }
  bindLeftList();
  scSyncSplitToggle();
  if ($('scSeasonSplitToggle')) $('scSeasonSplitToggle').onclick = scSeasonSplitToggleMain;
  if ($('scBatchMatch')) $('scBatchMatch').onclick = function () { openBatchMatch(); };
  if ($('scRescan')) $('scRescan').onclick = doScan;
  $('scBack3').onclick = function () { SC.step = 2; renderScrape(); scDraftSchedule(true); };
  $('scNext3').onclick = function () { SC.step = 4; renderScrape(); scDraftSchedule(true); };
  bindScrapePane();
  scAutoSearch();
  scSeasonLoadState(SC.draft.items[SC.selIdx]);
}

/* 作品列表排序：数字 > 字母 > 汉字；数字按数值、字母按首字母、汉字按拼音 */
function scSortName(name) {
  var s = String(name == null ? '' : name).trim();
  try { s = s.normalize('NFKC'); } catch (e) {}
  s = s.replace(/^[\s\u3000《》〈〉【】\[\]（）()「」『』·•・\-—–_:：,，.。!！?？'"“”‘’+＋&＆\/\\|]+/, '');
  if (!s) return { rank: 3, num: 0, text: '' };
  var c = s.charAt(0);
  if (/[0-9]/.test(c)) {
    var m = s.match(/^(\d+(?:\.\d+)?)/);
    return { rank: 0, num: m ? parseFloat(m[1]) : 0, text: s };
  }
  if (/[A-Za-z]/.test(c)) return { rank: 1, num: 0, text: s };
  return { rank: 2, num: 0, text: s };
}

function scCompareNames(a, b) {
  var ka = scSortName(a);
  var kb = scSortName(b);
  if (ka.rank !== kb.rank) return ka.rank - kb.rank;
  if (ka.rank === 0 && ka.num !== kb.num) return ka.num - kb.num;
  if (ka.rank === 1) {
    var ca = ka.text.charAt(0).toLowerCase();
    var cb = kb.text.charAt(0).toLowerCase();
    if (ca !== cb) return ca < cb ? -1 : 1;
    return ka.text.localeCompare(kb.text, 'en', { numeric: true, sensitivity: 'base' });
  }
  return ka.text.localeCompare(kb.text, 'zh-CN', { numeric: true });
}

function scMovieRows(items) {
  var out = '';
  items.slice().sort(function (a, b) {
    return scCompareNames(a.name, b.name);
  }).forEach(function (it) {
    out += scLeftRowHtml(SC.draft.items.indexOf(it), false);
  });
  return out;
}

function scTvRows(items) {
  var d = SC.draft;
  var groups = {};
  items.forEach(function (it) {
    if (it.group) (groups[it.group] = groups[it.group] || []).push(it);
  });
  var entries = [];
  var seen = {};
  items.forEach(function (it) {
    if (it.group) {
      if (seen[it.group]) return;
      seen[it.group] = 1;
      entries.push({ name: it.group, group: it.group, items: groups[it.group] });
    } else {
      entries.push({ name: it.name || '', item: it, index: d.items.indexOf(it) });
    }
  });
  entries.sort(function (a, b) { return scCompareNames(a.name, b.name); });
  var out = '';
  entries.forEach(function (entry) {
    if (entry.group) {
      var arr = entry.items.slice().sort(function (a, b) {
        return scCompareNames(a.name, b.name);
      });
      var open = SC.expandedGroup === entry.group;
      var allMatched = arr.every(function (x) { return !!x.tmdb_id; });
      out += '<div class="sc-grp">'
        + '<div class="sc-grp-head ' + (allMatched ? 'all-matched' : 'has-unmatched')
        + '" data-group="' + scEsc(entry.group) + '">'
        + '<span class="arrow">' + (open ? '▾' : '▸') + '</span>'
        + '<span class="nm">' + scEsc(entry.group) + '</span>'
        + '<span class="cnt">' + arr.length + ' 部</span></div>';
      if (open) {
        arr.forEach(function (x) { out += scLeftRowHtml(d.items.indexOf(x), true); });
      }
      out += '</div>';
    } else {
      out += scLeftRowHtml(entry.index, false);
    }
  });
  return out;
}

function scLeftRowsHtml() {
  var d = SC.draft;
  if (!d.items.length) {
    return '<div class="sc-empty" style="padding:30px 0">'
      + (SC.scanning ? '正在扫描…' : '没有识别到作品') + '</div>';
  }
  if (d.category === 'movie') {
    return scMovieRows(d.items);
  }
  if (d.category === 'mixed') {
    var movies = d.items.filter(function (it) { return it.kind === 'movie'; });
    var tvs = d.items.filter(function (it) { return it.kind !== 'movie'; });
    var out = '';
    if (movies.length) {
      out += '<div class="sc-left-sec">电影 <span>' + movies.length + ' 部</span></div>'
        + scMovieRows(movies);
    }
    if (tvs.length) {
      out += '<div class="sc-left-sec">剧集 <span>' + tvs.length + ' 部</span></div>'
        + scTvRows(tvs);
    }
    return out;
  }
  return scTvRows(d.items);
}

function scDisplayOrder() {
  var d = SC.draft;
  function idxOf(it) { return d.items.indexOf(it); }
  function movieOrder(items) {
    return items.slice().sort(function (a, b) {
      return scCompareNames(a.name, b.name);
    }).map(idxOf);
  }
  function tvOrder(items) {
    var groups = {}, entries = [], seen = {};
    items.forEach(function (it) {
      if (it.group) (groups[it.group] = groups[it.group] || []).push(it);
    });
    items.forEach(function (it) {
      if (it.group) {
        if (seen[it.group]) return;
        seen[it.group] = 1;
        entries.push({ name: it.group, group: it.group, items: groups[it.group] });
      } else {
        entries.push({ name: it.name || '', item: it });
      }
    });
    entries.sort(function (a, b) { return scCompareNames(a.name, b.name); });
    var out = [];
    entries.forEach(function (e) {
      if (e.group) {
        e.items.slice().sort(function (a, b) {
          return scCompareNames(a.name, b.name);
        }).forEach(function (x) { out.push(idxOf(x)); });
      } else {
        out.push(idxOf(e.item));
      }
    });
    return out;
  }
  if (d.category === 'movie') return movieOrder(d.items);
  if (d.category === 'mixed') {
    var movies = d.items.filter(function (x) { return x.kind === 'movie'; });
    var tvs = d.items.filter(function (x) { return x.kind !== 'movie'; });
    return movieOrder(movies).concat(tvOrder(tvs));
  }
  return tvOrder(d.items);
}

function scBatchMatchedStats() {
  var items = SC.draft.items || [];
  var matched = items.filter(scIsReady).length;
  var manual = items.filter(function (x) {
    return !x._skip && !Number(x.tmdb_id || 0) && !!x._manual;
  }).length;
  var skipped = items.filter(function (x) { return x._skip; }).length;
  return '已匹配 ' + matched + (manual ? '（手动 ' + manual + '）' : '')
    + ' · 已跳过 ' + skipped;
}

function scBatchItem() {
  var b = SC.batch;
  if (!b) return null;
  return SC.draft.items[b.order[b.idx]] || null;
}

/* ---------- 左侧列表右键菜单 ---------- */
var SC_CTX_MENU = null;

function scCtxClose() {
  if (SC_CTX_MENU) {
    SC_CTX_MENU.remove();
    SC_CTX_MENU = null;
  }
}

function scCtxShow(x, y, entries) {
  scCtxClose();
  var menu = document.createElement('div');
  menu.className = 'ctx-menu';
  menu.style.left = x + 'px';
  menu.style.top = y + 'px';
  (entries || []).forEach(function (ent) {
    var item = document.createElement('div');
    item.className = 'ctx-item' + (ent.disabled ? ' disabled' : '');
    item.textContent = ent.label;
    if (!ent.disabled) {
      item.onclick = function (ev) {
        ev.stopPropagation();
        scCtxClose();
        if (typeof ent.act === 'function') ent.act();
      };
    }
    menu.appendChild(item);
  });
  document.body.appendChild(menu);
  var r = menu.getBoundingClientRect();
  var vw = window.innerWidth, vh = window.innerHeight;
  if (x + r.width > vw - 6) menu.style.left = Math.max(6, vw - r.width - 6) + 'px';
  if (y + r.height > vh - 6) menu.style.top = Math.max(6, vh - r.height - 6) + 'px';
  SC_CTX_MENU = menu;
}

document.addEventListener('click', scCtxClose);
document.addEventListener('scroll', scCtxClose, true);
document.addEventListener('keydown', function (ev) {
  if (ev.key === 'Escape') scCtxClose();
});
window.addEventListener('resize', scCtxClose);

/* 分组头右键：取该组在显示顺序里的第一部作品 */
function scGroupFirstIndex(group) {
  var start = -1;
  scDisplayOrder().some(function (i) {
    var it = SC.draft.items[i];
    if (it && it.group === group) { start = i; return true; }
    return false;
  });
  return start;
}

function scLeftRescan(startIdx, group) {
  if (group) {
    var idxs = [];
    (SC.draft.items || []).forEach(function (it, i) {
      if (it && it.group === group) idxs.push(i);
    });
    if (!idxs.length) return;
    if (SC.rescanBusy) {
      showToast('正在重新扫描，请稍候', 'info');
      return;
    }
    if (idxs.length > 1) showToast('正在重新扫描 ' + idxs.length + ' 部作品…', 'info', 1500);
    scRescanItems(idxs);
    return;
  }
  if (startIdx == null || startIdx < 0 || !SC.draft.items[startIdx]) return;
  scRescanItems([startIdx], {single: true});
}

function scLeftContextMenu(ev, startIdx, group) {
  if (!group && (startIdx == null || startIdx < 0 || !SC.draft.items[startIdx])) return;
  ev.preventDefault();
  ev.stopPropagation();
  scCtxShow(ev.clientX, ev.clientY, [{
    label: '重新扫描',
    act: function () { scLeftRescan(startIdx, group); }
  }, {
    label: '从此处开始批量匹配',
    act: function () { openBatchMatch(startIdx); }
  }]);
}

function openBatchMatch(startIndex) {
  var d = SC.draft;
  if (!d.items.length) return;
  var order = scDisplayOrder();
  var pos = 0;
  if (typeof startIndex === 'number') {
    var p = order.indexOf(startIndex);
    if (p >= 0) pos = p;
  }
  SC.batch = { order: order, idx: pos, sel: null };
  $('scBatchModal').classList.add('active');
  // 右键菜单挂在 body 上，ModalLayer 的 lastClickWin 已被清空；
  // 这里显式登记父子关系，保证批量匹配始终叠在刮削中心之上
  if (window.ModalLayer && window.ModalLayer.open) {
    window.ModalLayer.open($('scBatchModal'), $('scrapeModal'));
  }
  if (typeof bringFloatFront === 'function') bringFloatFront($('scBatchModal'));
  scBatchBindStatic();
  scBatchEnter(pos);
}

function scBatchBindStatic() {
  var win = $('scBatchModal');
  if (!win) return;
  var x = win.querySelector('.modal-x');
  if (x && !x.__batchBound) {
    x.__batchBound = true;
    x.addEventListener('click', function () {
      SC.batch = null;
      setTimeout(function () { renderStep3(); }, 0);
    });
  }
  $('scBatchPrev').onclick = function () {
    if (SC.batch && SC.batch.idx > 0) scBatchEnter(SC.batch.idx - 1);
  };
  $('scBatchNext').onclick = function () { scBatchCommitNext(); };
  $('scBatchSkip').onclick = function () { scBatchSkip(); };
  $('scBatchRescan').onclick = scBatchRescan;
}

/* 季目录名：与后端 _season_from_dir 对齐的常见写法 */
function scIsSeasonDirName(name) {
  var t = String(name || '').trim();
  if (!t) return false;
  if (/^S\d{1,2}$/i.test(t)) return true;
  if (/^season[\s._-]*\d{1,2}$/i.test(t)) return true;
  if (/^第\s*[0-9零〇一二两三四五六七八九十百]+\s*[季部]$/.test(t)) return true;
  if (/^(?:sp|specials?|ova|oad|特别篇|特典|番外)$/i.test(t)) return true;
  return false;
}

function scParentDir(path) {
  var p = String(path || '').replace(/[\\/]+$/, '');
  var i = Math.max(p.lastIndexOf('/'), p.lastIndexOf('\\'));
  return i > 0 ? p.slice(0, i) : '';
}

function scItemEpisodePaths(it) {
  var out = [];
  ((it && it.seasons) || []).forEach(function (s) {
    (s.episodes || []).forEach(function (e) {
      if (e && e.path) out.push(String(e.path));
    });
  });
  return out;
}

/* 新扫描出的作品是否包含旧条目的分集文件（用于季目录上溯后认回原作品） */
function scItemHasEpisode(it, cand) {
  var want = scItemEpisodePaths(it);
  if (!want.length) return false;
  var have = {};
  scItemEpisodePaths(cand).forEach(function (p) { have[p] = true; });
  return want.some(function (p) { return !!have[p]; });
}

/* 只重新扫描单个作品的文件夹：扫描并合并，保留 TMDB 匹配、搜索缓存、
   跳过/元信息编辑、勾选等状态，只替换扫描出来的文件/季集数据。
   条目路径若停在季目录（…/S01），改为扫描上一层作品目录，
   否则重扫只会得到名字叫 S01 的单季条目。 */
function scRescanOne(it) {
  return new Promise(function (resolve, reject) {
    if (!it || !it.path) {
      reject(new Error('当前项目没有可扫描的路径'));
      return;
    }
    var d = SC.draft || {};
    var isLocal = d.source_type !== 'cloud';
    var scanPath = it.path;
    var wentUp = false;
    if (isLocal && scIsSeasonDirName(it.path.replace(/[\\/]+$/, '').split(/[\\/]/).pop())) {
      var up = scParentDir(it.path);
      if (up) { scanPath = up; wentUp = true; }
    }
    var payload = !isLocal
      ? {source_type: 'cloud', drive: d.drive || '',
         source_id: it.file_id || d.source_id || '0',
         source_path: it.path, kind: it.kind || 'auto',
         category: it.kind || ''}
      : {path: scanPath, kind: it.kind || 'auto', category: it.kind || ''};
    var got = null, errMsg = '';
    fetch(SC_API + '/scan', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload)
    }).then(function (r) {
      if (!r.ok || !r.body) throw new Error('扫描请求失败');
      var reader = r.body.getReader();
      var dec = new TextDecoder();
      var buf = '';
      function pump() {
        return reader.read().then(function (res) {
          if (res.done) return;
          buf += dec.decode(res.value, {stream: true});
          var lines = buf.split('\n');
          buf = lines.pop();
          lines.forEach(function (line) {
            if (!line.trim()) return;
            var ev;
            try { ev = JSON.parse(line); } catch (e) { return; }
            if (ev.event === 'item' && ev.item) {
              if (String(ev.item.path) === String(scanPath)) {
                got = ev.item;
              } else if (!got && scItemHasEpisode(it, ev.item)) {
                // 上溯到作品目录扫描时，认回包含原有分集文件的那一部
                got = ev.item;
              }
            } else if (ev.event === 'error') {
              errMsg = ev.message || '扫描失败';
            }
          });
          return pump();
        });
      }
      return pump();
    }).then(function () {
      if (!got) throw new Error(errMsg || '没有扫描到视频文件');
      var merged = got;
      Object.keys(it).forEach(function (k) {
        if (k.charAt(0) === '_' || k.indexOf('tmdb_') === 0
            || k === 'poster_url' || k === 'selected'
            || k === 'meta_override'
            || (k === 'group' && it[k])) {
          merged[k] = it[k];
        }
      });
      merged.selected = true;
      scRenumberItem(merged);
      resolve({item: merged, wentUp: wentUp});
    }).catch(reject);
  });
}

/* 重新扫描一个或多个作品文件夹（左侧右键菜单用）。逐个顺序扫描，
   更新对应条目并保留匹配/编辑/跳过/勾选状态。 */
function scRescanItems(indices, opts) {
  opts = opts || {};
  if (SC.rescanBusy) {
    showToast('正在重新扫描，请稍候', 'info');
    return Promise.resolve(null);
  }
  var list = [];
  var seen = {};
  (indices || []).forEach(function (idx) {
    if (seen[idx]) return;
    if (!SC.draft || !SC.draft.items || !SC.draft.items[idx]) return;
    seen[idx] = 1;
    list.push(idx);
  });
  if (!list.length) return Promise.resolve(null);
  SC.rescanBusy = true;
  var okCount = 0, failCount = 0, episodes = 0, wentUpOnce = false;
  var firstErr = '';
  var chain = Promise.resolve();
  list.forEach(function (idx) {
    chain = chain.then(function () {
      var it = SC.draft && SC.draft.items && SC.draft.items[idx];
      if (!it) return;
      return scRescanOne(it).then(function (res) {
        SC.draft.items[idx] = res.item;
        okCount++;
        episodes += parseInt(res.item.episode_count || 0, 10) || 0;
        if (res.wentUp) wentUpOnce = true;
        // 同步第 3 步：左侧列表的季/集、顶部统计；选中的正是这一部时，
        // 右侧「分集刮削信息」也要用新扫描结果重绘。
        if (SC.selIdx === idx) scPaneRenderOnly();
        renderLeftList();
        scUpdateScanInfo();
        scSeasonLoadState(res.item);
        scDraftSchedule();
        if (SC.batch) scBatchRender();
      }).catch(function (e) {
        failCount++;
        if (!firstErr) {
          var nm = (SC.draft.items[idx] && SC.draft.items[idx].name) || '';
          firstErr = (nm ? nm + '：' : '') + e.message;
        }
      });
    });
  });
  return chain.then(function () {
    SC.rescanBusy = false;
    var result = {ok: okCount, fail: failCount, episodes: episodes, error: firstErr};
    if (opts.silent) return result;
    if (okCount === 1 && failCount === 0 && opts.single) {
      showToast('已重新扫描' + (wentUpOnce ? '整部作品' : '')
        + '：共 ' + episodes + ' 集', 'success');
    } else if (okCount && !failCount) {
      showToast('已重新扫描 ' + okCount + ' 部：共 ' + episodes + ' 集', 'success');
    } else if (okCount) {
      showToast('已重新扫描 ' + okCount + ' 部，' + failCount + ' 部失败：' + firstErr, 'warning');
    } else {
      showToast('重新扫描失败：' + (firstErr || '没有扫描到视频文件'), 'danger');
    }
    return result;
  });
}

/* 批量匹配弹窗里的「重新扫描」：只重扫当前作品并刷新弹窗 */
function scBatchRescan() {
  var b = SC.batch, it = b ? scBatchItem() : null;
  if (!b || !it) return;
  if (!it.path) {
    showToast('当前项目没有可扫描的路径', 'danger');
    return;
  }
  var btn = $('scBatchRescan');
  if (btn) { btn.disabled = true; btn.textContent = '扫描中…'; }
  scRescanOne(it).then(function (res) {
    var merged = res.item;
    SC.draft.items[b.order[b.idx]] = merged;
    if (SC.selIdx === b.order[b.idx]) scPaneRenderOnly();
    renderLeftList();
    scUpdateScanInfo();
    scBatchRender();
    scSeasonLoadState(merged);
    scDraftSchedule();
    showToast('已重新扫描' + (res.wentUp ? '整部作品' : '')
      + '：共 ' + (merged.episode_count || 0) + ' 集', 'success');
  }).catch(function (e) {
    showToast('重新扫描失败：' + e.message, 'danger');
  }).then(function () {
    if (btn) { btn.disabled = false; btn.textContent = '重新扫描'; }
  });
}

function scBatchEnter(pos) {
  var b = SC.batch;
  if (!b) return;
  b.idx = Math.max(0, Math.min(pos, b.order.length - 1));
  b.sel = null;
  var it = scBatchItem();
  if (!it) return;
  if (!it._batchQuery) it._batchQuery = it._query || it.name;
  // 已匹配的作品：右边先直接显示当初匹配到的 TMDB 元信息，
  // 不等搜索结果返回（结果里可能根本没有这条，例如按编号匹配或换了关键词）
  if (it.tmdb_id && !it._skip) b.sel = scMatchedCandidate(it);
  scBatchRender();
  scSeasonLoadState(it);
  // 详情/分集交给 scBatchEnsure 在搜索结果就绪后统一拉取，避免和随后的搜索
  // 互相清缓存导致同一集数据请求两遍
  scBatchEnsure();
}

function scBatchEnsure() {
  var it = scBatchItem();
  if (!it) return;
  if (it._results && it._results.length) {
    scBatchDefaultSel(it);
    scBatchRender();
    scBatchLoadDetail(SC.batch.sel);
    scBatchPrefetch();
    return;
  }
  if (it._searching) return;
  if (it._searched) {
    // 上次搜索过但结果为空（搜索失败/无结果/草稿恢复后结果缓存未保存）：
    // 打开时自动重新搜一次，不再让用户手动点搜索
    scBatchSearch(it._batchQuery || it._query || it.name);
    return;
  }
  scBatchSearch(it._batchQuery || it._query || it.name);
}

function scBatchFetch(it, q, tmdbId) {
  var seq = (it._batchSeq || 0) + 1;
  it._batchSeq = seq;
  return scApi('/tmdb/search', {
    kind: it.kind || 'movie', query: q, limit: 10, with_details: false,
    tmdb_id: parseInt(tmdbId, 10) || 0
  }).then(function (res) {
    if (it._batchSeq !== seq) return null;
    it._results = res.results || [];
    it._searched = true;
    it._searching = false;
    return it._results;
  }).catch(function (e) {
    if (it._batchSeq !== seq) return null;
    it._results = [];
    it._searched = true;
    it._searching = false;
    throw e;
  });
}

function scBatchLoadDetail(r) {
  if (!r) return;
  var bit = SC.batch ? scBatchItem() : null;
  if (bit && bit.kind === 'tv' && r.id) scLoadEpisodes(bit, r.id, r.group_id);
  if (bit && bit.kind === 'tv' && r.id && !r.group_id) {
    scLoadDigitalGroups(bit, r.id).then(function () {
      if (bit._orderGroup && SC.batch && scBatchItem() === bit) {
        var g = scDigitalList(bit, r.id).filter(function (x) {
          return String(x.id) === String(bit._orderGroup);
        })[0];
        if (g && (!SC.batch.sel || String(SC.batch.sel.group_id || '') !== String(g.id))) {
          SC.batch.sel = scDigitalCandidate(r, g);
          scLoadEpisodes(bit, r.id, g.id);
          scBatchRender();
        }
      }
      scBatchRender();
    });
  }
  if (r._detail || r._detailLoading) return;
  r._detailLoading = true;
  scBatchRender();
  scApi('/tmdb/detail', {kind: r.kind || 'movie', tmdb_id: r.id})
    .then(function (d) {
      r._detail = d;
      r._detailLoading = false;
      if (SC.batch) scBatchRender();
      if (SC.meta && SC.meta.result === r) scMetaRender();
    })
    .catch(function () {
      r._detailLoading = false;
      if (SC.batch) scBatchRender();
      if (SC.meta && SC.meta.result === r) scMetaRender();
    });
}

function scBatchPrefetch() {
  var b = SC.batch;
  if (!b) return;
  if (!b.prefetch) b.prefetch = { queue: [], running: 0 };
  var pf = b.prefetch;
  var limit = Math.min(b.order.length, b.idx + 11);
  for (var i = b.idx + 1; i < limit && pf.queue.length < 10; i++) {
    var it = SC.draft.items[b.order[i]];
    if (!it || it._results || it._searching) continue;
    if (pf.queue.indexOf(it) >= 0) continue;
    pf.queue.push(it);
  }
  scBatchPump();
}

function scBatchPump() {
  var b = SC.batch;
  if (!b || !b.prefetch) return;
  var pf = b.prefetch;
  while (pf.running < 2 && pf.queue.length) {
    var it = pf.queue.shift();
    if (!it || it._results || it._searching) continue;
    pf.running++;
    it._searching = true;
    (function (item) {
      var q = item._batchQuery || item._query || item.name;
      scBatchFetch(item, q).then(function (res) {
        pf.running--;
        if (res === null) { scBatchPump(); return; }
        var first = res[0];
        if (first && !item.tmdb_id && !first._detail) {
          scApi('/tmdb/detail', {
            kind: first.kind || 'movie', tmdb_id: first.id
          }).then(function (d) {
            first._detail = d;
            if (SC.meta && SC.meta.result === first) scMetaRender();
          }).catch(function () {});
        }
        if (SC.batch && scBatchItem() === item) {
          scBatchDefaultSel(item);
          scBatchRender();
          scBatchLoadDetail(b.sel);
        }
        scBatchPump();
      }).catch(function () {
        pf.running--;
        scBatchPump();
      });
    })(it);
  }
}

function scBatchDefaultSel(it) {
  var b = SC.batch;
  if (!b) return;
  var results = it._results || [];
  if (it.tmdb_id) {
    // 已匹配的作品优先选搜索结果里的同一条；搜索里没有就退回到已匹配候选，
    // 保证右侧不会因为「这条不在前 10 个结果里」而空着
    b.sel = results.filter(function (r) {
      return String(r.id) === String(it.tmdb_id);
    })[0] || scMatchedCandidate(it);
  } else {
    b.sel = results[0] || null;
  }
}

function scBatchSearch(query, tmdbId) {
  var b = SC.batch, it = scBatchItem();
  if (!b || !it) return;
  var tid = parseInt(tmdbId, 10) || 0;
  var q = String(query || '').trim() || it._batchQuery || it._query || it.name;
  if (tid) it._tmdbId = tid;
  it._batchQuery = q;
  // 重新搜索：丢弃该作品旧的 TMDB 分集缓存和加载中状态，恢复后重新拉取
  it._epsSeq = (it._epsSeq || 0) + 1;
  it._epsCache = {};
  it._epsLoading = false;
  it._epsLoadingId = null;
  it._epsStartedAt = 0;
  it._results = null;
  it._searched = false;
  it._searching = true;
  it._absGroups = {};
  it._absLoading = {};
  // 已匹配的作品在搜索期间也保留右侧元信息，不让右侧先空掉再闪回来
  b.sel = (it.tmdb_id && !it._skip) ? scMatchedCandidate(it) : null;
  scBatchRender();
  scBatchFetch(it, q, tid).then(function (res) {
    if (res === null) return;
    if (SC.batch && scBatchItem() === it) {
      scBatchDefaultSel(it);
      scBatchRender();
      scBatchLoadDetail(b.sel);
      scBatchPrefetch();
    }
  }).catch(function (e) {
    if (SC.batch && scBatchItem() === it) {
      b.sel = (it.tmdb_id && !it._skip) ? scMatchedCandidate(it) : null;
      scBatchRender();
      // 搜索失败也要把已匹配的元信息补全，右侧不能只剩标题
      if (b.sel) scBatchLoadDetail(b.sel);
      showToast('搜索失败：' + e.message, 'danger');
    }
  });
}

/* 批量匹配顶部路径栏的补充信息：剧集显示季数/集数与每季名称，电影显示文件名 */
function scBatchSeasonDir(it, s) {
  var root = String(it.path || '').replace(/[\\/]+$/, '');
  var eps = (s && s.episodes) || [];
  if (!root || !eps.length) return '';
  var p = String(eps[0].path || '');
  if (!p || p.indexOf(root) !== 0) return '';
  var rel = p.slice(root.length).replace(/^[\\/]+/, '');
  var parts = rel.split(/[\\/]/);
  return parts.length > 1 ? parts[0] : '';
}

function scBatchPathInfo(it) {
  var path = String(it.path || '');
  if (it.kind !== 'tv') {
    return { summary: '', sub: path.split(/[\\/]/).pop() || it.name || '' };
  }
  if (it._orderGroup) {
    var gs = scDigitalList(it, it.tmdb_id);
    var gi = -1, g = {};
    for (var k = 0; k < gs.length; k++) {
      if (String(gs[k].id) === String(it._orderGroup)) { g = gs[k]; gi = k; break; }
    }
    var n = parseInt(g.group_count || 0, 10) || 0;
    var m = parseInt(g.episode_count || 0, 10) || 0;
    // 分组列表缓存可能被重新搜索清掉；季数/集数用已拉到的数字版分集兜底，
    // 名称用已保存的来源名，避免汇总变成「数字版 · 」这样只剩半截
    if (!n || !m) {
      var cached = (it._epsCache || {})[scEpKey(it.tmdb_id, it._orderGroup)];
      if (cached && cached.length) {
        n = n || cached.length;
        m = m || cached.reduce(function (acc, s) {
          return acc + ((s && s.episodes || []).length);
        }, 0);
      }
    }
    var gname = g.name ? scDigitalGroupName(g.name, gi) : scDigitalGroupName(it._orderName || '');
    return {
      summary: '数字版 · ' + gname
        + (n ? ' · ' + n + ' 季' : '') + (m ? ' · ' + m + ' 集' : ''),
      sub: ''
    };
  }
  var seasons = (it.seasons || []).slice().sort(function (a, b) {
    return (a.season || 0) - (b.season || 0);
  });
  var parts = [];
  var total = 0;
  seasons.forEach(function (s) {
    var n = (s.episodes || []).length;
    total += n;
    var name = scBatchSeasonDir(it, s) || ('第 ' + (s.season || 0) + ' 季');
    parts.push(name + ' ' + n + ' 集');
  });
  var seasonCount = seasons.length || Number(it.season_count || 0);
  if (!total) total = Number(it.episode_count || 0);
  return {
    summary: seasonCount ? ('共 ' + seasonCount + ' 季 · 合计 ' + total + ' 集') : '',
    sub: '',
    seasons: seasons
  };
}

/* 季行：开关 + S01 主季（金色）+ 其余季（可点，蓝=未单独匹配，绿=已匹配） */
function scBatchSeasonBar(it) {
  if (!it || it.kind !== 'tv') return '';
  // Digital 分组整组统一取季集，不做分季单独匹配；但本地扫描季仍要展示，
  // 否则选中 Digital 后（例如下一条再上一条回到该作品）路径栏下的季信息会凭空消失
  var dig = !!it._orderGroup;
  var seasons = (it.seasons || []).slice().sort(function (a, b) {
    return (a.season || 0) - (b.season || 0);
  });
  // 只要扫描出 2 个及以上季就展示季条目（S00 特别篇 + S01 主季也算两季）；
  // 「分别刮削」开关在存在 S00 或 S02 及以上可单独匹配的季时都需要
  if (seasons.length < 2) return '';
  var hasOther = seasons.some(function (s) { return (parseInt(s.season, 10) || 0) > 1; });
  // 只有 S00 特别篇 + S01 时也要能打开「分别刮削」，用于特别篇逐集匹配电影
  var hasSpecial = seasons.some(function (s) { return (parseInt(s.season, 10) || 0) === 0; });
  var needSplit = hasOther || hasSpecial;
  var split = !dig && !!it._seasonSplit && needSplit;
  var sources = it._seasonSources || {};
  var epSources = it._episodeSources || {};
  var digTitle = '本地扫描季；当前采用数字版分组，按分组顺序取季集';
  var out = '<div class="sc-batch-season-bar">';
  if (needSplit && !dig) {
    out += '<button type="button" class="sc-season-toggle' + (split ? ' on' : '') + '"'
      + ' id="scSeasonToggle" title="' + (split ? '关闭后整部剧按主剧集信息刮削' : '打开后可给特别篇逐集或其它季单独匹配 TMDB 来源') + '">'
      + '分别刮削<span class="knob"></span></button>';
  }
  seasons.forEach(function (s) {
    var no = parseInt(s.season, 10) || 0;
    var n = (s.episodes || []).length;
    var label = 'S' + scMetaPad(no) + ' · ' + n + ' 集';
    if (no === 0 && split) {
      var s0eps = s.episodes || [];
      var bound = 0;
      s0eps.forEach(function (e) {
        var ek = '0:' + (parseInt(e.episode, 10) || 0);
        if (epSources[ek]) bound++;
      });
      var cls = bound <= 0 ? 'unmatched'
        : (bound >= s0eps.length ? 'matched' : 'partial');
      out += '<button type="button" class="sc-season-btn ' + cls + '" data-special="1"'
        + ' title="特别篇逐集匹配 TMDB 电影（可保持整季跟随主剧集）">'
        + label + ' · 特别篇' + (bound ? ' · 已绑定 ' + bound + ' 集' : '') + '</button>';
    } else if (no <= 1) {
      out += '<span class="sc-season-main" title="'
        + (dig ? digTitle
          : (no === 0 ? '特别篇：跟随主剧集刮削' : '主季：剧集标题、海报、简介都用它')) + '">'
        + label + (no === 0 ? ' · 特别篇' : ' · 主季') + '</span>';
    } else if (split) {
      var hit = !!sources[String(no)];
      out += '<button type="button" class="sc-season-btn ' + (hit ? 'matched' : 'unmatched') + '"'
        + ' data-season="' + no + '" title="' + (hit ? '已单独匹配，点击可更换或清除' : '点击单独搜索这一季') + '">'
        + label + '</button>';
    } else {
      out += '<span class="sc-season-name"' + (dig ? ' title="' + digTitle + '"' : '') + '>'
        + label + '</span>';
    }
  });
  out += '</div>';
  return out;
}

/* 分季接口的公共 scope，附加字段用 extra */
/* 关闭分季开关时清掉前端缓存里 S02 起（含特别篇）的季/集编辑 */
function scDropSplitEdits(it) {
  function drop(raw) {
    if (!raw || typeof raw !== 'object') return raw;
    var ov = Object.assign({}, raw);
    if (ov.seasons) {
      var s = Object.assign({}, ov.seasons);
      Object.keys(s).forEach(function (k) {
        if (parseInt(k, 10) > 1) delete s[k];
      });
      if (Object.keys(s).length) ov.seasons = s;
      else delete ov.seasons;
    }
    if (ov.episodes) {
      var e = Object.assign({}, ov.episodes);
      Object.keys(e).forEach(function (k) {
        if (parseInt(String(k).split(':')[0], 10) > 1) delete e[k];
      });
      if (Object.keys(e).length) ov.episodes = e;
      else delete ov.episodes;
    }
    return ov;
  }
  it._metaOverride = drop(it._metaOverride);
  it.meta_override = drop(it.meta_override);
  it._seasonSources = {};
  it._episodeSources = {};
}

function scMetaScope(it, extra) {
  var d = SC.draft || {};
  var o = {
    source_type: d.source_type || 'local',
    drive: d.source_type === 'cloud' ? (d.drive || '') : '',
    source_id: d.source_id || '0',
    kind: it.kind || 'tv',
    path: it.path || '',
    name: it.name || '',
    year: it.year || '',
    tmdb_id: parseInt(it.tmdb_id || 0, 10) || 0,
    tmdb_kind: it.tmdb_kind || it.kind || 'tv',
    order: it._order || '',
    order_group: it._orderGroup || '',
    seasons: (it.seasons || []).map(function (x) {
      return parseInt(x.season, 10) || 0;
    })
  };
  Object.keys(extra || {}).forEach(function (k) { o[k] = extra[k]; });
  return o;
}

/* 打开/切到某部作品时读回分季开关与各季来源（按作品保存） */
function scSeasonLoadState(it) {
  if (!it || it.kind !== 'tv' || !it.path) return;
  var seq = (it._seasonStateSeq || 0) + 1;
  it._seasonStateSeq = seq;
  scApi('/meta/season-state', scMetaScope(it)).then(function (res) {
    if (it._seasonStateSeq !== seq) return;
    it._seasonSplit = res.split ? 1 : 0;
    it._seasonSources = res.sources || {};
    it._episodeSources = res.episodes || {};
    if (SC.batch && scBatchItem() === it) scBatchRender();
    if (SC.special && SC.special.it === it) {
      SC.special.sources = it._episodeSources;
      scSpecialRender();
    }
    if (!SC.batch && SC.draft && SC.draft.items[SC.selIdx] === it) {
      scSyncSplitToggle();
      renderLeftList();
    }
  }).catch(function () {});
}

function scSeasonToggle() {
  var it = scBatchItem();
  if (!it) return;
  var next = !it._seasonSplit;
  var btn = $('scSeasonToggle');
  if (btn) btn.disabled = true;
  var pre = Promise.resolve();
  if (next) {
    // 打开分季前，左侧当前选中的搜索结果就是主季（S01）
    var sel = SC.batch && SC.batch.sel;
    if (sel) {
      var oldId = parseInt(it.tmdb_id || 0, 10) || 0;
      var newId = parseInt(sel.id || 0, 10) || 0;
      if (!oldId || oldId !== newId) {
        scBindCandidate(it, sel);
        pre = scMetaAdopt(it, sel);
        if (SC.batch) refreshLeftRow(SC.batch.order[SC.batch.idx]);
        scUpdateScanInfo();
      }
    } else if (!it.tmdb_id) {
      if (btn) btn.disabled = false;
      showToast('请先在左侧选择一个搜索结果作为主季', 'warning');
      return;
    }
  }
  pre.then(function () {
    return scApi('/meta/season-split', scMetaScope(it, {split: next}));
  }).then(function (res) {
    it._seasonSplit = res.split ? 1 : 0;
    it._seasonSources = res.sources || {};
    it._episodeSources = res.episodes || {};
    if (!res.split) scDropSplitEdits(it);
    scDraftSchedule();
    if (SC.batch && scBatchItem() === it) scBatchRender();
  }).catch(function (e) {
    if (btn) btn.disabled = false;
    showToast('切换分季刮削失败：' + e.message, 'danger');
  });
}

/* ---------- 第 3 步主页面：当前条目的分季开关与季条目 ---------- */
function scSyncSplitToggle() {
  var btn = $('scSeasonSplitToggle');
  if (!btn) return;
  var it = (SC.draft && SC.draft.items) ? SC.draft.items[SC.selIdx] : null;
  var seasons = (it && it.seasons) || [];
  var ok = !!it && it.kind === 'tv' && seasons.length > 1 && !it._orderGroup;
  btn.classList.toggle('on', !!(ok && it._seasonSplit));
  btn.disabled = !ok;
  if (!it) {
    btn.title = '先在左侧选择一部剧集';
  } else if (it.kind !== 'tv') {
    btn.title = '电影不支持分季刮削';
  } else if (it._orderGroup) {
    btn.title = '当前采用数字版分组，整组统一取季集，不支持分季单独匹配';
  } else if (seasons.length < 2) {
    btn.title = '只有一季，不需要分季刮削';
  } else if (!it.tmdb_id) {
    btn.title = '请先匹配主季（第一季）的 TMDB';
  } else if (it._seasonSplit) {
    btn.title = '关闭后整部剧按主剧集信息刮削';
  } else {
    btn.title = '打开后可给特别篇逐集或其它季单独匹配 TMDB 来源';
  }
}

function scSeasonSplitToggleMain() {
  var it = SC.draft && SC.draft.items[SC.selIdx];
  if (!it || it.kind !== 'tv' || (it.seasons || []).length < 2) return;
  if (it._orderGroup) return;
  if (!it.tmdb_id) {
    showToast('请先匹配主季（第一季）的 TMDB', 'warning');
    return;
  }
  var next = !it._seasonSplit;
  var btn = $('scSeasonSplitToggle');
  if (btn) btn.disabled = true;
  scApi('/meta/season-split', scMetaScope(it, {split: next})).then(function (res) {
    it._seasonSplit = res.split ? 1 : 0;
    it._seasonSources = res.sources || {};
    it._episodeSources = res.episodes || {};
    scDraftSchedule();
    if (res.split) SC.expandedItem = SC.selIdx;
    if (!res.split) {
      scDropSplitEdits(it);
      if (SC.seasonPane) SC.seasonPane = null;
    }
    renderLeftList();
    scSyncSplitToggle();
    if (!res.split) scPaneRenderOnly();
  }).catch(function (e) {
    if (btn) btn.disabled = false;
    showToast('切换分季刮削失败：' + e.message, 'danger');
  });
}

/* 展开后的季条目：S01 金色主季不可点，S02 起蓝/绿可点 */
function scSeasonItemsHtml(i) {
  var it = SC.draft.items[i];
  var seasons = (it.seasons || []).slice().sort(function (a, b) {
    return (a.season || 0) - (b.season || 0);
  });
  var sources = it._seasonSources || {};
  var dig = !!it._orderGroup;
  var out = '<div class="sc-sub sc-season-items">';
  seasons.forEach(function (s) {
    var no = parseInt(s.season, 10) || 0;
    var n = (s.episodes || []).length;
    var name = scBatchSeasonDir(it, s) || '';
    if (!name || /^S\d+$/i.test(name) || name === ('第 ' + no + ' 季')) {
      name = '第 ' + no + ' 季';
    }
    if (dig) {
      out += '<div class="sc-season-item matched">'
        + '<span class="no">S' + scMetaPad(no) + '</span>'
        + '<span class="nm">' + scEsc(name) + '</span>'
        + '<span class="cnt">' + n + ' 集</span>'
        + '<span class="st ok">数字版</span></div>';
      return;
    }
    if (no === 0 && it._seasonSplit) {
      var epSources = it._episodeSources || {};
      var bound = 0;
      (s.episodes || []).forEach(function (e) {
        if (epSources['0:' + (parseInt(e.episode, 10) || 0)]) bound++;
      });
      out += '<div class="sc-season-item ' + (bound ? 'matched' : 'unmatched') + '"'
        + ' data-special="1" data-i="' + i + '"'
        + ' title="特别篇逐集搜索 TMDB 电影；不绑定则跟随主剧集刮削">'
        + '<span class="no">S' + scMetaPad(no) + '</span>'
        + '<span class="nm">' + scEsc(name) + '</span>'
        + '<span class="cnt">' + n + ' 集</span>'
        + '<span class="st ' + (bound ? 'ok' : 'wait') + '">'
        + (bound ? '已绑定 ' + bound + ' 集' : '特别篇 · 待匹配') + '</span></div>';
      return;
    }
    if (no <= 1) {
      out += '<div class="sc-season-item main">'
        + '<span class="no">S' + scMetaPad(no) + '</span>'
        + '<span class="nm">' + scEsc(name) + '</span>'
        + '<span class="cnt">' + n + ' 集</span>'
        + '<span class="st main">' + (no === 0 ? '特别篇' : '主季') + '</span></div>';
      return;
    }
    var hit = !!sources[String(no)];
    out += '<div class="sc-season-item ' + (hit ? 'matched' : 'unmatched') + '"'
      + ' data-season="' + no + '" data-i="' + i + '"'
      + ' title="' + (hit ? '已单独匹配，点击可更换或清除' : '点击单独搜索这一季') + '">'
      + '<span class="no">S' + scMetaPad(no) + '</span>'
      + '<span class="nm">' + scEsc(name) + '</span>'
      + '<span class="cnt">' + n + ' 集</span>'
      + '<span class="st ' + (hit ? 'ok' : 'wait') + '">'
      + (hit ? '已匹配' : '待匹配') + '</span></div>';
  });
  return out + '</div>';
}

function scBatchDetailHtml(r) {
  var d = r._detail || {};
  var it = SC.batch ? scBatchItem() : null;
  var edited = !!scItemOverride(it);
  var posterSrc = scPreviewPosterSrc(it, r, d.poster || r.poster);
  var f = scPreviewFields(it, r, d);
  var title = f.title;
  var year = f.year;
  var kind = d.kind || r.kind;
  var rating = f.rating;
  var genres = f.genres;
  var runtime = f.runtime;
  var actors = f.actors;
  var overview = f.overview;
  return '<div class="sc-batch-detail">'
    + '<div class="sc-batch-top">'
    + (posterSrc ? '<img class="sc-batch-poster" src="' + scEsc(posterSrc) + '" loading="lazy">'
      : '<div class="sc-batch-poster"></div>')
    + '<div class="sc-batch-info">'
    + '<div class="sc-batch-title">' + scEsc(title)
    + ' <span>' + (year || '') + '</span>'
    + (scIsDigital(r) ? '<span class="sc-edited">数字版</span>' : '')
    + (edited ? '<span class="sc-edited">已编辑</span>' : '') + '</div>'
    + '<div class="sc-batch-meta">' + (kind === 'tv' ? '剧集' : '电影')
    + (rating ? ' · ' + Number(rating).toFixed(1) + ' 分' : '')
    + (genres.length ? ' · ' + genres.slice(0, 3).map(scEsc).join(' / ') : '')
    + (runtime ? ' · ' + runtime + ' 分钟' : '') + '</div>'
    + '<div class="sc-batch-actors">主演：'
    + (actors.length ? actors.slice(0, 6).map(scEsc).join('、') : '—')
    + '</div>'
    + (r._matchedFallback && it._searched
      && !(it._results || []).some(function (x) {
        return String(x.id) === String(r.id);
      })
      ? '<div style="margin-top:4px;font-size:12px;color:#8a94a6;line-height:1.6">'
        + '已匹配的 TMDB 条目（不在本次搜索结果里），右侧显示保存的匹配信息'
        + '</div>'
      : '')
    + scTmdbSeasonSummaryHtml(it, r)
    + (r._detailLoading ? '<div class="sc-batch-loading">详情加载中…</div>' : '')
    + '</div></div>'
    + '<div class="sc-batch-plot-wrap">'
    + '<div class="sc-batch-plot-label">简介</div>'
    + '<div class="sc-batch-plot">' + scEsc(overview || '暂无简介') + '</div>'
    + '</div>'
    + '<div class="sc-batch-actions"><button class="btn" id="scBatchEditMeta">编辑元信息</button></div>'
    + scEpisodesHtml(it, r)
    + '</div>';
}

function scBatchRender() {
  var b = SC.batch, it = scBatchItem();
  if (!b || !it) return;
  var body = $('scBatchBody');
  if (!body) return;
  var results = it._results || [];
  var sel = b.sel;
  // 重建前记住两个滚动容器的位置：左侧结果列表始终保持；右侧详情只在
  // 选中结果没变时保持（换片时回顶部是预期行为）
  var oldLeft = body.querySelector('.sc-batch-left');
  var oldRight = body.querySelector('.sc-batch-right');
  var oldPath = body.querySelector('.sc-batch-path');
  var leftTop = oldLeft ? oldLeft.scrollTop : 0;
  var rightTop = oldRight ? oldRight.scrollTop : 0;
  var pathTop = oldPath ? oldPath.scrollTop : 0;
  var selKey = sel ? sel.id : 0;
  var keepRight = b._selKey === selKey;
  var rows = '';
  if (it._searching) {
    rows = '<div class="sc-empty" style="padding:18px 0">搜索中…</div>';
  } else if (!results.length) {
    rows = '<div class="sc-empty" style="padding:18px 0">'
      + (it._searched ? '没有找到结果，改关键词再搜' : '') + '</div>';
  } else {
    var bRows = '';
    results.forEach(function (r) {
      var on = sel && sel.id === r.id && !scIsDigital(sel) ? ' sel' : '';
      bRows += '<div class="sc-batch-tr' + on + '" data-rid="' + r.id + '">'
        + '<span class="nm" title="' + scEsc(r.title) + '">' + scEsc(r.title) + '</span>'
        + '<span class="yr">' + (r.year || '—') + '</span>'
        + '<span class="rid">' + r.id + '</span></div>';
      if (sel && sel.id === r.id) {
        scDigitalList(it, r.id).forEach(function (g, gi) {
          var aOn = scIsDigital(sel) && String(sel.group_id) === String(g.id);
          bRows += '<div class="sc-batch-tr sc-digital-row' + (aOn ? ' sel' : '')
            + '" data-rid="' + r.id + '" data-gid="' + scEsc(g.id) + '"'
            + ' title="按数字版分组取季集（季号按分组顺序）">'
            + '<span class="nm">' + scEsc(scDigitalGroupName(g.name, gi)) + '</span>'
            + '<span class="yr">数字版</span>'
            + '<span class="rid">' + (g.episode_count || 0) + ' 集'
            + ((g.group_count || 0) > 0 ? ' / ' + g.group_count + ' 季' : '')
            + '</span></div>';
        });
      }
    });
    rows = bRows;
  }
  var manual = !!(it._manual || scItemOverride(it));
  var detail = sel ? scBatchDetailHtml(sel)
    : '<div class="sc-empty sc-batch-manual" style="padding:30px 0">'
      + '<div>' + (manual ? '当前采用手动填写的元信息，点「下一条」继续或再修改' : '选择左侧结果查看详情') + '</div>'
      + '<button class="btn" id="scBatchManualMeta" style="margin:12px 0 8px">手动填写元信息</button>'
      + '<div class="sc-batch-manual-hint" style="font-size:12px;color:#8a8a8a;max-width:380px;margin:0 auto;line-height:1.7">手动填写的标题、简介、海报和季/集信息会直接用于整理文件、生成 NFO 和刮削结果，不使用 TMDB 搜索结果</div>'
      + '</div>';
  var pinfo = scBatchPathInfo(it);
  body.innerHTML = ''
    + '<div class="sc-batch-path" title="' + scEsc(it.path || '') + '">'
    + '<div class="sc-batch-path-main">'
    + '<span class="sc-batch-path-text">' + scEsc(it.path || '') + '</span>'
    + (pinfo.summary ? '<span class="sc-batch-path-sum">' + scEsc(pinfo.summary) + '</span>' : '')
    + '</div>'
    + (it.kind === 'tv'
      ? scBatchSeasonBar(it)
      : (pinfo.sub ? '<div class="sc-batch-path-sub">' + scEsc(pinfo.sub) + '</div>' : ''))
    + '</div>'
    + '<div class="sc-batch-search">'
    + '<div class="sc-batch-idwrap"><input id="scBatchId" value="'
    + scEsc(it._tmdbId || '') + '" placeholder="TMDB 编号" inputmode="numeric"></div>'
    + '<button class="btn primary" id="scBatchIdGo">编号搜索</button>'
    + '<div class="sc-batch-qwrap"><input id="scBatchQ" value="'
    + scEsc(it._batchQuery || it.name) + '" placeholder="输入名称搜索 TMDB">'
    + '<button class="sc-batch-clear" id="scBatchClear" title="清空">×</button></div>'
    + '<button class="btn primary" id="scBatchGo">搜索</button>'
    + '</div>'
    + '<div class="sc-batch-split">'
    + '<div class="sc-batch-left">'
    + '<div class="sc-batch-tr head"><span>搜索结果</span><span>年份</span><span>数据库编号</span></div>'
    + '<div class="sc-batch-rows">' + rows + '</div>'
    + '</div>'
    + '<div class="sc-batch-right">' + detail + '</div>'
    + '</div>';
  // 恢复滚动位置（innerHTML 重建会把 scrollTop 归零）
  var newLeft = body.querySelector('.sc-batch-left');
  var newRight = body.querySelector('.sc-batch-right');
  var newPath = body.querySelector('.sc-batch-path');
  if (newLeft) newLeft.scrollTop = leftTop;
  if (newRight) newRight.scrollTop = keepRight ? rightTop : 0;
  if (newPath) newPath.scrollTop = pathTop;
  b._selKey = selKey;
  $('scBatchProgress').textContent = (b.idx + 1) + ' / ' + b.order.length;
  $('scBatchStats').textContent = scBatchMatchedStats();
  $('scBatchPrev').disabled = b.idx <= 0;
  // 最后一条只改按钮文案（逻辑不变，仍是原来的提交并前进流程）
  var nextBtn = $('scBatchNext');
  if (nextBtn) nextBtn.textContent = (b.idx >= b.order.length - 1) ? '完成' : '下一条';
  $('scBatchGo').onclick = function () { scBatchSearch($('scBatchQ').value); };
  function scBatchIdGo() {
    var v = ($('scBatchId') ? $('scBatchId').value : '').replace(/\D/g, '');
    if (!v) { showToast('请输入数字 TMDB 编号', 'warning'); return; }
    it._tmdbId = v;
    scBatchSearch($('scBatchQ').value, v);
  }
  $('scBatchIdGo').onclick = scBatchIdGo;
  $('scBatchId').oninput = function () { it._tmdbId = this.value; };
  $('scBatchId').onkeydown = function (e) {
    if (e.key === 'Enter') scBatchIdGo();
  };
  $('scBatchClear').onclick = function () {
    var q = $('scBatchQ');
    q.value = '';
    it._batchQuery = '';
    q.focus();
  };
  $('scBatchQ').oninput = function () { it._batchQuery = this.value; };
  $('scBatchQ').onkeydown = function (e) {
    if (e.key === 'Enter') scBatchSearch(this.value);
  };
  if ($('scBatchEditMeta')) $('scBatchEditMeta').onclick = scMetaOpen;
  if ($('scBatchManualMeta')) $('scBatchManualMeta').onclick = function () {
    var cur = scBatchItem();
    if (!cur) return;
    scManualMetaOpen(cur);
  };
  if ($('scSeasonToggle')) $('scSeasonToggle').onclick = scSeasonToggle;
  document.querySelectorAll('#scBatchBody .sc-season-btn[data-season]').forEach(function (el) {
    el.onclick = function () {
      scSeasonOpen(parseInt(el.getAttribute('data-season'), 10) || 0);
    };
  });
  document.querySelectorAll('#scBatchBody .sc-season-btn[data-special]').forEach(function (el) {
    el.onclick = function () {
      var cur = scBatchItem();
      if (cur) scSpecialOpen(cur);
    };
  });
  document.querySelectorAll('#scBatchBody .sc-ep-season[data-season]').forEach(function (el) {
    el.onclick = function () {
      var cur = scBatchItem();
      if (!cur) return;
      var no = el.getAttribute('data-season');
      cur._epCollapsed = cur._epCollapsed || {};
      cur._epCollapsed[no] = !cur._epCollapsed[no];
      scBatchRender();
    };
  });
  document.querySelectorAll('#scBatchBody .sc-batch-tr[data-rid]').forEach(function (row) {
    row.onclick = function () {
      var rid = parseInt(row.getAttribute('data-rid'), 10);
      var gid = row.getAttribute('data-gid') || '';
      var base = results.filter(function (r) { return r.id === rid; })[0] || null;
      if (!base) return;
      if (gid) {
        var g = scDigitalList(it, rid).filter(function (x) {
          return String(x.id) === String(gid);
        })[0];
        b.sel = g ? scDigitalCandidate(base, g) : base;
      } else {
        b.sel = base;
      }
      scBatchRender();
      scBatchLoadDetail(b.sel);
    };
  });
}

function scBatchCommitNext() {
  var b = SC.batch, it = scBatchItem();
  if (!b || !it) return;
  if (b.sel) {
    var sel = b.sel;
    scBindCandidate(it, sel);
    it._skip = false;
    // 先写匹配元信息表，再进入下一条，保证第 4 步预览直接读表
    scMetaAdopt(it, sel).then(function () { scBatchAdvance(); });
    return;
  }
  scBatchAdvance();
}

function scBatchAdvance() {
  var b = SC.batch, it = scBatchItem();
  if (!b || !it) return;
  scDraftSchedule();
  refreshLeftRow(b.order[b.idx]);
  if (b.idx >= b.order.length - 1) {
    SC.batch = null;
    $('scBatchModal').classList.remove('active');
    renderStep3();
    return;
  }
  scBatchEnter(b.idx + 1);
}

function scBatchSkip() {
  var b = SC.batch, it = scBatchItem();
  if (!b || !it) return;
  scMetaRemove(it);
  it._batchSeq = (it._batchSeq || 0) + 1;
  it.tmdb_id = 0;
  it.tmdb_kind = '';
  it.tmdb_title = '';
  it.tmdb_year = '';
  it.poster_url = '';
  it._skip = true;
  it._manual = false;
  it._matchedSel = null;
  it._metaOverride = null;
  it.meta_override = null;
  it._selResult = null;
  it._results = null;
  it._searched = false;
  it._searching = false;
  it._batchQuery = null;
  scDraftSchedule();
  refreshLeftRow(b.order[b.idx]);
  scUpdateScanInfo();
  if (b.idx >= b.order.length - 1) {
    SC.batch = null;
    $('scBatchModal').classList.remove('active');
    renderStep3();
    return;
  }
  scBatchEnter(b.idx + 1);
}

/* ---------- 分季匹配弹窗（从批量匹配里点某一季打开） ---------- */
SC.season = null;

function scSeasonPickList(r) {
  var seasons = (((r && r._detail) || {}).seasons) || [];
  return seasons.filter(function (s) {
    return (parseInt(s.season, 10) || 0) > 0;
  }).map(function (s) {
    var air = String(s.air_date || '');
    return {
      season: parseInt(s.season, 10) || 0,
      name: s.name || '',
      count: parseInt(s.episode_count, 10) || 0,
      air_date: air,
      year: /^\d{4}/.test(air) ? air.slice(0, 4) : ''
    };
  }).sort(function (a, b) { return a.season - b.season; });
}

/* 源季下拉文案：去掉与「第 N 季」重复的季名，避免出现「第 2 季 · 20 集 · 第 2 季」 */
function scSeasonOptionLabel(s) {
  var base = '第 ' + s.season + ' 季' + (s.count ? ' · ' + s.count + ' 集' : '');
  var name = String(s.name || '').trim();
  if (name && name !== ('第 ' + s.season + ' 季')) base += ' · ' + scEsc(name);
  if (s.year) base += ' · ' + s.year;
  return base;
}

function scSeasonOpen(no) {
  var it = SC.batch ? scBatchItem() : null;
  if (!it || it.kind !== 'tv' || !no || no <= 1) return;
  if (it._orderGroup) {
    showToast('当前采用数字版分组（整组统一取季集），不支持分季单独匹配', 'warning');
    return;
  }
  var sel = SC.batch && SC.batch.sel;
  if (!sel && !it.tmdb_id) {
    showToast('请先选中一个搜索结果作为主季（S01）的 TMDB', 'warning');
    return;
  }
  var pre = Promise.resolve(true);
  if (sel) {
    // 点某一季按钮时，左侧选中的搜索结果就是 S00/S01 的主剧集
    var oldId = parseInt(it.tmdb_id || 0, 10) || 0;
    var newId = parseInt(sel.id || 0, 10) || 0;
    if (!oldId || oldId !== newId) {
      scBindCandidate(it, sel);
      if (SC.batch) refreshLeftRow(SC.batch.order[SC.batch.idx]);
      scUpdateScanInfo();
      pre = scMetaAdopt(it, sel).then(function (res) {
        return !!res;
      });
    }
  }
  pre.then(function (ok) {
    if (!ok || !it.tmdb_id) {
      showToast('主季匹配保存失败，请重试', 'danger');
      return;
    }
    scSeasonModalOpen(it, no);
  });
}

function scSeasonModalOpen(it, no) {
  var src = (it._seasonSources || {})[String(no)] || null;
  SC.season = {
    it: it, no: no,
    query: (src && src.title) || it.name || '',
    results: null, sel: null,
    sourceSeason: src ? (parseInt(src.tmdb_season, 10) || 1) : 1,
    existing: src, searched: false, searching: false,
    seq: 0, detailSeq: 0, resetRight: true,
    eps: null, epsFor: 0, epsLoading: false, epCollapsed: {}
  };
  $('scSeasonModal').classList.add('active');
  if (typeof bringFloatFront === 'function') bringFloatFront($('scSeasonModal'));
  scSeasonBind();
  scSeasonRender();
  scSeasonSearch(SC.season.query, true);
}

function scSeasonClose() {
  SC.season = null;
  var mask = $('scSeasonModal');
  if (mask) mask.classList.remove('active');
  // 焦点退回批量匹配父弹窗，并刷新季按钮颜色（保持父弹窗滚动位置）
  if (typeof bringFloatFront === 'function') bringFloatFront($('scBatchModal'));
  if (SC.batch) scBatchRender();
}

function scSeasonBind() {
  var x = $('scSeasonX');
  if (x) x.onclick = scSeasonClose;
  var c = $('scSeasonCancel');
  if (c) c.onclick = scSeasonClose;
  var s = $('scSeasonSave');
  if (s) s.onclick = scSeasonSave;
  var cl = $('scSeasonClear');
  if (cl) cl.onclick = scSeasonClear;
}

function scSeasonSearch(q) {
  var st = SC.season;
  if (!st) return;
  q = String(q || '').trim() || st.it.name || '';
  st.query = q;
  st.results = null;
  st.searched = false;
  st.searching = true;
  st.sel = null;
  st.resetRight = true;
  st.eps = null;
  st.epsFor = 0;
  st.epsLoading = false;
  st.epsStartedAt = 0;
  st.epsSeq = (st.epsSeq || 0) + 1;
  st.epCollapsed = {};
  var seq = (st.seq || 0) + 1;
  st.seq = seq;
  scSeasonRender();
  scApi('/tmdb/search', {
    kind: 'tv', query: q, limit: 10, with_details: false
  }).then(function (res) {
    if (SC.season !== st || st.seq !== seq) return;
    st.results = res.results || [];
    st.searched = true;
    st.searching = false;
    var pick = null;
    if (st.existing) {
      pick = st.results.filter(function (r) {
        return r.id === st.existing.tmdb_id;
      })[0] || null;
    }
    if (!pick) pick = st.results[0] || null;
    st.sel = pick;
    scSeasonRender();
    if (pick) scSeasonLoadDetail(pick);
  }).catch(function (e) {
    if (SC.season !== st || st.seq !== seq) return;
    st.searched = true;
    st.searching = false;
    st.results = [];
    scSeasonRender();
    showToast('搜索失败：' + e.message, 'danger');
  });
}

function scSeasonLoadDetail(r) {
  var st = SC.season;
  if (!st || !r) return;
  if (r._detail || r._detailLoading) return;
  r._detailLoading = true;
  var seq = (st.detailSeq || 0) + 1;
  st.detailSeq = seq;
  scSeasonRender();
  scApi('/tmdb/detail', {kind: 'tv', tmdb_id: r.id}).then(function (d) {
    if (SC.season !== st || st.detailSeq !== seq) return;
    r._detail = d;
    r._detailLoading = false;
    var list = scSeasonPickList(r);
    if (st.sourceSeason === 1 && list.length &&
        !list.some(function (s) { return s.season === 1; })) {
      st.sourceSeason = list[0].season;
    }
    scSeasonRender();
    scSeasonLoadEps(r);
  }).catch(function () {
    if (SC.season !== st) return;
    r._detailLoading = false;
    scSeasonRender();
  });
}

function scSeasonLoadEps(r) {
  var st = SC.season;
  if (!st || !r) return;
  if (st.epsFor === r.id && st.eps && st.eps.length) {
    scSeasonRender();
    return;
  }
  if (st.epsLoading && st.epsFor === r.id
      && st.epsStartedAt && (Date.now() - st.epsStartedAt) < 25000) {
    return;
  }
  var seq = (st.epsSeq || 0) + 1;
  st.epsSeq = seq;
  st.epsFor = r.id;
  st.eps = null;
  st.epsLoading = true;
  st.epsStartedAt = Date.now();
  st.epCollapsed = {};
  scSeasonRender();
  scFetchEpisodes(r.id, 20000).then(function (d) {
    if (SC.season !== st || st.epsSeq !== seq) return;
    st.eps = d.seasons || [];
    st.epsLoading = false;
    st.epsStartedAt = 0;
    scSeasonRender();
  }).catch(function (e) {
    if (SC.season !== st || st.epsSeq !== seq) return;
    // 失败不缓存，下次打开同一结果会重新拉
    st.eps = null;
    st.epsFor = null;
    st.epsLoading = false;
    st.epsStartedAt = 0;
    scSeasonRender();
    showToast('加载分集信息失败：' + e.message, 'danger');
  });
}

function scSeasonDetailHtml(st) {
  var r = st.sel;
  if (!r) {
    return '<div class="sc-empty" style="padding:30px 0">'
      + (st.searching ? '搜索中…' : '选择左侧结果查看详情') + '</div>';
  }
  var d = r._detail || {};
  var posterSrc = scSeasonPosterSrc(st.it, st.no) || scImg(d.poster || r.poster);
  var title = d.title || r.title;
  var year = d.year || r.year;
  var rating = d.rating || r.rating;
  var genres = d.genres || r.genres || [];
  var runtime = d.runtime || r.runtime || 0;
  var actors = d.actors || r.actors || [];
  var overview = d.overview || r.overview || '';
  var list = scSeasonPickList(r);
  var selSeason = list.filter(function (s) {
    return s.season === st.sourceSeason;
  })[0] || null;
  // 标题旁的年份按「当前选中的这一季」显示，不再固定用全剧第一季的年份
  var seasonYear = (selSeason && selSeason.year) || '';
  var seasonAir = (selSeason && selSeason.air_date) || '';
  var opts = list.map(function (s) {
    return '<option value="' + s.season + '"' + (s.season === st.sourceSeason ? ' selected' : '') + '>'
      + scSeasonOptionLabel(s) + '</option>';
  }).join('');
  return '<div class="sc-batch-detail">'
    + '<div class="sc-batch-top">'
    + (posterSrc ? '<img class="sc-batch-poster" src="' + scEsc(posterSrc) + '" loading="lazy">'
      : '<div class="sc-batch-poster"></div>')
    + '<div class="sc-batch-info">'
    + '<div class="sc-batch-title">' + scEsc(title || '')
    + ' <span>' + (seasonYear || year || '') + '</span></div>'
    + '<div class="sc-batch-meta">剧集'
    + (rating ? ' · ' + Number(rating).toFixed(1) + ' 分' : '')
    + (genres.length ? ' · ' + genres.slice(0, 3).map(scEsc).join(' / ') : '')
    + (runtime ? ' · ' + runtime + ' 分钟' : '') + '</div>'
    + (seasonAir ? '<div class="sc-batch-meta">本季首播：' + scEsc(seasonAir) + '</div>' : '')
    + '<div class="sc-batch-actors">主演：'
    + (actors.length ? actors.slice(0, 6).map(scEsc).join('、') : '—') + '</div>'
    + (r._detailLoading ? '<div class="sc-batch-loading">详情加载中…</div>' : '')
    + '</div></div>'
    + '<div class="sc-season-pick">'
    + '<label>使用该剧的第 <select id="scSeasonPick">'
    + (opts || '<option value="1">第 1 季</option>')
    + '</select> 季</label>'
    + '<span class="sc-season-pick-hint">默认第一季，可改选该条目的其他季；年份按所选季首播日期显示</span>'
    + '</div>'
    + '<div class="sc-batch-plot-wrap">'
    + '<div class="sc-batch-plot-label">简介</div>'
    + '<div class="sc-batch-plot">' + scEsc(overview || '暂无简介') + '</div>'
    + '</div>'
    + scSeasonEpsHtml(st.eps, st.epCollapsed, st.sourceSeason, st.epsLoading)
    + '</div>';
}

function scSeasonRender() {
  var st = SC.season;
  if (!st) return;
  var body = $('scSeasonBody');
  if (!body) return;
  var oldLeft = body.querySelector('.sc-batch-left');
  var oldRight = body.querySelector('.sc-batch-right');
  var leftTop = oldLeft ? oldLeft.scrollTop : 0;
  var rightTop = oldRight ? oldRight.scrollTop : 0;
  var results = st.results || [];
  var rows = '';
  if (st.searching) {
    rows = '<div class="sc-empty" style="padding:18px 0">搜索中…</div>';
  } else if (!results.length) {
    rows = '<div class="sc-empty" style="padding:18px 0">'
      + (st.searched ? '没有找到结果，改关键词再搜' : '') + '</div>';
  } else {
    rows = results.map(function (r) {
      var on = st.sel && st.sel.id === r.id ? ' sel' : '';
      return '<div class="sc-batch-tr' + on + '" data-rid="' + r.id + '">'
        + '<span class="nm" title="' + scEsc(r.title) + '">' + scEsc(r.title) + '</span>'
        + '<span class="yr">' + (r.year || '—') + '</span>'
        + '<span class="rid">' + r.id + '</span></div>';
    }).join('');
  }
  var localNo = st.no;
  var seasonInfo = '';
  (st.it.seasons || []).forEach(function (s) {
    if ((parseInt(s.season, 10) || 0) === localNo) {
      seasonInfo = '本地 S' + scMetaPad(localNo) + ' · '
        + ((s.episodes || []).length) + ' 集';
    }
  });
  body.innerHTML = ''
    + '<div class="sc-batch-path" title="' + scEsc(st.it.path || '') + '">'
    + '<div class="sc-batch-path-main">'
    + '<span class="sc-batch-path-text">' + scEsc(st.it.path || '') + '</span>'
    + '<span class="sc-batch-path-sum">' + scEsc(seasonInfo) + '</span>'
    + '</div>'
    + '</div>'
    + '<div class="sc-batch-search">'
    + '<div class="sc-batch-qwrap"><input id="scSeasonQ" value="'
    + scEsc(st.query || '') + '" placeholder="输入名称搜索 TMDB">'
    + '<button class="sc-batch-clear" id="scSeasonClearQ" title="清空">×</button></div>'
    + '<button class="btn primary" id="scSeasonGo">搜索</button>'
    + '</div>'
    + '<div class="sc-batch-split">'
    + '<div class="sc-batch-left">'
    + '<div class="sc-batch-tr head"><span>搜索结果</span><span>年份</span><span>数据库编号</span></div>'
    + '<div class="sc-batch-rows">' + rows + '</div>'
    + '</div>'
    + '<div class="sc-batch-right">' + scSeasonDetailHtml(st) + '</div>'
    + '</div>';

  var newLeft = body.querySelector('.sc-batch-left');
  var newRight = body.querySelector('.sc-batch-right');
  if (newLeft) newLeft.scrollTop = leftTop;
  if (newRight) newRight.scrollTop = st.resetRight ? 0 : rightTop;
  st.resetRight = false;

  $('scSeasonTitle').textContent = '第 ' + localNo + ' 季匹配';
  var saveBtn = $('scSeasonSave');
  if (saveBtn) {
    saveBtn.textContent = '保存';
    saveBtn.disabled = !st.sel || !!(st.sel && !st.sel._detail);
  }
  var clearBtn = $('scSeasonClear');
  if (clearBtn) clearBtn.style.display = st.existing ? '' : 'none';

  $('scSeasonGo').onclick = function () {
    scSeasonSearch($('scSeasonQ').value);
  };
  $('scSeasonClearQ').onclick = function () {
    var q = $('scSeasonQ');
    q.value = '';
    q.focus();
  };
  $('scSeasonQ').onkeydown = function (e) {
    if (e.key === 'Enter') scSeasonSearch(this.value);
  };
  body.querySelectorAll('.sc-batch-tr[data-rid]').forEach(function (row) {
    row.onclick = function () {
      var rid = parseInt(row.getAttribute('data-rid'), 10);
      var hit = results.filter(function (r) { return r.id === rid; })[0] || null;
      st.sel = hit;
      st.resetRight = true;
      st.sourceSeason = 1;
      st.eps = null;
      st.epsFor = 0;
      st.epsLoading = false;
      st.epCollapsed = {};
      if (hit) {
        var list = scSeasonPickList(hit);
        if (list.length && !list.some(function (s) { return s.season === 1; })) {
          st.sourceSeason = list[0].season;
        }
      }
      scSeasonRender();
      if (hit) {
        scSeasonLoadDetail(hit);
        scSeasonLoadEps(hit);
      }
    };
  });
  var pick = $('scSeasonPick');
  if (pick) {
    pick.onchange = function () {
      st.sourceSeason = parseInt(this.value, 10) || 1;
      scSeasonRender();
    };
  }
  bindSeasonEpsToggle(body, st, scSeasonRender);
}

function scSeasonSave() {
  var st = SC.season;
  if (!st || !st.sel) return;
  if (!st.sel._detail) {
    showToast('详情还在加载，稍等一下再保存', 'warning');
    return;
  }
  var r = st.sel;
  var pickSeason = scSeasonPickList(r).filter(function (s) {
    return s.season === st.sourceSeason;
  })[0] || null;
  var btn = $('scSeasonSave');
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  scApi('/meta/season-source', scMetaScope(st.it, {
    season: st.no,
    source_tmdb_id: r.id,
    source_tmdb_kind: 'tv',
    source_tmdb_season: st.sourceSeason || 1,
    source_title: r.title || '',
    source_year: (pickSeason && pickSeason.year) || r.year || ''
  })).then(function (res) {
    st.it._seasonSplit = res.split ? 1 : 0;
    st.it._seasonSources = res.sources || {};
    scDraftSchedule();
    showToast('第 ' + st.no + ' 季已保存来源', 'success');
    scSeasonClose();
  }).catch(function (e) {
    if (btn) { btn.disabled = false; btn.textContent = '保存'; }
    showToast('保存失败：' + e.message, 'danger');
  });
}

function scSeasonClear() {
  var st = SC.season;
  if (!st || !st.existing) return;
  var btn = $('scSeasonClear');
  if (btn) btn.disabled = true;
  scApi('/meta/season-source', scMetaScope(st.it, {
    season: st.no,
    source_tmdb_id: 0
  })).then(function (res) {
    st.it._seasonSplit = res.split ? 1 : 0;
    st.it._seasonSources = res.sources || {};
    scDraftSchedule();
    showToast('已清除第 ' + st.no + ' 季的单独来源', 'success');
    scSeasonClose();
  }).catch(function (e) {
    if (btn) btn.disabled = false;
    showToast('清除失败：' + e.message, 'danger');
  });
}

/* ---------- 特别篇（S00）逐集匹配 TMDB 电影 ---------- */
SC.special = null;

function scSpecialBaseName(p) {
  var s = String(p || '').replace(/[/\\]+$/, '');
  var i = Math.max(s.lastIndexOf('/'), s.lastIndexOf('\\'));
  return i >= 0 ? s.slice(i + 1) : s;
}

function scSpecialEps(it) {
  var out = [];
  ((it && it.seasons) || []).forEach(function (s) {
    if ((parseInt(s.season, 10) || 0) !== 0) return;
    (s.episodes || []).forEach(function (e) {
      var no = parseInt(e.episode, 10) || 0;
      if (no <= 0) return;
      out.push(e);
    });
  });
  out.sort(function (a, b) {
    return (parseInt(a.episode, 10) || 0) - (parseInt(b.episode, 10) || 0);
  });
  return out;
}

function scSpecialOpen(it) {
  if (!it || it.kind !== 'tv') return;
  if (it._orderGroup) {
    showToast('当前采用数字版分组（整组统一取季集），不支持特别篇逐集匹配', 'warning');
    return;
  }
  if (!it.tmdb_id) {
    showToast('请先匹配主季（第一季）的 TMDB', 'warning');
    return;
  }
  if (!scSpecialEps(it).length) {
    showToast('这部作品没有扫描到 S00 特别篇', 'warning');
    return;
  }
  SC.special = {
    it: it,
    sources: it._episodeSources || {},
    view: 'list',
    ep: 0,
    query: '', results: null, sel: null,
    searching: false, searched: false,
    seq: 0, detailSeq: 0
  };
  var mask = $('scSpecialModal');
  if (mask) mask.classList.add('active');
  if (typeof bringFloatFront === 'function') bringFloatFront(mask);
  scSpecialBind();
  scSpecialRender();
}

function scSpecialClose() {
  SC.special = null;
  var mask = $('scSpecialModal');
  if (mask) mask.classList.remove('active');
  if (SC.batch) {
    scBatchRender();
  } else if (SC.phase === 'wizard' && SC.step === 3) {
    renderLeftList();
    scPaneRenderOnly();
  }
}

function scSpecialBind() {
  var x = $('scSpecialX');
  if (x) x.onclick = scSpecialClose;
  var c = $('scSpecialClose');
  if (c) c.onclick = scSpecialClose;
  var b = $('scSpecialBack');
  if (b) b.onclick = function () {
    var st = SC.special;
    if (!st) return;
    st.view = 'list';
    st.ep = 0;
    st.results = null;
    st.sel = null;
    st.searching = false;
    st.searched = false;
    scSpecialRender();
  };
  var s = $('scSpecialSave');
  if (s) s.onclick = scSpecialSave;
}

function scSpecialSearch(q) {
  var st = SC.special;
  if (!st) return;
  q = String(q || '').trim() || st.it.name || '';
  st.query = q;
  st.results = null;
  st.searched = false;
  st.searching = true;
  st.sel = null;
  var seq = (st.seq || 0) + 1;
  st.seq = seq;
  scSpecialRender();
  scApi('/tmdb/search', {
    kind: 'movie', query: q, limit: 10, with_details: false
  }).then(function (res) {
    if (SC.special !== st || st.seq !== seq) return;
    st.results = res.results || [];
    st.searched = true;
    st.searching = false;
    st.sel = st.results[0] || null;
    scSpecialRender();
    if (st.sel) scSpecialLoadDetail(st.sel);
  }).catch(function (e) {
    if (SC.special !== st || st.seq !== seq) return;
    st.searched = true;
    st.searching = false;
    st.results = [];
    scSpecialRender();
    showToast('搜索失败：' + e.message, 'danger');
  });
}

function scSpecialLoadDetail(r) {
  var st = SC.special;
  if (!st || !r || r._detail || r._detailLoading) return;
  r._detailLoading = true;
  var seq = (st.detailSeq || 0) + 1;
  st.detailSeq = seq;
  scSpecialRender();
  scApi('/tmdb/detail', {kind: 'movie', tmdb_id: r.id}).then(function (d) {
    if (SC.special !== st || st.detailSeq !== seq) return;
    r._detail = d;
    r._detailLoading = false;
    scSpecialRender();
  }).catch(function () {
    if (SC.special !== st) return;
    r._detailLoading = false;
    scSpecialRender();
  });
}

function scSpecialDetailHtml(st) {
  var r = st.sel;
  if (!r) {
    return '<div class="sc-empty" style="padding:30px 0">'
      + (st.searching ? '搜索中…' : '选择左侧结果查看详情') + '</div>';
  }
  var d = r._detail || {};
  var title = d.title || r.title;
  var year = d.year || r.year;
  var rating = d.rating || r.rating;
  var runtime = d.runtime || r.runtime || 0;
  var genres = d.genres || r.genres || [];
  var actors = d.actors || r.actors || [];
  var overview = d.overview || r.overview || '';
  var poster = d.poster || r.poster || '';
  var fanart = d.fanart || '';
  return '<div class="sc-batch-detail">'
    + '<div class="sc-special-detail-head">'
    + (poster ? '<img class="sc-batch-poster" style="width:150px;height:225px" src="'
        + scEsc(scImg(poster)) + '" loading="lazy">'
      : '<div class="sc-batch-poster" style="width:150px;height:225px"></div>')
    + '<div class="info">'
    + '<div class="sc-batch-title">' + scEsc(title || '')
    + ' <span>' + (year || '') + '</span></div>'
    + '<div class="sc-batch-meta">电影'
    + (rating ? ' · ' + Number(rating).toFixed(1) + ' 分' : '')
    + (genres.length ? ' · ' + genres.slice(0, 3).map(scEsc).join(' / ') : '')
    + (runtime ? ' · ' + runtime + ' 分钟' : '') + '</div>'
    + '<div class="sc-batch-actors">主演：'
    + (actors.length ? actors.slice(0, 6).map(scEsc).join('、') : '—') + '</div>'
    + (r._detailLoading ? '<div class="sc-batch-loading">详情加载中…</div>' : '')
    + '</div></div>'
    + '<div class="sc-batch-plot-wrap">'
    + '<div class="sc-batch-plot-label">简介</div>'
    + '<div class="sc-batch-plot">' + scEsc(overview || '暂无简介') + '</div>'
    + '</div>'
    + (fanart ? '<div class="sc-batch-plot-label" style="margin-top:14px">横版剧照（写入该集缩略图）</div>'
        + '<img class="sc-special-backdrop" src="' + scEsc(scImg(fanart)) + '" loading="lazy">'
      : '')
    + '</div>';
}

function scSpecialListHtml(st) {
  var it = st.it;
  var eps = scSpecialEps(it);
  var rows = eps.map(function (e) {
    var no = parseInt(e.episode, 10) || 0;
    var key = '0:' + no;
    var src = (st.sources || {})[key] || null;
    var local = e.title || scSpecialBaseName(e.path || e.name || '') || '（无标题）';
    var bound = src
      ? (src.title || '') + (src.year ? ' · ' + src.year : '')
      : '未绑定，按主剧集刮削';
    return '<div class="sc-special-row" data-ep="' + no + '">'
      + '<span class="no">S00E' + scMetaPad(no) + '</span>'
      + '<span class="nm" title="' + scEsc(local) + '">' + scEsc(local) + '</span>'
      + '<span class="bound' + (src ? '' : ' empty') + '" title="' + scEsc(bound) + '">'
      + scEsc(bound) + '</span>'
      + '<button type="button" class="btn sc-special-search" data-ep="' + no + '">'
      + (src ? '更换' : '搜索') + '</button>'
      + (src ? '<button type="button" class="btn danger sc-special-clear" data-ep="'
          + no + '">清除</button>' : '')
      + '</div>';
  }).join('');
  var n = eps.length;
  var boundN = 0;
  eps.forEach(function (e) {
    if ((st.sources || {})['0:' + (parseInt(e.episode, 10) || 0)]) boundN++;
  });
  return '<div class="sc-batch-path" title="' + scEsc(it.path || '') + '">'
    + '<div class="sc-batch-path-main">'
    + '<span class="sc-batch-path-text">' + scEsc(it.path || '') + '</span>'
    + '<span class="sc-batch-path-sum">本地 S00 · ' + n + ' 集 · 已绑定 ' + boundN + ' 集</span>'
    + '</div></div>'
    + '<div class="sc-special-hint">每一集可以单独搜索 TMDB 里的电影版条目；'
    + '不绑定或清除后，该集仍按整季方式跟随主剧集刮削。</div>'
    + '<div class="sc-special-list">' + rows + '</div>';
}

function scSpecialRender() {
  var st = SC.special;
  if (!st) return;
  var body = $('scSpecialBody');
  if (!body) return;
  var title = $('scSpecialTitle');
  var back = $('scSpecialBack');
  var save = $('scSpecialSave');
  if (st.view === 'list') {
    if (title) title.textContent = '特别篇匹配 · S00';
    if (back) back.style.display = 'none';
    if (save) save.style.display = 'none';
    body.innerHTML = scSpecialListHtml(st);
    body.querySelectorAll('.sc-special-search').forEach(function (btn) {
      btn.onclick = function () {
        var ep = parseInt(btn.getAttribute('data-ep'), 10) || 0;
        var e = scSpecialEps(st.it).filter(function (x) {
          return (parseInt(x.episode, 10) || 0) === ep;
        })[0] || {};
        st.view = 'search';
        st.ep = ep;
        st.results = null;
        st.sel = null;
        st.searched = false;
        st.searching = false;
        scSpecialRender();
        var q = e.title || st.it.name || '';
        var qEl = $('scSpecialQ');
        if (qEl) qEl.value = q;
        scSpecialSearch(q);
      };
    });
    body.querySelectorAll('.sc-special-clear').forEach(function (btn) {
      btn.onclick = scSpecialClear;
    });
    return;
  }
  // 搜索视图
  var epNo = st.ep;
  if (title) title.textContent = 'S00E' + scMetaPad(epNo) + ' 匹配电影';
  if (back) back.style.display = '';
  if (save) {
    save.style.display = '';
    save.disabled = !st.sel || !!(st.sel && !st.sel._detail);
  }
  var results = st.results || [];
  var rows = '';
  if (st.searching) {
    rows = '<div class="sc-empty" style="padding:18px 0">搜索中…</div>';
  } else if (!results.length) {
    rows = '<div class="sc-empty" style="padding:18px 0">'
      + (st.searched ? '没有找到结果，改关键词再搜' : '') + '</div>';
  } else {
    rows = results.map(function (r) {
      var on = st.sel && st.sel.id === r.id ? ' sel' : '';
      return '<div class="sc-batch-tr' + on + '" data-rid="' + r.id + '">'
        + '<span class="nm" title="' + scEsc(r.title) + '">' + scEsc(r.title) + '</span>'
        + '<span class="yr">' + (r.year || '—') + '</span>'
        + '<span class="rid">' + r.id + '</span></div>';
    }).join('');
  }
  body.innerHTML = ''
    + '<div class="sc-batch-path"><div class="sc-batch-path-main">'
    + '<span class="sc-batch-path-text">' + scEsc(st.it.path || '') + '</span>'
    + '<span class="sc-batch-path-sum">本地 S00E' + scMetaPad(epNo) + '</span>'
    + '</div></div>'
    + '<div class="sc-batch-search">'
    + '<div class="sc-batch-qwrap"><input id="scSpecialQ" value="'
    + scEsc(st.query || '') + '" placeholder="输入电影名称搜索 TMDB">'
    + '<button class="sc-batch-clear" id="scSpecialClearQ" title="清空">×</button></div>'
    + '<button class="btn primary" id="scSpecialGo">搜索</button>'
    + '</div>'
    + '<div class="sc-batch-split">'
    + '<div class="sc-batch-left">'
    + '<div class="sc-batch-tr head"><span>搜索结果</span><span>年份</span><span>数据库编号</span></div>'
    + '<div class="sc-batch-rows">' + rows + '</div>'
    + '</div>'
    + '<div class="sc-batch-right">' + scSpecialDetailHtml(st) + '</div>'
    + '</div>';
  $('scSpecialGo').onclick = function () {
    scSpecialSearch($('scSpecialQ').value);
  };
  $('scSpecialClearQ').onclick = function () {
    var q = $('scSpecialQ');
    q.value = '';
    q.focus();
  };
  $('scSpecialQ').onkeydown = function (e) {
    if (e.key === 'Enter') scSpecialSearch(this.value);
  };
  body.querySelectorAll('.sc-batch-tr[data-rid]').forEach(function (row) {
    row.onclick = function () {
      var rid = parseInt(row.getAttribute('data-rid'), 10);
      var hit = results.filter(function (r) { return r.id === rid; })[0] || null;
      st.sel = hit;
      scSpecialRender();
      if (hit) scSpecialLoadDetail(hit);
    };
  });
}

/* 把选中的电影元信息写进主剧集的 S00 草稿（override），
   让「编辑刮削信息」和第 3 步季汇总里直接出现，并可继续微调 */
function scSpecialDraftBind(it, ep, detail, title, year) {
  var ov = Object.assign({}, it._metaOverride || it.meta_override || {});
  var eps = Object.assign({}, ov.episodes || {});
  var key = '0:' + ep;
  var cur = Object.assign({}, eps[key] || {});
  var d = detail || {};
  cur.title = d.title || title || '';
  cur.plot = d.overview || '';
  cur.aired = d.premiered || '';
  cur.rating = Number(d.rating || 0) || 0;
  cur.runtime = Number(d.runtime || 0) || 0;
  eps[key] = cur;
  ov.episodes = eps;
  it._metaOverride = ov;
  it.meta_override = ov;
  scMetaRememberOverride(it, it.tmdb_id, ov);
  return ov;
}

function scSpecialDraftClear(it, ep) {
  var src = it._metaOverride || it.meta_override;
  if (!src) return;
  var ov = Object.assign({}, src);
  var eps = Object.assign({}, ov.episodes || {});
  delete eps['0:' + ep];
  if (Object.keys(eps).length) ov.episodes = eps;
  else delete ov.episodes;
  it._metaOverride = ov;
  it.meta_override = ov;
  scMetaRememberOverride(it, it.tmdb_id, ov);
}

function scSpecialSave() {
  var st = SC.special;
  if (!st || !st.sel || !st.sel._detail) {
    showToast('详情还在加载，稍等一下再保存', 'warning');
    return;
  }
  var r = st.sel;
  var ep = st.ep;
  var btn = $('scSpecialSave');
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  scApi('/meta/episode-source', scMetaScope(st.it, {
    season: 0,
    episode: ep,
    source_tmdb_id: r.id,
    source_title: r.title || '',
    source_year: r.year || ''
  })).then(function (res) {
    st.it._episodeSources = res.episodes || {};
    st.sources = st.it._episodeSources;
    // 同步进主剧集 S00 草稿，打开编辑弹窗即可微调
    scSpecialDraftBind(st.it, ep, r._detail, r.title, r.year);
    st.view = 'list';
    st.ep = 0;
    st.results = null;
    st.sel = null;
    scDraftSchedule();
    if (btn) { btn.disabled = false; btn.textContent = '保存'; }
    showToast('S00E' + scMetaPad(ep) + ' 已绑定电影，并写入 S00 草稿',
              'success');
    scSpecialRender();
  }).catch(function (e) {
    if (btn) { btn.disabled = false; btn.textContent = '保存'; }
    showToast('保存失败：' + e.message, 'danger');
  });
}

function scSpecialClear(ev) {
  var st = SC.special;
  if (!st) return;
  var btn = ev && ev.currentTarget ? ev.currentTarget : null;
  var ep = btn ? (parseInt(btn.getAttribute('data-ep'), 10) || 0) : 0;
  if (!ep) return;
  if (btn) btn.disabled = true;
  scApi('/meta/episode-source', scMetaScope(st.it, {
    season: 0, episode: ep, source_tmdb_id: 0
  })).then(function (res) {
    st.it._episodeSources = res.episodes || {};
    st.sources = st.it._episodeSources;
    // 清除来源时同时撤掉写进 S00 草稿的对应条目，恢复跟随主剧集
    scSpecialDraftClear(st.it, ep);
    scDraftSchedule();
    showToast('已清除 S00E' + scMetaPad(ep) + ' 的电影来源', 'success');
    scSpecialRender();
  }).catch(function (e) {
    if (btn) btn.disabled = false;
    showToast('清除失败：' + e.message, 'danger');
  });
}

/* ---------- 编辑刮削信息 ---------- */
SC.meta = null;
SC.metaExternal = null;

function scMetaPad(n) { return (n < 10 ? '0' : '') + n; }
function scMetaVal(id) { var e = $(id); return e ? e.value : ''; }
function scMetaNum(id) {
  var v = parseFloat(scMetaVal(id));
  return isNaN(v) ? 0 : v;
}
function scMetaSplit(s) {
  return String(s || '').split(/[、,，/|]+/).map(function (x) {
    return x.trim();
  }).filter(Boolean);
}

/* 主演输入支持「名字（角色）」：孙才桢（于雷） → {name, role, order}
   多个用 、 , ， ; 分隔；括号里的 / 不当分隔符，避免把角色拆开 */
function scMetaActors(s) {
  var out = [];
  String(s || '').split(/[、,，;；\n]+/).forEach(function (x) {
    x = String(x || '').trim();
    if (!x) return;
    var m = x.match(/^(.+?)\s*[（(]\s*(.*?)\s*[）)]$/);
    out.push({
      name: m ? m[1].trim() : x,
      role: m ? m[2].trim() : '',
      order: out.length
    });
  });
  return out;
}

/* 演员列表只取名字（详情卡片等展示用） */
function scActorNames(v) {
  return (v || []).map(function (a) {
    return a && typeof a === 'object' ? (a.name || '') : String(a == null ? '' : a);
  }).filter(Boolean);
}

/* 编辑弹窗的演员行：统一成 [{name, role, ...}]，兼容结构化列表和旧的「名字（角色）」字符串 */
function scMetaActorList(v) {
  var out = [];
  (v || []).forEach(function (x) {
    if (x && typeof x === 'object') {
      out.push({
        name: x.name || '', role: x.role || '',
        tmdb_id: Number(x.tmdb_id || 0) || 0, profile: x.profile || ''
      });
    } else {
      scMetaActors(String(x == null ? '' : x)).forEach(function (a) {
        out.push({name: a.name, role: a.role, tmdb_id: 0, profile: ''});
      });
    }
  });
  return out;
}

function scMetaActorRowHtml(a) {
  a = a || {};
  var extra = '';
  if (a.tmdb_id || a.profile) {
    extra = ' data-extra="' + scEsc(JSON.stringify({
      tmdb_id: Number(a.tmdb_id || 0) || 0, profile: a.profile || ''
    })) + '"';
  }
  return '<div class="sc-meta-actor"' + extra + '>'
    + '<input class="sc-meta-actor-name" data-history-kind="ui:sc_meta_actor_name" placeholder="演员" value="' + scEsc(a.name || '') + '">'
    + '<input class="sc-meta-actor-role" data-history-kind="ui:sc_meta_actor_role" placeholder="角色" value="' + scEsc(a.role || '') + '">'
    + '<button type="button" class="sc-meta-actor-del" title="删除">×</button>'
    + '</div>';
}

function scMetaActorRows(v) {
  var list = scMetaActorList(v);
  if (!list.length) list = [{name: '', role: ''}];
  return list.map(scMetaActorRowHtml).join('');
}

/* 从弹窗 DOM 收集演员，按行序写 order；没填名字的行忽略 */
function scMetaActorsFromDom() {
  var out = [];
  document.querySelectorAll('#scMetaActors .sc-meta-actor').forEach(function (row) {
    var n = row.querySelector('.sc-meta-actor-name');
    var r = row.querySelector('.sc-meta-actor-role');
    var name = n ? String(n.value || '').trim() : '';
    var role = r ? String(r.value || '').trim() : '';
    if (!name) return;
    var extra = {};
    try { extra = JSON.parse(row.getAttribute('data-extra') || '{}'); } catch (e) {}
    out.push({
      name: name, role: role, order: out.length,
      tmdb_id: Number(extra.tmdb_id || 0) || 0,
      profile: extra.profile || ''
    });
  });
  return out;
}

function scMetaActorBindRow(row) {
  var del = row.querySelector('.sc-meta-actor-del');
  if (!del) return;
  del.onclick = function () {
    var box = $('scMetaActors');
    // 只剩一行时不清空容器，避免没有输入框可填
    if (box && box.children.length <= 1) {
      row.querySelectorAll('input').forEach(function (i) { i.value = ''; });
      return;
    }
    row.remove();
  };
}

/* 本地图片上传：读成 dataURL 发给后端，成功后把缓存文件名交给回调 */
function scMetaUploadFile(input, cb) {
  var f = input.files && input.files[0];
  if (!f) return;
  if (f.size > 10 * 1024 * 1024) {
    showToast('图片超过 10MB', 'warning');
    input.value = '';
    return;
  }
  var reader = new FileReader();
  reader.onload = function () {
    scApi('/override/upload', { name: f.name, data: reader.result })
      .then(function (res) {
        cb(res.path);
        showToast('图片已上传，保存后生效', 'success');
      })
      .catch(function (e) {
        showToast('上传失败：' + e.message, 'danger');
      });
  };
  reader.onerror = function () {
    showToast('读取本地图片失败', 'danger');
  };
  reader.readAsDataURL(f);
}

function scMetaTarget() {
  if (SC.metaExternal) {
    var x = SC.metaExternal;
    return {it: x.item, result: x.result, batch: false, external: true};
  }
  // 点「手动填写元信息」时强制用作品自身信息占位，不套任何 TMDB 搜索结果
  var forceManual = !!SC.metaForceManual;
  if (SC.batch) {
    var bit = scBatchItem();
    return {
      it: bit,
      result: forceManual
        ? (bit ? scManualResult(bit) : null)
        : (SC.batch.sel || (bit ? scManualResult(bit) : null)),
      batch: true
    };
  }
  var it = SC.draft.items[SC.selIdx];
  return {
    it: it,
    result: forceManual
      ? (it ? scManualResult(it) : null)
      : (it && (scPaneSel(it) || scManualResult(it))),
    batch: false
  };
}

function scMetaResultId(r) {
  return parseInt((r && r.id) || 0, 10) || 0;
}

/* 当前选中的搜索结果是否就是作品已采用的那一条 */
function scMetaIsAdopted(it, r) {
  var rid = scMetaResultId(r);
  if (!rid || !it) return false;
  if (rid !== (parseInt(it.tmdb_id || 0, 10) || 0)) return false;
  var rg = (r && r.group_id) || '';
  var ig = it._orderGroup || '';
  return String(rg) === String(ig);
}

/* 每条搜索结果自己的一份编辑：{ "<tmdb_id>": override } */
function scMetaResultOverride(it, rid) {
  if (!it || !rid) return null;
  var map = it._metaOverrides || {};
  var ov = map[String(rid)];
  return ov && typeof ov === 'object' ? ov : null;
}

function scMetaRememberOverride(it, rid, ov) {
  if (!it || !rid) return;
  if (!it._metaOverrides) it._metaOverrides = {};
  it._metaOverrides[String(rid)] = ov || {};
}

function scMetaBase(m) {
  var it = m.item, r = m.result || {};
  var nos = (it.seasons || []).map(function (s) {
    return parseInt(s.season, 10) || 0;
  });
  if (m.scope) {
    var sc = Object.assign({}, m.scope);
    sc.meta_id = Number(m.metaId || sc.meta_id || 0) || 0;
    return sc;
  }
  var d = SC.draft || {};
  return {
    source_type: d.source_type || 'local',
    drive: d.source_type === 'cloud' ? (d.drive || '') : '',
    source_id: d.source_id || '0',
    kind: it.kind || 'movie',
    path: it.path || '',
    name: it.name || '',
    year: it.year || '',
    // 编辑弹窗针对「当前选中的这条搜索结果」，不是作品上一次采用的结果
    tmdb_id: scMetaResultId(r) || it.tmdb_id || 0,
    tmdb_kind: (r && r.kind) || it.tmdb_kind || it.kind || '',
    order: (r && scMetaResultId(r))
      ? (scIsDigital(r) ? 'digital' : 'aired') : (it._order || ''),
    order_group: (r && scMetaResultId(r))
      ? (scIsDigital(r) ? String(r.group_id || '') : '') : (it._orderGroup || ''),
    seasons: nos,
    meta_id: Number(m.metaId || 0) || 0,
    // 未采用的其它结果只预览，不落库
    preview: !!m.preview,
    // 当前结果自己的编辑（可能还没写回表）随请求带上
    override: (m.ov && typeof m.ov === 'object') ? m.ov
      : (it.meta_override || it._metaOverride || null)
  };
}

function scMetaOpenExternal(ctx) {
  SC.metaExternal = ctx;
  scMetaOpen(true);
}

/* 「手动填写元信息」：明确采用手填内容，解绑已有 TMDB、取消跳过。
   不传任何 TMDB 搜索结果，填完保存后条目标记为「手动」。 */
function scManualMetaOpen(it) {
  if (!it) return;
  var hadTmdb = Number(it.tmdb_id || 0) > 0;
  // 原来就是手填的（没绑 TMDB 且已有内容）保持手动状态；否则等保存成功再标记
  var keepManual = !hadTmdb && !!(it._manual || scItemOverride(it));
  it.tmdb_id = 0;
  it.tmdb_kind = '';
  it.tmdb_title = '';
  it.tmdb_year = '';
  it.poster_url = '';
  it._selResult = null;
  it._skip = false;
  it._manual = keepManual;
  delete it.folder_name;
  if (hadTmdb) {
    it._metaOverride = null;
    it.meta_override = null;
  }
  if (SC.batch) SC.batch.sel = null;
  scDraftSchedule();
  if (SC.batch) scBatchRender();
  else { scPaneRenderOnly(); refreshLeftRow(SC.selIdx); }
  // 之前绑定过 TMDB：先删表记录和旧海报，避免手填内容混着 TMDB 元信息
  var ready = hadTmdb ? scMetaRemove(it) : Promise.resolve();
  ready.then(function () {
    SC.metaForceManual = true;
    scMetaOpen();
    SC.metaForceManual = false;
  });
}

function scMetaOpen(fromExternal) {
  var ext = fromExternal ? SC.metaExternal : null;
  if (!fromExternal) SC.metaExternal = null;
  var t = ext ? {it: ext.item, result: ext.result, batch: false, external: true}
    : scMetaTarget();
  if (!t.it) {
    showToast('请先选择一部作品', 'warning');
    return;
  }
  // 搜不到 TMDB 时也能手填元信息：没有搜索结果就用作品自身信息占位
  if (!t.result) t.result = scManualResult(t.it);
  var adopted = scMetaIsAdopted(t.it, t.result);
  var rid = scMetaResultId(t.result);
  var ov = adopted ? (scItemOverride(t.it) || {})
    : (scMetaResultOverride(t.it, rid) || {});
  if (adopted && rid) scMetaRememberOverride(t.it, rid, ov);
  var m = {
    item: t.it, result: t.result, batch: t.batch, ov: ov,
    preview: !adopted,
    nfo: null, nfoSeasons: {}, nfoEpisodes: {},
    loadedSeasons: {}, loadedEpisodes: {}, loadingSeasons: {},
    loading: true, error: '', external: ext || null,
    scope: ext ? ext.scope : null,
    metaId: ext ? Number(ext.meta_id || 0) || 0 : 0,
    seasonPoster: {}, epStills: {},
    posterLocal: ov.poster_local || '',
    seasonLocal: {}, epLocal: {},
    extraEps: {}, deletedEps: {},
    extraSeasons: {}, deletedSeasons: {},
    emptySeasons: {},
    _fresh: true
  };
  // 手动添加/删除过的季（存在 override.extra_seasons / deleted_seasons）
  (ov.extra_seasons || []).forEach(function (k) {
    var n = parseInt(k, 10);
    if (!isNaN(n) && n >= 0) m.extraSeasons[String(n)] = m.extraSeasons[String(n)] || {};
  });
  (ov.deleted_seasons || []).forEach(function (k) {
    var n = parseInt(k, 10);
    if (!isNaN(n) && n >= 0) m.deletedSeasons[String(n)] = true;
  });
  (ov.empty_seasons || []).forEach(function (k) {
    var n = parseInt(k, 10);
    if (!isNaN(n) && n >= 0) m.emptySeasons[String(n)] = true;
  });
  Object.keys(ov.seasons || {}).forEach(function (no) {
    var s = (ov.seasons || {})[no] || {};
    if (s.poster_local) m.seasonLocal[no] = s.poster_local;
  });
  Object.keys(ov.episodes || {}).forEach(function (key) {
    var e = (ov.episodes || {})[key] || {};
    if (e.still_local) m.epLocal[key] = e.still_local;
  });
  SC.meta = m;
  $('scMetaModal').classList.add('active');
  if (typeof bringFloatFront === 'function') bringFloatFront($('scMetaModal'));
  scMetaRender();
  scApi('/meta/detail', scMetaBase(m)).then(function (res) {
    if (SC.meta !== m) return;
    m.loading = false;
    m.metaId = Number(res.id || m.metaId || 0) || 0;
    m.nfo = res.fields || {};
    m.nfoSeasons = res.seasons || {};
    m.nfoEpisodes = res.episodes || {};
    m.ov = res.override || {};
    m.deletedEps = {};
    (m.ov.deleted_episodes || []).forEach(function (k) {
      m.deletedEps[String(k)] = true;
    });
    m.extraSeasons = {};
    m.deletedSeasons = {};
    (m.ov.extra_seasons || []).forEach(function (k) {
      var n = parseInt(k, 10);
      if (!isNaN(n) && n >= 0) m.extraSeasons[String(n)] = {};
    });
    // 手动添加的季也要能保存季标题/简介（非本地季不会出现在 res.seasons 里）
    Object.keys(m.extraSeasons).forEach(function (k) {
      m.loadedSeasons[k] = true;
    });
    (m.ov.deleted_seasons || []).forEach(function (k) {
      var n = parseInt(k, 10);
      if (!isNaN(n) && n >= 0) m.deletedSeasons[String(n)] = true;
    });
    m.emptySeasons = {};
    (m.ov.empty_seasons || []).forEach(function (k) {
      var n = parseInt(k, 10);
      if (!isNaN(n) && n >= 0) m.emptySeasons[String(n)] = true;
    });
    m.cacheSeasons = null;
    m.posterUrl = res.poster || '';
    m.fanartUrl = res.fanart || '';
    m.posterLocal = m.ov.poster_local || '';
    m.seasonLocal = {};
    m.epLocal = {};
    Object.keys(m.ov.seasons || {}).forEach(function (no) {
      var s = (m.ov.seasons || {})[no] || {};
      if (s.poster_local) m.seasonLocal[no] = s.poster_local;
    });
    Object.keys(m.ov.episodes || {}).forEach(function (key) {
      var e = (m.ov.episodes || {})[key] || {};
      if (e.still_local) m.epLocal[key] = e.still_local;
    });
    Object.keys(m.nfoSeasons).forEach(function (k) {
      m.loadedSeasons[k] = true;
      if (m.nfoSeasons[k] && m.nfoSeasons[k].poster) {
        m.seasonPoster[k] = m.nfoSeasons[k].poster;
      }
    });
    Object.keys(m.nfoEpisodes).forEach(function (k) {
      m.loadedEpisodes[k] = true;
      if (m.nfoEpisodes[k] && m.nfoEpisodes[k].still) {
        m.epStills[k] = m.nfoEpisodes[k].still;
      }
    });
    if (m.external && typeof m.external.onLoaded === 'function') {
      try { m.external.onLoaded(res); } catch (e) {}
    }
    scMetaRender();
  }).catch(function (e) {
    if (SC.meta !== m) return;
    m.loading = false;
    m.error = e.message || '读取失败';
    scMetaRender();
    showToast('读取匹配元信息失败：' + m.error, 'danger');
  });
}

function scMetaMainHtml() {
  var m = SC.meta, it = m.item, r = m.result, ov = m.ov || {};
  var d = r._detail || {};
  var nfo = m.nfo || {};
  function pick(key) {
    if (ov[key] !== undefined && ov[key] !== null && ov[key] !== '') return ov[key];
    if (nfo[key] !== undefined && nfo[key] !== null && nfo[key] !== '') return nfo[key];
    return d[key] !== undefined ? d[key] : r[key];
  }
  var title = pick('title') || d.title || r.title || it.name || '';
  var orig = pick('original_title') || d.original_title || r.original_title || '';
  var year = pick('year') || d.year || r.year || it.year || '';
  var rating = pick('rating');
  if (rating === '' || rating === null || rating === undefined) rating = d.rating || r.rating || '';
  if (rating !== '' && rating !== null && rating !== undefined && !isNaN(Number(rating))) {
    rating = Number(rating).toFixed(1);
  }
  var runtime = pick('runtime');
  if (runtime === undefined || runtime === null || runtime === '') runtime = d.runtime || r.runtime || '';
  if (Number(runtime) === 0) runtime = '';
  var genres = (pick('genres') || d.genres || r.genres || []).join(' / ');
  var actors = scMetaActorList(pick('actors') || d.actors || r.actors || []);
  var directors = (pick('directors') || []).join('、');
  var writers = (pick('writers') || []).join('、');
  var tags = (pick('tags') || []).join('、');
  var cert = pick('certification') || '';
  var collection = pick('collection') || '';
  var trailer = pick('trailer') || '';
  var plot = pick('plot') || d.overview || r.overview || '';
  var mode = ov.poster_mode || (ov.poster_local ? 'local' : (ov.poster_url ? 'url' : 'tmdb'));
  var purl = scNormImgUrl(ov.poster_url);
  var src = mode === 'local' && m.posterLocal
    ? (SC_API + '/override/image/' + m.posterLocal)
    : (mode === 'url' && purl ? scImg(purl) : scImg(m.posterUrl || d.poster || r.poster || ''));
  return (Number(r.id || 0) ? '' : '<div class="sc-meta-sub" style="margin:0 0 8px">没有 TMDB 数据：标题、简介、海报按你填写的内容生成 NFO；季/集来自本地扫描，可改季标题和每集标题。</div>')
    + '<div class="sc-meta-grid">'
    + '<div class="sc-meta-field"><label>标题</label><input id="scMTitle" value="' + scEsc(title) + '"></div>'
    + '<div class="sc-meta-field"><label>年份</label><input id="scMYear" value="' + scEsc(year) + '"></div>'
    + '<div class="sc-meta-field sc-meta-wide"><label>原始标题</label><input id="scMOrig" value="' + scEsc(orig) + '"></div>'
    + '<div class="sc-meta-field"><label>评分</label><input id="scMRating" value="' + scEsc(rating) + '"></div>'
    + '<div class="sc-meta-field"><label>时长</label><input id="scMRuntime" placeholder="分钟" value="' + scEsc(runtime) + '"></div>'
    + '<div class="sc-meta-field sc-meta-wide"><label>类型</label><input id="scMGenres" placeholder="多个用 / 分隔" value="' + scEsc(genres) + '"></div>'
    + '<div class="sc-meta-field sc-meta-wide"><label>导演</label><input id="scMDirectors" placeholder="多个用 、 分隔" value="' + scEsc(directors) + '"></div>'
    + '<div class="sc-meta-field sc-meta-wide"><label>编剧</label><input id="scMWriters" placeholder="多个用 、 分隔" value="' + scEsc(writers) + '"></div>'
    + '<div class="sc-meta-field"><label>分级</label><input id="scMCert" placeholder="如 PG-13 / R" value="' + scEsc(cert) + '"></div>'
    + '<div class="sc-meta-field"><label>合集</label><input id="scMCollection" placeholder="如 复仇者联盟系列" value="' + scEsc(collection) + '"></div>'
    + '<div class="sc-meta-field sc-meta-wide"><label>标签</label><input id="scMTags" placeholder="多个用 、 分隔" value="' + scEsc(tags) + '"></div>'
    + '<div class="sc-meta-field sc-meta-wide"><label>预告片</label><input id="scMTrailer" placeholder="https://www.youtube.com/watch?v=..." value="' + scEsc(trailer) + '"></div>'
    + '<div class="sc-meta-field sc-meta-wide sc-meta-actors-field"><label>主演</label>'
    + '<div class="sc-meta-actors-wrap">'
    + '<div class="sc-meta-actors" id="scMetaActors">' + scMetaActorRows(actors) + '</div>'
    + '<div class="sc-meta-actor-add-row">'
    + '<button type="button" class="btn" id="scMetaActorAdd">添加演员</button>'
    + '<span class="sc-meta-sub">演员和角色分开填，不需要的可以删除</span>'
    + '</div></div></div>'
    + '<div class="sc-meta-field sc-meta-wide"><label>简介</label><textarea id="scMPlot">' + scEsc(plot) + '</textarea></div>'
    + '</div>'
    + (m.loading ? '<div class="sc-meta-sub" style="margin:6px 0">读取本地 NFO…</div>' : '')
    + (m.error ? '<div class="sc-meta-sub" style="margin:6px 0;color:#d4380d">本地 NFO 读取失败：' + scEsc(m.error) + '</div>' : '')
    + '<div class="sc-meta-poster">'
    + '<img class="sc-meta-poster-img" id="scMPosterImg" src="' + scEsc(src) + '">'
    + '<div class="sc-meta-poster-fields">'
    + '<div class="sc-meta-radios">'
    + '<label><input type="radio" name="scMPosterMode" value="tmdb"' + (mode === 'tmdb' ? ' checked' : '') + '> 使用 TMDB 原海报</label>'
    + '<label><input type="radio" name="scMPosterMode" value="url"' + (mode === 'url' ? ' checked' : '') + '> 自定义图片 URL</label>'
    + '<label><input type="radio" name="scMPosterMode" value="local"' + (mode === 'local' ? ' checked' : '') + '> 上传本地图片</label>'
    + '</div>'
    + '<div class="sc-meta-poster-row" id="scMPosterUrlRow"' + (mode === 'url' ? '' : ' style="display:none"') + '>'
    + '<input type="text" id="scMPosterUrl" placeholder="https://... 图片地址" value="' + scEsc(purl) + '">'
    + '</div>'
    + '<div class="sc-meta-poster-row" id="scMPosterFileRow"' + (mode === 'local' ? '' : ' style="display:none"') + '>'
    + '<input type="file" id="scMPosterFile" accept="image/jpeg,image/png,image/webp">'
    + '<span class="sc-meta-sub">' + (m.posterLocal ? ('已上传：' + scEsc(m.posterLocal)) : 'JPG/PNG/WebP，最大 10MB') + '</span>'
    + '</div>'
    + '</div></div>';
}

function scMetaTvHtml() {
  var m = SC.meta, it = m.item, r = m.result, ov = m.ov || {};
  if (it.kind !== 'tv') return '';
  m.deletedEps = m.deletedEps || {};
  m.deletedSeasons = m.deletedSeasons || {};
  m.extraSeasons = m.extraSeasons || {};
  m.emptySeasons = m.emptySeasons || {};
  var delSeasons = m.deletedSeasons;
  // 编辑期间插入季会改季号，缓存用临时副本，取消编辑不影响原始 TMDB 缓存
  var cache = m.cacheSeasons || (it._epsCache || {})[r.id] || [];
  // 没有 TMDB（手动元信息）：用本地扫描到的季/集作为可编辑列表
  if (!cache.length && !Number(r.id || 0)) {
    cache = (it.seasons || []).map(function (s) {
      return {
        season: parseInt(s.season, 10) || 0,
        name: '',
        episodes: (s.episodes || []).map(function (e) {
          return {episode: parseInt(e.episode, 10) || 0,
                  title: e.title || '', aired: e.aired || '', plot: ''};
        }).filter(function (e) { return e.episode > 0; })
      };
    });
  }
  var cmap = {};
  cache.forEach(function (s) { cmap[parseInt(s.season, 10) || 0] = s; });
  var nfos = m.nfoSeasons || {};
  var nfoe = m.nfoEpisodes || {};
  // 表里已有该季集快照的季以表为准：TMDB 有 40 集、表里只保留 20 集时，
  // 不再把 TMDB 多出的集铺出来（删除集后不会重新出现）
  var snapSeasons = {};
  Object.keys(nfoe).forEach(function (k) {
    // 第 0 季（特别篇）也是合法季号，不能再用 if (no) 判断，
    // 否则删除 S00E01 后又会被 TMDB 缓存重新铺回来
    var no = parseInt(String(k).split(':')[0], 10) || 0;
    snapSeasons[no] = true;
  });
  // 编辑弹窗以 TMDB 的季/集为准（TMDB 缓存 + 表里的 seasons/episodes），
  // 不把本地扫描多出的集并进来，方便和本地文件集数对比缺漏
  var seasonMap = {};
  function ensureSeason(no) {
    no = parseInt(no, 10) || 0;
    if (!seasonMap[no]) seasonMap[no] = {season: no, name: '', episodes: {}};
    return seasonMap[no];
  }
  cache.forEach(function (s) {
    var no = parseInt(s.season, 10) || 0;
    if (delSeasons[String(no)]) return;
    // 插入新季时这个季号由用户手动填写，不再用 TMDB 缓存铺集
    if (m.emptySeasons[String(no)]) return;
    var sm = ensureSeason(no);
    if (s.name) sm.name = s.name;
    if (snapSeasons[no]) return;
    (s.episodes || []).forEach(function (e) {
      var n = parseInt(e.episode, 10) || 0;
      if (!n) return;
      // 已删除的集不要再从 TMDB 缓存铺回来（快照里没有该集时也能生效）
      if (m.deletedEps[no + ':' + n]) return;
      sm.episodes[n] = {episode: n, title: e.title || '',
                        aired: e.aired || '', plot: e.plot || ''};
    });
  });
  Object.keys(nfos).forEach(function (k) {
    if (!delSeasons[String(k)]) ensureSeason(k);
  });
  [nfoe, (ov.episodes || {}), (m.extraEps || {})].forEach(function (mp) {
    Object.keys(mp || {}).forEach(function (k) {
      if (m.deletedEps[k]) return;
      var parts = String(k).split(':');
      var no = parseInt(parts[0], 10) || 0;
      var ep = parseInt(parts[1], 10) || 0;
      // 第 0 季（特别篇）也是合法季号，只校验集号
      if (ep <= 0) return;
      if (delSeasons[String(no)]) return;
      var sm = ensureSeason(no);
      var cur = sm.episodes[ep] || {episode: ep, title: '', aired: '', plot: ''};
      var e = mp[k] || {};
      if (e.title !== undefined && e.title !== null) cur.title = e.title;
      if (e.aired !== undefined && e.aired !== null) cur.aired = e.aired;
      if (e.plot !== undefined && e.plot !== null) cur.plot = e.plot;
      sm.episodes[ep] = cur;
    });
  });
  // 手动添加的季：即使 TMDB 没有、也没有集，也要在编辑列表里保留
  Object.keys(m.extraSeasons || {}).forEach(function (k) {
    if (!delSeasons[String(k)]) ensureSeason(k);
  });
  (ov.extra_seasons || []).forEach(function (k) {
    if (!delSeasons[String(k)]) ensureSeason(k);
  });
  var allSeasons = Object.keys(seasonMap).map(function (k) {
    var s = seasonMap[k];
    var eps = Object.keys(s.episodes).map(function (n) { return s.episodes[n]; })
      .sort(function (a, b) { return a.episode - b.episode; });
    return {season: s.season, name: s.name, episodes: eps};
  }).filter(function (s) {
    return !delSeasons[String(s.season)];
  }).sort(function (a, b) { return a.season - b.season; });
  var out = '<div class="sc-meta-sub" style="margin:16px 0 4px">剧集季 / 集</div>';
  var maxSeasonNo = -1;
  allSeasons.forEach(function (s) {
    var no = parseInt(s.season, 10) || 0;
    if (no > maxSeasonNo) maxSeasonNo = no;
    var so = (ov.seasons || {})[String(no)] || {};
    var sf = nfos[String(no)] || {};
    var cs = cmap[no] || {};
    var exs = (m.extraSeasons || {})[String(no)] || {};
    var smode = so.poster_mode || (so.poster_local ? 'local' : (so.poster_url ? 'url' : 'tmdb'));
    var surl = scNormImgUrl(so.poster_url);
    var slocal = m.seasonLocal[no] || so.poster_local || '';
    var stitle = so.title || sf.title || exs.title || cs.name || '';
    var ssrc = smode === 'local' && slocal
      ? (SC_API + '/override/image/' + slocal)
      : (smode === 'url' && surl ? scImg(surl)
        : scImg(m.seasonPoster[no] || sf.poster || cs.poster || ''));
    var epMap = {};
    (s.episodes || []).forEach(function (e) {
      var n = parseInt(e.episode, 10) || 0;
      if (n) epMap[n] = e;
    });
    var epNos = Object.keys(epMap).map(function (x) { return parseInt(x, 10); })
      .filter(function (n) { return n > 0; })
      .sort(function (a, b) { return a - b; });
    out += '<details class="sc-meta-season" data-season="' + no + '" data-loaded="1">'
      + '<summary><span>第 ' + no + ' 季</span>'
      + '<span class="sc-meta-season-name" data-season="' + no + '">' + scEsc(stitle) + '</span>'
      + '<span>· ' + epNos.length + ' 集</span>'
      + '<button type="button" class="btn danger scMetaSeasonDel" data-season="' + no + '" title="从刮削元信息中删除整季（本地文件不动）">删除</button>'
      + '</summary>'
      + '<div class="sc-meta-grid">'
      + '<div class="sc-meta-field"><label>季标题</label><input class="scMetaSeasonTitle" data-history-kind="ui:sc_meta_season_title" data-season="' + no + '" value="' + scEsc(stitle) + '"></div>'
      + '<div class="sc-meta-field sc-meta-wide"><label>季简介</label><textarea class="scMetaSeasonPlot" data-season="' + no + '">' + scEsc(so.plot || sf.plot || cs.plot || '') + '</textarea></div>'
      + '</div>'
      + '<div class="sc-meta-poster" style="margin:8px 0">'
      + '<img class="sc-meta-thumb" id="scMetaSeasonImg_' + no + '"' + (ssrc ? (' src="' + scEsc(ssrc) + '"') : '') + '>'
      + '<div class="sc-meta-poster-fields"><div class="sc-meta-radios">'
      + '<label><input type="radio" name="scMSeasonMode_' + no + '" value="tmdb"' + (smode === 'tmdb' ? ' checked' : '') + '> TMDB</label>'
      + '<label><input type="radio" name="scMSeasonMode_' + no + '" value="url"' + (smode === 'url' ? ' checked' : '') + '> URL</label>'
      + '<label><input type="radio" name="scMSeasonMode_' + no + '" value="local"' + (smode === 'local' ? ' checked' : '') + '> 上传</label>'
      + '</div>'
      + '<div class="sc-meta-poster-row scMetaSeasonUrlRow_' + no + '"' + (smode === 'url' ? '' : ' style="display:none"') + '>'
      + '<input type="text" class="scMetaSeasonUrl" data-history-kind="ui:sc_meta_season_url" data-season="' + no + '" value="' + scEsc(surl) + '" placeholder="https://..."></div>'
      + '<div class="sc-meta-poster-row scMetaSeasonFileRow_' + no + '"' + (smode === 'local' ? '' : ' style="display:none"') + '>'
      + '<input type="file" class="scMetaSeasonFile" data-season="' + no + '" accept="image/jpeg,image/png,image/webp"></div>'
      + '</div></div>'
      + '<div class="sc-meta-ep-list">';
    epNos.forEach(function (epNo) {
      var e = epMap[epNo] || {};
      var key = no + ':' + epNo;
      // 编辑弹窗里渲染出来的每一集都可以保存：
      // 本地有、TMDB 没有的集（如 33 集）也要收集，否则保存时被丢掉
      m.loadedEpisodes[key] = true;
      var eo = (ov.episodes || {})[key] || {};
      var ef = nfoe[key] || {};
      var ce = {};
      (cs.episodes || []).forEach(function (x) {
        if ((parseInt(x.episode, 10) || 0) === epNo) ce = x;
      });
      var ex = (m.extraEps || {})[key] || {};
      var etitle = eo.title || ex.title || ef.title || ce.title || e.title || '';
      var eaired = eo.aired || ef.aired || ce.aired || '';
      var erating = (eo.rating !== undefined && eo.rating !== null && eo.rating !== '')
        ? eo.rating : (ef.rating || ce.rating || '');
      var eplot = eo.plot || ef.plot || ce.plot || '';
      var emode = eo.still_mode || (eo.still_local ? 'local' : (eo.still_url ? 'url' : 'tmdb'));
      var eurl = scNormImgUrl(eo.still_url);
      var elocal = m.epLocal[key] || eo.still_local || '';
      var esrc = emode === 'local' && elocal
        ? (SC_API + '/override/image/' + elocal)
        : (emode === 'url' && eurl ? scImg(eurl)
          : scImg(m.epStills[key] || ef.still || ce.still || ''));
      out += '<details class="sc-meta-ep" data-season="' + no + '" data-ep="' + epNo + '">'
        + '<summary><span class="no">S' + scMetaPad(no) + 'E' + scMetaPad(epNo) + '</span>'
        + '<span>' + scEsc(etitle || '（无标题）') + '</span>'
        + '<button type="button" class="btn danger scMetaEpDel" data-season="' + no + '" data-ep="' + epNo + '" title="从刮削元信息中删除这一集">删除</button>'
        + '</summary>'
        + '<div class="sc-meta-grid">'
        + '<div class="sc-meta-field"><label>集号</label><input class="scMetaEpNoEdit" data-history-kind="ui:sc_meta_ep_no" data-season="' + no + '" data-ep="' + epNo + '" value="' + epNo + '" title="同季内可改集号，撞号会提示；只改刮削元信息，不改文件名"></div>'
        + '<div class="sc-meta-field"><label>标题</label><input class="scMetaEpTitle" data-history-kind="ui:sc_meta_ep_title" data-season="' + no + '" data-ep="' + epNo + '" value="' + scEsc(etitle) + '"></div>'
        + '<div class="sc-meta-field"><label>日期</label><input class="scMetaEpAired" data-history-kind="ui:sc_meta_ep_aired" data-season="' + no + '" data-ep="' + epNo + '" value="' + scEsc(eaired) + '"></div>'
        + '<div class="sc-meta-field"><label>评分</label><input class="scMetaEpRating" data-history-kind="ui:sc_meta_ep_rating" data-season="' + no + '" data-ep="' + epNo + '" value="' + scEsc(erating) + '"></div>'
        + '<div class="sc-meta-field sc-meta-wide"><label>简介</label><textarea class="scMetaEpPlot" data-season="' + no + '" data-ep="' + epNo + '">' + scEsc(eplot) + '</textarea></div>'
        + '<div class="sc-meta-field sc-meta-wide"><label>剧照</label><div>'
        + '<div class="sc-meta-radios">'
        + '<label><input type="radio" name="scMEpMode_' + no + '_' + epNo + '" value="tmdb"' + (emode === 'tmdb' ? ' checked' : '') + '> TMDB</label>'
        + '<label><input type="radio" name="scMEpMode_' + no + '_' + epNo + '" value="url"' + (emode === 'url' ? ' checked' : '') + '> URL</label>'
        + '<label><input type="radio" name="scMEpMode_' + no + '_' + epNo + '" value="local"' + (emode === 'local' ? ' checked' : '') + '> 上传</label>'
        + '</div>'
        + '<div class="sc-meta-poster-row scMetaEpUrlRow_' + no + '_' + epNo + '"' + (emode === 'url' ? '' : ' style="display:none"') + '>'
        + '<input type="text" class="scMetaEpUrl" data-history-kind="ui:sc_meta_ep_url" data-season="' + no + '" data-ep="' + epNo + '" value="' + scEsc(eurl) + '"></div>'
        + '<div class="sc-meta-poster-row scMetaEpFileRow_' + no + '_' + epNo + '"' + (emode === 'local' ? '' : ' style="display:none"') + '>'
        + '<input type="file" class="scMetaEpFile" data-season="' + no + '" data-ep="' + epNo + '" accept="image/jpeg,image/png,image/webp"></div>'
        + '<img class="sc-meta-thumb" id="scMetaEpImg_' + no + '_' + epNo + '"' + (esrc ? (' src="' + scEsc(esrc) + '"') : '') + '>'
        + '</div></div>'
        + '</div></details>';
    });
    out += '<div class="sc-meta-ep-add">'
      + '<button type="button" class="btn scMetaAddEpBtn" data-season="' + no + '">+ 添加集</button>'
      + '<div class="sc-meta-ep-addrow" data-season="' + no + '" style="display:none">'
      + '<input class="scMetaAddEpNo" data-history-kind="ui:sc_meta_ep_no" data-season="' + no + '" value="' + (epNos.length ? epNos[epNos.length - 1] + 1 : 1) + '" placeholder="集号（默认最后一集+1）">'
      + '<input class="scMetaAddEpTitle" data-history-kind="ui:sc_meta_ep_title" data-season="' + no + '" placeholder="标题（可选）">'
      + '<button type="button" class="btn primary scMetaAddEpOk" data-season="' + no + '">添加</button>'
      + '<button type="button" class="btn scMetaAddEpCancel" data-season="' + no + '">取消</button>'
      + '</div></div>';
    out += '</div></details>';
  });
  out += '<div class="sc-meta-season-add">'
    + '<button type="button" class="btn scMetaAddSeasonBtn">+ 添加季</button>'
    + '<div class="sc-meta-ep-addrow sc-meta-season-addrow" style="display:none">'
    + '<input class="scMetaAddSeasonNo" data-history-kind="ui:sc_meta_season_no" value="' + (maxSeasonNo < 0 ? 1 : maxSeasonNo + 1) + '" placeholder="季号（默认最后一季+1）">'
    + '<input class="scMetaAddSeasonTitle" data-history-kind="ui:sc_meta_season_title" placeholder="季标题（可选）">'
    + '<button type="button" class="btn primary scMetaAddSeasonOk">添加</button>'
    + '<button type="button" class="btn scMetaAddSeasonCancel">取消</button>'
    + '</div></div>';
  return out;
}

function scMetaBind() {
  var m = SC.meta;
  function modeOf(name) {
    var el = document.querySelector('input[name="' + name + '"]:checked');
    return el ? el.value : 'tmdb';
  }
  function showPosterRow(mode) {
    $('scMPosterUrlRow').style.display = mode === 'url' ? '' : 'none';
    $('scMPosterFileRow').style.display = mode === 'local' ? '' : 'none';
    if (mode === 'tmdb') $('scMPosterImg').src = scImg(m.posterUrl || m.result.poster || '');
    if (mode === 'url') $('scMPosterImg').src = scImg(scNormImgUrl(scMetaVal('scMPosterUrl')));
    if (mode === 'local' && m.posterLocal) {
      $('scMPosterImg').src = SC_API + '/override/image/' + m.posterLocal;
    }
  }
  document.querySelectorAll('input[name="scMPosterMode"]').forEach(function (el) {
    el.onchange = function () { showPosterRow(modeOf('scMPosterMode')); };
  });
  if ($('scMPosterUrl')) {
    $('scMPosterUrl').onchange = function () {
      var u = scNormImgUrl(this.value);
      if (u !== this.value) this.value = u;
      if (modeOf('scMPosterMode') === 'url') $('scMPosterImg').src = scImg(u);
    };
  }
  if ($('scMPosterFile')) {
    $('scMPosterFile').onchange = function () {
      scMetaUploadFile(this, function (name) {
        m.posterLocal = name;
        $('scMPosterImg').src = SC_API + '/override/image/' + name;
        showToast('本地海报已上传，保存后生效', 'success');
      });
    };
  }
  document.querySelectorAll('#scMetaActors .sc-meta-actor').forEach(scMetaActorBindRow);
  if ($('scMetaActorAdd')) {
    $('scMetaActorAdd').onclick = function () {
      var box = $('scMetaActors');
      if (!box) return;
      var div = document.createElement('div');
      div.className = 'sc-meta-actor';
      div.innerHTML = '<input class="sc-meta-actor-name" data-history-kind="ui:sc_meta_actor_name" placeholder="演员">'
        + '<input class="sc-meta-actor-role" data-history-kind="ui:sc_meta_actor_role" placeholder="角色">'
        + '<button type="button" class="sc-meta-actor-del" title="删除">×</button>';
      box.appendChild(div);
      scMetaActorBindRow(div);
      if (div.scrollIntoView) div.scrollIntoView({block: 'nearest'});
      var inp = div.querySelector('.sc-meta-actor-name');
      if (inp) inp.focus();
    };
  }
  document.querySelectorAll('.scMetaSeasonFile').forEach(function (el) {
    el.onchange = function () {
      var no = this.getAttribute('data-season');
      scMetaUploadFile(this, function (name) {
        m.seasonLocal[no] = name;
        var img = $('scMetaSeasonImg_' + no);
        if (img) img.src = SC_API + '/override/image/' + name;
      });
    };
  });
  document.querySelectorAll('.scMetaEpFile').forEach(function (el) {
    el.onchange = function () {
      var no = this.getAttribute('data-season');
      var ep = this.getAttribute('data-ep');
      scMetaUploadFile(this, function (name) {
        m.epLocal[no + ':' + ep] = name;
        var img = $('scMetaEpImg_' + no + '_' + ep);
        if (img) img.src = SC_API + '/override/image/' + name;
      });
    };
  });
  document.querySelectorAll('input[name^="scMSeasonMode_"],input[name^="scMEpMode_"]').forEach(function (el) {
    el.onchange = function () {
      var name = el.name;
      var isSeason = name.indexOf('scMSeasonMode_') === 0;
      var key = name.substring(name.indexOf('_') + 1);
      var mode = modeOf(name);
      var urlRow, fileRow;
      if (isSeason) {
        urlRow = document.querySelector('.scMetaSeasonUrlRow_' + key);
        fileRow = document.querySelector('.scMetaSeasonFileRow_' + key);
      } else {
        urlRow = document.querySelector('.scMetaEpUrlRow_' + key);
        fileRow = document.querySelector('.scMetaEpFileRow_' + key);
      }
      if (urlRow) urlRow.style.display = mode === 'url' ? '' : 'none';
      if (fileRow) fileRow.style.display = mode === 'local' ? '' : 'none';
    };
  });
  document.querySelectorAll('.scMetaSeasonUrl').forEach(function (el) {
    el.onchange = function () {
      var no = this.getAttribute('data-season');
      var u = scNormImgUrl(this.value);
      if (u !== this.value) this.value = u;
      scSetThumbSrc($('scMetaSeasonImg_' + no), u ? scImg(u) : '');
    };
  });
  document.querySelectorAll('.scMetaEpUrl').forEach(function (el) {
    el.onchange = function () {
      var no = this.getAttribute('data-season');
      var ep = this.getAttribute('data-ep');
      var u = scNormImgUrl(this.value);
      if (u !== this.value) this.value = u;
      scSetThumbSrc($('scMetaEpImg_' + no + '_' + ep), u ? scImg(u) : '');
    };
  });
  document.querySelectorAll('.scMetaSeasonTitle').forEach(function (el) {
    el.oninput = function () {
      var no = el.getAttribute('data-season');
      var nameEl = document.querySelector('.sc-meta-season-name[data-season="' + no + '"]');
      if (nameEl) nameEl.textContent = this.value || '';
    };
  });
  document.querySelectorAll('.scMetaEpTitle').forEach(function (el) {
    el.oninput = function () {
      var det = this.closest ? this.closest('.sc-meta-ep') : null;
      if (!det) return;
      var summary = det.querySelector('summary');
      if (!summary) return;
      var spans = summary.querySelectorAll('span');
      var ttl = spans.length > 1 ? spans[spans.length - 1] : null;
      if (ttl) ttl.textContent = this.value || '（无标题）';
    };
  });
  document.querySelectorAll('.scMetaEpDel').forEach(function (btn) {
    btn.onclick = function (ev) {
      if (ev) { ev.preventDefault(); ev.stopPropagation(); }
      scMetaDeleteEpisode(this.getAttribute('data-season'),
                          this.getAttribute('data-ep'));
    };
  });
  document.querySelectorAll('.scMetaEpNoEdit').forEach(function (inp) {
    inp.onchange = function () {
      scMetaRenumberEpisode(this.getAttribute('data-season'),
                            this.getAttribute('data-ep'), this.value);
    };
    inp.onkeydown = function (ev) {
      if (ev.key === 'Enter') { ev.preventDefault(); this.blur(); }
    };
  });
  document.querySelectorAll('.scMetaAddEpBtn').forEach(function (btn) {
    btn.onclick = function () {
      var no = this.getAttribute('data-season');
      var row = document.querySelector('.sc-meta-ep-addrow[data-season="' + no + '"]');
      if (row) {
        row.style.display = '';
        var inp = row.querySelector('.scMetaAddEpNo');
        if (inp) inp.focus();
      }
    };
  });
  document.querySelectorAll('.scMetaAddEpOk').forEach(function (btn) {
    btn.onclick = function () { scMetaAddEpisode(this.getAttribute('data-season')); };
  });
  document.querySelectorAll('.scMetaAddEpCancel').forEach(function (btn) {
    btn.onclick = function () {
      var row = document.querySelector('.sc-meta-ep-addrow[data-season="' + this.getAttribute('data-season') + '"]');
      if (row) row.style.display = 'none';
    };
  });
  document.querySelectorAll('.scMetaAddEpNo').forEach(function (inp) {
    inp.onkeydown = function (ev) {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        scMetaAddEpisode(this.getAttribute('data-season'));
      }
    };
  });
  document.querySelectorAll('.scMetaSeasonDel').forEach(function (btn) {
    btn.onclick = function (ev) {
      if (ev) { ev.preventDefault(); ev.stopPropagation(); }
      scMetaDeleteSeason(this.getAttribute('data-season'));
    };
  });
  var addSeasonBtn = document.querySelector('.scMetaAddSeasonBtn');
  if (addSeasonBtn) {
    addSeasonBtn.onclick = function () {
      var row = document.querySelector('.sc-meta-season-addrow');
      if (!row) return;
      row.style.display = '';
      var noInp = row.querySelector('.scMetaAddSeasonNo');
      var list = document.querySelectorAll('.sc-meta-season[data-season]');
      var max = -1;
      list.forEach(function (el) {
        var n = parseInt(el.getAttribute('data-season'), 10);
        if (!isNaN(n) && n > max) max = n;
      });
      if (noInp) {
        noInp.value = String(max + 1);
        noInp.focus();
        noInp.select();
      }
    };
  }
  var addSeasonOk = document.querySelector('.scMetaAddSeasonOk');
  if (addSeasonOk) addSeasonOk.onclick = function () { scMetaAddSeason(); };
  var addSeasonCancel = document.querySelector('.scMetaAddSeasonCancel');
  if (addSeasonCancel) {
    addSeasonCancel.onclick = function () {
      var row = document.querySelector('.sc-meta-season-addrow');
      if (row) row.style.display = 'none';
    };
  }
  var addSeasonNo = document.querySelector('.scMetaAddSeasonNo');
  if (addSeasonNo) {
    addSeasonNo.onkeydown = function (ev) {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        scMetaAddSeason();
      }
    };
  }
  // 预览图加载失败提示（主海报/季海报/集剧照）
  ['#scMPosterImg', '[id^="scMetaSeasonImg_"]', '[id^="scMetaEpImg_"]']
    .forEach(function (sel) {
      document.querySelectorAll(sel).forEach(scThumbWatch);
    });
}

/* 解析「添加集」输入：211 / E211 / S00E211 都接受 */
function scMetaParseEpNo(text) {
  var s = String(text == null ? '' : text).trim();
  if (!s) return null;
  var mt = /^[Ss](\d{1,3})\s*[Ee](\d{1,4})$/.exec(s);
  if (mt) return {season: parseInt(mt[1], 10), ep: parseInt(mt[2], 10)};
  mt = /^[Ee](\d{1,4})$/.exec(s);
  if (mt) return {season: null, ep: parseInt(mt[1], 10)};
  mt = /^(\d{1,4})$/.exec(s);
  if (mt) return {season: null, ep: parseInt(mt[1], 10)};
  return null;
}

/* ---------- 编辑弹窗内编号调整（只改元信息，不动本地文件名） ---------- */

/* 把某季里集号 >= fromEp 的集整体 +delta（用于插入） */
function scMetaShiftEpKeys(no, fromEp, delta) {
  var m = SC.meta;
  if (!m || !delta) return;
  no = parseInt(no, 10);
  fromEp = parseInt(fromEp, 10);
  if (isNaN(no) || no < 0 || isNaN(fromEp) || fromEp <= 0) return;
  var maps = [m.nfoEpisodes, m.ov && m.ov.episodes, m.extraEps, m.epLocal,
              m.epStills, m.loadedEpisodes, m.deletedEps];
  maps.forEach(function (map) {
    if (!map) return;
    var list = [];
    Object.keys(map).forEach(function (k) {
      var p = String(k).split(':');
      if (p.length !== 2) return;
      var sn = parseInt(p[0], 10);
      var ep = parseInt(p[1], 10);
      if (isNaN(sn) || isNaN(ep) || sn !== no || ep < fromEp) return;
      list.push({from: k, ep: ep, to: no + ':' + (ep + delta)});
    });
    // 后移时从大到小处理，避免覆盖还没搬走的集
    list.sort(function (a, b) {
      return delta > 0 ? b.ep - a.ep : a.ep - b.ep;
    });
    list.forEach(function (x) {
      if (x.from === x.to) return;
      map[x.to] = map[x.from];
      delete map[x.from];
    });
  });
}

/* 把季号 >= fromNo 的季（连同其下所有集）整体 +delta（用于插入季） */
function scMetaShiftSeasonKeys(fromNo, delta) {
  var m = SC.meta;
  if (!m || !delta) return;
  fromNo = parseInt(fromNo, 10);
  if (isNaN(fromNo) || fromNo < 0) return;
  var seasonMaps = [m.nfoSeasons, m.ov && m.ov.seasons, m.seasonLocal,
                    m.seasonPoster, m.loadedSeasons, m.extraSeasons,
                    m.deletedSeasons, m.emptySeasons];
  seasonMaps.forEach(function (map) {
    if (!map) return;
    var list = [];
    Object.keys(map).forEach(function (k) {
      var n = parseInt(k, 10);
      if (isNaN(n) || n < fromNo) return;
      list.push({from: k, n: n, to: String(n + delta)});
    });
    list.sort(function (a, b) {
      return delta > 0 ? b.n - a.n : a.n - b.n;
    });
    list.forEach(function (x) {
      if (x.from === x.to) return;
      map[x.to] = map[x.from];
      delete map[x.from];
    });
  });
  var epMaps = [m.nfoEpisodes, m.ov && m.ov.episodes, m.extraEps, m.epLocal,
                m.epStills, m.loadedEpisodes, m.deletedEps];
  epMaps.forEach(function (map) {
    if (!map) return;
    var list = [];
    Object.keys(map).forEach(function (k) {
      var p = String(k).split(':');
      if (p.length !== 2) return;
      var sn = parseInt(p[0], 10);
      var ep = parseInt(p[1], 10);
      if (isNaN(sn) || isNaN(ep) || sn < fromNo) return;
      list.push({from: k, sn: sn, to: (sn + delta) + ':' + ep});
    });
    list.sort(function (a, b) {
      return delta > 0 ? b.sn - a.sn : a.sn - b.sn;
    });
    list.forEach(function (x) {
      if (x.from === x.to) return;
      map[x.to] = map[x.from];
      delete map[x.from];
    });
  });
}

/* 插入季时同步调整本次编辑用的 TMDB 缓存副本（不动原始缓存，取消编辑即还原） */
function scMetaShiftCacheSeasons(fromNo, delta) {
  var m = SC.meta;
  if (!m || !delta) return;
  fromNo = parseInt(fromNo, 10);
  if (isNaN(fromNo) || fromNo < 0) return;
  var base = m.cacheSeasons || ((m.item && m.item._epsCache || {})[m.result.id] || []);
  m.cacheSeasons = JSON.parse(JSON.stringify(base));
  m.cacheSeasons.forEach(function (s) {
    var n = parseInt(s.season, 10) || 0;
    if (n >= fromNo) s.season = n + delta;
  });
  m.cacheSeasons.sort(function (a, b) {
    return (parseInt(a.season, 10) || 0) - (parseInt(b.season, 10) || 0);
  });
}

/* 手动把某一集改成同季内另一个集号（目标已存在则拒绝） */
function scMetaRenumberEpisode(no, ep, newEp) {
  var m = SC.meta;
  if (!m) return;
  no = parseInt(no, 10);
  ep = parseInt(ep, 10);
  newEp = parseInt(String(newEp == null ? '' : newEp).trim(), 10);
  if (isNaN(no) || no < 0 || !ep) return;
  if (isNaN(newEp) || newEp <= 0) {
    showToast('集号必须是正整数', 'warning');
    scMetaRender();
    return;
  }
  if (newEp === ep) return;
  if (document.querySelector('.scMetaEpTitle[data-season="' + no
      + '"][data-ep="' + newEp + '"]')) {
    showToast('S' + scMetaPad(no) + 'E' + scMetaPad(newEp)
      + ' 已存在，请先删除或改号后再试', 'warning');
    scMetaRender();
    return;
  }
  // 先收集当前表单，重新渲染时不丢已填内容
  var data = scMetaCollect();
  m.ov = data.ov;
  m.nfo = Object.assign({}, m.nfo || {}, data.main);
  m.nfoSeasons = Object.assign({}, m.nfoSeasons || {}, data.seasonFields);
  m.nfoEpisodes = Object.assign({}, m.nfoEpisodes || {}, data.episodeFields);
  m.deletedEps = m.deletedEps || {};
  m.extraEps = m.extraEps || {};
  m.loadedEpisodes = m.loadedEpisodes || {};
  var from = no + ':' + ep;
  var to = no + ':' + newEp;
  [m.nfoEpisodes, m.ov.episodes, m.extraEps, m.epLocal, m.epStills,
   m.loadedEpisodes].forEach(function (map) {
    if (!map || !(from in map)) return;
    map[to] = map[from];
    delete map[from];
  });
  // 旧编号不再存在：保存时让后端删掉旧记录，也避免 TMDB 缓存再补回来
  m.deletedEps[from] = true;
  delete m.deletedEps[to];
  m.loadedEpisodes[to] = true;
  scMetaRender();
  var det = document.querySelector('.sc-meta-ep[data-season="' + no
    + '"][data-ep="' + newEp + '"]');
  if (det) det.open = true;
  showToast('已把 S' + scMetaPad(no) + 'E' + scMetaPad(ep) + ' 改为 S'
    + scMetaPad(no) + 'E' + scMetaPad(newEp) + '，点「保存」后生效', 'success');
}

/* 手动补充一集（TMDB 缺集/本地有多余文件时用），保存时随 episodeFields 写入表 */
function scMetaAddEpisode(no) {
  var m = SC.meta;
  if (!m) return;
  var cur = parseInt(no, 10);
  if (isNaN(cur) || cur < 0) return;
  var noEl = document.querySelector('.scMetaAddEpNo[data-season="' + cur + '"]');
  var titleEl = document.querySelector('.scMetaAddEpTitle[data-season="' + cur + '"]');
  var parsed = scMetaParseEpNo(noEl ? noEl.value : '');
  // 第 0 季（特别篇）也是合法季号，不能再用 !no 判断
  if (!parsed || parsed.ep <= 0) {
    showToast('请输入正确的集号，如 211、E211 或 S00E211', 'warning');
    if (noEl) noEl.focus();
    return;
  }
  var titleVal = titleEl ? String(titleEl.value || '').trim() : '';
  no = cur;
  var ep = parsed.ep;
  // 输入带季号的写法（S01E05）时按输入的季号添加
  if (parsed.season !== null && parsed.season !== cur) {
    if (!document.querySelector('.sc-meta-season[data-season="' + parsed.season + '"]')) {
      showToast('第 ' + parsed.season + ' 季不在本次编辑范围，请切到该季再添加', 'warning');
      if (noEl) noEl.focus();
      return;
    }
    no = parsed.season;
  }
  var exists = !!document.querySelector('.scMetaEpTitle[data-season="' + no
    + '"][data-ep="' + ep + '"]');
  // 先收集当前表单，重新渲染时不丢已填内容
  var data = scMetaCollect();
  m.ov = data.ov;
  m.nfo = Object.assign({}, m.nfo || {}, data.main);
  m.nfoSeasons = Object.assign({}, m.nfoSeasons || {}, data.seasonFields);
  m.nfoEpisodes = Object.assign({}, m.nfoEpisodes || {}, data.episodeFields);
  // 集号已被占用时按插入处理：原第 ep 集起整体后移 +1，为新集腾位置
  if (exists) scMetaShiftEpKeys(no, ep, 1);
  m.extraEps = m.extraEps || {};
  delete m.deletedEps[no + ':' + ep];
  m.extraEps[no + ':' + ep] = {
    title: titleVal
  };
  m.loadedEpisodes[no + ':' + ep] = true;
  scMetaRender();
  var det = document.querySelector('.sc-meta-ep[data-season="' + no + '"][data-ep="' + ep + '"]');
  if (det) det.open = true;
  // 跨季添加时展开目标季，否则新集藏在收起的季里看不到
  var sdet = document.querySelector('.sc-meta-season[data-season="' + no + '"]');
  if (sdet) sdet.open = true;
  showToast(exists
    ? ('已在 S' + scMetaPad(no) + 'E' + scMetaPad(ep) + ' 插入新集，原第 '
      + ep + ' 集起顺延 +1，填写后点保存')
    : ('已添加 S' + scMetaPad(no) + 'E' + scMetaPad(ep) + '，填写后点保存'), 'success');
}

/* 从元信息中删除一集：保存时写入 deleted_episodes，后端删除表记录 */
function scMetaDeleteEpisode(no, ep) {
  var m = SC.meta;
  if (!m) return;
  no = parseInt(no, 10);
  ep = parseInt(ep, 10) || 0;
  // 第 0 季（特别篇）也是合法季号，只校验集号
  if (isNaN(no) || no < 0 || !ep) return;
  var key = no + ':' + ep;
  // 先收集当前表单，重新渲染时不丢已填内容
  var data = scMetaCollect();
  m.ov = data.ov;
  m.nfo = Object.assign({}, m.nfo || {}, data.main);
  m.nfoSeasons = Object.assign({}, m.nfoSeasons || {}, data.seasonFields);
  m.nfoEpisodes = Object.assign({}, m.nfoEpisodes || {}, data.episodeFields);
  delete m.nfoEpisodes[key];
  m.extraEps = m.extraEps || {};
  delete m.extraEps[key];
  if (m.ov.episodes) {
    delete m.ov.episodes[key];
    if (!Object.keys(m.ov.episodes).length) delete m.ov.episodes;
  }
  delete m.epLocal[key];
  m.deletedEps = m.deletedEps || {};
  m.deletedEps[key] = true;
  scMetaRender();
  showToast('已删除 S' + scMetaPad(no) + 'E' + scMetaPad(ep)
    + '，点「保存」后生效', 'warning');
}

/* 手动添加一季（TMDB 缺季时用）：自动取下一个空季号，也可手填 0 表示特别篇 */
function scMetaAddSeason() {
  var m = SC.meta;
  if (!m) return;
  var noEl = document.querySelector('.scMetaAddSeasonNo');
  var titleEl = document.querySelector('.scMetaAddSeasonTitle');
  var raw = noEl ? String(noEl.value || '').trim() : '';
  var no = NaN;
  if (!raw) {
    var max = -1;
    document.querySelectorAll('.sc-meta-season[data-season]').forEach(function (el) {
      var n = parseInt(el.getAttribute('data-season'), 10);
      if (!isNaN(n) && n > max) max = n;
    });
    no = max + 1;
  } else {
    var mt = /^(?:[Ss])?(\d{1,3})$/.exec(raw);
    if (mt) no = parseInt(mt[1], 10);
  }
  if (isNaN(no) || no < 0) {
    showToast('请输入正确的季号，如 5、S05 或 0（特别篇）', 'warning');
    if (noEl) noEl.focus();
    return;
  }
  var exists = !!document.querySelector('.sc-meta-season[data-season="' + no + '"]');
  var titleVal = titleEl ? String(titleEl.value || '').trim() : '';
  // 先收集当前表单，重新渲染时不丢已填内容
  var data = scMetaCollect();
  m.ov = data.ov;
  m.nfo = Object.assign({}, m.nfo || {}, data.main);
  m.nfoSeasons = Object.assign({}, m.nfoSeasons || {}, data.seasonFields);
  m.nfoEpisodes = Object.assign({}, m.nfoEpisodes || {}, data.episodeFields);
  // 季号已被占用时按插入处理：原第 no 季起（含其下所有集）整体后移 +1
  if (exists) {
    scMetaShiftSeasonKeys(no, 1);
    scMetaShiftCacheSeasons(no, 1);
  }
  m.extraSeasons = m.extraSeasons || {};
  m.extraSeasons[String(no)] = {title: titleVal};
  m.nfoSeasons = m.nfoSeasons || {};
  m.nfoSeasons[String(no)] = {title: titleVal, plot: ''};
  m.deletedSeasons = m.deletedSeasons || {};
  delete m.deletedSeasons[String(no)];
  m.loadedSeasons = m.loadedSeasons || {};
  m.loadedSeasons[String(no)] = true;
  m.emptySeasons = m.emptySeasons || {};
  // 插入的新季默认不带 TMDB 的集，需要用户自己补
  if (exists) m.emptySeasons[String(no)] = true;
  scMetaRender();
  var sdet = document.querySelector('.sc-meta-season[data-season="' + no + '"]');
  if (sdet) sdet.open = true;
  showToast(exists
    ? ('已在第 ' + no + ' 季插入新季，原第 ' + no + ' 季起顺延 +1，填写后点保存')
    : ('已添加第 ' + no + ' 季，填写后点保存'), 'success');
}

/* 从元信息中删除整季：等于标记整季不再刮削，保存时后端清表记录并记住该季 */
function scMetaDeleteSeason(no) {
  var m = SC.meta;
  if (!m) return;
  no = parseInt(no, 10);
  if (isNaN(no) || no < 0) return;
  var count = document.querySelectorAll('.sc-meta-ep[data-season="' + no + '"]').length;
  // 先清掉「插入季」留下的空季标记，再收集表单，避免保存时又写回去
  m.emptySeasons = m.emptySeasons || {};
  delete m.emptySeasons[String(no)];
  // 先收集当前表单，重新渲染时不丢已填内容
  var data = scMetaCollect();
  m.ov = data.ov;
  m.nfo = Object.assign({}, m.nfo || {}, data.main);
  m.nfoSeasons = Object.assign({}, m.nfoSeasons || {}, data.seasonFields);
  m.nfoEpisodes = Object.assign({}, m.nfoEpisodes || {}, data.episodeFields);
  var prefix = no + ':';
  function stripPrefix(mp) {
    Object.keys(mp || {}).forEach(function (k) {
      if (String(k).indexOf(prefix) === 0) delete mp[k];
    });
  }
  stripPrefix(m.nfoEpisodes);
  stripPrefix(m.extraEps);
  stripPrefix(m.epLocal);
  stripPrefix(m.ov.episodes);
  if (m.ov.episodes && !Object.keys(m.ov.episodes).length) delete m.ov.episodes;
  if (m.ov.seasons) {
    delete m.ov.seasons[String(no)];
    if (!Object.keys(m.ov.seasons).length) delete m.ov.seasons;
  }
  delete m.nfoSeasons[String(no)];
  delete (m.seasonLocal || {})[no];
  delete (m.extraSeasons || {})[String(no)];
  delete (m.loadedSeasons || {})[String(no)];
  m.deletedSeasons = m.deletedSeasons || {};
  m.deletedSeasons[String(no)] = true;
  scMetaRender();
  showToast('已删除第 ' + no + ' 季' + (count ? '（' + count + ' 集）' : '')
    + '，点「保存」后生效', 'warning');
}

function scMetaRender() {
  var m = SC.meta;
  if (!m) return;
  var body = $('scMetaBody');
  var top = (!m._fresh && body) ? body.scrollTop : 0;
  // 记住季/集展开状态，重绘后恢复，避免添加集后季被收起
  var seasonOpen = {}, epOpen = {};
  if (body) {
    body.querySelectorAll('.sc-meta-season[data-season]').forEach(function (el) {
      seasonOpen[String(el.getAttribute('data-season'))] = !!el.open;
    });
    body.querySelectorAll('.sc-meta-ep[data-season][data-ep]').forEach(function (el) {
      epOpen[String(el.getAttribute('data-season')) + ':'
        + String(el.getAttribute('data-ep'))] = !!el.open;
    });
  }
  m._fresh = false;
  $('scMetaSub').textContent = (m.item.name || '') + ' · ' + (m.result.year || '');
  body.innerHTML = scMetaMainHtml() + scMetaTvHtml();
  body.querySelectorAll('.sc-meta-season[data-season]').forEach(function (el) {
    var k = String(el.getAttribute('data-season'));
    if (k in seasonOpen) el.open = seasonOpen[k];
  });
  body.querySelectorAll('.sc-meta-ep[data-season][data-ep]').forEach(function (el) {
    var k = String(el.getAttribute('data-season')) + ':'
      + String(el.getAttribute('data-ep'));
    if (k in epOpen) el.open = epOpen[k];
  });
  body.scrollTop = top;
  // 展开 details/图片加载可能让同步设置的 scrollTop 失效，下一帧再恢复一次
  if (top) {
    setTimeout(function () {
      if (document.body.contains(body)) body.scrollTop = top;
    }, 0);
  }
  scMetaBind();
}

function scMetaCollect() {
  var m = SC.meta, it = m.item;
  var modeEl = document.querySelector('input[name="scMPosterMode"]:checked');
  var mode = modeEl ? modeEl.value : 'tmdb';
  var main = {
    title: scMetaVal('scMTitle'),
    original_title: scMetaVal('scMOrig'),
    year: scMetaVal('scMYear'),
    rating: scMetaNum('scMRating'),
    runtime: scMetaNum('scMRuntime'),
    genres: scMetaSplit(scMetaVal('scMGenres')),
    actors: scMetaActorsFromDom(),
    directors: scMetaSplit(scMetaVal('scMDirectors')),
    writers: scMetaSplit(scMetaVal('scMWriters')),
    certification: scMetaVal('scMCert'),
    tags: scMetaSplit(scMetaVal('scMTags')),
    collection: scMetaVal('scMCollection'),
    trailer: scMetaVal('scMTrailer'),
    plot: scMetaVal('scMPlot')
  };
  var ov = {
    title: main.title,
    original_title: main.original_title,
    year: main.year,
    rating: main.rating,
    runtime: main.runtime,
    genres: main.genres,
    actors: main.actors,
    directors: main.directors,
    writers: main.writers,
    certification: main.certification,
    tags: main.tags,
    collection: main.collection,
    trailer: main.trailer,
    plot: main.plot,
    poster_mode: mode,
    poster_url: mode === 'url' ? scNormImgUrl(scMetaVal('scMPosterUrl')) : '',
    poster_local: mode === 'local' ? (m.posterLocal || '') : ''
  };
  var seasonFields = {}, episodeFields = {};
  if (it.kind === 'tv') {
    var seasons = {}, episodes = {};
    document.querySelectorAll('.scMetaSeasonTitle').forEach(function (el) {
      var no = el.getAttribute('data-season');
      var loaded = !!m.loadedSeasons[no];
      var plot = document.querySelector('.scMetaSeasonPlot[data-season="' + no + '"]');
      var s = seasons[no] || {};
      if (loaded) {
        s.title = el.value;
        s.plot = plot ? plot.value : '';
        seasonFields[no] = {title: s.title, plot: s.plot};
      }
      var modeEl = document.querySelector('input[name="scMSeasonMode_' + no + '"]:checked');
      var smode = modeEl ? modeEl.value : 'tmdb';
      var urlEl = document.querySelector('.scMetaSeasonUrl[data-season="' + no + '"]');
      s.poster_mode = smode;
      s.poster_url = smode === 'url' && urlEl ? scNormImgUrl(urlEl.value) : '';
      s.poster_local = smode === 'local' ? (m.seasonLocal[no] || '') : '';
      if (s.title || s.plot || s.poster_url || s.poster_local) seasons[no] = s;
    });
    document.querySelectorAll('.scMetaEpTitle').forEach(function (el) {
      var no = el.getAttribute('data-season');
      var ep = el.getAttribute('data-ep');
      var key = no + ':' + ep;
      var loaded = !!m.loadedEpisodes[key];
      var e = episodes[key] || {};
      if (loaded) {
        var aired = document.querySelector('.scMetaEpAired[data-season="' + no + '"][data-ep="' + ep + '"]');
        var rating = document.querySelector('.scMetaEpRating[data-season="' + no + '"][data-ep="' + ep + '"]');
        var plot = document.querySelector('.scMetaEpPlot[data-season="' + no + '"][data-ep="' + ep + '"]');
        e.title = el.value;
        e.aired = aired ? aired.value : '';
        e.rating = rating ? (parseFloat(rating.value) || 0) : 0;
        e.plot = plot ? plot.value : '';
        episodeFields[key] = {title: e.title, aired: e.aired,
                              rating: e.rating, plot: e.plot};
      }
      var modeEl = document.querySelector('input[name="scMEpMode_' + no + '_' + ep + '"]:checked');
      var emode = modeEl ? modeEl.value : 'tmdb';
      var urlEl = document.querySelector('.scMetaEpUrl[data-season="' + no + '"][data-ep="' + ep + '"]');
      e.still_mode = emode;
      e.still_url = emode === 'url' && urlEl ? scNormImgUrl(urlEl.value) : '';
      e.still_local = emode === 'local' ? (m.epLocal[key] || '') : '';
      var known = !!(m.nfoEpisodes || {})[key];
      // 本地新增/TMDB 没有的集，即使字段为空也要写进 override，
      // 否则保存后批量匹配的分集列表和季汇总看不到这一集
      if (loaded && (!known || e.title || e.aired || e.plot || e.rating
          || e.still_url || e.still_local)) {
        episodes[key] = e;
      }
    });
    if (Object.keys(seasons).length) ov.seasons = seasons;
    if (Object.keys(episodes).length) ov.episodes = episodes;
    var deletedList = Object.keys(m.deletedEps || {});
    if (deletedList.length) ov.deleted_episodes = deletedList;
    else delete ov.deleted_episodes;
    var extraSeasonList = Object.keys(m.extraSeasons || {})
      .map(function (x) { return parseInt(x, 10); })
      .filter(function (n) { return !isNaN(n) && n >= 0; })
      .sort(function (a, b) { return a - b; });
    if (extraSeasonList.length) ov.extra_seasons = extraSeasonList;
    else delete ov.extra_seasons;
    var deletedSeasonList = Object.keys(m.deletedSeasons || {})
      .map(function (x) { return parseInt(x, 10); })
      .filter(function (n) { return !isNaN(n) && n >= 0; })
      .sort(function (a, b) { return a - b; });
    if (deletedSeasonList.length) ov.deleted_seasons = deletedSeasonList;
    else delete ov.deleted_seasons;
    var emptySeasonList = Object.keys(m.emptySeasons || {})
      .map(function (x) { return parseInt(x, 10); })
      .filter(function (n) { return !isNaN(n) && n >= 0; })
      .sort(function (a, b) { return a - b; });
    if (emptySeasonList.length) ov.empty_seasons = emptySeasonList;
    else delete ov.empty_seasons;
  }
  return {ov: ov, main: main, seasonFields: seasonFields,
          episodeFields: episodeFields,
          deletedEpisodes: Object.keys(m.deletedEps || {}),
          deletedSeasons: Object.keys(m.deletedSeasons || {})
            .map(function (x) { return parseInt(x, 10); })
            .filter(function (n) { return !isNaN(n) && n >= 0; })};
}

function scMetaSave() {
  var m = SC.meta;
  if (!m || m.saving) return;
  if (m.loading) {
    showToast('匹配元信息还在加载，请稍候再保存', 'warning');
    return;
  }
  var it = m.item;
  var data = scMetaCollect();
  var body = scMetaBase(m);
  body.preview = false;
  body.fields = data.main;
  body.season_fields = data.seasonFields;
  body.episode_fields = data.episodeFields;
  body.deleted_episodes = data.deletedEpisodes;
  body.deleted_seasons = data.deletedSeasons;
  body.override = data.ov;
  var btn = $('scMetaSave');
  m.saving = true;
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  scApi('/meta/detail', body, 'PUT').then(function (res) {
    m.saving = false;
    if (btn) { btn.disabled = false; btn.textContent = '保存'; }
    var savedOv = res.override || data.ov;
    var rid = scMetaResultId(m.result);
    it._metaOverride = savedOv;
    it.meta_override = savedOv;
    if (rid) scMetaRememberOverride(it, rid, savedOv);
    // 在未采用的结果上点保存：作品直接切换到这条结果，其余结果各自的内容不受影响
    if (rid && !scMetaIsAdopted(it, m.result)) {
      scBindCandidate(it, m.result);
      it._metaOverride = savedOv;
      it.meta_override = savedOv;
      scMetaRememberOverride(it, rid, savedOv);
      if (typeof scUpdateScanInfo === 'function') scUpdateScanInfo();
    }
    // 没有 TMDB 结果时保存的就是手动元信息：标记为「手动」，可进入第 4/5 步
    if (!m.external && !Number(it.tmdb_id || 0) && !Number(m.result.id || 0)) {
      it._manual = true;
    }
    scDraftSchedule();
    if (m.external && typeof m.external.onSaved === 'function') {
      try { m.external.onSaved(res); } catch (e) {}
    }
    $('scMetaModal').classList.remove('active');
    SC.meta = null;
    SC.metaExternal = null;
    if (m.external) return;
    if (m.batch) {
      scBatchRender();
    } else {
      scPaneRenderOnly();
      refreshLeftRow(SC.selIdx);
    }
    showToast('刮削信息已保存', 'success');
  }).catch(function (e) {
    m.saving = false;
    if (btn) { btn.disabled = false; btn.textContent = '保存'; }
    showToast('保存失败：' + e.message, 'danger');
  });
}

function scMetaReset() {
  var m = SC.meta;
  if (!m) return;
  var body = scMetaBase(m);
  body.preview = false;
  // 恢复 TMDB 原始信息：不要把当前弹窗里的编辑随请求带回去（会被当成草稿回填）
  body.override = null;
  var rid = scMetaResultId(m.result);
  // 预览中的其它搜索结果：只丢掉这一条自己的编辑，重新按 TMDB 原始内容打开
  if (rid && !scMetaIsAdopted(m.item, m.result)) {
    if (m.item._metaOverrides) delete m.item._metaOverrides[String(rid)];
    $('scMetaModal').classList.remove('active');
    SC.meta = null;
    SC.metaExternal = null;
    scDraftSchedule();
    scMetaOpen();
    showToast('已恢复 TMDB 原始信息', 'success');
    return;
  }
  m.item._metaOverride = null;
  m.item.meta_override = null;
  if (rid) {
    scMetaRememberOverride(m.item, rid, {});
    if (m.item._metaOverrides) delete m.item._metaOverrides[String(rid)];
  }
  if (!Number(m.item.tmdb_id || 0) && !Number(m.result.id || 0)) {
    m.item._manual = false;
  }
  scApi('/meta/reset', body).then(function (res) {
    if (SC.meta !== m) return;
    m.nfo = res.fields || {};
    m.nfoSeasons = res.seasons || {};
    m.nfoEpisodes = res.episodes || {};
    m.ov = res.override || {};
    m.deletedEps = {};
    (m.ov.deleted_episodes || []).forEach(function (k) {
      m.deletedEps[String(k)] = true;
    });
    // 恢复 TMDB 原始信息：手动添加/删除的季一并还原
    m.extraSeasons = {};
    m.deletedSeasons = {};
    m.emptySeasons = {};
    m.cacheSeasons = null;
    m.posterUrl = res.poster || m.posterUrl || '';
    m.posterLocal = '';
    m.seasonLocal = {};
    m.epLocal = {};
    m.seasonPoster = {};
    m.epStills = {};
    Object.keys(m.nfoSeasons).forEach(function (k) {
      m.loadedSeasons[k] = true;
      if (m.nfoSeasons[k] && m.nfoSeasons[k].poster) m.seasonPoster[k] = m.nfoSeasons[k].poster;
    });
    Object.keys(m.nfoEpisodes).forEach(function (k) {
      m.loadedEpisodes[k] = true;
      if (m.nfoEpisodes[k] && m.nfoEpisodes[k].still) m.epStills[k] = m.nfoEpisodes[k].still;
    });
    if (m.external && typeof m.external.onLoaded === 'function') {
      try { m.external.onLoaded(res); } catch (e) {}
    }
    scMetaRender();
    scDraftSchedule();
    showToast('已恢复 TMDB 原始信息', 'success');
  }).catch(function (e) {
    showToast('恢复失败：' + e.message, 'danger');
  });
}

document.addEventListener('click', function (ev) {
  if (ev.target && ev.target.id === 'scMetaSave' && SC.meta) scMetaSave();
  if (ev.target && ev.target.id === 'scMetaReset' && SC.meta) scMetaReset();
});

function scShortPath(path) {
  var s = String(path || '');
  if (s.length <= 64) return s;
  return s.slice(0, 30) + '…' + s.slice(-30);
}

function scLeftRowHtml(i, inGroup) {
  var it = SC.draft.items[i];
  var ok = scIsReady(it);
  var skipped = !!it._skip;
  var isMovie = (SC.draft.category === 'movie') || it.kind === 'movie';
  var expanded = !isMovie && i === SC.expandedItem;
  var fullPath = String(it.path || '');
  return '<div class="sc-tr' + (i === SC.selIdx ? ' active' : '')
    + (inGroup ? ' in-group' : '')
    + (skipped ? ' skipped' : (ok ? ' matched' : ' unmatched')) + '" data-i="' + i + '">'
    + '<span class="exp"' + (isMovie ? '' : ' data-exp="' + i + '"') + '>'
    + (isMovie ? '' : (expanded ? '▾' : '▸')) + '</span>'
    + '<span class="nm" title="' + scEsc(fullPath || it.name) + '">'
    + '<span class="nm-line">'
    + '<span class="nm-name">' + scEsc(it.name) + '</span>'
    + (it.variant ? '<span class="sc-var" title="' + scEsc(it.variant) + '">' + scEsc(it.variant) + '</span>' : '')
    + '</span>'
    + (fullPath ? '<span class="sc-path" title="' + scEsc(fullPath) + '">' + scEsc(scShortPath(fullPath)) + '</span>' : '')
    + '</span>'
    + '<span>' + (it.year || '—') + '</span>'
    + '<span>' + (it.kind === 'tv'
      ? ('S' + (it.season_count || 0) + ' · E' + (it.episode_count || 0)) : '电影') + '</span>'
    + '<span class="st ' + (skipped ? 'skip' : (ok ? 'ok' : 'wait')) + '">'
    + (skipped ? '已跳过' : (ok ? (it.tmdb_id ? '已匹配' : '手动') : '待匹配')) + '</span>'
    + '</div>'
    + (!isMovie && expanded
      ? (it._seasonSplit && (it.seasons || []).length > 1
        ? scSeasonItemsHtml(i) : scTreeHtml(it))
      : '');
}

function scTreeHtml(it) {
  var root = it.path || '';
  var files = [];
  (it.seasons || []).forEach(function (s) {
    (s.episodes || []).forEach(function (e) {
      var rel = e.path || e.name || '';
      if (root && rel.indexOf(root) === 0) {
        rel = rel.slice(root.length).replace(/^[\\/]+/, '');
      }
      if (rel) files.push(rel);
    });
  });
  if (!files.length && it.kind === 'movie' && root) {
    files.push(root.split('/').pop());
  }
  if (!files.length) return '<div class="sc-sub"><div class="sc-tree-empty">没有文件信息</div></div>';
  var counts = {};
  (it.seasons || []).forEach(function (s) {
    var eps = s.episodes || [];
    if (!eps.length) return;
    var p = eps[0].path || '';
    if (!p) return;
    var dir = p.slice(0, Math.max(p.lastIndexOf('/'), p.lastIndexOf('\\')));
    if (dir) counts[dir] = eps.length;
  });
  it._seasonCounts = counts;
  var tree = {dirs: {}, files: []};
  files.forEach(function (rel) {
    var parts = String(rel).split('/');
    var node = tree;
    for (var k = 0; k < parts.length - 1; k++) {
      if (!node.dirs[parts[k]]) node.dirs[parts[k]] = {dirs: {}, files: []};
      node = node.dirs[parts[k]];
    }
    if (parts.length) node.files.push(parts[parts.length - 1]);
  });
  return '<div class="sc-tree">' + scTreeRender(it, tree, 0, '') + '</div>';
}

function scTreeRender(it, node, depth, prefix) {
  var out = '';
  var collapsedMap = it._treeCollapsed || {};
  Object.keys(node.dirs).sort(function (a, b) {
    return a.localeCompare(b, 'zh-CN', {numeric: true});
  }).forEach(function (name) {
    var path = prefix ? (prefix + '/' + name) : name;
    var collapsed = !!collapsedMap[path];
    var abs = it.path ? (it.path + '/' + path) : path;
    var cnt = (it._seasonCounts || {})[abs];
    out += '<div class="sc-tree-dir" data-tree="' + scEsc(path) + '" style="padding-left:'
      + (depth * 14) + 'px"><span class="ico">' + (collapsed ? '▸' : '▾') + '</span>'
      + '<span class="nm">' + scEsc(name) + '</span>'
      + (cnt ? '<span class="sc-tree-cnt">' + cnt + ' 集</span>' : '')
      + '</div>';
    if (!collapsed) {
      out += scTreeRender(it, node.dirs[name], depth + 1, path);
    }
  });
  node.files.forEach(function (name) {
    out += '<div class="sc-tree-file" style="padding-left:' + (depth * 14 + 14) + 'px" title="'
      + scEsc(name) + '">' + scEsc(name) + '</div>';
  });
  return out;
}

/* TMDB 选中条目的季汇总：共 N 季 · 合计 M 集，下面逐季列出集数 */
/* TMDB 季集 + 已保存的编辑/新增集，编辑后汇总和分集列表实时更新 */
function scMergedEpSeasons(it, sel) {
  var key = (sel && typeof sel === 'object') ? scEpKey(sel.id, sel.group_id) : String(sel);
  var base = (it._epsCache || {})[key] || [];
  // 会话内编辑用 _metaOverride，刷新后从草稿/服务端带回的是 meta_override，
  // 两者都要认，否则编辑保存后刷新页面分集信息会丢季/集。
  // 未采用的其它搜索结果只用自己的编辑（或 TMDB 原始数据），不能套用作品的。
  var adopted = !(sel && typeof sel === 'object') || scSameSource(it, sel);
  var ov = adopted
    ? (scItemOverride(it) || {})
    : (scMetaResultOverride(it, sel && sel.id) || {});
  var ovEps = ov.episodes || {};
  var ovSeasons = ov.seasons || {};
  // 用户删除过的集（deleteEpisode 会记在 override.deleted_episodes），
  // 汇总和分集列表都不再显示，避免 TMDB 多出的集又冒出来
  var deleted = {};
  (ov.deleted_episodes || []).forEach(function (k) { deleted[String(k)] = true; });
  // 整季删除：汇总和分集列表都不再显示这一季
  var delSeasons = {};
  (ov.deleted_seasons || []).forEach(function (k) {
    var n = parseInt(k, 10);
    if (!isNaN(n)) delSeasons[String(n)] = true;
  });
  var map = {};
  base.forEach(function (s) {
    var no = parseInt(s.season, 10) || 0;
    if (delSeasons[String(no)]) return;
    var eps = {};
    (s.episodes || []).forEach(function (e) {
      var n = parseInt(e.episode, 10) || 0;
      if (!n || deleted[no + ':' + n]) return;
      eps[n] = {episode: n, title: e.title || '', aired: e.aired || '', plot: e.plot || ''};
    });
    map[no] = {season: no, name: s.name || '', episodes: eps};
  });
  Object.keys(ovEps).forEach(function (key) {
    if (deleted[String(key)]) return;
    var parts = String(key).split(':');
    var no = parseInt(parts[0], 10) || 0;
    if (delSeasons[String(no)]) return;
    var ep = parseInt(parts[1], 10) || 0;
    // 第 0 季（特别篇）也是合法季号，只校验集号
    if (ep <= 0) return;
    if (!map[no]) map[no] = {season: no, name: '', episodes: {}};
    var cur = map[no].episodes[ep] || {episode: ep, title: '', aired: '', plot: ''};
    var e = ovEps[key] || {};
    if (e.title !== undefined && e.title !== null) cur.title = e.title;
    if (e.aired !== undefined && e.aired !== null) cur.aired = e.aired;
    if (e.plot !== undefined && e.plot !== null) cur.plot = e.plot;
    map[no].episodes[ep] = cur;
  });
  Object.keys(ovSeasons).forEach(function (key) {
    var no = parseInt(key, 10) || 0;
    if (!map[no]) return;
    var s = ovSeasons[key] || {};
    if (s.title !== undefined && s.title !== null) map[no].name = s.title;
  });
  // 只有「用户编辑过」的季才以编辑结果为准：被编辑的季（override.episodes
  // 里有该季的集）按本地实际集数收窄，避免 TMDB 把多季合并成一季（第 1 季
  // 显示 85 集）；没编辑过的季照常显示 TMDB 数据（如特别篇 90 集不隐藏）。
  var localEps = {};
  (it.seasons || []).forEach(function (s) {
    var no = parseInt(s.season, 10) || 0;
    localEps[no] = localEps[no] || {};
    (s.episodes || []).forEach(function (e) {
      var n = parseInt(e.episode, 10) || 0;
      if (n > 0) localEps[no][n] = true;
    });
  });
  Object.keys(map).forEach(function (k) {
    var no = parseInt(k, 10) || 0;
    var mine = Object.keys(localEps[no] || {}).map(function (x) { return parseInt(x, 10); });
    if (!mine.length) return;
    var edited = false;
    Object.keys(ovEps).forEach(function (key) {
      if (String(key).split(':')[0] === String(no)) edited = true;
    });
    if (!edited) return;
    var have = Object.keys(map[no].episodes).map(function (x) { return parseInt(x, 10); });
    var covered = mine.every(function (n) { return have.indexOf(n) >= 0; });
    if (!covered || have.length <= mine.length) return;
    var keep = {};
    mine.forEach(function (n) { keep[n] = true; });
    Object.keys(map[no].episodes).forEach(function (ek) {
      var n = parseInt(ek, 10) || 0;
      if (!keep[n] && !ovEps[no + ':' + n]) delete map[no].episodes[ek];
    });
  });
  return Object.keys(map).map(function (k) {
    var s = map[k];
    var eps = Object.keys(s.episodes).map(function (n) { return s.episodes[n]; })
      .sort(function (a, b) { return a.episode - b.episode; });
    return {season: s.season, name: s.name, episodes: eps};
  }).sort(function (a, b) { return a.season - b.season; });
}

function scTmdbSeasonSummaryHtml(it, sel) {
  if (!it || it.kind !== 'tv' || !sel || !sel.id) return '';
  var dig = scIsDigital(sel);
  var seasons = scMergedEpSeasons(it, sel);
  if (!seasons.length) {
    if (it._epsLoading && it._epsLoadingId === scEpKey(sel.id, sel.group_id)) {
      return '<div class="sc-season-sum"><b>TMDB 季信息</b><span>加载中…</span></div>';
    }
    return '';
  }
  var items = [];
  var total = 0;
  seasons.forEach(function (s) {
    var no = parseInt(s.season, 10) || 0;
    var n = (s.episodes || []).length;
    total += n;
    var defaultName = no === 0 ? '特别篇' : ('第 ' + no + ' 季');
    var label = defaultName;
    var name = String(s.name || '').trim();
    if (name && name !== defaultName && name !== ('第 ' + no + ' 季')
        && !/^season\s*\d+$/i.test(name)) {
      label += ' ' + name;
    }
    items.push({label: label, n: n});
  });
  var lis = items.map(function (x) {
    return '<li><span class="nm" title="' + scEsc(x.label) + '">' + scEsc(x.label) + '</span>'
      + '<span class="n">' + x.n + ' 集</span></li>';
  }).join('');
  // 每列 8 项：1~2 列时按容器等分（不滚动），3 列起固定列宽后横向滚动
  var colCount = Math.ceil(items.length / 8) || 1;
  var colAttr = colCount <= 1 ? '1' : (colCount === 2 ? '2' : 'many');
  var head = dig
    ? ('数字版 · ' + scEsc(scDigitalLabel(sel)) + ' · 共 ' + seasons.length
       + ' 季 · 合计 ' + total + ' 集')
    : ('共 ' + seasons.length + ' 季 · 合计 ' + total + ' 集');
  return '<div class="sc-season-sum"><b>TMDB：' + head
    + '</b><ul class="sc-season-list" data-cols="' + colAttr + '">' + lis + '</ul></div>';
}

function scEpisodesHtml(it, sel) {
  sel = sel || it._selResult;
  if (it.kind !== 'tv' || !sel || !sel.id) return '';
  if (it._epsLoading && it._epsLoadingId === scEpKey(sel.id, sel.group_id)) {
    return '<div class="sc-ep-block"><div class="sc-empty" style="padding:12px 0">加载分集信息…</div></div>';
  }
  var dig = scIsDigital(sel);
  var seasons = scMergedEpSeasons(it, sel);
  if (!seasons.length) return '';
  var out = '<div class="sc-ep-block"><div class="sc-ep-title">'
    + (dig ? ('数字版分集（' + scEsc(scDigitalLabel(sel)) + '）') : '分集刮削信息')
    + '</div>';
  seasons.forEach(function (s) {
    var eps = s.episodes || [];
    if (!eps.length) return;
    var collapsed = !!(it._epCollapsed && it._epCollapsed[s.season]);
    var sname = String(s.name || '').trim();
    var defaultName = '第 ' + (s.season || 0) + ' 季';
    var extraName = (sname && sname !== defaultName && !/^season\s*\d+$/i.test(sname))
      ? (' · ' + scEsc(sname)) : '';
    out += '<div class="sc-ep-season" data-season="' + (s.season || 0) + '">'
      + '<span class="ttl">第 ' + (s.season || 0) + ' 季'
      + extraName
      + ' · ' + eps.length + ' 集</span>'
      + '<span class="arrow">' + (collapsed ? '▸' : '▾') + '</span></div>';
    if (collapsed) return;
    eps.forEach(function (e) {
      out += '<div class="sc-ep-row">'
        + '<div class="sc-ep-head">'
        + '<span class="no">E' + String(e.episode || 0).padStart(2, '0') + '</span>'
        + '<span class="ttl" title="' + scEsc(e.title || '') + '">' + scEsc(e.title || '未命名') + '</span>'
        + '<span class="date">' + (e.aired || '') + '</span></div>'
        + (e.plot ? '<div class="sc-ep-plot" title="' + scEsc(e.plot) + '">' + scEsc(e.plot) + '</div>' : '')
        + '</div>';
    });
  });
  return out + '</div>';
}

/* 分季搜索结果的季/集列表：与主季的「分集刮削信息」同样式，供审阅 */
function scSeasonEpsHtml(seasons, collapsed, currentSeason, loading) {
  if (loading) {
    return '<div class="sc-ep-block"><div class="sc-empty" style="padding:12px 0">加载分集信息…</div></div>';
  }
  seasons = seasons || [];
  if (!seasons.length) return '';
  collapsed = collapsed || {};
  var out = '<div class="sc-ep-block"><div class="sc-ep-title">分集刮削信息</div>';
  seasons.forEach(function (s) {
    var eps = s.episodes || [];
    if (!eps.length) return;
    var on = !!collapsed[String(s.season)];
    var sname = String(s.name || '').trim();
    var defaultName = '第 ' + (s.season || 0) + ' 季';
    var extraName = (sname && sname !== defaultName) ? (' · ' + scEsc(sname)) : '';
    var cur = (currentSeason && Number(s.season) === Number(currentSeason))
      ? '<span class="sc-ep-cur">当前选用</span>' : '';
    out += '<div class="sc-ep-season" data-sseason="' + (s.season || 0) + '">'
      + '<span class="ttl">第 ' + (s.season || 0) + ' 季'
      + extraName + ' · ' + eps.length + ' 集' + cur + '</span>'
      + '<span class="arrow">' + (on ? '▸' : '▾') + '</span></div>';
    if (on) return;
    eps.forEach(function (e) {
      out += '<div class="sc-ep-row">'
        + '<div class="sc-ep-head">'
        + '<span class="no">E' + String(e.episode || 0).padStart(2, '0') + '</span>'
        + '<span class="ttl" title="' + scEsc(e.title || '') + '">' + scEsc(e.title || '未命名') + '</span>'
        + '<span class="date">' + (e.aired || '') + '</span></div>'
        + (e.plot ? '<div class="sc-ep-plot" title="' + scEsc(e.plot) + '">' + scEsc(e.plot) + '</div>' : '')
        + '</div>';
    });
  });
  return out + '</div>';
}

function bindSeasonEpsToggle(container, st, rerender) {
  if (!container) return;
  container.querySelectorAll('.sc-ep-season[data-sseason]').forEach(function (el) {
    el.onclick = function (ev) {
      ev.stopPropagation();
      var key = el.getAttribute('data-sseason');
      st.epCollapsed = st.epCollapsed || {};
      st.epCollapsed[key] = !st.epCollapsed[key];
      rerender();
    };
  });
}

/* 拉取分集信息：失败/超时一律抛错，调用方不得把失败结果写入缓存，
   避免 TMDB 波动时把空季/空集缓存下来，恢复后仍读坏数据 */
function scFetchEpisodes(tmdbId, timeoutMs, groupId) {
  var body = {tmdb_id: tmdbId};
  if (groupId) body.group_id = String(groupId);
  var opt = {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body)
  };
  var ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
  if (ctrl) opt.signal = ctrl.signal;
  var timer = setTimeout(function () {
    if (ctrl) { try { ctrl.abort(); } catch (e) {} }
  }, timeoutMs || 20000);
  return fetch(SC_API + '/tmdb/episodes', opt).then(function (r) {
    return r.json().catch(function () { return {}; }).then(function (d) {
      if (!r.ok) {
        var msg = (d && d.detail && (d.detail.message || d.detail)) || ('HTTP ' + r.status);
        throw new Error(msg);
      }
      return d;
    });
  }).then(function (d) {
    clearTimeout(timer);
    return d;
  }, function (e) {
    clearTimeout(timer);
    if (e && e.name === 'AbortError') throw new Error('请求超时，请重试');
    throw e;
  });
}

function scLoadEpisodes(it, tmdbId, groupId) {
  if (!it || it.kind !== 'tv' || !tmdbId) return;
  it._epsCache = it._epsCache || {};
  it._epsMeta = it._epsMeta || {};
  var key = scEpKey(tmdbId, groupId);
  var cached = it._epsCache[key];
  if (cached && cached.length) return;
  // 空数组是以前失败留下的坏缓存，删掉重新拉
  if (cached) delete it._epsCache[key];
  if (it._epsLoading && it._epsLoadingId === key
      && it._epsStartedAt && (Date.now() - it._epsStartedAt) < 25000) {
    return;
  }
  var seq = (it._epsSeq || 0) + 1;
  it._epsSeq = seq;
  it._epsLoadingId = key;
  it._epsLoading = true;
  it._epsStartedAt = Date.now();
  scPaneRenderOnly();
  if (SC.batch) scBatchRender();
  scFetchEpisodes(tmdbId, 20000, groupId).then(function (d) {
    if (it._epsSeq !== seq) return;
    it._epsCache[key] = d.seasons || [];
    it._epsMeta[key] = {
      order: d.order || '',
      group_id: d.group_id || '',
      group_name: d.group_name || ''
    };
    it._epsLoading = false;
    it._epsLoadingId = null;
    it._epsStartedAt = 0;
    // 已经采用的作品：数据刚到也先落库，避免第 4 步再联网
    if ((parseInt(it.tmdb_id || 0, 10) || 0) === (parseInt(tmdbId, 10) || 0)
        && String(it._orderGroup || '') === String(groupId || '')) {
      scStoreEpisodes(it, tmdbId, groupId);
    }
    scPaneRenderOnly();
    if (SC.batch) scBatchRender();
    if (SC.meta && SC.meta.item === it) scMetaRender();
  }).catch(function (e) {
    if (it._epsSeq !== seq) return;
    // 失败不写缓存：下次进入或重新搜索会重新拉取
    it._epsLoading = false;
    it._epsLoadingId = null;
    it._epsStartedAt = 0;
    scPaneRenderOnly();
    if (SC.batch) scBatchRender();
    if (SC.meta && SC.meta.item === it) scMetaRender();
    showToast('加载分集信息失败：' + e.message, 'danger');
  });
}

function bindLeftList() {
  var table = document.querySelector('.sc-table');
  if (!table) return;
  table.querySelectorAll('.sc-grp-head').forEach(function (h) {
    h.onclick = function () { toggleGroup(h.getAttribute('data-group')); };
    h.oncontextmenu = function (ev) {
      var g = h.getAttribute('data-group');
      scLeftContextMenu(ev, scGroupFirstIndex(g), g);
    };
  });
  table.querySelectorAll('.sc-tr[data-i]').forEach(function (row) {
    row.onclick = function () {
      selectScrapeItem(parseInt(row.getAttribute('data-i'), 10));
    };
    row.ondblclick = function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      selectScrapeItem(parseInt(row.getAttribute('data-i'), 10));
    };
    row.oncontextmenu = function (ev) {
      var i = parseInt(row.getAttribute('data-i'), 10);
      scLeftContextMenu(ev, isNaN(i) ? -1 : i);
    };
  });
  table.querySelectorAll('.exp[data-exp]').forEach(function (e) {
    e.onclick = function (ev) {
      ev.stopPropagation();
      toggleItemExpand(parseInt(e.getAttribute('data-exp'), 10));
    };
  });
  function toggleTreeDir(d) {
    var it = SC.draft.items[SC.expandedItem];
    if (!it) return;
    it._treeCollapsed = it._treeCollapsed || {};
    var key = d.getAttribute('data-tree');
    it._treeCollapsed[key] = !it._treeCollapsed[key];
    renderLeftList();
  }
  table.querySelectorAll('.sc-tree-dir[data-tree]').forEach(function (d) {
    d.onclick = function (ev) {
      ev.stopPropagation();
      toggleTreeDir(d);
    };
    d.ondblclick = function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      toggleTreeDir(d);
    };
  });
  table.querySelectorAll('.sc-season-item[data-season]').forEach(function (el) {
    el.onclick = function (ev) {
      ev.stopPropagation();
      scSeasonPaneOpen(parseInt(el.getAttribute('data-i'), 10),
                       parseInt(el.getAttribute('data-season'), 10) || 0);
    };
    el.ondblclick = function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      scSeasonPaneOpen(parseInt(el.getAttribute('data-i'), 10),
                       parseInt(el.getAttribute('data-season'), 10) || 0);
    };
  });
  table.querySelectorAll('.sc-season-item[data-special]').forEach(function (el) {
    el.onclick = function (ev) {
      ev.stopPropagation();
      var it = SC.draft.items[parseInt(el.getAttribute('data-i'), 10)];
      if (it) scSpecialOpen(it);
    };
  });
}

function scTreeScrollPath(v) {
  return String(v == null ? '' : v).replace(/\\/g, '\\\\').replace(/"/g, '\\"');
}

/* 展开作品后的目录树（S01…S13）自己有 max-height:180px 的滚动条，
   重建整表时如果只保存外层 .sc-table 的位置，树内部会回到顶部（S01）。 */
function scTreeCaptureScroll() {
  var tree = document.querySelector('.sc-table .sc-tree');
  if (!tree) return null;
  var box = tree.getBoundingClientRect();
  var dirs = tree.querySelectorAll('.sc-tree-dir[data-tree]');
  var el = null;
  for (var k = 0; k < dirs.length; k++) {
    if (dirs[k].getBoundingClientRect().bottom > box.top + 1) {
      el = dirs[k];
      break;
    }
  }
  return {
    top: tree.scrollTop,
    path: el ? el.getAttribute('data-tree') : null,
    offset: el ? el.getBoundingClientRect().top - box.top : 0
  };
}

function scTreeRestoreScroll(state) {
  if (!state) return;
  var tree = document.querySelector('.sc-table .sc-tree');
  if (!tree) return;
  var el = null;
  if (state.path != null) {
    el = tree.querySelector('.sc-tree-dir[data-tree="' + scTreeScrollPath(state.path) + '"]');
  }
  var target = state.top;
  if (el) {
    var box = tree.getBoundingClientRect();
    target = tree.scrollTop + (el.getBoundingClientRect().top - box.top) - state.offset;
  }
  var max = tree.scrollHeight - tree.clientHeight;
  // 收起最后一季时树内容变短，目标位置超过上限会被夹回 S01，临时补占位
  if (target > max + 1) {
    var spacer = tree.querySelector('.sc-tree-scroll-spacer');
    if (!spacer) {
      spacer = document.createElement('div');
      spacer.className = 'sc-tree-scroll-spacer';
      spacer.style.cssText = 'height:0';
      tree.appendChild(spacer);
    }
    spacer.style.height = ((parseFloat(spacer.style.height) || 0) + (target - max)) + 'px';
  }
  tree.scrollTop = target;
}

function renderLeftList() {
  var table = document.querySelector('.sc-table');
  if (!table) return;
  var top = table.scrollTop;
  var treeState = scTreeCaptureScroll();
  table.innerHTML = '<div class="sc-tr head"><span></span><span>节目</span><span>年份</span><span>季/集</span><span>状态</span></div>'
    + scLeftRowsHtml();
  table.scrollTop = top;
  scTreeRestoreScroll(treeState);
  // 树收起/展开后高度在下一帧才稳定，再按目录锚点校正一次
  requestAnimationFrame(function () {
    if (document.body.contains(table)) scTreeRestoreScroll(treeState);
  });
  bindLeftList();
  scDraftSchedule();
}

function toggleGroup(name) {
  SC.expandedGroup = (SC.expandedGroup === name) ? null : name;
  SC.expandedItem = null;
  renderLeftList();
}

function toggleItemExpand(i) {
  SC.expandedItem = (SC.expandedItem === i) ? null : i;
  var hadSeason = !!SC.seasonPane;
  SC.seasonPane = null;
  if (SC.selIdx !== i) {
    SC.selIdx = i;
    scPaneRenderOnly();
    scAutoSearch();
    scSeasonLoadState(SC.draft.items[i]);
  } else if (hadSeason) {
    scPaneRenderOnly();
    scAutoSearch();
  }
  scSyncSplitToggle();
  renderLeftList();
}

function selectScrapeItem(i) {
  var d = SC.draft;
  if (!d.items[i]) return;
  // 点正在查看的子剧集的父条目：回到主剧集，保持展开
  var fromSeason = !!(SC.seasonPane && SC.seasonPane.i === i);
  SC.seasonPane = null;
  SC.selIdx = i;
  SC.paneLoading = !!d.items[i]._searching;
  if (!fromSeason) {
    SC.expandedItem = (SC.expandedItem === i) ? null : i;
  } else {
    SC.expandedItem = i;
  }
  scSyncSplitToggle();
  renderLeftList();
  scPaneRenderOnly();
  scAutoSearch();
  scSeasonLoadState(d.items[i]);
}

function refreshLeftRow(i) {
  var it = SC.draft.items[i];
  var row = document.querySelector('.sc-tr[data-i="' + i + '"]');
  if (!it || !row) return;
  var ok = scIsReady(it);
  var skipped = !!it._skip;
  row.classList.toggle('matched', ok);
  row.classList.toggle('unmatched', !ok && !skipped);
  row.classList.toggle('skipped', skipped);
  var st = row.querySelector('.st');
  if (!st) return;
  st.className = 'st ' + (skipped ? 'skip' : (ok ? 'ok' : 'wait'));
  st.textContent = skipped ? '已跳过'
    : (ok ? (it.tmdb_id ? (it._orderGroup ? '数字版' : '已匹配') : '手动') : '待匹配');
}

/* 第 3 步右侧当前显示哪条：优先用户点过的搜索结果；没点过时，
   已匹配作品优先显示当初匹配的那条（搜索结果里没有就用保存的匹配信息），
   最后才退回搜索结果第一条 */
function scPaneSel(it) {
  if (!it) return null;
  var results = it._results || [];
  var sel = it._selResult || null;
  if (!sel && it.tmdb_id) {
    sel = results.filter(function (r) {
      return String(r.id) === String(it.tmdb_id);
    })[0] || scMatchedCandidate(it);
  }
  return sel || results[0] || null;
}

function scPaneHtml() {
  var d = SC.draft, it = d.items[SC.selIdx];
  if (!it) return '<div class="sc-empty">在左侧选择一个节目</div>';
  var results = it._results || [];
  var sel = scPaneSel(it);
  var list = '';
  if (SC.paneLoading) {
    list = '<div class="sc-empty" style="padding:14px 0">搜索中…</div>';
  } else if (results.length) {
    var rows = '';
    results.slice(0, 10).forEach(function (r) {
      var active = sel && sel.id === r.id && !scIsDigital(sel) ? ' active' : '';
      rows += '<div class="sc-res-row' + active + '" data-rid="' + r.id + '">'
        + '<span class="nm">' + scEsc(r.title) + '</span>'
        + '<span class="yr">' + (r.year || '—') + '</span>'
        + '<span class="cast">主演：'
        + (r.actors && r.actors.length ? r.actors.slice(0, 3).map(scEsc).join('、') : '—')
        + '</span></div>';
      // 选中这条后若它有 Digital 分组，紧跟一条并列候选
      if (sel && sel.id === r.id) {
        scDigitalList(it, r.id).forEach(function (g, gi) {
          var on = scIsDigital(sel) && String(sel.group_id) === String(g.id);
          rows += scDigitalRowHtml(r, g, on, gi);
        });
      }
    });
    list = rows;
  } else if (it._searched) {
    list = '<div class="sc-empty" style="padding:14px 0">没有找到结果，改关键词再试</div>';
  }
  // 没有选中任何 TMDB 结果时（搜不到/还没搜），也给一个手动编辑元信息的入口
  var manualBlock = '';
  if (!sel && !SC.paneLoading) {
    var manualDone = !!(it._manual || scItemOverride(it));
    manualBlock = '<div class="sc-pane-manual">'
      + '<button class="btn" id="scPaneManualMeta">手动填写元信息</button>'
      + '<div class="sc-pane-manual-hint">'
      + (manualDone
        ? '当前采用手动填写的元信息（不使用 TMDB 搜索结果），可继续修改'
        : '将采用手动填写的元信息（不使用 TMDB 搜索结果），可填写标题、简介、海报和季/集信息')
      + '</div></div>';
  }
  var detail = '';
  if (sel) {
    var md = sel._detail || {};
    var dPosterSrc = scPreviewPosterSrc(it, sel, md.poster || sel.poster);
    var dF = scPreviewFields(it, sel, md);
    var dTitle = dF.title;
    var dYear = dF.year;
    var dKind = md.kind || sel.kind;
    var dRating = dF.rating;
    var dGenres = dF.genres;
    var dRuntime = dF.runtime;
    var dActors = dF.actors;
    var dOverview = dF.overview;
    detail = '<div class="sc-detail">'
      + (dPosterSrc ? '<img class="sc-detail-poster" src="' + scEsc(dPosterSrc) + '" loading="lazy">'
        : '<div class="sc-detail-poster"></div>')
      + '<div class="sc-detail-info">'
      + '<div class="sc-detail-title">' + scEsc(dTitle)
      + ' <span>' + (dYear || '') + '</span>'
      + (scIsDigital(sel) ? '<span class="sc-edited">数字版</span>' : '')
      + ((scSameSource(it, sel) ? scItemOverride(it)
          : scMetaResultOverride(it, sel.id)) ? '<span class="sc-edited">已编辑</span>' : '') + '</div>'
      + '<div class="sc-detail-meta">' + (dKind === 'tv' ? '剧集' : '电影')
      + ' · ' + (dRating ? Number(dRating).toFixed(1) : '—') + ' 分'
      + (dGenres.length ? ' · ' + dGenres.slice(0, 3).map(scEsc).join(' / ') : '')
      + (dRuntime ? ' · ' + dRuntime + ' 分钟' : '') + '</div>'
      + '<div class="sc-detail-actors">主演：'
      + (dActors.length ? dActors.slice(0, 6).map(scEsc).join('、') : '—')
      + '</div>'
      + ((sel._matchedFallback && it._searched
        && !(it._results || []).some(function (x) {
          return String(x.id) === String(sel.id);
        }))
        ? '<div style="margin-top:4px;font-size:12px;color:#8a94a6;line-height:1.6">'
          + '已匹配的 TMDB 条目（不在本次搜索结果里），右侧显示保存的匹配信息'
          + '</div>'
        : '')
      + '<div class="sc-detail-plot">' + scEsc(dOverview || '暂无简介') + '</div>'
      + (sel._detailLoading ? '<div class="sc-detail-loading">详情加载中…</div>' : '')
      + '</div>'
      + '<div class="sc-detail-actions">'
      + '<button class="btn sc-detail-btn" id="scEditMeta">编辑元信息</button>'
      + (scSameSource(it, sel)
        ? '<button class="btn sc-detail-btn" id="scUnadopt">已采用</button>'
        : '<button class="btn primary sc-detail-btn" id="scAdopt">采用此结果</button>')
      + '</div>'
      + '</div>';
  }
  return '<div class="sc-pane-search">'
    + '<input class="sc-input sc-id-input" id="scPaneId" value="'
    + scEsc(it._tmdbId || '') + '" placeholder="TMDB 编号" inputmode="numeric">'
    + '<button class="btn primary" id="scPaneIdGo">编号搜索</button>'
    + '<input class="sc-input flex" id="scPaneQ" value="' + scEsc(it._query || it.name) + '" placeholder="搜索 TMDB">'
    + '<button class="btn primary" id="scPaneGo">搜索</button>'
    + '</div>'
    + '<div class="sc-res-list">' + list + '</div>'
    + manualBlock
    + detail
    + scTmdbSeasonSummaryHtml(it, sel)
    + scEpisodesHtml(it, sel);
}

function bindScrapePane() {
  if ($('scPaneGo')) $('scPaneGo').onclick = function () { scPaneSearch(false); };
  function scPaneIdGo() {
    var v = ($('scPaneId') ? $('scPaneId').value : '').replace(/\D/g, '');
    if (!v) { showToast('请输入数字 TMDB 编号', 'warning'); return; }
    scPaneSearch(false, v);
  }
  if ($('scPaneIdGo')) $('scPaneIdGo').onclick = scPaneIdGo;
  if ($('scPaneId')) {
    $('scPaneId').oninput = function () {
      var it = SC.draft.items[SC.selIdx];
      if (it) it._tmdbId = this.value;
    };
    $('scPaneId').onkeydown = function (e) {
      if (e.key === 'Enter') scPaneIdGo();
    };
  }
  if ($('scEditMeta')) $('scEditMeta').onclick = scMetaOpen;
  if ($('scPaneManualMeta')) $('scPaneManualMeta').onclick = function () {
    scManualMetaOpen(SC.draft.items[SC.selIdx]);
  };
  if ($('scUnadopt')) $('scUnadopt').onclick = function () {
    var it = SC.draft.items[SC.selIdx];
    if (!it) return;
    scMetaRemove(it);
    it.tmdb_id = 0;
    it.tmdb_kind = '';
    it.tmdb_title = '';
    it.tmdb_year = '';
    it.poster_url = '';
    it._manual = false;
    it._metaOverride = null;
    it.meta_override = null;
    it._order = '';
    it._orderGroup = '';
    it._orderName = '';
    it._matchedSel = null;
    delete it.folder_name;
    refreshLeftRow(SC.selIdx);
    scPaneRenderOnly();
    scUpdateScanInfo();
    showToast('已清除匹配', 'success');
  };
  document.querySelectorAll('#scPane .sc-res-row').forEach(function (row) {
    row.onclick = function () {
      var it = SC.draft.items[SC.selIdx];
      if (!it) return;
      var rid = parseInt(row.getAttribute('data-rid'), 10);
      var gid = row.getAttribute('data-gid') || '';
      var base = (it._results || []).filter(function (r) { return r.id === rid; })[0];
      if (!base) return;
      if (gid) {
        var g = scDigitalList(it, rid).filter(function (x) {
          return String(x.id) === String(gid);
        })[0];
        it._selResult = g ? scDigitalCandidate(base, g) : base;
      } else {
        it._selResult = base;
      }
      scPaneRenderOnly();
      var sel = it._selResult;
      if (sel) {
        scLoadEpisodes(it, sel.id, sel.group_id);
        scPaneLoadDetail(sel);
        if (!gid) scLoadDigitalGroups(it, sel.id).then(function () {
          if (SC.draft.items[SC.selIdx] === it) scPaneRenderOnly();
        });
      }
    };
  });
  function toggleEpSeason(el) {
    var it = SC.draft.items[SC.selIdx];
    if (!it) return;
    var no = el.getAttribute('data-season');
    it._epCollapsed = it._epCollapsed || {};
    it._epCollapsed[no] = !it._epCollapsed[no];
    scPaneRenderOnly();
  }
  document.querySelectorAll('#scPane .sc-ep-season[data-season]').forEach(function (el) {
    el.onclick = function () { toggleEpSeason(el); };
    el.ondblclick = function (ev) { ev.preventDefault(); ev.stopPropagation(); toggleEpSeason(el); };
  });
  if ($('scAdopt')) $('scAdopt').onclick = function () {
    var it = SC.draft.items[SC.selIdx];
    var s = it && scPaneSel(it);
    if (!s) return;
    scBindCandidate(it, s);
    it._selResult = s;
    refreshLeftRow(SC.selIdx);
    scPaneRenderOnly();
    scLoadEpisodes(it, s.id, s.group_id);
    scMetaAdopt(it, s);
  };
}

function scMetaRemove(it) {
  if (!it || !it.path) return Promise.resolve();
  var d = SC.draft || {};
  return scApi('/meta/remove', {
    source_type: d.source_type || 'local',
    drive: d.source_type === 'cloud' ? (d.drive || '') : '',
    source_id: d.source_id || '0',
    kind: it.kind || 'movie',
    path: it.path,
    name: it.name || ''
  }).catch(function () {});
}

function scStoreEpisodes(it, tmdbId, groupId) {
  /* 把第三步已经拉到浏览器的季/集数据直接存进库；不联网 */
  if (!it || !it.path || !tmdbId || it.kind !== 'tv') return Promise.resolve(false);
  var key = scEpKey(tmdbId, groupId);
  var cache = (it._epsCache || {})[key];
  if (!cache || !(cache.seasons || []).length) return Promise.resolve(false);
  var d = SC.draft || {};
  return scApi('/meta/episodes', {
    source_type: d.source_type || 'local',
    drive: d.source_type === 'cloud' ? (d.drive || '') : '',
    source_id: d.source_id || '0',
    kind: it.kind || 'tv',
    path: it.path,
    name: it.name || '',
    year: it.year || '',
    tmdb_id: parseInt(tmdbId, 10) || 0,
    order: groupId ? 'digital' : '',
    order_group: groupId ? String(groupId) : '',
    seasons: (it.seasons || []).map(function (x) {
      return parseInt(x.season, 10) || 0;
    }),
    payload: {seasons: cache.seasons}
  }).then(function () {
    it._epsStored = key;
    return true;
  }).catch(function () { return false; });
}

function scMetaAdopt(it, s) {
  if (!it || !s) return Promise.resolve(null);
  var d = SC.draft || {};
  var body = {
    source_type: d.source_type || 'local',
    drive: d.source_type === 'cloud' ? (d.drive || '') : '',
    source_id: d.source_id || '0',
    kind: it.kind || s.kind || 'movie',
    path: it.path || '',
    name: it.name || '',
    year: it.year || '',
    tmdb_id: s.id,
    tmdb_kind: s.kind || it.kind || '',
    order: scIsDigital(s) ? 'digital' : 'aired',
    order_group: scIsDigital(s) ? String(s.group_id || '') : '',
    seasons: (it.seasons || []).map(function (x) {
      return parseInt(x.season, 10) || 0;
    }),
    // 采用哪条结果，就带上那条结果自己的编辑；没有就用作品当前的
    override: scMetaResultOverride(it, s.id) || it._metaOverride || null
  };
  return scApi('/meta/sync', body).then(function (res) {
    if (res && res.override && Object.keys(res.override).length) {
      it._metaOverride = res.override;
      it.meta_override = res.override;
      scMetaRememberOverride(it, s.id, res.override);
    }
    scDraftSchedule();
    // 采用时把已经拉到的季/集数据落库，第 4 步直接读表
    return scStoreEpisodes(it, s.id, s.group_id).then(function () { return res; });
  }).catch(function (e) {
    showToast('保存匹配元信息失败：' + e.message, 'danger');
    return null;
  });
}

function scBindCandidate(it, s) {
  var oldId = parseInt(it.tmdb_id || 0, 10) || 0;
  var newId = parseInt(s.id || 0, 10) || 0;
  var oldSrc = oldId + '|' + String(it._orderGroup || '');
  var newSrc = newId + '|' + (scIsDigital(s) ? String(s.group_id || '') : '');
  it.tmdb_id = s.id;
  it.tmdb_kind = s.kind;
  it.tmdb_title = s.title;
  it.tmdb_year = s.year || '';
  it.poster_url = s.poster || '';
  it._order = scIsDigital(s) ? 'digital' : '';
  it._orderGroup = scIsDigital(s) ? String(s.group_id || '') : '';
  it._orderName = scIsDigital(s) ? (s.group_name || '') : '';
  it._matchedSel = null;   // 换了来源，兜底候选要按新来源重建
  it._skip = false;
  it._manual = false;
  // 第一次绑定 / 重复采用同一个结果时保留已编辑的元信息；
  // 只有从另一个已绑定的来源切换过来时才清空，避免把 A 的编辑带到 B。
  if (oldId && newId && oldSrc !== newSrc) {
    it._metaOverride = null;
    it.meta_override = null;
    // 换了 TMDB 结果：上一次手动改的文件夹名不再适用
    delete it.folder_name;
  }
  scUpdateScanInfo();
  scDraftSchedule();
}

function scPaneRenderOnly() {
  var pane = $('scPane');
  if (!pane) return;
  var top = pane.scrollTop;
  if (SC.seasonPane) {
    pane.innerHTML = scSeasonPaneHtml();
    bindSeasonPane();
  } else {
    pane.innerHTML = scPaneHtml();
    bindScrapePane();
  }
  pane.scrollTop = top;
}

/* ---------- 右侧：某一季的独立匹配面板 ---------- */
function scSeasonPaneInfo() {
  var st = SC.seasonPane;
  if (!st) return '';
  var it = SC.draft.items[st.i] || {};
  var n = 0;
  (it.seasons || []).forEach(function (s) {
    if ((parseInt(s.season, 10) || 0) === st.no) n = (s.episodes || []).length;
  });
  return '本地 S' + scMetaPad(st.no) + ' · ' + n + ' 集';
}

function scSeasonPaneOpen(i, no) {
  var it = SC.draft.items[i];
  if (!it || it.kind !== 'tv' || !no || no <= 1) return;
  if (!it.tmdb_id) {
    showToast('请先匹配主季（第一季）的 TMDB', 'warning');
    return;
  }
  var src = (it._seasonSources || {})[String(no)] || null;
  SC.selIdx = i;
  SC.expandedItem = i;
  SC.seasonPane = {
    i: i, no: no, query: it.name || '',
    results: null, sel: null,
    sourceSeason: src ? (parseInt(src.tmdb_season, 10) || 1) : 1,
    existing: src, searched: false, searching: false,
    seq: 0, detailSeq: 0,
    eps: null, epsFor: 0, epsLoading: false, epCollapsed: {}
  };
  scSyncSplitToggle();
  renderLeftList();
  scPaneRenderOnly();
  scSeasonPaneSearch(it.name);
}

function scSeasonPaneBack() {
  if (!SC.seasonPane) return;
  SC.seasonPane = null;
  scPaneRenderOnly();
  scAutoSearch();
}

function scSeasonPaneSearch(q) {
  var st = SC.seasonPane;
  if (!st) return;
  var it = SC.draft.items[st.i] || {};
  q = String(q || '').trim() || it.name || '';
  st.query = q;
  st.results = null;
  st.searched = false;
  st.searching = true;
  st.sel = null;
  st.eps = null;
  st.epsFor = 0;
  st.epsLoading = false;
  st.epCollapsed = {};
  var seq = (st.seq || 0) + 1;
  st.seq = seq;
  scPaneRenderOnly();
  scApi('/tmdb/search', {
    kind: 'tv', query: q, limit: 10, with_details: false
  }).then(function (res) {
    if (SC.seasonPane !== st || st.seq !== seq) return;
    st.results = res.results || [];
    st.searching = false;
    st.searched = true;
    var pick = null;
    if (st.existing) {
      pick = st.results.filter(function (r) {
        return r.id === st.existing.tmdb_id;
      })[0] || null;
    }
    if (!pick) pick = st.results[0] || null;
    st.sel = pick;
    scPaneRenderOnly();
    if (pick) scSeasonPaneLoadDetail(pick);
  }).catch(function (e) {
    if (SC.seasonPane !== st || st.seq !== seq) return;
    st.searching = false;
    st.searched = true;
    st.results = [];
    scPaneRenderOnly();
    showToast('搜索失败：' + e.message, 'danger');
  });
}

function scSeasonPaneLoadDetail(r) {
  var st = SC.seasonPane;
  if (!st || !r) return;
  if (r._detail || r._detailLoading) return;
  r._detailLoading = true;
  var seq = (st.detailSeq || 0) + 1;
  st.detailSeq = seq;
  scPaneRenderOnly();
  scApi('/tmdb/detail', {kind: 'tv', tmdb_id: r.id}).then(function (d) {
    if (SC.seasonPane !== st || st.detailSeq !== seq) return;
    r._detail = d;
    r._detailLoading = false;
    var list = scSeasonPickList(r);
    if (st.sourceSeason === 1 && list.length &&
        !list.some(function (s) { return s.season === 1; })) {
      st.sourceSeason = list[0].season;
    }
    scPaneRenderOnly();
    scSeasonPaneLoadEps(r);
  }).catch(function () {
    if (SC.seasonPane !== st) return;
    r._detailLoading = false;
    scPaneRenderOnly();
  });
}

function scSeasonPaneLoadEps(r) {
  var st = SC.seasonPane;
  if (!st || !r) return;
  if (st.epsFor === r.id && st.eps && st.eps.length) {
    scPaneRenderOnly();
    return;
  }
  if (st.epsLoading && st.epsFor === r.id
      && st.epsStartedAt && (Date.now() - st.epsStartedAt) < 25000) {
    return;
  }
  var seq = (st.epsSeq || 0) + 1;
  st.epsSeq = seq;
  st.epsFor = r.id;
  st.eps = null;
  st.epsLoading = true;
  st.epsStartedAt = Date.now();
  st.epCollapsed = {};
  scPaneRenderOnly();
  scFetchEpisodes(r.id, 20000).then(function (d) {
    if (SC.seasonPane !== st || st.epsSeq !== seq) return;
    st.eps = d.seasons || [];
    st.epsLoading = false;
    st.epsStartedAt = 0;
    scPaneRenderOnly();
  }).catch(function (e) {
    if (SC.seasonPane !== st || st.epsSeq !== seq) return;
    // 失败不缓存，下次打开同一结果会重新拉
    st.eps = null;
    st.epsFor = null;
    st.epsLoading = false;
    st.epsStartedAt = 0;
    scPaneRenderOnly();
    showToast('加载分集信息失败：' + e.message, 'danger');
  });
}

function scSeasonPaneDetailHtml(st) {
  var r = st.sel;
  if (!r) {
    return '<div class="sc-empty" style="padding:20px 0">'
      + (st.searching ? '搜索中…' : '选择上方结果查看详情') + '</div>';
  }
  var d = r._detail || {};
  var paneItem = ((SC.draft && SC.draft.items) || [])[st.i];
  var posterSrc = scSeasonPosterSrc(paneItem, st.no) || scImg(d.poster || r.poster);
  var title = d.title || r.title;
  var year = d.year || r.year;
  var rating = d.rating || r.rating;
  var genres = d.genres || r.genres || [];
  var runtime = d.runtime || r.runtime || 0;
  var actors = d.actors || r.actors || [];
  var overview = d.overview || r.overview || '';
  var list = scSeasonPickList(r);
  var selSeason = list.filter(function (s) {
    return s.season === st.sourceSeason;
  })[0] || null;
  var seasonYear = (selSeason && selSeason.year) || '';
  var seasonAir = (selSeason && selSeason.air_date) || '';
  var opts = list.map(function (s) {
    return '<option value="' + s.season + '"'
      + (s.season === st.sourceSeason ? ' selected' : '') + '>'
      + scSeasonOptionLabel(s) + '</option>';
  }).join('');
  return '<div class="sc-season-detail">'
    + '<div class="sc-season-detail-top">'
    + (posterSrc ? '<img class="sc-season-poster" src="' + scEsc(posterSrc) + '" loading="lazy">'
      : '<div class="sc-season-poster"></div>')
    + '<div class="sc-season-info">'
    + '<div class="sc-detail-title">' + scEsc(title || '')
    + ' <span>' + (seasonYear || year || '') + '</span></div>'
    + '<div class="sc-detail-meta">剧集'
    + (rating ? ' · ' + Number(rating).toFixed(1) + ' 分' : '')
    + (genres.length ? ' · ' + genres.slice(0, 3).map(scEsc).join(' / ') : '')
    + (runtime ? ' · ' + runtime + ' 分钟' : '') + '</div>'
    + (seasonAir ? '<div class="sc-detail-meta">本季首播：' + scEsc(seasonAir) + '</div>' : '')
    + '<div class="sc-detail-actors">主演：'
    + (actors.length ? actors.slice(0, 6).map(scEsc).join('、') : '—') + '</div>'
    + (r._detailLoading ? '<div class="sc-detail-loading">详情加载中…</div>' : '')
    + '</div></div>'
    + '<div class="sc-season-src-row">'
    + '<label>使用该剧的第 <select id="scSeasonPanePick">'
    + (opts || '<option value="1">第 1 季</option>')
    + '</select> 季</label>'
    + '<span class="hint">默认第一季，可改选该条目的其他季；年份按所选季首播日期显示</span>'
    + '</div>'
    + '<div class="sc-detail-plot">' + scEsc(overview || '暂无简介') + '</div>'
    + '<div class="sc-season-actions">'
    + '<button class="btn danger" id="scSeasonPaneClear"'
    + (st.existing ? '' : ' style="display:none"') + '>清除本季来源</button>'
    + '<span class="sc-grow"></span>'
    + '<button class="btn primary" id="scSeasonPaneSave"'
    + (r._detail ? '' : ' disabled') + '>保存</button>'
    + '</div>'
    + scSeasonEpsHtml(st.eps, st.epCollapsed, st.sourceSeason, st.epsLoading)
    + '</div>';
}

function scSeasonPaneHtml() {
  var st = SC.seasonPane;
  var it = st ? SC.draft.items[st.i] : null;
  if (!st || !it) return '<div class="sc-empty">在左侧选择一个节目</div>';
  var results = st.results || [];
  var list = '';
  if (st.searching) {
    list = '<div class="sc-empty" style="padding:14px 0">搜索中…</div>';
  } else if (results.length) {
    list = results.slice(0, 10).map(function (r) {
      var active = st.sel && st.sel.id === r.id ? ' active' : '';
      return '<div class="sc-res-row' + active + '" data-rid="' + r.id + '">'
        + '<span class="nm">' + scEsc(r.title) + '</span>'
        + '<span class="yr">' + (r.year || '—') + '</span>'
        + '<span class="cast">主演：'
        + (r.actors && r.actors.length ? r.actors.slice(0, 3).map(scEsc).join('、') : '—')
        + '</span></div>';
    }).join('');
  } else if (st.searched) {
    list = '<div class="sc-empty" style="padding:14px 0">没有找到结果，改关键词再试</div>';
  }
  var cur = st.existing
    ? (st.existing.title || '') + ' · 第 ' + (st.existing.tmdb_season || 1) + ' 季'
    : '未绑定独立来源';
  return '<div class="sc-season-pane">'
    + '<div class="sc-season-pane-head">'
    + '<button class="btn" id="scSeasonBack">← 返回主剧集</button>'
    + '<span class="ttl">第 ' + st.no + ' 季匹配</span>'
    + '<span class="sub">' + scEsc(scSeasonPaneInfo()) + '</span>'
    + '<span class="cur' + (st.existing ? ' bound' : '') + '" title="'
    + scEsc(cur) + '">' + scEsc(cur) + '</span>'
    + '</div>'
    + '<div class="sc-pane-search">'
    + '<input class="sc-input flex" id="scSeasonQ" value="' + scEsc(st.query || '')
    + '" placeholder="搜索 TMDB">'
    + '<button class="btn primary" id="scSeasonGo">搜索</button>'
    + '</div>'
    + '<div class="sc-res-list">' + list + '</div>'
    + scSeasonPaneDetailHtml(st)
    + '</div>';
}

function bindSeasonPane() {
  var st = SC.seasonPane;
  if (!st) return;
  if ($('scSeasonBack')) $('scSeasonBack').onclick = scSeasonPaneBack;
  if ($('scSeasonGo')) $('scSeasonGo').onclick = function () {
    scSeasonPaneSearch($('scSeasonQ').value);
  };
  if ($('scSeasonQ')) $('scSeasonQ').onkeydown = function (e) {
    if (e.key === 'Enter') scSeasonPaneSearch(this.value);
  };
  document.querySelectorAll('#scPane .sc-res-row[data-rid]').forEach(function (row) {
    row.onclick = function () {
      var rid = parseInt(row.getAttribute('data-rid'), 10);
      var hit = (st.results || []).filter(function (r) { return r.id === rid; })[0] || null;
      st.sel = hit;
      st.sourceSeason = 1;
      st.eps = null;
      st.epsFor = 0;
      st.epsLoading = false;
      st.epCollapsed = {};
      if (hit) {
        var list = scSeasonPickList(hit);
        if (list.length && !list.some(function (s) { return s.season === 1; })) {
          st.sourceSeason = list[0].season;
        }
      }
      scPaneRenderOnly();
      if (hit) {
        scSeasonPaneLoadDetail(hit);
        scSeasonPaneLoadEps(hit);
      }
    };
  });
  if ($('scSeasonPanePick')) {
    $('scSeasonPanePick').onchange = function () {
      st.sourceSeason = parseInt(this.value, 10) || 1;
      scPaneRenderOnly();
    };
  }
  if ($('scSeasonPaneSave')) $('scSeasonPaneSave').onclick = scSeasonPaneSave;
  if ($('scSeasonPaneClear')) $('scSeasonPaneClear').onclick = scSeasonPaneClear;
  bindSeasonEpsToggle($('scPane'), st, scPaneRenderOnly);
}

function scSeasonPaneSave() {
  var st = SC.seasonPane;
  if (!st || !st.sel) return;
  if (!st.sel._detail) {
    showToast('详情还在加载，稍等一下再保存', 'warning');
    return;
  }
  var it = SC.draft.items[st.i];
  var r = st.sel;
  var pickSeason = scSeasonPickList(r).filter(function (s) {
    return s.season === st.sourceSeason;
  })[0] || null;
  var btn = $('scSeasonPaneSave');
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  scApi('/meta/season-source', scMetaScope(it, {
    season: st.no,
    source_tmdb_id: r.id,
    source_tmdb_kind: 'tv',
    source_tmdb_season: st.sourceSeason || 1,
    source_title: r.title || '',
    source_year: (pickSeason && pickSeason.year) || r.year || ''
  })).then(function (res) {
    it._seasonSplit = res.split ? 1 : 0;
    it._seasonSources = res.sources || {};
    st.existing = (res.sources || {})[String(st.no)] || null;
    scDraftSchedule();
    renderLeftList();
    scSyncSplitToggle();
    scPaneRenderOnly();
    showToast('第 ' + st.no + ' 季已保存来源', 'success');
  }).catch(function (e) {
    if (btn) { btn.disabled = false; btn.textContent = '保存'; }
    showToast('保存失败：' + e.message, 'danger');
  });
}

function scSeasonPaneClear() {
  var st = SC.seasonPane;
  if (!st || !st.existing) return;
  var it = SC.draft.items[st.i];
  var btn = $('scSeasonPaneClear');
  if (btn) btn.disabled = true;
  scApi('/meta/season-source', scMetaScope(it, {
    season: st.no,
    source_tmdb_id: 0
  })).then(function (res) {
    it._seasonSplit = res.split ? 1 : 0;
    it._seasonSources = res.sources || {};
    st.existing = null;
    scDraftSchedule();
    renderLeftList();
    scSyncSplitToggle();
    scPaneRenderOnly();
    showToast('已清除第 ' + st.no + ' 季的单独来源', 'success');
  }).catch(function (e) {
    if (btn) btn.disabled = false;
    showToast('清除失败：' + e.message, 'danger');
  });
}

function scPaneSearch(auto, tmdbId) {
  var d = SC.draft, it = d.items[SC.selIdx];
  if (!it) return;
  var tid = parseInt(tmdbId, 10) || 0;
  var q = auto ? (it._query || it.name)
    : (($('scPaneQ') ? $('scPaneQ').value : '') || it.name);
  it._query = String(q).trim();
  if (tid) it._tmdbId = tid;
  // 手动重新搜索：丢弃旧分集缓存和加载中状态
  if (!auto) {
    it._epsSeq = (it._epsSeq || 0) + 1;
    it._epsCache = {};
    it._epsLoading = false;
    it._epsLoadingId = null;
    it._epsStartedAt = 0;
  }
  var seq = (it._paneSeq || 0) + 1;
  it._paneSeq = seq;
  it._searching = true;
  SC.paneLoading = true;
  scPaneRenderOnly();
  scApi('/tmdb/search', {
    kind: it.kind || 'movie', query: it._query,
    limit: 10, with_details: false, tmdb_id: tid
  }).then(function (res) {
    if (it._paneSeq !== seq) return;
    it._results = res.results || [];
    it._searched = true;
    // 已匹配的作品优先选搜索结果里的同一条；搜索里没有就保留保存的匹配信息，
    // 不再退而显示搜索结果第一条（那不是用户匹配的片子）
    it._selResult = it._results.filter(function (r) {
      return String(r.id) === String(it.tmdb_id);
    })[0]
      || ((it.tmdb_id && !it._skip) ? scMatchedCandidate(it) : null)
      || it._results[0] || null;
    it._searching = false;
    if (SC.draft.items[SC.selIdx] === it) {
      SC.paneLoading = false;
      scPaneRenderOnly();
      if (it._selResult) {
        scLoadEpisodes(it, it._selResult.id, it._selResult.group_id);
        scPaneLoadDetail(it._selResult);
        scLoadDigitalGroups(it, it._selResult.id).then(function () {
          if (it._orderGroup && !scIsDigital(it._selResult)) {
            var g = scDigitalList(it, it._selResult.id).filter(function (x) {
              return String(x.id) === String(it._orderGroup);
            })[0];
            if (g) {
              it._selResult = scDigitalCandidate(it._selResult, g);
              scLoadEpisodes(it, it._selResult.id, g.id);
            }
          }
          if (SC.draft && SC.draft.items[SC.selIdx] === it) scPaneRenderOnly();
        });
      }
    }
  }).catch(function (e) {
    if (it._paneSeq !== seq) return;
    it._searching = false;
    it._results = [];
    it._searched = true;
    // 搜索失败也要保住已匹配作品的右侧元信息
    it._selResult = (it.tmdb_id && !it._skip) ? scMatchedCandidate(it) : null;
    if (SC.draft.items[SC.selIdx] === it) {
      SC.paneLoading = false;
      scPaneRenderOnly();
      if (it._selResult) {
        scPaneLoadDetail(it._selResult);
        scLoadEpisodes(it, it._selResult.id, it._selResult.group_id);
      }
      showToast('搜索失败：' + e.message, 'danger');
    }
  });
}

function scPaneLoadDetail(r) {
  if (!r || r._detail || r._detailLoading) return;
  r._detailLoading = true;
  scApi('/tmdb/detail', {kind: r.kind || 'movie', tmdb_id: r.id})
    .then(function (d) {
      r._detail = d;
      r._detailLoading = false;
      var it = SC.draft.items[SC.selIdx];
      if (it && it._selResult === r) scPaneRenderOnly();
      if (SC.meta && SC.meta.result === r) scMetaRender();
    })
    .catch(function () {
      r._detailLoading = false;
      if (SC.meta && SC.meta.result === r) scMetaRender();
    });
}

function scAutoSearch() {
  var it = SC.draft.items[SC.selIdx];
  if (!it) return;
  // 正在搜索：先显示已匹配的保存信息，等搜索结果回来再替换
  if (it._searching) {
    if (it.tmdb_id && !it._skip && !it._selResult) {
      it._selResult = scMatchedCandidate(it);
      scPaneRenderOnly();
      scPaneLoadDetail(it._selResult);
      scLoadEpisodes(it, it._selResult.id, it._selResult.group_id);
    }
    return;
  }
  if (it._results && it._results.length) {
    var sel = scPaneSel(it);
    it._selResult = sel;
    if (sel) {
      scPaneLoadDetail(sel);
      scLoadEpisodes(it, sel.id, sel.group_id);
      scLoadDigitalGroups(it, sel.id).then(function () {
        if (it._orderGroup && !scIsDigital(it._selResult)) {
          var g = scDigitalList(it, sel.id).filter(function (x) {
            return String(x.id) === String(it._orderGroup);
          })[0];
          if (g) {
            it._selResult = scDigitalCandidate(it._selResult || sel, g);
            scLoadEpisodes(it, sel.id, g.id);
          }
        }
        if (SC.draft && SC.draft.items[SC.selIdx] === it) scPaneRenderOnly();
      });
    }
    return;
  }
  // 没有搜索结果缓存：已匹配作品先显示保存的匹配信息，搜索在后台继续，
  // 右侧不再空着或只显示搜索结果的第一条
  if (it.tmdb_id && !it._skip && !it._selResult) {
    it._selResult = scMatchedCandidate(it);
    scPaneRenderOnly();
    scPaneLoadDetail(it._selResult);
    scLoadEpisodes(it, it._selResult.id, it._selResult.group_id);
  }
  scPaneSearch(true);
}

function doScan() {
  var d = SC.draft;
  SC.scanSeq = (SC.scanSeq || 0) + 1;
  var scanSeq = SC.scanSeq;
  var keep = {};
  (d.items || []).forEach(function (it) {
    if (!it || !it.path) return;
    if (!it.tmdb_id && !it._skip && !it._manual && !it._epsCache && !it._treeCollapsed) return;
    keep[it.path] = {
      path: it.path,
      tmdb_id: it.tmdb_id, tmdb_kind: it.tmdb_kind,
      tmdb_title: it.tmdb_title, tmdb_year: it.tmdb_year,
      poster_url: it.poster_url,
      _epsCache: it._epsCache,
      _query: it._query, _year: it._year,
      _treeCollapsed: it._treeCollapsed,
      _skip: it._skip,
      _manual: it._manual,
      _order: it._order,
      _orderGroup: it._orderGroup,
      _orderName: it._orderName,
      _seasonSplit: it._seasonSplit,
      _seasonSources: it._seasonSources,
      _metaOverride: it._metaOverride,
      meta_override: it.meta_override
    };
  });
  // 整理会改文件夹名/层级，path 对不上时按视频文件大小指纹找回旧匹配和编辑
  var keepBySize = {};
  (d.items || []).forEach(function (it) {
    if (!it || !it.path || !keep[it.path]) return;
    (it.seasons || []).forEach(function (se) {
      (se.episodes || []).forEach(function (ep) {
        if (!ep || !ep.size) return;
        var k = String(ep.size);
        (keepBySize[k] = keepBySize[k] || []).push(keep[it.path]);
      });
    });
  });
  function pickOld(nit) {
    var old = keep[nit.path];
    if (old) return old;
    var score = {}, best = null, bestN = 0, tie = false;
    (nit.seasons || []).forEach(function (se) {
      (se.episodes || []).forEach(function (ep) {
        if (!ep || !ep.size) return;
        (keepBySize[String(ep.size)] || []).forEach(function (o) {
          score[o.path] = (score[o.path] || 0) + 1;
        });
      });
    });
    Object.keys(score).forEach(function (k) {
      if (score[k] > bestN) { bestN = score[k]; best = k; tie = false; }
      else if (score[k] === bestN) { tie = true; }
    });
    // 有交集且唯一才认，避免同名/同大小误配
    if (best && !tie && bestN >= 1) return keep[best];
    return null;
  }
  d.items = [];
  SC.scanFound = 0;
  SC.scanning = true;
  renderStep3();
  var body = d.source_type === 'cloud'
    ? {source_type: 'cloud', drive: d.drive, source_id: d.source_id || '0',
       source_path: d.source_path, category: d.category}
    : {path: d.source_path, category: d.category};
  fetch(SC_API + '/scan', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body)
  }).then(function (r) {
    if (!r.ok || !r.body) throw new Error('扫描请求失败');
    var reader = r.body.getReader();
    var dec = new TextDecoder();
    var buf = '';
    function pump() {
      return reader.read().then(function (res) {
        if (scanSeq !== SC.scanSeq) {
          try { reader.cancel(); } catch (e) {}
          return;
        }
        if (res.done) return;
        buf += dec.decode(res.value, {stream: true});
        var lines = buf.split('\n');
        buf = lines.pop();
        lines.forEach(function (line) {
          if (!line.trim()) return;
          var ev;
          try { ev = JSON.parse(line); } catch (e) { return; }
          if (ev.event === 'item' && ev.item) {
            ev.item.selected = true;
            var old = pickOld(ev.item);
            if (old) {
              ev.item.tmdb_id = old.tmdb_id || 0;
              ev.item.tmdb_kind = old.tmdb_kind || '';
              ev.item.tmdb_title = old.tmdb_title || '';
              ev.item.tmdb_year = old.tmdb_year || '';
              ev.item.poster_url = old.poster_url || '';
              ev.item._epsCache = old._epsCache || null;
              ev.item._query = old._query;
              ev.item._year = old._year;
              ev.item._treeCollapsed = old._treeCollapsed || null;
              ev.item._skip = !!old._skip;
              ev.item._manual = !!old._manual;
              ev.item._seasonSplit = old._seasonSplit || 0;
              ev.item._seasonSources = old._seasonSources || {};
              ev.item._metaOverride = old._metaOverride || null;
              ev.item.meta_override = old.meta_override || old._metaOverride || null;
            }
            d.items.push(ev.item);
            SC.scanFound = d.items.length;
            var info = $('scScanInfo');
            if (info) info.textContent = '正在扫描… 已发现 ' + SC.scanFound + ' 部';
          } else if (ev.event === 'error') {
            throw new Error(ev.message || '扫描失败');
          }
        });
        return pump();
      });
    }
    return pump();
  }).then(function () {
    if (scanSeq !== SC.scanSeq) return;
    SC.scanning = false;
    SC.selIdx = 0;
    SC.expandedGroup = (d.items[0] && d.items[0].group) || null;
    SC.expandedItem = null;
    SC_DRAFT_BASE = scDraftSrc(d);
    if (SC.phase === 'wizard' && SC.step === 3) renderStep3();
    scDraftSchedule(true);
    if (!d.items.length) showToast('没有识别到作品，检查目录或类别', 'warning');
  }).catch(function (e) {
    if (scanSeq !== SC.scanSeq) return;
    SC.scanning = false;
    if (SC.phase === 'wizard' && SC.step === 3) renderStep3();
    showToast('扫描失败：' + e.message, 'danger');
  });
}

/* ---------- 第 4 步：刮削 ---------- */
function renderStep4() {
  var d = SC.draft;
  var all = d.items;
  var ready = all.filter(scIsReady);
  var skipped = all.length - ready.length;
  var episodes = ready.reduce(function (n, x) {
    return n + (x.kind === 'tv' ? (x.episode_count || 0) : 1);
  }, 0);
  var body = $('scrapeBody');
  body.innerHTML = scSteps()
    + '<div class="sc-form sc-step4">'
    + '<div class="sc-opt-box"><div class="sc-opt-title">选项</div>'
    + '<div class="sc-opt-list">'
    + '<label class="sc-opt"><input type="checkbox" id="scAutoRename"'
    + (d.auto_rename === false ? '' : ' checked') + '> 进行文件整理（先按模板整理，再生成）</label>'
    + '</div>'
    + '<div class="sc-opt-sum">'
    + '<div>共 <b>' + all.length + '</b> 部作品，将刮削 <b>' + ready.length + '</b> 部'
    + (skipped ? ('，未匹配跳过 <b>' + skipped + '</b> 部') : '') + '</div>'
    + '<div>共 <b>' + episodes + '</b> 集/部；未匹配的作品不会生成任何文件</div>'
    + '</div></div>'
    + '<div class="sc-rn-warn" id="scRnDupWarn" style="display:none"></div>'
    + '<div class="sc-rn-split">'
    + '<div class="sc-rn-side"><div class="sc-rn-bar"><b>整理前</b>'
    + '<span class="sc-rn-crumb">/</span></div>'
    + '<div class="sc-rn-tree" id="scRnBefore"></div></div>'
    + '<div class="sc-rn-side"><div class="sc-rn-bar"><b>整理后</b>'
    + '<span class="sc-rn-crumb">/</span></div>'
    + '<div class="sc-rn-tree" id="scRnAfter"></div></div>'
    + '</div></div>';
  scFoot('<button class="btn" id="scTplBtn" style="margin-right:auto">重命名模板</button>'
    + '<button class="btn" id="scBack4">上一步</button>'
    + '<button class="btn primary" id="scStart">开始刮削</button>');
  $('scAutoRename').onchange = function () {
    d.auto_rename = this.checked;
    scDraftSchedule();
    if (this.checked) loadRenamePreview();
    else {
      scDropPlan();
      SC.rnPreview = null;
      SC.rnItems = null;
      SC.rnExpanded = null;
      SC.rnDup = [];
      renderRenameTrees();
      scUpdateRenameStart();
    }
  };
  $('scBack4').onclick = function () { SC.step = 3; renderScrape(); scDraftSchedule(true); };
  $('scTplBtn').onclick = openScrapeTemplates;
  $('scStart').onclick = function () {
    if (!ready.length) { showToast('没有已匹配的作品，请先匹配', 'warning'); return; }
    if (d.auto_rename) {
      if (SC.rnLoading) { showToast('整理预览还在计算，请稍候', 'warning'); return; }
      if ((SC.rnDup || []).length) {
        showToast('还有作品文件夹重名，请先修改整理后的文件夹名', 'warning');
        return;
      }
    }
    scSaveLast();
    scStartTask(all);
  };
  if (d.auto_rename) loadRenamePreview();
  else renderRenameTrees();
  scUpdateRenameStart();
  setTimeout(syncRenameHeight, 0);
}

function syncRenameHeight() {
  /* 左右栏由 CSS 绝对定位铺满，无需 JS 计算高度 */
}

function scDirname(p) {
  var s = String(p || '');
  var i = Math.max(s.lastIndexOf('/'), s.lastIndexOf('\\'));
  return i > 0 ? s.slice(0, i) : s;
}

function scRemapPath(p, map) {
  var cur = p;
  for (var i = 0; i < 10; i++) {
    var nxt = cur;
    if (map[cur] !== undefined) {
      nxt = map[cur];
    } else {
      Object.keys(map).forEach(function (src) {
        if (src && cur.indexOf(src) === 0 && cur.length > src.length) {
          var sep = cur.charAt(src.length);
          if (sep === '/' || sep === '\\') nxt = map[src] + cur.slice(src.length);
        }
      });
    }
    if (nxt === cur) break;
    cur = nxt;
  }
  return cur;
}

function scRenameItems() {
  var d = SC.draft;
  (d.items || []).forEach(function (it) { scRenumberItem(it); });
  var ready = (d.items || []).filter(scIsReady);
  var out = [];
  ready.forEach(function (it, idx) {
    var episodes = [];
    (it.seasons || []).forEach(function (s) {
      (s.episodes || []).forEach(function (e) { if (e.path) episodes.push(e.path); });
    });
    var before = {};
    function addBefore(p) { if (p) before[p] = 1; }
    if (it.kind === 'movie') {
      addBefore(scDirname(it.path || (episodes[0] || '')));
    } else {
      addBefore(scDirname(it.path));
      addBefore(it.path);
      episodes.forEach(function (p) { addBefore(scDirname(p)); });
    }
    var after = {};
    var res = (SC.rnPreview || [])[idx] || {};
    (res.actions || []).forEach(function (a) {
      if (a.action === 'mkdir' && a.dst) {
        after[a.dst] = 1;
      } else if (a.action === 'move' || a.action === 'rename') {
        if (a.dst && (a.kind === 'dir' || a.kind === 'season-dir' || a.kind === 'show-dir')) {
          after[a.dst] = 1;
        } else if (a.dst) {
          after[scDirname(a.dst)] = 1;
        }
      }
    });
    if (!Object.keys(after).length) after = before;
    var beforeFiles = [];
    if (it.kind === 'movie') {
      if (it.path) beforeFiles.push(it.path);
    } else {
      episodes.forEach(function (p) { beforeFiles.push(p); });
    }
    var fileMap = {};
    (res.actions || []).forEach(function (a) {
      if ((a.action === 'move' || a.action === 'rename') && a.src && a.dst
          && a.kind !== 'dir' && a.kind !== 'season-dir' && a.kind !== 'show-dir') {
        fileMap[a.src] = a.dst;
      }
    });
    var afterFiles = beforeFiles.map(function (p) { return scRemapPath(p, fileMap); });
    // 目标目录按真实文件落点补齐：没有发生改名的季目录也要出现在「整理后」
    afterFiles.forEach(function (p) {
      var dir = scDirname(p);
      for (var g = 0; dir && g < 12; g++) {
        after[dir] = 1;
        var up = scDirname(dir);
        if (!up || up === dir) break;
        dir = up;
      }
    });
    out.push({
      name: it.name,
      path: it.path || '',
      tmdb_id: parseInt(it.tmdb_id || 0, 10) || 0,
      kind: it.kind,
      seasons: it.season_count || 0,
      folder: res.folder || '',
      folder_name: res.folder_name || it.folder_name || '',
      folder_editable: !!res.folder_editable,
      folder_dup: !!res.folder_duplicate,
      before: Object.keys(before),
      after: Object.keys(after),
      beforeFiles: beforeFiles,
      afterFiles: afterFiles
    });
  });
  return out;
}

function scBuildDirTree(dirs, files) {
  var tree = {dirs: {}, files: []};
  (dirs || []).forEach(function (p) {
    var parts = String(p || '').split('/').filter(Boolean);
    var node = tree;
    parts.forEach(function (name) {
      if (!node.dirs[name]) node.dirs[name] = {dirs: {}, files: []};
      node = node.dirs[name];
    });
  });
  (files || []).forEach(function (p) {
    var parts = String(p || '').split('/').filter(Boolean);
    if (!parts.length) return;
    var node = tree;
    for (var i = 0; i < parts.length - 1; i++) {
      if (!node.dirs[parts[i]]) node.dirs[parts[i]] = {dirs: {}, files: []};
      node = node.dirs[parts[i]];
    }
    node.files.push(parts[parts.length - 1]);
  });
  return tree;
}

function scAutoOpenDirs(it, side) {
  // 自动展开到目标目录的父级：末端目录（电影文件夹/S01）只显示不展开
  var map = {};
  var dirs = side === 'before' ? it.before : it.after;
  (dirs || []).forEach(function (p) {
    var parts = String(p || '').split('/').filter(Boolean);
    var cur = '';
    for (var i = 0; i < parts.length - 1; i++) {
      cur = cur ? (cur + '/' + parts[i]) : parts[i];
      map[cur] = true;
    }
  });
  SC.rnDirOpen[side] = map;
}

function scDirTreeHtml(node, depth, prefix, side) {
  var out = '';
  var openMap = (SC.rnDirOpen && SC.rnDirOpen[side]) || {};
  // 同层所有目录都渲染出来，展开状态单独标记（收起的目录不能把兄弟目录藏掉）
  var children = Object.keys(node.dirs).sort(function (a, b) {
    return a.localeCompare(b, 'zh-CN', {numeric: true});
  });
  children.forEach(function (name) {
    if (!node.dirs[name]) return;
    var path = prefix ? (prefix + '/' + name) : name;
    var expanded = !!openMap[path];
    out += '<div class="sc-rn-dir" data-side="' + side + '" data-path="'
      + scEsc(path) + '" data-parent="' + scEsc(prefix) + '" data-name="' + scEsc(name)
      + '" style="padding-left:' + (depth * 14) + 'px">'
      + '<span class="ico">' + (expanded ? '▾' : '▸') + '</span>' + scEsc(name) + '</div>';
    if (expanded) {
      out += scDirTreeHtml(node.dirs[name], depth + 1, path, side);
      (node.dirs[name].files || []).forEach(function (f) {
        out += '<div class="sc-rn-file" style="padding-left:' + ((depth + 1) * 14 + 6) + 'px" title="'
          + scEsc(f) + '">' + scEsc(f) + '</div>';
      });
    }
  });
  return out;
}

function scFindTreeDir(tree, path) {
  var node = tree;
  var parts = String(path || '').split('/').filter(Boolean);
  for (var i = 0; i < parts.length; i++) {
    node = node && node.dirs[parts[i]];
    if (!node) return null;
  }
  return node;
}

function scRenameTasksHtml(side) {
  var list = SC.rnItems || [];
  if (!list.length) return '<div class="sc-empty">没有可整理的作品</div>';
  return list.map(function (it, i) {
    var open = SC.rnExpanded === i;
    var dirs = side === 'before' ? it.before : it.after;
    var sub = it.kind === 'tv' ? ('季 ' + it.seasons) : '电影';
    var files = side === 'before' ? (it.beforeFiles || []) : (it.afterFiles || []);
    var dup = !!it.folder_dup;
    var extra = '';
    if (side === 'after' && it.folder_editable) {
      extra = '<span class="sc-rn-folder">'
        + (dup ? '<i class="sc-dup-badge">重名</i>' : '')
        + '<span class="arw">→</span>'
        + '<input class="sc-rn-folder-in' + (dup ? ' dup' : '') + '" data-history-kind="ui:sc_rename_folder" data-i="'
        + i + '" value="' + scEsc(it.folder_name || '')
        + '" title="修改整理后文件夹名（不改 NFO/文件名）">'
        + '</span>';
    } else if (dup) {
      extra = '<span class="sc-rn-folder"><i class="sc-dup-badge">重名</i></span>';
    }
    return '<div class="sc-rn-task' + (open ? ' open' : '') + (dup ? ' dup' : '')
      + '" data-side="' + side + '" data-i="' + i + '">'
      + '<span class="ico">' + (open ? '▾' : '▸') + '</span>'
      + '<span class="nm" title="' + scEsc(it.name) + '">' + scEsc(it.name) + '</span>'
      + extra
      + '<span class="sub">' + sub + '</span></div>'
      + (open ? '<div class="sc-rn-dirs">' + scDirTreeHtml(scBuildDirTree(dirs, files), 0, '', side) + '</div>' : '');
  }).join('');
}

function renderRenameTrees() {
  var before = $('scRnBefore'), after = $('scRnAfter');
  if (!before || !after) return;
  var split = document.querySelector('.sc-rn-split');
  if (split) split.classList.toggle('empty', !SC.rnItems);
  if (SC.rnLoading) {
    var p = SC.rnPrep;
    var txt = '计算中…';
    if (p && p.total) {
      var n = Math.min((p.done || 0) + (p.failed || 0), p.total);
      txt = '季集与图片准备 ' + n + '/' + p.total
        + (p.current ? '（' + p.current + '）' : '');
    }
    before.innerHTML = after.innerHTML = '<div class="sc-empty">' + scEsc(txt) + '</div>';
    return;
  }
  if (!SC.rnItems) {
    before.innerHTML = after.innerHTML = '<div class="sc-empty">勾选「进行文件整理」后预览</div>';
    return;
  }
  if (SC.rnExpanded != null && SC.rnItems[SC.rnExpanded]) {
    var cur = SC.rnItems[SC.rnExpanded];
    SC.rnTreeCache = {
      before: scBuildDirTree(cur.before, cur.beforeFiles),
      after: scBuildDirTree(cur.after, cur.afterFiles)
    };
  } else {
    SC.rnTreeCache = null;
  }
  before.innerHTML = scRenameTasksHtml('before');
  after.innerHTML = scRenameTasksHtml('after');
  function toggleRnTask(el) {
    var i = parseInt(el.getAttribute('data-i'), 10);
    var treeEl = el.closest ? el.closest('.sc-rn-tree') : null;
    var off = 0;
    if (treeEl) {
      off = el.getBoundingClientRect().top - treeEl.getBoundingClientRect().top;
    }
    SC.rnExpanded = (SC.rnExpanded === i) ? null : i;
    if (SC.rnExpanded === i && SC.rnItems[i]) {
      scAutoOpenDirs(SC.rnItems[i], 'before');
      scAutoOpenDirs(SC.rnItems[i], 'after');
    }
    renderRenameTrees();
    // 另一侧同步展开后，也把同一部作品滚到相同高度
    scAlignRnRow(i, off);
  }
  document.querySelectorAll('.sc-rn-task').forEach(function (el) {
    el.onclick = function () { toggleRnTask(el); };
    el.ondblclick = function (ev) { ev.preventDefault(); ev.stopPropagation(); toggleRnTask(el); };
  });
  function toggleRnDir(d) {
    var side = d.getAttribute('data-side');
    var parent = d.getAttribute('data-parent') || '';
    var name = d.getAttribute('data-name') || '';
    var path = d.getAttribute('data-path') || '';
    var map = SC.rnDirOpen[side] || (SC.rnDirOpen[side] = {});
    if (map[path]) {
      // 收起：同时清掉它下面所有子目录的展开状态
      Object.keys(map).forEach(function (k) {
        if (k === path || k.indexOf(path + '/') === 0) map[k] = false;
      });
    } else {
      // 同一层手风琴：只收起兄弟目录的子级，兄弟目录本身仍显示
      var pnode = scFindTreeDir((SC.rnTreeCache || {})[side], parent);
      if (pnode) {
        Object.keys(pnode.dirs).forEach(function (nm) {
          var sib = parent ? (parent + '/' + nm) : nm;
          map[sib] = false;
        });
      }
      map[path] = true;
    }
    // 展开/收起季目录时保持两侧原来的滚动位置，不跳回顶部
    SC.rnScroll = scCaptureRnScroll();
    renderRenameTrees();
  }
  document.querySelectorAll('.sc-rn-dir[data-path]').forEach(function (d) {
    d.onclick = function (ev) {
      ev.stopPropagation();
      toggleRnDir(d);
    };
    d.ondblclick = function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      toggleRnDir(d);
    };
  });
  document.querySelectorAll('.sc-rn-folder-in').forEach(function (inp) {
    var i = parseInt(inp.getAttribute('data-i'), 10);
    inp.onclick = function (ev) { ev.stopPropagation(); };
    inp.ondblclick = function (ev) { ev.stopPropagation(); };
    inp.onkeydown = function (ev) {
      ev.stopPropagation();
      if (ev.key === 'Enter') { ev.preventDefault(); inp.blur(); }
      else if (ev.key === 'Escape') {
        var it0 = (SC.rnItems || [])[i];
        inp.value = (it0 && it0.folder_name) || '';
        inp.blur();
      }
    };
    inp.onblur = function () { scRenameFolderSave(i, inp.value); };
  });
  if (SC.rnScroll) {
    before.scrollTop = SC.rnScroll.b || 0;
    after.scrollTop = SC.rnScroll.a || 0;
    SC.rnScroll = null;
  }
}

function scCaptureRnScroll() {
  var b = $('scRnBefore'), a = $('scRnAfter');
  return {b: b ? b.scrollTop : 0, a: a ? a.scrollTop : 0};
}

function scAlignRnRow(i, offset) {
  /* 让左右两栏的第 i 部作品都停在相同的可视高度 */
  ['before', 'after'].forEach(function (side) {
    var tree = $(side === 'before' ? 'scRnBefore' : 'scRnAfter');
    if (!tree) return;
    var row = tree.querySelector('.sc-rn-task[data-i="' + i + '"]');
    if (!row) return;
    var rowTop = row.getBoundingClientRect().top
      - tree.getBoundingClientRect().top + tree.scrollTop;
    var max = Math.max(0, tree.scrollHeight - tree.clientHeight);
    tree.scrollTop = Math.min(Math.max(0, rowTop - offset), max);
  });
}

function scRenameFolderSave(i, value) {
  var it = (SC.rnItems || [])[i];
  if (!it) return;
  var name = String(value || '').trim();
  if (!name) {
    showToast('整理后文件夹名不能为空', 'warning');
    renderRenameTrees();
    return;
  }
  if (name === (it.folder_name || '')) return;
  var target = null;
  (SC.draft.items || []).some(function (x) {
    if ((x.path || '') === (it.path || '')
        && parseInt(x.tmdb_id || 0, 10) === parseInt(it.tmdb_id || 0, 10)) {
      target = x;
      return true;
    }
    return false;
  });
  if (!target) return;
  target.folder_name = name;
  scDraftSchedule();
  var b = $('scRnBefore'), a = $('scRnAfter');
  SC.rnScroll = {b: b ? b.scrollTop : 0, a: a ? a.scrollTop : 0};
  loadRenamePreview();
}

function scUpdateRenameStart() {
  var btn = $('scStart');
  if (!btn) return;
  var d = SC.draft || {};
  var dups = SC.rnDup || [];
  var block = !!d.auto_rename
    && (SC.rnLoading || !SC.rnItems || dups.length > 0);
  btn.disabled = block;
  btn.title = block
    ? (SC.rnLoading ? '整理预览计算中…'
      : (dups.length ? '请先修改重名的整理后文件夹' : '请先等待整理预览完成'))
    : '';
  var warn = $('scRnDupWarn');
  if (!warn) return;
  if (dups.length) {
    var n = dups.reduce(function (s, g) {
      return s + ((g.items || []).length || 0);
    }, 0);
    var names = dups.map(function (g) { return scEsc(g.name || ''); })
      .filter(Boolean);
    warn.style.display = '';
    warn.innerHTML = '有 <b>' + n + '</b> 部作品的整理后文件夹重名'
      + (names.length ? '（' + names.join('、') + '）' : '')
      + '，请在右侧列表修改文件夹名后再开始刮削';
  } else {
    warn.style.display = 'none';
    warn.innerHTML = '';
  }
}

/* 提交任务/预览时把前端状态映射成后端字段（_ 开头的是前端临时状态） */
function scItemsPayload(items) {
  return (items || []).map(function (x) {
    scRenumberItem(x);
    var o = {};
    Object.keys(x).forEach(function (k) {
      if (k.charAt(0) === '_') return;
      o[k] = x[k];
    });
    o.season_split = x._seasonSplit ? 1 : 0;
    o.season_sources = x._seasonSources || {};
    // 没有 TMDB、靠手动元信息刮削的作品
    o.manual = !!x._manual;
    return o;
  });
}

function scPrefetchReady(ready) {
  var d = SC.draft;
  var items = ready.map(function (it) {
    var tid = parseInt(it.tmdb_id || 0, 10) || 0;
    // 只有还没落过库的条目才带缓存，避免第 4 步请求体过大
    var cache = it._epsStored === tid ? null : (it._epsCache || {})[tid];
    return {
      kind: it.kind || 'tv',
      path: it.path || '',
      name: it.name || '',
      year: it.year || '',
      tmdb_id: tid,
      seasons: (it.seasons || []).map(function (x) {
        return {season: parseInt(x.season, 10) || 0};
      }),
      cached: cache && (cache.seasons || []).length ? {seasons: cache.seasons} : null
    };
  });
  return scApi('/meta/prefetch', {
    source_type: d.source_type,
    drive: d.drive || '',
    source_id: d.source_id || '0',
    items: items
  });
}

function scPollPrefetch() {
  return scApi('/meta/prefetch/status').then(function (res) {
    var st = (res && res.status) || {};
    SC.rnPrep = st;
    renderRenameTrees();
    // 不设时间上限：季集/图片补齐全部完成才返回，避免整库首次缓存被中途放行
    if (!st.running) return st;
    return new Promise(function (resolve) { setTimeout(resolve, 700); })
      .then(function () { return scPollPrefetch(); });
  });
}

function loadRenamePreview() {
  var d = SC.draft;
  var ready = (d.items || []).filter(scIsReady);
  if (!ready.length) {
    SC.rnPreview = [];
    SC.rnItems = [];
    SC.rnDup = [];
    SC.rnLoading = false;
    SC.rnPrep = null;
    renderRenameTrees();
    scUpdateRenameStart();
    return;
  }
  var seq = (SC.rnSeq || 0) + 1;
  SC.rnSeq = seq;
  SC.rnLoading = true;
  SC.rnPrep = null;
  SC.rnDup = [];
  renderRenameTrees();
  scUpdateRenameStart();
  // 第 4 步纯本地：先把第三步已拉到/表里缺的季集数据补进库，再读表预览
  scPrefetchReady(ready).catch(function () { return null; }).then(function (res) {
    if (SC.rnSeq !== seq) return null;
    // 本次请求已经把缓存数据带给服务端了，后面不必重复发送
    ready.forEach(function (it) {
      var tid = parseInt(it.tmdb_id || 0, 10) || 0;
      if (tid && (it._epsCache || {})[tid]) it._epsStored = tid;
    });
    SC.rnPrep = (res && res.status) || null;
    renderRenameTrees();
    var p = SC.rnPrep;
    var pending = !!(p && (p.running || (p.total
      && ((p.done || 0) + (p.failed || 0)) < p.total)));
    if (!pending) return p;
    // 图片/季集补齐完成前一直等（不设上限），避免没缓存完就放行
    return scPollPrefetch().catch(function () { return null; });
  }).then(function (st) {
    if (SC.rnSeq !== seq) return null;
    if (st && st.failed) {
      showToast('有 ' + st.failed + ' 部作品元数据未补齐，先按已有数据预览', 'warning');
    }
    return scApi('/rename/preview-batch', {
      source_type: d.source_type,
      drive: d.drive || '',
      source_id: d.source_id || '0',
      source_path: d.source_path,
      category: d.category || 'tv',
      plan_token: SC.rnPlanToken || '',
      items: scItemsPayload(ready)
    });
  }).then(function (res) {
    if (SC.rnSeq !== seq || !res) return;
    SC.rnPlanToken = res.plan_token || SC.rnPlanToken;
    SC.rnPreview = res.items || [];
    SC.rnDup = res.duplicates || [];
    // 服务端会 safe_name 处理：把清洗后的名字写回草稿，界面保持一致
    (res.items || []).forEach(function (x, i) {
      if (!ready[i] || !ready[i].folder_name) return;
      if (x && x.folder_name) ready[i].folder_name = x.folder_name;
    });
    SC.rnItems = scRenameItems();
    SC.rnData = {ok: true};
    SC.rnLoading = false;
    renderRenameTrees();
    scUpdateRenameStart();
  }).catch(function (e) {
    if (SC.rnSeq !== seq) return;
    SC.rnLoading = false;
    SC.rnItems = null;
    SC.rnDup = [];
    showToast('整理预览失败：' + e.message, 'danger');
    renderRenameTrees();
    scUpdateRenameStart();
  });
}

function scStartTask(sel) {
  var d = SC.draft;
  var ready = sel.filter(scIsReady);
  var name = (d.source_path || '').split('/').filter(Boolean).pop() || '刮削';
  scApi('/tasks', {
    name: name,
    source_type: d.source_type,
    drive: d.drive || '',
    source_id: d.source_id || '0',
    source_path: d.source_path,
    kind: d.category === 'movie' ? 'movie' : (d.category === 'mixed' ? 'mixed' : 'tv'),
    category: d.category,
    overwrite: true,
    include_thumb: true,
    auto_rename: !!d.auto_rename,
    plan_token: d.auto_rename ? (SC.rnPlanToken || '') : '',
    items: scItemsPayload(ready)
  }).then(function (res) {
    SC.taskId = res.id;
    SC.prog = null;
    scRememberRun(res.id);
    // 进入第 5 步不删草稿：只有点「重建任务」或在上一步更换目录/类别时才清
    SC.phase = 'running';
    SC.step = 5;
    SC.run = null;
    SC.runOpen = {};
    SC.runSeasonOpen = {};
    SC.runLogs = false;
  SC.logTab = 'all';
  SC.logPage = 1;
  SC.logData = null;
    renderScrapeRunning();
    ensureScrapePoll();
    loadScrapeRunning();
  }).catch(function (e) {
    showToast('创建刮削失败：' + e.message, 'danger');
  });
}

function ensureScrapePoll() {
  if (SC.pollTimer) return;
  SC.pollTimer = setInterval(function () {
    var m = $('scrapeModal');
    if (!m || !m.classList.contains('active') || SC.phase !== 'running' || !SC.taskId) {
      clearScrapePoll();
      return;
    }
    loadScrapeRunning();
  }, 3000);
}

function clearScrapePoll() {
  if (SC.pollTimer) { clearInterval(SC.pollTimer); SC.pollTimer = null; }
  scStopLogPoll();
}

var SC_LOG_TABS = [['all', '全部'], ['ok', '成功'], ['fail', '失败']];

function scLogPanelHtml() {
  var d = SC.logData || {logs: [], total: 0, page: 1, pages: 1, counts: {}};
  var counts = d.counts || {};
  // 只认后端逐条标记的 resolved：某个文件真正生成成功才把对应失败日志变绿，
  // 不再因为作品整体完成就把该作品所有旧失败日志一起变绿。
  var fixed = {};
  var tabs = SC_LOG_TABS.map(function (t) {
    var n = counts[t[0]] != null ? counts[t[0]] : 0;
    return '<button type="button" class="sc-log-tab' + (SC.logTab === t[0] ? ' on' : '')
      + '" data-logtab="' + t[0] + '">' + t[1] + ' <i>' + n + '</i></button>';
  }).join('');
  var rows = (d.logs || []).map(function (l) {
    var resolved = l.resolved || fixed[l.item_id];
    return '<div class="sc-run-log ' + scEsc(l.level || '')
      + (resolved ? ' resolved' : '') + '">'
      + '<span class="t">' + scEsc(new Date((l.ts || 0) * 1000).toLocaleTimeString()) + '</span>'
      + '<span class="m">' + scEsc(l.message || '') + '</span></div>';
  }).join('') || '<div class="sc-empty" style="padding:20px 0">暂无日志</div>';
  return '<div class="sc-run-logs" id="scRunLogs">'
    + '<div class="sc-log-head">' + tabs
    + '<span class="grow"></span>'
    + '<span class="pinfo">第 ' + (d.page || 1) + '/' + (d.pages || 1) + ' 页 · 共 '
    + (d.total || 0) + ' 条</span>'
    + '<button type="button" class="btn sm" id="scLogPrev"' + ((d.page || 1) <= 1 ? ' disabled' : '') + '>上一页</button>'
    + '<input type="number" class="sc-log-page" id="scLogPage" min="1" max="' + (d.pages || 1) + '" value="' + (d.page || 1) + '" title="输入页码后跳转">'
    + '<button type="button" class="btn sm" id="scLogGo">跳转</button>'
    + '<button type="button" class="btn sm" id="scLogNext"' + ((d.page || 1) >= (d.pages || 1) ? ' disabled' : '') + '>下一页</button>'
    + '</div><div class="sc-log-list">' + rows + '</div></div>';
}

function scBindLogPanel() {
  document.querySelectorAll('#scrapeBody [data-logtab]').forEach(function (b) {
    b.onclick = function (e) {
      e.stopPropagation();
      SC.logTab = b.getAttribute('data-logtab');
      SC.logPage = 1;
      SC.logFollow = true;
      loadScrapeLogs();
    };
  });
  var prev = $('scLogPrev'), next = $('scLogNext');
  if (prev) prev.onclick = function () {
    SC.logFollow = false;
    if (SC.logPage > 1) { SC.logPage--; loadScrapeLogs(); }
  };
  if (next) next.onclick = function () {
    SC.logFollow = false;
    SC.logPage++;
    loadScrapeLogs();
  };
  var pageInput = $('scLogPage');
  function goLogPage() {
    if (!pageInput) return;
    var pages = (SC.logData && SC.logData.pages) || 1;
    var want = parseInt(pageInput.value, 10) || 1;
    want = Math.max(1, Math.min(want, pages));
    SC.logPage = want;
    SC.logFollow = false;
    loadScrapeLogs();
  }
  if ($('scLogGo')) $('scLogGo').onclick = goLogPage;
  if (pageInput) {
    pageInput.onkeydown = function (e) {
      if (e.key === 'Enter') { e.preventDefault(); goLogPage(); }
    };
  }
  var list = document.querySelector('#scRunLogs .sc-log-list');
  if (list) {
    list.onscroll = function () {
      var near = (list.scrollHeight - list.scrollTop - list.clientHeight < 40);
      var pages = (SC.logData && SC.logData.pages) || 1;
      var atLast = (SC.logPage || 1) >= pages;
      // 只有已经在最后一页、且滚到底部时才恢复跟随/自动翻页；
      // 在中间页滚到底部保持当前页，不能把人拽回最后一页。
      if (!near) SC.logFollow = false;
      else if (atLast) SC.logFollow = true;
    };
  }
  if (SC.logFollow) scLogScrollBottom();
}

function scLogScrollBottom() {
  var list = document.querySelector('#scRunLogs .sc-log-list');
  if (list) list.scrollTop = list.scrollHeight;
}

function scStopLogPoll() {
  if (SC.logTimer) { clearInterval(SC.logTimer); SC.logTimer = null; }
}

function scStartLogPoll() {
  scStopLogPoll();
  if (!SC.runLogs || !SC.taskId) return;
  SC.logTimer = setInterval(function () {
    var m = $('scrapeModal');
    if (!m || !m.classList.contains('active') || !SC.runLogs || !SC.taskId) {
      scStopLogPoll();
      return;
    }
    loadScrapeLogs(true);
  }, 100);
}

function loadScrapeLogs(auto) {
  if (!SC.taskId) return;
  if (auto && !SC.logFollow) return;   // 手动滚动/翻页后暂停自动刷新
  var kind = SC.logTab || 'all';
  var page = (auto && SC.logFollow) ? 999999 : (SC.logPage || 1);
  scApi('/tasks/' + SC.taskId + '/logs?kind=' + kind + '&page=' + page + '&size=50')
    .then(function (d) {
      if (!d) return;
      var old = SC.logData || {};
      var oldLast = (old.logs && old.logs.length)
        ? (old.logs[old.logs.length - 1].id || 0) : 0;
      var newLogs = d.logs || [];
      var newLast = newLogs.length ? (newLogs[newLogs.length - 1].id || 0) : 0;
      var changed = !SC.logData || d.total !== old.total
        || newLast !== oldLast || d.page !== old.page;
      SC.logData = d;
      if (d.page) SC.logPage = d.page;
      if (!SC.runLogs) return;
      if (auto && !SC.logFollow) return;
      if (auto && !changed) return;
      var box = $('scRunLogs');
      if (!box) { renderScrapeRunning(); return; }
      var wrap = box.parentNode;
      var tmp = document.createElement('div');
      tmp.innerHTML = scLogPanelHtml();
      wrap.replaceChild(tmp.firstChild, box);
      scBindLogPanel();
      if (!auto && (d.page || 1) >= (d.pages || 1)) SC.logFollow = true;
      if (SC.logFollow) scLogScrollBottom();
    })
    .catch(function () {});
}

/* ---------- 整理 ---------- */
function openScrapeRename(itemId) {
  SC.renameItemId = itemId;
  SC.renameActions = [];
  SC.renameChecked = {};
  $('scrapeRenameTitle').textContent = '整理预览';
  $('scrapeRenameBody').innerHTML = '<div class="sc-empty">正在计算…</div>';
  $('scrapeRenameFoot').innerHTML = '';
  $('scrapeRenameModal').classList.add('active');
  if (typeof bringFloatFront === 'function') bringFloatFront($('scrapeRenameModal'));
  scApi('/items/' + itemId + '/rename/preview', {}).then(function (d) {
    SC.renameActions = d.actions || [];
    SC.renameActions.forEach(function (a, i) { SC.renameChecked[i] = !a.conflict; });
    renderScrapeRename(d.summary || {});
  }).catch(function (e) {
    $('scrapeRenameBody').innerHTML = '<div class="sc-empty" style="color:#cf1322">预览失败：' + scEsc(e.message) + '</div>';
  });
}

function renderScrapeRename(summary) {
  var body = $('scrapeRenameBody'), foot = $('scrapeRenameFoot');
  var opWord = {mkdir: '新建', rename: '改名', move: '移动', rmdir: '删空目录'};
  var rows = SC.renameActions.map(function (a, i) {
    var checked = SC.renameChecked[i] ? ' checked' : '';
    return '<div class="sc-rename-row ' + (a.conflict ? 'conflict' : '') + '">'
      + '<input type="checkbox" data-i="' + i + '"' + checked + (a.conflict ? ' disabled' : '') + '>'
      + '<span class="idx">' + (i + 1) + '</span>'
      + '<span class="op">' + (opWord[a.action] || a.action) + '</span>'
      + '<span class="paths">'
      + (a.src ? '<span class="old">' + scEsc(scRelPath(a.src)) + '</span><span class="arrow">→</span>' : '')
      + '<span class="new">' + scEsc(a.dst ? scRelPath(a.dst) : '—') + '</span>'
      + (a.conflict ? '<div class="err">' + scEsc(a.reason || '冲突') + '</div>' : '')
      + '</span></div>';
  }).join('');
  body.innerHTML = '<div class="sc-list" style="flex:1;padding:10px 14px">'
    + (rows || '<div class="sc-empty">当前目录已经符合模板，不需要整理</div>') + '</div>'
    + '<div class="sc-rename-sum">共 ' + (SC.renameActions.length || 0) + ' 项'
    + (summary.conflict ? ('，<b>' + summary.conflict + ' 项冲突已跳过</b>') : '')
    + '；整理只改文件夹/文件/元数据名，不改视频内容</div>';
  foot.innerHTML = '<button class="btn" id="scRenameCancel">取消</button>'
    + '<button class="btn primary" id="scRenameGo">执行整理</button>';
  $('scRenameCancel').onclick = function () {
    $('scrapeRenameModal').classList.remove('active');
  };
  body.querySelectorAll('input[type=checkbox][data-i]').forEach(function (cb) {
    cb.onchange = function () {
      SC.renameChecked[parseInt(cb.getAttribute('data-i'), 10)] = cb.checked;
    };
  });
  $('scRenameGo').onclick = function () {
    var skip = [];
    SC.renameActions.forEach(function (a, i) { if (!SC.renameChecked[i]) skip.push(i); });
    if (skip.length === SC.renameActions.length) { showToast('没有勾选任何项', 'warning'); return; }
    $('scRenameGo').disabled = true;
    scApi('/items/' + SC.renameItemId + '/rename/apply', {skip: skip}).then(function (r) {
      showToast('整理完成：成功 ' + r.done + '，失败 ' + r.failed + '，跳过 ' + r.skipped,
        r.failed ? 'warning' : 'success');
      $('scrapeRenameModal').classList.remove('active');
    }).catch(function (e) {
      showToast('整理失败：' + e.message, 'danger');
    }).then(function () { $('scRenameGo').disabled = false; });
  };
}

function scRelPath(p) {
  var base = (SC.draft && SC.draft.source_path) || '';
  p = String(p || '');
  if (base && p.indexOf(base) === 0) return p.slice(base.length).replace(/^\/+/, '');
  return p;
}

/* ---------- 模板 ---------- */
var SC_TPL_ALL_FIELDS = [
  {key: '-', label: '连字符', raw: ' - '},
  {key: '(', label: '(', insert: '('},
  {key: ')', label: ')', insert: ')'},
  {key: 'S', label: 'S', insert: 'S'},
  {key: 'E', label: 'E', insert: 'E'},
  {key: '{title}', label: '电影名', insert: '电影名'},
  {key: '{title}', label: '剧集名', insert: '剧集名'},
  {key: '{title}', label: '节目名', insert: '节目名'},
  {key: '{originalTitle}', label: '原始标题'},
  {key: '{year}', label: '年份'},
  {key: '{season:02}', label: '季号'},
  {key: '{episode:02}', label: '集号'},
  {key: '{episodeTitle}', label: '集名称'},
  {key: '{quality}', label: '画质'},
  {key: '{codec}', label: '编码'},
  {key: '{variant}', label: '语种'},
  {key: '{date}', label: '时间', varietyOnly: true}
];
var SC_TPL_RE = /\{([A-Za-z]+)(?::([^}]+))?\}/g;

function scTplFieldLabel(key, isTv, tplKey) {
  var isVariety = String(tplKey || '').indexOf('variety') === 0;
  if (key === '{title}') {
    if (isVariety) return '节目名';
    return isTv ? '剧集名' : '电影名';
  }
  if (key === '{episode:02}' && isVariety) return '期号';
  var f = SC_TPL_ALL_FIELDS.filter(function (x) { return x.key === key; })[0];
  return f ? f.label : key;
}

var SC_TPL_LITERAL_RE = /([ \t]*-[ \t]*|\(|\)|（|）|[SE])/g;

function scTplSplitText(text, base) {
  var out = [], last = 0, m;
  var re = new RegExp(SC_TPL_LITERAL_RE.source, 'g');
  while ((m = re.exec(text))) {
    // 不用后行断言（旧 Safari 解析期直接报错）：S/E 前后是字母数字时按普通文本处理
    if ((m[0] === 'S' || m[0] === 'E')) {
      var _b = text.charAt(m.index - 1), _a = text.charAt(re.lastIndex);
      if (/[A-Za-z0-9]/.test(_b) || /[A-Za-z0-9]/.test(_a)) continue;
    }
    if (m.index > last) out.push({type: 'text', text: text.slice(last, m.index)});
    out.push({type: 'literal', label: m[0].indexOf('-') >= 0 ? '连字符' : m[0],
              start: base + m.index, end: base + re.lastIndex, text: m[0]});
    last = re.lastIndex;
  }
  if (last < text.length) out.push({type: 'text', text: text.slice(last)});
  return out;
}

function scTplTokens(tpl, isTv, tplKey) {
  var out = [], last = 0, m;
  var re = new RegExp(SC_TPL_RE.source, 'g');
  while ((m = re.exec(tpl))) {
    if (m.index > last) {
      out = out.concat(scTplSplitText(tpl.slice(last, m.index), last));
    }
    out.push({type: 'field', key: m[0], label: scTplFieldLabel(m[0], isTv, tplKey),
              start: m.index, end: re.lastIndex});
    last = re.lastIndex;
  }
  if (last < tpl.length) out = out.concat(scTplSplitText(tpl.slice(last), last));
  return out;
}

function scTplToText(tpl, isTv, tplKey) {
  var t = String(tpl || '');
  t = t.split('{ext}').join('').replace(/[.\s]+$/, '');
  ['{title}', '{originalTitle}', '{year}', '{season:02}', '{episode:02}',
   '{episodeTitle}', '{quality}', '{codec}', '{date}'].forEach(function (k) {
    t = t.split(k).join(scTplFieldLabel(k, isTv, tplKey));
  });
  return t;
}

function scTplSample(tpl, isTv, tplKey) {
  var t = scTplToText(tpl, isTv, tplKey);
  t = t.split('电影名').join('示例电影');
  t = t.split('剧集名').join('示例剧集');
  t = t.split('节目名').join('示例综艺');
  t = t.split('期号').join('01');
  t = t.split('原始标题').join('Original');
  t = t.split('年份').join('2024');
  t = t.split('季号').join('01');
  t = t.split('集号').join('01');
  t = t.split('集名称').join('示例集名');
  t = t.split('画质').join('1080p');
  t = t.split('编码').join('H.264');
  t = t.split('时间').join('2026-09-01');
  return t;
}

function scTplEditorHtml(key) {
  var isTv = !!(SC.tplIsTv || {})[key];
  var tpl = (SC.tplValues || {})[key] || '';
  var toks = scTplTokens(tpl, isTv, key);
  var inner = toks.map(function (t) {
    if (t.type === 'text') {
      return '<span class="sc-tpl-text">' + scEsc(t.text) + '</span>';
    }
    return '<span class="sc-tpl-chip-in' + (t.type === 'literal' ? ' sc-tpl-literal' : '')
      + '" data-start="' + t.start + '" data-end="' + t.end + '">'
      + scEsc(t.label) + '</span>';
  }).join('');
  if (!inner) inner = '<span class="sc-tpl-empty">点击下方字段添加</span>';
  return inner + '<button type="button" class="sc-tpl-x" data-x="' + key + '" title="清空">×</button>';
}

function scTplRow(key, label) {
  return '<div class="sc-tpl-row"><label>' + scEsc(label) + '</label>'
    + '<div class="sc-tpl-editor" data-key="' + key + '">'
    + scTplEditorHtml(key) + '</div></div>';
}

function setTplFocus(key) {
  SC.tplFocusKey = key;
  document.querySelectorAll('#scrapeTplBody .sc-tpl-editor').forEach(function (e) {
    e.classList.toggle('active', e.getAttribute('data-key') === key);
  });
  var allowDate = key === 'variety_episode';
  document.querySelectorAll('#scrapeTplBody .sc-tpl-chip[data-variety-only]').forEach(function (btn) {
    btn.disabled = !allowDate;
    btn.style.display = allowDate ? '' : 'none';
    btn.title = allowDate ? '' : '仅可用于综艺集文件';
  });
}

function bindTplEditor(ed) {
  var key = ed.getAttribute('data-key');
  ed.onclick = function () { setTplFocus(key); };
  ed.querySelectorAll('.sc-tpl-chip-in').forEach(function (chip) {
    chip.onclick = function (ev) {
      ev.stopPropagation();
      var t = (SC.tplValues[key] || '');
      var a = parseInt(chip.getAttribute('data-start'), 10);
      var b = parseInt(chip.getAttribute('data-end'), 10);
      t = t.slice(0, a) + t.slice(b);
      t = t.replace(/\s{2,}/g, ' ').replace(/\(\s*\)/g, '')
        .replace(/^[\s.]+|[\s.]+$/g, '');
      SC.tplValues[key] = t;
      renderTplEditor(key);
      setTplFocus(key);
      scTplPreview();
    };
  });
  var x = ed.querySelector('.sc-tpl-x');
  if (x) {
    x.onclick = function (ev) {
      ev.stopPropagation();
      SC.tplValues[key] = '';
      renderTplEditor(key);
      setTplFocus(key);
      scTplPreview();
    };
  }
}

function renderTplEditor(key) {
  var ed = document.querySelector('.sc-tpl-editor[data-key="' + key + '"]');
  if (!ed) return;
  ed.innerHTML = scTplEditorHtml(key);
  bindTplEditor(ed);
}

function scTplAppend(text) {
  var key = SC.tplFocusKey || 'movie_folder';
  SC.tplValues[key] = (SC.tplValues[key] || '') + text;
  renderTplEditor(key);
  setTplFocus(key);
  scTplPreview();
}

function scTplPreview() {
  var box = $('scTplPreview');
  if (!box) return;
  var v = SC.tplValues || {};
  function join(parts) {
    return parts.filter(function (x) { return String(x || '').trim(); }).join('/');
  }
  var movie = join(['保存目录',
    scTplSample(v.movie_folder, false) || '示例电影',
    scTplSample(v.movie_file, false) || '示例电影']);
  var tv = join(['保存目录',
    scTplSample(v.tv_folder, true) || '示例剧集',
    scTplSample(v.season_folder, true),
    scTplSample(v.episode_file, true) || '示例剧集 - S01E01 - 示例集名']);
  var variety = join(['保存目录',
    scTplSample(v.variety_folder, true, 'variety_folder') || '示例综艺',
    scTplSample(v.season_folder, true),
    scTplSample(v.variety_episode, true, 'variety_episode') || '示例综艺 - 第01期']);
  box.innerHTML = '<div class="sc-tpl-prev-block"><b>电影示例</b><div>'
    + scEsc(movie + '.MP4') + '</div></div>'
    + '<div class="sc-tpl-prev-block"><b>剧集示例</b><div>'
    + scEsc(tv + '.MP4') + '</div></div>'
    + '<div class="sc-tpl-prev-block"><b>综艺示例</b><div>'
    + scEsc(variety + '.MP4') + '</div></div>';
}

function openScrapeTemplates() {
  SC.tplFocusKey = 'movie_folder';
  SC.tplValues = {};
  SC.tplIsTv = {
    movie_folder: false, movie_file: false,
    tv_folder: true, season_folder: true, episode_file: true,
    variety_folder: true, variety_episode: true
  };
  $('scrapeTplBody').innerHTML = '<div class="sc-empty">加载中…</div>';
  $('scrapeTplModal').classList.add('active');
  if (typeof bringFloatFront === 'function') bringFloatFront($('scrapeTplModal'));
  scApi('/rename/templates').then(function (d) {
    var t = d.templates || {};
    SC.tplValues = {
      movie_folder: t.movie_folder || '',
      movie_file: t.movie_file || '',
      tv_folder: t.tv_folder || '',
      season_folder: t.season_folder || '',
      episode_file: t.episode_file || '',
      variety_folder: t.variety_folder || '',
      variety_episode: t.variety_episode || ''
    };
    $('scrapeTplBody').innerHTML = ''
      + scTplRow('movie_folder', '电影文件夹')
      + scTplRow('movie_file', '电影文件')
      + scTplRow('tv_folder', '剧集文件夹')
      + scTplRow('season_folder', '季文件夹')
      + scTplRow('episode_file', '集文件')
      + scTplRow('variety_folder', '综艺文件夹')
      + scTplRow('variety_episode', '综艺集文件')
      + '<div class="sc-tpl-help"><div>可用字段（点一下插入到当前模板）：</div>'
      + '<div class="sc-tpl-fields">'
      + SC_TPL_ALL_FIELDS.map(function (f) {
          return '<button type="button" class="sc-tpl-chip" data-insert="'
            + scEsc(f.raw != null ? f.raw : f.key) + '"' + (f.varietyOnly ? ' data-variety-only="1"' : '')
            + '>' + f.label + '</button>';
        }).join('')
      + '</div>'
      + '<div class="sc-tpl-preview" id="scTplPreview"></div></div>';
    document.querySelectorAll('#scrapeTplBody .sc-tpl-editor').forEach(bindTplEditor);
    setTplFocus(SC.tplFocusKey || 'movie_folder');
    document.querySelectorAll('.sc-tpl-chip').forEach(function (btn) {
      btn.onclick = function () {
        if(btn.disabled) return;
        if(btn.getAttribute('data-variety-only') && SC.tplFocusKey !== 'variety_episode'){
          showToast('「时间」字段只能添加到综艺集文件模板', 'warning');
          return;
        }
        scTplAppend(btn.getAttribute('data-insert') || btn.textContent || '');
      };
    });
    scTplPreview();
  }).catch(function (e) {
    $('scrapeTplBody').innerHTML = '<div class="sc-empty" style="color:#cf1322">读取模板失败：'
      + scEsc(e.message) + '</div>';
  });
}

function saveScrapeTemplates() {
  var patch = {};
  Object.keys(SC.tplValues || {}).forEach(function (k) {
    patch[k] = SC.tplValues[k] || '';
  });
  scApi('/rename/templates', patch, 'PUT').then(function () {
    showToast('模板已保存', 'success');
    $('scrapeTplModal').classList.remove('active');
    if (typeof window.trOnScrapeTemplatesSaved === 'function') {
      window.trOnScrapeTemplatesSaved();
    }
  }).catch(function (e) { showToast('保存失败：' + e.message, 'danger'); });
}

function loadScrapeAccounts() {
  fetch('api/accounts?fast=1', {cache: 'no-store'})
    .then(function (r) { return r.json(); })
    .then(function (d) {
      SC.accounts = (d.accounts || []).filter(function (a) { return a.likely; });
      if (!SC.draft.drive && SC.accounts.length) SC.draft.drive = SC.accounts[0].id;
      if (SC.step === 1 && SC.phase === 'wizard') renderScrape();
    })
    .catch(function () {});
}

/* ---------- 初始化 ---------- */
(function () {
  renderScrapeFab();
  var save = $('scrapeTplSave');
  if (save) save.onclick = saveScrapeTemplates;
  ['scrapeRenameModal', 'scrapeTplModal'].forEach(function (id) {
    var el = $(id);
    if (!el) return;
    var btn = el.querySelector('.modal-x');
    if (btn) btn.onclick = function () { el.classList.remove('active'); };
  });
  window.openScrapeCenter = openScrapeCenter;
  window.closeScrapeCenter = closeScrapeCenter;
})();

/* ---------- 第 5 步：刮削（运行页） ---------- */
var SC_RUN_ITEM_KINDS = [['tvshow-nfo', 'NFO'], ['movie-nfo', 'NFO'],
                         ['poster', '海报'], ['fanart', '背景图']];
var SC_RUN_SEASON_KINDS = [['season-nfo', '季NFO'], ['season-poster', '季海报']];
var SC_RUN_EP_KINDS = [['episode-nfo', 'NFO'], ['thumb', '缩略图']];

function scSetHeadStatus(text, cls) {
  var el = $('scrapeHeadStatus');
  if (!el) return;
  if (!text) { el.style.display = 'none'; el.textContent = ''; el.className = 'sc-head-badge'; return; }
  el.style.display = '';
  el.textContent = text;
  el.className = 'sc-head-badge ' + (cls || '');
}

function scTaskKindLabel(t) {
  var k = String((t && (t.category || t.kind)) || '');
  if (k === 'movie') return '电影任务';
  if (k === 'mixed') return '混合任务';
  if (k === 'variety') return '综艺任务';
  if (k === 'tv' || k === 'anime') return '剧集任务';
  return '刮削任务';
}

function scRunHasFailures(t) {
  if (!t) return false;
  if (int0(t.items_failed) > 0) return true;
  var items = (SC.run && SC.run.items) || [];
  if (items.some(function (it) { return int0(it.failed) > 0 || it.status === 'failed'; })) return true;
  // 整理阶段有视频没搬走（重名/失败）也算失败，老任务也能点重试
  var ren = (SC.run && SC.run.renames) || {};
  return Object.keys(ren).some(function (k) { return int0(ren[k] && ren[k].bad) > 0; });
}

function int0(v) { return parseInt(v, 10) || 0; }

function scRunStatusText(st) {
  return {pending: '待开始', running: '进行中', paused: '已暂停',
          done: '已完成', failed: '失败', cancelled: '已取消'}[st] || st || '';
}

function scRunStatusCls(st) {
  if (st === 'running') return 'on';
  if (st === 'done') return 'ok';
  if (st === 'failed' || st === 'cancelled') return 'bad';
  if (st === 'paused') return 'warn';
  return '';
}

function scRunAgg(files) {
  var map = {};
  (files || []).forEach(function (f) {
    var it = map[f.item_id] || (map[f.item_id] = {item: {}, seasons: {}, eps: {}});
    var s = parseInt(f.season, 10);
    var e = parseInt(f.episode, 10);
    if (isNaN(s)) s = 0;
    if (isNaN(e)) e = 0;
    var tgt;
    if (s < 0) tgt = it.item;
    else if (!e) tgt = it.seasons[s] || (it.seasons[s] = {});
    else tgt = it.eps[s + ':' + e] || (it.eps[s + ':' + e] = {});
    tgt[f.kind] = (tgt[f.kind] === 'failed' || f.status === 'failed')
      ? 'failed' : 'ok';
  });
  return map;
}

function scRunCell(val, bad) {
  return '<span class="c' + (bad ? ' bad' : '') + '">'
    + (val === undefined || val === null || val === '' ? '' : val) + '</span>';
}

function scRunFileState(rec, kind) {
  var st = rec && rec[kind];
  if (!st) return '';
  return st === 'failed' ? '✗' : 1;
}

function scRunSeasonRecord(aggItem, item, seasonNo) {
  if (!aggItem) return {};
  if (aggItem.seasons[seasonNo]) return aggItem.seasons[seasonNo];
  // 篇章类作品的季号被映射成 TMDB 季号：只有一季时直接取那一组
  if ((item.seasons || []).length === 1) {
    var keys = Object.keys(aggItem.seasons);
    if (keys.length === 1) return aggItem.seasons[keys[0]];
  }
  return {};
}

function scRunEpRecord(aggItem, item, seasonNo, epNo) {
  if (!aggItem) return {};
  var hit = aggItem.eps[seasonNo + ':' + epNo];
  if (hit) return hit;
  if ((item.seasons || []).length === 1) {
    for (var k in aggItem.eps) {
      if (k.split(':')[1] === String(epNo)) return aggItem.eps[k];
    }
  }
  return {};
}

function scRunEpCounts(aggItem, item, seasonNo) {
  var nfo = 0, thumb = 0, nfoBad = false, thumbBad = false;
  (item.seasons || []).forEach(function (s) {
    var no = parseInt(s.season, 10) || 0;
    if (seasonNo !== undefined && no !== seasonNo) return;
    (s.episodes || []).forEach(function (e) {
      var rec = scRunEpRecord(aggItem, item, no, parseInt(e.episode, 10) || 0);
      if (rec['episode-nfo']) { nfo++; if (rec['episode-nfo'] === 'failed') nfoBad = true; }
      if (rec['thumb']) { thumb++; if (rec['thumb'] === 'failed') thumbBad = true; }
    });
  });
  return {nfo: nfo, thumb: thumb, nfoBad: nfoBad, thumbBad: thumbBad};
}

function scRunSeasonCounts(aggItem, item) {
  var nfo = 0, poster = 0, bad = false;
  (item.seasons || []).forEach(function (s) {
    var no = parseInt(s.season, 10) || 0;
    var rec = scRunSeasonRecord(aggItem, item, no);
    if (rec['season-nfo']) { nfo++; if (rec['season-nfo'] === 'failed') bad = true; }
    if (rec['season-poster']) { poster++; if (rec['season-poster'] === 'failed') bad = true; }
  });
  return {nfo: nfo, poster: poster, bad: bad};
}

function scRunIsMovie() {
  var items = ((SC.run && SC.run.items) || []).filter(function (it) {
    return !!it.tmdb_id || it.match_status === 'manual';
  });
  if (!items.length) return false;
  return items.every(function (it) { return it.kind === 'movie'; });
}

function scRunHeadRow() {
  var movieOnly = scRunIsMovie();
  var h = '<div class="sc-run-rowgrid head' + (movieOnly ? ' movie' : '') + '">'
    + '<span class="nm">名称</span>'
    + '<span class="c">NFO</span><span class="c">海报</span><span class="c">背景图</span>';
  if (!movieOnly) {
    h += '<span class="c">季NFO</span><span class="c">季海报</span><span class="c">集NFO</span>';
  }
  h += '<span class="c">缩略图</span><span class="c">整理</span><span class="c">状态</span>'
    + '</div>';
  return h;
}

function scRunTreeHtml() {
  var run = SC.run || {};
  // 只显示已匹配（或手动元信息）的作品；其余本来就会被跳过，不占列表
  var items = (run.items || []).filter(function (it) {
    return !!it.tmdb_id || it.match_status === 'manual';
  });
  var agg = scRunAgg(run.files || []);
  var ren = run.renames || {};
  var movieOnly = scRunIsMovie();
  var html = scRunHeadRow();
  var rowIdx = 0;
  function altCls() { return (rowIdx++ % 2) ? ' alt' : ''; }
  items.forEach(function (it) {
    var a = agg[it.id] || {item: {}, seasons: {}, eps: {}};
    var open = !!SC.runOpen[it.id];
    var isMovie = it.kind === 'movie';
    var r = ren[it.id] || {};
    var renText = '', renBad = false;
    if (r.done || r.skipped || r.failed || r.bad) {
      var bits = [];
      if (r.done) bits.push('成功 ' + r.done);
      if (r.failed) bits.push('失败 ' + r.failed);
      else if (r.bad) bits.push('失败 ' + r.bad);
      if (r.skipped && !r.bad) bits.push('跳过 ' + r.skipped);
      renText = bits.join(' · ');
      renBad = !!(r.failed || r.bad);
    }
    var cnt = isMovie ? { nfo: 0, thumb: 0, nfoBad: false, thumbBad: false }
      : scRunEpCounts(a, it);
    var scnt = isMovie ? { nfo: 0, poster: 0, bad: false }
      : scRunSeasonCounts(a, it);
    var effStatus = (it.status === 'failed' || renBad) ? 'failed' : it.status;
    html += '<div class="sc-run-rowgrid item' + (movieOnly ? ' movie' : '')
      + (effStatus === 'failed' ? ' row-bad' : '') + altCls()
      + '" data-run-item="' + it.id + '">'
      + '<span class="nm"><i class="ico">' + (open ? '▾' : '▸') + '</i>'
      + '<span class="txt">' + scEsc(it.name || '') + '</span></span>'
      + scRunCell(scRunFileState(a.item, 'tvshow-nfo') || scRunFileState(a.item, 'movie-nfo'))
      + scRunCell(scRunFileState(a.item, 'poster'))
      + scRunCell(scRunFileState(a.item, 'fanart'));
    if (!movieOnly) {
      html += scRunCell(isMovie ? '' : (scnt.nfo || ''), isMovie ? false : scnt.bad)
        + scRunCell(isMovie ? '' : (scnt.poster || ''), isMovie ? false : scnt.bad)
        + scRunCell(isMovie ? '' : (cnt.nfo || ''), isMovie ? false : cnt.nfoBad);
    }
    html += scRunCell(isMovie ? '' : (cnt.thumb || ''), isMovie ? false : cnt.thumbBad)
      + scRunCell(scEsc(renText), renBad)
      + scRunCell(scEsc(effStatus === 'skipped' ? '已跳过' : scRunStatusText(effStatus)))
      + '</div>';
    if (!open) return;
    html += '<div class="sc-run-sub">'
      + '<div class="sc-run-path" title="' + scEsc(it.path || '') + '">' + scEsc(it.path || '') + '</div>';
    if (effStatus === 'failed' && (it.error || renBad)) {
      html += '<div class="sc-run-err">'
        + scEsc(it.error || '整理未完成：有视频未搬走（重名/目标已存在），请手动修正后点「重试」')
        + '</div>';
    }
    if (isMovie) {
      var movieFiles = [];
      (it.seasons || []).forEach(function (s) {
        (s.episodes || []).forEach(function (e) {
          if (e && e.name) movieFiles.push(e.name);
        });
      });
      movieFiles.forEach(function (f) {
        html += '<div class="sc-run-file" title="' + scEsc(f) + '">视频：' + scEsc(f) + '</div>';
      });
    } else {
    (it.seasons || []).forEach(function (s) {
      var no = parseInt(s.season, 10) || 0;
      var key = it.id + ':' + no;
      var sopen = !!SC.runSeasonOpen[key];
      var recs = scRunSeasonRecord(a, it, no);
      var scnt = scRunEpCounts(a, it, no);
      html += '<div class="sc-run-rowgrid season' + altCls() + '" data-run-season="' + key + '">'
        + '<span class="nm"><i class="ico">' + (sopen ? '▾' : '▸') + '</i>'
        + '<span class="txt">第 ' + no + ' 季</span></span>'
        + scRunCell('') + scRunCell('') + scRunCell('')
        + scRunCell(scRunFileState(recs, 'season-nfo'))
        + scRunCell(scRunFileState(recs, 'season-poster'))
        + scRunCell(scnt.nfo || '', scnt.nfoBad)
        + scRunCell(scnt.thumb || '', scnt.thumbBad)
        + scRunCell('')
        + scRunCell((s.episodes || []).length + ' 集')
        + '</div>';
      if (!sopen) return;
      (s.episodes || []).forEach(function (e) {
        var epNo = parseInt(e.episode, 10) || 0;
        var erec = scRunEpRecord(a, it, no, epNo);
        html += '<div class="sc-run-rowgrid ep' + altCls() + '">'
          + '<span class="nm"><span class="no">E' + (epNo < 10 ? '0' + epNo : epNo) + '</span>'
          + '<span class="txt" title="' + scEsc(e.name || '') + '">'
          + scEsc(e.name || '') + '</span></span>'
          + scRunCell('') + scRunCell('') + scRunCell('')
          + scRunCell('') + scRunCell('')
          + scRunCell(scRunFileState(erec, 'episode-nfo'), erec['episode-nfo'] === 'failed')
          + scRunCell(scRunFileState(erec, 'thumb'), erec['thumb'] === 'failed')
          + scRunCell('') + scRunCell('')
          + '</div>';
      });
    });
    }
    html += '</div>';
  });
  if (!items.length) html = '<div class="sc-empty">'
    + (SC.run ? '还没有作品' : '加载中…') + '</div>';
  return html;
}

function renderScrapeRunning() {
  var body = $('scrapeBody');
  if (!body) return;
  var prevTree = $('scRunTree');
  var prevTop = prevTree ? prevTree.scrollTop : 0;
  var t = (SC.run && SC.run.task) || {};
  var status = t.status || 'pending';
  scSetHeadStatus(scRunStatusText(status), scRunStatusCls(status));
  body.innerHTML = '<div class="sc-steps-row">'
    + scSteps()
    + '<button class="btn danger sc-run-new" id="scRunNew">重建任务</button>'
    + '<span class="sc-row-gap"></span>'
    + '<div class="sc-run-btns">'
    + '<button class="btn" id="scRunToggle"' + (['running', 'pending', 'paused'].indexOf(status) >= 0 ? '' : ' style="display:none"') + '>'
    + (status === 'paused' ? '开始' : '暂停') + '</button>'
    + '<button class="btn" id="scRunRetry"' + (scRunHasFailures(t) && ['done', 'failed', 'cancelled'].indexOf(status) >= 0 ? '' : ' style="display:none"') + '>重试</button>'
    + '</div></div>'
    + '<div class="sc-run">'
    + '<div class="sc-runprog">'
    +   '<div class="sc-runprog-bar"><i id="scProgBar" style="width:0%"></i></div>'
    +   '<div class="sc-runprog-text">'
    +     '<span class="kind" id="scProgKind">' + scEsc(scTaskKindLabel(t)) + '：</span>'
    +     '<span class="txt" id="scProgText"></span>'
    +     '<span class="pct" id="scProgPct">0 / 0 · 0%</span>'
    +   '</div>'
    + '</div>'
    + '<div class="sc-run-tree" id="scRunTree">' + scRunTreeHtml() + '</div>'
    + (SC.runLogs ? scLogPanelHtml() : '')
    + '</div>';
  var newTree = $('scRunTree');
  if (newTree) newTree.scrollTop = prevTop;
  scFoot('<div class="sc-foot-left">'
    + '<button class="btn" id="scRunLogBtn">' + (SC.runLogs ? '收起日志' : '查看日志') + '</button>'
    + '</div>'
    + '<button class="btn primary" id="scRunBg" style="margin-left:auto">后台运行</button>');

  var newBtn = $('scRunNew');
  if (newBtn) newBtn.onclick = function () {
    confirmAction('重建任务会删除当前任务并清空记录（不删除已生成的元信息文件）。确定吗？',
      {title: '重建任务', okText: '删除并重建', okCls: 'danger'}).then(function (ok) {
      if (!ok) return;
      scApi('/tasks/' + SC.taskId, undefined, 'DELETE').then(function () {
        scForgetRun();
        SC.taskId = 0;
        SC.phase = 'wizard';
        SC.step = 1;
        resetScrape(true);
        renderScrape();
      }).catch(function (e) { showToast('删除失败：' + e.message, 'danger'); });
    });
  };
  var bg = $('scRunBg');
  if (bg) bg.onclick = closeScrapeCenter;
  var toggle = $('scRunToggle');
  if (toggle) toggle.onclick = function () {
    var st = (SC.run && SC.run.task && SC.run.task.status) || '';
    if (st === 'paused') {
      // 恢复：先乐观更新状态，再拉数据并重启 150ms 进度轮询
      scApi('/tasks/' + SC.taskId + '/resume', {}).then(function () {
        if (SC.run && SC.run.task) SC.run.task.status = 'running';
        SC.prog = null;
        scUpdateRunButtons('running');
        scSetHeadStatus('进行中', 'on');
        var txt = $('scProgText');
        if (txt) txt.textContent = '继续执行…';
        ensureScrapePoll();
        scStartLivePoll();
        setTimeout(loadScrapeRunning, 300);
      }).catch(function (e) { showToast('继续失败：' + e.message, 'danger'); });
    } else {
      // 暂停：先乐观切换按钮，接口失败再回滚，避免等轮询才变「开始」
      if (SC.run && SC.run.task) SC.run.task.status = 'paused';
      scUpdateRunButtons('paused');
      toggle.disabled = true;
      var ptxt = $('scProgText');
      if (ptxt) ptxt.textContent = '正在暂停…';
      scApi('/tasks/' + SC.taskId + '/pause', {}).then(function () {
        showToast('已暂停，已完成的不回滚', 'success');
        setTimeout(loadScrapeRunning, 300);
      }).catch(function (e) {
        if (SC.run && SC.run.task) SC.run.task.status = 'running';
        scUpdateRunButtons('running');
        showToast('暂停失败：' + e.message, 'danger');
      });
    }
  };
  var retry = $('scRunRetry');
  if (retry) retry.onclick = function () {
    scApi('/tasks/' + SC.taskId + '/retry', {}).then(function (r) {
      showToast('已重置 ' + (r.items || 0) + ' 个作品，重新开始', 'success');
      if (SC.run && SC.run.task) SC.run.task.status = 'running';
      SC.prog = null;
      scUpdateRunButtons('running');
      ensureScrapePoll();
      scStartLivePoll();
      setTimeout(loadScrapeRunning, 300);
    }).catch(function (e) { showToast('重试失败：' + e.message, 'danger'); });
  };
  var logBtn = $('scRunLogBtn');
  if (logBtn) logBtn.onclick = function () {
    SC.runLogs = !SC.runLogs;
    if (SC.runLogs) {
      SC.logPage = 1;
      SC.logFollow = true;
      SC.logLastKey = '';
    } else {
      scStopLogPoll();
    }
    renderScrapeRunning();
    if (SC.runLogs) { loadScrapeLogs(true); scStartLogPoll(); }
  };
  bindRunTree();
  scStartLivePoll();
  scPaintProgress(SC.prog);
}

var SC_LIVE_MS = 150;

function scPaintProgress(p) {
  if (!p) return;
  var bar = $('scProgBar');
  var pct = $('scProgPct');
  var txt = $('scProgText');
  if (!bar || !pct || !txt) return;
  var percent = (p.total ? (p.done * 100 / p.total) : (p.percent || 0));
  bar.style.width = Math.max(0, Math.min(100, percent)).toFixed(1) + '%';
  bar.className = (!p.running && p.finished && !p.failed) ? 'ok'
    : (p.failed ? 'bad' : '');
  var pc = (p.percent != null ? Number(p.percent) : percent);
  if (isNaN(pc)) pc = 0;
  // 固定宽度的百分比区只放「已完成/总数 · 百分比」，避免数字变化导致元素宽度跳动
  pct.textContent = (p.done || 0) + ' / ' + (p.total || 0)
    + ' · ' + pc.toFixed(1) + '%';
  var line = (p.text || '') + (p.failed ? (' · 失败 ' + p.failed) : '');
  txt.textContent = line;
  txt.title = line;
}

function scStopLivePoll() {
  if (SC.liveTimer) { clearInterval(SC.liveTimer); SC.liveTimer = null; }
}

function scStartLivePoll() {
  scStopLivePoll();
  var _m = $('scrapeModal');
  if (!SC.taskId || !_m || !_m.classList.contains('active')) return;
  SC.liveTimer = setInterval(function () {
    var mm = $('scrapeModal');
    if (!SC.taskId || !mm || !mm.classList.contains('active')) {
      scStopLivePoll(); return;
    }
    fetch('api/scrape/tasks/' + SC.taskId + '/live', {cache: 'no-store'})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        SC.prog = d.progress || null;
        if (SC.phase !== 'running') { scStopLivePoll(); return; }
        scPaintProgress(SC.prog);
        if (SC.prog && SC.prog.finished) {
          scStopLivePoll();
          setTimeout(loadScrapeRunning, 400);
        }
      })
      .catch(function () {});
  }, SC_LIVE_MS);
}

function bindRunTree() {
  document.querySelectorAll('#scrapeBody [data-run-item]').forEach(function (el) {
    el.onclick = function (ev) {
      ev.stopPropagation();
      var id = el.getAttribute('data-run-item');
      SC.runOpen[id] = !SC.runOpen[id];
      scUpdateRunView();
    };
  });
  document.querySelectorAll('#scrapeBody [data-run-season]').forEach(function (el) {
    el.onclick = function (ev) {
      ev.stopPropagation();
      var key = el.getAttribute('data-run-season');
      SC.runSeasonOpen[key] = !SC.runSeasonOpen[key];
      SC.runOpen[key.split(':')[0]] = true;
      scUpdateRunView();
    };
  });
}

function scUpdateRunButtons(status) {
  var t = (SC.run && SC.run.task) || {};
  var toggle = $('scRunToggle');
  if (toggle) {
    var running = ['running', 'pending'].indexOf(status) >= 0;
    var paused = status === 'paused';
    toggle.style.display = (running || paused) ? '' : 'none';
    toggle.textContent = paused ? '开始' : '暂停';
    toggle.disabled = false;
  }
  var retry = $('scRunRetry');
  if (retry) {
    retry.style.display = (scRunHasFailures(t) && ['done', 'failed', 'cancelled'].indexOf(status) >= 0) ? '' : 'none';
  }
  var lb = $('scRunLogBtn');
  if (lb) lb.textContent = SC.runLogs ? '收起日志' : '查看日志';
  scSetHeadStatus(scRunStatusText(status), scRunStatusCls(status));
}

function scUpdateRunView() {
  var t = (SC.run && SC.run.task) || {};
  var status = t.status || 'pending';
  // 结构还没建（首次进入 / 从别的页面切过来）→ 整页渲染
  if (!$('scRunTree') || !document.querySelector('.sc-runprog')) {
    renderScrapeRunning();
    return;
  }
  var tree = $('scRunTree');
  var keep = tree ? tree.scrollTop : 0;
  if (tree) tree.innerHTML = scRunTreeHtml();
  if (tree) tree.scrollTop = keep;
  bindRunTree();
  scUpdateRunButtons(status);
  var _rm = $('scrapeModal');
  if (['running', 'pending'].indexOf(status) >= 0 && !SC.liveTimer
      && _rm && _rm.classList.contains('active')) {
    scStartLivePoll();
  }
  var kindEl = $('scProgKind');
  if (kindEl) kindEl.textContent = scTaskKindLabel(t) + '：';
  scPaintProgress(SC.prog);
  if (SC.runLogs && !SC.logTimer) scStartLogPoll();
}

function loadScrapeRunning() {
  if (!SC.taskId) return;
  scApi('/tasks/' + SC.taskId).then(function (d) {
    SC.run = {task: d.task || {}, items: d.items || [],
              files: d.files || [], renames: d.renames || {}};
    SC.task = d.task || {};
    SC.items = d.items || [];
    if (SC.phase !== 'running') return;
    var m = $('scrapeModal');
    if (!m || !m.classList.contains('active')) {
      // 弹窗已关闭：不能因为这条迟到响应把 150ms 直播轮询重新启动
      scStopLivePoll();
      clearScrapePoll();
      return;
    }
    scUpdateRunView();
    // 已结束的任务不用继续轮询
    if (['done', 'failed', 'cancelled'].indexOf((d.task || {}).status) >= 0) {
      clearScrapePoll();
    }
  }).catch(function () {});
}

function renderScrapeResult() {
  renderScrapeRunning();
}
