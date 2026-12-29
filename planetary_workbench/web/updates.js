"use strict";
window.softwareUpdates=(()=>{
  const el=id=>document.getElementById("update-"+id);
  const dialog=el("dialog");
  let current={},ticket=0,poll,notice,notified="";
  const size=n=>n<1000?n+" B":n<1e6?(n/1e3).toFixed(1)+" kB":(n/1e6).toFixed(2)+" MB";
  const busy=s=>["checking","downloading"].includes(s.phase);
  function render(s,announce){
    current=s;
    const waiting=!!s.pending,available=["available","manual"].includes(s.phase)&&!waiting;
    const busyNow=busy(s),download=s.phase==="downloading",paused=s.phase==="paused";
    const heading=waiting?"v"+s.pending+" 已准备好":available?"发现新版本 v"+s.latest:
      ({checking:"正在检查新版本…",current:"目前没有更新的正式版",error:"暂时无法更新",
        downloading:s.pausing?"正在保存下载进度…":"正在下载 v"+s.latest,paused:"v"+s.latest+" 下载已暂停",idle:"行星摄影测量工作台"})[s.phase];
    const next="请先保存工作。关闭所有工作台窗口且后台任务结束后，下次启动将自动切换版本。";
    let info=s.message||"仅检查 GitHub 上的正式版。下载前会先征求你的确认。";
    if(!s.installed)info="当前从源码启动，仅支持查询版本。更新源码请使用原来的开发方式。";
    if(s.phase==="checking")info="正在查询 GitHub 发布记录，可关闭窗口继续工作。";
    if(s.phase==="available")info="预计下载 "+size(s.total)+"，更新 "+s.changed+" 个文件，复用 "+s.reused+" 个。仅更新主程序，保留任务、数据和科研环境。"+next;
    if(s.phase==="manual")info=s.installed?"此版本需要安装包，请到 GitHub 发布页下载并解压到新目录。保留原工作目录。":info;
    if(download)info=size(s.done||0)+" / "+size(s.total||0)+" · 可关闭此面板继续工作。中断时将保留下载进度。";
    if(paused)info="已下载 "+size(s.done||0)+" / "+size(s.total||0)+"，可随时继续下载。";
    if(s.phase==="error")info=s.error;
    if(waiting)info=next+" 现有任务不会被暂停，继续使用原来的启动入口即可。";
    el("state").textContent=heading;
    el("version").textContent="当前版本 "+s.version+(s.installed?" · Linux":" · 源码");
    el("info").textContent=info;
    el("info").classList.toggle("error",s.phase==="error");
    el("notes").hidden=!available||!s.notes;
    el("notes").textContent=s.notes||"";
    el("progress").hidden=!busyNow&&!paused;
    if((download||paused)&&s.total){el("progress").max=s.total;el("progress").value=s.done||0;}
    else el("progress").removeAttribute("value");
    el("auto").checked=s.auto;
    el("auto").parentElement.hidden=!s.installed;
    el("auto").disabled=busyNow;
    el("last").textContent=[s.last?"上次检查 "+new Date(s.last*1000).toLocaleString("zh-CN"):"",
      s.skipped&&s.skipped!==s.latest?"已跳过 v"+s.skipped:""].filter(Boolean).join(" · ");
    el("back").hidden=waiting||busyNow||!s.previous;
    el("back").textContent="回退至 v"+s.previous;
    el("later").hidden=el("skip").hidden=!available||!s.installed;
    el("discard").hidden=!waiting;
    el("pause").hidden=!download||waiting;
    el("pause").disabled=!!s.pausing;
    el("download").hidden=waiting||!(s.phase==="available"||s.retry||paused);
    el("download").textContent=paused?"继续下载":s.retry?"重试下载":"下载更新";
    el("check").hidden=waiting||busyNow||s.phase==="available";
    el("check").classList.toggle("primary",el("download").hidden);
    el("dot").hidden=!available&&!waiting&&!download&&!paused;
    el("dot").textContent=waiting?"待启用":download?"更新中":paused?"更新已暂停":"有新版";
    if(dialog.open||!available&&!waiting)el("notice").hidden=true;
    if(announce&&!dialog.open&&(available||waiting)&&notified!==heading){
      notified=heading;
      el("hint").textContent=heading;
      el("notice").hidden=false;
      clearTimeout(notice);
      notice=setTimeout(()=>{el("notice").hidden=true;},12000);
    }
  }
  async function send(action,body={},announce=false){
    const n=++ticket;
    clearTimeout(poll);
    try{
      const s=await (action?api("updates/"+action,"POST",body):api("updates"));
      if(ticket!==n)return;
      render(s,announce);
      if(busy(s))poll=setTimeout(()=>send("",{},announce),700);
      return s;
    }catch(error){
      if(ticket===n&&dialog.open){
        el("info").textContent=error.message;
        el("check").hidden=false;
      }
    }
  }
  function open(check=false){
    el("notice").hidden=true;
    el("releases").href="https://github.com/lihengshuai1023/planetary-workbench/releases/latest";
    if(!dialog.open)dialog.showModal();
    send(check?"check":"",{},true);
  }
  el("open").onclick=el("details").onclick=()=>open();
  el("help").onclick=()=>{$("usage-guide").close();open(true);};
  el("check").onclick=()=>send("check",{},true);
  el("download").onclick=()=>send("download",{version:current.latest},true);
  el("pause").onclick=()=>send("pause",{version:current.latest},true);
  el("auto").onchange=()=>send("auto",{value:el("auto").checked});
  el("discard").onclick=()=>send("discard",{version:current.pending});
  el("dismiss").onclick=()=>{el("notice").hidden=true;};
  el("back").onclick=()=>{
    if(confirm("下次空闲启动时回退到 v"+current.previous+"？本次工作和任务数据不变。"))
      send("rollback",{version:current.previous});
  };
  for(const id of ["later","skip"])el(id).onclick=async()=>{
    if(await send(id,{version:current.latest}))dialog.close();
  };
  async function daily(){
    if(!busy(current)&&!dialog.open&&current.auto)await send("daily",{},true);
  }
  return {async start(){
    const s=await send("ready",{},true);
    if(!s?.installed)return;
    await daily();
    setInterval(daily,60*60*1000);
  }};
})();
