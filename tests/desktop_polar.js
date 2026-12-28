(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const extent=[-23254.15683,-43505.40642,36825.12644,22844.04238];
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  function check(value,message){if(!value)throw Error(message);}
  async function until(predicate,message){
    for(let n=0;n<180;n++){if(predicate())return;await wait(45);}
    throw Error(message+' / '+$('status').textContent+' / '+$('online-status').textContent);
  }
  async function capture(id){
    if(!fixture.snapshots)return;
    await wait(300);state.capture=id;await until(()=>!state.capture,'等待截图');
  }
  const q=selector=>document.querySelector(selector);
  const change=(id,value)=>{$(id).value=value;$(id).dispatchEvent(new Event('change'));};
  const go=id=>q('[data-section="'+id+'"]').click();
  const regionGeometry=()=>editor.source.getFeatures()[0]?.getGeometry();
  const box=()=>{
    const shape=regionGeometry();
    check(shape?.getType()==='Polygon'&&shape.getCoordinates()[0].length===5,'未保留矩形四角');
    check(shape.getExtent().every((v,i)=>Math.abs(v-extent[i])<1e-6),'投影矩形偏移');
    check(shape.intersectsCoordinate([0,0]),'矩形丢失极点');
  };
  const first=()=>onlinePage?.items[0]?.scene_id;
  async function filter(text,matched){
    const previous=onlinePage;
    $('online-filter').value=text;$('online-filter-apply').click();
    await until(()=>!onlineBusy&&onlinePage!==previous&&onlinePage.offset===0&&onlinePage.matched===matched,'按编号筛选 '+text);
  }
  try{
    await openTask(fixture.task);
    change('map-view','south');q('[data-mode=rectangle]').click();
    const geometry=ol.interaction.Draw.createBox()([extent.slice(0,2),extent.slice(2)],undefined,editor.map.getView().getProjection());
    editor.draw.dispatchEvent({type:'drawend',feature:new ol.Feature(geometry)});
    check(regionDraft?.kind==='polar_rectangle'&&!$('polar-bounds').hidden,'极地框选被转换为普通经纬度区域');
    box();$('fit-region').click();
    q('[data-mode=edit]').click();
    check(!!editor.modify,'矩形角点编辑不可用');
    function pointer(type,coordinate){
      const event={type,coordinate,pixel:editor.map.getPixelFromCoordinate(coordinate),
        originalEvent:{pointerId:1,button:0,isPrimary:true,preventDefault(){}},activePointers:type==='pointerup'?[]:[{}]};
      editor.modify.handleEvent(event);
    }
    const corner=extent.slice(0,2),moved=[-21000,-40000];
    editor.map.renderSync();
    pointer('pointerdown',corner);pointer('pointerdrag',moved);pointer('pointerup',moved);
    check(regionDraft.extent[0]===moved[0]&&regionDraft.extent[1]===moved[1]&&
      regionDraft.extent[2]===extent[2]&&regionDraft.extent[3]===extent[3],'拖动角点未保持原对角');
    $('undo').click();box();
    change('polar-x0','-20000');check(regionDraft.extent[0]===-20000,'手动改边失败');
    $('undo').click();box();
    change('map-view','global');
    const lines=regionGeometry().getCoordinates();
    check(lines.every(line=>line.every((p,i)=>!i||Math.abs(line[i-1][0]-p[0])<=180)),'跨接缝连线');
    $('fit-region').click();box();
    await saveTask();check(!dirty&&current.region.pole==='south','极区矩形保存失败');
    const revision=current.revision;
    await openTask(fixture.other);await openTask(fixture.task);
    check(editor.viewKey==='south','重开后未定位南极');box();
    $('region-degrees').click();
    check(!dirty&&readRegion().extent.every((v,i)=>v===extent[i]),'切换单位损失角点精度');
    await saveTask();check(revision===current.revision,'重开后原样保存改变精度');
    $('region-metres').click();
    await capture('polar-box');
    change('online-source','lroc_nac');$('search-current-region').click();
    await until(()=>!onlineBusy&&onlinePage?.received===60&&onlinePage.directory?.[0]?.checked===60,'本地目录按 EDR 索引 60 景');
    check(onlinePage.total_loaded===60&&onlinePage.items.length===50,'本地索引分页错误');
    // 本地 NAC 目录只建 EDR 索引。另用联网模式的离线响应覆盖 EDR/CDR 按景合并。
    change('online-directory','online');$('online-submit').click();
    await until(()=>!onlineBusy&&onlinePage?.received===120,'加载 NAC');
    check(onlinePage.total_loaded===60&&onlinePage.matched===60&&onlinePage.items.length===50,'未在分页前按景合并');
    check(!$('online-type')&&!$('result-type')&&!q('#online-table [data-sort=type]')&&
      !q('#online-order [data-column=type]'),'检索阶段仍有产品类型选项');
    check(!/EDR|CDR/.test($('online-results').textContent),'结果表仍显示产品类型');
    check(onlinePage.spatial_review.study_area_m2>3.98e9,'检索面积错误');
    check(ol.extent.containsExtent(editor.map.getView().calculateExtent(editor.map.getSize()),extent),'切换检索时框选范围被裁切');
    const bySize=q('#online-table [data-sort=size]');
    bySize.click();
    await until(()=>!onlineBusy&&first()==='M100000000R'&&bySize.dataset.direction==='asc','大小升序');
    bySize.click();
    await until(()=>!onlineBusy&&first()==='M100000059R'&&bySize.dataset.direction==='desc','大小降序');
    const size=q('#online-results [data-action=size]');
    check(size.textContent==='约 132.23–264.46 MB','按景估算大小 '+size.textContent);
    size.click();
    await until(()=>size.textContent==='132.24–264.47 MB','查询归档字节数');
    check(onlinePage.selected_count===0&&!previewId,'查大小改变选择或预览');
    const coverage=q('#online-table [data-sort=coverage]');
    coverage.click();
    await until(()=>!onlineBusy&&first()==='M100000059R'&&coverage.dataset.direction==='desc','覆盖率降序');
    check(q('#online-results [data-action=size]').textContent==='132.24–264.47 MB','排序丢失归档大小');
    check(q('#online-results tr td:nth-child(2)').textContent.trim()===first(),'结果行未显示景编号');
    check(/^M100000059R[EC]$/.test(onlinePage.items[0].product_id),'产品编号丢失');
    $('online-results').querySelector('input').click();
    await until(()=>!onlineBusy&&onlinePage.selected_count===1,'跨页选择');
    await capture('polar-sort');
    coverage.click();
    await until(()=>!onlineBusy&&first()==='M100000000R'&&coverage.dataset.direction==='asc','覆盖率升序');
    check(!$("online-next").hidden&&$("status").textContent.includes("本页外 1 景"),"跨页显示勾选范围");
    const scenes=new Set(onlinePage.items.map(item=>item.scene_id));
    $('online-next').click();await until(()=>!onlineBusy&&onlinePage.offset===50,'排序后翻页');
    onlinePage.items.forEach(item=>scenes.add(item.scene_id));
    check(scenes.size===60&&onlinePage.items.length===10&&!onlinePage.has_more,'跨页存在重复或遗漏的景');
    await until(()=>editor.searchProducts.length===1,'等待异步读取已勾选足迹');
    check(onlinePage.items.at(-1).selected&&editor.searchProducts.length===1,'翻页丢失选择或重复绘制足迹');
    check(!$("status").textContent.includes("本页外"),"已翻到勾选所在页仍显示本页外");
    for(const id of ['M100000059RE','M100000059RC']){
      await filter(id,1);
      check(first()==='M100000059R'&&onlinePage.items[0].selected,'按产品编号未找到同一已选景 '+id);
    }
    await filter('M10000005',10);
    check(first()==='M100000050R','按景筛选后丢失覆盖率排序');
    q('#online-table [data-sort=resolution]').click();
    await until(()=>!onlineBusy&&first()==='M100000059R','分辨率排序');
    check(onlinePage.selected_count===1&&!dirty&&!$('online-text').value,'筛选改写勾选或查询条件');
    await openTask(fixture.other);await openTask(fixture.task);go('online-search-panel');
    check($('online-filter').value==='M10000005'&&onlinePage.matched===10&&first()==='M100000059R'&&
      onlinePage.items[0].selected,'切换任务丢失筛选、排序或勾选');
    check(document.documentElement.scrollWidth<=innerWidth,'页面横向溢出');
    const fits=el=>el.scrollWidth<=el.clientWidth+1;
    check(fits(q('#online-search-panel .filters'))&&fits(q('#online-search-panel .table-wrap')),'结果栏横向溢出');
    q('#online-results [data-action=files]').click();
    await until(()=>downloadCatalog?.files.length===3,'等待 NAC 产品页');
    check($('file-options').textContent.includes('Download EDR')&&$('file-options').textContent.includes('Download CDR'),
      '按景合并后未列出两种下载产品');
    await until(()=>!downloadCatalog.checking&&$('file-options').textContent.includes('232 kB'),'浏览图独立大小');
    for(const box of document.querySelectorAll('#file-options input'))box.click();
    check($('file-status').textContent.includes('396.94 MB'),'已勾选下载文件总量');
    $('file-apply').click();
    await until(()=>!downloadBusy&&downloadCart?.file_count===3&&!$('file-dialog').open,'加入待选文件');
    check(!$('online-search-panel').hidden&&!$('cart-shortcut').hidden,'单景选文件后应停留在检索页');
    $('cart-shortcut').click();
    await until(()=>!$('manifest-panel').hidden,'主动查看清单');
    $('download-save').click();
    await until(()=>!downloadBusy&&downloadManifest?.file_count===3,'保存历史清单');
    check(!$('cart-edit').hidden,'未提供编辑普通清单入口');
    $('cart-edit').click();
    const selectAll=$('download-select-all'),remove=$('download-remove');
    const cartRow=role=>q('#download-cart-files input[value="'+downloadCart.files.find(file=>file.role===role).id+'"]');
    check(remove.disabled&&!selectAll.checked,'清单默认勾选错误');
    selectAll.click();
    check(document.querySelectorAll('#download-cart-files input:checked').length===3,'全选漏项');
    selectAll.click();
    check(remove.disabled,'取消全选后仍可移除');
    cartRow('raw').click();cartRow('browse').click();
    check(selectAll.indeterminate&&remove.textContent.includes('2'),'部分勾选计数错误');
    check(remove.getBoundingClientRect().top>=$('manifest-panel').getBoundingClientRect().top,'移除按钮被裁切');
    await capture('cart-remove');
    const previousConfirm=window.confirm;
    try{
      window.confirm=()=>false;remove.click();
      check(!downloadBusy&&downloadCart.file_count===3&&!remove.disabled,'取消移除改动清单');
      window.confirm=()=>true;remove.click();
      await until(()=>!downloadBusy&&downloadCart?.file_count===1,'移除两项');
      check(downloadCart.files[0].role==='calibrated'&&remove.disabled&&!selectAll.indeterminate,'误删未勾选文件');
      check(downloadManifest.file_count===3&&onlinePage.selected_count===1,'误改历史清单或检索勾选');
      go('online-search-panel');q('#online-results [data-action=files]').click();
      await until(()=>downloadCatalog&&$('file-dialog').open,'重开文件选择');
      check(document.querySelectorAll('#file-options input:checked').length===1&&
        q('#file-options input:checked').value===downloadCart.files[0].id,'移除后原选择未同步');
      $('file-save').click();
      await until(()=>!downloadBusy&&!$('file-dialog').open&&downloadManifest?.file_count===1,'单景直接保存清单');
      check(!$('online-search-panel').hidden&&$('download-history').children.length===2,'单景保存应保留原页面和历史清单');
      go('manifest-panel');$('cart-edit').click();selectAll.click();remove.click();
      await until(()=>!downloadBusy&&downloadCart?.file_count===0,'移除最后一项');
      check(selectAll.disabled&&remove.disabled&&$('download-save').disabled,'清空后按钮未禁用');
    }finally{window.confirm=previousConfirm;}
    state.ok=true;
  }catch(error){state.error=error.message+' / '+error.stack;if(dirty)await saveTask();}
  state.done=true;
})();void 0;
