/* 通用输入框历史：关掉浏览器表单历史，每个输入框用自己的最近输入下拉。
   程序管理（服务端 ui_name_history），各输入框按 id 分开，不串数据。 */
(function () {
  'use strict';

  var SKIP_TYPES = {
    password: 1, hidden: 1, file: 1, checkbox: 1, radio: 1, number: 1,
    date: 1, time: 1, month: 1, week: 1, 'datetime-local': 1, color: 1,
    range: 1, tel: 1, email: 1, submit: 1, button: 1, reset: 1, image: 1
  };
  // 账号/密钥/验证码类输入框不记录历史
  var SENSITIVE = /(pass|pwd|secret|token|api[_-]?key|cookie|auth|phone|sms|captcha|cap|verify)/i;
  var active = null;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
    });
  }

  // 没有 id/name 的输入框：按「字段特征」（类型 + 类名 + 占位文字 + 旁边的 label）
  // 算一个稳定的 key，不能再用页面加载序号（anon1、anon2…）：序号每次刷新都会重排，
  // 同一个 key 会落到别的输入框上，历史就串了（ui:anon1 里混过集号、日期、图片链接）。
  // 特征相同的框（例如每一集的「标题」）共用一份历史。
  function labelOf(el) {
    var node = el.parentNode;
    for (var depth = 0; depth < 4 && node && node !== document.body; depth++) {
      if (node.tagName === 'LABEL') {
        return String(node.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 24);
      }
      var kids = node.children || [];
      for (var i = 0; i < kids.length; i++) {
        if (kids[i].tagName === 'LABEL') {
          var t = String(kids[i].textContent || '').replace(/\s+/g, ' ').trim();
          if (t) return t.slice(0, 24);
        }
      }
      node = node.parentNode;
    }
    return '';
  }

  function hashKey(s) {
    var h = 5381;
    for (var i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0;
    return (h >>> 0).toString(16);
  }

  function anonKind(el) {
    if (el.__ihKind) return el.__ihKind;
    var cls = (typeof el.className === 'string' ? el.className : '') || '';
    var sig = [
      String(el.getAttribute('type') || 'text').toLowerCase(),
      cls.replace(/\s+/g, '.'),
      String(el.getAttribute('placeholder') || '').slice(0, 24),
      labelOf(el)
    ].join('|');
    // 一点特征都没有时退回结构路径（同一位置的静态输入框前后刷新是稳定的）
    if (sig === 'text|||') {
      var path = [], n = el;
      while (n && n !== document.body && path.length < 8) {
        var idx = 1, sib = n;
        while ((sib = sib.previousElementSibling)) {
          if (sib.tagName === n.tagName) idx++;
        }
        path.unshift(n.tagName.toLowerCase() + idx);
        n = n.parentElement;
      }
      sig = 'path:' + path.join('/');
    }
    var short = cls.replace(/[^\w-]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 24);
    el.__ihKind = 'ui:sig:' + (short ? short + ':' : '') + hashKey(sig);
    return el.__ihKind;
  }

  function kindOf(el) {
    var k = el.getAttribute('data-history-kind');
    if (k) return k;
    var id = el.id || el.getAttribute('name');
    if (id) return 'ui:' + id;
    return anonKind(el);
  }

  function api(method, url, body) {
    var opt = {method: method, headers: {'Content-Type': 'application/json'}};
    if (body !== undefined) opt.body = JSON.stringify(body);
    return fetch(url, opt).then(function (r) {
      return r.text().then(function (t) {
        var d = {};
        try { d = t ? JSON.parse(t) : {}; } catch (e) { d = {}; }
        return {ok: r.ok, data: d};
      });
    });
  }

  function hide(el) {
    var box = el && el.__ihBox;
    if (box) box.classList.remove('active');
    if (active && (!el || active.el === el)) active = null;
  }

  function position(el, box) {
    var r = el.getBoundingClientRect();
    var vw = window.innerWidth || document.documentElement.clientWidth || 0;
    var vh = window.innerHeight || document.documentElement.clientHeight || 0;
    var w = Math.max(r.width || 0, 180);
    box.style.width = w + 'px';
    box.style.left = Math.max(8, Math.min(r.left, Math.max(8, vw - w - 8))) + 'px';
    var maxH = Math.min(420, Math.max(120, vh - 16));
    box.style.maxHeight = maxH + 'px';
    var below = vh - r.bottom - 8;
    if (below < Math.min(180, maxH) && r.top > below) {
      // 下方空间不够，向上弹
      box.style.top = 'auto';
      box.style.bottom = (vh - r.top + 2) + 'px';
      box.style.maxHeight = Math.min(maxH, Math.max(120, r.top - 10)) + 'px';
    } else {
      box.style.bottom = 'auto';
      box.style.top = (r.bottom + 2) + 'px';
    }
  }

  function record(el) {
    var v = String(el.value || '').trim();
    if (!v || v.length > 300) return;
    // 只有用户真正编辑过（或从历史里主动选过）才记录；
    // 输入框自带的初始值/预填值不算，避免把「音轨 1」这类默认值污染进历史。
    if (!el.__ihDirty) return;
    api('POST', 'api/ui/history', {kind: kindOf(el), value: v}).catch(function () {});
  }

  function render(el, items) {
    var box = el.__ihBox;
    if (!box) return;
    box.__names = items;
    if (!items.length) {
      box.innerHTML = '';
      box.classList.remove('active');
      if (active && active.el === el) active = null;
      return;
    }
    box.innerHTML = items.map(function (nm, i) {
      return '<div class="tr-name-hist-row" data-ih-idx="' + i + '">'
        + '<span class="nm">' + esc(nm) + '</span>'
        + '<button type="button" class="tr-name-hist-del" data-ih-del="' + i + '" title="从历史中删除">×</button>'
        + '</div>';
    }).join('')
      + '<div class="tr-name-hist-foot">'
      + '<button type="button" class="tr-name-hist-clear">清空历史</button></div>';
    // 先量位置再显示
    position(el, box);
    if (active && active.el !== el && active.box) active.box.classList.remove('active');
    active = {el: el, box: box};
    box.classList.add('active');
    // fixed 下拉不跟随容器滚动，滚动时直接收起，避免错位
    if (el.__ihScrollHandler) {
      window.removeEventListener('scroll', el.__ihScrollHandler, true);
      el.__ihScrollHandler = null;
    }
    el.__ihScrollHandler = function () {
      if (active && active.el === el) hide(el);
      window.removeEventListener('scroll', el.__ihScrollHandler, true);
      el.__ihScrollHandler = null;
    };
    window.addEventListener('scroll', el.__ihScrollHandler, true);

    box.querySelectorAll('.tr-name-hist-row').forEach(function (row) {
      row.addEventListener('mousedown', function (ev) { ev.preventDefault(); });
      row.onclick = function () {
        var nm = (box.__names || [])[Number(row.getAttribute('data-ih-idx'))] || '';
        if (!nm) return;
        el.value = nm;
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
        record(el);
        el.focus();
        hide(el);
      };
    });
    box.querySelectorAll('.tr-name-hist-del').forEach(function (btn) {
      btn.addEventListener('mousedown', function (ev) { ev.preventDefault(); ev.stopPropagation(); });
      btn.onclick = function (ev) {
        ev.stopPropagation();
        var nm = (box.__names || [])[Number(btn.getAttribute('data-ih-del'))] || '';
        if (!nm) return;
        api('DELETE', 'api/ui/history?kind=' + encodeURIComponent(kindOf(el))
          + '&name=' + encodeURIComponent(nm)).then(function () {
          box.__names = (box.__names || []).filter(function (x) { return x !== nm; });
          render(el, box.__names);
          if (box.__names.length) { active = {el: el, box: box}; box.classList.add('active'); }
        }).catch(function () {});
      };
    });
    var clr = box.querySelector('.tr-name-hist-clear');
    if (clr) {
      clr.addEventListener('mousedown', function (ev) { ev.preventDefault(); });
      clr.onclick = function (ev) {
        ev.stopPropagation();
        api('DELETE', 'api/ui/history?kind=' + encodeURIComponent(kindOf(el)))
          .then(function () { box.__names = []; render(el, []); })
          .catch(function () {});
      };
    }
  }

  function load(el) {
    var k = kindOf(el);
    api('GET', 'api/ui/history?kind=' + encodeURIComponent(k) + '&limit=10')
      .then(function (res) {
        if (!el.isConnected && !document.body.contains(el)) return;
        var items = (res.ok && res.data && res.data.items) || [];
        render(el, items.map(function (x) { return String(x.name || ''); }).filter(Boolean));
      }).catch(function () {});
  }

  function shouldBind(el) {
    var t = String(el.getAttribute('type') || 'text').toLowerCase();
    if (SKIP_TYPES[t]) return false;
    if (el.disabled || el.readOnly) return false;
    if (el.hasAttribute('data-no-input-history')) return false;
    var key = (el.id || '') + ' ' + (el.getAttribute('name') || '') + ' '
      + (el.getAttribute('placeholder') || '');
    if (SENSITIVE.test(key)) return false;
    // 搜索中心的关键词框有自己的历史面板
    if (String(el.id || '').toLowerCase() === 'searchinput') return false;
    return true;
  }

  function killBrowserHistory(el) {
    var t = String(el.getAttribute('type') || 'text').toLowerCase();
    if (t === 'password') return;   // 密码交给浏览器密码管理器
    el.setAttribute('autocomplete', 'off');
  }

  function bind(el) {
    if (!el || el.tagName !== 'INPUT' || el.__ihBound) return;
    el.__ihBound = true;
    killBrowserHistory(el);
    if (!shouldBind(el)) return;
    var field = el.parentNode;
    if (!field) return;
    if (window.getComputedStyle && getComputedStyle(field).position === 'static') {
      field.style.position = 'relative';
    }
    var box = document.createElement('div');
    box.className = 'tr-name-history';
    // 挂到 body 并用 fixed 定位：输入框常位于 overflow:auto 的滚动区内，
    // 若挂在父元素里会被滚动容器裁剪（历史列表只露出半截）。
    document.body.appendChild(box);
    box.__owner = el;
    el.__ihBox = box;

    el.addEventListener('focus', function () { load(el); });
    el.addEventListener('click', function () { load(el); });
    el.addEventListener('input', function () { el.__ihDirty = true; });
    el.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') hide(el);
      else if (ev.key === 'Enter') record(el);
    });
    el.addEventListener('blur', function () {
      record(el);
      setTimeout(function () { if (active && active.el === el) hide(el); }, 160);
    });
  }

  function sweep(root) {
    if (!root || !root.querySelectorAll) return;
    // 下拉挂在 body 上：输入框被重新渲染/移除后，清掉失去宿主的盒子，避免堆积
    document.querySelectorAll('body > .tr-name-history').forEach(function (b) {
      if (!b.__owner || !b.__owner.isConnected) {
        if (active && active.box === b) { active = null; }
        b.remove();
      }
    });
    root.querySelectorAll('input').forEach(bind);
    if (root.tagName === 'INPUT') bind(root);
  }

  document.addEventListener('mousedown', function (ev) {
    if (!active) return;
    if (ev.target === active.el || (active.box && active.box.contains(ev.target))) return;
    hide(active.el);
  });

  function start() {
    sweep(document);
    var mo = new MutationObserver(function (list) {
      list.forEach(function (m) {
        m.addedNodes.forEach(function (n) {
          if (n.nodeType !== 1) return;
          if (n.tagName === 'INPUT') bind(n);
          else sweep(n);
        });
      });
    });
    mo.observe(document.body, {childList: true, subtree: true});
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
