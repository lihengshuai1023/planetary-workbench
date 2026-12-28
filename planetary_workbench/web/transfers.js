"use strict";
// 批次属于任务，即使切换检索或更改文件选择也不丢失进度。
// 批次清单只有完整任务、检索和清单编号一致才能互相定位。
let transferOverview=null,transferOverviewError=false;
let transferTicket=0, transferTimer=null, transferJob=null, transferBusy=false, transferPlan=null;
const transferLabels={
  queued:'等待启动',pending:'等待',running:'执行中',checking:'核对内容',downloading:'下载中',
  publishing:'保存中',completed:'已完成',failed:'失败',paused:'已暂停',cancelled:'已取消',interrupted:'已中断',
  retry_queued:'已排队重试',reconnecting:'等待重连'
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
function setTransferBusy(busy){
  transferBusy=busy;
  $('transfer-open').disabled=busy||downloadBusy||!downloadManifest;
  for(const button of document.querySelectorAll('#transfer-actions [data-action]'))button.disabled=busy;
  $('transfer-resume-network').disabled=$('transfer-resume-engine').disabled=busy;
  // 关闭窗口并不撤回已经提交的请求，但等待期间不能再编辑将要执行的参数。
  for(const field of document.querySelectorAll('#transfer-form input,#transfer-form select,#transfer-form button:not([data-close])'))
    field.disabled=busy||(field.id==='transfer-unlinked'&&field.hidden);
}
function resetTransfers(){
  ++transferTicket;clearTimeout(transferTimer);transferPlan=null;
  if($('transfer-dialog').open)$('transfer-dialog').close();
  setTransferBusy(false);
  clearTransferHistory();
}
function clearTransferHistory(){
  transferJob=null;
  $('transfer-history').replaceChildren();
  delete $('transfer-history').dataset.stamp;
  $('transfer-history').disabled=$('transfer-history').hidden=true;
  $('manifest-transfers').textContent='传输批次';
  $('transfer-origin').hidden=true;
  transferOverview=null;transferOverviewError=false;
  window.workbenchView?.pendingTransfers?.([]);
  renderReceipt();

  $('transfer-body').hidden=true;
  transferMessage('暂无下载批次。请到「待确认清单」核对文件和目录，再开始下载。');
}
// 文件选择和远端检查都会递增 revision，已生成的清单仍保留原快照。
function manifestDifference(manifest){
  if(manifest.series)return downloadCart&&seriesChoices.get(manifest)===downloadCart?'':'本份独立于上方待选文件，请核对分批范围';
  if(manifest.independent)return downloadCart&&seriesChoices.get(manifest)===downloadCart?'':'独立选片清单，请核对本份范围';
  if(manifest.manual_pairs){
    if($('download-history').children[0]?.value!==manifest.id)return '已选择较早保存的像对组合清单';
    return manifest.revision===downloadCart?.revision?'':'保存像对组合清单后，普通待选文件或大小信息已变更';
  }
  if(downloadCart?.unavailable)return '待选文件尚未刷新';
  if(!downloadCart?.file_count)return '当前未选文件';
  if(manifest.revision!==downloadCart.revision)return '当前文件选择或大小信息已变更';
  // 同一批文件可为多个目录另存快照。切换历史时不能把最新清单的目录带过去。
  if($('download-history').children[0]?.value!==manifest.id)return '已选择较早保存的清单';
  const ids=new Set(downloadCart.files.map(file=>file.id));
  if(manifest.files.some(file=>!ids.has(file.id))||!manifest.smart_selection&&ids.size!==manifest.file_count)
    return manifest.smart_selection?'待选文件与智能选片清单不一致':'待选文件与已保存清单不一致';
  return '';
}
// 勾选影像和下载产品分别维护。按景比较来源，左右相机仍分开。
function checkedScopeNote(manifest,ids){
  if(!ids)return '跨页勾选尚未核对，请按清单内的文件确认下载。';
  if(!ids.length)return '当前未勾选影像，已保存的清单仍可使用。';
  const scenes=keys=>new Set(keys.map(key=>key.replace(/((?:^|:)M\d{9,10}[LRS])[CE]$/,"$1")));
  const saved=scenes(Object.keys(manifest.groups||{})),checked=scenes(ids);
  if(!saved.size)return '此清单缺少景号信息，请在确认下载时逐项核对。';
  const extra=[...saved].filter(key=>!checked.has(key)).length;
  const missing=checked.size-(saved.size-extra);
  return extra||missing?[
    missing&&"勾选中有 "+missing+" 景未在清单内",extra&&"清单另含 "+extra+" 景未勾选"
  ].filter(Boolean).join("，")+"。确认下载以已保存文件为准。":'';
}
// 智能选片只冻结本方案的缺项。用户先前选的其他文件仍留在同一版本的待选列表中。
function smartScopeNote(manifest){
  if(!manifest?.smart_selection||manifest.manual_pairs)return '';
  if(manifest.independent)return '独立选片清单，仅包含本份文件。其他待选文件不受影响。';
  const extra=(downloadCart?.file_count||0)-manifest.file_count;
  return extra>0?`此清单仅含智能选片待补文件，另有 ${extra} 个待选文件未纳入。`:'';
}
function seriesLabel(group){
  return `分批 ${group.number}/${group.count} · 第 ${group.first}–${group.last} 景 · ${fileRoles[group.variant]||group.variant}（独立清单）${group.skipped?' · 异常跳过 '+group.skipped+' 景':''}`;
}
function selectionReceipt(manifest){
  const plan=manifest.smart_selection&&manifestPlans.get(manifest.id);
  const group=manifest.series;
  const kind=group?seriesLabel(group):
    manifest.manual_pairs?'手动像对组合':manifest.smart_selection?'智能选片':'普通勾选';
  const parts=[kind];
  if(plan){
    parts.push('方案 '+plan.version);
    if(plan.mode!=='single'&&plan.pairs)parts.push(plan.pairs+' 对');
    parts.push((plan.parts?'全方案 ':'')+plan.scenes+' 景');
    if(plan.parts)parts.push('本份 '+plan.part+'/'+plan.parts+' · '+(manifest.scene_count??Object.keys(manifest.groups||{}).length)+' 景');
  }else if(manifest.scene_count)parts.push(manifest.scene_count+' 景');
  const labels=manifest.files.filter(file=>file.role==='label').length;
  const images=manifest.files.filter(canIndex).length;
  const more=manifest.file_count-labels-images;
  parts.push(manifest.file_count+' 个文件（'+[images&&'影像 '+images,labels&&'标签 '+labels,more&&'其他 '+more].filter(Boolean).join('、')+'）');
  return parts.join(' · ');
}
function jobsFor(manifest){
  return (transferOverview||[]).filter(j=>j.task_id===manifest.task_id&&
    j.search_id===manifest.search_id&&j.manifest_id===manifest.id);
}
function renderReceipt(){
  const manifest=downloadManifest;
  const ready=manifest&&manifest.task_id===current?.id&&manifest.search_id===onlineSession;
  $('download-receipt').hidden=$('manifest-jobs').hidden=!ready;
  $('manifest-origin').textContent=ready&&manifest.smart_selection&&manifestPlans.has(manifest.id)?'返回选片方案':
    ready?'返回下载准备':onlineSession?'返回检索选文件':'去检索影像';
  window.searchWorkspace?.cart?.(downloadCart?.file_count||0);
  if(!ready)return;
  const jobs=jobsFor(manifest),options=$('manifest-job-list');
  const label=job=>job.id.slice(0,8)+' · '+(transferLabels[job.status]||'待核对');
  const stamp=JSON.stringify([manifest.id,...jobs.map(j=>[j.id,j.status])]);
  if(options.dataset.stamp!==stamp){
    const prior=options.value;
    options.replaceChildren(...jobs.map(job=>{
      const option=node('option','批次 '+label(job));
      option.value=job.id;
      return option;
    }));
    options.value=jobs.some(j=>j.id===prior)?prior:jobs[0]?.id||'';
    options.dataset.stamp=stamp;
  }
  const state=transferOverviewError?'暂时无法核实批次，请刷新传输批次':
    !transferOverview?'正在核对关联批次…':!jobs.length?'等待确认下载':
    jobs.length===1?'批次 '+label(jobs[0]):jobs.length+' 个关联批次';
  $('manifest-job-state').textContent=state;
  options.hidden=jobs.length<2;
  $('manifest-job-open').hidden=!jobs.length;
  $('manifest-job-open').classList.toggle('primary',!!jobs.length);
  $('download-receipt-title').textContent=selectionReceipt(manifest);
  $('download-receipt-state').textContent='清单 '+manifest.id.slice(0,8)+' · '+state;
  $('download-receipt-open').disabled=downloadBusy;
}
function updateOverview(list){
  transferOverview=list;
  transferOverviewError=false;
  window.workbenchView?.pendingTransfers?.(list);
  renderManifestStatus();
}
function viewSavedManifest(){
  if(!downloadManifest||downloadBusy||downloadManifest.task_id!==current?.id||downloadManifest.search_id!==onlineSession)return;
  $('cart-edit').setAttribute('aria-expanded','false');
  window.workbenchView.show('manifest-panel');
  $('download-history').focus({preventScroll:true});
  $('saved-manifest-summary').scrollIntoView({block:'center'});
}
$('download-receipt-open').onclick=viewSavedManifest;
$('manifest-job-open').onclick=()=>{
  const job=downloadManifest&&jobsFor(downloadManifest).find(j=>j.id===$('manifest-job-list').value);
  if(!job||job.task_id!==current?.id||job.search_id!==onlineSession)return;
  window.workbenchView.show('transfer-panel');
  refreshTransfers(job.id,{exact:true});
};
$('transfer-origin').onclick=async()=>{
  const job=transferJob,task=current?.id,opened=taskTicket;
  if(!job||task!==job.task_id||downloadBusy||onlineBusy||transferBusy)return;
  const valid=()=>current?.id===task&&opened===taskTicket&&job.id===transferJob?.id&&
    $('workspace').dataset.view==='transfer-panel';
  const button=$('transfer-origin');
  button.disabled=true;
  try{
    if(onlineSession!==job.search_id){
      if(![...$('online-history').options].some(o=>o.value===job.search_id))
        throw Error('原检索不在本地历史中，请先刷新检索记录。');
      if(!confirm('原清单属于另一次检索。切换至原检索及清单？本次临时筛选将重置，已保存勾选保留。'))return;
      await loadOnlineHistory(job.search_id);
    }
    if(!valid())return;
    if(onlineSession!==job.search_id)throw Error('原检索不可用。');
    if(downloadManifest?.id!==job.manifest_id)await loadDownloadPreparation(job.manifest_id);
    if(!valid())return;
    if(downloadManifest?.id!==job.manifest_id)throw Error('找不到原清单，请刷新后重试。');
    if(!jobsFor(downloadManifest).some(row=>row.id===job.id))
      throw Error('原批次与清单不匹配，请刷新后重试。');
    $('manifest-job-list').value=job.id;
    viewSavedManifest();
  }catch(error){if(valid())transferMessage(error.message,true);}
  finally{button.disabled=false;}
};
$('manifest-origin').onclick=async()=>{
  const manifest=downloadManifest,plan=manifest?.smart_selection&&manifestPlans.get(manifest.id);
  if(!plan){
    window.workbenchView.show('online-search-panel');
    window.searchWorkspace?.open(manifest?'download':onlinePage?.total_loaded?'filter':'query');
    return;
  }
  const valid=()=>downloadManifest===manifest&&current?.id===manifest.task_id&&onlineSession===manifest.search_id&&
    $('workspace').dataset.view==='manifest-panel';
  const button=$('manifest-origin');
  button.disabled=true;
  try{
    const base='tasks/'+manifest.task_id+'/analysis/';
    const matches=data=>(data?.manifest_ids||[data?.manifest_id]).includes(manifest.id)&&data.search_id===manifest.search_id&&
      data.task_id===manifest.task_id&&data.version===plan.version;
    // 当前方案保留登记后的缺项状态，已被替换的方案才打开只读快照。
    let data=await api(base+'smart-plan');
    if(!valid())return;
    if(!matches(data)){
      data=await api(base+'smart-history/'+plan.version);
      if(!valid())return;
      if(!matches(data))throw Error('原选片记录已变化，请重新核对。');
    }
    window.workbenchView.show('online-search-panel');
    window.searchWorkspace?.open('download');
    window.selectionUI.openCombination(data);
  }catch(error){if(valid())fail(error);}
  finally{button.disabled=false;}
};
function renderManifestStatus(){
  renderReceipt();
  const manifest=downloadManifest,difference=manifest&&manifestDifference(manifest);
  const scope=difference?'':smartScopeNote(manifest);
  const summary=$('saved-manifest-summary'),open=$('transfer-open');
  open.disabled=transferBusy||downloadBusy||!manifest;
  open.textContent=difference?'从历史清单下载…':scope?'确认下载待补文件…':'确认下载文件…';
  const submitted=manifest&&jobsFor(manifest).length>0;
  if(submitted&&!difference)open.textContent='另建下载批次…';
  if(manifest?.series)open.textContent=`${difference?'选择':submitted?'再次下载':'确认下载'}第 ${manifest.series.number} 份${difference?'文件':''}…`;
  open.classList.toggle('primary',!!manifest&&!difference&&!submitted);
  $('download-save').textContent=manifest&&!difference&&!manifest.series&&!manifest.smart_selection?
    '另存一份清单':'生成并保存清单';
  $('download-save').classList.toggle('primary',!!downloadCart?.file_count&&(!manifest||!!difference));
  summary.classList.toggle('warning',!!difference||!!scope);
  if(!manifest){
    summary.textContent=downloadCart?.file_count?'生成清单后，可核对本地文件或确认下载':'尚无已保存的清单';
    return;
  }
  const prefix=difference?`${difference}。${downloadCart?.file_count?'如需下载当前选择，请生成新清单。':''}历史清单`:manifest.manual_pairs?'已保存像对组合清单（独立于上方待选文件）':'已保存清单';
  const note=manifest.series&&!difference&&$('download-target').value?' · 本份使用上方目录，可在确认时更改。':
    !difference&&(manifest.target_directory||'')!==$('download-target').value?
    ' · 目标目录已变更，请在下载前核对，原清单不变。':'';
  const size=manifest.smart_selection?'本份保存时 '+downloadSizeSummary(manifest):downloadSizeSummary(manifest);
  summary.textContent=`${scope}${prefix} ${manifest.id.slice(0,8)} · ${selectionReceipt(manifest)} · ${size} · 任务版本 ${manifest.task_revision}${note}`;
}
function manifestReady(manifest){
  renderManifestStatus();
  showLocalManifest(manifest);
  refreshSelectionBudget(manifest);
}
// 预算覆盖整套组片及补单。当前份的勾选和普通待选都不能代替方案总额。
let budgetRead=null;
function budgetText(b){
  const cost=b.known_bytes||!(b.unknown_size_count||b.unresolved_scenes)?'已知 '+humanBytes(b.known_bytes):'大小待核实';
  const limit=b.budget==null?'未设上限':'预算 '+humanBytes(b.budget);
  const extra=b.over_bytes?'超出 '+humanBytes(b.over_bytes):b.status==='within'?'预算内':'';
  const unlisted=(b.unresolved_scenes||0)-(b.missing_primary_scenes||0);
  return [b.parts?'整套方案 '+b.parts+' 份清单':'尚无可用清单',limit,cost,
    b.unknown_size_count&&('另有 '+b.unknown_size_count+' 个文件未核实'+(b.unknown_labels?'（含标签 '+b.unknown_labels+'）':'')),
    unlisted>0&&('另有 '+unlisted+' 景未能列出文件'),b.missing_primary_notice,b.changed&&('来源变化 '+b.changed+' 项'),extra
  ].filter(Boolean).join(' · ');
}
function budgetDetails(b){
  return [b.estimated_bytes!=null&&('选片预估 '+humanBytes(b.estimated_bytes)+(b.estimated_unknown?' ＋ '+b.estimated_unknown+' 景未知':'')),
    '去重 '+b.file_count+' 个文件（含标签 '+b.label_count+'）',
    b.label_bytes&&('已知标签 '+humanBytes(b.label_bytes)),b.local_scenes&&('本地已有 '+b.local_scenes+' 景'),
    b.label_only_scenes&&('仅补标签 '+b.label_only_scenes+' 景'),
    b.reused_count&&('已复用 '+b.reused_count+' 个文件，不占下载预算'),
    b.downloaded_count&&('已含下载完成的 '+humanBytes(b.downloaded_bytes)+'，待下载已知 '+humanBytes(b.known_bytes-b.downloaded_bytes)),
    '按文件大小核算，不含重传流量'
  ].filter(Boolean).join(' · ');
}
function budgetConsent(b,ids,verb){
  if(!b||b.budget==null)return {};
  const reused=ids.filter(id=>b.files[id]?.state==='reused').length;
  if(!b.requires_confirmation&&!reused)return {};
  const risk=reused?'本次还选了 '+reused+' 个已复用文件。另存到其他目录可能增加下载量。\n':'';
  return confirm(budgetText(b)+'\n'+budgetDetails(b)+'\n'+risk+
    '可取消并检查文件大小，或返回选片调整预算后重算。仍要'+verb+'本次选中的 '+ids.length+' 个文件吗？')?
    {budget_confirmation:b.token}:null;
}
function budgetPanel(id,anchor){
  if($(id))return $(id);
  const panel=node('div');
  panel.id=id;panel.setAttribute('role','status');$(anchor).after(panel);
  return panel;
}
function renderBudget(read){
  for(const [key,anchor] of [['manifest','saved-manifest-summary'],['transfer','transfer-plan']]){
    const panel=budgetPanel(key+'-budget',anchor);
    panel.replaceChildren();
    panel.hidden=!(read?.busy||read?.error||read?.report);
    if(!read)continue;
    const b=read.report;
    if(b){
      panel.append(node('strong',budgetText(b),b.requires_confirmation||b.changed?'warning':''));
      const more=node('details');
      more.append(node('summary','查看预估、标签和复用情况'),node('p',budgetDetails(b),'muted'));
      panel.append(more);
      if(b.checked_this_time)panel.append(node('span','已查 '+b.checked_this_time+' 个文件'+
        (b.failed_this_time?'，'+b.failed_this_time+' 个未取得大小':'')+'。','muted'));
    }
    if(read.busy)panel.append(node('span',read.check?'正在检查整套方案的远端大小…':'正在复核整套方案预算…','muted'));
    else{
      if(read.error)panel.append(node('span',read.error,'error'));
      if(read.error||b?.checkable){
        const check=node('button',read.error?'重新读取预算':'检查整套方案大小（本次最多 20 个文件）');
        check.type='button';check.id=key+'-budget-check';
        check.onclick=()=>{if(read===budgetRead&&!transferBusy)refreshSelectionBudget(read.manifest,!read.error);};
        panel.append(check);
      }
      if(key==='transfer'&&b&&Object.values(b.files).some(f=>f.state!=='pending')){
        const omit=node('button','取消勾选已下载和已复用文件');
        omit.type='button';
        omit.onclick=()=>{
          if(read!==transferBudget()||transferBusy)return;
          for(const box of document.querySelectorAll('#transfer-choices input')){
            if(b.files[box.value]?.state!=='pending')box.checked=false;
          }
          updateTransferSelection();
        };
        panel.append(omit);
      }
    }
  }
}
async function refreshSelectionBudget(manifest,check=false){
  if(!manifest?.smart_selection){budgetRead=null;renderBudget(null);return;}
  if(manifest!==downloadManifest)return;
  if(budgetRead?.manifest===manifest&&budgetRead.busy)return;
  const read=budgetRead={manifest,check,busy:true};
  const active=()=>budgetRead===read&&downloadManifest===manifest&&current?.id===manifest.task_id&&onlineSession===manifest.search_id;
  const update=()=>{
    renderBudget(read);
    if(transferPlan===manifest&&$('transfer-dialog').open){
      for(const [i,row] of Array.from($('transfer-choices')?.rows??[]).entries()){
        if(!manifest.files[i]||!row.cells?.[2])continue;
        const file=manifest.files[i],info=read.report?.files[file.id];
        const cell=downloadSizeCell(budgetFile(file,read.report),row.cells[2]);
        if(info?.changed)cell.append(node('small','版本或大小已变化','error'));
        else if(info?.state==='reused')cell.append(node('small','已复用'));
        else if(info?.state==='downloaded')cell.append(node('small','已下载'));
      }
      updateTransferSelection();
    }
  };
  update();
  try{
    const url=onlineBase(manifest.task_id,manifest.search_id)+'/manifest-budget?id='+encodeURIComponent(manifest.id);
    const report=check?await api(url,'POST',{}):await api(url);
    if(!active())return;
    read.report=report.token?report:null;
  }catch(error){
    if(active())read.error='未能复核整套方案预算。'+error.message;
  }finally{
    read.busy=false;
    if(active())update();
  }
}
function transferBudget(){
  return transferPlan?.smart_selection&&budgetRead?.manifest===transferPlan?budgetRead:null;
}
function budgetFile(file,b){
  const info=b?.files[file.id];
  return info?{...file,bytes:info.bytes}:file;
}
function transferTargetHint(){
  const path=$('transfer-target').value;
  if(!path.trim())return '请先选择或输入目标目录。';
  if(!path.startsWith('/')||path.startsWith('//')||/[\x00-\x1f]/.test(path))
    return '请输入以 / 开头的本机绝对路径，保留中文和空格，无需引号。';
  const parts=path.split('/').filter(part=>part&&part!=='.');
  if(!parts.length||parts.includes('..'))return '请选择具体目录，不能直接使用根目录或包含 .. 的路径段。';
  return '';
}
function updateTransferStart(selected){
  const choice=selected??!!document.querySelectorAll('#transfer-choices input:checked').length;
  const read=transferBudget(),b=read?.report;
  const changed=b?.changed&&[...document.querySelectorAll('#transfer-choices input:checked')].some(box=>b.files[box.value]?.changed);
  const reason=transferTargetHint()||(!choice?'请至少选择一个文件。':'')||
    (read?.busy?'正在核对方案预算。':read?.error?'请先重新读取方案预算。':
      changed?'所选文件的大小或版本已变化。请取消勾选变化项，或重新核对来源并应用方案。':'');
  $('transfer-start').textContent=b?.requires_confirmation?'核对预算后下载…':'开始后台下载';
  $('transfer-target-hint').textContent=reason||(/\s$/.test($('transfer-target').value)?'目录名末尾含空白，将按原样使用。':'');
  $('transfer-start').disabled=!!reason||transferBusy;
  $('transfer-start').title=reason;
}
function updateTransferSelection(){
  if(!transferPlan)return;
  const chosen=new Set([...document.querySelectorAll('#transfer-choices input:checked')].map(el=>el.value));
  const b=transferBudget()?.report;
  const files=transferPlan.files.filter(f=>chosen.has(f.id)).map(f=>budgetFile(f,b));
  const missing=files.filter(f=>f.label_id&&!chosen.has(f.label_id));
  $('transfer-selection').textContent=`已选 ${files.length} / ${transferPlan.files.length} 个 · ${selectionSizeSummary(files)}${missing.length?' · '+missing.length+' 个文件未选配套标签':''}`;
  if($('transfer-engine').value!=='builtin'){
    const unpaired=files.filter(f=>f.relative_path?.startsWith('shadowcam/')&&/\.cub$/i.test(f.filename)
      &&['raw','calibrated'].includes(f.role)&&!chosen.has(f.label_id));
    if(unpaired.length)$('transfer-selection').textContent+=` · ${unpaired.length} 景缺少配套 XML，将使用内置下载`;
  }
  updateTransferStart(files.length>0);
}
$('transfer-open').addEventListener('click',()=>{
  if(transferBusy||downloadBusy||!downloadManifest||downloadManifest.search_id!==onlineSession||downloadManifest.task_id!==current?.id)return;
  transferPlan=downloadManifest;
  const difference=manifestDifference(transferPlan),scope=difference?'':smartScopeNote(transferPlan);
  $('transfer-target').value=difference?(transferPlan.target_directory||''):$('download-target').value;
  const prefix=transferPlan.series?seriesLabel(transferPlan.series)+(difference?'。请勾选本份要下载的文件。':'。仅下载本份所选文件。'):
    difference?`${difference}。请重新勾选要下载的文件。历史清单`:transferPlan.manual_pairs?'像对组合清单':'已保存清单';
  $('transfer-plan').textContent=`${scope}${prefix} ${transferPlan.id.slice(0,8)} · ${new Date(transferPlan.created_at).toLocaleString('zh-CN')} · ${transferPlan.file_count} 个文件`;
  $('transfer-plan').classList.toggle('warning',!!difference||!!scope);
  $('transfer-error').textContent='';$('transfer-choices').replaceChildren();
  let hasLinks=false;
  for(const f of transferPlan.files){
    const tr=node('tr'),td=node('td'),box=node('input'),link=localLink(f.id);
    box.type='checkbox';box.checked=!difference;box.value=f.id;box.setAttribute('aria-label','下载 '+f.filename);
    const linked=!!link&&!link.conflict;
    box.dataset.linked=String(linked);if(linked)hasLinks=true;
    td.append(box);
    const where=node('td',link?.conflict?localConflictLabels[link.conflict]:linked?'已关联，未复核':'无已保存关联');where.title=link?.path||'';
    tr.append(td,node('td',f.filename+' · '+fileRoles[f.role]),downloadSizeCell(f),where);
    $('transfer-choices').append(tr);
  }
  $('transfer-unlinked').disabled=$('transfer-unlinked').hidden=!hasLinks;
  $('transfer-rules').open=false;
  updateTransferSelection();updateNetworkHint();$('transfer-dialog').showModal();
  if(transferPlan.smart_selection)refreshSelectionBudget(transferPlan);
  $('transfer-dialog').scrollTop=0;
  if(!$('transfer-target').value)$('transfer-target').focus({preventScroll:true});
});
$('transfer-target').addEventListener('input',()=>{
  $('transfer-error').textContent='';
  updateTransferStart();
});
function updateNetworkHint(){
  $('transfer-network-hint').textContent=$('transfer-network').value==='direct'
    ?'本批文件走 Wi-Fi 或有线网卡，归档站可见直连出口 IP。不会自动改走 VPN。'
    :'本批文件跟随系统网络，可能消耗 VPN 流量。';
  if($('transfer-engine').value==='aria2-auto'){
    $('transfer-network-hint').textContent+=' 配套 XML 可校验的 ShadowCam 影像会按实测速率调整并发，其他文件使用内置下载。';
  }
}
$('transfer-network').addEventListener('change',updateNetworkHint);
$('transfer-engine').addEventListener('change',()=>{updateNetworkHint();updateTransferSelection();});
$('transfer-choices').addEventListener('change',updateTransferSelection);
$('transfer-conditions').addEventListener('click',()=>{
  if(transferPlan&&!transferBusy)chooseDownloadFiles('按条件选择本次下载文件',
    transferPlan.files.map(f=>budgetFile(f,transferBudget()?.report)),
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
  if(transferBusy)return;
  if(!transferPlan||transferPlan.id!==downloadManifest?.id||current?.id!==transferPlan.task_id||onlineSession!==transferPlan.search_id){
    $('transfer-error').textContent='清单或检索已切换，请关闭窗口后重新核对。';
    $('transfer-start').disabled=true;return;
  }
  updateTransferSelection();
  if($('transfer-start').disabled)return;
  const ids=[...document.querySelectorAll('#transfer-choices input:checked')].map(el=>el.value);
  const consent=budgetConsent(transferBudget()?.report,ids,'下载');
  if(!consent)return;
  $('transfer-start').disabled=true;setTransferBusy(true);$('transfer-error').textContent='';
  $('transfer-target-hint').textContent='正在创建下载批次，关闭窗口不会撤回提交。';
  const task=current.id,plan=transferPlan,opened=taskTicket;
  try{
    const job=await api(transferUrl(task),'POST',{search_id:plan.search_id,manifest_id:plan.id,
      target_directory:$('transfer-target').value,file_ids:ids,engine:$('transfer-engine').value,
      network:$('transfer-network').value,...consent});
    if(task!==current?.id||opened!==taskTicket)return;
    if(!$('transfer-dialog').open){
      status('已创建下载批次 '+job.id.slice(0,8)+'，可在下载管理查看进度。');
      await refreshTransfers();
      return;
    }
    $('transfer-dialog').close();
    window.workbenchView?.show('transfer-panel');
    await refreshTransfers(job.id,{exact:true});
  }catch(error){
    if(task===current?.id&&opened===taskTicket){
      if($('transfer-dialog').open){
        $('transfer-error').textContent=error.message;
        if(plan.smart_selection&&error.status===409)refreshSelectionBudget(plan);
      }
      else status('创建下载批次失败。'+error.message,true);
    }
  }finally{if(opened===taskTicket){setTransferBusy(false);updateTransferSelection();}}
});

function transferBytes(job){
  let total=0,remaining=0;
  for(const f of job.files){
    const size=f.total_bytes??f.estimated_bytes;
    if(!(size>0))return null;
    total+=size;
    if(f.status!=='completed')remaining+=Math.max(0,size-f.downloaded_bytes);
  }
  return {total,remaining};
}
let recentRates={key:null,samples:[]};
function activeRates(job,bytes=transferBytes(job)){
  const rows=job.files.filter(f=>f.status==='downloading');
  const labelsOnly=rows.every(f=>f.role==='label');
  const key=[job.id,job.attempts,job.network,labelsOnly].join(':'),now=Date.now();
  if(key!==recentRates.key||!rows.length||job.request||!job.id)recentRates={key,samples:[]};
  if(!rows.length||job.request)return '';
  let slowest=0,rate=0,measured=0;
  for(const f of rows){
    const bps=Number.isFinite(f.aria_speed)?f.aria_speed:
      (Math.abs(Date.now()/1000-f.stream_sampled_at)<8?f.stream_speed:null);
    if(!(bps>0))continue;
    measured++;rate+=bps;
    slowest=Math.max(slowest,((f.total_bytes??f.estimated_bytes)-f.downloaded_bytes)/bps);
  }
  const samples=recentRates.samples;
  while(samples.length&&now-samples[0].time>30000)samples.shift();
  if(!samples.length||now-samples[samples.length-1].time>=900)samples.push({time:now,rate});
  if(!measured)return '';
  const average=samples.reduce((sum,s)=>sum+s.rate,0)/samples.length;
  const pendingImages=labelsOnly&&job.files.some(f=>f.role!=='label'&&f.status!=='completed');
  const seconds=bytes&&!pendingImages&&average>0?Math.ceil(Math.max(slowest,bytes.remaining/average)):0;
  const duration=seconds<60?seconds+' 秒':seconds<3600?Math.ceil(seconds/60)+' 分钟':
    Math.floor(seconds/3600)+' 小时 '+Math.floor(seconds%3600/60)+' 分钟';
  const label=rows.every(f=>Number.isFinite(f.aria_speed))?'aria2 合计':measured+' 个文件合计';
  return ' · '+label+' '+humanBytes(rate)+'/s'+
    (average>0?' · 近期均速 '+humanBytes(Math.round(average))+'/s':'')+
    (!job.failed_count&&measured===rows.length&&Number.isFinite(seconds)&&seconds>0?' · 整批约剩 '+duration:'');
}
function filterTransferProblems(job){
  const toggle=$('transfer-problems'),rows=$('transfer-files');
  const key=job.id+':'+job.attempts+':'+job.mode;
  const issues=job.files.map(f=>!!f.error||['failed','reconnecting','retry_queued'].includes(f.status)||f.verification==='failed'||
    ['changed','label_stale'].includes(f.registration)||(!isTransferring(job)&&f.registration==='waiting_label'));
  const count=issues.filter(Boolean).length;
  const active=count>0&&toggle.dataset.batch===key&&toggle.getAttribute('aria-pressed')==='true';
  toggle.dataset.batch=key;
  toggle.hidden=!count||count===issues.length;
  function display(only){
    toggle.setAttribute('aria-pressed',String(only));
    toggle.textContent=only?'显示全部 '+issues.length+' 个文件':'只看异常（'+count+'）';
    for(const [i,tr] of Array.from(rows.children).entries())tr.hidden=only&&!issues[i];
  }
  toggle.onclick=()=>{
    if(transferJob!==job)return;
    display(toggle.getAttribute('aria-pressed')!=='true');
    rows.closest('.table-wrap').scrollTop=0;
  };
  display(!toggle.hidden&&active);
}
function renderTransfer(job){
  transferJob=job;
  $('transfer-origin').hidden=false;
  $('transfer-origin').textContent='查看原清单 '+job.manifest_id.slice(0,8);
  $('transfer-body').hidden=false;
  const running=isTransferring(job),verify=job.mode==='verify';
  const switching=job.request?.startsWith('switch:');
  const live=job.status==='running'&&!verify&&job.live_controls&&!job.request;
  const queued=job.files.filter(f=>f.status==='retry_queued').length;
  const reconnecting=job.files.filter(f=>f.status==='reconnecting').length;
  const state=switching?'正在切换线路':job.request?(job.request==='pause'?'正在暂停':'正在取消'):transferLabels[job.status];
  const phase=verify?'离线复核':'下载';
  const bytes=transferBytes(job);
  // 离线复核保留下载字节数，但进度只计本次通过的文件。
  const counted=verify?job.files.reduce((sum,f)=>sum+(f.status==='completed'?f.downloaded_bytes:0),0):job.downloaded_bytes;
  const progress=bytes?.total?counted/bytes.total:job.completed_count/job.file_count;
  const done=job.completed_count;
  $('transfer-state').textContent=`${phase} · ${state} · ${done} / ${job.file_count} 个文件通过${reuseSummary(job)}${job.failed_count?' · '+job.failed_count+' 个失败':''}`;
  if(queued)$('transfer-state').textContent+=' · '+queued+' 个排队重试';
  if(reconnecting)$('transfer-state').textContent+=' · '+reconnecting+' 个等待重连';
  $('transfer-state').dataset.status=job.status;
  // 进度包含目标目录中已通过核对的内容，不能用它统计网络流量。
  const amount=(verify?'复核通过 ':'文件进度 ')+humanBytes(counted);
  $('transfer-amount').textContent=job.unknown_size_count?
    `${amount} · ${downloadSizeSummary(job)}`:`${amount} / ${humanBytes(job.known_bytes)}`;
  if(running&&!verify){
    $('transfer-amount').textContent+=activeRates(job,bytes);
  }
  if(running&&(verify||!bytes))$('transfer-meter').removeAttribute('value');
  else $('transfer-meter').value=Math.min(1,progress);
  const device=job.files.find(f=>f.status==='downloading'&&f.network_device)?.network_device;
  const route=job.network==='direct'?'直连'+(device?'（'+device+'）':''):'跟随系统（可能走 VPN）';
  $('transfer-path').textContent=`${verify?'离线复核':'下载线路 · '+route} · 目标目录  ${job.target_directory} · 清单 ${job.manifest_id.slice(0,8)} · 第 ${job.attempts} 次执行`;
  const smart=job.files.filter(f=>f.engine==='aria2-auto'&&f.smart_connections&&f.status==='downloading'&&f.aria_dir);
  if(running&&!verify&&smart.length){
    $('transfer-path').textContent+=' · 智能加速 · 在传 '+smart.length+' 景 · 最多 '+smart.reduce((sum,f)=>sum+f.smart_connections,0)+' 个连接';
  }
  let message='已保留完成的文件及断点，继续时会先核对本地内容。';
  if(verify)message=job.status==='failed'?
    '找回原文件后可重新复核。需要补下载请点「查看原清单」另建批次，不会覆盖已有文件。':
    '继续离线复核仅检查本地文件，不会联网下载。';
  if(!verify&&job.status==='paused'&&!job.files.some(f=>f.status!=='completed'&&(f.downloaded_bytes||f.aria_dir))){
    message='没有可续传的断点。继续时会核对已完成文件，其余文件从头下载。';
    if(job.files.some(f=>f.status!=='completed'&&!['aria2-auto','aria2-6'].includes(f.engine)&&f.relative_path?.startsWith('shadowcam/')&&/\.cub$/i.test(f.filename))){
      message+=' 如需高速下载，请点击「查看原清单」新建下载批次。';
    }
  }
  if(running)message=verify?'正在从磁盘重新计算摘要，不访问网络。':'已核实的文件会自动跳过下载。关闭窗口后仍会继续。';
  if(live&&queued)message='失败文件已排队，有空位时优先从可用断点重试。其他文件继续下载。';
  if(live&&reconnecting)message='连接中断，正在按原线路自动重连。网络恢复后也可点击「立即重连」。';
  if(live&&job.failed_count)message='网络恢复后点「重试失败文件」，有空位时会优先重试，不影响正在下载的文件。';
  if(running&&!verify&&!job.live_controls&&job.failed_count)message='可暂停后点「继续」核对断点，或等本批结束后重试失败文件。';
  if(job.status==='completed'){
    message='批次已完成，可查看各文件的校验依据。';
    if(!verify&&job.reused_count){
      const reusedBytes=job.files.reduce((sum,f)=>sum+(f.reused?f.total_bytes:0),0);
      message=`目标目录中的 ${job.reused_count} 个文件已通过核对，共 ${humanBytes(reusedBytes)}，已跳过重复下载。`;
    }
  }
  if(!running&&job.files.some(f=>f.retained_bytes>0))
    message+=' 原断点已保留，在「数据管理 → 本地数据」更新索引后按「复用前断点」查看。';
  if(job.request){
    if(verify)message='正在停止本地文件复核，原文件会保留。';
    else if(switching)message='正在保存断点，随后通过'+(job.request==='switch:direct'?'直连':'系统线路')+'继续下载。';
    else message='正在保存下载进度，当前操作结束后停止。';
  }
  const plan=job.stereo_plan, resume=$("transfer-stereo");
  const images=job.files.filter(canIndex),ready=images.filter(f=>f.registration==='ready');
  const readyLabels=job.files.filter(f=>f.registration==="label_ready");
  const linkedLabels=job.files.filter(f=>f.registration==="label_linked").length;
  if(readyLabels.length)message+=" 有 "+readyLabels.length+" 份补下载 XML 可与原 CUB 核验关联，不会移动原件。";
  if(linkedLabels)message+=" "+linkedLabels+" 份 XML 已核验并关联本地 CUB。";
  if(job.files.some(f=>f.registration==="label_stale"))message+=" 方案版本已变化，请在智能选片中复核本地 CUB 与标签。";
  const linked=images.filter(f=>f.registration==='linked').length;
  const changed=job.files.filter(f=>f.registration==='changed').length;
  if(images.length)message+=` 本批影像已登记 ${linked}/${images.length}。`;
  if(changed)message+=` ${changed} 项影像或配套文件有变化，请先离线复核。`;
  const inputs=$("transfer-inputs");
  inputs.hidden=!(linked||linkedLabels)||!!plan||!!ready.length;
  $("transfer-more").querySelector("[data-go]").hidden=!inputs.hidden;
  resume.hidden=!plan||plan.stale;
  if(plan){
    const onlyBackup=plan.pending.length&&plan.pending.length===plan.backup_missing.length;
    resume.textContent=!plan.pending.length?"继续生产":onlyBackup?"查看主对与备用缺项":"复核组片与缺项";
    resume.classList.toggle("primary",!ready.length);
    resume.title="查看已保存的像对和相机准备情况，不会启动生产";
    resume.onclick=()=>{
      if(transferJob===job&&current?.id===job.task_id)window.selectionUI.resumeStereo(job.manifest_id);
    };
    message+=` 方案 v${plan.version} · 主对 ${plan.primary} · 备用 ${plan.backups} · 已关联 ${plan.linked}/${plan.total} 景。`;
    if(plan.stale)message+=" 研究区或分析网格已变化，请重新选片。";
    else if(onlyBackup)message+=" 主对已齐，仅备用缺 "+plan.backup_missing.length+" 景。";
    else if(plan.pending.length)message+=" 待关联 "+[["主对",plan.primary_missing],["备用",plan.backup_missing],["其他",plan.other_missing]]
      .filter(([,items])=>items.length).map(([role,items])=>role+" "+items.length+" 景").join("、")+"。";
    else message+=" 可继续准备相机。";
  }
  if(job.download_budget)message+=' '+budgetText(job.download_budget)+'。';
  transferMessage(job.error?job.error+" "+message:message,!!job.error);
  const canContinue=['paused','interrupted','cancelled'].includes(job.status);
  const selector=$('transfer-resume-network');
  $('transfer-route-line').hidden=verify||!(canContinue||job.status==='failed');
  const engine=$('transfer-resume-engine');
  const labels=new Set(job.files.filter(f=>f.role==='label').map(f=>f.id));
  $('transfer-speed-line').hidden=$('transfer-route-line').hidden||
    !job.files.every(f=>['aria2-auto','aria2-6'].includes(f.engine))||
    !job.files.some(f=>f.status!=='completed'&&labels.has(f.label_id)&&f.relative_path?.startsWith('shadowcam/')&&/\.cub$/i.test(f.filename));
  const key=job.id+':'+job.attempts;
  if(selector.dataset.batch!==key){
    selector.dataset.batch=key;
    selector.value=job.network||'system';
    engine.value=job.files[0]?.engine||'';
  }
  const enabled={pause:running&&(!job.request||switching),resume:canContinue,retry:job.status==='failed',
    'retry-failed':live&&(job.failed_count||reconnecting),'switch-network':live,
    cancel:(running||job.status==='paused')&&(!job.request||switching),verify:job.status==='completed',
    import:ready.length>0||readyLabels.length>0};
  for(const button of document.querySelectorAll('#transfer-actions [data-action]')){
    button.hidden=!enabled[button.dataset.action];button.disabled=transferBusy;
    if(button.dataset.action==='import')button.textContent=readyLabels.length?
      (ready.length?"登记影像并核验标签":"核验并关联 XML")+'（'+readyLabels.length+' 份）':
      (linked?'补登记':job.status==='completed'?'登记到本地输入':'先登记已核验影像')+'（'+ready.length+' 景）';
    if(button.dataset.action==='cancel')button.textContent='取消'+phase;
    if(button.dataset.action==='retry')button.textContent=verify?'重新复核':'重试失败文件';
    if(button.dataset.action==='retry-failed'){
      button.textContent=job.failed_count?'重试失败文件（'+job.failed_count+'）':'立即重连（'+reconnecting+'）';
      button.title='沿用当前线路，优先重试失败文件并唤醒等待重连的文件';
    }
    if(button.dataset.action==='switch-network'){
      button.textContent=job.network==='direct'?'改用系统线路':'改用直连';
      button.title='保存本批断点后自动继续，切换前会请你确认';
    }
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
    title.title=f.relative_path||f.filename;
    if(f.reused&&f.status==='completed'){
      stateCell.textContent=verify?'复核通过':'已复用';
      stateCell.append(node('small',f.retained_bytes>0?'另有原断点 '+humanBytes(f.retained_bytes):verify?'下载时已复用':'跳过重复下载'));
    }else if(f.resumed_bytes)size.append(node('small','断点续传 '+humanBytes(f.resumed_bytes)));
    if(f.download_method){
      const live=running&&f.status==='downloading'&&Number.isFinite(f.aria_speed);
      size.append(node('small',live?`aria2 · 当前 ${f.aria_connections} 连接 · ${humanBytes(f.aria_speed)}/s`:f.download_method));
    }
    if(f.slow_reconnects)size.append(node('small','低速重连 '+f.slow_reconnects+' 次'));
    if(f.connection_retries)size.append(node('small','请求重试 '+f.connection_retries+' 次'));
    if(f.alternate){
      const proof=f.alternate,ok=f.status==='completed'&&f.verification==='pds4_md5';
      stateCell.append(node('small','NASA PDS · '+proof.product+' · '+proof.product_version));
      if(ok)check.append(node('small','已核对同卷影像、级别和内嵌版本'));
    }else if(f.alternate_attempt)stateCell.append(node('small','原归档不可达，尝试核对 NASA PDS'));
    if(f.status==='reconnecting'){
      const wait=Math.max(0,Math.ceil(f.reconnect_at-Date.now()/1000));
      stateCell.append(node('small',f.retry_now||!wait?'正在重连':wait+' 秒后自动重连 · 第 '+f.reconnect_attempt+' 次'));
    }else if(f.status==='retry_queued'){
      stateCell.append(node('small','等待下载空位，优先重试'));
      check.textContent='待重新核对';
    }else if(f.error)stateCell.append(node('small',f.error,'error'));
    if(f.registration)stateCell.append(node('small',({linked:'已登记',ready:'待登记',waiting_label:'等待配套标签',
      label_ready:'待核验并关联 CUB',label_linked:'已关联本地 CUB',label_stale:'请复核选片方案',
      changed:'文件有变化，请复核'})[f.registration]));
    tr.append(title,size,stateCell,check);fragment.append(tr);
  }
  $('transfer-files').replaceChildren(fragment);
  filterTransferProblems(job);
}
function transferHistory(list,currentJob){
  updateOverview(list.map(item=>item.id===currentJob.id?currentJob:item));
  const stamp=JSON.stringify(list.map(item=>{
    const row=item.id===currentJob.id?currentJob:item;
    return [row.id,row.status,row.completed_count,row.file_count,row.reused_count];
  }));
  const select=$('transfer-history'), groups=new Map(['进行中','需处理','已完成','已取消'].map(label=>[label,[]]));
  if(select.dataset.stamp===stamp){
    if(select.value!==currentJob.id)select.value=currentJob.id;
    return;
  }
  for(const item of list){
    // 读取详情时批次可能刚好完成，分组和当前进度以同一份状态为准。
    const job=item.id===currentJob.id?currentJob:item;
    const label=isTransferring(job)?'进行中':job.status==='completed'?'已完成':job.status==='cancelled'?'已取消':'需处理';
    groups.get(label).push(job);
  }
  const sections=[],counts=[];
  for(const [label,jobs] of groups){
    if(!jobs.length)continue;
    const group=node('optgroup');
    group.label=label+'（'+jobs.length+' 批）';
    counts.push(label+' '+jobs.length);
    for(const job of jobs){
      const summary=job.file_count==null?job.target_directory:`${job.completed_count} / ${job.file_count} 个文件${reuseSummary(job)}`;
      const option=node('option',`${new Date(job.created_at).toLocaleString('zh-CN')} · ${transferLabels[job.status]} · ${summary}`);
      option.title=job.target_directory;
      option.value=job.id;group.append(option);
    }
    sections.push(group);
  }
  select.replaceChildren(...sections);
  select.dataset.stamp=stamp;
  select.value=currentJob.id;
  select.disabled=select.hidden=false;

  $('manifest-transfers').textContent='传输批次 · '+counts.join(' · ');
  $('manifest-transfers').setAttribute('aria-label','传输批次');
}
async function refreshTransfers(preferred=transferJob?.id||$('transfer-history').value,{exact=false}={}){
  const task=current?.id,ticket=++transferTicket;
  clearTimeout(transferTimer);
  if(preferred&&preferred!==transferJob?.id){
    transferJob=null;$('transfer-body').hidden=true;$('transfer-origin').hidden=true;transferMessage('正在读取下载批次…');
  }
  const valid=()=>current?.id===task&&ticket===transferTicket;
  if(!task)return;
  try{
    const list=await api(transferUrl(task)+"?overview=1");
    if(!valid())return;
    const requested=list.find(v=>v.id===preferred)||(exact?null:list[0]);
    if(exact&&!requested){
      clearTransferHistory();updateOverview(list);
      transferMessage("指定的下载记录已不可用，请刷新下载列表。",true);
      return;
    }
    if(!requested){clearTransferHistory();updateOverview(list);return;}
    const jobId=requested.id;
    if(transferJob?.id!==jobId){
      transferJob=null;$('transfer-body').hidden=true;
      transferHistory(list,requested);
    }
    const job=await api(transferUrl(task,jobId));
    if(!valid())return;
    if(job.task_id!==task||job.id!==jobId)throw Error('下载批次与当前任务或编号不符。');
    transferHistory(list,job);
    renderTransfer(job);
    if(list.some(isTransferring)||isTransferring(job))transferTimer=setTimeout(()=>refreshTransfers(jobId),1250);
  }catch(error){
    if(valid()){
      transferOverviewError=true;renderReceipt();
      transferMessage('刷新下载进度失败，稍后重试。'+error.message,true);
      transferTimer=setTimeout(()=>refreshTransfers(preferred,{exact}),5000);
    }
  }
}
$('transfer-history').addEventListener('change',()=>refreshTransfers($('transfer-history').value));
$('transfer-refresh').addEventListener('click',()=>refreshTransfers());
for(const button of document.querySelectorAll('#transfer-actions [data-action]')){
  button.addEventListener('click',async()=>{
    if(transferBusy||!transferJob||transferJob.task_id!==current?.id||$('transfer-history').value!==transferJob.id)return;
    const {id,task_id:task}=transferJob,action=button.dataset.action,opened=taskTicket;
    if(action==='cancel'){
      const question=transferJob.mode==='verify'?'取消本次离线复核？本地文件会保留，之后可以继续复核。':
        '取消当前下载批次？已下载文件和断点会保留。';
      if(!confirm(question))return;
    }
    const nextRoute=transferJob.network==='direct'?'system':'direct';
    if(action==='switch-network'){
      const target=nextRoute==='system'?'跟随系统（可能消耗 VPN 套餐流量）':'直连（不走 VPN）';
      if(!confirm('改为'+target+'并继续下载？\n仅切换本批次。正在下载的文件会短暂停下，先核对已有文件和断点，再自动继续。'))return;
    }
    const sameTask=()=>task===current?.id&&opened===taskTicket;
    const viewing=()=>sameTask()&&id===transferJob?.id&&$('workspace').dataset.view==='transfer-panel';
    clearTimeout(transferTimer);++transferTicket;setTransferBusy(true);
    try{
      const options=action==='switch-network'?{network:nextRoute}:(action==='resume'||action==='retry')&&transferJob.mode==='download'
        ?{network:$('transfer-resume-network').value}:{};
      if((action==='resume'||action==='retry')&&transferJob.download_budget){
        const consent=budgetConsent(transferJob.download_budget,transferJob.files.filter(f=>f.status!=='completed').map(f=>f.id),'继续下载');
        if(!consent)return;
        Object.assign(options,consent);
      }
      if((action==='resume'||action==='retry')&&!$('transfer-speed-line').hidden&&
          $('transfer-resume-engine').value!==transferJob.files[0].engine){
        options.engine=$('transfer-resume-engine').value;
      }
      const result=await api(transferUrl(task,id)+'/'+action,'POST',options);
      if(!sameTask())return;
      if(action==='import'){
        await refreshImportedCatalog(result,viewing()&&!transferJob.stereo_plan&&!result.linked_labels);
        if(!sameTask())return;
      }
      // 切换批次后仍要更新任务总览，保留用户正在看的批次。
      await refreshTransfers();
      if(action==='import'&&viewing()){
        if(result.linked_labels)transferMessage("已核验关联 "+result.linked_labels+" 份 XML。"+[...result.errors,...(result.skip_reasons||[])].join("、"),!!(result.errors.length||result.skipped_groups));
        else if(transferJob.stereo_plan)status("已补登记 "+result.linked+" 景。请复核组片关联。"+result.errors.join("、"),!!result.errors.length);
        else reportIndexResult(result,transferMessage);
      }
    }catch(error){
      if(error.status===409&&sameTask()&&id===transferJob?.id&&['retry','resume'].includes(action))await refreshTransfers(id);
      if(sameTask()&&id===transferJob?.id)transferMessage(error.message,true);
    }
    finally{
      if(sameTask()){
        setTransferBusy(false);
        if(transferJob&&isTransferring(transferJob)&&id===transferJob.id){
          clearTimeout(transferTimer);transferTimer=setTimeout(()=>refreshTransfers(id),1250);
        }
      }
    }
  });
}
async function refreshImportedCatalog(result,focus){
  if(focus&&result.linked){
    $('catalog-search').value=catalogQuery='';catalogConditions={};catalogOffset=0;
  }
  try{await loadCatalog();}
  catch(error){result.errors.push('刷新本地输入失败。'+error.message);}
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
  const url=URL.createObjectURL(new Blob([window.recordJSON.stringify(transferJob)],{type:'application/json'}));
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
