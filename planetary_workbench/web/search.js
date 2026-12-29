"use strict";
let onlineSession=null,onlinePage=null,onlineOffset=0,onlineTicket=0,onlineBusy=false;
// 只有当前任务实际提交过的同一份边界草稿才可一键保存，历史快照不能覆盖当前编辑。
const submittedAreas=new Map();
function matchesDraftSearch(page){
  if(!page||page.effective_current!==false||!submittedAreas.has(page.id)||!dirty)return false;
  try{return submittedAreas.get(page.id)===JSON.stringify(currentSearchRegion());}
  catch{return false;}
}
// openTask 先更新 current，再调用 clearOnline，因此单独记录表单归属。
let onlineOwner=null,onlineEpoch=0,previewId=null,queryBaseline='';
const onlineViews=new Map();
let onlineConditions={},onlineFilterRefresh=null;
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
function onlineScopeSupport(page=onlinePage){
  // 几何覆盖依据检索快照。有效区还可使用后来保存的研究区。
  const without=page?.criteria?.use_region===false&&!page.region_snapshot&&!page.spatial_review?.study_area_m2;
  return {geometry:!without,analysis:!without||!!page?.effective_key};
}
function sortControls(){
  const support=onlineScopeSupport();
  const unavailable=key=>key==='coverage'&&!onlinePage?.spatial_review?.study_area_m2||
    key==='relation'&&!support.geometry||!support.analysis&&['effective','scene_rate'].includes(key);
  for(const option of $('online-order').children){
    option.disabled=unavailable(option.dataset.column)||!support.analysis&&['dom','dem'].includes(option.value);
  }
  for(const button of resultHeaders){
    const key=button.dataset.sort;
    button.disabled=onlineBusy||!onlineSession||unavailable(key);
    button.parentElement.removeAttribute('aria-sort');
    delete button.dataset.direction;
    button.title='按'+(key==='size'?'每景最小估算大小':resultColumns[key])+(nextDirection(key)==='asc'?'升序':'降序')+'排列';
    const meaning={coverage:'足迹覆盖了研究区的多少，未扣除无效像元',effective:'研究区内有多少面积被这景的有效像元覆盖',
      scene_rate:'这景影像自身有多少面积有效，与研究区大小无关',observed:'指向日期查看完整 UTC 时间',
      incidence:'阳光的入射角，和两景间的交会角不同',emission:'单景的观测角，和两景间的交会角不同'}[key];
    if(meaning)button.title+=' · '+meaning;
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
    refreshResultFilters(true);
  });
}
// 输入框是可编辑草稿。翻页、排序、勾选或后台核验只刷新已显示的条件。
function afterOnlineFilter(openDialog){
  // 在数值框中点选片会先触发 change。等这次刷新结束，只打开最后点过的入口。
  if(onlineFilterRefresh)onlineFilterRefresh.open=openDialog;
  else if(!onlineBusy)openDialog();
}
// 仅沿横轴露出排序列。左侧有两列固定，右侧的覆盖式滚动条会拦截点击。
function resultColumnShift(button,wrap){
  const cell=button.closest('td, th');
  if(cell.cellIndex<2||wrap.scrollWidth<=wrap.clientWidth||!button.getClientRects().length)return 0;
  const left=cell.parentElement.cells[1].getBoundingClientRect().right+2;
  const right=wrap.getBoundingClientRect().left+wrap.clientWidth-(wrap.scrollHeight>wrap.clientHeight?22:0);
  const column=cell.getBoundingClientRect();
  const rect=column.width<=right-left?column:button.getBoundingClientRect();
  if(rect.left<left)return Math.floor(rect.left-left);
  return Math.max(0,Math.ceil(rect.right-right));
}
// WebKit 可能只露出 Tab 所到按钮的一角，或让它留在固定编号列后面。
$('online-table').addEventListener('keydown',event=>{
  if(event.key!=='Tab')return;
  requestAnimationFrame(()=>{
    const target=document.activeElement;
    if(!target?.closest('#online-table'))return;
    const wrap=target.closest('.table-wrap');
    if(wrap)wrap.scrollLeft+=resultColumnShift(target,wrap);
  });
});
async function refreshResultFilters(sortOnly=false){
  if(!onlineSession||(!onlineFilterRefresh&&!onlineIdle()))return;
  const epoch=onlineEpoch;
  let filters=onlinePage?.filters;
  if(!sortOnly||!filters){
    try{filters=onlineMatchFilters(onlineMatchValues());}
    catch(error){updateFilterReset();onlineMessage(error.message);return;}
  }
  // 排序、清空和回车可能紧接发生。只跟进最后一次提交的快照，保留之后的输入草稿。
  if(onlineFilterRefresh){onlineFilterRefresh.next=filters;return;}
  const request=onlineFilterRefresh={};
  const header=sortOnly?resultHeaders.find(b=>sortState(b.dataset.sort)):null;
  const trigger=document.activeElement,wrap=header?.closest('.table-wrap'),left=wrap?.scrollLeft;
  onlineBusy=true;onlineControls();
  try{
    do{
      request.next=null;
      try{await loadOnlinePage(false,0,true,{filters});}
      catch(error){if(!request.next)throw error;}
      if(request!==onlineFilterRefresh||epoch!==onlineEpoch)return;
      filters=request.next||filters;
      request.applied=onlinePage?.filterKey===JSON.stringify(filters);
    }while(request.next&&!request.applied);
  }
  catch(error){
    if(epoch!==onlineEpoch)return;
    if(onlinePage)$('online-order').value=onlinePage.order;
    onlineMessage('筛选未更新，保留原列表。'+error.message);
  }finally{
    if(request===onlineFilterRefresh)onlineFilterRefresh=null;
    if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}
  }
  if(!request.applied||epoch!==onlineEpoch||$("workspace").dataset.view!=="online-search-panel"||
      document.querySelector("dialog[open]"))return;
  if(request.open)return request.open();
  // 等表头重新启用后再量宽。等待时用户另选了焦点或横向滚动，就保留新位置。
  if(wrap&&header.dataset.direction&&(document.activeElement===document.body||document.activeElement===trigger)){
    if((trigger===header||trigger===$('online-order'))&&document.activeElement===document.body)
      trigger.focus({preventScroll:true});
    if(wrap.scrollLeft===left)wrap.scrollLeft+=resultColumnShift(header,wrap);
  }
}
function clearResultFilters(){
  onlineConditions={};
  $('online-filter').value='';
  for(const [,id] of resultThresholds)$(id).value='';
  $('online-effective-status').value='all';
  $('online-relation').value='all';
}
function updateFilterReset(){
  const page=onlinePage,viewing=!!page?.unknownReturn;
  const errors=[];
  for(const [,id] of resultThresholds){
    const invalid=invalidThreshold($(id));
    $(id+'-error').hidden=!invalid;
    if(invalid){$(id).setAttribute('aria-invalid','true');errors.push(id);}
    else $(id).removeAttribute('aria-invalid');
  }
  const pending=!!page&&(errors.length>0||page.filterKey!==JSON.stringify(onlineMatchFilters(onlineMatchValues())));
  const apply=$('online-filter-apply'),all=$('online-select-all');
  apply.textContent=errors.length?'修正筛选':pending?'应用筛选':'筛选';
  apply.classList.toggle('primary',pending);
  apply.title=errors.length?'定位越界的筛选值':'应用输入框内的筛选条件（回车）';
  const hint=$('sq-filter-pending');
  hint.hidden=!pending;
  hint.textContent=!pending?'':errors.length?'有数值超出范围，列表仍按上次条件显示。':
    onlineBusy?'正在更新列表…':'有未应用的条件。按回车或点「应用筛选」更新列表。';
  all.disabled=onlineBusy||pending||!page?.matched;
  all.textContent=errors.length?'请先修正筛选':pending?'请先应用筛选':
    (viewing?'全选未知 ':page?.matched<page?.total_loaded?'全选匹配 ':'跨页全选 ')+(page?.matched||0)+' 景';
  $('online-conditions').disabled=$('sq-conditions').disabled=onlineBusy||pending||viewing||!page?.total_loaded;
  $('sq-threshold-unknown').disabled=onlineBusy||pending;
  const advanced=Object.keys(onlineConditions).length;
  $('online-conditions').textContent='日期、分辨率与更多条件'+(advanced?' · '+advanced:'');
  if(advanced)$('online-conditions').dataset.active='1';else delete $('online-conditions').dataset.active;
  const threshold=resultThresholds.some(([,id])=>$(id).value!==''||$(id).validity?.badInput);
  $('online-filter-reset').disabled=onlineBusy||viewing||!onlineSession||
    (!pending&&!advanced&&!$('online-filter').value&&!threshold&&$('online-relation').value==='all'&&
     ($('online-effective-status').value||'all')==='all');
}
function resetResultFilters(){
  if(onlineBusy||!onlineSession)return;
  clearResultFilters();
  $('online-filter').focus();
  refreshResultFilters();
}
function onlineMessage(message,error=true){$('online-status').textContent=message;status(message,error);}
function onlineIdle(){if(!onlineBusy)return true;onlineMessage('正在检索或保存选择，请稍候',false);return false;}
function clearQueryError(){
  const note=$('online-validation');
  if(note.hidden)return;
  if($('status').textContent===note.textContent)status('');
  note.hidden=true;
  const field=$(note.dataset.field);
  field.removeAttribute('aria-describedby');
}
function queryError(text,field){
  const note=$('online-validation');
  note.textContent=text;note.dataset.field=field;note.hidden=false;
  $(field).setAttribute('aria-describedby',note.id);
  status(text,true);
  $(field).focus({preventScroll:true});
  $('online-form').scrollIntoView({block:'start'});
}
$('online-form').addEventListener('input',clearQueryError);
$('online-form').addEventListener('change',clearQueryError);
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
    if(audit.multiple_targets)info.push('标签含多个观测目标 '+audit.multiple_targets+' 景，无法确认月面足迹');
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
  const badDate=invalidQueryDate(page?.criteria);
  repair.hidden=onlineBusy||!warning||!!badDate;
  added.hidden=onlineBusy||!page?.added_count;
  if(box.hidden)return;
  repair.textContent=page.needs_repair?'按原范围补查':'补全本次检索';
  added.textContent='仅勾选新增 '+(page.added_count||0)+' 景';
  const messages=[];
  if(badDate)messages.push('原记录日期无效。请核对日期后重新检索。');
  else if(page.needs_repair){
    messages.push('旧版范围查询可能漏景。按原日期和范围重新核对目录，结果另存，原勾选和清单保留。');
    if(!page.criteria.start_date&&!page.criteria.end_date)messages.push('原检索不限日期，分批核对元数据可能用时较长。');
  }
  else if(page.truncated){
    const reason=typeof page.batch_issue==='string'?page.batch_issue.split('；',1)[0].trim():'';
    messages.push(reason&&reason.length<=64?reason:'尚未核实全部结果，可按原条件重试。');
  }
  if(compared){
    messages.push('原有 '+page.previous_count+' 景，本次新增 '+page.added_count+' 景。原清单保留在历史检索中。');
    if(page.missing_count)messages.push('有 '+page.missing_count+' 景未重新检出，其中已勾选 '+page.missing_selected+' 景，可回原记录查看。');
  }
  $('online-integrity-title').textContent=page.needs_repair?'建议补查旧版检索':page.truncated?'检索尚未完成':'补查完成 · 共 '+page.total_loaded+' 景';
  $('online-integrity-info').textContent=messages.join('');
}
function onlineAngleFields(picker){
  return [...picker.range('incidence','入射角 °',180),...picker.range('emission','出射角 °',180)];
}
function onlineConditionControls(viewing){
  const entries=Object.entries(onlineConditions),box=$('sq-active-conditions'),list=$('sq-condition-list');
  box.hidden=!entries.length;
  if(!entries.length){list.replaceChildren();return;}
  const picker=window.imagePicker;
  const fields=[...picker.common,...onlineAngleFields(picker)];
  list.replaceChildren();
  for(const [key,value] of entries){
    const [,name,kind]=fields.find(([id])=>id===key);
    const label=kind==='number'?name.replace(/ (m\/px|°) ([≥≤])$/,' $2 '+value+' $1'):
      name+' '+(typeof kind==='object'?kind[value]:value);
    const remove=node('button',label+(viewing?'':' ×'));
    remove.type='button';remove.disabled=onlineBusy||viewing;
    remove.setAttribute('aria-label',viewing?label:'移除条件 '+label);
    remove.addEventListener('click',()=>{
      if(onlineBusy||onlinePage?.unknownReturn)return;
      onlineConditions={...onlineConditions};delete onlineConditions[key];
      refreshResultFilters();
    });
    list.append(remove);
  }
}
// 只从当前页取显式 ID，不使用跨页勾选。缺几何覆盖的影像需先复核足迹。
function onlineUnknownBatch(page,retry){
  const effective=$('online-effective').value!=='',rate=$('online-scene-rate').value!=='';
  return page.items.filter(({effective:meta})=>
    (effective&&!Number.isFinite(meta?.coverage)||rate&&!Number.isFinite(meta?.scene_rate))&&
    (meta?.status==='failed'||!!meta?.scene_rate_info?.retryable)===retry).slice(0,8);
}
function onlineUnknownPreview(){
  const page=onlinePage,box=$('sq-unknown-preview');
  const fresh=box.hidden;
  box.hidden=!page?.unknownReturn||!page.items.length;
  if(box.hidden)return;
  const local=$('sq-unknown-local'),check=$('sq-unknown-check'),retry=$('sq-unknown-retry');
  if(fresh)local.checked=$('ef-local').checked;
  const n=onlineUnknownBatch(page,false).length,failed=onlineUnknownBatch(page,true).length;
  check.hidden=!n||!page.effective_key;
  retry.hidden=!failed||!page.effective_key;
  local.parentElement.hidden=check.hidden&&retry.hidden;
  check.disabled=retry.disabled=onlineBusy||!$('ef-stop').hidden;
  check.textContent='核对本批 '+n+' 景';
  retry.textContent='重试失败项 '+failed+' 景';
  $('sq-unknown-note').textContent=!n&&!failed?'本页只缺几何覆盖，请先复核覆盖或补齐足迹。':
    !page.effective_key?'缺少研究区。请保存研究区后再核验。':
    '按本页排序，每次最多 8 景。'+(page.effective_current===false?'使用检索时的研究区快照。':'')+
    (local.checked?'只读取本地影像。':'优先本地，缺少时读取官方产品页和预览，每景最多 8 MiB。')+'确认前不读取影像。';
}
async function checkOnlineUnknown(retry){
  const page=onlinePage;
  if(!page?.unknownReturn||onlineBusy||!page.effective_key||!$('ef-stop').hidden)return;
  const batch=onlineUnknownBatch(page,retry);
  if(!batch.length)return;
  const local=$('sq-unknown-local').checked;
  const force=batch.some(({effective:m})=>m&&!['failed','partial','pending'].includes(m.status));
  const note=[(retry?'仅重试':'仅核验')+'本页以下 '+batch.length+' 景，不改变勾选，不自动继续下一批。',
    batch.map(row=>row.scene_id||row.product_id).join('、'),
    matchesDraftSearch(page)?'按本次检索的未保存范围全区计算。':
      page.effective_current===false?'按旧研究区（版本 '+page.revision+'）全区计算。':'按当前研究区全区计算。',
    force?'本批包含已有结果的影像，将忽略缓存重新分析。':'',
    local?'仅复核本地影像。':'优先读取本地影像，缺少时联网读取官方产品页和预览分块，每景最多 8 MiB。'];
  if(!confirm(note.filter(Boolean).join('\n')+'\n确认开始？')||onlinePage!==page)return;
  try{
    await window.effectiveUI.start('page',batch.map(row=>row.id),local,force,{confirmedPage:page});
  }catch(error){if(page===onlinePage)onlineMessage(error.message);}
}
$('sq-unknown-local').addEventListener('change',onlineUnknownPreview);
$('sq-unknown-check').addEventListener('click',()=>checkOnlineUnknown(false));
$('sq-unknown-retry').addEventListener('click',()=>checkOnlineUnknown(true));
window.addEventListener('mask-progress',onlineUnknownPreview);
function onlineControls(){
  const items=onlinePage?.items||[];
  const unknown=onlinePage?.excluded_by_threshold?.unknown||0, viewing=!!onlinePage?.unknownReturn;
  window.effectiveUI?.controls();
  $('online-scene-rate').disabled=$('online-effective').disabled=$('online-effective-status').disabled=onlineBusy||!onlineSession;
  searchIntegrity(onlinePage);
  showFootprintAudit(onlinePage);
  $('batch-open').disabled=onlineBusy||downloadBusy||!downloadCart||!onlinePage?.selected_count;
  $('batch-open').textContent='保存至下载清单';
  $('online-select-page').disabled=onlineBusy||!items.some(item=>!item.selected);
  $('online-clear-all').textContent=onlinePage?.selected_count?'清空全部 '+onlinePage.selected_count+' 景':'清空全部勾选';
  $('online-clear-all').disabled=onlineBusy||!onlinePage?.selected_count;
  $('online-clear-page').disabled=onlineBusy||!items.some(item=>item.selected);
  $('online-export').disabled=onlineBusy||!onlinePage?.selected_count;
  document.querySelectorAll('#online-results input, #online-results button').forEach(el=>el.disabled=onlineBusy||!!el.dataset.checking);
  $('online-submit').disabled=onlineBusy;$('search-current-region').disabled=onlineBusy;
  $('online-pairs').disabled=onlineBusy&&!onlineFilterRefresh;
  $('online-filter-apply').disabled=onlineBusy&&!onlineFilterRefresh;
  $('online-history').disabled=onlineBusy||!onlineSession&&!$('online-history').children[0]?.value;
  $('online-relation').disabled=onlineBusy||!onlineSession;$('online-review').disabled=onlineBusy||!onlineSession;
  $('online-order').disabled=onlineBusy||!onlineSession;
  $('online-coverage').disabled=onlineBusy||!onlinePage?.spatial_review?.study_area_m2;
  updateFilterReset();
  // 临时视图保留原筛选，可翻页、排序或手动勾选。新筛选从原列表开始。
  $('online-filter').hidden=$('online-filter-apply').hidden=viewing;
  $('online-unknown-return').hidden=!viewing;
  $('online-unknown-return').disabled=onlineBusy;
  const toggle=$('sq-threshold-unknown');
  toggle.hidden=!viewing&&!unknown;
  toggle.textContent=viewing?'返回原筛选':'查看未知 '+unknown+' 景';
  if(viewing){
    for(const id of ['online-relation','online-effective-status','online-conditions','online-filter-reset',
        ...resultThresholds.map(([,id])=>id)])$(id).disabled=true;
  }
  onlineConditionControls(viewing);
  onlineUnknownPreview();
  const loaded=!!onlinePage?.total_loaded;
  $('online-search-panel').classList.toggle('no-candidates',!loaded);
  window.workbenchView?.resultsLayout?.(!onlineSession&&!onlinePage);
  const conflict=loaded&&!viewing&&onlineThresholdConflict(onlinePage.filters);
  const orphan=loaded&&!viewing&&missingOnlineAreaFilter();
  $('online-empty-note').textContent=orphan?'当前没有研究区，原有覆盖条件无法核对':conflict?conflict.message:viewing?'当前门槛已无未知项':
    loaded&&unknown?'没有确认达标的影像，另有 '+unknown+' 景指标未知':loaded?'没有符合筛选条件的影像':
    onlinePage?'本次检索没有找到影像，可调整编号、日期或范围':'请先检索影像或打开历史检索';
  $('online-empty-action').textContent=orphan?'仅清除区域条件':conflict?(conflict.field==='min_scene_rate'?'清空整景下限':'清空研究区有效下限'):
    viewing||unknown?toggle.textContent:loaded?'清除筛选':onlinePage?'调整检索条件':'填写检索条件';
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
  $('online-scope-hint').textContent=mode==='free'?'不限区域时，填写编号、关键词、日期或分辨率中的一项即可。':
    mode==='custom'?'只改变检索范围。西界大于东界时跨 ±180°。有研究区时仍按原区计算覆盖率。':
    !rim.validity.valid?'外扩距离请输入 0–100000 米之间的有效数值。':
    Number(rim.value)>0?'研究区外接矩形向外扩展 '+Number(rim.value)/1000+' 公里。触及极点时检索全部经度，覆盖率仍按原研究区计算。':
    '按研究区外接矩形检索。DEM、DOM 的出图范围在影像处理中单独选择。';
}
function updateDirectoryHint(){
  const mode=$('online-directory').value;
  $('online-directory-hint').textContent=mode==='offline'?'仅查询本机已有目录，关键词按产品 ID 匹配。缺少时间段时会提示，不联网。':
    mode==='online'?'直接查询 SER，不更新共享目录。':
    '优先查本地目录，缺少数据时可联网。输入关键词将直接联网。';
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
  for(const field of [$('online-start'),$('online-end')])field.dataset.empty=String(window.imagePicker.emptyDate(field));
}
for(const field of [$('online-start'),$('online-end')])field.addEventListener('input',updateDateHints);
function fillOnlineCriteria(c={}){
  clearQueryError();
  $('online-directory').value=c.directory_mode||'auto';
  updateDirectoryHint();
  $('online-rim').value=c.rim_m??'';
  $('online-source').value=c.source||'shadowcam';$('online-text').value=c.text||'';
  $('online-region').value=c.query_bounds?'custom':(c.use_region??!!current.region)?'study':'free';
  for(const key of searchBoxKeys)$('online-'+key).value=c.query_bounds?.[key]??'';
  updateSearchScope();
  $('online-region').dataset.automatic=String(c.use_region===undefined);
  $('online-start').value=c.start_date||'';$('online-end').value=c.end_date||'';$('online-resolution').value=c.max_resolution??'';
  updateDateHints();
  queryBaseline=JSON.stringify(readOnlineCriteria());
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
  $('online-method').textContent='使用检索时的研究区和影像足迹估算几何覆盖率。';
  $('online-summary').textContent='尚无检索结果';$('online-summary').classList.remove('historical');$('online-summary').title='';
  $('online-status').textContent='正在读取本地检索记录…';
  onlineControls();
}
function clearOnline(){
  submittedAreas.clear();
  window.selectionUI?.syncSavedPlan?.(false);
  if(onlineOwner){
    const thresholds=Object.fromEntries(resultThresholds.map(([key,id])=>[key,$(id).validity?.valid===false?'':$(id).value]));
    onlineViews.set(onlineOwner,{session:onlineSession,draft:readOnlineCriteria(),queryBaseline,applied:onlinePage?.filters,
      filter:$('online-filter').value,relation:$('online-relation').value,order:onlinePage?.unknownReturn?.order??$('online-order').value,
      thresholds,analysis:$('online-effective-status').value,conditions:onlineConditions,offset:onlinePage?.unknownReturn?.offset??onlineOffset,
      target:$('download-target').value,manifest:$('download-history').value});
  }
  ++onlineEpoch;onlineOwner=current?.id;onlineBusy=false;onlineFilterRefresh=null;
  window.selectionUI?.queueStatus();
  $('online-history').replaceChildren();resetOnlineResults();
  const view=onlineViews.get(onlineOwner);
  fillOnlineCriteria(view?.draft);
  if(view)queryBaseline=view.queryBaseline;
}
async function loadOnlineHistory(preferred=null,keepDraft=false){
  const task=current.id,epoch=onlineEpoch,ticket=++onlineTicket,view=preferred?null:onlineViews.get(task);
  const restoreCriteria=!keepDraft&&queryBaseline===JSON.stringify(readOnlineCriteria());
  onlineBusy=true;onlineControls();
  try{
    const rows=await api(onlineBase(task,null));
    if(current?.id!==task||ticket!==onlineTicket)return;
    if(preferred&&!rows.some(row=>row.id===preferred))throw Error('指定的检索记录已不可用，未切换。请重新打开任务核对。');
    if(rows.some(row=>row.has_smart_plan))window.selectionUI?.syncSavedPlan?.(true);
    $('online-history').replaceChildren();
    for(const row of rows){
      const source={shadowcam:'ShadowCam',lroc_nac:'NAC',combined:'双源'}[row.source];
      const note=row.needs_repair?'建议补查':row.truncated?'未完成':row.added_count!=null?'补查新增 '+row.added_count+' 景':'';
      const audit=row.footprint_audit,pending=audit?.remaining??row.window_unknown;
      const stamp=observationUTC(row.created_at);
      const when=!stamp?'记录时间未知':stamp.length===10?stamp:new Date(stamp).toLocaleString('zh-CN');
      const labels=[source,note,audit?.original_search_id&&'足迹核验版',pending&&'足迹待核验 '+pending,
        audit?.estimated&&'估算 '+audit.estimated,when,'版本 '+row.revision];
      const option=node('option',labels.filter(Boolean).join(' · '));
      option.value=row.id;$('online-history').append(option);
    }
    if(!rows.length){
      const none=node('option','尚无记录');none.value='';$('online-history').append(none);
      $('online-status').textContent='';
      return;
    }
    $('online-history').value=onlineSession||'';
    if(view?.session&&!rows.some(row=>row.id===view.session)){
      onlineMessage('上次检索已不可用，请从「历史检索」选择其他记录。');
      return;
    }
    const id=preferred||view?.session||rows[0].id;
    const saved=view?.session===id?view:null;
    await openOnlineRecord(id,!saved&&restoreCriteria?queryBaseline:null,saved);
  }finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
}
function openOnlineRecord(id,criteria,saved=null){
  return loadOnlinePage(false,saved?.offset||0,true,{unknownReturn:null,order:saved?.order||'source',
    filters:saved?.applied||onlineMatchFilters({}),opening:{id,criteria,saved}});
}
// 目录、标签和历史记录保留来源时间。界面与检索排序一致，未注明时区时按 UTC 读。
// Date 只换算整秒，单独保留原始小数，避免把相邻的微秒截成同一时刻。
function observationUTC(value){
  if(typeof value!=='string')return '';
  const parts=/^(\d{4}-\d\d-\d\d|\d{8})(?:[Tt ](\d\d(?::\d\d(?::\d\d)?|(?:\d\d){1,2})?)(?:[.,](\d+))?(?:Z|([+-])(\d\d)(?::?(\d\d))?)?)?$/.exec(value);
  if(!parts)return '';
  const [,date,time,fraction,sign,h='00',m='00']=parts;
  if(date.startsWith('0000')||+h>23||+m>59)return '';
  const day=date.replace(/^(\d{4})(\d\d)(\d\d)$/,'$1-$2-$3');
  const digits=(time||'').replace(/:/g,'').padEnd(6,'0');
  const stamp=day+'T'+digits.slice(0,2)+':'+digits.slice(2,4)+':'+digits.slice(4);
  const clock=new Date(stamp+'Z');
  if(!Number.isFinite(clock.getTime())||!clock.toISOString().startsWith(stamp))return '';
  if(!time)return day;
  const offset=(sign==='-'?-1:1)*(h*60+Number(m));
  const utc=new Date(clock.getTime()-offset*60000).toISOString();
  if(utc.startsWith('0000')||utc.length!==24)return '';
  return utc.slice(0,19)+(fraction?'.'+fraction:'')+'Z';
}
function invalidCalendarDay(day){
  return day!=null&&day!==''&&(typeof day!=='string'||day.length!==10||observationUTC(day)!==day);
}
function invalidQueryDate(c){
  if(!c)return '';
  for(const key of ['start_date','end_date'])if(invalidCalendarDay(c[key]))return key;
  return c.start_date&&c.end_date&&c.start_date>c.end_date?'range':'';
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
    const prefix=approximate?'约 ':'';
    const first=low.split(' ')[1]===high.split(' ')[1]?low.split(' ')[0]:low;
    if(low===high)button.textContent=prefix+low;
    else button.replaceChildren(node('span',prefix+first,'sq-size-limit'),node('span','–'+high,'sq-size-limit'));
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
async function toggleThresholdUnknown(){
  if(onlineBusy||!onlinePage)return;
  const epoch=onlineEpoch,back=onlinePage.unknownReturn;
  try{
    if(!back&&!onlinePage.excluded_by_threshold?.unknown)return;
    if(!back&&onlinePage.filterKey!==JSON.stringify(onlineMatchFilters(onlineMatchValues()))){
      onlineMessage('筛选条件有改动，请先点击「筛选」更新结果。');return;
    }
    const order=back?.order??$('online-order').value;
    const unknownReturn=back?null:{offset:onlineOffset,order,filterKey:onlinePage.filterKey};
    onlineBusy=true;onlineControls();
    await loadOnlinePage(false,back?.offset??0,true,{unknownReturn,order});
    if(epoch===onlineEpoch&&!back&&onlinePage?.unknownReturn)window.searchWorkspace?.open('filter');
  }catch(e){if(epoch===onlineEpoch)fail(e);}
  finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
}
function resultIdentifier(tag,id){
  const name=node(tag,id);
  // 仅在布局超宽时省略中间。保留完整文本、读屏名称和末尾的版本或通道。
  if(id.length>18){
    name.classList.add('sq-long-id');
    name.replaceChildren(node('span',id.slice(0,-8)),node('span',id.slice(-8)));
    name.title=id;
    if(tag==='button')name.setAttribute('aria-label',id);
  }
  return name;
}
function focusResultChoice(row){
  const box=row?.querySelector('input'),wrap=row?.closest('.table-wrap');
  if(!box||box.disabled||!wrap||!box.getClientRects().length)return;
  box.focus({preventScroll:true});
  // 表头与勾选列固定。只滚动纵向，保留用户正在看的列。
  const head=$('online-table').tHead.rows[0].cells[0],top=head.getBoundingClientRect().bottom;
  const bottom=wrap.getBoundingClientRect().top+wrap.clientHeight-(wrap.scrollWidth>wrap.clientWidth?22:0);
  const rect=box.getBoundingClientRect();
  if(rect.top<top+3)wrap.scrollTop+=Math.floor(rect.top-top-3);
  else if(rect.bottom>bottom-3)wrap.scrollTop+=Math.ceil(rect.bottom-bottom+3);
}
async function loadOnlinePage(restoreCriteria=false,requestedOffset=onlineOffset,resetScroll=false,
                              {unknownReturn=onlinePage?.unknownReturn,order=$('online-order').value,filters=onlinePage?.filters,syncInputs=false,opening=null}={}){
  const previous=onlineSession,session=opening?.id||previous;
  if(!session)return;
  filters??=onlineMatchFilters(onlineMatchValues());
  const task=current.id,ticket=++onlineTicket;
  const filterKey=JSON.stringify(filters);
  if(unknownReturn?.filterKey!==filterKey)unknownReturn=null;
  let page,index;
  try{
    const params={offset:requestedOffset,q:filters.q,relation:filters.relation,order,
      min_coverage:filters.min_coverage??''};
    if(unknownReturn)params.threshold_view='unknown';
    for(const [key] of resultThresholds)if(filters[key]!=null)params[key]=filters[key];
    if(filters.effective_status!=='all')params.effective_status=filters.effective_status;
    if(Object.keys(filters.conditions).length)params.conditions=JSON.stringify(filters.conditions);
    const query=Object.entries(params).map(([key,value])=>key+'='+encodeURIComponent(value)).join('&');
    const request=api(onlineBase(task,session)+'?'+query);
    if(opening)[page,index]=await Promise.all([request,readDownloadIndex(task,session)]);
    else page=await request;
  }catch(error){if(ticket===onlineTicket)throw error;return;}
  if(current?.id!==task||previous!==onlineSession||ticket!==onlineTicket)return;
  if(opening&&(page.id!==session||page.task_id!==task))throw Error('检索结果与所选记录不符，未切换。');
  if(requestedOffset&&requestedOffset>=page.matched)return loadOnlinePage(restoreCriteria,0,resetScroll,{unknownReturn,order,filters,syncInputs,opening});
  if(opening){
    // 目标记录、待选和清单索引须一起读到。失败时保留原页、筛选、待选与清单。
    const saved=opening.saved;
    restoreCriteria=opening.criteria===JSON.stringify(readOnlineCriteria());
    if(previous)resetOnlineResults();
    onlineSession=session;$('online-history').value=session;
    if(saved){
      onlineConditions=saved.conditions||{};
      $('online-filter').value=saved.filter;$('online-relation').value=saved.relation;
      for(const [key,id] of resultThresholds)$(id).value=saved.thresholds[key]??'';
      $('online-effective-status').value=saved.analysis||'all';
      $('download-target').value=saved.target;
    }
  }
  page.filterKey=filterKey;page.filters=filters;page.order=order;page.unknownReturn=unknownReturn;
  if(syncInputs){
    onlineConditions=filters.conditions;
    $('online-filter').value=filters.q;$('online-relation').value=filters.relation;
    for(const [key,id] of resultThresholds)$(id).value=filters[key]??'';
    $('online-effective-status').value=filters.effective_status;
  }
  $('online-order').value=order;
  if(previewId&&!page.items.some(item=>item.id===previewId)){
    previewId=null;window.workbenchView?.previewFootprint(null);
  }
  const table=$('online-results'),wrapper=table.closest('.table-wrap');
  // 在响应到达时记录视口。清空表体时列宽会暂时收缩，浏览器可能把横向位置归零。
  const same=onlinePage?.id===page.id;
  const scrollLeft=same?wrapper?.scrollLeft:0;
  const scrollTop=same&&!resetScroll&&onlineOffset===page.offset?wrapper?.scrollTop:0;
  const sorted=wrapper&&same&&!resetScroll&&onlineOffset!==page.offset&&resultHeaders.find(b=>b.dataset.direction);
  const follow=sorted&&!resultColumnShift(sorted,wrapper);
  onlinePage=page;onlineOffset=page.offset;table.replaceChildren();
  window.selectionUI?.selectionChanged?.(page);
  if(!page.footprint_summary)editor?.setSearch(page.footprints,page.footprint_centers);
  window.workbenchView?.searchLoaded?.();
  const c=page.criteria;
  if(restoreCriteria)fillOnlineCriteria(c);
  const scope=c.query_bounds?`自定义经度 ${c.bounds.west}° 至 ${c.bounds.east}°，纬度 ${c.bounds.south}° 至 ${c.bounds.north}°`:c.use_region?(page.region_source==='request_snapshot'?'本次区域快照':'任务保存区域'):'不限区域';
  const conditions=[c.source==='combined'?'NAC ＋ ShadowCam':c.source==='shadowcam'?'ShadowCam':'LROC NAC',scope,c.rim_m&&('外扩 '+c.rim_m+' m'),c.text,
    invalidQueryDate(c)?'原记录日期无效，请核对后再检索':(c.start_date||c.end_date)&&`${c.start_date||'不限'} 至 ${c.end_date||'不限'} UTC`,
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
          focusResultChoice(next);
        }
      }
    });
    check.addEventListener('change',async()=>{
      const focused=document.activeElement===check,epoch=onlineEpoch,position=row.sectionRowIndex;
      try{
        await selectOnline([item.id],check.checked);
        if(focused&&epoch===onlineEpoch&&onlinePage?.id===page.id&&onlineOffset===page.offset&&
           document.activeElement===document.body&&$('workspace').dataset.view==='online-search-panel'){
          const index=onlinePage.items.findIndex(result=>result.id===item.id);
          // 按勾选排序时影像可能移出当前页。保留页码，优先跟随原影像，否则回到原行位置。
          const target=index>=0?index:Math.min(position,table.children.length-1);
          focusResultChoice(table.children[target]);
          if(index<0&&sortState('selected')&&document.activeElement?.closest('tr')===table.children[target])
            status(`${imageId} 已移到其他页 · 焦点留在本页第 ${target+1} 行 · 已勾选 ${onlinePage.selected_count} 景`);
        }
      }catch(error){if(epoch===onlineEpoch){check.checked=item.selected;fail(error);}}
    });
    const choice=node('td');choice.append(check);
    const product=node('td');product.title=`${item.mission} / ${item.instrument}`;
    if(locatable){
      const locate=resultIdentifier('button',imageId);
      locate.dataset.action='locate';
      locate.title='在地图上查看 '+imageId+' 的'+location;
      locate.addEventListener('click',()=>previewOnlineFootprint(item,row));
      product.append(locate);
    }else if(!item.source_url)product.append(resultIdentifier('strong',imageId));
    if(item.source_url){
      const link=resultIdentifier('a',locatable?'':imageId);link.href=item.source_url;link.target='_blank';link.rel='noopener noreferrer';
      link.title='打开 '+imageId+' 的官方产品页';link.setAttribute('aria-label',link.title);
      if(locatable)link.classList.add('source-link');
      product.append(link);
    }
    if(c.source==='combined')product.append(node('small',item.instrument));
    if(item.rank_reason){
      const reason=node('small',item.rank_reason);
      reason.title=page.rank_note;
      product.append(reason);
    }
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
    const utc=observationUTC(item.observed_at);
    const detail=node('button','元数据');detail.dataset.action='metadata';detail.addEventListener('click',async()=>{
      const epoch=onlineEpoch,visit=beginProductRead();
      const active=()=>visit()&&epoch===onlineEpoch&&detail.isConnected&&onlinePage===page;
      detail.disabled=true;
      try{const data=await api(`${onlineBase()}/detail?id=${encodeURIComponent(item.id)}`);if(!active())return;
        $('product-summary').replaceChildren(node('strong',imageId),
          node('p',`${item.mission} / ${item.instrument} · ${utc||'观测时间未知'}`),
          node('p','在线检索元数据，科学质量未评估。可在已保存的清单中核对本地文件。'));
        footprintEvidence(item,$('product-summary'));
        openProductSummary(data);
      }catch(error){if(active())fail(error);}
      finally{detail.disabled=false;}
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
    const stamp=(utc||'—').replace('T',' ').slice(0,19);
    const observed=node('td',stamp.slice(0,10));
    if(stamp.length>10)observed.append(node('span',stamp.slice(10),'sq-time'));
    observed.title=utc||'未知';
    observed.setAttribute('aria-label',observed.title);
    const angle=value=>Number.isFinite(value)?value+'°':'—';
    const angles=node('td','入 '+angle(item.incidence_deg));
    angles.append(node('span',' / ','sq-break'),node('span','出 '+angle(item.emission_deg),'sq-out'));
    const resolution=node('td',item.resolution_m==null?'—':Number(item.resolution_m.toPrecision(5))+' m/px');
    if(item.resolution_m!=null)resolution.title=item.resolution_m+' m/px';
    const valid=node('td'),sceneRate=node('td');
    window.effectiveUI?.cell(item,valid);
    window.effectiveUI?.sceneCell(item,sceneRate);
    row.append(choice,product,observed,resolution,angles,relation,onlineSizeCell(item),valid,sceneRate,action);
    table.append(row);
  }
  const quantity=page.matched===page.total_loaded?`共 ${page.total_loaded} 景`:`筛选 ${page.matched} / ${page.total_loaded} 景`;
  $('online-summary').textContent=unknownReturn?'指标未知 '+page.matched+' 景':quantity;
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
    if(page.nac_metadata==='EDR')$('online-status').textContent+=' · NAC 按景检索，下载时选择产品级别';
    else if(c.product_type)$('online-status').textContent+=' · 此历史记录曾限定产品类型';
  }
  $('online-status').classList.toggle('incomplete',!!(page.truncated||page.needs_repair));
  if(page.truncated)$('online-status').textContent+=' · 结果不完整。'+(page.batch_issue||'此历史检索曾被截断。');
  if(!page.total_loaded&&!page.truncated)$('online-status').textContent+=' · 暂无匹配产品，可放宽检索条件';
  const review=page.spatial_review,counts=review?.counts;
  if(c.use_region&&page.items.some(item=>item.footprint_status==='polar_preview_unverified')){
    $('online-status').textContent+=' · 已从原始记录恢复足迹，点击「复核覆盖」可离线重算几何覆盖率。';
  }
  const areaKind=review?.pole==='south'?'南极':review?.pole==='north'?'北极':page.region_snapshot?.wraps?'跨缝':'';
  const area=review?.study_area_m2?`${areaKind}研究区约 ${(review.study_area_m2/1e6).toLocaleString('zh-CN',{maximumSignificantDigits:6})} km²`:
    c.use_region?'几何覆盖率未知，可按检索时的区域快照「复核覆盖」':'没有区域快照，无法估算覆盖率';
  $('online-method').textContent=area+(counts?` · 相交 ${counts.intersects} · 触及 ${counts.touches} · 不交 ${counts.disjoint} · 未检查 ${counts.not_checked}`:'');
  $('online-method').title=(review?.notice||'')+' 设置最低覆盖率会排除未检查项。大量勾选时显示足迹覆盖次数，放大查看轮廓。';
  onlineControls();
  window.searchWorkspace?.page(page);
  if(wrapper){
    wrapper.scrollTop=scrollTop;
    wrapper.scrollLeft=scrollLeft;
    if(follow)wrapper.scrollLeft+=resultColumnShift(sorted,wrapper);
  }
  if(!restoreCriteria){
    const elsewhere=page.selected_count-page.items.filter(row=>row.selected).length;
    status(`匹配 ${page.matched} 景 · 已勾选 ${page.selected_count} 景`+(elsewhere>0?`（本页外 ${elsewhere} 景）`:""));
  }
  if(opening)await loadDownloadPreparation(opening.saved?.manifest,index);
}
async function selectOnline(ids,selected){
  if(onlineBusy)throw new Error('正在处理检索或选择，请稍候');
  if(!onlineSession)return;onlineBusy=true;
  onlineControls();
  const task=current.id,session=onlineSession,epoch=onlineEpoch;
  try{
    await api(`${onlineBase(task,session)}/selection`,'PUT',{ids,selected});
    if(epoch!==onlineEpoch)return;
    await loadOnlinePage();
    // 仅在不限范围的检索实际只返回一景时定位。筛到一景或批量勾选应保留原视野。
    if(epoch===onlineEpoch&&onlineSession===session&&selected&&ids.length===1&&
       onlinePage?.total_loaded===1&&!onlinePage.truncated&&onlinePage.selected_count===1&&
       !onlinePage.criteria.use_region&&!onlinePage.criteria.query_bounds&&!regionDraft&&!previewId)
      window.workbenchView?.locateOnlyResult?.();
  }finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
}
function invalidThreshold(field){
  const n=Number(field.value);
  return !!field.validity?.badInput||field.value!==''&&(!Number.isFinite(n)||n<0||n>100);
}
function onlineMatchValues(){
  const values={...onlineConditions,q:$('online-filter').value,relation:$('online-relation').value||'all',
    effective_status:$('online-effective-status').value||'all'};
  for(const [key,id,label] of resultThresholds){
    const field=$(id);
    if(invalidThreshold(field))throw Error(label+'应在 0 至 100 之间');
    if(field.value!=='')values[key]=Number(field.value);
  }
  return values;
}
function onlineMatchFilters({q='',relation='all',min_coverage,min_effective,min_scene_rate,effective_status='all',...conditions}){
  return {q,relation,min_coverage,min_effective,min_scene_rate,effective_status,conditions};
}
async function markOnlineMatches(values,operation,applyFilters=false,expected={}){
  if(onlineBusy||!onlineSession)throw Error('请等本次操作结束后重试');
  const epoch=onlineEpoch,session=onlineSession,filters=onlineMatchFilters(values);
  // 智能选片和辅助数据的“跨页全选”传入空条件，不受列表临时视图影响。
  if(onlinePage?.unknownReturn&&!applyFilters&&operation==='add'&&resultThresholds.some(([key])=>filters[key]!=null))
    filters.threshold_view='unknown';
  onlineBusy=true;onlineControls();
  try{
    const report=await api(onlineBase()+'/selection','POST',{operation,filters,...expected});
    if(epoch!==onlineEpoch||session!==onlineSession)return;
    const apply=applyFilters&&report.matched>0;
    await loadOnlinePage(false,apply?0:onlineOffset,apply,apply?{unknownReturn:null,filters,syncInputs:true}:{});
    if(epoch===onlineEpoch&&session===onlineSession){
      status(operation==='remove'&&!report.selected_count?'已清空本次检索的全部勾选':
        report.matched?'跨页匹配 '+report.matched+' 景 · 当前已勾选 '+report.selected_count+' 景':'没有匹配的影像，原勾选已保留');
      return report;
    }
  }catch(error){
    if(epoch!==onlineEpoch||session!==onlineSession)return;
    if(error.status===409)await loadOnlinePage();
    throw error;
  }finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
}
function appliedMatchValues(){
  const {conditions,...filters}=onlinePage.filters;
  return {...conditions,...filters};
}
$('online-select-all').addEventListener('click',async()=>{
  try{
    updateFilterReset();
    if($('online-select-all').disabled)return;
    await markOnlineMatches(appliedMatchValues(),'add',false,{expected_matched:onlinePage.matched,
      expected_selection_key:onlinePage.selection_key,expected_matched_key:onlinePage.matched_key});
  }catch(e){fail(e);}
});
$('online-clear-all').addEventListener('click',()=>{
  const page=onlinePage,n=page?.selected_count;
  if(!n||onlineBusy)return;
  const outside=page.outside_selection?.length||0,hidden=n-page.items.filter(row=>row.selected).length;
  const onlyOutside=outside&&!$('sq-download').hidden&&$('sq-outside').checked;
  if(hidden||onlyOutside){
    const detail=onlyOutside?'现在只查看筛选外的 '+outside+' 景。':
      '有 '+hidden+' 景不在当前表格内'+(outside?'，其中 '+outside+' 景在筛选外':'')+'。';
    if(!confirm(detail+'\n清空本次检索全部 '+n+' 景的勾选？已保存的下载清单会保留。')||page!==onlinePage)return;
  }
  return markOnlineMatches({},'remove',false,{expected_selection_key:page.selection_key}).catch(fail);
});
function missingOnlineAreaFilter(page=onlinePage){
  if(!page?.filters)return false;
  const {geometry,analysis}=onlineScopeSupport(page),f=page.filters;
  return !geometry&&(f.min_coverage!=null||['intersects','touches','disjoint'].includes(f.relation))||
    !analysis&&(f.min_effective!=null||f.min_scene_rate!=null||(f.effective_status||'all')!=='all');
}
function onlineThresholdConflict(values={}){
  const status=values.effective_status;
  if(status==="scene_unknown"&&values.min_scene_rate!=null)
    return {field:"min_scene_rate",message:"查看整景成像率未知的影像时，请留空整景下限。填 0 也会排除未知。"};
  if(status==="unknown"&&values.min_effective!=null)
    return {field:"min_effective",message:"查看研究区覆盖未知的影像时，请留空研究区有效下限。填 0 也会排除未知。"};
  if(status==="zero"&&values.min_effective>0)
    return {field:"min_effective",message:"只看研究区有效覆盖为 0% 的影像时，下限应留空或填 0。"};
}
async function filterOnlineOnly(values){
  if(onlineBusy||!onlineSession)throw Error("列表正在更新，请稍后再试。");
  const epoch=onlineEpoch,filters=onlineMatchFilters(values);
  onlineBusy=true;onlineControls();
  try{
    await loadOnlinePage(false,0,true,{unknownReturn:null,filters,syncInputs:true});
    if(epoch!==onlineEpoch||onlinePage?.filters!==filters)throw Error("列表已变化，请重新核对筛选。");
    status("匹配 "+onlinePage.matched+" 景，保留原勾选 "+onlinePage.selected_count+" 景。");
  }finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
}
function openOnlineConditions(after){
  const picker=window.imagePicker,session=onlineSession,base=onlineBase();
  const choices=id=>Object.fromEntries([...$(id).options].filter(o=>!o.hidden).map(o=>[o.value,o.textContent]));
  const [sensor,...ranges]=picker.common,support=onlineScopeSupport(),initial=appliedMatchValues();
  // 旧检索若带有限制，须允许用户看见并撤下，不能经由隐藏控件悄悄放宽。
  const limits=resultThresholds.filter(([key])=>initial[key]!=null||(key==='min_coverage'?support.geometry:support.analysis));
  const hasAnalysis=support.analysis||initial.effective_status&&initial.effective_status!=='all';
  const fields=[['q','影像 ID 或产品 ID','search'],sensor,['relation',support.geometry?'轮廓关系':'足迹状态',choices('online-relation')],
    ...ranges,...limits.map(([key,,label])=>[key,label+' %','number',100]),
    ...(hasAnalysis?[['effective_status','有效区分析状态',choices('online-effective-status')]]:[]),
    ...onlineAngleFields(picker)];
  try{
    const total=onlinePage.total_loaded;
    picker.open({title:after?'按条件选择检索影像':'筛选与勾选影像',fields,initial,selected:onlinePage.selected_count,
      selectionKey:onlinePage.selection_key,valid:()=>session===onlineSession&&!onlineBusy,filterOnly:after?null:filterOnlineOnly,
      validate:onlineThresholdConflict,
      more:!limits.length&&!hasAnalysis?null:{label:'覆盖、分析状态和观测角度',names:['effective_status',...limits.map(([key])=>key),...onlineAngleFields(picker).map(([key])=>key)]},
      note:after?' 范围为已加载的 '+total+' 景，勾选后同步筛选列表。':
        '在全部 '+total+' 景中匹配所有条件。留空不限。「只筛选列表」保留原勾选，批量勾选会同时筛选列表。',
      preview:values=>api(base+'/selection','POST',{operation:'count',filters:onlineMatchFilters(values),include_keys:true}),
      apply:async(values,op,data)=>{
        if(!data.selection_key||!data.matched_key)throw Error("无法核对预览范围，请关闭后重新选择。");
        const report=await markOnlineMatches(values,op,true,{expected_matched:data.matched,
          expected_matched_key:data.matched_key,expected_selection_key:data.selection_key});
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
        p.stage==='fetch'&&p.source?(p.source==='shadowcam'?'ShadowCam':'NAC')+
          (p.time_batches?' 响应较慢，已按日期分批同步':' 正在同步目录')+' · 第 '+p.requests+' 批'+count+'，停止后可继续':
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
  const epoch=onlineEpoch,session=onlineSession,page=onlinePage;
  const active=()=>epoch===onlineEpoch&&session===onlineSession;
  if(page.selected_count&&!confirm('将本次勾选替换为新增的 '+page.added_count+' 景，并清除列表筛选。原检索和已有清单会保留。'))return;
  if(!active()||onlinePage!==page)return;
  onlineBusy=true;onlineControls();
  let report;
  try{
    report=await api(onlineBase()+'/additions','POST',{expected_selection_key:page.selection_key});
    if(!active())return;
    await loadOnlinePage(false,0,true,{filters:onlineMatchFilters({}),unknownReturn:null,order:'selected_desc',syncInputs:true});
    if(!active())return;
    if(report.selection_key!==onlinePage?.selection_key||report.selected_count!==onlinePage?.selected_count)
      return status('勾选已再次变化，请核对当前列表。',true);
    status('已仅勾选本次新增的 '+report.selected_count+' 景，置于列表前方。');
  }catch(error){
    if(!active())return;
    if(report)return onlineMessage('已勾选新增景，列表刷新失败。请重新打开本次检索。'+error.message);
    if(error.status===409)await loadOnlinePage().catch(()=>{});
    if(active())fail(error);
  }finally{if(active()){onlineBusy=false;onlineControls();}}
});
async function submitOnlineSearch(complete=false){
  if(!onlineIdle())return;
  clearQueryError();
  window.searchWorkspace?.open('query');
  let region;
  const draft=complete?null:readOnlineCriteria();
  const issue=invalidQueryDate(draft);
  if(issue==='range')return queryError('起始日期不能晚于结束日期。','online-end');
  if(!complete){
    for(const [key,id] of [['start_date','online-start'],['end_date','online-end']]){
      if(issue===key||$(id).validity?.badInput)return queryError('请填写有效的 UTC 日期，或清空该项。',id);
    }
  }
  if(!complete&&!draft.use_region&&!draft.query_bounds&&!draft.text.trim()&&!draft.start_date&&!draft.end_date&&!draft.max_resolution){
    queryError('不限区域时，请输入影像 ID 或关键词，也可填写日期或分辨率。','online-text');
    return;
  }
  try{if(!complete&&draft.use_region)region=currentSearchRegion();}
  catch(error){queryError(error.message,'online-region');return;}
  // 浏览器会将历史记录中无法表示的日期清空。不能悄悄放宽到不限日期。
  const previous=onlinePage?.criteria;
  if(complete&&invalidQueryDate(previous))return queryError('原记录日期无效，请核对日期后重新检索。','online-start');
  if(!complete&&['start_date','end_date'].some(k=>invalidCalendarDay(previous?.[k])&&!draft[k])&&
    !confirm('原记录中的日期无效。确认按当前条件检索，留空的日期不作限制？'))return;
  return runOnlineRequest(complete?'complete':'search',()=>complete?api(onlineBase()+'/complete','POST',{}):
    api(onlineBase(current.id,null),'POST',{...draft,max_resolution:draft.max_resolution?Number(draft.max_resolution):null,...(region?{region}:{})}),region);
}
async function runOnlineRequest(mode,request,region){
  const verify=mode==='verify',complete=mode==='complete';
  const submitted=JSON.stringify(readOnlineCriteria());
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
    if(region){
      submittedAreas.set(page.id,JSON.stringify(region));
      if(submittedAreas.size>12)submittedAreas.delete(submittedAreas.keys().next().value);
    }
    await loadOnlineHistory(page.id,true);
    if(epoch===onlineEpoch&&onlineSession===page.id&&mode==='search')queryBaseline=submitted;
    if(verify&&epoch===onlineEpoch){
      $('online-audit').scrollIntoView?.({block:'nearest'});
      const count=page.footprint_audit?.remaining??page.window_unknown??0;
      status('足迹核验结果已另存'+(count?'，'+count+' 景仍待核验':'')+'。原记录与清单可从历史检索查看。');
      return;
    }
    if(complete&&epoch===onlineEpoch)$('online-integrity').scrollIntoView?.({block:'nearest'});
    if(epoch===onlineEpoch)status(page.truncated?'结果不完整，已保存获取到的记录，可点击“补全本次检索”重试。':
      complete?'补全结果已另存，原清单可在历史检索中查看。':
      page.total_loaded===0?'本次检索没有找到影像，请调整检索条件后重试。':
      matchesDraftSearch(onlinePage)?'已记录本次检索。研究区尚未保存，可点「保存更改」用于选片。':
      '检索记录已保存。点击行查看足迹，勾选后可批量选择文件。');
  }catch(error){
    if(epoch!==onlineEpoch)return;
    if(verify){
      const message=ticket!==onlineTicket?'核验已保存，读取新记录失败。请从历史检索重新打开。'+error.message:
        error.message.includes('已停止')?'已停止足迹核验，保留原记录和勾选。':'足迹核验失败，原记录保留，可重试。'+error.message;
      onlineMessage(message,!error.message.includes('已停止'));
      return;
    }
    if(mode==='search'&&ticket===onlineTicket&&error.message.startsWith('SER 影像目录')){
      const message=error.message.replace(/重试。$/,'再点「检索影像」。');
      onlineMessage((onlinePage?'仍显示上次检索结果。':'')+message);
      $('online-status').scrollIntoView?.({block:'nearest'});
      return;
    }
    onlineMessage(error.message==='已停止本次检索'?('已停止检索。'+(onlinePage?'保留上次结果。':'')+'若目录同步未完成，请点击“管理影像目录 → 继续同步”，或用相同条件再次检索。'):
      (ticket===onlineTicket?(onlinePage?'检索失败，已保留上次结果。':'检索失败。'):'读取检索记录失败。')+error.message,error.message!=='已停止本次检索');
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
  $('online-history').value=onlineSession||'';
  onlineBusy=true;onlineControls();
  try{await openOnlineRecord(id,JSON.stringify(readOnlineCriteria()));}
  catch(error){if(epoch===onlineEpoch)onlineMessage((onlineSession===id?'清单读取失败。':'未切换检索，可重新选择。')+error.message);}
  finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
});
for(const id of ['online-relation','online-effective-status'])$(id).addEventListener('change',()=>refreshResultFilters());
$('online-order').addEventListener('change',()=>refreshResultFilters(true));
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
$('sq-threshold-unknown').addEventListener('click',toggleThresholdUnknown);
$('online-unknown-return').addEventListener('click',toggleThresholdUnknown);
$('online-empty-action').addEventListener('click',()=>{
  const conflict=!onlinePage?.unknownReturn&&onlineThresholdConflict(onlinePage?.filters);
  if(!onlineBusy&&!onlinePage?.unknownReturn&&missingOnlineAreaFilter()){
    const {geometry,analysis}=onlineScopeSupport();
    if(!geometry){
      $('online-coverage').value='';
      if(['intersects','touches','disjoint'].includes($('online-relation').value))$('online-relation').value='all';
    }
    if(!analysis){
      $('online-effective').value=$('online-scene-rate').value='';
      $('online-effective-status').value='all';
    }
    refreshResultFilters();
    return;
  }
  if(conflict&&!onlineBusy){
    $(resultThresholds.find(([key])=>key===conflict.field)[1]).value='';
    refreshResultFilters();
    return;
  }
  if(onlinePage?.unknownReturn||onlinePage?.excluded_by_threshold?.unknown)toggleThresholdUnknown();
  else if(onlinePage?.total_loaded)resetResultFilters();
  else {window.workbenchView?.revealMap?.();window.searchWorkspace?.open('query');$('online-text').focus();}
});
for(const [,id] of resultThresholds){
  $(id).addEventListener('input',updateFilterReset);
  $(id).addEventListener('change',()=>refreshResultFilters());
}
$('online-filter').addEventListener('input',event=>{
  updateFilterReset();
  // 候选替换期间可能短暂为空。仅在正常清空搜索框时刷新，保留其他筛选项和排序。
  if(!event?.isComposing&&!$('online-filter').value&&(!onlineBusy||onlineFilterRefresh)&&onlineSession)refreshResultFilters();
});
$('online-filter').addEventListener('keydown',event=>{
  if(event.isComposing)return;
  if(event.key==='Enter'){event.preventDefault();$('online-filter-apply').click();}
  if(event.key==='Escape'&&$('online-filter').value){
    event.preventDefault();event.stopPropagation();
    if(onlineBusy&&!onlineFilterRefresh)return;
    $('online-filter').value='';
    if(onlineSession)refreshResultFilters();
  }
});
$('online-filter-apply').addEventListener('click',()=>{
  if(!onlineFilterRefresh&&!onlineIdle())return;
  if(!onlineSession){onlineMessage('尚无检索结果，请先点击“检索影像”');return;}
  const invalid=resultThresholds.find(([,id])=>invalidThreshold($(id)));
  if(invalid){
    updateFilterReset();window.searchWorkspace?.open('filter');
    $(invalid[1]).focus();onlineMessage(invalid[2]+'应在 0 至 100 之间');return;
  }
  onlineMessage('正在筛选已加载结果…',false);refreshResultFilters();
});
$('online-prev').addEventListener('click',()=>{if(!onlineIdle())return;loadOnlinePage(false,Math.max(0,onlineOffset-50)).catch(fail);});
$('online-next').addEventListener('click',()=>{if(!onlineIdle()||!onlinePage?.has_more)return;loadOnlinePage(false,onlineOffset+50).catch(fail);});
$('online-select-page').addEventListener('click',()=>selectOnline((onlinePage?.items||[]).map(v=>v.id),true).catch(fail));
$('online-clear-page').addEventListener('click',()=>selectOnline((onlinePage?.items||[]).map(v=>v.id),false).catch(fail));
let onlineExportVisit=0;
$('online-export').addEventListener('click',async()=>{
  if(onlineBusy||!onlinePage?.selected_count)return;
  const task=current.id,session=onlineSession,epoch=onlineEpoch,visit=++onlineExportVisit;
  const key=onlinePage.selection_key;
  const active=()=>visit===onlineExportVisit&&current?.id===task&&onlineSession===session&&onlineEpoch===epoch;
  try{
    const csv=await api(`${onlineBase(task,session)}/export.csv?selection_key=${encodeURIComponent(key)}`);
    if(!active())return;
    if(onlineBusy||onlinePage?.selection_key!==key){status("勾选已变化或仍在更新，未导出旧清单。请核对后重新导出。");return;}
    const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'})),a=node('a');a.href=url;a.download='online-search.csv';document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);status('已生成勾选检索结果 CSV');
  }catch(error){
    if(!active())return;
    if(error.status!==409||onlineBusy||onlinePage?.selection_key!==key){fail(error);return;}
    onlineBusy=true;onlineControls();
    try{
      await loadOnlinePage();
      if(active())status("其他窗口已更新勾选，未生成清单。已刷新检索结果，请核对后重新导出。",true);
    }catch(refreshError){
      if(active())status("勾选已变化，未生成清单。刷新失败，请重新打开本次检索。"+refreshError.message,true);
    }finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
  }
});
