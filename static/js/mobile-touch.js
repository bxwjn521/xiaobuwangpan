/* ============================================================
   手机版触屏手势（仅 /static/m/index.html 加载）
   - 点按：选中（沿用现有 click）
   - 双击：进入文件夹 / 打开搜索结果
   - 长按条目 500ms：右键菜单
   - 长按空白 500ms 后拖动：框选
   页面在 2560 宽的 iframe 内按桌面排版，坐标与桌面一致，不需要旋转换算。
   ============================================================ */
(function(){
  if(window.__mtouchInit) return;
  window.__mtouchInit = true;

  var coarse = window.matchMedia && window.matchMedia('(pointer: coarse)').matches;
  var isTouch = coarse || (navigator.maxTouchPoints || 0) > 0;

  /* 供 home.js 的右键菜单使用 */
  window.__fmMenuPoint = function(x, y){ return {x:x, y:y}; };
  window.__fmViewW = function(){ return window.innerWidth; };
  window.__fmViewH = function(){ return window.innerHeight; };

  function fmList(){
    try{
      if (typeof fmEl === 'function') {
        var el = fmEl('fmList');
        if (el) return el;
      }
    }catch(e){}
    return document.getElementById('fmList');
  }
  function fmStateSafe(){ return (typeof fmState === 'function') ? fmState() : null; }

  /* 真实触摸事件里屏蔽系统长按菜单；合成的 contextmenu 放行 */
  document.addEventListener('contextmenu', function(ev){
    if(!isTouch) return;
    if(!ev.isTrusted) return;
    var list = fmList();
    if(list && list.contains(ev.target)){
      ev.preventDefault();
      ev.stopPropagation();
    }
  }, true);

  /* 双击放大只在条目上禁用；合成的 dblclick 放行 */
  document.addEventListener('dblclick', function(ev){
    if(!ev.isTrusted) return;
    var row = ev.target.closest ? ev.target.closest('.row') : null;
    if(row && row._touchDblAt && Date.now() - row._touchDblAt < 600){
      ev.preventDefault();
      ev.stopPropagation();
    }
  }, true);

  /* ---------- 长按 ---------- */
  var pressTimer = null;
  var sx = 0, sy = 0;
  var moved = false;
  var pressRow = null;
  var pressHost = null;
  var longFired = false;

  function clearPress(){
    if(pressTimer){ clearTimeout(pressTimer); pressTimer = null; }
  }

  function fireContextMenu(row, x, y){
    var ev = new MouseEvent('contextmenu', {
      bubbles:true, cancelable:true, button:2,
      clientX:x, clientY:y
    });
    row.dispatchEvent(ev);
  }

  /* ---------- 框选 ---------- */
  var marquee = null;
  var suppressClick = false;
  var blankArmed = false;

  function fireBlankMenu(host, x, y){
    suppressClick = true;
    setTimeout(function(){ suppressClick = false; }, 500);
    var ev = new MouseEvent('contextmenu', {
      bubbles:true, cancelable:true, button:2,
      clientX:x, clientY:y
    });
    host.dispatchEvent(ev);
  }

  function onArmedMove(ev){
    if(!blankArmed || ev.touches.length !== 1) return;
    var t = ev.touches[0];
    if(Math.abs(t.clientX - sx) > 4 || Math.abs(t.clientY - sy) > 4){
      blankArmed = false;
      document.removeEventListener('touchmove', onArmedMove, {passive:false});
      startMarquee(pressHost, sx, sy);
      ev.preventDefault();
      updateMarquee(t.clientX, t.clientY);
    }
  }

  function updateMarquee(x, y){
    if(!marquee) return;
    var left = Math.min(marquee.sx, x);
    var top = Math.min(marquee.sy, y);
    var w = Math.abs(x - marquee.sx);
    var h = Math.abs(y - marquee.sy);

    marquee.box.style.left = left + 'px';
    marquee.box.style.top = top + 'px';
    marquee.box.style.width = w + 'px';
    marquee.box.style.height = h + 'px';

    var s = fmStateSafe();
    if(!s) return;
    var next = new Set();
    marquee.host.querySelectorAll('.row').forEach(function(r){
      var b = r.getBoundingClientRect();
      var hit = !(b.right < left || b.left > left + w ||
                  b.bottom < top || b.top > top + h);
      if(hit) next.add(r.dataset.id);
    });
    s.selected = next;
    marquee.host.querySelectorAll('.row').forEach(function(r){
      r.classList.toggle('selected', s.selected.has(r.dataset.id));
    });
  }

  function onMarqueeMove(ev){
    if(!marquee || ev.touches.length !== 1) return;
    ev.preventDefault();
    var t = ev.touches[0];
    updateMarquee(t.clientX, t.clientY);
  }

  function endMarquee(){
    if(!marquee) return;
    var host = marquee.host;
    if(marquee.box && marquee.box.parentNode) marquee.box.parentNode.removeChild(marquee.box);
    marquee = null;
    document.removeEventListener('touchmove', onMarqueeMove, {passive:false});
    document.removeEventListener('touchend', endMarquee);
    document.removeEventListener('touchcancel', endMarquee);

    host._suppressClick = true;
    suppressClick = true;
    setTimeout(function(){ host._suppressClick = false; }, 60);
    setTimeout(function(){ suppressClick = false; }, 500);
  }

  function startMarquee(host, x, y){
    var box = document.createElement('div');
    box.className = 'touch-marquee-box';
    document.documentElement.appendChild(box);
    marquee = {box:box, sx:x, sy:y, host:host};
    host._suppressClick = true;
    document.addEventListener('touchmove', onMarqueeMove, {passive:false});
    document.addEventListener('touchend', endMarquee);
    document.addEventListener('touchcancel', endMarquee);
  }

  /* 框选结束后的 click 吞掉，避免清空刚选中的结果 */
  document.addEventListener('click', function(ev){
    if(!suppressClick) return;
    var list = fmList();
    if(list && list.contains(ev.target)){
      ev.preventDefault();
      ev.stopPropagation();
    }
  }, true);

  /* ---------- touchstart ---------- */
  document.addEventListener('touchstart', function(ev){
    if(ev.touches.length !== 1){ clearPress(); return; }
    var list = fmList();
    if(!list || !list.contains(ev.target)) return;
    var modal = (typeof FM_CUR !== 'undefined' && FM_CUR && FM_CUR.root)
      ? FM_CUR.root : document.getElementById('fmModal');
    if(!modal || !modal.classList.contains('active')) return;

    var t = ev.touches[0];
    sx = t.clientX; sy = t.clientY;
    moved = false;
    longFired = false;
    pressHost = list;
    pressRow = ev.target.closest ? ev.target.closest('.row') : null;

    clearPress();
    pressTimer = setTimeout(function(){
      pressTimer = null;
      if(moved || !pressHost) return;
      longFired = true;
      if(pressRow){
        pressHost._suppressClick = true;
        suppressClick = true;
        setTimeout(function(){ pressHost._suppressClick = false; }, 700);
        setTimeout(function(){ suppressClick = false; }, 500);
        fireContextMenu(pressRow, sx, sy);
      }else{
        // 空白处：先进入待定状态；拖动=框选，松手=右键菜单
        blankArmed = true;
        document.addEventListener('touchmove', onArmedMove, {passive:false});
      }
    }, 500);
  }, {passive:true});

  /* 移动超过阈值就取消长按，交还给滚动 */
  document.addEventListener('touchmove', function(ev){
    if(!pressTimer || ev.touches.length !== 1) return;
    var t = ev.touches[0];
    if(Math.abs(t.clientX - sx) > 10 || Math.abs(t.clientY - sy) > 10){
      moved = true;
      clearPress();
    }
  }, {passive:true});

  document.addEventListener('touchcancel', function(){
    clearPress();
    if(blankArmed){
      blankArmed = false;
      document.removeEventListener('touchmove', onArmedMove, {passive:false});
    }
    moved = true;
  }, {passive:true});

  /* ---------- 双击 ---------- */
  var lastTapId = null;
  var lastTapAt = 0;

  document.addEventListener('touchend', function(ev){
    if(marquee) return;
    if(blankArmed){
      blankArmed = false;
      document.removeEventListener('touchmove', onArmedMove, {passive:false});
      clearPress();
      longFired = false;
      if(pressHost) fireBlankMenu(pressHost, sx, sy);
      return;
    }
    var wasLong = longFired;
    clearPress();
    longFired = false;
    if(wasLong || moved) return;

    var list = fmList();
    if(!list) return;
    var row = ev.target.closest ? ev.target.closest('.row') : null;
    if(!row || !list.contains(row)) return;

    var now = Date.now();
    var id = row.dataset.id;
    if(lastTapId === id && now - lastTapAt < 320){
      lastTapId = null;
      lastTapAt = 0;
      row._touchDblAt = now;
      row.dispatchEvent(new MouseEvent('dblclick', {bubbles:true, cancelable:true}));
    }else{
      lastTapId = id;
      lastTapAt = now;
    }
  }, {passive:true});
})();
