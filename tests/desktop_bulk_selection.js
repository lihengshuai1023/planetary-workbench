(async()=>{
  const t=window.archiveTest={},fixture=window.archiveFixture;
  const wait=ms=>new Promise(done=>setTimeout(done,ms));
  const click=id=>$(id).click(),q=s=>document.querySelector(s),text=id=>$(id)?.textContent||"";
  const change=(id,value,evt="change")=>{$(id).value=value;$(id).dispatchEvent(new Event(evt,{bubbles:true}));};
  const ready=()=>!$("dc-refresh").disabled;
  async function until(check,label){
    t.stage=label;
    for(let n=0;n<130;n++){if(check())return;await wait(50);}
    throw Error([label,...["status","ip-count","dc-count","dc-progress","dc-dialog-note","prod-message","online-status"].map(text)].join(" | "));
  }
  async function capture(name){
    if(!fixture.snapshots)return;
    await wait(200);t.capture=name;await until(()=>!t.capture,"等待截图");
  }
  const matched=n=>!$("ip-apply").disabled&&text("ip-count").includes("匹配 "+n+" 景");
  try{
    window.addEventListener("error",e=>{t.jsError=e.message;});
    await openTask(fixture.task);
    q("[data-section=online-search-panel]").click();
    await until(()=>onlinePage?.total_loaded===51&&!onlineBusy,"载入 51 景");
    await capture("bulk-online");
    const more=q("#online-search-panel .list-more");
    if(more.getClientRects().length){
      more.click();
      if(!$("online-select-page").getClientRects().length)throw Error("窄窗口更多操作没有展开");
      click("online-select-page");
      await until(()=>!onlineBusy&&onlinePage.selected_count===50&&more.getAttribute("aria-expanded")==="false","仅勾选本页并收起菜单");
    }
    click("online-select-all");
    await until(()=>onlinePage?.selected_count===51&&!onlineBusy,"在线跨页全选");
    click("online-conditions");
    change("ip-sensor","shadowcam");
    change("ip-start","2023-02-01");change("ip-end","2023-02-02");
    change("ip-operation","replace");
    await until(()=>matched(4),"按日期和仪器组合");
    await capture("bulk-filter");
    click("ip-apply");
    await until(()=>!$("image-picker")&&onlinePage?.selected_count===4&&onlinePage.matched===4,"替换选中");
    click("online-conditions");change("ip-sensor","lroc_nac");
    await until(()=>text("ip-count").includes("匹配 0 景")&&$("ip-apply").disabled,"不允许零命中覆盖选择");
    q("#image-picker .panel-heading button").click();
    await until(()=>!$("image-picker"),"取消条件");
    click("online-filter-reset");
    await until(()=>onlinePage.matched===51&&onlinePage.selected_count===4,"清筛不清勾选");
    click("online-clear-all");await until(()=>!onlineBusy&&!onlinePage.selected_count,"清除在线勾选");
    click("ef-conditions");change("ip-start","2023-02-01");change("ip-end","2023-02-02");
    await until(()=>matched(4),"在有效区分析前按条件选择");click("ip-apply");
    await until(()=>!$("image-picker")&&$("ef-scope").value==="selected"&&text("ef-status").includes("已选 4 景"),"有效区范围同步");
    click("smart-list");await until(()=>$("smart-dialog").open,"智能选片候选");
    $("sm-only").closest("details").open=true;
    change("sm-geo","23","input");
    click("sm-all");
    await until(()=>!$("sm-run").disabled&&$("sm-only").checked&&text("sm-checked").includes("51 景"),"智能选片跨页勾选");
    click("sm-conditions");change("ip-operation","replace");
    await until(()=>matched(4),"按已有条件恢复候选");click("ip-apply");
    await until(()=>!$("image-picker")&&onlinePage.selected_count===4&&text("sm-checked").includes("4 景"),"智能选片修改候选");
    if($("sm-geo").value!=="23")throw Error("切换候选后丢失手工设置的几何覆盖率");
    click("smart-close");
    click("online-filter-reset");await until(()=>!onlineBusy&&onlinePage.matched===51,"清除候选筛选");
    click("online-clear-all");await until(()=>!onlineBusy&&!onlinePage.selected_count,"清除候选勾选");
    q("[data-section=input-panel]").click();
    await until(()=>catalogPage?.total===114&&!selectionPending,"本地目录");
    await capture("bulk-local");
    click("catalog-conditions");change("ip-level","EDR");change("ip-extension","img");change("ip-sensor","lroc_nac");
    await until(()=>matched(111),"精确识别本地 IMG");
    await capture("bulk-local-filter");
    click("ip-apply");
    await until(()=>!$("image-picker")&&catalogPage.selected===111&&catalogPage.matched===111,"跨 100 项目录页");
    click("catalog-reset");await until(()=>catalogPage.matched===114&&catalogPage.selected===111,"重置条件");
    click("catalog-clear-all");await until(()=>!selectionPending&&!catalogPage.selected,"取消全部本地勾选");
    q("[data-section=production-panel]").click();
    await until(()=>!$("prod-conditions").disabled&&$("prod-available").children.length,"处理输入");
    change("prod-mode","calibrate");click("prod-clear");click("prod-conditions");
    change("ip-extension","cub");
    await until(()=>matched(3),"处理可用影像");
    click("ip-apply");
    await until(()=>!$("image-picker")&&$("prod-chosen").children.length===3&&!catalogPage.selected,"处理勾选独立");
    click("prod-all");
    await until(()=>$("prod-chosen").children.length===114,"处理跨页全选");
    click("prod-clear");change("prod-mode","dem");click("prod-all");
    await until(()=>!$("prod-chosen").children.length&&text("prod-hint").includes("最多 2 景"),"两景限制禁止截断");
    q("[data-section=data-center]").click();
    await until(()=>ready()&&!$("aux-conditions").disabled,"辅助数据勾选入口");
    change("aux-input","local");click("aux-conditions");change("ip-extension","cub");
    await until(()=>matched(3),"按景检查前按条件选择本地影像");click("ip-apply");
    await until(()=>!$("image-picker")&&catalogPage.selected===3&&text("aux-hint").includes("已选 3 景"),"同步本地输入");
    click("aux-all");
    await until(()=>!$("aux-input").disabled&&catalogPage.selected===114&&text("aux-hint").includes("已选 114 景"),"辅助输入跨页全选");
    change("aux-input","online");click("aux-all");
    await until(()=>!$("aux-input").disabled&&onlinePage.selected_count===51&&text("aux-hint").includes("已选 51 景"),"辅助数据在线全选");
    q("[data-dc=files]").click();
    await until(()=>ready()&&q("#dc-rows input"),"数据管理列表");
    change("dc-q","calibration-","input");click("dc-select-matches");
    await until(()=>ready()&&text("dc-count").includes("已选 512"),"目录选择超过 500");
    click("dc-lock");await until(()=>ready()&&text("dc-help").includes("手动锁定 512"),"跨页锁定");
    click("dc-unlock");await until(()=>ready()&&text("dc-help").includes("受保护 512"),"跨页解锁");
    click("dc-preview");await until(()=>$("dc-dialog").open&&text("dc-explain").includes("12 项")&&$("dc-confirm").disabled,"首批保留");
    click("dc-next-batch");await until(()=>$("dc-dialog").open&&text("dc-impact").includes("跳过 12 项"),"余下 12 项");
    click("dc-cancel");click("dc-clear-checked");click("dc-clear");await until(()=>ready()&&text("dc-count").includes("已选 0"),"取消跨页勾选");
    change("dc-cleanup","kernel");
    await until(()=>ready()&&text("dc-count").includes("匹配 1 项"),"仅显示可回收按景核");
    click("dc-all");
    await capture("bulk-kernels");
    click("dc-kernel");
    await until(()=>$("dc-dialog").open&&!$("dc-confirm").disabled&&text("dc-impact").includes("可移入回收站 1"),"独立预览按景核");
    await capture("bulk-kernel-preview");
    click("dc-confirm");
    await until(()=>ready()&&!$("dc-restore-kernels").hidden&&text("dc-impact").includes("释放 0 B"),"回收不虚报释放");
    q("#dc-dialog [data-close]").click();click("dc-open-trash");
    await until(()=>ready()&&$("dc-records").open&&q("#dc-log button"),"回收站入口");
    q("#dc-log button").click();
    await until(()=>$("dc-dialog").open&&!$("dc-restore-kernels").hidden,"重开记录");
    click("dc-restore-kernels");
    await until(()=>ready()&&text("dc-impact").includes("已还原 1 项"),"还原文件");
    q("#dc-dialog [data-close]").click();
    q("[data-section=input-panel]").click();
    await until(()=>!selectionPending&&catalogPage.selected===114,"辅助数据选择在本地输入中保持一致");
    click("catalog-clear-all");
    await until(()=>!selectionPending&&!catalogPage.selected,"清空所有本地勾选");
    q("[data-section=online-search-panel]").click();
    await until(()=>!onlineBusy&&onlinePage.selected_count===51,"辅助数据选择在检索中保持一致");
    click("online-clear-all");
    await until(()=>!onlineBusy&&!onlinePage.selected_count,"清空所有在线勾选");
    q("[data-section=data-center]").click();q("[data-dc=files]").click();
    await until(()=>ready()&&q("#dc-rows input"),"重新查看本地数据");
    click("dc-clear");await until(()=>ready()&&text("dc-count").includes("已选 0"),"重置索引筛选");
    change("dc-q","lrorg_","input");click("dc-select-matches");
    await until(()=>ready()&&q("#dc-rows button.link")&&text("dc-rows").includes("暂停的摄影测量任务"),"展示核文件的续算保护原因");
    await capture("bulk-protected-run");
    try{
      change("name","未保存的测试草稿","input");q("#dc-rows button.link").click();
      await until(()=>text("dc-help").includes("请先保存")&&current.id===fixture.task&&dirty,"查看其他任务的占用运行前保护当前草稿");
    }finally{
      await openTask(fixture.task); // Reset only this disposable fixture's draft before closing WebKit.
    }
    if(t.jsError)throw Error(t.jsError);
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  t.done=true;
})();
