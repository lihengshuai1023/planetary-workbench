(async()=>{
  const s=window.archiveTest={},f=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const p=k=>$("prod-"+k),t=k=>$("tf-"+k),actual=()=>p("pair-state").querySelector(".pr-actual");
  const check=(ok,label)=>{if(!ok)throw Error([label,p("hint").textContent,t("message").textContent,
    p("pair-state").textContent.slice(0,500)].join(" | "));};
  const until=async(fn,label,n=240)=>{for(let i=0;i<n;i++){if(fn())return;await wait(100);}check(false,label);};
  const snap=async name=>{await wait(300);if(f.snapshots){s.capture=name;await until(()=>!s.capture,name);}};
  async function show(id,text){
    await window.productionUI.showRun(id);
    await until(()=>p("runs").value===id&&actual()?.textContent.includes(text),"没有载入 "+text);
    const box=actual();
    box.querySelector("details").open=true;
    check(box.scrollWidth<=box.clientWidth+2,"复核证据行横向溢出");
    check(box.textContent.includes("独立绝对精度仍须检验"),"误差估算边界不明");
    box.scrollIntoView({block:"start"});
  }
  try{
    await openTask(f.task);
    await show(f.pairs,"选片预估");
    const rows=[...p("pair-state").querySelectorAll(".pp-row")];
    check(rows.length>=2&&rows.every(r=>["预计通过","DEM","直接落点"].every(v=>r.textContent.includes(v))),"每对预测结果未与实算并列");
    await snap("pair-measured");
    t("open").click();
    await until(()=>t("dialog").open&&t("from-review"),"融合计划没有带入入口");
    t("min_angle").value="1";
    t("from-review").click();
    check(+t("min_angle").value===10&&+t("maximum_sigma").value===10&&+t("pixel_sigma").value===.5&&
      +t("position_sigma").value===.5,"参数没有沿用复核假设");
    check(t("start").disabled&&!t("fill").checked&&!+t("interpolate_m").value,"不应默认开启补缺或运行");
    check(t("list").textContent.includes("预估")&&t("dialog").scrollWidth<=t("dialog").clientWidth+2,"融合列表或布局");
    await snap("pair-reuse");
    t("check").click();
    await until(()=>!t("start").disabled||t("message").classList.contains("error"),"融合检查超时",1200);
    check(!t("start").disabled,"融合设置不可用");
    t("from-review").click();
    check(t("start").disabled,"重新带入设置后没有清除已检查方案");
    t("close").click();
    await show(f.fusion,"选片预估与融合实算");
    check(["纯立体","互不共景","最终完整率","补缺只计完整率","直接落点","局部插值"].every(v=>actual().textContent.includes(v)),"缺少纯立体及补缺区分");
    await snap("pair-observed");
    await show(f.pairs,"预估中待核验");
    check(!actual().textContent.includes("最终完整率"),"错误沿用上一批次结果");
    s.ok=true;
  }catch(e){s.error=e.message+" "+e.stack;}
  finally{s.done=true;}
})();void 0;
