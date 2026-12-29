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
    const id=onlinePage.items[0].product_id;
    change("online-filter",id,"input");click("online-filter-apply");
    await until(()=>!onlineBusy&&onlinePage.matched===1,"按完整编号筛到一景");
    change("online-filter",id.slice(0,3),"input");
    if(!$("online-select-all").disabled||!text("online-filter-apply").includes("应用")||!text("sq-filter-info").includes(id))
      throw Error("未提交的编号不可改变批量范围，摘要应保持原编号");
    click("online-select-all");
    if(onlinePage.selected_count||onlineBusy)throw Error("待应用条件触发了批量勾选");
    click("online-filter-reset");
    await until(()=>!onlineBusy&&onlinePage.matched===51,"清除编号并保留空勾选");
    const sorted=q('#online-table [data-sort="selected"]'),list=$("online-results");
    const scroller=list.closest(".table-wrap");
    const rowBox=n=>list.children[n]?.querySelector('input[type="checkbox"]');
    const accessible=box=>{
      const b=box.getBoundingClientRect();
      return document.elementFromPoint(b.x+b.width/2,b.y+b.height/2)===box;
    };
    sorted.click();
    await until(()=>!onlineBusy&&onlinePage.order==="selected_desc","按勾选排序");
    scroller.scrollTop=scroller.scrollHeight;await wait(180);
    const last=rowBox(49);
    if(!accessible(last))throw Error("最末行被滚动条遮挡");
    last.focus({preventScroll:true});last.click();
    await until(()=>!onlineBusy&&onlinePage.selected_count===1,"勾选末行后移到首行");
    if(document.activeElement!==rowBox(0)||!rowBox(0).checked||!accessible(rowBox(0)))
      throw Error("同页重新排序后焦点应跟随原影像且可见");
    for(const key of ["ArrowDown","ArrowUp"]){
      const direction=key==="ArrowDown"?1:-1;
      for(let i=1;i<50;i++){
        const target=rowBox(direction===1?i:49-i);
        document.activeElement.dispatchEvent(new KeyboardEvent("keydown",{key,bubbles:true,cancelable:true}));
        if(document.activeElement!==target||!accessible(target))
          throw Error(key+" 连续移动时勾选框被遮挡或焦点丢失 · "+i);
      }
    }
    click("online-next");await until(()=>onlineOffset===50&&list.children.length===1,"勾选排序第二页");
    const other=rowBox(0);
    other.focus();other.click();
    await until(()=>!onlineBusy&&onlinePage.selected_count===2,"第二页勾选移到首页");
    if(onlineOffset!==50||other===rowBox(0)||document.activeElement!==rowBox(0)||rowBox(0).checked||!accessible(rowBox(0)))
      throw Error("影像移出本页后应保留当前页并将焦点留在原行位置");
    const confirmBefore=window.confirm;
    try{
      let prompt;
      window.confirm=question=>{prompt=question;return false;};
      click("online-clear-all");
      if(!prompt?.includes("2 景不在当前表格")||onlineBusy||onlinePage.selected_count!==2)
        throw Error("取消跨页清除应保留全部勾选");
      window.confirm=()=>true;
      click("online-clear-all");await until(()=>!onlineBusy&&!onlinePage.selected_count,"撤销测试勾选");
    }finally{window.confirm=confirmBefore;}
    change("online-order","source");await until(()=>!onlineBusy&&onlineOffset===0&&onlinePage.order==="source","还原影像顺序");
    change("online-effective","101","input");change("online-effective","101");
    if($("online-effective-error").hidden||!$("online-select-all").disabled)throw Error("未标识非法有效覆盖率");
    for(const n of [1,2]){
      const markerWidth=sorted.getBoundingClientRect().width,left=scroller.scrollLeft;
      document.querySelectorAll("#online-results input")[n-1].click();
      if(onlineBusy&&Math.abs(sorted.getBoundingClientRect().width-markerWidth)>1)
        throw Error("请求期间表头宽度变化会截断横向滚动");
      await until(()=>!onlineBusy&&onlinePage.selected_count===n&&text("sq-selected").includes(n+" 景"),"越界时同步单景勾选");
      if(Math.abs(scroller.scrollLeft-left)>1)throw Error("勾选不应改变横向位置");
    }
    q("[data-sq-tab=download]").click();
    await until(()=>document.querySelectorAll("#sq-picks [data-mark]").length===2,"核对显示的勾选列表");
    if(!text("sq-pick-count").includes("勾选 2 景")||$("batch-open").getClientRects().length||!$("sq-save").getClientRects().length)
      throw Error("数量不符或出现两个保存入口");
    click("sq-clear");await until(()=>!onlinePage.selected_count&&!onlineBusy,"清空仅当页的两景");
    q("[data-sq-tab=filter]").click();click("online-filter-reset");
    await until(()=>!onlineBusy&&$("online-effective-error").hidden,"修正数值后恢复筛选");
    q("[data-sq-tab=query]").click();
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
    change("ip-min_resolution","3");change("ip-max_resolution","2");
    if(!$("ip-filter").disabled||!$("ip-apply").disabled||!text("ip-count").includes("分辨率"))
      throw Error("未标明错误的范围或仍可提交");
    change("ip-min_resolution","");change("ip-max_resolution","");
    await until(()=>matched(4),"仅筛选之前试算");
    if(q("#image-picker button[type=submit]")!==$("ip-filter"))throw Error("回车默认应保留原勾选");
    const initialSelection=onlinePage.selection_key;
    click("ip-filter");
    await until(()=>!$("image-picker")&&!onlineBusy&&onlinePage.matched===4,"仅筛选列表");
    if(onlinePage.selection_key!==initialSelection||onlinePage.selected_count!==51)throw Error("仅筛选修改了跨页勾选");
    click("online-conditions");
    if($("ip-start").value!=="2023-02-01"||$("ip-sensor").value!=="shadowcam")throw Error("仅筛选后未恢复条件");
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
    if($("ip-filter"))throw Error("核验范围选择不应出现只筛选操作");
    await until(()=>matched(4),"在有效区分析前按条件选择");click("ip-apply");
    await until(()=>!$("image-picker")&&$("ef-scope").value==="selected"&&text("ef-status").includes("已选 4 景"),"有效区范围同步");
    click("smart-list");await until(()=>$("smart-dialog").open,"智能选片候选");
    if(!$("sm-only").getClientRects().length)throw Error("勾选范围应直接可见");
    $("sm-geo").closest("details").open=true;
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
    const order=()=>Array.from($("prod-chosen").querySelectorAll("li>span:first-child"),n=>n.textContent);
    const original=order();
    q("#prod-chosen li:nth-child(2) button").click();
    const manual=order();
    if(manual.length!==3||manual[0]===original[0])throw Error("必须先明确修改处理顺序");
    click("prod-conditions");change("ip-operation","replace");change("ip-extension","cub");
    await until(()=>matched(3),"按相同条件重新选择");
    click("ip-apply");
    await until(()=>!$("image-picker"),"确认仅选匹配项");
    if(JSON.stringify(order())!==JSON.stringify(manual))throw Error("按条件选择不应重置原有处理顺序");
    click("prod-all");
    await until(()=>$("prod-chosen").children.length===114,"处理跨页全选");
    click("prod-clear");change("prod-mode","dem");click("prod-all");
    await until(()=>!$("prod-chosen").children.length&&$("analysis-dialog").open&&
      $("an-source").value==="processing-filter"&&text("prod-all").includes("114 景"),"全量带入选对，禁止截成两景");
    click("an-close");
    await until(()=>!$("analysis-dialog").open,"取消组对");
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
    const ask=window.confirm;
    try{
      let message="";
      window.confirm=question=>{message=question;return true;};
      click("online-clear-all");
      if(!message.includes("51 景")||!message.includes("1 景不在当前表格"))throw Error("跨页清空缺少总数量和隐藏数量");
    }finally{window.confirm=ask;}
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
