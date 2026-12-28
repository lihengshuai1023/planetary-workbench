(async()=>{
  const state=window.archiveTest={};
  const check=(test,reason)=>{if(!test)throw Error(reason);};
  async function until(test,phase){
    state.stage=phase;
    for(let i=0;i<160;i++){
      if(test())return;
      await new Promise(resolve=>setTimeout(resolve,50));
    }
    throw Error(phase+" / "+$("batch-status").textContent);
  }
  const rates=activeRates;
  try{
    const f={status:"downloading",stream_sampled_at:Date.now()/1000,stream_speed:1000,total_bytes:10000,downloaded_bytes:3000};
    check(rates({files:[f]}).includes("7 秒"),"已下载进度或剩余时间有误");
    check(rates({files:[f,{status:"pending",downloaded_bytes:0,estimated_bytes:18000}]}).includes("整批约剩 25 秒"),"应计入排队影像的估计大小");
    check(!rates({files:[f],failed_count:1}).includes("整批约剩"),"失败时不应显示整批预计时间");
    check(!rates({files:[{...f,role:"label"},{role:"raw",status:"pending",estimated_bytes:1000000,downloaded_bytes:0}]}).includes("整批约剩"),"不能用标签速度推算影像下载时间");
    check(!rates({files:[f,{...f,total_bytes:null}]}).includes("剩"),"大小未知不能推算耗时");
    check(!rates({files:[{...f,stream_sampled_at:0}]}),"过期速度应清空");
    check(!rates({files:[f],request:"pause"}),"暂停仍估算速度");
    check(rates({files:[{...f,aria_speed:500}]}).includes("aria2 合计 500 B/s"),"未保留 aria2 速度");
    check(rates({files:[f,{...f,stream_speed:500}]}).includes("14 秒"),"同时在传的最慢文件仍未完成");
    await openTask(window.archiveFixture.task);
    document.querySelector('[data-section=online-search-panel]').click();
    await until(()=>onlinePage?.selected_count===3&&!onlineBusy,"载入三景");
    async function show(){
      $("batch-open").click();
      await until(()=>$("batch-dialog").open&&!$("batch-save").disabled,"显示拆批");
      $("batch-series").open=true;
      $("batch-pack").value=2;
      $("batch-pack").dispatchEvent(new Event("input"));
      check($("batch-parts").textContent.includes("2 份"),"拆批份数");
    }
    await show();
    const before=api;
    let stopped=false;
    window.confirm=()=>true;
    api=async(path,method,spec)=>{
      const result=await before(path,method,spec);
      if(path.endsWith("/batch-series")&&spec.position===0&&!stopped){
        stopped=true;$("batch-stop").click();
      }
      return result;
    };
    $("batch-split").click();
    await until(()=>stopped&&!batchRunning,"第一景保存断点");
    check($("batch-status").textContent.includes("已暂停")&&!$("batch-close").disabled,"暂停后不能关闭");
    $("batch-close").click();
    await until(()=>!batchPlan,"关闭");
    await show();
    check($("batch-previous").textContent.includes("继续拆批"),"重开缺少续办入口");
    $("batch-pack").value=1;
    $("batch-previous").firstElementChild.click();
    await until(()=>!batchRunning&&$("batch-receipts").children.length===2,"两份清单");
    check(!downloadCart.file_count&&!$("download-history").disabled,"不得改动待选或锁定历史");
    check(!!manifestDifference(downloadManifest),"自动恢复的分批清单不得默认勾选");
    $("batch-receipts").firstElementChild.click();
    await until(()=>!$("batch-dialog").open&&downloadManifest?.file_count===4,"打开第一份");
    check(downloadManifest.series.number===1&&downloadManifest.series.last===2,"未展示指定清单");
    check(!manifestDifference(downloadManifest),"明确选择的第一份未带入");
    $("transfer-open").click();
    check($("transfer-dialog").open&&$("transfer-choices").querySelectorAll("input:checked").length===4,"第一份未选中四个文件");
    $("transfer-dialog").close();
    await loadDownloadPreparation();
    $("transfer-open").click();
    check($("transfer-dialog").open&&!$("transfer-choices").querySelector("input:checked"),"自动载入历史不应默认勾选");
    $("transfer-dialog").close();
    const job={id:"offline",attempts:1,mode:"download",status:"failed",files:[
      {status:"completed"}, {status:"failed",error:"模拟断开"},{status:"completed",registration:"waiting_label"}]};
    const rows=$("transfer-files");
    rows.replaceChildren(...job.files.map(()=>document.createElement("tr")));
    transferJob=job;
    filterTransferProblems(job);
    $("transfer-problems").click();
    check(rows.children[0].hidden&&!rows.children[1].hidden&&!rows.children[2].hidden,"异常范围有误");
    job.attempts++;
    filterTransferProblems(job);
    check(!rows.children[0].hidden,"重试未恢复全批列表");
    transferJob=null;
    state.ok=true;
  }catch(e){state.error=e.message+" / "+e.stack;}
  state.done=true;
})();void 0;
