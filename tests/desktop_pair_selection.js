(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const click=id=>$(id).click(),q=selector=>document.querySelector(selector);
  const all=selector=>Array.from(document.querySelectorAll(selector));
  const visible=el=>el?.getClientRects().length>0;
  const rows=()=>all("#an-list tr"), scenes=row=>Array.from(row.querySelectorAll(".an-scene"));
  const idOf=el=>el.textContent.match(/M\d+S/)?.[0];
  const threshold=q("#an-filter [name=min_overlap]");
  const viewport=()=>q("#an-footprint-map .ol-viewport");
  const selected=()=>all("#an-selection-list button.an-remove");
  const check=(ok,detail)=>{if(!ok)throw Error(detail);};

  async function until(check,detail){
    state.step=detail;
    for(let n=0;n<180;n++){if(check())return;await wait(50);}
    throw Error(detail+"，"+$("an-message").textContent+" "+$("an-scope").textContent+" "+$("status").textContent);
  }
  async function capture(name){
    if(!fixture.snapshots)return;
    await wait(320);state.capture=name;await until(()=>!state.capture,"等待截图");
  }
  async function checkSmartScope(){
    const [a,b,c]=onlinePage.items.slice(0,3).map(row=>row.id);
    await selectOnline([a,b],true);
    click("smart-list");
    await until(()=>$("smart-dialog").open,"打开智能选片");
    check($("sm-only").checked&&!$("sm-min_angle").value,"只勾选两景时优先核对唯一像对");
    $("sm-target").value="20";$("sm-target").dispatchEvent(new Event("input",{bubbles:true}));
    const compute=async()=>{
      click("sm-run");
      await until(()=>visible($("sm-review"))&&!$("sm-run").disabled&&!$("sm-apply").disabled,"初筛可保存方案");
      return $("sm-picks").innerText;
    };
    const first=await compute();
    check(visible($("sm-jump"))&&$("sm-jump").textContent.includes("像对"),"应从方案栏直接查看入选像对");
    click("sm-jump");
    const picked=q("#sm-picks [data-picked]");
    check(picked.open&&document.activeElement===picked.querySelector("summary")&&$("sm-jump").textContent.includes("返回"),
      "跳到入选组合后应聚焦明细并可返回");
    click("sm-jump");
    check($("sm-results").scrollTop===0&&$("sm-picks").innerText===first&&!$("sm-apply").disabled,"回到覆盖图不能改变方案");
    const explained=q("#sm-feedback .sm-counts details:last-child");
    check(!explained.open&&explained.querySelector("summary").textContent==="合格 1 对 · 本方案选用 1 对","区分合格和入选像对");
    explained.querySelector("summary").click();
    check(visible(explained.querySelector("p"))&&explained.innerText.includes("手动配对")&&
      explained.innerText.includes("纹理")&&explained.innerText.includes("同一景"),"像对计数需说明共同成像要求和影像复用");
    explained.open=false;
    click("sm-manual");click("an-close");await wait(80);
    check(visible($("sm-review"))&&!$("sm-apply").disabled,"未改勾选时应保留智能方案");
    click("sm-only");
    check(!visible($("sm-jump"))&&!$("sm-summary").textContent&&$("sm-next").textContent.includes("重新计算"),
      "条件改变应收起旧名单，只提示一次重算");
    const whole=await compute();
    check(first!==whole&&$("sm-min_angle").value==="10","范围扩大后应采用整批推荐门槛");
    click("smart-close");await wait(60);click("smart-list");
    await until(()=>$("smart-dialog").open,"重开智能选片");
    check(!$("sm-only").checked&&$("sm-min_angle").value==="10"&&await compute()===whole,"同检索重开应沿用候选范围、门槛与成员");
    click("sm-only");await compute();
    click("sm-manual");
    await selectOnline([a],false);await selectOnline([c],true);
    click("an-close");
    await until(()=>$("sm-apply").disabled&&!visible($("sm-review"))&&$("sm-feedback").textContent.includes("已失效"),"数量相同换景也应使推荐失效");
    check($("sm-target").value==="20"&&$("sm-only").checked,"换景后应保留智能选片的目标与范围");
    click("sm-only");click("smart-close");await wait(60);
    await selectOnline([b,c],false);
  }
  async function count(n){
    const label=new RegExp("勾选\\s*"+n+"\\s*景");
    await until(()=>!onlineBusy&&!$("an-close").disabled&&onlinePage.selected_count===n&&
      label.test($("an-scope").textContent),"勾选数应同步为 "+n);
  }
  async function review(){
    if($("an-selected").checked)click("an-selected");
    threshold.value="30";
    threshold.dispatchEvent(new Event("input",{bubbles:true}));
    click("an-review");
    await until(()=>visible($("an-results"))&&rows().length===3&&!$("an-close").disabled,"筛选 3 对");
  }
  function verifyRows(ids){
    check(visible($("an-results"))&&threshold.value==="30"&&rows().length===3,"筛选值或结果被重置");
    for(const row of rows()){
      const lines=scenes(row);
      check(lines.length===2,"每行应显示两景");
      let matched=0;
      for(const line of lines){
        const id=idOf(line);
        check(id&&line.classList.contains("is-selected")===ids.includes(id),"单景勾选标记错误 "+line.textContent);
        if(ids.includes(id))matched++;
      }
      check(row.classList.contains("is-selected")===(matched===2)&&
        row.classList.contains("is-partial")===(matched===1),"共享影像所在行的状态错误 "+row.textContent);
    }
    check(all("#online-results input:checked").length===ids.length,"主表第一页勾选数不同步");
  }
  async function preview(ids){
    await until(()=>visible(viewport())&&visible($("an-legend"))&&
      ids.every(id=>$("an-legend").textContent.includes(id)),"地图或两景图例缺失 "+ids);
  }
  async function closePreview(){
    click("an-preview-close");
    await until(()=>!visible(viewport()),"关闭位置预览");
  }
  async function selectionList(ids){
    if(!visible($("an-selection-list")))click("an-selection-toggle");
    await until(()=>visible($("an-selection-list"))&&selected().length===ids.length&&
      ids.every(id=>$("an-selection-list").textContent.includes(id)),"跨页已勾选清单不完整 "+ids);
  }
  async function returnToPairs(){
    if(visible($("an-selection-list")))click("an-selection-toggle");
    await until(()=>!visible($("an-selection-list")),"返回像对列表");
  }
  async function saveCombination(n){
    await until(()=>visible($("an-combo-save"))&&!$("an-combo-save").disabled,"联合预览保存入口");
    check($("an-to-manifest").textContent.includes(n+" 景")&&$("an-to-manifest").disabled===(n===0),
      "普通保存按钮应只对应跨页勾选");
    check($("an-combo-difference").textContent.includes("组合外 "+n+" 景"),"应明示组合外的影像");
    const previous=downloadManifest?.id;
    click("an-combo-save");
    await until(()=>$("an-combo-dialog").open&&!$("an-combo-apply").disabled,"组合缺项预览");
    const members=[...new Set(rows().slice(0,2).flatMap(r=>scenes(r).map(idOf)))];
    check(members.length===3&&$("an-combo-list").rows.length===3&&
      members.every(id=>$("an-combo-list").textContent.includes(id))&&
      !$("an-combo-list").textContent.includes(fixture.other),"预览应只有组合内三景");
    click("an-combo-apply");
    await until(()=>!$("an-combo-close").disabled&&downloadManifest?.manual_pairs&&downloadManifest.id!==previous,
      "保存组合清单");
    check(downloadManifest.files.length===6&&members.every(id=>downloadManifest.files.some(f=>f.filename===id+"E.cub"))&&
      !downloadCart.file_count&&onlinePage.selected_count===n,"三景共享文件去重，普通勾选和待选文件不应改变");
    const plan=await api(onlineBase()+"/smart-plan");
    check(plan.groups.length===2&&plan.items.length===3&&plan.manifest_id===downloadManifest.id,"组片方案未关联清单");
    check($("saved-manifest-summary").textContent.includes("已保存像对组合清单"),"应明确显示独立组合清单");
    if(n===0){
      check(plan.options.target===50&&plan.satisfied&&plan.coverage>=50,"组合跨越目标后未按 50% 判为达标");
      click("an-combo-plan");
      await until(()=>$("smart-dialog").open&&visible($("sm-current"))&&!$("sm-run").disabled&&
        $("sm-current").textContent.includes("手动组合")&&$("sm-current").textContent.includes("主像对 2 对"),
        "重新打开已保存的像对组合");
      check($("sm-target").value==="50","已保存组合未还原目标");
      await capture("pair-target-saved");
      click("sm-run");
      await until(()=>visible($("sm-review"))&&!$("sm-run").disabled,"保留目标重算组合");
      check($("sm-next").textContent.includes("目标 50%")&&$("sm-summary").textContent.includes("达到预计目标")&&
        $("sm-summary").textContent.includes("2 对"),"已达标的组合应保留两对，不应额外增对");
      state.checkpoint="pair-target-recomputed";
      await capture("pair-target-recomputed");
      click("smart-saved");
      await until(()=>!$("sm-run").disabled&&visible($("sm-download-pairs"))&&$("sm-target").value==="50","重开组合");
      click("sm-download-pairs");
      await until(()=>$("transfer-dialog").open&&!$("analysis-dialog").open,"组合清单确认窗口");
      check($("transfer-plan").textContent.includes("像对组合清单")&&
        all("#transfer-choices input:checked").length===6&&!$("transfer-choices").textContent.includes(fixture.other),
        "下载确认窗口只能包含组合内的文件");
      q('[data-close="transfer-dialog"]').click();
      await until(()=>!$("transfer-dialog").open&&!$("sm-lock").value,"关闭后不应污染普通选片的锁定条件");
      const otherManifest=await api("tasks/"+current.id+"/analysis/smart-plan","POST",{manifest_id:"not-current"});
      check(!otherManifest.items,"旧清单不得引用新方案");
      await window.selectionUI.resumeStereo(plan.manifest_id);
      check($("smart-dialog").open&&visible($("sm-download-pairs"))&&$("sm-current").textContent.includes("主像对 2 对"),"按组片清单返回原组合");
      click("smart-close");
      await until(()=>!$("smart-dialog").open&&!$("sm-lock").value,"检查组片后恢复锁定条件");
      await window.selectionUI.resumeRegistered(plan.manifest_id,true);
      check($("smart-dialog").open&&visible($("sm-current"))&&$("sm-target").value==="50"&&
        $("sm-current").textContent.includes("主像对 2 对"),"登记后按清单重开应保留手动目标和原组合");
      click("smart-close");
      await until(()=>!$("smart-dialog").open&&!$("sm-lock").value,"登记交接返回后恢复锁定条件");
      return;
    }else click("an-combo-close");
    verifyRows([]);
  }
  const layerBox=name=>q("[data-layer="+name+"]");
  function mapPage(panel,enabled=true){
    q("[data-section="+panel+"]").click();
    const online=panel==="online-search-panel",local=panel==="input-panel";
    check(!$(panel).hidden&&editor.searchLayer.getVisible()===(online&&enabled)&&
      editor.catalogLayer.getVisible()===(local&&enabled)&&editor.previewLayer.getVisible()===online,
      panel+" 地图足迹图层串页或开关状态丢失");
    check(layerBox("searchLayer").closest("label").hidden===!online&&
      layerBox("catalogLayer").closest("label").hidden===!local,"图层开关与当前页面不符 "+panel);
    const canLocate=enabled&&((local&&catalogPage?.selected)||(online&&editor.searchProducts?.length));
    check($("fit-selected").hidden===!canLocate,"定位入口与当前页面或图层不符 "+panel);
  }
  function toggleLayer(name,enabled){
    click("basemap-button");
    const box=layerBox(name);
    check(visible(box)&&!box.disabled&&box.checked!==enabled,"图层开关不可用 "+name);
    box.click();
    check(editor[name].getVisible()===enabled,"手动开关未生效 "+name);
    click("basemap-button");
  }
  async function localSelection(){
    const localCount=()=>editor.catalogSource.getFeatures().length;
    const onlineCount=()=>editor.searchSource.getFeatures().length;
    mapPage("online-search-panel");
    check(onlineCount()===2,"跨页选择的在线足迹应保留");
    mapPage("input-panel");
    click("catalog-import");
    $("catalog-path").value=fixture.local;
    const submit=q("#catalog-form [type=submit]");
    $("catalog-form").requestSubmit(submit);
    await until(()=>!submit.disabled&&catalogPage?.total===3,"导入临时目录");
    if($("catalog-dialog").open)q("[data-close=catalog-dialog]").click();
    check(!catalogPage.selected&&!q("#products input:checked")&&!localCount(),"新导入的本地影像应默认不勾选");

    check(!visible($("catalog-select-matches"))&&visible($("catalog-select-all")),"无筛选时不重复全选");
    $("catalog-search").value=fixture.first;
    $("catalog-search-form").requestSubmit();
    await until(()=>catalogPage.matched===1&&!$("catalog-select-all").disabled,"筛选本地影像");
    check(!visible($("catalog-select-all"))&&$("catalog-select-matches").textContent.includes("匹配 1 项"),"筛选时应优先选择匹配项");
    click("catalog-select-matches");
    await until(()=>!selectionPending&&catalogPage.selected===1,"全选匹配不应包含隐藏项");
    const originalConfirm=window.confirm;
    try{
      let warning="";
      window.confirm=text=>{warning=text;return false;};
      q("[aria-controls=catalog-more]").click();
      check(visible($("catalog-select-all")),"含隐藏项的全选应放在更多中");
      click("catalog-select-all");
      check(warning.includes("2 项")&&!selectionPending&&catalogPage.selected===1,"取消全选隐藏项");
      window.confirm=()=>true;
      q("[aria-controls=catalog-more]").click();
      click("catalog-select-all");
    }finally{window.confirm=originalConfirm;}
    await until(()=>!selectionPending&&catalogPage.selected===3&&localCount()===3,
      "全选应显示两景本地足迹和一景检索补充足迹");
    check(q("#products input:checked")&&/检索补充\s*1/.test($("catalog-summary").textContent),
      "表格勾选或检索补充说明未更新");
    $("catalog-search").value="";
    $("catalog-search-form").requestSubmit();
    await until(()=>all("#products input:checked").length===3&&localCount()===3&&visible($("fit-selected")),
      "取消筛选后应保留全选且可定位");
    click("fit-selected");
    check(editor.viewKey==="south"&&ol.extent.containsExtent(editor.map.getView().calculateExtent(editor.map.getSize()),
      editor.catalogSource.getExtent()),"定位后应完整显示三景南极足迹");
    await capture("catalog-selected");

    mapPage("study-panel");
    mapPage("online-search-panel");
    toggleLayer("searchLayer",false);
    mapPage("input-panel");
    toggleLayer("catalogLayer",false);
    mapPage("study-panel");
    mapPage("online-search-panel",false);
    toggleLayer("searchLayer",true);
    mapPage("input-panel",false);
    toggleLayer("catalogLayer",true);
    check(localCount()===3&&onlineCount()===2,"隐藏图层不应清除勾选足迹");
    click("catalog-clear-all");
    await until(()=>!selectionPending&&!catalogPage.selected&&!localCount(),"取消全部本地勾选");
    check(!q("#products input:checked")&&$("fit-selected").hidden&&onlinePage.selected_count===2&&onlineCount()===2,
      "取消本地全选应清空本地标记并保留在线勾选");
  }

  try{
    state.dark=matchMedia("(prefers-color-scheme: dark)").matches;
    state.size=[innerWidth,innerHeight];
    await openTask(fixture.task);
    q("[data-section=online-search-panel]").click();
    await until(()=>onlinePage?.total_loaded===51&&!onlineBusy,"载入检索");
    const region=JSON.stringify(regionDraft);
    await checkSmartScope();
    click("smart-list");
    check($("sm-mode").value==="stereo"&&$("sm-mask").value==="texture"&&!$("sm-only").checked&&
      $("sm-min_angle").value==="10"&&$("smart-source").textContent.includes("推荐门槛"),"立体任务首次直进的范围与建议值");
    $("sm-min_angle").value="0";$("sm-min_angle").dispatchEvent(new Event("input",{bubbles:true}));
    $("sm-target").value="73";$("sm-target").dispatchEvent(new Event("input",{bubbles:true}));
    const changeSmart=(key,value)=>{
      const field=$("sm-"+key);
      field.value=value;field.dispatchEvent(new Event("input",{bubbles:true}));
    };
    const draft={text:"M016",relation:"intersects",geo:"0",effective:"0","scene-rate":"45",budget:"0",light0:"63",light1:"54"};
    for(const [key,value] of Object.entries(draft))changeSmart(key,value);
    check($("sm-run").disabled&&$("sm-next").textContent.includes("入射角"),"矛盾角度没有就地提示");
    click("sm-fix");
    check(document.activeElement===$("sm-light1"),"调整条件未定位到入射角");
    changeSmart("light1",draft.light1="74");
    click("smart-close");await wait(60);click("smart-list");
    check(!$("sm-run").disabled&&Object.entries(draft).every(([key,value])=>$("sm-"+key).value===value),
      "重开时手填的单景条件和零预算应保留");
    for(const key of Object.keys(draft))changeSmart(key,key==="relation"?"all":"");
    check($("sm-target").value==="73"&&$("sm-min_angle").value==="0","同检索重开丢失用户设置或 0 门槛");
    click("sm-manual");
    await until(()=>$("analysis-dialog").open&&visible($("an-review")),"从智能选片切入手动配对");
    check($("an-goal").value==="73"&&q("#an-filter [name=min_angle]").value==="0","手动配对未带入目标或 0 门槛");
    check(!visible($("an-smart"))&&$("an-close").textContent==="返回智能选片","返回智能选片应只有一个入口");
    const source=$("an-source");
    for(const value of ["local","online"]){
      source.value=value;
      source.dispatchEvent(new Event("input",{bubbles:true}));
      if(value==="local")check(!visible($("an-review"))&&visible($("an-import"))&&!visible($("an-limits")),"本地为空时应先引导导入");
    }
    check($("an-goal").value==="73"&&q("#an-filter [name=min_angle]").value==="0","切换来源不应覆盖带入的目标和 0 门槛");
    click("an-close");await wait(60);
    check($("smart-dialog").open&&!$("analysis-dialog").open&&visible($("sm-manual"))&&$("smart-close").textContent==="返回"&&
      $("sm-target").value==="73"&&$("sm-min_angle").value==="0",
      "返回智能选片应保留原设置");
    click("smart-close");await wait(60);
    click("online-pairs");
    await count(0);
    const lower=q("#an-filter [name=min_angle]"),upper=q("#an-filter [name=max_angle]");
    click("an-selected");
    check($("an-review").disabled&&$("an-scope").textContent.includes("补选影像"),"空勾选应先提示补选");
    click("an-selected");
    check(threshold.value==="20"&&lower.value==="10"&&upper.value==="60"&&
      q("#an-filter [name=max_ratio]").value==="3","手动筛选首次推荐门槛");
    $("an-limits").open=true;
    click("an-clear-limits");click("an-defaults");
    check(threshold.value==="20"&&lower.value==="10","恢复推荐门槛");
    const extra=q("#an-pair-fields details"),minEffective=q("#an-filter [name=min_effective]");
    const editLimit=(input,value)=>{
      input.value=value;input.dispatchEvent(new Event("input",{bubbles:true}));
    };
    check(!extra.open&&q("#an-pair-fields .pc-common").querySelectorAll("input").length===4&&
      extra.querySelectorAll("input").length===5,"四项常用配对条件和五项更多条件应分开");
    extra.open=true;
    editLimit(minEffective,"0");editLimit(upper,"5");
    check(visible($("an-pair-error"))&&!lower.validity.valid,"交会角下限超过上限时应就地提示");
    click("an-defaults");
    check(lower.validity.valid&&upper.value==="60"&&minEffective.value==="0","只恢复常用项，保留额外条件中的 0");
    const status=$("an-effective-status");
    const setStatus=value=>{editLimit(status,value);status.dispatchEvent(new Event("change",{bubbles:true}));};
    setStatus("unknown");
    check(!minEffective.validity.valid&&$("an-pair-error").textContent.includes("未知"),"未知与共同有效下限冲突");
    setStatus("zero");editLimit(minEffective,"1");
    check(!minEffective.validity.valid&&$("an-pair-error").textContent.includes("0%"),"零交集与非零下限冲突");
    setStatus("all");
    check(minEffective.validity.valid,"取消冲突后应可继续");
    extra.open=false;
    click("an-clear-limits");$("an-limits").open=false;
    check(!minEffective.value&&$("an-limits-summary").textContent==="不限","清空全部应包括折叠的条件");
    editLimit(lower,"35");click("an-review");
    await until(()=>!$("an-review").disabled&&visible($("an-exclusions")),"多景零结果的具体原因");
    check($("an-exclusions").textContent.includes("3 对")&&$("an-exclusions").textContent.includes("35°"),"三对未过交会角下限");
    q("#an-exclusions button").click();
    check(document.activeElement===lower&&$("an-limits").open,"未定位到排除条件");
    click("an-clear-limits");$("an-limits").open=false;
    $("an-goal").value="78";
    click("an-smart");
    check(!visible($("sm-manual"))&&$("smart-close").textContent==="返回手动配对","从像对进入时只应有一个返回手动配对的入口");
    check($("smart-dialog").open&&$("sm-target").value==="78"&&
      ["min_overlap","min_angle","max_angle","max_ratio"].every(k=>$("sm-"+k).value==="")&&
      !$("sm-run").disabled,"普通入口需保留目标与空白门槛，不能自动开始核验");
    $("sm-pair-options").open=true;
    editLimit($("sm-max_days"),"30");editLimit($("sm-min_angle"),"80");editLimit($("sm-max_angle"),"60");
    check(!$("sm-min_angle").validity.valid&&visible($("sm-pair-error")),"智能选片未校验交会角");
    click("sm-recommend");
    check($("sm-max_days").value==="30"&&$("sm-min_angle").validity.valid,"智能选片应保留时间限制");
    click("sm-clear-pairs");
    check(!$("sm-max_days").value&&$("sm-pair-summary").textContent==="不限","智能选片清空后不应残留额外条件");
    click("sm-recommend");
    check($("sm-min_angle").value==="10"&&$("sm-max_angle").value==="60","用户主动选择推荐门槛");
    $("sm-target").value="79";$("sm-target").dispatchEvent(new Event("input",{bubbles:true}));
    check($("smart-source").textContent.includes("目标 79%")&&$("smart-source").textContent.includes("当前 4 项像对条件"),
      "调整目标或门槛后，标题应显示当前条件");
    click("smart-close");await wait(60);
    check(!threshold.value&&!lower.value&&!upper.value,"退出选片不应改写像对筛选");
    $("an-goal").value="81";threshold.value="42";lower.value="12";upper.value="35";
    q("#an-filter [name=min_coverage]").value="0";
    click("an-smart");
    check($("sm-target").value==="81"&&$("sm-min_overlap").value==="42"&&$("sm-min_coverage").value==="0"&&
      $("sm-min_angle").value==="12"&&$("sm-max_angle").value==="35"&&!$("sm-max_ratio").value,"用户设定或明确的 0 值被替换");
    check($("smart-source").textContent.includes("目标 81%")&&$("smart-source").textContent.includes("沿用 4 项像对条件"),
      "重新进入后应显示新带入的条件");
    click("smart-close");await wait(60);
    lower.value=upper.value=q("#an-filter [name=min_coverage]").value="";
    await review();
    check(!$("an-limits").open&&!visible($("an-dem-tools")),"首次筛选不应展开高级设置或空组合");
    if(innerWidth>=1024&&innerHeight>=720){
      const bottom=rows()[2].getBoundingClientRect().bottom;
      check(bottom<=Math.min(innerHeight,rows()[2].closest(".table-wrap").getBoundingClientRect().bottom)+1,
        "首屏应能完整查看三个像对");
    }
    check(rows()[0].textContent.includes("共同纹理候选 ")&&rows()[0].textContent.includes("%"),"像对列表未并列显示共同纹理");
    rows()[0].querySelector(".an-combine").click();
    rows()[1].querySelector(".an-combine").click();
    const activeKeys=()=>rows().filter(row=>row.querySelector(".an-combine").getAttribute("aria-pressed")==="true")
      .map(row=>scenes(row).map(idOf).join("+")).sort().join(",");
    const chosen=activeKeys();
    for(const sort of ["effective_asc","score"]){
      $("an-order").value=sort;
      $("an-order").dispatchEvent(new Event("input",{bubbles:true}));
      $("an-order").dispatchEvent(new Event("change",{bubbles:true}));
      await until(()=>!$("an-review").disabled&&rows().length===3&&activeKeys()===chosen&&$("an-dem-members").children.length===2,
        "重新排序应保留两对组合及联合预估");
    }
    $("an-goal").value="50";$("an-goal").dispatchEvent(new Event("input",{bubbles:true}));
    await saveCombination(0);
    await until(()=>!$("analysis-dialog").open,"保存后关闭像对");
    click("online-next");
    await until(()=>!onlineBusy&&onlinePage.offset===50,"翻至第二页");
    check($("online-results").textContent.includes(fixture.other),"第二页缺少预期影像");
    q("#online-results input").click();
    await until(()=>!onlineBusy&&onlinePage.selected_count===1,"勾选第二页");
    click("online-prev");
    await until(()=>!onlineBusy&&onlinePage.offset===0,"返回第一页");

    click("online-pairs");
    await count(1);
    await review();
    verifyRows([]);
    rows()[0].querySelector(".an-single").click();
    await until(()=>visible(q("#an-dem-map .ol-viewport"))&&$("an-dem-summary").textContent.includes("已知缺口"),"单对预览");
    rows()[0].querySelector(".an-combine").click();
    rows()[1].querySelector(".an-combine").click();
    await until(()=>visible($("an-dem-visual"))&&$("an-dem-members").children.length===2&&
      $("an-dem-layers").textContent.includes("重复覆盖"),"多对联合预览");
    const toolbar=q("#analysis-dialog > .panel-heading").getBoundingClientRect();
    const previewRect=$("an-dem-pane").getBoundingClientRect();
    check(previewRect.top>=toolbar.bottom,"联合预估标题被固定栏遮挡");
    if(innerWidth===1024&&innerHeight===720){
      check($("an-auto").getBoundingClientRect().top>=toolbar.bottom&&
        previewRect.bottom<=$("analysis-dialog").getBoundingClientRect().bottom+1,
        "窄屏联合预估应同时显示完整参数行和地图说明");
    }
    const capabilities=await api("capabilities");
    check($("app-version").textContent.includes(capabilities.version)&&
      (!capabilities.version.includes(".dev")||$("app-version").textContent.includes("开发版")),"界面版本标识不一致");
    await capture("pairs-dem");
    await saveCombination(1);
    const quality=$("an-quality");
    quality.value="signal";quality.dispatchEvent(new Event("change"));
    await until(()=>visible($("an-dem-analyze"))&&$("an-dem-layers").textContent.includes("尚未核验"),"缺失分析应单列待核验");
    click("an-complete");
    check(!$("smart-dialog").open&&$("an-dem-status").textContent.includes("先补分析"),"未分析的像对不可直接锁定");
    quality.value="texture";quality.dispatchEvent(new Event("change"));
    await until(()=>visible($("an-dem-visual"))&&!visible($("an-dem-analyze")),"恢复纹理预估");
    click("an-smart");
    check($("smart-dialog").open&&$("sm-mask").value==="texture"&&$("smart-source").textContent.includes("纹理"),"普通选片未继承像对成像要求");
    click("smart-close");
    await new Promise(resolve=>setTimeout(resolve,60));
    click("an-complete");
    check($("smart-dialog").open&&$("sm-lock").value.split(",").length===2&&$("sm-mask").value==="texture"&&
      $("sm-target").value===$("an-goal").value&&!$("sm-max_angle").value,"带入锁定组合及当前门槛");
    click("sm-run");
    await until(()=>visible($("sm-dem-switch"))&&$("sm-dem-pair").options.length>=3,"联合补缺");
    check($("sm-feedback").innerText.includes("本方案选用 "+($("sm-dem-pair").options.length-1)+" 对"),"选用数量应与单对预览一致");
    $("sm-dem-pair").selectedIndex=1;$("sm-dem-pair").dispatchEvent(new Event("change"));
    await until(()=>$("sm-dem-label").textContent.includes("单对预计"),"智能方案单对地图");
    click("sm-dem-all");
    check(visible($("sm-stats"))&&!$("sm-stats").open&&$("sm-dem-label").textContent.includes("联合预计"),"恢复联合预估");
    $("sm-stats-title").click();
    check(visible($("sm-metrics"))&&$("sm-metrics").children.length===8,"展开全部覆盖指标");
    $("sm-stats-title").click();
    const pairKeys=$("sm-lock").value;
    $("sm-mode").value="single";$("sm-mode").dispatchEvent(new Event("change",{bubbles:true}));
    click("sm-run");
    await until(()=>!$("sm-run").disabled&&visible($("sm-review"))&&!visible($("sm-dem-switch")),"单景初筛不采用锁定像对");
    check(!$("sm-feedback").textContent.includes("本方案选用"),"单景模式不显示像对统计");
    check(visible($("sm-jump"))&&$("sm-jump").textContent.includes("入选影像"),"单景模式直接核对逐景名单");
    click("sm-jump");
    check(document.activeElement?.textContent.includes("逐景核对"),"单景名单应优先定位到逐景核对");
    click("sm-jump");
    check(!$("sm-lock-summary").textContent.includes("锁定")&&!$("sm-lock-hint").hidden,"单景摘要不能显示锁定像对");
    $("sm-mode").value="stereo";$("sm-mode").dispatchEvent(new Event("change",{bubbles:true}));
    check($("sm-lock").value===pairKeys,"切回立体时保留锁定像对");
    click("smart-close");click("an-reset-pairs");
    check(!visible($("an-dem-pane"))&&!q("#an-list .an-combine[aria-pressed=true]"),"清空组合");
    await count(1);
    quality.value="signal";quality.dispatchEvent(new Event("change"));
    check($("an-verify").textContent.includes("3 景"),"自动核验须按景去重");
    const onePair=q("#an-list .an-check");
    check(visible(onePair)&&onePair.textContent.includes("补核"),"已知有效区缺信号时应能核验此对");
    onePair.click();
    await until(()=>!$("an-plan").disabled&&$("an-verify").textContent.includes("1 景"),"单独核验一对后只剩 1 景");
    await count(1);
    $("an-goal").value="78";
    click("an-plan");
    await until(()=>$("smart-dialog").open&&visible($("sm-dem-switch"))&&!$("sm-run").disabled,"自动核验并计算方案");
    check($("sm-mask").value==="signal"&&$("sm-target").valueAsNumber===78&&$("sm-min_overlap").valueAsNumber===30&&
      !$("sm-only").checked&&!$("sm-lock").value&&!$("sm-max_ratio").value&&!$("sm-min_angle").value,"自动组片条件不符");
    check($("sm-dem-pair").options.length>1&&$("sm-dem-label").textContent.includes("缺口"),"缺少组合或缺口");
    click("smart-close");
    await until(()=>$("an-verify").textContent==="已核验","返回像对列表后应刷新已核验状态");
    await count(1);
    check($("an-verify").disabled&&$("an-verify").textContent==="已核验","已分析影像应复用");
    const pair=scenes(rows()[0]).map(idOf);
    const more=rows()[0].querySelector(".an-more");
    more.open=true;
    check(visible(more.querySelector(".an-locate"))&&visible(more.querySelector(".an-pick")),"更多下应能定位和勾选两景");
    more.querySelector("button.an-locate").click();
    await preview(pair);
    await count(1);
    await closePreview();
    verifyRows([]);

    rows()[0].querySelector("button.an-pick").click();
    await count(3);
    await preview(pair);
    verifyRows(pair);
    await capture("pairs-preview");
    await selectionList([...pair,fixture.other]);
    check(visible($("an-to-manifest"))&&!$("an-to-manifest").disabled,"核对跨页清单后需能保存");
    click("an-to-manifest");
    await until(()=>$("batch-dialog").open&&!$("batch-save").disabled,"像对窗口进入下载清单");
    check($("batch-results").rows.length===3&&$("batch-results").textContent.includes(fixture.other),
      "保存入口应汇总所有已勾选影像");
    const lastCombo=downloadManifest.id;
    click("batch-start");
    await until(()=>!batchRunning&&downloadCart?.file_count===6,"仅加入三景原片和配套标签");
    check(downloadManifest.id===lastCombo&&$("batch-close").textContent==="关闭"&&!$("batch-view").hidden,
      "加入待选后应同时保留关闭和查看清单");
    check($("saved-manifest-summary").classList.contains("warning")&&$("transfer-open").textContent.includes("历史清单"),
      "普通待选已变更，应避免误下载之前的组合");
    await capture("pairs-batch");
    click("batch-close");
    await until(()=>!$("batch-dialog").open&&$("analysis-dialog").open,"关闭待选后返回原像对");
    check(visible($("an-to-manifest")),"加入待选后应返回已勾选影像");
    click("an-to-manifest");
    await until(()=>$("batch-dialog").open&&!$("batch-save").disabled,"从像对再次打开批量选择");
    click("batch-save");
    await until(()=>!batchRunning&&!downloadBusy&&downloadManifest?.file_count===6&&downloadManifest.id!==lastCombo&&
      !$("batch-dialog").open,"保存三景原片及标签并关闭批量窗口");
    check($("analysis-dialog").open&&!$("online-search-panel").hidden&&$("manifest-panel").hidden,
      "从立体像对保存后不应跳转或关闭像对窗口");
    check(!$("an-message").hidden&&$("an-message").textContent.includes("已保存下载清单"),
      "应在像对窗口内提示清单已保存");
    check([...pair,fixture.other].every(id=>downloadManifest.files.some(f=>f.filename===id+"E.cub")),
      "保存的清单应包含像对和跨页勾选的原片");
    await count(3);
    await returnToPairs();
    verifyRows(pair);
    rows()[0].querySelector(".an-more").open=true;
    rows()[0].querySelector(".an-locate").click();
    await preview(pair);
    await closePreview();
    verifyRows(pair);
    await capture("pairs-shared");
    await selectionList([...pair,fixture.other]);
    await capture("pairs-selection");
    const otherRow=selected().find(b=>b.closest("tr").textContent.includes(fixture.other)).closest("tr");
    otherRow.querySelector(".an-locate").click();
    await preview([fixture.other]);
    await closePreview();

    const remove=selected().find(b=>b.closest("tr").textContent.includes(pair[0]));
    check(remove,"清单里无法取消指定影像");
    remove.click();
    await count(2);
    await selectionList([pair[1],fixture.other]);
    await returnToPairs();
    verifyRows([pair[1]]);
    await capture("pairs-partial");
    click("an-close");
    await until(()=>!$("analysis-dialog").open,"关闭分析");
    check(!dirty&&JSON.stringify(regionDraft)===region,"预览不应改动任务或研究区");
    click("online-pairs");
    await count(2);
    await selectionList([pair[1],fixture.other]);
    await returnToPairs();
    await review();
    verifyRows([pair[1]]);
    click("an-close");
    await localSelection();
    check(!dirty&&JSON.stringify(regionDraft)===region,"本地勾选或切换图层不应修改研究区");
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  state.done=true;
})();
