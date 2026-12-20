/* 登录设置：改账号、改密码、退出登录 */
(function () {
  function $(id) { return document.getElementById(id); }

  function toast(msg, type) {
    if (typeof window.showToast === 'function') window.showToast(msg, type || 'info');
  }

  function showError(msg) {
    var el = $('loginSetError');
    if (el) el.textContent = msg || '';
  }

  function open() {
    var m = $('loginSettingsModal');
    if (!m) return;
    showError('');
    $('loginSetUser').value = '';
    $('loginSetOld').value = '';
    $('loginSetNew').value = '';
    $('loginSetConfirm').value = '';
    m.classList.add('active');
    if (typeof bindFloatFocus === 'function') bindFloatFocus(m);
    if (typeof bringFloatFront === 'function') bringFloatFront(m);
    fetch('api/auth/login_settings', {cache: 'no-store'})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.username) $('loginSetUser').value = d.username;
      })
      .catch(function () {});
  }

  function save() {
    var btn = $('loginSetSave');
    if (btn) btn.disabled = true;
    showError('');
    var body = {
      old_password: $('loginSetOld').value,
      username: ($('loginSetUser').value || '').trim(),
      new_password: $('loginSetNew').value,
      confirm_password: $('loginSetConfirm').value
    };
    fetch('api/auth/login_settings', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        return {ok: r.ok, d: d};
      });
    }).then(function (res) {
      if (btn) btn.disabled = false;
      if (!res.ok) {
        var detail = res.d && res.d.detail;
        showError((detail && detail.message) || '保存失败');
        return;
      }
      var m = $('loginSettingsModal');
      if (m) m.classList.remove('active');
      toast('登录设置已更新', 'success');
    }).catch(function (e) {
      if (btn) btn.disabled = false;
      showError('保存失败：' + e);
    });
  }

  function logout() {
    var btn = $('loginSetLogout');
    if (btn) btn.disabled = true;
    fetch('api/auth/logout', {method: 'POST'})
      .catch(function () {})
      .then(function () { location.href = 'login'; });
  }

  var openBtn = $('loginSettingsBtn');
  if (openBtn) openBtn.onclick = open;
  var saveBtn = $('loginSetSave');
  if (saveBtn) saveBtn.onclick = save;
  var logoutBtn = $('loginSetLogout');
  if (logoutBtn) logoutBtn.onclick = logout;
})();
