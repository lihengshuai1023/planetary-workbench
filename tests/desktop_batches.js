(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  function check(condition,message){if(!condition)throw Error(message);}
  async function until(test,stage,attempts=280){
    state.stage=stage;
    for(let i=0;i<attempts;i++){
      if(test())return;
      await new Promise(resolve=>setTimeout(resolve,50));
    }
    throw Error(stage+' / '+$('online-status').textContent+' / '+$('batch-status').textContent);
  }
  try{
    await openTask(fixture.task);
    document.querySelector('[data-section=online-search-panel]').click();
    const complete=$('online-complete'),stop=$('online-stop');
    await until(()=>onlinePage?.truncated&&!complete.hidden&&onlinePage.selected_count===1,'历史截断提示');
    complete.click();
    await until(()=>!stop.hidden,'停止入口');
    stop.click();
    await until(()=>!onlineBusy&&!complete.hidden&&onlinePage.id===fixture.old&&
      $('online-status').textContent.includes('已停止'),'停止后保留原记录');
    complete.click();
    await until(()=>$('online-status').textContent.includes('分批检索'),'分批进度');
    await until(()=>!onlineBusy&&!onlinePage.truncated&&onlinePage.total_loaded===5053&&complete.hidden&&
      onlinePage.selected_count===1,'补全并恢复勾选');
    await loadOnlinePage(false,5050,true);
    await until(()=>onlinePage.items.length===3&&$('online-next').disabled,'检查最后一页');
    $('online-history').value=fixture.old;
    $('online-history').dispatchEvent(new Event('change'));
    await until(()=>!onlineBusy&&!complete.hidden&&onlinePage.id===fixture.old&&onlinePage.total_loaded===5000,'检查原快照');
    // 501 景 × 2 文件。手动超出建议范围，保留前 500 景，但不能自动清空或保存。
    const ids=[];
    for(let offset=0;offset<=500;offset+=50){
      const page=await api(onlineBase()+'?offset='+offset);
      ids.push(...page.items.map(item=>item.id));
    }
    await selectOnline(ids.slice(0,501),true);
    check(onlinePage.selected_count===501,'跨页勾选景数有误');
    $('batch-open').click();
    await until(()=>!$('batch-save').disabled,'等待批量建议');
    const last=$('batch-last');
    check(last.value==='500','附带标签时应建议每批 500 景');
    $('batch-labels').click();
    check(last.value==='501','不含标签时单批可装下 501 景');
    $('batch-labels').click();
    last.value='501';last.dispatchEvent(new Event('input'));
    check(!$('batch-suggest').hidden&&$('batch-status').textContent.includes('超限'),'缺少超限提示');
    $('batch-suggest').click();
    check(last.value==='500','未应用建议范围');
    last.value='501';last.dispatchEvent(new Event('input'));
    $('batch-save').click();
    await until(()=>!batchRunning&&downloadCart.file_count===1000,'超限前保留已选产品',1200);
    check(!downloadManifest&&!$('batch-view').hidden&&$('batch-status').textContent.includes('生成并保存清单')&&
      $('batch-status').textContent.includes('501'),'超限后未告知手动保存及下一批起点');
    $('batch-view').click();
    $('download-save').click();
    await until(()=>!downloadBusy&&downloadManifest?.file_count===1000,'手动保存满额清单');
    const original=window.confirm;
    try{window.confirm=()=>true;$('download-clear').click();}finally{window.confirm=original;}
    await until(()=>!downloadBusy&&!downloadCart.file_count,'手动清空待选，不影响历史清单');
    document.querySelector('[data-section=online-search-panel]').click();
    $('batch-open').click();
    await until(()=>!$('batch-save').disabled&&!$('batch-continue').hidden,'提供续选入口');
    $('batch-kind').value='calibrated';$('batch-kind').dispatchEvent(new Event('input'));
    check($('batch-continue').hidden,'更改产品类型后不应跳过前 500 景');
    $('batch-kind').value='raw';$('batch-kind').dispatchEvent(new Event('input'));
    $('batch-continue').click();
    check($('batch-first').value==='501'&&last.value==='501'&&$('batch-results').rows.length===1,
      '应只预览下一景');
    $('batch-save').click();
    await until(()=>!batchRunning&&!$('batch-dialog').open&&downloadManifest?.file_count===2,'保存最后 1 景');
    state.ok=true;
  }catch(error){state.error=error.message+' / '+error.stack;}
  state.done=true;
})();void 0;
