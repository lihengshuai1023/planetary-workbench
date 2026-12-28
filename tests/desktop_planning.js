(async()=>{
  const t=window.archiveTest={},f=window.archiveFixture;
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const q=selector=>document.querySelector(selector),qa=s=>Array.from(document.querySelectorAll(s));
  const check=(value,msg)=>{if(!value)throw Error(msg+" "+$("wf-hint").textContent+" "+$("status").textContent);};
  async function wait(test,msg){
    t.stage=msg;
    for(let i=0;i<200;i++){if(test())return;await delay(55);}
    check(false,msg);
  }
  const ready=()=>!$("workflow-plan").disabled&&q("[data-wf=next]");
  async function capture(name){
    for(const p of [$("workflow-panel"),$("workflow-nodes"),...qa(".wf-card")])
      check(p.scrollWidth<=p.clientWidth+1,"超出窗口 "+name+" "+p.className);
    if(!f.snapshots)return;
    await delay(180);t.capture=name;await wait(()=>!t.capture,"截图 "+name);
  }
  async function choose(key,value){
    const select=$("wf-"+key);
    select.value=value;check(select.value===value,"找不到计划或运行 "+value);
    select.dispatchEvent(new Event("change"));
    await wait(ready,"选择 "+value);
  }
  async function show(){
    window.workbenchView.show("workflow-panel");
    await wait(ready,"打开处理规划");
  }
  try{
    await openTask(f.task);
    await show();
    await choose("route","stereo_dom");
    await choose("focus",f.dom_fusion);
    check(qa(".wf-card[data-run]").map(r=>r.dataset.run).join()===[f.id,f.terrain_fusion,f.final_ortho,f.dom_fusion].join(),"四级来源不匹配");
    const body=$("workflow-nodes").textContent;
    check(body.includes("546")&&body.includes("纯立体")&&body.includes("终检"),"缺少边界证据");
    const frozen=qa(".wf-path li").find(el=>el.textContent.includes("上游正射"));
    check(frozen?.textContent.includes("3 景")&&!body.includes("0 景 · 已冻结"),"应按 DOM 实际引用的正射成果统计");
    await capture("history");
    await choose("focus","current");
    check(!q(".wf-card[data-run]"),"历史状态残留");
    await capture("current");
    $("wf-targets").click();
    await wait(()=>$("targets-dialog").open,"打开目标");
    $("targets-dialog").close();await delay(140);await wait(ready,"返回规划");
    check($("wf-focus").value==="current","选择丢失");
    for(const [id,dialog,next,child] of [[f.id,"tf","DEM 融合"],[f.terrain_fusion,"dt","最终正射",f.final_ortho],[f.final_ortho,"dt","DOM 融合",f.dom_fusion]]){
      await choose("focus",id);
      const action=q("[data-wf=next]");
      check(action.textContent.includes(next),"接续操作不匹配 "+action.textContent);
      action.click();
      if(child&&action.textContent.startsWith("查看")){
        await wait(()=>ready()&&$("wf-focus").value===child,"定位已经完成的"+next);
        check(!$(dialog+"-dialog").open&&q('.wf-card[data-run="'+child+'"]'),"完成接续后应定位确切下游版本");
        continue;
      }
      await wait(()=>$(dialog+"-dialog").open,"打开"+next);
      check($("prod-runs").value===id,"没有载入指定版本");
      $(dialog+"-close").click();await show();
    }
    await choose("focus",f.dom_fusion);
    q("[data-wf=next]").click();
    await wait(()=>$("rv-dialog").open,"查看覆盖缺口");
    check($("prod-runs").value===f.dom_fusion,"成果版本不符");
    $("rv-dialog").close();
    t.ok=true;
  }catch(e){t.error=String(e);t.stack=e.stack;}
  t.done=true;
})();
