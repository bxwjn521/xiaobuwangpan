/* 手机版外壳：把 2560 宽的桌面页面整体缩放到手机屏幕
   - 竖屏：外层再旋转 90°，保证看到的是横向桌面
   - 横屏：直接缩放
   - 页面内部仍按 2560 宽排版，媒体查询与 2K 桌面一致 */
(function(){
  var rot = document.getElementById('rot');
  var scaleDiv = document.getElementById('scaleDiv');
  var frame = document.getElementById('appFrame');
  var DESIGN_W = 1920;

  function isPortrait(){
    // 外壳只给手机使用，按屏幕方向判断即可，避免 pointer 检测不一致
    return window.matchMedia('(orientation: portrait)').matches;
  }

  function layout(){
    var W = window.innerWidth;
    var H = window.innerHeight;
    var portrait = isPortrait();

    if(portrait){
      // 旋转后的画布：宽 = 屏幕高，高 = 屏幕宽
      rot.style.width = H + 'px';
      rot.style.height = W + 'px';
      rot.style.transform = 'rotate(90deg) translateY(-100%)';
      var s = H / DESIGN_W;
      var stageH = W / s;
      scaleDiv.style.transform = 'scale(' + s + ')';
      frame.style.width = DESIGN_W + 'px';
      frame.style.height = stageH + 'px';
    }else{
      rot.style.width = W + 'px';
      rot.style.height = H + 'px';
      rot.style.transform = 'none';
      var s2 = W / DESIGN_W;
      var stageH2 = H / s2;
      scaleDiv.style.transform = 'scale(' + s2 + ')';
      frame.style.width = DESIGN_W + 'px';
      frame.style.height = stageH2 + 'px';
    }
  }

  layout();
  window.addEventListener('resize', layout);
  window.addEventListener('orientationchange', function(){ setTimeout(layout, 300); });

  function inject(){
    try{
      var doc = frame.contentDocument;
      if(!doc || !doc.head || !doc.body) return;
      if(doc.__mInjected) return;
      doc.__mInjected = true;
      doc.documentElement.classList.add('mobile-page');
      doc.body.classList.add('mobile-body');

      var st = doc.createElement('style');
      st.textContent = [
        '#uiModeSwitch{display:none!important}',
        'html{scrollbar-width:none;-ms-overflow-style:none}',
        '::-webkit-scrollbar{width:0;height:0}'
      ].join('');
      doc.head.appendChild(st);

      var css = doc.createElement('link');
      css.rel = 'stylesheet';
      css.href = 'static/m/mobile.css?v=20261119a9';
      doc.head.appendChild(css);

      var js = doc.createElement('script');
      js.src = 'static/js/mobile-touch.js?v=20261126a7';
      doc.body.appendChild(js);

      var sel = doc.createElement('script');
      sel.src = 'static/js/mobile-select.js?v=20261119a1';
      doc.body.appendChild(sel);

      // v758：弹窗层级 / 拖动由 iframe 内 index.html 的 modal-drag.js 统一处理，不再重复注入
    }catch(e){}
  }

  frame.addEventListener('load', inject);
  inject();
})();
