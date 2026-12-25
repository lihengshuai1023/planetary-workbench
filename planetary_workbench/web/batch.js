"use strict";
// 跟随任务、检索与勾选快照。每组保存一次，关闭窗口不会继续读取下一组。
let batchPlan=null,batchRunning=false,batchStop=false;
const batchFileLimit=1000;
let batchResume=null;
const batchCurrent=plan=>plan&&plan===batchPlan&&plan.epoch===downloadEpoch&&plan.task===current?.id&&plan.search===onlineSession;
function batchState(text,error=false){
  $('batch-status').textContent=text;
  $('batch-status').classList.toggle('error',error);
}
function batchControls(running){
  batchRunning=running;
  for(const name of ['first','last','kind','labels','close'])$('batch-'+name).disabled=running;
  $('batch-save').disabled=$('batch-start').disabled=running||!batchPlan?.ids?.length;
  $('batch-view').hidden=running||!downloadCart?.file_count;
  $('batch-stop').hidden=!running;
  $('batch-stop').disabled=false;
  showBatchCapacity();
}
function batchKey(){
  return [batchPlan.task,batchPlan.search,batchPlan.selection_sha256,$('batch-kind').value,$('batch-labels').checked].join('/');
}
// 建议范围按最保守情形计算，是否已选及有无同名标签以产品页为准。
function batchCapacity(){
  const free=Math.max(0,batchFileLimit-downloadCart.file_count);
  const first=$('batch-first').valueAsNumber,perScene=$('batch-labels').checked?2:1;
  const count=Math.floor(free/perScene);
  const end=Math.min(batchPlan.ids.length,first+count-1);
  return {free,first,perScene,end,valid:count&&Number.isInteger(first)&&first>=1&&first<=end};
}
function showBatchCapacity(){
  $('batch-capacity-row').hidden=!batchPlan?.ids?.length;
  if(!batchPlan?.ids?.length||!downloadCart)return;
  const {free,first,perScene,end,valid}=batchCapacity();
  const suggest=$('batch-suggest'),resume=$('batch-continue');
  const hint=valid?`每景最多 ${perScene} 个文件，建议第 ${first}–${end} 景。`:
    free<perScene?'容量不足时请先查看下载清单，保存已有文件后再分批处理。':'';
  $('batch-capacity').textContent=`每份清单最多 1,000 个文件，还可新增 ${free} 个。${hint}`;
  suggest.hidden=!valid||$('batch-last').valueAsNumber===end;
  suggest.disabled=batchRunning;
  resume.hidden=batchResume?.key!==batchKey()||first===batchResume.next;
  if(!resume.hidden)resume.textContent=`从第 ${batchResume.next} 景继续`;
  resume.disabled=batchRunning||!free;
}
function suggestBatchEnd(){
  const {valid,end}=batchCapacity();
  if(valid)$('batch-last').value=end;
  batchPlan.manualEnd=false;
}
function batchRange(){
  const first=$('batch-first').valueAsNumber,last=$('batch-last').valueAsNumber;
  if(!Number.isInteger(first)||!Number.isInteger(last)||first<1||last<first||last>batchPlan.ids.length)
    throw new Error('请核对起止序号，范围应在本次勾选列表内。');
  if(last-first>=1000)throw new Error('一次最多处理 1,000 条勾选，请缩小范围。');
  return {offset:first-1,last};
}
function previewBatch(){
  if(batchRunning||!batchPlan?.ids)return;
  showBatchCapacity();
  $('batch-results').replaceChildren();
  try{
    const {offset,last}=batchRange(),fragment=document.createDocumentFragment();
    batchPlan.cells=new Map();
    for(let index=offset;index<last;index++){
      const id=batchPlan.ids[index],row=node('tr'),cell=node('td','待处理');
      const name=batchPlan.scene_ids?.[index]||id.split(':').pop();
      row.append(node('td',String(index+1)),node('td',name+(batchPlan.outside.has(id)?' · 筛选外':'')),cell);
      batchPlan.cells.set(id,cell);fragment.append(row);
    }
    $('batch-results').append(fragment);$('batch-save').disabled=$('batch-start').disabled=false;
    $('batch-save').textContent=`保存至下载清单（${last-offset} 景）`;
    const partial=last-offset<batchPlan.ids.length;
    const {free,perScene}=batchCapacity();
    batchState(`本次${partial?'仅':''}处理第 ${offset+1}–${last} 景，共 ${last-offset} 景。`+
      (partial?'其余勾选请分批处理。':'')+`保留当前清单中的 ${downloadCart.file_count} 个文件。`+
      ((last-offset)*perScene>free?'去重后若仍超限，将停止加入并保留已处理项。':''));
  }catch(error){batchState(error.message,true);$('batch-save').disabled=$('batch-start').disabled=true;}
}
$('batch-open').addEventListener('click',async()=>{
  if(!onlineSession||onlineBusy||batchRunning||downloadBusy||!downloadCart)return;
  const plan={task:current.id,search:onlineSession,base:onlineBase(),epoch:downloadEpoch};
  batchPlan=plan;batchControls(false);
  const caution=$('batch-integrity');
  caution.hidden=!onlinePage.needs_repair&&!onlinePage.truncated;
  caution.textContent=onlinePage.needs_repair?'旧版范围检索可能漏景。可关闭此窗口，在检索条件中选择「按原范围补查」。继续保存只会使用已勾选的影像。':
    '检索尚未完成。可先补全检索，或继续保存已勾选的影像。';
  $('batch-save').textContent='保存至下载清单';
  $('batch-count').textContent='正在读取跨页勾选…';$('batch-results').replaceChildren();
  $('batch-dialog').showModal();batchState('');
  try{
    const [snapshot,cart]=await Promise.all([api(plan.base+'/batch-files'),api(plan.base+'/download-cart')]);
    if(!batchCurrent(plan))return;
    Object.assign(plan,snapshot,{revision:cart.revision});renderDownloadCart(cart);
    batchControls(false);
    const n=plan.ids.length;
    plan.outside=new Set(onlinePage.outside_selection);
    const hidden=plan.ids.filter(id=>plan.outside.has(id)).length;
    $('batch-count').textContent=`跨页共勾选 ${n} 景，包含筛选外 ${hidden} 景。列表按影像 ID 排序。`+
      (hidden?'筛选不会取消勾选，请核对标记后再保存。':'');
    $('batch-kind').querySelector('[value=map_projected]').disabled=onlinePage.criteria.source!=='shadowcam';
    if($('batch-kind').selectedOptions[0]?.disabled)$('batch-kind').value='raw';
    for(const name of ['first','last'])$('batch-'+name).max=n;
    $('batch-first').value=1;$('batch-last').value=Math.min(1000,n);
    if(!n){batchState('勾选已变化，请关闭后刷新检索结果。',true);return;}
    suggestBatchEnd();
    previewBatch();
  }catch(error){if(batchCurrent(plan))batchState(error.message,true);}
});
for(const name of ['first','last','kind','labels'])$('batch-'+name).addEventListener('input',()=>{
  if(batchRunning||!batchPlan?.ids)return;
  if(name==='last')batchPlan.manualEnd=true;
  if(!batchPlan.manualEnd&&(name==='labels'||name==='first'))suggestBatchEnd();
  previewBatch();
});
$('batch-suggest').onclick=()=>{suggestBatchEnd();previewBatch();};
$('batch-continue').onclick=()=>{
  if(!batchCurrent(batchPlan)||batchResume?.key!==batchKey())return;
  $('batch-first').value=$('batch-last').value=batchResume.next;
  suggestBatchEnd();previewBatch();
};
$('batch-view').addEventListener('click',()=>{
  if(batchRunning||!batchCurrent(batchPlan))return;
  $('batch-dialog').close();
  if($('analysis-dialog').open)$('analysis-dialog').close();
  window.workbenchView?.show('manifest-panel');
});
$('batch-dialog').addEventListener('close',()=>{if(!$('batch-dialog').open)batchPlan=null;});
function requestBatchStop(){
  if($('batch-stop').hidden)return;
  batchStop=true;$('batch-stop').disabled=true;
  batchState('正在保存当前组，稍后停止。');
}
$('batch-dialog').addEventListener('cancel',event=>{
  if(batchRunning){event.preventDefault();requestBatchStop();}
});
$('batch-stop').addEventListener('click',requestBatchStop);
$('batch-form').addEventListener('submit',async event=>{
  event.preventDefault();
  const plan=batchPlan,save=event.submitter!==$('batch-start');
  if(!batchCurrent(plan)||downloadBusy||batchRunning)return;
  previewBatch();
  if($('batch-start').disabled)return;
  const {offset,last}=batchRange(),variant=$('batch-kind').value,labels=$('batch-labels').checked;
  let next=offset,failed=0,added=0,reason='';
  batchStop=false;cartControls(true);batchControls(true);
  try{
    while(next<last&&!batchStop&&batchCurrent(plan)){
      const count=Math.min(last-next,plan.batch_size);
      batchState(`正在处理第 ${next+1} 至 ${next+count} 条 · 已完成 ${next-offset} / ${last-offset} 条`);
      const reply=await api(plan.base+'/batch-files','POST',{
        selection_sha256:plan.selection_sha256,expected_revision:plan.revision,variant,
        include_labels:labels,offset:next,count
      });
      if(!batchCurrent(plan))break;
      plan.revision=reply.revision;
      for(const item of reply.results){
        const cell=plan.cells.get(item.id);
        if(item.error){failed++;cell.textContent=item.error;cell.classList.add('error');}
        else{
          added+=item.added;
          const size=item.bytes==null&&!item.estimated_bytes?'大小未知':downloadSizeText(item);
          cell.textContent=item.filename+' · '+size+(item.added?' · 新增 '+item.added+' 项':' · 已选')+
            (labels&&!item.label_listed?' · 未列出独立标签':'');
        }
        next++;
      }
      if(reply.stopped||!reply.results.length){reason=reply.stopped||'未能继续处理';break;}
    }
  }catch(error){reason=error.message;}
  try{
    if(!batchCurrent(plan))return;
    const cart=await api(plan.base+'/download-cart');
    if(!batchCurrent(plan))return;
    if(plan.revision!==cart.revision&&!reason)reason='文件选择已变化，请核对后重试。';
    plan.revision=cart.revision;
    renderDownloadCart(cart);
    const complete=!batchStop&&!failed&&!reason&&next===last&&cart.file_count;
    const limited=reason.includes('清单容量');
    // 只提示连续完成的范围。换任务、勾选、产品或标签时不沿用不同列表中的序号。
    if(!failed&&(complete||limited)&&next>offset){
      batchResume=next<plan.ids.length?{key:batchKey(),next:next+1}:null;
    }
    const more=next<plan.ids.length?` 剩余勾选可从第 ${next+1} 景继续。`:'';
    if(save&&complete){
      $('batch-stop').hidden=true;
      batchState('正在保存下载清单…');
      const manifest=await saveDownloadManifest(cart.revision);
      if(!batchCurrent(plan))return;
      $('batch-dialog').close();
      const message=`已保存下载清单 · ${manifest.file_count} 个文件 · ${downloadSizeSummary(manifest)} · 未开始下载`+more;
      status(message);
      $('batch-dialog').dispatchEvent(new CustomEvent('manifest-saved',{detail:message}));
      return;
    }
    if(complete){
      const change=added?`已加入 ${added} 个待选文件`:'所选文件均已在待选列表中';
      batchState(`${change}，共 ${cart.file_count} 个文件，${downloadSizeSummary(cart)}。尚未生成新清单。`+more);
      return;
    }
    const pending=next<last?` 第 ${next+1} 景起尚未处理。`:'';
    if(limited)reason='清单容量不足。请点「查看下载清单」→「生成并保存清单」，确认保存后再手动「清空全部」，返回本次检索继续。';
    const hint=cart.file_count?` 当前清单共 ${cart.file_count} 个文件，${downloadSizeSummary(cart)}。`:'';
    batchState(`${batchStop?'已停止。':''}未生成新清单。已处理 ${next-offset} / ${last-offset} 景，新增 ${added} 项，需核对 ${failed} 景。${reason}${pending}${hint}`,!!reason||failed>0);
  }catch(error){
    if(batchCurrent(plan))batchState(error.message+' 请在下载清单中核对文件选择。',true);
  }finally{
    if(plan.epoch===downloadEpoch)cartControls(false);
    batchControls(false);
  }
});
$('download-clear').addEventListener('click',async()=>{
  if(downloadBusy||!downloadCart?.file_count||!confirm('清空当前文件选择？已保存清单、检索勾选、本地文件和下载批次都会保留。'))return;
  const epoch=downloadEpoch;
  cartControls(true);
  try{
    const cart=await api(onlineBase()+'/clear-cart','POST',{expected_revision:downloadCart.revision});
    if(epoch===downloadEpoch){renderDownloadCart(cart);status('已清空当前文件选择，历史清单和已有下载均保留');}
  }catch(error){if(epoch===downloadEpoch)fail(error);}
  finally{if(epoch===downloadEpoch)cartControls(false);}
});
