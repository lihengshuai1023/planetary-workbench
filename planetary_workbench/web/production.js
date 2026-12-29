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
  let readingInputs=0;
  let entries=[], chosen=[], loaded=false, checked=null, last=null, starting=false, checking=false;
  let availablePage=0,rasterCheck=null,labelRead=null;
  const pageSize=40;
  let draft=null, reportedRun=null, needsReview=false,slotBusy=false;
  const drafts=new Map(), duplicateNames=new Set();
  let folderHints=new Map();
  const tuning={dark:"lronaccal.darkfiletype",delta:"lronacecho.delta",rows:"lronacecho.smoothingrows",bias:"shadowcamcal.biasavgtype"};
  const fields=["zone","size-m","map-m","mode","res","dem-res","ref-sun","ref-trace","blend","matching","crop-mode","margin","filter",...Object.keys(tuning)];
  const confirmations=["cal","ortho","spice","web"];
  const multi=()=>mode()==="dem"&&Array.isArray(draft?.solution?.batch);
  const localBatch=()=>multi()&&draft.solution.local===true;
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
  function label(item){
    const name=basename(item.path);
    if(!duplicateNames.has(name))return name;
    const origin=item.source_run?"运行 "+item.source_run.slice(0,8)+" · "+item.source_step:
      folderHints.get(item.path)||item.path.slice(0,item.path.lastIndexOf("/"))||"/";
    return name+" · "+origin;
  }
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
  const releaseSolution=button("解除相机绑定",()=>{
    const grouping=multi();
    if(grouping&&draft.solution.batch.length&&!confirm("退出批量处理将清空本次像对分组，已有运行保留。继续吗？"))return;
    detachSolution();pickSelected();applyMode();markDraft();feedback(grouping?"已退出批量处理，请核对本次输入。":"已切回本地原件，请重新检查处理方案。");
  });
  solutionBox.append(solutionInfo,releaseSolution);
  el("crop").before(solutionBox);
  function detachSolution(){
    if(!draft?.solution)return;
    if(draft.solution.batch){
      chosen=[];draft.files=[];delete draft.orders.multi;
      el("crop-mode").value=draft.solution.previousScope||"auto";
    }
    el("bundle").checked=draft.solution.previousBundle;
    const local=draft.solution.local;
    delete draft.solution;invalidate(local?"已退出本地批量处理":"已解除改正相机绑定");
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
    const corrected=!!draft?.solution&&!localBatch();
    networkBox.hidden=!binding;
    el("crop-mode").disabled=!!binding||multi();
    el("bundle").disabled=!!binding||corrected;
    el("adjust").hidden=!isPair()||corrected||!!binding;
    el("adjust-note").hidden=el("adjust").hidden;
    el("range-field").hidden=!!binding;
    el("adjust-note").textContent=!el("bundle").checked?"勾选平差后自动找同名点，无需先建控制网。":trying()?
      "各试窗独立平差，正式处理时按正式范围重算。":
      "自动找同名点，改正两景相对位置。绝对精度仍需检核。";
    el("mode").querySelector('option[value="dem"]').textContent=multi()?"多像对立体 DEM":"立体 DEM";
    el("tune").hidden=mode()==="mosaic"||!!binding||corrected;
    solutionBox.hidden=!draft?.solution;
    releaseSolution.textContent=localBatch()?"退出批量处理":"解除相机绑定";
    if(localBatch()){
      solutionInfo.textContent="本地批量 · 各对独立重建。要融合成一幅，请把右侧组合带入控制网，联合平差后按原组合生产。";
    }else if(corrected){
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
    delete draft.outputScope;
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
    scopeBox.hidden=imageScope()||(!scope&&scopeUse.hidden);
    scopeInfo.textContent=scope?(projecting?"仅生产所选 ":"保留选块 · ")+scopeName(scope)+
      (projecting?"。覆盖仅按选区计算。":"。定标和相机准备处理整景，选择成图目标后按选区裁切。"):"当前为全研究区";
    scopeInfo.title=scope?.tile_ids.join("、")||"";
    tilePreview.replaceChildren();
    tileSuggest.disabled=false;
    tileBox.hidden=imageScope()||["calibrate","camera","mosaic"].includes(mode());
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
      help.append(node("p",`保留当前分辨率和范围，可分成 ${t.cols} × ${t.rows} 块，在同一个投影下合并。请核对预计磁盘空间。`));
      const apply=button("保留分辨率，启用分块",()=>{
        delete draft.tileChoice;
        draft.followPartition=!imageScope()&&mode()!=="mosaic";
        el("tiling").checked=true;
        invalidate("已启用分块");markDraft();
        feedback("已保留出图范围和分辨率，请重新检查方案。");
        el("plan").focus();
      });
      apply.classList.toggle("primary",true);
      actions.append(apply);
    }
    if (suggestion) {
      const value=suggestion.resolution_m;
      help.append(node("p",`保留范围可改用 ${value} 米/像元，输出 ${fmt(suggestion.width)} × ${fmt(suggestion.height)} 像元，空间分辨率会降低。`));
      const apply=button(`填入 ${value} 米/像元`,()=>{
        input.value=String(value);
        input.dispatchEvent(new Event("input",{bubbles:true}));
        feedback(`已将「${field}」改为 ${value}，请重新检查方案。`);
        input.focus();
      });
      apply.classList.toggle("primary",true);
      actions.append(apply);
    }
    if(imageScope())help.append(node("p","可减少输入、改用研究区裁切或调大像元尺寸，再检查方案。"));
    else {
      help.append(node("p",`保留 ${res} 米/像元时，请缩小研究区并保存，再重新检查方案。`));
      actions.append(button("调整研究区",editRegion));
    }
    help.append(actions);
    help.hidden=false;
    help.scrollIntoView({block:"nearest"});
    feedback(`输出网格超限，请查看「${field}」下方的调整建议。`,true);
  }
  const imageScope=()=>draft?.outputScope==="images";
  // 多对沿用同一出图格网。逐对自动裁到并集可能在另一对上落到相机外。
  // 自定义程序仍受窗口预算限制，显式手动窗也按原设置保留。
  const wholePairs=()=>isPair()&&imageScope()&&!trying()&&el("crop-mode").value==="auto"&&
    el("matching").value!=="custom"&&!draft?.solution?.batch?.some(row=>row.method==="custom");
  const needsArea=()=>!imageScope()&&!!chosen.length&&!current?.region&&!el("res-field").hidden;
  function inputActions(){
    const busy=checking||starting||!loaded||!!draft?.disk.loading;
    if(!labelRead)el("identify").disabled=busy||!!rasterCheck;
    el("local-pairs").disabled=busy||!!labelRead;
    const blocked=invalidDraftSource();
    const setupArea=needsArea()&&!blocked;
    el("plan").textContent=setupArea?"设置研究区":"检查方案";
    el("plan").classList.toggle("primary",!!chosen.length&&!blocked&&!checked);
    el("queue").hidden=el("start").hidden=!checked;
    el("queue").disabled=el("start").disabled=busy||!checked||blocked||!!rasterCheck||!!labelRead;
    const opt=checked?.options;
    const fuse=opt?.mode==="dem"&&opt.camera_solution&&opt.pair_mode!=="local"&&opt.pairs?.length>1&&!opt.trial;
    el("fuse").hidden=!fuse;
    el("fuse").disabled=!fuse||el("queue").disabled;
    if(opt){
      el("queue").textContent=fuse?"仅重建入队":opt.trial?"试匹配加入队列":"加入队列";
      el("start").textContent=fuse?"仅逐对重建":opt.trial?"开始试匹配":"开始运行";
    }
    el("queue").classList.toggle("primary",slotBusy&&!fuse);
    el("start").classList.toggle("primary",!slotBusy&&!fuse);
    el("plan").disabled=busy||!chosen.length||blocked||!!rasterCheck||!!labelRead;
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
    const kernelChoice=!space&&/缺少 (lro|kplo)\/kernels/.test(setup||"")&&!el("web-field").hidden&&!el("web").checked;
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
        action=imageScope()?button("调整出图范围",()=>el("output-scope").focus()):button("调整研究区",editRegion);
      }
    }else if(kernelChoice){
      reason="本地未核实"+(setup.includes("kplo/")?" ShadowCam":" NAC")+" 姿态或轨道。可按景补齐 SPICE 或选择在线初始化。";
      action=button("查看核文件选项",()=>{
        el("web-field").scrollIntoView({block:"center"});
        el("web").focus({preventScroll:true});
      });
    }else if(setup)action=button("检查基础配置",()=>window.setupUI.open());
    formIssue(reason,action);
    // 提供直达选项，但不替用户授权联网。保留本地离线路径和逐景原始原因。
    if(kernelChoice)el("hint").append(button("检查并补齐 SPICE",()=>window.dataCenter.openProductionKernels()));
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
  let enlarged=null;
  function dismissPreview(){
    if(!enlarged)return;
    const {link}=enlarged;
    enlarged=null;
    if(el("large").open)el("large").close();
    el("large-img").removeAttribute("src");
    el("large-img").alt="预览";
    el("large-label").textContent="成果预览";
    // A refresh of the same step may have replaced its thumbnail already.
    if(!images.has(link))URL.revokeObjectURL(link);
  }
  function releaseImages(next) {
    if(enlarged){
      const {task,run,hash,attempt,step,sha}=enlarged;
      const same=el("large").open&&next&&next.task_id===task&&next.id===run&&next.hash===hash&&
        next.attempt===attempt&&!next.invalid_steps?.[step]&&sha&&
        next.completed.find(x=>x.id===step)?.files.some(f=>f.role==="preview"&&f.sha256===sha);
      if(!same)dismissPreview();
    }
    for(const link of images)if(link!==enlarged?.link)URL.revokeObjectURL(link);
    images.clear();
  }
  function clearRun() {
    ++runView;
    registrationButtons.clear();
    resetRegistration();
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
    readingInputs=0;
    autoRequests.clear();
    clearTimeout(autoCatalog.timer);
    autoCatalog=newAutoCatalog();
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
    return form?.values.mode===mode()&&!!form.local_batch===localBatch()&&form.binding===!!(draft.solution&&!localBatch()||draft.network)&&
      (form.binding||JSON.stringify(form.order)===JSON.stringify(chosen.map(stamp)));
  }
  function snapshotDraft(){
    const trial=window.trialsUI.values(),local=localBatch(),binding=!local&&!!(draft.network||draft.solution||draft.rebind);
    const values=Object.fromEntries(persistentFields.map(key=>[key,el(key).value]));
    const reference=needsReference()&&entries.find(i=>i.id===current.reference_dem?.product_id);
    if(binding)values["crop-mode"]="auto";
    return {
      values,trial:!!trial.trial,methods:trial.methods||[],binding,
      ...(!draft.partitionScope?{output_scope:imageScope()?"images":"task"}:{}),
      ...(draft.cameraPairs?{camera_pairs:draft.cameraPairs}:{}),
      ...(draft.cameraReturn?{camera_return:draft.cameraReturn}:{}),
      ...(local?{local_batch:{
        products:draft.solution.cameras.map(c=>c.product_id),rows:draft.solution.batch.map(p=>({...p})),
        limits:{...draft.solution.backupLimits},...window.trialsUI.batchDraft()
      }}:{}),
      ...(trial.zones?{trial_zones:trial.zones}:{}),
      ...(draft.partitionScope?{partition_scope:draft.partitionScope}:{}),
      bundle:!binding&&el("bundle").checked,tiling:el("tiling").checked,
      follow_partition:!!draft.followPartition&&el("tiling").checked,
      fixed_tile:!!draft.tileChoice?.fixed&&el("tiling").checked&&!draft.followPartition,
      tile:draft.followPartition?null:draft.tileChoice?.edge??null,
      resEdited:draft.grid[gridKind()]!=null,grid:{...draft.grid},
      order:binding?[]:chosen.map(stamp),reference:reference?stamp(reference):null,
      windows:!binding&&!local&&isPair()?chosen.map(i=>draft.windows.get(fileKey(i))||""):[],
      target:targetVersion()
    };
  }
  function showDraft(){
    const d=draft.disk;
    updateCatalogAction();
    const blocked=invalidDraftSource();
    const changed=loaded&&!d.stale&&d.saved&&!d.saved.binding&&!sameInputs(d.saved);
    const recovered=changed&&d.saved===d.recovered;
    draftNote.textContent=d.loading&&"正在核对草稿和输入…"||d.error||d.busy&&"正在保存草稿…"||
      blocked&&!d.stale&&"输入异常，已暂停保存。请复查或移除异常项。"||
      d.stale&&d.pending&&"有待核对的旧草稿。请手动保存本次更改或恢复旧参数。"||d.pending&&"本次更改待保存"||
      recovered&&"原文件已恢复。可重新读取处理草稿，或保留本次设置。"||
      changed&&"本次输入与草稿不同。请载入目录勾选或保存草稿。"||
      d.note||"修改输入或参数后，自动保存为本任务的处理草稿";
    draftNote.classList.toggle("prod-warning",!!(d.error||d.stale||blocked));
    draftClear.hidden=!d.has&&!d.pending;
    draftReload.hidden=!d.error&&!d.stale&&!recovered;
    draftSettings.hidden=!d.stale;
    // 已保存或等待自动保存时不用重复提交。目录勾选初次带入仍可主动存为草稿。
    draftSave.hidden=!(d.stale||d.error||changed||(!d.has&&!d.pending&&chosen.length));
    draftSave.textContent=d.stale?"用本次设置替换草稿":d.error&&d.pending?"重试保存":"保存草稿";
    draftSave.disabled=!loaded||d.loading||!!d.busy||d.version==null||blocked;
    draftReload.disabled=draftSettings.disabled=!!d.loading||!!d.busy||starting;
    draftClear.disabled=draftReload.disabled||d.version==null;
  }
  function fillForm(source){
    clearScope();
    for(const key of fields)el(key).value=source[key]??"";
    el("batch-size").value=source.batchSize??"12";
    window.trialsUI.restore(source.trials);
    for(const key of [...confirmations,"bundle","tiling"])el(key).checked=!!source[key];
    syncGrid();
  }
  function defaults(task){
    const mode=({stereo_dem:"dem",reference_ortho:"ortho",dom:"dom"})[task.goal]||"calibrate";
    return {orders:{},windows:new Map(),mode,outputScope:"images",grid:{image:null,dem:null},blend:"mean",
      zone:"center","size-m":"256","map-m":"2",matching:"asp_bm","crop-mode":"auto",margin:"1024"};
  }
  function applyDraft(saved,onlyParams=false){
    const disk=draft.disk,f=saved?.form;
    draft={...defaults(current),disk,runId:draft.runId};
    drafts.set(current.id,draft);
    if(f){
      // 旧版定标和相机准备没有出图范围选项。不能把缺少字段当成主动选择裁切。
      const legacyScope=f.partition_scope||f.follow_partition||current.region&&!["calibrate","camera"].includes(f.values.mode);
      Object.assign(draft,f.values,{modeEdited:true,grid:gridFromForm(f),batchSize:f.values["batch-size"],
        rebind:!onlyParams&&f.binding,
        outputScope:onlyParams?"images":f.output_scope??(legacyScope?"task":"images"),
        partitionScope:onlyParams?undefined:f.partition_scope,
        tiling:!onlyParams&&f.tiling,followPartition:!onlyParams&&!!f.follow_partition,
        bundle:f.bundle,trials:{trial:f.trial,methods:f.methods,zones:f.trial_zones}});
    }
    fillForm(draft);
    if(f){
      if(f.camera_pairs&&!onlyParams)draft.cameraPairs=f.camera_pairs;
      if(f.camera_return&&!onlyParams)draft.cameraReturn=f.camera_return;
      if(f.local_batch&&!onlyParams){
        const data=f.local_batch,items=f.order.map(([id])=>entries.find(item=>item.id===id));
        const cameras=items.map((item,i)=>({image_id:item.id,product_id:data.products[i],
          sensor:/S[EC]?$/.test(data.products[i])?"shadowcam":"nac",group:"local",input_stage:stageOf(item)}));
        draft.solution={local:true,cameras,batch:data.rows.map(p=>({...p})),files:items.map(fileKey),
          previousScope:"auto",previousBundle:false,backupLimits:{...data.limits},
          savedPicks:data.trial_picks,picksStale:data.picks_stale};
      }
      if(!onlyParams&&f.tile)draft.tileChoice={key:tileKey(),edge:f.tile,fixed:!!f.fixed_tile};
      draft.orders[group()]=onlyParams?[]:f.order.map(r=>r[0]);
      if(!onlyParams)f.windows.forEach((w,i)=>{
        const item=entries.find(e=>e.id===f.order[i]?.[0]);
        if(item&&w)draft.windows.set(fileKey(item),w);
      });
    }
    disk.stale=null;disk.invalid=null;
    availablePage=0;invalidate(null);pickSelected();applyMode();
    const custom=f&&(f.values.matching==="custom"||f.trial&&f.methods.includes("custom")||
      f.local_batch?.rows.some(p=>p.method==="custom"));
    disk.note=!f?"草稿已清除，已恢复默认参数和目录勾选。":onlyParams?"已恢复参数，请重新选择输入。":
      f.camera_pairs?"已恢复相机准备 · 保留 "+f.camera_pairs.pairs.length+" 对供后续构网。":
      f.local_batch?"已恢复本地批量 DEM · "+f.local_batch.rows.length+" 对，请核对定标状态和参数。":
      f.binding?"已恢复常规参数 · 相机或控制网版本尚未绑定。":
      "已恢复草稿 · "+chosen.length+" 景";
    if(f&&!onlyParams&&!imageScope()&&!draft.partitionScope&&!["calibrate","camera"].includes(mode()))
      disk.note+=" 沿用草稿的研究区裁切，可在「出图范围」改为按影像出图。";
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
      if(!["prod-filter","prod-input-stage","prod-input-run"].includes(event.target.id)&&
         !confirmations.some(k=>event.target===el(k)))markDraft();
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
    entries=[]; chosen=[]; loaded=false; last=null; starting=false; reportedRun=null; availablePage=0;rasterCheck=null;labelRead=null;
    duplicateNames.clear();folderHints.clear();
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
      if(mode()==="mosaic"&&(current.region||imageScope())&&!el("ortho").checked)
        feedback("已恢复本次设置，请确认正射级别和单位后检查方案。");
      else if(current.region||imageScope()||["calibrate","camera"].includes(mode()))feedback("已恢复本次设置，请重新检查方案。");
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
    el("scope-field").hidden=!projecting;
    el("output-scope").disabled=!!draft.solution?.change;
    el("output-scope").title=draft.solution?.change?"换版对照沿用原出图范围。解除相机绑定后可更改。":"";
    el("output-scope").value=imageScope()?"images":"task";
    el("scope-note").hidden=!imageScope();
    el("scope-note").textContent=(isPair()?"取像对重叠范围，多对取并集。":
      ["ortho","dom"].includes(selected)?"取影像覆盖与参考 DEM 相交的范围。":"取影像覆盖的并集。")+
      (current.region?"不按检索时的研究区裁切。":"无需先画研究区。");
    el("local-choice").hidden=!isPair()||multi();
    el("local-route").textContent=selected==="stereo_dom"?
      "多对先做批量 DEM。按组合建控制网并联合平差，融合为一幅后可接续正射和 DOM。单对仍可直接生成。":
      "可一次加入多对，复用定标或相机成果。要合成一幅，请按组合建控制网，联合平差后按原组合批量生成并融合。";
    el("help").textContent=trying()?"本次只比较匹配效果，不生成 DEM 或 DOM。":
      localBatch()?"按右侧分组逐对输出 DEM。可先勾选「仅试匹配」抽查部分像对。":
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
    el("crop").hidden=!isPair()||(multi()&&wholePairs()); showCropFields();
    el("ortho-field").hidden=selected!=="mosaic"||(!current.region&&!imageScope());
    if(!current.region&&!imageScope())el("ortho").checked=false;
    const parts=[];
    if (projecting) parts.push(imageScope()?(trying()?(multi()?"中心试窗按各像对的重叠范围分别定位。":"试窗位置按影像范围计算。"):"按影像范围出图，检查方案后请核对格网和磁盘用量。"):!current.region?"需指定输出范围。保存研究区后会返回本次方案。":trying()?
      (draft?.partitionScope?"试验限于所选分区与研究区交集。":"试验限于已保存的研究区。"):draft?.partitionScope?
      "按选定分区和已保存研究区的交集裁切，保留原投影及孔洞。":"按已保存的研究区裁切，使用月球米制投影。");
    window.trialsUI.update(isPair(),!!draft?.network||!!draft?.solution?.change,multi()?draft.solution:null);
    if(wholePairs())el("margin-help").textContent="全幅匹配，按重叠范围出图。手动窗口会限制匹配范围。";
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
  const nonOrtho=item=>item.non_ortho||item.workbench_product&&!["ortho","mosaic"].includes(item.workbench_product);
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
  function setChosen(next, modeChanged=false) {
    // 匹配窗口跟随影像。输入级别和联网许可只对同一组文件有效，交换顺序无需重新勾选。
    const keys=next.map(fileKey);
    // 记住已绑定文件，即使此时尚未勾选坡度试窗或预投影。切换用法不等于换了 DEM。
    const dem=entries.find(i=>i.id===current.reference_dem?.product_id);
    const reference=dem?fileKey(dem):null;
    if (draft.files) {
      const changed=keys.length!==draft.files.length||keys.some(key=>!draft.files.includes(key));
      if (changed) {
        delete draft.cameraReturn;
        for (const name of confirmations) el(name).checked=false;
        // 切换处理目标时重新筛选可用影像，并不代表磁盘文件发生了变化。
        invalidate(modeChanged?(next.length?"目标成果已更改":null):"输入影像或文件属性已变化");
      } else if (keys.some((key,i)=>key!==draft.files[i])) invalidate("输入影像顺序已调整");
      else if (needsReference()&&reference!==draft.reference) invalidate("参考地形已变化");
    }
    if(mode()!=="camera"||draft.solution||draft.cameraPairs)delete draft.cameraReturn;
    draft.files=keys; draft.reference=reference; chosen=next;
    if(draft.cameraPairs){
      const stamps=next.map(stamp),before=draft.cameraPairs.inputs;
      const same=before.length===stamps.length&&before.every(([id,size,time])=>
        stamps.some(v=>v[0]===id&&v[1]===size&&v[2]===time));
      if(mode()!=="camera"||!same||draft.solution){
        delete draft.cameraPairs;
        feedback("目标或输入已改变，已解除待构网的像对组合。请重新带入组合后再继续。",true);
      }else draft.cameraPairs={...draft.cameraPairs,inputs:stamps};
    }
    if(next.length)delete draft.rebind;
    if(mode()==="mosaic"&&(checked||checking)&&next.some(blockedRaster))
      invalidate("栅格检查结果已更新，本次输入有异常");
    if(draft.solution&&((multi()&&keys.length!==draft.solution.files.length)||["mosaic","calibrate"].includes(mode())||keys.some(k=>!draft.solution.files.includes(k)))){
      const local=draft.solution.local;
      detachSolution();
      feedback(local?"本地文件或输入范围已变，请重新筛选批量像对。":"已切换目标或加入解算组以外的影像，已切回本地原件。请重新绑定相机版本。",true);
    }
    if (draft.network&&(!isPair()||keys.length!==2||keys.some((key,i)=>key!==draft.network.files[i]))) {
      detachNetwork();
      feedback("目标、输入文件或左右片顺序有变，已解除控制网绑定。请重新检查方案。");
    }
  }
  function changeChoice(next,confirmed=false) {
    if (next.length>limit()) return false;
    if(!confirmed&&draft.cameraPairs&&(next.length!==chosen.length||next.some(i=>!draft.files.includes(fileKey(i))))&&
       !confirm("更改相机准备的影像将解除已选的 "+draft.cameraPairs.pairs.length+" 对组合，继续吗？"))return false;
    draft.orders[group()]=next.map(i=>i.id);
    setChosen(next);
    applyMode();markDraft();return true;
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
  const stageNames=new Map([["raw","原片 EDR"],["cdr","归档定标 CDR"],["calibrated","已定标"],
    ["camera","已初始化"],["ortho","单景正射"],["mosaic","已镶嵌"],["unknown","状态待确认"]]);
  const stageOf=item=>stageNames.has(item.input_stage)?item.input_stage:"unknown";
  const stageName=item=>stageNames.get(stageOf(item));
  function stageTag(item){
    const tag=node("small",stageName(item),"prod-stage-tag");
    tag.title=item.source_run?"来自运行 "+item.source_run+" · "+item.source_step:
      stageOf(item)==="unknown"?"现有登记和标签不足以判断处理状态":"处理前仍会核对影像标签";
    return tag;
  }
  // 目录导入和重开草稿不批量打开影像。只在用户主动选择时读匹配项的标签。
  function identifyControl(items){
    const action=el("identify");
    action.hidden=!labelRead&&!items.length;
    if(action.hidden)return;
    if(labelRead){
      const batch=labelRead;
      action.textContent=(batch.stop?"正在停止":"停止识别")+" · "+batch.done+" / "+batch.total;
      action.disabled=batch.stop;
      action.title="已读标签会保留，当前文件读完后停止";
      action.onclick=()=>{batch.stop=true;identifyControl([]);};
      return;
    }
    action.textContent="识别状态（"+items.length+" 景）";
    action.title="只读取当前匹配且缺少处理状态依据的影像标签，不读取像元，不改输入顺序和勾选";
    action.disabled=!loaded||!!rasterCheck||checking||starting||draft.disk.loading;
    action.onclick=()=>readInputLabels(items);
  }
  async function readInputLabels(items){
    if(labelRead||checking||starting||!items.length||!loaded||rasterCheck||draft.disk.loading)return;
    if(items.length>240){
      feedback("当前匹配 "+items.length+" 景待识别，请按文件名或路径缩小到 240 景以内。");
      return;
    }
    const batch=labelRead={total:items.length,done:0},task=current.id,owner=draft,initial=mode();
    const live=()=>labelRead===batch&&task===current?.id&&draft===owner;
    const scanned=new Map();
    let issue="";
    invalidate("正在读取影像标签");
    inputActions();identifyControl([]);
    try{
      for(const item of items){
        if(!live()||batch.stop||mode()!==initial||multi()||$("production-panel").hidden)break;
        const now=entries.find(i=>i.id===item.id);
        if(!now?.can_read_label||fileKey(item)!==fileKey(now)){batch.stop=true;break;}
        try{
          const result=await api("tasks/"+task+"/products/"+item.id+"/label","POST",{});
          if(result?.id!==item.id||result.path!==item.path)throw Error("返回记录与影像不符，请刷新目录。");
          scanned.set(item.id,fileKey(item));
        }catch(e){issue=issue||basename(item.path)+" · "+e.message;}
        if(!live())return;
        batch.done++;identifyControl([]);
      }
      if(!live())return;
      const [ok]=await Promise.all([reloadInputs(live),loadCatalog({notifyProduction:false})]);
      if(live()&&ok&&mode()===initial&&!multi()){
        const found=entries.filter(i=>scanned.get(i.id)===fileKey(i)&&stageOf(i)!=="unknown").length;
        const note=(batch.done<items.length?"已停止。":"")+"已识别 "+found+" / "+batch.done+" 景。";
        feedback(note+(found<batch.done?"其余影像保留待确认。":"")+(issue?" "+issue:""),!!issue);
      }
    }catch(e){if(live())feedback(e.message,true);}
    finally{if(live()){labelRead=null;drawInputs();}}
  }
  function clearScope(){
    el("input-stage").value=el("input-run").value="";
  }
  // 筛选作用于完整列表。已在上方的文件也要计入“仅用匹配”，不能因已选而漏掉。
  function inputScope(){
    const stage=el("input-stage"),batch=el("input-run"),key=stage.value,source=batch.value;
    const pool=entries.filter(i=>eligible(i)),counts=new Map(),runs=new Map();
    for(const item of pool){
      const k=stageOf(item);
      counts.set(k,(counts.get(k)||0)+1);
      if(item.source_run&&(!key||key===k))runs.set(item.source_run,(runs.get(item.source_run)||0)+1);
    }
    stage.replaceChildren(new Option("全部状态（"+pool.length+"）",""),
      ...[...stageNames].filter(([k])=>counts.has(k)||k===key)
        .map(([k,name])=>new Option(name+"（"+(counts.get(k)||0)+"）",k)));
    stage.value=key;
    // 刷新后原批次消失时显式保留零项，不能静默改成全部。
    if(source&&!runs.has(source))runs.set(source,0);
    const menu=Array.from(el("runs").children),known=new Map(menu.map(o=>[o.value,o]));
    const ordered=new Set([...known.keys()].filter(id=>runs.has(id)).concat([...runs.keys()]));
    batch.replaceChildren(new Option("全部来源批次",""),...[...ordered].map(id=>{
      const opt=known.get(id),short=id.slice(0,8),name=opt?.dataset.when||"运行";
      const option=new Option(name+" · "+short+"（"+runs.get(id)+"）",id);
      option.title=(opt?.textContent||"来源运行")+" · "+id;
      return option;
    }));
    batch.value=source;
    batch.hidden=!source&&(!runs.size||runs.size===1&&[...runs.values()][0]===(key?counts.get(key):pool.length));
    batch.title=source?"来源运行 "+source:"按来源批次筛选已登记成果";
    return pool.filter(i=>(!key||key===stageOf(i))&&(!source||i.source_run===source));
  }
  function useMatches(matches){
    if(!matches.length||starting||!loaded)return;
    if(matches.length>limit()){
      feedback("共匹配 "+matches.length+" 景，当前目标最多 "+limit()+" 景。请按批次或文件名缩小范围。原输入保留。",true);
      return;
    }
    const ids=new Set(matches.map(i=>i.id)),kept=chosen.filter(i=>ids.has(i.id));
    const prior=new Set(kept.map(i=>i.id)),removed=chosen.length-kept.length;
    const warning=draft.cameraPairs?" 将解除待构网的 "+draft.cameraPairs.pairs.length+" 对组合。":
      draft.network||draft.solution?" 输入变化可能解除控制网或相机绑定。":"";
    if(removed&&!confirm("仅使用匹配的 "+matches.length+" 景？将从本次输入移除 "+removed+
      " 景，原文件和本地勾选保留。"+warning))return;
    if(!changeChoice([...kept,...matches.filter(i=>!prior.has(i.id))],removed>0))return;
    feedback("本次输入已换为匹配的 "+matches.length+" 景。原文件和本地勾选保留。");
  }
  function pickDemPairs(items){
    if(items.length>240){
      feedback("当前匹配 "+items.length+" 景。请按状态、来源或文件名缩小至 240 景以内，或从「多景选对」比较全部本地影像。",true);
      return;
    }
    window.analysisUI.openLocalBatch(items.map(item=>item.id));
  }
  function drawInputs() {
    emptyActions();
    showNetwork();
    if(draft.cameraReturn)el("help").textContent="本次只准备相机。完成后可在「运行与成果」转到「"+returnNames[draft.cameraReturn]+"」，按当前顺序继续。";
    if(draft.cameraPairs)el("help").textContent="已保留 "+draft.cameraPairs.pairs.length+
      " 对。相机准备完成后，在「运行与成果」按原组合转入控制网，再做联合平差。已有相机表将直接复用。";
    const ordered=el("chosen"), available=el("available");
    el("identify").hidden=true;
    const empty=loaded&&!entries.length&&!chosen.length;
    const mismatch=loaded&&!multi()&&!chosen.length&&entries.length&&!entries.some(i=>eligible(i));
    for(const part of [el("sync"),el("clear"),ordered,available,el("filter").parentElement,el("order-note")])
      part.hidden=multi()||empty||!!mismatch;
    window.pairBatchUI.edit(multi()?draft.solution:null,invalidate,markDraft);
    ordered.replaceChildren(); available.replaceChildren();
    const origin=$("prod-source-info"),marked=entries.filter(i=>i.selected),matching=marked.filter(i=>eligible(i)),fits=matching.length;
    const pickMarked=isPair()&&!multi()&&matching.filter(i=>selectable(i)).length>2;
    el("sync").textContent=pickMarked?"用目录勾选组对":"载入目录勾选";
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
        if(!chosen.length&&matching.some(i=>selectable(i)))origin.append(node("div",pickMarked?
          "可用目录勾选自动组对，或从下方单选左右两景。":"本次输入为空，请载入目录勾选或从下方添加影像。"));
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
      text.append(stageTag(record));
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
    el("web-field").hidden=!!draft.network||!!draft.solution&&!localBatch()||mode()==="calibrate"||mode()==="mosaic"||!chosen.length;
    el("spice-field").hidden=el("web-field").hidden||!chosen.some(i=>
      /\.img$/i.test(i.path)||!/^M\d{9}S[EC][_.-]/i.test(basename(i.path)));
    showSpiceChoice();
    if(multi()){
      el("number").textContent="· "+chosen.length+" 景可分配";
      el("pages").hidden=true;
      return;
    }
    const filter=el("filter").value.trim().toLowerCase(), ids=new Set(chosen.map(r=>r.id));
    const pool=inputScope(),stageKey=el("input-stage").value,runKey=el("input-run").value;
    const scoped=!!(stageKey||runKey||filter);
    const filtered=pool.filter(i=>i.path.toLowerCase().includes(filter));
    const records=filtered.filter(i=>!ids.has(i.id));
    identifyControl(filtered.filter(i=>i.can_read_label&&selectable(i)));
    const matches=filtered.filter(i=>selectable(i));
    // 全部候选都在本次输入时，仍可按条件调整既有选择或刷新目录。
    const exhausted=loaded&&!scoped&&!records.length&&!!chosen.length;
    el("filter").hidden=exhausted&&chosen.length===1;
    available.hidden=empty||exhausted||!!mismatch;
    const availableFiles=records.filter(i=>selectable(i)),skipped=skippedFiles(records.filter(blockedRaster));
    el("all").disabled=!availableFiles.length||!loaded;
    const outside=chosen.length-matches.filter(i=>ids.has(i.id)).length;
    const replacing=scoped&&outside>0;
    el("only").hidden=!replacing;
    el("only").disabled=!loaded||!matches.length;
    el("only").textContent="仅用匹配 "+matches.length+" 景";
    el("only").title="跨页替换本次输入，保留匹配项原有顺序，不改本地勾选";
    el("only").onclick=()=>useMatches(matches);
    el("all").hidden=exhausted||replacing&&!availableFiles.length;
    el("all").textContent=availableFiles.length?(chosen.length?"追加匹配 ":"全选匹配 ")+availableFiles.length+" 景":"全选匹配";
    const groups=new Set(matches.map(i=>i.source_run).filter(Boolean));
    el("match-note").textContent=[
      replacing?"已选中有 "+outside+" 景不匹配。":"",
      groups.size>1?"来自 "+groups.size+" 次运行，可按批次筛选。":"",
      stageKey==="unknown"?"现有登记或标签无法确认状态。":""
    ].join("");
    el("conditions").disabled=!loaded||!pool.some(i=>selectable(i));
    el("all").title="跨页追加 "+availableFiles.length+" 景，单次最多 "+limit()+" 景";
    el("all").onclick=()=>{
      if(chosen.length+availableFiles.length>limit()){
        feedback("已有 "+chosen.length+" 景，匹配 "+availableFiles.length+" 景，当前目标最多 "+limit()+" 景。请点「按条件选择」缩小范围，或分批添加。",true);
        return;
      }
      if(!changeChoice([...chosen,...availableFiles]))return;
      if(skipped)feedback("已追加 "+availableFiles.length+" 景。"+skipped+"。");
    };
    if(isPair()&&matches.length>2){
      el("only").hidden=true;
      el("all").hidden=false;
      el("all").textContent="用匹配的 "+matches.length+" 景选对";
      el("all").title="按当前筛选跨页组对，包含已在本次输入中的匹配影像。确认带入前保留原输入。";
      el("all").onclick=()=>pickDemPairs(matches);
    }
    el("conditions").onclick=()=>{
      const all=entries,stage=mode(),previous=chosen;
      const same=(a,b)=>a===b||a.length===b.length&&a.every((file,i)=>fileKey(file)===fileKey(b[i])&&
        stageOf(file)===stageOf(b[i])&&file.source_run===b[i].source_run&&selectable(file)===selectable(b[i]));
      const note=[stageNames.get(stageKey),runKey&&"运行 "+runKey.slice(0,8),skippedFiles(pool.filter(blockedRaster))].filter(Boolean).join(" · ");
      const pairing=isPair()&&!multi();
      window.imagePicker.inputs({title:"按条件选择处理输入",items:pool.filter(i=>selectable(i)),
        note:(pairing?"选中超过 2 景时先去组对，带入组合前保留原输入。":"")+note,
        chosen:chosen.map(i=>i.id),query:el("filter").value,max:pairing?240:limit(),
        selectionLabel:pairing?n=>n>2?"用 "+n+" 景选对":"":null,
        valid:()=>loaded&&same(all,entries)&&mode()===stage&&same(chosen,previous)&&!starting&&
          stageKey===el("input-stage").value&&runKey===el("input-run").value,
        change:keys=>{
          const byId=new Map(entries.map(i=>[i.id,i]));
          const selected=keys.map(id=>byId.get(id));
          if(pairing&&selected.length>2)return pickDemPairs(selected);
          changeChoice(selected);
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
      add.append(node("span","+  "+label(item)),stageTag(item),node("small",bytes(item.size)));
      available.append(add);
      if(mode()==="mosaic"){
        const info=rasterInfo(item);
        if(item.raster_failed_at||blockedRaster(item))available.append(info);
        else add.append(info);
      }
    }
    if (!records.length) {
      const matched=scoped&&matches.length;
      available.append(node("p",!loaded?"正在载入本地输入…":!entries.length?"请先在「本地输入」添加影像。":
        matched?"匹配的 "+matched+" 景已全部加入本次输入。":scoped?"没有匹配此筛选的可用影像。":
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

  function pickSelected(modeChanged=false) {
    // null 表示跟随目录勾选，空数组表示用户明确清空了本次输入。
    const order=(draft.orders[group()]??=null);
    // 已在输入中的异常项保留位置供复查。新载入的勾选和手动追加共用可选条件。
    const prior=new Set(chosen.map(i=>i.id));
    const initial=order?order.map(id=>entries.find(i=>i.id===id)).filter(i=>i&&eligible(i)):
      entries.filter(i=>i.selected&&eligible(i)&&(!blockedRaster(i)||prior.has(i.id)));
    const overflow=initial.length>limit();
    setChosen(overflow?[]:initial,modeChanged);
    if (overflow) feedback(`${order?"上个模式已选":"目录中已勾选"} ${initial.length} 幅，`+
      (isPair()?"可点「多景选对 · 批量 DEM」自动组对，或单独选左右片。":
        "请在这里选取最多 "+limit()+" 幅影像，余下部分另开一次处理。"),!isPair());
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
  async function catalogChanged(){
    if(!loaded)return;
    const run=last,view=historyTicket,owner=draft,d=owner.disk;
    const missing=d.invalid?.size&&new Set(entries.filter(i=>d.invalid.has(i.id)).map(fileKey));
    const ok=await reloadInputs();
    if(ok&&owner===draft&&missing&&d.invalid?.size&&!d.initial&&!d.pending&&!d.error&&!d.loading&&
       entries.some(i=>d.invalid.has(i.id)&&!missing.has(fileKey(i)))){
      // 失效的草稿来源重新出现，仍由服务端复核版本、来源和文件属性。
      // 此处不恢复表单、不替换用户的当前输入，也不恢复授权。
      await loadDraft(owner);
      if(owner===draft&&d.saved&&!d.error&&!d.stale&&!d.pending){
        d.recovered=d.saved;
        showDraft();
      }
    }
    if(!ok||!run?.directory||view!==historyTicket||run!==last||!showingRun()||
       registration||autoBusy(run)||active(run.status)||!run.completed?.length)return ok;
    // 本地输入和成果页都可改动文件引用。仅当这次运行的引用不一致时，才重读当前版本。
    const files=new Set(entries.map(item=>item.path));
    const visible=new Set(run.registered_steps);
    if(run.completed.some(step=>{
      if(run.invalid_steps?.[step.id])return false;
      const file=step.files.find(f=>f.role==="product");
      return file&&files.has(run.directory+"/"+step.id+"/"+file.name)!==visible.has(step.id);
    }))await refresh(run.id);
    return ok;
  }
  function setCatalog(values){
    if(inputLoadError)feedback("");
    entries=values;loaded=true;
    window.renderReferenceDem?.();
    const names=new Set();
    duplicateNames.clear();folderHints.clear();
    if(window.catalogFolderHints)folderHints=window.catalogFolderHints(entries);
    for(const item of entries){
      const name=basename(item.path);
      if(names.has(name))duplicateNames.add(name);
      names.add(name);
    }
  }
  async function reloadInputs(live,accept,onError) {
    const ticket=readingInputs=++inputTicket;
    try {
      const values=await api(url()+"/inputs");
      if (ticket!==inputTicket||live&&!live()) return;
      // 核对原版底片后才能替换目录。pickSelected 会更新草稿，甚至解除已有相机绑定。
      if(accept&&!accept(values))return;
      setCatalog(values);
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
    } finally {if(readingInputs===ticket)readingInputs=0;}
  }
  async function replaceGroupWithPair(fresh){
    // 退出编组后上限由 64 景变成 2 景。先用新目录核对，取消时不触碰相机和编组草稿。
    const owner=draft,solution=draft.solution,unchanged=transferGuard();
    const live=()=>unchanged()&&multi()&&draft.solution===solution&&!selectionPending;
    const kept=reason=>status(reason+"已保留原相机和多像对编组。",true);
    const accept=items=>{
      const marked=items.filter(i=>i.selected),pair=marked.filter(i=>eligible(i,"dem"));
      if(solution.local&&pair.length>2){
        if(pair.length>240)kept("可用影像超过 240 景，请缩小勾选范围。");
        else pickDemPairs(pair);
        return false;
      }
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
    if(isPair()&&next.length>2){
      if(!navigate)return pickDemPairs(next);
      feedback("本地已勾选 "+next.length+" 景可用影像。点「用目录勾选组对」比较覆盖并带入批量 DEM。");
      return;
    }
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
  el("local-pairs").addEventListener("click",()=>window.analysisUI.openLocalBatch());
  el("mode").addEventListener("change",event=>{
    if(draft.cameraPairs&&mode()!=="camera"&&event?.isTrusted&&
        !confirm("切换处理目标将解除待构网的像对组合，继续吗？")){
      el("mode").value="camera";return;
    }
    if(draft.solution?.batch&&mode()!=="dem"){
      if(draft.solution.batch.length&&el("mode").matches(":focus")&&!confirm("切换目标将退出批量处理并清空本次分组，继续吗？")){
        el("mode").value="dem";return;
      }
      el("crop-mode").value=draft.solution.previousScope||"auto";
      detachSolution();
    }
    draft.modeEdited=true;
    availablePage=0;
    clearScope();
    invalidate("目标成果已更改");
    for (const name of confirmations) el(name).checked=false;
    syncGrid();
    const other=group()==="pair"?"images":"pair";
    if (group()!=="mosaic"&&!(group() in draft.orders)&&draft.orders[other])
      draft.orders[group()]=draft.orders[other].slice();
    if (loaded) pickSelected(true);
    applyMode();
    if(event?.isTrusted)initialHeaders();
  });
  el("filter").addEventListener("input",()=>turnPage(0));
  el("input-stage").addEventListener("change",()=>{
    el("input-run").value="";
    turnPage(0);
  });
  el("input-run").addEventListener("change",()=>turnPage(0));
  el("input-space").addEventListener("click",()=>window.dataCenter.openProductionSpace(null));
  el("register-space").addEventListener("click",()=>{
    if(!registration&&showingRun())window.dataCenter.openProductionSpace(last.id);
  });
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
  el("output-scope").addEventListener("change",()=>{
    const full=el("output-scope").value==="images";
    if(full&&draft.partitionScope&&!confirm("改按影像范围出图？将解除本次选块裁切及相关选片复核绑定。保留像对、研究区和原分区。")){
      el("output-scope").value="task";return;
    }
    if(full&&draft.partitionScope){
      if(draft.solution){
        delete draft.solution.review;
        delete draft.solution.selectionVersion;
      }
      delete draft.partitionScope;
    }
    draft.outputScope=full?"images":undefined;
    draft.followPartition=false;
    delete draft.tileChoice;
    invalidate("出图范围已更新");applyMode();markDraft();inputActions();
  });
  el("tiling").addEventListener("input",()=>{
    delete draft.tileChoice;
    draft.followPartition=el("tiling").checked&&!imageScope()&&mode()!=="mosaic";
    invalidate();
  });
  function showCropFields() {
    el("windows").hidden=el("crop-mode").value!=="manual";
    el("auto").hidden=el("crop-mode").value!=="auto"||wholePairs();
    const auto=el("crop-mode").querySelector('option[value="auto"]');
    if(auto)auto.textContent=wholePairs()?"按影像范围（左右全幅）":"自动定位左右片";
  }
  window.trialsUI.onChange(()=>{invalidate();applyMode();if(localBatch())markDraft();});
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
  function showSpiceChoice(){
    const web=!el("web-field").hidden&&el("web").checked;
    el("spice").disabled=web;
    el("spice-note").hidden=web;
    el("web-note").textContent=web?
      "运行时向 ISIS 服务发送未初始化影像的标签，使用返回的相机表。不会补齐本地核文件。服务、版本或时段不支持时会失败。":
      "默认用本地核文件（WEB=no）。可先检查缺项，确认后再下载到本地。已有相机表会直接复用。";
  }
  el("check-kernels").addEventListener("click",()=>window.dataCenter.openProductionKernels());
  el("web").addEventListener("input",()=>{
    if(el("web").checked)el("spice").checked=false;
    showSpiceChoice();
    invalidate();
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
    if(labelRead)throw Error("请等待影像状态识别完成或停止识别。");
    if(rasterCheck||mode()==="mosaic"&&chosen.some(blockedRaster))throw Error("请先完成栅格复查或移除异常项。");
    const opts={mode:mode(),image_ids:chosen.map(i=>i.id)};
    if(draft.cameraPairs)opts.camera_pairs=draft.cameraPairs;
    if(draft.cameraReturn)opts.camera_return=draft.cameraReturn;
    const targets=window.targetsUI?.saved();
    if(targets)opts.target_version=targets.version;
    if(!isPair()&&mode()!=="mosaic"&&chosen.length>1){
      const size=batchSize();
      if(!Number.isInteger(size)||size<1||size>12)throw Error("每批景数请填写 1–12 之间的整数。");
      if(chosen.length>size)opts.batch_size=size;
    }
    if(localBatch())opts.pair_mode="local";
    else if(draft.solution)opts.camera_solution={...draft.solution.ref};
    if(draft.solution?.change)opts.camera_change={...draft.solution.change};
    if(mode()!=="mosaic"&&!draft.network&&(!draft.solution||localBatch()))for(const [name,key] of Object.entries(tuning)){
      const input=el(name);
      if(input.validity&&!input.validity.valid)throw Error("请检查 ISIS 定标参数 "+key);
      if(input.value)(opts.isis??={})[key]=["delta","rows"].includes(name)?Number(input.value):input.value;
    }
    if (!chosen.length) throw Error("请先添加本次输入。");
    if(multi())window.pairBatchUI.read(draft.solution,opts);
    else if (isPair() && chosen.length!==2) throw Error("请按左右片顺序选取两次不同观测的影像。");
    if (!el("res-field").hidden) opts.resolution_m=Number(el("res").value);
    if (!el("res-field").hidden&&imageScope())opts.output_scope="images";
    if (!el("res-field").hidden&&draft.partitionScope)opts.partition_scope=draft.partitionScope;
    Object.assign(opts,localChecks(true));
    if (!el("res-field").hidden&&el("tiling").checked)opts.tile_size=mode()==="mosaic"||imageScope()?8192:tileEdge();
    if (!el("dem-field").hidden) opts.dem_resolution_m=Number(el("dem-res").value);
    if (!el("blend-field").hidden) opts.blend=el("blend").value;
    if (mode()==="mosaic") opts.confirm_ortho=el("ortho").checked;
    else if (mode()!=="calibrate") opts.confirm_calibrated=el("cal").checked;
    if (!el("web-field").hidden&&el("web").checked) opts.spice_web=true;
    else if (!el("spice-field").hidden) opts.nac_spice=el("spice").checked;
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
    if (isPair() && !wholePairs() && el("crop-mode").value==="auto") {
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
      const reuse=step.kind==="camera"&&s.images[step.index]?.attached_camera&&!step.tools.includes("spiceinit");
      const label=step.label.replace(/^\d+ · /,"");
      const row=node("li",reuse?label.replace("相机初始化与网格检查","复用相机表并检查网格"):label);
      row.title=step.tools.map(t=>t==="python"?"GDAL":t).join(" → "); stages.append(row);
    }
    const processLabel=plan.process_note_indices?.length?"处理步骤、命令与说明":"处理顺序与命令";
    process.append(node("summary",`${processLabel} · ${s.steps.length} 步`),stages);
    const opt=s.options,summary=node("p",undefined,"prod-plan-summary");
    const title=opt.trial?window.trialsUI.describe(opt.trial):s.title;
    summary.append(node("strong",title));
    if(opt.trial){
      if(opt.output_scope==="images")summary.append(" · 按影像范围试匹配");
    }else if(opt.output_scope==="images"){
      const stereo=["dem","stereo_dom"].includes(opt.mode);
      const basis=stereo?(opt.pairs?.length>1?"各像对重叠区并集":"像对重叠区"):"影像范围";
      summary.append(" · 按"+basis+"出图"+(s.task_region?"（不按研究区裁切）":""));
    }else if(Object.keys(s.grids).length&&s.region){
      summary.append(opt.partition_scope?" · 按选定分区裁切":" · 按研究区裁切");
    }
    if(!opt.pairs)summary.append(" · "+s.images.length+" 景");
    if(opt.pair_mode==="local")summary.append(" · 本地批量"+(opt.bundle?" · 各对独立相对平差":" · 不做双景平差"));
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
        `本次仅比较 ${s.options.trial_pairs.length} 对的小窗。`:`每对独立保存，覆盖率按${s.output_scope==="images"?"影像出图范围":s.options.partition_scope?"所选分区":"研究区"}统计。`)));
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
    const gridRow=node("p",undefined,"prod-grid-overview");
    if(!opt.trial&&Object.keys(s.grids).length)target.append(gridRow);
    let projection;
    for (const [key,g] of Object.entries(s.grids)) {
      const name={Moon_North_Polar:"北极立体投影",Moon_South_Polar:"南极立体投影",
        Moon_Equidistant_Cylindrical:"等距圆柱投影"}[g.name];
      const kind=key==="dem"||opt.mode==="dem"?"DEM":["stereo_dom","dom","mosaic"].includes(opt.mode)?"DOM":"影像";
      if(!opt.trial){
        if(name&&projection!==name)gridRow.append(node("span",name));
        projection=name;
        gridRow.append(node("span",`${kind} · ${g.width} × ${g.height} 像元 · ${g.resolution_m} 米/像元`));
      }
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
    const initCamera=s.steps.some(step=>step.kind==="camera"&&step.tools.includes("spiceinit"));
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

  const returnNames={dem:"DEM",stereo_dom:"DEM 与 DOM",ortho:"单景正射",dom:"正射与镶嵌",geometry:"几何投影"};
  function prepareForExtent(message,ticket){
    const target=mode(),batch=localBatch(),owner=draft,task=current;
    if(!imageScope()||!returnNames[target]||draft.network||draft.solution&&!batch||!chosen.length||
       batch&&chosen.length>64){feedback(message,true);return;}
    const action=button(batch?"按组合准备相机":"带入相机准备",async()=>{
      if(planTicket!==ticket||owner!==draft||task!==current||!action.isConnected||
        $("production-panel").hidden||checking||starting||mode()!==target)return;
      if(batch){
        try{await controlFromBatch(draft.solution);}
        catch(error){if(owner===draft)feedback(error.message,true);}
        return;
      }
      const items=chosen.slice();
      el("mode").value="camera";
      el("mode").dispatchEvent(new Event("change"));
      if(!changeChoice(items,true))return;
      draft.cameraReturn=target;
      applyMode();markDraft();
      feedback("已带入 "+items.length+" 景，请检查相机设置。完成后可从成果页转到「"+returnNames[target]+"」。");
      el("mode").focus();
    });
    action.id="prod-prepare-cameras";
    formIssue(message,action);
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
      if(result.runnable&&isPair()&&(!opts.pairs||opts.pair_mode==="local")){
        const images=result.snapshot.images;
        const expected=opts.image_ids.map(id=>chosen.find(item=>item.id===id));
        if(!Array.isArray(images)||images.length!==expected.length||images.some((image,i)=>
            image?.id!==opts.image_ids[i]||!samePairInput(opts.camera_solution?image.original:image,expected[i])))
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
        if(e.extent_issue?.can_prepare)prepareForExtent(e.message,ticket);
        else if (e.grid_issue) showGridHelp(e.grid_issue);
        else if(needsReference()&&e.message.includes("参考 DEM"))
          formIssue(e.message,button("核对参考 DEM",()=>el("local-dem").click()));
        else feedback(e.message,true);
      }
    } finally {
      if (ticket===planTicket){checking=false;inputActions();}
    }
  });

  el("fuse").onclick=()=>{
    try{
      if(starting||!checked||JSON.stringify(readOptions())!==JSON.stringify(checked.options))throw Error("请先按当前设置检查方案。");
      window.computeUI.addFused(checked);
    }catch(e){feedback(e.message,true);}
  };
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
      zoom.disabled=true;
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
  const registrationTypes=new Map([["calibrate","辐射定标"],["cdr","CDR 转换"],["camera","相机影像"],
    ["geometry","球面投影"],["ortho","正射影像"],["dem","DEM"],["mosaic","镶嵌影像"]]);
  const registrationButtons=new Map();
  let registration=null;
  function registrable(run,step){
    const result=step.result;
    return registrationTypes.has(step.kind)&&!run.invalid_steps?.[step.id]&&!result.candidate&&
      result.raster?.valid_pixels!==0&&(!result.fusion||result.raster?.valid_pixels>0)&&
      step.files.some(file=>file.role==="product");
  }
  // An ASP translation is a separate correction. Only the explicit single-card
  // action may register its uncorrected base cube.
  const batchProducts=run=>run.completed.filter(s=>registrable(run,s)&&s.result.camera_method!=="asp_translation");
  // 自动登记由服务端跟随本次执行。这里仅提交授权、显示回执和同步新增的目录项。
  const autoRequests=new Map();
  const autoActive=run=>run?.auto_register?.active===true;
  const autoKey=run=>[run.id,run.hash,run.attempt].join("/");
  const autoBusy=run=>autoActive(run)||autoRequests.has(autoKey(run));
  const newAutoCatalog=()=>({counts:new Map(),timer:null,pending:false,reading:false,warning:""});
  let autoCatalog=newAutoCatalog(),autoError=null;

  function observeRegistrations(items){
    for(const row of items){
      const state=row.auto_register;
      if(!state)continue;
      const {receipt,added,status}=state,prior=autoCatalog.counts.get(row.id);
      autoCatalog.counts.set(row.id,{receipt,added});
      // 关闭时服务端更换回执，但累计新增数保留。若没有新增，无需重复读取目录。
      if(added&&(prior?.added!==added||status!=="cancelled"&&prior.receipt!==receipt))
        autoCatalog.pending=true;
    }
    if(autoCatalog.pending)syncRegisteredInputs(autoCatalog);
  }
  async function syncRegisteredInputs(sync){
    if(sync!==autoCatalog||sync.reading||sync.timer)return;
    // 不抢占正在载入的相机、草稿或用户的勾选请求。连续多景只需刷新一次。
    if(readingInputs||selectionPending||registration||draft?.disk.loading||rasterCheck||
      (typeof readingCatalog!=="undefined"&&readingCatalog)||(typeof checkingCatalog!=="undefined"&&checkingCatalog)){
      sync.timer=setTimeout(()=>{sync.timer=null;syncRegisteredInputs(sync);},600);
      return;
    }
    sync.reading=true;sync.pending=false;
    try{
      const [,ok]=await Promise.all([loadCatalog({notifyProduction:false}),reloadInputs()]);
      if(sync!==autoCatalog)return;
      sync.warning=ok||!inputLoadError?"":"处理输入刷新失败，请刷新记录。";
    }catch(error){
      if(sync!==autoCatalog)return;
      sync.warning="本地输入刷新失败，请刷新记录。"+error.message;
    }finally{
      sync.reading=false;
      if(sync===autoCatalog){
        if(showingRun())drawAutoRegistration(last);
        if(sync.pending)syncRegisteredInputs(sync);
      }
    }
  }

  function drawAutoRegistration(run,products=batchProducts(run)){
    const {options,steps}=run.snapshot,state=run.auto_register,live=active(run.status);
    const toggle=el("auto-register"),request=autoRequests.get(autoKey(run));
    const supported=!("trial" in options||"trial_pairs" in options)&&steps.some(s=>registrationTypes.has(s.kind));
    const panel=el("auto-registration");
    panel.hidden=!supported||(!live&&!products.length&&!state&&!request);
    if(panel.hidden)return;
    const ids=new Set(run.registered_steps),remaining=products.filter(s=>!ids.has(s.id)&&!run.removed_steps?.includes(s.id)).length;
    // 成功后不重复询问。主动关闭的批次仍可在成果卡片按需加入，续跑和失败恢复除外。
    const finished=run.status==="succeeded"&&(!remaining||state?.status==="cancelled");
    if(!live&&!request&&!autoActive(run)&&!state?.failed&&!autoError&&!autoCatalog.warning&&
        (finished||state?.status==="done"&&!remaining)){
      panel.hidden=true;toggle.checked=false;toggle.disabled=true;return;
    }
    toggle.checked=request?request.enabled:autoActive(run);
    const legacy=!run.hash||!Number.isInteger(run.attempt);
    toggle.disabled=!!request||!toggle.checked&&(legacy||!!registration||pendingControls.has(run.id)||!live&&!remaining);
    const errors=state?.errors||[],failed=state?.failed||0;
    const unresolved=failed&&(!errors.length||errors.some(item=>!ids.has(item.step)));
    if(autoError&&state&&state.receipt!==autoError.prior)autoError=null;
    const hint=legacy?"缺少本次执行的版本信息，请手动登记。":toggle.checked?
      "核对后逐项加入，保留勾选。退出后继续。取消勾选后，本批续跑也保持关闭。":
      live?"勾选后会补入本次已保存的成果，不改已有勾选。":
      remaining?"勾选后在后台加入本批剩余 "+remaining+" 项，保留当前勾选。":
      products.length?"可用成果已加入本地输入。":"暂无可登记的成果。";
    el("auto-note").textContent=hint;
    const progress=state&&[state.message,`已核对 ${state.processed} 项`,`新增 ${state.added} 项`,
      failed?`自动登记失败 ${failed} 项`:""].filter(Boolean).join(" · ");
    const message=request?(request.enabled?"正在开启…":"正在关闭…"):progress;
    const warning=!failed?"":!unresolved?"失败项已补登。":autoActive(run)?"其余项继续登记。":
      remaining?"可在成果卡片上手动补登。":"请展开查看原因。";
    const status=el("auto-status");
    const text=[message,warning,autoError?.message,autoCatalog.warning].filter(Boolean).join(" · ");
    if(status.textContent!==text)status.textContent=text;
    status.classList.toggle("error",!!(autoError||autoCatalog.warning||unresolved||state?.status==="blocked"));
    const details=el("auto-errors"),stamp=JSON.stringify(errors);
    details.hidden=!errors.length;
    if(details.dataset.stamp!==stamp){
      details.dataset.stamp=stamp;
      el("auto-reasons").replaceChildren(...errors.map(item=>{
        const name=steps.find(step=>step.id===item.step)?.label||item.step;
        return node("li",name+" · "+item.error);
      }));
    }
  }
  el("auto-register").addEventListener("change",async()=>{
    const toggle=el("auto-register");
    if(!showingRun()||toggle.disabled||el("auto-registration").hidden)return;
    const run=last,request={enabled:toggle.checked,hash:run.hash,attempt:run.attempt,prior:run.auto_register?.receipt??null};
    const ticket=generation,key=autoKey(run);
    autoRequests.set(key,request);
    autoError=null;
    drawRegistration(run);
    const same=()=>ticket===generation&&showingRun()&&last.id===run.id&&last.attempt===run.attempt&&last.hash===run.hash;
    try{
      const state=await api(url()+"/"+run.id+"/auto-register","POST",request);
      if(same())last.auto_register=state;
    }catch(error){
      if(same())autoError={prior:request.prior,message:"自动登记设置未确认。"+error.message};
    }finally{
      if(autoRequests.get(key)===request){
        autoRequests.delete(key);
        if(same()){
          drawRegistration(last);
          await refresh(run.id);
        }else{
          // 已在查看别的运行，仅跟进列表，不把用户拉回原记录。
          clearTimeout(timer);timer=setTimeout(()=>refresh(),1800);
        }
      }
    }
  });
  const nextTargets={
    calibrate:{kinds:["calibrate","cdr"],stage:"calibrated",target:"camera",label:"相机初始化"},
    camera:{kinds:["camera"],stage:"camera",target:"ortho",label:"单景正射"},
    ortho:{kinds:["ortho"],stage:"ortho",target:"mosaic",label:"正射镶嵌"}
  };
  // 仅把完整的一组主成果按原输入序号带入。混合运行的中间步骤不能混进下一批。
  function nextProducts(run,products=batchProducts(run)){
    const s=run.snapshot,n=s.images.length;
    let route=nextTargets[s.options.mode];
    if(s.options.mode==="camera"&&s.options.camera_return){
      const target=s.options.camera_return;
      if(!Object.hasOwn(returnNames,target)||(["dem","stereo_dom"].includes(target)&&n!==2)||s.options.camera_pairs)return;
      route={...route,target,label:returnNames[target]};
    }
    if(!route||!n||n>240||run.status!=="succeeded"||run.revision!==run.current_revision||
      s.camera_solution||s.control_network||run.recheck_pending||Object.keys(run.invalid_steps||{}).length)return;
    const byId=new Map(products.map(p=>[p.id,p])),steps=[];
    for(const spec of s.steps){
      if(!route.kinds.includes(spec.kind))continue;
      const product=byId.get(spec.id),i=spec.index;
      if(!product||product.kind!==spec.kind||!Number.isInteger(i)||i<0||i>=n||steps[i])return;
      steps[i]=product;
    }
    if(steps.filter(Boolean).length!==n)return;
    return {...route,steps};
  }
  async function useRegistered(run,route,live){
    const verified=nextProducts(run);
    if(!verified||verified.target!==route.target||verified.steps.length!==route.steps.length||
      verified.steps.some((s,i)=>s.id!==route.steps[i].id||!run.registered_steps.includes(s.id)))
      throw Error("本批成果尚未全部核验登记，请刷新后重试。");
    let next;
    const accept=items=>{
      const paths=new Map(items.map(item=>[item.path,item]));
      next=verified.steps.map(step=>{
        const file=step.files.find(f=>f.role==="product");
        const item=paths.get(run.directory+"/"+step.id+"/"+file.name);
        if(!item||!selectable(item,route.target)||item.input_stage!==route.stage||
          item.source_run!==run.id||item.source_step!==step.id||!sameFileVersion(file,item))return null;
        return item;
      });
      return next.every(Boolean)&&new Set(next.map(item=>item.id)).size===next.length;
    };
    if(!live()||!await reloadInputs(live,accept)||!live())
      throw Error("成果、目录或处理设置已变化，未带入新一批。请刷新后核对文件状态。");
    detachSolution();detachNetwork();
    el("filter").value="";
    el("mode").value=route.target;
    el("mode").dispatchEvent(new Event("change"));
    // 切换后只展示本批对应状态，避免把同景的旧版本再次追加进来。
    el("input-stage").value=route.stage;
    el("input-run").value=run.id;
    if(route.target!=="mosaic")el("batch-size").value=String(run.snapshot.options.batch_size||12);
    changeChoice(next,true);
    window.workbenchView.show("production-panel");
    feedback("已按原顺序带入 "+next.length+" 景"+stageNames.get(route.stage)+"成果，原文件和目录勾选保留。请核对设置后检查方案。");
    if(route.target==="mosaic")initialHeaders();
    el("mode").focus();
  }
  function registrationNote(text="",failures=[]){
    el("register-note").textContent=text||"只添加文件引用，保留原有勾选。";
    el("register-note").classList.toggle("error",!!failures.length);
    el("register-errors").hidden=!failures.length;
    el("register-errors").open=false;
    el("register-reasons").replaceChildren(...failures.map(message=>node("li",message)));
  }
  function resetRegistration(){
    autoError=null;
    el("auto-registration").hidden=true;
    el("auto-errors").open=false;
    el("registration").hidden=true;
    el("register-kind").dataset.kinds="";
    el("register-kind").value="";
    registrationNote();
  }
  function pendingProducts(run,steps){
    const kind=el("register-kind").value,registered=new Set(run.registered_steps);
    const removed=new Set(run.removed_steps);
    return steps.filter(s=>(!kind||s.kind===kind)&&!registered.has(s.id)&&!removed.has(s.id));
  }
  function drawNetworkEntry(run){
    const selected=cameras(run),busy=active(run.status)||selected.some(step=>run.removed_steps?.includes(step.id));
    el("register-network").hidden=busy||run.snapshot.images.length<2||run.snapshot.images.length>64||selected.length!==run.snapshot.images.length;
    const originalPairs=pendingPairs(run);
    el("register-network").textContent=originalPairs?
      "按原组合转入控制网（"+originalPairs.pairs.length+" 对）":selected.every(s=>run.registered_steps?.includes(s.id))?"转到控制网":"加入相机影像并转到控制网";
    el("register-network").classList.toggle("primary",!!originalPairs);
    el("register-network").title=originalPairs?"复用本地相机，按原输入对应关系构网。联合平差后可按原组合生成 DEM。":"";
    el("ground-network").hidden=el("register-network").hidden||!["ortho","dom"].includes(run.snapshot.options.mode)||
      run.completed.filter(s=>s.kind==="ortho"&&!run.invalid_steps?.[s.id]).length!==run.snapshot.images.length;
  }
  function drawRegistration(run){
    drawNetworkEntry(run);
    const locked=!!registration||autoBusy(run),bulk=registration?.batch&&registration.live();
    el("register-network").disabled=el("ground-network").disabled=locked;
    for(const b of registrationButtons.values())if(b.dataset.register)b.disabled=locked;
    const products=batchProducts(run),route=nextProducts(run,products);
    drawAutoRegistration(run,products);
    el("registration").hidden=products.length<2&&!route||active(run.status);
    if(el("registration").hidden)return;
    const select=el("register-kind"),kinds=[...new Set(products.map(s=>s.kind))];
    if(select.dataset.kinds!==kinds.join(",")){
      const prior=select.value;
      select.replaceChildren(new Option("全部类型",""),...kinds.map(k=>new Option(registrationTypes.get(k),k)));
      select.value=kinds.includes(prior)?prior:"";
      select.dataset.kinds=kinds.join(",");
    }
    const allAdded=products.every(s=>run.registered_steps?.includes(s.id));
    if(allAdded&&!bulk)select.value="";
    select.hidden=kinds.length<2||allAdded&&!bulk;
    select.disabled=locked;
    const shown=products.filter(s=>!select.value||s.kind===select.value);
    const removed=new Set(run.removed_steps),omitted=shown.filter(s=>removed.has(s.id));
    const find=el("register-find");
    find.hidden=!omitted.length;
    find.disabled=locked;
    find.textContent="定位已移除项（"+omitted.length+"）";
    find.title="批量加入会跳过已移除的影像，找到对应成果后可逐项恢复";
    find.onclick=()=>{
      if(locked||!showingRun()||last!==run)return;
      const target=registrationButtons.get(omitted[0]?.id);
      if(target?.isConnected){target.scrollIntoView({block:"center"});target.focus({preventScroll:true});}
    };
    const total=shown.length;
    const left=pendingProducts(run,products).length;
    const next=el("register-next");
    next.hidden=!route||route.steps.some(step=>removed.has(step.id)||select.value&&step.kind!==select.value);
    if(!next.hidden){
      const pending=route.steps.some(step=>!run.registered_steps?.includes(step.id));
      next.textContent=(pending?"加入并转到":"转到")+(/^[A-Z]/.test(route.label)?" ":"")+route.label+"（"+route.steps.length+" 景）";
      next.title="只替换本次处理输入，不改原文件和目录勾选，不自动运行";
      next.disabled=locked||pendingControls.has(run.id);
      next.classList.toggle("primary",!left);
    }
    el("register-space").disabled=locked;
    el("register-count").textContent=`已加入本地输入 ${total-left-omitted.length} / ${total} 项`;
    const submit=el("register-batch");
    submit.hidden=autoBusy(run)||!left&&!bulk;
    submit.disabled=locked||!left||pendingControls.has(run.id);
    const retry=!el("register-errors").hidden&&el("register-reasons").children.length===left;
    submit.textContent=bulk?"正在加入本地输入…":(retry?"重试未加入项":"加入本地输入")+`（${left} 项）`;
    el("register-view").hidden=bulk||!run.directory||!run.registered_steps?.length;
    el("register-view").disabled=locked;
    el("register-stop").hidden=!bulk;
    el("register-stop").disabled=!!registration?.stop;
  }
  // Polling can replace last and every card. Bind requests to the selected
  // attempt and view instead of the object captured by the original card.
  function beginRegistration(run,batch=false){
    const view=runView,epoch=taskTicket,ticket=generation;
    const job={batch,live:()=>registration===job&&ticket===generation&&view===runView&&epoch===taskTicket&&
      showingRun()&&last.id===run.id&&last.attempt===run.attempt&&last.hash===run.hash};
    registration=job;
    drawRegistration(run);
    return job;
  }
  function endRegistration(){
    registration=null;
    if(showingRun())drawRegistration(last);
  }
  el("register-kind").addEventListener("change",()=>{
    if(!registration&&showingRun()){registrationNote();drawRegistration(last);}
  });
  el("register-batch").addEventListener("click",()=>register());
  el("register-next").addEventListener("click",()=>{
    if(registration||!showingRun()||el("register-next").hidden)return;
    const route=nextProducts(last);
    if(!route)return;
    const ready=transferGuard(()=>last?.task_id===current.id&&last.revision===current.revision);
    if(!ready()||draft.disk.stale||draft.disk.error){
      feedback("请先保存任务，完成处理草稿和目录的核对，再带入这批成果。",true,true);
      return;
    }
    const warning=draft.solution||draft.network?"将解除当前相机或控制网绑定。":
      draft.cameraPairs?"将解除待构网的像对组合。":"";
    const complete=route.steps.every(s=>last.registered_steps?.includes(s.id));
    if(!confirm("将本次运行的 "+route.steps.length+" 景"+stageNames.get(route.stage)+
      "成果用于「"+route.label+"」？"+(complete?"将替换处理草稿中的输入。":"先加入本地输入，核对通过后再替换草稿中的输入。")+
      warning+"原文件和本地勾选保留，不自动运行。"))return;
    return register(null,{route,ready});
  });
  el("register-view").addEventListener("click",()=>{
    if(!registration&&showingRun()&&last.directory)locateRegistered(last);
  });
  el("register-stop").addEventListener("click",()=>{
    if(!registration?.batch||!registration.live())return;
    registration.stop=true;
    el("register-stop").disabled=true;
    registrationNote("正在完成当前项，随后停止。");
  });
  const cameras=run=>run.completed.filter(step=>step.kind==="camera"&&!run.invalid_steps?.[step.id]);
  function pendingPairs(run){
    const o=run.snapshot.options;
    if(o.camera_pairs)return o.camera_pairs;
    if(o.pair_mode==="local"&&o.pairs?.length)return {
      pairs:o.pairs.map((p,i)=>o.pair_methods?.[i]?{...p,method:o.pair_methods[i]}:{...p}),
      backup_limits:o.backup_limits
    };
  }
  function cameraHandoff(run,steps,records,registered,recipe){
    // Completed steps can arrive in any order, even after a partial retry.
    // Match each product to the original frozen image via its own step index.
    const {images,steps:specs}=run.snapshot;
    const index=new Map(specs.filter(s=>s.kind==="camera").map(s=>[s.id,s.index]));
    const byPath=new Map(records.map(i=>[i.path,i])),mapping=new Map();
    for(const step of steps){
      const source=images[index.get(step.id)],file=step.files.find(f=>f.role==="product");
      const item=file&&byPath.get(run.directory+"/"+step.id+"/"+file.name);
      if(!source?.id||mapping.has(source.id)||!item||!selectable(item,"dem")||stageOf(item)!=="camera"||
          item.source_run!==run.id||item.source_step!==step.id||!sameFileVersion(file,item)||
          registered.has(step.id)&&registered.get(step.id)!==item.id)
        throw Error("有相机成果未登记、已变化或不属于原运行。请刷新记录并核对后重试。");
      mapping.set(source.id,item);
    }
    if(mapping.size!==images.length||new Set([...mapping.values()].map(i=>i.id)).size!==images.length||
       recipe?.pairs.some(p=>!mapping.has(p.left)||!mapping.has(p.right)))
      throw Error("原组合与本次相机成果不完整，请核对输入。");
    const inputs=images.map(i=>mapping.get(i.id));
    if(!recipe)return inputs;
    const rows=recipe.pairs.map(p=>({...p,left:mapping.get(p.left).id,right:mapping.get(p.right).id}));
    sendPairControl(inputs,rows,recipe.backup_limits);
  }
  el("register-network").addEventListener("click",()=>openNetwork(false));
  el("ground-network").addEventListener("click",()=>openNetwork(true));
  async function openNetwork(guided){
    const run=last,btn=el(guided?"ground-network":"register-network");
    if(registration||!showingRun()||active(run.status)||btn.disabled||btn.hidden)return;
    const steps=cameras(run),recipe=pendingPairs(run),registered=new Map();
    if(steps.length<2||steps.length!==run.snapshot.images.length)return;
    const job=beginRegistration(run);
    const valid=()=>{
      if(!job.live()||$("workspace").dataset.view!=="results-panel")return false;
      if(!dirty&&!saving&&!selectionPending)return true;
      feedback("任务或输入选择正在更改。请保存并等待更新完成，再将相机带入控制网。",true,true);
      return false;
    };
    const label=btn.textContent;
    try {
      for(const step of steps){
        if(!valid())return;
        if(run.registered_steps?.includes(step.id))continue;
        btn.textContent=`正在加入本地输入 · ${step.label||step.id}…`;
        const result=await api(`${url()}/${run.id}/${step.id}/register`,"POST",{handoff:true});
        if(!job.live())return;
        if(!result.product_id||result.errors.length)throw Error(result.errors.join("，")||"相机影像未登记");
        markRegistered(step);
        registered.set(step.id,result.product_id);
      }
      if(!valid())return;
      if(registered.size)await loadCatalog();
      if(!valid())return;
      const plan=!recipe&&current.region?await api("tasks/"+run.task_id+"/analysis/smart-plan"):null;
      if(!valid())return;
      const records=await api(url()+"/inputs");
      if(!valid())return;
      const inputs=cameraHandoff(run,steps,records,registered,recipe);
      if(recipe)return;
      const links=window.pairBatchUI.networkLinks(plan,run.snapshot.images);
      window.controlUI.useInputs(inputs.map(i=>i.id),links,guided?{run:run.id,version:run.hash}:null);
    } catch(error) {
      if(valid())feedback((registered.size?`已核对并加入 ${registered.size} 景。`:"")+error.message,true,true);
    } finally {
      btn.textContent=label;
      endRegistration();
    }
  }
  function registeredButton(b,step) {
    b.disabled=false;
    b.textContent="在本地输入查看";
    b.title="定位这项成果，保留当前勾选";
    delete b.dataset.register;
    b.dataset.locateInput=step.id;
  }
  function markRegistered(step){
    const ids=new Set(last.registered_steps);
    ids.add(step.id);
    // Keep the server's completion order so refresh does not reload every preview.
    last.registered_steps=last.completed.filter(s=>ids.has(s.id)).map(s=>s.id);
    if(last.removed_steps)last.removed_steps=last.removed_steps.filter(id=>id!==step.id);
    const b=registrationButtons.get(step.id);
    if(b)registeredButton(b,step);
    drawRegistration(last);
  }
  function locateRegistered(run,step) {
    if(current?.id!==run.task_id||el("runs").value!==run.id)return;
    const path=run.directory+"/"+(step?step.id+"/"+step.files.find(f=>f.role==="product").name:"");
    window.workbenchView.show("input-panel");
    catalogConditions={};$("catalog-search").value=path;
    $("catalog-search-form").requestSubmit();
  }
  async function register(single,forward) {
    if(registration||!showingRun()||autoBusy(last)||pendingControls.has(last.id))return;
    const run=last,bulk=!single;
    if(bulk&&(active(run.status)||el("registration").hidden))return;
    const steps=single?[single]:pendingProducts(run,forward?.route.steps||batchProducts(run));
    if(!steps.length&&!forward)return;
    const job=beginRegistration(run,bulk),attempted=new Map(),errors=new Map();
    try{
      for(const step of steps){
        if(!job.live())return;
        if(job.stop||pendingControls.has(run.id)||bulk&&(active(last.status)||$("workspace").dataset.view!=="results-panel")){
          job.stop=true;
          break;
        }
        if(last.registered_steps?.includes(step.id))continue;
        const name=step.files.find(f=>f.role==="product").name;
        attempted.set(step.id,name);
        if(bulk)registrationNote(`正在核对并加入 ${attempted.size} / ${steps.length} · ${name}`);
        else registrationButtons.get(step.id).textContent="正在校验…";
        try{
          if(last.invalid_steps?.[step.id])throw Error(last.invalid_steps[step.id]);
          const result=await api(`${url()}/${run.id}/${step.id}/register`,"POST",single?{}:{handoff:true});
          if(!job.live())return;
          if(result.errors.length||!result.product_id)throw Error(result.errors.join("，")||"未确认登记，请刷新记录。");
          markRegistered(step);
        }catch(error){
          if(!job.live())return;
          const b=registrationButtons.get(step.id);
          if(b)b.textContent=step.result.camera_method==="asp_translation"?"仅加入未改正的底片":"重新加入";
          if(!bulk){feedback(error.message,true,true);return;}
          errors.set(step.id,error.message);
        }
      }
      // A connection can break after a successful write. Reconcile once before
      // deciding which items still need retry and refreshing the local catalog.
      if(bulk)await refresh(run.id);
      if(!job.live())return;
      const confirmed=new Set(last.registered_steps),failures=[];
      for(const [id,name] of attempted)if(!confirmed.has(id))
        failures.push(name+" · "+(errors.get(id)||last.invalid_steps?.[id]||"暂未确认，请刷新记录。"));
      const done=attempted.size-failures.length;
      let warning="";
      if(done){
        try{await loadCatalog();}
        catch(error){warning="目录刷新失败，请稍后重试。"+error.message;}
      }
      if(!job.live())return;
      if(bulk){
        const note=(job.stop?"已停止 · ":"")+`本批已登记 ${done} 项`+
          (failures.length?` · ${failures.length} 项未确认，可重试剩余项。`:" · 原有勾选不变。");
        registrationNote(note+warning,failures);
        if(forward&&!job.stop&&!failures.length&&!warning){
          const live=()=>job.live()&&!job.stop&&forward.ready()&&$("workspace").dataset.view==="results-panel";
          try{await useRegistered(last,forward.route,live);}
          catch(error){if(job.live())registrationNote(error.message+(job.stop?" 已停止。":""));}
        }
      }else{
        const tip=single.kind==="dem"?"请在「更多操作」选择「设为参考地形」，检查覆盖范围，确认高程约定后绑定并保存。":
          single.kind==="geometry"?"这是球面投影影像，未消除地形位移。":"新引用默认未勾选。";
        feedback("已加入本地输入。"+tip+warning,!!warning,true);
        registrationNote();
      }
    }finally{endRegistration();}
  }
  function resultCard(run,step,selectedPeer) {
    const scope=run.snapshot?.output_scope==="images"?"影像出图范围":"研究区";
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
        if(zoom.disabled||!img.isConnected||current?.id!==run.task_id||el("runs").value!==run.id)return;
        const dialog=el("large");
        if(dialog.open)return;
        dismissPreview();
        enlarged={task:run.task_id,run:run.id,hash:run.hash,attempt:run.attempt,
          step:step.id,sha:thumbnail.sha256,link:img.src};
        el("large-img").src=img.src;el("large-img").alt=img.alt;
        el("large-label").textContent=img.alt+" · "+run.id.slice(0,8);
        dialog.onclose=()=>{if(!dialog.open)dismissPreview();};
        dialog.showModal();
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
    if (r.sampling) body.append(node("p",`相机采样 ${r.sampling.measured} / ${r.sampling.requested} · ${{attached:"已有相机表",scaled_cdr:"已核验 I/F 的整型相机",embedded_jigsaw:"已核验联合平差相机",asp_translation:"原相机与配套 ASP 平移",spiceinit:"本地核索引",spice_web:"ISIS 在线初始化",explicit_kplo:"显式指定 KPLO 核",explicit_lro:"NASA LRO 归档核"}[r.camera_method]||"初始化方式待核对"}`));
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
      body.append(node("p",`${scope}内 ${fmt(r.cloud.inside_points)} 点 · 直接落点的 DEM 像元 ${fmt(r.cloud.occupied_cells)} / ${fmt(r.cloud.region_cells)}`,r.cloud.inside_points?"":"prod-invalid"));
    }
    if (["dem","ortho","geometry","mosaic"].includes(step.kind)&&stats.valid_pixels<stats.area_pixels)
      body.append(node("p",`${scope}有 ${fmt(stats.area_pixels-stats.valid_pixels)} 个像元缺测，已保留为 NoData。`,"prod-gap"));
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
      info.append(node("p","再次正射投影时，优先选带缓冲的 DEM。它保留了出图范围边缘外的高程，供投影插值使用。","muted"));
    }
    for (const item of step.files.filter(f=>f.role!=="preview"))
      info.append(node("pre",`${item.role==="interpolation"?"带缓冲的 DEM · ":""}${run.directory}/${step.id}/${item.name}\n${item.sha256}`));
    body.append(info);
    if(!invalid)window.resultView?.action(run,step,body,selectedPeer);
    if(!invalid&&r.fusion)window.derivedTools.ortho(body,run,step,active(run.status));
    if(r.candidate&&step.kind==="dem")body.append(node("p","这是含外扩的临时候选，仅供复核。请用下方重新融合后的 DEM 登记或检查精度。","hint"));
    if(!invalid&&!r.candidate&&step.kind==="dem")window.heightCheckUI.action(body,run,step,active(run.status));
    if (registrable(run,step)) {
      const b=button(r.camera_method==="asp_translation"?"仅加入未改正的底片":"加入本地输入",
        ()=>b.dataset.locateInput?locateRegistered(run,step):registrationButtons.get(step.id)===b&&register(step));
      registrationButtons.set(step.id,b);
      if(run.registered_steps?.includes(step.id))registeredButton(b,step);
      else{
        b.dataset.register=step.id;
        if(run.removed_steps?.includes(step.id)&&r.camera_method!=="asp_translation"){
          b.textContent="恢复到本地输入";
          b.title="这项成果曾从本任务移除。恢复后保留当前勾选。";
        }
      }
      body.append(b);
    }
    card.append(body);
    return card;
  }
  function spiceAssistance(run,busy){
    const box=el("spice-assist"),s=run.snapshot,o=s.options;
    box.hidden=true;
    box.replaceChildren();
    if(busy||run.status!=="failed"||!/(spiceinit|no camera kernels|CK\/SPK|ISIS 在线初始化失败)/i.test(run.error||""))return;
    const step=s.steps.find(t=>t.id===run.active_step&&t.kind==="camera"&&t.tools?.includes("spiceinit"));
    if(!step||s.camera_solution||s.control_network)return;
    const id=s.images[step.index]?.product_id;
    box.hidden=false;
    box.append(node("strong",(id?id+" · ":"")+(o.spice_web?"ISIS 在线初始化失败":
      /no camera kernels/i.test(run.error)?"本地未匹配到相机核文件":"请核对本地 SPICE 数据")));
    if(run.revision!==run.current_revision){
      box.append(node("p","当前查看的是历史配置。请在「影像处理」中核对输入，检查并补齐 SPICE。"));
      return;
    }
    const count=s.steps.filter(t=>t.kind==="camera"&&t.tools?.includes("spiceinit")).length;
    const buttons=node("div",undefined,"button-row");
    const live=()=>showingRun()&&last.id===run.id&&last.hash===run.hash&&last.attempt===run.attempt&&last.status==="failed";
    const check=online=>{if(live())window.dataCenter.openRunKernels(run,online);};
    const local=button("检查本地 SPICE",()=>check(false));
    const online=button("联网查询缺项（"+count+" 景）",()=>check(true));
    online.classList.add("primary");
    buttons.append(local,online);
    if(o.mode==="camera"){
      buttons.append(button(o.spice_web?"改用本地初始化":"改用在线初始化",()=>{
        if(live())return restoreCamera(run,!o.spice_web).catch(e=>{if(live())feedback(e.message,true,true);});
      }));
    }else buttons.append(button("前往影像处理",()=>window.workbenchView.show("production-panel")));
    box.append(node("p",(o.spice_web?"服务不可用、版本不兼容或该时段没有可用数据都可能导致失败。":
      "请核对姿态与轨道文件是否覆盖拍摄时段，以及本地索引能否找到它们。")+
      "按此次运行的输入检查，确认后才下载。启用新核文件后请重新检查方案，旧记录保持不变。","prod-note"),buttons);
  }
  // 失败运行只带回原来的相机处理输入。不同任务、变更过的文件或迟到的响应都不能覆盖当前表单。
  async function restoreCamera(run,web=false){
    const s=run.snapshot,o=s.options,ids=o.image_ids;
    const live=transferGuard(()=>run.task_id===current?.id&&run.revision===current.revision&&
      last?.id===run.id&&last.hash===run.hash&&last.attempt===run.attempt&&last.status==="failed");
    if(!live()||o.mode!=="camera"||!ids?.length||ids.length!==s.images.length)
      throw Error("请先保存更改，核对当前任务与失败运行的版本。");
    const replace=mode()!=="camera"||replacesInputs(ids)||draft.network||draft.solution||
      Number(el("batch-size").value||12)!==(o.batch_size||12)||
      Object.entries(tuning).some(([key,param])=>el(key).value!==String(o.isis?.[param]??""));
    if(replace&&!confirm("将用失败运行的 "+ids.length+" 景和相机处理参数替换当前处理设置，保留旧成果。继续吗？"))return;
    const accept=items=>ids.every((id,i)=>id===s.images[i].id&&id!==current.reference_dem?.product_id&&
      samePairInput(s.images[i],items.find(f=>f.id===id)));
    if(!live()||!await reloadInputs(live,accept)||!live())throw Error("原影像、目录或当前操作已变化，请核对本地输入后重新检查。");
    detachSolution();detachNetwork();
    el("mode").value="camera";
    el("mode").dispatchEvent(new Event("change"));
    el("batch-size").value=String(o.batch_size||12);
    for(const [key,param] of Object.entries(tuning))el(key).value=o.isis?.[param]??"";
    changeChoice(ids.map(id=>entries.find(item=>item.id===id)));
    el("cal").checked=!!o.confirm_calibrated;
    el("spice").checked=false;
    el("web").checked=web;
    invalidate(null);showSpiceChoice();
    window.workbenchView.show("production-panel");
    feedback("已载入原运行的 "+ids.length+" 景，"+(web?"开启 WEB 在线初始化。":"使用本地 SPICE。")+"请检查方案后启动新运行。");
    el("web-field").scrollIntoView({block:"nearest"});
    el("plan").focus({preventScroll:true});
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
    spiceAssistance(run,busy);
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
    const registered=new Set(run.registered_steps);
    if (!last||last.id!==run.id||changedPeers||active(last.status)!==busy||last.completed.length!==run.completed.length||
        last.attempt!==run.attempt||run.completed.some((step,i)=>last.completed[i].id!==step.id)||
        last.registered_steps?.some(id=>!registered.has(id))||
        JSON.stringify(last.removed_steps||[])!==JSON.stringify(run.removed_steps||[])||
        JSON.stringify(run.invalid_steps)!==JSON.stringify(last.invalid_steps)) {
      const peer=changedPeers&&last?.id===run.id?el("results").querySelector(".rv-spot-revisions select")?.value:null;
      releaseImages(run);
      registrationButtons.clear();
      el("results").replaceChildren(...run.completed.slice().reverse().map(step=>resultCard(run,step,peer)));
      drawnHeightMenu=heightMenu;
    }else{
      // 仅新增登记时保留已展开的详情、焦点和缩略图。
      for(const step of run.completed){
        const b=registrationButtons.get(step.id);
        if(b?.dataset.register&&registered.has(step.id))registeredButton(b,step);
      }
    }
    const snap=run.snapshot;
    el("path").textContent=[run.directory,...snap.images.map(i=>i.path),snap.reference?.path,
      "方案 SHA-256 "+run.hash,...snap.warnings].filter(Boolean).join("\n");
    el("log").textContent=run.log_tail||"暂无工具输出";
    if(last&&last.attempt!==run.attempt)resetRegistration();
    last=run;
    drawRegistration(run);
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
        if(Number.isFinite(Date.parse(row.created_at)))opt.dataset.when=when;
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
    const others=items.filter(r=>(active(r.status)||autoActive(r))&&r.id!==id);
    const keys=others.map(r=>r.id).join(" ");
    if(links.dataset.ids!==keys||links.children.length!==others.length){
      links.dataset.ids=keys;
      links.replaceChildren(...others.map(row=>button("",()=>{
        feedback("",false,true);refresh(row.id);
      })));
    }
    others.forEach((r,i)=>{
      const progress=Number.isInteger(r.finished)?" · 已保存 "+r.finished+" 步":"";
      links.children[i].textContent="查看"+(!active(r.status)?"自动登记":r.request?"后台任务":"正在运行的任务")+" · "+r.title+" · "+runPhase(r)+progress;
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
    }
    try {
      const {items,issues=[],versions}=await api(url());
      if (ticket!==historyTicket) return;
      menu={items,versions};
      watchingRuns=items.some(row=>active(row.status)||autoActive(row));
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
      if(record)row.auto_register=record.auto_register;
      if(record&&(row.status!==record.status||(row.request??null)!==(record.request??null))){
        // 两次读取之间可能刚好启动或停止。按后到的详情同步下拉菜单和轮询。
        row.status=record.status;row.request=record.request;
        history(items,id);
      }
      // 查看历史记录时，侧栏依然显示正在后台执行的运行。
      const running=items.find(row=>active(row.status));
      watchingRuns=!!running||items.some(autoActive);
      observeRegistrations(items);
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
      if(menu)observeRegistrations(menu.items);
      el("history-tools").hidden=false;
      el("empty").hidden=true;
      window.workflowProduct?.clear();
      window.resultAssessment?.clear();
      if(menu?.versions)window.workflowProduct?.show(null,menu.versions,menu.items,refresh);
      dismissPreview();
      feedback(e.message,true,true);historyLoadError=true;
      el("detail").hidden=true;
      if(watchingRuns||pendingAtRead||pendingControls.size||last&&active(last.status)||autoActive(last))
        timer=setTimeout(()=>refresh(requested),4000);
    }
  }

  const showingRun=()=>last&&last.task_id===current?.id&&el("runs").value===last.id&&!el("detail").hidden;
  async function control(action,trigger) {
    if (!showingRun()||pendingControls.has(last.id)) return;
    if (!trigger&&(el(action).hidden||el(action).disabled))return;
    const resume=action==="resume"||action.startsWith("retry-");
    if (resume&&dirty) return feedback("当前有未保存的更改，请先保存任务。",true,true);
    if (resume&&last.snapshot.options.spice_web&&last.snapshot.steps.some(s=>s.tools?.includes("spiceinit")&&
        !last.completed.some(c=>c.id===s.id))&&!confirm("原方案开启了 WEB。继续时会向 ISIS 服务发送尚未初始化的影像标签，确认继续？"))return;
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
  el("refresh").addEventListener("click",()=>{
    if(autoCatalog.warning)autoCatalog.pending=true;
    autoError=null;feedback("",false,true);refresh();
  });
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
      return !now.trial||["image_ids","mode","resolution_m","dem_resolution_m","blend","tile_size","partition_scope","output_scope",
        "camera_solution","matching","map_spacing_m","custom_match","windows","auto_margin","isis","bundle",
        "trial","pair_mode","pairs","trial_pairs","backup_limits"].some(k=>serialize(now[k]??null)!==serialize(o[k]??null));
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
      const scope=o.output_scope==="images"?"影像范围":o.partition_scope?"原分区（"+scopeName(o.partition_scope)+"）":"研究区";
      if(!confirm("用本版两景和 "+window.trialsUI.name(o.matching)+" 替换处理草稿，在"+scope+
        "准备中心 256 米试匹配并勾选双景相对平差？"+rangeChange+"不会启动计算。"))return;
    }else if(targetChanged||differentTrial(o)){
      const scope=o.output_scope==="images"?"影像范围":o.partition_scope?scopeName(o.partition_scope):"完整研究区";
      if(!confirm((targetChanged?"生产目标已变化。":"当前处理草稿与本次试验不同。")+"用试验的输入和参数替换草稿？"+
        (adjust?"将勾选双景相对平差，仍为试匹配。":retry?"载入后仍为试匹配。":"将带入正式设置，范围为"+scope+"。")+"不会启动计算。"))return;
    }
    const ref=draft.solution?.ref;
    const sameCamera=o.camera_solution?["id","run_id","version","solution_sha256"].every(k=>
      ref?.[k]&&ref[k]===o.camera_solution[k]):!ref&&!draft.network&&(o.pair_mode==="local")===localBatch()&&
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
      const replay={impact:{revision:run.revision},live:unchanged,
        options:{...o,pair_methods:methods},trialPicks:retry?key:o.trial_pairs.length<o.pairs.length?o.trial_pairs:null,
        receipt:run.snapshot.camera_review};
      if(o.pair_mode==="local"){
        const rows=o.pairs.map((p,i)=>methods[i]?{...p,method:methods[i]}:{...p});
        const cameras=run.snapshot.images.map(im=>({image_id:im.id,sensor:im.sensor,product_id:im.product_id,group:"local"}));
        await installLocalBatch(run.snapshot.images,cameras,rows,unchanged,replay);
      }else{
        const cameras=run.snapshot.images.map((im,i)=>({image_id:im.id,sensor:im.sensor,product_id:im.product_id,
          group:run.snapshot.camera_solution.updated[i].group}));
        await useSolution(o.image_ids,"multi",o.camera_solution,cameras,replay);
      }
      el("zone").value=o.trial.zones?"many":o.trial.zone;
      el("size-m").value=o.trial.width_m;
      window.trialsUI.restore({trial:retry,methods:o.trial.methods,zones:o.trial.zones,custom});
      invalidate(null);applyMode();markDraft();
      const batchScope=o.trial_pairs.length<o.pairs.length?
        "试验只选了 "+o.trial_pairs.length+" 对，正式方案包含全部 "+o.pairs.length+" 对。":"";
      feedback((retry?"已载入第 "+(key[0]+1)+" 对的重试设置，请核对方法并检查方案。":
        batchScope+"已带入影像和逐对方法。未指定的像对保留同版同组的原方法，其余沿用统一设置。请检查正式方案。")+
        (o.spice_web||o.nac_spice?"如需联网，请重新开启。":""));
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
    draft.outputScope=o.output_scope;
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
    el("cal").checked=el("spice").checked=el("web").checked=false;
    invalidate(null);applyMode();markDraft();
    const scope=o.windows?"保留原手动窗口":o.output_scope==="images"?"按影像范围定位":o.partition_scope?"沿用所选分区":"按完整研究区定位";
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
    const local=o.spice_web?"已关闭原方案的 WEB 在线初始化，需要时请重新开启。":
      !el("spice-field").hidden&&o.nac_spice?"将先检查本地缓存，联网需另行确认。":"";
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
    if(scope)delete draft.outputScope;
    draft.partitionScope=scope||undefined;
  }
  function sameFileVersion(image,item){
    if(image.size!==item.size||draft.disk.invalid?.has(item.id))return false;
    // 重新导入同一路径时，目录 ID 不变。快照为纳秒整数，目录传十进制字符串。
    if(image.attrs?.[2]!=null&&image.attrs[2]!==item.size)return false;
    const [record,key]=image.attrs?.[3]!=null?[image.attrs,3]:[image,"mtime_ns"];
    if(typeof record[key]==="string")return record[key]===item.mtime_ns;
    return /^-?\d+$/.test(item.mtime_ns)&&
      window.recordJSON.equal(record,key,window.recordJSON.parse("["+item.mtime_ns+"]"),0);
  }
  function samePairInput(image,item){
    return !!item&&!!image&&image.id===item.id&&image.path===item.path&&
      selectable(item,"dem")&&sameFileVersion(image,item);
  }
  // 保留筛选时的文件版本及左右顺序，共景只准备一次。不能按景号另找原片代替。
  async function useLocalPairs(pairs,source,forControl=false){
    if(!Array.isArray(pairs)||!pairs.length||pairs.length>128)throw Error("请选择 1–128 对本地像对。");
    const files=new Map(),cameras=[],rows=[],seen=new Set();
    for(const {left,right} of pairs){
      const key=JSON.stringify([left.id,right.id].sort());
      if(!left.id||!right.id||left.id===right.id||seen.has(key)||left.sensor!==right.sensor||
         !["ShadowCam","LROC NAC"].includes(left.sensor)||!left.scene||!right.scene||
         left.scene.replace(/[LR]$/,"")===right.scene.replace(/[LR]$/,""))
        throw Error("请去掉重复像对，并用同一传感器的不同观测组对。");
      seen.add(key);
      for(const s of [left,right]){
        const file={...s.file_version,id:s.id};
        if(files.has(s.id)){
          if(fileKey(files.get(s.id))!==fileKey(file))throw Error("同一影像的文件版本不一致，请重新筛选。");
          continue;
        }
        files.set(s.id,file);
        cameras.push({image_id:s.id,product_id:s.product||s.scene,group:"local",
          sensor:s.sensor==="ShadowCam"?"shadowcam":"nac",input_stage:s.input_stage});
      }
      rows.push({left:left.id,right:right.id});
    }
    if(forControl)return preparePairControl([...files.values()],rows,source);
    return installLocalBatch([...files.values()],cameras,rows,source);
  }
  // The direction and main/backup assignment are production data. Control links
  // are undirected scheduling hints and may change as the user adds bridges.
  function sendPairControl(items,pairs,limits){
    const ids=items.map(i=>i.id),pos=new Map(ids.map((id,i)=>[id,i+1]));
    const links=pairs.map(p=>[pos.get(p.left),pos.get(p.right)].join("-"));
    const files=items.map(({id,path,size,mtime_ns})=>({id,path,size,mtime_ns}));
    const recipe={files,pairs:pairs.map(p=>({...p}))};
    if(limits)recipe.backup_limits={...limits};
    return window.controlUI.useInputs(ids,links,null,recipe)!==false;
  }
  async function readPairInputs(originals,live){
    // 先只读核对，不让目录刷新在用户确认前解除原草稿的相机或像对绑定。
    if(!live())throw Error("请先保存任务，等本地勾选和处理草稿更新完成。");
    const ticket=inputTicket,records=await api(url()+"/inputs");
    if(!live()||ticket!==inputTicket)throw Error("输入或页面已变化，请重新核对组合。");
    const byId=new Map(records.map(i=>[i.id,i]));
    const items=originals.map(i=>byId.get(i.id));
    if(originals.some((o,i)=>!samePairInput(o,items[i])))
      throw Error("组对后文件已变化或缺失。保留原组合，请先核对本地输入。");
    return {records,items,ticket};
  }
  async function preparePairControl(originals,pairs,source,limits){
    if(!pairs.length||originals.length<2||originals.length>64)
      throw Error("请先选择 2–64 景的本地像对组合。");
    const live=transferGuard(source);
    const {records,items,ticket}=await readPairInputs(originals,live);
    if(!live()||ticket!==inputTicket)return false;
    if(items.every(i=>stageOf(i)==="camera"))return sendPairControl(items,pairs,limits);
    if(!confirm("联合平差需要已初始化的原幅相机 CUB。将这 "+items.length+" 景带入相机初始化，保留 "+
      pairs.length+" 对，替换本次处理输入和绑定？已有相机表会复用。不会启动计算或联网。"))return false;
    if(!live())return false;
    inputTicket++;readingInputs=0;
    setCatalog(records);
    detachSolution();detachNetwork();
    delete draft.cameraPairs;
    el("mode").value="camera";
    el("mode").dispatchEvent(new Event("change"));
    for(const name of confirmations)el(name).checked=false;
    changeChoice(items);
    draft.cameraPairs={pairs:pairs.map(p=>({...p})),inputs:items.map(stamp)};
    if(limits)draft.cameraPairs.backup_limits={...limits};
    applyMode();markDraft();
    window.workbenchView.show("production-panel");
    feedback("相机准备 · 已保留 "+pairs.length+" 对。核对定标和 SPICE 设置，检查方案后运行，完成时按原组合转入控制网。");
    return true;
  }
  async function controlFromBatch(solution){
    if(!localBatch()||draft.solution!==solution)throw Error("本地编组已变化，请重新核对。");
    const opts={image_ids:chosen.map(i=>i.id)};
    window.pairBatchUI.read(solution,opts);
    const selected=new Set(opts.image_ids);
    const key=JSON.stringify([solution.batch,solution.backupLimits]);
    return preparePairControl(chosen.filter(i=>selected.has(i.id)),solution.batch,
      ()=>draft.solution===solution&&key===JSON.stringify([solution.batch,solution.backupLimits]),opts.backup_limits);
  }
  function pairScopeText(){
    if(draft.partitionScope)return "按选定分区出图（"+scopeName(draft.partitionScope)+"）";
    return imageScope()?"按影像范围出图":"按研究区裁切";
  }
  function applyPairScope(){
    // An earlier selection boundary is optional. Keep an explicit partition
    // independent of the current availability of the area editor.
    if(!current.region&&!draft.partitionScope&&!imageScope()){
      draft.outputScope="images";
      draft.followPartition=false;
      delete draft.tileChoice;
    }
  }
  async function installLocalBatch(originals,cameras,rows,source,replay=null){
    const ids=originals.map(f=>f.id);
    if(ids.length<2||ids.length>64)throw Error("本地批量 DEM 每组最多 64 景，请减少像对或分批带入。");
    const live=transferGuard(source);
    if(!live())throw Error("任务或像对已变化，请先保存更改再重新筛选。");
    if(!replay&&(draft.cameraPairs||mode()==="stereo_dom"||draft.network||draft.solution||replacesInputs(ids)||trying()||el("crop-mode").value!=="auto")&&
       !confirm((draft.cameraPairs?"将解除待构网的 "+draft.cameraPairs.pairs.length+" 对组合。\n":"")+
         (mode()==="stereo_dom"?"将改为逐对生成 DEM。若要合成一幅并接续 DOM，请取消后按组合建控制网。\n":"")+
         "用这 "+rows.length+" 对、"+ids.length+" 景替换本次输入和原分组？将解除原绑定，"+
         (!current.region&&!draft.partitionScope?"按影像范围出图":pairScopeText())+"，关闭仅试匹配和联网选项。已有文件保留，不会启动计算。"))
      return false;
    let changed=false;
    const accept=items=>{
      const byId=new Map(items.map(i=>[i.id,i]));
      changed=originals.some(im=>!samePairInput(im,byId.get(im.id)));
      return !changed;
    };
    if(!live()||!await reloadInputs(live,accept)||!live()){
      if(changed)throw Error("组合中有文件已变更、缺失或异常。未带入任何像对，请复查本地输入后重新筛选。");
      throw Error("目录、任务或处理设置已变化，未带入组合，请重新核对。");
    }
    const next=ids.map(id=>entries.find(item=>item.id===id));
    detachSolution();detachNetwork();
    el("mode").value="dem";
    el("mode").dispatchEvent(new Event("change"));
    if(!replay)applyPairScope();
    draft.solution={local:true,cameras,batch:rows,files:next.map(fileKey),
      previousBundle:el("bundle").checked,previousScope:el("crop-mode").value};
    for(const [i,camera] of cameras.entries())camera.input_stage??=stageOf(next[i]);
    el("crop-mode").value="auto";
    el("trial").checked=el("cal").checked=el("spice").checked=el("web").checked=false;
    if(replay){
      const o=replay.options;
      draft.solution.trialPicks=replay.trialPicks;
      draft.solution.backupLimits={...o.backup_limits};
      draft.outputScope=o.output_scope;
      draft.partitionScope=o.partition_scope;
      importGrid(o);
      el("bundle").checked=!!o.bundle;
      el("matching").value=o.matching;
      el("margin").value=o.auto_margin;
      if(o.map_spacing_m!=null)el("map-m").value=o.map_spacing_m;
      for(const [name,k] of Object.entries(tuning))el(name).value=o.isis?.[k]??"";
      draft.followPartition=false;
      el("tiling").checked=!!o.tile_size;
      draft.tileChoice=o.tile_size?{key:tileKey(),edge:o.tile_size}:null;
    }
    changeChoice(next);
    invalidate(null);applyMode();markDraft();
    window.workbenchView.show("production-panel");
    feedback("已带入 "+rows.length+" 对、"+ids.length+" 景，"+pairScopeText()+"。请核对分组、定标状态和格距，再点「检查方案」。");
    el("pair-batch").scrollIntoView({block:"nearest"});
    return true;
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
    applyPairScope();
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
      feedback("已载入 "+next.length+" 景，按预览网格建议 "+previewResolution+" m。单景投影完成并加入本地输入后，可返回在线检索复核有效区。");
    }else feedback("已按推荐顺序载入 "+next.length+" 景。请核对参数后检查方案。");
  }
  async function useDemRecipe(data,source){
    const recipe=data.dem_recipe;
    if(data.stale||data.dem_recipe_issue||!recipe?.pairs?.length||!recipe.files?.length||
       !data.binding?.solution_sha256)throw Error("原组合或相机版本不可用，请重新核对平差结果。");
    const ids=recipe.files.map(f=>f.id),used=new Set(recipe.pairs.flatMap(p=>[p.left,p.right]));
    const byId=new Map(data.cameras.map(c=>[c.image_id,c]));
    const cameras=ids.map(id=>byId.get(id));
    if(byId.size!==data.cameras.length||new Set(ids).size!==ids.length||ids.length!==used.size||
       ids.some(id=>!used.has(id)||byId.get(id)?.group==null)||new Set(cameras.map(c=>c.group)).size!==1)
      throw Error("原组合缺少改正相机或跨越不同分网，请核对控制网连接并联合平差。");
    return useSolution(ids,"multi",data.binding,cameras,null,null,source,false,recipe);
  }
  async function useSolution(ids,kind,ref,cameras=[],change=null,expectedVersion=null,source=null,fromTrial=false,recipe=null){
    const task=current.id;
    const live=transferGuard(source||change?.live);
    const pending=recipe&&await readPairInputs(recipe.files,live);
    const ready=pending?live()&&pending.ticket===inputTicket:live()&&await reloadInputs(live)&&live();
    if(!ready)throw Error("输入、页面或处理设置已变化，未载入相机版本。请核对后重试。");
    if(change&&(current.revision!==change.impact.revision||dirty||saving||selectionPending||!change.live()))
      throw Error("预演已过期。请保存任务和本地勾选后重新打开。");
    const next=pending?pending.items:ids.map(id=>entries.find(item=>item.id===id));
    if(!next.length||next.some(i=>!i||i.id===current.reference_dem?.product_id||!i.path.toLowerCase().endsWith(".cub")))
      throw Error("控制网影像不在当前本地输入中，请检查原件。");
    if(["dem","stereo_dom"].includes(kind)&&ids.length!==2)throw Error("立体重建需选择两个不同观测。");
    const batch=kind==="multi";
    if(batch&&(next.length<2||next.length>64||cameras.length!==next.length||cameras.some((c,i)=>c.image_id!==ids[i])))
      throw Error("请选择同一相机解的 2–64 景影像。");
    let auto=null;
    if(batch&&!change&&!recipe&&!current.region&&expectedVersion)
      throw Error("该选片方案需要原研究区。请核对保存的范围，或直接按本地像对组合生成 DEM。");
    if(batch&&!change&&!recipe&&current.region){
      const plan=await api("tasks/"+task+"/analysis/smart-plan");
      if(!live())throw Error("任务或处理草稿已变化，请重新载入。");
      auto=window.pairBatchUI.automatic(plan,cameras);
      if(expectedVersion&&(plan.version!==expectedVersion||!auto.added.length))
        throw Error("方案已更换或无法完整匹配，请重新核对组片。");
      auto.version=plan.version;
      if(auto.added.length)auto.scope=plan.options?.partition_scope||null;
    }
    if(!fromTrial&&!change&&(draft.cameraPairs||draft.network||replacesInputs(ids)||draft.solution?.batch?.length||draft.solution&&draft.solution.ref?.id!==ref.id||
        trying()||el("bundle").checked||batch&&el("crop-mode").value!=="auto")&&
        !confirm((draft.cameraPairs?"将解除待构网的 "+draft.cameraPairs.pairs.length+" 对组合。\n":"")+
          (recipe?"用本次平差版本和构网时保存的 "+recipe.pairs.length+" 对替换当前分组？":"用选定的联合平差相机替换当前处理设置？将解除原绑定和分组。")+
          "关闭双景平差与试匹配。已有成果保留。"))
      return false;
    if(pending){
      inputTicket++;readingInputs=0;
      setCatalog(pending.records);
    }
    if(auto?.added?.length)inheritPartition(auto.scope);
    if(!change&&!fromTrial)applyPairScope();
    detachSolution();detachNetwork();
    el("mode").value=batch?"dem":kind;draft.modeEdited=true;
    el("mode").dispatchEvent(new Event("change"));
    draft.solution={ref,files:next.map(fileKey),previousBundle:el("bundle").checked};
    if(batch){
      Object.assign(draft.solution,{cameras,batch:auto?.added||[],previousScope:el("crop-mode").value});
      if(recipe){
        draft.solution.batch=recipe.pairs.map(p=>({...p}));
        draft.solution.backupLimits={...recipe.backup_limits};
      }
      if(auto?.added?.length)draft.solution.selectionVersion=auto.version;
      el("crop-mode").value="auto";
    }
    if(change){
      const o=change.options;
      draft.outputScope=o.output_scope;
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
    el("bundle").checked=false;el("cal").checked=false;el("trial").checked=false;el("spice").checked=el("web").checked=false;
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
    feedback(batch?pairScopeText()+"。"+(current.region?"可按改正相机智能选片，也可手动选择主像对和备用对，再检查方案。":
      "可直接添加主像对和备用对，再检查方案。"):"已载入 "+next.length+" 景改正相机，请核对输入级别和处理目标。");
    if(auto?.added.length){
      const linked=next.length-new Set(auto.added.flatMap(p=>[p.left,p.right])).size;
      feedback("已载入组片方案 v"+auto.version+" · 主对 "+(auto.added.length-auto.backup)+" · 备用 "+auto.backup+"。"+
        (linked>0?"另有 "+linked+" 景未组对，保留在相机解中，不参与本次密集匹配。":"")+
        pairScopeText()+"。请核对启用门槛与分辨率，检查方案后运行。");
    }
    else if(auto?.reason)feedback(auto.reason,true);
    if(recipe){
      feedback("已按构网时的组合带入 "+recipe.pairs.length+" 对，使用联合平差版本 "+ref.id.slice(0,8)+
        "，"+pairScopeText()+"。请核对格距和匹配方法。"+(recipe.pairs.length>1?"检查方案后可选「批量生成并融合」。":"检查方案后可运行。"));
      el("pair-batch").scrollIntoView({block:"nearest"});
    }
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
    if(stage==="dem"&&incoming.length>2)return pickDemPairs(incoming);
    if(pair&&incoming.length!==2)throw Error("当前目标需要同一传感器的两次观测。多对融合请先从控制网选择统一平差相机。");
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
  window.productionUI={imageScope,partitionScope:()=>draft?.partitionScope||null,inheritPartition,hasDraft:()=>!!draft?.disk?.has,mosaicMode,reset,close,invalidate,syncGrid,prepareWorkflow,useSolution,useSelection,usePartition,usePair:ids=>selectPair(ids,null),useNetwork,load,unsaved,flushDraft:flushAllDrafts,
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
    prepareBundleTrial,restoreCamera,useLocalPairs,controlFromBatch,useDemRecipe,
    inputPath:id=>entries.find(item=>item.id===id)?.path,
    pairSources:()=>{
      const available=entries.filter(item=>eligible(item,"dem"));
      const selectedIds=available.filter(item=>item.selected).map(item=>item.id);
      return {
        ids:chosen.map(item=>item.id),images:chosen.filter(item=>eligible(item,"dem")).map(item=>item.id),
        pair:isPair()&&!multi(),manual:!!draft?.orders?.[group()],
        binding:localBatch()?"本地批量像对":draft?.solution?"改正相机":draft?.network?"控制网":"",
        availableIds:available.map(item=>item.id),stages:Object.fromEntries(available.map(item=>[item.id,stageOf(item)])),
        all:available.length,selected:selectedIds.length,selectedIds
      };
    },
    auxiliaryInputs:()=>({ids:chosen.map(i=>i.id),mode:mode()}),
    catalogChanged};
})();
