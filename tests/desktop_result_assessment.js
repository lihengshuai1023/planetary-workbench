(async()=>{
  const f=window.archiveFixture,state=window.archiveTest={},panel=$("prod-assessment");
  const el=sel=>panel.querySelector(sel),text=()=>panel.textContent;
  const original=api;
  const check=(test,why)=>{if(!test)throw Error(why+" · "+text()+" · "+$("rv-message").textContent);};
  async function until(fn,why){
    for(let i=0;i<110;i++){
      if(fn())return;
      await new Promise(resolve=>setTimeout(resolve,65));
    }
    check(false,why);
  }
  async function capture(name){
    if(!f.snapshots)return;
    state.capture=name;await until(()=>!state.capture,"留存界面");
  }
  const loaded=()=>!panel.hidden&&el(".qa-product");
  try{
    let calls=0;
    api=async(url,method,body)=>{
      if(url.endsWith("/view/quality")&&body?.assessment)calls++;
      return original(url,method,body);
    };
    await openTask(f.task);
    check(!calls,"打开任务即在后台开始逐图诊断");
    const run=await window.productionUI.showRun(f.run);
    await until(loaded,"未显示诊断");
    check(text().includes("内洞 1 处")&&text().includes("触边 1 处")&&text().includes("平面精度未检验"),"口径错误");
    check(/共缺 [0-9,]+ 格/.test(el(".qa-main").innerText),"摘要没有显示区内缺口总数");
    check(panel.scrollWidth<=panel.clientWidth+1,"面板溢出");
    state.height=panel.offsetHeight;
    await capture("summary");
    el("summary").click();
    check(el("details").open&&text().includes("384 格"),"未提供依据或误计内环");
    await window.productionUI.showRun(f.run);
    check(el("details").open&&calls===1,"重复读取或刷新折叠");
    await capture("evidence");
    el(".qa-locate").click();
    await until(()=>$("rv-dialog").open&&document.querySelectorAll("#rv-issue-rows [data-issue]").length===2,"定位缺口");
    check($("rv-issue-rows").textContent.includes("内洞")&&$("rv-issue-rows").textContent.includes("触边"),"查看器口径");
    $("rv-close").click();
    await until(()=>!$("rv-dialog").open&&loaded()&&calls>=2,"返回结果");
    el(".qa-check").click();
    await until(()=>$("rv-dialog").open&&!$("rv-xy-panel").hidden&&!$("rv-xy-edit").disabled,"开始平面检验");
    $("rv-close").click();
    await until(()=>!$("rv-dialog").open&&loaded()&&calls>=3,"退出检验");
    window.workbenchView.show("study-panel");
    await until(()=>panel.hidden,"切出后保留旧摘要");
    window.workbenchView.showResults();
    await until(loaded,"返回运行页没有恢复诊断");
    let release;
    api=(url,method,body)=>{
      if(!body?.assessment)return original(url,method,body);
      return new Promise(resolve=>{release=async()=>resolve(await original(url,method,body));});
    };
    $("prod-refresh").click();await until(()=>release&&!loaded(),"模拟迟到响应");
    window.resultAssessment.clear();await release();
    check(panel.hidden&&!text(),"迟到的诊断重新出现");
    api=async(url,method,body)=>{
      const d=await original(url,method,body);
      if(body?.assessment)d.products[0].sha256="0".repeat(64);
      return d;
    };
    window.resultAssessment.draw(run);
    await until(()=>text().includes("诊断未完成"),"未拒绝其他文件的结论");
    check(!el(".qa-view"),"无效版本仍可打开");
    api=original;
    el("button").click();
    await until(loaded,"重新取证后未恢复");
    const mocked={...run,completed:f.examples.map(({id,kind,label,sha256})=>
      ({id,kind,label,files:[{role:"product",sha256}],result:{}}))};
    api=async(url,method,body)=>{
      if(!body?.assessment)return original(url,method,body);
      return {...mocked,run:f.run,version:"c".repeat(64),
        products:body.assessment.steps.map(id=>f.examples.find(p=>p.id===id))};
    };
    window.resultAssessment.draw(mocked);
    await until(()=>panel.querySelectorAll(".qa-product").length===2,"高程和正射未分开");
    check(text().includes("高程仅单轨")&&text().includes("纯立体 71%")&&text().includes("最终 98%")&&
      text().includes("可用影像 90%")&&text().includes("显示有值 100%"),"立体、回退或样本混淆");
    check(panel.scrollWidth<=panel.clientWidth+1,"两行摘要溢出");
    const dem=el('[data-step="merged"]'),dom=el('[data-step="display"]');
    check(dem.querySelector(".qa-locate").textContent==="定位风险"&&
      dom.textContent.includes("点「核查空间风险」"),"入口与缺口和空间风险的操作说明不一致");
    const view=window.resultView.show,checkHeight=window.heightCheckUI.open;
    let jump=null;
    try{
      window.resultView.show=(_run,id,params)=>{jump={id,params};};
      dem.querySelector(".qa-locate").click();
      check(jump?.id==="merged/product"&&jump.params.reason==="conflict"&&
        jump.params.full&&!jump.params.category,"总数定位未指向全部冲突");
      let grid;
      window.heightCheckUI.open=async(_run,step)=>{grid=step.result.raster?.resolution_m;};
      dem.querySelector(".qa-check").click();
      check(grid===5&&!mocked.completed[0].result.raster,"旧版检验入口未读取原格距或改动运行快照");
    }finally{window.resultView.show=view;window.heightCheckUI.open=checkHeight;}
    await capture("two-products");
    const select=el("select");
    check(select.closest(".qa-group")===dom.closest(".qa-group")&&
      !dem.closest(".qa-group").contains(select),"正射选择应贴近正射诊断");
    select.focus();
    select.value="o2";select.dispatchEvent(new Event("change"));
    await until(()=>el('[data-step="o2"]'),"未按选择切换正射");
    check(document.activeElement===select,"切换影像后应保留选择框焦点");
    check(!text().includes("显示有值 100%")&&text().includes("高程仅单轨"),"上一幅统计串入新图");
    api=original;
    window.resultAssessment.draw({...run,invalid_steps:{mosaic:"过期"}});
    check(text().includes("失效")&&!el(".qa-view"),"失效的成果保留了诊断");
    window.resultAssessment.draw(run);
    await until(loaded,"恢复正常运行");
    state.ok=true;
  }catch(e){state.error=e.message;state.stack=e.stack;}
  finally{api=original;state.done=true;}
})();
