/* 找剧AI 榜单 / 追剧周表（网盘搜索、视频站搜索共用）
   - 数据来自 /api/catalog（后端代理+缓存）
   - 点击海报：把片名交给调用方，由当前搜索框去搜 */
(function(){
  'use strict';

  var KINDS = [
    {key: 'series', label: '剧集'},
    {key: 'bangumi', label: '番剧'},
    {key: 'anime', label: '动漫'},
    {key: 'movie', label: '电影'},
    {key: 'variety', label: '综艺'}
  ];

  var KIND_CN = {series: '剧集', bangumi: '番剧', movie: '电影',
                 anime: '动漫', variety: '综艺'};

  var GENRES = {
    series: ['偶像','爱情','言情','古装','历史','玄幻','谍战','历险','都市','科幻','军旅','喜剧','武侠','江湖','罪案','青春','家庭','战争','悬疑','穿越','宫廷','神话','商战','警匪','动作','惊悚','剧情','同性','奇幻'],
    movie: ['喜剧','爱情','动作','犯罪','科幻','奇幻','冒险','灾难','恐怖','惊悚','剧情','战争','歌舞','经典','悬疑','动画','同性','网络电影'],
    anime: ['热血','格斗','机战','少女','竞技','科幻','魔幻','爆笑','推理','冒险','恋爱','校园','治愈','泡面','穿越','灵异','耽美','剧场版','其它'],
    variety: ['真人秀','选秀','网综','脱口秀','搞笑','竞技','情感','访谈','演唱会','晚会','其它'],
    short_drama: ['真人剧','漫剧','偶像','爱情','言情','古装','历史','玄幻','谍战','都市','历险','科幻','军旅','喜剧','武侠','江湖','罪案','青春','家庭','战争','悬疑','穿越','宫廷','神话','商战','警匪','动作','惊悚','剧情','同性','奇幻','女性','系统','逆袭','无敌','乡村','古风','赘婿','萌宝','种田','犯罪','年代','志怪','战神','婚姻','现言','宫斗','友情','职场','民国','法律','抗战','时空','反转','仙侠','末世','体育','刑侦','成长','游戏','脑洞','冒险','恐怖','古代','医疗','推理','灾难','搞笑','玄学','轻喜剧','家族','超凡','日常','伦理','重生','经营','温情','横屏','竖屏']
  };

  var AREAS = ['大陆','香港','台湾','日本','韩国','欧美','英国','泰国','其它'];
  var LANGS = ['国语','粤语','英语','韩语','日语','西班牙语','法语','德语','意大利语','泰国语','其它'];
  var YEARS = [
    {key: 'this', label: '今年'},
    {key: 'last', label: '去年'},
    {key: 'older', label: '更早'},
    {key: '90s', label: '90年代'},
    {key: '80s', label: '80年代'},
    {key: 'before80', label: '1980年以前'}
  ];

  var C = {
    built: false,
    host: null,
    onPick: null,
    mode: 'browse',          // browse（来源浏览）| calendar（最近更新周表）
    channel: 'series',
    sort: 'heat_desc',
    genre: '', area: '', language: '', yearKey: '',
    page: 1,
    items: [],
    total: 0,
    hasMore: false,
    loading: false,
    error: '',
    week: 'current',
    weekStart: '',
    weekday: (new Date().getDay() === 0 ? 7 : new Date().getDay()),
    calKind: 'anime',
    days: [],
    calItems: [],
    calTotal: 0,
    calHasMore: false,
    calCursor: '',
    calLoading: false,
    cache: {},
    reqSeq: 0,
    browseSeq: 0,
    calSeq: 0,
    needTmdb: false,
    sources: [],
    source: 'iqiyi',
    sourceFilters: {},
    sourceKinds: {},
    detailCache: {},
    dynGroups: [],
    dyn: {},
    dynCache: {},
    filtersCollapsed: true,
    prefetching: false,
    pending: null
  };

  function esc(s){
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function toast(msg, type){
    if(typeof window.showToast === 'function') window.showToast(msg, type || 'info');
  }

  function api(path, params){
    var q = Object.keys(params).filter(function(k){
      return params[k] !== undefined && params[k] !== null && params[k] !== '';
    }).map(function(k){
      return encodeURIComponent(k) + '=' + encodeURIComponent(params[k]);
    }).join('&');
    var url = 'api/catalog' + path + (q ? ('?' + q) : '');
    var hit = C.cache[url];
    if(hit && Date.now() - hit.t < 300000) return Promise.resolve(hit.d);
    var ctrl = ('AbortController' in window) ? new AbortController() : null;
    var timer = null;
    var init = {cache: 'no-store'};
    if(ctrl){
      init.signal = ctrl.signal;
      timer = setTimeout(function(){ try { ctrl.abort(); } catch(e){} }, 25000);
    }
    function finish(){ if(timer){ clearTimeout(timer); timer = null; } }
    return fetch(url, init).then(function(r){
      finish();
      return r.json().catch(function(){ return {}; }).then(function(d){
        if(!r.ok || !d || !d.ok){
          throw new Error((d && (d.detail || d.error)) || ('HTTP ' + r.status));
        }
        C.cache[url] = {t: Date.now(), d: d};
        return d;
      });
    }).catch(function(e){
      finish();
      if(e && e.name === 'AbortError') throw new Error('榜单加载超时，请重试');
      throw e;
    });
  }

  function yearParams(){
    var y = new Date().getFullYear();
    switch(C.yearKey){
      case 'this': return {year: y};
      case 'last': return {year: y - 1};
      case 'older': return {year_lte: y - 2};
      case '90s': return {year_gte: 1990, year_lte: 1999};
      case '80s': return {year_gte: 1980, year_lte: 1989};
      case 'before80': return {year_lte: 1979};
    }
    return {};
  }

  /* ---------- 数据加载 ---------- */
  function scrollTopNow(){
    var el = C.host && C.host.querySelector ? C.host.querySelector('.cat-scroll') : null;
    return el ? el.scrollTop : 0;
  }
  function restoreScroll(top){
    if(!top) return;
    var el = C.host && C.host.querySelector ? C.host.querySelector('.cat-scroll') : null;
    if(el) el.scrollTop = top;
  }

  function buildListParams(page){
    var params = {
      source: C.source, kind: C.channel, page: page,
      sort: C.sort === 'updated_desc' ? 'new' : 'hot',
      genre: C.genre, area: C.area, language: C.language
    };
    var yp = yearParams();
    Object.keys(yp).forEach(function(k){ params[k] = yp[k]; });
    Object.keys(C.dyn || {}).forEach(function(k){ params[k] = C.dyn[k]; });
    return params;
  }

  function appendItems(items){
    items = items || [];
    var grid = C.host && C.host.querySelector ? C.host.querySelector('.cat-grid') : null;
    if(!grid){ render(); return; }
    if(items.length){
      grid.insertAdjacentHTML('beforeend', items.map(browseCard).join(''));
    }
    var cnt = C.host.querySelector('.cat-tabs-count');
    if(cnt && items.length){
      cnt.textContent = '已加载 ' + C.items.length + ' 部';
    }
    var wrap = C.host.querySelector('.cat-more-wrap');
    if(!wrap){
      var sc = C.host.querySelector('.cat-scroll');
      if(sc){
        sc.insertAdjacentHTML('beforeend', '<div class="cat-more-wrap"></div>');
        wrap = sc.querySelector('.cat-more-wrap');
      }
    }
    if(wrap){
      if(C.loading){
        wrap.innerHTML = '<div class="cat-spinner"></div>';
        wrap.className = 'cat-more-wrap';
      }else if(C.hasMore){
        wrap.innerHTML = '上滑加载更多…';
        wrap.className = 'cat-more-wrap cat-hint';
      }else{
        wrap.innerHTML = '没有更多数据了';
        wrap.className = 'cat-more-wrap cat-end';
      }
    }
    fillUpdates();
    if(typeof setTimeout === 'function'){
      setTimeout(function(){ try{ maybeLoadMore(); }catch(e){} }, 80);
    }
  }

  function prefetchNext(){
    if(!C.hasMore || C.loading || C.prefetching) return;
    if(C.pending && C.pending.page === C.page + 1) return;
    C.prefetching = true;
    var nextPage = C.page + 1;
    var _seq = C.browseSeq;
    api('/list', buildListParams(nextPage)).then(function(d){
      C.prefetching = false;
      if(_seq !== C.browseSeq) return;
      if(!d || !d.ok) return;
      C.pending = {page: nextPage, items: d.items || [],
                   has_more: !!d.has_more, total: d.total || 0};
      // 预取完成后主动尝试追加，避免用户不再滚动时内容停在底部
      if(typeof setTimeout === 'function'){
        setTimeout(function(){ try{ maybeLoadMore(); }catch(e){} }, 0);
      }
    }).catch(function(){ C.prefetching = false; });
  }

  function loadBrowse(reset){
    if(C.loading && !reset) return;
    if(reset){ C.page = 1; C.items = []; C.total = 0; C.hasMore = false; C.pending = null; }
    var keep = reset ? 0 : scrollTopNow();
    var params = buildListParams(C.page);
    var seq = ++C.browseSeq;
    C.loading = true;
    C.error = '';
    if(reset) render();
    restoreScroll(keep);
    api('/list', params).then(function(d){
      if(seq !== C.browseSeq) return;
      C.loading = false;
      C.needTmdb = !!d.need_tmdb;
      var items = d.items || [];
      C.items = reset ? items : C.items.concat(items);
      C.total = d.total || 0;
      C.hasMore = !!d.has_more && !!items.length;
      if(reset){ render(); restoreScroll(keep); }
      else { appendItems(items); }
      prefetchNext();
    }).catch(function(e){
      if(seq !== C.browseSeq) return;
      C.loading = false;
      if(reset){
        C.hasMore = false;
        C.error = e.message || '榜单加载失败';
        render();
        restoreScroll(keep);
      }else{
        // 失败时回退页码，点“重试”才会重新请求同一页，而不是跳过
        C.page = Math.max(1, C.page - 1);
        var wrap = C.host && C.host.querySelector ? C.host.querySelector('.cat-more-wrap') : null;
        if(wrap){
          wrap.className = 'cat-more-wrap';
          wrap.innerHTML = '<button type="button" class="cat-btn" data-retry-more>加载失败，点击重试</button>';
        }
      }
    });
  }

  function loadSummary(){
    // 换周时作废在途的当天请求，避免 summary/day 互相覆盖
    C.daySeq = (C.daySeq || 0) + 1;
    var seq = ++C.calSeq;
    C.calLoading = true;
    render();
    api('/calendar', {mode: 'summary', week: C.week, kind: C.calKind}).then(function(d){
      if(seq !== C.calSeq) return;
      C.calLoading = false;
      C.needTmdb = !!d.need_tmdb;
      C.days = d.days || [];
      C.weekStart = d.week || C.weekStart;
      if(C.needTmdb){ render(); return; }
      var has = C.days.some(function(x){ return Number(x.weekday) === C.weekday; });
      if(!has && C.days.length) C.weekday = Number(C.days[0].weekday) || 1;
      render();
      loadDay(true);
    }).catch(function(e){
      if(seq !== C.calSeq) return;
      C.calLoading = false;
      C.error = e.message || '周表加载失败';
      render();
    });
  }

  function loadDay(reset){
    if(C.calLoading && !reset) return;
    if(reset){ C.calItems = []; C.calCursor = ''; C.calHasMore = false; C.calTotal = 0; }
    var keep = reset ? 0 : scrollTopNow();
    var seq = ++C.daySeq;
    C.calLoading = true;
    C.error = '';
    render();
    restoreScroll(keep);
    api('/calendar', {
      week: C.week, kind: C.calKind, weekday: C.weekday,
      limit: 20, cursor: reset ? '' : C.calCursor
    }).then(function(d){
      if(seq !== C.daySeq) return;
      C.calLoading = false;
      C.needTmdb = !!d.need_tmdb;
      C.calItems = reset ? (d.items || []) : C.calItems.concat(d.items || []);
      C.calTotal = d.total || 0;
      C.calHasMore = !!d.has_more;
      C.calCursor = d.next_cursor || '';
      render();
      restoreScroll(keep);
    }).catch(function(e){
      if(seq !== C.daySeq) return;
      C.calLoading = false;
      C.calHasMore = false;
      C.error = e.message || '周表加载失败';
      render();
      restoreScroll(keep);
    });
  }

  /* ---------- 卡片 ---------- */
  function imgSrc(p){
    if(p && /doubanio\.com/i.test(p)){
      return 'api/catalog/img?url=' + encodeURIComponent(p);
    }
    return p;
  }

  function posterHtml(p, title){
    if(!p) return '<div class="cat-noimg">无海报</div>';
    // 豆瓣图床（doubanio.com）不带 Referer 会返回 418，统一走后端代理
    var rp = /doubanio\.com/i.test(p) ? 'origin' : 'no-referrer';
    return '<img src="' + esc(imgSrc(p)) + '" alt="" loading="lazy" referrerpolicy="' + rp + '" ' +
      'onerror="this.style.display=\'none\';this.parentNode.classList.add(\'noimg\')">' +
      '<div class="cat-noimg" style="display:none">无海报</div>';
  }

  function browseCard(it){
    var meta = [it.year, KIND_CN[it.kind] || '', it.area].filter(Boolean).join(' · ');
    var badge = it.update || it.remarks || '';
    return '<div class="cat-card" data-id="' + esc(it.id) + '" data-kind="' + esc(it.kind) +
      '" data-title="' + esc(it.title) + '" data-year="' + esc(it.year || '') +
      '" data-score="' + esc(it.score || '') + '" data-poster="' + esc(it.poster || '') +
      '" data-update="' + esc(badge) + '" data-overview="' + esc(it.overview || '') +
      '" title="' + esc(it.title) + '">' +
      '<div class="cat-poster">' + posterHtml(it.poster, it.title) +
        (it.playable ? '<span class="cat-play">可播</span>' : '') +
        (badge ? '<span class="cat-badge">' + esc(badge) + '</span>' : '') +
      '</div>' +
      '<div class="cat-name">' + esc(it.title) + '</div>' +
      '<div class="cat-meta">' + esc(meta || '—') + '</div>' +
      (it.score ? '<div class="cat-tag">评分 ' + esc(it.score) + '</div>' : '') +
      (it.intent ? '<div class="cat-tag">' + esc(it.intent) + '</div>' : '') +
      '</div>';
  }

  function calCard(it){
    return '<div class="cat-card" data-id="' + esc(it.id || '') +
      '" data-kind="' + esc(it.kind || 'anime') +
      '" data-title="' + esc(it.title) + '" data-year="' + esc(it.year || '') +
      '" data-poster="' + esc(it.poster || '') +
      '" data-update="' + esc(it.remarks || '') +
      '" data-overview="' + esc(it.sub || '') +
      '" data-csrc="' + esc(it.source || '') +
      '" data-csrc-name="' + esc(it.source_name || '') +
      '" title="' + esc(it.title) + '">' +
      '<div class="cat-poster">' + posterHtml(it.poster, it.title) +
        (it.playable ? '<span class="cat-play">可播</span>' : '') +
        (it.remarks ? '<span class="cat-badge">' + esc(it.remarks) + '</span>' : '') +
      '</div>' +
      '<div class="cat-name">' + esc(it.title) + '</div>' +
      '<div class="cat-meta">' + esc([it.year, KIND_CN[it.kind] || ''].filter(Boolean).join(' · ') || '—') + '</div>' +
      (it.forecast ? '<div class="cat-tag">' + esc(it.forecast) + '</div>' : '') +
      '</div>';
  }

  /* ---------- 榜单视图 ---------- */
  function filterRow(label, kind, values){
    var html = '<div class="cat-frow" data-fkind="' + kind + '">' +
      '<span class="cat-flabel">' + esc(label) + '</span>' +
      '<div class="cat-fvals">' +
      '<button type="button" class="cat-fopt' + (C[kind] ? '' : ' active') + '" data-f="' + kind + '" data-v="">全部</button>';
    values.forEach(function(v){
      var val = typeof v === 'string' ? v : v.key;
      var text = typeof v === 'string' ? v : v.label;
      html += '<button type="button" class="cat-fopt' + (String(C[kind]) === String(val) ? ' active' : '') +
        '" data-f="' + kind + '" data-v="' + esc(val) + '">' + esc(text) + '</button>';
    });
    html += '</div></div>';
    return html;
  }

  function tmdbNeededHtml(){
    return '<div class="cat-state cat-tmdb">' +
      '<div class="cat-tmdb-t">需要配置 TMDB API Key 才能显示榜单</div>' +
      '<div class="cat-tmdb-h">榜单的片名、海报、分类来自 TMDB；请填写你自己的 API Key，配置后自动恢复。</div>' +
      '<button type="button" class="cat-btn" data-tmdb>配置 TMDB</button></div>';
  }

  function loadFilters(){
    var key = C.source + '|' + C.channel;
    if(C.dynCache[key]){
      C.dynGroups = C.dynCache[key];
      C.dyn = {};
      return Promise.resolve();
    }
    return fetch('api/catalog/filters?source=' + encodeURIComponent(C.source) +
                 '&kind=' + encodeURIComponent(C.channel), {cache: 'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(d){
        C.dynCache[key] = (d && d.groups) || [];
        C.dynGroups = C.dynCache[key];
        C.dyn = {};
      })
      .catch(function(){ C.dynGroups = []; C.dyn = {}; });
  }

  function renderBrowseHead(){
    if(C.source === 'tmdb' && C.needTmdb) return '';
    var genreValues = GENRES[C.channel] || [];
    var srcKinds = C.sourceKinds[C.source] || ['series', 'anime', 'movie', 'variety'];
    var kindRow = '<div class="cat-kinds">' + KINDS.filter(function(k){
      return srcKinds.indexOf(k.key) >= 0;
    }).map(function(k){
      return '<button type="button" class="cat-fopt' + (C.channel === k.key ? ' active' : '') +
        '" data-channel="' + k.key + '">' + k.label + '</button>';
    }).join('') + '</div>';
    var fs = C.sourceFilters[C.source] || [];
    var collapsed = !!C.filtersCollapsed;
    var html = '<div class="cat-browse-head' + (collapsed ? ' collapsed' : '') + '">' +
      '<div class="cat-kinds-bar">' + kindRow +
      '<button type="button" class="cat-fold" data-fold' + (collapsed ? '' : '') + '>' +
      (collapsed ? '展开筛选' : '收起筛选') + '</button></div>' +
      '<div class="cat-filters">';
    if(C.dynGroups && C.dynGroups.length){
      html += C.dynGroups.map(function(g){
        var opts = (g.options || []).filter(function(o){ return String(o.value) !== '-1'; });
        var cur = C.dyn[g.key] || '';
        return '<div class="cat-frow"><span class="cat-flabel">' + esc(g.label) + '</span>' +
          '<div class="cat-fvals">' +
          '<button type="button" class="cat-fopt' + (cur ? '' : ' active') +
            '" data-dyn="' + esc(g.key) + '" data-val="">全部</button>' +
          opts.map(function(o){
            return '<button type="button" class="cat-fopt' +
              (String(cur) === String(o.value) ? ' active' : '') +
              '" data-dyn="' + esc(g.key) + '" data-val="' + esc(o.value) + '">' +
              esc(o.label) + '</button>';
          }).join('') +
          '</div></div>';
      }).join('');
    } else {
      if(fs.indexOf('genre') >= 0) html += filterRow('题材', 'genre', genreValues);
      if(fs.indexOf('area') >= 0) html += filterRow('地区', 'area', AREAS);
      if(fs.indexOf('language') >= 0) html += filterRow('语言', 'language', LANGS);
      if(fs.indexOf('year') >= 0) html += filterRow('年份', 'yearKey', YEARS);
    }
    html += '<div class="cat-frow"><span class="cat-flabel">排序</span>' +
        '<div class="cat-fvals">' +
        '<button type="button" class="cat-fopt' + (C.sort === 'heat_desc' ? ' active' : '') + '" data-sort="heat_desc">最热</button>' +
        '<button type="button" class="cat-fopt' + (C.sort === 'updated_desc' ? ' active' : '') + '" data-sort="updated_desc">最新</button>' +
        '</div></div>';
    html += '</div>';
    html += '</div>';
    return html;
  }

  function renderBrowseBody(){
    if(C.source === 'tmdb' && C.needTmdb) return tmdbNeededHtml();
    if(C.loading && !C.items.length){
      return '<div class="cat-state"><div class="cat-spinner"></div>正在加载榜单…</div>';
    }
    if(C.error && !C.items.length){
      return '<div class="cat-state cat-err">' + esc(C.error) +
        '<div style="margin-top:10px"><button type="button" class="cat-btn" data-retry>重试</button></div></div>';
    }
    var html = '';
    if(!C.items.length){
      html += '<div class="cat-state">没有找到符合条件的影片</div>';
      return html;
    }
    html += '<div class="cat-grid">' + C.items.map(browseCard).join('') + '</div>';
    if(C.hasMore){
      html += '<div class="cat-more-wrap cat-hint">上滑加载更多…</div>';
    }else{
      html += '<div class="cat-more-wrap cat-end">没有更多数据了</div>';
    }
    return html;
  }

  /* ---------- 周表视图 ---------- */
  function dateNum(d){
    var m = /^\d{4}-(\d{2})-(\d{2})$/.exec(d || '');
    return m ? (m[2] + '日') : '';
  }

  function weekLabel(){
    if(!C.days.length) return '';
    var a = C.days[0].date || '';
    var b = C.days[C.days.length - 1].date || '';
    function short(s){ var m = /^\d{4}-(\d{2})-(\d{2})$/.exec(s); return m ? (Number(m[1]) + '月' + Number(m[2]) + '日') : s; }
    return short(a) + ' - ' + short(b);
  }

  function ymd(d){
    function p(n){ return n < 10 ? '0' + n : '' + n; }
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }

  function addDaysStr(s, n){
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || '');
    if(!m) return '';
    var d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
    d.setDate(d.getDate() + n);
    return ymd(d);
  }

  function thisWeekStartStr(){
    var d = new Date();
    var day = d.getDay();
    d.setDate(d.getDate() - (day === 0 ? 6 : day - 1));
    return ymd(d);
  }

  function renderCalendarHead(){
    if(!C.days.length) return '';
    var isCurrent = (C.week === 'current' || (C.weekStart && C.weekStart === thisWeekStartStr()));
    var html = '<div class="cat-weekbar">' +
      '<span class="cat-weekrange">' + esc(weekLabel()) + '</span>' +
      '<button type="button" class="cat-btn small" data-week="prev">上一周</button>' +
      '<button type="button" class="cat-btn small' + (isCurrent ? ' active' : '') + '" data-week="current">本周</button>' +
      '<button type="button" class="cat-btn small" data-week="next">下一周</button>' +
      '</div>';

    html += '<div class="cat-days">' + C.days.map(function(d){
      var cnt = (d.totals && (d.totals[C.calKind] || 0)) || 0;
      return '<button type="button" class="cat-day' + (Number(d.weekday) === C.weekday ? ' active' : '') +
        '" data-weekday="' + d.weekday + '">' +
        '<span class="cat-day-name">' + esc(d.label) + '</span>' +
        '<span class="cat-day-date">' + esc(dateNum(d.date)) + '</span>' +
        '<span class="cat-day-cnt">' + cnt + ' 部</span></button>';
    }).join('') + '</div>';

    return '<div class="cat-calhead">' + html + '</div>';
  }

  function renderCalendarBody(){
    if(C.needTmdb) return tmdbNeededHtml();
    if(C.calLoading && !C.days.length){
      return '<div class="cat-state"><div class="cat-spinner"></div>正在加载周表…</div>';
    }
    if(C.error && !C.calItems.length){
      return '<div class="cat-state cat-err">' + esc(C.error) +
        '<div style="margin-top:10px"><button type="button" class="cat-btn" data-retry>重试</button></div></div>';
    }
    if(C.calLoading && !C.calItems.length){
      return '<div class="cat-state"><div class="cat-spinner"></div>正在加载…</div>';
    }
    if(!C.calItems.length){
      return '<div class="cat-state">这一天没有更新记录' +
        '<div class="cat-hint">五个平台今天都没有动漫更新。</div></div>';
    }
    var html = '<div class="cat-grid">' + C.calItems.map(calCard).join('') + '</div>';
    if(C.calLoading){
      html += '<div class="cat-more-wrap"><div class="cat-spinner"></div></div>';
    }else if(C.error){
      html += '<div class="cat-more-wrap cat-err">' + esc(C.error) +
        ' <button type="button" class="cat-btn" data-retry>重试</button></div>';
    }else if(C.calHasMore){
      html += '<div class="cat-more-wrap"><button type="button" class="cat-btn" data-calmore>加载更多</button></div>';
    }
    return html;
  }

  /* ---------- 渲染与事件 ---------- */
  function render(){
    if(!C.host) return;
    var isCal = (C.mode === 'calendar');
    var countHtml = '';
    if(isCal && C.calItems.length){
      countHtml = '<span class="cat-tabs-count">本日共 ' + C.calTotal + ' 部 · 已显示 ' + C.calItems.length + ' 部</span>';
    }else if(!isCal && C.items.length){
      countHtml = '<span class="cat-tabs-count">已加载 ' + C.items.length + ' 部</span>';
    }
    var tabs = '<div class="cat-tabs">' +
      '<button type="button" class="cat-tab' + (C.mode === 'calendar' ? ' active' : '') + '" data-mode="calendar">最近更新</button>' +
      (C.sources.length ? C.sources : [{id: 'iqiyi', name: '爱奇艺'}]).map(function(s){
        return '<button type="button" class="cat-tab' + (C.mode === 'browse' && C.source === s.id ? ' active' : '') +
          '" data-source="' + esc(s.id) + '">' + esc(s.name) + '</button>';
      }).join('') + countHtml + '</div>';
    var head = isCal ? renderCalendarHead() : renderBrowseHead();
    C.host.innerHTML = '<div class="cat-wrap">' + tabs + head +
      '<div class="cat-scroll">' + (isCal ? renderCalendarBody() : renderBrowseBody()) + '</div></div>';
    bindInfiniteScroll();
    if(!isCal) fillUpdates();
  }

  /* 滚动到底部自动加载更多（保留按钮作为兜底） */
  function maybeLoadMore(){
    var sc = C.host && C.host.querySelector ? C.host.querySelector('.cat-scroll') : null;
    if(!sc) return;
    if(sc.scrollHeight - sc.scrollTop - sc.clientHeight > 700) return;
    if(C.mode === 'calendar'){
      if(C.calHasMore && !C.calLoading) loadDay(false);
    }else if(C.hasMore && !C.loading){
      if(C.pending && C.pending.page === C.page + 1){
        C.page = C.pending.page;
        C.hasMore = C.pending.has_more;
        C.total = C.pending.total || C.total;
        var items = C.pending.items || [];
        C.pending = null;
        C.items = C.items.concat(items);
        appendItems(items);
        prefetchNext();
      }else if(C.prefetching){
        // 下一页正在预取，等它回来会自动追加，避免并发请求同一页
        return;
      }else{
        C.page += 1;
        loadBrowse(false);
      }
    }
  }

  function ensureTopBtn(){
    var wrap = C.host && C.host.querySelector ? C.host.querySelector('.cat-wrap') : null;
    if(!wrap) return null;
    var btn = wrap.querySelector('.cat-top');
    if(!btn){
      btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cat-top';
      btn.title = '返回顶部';
      btn.setAttribute('aria-label', '返回顶部');
      btn.innerHTML = '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" '
        + 'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        + 'stroke-linejoin="round" style="transform:rotate(180deg)">'
        + '<path d="M12 3v11"/><path d="M6 9.5l6 6 6-6"/><path d="M5 20h14"/></svg>';
      btn.onclick = function(){
        var sc = C.host && C.host.querySelector ? C.host.querySelector('.cat-scroll') : null;
        if(!sc) return;
        if(sc.scrollTo) sc.scrollTo({top: 0, behavior: 'smooth'});
        else sc.scrollTop = 0;
      };
      wrap.appendChild(btn);
    }
    return btn;
  }

  /* ---------- 作品详情弹窗 ---------- */
  function addBadge(card, text){
    if(!card || !text) return;
    var p = card.querySelector('.cat-poster');
    if(!p || p.querySelector('.cat-badge')) return;
    var b = document.createElement('span');
    b.className = 'cat-badge';
    b.textContent = text;
    p.appendChild(b);
  }

  /* 列表里没有更新信息的卡片，异步到详情页补「更新至N集/完结」 */
  function fillUpdates(){
    if(!C.host) return;
    // 优酷/豆瓣列表没有更新角标，详情页又重且容易触发风控/限流；不在列表
    // 阶段逐张补，避免几十个详情请求把 IP 打限流（点开弹窗时再按需请求）。
    if(C.source === 'youku' || C.source === 'douban') return;
    var cards = C.host.querySelectorAll('.cat-card[data-id]');
    var need = [];
    Array.prototype.forEach.call(cards, function(card){
      var id = card.getAttribute('data-id') || '';
      if(!id || card.querySelector('.cat-badge')) return;
      if(C.detailCache[id]){ addBadge(card, C.detailCache[id]); return; }
      need.push(card);
    });
    if(!need.length) return;
    var i = 0, running = 0;
    function pump(){
      while(running < 3 && i < need.length){
        var card = need[i++];
        var id = card.getAttribute('data-id');
        var kind = card.getAttribute('data-kind') || '';
        var title = card.getAttribute('data-title') || '';
        running++;
        (function(card, id, kind, title){
          fetch('api/catalog/detail?source=' + encodeURIComponent(C.source) +
                '&id=' + encodeURIComponent(id) +
                '&title=' + encodeURIComponent(title) +
                '&kind=' + encodeURIComponent(kind) + '&lite=1',
                {cache: 'no-store'})
            .then(function(r){ return r.json(); })
            .then(function(d){
              if(d && d.ok && d.update){
                C.detailCache[id] = d.update;
                addBadge(card, d.update);
              }
            })
            .catch(function(){})
            .then(function(){ running--; pump(); });
        })(card, id, kind, title);
      }
    }
    pump();
  }

  function setFiltersCollapsed(v){
    if(!C.host) return;
    var head = C.host.querySelector('.cat-browse-head');
    if(!head) return;
    C.filtersCollapsed = !!v;
    head.classList.toggle('collapsed', !!v);
    var btn = head.querySelector('.cat-fold');
    if(btn){
      btn.textContent = v ? '展开筛选' : '收起筛选';
      btn.disabled = false;
      btn.title = v ? '展开筛选' : '收起筛选';
    }
  }

  /* 详情接口与列表更新状态合并：
     - 列表已完结（全N集 / N集全）→ 原样保留，不把「全」改成「共」
     - 列表更新中（更新至N集）→ 保留进度原文案，用详情的总集数补「/ 共T集」
     - 列表没有更新状态 → 才直接用详情返回的文案 */
  function mergeUpdate(base, d){
    base = String(base || '').trim();
    if(!base) return (d && d.update) || '';
    if(/集全|完结|全\s*\d+\s*[集话期章]|^\d+\s*[集话期章]全/.test(base)) return base;
    if(/更新至|更新到|连载/.test(base)){
      if(/共\s*\d+\s*[集话期章]/.test(base) || /全\s*\d+\s*[集话期章]/.test(base)) return base;
      var cur = Number((base.match(/(\d+)/) || [])[1]) || 0;
      var unit = (base.match(/([集话期章])/) || [])[1] || '集';
      // 优先沿用详情文案里的「全N集 / 共N集」，保持与平台官网一致
      var dm = String((d && d.update) || '').match(/(全|共)\s*(\d+)\s*([集话期章])/);
      var total = dm ? Number(dm[2]) : (Number(d && d.total) || 0);
      var word = dm ? dm[1] : '共';
      var tunit = dm ? dm[3] : unit;
      if(total > cur) return base + ' / ' + word + total + tunit;
    }
    return base;
  }

  function openSourceDetail(item){
    var mask = document.getElementById('catDetailMask');
    if(!mask){
      mask = document.createElement('div');
      mask.id = 'catDetailMask';
      mask.className = 'modal-mask';
      mask.innerHTML = '<div class="modal cat-detail">' +
        '<div class="modal-head"><span id="catDetailTitle">详情</span>' +
        '<button type="button" class="modal-x" title="关闭">×</button></div>' +
        '<div class="modal-body" id="catDetailBody"></div>' +
        '<div class="modal-foot">' +
        '<button type="button" class="btn" id="catDetailClose">关闭</button>' +
        '<button type="button" class="btn primary" id="catDetailSearch">搜索资源</button>' +
        '</div></div>';
      document.body.appendChild(mask);
      mask.querySelector('.modal-x').onclick = function(){ mask.classList.remove('active'); };
      mask.querySelector('#catDetailClose').onclick = function(){ mask.classList.remove('active'); };
    }
    var titleEl = document.getElementById('catDetailTitle');
    var bodyEl = document.getElementById('catDetailBody');
    var searchBtn = document.getElementById('catDetailSearch');
    titleEl.textContent = item.title || '详情';
    var srcName = item.sourceName || '';
    function tagsHtml(update, score){
      var tags = [];
      if(KIND_CN[item.kind]) tags.push(KIND_CN[item.kind]);
      if(item.year) tags.push(String(item.year));
      if(srcName) tags.push(srcName);
      if(update) tags.push(update);
      var sc = score || item.score;
      if(sc) tags.push('评分 ' + sc);
      return tags.map(function(t){ return '<span>' + esc(t) + '</span>'; }).join('');
    }
    function render(update, overview, air, score, loading){
      var poster = item.poster
        ? '<img src="' + esc(imgSrc(item.poster)) + '" alt="" referrerpolicy="' +
          (/doubanio\.com/i.test(item.poster) ? 'origin' : 'no-referrer') +
          '" onerror="this.style.display=\'none\'">'
        : '<div class="cat-dt-noimg">无海报</div>';
      bodyEl.innerHTML = '<div class="cat-dt">' +
        '<div class="cat-dt-poster">' + poster + '</div>' +
        '<div class="cat-dt-main">' +
          '<div class="cat-dt-title">' + esc(item.title || '') + '</div>' +
          '<div class="cat-dt-tags">' + tagsHtml(update || item.update, score) + '</div>' +
          (air ? '<div class="cat-dt-air">' + esc(air) + '</div>' : '') +
          '<div class="cat-dt-desc">' +
            esc(overview || (loading ? '正在加载完整简介…' : (item.overview || '暂无简介'))) +
          '</div>' +
        '</div>' +
      '</div>';
    }
    // 详情返回后只更新文字节点，不重建海报/标题，避免弹窗闪一下
    function patch(update, overview, air, score){
      var tagEl = bodyEl.querySelector('.cat-dt-tags');
      if(tagEl) tagEl.innerHTML = tagsHtml(update || item.update, score);
      var desc = bodyEl.querySelector('.cat-dt-desc');
      var airEl = bodyEl.querySelector('.cat-dt-air');
      if(air){
        if(!airEl && desc){
          airEl = document.createElement('div');
          airEl.className = 'cat-dt-air';
          desc.parentNode.insertBefore(airEl, desc);
        }
        if(airEl) airEl.textContent = air;
      }else if(airEl){
        airEl.textContent = '';
      }
      if(desc) desc.textContent = overview || item.overview || '暂无简介';
    }
    var initOv = String(item.overview || '').length >= 60 ? item.overview : '';
    render(item.update, initOv, '', item.score, !initOv);
    mask.classList.add('active');
    searchBtn.onclick = function(){
      mask.classList.remove('active');
      if(C.onPick) C.onPick(item.title);
    };
    mask._detailId = String(item.id || '');
    var q = '?source=' + encodeURIComponent(item.source || '') +
      '&id=' + encodeURIComponent(item.id || '') +
      '&title=' + encodeURIComponent(item.title || '') +
      '&kind=' + encodeURIComponent(item.kind || C.channel) + '&lite=1';
    fetch('api/catalog/detail' + q, {cache: 'no-store'})
      .then(function(r){ return r.text(); })
      .then(function(t){
        if(mask._detailId !== String(item.id || '')) return;
        var d = null;
        try { d = JSON.parse(t); } catch(e){ return; }
        // 详情异步补全：完结文案保持列表原样；连载文案在进度后补总集数，
        // 例如「更新至第6集」→「更新至第6集 / 共26集」。
        if(d && d.ok){
          var upd = mergeUpdate(item.update, d);
          // 简介优先用详情返回的完整版：列表里往往只有一句短文案
          var ov = d.overview || item.overview || '';
          var air = d.air_info || '';
          var score = d.score || item.score || '';
          patch(upd, ov, air, score);
        }
      })
      .catch(function(){
        var desc = bodyEl.querySelector('.cat-dt-desc');
        if(desc) desc.textContent = item.overview || '暂无简介';
      });
  }

  function bindInfiniteScroll(){
    var sc = C.host && C.host.querySelector ? C.host.querySelector('.cat-scroll') : null;
    if(!sc) return;
    var btn = ensureTopBtn();
    if(btn) btn.classList.toggle('show', sc.scrollTop > 240);
    if(sc.scrollTop > 60) setFiltersCollapsed(true);
    sc.addEventListener('scroll', function(){
      maybeLoadMore();
      if(btn) btn.classList.toggle('show', sc.scrollTop > 240);
      if(sc.scrollTop > 60) setFiltersCollapsed(true);
    }, {passive: true});
    maybeLoadMore();
  }

  function bindHost(){
    if(!C.host || C.host.__catBound) return;
    C.host.__catBound = true;
    C.host.addEventListener('click', function(ev){
      var t = ev.target;
      var tmdbBtn = t.closest && t.closest('[data-tmdb]');
      if(tmdbBtn){
        if(typeof window.openTmdbModal === 'function') window.openTmdbModal();
        else toast('请到主页设置里填写 TMDB API Key', 'warning');
        return;
      }
      var modeBtn = t.closest && t.closest('[data-mode]');
      if(modeBtn){
        C.mode = 'calendar';
        C.error = '';
        render();
        if(!C.days.length) loadSummary();
        return;
      }
      var srcBtn = t.closest && t.closest('[data-source]');
      if(srcBtn){
        var sid = srcBtn.getAttribute('data-source');
        if(sid !== C.source || C.mode !== 'browse'){
          C.mode = 'browse';
          C.source = sid;
          var srcKs = C.sourceKinds[sid] || ['series', 'anime', 'movie', 'variety'];
          if(srcKs.indexOf(C.channel) < 0) C.channel = srcKs[0] || 'series';
          C.page = 1;
          C.items = [];
          C.hasMore = false;
          C.pending = null;
          C.sort = 'heat_desc';
          C.genre = '';
          C.area = '';
          C.language = '';
          C.yearKey = '';
          C.filtersCollapsed = true;
          C.error = '';
          render();
          loadFilters().then(function(){ render(); loadBrowse(true); });
        }
        return;
      }
      var foldBtn = t.closest && t.closest('[data-fold]');
      if(foldBtn){
        setFiltersCollapsed(!C.filtersCollapsed);
        return;
      }
      var dynBtn = t.closest && t.closest('[data-dyn]');
      if(dynBtn){
        var dk = dynBtn.getAttribute('data-dyn');
        var dv = dynBtn.getAttribute('data-val') || '';
        if(dv) C.dyn[dk] = dv;
        else delete C.dyn[dk];
        C.page = 1;
        render();
        loadBrowse(true);
        return;
      }
      var chBtn = t.closest && t.closest('[data-channel]');
      if(chBtn){
        var ch = chBtn.getAttribute('data-channel');
        if(ch !== C.channel || C.mode !== 'browse'){
          C.mode = 'browse';
          C.channel = ch;
          C.filtersCollapsed = true;
          C.genre = '';
          C.page = 1;
          C.items = [];
          C.hasMore = false;
          C.pending = null;
          C.error = '';
          render();
          loadFilters().then(function(){ render(); loadBrowse(true); });
        }
        return;
      }
      var f = t.closest && t.closest('[data-f]');
      if(f){
        var key = f.getAttribute('data-f');
        C[key] = f.getAttribute('data-v') || '';
        render();
        loadBrowse(true);
        return;
      }
      var s = t.closest && t.closest('[data-sort]');
      if(s){
        C.sort = s.getAttribute('data-sort') || 'heat_desc';
        render();
        loadBrowse(true);
        return;
      }
      var soon = t.closest && t.closest('[data-soon]');
      if(soon){ toast('该筛选暂未开放，请选择其他条件', 'warning'); return; }
      var retryMore = t.closest && t.closest('[data-retry-more]');
      if(retryMore){
        if(C.loading) return;       // 双击重试会跳页
        C.page += 1; loadBrowse(false); return;
      }
      var next = t.closest && t.closest('[data-next]');
      if(next){
        if(C.loading) return;
        C.page += 1; loadBrowse(false); return;
      }
      var retry = t.closest && t.closest('[data-retry]');
      if(retry){
        C.error = '';
        if(C.mode === 'calendar'){ if(C.days.length) loadDay(true); else loadSummary(); }
        else loadBrowse(true);
        return;
      }
      var wk = t.closest && t.closest('[data-week]');
      if(wk){
        var act = wk.getAttribute('data-week');
        if(act === 'current'){
          C.week = 'current';
        }else{
          // 连续点上一周/下一周时，基准必须是上一次选择后的 C.week，
          // 用服务端返回的 weekStart 会导致第二次仍从同一周算。
          var base = (C.week && C.week !== 'current')
            ? C.week : (C.weekStart || thisWeekStartStr());
          C.week = addDaysStr(base, act === 'prev' ? -7 : 7);
        }
        C.error = '';
        render();
        loadSummary();
        return;
      }
      var wd = t.closest && t.closest('[data-weekday]');
      if(wd){
        C.weekday = parseInt(wd.getAttribute('data-weekday'), 10) || 1;
        render();
        loadDay(true);
        return;
      }
      var ck = t.closest && t.closest('[data-calkind]');
      if(ck){
        C.calKind = ck.getAttribute('data-calkind') || 'series';
        render();
        loadDay(true);
        return;
      }
      var more = t.closest && t.closest('[data-calmore]');
      if(more){ loadDay(false); return; }
      var card = t.closest && t.closest('.cat-card');
      if(card){
        var title = card.getAttribute('data-title') || '';
        var cid = card.getAttribute('data-id') || '';
        if(cid){
          var srcName = card.getAttribute('data-csrc-name') || '';
          if(!srcName){
            (C.sources || []).forEach(function(s){ if(s.id === C.source) srcName = s.name; });
          }
          var item = {
            id: cid, title: title,
            kind: card.getAttribute('data-kind') || C.channel,
            source: card.getAttribute('data-csrc') || C.source,
            sourceName: srcName,
            year: card.getAttribute('data-year') || '',
            score: card.getAttribute('data-score') || '',
            poster: card.getAttribute('data-poster') || '',
            update: card.getAttribute('data-update') || '',
            overview: card.getAttribute('data-overview') || ''
          };
          openSourceDetail(item);
          return;
        }
        if(title && C.onPick) C.onPick(title);
      }
    });
  }

  function loadSources(retry){
    fetch('api/catalog/sources', {cache: 'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(d){
        if(d && d.sources && d.sources.length){
          C.sources = d.sources.filter(function(x){ return x.ready; });
          C.sourceFilters = {};
          C.sourceKinds = {};
          C.sources.forEach(function(s){
            C.sourceFilters[s.id] = s.filters || [];
            C.sourceKinds[s.id] = s.kinds || null;
          });
          render();
          return;
        }
        if(retry > 0) setTimeout(function(){ loadSources(retry - 1); }, 800);
      })
      .catch(function(){
        if(retry > 0) setTimeout(function(){ loadSources(retry - 1); }, 800);
      });
  }

  window.__catDebug = function(){
    return { sources: (C.sources || []).map(function(s){ return s.id; }),
             items: C.items.length, mode: C.mode, source: C.source,
             host: !!C.host };
  };

  window.CatalogView = {
    mount: function(host, opts){
      C.onPick = (opts && opts.onPick) || null;
      // 宿主没变且列表 DOM 还在时直接返回：保留当前列表和滚动位置。
      // 从搜索框点 X 退出搜索、关闭面板再打开都走这里，避免重新 render
      // 把滚动位置冲回顶部。
      if(C.host === host && host && host.querySelector && host.querySelector('.cat-wrap')){
        return;
      }
      C.host = host;
      bindHost();
      render();
      loadSources(2);
      loadFilters().then(function(){
        render();
        if(C.mode === 'browse' && !C.items.length && !C.loading) loadBrowse(true);
      });
      if(C.mode === 'calendar' && !C.days.length && !C.calLoading) loadSummary();
    },
    reset: function(){
      C.mode = 'browse';
      C.source = 'iqiyi';
      C.channel = 'series';
      C.genre = ''; C.area = ''; C.language = ''; C.yearKey = '';
      C.sort = 'heat_desc';
      C.page = 1; C.items = [];
      C.week = 'current';
      C.weekStart = '';
      C.weekday = (new Date().getDay() === 0 ? 7 : new Date().getDay());
      C.calKind = 'series';
      C.days = []; C.calItems = []; C.calCursor = '';
    },
    reload: function(){
      C.cache = {};
      C.needTmdb = false;
      C.items = []; C.days = []; C.calItems = []; C.calCursor = ''; C.calHasMore = false;
      C.error = '';
      render();
      if(C.mode === 'calendar') loadSummary(); else loadBrowse(true);
    }
  };
})();
