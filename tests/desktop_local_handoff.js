(async()=>{
  const t=window.archiveTest={},f=window.archiveFixture,show=window.workbenchView.show;
  const expect=(ok,why)=>{if(!ok)throw Error(why+" / "+$("catalog-result").textContent+" / "+$("prod-hint").textContent);};
  const edit=(id,value)=>{$(id).value=value;$(id).dispatchEvent(new Event("input",{bubbles:true}));};
  const wait=async(test,msg)=>{
    for(let i=0;i<220;i++){if(test())return;await new Promise(done=>setTimeout(done,40));}
    expect(false,msg);
  };
  const order=()=>[...$("prod-chosen").querySelectorAll("li>span")].map(s=>s.title.split("/").pop()).join();
  async function submit(path){
    edit("catalog-path",path);
    const button=document.querySelector("#catalog-form [type=submit]");
    button.click();await wait(()=>!button.disabled,"导入结束");
  }
  async function first(){
    await openTask(f.terrain);show("input-panel");
    expect(!$("catalog-process").textContent.includes("镶嵌"),"已知 DEM 不应推荐镶嵌");
    show("production-panel");
    expect($("prod-mode").value!=="mosaic"&&$("prod-smart").hidden,"空的选片方案在其他处理类型下也应隐藏");
    await openTask(f.task);show("input-panel");$("catalog-import").click();
    await submit(f.empty);
    expect($("catalog-dialog").open&&$("catalog-result").textContent.includes("子目录"),"空目录缺少纠错提示");
    await submit(f.source);
    expect(!$("catalog-dialog").open&&!catalogPage.selected&&catalogPage.total===2,"导入完成应回到列表并保留未勾选");
    expect($("products").rows[0].cells[3].textContent.includes("KiB"),"小样文件大小误显示为零");
    edit("catalog-search","no_such_image");$("catalog-search-form").requestSubmit();
    await wait(()=>!catalogPage.matched,"零匹配");
    expect($("catalog-empty").textContent.includes("重置筛选"),"零匹配与未导入未区分");
    $("catalog-reset").click();await wait(()=>catalogPage.matched===2,"重置条件");
    $("catalog-select-all").click();await wait(()=>!selectionPending&&catalogPage.selected===2,"勾选两景");
    expect($("catalog-process").textContent.includes("正射镶嵌"),"首次纯 TIFF 未提供明确操作");
    $("catalog-process").click();
    await wait(()=>$("prod-mode").value==="mosaic"&&!$("prod-plan").disabled,"载入勾选的正射候选");
    expect(!$("prod-ortho").checked&&$("prod-start").disabled,"不可自动确认");
    edit("prod-res","7.5");
    expect($("prod-output-scope").value==="images"&&$("prod-plan").textContent==="检查方案"&&!$("prod-ortho-field").hidden,
      "无区域应允许默认按已有正射范围规划");
    $("prod-output-scope").value="task";
    $("prod-output-scope").dispatchEvent(new Event("change",{bubbles:true}));
    expect($("prod-plan").textContent==="设置研究区"&&$("prod-start").hidden&&$("prod-queue").hidden&&$("prod-ortho-field").hidden,"缺少研究区时应直接显示设置入口");
    $("prod-plan").click();
    await wait(()=>!$("back-to-production").hidden,"未设置时允许返回");
    $("back-to-production").click();
    await wait(()=>!$("production-panel").hidden,"取消设置研究区");
    expect(!current.region&&current.revision===1&&$("prod-res").value==="7.5"&&order()==="left.tif,right.tif","取消时不得改动范围、影像或格距");
    $("prod-plan").click();
    await wait(()=>$("workspace").dataset.view==="study-panel","转到研究区");
    if(!$("has-region").checked)$("has-region").click();
    for(const [key,v] of Object.entries({west:-.01,east:.01,south:-.01,north:.01}))edit(key,String(v));
    $("save").click();await wait(()=>!saving&&current.revision===2,"保存研究区");
    expect(!$("production-panel").hidden&&$("resume-production").hidden,"保存研究区后应自动回到同一份方案");
  }
  try{
    if(f.stage==="first")await first();
    else{await openTask(f.task);show("production-panel");}
    expect(order()==="left.tif,right.tif"&&$("prod-res").value==="7.5"&&$("prod-mode").value==="mosaic","影像顺序或格距丢失");
    expect($("prod-plan").textContent==="检查方案"&&$("prod-plan").classList.contains("primary")&&$("prod-start").hidden&&$("prod-queue").hidden&&!$("prod-ortho-field").hidden,"先检查方案再显示执行入口");
    expect($("prod-smart").hidden,"纯本地首次处理不应显示不存在的选片方案");
    expect(!$("prod-ortho").checked&&$("prod-start").disabled,"保存后不可自动确认或启用运行");
    $("prod-plan").click();
    expect(document.activeElement===$("prod-ortho")&&!$("prod-hint").querySelector("button"),"应在原处补充确认");
    $("prod-ortho").click();$("prod-plan").click();
    await wait(()=>!$("prod-start").disabled,"真实方案检查");
    expect(!$("prod-start").hidden&&!$("prod-queue").hidden&&!$("prod-plan").classList.contains("primary"),"通过后应可运行或加入队列");
    edit("prod-res","8");
    expect($("prod-start").disabled&&$("prod-start").hidden&&$("prod-queue").hidden&&$("prod-plan").classList.contains("primary"),"修改参数应先重新检查");
    edit("prod-res","7.5");
    expect($("production-panel").scrollWidth<=$("production-panel").clientWidth+1,"窄屏横向溢出");
    t.stage=f.stage;t.order=order();t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  finally{t.done=true;}
})();void 0;
