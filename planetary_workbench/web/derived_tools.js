"use strict";
(() => {
  const el=k=>$("dt-"+k),form=el("form"),dlg=el("dialog"),fields=el("fields");
  const num=(v,d=2)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumFractionDigits:d}):"—";
  const button=(label,cb,id)=>{
    const b=node("button",label);b.type="button";
    if(id)b.id=id;
    b.onclick=cb;return b;
  };
  function field(root,key,title,options,value,lo,hi){
    const label=node("label",title);
    const c=node(options?"select":"input");
    c.id="dt-"+key;
    if(options)for(const [id,name] of options)c.add(new Option(name,id));
    else Object.assign(c,{type:"number",min:lo,max:hi,step:"any",required:true});
    c.value=value;label.append(c);root.append(label);return c;
  }
  function list(root,items,selected=null){
    const row=node("div",undefined,"prod-line"),heading=node("strong");
    const buttons=node("div",undefined,"button-row");
    const group=node("div",undefined,"dt-list");
    for(const item of items){
      const label=node("label",undefined,"check"),input=node("input");
      Object.assign(input,{type:"checkbox",value:item.id,checked:!item.disabled&&(!selected||selected.has(item.id)),disabled:!!item.disabled});
      label.append(input,node("span",item.name),node("span",item.note,"muted"));
      group.append(label);
    }
    function update(){
      heading.textContent=`涉及影像 · 已选 ${group.querySelectorAll("input:checked").length} / ${items.length} 景`;
    }
    function toggle(on){
      for(const c of group.querySelectorAll("input:enabled"))c.checked=on;
      update();reset();
    }
    buttons.append(button("全选可用",()=>toggle(true),"dt-all"),
      button("按条件选择",()=>window.imagePicker.checklist({title:"按条件选择成果影像",unit:"景",
        items:items.map((item,i)=>({box:group.children[i].querySelector("input"),name:item.name,kind:item.note})),
        changed:()=>{update();reset();}}),"dt-conditions"),button("取消全选",()=>toggle(false),"dt-none"));
    row.append(heading,buttons);root.append(row,group);update();
    group.addEventListener("input",update);
    return ()=>[...group.querySelectorAll("input:checked")].map(c=>c.value);
  }
  let session=null;
  function message(t,error=false){
    el("message").textContent=t;
    el("message").classList.toggle("error",error);
  }
  function clear(){
    session?.destroy?.();
    session=null;
    if(dlg.open)dlg.close();
  }
  const runKey=run=>JSON.stringify([run.task_id,run.id,run.hash,run.revision,run.attempt,run.status,
    run.completed?.map(step=>[step.id,step.files?.map(f=>[f.role,f.sha256])])]);
  const owns=s=>session===s&&dlg.open;
  const valid=s=>current?.id===s.run.task_id&&current.revision===s.revision&&runKey(s.run)===s.key;
  const changed="任务版本或上游成果已变化，请关闭后重新打开。";
  function actions(s){
    const ready=!!s.check;
    el("check").hidden=ready;
    el("check").disabled=ready||!valid(s)||!s.ids().length;
    el("queue").hidden=el("start").hidden=!ready;
    el("queue").disabled=el("start").disabled=!ready||!!s.busy;
    el("close").disabled=fields.disabled=!!s.busy;
  }
  function reset(){
    const s=session;
    if(!s||s.busy)return;
    s.check=null;s.ticket++;
    actions(s);
    el("checks").replaceChildren();
    if(!valid(s))return message(changed,true);
    message(el("check").disabled?"请先选择影像。":"检查后可加入队列或手动开始，原成果保留。");
    s.changed?.();
  }
  function open(run,title,action,build){
    if(!current||current.id!==run.task_id)return;
    clear();
    fields.replaceChildren();fields.disabled=el("close").disabled=false;
    el("title").textContent=title;el("start").textContent=action;
    session=Object.assign({run,url:`tasks/${run.task_id}/production`,ticket:0,
      revision:current.revision,key:runKey(run)},build(run,fields));
    reset();dlg.showModal();dlg.scrollTop=0;
    session.opened?.();
  }
  // 服务端会重排参数键。影像、跨组来源和手工接缝的顺序必须与表单一致。
  function same(a,b){
    if(a===b)return true;
    if(!a||!b||typeof a!=="object"||typeof b!=="object"||Array.isArray(a)!==Array.isArray(b))return false;
    return Object.keys(a).length===Object.keys(b).length&&Object.keys(a).every(k=>Object.hasOwn(b,k)&&same(a[k],b[k]));
  }
  function sameExtent(a={},b={},join=false){
    const blocks=s=>s.grids?.output?.partition_scope;
    if(a.output_scope!==b.output_scope||!same(a.region,b.region))return false;
    if(a.output_scope==="images"){
      return !!a.region&&Object.hasOwn(a,"task_region")&&Object.hasOwn(b,"task_region")&&
        same(a.task_region,b.task_region)&&!blocks(a)&&!blocks(b);
    }
    // Older plans omitted both fields and used the saved task area.
    return [a,b].every(s=>!Object.hasOwn(s,"output_scope")&&!Object.hasOwn(s,"task_region")&&
      s.options?.output_scope!=="images")&&(join||same(blocks(a),blocks(b)));
  }
  function matches(s,plan,options){
    const snap=plan?.snapshot,g=snap?.grids?.output;
    const positive=n=>Number.isSafeInteger(n)&&n>0;
    if(!snap||typeof plan.hash!=="string"||!/^[a-f0-9]{64}$/.test(plan.hash)||
       snap.task_id!==s.run.task_id||snap.revision!==s.revision||!same(options,snap.options)||!sameExtent(s.run.snapshot,snap)||
       !Array.isArray(plan.blockers)||plan.runnable!==(plan.blockers.length===0)||
       !Array.isArray(snap.warnings)||!Array.isArray(snap.steps)||!snap.steps.length||
       snap.steps.some(step=>!step?.id||!step.kind)||
       !positive(g?.width)||!positive(g.height)||!positive(snap.budget?.estimated_bytes))return false;
    const ortho=options.mode==="final_ortho",ids=ortho?options.image_ids:options.ortho_ids;
    const members=ortho?snap.images:snap.scenes;
    if(!Array.isArray(members)||!same(ids,members.map(item=>ortho?item?.id:item?.step))||
       snap.steps.filter(step=>step.kind===(ortho?"ortho":"dom_fusion")).length!==(ortho?ids.length:1))return false;
    if(!!options.refresh!==!!snap.refresh||options.refresh&&
       (snap.refresh.source?.id!==options.refresh.id||snap.refresh.source.hash!==options.refresh.hash))return false;
    // 跨组更新可以从任一组发起，当前运行未必是主组。
    const extra=options.ortho_runs||[],added=snap.additional_parents||[];
    if(snap.upstream?.id!==options.parent_id||!Array.isArray(added)||added.length!==extra.length||
       extra.some((r,i)=>r.id!==added[i]?.id||r.hash!==added[i].hash))return false;
    const parents=[snap.upstream,...added];
    if(parents.some(p=>!p.hash||p.revision==null||!Array.isArray(p.files)||!p.files.length||
      p.files.some(f=>!f?.id||!f.sha256)))return false;
    const link=parents.find(p=>p.id===s.run.id);
    if(!link||link.hash!==s.run.hash||link.revision!==s.run.revision)return false;
    // 上游重试可能沿用方案编号，仍需检查实际参与的文件摘要。
    const files=new Map(s.run.completed.flatMap(step=>(step.files||[]).map(f=>[step.id+"/"+f.role,f.sha256])));
    return link.files.every(f=>files.get(f.id)===f.sha256)&&(!s.verifySources||s.verifySources(snap));
  }
  function confirmOptions(s,options){
    if(!valid(s))throw Error(changed);
    if(!same(s.read(),options))throw Error("设置变化，请重新检查。");
  }
  el("close").onclick=clear;
  dlg.oncancel=ev=>{if(session?.busy)ev.preventDefault();};
  dlg.onclose=()=>{if(!dlg.open)clear();};
  fields.addEventListener("input",reset);
  fields.addEventListener("change",reset);
  form.onsubmit=async ev=>{
    ev.preventDefault();
    const s=session;
    if(!s||!owns(s)||s.busy||s.check||el("check").disabled)return;
    reset();if(el("check").disabled)return;
    const ticket=s.ticket;
    try{
      el("check").disabled=true;
      const options=JSON.parse(JSON.stringify(s.read()));
      message("核对上游版本、输入与目标网格…");
      const plan=await api(s.url+"/plan","POST",options);
      if(!owns(s)||s.ticket!==ticket)return;
      confirmOptions(s,options);
      if(!matches(s,plan,options))throw Error("检查回执不完整，或与当前任务、来源和参数不符。请刷新后重新检查。");
      const snap=plan.snapshot,checks=el("checks");
      if(snap.refresh&&window.resultRefresh)window.resultRefresh.impact(snap,checks);
      else checks.append(...snap.warnings.map(t=>node("p",t)));
      if(!plan.runnable)throw Error(plan.blockers.join("。"));
      const g=snap.grids.output;
      message(`${s.ids().length} 景 · ${g.width} × ${g.height} · 预留 ${num(snap.budget.estimated_bytes/1024**3)} GiB`);
      checks.scrollIntoView({block:"nearest"});
      s.check={options,hash:plan.hash};
    }catch(err){if(owns(s)&&s.ticket===ticket)message(err.message,true);}
    finally{if(owns(s)&&s.ticket===ticket)actions(s);}
  };
  el("queue").onclick=async()=>{
    const s=session,check=s?.check;
    if(!check||!owns(s)||s.busy)return;
    try{
      confirmOptions(s,check.options);
      await window.computeUI.add("production",check,()=>{
        if(!owns(s)||s.check!==check||s.busy)return;
        if(valid(s))clear();else reset();
      });
    }catch(e){
      if(owns(s)&&s.check===check){reset();message(e.message,true);}
    }
  };
  el("start").onclick=async()=>{
    const s=session,check=s?.check;
    if(!check||!owns(s)||s.busy)return;
    try{
      confirmOptions(s,check.options);
      s.busy=true;actions(s);
      message("正在启动后台处理…");
      const start=await api(s.url,"POST",check);
      if(!owns(s))return;
      if(!valid(s)||typeof start?.id!=="string"||!/^[a-f0-9]{32}$/.test(start.id)||
         start.id===check.options.parent_id||start.id===check.options.refresh?.id||
         check.options.ortho_runs?.some(r=>r.id===start.id)||start.task_id!==s.run.task_id||
         start.revision!==s.revision||start.hash!==check.hash||start.status!=="queued")
        throw Error("启动回执与当前方案不符，请先在原任务的运行记录中核对，避免重复提交。");
      clear();await window.productionUI.showRun(start.id);
    }catch(err){
      if(!owns(s))return;
      s.busy=false;reset();message(err.message,true);
    }
  };

  function ortho(body,run,step,busy){
    const b=button("用此地形重新正射",()=>open(run,"用融合地形重新正射","开始重新正射",(run,root)=>{
      const snapshot=run.snapshot,r=step.result,dem=snapshot.grids.output;
      const components=snapshot.camera_solution.components;
      const choices=new Map();
      let selection,shown;
      const ids=()=>selection();
      const holder=node("div");
      const present=part=>{
        if(selection)choices.set(shown,new Set(selection()));
        shown=part;
        holder.replaceChildren();
        selection=list(holder,snapshot.images.filter((_,i)=>!part||part.indices.includes(i)).map(i=>({id:i.id,name:i.product_id,
          note:(i.sensor==="nac"?"NAC":"ShadowCam")+" · "+(i.unit==="iof"?"I/F":"辐亮度")})),choices.get(part));
      };
      if(components){
        const picker=field(root,"component","按相机版本分组正射",components.map((c,i)=>
          [i,c.binding.id.slice(0,10)+" · "+c.indices.length+" 景"]),"0");
        picker.onchange=()=>{present(components[+picker.value]);reset();};
      }
      present(components?.[0]);
      const label=components?"沿用各自的改正相机，逐组生成正射":"相机解 "+snapshot.camera_solution.binding.id.slice(0,10);
      const area=snapshot.output_scope==="images"?"沿用影像出图范围":dem.partition_scope?"沿用所选分区":"沿用原研究区";
      root.append(holder,node("p",label+" · 地形格距 "+num(dem.resolution_m)+" m · "+area,"prod-note"));
      const line=node("div",undefined,"prod-fields");
      const surface=field(line,"surface","地形来源",[
        ["product",`最终 DEM · ${num(r.raster.coverage_percent)}%`],
        ["stereo",`纯立体 DEM · ${num(r.fusion.stereo.coverage_percent)}%`]
      ],"product");
      const res=field(line,"resolution","正射影像 m/像元",null,snapshot.targets?.settings?.dom_m||dem.resolution_m,0.1,1000);
      const linked=dem.tiling?.edge;
      const tile=field(line,"tile","分块边长",[...(linked?[["parent","沿用地形块宽（自动换算）"]]:[]),
        [0,"整幅"],...[128,256,512,1024,2048,4096,8192].map(v=>[v,v+" 像元"])],linked?"parent":2048);
      const trace=field(line,"trace","相机通视检查 m",null,Math.min(120,dem.resolution_m*12),0,Math.min(20000,dem.resolution_m*512));
      const sun=field(line,"sun","太阳方向检查 m",null,0,0,Math.min(20000,dem.resolution_m*512));
      root.append(line,node("p",`最终地形中局部插值 ${num(r.fusion.fill.interpolation)} 格，LOLA 补缺 ${num(r.fusion.fill.lola)} 格。纯立体地形只取有效立体值。`,"prod-note"),
        node("p","相机通视检查判断能否看见地面。太阳方向检查按各景拍摄时刻估计局部投影阴影，填 0 可单独关闭。两项都保留定量原值。","prod-note"));
      const reviewed=r.fusion.reviewed;
      if(reviewed?.nac||reviewed?.shadowcam)root.append(node("p","最终地形另含人工采纳冲突格 "+
        num(reviewed.nac+reviewed.shadowcam)+" 个。选择纯立体 DEM 可排除这些位置。","prod-gap"));
      return {ids,read:()=>({mode:"final_ortho",parent_id:run.id,image_ids:ids(),resolution_m:res.valueAsNumber,
        trace_m:trace.valueAsNumber,sun_m:sun.valueAsNumber,surface:surface.value,
        ...(tile.value==="parent"?{follow_tiles:true}:+tile.value?{tile_size:+tile.value}:{})})};
    }),"dt-ortho");
    b.disabled=busy||!step.result.raster.valid_pixels;
    b.className="primary dt-action";
    body.append(b);
  }
  function support(body,r,run,step,invalid){
    const h=r.terrain_support,m=h.missing;
    const terrain=h.terrain_source==="reference"?"任务参考 DEM":r.surface==="stereo_dem"?"上游纯立体 DEM":"上游最终 DEM";
    body.append(node("p",terrain+" · "+(r.camera_binding?"相机解 "+r.camera_binding.id.slice(0,10):"本次初始化或影像附带的相机")));
    body.append(node("p",`无高程 ${num(m.centre)} · 地形格网外 ${num(m.outside)} · ${h.kernel?"插值邻域不全 "+num(m.neighbour):"邻域范围待核验"} · 其余缺测 ${num(m.other)}`));
    const fill=h.fill_history==="unknown"?"参考 DEM 的补缺历史未核验":(h.kernel?"受补缺影响 ":"中心为补缺 ")+num(h.affected)+" 格";
    body.append(node("p",(h.kernel?"测得地形邻域 "+h.kernel+" × "+h.kernel:"未能确认地形插值范围")+" · "+fill));
    if(h.counts.reviewed_height)body.append(node("p","涉及人工采纳地形 "+num(h.counts.reviewed_height)+" 格，保留地形风险提示。","prod-gap"));
    if(h.counts.contradictory)body.append(node("p","实际正射有值但地形邻域不足的格子有 "+num(h.counts.contradictory)+" 个，请核对插值方式。","prod-gap"));
    if(h.solar){
      const s=h.solar,c=s.counts;
      body.append(node("p",`太阳方向 · ${num(s.distance_m)} m 内 · 地形格距 ${num(s.terrain_m)} m · ${num(s.positions)} 个行时位置`));
      body.append(node("p",`局部无遮挡 ${num(c.exposed)} · 阴影候选 ${num(c.shadow)} · 明暗交界 ${num(c.limb)} · 光照未知 ${num(c.unknown)} 格`));
      if(run&&step&&!invalid){
        const row=node("div",undefined,"button-row");
        const openLayer=(role,title)=>{
          const action=button(title,()=>window.resultView.show(run,step.id+"/"+role));
          action.dataset.evidence=step.id+"/"+role;
          row.append(action);
        };
        openLayer("illumination","查看局部光照");
        openLayer("sun_margin","查看地形夹角");
        if(h.trace)openLayer("visibility","查看相机通视");
        body.append(row);
      }
      if(s.warning)body.append(node("p",s.warning,"prod-gap"));
      body.append(node("p","夹角为正表示太阳中心高于所查地形。遇到遮挡时记录首个挡住太阳上沿的位置。远处地形未核验，不能判定永久阴影。","prod-note"));
    }
    if(h.trace){
      if(!h.solar&&run&&step&&!invalid){
        const open=button("查看相机通视",()=>window.resultView.show(run,step.id+"/visibility"));
        open.dataset.evidence=step.id+"/visibility";body.append(open);
      }
      const seen=h.trace.blocked!=null;
      body.append(node("p",`检查 ${h.trace.distance_m} m 内地形 · ${seen?"正射有值区":"全区"}遮挡风险 ${num(h.trace.blocked??h.counts.local_blocked)} 格 · 通视未知 ${num(h.trace.unknown??h.counts.sight_unknown)} 格`));
      body.append(node("p",`正射有值且局部通视 ${num(h.clear)} 格 · 已核查相机位置 ${num(h.trace.usable)}/${num(h.trace.total)} 处`));
    }
  }
  window.derivedTools={open,button,field,list,ortho,support,reset,close:clear,sameExtent};
})();
