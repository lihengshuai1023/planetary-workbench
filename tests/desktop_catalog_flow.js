(async()=>{
  const t=window.archiveTest={},f=window.archiveFixture,show=window.workbenchView.show;
  const check=(ok,why)=>{if(!ok)throw Error(why+" / "+$("status").textContent+" / "+$("prod-draft-note").textContent);};
  const wait=async(test,why)=>{
    for(let i=0;i<180;i++){if(test())return;await new Promise(done=>setTimeout(done,40));}
    check(false,why);
  };
  const edit=(id,value,type="input")=>{
    $(id).value=value;
    $(id).dispatchEvent(new Event(type,{bubbles:true}));
  };
  const order=()=>Array.from($("prod-chosen").querySelectorAll("li>span"),n=>n.title.split("/").pop()).join();
  const input=$("catalog-search"),matches=$("catalog-select-matches");
  const files=$("cart-count"),batch=$("transfer-count");
  async function history(id){
    edit("online-history",id,"change");
    await wait(()=>onlineSession===id&&!onlineBusy&&downloadCart,"切换历史检索");
  }
  async function counts(){
    show("online-search-panel");
    if(onlineSession!==f.full)await history(f.full);
    if($("sidebar").hidden)$("toggle-tasks").click();
    const on=id=>batch.closest("button").dataset.section===id;
    check(files.textContent==="清单 2 文件"&&batch.textContent==="待处理 4 批"&&on("manifest-panel"),"计数范围");
    check(batch.getClientRects().length&&files.getClientRects().length,"待选和待处理同时可见");
    check(batch.closest("button").scrollWidth<=batch.closest("button").clientWidth+1,"侧栏溢出");
    $("nav-professional").click();
    check(on("transfer-panel")&&!files.closest("button").contains(batch)&&batch.getClientRects().length,"专业导航批次位置");
    await history(f.empty);
    check(files.hidden&&!batch.hidden&&batch.textContent==="待处理 4 批","切换检索丢失任务级提醒");
    $("nav-professional").click();
    check(on("manifest-panel")&&batch.getClientRects().length,"恢复精简导航");
    await history(f.full);
    check(!files.hidden&&files.textContent==="清单 2 文件","切回检索未恢复文件");
    await openTask(f.other);
    check(batch.hidden&&files.hidden,"跨任务残留角标");
    await openTask(f.task);
  }
  async function selection(){
    show("input-panel");
    edit("catalog-search","left.tif");$("catalog-search-form").requestSubmit();
    await wait(()=>catalogPage.matched===1&&!matches.disabled,"首次搜索");
    edit("catalog-search","right.tif");
    check(matches.disabled&&$("catalog-select-all").disabled&&$("catalog-search-submit").textContent==="按新条件搜索","旧结果仍可全选");
    matches.click();await loadCatalog();
    check(!catalogPage.selected&&input.value==="right.tif"&&catalogPage.applied.q==="left.tif","刷新覆盖未提交条件");
    $("catalog-search-form").requestSubmit();
    await wait(()=>!matches.disabled&&catalogPage.applied.q==="right.tif","应用新条件");
    matches.click();edit("catalog-search","left.tif");
    await wait(()=>!selectionPending,"匹配勾选");
    check(input.value==="left.tif"&&catalogPage.selected===1&&products[0].selected&&products[0].path.endsWith("/right.tif"),"勾选范围或新输入错位");
    $("catalog-search-form").requestSubmit();
    await wait(()=>!matches.disabled&&catalogPage.applied.q==="left.tif","再次搜索");
    matches.click();edit("catalog-search","right.tif");$("catalog-search-form").requestSubmit();
    await wait(()=>!selectionPending&&catalogPage.selected===2,"勾选时提交下一次搜索");
    check(input.value==="right.tif"&&catalogPage.applied.q==="right.tif"&&matches.disabled,"旧勾选请求覆盖了新搜索");
    $("catalog-reset").click();
    await wait(()=>catalogPage.matched===4&&!$("catalog-clear-all").disabled,"重置筛选");
    $("catalog-clear-all").click();await wait(()=>!selectionPending&&!catalogPage.selected,"取消勾选");
  }
  async function mosaic(){
    show("production-panel");edit("prod-mode","mosaic","change");
    show("input-panel");$("catalog-select-all").click();
    await wait(()=>!selectionPending&&catalogPage.selected===4,"全选四个 TIFF");
    show("production-panel");edit("prod-res","7.5");
    $("prod-chosen").querySelector('[aria-label="上移 right.tif"]').click();
    await window.productionUI.flushDraft();
    check(order()==="elevation.tif,right.tif,left.tif,wrong.tif","初始顺序");
    $("prod-ortho").click();$("prod-sync").click();
    await wait(()=>order()==="right.tif,left.tif"&&!$("prod-sync").disabled,"读头排除非正射");
    await wait(()=>!window.productionUI.unsaved(),"自动保存两景草稿");
    check(!$("prod-ortho").checked&&catalogPage.selected===4,"排除时应重置确认、保留目录选择");
    show("input-panel");
    const row=[...$("products").children].find(r=>r.textContent.includes("elevation.tif"));
    row.querySelector("details").open=true;
    const confirm=window.confirm;
    window.confirm=msg=>msg.includes("elevation.tif");
    try{[...row.querySelectorAll("button")].find(b=>b.textContent==="从本任务移除").click();}
    finally{window.confirm=confirm;}
    await wait(()=>!selectionPending&&catalogPage.total===3,"移除已经排除的 DEM 引用");
  }
  try{
    await openTask(f.task);
    if(f.stage==="write"){await counts();await selection();await mosaic();}
    else{
      show("production-panel");
      check($("prod-mode").value==="mosaic"&&$("prod-res").value==="7.5"&&order()==="right.tif,left.tif","重开镶嵌草稿");
      check(!$("prod-ortho").checked&&$("prod-start").disabled,"重开后必须重新确认并检查");
    }
    t.stage=f.stage;t.order=order();t.ok=true;
  }catch(e){t.error=String(e);t.stack=e.stack;}
  finally{t.done=true;}
})();
