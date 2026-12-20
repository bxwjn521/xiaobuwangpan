/* 目录授权：飞牛应用共享授权目录的查看、添加、删除 */
(function(){
  var AUTH = { available: false, is_admin: false, paths: [], nas_origin: '', sdk: null, sdkPromise: null };
  var MODAL_ID = 'authDirsModal';
  var _pending = null;

  function $(id){ return document.getElementById(id); }
  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }

  function ensureModal(){
    if($(MODAL_ID)) return;
    var wrap = document.createElement('div');
    wrap.className = 'modal-mask';
    wrap.id = MODAL_ID;
    wrap.innerHTML =
      '<div class="modal" style="width:600px;max-width:92vw">'
      + '<div class="modal-head"><span>目录授权</span><button class="modal-x" type="button" data-auth-close="1" title="关闭">×</button></div>'
      + '<div class="modal-body" id="authDirsBody"></div>'
      + '<div class="modal-foot">'
      + '<button class="btn primary" type="button" id="authDirsAdd" style="margin-right:auto">添加目录</button>'
      + '<button class="btn" type="button" data-auth-close="1">关闭</button>'
      + '</div></div>';
    document.body.appendChild(wrap);
    wrap.addEventListener('click', function(e){
      if(e.target && e.target.getAttribute && e.target.getAttribute('data-auth-close')) closeModal();
    });
    $('authDirsAdd').onclick = addDir;
  }

  function showModal(){
    ensureModal();
    var m = $(MODAL_ID);
    if(m) m.classList.add('active');
  }

  function closeModal(){
    var m = $(MODAL_ID);
    if(m) m.classList.remove('active');
  }

  function render(){
    ensureModal();
    var body = $('authDirsBody');
    if(!body) return;
    var html = '';
    if(!AUTH.available){
      html += '<div class="auth-tip">目录授权依赖飞牛应用中心开放接口；当前环境不可用。</div>';
    }
    if(AUTH.paths.length){
      html += '<div class="auth-list">';
      AUTH.paths.forEach(function(p){
        html += '<div class="auth-row"><span class="auth-path">' + esc(p) + '</span>'
          + (AUTH.is_admin
              ? '<button class="btn danger auth-del" type="button" data-path="' + esc(p) + '">删除</button>'
              : '')
          + '</div>';
      });
      html += '</div>';
    } else {
      html += '<div class="auth-empty">' + (AUTH.available
        ? '还没有授权任何目录。点击下方「添加授权目录」选择 NAS 目录。'
        : '尚未获取到授权目录。') + '</div>';
    }
    html += '<div class="auth-hint">授权后，应用才能读写该目录；下载、上传、电影整理等操作会以授权目录为准。</div>';
    body.innerHTML = html;
    var addBtn = $('authDirsAdd');
    if(addBtn){
      addBtn.disabled = !AUTH.available;
      addBtn.style.display = '';
    }
    body.querySelectorAll('.auth-del').forEach(function(btn){
      btn.onclick = function(){ removeDir(btn.getAttribute('data-path')); };
    });
  }

  function loadStatus(force){
    return fetch('api/auth/' + (force ? 'refresh' : 'status'), {
      method: force ? 'POST' : 'GET',
      cache: 'no-store'
    }).then(function(r){ return r.json(); }).then(function(d){
      AUTH.available = !!d.available;
      if(typeof d.is_admin === 'boolean') AUTH.is_admin = d.is_admin;
      AUTH.paths = d.paths || [];
      if(d.nas_origin) AUTH.nas_origin = d.nas_origin;
      return d;
    });
  }

  function getSdk(){
    if(AUTH.sdk) return Promise.resolve(AUTH.sdk);
    if(AUTH.sdkPromise) return AUTH.sdkPromise;
    var url = new URL('static/vendor/trim-web-app.js', location.href).href;
    AUTH.sdkPromise = import(url).then(function(mod){
      var Ctor = mod.TrimApp || mod.default;
      AUTH.sdk = new Ctor({ appName: 'xiaobu-wangpan' });
      return AUTH.sdk;
    }).catch(function(e){
      AUTH.sdkPromise = null;
      throw e;
    });
    return AUTH.sdkPromise;
  }

  function authBase(){
    var p = location.pathname;
    if(!/\/$/.test(p)) p = p.substring(0, p.lastIndexOf('/') + 1);
    return p;
  }

  function nasOrigin(){
    return AUTH.nas_origin || location.origin;
  }

  function authCallbackUrl(){
    return new URL(authBase() + 'static/auth-callback.html', location.origin).href;
  }

  function withTimeout(p, ms, message){
    return Promise.race([
      p,
      new Promise(function(_, reject){
        setTimeout(function(){ reject(new Error(message)); }, ms);
      })
    ]);
  }

  function addDir(){
    if(!AUTH.available){
      showToast('目录授权只在飞牛应用中心安装版中可用', 'danger');
      return;
    }
    if(!AUTH.is_admin){
      showToast('仅管理员可添加授权目录', 'danger');
      return;
    }
    var groups = ['myFiles', 'otherShare', 'external', 'remote', 'favorites', 'team'];
    // 桌面入口是 type=url（独立标签页）→ 直接用官方授权页地址；
    // 只有确实嵌在宿主 iframe 里才通过 SDK 调选择器。
    var embedded = true;
    try{ embedded = window.self !== window.top; }catch(e){ embedded = true; }
    if(!embedded){
      var state = 'pan' + Date.now().toString(36) + Math.random().toString(36).slice(2);
      try{ sessionStorage.setItem('panAuthState', state); }catch(e){}
      var u = new URL('/app-auth/pick-shared-file', nasOrigin());
      u.searchParams.set('appName', 'xiaobu-wangpan');
      u.searchParams.set('redirectUri', authCallbackUrl());
      u.searchParams.set('state', state);
      u.searchParams.set('sidebarGroup', groups.join(','));
      var win = window.open(u.href, '_blank', 'width=750,height=630');
      if(!win){
        showToast('浏览器拦截了授权窗口，请允许弹出窗口后重试', 'danger');
      }
      return;
    }
    getSdk().then(function(sdk){
      return withTimeout(sdk.pickSharedFile({
        title: '选择授权目录',
        okText: '确认授权',
        sidebarGroup: groups
      }), 30000, '打开目录选择器超时，请确认在飞牛应用中心安装版中使用')
        .then(function(res){
          if(res && res.code === 0){
            return loadStatus(true).then(function(){ render(); showToast('授权成功', 'success'); });
          }
          if(res && res.msg) showToast(res.msg, 'danger');
        });
    }).catch(function(e){
      showToast('打开授权失败：' + (e && e.message ? e.message : e), 'danger');
    });
  }

  function removeDir(path){
    if(!AUTH.is_admin){
      showToast('仅管理员可删除授权目录', 'danger');
      return;
    }
    confirmAction('确定删除目录授权「' + path + '」吗？删除后应用将无法再访问该目录。',
      { title: '删除授权目录', okText: '删除', okCls: 'danger' }).then(function(ok){
      if(!ok) return;
      fetch('api/auth/dirs', {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: path })
      }).then(function(r){ return r.json().then(function(d){ return { ok: r.ok, d: d }; }); })
        .then(function(x){
          if(!x.ok) throw new Error((x.d && x.d.detail && x.d.detail.message) || '删除失败');
          AUTH.paths = (x.d && x.d.paths) || [];
          render();
          showToast('已删除授权', 'success');
        }).catch(function(e){ showToast(e.message || String(e), 'danger'); });
    });
  }

  function installCallbackListener(){
    window.addEventListener('message', function(ev){
      if(ev.origin !== location.origin) return;
      var d = ev.data || {};
      if(d.type !== 'xiaobu:auth') return;
      var saved = '';
      try{ saved = sessionStorage.getItem('panAuthState') || ''; }catch(e){}
      if(saved && d.state && saved !== d.state) return;
      try{ sessionStorage.removeItem('panAuthState'); }catch(e){}
      loadStatus(true).then(function(){
        render();
        if(d.status === 'success' || (d.paths && d.paths.length)){
          showToast('授权成功', 'success');
          finishPending(true);
        } else {
          if(d.error) showToast('授权未完成：' + d.error, 'danger');
          finishPending(false, d.error || 'DENIED');
        }
      }).catch(function(){
        finishPending(false, 'DENIED');
      });
    });
  }

  function finishPending(ok, msg){
    var p = _pending;
    _pending = null;
    if(!p) return;
    if(ok) p.resolve(true);
    else p.reject(new Error(msg || 'DENIED'));
  }

  /* 对已知目录申请飞牛共享授权：宿主内直接弹确认，独立浏览器打开授权页 */
  function ensurePath(path){
    path = String(path || '').trim();
    if(!path) return Promise.resolve(true);
    if(!AUTH.available) return Promise.reject(new Error('NOT_TRIM'));
    return new Promise(function(resolve, reject){
      var state = 'pan' + Date.now().toString(36) + Math.random().toString(36).slice(2);
      var timer = setTimeout(function(){
        if(_pending && _pending.state === state) finishPending(false, 'TIMEOUT');
      }, 300000);
      var poll = null;
      _pending = {
        state: state,
        path: path,
        resolve: function(v){
          clearTimeout(timer);
          if(poll) clearInterval(poll);
          resolve(v);
        },
        reject: function(e){
          clearTimeout(timer);
          if(poll) clearInterval(poll);
          reject(e);
        }
      };
      var embedded = true;
      try{ embedded = window.self !== window.top; }catch(e){ embedded = true; }
      if(embedded){
        getSdk().then(function(sdk){
          return sdk.authorizeSharedFile(path);
        }).then(function(res){
          if(res && res.code === 0){
            loadStatus(true).catch(function(){});
            finishPending(true);
          } else {
            finishPending(false, (res && res.msg) || 'DENIED');
          }
        }).catch(function(e){
          finishPending(false, (e && e.message) || 'DENIED');
        });
        return;
      }
      // 独立浏览器页面：走飞牛授权页，结果由 auth-callback.html postMessage 回来
      try{ sessionStorage.setItem('panAuthState', state); }catch(e){}
      var u = new URL('/app-auth/authorize-shared-file', nasOrigin());
      u.searchParams.set('appName', 'xiaobu-wangpan');
      u.searchParams.set('path', path);
      u.searchParams.set('redirectUri', authCallbackUrl());
      u.searchParams.set('state', state);
      var win = window.open(u.href, '_blank', 'width=750,height=630');
      if(!win){ finishPending(false, 'POPUP_BLOCKED'); return; }
      poll = setInterval(function(){
        if(win.closed && _pending && _pending.state === state){
          finishPending(false, 'CANCELLED');
        }
      }, 1000);
    });
  }

  /* 后端返回 need_auth 时调用：能申请就弹授权，成功后再重试原操作 */
  function handleNeedAuth(detail, retry){
    detail = detail || {};
    var path = detail.path || '';
    if(!detail.requestable){
      showToast('该目录没有写入权限，且当前环境无法自动申请授权'
        + (path ? '：' + path : '') + '。请到飞牛文件管理器给该目录授权。', 'danger');
      return Promise.reject(new Error('NOT_REQUESTABLE'));
    }
    if(!AUTH.available){
      showToast('当前不是飞牛应用安装版，无法自动申请目录授权'
        + (path ? '：' + path : '') + '。请到飞牛文件管理器给该目录授权。', 'danger');
      return Promise.reject(new Error('NOT_TRIM'));
    }
    var tip = '目录' + (path ? '「' + path + '」' : '') + '没有写入权限。需要管理员在飞牛授权页确认后，才能继续。';
    return confirmAction(tip, { title: '需要目录授权', okText: '去授权' })
      .then(function(ok){
        if(!ok) throw new Error('CANCELLED');
        return ensurePath(path);
      })
      .then(function(){
        showToast('授权成功，继续执行', 'success', 1200);
        if(typeof retry === 'function') retry();
        return true;
      })
      .catch(function(e){
        var msg = String((e && e.message) || e);
        if(msg === 'CANCELLED') return false;
        if(msg === 'POPUP_BLOCKED'){
          showToast('浏览器拦截了授权窗口，请允许弹出窗口后重试', 'danger');
        } else if(msg === 'TIMEOUT'){
          showToast('授权未完成，请重新操作并在授权窗口里确认', 'danger');
        } else if(/仅管理员/.test(msg) || msg === 'NEED_ADMIN'){
          showToast('该目录需要管理员授权后才能操作', 'danger');
        } else if(msg === 'NOT_TRIM'){
          showToast('当前环境无法申请目录授权，请到飞牛文件管理器给该目录授权', 'danger');
        } else {
          showToast('目录授权未完成：' + msg, 'danger');
        }
        throw e;
      });
  }

  function open(){
    ensureModal();
    showModal();
    loadStatus(true).then(render).catch(function(e){
      showToast('读取授权目录失败：' + (e.message || e), 'danger');
    });
  }

  function boot(){
    installCallbackListener();
    loadStatus(false).then(function(d){
      // 没有任何授权目录时，每次打开页面自动弹出
      if(d.available && (!d.paths || d.paths.length === 0)){
        setTimeout(function(){ showModal(); render(); }, 300);
      }
    }).catch(function(){});
  }

  window.PanAuthDirs = {
    open: open,
    boot: boot,
    ensurePath: ensurePath,
    handleNeedAuth: handleNeedAuth
  };

  var btn = document.getElementById('authDirsBtn');
  if(btn) btn.onclick = open;

  if(document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
