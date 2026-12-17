"use strict";
let localReport=null, localRevision=0, locationRevision=0, editingLocation=null;
const matchLabels={name:'仅同名',name_size:'同名及大小相符',size_mismatch:'大小不符',download_record:'下载记录与当前属性相符'};
const localLink=id=>localReport?.bindings?.[id];
const localApi=manifest=>onlineBase(manifest.task_id,manifest.search_id)+'/local-files';
function localMessage(text,error=false){
  $('location-status').classList.toggle('error',error);
  $('location-status').textContent=text;
}
function resetLocationForm(){
  editingLocation=null;$('location-form').reset();
  $('location-add').textContent='登记位置';$('location-reset').hidden=true;
}
function renderLocations(records){
  $('registered-locations').replaceChildren();
  $('location-count').textContent=`可选 · 已登记 ${records.length} 个目录`;
  for(const record of records){
    const row=node('div',undefined,'history-row');
    row.append(node('span',record.path+(record.recursive?' · 含子目录':'')));
    const edit=node('button','更改位置'),remove=node('button','移除');
    edit.addEventListener('click',()=>{
      editingLocation=record.id;$('location-path').value=record.path;
      $('location-recursive').checked=record.recursive;
      $('location-add').textContent='更新位置';$('location-reset').hidden=false;$('location-path').focus();
    });
    remove.addEventListener('click',()=>{
      if(confirm('移除此位置登记？已有文件、任务输入和已确认的关联会保留。'))changeLocation({remove:record.id});
    });
    row.append(edit,remove);$('registered-locations').append(row);
  }
}
async function loadLocations(){
  const task=current.id,ticket=++locationRevision;
  resetLocationForm();renderLocations([]);
  try{
    const records=await api(`tasks/${task}/locations`);
    if(current?.id===task&&locationRevision===ticket)renderLocations(records);
  }catch(error){if(locationRevision===ticket)localMessage(error.message,true);}
}
async function changeLocation(payload){
  const task=current.id,ticket=++locationRevision;
  $('location-add').disabled=true;
  try{
    const records=await api(`tasks/${task}/locations`,'POST',payload);
    if(current?.id!==task||ticket!==locationRevision)return;
    resetLocationForm();renderLocations(records);
    await showLocalManifest(downloadManifest);
    localMessage('已更新登记目录，未扫描文件。可重新匹配本清单并确认新位置。');
  }catch(error){if(ticket===locationRevision)localMessage(error.message,true);}
  finally{$('location-add').disabled=false;}
}
$('location-form').addEventListener('submit',event=>{
  event.preventDefault();
  changeLocation({path:$('location-path').value.trim(),recursive:$('location-recursive').checked,
    ...(editingLocation?{id:editingLocation}:{})});
});
$('location-reset').addEventListener('click',resetLocationForm);

