(async()=>{
  const s=window.archiveTest={},f=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const p=k=>$("prod-"+k),x=k=>$("cam-change-"+k);
  const check=(ok,label)=>{if(!ok)throw Error([label,p("hint").textContent,x("dialog").querySelector('[role="status"]').textContent].join(" | "));};
  const until=async(fn,label,n=220)=>{for(let i=0;i<n;i++){if(fn())return;await wait(100);}check(false,label);};
  const snap=async name=>{await wait(300);if(f.snapshots){s.capture=name;await until(()=>!s.capture,name);}};
  function choose(v){
    x("select").value=v;
    x("select").dispatchEvent(new Event("change",{bubbles:true}));
  }
  try{
    await openTask(f.task);
    await window.productionUI.showRun(f.source);
    await until(()=>x("open")&&p("runs").value===f.source,"DOM 与关联相机");
    x("open").click();
    await until(()=>x("select")?.options.length>2,"没有替代版本");
    check(x("dialog").textContent.includes(f.batch.slice(0,8)),"未追溯原批次");
    check(x("branches").textContent.includes("地形融合")&&x("branches").textContent.includes("DOM 融合"),"没有下游影响范围");
    const wanted=[...x("select").options].find(o=>o.text.includes(f.updated.slice(0,8)));
    check(wanted,"没有列出通过核验的替代解");
    choose(wanted.value);choose("");
    await wait(250);
    check(x("apply").disabled&&!x("impact").textContent,"迟到响应覆盖新选择");
    choose(wanted.value);
    await until(()=>!x("apply").disabled,"切换检查");
    const msg=x("impact").textContent;
    check(msg.includes("3 对")&&msg.includes("平移改正")&&msg.includes("指向表"),"相机变化明细");
    check(x("dialog").scrollWidth<=x("dialog").clientWidth+2,"影响范围对话框横向溢出");
    await snap("camera-impact");
    x("close").click();await wait(100);
    check(!x("dialog").open&&p("runs").value===f.source,"关闭预览不应切换");
    await window.productionUI.showRun(f.batch);
    await until(()=>x("open")&&p("runs").value===f.batch,"多对入口");
    x("open").click();await until(()=>x("select")?.options.length>2,"重开");
    choose([...x("select").options].find(o=>o.text.includes(f.updated.slice(0,8))).value);
    await until(()=>!x("apply").disabled,"再次预演");
    x("apply").click();
    await until(()=>!x("dialog").open&&p("pair-review")&&!p("pair-batch").hidden,"新版本未载入");
    check(p("solution").textContent.includes(f.updated.slice(0,8))&&p("solution").textContent.includes(f.batch.slice(0,8)),"引用信息");
    check(p("pair-batch").querySelectorAll(".pp-row").length===3&&p("margin").value==="192","像对顺序和参数丢失");
    check(!p("bundle").checked&&p("bundle").disabled&&!p("cal").checked&&p("start").disabled,"不应自动定标、平差或启动");
    p("plan").click();await until(()=>p("hint").textContent.includes("重新复核"),"旧版复核不应直接沿用");
    p("pair-review").click();
    await until(()=>$("pr-source").textContent.includes(f.updated.slice(0,8)),"没有带入改正相机");
    check(+$("pr-spacing").value===10&&+$("pr-rmse").value===10&&+$("pr-visibility_m").value===600&&+$("pr-step").value===8,"原复核参数未带入");
    await snap("camera-recheck");
    $("pr-close").click();
    s.ok=true;
  }catch(e){s.error=String(e)+" "+e.stack;}finally{s.done=true;}
})();
