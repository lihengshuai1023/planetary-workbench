"use strict";
// 批次属于任务，即使切换检索或更改文件选择也不丢失进度。
let transferTicket=0, transferTimer=null, transferJob=null, transferBusy=false, transferPlan=null;
const transferLabels={
  queued:'等待启动',pending:'等待',running:'执行中',checking:'核对内容',downloading:'下载中',
  publishing:'保存中',completed:'已完成',failed:'失败',paused:'已暂停',cancelled:'已取消',interrupted:'已中断'
};
const verificationLabels={
  not_checked:'待核对',size_local_sha256:'大小与本地 SHA-256',pds4_md5:'配套 XML 的 MD5 通过',
  http_sha256:'来源 SHA-256 通过',history_sha256:'与历史下载的 SHA-256 一致',failed:'未通过'
};
const isTransferring=job=>['running','queued'].includes(job.status);
const canIndex=file=>!file.display_only&&['raw','calibrated','map_projected'].includes(file.role);
const reuseSummary=job=>job.reused_count?` · 复用 ${job.reused_count} 个`:'';

function humanBytes(value){
  if(!Number.isFinite(value)||value<0)return '未知';
  // 在线归档、清单和后台下载均用十进制单位，核验仍使用精确字节数。
  const units=['B','kB','MB','GB'];
  let scale=0;
  while(value>=1000&&scale<units.length-1){value/=1000;scale++;}
  return value.toLocaleString('zh-CN',{maximumFractionDigits:scale?2:0})+' '+units[scale];
}
function downloadSizeText(file){
  const bytes=file.bytes??file.total_bytes;
  return bytes==null&&file.estimated_bytes?'约 '+humanBytes(file.estimated_bytes):humanBytes(bytes);
}
function downloadSizeSummary({known_bytes,unknown_size_count,file_count,files=[]}){
  if(!unknown_size_count)return '合计 '+humanBytes(known_bytes);
  const estimated=files.filter(f=>f.bytes==null&&f.total_bytes==null&&f.estimated_bytes>0);
  if(estimated.length){
    const subtotal=estimated.reduce((sum,f)=>sum+f.estimated_bytes,known_bytes);
    const missing=unknown_size_count-estimated.length;
    return (missing?'小计约 ':'合计约 ')+humanBytes(subtotal)+(missing?' · 另有 '+missing+' 个文件大小未知':'');
  }
  // 全部未知时不能显示“已知 0 B”，也不能把部分已知的大小当成总量。
  const prefix=unknown_size_count===file_count?'':'已知 '+humanBytes(known_bytes)+' · ';
  return prefix+unknown_size_count+' 个文件大小未知';
}
function selectionSizeSummary(files){
  let known=0,unknown=0;
  for(const file of files){
    if(Number.isFinite(file.bytes)&&file.bytes>=0)known+=file.bytes;
    else unknown++;
  }
  return downloadSizeSummary({known_bytes:known,unknown_size_count:unknown,file_count:files.length,files});
}
function downloadSizeCell(file,cell=node('td')){
  cell.textContent=downloadSizeText(file);
  cell.title=Number.isFinite(file.bytes)?file.bytes.toLocaleString('zh-CN')+' 字节':
    file.estimated_bytes?'按影像像元估算，实际大小以归档返回值为准':'';
  return cell;
}
function transferUrl(task,id=null){return `tasks/${task}/downloads${id?'/'+id:''}`;}
function transferMessage(message,error=false){
  $('transfer-message').textContent=message;
  $('transfer-message').classList.toggle('error',error);
}
function resetTransfers(){
  ++transferTicket;clearTimeout(transferTimer);transferJob=null;transferBusy=false;transferPlan=null;
  $('transfer-history').replaceChildren();$('transfer-history').disabled=true;
  $('transfer-body').hidden=true;
  transferMessage('从已保存清单开始下载。关闭窗口后下载会继续。');
}
// 文件选择和远端检查都会递增 revision，已生成的清单仍保留原快照。
function manifestDifference(manifest){
  if(!downloadCart?.file_count)return '当前未选文件';
  if(manifest.revision!==downloadCart.revision)return '当前文件选择或大小信息已变更';
  // 同一批文件可为多个目录另存快照。切换历史时不能把最新清单的目录带过去。
  if($('download-history').children[0]?.value!==manifest.id)return '已选择较早保存的清单';
  return '';
}
function renderManifestStatus(){
  const manifest=downloadManifest,difference=manifest&&manifestDifference(manifest);
  const summary=$('saved-manifest-summary'),open=$('transfer-open');
  open.disabled=downloadBusy||!manifest;
  open.textContent=difference?'从历史清单下载…':'确认下载文件…';
  open.classList.toggle('primary',!!manifest&&!difference);
  $('download-save').classList.toggle('primary',!!downloadCart?.file_count&&(!manifest||!!difference));
  summary.classList.toggle('warning',!!difference);
  if(!manifest){
    summary.textContent=downloadCart?.file_count?'生成清单后，可核对本地文件或确认下载':'尚无已保存的清单';
    return;
  }
  const prefix=difference?`${difference}。${downloadCart?.file_count?'如需下载当前选择，请生成新清单。':''}历史清单`:'已保存清单';
  const note=!difference&&(manifest.target_directory||'')!==$('download-target').value.trim()?
    ' · 目标目录已变更，本次下载使用上方设置，原清单不变。':'';
  summary.textContent=`${prefix} ${manifest.id.slice(0,8)} · ${manifest.file_count} 个文件 · ${downloadSizeSummary(manifest)} · 任务版本 ${manifest.task_revision}${note}`;
}
function manifestReady(manifest){
  renderManifestStatus();
  showLocalManifest(manifest);
}
function updateTransferSelection(){
  if(!transferPlan)return;
  const chosen=new Set([...document.querySelectorAll('#transfer-choices input:checked')].map(el=>el.value));
  const files=transferPlan.files.filter(f=>chosen.has(f.id));
  const missing=files.filter(f=>f.label_id&&!chosen.has(f.label_id));
  $('transfer-selection').textContent=`已选 ${files.length} / ${transferPlan.files.length} 个 · ${selectionSizeSummary(files)}${missing.length?' · '+missing.length+' 个文件未选配套标签':''}`;
  $('transfer-start').disabled=!files.length||transferBusy;
}
$('transfer-open').addEventListener('click',()=>{
  if(transferBusy||downloadBusy||!downloadManifest||downloadManifest.search_id!==onlineSession||downloadManifest.task_id!==current?.id)return;
  transferPlan=downloadManifest;
  const difference=manifestDifference(transferPlan);
  $('transfer-target').value=difference?(transferPlan.target_directory||''):$('download-target').value.trim();
  const prefix=difference?`${difference}。请重新勾选要下载的文件。历史清单`:'已保存清单';
  $('transfer-plan').textContent=`${prefix} ${transferPlan.id.slice(0,8)} · ${new Date(transferPlan.created_at).toLocaleString('zh-CN')} · ${transferPlan.file_count} 个文件`;
  $('transfer-plan').classList.toggle('warning',!!difference);
  $('transfer-error').textContent='';$('transfer-choices').replaceChildren();
  let hasLinks=false;
  for(const f of transferPlan.files){
    const tr=node('tr'),td=node('td'),box=node('input'),link=localLink(f.id);
    box.type='checkbox';box.checked=!difference;box.value=f.id;box.setAttribute('aria-label','下载 '+f.filename);
    box.dataset.linked=String(!!link);if(link)hasLinks=true;
    td.append(box);
    const where=node('td',link?'已关联，未复核':'无已保存关联');where.title=link?.path||'';
    tr.append(td,node('td',f.filename+' · '+fileRoles[f.role]),downloadSizeCell(f),where);
    $('transfer-choices').append(tr);
  }
  $('transfer-unlinked').disabled=!hasLinks;
  updateTransferSelection();$('transfer-dialog').showModal();
});
$('transfer-choices').addEventListener('change',updateTransferSelection);
$('transfer-conditions').addEventListener('click',()=>{
  if(transferPlan&&!transferBusy)chooseDownloadFiles('按条件选择本次下载文件',transferPlan.files,
    [...document.querySelectorAll('#transfer-choices input')],updateTransferSelection);
});
for(const op of ['all','none','unlinked'])$('transfer-'+op).addEventListener('click',()=>{
  for(const box of document.querySelectorAll('#transfer-choices input')){
    if(op==='unlinked'){if(box.dataset.linked==='true')box.checked=false;}
    else box.checked=op==='all';
  }
  updateTransferSelection();
});
$('transfer-form').addEventListener('submit',async event=>{
  event.preventDefault();
  if(!transferPlan||transferBusy||transferPlan.id!==downloadManifest?.id||current?.id!==transferPlan.task_id)return;
  $('transfer-start').disabled=true;transferBusy=true;$('transfer-error').textContent='';
  const task=current.id,plan=transferPlan,opened=taskTicket;
  try{
    const ids=[...document.querySelectorAll('#transfer-choices input:checked')].map(el=>el.value);
    const job=await api(transferUrl(task),'POST',{search_id:plan.search_id,manifest_id:plan.id,
      target_directory:$('transfer-target').value.trim(),file_ids:ids});
    if(task!==current?.id||opened!==taskTicket)return;
    $('transfer-dialog').close();
    window.workbenchView?.show('transfer-panel');
    await refreshTransfers(job.id);
  }catch(error){
    if(task===current?.id&&opened===taskTicket){$('transfer-error').textContent=error.message;transferMessage(error.message,true);}
  }finally{if(opened===taskTicket){transferBusy=false;updateTransferSelection();}}
});

