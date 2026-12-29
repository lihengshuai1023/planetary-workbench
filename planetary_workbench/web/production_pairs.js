"use strict";
(() => {
  const el = key => $("prod-pair-"+key);
  const button = (text,action) => {
    const b=node("button",text);b.type="button";b.onclick=action;return b;
  };
  function option(select,text,value){
    const opt=node("option",text);opt.value=value;select.append(opt);
  }
  const observation=c=>c.product_id.replace(/[LRS][EC]?$/,"");
  const pairKey=(a,b)=>JSON.stringify([a,b].sort());
  const used=rows=>new Set(rows.flatMap(r=>[r.left,r.right]));
  const instrument=c=>c.sensor==="nac"?"NAC":"ShadowCam";
  function compatible(a,b){
    return a&&b&&a.sensor===b.sensor&&a.group===b.group&&observation(a)!==observation(b);
  }
  // 相机初始化会生成新的本地文件 ID。只采用相机标签中的完整观测编号，保留左右片。
  function resolveCamera(item,cameras){
    if(!item.local.available)return;
    const direct=cameras.find(c=>c.image_id===item.local.id);
    if(!/^M[0-9]{9,10}[LRS]$/.test(item.scene))return direct;
    const sensor=item.scene.endsWith("S")?"shadowcam":"nac";
    const matchesScene=c=>c.sensor===sensor&&c.product_id?.toUpperCase().replace(/[EC]$/,"")===item.scene;
    if(direct)return matchesScene(direct)?direct:undefined;
    const matches=cameras.filter(matchesScene);
    return matches.length===1?matches[0]:undefined;
  }
  function networkLinks(plan,images){
    if(!plan?.groups||plan.stale||plan.historical||plan.options.mode==="single")return [];
    const pending=new Set(plan.pending||[]);
    const indices=new Map(plan.items.map(i=>[i.scene,i.local.available&&!pending.has(i.scene)&&i.local.id!=null?
      images.findIndex(v=>v?.id===i.local.id)+1:0]));
    const links=new Set();
    function link(a,b){
      const i=indices.get(a),j=indices.get(b);
      if(i&&j&&i!==j)links.add([Math.min(i,j),Math.max(i,j)].join("-"));
    }
    for(const g of [...plan.groups,...(plan.backups||[])])link(...g.scenes);
    for(const b of plan.snapshot?.bridges?.possibilities||[])
      if(plan.items.some(i=>i.scene===b.scene&&i.roles?.some(r=>["桥接","锚定"].includes(r))))
        for(const k of b.links)link(b.scene,k);
    for(const b of plan.snapshot?.bridges?.chains||[])
      if(b.scenes.every(s=>plan.items.some(i=>i.scene===s&&i.roles?.some(r=>["桥接","锚定"].includes(r)))))
        b.path.slice(1).forEach((k,i)=>link(b.path[i],k));
    return [...links];
  }
  // A primary and its backups are indivisible. Reuse connecting scenes
  // across batches, but never synthesize a dense pair from a control edge.
  function batches(plan,limit=64,pairLimit=128){
    const all=new Set(plan.items.map(i=>i.scene));
    const pins=plan.items.filter(i=>i.roles?.some(r=>r==="锚定"||r==="桥接")).map(i=>i.scene);
    const fallback=new Map(),edges=new Set();
    for(const b of plan.backups||[]){
      if(!fallback.has(b.primary))fallback.set(b.primary,[]);
      fallback.get(b.primary).push(b);
    }
    const result=[];
    for(const g of plan.groups){
      if(g.scenes?.length!==2||edges.has(g.key))throw Error("主对不完整或重复，请先复核组片。");
      edges.add(g.key);
      const backups=fallback.get(g.key)||[],count=1+backups.length;
      const refs=new Set([...pins,...g.scenes,...backups.flatMap(b=>b.scenes)]);
      if([...refs].some(k=>!all.has(k)))throw Error("方案缺少影像引用，请重新计算。");
      if(refs.size>limit||count>pairLimit)throw Error("单组主备像对及桥接景已超过容量，请减少备用对或桥接景。");
      let best,least=Infinity;
      for(const part of result){
        if(part.groups.length+part.backups.length+count>pairLimit)continue;
        let extra=0;
        for(const k of refs)if(!part.keys.has(k))extra++;
        if(part.keys.size+extra<=limit&&extra<least){least=extra;best=part;}
      }
      if(!best){
        best={keys:new Set(),groups:[],backups:[]};result.push(best);
      }
      for(const k of refs)best.keys.add(k);
      best.groups.push(g);best.backups.push(...backups);
    }
    if([...fallback.keys()].some(k=>!edges.has(k)))throw Error("有备用对找不到原主对，请核对保存的方案。");
    const seen=new Set();
    return result.map((p,i)=>{
      const keys=[...all].filter(k=>p.keys.has(k)),shared=keys.filter(k=>seen.has(k));
      for(const k of keys)seen.add(k);
      return {number:i+1,keys,shared,groups:p.groups,backups:p.backups};
    });
  }
  const oversized=plan=>plan.items.length>64||plan.groups.length+(plan.backups?.length||0)>128;
  // Associate the actual retained branch IDs, never infer group completion from run counts.
  function progress(selection,runs){
    if(!selection?.layout?.groups?.length||!selection.version||selection.stale)return [];
    const plan=selection.layout,parts=batches(plan);
    const pending=new Set(selection.stereo?.pending||[]);
    const current=runs.filter(r=>r.current);
    const merges=current.filter(r=>r.status==="succeeded"&&r.adopted?.length).map(r=>({
      run:r,ids:new Set(r.adopted.map(([id,key])=>id+"/"+key))
    }));
    const order=names=>[...names].sort().join(",");
    const key=p=>pairKey(...p.scenes);
    const spare=(p,primary)=>JSON.stringify([key(p),pairKey(...primary),p.below]);
    const equalBlocks=order(selection.blocks||[]);
    const records=current.filter(r=>r.group?.selected_version===selection.version&&r.group.members?.length&&
        order(r.group.blocks||[])===equalBlocks).map(r=>{
      const members=r.group.members,mains=members.filter(p=>!p.primary);
      return {run:r,mains,links:order(mains.map(key)),backups:order(members.filter(p=>p.primary).map(p=>spare(p,p.primary)))};
    });
    const pins=new Set(plan.items.filter(i=>i.roles?.some(r=>["桥接","锚定"].includes(r))).map(i=>i.scene));
    return parts.map(part=>{
      const primary=new Map(part.groups.map(g=>[g.key,g.scenes]));
      const required=new Set([...pins,...part.groups.flatMap(g=>g.scenes)]);
      const links=order(part.groups.map(key)),backups=order(part.backups.map(b=>spare(b,primary.get(b.primary))));
      const info={number:part.number,main:part.groups.length,backup:part.backups.length,
        missing:part.keys.filter(k=>required.has(k)&&pending.has(k)).length,
        missingSpare:part.keys.filter(k=>!required.has(k)&&pending.has(k)).length};
      const matched=records.filter(x=>x.links===links);
      if(!matched.length){
        const changed=records.find(x=>x.mains.some(m=>part.groups.some(p=>key(m)===key(p))));
        return {...info,status:changed?"changed":info.missing?"missing":"waiting",run:changed?.run};
      }
      const {run,backups:used}=matched[0];
      const retained=run.group.members.filter(p=>p.status==="succeeded").map(p=>run.id+"/"+p.id);
      const merged=merges.find(m=>retained.some(id=>m.ids.has(id)));
      const taken=merged?retained.filter(id=>merged.ids.has(id)).length:0;
      const status=run.active?"active":run.status!=="succeeded"||run.group.counts.failed?"check":
        taken===0?"done":taken===retained.length?"merged":"partial";
      return {...info,status,run,merge:merged?.run,taken,count:retained.length,attempts:matched.length,
        differentBackups:used!==backups};
    });
  }
  function forBatch(plan,part){
    const keys=new Set(part.keys);
    return {...plan,items:plan.items.filter(i=>keys.has(i.scene)),groups:part.groups,backups:part.backups,
      pending:(plan.pending||[]).filter(scene=>keys.has(scene))};
  }
  // Keep the original partition and the control anchors. Omitting backups
  // is offered only for a deliberate manual import, never in automatic().
  function readyGroup(plan,cameras=null){
    const pending=new Set(plan.pending||[]);
    const missing=plan.items.filter(i=>pending.has(i.scene)||!i.local.available||
      (cameras&&!resolveCamera(i,cameras)));
    if(!missing.length)return {group:plan,skipped:0,missing:[]};
    const required=new Set(plan.groups.flatMap(g=>g.scenes));
    const reserves=new Set((plan.backups||[]).flatMap(g=>g.scenes));
    for(const i of plan.items)if(!reserves.has(i.scene)||i.roles?.some(r=>["桥接","锚定"].includes(r)))required.add(i.scene);
    const absent=missing.filter(i=>required.has(i.scene)).map(i=>i.scene);
    if(absent.length)return {missing:absent};
    const group=forBatch(plan,{keys:[...required],groups:plan.groups,backups:[]});
    return {group,skipped:plan.backups.length,missing:[]};
  }
  function automatic(plan,cameras){
    if(!plan?.groups?.some(g=>g.scenes.length===2))return {added:[]};
    if(plan.stale||plan.historical)return {added:[],reason:"方案已过期，请重新组片。"};
    if(oversized(plan)){
      let parts;
      try{parts=batches(plan);}catch(e){return {added:[],reason:e.message};}
      const fit=parts.filter(p=>{
        const scoped=forBatch(plan,p);
        return p.keys.length===cameras.length&&scoped.items.every(i=>resolveCamera(i,cameras));
      });
      if(fit.length!==1)return {added:[],reason:"已自动拆为 "+parts.length+" 组。请点「导入已选像对」，选择符合本版相机的一组。"};
      plan=forBatch(plan,fit[0]);
    }
    if(plan.pending?.length)return {added:[],reason:"方案还有 "+plan.pending.length+" 景未关联，请在已应用方案中复核。"};
    const result=importGroups(plan,cameras,[]);
    if(result.reasons.length)return {added:[],reason:"未自动载入完整方案。"+result.reasons[0]};
    return result;
  }
  function importGroups(plan,cameras,existing){
    const pending=new Set(plan.pending||[]);
    const hits=new Map(plan.items.filter(i=>i.local.available&&!pending.has(i.scene))
      .map(i=>[i.scene,resolveCamera(i,cameras)]));
    const rows=existing.slice(),primary=new Map(),reasons=[];
    let duplicate=0,backup=0;
    function add(g,parent){
      const fail=reason=>{reasons.push(g.scenes.join(" ＋ ")+" · "+reason);};
      if(parent===undefined)return fail("主对尚未加入");
      if(!g.scenes.every(id=>hits.has(id)))return fail("请补齐并登记两景，核对本地关联");
      const [a,b]=g.scenes.map(id=>hits.get(id));
      if(!a||!b)return fail("请核对影像编号，并将两景加入同一版相机解");
      const left=a.image_id,right=b.image_id;
      if(!compatible(a,b))return fail("请核对传感器、观测时间和解算组");
      const prev=rows.findIndex(r=>pairKey(left,right)===pairKey(r.left,r.right));
      if(prev!==-1){
        const old=rows[prev];
        if((old.backup_for??null)!==parent||(parent!=null&&old.backup_below!==g.below))
          return fail("已在列表中，保留原来的分组和门槛");
        duplicate++;
        return prev;
      }
      if(rows.length>=128)return fail("超过 128 对，请拆分处理");
      const pair={left,right};
      if(parent!=null){
        if(!Number.isFinite(g.below)||g.below<0||g.below>100)return fail("备用门槛有误");
        Object.assign(pair,{backup_for:parent,backup_below:g.below});backup++;
      }
      return rows.push(pair)-1;
    }
    for(const g of plan.groups)if(g.scenes.length===2){
      const index=add(g,null);
      if(index!==undefined)primary.set(g.key,index);
    }
    for(const g of plan.backups||[])add(g,primary.get(g.primary));
    return {added:rows.slice(existing.length),duplicate,backup,reasons};
  }
  function read(solution,opts){
    if(solution.requireReview&&!solution.review)throw Error("更换相机后请先用「平差后智能选片」重新复核并应用，旧的覆盖估算已解除。");
    const rows=solution.batch;
    if(!rows.length)throw Error(solution.local?"请重新筛选或手动添加像对。":"请添加主像对，或从已保存的选片方案导入像对。");
    const needed=used(rows);
    opts.image_ids=opts.image_ids.filter(id=>needed.has(id));
    if(opts.image_ids.length!==needed.size)throw Error(solution.local?"影像已变化，请重新筛选本地像对。":"影像已变化，请从同一平差版本重新带入。");
    opts.pairs=rows.map(({method,...r})=>r);
    if(rows.some(r=>r.method))opts.pair_methods=rows.map(r=>r.method||null);
    if(rows.some(r=>r.backup_for!=null)&&solution.backupLimits&&Object.keys(solution.backupLimits).length){
      opts.backup_limits={...solution.backupLimits};
      if(Object.values(opts.backup_limits).some(v=>!Number.isFinite(v)))throw Error("请检查备用对的附加门槛。");
    }
    if(solution.review)opts.camera_review=solution.review.hash;
    if(solution.selectionVersion)opts.selection_version=solution.selectionVersion;
  }
  let rendered=null,renderedScope=false,renderedRegion=false;
  const calibration=$("prod-cal-field");
  const anchor=document.createComment("ShadowCam declaration");
  calibration.before(anchor);
  function edit(solution,invalidate,save){
    const root=el("batch");
    root.hidden=!solution;
    const images=!!window.productionUI?.imageScope?.(),hasRegion=!!current?.region;
    if(solution===rendered&&images===renderedScope&&hasRegion===renderedRegion)return;
    renderedScope=images;renderedRegion=hasRegion;
    rendered=solution;
    anchor.after(calibration);
    root.replaceChildren();
    if(!solution)return;
    const {batch:rows,cameras}=solution;
    const byID=new Map(cameras.map(c=>[c.image_id,c]));
    const choices=node("div",undefined,"pp-fields");
    const left=node("select"),right=node("select"),role=node("select"),threshold=node("input");
    threshold.type="number";threshold.min="0";threshold.max="100";threshold.step="any";threshold.value="0";
    const fields=[["左片",left,"left"],["右片",right,"right"],["用途",role,"role"],["主对覆盖率低于 % 时启用",threshold,"threshold"]];
    for(const [title,input,id] of fields){
      const label=node("label",title);label.append(input);input.id="prod-pair-"+id;choices.append(label);
    }
    const actions=node("div",undefined,"button-row"), notice=node("p","","prod-note"), list=node("div");
    notice.setAttribute("role","status");list.className="pp-list";
    const totals=node("p","","prod-note");totals.id="prod-pair-totals";
    const extra=node("details"),limits=node("div",undefined,"prod-fields");
    extra.append(node("summary","备用对附加门槛 · 可选"),limits,
      node("p","未达标或缺少证据时检查备用。先看能否补上超限的最大连续缺口，直接落点不足时才计入缺少落点的格子。每完成一对就复核实测并集，达标后停止追加。射线交会误差不能用作高程精度。","prod-note"));
    for(const [key,title,max] of [["max_gap_m2","最大无值缺口 m²",1e14],["min_direct","直接落点覆盖至少 %",100],
      ["max_p95_m","射线交会 P95 上限 m",1e4],["max_lr_px","左右差均值上限 px",1e3]]){
      const label=node("label",title),input=node("input");
      Object.assign(input,{id:"prod-pair-"+key,type:"number",min:"0",max,step:"any",placeholder:"不限",value:solution.backupLimits?.[key]??""});
      input.oninput=()=>{
        const values=solution.backupLimits??={};
        if(input.value===""&&!input.validity.badInput)delete values[key];
        else values[key]=input.validity.valid?input.valueAsNumber:NaN;
        invalidate("备用门槛已更新");
      };
      label.append(input);limits.append(label);
    }
    const copyGap=button("带入生产目标的最大缺口",()=>{
      const goal=window.targetsUI.saved()?.settings?.max_gap_m2;
      if(goal==null)return message("请先在生产与验收指标中指定最大连续缺口。",true);
      const field=el("max_gap_m2");field.value=goal;field.oninput();
      message("已将目标值用于逐对触发。融合验收时还会计算覆盖次数不足的区域。");
    });
    extra.append(copyGap);
    const name=id=>byID.get(id).product_id;
    const add=button("添加像对",()=>{
      const primary=role.value!==""?Number(role.value):null;
      const a=left.value,b=right.value;
      if(!canAdd(a,b))return message("这组影像不能组对或已添加，请重新选择。",true);
      const row={left:a,right:b};
      if(primary!==null){
        if(threshold.value===""||!threshold.validity.valid)return message("请填写 0–100 的启用门槛。填 0 仅在主对失败时启用。",true);
        Object.assign(row,{backup_for:primary,backup_below:Number(threshold.value)});
      }
      rows.push(row);update();message("已添加第 "+rows.length+" 对。可继续添加或检查方案。");
    });
    add.id="prod-pair-add";
    const split=node("select");
    split.hidden=true;split.setAttribute("aria-label","从选片方案选择要导入的生产组");
    const bring=button("导入已选像对",async()=>{
      const task=current.id;
      bring.disabled=true;message("正在复核选片记录和本地文件…");
      try{
        let plan=await api("tasks/"+task+"/analysis/smart-plan","POST",{});
        if(current?.id!==task||solution!==rendered)return;
        if(!plan.groups?.some(g=>g.scenes.length===2))throw Error("还没有已应用的立体选片方案。请手动添加，或先到在线检索应用方案。");
        if(plan.stale||plan.historical)throw Error("方案已过期，请重新组片。");
        let skipped=0;
        if(oversized(plan)){
          const parts=batches(plan);
          const choices=parts.map(p=>readyGroup(forBatch(plan,p),cameras));
          const fingerprint=JSON.stringify([plan.version,choices.map(c=>[c.skipped,c.missing]),rows]);
          if(split.dataset.version!==fingerprint){
            split.replaceChildren();
            for(const part of parts){
              const {group,skipped}=choices[part.number-1];
              const ok=group&&!importGroups(group,cameras,rows).reasons.length;
              const option=new Option(`第 ${part.number} 组 · ${part.groups.length} 主对`+
                (skipped?" · 暂不带入 "+skipped+" 个备用":` · ${part.backups.length} 备用`)+
                (ok?"":" · 需核对相机或分组"),String(part.number-1));
              option.disabled=!ok;split.add(option);
            }
            split.hidden=false;split.dataset.version=fingerprint;
            split.selectedIndex=Array.from(split.options).findIndex(o=>!o.disabled);
            return message(split.selectedIndex<0?"本版相机无法完整使用任何主对组，请回到已应用方案按组准备。":"请核对组号和备用状态，再点「导入已选像对」。");
          }
          if(!split.selectedOptions[0]||split.selectedOptions[0].disabled)throw Error("请先核对本版相机。");
          ({group:plan,skipped}=choices[split.selectedIndex]);
          if(!plan||plan.pending.length||!plan.items.every(i=>resolveCamera(i,cameras))||
             importGroups(plan,cameras,rows).reasons.length)throw Error("本组的输入或像对发生变化，请重新核对。");
        }else{
          split.hidden=true;
          // Control-only bridges may stay in the adjustment without being
          // supplied as stereo inputs. Every primary scene is still required.
          const members=new Set([...plan.groups,...(plan.backups||[])].flatMap(g=>g.scenes));
          const choice=readyGroup({...plan,items:plan.items.filter(i=>members.has(i.scene))},cameras);
          if(!choice.group)throw Error("请先核对主对或连接景的本地关联与本版相机。缺少 "+choice.missing.join("、"));
          if(choice.skipped)({group:plan,skipped}=choice);
        }
        if(skipped&&!confirm("备用景尚未全部关联到本版相机。仅导入 "+plan.groups.length+" 个主对？本次不带入 "+skipped+" 个备用对，原方案仍保留。"))return;
        const {added,backup,duplicate,reasons}=importGroups(plan,cameras,rows);
        if(added.length){
          if(solution.review&&!confirm("导入会更改当前分组并解除旧的相机复核绑定，已保存的复核版本保留。继续吗？"))return;
          window.productionUI.inheritPartition(plan.options?.partition_scope||null);
          rows.push(...added);update();
          if(!reasons.length&&added.length===rows.length)solution.selectionVersion=plan.version;
        }
        message("新增主对 "+(added.length-backup)+" 对、备用 "+backup+" 对，已在列表 "+duplicate+" 对。"+
          (reasons.length?"另有 "+reasons.length+" 对未导入。"+reasons.slice(0,3).join("。"):"")+
          (skipped?" 本次未带入 "+skipped+" 个备用对。":"")+
          (solution.requireReview&&!solution.review?" 更换相机后，需先按新版相机复核。":""),!!reasons.length);
      }catch(e){if(solution===rendered)message(e.message,true);}
      finally{bring.disabled=false;}
    });
    bring.id="prod-pair-import";
    function message(text,error=false){
      notice.textContent=text;notice.classList.toggle("error",error);
    }
    const review=button("平差后智能选片",()=>{
      if(dirty||saving||selectionPending)return message("请先保存任务和本地输入选择。",true);
      if(!current?.region)return message("请先在研究区画出要复核的范围并保存。",true);
      window.cameraReview.open(solution,receipt=>{
        if(rendered!==solution||current?.revision!==receipt.revision)throw Error("任务或相机版本已切换，请重新带入。");
        if(receipt.pairs.some(r=>!compatible(byID.get(r.left),byID.get(r.right))))throw Error("已选相机不完整，无法应用这套像对。");
        rows.splice(0,rows.length,...receipt.pairs);
        delete solution.trialPicks;
        delete solution.selectionVersion;
        solution.review=receipt;
        const res=$("prod-res");
        res.value=receipt.spacing;
        res.dispatchEvent(new Event("input",{bubbles:true}));
        update(false);invalidate("已按相机复核更新像对和格距");
        message("已带入 "+rows.length+" 对。请核对下面的分组与匹配参数，再检查方案。");
      });
    });
    review.id="prod-pair-review";review.className="primary";
    if(!hasRegion){
      review.disabled=true;
      review.textContent="平差后智能选片（需研究区）";
    }
    const linked=node("div",undefined,"pp-binding");
    linked.id="prod-pair-evidence";
    const detach=button("解除复核绑定",()=>{
      delete solution.review;
      update(false);invalidate("已解除复核绑定，保留当前像对");
      message("现按手动分组处理，已保存的复核记录保留。");
    });
    const manual=node("div",undefined,"button-row");manual.append(add);
    if(solution.local){
      const control=button("按组合建控制网",async()=>{
        control.disabled=true;
        try{await window.productionUI.controlFromBatch(solution);}
        catch(e){if(rendered===solution)message(e.message,true);}
        finally{control.disabled=false;}
      });
      control.id="prod-pair-control";
      control.title="保留本组像对，完成联合平差后可一次提交批量 DEM 和融合";
      actions.append(node("strong","本地批量 DEM"),control,button("重新筛选像对",()=>window.analysisUI.openLocalBatch()));
      const more=node("details");
      more.append(node("summary","手动添加主对或备用对"),choices,manual);
      root.append(actions,calibration,totals,notice,list,more,extra);
    }else{
      actions.append(review,split,bring);
      const guide=hasRegion?"仅列出同一解算组中可组对的不同观测。共用影像只准备一次。未组对的锚景和桥接景保留在平差解中。":
        solution.requireReview?"更换相机后需先保存研究区并复核。":
        "可沿用原组合或手动添加主对和备用对，"+(images?"按各对影像重叠范围出图。":"将出图范围选为「按影像范围」即可出图。");
      root.append(node("strong","多像对 DEM"),node("p",guide,"prod-note"),
        actions,linked,calibration,choices,manual,notice,extra,totals,list);
    }
    const stage=id=>({camera:"已初始化",calibrated:"已定标",cdr:"CDR",raw:"原片"})[byID.get(id).input_stage]||"状态待确认";
    const exists=(a,b)=>rows.some(r=>pairKey(a,b)===pairKey(r.left,r.right));
    const canAdd=(a,b)=>rows.length<128&&compatible(byID.get(a),byID.get(b))&&!exists(a,b);
    function refreshRight(){
      const before=right.value;
      right.replaceChildren();
      for(const c of cameras){
        if(!compatible(byID.get(left.value),c))continue;
        option(right,c.product_id+(exists(left.value,c.image_id)?" · 已添加":""),c.image_id);
        right.lastElementChild.disabled=!canAdd(left.value,c.image_id);
      }
      if(canAdd(left.value,before))right.value=before;
      else right.value=cameras.find(c=>canAdd(left.value,c.image_id))?.image_id||"";
      add.disabled=!canAdd(left.value,right.value);
    }
    function setRole(){
      threshold.parentElement.hidden=role.value==="";
      message(role.value===""?"主像对依次运行，单对失败会继续其他像对。":"主对失败或 DEM 覆盖不足时运行。填 0 不检查有值率，仍会检查已设附加门槛。");
    }
    let declaredFor="";
    function update(changed=true){
      const shadow=[...used(rows)].filter(id=>byID.get(id)?.sensor==="shadowcam"&&
        (!solution.local||!["raw","cdr"].includes(byID.get(id).input_stage))).sort();
      const ids=shadow.join(",");
      if(declaredFor&&ids!==declaredFor)$("prod-cal").checked=false;
      declaredFor=ids;
      calibration.hidden=!shadow.length;
      const unbound=changed&&solution.review;
      if(changed){
        delete solution.review;
        delete solution.selectionVersion;
        delete solution.trialPicks;
        invalidate("像对分组已更改");
      }
      $("prod-matching").dispatchEvent(new Event("change"));
      linked.hidden=!solution.review&&!solution.requireReview;
      if(solution.requireReview&&!solution.review)linked.replaceChildren(node("span","旧版复核已解除。请按新版相机重新检查覆盖和交会，再应用推荐。","warning"));
      if(solution.review){
        const r=solution.review;
        linked.replaceChildren(node("span","已绑定复核 "+r.hash.slice(0,8)+" · "+r.spacing+" m · "+(window.productionUI?.imageScope?.()?"原研究区":"")+"预计通过 "+r.coverage.toFixed(2)+"%"+(r.satisfied?"":" · 目标未满足")),detach);
      }
      const before=left.value;
      left.replaceChildren();role.replaceChildren();
      option(role,"主像对","");
      for(const a of cameras){
        if(!cameras.some(b=>compatible(a,b)))continue;
        option(left,instrument(a)+" · "+a.product_id,a.image_id);
        left.lastElementChild.disabled=!cameras.some(b=>canAdd(a.image_id,b.image_id));
      }
      const available=Array.from(left.options).filter(o=>!o.disabled);
      left.value=available.find(o=>o.value===before)?.value||available[0]?.value||"";
      refreshRight();setRole();
      if(!available.length&&!solution.local)message("已添加所有可用组合或达到 128 对上限。");
      const n=rows.filter(r=>r.backup_for==null).length;
      extra.hidden=rows.length===n;
      extra.open=!!Object.keys(solution.backupLimits||{}).length;
      if(unbound)message("像对有改动，已解除原估算的绑定。可以按当前分组处理或重新智能选片。");
      const hint=rows.length<2?"":solution.local?"。要合成一幅 DEM，先点「按组合建控制网」。":
        "。正式方案检查通过后，可选「批量生成并融合」一次入队。";
      totals.textContent=`主像对 ${n} · 备用 ${rows.length-n} · 使用 ${used(rows).size} / ${cameras.length} 景`+hint;
      list.replaceChildren();
      rows.forEach((r,i)=>{
        const main=r.backup_for==null;
        if(main)option(role,"备用 · 主对 "+(i+1),i);
        const row=node("div",undefined,"pp-row");
        const remove=button("移除",()=>{
          if(rows.some(v=>v.backup_for===i))return message("请先移除第 "+(i+1)+" 对的备用对，或把备用对转为主对。",true);
          rows.splice(i,1);for(const v of rows)if(v.backup_for>i)v.backup_for--;
          update();
        });
        const flip=button("交换",()=>{[r.left,r.right]=[r.right,r.left];delete r.method;update();});
        const line=node("div");
        line.append(node("strong",`${i+1} · ${name(r.left)} ＋ ${name(r.right)}`),
          node("div",instrument(byID.get(r.left))+" · "+(solution.local?stage(r.left)+" ＋ "+stage(r.right)+" · ":"")+
            (main?"主对":`备用 · 第 ${r.backup_for+1} 对失败`+(r.backup_below?`或覆盖低于 ${r.backup_below}%`:"")),"prod-note"));
        const method=node("select");
        option(method,"正式匹配 · 沿用统一设置","");
        for(const choice of $("prod-matching").options)option(method,choice.textContent,choice.value);
        method.value=r.method||"";
        method.setAttribute("aria-label",`第 ${i+1} 对正式匹配算法`);
        method.onchange=()=>{
          if(method.value)r.method=method.value;else delete r.method;
          $("prod-matching").dispatchEvent(new Event("change"));
        };
        line.append(method);
        row.append(line);
        if(!main)row.append(button("转为主对",()=>{delete r.backup_for;delete r.backup_below;update();}));
        for(const b of [flip,remove])b.setAttribute("aria-label",b.textContent+"第 "+(i+1)+" 对");
        row.append(flip,remove);list.append(row);
      });
      if(solution.local&&changed)save();
    }
    left.onchange=()=>{refreshRight();setRole();};
    right.onchange=()=>{add.disabled=!canAdd(left.value,right.value);};
    role.onchange=setRole;update(false);
  }
  const names={succeeded:"已生成",running:"运行中",standby:"未启用",failed:"待重试",pending:"待处理",invalid:"成果失效"};
  function results(run,busy,retry){
    const root=el("state"),rows=run.pair_results||[],done=new Map(run.completed.map(s=>[s.id,s.result]));
    const review=run.selection_evidence,expanded=!!root.querySelector(".pr-actual details[open]");
    const summary=review?[window.cameraReview.evidence(review,expanded)]:[];
    root.hidden=!rows.length&&!review;
    if(!rows.length){root.replaceChildren(...summary);return;}
    const estimates=new Map((review?.pairs||[]).map(i=>[i.id,i]));
    const top=root.querySelector(".pp-list")?.scrollTop||0;
    const list=node("div",undefined,"pp-list");
    const valid=rows.filter(r=>r.status==="succeeded").length;
    const target=rows.find(r=>r.id===run.retry_pair);
    const scope=target?(busy?"本次只重试":"继续时只重试")+"第 "+target.number+" 对及必要前置步骤，其他未完成像对需另行重试。":"";
    root.replaceChildren(...summary,node("strong",`多像对 DEM · 可用 ${valid} / ${rows.length} 对`),
      node("p",scope+"各对分别统计输出范围内 DEM 有值比例。共景对可能共享误差，覆盖率不能相加。","prod-note"),list);
    for(const p of rows){
      const row=node("div",undefined,"pp-row"),info=node("div");
      const path=p.indices.map(i=>run.snapshot.images[i].product_id).join(" ＋ ");
      const reason=p.primary?`第 ${p.primary} 对失败`+(p.backup_below?`或覆盖低于 ${p.backup_below}%`:"")+
        (run.snapshot.options.backup_limits?"或附加门槛未通过":""):"";
      const cloud=done.get(p.stereo)?.cloud;
      const forecast=estimates.get(p.id);
      const predicted=forecast?` · 预计通过 ${forecast.expected.toFixed(2)}%`:"";
      const stats=p.status==="succeeded"?` · DEM ${p.coverage?.toFixed(2)??"未知"}%`+
        (Number.isFinite(cloud?.direct_percent)?` · 直接落点 ${cloud.direct_percent.toFixed(2)}%`:""):"";
      info.append(node("strong",`${p.number} · ${path}`),node("div",instrument(p)+(reason?" · 备用条件为"+reason:" · 主对")+
        (p.shared?" · 共享观测":"")+predicted+stats,"prod-note"));
      if(p.message)info.append(node("div",p.message,"error"));
      if(p.trigger)info.append(node("div","启用时依据 · "+p.trigger,"prod-note"));
      if(p.spatial){
        const e=p.spatial;
        const support=e.area?"可用主备 DEM 并集 "+(100*e.available/e.area).toFixed(2)+"%，最大无值缺口 "+e.largest_gap_m2.toFixed(1)+" m²。":"";
        const basis=e.basis?.map(k=>k==="direct"?"直接落点不足":"DEM 无值").join("或")||"";
        const focus=e.largest_samples==null?"":!e.largest_samples?"最大缺口超限，但样本未落入其中。":
          "优先核对超限的最大缺口，预计重叠约占研究区 "+e.largest_gain.toFixed(2)+"%。";
        const gain=e.decision==="standby"?"":e.estimated_gain==null?"空间证据不足，按原顺序核对。":e.baseline_empty?
          "暂无通过质量门槛的实测支撑，相机样本预计覆盖 "+e.estimated_gain.toFixed(2)+"%。":
          "按 "+e.samples+" 个区内样本估计，可补的"+basis+"缺口约占研究区 "+e.estimated_gain.toFixed(2)+"%。";
        info.append(node("div",(e.satisfied?"已有主备实测支撑达到门槛，保留备用。":"")+support+focus+
          (e.direct_unknown?"直接落点证据不全，无法估算该项缺口。":"")+gain+"最终覆盖以融合后为准。","prod-note"));
      }
      if(p.backup_forecast){
        const f=p.backup_forecast;
        info.append(node("div","相机复核估算 · 若主对整对失效，备用可替代"+(f.critical?"主对独有支撑区":"主对预计覆盖区")+
          `的 ${f.replacement.toFixed(2)}%，研究区仍可能损失 ${f.remaining.toFixed(2)}%。`+
          (f.shared?"共用观测损坏时可能同时失效。":"")+"实际缺口重叠须在融合后复核。","prod-note"));
      }else if(p.trigger)info.append(node("div","缺少相机复核，备用对能否补上实际缺口待核对。","prod-note"));
      if(p.matching)info.append(node("div","实际配置 · "+window.trialsUI.name(p.matching),"prod-note"));
      row.append(info,node("span",names[p.status],p.status==="succeeded"?"pp-ok":"muted"));
      if(!busy&&["failed","invalid"].includes(p.status)){
        const b=button("重试此对",()=>retry("retry-"+p.id,b));b.disabled=run.revision!==run.current_revision;row.append(b);
      }
      if(p.status==="succeeded")row.append(button("查看 DEM",()=>{
        const target=$("prod-result-"+p.dem);
        target?.scrollIntoView({block:"center",behavior:"smooth"});target?.focus({preventScroll:true});
      }));
      list.append(row);
    }
    list.scrollTop=top;
  }
  window.pairBatchUI={edit,read,results,importGroups,automatic,networkLinks,batches,forBatch,oversized,readyGroup,progress};
})();
