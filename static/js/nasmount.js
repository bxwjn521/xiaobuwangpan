/* NAS 选择器扩展：根层级（挂载点列表）+ 别名 + 面包屑「根」 */
(function(){
  'use strict';

  var rootsCache = [];

  function esc(s){
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  /* ---------- 面包屑接管 ---------- */
  function appendRefresh(pbar, refreshFn){
    var host = pbar.parentNode;
    if(!host) return;
    var rb = host.querySelector('.crumb-refresh');
    if(!rb){
      rb = makeCrumbRefresh();
      host.insertBefore(rb, pbar);
    }
    rb.onclick = function(ev){
      ev.preventDefault();
      ev.stopPropagation();
      if(typeof refreshFn === 'function') refreshFn();
    };
  }

  window.__nasCrumbHook = function(cur, d, pbar, goTo, refreshFn){
    window.__nasRerender = refreshFn;   // 刷新/重绘统一入口
    if(cur === '' || cur === null || cur === undefined){
      // 根层级：刷新 + 只有「根」
      pbar.innerHTML = '';
      appendRefresh(pbar, refreshFn);
      var c0 = document.createElement('span');
      c0.className = 'crumb cur';
      c0.textContent = '根';
      pbar.appendChild(c0);
      return true;
    }

    // 正常目录：根 › 挂载点名(别名) › 子目录...
    var mroot = (d && d.cur_root) || '';
    if(!mroot) return false;   // 拿不到挂载点信息，交回原逻辑

    pbar.innerHTML = '';
    appendRefresh(pbar, refreshFn);
    var levels = [{name: '根', path: ''}];
    levels.push({name: (d.root_name || mroot), path: mroot});

    var rest = cur.slice(mroot.length).split('/').filter(function(x){ return x !== ''; });
    var acc = mroot;
    rest.forEach(function(seg){
      acc += '/' + seg;
      levels.push({name: seg, path: acc});
    });

    levels.forEach(function(lv, i){
      if(i > 0){
        var sep = document.createElement('span');
        sep.textContent = '›';
        sep.style.color = '#bbb';
        sep.style.padding = '0 2px';
        pbar.appendChild(sep);
      }
      var el = document.createElement('span');
      var isLast = (i === levels.length - 1);
      el.className = 'crumb' + (isLast ? ' cur' : '');
      el.textContent = lv.name;
      el.setAttribute('data-path', lv.path);
      if(!isLast){
        var target = lv.path;
        el.onclick = function(ev){
          ev.preventDefault();
          ev.stopPropagation();
          goTo(target === '' ? '' : target);
        };
      }
      pbar.appendChild(el);
    });
    return true;
  };

  /* ---------- 根层级渲染 ---------- */
  window.__nasRenderHook = function(cur, goTo, reRender, ctx){
    if(cur !== '' && cur !== null && cur !== undefined) return false;

    fetch('api/nas/roots', {cache: 'no-store'})
      .then(function(r){ return r.json(); })
      .then(function(d){
        var roots = (d && d.roots) || [];
        rootsCache = roots;
        var isIcon = (ctx.getView() === 'icon');
        var $ = function(id){ return document.getElementById(id); };

        var html = '';
        if(!roots.length){
          html = '<div class="nas-empty">（尚未授权任何目录，请先在网盘管理里添加目录授权）</div>';
        }
        roots.forEach(function(x){
          var sub = (x.name === x.path) ? '' : x.path;
          html += '<div class="nas-row" data-path="' + esc(x.path) + '" data-dir="1" data-mount="1">'
               +  '<span class="nas-ico" style="flex:none">🖴</span>'
               +  '<span class="nas-nm">' + esc(x.name) + '</span>'
               +  (isIcon ? '' : ('<span class="nas-sz">' + esc(sub) + '</span>'
                                + '<span class="nas-dt"></span>'))
               +  '</div>';
        });

        $('subConfirmTitle').textContent = ctx.title;
        $('subConfirmMsg').innerHTML =
          '<div class="nas-wrap">'
          + '<div class="nas-head">'
          +   '<div class="nas-path path-bar crumbs" id="nasPath"></div>'
          +   '<button class="nas-icon-btn" id="nasViewToggle" title="'
          +     (isIcon ? '切换到详细信息' : '切换到图标') + '">'
          +     (isIcon ? '≡' : '▦') + '</button>'
          + '</div>'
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
        ok.textContent = ctx.okText || '选择';
        ok.disabled = true;
        ok.onclick = null;

        var cancelBtn = $('subConfirmCancelBtn');
        if(cancelBtn) cancelBtn.onclick = function(){
          $('subConfirmModal').classList.remove('active');
          box.classList.remove('modal-fixed');
          if(window.__nasNavUnbind) window.__nasNavUnbind();
        };
        $('subConfirmExtra').style.display = 'none';
        $('subConfirmModal').classList.add('active');
        if(typeof bindFloatFocus === 'function') bindFloatFocus($('subConfirmModal'));
        if(typeof bringFloatFront === 'function') bringFloatFront($('subConfirmModal'));

        // 面包屑
        var pbar = $('nasPath');
        if(pbar && window.__nasCrumbHook) window.__nasCrumbHook('', null, pbar, goTo, refreshCurrent);

        // 视图切换
        var tg = $('nasViewToggle');
        if(tg) tg.onclick = function(){
          ctx.setView(isIcon ? 'list' : 'icon');
          reRender();
        };

        // 点击进入 / 右键改名
        var list = $('nasList');
        if(list){
          list.querySelectorAll('.nas-row[data-path]').forEach(function(el){
            // 挂载点：单击只选中变蓝，不可作为最终选择；双击才进入
            el.onclick = function(ev){
              ev.stopPropagation();
              list.querySelectorAll('.nas-row').forEach(function(x){ x.classList.remove('sel'); });
              el.classList.add('sel');
            };
            el.ondblclick = function(ev){ ev.stopPropagation(); goTo(el.dataset.path); };
            el.oncontextmenu = function(ev){
              ev.preventDefault();
              ev.stopPropagation();
              openMountMenu(ev.clientX, ev.clientY, el.dataset.path, reRender);
            };
          });
        }
      })
      .catch(function(e){
        if(window.showToast) window.showToast('读取挂载点失败：' + e, 'danger');
      });
    return true;
  };

  /* ---------- 挂载点右键菜单 ---------- */
  function openMountMenu(x, y, path, reRender){
    var old = document.getElementById('nasMountMenu');
    if(old && old.parentNode) old.parentNode.removeChild(old);

    var curAlias = '';
    for(var i = 0; i < rootsCache.length; i++){
      if(rootsCache[i].path === path){ curAlias = rootsCache[i].alias || ''; break; }
    }

    var menu = document.createElement('div');
    menu.id = 'nasMountMenu';
    menu.style.cssText = 'position:fixed;z-index:60020;left:' + x + 'px;top:' + y + 'px;'
      + 'background:#fff;border:1px solid #ddd;border-radius:8px;'
      + 'box-shadow:0 8px 24px rgba(0,0,0,.14);padding:4px;min-width:180px';

    var item = document.createElement('div');
    item.style.cssText = 'padding:8px 12px;cursor:pointer;border-radius:6px;font-size:14px;color:#333';
    item.textContent = '更改自定义名称';
    item.onmouseenter = function(){ item.style.background = '#f0f7ff'; };
    item.onmouseleave = function(){ item.style.background = ''; };
    item.onclick = function(){
      close();
      if(!window.askInput) return;
      window.askInput({
        title: '更改自定义名称',
        label: '显示名称',
        value: curAlias,
        placeholder: curAlias || path,
        hint: '只改显示名，不改动磁盘上的真实路径。留空恢复默认。',
        okText: '保存',
        allowEmpty: true
      }).then(function(v){
        if(v === null || v === undefined) return;
        fetch('api/nas/alias', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({path: path, alias: v || ''})
        })
          .then(function(r){ return r.json().then(function(d){ return {ok: r.ok, d: d}; }); })
          .then(function(res){
            if(!res.ok){
              var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '保存失败';
              if(window.showToast) window.showToast(String(m), 'danger');
              return;
            }
            if(window.showToast) window.showToast(v ? ('已改名为 ' + v) : '已恢复默认名称', 'success');
            if(reRender) reRender();
          })
          .catch(function(e){
            if(window.showToast) window.showToast('请求失败：' + e, 'danger');
          });
      });
    };
    menu.appendChild(item);
    document.body.appendChild(menu);

    function close(){
      if(menu.parentNode) menu.parentNode.removeChild(menu);
      document.removeEventListener('mousedown', onDoc, true);
    }
    function onDoc(ev){
      if(!menu.contains(ev.target)) close();
    }
    setTimeout(function(){ document.addEventListener('mousedown', onDoc, true); }, 0);
  }

  /* ---------- 通用右键菜单 ---------- */
  function buildMenu(x, y, items){
    var old = document.getElementById('nasCtxMenu');
    if(old && old.parentNode) old.parentNode.removeChild(old);

    var menu = document.createElement('div');
    menu.id = 'nasCtxMenu';
    menu.style.cssText = 'position:fixed;z-index:60020;left:' + x + 'px;top:' + y + 'px;'
      + 'background:#fff;border:1px solid #ddd;border-radius:8px;'
      + 'box-shadow:0 8px 24px rgba(0,0,0,.14);padding:4px;min-width:170px';

    items.forEach(function(it){
      var el = document.createElement('div');
      el.style.cssText = 'padding:8px 12px;cursor:pointer;border-radius:6px;font-size:14px;color:#333'
        + (it.cls === 'danger' ? ';color:#e74c3c' : '');
      el.textContent = it.label;
      el.onmouseenter = function(){ el.style.background = '#f0f7ff'; };
      el.onmouseleave = function(){ el.style.background = ''; };
      el.onclick = function(){ close(); it.act(); };
      menu.appendChild(el);
    });
    document.body.appendChild(menu);

    // 越界修正
    var r = menu.getBoundingClientRect();
    if(r.right > window.innerWidth - 8) menu.style.left = (window.innerWidth - r.width - 8) + 'px';
    if(r.bottom > window.innerHeight - 8) menu.style.top = (y - r.height) + 'px';

    function close(){
      if(menu.parentNode) menu.parentNode.removeChild(menu);
      document.removeEventListener('mousedown', onDoc, true);
    }
    function onDoc(ev){ if(!menu.contains(ev.target)) close(); }
    setTimeout(function(){ document.addEventListener('mousedown', onDoc, true); }, 0);
  }

  /* 复制原始路径到剪贴板 */
  function copyPath(p){
    function done(ok){
      if(window.showToast){
        window.showToast(ok ? ('已复制：' + p) : '复制失败', ok ? 'success' : 'danger');
      }
    }
    function fallback(){
      try{
        var ta = document.createElement('textarea');
        ta.value = p;
        ta.style.cssText = 'position:fixed;left:-9999px;top:0';
        document.body.appendChild(ta);
        ta.select();
        var ok = document.execCommand('copy');
        document.body.removeChild(ta);
        done(!!ok);
      }catch(err){ done(false); }
    }
    try{
      if(navigator.clipboard && navigator.clipboard.writeText){
        navigator.clipboard.writeText(p).then(function(){ done(true); }, fallback);
        return;
      }
    }catch(e){}
    fallback();
  }

  /* 刷新当前目录：切到上一级再点回当前级（面包屑点击受支持） */
  function refreshCurrent(){
    var crumbs = document.querySelectorAll('#nasPath .crumb');
    if(!crumbs.length) return;
    var curEl = crumbs[crumbs.length - 1];
    var curPath = curEl.getAttribute('data-path');

    // 从当前层级开始逐级向上找「仍然存在的目录」
    function tryPath(path){
      fetch('api/nas/list?path=' + encodeURIComponent(path), {cache: 'no-store'})
        .then(function(r){ return r.json().then(function(d){ return {ok: r.ok, d: d}; }); })
        .then(function(res){
          if(res.ok && !res.d.error && !res.d.detail){
            // 目录还在：
            //  - 若目标 !== 当前 cur（说明是逐级回退到父目录）→ 必须导航过去
            //  - 若相等 → 只重渲染当前目录
            var curEl2 = document.querySelector('#nasPath .crumb.cur');
            var nowPath = curEl2 ? curEl2.getAttribute('data-path') : null;
            if(nowPath !== path){
              // 找面包屑上对应层级并点击（触发 nasGo）
              var hit = null;
              document.querySelectorAll('#nasPath .crumb').forEach(function(c){
                if(c.getAttribute('data-path') === path) hit = c;
              });
              if(hit){ hit.click(); return; }
            }
            // 路径相同：直接重绘；点两次视图按钮会翻转视图模式并写进
            // localStorage（isIcon 是闭包常量，两次 click 得到同一个值）
            if(typeof window.__nasRerender === 'function') window.__nasRerender();
            return;
          }
          // 不存在：退到上一级
          var parent = path.replace(/\/+$/, '').split('/').slice(0, -1).join('/') || '';
          if(!parent) { var root = document.querySelector('#nasPath .crumb'); if(root) root.click(); return; }
          tryPath(parent);
        })
        .catch(function(){
          var parent = path.replace(/\/+$/, '').split('/').slice(0, -1).join('/') || '';
          if(!parent){ var root = document.querySelector('#nasPath .crumb'); if(root) root.click(); return; }
          tryPath(parent);
        });
    }

    if(curPath === '' || curPath === null){
      // 根层级「根」面包屑没有点击事件，直接重绘
      if(typeof window.__nasRerender === 'function'){ window.__nasRerender(); return; }
      var rr = document.querySelector('#nasPath .crumb'); if(rr) rr.click(); return;
    }
    tryPath(curPath);
  }

  /* 新建文件夹（当前目录） */
  function mkdirHere(dirPath, reRender){
    if(!reRender) reRender = refreshCurrent;
    if(!window.askInput) return;
    window.askInput({
      title: '新建文件夹', label: '文件夹名称', value: '新建文件夹',
      okText: '创建', allowEmpty: false, noHistory: true
    }).then(function(name){
      if(!name) return;
      fetch('api/nas/mkdir', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({path: dirPath, name: name})
      })
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
        .then(function(res){
          if(!res.ok){
            var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '创建失败';
            if(window.showToast) window.showToast(String(m), 'danger');
            return;
          }
          if(window.showToast) window.showToast('已创建：' + name, 'success');
          if(reRender) reRender();
        })
        .catch(function(e){ if(window.showToast) window.showToast('创建失败：' + e, 'danger'); });
    });
  }

  /* 重命名（文件或文件夹） */
  function renameItem(itemPath, curName, reRender){
    if(!reRender) reRender = refreshCurrent;
    if(!window.askInput) return;
    window.askInput({
      title: '重命名', label: '新名称', value: curName,
      okText: '重命名', allowEmpty: false
    }).then(function(name){
      if(!name || name === curName) return;
      fetch('api/nas/rename', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({path: itemPath, name: name})
      })
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
        .then(function(res){
          if(!res.ok){
            var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '重命名失败';
            if(window.showToast) window.showToast(String(m), 'danger');
            return;
          }
          if(window.showToast) window.showToast('已重命名为：' + name, 'success');
          if(reRender) reRender();
        })
        .catch(function(e){ if(window.showToast) window.showToast('重命名失败：' + e, 'danger'); });
    });
  }

  /* 删除（移入 .trash） */
  function deleteItem(itemPath, reRender){
    if(!reRender) reRender = refreshCurrent;
    fetch('api/nas/delete', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({paths: [itemPath]})
    })
      .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
      .then(function(res){
        if(!res.ok){
          var m = (res.d && res.d.detail && (res.d.detail.message || res.d.detail)) || '删除失败';
          if(window.showToast) window.showToast(String(m), 'danger');
          return;
        }
        if(window.showToast) window.showToast('已移入回收站', 'success');
        if(reRender) reRender();
      })
      .catch(function(e){ if(window.showToast) window.showToast('删除失败：' + e, 'danger'); });
  }

  /* 给 NAS 列表挂右键菜单（目录层，非根层级） */
  function bindDirContextMenu(cur, reRender){
    var list = document.getElementById('nasList');
    if(!list || list._ctxBound) return;
    list._ctxBound = true;

    // 事件委托统一处理（见下方 document contextmenu），这里不再单独绑定
  }

  /* 事件委托：无需 home.js 钩子，列表重渲染也不受影响 */
  document.addEventListener('contextmenu', function(ev){
    var modal = document.getElementById('subConfirmModal');
    if(!modal || !modal.classList.contains('active')) return;
    // 根层级（挂载点列表）已有自己的绑定，交给它
    var list = document.getElementById('nasList');
    if(!list || !list.contains(ev.target)) return;
    // 挂载点行（data-mount）交给根层级处理
    var mountRow = ev.target.closest && ev.target.closest('.nas-row[data-mount]');
    if(mountRow) return;

    // 根层级（只有挂载点行）的空白处不提供任何操作，避免「新建文件夹」
    // 落到第一个挂载点根目录
    var _curCrumb = document.querySelector('#nasPath .crumb.cur');
    var _isRootLevel = _curCrumb
      && (!_curCrumb.getAttribute('data-path')
          || String(_curCrumb.textContent || '') === '根');
    if(!ev.target.closest || !ev.target.closest('.nas-row[data-path]')){
      if(_isRootLevel) return;
    }

    ev.preventDefault();
    ev.stopPropagation();

    var row = ev.target.closest && ev.target.closest('.nas-row[data-path]');
    // 当前弹窗模式：上传弹窗的标题/按钮是「上传」，下载弹窗是「下载」
    var curMode = 'dir';
    try{
      if(window.__nasMode) curMode = window.__nasMode;
      else {
        var okBtn = document.getElementById('subConfirmOkBtn');
        if(okBtn && (okBtn.textContent || '').indexOf('上传') >= 0) curMode = 'files';
      }
    }catch(e){}
    // 当前目录：优先取面包屑最后一级
    var curDir = '';
    var crumb = document.querySelector('#nasPath .crumb.cur');
    if(crumb && crumb.getAttribute('data-path')) curDir = crumb.getAttribute('data-path');
    if(!curDir && window.__nasCurDir) curDir = window.__nasCurDir;

    if(row){
      // 文件 / 文件夹：重命名、删除、属性（下载弹窗额外提供复制原始地址）
      var p = row.getAttribute('data-path');
      var isDir = row.getAttribute('data-dir') === '1';
      var nm = p.split('/').pop();
      var items = [
        {label: '重命名', act: function(){ renameItem(p, nm); }},
        {label: '删除', cls: 'danger', act: function(){ deleteItem(p); }}
      ];
      if(curMode === 'dir'){
        items.push({label: '复制原始地址', act: function(){ copyPath(p); }});
      }
      items.push({label: '属性', act: function(){ showProps(p, row); }});
      buildMenu(ev.clientX, ev.clientY, items);
    } else {
      // 空白处（「根」层级已在上面 return，到这里一定是目录层）：新建文件夹、刷新、属性
      var _blankItems = [
        {label: '新建文件夹', act: function(){ mkdirHere(curDir); }},
        {label: '刷新', act: refreshCurrent}
      ];
      if(curMode === 'dir'){
        _blankItems.push({label: '复制原始地址', act: function(){ copyPath(curDir); }});
      }
      _blankItems.push({label: '属性', act: function(){ showDirProps(curDir); }});
      buildMenu(ev.clientX, ev.clientY, _blankItems);
    }
  }, true);

  /* 当前目录属性（空白处右键） */
  function showDirProps(dirPath){
    showPropsSheet({
      name: (dirPath || '/').split('/').pop() || '/',
      type: '文件夹',
      size: '',
      mtime: '',
      path: dirPath || '/'
    });
  }

  /* 属性弹窗 */
  function showProps(p, rowEl){
    var isDir = rowEl.getAttribute('data-dir') === '1';
    var nm = p.split('/').pop();
    var sizeEl = rowEl.querySelector('.nas-sz');
    var dtEl = rowEl.querySelector('.nas-dt');
    showPropsSheet({
      name: nm,
      type: isDir ? '文件夹' : '文件',
      size: isDir ? '' : (sizeEl ? sizeEl.textContent : ''),
      mtime: dtEl ? dtEl.textContent : '',
      path: p
    });
  }

  /* 统一的属性展示弹窗 */
  function showPropsSheet(info){
    var html = '<div style="text-align:left;font-size:13px;line-height:1.9">'
      + '<div><b>名称：</b>' + esc(info.name) + '</div>'
      + '<div><b>类型：</b>' + esc(info.type) + '</div>'
      + (info.size ? '<div><b>大小：</b>' + esc(info.size) + '</div>' : '')
      + (info.mtime ? '<div><b>修改时间：</b>' + esc(info.mtime) + '</div>' : '')
      + '<div><b>完整路径：</b><span style="word-break:break-all;color:#666">'
      + esc(info.path) + '</span></div>'
      + '</div>';

    var modal = document.getElementById('askInputModal');
    if(!modal) return;
    document.getElementById('askInputTitle').textContent = '属性';
    document.getElementById('askInputMsg').innerHTML = html;
    var ok = document.getElementById('askInputOkBtn');
    ok.textContent = '关闭';
    ok.className = 'btn primary';
    var cancel = document.getElementById('askInputCancelBtn');
    cancel.style.display = 'none';
    modal.classList.add('active');
    if(typeof bindFloatFocus === 'function') bindFloatFocus(modal);
    if(typeof bringFloatFront === 'function') bringFloatFront(modal);

    function close(){
      modal.classList.remove('active');
      cancel.style.display = '';
      ok.onclick = null;
      cancel.onclick = null;
    }
    ok.onclick = close;
    cancel.onclick = close;
  }


  /* home.js 在目录渲染后调用：挂右键菜单 */
  window.__nasDirMenuHook = function(cur, reRender){
    bindDirContextMenu(cur, reRender);
  };

  /* 启动时把起始路径设为「根」 */
  window.__NAS_START_PATH = '';
})();
