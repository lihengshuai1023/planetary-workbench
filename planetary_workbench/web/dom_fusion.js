"use strict";
(() => {
  const {button,field,list,open,reset}=window.derivedTools;
  const fmt=(v,n=2)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumFractionDigits:n}):"—";
  const series=k=>({"nac-iof":"NAC · I/F","nac-radiance":"NAC · 辐亮度","shadowcam-radiance":"ShadowCam · 辐亮度"}[k]||k);

  function drawRules(root,run,items,ids,initial=[]){
    const box=node("details",undefined,"df-manual"),heading=node("summary"),line=node("div",undefined,"prod-fields");
    const scene=field(line,"view","原始正射",items.map(a=>[a.id,a.run?a.name+" · "+a.run.slice(0,8):a.name]),ids()[0]);
    const mode=field(line,"rule","选区内的处理方式",[["lock","只用此景"],["exclude","排除此景"]],"lock");
    const note=node("p",undefined,"prod-note"),canvas=node("canvas");
    canvas.id="df-canvas";canvas.hidden=true;
    const ctx=canvas.getContext("2d");
    const g=run.snapshot.grids.output,scale=Math.min(2,1280/Math.max(g.width,g.height));
    canvas.width=Math.max(1,Math.round(g.width*scale));canvas.height=Math.max(1,Math.round(g.height*scale));
    canvas.setAttribute("aria-label","原始正射及接缝规则图，点击增加顶点");
    const rules=initial.map(o=>({...o})),vertices=[];
    let img=null,serial=0,link=null,request=null;
    const toolbar=node("div",undefined,"button-row"),applied=node("ol");
    const apply=button("应用选区",()=>{
      if(vertices.length<3||rules.length>=100)return;
      rules.push({step:scene.value,action:mode.value,vertices:vertices.splice(0)});
      update();
    },"df-add");
    const undo=button("撤销顶点",()=>{vertices.pop();update();},"df-undo");
    const clear=button("取消绘制",()=>{vertices.length=0;update();},"df-clear");
    const remove=button("清除规则",()=>{rules.length=0;update();},"df-remove");
    toolbar.append(apply,undo,clear,remove);
    box.append(heading,line,node("p","在快览上点选至少 3 个顶点，再应用选区。蓝框内只用指定景，缺测处留空。橙框排除此景。按列表顺序处理，后加的锁定可覆盖前一条。","prod-note"),
               note,canvas,toolbar,applied);
    root.append(box);
    function outline(points,action,done,number){
      if(!points.length)return;
      ctx.beginPath();
      for(const [x,y] of points)ctx.lineTo(x*canvas.width,y*canvas.height);
      if(points.length>2)ctx.closePath();
      const color=action==="lock"?"#55c9ff":"#ff9f36";
      const size=Math.max(canvas.width,canvas.height)/400;
      ctx.fillStyle=color+"33";ctx.fill();ctx.strokeStyle=color;ctx.lineWidth=1.5*size;
      ctx.setLineDash(done?[]:[2*size,2*size]);ctx.stroke();ctx.fillStyle=color;
      if(!done)for(const [x,y] of points)ctx.fillRect(x*canvas.width-2*size,y*canvas.height-2*size,4*size,4*size);
      else{
        ctx.font=`bold ${size*11}px sans-serif`;
        ctx.fillText(String(number),points[0][0]*canvas.width,points[0][1]*canvas.height);
      }
    }
    function draw(){
      if(!img)return;
      ctx.drawImage(img,0,0,canvas.width,canvas.height);
      rules.forEach((rule,i)=>outline(rule.vertices,rule.action,true,i+1));
      outline(vertices,mode.value,false);
    }
    function update(){
      heading.textContent=`手动调整接缝 · ${rules.length} 条${vertices.length?" · 有未应用选区":""}`;
      undo.disabled=clear.disabled=!vertices.length;remove.disabled=!rules.length;
      apply.disabled=vertices.length<3||!ids().includes(scene.value)||rules.length>=100;
      apply.textContent=vertices.length?`应用选区（${vertices.length} 点）`:"应用选区";
      applied.replaceChildren();
      rules.forEach((rule,i)=>{
        const item=items.find(a=>a.id===rule.step);
        const li=node("li",(rule.action==="lock"?"只用 ":"排除 ")+(item?.name||rule.step)+
          (ids().includes(rule.step)?"":" · 该景未勾选"));
        li.append(button("删除",()=>{rules.splice(i,1);update();}));
        applied.append(li);
      });
      reset();
    }
    function release(){
      serial++;request?.abort();request=null;
      if(link)URL.revokeObjectURL(link);
      link=null;img=null;canvas.hidden=true;
    }
    let currentScene=null;
    async function load(){
      if(!box.open||currentScene===scene.value)return;
      release();currentScene=scene.value;
      const key=serial;
      if(!scene.value){note.textContent="请先勾选一景正射。";return;}
      request=new AbortController();
      note.textContent="正在读取原始正射快览…";
      try{
        const src=items.find(i=>i.id===scene.value);
        if(!src)throw Error("所选原图已变化");
        const res=await fetch(`/api/tasks/${run.task_id}/production/${src.run||run.id}/${src.step||src.id}/preview.png`,
          {headers:{Authorization:"Bearer "+sessionStorage.getItem("workbench-token")},signal:request.signal});
        if(!res.ok)throw Error();
        const blob=await res.blob();
        if(serial!==key)return;
        link=URL.createObjectURL(blob);
        const image=new Image();
        await new Promise((resolve,reject)=>{image.onload=resolve;image.onerror=reject;image.src=link;});
        if(serial!==key)return;
        img=image;canvas.hidden=false;draw();
        note.textContent=`${items.find(a=>a.id===scene.value)?.name} · 单景分位拉伸，按原始网格保存选区`;
      }catch(err){
        if(serial===key)note.textContent="快览不可用，请尝试其他有数据的正射。";
      }
    }
    function changed(){
      const active=ids();
      for(const option of scene.options)option.disabled=!active.includes(option.value);
      if(!active.includes(scene.value))scene.value=active[0]||"";
      if(currentScene!==null&&currentScene!==scene.value&&vertices.length){
        vertices.length=0;update();return;
      }
      draw();load();
    }
    canvas.onclick=e=>{
      if(!img||root.disabled||vertices.length>=512)return;
      const rect=canvas.getBoundingClientRect();
      const clamp=v=>Math.min(1,Math.max(0,v));
      vertices.push([clamp((e.clientX-rect.left)/rect.width),clamp((e.clientY-rect.top)/rect.height)]);
      update();
    };
    box.ontoggle=changed;
    return {changed,destroy:release,opened:update,read:()=>{
      if(vertices.length)throw Error("还有未应用的选区，请先点击「应用选区」或「取消绘制」。");
      if(rules.some(r=>!ids().includes(r.step)))throw Error("有接缝规则的影像未勾选，请重新勾选或删除对应规则。");
      return rules.slice();
    }};
  }

  function itemsFor(run){
    const indices=new Map(run.snapshot.steps.map(s=>[s.id,s.index]));
    return run.completed.filter(s=>s.kind==="ortho").map(s=>{
      const im=run.snapshot.images[indices.get(s.id)],bad=run.invalid_steps?.[s.id];
      const n=s.result.raster?.valid_pixels;
      const reason=bad?"已失效":n===0?"无有效格":!Number.isSafeInteger(n)||n<0?"有效格数待核对":"";
      return {id:s.id,name:im.product_id,sensor:im.sensor,sun:s.result.terrain_support?.solar?.positions>0,disabled:!!reason,
        note:reason||series(im.sensor+"-"+s.result.unit)+" · "+fmt(s.result.raster.coverage_percent)+"%"};
    });
  }
  function sameReports(snapshot,other){
    // A retry may replace one ortho without changing the run's plan hash.
    const refs=snapshot.options.ortho_runs||[],links=snapshot.additional_parents||[];
    if(refs.length!==links.length)return false;
    return refs.every(({id,hash},index)=>{
      const group=other.find(r=>r.id===id&&r.hash===hash),link=links[index];
      if(!group||link?.id!==id||link.hash!==hash)return false;
      const keys=snapshot.options.ortho_ids.filter(k=>k.startsWith(id+":")).map(k=>k.slice(id.length+1));
      return keys.length>0&&keys.every(key=>{
        const report=group.items.find(i=>i.step===key)?.report;
        return !!report&&link.reports?.[key]===report;
      });
    });
  }
  function restore(snapshot,parent,matches){
    const o=snapshot.options;
    if(parent.id!==snapshot.upstream.id||parent.hash!==snapshot.upstream.hash||
       !window.derivedTools.sameExtent(parent.snapshot,snapshot))
      throw Error("原正射版本已变化或出图范围不一致，请从需要的正射运行重新选择。");
    const available=new Set(itemsFor(parent).filter(i=>!i.disabled).map(i=>i.id));
    const other=(o.ortho_runs||[]).map(ref=>{
      const entry=matches.find(r=>r.id===ref.id&&r.hash===ref.hash);
      if(!entry)throw Error("追加的正射组已缺失或变化，请从最终正射重新选择。");
      for(const item of entry.items)available.add(entry.id+":"+item.step);
      return entry;
    });
    const missing=o.ortho_ids.filter(k=>!available.has(k));
    if(missing.length)throw Error("原方案有 "+missing.length+" 景正射缺失或失效。请先复核来源，原接缝规则已保留。");
    const currentFiles=new Map(parent.completed.flatMap(s=>(s.files||[]).map(f=>[s.id+"/"+f.role,f.sha256])));
    const original=snapshot.upstream.files;
    if(!original?.length||original.some(f=>!f.sha256||currentFiles.get(f.id)!==f.sha256)||
       !sameReports(snapshot,other))
      throw Error("原正射或支撑文件已变化，或缺少来源摘要。请从最终正射重新选择，原版接缝规则已保留。");
    const rules=[...(o.rules||[]),...(snapshot.rework?.edits||[])];
    return {other,initial:{...o,rules}};
  }

  function orderedItems(items,prior){
    if(!prior)return items;
    const order=new Map(prior.map((id,index)=>[id,index]));
    return items.slice().sort((a,b)=>(order.get(a.id)??prior.length)-(order.get(b.id)??prior.length));
  }
  function build(run,root,initial={},other=[]){
    const all=itemsFor(run);
    if(run.snapshot.output_scope==="images")root.append(node("p","沿用正射影像的出图范围，仅在有效区域择优融合。","prod-note"));
    const previous=initial.ortho_ids||all.filter(i=>!i.disabled).map(i=>i.id);
    if(other.length){
      root.append(node("p","已列出同一版地形、同一输出格网的最终正射。可勾选其他组，每次最多 64 景，同一条带请只选一份。","prod-note"));
      for(const r of other)for(const i of r.items)all.push({...i,run:r.id,id:r.id+":"+i.step,
        note:series(i.sensor+"-"+i.unit)+" · 追加组 "+r.id.slice(0,8)+" · 相机 "+r.camera.slice(0,8)});
    }
    const items=orderedItems(all,initial.ortho_ids);
    const ids=list(root,items);
    if(initial.ortho_ids||other.length){
      for(const input of root.querySelectorAll(".dt-list input:enabled"))input.checked=previous.includes(input.value);
      root.querySelector(".dt-list input")?.dispatchEvent(new Event("input",{bubbles:true}));
    }
    function groups(){
      const keys=ids();
      if(keys.length>64)throw Error("本次已选 "+keys.length+" 景，请缩减至 64 景以内。");
      if(!keys.some(k=>!k.includes(":")))throw Error("请至少保留当前运行的一景，或从需要的原组打开融合。");
      const links=other.filter(r=>keys.some(k=>k.startsWith(r.id+":"))).map(({id,hash})=>({id,hash}));
      if(links.length>31)throw Error("已追加 "+links.length+" 组正射，每次最多追加 31 组。");
      return links.length?{ortho_runs:links}:{};
    }
    const line=node("div",undefined,"tf-grid df-options");
    const blend=field(line,"blend","显示产品",[["multiscale","多尺度融合"],["adaptive","局部匀光与接缝精修"],["best","只选单景"]],initial.blend||"multiscale");
    const shift=field(line,"max-shift","重影警戒位移 / 像元",null,initial.max_shift_px??1,.05,4);
    const radius=field(line,"radius","过渡半径 / 像元",null,initial.feather_px??10,2,32);
    radius.step="1";
    const texture=field(line,"texture","纹理权重",null,initial.favour_texture??1,0,3);
    const seam=field(line,"seam","接缝平滑权重",null,initial.seam_cost??.25,0,1);
    root.append(line);
    function check(key,text,on){
      const label=node("label",undefined,"check"),input=node("input");
      Object.assign(input,{type:"checkbox",id:"dt-"+key,checked:on});
      label.append(input,node("span",text));root.append(label);return input;
    }
    const balance=check("balance","同传感器、同单位的影像先检查亮度差，留出区改善后再匀光",initial.balance??true);
    const fallback=check("fallback","缺少合格影像时显示仍有原值的低质量像元，单独标记",initial.fallback??false);
    root.append(node("p","显示图按局部曝光、纹理、离边距离和地形风险择优。相对配准不足时只取一景。各仪器和单位另存定量原值、来源与质量标记。","prod-note"));
    const hint=node("p",undefined,"prod-note");
    hint.id="df-adaptive-note";
    hint.textContent="逐景调节局部对比度，减弱暗区噪声的影响，再沿接缝逐像元选片。精修前后的显示图和来源图均可查看。匀光前后亮度差大时只取一景。";
    root.append(hint);
    const qualityCheck=check("source-review","生成主景质量复核图",initial.source_review??false);
    const qualityNote=node("p","标记低信号、纹理偏弱和可对照的异源影像。仅供复查，不自动换景或扣除覆盖。","prod-note");
    qualityNote.id="df-source-note";qualityCheck.setAttribute("aria-describedby",qualityNote.id);root.append(qualityNote);
    const solar=check("sun-guided","按拍摄时局部光照择优（试验）",initial.sun_guided??false);
    const solarNote=node("p",undefined,"prod-note");
    solarNote.id="df-sun-note";solar.setAttribute("aria-describedby",solarNote.id);root.append(solarNote);
    const edge=check("guard-edges","精修时避让亮度突变（试验）",initial.guard_edges??false);
    const edgeNote=node("p","比较接缝两端在各景内的亮度变化，优先绕开突变。会改变选景位置，不能替代配准检查。","prod-note");
    edgeNote.id="df-edge-note";edge.setAttribute("aria-describedby",edgeNote.id);root.append(edgeNote);
    const pairCheck=check("seam-pairs","沿接缝复核相邻两景（试验）",initial.seam_pairs??false);
    const pairHint=node("p",undefined,"prod-note");
    pairHint.id="df-pair-note";pairCheck.setAttribute("aria-describedby",pairHint.id);root.append(pairHint);
    const transition=check("transition","跨传感器亮度过渡（试验）",initial.transition??false);
    const detail=node("p",undefined,"prod-note");
    detail.id="df-transition-note";transition.setAttribute("aria-describedby",detail.id);root.append(detail);
    const halo=field(root,"tone-method","过渡方法",[["classic","邻域亮度均衡"],["halo_guard","亮度均衡后抑制明暗带"],
      ["seam_tone","接缝引导 · 保护细节和明暗边界"],["protect_peaks","接缝引导 · 加强原有峰谷保护"]],
      initial.protect_peaks?"protect_peaks":initial.seam_tone?"seam_tone":initial.halo_guard?"halo_guard":"classic");
    const explain=node("p",undefined,"prod-note");
    explain.id="df-halo-note";halo.setAttribute("aria-describedby",explain.id);root.append(explain);
    function options(){
      const selection=new Set(ids());
      const both=new Set(items.filter(a=>selection.has(a.id)).map(a=>a.sensor)).size>1;
      hint.hidden=transition.parentNode.hidden=detail.hidden=blend.value!=="adaptive";
      edge.parentElement.hidden=edgeNote.hidden=hint.hidden;
      edge.disabled=hint.hidden||selection.size<2;
      pairCheck.parentElement.hidden=pairHint.hidden=hint.hidden;
      solar.disabled=!selection.size||items.some(i=>selection.has(i.id)&&!i.sun);
      solarNote.textContent=solar.disabled?
        "勾选的影像需要光照图。请在「影像处理 → 参考 DEM 正射 → 光照与通视检查」或从融合 DEM 重新正射时填写太阳方向距离。":
        "局部无遮挡时略优先 NAC，阴影候选略优先 ShadowCam。光照未知、明暗不符或处于交界时只取一景。";
      pairCheck.disabled=hint.hidden||selection.size<2;
      pairHint.textContent=selection.size>1?
        "只在接缝附近检查实际参与的两景。通过双向定位和梯度检查后才融合低、中频，细节保留主景。会增加检查时间。":
        "至少勾选两景正射，才能复核接缝。";
      transition.disabled=hint.hidden||!both;
      halo.parentElement.hidden=halo.disabled=explain.hidden=transition.disabled||!transition.checked;
      const direct=["seam_tone","protect_peaks"].includes(halo.value),guided=solar.checked&&!solar.disabled;
      explain.hidden=halo.disabled||halo.value==="classic";
      explain.textContent=direct?
        "从过渡前图直接计算，沿同一主景传播。检查明暗带及 8 位显示效果。"+
        (halo.value==="protect_peaks"?"原有峰谷增强超过 2 级时，局部改变量限制在 1 级以内。部分接缝可能更明显。":"")+
        (guided?"只在两侧光照类别明确且相同的接缝起步。":"未使用逐景光照，需人工核查阴影边缘。"):
        guided?
        "只从跳变减小的接缝向同一景内过渡，避开明暗交界。保留初版改变量，标记仍需复核的峰谷。部分接缝可能更明显。":
        "未使用逐景光照。只在剖面出现新的亮暗反转时缩小改变量，保留初版对照。";
      detail.textContent=both?
        "只微调接缝附近的显示亮度，每格最多 ±"+(direct&&!halo.disabled?"3.2":"10")+" 级。保留过渡前图、改变量和保护原因。原值和来源不变，几何错位仍需检查。":
        "需同时勾选 NAC 和 ShadowCam 正射。单一传感器的判读图无需跨源过渡。";
    }
    for(const control of [blend,transition,solar,halo])control.addEventListener("change",options);
    options();
    const manual=drawRules(root,run,items,ids,initial.rules);
    return {...manual,ids,verifySources:snapshot=>sameReports(snapshot,other),
      changed:()=>{manual.changed();options();},read:()=>({mode:"dom_fusion",parent_id:run.id,ortho_ids:ids(),...groups(),
      ...(qualityCheck.checked?{source_review:true}:{}),
      ...(solar.checked&&!solar.disabled?{sun_guided:true}:{}),
      ...(edge.checked&&!edge.disabled?{guard_edges:true}:{}),
      ...(pairCheck.checked&&!pairCheck.disabled?{seam_pairs:true}:{}),
      ...(transition.checked&&!transition.disabled?{transition:true}:{}),
      ...(!halo.disabled&&halo.value==="halo_guard"?{halo_guard:true}:{}),
      ...(!halo.disabled&&["seam_tone","protect_peaks"].includes(halo.value)?{seam_tone:true}:{}),
      ...(!halo.disabled&&halo.value==="protect_peaks"?{protect_peaks:true}:{}),
      blend:blend.value,balance:balance.checked,fallback:fallback.checked,max_shift_px:shift.valueAsNumber,
      favour_texture:texture.valueAsNumber,feather_px:radius.valueAsNumber,seam_cost:seam.valueAsNumber,rules:manual.read()})};
  }
  function actions(run,busy){
    const root=$("tf-actions");
    const previous=run.snapshot.options.mode==="dom_fusion";
    if(!previous&&(!["ortho","dom","stereo_dom","final_ortho"].includes(run.snapshot.options.mode)||!itemsFor(run).length))return;
    const show=button(previous?"调整接缝并另存":"DOM 择优与融合",async()=>{
      if(!previous)return open(run,"DOM 择优与融合","开始融合",build);
      show.disabled=true;
      try{
        const parent=await api(`tasks/${run.task_id}/production/${run.snapshot.upstream.id}`);
        const o=run.snapshot.options;
        const matches=o.ortho_runs?await api(`tasks/${run.task_id}/production/${parent.id}/ortho-sources`):[];
        const {initial,other}=restore(run.snapshot,parent,matches);
        if(current?.id===run.task_id&&show.isConnected)open(parent,"调整接缝 · 新建版本","另存新版本",
          (r,fields)=>build(r,fields,initial,other));
      }catch(err){if(show.isConnected)root.append(node("span",err.message,"error"));}
      finally{show.disabled=false;}
    },"df-open");
    show.className="primary";
    show.disabled=busy||(!previous&&!itemsFor(run).some(a=>!a.disabled));
    root.prepend(show);
    if(run.snapshot.options.mode==="final_ortho"){
      const join=button("跨组融合正射",async()=>{
        join.disabled=true;
        try{
          const groups=await api(`tasks/${run.task_id}/production/${run.id}/ortho-sources`);
          if(!join.isConnected||current?.id!==run.task_id)return;
          if(!groups.length)throw Error("没有其他同版正射。请从同一融合 DEM 选择其他相机组，并使用相同的地形层和输出格距重新正射。");
          open(run,"跨组 DOM · 选择同一地形上的正射","开始融合",(r,fields)=>build(r,fields,{},groups));
        }catch(err){if(join.isConnected)feedback.textContent=err.message;}
        finally{join.disabled=show.disabled;}
      },"df-join");
      const feedback=node("span",undefined,"prod-note");
      feedback.setAttribute("role","status");join.disabled=show.disabled;show.after(join,feedback);
    }
    root.hidden=false;
  }
  function report(body,d,run,step,invalid){
    const c=d.counts,r=d.registration,a=d.appearance;
    const line=(text,cls)=>body.append(node("p",text,cls));
    line(`可用影像覆盖 ${fmt(d.eligible.coverage_percent)}% · 多景融合 ${fmt(c.mixed)} 格 · 低质量回退 ${fmt(c.fallback)} 格`);
    line(`相对配准实测 ${fmt(r.measured)} / ${fmt(r.attempted)} 窗 · 位移中位数 ${fmt(r.shift_px.median,3)} 像元 · P90 ${fmt(r.shift_px.p90,3)} 像元`);
    line(`位移超限 ${fmt(c.displacement)} · 配准未知 ${fmt(c.registration_unknown)} · 通视未知 ${fmt(c.visibility_unknown)} 格`,c.displacement?"prod-gap":"");
    if(r.skipped_blocks)line(`达到检查预算，${fmt(r.skipped_blocks)} 个块未完成配准检查。未核实的重叠区按单景显示。`,"prod-gap");
    if(d.edge_rule)line("已按两景各自的局部亮度变化精修接缝。可与原版对比换景位置和接缝跳变。","muted");
    if(d.source_review){
      const {counts:q,parameters:p,guided}=d.source_review;
      const panel=node("div",undefined,"prod-note");panel.id="df-source-review";
      panel.append(node("strong","主景质量复核"),
        node("p",`低信号 ${fmt(q.low_signal)} 格 · 纹理偏弱 ${fmt(q.weak_texture)} 格 · 信号证据不足 ${fmt(q.unknown_signal)} 格`),
        node("p",`两种相机的候选均偏弱 ${fmt(q.both_weak)} 格 · 有异源备选 ${fmt(q.alternative)} 格`+
          (guided?` · 光照加权但纹理弱且有备选 ${fmt(q.light_texture)} 格`:"")));
      if(run&&step&&!invalid){
        const open=k=>window.resultView.show(run,step.id+"/"+k);
        const row=node("div",undefined,"button-row");
        row.append(button("定位复核位置",()=>open("source_review"),"df-source-map"));
        if(q.alternative)row.append(button("查看异源备选",()=>open("alternative_source"),"df-source-other"));
        row.append(button("查看邻域信号比",()=>open("source_signal"),"df-source-signal"));
        panel.append(row);
      }
      const how=node("details");
      how.append(node("summary","这些标记怎么算"),
        node("p",`在原始正射上取 ${p.window_px} × ${p.window_px} 格，至少要有 ${p.min_samples} 格可用。均值绝对值除以该景噪声估计，低于 ${fmt(p.signal_min)} 提示低信号。缺少可靠噪声或邻域时显示证据不足。低信号并不表示缺测。`),
        node("p",`归一化纹理低于 ${fmt(p.texture_min)} 时提示偏弱。主景有一项偏弱时，列出另一种相机中两项均通过、纹理得分最高的备选。两种相机均有候选且所有候选都有信号证据、各有至少一项偏弱时，标为两种相机均偏弱。`),
        node("p","各项可重叠。请核对备选的配准、光照和原值。未更换来源、调整权重或改变覆盖率。"));
      panel.append(how);body.append(panel);
    }
    if(d.solar){
      const v=d.solar.counts;
      const status=node("div",undefined,"prod-note");status.id="df-light";
      status.append(node("strong","主景光照 · 拍摄时局部估算"),node("p",
        `无遮挡 ${fmt(v.exposed)} · 阴影候选 ${fmt(v.shadow)} · 明暗交界 ${fmt(v.limb)} · 光照未知 ${fmt(v.unknown)} 格`));
      if(run&&step&&!invalid)status.append(button("查看主景光照图",()=>window.resultView.show(run,step.id+"/illumination"),"df-light-map"));
      body.append(status);
    }
    if(d.seam_pairs){
      const q=d.seam_pairs,v=q.pixels,group=node("div",undefined,"prod-note");
      group.id="df-pair-review";
      group.append(node("strong",`相邻两景复核 · 通过 ${fmt(v.passed)} 格，其中跨传感器 ${fmt(q.cross.passed)} 格`),
        node("p",`位移超限 ${fmt(v.displaced+v.prior_risk)} · 方向不符 ${fmt(v.polarity)} · 亮度差异大 ${fmt(v.appearance)} · 证据不足 ${fmt(v.unknown+v.unsupported)} 格`),
        node("p",`全窗口未通过但相邻两景通过 ${fmt(q.additional)} 格。高频细节取自主景，局部位移仅反映相对配准。`));
      if(d.solar)group.append(node("p",`明暗不符或光照未知，保留主景 ${fmt(v.illumination)} 格`));
      if(run&&step&&!invalid){
        const actions=node("div",undefined,"button-row");
        const view=key=>window.resultView.show(run,step.id+"/"+key);
        actions.append(button("查看接缝复核图",()=>view("seam_code"),"df-check-map"),
          button("查看相对位移",()=>view("seam_shift"),"df-displacement"));
        group.append(actions);
      }
      body.append(group);
    }
    if(d.transition){
      const t=d.transition;
      const block=node("div",undefined,"prod-note");block.id="df-transition-result";
      if(t.edges){
        block.append(node("strong",`跨源亮度过渡 · ${fmt(t.edges)} 条同位置接缝边（0–255）`),
          node("p",`平均跳变 ${fmt(t.before.mean)} → ${fmt(t.after.mean)} · P90 ${fmt(t.before.p90)} → ${fmt(t.after.p90)} · 跳变超过 32 级 ${fmt(t.before.over32)} → ${fmt(t.after.over32)} 条`),
          node("p",`跳变减小 ${fmt(t.reduced)} 条 · 增大 ${fmt(t.increased)} 条，最大增量 ${fmt(t.max_increase)} 级。统计忽略 ±0.01 级以内的变化。`),
          node("span",`调整 ${fmt(t.changed)} 格 · 保护 ${fmt(t.protected)} 格。在成果地图切换「过渡前判读图」「亮度改变量」或「过渡保护原因」核对。`));
      }else block.textContent="没有相邻的跨传感器接缝，判读图保持原值。";
      const profile=t.profile_filter;
      if(profile&&t.edges){
        const v=profile.diagnostics,c=profile.counts;
        const row=node("div");row.id="df-halo-summary";
        const compare=(k)=>fmt(v[k+"_initial"]||0)+" → "+fmt(v[k+"_hits"]||0)+"（共 "+fmt(v[k+"_tests"]||0)+" 次）";
        if(t.version===3){
          row.append(node("strong","接缝引导 · "+(profile.guided?"已用逐景光照":"无光照图，请复核阴影边缘")));
          if(t.parameters.protect_peaks)row.append(node("p","已加强原有峰谷保护，收紧 "+fmt(c.peak_limited)+
            " 格的亮度调整。请核对下方残余峰谷和接缝跳变。"));
          row.append(
            node("p","四个方向逐格检查 1–"+t.parameters.review_px+" 格宽的剖面。新增峰谷超过 2 级 "+fmt(c.new_peak)+
              " 格，取整后 "+fmt(c.round_turn)+" 格，原有峰谷增强超过 2 级 "+fmt(c.existing_peak)+" 格。"),
            node("p","已局部回退 "+fmt(c.rollback)+" 格 · 相邻约束待核对 "+fmt(c.conflict)+" 格 · 换景边待复查 "+fmt(c.seam_check)+" 格。"+
              "按峰谷中心格或边端点计数，可重叠。原有起伏的增强不代表真实细节增加。","muted"));
        }else row.append(node("strong","明暗带保护 · "+(profile.guided?"检查光照变化边":"检查跨源接缝")),
          node("p","初版 → 保护后　平均跳变 "+fmt(profile.initial.after.mean,3)+" → "+fmt(t.after.mean,3)+
            " 级 · 跳变增大 "+fmt(profile.initial.increased)+" → "+fmt(t.increased)+" 条"),
          node("p","新增亮峰或暗谷　常规取样 "+compare("axis")+" · 移位复核 "+compare("offset")),
          node("p","按原判读图的同一位置比较，突出超过 "+profile.threshold+" 级时记录。不同尺度可命中同一处。"+
            "已回退 "+fmt(c.reverted)+" 格，仍有 "+fmt(c.profile_turn)+" 个边端点需复查。","muted"));
        block.append(row);
      }
      if(run&&step&&!invalid&&t.edges){
        const row=node("div",undefined,"button-row");
        const view=(key,compare=false)=>window.resultView.show(run,step.id+"/"+key,false,compare?run.id:null);
        row.append(button("卷帘对比过渡前后",()=>view("unadjusted",true),"df-compare"),
          button("查看亮度改变量",()=>view("tone_shift"),"df-shift"),
          button("查看保护区",()=>view("tone_guard"),"df-guard"));
        if(profile?.initial)row.append(button("初版改变量",()=>view("tone_initial"),"df-initial"));
        if(profile)row.append(button("定位明暗带",()=>view("tone_review"),"df-halo-map"));
        block.append(row);
      }
      body.append(block);
    }
    if(d.refinement){
      const ref=d.refinement;
      line(`局部匀光与接缝精修 · ${fmt(ref.changed_pixels)} 格更换了主来源 · 对比半径 ${fmt(ref.local_radius)} 像元`);
      if(ref.union.coarse.n){
        const transfer=r=>[r.coarse,r.refined,r.mixed].map(s=>fmt(s.mean)).join(" → ");
        line(`新旧接缝并集的亮度跳变均值 ${transfer(ref.union)} · 非接缝 ${transfer(ref.interior)}（0–255）`);
        const panel=node("details");
        panel.id="df-edge-review";
        panel.append(node("summary",`同位置对照 · 新增 ${fmt(ref.added.coarse.n)} 条边 · 消失 ${fmt(ref.removed.coarse.n)} 条边`),
          node("p","每条边连接两个水平或垂直相邻的有效像元。按精修前、精修后、融合后的顺序比较同一批边。","muted"));
        const wrap=node("div",undefined,"hc-scroll"),table=node("table"),header=node("tr");
        table.setAttribute("aria-label","同位置接缝亮度跳变");
        for(const title of ["相邻像元","边数","均值","P90"])header.append(node("th",title));
        table.append(header);
        for(const [key,title] of [["initial","原接缝"],["final","现接缝"],["retained","保留"],["removed","消失"],["added","新增"],["union","并集"],["interior","两版均无接缝"]]){
          const r=ref[key];
          const row=node("tr");
          row.append(node("th",title),node("td",fmt(r.coarse.n)),node("td",r.coarse.n?transfer(r):"—"),
            node("td",r.coarse.n?[r.coarse,r.refined,r.mixed].map(s=>fmt(s.p90)).join(" → "):"—"));
          table.append(row);
        }
        wrap.append(table);panel.append(wrap);body.append(panel);
      }else line("相邻有效像元中未发现换源接缝。");
    }else if(a.seams.before.n)line(`同位置接缝亮度跳变均值 ${fmt(a.seams.before.mean)} → ${fmt(a.seams.after.mean)} · 非接缝 ${fmt(a.interior.before.mean)} → ${fmt(a.interior.after.mean)}（0–255）`);
    line("显示图仅用于判读。相对位移和亮度变化无法验证绝对平面精度。","muted");
    const more=node("details");
    more.append(node("summary","定量图、来源和质量记录"));
    for(const [key,count] of Object.entries(d.series))more.append(node("p",`${series(key)} · ${fmt(count)} 个原值 · ${key}.tif`));
    for(const row of d.sources)more.append(node("p",`${row.id} · ${row.product} · 主来源 ${fmt(row.selected)} 格 · 显示偏移 ${fmt(row.offset,4)}`));
    more.append(node("p",`使用补缺地形的像元可能重叠，插值 ${fmt(c.interpolated)} 格，LOLA ${fmt(c.lola)} 格。低纹理 ${fmt(c.weak_texture)} 格。`),
      node("p","source.tif 记录主来源。weights.tif 依序保存每景低、中、高频权重，sources.csv 给出影像编号。registration.csv 保存相对位移与留出标记。"));
    body.append(more);
  }
  window.domFusionUI={actions,report,restore,orderedItems};
})();
