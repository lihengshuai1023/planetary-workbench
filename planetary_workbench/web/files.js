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
  if(!confirm(`从当前下载清单移除${scope}（${ids.length} 个文件）？\n保留其他文件、检索勾选、已保存的清单、下载批次和本地文件。`))return;
  const epoch=downloadEpoch;
  cartControls(true);
  try{
    const cart=await api(onlineBase()+'/remove-files','POST',{file_ids:ids,expected_revision:downloadCart.revision});
    if(epoch!==downloadEpoch)return;
    renderDownloadCart(cart);
    status(`已移除${scope}（${ids.length} 个文件），当前清单剩余 ${cart.file_count} 个文件`+(cart.file_count&&downloadManifest?'，请重新保存清单':''));
  }catch(error){if(epoch===downloadEpoch)fail(error);}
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
    remove.title=`从当前清单移除所有影像的 ${category}，共 ${ids.length} 个文件`;
    remove.addEventListener('click',()=>removeCartFiles(ids,category));
    types.append(remove);
  }
}

function clearDownloads(){
  ++downloadEpoch;++downloadTicket;++fileTicket;downloadBusy=false;
  downloadCart=null;downloadCatalog=null;downloadManifest=null;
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
function renderDownloadCart(cart){
  downloadCart=cart;$('download-groups').replaceChildren();
  renderCartTypes(cart.files);
  window.workbenchView?.cartChanged(cart.file_count);
  $('download-group-list').hidden=!cart.file_count;
  $('download-cart-status').textContent=cart.file_count?
    `共 ${cart.file_count} 个文件 · ${downloadSizeSummary(cart)}${cart.unknown_size_count?'，可点击“检查远端大小”':''}`:
    '当前未选文件，可在在线检索中单独或批量选择';
  for(const [product,group] of Object.entries(cart.groups)){
    const remove=node('button',`移除 ${product.split(':').pop()} 的选择`);remove.addEventListener('click',()=>updateFileSelection(group.catalog_id,[],false).catch(fail));$('download-groups').append(remove);
  }
  // 清单上限 1000 个文件，全部列出，确保全选范围与表内文件一致。
  const rows=[];
  for(const file of cart.files){
    const row=node('tr'),name=node('td',file.filename),size=downloadSizeCell(file);
    const choice=node('td'),box=node('input');
    box.type='checkbox';box.value=file.id;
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
async function loadDownloadPreparation(preferred=null){
  if(!onlineSession)return;
  const task=current.id,session=onlineSession,ticket=++downloadTicket;
  const [cart,history]=await Promise.all([api(`${onlineBase(task,session)}/download-cart`),api(`${onlineBase(task,session)}/manifests`)]);
  if(current?.id!==task||onlineSession!==session||ticket!==downloadTicket)return;
  renderDownloadCart(cart);$('download-history').replaceChildren();
  for(const record of history){const option=node('option',`${new Date(record.created_at).toLocaleString('zh-CN')} · ${record.id.slice(0,8)}`);option.value=record.id;$('download-history').append(option);}
  $('download-history').disabled=downloadBusy||!history.length;
  if(history.length){
    const id=history.find(row=>row.id===preferred)?.id||history[0].id;
    $('download-history').value=id;
    await loadDownloadManifest(id,!preferred&&!downloadManifest);
  }else{
    downloadManifest=null;manifestReady(null);$('download-document').textContent='';$('download-json').disabled=true;$('download-csv').disabled=true;
  }
}
function updateFileSummary(){
  const catalog=downloadCatalog;
  if(!catalog||catalog.saving)return;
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
    if(active()){catalog.checking=false;updateFileSummary();}
    return;
  }
  if(current?.id!==task||onlineSession!==session||epoch!==downloadEpoch)return;
  window.onlineSizeUpdated?.(item.id,response.files);
  if(!active())return;
  const sizes=new Map(response.files.map(file=>[file.id,file.bytes]));
  catalog.files.forEach((file,i)=>{
    const size=sizes.get(file.id);
    if(size==null)return;
    file.bytes=size;
    downloadSizeCell(file,$('file-options').children[i].children[2]);
  });
  catalog.checking=false;
  updateFileSummary();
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
    downloadCatalog=catalog;renderDownloadCart(cart);
    catalog.sceneName=item.scene_id||catalog.search_product_id;
    const selected=new Set([catalog.product_id,...(catalog.related_ids||[])].flatMap(key=>cart.groups[key]?.file_ids||[]));
    for(const file of catalog.files){
      const row=node('tr'),box=node('input');box.type='checkbox';box.value=file.id;box.checked=selected.has(file.id);box.setAttribute('aria-label',`准备 ${file.filename}`);
      const choice=node('td');choice.append(box);row.append(choice,node('td',`${file.filename} · ${fileRoles[file.role]}${file.display_only?' · 仅显示用途':''}${file.role!=='label'&&!file.label_id?' · 源页未列出同名独立标签':''}`),downloadSizeCell(file),node('td',file.caption));$('file-options').append(row);
    }
    catalog.checking=catalog.files.some(file=>file.bytes==null);
    $('file-selection').hidden=!catalog.files.length;
    updateFileSummary();
    $('file-apply').disabled=!catalog.files.length;
    if(catalog.files.some(file=>file.bytes!=null))window.onlineSizeUpdated?.(item.id,catalog.files);
    if(catalog.checking)void checkCatalogSizes(item,catalog,ticket,task,session);
  }catch(error){if(ticket===fileTicket&&$('file-dialog').open)$('file-status').textContent=error.message;}
}
async function updateFileSelection(catalogId,ids,includeLabels,save=false){
  if(downloadBusy)throw new Error('正在更新文件清单，请稍候');
  const epoch=downloadEpoch;cartControls(true);
  try{
    const cart=await api(`${onlineBase()}/download-cart`,'PUT',{catalog_id:catalogId,file_ids:ids,include_labels:includeLabels,expected_revision:downloadCart.revision});
    if(epoch===downloadEpoch){
      renderDownloadCart(cart);
      if(save)return await saveDownloadManifest(cart.revision);
      status(cart.file_count?`当前已选 ${cart.file_count} 个文件，请生成清单后再下载`:'文件选择已清空，已保存的清单仍保留');
    }
  }finally{if(epoch===downloadEpoch)cartControls(false);}
}
$('file-dialog').addEventListener('close',()=>++fileTicket);
$('file-dialog').addEventListener('cancel',event=>{if(downloadCatalog?.saving)event.preventDefault();});
async function applySingleSelection(save){
  if(!downloadCatalog||downloadCatalog.saving)return;
  const ids=[...document.querySelectorAll('#file-options input:checked')].map(v=>v.value);
  if(!ids.length&&(save||![downloadCatalog.product_id,...(downloadCatalog.related_ids||[])].some(key=>downloadCart.groups[key]))){
    $('file-status').textContent='请勾选至少一个文件，或关闭窗口返回检索结果';return;
  }
  const ticket=fileTicket,catalog=downloadCatalog;
  function lock(flag){
    catalog.saving=flag;$('file-options').inert=flag;$('file-selection').inert=flag;
    for(const name of ['file-labels','file-save','file-apply','file-close'])$(name).disabled=flag;
  }
  lock(true);$('file-status').textContent=save?'正在合并文件并保存清单…':'正在更新待选文件…';
  try{
    const saved=await updateFileSelection(catalog.id,ids,$('file-labels').checked,save);
    if(ticket===fileTicket){
      $('file-dialog').close();
      if(saved)status(`已保存下载清单 · ${saved.file_count} 个文件 · ${downloadSizeSummary(saved)} · 未开始下载`);
      else if(downloadCart?.file_count)status(`已更新待选文件，共 ${downloadCart.file_count} 个。可继续选影像或点击「查看清单」生成清单。`);
    }
  }catch(error){if(ticket===fileTicket)$('file-status').textContent=error.message;}
  finally{if(downloadCatalog===catalog){lock(false);$('file-save').disabled=!ids.length;}}
}
$('file-apply').addEventListener('click',()=>applySingleSelection(false));
$('file-save').addEventListener('click',()=>applySingleSelection(true));
$('download-refresh').addEventListener('click',async()=>{
  if(downloadBusy)return;
  const epoch=downloadEpoch;cartControls(true);
  try{await loadDownloadPreparation(downloadManifest?.id);}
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
      status(`本次检查 ${cart.checked_this_time} 个远端文件，尚未验证内容`);
    }
  }catch(error){if(epoch===downloadEpoch){$('download-cart-status').textContent=error.message;fail(error);}}
  finally{if(epoch===downloadEpoch)cartControls(false);}
});
async function saveDownloadManifest(revision){
  const epoch=downloadEpoch;
  const manifest=await api(`${onlineBase()}/manifests`,'POST',{target_directory:$('download-target').value.trim(),expected_revision:revision});
  if(epoch!==downloadEpoch)return;
  try{await loadDownloadPreparation(manifest.id);}
  catch(error){throw new Error('清单已保存，请刷新清单列表。'+error.message);}
  return manifest;
}
$('download-save').addEventListener('click',async()=>{
  if(downloadBusy||!downloadCart?.file_count)return;
  const epoch=downloadEpoch;cartControls(true);
  try{
    await saveDownloadManifest(downloadCart.revision);
    if(epoch===downloadEpoch){
      $('saved-manifest-summary').scrollIntoView?.({block:'nearest'});
      status('已保存清单，可核对本地文件或确认下载');
    }
  }catch(error){if(epoch===downloadEpoch)fail(error);}
  finally{if(epoch===downloadEpoch)cartControls(false);}
});
async function loadDownloadManifest(id,restoreTarget=false){
  const task=current.id,session=onlineSession,ticket=++downloadTicket;
  downloadManifest=null;manifestReady(null);$('download-json').disabled=true;$('download-csv').disabled=true;
  $('download-document').textContent='';
  const manifest=await api(`${onlineBase(task,session)}/manifest?id=${encodeURIComponent(id)}`);
  if(current?.id!==task||onlineSession!==session||ticket!==downloadTicket)return;
  if(restoreTarget&&!$('download-target').value)$('download-target').value=manifest.target_directory||'';
  downloadManifest=manifest;manifestReady(manifest);$('download-document').textContent=JSON.stringify(manifest,null,2);$('download-json').disabled=false;$('download-csv').disabled=false;
}
$('download-target').addEventListener('input',()=>renderManifestStatus());
$('download-history').addEventListener('change',()=>loadDownloadManifest($('download-history').value).catch(fail));
for(const kind of ['json','csv'])$('download-'+kind).addEventListener('click',async()=>{
  if(!downloadManifest)return;const task=current.id,session=onlineSession,id=downloadManifest.id;
  try{const content=kind==='json'?JSON.stringify(downloadManifest,null,2):await api(`${onlineBase(task,session)}/manifest.csv?id=${encodeURIComponent(id)}`);
    if(current?.id!==task||onlineSession!==session||downloadManifest?.id!==id)return;
    const url=URL.createObjectURL(new Blob([content],{type:kind==='json'?'application/json':'text/csv;charset=utf-8'})),a=node('a');a.href=url;a.download='download-manifest.'+kind;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);status('已生成下载清单 '+kind.toUpperCase());
  }catch(error){fail(error);}
});
