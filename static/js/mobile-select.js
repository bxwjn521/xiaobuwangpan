/* ============================================================
   手机版：把原生 <select> 换成页面内的下拉框
   原生 select 在手机上会弹出系统选择器，与桌面体验不一致。
   带 data-drive-logo 的网盘选择框已由 ui.js 处理，这里跳过。
   ============================================================ */
(function(){
  if(window.__mselectInit) return;
  window.__mselectInit = true;

  var menu = null;
  var curSel = null;
  var curBtn = null;

  function closeMenu(){
    if(menu) menu.style.display = 'none';
    curSel = null;
    curBtn = null;
  }

  function ensureMenu(){
    if(menu) return menu;
    menu = document.createElement('div');
    menu.className = 'mselect-menu';
    menu.style.cssText = 'position:fixed;z-index:99998;display:none;background:#fff;border:1px solid #e8e8e8;'
      + 'border-radius:8px;box-shadow:0 6px 20px rgba(0,0,0,.14);padding:4px;max-height:60vh;overflow:auto;box-sizing:border-box';
    document.body.appendChild(menu);
    menu.addEventListener('click', function(ev){
      var it = ev.target && ev.target.closest ? ev.target.closest('.mselect-item') : null;
      if(!it || !curSel) return;
      ev.stopPropagation();
      var sel = curSel;
      sel.value = it.getAttribute('data-value');
      sel.dispatchEvent(new Event('change', {bubbles:true}));
      closeMenu();
    });
    return menu;
  }

  function sync(sel){
    var btn = sel.__mselectBtn;
    if(!btn) return;
    var opt = sel.options[sel.selectedIndex] || null;
    var txt = btn.querySelector('.mselect-txt');
    if(txt) txt.textContent = opt ? opt.textContent : '';
  }

  function openMenu(sel, btn){
    if(curSel === sel && menu && menu.style.display !== 'none'){ closeMenu(); return; }
    var m = ensureMenu();
    m.innerHTML = '';
    var cs = getComputedStyle(sel);
    m.style.fontSize = cs.fontSize;
    m.style.fontFamily = cs.fontFamily;

    Array.prototype.forEach.call(sel.options, function(o){
      var d = document.createElement('div');
      d.className = 'mselect-item' + (o.value === sel.value ? ' on' : '');
      d.setAttribute('data-value', o.value);
      d.textContent = o.textContent;
      m.appendChild(d);
    });

    m.style.display = 'block';
    m.style.visibility = 'hidden';
    m.style.left = '0px';
    m.style.top = '0px';

    var r = btn.getBoundingClientRect();
    m.style.minWidth = Math.round(r.width) + 'px';
    var mw = m.offsetWidth;
    var mh = m.offsetHeight;
    var x = r.left;
    var y = r.bottom + 3;
    if(y + mh > window.innerHeight - 8) y = r.top - mh - 3;
    if(x + mw > window.innerWidth - 8) x = window.innerWidth - mw - 8;
    if(x < 8) x = 8;
    if(y < 8) y = 8;
    m.style.left = x + 'px';
    m.style.top = y + 'px';
    m.style.visibility = 'visible';
    curSel = sel;
    curBtn = btn;
  }

  function enhance(sel){
    if(!sel || sel.tagName !== 'SELECT' || sel.__mselect) return;
    if(sel.hasAttribute('data-drive-logo')) return; // ui.js 已处理
    if(sel.offsetWidth === 0 && sel.offsetHeight === 0){
      if(sel.__mselectPending) return;
      sel.__mselectPending = true;
      var tries = 0;
      var timer = setInterval(function(){
        if(sel.offsetWidth > 0 || sel.offsetHeight > 0 || ++tries > 30){
          clearInterval(timer);
          sel.__mselectPending = false;
          enhance(sel);
        }
      }, 100);
      return;
    }
    sel.__mselect = true;

    var cs = getComputedStyle(sel);
    var wrap = document.createElement('span');
    wrap.className = 'mselect';
    wrap.style.display = 'inline-flex';
    wrap.style.verticalAlign = 'middle';
    wrap.style.boxSizing = 'border-box';
    wrap.style.height = cs.height;
    wrap.style.flex = cs.flex;
    wrap.style.margin = cs.margin;
    if(sel.style.width) wrap.style.width = sel.style.width;
    else if(cs.width && cs.width !== 'auto') wrap.style.width = cs.width;
    if(sel.style.maxWidth) wrap.style.maxWidth = sel.style.maxWidth;

    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'mselect-btn';
    btn.title = sel.getAttribute('title') || '';
    btn.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:4px;'
      + 'width:100%;height:100%;box-sizing:border-box;cursor:pointer;outline:none;'
      + 'padding:' + cs.padding + ';'
      + 'border-top:' + cs.borderTop + ';border-right:' + cs.borderRight + ';'
      + 'border-bottom:' + cs.borderBottom + ';border-left:' + cs.borderLeft + ';'
      + 'border-radius:' + cs.borderRadius + ';background:' + cs.backgroundColor + ';'
      + 'color:' + cs.color + ';font:' + cs.font + ';text-align:' + cs.textAlign + ';';

    var span = document.createElement('span');
    span.className = 'mselect-txt';
    span.style.cssText = 'min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap';

    var caret = document.createElement('i');
    caret.textContent = '▾';
    caret.style.cssText = 'flex:none;font-style:normal;font-size:10px;color:#999;margin-left:2px';

    btn.appendChild(span);
    btn.appendChild(caret);

    sel.parentNode.insertBefore(wrap, sel);
    wrap.appendChild(btn);
    wrap.appendChild(sel);
    sel.style.display = 'none';
    sel.__mselectBtn = btn;

    btn.addEventListener('click', function(ev){
      ev.stopPropagation();
      ev.preventDefault();
      openMenu(sel, btn);
    });
    sel.addEventListener('change', function(){ sync(sel); });

    try{
      var proto = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
      Object.defineProperty(sel, 'value', {
        configurable: true,
        get: function(){ return proto.get.call(sel); },
        set: function(v){ proto.set.call(sel, v); sync(sel); }
      });
    }catch(e){}

    if(window.MutationObserver){
      new MutationObserver(function(){ sync(sel); }).observe(sel, {childList:true, subtree:true});
    }
    sync(sel);
  }

  function scan(root){
    if(!root) return;
    if(root.tagName === 'SELECT'){ enhance(root); return; }
    if(!root.querySelectorAll) return;
    root.querySelectorAll('select').forEach(enhance);
  }

  scan(document);
  if(window.MutationObserver){
    new MutationObserver(function(muts){
      muts.forEach(function(m){
        Array.prototype.forEach.call(m.addedNodes || [], function(n){
          if(n && n.nodeType === 1) scan(n);
        });
      });
    }).observe(document.body, {childList:true, subtree:true});
  }

  document.addEventListener('click', function(ev){
    if(!menu || menu.style.display === 'none') return;
    if(menu.contains(ev.target)) return;
    if(curBtn && curBtn.contains(ev.target)) return;
    closeMenu();
  }, true);
  document.addEventListener('scroll', closeMenu, true);
  document.addEventListener('keydown', function(ev){ if(ev.key === 'Escape') closeMenu(); });
  window.addEventListener('resize', closeMenu);
})();
