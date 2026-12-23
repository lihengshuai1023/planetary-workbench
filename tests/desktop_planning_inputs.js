(async()=>{
  const t=window.archiveTest={},f=window.archiveFixture,view=window.workbenchView;
  const q=s=>document.querySelector(s),next=()=>q("[data-wf=next]");
  const check=(v,why)=>{if(!v)throw Error(why+" "+$("wf-hint").textContent+" "+$("status").textContent);};
  async function wait(test,msg){
    t.stage=msg;
    for(let i=0;i<160;i++){if(test())return;await new Promise(r=>setTimeout(r,55));}
    check(false,msg);
  }
  const ready=()=>!$("workflow-plan").disabled&&next();
  try{
    await openTask(f.task);
    $("name").value="调整后的任务";
    $("name").dispatchEvent(new Event("input"));
    view.show("workflow-panel");
    check(!next()&&$("wf-hint").textContent.includes("未保存"),"草稿进入规划");
    q("#workflow-nodes button").click();
    await wait(()=>ready()&&!saving&&!dirty,"保存并检查");
    check($("wf-route").value==="dem"&&next().textContent.includes("带入影像"),"没有推荐双景处理");
    await api("tasks/"+f.task+"/selection","PUT",{ids:f.ids.slice(0,1)});
    next().click();
    await wait(()=>$("wf-hint").textContent.includes("发生变化"),"勾选变化需重新检查");
    check(!$("workflow-panel").hidden,"误跳转处理");
    $("workflow-plan").click();
    await wait(ready,"复查单景");
    check(next().textContent.includes("立体像对"),"仍提示双景已就绪");
    await api("tasks/"+f.task+"/selection","PUT",{ids:f.ids});
    $("workflow-plan").click();
    await wait(ready,"复查双景");
    next().click();
    await wait(()=>!$("production-panel").hidden,"进入处理页");
    const selected=window.productionUI.auxiliaryInputs();
    check(selected.mode==="dem"&&selected.ids.slice().sort().join()===f.ids.slice().sort().join(),"带入了错误数据");
    check($("prod-start").disabled,"尚未检查的输入可直接启动");
    await window.productionUI.showRun("0".repeat(32));
    check($("prod-detail").hidden&&$("prod-message").textContent.includes("缺失"),"错误记录未提示");
    view.show("workflow-panel");await wait(ready,"返回处理规划");
    $("workflow-plan").click();
    await openTask(f.other);
    view.show("workflow-panel");await wait(ready,"打开另一任务");
    check($("wf-route").value==="catalog"&&!q("[data-card=network]")&&next().textContent==="在线检索","跨任务残留");
    t.ok=true;
  }catch(e){t.error=String(e);t.stack=e.stack;}
  t.done=true;
})();
