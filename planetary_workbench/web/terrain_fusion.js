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
      required:value!=="",defaultValue:String(value),placeholder:"不限"});
    label.append(field);el(group).append(label);
  }
  const num=(v,d=2)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumFractionDigits:d}):"未知";
  const pct=(a,b)=>num(100*a/b)+"%";
  const sensors={nac:"NAC",shadowcam:"ShadowCam"};
  const btn=(title,id,f)=>{const b=node("button",title);b.id=id;b.type="button";b.onclick=f;return b;};
  const labels={anchor:"内部比较基准",reported:"仅报告偏差",adjusted:"已按留出结果校正高程",
    rank_deficient:"坡向支撑不足",horizontal_review:"水平错位，需复核相机",large_bias:"超出垂直改正上限",
    no_improvement:"留出区未改善",no_support:"缺少可靠重叠",resolution:"分辨率差太大"};
  let source=null,checked=null,token=0,starting=false;
  const selected=()=>[...el("list").querySelectorAll("input:checked")].map(i=>i.value);
  const apiPath=()=>`tasks/${source.task_id}/production`;
  function message(text,error=false){
    el("message").textContent=text;el("message").classList.toggle("error",error);
  }
  function reset(){
    token++;checked=null;el("queue").disabled=el("start").disabled=true;
    el("checks").replaceChildren();
    el("count").textContent=`选择像对 · 已选 ${selected().length} 对`;
    el("check").disabled=!selected().length||starting;
    el("fill").disabled=!el("use").checked;
    if(el("fill").disabled)el("fill").checked=false;
    message("只使用本次勾选的像对。检查通过后可开始独立运行。");
  }
  let baselines=[],fetchId=0,draft=null,lookupError="";
  const baseEntry=()=>baselines.find(v=>v.id===el("weight-base").value);
  const stamp=iso=>new Date(iso).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",hour12:false});
  function captureForm(){
    return {pair_ids:selected(),align:el("align").value,use_lola:el("use").checked,fill_lola:el("fill").checked,
      local_review:el("review").checked,...Object.fromEntries(fields.map(([,id])=>[id,el(id).value]))};
  }
  function applyForm(opts){
    for(const [,id] of fields)el(id).value=opts[id]??"";
    el("align").value=opts.align;el("use").checked=opts.use_lola;
    el("fill").checked=opts.fill_lola;el("review").checked=opts.local_review;
    for(const box of el("list").querySelectorAll("input"))box.checked=opts.pair_ids.includes(box.value)&&!box.disabled;
  }
  function selectWeights(changedMode=false){
    const mode=el("weighting").value,tuning=mode==="tune";
    el("weight-bases").hidden=!mode;
    el("weight-trials").hidden=!tuning;
    const baseline=el("weight-base");
    if(changedMode){
      const prior=baseline.value;
      baseline.replaceChildren(new Option(tuning?"请选择调参基线":"重新质检所选像对",""));
      for(const item of baselines){
        if(tuning&&!item.trials.length)continue;
        const o=item.options;
        const label=`${stamp(item.created)} · ${o.pair_ids.length} 对 · ${o.align==="vertical"?"校正":"报告"}`;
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
    hint.textContent=method+size+msg+"冲突候选只供复核，不写入 DEM。"+lookupError;
  }
  async function initWeights(run){
    const seq=++fetchId;
    baselines=[];draft=null;lookupError="";
    el("fixed").disabled=false;
    el("weight-group").hidden=new Set(run.pair_results.filter(p=>p.status==="succeeded").map(p=>p.sensor)).size<2;
    el("weighting").value="";el("weight-base").replaceChildren();selectWeights(true);
    if(el("weight-group").hidden)return;
    el("weighting").options[2].disabled=true;
    try{
      const list=await api(apiPath()+"/"+run.id+"/weight-sources");
      if(source!==run||seq!==fetchId)return;
      baselines=list.filter(v=>v.options.pair_ids.every(id=>run.pair_results.some(p=>p.id===id&&p.status==="succeeded")));
    }catch(error){
      if(source!==run||seq!==fetchId)return;
      lookupError="基线未载入。"+error.message;
    }
    if(source===run&&seq===fetchId){
      el("weighting").options[2].disabled=false;
      selectWeights(true);
    }
  }
  el("weighting").onchange=()=>selectWeights(true);
  el("weight-base").onchange=()=>selectWeights();
  el("tune-run").onchange=()=>selectWeights();
  function open(run){
    source=run;form.reset();
    el("fields").disabled=false;
    for(const detail of form.querySelectorAll("details"))detail.open=false;
    const forecast=run.selection_evidence;
    const entry=el("estimate");entry.replaceChildren();entry.hidden=!forecast;
    if(forecast){
      const o=forecast.settings;
      const assumptions=[["min_angle",o.min_angle],["pixel_sigma",o.pixel_sigma],["position_sigma",o.position_sigma],["maximum_sigma",o.rmse]];
      const available=assumptions.filter(([id,v])=>Number.isFinite(v)&&v>=Number(el(id).min)&&v<=Number(el(id).max));
      const fieldsUsed=available.map(([id,v])=>fields.find(f=>f[1]===id)[2]+" "+v);
      const apply=btn("带入复核参数","tf-from-review",()=>{
        for(const [id,v] of available)el(id).value=String(v);
        reset();
        message("已带入"+fieldsUsed.join("、")+"。实际点云另按本页门槛筛选，请核对后检查。");
      });
      entry.append(node("span","可沿用平差后复核的"+fieldsUsed.join("、")+"。其余条件保持本页设置。"),apply);
      if(assumptions.some(([id,v])=>v!=null&&!available.some(([k])=>k===id)))
        entry.append(node("p","部分参数超出此处范围，请单独核对。","prod-gap"));
    }
    const estimates=new Map((forecast?.pairs||[]).map(i=>[i.id,i]));
    el("list").replaceChildren();
    for(const p of run.pair_results){
      const row=node("label",undefined,"check"),b=node("input");
      b.type="checkbox";b.value=p.id;b.disabled=p.status!=="succeeded";b.checked=!b.disabled;
      const desc=p.indices.map(i=>run.snapshot.images[i].product_id).join(" ＋ ");
      const estimate=estimates.get(p.id);
      const prefix=estimate?"预估 "+num(estimate.expected)+"% · ":"";
      row.append(b,node("span",`第 ${p.number} 对 · ${desc}`),node("span",prefix+(b.disabled?"不可用":"DEM "+num(p.coverage)+"%"),"muted"));
      el("list").append(row);
    }
    el("conditions").onclick=()=>window.imagePicker.checklist({title:"按条件选择融合像对",unit:"对",changed:reset,
      items:run.pair_results.map((p,i)=>({box:el("list").children[i].querySelector("input"),
        name:p.indices.map(n=>run.snapshot.images[n].product_id).join(" + "),
        kind:sensors[run.snapshot.images[p.indices[0]].sensor],coverage:p.coverage}))});
    initWeights(run);
    reset();dialog.showModal();dialog.scrollTop=0;
  }
  function read(){
    if(!source||current?.id!==source.task_id||dirty||saving)throw Error("请先保存当前任务，再检查融合方案。");
    const options={mode:"terrain_fusion",parent_id:source.id,pair_ids:selected(),align:el("align").value,
      use_lola:el("use").checked,fill_lola:el("fill").checked,local_review:el("review").checked};
    if(!options.pair_ids.length)throw Error("请先勾选至少一对可用影像。");
    const mode=el("weighting").value,ref=baseEntry();
    if(mode){
      if(new Set(source.pair_results.filter(p=>options.pair_ids.includes(p.id)).map(p=>p.sensor)).size!==2)
        throw Error("请各选至少一对 NAC 和 ShadowCam。单源请使用默认权重。");
      options.weighting=mode;
      if(ref){
        if(ref.options.pair_ids.some(id=>!options.pair_ids.includes(id)))throw Error("基线像对已不可用，请重新选择。");
        options.weight_base=ref.id;options.pair_ids=ref.options.pair_ids;
      }
      if(mode==="tune"){
        if(!ref||!el("tune-run").value)throw Error("请选择同一基线和调参组检验。没有调参记录时可选择对称先验。");
        options.tune_run=el("tune-run").value;
      }
    }
    const goal=window.targetsUI.saved();
    if(goal)options.target_version=goal.version;
    for(const [,id,title] of fields){
      const f=el(id);
      if(!f.validity.valid){
        if(f.closest("details"))f.closest("details").open=true;
        f.focus();throw Error(title+" 请填写 "+f.min+"–"+f.max+" 范围内的数值。");
      }
      options[id]=f.value===""?null:Number(f.value);
    }
    return options;
  }
  for(const id of ["all","none"])el(id).onclick=()=>{
    for(const box of el("list").querySelectorAll("input:not(:disabled)"))box.checked=id==="all";
    reset();
  };
  el("fields").addEventListener("input",reset);
  el("fields").addEventListener("change",reset);
  el("close").onclick=()=>dialog.close();
  dialog.oncancel=e=>{if(starting)e.preventDefault();};
  dialog.onclose=()=>{token++;checked=null;source=null;};
  form.noValidate=true;
  form.onsubmit=async e=>{
    e.preventDefault();if(starting)return;
    reset();const seq=token;el("check").disabled=true;
    try{
      const options=read();
      message("核对格网、相机版本和上游成果…");
      const plan=await api(apiPath()+"/plan","POST",options);
      if(seq!==token)return;
      const s=plan.snapshot;
      for(const warning of s.warnings)el("checks").append(node("p",warning));
      if(!plan.runnable)throw Error(plan.blockers.join("。"));
      checked={options,hash:plan.hash};el("queue").disabled=el("start").disabled=false;
      message(`${s.groups.length} 对 · 相机采样 ${num(s.cell_pixels*s.grids.output.resolution_m)} m · 预计占用 ${num(s.budget.estimated_bytes/1024**3)} GiB`);
      el("checks").scrollIntoView({block:"nearest"});
    }catch(error){if(seq===token)message(error.message,true);}
    finally{if(seq===token)el("check").disabled=!selected().length;}
  };
  el("queue").onclick=()=>{
    if(starting||!checked)return;
    try{
      if(JSON.stringify(read())!==JSON.stringify(checked.options)){reset();return;}
      window.computeUI.add("production",checked,()=>dialog.close());
    }catch(e){message(e.message,true);}
  };
  el("start").onclick=async()=>{
    if(!checked||starting)return;
    const seq=token;
    try{
      if(JSON.stringify(read())!==JSON.stringify(checked.options))throw Error("设置已变化，请重新检查。");
      starting=true;
      el("close").disabled=el("fields").disabled=el("check").disabled=el("queue").disabled=el("start").disabled=true;
      message("正在启动后台处理…");
      const started=await api(apiPath(),"POST",checked);
      if(seq===token){
        dialog.close();await window.productionUI.showRun(started.id);
      }
    }catch(error){
      if(seq===token){checked=null;message(error.message,true);}
    }finally{
      starting=false;el("close").disabled=el("fields").disabled=el("check").disabled=false;
    }
  };


  function actions(run,busy){
    const root=el("actions");
    root.replaceChildren();
    if(run.pair_results?.length){
      const show=btn("DEM 质检与融合","tf-open",()=>open(run));
      show.className="primary";
      show.disabled=busy||!run.pair_results.some(p=>p.status==="succeeded");
      root.append(show,node("span",busy?"运行结束或暂停后，可选择已完成的像对。":"同一相机解 · 按传感器分别融合，再核查高差。","muted"));
    }
    if(run.snapshot.upstream){
      const rid=run.snapshot.upstream.id;
      root.append(btn("查看上游运行","tf-parent",()=>window.productionUI.showRun(rid)));
    }
    root.hidden=!root.children.length;
  }
  function report(body,r,run,step,invalid){
    const f=r.fusion,screen=r.screening;
    if(screen){
      const a=screen.geometry,c=screen.counts;
      if(screen.scope==="candidate")body.append(node("strong","以下为重匹配候选，含外扩范围。更新后的支撑见下方。"));
      body.append(node("p",`原始落点 ${num(c.raw)} · 筛后 ${num(c.passed)} · 直接支撑 ${num(c.direct_screened)} 格 · 邻域 ${num(c.neighbour)} 格`));
      body.append(node("p",`交会角中位 ${num(a.angle.median)}° · 模型高程标准差中位 ${num(a.sigma.median)} m · 采样 ${num(a.angle.n)} / ${num(a.sampled)} 处（${a.step_m} m）`));
      body.append(node("p",`孤立突变 ${num(c.isolated_spike)} 格 · 格内离散较大 ${num(c.dispersion)} 格 · 几何未知 ${num(c.unknown_geometry)} 格`));
      body.append(node("p",`估算假设为单轴像点 ${a.pixel_sigma} px、位置 ${a.position_sigma} m。实际高程精度待检。`));
    }
    if(!f)return;
    const n=f.stereo.area_pixels;
    body.append(node("p",`纯立体 ${pct(f.stereo.valid_pixels,n)} · 其中有直接落点 ${pct(f.direct,n)}（均以研究区为分母）`),
      node("p",`插值 ${num(f.fill.interpolation)} 格 · LOLA ${num(f.fill.lola)} 格 · 最终完整率 ${pct(r.raster.valid_pixels,n)}`),
      node("p",`超限待核查 ${num(f.conflicts)} 格 · 共景支持 ${num(f.risks.shared)} 格`,f.conflicts?"prod-gap":undefined));
    for(const [k,data] of Object.entries(f.by_sensor))body.append(node("p",sensors[k]+" 分源覆盖 "+pct(data.valid_pixels,n)));
    if(f.weighting){
      const w=f.weighting,c=w.counts;
      const note=node("p",w.enabled?
        `局部调权 · 试验 · NAC 先验 ${num(w.prior,4)} · 调整 ${num(c.local)} 格 · 沿用默认 ${num(c.baseline)} 格`:
        "跨源配准或质量证据不足，已沿用默认权重。请复核相机和误差图。",w.enabled?"muted":"prod-gap");
      note.classList.add("tf-weight-summary");
      body.append(note,node("p",`仅供复核 · 冲突候选 ${num(c.candidate_nac+c.candidate_shadowcam)} 格（NAC ${num(c.candidate_nac)}，ShadowCam ${num(c.candidate_shadowcam)}） · 另需复查 ${num(c.review_nac+c.review_shadowcam)} 格 · 未决 ${num(c.unresolved)} 格。均未写入正式 DEM。`));
    }
    if(f.weighting&&!invalid){
      const row=node("div",undefined,"button-row"),ref=run.snapshot.weight_source;
      const view=(role,peer)=>window.resultView.show(run,step.id+"/"+role,false,peer);
      row.append(btn("查看权重与冲突区","tf-decisions",()=>view("decision")));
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
    const extra=node("details");
    extra.append(node("summary","覆盖次数、配准诊断与来源"));
    for(const [key,title] of [["pairs","合格像对"],["observations","不同观测"],["disjoint","互不共景的像对"]]){
      const parts=f.histogram[key].flatMap((count,i)=>count&&i?[i+" 次 "+pct(count,n)]:[]);
      extra.append(node("p",title+" · "+(parts.join("，")||"无有效支撑")));
    }
    for(const fit of f.registration){
      const p=f.pairs.find(k=>k.id===fit.id);
      extra.append(node("p",`第 ${p.number} 对 · 权重图第 ${p.band} 波段 · 贡献 ${num(p.pixels)} 格 · ${labels[fit.status]}`));
      if(fit.common)extra.append(node("p",`相对高差中位 ${num(fit.common.median)} m · NMAD ${num(fit.common.nmad)} m · 相对水平偏移 ${num(fit.dx_m)} / ${num(fit.dy_m)} m · 施加高程改正 ${num(fit.correction_m)} m`));
      if(fit.before)extra.append(node("p",`内部留出 ${num(fit.check)} 处 · 假设垂直改正前后 MAE ${num(fit.before.mae,4)} / ${num(fit.after_vertical.mae,4)} m`));
    }
    extra.append(node("p","各项均按研究区内格网统计，配准比较仅反映相对一致性。检测到共享影像时已限制权重，互不共景仍可能有共同系统误差。"));
    body.append(extra);
  }
  window.terrainFusionUI={actions,report};
})();
