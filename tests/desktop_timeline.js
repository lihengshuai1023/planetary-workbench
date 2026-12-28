(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture,original=api;
  const t=id=>$("timeline-"+id),dialog=t("dialog"),rows=t("rows");
  const check=(ok,reason)=>{if(!ok)throw Error(reason+" / "+t("warning").textContent);};
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function wait(test,reason){
    for(let i=0;i<100;i++){if(test())return;await sleep(40);}
    check(false,reason);
  }
  const filter=(id,value)=>{
    t(id).value=value;
    t(id).dispatchEvent(new Event(id==="query"?"input":"change"));
  };
  const go=()=>window.workbenchView.showResults();
  const ready=()=>dialog.open&&!t("refresh").disabled;
  const click=source=>rows.querySelector('[data-source="'+source+'"] button').click();
  let failOnce=false,missingDownload=false,pending;
  api=async(path,method,body)=>{
    if(path.endsWith("/timeline")&&pending){
      const wait=pending;
      pending=null;
      return wait;
    }
    if(path.endsWith("/timeline")&&failOnce){failOnce=false;throw Error("离线故障测试");}
    if(path.endsWith("/timeline")&&missingDownload){
      const data=await original(path,method,body);
      data.items.push({source:"transfers",status:"failed",title:"已失效批次",summary:"",note:"",
        id:"missing",created_at:new Date().toISOString()});
      return data;
    }
    if(path==="tasks/"+f.task+"/commands")return {items:[],inputs:[],prefix:""};
    // The local fixture holds summary states only, without production snapshots.
    if(path==="tasks/"+f.task+"/production")return {items:[]};
    return original(path,method,body);
  };
  try{
    await openTask(f.task);go();
    t("open").click();
    await wait(ready,"打开时间线失败");
    check(rows.children.length===4&&rows.firstChild.dataset.run===f.command,"来源或顺序不符");
    check(t("warning").textContent.includes("2 条控制网")&&t("warning").textContent.includes("2 条命令"),"坏记录缺少说明");
    check(rows.scrollWidth<=rows.clientWidth+1&&dialog.scrollWidth<=dialog.clientWidth+1,"横向溢出");
    filter("status","problem");
    check(rows.children.length===2,"状态条件无效");
    filter("query","移动");
    check(rows.children.length===1&&rows.firstChild.dataset.run===f.audit,"错误筛选无效");
    click("audit");
    await wait(()=>$("run-dialog").open,"未打开审计报告");
    check($("run-detail").textContent.includes("文件已移动"),"错误报告不符");
    $("run-dialog").close();
    t("clear").click();
    filter("source","commands");
    click("commands");
    await wait(()=>$("cmd-history").querySelector('[data-run="'+f.command+'"]'),"未定位命令");
    check(!t("back").hidden&&$("cmd-runs").getAttribute("aria-pressed")==="true","缺少返回入口");
    t("back").click();
    await wait(ready,"返回失败");
    check(rows.children.length===1&&t("source").value==="commands","返回后丢失筛选条件");
    t("clear").click();
    click("control");
    await wait(()=>$("cn-history").value===f.control&&$("cn-message").textContent.includes("无共同匹配点"),"未定位构网诊断");
    t("back").click();
    await wait(ready,"从控制网返回失败");
    failOnce=true;
    t("refresh").click();
    await wait(()=>ready()&&t("warning").textContent.includes("离线故障测试"),"未提示刷新失败");
    t("refresh").click();
    await wait(()=>ready()&&rows.children.length===4,"重试未恢复");
    const detail=window.productionUI.showRun;
    let selected;
    window.productionUI.showRun=id=>{selected=id;};
    click("production");
    window.productionUI.showRun=detail;
    check(selected==="c".repeat(32),"未带入对应处理记录");
    check(!t("back").hidden,"影像处理详情缺少返回入口");
    missingDownload=true;
    t("back").click();
    await wait(ready,"未显示旧批次");
    click("transfers");
    await wait(()=>$("transfer-message").textContent.includes("已不可用"),"已删除批次缺少提示");
    missingDownload=false;
    t("back").click();
    await wait(ready,"从下载返回失败");
    filter("source","audit");
    let resolve;
    pending=new Promise(done=>{resolve=done;});
    t("refresh").click();
    check(t("refresh").disabled,"未处于刷新状态");
    dialog.close();
    await openTask(f.other);go();
    t("open").click();
    await wait(ready,"空任务加载失败");
    resolve({task_id:f.task,items:[],issues:["旧响应"]});
    await sleep(80);
    check(t("warning").hidden,"旧任务响应污染了当前任务");
    check(!t("source").value&&rows.textContent.includes("尚无运行记录"),"空任务或筛选隔离失败");
    dialog.close();state.ok=true;
  }catch(error){state.error=String(error);state.stack=error.stack;}
  finally{api=original;state.done=true;}
})();
