(async()=>{
  const metrics=[];
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const click=id=>$(id).click(),q=selector=>document.querySelector(selector);
  const all=selector=>Array.from(document.querySelectorAll(selector));
  const visible=el=>el?.getClientRects().length>0;
  const check=(ok,detail)=>{if(!ok)throw Error(detail);};
  const event=(id,value,type="change")=>{$(id).value=value;$(id).dispatchEvent(new Event(type,{bubbles:true}));};
  async function until(check,detail){
    for(let n=0;n<120;n++){if(check())return;await wait(50);}
    throw Error([detail,...["sm-feedback","ef-review","an-message","status"].map(id=>$(id).textContent)].join("，"));
  }
  async function capture(name){
    if(!fixture.snapshots)return;
    await wait(320);state.capture=name;await until(()=>!state.capture,"等待截图");
  }
  async function open(tid,n){
    await openTask(tid);
    q("[data-section=online-search-panel]").click();
    await until(()=>onlinePage?.total_loaded===n&&!onlineBusy&&!$("smart-list").disabled,"加载 "+n+" 条检索");
  }
  async function show(button,paired=false){
    button.click();
    await until(()=>$("effective-dialog").open&&visible(q("#ef-map .ol-viewport"))&&q("#ef-layers input"),"叠加有效区");
    check($("ef-layers").textContent.includes("实际预览")&&$("ef-layers").textContent.includes("原始足迹"),"原图与足迹缺失");
    if(paired){const value=parseFloat($("ef-review").textContent.split(" · ")[1]);
      check(Math.abs(value-50)<0.6,"交集应接近 50%，实际 "+value);}
    await capture(paired?"effective-pair":"effective-single");
    await until(()=>metrics.some(r=>r.view==="south"&&r.draw&&r.events.includes("imageloadend")),"极区栅格图层未绘制");
    check(metrics.every(v=>v.inv.every(Number.isFinite)&&v.p.every(Number.isFinite)&&Math.hypot(v.p[0]-v.ref[0],v.p[1]-v.ref[1])<50),"投影与研究区中心错位");
    click("ef-fit-all");click("ef-fit");
    event("ef-alpha",55,"input");q("#ef-layers input").click();
    click("ef-choose");
    await until(()=>!onlineBusy&&onlinePage.selected_count===(paired?2:1),"勾选同步");
    click("ef-close");
    await until(()=>!q("#ef-map .ol-viewport"),"关闭有效区");
  }
  async function calculate(){
    click("sm-run");
    await until(()=>visible($("sm-review"))&&!$("sm-run").disabled&&q("#sm-layers input")&&
      q("#sm-picks .sm-row")&&!$("sm-apply").disabled,"生成推荐方案");
    check(all("#sm-options button").length===2,"应有两个对比方案");
  }
  async function apply(){
    click("sm-apply");
    await until(()=>visible($("sm-current"))&&!$("sm-run").disabled,"保存选片方案");
    check($("smart-dialog").open&&!$("manifest-panel").getClientRects().length,"保存后应停留在此页");
  }
  try{
    window.addEventListener('error',evt=>{state.jsError=evt.message;});
    state.size=[innerWidth,innerHeight];state.dark=matchMedia("(prefers-color-scheme: dark)").matches;
    const overlay=MoonMap.PairMap.prototype.overlay;

    MoonMap.PairMap.prototype.overlay=function(grid,url,opacity){
      const result=overlay.call(this,grid,url,opacity),source=result.getSource(),proj=source.getProjection(),view=this.map.getView();
      const rec={view:this.viewKey,events:[],p:ol.proj.transform([0,0],proj,view.getProjection()),ref:view.getCenter(),
        inv:ol.proj.transform(view.getCenter(),view.getProjection(),proj)};
      metrics.push(rec);
      source.on(["imageloadstart","imageloadend","imageloaderror"],e=>rec.events.push(e.type));
      result.on("postrender",e=>rec.draw=true);
      return result;
    };
    await open(fixture.task,51);
    const region=JSON.stringify(regionDraft);
    await capture("effective-online");
    await show(q("#online-results .ef-value"));
    event("online-effective",1);
    await until(()=>!onlineBusy&&onlinePage.matched===2,"有效区门槛应在分页前筛选");
    click("online-pairs");
    await until(()=>$("analysis-dialog").open&&!$("an-review").disabled,"进入像对");
    if($("an-selected").checked)click("an-selected");
    const min=q("#an-filter [name=min_effective]");
    min.value="1";min.dispatchEvent(new Event("input",{bubbles:true}));
    click("an-review");
    await until(()=>visible(q("#an-list .ef-value"))&&all("#an-list tr").length===1,"像对共同有效筛选");
    click("an-effective-sort");
    await until(()=>$("an-order").value==="effective_desc"&&!$("an-close").disabled,"像对共同有效排序");
    const originalRow=q("#an-list .ef-value");
    await show(originalRow,true);
    check(originalRow.isConnected&&!$("an-smart").disabled&&q("#an-list .an-pick").textContent==="已勾选两景"&&
      $("an-selection-toggle").textContent.includes("2 景"),"勾选后应原位标记两景，不能重算整张像对表");
    click("an-smart");
    await until(()=>$("smart-dialog").open&&$("sm-mode").value==="stereo","进入立体推荐");
    click("smart-close");click("an-close");
    check(!dirty&&JSON.stringify(regionDraft)===region,"有效区预览不应修改研究区");
    // 首先仅修改任务名称，保存后范围仍一致，应沿用选片条件重算。
    const original=onlineSession;
    event("name","南极 · 修改名称","input");
    click("smart-list");event("sm-target",80,"input");click("sm-run");
    await until(()=>visible($("sm-review"))&&!$("sm-run").disabled&&visible($("sm-fix")),"有草稿时提供保存操作");
    check($("sm-apply").hidden&&$("sm-fix").textContent.includes("保存任务")&&visible($("sm-next")),"保存前不应误导应用方案");
    check($("sm-run").textContent==="计算预览"&&!$("sm-run").classList.contains("primary"),"草稿状态下应突出保存并核对范围");
    await capture("smart-save-first");
    click("sm-fix");
    await until(()=>!dirty&&visible($("sm-apply"))&&!$("sm-apply").disabled&&!$("sm-run").disabled,"范围相同应保存并自动重算");
    check(onlineSession===original&&$("sm-target").value==="80","同一区域应沿用原检索及目标");
    click("smart-close");
    // 修改范围后需要用户明确启动重新检索，禁止自动发起搜索或套用旧勾选。
    setRegion({...regionDraft,extent:[-14000,65000,14000,93000]});
    click("smart-list");event("sm-mode","stereo");event("sm-target",81,"input");
    click("sm-fix");
    await until(()=>!saving&&!dirty&&visible($("sm-fix"))&&$("sm-fix").textContent.includes("重新检索"),"研究区变化后应有重新检索入口");
    check(onlineSession===original&&$("sm-apply").hidden&&visible($("sm-region")),"旧范围只能预览");
    click("sm-run");
    await until(()=>!$("sm-run").disabled&&visible($("sm-fix"))&&visible($("sm-review")),"旧范围计算结果仍需指明重新检索");
    check($("sm-next").textContent.includes("仅供预览")&&$("sm-summary").textContent.includes("预览"),"旧范围覆盖达标也应仅供预览");
    await capture("smart-recheck-region");
    click("sm-fix");
    await until(()=>onlineSession!==original&&onlinePage?.effective_current&&$("smart-dialog").open&&!onlineBusy,"重新检索后回到智能选片");
    check($("sm-mode").value==="stereo"&&$("sm-target").value==="81"&&!$("sm-only").checked,"应保留参数并清除新检索的仅勾选限制");
    check(onlinePage.selected_count===0&&[...$("online-history").options].some(o=>o.value===original),"保留原检索，新检索应独立");
    click("smart-close");
    event("online-history",original);
    await until(()=>!onlineBusy&&onlinePage?.total_loaded===51&&onlinePage.selected_count===2,"返回原检索应恢复原来的两景勾选");
    await open(fixture.reuse,2);
    click("smart-list");
    click("sm-targets");
    await until(()=>$("targets-dialog").open,"打开生产目标");
    event("tg-budget",0,"input");
    click("tg-lola");
    const priorFill=$("tg-lola").checked;
    event("tg-preset","trial");
    check($("tg-budget").value==="0"&&$("tg-lola").checked===priorFill,"预设改变了预算或补缺授权");
    click("tg-lola");
    event("tg-budget","","input");
    event("tg-coverage",70,"input");
    event("tg-dom_m",3,"input");
    event("tg-horizontal_m",8,"input");
    await capture("targets");
    click("tg-save");
    await until(()=>!$("targets-dialog").open&&$("sm-target").readOnly&&$("sm-target").value==="70","共用最新目标");
    await calculate();
    check(/新增 0 景/.test($("sm-summary").textContent),"本地已有的景应首先选中");
    await until(()=>metrics.some(r=>r.view==="global"&&r.draw&&r.events.includes("imageloadend")),"赤道叠加未绘制");
    await capture("smart-local");
    const fills=$("sm-additions");
    check(fills&&fills.textContent.includes("需再下载 1 景")&&$("sm-layers").textContent.includes("当前候选可补"),"缺口和新增费用应同时可见");
    fills.open=true;
    const locateSite=async(root,index=1)=>{
      const field=q(root+" .sm-gap-locator select");
      check(field?.options.length>1,"缺少连续缺口定位入口");
      const initial=metrics.length;
      field.value=String(index);field.dispatchEvent(new Event("change",{bubbles:true}));
      await until(()=>metrics.length>initial&&metrics.at(-1).draw,"未显示所选缺口");
      check(field.closest("label").nextElementSibling.textContent.includes("缺口 #1"),"未更新候选和未知面积");
    };
    await locateSite("#sm-additions");
    check(fills.textContent.includes("中新增一次覆盖")&&fills.textContent.includes("格达到要求"),"没有局部补缺贡献");
    const mark=all("#sm-additions button").find(v=>v.textContent==="看补缺范围");
    const start=metrics.length;
    mark.click();
    await until(()=>metrics.length>start&&metrics.at(-1).draw&&mark.getAttribute("aria-pressed")==="true","未显示可补位置");
    mark.click();
    check(mark.getAttribute("aria-pressed")==="false","应能单独清除补缺范围");
    all("#sm-additions button").find(v=>v.textContent==="保留组合并补选").click();
    await until(()=>!$("sm-run").disabled&&visible($("sm-review"))&&$("sm-summary").textContent.includes("新增 1 景"),"保留当前本地影像并补选");
    check($("sm-lock").value.split(",").length===2&&!downloadManifest,"补选只锁定两景，不应自动保存清单");
    event("sm-lock","","input");
    await calculate();
    check($("sm-summary").textContent.includes("新增 0 景"),"解除后应恢复本地方案");
    await apply();
    check(!downloadManifest&&catalogPage.selected===1,"全本地时不应增加下载项");
    click("sm-process");
    await until(()=>!$("smart-dialog").open&&visible($("production-panel"))&&window.productionUI.auxiliaryInputs().ids.length===1,"复核并载入本地输入");
    check($("prod-res").value==="3"&&$("prod-targets").textContent.includes("v1"),"处理范围没有应用已保存目标");
    click("prod-targets");
    await until(()=>$("targets-dialog").open,"从生产修改目标");
    event("tg-coverage",100,"input");event("tg-max_gap_m2",0,"input");
    click("tg-save");
    await until(()=>!$("targets-dialog").open&&$("prod-targets").textContent.includes("v2"),"新目标版本");
    click("prod-smart");
    await until(()=>visible($("sm-current"))&&!$("sm-run").disabled,"重开已应用方案");
    check($("sm-target").value==="100"&&$("sm-current").textContent.includes("v1"),"旧方案版本未保留");
    await calculate();
    check(/新增 1 景/.test($("sm-summary").textContent),"混合方案只应补一景");
    await capture("smart-mixed");
    await apply();
    check(downloadManifest?.files?.length===1&&downloadManifest.files[0].filename.includes("117027073"),"清单只能包含第二景的缺项");
    await capture("smart-saved");
    await until(()=>$("sm-history").options.length===3&&!$("sm-history").disabled,"选片历史版本缺失");
    event("sm-history","1");
    await until(()=>visible($("sm-current"))&&!$("sm-run").disabled&&$("sm-current").textContent.includes("历史方案 1")&&$("sm-current").textContent.includes("v1"),"恢复第一版选片及保存时目标");
    check(!visible($("sm-process"))&&!q("#sm-current button[data-process]"),"历史版本不能直接运行");
    q("#sm-current summary").click();
    await until(()=>visible(q("#sm-current .ol-viewport")),"保存时地图与未知区域");
    await locateSite("#sm-current");state.gapSites=true;
    await capture("smart-history");
    click("smart-close");
    await open(fixture.task,51);check(!targetsUI.saved(),"切换任务不能串用目标");
    await open(fixture.reuse,2);
    check(targetsUI.saved()?.version===2,"重开任务应自动恢复生产目标");
    click("prod-targets");
    await until(()=>$("targets-dialog").open,"重开设置");
    click("tg-disable");
    await until(()=>!$("targets-dialog").open&&!targetsUI.saved()&&!$("sm-target").readOnly,"停用后恢复手动填写");
    q("#online-results .ef-value").click();
    await until(()=>$("effective-dialog").open&&q("#ef-layers input")&&!$("ef-project").disabled,"准备单景本地投影");
    click("ef-project");
    await until(()=>!$("effective-dialog").open&&visible($("production-panel"))&&$("prod-mode").value==="geometry"&&productionUI.auxiliaryInputs().ids.length===1,"粗投影载入");
    await open(fixture.spares,4);
    click("smart-list");event("sm-mode","stereo");event("sm-compare","stability");event("sm-target","20","input");
    await calculate();
    check($("sm-options").textContent.includes("稳定性"),"备选策略未应用");
    let spare=all("#sm-picks details").find(d=>d.textContent.includes("备用像对"));
    check(!!spare,"无备用像对");spare.open=true;
    spare.scrollIntoView({block:"nearest"});
    await capture("pair-options");
    const reserve=spare.querySelector("input[data-reserve]");
    const outage=reserve.closest(".sm-row").querySelector(".sm-outage");
    outage.querySelector("summary").click();
    check(outage.open&&outage.textContent.includes("影响 1 个主对")&&outage.textContent.includes("个百分点"),"未分开估算两次曝光的替代能力");
    outage.open=false;
    reserve.click();
    const threshold=reserve.closest(".sm-row").querySelector("input[type=number]");
    check(visible(threshold)&&$("sm-reserve-summary").textContent.includes("保留 1 对备用"),"没有备用汇总");
    threshold.value="110";threshold.dispatchEvent(new Event("input"));
    check($("sm-apply").disabled,"备用启用门槛不能超过100");
    threshold.value="76.5";threshold.dispatchEvent(new Event("input"));
    check(!$("sm-apply").disabled,"改正门槛应恢复保存");
    await apply();
    check($("sm-saved-backups").textContent.includes("76.5%"),"没有保留主备关系及门槛");
    check(q("#sm-saved-backups .sm-outage")?.textContent.includes("影响 1 个主对"),"已保存备用缺少曝光影响");
    state.standbys=downloadManifest?.files?.length;
    check(state.standbys>=1&&state.standbys<=4,"备用清单应按本地和共享景去重");
    await calculate();
    spare=$("sm-reserves");spare.open=true;
    const swap=Array.from(spare.querySelectorAll("button")).find(b=>b.textContent==="替换并重算");
    check(!!swap,"不能替换备用对");swap.click();
    await until(()=>!$("sm-run").disabled&&visible($("sm-review"))&&$("sm-exclude").value&&$("sm-lock").value,"替换并重算");
    check($("sm-picks").textContent.includes($("sm-lock").value.replace("+"," ＋ ")),"锁定替代对未入选");
    click("smart-close");
    check(!state.jsError,state.jsError);
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  state.done=true;
})();
