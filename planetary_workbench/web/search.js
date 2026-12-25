"use strict";
let onlineSession=null,onlinePage=null,onlineOffset=0,onlineTicket=0,onlineBusy=false;
// openTask 先更新 current，再调用 clearOnline，因此单独记录表单归属。
let onlineOwner=null,onlineEpoch=0,previewId=null;
const onlineViews=new Map();
let onlineConditions={};
const relationLabels={intersects:'轮廓相交',touches:'仅边界触及',disjoint:'轮廓不相交',not_checked:'未检查'};
// 查询条件作用于服务端目录。表头及结果栏只作用于已冻结的检索记录，先排序再分页。
const resultColumns={selected:'勾选',product:'影像 ID',observed:'观测时间',resolution:'分辨率',
  incidence:'入射角',emission:'出射角',relation:'轮廓关系',coverage:'几何覆盖率',size:'估算大小',
  effective:'研究区有效覆盖率',scene_rate:'整景有效成像率'};
const resultThresholds=[
  ['min_coverage','online-coverage','最低几何覆盖率'],
  ['min_effective','online-effective','最低研究区有效覆盖率'],
  ['min_scene_rate','online-scene-rate','最低整景有效成像率']
];
const resultHeaders=[...document.querySelectorAll('#online-table [data-sort]')];
const legacyOrder={coverage_desc:'coverage',resolution_asc:'resolution',observed_desc:'newest'};
const sortValue=(key,direction)=>legacyOrder[key+'_'+direction]||key+'_'+direction;
for(const [key,label] of Object.entries(resultColumns)){
  for(const direction of ['asc','desc']){
    const option=node('option',label+(direction==='asc'?' ↑':' ↓'));
    option.value=sortValue(key,direction);
    option.dataset.column=key;
    $('online-order').append(option);
  }
}
function sortState(key){
  const order=$('online-order').value;
  return ['asc','desc'].find(direction=>order===sortValue(key,direction));
}
function nextDirection(key){
  const current=sortState(key);
  if(current)return current==='asc'?'desc':'asc';
  return ['coverage','effective','scene_rate','selected','observed','relation'].includes(key)?'desc':'asc';
}
function sortControls(){
  const unavailable=key=>key==='coverage'&&!onlinePage?.spatial_review?.study_area_m2;
  for(const option of $('online-order').children)option.disabled=unavailable(option.dataset.column);
  for(const button of resultHeaders){
    const key=button.dataset.sort;
    button.disabled=onlineBusy||!onlineSession||unavailable(key);
    button.parentElement.removeAttribute('aria-sort');
    delete button.dataset.direction;
    button.title='按'+(key==='size'?'每景最小估算大小':resultColumns[key])+(nextDirection(key)==='asc'?'升序':'降序')+'排列';
  }
  for(const button of resultHeaders){
    const direction=sortState(button.dataset.sort);
    if(!direction)continue;
    button.dataset.direction=direction;
    button.parentElement.setAttribute('aria-sort',direction==='asc'?'ascending':'descending');
  }
}
for(const button of resultHeaders){
  button.addEventListener('click',()=>{
    if(!onlineIdle()||!onlineSession)return;
    const key=button.dataset.sort;
    $('online-order').value=sortValue(key,nextDirection(key));
    refreshResultFilters();
  });
}
function refreshResultFilters(){
  if(!onlineIdle()||!onlineSession)return;
  updateFilterReset();
  loadOnlinePage(false,0,true).catch(error=>onlineMessage(error.message));
}
function clearResultFilters(){
  onlineConditions={};
  $('online-filter').value='';
  for(const [,id] of resultThresholds)$(id).value='';
  $('online-effective-status').value='all';
  $('online-relation').value='all';
}
function updateFilterReset(){
  const advanced=Object.keys(onlineConditions).length;
  $('online-conditions').textContent=advanced?'按条件选择 · '+advanced:'按条件选择';
  if(advanced)$('online-conditions').dataset.active='1';else delete $('online-conditions').dataset.active;
  const threshold=resultThresholds.some(([,id])=>$(id).value!==''||$(id).validity?.badInput);
  $('online-filter-reset').disabled=onlineBusy||!onlineSession||
    (!advanced&&!$('online-filter').value&&!threshold&&$('online-relation').value==='all'&&
     ($('online-effective-status').value||'all')==='all');
}
function resetResultFilters(){
  if(onlineBusy||!onlineSession)return;
  clearResultFilters();
  $('online-filter').focus();
  refreshResultFilters();
}
function onlineMessage(message){$('online-status').textContent=message;status(message);}
function onlineIdle(){if(!onlineBusy)return true;onlineMessage('正在检索或保存选择，请稍候');return false;}
function footprintLabel(item){
  return ({recovered:'足迹已补齐',estimated:'估算足迹',pending:'足迹待核验'})[item.footprint_audit?.status]||'';
}
function footprintDetail(item){
  const a=item.footprint_audit;
  return [footprintLabel(item),a?.source,a?.reason].filter(Boolean).join(' · ');
}
function footprintBounds(item){
  const audit=item.footprint_audit,b=audit?.bounds;
  return audit?.status==='pending'&&b&&[b.west,b.east,b.south,b.north].every(Number.isFinite)?b:null;
}
function footprintEvidence(item,root){
  if(!footprintLabel(item))return;
  root.append(node('p',footprintDetail(item),'sq-hint'));
  const b=footprintBounds(item);
  if(b){
    root.append(node('p','仅有外接范围，可定位，不绘制足迹，不计入覆盖。','sq-hint'),
      node('p',`经度（西界至东界） ${b.west}° 至 ${b.east}°${b.west>b.east?'（跨 ±180°）':''}\n纬度（南界至北界） ${b.south}° 至 ${b.north}°`,'sq-footprint-bounds'));
  }
}
function showFootprintAudit(page){
  const audit=page?.footprint_audit,canVerify=!!page?.total_loaded;
  const pending=audit?.remaining??page?.window_unknown??0,estimated=audit?.estimated||0;
  $('online-audit').hidden=!canVerify&&!audit;
  $('online-verify').hidden=$('online-history-verify').hidden=!canVerify;
  $('online-verify').disabled=$('online-history-verify').disabled=onlineBusy||!canVerify;
  const source=page?.criteria.source==='lroc_nac'?'SER 元数据':'SER 元数据或 ShadowCam 官方 XML';
  const note=canVerify?`核验原检索全部 ${page.total_loaded} 景，必要时按编号查 ${source}。不下载影像，结果另存，保留原记录和清单。`:'';
  $('online-verify-note').textContent=$('online-history-verify').title=$('online-verify').title=note;
  const info=[];
  if(audit){
    const categories=[['calibration','校准观测'],['earth','地球'],['star','恒星']]
      .filter(([key])=>audit[key]).map(([key,name])=>name+' '+audit[key]);
    info.push(`${audit.original_search_id?'核验完成':'自动核验'} ${audit.checked} 景`);
    info.push(`累计排除非月面 ${audit.excluded} 景`+(categories.length?'（'+categories.join('、')+'）':''));
    if(audit.reused)info.push('复用已核验足迹 '+audit.reused+' 景');
    if(audit.outside)info.push('累计排除范围外 '+audit.outside+' 景');
    info.push('补齐 '+audit.recovered+' 景');
    if(audit.bounds_only)info.push('仅有外接框 '+audit.bounds_only+' 景');
    if(audit.errors)info.push('核验出错 '+audit.errors+' 景，可重试');
    if(pending)info.push('可导入带足迹标签的同景月球影像后重试');
    if(audit.deselected)info.push('原勾选中有 '+audit.deselected+' 景未沿用');
    if(estimated)info.push('估算轮廓和几何覆盖率仅供初筛');
  }
  const summary=info.join(' · ');
  if($('online-audit-info').textContent!==summary)$('online-audit-info').textContent=summary;
  for(const [id,count,label] of [['pending',pending,'待核验'],['estimated',estimated,'估算足迹']]){
    const button=$('online-'+id);
    button.hidden=!count;
    button.disabled=onlineBusy;
    button.textContent=label+' '+count+(audit?' 景':' 条');
  }
}
for(const name of ['pending','estimated']){
  $('online-'+name).addEventListener('click',()=>{
    if(!onlineIdle()||!onlineSession)return;
    clearResultFilters();
    $('online-relation').value='footprint_'+name;
    window.searchWorkspace?.open('filter');
    refreshResultFilters();
  });
}
function searchIntegrity(page){
  const warning=page?.needs_repair||page?.truncated;
  const compared=page?.completed_from&&Number.isInteger(page.added_count);
  const box=$('online-integrity'),repair=$('online-complete'),added=$('online-additions');
  $('manifest-integrity').hidden=!warning;
  if(warning)$('manifest-warning').textContent=page.needs_repair?
    '旧版范围检索可能漏景。可按原范围补查，保留这份清单。':'检索尚未完成，清单仅包含已选文件。';
  box.hidden=!warning&&!compared;
  box.classList.toggle('incomplete',!!warning);
  repair.hidden=onlineBusy||!warning;
  added.hidden=onlineBusy||!page?.added_count;
  if(box.hidden)return;
  repair.textContent=page.needs_repair?'按原范围补查':'补全本次检索';
  added.textContent='仅勾选新增 '+(page.added_count||0)+' 景';
  const messages=[];
  if(page.needs_repair){
    messages.push('旧版范围查询可能漏景。按原日期和范围重新核对目录，结果另存，原勾选和清单保留。');
    if(!page.criteria.start_date&&!page.criteria.end_date)messages.push('原检索不限日期，分批核对元数据可能用时较长。');
  }
  else if(page.truncated)messages.push('部分目录尚未获取，可按原条件重试。');
  if(compared){
    messages.push('原有 '+page.previous_count+' 景，本次新增 '+page.added_count+' 景。原清单保留在历史检索中。');
    if(page.missing_count)messages.push('有 '+page.missing_count+' 景未重新检出，其中已勾选 '+page.missing_selected+' 景，可回原记录查看。');
  }
  $('online-integrity-title').textContent=page.needs_repair?'建议补查旧版检索':page.truncated?'检索尚未完成':'补查完成 · 共 '+page.total_loaded+' 景';
  $('online-integrity-info').textContent=messages.join('');
}
function onlineControls(){
  const items=onlinePage?.items||[];
  window.effectiveUI?.controls();
  $('online-scene-rate').disabled=$('online-effective').disabled=$('online-effective-status').disabled=onlineBusy||!onlineSession;
  searchIntegrity(onlinePage);
  showFootprintAudit(onlinePage);
  $('batch-open').disabled=onlineBusy||downloadBusy||!downloadCart||!onlinePage?.selected_count;
  $('batch-open').textContent='保存至下载清单';
  $('online-select-page').disabled=onlineBusy||!items.some(item=>!item.selected);
  $('online-select-all').disabled=$('online-conditions').disabled=onlineBusy||!onlinePage?.total_loaded;
  $('online-select-all').textContent=onlinePage?.matched<onlinePage?.total_loaded?'全选匹配':'跨页全选';
  $('online-clear-all').disabled=onlineBusy||!onlinePage?.selected_count;
  $('online-clear-page').disabled=onlineBusy||!items.some(item=>item.selected);
  $('online-export').disabled=onlineBusy||!onlinePage?.selected_count;
  document.querySelectorAll('#online-results input, #online-results button').forEach(el=>el.disabled=onlineBusy||!!el.dataset.checking);
  $('online-submit').disabled=onlineBusy;$('search-current-region').disabled=onlineBusy;
  $('online-filter-apply').disabled=onlineBusy;$('online-history').disabled=onlineBusy||!onlineSession;
  $('online-relation').disabled=onlineBusy||!onlineSession;$('online-review').disabled=onlineBusy||!onlineSession;
  $('online-order').disabled=onlineBusy||!onlineSession;
  $('online-coverage').disabled=onlineBusy||!onlinePage?.spatial_review?.study_area_m2;
  updateFilterReset();
  const loaded=!!onlinePage?.total_loaded;
  $('online-empty-note').textContent=loaded?'没有符合筛选条件的影像':
    onlinePage?'没有匹配的影像，可放宽日期或分辨率范围':'请先检索影像或打开历史检索';
  $('online-empty-action').textContent=loaded?'清除筛选':onlinePage?'调整检索条件':'填写检索条件';
  $('online-empty-action').disabled=onlineBusy;
  sortControls();
  window.searchWorkspace?.controls();
  $('online-prev').disabled=onlineBusy||onlineOffset===0;$('online-next').disabled=onlineBusy||!onlinePage?.has_more;
}

