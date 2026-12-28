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
  $('batch-close').disabled=running;
  for(const name of ['first','last','kind','labels'])$('batch-'+name).disabled=running||!batchPlan?.ids?.length;
  $('batch-save').disabled=$('batch-start').disabled=running||!batchPlan?.rangeValid;
  $('batch-view').hidden=running||!downloadCart?.file_count||!batchPlan?.cartReady;
  $('batch-stop').hidden=!running;
  $('batch-stop').disabled=false;
  $('batch-isolate').disabled=$('batch-pack').disabled=$('batch-split').disabled=running||!batchPlan?.ids?.length;
  for(const b of $('batch-previous').children)b.disabled=running;
  $('batch-series').hidden=!(batchPlan?.ids?.length>1);
  showBatchCapacity();
}
function resetBatchDialog(){
  batchPlan=null;batchStop=false;
  if($('batch-dialog').open)$('batch-dialog').close();
  for(const name of ['results','previous','receipts'])$('batch-'+name).replaceChildren();
  $('batch-first').value=$('batch-last').value='';
  batchControls(false);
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
  $('batch-capacity-row').hidden=batchPlan.ids.length===1&&free>=perScene;
  const suggest=$('batch-suggest'),resume=$('batch-continue');
  const hint=valid?`每景最多 ${perScene} 个文件，建议第 ${first}–${end} 景。`:
    free<perScene?'容量不足时请先核对待选文件，保存清单后再分批处理。':'';
  $('batch-capacity').textContent=`每份清单最多 1,000 个文件，还可新增 ${free} 个。${hint}`;
  suggest.hidden=!valid||$('batch-last').valueAsNumber===end;
  suggest.disabled=batchRunning;
  resume.hidden=batchResume?.key!==batchKey()||first===batchResume.next;
  if(!resume.hidden)resume.textContent=batchResume.until?
    `继续第 ${batchResume.next}–${batchResume.until} 景`:`从第 ${batchResume.next} 景继续`;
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
  previewSeries();
  showBatchCapacity();
  $('batch-results').replaceChildren();
  batchPlan.rangeValid=false;
  try{
    const {offset,last}=batchRange(),fragment=document.createDocumentFragment();
    batchPlan.cells=new Map();
    for(let index=offset;index<last;index++){
      const id=batchPlan.ids[index],row=node('tr'),cell=node('td','待处理');
      const name=batchPlan.scene_ids?.[index]||id.split(':').pop();
      row.append(node('td',String(index+1)),node('td',name+(batchPlan.outside.has(id)?' · 筛选外':'')),cell);
      batchPlan.cells.set(id,cell);fragment.append(row);
    }
    $('batch-results').append(fragment);batchPlan.rangeValid=true;
    $('batch-save').disabled=$('batch-start').disabled=false;
    const again=downloadManifest&&!downloadManifest.smart_selection&&!downloadManifest.series&&!manifestDifference(downloadManifest);
    $('batch-save').textContent=(again?'另存下载清单':'保存至下载清单')+`（${last-offset} 景）`;
    const partial=last-offset<batchPlan.ids.length;
    const {free,perScene}=batchCapacity();
    batchState((partial?`本次处理第 ${offset+1}–${last} 景，其余勾选请分批处理。`:'')+
      (downloadCart.file_count?`保留已有 ${downloadCart.file_count} 个待选文件。`:'')+
      (again?'保存将新建一份清单，已保存的清单保持不变。':'')+
      ((last-offset)*perScene>free?'去重后若仍超限，将停止加入并保留已处理项。':''));
  }catch(error){batchState(error.message,true);$('batch-save').disabled=$('batch-start').disabled=true;}
}
$('batch-open').addEventListener('click',async()=>{
  if(!onlineSession||onlineBusy||batchRunning||downloadBusy||!downloadCart)return;
  const plan={task:current.id,search:onlineSession,base:onlineBase(),epoch:downloadEpoch};
  $('batch-first').value=$('batch-last').value='';
  batchPlan=plan;
  $('batch-form').classList.toggle('needs-review',false);
  batchControls(false);
  const caution=$('batch-integrity');
  caution.hidden=!onlinePage.needs_repair&&!onlinePage.truncated;
  caution.textContent=onlinePage.needs_repair?'旧版范围检索可能漏景。可关闭此窗口，在检索条件中选择「按原范围补查」。继续保存只会使用已勾选的影像。':
    '检索尚未完成。可先补全检索，或继续保存已勾选的影像。';
  $('batch-save').textContent='保存至下载清单';
  $('batch-count').hidden=false;
  $('batch-count').textContent='正在读取跨页勾选…';$('batch-results').replaceChildren();
  $('batch-dialog').showModal();batchState('');
  try{
    const [snapshot,cart]=await Promise.all([api(plan.base+'/batch-files'),api(plan.base+'/download-cart')]);
    if(!batchCurrent(plan))return;
    if(cart.revision<downloadCart?.revision)throw Error('待选文件已变化，请重新打开批量窗口核对。');
    renderDownloadCart(cart);
    plan.cartReady=true;
    batchControls(false);
    if(snapshot.selection_key!==onlinePage.selection_key||snapshot.ids.length!==onlinePage.selected_count){
      $('batch-count').hidden=true;
      $('batch-form').classList.toggle('needs-review',true);
      batchState('勾选已变化，正在刷新检索结果…');
      await loadOnlinePage();
      if(batchCurrent(plan))batchState('勾选已变化，请关闭窗口核对当前检索结果后再保存。',true);
      return;
    }
    Object.assign(plan,snapshot,{revision:cart.revision});
    batchControls(false);
    const n=plan.ids.length;
    $('batch-isolate').checked=false;
    $('batch-pack').value=$('batch-labels').checked?500:1000;
    $('batch-series').open=n>Number($('batch-pack').value)||!!plan.series?.length;
    $('batch-receipts').replaceChildren();
    const outside=new Set(onlinePage.outside_selection);
    plan.outside=new Set(plan.ids.filter(id=>outside.has(plan.selection_aliases?.[id]??id)));
    const hidden=plan.outside.size;
    $('batch-count').hidden=n===1&&!hidden;
    $('batch-first').closest('.batch-settings').classList.toggle('single',n===1);
    $('batch-count').textContent=`跨页共勾选 ${n} 景。`+
      (hidden?`含筛选外 ${hidden} 景，请核对标记后再保存。`:'')+(n>1?'列表按影像 ID 排序。':'');
    $('batch-kind').querySelector('[value=map_projected]').disabled=!(snapshot.shadowcam_only??(onlinePage.criteria.source==='shadowcam'));
    if($('batch-kind').selectedOptions[0]?.disabled)$('batch-kind').value='raw';
    showPreviousSeries(plan);
    for(const name of ['first','last'])$('batch-'+name).max=n;
    $('batch-first').value=1;$('batch-last').value=Math.min(1000,n);
    if(!n){batchState('勾选已变化，请关闭后刷新检索结果。',true);return;}
    suggestBatchEnd();
    previewBatch();
  }catch(error){if(batchCurrent(plan)){$('batch-count').hidden=true;batchState(error.message,true);}}
});
for(const name of ['first','last','kind','labels'])$('batch-'+name).addEventListener('input',()=>{
  if(batchRunning||!batchPlan?.ids)return;
  if(name==='last')batchPlan.manualEnd=true;
  if(!batchPlan.manualEnd&&(name==='labels'||name==='first'))suggestBatchEnd();
  previewBatch();
});
$('batch-suggest').onclick=()=>{suggestBatchEnd();previewBatch();};
function previewSeries(){
  if(!batchPlan?.ids)return;
  const pack=$('batch-pack'),cap=$('batch-labels').checked?500:1000;
  if(pack.valueAsNumber>cap)pack.value=cap;
  pack.max=cap;
  const size=pack.valueAsNumber;
  $('batch-parts').textContent=Number.isInteger(size)&&size>0?
    `全部 ${batchPlan.ids.length} 景 · 预计 ${Math.ceil(batchPlan.ids.length/size)} 份`:`每份可选 1–${cap} 景`;
  // 拆批覆盖全部勾选，普通清单的起止序号不影响已保存的分批。
  const scope=[batchKey(),size,$('batch-isolate').checked].join('/');
  if(batchPlan.seriesScope!==scope)$('batch-receipts').replaceChildren();
  batchPlan.seriesScope=scope;
}
$('batch-isolate').onchange=$('batch-pack').oninput=previewSeries;
$('batch-size-form').onsubmit=e=>{e.preventDefault();$('batch-split').click();};
function showPreviousSeries(plan){
  const previous=$('batch-previous');
  previous.replaceChildren();previous.hidden=!plan.series?.length;
  for(const record of plan.series||[]){
    const option=Array.from($('batch-kind').options).find(o=>o.value===record.variant);
    if(!option||option.disabled)continue;
    const action=record.position<plan.ids.length?'继续拆批':'查看已有分批清单';
    const b=node('button',action+' · '+record.position+'/'+plan.ids.length+' 景 · 每份 '+record.size+' 景 · '+
      option.textContent+(record.include_labels?' · 含配套标签':' · 仅主文件')+(record.isolate?' · 跳过异常':''));
    b.type='button';
    b.onclick=()=>{
      if(!batchCurrent(plan)||batchRunning||downloadBusy)return;
      $('batch-kind').value=record.variant;$('batch-labels').checked=record.include_labels;
      $('batch-pack').value=record.size;$('batch-isolate').checked=!!record.isolate;
      previewBatch();
      $('batch-split').click();
    };
    previous.append(b);
  }
}
function receiptButton(plan,part){
  const b=node('button',`第 ${part.number} 份 · ${part.first}–${part.last} 景 · ${part.files} 文件`);
  b.type='button';
  b.onclick=async()=>{
    if(batchRunning||!batchCurrent(plan)||!confirmLocalReset('查看分批清单'))return;
    try{
      await loadDownloadPreparation(part.id);
      if(!batchCurrent(plan)||!$('batch-dialog').open||downloadManifest?.id!==part.id)return;
      selectSeries(downloadManifest);
      $('batch-dialog').close();$('analysis-dialog').close();
      window.workbenchView.show('manifest-panel');
    }catch(e){if(batchCurrent(plan))batchState(e.message,true);}
  };
  if(part.id)$('batch-receipts').append(b);
  if(part.issues?.length){
    const box=node('details');
    box.append(node('summary','第 '+part.number+' 份 · 跳过 '+part.issues.length+' 景 · 展开补选'));
    box.ontoggle=()=>{
      if(!box.open||box.children.length>1)return;
      for(const issue of part.issues){
        const retry=node('button','单独补选第 '+issue.index+' 景');
        retry.type='button';
        retry.onclick=()=>{
          if(batchRunning||!batchCurrent(plan))return;
          $('batch-first').value=$('batch-last').value=issue.index;
          plan.manualEnd=true;
          $('batch-series').open=false;
          previewBatch();
          batchState('已定位 '+issue.id+'，请核对类型后单独保存。其他分批清单保留。');
          $('batch-kind').focus();
        };
        box.append(node('p',issue.id+' · '+issue.error),retry);
      }
    };
    $('batch-receipts').append(box);
  }
}
$('batch-split').onclick=async()=>{
  const plan=batchPlan,size=$('batch-pack').valueAsNumber;
  if(!batchCurrent(plan)||batchRunning||downloadBusy||!plan.ids?.length)return;
  if(!Number.isInteger(size)||size<1||size>Number($('batch-pack').max))
    return batchState('请填写有效的每份景数。',true);
  if(!confirmLocalReset('保存分批清单'))return;
  const spec={variant:$('batch-kind').value,include_labels:$('batch-labels').checked,size,
    selection_sha256:plan.selection_sha256};
  if($('batch-isolate').checked)spec.isolate=true;
  const step=position=>api(plan.base+'/batch-series','POST',{...spec,position});
  batchStop=false;cartControls(true);batchControls(true);
  try{
    const {position,total,receipts}=await step(-1);
    if(!batchCurrent(plan))return;
    $('batch-receipts').replaceChildren();
    for(const receipt of receipts)receiptButton(plan,receipt);
    let next=position;
    const progress=()=> '已保存 '+receipts.filter(r=>r.id).length+' 份清单'+
      (spec.isolate?' · 已封存批次跳过 '+receipts.reduce((n,r)=>n+(r.skipped||0),0)+' 景':'');
    if(next<total&&!batchStop&&!confirm(`按「${$('batch-kind').selectedOptions[0].textContent}」处理全部勾选 ${total} 景，含筛选外记录。共 ${Math.ceil(total/size)} 份，从第 ${next+1} 景读取产品页。保留普通待选，不下载影像。继续吗？`))
      return batchState('已取消本次拆批。已保存的清单保留。');
    while(next<total&&!batchStop&&batchCurrent(plan)){
      batchState(`正在读取产品页 · ${next} / ${total} 景 · ${progress()}`);
      const r=await step(next);
      if(!batchCurrent(plan))return;
      if(r.receipt){receipts.push(r.receipt);receiptButton(plan,r.receipt);}
      if(r.stopped||r.position<=next)throw Error(r.stopped||'进度没有更新，请重新核对。');
      next=r.position;
    }
    if(!batchCurrent(plan))return;
    batchState(`${next===total?'已完成':'已暂停'} · ${next} / ${total} 景 · ${progress()}。可点上方清单核对，未启动下载。`);
  }catch(e){if(batchCurrent(plan))batchState(e.message,true);}
  finally{
    if(batchCurrent(plan)){
      try{
        const fresh=await api(plan.base+'/batch-files');
        if(batchCurrent(plan)){
          if(fresh.selection_sha256===plan.selection_sha256){
            plan.series=fresh.series;showPreviousSeries(plan);
          }else await obsoleteBatch(plan,'勾选已变化。已保存的分批清单保留。');
        }
      }catch(e){if(batchCurrent(plan))batchState(e.message,true);}
      if(batchCurrent(plan)&&$('batch-receipts').children.length){
        try{await loadDownloadPreparation(downloadManifest?.id);}catch(e){if(batchCurrent(plan))batchState(e.message,true);}
      }
    }
    if(plan.epoch===downloadEpoch){cartControls(false);batchControls(false);}
  }
};
$('batch-continue').onclick=()=>{
  if(!batchCurrent(batchPlan)||batchResume?.key!==batchKey())return;
  $('batch-first').value=$('batch-last').value=batchResume.next;
  if(batchResume.until){
    $('batch-last').value=batchResume.until;
    batchPlan.manualEnd=true;
  }else suggestBatchEnd();
  previewBatch();
};
$('batch-view').addEventListener('click',()=>{
  if(batchRunning||!batchCurrent(batchPlan)||!batchPlan.cartReady||!downloadCart?.file_count)return;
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
async function obsoleteBatch(plan,reason,saveConflict=false){
  plan.rangeValid=false;
  delete plan.ids;
  $('batch-count').hidden=true;
  $('batch-results').replaceChildren();
  $('batch-form').classList.toggle('needs-review',true);
  batchState('正在核对勾选与待选文件…');
  if(saveConflict)await refreshChangedCart(plan.epoch);
  if(!batchCurrent(plan))return;
  let listError='';
  try{await loadOnlinePage();}
  catch(error){listError='无法刷新勾选。'+error.message;}
  if(!batchCurrent(plan))return;
  if(saveConflict){
    const changed=downloadCart?.revision!==plan.revision;
    const what=downloadCart?.unavailable?'待选文件或勾选':changed?'待选文件':'勾选';
    reason=what+'已变化，未保存清单。';
  }
  const count=downloadCart?.file_count;
  const currentFiles=downloadCart?.unavailable?'暂时无法读取待选文件，请关闭后重试。':
    count?'请核对当前待选的 '+count+' 个文件，或关闭窗口重新选择影像。':'当前没有待选文件。请关闭窗口重新选择影像。';
  batchState(reason+(listError||currentFiles),true);
}
$('batch-form').addEventListener('submit',async event=>{
  event.preventDefault();
  const plan=batchPlan,save=event.submitter!==$('batch-start');
  if(!batchCurrent(plan)||downloadBusy||batchRunning)return;
  previewBatch();
  if($('batch-start').disabled||(save&&!confirmLocalReset('保存清单')))return;
  const {offset,last}=batchRange(),variant=$('batch-kind').value,labels=$('batch-labels').checked;
  let next=offset,failed=0,added=0,reason='',conflict=false;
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
  }catch(error){reason=error.message;conflict=error.status===409;}
  try{
    if(!batchCurrent(plan))return;
    const cart=await api(plan.base+'/download-cart');
    if(!batchCurrent(plan))return;
    if(plan.revision!==cart.revision){conflict=true;reason||='文件选择已变化。';}
    plan.revision=cart.revision;
    if(cart.revision>=downloadCart.revision)renderDownloadCart(cart);
    if(conflict){await obsoleteBatch(plan,reason);return;}
    const complete=!batchStop&&!failed&&!reason&&next===last&&cart.file_count;
    const limited=reason.includes('清单容量');
    // 只提示连续完成的范围。换任务、勾选、产品或标签时不沿用不同列表中的序号。
    const until=plan.manualEnd&&next<last?last:null;
    const resume=next<plan.ids.length?{key:batchKey(),next:next+1,until}:null;
    const more=next<plan.ids.length?` 剩余勾选可从第 ${next+1} 景继续。`:'';
    if(save&&complete){
      $('batch-stop').hidden=true;
      batchState('正在保存下载清单…');
      const manifest=await saveDownloadManifest(cart.revision,plan.selection_sha256);
      if(!batchCurrent(plan))return;
      batchResume=resume;
      $('batch-dialog').close();
      const message=`已保存下载清单 · ${manifest.file_count} 个文件 · ${downloadSizeSummary(manifest)} · 未开始下载`+more;
      status(message);
      $('batch-dialog').dispatchEvent(new CustomEvent('manifest-saved',{detail:message}));
      return;
    }
    if(!failed&&(complete||limited||(batchStop&&!reason&&next<last))&&next>offset)batchResume=resume;
    if(complete){
      const change=added?`已加入 ${added} 个待选文件`:'所选文件均已在待选列表中';
      batchState(`${change}，共 ${cart.file_count} 个文件，${downloadSizeSummary(cart)}。尚未生成新清单。`+more);
      return;
    }
    const pending=next<last?` 第 ${next+1} 景起尚未处理。`:'';
    if(limited)reason='清单容量不足。请点「核对待选文件」→「生成并保存清单」，确认保存后再手动「清空待选」，返回本次检索继续。';
    const hint=cart.file_count?` 共 ${cart.file_count} 个待选文件，${downloadSizeSummary(cart)}。`:'';
    batchState(`${batchStop?'已停止。':''}未生成新清单。已处理 ${next-offset} / ${last-offset} 景，新增 ${added} 项，需核对 ${failed} 景。${reason}${pending}${hint}`,!!reason||failed>0);
  }catch(error){
    if(batchCurrent(plan)){
      if(error.status===409)await obsoleteBatch(plan,error.message,true);
      else batchState(error.message+' 请在下载清单中核对文件选择。',true);
    }
  }finally{
    if(plan.epoch===downloadEpoch){cartControls(false);batchControls(false);}
  }
});
$('download-clear').addEventListener('click',async()=>{
  if(downloadBusy||!downloadCart?.file_count||!confirm('清空当前文件选择？已保存清单、检索勾选、本地文件和下载批次都会保留。'))return;
  const epoch=downloadEpoch;
  cartControls(true);
  try{
    const cart=await api(onlineBase()+'/clear-cart','POST',{expected_revision:downloadCart.revision});
    if(epoch===downloadEpoch){renderDownloadCart(cart);status('已清空当前文件选择，历史清单和已有下载均保留');}
  }catch(error){await cartFailure(error,epoch);}
  finally{if(epoch===downloadEpoch)cartControls(false);}
});
