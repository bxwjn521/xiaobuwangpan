/* 首页网盘卡片：长按拖动排序（独立模块，不改 home.js） */
(function(){
  'use strict';

  var ORDER_API = 'api/home/block_order';

  /* ---------- 保存顺序到服务器 ---------- */
  function saveOrder(ids){
    fetch(ORDER_API, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({order: ids})
    }).catch(function(){});
  }

  /* ---------- FLIP 动画 ---------- */
  var FLIP_DUR = 450;   // ms，卡片顺移时长

  function flip(host, mutate){
    var cards = Array.prototype.slice.call(host.querySelectorAll('.block'));
    var first = cards.map(function(c){
      var r = c.getBoundingClientRect();
      return {el: c, left: r.left, top: r.top};
    });
    mutate();
    first.forEach(function(f){
      var el = f.el;
      if(!el.isConnected || el.classList.contains('dragging')) return;
      if(el === dragEl) return;
      var r = el.getBoundingClientRect();
      var dx = f.left - r.left;
      var dy = f.top - r.top;
      if(!dx && !dy) return;
      el.style.transition = 'none';
      el.style.transform = 'translate(' + dx + 'px,' + dy + 'px)';
      requestAnimationFrame(function(){
        requestAnimationFrame(function(){
          el.style.transition = 'transform .45s cubic-bezier(.32,.72,.28,1)';
          el.style.transform = '';
        });
      });
    });
  }

  /* ---------- 拖动 ---------- */
  var pressTimer = null, dragEl = null, ghost = null, ph = null;
  var sx = 0, sy = 0, gdx = 0, gdy = 0, active = false;

  function clearPress(){ if(pressTimer){ clearTimeout(pressTimer); pressTimer = null; } }

  function ghostParent(){
    try{
      if(document.documentElement.classList.contains('mobile-page') &&
         window.matchMedia('(pointer: coarse) and (orientation: portrait)').matches){
        return document.documentElement;
      }
    }catch(e){}
    return document.body;
  }

  function startDrag(el, ev){
    active = true; dragEl = el;
    /* 卡片稍后会被移出 DOM 再插回；清掉入场动画，避免重新插入时 .block 的 fadeUp
       整个重播（after 模式 + animation-delay），导致松手落点空白一两秒 */
    el.style.animation = 'none';
    var r = el.getBoundingClientRect();
    gdx = ev.clientX - r.left;
    gdy = ev.clientY - r.top;

    ph = document.createElement('div');
    ph.className = 'block-placeholder';
    ph.style.width = r.width + 'px';
    ph.style.height = r.height + 'px';

    ghost = el.cloneNode(true);
    ghost.className = el.className.replace('dragging','') + ' block-ghost';
    ghost.style.width = r.width + 'px';
    ghost.style.height = r.height + 'px';
    ghost.style.left = r.left + 'px';
    ghost.style.top = r.top + 'px';
    ghostParent().appendChild(ghost);

    document.body.classList.add('is-block-dragging');
    // 原卡片移出布局、占位块顶上它的位置 → 后面的卡片立刻前补一位（带过渡）
    var host = el.parentNode;
    host._dragHost = host;
    flip(host, function(){
      host.insertBefore(ph, el);
      if(el.parentNode) el.parentNode.removeChild(el);
      el.classList.add('dragging');
    });
    if(ev.cancelable) ev.preventDefault();
  }

  function endDrag(){
    if(!dragEl){ active = false; return; }
    var el = dragEl;
    var host = document.getElementById('blocks');
    var phEl = ph;
    var near = null;

    if(phEl && phEl.parentNode){
      host = phEl.parentNode;
      near = phEl.nextSibling;
    }

    // 1) 先清样式（它当前不在 DOM 里，改样式安全）
    el.classList.remove('dragging');
    el.style.opacity = '';
    el.style.transform = '';
    el.style.transition = 'none';

    // 2) 插回占位块的位置
    if(host){
      if(phEl && phEl.parentNode === host){
        host.insertBefore(el, phEl);
      } else {
        host.appendChild(el);
      }
    }

    // 3) 移除幽灵与占位块
    if(ghost && ghost.parentNode) ghost.parentNode.removeChild(ghost);
    if(phEl && phEl.parentNode) phEl.parentNode.removeChild(phEl);

    document.body.classList.remove('is-block-dragging');
    ghost = null; ph = null; active = false; dragEl = null;

    // 4) 落位微动画
    requestAnimationFrame(function(){
      el.style.transition = 'transform .45s cubic-bezier(.32,.72,.28,1)';
      el.style.transform = '';
      setTimeout(function(){ el.style.transition = ''; el.style.transform = ''; }, 480);
    });

    // 5) 保存顺序
    var ids = [];
    if(host) host.querySelectorAll('.block').forEach(function(x){
      if(x.dataset.blockId) ids.push(x.dataset.blockId);
    });
    saveOrder(ids);

    el._justDragged = true;
    setTimeout(function(){ el._justDragged = false; }, 350);
  }

  function bind(host){
    if(host._bdBound) return;
    host._bdBound = true;

    host.addEventListener('pointerdown', function(ev){
      var el = ev.target.closest && ev.target.closest('.block');
      if(!el) return;
      if(ev.target.closest('.block-gear')) return;
      if(ev.pointerType === 'mouse' && ev.button !== 0) return;
      sx = ev.clientX; sy = ev.clientY;
      clearPress();
      pressTimer = setTimeout(function(){
        pressTimer = null;
        startDrag(el, ev);
        // 节点已被移出 DOM，不对其做 pointer capture，改用 document 监听
      }, 420);
    });

    // 拖出网格/标题区时 host 收不到事件，必须挂在 document 上
    document.addEventListener('pointermove', function(ev){
      if(!active && pressTimer){
        if(Math.abs(ev.clientX-sx) > 8 || Math.abs(ev.clientY-sy) > 8) clearPress();
        return;
      }
      if(!active || !dragEl || !ghost) return;
      if(ev.cancelable) ev.preventDefault();

      ghost.style.left = (ev.clientX - gdx) + 'px';
      ghost.style.top  = (ev.clientY - gdy) + 'px';

      if(!ph) return;
      var gcx = ev.clientX - gdx + ghost.offsetWidth / 2;
      var gcy = ev.clientY - gdy + ghost.offsetHeight / 2;

      var cards = Array.prototype.slice.call(host.querySelectorAll('.block:not(.dragging)'));
      var anchor = null;
      for(var i = 0; i < cards.length; i++){
        var c = cards[i];
        var r = c.getBoundingClientRect();
        var cx = r.left + r.width / 2;
        var cy = r.top + r.height / 2;
        var before;
        if(Math.abs(gcy - cy) < r.height * 0.55){
          before = gcx < cx;
        } else {
          before = gcy < cy;
        }
        if(before){ anchor = c; break; }
      }

      if(ph === anchor) return;
      if(anchor === null && ph === host.lastElementChild) return;

      flip(host, function(){ host.insertBefore(ph, anchor); });
    });

    document.addEventListener('pointerup', function(){ clearPress(); endDrag(); });
    document.addEventListener('pointercancel', function(){ clearPress(); endDrag(); });
    host.addEventListener('pointerleave', function(){ if(!active) clearPress(); });

    host.addEventListener('click', function(ev){
      var el = ev.target.closest && ev.target.closest('.block');
      if(el && el._justDragged){
        ev.stopPropagation(); ev.preventDefault();
      }
    }, true);
  }

  /* ---------- 启动：等卡片渲染后绑定拖动 ---------- */
  function boot(){
    var host = document.getElementById('blocks');
    if(!host) return;
    if(!host.querySelector('.block')) return;
    if(host._bdBound) return;
    bind(host);
  }

  var host0 = document.getElementById('blocks');
  if(host0){
    new MutationObserver(boot).observe(host0, {childList: true});
  }

  var tries = 0;
  var t = setInterval(function(){
    tries++;
    boot();
    if(tries > 40) clearInterval(t);
  }, 400);
  boot();
})();
