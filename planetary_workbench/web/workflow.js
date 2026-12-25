"use strict";
// A route is a view. Opening it must never change the goal, inputs or running computations.
(()=>{
  const el=k=>$("wf-"+k),root=$("workflow-nodes"),panel=$("workflow-panel");
  const state={queued:"已排队",running:"正在计算",succeeded:"已完成",partial:"部分完成",paused:"已暂停",
    failed:"失败",interrupted:"已中断",cancelled:"已取消",blocked:"接续待核对"};
  const fmt=v=>v==null?"待核对":Number(v).toLocaleString("zh-CN",{maximumFractionDigits:2});
  const percent=(n,d)=>d>0&&n!=null?fmt(100*n/d)+"%":"待核对";
  const when=s=>new Date(s).toLocaleString("zh-CN",{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});
  let ticket=0,active=false,task=null,route=null,focus="auto",currentData=null;
  const live=()=>active&&task===current?.id;
  const go=id=>window.workbenchView.show(id);
  function note(text="",error=false){
    el("hint").textContent=text;el("hint").classList.toggle("error",error);
    el("hint").hidden=!text;
  }
  function button(text,action,primary=false,key=""){
    const b=node("button",text,primary?"primary":"");
    if(key)b.dataset.wf=key;
    b.onclick=async()=>{
      if(!live()||b.disabled)return;
      b.disabled=true;
      try{await action();}catch(e){if(live())note(e.message,true);fail(e);}
      finally{b.disabled=false;}
    };
    return b;
  }
  function card(name,info,detail="",shade="",key=""){
    const block=node("article",undefined,"wf-card");
    if(key)block.dataset.card=key;
    const marker=node("span",undefined,"wf-dot");
    if(shade)block.classList.add(shade);
    const copy=node("div",undefined,"wf-summary"),heading=node("div",undefined,"wf-label");
    heading.append(node("h4",name),node("span",info));
    copy.append(heading);
    if(detail)copy.append(node("p",detail));
    const tools=node("div",undefined,"wf-actions");
    block.append(marker,copy,tools);
    return {block,tools,copy};
  }
  function group(title,small){
    const section=node("section",undefined,"wf-group"),top=node("div",undefined,"wf-topline");
    top.append(node("h3",title));
    if(small)top.append(node("span",small));
    section.append(top);
    return section;
  }
  function evidence(d){
    const out=group("输入与依据","按当前任务核对");
    const add=(part,...buttons)=>{part.tools.append(...buttons);out.append(part.block);};
    const s=d.targets.settings;
    const pieces=[];
    if(s){
      if(["dem","stereo_dom"].includes(route))pieces.push("DEM "+fmt(s.dem_m)+" m");
      if(route!=="dem"&&route!=="catalog")pieces.push("DOM "+fmt(s.dom_m)+" m");
      pieces.push("覆盖 ≥ "+fmt(s.coverage)+"%","至少 "+s.repeat+" 次");
      if(s.vertical_m!=null)pieces.push("目标高程 RMSE "+fmt(s.vertical_m)+" m");
      if(s.horizontal_m!=null)pieces.push("目标平面 RMSE "+fmt(s.horizontal_m)+" m");
      if(s.budget!=null)pieces.push("下载预算 "+humanBytes(s.budget));
    }else pieces.push("可设置格距、覆盖、精度和下载预算。");
    add(card("研究区与目标",d.has_region?"区域已保存":"没有研究区",pieces.join(" · "),d.has_region?"read":"warn","region"),
      button("编辑区域",()=>go("study-panel")));
    const a=d.acquisition,p=a?.selection;
    const downloaded=a?Object.entries(a.transfers).reduce((n,[k,v])=>n+(["queued","running"].includes(k)?v:0),0):0;
    const goalsChanged=p&&(p.targets||null)!==(d.targets.settings?d.targets.version:null);
    const acq=card("检索与选片",!a?"历史待核对":p?p.stale?"区域已变更":goalsChanged?"生产目标已变更":"方案 v"+p.version:a.searches+" 次检索",
      p?`上次保存选片 ${p.count} 景 · 当时可复用 ${p.local} 景 · 待补 ${p.pending} 景 · 预计覆盖 ${fmt(p.coverage)}%。应用前请重新核对本地文件。`:
        "可用已有影像开始，也可在线比较有效成像区域后选片。",p?.stale||goalsChanged?"warn":p?"read":"","search");
    add(acq,button("在线检索",()=>go("online-search-panel")));
    if(p)acq.tools.append(button("选片方案",()=>$("prod-smart").click()));
    const transfers=card("清单与下载",a?a.manifests+" 份已保存":"待核对",
      downloaded?downloaded+" 项下载正在执行或排队。":"已有本地输入时可以跳过下载。",downloaded?"active":"","downloads");
    add(transfers,button("下载清单",()=>go("manifest-panel")),button("后台下载",()=>go("transfer-panel")));
    const l=d.label_review;
    const count=d.selected_inputs,bad=d.known_problem_inputs||l.conflicts||l.non_moon;
    const local=card("本地输入",`勾选 ${count} / ${d.catalog_count} 项`,count?
       (route==="mosaic"?
         `已选 TIFF ${d.selected_tiffs} 项 · 文件或栅格异常 ${d.known_problem_inputs} 项。检查方案时核对投影和范围，正射级别及单位需自行确认。`:
         `上次检查文件异常 ${d.known_problem_inputs} 项 · 标签未读 ${l.not_read} 项 · 标签冲突 ${l.conflicts} 项 · 非月球 ${l.non_moon} 项`):
       "导入后请手动勾选影像。已绑定的参考地形单独统计。",bad?"warn":count?"read":"","local");
    add(local,button("本地输入",()=>go("input-panel")));
    if(count)local.tools.append(button("文件审计",()=>$("audit-open").click()));
    if(d.audit){
      const a=d.audit;
      local.copy.append(node("p","最近文件审计 · "+(a.current?"当前配置":"配置或勾选已变")+
        " · "+(a.status==="completed"?"属性通过":({running:"检查中",failed:"检查失败",cancelled:"已取消"}[a.status]||a.status))+
        " · "+a.count+"/"+a.total+(a.ended?" · "+new Date(a.ended).toLocaleString("zh-CN"):"")));
    }
    if(route==="catalog"||route==="mosaic")return out;
    const ref=d.reference_dem,needs=["reference","dom"].includes(route);
    add(card("参考 DEM",ref?.preparation_ready?"前置检查通过":ref?.configured?"待复核":needs?"待指定":"可选",
      ref?.preparation_ready?"头部、高程声明和边界采样已核对，实际空洞仍需检查。":ref?.configured?
      ref.blockers.join("。"):needs?"本地导入与在线检索均可绑定任务地形。":"可用于预投影、共同形状面或外部对照。",
      ref?.preparation_ready?"read":needs?"warn":"","reference"),
      button("本地 DEM",()=>$("prod-local-dem").click()),button("检索 LOLA",()=>$("prod-lola").click()));
    const h=d.historical_camera_sampling;
    add(card("相机与辅助数据","历史采样",
      `完整 ${h.measured} · 部分 ${h.partial} · 失败 ${h.failed} · 未检 ${h.not_checked}。按景复核定标文件和 SPICE。`,
       h.failed?"warn":"","camera"),button("按景检查",()=>window.dataCenter.openCatalog()));
    const net=d.network;
    const netCard=card("控制网与平差",!net?"待核对":net.linked?"所选运行绑定":net.matches&&!net.current?"同组历史版本":net.matches?"勾选影像有同组记录":net.total+" 份记录",
      net?.version?`${net.count} 景 · ${fmt(net.points)} 点 · ${fmt(net.measures)} 条量测 · ${net.components} 个分量`+
      (net.solution?" · 相机解 "+net.solution.slice(0,8)+" "+(state[net.solution_state]||"待核对"):" · 暂无相机解"):
      "多像对使用同一版相机。双景可选相对平差，跨传感器同名点用于控制。",
      net?.components>1||net?.current===false?"warn":net?.solution_state==="succeeded"?"read":"","network");
    add(netCard,button(net?.version?"查看控制网版本":"控制网",()=>net?.version?
      window.controlUI.showVersion({run_id:net.id,version:net.version}):go("control-panel")));
    const laser=d.laser,pts=laser?.latest;
    add(card("LOLA 激光点",laser?laser.frozen+" 组已冻结":"待核对",
      pts?`最近一组区内控制 ${fmt(pts.control)} · 调参 ${fmt(pts.tune)} · 终检 ${fmt(pts.check)}。仅有留出点不能判定高程精度。`:
      "用于高程约束与留出检查。需在建立控制面前完成分组。",pts?"read":"","laser"),
      button("查看分组",()=>$("dc-laser").click()));
    return out;
  }
  function inspect(run,what,id){
    const task=current.id;
    return window.productionUI.showRun(run.id).then(found=>{
      if(current?.id!==task||$("results-panel").hidden)return;
      if(!found||found.id!==run.id||found.hash!==run.hash)throw Error("运行记录已变化，请重新查看处理规划。");
      if(!what)return;
      if(id&&found.invalid_steps?.[id])throw Error("成果文件已变化，请查看无效步骤。");
      let b;
      if(what==="view"||what==="issues"||what==="delivery"){
        b=Array.from($("prod-results").querySelectorAll("[data-"+what+"]")).find(n=>n.dataset[what]===id);
      }else if(what==="height"){
        b=Array.from($("prod-results").querySelectorAll(".hc-open")).find(n=>n.dataset.step===id);
      }else b=$(what);
      if(!b||b.disabled||!b.isConnected)throw Error("暂不能接续这一操作，请检查步骤状态和运行提示。");
      b.click();
    });
  }

  function hints(row){
    const messages=[];
    if(!row.region)messages.push("研究区不同");
    else if(!row.current)messages.push("历史任务版本");
    if(!row.target_match)messages.push("生产目标版本不同");
    if(row.matches_selection===false)messages.push("与当前勾选不同");
    if(row.camera_conflict)messages.push("相机版本冲突");
    if(row.invalid)messages.push(`${row.invalid} 步失效 · ${row.reason}`);
    return messages;
  }
  function layerStats(layer){
    const target=layer.target;
    const parts=[layer.basis==="stereo"?"纯立体":layer.basis==="usable"?"可用成像":"区内有值"];
    parts.push(percent(layer.valid,layer.area));
    if(layer.basis!=="actual")parts.push("最终有值 "+percent(layer.final,layer.area));
    if(layer.spacing)parts.push(fmt(layer.spacing)+" m");
    if(target){
      if(target.coverage_ok==null)parts.push("重复覆盖待核对");
      else if(!target.coverage_ok)parts.push("覆盖不足");
      if(target.gap_ok===false)parts.push("空洞超限");
      if(!target.spacing_ok)parts.push("格距超限");
    }
    return parts.join(" · ");
  }
  function results(d){
    const out=group("运行与成果",d.lineage.length?"仅追溯本条运行":"按所选路线准备");
    if(!d.lineage.length){
      const kind={catalog:"输入检查",mosaic:"已有正射镶嵌",reference:"参考 DEM 正射",dom:"参考 DEM 与 DOM",dem:"双景立体 DEM",stereo_dom:"双景立体 DEM 与 DOM"}[route];
      const p=card(kind,"尚未选定运行",d.runs.length?"可在上方选择一条历史运行，单独检查输入、实际覆盖和可用的下游操作。":"首次处理请核对输入和参数。检查通过后，才可开始运行或加入计算队列。");
      p.tools.append(button("查看运行记录",()=>go("results-panel")));
      out.append(p.block);
      if(["dem","stereo_dom"].includes(route)){
        const p=card("多像对与融合","可选路线","从控制网绑定已复核的同版相机，同源像对分别重建，再融合地形、正射和 DOM。");
        p.tools.append(button("选择相机解",()=>go("control-panel")));out.append(p.block);
      }
    }
    for(const run of [...d.lineage].reverse()){
      const risks=hints(run);
      const ok=run.status==="succeeded"&&!run.invalid;
      const evidence=[when(run.created),"任务 v"+run.revision,"步骤 "+run.completed+"/"+run.total];
      if(run.solution)evidence.push("相机 "+run.solution.slice(0,8));
      if(run.inputs)evidence.push(run.inputs+" 景");
      if(run.pairs)evidence.push("成功 "+(run.pairs.succeeded||0)+" 对");
      if(run.targets)evidence.push("目标 v"+run.targets);
      const row=card(run.title,state[run.status]||"待复核",evidence.join(" · "),
         run.active?"active":!ok||risks.length?"warn":"read","run");
      row.block.dataset.run=run.id;
      row.tools.append(button("打开记录",()=>inspect(run)));
      if(risks.length)row.copy.append(node("p",risks.join(" · "),"wf-alert"));
      const show=(layers)=>{
        for(const layer of layers){
          const line=node("div",undefined,"wf-layer"),label=node("div");
          label.append(node("strong",layer.label),node("p",layerStats(layer)));
          const tools=node("div",undefined,"wf-actions");
          tools.append(button("查看",()=>inspect(run,"view",layer.id),false,"view"),
            button(layer.kind==="height_check"?"未检区":"缺口",()=>inspect(run,"issues",layer.id),false,"issues"));
          if(layer.kind==="dem"&&!run.active)tools.append(button("高程检验",()=>inspect(run,"height",layer.id)));
          if(ok)tools.append(button("导出",()=>inspect(run,"delivery",layer.id)));
          line.append(label,tools);row.block.append(line);
        }
      };
      show(run.layers.slice(0,3));
      if(run.layers.length>3){
        const more=button("查看其余 "+(run.layers.length-3)+" 项",()=>{more.remove();show(run.layers.slice(3));});
        row.tools.append(more);
      }
      out.append(row.block);
    }
    const counts=d.queue||{};
    const running=(counts.starting||0)+(counts.running||0)+(counts.linking||0);
    const q=card("计算队列",running?running+" 项执行中":"本任务",
      d.queue?`待确认 ${counts.held||0} · 等待资源 ${counts.ready||0} · 暂停 ${counts.paused||0} · 接续待核对 ${counts.blocked||0} · 失败 ${counts.failed||0}`:"队列状态待检查。",
      running?"active":counts.blocked?"warn":"","queue");
    q.tools.append(button("查看队列",()=>go("compute-panel")));out.append(q.block);
    out.append(node("p","覆盖率按运行时冻结的范围统计。快速检查核对记录与文件属性，继续处理时复核来源。精度请查看对应检验报告。","wf-footnote"));
    return out;
  }
  function suggestion(d){
    const top=d.lineage[0],issues=d.lineage.find(r=>r.invalid||r.camera_conflict);
    const result=(name,why,text,action)=>({name,why,text,action});
    if(d.unverified_chain)return result("来源需要复查","部分上游记录或绑定的相机解无法核实。请在原记录中检查后再接续。","查看记录",()=>top?inspect(top):go("results-panel"));
    if(top){
      if(!top.related)return result("当前记录属于其他处理路线",top.title+" · 可在下方单独查看，或重新查找与当前目标相关的运行。","返回当前路线",()=>select("auto"));
      if(top.active)return result("运行正在进行","在运行记录中查看进度、日志和暂停选项。","查看进度",()=>inspect(top));
      if(issues)return result("有步骤需要复查",hints(issues).join(" · "),"核对失效步骤",()=>inspect(issues));
      if(d.lineage.some(r=>!r.current||!r.target_match))
        return result("正在查看历史方案","任务、研究区或生产目标已有变化。历史数据保留原范围及原目标。","按当前输入规划",()=>select("current"));
      if(top.status!=="succeeded")return result(top.status==="partial"?"部分分支完成":"运行尚未完成",
        "查看失败原因和可用断点。多像对可以单独重试失败分支。","查看恢复选项",()=>inspect(top));
      const label=(name,text,b)=>result(name,"用选定运行的冻结成果检查参数，确认后才能执行。",text,()=>inspect(top,b));
      if(top.mode==="pairs"&&top.pairs?.succeeded)return label("按像对复核并融合","准备 DEM 融合","tf-open");
      if(top.mode==="terrain_fusion"&&route==="stereo_dom")return label("用最终地形重新正射","准备最终正射","dt-ortho");
      if((top.mode==="final_ortho"||top.mode==="ortho")&&["dom","stereo_dom"].includes(route))
        return label("检查正射影像并融合","准备 DOM 融合","df-open");
      const final=top.layers.at(-1);
      if(final){
        const gap=final.valid!=null&&final.area>final.valid;
        const reason=layerStats(final);
        return result(gap?"检查未覆盖区域":"查看已生成的成果",reason+"。精度需另行检验。",gap?"定位缺口":"查看成果",
          ()=>inspect(top,gap?"issues":"view",final.id));
      }
      return result("核对已生成的文件","可从运行记录查看报告、登记成果，或回到处理页准备下一步。","查看记录",()=>inspect(top));
    }
    if(!d.has_region&&route!=="catalog")return result("先保存研究区","选片和覆盖检验共用任务中的研究区。","去划定范围",()=>go("study-panel"));
    if(route==="mosaic"&&!d.catalog_count)return result("导入已有正射影像","选择单波段月球正射 GeoTIFF，无需重新准备相机和地形。","本地输入",()=>go("input-panel"));
    if(!d.catalog_count)return result("准备影像","可以在线选片并保存下载清单，也可直接导入已有的本地影像。","在线检索",()=>go("online-search-panel"));
    if(!d.selected_inputs||d.known_problem_inputs||d.label_review.non_moon||d.label_review.conflicts)
      return result("核对本地输入",d.selected_inputs?"上次检查发现文件或标签问题，请逐项复核。":"在本地输入中勾选本次要处理的影像。","选择影像",()=>go("input-panel"));
    if(route==="mosaic"&&d.selected_tiffs!==d.selected_inputs)
      return result("核对镶嵌输入","已勾选 "+d.selected_inputs+" 项，其中 "+d.selected_tiffs+" 项是 TIFF。请只勾选已有正射影像，地形文件单独绑定。","核对本地输入",()=>go("input-panel"));
    if(route==="catalog"&&d.audit?.current&&d.audit.status==="completed")
      return result("已选文件属性审计完成","已核对 "+d.audit.count+" 项。可在本地输入导出勾选清单。内容和科学质量仍待核验。","查看清单",()=>go("input-panel"));
    if(route==="catalog")return result("核对已选文件","可批量审计文件属性。影像有效性和精度需要另外核验。","打开文件审计",()=>$("audit-open").click());
    if(["reference","dom"].includes(route)&&!d.reference_dem?.preparation_ready)
      return result("绑定参考地形","选择与研究区对应的地形，并核对其高程基准。","导入或检索 DEM",()=>$("prod-local-dem").click());
    const pair=["dem","stereo_dom"].includes(route);
    if(pair&&d.selected_inputs!==2)return d.selected_inputs>2?
      result("选择多像对相机解","多景立体需复核控制点、相机版本与像对顺序。只做双景时请回本地输入保留两景。","查看控制网",()=>go("control-panel")):
      result("还需要另一景影像","请选择同一传感器、不同观测的两景，复核有效重叠和交会角。","查看立体像对",()=>go("input-panel"));
    if(!d.selected_ids.length)return result("请分批处理","本次勾选影像较多，先在本地输入中调整批次。","本地输入",()=>go("input-panel"));
    if(route==="mosaic")return result("准备已有正射镶嵌","核对 "+d.selected_inputs+" 景正射 TIFF 的单位、覆盖和输出格距。","带入影像处理",
        ()=>window.productionUI.prepareWorkflow("mosaic",d.selected_ids,()=>live()&&currentData===d));
    return result("准备"+d.route_name,"带入本地勾选的 "+d.selected_inputs+" 景。请复核"+(pair?"左右片顺序、":"")+"参数和辅助数据。","带入影像处理",
      ()=>window.productionUI.prepareWorkflow(route==="reference"?"ortho":route,d.selected_ids,()=>live()&&currentData===d));
  }

  function render(data){
    const next=suggestion(data);
    const head=node("div",undefined,"wf-next"),desc=node("div"),actions=node("div",undefined,"wf-actions");
    desc.append(node("h3",next.name),node("p",next.why));
    if(!data.lineage.length){
      if(!data.catalog_count)actions.append(button("本地输入",()=>go("input-panel")));
      else if(route!=="catalog")actions.append(button("处理设置",()=>go("production-panel")));
    }
    actions.append(button(next.text,next.action,true,"next"));head.append(desc,actions);
    const layout=node("div",undefined,"wf-grid"),left=evidence(data),right=results(data);
    if(data.lineage.length)layout.append(right,left);else layout.append(left,right);
    const details=node("details",undefined,"wf-reference");
    details.append(node("summary","参考步骤与所需工具 · "+data.route_name));
    const labels=Object.fromEntries(data.nodes.map(row=>[row.id,row.label]));
    for(const step of data.nodes){
      const p=node("p");
      p.append(node("strong",step.label),document.createTextNode("　"+
        [step.tool?step.tool+" · "+({missing:"未找到",checked:"已验证启动",unchecked:"启动待验证"}[step.tool_status]||"待检查"):"",step.dependencies.length?"前置 · "+step.dependencies.map(key=>labels[key]).join("、"):""].filter(Boolean).join(" · ")));
      details.append(p);
    }
    details.append(node("p","这里列出参考依赖。实际步骤会随输入等级、相机改正方式和选择的生产目标而变化。"));
    if(data.nodes.some(n=>n.tool))details.append(button("检查基础配置",()=>$("environment").click()));
    root.replaceChildren(head,layout,details);
  }
  async function load(){
    if(!live())return;
    const seq=++ticket,owner=task;
    currentData=null;root.replaceChildren();
    el("version").textContent="任务 v"+current.revision;
    const fields=[el("route"),el("focus"),$("workflow-plan")];
    for(const b of fields)b.disabled=true;
    if(dirty){
      note("任务存在未保存的修改，请先保存再检查规划。");
      root.append(button("保存任务并检查",()=>$("save").click(),true));
      $("workflow-plan").disabled=false;
      return;
    }
    const body={focus:focus==="current"?null:focus};
    if(route)body.route=route;
    note("正在核对本地输入、已保存版本和运行记录…");
    try{
      const d=await api("tasks/"+owner+"/workflow-board","POST",body);
      if(seq!==ticket||!live())return;
      if(d.revision!==current.revision||dirty)throw Error("任务已变更，请重新打开任务。");
      route=d.route;currentData=d;
      el("route").replaceChildren(...Object.entries(d.routes).map(([id,name])=>new Option(name,id)));
      el("route").value=route;
      el("focus").replaceChildren(new Option("自动选择 · 当前任务版本的相关运行","auto"),
        new Option("从当前勾选开始","current"),...d.runs.map(r=>new Option(when(r.created)+" · "+r.title+
          " · "+(state[r.status]||"待复核")+" · "+r.id.slice(0,7)+(r.current?"":" · 历史 v"+r.revision),r.id)));
      el("focus").value=focus;
      note(d.warnings.join("。"),!!d.warnings.length);
      render(d);
    }catch(err){
      if(seq!==ticket||!live())return;
      note(err.message,true);
      if(focus!=="current")root.append(button("按当前勾选重新检查",()=>select("current")));
    }finally{
      if(seq===ticket&&live())for(const b of fields)b.disabled=false;
    }
  }
  function select(value){focus=value;panel.scrollTop=0;return load();}
  el("route").onchange=()=>{route=el("route").value;select("auto");};
  el("focus").onchange=()=>select(el("focus").value);
  $("workflow-plan").onclick=load;
  for(const id of ["targets-dialog","environment-dialog"])$(id).addEventListener("close",()=>{if(live())load();});
  function close(){active=false;currentData=null;ticket++;}
  function reset(){
    close();route=null;task=null;focus="auto";
    el("route").replaceChildren();el("focus").replaceChildren();
    root.replaceChildren();note();
  }
  function open(){
    if(task!==current.id)reset();
    active=true;task=current.id;panel.scrollTop=0;
    load();
  }
  function saved(){
    route=null;focus="auto";if(live())load();
  }
  window.workflowUI={open,close,reset,saved};
})();

