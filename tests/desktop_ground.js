(async()=>{
  const t=window.archiveTest={},fixture=window.archiveFixture;
  const el=id=>$("cn-"+id),delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function wait(check,step,n=650){
    t.stage=step;
    for(let i=0;i<n;i++){if(check())return;await delay(100);}
    t.dialog=[$("workspace").dataset.view,$("prod-runs").value,$("prod-detail").hidden,$("prod-ground-network").textContent,el("guided").checked,el("chosen").children.length,el("build-note").textContent];
    throw Error(step+" / "+[el("message"),el("stage"),$("prod-error")].map(q=>q.textContent).join("|"));
  }
  const snap=async key=>{
    await delay(500);
    if(fixture.snapshots){t.capture=key;await wait(()=>!t.capture,"截图 "+key);}
  };
  function assert(v,m){if(!v)throw Error(m);}
  try{
    await openTask(fixture.task);
    document.querySelector("[data-section=results-panel]").click();
    const handoff=$("prod-ground-network");
    const runs=$("prod-runs");
    if(fixture.production){
      await wait(()=>[...runs.options].some(o=>o.value===fixture.production),"定位原正射");
      if(runs.value!==fixture.production){
        runs.value=fixture.production;
        if(!$("prod-detail").hidden){
          runs.dispatchEvent(new Event("change"));
          assert($("prod-detail").hidden,"切换版本期间仍显示旧操作");
        }else runs.dispatchEvent(new Event("change"));
      }
    }
    await wait(()=>!$("prod-detail").hidden&&!handoff.hidden&&!handoff.disabled,"正射运行");
    handoff.click();
    await wait(()=>el("guided").checked&&el("chosen").children.length===3&&!el("plan").disabled,"带入正射与相机");
    assert(el("normal").hidden&&el("import-box").hidden,"模式隔离");
    if(fixture.production)assert(el("ground-info").textContent.includes(fixture.production.slice(0,8)),"正射版本");
    el("guided").click();assert(!el("normal").hidden,"直接构网");
    el("guided").click();
    assert(el("ground-holdout").value==="tune"&&el("ground-split").textContent.includes("调参"),"预留用途");
    if(fixture.layoutOnly){
      const layout=el("layout");
      assert(!layout.hidden&&el("layout-network").options.length,"没有可选的历史分区");
      layout.open=true;
      el("layout-check").click();
      await wait(()=>!el("layout-check").disabled&&!el("layout-apply").hidden,"无换算值 "+el("layout-info").textContent);
      layout.scrollIntoView({block:"center"});
      await snap("layout-source");
      el("layout-apply").click();
      assert(el("layout-info").textContent.includes("已采用")&&el("layout-apply").hidden,"未应用分组参数");
      t.spacing=el("ground-block").value;t.holdout=el("ground-holdout").value;
      assert(el("ground-parallel").value==="1"&&el("parallel-note").hidden,"旧版默认顺序");
      el("ground-parallel").value="2";
      el("ground-parallel").dispatchEvent(new Event("change"));
      assert(!el("parallel-note").hidden,"并行说明");
      el("plan").click();await wait(()=>el("report").open,"换算后预览");
      const text=el("report-body").textContent;
      assert(text.includes("正射格宽 "+t.spacing+" px（")&&text.includes("拟合"),"方案缺少地面格宽与分组 "+text.slice(0,180));
      assert(text.includes("同时匹配上限 2 对"),"缺少并行上限");
      await snap("layout-plan");el("report-close").click();
      el("ground-seed").dispatchEvent(new Event("input",{bubbles:true}));
      assert(!el("layout-info").textContent.includes("已采用")&&el("layout-apply").hidden,"设置变更后应丢弃旧换算值");
      t.ok=true;return;
    }
    el("ground-holdout").value="both";el("ground-holdout").dispatchEvent(new Event("change"));
    assert(el("ground-split").textContent.includes("终检"),"预留提示");
    assert(el("gradient-fields").hidden&&el("gradient-search").disabled,"默认梯度范围不参与校验");
    if(fixture.gradient){
      el("gradient").click();
      assert(!el("gradient-fields").hidden&&!el("gradient-search").disabled,"显示方向梯度选项");
      el("gradient-search").value="28";
      el("gradient").click();assert(el("gradient-search").disabled,"停用方向梯度");
      el("gradient").click();
    }
    el("guided-box").scrollIntoView({block:"center"});await snap("ground-inputs");
    el("plan").click();
    await wait(()=>el("report").open,"核验计划");
    assert(el("report-body").textContent.includes("共同有值 / 拟合纹理（格）"),"格网预估");
    assert(el("report-body").textContent.includes("调参与终检分格保留"),"方案未冻结留出用途");
    if(fixture.gradient)assert(el("report-body").textContent.includes("方向梯度搜索半径 28 px"),"方法和半径未固化");
    await snap("ground-plan");
    el("report-close").click();
    el("start").click();
    await wait(()=>!el("activity").hidden,"构网启动");
    await wait(()=>!el("review").hidden&&!el("bundle").disabled&&el("summary").textContent.includes("终检"),"构网运行",3100);
    t.summary=el("summary").textContent;
    assert(/调参 [1-9]/.test(t.summary)&&/终检 [1-9]/.test(t.summary),"缺少分组 "+t.summary);
    const quality=[...el("summary").querySelectorAll("button")].find(b=>b.textContent.includes("质量详情"));
    quality.click();
    const log=el("report-body").querySelector("details");
    log.open=true;
    await wait(()=>log.textContent.includes("留出"),"诊断");
    if(fixture.gradient)assert(log.textContent.includes("方向梯度"),"没有方向梯度提名和统计");
    t.stats=log.textContent.slice(0,700);
    await snap("ground-links");
    el("report-close").click();
    const edits=el("edits");
    edits.selectedIndex=1;edits.dispatchEvent(new Event("change"));
    await wait(()=>$("cme-dialog").open&&!$("cme-evidence").hidden,"原图量测依据");
    $("cme-evidence").open=true;
    assert($("cme-purpose").disabled,"空间分组没有固定");
    t.reprojection=$("cme-evidence").textContent;
    await delay(900);await snap("ground-check");
    $("cme-close").click();t.ok=true;
  }catch(e){t.error=e.message+" / "+e.stack;}
  finally{t.done=true;}
})();void 0;
