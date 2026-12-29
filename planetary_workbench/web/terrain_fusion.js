"use strict";
(() => {
  const el=k=>$("tf-"+k),dialog=el("dialog"),form=el("form");
  const fields=[
    ["main","min_angle","最低交会角 °",0,0,90],
    ["main","min_points","每格最低落点数",0,0,100000,1],
    ["main","conflict_m","冲突高差 m",15,.001,10000],
    ["main","maximum_lr","左右互检差上限 px","",.01,1000],
    ["main","maximum_ray_error","射线交会误差上限 m","",.001,10000],
    ["main","maximum_sigma","模型高程标准差上限 m","",.001,10000],
    ["geometry","pixel_sigma","单轴像点标准差 px",.5,.001,25],
    ["geometry","position_sigma","相机位置标准差 m",0,0,1000],
    ["geometry","cell_pixels","相机采样步长 px",16,4,512,1],
    ["geometry","edge_pixels","边缘渐减宽度 px",6,1,64,1],
    ["geometry","max_bias_m","垂直改正上限 m",10,.001,2000],
    ["interpolation","interpolate_m","可插值内洞最大直径 m（0 关闭）",0,0,2000]
  ];
  for(const [group,id,title,value,min,max,step] of fields){
    const label=node("label",title),field=node("input");
    Object.assign(field,{id:"tf-"+id,type:"number",min,max,step:step||"any",
      required:value!=="",defaultValue:String(value),placeholder:value===""?"不限":"必填（默认 "+value+"）"});
    label.append(field);el(group).append(label);
  }
  const num=(v,d=2)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumFractionDigits:d}):"未知";
  const pct=(a,b)=>num(100*a/b)+"%";
  const sensors={nac:"NAC",shadowcam:"ShadowCam"};
  const btn=(title,id,f)=>{const b=node("button",title);b.id=id;b.type="button";b.onclick=f;return b;};
  const labels={anchor:"内部比较基准",reported:"仅报告偏差",adjusted:"已按留出结果校正高程",
    adjusted_xyz:"已按空间留出结果平移点云",
    rank_deficient:"坡向支撑不足",horizontal_review:"水平错位，需复核相机",large_bias:"超出垂直改正上限",
    no_improvement:"留出区未改善",no_support:"缺少可靠重叠",resolution:"分辨率差太大"};
  const advice={
    horizontal_review:"估计平移超过半个地形格。先核对控制点和相机版本，再重建受影响的像对。",
    large_bias:"核对高程单位、参考半径和配准基准后，再检查系统偏差。",
    rank_deficient:"同一坡向无法分离水平和垂直偏差。请补充不同坡向的共同区域。",
    no_support:"检查有效重叠、独立空间分块与边缘缺测，再决定是否补选。",
    resolution:"参考地形过粗。请改用适合当前格距的基准。",
    no_improvement:"垂直改正未通过内部留出检查，保留原高程。"
  };
  let source=null,checked=null,token=0,starting=false,owner=null,lastForm=null;
  // 同一运行可能重试或重新核验。只把同一版相机、像对与成果看作同一个编辑上下文。
  const identity=run=>JSON.stringify([run.task_id,run.id,run.hash,run.revision,run.attempt,run.status,
    run.snapshot.camera_solution?.binding,run.selection_evidence?.hash,run.selection_evidence?.settings,
    run.pair_results?.map(p=>[p.id,p.status,p.indices,p.sensor,p.coverage]),
    run.completed?.map(s=>[s.id,s.files?.map(f=>f.sha256)])]);
  const live=()=>!!owner&&dialog.open&&current?.id===source.task_id&&current.revision===owner.revision&&
    current.reference_dem?.product_id===owner.reference&&identity(source)===owner.key;
  const changed="任务版本、参考地形或上游成果已变化，请关闭并重新打开融合。";
  const reason={standby:"备用未启用",failed:"失败，待重试",invalid:"成果失效",pending:"待处理",running:"处理中"};
  function branches(run){
    const rows=run.pair_results;
    const available=rows.filter(p=>p.status==="succeeded").length;
    const standby=rows.filter(p=>p.status==="standby").length;
    const other=rows.length-available-standby;
    const failed=rows.filter(p=>p.status==="failed"||p.status==="invalid").length;
    const note=[failed?"失败或失效 "+failed+" 对":"",other>failed?"未完成 "+(other-failed)+" 对":"",
      standby?"备用未启用 "+standby+" 对":""].filter(Boolean).join("，");
    return {available,other,note};
  }
  const selected=()=>[...el("list").querySelectorAll("input:checked")].map(i=>i.value);
  function extraRuns(){
    const entries=[];
    for(const block of el("sources").querySelectorAll("[data-run]")){
      const pair_ids=Array.from(block.querySelectorAll("input:checked"),i=>i.value);
      if(pair_ids.length)entries.push({id:block.dataset.run,hash:block.dataset.hash,pair_ids});
    }
    return entries;
  }
  let sourceTicket=0;
  const candidates=new Map();
  const pairName=p=>"第 "+p.number+" 对"+(p.primary?"（第 "+p.primary+" 对的备用）":"");
  el("extra").ontoggle=async()=>{
    if(!live()||!el("extra").open||el("sources").childElementCount)return;
    const run=source,seq=++sourceTicket,out=el("sources");
    out.textContent="正在读取本任务的组片记录…";
    try{
      const images=run.snapshot.output_scope==="images";
      const available=await api(apiPath()+(images?"/"+run.id:"")+"/group-sources");
      if(seq!==sourceTicket||source!==run||!live())return;
      out.replaceChildren();
      candidates.clear();
      const ref=run.snapshot;
      for(const item of available){
        if(item.id===run.id)continue;
        const block=node("details");
        const version=item.solution.slice(0,8);
        const why=item.active?"请等待运行结束或暂停":!item.counts.succeeded?"暂无已完成像对":
          ref.grids.output.resolution_m!==item.spacing?"格距不同":"";
        block.dataset.run=item.id;block.dataset.hash=item.hash;
        const area=images?"相同影像范围":item.blocks.length?item.blocks.length+" 块":"整区";
        const currentId=ref.camera_solution?.binding?.id;
        const heading=node("summary",stamp(item.created)+" · "+item.id.slice(0,8)+" · "+item.spacing+" m · "+area+
          " · 相机 "+version+(currentId&&currentId!==item.solution?"（不同版本）":"")+" · "+(why||"可选 "+item.counts.succeeded+" 对"));
        block.append(heading);
        if(item.blocks.length)block.append(node("p","范围 "+item.blocks.join("、"),"prod-note"));
        if(!why){
          candidates.set(item.id,item);
          const toggle=(value)=>{
            for(const box of block.querySelectorAll("input"))box.checked=value;
            reset();
          };
          block.append(btn("全选本组","tf-group-"+item.id,()=>toggle(true)),btn("取消本组","tf-clear-"+item.id,()=>toggle(false)));
          for(const p of item.pairs.filter(p=>p.status==="succeeded")){
            const row=node("label",undefined,"check"),box=node("input");
            box.type="checkbox";box.value=p.id;box.dataset.sensor=p.sensor;
            row.append(box,node("span",pairName(p)+" · "+p.name+" · "+num(p.coverage)+"%"));
            block.append(row);
          }
        }
        out.append(block);
      }
      if(!out.children.length)out.append(node("p",images?"没有其他出图范围相同的多像对运行。":"当前研究区没有其他多像对运行。","prod-note"));
    }catch(e){
      if(source===run&&seq===sourceTicket&&live())out.textContent="读取失败，收起后可重试。"+e.message;
    }
  };
  const apiPath=()=>`tasks/${source.task_id}/production`;
  function message(text,error=false){
    el("message").textContent=text;el("message").classList.toggle("error",error);
  }
  function reviewed(plan){
    checked=plan;
    el("check").hidden=!!plan;
    el("queue").hidden=el("start").hidden=!plan;
    el("queue").disabled=el("start").disabled=!plan;
  }
  function reset(){
    if(!source||starting)return;
    token++;reviewed(null);
    el("checks").replaceChildren();
    const extra=extraRuns(),n=extra.reduce((sum,b)=>sum+b.pair_ids.length,0);
    updateWeightScope(extra);
    const {available,note}=branches(source),count=selected().length;
    el("count").textContent=`本组已选 ${count} / ${available} 对`+(n?" · 另选 "+extra.length+" 组 "+n+" 对":"");
    el("check").disabled=!count||!live();
    el("fill").disabled=!el("use").checked;
    if(el("fill").disabled)el("fill").checked=false;
    const fill=el("fill").checked?"LOLA 补缺":el("use").checked?"LOLA 参考":"";
    const gap=Number(el("interpolate_m").value);
    const reference=[fill,gap>0?"内洞 ≤ "+gap+" m":""].filter(Boolean).join(" · ");
    el("reference").querySelector("summary").textContent="参考地形与内洞补缺 · "+(reference||"已关闭");
    el("model").querySelector("summary").textContent="误差估算与配准检查"+
      (el("point-fusion").checked?" · 逐点联合":"")+
      (el("align").value==="vertical"?" · 允许校正高程":el("align").value==="xyz"?" · 允许三轴平移":"")+(el("review").checked?"":" · 未启用突变降权");
    if(!live())message(changed,true);
    else if(!count)message("请在本组勾选至少一对可用像对。");
    else message((n?"已追加其他运行，请核对相机版本。":"仅用本次运行。")+
      (note?note+"，未纳入。":"")+"检查方案后可开始或加入队列。");
  }
  let baselines=[],fetchId=0,draft=null,lookupError="",weightScope="",weightLoading=false,queried=false;
  const samePairs=(a,b)=>a.length===b.length&&a.every(id=>b.includes(id));
  function matchesGroups(item,extra=extraRuns(),ids=selected()){
    const o=item.options,others=o.additional_runs||[];
    if(others.length!==extra.length||item.parent_hash&&item.parent_hash!==source.hash)return false;
    // Single-run baselines may restore their earlier subset. A combined
    // baseline must represent exactly the checked runs and pairs.
    return !extra.length||samePairs(ids,o.pair_ids)&&extra.every(r=>others.some(s=>
      r.id===s.id&&r.hash===s.hash&&samePairs(r.pair_ids,s.pair_ids)));
  }
  function updateWeightScope(extra){
    const menu=el("weighting"),added=[...el("sources").querySelectorAll("input:checked")];
    const ids=new Set(selected());
    const available=source.pair_results.filter(p=>p.status==="succeeded"&&ids.has(p.id)).map(p=>p.sensor);
    for(const box of added)available.push(box.dataset.sensor);
    const mixed=available.includes("nac")&&available.includes("shadowcam");
    el("weight-group").hidden=!mixed;
    if(mixed&&!queried)loadWeights(source);
    const scope=extra.length?JSON.stringify([[...ids],extra]):"";
    if(scope!==weightScope||(!mixed&&menu.value)){
      weightScope=scope;
      if(!mixed||menu.value==="tune")menu.value="";
      el("weight-base").value="";
      selectWeights(true);
    }
  }
  const baseEntry=()=>baselines.find(v=>v.id===el("weight-base").value&&matchesGroups(v));
  const stamp=iso=>new Date(iso).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",hour12:false});
  function captureForm(){
    return {pair_ids:selected(),align:el("align").value,use_lola:el("use").checked,fill_lola:el("fill").checked,
      local_review:el("review").checked,point_fusion:el("point-fusion").checked,...Object.fromEntries(fields.map(([,id])=>[id,el(id).value]))};
  }
  function applyForm(opts){
    for(const [,id] of fields)el(id).value=opts[id]??"";
    el("align").value=opts.align;el("use").checked=opts.use_lola;
    el("point-fusion").checked=!!opts.point_fusion;
    el("fill").checked=opts.fill_lola;el("review").checked=opts.local_review;
    for(const box of el("list").querySelectorAll("input"))box.checked=opts.pair_ids.includes(box.value)&&!box.disabled;
  }
  function selectWeights(changedMode=false){
    const mode=el("weighting").value,tuning=mode==="tune";
    const extra=extraRuns(),ids=selected(),choices=baselines.filter(v=>matchesGroups(v,extra,ids));
    const canTune=choices.some(v=>v.trials.length);
    el("weighting").options[2].disabled=weightLoading||!!extra.length&&!canTune;
    el("weight-bases").hidden=!mode||!!extra.length&&!choices.length;
    el("weight-trials").hidden=!tuning;
    const baseline=el("weight-base");
    if(changedMode){
      const prior=baseline.value;
      baseline.replaceChildren(new Option(tuning?"请选择调参基线":"重新质检所选像对",""));
      for(const item of choices){
        if(tuning&&!item.trials.length)continue;
        const o=item.options;
        const total=o.pair_ids.length+extra.reduce((n,r)=>n+r.pair_ids.length,0);
        const count=(extra.length?(extra.length+1)+" 组 ":"")+total+" 对";
        const align=o.align==="xyz"?"三轴平移":o.align==="vertical"?"高程校正":"报告偏差";
        const label=`${stamp(item.created)} · ${count} · ${o.point_fusion?"逐点 · ":""}${align} · ${item.id.slice(0,8)}`;
        baseline.add(new Option(label,item.id));
      }
      if(mode&&[...baseline.options].some(x=>x.value===prior))baseline.value=prior;
    }
    const base=baseEntry();
    if(base&&!draft)draft=captureForm();
    if(base)applyForm(base.options);
    else if(draft){applyForm(draft);draft=null;}
    el("fixed").disabled=!!base;
    const trials=el("tune-run"),previous=trials.value;
    trials.replaceChildren(new Option("请选择调参记录",""));
    if(tuning&&base){
      for(const row of base.trials)trials.add(new Option(`${stamp(row.created)} · ${row.orbits} 轨 · ${row.n} 点`,row.id));
      if(base.trials.some(t=>t.id===previous))trials.value=previous;
    }
    const hint=el("weight-status");
    hint.hidden=!mode;
    if(!mode)return;
    if(tuning&&!base){
      hint.textContent=lookupError||(baseline.options.length===1?"请先按默认权重完成双源融合，再对该版本做调参组高程检验。控制和终检组不可用于调权。":"先选择同一批次的融合基线。只列出有调参组检验的版本。");
      return;
    }
    const msg=tuning?"先验按共同光斑逐轨等权拟合。调参结果只作对照。":"两源先验各 0.5，按落点、射线差与局部起伏调整相对贡献。";
    const warning=base?.options.fill_lola?"基线允许 LOLA 补缺。":base?.options.use_lola?"基线使用 LOLA 参考地形。":"";
    const method=base?"已锁定基线 "+base.id.slice(0,8)+" 的像对和参数，复用质检图。"+warning:"使用两种传感器的一致区。";
    const chosen=base?.trials.find(t=>t.id===trials.value);
    const size=chosen?(chosen.diameter_m?"光斑直径 "+chosen.diameter_m+" 米。":"按光斑中心取值。"):"";
    const scope=extra.length?(weightLoading?"正在查找相同组片的基线。":canTune?"仅列出本次全部组片与像对一致的基线。":
      "尚无相同组片的调参记录。请先用默认权重融合本次组合，再做调参组高程检验。"):"";
    hint.textContent=method+size+msg+"冲突候选只供复核，不写入 DEM。"+(lookupError||scope);
  }
  function initWeights(run){
    baselines=[];draft=null;lookupError="";weightScope="";weightLoading=false;queried=false;
    el("fixed").disabled=false;
    el("weight-group").hidden=new Set(run.pair_results.filter(p=>p.status==="succeeded").map(p=>p.sensor)).size<2;
    el("weighting").value="";el("weight-base").replaceChildren();selectWeights(true);
    if(!el("weight-group").hidden)loadWeights(run);
  }
  async function loadWeights(run){
    const seq=++fetchId;
    queried=weightLoading=true;
    el("weighting").options[2].disabled=true;
    try{
      const list=await api(apiPath()+"/"+run.id+"/weight-sources");
      if(source!==run||seq!==fetchId||!live())return;
      baselines=list.filter(v=>v.options.pair_ids.every(id=>run.pair_results.some(p=>p.id===id&&p.status==="succeeded")));
    }catch(error){
      if(source!==run||seq!==fetchId||!live())return;
      lookupError="基线未载入。"+error.message;
    }
    if(source===run&&seq===fetchId&&live()){
      weightLoading=false;
      selectWeights(true);
    }
  }
  el("weighting").onchange=()=>selectWeights(true);
  el("weight-base").onchange=()=>selectWeights();
  el("tune-run").onchange=()=>selectWeights();
  function open(run){
    if(current?.id!==run.task_id||starting)return;
    if(source)close();
    source=run;form.reset();
    const solution=run.snapshot.camera_solution?.binding?.id;
    const imageScope=run.snapshot.output_scope==="images";
    el("title").textContent="DEM 质检与融合 · 运行 "+run.id.slice(0,8)+(solution?" · 相机 "+solution.slice(0,8):"")+
      (imageScope?" · 影像范围":"");
    owner={key:identity(run),revision:current.revision,reference:current.reference_dem?.product_id,
      targets:window.targetsUI.saved()?.version};
    el("use").disabled=!owner.reference;
    el("reference-label").textContent=owner.reference?"使用已绑定的 LOLA DEM 作为共同参考（检查时核验来源）":
      "使用 LOLA 参考地形前，请先在「影像处理」绑定 LOLA DEM。";
    sourceTicket++;candidates.clear();el("sources").replaceChildren();
    el("fields").disabled=false;
    for(const detail of form.querySelectorAll("details"))detail.open=false;
    const forecast=run.selection_evidence;
    const entry=el("estimate");entry.replaceChildren();entry.hidden=!forecast;
    if(forecast){
      const o=forecast.settings||{};
      const assumptions=[["min_angle",o.min_angle],["pixel_sigma",o.pixel_sigma],["position_sigma",o.position_sigma],["maximum_sigma",o.rmse]];
      const available=assumptions.filter(([id,v])=>Number.isFinite(v)&&v>=Number(el(id).min)&&v<=Number(el(id).max));
      const fieldsUsed=available.map(([id,v])=>fields.find(f=>f[1]===id)[2]+" "+v);
      const apply=btn("带入复核参数","tf-from-review",()=>{
        if(source!==run||!live()||el("fixed").disabled||starting)return;
        for(const [id,v] of available)el(id).value=String(v);
        reset();
        message("已带入"+fieldsUsed.join("、")+"。实际点云另按本页门槛筛选，请核对后检查。");
      });
      entry.hidden=!available.length;
      if(available.length)entry.append(node("span","可沿用平差后复核的"+fieldsUsed.join("、")+"。其余条件保持本页设置。"),apply);
      if(assumptions.some(([id,v])=>v!=null&&!available.some(([k])=>k===id)))
        entry.append(node("p","部分参数超出此处范围，请单独核对。","prod-gap"));
    }
    if(imageScope){
      entry.hidden=false;
      const text=forecast?(run.snapshot.task_region?"预估按原研究区":"选片预估仅供参考")+
        "，DEM 实算按影像出图范围，覆盖率不能直接比较。":"沿用本次影像出图范围，按勾选像对的实际支撑融合。";
      entry.append(node("p",text,"prod-note"));
    }
    const estimates=new Map((forecast?.pairs||[]).map(i=>[i.id,i]));
    el("list").replaceChildren();
    for(const p of run.pair_results){
      const row=node("label",undefined,"check"),b=node("input");
      b.type="checkbox";b.value=p.id;b.disabled=p.status!=="succeeded";b.checked=!b.disabled;
      const desc=p.indices.map(i=>run.snapshot.images[i].product_id).join(" ＋ ");
      const estimate=estimates.get(p.id);
      const prefix=estimate?(imageScope&&run.snapshot.task_region?"原区预估 ":"预估 ")+num(estimate.expected)+"% · ":"";
      row.append(b,node("span",pairName(p)+" · "+desc),
        node("span",prefix+(b.disabled?reason[p.status]||"不可用":"DEM "+num(p.coverage)+"%"),"muted"));
      el("list").append(row);
    }
    el("conditions").onclick=()=>window.imagePicker.checklist({title:"按条件选择融合像对",unit:"对",changed:reset,
      valid:()=>source===run&&live()&&!starting&&!el("fixed").disabled,
      items:run.pair_results.map((p,i)=>({box:el("list").children[i].querySelector("input"),
        name:p.indices.map(n=>run.snapshot.images[n].product_id).join(" + "),
        kind:sensors[p.sensor]||sensors[run.snapshot.images[p.indices[0]].sensor],coverage:p.coverage}))});
    const restored=lastForm&&lastForm.id===JSON.stringify(owner);
    if(restored){
      applyForm(lastForm.options);
      if(!el("review").checked||el("point-fusion").checked||el("align").value!=="report")el("model").open=true;
      if(Number(el("interpolate_m").value)>0)el("reference").open=true;
    }
    dialog.showModal();dialog.scrollTop=0;
    initWeights(run);
    reset();
    if(restored&&selected().length)message("已恢复本组勾选和手填条件。可点「全选可用」纳入本次全部成功像对。跨组、调权及 LOLA 需重新选择。");
  }
  function read(){
    if(!live())throw Error(changed);
    if(dirty||saving)throw Error("请先保存当前任务，再检查融合方案。");
    const options={mode:"terrain_fusion",parent_id:source.id,pair_ids:selected(),align:el("align").value,
      use_lola:el("use").checked,fill_lola:el("fill").checked,local_review:el("review").checked};
    if(el("point-fusion").checked)options.point_fusion=true;
    if(options.use_lola&&!owner.reference)throw Error("该方案需要 LOLA，请先在「影像处理」绑定 LOLA DEM，或改用其他方案。");
    if(!options.pair_ids.length)throw Error("请先勾选至少一对可用影像。");
    const extra=extraRuns();
    if(extra.length)options.additional_runs=extra;
    const mode=el("weighting").value,ref=baseEntry();
    if(mode){
      if(!extra.length&&new Set(source.pair_results.filter(p=>options.pair_ids.includes(p.id)).map(p=>p.sensor)).size!==2)
        throw Error("请各选至少一对 NAC 和 ShadowCam。单源请使用默认权重。");
      options.weighting=mode;
      if(el("weight-base").value&&!ref)throw Error("当前组片与基线不符，请重新选择基线。");
      if(ref){
        if(!samePairs(options.pair_ids,ref.options.pair_ids))throw Error("基线像对已不可用，请重新选择。");
        options.weight_base=ref.id;options.pair_ids=ref.options.pair_ids;
        if(extra.length)options.additional_runs=ref.options.additional_runs;
      }
      if(mode==="tune"){
        if(!ref?.trials.some(t=>t.id===el("tune-run").value))throw Error("请选择同一基线和调参组检验。没有调参记录时可选择对称先验。");
        options.tune_run=el("tune-run").value;
      }
    }
    const goal=window.targetsUI.saved();
    if(goal)options.target_version=goal.version;
    for(const [,id,title] of fields){
      const f=el(id);
      if(!f.validity.valid){
        if(f.closest("details"))f.closest("details").open=true;
        f.focus();f.scrollIntoView({block:"center"});
        throw Error(title+" 请填写 "+f.min+"–"+f.max+" 范围内的"+(f.step==="1"?"整数。":"数值。"));
      }
      options[id]=f.value===""?null:Number(f.value);
    }
    return options;
  }
  for(const id of ["all","none"])el(id).onclick=()=>{
    for(const box of el("list").querySelectorAll("input:not(:disabled)"))box.checked=id==="all";
    reset();
  };
  el("align").onchange=()=>{if(el("align").value==="xyz")el("point-fusion").checked=true;};
  el("point-fusion").onchange=()=>{
    if(!el("point-fusion").checked&&el("align").value==="xyz")el("align").value="report";
  };
  el("fields").addEventListener("input",reset);
  el("fields").addEventListener("change",reset);
  function close(){
    if(!source)return;
    // 仅在本窗口记住手动草稿。不要把锁定基线、追加组或 LOLA 授权带入下次检查。
    lastForm={id:JSON.stringify(owner),options:{...(draft||captureForm()),use_lola:false,fill_lola:false}};
    token++;sourceTicket++;fetchId++;
    source=owner=null;starting=false;
    reviewed(null);
    el("close").disabled=el("fields").disabled=false;
    if(dialog.open)dialog.close();
  }
  function invalidate(text){
    reviewed(null);
    el("checks").replaceChildren();
    message(text,true);
  }
  function confirmOptions(options){
    if(JSON.stringify(read())!==JSON.stringify(options))throw Error("设置或生产指标已变化，请重新检查。");
  }
  function sameCamera(original,actual){
    return actual?.binding&&actual.network_sha256===original.network_sha256&&
      ["id","solution_sha256","run_id","version"].every(k=>original.binding[k]===actual.binding[k]);
  }
  function sameGroups(snapshot,options){
    // 跨组时相同的像对编号可出现在不同分区。按原运行、原像对、相机及两份报告逐对核对。
    const links=snapshot.additional_parents||[],sol=snapshot.camera_solution;
    if(links.length!==options.additional_runs.length||!sol)return false;
    let index=0;
    for(const [i,group] of [options,...options.additional_runs].entries()){
      const rid=i?group.id:source.id,entry=i?candidates.get(rid):null;
      const camera=i?entry?.solution:source.snapshot.camera_solution?.binding?.id;
      const link=i?links[i-1]:snapshot.upstream;
      if(!camera||link?.id!==rid||i&&(entry?.hash!==group.hash||link.hash!==group.hash))return false;
      const component=sol.components?sol.components.find(c=>c.binding?.id===camera):sol;
      const original=i?entry:source.snapshot.camera_solution;
      if(component?.binding?.id!==camera||!original.binding||!sameCamera(original,component))return false;
      for(const id of group.pair_ids){
        const pair=(i?entry.pairs:source.pair_results).find(p=>p.id===id);
        const actual=snapshot.groups[index++];
        if(pair?.status!=="succeeded"||actual?.source_run!==rid||actual.source_pair!==id||
           actual.source_number!==pair.number||actual.sensor!==pair.sensor||actual.camera_id!==camera)return false;
        if(i){
          const reports=Object.entries(pair.reports||{});
          if(reports.length!==2||reports.some(([key,hash])=>!hash||link.reports?.[key]!==hash))return false;
        }
      }
    }
    return true;
  }
  function matches(plan,options){
    const s=plan.snapshot,o=s.options;
    if(!/^[a-f0-9]{64}$/.test(plan.hash)||s.task_id!==source.task_id||s.revision!==owner.revision||
       s.upstream?.id!==source.id||s.upstream.hash!==source.hash||s.upstream.revision!==source.revision||
       !Array.isArray(plan.blockers)||plan.runnable!==(plan.blockers.length===0)||
       !o||!window.derivedTools.sameExtent(source.snapshot,s,!!options.additional_runs))return false;
    if(Object.keys(o).length!==Object.keys(options).length||!Object.keys(options).every(k=>k==="additional_runs"||
       (k==="pair_ids"?o[k]?.join()===options[k].join():o[k]===options[k])))return false;
    // 单对重试可沿用原方案摘要，仍需核对本次实际使用的上游成果。
    if(source.completed?.length){
      const files=new Map(source.completed.flatMap(step=>step.files.map(f=>[step.id+"/"+f.role,f.sha256])));
      if(!s.upstream.files?.length||s.upstream.files.some(f=>!f.sha256||files.get(f.id)!==f.sha256))return false;
    }
    const extra=options.additional_runs||[],added=o.additional_runs||[];
    // 处理页只默认带入一个联合解。对照实际冻结的相机和组片，不能只核对数量。
    const original=source.snapshot.camera_solution;
    if(!extra.length){
      if(!s.groups?.every((g,i)=>g.id===options.pair_ids[i]))return false;
      if(original?.binding?.solution_sha256&&!sameCamera(original,s.camera_solution))return false;
    }
    if(extra.length&&!sameGroups(s,options))return false;
    if(extra.length&&options.weight_base){
      const weight=s.weight_source;
      if(weight?.source?.id!==options.weight_base||weight.tune?.source?.id!==options.tune_run||
         s.additional_parents?.length!==extra.length||extra.some((r,i)=>r.id!==s.additional_parents[i].id||
         r.hash!==s.additional_parents[i].hash))return false;
    }
    const count=options.pair_ids.length+extra.reduce((n,row)=>n+row.pair_ids.length,0);
    return s.groups?.length===count&&added.length===extra.length&&extra.every((row,i)=>added[i].id===row.id&&
      added[i].hash===row.hash&&added[i].pair_ids.join()===row.pair_ids.join());
  }
  el("close").onclick=close;
  dialog.oncancel=e=>{if(starting)e.preventDefault();};
  dialog.onclose=()=>{if(!dialog.open)close();};
  form.noValidate=true;
  form.onsubmit=async e=>{
    e.preventDefault();if(starting||!source||!dialog.open)return;
    reset();const seq=token;el("check").disabled=true;
    try{
      const options=read();
      message("核对格网、相机版本和上游成果…");
      const plan=await api(apiPath()+"/plan","POST",options);
      if(seq!==token)return;
      confirmOptions(options);
      const s=plan.snapshot;
      if(!matches(plan,options))throw Error("检查回执与任务、上游运行或融合条件不符，请刷新后重新检查。");
      const {note,other}=branches(source);
      if(note)el("checks").append(node("p","本组未纳入 · "+note+(other?"。可先返回原运行补算，或仅融合当前选择。":"。"),other?"warning":"prod-note"));
      for(const warning of s.warnings)el("checks").append(node("p",warning,
        s.laser_preflight?.compatible===false&&warning===s.laser_preflight.message?"error":""));
      if(!plan.runnable)throw Error(plan.blockers.join("。"));
      const goal=s.targets?(options.target_version?" · 指标 v":" · 沿用上游指标 v")+s.targets.version:"";
      message(`${s.groups.length} 对 → 1 幅 DEM · 相机采样 ${num(s.cell_pixels*s.grids.output.resolution_m)} m · 预计占用 ${num(s.budget.estimated_bytes/1024**3)} GiB`+goal);
      reviewed({options,hash:plan.hash});
      el("checks").scrollIntoView({block:"nearest"});
    }catch(error){if(seq===token)message(error.message,true);}
    finally{if(seq===token)el("check").disabled=!live()||!selected().length;}
  };
  el("queue").onclick=()=>{
    if(starting||!checked)return;
    try{
      confirmOptions(checked.options);
      const seq=token;
      window.computeUI.add("production",checked,()=>{if(seq===token)close();});
    }catch(e){invalidate(e.message);}
  };
  el("start").onclick=async()=>{
    if(!checked||starting)return;
    const seq=token;
    try{
      confirmOptions(checked.options);
      starting=true;
      el("close").disabled=el("fields").disabled=el("check").disabled=el("queue").disabled=el("start").disabled=true;
      message("正在启动后台处理…");
      const started=await api(apiPath(),"POST",checked);
      if(seq!==token)return;
      if(!live()||!/^[a-f0-9]{32}$/.test(started?.id)||started.id===source.id||
         checked.options.additional_runs?.some(r=>r.id===started.id)||started.hash!==checked.hash||
         started.status!=="queued"||started.task_id!==source.task_id||started.revision!==owner.revision)
        throw Error("启动回执与当前版本不符，请回原任务的运行记录核实后再操作。");
      close();await window.productionUI.showRun(started.id);
    }catch(error){
      if(seq===token)invalidate(error.message);
    }finally{
      if(seq===token){
        starting=false;el("close").disabled=el("fields").disabled=false;
        el("check").disabled=!live()||!selected().length;
      }
    }
  };


  function actions(run,busy){
    const root=el("actions");
    if(owner&&(busy||owner.key!==identity(run)||!live()))close();
    root.replaceChildren();
    if(run.pair_results?.length&&!run.snapshot.options?.trial&&run.snapshot.options?.pair_mode==="local"){
      const handoff=$("prod-register-network");
      const next=handoff&&!handoff.hidden?"点上方「按原组合转入控制网」，完成联合平差后按原组合重建。":
        "请先在批量 DEM 草稿中按组合建控制网，用联合平差相机重建。";
      root.append(node("span","本次各对独立生成。要融合成一幅 DEM，"+next,"muted"));
    }else if(run.pair_results?.length&&!run.snapshot.options?.trial){
      const {available,note,other}=branches(run);
      const show=btn(available>1?"融合为一幅 DEM":"DEM 质检与融合","tf-open",()=>open(run));
      show.className="primary";
      show.disabled=busy||!available;
      const status=busy?"运行结束或暂停后，可融合已完成的像对。":
        !available?"本次暂无可用 DEM。请先查看下方各对状态。":
        "本次可用 "+available+" 对"+(note?"，"+note:"")+"。默认仅用本次成功像对，检查方案后再运行。";
      root.append(show,node("span",status,other&&!busy?"warning":"muted"));
    }
    if(run.snapshot.upstream){
      const rid=run.snapshot.upstream.id;
      root.append(btn("查看上游运行","tf-parent",()=>window.productionUI.showRun(rid)));
      for(const [i,r] of (run.snapshot.additional_parents||[]).entries()){
        root.append(btn("第 "+(i+2)+" 组 · "+r.id.slice(0,8),"tf-parent-"+i,()=>window.productionUI.showRun(r.id)));
      }
    }
    root.hidden=!root.children.length;
  }
  function report(body,r,run,step,invalid){
    const f=r.fusion,screen=r.screening;
    if(screen){
      const a=screen.geometry,c=screen.counts;
      if(screen.scope==="candidate")body.append(node("strong","以下为重匹配候选，含外扩范围。更新后的支撑见下方。"));
      if(screen.aggregation==="screened_points")body.append(node("p","逐点联合 · 格内孤立点剔除 "+num(c.robust_reject)+" 个 · "+
        (screen.scope==="candidate"?"候选筛后 ":"本对筛后 ")+num(c.screened_points)+" 个真实落点"));
      body.append(node("p",`原始落点 ${num(c.raw)} · 筛后 ${num(c.passed)} · 直接支撑 ${num(c.direct_screened)} 格 · 邻域 ${num(c.neighbour)} 格`));
      body.append(node("p",`交会角中位 ${num(a.angle.median)}° · 模型高程标准差中位 ${num(a.sigma.median)} m · 采样 ${num(a.angle.n)} / ${num(a.sampled)} 处（${a.step_m} m）`));
      body.append(node("p",`孤立突变 ${num(c.isolated_spike)} 格 · 格内离散较大 ${num(c.dispersion)} 格 · 几何未知 ${num(c.unknown_geometry)} 格`));
      body.append(node("p",`估算假设为单轴像点 ${a.pixel_sigma} px、位置 ${a.position_sigma} m。实际高程精度待检。`));
    }
    if(!f)return;
    const n=f.stereo.area_pixels;
    const histogram=f.histogram;
    const multiple=counts=>pct(counts.slice(2).reduce((a,b)=>a+b,0),n);
    body.append(node("p",`纯立体 ${pct(f.stereo.valid_pixels,n)} · 直接落点 ${pct(f.direct,n)} · 最终完整率 ${pct(r.raster.valid_pixels,n)}`,"tf-support"));
    if(n>0&&histogram.pairs.length&&histogram.disjoint.length)
      body.append(node("p",`至少 2 对覆盖 ${multiple(histogram.pairs)} · 至少 2 对互不共景 ${multiple(histogram.disjoint)}`));
    const fills=[`插值 ${num(f.fill.interpolation)} 格`,`LOLA 补缺 ${num(f.fill.lola)} 格`];
    if(f.fill.interpolation||f.fill.lola)body.append(node("p",fills.join(" · ")+"，仅计入最终完整率。"));
    if(f.conflicts)body.append(node("p",`纯立体高差冲突，留空 ${num(f.conflicts)} 格`,"prod-gap"));
    if(Object.keys(f.by_sensor).length>1)
      body.append(node("p",Object.entries(f.by_sensor).map(([k,v])=>sensors[k]+" 分源覆盖 "+pct(v.valid_pixels,n)).join(" · ")));
    if(f.cloud)body.append(node("p","逐点联合 · "+num(f.cloud.points)+" 个实际贡献点 · "+num(f.cloud.contributing_pairs)+
      " 对参与 · "+num(f.cloud.xy_applied)+" 对采用水平平移。联合点表 joint-points.csv 不含补缺与未裁决冲突格。"));
    if(f.weighting){
      const w=f.weighting,c=w.counts;
      const note=node("p",w.enabled?
        `局部调权 · 试验 · NAC 先验 ${num(w.prior,4)} · 调整 ${num(c.local)} 格 · 沿用默认 ${num(c.baseline)} 格`:
        "跨源配准或质量证据不足，已沿用默认权重。请复核相机和误差图。",w.enabled?"muted":"prod-gap");
      note.classList.add("tf-weight-summary");
      body.append(note,node("p",`原冲突候选 ${num(c.candidate_nac+c.candidate_shadowcam)} 格（NAC ${num(c.candidate_nac)}，ShadowCam ${num(c.candidate_shadowcam)}） · 另需复查 ${num(c.review_nac+c.review_shadowcam)} 格 · 未决 ${num(c.unresolved)} 格。`));
      if(f.reviewed)body.append(node("p",`最终地形已人工采纳 NAC ${num(f.reviewed.nac)} 格、ShadowCam ${num(f.reviewed.shadowcam)} 格。仅计完整率，保留原始风险。来源图可查，支持撤回另存。`,"prod-gap"));
      else if(c.candidate_nac+c.candidate_shadowcam)body.append(node("p","候选未自动写入。打开最终地形点选「逐对复核」，或框选后按来源复核。","muted"));
    }
    if(f.weighting&&!invalid){
      const row=node("div",undefined,"button-row"),ref=run.snapshot.weight_source;
      const view=(role,peer)=>window.resultView.show(run,step.id+"/"+role,false,peer);
      row.append(btn("查看权重与冲突区","tf-decisions",()=>view("decision")));
      if(run.status==="succeeded"&&(f.weighting.counts.candidate_nac+f.weighting.counts.candidate_shadowcam)){
        row.append(btn("定位并复核冲突候选","tf-review-candidates",()=>window.resultView.show(run,step.id+"/product",true)));
        if(f.reviewed)row.append(btn("查看最终来源","tf-reviewed",()=>view("source")));
      }
      if(ref){
        row.append(btn("与基线对比","tf-compare",()=>view("stereo",ref.source.id)));
        if(ref.tune){
          const t=ref.tune;
          body.append(node("p",`调参组 ${num(t.orbits)} 轨 · 共同 ${num(t.points)} 点 · ${t.fallback?"样本支撑不足，已回退 0.5":"按轨等权拟合"}。调参高差只作对照。`));
          row.append(btn("查看调参依据","tf-used-tune",()=>window.productionUI.showRun(t.source.id)));
        }
      }
      body.append(row);
    }
    const byId=new Map(f.pairs.map(p=>[p.id,p]));
    const problems=new Map();
    for(const fit of f.registration){
      if(!Object.hasOwn(advice,fit.status))continue;
      if(!problems.has(fit.status))problems.set(fit.status,[]);
      problems.get(fit.status).push(fit.id);
    }
    if(problems.size){
      const note=node("div",undefined,"prod-note");
      note.append(node("strong","配准复核 · 以下像对未施加高程改正"));
      const taskEpoch=()=>typeof taskTicket==="undefined"?0:taskTicket;
      const task=run.task_id,epoch=taskEpoch(),original=identity(run);
      const liveTask=()=>task===current?.id&&epoch===taskEpoch();
      const here=()=>liveTask()&&!$("results-panel").hidden&&$("prod-runs").value===run.id;
      function network(record,id){
        if(!record.task_id||!record.id||!record.hash||record.status!=="succeeded"||
          record.invalid_steps?.[step.id]||record.recheck_pending||record.recheck_count)return;
        const snap=record.snapshot,camera=snap.camera_solution,pair=byId.get(id);
        const groups=snap.groups?.filter(g=>g.id===id);
        if(!pair||!camera||groups?.length!==1)return;
        const group=groups[0],indices=group.indices;
        if(!Array.isArray(indices)||indices.length!==2||!indices.every(i=>Number.isInteger(i)&&i>=0&&snap.images?.[i]?.id)||
          ["number","camera_id","source_pair","source_run"].some(k=>pair[k]!=null&&group[k]!=null&&pair[k]!==group[k]))return;
        const ids=indices.map(i=>snap.images[i].id);
        if(ids[0]===ids[1]||camera.updated&&indices.some(i=>camera.updated[i]?.image_id!==snap.images[i].id))return;
        let ref=camera.binding;
        if(camera.components){
          // Combined runs use remapped image indices. Never borrow another group's binding.
          const owners=camera.components.filter(c=>indices.some(i=>c.indices?.includes(i)));
          if(!group.camera_id||owners.length!==1||!indices.every(i=>owners[0].indices.includes(i)))return;
          ref=owners[0].binding;
        }
        if(!ref?.run_id||!ref.version||!ref.id||!ref.solution_sha256||
          [group.camera_id,pair.camera_id].some(key=>key!=null&&key!==ref.id))return;
        return {run_id:ref.run_id,version:ref.version,adjustment:{id:ref.id,sha256:ref.solution_sha256},ids};
      }
      for(const [status,keys] of problems){
        const ids=keys.map(id=>byId.get(id)?.number??id);
        note.append(node("p","第 "+ids.slice(0,6).join("、")+(ids.length>6?" 等 "+ids.length:"")+" 对 · "+
          labels[status]+"。"+advice[status]));
        if(invalid)continue;
        const links=node("div",undefined,"button-row");
        for(const id of keys){
          const origin=network(run,id);
          if(!origin)continue;
          const caption="第 "+byId.get(id).number+" 对",key="tf-network-"+step.id+"-"+id+"-"+status;
          const matches=record=>{
            if(record.task_id!==task||record.id!==run.id||identity(record)!==original)return false;
            const check=record.completed?.find(s=>s.id===step.id)?.result?.fusion;
            if(check&&!check.registration.some(fit=>fit.id===id&&fit.status===status))return false;
            return JSON.stringify(network(record,id))===JSON.stringify(origin);
          };
          const open=btn(caption+" · 核对原控制网",key,()=>{
            if(!here()||!open.isConnected||!matches(run))return;
            const {ids,run_id,version,adjustment}=origin;
            window.controlUI.showVersion({run_id,version,adjustment,review:{ids,
              label:"DEM 融合 "+run.id.slice(0,8)+" · "+caption+" · "+labels[status],
              async back(){
                if(!liveTask()||!window.controlUI.canLeave())return;
                const fresh=await window.productionUI.showRun(run.id);
                if(!fresh||!here())return;
                const target=$(key);
                if(!matches(fresh)||!target?.isConnected)
                  throw Error("原融合成果或控制网绑定已变更，请重新核对配准诊断。");
                const panel=target.closest("details");
                if(panel)panel.open=true;
                target.scrollIntoView({block:"center"});target.focus({preventScroll:true});
              }
            }});
          });
          links.append(open);
        }
        if(links.children.length>3){
          const more=node("details");
          more.append(node("summary","核对原控制网 · "+links.children.length+" 对"),links);
          note.append(more);
        }else if(links.children.length)note.append(links);
      }
      if(!invalid){
        const actions=node("div",undefined,"button-row");
        for(const [role,name] of [["difference","查看 NAC − ShadowCam 高差"],["risks","查看融合风险"]]){
          if(step.files?.some(q=>q.role===role))actions.append(btn(name,"tf-"+role,
            ()=>window.resultView.show(run,step.id+"/"+role,false)));
        }
        if(actions.children.length)note.append(actions);
      }
      body.append(note);
    }
    const extra=node("details");
    extra.append(node("summary","覆盖次数、配准诊断与来源"));
    extra.append(node("p","按本次出图范围计算。同一格内，A+B 和 B+C 共用观测 B，合格时算 2 对，要求互不共景时只算 1 对。补缺不增加像对次数。"),
      node("p",`多对共用观测 ${num(f.risks.shared)} 格 · 纯立体冲突留空 ${num(f.conflicts)} 格`));
    if(!f.fill.interpolation&&!f.fill.lola)extra.append(node("p",fills.join(" · ")));
    if(Object.keys(f.by_sensor).length===1)
      for(const [k,v] of Object.entries(f.by_sensor))extra.append(node("p",sensors[k]+" 分源覆盖 "+pct(v.valid_pixels,n)));
    for(const [key,title] of [["pairs","合格像对"],["observations","不同观测"],["disjoint","互不共景的像对"]]){
      const parts=histogram[key].flatMap((count,i)=>count&&i?[i+(key==="observations"?" 次 ":" 对 ")+pct(count,n)]:[]);
      extra.append(node("p",title+" · "+(parts.join("，")||"无有效支撑")));
    }
    for(const fit of f.registration){
      const p=byId.get(fit.id);
      if(!p)continue;
      const group=run.snapshot.groups?.find(item=>item.id===fit.id);
      const names=group?.indices?.map(i=>run.snapshot.images?.[i]?.product_id).filter(Boolean)??[];
      extra.append(node("p",`第 ${p.number} 对 · 权重图第 ${p.band} 波段 · 贡献 ${num(p.pixels)} 格 · ${labels[fit.status]||"状态未知"}`));
      if(names.length)extra.append(node("small",names.join(" ＋ "),"muted"));
      const anchor=fit.anchor==="lola"?"LOLA":byId.has(fit.anchor)?"第 "+byId.get(fit.anchor).number+" 对":"未知";
      if(fit.status!=="anchor")extra.append(node("p",`比较基准 ${anchor} · 可用样本 ${num(fit.samples)} 处`));
      const shift=fit.horizontal==="flat"?"平地缺少可估坡度":Number.isFinite(fit.dx_m)&&Number.isFinite(fit.dy_m)?
        `X ${num(fit.dx_m)} m，Y ${num(fit.dy_m)} m`+(fit.move_m?"（改正前）":"（仅诊断）"):"未能估计";
      if(fit.common)extra.append(node("p",`相对高差中位 ${num(fit.common.median)} m · NMAD ${num(fit.common.nmad)} m · 相对水平偏移 ${shift} · 施加高程改正 ${num(fit.correction_m)} m`));
      if(fit.before)extra.append(node("p",`内部留出 ${num(fit.check)} 处 · 假设垂直改正前后 MAE ${num(fit.before.mae,4)} / ${num(fit.after_vertical.mae,4)} m`));
      if(fit.xy_check){
        const reason={insufficient:"坡向、条件数或偏移量不满足要求",lost_support:"重新落格后支撑不足",
          negligible:"估计水平位移可忽略",no_gain:"实际留出区没有稳定改善",
          no_xy_gain:"固定相同的高程改正后，水平平移没有额外改善"}[fit.xy_check];
        const info=fit.move_m?`点云平移 X ${num(fit.move_m[0],4)} m，Y ${num(fit.move_m[1],4)} m`:
          "保留原水平位置 · "+(reason||"待复核");
        extra.append(node("p",info+(fit.after_xyz?` · 重新落格同点 ${num(fit.xy_test_count)} 处，MAE ${num(fit.before_xyz.mae,4)} → ${num(fit.after_xyz.mae,4)} m`:"")));
        if(fit.same_z)extra.append(node("small","同样的高程改正、保持原水平位置时 MAE "+num(fit.same_z.mae,4)+" m","muted"));
      }
    }
    extra.append(node("p","各项均按本次出图范围内的格网统计，配准比较仅反映相对一致性。检测到共享影像时已限制权重，互不共景仍可能有共同系统误差。"));
    body.append(extra);
  }
  window.terrainFusionUI={actions,report,close};
})();
