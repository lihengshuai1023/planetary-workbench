// WebKit 离线验收，仅使用临时目录中的小型 GeoTIFF 和模拟 PDS 响应。
(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const q=selector=>document.querySelector(selector);
  const click=id=>$(id).click();
  const visible=id=>$(id).getClientRects().length>0;
  const check=(ok,hint)=>{if(!ok)throw Error(hint);};
  const fill=(id,value)=>{
    $(id).value=value;
    $(id).dispatchEvent(new Event("input",{bubbles:true}));
  };
  async function until(test,stage){
    state.stage=stage;
    for(let i=0;i<230;i++){
      if(test())return;
      await delay(50);
    }
    throw Error(stage+" / "+["dem-status","dem-coverage","dem-stage","validation","status"].map(id=>$(id).textContent).join(" / "));
  }
  async function capture(id){
    if(!fixture.snapshots)return;
    await delay(260);
    state.capture=id;
    await until(()=>!state.capture,"窗口截图 "+id);
  }
  function verifyPhoto(){
    check(catalogPage?.selected===1&&products.filter(p=>p.selected).map(p=>p.id).join()==fixture.photo,
      "DEM 更改了本地输入勾选");
    check($("prod-chosen").children.length===1&&$("prod-chosen").textContent.includes(fixture.image),
      "DEM 更改了本次影像处理的输入");
  }
  async function bind(filename,revision){
    check(visible("dem-accept")&&!$("dem-accept").checked&&$("dem-bind").disabled,
      "必须确认米制高程才可绑定");
    click("dem-accept");
    check(!$("dem-bind").disabled,"勾选确认后仍无法绑定");
    click("dem-bind");
    await until(()=>!$("dem-dialog").open&&!saving&&!dirty&&current.revision===revision+1,"确认并保存 "+filename);
    check(current.reference_dem?.height_units==="m"&&current.reference_dem.height_reference==="sphere_1737400",
      "参考地形高程约定未保存");
    check(visible("prod-reference-file")&&$("prod-reference-file").textContent.includes(filename),
      "处理页未更新已绑定的参考 DEM");
    verifyPhoto();
  }
  try{
    await openTask(fixture.task);
    const initial=current.revision;
    q("[data-section=production-panel]").click();
    await until(()=>visible("prod-local-dem")&&visible("prod-lola"),"进入参考 DEM 正射模式");
    verifyPhoto();
    await capture("reference-start");
    click("prod-local-dem");
    await until(()=>$("dem-dialog").open&&visible("dem-path")&&!$("dem-check").disabled,"导入本地 DEM");
    fill("dem-path",fixture.imagePath);
    click("dem-check");
    await until(()=>!$("dem-check").disabled&&$("dem-status").classList.contains("error"),"原始影像不能充当参考 DEM");
    check(!visible("dem-candidate")&&$("dem-status").textContent.includes("GeoTIFF"),"未引导用户选择正确的数据");
    fill("dem-path",fixture.local);
    click("dem-check");
    await until(()=>visible("dem-candidate")&&!$("dem-check").disabled,"检查本地 DEM");
    check($("dem-filename").textContent===fixture.localName&&!current.reference_dem,"导入时不应自动绑定");
    check($("dem-properties").textContent.includes("160 米/像元"),"未展示本地 DEM 的实际分辨率");
    await capture("reference-local");
    await bind(fixture.localName,initial);
    const previous=current.reference_dem.product_id;
    click("prod-lola");
    await until(()=>visible("dem-products")&&!$("dem-query").disabled,"按研究区检索 LOLA");
    const radio=q('#dem-rows input[value="'+fixture.product+'"]');
    check(radio&&$("dem-download").disabled&&$("dem-rows").rows.length>=3,"应提供多种分辨率，待选后下载");
    radio.click();
    check(!$("dem-download").disabled&&$("dem-space").textContent,"下载前未显示空间需求");
    fill("dem-directory",fixture.output);
    await capture("reference-catalog");
    click("dem-download");
    await until(()=>visible("dem-candidate")&&$("dem-filename").textContent===fixture.product+".tif"
      &&!$("dem-accept").disabled,"下载并检查模拟 LOLA 产品");
    check(current.reference_dem.product_id===previous&&current.revision===initial+1,"下载时提前替换了参考 DEM");
    check($("dem-properties").textContent.includes("80 米/像元"),"未展示下载 DEM 的实际分辨率");
    await capture("reference-downloaded");
    await bind(fixture.product+".tif",initial+1);
    check(current.reference_dem.product_id!==previous,"未替换原绑定");
    await capture("reference-bound");
    q("[data-section=study-panel]").click();
    $("ref-box").open=true;
    click("study-local-dem");
    await until(()=>visible("dem-history")&&!$("dem-history").disabled,"从研究区查看已检查地形");
    check($("dem-history").options.length===3&&$("dem-history").value===current.reference_dem.product_id,
      "切换页面后候选或绑定丢失");
    click("dem-close");
    await openTask(fixture.free);
    const unbounded=current.revision;
    fixture.photo=fixture.free_photo;
    q("[data-section=production-panel]").click();
    await until(()=>visible("prod-local-dem")&&visible("prod-lola"),"切入无区任务");
    verifyPhoto();
    click("prod-lola");
    await until(()=>visible("dem-query")&&!$("dem-local-tab").disabled,"无区时不发起在线检索");
    check($("dem-query").disabled&&$("dem-download").disabled&&!current.region,"无区在线地形仍需指定范围");
    click("dem-local-tab");
    await until(()=>visible("dem-path")&&!$("dem-check").disabled,"无区也能导入文件");
    check($("dem-area").textContent.includes("无需")&&!visible("dem-edit"),"不应要求先画区");
    fill("dem-path",fixture.local);
    click("dem-check");
    await until(()=>visible("dem-candidate")&&!$("dem-check").disabled,"无区核对本地 DEM");
    check($("dem-coverage").textContent.includes("重叠")&&!current.reference_dem,"提示需与影像相交，不自动绑定");
    await capture("reference-no-region");
    await bind(fixture.localName,unbounded);
    check(!current.region&&$("prod-output-scope").value==="images","绑定不应画区或切换出图范围");
    window.workbenchView.show("workflow-panel");
    await until(()=>q("[data-wf=next]")&&!$("workflow-plan").disabled,"无区任务的下一步");
    check(!$("workflow-nodes").textContent.includes("绑定参考地形")&&
      $("workflow-nodes").textContent.includes("出图时核对覆盖"),"总览不应要求重复绑定");
    await capture("reference-no-region-board");
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  state.done=true;
})();