function renderLocalReport(manifest,report){
  localReport=report;$('location-results').replaceChildren();
  const bound=Object.keys(report.bindings).length;
  const inspected=report.checked_at?
    `上次匹配 ${new Date(report.checked_at).toLocaleString('zh-CN')} · 检查 ${report.inspected} 项 · ${report.matched_files} 个文件有候选`:'尚未检查本地文件';
  const warnings=(report.errors||[]).join('、');
  localMessage(`${inspected} · 已关联 ${bound} / ${manifest.file_count}。${warnings} 无候选不代表其他磁盘上没有文件。`,!!warnings);
  let canSuggest=false;
  for(const file of manifest.files){
    const row=node('tr'),link=localLink(file.id),options=report.candidates[file.id]||[];
    const select=node('select'),unchanged=node('option',options.length?'选择候选位置…':report.checked_at?'未找到候选':'尚未匹配');
    unchanged.value='';select.append(unchanged);select.dataset.file=file.id;
    select.setAttribute('aria-label','关联 '+file.filename);
    const compatible=options.filter(v=>v.basis!=='size_mismatch');
    for(const item of options){
      const option=node('option',`${matchLabels[item.basis]} · ${humanBytes(item.attrs[2])} · ${item.path}`);
      option.value=item.id;option.title=item.path;option.disabled=item.basis==='size_mismatch';
      if(!link&&compatible.length===1&&report.status==='checked'&&['name_size','download_record'].includes(item.basis)){
        select.dataset.suggested=item.id;canSuggest=true;
      }
      select.append(option);
    }
    if(link){
      const remove=node('option','解除当前关联');remove.value='remove';select.append(remove);
    }
    select.disabled=!link&&!options.length;
    const actions=node('td');actions.append(select);
    const preview=node('small');actions.append(preview);
    select.addEventListener('change',()=>{
      preview.textContent=select.value&&select.value!=='remove'?options.find(v=>v.id===select.value)?.path||'':'';
      $('location-bind').disabled=!select.value&&![...document.querySelectorAll('#location-results select')].some(v=>v.value);
    });
    if(compatible.length>1)actions.append(node('small','有多个同名候选，请核对完整路径。'));
    if(options.length&&!compatible.length)actions.append(node('small','体积与清单不符，无法关联。','error'));
    row.append(node('td',file.filename),node('td',link?link.path:'未关联'),actions);
    $('location-results').append(row);
  }
  $('location-match').disabled=false;$('location-auto').disabled=!canSuggest;$('location-bind').disabled=true;
  $('location-import').disabled=!manifest.files.some(file=>canIndex(file)&&localLink(file.id));
}
function lockLocalReport(){
  for(const id of ['location-match','location-auto','location-bind','location-import'])$(id).disabled=true;
}
async function showLocalManifest(manifest){
  const ticket=++localRevision;
  localReport=null;lockLocalReport();$('location-results').replaceChildren();
  localMessage(manifest?'正在读取已保存的关联…':'可先登记位置，保存下载清单后再匹配。');
  if(!manifest)return;
  try{
    const report=await api(localApi(manifest)+'?manifest_id='+encodeURIComponent(manifest.id));
    if(localRevision===ticket)renderLocalReport(manifest,report);
  }catch(error){if(localRevision===ticket)localMessage(error.message,true);}
}
async function updateLocalReport(match){
  const manifest=downloadManifest,report=localReport,ticket=++localRevision;
  if(!manifest||!report)return;
  const choices={};
  for(const select of document.querySelectorAll('#location-results select')){
    if(select.value)choices[select.dataset.file]=select.value==='remove'?null:select.value;
  }
  lockLocalReport();localMessage(match?'正在检查登记的位置和任务引用…':'正在复核所选路径和属性…');
  try{
    const updated=await api(localApi(manifest),match?'POST':'PUT',{manifest_id:manifest.id,
      ...(match?{}:{scan_id:report.id||null,expected_revision:report.revision,choices})});
    if(localRevision===ticket){
      renderLocalReport(manifest,updated);
      status(match?'本次匹配已结束，详情见候选列表':'已保存本地关联，原文件保持不变');
    }
  }catch(error){
    if(localRevision===ticket){
      await showLocalManifest(manifest);
      if(manifest.id===downloadManifest?.id)localMessage(error.message,true);
    }
  }
}
$('location-match').addEventListener('click',()=>updateLocalReport(true));
$('location-bind').addEventListener('click',()=>updateLocalReport(false));
$('location-auto').addEventListener('click',()=>{
  for(const select of document.querySelectorAll('#location-results select[data-suggested]')){
    if(!select.value){select.value=select.dataset.suggested;select.dispatchEvent(new Event('change'));}
  }
  localMessage('已选中唯一且体积相符的候选。请核对路径后点击“确认关联”。');
});
$('location-import').addEventListener('click',async()=>{
  const m=downloadManifest;if(!m)return;
  $('location-import').disabled=true;
  try{
    const result=await api(onlineBase(m.task_id,m.search_id)+'/import-local','POST',{manifest_id:m.id});
    if(current?.id===m.task_id)await refreshImportedCatalog(result);
    if(downloadManifest?.id===m.id)reportIndexResult(result,localMessage);
  }catch(error){if(downloadManifest?.id===m.id)localMessage(error.message,true);}
  finally{if(downloadManifest?.id===m.id)$('location-import').disabled=false;}
});
