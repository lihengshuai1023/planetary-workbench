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
  function list(root,items){
    const row=node("div",undefined,"prod-line"),heading=node("strong");
    const buttons=node("div",undefined,"button-row");
    const group=node("div",undefined,"dt-list");
    for(const item of items){
      const label=node("label",undefined,"check"),input=node("input");
      Object.assign(input,{type:"checkbox",value:item.id,checked:!item.disabled,disabled:!!item.disabled});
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
  function alive(s){
    return session===s&&current?.id===s.run.task_id&&dlg.open;
  }
  function reset(){
    const s=session;
    if(!s||s.busy)return;
    s.check=null;s.ticket++;
    el("queue").disabled=el("start").disabled=true;
    el("checks").replaceChildren();
    el("check").disabled=!s.ids().length;
    message(el("check").disabled?"请先选择影像。":"检查后再手动开始，原成果保留。");
    s.changed?.();
  }
  function open(run,title,action,build){
    clear();
    fields.replaceChildren();fields.disabled=el("close").disabled=false;
    el("title").textContent=title;el("start").textContent=action;
    session=Object.assign({run,url:`tasks/${run.task_id}/production`,ticket:0},build(run,fields));
    reset();dlg.showModal();dlg.scrollTop=0;
    session.opened?.();
  }
  el("close").onclick=clear;
  dlg.oncancel=ev=>{if(session?.busy)ev.preventDefault();};
  dlg.onclose=()=>{if(!dlg.open)clear();};
  fields.addEventListener("input",reset);
  fields.addEventListener("change",reset);
  form.onsubmit=async ev=>{
    ev.preventDefault();
    const s=session;
    if(!s||s.busy||el("check").disabled)return;
    reset();const ticket=s.ticket;
    try{
      el("check").disabled=true;
      const options=s.read();
      message("核对上游版本、输入与目标网格…");
      const plan=await api(s.url+"/plan","POST",options);
      if(!alive(s)||s.ticket!==ticket)return;
      const snap=plan.snapshot;
      el("checks").append(...snap.warnings.map(t=>node("p",t)));
      window.resultRefresh?.impact(snap,el("checks"));
      if(!plan.runnable)throw Error(plan.blockers.join("。"));
      s.check={options,hash:plan.hash};
      el("queue").disabled=el("start").disabled=false;
      const g=snap.grids.output;
      message(`${s.ids().length} 景 · ${g.width} × ${g.height} · 预留 ${num(snap.budget.estimated_bytes/1024**3)} GiB`);
      el("checks").scrollIntoView({block:"nearest"});
    }catch(err){if(alive(s)&&s.ticket===ticket)message(err.message,true);}
    finally{if(alive(s)&&s.ticket===ticket)el("check").disabled=false;}
  };
  el("queue").onclick=()=>{
    const s=session;
    if(!s?.check||s.busy)return;
    try{
      if(JSON.stringify(s.read())!==JSON.stringify(s.check.options)){reset();return;}
      window.computeUI.add("production",s.check,clear);
    }catch(e){message(e.message,true);}
  };
  el("start").onclick=async()=>{
    const s=session;
    if(!s?.check||s.busy)return;
    try{
      if(JSON.stringify(s.read())!==JSON.stringify(s.check.options))throw Error("设置变化，请重新检查。");
      s.busy=true;el("close").disabled=fields.disabled=el("queue").disabled=el("start").disabled=el("check").disabled=true;
      message("正在启动后台处理…");
      const start=await api(s.url,"POST",s.check);
      if(!alive(s))return;
      clear();await window.productionUI.showRun(start.id);
    }catch(err){
      if(!alive(s))return;
      s.busy=fields.disabled=el("close").disabled=false;reset();message(err.message,true);
    }
  };


  function ortho(body,run,step,busy){
    const b=button("用此地形重新正射",()=>open(run,"用融合地形重新正射","开始重新正射",(run,root)=>{
      const snapshot=run.snapshot,r=step.result,dem=snapshot.grids.output;
      const ids=list(root,snapshot.images.map(i=>({id:i.id,name:i.product_id,
        note:(i.sensor==="nac"?"NAC":"ShadowCam")+" · "+(i.unit==="iof"?"I/F":"辐亮度")})));
      root.append(node("p",`相机解 ${snapshot.camera_solution.binding.id.slice(0,10)} · 地形格距 ${num(dem.resolution_m)} m · 同一研究区`,"prod-note"));
      const line=node("div",undefined,"prod-fields");
      const surface=field(line,"surface","地形来源",[
        ["product",`最终 DEM · ${num(r.raster.coverage_percent)}%`],
        ["stereo",`纯立体 DEM · ${num(r.fusion.stereo.coverage_percent)}%`]
      ],"product");
      const res=field(line,"resolution","正射影像 m/像元",null,snapshot.targets?.settings?.dom_m||dem.resolution_m,0.1,1000);
      const tile=field(line,"tile","分块边长",[[0,"整幅"],...[128,256,512,1024,2048,4096,8192].map(v=>[v,v+" 像元"])],2048);
      const trace=field(line,"trace","相机通视检查 m",null,Math.min(120,dem.resolution_m*12),0,Math.min(20000,dem.resolution_m*512));
      const sun=field(line,"sun","太阳方向检查 m",null,0,0,Math.min(20000,dem.resolution_m*512));
      root.append(line,node("p",`最终地形中局部插值 ${num(r.fusion.fill.interpolation)} 格，LOLA 补缺 ${num(r.fusion.fill.lola)} 格。纯立体地形只取有效立体值。`,"prod-note"),
        node("p","相机通视检查判断能否看见地面。太阳方向检查按各景拍摄时刻估计局部投影阴影，填 0 可单独关闭。两项都保留定量原值。","prod-note"));
      return {ids,read:()=>({mode:"final_ortho",parent_id:run.id,image_ids:ids(),resolution_m:res.valueAsNumber,
        trace_m:trace.valueAsNumber,sun_m:sun.valueAsNumber,surface:surface.value,...(+tile.value?{tile_size:+tile.value}:{})})};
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
  window.derivedTools={open,button,field,list,ortho,support,reset,close:clear};
})();
