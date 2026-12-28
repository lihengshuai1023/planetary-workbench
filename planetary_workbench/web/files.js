"use strict";
const fileRoles={label:'配套标签',browse:'浏览图',ancillary:'辅助数据',map_projected:'地图投影',calibrated:'CDR 定标影像',raw:'EDR 原始影像'};
const cartTypes={...fileRoles,xml:'XML 标签',lbl:'LBL 标签'};
function cartType(file){
  // 主文件和同名标签独立归类，移除 EDR 不应连带移除 XML。
  const suffix=file.filename.split('.').pop().toLowerCase();
  return file.role==='label'&&['xml','lbl'].includes(suffix)?suffix:file.role;
}
const remoteLabels={listed_on_source_page:'来源页已列出，尚未检查',reachable_not_verified:'远端可访问，内容未验证',check_failed:'远端检查失败 / 未确认'};
let downloadCart=null,downloadCatalog=null,downloadManifest=null,downloadTicket=0,fileTicket=0,downloadBusy=false,downloadEpoch=0;
// 仅在用户点选这一份后预选文件。换待选、重开检索或自动恢复历史都需重新核对。
const seriesChoices=new WeakMap();
// 目录关联在确认之前只存在于本机候选表内。
function confirmLocalReset(action){
  const pending=[...document.querySelectorAll('#location-results select')].filter(select=>select.value).length;
  return !pending||confirm(`${action}会清除 ${pending} 项尚未确认的关联更改。要继续吗？`);
}
function selectSeries(manifest){
  if(!(manifest?.series||manifest?.independent)||manifest!==downloadManifest||!downloadCart)return;
  seriesChoices.set(manifest,downloadCart);
  renderManifestStatus();
}

const cartBoxes=()=>[...document.querySelectorAll('#download-cart-files input')];
function chooseDownloadFiles(title,files,boxes,changed){
  window.imagePicker.checklist({title,changed,items:files.map((f,i)=>({
    box:boxes[i],name:f.filename,kind:cartTypes[cartType(f)]||f.role,format:f.filename.split('.').pop().toUpperCase(),
    size:f.bytes,state:boxes[i].dataset.linked!=null?(boxes[i].dataset.linked==='true'?'已关联':'未关联'):
      remoteLabels[f.remote_status]||f.remote_status
  }))});
}
$('download-conditions').addEventListener('click',()=>{
  const boxes=cartBoxes();
  chooseDownloadFiles('按条件选择清单文件',downloadCart.files,boxes,()=>{
    for(const box of boxes)box.closest('tr').classList.toggle('is-selected',box.checked);
    updateCartMarks();
  });
});
function updateCartMarks(){
  const boxes=cartBoxes(),count=boxes.filter(box=>box.checked).length;
  const all=$('download-select-all'),remove=$('download-remove');
  all.checked=count>0&&count===boxes.length;
  all.indeterminate=count>0&&count<boxes.length;
  all.disabled=downloadBusy||!boxes.length;
  $('download-conditions').disabled=all.disabled;
  remove.disabled=downloadBusy||!count;
  remove.textContent=count?`移除所选（${count}）`:'移除所选';
}
$('download-select-all').addEventListener('change',event=>{
  for(const box of cartBoxes()){
    box.checked=event.target.checked;
    box.closest('tr').classList.toggle('is-selected',box.checked);
  }
  updateCartMarks();
});
$('download-remove').addEventListener('click',()=>removeCartFiles(cartBoxes().filter(box=>box.checked).map(box=>box.value)));
async function removeCartFiles(ids,category){
  if(downloadBusy||!downloadCart||!ids.length)return;
  const scope=category?`全部「${category}」`:'勾选的文件';
  if(!confirm(`从待选文件中移除${scope}（${ids.length} 个文件）？\n保留其他文件、检索勾选、已保存的清单、下载批次和本地文件。`))return;
  const epoch=downloadEpoch;
  cartControls(true);
  try{
    const cart=await api(onlineBase()+'/remove-files','POST',{file_ids:ids,expected_revision:downloadCart.revision});
    if(epoch!==downloadEpoch)return;
    renderDownloadCart(cart);
    status(`已移除${scope}（${ids.length} 个文件），剩余 ${cart.file_count} 个待选文件`+(cart.file_count&&downloadManifest?'，请重新保存清单':''));
  }catch(error){await cartFailure(error,epoch);}
  finally{if(epoch===downloadEpoch)cartControls(false);}
}
function renderCartTypes(files){
  const types=$('download-types');
  types.replaceChildren();
  $('download-type-row').hidden=!files.length;
  const groups=new Map();
  for(const file of files){
    const key=cartType(file);
    if(!groups.has(key))groups.set(key,[]);
    groups.get(key).push(file.id);
  }
  for(const [type,ids] of groups){
    const category=cartTypes[type],remove=node('button',`移除 ${category}（${ids.length}）`);
    remove.dataset.type=type;
    remove.title=`从待选文件中移除所有影像的 ${category}，共 ${ids.length} 个文件`;
    remove.addEventListener('click',()=>removeCartFiles(ids,category));
    types.append(remove);
  }
}

