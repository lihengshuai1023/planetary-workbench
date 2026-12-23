"use strict";
let onlineSession=null,onlinePage=null,onlineOffset=0,onlineTicket=0,onlineBusy=false;
// openTask 先更新 current，再调用 clearOnline，因此单独记录表单归属。
let onlineOwner=null,onlineEpoch=0,previewId=null;
const onlineViews=new Map();
let onlineConditions={};
const relationLabels={intersects:'轮廓相交',touches:'仅边界触及',disjoint:'轮廓不相交',not_checked:'未检查'};
// 查询条件作用于服务端目录。表头及结果栏只作用于已冻结的检索记录，先排序再分页。
const resultColumns={selected:'勾选',product:'影像 ID',observed:'观测时间',resolution:'分辨率',
  incidence:'入射角',emission:'出射角',relation:'轮廓关系',coverage:'几何覆盖率',size:'估算大小',effective:'有效覆盖率'};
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
  return ['coverage','effective','selected','observed','relation'].includes(key)?'desc':'asc';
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
  $('online-coverage').value='';
  $('online-effective').value='';$('online-effective-status').value='all';
  $('online-relation').value='all';
}
function updateFilterReset(){
  const advanced=Object.keys(onlineConditions).length;
  $('online-conditions').textContent=advanced?'按条件选择 · '+advanced:'按条件选择';
  if(advanced)$('online-conditions').dataset.active='1';else delete $('online-conditions').dataset.active;
  const coverage=$('online-coverage');
  $('online-filter-reset').disabled=onlineBusy||!onlineSession||
    (!advanced&&!$('online-filter').value&&!coverage.value&&!coverage.validity?.badInput&&$('online-relation').value==='all'&&
     !$('online-effective').value&&($('online-effective-status').value||'all')==='all');
}
function resetResultFilters(){
  if(onlineBusy||!onlineSession)return;
  clearResultFilters();
  $('online-filter').focus();
  refreshResultFilters();
}
function onlineMessage(message){$('online-status').textContent=message;status(message);}
function onlineIdle(){if(!onlineBusy)return true;onlineMessage('正在检索或保存选择，请稍候');return false;}
function onlineControls(){
  const items=onlinePage?.items||[];
  window.effectiveUI?.controls();
  $('online-effective').disabled=$('online-effective-status').disabled=onlineBusy||!onlineSession;
  $('online-complete').hidden=onlineBusy||!onlinePage?.truncated;
  $('batch-open').disabled=onlineBusy||downloadBusy||!downloadCart||!onlinePage?.selected_count;
  $('batch-open').textContent='保存至下载清单'+(onlinePage?.selected_count?`（${onlinePage.selected_count} 景）`:'');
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
  $('online-prev').disabled=onlineBusy||onlineOffset===0;$('online-next').disabled=onlineBusy||!onlinePage?.has_more;
}

