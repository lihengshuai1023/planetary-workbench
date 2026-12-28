"use strict";
// A history selection opens a run. Only the two-step operation below changes
// the task's preferred result. The server rechecks the evidence on confirmation.
(()=>{
  const node=(tag,text,cls)=>{
    const n=document.createElement(tag);
    if(text)n.textContent=text;
    if(cls)n.className=cls;
    return n;
  };
  const heightNote="旧高程检验只对应原版 DEM，请核对所选版本自身的检验记录。";
  const hasHeightCheck=rows=>rows.some(r=>r.mode==="height_check");
  const digest=h=>typeof h==="string"&&/^[0-9a-f]{64}$/.test(h);
  const runId=id=>typeof id==="string"&&/^[0-9a-f]{32}$/.test(id);
  const distinct=(rows,valid)=>Array.isArray(rows)&&rows.every(r=>r&&valid(r))&&new Set(rows.map(r=>r.id)).size===rows.length;
  function same(a,b){
    if(a===b)return true;
    return !!a&&!!b&&typeof a==="object"&&typeof b==="object"&&Array.isArray(a)===Array.isArray(b)&&
      Object.keys(a).length===Object.keys(b).length&&Object.keys(a).every(k=>Object.hasOwn(b,k)&&same(a[k],b[k]));
  }
  function matches(p,body,owner){
    if(!digest(p?.receipt)||p.task_id!==owner||p.revision!==body.revision||
       p.base_version!==body.version||p.restore!==body.restore||
       !distinct(p.affected,r=>runId(r.id)&&typeof r.title==="string"&&r.id!==body.id))return false;
    const v=p.product;
    if(body.id===null)return v===null&&!p.affected.length;
    return runId(v?.id)&&v.id===body.id&&v.revision===body.revision&&v.hash===body.hash&&
      digest(v.hash)&&v.attempt===body.attempt&&digest(v.signature)&&typeof v.title==="string"&&
      distinct(v.sources,r=>runId(r.id)&&r.id!==v.id&&digest(r.hash))&&
      distinct(v.outputs,r=>typeof r.id==="string"&&r.id&&digest(r.sha256)&&Number.isSafeInteger(r.size)&&r.size>0)&&v.outputs.length>0;
  }
  const btn=(text,fn,key)=>{
    const b=node("button",text);
    b.type="button";
    if(key)b.id="prod-product-"+key;
    b.onclick=fn;
    return b;
  };
  let key=null,generation=0;
  function clear(){
    key=null;++generation;
    const root=$("prod-product");
    if(root){root.replaceChildren();root.hidden=true;}
  }
  function show(run,versions,items,refresh){
    const root=$("prod-product");
    if(!root||!current)return clear();
    const owner=current.id,revision=current.revision,id=run?.id;
    const version=versions?.version||0,product=versions?.product,opts=run?.snapshot?.options||{};
    // 复用当前任务菜单的短名称。历史中的旧尝试不能借用后来重跑的匹配方式。
    const menu=new Map(Array.from($("prod-runs")?.options||[],o=>[o.value,o.dataset?.method]));
    function label(p){
      if(!p)return "按时间查看";
      const sameRun=p.hash&&items.some(i=>i.id===p.id&&i.hash===p.hash&&i.attempt===p.attempt);
      const method=sameRun?menu.get(p.id):null;
      const purpose=p.mode==="height_check"&&!p.title.includes("高程检验")?"高程检验":"";
      return [method,p.title,p.id.slice(0,8),purpose,p.indirect==="calibration"?"调权依据关联":""].filter(Boolean).join(" · ");
    }
    const last=run?.completed?.at(-1);
    const formal=run?.completed?.filter(s=>(s.kind===last?.kind||opts.mode==="stereo_dom"&&s.kind==="dem")&&!s.result?.candidate)||[];
    const complete=formal.length&&formal.every(s=>{
      const files=s.files?.filter(f=>f.role==="product"),r=s.result?.raster,n=r?.valid_pixels;
      return Number.isSafeInteger(n)&&n>0&&(!("area_pixels" in r)||(Number.isSafeInteger(r.area_pixels)&&r.area_pixels>=n))&&
        files?.length===1&&digest(files[0].sha256)&&files[0].name?.endsWith(".tif")&&Number.isSafeInteger(files[0].size)&&files[0].size>0;
    })&&(opts.mode!=="stereo_dom"||formal.some(s=>s.kind==="dem"));
    const outputs=complete?formal.map(s=>{
      const {sha256,size}=s.files.find(f=>f.role==="product");
      return {id:s.id,sha256,size};
    }):[];
    const eligible=complete&&run?.status==="succeeded"&&run.revision===revision&&
      !Object.keys(run.invalid_steps||{}).length&&["dem","ortho","geometry","mosaic","dom_fusion"].includes(last?.kind)&&
      !last.result?.candidate&&!["trial","trial_pairs","pairs"].some(k=>k in opts);
    if((versions&&versions.task_id!==owner)||(run&&run.task_id!==owner)||versions?.unreadable){
      clear();root.hidden=false;
      root.append(node("span",versions?.unreadable?versions.reason:"成果版本与当前任务不符，请刷新运行记录。","error"));
      return;
    }
    if(!eligible&&!version)return clear();
    // Do not dismiss the preview or move keyboard focus on a background poll.
    const stamp=JSON.stringify([owner,revision,id,run?.hash,run?.attempt,eligible,version,versions?.ready,versions?.reason,
      product?.signature,versions?.unreadable_history,outputs,
      versions?.history?.map(p=>[p.version,items.find(i=>i.id===p.id)?.attempt])]);
    if(key===stamp)return;
    clear();key=stamp;root.hidden=false;
    const ticket=generation;
    const alive=()=>generation===ticket&&key===stamp&&current?.id===owner&&current.revision===revision&&
      (!id||$("prod-runs").value===id);
    const row=node("div",null,"button-row"),message=node("span",null,"prod-note"),review=node("div");
    message.setAttribute("role","status");
    root.append(row,message,review);
    const busy=value=>row.querySelectorAll("button,select").forEach(b=>{b.disabled=value;});
    function reset(note="",bad=false){
      review.replaceChildren();busy(false);message.textContent=note;message.classList.toggle("error",bad);
    }
    const forTask=()=>!dirty&&!saving;
    const check="请先保存任务更改，再核对成果版本。";
    function recheck(reason){
      reset(reason+" 请刷新记录后核对。",true);
      busy(true);
      review.append(btn("刷新采用记录",()=>{if(alive()){key=null;refresh(id);}},"refresh"));
    }
    async function preview(item,trigger,restore=null){
      if(!alive())return;
      if(!forTask())return reset(check,true);
      reset("正在核对来源和关联运行…");busy(true);
      const action=item?(restore?"恢复":"采用"):"取消采用";
      const body={revision,version,id:item?.id??null,hash:item?.hash??null,attempt:item?.attempt??null,restore};
      const url="tasks/"+owner+"/workflow-product";
      try{
        const p=await api(url,"POST",{...body,action:"preview"});
        if(!alive())return;
        if(!forTask())return reset(check,true);
        if(!matches(p,body,owner)||!same(p.old,product??null)||
           (restore&&p.product.signature!==versions.history.find(v=>v.version===restore)?.signature)||
           (item&&item===run&&(!same(p.product.outputs,outputs)||p.product.mode!==opts.mode)))
          return recheck("预览与当前任务或所选成果不符，已停止确认。");
        message.textContent=label(p.old)+" → "+label(p.product);
        review.append(node("p",p.product?"任务总览将优先显示所选成果，后续试算不会自动替换。保留原文件和运行历史，精度需另行检验。":
          "任务总览将按时间查找相关运行，所有成果及采用历史仍保留，可随时恢复。","prod-note"));
        if(p.product)review.append(node("p","主成果 "+p.product.outputs.length+" 份 · 上游运行 "+p.product.sources.length+" 项。确认时会校验主文件摘要。","prod-note"));
        const warnHeight=hasHeightCheck(p.affected);
        if(p.affected.length){
          if(warnHeight){
            const notice=node("p",heightNote,"prod-warning");
            notice.id="prod-product-height";review.append(notice);
          }
          const list=node("details");
          list.open=p.affected.length<5;
          list.append(node("summary",p.affected.length+" 个关联运行仍使用原版本，需复核后再更新"));
          for(const hit of p.affected)list.append(node("p",label(hit)));
          review.append(list);
        }
        const buttons=node("div",null,"button-row");
        const yes=btn("确认"+action,async()=>{
          if(!alive())return;
          if(!forTask())return reset(check,true);
          review.replaceChildren();
          message.textContent="正在核验并保存，请稍候…";
          try{
            const saved=await api(url,"POST",{...body,action:"confirm",receipt:p.receipt});
            if(!alive())return;
            if(!matches(saved,body,owner)||saved.version!==version+1||saved.receipt!==p.receipt||
                !same(saved.product,p.product)||!same(saved.affected,p.affected))
              return recheck("保存回执与预览不一致，采用状态待确认。");
            status("已"+action+" · 采用记录 v"+saved.version+"。原文件和历史运行已保留。");
            key=null;
            await refresh(item?.id||id);
          }catch(e){if(alive())recheck(e.message);}
        },"confirm");
        yes.className="primary";
        if(warnHeight)yes.setAttribute("aria-describedby","prod-product-height");
        buttons.append(yes,btn("暂不更改",()=>{reset();trigger.focus();},"back"));
        review.append(buttons);yes.focus();
      }catch(e){if(alive())reset(e.message,true);}
    }
    if(product){
      row.append(node("strong",(versions.ready?"已采用":"采用记录待复核")+" v"+version+" · "+label(product)));
      if(!versions.ready)row.append(node("span",versions.reason||"请复核原记录","error"));
      if(product.id!==id&&items.some(r=>r.id===product.id))row.append(btn("查看已采用版本",()=>refresh(product.id),"view"));
    }
    if(versions?.unreadable_history?.length)row.append(node("span","以下采用记录无法核对，已跳过 v"+versions.unreadable_history.join("、v"),"error"));
    if(eligible&&(product?.id!==id||!versions.ready))row.append(btn("采用为当前成果",e=>preview(run,e.currentTarget),"adopt"));
    const prior=(versions?.history||[]).filter(p=>p.id!==product?.id);
    if(prior.length||product){
      const more=node("details");
      more.append(node("summary","采用历史与回退"));
      for(const p of prior){
        const old=items.find(i=>i.id===p.id),line=node("div",null,"button-row");
        line.append(node("span","v"+p.version+" · "+label(p)+" · 任务版本 "+p.revision));
        if(old){
          line.append(btn("查看",()=>refresh(p.id)));
          if(p.hash!==old.hash||p.attempt!==old.attempt||old.status!=="succeeded")
            line.append(node("span","原运行已变化，仅供查看","prod-note"));
          else if(p.revision===revision)line.append(btn("恢复 v"+p.version,e=>preview(old,e.currentTarget,p.version)));
          else line.append(node("span","任务已变更，仅供查看","prod-note"));
        }else line.append(node("span","原运行缺失","error"));
        more.append(line);
      }
      if(product)more.append(btn("取消采用，按时间查看",e=>preview(null,e.currentTarget),"release"));
      row.append(more);
      if(versions.affected?.length){
        const links=node("details");
        links.append(node("summary","采用时仍引用原版本的 "+versions.affected.length+" 个运行"));
        if(hasHeightCheck(versions.affected))links.append(node("p",heightNote,"prod-note"));
        for(const hit of versions.affected){
          links.append(items.some(r=>r.id===hit.id)?btn("查看 "+label(hit),()=>refresh(hit.id)):
            node("span",label(hit)+" · 原运行缺失","prod-note"));
        }
        row.append(links);
      }
    }
  }
  window.workflowProduct={show,clear};
})();