function clearDownloads(){
  ++downloadEpoch;++downloadTicket;++fileTicket;downloadBusy=false;
  downloadCart=null;downloadCatalog=null;downloadManifest=null;
  if($('file-dialog').open)$('file-dialog').close();
  lockFileSelection(false);
  $('file-options').replaceChildren();$('file-selection').hidden=true;$('file-status').textContent='';
  $('file-save').disabled=$('file-apply').disabled=true;
  if(typeof resetBatchDialog==='function')resetBatchDialog();
  manifestPlans.clear();
  window.workbenchView?.cartChanged(0);
  manifestReady(null);
  $('download-cart-files').replaceChildren();$('download-groups').replaceChildren();$('download-history').replaceChildren();$('download-document').textContent='';
  renderCartTypes([]);
  updateCartMarks();
  $('download-target').value='';$('download-target').disabled=true;
  $('download-group-list').hidden=true;$('download-clear').disabled=true;$('batch-open').disabled=true;
  $('download-cart-status').textContent='请先到“在线检索”选择下载文件';
  for(const id of ['download-refresh','download-check','download-save','download-json','download-csv','download-history'])$(id).disabled=true;
}
function cartControls(busy){
  downloadBusy=busy;
  for(const box of cartBoxes())box.disabled=busy;
  for(const group of ['download-types','download-groups'])for(const button of $(group).children)button.disabled=busy;
  updateCartMarks();
  for(const id of ['download-clear','download-check','download-save'])$(id).disabled=busy||!downloadCart?.file_count;
  $('download-refresh').disabled=busy||!onlineSession;
  $('download-history').disabled=busy||!$('download-history').children.length;
  $('batch-open').disabled=busy||onlineBusy||!downloadCart||!onlinePage?.selected_count;
  window.searchWorkspace?.cart(downloadCart?.file_count||0);
  $('download-target').disabled=busy;
  renderManifestStatus();
}
// 保存前其他窗口可能改动了待选。只重读当前待选，不触碰已保存清单、目录和本地关联草稿。
async function refreshChangedCart(epoch){
  if(epoch!==downloadEpoch)return;
  const previous=downloadCart;
  try{
    const fresh=await api(onlineBase()+'/download-cart');
    if(epoch===downloadEpoch&&fresh.revision>=(downloadCart?.revision??0))renderDownloadCart(fresh);
  }catch{
    if(epoch!==downloadEpoch||downloadCart!==previous)return;
    // 已知旧版失效。保留版本下限，区分读取失败和确实没有待选。
    ++downloadTicket;
    renderDownloadCart({revision:previous?.revision,unavailable:true,files:[],groups:{}});
  }
}
async function cartFailure(error,epoch){
  if(error.status===409)await refreshChangedCart(epoch);
  if(epoch!==downloadEpoch)return;
  if(error.status!==409)return fail(error);
  status(downloadCart?.unavailable?'待选文件已变化。读取失败，请点「刷新文件选择」。':
    '待选文件已变化，本次操作未完成。请核对最新列表后重试。',true);
}
function renderDownloadCart(cart){
  // 检查大小或刷新时仅保留同一检索内仍在列表中的移除勾选。
  const marked=new Set(cartBoxes().filter(box=>box.checked).map(box=>box.value));
  downloadCart=cart;$('download-groups').replaceChildren();
  renderCartTypes(cart.files);
  window.workbenchView?.cartChanged(cart.file_count||0);
  $('download-group-list').hidden=!cart.file_count;
  $('download-cart-status').textContent=cart.unavailable?'待选文件已变化，暂时无法读取。请点「刷新文件选择」。':cart.file_count?
    `待选文件 · 共 ${cart.file_count} 个文件 · ${downloadSizeSummary(cart)}${cart.unknown_size_count?'，可点击“检查远端大小”':''}`:
    '当前未选文件，可在在线检索中单独或批量选择';
  for(const [product,group] of Object.entries(cart.groups)){
    const remove=node('button',`移除 ${product.split(':').pop()} 的选择`);remove.addEventListener('click',()=>updateFileSelection(group.catalog_id,[],false).catch(fail));$('download-groups').append(remove);
  }
  // 清单上限 1000 个文件，全部列出，确保全选范围与表内文件一致。
  const rows=[];
  for(const file of cart.files){
    const row=node('tr'),name=node('td',file.filename),size=downloadSizeCell(file);
    const choice=node('td'),box=node('input');
    box.type='checkbox';box.value=file.id;box.checked=marked.has(file.id);
    row.classList.toggle('is-selected',box.checked);
    box.setAttribute('aria-label',`选择清单文件 ${file.filename}`);
    box.addEventListener('change',()=>{
      row.classList.toggle('is-selected',box.checked);updateCartMarks();
    });
    choice.append(box);
    name.append(node('small',cartTypes[cartType(file)]+(file.display_only?' · 仅显示用途':'')));
    size.append(node('small',remoteLabels[file.remote_status]||file.remote_status));
    row.append(choice,name,size,node('td',file.relative_path));rows.push(row);
  }
  $('download-cart-files').replaceChildren(...rows);
  cartControls(downloadBusy);
}
const manifestPlans=new Map();
function manifestOption(record){
  const prefix=(record.plan?'方案 '+record.plan.version+' · ':'')+(record.part?'分批 '+record.part+'/'+record.parts+' · ':'');
  const option=node('option',prefix+new Date(record.created_at).toLocaleString('zh-CN')+' · '+record.id.slice(0,8));
  option.value=record.id;
  return option;
}
function displayDownloadManifest(manifest){
  downloadManifest=manifest;
  manifestReady(manifest);
  $('download-document').textContent=JSON.stringify(manifest,null,2);
  $('download-json').disabled=$('download-csv').disabled=false;
}
function readDownloadIndex(task,session){
  const base=onlineBase(task,session);
  return Promise.all([api(base+'/download-cart'),api(base+'/manifests')]);
}
async function loadDownloadPreparation(preferred=null,index=null){
  if(!onlineSession)return;
  const task=current.id,session=onlineSession,ticket=++downloadTicket;
  const [cart,history]=index||await readDownloadIndex(task,session);
  if(current?.id!==task||onlineSession!==session||ticket!==downloadTicket)return;
  manifestPlans.clear();
  for(const record of history)if(record.plan?.manifest_id===record.id)manifestPlans.set(record.id,{...record.plan,part:record.part,parts:record.parts});
  if(!downloadCart||cart.revision>=downloadCart.revision)renderDownloadCart(cart);
  $('download-history').replaceChildren();
  for(const record of history)$('download-history').append(manifestOption(record));
  $('download-history').disabled=downloadBusy||!history.length;
  if(!history.length||(preferred&&!history.some(row=>row.id===preferred))){
    downloadManifest=null;manifestReady(null);
    $('download-history').value='';$('download-document').textContent='';
    $('download-json').disabled=$('download-csv').disabled=true;
    if(preferred)throw Error('指定清单不存在，请从已保存清单重新选择。');
    return;
  }
  const id=preferred||history[0].id;
  $('download-history').value=id;
  await loadDownloadManifest(id,!preferred&&!downloadManifest);
}
function updateFileSummary(){
  const catalog=downloadCatalog;
  if(!catalog||catalog.saving)return;
  if(downloadCart?.unavailable||catalog.cartRevision!==downloadCart?.revision){
    $('file-save').disabled=$('file-apply').disabled=true;
    $('file-status').textContent='待选文件已变化，请重新打开此景核对。';return;
  }
  catalog.saveFailed=false;
  if(catalog.missing){
    $('file-save').disabled=$('file-apply').disabled=true;
    $('file-status').textContent=`${catalog.sceneName} · 来源页未列出 ${catalog.missing} 个已选文件。请先在下载管理中核对待选文件，再重新打开此景。`;
    return;
  }
  const ids=new Set([...document.querySelectorAll('#file-options input:checked')].map(box=>box.value));
  const checked=ids.size;
  $('file-save').disabled=!checked;
  const existing=[catalog.product_id,...(catalog.related_ids||[])].some(key=>downloadCart.groups[key]);
  $('file-apply').textContent=existing?(checked?'仅更新待选文件':'从待选中移除此景'):'仅加入待选文件';
  if($('file-labels').checked){
    for(const file of catalog.files)if(ids.has(file.id)&&file.label_id)ids.add(file.label_id);
  }
  const chosen=catalog.files.filter(file=>ids.has(file.id));
  const automatic=chosen.length-checked;
  const selection=chosen.length?` · 已选 ${chosen.length} 个${automatic>0?'（含 '+automatic+' 个配套标签）':''} · ${selectionSizeSummary(chosen)}`:'';
  const unknown=(chosen.length?chosen:catalog.files).some(file=>file.bytes==null);
  const hint=catalog.checking?' · 正在查询大小，可直接选择':unknown?' · 可在清单中复查大小':'';
  $('file-status').textContent=`${catalog.sceneName} · 可选 ${catalog.files.length} 个文件${selection}${hint}`;
}
$('file-options').addEventListener('change',updateFileSummary);
$('file-labels').addEventListener('change',updateFileSummary);
for(const key of ['all','none','conditions'])$('file-'+key).addEventListener('click',()=>{
  if(!downloadCatalog||downloadCatalog.saving)return;
  const boxes=[...document.querySelectorAll('#file-options input')];
  if(key==='conditions')return chooseDownloadFiles('按条件选择下载产品',downloadCatalog.files,boxes,updateFileSummary);
  for(const box of boxes)box.checked=key==='all';
  updateFileSummary();
});
async function checkCatalogSizes(item,catalog,ticket,task,session){
  const epoch=downloadEpoch;
  const active=()=>ticket===fileTicket&&downloadCatalog===catalog&&$('file-dialog').open;
  let response;
  try{
    response=await api(`${onlineBase(task,session)}/file-sizes`,'POST',{catalog_id:catalog.id});
  }catch{
    // 大小查询失败时保留可选文件，允许稍后在清单中显式复查。
    if(active()){catalog.checking=false;if(!catalog.saveFailed)updateFileSummary();}
    return;
  }
  if(current?.id!==task||onlineSession!==session||epoch!==downloadEpoch||!active())return;
  window.onlineSizeUpdated?.(item.id,response.files);
  const sizes=new Map(response.files.map(file=>[file.id,file.bytes]));
  catalog.files.forEach((file,i)=>{
    const size=sizes.get(file.id);
    if(size==null)return;
    file.bytes=size;
    downloadSizeCell(file,$('file-options').children[i].children[2]);
  });
  catalog.checking=false;
  // 迟到的大小查询可以补齐表格，但不能抹掉另存失败的提示。
  if(!catalog.saveFailed)updateFileSummary();
}
async function openFileCatalog(item){
  if(downloadBusy){status('正在更新下载准备，请稍候');return;}
  const task=current.id,session=onlineSession,ticket=++fileTicket;
  $('file-selection').hidden=true;
  $('file-save').disabled=true;$('file-apply').textContent='仅加入待选文件';
  downloadCatalog=null;$('file-options').replaceChildren();$('file-apply').disabled=true;$('file-status').textContent='正在读取官方产品页的文件链接，不下载影像…';$('file-dialog').showModal();
  try{
    const [catalog,cart]=await Promise.all([api(`${onlineBase(task,session)}/files`,'POST',{product_id:item.id}),api(`${onlineBase(task,session)}/download-cart`)]);
    if(current?.id!==task||onlineSession!==session||ticket!==fileTicket||!$('file-dialog').open)return;
    if(cart.revision<downloadCart?.revision)throw Error('待选文件已变化，请重新打开此景核对。');
    downloadCatalog=catalog;catalog.cartRevision=cart.revision;renderDownloadCart(cart);
    catalog.sceneName=item.scene_id||catalog.search_product_id||item.product_id||item.id;
    const selected=new Set([catalog.product_id,...(catalog.related_ids||[])].flatMap(key=>cart.groups[key]?.file_ids||[]));
    const listed=new Set(catalog.files.map(file=>file.id));
    catalog.missing=[...selected].filter(id=>!listed.has(id)).length;
    for(const file of catalog.files){
      const row=node('tr'),box=node('input');box.type='checkbox';box.value=file.id;box.checked=selected.has(file.id);box.setAttribute('aria-label',`准备 ${file.filename}`);
      const choice=node('td');choice.append(box);row.append(choice,node('td',`${file.filename} · ${fileRoles[file.role]}${file.display_only?' · 仅显示用途':''}${file.role!=='label'&&!file.label_id?' · 源页未列出同名独立标签':''}`),downloadSizeCell(file),node('td',file.caption));$('file-options').append(row);
    }
    catalog.checking=catalog.files.some(file=>file.bytes==null);
    $('file-selection').hidden=!catalog.files.length;
    $('file-apply').disabled=!catalog.files.length;
    updateFileSummary();
    if(catalog.files.some(file=>file.bytes!=null))window.onlineSizeUpdated?.(item.id,catalog.files);
    if(catalog.checking)void checkCatalogSizes(item,catalog,ticket,task,session);
  }catch(error){if(ticket===fileTicket&&$('file-dialog').open)$('file-status').textContent=error.message;}
}
async function updateFileSelection(catalogId,ids,includeLabels,save=false){
  if(downloadBusy)throw new Error('正在更新文件清单，请稍候');
  const epoch=downloadEpoch,revision=downloadCart.revision;cartControls(true);
  try{
    const cart=await api(`${onlineBase()}/download-cart`,'PUT',{catalog_id:catalogId,file_ids:ids,include_labels:includeLabels,expected_revision:revision});
    if(epoch===downloadEpoch){
      if(cart?.revision!==revision+1||cart.revision<downloadCart.revision||
          ids.some(id=>!cart.files.some(file=>file.id===id)))
        throw Error('待选回执与本次选择不符，未另存清单。请重新打开此景核对。');
      renderDownloadCart(cart);
      // 合并成功、另存失败时允许基于刚写入的版本重试。
      if(downloadCatalog?.id===catalogId&&downloadCatalog.saving)downloadCatalog.cartRevision=cart.revision;
      if(save)return await saveDownloadManifest(cart.revision);
      status(cart.file_count?`当前已选 ${cart.file_count} 个文件，请生成清单后再下载`:'文件选择已清空，已保存的清单仍保留');
    }
  }catch(error){
    if(error.status===409)await refreshChangedCart(epoch);
    if(epoch!==downloadEpoch)return;
    if(error.status===409)throw Error('待选文件已变化，请重新打开此景核对。');
    throw error;
  }finally{if(epoch===downloadEpoch)cartControls(false);}
}
$('file-dialog').addEventListener('close',()=>{if(!$('file-dialog').open)++fileTicket;});
$('file-dialog').addEventListener('cancel',event=>{if(downloadCatalog?.saving)event.preventDefault();});
function lockFileSelection(flag){
  $('file-options').inert=flag;$('file-selection').inert=flag;
  for(const name of ['file-labels','file-save','file-apply','file-close'])$(name).disabled=flag;
}
async function applySingleSelection(save){
  if(!downloadCatalog||downloadCatalog.saving||downloadCatalog.missing)return;
  if(downloadCart?.unavailable||downloadCatalog.cartRevision!==downloadCart?.revision){
    downloadCatalog.saveFailed=true;
    $('file-status').textContent='待选文件已变化，请重新打开此景核对。';return;
  }
  const ids=[...document.querySelectorAll('#file-options input:checked')].map(v=>v.value);
  if(!ids.length&&(save||![downloadCatalog.product_id,...(downloadCatalog.related_ids||[])].some(key=>downloadCart.groups[key]))){
    $('file-status').textContent='请勾选至少一个文件，或关闭窗口返回检索结果';return;
  }
  if(save&&!confirmLocalReset('保存清单'))return;
  const ticket=fileTicket,catalog=downloadCatalog;
  catalog.saving=true;lockFileSelection(true);$('file-status').textContent=save?'正在合并文件并保存清单…':'正在更新待选文件…';
  try{
    const saved=await updateFileSelection(catalog.id,ids,$('file-labels').checked,save);
    if(ticket===fileTicket){
      $('file-dialog').close();
      if(saved)status(`已保存下载清单 · ${saved.file_count} 个文件 · ${downloadSizeSummary(saved)} · 未开始下载`);
      else if(downloadCart?.file_count)status(`已更新待选文件，共 ${downloadCart.file_count} 个。可继续选影像，或到「下载管理」生成清单。`);
    }
  }catch(error){if(ticket===fileTicket){catalog.saveFailed=true;$('file-status').textContent=error.message;}}
  finally{
    if(downloadCatalog===catalog){
      catalog.saving=false;lockFileSelection(false);$('file-save').disabled=!ids.length;
      if(downloadCart?.unavailable||catalog.cartRevision!==downloadCart?.revision)updateFileSummary();
    }
  }
}
$('file-apply').addEventListener('click',()=>applySingleSelection(false));
$('file-save').addEventListener('click',()=>applySingleSelection(true));
$('download-refresh').addEventListener('click',async()=>{
  if(downloadBusy||!confirmLocalReset('刷新文件选择'))return;
  const epoch=downloadEpoch;cartControls(true);
  try{await loadDownloadPreparation(downloadManifest?.id||$('download-history').value||null);}
  catch(error){if(epoch===downloadEpoch)fail(error);}
  finally{if(epoch===downloadEpoch)cartControls(false);}
});
$('download-check').addEventListener('click',async()=>{
  if(downloadBusy)return;
  const epoch=downloadEpoch;cartControls(true);
  $('download-cart-status').textContent='正在检查远端大小，每次最多 20 个文件…';
  try{
    const cart=await api(`${onlineBase()}/check-cart`,'POST',{});
    if(epoch===downloadEpoch){
      renderDownloadCart(cart);
      window.onlineSizeUpdated?.(null,cart.files);
      if(downloadManifest?.smart_selection)refreshSelectionBudget(downloadManifest);
      status(`本次检查 ${cart.checked_this_time} 个远端文件，尚未验证内容`);
    }
  }catch(error){
    if(epoch===downloadEpoch)$('download-cart-status').textContent=error.message;
    await cartFailure(error,epoch);
  }
  finally{if(epoch===downloadEpoch)cartControls(false);}
});
async function saveDownloadManifest(revision,selection_sha256){
  const epoch=downloadEpoch,task=current.id,session=onlineSession;
  const manifest=await api(`${onlineBase()}/manifests`,'POST',{
    target_directory:$('download-target').value,expected_revision:revision,
    ...(selection_sha256?{selection_sha256}:{})});
  if(epoch!==downloadEpoch||task!==current?.id||session!==onlineSession)return;
  if(!manifest?.id||manifest.task_id!==task||manifest.search_id!==session||manifest.revision!==revision)
    throw Error('返回的清单与当前任务或选择不匹配，请刷新后核对。');
  // 保存已返回完整快照。直接显示该回执，避免再次读取失败后仍下载上一份清单。
  ++downloadTicket;
  const history=$('download-history');
  history.replaceChildren(manifestOption(manifest),...[...history.children].filter(row=>row.value!==manifest.id));
  history.value=manifest.id;
  displayDownloadManifest(manifest);
  if($('workspace').dataset.view==='online-search-panel'&&!$('analysis-dialog').open)
    window.searchWorkspace?.open('download');
  return manifest;
}
$('download-save').addEventListener('click',async()=>{
  if(downloadBusy||!downloadCart?.file_count||!confirmLocalReset('另存清单'))return;
  const epoch=downloadEpoch;cartControls(true);
  try{
    await saveDownloadManifest(downloadCart.revision);
    if(epoch===downloadEpoch){
      $('saved-manifest-summary').scrollIntoView?.({block:'nearest'});
      status('已保存清单，可核对本地文件或确认下载');
    }
  }catch(error){await cartFailure(error,epoch);}
  finally{if(epoch===downloadEpoch)cartControls(false);}
});
async function loadDownloadManifest(id,restoreTarget=false){
  const task=current.id,session=onlineSession,ticket=++downloadTicket;
  downloadManifest=null;manifestReady(null);$('download-json').disabled=true;$('download-csv').disabled=true;
  $('download-document').textContent='';
  const valid=()=>current?.id===task&&onlineSession===session&&ticket===downloadTicket;
  let manifest;
  try{manifest=await api(`${onlineBase(task,session)}/manifest?id=${encodeURIComponent(id)}`);}
  catch(error){if(valid())throw error;return;}
  if(!valid())return;
  if(manifest.id!==id||manifest.task_id!==task||manifest.search_id!==session)
    throw Error('返回的清单与当前任务或检索不匹配，请刷新核对。');
  if(restoreTarget&&!$('download-target').value)$('download-target').value=manifest.target_directory||'';
  displayDownloadManifest(manifest);
}
$('download-target').addEventListener('input',()=>renderManifestStatus());
$('download-history').addEventListener('change',async()=>{
  const selected=$('download-history').value,cart=downloadCart;
  if(downloadManifest&&!confirmLocalReset('切换清单')){
    $('download-history').value=downloadManifest.id;
    return;
  }
  try{
    const pending=loadDownloadManifest(selected),ticket=downloadTicket;
    await pending;
    if(ticket===downloadTicket&&downloadCart===cart&&downloadManifest?.id===selected)selectSeries(downloadManifest);
  }catch(e){fail(e);}
});
for(const kind of ['json','csv'])$('download-'+kind).addEventListener('click',async()=>{
  if(!downloadManifest)return;
  const task=current.id,session=onlineSession,manifest=downloadManifest,id=manifest.id;
  const valid=()=>current?.id===task&&onlineSession===session&&downloadManifest===manifest;
  try{const content=kind==='json'?JSON.stringify(downloadManifest,null,2):await api(`${onlineBase(task,session)}/manifest.csv?id=${encodeURIComponent(id)}`);
    if(!valid())return;
    const url=URL.createObjectURL(new Blob([content],{type:kind==='json'?'application/json':'text/csv;charset=utf-8'})),a=node('a');a.href=url;a.download='download-manifest.'+kind;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);status('已生成下载清单 '+kind.toUpperCase());
  }catch(error){if(valid())fail(error);}
});
