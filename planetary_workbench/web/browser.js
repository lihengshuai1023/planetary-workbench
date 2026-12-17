"use strict";
// 仅在浏览器模式加载。允许刷新，离开页面后释放本地端口。
(() => {
  function notify(state) {
    fetch("/api/browser", {method:"POST", keepalive:true,
      headers:{"Content-Type":"application/json", Authorization:"Bearer "+(sessionStorage.getItem("workbench-token")||"")},
      body:JSON.stringify({state})}).catch(()=>{});
  }
  const alive=()=>notify("open");
  window.addEventListener("pageshow",alive);
  window.addEventListener("pagehide",()=>notify("closing"));
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)alive();});
  setInterval(alive, 60000);
})();
