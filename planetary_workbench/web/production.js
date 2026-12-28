"use strict";
(() => {
  const el = name => $("prod-" + name);
  const help = {
    calibrate: "ShadowCam 原始 CUB 和 NAC EDR IMG 定标为辐亮度，NAC 同时做回波校正。已定标的 NAC CDR IMG 只转换并核对 I/F。",
    camera: "原始影像会先定标。已有相机表将直接复用，随后用 ISIS 核对整景采样网格。",
    geometry: "按相机模型投到半径 1,737,400 米的月球球体，未消除地形起伏造成的位移。",
    ortho: "用任务绑定的参考 DEM 消除地形位移，每景单独输出正射影像。",
    dem: "选择同一仪器系列的两次观测。按左、右片顺序生成点云、DEM 与交会误差图。",
    dom: "按参考 DEM 逐景正射，生成 DOM 和有效影像计数图。",
    stereo_dom: "用两次不同观测生成 DEM，随后按新地形正射和镶嵌。",
    mosaic: "直接使用已正射的单波段月球 GeoTIFF，对齐网格并统计重叠。不自动调整亮度。"
  };
  const states = {queued:"等待启动", running:"运行中", paused:"已暂停", interrupted:"进程中断",
    cancelled:"已取消", partial:"部分完成", failed:"运行失败", succeeded:"运行完成"};
  const active = s => s === "running" || s === "queued";
  const bytes = n => n >= 1024**3 ? (n/1024**3).toFixed(2)+" GiB" :
    n >= 1024**2 ? (n/1024**2).toFixed(1)+" MiB" : n >= 1024 ? (n/1024).toFixed(1)+" KiB" : n+" B";
  const basename = p => p.split("/").pop();
  const fmt = n => Number.isFinite(n)?n.toLocaleString("zh-CN", {maximumFractionDigits:4}):"—";
  const url = () => `tasks/${current.id}/production`;
  const mode = () => el("mode").value;
  const isPair = () => ["dem","stereo_dom"].includes(mode());
  const button = (label, click) => {
    const b=node("button",label); b.type="button"; b.addEventListener("click",click); return b;
  };
  let generation=0, inputTicket=0, historyTicket=0, runView=0, planTicket=0, timer=null;
  let entries=[], chosen=[], loaded=false, checked=null, last=null, starting=false, checking=false;
  let availablePage=0,rasterCheck=null;
  const pageSize=40;
  let draft=null, reportedRun=null, needsReview=false,slotBusy=false;
  const drafts=new Map(), duplicateNames=new Set();
  const tuning={dark:"lronaccal.darkfiletype",delta:"lronacecho.delta",rows:"lronacecho.smoothingrows",bias:"shadowcamcal.biasavgtype"};
  const fields=["zone","size-m","map-m","mode","res","dem-res","ref-sun","ref-trace","blend","matching","crop-mode","margin","filter",...Object.keys(tuning)];
  const confirmations=["cal","ortho","spice"];
  const multi=()=>mode()==="dem"&&Array.isArray(draft?.solution?.batch);
  const group=()=>multi()?"multi":mode()==="mosaic"?"mosaic":isPair()?"pair":"images";
  const limit=()=>multi()?64:isPair()?2:240;
  const batchSize=()=>el("batch-size").validity?.badInput?NaN:Number(el("batch-size").value||12);
  function updateBatches(){
    const size=batchSize(), candidates=entries.filter(i=>selectable(i)&&i.selected).length;
    const offer=candidates>12&&candidates<=limit()&&candidates!==chosen.length;
    el("batches").hidden=isPair()||(!offer&&chosen.length<2);
    el("batch-load").hidden=!offer;
    el("batch-load").textContent="分批载入 "+candidates+" 景";
    el("batch-size").parentElement.hidden=el("batch-size").disabled=mode()==="mosaic";
    el("batch-note").textContent=mode()==="mosaic"?"统一按 512 × 512 像元分块镶嵌":
      !Number.isInteger(size)||size<1||size>12?"每批请填 1–12 景":
      chosen.length?(el("batch-size").value?"":"默认每批 12 景，")+"按当前顺序处理 "+Math.ceil(chosen.length/size)+" 批"+(mode()==="dom"?"，最后统一镶嵌":""):"";
  }
  const fileKey=i=>JSON.stringify([i.id,i.path,i.size,i.mtime_ns]);
  const label=i=>duplicateNames.has(basename(i.path))?
    basename(i.path)+" · "+(i.path.slice(0,i.path.lastIndexOf("/"))||"/"):basename(i.path);
  const images=new Set();
  const pendingControls=new Map();
  const runPhase=run=>active(run.status)&&run.request==="pause"?"已请求暂停":
    active(run.status)&&run.request==="cancel"?"正在取消":states[run.status]||"待核对";
  let historyOptions="",heightMenu="",drawnHeightMenu="",watchingRuns=false,historyLoadError=false,inputLoadError=false;
  const networkBox=node("div"),networkInfo=node("p",undefined,"prod-note");
  networkBox.id="prod-network"; networkBox.hidden=true;
  networkBox.append(networkInfo,button("解除控制网绑定",()=>{
    detachNetwork();
    applyMode();markDraft();
    feedback("已解除控制网绑定，已恢复之前的平差和匹配范围设置。");
  }));
  el("crop").prepend(networkBox);

  const solutionBox=node("div",undefined,"notice"),solutionInfo=node("p");
  solutionBox.id="prod-solution";solutionBox.hidden=true;
  solutionBox.append(solutionInfo,button("解除相机绑定",()=>{
    const grouping=multi();
    if(grouping&&draft.solution.batch.length&&!confirm("解除版本绑定将清空本次像对分组，已有运行保留。继续吗？"))return;
    detachSolution();applyMode();markDraft();feedback(grouping?"已解除多像对绑定，请重新选择输入。":"已切回本地原件，请重新检查处理方案。");
  }));
  el("crop").before(solutionBox);
  function detachSolution(){
    if(!draft?.solution)return;
    if(multi()){
      chosen=[];draft.files=[];delete draft.orders.multi;
      el("crop-mode").value=draft.solution.previousScope||"auto";
    }
    el("bundle").checked=draft.solution.previousBundle;
    delete draft.solution;invalidate("已解除改正相机绑定");
  }
  function detachNetwork() {
    if (!draft?.network) return;
    el("bundle").checked=draft.network.previous.bundle;
    el("crop-mode").value=draft.network.previous.scope;
    el("trial").checked=!!draft.network.previous.trial;
    delete draft.network;
    showCropFields();
    invalidate("已解除控制网绑定");
  }
  function showNetwork() {
    const binding=draft?.network;
    networkBox.hidden=!binding;
    el("crop-mode").disabled=!!binding||multi();
    el("bundle").disabled=!!binding||!!draft?.solution;
    el("adjust").hidden=!isPair()||!!draft?.solution||!!binding;
    el("adjust-note").hidden=el("adjust").hidden;
    el("range-field").hidden=!!binding;
    el("adjust-note").textContent=!el("bundle").checked?"勾选平差后自动找同名点，无需先建控制网。":trying()?
      "各试窗独立平差，正式处理时按正式范围重算。":
      "自动找同名点，改正两景相对位置。绝对精度仍需检核。";
    el("mode").querySelector('option[value="dem"]').textContent=multi()?"多像对立体 DEM":"双景立体 DEM";
    el("tune").hidden=mode()==="mosaic"||!!binding||!!draft?.solution;
    solutionBox.hidden=!draft?.solution;
    if(draft?.solution){
      el("bundle").checked=false;
      solutionInfo.textContent="联合平差相机 "+draft.solution.ref.id.slice(0,8)+
        (trying()?" · 试匹配沿用此版本，不再平差。":" · 使用改正副本，跳过重复平差。");
      if(draft.solution.change)solutionInfo.textContent+=" 从运行 "+draft.solution.change.source.slice(0,8)+" 换版，需另建正式运行。";
    }
    if (!binding) return;
    const {run_id,version}=binding.ref;
    networkInfo.textContent=`控制网 ${run_id.slice(0,8)} · 版本 ${version.slice(0,8)}。先用该版同名点做全幅双景平差，再密集匹配。绑定期间不能试匹配。`;
    networkInfo.title=run_id+" / "+version;
  }

  function feedback(message, error=false, history=false) {
    if(history)historyLoadError=false;
    else inputLoadError=false;
    const area=el(history?"message":"hint");
    area.textContent=message; area.classList.toggle("error",error);
    if(error&&!history&&chosen.length){
      const suspects=chosen.filter(item=>String(message).includes(basename(item.path)));
      const match=suspects.length===1?suspects[0]:chosen.length===1?chosen[0]:null;
      if(match){
        const tid=current.id;
        const detail=button("查看输入详情",async()=>{
          const active=beginProductRead();
          detail.disabled=true;
          try{
            const record=await api("tasks/"+tid+"/products/"+match.id);
            if(active()&&detail.isConnected)showProduct(record);
          }catch(err){if(active()&&detail.isConnected)fail(err);}
          finally{detail.disabled=false;}
        });
        area.append(" ",detail);
      }else area.append(" ",button("核对本地输入",()=>window.workbenchView.show("input-panel")));
    }
  }
  const tileBox=node("div"),tileBar=node("div",undefined,"prod-line"),tileState=node("span",undefined,"prod-note");
  const tilePreview=node("div"),tileSuggest=button("预览分块",previewTiles);
  const tilePolicy=node("select");
  tilePolicy.id="prod-tile-policy";
  tilePolicy.setAttribute("aria-label","生产分块方式");
  for(const edge of [0,128,256,512,1024,2048,4096,8192]){
    const option=node("option",edge?"固定边长 "+edge+" 像元":"自动跟随有效区分区");
    option.value=String(edge);tilePolicy.append(option);
  }
  tilePolicy.addEventListener("change",()=>{
    const edge=+tilePolicy.value;
    draft.followPartition=!edge;
    draft.tileChoice=edge?{key:tileKey(),edge,fixed:true}:null;
    invalidate();markDraft();
  });
  tileBox.id="prod-tile-settings";
  tilePreview.setAttribute("aria-live","polite");
  tileSuggest.id="prod-tile-suggest";
  tileBar.append(tileSuggest,tilePolicy,tileState);
  tileBox.append(tileBar,tilePreview);
  const scopeBox=node("div",undefined,"prod-line"),scopeInfo=node("span",undefined,"prod-warning");
  scopeBox.id="prod-partition-scope";
  const scopeReset=button("恢复全研究区",()=>{
    if(starting||checking||!draft.partitionScope||!confirm("改为全研究区生产？输入和已完成的局部成果保留。"))return;
    delete draft.partitionScope;invalidate("已恢复全研究区");applyMode();markDraft();
  });
  const scopeName=s=>s.tile_ids.length+" 块 · "+s.tile_ids.slice(0,4).join("、")+(s.tile_ids.length>4?" 等":"");
  function usePartition(scope){
    if(dirty||saving||!current?.region)throw Error("请先保存研究区并按保存的范围核对分区。");
    if(starting||checking||!draft||!loaded||draft.disk.loading)throw Error("生产设置正忙，请稍后再带入分区。");
    if(!confirm("仅生产所选 "+scopeName(scope)+" 与研究区的交集？分区将随本任务的处理草稿保留，直到恢复全研究区。输入影像保持不变，不会自动下载或开始计算。"))return;
    draft.partitionScope=JSON.parse(JSON.stringify(scope));
    invalidate("已更新生产范围");applyMode();markDraft();
    window.workbenchView.show("production-panel");
    scopeBox.scrollIntoView({block:"nearest"});
  }
  const scopeUse=button("使用有效区选块",()=>{
    try{
      const scope=window.partitionUI?.productionScope();
      if(!scope)throw Error("请先在「在线检索 → 有效区分析」预览分区并选块。");
      usePartition(scope);
    }catch(e){feedback(e.message,true);}
  });
  scopeReset.id="prod-scope-clear";scopeUse.id="prod-scope-use";
  scopeBox.append(scopeInfo,scopeUse,scopeReset);
  el("tiling-field").before(scopeBox);
  el("grid-help").before(tileBox);
  let tileTicket=0;
  const tileKey=()=>JSON.stringify([current?.id,current?.revision,draft?.partitionScope,mode(),el("res").value,
    mode()==="stereo_dom"&&el("dem-res").value,
    ...(["dom","ortho"].includes(mode())?[el("ref-sun").value,el("ref-trace").value]:[])]);
  const tileEdge=()=>draft?.tileChoice?.edge||8192;
  function updateTiles(){
    ++tileTicket;
    const scope=draft?.partitionScope;
    const projecting=!["calibrate","camera"].includes(mode());
    scopeReset.hidden=!scope;
    scopeUse.hidden=!window.partitionUI?.productionScope();
    scopeBox.hidden=!scope&&scopeUse.hidden;
    scopeInfo.textContent=scope?(projecting?"仅生产所选 ":"保留选块 · ")+scopeName(scope)+
      (projecting?"。覆盖仅按选区计算。":"。定标和相机准备处理整景，选择成图目标后按选区裁切。"):"当前为全研究区";
    scopeInfo.title=scope?.tile_ids.join("、")||"";
    tilePreview.replaceChildren();
    tileSuggest.disabled=false;
    tileBox.hidden=["calibrate","camera","mosaic"].includes(mode());
    if(draft?.tileChoice&&!draft.tileChoice.fixed&&draft.tileChoice.key!==tileKey()){
      delete draft.tileChoice;
      if(!draft.followPartition){
        el("tiling").checked=false;
        tilePreview.append(node("p","网格已变化，原分块建议已取消。请重新换算。","prod-warning"));
      }
    }
    tilePolicy.hidden=!el("tiling").checked;
    tilePolicy.value=draft?.followPartition?"0":String(tileEdge());
    tileState.textContent=tilePolicy.hidden?"未启用分块":draft?.followPartition?
      "检查方案时按当前格距换算，"+(scope?"仅处理选定分区":"保留整个研究区"):"每块最大边长 "+fmt(tileEdge())+" 像元";
  }
  async function getTilePlan(){
    if(dirty||saving)throw Error("请先保存任务更改，再换算分块。");
    const opts={mode:mode(),resolution_m:Number(el("res").value),...localChecks(true)};
    if(draft.partitionScope)opts.partition_scope=draft.partitionScope;
    if(mode()==="stereo_dom")opts.dem_resolution_m=Number(el("dem-res").value);
    return api(url()+"/tiling","POST",opts);
  }
  function tileDescription(r){
    return [r.source,r.edits?(draft.partitionScope?"按所选块的核心范围裁切，计算块宽单独换算。":"仅换算初始分区，不含手动合并和细分。"):"",r.warning].filter(Boolean).join(" · ");
  }
  async function previewTiles(){
    const ticket=++tileTicket,key=tileKey();
    const fresh=()=>ticket===tileTicket&&key===tileKey();
    tileSuggest.disabled=true;
    tilePreview.textContent="正在核对研究区和生产格距…";
    try{
      const r=await getTilePlan();
      if(!fresh())return;
      if(r.revision!==current.revision)throw Error("任务已变更，请重新打开后换算。");
      tilePreview.replaceChildren(node("p",tileDescription(r),r.edits||r.warning?"prod-warning":"prod-note"));
      for(const g of r.grids){
        const support=g.support&&(g.support.rows!==g.rows||g.support.cols!==g.cols)?
          ` · 地形含邻域 ${g.support.rows} 行 × ${g.support.cols} 列`:"";
        const sparse=g.skipped?` · 实算 ${g.count} 块，跳过 ${g.skipped} 块`:"";
        const padded=g.support?.skipped?` · 地形保留邻域后 ${g.support.count} 块`:"";
        tilePreview.append(node("p",`${g.kind==="dem"?"DEM":"影像"} · ${fmt(g.resolution_m)} 米/像元 · ${g.rows} 行 × ${g.cols} 列${sparse} · 每块最大边长 ${fmt(g.max_length_m)} 米${support}${padded}`));
      }
      tilePreview.append(node("p",draft.partitionScope?"仅按当前选块生产，外扩不计入成图。计算块按生产格距划分，合并为同一格网。":
        "仅应用分块开关和最大边长（像元）。仍按全研究区生产，保留生产格距、邻域和合并方式。分析选块、采样间距、内存和并行数不带入。","prod-note"));
      const apply=button(`应用 ${fmt(r.tile_size)} 像元分块`,()=>{
        if(!fresh()||dirty||saving||starting)return;
        draft.followPartition=false;
        draft.tileChoice={key,edge:r.tile_size};
        el("tiling").checked=true;
        invalidate("分块已更新");markDraft();
        feedback("已应用分块建议，格距保持不变。请检查方案。");
        el("plan").focus();
      });
      apply.classList.toggle("primary",true);
      const actions=node("div",undefined,"button-row");
      actions.append(apply,button("随格距自动换算",()=>{
        if(!fresh()||dirty||saving||starting)return;
        el("tiling").checked=true;draft.followPartition=true;
        delete draft.tileChoice;invalidate();markDraft();
      }),button("取消",updateTiles));
      tilePreview.append(actions);
    }catch(e){
      if(fresh())tilePreview.replaceChildren(node("p",e.message,"error"));
    }finally{
      if(ticket===tileTicket)tileSuggest.disabled=false;
    }
  }
  function clearGridHelp() {
    const help=el("grid-help");
    help.hidden=true;
    help.replaceChildren();
    for (const input of [el("res"),el("dem-res")]) {
      input.removeAttribute("aria-invalid");
      input.removeAttribute("aria-describedby");
    }
  }
  function showGridHelp(issue) {
    const {kind,width,height,resolution_m:res,max_edge,max_pixels,suggestion}=issue;
    const field=kind==="dem"?"DEM 米/像元":"影像米/像元";
    const input=el(kind==="dem"&&mode()==="stereo_dom"?"dem-res":"res");
    const help=el("grid-help"),limits=[];
    if (Math.max(width,height)>max_edge) limits.push("单边上限 "+fmt(max_edge)+" 像元");
    if (width*height>max_pixels) limits.push("总量上限 "+fmt(max_pixels/1e8)+" 亿像元");
    input.setAttribute("aria-invalid","true");
    input.setAttribute("aria-describedby","prod-grid-help");
    help.append(node("strong",`「${field}」设为 ${res} 时，输出网格过大`),
      node("p",`${fmt(width)} × ${fmt(height)} 像元，超过${limits.join("和")}。`));
    const actions=node("div",undefined,"button-row");
    if(issue.tiling){
      const t=issue.tiling;
      help.append(node("p",`保留当前分辨率和研究区，可分成 ${t.cols} × ${t.rows} 块，在同一个投影下合并。请核对预计磁盘空间。`));
      const apply=button("保留分辨率，启用分块",()=>{
        delete draft.tileChoice;
        draft.followPartition=mode()!=="mosaic";
        el("tiling").checked=true;
        invalidate("已启用分块");markDraft();
        feedback("已保留研究区和分辨率，请重新检查方案。");
        el("plan").focus();
      });
      apply.classList.toggle("primary",true);
      actions.append(apply);
    }
    if (suggestion) {
      const value=suggestion.resolution_m;
      help.append(node("p",`保留研究区可改用 ${value} 米/像元，输出 ${fmt(suggestion.width)} × ${fmt(suggestion.height)} 像元，空间分辨率会降低。`));
      const apply=button(`填入 ${value} 米/像元`,()=>{
        input.value=String(value);
        input.dispatchEvent(new Event("input",{bubbles:true}));
        feedback(`已将「${field}」改为 ${value}，请重新检查方案。`);
        input.focus();
      });
      apply.classList.toggle("primary",true);
      actions.append(apply);
    }
    help.append(node("p",`保留 ${res} 米/像元时，请缩小研究区并保存，再重新检查方案。`));
    actions.append(button("调整研究区",editRegion));
    help.append(actions);
    help.hidden=false;
    help.scrollIntoView({block:"nearest"});
    feedback(`输出网格超限，请查看「${field}」下方的调整建议。`,true);
  }
  const needsArea=()=>!!chosen.length&&!current?.region&&!el("res-field").hidden;
  function inputActions(){
    const busy=checking||starting||!loaded||!!draft?.disk.loading;
    const blocked=invalidDraftSource();
    const setupArea=needsArea()&&!blocked;
    el("plan").textContent=setupArea?"设置研究区":"检查方案";
    el("plan").classList.toggle("primary",!!chosen.length&&!blocked&&!checked);
    el("queue").hidden=el("start").hidden=!checked;
    el("queue").disabled=el("start").disabled=busy||!checked||blocked||!!rasterCheck;
    el("queue").classList.toggle("primary",slotBusy);
    el("start").classList.toggle("primary",!slotBusy);
    el("plan").disabled=busy||!chosen.length||blocked||!!rasterCheck;
    el("plan").title=blocked?"本次输入含已知异常，请先复查或从本次移除。":"";
    el("sync").disabled=busy||!entries.some(i=>i.selected&&selectable(i));
  }
  // 当前表单可直接纠正的问题，不把用户带到文件详情。
  function formIssue(message,action){
    const out=el("hint");
    out.textContent=message;out.classList.toggle("error",true);
    if(action)out.append(" ",action);
    el("plan-body").parentElement.scrollTop=0;
  }
  function planIssues(plan){
    const {blockers,free_bytes:free,snapshot:s}=plan;
    const space=blockers.find(msg=>msg.includes("空间不足"));
    const setup=blockers.find(msg=>/科研环境|基础配置|定标数据|kernels|ISISDATA|GDAL/.test(msg));
    const first=space||setup||blockers[0];
    const kernelChoice=!space&&setup?.includes("缺少 lro/kernels")&&!el("spice-field").hidden&&!el("spice").checked;
    let reason=first||"方案暂不可运行，请重新检查。",action;
    if(space){
      reason="磁盘空间不足。运行需预留 "+bytes(s.budget.estimated_bytes)+"，可用 "+bytes(free)+"。";
      if(isPair()&&!s.options.trial&&!s.options.pairs&&!el("crop").hidden&&!el("crop-mode").disabled){
        el("space-tip").hidden=el("crop-mode").value!=="auto";
        action=button("调整匹配范围",()=>{
          el("crop-mode").scrollIntoView({block:"center"});
          el("crop-mode").focus({preventScroll:true});
        });
      }else if(!el("res-field").hidden){
        action=button("调整研究区",editRegion);
      }
    }else if(kernelChoice){
      reason="本地未核实 NAC 姿态或轨道。可接入本地文件，也可查询 NASA 归档。";
      action=button("查看核文件选项",()=>{
        el("spice-field").scrollIntoView({block:"center"});
        el("spice").focus({preventScroll:true});
      });
    }else if(setup)action=button("检查基础配置",()=>window.setupUI.open());
    formIssue(reason,action);
    // 提供直达选项，但不替用户授权联网。保留本地离线路径和逐景原始原因。
    if(kernelChoice)el("hint").append(button("接入本地文件",()=>window.dataCenter.openProductionKernels()));
    const preview=node("details");
    preview.append(node("summary","方案预览 · "+s.steps.length+" 步"),...el("plan-body").childNodes);
    el("plan-body").replaceChildren(preview);
    const more=kernelChoice?blockers:blockers.filter(item=>item!==first);
    if(more.length){
      const rest=node("details");
      rest.append(node("summary",kernelChoice?"查看 "+more.length+" 项检查详情":"另有 "+more.length+" 项需要处理"));
      for(const item of more)rest.append(node("p",item,"error"));
      if(space&&setup)rest.append(button("检查基础配置",()=>window.setupUI.open()));
      el("plan-body").prepend(rest);
    }
  }
  function invalidate(reason="设置已更改") {
    el("space-tip").hidden=true;
    el("ortho").removeAttribute("aria-invalid");
    window.setupUI?.requirements?.();
    clearGridHelp();
    updateTiles();
    needsReview=!!reason&&(needsReview||!!checked||checking);
    ++planTicket; checked=null;checking=false;slotBusy=false;
    el("queue").disabled=el("start").disabled=true;
    el("plan-body").replaceChildren();
    inputActions();
    feedback(dirty?"先保存任务更改，再检查方案。":needsReview?reason+"，请重新检查方案。":"");
  }
  function releaseImages() {
    for (const link of images) URL.revokeObjectURL(link);
    images.clear();
  }
  function clearRun() {
    ++runView;
    window.workflowProduct?.clear();
    window.resultAssessment?.clear();
    window.terrainFusionUI?.close?.();
    last=null;
    releaseImages();
    el("detail").hidden=true;
    el("state").textContent="";
    el("results").replaceChildren();
  }
  function close() {
    window.terrainFusionUI?.close?.();
    ++generation; ++inputTicket; ++historyTicket; ++planTicket; ++tileTicket;
    clearTimeout(timer); releaseImages();
    window.cameraReview?.close();
    window.cameraChange?.close();
    window.heightCheckUI?.close();
    window.derivedTools?.close();
    window.resultView?.close();
  }
  // 端口会随桌面重启改变。持久草稿放在任务库，仅记录当前处理模式和输入顺序。
  // 相机解或控制网须回原入口重新绑定，不能静默改用未改正的输入。
  const draftBar=node("div",undefined,"prod-line"),draftNote=node("span",undefined,"prod-note");
  const draftSave=button("保存草稿",()=>{
    if(draft.disk.stale&&!confirm("用本次输入和参数替换未恢复的处理草稿？"))return;
    draft.disk.stale=null;markDraft();flushDraft();
  });
  const draftClear=button("清除草稿",clearDraft);
  const draftReload=button("重新读取",async()=>{
    if(!confirm("重新读取已保存的处理草稿？未保存的本次输入和参数会被替换。"))return;
    await loadDraft(draft,reloadInputs(),true);
  });
  const draftSettings=button("仅恢复参数",()=>{
    const saved=draft.disk.stale;
    if(!saved||!confirm("仅恢复上次的处理参数？本次输入请重新选择，分块、绑定和确认项将重置。"))return;
    applyDraft(saved,true);markDraft();
  });
  draftBar.id="prod-draft";draftSave.id="prod-draft-save";draftClear.id="prod-draft-clear";
  draftNote.id="prod-draft-note";draftNote.setAttribute("role","status");
  draftReload.id="prod-draft-reload";draftSettings.id="prod-draft-settings";
  draftBar.append(draftNote,draftSettings,draftReload,draftSave,draftClear);
  el("draft-slot").append(draftBar);
  const persistentFields=[...fields.filter(key=>key!=="filter"),"batch-size"];
  const stamp=i=>[i.id,i.size,i.mtime_ns];
  const targetVersion=()=>window.targetsUI?.saved()?.version||0;
  // 单景影像和双景 DEM 复用主输入框，手动值按用途存放。null 跟随指标，空串保留未完成的编辑。
  const gridKind=()=>mode()==="dem"?"dem":"image";
  function syncGrid(applyTargets=false){
    if(!draft)return;
    const settings=window.targetsUI?.saved()?.settings;
    // 只有主动选择「保存并应用」才重新套用整套目标。任务载入和指标刷新保留手填值。
    if(applyTargets&&settings)draft.grid={image:null,dem:null};
    const dem=draft.grid.dem??settings?.dem_m??5;
    el("res").value=String(mode()==="dem"?dem:draft.grid.image??settings?.dom_m??2);
    el("dem-res").value=String(dem);
    localChecks();
    const d=draft.disk;
    if(applyTargets&&!d.stale&&!d.error&&(d.has||d.pending?.form||draft.modeEdited))markDraft();
  }
  function gridFromForm(form){
    if(form.grid)return {...form.grid};
    // 旧版的 res 只归属保存时的模式，不能猜测另一类已经被覆盖的值。
    const v=form.values,grid={image:null,dem:null};
    if(form.resEdited)grid[v.mode==="dem"?"dem":"image"]=v.res;
    if(v.mode!=="dem"&&(v["dem-res"]||v.mode==="stereo_dom")&&
       v["dem-res"]!==String(window.targetsUI?.saved()?.settings?.dem_m??5))grid.dem=v["dem-res"];
    return grid;
  }
  function importGrid(options){
    if(options.resolution_m)draft.grid[gridKind()]=String(options.resolution_m);
    if(options.dem_resolution_m)draft.grid.dem=String(options.dem_resolution_m);
    syncGrid();
  }
  function sameInputs(form){
    return form?.values.mode===mode()&&form.binding===!!(draft.solution||draft.network)&&
      (form.binding||JSON.stringify(form.order)===JSON.stringify(chosen.map(stamp)));
  }
  function snapshotDraft(){
    const trial=window.trialsUI.values(),binding=!!(draft.network||draft.solution||draft.rebind);
    const values=Object.fromEntries(persistentFields.map(key=>[key,el(key).value]));
    const reference=needsReference()&&entries.find(i=>i.id===current.reference_dem?.product_id);
    if(binding)values["crop-mode"]="auto";
    return {
      values,trial:!!trial.trial,methods:trial.methods||[],binding,
      ...(trial.zones?{trial_zones:trial.zones}:{}),
      ...(draft.partitionScope?{partition_scope:draft.partitionScope}:{}),
      bundle:!binding&&el("bundle").checked,tiling:el("tiling").checked,
      follow_partition:!!draft.followPartition&&el("tiling").checked,
      fixed_tile:!!draft.tileChoice?.fixed&&el("tiling").checked&&!draft.followPartition,
      tile:draft.followPartition?null:draft.tileChoice?.edge??null,
      resEdited:draft.grid[gridKind()]!=null,grid:{...draft.grid},
      order:binding?[]:chosen.map(stamp),reference:reference?stamp(reference):null,
      windows:!binding&&isPair()?chosen.map(i=>draft.windows.get(fileKey(i))||""):[],
      target:targetVersion()
    };
  }
  function showDraft(){
    const d=draft.disk;
    updateCatalogAction();
    const blocked=invalidDraftSource();
    const changed=loaded&&!d.stale&&d.saved&&!d.saved.binding&&!sameInputs(d.saved);
    draftNote.textContent=d.loading&&"正在核对草稿和输入…"||d.error||d.busy&&"正在保存草稿…"||
      blocked&&!d.stale&&"输入异常，已暂停保存。请复查或移除异常项。"||
      d.stale&&d.pending&&"有待核对的旧草稿。请手动保存本次更改或恢复旧参数。"||d.pending&&"本次更改待保存"||
      changed&&"本次输入与草稿不同。请载入目录勾选或保存草稿。"||
      d.note||"修改输入或参数后，自动保存为本任务的处理草稿";
    draftNote.classList.toggle("prod-warning",!!(d.error||d.stale||blocked));
    draftClear.hidden=!d.has&&!d.pending;
    draftReload.hidden=!d.error&&!d.stale;
    draftSettings.hidden=!d.stale;
    // 已保存或等待自动保存时不用重复提交。目录勾选初次带入仍可主动存为草稿。
    draftSave.hidden=!(d.stale||d.error||changed||(!d.has&&!d.pending&&chosen.length));
    draftSave.textContent=d.stale?"用本次设置替换草稿":d.error&&d.pending?"重试保存":"保存草稿";
    draftSave.disabled=!loaded||d.loading||!!d.busy||d.version==null||blocked;
    draftReload.disabled=draftSettings.disabled=!!d.loading||!!d.busy||starting;
    draftClear.disabled=draftReload.disabled||d.version==null;
  }
  function fillForm(source){
    for(const key of fields)el(key).value=source[key]??"";
    el("batch-size").value=source.batchSize??"12";
    window.trialsUI.restore(source.trials);
    for(const key of [...confirmations,"bundle","tiling"])el(key).checked=!!source[key];
    syncGrid();
  }
  function defaults(task){
    const mode=({stereo_dem:"dem",reference_ortho:"ortho",dom:"dom"})[task.goal]||"calibrate";
    return {orders:{},windows:new Map(),mode,grid:{image:null,dem:null},blend:"mean",
      zone:"center","size-m":"256","map-m":"2",matching:"asp_bm","crop-mode":"auto",margin:"1024"};
  }
  function applyDraft(saved,onlyParams=false){
    const disk=draft.disk,f=saved?.form;
    draft={...defaults(current),disk,runId:draft.runId};
    drafts.set(current.id,draft);
    if(f){
      Object.assign(draft,f.values,{modeEdited:true,grid:gridFromForm(f),batchSize:f.values["batch-size"],
        rebind:!onlyParams&&f.binding,
        partitionScope:onlyParams?undefined:f.partition_scope,
        tiling:!onlyParams&&f.tiling,followPartition:!onlyParams&&!!f.follow_partition,
        bundle:f.bundle,trials:{trial:f.trial,methods:f.methods,zones:f.trial_zones}});
    }
    fillForm(draft);
    if(f){
      if(!onlyParams&&f.tile)draft.tileChoice={key:tileKey(),edge:f.tile,fixed:!!f.fixed_tile};
      draft.orders[group()]=onlyParams?[]:f.order.map(r=>r[0]);
      if(!onlyParams)f.windows.forEach((w,i)=>{
        const item=entries.find(e=>e.id===f.order[i]?.[0]);
        if(item&&w)draft.windows.set(fileKey(item),w);
      });
    }
    disk.stale=null;disk.invalid=null;
    availablePage=0;invalidate(null);pickSelected();applyMode();
    const custom=f&&(f.values.matching==="custom"||f.trial&&f.methods.includes("custom"));
    disk.note=!f?"草稿已清除，已恢复默认参数和目录勾选。":onlyParams?"已恢复参数，请重新选择输入。":
      f.binding?"已恢复常规参数 · 相机或控制网版本尚未绑定。":
      "已恢复草稿 · "+chosen.length+" 景";
    if(custom)disk.note+=" 自定义程序及其参数请重新选择。";
    showDraft();
  }
  function invalidDraftSource(){
    const invalid=draft?.disk.invalid;
    const bad=item=>blockedRaster(item)||invalid?.has(item.id);
    return chosen.some(bad)||needsReference()&&(!!invalid?.has(current.reference_dem?.product_id)||
      entries.some(i=>i.id===current.reference_dem?.product_id&&bad(i)));
  }
  function loadDraft(owner,ready,manual=false){
    return owner.disk.read=readDraft(owner,ready,manual);
  }
  async function readDraft(owner,ready,manual){
    const d=owner.disk,token=++d.readTicket,before=d.pending;
    const valid=()=>current&&d.readTicket===token&&d===draft?.disk&&d.path===url()+"/draft";
    d.loading=true;showDraft();inputActions();
    try{
      // 先等本窗口已提交的写请求，再比较版本。只在首次恢复或用户明确重读时替换表单。
      const [saved]=await Promise.all([Promise.resolve(d.busy).then(()=>api(d.path)),ready]);
      if(!valid())return;
      // 先等生产指标，后补齐未手填的格距。读取期间新编辑的快照也要使用已核对的目标版本。
      syncGrid();applyMode();
      if(d.editedWhileLoading||d.pending!==before&&d.pending?.form)markDraft();
      if(!manual&&d.version!=null&&d.version!==saved.version){
        d.error="其他窗口已保存或清除处理草稿。本窗口输入保留，请重新读取。";return;
      }
      const restore=d.initial||manual;
      const unreviewed=restore||!!d.stale;
      d.initial=false;
      d.version=saved.version;d.has=!!(saved.form||saved.damaged);d.saved=saved.form;
      if(d.pending&&(!manual||d.pending!==before)){
        if(restore&&saved.form)d.stale=saved;
        return;
      }
      if(saved.damaged){d.error="草稿无法读取，可清除后重新设置。";return;}
      if(!loaded)throw Error("本地输入未就绪，请重新读取。");
      if(d.stale)d.note="已重新核对草稿，请检查当前输入和参数。";
      d.error="";d.stale=null;d.invalid=null;
      if(!saved.form){
        if(manual){d.pending=null;applyDraft(null);}
        return;
      }
      const f=saved.form;
      // 加载期间可能更换任务或刷新目录，服务端核实实物属性后还要核对当前列表。
      const files=[...f.order,...(f.reference?[f.reference]:[])];
      const invalid=new Set(saved.invalid);
      for(const [id,size,t] of files){
        const item=entries.find(i=>i.id===id);
        if(!item||item.size!==size||item.mtime_ns!==t||blockedRaster(item))invalid.add(id);
      }
      const reasons=[];
      if(saved.revision!==current.revision)reasons.push("草稿来自任务版本 "+saved.revision+"，当前为版本 "+current.revision+"。");
      if(f.target!==targetVersion())reasons.push("生产与验收指标已变更。");
      if(invalid.size){
        reasons.push("原输入或参考地形缺失、异常或已变化，请核对后重新读取。");
        d.invalid=invalid;
        // 目录勾选在草稿返回前已载入。不能让同一失效文件以默认输入身份绕回。
        if(restore&&!manual&&invalidDraftSource()&&!owner.solution&&!owner.network){
          owner.orders[group()]=[];setChosen([]);applyMode();
        }
      }
      if(reasons.length){
        for(const key of confirmations)el(key).checked=false;
        d.note=reasons.join("")+(restore?" 未自动恢复草稿。":" 已保留本窗口设置，请复核。");
        // 同窗口保留的表单已经由用户确认过。目标或任务版本改变时提示重检，
        // 允许后续主动选择或调参保存。初次未采用的草稿和异常输入仍需明确处理。
        if(unreviewed||invalid.size)d.stale=saved;
        return;
      }
      if(restore){d.pending=null;applyDraft(saved);}
    }catch(e){if(valid())d.error="读取草稿失败。"+e.message;}
    finally{
      if(d.readTicket===token){
        d.loading=false;
        if(valid()){
          showDraft();inputActions();
          if(d.pending&&!d.error&&d.version!=null)flushDraft(d);
        }
      }
    }
  }
  function markDraft(){
    if(!draft||draft.disk.path!==url()+"/draft")return;
    const d=draft.disk;
    if(!loaded){if(d.loading)d.editedWhileLoading=true;return;}
    d.editedWhileLoading=false;
    if(invalidDraftSource()){showDraft();return;}
    d.pending={revision:current.revision,form:snapshotDraft()};
    clearTimeout(d.timer);
    d.timer=setTimeout(()=>flushDraft(d),300);
    showDraft();
  }
  function flushDraft(d=draft?.disk){
    if(!d||d.loading||d.stale||d.version==null||!d.pending)return d?.busy;
    if(d.busy)return d.busy;
    if(d.headers&&d.pending.form)return d.headers;
    clearTimeout(d.timer);
    d.busy=(async()=>{
      while(d.pending&&(!d.headers||!d.pending.form)){
        const body=d.pending;
        try{
          const result=await api(d.path,"PUT",{...body,version:d.version});
          d.version=result.version;d.error="";d.has=!!body.form;d.saved=body.form;
          d.note=body.form?.binding?"已保存常规参数，重开后请重新绑定相机或控制网。":
            "草稿已保存 · "+new Date(result.saved_at).toLocaleTimeString("zh-CN");
          if(d.pending===body){
            d.pending=null;
            if(!d.has&&draft?.disk===d)applyDraft(null);
          }
        }catch(e){d.error="草稿未保存。"+e.message;break;}
      }
    })().finally(()=>{d.busy=null;if(draft?.disk===d)showDraft();});
    showDraft();return d.busy;
  }
  function clearDraft(){
    if(starting||!confirm("清除本任务的处理草稿并恢复默认参数和目录勾选？保留任务配置、文件和已有运行。"))return;
    const d=draft.disk;
    d.stale=null;
    d.pending={revision:current.revision,form:null};
    flushDraft(d);
  }
  function unsaved(){return [...drafts.values()].some(({disk})=>disk.pending||disk.editedWhileLoading);}
  function flushAllDrafts(){
    return Promise.all([...drafts.values()].map(async({disk})=>{
      if((disk.pending||disk.editedWhileLoading)&&disk.loading)await disk.read;
      if(disk.pending?.form&&disk.headers)await disk.headers;
      return flushDraft(disk);
    }));
  }
  for(const type of ["input","change"]){
    $("production-panel").addEventListener(type,event=>{
      if(event.target.id!=="prod-filter"&&!confirmations.some(k=>event.target===el(k)))markDraft();
    });
  }
  function reset(task) {
    const switching=draft&&draft.disk.path!==url()+"/draft";
    // 本窗口内的完整表单另存于内存。跨应用重启仅恢复已核对的白名单字段。
    if (draft) {
      if(switching)delete draft.regionEdit;
      if(draft.disk.path!==url()+"/draft")flushDraft(draft.disk);
      draft.batchSize=el("batch-size").value;
      draft.trials=window.trialsUI.values();
      for (const name of fields) draft[name]=el(name).value;
      for (const name of [...confirmations,"bundle","tiling"]) draft[name]=el(name).checked;
      if (el("runs").value) draft.runId=el("runs").value;
    }
    close();
    entries=[]; chosen=[]; loaded=false; last=null; starting=false; reportedRun=null; availablePage=0;rasterCheck=null;
    duplicateNames.clear();
    draft=drafts.get(task.id);
    const restored=!!draft;
    if (!draft) {
      draft={...defaults(task),disk:{path:url()+"/draft",initial:true,readTicket:0}};
      drafts.set(task.id,draft);
    }
    if (!draft.modeEdited) {
      draft.mode=({stereo_dem:"dem",reference_ortho:"ortho",dom:"dom"})[task.goal]||"calibrate";
    }
    fillForm(draft);
    if(switching)for(const key of confirmations)el(key).checked=false;
    showDraft();
    historyOptions=""; watchingRuns=false; pendingControls.clear();
    el("running").hidden=true;el("running").replaceChildren();
    window.productionProgress.reset();
    el("runs").replaceChildren(); el("detail").hidden=el("empty").hidden=el("history-tools").hidden=true;
    clearRun(); feedback("",false,true);
    el("history-issues").hidden=true;el("history-issues").textContent="";
    invalidate(null);
    if (restored&&!dirty&&draft.files?.length) {
      if(mode()==="mosaic"&&current.region&&!el("ortho").checked)
        feedback("已恢复本次设置，请确认正射级别和单位后检查方案。");
      else if(current.region||["calibrate","camera"].includes(mode()))feedback("已恢复本次设置，请重新检查方案。");
    }
    applyMode();
  }
  function localChecks(read=false){
    const panel=el("light-check"),enabled=["ortho","dom"].includes(mode());
    panel.hidden=!enabled;
    if(!enabled)return {};
    const step=el("res").valueAsNumber,max=Math.min(20000,512*step),bad=[],names=[],config={};
    const range=step>0?fmt(step)+"–"+fmt(max)+" 米":"有效距离";
    for(const [id,key,label] of [["ref-sun","sun_m","太阳方向"],["ref-trace","trace_m","相机通视"]]){
      const input=el(id),v=input.valueAsNumber;
      input.max=step>0?String(max):"20000";
      if(input.validity.badInput||input.value!==""&&v!==0&&!(step>0&&v>=step&&v<=max)){
        input.setAttribute("aria-invalid","true");bad.push({input,label});
      }else{
        input.removeAttribute("aria-invalid");
        if(v){config[key]=v;names.push(label+" "+fmt(v)+" m");}
      }
    }
    el("light-state").textContent=bad.length?"请检查距离":names.join(" · ")||"可选";
    const text=step>0?"按当前正射格距可填 "+range+"，留空或填 0 关闭。":"请先填写正射影像的米/像元值。";
    el("light-limit").textContent=text+"距离越大，检查耗时越长。参考 DEM 缺测处不推断。";
    if(read&&bad.length){
      panel.open=true;bad[0].input.focus();
      throw Error(bad[0].label+"检查距离不合适。"+text);
    }
    return config;
  }
  el("light-off").onclick=()=>{
    el("ref-sun").value=el("ref-trace").value="";
    localChecks();invalidate();markDraft();
  };
  for(const key of ["res","ref-trace","ref-sun"])el(key).addEventListener("input",()=>localChecks());
  function trying(){
    return isPair()&&el("trial").checked&&!draft?.network&&!draft?.solution?.change;
  }
  function applyMode() {
    localChecks();
    updateTiles();
    const selected=mode(), projecting=!["calibrate","camera"].includes(selected);
    el("help").textContent=trying()?"本次只比较匹配效果，不生成 DEM 或 DOM。":
      multi()?"同一版平差相机按传感器分别重建，每对输出点云、DEM 和交会误差图。":help[selected];
    el("multi-help").hidden=!isPair()||!!draft?.solution||!!draft?.network;
    el("queue").textContent=trying()?"试匹配加入队列":"加入队列";
    for(const key of ["pairs","tools"])el(key).hidden=selected==="mosaic";
    window.selectionUI?.syncSavedPlan?.();
    el("res-field").hidden=!projecting;
    el("tiling-field").hidden=!projecting;
    el("tiling-label").textContent=trying()?"按大范围分块检查格网（本次只试匹配）":"大范围分块处理并合并为一幅 GeoTIFF";
    el("res-title").textContent=selected==="dem"?(trying()?"统计格距（米）":"DEM 米/像元"):
      (trying()?"正式 DOM 米/像元":"影像米/像元");
    el("dem-title").textContent=trying()?"统计格距（米）":"DEM 米/像元";
    el("blend-title").textContent=trying()?"正式重叠区取值":"重叠区取值";
    el("dem-field").hidden=selected!=="stereo_dom";
    el("blend-field").hidden=!["mosaic","dom","stereo_dom"].includes(selected);
    el("crop").hidden=!isPair(); showCropFields();
    el("ortho-field").hidden=selected!=="mosaic"||!current.region;
    if(!current.region)el("ortho").checked=false;
    const parts=[];
    if (projecting) parts.push(!current.region?"需指定输出范围。保存研究区后会返回本次方案。":trying()?
      (draft?.partitionScope?"试验限于所选分区与研究区交集。":"试验限于已保存的研究区。"):draft?.partitionScope?
      "按选定分区和已保存研究区的交集裁切，保留原投影及孔洞。":"按已保存的研究区裁切，使用月球米制投影。");
    window.trialsUI.update(isPair(),!!draft?.network||!!draft?.solution?.change,multi()?draft.solution:null);
    el("reference").hidden=!needsReference();
    if (!el("reference").hidden) {
      const dem=entries.find(i=>i.id===current.reference_dem?.product_id);
      el("reference-file").textContent=dem?label(dem)+(current.reference_dem.height_units==="m"?" · 已绑定":" · 待确认高程约定"):
        "尚未绑定，请选择本地高程栅格或按研究区检索。";
      el("reference-file").title=dem?.path||"";
    }
    el("region").textContent=parts.join(" ");
    el("region").hidden=!parts.length;
    drawInputs();
  }
  function needsReference(){
    return ["dom","ortho"].includes(mode())||isPair()&&window.trialsUI.reference();
  }
  const nonOrtho=item=>item.workbench_product&&!["ortho","mosaic"].includes(item.workbench_product);
  function eligible(item, stage=mode()) {
    if (item.id===current.reference_dem?.product_id) return false;
    if (stage!=="mosaic") return /\.(img|cub)$/i.test(item.path);
    // 没有 WORKBENCH_PRODUCT 的外部正射影像仍须允许用户选择，运行前再核验栅格。
    return /\.tiff?$/i.test(item.path)&&!nonOrtho(item);
  }
  const rasterLabels={stale:"文件异常",read:"已知不可读",tool:"检查未完成",unknown:"未检查",header:"头部已读"};
  function rasterState(item){
    if(["changed","metadata_changed","missing","not_file","inaccessible"].includes(item.availability))return "stale";
    if(item.raster_read_error)return "read";
    if(item.raster_failed_at)return "tool";
    return item.raster_checked_at||item.planHeaderRead?"header":"unknown";
  }
  const blockedRaster=item=>["stale","read"].includes(rasterState(item));
  // 异常项仍列在候选中供复查，任何新增入口都只接受可选文件。
  const selectable=(item,stage=mode())=>eligible(item,stage)&&!blockedRaster(item);
  // 只在首次、未指定处理目标时提供明确的镶嵌入口。扩展名不代表正射级别，仍须核对头部并由用户确认。
  let mosaicOffer="";
  function updateCatalogAction(){
    const d=draft.disk;
    const fresh=loaded&&current.goal==="catalog"&&mode()==="calibrate"&&!draft.modeEdited&&!draft.orders.images&&
      !draft.solution&&!draft.network&&!d.loading&&!d.error&&!d.stale&&!d.has&&!d.pending;
    const files=fresh?entries.filter(i=>i.selected):[];
    mosaicOffer=files.length&&files.length<=240&&files.every(i=>selectable(i,"mosaic"))?
      JSON.stringify(files.map(fileKey)):"";
    $("catalog-process-label").textContent=mosaicOffer?"去正射镶嵌":"去处理";
    $("catalog-process").title=mosaicOffer?
      "按已有正射影像载入所选 TIFF。请核对产品类型和单位，地形文件不能用于镶嵌。":"将本地勾选的影像载入本次处理";
  }
  function skippedFiles(files){
    return files.length?"已跳过 "+files.length+" 个异常文件（"+files.slice(0,3).map(label).join("、")+
      (files.length>3?"等":"")+"）":"";
  }
  function rasterCounts(files){
    const counts={};
    for(const item of files){
      const state=rasterState(item);
      counts[state]=(counts[state]||0)+1;
    }
    return Object.keys(rasterLabels).filter(k=>counts[k]).map(k=>" · "+rasterLabels[k]+" "+counts[k]).join("");
  }
  // 仅对用户本次载入的少量本地 GeoTIFF 做头部检查。恢复草稿、任务总览不触发读取。
  const headerLimit=8;
  function initialHeaders(){
    if(mode()!=="mosaic"||!loaded||$("production-panel").hidden||!chosen.length||
       chosen.length>headerLimit||chosen.some(blockedRaster))return;
    const items=chosen.filter(item=>rasterState(item)==="unknown");
    if(items.length)checkHeaders(items);
  }
  async function checkHeaders(items){
    if(rasterCheck||starting||checking||!items.length)return;
    const owner=current.id,batch=rasterCheck={total:items.length,done:0};
    // 初检可能比自动保存慢，先让异常和非正射排除结果回填，再写入这一批。
    const disk=draft.disk;
    let finish;
    const headers=disk.headers=new Promise(resolve=>finish=resolve);
    const live=()=>rasterCheck===batch&&current?.id===owner&&mode()==="mosaic";
    invalidate("正在检查栅格头部");
    let issue="";
    try{
      for(const item of items){
        if(!live())break;
        // 刷新目录会替换对象，仍在本次输入且属性未变的文件继续检查。
        const entry=chosen.find(i=>i.id===item.id);
        if(!entry||fileKey(entry)!==fileKey(item))continue;
        batch.id=item.id;drawInputs();
        try{await api("tasks/"+owner+"/products/"+item.id+"/raster","POST",{});}
        catch(error){issue=issue||error.message;}
        batch.done++;
      }
      if(live())await Promise.all([reloadInputs(),loadCatalog({notifyProduction:false})]);
    }catch(error){issue=issue||error.message;}
    finally{
      finish();
      if(disk.headers===headers){disk.headers=null;flushDraft(disk);}
      if(rasterCheck===batch){
        rasterCheck=null;drawInputs();
        if(issue&&mode()==="mosaic"&&!chosen.some(blockedRaster))feedback("有文件未完成检查。"+issue,true);
      }
    }
  }
  async function recheckRaster(item){
    if(rasterCheck||starting)return;
    rasterCheck=item;
    invalidate("正在复查栅格");drawInputs();
    let issue="";
    try{await api("tasks/"+current.id+"/products/"+item.id+"/raster","POST",{});}
    catch(error){issue=error.message;}
    if(rasterCheck!==item)return;
    try{await Promise.all([reloadInputs(),loadCatalog({notifyProduction:false})]);}
    catch(error){issue=issue||error.message;}
    if(rasterCheck!==item)return;
    rasterCheck=null;drawInputs();
    feedback(issue||"已重新读取栅格头部，请检查方案以核对投影、范围和单位。",!!issue);
  }
  function rasterInfo(item){
    const state=rasterState(item),bad=blockedRaster(item);
    const box=node("div",undefined,"prod-raster-note");
    const title=node("small",rasterLabels[state],bad?"error":state==="tool"?"prod-warning":"prod-note");
    const time=state==="stale"?item.availability_checked_at:item.raster_failed_at||item.raster_checked_at;
    const reason=state==="stale"?item.availability_detail:item.raster_issue;
    const when=time?new Date(time).toLocaleString("zh-CN"):"";
    title.title=when||"检查方案时会读取栅格头部";
    box.append(title);
    if(!bad&&state!=="tool")return box;
    const detail=node("details"),summary=node("summary","查看原因");
    detail.append(summary,node("div",when+"　"+(reason||"请核对文件和处理环境。")));
    const check=button(rasterCheck?.id===item.id?"检查中…":"重新检查",()=>recheckRaster(item));
    check.dataset.recheckRaster=item.id;
    check.disabled=!!rasterCheck||starting;
    box.append(check);
    if(state==="tool"||item.raster_incomplete)box.append(button("检查基础配置",()=>window.setupUI.open()));
    if(state==="stale")box.append(button("前往本地输入",()=>window.workbenchView.show("input-panel")));
    box.append(detail);
    return box;
  }
  function warnBlockedRasters(origin){
    const bad=chosen.filter(blockedRaster);
    const unknown=chosen.filter(item=>rasterState(item)==="unknown");
    if(rasterCheck?.total)origin.append(node("div","正在检查本次输入的栅格头部 "+rasterCheck.done+" / "+rasterCheck.total+" 景…","prod-note"));
    else if(unknown.length){
      const batch=unknown.slice(0,headerLimit);
      const check=button("检查未读头部 "+batch.length+" 景",()=>checkHeaders(batch));
      check.title="按输入顺序只检查本机影像头部，每次最多 "+headerLimit+" 景。检查方案时还会核对投影和单位。";
      check.disabled=!!rasterCheck||starting||checking;
      check.id="prod-header-check";origin.append(check);
    }
    if(!bad.length)return;
    const remaining=chosen.length-bad.length;
    const warning=node("div","本次输入有 "+bad.length+" 项异常，已保留原位置。请逐项复查或移除后再检查方案。","prod-warning");
    warning.id="prod-raster-warning";
    if(remaining){
      const skip=button("移除异常项，保留 "+remaining+" 景",()=>{
        if(!confirm("仅从本次输入移除 "+bad.length+" 项异常，按原顺序保留 "+remaining+" 景？文件和本地勾选保持不变。"))return;
        changeChoice(chosen.filter(i=>!blockedRaster(i)));
        feedback("本次已移除 "+bad.length+" 项异常。请确认影像单位并重新检查方案。");
      });
      skip.disabled=!!rasterCheck||starting;
      warning.append(skip);
    }
    origin.append(warning);
  }
  function setChosen(next) {
    // 匹配窗口跟随影像。输入级别和联网许可只对同一组文件有效，交换顺序无需重新勾选。
    const keys=next.map(fileKey);
    // 记住已绑定文件，即使此时尚未勾选坡度试窗或预投影。切换用法不等于换了 DEM。
    const dem=entries.find(i=>i.id===current.reference_dem?.product_id);
    const reference=dem?fileKey(dem):null;
    if (draft.files) {
      const changed=keys.length!==draft.files.length||keys.some(key=>!draft.files.includes(key));
      if (changed) {
        for (const name of confirmations) el(name).checked=false;
        invalidate("输入影像或文件属性已变化");
      } else if (keys.some((key,i)=>key!==draft.files[i])) invalidate("输入影像顺序已调整");
      else if (needsReference()&&reference!==draft.reference) invalidate("参考地形已变化");
    }
    draft.files=keys; draft.reference=reference; chosen=next;
    if(next.length)delete draft.rebind;
    if(mode()==="mosaic"&&(checked||checking)&&next.some(blockedRaster))
      invalidate("栅格检查结果已更新，本次输入有异常");
    if(draft.solution&&((multi()&&keys.length!==draft.solution.files.length)||["mosaic","calibrate"].includes(mode())||keys.some(k=>!draft.solution.files.includes(k)))){
      detachSolution();
      feedback("已切换目标或加入解算组以外的影像，已切回本地原件。请重新绑定相机版本。",true);
    }
    if (draft.network&&(!isPair()||keys.length!==2||keys.some((key,i)=>key!==draft.network.files[i]))) {
      detachNetwork();
      feedback("目标、输入文件或左右片顺序有变，已解除控制网绑定。请重新检查方案。");
    }
  }
  function changeChoice(next) {
    if (next.length>limit()) return;
    draft.orders[group()]=next.map(i=>i.id);
    setChosen(next);
    applyMode();markDraft();
  }
  function emptyActions(){
    const ready=chosen.length||entries.some(e=>e.selected&&(selectable(e,"dem")||selectable(e,"mosaic")));
    const incompatible=!ready&&entries.some(e=>e.selected);
    el("empty-note").textContent=ready?"已有可选输入，前往影像处理确认本次输入和参数。":
      incompatible?"勾选的文件暂不能用于影像处理。请核对文件状态，选择 IMG、CUB 或已有正射 GeoTIFF。":
      entries.length?"已导入本地文件，请先勾选要处理的影像。":"先导入本地文件，或从任务总览开始按研究区选片。";
    el("prepare").textContent=ready?"前往影像处理":incompatible?"核对本地输入":entries.length?"选择本地影像":"准备本地输入";
    el("prepare").onclick=()=>{
      window.workbenchView.show(ready?"production-panel":"input-panel");
      if(!ready&&!entries.length)$("catalog-import").focus();
    };
  }
  function mosaicMode(){
    if(mode()!=="mosaic"){
      if((multi()||draft.solution||draft.network||chosen.length&&draft.modeEdited)&&
        !confirm("切换到已有正射镶嵌？本次输入将按 TIFF 类型重新选择，可能解除当前相机或控制网绑定。已保存成果保留。"))return;
      el("mode").value="mosaic";el("mode").dispatchEvent(new Event("change",{bubbles:true}));
    }
    window.workbenchView.show("production-panel");
    initialHeaders();
  }
  function drawInputs() {
    emptyActions();
    showNetwork();
    const ordered=el("chosen"), available=el("available");
    const empty=loaded&&!entries.length&&!chosen.length;
    const mismatch=loaded&&!multi()&&!chosen.length&&entries.length&&!entries.some(i=>eligible(i));
    for(const part of [el("sync"),el("clear"),ordered,available,el("filter").parentElement,el("order-note")])
      part.hidden=multi()||empty||!!mismatch;
    window.pairBatchUI.edit(multi()?draft.solution:null,invalidate);
    ordered.replaceChildren(); available.replaceChildren();
    const origin=$("prod-source-info"),marked=entries.filter(i=>i.selected),matching=marked.filter(i=>eligible(i)),fits=matching.length;
    origin.replaceChildren();
    inputActions();
    if(!multi()){
      if(!loaded)origin.append("正在读取本地输入…");
      else if(!entries.length){
        origin.append(node("div","本任务尚未导入影像。导入后请勾选要处理的文件。"));
        const add=button("导入影像 / 目录",()=>{
          window.workbenchView.show("input-panel");$("catalog-import").click();
        });
        add.classList.add("primary");add.id="prod-import";
        origin.append(add,button("前往本地输入",()=>window.workbenchView.show("input-panel")));
      }else if(mismatch){
        const tiffs=entries.filter(i=>eligible(i,"mosaic")).length;
        const required=mode()==="mosaic"?"单波段月球正射 GeoTIFF":"IMG 或 CUB";
        origin.append(node("div","当前工序需要 "+required+"。"+(tiffs?
          "若这 "+tiffs+" 个 TIFF 是正射影像，可切换工序后核对类型和单位。":
          "已登记的 "+entries.length+" 个文件均不匹配。")));
        if(tiffs){
          const change=button("切换至已有正射镶嵌",mosaicMode);
          change.id="prod-switch-mosaic";change.className="primary";origin.append(change);
        }
        origin.append(button("核对本地输入",()=>window.workbenchView.show("input-panel")),
          button("刷新",()=>el("reload").click()));
      }else if(draft.rebind&&!chosen.length){
        origin.append(node("div","草稿只恢复了参数。从控制网重新带入版本，或选择下方本地原件。"),
          button("前往控制网",()=>window.workbenchView.show("control-panel")));
      }else if(!marked.length&&chosen.length){
        // 从手选、试算或草稿载入的影像可独立运行，目录未勾选不是缺项。
        el("sync").hidden=true;
        if(mode()==="mosaic")origin.append("本次输入"+rasterCounts(chosen));
      }else if(!marked.length){
        origin.append(node("div","本地已登记 "+entries.length+" 个文件，尚未勾选。可从下方直接添加本次输入。"),
          button("前往本地输入勾选",()=>window.workbenchView.show("input-panel")));
      }else{
        const same=chosen.length===marked.length&&marked.every(i=>chosen.some(j=>j.id===i.id));
        if(!same||mode()==="mosaic")origin.append("本地勾选 "+marked.length+" 景 · 格式匹配 "+fits+" 景"+
          (mode()==="mosaic"?rasterCounts(matching):""));
        if(chosen.length&&!same)origin.append(node("div","本地勾选与本次输入不同。运行使用下方列表，载入勾选才会更换。"));
        if(!chosen.length&&matching.some(i=>selectable(i)))origin.append(node("div","本次输入为空，请载入目录勾选或从下方添加影像。"));
      }
      if(!mismatch&&fits<marked.length){
        origin.append(node("div",mode()==="mosaic"?"镶嵌需要正射 GeoTIFF。":"当前目标需要 IMG 或 CUB。"));
        if(mode()!=="mosaic"&&marked.some(i=>eligible(i,"mosaic")))origin.append(button("切换至已有正射镶嵌",mosaicMode));
        origin.append(button("核对本地输入",()=>window.workbenchView.show("input-panel")));
      }
      if(mode()==="mosaic")warnBlockedRasters(origin);
    }
    el("number").textContent="· 已选 "+chosen.length+" 景"+
      (isPair()?chosen.length===2?"":" · 需左右各 1 景":" · 单次最多 "+limit()+" 景");
    updateBatches();
    ["left","right"].forEach((side,i)=>{
      const record=isPair()&&chosen[i];
      el(side).disabled=!record;
      el(side).value=record?draft.windows.get(fileKey(record))||"":"";
      el(side).title=record?record.path:"请先选取对应的影像";
    });
    if(!multi())chosen.forEach((record,i)=>{
      const row=node("li"), text=node("span",`${isPair()?(i?"右片":"左片"):i+1}　${label(record)}`);
      text.title=record.path;
      if(mode()==="mosaic")text.append(rasterInfo(record));
      row.append(text);
      if (i) {
        const up=button(isPair()?"交换左右":"上移",()=>{
          const next=chosen.slice(); next.splice(i,1); next.splice(i-1,0,record);
          changeChoice(next);
        });
        up.setAttribute("aria-label",up.textContent+" "+label(record));
        row.append(up);
      }
      const remove=button("移除",()=>changeChoice(chosen.filter(item=>item!==record)));
      remove.setAttribute("aria-label","移除 "+label(record));
      row.append(remove);
      ordered.append(row);
    });
    // 文件名仅用于收起无关选项。真正的处理级别必须由服务端核对内嵌标签。
    if(!multi())el("cal-field").hidden=mode()==="calibrate"||mode()==="mosaic"||!chosen.some(i=>
      /\.cub$/i.test(i.path)&&!/^M\d{9,10}[LR][EC][_.-]/i.test(basename(i.path)));
    el("spice-field").hidden=!!draft.network||!!draft.solution||mode()==="calibrate"||mode()==="mosaic"||!chosen.some(i=>
      /\.img$/i.test(i.path)||!/^M\d{9}S[EC][_.-]/i.test(basename(i.path)));
    if(multi()){
      el("number").textContent="· "+chosen.length+" 景可分配";
      el("pages").hidden=true;
      return;
    }
    const filter=el("filter").value.trim().toLowerCase(), ids=new Set(chosen.map(r=>r.id));
    const records=entries.filter(i=>eligible(i)&&!ids.has(i.id)&&i.path.toLowerCase().includes(filter));
    // 全部候选都在本次输入时，仍可按条件调整既有选择或刷新目录。
    const exhausted=loaded&&!filter&&!records.length&&!!chosen.length;
    el("filter").hidden=el("all").hidden=exhausted;
    available.hidden=empty||exhausted||!!mismatch;
    const availableFiles=records.filter(i=>selectable(i)),skipped=skippedFiles(records.filter(blockedRaster));
    el("all").disabled=!availableFiles.length||!loaded;
    el("all").textContent=availableFiles.length?"全选匹配 "+availableFiles.length+" 景":"全选匹配";
    el("conditions").disabled=!loaded||!entries.some(i=>selectable(i));
    el("all").title="跨页追加 "+availableFiles.length+" 景，单次最多 "+limit()+" 景";
    el("all").onclick=()=>{
      if(chosen.length+availableFiles.length>limit()){
        feedback("已有 "+chosen.length+" 景，匹配 "+availableFiles.length+" 景，当前目标最多 "+limit()+" 景。请点「按条件选择」缩小范围，或分批添加。",true);
        return;
      }
      changeChoice([...chosen,...availableFiles]);
      if(skipped)feedback("已追加 "+availableFiles.length+" 景。"+skipped+"。");
    };
    el("conditions").onclick=()=>{
      const pool=entries,stage=mode(),previous=chosen;
      const same=(a,b)=>a===b||a.length===b.length&&a.every((file,i)=>fileKey(file)===fileKey(b[i])&&selectable(file)===selectable(b[i]));
      const skipped=skippedFiles(pool.filter(i=>eligible(i)&&blockedRaster(i)));
      window.imagePicker.inputs({title:"按条件选择处理输入",items:pool.filter(i=>selectable(i)),note:skipped,
        chosen:chosen.map(i=>i.id),query:el("filter").value,max:limit(),
        valid:()=>loaded&&same(pool,entries)&&mode()===stage&&same(chosen,previous)&&!starting,
        change:keys=>{
          const byId=new Map(entries.map(i=>[i.id,i]));
          changeChoice(keys.map(id=>byId.get(id)));
        }});
    };
    const pages=Math.ceil(records.length/pageSize);
    availablePage=Math.max(0,Math.min(availablePage,pages-1));
    const begin=availablePage*pageSize;
    const excluded=mode()==="mosaic"?entries.filter(i=>/\.tiff?$/i.test(i.path)&&!eligible(i)).length:0;
    el("pages").hidden=pages<2&&!excluded&&!skipped;
    el("page-count").textContent=(pages>1?`第 ${availablePage+1} / ${pages} 页 · `:"")+`可选 ${availableFiles.length} 景`+
      (skipped?" · "+skipped:"")+
      (excluded?` · 已排除 ${excluded} 个参考地形或非正射产品`:"");
    el("prev").hidden=el("next").hidden=pages<2;
    el("prev").disabled=!availablePage;
    el("next").disabled=availablePage+1>=pages;
    for (const item of records.slice(begin,begin+pageSize)) {
      const add=button("",()=>changeChoice([...chosen,item]));
      add.disabled=chosen.length>=limit()||!selectable(item);
      add.title=item.path;
      add.append(node("span","+  "+label(item)),node("small",bytes(item.size)));
      available.append(add);
      if(mode()==="mosaic"){
        const info=rasterInfo(item);
        if(item.raster_failed_at||blockedRaster(item))available.append(info);
        else add.append(info);
      }
    }
    if (!records.length) {
      const matched=filter&&chosen.filter(i=>i.path.toLowerCase().includes(filter)).length;
      available.append(node("p",!loaded?"正在载入本地输入…":!entries.length?"请先在「本地输入」添加影像。":
        matched?"匹配的 "+matched+" 景已全部加入本次输入。":filter?"没有匹配此搜索的可用影像。":
        chosen.length?"已无其他匹配的输入。":"没有符合当前类型的本地文件。","prod-note"));
    }
    el("clear").disabled=chosen.length===0;
  }
  function turnPage(page) {
    availablePage=page;
    drawInputs();
    el("available").scrollTop=0;
  }
  el("prev").addEventListener("click",()=>turnPage(availablePage-1));
  el("next").addEventListener("click",()=>turnPage(availablePage+1));

  function pickSelected() {
    // null 表示跟随目录勾选，空数组表示用户明确清空了本次输入。
    const order=(draft.orders[group()]??=null);
    // 已在输入中的异常项保留位置供复查。新载入的勾选和手动追加共用可选条件。
    const prior=new Set(chosen.map(i=>i.id));
    const initial=order?order.map(id=>entries.find(i=>i.id===id)).filter(i=>i&&eligible(i)):
      entries.filter(i=>i.selected&&eligible(i)&&(!blockedRaster(i)||prior.has(i.id)));
    const overflow=initial.length>limit();
    setChosen(overflow?[]:initial);
    if (overflow) feedback(`${order?"上个模式已选":"目录中已勾选"} ${initial.length} 幅，请在这里选取${isPair()?"左右两片":"最多 "+limit()+" 幅影像，余下部分另开一次处理"}。`,true);
  }
  function syncMosaicDraft(previous) {
    const disk=draft.disk;
    if(mode()!=="mosaic"||previous.length<=chosen.length||disk.loading||disk.stale||disk.error||
       disk.invalid||disk.initial||disk.pending?.form===null)return;
    // 只同步读取头部后明确排除的非正射产品。缺失、换文件、改勾选仍需用户核对。
    const excluded=new Set(entries.filter(i=>nonOrtho(i)&&!blockedRaster(i)).map(fileKey));
    const kept=previous.filter(i=>!excluded.has(fileKey(i)));
    if(kept.length!==chosen.length||kept.some((i,n)=>fileKey(i)!==fileKey(chosen[n])))return;
    if(draft.orders.mosaic)draft.orders.mosaic=chosen.map(i=>i.id);
    markDraft();flushDraft();
  }
  async function reloadInputs(live,accept,onError) {
    const ticket=++inputTicket;
    try {
      const values=await api(url()+"/inputs");
      if (ticket!==inputTicket||live&&!live()) return;
      // 核对原版底片后才能替换目录。pickSelected 会更新草稿，甚至解除已有相机绑定。
      if(accept&&!accept(values))return;
      if(inputLoadError)feedback("");
      entries=values; loaded=true;
      window.renderReferenceDem?.();
      const names=new Set();
      duplicateNames.clear();
      for (const item of entries) {
        const name=basename(item.path);
        if (names.has(name)) duplicateNames.add(name);
        names.add(name);
      }
      const previous=chosen;
      const d=draft.disk;
      if(d.pending?.form){
        const f=d.pending.form,ids=new Set([...f.order,f.reference].filter(Boolean).map(r=>r[0]));
        if(entries.some(i=>ids.has(i.id)&&blockedRaster(i)))d.pending=null;
      }
      pickSelected(); applyMode();
      syncMosaicDraft(previous);
      showDraft();
      return true;
    } catch (e) {
      if (ticket===inputTicket&&(!live||live())){
        if(onError)onError(e);
        else{feedback(e.message,true);inputLoadError=true;}
      }
    }
  }
  async function replaceGroupWithPair(fresh){
    // 退出编组后上限由 64 景变成 2 景。先用新目录核对，取消时不触碰相机和编组草稿。
    const owner=draft,solution=draft.solution,unchanged=transferGuard();
    const live=()=>unchanged()&&multi()&&draft.solution===solution&&!selectionPending;
    const kept=reason=>status(reason+"已保留原相机和多像对编组。",true);
    const accept=items=>{
      const marked=items.filter(i=>i.selected),pair=marked.filter(i=>eligible(i,"dem"));
      if(pair.length!==2){
        kept("切换到双景 DEM 需勾选 2 景 IMG 或 CUB，当前匹配 "+pair.length+" 景。");
        return false;
      }
      if(pair.some(i=>blockedRaster(i)||draft.disk.invalid?.has(i.id))){
        kept("勾选的影像有异常，请复查或重新勾选。");
        return false;
      }
      const skip=marked.length>2?"另有 "+(marked.length-2)+" 项不适用。":"";
      if(!confirm("改用本地勾选的 2 景原件？"+skip+"将解除改正相机绑定并清空本次主备编组。")){
        status("已取消载入，保留原相机和多像对编组。");
        return false;
      }
      detachSolution();
      draft.orders.pair=null;
      return true;
    };
    if(!live())return;
    if(fresh){
      if(!accept(entries))return;
      pickSelected();applyMode();
    }else if(!await reloadInputs(live,accept,e=>kept("目录读取失败。"+e.message+" ")))return;
    if(owner!==draft)return;
    markDraft();
    window.workbenchView.show("production-panel");
    feedback("已退出编组并解除相机绑定，改用 2 景本地原件。请核对左右片顺序。");
  }
  async function useCatalogSelection(navigate, replaceBatch=false, fresh=false, offer="") {
    if (selectionPending||starting) return;
    const disk=draft.disk;
    if(disk.loading){
      await disk.read;
      if(disk!==draft?.disk||disk.loading||selectionPending||starting)return;
    }
    if(multi())return navigate&&replaceGroupWithPair(fresh);
    const stage=mode(), previous=draft.orders[group()]??null;
    if (navigate) {
      invalidate(null);
      feedback("正在载入本地勾选的影像…");
      window.workbenchView.show("production-panel");
    }
    if ((!fresh&&!await reloadInputs())||disk!==draft?.disk||stage!==mode()||previous!==draft.orders[group()]) return;
    if(offer){
      if(offer!==mosaicOffer){
        feedback("勾选或处理目标已变化，请返回本地输入核对后再载入。",true);
        return;
      }
      el("mode").value="mosaic";
      el("mode").dispatchEvent(new Event("change",{bubbles:true}));
    }
    const marked=entries.filter(item=>item.selected), next=marked.filter(item=>selectable(item));
    const bad=marked.filter(i=>eligible(i)&&blockedRaster(i)),skipped=marked.length-next.length-bad.length;
    if (!next.length||next.length>limit()) {
      const required=mode()==="mosaic"?"月球正射 GeoTIFF":"IMG 或 CUB 影像";
      const problem=!marked.length?"本地输入中尚未勾选影像。":!next.length&&bad.length?
        skippedFiles(bad)+"。请先复查或重新勾选。":!next.length?
        `当前目标需要${required}。请更改目标或勾选后再点「载入目录勾选」。`:
        `勾选中有 ${next.length} 景符合当前类型，单次最多 ${limit()} 景。请减少勾选或在这里手动选择。`;
      invalidate(null);
      feedback(problem+(chosen.length?`已保留原来的 ${chosen.length} 景，未替换。`:""),!!marked.length);
      return;
    }
    // 明确载入时才可替换手选草稿。相同的一组文件保留左右片顺序和已绑定的控制网。
    const same=next.length===chosen.length&&next.every(i=>chosen.some(j=>j.id===i.id));
    if (!same&&chosen.length&&next.length>12&&chosen.length!==next.length&&!replaceBatch){
      feedback(`目录勾选 ${next.length} 景，每批最多 12 景。已保留本次 ${chosen.length} 景，点「分批载入」可替换。`);
      return;
    }
    if (!same&&chosen.length&&previous) {
      const warning=draft.network?"更换影像会解除当前控制网绑定。":"";
      if (!confirm(`用本地勾选的 ${next.length} 景替换本次处理的 ${chosen.length} 景？${warning}原文件保留。`)) {
        feedback("已保留本次处理的输入和顺序。");
        return;
      }
    }
    if (!same) {
      draft.orders[group()]=bad.length?next.map(i=>i.id):null;
      setChosen(next);
      drawInputs();
    }
    // 目录刷新可能已自动跟随勾选。与最近写入或排队的顺序比较，避免漏保存或重置手动左右片。
    if(!sameInputs(disk.pending?.form??disk.saved))markDraft();
    if(navigate||!fresh)initialHeaders();
    feedback(`已载入本地勾选的 ${next.length} 景。`+
      (bad.length?skippedFiles(bad)+"。":"")+
      (skipped?`另有 ${skipped} 项不适用于当前目标，未载入。`:"")+
      (isPair()&&next.length<2?"请补选右片。":isPair()?"请核对左右片顺序。":""));
  }
  $("catalog-process").addEventListener("click",()=>useCatalogSelection(true,false,false,mosaicOffer));
  el("mode").addEventListener("change",event=>{
    if(draft.solution?.batch&&mode()!=="dem"){
      if(draft.solution.batch.length&&el("mode").matches(":focus")&&!confirm("切换目标将解除多像对相机绑定并清空本次分组，继续吗？")){
        el("mode").value="dem";return;
      }
      el("crop-mode").value=draft.solution.previousScope||"auto";
      detachSolution();
    }
    draft.modeEdited=true;
    availablePage=0;
    invalidate("目标成果已更改");
    for (const name of confirmations) el(name).checked=false;
    syncGrid();
    const other=group()==="pair"?"images":"pair";
    if (group()!=="mosaic"&&!(group() in draft.orders)&&draft.orders[other])
      draft.orders[group()]=draft.orders[other].slice();
    if (loaded) pickSelected();
    applyMode();
    if(event?.isTrusted)initialHeaders();
  });
  el("filter").addEventListener("input",()=>turnPage(0));
  for(const type of ["input","change"]){
    el("res").addEventListener(type,()=>{
      draft.grid[gridKind()]=el("res").value;
      if(mode()==="dem")el("dem-res").value=el("res").value;
    });
    el("dem-res").addEventListener(type,()=>{draft.grid.dem=el("dem-res").value;});
  }
  el("clear").addEventListener("click",()=>changeChoice([]));
  el("reload").addEventListener("click",()=>reloadInputs());
  el("sync").addEventListener("click",()=>useCatalogSelection(false));
  el("batch-load").addEventListener("click",()=>useCatalogSelection(false,true));
  el("batch-size").addEventListener("input",()=>{invalidate();updateBatches();});
  el("batch-size").addEventListener("blur",()=>{
    const field=el("batch-size");
    if(!field.value&&!field.validity?.badInput){
      field.value=field.defaultValue||"12";
      updateBatches();
    }
  });
  el("tiling").addEventListener("input",()=>{
    delete draft.tileChoice;
    draft.followPartition=el("tiling").checked&&mode()!=="mosaic";
    invalidate();
  });
  function showCropFields() {
    el("windows").hidden=el("crop-mode").value!=="manual";
    el("auto").hidden=el("crop-mode").value!=="auto";
  }
  window.trialsUI.onChange(()=>{invalidate();applyMode();});
  el("crop-mode").addEventListener("change",()=>{invalidate();applyMode();});
  el("trial-auto").addEventListener("click",()=>{
    if(!trying()||el("crop-mode").disabled)return;
    el("crop-mode").value="auto";
    el("crop-mode").dispatchEvent(new Event("change",{bubbles:true}));
    el("crop-mode").focus();
  });
  el("bundle").addEventListener("input",showNetwork);
  el("defaults").addEventListener("click",()=>{
    for(const name of Object.keys(tuning))el(name).value="";
    invalidate("已恢复默认定标参数");markDraft();
  });
  for (const name of ["res","dem-res","ref-sun","ref-trace","blend","cal","ortho","spice","matching","bundle","margin",...Object.keys(tuning)])
    el(name).addEventListener("input",()=>invalidate());
  ["left","right"].forEach((side,i)=>el(side).addEventListener("input",()=>{
    if (chosen[i]) draft.windows.set(fileKey(chosen[i]),el(side).value);
    invalidate("匹配窗口已更改");
  }));

  function readOptions() {
    if (dirty || saving || selectionPending) throw Error("请先保存任务配置和目录更改。");
    if (!loaded) throw Error("尚未载入本地输入，请稍候或刷新。");
    if (draft.disk.loading||invalidDraftSource())throw Error("请等草稿核对完成，复查或移除异常输入后再检查方案。");
    if(rasterCheck||mode()==="mosaic"&&chosen.some(blockedRaster))throw Error("请先完成栅格复查或移除异常项。");
    const opts={mode:mode(),image_ids:chosen.map(i=>i.id)};
    const targets=window.targetsUI?.saved();
    if(targets)opts.target_version=targets.version;
    if(!isPair()&&mode()!=="mosaic"&&chosen.length>1){
      const size=batchSize();
      if(!Number.isInteger(size)||size<1||size>12)throw Error("每批景数请填写 1–12 之间的整数。");
      if(chosen.length>size)opts.batch_size=size;
    }
    if(draft.solution)opts.camera_solution={...draft.solution.ref};
    if(draft.solution?.change)opts.camera_change={...draft.solution.change};
    if(mode()!=="mosaic"&&!draft.network&&!draft.solution)for(const [name,key] of Object.entries(tuning)){
      const input=el(name);
      if(input.validity&&!input.validity.valid)throw Error("请检查 ISIS 定标参数 "+key);
      if(input.value)(opts.isis??={})[key]=["delta","rows"].includes(name)?Number(input.value):input.value;
    }
    if (!chosen.length) throw Error("请先添加本次输入。");
    if(multi())window.pairBatchUI.read(draft.solution,opts);
    else if (isPair() && chosen.length!==2) throw Error("请按左右片顺序选取两次不同观测的影像。");
    if (!el("res-field").hidden) opts.resolution_m=Number(el("res").value);
    if (!el("res-field").hidden&&draft.partitionScope)opts.partition_scope=draft.partitionScope;
    Object.assign(opts,localChecks(true));
    if (!el("res-field").hidden&&el("tiling").checked)opts.tile_size=mode()==="mosaic"?8192:tileEdge();
    if (!el("dem-field").hidden) opts.dem_resolution_m=Number(el("dem-res").value);
    if (!el("blend-field").hidden) opts.blend=el("blend").value;
    if (mode()==="mosaic") opts.confirm_ortho=el("ortho").checked;
    else if (mode()!=="calibrate") opts.confirm_calibrated=el("cal").checked;
    if (!el("spice-field").hidden) opts.nac_spice=el("spice").checked;
    if (isPair()) {
      opts.matching=el("matching").value;
      window.trialsUI.options(opts);
      opts.bundle=el("bundle").checked;
      if(draft.network) {
        if(!opts.bundle||el("crop-mode").value!=="full"||
           chosen.some((item,i)=>fileKey(item)!==draft.network.files[i]))
          throw Error("影像或平差设置与控制网不一致，请重新绑定。");
        opts.control_network={...draft.network.ref};
      }
    }
    if (isPair() && el("crop-mode").value==="auto") {
      opts.auto_margin=Number(el("margin").value);
      if (!Number.isInteger(opts.auto_margin)||opts.auto_margin<64||opts.auto_margin>8192)
        throw Error("每边外扩量请输入 64 至 8192 之间的整数。");
    }
    if (isPair() && el("crop-mode").value==="manual") {
      opts.windows=["left","right"].map(key=>{
        const items=el(key).value.trim().split(/[\s,，]+/);
        if (items.length!==4||items.some(v=>!/^\d+$/.test(v))) throw Error("请填写左右两个匹配窗口，每个窗口需要四个非负整数。");
        return items.map(Number);
      });
    }
    return opts;
  }

  function drawPlan(plan) {
    window.setupUI?.requirements?.(plan);
    const target=el("plan-body"), s=plan.snapshot;
    const stages=node("ol",undefined,"prod-steps"),process=node("details");
    process.id="prod-process-detail";
    for (const step of s.steps) {
      const row=node("li",step.label.replace(/^\d+ · /,""));
      row.title=step.tools.map(t=>t==="python"?"GDAL":t).join(" → "); stages.append(row);
    }
    process.append(node("summary",`处理顺序与命令 · ${s.steps.length} 步`),stages);
    const opt=s.options,summary=node("p",undefined,"prod-plan-summary");
    const title=opt.trial?window.trialsUI.describe(opt.trial):s.title;
    summary.append(node("strong",title));
    if(!opt.pairs)summary.append(" · "+s.images.length+" 景");
    if(opt.matching&&!opt.trial&&!opt.pair_methods)summary.append(" · 正式匹配 · "+window.trialsUI.name(opt.matching));
    if(opt.matching&&!s.control_network&&!s.camera_solution&&!opt.pairs)
      summary.append(opt.bundle?" · 自动双景相对平差":" · 不做双景平差");
    if(opt.auto_margin)summary.append(" · 每边外扩 "+opt.auto_margin+" 像元");
    target.replaceChildren(summary);
    target.parentElement.scrollTop=0;
    window.targetsUI?.drawPlan(target,s,plan.input_timing);
    if(plan.parallel_projections===2)target.append(node("p","同批影像可同时投影 2 景，按输入顺序保存。资源不足时逐景处理。暂停会等本组完成。","prod-note"));
    const names=new Set(s.steps.flatMap(step=>step.tools.filter(t=>t!=="python")));
    if(s.steps.some(step=>step.kind==="mosaic"))names.add("gdal_mosaic");
    if(s.matcher){
      names.add(s.matcher.name);
      target.append(node("p","自定义密集匹配 · "+s.matcher.title+" · 最大往返差 "+s.matcher.lr_px+" 像元"),
        node("code",s.matcher.argv.join(" "),"prod-match-argv"));
    }
    if(names.size){
      const tools=node("div",undefined,"button-row prod-command-links");
      tools.append(node("span","查看命令","muted"));
      for(const name of names)tools.append(button(name,()=>window.commandsUI.show(name)));
      process.append(tools);
    }
    if (!opt.trial&&opt.pair_methods)target.append(node("p","逐对匹配 · "+opt.pair_methods.map((k,i)=>(i+1)+" "+window.trialsUI.name(k||opt.matching)).join("，")));
    if(s.camera_solution){
      const correction=s.camera_solution.updated.some(c=>c.correction==="asp_translation")?"ASP 月固平移":"内嵌姿态已改正";
      const parts=s.camera_solution.components;
      target.append(node("p",parts?"跨组核对 "+parts.length+" 版相机 · "+s.camera_solution.surface.name:
        "联合平差相机版本 "+s.camera_solution.binding.id.slice(0,8)+" · "+correction+" · "+s.camera_solution.surface.name));
    }
    if(s.camera_review)window.cameraReview.describe(target,s.camera_review);
    if(s.options.pairs){
      const n=s.options.pairs.length,b=s.options.pairs.filter(p=>p.backup_for!=null).length;
      target.append(node("p",`${s.images.length} 景 · ${n-b} 主对 · ${b} 备用对。`+(s.options.trial?
        `本次仅比较 ${s.options.trial_pairs.length} 对的小窗。`:`每对独立保存，覆盖率按${s.options.partition_scope?"所选分区":"研究区"}统计。`)));
      if(s.options.backup_limits&&!s.options.trial){
        const p=s.options.backup_limits;
        target.append(node("p","启用备用 · "+[
          p.max_gap_m2!=null&&`无值缺口 > ${p.max_gap_m2} m²`,p.min_direct!=null&&`直接落点 < ${p.min_direct}%`,
          p.max_p95_m!=null&&`射线交会 P95 > ${p.max_p95_m} m`,p.max_lr_px!=null&&`左右差 > ${p.max_lr_px} px`
        ].filter(Boolean).join(" 或 ")));
      }
    }
    if (s.control_network) target.append(node("p",
      `全幅相对平差 · 控制网版本 ${s.control_network.version.slice(0,8)} · ${fmt(s.control_network.matches.length)} 对同名点`));
    for(const [key,value] of Object.entries(s.options.isis||{}))target.append(node("p",key+" = "+value));
    for (const [key,g] of Object.entries(s.grids)) {
      const name={Moon_North_Polar:"北极立体投影",Moon_South_Polar:"南极立体投影",
        Moon_Equidistant_Cylindrical:"等距圆柱投影"}[g.name];
      const kind=key==="dem"||s.options.mode==="dem"?"DEM":"影像";
      if(!s.options.trial)target.append(node("p",`${kind} · ${name} · ${g.width} × ${g.height} 像元 · ${g.resolution_m} 米/像元`));
      else if(kind==="DEM")target.append(node("p","试验统计格距 "+g.resolution_m+" 米/像元 · 只做比较，不生成 DEM 或 DOM"));
      if(g.partition_scope)target.append(node("p","局部生产 · "+scopeName(g.partition_scope)+" · 只统计所选范围","prod-warning"));
      if(g.tiling&&!s.options.trial)target.append(node("p",s.options.mode==="mosaic"?"按 512 × 512 像元镶嵌，统一输出":
        `分块 ${g.tiling.rows} 行 × ${g.tiling.cols} 列 · 最大边长 ${fmt(g.tiling.edge)} 像元，完成后合并`+
        (g.tiling.skipped?`。核心区计算 ${g.tiling.count} 块，跳过 ${g.tiling.skipped} 个空块。地形另保留插值邻域，合并空间按完整格网预留。`:"")));
    }
    const review=node("details");
    const verified=s.images.filter(im=>Object.keys(im.scene_kernels||{}).length);
    if(verified.length){
      const cached=verified.filter(im=>Object.values(im.scene_kernels).some(file=>file.source==="cache")).length;
      const origin=cached===verified.length?"本地核缓存":cached?"已接入的本地文件和缓存":"已接入的本地文件";
      target.append(node("p",verified.length+" 景已核实整景姿态和轨道，使用"+origin+"，这些文件无需下载。","prod-note"));
    }
    review.id="prod-input-detail";
    review.append(node("summary",`输入与工具 · 任务版本 ${s.revision} · 可用 ${bytes(plan.free_bytes)}`));
    const wholePair=opt.auto_margin&&!opt.pairs&&!opt.trial&&!opt.windows;
    review.append(node("p","运行需预留 "+bytes(s.budget.estimated_bytes)+"，含中间文件和安全余量。"+
      (wholePair?"自动裁切前按整景估算，最终图件仅覆盖输出网格。":"最终图件大小取决于输出范围、分辨率和压缩。"),"prod-note"));
    for (const image of s.images) {
      const level={edr:"原始 EDR",cdr:"定标 CDR · I/F",calibrated:"已定标",ortho:"用户确认的正射影像"}[image.level];
      const parts=[level,image.attached_camera?"已附加相机表":"",image.instrument,image.start,image.path].filter(Boolean);
      review.append(node("p",parts.join(" · ")));
      for (const file of Object.values(image.fallback||{})) review.append(node("p","备用核文件 "+file.path));
      for (const file of Object.values(image.lro_archive||{})) review.append(node("p",file.name+" · "+bytes(file.size)));
      for (const file of Object.values(image.scene_kernels||{})){
        const line=node("p",(file.source==="cache"?"已核实缓存 · ":"本地核 · ")+(file.name||file.relative_path||file.path));
        line.title=file.path;review.append(line);
      }
    }
    if (s.reference) review.append(node("p","参考 DEM · "+s.reference.path));
    review.append(node("p",s.environment.prefix+" · "+Object.keys(s.environment.tools).join("、")));
    if (s.budget.lro_bytes) {
      target.append(node("p","LRO 归档核文件共 "+bytes(s.budget.lro_bytes)+"，缓存校验通过的文件无需重复下载。","prod-warning"));
    }
    const extent=(plan.extent_warnings||[]).map(text=>node("p",text,"prod-warning"));
    if(s.reference&&extent.length)target.prepend(...extent);
    else target.append(...extent);
    const notes=new Set(plan.process_note_indices||[]);
    const initCamera=s.steps.some(step=>step.kind==="camera");
    for(const [i,line] of s.warnings.entries()){
      // Keep the reviewed snapshot intact. Newly initialized cameras are
      // available at matching time, not yet embedded in the source images.
      const warning=initCamera?line.replace(/^使用已有相机做双景匹配/,"先初始化相机，再做双景匹配"):line;
      if(notes.has(i))process.append(node("p",warning,"prod-note"));
      else target.append(node("p",warning,"prod-warning"));
    }
    const details=node("div",undefined,"prod-plan-details");
    details.append(process,review);
    target.append(details);
    if(plan.runnable)feedback(`${s.steps.length} 步 · 运行需预留 ${bytes(s.budget.estimated_bytes)} · 关闭窗口后可继续`);
    else planIssues(plan);
    el("queue").disabled=el("start").disabled=!plan.runnable;
  }

  async function editRegion(){
    const owner=draft,task=current;
    await flushDraft();
    if(owner!==draft||task!==current||$("production-panel").hidden)return;
    // 只在当前输入与参数原样返回时，为新配置版本续存这份草稿。
    owner.regionEdit={revision:task.revision,form:JSON.stringify(snapshotDraft())};
    if(window.workbenchView.editForProduction)window.workbenchView.editForProduction();
    else window.workbenchView.show("study-panel");
  }
  el("plan").addEventListener("click",async()=>{
    invalidate(null);
    if(needsArea())return editRegion();
    if(trying()){
      const issue=window.trialsUI.problem();
      if(issue){
        formIssue(issue[1]);
        el(issue[0]).scrollIntoView({block:"center"});
        el(issue[0]).focus({preventScroll:true});
        return;
      }
    }
    if(mode()==="mosaic"&&!el("ortho").checked){
      const check=el("ortho");
      check.setAttribute("aria-invalid","true");
      el("ortho-field").scrollIntoView({block:"nearest"});
      check.focus({preventScroll:true});
      formIssue("请先在「输出与参数」勾选确认正射级别和单位。");
      return;
    }
    if (needsReference()&&!current.reference_dem) {
      formIssue(trying()?"坡度选窗和预投影需要参考 DEM。请先绑定，或改用区内中心和直接匹配方法。":
        isPair()?"预投影需要参考 DEM。请先绑定，或改用直接匹配方法。":
        "当前处理需要参考 DEM。请选择本地 DEM 或检索 LOLA DEM，确认高程后绑定。");
      el("reference").scrollIntoView({block:"nearest"});
      el("local-dem").focus();
      return;
    }
    const ticket=++planTicket; checking=true;inputActions();
    try {
      feedback("正在检查标签、工具和磁盘空间…");
      const opts=readOptions();
      let tiles=null;
      if(opts.tile_size&&draft.followPartition&&!tileBox.hidden){
        const key=tileKey();
        tiles=await getTilePlan();
        if(ticket!==planTicket||key!==tileKey())return;
        if(tiles.revision!==current.revision)throw Error("任务已变化，请重新打开后检查分块。");
        opts.tile_size=tiles.tile_size;
        draft.tileChoice={key,edge:tiles.tile_size};
      }
      const result=await api(url()+"/plan","POST",opts);
      if (ticket!==planTicket) return;
      if (result.snapshot.revision!==current.revision) throw Error("配置已由其他窗口更新，请重开任务。");
      // 同路径重新登记会保留影像 ID。以本次核对过的底片为准，改正相机的输出另有路径。
      if(result.runnable&&isPair()&&!opts.pairs){
        const images=result.snapshot.images;
        if(!Array.isArray(images)||images.length!==2||images.some((image,i)=>
            image?.id!==opts.image_ids[i]||!samePairInput(opts.camera_solution?image.original:image,chosen[i])))
          throw Error("方案中的左右片与本次输入不一致。请刷新本地输入，核对影像版本和顺序后再检查方案。");
      }
      if(opts.mode==="mosaic"&&result.runnable){
        for(const item of chosen)if(rasterState(item)==="unknown")item.planHeaderRead=true;
        drawInputs();
      }
      drawPlan(result);
      if(tiles)tilePreview.replaceChildren(node("p",tileDescription(tiles)+" · 本次方案已固定 "+fmt(tiles.tile_size)+" 像元，调整分区后请重新检查。",tiles.edits||tiles.warning?"prod-warning":"prod-note"));
      if (result.runnable) checked={options:opts,hash:result.hash};
    } catch (e) {
      if (ticket===planTicket) {
        window.setupUI?.requirements?.(null,e.message);
        if(/科研环境|基础配置|定标数据|缺少.*kernels|接入.*ISISDATA|未找到.*GDAL/.test(e.message)&&!e.grid_issue){
          formIssue(e.message,button("检查基础配置",()=>window.setupUI.open()));
          return;
        }
        if (e.message.includes("请确认该 ShadowCam")) {
          el("cal-field").hidden=false;
          el("cal-field").scrollIntoView({block:"center"});
          el("cal").focus({preventScroll:true});
          formIssue(e.message);
          return;
        }
        if (e.grid_issue) showGridHelp(e.grid_issue);
        else feedback(e.message,true);
      }
    } finally {
      if (ticket===planTicket){checking=false;inputActions();}
    }
  });

  el("queue").onclick=()=>{
    try{
      if(starting||!checked||JSON.stringify(readOptions())!==JSON.stringify(checked.options))throw Error("请先按当前设置检查方案。");
      window.computeUI.add("production",checked);
    }catch(e){feedback(e.message,true);}
  };
  el("start").addEventListener("click",async()=>{
    const ticket=generation,payload=checked;
    if (starting||!checked) return;
    try {
      if (JSON.stringify(readOptions())!==JSON.stringify(checked.options)) throw Error("设置已更改，请重新检查。");
      starting=true;
      inputActions();feedback("正在创建独立的后台运行…");
      const started=await api(url(),"POST",payload);
      if (ticket!==generation) return;
      invalidate(null);
      feedback("已启动。可在「运行与成果」查看进度。");
      window.workbenchView?.showResults?.();
      await refresh(started.id);
    } catch (e) {
      if(ticket!==generation)return;
      if(!starting){invalidate();formIssue(e.message);return;}
      // 只在服务端明确未占到运行槽、当前方案仍原样时保留。入队和重试仍会重新检查哈希。
      if(e.status===409&&e.production_busy===true){
        if(checked===payload){
          slotBusy=true;
          feedback("已有任务运行中。本次未启动，可先加入队列，或等任务结束后再次启动。");
        }else formIssue("已有任务运行中。本次未启动。设置已更改，请重新检查方案。");
      }else{
        invalidate();
        if(!e.status||e.status>=500)formIssue("未确认启动结果。请先检查是否已有运行记录，避免重复提交。",
          button("查看运行与成果",()=>window.workbenchView.showResults()));
        else formIssue(e.message);
      }
    } finally {
      if (ticket===generation) {starting=false;inputActions();}
    }
  });

  async function preview(run,step,img,zoom) {
    zoom.disabled=true;
    img.alt=step.label+" · 正在读取预览";
    const unavailable=()=>{
      img.removeAttribute("src");
      img.alt="预览不可用，请检查成果文件";
      if(step.result?.validation&&zoom.title){
        zoom.title=img.alt;zoom.setAttribute("aria-label",img.alt);
      }
    };
    img.addEventListener("error",unavailable);
    img.addEventListener("load",()=>{
      img.alt=step.label+" 拉伸预览";
      img.title="按 2%–98% 分位拉伸，黑色为无数据。点击放大。";
      zoom.disabled=false;
    });
    try {
      const response=await fetch(`/api/${url()}/${run.id}/${step.id}/preview.png`,
        {headers:{Authorization:"Bearer "+sessionStorage.getItem("workbench-token")}});
      if (!response.ok) throw Error("预览不可用");
      const blob=await response.blob();
      if (!img.isConnected || run.task_id!==current.id || el("runs").value!==run.id) return;
      const link=URL.createObjectURL(blob); images.add(link); img.src=link;
    } catch (_) {
      unavailable();
    }
  }
  const cameras=run=>run.completed.filter(step=>step.kind==="camera"&&!run.invalid_steps?.[step.id]);
  el("register-network").addEventListener("click",()=>openNetwork(false));
  el("ground-network").addEventListener("click",()=>openNetwork(true));
  async function openNetwork(guided){
    const run=last,ticket=generation,btn=el(guided?"ground-network":"register-network");
    const epoch=taskTicket;
    const valid=()=>{
      if(!run||ticket!==generation||run.id!==el("runs").value||run.task_id!==current?.id||
          epoch!==taskTicket||$("workspace").dataset.view!=="results-panel")return false;
      if(!dirty&&!saving&&!selectionPending)return true;
      feedback("任务或输入选择正在更改。请保存并等待更新完成，再将相机带入控制网。",true,true);
      return false;
    };
    if(!valid()||active(run.status)||btn.disabled)return;
    const steps=cameras(run),ids=[];
    if(steps.length<2||steps.length!==run.snapshot.images.length)return;
    el("register-network").disabled=el("ground-network").disabled=true;
    const label=btn.textContent;
    try {
      for(const step of steps){
        if(!valid())return;
        btn.textContent=`正在核验并登记 ${ids.length+1} / ${steps.length} 景…`;
        const result=await api(`${url()}/${run.id}/${step.id}/register`,"POST",{});
        if(!result.product_id||result.errors.length)throw Error(result.errors.join("，")||"相机影像未登记");
        ids.push(result.product_id);
      }
      if(!valid())return;
      await loadCatalog();
      if(!valid())return;
      const plan=await api("tasks/"+run.task_id+"/analysis/smart-plan");
      const images=steps.map(step=>run.snapshot.images[run.snapshot.steps.find(s=>s.id===step.id)?.index]);
      const links=window.pairBatchUI.networkLinks(plan,images);
      if(valid()&&$("workspace").dataset.view==="results-panel")window.controlUI.useInputs(ids,links,guided?{run:run.id,version:run.hash}:null);
    } catch(error) {
      if(valid())feedback(`已登记 ${ids.length} / ${steps.length} 景。${error.message}`,true,true);
    } finally {
      el("register-network").disabled=el("ground-network").disabled=false;
      btn.textContent=label;
    }
  }
  function registeredButton(b,step) {
    b.disabled=false;
    b.textContent="已登记 · 在本地输入查看";
    delete b.dataset.register;
    b.dataset.locateInput=step.id;
  }
  function locateRegistered(run,step) {
    if(current?.id!==run.task_id||el("runs").value!==run.id)return;
    const path=run.directory+"/"+step.id+"/"+step.files.find(f=>f.role==="product").name;
    window.workbenchView.show("input-panel");
    catalogConditions={};$("catalog-search").value=path;
    $("catalog-search-form").requestSubmit();
  }
  async function register(run,step,b) {
    const ticket=generation;
    b.disabled=true; b.textContent="正在校验…";
    try {
      const result=await api(`${url()}/${run.id}/${step.id}/register`,"POST",{});
      if (ticket!==generation) return;
      if (result.errors.length) throw Error(result.errors.join("，"));
    } catch (e) {
      if (ticket===generation&&el("runs").value===run.id) {
        feedback(e.message,true,true); b.disabled=false; b.textContent="重新登记";
      }
      return;
    }
    registeredButton(b,step);
    run.registered_steps=[...(run.registered_steps||[]),step.id];
    if (el("runs").value===run.id) {
      const tip=step.kind==="dem"?"请在「更多操作」选择「设为参考地形」，检查覆盖范围，确认高程约定后绑定并保存。":
        step.kind==="geometry"?"这是球面投影影像，未消除地形位移。":"新引用默认未勾选。";
      feedback("已登记到本地输入。"+tip,false,true);
    }
    try {
      await loadCatalog();
    } catch (error) {
      if (ticket===generation&&el("runs").value===run.id)
        el("message").append(node("span","目录刷新失败，请稍后重试。"+error.message,"error"));
    }
  }
  function resultCard(run,step,selectedPeer) {
    if(step.kind==="trial"||step.kind==="trial_site"){
      const card=window.trialsUI.card(run,step);
      card.id="prod-result-"+step.id;card.tabIndex=-1;
      return card;
    }
    const card=node("article",undefined,"prod-result");
    card.id="prod-result-"+step.id;card.tabIndex=-1;
    const r=step.result, stats=r.raster||r.cloud, file=step.files.find(f=>f.role==="product");
    if(r.fusion)card.classList.add("tf-result");
    const thumbnail=step.files.find(f=>f.role==="preview");
    const invalid=run.invalid_steps?.[step.id];
    if (thumbnail&&!invalid) {
      const img=node("img");
      const zoom=button("",()=>{
        $("prod-large-img").src=img.src; $("prod-large-img").alt=img.alt;
        el("large-label").textContent=img.alt; el("large").showModal();
      });
      zoom.className="prod-zoom"; zoom.append(img); card.append(zoom);
      if(r.validation)window.heightCheckUI.previewBins(zoom,r.validation,run.snapshot.laser);
      preview(run,step,img,zoom);
    }
    const body=node("div");
    if((run.pair_results&&["dem","stereo"].includes(step.kind))||r.screening||r.fusion)body.append(node("div",step.label,"prod-note"));
    // The inspection already has a user-facing heading. Keep its file metadata
    // with the full output paths below and the two denominators side by side.
    const inspection=!!r.validation&&!invalid;
    let inspectionFile,gridSummary;
    // Every trial window produces a residuals.csv. Keep its pair and site visible.
    const bundleTitle=step.kind==="bundle"&&step.label&&
      (run.snapshot.options.trial||run.snapshot.options.pairs);
    if(!inspection)body.append(node("strong",bundleTitle?step.label:file.name));
    if(step.parallel_projections)body.append(node("div","并行投影 · 同组 "+step.parallel_projections.map(id=>{
      const item=run.snapshot.steps.find(s=>s.id===id);
      return run.snapshot.images[item?.index]?.product_id||id;
    }).join("、"),"prod-note"));
    if(step.node?.checked){
      const n=step.node;
      const origin=n.transport==="ssh"?"远程计算 · "+n.identity:"本机隔离节点";
      const trace=node("details",undefined,"prod-note");
      trace.append(node("summary",origin+" · 本机回读已通过"),
        node("p","发送 "+n.sent_files+" 个栅格（"+bytes(n.sent_bytes)+"），接收 "+n.received_files+" 个文件（"+bytes(n.received_bytes)+"）"),
        node("p","GDAL "+n.runtime.gdal+" · PROJ "+n.runtime.proj+" · 传输和计算共 "+n.seconds+" 秒"),
        node("p","算法 "+n.algorithm.slice(0,16)+" · 传输记录 "+n.transaction.slice(0,16)),
        node("p","已核对文件摘要、网格和覆盖统计。科学精度需按独立样本另验。"));
      if(n.reused_files||n.prefix_files)trace.append(node("p","中断后复用 "+n.reused_files+" 个完整栅格"+
        (n.prefix_files?"，另续传 "+n.prefix_files+" 个栅格（已核验 "+bytes(n.prefix_bytes)+"）":"")+"，共少传 "+bytes(n.reused_bytes)+"。"));
      if(n.input_files>n.sent_files+(n.reused_files||0)||n.output_files>n.received_files)
        trace.append(node("p","同内容去重 · 已按原用途还原 "+n.input_files+" 份输入和 "+n.output_files+
          " 份输出，双向共少传 "+bytes(n.input_bytes+n.output_bytes-n.sent_bytes-n.received_bytes-(n.reused_bytes||0))+"。"));
      body.append(trace);
    }
    if (invalid) body.append(node("p","成果失效 · "+invalid,"prod-invalid"));
    if (r.adjustment) {
      body.append(node("p","双景相对平差 · 重投影误差中位数（像元）"));
      for (const camera of r.adjustment) {
        const {initial,final}=camera;
        body.append(node("p",`${camera.product_id} · ${fmt(initial.median_px)} → ${fmt(final.median_px)} · 同名点 ${fmt(initial.count)} → ${fmt(final.count)}`));
      }
      if(r.control_network)body.append(node("p",
        `控制网版本 ${r.control_network.version.slice(0,8)} · 输入 ${fmt(r.control_network.count)} 对同名点 · 已保存 ASP 匹配文件`));
      body.append(node("p","同名点可能经过筛选，残差仅用于检查相对配准。"));
    } else {
      const units={display:"显示图 · 0–255",radiance:"辐亮度",iof:"I/F",m:"米",declared_ortho:"已声明的正射像元"};
      const statsText=[`${stats.width} × ${stats.height}`,bytes(file.size),units[r.unit],
        stats.resolution_m?`${stats.resolution_m} 米/像元`:null].filter(Boolean);
      const valid=`${r.validation?"有检验值的格网":r.cloud?"有效点":r.display?"显示像元":"有效像元"} ${fmt(stats.valid_pixels)} / ${fmt(stats.area_pixels)}`;
      if(r.fusion)statsText.push(valid);
      if(inspection){
        inspectionFile=[file.name,...statsText].join(" · ");
        gridSummary=valid+"（"+fmt(stats.coverage_percent)+"%）";
      }else if(!r.validation){
        body.append(node("p",statsText.join(" · ")));
        if(!r.fusion)body.append(node("p",`${valid} · ${fmt(stats.coverage_percent)}%`));
      }
    }
    if(r.display)window.domFusionUI.report(body,r.display,run,step,invalid);
    if(r.fusion||r.screening)window.terrainFusionUI.report(body,r,run,step,invalid);
    if(r.terrain_support)window.derivedTools.support(body,r,run,step,invalid);
    if(inspection)window.heightCheckUI.report(body,r.validation,run.snapshot.laser,card,run.snapshot.options,
      run.height_tendency,run.height_orbits,gridSummary,run.snapshot.validation);
    else if(r.validation)body.append(node("p","原检验记录已失效，无法核对点表和统计。请核对成果文件后重新检验。","prod-invalid"));
    if (stats?.sensor_quality&&!invalid) {
      const b=button("查看原像质量图",()=>window.sensorUI.show(
        `${url()}/${run.id}/${step.id}/sensor-quality`,file.name,card.querySelector("img")));
      b.dataset.quality=step.id; body.append(b);
    }
    if (r.sampling) body.append(node("p",`相机采样 ${r.sampling.measured} / ${r.sampling.requested} · ${{attached:"已有相机表",scaled_cdr:"已核验 I/F 的整型相机",embedded_jigsaw:"已核验联合平差相机",asp_translation:"原相机与配套 ASP 平移",spiceinit:"本地核索引",explicit_kplo:"显式指定 KPLO 核",explicit_lro:"NASA LRO 归档核"}[r.camera_method]}`));
    if(r.camera_method==="asp_translation")body.append(node("p","平移量 XYZ · "+r.translation_m.map(x=>fmt(x,4)).join(" / ")+" m · 已回读 "+r.measures_verified+" 个像点。登记 CUB 仅登记底片，使用改正请从控制网带入该相机版本。","muted"));
    if (r.sampling?.scope==="partial_terrain") {
      const {points,terrain_gaps:gaps,outside_output:outside}=r.sampling;
      if(gaps)body.append(node("p",`形状面缺少地形，${gaps} 个点未核验。请核对处理范围，必要时更换覆盖更大的参考地形后重新平差。`,"warning"));
      if(outside)body.append(node("p",`输出范围外有 ${outside} 个点未核验。视线在月面高程 ±25 km 内均远离本次正射范围。扩大范围后需重新检查相机。`,"warning"));
      const details=node("details");
      details.append(node("summary","查看未核验的原像位置（列、行，从 1 开始）"));
      for(const p of points.filter(p=>p.error||p.reason)){
        const reason=p.reason==="outside_output"&&p.bounds?`输出范围外，距边界至少 ${fmt(p.bounds.min_distance_m)} 米`:
          p.reason==="no_terrain_support"?"形状面无地形支撑":"交点未核验";
        details.append(node("p",`(${p.sample}, ${p.line}) · ${reason} · ${p.error||""}`));
      }
      body.append(details);
    }
    if (r.sampling?.trace) body.append(cameraTrace(r.sampling.trace));
    if (r.cloud) body.append(node("p",`${r.algorithm.toUpperCase().replace("_"," ")} · 平均交会误差 ${fmt(r.cloud.mean_intersection_error_m)} 米`));
    if (r.cloud?.inside_points!=null) {
      body.append(node("p",`研究区内 ${fmt(r.cloud.inside_points)} 点 · 直接落点的 DEM 像元 ${fmt(r.cloud.occupied_cells)} / ${fmt(r.cloud.region_cells)}`,r.cloud.inside_points?"":"prod-invalid"));
    }
    if (["dem","ortho","geometry","mosaic"].includes(step.kind)&&stats.valid_pixels<stats.area_pixels)
      body.append(node("p",`研究区有 ${fmt(stats.area_pixels-stats.valid_pixels)} 个像元缺测，已保留为 NoData。`,"prod-gap"));
    if(r.cloud?.direct_percent!=null)window.trialsUI.appendStats(body,r.cloud,r);
    if (r.windows) {
      r.windows.forEach((window,i)=>{
        const loc=r.locations?.[i], count=loc?` · 反算 ${loc.projected}/${loc.requested} 点 · 片内 ${loc.inside} 点`:"";
        body.append(node("p",`${i?"右片":"左片"}窗口 ${window.join(", ")}${count}`));
      });
    }
    if (r.intersection_error_m) body.append(node("p",`高程 ${fmt(stats.min)} 至 ${fmt(stats.max)} 米 · 平均交会误差 ${fmt(r.intersection_error_m.mean)} 米`));
    if (r.blend) body.append(node("p",`${r.blend==="first"?"首个有效值":"均值"} · 重叠像元 ${fmt(stats.overlap_pixels)}`));
    if (r.reused_stages) body.append(node("p",`续算复用了前 ${r.reused_stages} 个立体子阶段`));
    if (stats?.reused_tiles) body.append(node("p",`续算复用了 ${stats.reused_tiles}/${stats.tile_count} 个镶嵌分块`));
    const info=node("details"); info.append(node("summary","成果路径与 SHA-256"));
    if(inspectionFile)info.append(node("p",inspectionFile));
    if(!invalid&&step.kind==="dem"&&step.files.some(file=>file.role==="interpolation")){
      if(run.snapshot.options.mode==="stereo_dom"&&!run.snapshot.raster_alignment&&!run.snapshot.upstream)
        body.append(node("p","旧版裁切可能使 DEM 额外平滑。用于高程分析前，建议按原方案重新运行并核对结果。","hint"));
      info.append(node("p","再次正射投影时，优先选带缓冲的 DEM。它保留了研究区边缘外的高程，供投影插值使用。","muted"));
    }
    for (const item of step.files.filter(f=>f.role!=="preview"))
      info.append(node("pre",`${item.role==="interpolation"?"带缓冲的 DEM · ":""}${run.directory}/${step.id}/${item.name}\n${item.sha256}`));
    body.append(info);
    if(!invalid)window.resultView?.action(run,step,body,selectedPeer);
    if(!invalid&&r.fusion)window.derivedTools.ortho(body,run,step,active(run.status));
    if(r.candidate&&step.kind==="dem")body.append(node("p","这是含外扩的临时候选，仅供复核。请用下方重新融合后的 DEM 登记或检查精度。","hint"));
    if(!invalid&&!r.candidate&&step.kind==="dem")window.heightCheckUI.action(body,run,step,active(run.status));
    if (!invalid&&!r.candidate&&!["reference","stereo","bundle","terrain_pair","height_check","dom_fusion"].includes(step.kind)&&(!r.fusion||stats.valid_pixels)) {
      const b=button(r.camera_method==="asp_translation"?"仅登记未改正的底片":"登记到本地输入",
        ()=>b.dataset.locateInput?locateRegistered(run,step):register(run,step,b));
      if(run.registered_steps?.includes(step.id))registeredButton(b,step);
      else b.dataset.register=step.id;
      body.append(b);
    }
    card.append(body);
    return card;
  }
  function drawRun(run) {
    window.targetsUI?.drawReport(run.target_report,run);
    el("detail").hidden=false; el("empty").hidden=true;
    window.resultAssessment?.draw(run);
    const busy=active(run.status);
    const skipped=new Set(run.standby||[]), damaged=Object.keys(run.invalid_steps||{});
    const applicable=run.count-skipped.size;
    const phase=run.status==="succeeded"&&damaged.length?"已运行完毕 · 成果需检查":runPhase(run);
    const pending=pendingControls.get(run.id);
    const headline=`${phase} · ${run.completed.length}/${applicable} 步 · 版本 ${run.revision}${run.snapshot.options.mode==="height_check"?" · 样本检验，不能推断全区精度":""}`;
    if(el("state").textContent!==headline)el("state").textContent=headline;
    const cp=run.checkpoint, kind=run.snapshot.steps.find(step=>step.id===run.active_step)?.kind;
    const projecting=busy&&run.projection_steps?.length;
    const waitFor=projecting?"本组投影":kind==="stereo"?"当前立体子阶段":kind==="mosaic"||cp?.kind==="dem"||cp?.kind==="ortho"?"当前分块":
      run.activity?.startsWith("下载 LRO 核文件")?"当前下载块":"本步";
    el("register-network").hidden=busy||run.snapshot.images.length<2||run.snapshot.images.length>64||cameras(run).length!==run.snapshot.images.length;
    el("ground-network").hidden=el("register-network").hidden||!["ortho","dom"].includes(run.snapshot.options.mode)||
      run.completed.filter(s=>s.kind==="ortho"&&!run.invalid_steps?.[s.id]).length!==run.snapshot.images.length;
    el("progress").max=applicable;
    el("progress").value=run.completed.length+(cp?Math.min(.99,cp.completed/cp.total):0);
    el("pause").textContent=run.request==="pause"?"已请求暂停":waitFor+"完成后暂停";
    el("pause").hidden=el("cancel").hidden=!busy;
    el("pause").disabled=!!run.request||!!pending;
    el("cancel").disabled=run.request==="cancel"||!!pending;
    const recheck=!busy&&run.recheck_count>0;
    const branched=!!run.pair_results||!!run.trial_comparison?.groups||!!run.trial_comparison?.windows;
    const trialFinished=run.snapshot.options.trial&&run.completed.length===run.snapshot.steps.length&&
      ["failed","partial"].includes(run.status)&&!damaged.length;
    el("resume").hidden=busy||!!trialFinished||(run.status==="succeeded"&&!recheck&&!(branched&&damaged.length));
    el("resume").disabled=!!pending||run.revision!==run.current_revision;
    el("resume").textContent=recheck?(run.status==="succeeded"?"复核输入与成果":"复核输入并继续"):
      run.status==="paused"?"继续运行":"核验并重试";
    el("open").hidden=!window.webkit?.messageHandlers?.openResults;
    // 已在摘要中列出每景，仅保留工具名、保存进度和特殊提示。
    let activity=run.activity||"";
    if (projecting) {
      const parts=activity.replace(/^并行投影 · /,"").split(" ｜ ");
      const steps=run.projection_steps.map(id=>run.snapshot.steps.find(s=>s.id===id));
      if(parts.length===steps.length&&parts.every((part,i)=>steps[i]&&part.startsWith(steps[i].label)))
        activity=parts.map((part,i)=>"第 "+(steps[i].index+1)+" 景"+part.slice(steps[i].label.length)).join("  ｜  ");
    }else if(busy&&run.active_step){
      const step=run.snapshot.steps.find(s=>s.id===run.active_step);
      if(step&&activity.startsWith(step.label))activity=activity.slice(step.label.length).replace(/^ · /,"");
    }
    if (!busy&&activity===states[run.status]) activity="";
    const saved=cp?` · 已保存 ${cp.label} ${cp.completed}/${cp.total}（${bytes(cp.bytes)}）`+(cp.reused?` · 已复用 ${cp.reused}`:""):"";
    const elapsed=busy&&run.command_started_at?Math.max(0,Math.floor((Date.now()-Date.parse(run.command_started_at))/1000)):0;
    const duration=elapsed>=5?` · 已运行 ${Math.floor(elapsed/60)} 分 ${elapsed%60} 秒`:"";
    el("activity").textContent=(activity+duration+saved+(run.revision!==run.current_revision?" · 当前为历史配置，请按新版本重新检查方案。":"")).replace(/^ · /,"");
    el("activity").hidden=!el("activity").textContent;
    const invalid=damaged;
    const problem=invalid.length&&!recheck&&!(busy&&run.recheck_pending)?window.productionProgress.issue(run):null;
    const issue=busy&&run.recheck_pending?"正在复核文件内容，完成前暂不能使用原成果。":
      recheck?`${run.recheck_count} 景文件状态时间变化，路径、大小和内容修改时间一致。可复核 SHA-256 和已完成步骤，核对通过后复用原成果。`:
      problem?.message||"";
    el("error").textContent=[run.error,issue].filter(Boolean).join(" ");
    if(!busy&&problem?.number)el("error").append(button("查看第 "+problem.number+" 步",problem.open));
    if (invalid.length&&!branched&&!recheck) el("resume").disabled=true;
    window.pairBatchUI.results(run,busy,control);
    window.cameraChange.actions(run,busy);
    window.terrainFusionUI.actions(run,busy);
    window.domFusionUI.actions(run,busy);
    window.resultRefresh?.actions(run,busy);
    window.trialsUI.compare(run,busy,applyTrial);
    window.productionProgress.draw(run,busy,waitFor);
    const changedPeers=run.snapshot.options.mode==="height_check"&&heightMenu!==drawnHeightMenu;
    if (!last||last.id!==run.id||changedPeers||active(last.status)!==busy||last.completed.length!==run.completed.length||
        last.attempt!==run.attempt||run.completed.some((step,i)=>last.completed[i].id!==step.id)||
        JSON.stringify(run.registered_steps)!==JSON.stringify(last.registered_steps)||
        JSON.stringify(run.invalid_steps)!==JSON.stringify(last.invalid_steps)) {
      const peer=changedPeers&&last?.id===run.id?el("results").querySelector(".rv-spot-revisions select")?.value:null;
      releaseImages();
      el("results").replaceChildren(...run.completed.slice().reverse().map(step=>resultCard(run,step,peer)));
      drawnHeightMenu=heightMenu;
    }
    const snap=run.snapshot;
    el("path").textContent=[run.directory,...snap.images.map(i=>i.path),snap.reference?.path,
      "方案 SHA-256 "+run.hash,...snap.warnings].filter(Boolean).join("\n");
    el("log").textContent=run.log_tail||"暂无工具输出";
    last=run;
  }

  function history(items,id) {
    // 轮询期间保留已打开的下拉菜单和焦点。只在选项实际变化时替换内容。
    const select=el("runs"), links=el("running");
    const labels=items.map(s=>[s.id,s.title,s.created_at,s.status,s.request,s.adopted,s.matching,s.trial_bundle,s.relative_adjustment,s.stereo_pair,
      s.height_dem,s.height_matching,s.height_adjustment,s.height_sampling,s.height_diameter,s.height_sampling_source,s.height_basis]);
    const stamp=JSON.stringify(labels);
    if(historyOptions!==stamp){
      // 在当前成果不变、另一版检验完成或失效时，同点对照也要同步。
      const titles=new Set(items.filter(s=>s.height_dem).map(s=>s.title));
      heightMenu=JSON.stringify(labels.filter((_,i)=>titles.has(items[i].title)&&items[i].status==="succeeded"));
      const methods={asp_bm:"BM",asp_mgm:"MGM",local_mgm:"局部 MGM",map_bm:"预投影 BM",map_mgm:"预投影 MGM",custom:"自定义匹配"};
      const counts=new Map();
      for(const row of items)counts.set(row.title,(counts.get(row.title)||0)+1);
      select.replaceChildren(...items.map(row=>{
        const when=new Date(row.created_at).toLocaleString("zh-CN");
        const relative=flag=>flag===true?"双景平差":flag===false?"未追加平差":"";
        const parent=row.height_dem?[methods[row.height_matching],relative(row.height_adjustment),"DEM "+row.height_dem.slice(0,8)].filter(Boolean).join(" · "):"";
        const adjustment=methods[row.matching]?relative(row.relative_adjustment):"";
        const sampling=parent?window.heightCheckUI?.sampling?.(row.height_diameter,row.height_sampling_source||"unknown"):"";
        const trial=row.trial_bundle===true?"试窗平差":row.trial_bundle===false?"未追加平差":"";
        const parts=[trial,row.adopted?"已采用 v"+row.adopted:"",parent,sampling,methods[row.matching],adjustment,
          counts.get(row.title)>1?row.id.slice(0,8):"",row.title,runPhase(row),when];
        const opt=new Option(parts.filter(Boolean).join(" · "),row.id);
        opt.dataset.title=row.title;opt.dataset.status=row.status;
        if(methods[row.matching])opt.dataset.method=methods[row.matching];
        if(adjustment)opt.dataset.adjustment=adjustment;
        if(row.stereo_pair&&typeof row.relative_adjustment==="boolean"){
          opt.dataset.stereoPair=row.stereo_pair;
          opt.dataset.stereoBundle=String(row.relative_adjustment);
        }
        if(parent){opt.dataset.heightDem=parent;opt.dataset.heightParent=row.height_dem;}
        if(row.height_sampling)opt.dataset.heightSampling=row.height_sampling;
        if(Number.isFinite(row.height_diameter))opt.dataset.heightDiameter=String(row.height_diameter);
        if(row.height_basis){
          opt.dataset.heightPoints=row.height_basis.points;
          if(row.height_basis.kind)opt.dataset.heightKind=row.height_basis.kind;
          opt.dataset.heightUse=row.height_basis.use;
          opt.dataset.heightAlgorithm=row.height_basis.algorithm;
        }
        if(sampling)opt.dataset.heightMode=sampling;
        if(row.height_sampling_source)opt.dataset.heightSource=row.height_sampling_source;
        return opt;
      }));
      historyOptions=stamp;
    }
    select.disabled=!items.length;
    select.hidden=!items.length;
    el("history-tools").hidden=!items.length&&!id&&!el("history-issues").textContent;
    emptyActions();
    if(select.value!==(id||""))select.value=id||"";
    select.title=select.selectedOptions?.[0]?.label||"";
    const others=items.filter(r=>active(r.status)&&r.id!==id);
    const keys=others.map(r=>r.id).join(" ");
    if(links.dataset.ids!==keys||links.children.length!==others.length){
      links.dataset.ids=keys;
      links.replaceChildren(...others.map(row=>button("",()=>{
        feedback("",false,true);refresh(row.id);
      })));
    }
    others.forEach((r,i)=>{
      const progress=Number.isInteger(r.finished)?" · 已保存 "+r.finished+" 步":"";
      links.children[i].textContent="查看"+(r.request?"后台任务":"正在运行的任务")+" · "+r.title+" · "+runPhase(r)+progress;
    });
    links.hidden=!others.length;
  }

  async function refresh(preferred) {
    clearTimeout(timer);
    let menu;
    const ticket=++historyTicket;
    // 在暂停或继续尚未应答时查看另一条记录，列表可能仍是操作前的状态。
    const pendingAtRead=pendingControls.size>0;
    const requested=preferred||el("runs").value||draft.runId;
    if(requested&&last&&last.id!==requested){
      // Do not leave the previous history entry's action buttons usable
      // while the next list and its detail are loading.
      clearRun();
      el("empty").hidden=true;
      el("register-network").disabled=el("ground-network").disabled=false;
    }
    try {
      const {items,issues=[],versions}=await api(url());
      if (ticket!==historyTicket) return;
      menu={items,versions};
      watchingRuns=items.some(row=>active(row.status));
      const id=items.find(s=>s.id===requested)?.id||(!requested&&(items.find(s=>s.adopted)?.id||items[0]?.id));
      el("history-issues").textContent=issues.join("。");
      el("history-issues").hidden=!issues.length;
      history(items,id);
      if(!id||last?.id!==id){
        clearRun();
        el("empty").hidden=!!(requested||items.length||issues.length);
      }
      if(requested&&!id)throw Error("指定的运行记录缺失或无法核对，请从上方重新选择。");
      const record=id?await api(url()+"/"+id):null;
      if (ticket!==historyTicket) return;
      if(record&&(record.id!==id||record.task_id!==current?.id))throw Error("运行与所选任务不符，请重新查看。");
      const row=items.find(item=>item.id===id);
      if(record&&(row.status!==record.status||(row.request??null)!==(record.request??null))){
        // 两次读取之间可能刚好启动或停止。按后到的详情同步下拉菜单和轮询。
        row.status=record.status;row.request=record.request;
        history(items,id);
      }
      // 查看历史记录时，侧栏依然显示正在后台执行的运行。
      const running=items.find(row=>active(row.status));
      watchingRuns=!!running;
      const tracked=running||items.find(row=>row.id===reportedRun?.id&&active(reportedRun.status))||items[0];
      const run=tracked?.id===record?.id?record:tracked;
      if (run&&(run.id!==reportedRun?.id||run.status!==reportedRun.status)) {
        reportedRun={id:run.id,status:run.status};
        document.dispatchEvent(new CustomEvent("workbench-run",{detail:{taskId:current.id,status:run.status}}));
      }
      if(record)drawRun(record);
      if(record?.trial_context)window.trialsUI.baseline(record,items,rid=>api(url()+"/"+rid),
        ()=>ticket===historyTicket&&current?.id===record.task_id&&last===record&&el("runs").value===id);
      window.workflowProduct?.show(record,versions,items,refresh);
      if(historyLoadError)feedback("",false,true);
      if (watchingRuns||pendingAtRead||pendingControls.size) timer=setTimeout(()=>refresh(),1800);
      return record;
    } catch (e) {
      if (ticket!==historyTicket) return;
      el("history-tools").hidden=false;
      el("empty").hidden=true;
      window.workflowProduct?.clear();
      window.resultAssessment?.clear();
      if(menu?.versions)window.workflowProduct?.show(null,menu.versions,menu.items,refresh);
      feedback(e.message,true,true);historyLoadError=true;
      el("detail").hidden=true;
      if(watchingRuns||pendingAtRead||pendingControls.size||last&&active(last.status))
        timer=setTimeout(()=>refresh(requested),4000);
    }
  }

  const showingRun=()=>last&&last.task_id===current?.id&&el("runs").value===last.id&&!el("detail").hidden;
  async function control(action,trigger) {
    if (!showingRun()||pendingControls.has(last.id)) return;
    if (!trigger&&(el(action).hidden||el(action).disabled))return;
    if ((action==="resume"||action.startsWith("retry-"))&&dirty) return feedback("当前有未保存的更改，请先保存任务。",true,true);
    if (action==="cancel"&&!confirm("取消这次后台运行？当前步骤会终止，已完成的成果保留。")) return;
    const id=last.id, ticket=generation;
    pendingControls.set(id,action);
    for(const button of [el("pause"),el("resume"),el("cancel")])button.disabled=true;
    if(trigger)trigger.disabled=true;
    try {
      await api(`${url()}/${id}/${action}`,"POST",{});
      if (ticket===generation&&el("runs").value===id) feedback("",false,true);
    } catch (e) {
      if (ticket===generation&&el("runs").value===id) feedback(e.message,true,true);
    } finally {
      if(ticket===generation){
        pendingControls.delete(id);
        if(el("runs").value===id&&last?.id===id)await refresh(id);
      }
      if(trigger?.isConnected)trigger.disabled=false;
    }
  }
  for (const action of ["pause","resume","cancel"]) el(action).addEventListener("click",()=>control(action));
  el("runs").addEventListener("change",()=>{
    el("runs").title=el("runs").selectedOptions?.[0]?.label||"";
    feedback("",false,true);refresh();
  });
  el("refresh").addEventListener("click",()=>{feedback("",false,true); refresh();});
  el("open").addEventListener("click",event=>{
    if (event.isTrusted&&showingRun())
      window.webkit?.messageHandlers?.openResults?.postMessage(current.id+"/"+last.id);
  });
  el("export").addEventListener("click",()=>{
    if (!showingRun()) return;
    const link=URL.createObjectURL(new Blob([window.recordJSON.stringify(last)],{type:"application/json"}));
    const a=node("a"); a.href=link; a.download="production-report.json";
    document.body.append(a); a.click(); a.remove();
    setTimeout(()=>URL.revokeObjectURL(link),60000);
  });
  // 带入时要重读输入。任务、原页面或处理草稿已变时，迟到的回复不应再改写表单。
  function transferGuard(source){
    const owner=draft,task=current,revision=task.revision,visit=generation,ticket=planTicket;
    const view=$("workspace").dataset.view;
    return ()=>owner===draft&&task===current&&revision===current.revision&&visit===generation&&
      ticket===planTicket&&view===$("workspace").dataset.view&&!starting&&!checking&&
      !draft.disk.loading&&(!source||!dirty&&!saving&&!selectionPending&&source());
  }
  function replacesInputs(ids){
    return (draft.disk.has||draft.disk.pending||checked||draft.orders[group()])&&chosen.length&&
      (chosen.length!==ids.length||chosen.some((r,i)=>r.id!==ids[i]));
  }
  function differentTrial(o){
    if(draft.disk.error||draft.disk.stale||draft.network)return true;
    if(!draft.disk.has&&!draft.disk.pending&&!draft.modeEdited&&!checked&&!draft.solution)return false;
    // 服务端快照补齐缺省值，键的顺序也可能不同。只比较将被替换的输入和处理参数。
    const serialize=v=>JSON.stringify(v,(_,value)=>value&&typeof value==="object"&&!Array.isArray(value)?
      Object.fromEntries(Object.keys(value).sort().map(k=>[k,value[k]])):value);
    try{
      const now=readOptions();
      if(o.trial_pairs&&!now.trial_pairs&&now.pairs)now.trial_pairs=now.pairs.map((_,i)=>i);
      return !now.trial||["image_ids","mode","resolution_m","dem_resolution_m","blend","tile_size","partition_scope",
        "camera_solution","matching","map_spacing_m","custom_match","windows","auto_margin","isis","bundle",
        "trial","pairs","trial_pairs","backup_limits"].some(k=>serialize(now[k]??null)!==serialize(o[k]??null));
    }catch{return true;}
  }
  // 试匹配快照只包含参试算法。正式方法跟随同版相机、同向左右片及其主对，不跟随行号。
  function trialPairMethods(o,choices,rows){
    const previous=new Map();
    const identity=window.trialsUI.pairKey;
    for(const pair of rows)if(pair.method)previous.set(identity(pair,rows),pair.method);
    // null 表示未指定，空字符串才是用户明确要求沿用统一设置。
    return o.pairs.map((pair,i)=>{
      const selected=o.trial_pairs.includes(i)?choices?.[i]:null;
      return (selected??previous.get(identity(pair,o.pairs)))||null;
    });
  }
  let preparingView=null;
  async function prepareBundleTrial(run){
    // 同一运行的诊断卡片可能在目录读取期间重新绘制。
    if(preparingView===runView)return;
    const view=preparingView=runView;
    try{await applyTrial(run,null,"probe");}
    finally{if(preparingView===view)preparingView=null;}
  }
  async function applyTrial(run,key,action){
    const probe=action==="probe",adjust=probe||action==="adjust";
    const restoreAll=adjust||action==="restore",retry=restoreAll||action==="retry";
    if(!retry&&action!=="formal")throw Error("请重新选择试匹配操作。");
    const target=targetVersion(),view=runView;
    const live=()=>view===runView&&!el("detail").hidden&&run.task_id===current?.id&&
      run.revision===current.revision&&el("runs").value===run.id&&
      last?.id===run.id&&last.hash===run.hash&&last.attempt===run.attempt&&last.status===run.status&&
      last.updated_at===run.updated_at&&!active(last.status)&&!Object.keys(last.invalid_steps).length&&
      (last.current_revision??run.revision)===run.revision&&target===targetVersion();
    if(!live()||dirty||saving||selectionPending||Object.keys(run.invalid_steps).length)
      throw Error("任务或输入已经变化，请先按当前版本重新检查。");
    let o=run.snapshot.options,rangeChange="";
    if(probe){
      if(o.trial||run.status!=="succeeded"||!["asp_bm","asp_mgm","local_mgm"].includes(o.matching)||run.snapshot.camera_solution||
         run.snapshot.binding||target!==(o.target_version||0))
        throw Error("成图设置或目标已变化，请在影像处理中核对。");
      // 中心试窗必须自动定位。原全幅或手动窗口不能直接用来做同窗对照。
      if(o.windows||o.auto_margin==null){
        const margin=Number(defaults(current).margin);
        rangeChange="原版用"+(o.windows?"手动窗口":"两景全幅")+"，本次改为自动定位，每边外扩 "+margin+
          " 像元。带入正式方案也将沿用自动定位，不能与原版作同窗对照。";
        o={...o,windows:null,auto_margin:margin};
      }
      o={...o,trial:{zone:"center",width_m:256,methods:[o.matching]}};
    }
    if(adjust&&!window.trialsUI.canTryBundle(o))
      throw Error("本次试验不支持追加双景相对平差，请核对输入和相机版本。");
    const targetChanged=(o.target_version||0)!==target;
    if(o.trial_pairs&&targetChanged)throw Error("生产目标已变化，请按当前目标重新核对像对。");
    if(probe){
      const scope=o.partition_scope?"原分区（"+scopeName(o.partition_scope)+"）":"研究区";
      if(!confirm("用本版两景和 "+window.trialsUI.name(o.matching)+" 替换处理草稿，在"+scope+
        "准备中心 256 米试匹配并勾选双景相对平差？"+rangeChange+"不会启动计算。"))return;
    }else if(targetChanged||differentTrial(o)){
      const scope=o.partition_scope?scopeName(o.partition_scope):"完整研究区";
      if(!confirm((targetChanged?"生产目标已变化。":"当前处理草稿与本次试验不同。")+"用试验的输入和参数替换草稿？"+
        (adjust?"将勾选双景相对平差，仍为试匹配。":retry?"载入后仍为试匹配。":"将带入正式设置，范围为"+scope+"。")+"不会启动计算。"))return;
    }
    const ref=draft.solution?.ref;
    const sameCamera=o.camera_solution?["id","run_id","version","solution_sha256"].every(k=>
      ref?.[k]&&ref[k]===o.camera_solution[k]):!ref&&!draft.network&&
      chosen.length===o.image_ids.length&&chosen.every((im,i)=>im.id===o.image_ids[i]);
    // 未参试的自定义方法也有正式参数。先保存当前值，载入时仍由命令库核对程序定义。
    const custom=o.custom_match??(sameCamera?window.trialsUI.values().custom:null);
    const methods=o.trial_pairs?trialPairMethods(o,retry?null:key,sameCamera&&multi()?draft.solution.batch:[]):null;
    // 试匹配没有用到的 DEM 也可能被正式方案的备用对引用。重读目录时一起核对。
    const reference=draft.reference;
    const checkDem=!!run.snapshot.reference||!retry&&
      (methods?[o.matching,...methods]:[key]).some(k=>k?.startsWith("map_"));
    const unchanged=()=>live()&&(!checkDem||reference===undefined||reference===draft.reference);
    if(o.trial_pairs){
      const cameras=run.snapshot.images.map((im,i)=>({image_id:im.id,sensor:im.sensor,product_id:im.product_id,
        group:run.snapshot.camera_solution.updated[i].group}));
      const replay={impact:{revision:run.revision},live:unchanged,
        options:{...o,pair_methods:methods},trialPicks:retry?key:o.trial_pairs.length<o.pairs.length?o.trial_pairs:null,
        receipt:run.snapshot.camera_review};
      await useSolution(o.image_ids,"multi",o.camera_solution,cameras,replay);
      el("zone").value=o.trial.zones?"many":o.trial.zone;
      el("size-m").value=o.trial.width_m;
      window.trialsUI.restore({trial:retry,methods:o.trial.methods,zones:o.trial.zones,custom});
      invalidate(null);applyMode();markDraft();
      const batchScope=o.trial_pairs.length<o.pairs.length?
        "试验只选了 "+o.trial_pairs.length+" 对，正式方案包含全部 "+o.pairs.length+" 对。":"";
      feedback(retry?"已载入第 "+(key[0]+1)+" 对的重试设置，请核对方法并检查方案。":
        batchScope+"已带入相机和逐对方法。未指定的像对保留同版同组的原方法，其余沿用统一设置。请检查正式方案。");
      el("pair-batch").scrollIntoView({block:"nearest"});
      return;
    }
    if(o.camera_solution)await useSolution(o.image_ids,o.mode,o.camera_solution,[],null,null,unchanged,true);
    else await selectPair(o.image_ids,null,undefined,unchanged,o.mode,run.snapshot.images||[]);
    importGrid(o);
    if(o.blend)el("blend").value=o.blend;
    el("matching").value=retry?(o.matching??el("matching").value):key;
    el("bundle").checked=adjust||o.bundle;
    draft.followPartition=false;
    draft.partitionScope=o.partition_scope;
    el("tiling").checked=!!o.tile_size;
    draft.tileChoice=o.tile_size?{key:tileKey(),edge:o.tile_size}:null;
    el("zone").value=o.trial.zones?"many":o.trial.zone;
    if(o.trial.width_m!=null)el("size-m").value=o.trial.width_m;
    if(o.map_spacing_m!=null)el("map-m").value=o.map_spacing_m;
    el("crop-mode").value=o.windows?"manual":"auto";
    if(o.windows){
      for(const [i,side] of ["left","right"].entries()){
        el(side).value=o.windows[i].join(", ");
        draft.windows.set(fileKey(chosen[i]),el(side).value);
      }
    }else el("margin").value=o.auto_margin;
    for(const [name,option] of Object.entries(tuning))el(name).value=o.isis?.[option]??"";
    window.trialsUI.restore({trial:retry,methods:retry&&!restoreAll?[key]:o.trial.methods,zones:o.trial.zones,custom});
    el("cal").checked=false;el("spice").checked=false;
    invalidate(null);applyMode();markDraft();
    const scope=o.windows?"保留原手动窗口":o.partition_scope?"沿用所选分区":"按完整研究区定位";
    const result=run.trial_comparison;
    const basis=result?.method===key&&(result.windows||result.eligible>1)?
      (result.windows?"多窗推荐":"本窗推荐"):"手动选用";
    const note=probe?"已准备中心 256 米试匹配和双景相对平差，仅试 "+window.trialsUI.name(o.matching)+
      (rangeChange?"，已改为自动定位":""):
      adjust?"已保留试验位置和方法，勾选了双景相对平差":retry?"已载入重试设置":
      "已载入正式生产参数 · "+basis+" "+window.trialsUI.name(key)+" · "+scope+
      (o.bundle?"，正式范围内重新平差":"");
    const check=["范围"];
    if(!el("cal-field").hidden)check.push("定标确认");
    const local=!el("spice-field").hidden&&o.nac_spice?"将先检查本地缓存，联网需另行确认。":"";
    feedback(note+"。请核对"+check.join("、")+"后重新检查方案。"+local);
    const focus=el(adjust?"bundle":retry?"zone":"matching");
    focus.scrollIntoView({block:"center"});focus.focus({preventScroll:true});
  }

  // 只有明确从保存的方案带入输入时才采用方案范围。覆盖现有分区草稿须先确认。
  function inheritPartition(scope){
    if(scope===undefined)return;
    if(draft.partitionScope&&JSON.stringify(draft.partitionScope)!==JSON.stringify(scope)&&
        !confirm("处理草稿已有 "+scopeName(draft.partitionScope)+"。按选片方案改用"+(scope?scopeName(scope):"全研究区")+"？取消将保留原草稿。"))
      throw Error("未带入方案，保留原分区和输入。");
    draft.partitionScope=scope||undefined;
  }
  function samePairInput(image,item){
    if(!item||!image||image.id!==item.id||image.path!==item.path||image.size!==item.size||
        !selectable(item,"dem")||draft.disk.invalid?.has(item.id))return false;
    // 重新导入同一路径时，目录 ID 不变。快照为纳秒整数，目录传十进制字符串。
    if(image.attrs?.[2]!=null&&image.attrs[2]!==item.size)return false;
    const [record,key]=image.attrs?.[3]!=null?[image.attrs,3]:[image,"mtime_ns"];
    if(typeof record[key]==="string")return record[key]===item.mtime_ns;
    return /^-?\d+$/.test(item.mtime_ns)&&
      window.recordJSON.equal(record,key,window.recordJSON.parse("["+item.mtime_ns+"]"),0);
  }
  async function selectPair(ids,network,scope,source,stage,originals) {
    const live=transferGuard(source);
    let changed=false;
    const accept=originals&&(items=>{
      changed=originals.length!==2||ids.some((id,i)=>!samePairInput(originals[i],items.find(f=>f.id===id)));
      return !changed;
    });
    if (!live()||!await reloadInputs(live,accept)||!live()){
      if(changed){
        invalidate("原版影像需要复查");
        throw Error("未带入像对。原版影像缺失、异常或与目录版本不符，请复查本地输入。");
      }
      throw new Error("输入、页面或处理设置已变化，未带入像对。请核对后重试。");
    }
    const next=ids.map(id=>entries.find(item=>item.id===id));
    if(next.length!==2||next.some(item=>!item||item.id===current.reference_dem?.product_id||!/[.](cub|img)$/i.test(item.path)))
      throw new Error("所选影像已不在本地输入中，请重新筛选");
    if(network&&(new Set(ids).size!==2||next.some(item=>!/[.]cub$/i.test(item.path))))
      throw new Error("控制网相对平差需要两景已定标且已附加相机表的 CUB。");
    if(network&&(draft.solution||draft.network&&draft.network.ref.version!==network.version||trying()||
       !draft.network&&el("crop-mode").value!=="auto"||replacesInputs(ids))&&
       !confirm("用控制网选定的左右片和同名点替换本次设置？将按两景全幅做平差和正式匹配，关闭试匹配。已有成果保留。"))
      return false;
    inheritPartition(scope);
    detachSolution();detachNetwork();
    if (!isPair()||stage&&mode()!==stage) {
      el("mode").value=stage||"dem";
      el("mode").dispatchEvent(new Event("change"));
    }
    changeChoice(next);
    if(network){
      draft.network={ref:network,files:next.map(fileKey),
        previous:{scope:el("crop-mode").value,bundle:el("bundle").checked,trial:el("trial").checked}};
      el("trial").checked=false;
      draft.modeEdited=true;
      el("bundle").checked=true; el("crop-mode").value="full";
      el("cal").checked=false;
      invalidate("已绑定控制网");markDraft();
    }
    applyMode();
    window.workbenchView.show("production-panel");
    return true;
  }
  async function useNetwork(ids,ref,isCurrent=()=>true) {
    if(!Array.isArray(ids)||ids.length!==2||![ref?.run_id,ref?.version].every(s=>typeof s==="string"&&/^[a-f0-9]{32}$/.test(s)))
      throw Error("请选择已经保存的控制网版本和像对。");
    return selectPair(ids,{run_id:ref.run_id,version:ref.version},undefined,isCurrent);
  }
  async function useSelection(ids,kind,previewResolution=null,scope) {
    if(kind==="dem")return selectPair(ids,null,scope);
    const task=current.id;
    if(starting||!await reloadInputs()||task!==current?.id)throw Error("暂时无法载入选片，请稍后再试");
    const next=ids.map(id=>entries.find(v=>v.id===id));
    if(!next.length||next.length>240||next.some(i=>!i||i.id===current.reference_dem?.product_id))
      throw Error("本地输入已变化或超过 240 景，请重新核对");
    if(next.some(i=>!selectable(i,kind)))throw Error("输入异常或与当前处理模式不兼容，请先核对本地输入。");
    inheritPartition(scope);
    detachSolution();detachNetwork();
    el("mode").value=kind;
    el("mode").dispatchEvent(new Event("change"));
    changeChoice(next);
    window.workbenchView.show("production-panel");
    if(previewResolution){
      el("res").value=previewResolution;
      el("res").dispatchEvent(new Event("input",{bubbles:true}));
      feedback("已载入 "+next.length+" 景，按预览网格建议 "+previewResolution+" m。运行后登记单景投影，返回在线检索复核有效区。");
    }else feedback("已按推荐顺序载入 "+next.length+" 景。请核对参数后检查方案。");
  }
  async function useSolution(ids,kind,ref,cameras=[],change=null,expectedVersion=null,source=null,fromTrial=false){
    const task=current.id;
    const live=transferGuard(source||change?.live);
    if(!live()||!await reloadInputs(live)||!live())throw Error("输入、页面或处理设置已变化，未载入相机版本。请核对后重试。");
    if(change&&(current.revision!==change.impact.revision||dirty||saving||selectionPending||!change.live()))
      throw Error("预演已过期。请保存任务和本地勾选后重新打开。");
    const next=ids.map(id=>entries.find(item=>item.id===id));
    if(!next.length||next.some(i=>!i||i.id===current.reference_dem?.product_id||!i.path.toLowerCase().endsWith(".cub")))
      throw Error("控制网影像不在当前本地输入中，请检查原件。");
    if(["dem","stereo_dom"].includes(kind)&&ids.length!==2)throw Error("立体重建需选择两个不同观测。");
    const batch=kind==="multi";
    if(batch&&(next.length<2||next.length>64||cameras.length!==next.length||cameras.some((c,i)=>c.image_id!==ids[i])))
      throw Error("请选择同一相机解的 2–64 景影像。");
    let auto=null;
    if(batch&&!change){
      const plan=await api("tasks/"+task+"/analysis/smart-plan");
      if(!live())throw Error("任务或处理草稿已变化，请重新载入。");
      auto=window.pairBatchUI.automatic(plan,cameras);
      if(expectedVersion&&(plan.version!==expectedVersion||!auto.added.length))
        throw Error("方案已更换或无法完整匹配，请重新核对组片。");
      auto.version=plan.version;
      if(auto.added.length)auto.scope=plan.options?.partition_scope||null;
    }
    if(!fromTrial&&!change&&(draft.network||replacesInputs(ids)||draft.solution?.batch?.length||draft.solution&&draft.solution.ref.id!==ref.id||
        trying()||el("bundle").checked||batch&&el("crop-mode").value!=="auto")&&
        !confirm("用选定的联合平差相机替换当前处理设置？将解除原绑定和分组，关闭双景平差与试匹配。已有成果保留。"))
      return false;
    if(auto?.added?.length)inheritPartition(auto.scope);
    detachSolution();detachNetwork();
    el("mode").value=batch?"dem":kind;draft.modeEdited=true;
    el("mode").dispatchEvent(new Event("change"));
    draft.solution={ref,files:next.map(fileKey),previousBundle:el("bundle").checked};
    if(batch){
      Object.assign(draft.solution,{cameras,batch:auto?.added||[],previousScope:el("crop-mode").value});
      if(auto?.added?.length)draft.solution.selectionVersion=auto.version;
      el("crop-mode").value="auto";
    }
    if(change){
      const o=change.options;
      draft.partitionScope=o.partition_scope;
      draft.solution.change=change.reference;
      if(batch){
        draft.solution.batch=o.pairs.map((r,i)=>o.pair_methods?.[i]?{...r,method:o.pair_methods[i]}:{...r});
        draft.solution.backupLimits={...o.backup_limits};
        draft.solution.trialPicks=change.trialPicks;
        if(o.trial&&o.selection_version)draft.solution.selectionVersion=o.selection_version;
        if(change.receipt)draft.solution.review={hash:o.camera_review,spacing:o.resolution_m,
          coverage:change.receipt.coverage,satisfied:change.receipt.satisfied};
        draft.solution.requireReview=!!change.impact.previous_review;
        if(change.review)draft.solution.preferences={revision:current.revision,options:change.review};
      }
    }
    changeChoice(next);
    el("bundle").checked=false;el("cal").checked=false;el("trial").checked=false;el("spice").checked=false;
    if(change){
      const o=change.options;
      importGrid(o);
      if(o.blend)el("blend").value=o.blend;
      if(["dom","ortho"].includes(o.mode)){
        el("ref-sun").value=o.sun_m??"";el("ref-trace").value=o.trace_m??"";localChecks();
      }
      if(o.matching){
        el("matching").value=o.matching;
        // 试验未用预投影时没有此字段，正式方案中其他像对仍可能需要现有格距。
        if(o.map_spacing_m!=null||!o.trial)el("map-m").value=o.map_spacing_m??2;
        el("crop-mode").value=batch||o.auto_margin||change.manual_window?"auto":"full";
        el("margin").value=o.auto_margin||192;
        window.trialsUI.restore({trial:false,custom:o.custom_match});
      }
      draft.followPartition=false;
      el("tiling").checked=!!o.tile_size;
      draft.tileChoice=o.tile_size?{key:tileKey(),edge:o.tile_size}:null;
      el("batch-size").value=o.batch_size||12;
    }
    invalidate(null);applyMode();markDraft();
    window.workbenchView.show("production-panel");
    feedback(batch?"可按改正相机智能选片，也可手动选择主像对和备用对，再检查方案。":"已载入 "+next.length+" 景改正相机，请核对输入级别和处理目标。");
    if(auto?.added.length){
      const linked=next.length-new Set(auto.added.flatMap(p=>[p.left,p.right])).size;
      feedback("已载入组片方案 v"+auto.version+" · 主对 "+(auto.added.length-auto.backup)+" · 备用 "+auto.backup+"。"+
        (linked>0?"另有 "+linked+" 景未组对，保留在相机解中，不参与本次密集匹配。":"")+
        "请核对启用门槛与分辨率，检查方案后运行。");
    }
    else if(auto?.reason)feedback(auto.reason,true);
    if(change)feedback(draft.solution.requireReview?"已载入原像对。请用新相机重新复核，再检查方案。":"已更换本次输入的相机版本。请核对输入与参数，再检查方案。");
    return true;
  }
  async function prepareWorkflow(stage,ids,live) {
    if(!["ortho","dom","dem","stereo_dom","camera","mosaic"].includes(stage)||!live())return;
    if(starting||selectionPending||!await reloadInputs()||!live())return;
    const incoming=entries.filter(i=>i.selected&&i.id!==current.reference_dem?.product_id);
    const expected=new Set(ids);
    if(incoming.length!==expected.size||incoming.some(i=>!expected.has(i.id)))
      throw Error("本地勾选在查看期间发生变化，请在任务总览中点击「刷新检查」。");
    if(!incoming.length||incoming.some(i=>!eligible(i,stage)))
      throw Error("请到本地输入核对已勾选的文件类型。当前路线需要 "+(stage==="mosaic"?"正射 TIFF。":"IMG 或 CUB。"));
    if(incoming.some(blockedRaster))throw Error("勾选中有异常文件，请到本地输入复查或取消勾选。");
    const pair=["dem","stereo_dom"].includes(stage);
    if(pair&&incoming.length!==2)throw Error("这条路线需要两景。多像对需先在控制网中选定同一版相机解。");
    if(stage!==mode()){
      if((multi()||draft.solution||draft.network||chosen.length&&draft.modeEdited)&&
         !confirm("切换处理目标会更新当前处理草稿，并可能解除原有相机或控制网绑定。已保存版本和成果保留。继续吗？"))return;
      el("mode").value=stage;el("mode").dispatchEvent(new Event("change"));
    }
    if(live())await useCatalogSelection(true,false,true);
  }
  async function load(targets){
    const owner=draft;
    const ready=Promise.all([reloadInputs(),targets]);
    await Promise.all([ready,refresh(),loadDraft(draft,ready)]);
    const back=owner.regionEdit,d=owner.disk;
    if(owner===draft&&back&&current.revision!==back.revision){
      delete owner.regionEdit;
      if(current.region&&current.revision===back.revision+1&&!dirty&&!d.error&&!d.stale&&!d.pending&&
        !invalidDraftSource()&&back.form===JSON.stringify(snapshotDraft())){
        for(const key of confirmations)el(key).checked=false;
        markDraft();await flushDraft();
      }
    }
    if(draft)showDraft();
  }
  window.productionUI={partitionScope:()=>draft?.partitionScope||null,inheritPartition,hasDraft:()=>!!draft?.disk?.has,mosaicMode,reset,close,invalidate,syncGrid,prepareWorkflow,useSolution,useSelection,usePartition,usePair:ids=>selectPair(ids,null),useNetwork,load,unsaved,flushDraft:flushAllDrafts,
    showRun:async id=>{window.workbenchView.showResults();feedback("",false,true);return refresh(id);},
    showOutput:async id=>{
      const task=current.id,run=await window.productionUI.showRun(id);
      if(!run||run.id!==id||task!==current?.id||$("results-panel").hidden||el("runs").value!==id)return;
      const view=el("results").querySelector("button[data-view]:not(:disabled)");
      if(view)view.click();
      else if(el("results").childElementCount){
        el("results").scrollIntoView({block:"start"});
        feedback("该运行没有可直接打开的地图图层，请在下方核对步骤和输出文件。",false,true);
      }else feedback("未找到可查看的成果，请核对运行记录。",true,true);
    },
    prepareBundleTrial,
    inputPath:id=>entries.find(item=>item.id===id)?.path,
    pairSources:()=>{
      const available=entries.filter(item=>eligible(item,"dem"));
      const selectedIds=available.filter(item=>item.selected).map(item=>item.id);
      return {
        ids:chosen.map(item=>item.id),images:chosen.filter(item=>eligible(item,"dem")).map(item=>item.id),
        pair:isPair()&&!multi(),manual:!!draft?.orders?.[group()],
        binding:draft?.solution?"改正相机":draft?.network?"控制网":"",
        all:available.length,selected:selectedIds.length,selectedIds
      };
    },
    auxiliaryInputs:()=>({ids:chosen.map(i=>i.id),mode:mode()}),
    catalogChanged:()=>{if(loaded)return reloadInputs();}};
})();
