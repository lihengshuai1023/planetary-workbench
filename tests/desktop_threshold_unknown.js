(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  const visible=id=>$(id).getClientRects().length>0;
  const wait=async fn=>{
    for(let i=0;i<120;i++){if(!onlineBusy&&fn())return;await new Promise(resolve=>setTimeout(resolve,40));}
    throw Error($("sq-filter-info").textContent+" / "+$("status").textContent);
  };
  try{
    await openTask(fixture.task);
    document.querySelector("[data-section=online-search-panel]").click();
    await wait(()=>onlinePage?.id===fixture.sid);
    document.querySelector('[data-sq-tab="filter"]').click();
    check(onlinePage.effective_key&&!$("online-effective").disabled&&!$("online-effective-status").disabled,
      "不限区域找到的影像应能按已保存的研究区核对有效覆盖");
    $("online-order").value="product_desc";
    $("online-effective").value="0";
    $("online-effective-status").value="unknown";
    $("online-effective-status").dispatchEvent(new Event("change",{bubbles:true}));
    await wait(()=>onlinePage.matched===0&&visible("online-empty-action"));
    check($("online-empty-note").textContent.includes("填 0")&&$("online-empty-action").textContent.includes("清空"),"未知与零下限冲突应直接给出修正方法");
    $("online-empty-action").click();
    await wait(()=>!$("online-effective").value&&onlinePage.matched>0);
    check($("online-effective-status").value==="unknown"&&$("online-order").value==="product_desc"&&onlinePage.selected_count===3,
      "清空冲突值不应误改分析状态、排序或勾选");
    $("online-effective-status").value="all";
    $("online-effective").value="50";
    $("online-scene-rate").value="50";
    $("online-scene-rate").dispatchEvent(new Event("change",{bubbles:true}));
    await wait(()=>onlinePage.matched===0&&visible("online-empty-action"));
    check($("sq-threshold-unknown").textContent==="查看未知 4 景"&&visible("sq-threshold-unknown"),"双门槛不能重复计数");
    $("online-empty-action").click();
    await wait(()=>onlinePage.matched===4&&visible("online-unknown-return"));
    check(onlinePage.selected_count===3&&onlinePage.items.filter(row=>row.selected).length===2&&
      !onlinePage.items.some(row=>row.effective?.coverage===0),"查看不改变勾选，已知 0% 不算未知");
    document.querySelector('#online-table [data-sort="product"]').click();
    await wait(()=>$("online-order").value==="product_asc"&&onlinePage.items[0].product_id.includes("739"));
    $("online-unknown-return").click();
    await wait(()=>onlinePage.matched===0&&onlinePage.selected_count===3);
    check(onlinePage.outside_selection.join()===fixture.selected.join(),"原有勾选 ID 应完全不变");
    check($("online-scene-rate").value==="50"&&$("online-effective").value==="50"&&
      $("online-order").value==="product_desc"&&!$("online-scene-rate").disabled,"返回后精确恢复筛选和排序");
    $("sq-threshold-unknown").click();
    await wait(()=>onlinePage.matched===4);
    $("online-select-all").click();
    await wait(()=>onlinePage.selected_count===5&&onlinePage.matched===4);
    $("sq-threshold-unknown").click();
    await wait(()=>onlinePage.matched===0&&onlinePage.selected_count===5);
    state.ok=true;
  }catch(e){state.error=e.message;state.stack=e.stack;}
  finally{state.done=true;}
})();
