(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture,original=api;
  const q=s=>document.querySelector(s),next=()=>q("[data-wf=next]"),go=()=>window.workbenchView.show("workflow-panel");
  const check=(ok,reason)=>{if(!ok)throw Error(reason+" / "+$("workflow-nodes").textContent.slice(0,140));};
  const ready=()=>!$("workflow-plan").disabled&&next();
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function wait(test,reason){
    for(let i=0;i<120;i++){if(test())return;await sleep(50);}
    check(false,reason);
  }
  async function route(){
    $("wf-route").value="mosaic";$("wf-route").dispatchEvent(new Event("change"));
    await wait(()=>ready()&&$("wf-route").value==="mosaic","切换镶嵌预览");
  }
  let auditStatus=null;
  async function reviewBefore(){
    const mode="dom_fusion",defaults={coverage:0,stages:[{mode,settings:{blend:"adaptive"}}]};
    const job={id:"offline",info:{title:"测试正射",summary:"仅检查接续设置"}};
    let saved;
    async function request(op,data){
      if(op==="chain_defaults")return {defaults,current:saved,prior:saved?"frozen":null,
        previous:{items:[{id:"previous",created:"2026-12-20",stages:defaults.stages}]}};
      if(saved)check(data.prior==="frozen","未核对接续设置的版本");
      if(op==="chain_check")return {hash:"test",recipe:{...data.recipe,output_shape:[8,8],estimated_mib:1}};
      if(op==="chain_save"&&data.hash==="test"){saved=data.recipe;return {};}
      throw Error("意外的调度操作 "+op);
    }
    await computeChain.open(job,request,()=>{});
    const stop=$("cc-review-"+mode);
    check(stop&&!stop.checked,"默认接续不应额外暂停");
    stop.click();$("cc-check").click();
    await wait(()=>!$("cc-save").disabled,"接续复核未通过");
    check($("cc-hint").textContent.includes("需复核"),"未说明复核位置");
    $("cc-save").click();
    await wait(()=>!$("cc-dialog").open,"设置未保存");
    check(saved.pause_before.join()===mode,"保存的暂停点有误");
    await computeChain.open(job,request,()=>{});
    check($("cc-review-"+mode).checked,"重开丢失暂停点");
    $("cc-versions").value="0";$("cc-load").click();
    check($("cc-review-"+mode).checked,"载入历史参数清掉了人工复核");
    $("cc-check").click();
    await wait(()=>!$("cc-save").disabled,"历史参数重查失败");
    $("cc-close").click();
  }
  api=async(path,method,body)=>{
    const data=await original(path,method,body);
    if(auditStatus){
      if(method!=="POST"&&path.endsWith("/runs")){
        data[0].status=auditStatus;
        data[0].error=auditStatus==="failed"?"属性核验样例错误":"";
      }
      if(path.endsWith("/workflow-board"))data.audit.status=auditStatus;
    }
    return data;
  };
  try{
    await openTask(f.task);go();
    await wait(()=>ready()&&next().textContent==="打开文件审计","初次审计");
    check(q(".wf-path")?.textContent.includes("属性审计"),"缺少本路线的生产步骤");
    next().click();$("start-audit").click();
    await wait(()=>$("runs").textContent.includes("属性审计完成"),"临时文件未审计完成");
    $("audit-dialog").close();
    await wait(()=>ready()&&next().textContent==="查看清单","关闭审计未更新任务总览");
    auditStatus="running";$("audit-open").click();await loadRuns();
    $("audit-dialog").close();
    await wait(()=>ready()&&next().textContent==="查看进度","后台检查未显示进度");
    auditStatus="failed";
    await wait(()=>ready()&&next().textContent.includes("重试")&&q(".wf-next").textContent.includes("样例错误"),"后台失败未更新总览");
    auditStatus="cancelled";await loadRuns();
    await wait(()=>ready()&&next().textContent.includes("重试")&&q(".wf-next").textContent.includes("已取消"),"取消不可见");
    auditStatus=null;await loadRuns();
    await wait(()=>ready()&&next().textContent==="查看清单","终态未刷新");
    await api("tasks/"+f.task+"/selection","PUT",{ids:f.ids.slice(1)});
    $("audit-open").click();await loadRuns();$("audit-dialog").close();
    await wait(()=>ready()&&next().textContent==="打开文件审计","等量换景仍使用旧审计");
    await openTask(f.other);go();await wait(ready,"空任务总览");await route();
    check(next().textContent==="导入本地影像"&&q(".wf-path")?.textContent.includes("可跳过"),"无研究区应可直接导入");
    next().click();
    await wait(()=>!$("input-panel").hidden,"无区未直达本地输入");
    go();await wait(ready,"返回无区域总览");await route();
    q("[data-card=region] button").click();
    setRegion({kind:"rectangle",bounds:{west:10,east:11,south:-81,north:-80}});
    check(await saveTask(),"区域未保存");
    const resume=$("wf-region-return");
    check(!resume.hidden&&resume.textContent.includes("继续镶嵌"),"保存区域未提供返回操作");
    resume.click();
    await wait(()=>ready()&&next().textContent==="导入本地影像","未回到镶嵌准备");
    check(q(".wf-path")?.textContent.includes("镶嵌")&&!q("[data-wf=follow]"),"预览路线不应自动接续");
    check($("wf-route").value==="mosaic"&&current.goal==="catalog"&&resume.hidden,"预览改变任务或返回按钮未清除");
    $("wf-restore").click();await wait(ready,"恢复任务路线");
    check($("wf-route").value==="catalog","任务路线未恢复");
    await route();q("[data-card=region] button").click();
    setRegion({kind:"rectangle",bounds:{west:10,east:11,south:-82,north:-80}});
    check(await saveTask()&&!resume.hidden,"编辑已存区域未保留路线");
    await openTask(f.task);go();await wait(ready,"任务切换未完成");
    check(resume.hidden&&$("wf-route").value==="catalog","换任务后残留返回动作");
    await reviewBefore();
    state.ok=true;
  }catch(error){state.error=String(error);state.stack=error.stack;}
  finally{api=original;state.done=true;}
})();