function onlineBase(task=current?.id,search=onlineSession){return `tasks/${task}/searches${search?'/'+search:''}`;}
function readOnlineCriteria(){
  return {source:$('online-source').value,text:$('online-text').value,use_region:$('online-region').checked,
    start_date:$('online-start').value,end_date:$('online-end').value,
    max_resolution:$('online-resolution').value,
    ...($('online-region').checked&&$('online-rim').value?{rim_m:Number($('online-rim').value)}:{})};
}
function updateDateHints(){
  for(const field of [$('online-start'),$('online-end')])field.dataset.empty=String(!field.value);
}
for(const field of [$('online-start'),$('online-end')])field.addEventListener('input',updateDateHints);
function fillOnlineCriteria(c={}){
  $('online-rim').value=c.rim_m??'';
  $('online-source').value=c.source||'shadowcam';$('online-text').value=c.text||'';
  $('online-region').checked=c.use_region??(current.region!==null);
  $('online-region').dataset.automatic=String(c.use_region===undefined);
  $('online-start').value=c.start_date||'';$('online-end').value=c.end_date||'';$('online-resolution').value=c.max_resolution??'';
  updateDateHints();
}
$('online-region').addEventListener('change',()=>{$('online-region').dataset.automatic='false';});
function updateOnlineRevision(revision){
  if(!onlinePage)return;
  onlinePage.current_revision=revision;
  $('online-summary').title='检索时的任务版本 '+onlinePage.revision;
  $('online-summary').classList.toggle('historical',onlinePage.revision!==revision);
}
function resetOnlineResults(){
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
    const coverage=$('online-coverage');
    onlineViews.set(onlineOwner,{session:onlineSession,draft:readOnlineCriteria(),
      filter:$('online-filter').value,relation:$('online-relation').value,order:$('online-order').value,
      effective:$('online-effective').value,analysis:$('online-effective-status').value,conditions:onlineConditions,
      coverage:coverage.validity?.valid===false?'':coverage.value,offset:onlineOffset,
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
      const option=node('option',`${new Date(row.created_at).toLocaleString('zh-CN')} · 版本 ${row.revision}`);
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
      $('online-order').value=view.order;$('online-coverage').value=view.coverage;
      $('online-effective').value=view.effective||'';$('online-effective-status').value=view.analysis||'all';
      $('download-target').value=view.target;
    }
    // 检索请求期间用户仍可编辑下一次查询的条件。
    await Promise.all([loadOnlinePage(!restore&&!preferred,restore?view.offset:0),loadDownloadPreparation(restore?view.manifest:null)]);
  }finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
}
function previewOnlineFootprint(item,row){
  if(!item.footprint||onlineBusy)return;
  try{
    window.workbenchView?.revealMap?.();
    editor?.fitSearch(item.footprint);
    window.workbenchView?.previewFootprint(item);
  }catch(error){fail(error);return;}
  previewId=item.id;
  for(const result of $('online-results').children)result.classList.toggle('is-preview',result===row);
  status('已查看源足迹，未改变勾选和研究区');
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
  const coverage=$('online-coverage');
  if(coverage.validity?.badInput||coverage.value!==''&&(!Number.isFinite(Number(coverage.value))||Number(coverage.value)<0||Number(coverage.value)>100)){
    onlineMessage('最低研究区覆盖率应在 0 至 100 之间');return;
  }
  let page;
  try{
    const advanced=Object.keys(onlineConditions).length?'&conditions='+encodeURIComponent(JSON.stringify(onlineConditions)):'';
    page=await api(`${onlineBase(task,session)}?offset=${requestedOffset}&q=${encodeURIComponent($('online-filter').value)}&relation=${$('online-relation').value}&order=${$('online-order').value}&min_coverage=${encodeURIComponent(coverage.value)}${$('online-effective').value?'&min_effective='+encodeURIComponent($('online-effective').value):''}${$('online-effective-status').value&&$('online-effective-status').value!=='all'?'&effective_status='+$('online-effective-status').value:''}${advanced}`);
  }catch(error){if(ticket===onlineTicket)throw error;return;}
  if(current?.id!==task||session!==onlineSession||ticket!==onlineTicket)return;
  if(requestedOffset&&requestedOffset>=page.matched)return loadOnlinePage(restoreCriteria,0);
  if(previewId&&!page.items.some(item=>item.id===previewId)){
    previewId=null;window.workbenchView?.previewFootprint(null);
  }
  const table=$('online-results'),wrapper=table.closest('.table-wrap');
  const scrollTop=!resetScroll&&onlineOffset===page.offset?wrapper?.scrollTop:0;
  onlinePage=page;onlineOffset=page.offset;table.replaceChildren();editor?.setSearch(page.footprints);
  window.workbenchView?.searchLoaded?.();
  const c=page.criteria;
  if(restoreCriteria)fillOnlineCriteria(c);
  const scope=c.use_region?(page.region_source==='request_snapshot'?'本次区域快照':'任务保存区域'):'不限区域';
  const conditions=[c.source==='combined'?'NAC ＋ ShadowCam':c.source==='shadowcam'?'ShadowCam':'LROC NAC',scope,c.rim_m&&('外扩 '+c.rim_m+' m'),c.text,
    (c.start_date||c.end_date)&&`${c.start_date||'不限'} 至 ${c.end_date||'不限'}`,
    c.max_resolution&&`≤ ${c.max_resolution} m/px`];
  $('online-status').textContent=conditions.filter(Boolean).join(' · ');
  updateOnlineRevision(Math.max(current.revision||0,page.current_revision));
  for(const item of page.items){
    const row=node('tr'),check=node('input');check.type='checkbox';check.checked=item.selected;
    row.classList.toggle('is-selected',item.selected);row.classList.toggle('is-preview',previewId===item.id);
    const imageId=item.scene_id||item.product_id;
    check.setAttribute('aria-label',`选择 ${imageId}`);
    check.title='上下键移动，空格勾选'+(item.footprint?'，回车查看足迹':'');
    check.addEventListener('keydown',event=>{
      if(onlineBusy||event.isComposing||event.altKey||event.ctrlKey||event.metaKey||event.shiftKey)return;
      if(event.key==='Enter'&&item.footprint){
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
    if(item.source_url){
      const link=node('a',imageId);link.href=item.source_url;link.target='_blank';link.rel='noopener noreferrer';
      link.title='打开官方产品页';product.append(link);
    }else product.append(node('strong',imageId));
    if(c.source==='combined')product.append(node('small',item.instrument));
    if(!item.footprint)product.append(node('small','暂无可用足迹'));
    const detail=node('button','元数据');detail.dataset.action='metadata';detail.addEventListener('click',async()=>{
      const epoch=onlineEpoch;
      try{const data=await api(`${onlineBase()}/detail?id=${encodeURIComponent(item.id)}`);if(epoch!==onlineEpoch)return;
        $('product-summary').replaceChildren(node('strong',imageId),
          node('p',`${item.mission} / ${item.instrument} · ${item.observed_at||'观测时间未知'}`),
          node('p','在线检索元数据，科学质量未评估。可在已保存的清单中核对本地文件。'));
        $('product-detail').textContent=JSON.stringify(data,null,2);$('product-dialog').showModal();
      }catch(error){if(epoch===onlineEpoch)fail(error);}
    });
    const action=node('td');action.append(detail);
    const files=node('button','选择下载产品');files.dataset.action='files';
    files.addEventListener('click',()=>openFileCatalog(item));action.append(files);
    if(item.footprint){
      const locate=node('button','查看足迹');locate.dataset.action='preview';
      locate.addEventListener('click',()=>previewOnlineFootprint(item,row));action.append(locate);
      row.classList.add('has-footprint');
      row.addEventListener('click',event=>{
        if(!event.target.closest('button, a, input')&&event.target!==choice)previewOnlineFootprint(item,row);
      });
    }
    const relation=node('td',relationLabels[item.region_relation?.status||'not_checked']);
    const percent=item.region_relation?.coverage_percent;
    if(Number.isFinite(percent)){
      const display=percent>0&&percent<0.01?'< 0.01':percent>99.99&&percent<100?'> 99.99':percent.toFixed(2);
      relation.append(node('strong',display+'%','coverage-value'));
    }
    relation.title=item.region_relation?.detail||page.spatial_review?.notice||'未检查';
    const observed=node('td',String(item.observed_at||'—').replace('T',' ').replace(/(?:\.\d+)?(?:Z|\+00(?::?00)?)$/,''));
    observed.title=item.observed_at||'未知';
    const angle=value=>Number.isFinite(value)?value+'°':'—';
    const angles=node('td',`入 ${angle(item.incidence_deg)} / 出 ${angle(item.emission_deg)}`);
    const resolution=node('td',item.resolution_m==null?'—':Number(item.resolution_m.toPrecision(5))+' m/px');
    if(item.resolution_m!=null)resolution.title=item.resolution_m+' m/px';
    const valid=node('td');
    window.effectiveUI?.cell(item,valid);
    row.append(choice,product,observed,resolution,angles,relation,onlineSizeCell(item),valid,action);
    table.append(row);
  }
  if(wrapper)wrapper.scrollTop=scrollTop;
  const pagination=page.matched>50?` · ${Math.floor(page.offset/50)+1} / ${Math.ceil(page.matched/50)} 页`:'';
  const quantity=page.matched===page.total_loaded?`共 ${page.total_loaded} 景`:`筛选 ${page.matched} / ${page.total_loaded} 景`;
  $('online-summary').textContent=`${quantity} · 累计勾选 ${page.selected_count} 景${pagination}`;
  if(c.source==='lroc_nac'||page.batch_count||page.truncated){
    if(page.batch_count)$('online-status').textContent+=` · ${page.batch_count} 批合并去重`;
    const amount=page.truncated&&page.total_reported!=null?`${page.received} / ${page.total_reported}`:page.received;
    $('online-status').textContent+=` · 已加载 ${amount} 条产品记录，共 ${page.total_loaded} 景`;
    if(c.product_type)$('online-status').textContent+=' · 此历史记录曾限定产品类型';
  }
  $('online-status').classList.toggle('incomplete',!!page.truncated);
  if(page.truncated)$('online-status').textContent+=' · 结果不完整。'+(page.batch_issue||'此历史检索曾被截断。');
  if(!page.total_loaded)$('online-status').textContent+=' · 暂无匹配产品，可放宽检索条件';
  const review=page.spatial_review,counts=review?.counts;
  const area=review?.study_area_m2?`${review.pole==='south'?'南极':review.pole==='north'?'北极':'跨缝'}研究区约 ${(review.study_area_m2/1e6).toLocaleString('zh-CN',{maximumSignificantDigits:6})} km²`:
    c.use_region?'按检索区域快照复核，极区与跨缝区域可估算覆盖率':'没有区域快照，无法估算覆盖率';
  $('online-method').textContent=area+(counts?` · 相交 ${counts.intersects} · 触及 ${counts.touches} · 不交 ${counts.disjoint} · 未检查 ${counts.not_checked}`:'');
  $('online-method').title=(review?.notice||'')+' 设置最低覆盖率会排除未检查项。勾选足迹最多显示 200 幅，质量未评估。';
  onlineControls();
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
  for(const [key,id] of [['min_coverage','online-coverage'],['min_effective','online-effective']]){
    const field=$(id);
    if(field.validity&&!field.validity.valid)throw Error('覆盖率应在 0 至 100 之间');
    if(field.value!=='')values[key]=Number(field.value);
  }
  return values;
}
function onlineMatchFilters({q='',relation='all',min_coverage,min_effective,effective_status='all',...conditions}){
  return {q,relation,min_coverage,min_effective,effective_status,conditions};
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
      $('online-coverage').value=filters.min_coverage??'';$('online-effective').value=filters.min_effective??'';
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
    ['relation','轮廓关系',choices('online-relation')],['min_coverage','最低几何覆盖率 %','number',100],
    ['min_effective','最低有效覆盖率 %','number',100],['effective_status','有效区分析状态',choices('online-effective-status')],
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
      const count=p.total!=null?` · 已获取 ${p.received||0} / ${p.total} 条产品记录`:'';
      $('online-status').textContent=stop.disabled?'正在停止，等待当前请求结束…':
        p.stage==='save'?'正在保存检索结果…':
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
$('online-complete').addEventListener('click',()=>submitOnlineSearch(true).catch(fail));
async function submitOnlineSearch(complete=false){
  if(!onlineIdle())return;
  let region;
  try{if(!complete&&$('online-region').checked)region=currentSearchRegion();}
  catch(error){onlineMessage(error.message);return;}
  const task=current.id,epoch=onlineEpoch;onlineBusy=true;onlineControls();
  $('online-stop').disabled=false;
  $('online-status').classList.remove('incomplete');
  $('online-status').textContent='正在查询 SER 月球观测元数据…';
  const ticket=++onlineTicket;
  setTimeout(()=>watchSearch(task,ticket),650);
  try{
    const draft=readOnlineCriteria();
    const page=complete?await api(onlineBase()+'/complete','POST',{}):
      await api(onlineBase(task,null),'POST',{...draft,max_resolution:draft.max_resolution?Number(draft.max_resolution):null,...(region?{region}:{})});
    if(current?.id!==task||ticket!==onlineTicket)return;
    await loadOnlineHistory(page.id);
    if(epoch===onlineEpoch)status(page.truncated?'结果不完整，已保存获取到的记录，可点击“补全本次检索”重试。':
      complete?'补全结果已另存，原清单可在历史检索中查看。':'检索记录已保存。点击行查看足迹，勾选后可批量选择文件。');
  }catch(error){
    if(epoch!==onlineEpoch)return;
    onlineMessage(error.message==='已停止本次检索'?'已停止检索，保留上次结果。':
      (ticket===onlineTicket?'检索失败，已保留上次结果。':'读取检索记录失败。')+error.message);
  }finally{if(epoch===onlineEpoch){$('online-stop').hidden=true;onlineBusy=false;onlineControls();}}
}
$('online-form').addEventListener('submit',event=>{event.preventDefault();submitOnlineSearch().catch(fail);});
$('search-current-region').addEventListener('click',()=>{
  window.workbenchView?.show('online-search-panel');
  if(!$('has-region').checked){
    $('online-region').checked=false;
    $('online-text').focus();
    status('未限定区域，可按影像 ID、日期或分辨率检索');
    return;
  }
  $('online-region').checked=true;submitOnlineSearch().catch(fail);
});
$('online-history').addEventListener('change',async()=>{
  if(!onlineIdle()){$('online-history').value=onlineSession||'';return;}
  const id=$('online-history').value,epoch=++onlineEpoch;
  resetOnlineResults();onlineSession=id;onlineBusy=true;onlineControls();
  try{await Promise.all([loadOnlinePage(true),loadDownloadPreparation()]);}
  catch(error){if(epoch===onlineEpoch)onlineMessage(error.message);}
  finally{if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}}
});
for(const id of ['online-relation','online-order','online-coverage'])$(id).addEventListener('change',refreshResultFilters);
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
  else {window.workbenchView?.revealMap?.();$('online-text').focus();}
});
$('online-coverage').addEventListener('input',updateFilterReset);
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
