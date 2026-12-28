"use strict";
let localReport=null, localRevision=0, locationRevision=0, editingLocation=null;
const matchLabels={name:'仅同名',name_size:'同名及大小相符',size_mismatch:'大小不符',download_record:'下载记录与当前属性相符'};
const localConflictLabels={size_mismatch:'旧关联大小不符',unavailable:'原位置不可用或文件已变化',duplicate:'同一文件重复关联'};
const localLink=id=>{
  const link=localReport?.bindings?.[id],conflict=localReport?.binding_conflicts?.[id];
  return link&&conflict?{...link,conflict}:link;
};
const localApi=manifest=>onlineBase(manifest.task_id,manifest.search_id)+'/local-files';
function localMessage(text,error=false){
  $('location-status').classList.toggle('error',error);
  $('location-status').textContent=text;
}
function locationError(message=''){
  const error=$('location-error');
  error.textContent=message;error.hidden=!message;
  if(message)$('location-path').setAttribute('aria-invalid','true');
  else $('location-path').removeAttribute('aria-invalid');
}
$('location-path').addEventListener('input',()=>locationError());
function resetLocationForm(){
  editingLocation=null;$('location-form').reset();
  locationError();
  $('location-add').textContent='登记位置';$('location-reset').hidden=true;
}
function renderLocations(records){
  $('registered-locations').replaceChildren();
  $('location-count').textContent=records.length?`已登记 ${records.length} 个目录`:'可选';
  for(const record of records){
    const row=node('div',undefined,'history-row');
    const location=node('span',record.path+(/\s$/.test(record.path)?'（目录名末尾有空白）':'')+(record.recursive?' · 含子目录':''));
    location.title=record.path;
    row.append(location);
    const edit=node('button','更改位置'),remove=node('button','移除');
    edit.addEventListener('click',()=>{
      locationError();
      editingLocation=record;$('location-path').value=record.path;
      $('location-recursive').checked=record.recursive;
      $('location-add').textContent='更新位置';$('location-reset').hidden=false;$('location-path').focus();
    });
    remove.addEventListener('click',()=>{
      const pending=localReport&&!$('location-bind').disabled?'尚未确认的选择会清除。':'';
      if(confirm('移除此位置登记？'+pending+'已有文件、任务输入和已确认的关联会保留。'))
        changeLocation({remove:record.id,expected_updated_at:record.updated_at});
    });
    row.append(edit,remove);$('registered-locations').append(row);
  }
}
async function loadLocations(){
  const task=current.id,ticket=++locationRevision;
  resetLocationForm();renderLocations([]);lockLocations(false);
  try{
    const records=await api(`tasks/${task}/locations`);
    if(current?.id===task&&locationRevision===ticket)renderLocations(records);
  }catch(error){if(locationRevision===ticket)localMessage(error.message,true);}
}
function lockLocations(busy){
  $('location-form').inert=$('registered-locations').inert=$('location-add').disabled=busy;
}
async function changeLocation(payload){
  if($('location-add').disabled||(!payload.remove&&!confirmLocalReset('更新登记目录')))return;
  const task=current.id,ticket=++locationRevision,manifest=downloadManifest;
  lockLocations(true);locationError();
  try{
    const records=await api(`tasks/${task}/locations`,'POST',payload);
    if(current?.id!==task||ticket!==locationRevision)return;
    resetLocationForm();renderLocations(records);
    if(manifest===downloadManifest&&await showLocalManifest(manifest)&&ticket===locationRevision)
      localMessage('已更新登记目录，未扫描文件。可重新匹配本清单并确认新位置。');
  }catch(error){
    if(error.status===409&&ticket===locationRevision){
      try{
        const records=await api(`tasks/${task}/locations`);
        if(current?.id===task&&ticket===locationRevision)renderLocations(records);
      }catch{ /* 保留用户输入和原始冲突提示。 */ }
    }
    if(ticket===locationRevision){
      if(payload.remove)localMessage(error.message,true);
      else locationError(error.message);
    }
  }finally{if(ticket===locationRevision)lockLocations(false);}
}
$('location-form').addEventListener('submit',event=>{
  event.preventDefault();
  changeLocation({path:$('location-path').value,recursive:$('location-recursive').checked,
    ...(editingLocation?{id:editingLocation.id,expected_updated_at:editingLocation.updated_at}:{})});
});
$('location-reset').addEventListener('click',resetLocationForm);

