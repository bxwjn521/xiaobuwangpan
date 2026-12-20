/* 手机版 / 电脑版切换
   - 服务端按 UA 和 cookie 选择页面
   - 本脚本只负责写 cookie 并刷新
   - 电脑版按钮挂到 <html> 下，固定在屏幕底部
   - 手机版按钮挂到 #rot 旋转容器内，跟随画面一起旋转，位于内容底部居中 */
(function(){
  var btn = document.getElementById('uiModeSwitch');
  if(!btn) return;

  // 手机版 iframe 内不显示切换按钮，也不做 iPad 跳转
  if(location.search.indexOf('embed=1') !== -1){
    btn.style.display = 'none';
    return;
  }

  var rot = document.getElementById('rot');
  if(document.body && document.body.contains(btn)){
    (rot || document.documentElement).appendChild(btn);
  }

  var target = btn.getAttribute('data-mode') || 'mobile';
  btn.addEventListener('click', function(){
    try{
      document.cookie = 'ui_mode=' + target + '; Max-Age=31536000; Path=/; SameSite=Lax';
    }catch(e){}
    location.href = './';
  });

  // iPadOS 的 UA 与 Mac Safari 相同，服务端分不出来，这里补一次识别
  try{
    var ua = navigator.userAgent || '';
    var isIPad = /Macintosh/.test(ua) && navigator.maxTouchPoints > 1;
    var onMobilePage = document.body && document.body.classList.contains('mobile-body');
    var hasChoice = document.cookie.indexOf('ui_mode=') !== -1;
    if(isIPad && !onMobilePage && !hasChoice){
      document.cookie = 'ui_mode=mobile; Max-Age=31536000; Path=/; SameSite=Lax';
      location.href = './';
    }
  }catch(e){}
})();
