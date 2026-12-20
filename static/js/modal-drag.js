/* ============================================================
   统一窗口层管理器（桌面 / 手机共用）
   1. 打开顺序 = 层级：后打开的窗口一定在最上面
   2. 点击被遮挡的窗口：只把它提到最上面（这一下不触发内部按钮）
   3. 所有窗口都能按住标题栏拖动，限制至少留一部分在屏幕内
   4. 关闭 / 刷新 / 重新打开：位置全部回到默认居中
   - 弹窗没有遮罩，页面始终保持可点（.modal-mask 只负责居中布局）
   - toast / 悬停提示 / 右键菜单不参与本层管理，固定在最上面
   ============================================================ */
(function(){
  if(window.__modalLayerInit) return;
  window.__modalLayerInit = true;

  var BASE = 3500;      // 窗口层起点（需高于首页浮动按钮 3200，否则浮层会盖住弹窗）
  var STEP = 10;        // 每提一层 +10
  var z = BASE;
  var stack = [];       // 打开顺序：底 → 顶
  var raisedAt = 0;     // 最近一次「点击提层」的时间
  var lastClickWin = null;  // 最近一次点击所在的窗口
  var lastClickAt = 0;

  function isWindow(el){
    if(!el || el.nodeType !== 1 || !el.classList) return false;
    return el.classList.contains('modal-mask') || el.classList.contains('search-overlay')
      || el.classList.contains('caiji-overlay');
  }
  function isOpen(el){
    return !!(el && el.classList && el.classList.contains('active'));
  }
  function nextZ(){ z += STEP; return z; }
  function topWindow(){ return stack.length ? stack[stack.length - 1] : null; }

  /* 置顶窗口（modal-pinned）：点击其他窗口不会把它盖住；新打开的窗口仍可在其上 */
  function pinnedTop(){
    for(var i = stack.length - 1; i >= 0; i--){
      var w = stack[i];
      if(w && isOpen(w) && w.classList && w.classList.contains('modal-pinned')) return w;
    }
    return null;
  }
  function zOf(el){
    var v = parseInt((el && el.style && el.style.zIndex) || '0', 10);
    return isNaN(v) ? 0 : v;
  }

  function resetPos(win){
    if(!win) return;
    win.querySelectorAll('.modal, .caiji-shell').forEach(function(m){
      m.style.position = '';
      m.style.left = '';
      m.style.top = '';
      m.style.right = '';
      m.style.bottom = '';
      m.style.margin = '';
      m.style.transform = '';
    });
  }

  function openWindow(win, parent){
    if(!win) return;
    var i = stack.indexOf(win);
    if(i >= 0) return;                 // 已经在栈里，保持原位
    resetPos(win);                     // 重新打开一律归位
    // 记录父窗口：显式传入优先（右键菜单等不在窗口内打开的子弹窗）；
    // 否则只有「刚点过某个窗口里的按钮，紧接着打开」才认为是它的子窗口；
    // 从页面浮动按钮或程序化打开的窗口不挂父级，避免把所有窗口串成一条链。
    var cur = null;
    if(lastClickWin && Date.now() - lastClickAt < 1500
       && isOpen(lastClickWin) && stack.indexOf(lastClickWin) >= 0){
      cur = lastClickWin;
    }
    win.__modalParent = parent || ((cur && cur !== win) ? cur : null);
    win.style.zIndex = String(nextZ());
    stack.push(win);
  }

  /* 是否还有打开着的后代窗口（子、孙…），沿父链向上查找 */
  function hasOpenChild(win){
    for(var i = 0; i < stack.length; i++){
      var w = stack[i];
      if(!w || w === win || !isOpen(w)) continue;
      var p = w.__modalParent;
      var guard = 0;
      while(p && guard++ < 30){
        if(p === win) return true;
        p = p.__modalParent;
      }
    }
    return false;
  }

  function closeWindow(win){
    if(!win) return;
    var i = stack.indexOf(win);
    if(i >= 0) stack.splice(i, 1);
    resetPos(win);
    win.style.zIndex = '';
    if(lastClickWin === win) lastClickWin = null;
    // 窗口全部关掉后回到起点，避免长期运行 z-index 无限增长顶到菜单/提示层
    if(!stack.length) z = BASE;
  }

  /* 窗口 + 它打开的所有后代（保持原有先后顺序） */
  function subtreeOf(win){
    var out = [win];
    stack.forEach(function(w){
      if(!w || w === win || !isOpen(w)) return;
      var p = w.__modalParent, guard = 0;
      while(p && guard++ < 30){
        if(p === win){ out.push(w); break; }
        p = p.__modalParent;
      }
    });
    out.sort(function(a, b){ return stack.indexOf(a) - stack.indexOf(b); });
    return out;
  }

  function raiseWindow(win, opts){
    if(!win) return;
    // 置顶窗口打开时，层级比它还低的窗口不能被点击提层（避免盖住置顶窗口）
    var pin = pinnedTop();
    if(pin && pin !== win && zOf(win) < zOf(pin)) return;
    var i = stack.indexOf(win);
    if(i < 0){
      // 已打开但尚未登记（同一帧内先加 class 再调 bringFloatFront）
      if(!isOpen(win)) return;
      openWindow(win);
      return;
    }
    // 连同该窗口打开的子/孙窗口一起提到最上层，保持父子顺序：
    // 父窗口可以被提层，但它的子窗口仍然在它上面。
    var group = subtreeOf(win);
    var base = stack.length - group.length;
    var atTop = true;
    for(var k = 0; k < group.length; k++){
      if(stack.indexOf(group[k]) !== base + k){ atTop = false; break; }
    }
    if(atTop) return;
    group.forEach(function(w){
      var idx = stack.indexOf(w);
      if(idx >= 0) stack.splice(idx, 1);
    });
    group.forEach(function(w){
      stack.push(w);
      w.style.zIndex = String(nextZ());
    });
    if(!(opts && opts.silent)) raisedAt = Date.now();
  }

  window.ModalLayer = {
    open: openWindow,
    close: closeWindow,
    raise: raiseWindow,
    top: topWindow
  };

  /* ---------- 打开 / 关闭：跟随 active class ---------- */
  function scanAll(){
    document.querySelectorAll('.modal-mask, .search-overlay, .caiji-overlay').forEach(function(win){
      if(isOpen(win)) openWindow(win);
      else if(stack.indexOf(win) >= 0) closeWindow(win);
    });
  }

  function classHasActive(v){
    return typeof v === 'string' && (' ' + v + ' ').indexOf(' active ') >= 0;
  }

  if(window.MutationObserver){
    new MutationObserver(function(muts){
      // 按元素归组，用 oldValue 还原「开 / 关」的完整先后顺序，
      // 这样同一帧内「先关后开」也能正确触发归位
      var groups = [];
      muts.forEach(function(m){
        if(m.type === 'childList'){
          m.addedNodes.forEach(function(n){
            if(!n || n.nodeType !== 1) return;
            if(isWindow(n) && isOpen(n)) openWindow(n);
            if(n.querySelectorAll){
              n.querySelectorAll('.modal-mask.active, .search-overlay.active, .caiji-overlay.active').forEach(openWindow);
            }
          });
          m.removedNodes.forEach(function(n){
            if(!n || n.nodeType !== 1) return;
            if(isWindow(n)) closeWindow(n);
          });
          return;
        }
        var el = m.target;
        if(!isWindow(el)) return;
        var g = null;
        for(var i = 0; i < groups.length; i++){
          if(groups[i].el === el){ g = groups[i]; break; }
        }
        if(!g){ g = {el: el, recs: []}; groups.push(g); }
        g.recs.push(m);
      });

      groups.forEach(function(g){
        var el = g.el;
        var state = classHasActive(g.recs[0].oldValue);
        for(var i = 0; i < g.recs.length; i++){
          var next = (i + 1 < g.recs.length)
            ? classHasActive(g.recs[i + 1].oldValue)
            : isOpen(el);
          if(next && !state) openWindow(el);
          else if(!next && state) closeWindow(el);
          state = next;
        }
      });
    }).observe(document.body, {
      attributes: true, attributeFilter: ['class'], attributeOldValue: true,
      childList: true, subtree: true
    });
  }
  scanAll();

  /* ---------- 点击提层：被遮挡的窗口，点一下提到最上 ---------- */
  document.addEventListener('pointerdown', function(ev){
    if(ev.button !== undefined && ev.button !== 0) return;
    var modal = ev.target.closest ? ev.target.closest('.modal') : null;
    var shell = ev.target.closest ? ev.target.closest('.search-shell') : null;
    var cShell = ev.target.closest ? ev.target.closest('.caiji-shell') : null;
    var win = modal ? modal.closest('.modal-mask, .search-overlay, .caiji-overlay')
                    : (shell ? shell.closest('.search-overlay')
                             : (cShell ? cShell.closest('.caiji-overlay') : null));
    if(!win || !isOpen(win)){
      // 点在页面空白/浮动按钮上，清掉上一次的窗口点击，避免误挂父级
      lastClickWin = null;
      lastClickAt = 0;
      return;
    }
    lastClickWin = win;
    lastClickAt = Date.now();
    // 置顶窗口打开时，低层窗口既不提层也不拦截点击
    var pin = pinnedTop();
    if(pin && pin !== win && zOf(win) < zOf(pin)) return;
    if(stack.indexOf(win) < 0) openWindow(win);
    if(topWindow() === win) return;
    raiseWindow(win);
    // 这一下只提层，不触发内部按钮
    if(ev.preventDefault) ev.preventDefault();
  }, true);

  document.addEventListener('click', function(ev){
    if(!raisedAt || Date.now() - raisedAt > 700) return;
    raisedAt = 0;
    // 只吞掉「窗口内部」的这一下点击，页面上的浮动按钮/卡片照常响应
    if(!(ev.target.closest && ev.target.closest('.modal-mask, .search-overlay'))) return;
    ev.preventDefault();
    ev.stopPropagation();
  }, true);

  /* ---------- 所有窗口统一按住标题栏拖动 ---------- */
  var drag = null;

  function clamp(modal, left, top){
    var w = modal.offsetWidth || 400;
    var h = modal.offsetHeight || 300;
    var maxL = Math.max(0, window.innerWidth - 80);
    var maxT = Math.max(0, window.innerHeight - 50);
    left = Math.max(-w + 120, Math.min(left, maxL));
    top = Math.max(0, Math.min(top, maxT));
    return {left: left, top: top};
  }

  function apply(modal, left, top){
    var p = clamp(modal, left, top);
    modal.style.position = 'fixed';
    modal.style.margin = '0';
    modal.style.transform = 'none';
    modal.style.left = p.left + 'px';
    modal.style.top = p.top + 'px';
  }

  document.addEventListener('pointerdown', function(ev){
    if(ev.button !== undefined && ev.button !== 0) return;
    var head = ev.target.closest ? ev.target.closest('.modal-head') : null;
    var isCaiji = false;
    if(!head){
      head = ev.target.closest ? ev.target.closest('.caiji-head') : null;
      if(!head) return;
      isCaiji = true;
    }
    if(ev.target.closest && ev.target.closest('button,input,textarea,select,a,[contenteditable="true"]')) return;
    var modal = isCaiji ? head.closest('.caiji-shell') : head.closest('.modal');
    if(!modal) return;
    var win = modal.closest(isCaiji ? '.caiji-overlay' : '.modal-mask, .search-overlay');
    if(win) raiseWindow(win, {silent: true});
    var r = modal.getBoundingClientRect();
    drag = {modal: modal, dx: ev.clientX - r.left, dy: ev.clientY - r.top};
    modal.style.position = 'fixed';
    modal.style.margin = '0';
    modal.style.transform = 'none';
    modal.style.left = r.left + 'px';
    modal.style.top = r.top + 'px';
    try{ head.setPointerCapture(ev.pointerId); }catch(e){}
    if(ev.preventDefault) ev.preventDefault();
  }, {passive: false});

  document.addEventListener('pointermove', function(ev){
    if(!drag) return;
    apply(drag.modal, ev.clientX - drag.dx, ev.clientY - drag.dy);
    if(ev.preventDefault) ev.preventDefault();
  }, {passive: false});

  function endDrag(){ drag = null; }
  document.addEventListener('pointerup', endDrag);
  document.addEventListener('pointercancel', endDrag);

  /* 双击标题栏：立刻归位（额外便利，不影响「关闭/刷新归位」） */
  document.addEventListener('dblclick', function(ev){
    var head = ev.target.closest ? ev.target.closest('.modal-head, .caiji-head') : null;
    if(!head) return;
    if(ev.target.closest && ev.target.closest('button,input,textarea,select,a,[contenteditable="true"]')) return;
    var modal = head.closest('.modal, .caiji-shell');
    if(modal) resetPos(modal.closest('.modal-mask, .search-overlay, .caiji-overlay') || modal.parentNode || modal);
  });

  /* 一次性清掉旧版本保存在本地的弹窗位置 */
  (function clearOldPositions(){
    try{
      if(localStorage.getItem('modal_positions_reset_v2')) return;
      var keys = [];
      for(var i = 0; i < localStorage.length; i++){
        var k = localStorage.key(i);
        if(!k) continue;
        if(k.indexOf('modal_pos_') === 0 || k.indexOf('fm_modal_pos_') === 0 ||
           k === 'task_modal_pos' || k === 'transfer_modal_pos'){
          keys.push(k);
        }
      }
      keys.forEach(function(k){ localStorage.removeItem(k); });
      localStorage.setItem('modal_positions_reset_v2', '1');
    }catch(e){}
  })();

  /* 屏幕尺寸变化：把拖出去的窗口拉回可视范围 */
  window.addEventListener('resize', function(){
    document.querySelectorAll('.modal, .caiji-shell').forEach(function(m){
      if(m.style.position === 'fixed' && m.style.left){
        apply(m, parseFloat(m.style.left) || 0, parseFloat(m.style.top) || 0);
      }
    });
  });
})();