function renderTransfer(job){
  transferJob=job;
  $('transfer-body').hidden=false;
  const running=isTransferring(job),verify=job.mode==='verify';
  const state=job.request?(job.request==='pause'?'正在暂停':'正在取消'):transferLabels[job.status];
  const phase=verify?'离线复核':'下载';
  const progress=job.unknown_size_count?job.completed_count/job.file_count:
    (job.known_bytes?job.downloaded_bytes/job.known_bytes:0);
  const done=job.completed_count;
  $('transfer-state').textContent=`${phase} · ${state} · ${done} / ${job.file_count} 个文件通过${reuseSummary(job)}${job.failed_count?' · '+job.failed_count+' 个失败':''}`;
  $('transfer-state').dataset.status=job.status;
  // 进度包含目标目录中已通过核对的内容，不能用它统计网络流量。
  const amount=humanBytes(job.downloaded_bytes);
  $('transfer-amount').textContent=job.unknown_size_count?
    `文件进度 ${amount} · ${downloadSizeSummary(job)}`:`文件进度 ${amount} / ${humanBytes(job.known_bytes)}`;
  if(verify&&running)$('transfer-meter').removeAttribute('value');
  else $('transfer-meter').value=Math.min(1,progress);
  $('transfer-path').textContent=`目标目录  ${job.target_directory} · 清单 ${job.manifest_id.slice(0,8)} · 第 ${job.attempts} 次执行`;
  let message='已保留完成的文件及断点，继续时会先核对本地内容。';
  if(running)message=verify?'正在从磁盘重新计算摘要，不访问网络。':'正在逐项核对目标目录，已核实的文件会自动跳过下载。关闭窗口后仍会继续。';
  if(job.status==='completed'){
    message='批次已完成，可查看各文件的校验依据。';
    if(!verify&&job.reused_count){
      const reusedBytes=job.files.reduce((sum,f)=>sum+(f.reused?f.total_bytes:0),0);
      message=`目标目录中的 ${job.reused_count} 个文件已通过核对，共 ${humanBytes(reusedBytes)}，已跳过重复下载。`;
    }
  }
  if(job.request)message='正在保存进度，网络请求返回后停止。';
  const plan=job.stereo_plan, resume=$("transfer-stereo");
  resume.hidden=!plan;
  if(plan){
    resume.textContent=plan.pending.length?"复核组片与缺项":"继续批量 DEM 生产";
    resume.onclick=()=>{
      if(transferJob===job&&current?.id===job.task_id)window.selectionUI.resumeStereo(job.manifest_id);
    };
    message+=" · 方案 v"+plan.version+" · 主对 "+plan.primary+" · 备用 "+plan.backups+" · 已关联 "+plan.linked+" 景"+
      (plan.pending.length?" · 待核对 "+plan.pending.length+" 景。请复核缺项，必要时重新登记已下载影像。":" · 可继续批量处理");
  }
  transferMessage(job.error&&plan?job.error+" "+message:job.error||message,!!job.error);
  const canContinue=['paused','interrupted','cancelled'].includes(job.status);
  const byId=new Map(job.files.map(file=>[file.id,file]));
  const ready=job.files.filter(file=>canIndex(file)&&file.status==='completed'&&
    (!byId.has(file.label_id)||byId.get(file.label_id).status==='completed'));
  const enabled={pause:running&&!job.request,resume:canContinue,retry:job.status==='failed',
    cancel:(running||job.status==='paused')&&!job.request,verify:job.status==='completed',
    import:ready.length>0};
  for(const button of document.querySelectorAll('#transfer-actions [data-action]')){
    button.hidden=!enabled[button.dataset.action];button.disabled=false;
    if(button.dataset.action==='import')button.textContent=job.status==='completed'?'登记影像到本地输入':'先登记已核验影像（'+ready.length+'）';
    if(button.dataset.action==='cancel')button.textContent='取消'+phase;
    if(button.dataset.action==='retry')button.textContent=verify?'重新复核':'重试失败文件';
  }
  const fragment=document.createDocumentFragment();
  for(const f of job.files){
    const tr=node('tr'),title=node('td',f.filename),stateCell=node('td',transferLabels[f.status]||f.status);
    const size=node('td',humanBytes(f.downloaded_bytes)+' / '+downloadSizeText(f));
    if(Number.isFinite(f.total_bytes))size.title=f.total_bytes.toLocaleString('zh-CN')+' 字节';
    const check=node('td',verificationLabels[f.verification]||'未检查');
    if(f.sha256){
      const more=node('details');more.append(node('summary','查看摘要'),node('code','SHA-256  '+f.sha256));
      if(f.label_md5)more.append(node('code','MD5  '+f.label_md5));
      if(f.alternate)more.append(node('code',f.alternate.lid+'::'+f.alternate.version),
        node('code','NASA PDS 标签 SHA-256  '+f.alternate.label_sha256));
      check.append(more);
    }
    title.append(node('small',fileRoles[f.role]+(f.display_only?' · 仅显示用途':'')));
    title.title=f.relative_path;
    if(f.reused&&f.status==='completed'){
      stateCell.textContent=verify?'复核通过':'已复用';
      stateCell.append(node('small',verify?'下载时已复用':'跳过重复下载'));
    }else if(f.resumed_bytes)size.append(node('small','断点续传 '+humanBytes(f.resumed_bytes)));
    if(f.connection_retries)size.append(node('small','请求重试 '+f.connection_retries+' 次'));
    if(f.alternate){
      const proof=f.alternate,ok=f.status==='completed'&&f.verification==='pds4_md5';
      stateCell.append(node('small','NASA PDS · '+proof.product+' · '+proof.product_version));
      if(ok)check.append(node('small','已核对同卷影像、级别和内嵌版本'));
    }else if(f.alternate_attempt)stateCell.append(node('small','原归档不可达，尝试核对 NASA PDS'));
    if(f.error)stateCell.append(node('small',f.error,'error'));
    if(job.status!=='completed'&&ready.includes(f))stateCell.append(node('small','可先登记'));
    tr.append(title,size,stateCell,check);fragment.append(tr);
  }
  $('transfer-files').replaceChildren(fragment);
}
async function refreshTransfers(preferred=transferJob?.id){
  const task=current?.id,ticket=++transferTicket;
  clearTimeout(transferTimer);
  if(preferred&&preferred!==transferJob?.id){
    transferJob=null;$('transfer-body').hidden=true;transferMessage('正在读取下载批次…');
  }
  const valid=()=>current?.id===task&&ticket===transferTicket;
  if(!task)return;
  try{
    const list=await api(transferUrl(task)+"?overview=1");
    if(!valid())return;
    const select=$('transfer-history');
    const jobId=list.some(v=>v.id===preferred)?preferred:list[0]?.id;
    select.replaceChildren();
    for(const job of list){
      const summary=job.file_count==null?job.target_directory:`${job.completed_count} / ${job.file_count} 个文件${reuseSummary(job)}`;
      const option=node('option',`${new Date(job.created_at).toLocaleString('zh-CN')} · ${transferLabels[job.status]} · ${summary}`);
      option.title=job.target_directory;
      option.value=job.id;select.append(option);
    }
    select.disabled=!jobId;
    if(!jobId){resetTransfers();return;}
    select.value=jobId;
    if(transferJob?.id!==jobId){transferJob=null;$('transfer-body').hidden=true;}
    const job=await api(transferUrl(task,jobId));
    if(!valid())return;
    renderTransfer(job);
    if(list.some(isTransferring)||isTransferring(job))transferTimer=setTimeout(()=>refreshTransfers(jobId),1250);
  }catch(error){
    if(valid()){
      transferMessage('刷新下载进度失败，稍后重试。'+error.message,true);
      transferTimer=setTimeout(()=>refreshTransfers(preferred),5000);
    }
  }
}
$('transfer-history').addEventListener('change',()=>refreshTransfers($('transfer-history').value));
$('transfer-refresh').addEventListener('click',()=>refreshTransfers());
for(const button of document.querySelectorAll('#transfer-actions [data-action]')){
  button.addEventListener('click',async()=>{
    if(transferBusy||!transferJob||transferJob.task_id!==current?.id||$('transfer-history').value!==transferJob.id)return;
    const {id,task_id:task}=transferJob,action=button.dataset.action,opened=taskTicket;
    if(action==='cancel'&&!confirm('取消当前批次？已下载文件和断点会保留。'))return;
    clearTimeout(transferTimer);++transferTicket;transferBusy=true;button.disabled=true;
    try{
      const result=await api(transferUrl(task,id)+'/'+action,'POST',{});
      if(task!==current?.id||opened!==taskTicket||id!==transferJob?.id)return;
      if(action==='import'){
        await refreshImportedCatalog(result);
        if(task===current?.id&&id===transferJob?.id)reportIndexResult(result,transferMessage);
      }else await refreshTransfers(id);
    }catch(error){if(task===current?.id&&id===transferJob?.id)transferMessage(error.message,true);}
    finally{
      if(opened===taskTicket){
        transferBusy=false;button.disabled=false;
        if(transferJob&&isTransferring(transferJob)&&id===transferJob.id){
          clearTimeout(transferTimer);transferTimer=setTimeout(()=>refreshTransfers(id),1250);
        }
      }
    }
  });
}
async function refreshImportedCatalog(result){
  if(result.linked){$('catalog-search').value='';catalogOffset=0;}
  await loadCatalog();
}
function reportIndexResult(result,show){
  const warning=result.errors.length?'，问题 '+result.errors.join('、'):'';
  const text=`新增任务引用 ${result.linked} 个，已有引用保留原勾选状态，新引用默认不勾选${warning}`;
  const skip=result.skipped_groups?'，暂留 '+result.skipped_groups+' 组 · '+result.skip_reasons[0]:'';
  if(result.linked&&!warning&&!result.partial_batch&&!skip)window.workbenchView?.show('input-panel');
  show(text+skip,!!warning);status(text+skip);
}
$('transfer-report').addEventListener('click',()=>{
  if(!transferJob)return;
  const url=URL.createObjectURL(new Blob([JSON.stringify(transferJob,null,2)],{type:'application/json'}));
  const a=node('a');a.href=url;a.download='download-report.json';document.body.append(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),30000);
});
for(const button of document.querySelectorAll('[data-folder]')){
  if(!window.webkit?.messageHandlers?.chooseDirectory)continue;
  button.hidden=false;
  button.addEventListener('click',event=>{
    if(event.isTrusted)window.webkit.messageHandlers.chooseDirectory.postMessage(button.dataset.folder);
  });
}
window.addEventListener('pagehide',()=>clearTimeout(transferTimer));
