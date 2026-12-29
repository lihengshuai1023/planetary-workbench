"use strict";
// A route is a view. Opening it must never change the goal, inputs or running computations.
(()=>{
  const el=k=>$("wf-"+k),root=$("workflow-nodes"),panel=$("workflow-panel");
  const state={queued:"已排队",running:"正在计算",succeeded:"已完成",partial:"部分完成",paused:"已暂停",
    failed:"失败",interrupted:"已中断",cancelled:"已取消",blocked:"接续待核对"};
  const queueLabels={...state,held:"待确认",ready:"等待资源",starting:"启动中",linking:"接续中"};
  const batchLabels={...state,running:"下载中",completed:"已完成"};
  const fmt=v=>v==null?"待核对":Number(v).toLocaleString("zh-CN",{maximumFractionDigits:2});
  const percent=(n,d)=>d>0&&n!=null?fmt(100*n/d)+"%":"待核对";
  const when=s=>new Date(s).toLocaleString("zh-CN",{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});
  let ticket=0,active=false,task=null,route=null,focus="auto",currentData=null;
  let watchTimer=0,waiting=false,watchSerial=0;
  function stopWatching(){watchSerial++;clearTimeout(watchTimer);watchTimer=0;waiting=false;}
  const taskEpoch=()=>typeof taskTicket==="undefined"?0:taskTicket;
  const changesPending=()=>dirty||saving||(typeof selectionPending!=="undefined"&&selectionPending);
  const live=()=>active&&task===current?.id;
  const go=id=>window.workbenchView.show(id);
  const importLocal=()=>{go("input-panel");$("catalog-import").click();};
  const resumeRoute=node("button");
  resumeRoute.id="wf-region-return";resumeRoute.hidden=true;
  $("search-current-region").before(resumeRoute);
  let regionIntent=null,latestAudit=null;
  function clearIntent(){regionIntent=null;resumeRoute.hidden=true;}
  function editRegion(){
    clearIntent();
    if(currentData&&route!==currentData.goal_route){
      regionIntent={task,goal:current.goal,route,label:route==="mosaic"?"镶嵌":currentData.route_name};
    }
    go("study-panel");
  }
  resumeRoute.onclick=()=>{
    if(regionIntent?.task!==current?.id)return;
    route=regionIntent.route;
    go("workflow-panel");
  };
  // Re-read the board's frozen snapshot comparison on status transitions. The
  // existing audit timer owns progress polling, including after dialog close.
  function auditUpdated(owner,run){
    if(owner!==current?.id)return;
    const before=latestAudit;
    latestAudit=run?{owner,id:run.id,status:run.status,ended:run.ended_at,error:run.error,
      current:run.configuration_current}:null;
    if(!live()||$("audit-dialog").open)return;
    if(before?.id!==latestAudit?.id||before?.status!==latestAudit?.status||
       before?.current!==latestAudit?.current)load();
  }
  function auditReason(a){
    if(latestAudit?.owner===task&&latestAudit.ended===a.ended&&latestAudit.status===a.status&&latestAudit.error)
      return latestAudit.error;
    return {cancelled:"审计已取消，尚未确认全部文件。",failed:"有文件未通过检查，请查看报告。",
      interrupted:"审计进程已中断，可复核已保存的检查结果。"}[a.status]||"";
  }
  function links(p){
    const s=p.stereo;
    const info=[["主对",s.primary_missing],["备用",s.backup_missing],["其他",s.other_missing]]
      .filter(([,items])=>items.length).map(([role,items])=>role+"缺 "+items.length+" 景");
    return "已关联 "+s.linked+"/"+s.total+" 景"+(info.length?" · "+info.join("、"):"");
  }
  function inspectBatch(batch){
    go("transfer-panel");
    if($("workspace").dataset.view==="transfer-panel")return refreshTransfers(batch.id,{exact:true});
  }
  async function inspectManifest(p,id=p.manifest_id){
    const valid=()=>live()&&currentData?.acquisition?.selection===p;
    if(!valid())return;
    if(downloadBusy||onlineBusy||transferBusy)throw Error("下载或检索操作尚未完成，请稍后核对清单。");
    if(onlineSession!==p.search_id){
      if(!confirm("切换到方案 v"+p.version+" 的原检索和清单？本次临时筛选将重置，已保存勾选保留。"))return;
      await loadOnlineHistory(p.search_id);
    }
    if(!valid())return;
    if(onlineSession!==p.search_id)throw Error("原检索记录不可用，请刷新检查。");
    await loadDownloadPreparation(id);
    if(!valid())return;
    if(downloadManifest?.id!==id||downloadManifest.search_id!==p.search_id||
       downloadManifest.task_id!==current.id||!downloadManifest.smart_selection)
      throw Error("原清单与选片方案不符，请刷新检查。");
    viewSavedManifest();
  }
  function inspectSolution(net){
    window.controlUI.showVersion({run_id:net.id,version:net.version,
      adjustment:{id:net.solution,sha256:net.solution_sha256}});
  }
  function inspectOrder(order){
    return window.computeUI.showOrder(order.id,order.run_id);
  }
  function orderLine(o){
    return (o.successor?"下游作业":"队列")+" · "+o.title+" · "+(queueLabels[o.status]||"待核对")+
      (o.remaining.length&&o.status!=="succeeded"?" · 后续 "+o.remaining.join(" → "):"");
  }
  const adding=(data,id)=>data.lineage?.some(r=>r.id===id&&r.auto_register?.active);
  const registering=(data,run)=>adding(data,run.id)||
    data.follow?.active&&data.follow.kind==="camera"&&data.follow.source_id===run.id;
  async function useCameras(run,guided){
    const data=currentData,epoch=taskEpoch();
    if(submitting())return;
    if(changesPending())throw Error("任务有变动，请保存后刷新。");
    if(!confirm("核对运行 "+run.id.slice(0,8)+" 的 "+run.camera_inputs.total+" 景相机影像，带入"+
      (guided?"正射辅助构网":"控制网")+"？已有文件复用，匹配和平差需另行确认。"))return;
    const fresh=await api("tasks/"+task+"/workflow-board","POST",{route,focus});
    if(!live()||currentData!==data||taskEpoch()!==epoch||submitting())return;
    const latest=fresh.lineage.find(r=>r.id===run.id);
    if(latest?.removed_cameras)throw Error("有相机影像已移除。请在原运行中定位已移除项，按需恢复。");
    if(registering(fresh,run)||fresh.follow?.receipt!==data.follow?.receipt)
      throw Error("后台接续已变化，请刷新检查登记进度。");
    if(changesPending()||fresh.task_id!==task||fresh.revision!==data.revision||!latest?.current||
       !latest.target_match||latest.hash!==run.hash||latest.attempt!==run.attempt||
       latest.camera_inputs?.total!==run.camera_inputs.total||guided&&!latest.camera_inputs.guided)
      throw Error("任务、勾选或相机成果已变化，请刷新检查后再登记。");
    return inspect(run,guided?"prod-ground-network":"prod-register-network");
  }
  function note(text="",error=false){
    el("hint").textContent=text;el("hint").classList.toggle("error",error);
    el("hint").hidden=!text;
  }
  function button(text,action,primary=false,key=""){
    const b=node("button",text,primary?"primary":"");
    const seq=ticket;
    if(key)b.dataset.wf=key;
    b.onclick=async()=>{
      if(!live()||seq!==ticket||b.disabled)return;
      const epoch=taskEpoch(),owner=task;
      b.disabled=true;
      try{await action();}catch(e){
        if(epoch!==taskEpoch()||owner!==current?.id||live()&&seq!==ticket)return;
        if(live())note(e.message,true);
        fail(e);
      }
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
  function downloadProgress(a){
    const t=a?.transfers||{};
    const running=(t.queued||0)+(t.running||0);
    const stopped=(t.paused||0)+(t.interrupted||0)+(t.failed||0);
    const summary=[running&&"进行中 "+running,stopped&&"需处理 "+stopped,t.completed&&"已完成 "+t.completed,
      t.cancelled&&"已取消 "+t.cancelled].filter(Boolean).join(" · ");
    return {running,stopped,completed:t.completed||0,summary};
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
    add(card("研究区与目标",d.has_region?"已保存 · 用于选片":"区域可选",pieces.join(" · "),"read","region"),
      button("编辑区域",editRegion));
    const a=d.acquisition,p=a?.selection;
    const batches=downloadProgress(a);
    const goalsChanged=p&&(p.targets||null)!==(d.targets.settings?d.targets.version:null);
    const acq=card("检索与选片",!a?"历史待核对":p?p.stale?"区域已变更":goalsChanged?"生产与验收指标已变更":"方案 v"+p.version:a.searches+" 次检索",
      p?.stereo?links(p)+" · 预计覆盖 "+fmt(p.coverage)+"%。":
      p?`已关联 ${p.linked}/${p.count} 景 · 预计覆盖 ${fmt(p.coverage)}%。应用前请重新核对本地文件。`:
        "可用已有影像开始，也可在线比较有效成像区域后选片。",p?.stale||goalsChanged||p?.local_changed?"warn":p?"read":"","search");
    add(acq,button("在线检索",()=>go("online-search-panel")));
    if(p)acq.tools.append(button("选片方案",()=>$("prod-smart").click()));
    if(p?.blocks?.length)acq.copy.append(node("p","按 "+p.blocks.length+" 个分区的并集估算 · "+p.blocks.slice(0,6).join("、")+(p.blocks.length>6?" 等":"")));
    if(p?.local_changed)acq.copy.append(node("p","已关联的文件或配套信息有变化，请先复核本地输入。","wf-alert"));
    const transfers=card("清单与下载",a?a.manifests+" 份已保存":"待核对",
      batches.summary?"下载批次 · "+batches.summary:"已有本地输入时可以跳过下载。",
      batches.stopped?"warn":batches.running?"active":"","downloads");
    add(transfers,button("下载清单",()=>go("manifest-panel")),button("后台下载",()=>go("transfer-panel")));
    if(p?.manifest_errors){
      transfers.copy.append(node("p",p.manifest_errors+" 景尚未生成清单，可单独重试异常景。","wf-alert"));
      transfers.tools.append(button("复核方案缺项",()=>$("prod-smart").click()));
    }
    if(p?.parts?.length>1){
      const parts=node("details");
      parts.append(node("summary","方案 v"+p.version+" · "+p.parts.length+" 份清单 · 已关联 "+p.linked+"/"+p.count+" 景"));
      for(const part of p.parts){
        const item=node("div",undefined,"wf-layer"),tools=node("div",undefined,"wf-actions");
        item.append(node("span","第 "+part.number+" 份 · "+part.files+" 个文件 · "+
          (part.missing?"待关联 "+part.missing+" 景":"已关联")+" · "+
          (part.batch?batchLabels[part.batch.status]||"待核对":"未发起下载")));
        tools.append(button("查看清单",()=>inspectManifest(p,part.id)));
        if(part.batch)tools.append(button("定位批次",()=>inspectBatch(part.batch)));
        item.append(tools);parts.append(item);
      }
      transfers.copy.append(parts);
    }else if(p?.batch&&p.linked<p.count){
      transfers.copy.append(node("p","方案 v"+p.version+" · 批次 "+p.batch.id.slice(0,8)+" · "+(batchLabels[p.batch.status]||"待核对")));
      transfers.tools.append(button("定位方案批次",()=>inspectBatch(p.batch),false,"batch"));
    }else if(p?.manifest_id&&p.linked<p.count)
      transfers.tools.append(button("定位方案清单",()=>inspectManifest(p),false,"manifest"));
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
        " · "+(a.status==="completed"?"属性通过":({queued:"已排队",running:"检查中",failed:"检查失败",cancelled:"已取消",interrupted:"已中断"}[a.status]||a.status))+
        " · "+a.count+"/"+a.total+(a.ended?" · "+new Date(a.ended).toLocaleString("zh-CN"):"")));
    }
    if(route==="catalog"||route==="mosaic")return out;
    const ref=d.reference_dem,needs=["reference","dom"].includes(route);
    const bound=ref?.metadata_ready||ref?.preparation_ready;
    add(card("参考 DEM",ref?.preparation_ready?"研究区边界已核对":bound?"已绑定":ref?.configured?"待复核":needs?"待指定":"可选",
      ref?.preparation_ready?"已核对头部、高程声明和研究区边界采样，出图范围和实际空洞仍需检查。":bound?
      (d.has_region?"研究区覆盖未通过。按影像出图可继续，检查方案时核对交集。":"按影像出图无需画区，检查方案时核对地形覆盖。"):ref?.configured?
      ref.blockers.join("。"):needs?"可直接导入本地地形，或按研究区查找 LOLA 地形。":"可用于预投影、共同形状面或外部对照。",
      bound?"read":needs?"warn":"","reference"),
      button("本地 DEM",()=>$("prod-local-dem").click()),button("检索 LOLA",()=>$("prod-lola").click()));
    const h=d.historical_camera_sampling;
    add(card("相机与辅助数据","历史采样",
      `完整 ${h.measured} · 部分 ${h.partial} · 失败 ${h.failed} · 未检 ${h.not_checked}。按景复核定标文件和 SPICE。`,
       h.failed?"warn":"","camera"),button("按景检查",()=>window.dataCenter.openCatalog()));
    const net=d.network;
    const netCard=card("控制网与平差",!net?"待核对":net.linked?"所选运行绑定":net.matches&&!net.current?"同组历史版本":net.matches?net.via_camera?"相机成果有同组记录":"勾选影像有同组记录":net.total+" 份记录",
      net?.version?`${net.count} 景 · ${fmt(net.points)} 点 · ${fmt(net.measures)} 条量测 · ${net.components} 个分量`+
      (net.solution?" · 相机解 "+net.solution.slice(0,8)+" "+(state[net.solution_state]||"待核对"):" · 暂无相机解"):
      "本地批量可逐对做相对平差。需要融合时，请先统一平差。跨传感器同名点用于控制。",
      net?.components>1||net?.current===false?"warn":net?.solution_state==="succeeded"?"read":"","network");
    add(netCard,button(net?.version?"查看控制网版本":"控制网",()=>net?.version?
      window.controlUI.showVersion({run_id:net.id,version:net.version}):go("control-panel")));
    if(net?.solution)netCard.tools.append(button("查看相机解",()=>inspectSolution(net),false,"solution"));
    const laser=d.laser,pts=laser?.latest;
    add(card("LOLA 激光点",laser?laser.frozen+" 组已冻结":"待核对",
      pts?`最近一组区内控制 ${fmt(pts.control)} · 调参 ${fmt(pts.tune)} · 终检 ${fmt(pts.check)}。仅有留出点不能判定高程精度。`:
      "用于高程约束与留出检查。需在建立控制面前完成分组。",pts?"read":"","laser"),
      button("查看分组",()=>$("dc-laser").click()));
    return out;
  }
  function inspect(run,what,id){
    const task=current.id,epoch=taskEpoch();
    return window.productionUI.showRun(run.id).then(found=>{
      if(epoch!==taskEpoch()||current?.id!==task||$("results-panel").hidden)return;
      if(!found||found.id!==run.id||found.hash!==run.hash)throw Error("运行记录已变化，请返回任务总览，点击「刷新检查」。");
      if(!what)return;
      if("attempt" in run&&(found.attempt??null)!==(run.attempt??null))
        throw Error("该运行已重新执行，请返回任务总览刷新检查。");
      if(id&&found.invalid_steps?.[id])throw Error("成果文件已变化，请查看无效步骤。");
      if((what==="prod-ground-network"||what==="prod-register-network")&&
          (changesPending()||found.revision!==current.revision||found.status!=="succeeded"||
           found.current_revision!=null&&found.current_revision!==current.revision||
           Object.keys(found.invalid_steps||{}).length))
        throw Error("任务版本或相机成果已变化，请刷新检查后再登记。");
      let b;
      if(what==="view"||what==="issues"||what==="delivery"){
        b=Array.from($("prod-results").querySelectorAll("[data-"+what+"]")).find(n=>n.dataset[what]===id);
      }else if(what==="height"){
        b=Array.from($("prod-results").querySelectorAll(".hc-open")).find(n=>n.dataset.step===id);
      }else b=$(what);
      if(!b||b.disabled||b.hidden||!b.isConnected)throw Error("暂不能接续这一操作，请检查步骤状态和运行提示。");
      b.click();
    });
  }

  function hints(row){
    const messages=[];
    if(!row.region)messages.push("研究区不同");
    else if(!row.current)messages.push("历史任务版本");
    if(!row.target_match)messages.push("生产与验收指标版本不同");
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
      else if(!target.coverage_ok)parts.push(target.repeat_coverage==null?"覆盖不足":"达指定次数的覆盖仅 "+fmt(target.repeat_coverage)+"%");
      if(target.gap_ok===false)parts.push("连续支撑缺口超限");
      if(target.largest_support_gap_m2!=null)parts.push("最大支撑缺口 "+fmt(target.largest_support_gap_m2)+" m²");
      if(target.spacing_ok===false)parts.push("格距超限"+(target.spacing_target?"（目标 "+fmt(target.spacing_target)+" m）":""));
    }
    return parts.join(" · ");
  }
  function results(d){
    const out=group("运行与成果",d.lineage.length?"仅追溯本条运行":"按所选路线准备");
    const pinned=d.versions?.product;
    if(pinned){
      const relevant=d.runs.some(r=>r.id===pinned.id&&r.related);
      const row=card("已采用 v"+d.versions.version,pinned.title,pinned.id.slice(0,8)+" · "+
        (d.versions.ready?(relevant?"保留采用的成果和上游版本，精度另行检验。":
          "该成果不在当前路线。可单独查看，下面按所选路线显示。"):d.versions.reason),d.versions.ready?"read":"warn");
      row.tools.append(button("管理采用版本",()=>d.runs.some(r=>r.id===pinned.id)?
        window.productionUI.showRun(pinned.id):go("results-panel"),false,"adopted"));
      out.append(row.block);
    }
    if(!d.lineage.length){
      const kind={catalog:"输入检查",mosaic:"已有正射镶嵌",reference:"参考 DEM 正射",dom:"参考 DEM 与 DOM",dem:"立体 DEM",stereo_dom:"双景立体 DEM 与 DOM"}[route];
      const p=card(kind,"尚未选定运行",d.runs.length?"可在上方选择一条历史运行，单独检查输入、实际覆盖和可用的下游操作。":"首次处理请核对输入和参数。检查通过后，才可开始运行或加入计算队列。");
      if(d.runs.length)p.tools.append(button("查看运行记录",()=>go("results-panel")));
      out.append(p.block);
      if(["dem","stereo_dom"].includes(route)){
        const p=card("多像对与融合","可选路线","本地选对可独立输出各对 DEM。需要融合时，先准备相机，从控制网带入同一版联合平差相机重建。");
        if(route==="dem"&&d.has_region&&d.catalog_count>=2)
          p.tools.append(button("本地批量选对",()=>window.analysisUI.openLocalBatch()));
        if(d.selected_inputs>2&&d.selected_inputs<=64&&d.selected_ids.length===d.selected_inputs)
          p.tools.append(button("准备相机",()=>window.productionUI.prepareWorkflow("camera",d.selected_ids,()=>live()&&currentData===d)));
        p.tools.append(button("选择相机解",()=>go("control-panel")));out.append(p.block);
      }
    }
    for(const run of [...d.lineage].reverse()){
      const risks=hints(run);
      const ok=run.status==="succeeded"&&!run.invalid;
      const evidence=[when(run.created),"任务 v"+run.revision,"步骤 "+run.completed+"/"+run.total];
      if(run.solution)evidence.push("相机 "+run.solution.slice(0,8));
      if(run.ortho_inputs)evidence.push("上游正射 "+run.ortho_inputs+" 景");
      else if(run.inputs)evidence.push(run.inputs+" 景");
      if(run.pairs)evidence.push("成功 "+(run.pairs.succeeded||0)+" 对");
      if(run.targets)evidence.push("目标 v"+run.targets);
      const row=card(run.title,state[run.status]||"待复核",evidence.join(" · "),
         run.active?"active":!ok||risks.length?"warn":"read","run");
      row.block.dataset.run=run.id;
      row.tools.append(button("打开记录",()=>inspect(run)));
      if(risks.length)row.copy.append(node("p",risks.join(" · "),"wf-alert"));
      if(run.order){
        const o=run.order;
        row.copy.append(node("p",orderLine(o)));
        row.tools.append(button(o.successor?"定位下游作业":"定位队列作业",()=>inspectOrder(o),false,"order"));
      }
      if(run.mode==="dom_fusion"&&run.components){
        row.copy.append(node("p","来自 "+(1+(run.sources?.length||0))+" 组正射、"+run.components+
          " 版相机。可在成果中点查来源和复核接缝。"));
      }else if(run.components){
        row.copy.append(node("p","由 "+run.components+" 版相机分别重建，需按版本分组正射。"));
      }
      for(const link of run.sources||[]){
        row.tools.append(button("上游组 "+link.number+" · "+link.id.slice(0,8),()=>inspect(link)));
      }
      if(run.retargeted_inputs?.length)row.copy.append(node("p","按当前目标重新评估融合 DEM。沿用原目标的上游批次 · "+
        run.retargeted_inputs.map(id=>id.slice(0,8)).join("、")));
      if(run.removed_cameras){
        row.copy.append(node("p",run.removed_cameras+" 景相机影像已从本地输入移除，打开记录可逐项恢复。"));
      }else if(run.camera_inputs&&run.current&&run.target_match&&!registering(d,run)){
        const c=run.camera_inputs;
        row.copy.append(node("p","相机影像已加入本地输入 "+c.registered+"/"+c.total+" 景。进入构网前将逐景复核。"));
        row.tools.append(button(c.registered===c.total?"带入控制网":"加入并带入控制网",()=>useCameras(run,false),false,"cameras"));
        if(c.guided)row.tools.append(button("用正射辅助构网",()=>useCameras(run,true),false,"guided"));
      }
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
    const queueSummary=Object.entries(counts).filter(([,n])=>n).map(([k,n])=>(queueLabels[k]||k)+" "+n).join(" · ");
    const q=card("计算队列","本任务",d.queue?queueSummary||"尚未加入作业。":"队列状态待检查。",
      running?"active":counts.blocked||counts.failed?"warn":"","queue");
    q.tools.append(button("查看队列",()=>go("compute-panel")));out.append(q.block);
    out.append(node("p","覆盖率按运行时冻结的范围统计。快速检查核对记录与文件属性，继续处理时复核来源。精度请查看对应检验报告。","wf-footnote"));
    return out;
  }
  function suggestion(d){
    const top=d.lineage[0],issues=d.lineage.find(r=>r.invalid||r.camera_conflict);
    const result=(name,why,text,action)=>({name,why,text,action});
    const net=d.network;
    const networkStep=()=>{
      if(!net?.matches||!net.current)return;
      if(!net.version)return result("核对构网进度","当前这组影像已有构网记录。请查看进度、错误或恢复选项。",
        "打开构网记录",()=>window.controlUI.showRun(net.id));
      if(net.solution)return result(net.solution_state==="succeeded"?"复核相机解并选择像对":"核对平差状态",
        "同组 "+net.count+" 景 · 量测 "+net.version.slice(0,8)+" · 相机解 "+net.solution.slice(0,8)+
        "。请查看收敛、局部支撑和可用相机后再继续。","查看相机解",()=>inspectSolution(net));
      return result(net.components>1?"检查控制网分量":"核对控制点并准备平差",
        net.count+" 景 · "+net.components+" 个分量。先核对薄弱连接、局部支撑及锚景，再选择平差参数。",
        "打开同组控制网",()=>window.controlUI.showVersion({run_id:net.id,version:net.version}));
    };
    if(d.unverified_chain)return result("来源需要复查","部分上游记录或绑定的相机解无法核实。请在原记录中检查后再接续。","查看记录",()=>top?inspect(top):go("results-panel"));
    if(top){
      if(!top.related)return result("当前记录属于其他处理路线",top.title+" · 可在下方单独查看，或重新查找与当前目标相关的运行。","返回当前路线",()=>select("auto"));
      if(top.active)return result("运行正在进行","在运行记录中查看进度、日志和暂停选项。","查看进度",()=>inspect(top));
      if(issues)return result("有步骤需要复查",hints(issues).join(" · "),"核对失效步骤",()=>inspect(issues));
      const retargeted=new Set(d.lineage.flatMap(r=>r.retargeted_inputs||[]));
      if(d.lineage.some(r=>!r.current||!r.target_match&&!(r.mode==="pairs"&&retargeted.has(r.id))))
        return result("正在查看历史方案","任务、研究区或生产与验收指标已有变化。历史数据保留原范围及原目标。","按当前输入规划",()=>select("current"));
      const o=top.order;
      if(o?.manual_review&&o.status==="held")
        return result("复核后再启动"+o.title,"已按接续设置停下。请在队列查看上一步成果后，单独确认这一项。批量启动会跳过它。",
          "定位待复核作业",()=>inspectOrder(o));
      if(o&&o.status!=="succeeded"&&o.status!=="cancelled"){
        const attention=["paused","failed","partial","blocked","interrupted"].includes(o.status);
        return result(o.status==="blocked"?"自动接续待核对":attention?"核对作业恢复方式":"已安排计算作业",
          orderLine(o)+"。"+(attention?o.message+" 请在队列核对可用断点和接续条件。":"可在队列查看进度或调整调度，避免重复提交。"),
          attention?"定位并核对作业":"定位队列作业",()=>inspectOrder(o));
      }
      if(o?.successor&&o.status==="succeeded"&&o.run_id){
        const stage=d.runs.find(r=>r.id===o.run_id);
        if(stage)return result("下一步已完成",o.title+" · "+o.run_id.slice(0,8)+"。可直接查看结果和实际覆盖。","查看"+stage.title,()=>select(o.run_id));
        return result("接续记录暂不可用","已记录的下游运行未在当前任务中找到，请核对队列记录。","定位下游作业",()=>inspectOrder(o));
      }
      if(top.status!=="succeeded")return result(top.status==="partial"?"部分分支完成":"运行尚未完成",
        "查看失败原因和可用断点。多像对可以单独重试失败分支。","查看恢复选项",()=>inspect(top));
      const label=(name,text,b)=>result(name,"用选定运行的冻结成果检查参数，确认后才能执行。",text,()=>inspect(top,b));
      if(top.preparation){
        if(net?.via_camera&&net.matches&&net.current)return networkStep();
        if(top.removed_cameras)return result("核对已移除的相机影像",top.removed_cameras+
          " 景已从本地输入移除。如要使用原组合，请打开记录，定位已移除项并逐景恢复。","打开记录",()=>inspect(top));
        if(registering(d,top))return result("等待后台登记","登记结束后可复核相机并带入控制网。","查看运行",()=>inspect(top));
        const c=top.camera_inputs;
        if(!c)return result("核对相机准备结果","没有找到全组可登记的相机，请核对步骤和输入记录。","查看记录",()=>inspect(top));
        return result("从相机成果准备控制网","与当前勾选对应的 "+c.total+" 景已准备，已加入本地输入 "+c.registered+
          " 景。将逐景复核并带入构网，匹配和平差需另行确认。",c.guided?"用正射辅助构网":c.registered===c.total?"带入控制网":"加入并带入控制网",()=>useCameras(top,c.guided));
      }
      if(top.mode==="pairs"&&top.pairs?.succeeded&&top.pair_mode==="local")
        return result("逐对复核 DEM","本地像对独立重建。若要融合，请先在控制网联合平差，再按同一版相机组对。","查看成果",()=>inspect(top));
      if(top.mode==="pairs"&&top.pairs?.succeeded)return label("按像对复核并融合","准备 DEM 融合","tf-open");
      if(top.mode==="terrain_fusion"){
        const map=top.layers.find(x=>x.id==="merged"),t=map?.target;
        if(t&&(!t.spacing_ok||t.coverage_ok!==true||d.targets.settings?.max_gap_m2!=null&&t.gap_ok!==true))
          return result("先复核纯立体支撑",layerStats(map)+"。请定位薄弱区并补选，或在运行记录中人工复核后手动正射。",
            "定位问题",()=>inspect(top,"issues",map.id));
        if(route==="stereo_dom")return label(top.components?"按相机版本分别正射":"用最终地形重新正射","准备最终正射","dt-ortho");
      }
      if(top.mode==="final_ortho"&&top.other_orthos&&["dom","stereo_dom"].includes(route))
        return result("发现可一起融合的正射","同版地形、同一格网上还有 "+top.other_orthos+
          " 景候选。先勾选要追加的影像，再检查方案。仅处理当前组可直接保留原勾选。",
          "选择跨组正射",()=>inspect(top,"df-join"));
      if((top.mode==="final_ortho"||top.mode==="ortho")&&["dom","stereo_dom"].includes(route))
        return label("检查正射影像并融合","准备 DOM 融合","df-open");
      const demOnly=route==="dem"&&top.mode==="stereo_dom";
      const final=demOnly?top.layers.find(x=>x.kind==="dem"):top.layers.at(-1);
      if(demOnly&&!final)return result("需要核对正式 DEM","未找到有来源的立体地形成果，请查看高程步骤。","查看记录",()=>inspect(top));
      if(final){
        const gap=final.valid!=null&&final.area>final.valid;
        const reason=layerStats(final);
        const t=final.target;
        if(t&&(t.spacing_ok===false||t.coverage_ok!==true||t.gap_ok===false||
               (d.targets?.settings?.max_gap_m2!=null&&t.gap_ok==null))){
          const action=t.spacing_ok===false?(final.kind==="dem"?"请核对 DEM 格距，调整后重新处理。":"请核对正射输出格距，调整后重新处理。"):
            t.coverage_ok==null?"请核对观测来源及重复次数，再决定是否补片。":
            t.gap_ok==null&&d.targets?.settings?.max_gap_m2!=null?"缺少连续支撑缺口统计，请核实计数图。":
            "请结合覆盖次数和缺口定位薄弱区，补选影像或调整处理范围。";
          return result("复核成果与生产目标",reason+"。"+action,"定位问题",()=>inspect(top,"issues",final.id));
        }
        return result(gap?"检查未覆盖区域":"查看已生成的成果",reason+"。精度需另行检验。",gap?"定位缺口":"查看成果",
          ()=>inspect(top,gap?"issues":"view",final.id));
      }
      return result("核对已生成的文件","可从运行记录查看报告、登记成果，或回到处理页准备下一步。","查看记录",()=>inspect(top));
    }
    if(route!=="mosaic"&&isBlank(d))
      return result("选择影像来源","按编号、日期或分辨率检索，也可直接导入本地影像。研究区用于选片和覆盖分析，成图时另选范围。","直接检索影像",window.workbenchView.openSearchForm);
    if(route==="mosaic"&&!d.catalog_count)return result("导入已有正射影像","选择单波段月球正射 GeoTIFF，无需重新准备相机和地形。","导入本地影像",importLocal);
    const p=d.acquisition?.selection,s=p?.stereo;
    const pair=["dem","stereo_dom"].includes(route);
    const selection=p&&!p.stale&&focus!=="current"&&
       (p.targets||null)===(d.targets.settings?d.targets.version:null)&&
       d.selected_ids.length===d.selected_inputs&&d.selected_ids.every(id=>p.input_ids.includes(id));
    if(selection&&((s&&pair)||(!s&&["catalog","reference","dom"].includes(route)))){
      if(p.local_changed)return result("复核方案中的本地文件","上次关联的部分本地输入已变化，请核对配套文件与登记状态。",
        "核对选片方案",()=>s?window.selectionUI.resumeStereo(p.manifest_id):$("prod-smart").click());
      const b=p.batch,need=s?s.primary_missing.length+s.other_missing.length:p.count-p.linked;
      if(need&&p.manifest_errors&&!p.parts?.some(x=>x.missing))
        return result("补齐未生成清单的影像",p.manifest_errors+" 景缺少可确认的产品，已保存的其他清单仍可用。","复核异常景",()=>$("prod-smart").click());
      if(need&&b)return result("核对方案下载批次","方案 v"+p.version+" · "+(s?links(p):"待关联 "+need+" 景")+
        " · "+(batchLabels[b.status]||"待核对")+"。"+(b.status==="completed"?"请核对未关联项，已登记影像复用。":
        ["queued","running"].includes(b.status)?"可查看进度并登记已核验的影像。":"请核对断点及失败项后再继续。"),
        "定位方案批次",()=>inspectBatch(b));
      if(need&&p.manifest_id)return result("核对选片方案的清单","方案 v"+p.version+" · "+
        (s?links(p):"待关联 "+need+" 景")+"。请核对文件和保存目录，下载需另行确认。",
        "定位方案清单",()=>inspectManifest(p));
    }
    if(selection&&s&&pair){
      const ready=!s.pending.length,onlyBackup=!ready&&s.pending.length===s.backup_missing.length;
      return result(ready?"组片已就绪":onlyBackup?"主对已齐，可先准备相机":"核对组片缺项",
        "方案 v"+p.version+" · "+links(p)+"。打开后核对影像和相机，不会自动运行。",
        ready?"继续生产":onlyBackup?"查看主对与备用缺项":"复核组片与缺项",()=>window.selectionUI.resumeStereo(p.manifest_id));
    }
    if(!d.catalog_count&&d.acquisition){
      const batches=downloadProgress(d.acquisition);
      if(batches.running||batches.stopped||batches.completed){
        const guidance=batches.stopped?"核对暂停或失败的批次，可按批次继续或重试。":
          batches.running?"可查看进度，或先登记已核验的影像。":"核对批次的登记状态，仅需补登记未关联的影像。";
        return result("核对下载批次",batches.summary+"。"+guidance,"查看传输批次",window.workbenchView.inspectPending);
      }
      if(d.acquisition.manifests)return result("核对下载清单","已保存 "+d.acquisition.manifests+" 份清单。请核对区域、文件和目标目录。","下载清单",()=>go("manifest-panel"));
      if(d.acquisition.searches)return result("继续选片","可查看历史检索，核对检索条件和已勾选的影像后保存清单。","在线检索",()=>go("online-search-panel"));
    }
    if(!d.catalog_count)return result("准备影像","可以在线选片并保存下载清单，也可直接导入已有的本地影像。","在线检索",()=>go("online-search-panel"));
    if(route==="catalog"&&d.audit){
      const a=d.audit;
      if(["queued","running"].includes(a.status))
        return result("文件审计进行中","已检查 "+a.count+" / "+a.total+" 项。"+
          (a.current?"完成后会更新下一步。":"输入或配置已变，此次结果只适用于之前的选择。"),
          "查看进度",()=>$("audit-open").click());
      if(a.current&&["failed","cancelled","interrupted"].includes(a.status))
        return result("文件审计"+state[a.status],auditReason(a)+" 核对输入后，可在审计窗口恢复为新运行。",
          "查看报告并重试",()=>$("audit-open").click());
    }
    if(!d.selected_inputs||d.known_problem_inputs||d.label_review.non_moon||d.label_review.conflicts)
      return result("核对本地输入",d.selected_inputs?"上次检查发现文件或标签问题，请逐项复核。":"在本地输入中勾选本次要处理的影像。","选择影像",()=>go("input-panel"));
    if(route==="mosaic"&&d.selected_non_ortho)
      return result("核对镶嵌输入","勾选中有 "+d.selected_non_ortho+" 份地形或其他非正射图层。请只勾选用于镶嵌的正射影像或 DOM。","核对本地输入",()=>go("input-panel"));
    if(route==="mosaic"&&d.selected_tiffs!==d.selected_inputs)
      return result("核对镶嵌输入","已勾选 "+d.selected_inputs+" 项，其中 "+d.selected_tiffs+" 项是 TIFF。请只勾选已有正射影像，地形文件单独绑定。","核对本地输入",()=>go("input-panel"));
    if(route==="catalog"&&d.audit?.current&&d.audit.status==="completed")
      return result("已选文件属性审计完成","已核对 "+d.audit.count+" 项。可在本地输入导出勾选清单。内容和科学质量仍待核验。","查看清单",()=>go("input-panel"));
    if(route==="catalog")return result("核对已选文件",d.audit&&!d.audit.current?
      "配置或勾选已改变，请对本次输入重新审计。":"可批量审计文件属性。影像有效性和精度需要另外核验。","打开文件审计",()=>$("audit-open").click());
    if(["reference","dom"].includes(route)&&!d.reference_dem?.preparation_ready&&!d.reference_dem?.metadata_ready)
      return result("绑定参考地形","选择覆盖影像的地形，并核对其高程基准。","导入或检索 DEM",()=>$("prod-local-dem").click());
    if(route==="dem"&&d.selected_inputs>2&&d.selected_ids.length===d.selected_inputs)
      return networkStep()||result("用本地影像批量选对","从勾选的 "+d.selected_inputs+" 景中筛选互补像对，逐对生成 DEM。要融合地形，可先准备相机并联合平差。",
        "推荐与选择像对",()=>window.productionUI.prepareWorkflow("dem",d.selected_ids,()=>live()&&currentData===d));
    if(pair&&d.selected_inputs>64)return result("请分组准备相机","单个控制网最多带入 64 景。请结合重叠和桥接影像调整分组。","本地输入",()=>go("input-panel"));
    if(pair&&d.selected_inputs!==2)return d.selected_inputs>2?
      networkStep()||result("准备多像对相机","带入当前勾选的 "+d.selected_inputs+" 景，先核对相机和辅助数据。完成后可将同组相机带入控制网。","准备相机",
        ()=>window.productionUI.prepareWorkflow("camera",d.selected_ids,()=>live()&&currentData===d)):
      d.catalog_count<2?
      result("还需要另一景影像","请导入同一传感器的另一次观测，或在在线检索中补选。","导入另一景",importLocal):
      result("还需要另一景影像","从全部本地 IMG / CUB 中比较同一传感器的不同观测，核对有效重叠和交会角。","查看立体像对",()=>{
        go("input-panel");$("local-pairs").click();
      });
    if(!d.selected_ids.length)return result("请分批处理","本次勾选影像较多，先在本地输入中调整批次。","本地输入",()=>go("input-panel"));
    if(route==="mosaic")return result("准备已有正射镶嵌","核对 "+d.selected_inputs+" 景正射 TIFF 的单位、覆盖和输出格距。","带入影像处理",
        ()=>window.productionUI.prepareWorkflow("mosaic",d.selected_ids,()=>live()&&currentData===d));
    return result("准备"+d.route_name,"带入本地勾选的 "+d.selected_inputs+" 景。请复核"+(pair?"左右片顺序、":"")+"参数和辅助数据。","带入影像处理",
      ()=>window.productionUI.prepareWorkflow(route==="reference"?"ortho":route,d.selected_ids,()=>live()&&currentData===d));
  }

  function milestones(data){
    const row=node("ol",undefined,"wf-path");
    row.setAttribute("aria-label","生产方案 · "+data.route_name);
    const labels={done:"已完成",active:"进行中",wait:"待准备",record:"有记录",review:"待复核",optional:"可选"};
    for(const step of data.path.stages){
      const item=node("li"),run=data.lineage.find(x=>x.id===step.run);
      const text=run?button(step.name,()=>inspect(run)):node("span",step.name);
      const status=labels[step.state];
      item.dataset.state=step.state;
      item.title=[step.name,status,step.detail,run?"打开对应运行记录":""].filter(Boolean).join(" · ");
      item.append(text,node("small",["active","review"].includes(step.state)?status:step.detail||status));
      row.append(item);
    }
    return row;
  }

  // Page-only waits and approved background registrations have distinct lifetimes.
  let followTimer=0;
  const submissions=new Set();
  function submitting(){
    if(!submissions.has(task))return false;
    note("正在提交接续请求，请稍候。");
    return true;
  }
  async function submitOnce(action){
    if(submitting())return;
    const owner=task;
    submissions.add(owner);
    try{await action();}finally{submissions.delete(owner);}
  }
  function background(data,actions,desc){
    const f=data.follow,h=data.path?.handoff,owner=task,epoch=taskEpoch(),seq=ticket;
    const valid=()=>live()&&task===owner&&currentData===data&&epoch===taskEpoch()&&ticket===seq;
    const request=body=>api("tasks/"+owner+"/workflow-follow","POST",body);
    const submit=body=>submitOnce(async()=>{
      if(!valid())return;
      await request(body);
      if(valid())await load();
    });
    if(f){
      const tag=(f.kind==="camera"?"相机运行 ":"下载批次 ")+f.source_id.slice(0,8);
      const state={waiting:"等待完成",registering:"登记中",stopping:"正在停止",blocked:"需复核",cancelled:"已停止",done:"登记完成"};
      const info=node("p","后台接续 · "+state[f.status]+" · "+tag+" · 版本 "+f.revision+" · "+f.message,
        f.status==="blocked"?"wf-alert":"muted");
      info.setAttribute("role","status");desc.append(info);
      if(f.active){
        const poll=async()=>{
          if(!valid())return;
          try{
            const rec=await request({action:"status"});
            if(!valid())return;
            if(!rec||rec.receipt!==f.receipt||rec.status!==f.status){
              if(changesPending()){note("后台接续状态已变化，请保存后刷新检查。");return;}
              let catalogError;
              if(rec&&!rec.active)try{await loadCatalog();}catch(e){catalogError=e;}
              const reload=ticket+1;
              if(valid())await load();
              if(catalogError&&live()&&task===owner&&epoch===taskEpoch()&&ticket===reload&&currentData)
                note("后台状态已更新，本地输入列表刷新失败。"+catalogError.message,true);
              return;
            }
            info.textContent="后台接续 · "+state[f.status]+" · "+tag+" · 版本 "+f.revision+" · "+rec.message;
          }catch(e){
            if(!valid())return;
            info.textContent=tag+" · 暂时无法确认后台状态，正在重查。";
          }
          if(valid())followTimer=setTimeout(poll,5000);
        };
        followTimer=setTimeout(poll,5000);
        if(f.status!=="stopping")actions.append(button("停止后台接续",()=>{
          if(confirm("停止 "+tag+" 的后台登记？原下载或计算继续，已登记的文件保留。"))
            return submit({action:"cancel",receipt:f.receipt});
        },false,"follow-stop"));
        return true;
      }
      if(f.status==="blocked"){
        actions.append(button(f.kind==="camera"?"核对原运行":"核对原批次",()=>f.kind==="camera"?
          window.productionUI.showRun(f.source_id):inspectBatch({id:f.source_id}),false,"follow-source"));
      }
      actions.append(button("收起记录",()=>submit({action:"dismiss",receipt:f.receipt}),false,"follow-dismiss"));
    }
    if(!h||focus==="current"||data.route!==data.goal_route)return false;
    if(h.kind==="camera"&&adding(data,h.id))return false;
    const retry=f?.status==="blocked"&&f.signature===h.key;
    if(!h.pending&&!retry)return false;
    const start=button(retry?"重新核验并登记":"退出后也登记",()=>{
      if(!valid()||changesPending())throw Error("任务有变动，请保存后刷新。");
      if(submitting())return;
      if(waiting){note("请先停止本页等待，再改用后台接续。");return;}
      const tag=(h.kind==="camera"?"相机运行 ":"下载批次 ")+h.id.slice(0,8);
      if(confirm(tag+" · 当前版本 "+data.revision+" · "+h.count+" 景。允许完成后在后台核验并登记一次？"+
        "切页或退出仍会执行，可在任务总览停止。保留勾选，不自动下载、匹配或生产。"))
        return submit({action:"start",key:h.key,focus,confirm:true,prior:f?.receipt??null});
    },false,"follow-persist");
    actions.append(start);
    return retry;
  }

  // A page-only watch never survives navigation or reload.
  function continuation(data,actions,desc){
    const h=data.path.handoff;
    if(!h||focus==="current"||(!h.pending&&h.kind==="camera"))return;
    const camera=h.kind==="camera",tag=h.id.slice(0,8);
    const label=h.pending?(camera?"完成后带入控制网":"完成后登记并复核"):"登记并复核方案";
    const start=button(label,async()=>{
      if(submitting())return;
      if(waiting){stopWatching();start.textContent=label;note("已取消本页接续。原批次或运行不受影响。");return;}
      if(changesPending()||currentData!==data)throw Error("任务有变动，请保存后刷新。");
      const what=camera?"登记并带入控制网，匹配和平差需另行确认":"仅登记该批次已核验的影像组，并打开原方案复核，保留本地勾选";
      const wait=h.pending?"完成后接续一次。留在本页等待，切页或刷新会停止等待。":"";
      if(!confirm((camera?"相机运行 ":"下载批次 ")+tag+" · 方案 "+h.count+" 景。"+wait+what+"。继续吗？"))return;
      const seq=ticket,owner=task,epoch=taskEpoch(),session=++watchSerial;
      const sameTask=()=>live()&&owner===task&&epoch===taskEpoch();
      const valid=()=>sameTask()&&ticket===seq&&currentData===data&&session===watchSerial;
      const goNext=async()=>{
        if(!valid()||!waiting)return;
        if(changesPending()||current.revision!==data.revision)throw Error("任务已改变，请保存后刷新。");
        const fresh=await api("tasks/"+owner+"/workflow-board","POST",{route,focus});
        if(!valid()||!waiting)return;
        const next=fresh.path.handoff;
        if(camera&&fresh.lineage[0]?.id===h.id&&fresh.lineage[0].removed_cameras)
          throw Error("有相机影像已移除，已停止接续。请在原运行中核对已移除项。");
        if(fresh.follow?.active||fresh.follow?.receipt!==data.follow?.receipt)
          throw Error("后台接续已变化，请刷新检查登记进度。");
        if(fresh.task_id!==owner||!next||next.key!==h.key||changesPending()||current.revision!==fresh.revision)
          throw Error("输入、方案或运行状态已变化，已停止接续。请刷新检查原记录。");
        if(next.pending||camera&&adding(fresh,h.id)){
          note((camera?"相机准备":"下载批次")+" "+tag+" 尚在进行。完成后仅接续一次，离开本页会停止等待。");
          watchTimer=setTimeout(()=>goNext().catch(failed),10000);
          return;
        }
        clearTimeout(watchTimer);watchTimer=0;waiting=false;start.disabled=true;
        if(camera){
          const run=fresh.lineage[0];
          return inspect(run,run.camera_inputs.guided?"prod-ground-network":"prod-register-network").catch(e=>{
            if(current?.id===owner&&epoch===taskEpoch()&&!$("results-panel").hidden)fail(e);
          });
        }
        return submitOnce(registerBatch);
      };
      const registerBatch=async()=>{
        note("正在核验批次并登记影像。");
        const result=await api("tasks/"+owner+"/workflow-register","POST",{key:h.key});
        if(!valid()||changesPending())return;
        let catalogError;
        try{await loadCatalog();}catch(e){catalogError=e;}
        if(!valid()||changesPending())return;
        const reload=ticket+1;
        await load();
        if(!sameTask()||ticket!==reload||changesPending())return;
        const receipt="登记完成，方案已关联 "+result.linked+" 景，仍需核对 "+result.remaining+" 景。";
        if(!currentData)return note(receipt+el("hint").textContent,true);
        if(catalogError)return note(receipt+"本地输入列表刷新失败。"+catalogError.message,true);
        const plan=data.acquisition?.selection,latest=currentData.acquisition?.selection;
        // A split plan now points to the next missing part. Reopen only the
        // same plan, using the manifest that actually finished.
        if(!plan||!latest||latest.version!==plan.version||latest.search_id!==plan.search_id||
           latest.stale||plan.manifest_id!==result.manifest||
           latest.manifest_id!==result.manifest&&!latest.parts?.some(p=>p.id===result.manifest))
          return note(receipt+"当前方案已变化，请重新核对。",true);
        note(receipt,!!result.remaining);
        await window.selectionUI.resumeRegistered(result.manifest,result.stereo);
      };
      const failed=e=>{
        if(!valid())return;
        stopWatching();start.disabled=false;start.textContent=label;
        note("接续已停止 · "+e.message,true);
      };
      waiting=true;start.textContent="停止等待";
      try{await goNext();}catch(e){failed(e);}
    },false,"follow");
    if(h.pending)desc.append(node("p",camera&&adding(data,h.id)?
      "相机成果自动加入本地输入。留在本页等待可接着带入控制网，离开后仍会自动加入。":
      "本页等待可直接进入下一步。需要切页或关窗时，请选「退出后也登记」，之后回总览复核。","muted"));
    actions.append(start);
  }

  function productionGroups(data){
    if(!["dem","stereo_dom"].includes(route))return [];
    const selection=data.acquisition?.selection,panels=[];
    try{
      const groups=window.pairBatchUI?.progress(selection,data.runs)||[];
      if(groups.length){
        const panel=node("details",undefined,"wf-groups");
        const counts=key=>groups.filter(g=>g.status===key).length;
        const action=counts("waiting")+counts("missing")+counts("changed")+counts("check");
        const states={waiting:"未开始多对重建",missing:"待补影像",active:"运行中",check:"需复查",
          done:"已重建",merged:"已合并",partial:"部分合并",changed:"分组有变化"};
        panel.open=groups.length<=4&&action>0;
        panel.append(node("summary","选片 v"+selection.version+" · "+groups.length+" 个生产组 · "+
          (counts("waiting")+counts("missing"))+" 未开始 · "+counts("merged")+" 已合并 · "+(counts("check")+counts("changed"))+" 需复查"));
        panel.append(node("p","按每组最近的同版主对记录统计。合并只计实际选入的分支，未启用备用对不计入分母。运行成功后仍需核查质量。","wf-footnote"));
        const list=node("div",undefined,"wf-group-list");
        for(const g of groups){
          const line=node("div",undefined,"wf-layer"),label=node("div"),tools=node("div",undefined,"wf-actions");
          const notes=[g.main+" 主对",g.backup+" 备用"];
          if(g.missing)notes.push("缺主对或连接景 "+g.missing+" 景");
          if(g.missingSpare)notes.push("缺备用 "+g.missingSpare+" 景");
          if(g.attempts>1)notes.push("共 "+g.attempts+" 次运行");
          if(g.differentBackups)notes.push("备用对或门槛已更改");
          if(g.merge)notes.push("最近融合采用 "+g.taken+"/"+g.count+" 对");
          label.append(node("strong","第 "+g.number+" 组 · "+states[g.status]),node("p",notes.join(" · ")));
          if(g.run){
            const ref={id:g.run.id,hash:g.run.group.hash};
            tools.append(button("查看运行",()=>inspect(ref)));
            if(g.count&&!g.run.active&&g.status!=="merged")tools.append(button("选择融合像对",()=>inspect(ref,"tf-open")));
          }
          if(g.merge)tools.append(button("查看融合",()=>inspect(g.merge)));
          if(!g.run||g.status==="changed")tools.append(button(g.missing?"核对缺片":"查看本组",
            ()=>window.selectionUI.resumeGroup(selection.version,g.number)));
          line.append(label,tools);list.append(line);
        }
        panel.append(list);panels.push(panel);
      }
    }catch(e){panels.push(node("p","请复核已应用方案。"+e.message,"wf-alert"));}
    const runs=data.runs.filter(r=>r.group);
    if(!runs.length)return panels;
    const wrapper=node("details",undefined,"wf-groups");
    const liveCount=runs.filter(r=>r.active).length;
    const failed=runs.filter(r=>r.group.counts.failed||r.status==="failed"||r.status==="interrupted").length;
    const joined=new Map();
    for(const run of data.runs)for(const id of run.parents||[]){
      if(!joined.has(id))joined.set(id,[]);
      joined.get(id).push(run);
    }
    wrapper.append(node("summary","多像对生产记录 · "+runs.length+" 次 · "+liveCount+" 运行中 · "+failed+" 需复查"));
    wrapper.append(node("p","含历史运行。按冻结记录列出进度，同一组重算会单列。检查融合方案时再核对输入与成果。","wf-footnote"));
    const list=node("div",undefined,"wf-group-list");
    for(const r of runs){
      const g=r.group,c=g.counts,ref={id:r.id,hash:g.hash};
      const meta=[when(r.created),r.id.slice(0,8),state[r.status]||r.status,g.completed+"/"+g.total+" 步"];
      const label=node("div"),line=node("div",undefined,"wf-layer"),tools=node("div",undefined,"wf-actions");
      const done=c.succeeded||0;
      const text=[g.scene_count+" 景",done+"/"+g.pair_count+" 对完成",g.spacing+" m","相机 "+g.solution.slice(0,8)];
      if(g.backup_count)text.push("含备用 "+g.backup_count+" 对，待命 "+(c.standby||0)+" 对");
      text.push(g.blocks.length?g.blocks.slice(0,3).join("、")+" 共 "+g.blocks.length+" 块":"整区");
      if(g.compared)text.push("曾对照选片 v"+g.compared);
      if(g.targets)text.push("目标 v"+g.targets);
      label.append(node("strong",meta.join(" · ")),node("p",text.join(" · ")));
      if(g.same_camera)label.append(node("p","与当前版本的其他运行共用 "+g.same_camera+" 景同版相机，合并时复核原件。","muted"));
      if(g.review_camera)label.append(node("p",g.review_camera+" 景在其他运行有不同输入或改正版本。跨组合并时同一条带只能选一版。","wf-alert"));
      if(!r.current||g.targets!==(data.targets.settings?data.targets.version:null))
        label.append(node("p","任务或目标版本已变化，请核对范围和指标。","wf-alert"));
      if(g.problem)label.append(node("p",g.problem,"wf-alert"));
      tools.append(button("查看记录",()=>inspect(ref)));
      if(!r.active&&r.current&&done)tools.append(button("选择融合像对",()=>inspect(ref,"tf-open")));
      const merged=joined.get(r.id)||[];
      if(merged.length){
        const last=merged[0];
        label.append(node("p","关联融合 "+merged.length+" 次 · 最近"+(state[last.status]||last.status)+
          (last.pure!=null?" · 纯立体覆盖 "+fmt(last.pure)+"%":"")));
        tools.append(button("查看最近融合",()=>inspect(last)));
      }
      line.append(label,tools);list.append(line);
    }
    wrapper.append(list);
    return [...panels,wrapper];
  }

  function isBlank(data){
    const a=data.acquisition;
    return !data.has_region&&!data.catalog_count&&!data.runs.length&&!data.audit&&
      !data.reference_dem?.configured&&!data.network?.total&&!data.laser?.count&&!data.follow?.active&&
      a&&!a.searches&&!a.manifests&&!a.selection&&!Object.values(a.transfers||{}).some(Boolean);
  }
  let expandedChecks=false;
  function render(data){
    const blank=isBlank(data);
    const head=node("div",undefined,"wf-next"),desc=node("div"),actions=node("div",undefined,"wf-actions");
    const preview=data.goal_route!==route;
    const resume=!preview&&focus==="auto"&&window.workbenchView.continuation(data);
    const held=data.queue?.held;
    const showQueue=held&&resume?.id==="compute-panel"&&!resume.previous&&!data.lineage.length&&
      !data.follow?.active&&!data.path?.handoff;
    const next=showQueue?
      {name:"核对待启动作业",why:`计算队列中有 ${held} 项等待确认。请核对作业和资源，再决定是否启动。`,
        text:"查看计算队列",action:()=>go("compute-panel")}:suggestion(data);
    el("basis").hidden=false;
    el("restore").hidden=!preview;
    el("focus-label").hidden=!data.runs.length;
    el("basis-note").textContent=(preview?"仅预览，任务类型未改变。":"切换路线仅影响此页建议。")+
      (data.lineage.length?"依据运行 "+data.lineage[0].id.slice(0,7)+" 及其来源。":"依据当前任务输入和设置。");
    desc.append(node("h3",(preview?"预览建议 · ":"下一步 · ")+next.name),node("p",next.why));
    const chooseSource=blank&&route!=="mosaic"&&!showQueue;
    if(chooseSource)actions.append(button("按区域查找",editRegion,false,"region"));
    if(!data.lineage.length){
      if(!data.catalog_count){
        if(next.action!==importLocal)actions.append(button("导入本地影像",importLocal,false,"import"));
      }else if(route!=="catalog")actions.append(button("处理设置",()=>go("production-panel")));
    }
    const sameBatch=resume?.id==="transfer-panel"&&next.action===window.workbenchView.inspectPending;
    const sameSource=chooseSource&&["input-panel","online-search-panel","study-panel"].includes(resume?.id);
    if(resume&&!sameBatch&&!showQueue&&!sameSource){
      const reason=resume.id==="compute-panel"&&held?held+" 项等待确认":resume.reason;
      desc.append(node("p",resume.label+" · "+reason,"muted"));
      actions.append(button("继续上次工作 · "+resume.label,resume.action,false,"resume"));
    }
    const occupied=background(data,actions,desc);
    if(!occupied&&!preview&&data.path)continuation(data,actions,desc);
    actions.append(button(sameBatch?"继续上次工作 · 传输批次":next.text,next.action,true,"next"));
    head.append(desc,actions);
    const layout=node("div",undefined,"wf-grid"),left=evidence(data),right=results(data);
    if(data.lineage.length)layout.append(right,left);else layout.append(left,right);
    let checks=layout;
    if(blank&&data.queue&&!Object.values(data.queue).some(Boolean)&&!data.warnings.length){
      checks=node("details",undefined,"wf-reference wf-checks");
      checks.append(node("summary","输入、处理与队列详情"),layout);
      checks.open=expandedChecks;
      checks.ontoggle=()=>{if(currentData===data)expandedChecks=checks.open;};
    }
    const details=node("details",undefined,"wf-reference");
    details.append(node("summary","参考步骤与所需工具 · "+data.route_name));
    const labels=Object.fromEntries(data.nodes.map(row=>[row.id,row.label]));
    for(const step of data.nodes){
      const p=node("p");
      p.append(node("strong",step.label),document.createTextNode("　"+
        [step.tool?step.tool+" · "+({missing:"未找到",checked:"已验证启动",unchecked:"启动待验证"}[step.tool_status]||"待检查"):"",step.dependencies.length?"前置 · "+step.dependencies.map(key=>labels[key]).join("、"):""].filter(Boolean).join(" · ")));
      details.append(p);
    }
    details.append(node("p","这里列出参考依赖。实际步骤会随输入等级、相机改正方式和选择的生产与验收指标而变化。"));
    if(data.nodes.some(n=>n.tool))details.append(button("检查基础配置",()=>$("environment").click()));
    root.replaceChildren(head,...(data.path?.stages.length?[milestones(data)]:[]),...productionGroups(data),checks,details);
  }
  function revisionNotice(revision){
    root.replaceChildren();
    if(dirty){
      note("任务存在未保存的修改，请先保存再检查规划。");
      root.append(button("保存任务并检查",()=>saveTask(),true));
    }else{
      note("当前打开的是版本 "+current.revision+"，任务已更新至版本 "+revision+"。请刷新后检查。",true);
      root.append(button("加载最新版本并检查",async()=>{
        const owner=task;
        if(dirty||saving)return load();
        const loaded=await openTask(owner,{ifClean:true});
        if(loaded===false&&live())return load();
        if(current?.id===owner&&!dirty)go("workflow-panel");
      },true,"refresh"));
    }
    $("workflow-plan").disabled=false;
  }
  async function load(){
    if(!live())return;
    clearTimeout(followTimer);
    stopWatching();
    const seq=++ticket,owner=task;
    const fields=[el("route"),el("focus"),$("workflow-plan")];
    const activeField=document.activeElement,activity=window.workbenchView.activity;
    const restore=activeField===el("restore")?el("route"):fields.includes(activeField)?activeField:null;
    currentData=null;root.replaceChildren();
    el("version").textContent="任务类型 · "+goals[current.goal]+"　版本 "+current.revision;
    el("basis").hidden=true;
    for(const b of fields)b.disabled=!dirty||b!==$("workflow-plan");
    if(dirty)return revisionNotice();
    const body={focus:focus==="current"?null:focus};
    if(route)body.route=route;
    note("正在核对本地输入、已保存版本和运行记录…");
    try{
      const d=await api("tasks/"+owner+"/workflow-board","POST",body);
      if(seq!==ticket||!live())return;
      if(d.task_id!==owner)throw Error("总览与当前任务不符，请刷新检查。");
      if(d.revision!==current.revision||dirty)return revisionNotice(d.revision);
      route=d.route;currentData=d;
      el("route").replaceChildren(...Object.entries(d.routes).map(([id,name])=>new Option(name,id)));
      el("route").value=route;
      el("focus").replaceChildren(new Option(d.versions?.product?"自动选择 · 优先采用版本及其来源":"自动选择 · 当前任务版本的相关运行","auto"),
        new Option("从当前勾选开始","current"),...d.runs.map(r=>new Option(when(r.created)+" · "+r.title+
          " · "+(state[r.status]||"待复核")+" · "+r.id.slice(0,7)+(r.product_version?" · 已采用 v"+r.product_version:"")+(r.current?"":" · 历史 v"+r.revision),r.id)));
      el("focus").value=focus;
      note(d.warnings.join("。"),!!d.warnings.length);
      render(d);
    }catch(err){
      if(seq!==ticket||!live())return;
      note(err.message,true);
      if(focus!=="current")root.append(button("按当前勾选重新检查",()=>select("current")));
    }finally{
      if(seq===ticket&&live()){
        for(const b of fields)b.disabled=false;
        // 暂时禁用选项会使 WebKit 焦点回到页面。只在用户未继续操作时还原。
        if(restore&&activity===window.workbenchView.activity&&document.activeElement===document.body)
          restore.focus({preventScroll:true});
      }
    }
  }
  function select(value){focus=value;panel.scrollTop=0;return load();}
  el("route").onchange=()=>{clearIntent();route=el("route").value;select("auto");};
  el("restore").onclick=()=>{clearIntent();route=null;select("auto");};
  el("focus").onchange=()=>select(el("focus").value);
  $("workflow-plan").onclick=load;
  for(const id of ["targets-dialog","environment-dialog","audit-dialog"])$(id).addEventListener("close",()=>{if(live())load();});
  function close(){clearTimeout(followTimer);stopWatching();active=false;currentData=null;ticket++;}
  function reset(){
    close();clearIntent();route=null;task=null;focus="auto";expandedChecks=false;
    el("route").replaceChildren();el("focus").replaceChildren();
    root.replaceChildren();note();
  }
  function open(){
    if(task!==current.id)reset();
    clearIntent();
    active=true;task=current.id;panel.scrollTop=0;
    load();
  }
  function saved(){
    if(regionIntent?.task===current.id&&regionIntent.goal===current.goal){
      route=regionIntent.route;
      resumeRoute.textContent="已保存区域，继续"+regionIntent.label;
      resumeRoute.hidden=dirty||!current.region;
    }else{clearIntent();route=null;}
    focus="auto";if(live())load();
  }
  window.workflowUI={open,close,reset,saved,clearIntent,auditUpdated};
})();

