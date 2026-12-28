(async()=>{
  const t=window.archiveTest={},fixture=window.archiveFixture,ui=window.productionUI;
  const el=key=>$("prod-"+key);
  const assert=(v,msg)=>{if(!v)throw Error(msg+" / "+el("source-info").textContent);};
  try{
    await openTask(fixture.task);
    window.workbenchView.show("production-panel");
    el("mode").value="mosaic";
    el("mode").dispatchEvent(new Event("change",{bubbles:true}));
    for(const msg of ["格式匹配 4","头部已读 1","未检查 2","检查未完成 1"])
      assert(el("source-info").textContent.includes(msg),msg);
    assert(el("chosen").children.length===4,"初检前保留待核验文件");
    assert($("prod-header-check")&&!$("prod-header-check").disabled,"未读文件应能单独检查");
    $("prod-header-check").click();
    // 先回填头部计数，目录同步完成后才可操作本次选择。
    for(let i=0;i<130&&(!el("source-info").textContent.includes("头部已读 2")||
        !el("raster-warning")||el("raster-warning").querySelector("button").disabled);i++)
      await new Promise(ok=>setTimeout(ok,60));
    assert(el("source-info").textContent.includes("已知不可读 1"),"显示后发现的异常");
    assert(el("chosen").children.length===4&&el("plan").disabled&&el("start").disabled,"保留原输入，禁用检查和运行");
    assert(el("chosen").textContent.includes("检查基础配置")&&el("chosen").textContent.includes("查看原因"),"复核入口");
    assert(el("source-info").textContent.includes("头部已读 2")&&!$("prod-header-check")&&
        !el("raster-warning").querySelector("button").disabled,"首次读取后更新状态并允许移除异常");
    const skip=()=>el("raster-warning").querySelector("button").click();
    window.confirm=()=>false;skip();
    assert(el("chosen").children.length===4,"取消后保持原状");
    window.confirm=()=>true;skip();
    assert(el("chosen").children.length===3&&!el("chosen").textContent.includes("1-bad"),"仅移除本次异常");
    assert(!el("plan").disabled&&el("start").disabled,"仍须正式检查方案");
    assert(el("available").querySelector("button").disabled,"已知不可读不可直接追加");
    el("chosen").querySelector('[data-recheck-raster="'+fixture.tool+'"]').click();
    for(let i=0;i<100&&!el("source-info").textContent.includes("头部已读 3");i++)
      await new Promise(ok=>setTimeout(ok,60));
    assert(el("source-info").textContent.includes("头部已读 3")&&!el("chosen").textContent.includes("检查基础配置"),"单项复查通过");
    assert(el("chosen").children.length===3,"复查不改变输入和顺序");
    await ui.flushDraft();
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  t.done=true;
})();void 0;
