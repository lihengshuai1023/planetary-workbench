"use strict";
// 浏览器模式可复制标签页，sessionStorage 相同也要分别统计各页的使用状态。
(() => {
  let page=null;
  function notify(state) {
    if(!page)return;
    fetch("/api/browser", {method:"POST", keepalive:true,
      headers:{"Content-Type":"application/json", Authorization:"Bearer "+(sessionStorage.getItem("workbench-token")||"")},
      body:JSON.stringify({state,page})}).catch(()=>{});
  }
  const alive=()=>notify("open");
  window.addEventListener("pageshow",()=>{
    // 从前进、后退缓存中恢复也算一次新访问，旧访问的迟到通知不能关闭它。
    const bytes=crypto.getRandomValues(new Uint8Array(16));
    page=Array.from(bytes,b=>b.toString(16).padStart(2,"0")).join("");
    alive();
  });
  window.addEventListener("pagehide",()=>{
    notify("closing");
    page=null;
  });
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)alive();});
  setInterval(alive,60000);
})();
