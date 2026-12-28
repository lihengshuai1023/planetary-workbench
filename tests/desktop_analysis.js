(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const click=id=>$(id).click(),q=s=>document.querySelector(s);
  async function until(check,detail){
    for(let n=0;n<180;n++){if(check())return;await wait(50);}
    throw Error(detail+" "+$("an-message").textContent+" "+$("status").textContent);
  }
  async function capture(id){
    if(!fixture.snapshots)return;
    await wait(230);state.capture=id;await until(()=>!state.capture,"等待截图");
  }
  try{
    await openTask(fixture.task);
    q("[data-section=online-search-panel]").click();
    await until(()=>onlinePage?.total_loaded===2&&!onlineBusy,"检索载入");
    click("online-pairs");click("an-review");
    await until(()=>!$("an-results").hidden&&!$("an-close").disabled,"像对预览");
    if(onlinePage.selected_count)throw Error("仅筛选不得改变勾选");
    $("an-bulk").open=true;click("an-select-all");
    await until(()=>!$("an-results").hidden&&q("#an-list .an-pick")&&!$("an-close").disabled&&onlinePage.selected_count===2,"检索筛选并勾选");
    await capture("pairs");
    click("an-clear-all");
    await until(()=>onlinePage.selected_count===0&&!$("an-close").disabled,"取消像对匹配勾选");
    q("#an-list .an-pick").click();
    await until(()=>onlinePage.selected_count===2&&!$("an-close").disabled,"勾选");
    q("#an-list .an-view").click();
    await until(()=>!$("an-run").disabled&&!$("an-terrain").hidden,"切换视角");
    $("an-range").value="0.1";$("an-step").value="30";click("an-run");
    await until(()=>!$("an-map").hidden&&$("an-preview").naturalWidth>0,"预览");
    await capture("terrain");
    click("an-close");
    q("[data-section=input-panel]").click();
    click("local-pairs");click("an-review");
    await until(()=>!$("an-results").hidden&&q("#an-list .an-use")?.textContent.includes("处理"),"本地筛选");
    click("an-select-all");
    await until(()=>!$("an-close").disabled&&q("#an-list tr.is-selected")&&catalogPage.selected===2,"本地像对全选");
    q("#an-list .an-scene input").click();
    await until(()=>!$("an-close").disabled&&q("#an-list tr.is-partial")&&catalogPage.selected===1,"本地像对单景取消");
    q("#an-list .an-use").click();
    await until(()=>!$("production-panel").hidden&&$("prod-mode").value==="dem"&&$("prod-chosen").children.length===2,"放入处理");
    q('[aria-controls="prod-tools-menu"]').click();
    await until(()=>$("prod-terrain").getClientRects().length,"展开辅助工具");
    click("prod-terrain");
    await until(()=>!$("an-map").hidden&&$("an-preview").naturalWidth>0,"历史");
    click("an-close");
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  state.done=true;
})();
