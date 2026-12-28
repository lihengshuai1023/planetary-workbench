"use strict";
(() => {
  const el=k=>$("cc-"+k),dialog=el("dialog"),form=el("form");
  const labels={terrain_fusion:"DEM 质检与融合",final_ortho:"最终地形正射",dom_fusion:"DOM 择优融合"};
  const help={
    terrain_fusion:"使用本次实际完成的同源像对和已核验相机。保留共景关系，跳过未触发的备用对。此处不新增补缺。",
    final_ortho:"沿用同版相机逐景正射。低于纯立体覆盖门槛，或未通过冻结的 DEM 生产目标时，暂停接续。补缺不计入。",
    dom_fusion:"逐景正射都包含有效值后才合成。定量原值按实际单位分开，显示用回退像元单独标记。"
  };
  const params={
    min_angle:["最低交会角 °",0,90],min_points:["每格最低落点数",0,100000,1],
    maximum_ray_error:["最大射线交会误差 m",.001,10000,"any",true],maximum_lr:["最大左右互检差 px",.01,1000,"any",true],
    maximum_sigma:["最大模型高程标准差 m",.001,10000,"any",true],conflict_m:["冲突高差 m",.001,10000],
    pixel_sigma:["像点标准差 px",.001,25],position_sigma:["相机位置标准差 m",0,1000],
    align:["垂直偏差处理",{report:"仅检查",vertical:"留出检验改善后改正"}],
    max_bias_m:["最大高程改正 m",.001,2000],edge_pixels:["边缘渐减宽度 px",1,64,1],
    surface:["投影地形",{stereo:"纯立体 DEM",product:"最终 DEM（含获准补缺）"}],
    resolution_m:["正射尺度 m/像元",.1,1000],tile_size:["分块边长 px",[128,256,512,1024,2048,4096,8192]],
    trace_m:["相机通视距离 m（0 关闭）",0,20000],sun_m:["太阳方向检查距离 m（0 关闭）",0,20000],coverage:["最低纯立体覆盖率 %",0,100],
    blend:["显示方式",{multiscale:"多尺度融合",adaptive:"局部匀光与接缝精修",best:"逐格择优"}],balance:["分组匀光"],fallback:["允许低质量回退显示"],
    max_shift_px:["重影警戒位移 px",.05,4],favour_texture:["纹理权重",0,3],feather_px:["过渡半径 px",2,32,1],
    source_review:["生成主景质量复核图和异源备选"],
    sun_guided:["按拍摄时局部光照择优（正射需检查太阳方向）"],
    guard_edges:["精修时避让亮度突变（试验）"],seam_pairs:["沿接缝复核相邻两景（试验）"],transition:["跨传感器亮度过渡（试验）"],tone_method:["过渡方法",{classic:"邻域亮度均衡",halo_guard:"亮度均衡后抑制明暗带",seam_tone:"接缝引导 · 保护明暗边界",protect_peaks:"接缝引导 · 加强原有峰谷保护"}],seam_cost:["接缝平滑权重",0,1]
  };
  let currentJob=null,serial=0,checked=null,order=[],request=null,refresh=null,followTiles=false;
  const summary=job=>job.chain?" → "+job.chain.stages.map(s=>(job.chain.pause_before?.includes(s.mode)?"[先复核] ":"")+labels[s.mode]).join(" → "):"";
  function input(root,k,v){
    const [name,kind,max,step,optional]=params[k];
    const label=node("label",name);
    const control=node(typeof kind==="object"?"select":"input");control.id="cc-"+k;
    if(Array.isArray(kind)){
      if(k==="tile_size"&&followTiles)control.add(new Option("沿用地形块宽（自动换算）","parent"));
      for(const n of kind)control.add(new Option(String(n),String(n)));
      control.value=String(v);
    }else if(typeof kind==="object"){
      for(const [key,text] of Object.entries(kind))control.add(new Option(text,key));
      control.value=v;
    }else if(typeof kind==="number"){
      Object.assign(control,{type:"number",min:kind,max,step:step||"any",value:v??"",required:!optional,placeholder:optional?"不限":"必填"});
    }else{
      control.type="checkbox";control.checked=v;label.className="check";
    }
    if(control.type==="checkbox")label.prepend(control);else label.append(control);
    root.append(label);
  }
  function read(k){
    const v=el(k);
    if(k==="seam_tone")return read("transition")&&["seam_tone","protect_peaks"].includes(el("tone_method").value);
    if(["halo_guard","protect_peaks"].includes(k))return read("transition")&&el("tone_method").value===k;
    if(v.type==="checkbox")return v.checked&&(!["seam_pairs","transition","guard_edges"].includes(k)||el("blend").value==="adaptive");
    if(k==="tile_size"&&v.value==="parent")return "parent";
    if(v.type==="number"||k==="tile_size")return v.value===""?null:+v.value;
    return v.value;
  }
  function body(){
    const seq=order.slice(0,+el("end").value);
    const coverage=seq.some(s=>s.mode==="final_ortho")?read("coverage"):0;
    if(!Number.isFinite(coverage)||coverage<0||coverage>100)throw Error("请填写 0–100 的最低纯立体覆盖率。");
    return {id:currentJob.id,recipe:{coverage,
      pause_before:seq.filter(s=>el("review-"+s.mode).checked).map(s=>s.mode),
      stages:seq.map(s=>({mode:s.mode,settings:Object.fromEntries(Object.keys(s.settings).map(k=>[k,read(k)]))}))}};
  }
  function note(msg,bad=false){
    el("hint").textContent=msg;el("hint").classList.toggle("error",bad);
  }
  function change(){
    for(const k of ["transition","seam_pairs","guard_edges"])if(el(k))el(k).parentElement.hidden=el("blend").value!=="adaptive";
    if(el("tone_method"))el("tone_method").parentElement.hidden=!read("transition");
    serial++;checked=null;el("save").disabled=true;
    el("track").replaceChildren(node("li",currentJob.info.title));
    for(const [i,stage] of order.entries()){
      const box=$("cc-section-"+i);
      box.disabled=box.hidden=i>=+el("end").value;
      if(!box.hidden)el("track").append(node("li",(el("review-"+stage.mode).checked?"先复核 · ":"")+labels[stage.mode]));
    }
    note("每一步按实际成果核验版本，发生异常时停止接续。保存后仍等你确认启动，不自动使用最终检核点。");
  }
  function lock(value){
    for(const name of ["check","clear","end","load","versions"])el(name).disabled=value;
    el("stages").inert=value;
    el("save").disabled=value||!checked;
  }
  let waiting;
  function allowClose(){
    clearTimeout(waiting);
    dialog.setAttribute("aria-busy","false");
    el("close").disabled=false;el("close").textContent="关闭";
  }
  function close(){
    allowClose();
    ++serial;currentJob=null;
    if(dialog.open)dialog.close();
  }
  function render(saved){
    for(const id of ["end","stages"])el(id).replaceChildren();
    for(const [i,stage] of order.entries()){
      const mode=stage.mode,config={...stage.settings,...saved?.stages.find(s=>s.mode===mode)?.settings};
      if(mode==="final_ortho"&&followTiles&&!saved?.stages.some(s=>s.mode===mode))config.tile_size="parent";
      el("end").add(new Option(labels[mode],String(i+1)));
      const block=node("fieldset");block.id="cc-section-"+i;
      block.append(node("legend",`${i+1} · ${labels[mode]}`),node("p",help[mode]));
      if(mode==="final_ortho"&&currentJob.targets){
        const t=currentJob.targets.settings;
        block.append(node("p",`生产目标 v${currentJob.targets.version} · DEM 格距 ≤ ${t.dem_m} m · 每格 ≥ ${t.repeat} 对${t.repeat_basis==="disjoint"?"互不共景":""} · 达到次数的面积 ≥ ${t.coverage}%`+
          (t.max_gap_m2==null?"":` · 最大连续支撑缺口 ≤ ${t.max_gap_m2} m²`)+"。下方覆盖门槛可额外收紧。精度另行检验。","muted"));
      }
      const review=node("label",undefined,"check");
      const stop=node("input");
      stop.id="cc-review-"+mode;stop.type="checkbox";stop.checked=!!saved?.pause_before?.includes(mode);
      review.append(stop," 此步开始前暂停，复核上一步成果后单独启动");
      block.append(review);
      const grid=node("div",undefined,"cc-grid");
      if(mode==="final_ortho")input(grid,"coverage",saved?.coverage??0);
      for(const [k,v] of Object.entries(config)){
        if(k==="halo_guard")input(grid,"tone_method",config.protect_peaks?"protect_peaks":config.seam_tone?"seam_tone":v?"halo_guard":"classic");
        else if(k!=="seam_tone"&&k!=="protect_peaks")input(grid,k,v);
      }
      if(mode==="final_ortho"&&order[0].mode==="terrain_fusion"){
        const select=grid.querySelector("#cc-surface");select.value="stereo";select.disabled=true;
      }
      block.append(grid);el("stages").append(block);
    }
    el("end").value=String(saved?.stages.length||order.length);
    change();lock(false);
  }
  function templates(data){
    const previous=data.previous,select=el("versions"),load=el("load");
    el("presets").hidden=!previous;
    select.onchange=null;
    el("check").textContent="检查接续";el("save").textContent="保存接续设置";
    if(!previous)return;
    const items=previous.items;
    const help=previous.note||(!items.length?"原批次没有可以完整复用的接续设置。":
      "只载入所选版本的参数。请复核筛选阈值和本次覆盖要求。原成果、补缺、局部修改和检验数据不带入。"+
      (previous.omitted?"已略过 "+previous.omitted+" 份无法完整套用的记录。":""));
    select.replaceChildren(new Option(data.current?"当前保存的设置":"本次默认设置",""));
    for(const [i,item] of items.entries()){
      const desc=item.stages.map(stage=>{
        const o=stage.settings;
        if(stage.mode==="final_ortho")return o.resolution_m+" m 正射";
        if(stage.mode==="dom_fusion")return params.blend[1][o.blend]||"DOM";
        return o.align==="vertical"?"垂直改正":"偏差检查";
      });
      select.add(new Option(item.id.slice(0,8)+" · "+desc.join(" → ")+" · "+new Date(item.created).toLocaleString("zh-CN",{hour12:false}),String(i)));
    }
    load.hidden=select.hidden=!items.length;
    let loaded="";
    select.onchange=()=>{
      const pending=select.value!==loaded;
      el("source").textContent=pending?"所选版本待载入。点击「载入参数」才会替换表单，检查和保存仍使用下方参数。":help;
      el("check").textContent=pending?"检查表单参数":"检查接续";
      el("save").textContent=pending?"保存表单参数":"保存接续设置";
    };
    select.onchange();
    load.onclick=()=>{
      const item=items[Number(select.value)];
      loaded=select.value;select.onchange();
      if(!select.value)return render(data.current);
      // 覆盖门槛属于本次任务。跨路线载入时保留空白，不能当作用户已填 0。
      const coverage=el("coverage")?.value;
      const pause_before=order.filter(s=>el("review-"+s.mode).checked).map(s=>s.mode);
      const skipped=pause_before.filter(k=>!item.stages.some(s=>s.mode===k));
      render({stages:item.stages,coverage,pause_before});
      const incomplete=item.stages.some(s=>s.mode==="final_ortho")&&coverage==="";
      note("已载入 "+item.id.slice(0,8)+" 的 "+item.stages.length+" 步参数。"+
        (incomplete?"请填写最低纯立体覆盖率（0–100%），填 0 表示不设下限。":"请核对数值并检查接续，确认后再保存。")+
        (skipped.length?"以下复核步骤在本次范围外 · "+skipped.map(k=>labels[k]).join("、"):""));
    };
  }
  async function open(job,send,update){
    el("presets").hidden=true;el("load").onclick=null;
    currentJob=job;request=send;refresh=update;order=[];checked=null;
    const ticket=++serial;
    el("subtitle").textContent=job.info.title+" · "+job.info.summary;
    for(const name of ["track","end","stages"])el(name).replaceChildren();
    note("正在核对原方案…");lock(true);el("clear").hidden=true;
    dialog.showModal();dialog.scrollTop=0;
    try{
      const data=await request("chain_defaults",{id:job.id});
      if(ticket!==serial)return;
      currentJob={...job,prior:data.prior,targets:data.targets};
      order=data.defaults.stages;
      followTiles=!!data.follow_tiles;
      templates(data);
      el("clear").hidden=!data.current;
      render(data.current);
    }catch(e){if(ticket===serial)note(e.message,true);}
  }
  async function call(op){
    if(!currentJob||el("check").disabled)return;
    const ticket=++serial,job=currentJob;
    lock(true);
    try{
      const data=op==="clear"?{id:job.id}:body();
      if(job.prior)data.prior=job.prior;
      if(op==="save"){
        if(!checked||checked.body!==JSON.stringify(data))throw Error("参数已变化，请重新检查。");
        data.hash=checked.hash;
      }
      if(op!=="check"){
        dialog.setAttribute("aria-busy","true");
        el("close").disabled=true;
        note(op==="clear"?"正在取消接续…":"正在保存接续设置…");
        waiting=setTimeout(()=>{
          if(ticket!==serial)return;
          el("close").disabled=false;el("close").textContent="停止等待";
          note("尚未收到回执，关闭不会撤销提交。请稍后刷新队列核对。");
        },15000);
      }
      const result=await request("chain_"+op,data);
      if(ticket!==serial)return;
      if(op==="check"){
        checked={body:JSON.stringify(data),hash:result.hash};
        const r=result.recipe;
        const edge=r.stages.find(s=>s.mode==="final_ortho")?.settings.tile_size;
        const detail=edge?" · 本次固定分块边长 "+edge+" 像元":"";
        note(`接续 ${r.stages.length} 步 · 输出网格 ${r.output_shape.join(" × ")}${detail} · 后续预计约 ${(r.estimated_mib/1024).toFixed(2)} GiB。各步启动前按实际输入重估。`+
          (r.pause_before?.length?"下列步骤启动前需复核上游成果 · "+r.pause_before.map(k=>labels[k]).join("、"):""));
      }else{
        close();status(op==="clear"?"已移除后续步骤":"接续设置已保存，等待确认启动");
        await refresh();
      }
    }catch(e){if(ticket===serial){checked=null;note(e.message,true);}}
    finally{if(ticket===serial){allowClose();lock(false);}}
  }
  el("clear").onclick=()=>call("clear");
  el("save").onclick=()=>call("save");
  el("close").onclick=close;
  dialog.oncancel=e=>{e.preventDefault();if(!el("close").disabled)close();};
  form.onsubmit=e=>{e.preventDefault();call("check");};
  form.oninput=form.onchange=change;
  window.computeChain={open,close,summary};
})();
