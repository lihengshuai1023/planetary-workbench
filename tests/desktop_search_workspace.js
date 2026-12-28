(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const q=selector=>document.querySelector(selector);
  const visible=element=>element?.getClientRects().length>0;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  async function until(test,message){
    for(let n=0;n<120;n++){
      if(state.jsError)throw Error(state.jsError);
      if(test())return;
      await wait(50);
    }
    throw Error([message,$("ef-status").textContent,$("status").textContent].join(" · "));
  }
  async function capture(name){
    if(!fixture.snapshots)return;
    await wait(320);
    state.capture="search-"+name;
    await until(()=>!state.capture,"等待截图 "+name);
  }
  async function tab(name){
    const button=q('#search-bar button[data-sq-tab="'+name+'"]');
    check(visible(button),"在线检索入口不可见 "+name);
    button.click();
    await until(()=>visible($("sq-"+name))&&button.getAttribute("aria-pressed")==="true","打开 "+name);
  }
  async function filter(status,count){
    const field=$("online-effective-status");
    field.value=status;
    field.dispatchEvent(new Event("change",{bubbles:true}));
    await until(()=>!onlineBusy&&onlinePage.matched===count,"按分析状态筛选 "+status);
  }
  const hasOverlay=()=>editor.analysisGroup.getVisible()&&
    editor.analysisGroup.getLayers().getArray().some(layer=>layer.getVisible());
  const summary=()=>visible($("sq-results"))&&$("sq-results").textContent.includes("合并有效覆盖")&&
    visible(q("#sq-results button[data-scene]"))&&hasOverlay();
  try{
    window.addEventListener("error",event=>{state.jsError=event.message;});
    state.size=[innerWidth,innerHeight];
    await openTask(fixture.empty);
    q("[data-section=online-search-panel]").click();
    await tab("query");
    await until(()=>!onlineBusy&&!$("online-submit").disabled,"空任务检索入口");
    check(!visible($("online-table"))&&!visible($("online-filter")),"空任务不应显示空表格和筛选栏");
    for(const id of ["online-start","online-end"]){
      const date=$(id);
      for(const value of ["2024-02-29",""]){
        date.value=value;
        date.dispatchEvent(new Event("input",{bubbles:true}));
      }
      check(date.dataset.empty==="true"&&date.checkValidity()&&!date.matches(":invalid"),
        "已清空的日期仍会阻止检索 "+id);
    }
    await tab("filter");
    check(visible($("sq-filter-query"))&&!visible($("online-effective")),"空检索应先引导去检索");
    $("sq-filter-query").click();
    check(visible($("sq-query")),"从筛选返回检索条件");
    await tab("download");
    check(!visible($("sq-save"))&&!visible($("sq-clear"))&&visible($("sq-prepare")),"空清单应先引导到检索");
    $("sq-prepare").click();
    check(visible($("sq-query")),"从下载准备返回检索条件");
    document.dispatchEvent(new KeyboardEvent("keydown",{key:"f",ctrlKey:true,bubbles:true}));
    check(document.activeElement===$("online-text"),"空检索快捷键应定位到检索词");
    $("online-submit").click();
    const warning=$("online-validation");
    check(document.activeElement===$("online-text")&&visible(warning)&&warning.textContent.includes("不限区域")&&
      $("status").classList.contains("error"),"不限区域时应就地提示有效条件");
    const rect=warning.getBoundingClientRect(),panel=$("query-panel").getBoundingClientRect();
    check(rect.top>=panel.top&&rect.bottom<=panel.bottom,"检索校验提示被裁切");
    q("[data-section=control-panel]").click();
    await until(()=>visible($("cn-normal"))&&visible($("cn-add-images")),"空任务控制网");
    check(!visible($("cn-selected"))&&!visible($("cn-find"))&&!visible($("cn-prev-page"))&&!visible($("cn-all")),"空任务中不应显示不可用的选片控件");
    check(!$("status").textContent.includes("不限区域")&&warning.hidden,"旧提示串到控制网");
    $("status-recent").click();
    check($("status-items").textContent.includes("不限区域"),"切页后应可回查校验提示");
    $("status-history").close();
    await capture("control-empty");
    const matching=$("cn-matching-state");
    check(!$("cn-normal").open&&!$("cn-links").open&&visible(matching)&&matching.textContent.includes("4000"),
      "常用默认值应在收起时可见 "+[$("cn-normal").open,$("cn-links").open,matching.textContent].join(" / "));
    q("#cn-normal summary").click();
    const form=$("cn-settings-scroll"),footer=$("cn-start").parentElement;
    check($("cn-start").disabled&&!visible(footer)&&!visible($("cn-strategy"))&&!visible($("cn-import-box"))&&
      !visible($("cn-history"))&&visible($("cn-add-images")),"空任务仍有无效的构网或导入量测操作");
    for(const name of ["cn-features","cn-model","cn-tolerance"]){
      const field=$(name);field.focus();
      await until(()=>document.activeElement===field&&field.getBoundingClientRect().bottom<=form.getBoundingClientRect().bottom+1&&
        field.getBoundingClientRect().top>=form.getBoundingClientRect().top-1,"键盘聚焦被遮挡 "+name);
    }
    await capture("control-footer");
    q("[data-section=production-panel]").click();
    check($("prod-sync").disabled&&!visible($("prod-filter"))&&!visible($("prod-draft-save"))&&$("prod-plan").disabled&&visible($("prod-import"))&&
      !$("status").textContent.includes("不限区域"),"零输入时应禁用无效操作并提供导入");
    $("prod-import").click();
    check($("catalog-dialog").open&&visible($("input-panel")),"导入应进入本地输入并打开选择窗口");
    $("catalog-dialog").close();
    q("[data-section=control-panel]").click();
    await until(()=>visible($("cn-add-images")),"控制网导入入口");
    $("cn-add-images").click();
    check($("catalog-dialog").open&&visible($("control-panel")),"从控制网导入不应切离构网页面");
    $("catalog-dialog").close();
    check(visible($("cn-add-images"))&&!catalogPage.total,"取消导入改变了输入");
    $("cn-add-images").click();
    $("catalog-path").value=fixture.local;
    q("#catalog-form button[type=submit]").click();
    await until(()=>!$("catalog-dialog").open&&visible($("cn-find"))&&document.querySelectorAll("#cn-choices input").length===3,"导入后应留在控制网并刷新列表");
    check(!catalogPage.selected&&$("cn-selected").disabled&&!$("cn-chosen").children.length&&!visible($("cn-next-page")),"导入后不应自动改变选择或显示无效分页");
    document.dispatchEvent(new KeyboardEvent("keydown",{key:"f",ctrlKey:true,bubbles:true}));
    check(document.activeElement===$("cn-find"),"构网时应搜索任务影像");
    $("cn-find").value="不存在的景";
    $("cn-find").dispatchEvent(new Event("input"));
    check(q("#cn-choices button")?.textContent==="清除搜索","零匹配时缺少恢复操作");
    q("#cn-choices button").click();
    check(!$("cn-find").value&&document.querySelectorAll("#cn-choices input").length===3,"恢复清单失败");
    await capture("control-import");
    await openTask(fixture.task);
    q("[data-section=online-search-panel]").click();
    await until(()=>onlinePage?.total_loaded===51&&!onlineBusy,"读取南极检索记录");
    state.search=onlineSession;
    const region=JSON.stringify(regionDraft);
    await tab("query");
    check($("online-directory").value==="auto","默认本地目录优先");
    $("online-directory-open").click();
    await until(()=>visible($("dc-directory"))&&$("dc-directory-list").textContent.includes("LROC NAC"),"读取共享目录");
    check($("dc-directory-list").textContent.includes("ShadowCam"),"双源分开管理");
    q("#dc-directory [data-go]").click();
    await until(()=>visible($("online-submit"))&&!onlineBusy,"返回检索条件");
    check(onlineSession===state.search,"打开目录不能清空检索");
    const submit=$("online-submit").getBoundingClientRect(),box=$("query-panel").getBoundingClientRect();
    check(submit.height>0&&submit.bottom<=box.bottom+1&&submit.top>=box.top,"小窗口中检索按钮不能被折叠");
    await capture("query");
    await tab("filter");
    const footprint=q("#online-results tr:first-child button[data-action=preview]");
    await until(()=>{
      const r=footprint.getBoundingClientRect();
      return r.width>10&&[r.left+2,r.right-3].every(x=>footprint.contains(document.elementFromPoint(x,r.top+r.height/2)));
    },"查看足迹的按钮边缘被滚动条遮挡");
    await filter("partial",1);
    await tab("analysis");
    await until(()=>$("sq-results").textContent.includes("覆盖下限")&&hasOverlay(),"部分结果全区覆盖下限");
    check(!visible($("sq-after"))&&$("online-results").textContent.includes("部分分区"),"缺少完整结果时明确显示部分分区");
    const scope=value=>{
      $("ef-scope").value=value;
      $("ef-scope").dispatchEvent(new Event("change",{bubbles:true}));
    };
    scope("selected");
    check($("ef-run").disabled&&$("sq-results").textContent.includes("请先勾选"),"空勾选范围应提示原因并禁用分析");
    const restore=q("#sq-overview .sq-recover");
    check(visible(restore)&&restore.textContent.includes("当前页"),"空勾选应提供就近切换范围的操作");
    restore.click();
    check($("ef-scope").value==="page"&&!onlinePage.selected_count,"只切换分析范围，保留空勾选");
    await until(()=>!$("ef-run").disabled&&hasOverlay(),"切回非空当前页应恢复分析");
    q("#online-results [data-action=locate]").click();
    await until(()=>visible($("sq-detail"))&&editor.analysis?.visible.has("unknown0"),"单景预览区分未查区域");
    $("sq-back").click();
    await tab("download");
    check($("sq-prepare").textContent.includes("这 1 景")&&!visible($("sq-save")),"可直接勾选唯一匹配的影像");
    const viewport=()=>{
      const view=editor.map.getView();
      return JSON.stringify([editor.viewKey,view.getCenter(),view.getResolution()]);
    };
    const filteredView=viewport();
    $("sq-prepare").click();
    await until(()=>!onlineBusy&&onlinePage.selected_count===1&&visible($("sq-save")),"当前页一景只勾选，不生成清单");
    check(viewport()===filteredView,"多景筛至一景后勾选不应跳转地图");
    check(!downloadManifest&&!downloadCart.file_count,"只勾选不能创建待选文件或清单");
    q("#online-results input[type=checkbox]").click();
    await until(()=>!onlineBusy&&!onlinePage.selected_count,"恢复空勾选");
    await tab("filter");
    await filter("known",2);
    await capture("filter");

    $("sq-columns").click();
    const column=()=>q('#sq-column-options input[data-column="5"]');
    const angles=()=>[q("#online-table th:nth-child(5)"),q("#online-results td:nth-child(5)")];
    await until(()=>visible(column()),"显示列选项");
    const original=column().checked;
    column().click();
    await until(()=>angles().every(cell=>visible(cell)!==original),"第五列的表头与数据应一同切换");
    if(!visible(column()))$("sq-columns").click();
    column().click();
    await until(()=>angles().every(cell=>visible(cell)===original),"恢复第五列");
    if(visible(column()))$("sq-columns").click();

    const preset=name=>{
      $("sq-columns").click();
      const view=q('.sq-column-views [data-view="'+name+'"]');
      check(visible(view),"视图入口 "+name);
      view.click();
      check($("sq-column-options").hidden&&document.activeElement===$("sq-columns"),"切换视图后焦点应回到显示列");
    };
    preset("angles");
    check(angles().every(visible)&&!visible(q("#online-table [data-sort=effective]")),"看角度应优先显示单景角度");
    preset("coverage");
    check(angles().every(c=>!visible(c))&&["coverage","effective","scene_rate"].every(k=>visible(q('[data-sort="'+k+'"]'))),
      "看覆盖应保留三种覆盖指标");
    const priorView=viewport();
    $("sq-page-check").click();
    await until(()=>!onlineBusy&&onlinePage.selected_count===2&&$("sq-page-check").checked&&
      editor.searchSource.getFeatures().length===2,"全选本页应勾选两景并同步足迹");
    check(viewport()===priorView,"批量勾选时应保留当前地图视野");
    check(visible($("fit-selected")),"应能定位勾选的在线影像");
    await filter("partial",1);
    check($("online-table").dataset.columns==="coverage"&&angles().every(c=>!visible(c)),"筛选后丢失列视图");
    preset("all");
    check(angles().every(visible)&&visible(q("#online-table th:nth-child(7)")),"全部列应可恢复");
    preset("auto");
    check(onlinePage.selected_count===2&&$("sq-selected").textContent.includes("筛选外 2"),"过滤后应保留并标记已选");
    $("sq-selected").click();
    await until(()=>visible($("sq-outside")),"下载准备提示筛选外勾选");
    $("sq-outside").click();
    await until(()=>q("#sq-picks [data-mark]")&&$("sq-picks").textContent.includes("筛选外"),"只核对筛选外勾选");
    check($("sq-pick-count").textContent.includes("勾选 2 景（含筛选外 2 景）")&&
      $("sq-save").getAttribute("aria-describedby").includes("sq-pick-count"),"只看筛选外时保存入口应说明范围");
    check($("sq-picks").querySelectorAll("[data-mark]").length===2,"筛选外勾选数量错误");
    $("sq-outside").click();
    await tab("filter");
    await filter("known",2);
    $("fit-selected").click();
    check(ol.extent.containsExtent(editor.map.getView().calculateExtent(editor.map.getSize()),
      editor.searchSource.getExtent()),"勾选的足迹未完整显示");
    $("fit-region").click();
    await filter("pending",48);
    check(!$("sq-page-check").checked&&!q("#online-results input:checked"),"筛选隐藏的两景不应勾上新页");
    await tab("download");
    await until(()=>fixture.scenes.every(id=>$("sq-picks").textContent.includes(id))&&
      !$("sq-save").disabled,"下载准备应列出被筛选隐藏的两景");
    await capture("download");
    await tab("filter");
    await filter("known",2);
    await tab("analysis");
    await until(summary,"打开分析页应直接显示缓存结果与地图");
    check(editor.searchLayer.getOpacity()<.3,"分析叠加层显示时需淡化足迹");
    const view=()=>JSON.stringify([editor.viewKey,editor.map.getView().getCenter(),editor.map.getView().getResolution()]);
    const before=view();
    const alpha=q("#sq-results input[type=range]");
    alpha.value="0";alpha.dispatchEvent(new Event("input"));
    check(editor.searchLayer.getOpacity()===1,"隐藏有效区应恢复原足迹");
    alpha.value="66";alpha.dispatchEvent(new Event("input"));
    check(editor.analysisGroup.getOpacity()===.66,"主图透明度没有更新");
    const valid=q("#sq-results .sq-layer-list input");
    valid.click();
    check(!editor.analysis.visible.has("valid")&&editor.analysis.visible.has("common"),"合并覆盖和重复覆盖应能独立显示");
    valid.click();

    $("ef-scope").value="selected";
    $("ef-scope").dispatchEvent(new Event("change",{bubbles:true}));
    let finished=false;
    window.addEventListener("effective-updated",()=>{finished=true;},{once:true});
    $("ef-run").click();
    await until(()=>finished&&!onlineBusy&&summary(),"分析完成后应自动展示合并覆盖和地图");
    check(before===view()&&editor.analysisGroup.getOpacity()===.66,"分析后丢失地图位置或图层透明度");
    check(["至少一景有效","至少两景有效"].every(s=>$("sq-overview").textContent.includes(s)),"重复覆盖应在数值旁解释");
    const why=q("#sq-overview .pc-guide");
    why.focus();why.click();
    check($("pair-guide").open&&$("pair-guide").textContent.includes("交会角"),"未打开立体成图条件");
    q('#pair-guide [data-close]').click();
    check(onlinePage.selected_count===2&&before===view()&&document.activeElement===why,"看说明不应改变范围或焦点");
    check(visible($("sq-check-pair")),"勾选两景应能直接检查");
    $("sq-check-pair").click();
    await until(()=>$("analysis-dialog").open&&visible($("an-results"))&&!$("an-review").disabled,"直接比较已勾选的两景");
    check($("an-selected").checked&&$("an-count").textContent.includes("读取 2 景"),"快速检查误用全部结果");
    $("an-close").click();await wait(100);
    check(onlinePage.selected_count===2&&before===view()&&summary(),"返回后应保留有效区和勾选");
    await capture("analysis");
    q("#online-results [data-action=locate]").click();
    await until(()=>visible($("sq-detail"))&&visible($("preview-close"))&&
      editor.previewSource.getFeatures().length===1,"点击影像 ID 应同时打开详情和预览足迹");
    check(onlinePage.selected_count===2&&editor.searchSource.getFeatures().length===2,"预览不能替换勾选");
    await capture("detail");
    $("sq-back").click();
    await until(summary,"从影像详情返回分析汇总");
    check(before===view(),"返回汇总后应恢复查看单景前的范围");
    const mapToggle=()=>q('#sq-legend button[data-toggle-layer="valid"]');
    mapToggle().click();
    check(!q('#sq-results input[data-sq-layer="valid"]').checked&&!editor.analysis.visible.has("valid"),
      "图例和侧栏开关应同步");
    mapToggle().click();
    q("#sq-results button[data-scene]").click();
    await until(()=>visible($("sq-detail"))||$("effective-dialog").open,"从分析结果查看单景");
    if($("effective-dialog").open)$("ef-close").click();
    else $("sq-back").click();
    await until(summary,"查看单景后返回合并覆盖");

    // 复用上面两景的本地掩膜。只检查分区和缓存，后端禁止重新分析或下载。
    const mesh=()=>editor.map.getLayers().getArray().find(l=>l.get("name")==="effective-partitions");
    const blocks=n=>!$("ep-preview").disabled&&visible($("ep-plan"))&&
      mesh()?.getSource().getFeatures().length===n&&$("ep-pick").options.length===n;
    check($("ep-mode").value==="auto"&&!mesh(),"默认自动分区，预览前应保留原有地图");
    check(!$("ep-settings-panel").open&&$("ep-estimate").textContent.includes("MiB"),"自动分区应先展示资源估算");
    $("ep-settings-panel").querySelector("summary").click();
    $("ep-mode").value="grid";
    $("ep-mode").dispatchEvent(new Event("change"));
    $("ep-preview").click();
    await until(()=>blocks(4),"2×2 等面积分区预览");
    check(["2/2","100%","有效贡献 2 景"].every(label=>$("ep-info").textContent.includes(label)),"分区内应合并两景有效覆盖");
    check($("ep-estimate").textContent.includes("自动采样")&&$("ep-sample_m").value==="0"&&
      $("ep-overlap_m").value==="0","自动采样估算不能覆盖手动输入的零值");
    const pick=id=>{
      const feature=mesh().getSource().getFeatureById(id);
      const coordinate=feature.getGeometry().getInteriorPoint().getCoordinates().slice(0,2);
      editor.map.dispatchEvent({type:"singleclick",coordinate});
    };
    $("ep-settings-panel").open=false;
    pick("R1C1");
    check(!$("ef-run").textContent.includes("1 块"),"折叠分区后普通地图点击不能改变分析范围");
    $("ep-settings-panel").open=true;
    pick("R1C1");pick("R2C2");
    $("ep-islands").open=true;
    $("ep-divide").click();
    const scopeIds=()=>window.partitionUI.productionScope().tile_ids.join();
    check($("ep-part").options.length===2&&scopeIds()==="R1C1,R2C2","角点相接的选块应分两组，预览不修改原选块");
    $("ep-part").value="1";
    $("ep-choose").click();
    check(scopeIds()==="R2C2"&&window.partitionUI.submission().tile_ids.join()==="R2C2","仅选一组同步生产与有效区");
    for(const [k,value] of [["workers",2],["batch_size",8],["memory_mb",256],["overlap_m",12]]){
      $("ep-"+k).value=value;
      $("ep-"+k).dispatchEvent(new Event("input"));
    }
    $("ep-preview").click();
    await until(()=>blocks(4),"资源调整后预览分组");
    check(!$("ep-parts").hidden&&$("ep-part").value==="1"&&scopeIds()==="R2C2","资源调整须保留本组及原选块");
    $("ep-revert").click();
    check(scopeIds()==="R1C1,R2C2"&&$("ep-parts").hidden,"恢复全部原选块");
    pick("R1C2");
    $("ep-divide").click();
    check($("ep-part").options.length===1,"共享边应自动连为一组");
    $("ep-limit").value="1";
    $("ep-limit").dispatchEvent(new Event("change"));
    check($("ep-part").options.length===3,"支持逐块生产");
    $("ep-part").value="2";
    $("ep-choose").click();
    check(scopeIds()==="R2C2","选择最后一块");
    $("ep-limit").value="0";
    $("ep-limit").dispatchEvent(new Event("change"));
    check(scopeIds()==="R2C2"&&$("ep-part-note").textContent.includes("当前仍选 1 块"),
      "改成相邻分组时提示当前提交范围，预览不替换当前选择");
    $("ep-revert").click();
    $("ep-divide").click();
    pick("R1C2");
    check($("ep-parts").hidden,"改选块后不得继续使用旧分组");
    $("ep-islands").open=false;
    $("ep-merge").click();
    await until(()=>blocks(4)&&$("ep-note").classList.contains("sq-error"),"拒绝相隔的分块合并并保留原有预览");
    pick("R2C2");
    check($("ef-run").textContent.includes("1 块"),"点击地图选块");
    $("ep-preview").click();
    check(!mesh()&&!visible($("ep-plan"))&&window.partitionUI.submission().tile_ids.join()==="R1C1",
      "收起分区不改变分析范围");
    check(["ef-retry","ef-retry-selected"].every(id=>$(id).textContent.includes("所选 1 块")),
      "收起分区后两种异常项重试均需标明选块范围");
    $("ep-preview").click();
    await until(()=>blocks(4)&&window.partitionUI.submission().tile_ids.join()==="R1C1","再次预览应保留选块");
    $("ep-smart").click();
    await until(()=>$("smart-dialog").open&&visible($("sm-partition")),"选块带入智能选片");
    check($("sm-use-partition").checked&&$("sm-partition-name").textContent.includes("R1C1"),"选片范围须与预览选块一致");
    $("smart-close").click();
    await until(()=>!$("smart-dialog").open&&blocks(4),"返回后保留选块");
    check(window.partitionUI.submission().tile_ids.join()==="R1C1","检查推荐不应更改选块");
    $("ep-split").click();
    await until(()=>blocks(7),"只细分选中分区");
    check($("ep-merge").disabled,"未选中相邻块时禁用合并");
    pick("R1C1.1");
    $("ep-settings").click();
    for(const [key,value] of [["workers",2],["batch_size",8],["memory_mb",256],["overlap_m",12]]){
      const input=$("ep-"+key);
      input.value=value;
      input.dispatchEvent(new Event("input"));
      const pending=window.partitionUI.submission();
      check(pending.tile_ids.join()==="R1C1.1"&&pending.options.edits.length===1&&pending.options[key]===value,
        "调整 "+key+" 不能清空选块或手动细分");
    }
    $("ep-settings").click();
    $("ep-preview").click();
    await until(()=>blocks(7)&&window.partitionUI.submission().tile_ids.join()==="R1C1.1","重算资源后保留手动分区和选块");
    pick("R1C1.1");
    for(let i=1;i<=4;i++)pick("R1C1."+i);
    $("ep-merge").click();
    await until(()=>blocks(4)&&mesh().getSource().getFeatureById("M2"),"子块重新合并");
    $("ep-undo").click();
    await until(()=>blocks(7),"撤销合并");
    $("ep-undo").click();
    await until(()=>blocks(4)&&mesh().getSource().getFeatureById("R1C1"),"撤销细分");
    pick("R1C1");
    const runRect=$("ef-run").getBoundingClientRect();
    check(runRect.top>=box.top&&runRect.bottom<=box.bottom,"展开分区后分析按钮必须可见");
    await capture("partitions");
    finished=false;
    $("ef-force").click();
    check($("ef-run").textContent.includes("忽略缓存重算 2 景")&&$("ef-current").textContent.includes("R1C1"),
      "折叠数据来源设置时也要能核对重算景数和选块");
    window.addEventListener("effective-updated",()=>{finished=true;},{once:true});
    $("ef-run").click();
    await until(()=>finished&&!onlineBusy&&summary()&&blocks(4),"指定分区分析后刷新本地统计");
    const report=await api(onlineBase()+"/effective");
    check(report.tile_count===1&&report.cached===2&&report.options.mode==="grid","只运行一个分区，复用两景缓存");
    check(report.retained===2&&visible($("ef-status"))&&$("ef-status").textContent.includes("保留原全区结果"),"部分重测不能覆盖原全区结果或隐藏提示");
    $("ef-force").checked=false;
    $("ep-clear").click();
    check($("ef-run").textContent==="分析有效区","取消选块后应能分析全区");
    $("ep-box").click();
    const dragBox=editor.map.getInteractions().getArray().at(-1);
    editor.map.renderSync();
    const center=editor.map.getPixelFromCoordinate(ol.extent.getCenter(mesh().getSource().getExtent()));
    const event=delta=>{
      const pixel=center.map(x=>x+delta);
      return {map:editor.map,originalEvent:{button:0},pixel,coordinate:editor.map.getCoordinateFromPixel(pixel)};
    };
    dragBox.handleDownEvent(event(-10));
    dragBox.handleDragEvent(event(10));
    dragBox.handleUpEvent(event(10));
    check($("ef-run").textContent.includes("4 块")&&$("ep-box").getAttribute("aria-pressed")==="false","框选追加相交分区并退出框选状态");
    $("ep-islands").open=true;
    $("ep-divide").click();
    $("ep-box").click();
    const again=editor.map.getInteractions().getArray().at(-1);
    again.handleDownEvent(event(-10));
    again.handleDragEvent(event(10));
    again.handleUpEvent(event(10));
    check(!$("ep-parts").hidden&&window.partitionUI.submission().tile_ids.length===4,"框选已选范围不应清空分组");
    $("ep-islands").open=false;
    $("ep-clear").click();
    pick("R1C1");
    const fetchOriginal=window.fetch;
    let requestedPlan;
    window.fetch=(url,opts)=>{
      if(!url.endsWith("/partitions"))return fetchOriginal(url,opts);
      requestedPlan=JSON.parse(opts.body).options;
      return Promise.reject(Error("模拟分区刷新失败"));
    };
    try{
      scope("all");
      await until(()=>$("ep-note").textContent.includes("模拟分区刷新失败"),"分区刷新失败提示");
      check(requestedPlan?.mode==="grid"&&requestedPlan.rows===2&&requestedPlan.cols===2,
        "换影像范围要携带已选块的原始方案，避免其他窗口更改默认行列");
      check($("ef-retry").disabled&&$("ef-retry-selected").disabled,"分区更新失败不能退回全区重试");
      check(!mesh()&&!visible($("ep-info"))&&$("ep-contributors").disabled&&$("ef-run").disabled&&
        $("ep-note").textContent.includes("已勾选 2 景"),"不得用旧范围的统计操作新范围");
    }finally{window.fetch=fetchOriginal;}
    $("ep-preview").click();
    await until(()=>blocks(4)&&$("ep-info").textContent.includes("/51"),"读取全部候选的分区统计");
    check(window.partitionUI.submission().tile_ids.join()==="R1C1","重新预览应保留原选块");
    check(visible($("ep-contributors"))&&!$("ep-contributors").disabled,"所选块可勾选贡献影像");
    $("ep-contributors").click();
    await until(()=>!onlineBusy&&blocks(4)&&onlinePage.selected_count===3&&
      $("ep-selection").textContent.includes("1 景仅部分分析"),"追加勾选本块贡献景并保留跨页选择");
    $("ep-clear").click();
    await tab("filter");
    check(!mesh(),"离开分析页应清除分区图层");
    await tab("analysis");
    await until(()=>blocks(4),"返回后恢复原分区");
    $("ep-box").click();
    check($("ep-box").getAttribute("aria-pressed")==="true","进入框选模式");
    // 从筛选页提交一批未知项，读取方式有意与分析页偏好相反。拦截提交和进度，不读影像。
    $("ef-local").click();
    await tab("filter");
    await filter("all",51);
    $("online-effective").value="50";
    $("online-effective").dispatchEvent(new Event("change",{bubbles:true}));
    await until(()=>visible($("sq-threshold-unknown"))&&!onlineBusy,"准备仅核验未知项");
    $("sq-threshold-unknown").click();
    await until(()=>visible($("sq-unknown-check"))&&!onlineBusy,"本批核验入口");
    check($("sq-unknown-local").checked,"进入未知项时沿用分析页读取偏好");
    $("sq-unknown-local").click();
    const confirmOriginal=window.confirm;
    let acceptJob,finish,payload;
    const reply=data=>new Response(JSON.stringify(data),{headers:{"Content-Type":"application/json"}});
    window.confirm=()=>true;
    window.fetch=(url,opts)=>{
      if(!url.endsWith("/effective"))return fetchOriginal(url,opts);
      if(opts.method==="POST"){
        payload=JSON.parse(opts.body);
        return new Promise(resolve=>{acceptJob=resolve;});
      }
      return new Promise(resolve=>{finish=resolve;});
    };
    try{
      $("sq-unknown-check").click();
      await until(()=>acceptJob,"截获未知项分析请求");
      check(!payload.local_only&&["scope","local","force"].every(k=>$("ef-"+k).disabled),
        "提交等待期间不得修改本轮参数");
      const job={...payload,id:"offline",running:true,stage:"离线模拟",total:payload.ids.length,
        completed:0,known:0,unknown:0,failed:0};
      acceptJob(reply(job));
      await until(()=>finish&&visible($("sq-analysis")),"未知项提交后查看实际运行状态");
      check(!$("ef-local").checked&&$("ef-local").disabled&&$("ef-source-note").textContent.includes("允许读取")&&
        $("ef-scope").value==="page"&&$("ef-scope").selectedOptions[0].textContent.includes(job.total+" 景"),
        "运行中应按提交的范围和来源展示进度");
      finish(reply({...job,running:false,completed:job.total}));
      await until(()=>$("ef-local").checked&&!$("ef-local").disabled,"完成后恢复分析页仅本地偏好");
    }finally{window.fetch=fetchOriginal;window.confirm=confirmOriginal;}
    q("[data-section=input-panel]").click();
    await until(()=>visible($("input-panel"))&&!hasOverlay()&&!visible($("sq-legend"))&&
      !editor.searchLayer.getVisible()&&!editor.previewSource.getFeatures().length,"本地输入不能残留在线足迹或有效区");
    check(!dirty&&JSON.stringify(regionDraft)===region&&!downloadManifest,"查看结果不应修改研究区或生成下载清单");
    check(!mesh()&&$("ep-box").getAttribute("aria-pressed")==="false","切换页面清除分区和框选交互");
    check(!state.jsError,state.jsError);
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  state.done=true;
})();
