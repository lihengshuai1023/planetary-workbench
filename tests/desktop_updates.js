(async()=>{
  const out=window.archiveTest={done:false,ok:false};
  const by=id=>document.getElementById(id);
  const wait=async(test,reason)=>{
    for(let i=0;i<120;i++){
      if(test())return;
      await new Promise(resolve=>setTimeout(resolve,80));
    }
    throw new Error(reason+" "+by("update-state").textContent+" "+by("update-info").textContent);
  };
  async function shot(name){
    const panel=by("update-dialog");
    if(panel.scrollWidth>panel.clientWidth+2)throw new Error("更新窗口横向溢出");
    if(window.archiveFixture.snapshots){
      out.capture=name;
      await wait(()=>!out.capture,"截图超时");
    }
  }
  try{
    await wait(()=>!by("update-notice").hidden,"未显示自动提醒");
    if(by("update-dialog").open)throw new Error("自动检查不应弹出阻塞窗口");
    by("update-details").click();
    await wait(()=>by("update-dialog").open&&!by("update-download").hidden,"更新入口不可用");
    await shot("available");
    by("update-skip").click();
    await wait(()=>!by("update-dialog").open,"未跳过");
    by("usage-help").click();
    by("update-help").click();
    await wait(()=>!by("update-download").hidden,"手动检查未能恢复跳过的版本");
    by("update-download").click();
    await wait(()=>!by("update-pause").hidden,"找不到暂停下载");
    by("update-pause").click();
    await wait(()=>!by("update-download").hidden&&by("update-download").textContent==="继续下载","不能暂停下载");
    if(by("update-last").textContent.includes("已跳过"))throw new Error("恢复下载后仍提示已跳过");
    await shot("paused");
    by("update-download").click();
    await wait(()=>!by("update-discard").hidden,"下载未完成");
    await shot("prepared");
    by("update-discard").click();
    await wait(()=>by("update-discard").hidden,"不能取消切换");
    by("update-auto").click();
    await wait(()=>!by("update-auto").checked,"无法关闭自动更新");
    by("update-dialog").close();
    by("update-open").click();
    await wait(()=>by("update-dialog").open,"不能从版本号打开");
    out.ok=true;
  }catch(error){out.error=String(error);}
  out.done=true;
})();