function onlineBase(task=current?.id,search=onlineSession){return `tasks/${task}/searches${search?'/'+search:''}`;}
const searchBoxKeys=['west','east','south','north'];
function updateSearchScope(){
  const mode=$('online-region').value,rim=$('online-rim');
  $('online-rim-field').hidden=rim.disabled=mode!=='study';
  $('online-box').hidden=mode!=='custom';
  for(const key of searchBoxKeys)$('online-'+key).disabled=mode!=='custom';
  $('online-scope-hint').textContent=mode==='free'?'请填写影像 ID、关键词、日期或分辨率中的至少一项。仅需扩大范围时，选“研究区及外围”。':
    mode==='custom'?'只改变检索范围。西界大于东界时跨 ±180°。有研究区时仍按原区计算覆盖率。':
    !rim.validity.valid?'外扩距离请输入 0–100000 米之间的有效数值。':
    Number(rim.value)>0?'研究区外接矩形向外扩展 '+Number(rim.value)/1000+' 公里。触及极点时检索全部经度，覆盖率仍按原研究区计算。':
    '默认按研究区外接矩形检索。需要周边影像时，填写外扩距离，不会改变研究区。';
}
function updateDirectoryHint(){
  const mode=$('online-directory').value;
  $('online-directory-hint').textContent=mode==='offline'?'仅查询本机已有目录，关键词按产品 ID 匹配。缺少时间段时会提示，不联网。':
    mode==='online'?'直接查询 SER，不更新共享目录。':
    '优先使用已同步目录。极区首次按日期建索引，关键词或未缓存的分辨率筛选直接联网。新发布影像请在目录中更新。';
}
$('online-directory').addEventListener('change',updateDirectoryHint);
$('online-directory-open').addEventListener('click',()=>window.dataCenter.openDirectory());
function readOnlineCriteria(){
  const mode=$('online-region').value;
  return {source:$('online-source').value,text:$('online-text').value,directory_mode:$('online-directory').value||'auto',
    use_region:mode==='study'||(mode==='custom'&&$('has-region').checked),
    start_date:$('online-start').value,end_date:$('online-end').value,
    max_resolution:$('online-resolution').value,
    ...(mode==='study'&&$('online-rim').value?{rim_m:Number($('online-rim').value)}:{}),
    ...(mode==='custom'?{query_bounds:Object.fromEntries(searchBoxKeys.map(key=>{
      const value=$('online-'+key).value;
      return [key,value===''?null:Number(value)];
    }))}:{})};
}
function updateDateHints(){
  for(const field of [$('online-start'),$('online-end')])field.dataset.empty=String(!field.value);
}
for(const field of [$('online-start'),$('online-end')])field.addEventListener('input',updateDateHints);
function fillOnlineCriteria(c={}){
  $('online-directory').value=c.directory_mode||'auto';
  updateDirectoryHint();
  $('online-rim').value=c.rim_m??'';
  $('online-source').value=c.source||'shadowcam';$('online-text').value=c.text||'';
  $('online-region').value=c.query_bounds?'custom':(c.use_region??(current.region!==null))?'study':'free';
  for(const key of searchBoxKeys)$('online-'+key).value=c.query_bounds?.[key]??'';
  updateSearchScope();
  $('online-region').dataset.automatic=String(c.use_region===undefined);
  $('online-start').value=c.start_date||'';$('online-end').value=c.end_date||'';$('online-resolution').value=c.max_resolution??'';
  updateDateHints();
}
$('online-region').addEventListener('change',()=>{
  $('online-region').dataset.automatic='false';
  updateSearchScope();
  if($('online-region').value==='custom'&&$('has-region').checked&&searchBoxKeys.every(key=>$('online-'+key).value==='')){
    let bounds;
    try{bounds=currentSearchRegion()?.bounds;}
    catch(error){onlineMessage(error.message);return;}
    for(const key of searchBoxKeys)$('online-'+key).value=bounds?.[key]??'';
  }
});
$('online-rim').addEventListener('input',updateSearchScope);
function updateOnlineRevision(revision){
  if(!onlinePage)return;
  onlinePage.current_revision=revision;
  $('online-summary').title='检索时的任务版本 '+onlinePage.revision;
  $('online-summary').classList.toggle('historical',onlinePage.revision!==revision);
}
function resetOnlineResults(){
  window.searchWorkspace?.reset();
  ++onlineTicket;onlineSession=null;onlinePage=null;onlineOffset=0;
  $('online-stop').hidden=true;
  $('online-status').classList.remove('incomplete');
  previewId=null;window.workbenchView?.previewFootprint(null);
  clearDownloads();
  $('online-results').replaceChildren();editor?.setSearch([]);
  clearResultFilters();$('online-order').value='source';
  $('online-method').textContent='使用检索时的区域快照复核，极区与跨缝区域可估算覆盖率。';
  $('online-summary').textContent='尚无检索结果';$('online-summary').classList.remove('historical');$('online-summary').title='';
  $('online-status').textContent='正在读取本地检索记录…';
  onlineControls();
}
function clearOnline(){
  if(onlineOwner){
    const thresholds=Object.fromEntries(resultThresholds.map(([key,id])=>[key,$(id).validity?.valid===false?'':$(id).value]));
    onlineViews.set(onlineOwner,{session:onlineSession,draft:readOnlineCriteria(),
      filter:$('online-filter').value,relation:$('online-relation').value,order:$('online-order').value,
      thresholds,analysis:$('online-effective-status').value,conditions:onlineConditions,offset:onlineOffset,
      target:$('download-target').value,manifest:$('download-history').value});
  }
  ++onlineEpoch;onlineOwner=current?.id;onlineBusy=false;
  window.selectionUI?.queueStatus();
  $('online-history').replaceChildren();resetOnlineResults();
  fillOnlineCriteria(onlineViews.get(onlineOwner)?.draft);
}
async function loadOnlineHistory(preferred=null){
  const task=current.id,epoch=onlineEpoch,ticket=++onlineTicket,view=preferred?null:onlineViews.get(task);
  onlineBusy=true;onlineControls();
  try{
    const rows=await api(onlineBase(task,null));
    if(current?.id!==task||ticket!==onlineTicket)return;
    if(preferred)resetOnlineResults();
    $('online-history').replaceChildren();
    for(const row of rows){
      const source={shadowcam:'ShadowCam',lroc_nac:'NAC',combined:'双源'}[row.source];
      const note=row.needs_repair?'建议补查':row.truncated?'未完成':row.added_count!=null?'补查新增 '+row.added_count+' 景':'';
      const audit=row.footprint_audit,pending=audit?.remaining??row.window_unknown;
      const labels=[source,note,audit?.original_search_id&&'足迹核验版',pending&&'足迹待核验 '+pending,
        audit?.estimated&&'估算 '+audit.estimated,new Date(row.created_at).toLocaleString('zh-CN'),'版本 '+row.revision];
      const option=node('option',labels.filter(Boolean).join(' · '));
      option.value=row.id;$('online-history').append(option);
    }
    const desired=preferred||view?.session;
    onlineSession=rows.some(v=>v.id===desired)?desired:rows[0]?.id||null;
    if(!onlineSession){
      $('online-history').append(node('option','尚无记录'));
      $('online-status').textContent='尚无记录，请填写条件后检索';
      return;
    }
    $('online-history').value=onlineSession;
    const restore=view?.session===onlineSession;
    if(restore){
      onlineConditions=view.conditions||{};
      $('online-filter').value=view.filter;$('online-relation').value=view.relation;
      $('online-order').value=view.order;
      for(const [key,id] of resultThresholds)$(id).value=view.thresholds[key]??'';
      $('online-effective-status').value=view.analysis||'all';
      $('download-target').value=view.target;
    }
    // 检索请求期间用户仍可编辑下一次查询的条件。
    await Promise.all([loadOnlinePage(!restore&&!preferred,restore?view.offset:0),loadDownloadPreparation(restore?view.manifest:null)]);
  }finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
}
function previewOnlineFootprint(item,row){
  const bounds=footprintBounds(item);
  if((!item.footprint&&!bounds)||onlineBusy)return;
  try{
    window.workbenchView?.revealMap?.();
    window.searchWorkspace?.rememberMap();
    if(bounds)editor?.fitSearchBounds(bounds);
    else editor?.fitSearch(item.footprint);
    window.workbenchView?.previewFootprint(item);
  }catch(error){fail(error);return;}
  previewId=item.id;
  window.searchWorkspace?.preview(item);
  for(const result of $('online-results').children)result.classList.toggle('is-preview',result===row);
  status(bounds?'仅定位外接范围，未绘制足迹或计入覆盖。':(footprintLabel(item)||'已查看源足迹')+'，未改变勾选和研究区');
}
// 搜索按景，下载按文件。同一景的不同主影像是可选项，列表只显示单文件范围。
const sizeButtons=new WeakMap();
function isMeasuredImage(file){
  return ['raw','calibrated'].includes(file.role)&&/\.(img|cub)$/i.test(file.filename)&&
    Number.isSafeInteger(file.bytes)&&file.bytes>0;
}
function renderOnlineSize(item){
  const button=sizeButtons.get(item);
  if(!button||button.dataset.checking)return;
  const values={...item.size_estimates},measured=new Set(),details=[];
  for(const file of item.size_files||[]){
    if(!isMeasuredImage(file))continue;
    measured.add(file.role);
    values[file.role]=file.bytes;
    details.push(file.filename+' · '+file.bytes.toLocaleString('zh-CN')+' 字节');
  }
  const sizes=Object.values(values);
  const approximate=Object.keys(values).some(role=>!measured.has(role));
  if(!sizes.length)button.textContent='查询大小';
  else{
    const low=humanBytes(Math.min(...sizes)),high=humanBytes(Math.max(...sizes));
    const range=low.split(' ')[1]===high.split(' ')[1]?low.split(' ')[0]+'–'+high:low+'–'+high;
    button.textContent=(approximate?'约 ':'')+(low===high?low:range);
  }
  button.title=['单个主影像文件，不含配套标签和浏览图。',...details,
    approximate?'约值按像元估算，点击查询归档大小。':'点击查询归档大小。'].join('\n');
  button.setAttribute('aria-label',(item.scene_id||item.product_id)+' '+button.textContent+'，查询文件大小');
}
window.onlineSizeUpdated=(id,files)=>{
  const images=files.filter(isMeasuredImage);
  for(const item of onlinePage?.items||[]){
    const matches=id?(item.id===id?images:[]):images.filter(f=>f.origins?.some(origin=>
      origin.product_id===item.id||item.product_ids?.includes(origin.product_id.split(':').pop())));
    if(!matches.length)continue;
    const known=new Map((item.size_files||[]).map(f=>[f.role,f]));
    for(const file of matches)known.set(file.role,file);
    item.size_files=[...known.values()];
    renderOnlineSize(item);
  }
};
function onlineSizeCell(item){
  const cell=node('td'),button=node('button');
  button.dataset.action='size';
  sizeButtons.set(item,button);
  renderOnlineSize(item);
  button.addEventListener('click',async()=>{
    if(onlineBusy||button.dataset.checking)return;
    const task=current.id,session=onlineSession,epoch=onlineEpoch;
    const active=()=>current?.id===task&&epoch===onlineEpoch&&onlineSession===session;
    button.dataset.checking='yes';button.disabled=true;button.textContent='查询中…';
    try{
      const result=await api(onlineBase(task,session)+'/file-sizes','POST',{product_id:item.id});
      if(!active())return;
      window.onlineSizeUpdated(item.id,result.files);
      if(result.source_busy)status('归档服务繁忙，可稍后再次查询大小');
      else if(!result.files.some(isMeasuredImage))status('归档暂未返回文件大小，可稍后重试');
      else if(result.unknown_size_count)status('部分文件大小未知，保留可用估算值');
      else status('已查询主影像大小，鼠标悬停可查看字节数');
    }catch(error){
      if(active())status('文件大小查询失败，可稍后重试 · '+error.message);
    }finally{
      delete button.dataset.checking;button.disabled=onlineBusy;
      renderOnlineSize(item);
    }
  });
  cell.append(button);
  return cell;
}
async function loadOnlinePage(restoreCriteria=false,requestedOffset=onlineOffset,resetScroll=false){
  if(!onlineSession)return;
  const task=current.id,session=onlineSession,ticket=++onlineTicket;
  let filters;
  try{filters=onlineMatchFilters(onlineMatchValues());}
  catch(error){onlineMessage(error.message);return;}
  let page;
  try{
    const params={offset:requestedOffset,q:filters.q,relation:filters.relation,order:$('online-order').value,
      min_coverage:filters.min_coverage??''};
    for(const [key] of resultThresholds)if(filters[key]!=null)params[key]=filters[key];
    if(filters.effective_status!=='all')params.effective_status=filters.effective_status;
    if(Object.keys(filters.conditions).length)params.conditions=JSON.stringify(filters.conditions);
    const query=Object.entries(params).map(([key,value])=>key+'='+encodeURIComponent(value)).join('&');
    page=await api(onlineBase(task,session)+'?'+query);
  }catch(error){if(ticket===onlineTicket)throw error;return;}
  if(current?.id!==task||session!==onlineSession||ticket!==onlineTicket)return;
  if(requestedOffset&&requestedOffset>=page.matched)return loadOnlinePage(restoreCriteria,0);
  if(previewId&&!page.items.some(item=>item.id===previewId)){
    previewId=null;window.workbenchView?.previewFootprint(null);
  }
  const table=$('online-results'),wrapper=table.closest('.table-wrap');
  const scrollTop=!resetScroll&&onlineOffset===page.offset?wrapper?.scrollTop:0;
  onlinePage=page;onlineOffset=page.offset;table.replaceChildren();
  if(!page.footprint_summary)editor?.setSearch(page.footprints,page.footprint_centers);
  window.workbenchView?.searchLoaded?.();
  const c=page.criteria;
  if(restoreCriteria)fillOnlineCriteria(c);
  const scope=c.query_bounds?`自定义经度 ${c.bounds.west}° 至 ${c.bounds.east}°，纬度 ${c.bounds.south}° 至 ${c.bounds.north}°`:c.use_region?(page.region_source==='request_snapshot'?'本次区域快照':'任务保存区域'):'不限区域';
  const conditions=[c.source==='combined'?'NAC ＋ ShadowCam':c.source==='shadowcam'?'ShadowCam':'LROC NAC',scope,c.rim_m&&('外扩 '+c.rim_m+' m'),c.text,
    (c.start_date||c.end_date)&&`${c.start_date||'不限'} 至 ${c.end_date||'不限'}`,
    c.max_resolution&&`≤ ${c.max_resolution} m/px`];
  $('online-status').textContent=conditions.filter(Boolean).join(' · ');
  updateOnlineRevision(Math.max(current.revision||0,page.current_revision));
  for(const item of page.items){
    const row=node('tr'),check=node('input');check.type='checkbox';check.checked=item.selected;
    row.classList.toggle('is-selected',item.selected);row.classList.toggle('is-preview',previewId===item.id);
    const imageId=item.scene_id||item.product_id;
    const bounds=footprintBounds(item),locatable=!!(bounds||item.footprint);
    const auditLabel=footprintLabel(item),estimate=item.footprint_audit?.status==='estimated';
    const location=bounds?'外接范围':estimate?'估算足迹':'足迹';
    check.setAttribute('aria-label',`选择 ${imageId}`);
    check.title='上下键移动，空格勾选'+(locatable?'，回车查看'+location:'');
    check.addEventListener('keydown',event=>{
      if(onlineBusy||event.isComposing||event.altKey||event.ctrlKey||event.metaKey||event.shiftKey)return;
      if(event.key==='Enter'&&locatable){
        event.preventDefault();
        previewOnlineFootprint(item,row);
      }else if(event.key==='ArrowUp'||event.key==='ArrowDown'){
        const next=event.key==='ArrowUp'?row.previousElementSibling:row.nextElementSibling;
        if(next){
          event.preventDefault();
          next.querySelector('input').focus({preventScroll:true});
          next.scrollIntoView({block:'nearest',inline:'nearest'});
        }
      }
    });
    check.addEventListener('change',async()=>{
      const focused=document.activeElement===check,epoch=onlineEpoch;
      try{
        await selectOnline([item.id],check.checked);
        if(focused&&epoch===onlineEpoch&&document.activeElement===document.body){
          const index=onlinePage.items.findIndex(result=>result.id===item.id);
          table.children[index]?.querySelector('input').focus({preventScroll:true});
        }
      }catch(error){if(epoch===onlineEpoch){check.checked=item.selected;fail(error);}}
    });
    const choice=node('td');choice.append(check);
    const product=node('td');product.title=`${item.mission} / ${item.instrument}`;
    if(locatable){
      const locate=node('button',imageId);
      locate.dataset.action='locate';
      locate.title='在地图上查看 '+imageId+' 的'+location;
      locate.addEventListener('click',()=>previewOnlineFootprint(item,row));
      product.append(locate);
    }else if(!item.source_url)product.append(node('strong',imageId));
    if(item.source_url){
      const link=node('a',locatable?'':imageId);link.href=item.source_url;link.target='_blank';link.rel='noopener noreferrer';
      link.title='打开 '+imageId+' 的官方产品页';link.setAttribute('aria-label',link.title);
      if(locatable)link.classList.add('source-link');
      product.append(link);
    }
    if(c.source==='combined')product.append(node('small',item.instrument));
    if(auditLabel){
      const badge=node('small',auditLabel,'sq-audit-label');
      badge.dataset.state=item.footprint_audit.status;
      badge.title=footprintDetail(item);
      product.append(badge);
      if(item.footprint_audit.status==='pending'&&item.footprint_audit.reason){
        const reason=node('small',item.footprint_audit.reason,'sq-audit-reason');
        reason.title=badge.title;
        product.append(reason);
      }
    }else if(!item.footprint){
      const reason={not_provided:'来源未提供足迹',optional_dependency_missing:'需安装 Shapely 才能显示足迹',
        seam_or_pole_unsupported:'跨缝足迹未通过校验',unsupported:'足迹格式或边界无效'};
      product.append(node('small',reason[item.footprint_status]||'暂无可用足迹'));
    }
    const detail=node('button','元数据');detail.dataset.action='metadata';detail.addEventListener('click',async()=>{
      const epoch=onlineEpoch;
      try{const data=await api(`${onlineBase()}/detail?id=${encodeURIComponent(item.id)}`);if(epoch!==onlineEpoch)return;
        $('product-summary').replaceChildren(node('strong',imageId),
          node('p',`${item.mission} / ${item.instrument} · ${item.observed_at||'观测时间未知'}`),
          node('p','在线检索元数据，科学质量未评估。可在已保存的清单中核对本地文件。'));
        footprintEvidence(item,$('product-summary'));
        $('product-detail').textContent=JSON.stringify(data,null,2);$('product-dialog').showModal();
      }catch(error){if(epoch===onlineEpoch)fail(error);}
    });
    const action=node('td');action.append(detail);
    const files=node('button','选择下载产品');files.dataset.action='files';
    files.addEventListener('click',()=>openFileCatalog(item));action.append(files);
    if(locatable){
      const locate=node('button',bounds?'定位范围':'查看足迹');locate.dataset.action='preview';
      locate.addEventListener('click',()=>previewOnlineFootprint(item,row));action.append(locate);
      row.classList.add('has-footprint');
      row.addEventListener('click',event=>{
        if(!event.target.closest('button, a, input')&&event.target!==choice)previewOnlineFootprint(item,row);
      });
    }
    if(window.workbenchView?.icon){
      for(const button of action.children){
        const name=button.dataset.action;
        const label=button.textContent;
        button.title=label+" · "+imageId;
        button.setAttribute("aria-label",button.title);
        button.replaceChildren(window.workbenchView.icon({metadata:"list",files:"download",preview:"locate"}[name]),node("span",label));
      }
    }
    const relation=node('td',relationLabels[item.region_relation?.status||'not_checked']);
    const percent=item.region_relation?.coverage_percent;
    if(Number.isFinite(percent)){
      const display=percent>0&&percent<0.01?'< 0.01':percent>99.99&&percent<100?'> 99.99':percent.toFixed(2);
      relation.append(node('strong',(estimate?'估算 ':'')+display+'%','coverage-value'));
    }
    relation.title=[footprintDetail(item),item.region_relation?.detail||page.spatial_review?.notice||'未检查'].filter(Boolean).join(' · ');
    const observed=node('td',String(item.observed_at||'—').replace('T',' ').replace(/(?:\.\d+)?(?:Z|\+00(?::?00)?)$/,''));
    observed.title=item.observed_at||'未知';
    const angle=value=>Number.isFinite(value)?value+'°':'—';
    const angles=node('td',`入 ${angle(item.incidence_deg)} / 出 ${angle(item.emission_deg)}`);
    const resolution=node('td',item.resolution_m==null?'—':Number(item.resolution_m.toPrecision(5))+' m/px');
    if(item.resolution_m!=null)resolution.title=item.resolution_m+' m/px';
    const valid=node('td'),sceneRate=node('td');
    window.effectiveUI?.cell(item,valid);
    window.effectiveUI?.sceneCell(item,sceneRate);
    row.append(choice,product,observed,resolution,angles,relation,onlineSizeCell(item),valid,sceneRate,action);
    table.append(row);
  }
  if(wrapper)wrapper.scrollTop=scrollTop;
  const quantity=page.matched===page.total_loaded?`共 ${page.total_loaded} 景`:`筛选 ${page.matched} / ${page.total_loaded} 景`;
  $('online-summary').textContent=quantity;
  if(page.directory||c.source==='lroc_nac'||page.batch_count||page.truncated){
    if(page.batch_count>1)$('online-status').textContent+=` · ${page.batch_count} 批合并去重`;
    if(page.directory){
      for(const d of page.directory){
        const name=d.source==='shadowcam'?'ShadowCam':'NAC';
        $('online-status').textContent+=' · '+name+(d.requests?' 已同步':' 复用本地目录')+'（'+new Date(d.updated).toLocaleDateString()+'） · 精查 '+d.checked+' 条';
      }
    }else if(page.spatial_strategy==='local_time_v1')$('online-status').textContent+=` · 本地核对 ${page.catalog_received} 条目录记录`;
    const amount=page.truncated&&page.total_reported!=null?`${page.received} / ${page.total_reported}`:page.received;
    $('online-status').textContent+=` · 已加载 ${amount} 条产品记录，共 ${page.total_loaded} 景`;
    if(c.product_type)$('online-status').textContent+=' · 此历史记录曾限定产品类型';
  }
  $('online-status').classList.toggle('incomplete',!!(page.truncated||page.needs_repair));
  if(page.truncated)$('online-status').textContent+=' · 结果不完整。'+(page.batch_issue||'此历史检索曾被截断。');
  if(!page.total_loaded)$('online-status').textContent+=' · 暂无匹配产品，可放宽检索条件';
  const review=page.spatial_review,counts=review?.counts;
  if(c.use_region&&page.items.some(item=>item.footprint_status==='polar_preview_unverified')){
    $('online-status').textContent+=' · 已从原始记录恢复足迹，点击「复核覆盖」可离线重算几何覆盖率。';
  }
  const area=review?.study_area_m2?`${review.pole==='south'?'南极':review.pole==='north'?'北极':'跨缝'}研究区约 ${(review.study_area_m2/1e6).toLocaleString('zh-CN',{maximumSignificantDigits:6})} km²`:
    c.use_region?'按检索区域快照复核，极区与跨缝区域可估算覆盖率':'没有区域快照，无法估算覆盖率';
  $('online-method').textContent=area+(counts?` · 相交 ${counts.intersects} · 触及 ${counts.touches} · 不交 ${counts.disjoint} · 未检查 ${counts.not_checked}`:'');
  $('online-method').title=(review?.notice||'')+' 设置最低覆盖率会排除未检查项。大量勾选时显示足迹覆盖次数，放大查看轮廓。';
  onlineControls();
  window.searchWorkspace?.page(page);
  if(!restoreCriteria)status(`匹配 ${page.matched} 景 · 已勾选 ${page.selected_count} 景（含其他页）`);
}
async function selectOnline(ids,selected){
  if(onlineBusy)throw new Error('正在处理检索或选择，请稍候');
  if(!onlineSession)return;onlineBusy=true;
  onlineControls();
  const task=current.id,session=onlineSession,epoch=onlineEpoch;
  try{
    await api(`${onlineBase(task,session)}/selection`,'PUT',{ids,selected});
    if(epoch===onlineEpoch)await loadOnlinePage();
  }finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
}
function onlineMatchValues(){
  const values={...onlineConditions,q:$('online-filter').value,relation:$('online-relation').value||'all',
    effective_status:$('online-effective-status').value||'all'};
  for(const [key,id,label] of resultThresholds){
    const field=$(id);
    const n=Number(field.value);
    if(field.validity?.badInput||field.value!==''&&(!Number.isFinite(n)||n<0||n>100))
      throw Error(label+'应在 0 至 100 之间');
    if(field.value!=='')values[key]=n;
  }
  return values;
}
function onlineMatchFilters({q='',relation='all',min_coverage,min_effective,min_scene_rate,effective_status='all',...conditions}){
  return {q,relation,min_coverage,min_effective,min_scene_rate,effective_status,conditions};
}
async function markOnlineMatches(values,operation,applyFilters=false){
  if(onlineBusy||!onlineSession)throw Error('请等本次操作结束后重试');
  const epoch=onlineEpoch,session=onlineSession,filters=onlineMatchFilters(values);
  onlineBusy=true;onlineControls();
  try{
    const report=await api(onlineBase()+'/selection','POST',{operation,filters});
    if(epoch!==onlineEpoch||session!==onlineSession)return;
    if(applyFilters&&report.matched){
      onlineConditions=filters.conditions;
      $('online-filter').value=filters.q;$('online-relation').value=filters.relation;
      for(const [key,id] of resultThresholds)$(id).value=filters[key]??'';
      $('online-effective-status').value=filters.effective_status;
    }
    await loadOnlinePage(false,applyFilters?0:onlineOffset,applyFilters);
    if(epoch===onlineEpoch&&session===onlineSession){
      status(report.matched?'跨页匹配 '+report.matched+' 景 · 当前已勾选 '+report.selected_count+' 景':'没有匹配的影像，原勾选已保留');
      return report;
    }
  }finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
}
$('online-select-all').addEventListener('click',async()=>{
  try{await markOnlineMatches(onlineMatchValues(),'add');}catch(e){fail(e);}
});
$('online-clear-all').addEventListener('click',()=>markOnlineMatches({},'remove').catch(fail));
function openOnlineConditions(after){
  const picker=window.imagePicker,session=onlineSession;
  const choices=id=>Object.fromEntries([...$(id).options].map(o=>[o.value,o.textContent]));
  const fields=[['q','影像 ID 或产品 ID','search'],...picker.common,
    ['relation','轮廓关系',choices('online-relation')],...resultThresholds.map(([key,,label])=>[key,label+' %','number',100]),
    ['effective_status','有效区分析状态',choices('online-effective-status')],
    ...picker.range('incidence','入射角 °',180),...picker.range('emission','出射角 °',180)];
  try{
    picker.open({title:'按条件选择检索影像',fields,initial:onlineMatchValues(),selected:onlinePage.selected_count,
      valid:()=>session===onlineSession&&!onlineBusy,note:' 范围为本次已加载的全部 '+onlinePage.total_loaded+' 景，勾选后同步筛选列表。',
      preview:values=>api(onlineBase()+'/selection','POST',{operation:'count',filters:onlineMatchFilters(values)}),
      apply:async(values,op)=>{
        const report=await markOnlineMatches(values,op,true);
        if(report?.matched)await after?.(report);
      }});
  }catch(e){fail(e);}
}
$('online-conditions').addEventListener('click',()=>openOnlineConditions());
async function watchSearch(task,ticket){
  if(ticket!==onlineTicket||task!==current?.id||!onlineBusy)return;
  try{
    const p=await api(onlineBase(task,null)+'/progress');
    if(ticket!==onlineTicket||task!==current?.id||!onlineBusy)return;
    if(p.running){
      const stop=$('online-stop');
      stop.hidden=p.stage==='save';
      stop.dataset.request=p.request_id;
      const count=p.received!=null?` · 已获取 ${p.received}${p.total!=null?' / '+p.total:''} 条元数据`:'';
      $('online-status').textContent=stop.disabled?'正在停止，等待当前请求结束…':
        p.stage==='index'?`正在建立空间索引 · ${p.processed} / ${p.total} 条，停止后可继续`:
        p.stage==='fetch'&&p.source?(p.source==='shadowcam'?'ShadowCam':'NAC')+' 正在同步目录 · 第 '+p.requests+' 批'+count+'，停止后可继续':
        p.stage==='lookup'?`本地目录检索 · 精查 ${p.processed} 条 · 保留 ${p.candidates} 条`:
        p.stage==='save'?'正在保存检索结果…':
        p.stage==='verify_footprints'?`正在核验并补齐足迹 · 已处理 ${p.processed||0}${p.total!=null?' / '+p.total:''} 景`:
        p.stage==='filter'?`正在按足迹筛选，第 ${p.requests} 批${count} · 保留 ${p.candidates} 条`:
        p.stage==='review'?`正在核对足迹，已处理 ${p.reviewed||0} 景${count}`:
        p.requests>1?`正在分批检索，第 ${p.requests} 批${count}`:'正在查询 SER 月球观测元数据…';
    }
  }catch{/* 进度请求失败不影响正在进行的检索。 */}
  if(ticket===onlineTicket&&onlineBusy)setTimeout(()=>watchSearch(task,ticket),900);
}
$('online-stop').addEventListener('click',async()=>{
  const stop=$('online-stop'),ticket=onlineTicket;
  if(stop.hidden||stop.disabled)return;
  stop.disabled=true;
  try{await api(onlineBase(current.id,null)+'/progress','POST',{stop:stop.dataset.request});}
  catch(error){if(ticket===onlineTicket){stop.disabled=false;onlineMessage(error.message);}}
});
$('manifest-review').addEventListener('click',()=>{
  window.workbenchView?.show('online-search-panel');
  window.searchWorkspace?.open('query');
  $('online-integrity').scrollIntoView?.({block:'nearest'});
});
$('online-complete').addEventListener('click',()=>submitOnlineSearch(true).catch(fail));
for(const id of ['online-verify','online-history-verify']){
  $(id).addEventListener('click',()=>{
    if(!onlineIdle()||!onlineSession||!onlinePage?.total_loaded)return;
    window.searchWorkspace?.open('query');
    return runOnlineRequest('verify',()=>api(onlineBase()+'/verify-footprints','POST',{})).catch(fail);
  });
}
$('online-additions').addEventListener('click',async()=>{
  if(!onlineIdle()||!onlinePage?.added_count)return;
  if(onlinePage.selected_count&&!confirm('将本次勾选替换为新增的 '+onlinePage.added_count+' 景，并清除列表筛选。原检索和已有清单会保留。'))return;
  const epoch=onlineEpoch,session=onlineSession;
  onlineBusy=true;onlineControls();
  try{
    const report=await api(onlineBase()+'/additions','POST',{});
    if(epoch!==onlineEpoch||session!==onlineSession)return;
    clearResultFilters();$('online-order').value='selected_desc';
    await loadOnlinePage(false,0,true);
    if(epoch===onlineEpoch&&session===onlineSession)status('已仅勾选本次新增的 '+report.selected_count+' 景，置于列表前方。');
  }catch(error){if(epoch===onlineEpoch)fail(error);}
  finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
});
async function submitOnlineSearch(complete=false){
  if(!onlineIdle())return;
  window.searchWorkspace?.open('query');
  let region;
  const draft=complete?null:readOnlineCriteria();
  if(!complete&&!draft.use_region&&!draft.query_bounds&&!draft.text.trim()&&!draft.start_date&&!draft.end_date&&!draft.max_resolution){
    onlineMessage('不限区域时请填写影像 ID、关键词、日期或分辨率。要查周边影像，请选择“研究区及外围”并填写外扩距离。');
    $('online-region').focus();
    return;
  }
  try{if(!complete&&draft.use_region)region=currentSearchRegion();}
  catch(error){onlineMessage(error.message);return;}
  return runOnlineRequest(complete?'complete':'search',()=>complete?api(onlineBase()+'/complete','POST',{}):
    api(onlineBase(current.id,null),'POST',{...draft,max_resolution:draft.max_resolution?Number(draft.max_resolution):null,...(region?{region}:{})}));
}
async function runOnlineRequest(mode,request){
  const verify=mode==='verify',complete=mode==='complete';
  const task=current.id,epoch=onlineEpoch;onlineBusy=true;onlineControls();
  $('online-stop').disabled=false;
  $('online-stop').textContent=verify?'停止核验':'停止检索';
  $('online-status').classList.remove('incomplete');
  $('online-status').textContent=verify?'正在核验已有检索记录的足迹…':'正在检查检索范围和目录…';
  $('online-status').scrollIntoView?.({block:'nearest'});
  const ticket=++onlineTicket;
  setTimeout(()=>watchSearch(task,ticket),650);
  try{
    const page=await request();
    if(current?.id!==task||ticket!==onlineTicket)return;
    await loadOnlineHistory(page.id);
    if(verify&&epoch===onlineEpoch){
      $('online-audit').scrollIntoView?.({block:'nearest'});
      const count=page.footprint_audit?.remaining??page.window_unknown??0;
      status('足迹核验结果已另存'+(count?'，'+count+' 景仍待核验':'')+'。原记录与清单可从历史检索查看。');
      return;
    }
    if(complete&&epoch===onlineEpoch)$('online-integrity').scrollIntoView?.({block:'nearest'});
    if(epoch===onlineEpoch)status(page.truncated?'结果不完整，已保存获取到的记录，可点击“补全本次检索”重试。':
      complete?'补全结果已另存，原清单可在历史检索中查看。':'检索记录已保存。点击行查看足迹，勾选后可批量选择文件。');
  }catch(error){
    if(epoch!==onlineEpoch)return;
    if(verify){
      const message=ticket!==onlineTicket?'核验已保存，读取新记录失败。请从历史检索重新打开。'+error.message:
        error.message.includes('已停止')?'已停止足迹核验，保留原记录和勾选。':'足迹核验失败，原记录保留，可重试。'+error.message;
      onlineMessage(message);
      return;
    }
    onlineMessage(error.message==='已停止本次检索'?('已停止检索。'+(onlinePage?'保留上次结果。':'')+'若目录同步未完成，请点击“管理影像目录 → 继续同步”，或用相同条件再次检索。'):
      (ticket===onlineTicket?(onlinePage?'检索失败，已保留上次结果。':'检索失败。'):'读取检索记录失败。')+error.message);
  }finally{if(epoch===onlineEpoch){$('online-stop').hidden=true;onlineBusy=false;onlineControls();}}
}
$('online-form').addEventListener('submit',event=>{event.preventDefault();submitOnlineSearch().catch(fail);});
$('search-current-region').addEventListener('click',()=>{
  window.workbenchView?.show('online-search-panel');
  if(!$('has-region').checked){
    $('online-region').value='free';updateSearchScope();
    $('online-text').focus();
    status('未限定区域，可按影像 ID、日期或分辨率检索');
    return;
  }
  $('online-region').value='study';$('online-rim').value='';updateSearchScope();submitOnlineSearch().catch(fail);
});
$('online-history').addEventListener('change',async()=>{
  if(!onlineIdle()){$('online-history').value=onlineSession||'';return;}
  const id=$('online-history').value,epoch=++onlineEpoch;
  resetOnlineResults();onlineSession=id;onlineBusy=true;onlineControls();
  try{await Promise.all([loadOnlinePage(true),loadDownloadPreparation()]);}
  catch(error){if(epoch===onlineEpoch)onlineMessage(error.message);}
  finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
});
for(const id of ['online-relation','online-order','online-effective-status'])$(id).addEventListener('change',refreshResultFilters);
$('online-review').addEventListener('click',async()=>{
  if(onlineBusy||!onlineSession)return;onlineBusy=true;onlineControls();
  const epoch=onlineEpoch;
  try{
    await api(`${onlineBase()}/review-region`,'POST',{});
    if(epoch!==onlineEpoch)return;
    await loadOnlinePage(false,0);
    if(epoch===onlineEpoch)status('已按检索记录保存的研究区检查轮廓关系，未使用当前草稿替换');
  }catch(error){if(epoch===onlineEpoch)fail(error);}
  finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
});
$('online-filter-reset').addEventListener('click',resetResultFilters);
$('online-empty-action').addEventListener('click',()=>{
  if(onlinePage?.total_loaded)resetResultFilters();
  else {window.workbenchView?.revealMap?.();window.searchWorkspace?.open('query');$('online-text').focus();}
});
for(const [,id] of resultThresholds){
  $(id).addEventListener('input',updateFilterReset);
  $(id).addEventListener('change',refreshResultFilters);
}
$('online-filter').addEventListener('input',()=>{
  updateFilterReset();
  // 同步原生搜索框的清空按钮，保留其他筛选项和排序。
  if(!$('online-filter').value&&!onlineBusy&&onlineSession)refreshResultFilters();
});
$('online-filter').addEventListener('keydown',event=>{
  if(event.isComposing)return;
  if(event.key==='Enter'){event.preventDefault();$('online-filter-apply').click();}
  if(event.key==='Escape'&&$('online-filter').value){
    event.preventDefault();event.stopPropagation();
    if(onlineBusy)return;
    $('online-filter').value='';
    if(onlineSession)refreshResultFilters();
  }
});
$('online-filter-apply').addEventListener('click',()=>{
  if(!onlineIdle())return;
  if(!onlineSession){onlineMessage('尚无检索结果，请先点击“检索影像”');return;}
  onlineMessage('正在筛选已加载结果…');refreshResultFilters();
});
$('online-prev').addEventListener('click',()=>{if(!onlineIdle())return;loadOnlinePage(false,Math.max(0,onlineOffset-50)).catch(fail);});
$('online-next').addEventListener('click',()=>{if(!onlineIdle()||!onlinePage?.has_more)return;loadOnlinePage(false,onlineOffset+50).catch(fail);});
$('online-select-page').addEventListener('click',()=>selectOnline((onlinePage?.items||[]).map(v=>v.id),true).catch(fail));
$('online-clear-page').addEventListener('click',()=>selectOnline((onlinePage?.items||[]).map(v=>v.id),false).catch(fail));
$('online-export').addEventListener('click',async()=>{
  const task=current.id,session=onlineSession;
  try{const csv=await api(`${onlineBase(task,session)}/export.csv`);if(current?.id!==task||onlineSession!==session)return;
    const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'})),a=node('a');a.href=url;a.download='online-search.csv';document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);status('已生成勾选检索结果 CSV');
  }catch(error){fail(error);}
});