// 在窄窗口中先显示能区分候选的目录，选中后仍可逐字检查完整路径。
function localCandidateNames(options){
  if(!options.length)return [];
  const paths=options.map(item=>item.path.split('/'));
  let first=0;
  while(first<paths[0].length-1&&paths.every(path=>path[first]===paths[0][first]))first++;
  return paths.map(path=>{
    if(first===path.length-1)return options.length===1?(path[first-1]||'/'):path[first];
    return path.slice(first,-1).join('/');
  });
}
function showMatchIssues(errors=[]){
  const box=$('location-issues');box.hidden=!errors.length;box.open=false;
  $('location-issues-label').textContent='查看匹配问题（'+errors.length+'）';
  $('location-issues-list').replaceChildren(...errors.map(text=>node('li',text)));
}
function renderLocalReport(manifest,report){
  localReport=report;$('location-results').replaceChildren();
  $('location-results').inert=false;
  const issues=Object.values(report.binding_conflicts||{}),conflicts=issues.length;
  const canImport=manifest.files.some(file=>canIndex(file)&&report.bindings[file.id]&&!report.binding_conflicts?.[file.id]);
  const bound=Object.keys(report.bindings).length-conflicts;
  const errors=report.errors||[];
  showMatchIssues(errors);
  const inspected=report.checked_at?
    `上次匹配 ${new Date(report.checked_at).toLocaleString('zh-CN')} · 检查 ${report.inspected} 项 · ${report.matched_files} 个文件有候选`:'尚未检查本地文件';
  const reasons=[...new Set(issues.map(k=>localConflictLabels[k]))].join('、');
  const warnings=conflicts||errors.length;
  const reminder=report.checked_at&&!report.matched_files?' 可检查其他磁盘，或勾选「包含子目录」后再试。':'';
  const hint=conflicts?`${reasons}（${conflicts} 个）。请另选位置或解除关联。`:errors.length?'部分位置未核实。':'';
  const summary=hint?(`已关联 ${bound} / ${manifest.file_count} · `+hint):
    `${inspected} · 已关联 ${bound} / ${manifest.file_count}。${reminder}`;
  $('location-status').title=inspected;
  localMessage(summary,!!warnings);
  const names=new Set(),repeated=new Set(),shared=[];
  for(const file of manifest.files){
    const name=file.filename.toLowerCase();
    if(names.has(name))repeated.add(name);
    names.add(name);
  }
  function hasDuplicatePick(){
    const used=new Map();
    for(const {select,link,options} of shared){
      const item=select.value?options.find(v=>v.id===select.value):link;
      if(!item)continue;
      const keys=[item.path],attrs=item.attrs;
      if(attrs?.[1]&&Number.isSafeInteger(attrs[0])&&Number.isSafeInteger(attrs[1]))keys.push(attrs[0]+':'+attrs[1]);
      for(const key of keys){
        if(used.has(key)&&(used.get(key)||select.value))return true;
        used.set(key,select.value);
      }
    }
    return false;
  }
  let canSuggest=false;
  for(const file of manifest.files){
    const row=node('tr'),link=localLink(file.id),options=report.candidates[file.id]||[];
    const select=node('select'),unchanged=node('option',options.length?'选择候选位置…':report.checked_at?'未找到候选':'尚未匹配');
    unchanged.value='';select.append(unchanged);select.dataset.file=file.id;
    const sameName=repeated.has(file.filename.toLowerCase());
    const label=sameName&&file.relative_path?file.relative_path:file.filename;
    select.setAttribute('aria-label','关联 '+label);
    if(sameName)shared.push({select,link,options});
    const compatible=options.filter(v=>v.basis!=='size_mismatch');
    const folders=localCandidateNames(options);
    for(const [i,item] of options.entries()){
      const option=node('option',`${folders[i]} · ${matchLabels[item.basis]} · ${humanBytes(item.attrs[2])}`);
      option.value=item.id;option.title=item.path;option.disabled=item.basis==='size_mismatch';
      if(!sameName&&!link&&compatible.length===1&&report.status==='checked'&&['name_size','download_record'].includes(item.basis)){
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
      if(localReport!==report||downloadManifest!==manifest)return;
      preview.textContent=select.value&&select.value!=='remove'?options.find(v=>v.id===select.value)?.path||'':'';
      const pending=!!select.value||[...document.querySelectorAll('#location-results select')].some(v=>v.value);
      const duplicate=hasDuplicatePick();
      $('location-reset-picks').hidden=!pending;
      $('location-bind').disabled=!pending||duplicate;
      $('location-bind').hidden=!pending;
      $('location-import').disabled=pending||!canImport;
      $('location-import').hidden=pending||!canImport;
      if(duplicate)localMessage('同一份本地文件不能关联到两个来源。请更换候选位置或撤回其中一项。',true);
      else if(!pending||sameName)localMessage(summary,!!warnings);
      if(select.value&&select.value!=='remove'&&document.activeElement===select)
        row.scrollIntoView?.({block:'nearest'});
    });
    if(compatible.length>1)actions.append(node('small','有多个同名候选，请核对完整路径。'));
    if(options.length&&!compatible.length)actions.append(node('small','体积与清单不符，无法关联。','error'));
    const path=node('td',link?link.path:'未关联');
    if(link?.conflict)path.append(node('small',localConflictLabels[link.conflict]+'，原关联保留','error'));
    const name=node('td',file.filename);
    if(sameName){
      const source=node('small','来源 · '+(label.slice(0,label.lastIndexOf('/')+1)||file.url||label));
      source.title=label;name.append(source);
    }
    row.append(name,path,actions);
    $('location-results').append(row);
  }
  $('location-match').disabled=false;
  $('location-auto').hidden=$('location-auto').disabled=!canSuggest;
  $('location-bind').hidden=$('location-bind').disabled=true;
  $('location-reset-picks').hidden=true;$('location-reset-picks').disabled=false;
  $('location-import').hidden=$('location-import').disabled=!canImport;
}
function lockLocalReport(){
  $('location-results').inert=true;
  for(const id of ['location-match','location-auto','location-bind','location-import','location-reset-picks'])$(id).disabled=true;
}
async function showLocalManifest(manifest){
  const ticket=++localRevision;
  localReport=null;lockLocalReport();$('location-results').replaceChildren();
  $('location-status').title='';showMatchIssues();
  for(const id of ['location-reset-picks','location-auto','location-bind','location-import'])$(id).hidden=true;
  localMessage(manifest?'正在读取已保存的关联…':'可先登记位置，保存下载清单后再匹配。');
  if(!manifest)return true;
  try{
    const report=await api(localApi(manifest)+'?manifest_id='+encodeURIComponent(manifest.id));
    if(localRevision===ticket){renderLocalReport(manifest,report);return true;}
  }catch(error){if(localRevision===ticket)localMessage(error.message,true);}
}
async function updateLocalReport(match){
  const manifest=downloadManifest,report=localReport;
  if(!manifest||!report||(match&&!confirmLocalReset('重新匹配')))return;
  const ticket=++localRevision;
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
      const issues=Object.keys(updated.binding_conflicts||{}).length;
      if(issues||updated.errors?.length)status('部分位置需要核对，原文件保持不变',true);
      else status(match?'本次匹配已结束，详情见候选列表':'已保存本地关联，原文件保持不变');
      if(match)$('location-results').querySelector('tr')?.scrollIntoView?.({block:'nearest'});
    }
  }catch(error){
    if(localRevision===ticket){
      if(await showLocalManifest(manifest)&&manifest===downloadManifest)localMessage(error.message,true);
    }
  }
}
$('location-match').addEventListener('click',()=>updateLocalReport(true));
$('location-bind').addEventListener('click',()=>updateLocalReport(false));
$('location-reset-picks').addEventListener('click',()=>{
  if(localReport&&downloadManifest)renderLocalReport(downloadManifest,localReport);
});
$('location-auto').addEventListener('click',()=>{
  let first=null,count=0;
  for(const select of document.querySelectorAll('#location-results select[data-suggested]')){
    if(!select.value){
      first??=select;count++;
      select.value=select.dataset.suggested;select.dispatchEvent(new Event('change'));
    }
  }
  localMessage((count?`已预选 ${count} 个唯一匹配。`:'没有其他唯一匹配。')+'请核对下方路径后点「确认关联」。');
  first?.closest('tr')?.scrollIntoView({block:'nearest'});
});
$('location-import').addEventListener('click',async()=>{
  const m=downloadManifest,opened=taskTicket,ticket=localRevision;
  if(!m||m.task_id!==current?.id||m.search_id!==onlineSession||$('location-import').disabled)return;
  const sameTask=()=>current?.id===m.task_id&&opened===taskTicket;
  const active=()=>sameTask()&&m===downloadManifest&&ticket===localRevision;
  const viewing=()=>active()&&$('workspace').dataset.view==='manifest-panel';
  const autoDisabled=$('location-auto').disabled;
  lockLocalReport();
  try{
    const result=await api(onlineBase(m.task_id,m.search_id)+'/import-local','POST',
      {manifest_id:m.id,expected_revision:localReport.revision});
    if(sameTask())await refreshImportedCatalog(result,viewing());
    if(viewing())reportIndexResult(result,localMessage);
  }catch(error){
    if(active()&&(error.status!==409||await showLocalManifest(m))){
      localMessage(error.message,true);
      if(sameTask()&&m===downloadManifest&&$('workspace').dataset.view==='manifest-panel')status(error.message,true);
    }
  }
  finally{
    if(active()){
      $('location-results').inert=false;$('location-match').disabled=$('location-import').disabled=false;
      $('location-reset-picks').disabled=false;
      $('location-auto').disabled=autoDisabled;
    }
  }
});
