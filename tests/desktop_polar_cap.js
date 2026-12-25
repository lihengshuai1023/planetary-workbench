(async()=>{
  const state=window.archiveTest={};
  function check(value,message){if(!value)throw Error(message);}
  try{
    await openTask(window.archiveFixture.task);
    window.workbenchView.show('online-search-panel');
    const idle=async(n=1)=>{
      for(let i=0;i<200&&onlineBusy;i++)await new Promise(resolve=>setTimeout(resolve,40));
      check(!onlineBusy&&onlinePage?.items.length===n,$('online-status').textContent);
    };
    const legacy=onlinePage.items[0],original=onlinePage.id;
    check(!$('online-complete').hidden&&onlinePage.needs_repair&&!onlinePage.truncated,'旧版漏景未提示');
    check(legacy.footprint?.pole==='south'&&legacy.region_relation.status==='not_checked','历史记录无法单独恢复足迹');
    check($('online-status').textContent.includes('复核覆盖'),'缺少旧记录的复核入口说明');
    $('online-results').querySelector('[data-action=locate]').click();
    check(previewId===legacy.id&&editor.viewKey==='south','历史记录未从全球切到正确极区');
    const cap=editor.source.getFeatures()[0].getGeometry();
    check(cap.getCoordinates()[0].every(([x,y])=>Math.hypot(x,y)>300000),'极区出现了虚假经线边界');
    $('preview-close').click();
    $('online-review').click();await idle();
    check(onlinePage.items[0].region_relation.coverage_percent>0,'旧记录未恢复几何覆盖率');
    $('online-source').value='shadowcam';
    $('search-current-region').click();await idle();
    const item=onlinePage.items[0],row=$('online-results').firstElementChild;
    check(item.region_relation?.coverage_percent>0&&item.region_relation.coverage_percent<1,'整圈南极范围的几何覆盖率异常');
    check(row.querySelector('[data-action=preview]')&&item.footprint?.pole==='south','跨缝足迹不可预览');
    const source=row.querySelector('a.source-link');
    check(source?.href===item.source_url,'来源链接丢失');
    row.querySelector('[data-action=locate]').click();
    check(previewId===item.id&&editor.previewSource.getFeatures().length===1,'点击影像 ID 没有定位足迹');
    $('preview-close').click();
    row.cells[2].click();
    const preview=editor.previewSource.getFeatures()[0]?.getGeometry();
    check(previewId===item.id&&!onlinePage.selected_count&&preview?.getType()==='Polygon','点击行没有单独预览');
    const box=preview.getExtent(),view=editor.map.getView().calculateExtent(editor.map.getSize());
    check(editor.viewKey==='south'&&box[0]<0&&box[2]>0&&box[3]<0&&ol.extent.containsExtent(view,box),'南极跨缝定位错误');
    row.querySelector('input').click();
    await idle();
    $('preview-close').click();
    check(!editor.previewSource.getFeatures().length&&onlinePage.selected_count===1&&editor.searchSource.getFeatures().length===1,
      '关闭预览应保留已勾选的足迹');
    const selected=editor.searchSource.getExtent();
    check(box.every((value,i)=>Math.abs(value-selected[i])<1e-6),'勾选足迹与预览位置不同');
    const history=$('online-history');
    history.value=original;history.dispatchEvent(new Event('change'));await idle();
    $('online-results').querySelector('input').click();await idle();
    $('batch-open').click();
    check(!$('batch-integrity').hidden&&$('batch-integrity').textContent.includes('补查'),'清单未提示漏景');
    $('batch-close').click();
    window.workbenchView.show('manifest-panel');
    check(!$('manifest-integrity').hidden,'下载清单缺少完整性提示');
    $('manifest-review').click();
    check(!$('sq-query').hidden&&!$('online-complete').hidden,'未返回补查入口');
    $('online-complete').click();await idle(2);
    check(onlinePage.id!==original&&onlinePage.completed_from===original&&onlinePage.added_count===1&&
      onlinePage.selected_count===1&&onlinePage.items.some(i=>i.id===legacy.id&&i.selected)&&
      $('online-complete').hidden&&$('manifest-integrity').hidden&&!$('online-additions').hidden,'补查后计数或勾选错误');
    const ask=window.confirm;
    try{window.confirm=()=>true;$('online-additions').click();}finally{window.confirm=ask;}
    await idle(2);
    check(onlinePage.items[0].product_id==='M200000001SE'&&onlinePage.items[0].selected&&
      onlinePage.selected_count===1,'未单独勾选并置顶新增影像');
    history.value=original;history.dispatchEvent(new Event('change'));await idle();
    check(onlinePage.id===original&&onlinePage.selected_count===1&&onlinePage.needs_repair,'原检索被修改');
    state.ok=true;
  }catch(error){state.error=error.message+' / '+error.stack;}
  state.done=true;
})();void 0;
