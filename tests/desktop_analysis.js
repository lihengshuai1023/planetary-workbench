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
    await until(()=>!$("an-results").hidden&&q("#an-list button"),"检索筛选");
    await capture("pairs");
    q("#an-list button").click();
    await until(()=>onlinePage.selected_count===2&&!$("an-close").disabled,"勾选");
    q("#an-list button:last-child").click();
    await until(()=>!$("an-run").disabled&&!$("an-terrain").hidden,"切换视角");
    $("an-range").value="0.1";$("an-step").value="30";click("an-run");
    await until(()=>!$("an-map").hidden&&$("an-preview").naturalWidth>0,"预览");
    await capture("terrain");
    click("an-close");
    q("[data-section=input-panel]").click();
    click("local-pairs");click("an-review");
    await until(()=>!$("an-results").hidden&&q("#an-list button")?.textContent.includes("处理"),"本地筛选");
    q("#an-list button").click();
    await until(()=>!$("production-panel").hidden&&$("prod-mode").value==="dem"&&$("prod-chosen").children.length===2,"放入处理");
    click("prod-terrain");
    await until(()=>!$("an-map").hidden&&$("an-preview").naturalWidth>0,"历史");
    click("an-close");
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  state.done=true;
})();
