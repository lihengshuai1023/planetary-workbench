(async()=>{
  const s=window.archiveTest={},f=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms)),t=k=>$("tf-"+k);
  const check=(ok,label)=>{if(!ok)throw Error([label,t("message").textContent,t("weight-status").textContent,$("rv-message").textContent].join(" | "));};
  const until=async(fn,label,n=250)=>{for(let i=0;i<n;i++){if(fn())return;await wait(100);}check(false,label);};
  const snap=async name=>{await wait(400);if(f.snapshots){s.capture=name;await until(()=>!s.capture,name);}};
  function select(id,value){
    t(id).value=value;
    check(t(id).value===value,"选项缺失 "+id);
    t(id).dispatchEvent(new Event("change",{bubbles:true}));
  }
  try{
    await openTask(f.task);
    await window.productionUI.showRun(f["review-batch"]);
    await until(()=>t("open"),"像对运行未加载");
    t("open").click();
    await until(()=>t("dialog").open&&!t("weighting").options[2].disabled,"基线列表");
    t("min_angle").value="7";
    select("weighting","tune");
    t("check").click();await wait(100);
    check(t("message").classList.contains("error")&&t("start").disabled,"空调参版本");
    select("weight-base",f["review-aligned"]);
    check(t("fixed").disabled&&t("align").value==="vertical"&&t("min_angle").value==="10","锁定原始基线");
    select("tune-run",f["inspection-review-aligned-tune"]);
    check(t("tune-run").options.length===2&&t("dialog").scrollWidth<=t("dialog").clientWidth+2,"选项或界面宽度有误");
    await snap("weighting");
    t("check").click();
    await until(()=>!t("start").disabled||t("message").classList.contains("error"),"确认超时");
    check(!t("start").disabled&&t("checks").textContent.includes("424")&&t("checks").textContent.includes("0.1993"),"调参依据不清");
    await snap("weighting-plan");
    select("weighting","");
    check(t("min_angle").value==="7"&&!t("fixed").disabled&&t("start").disabled&&!t("checks").textContent,"恢复手工草案");
    t("close").click();
    await window.productionUI.showRun(f["review-tune"]);
    await until(()=>t("decisions"),"缺少复核入口");
    check(document.querySelector(".tf-weight-summary").textContent.includes("13,539"),"统计");
    t("decisions").click();
    await until(()=>$("rv-dialog").open&&$("rv-layers").querySelector('[data-layer="merged/decision"][aria-current="true"]'),"冲突判定图层");
    check($("rv-layers").textContent.includes("仅复核"),"候选角色");
    await snap("weighting-map");
    $("rv-close").click();
    await wait(100);
    t("compare").click();
    await until(()=>$("rv-dialog").open&&$("rv-run-b").value===f["review-aligned"]&&$("rv-layer-b").value==="merged/stereo","基线对照");
    $("rv-close").click();
    s.ok=true;
  }catch(e){s.error=String(e)+" "+e.stack;}finally{s.done=true;}
})();void 0;
