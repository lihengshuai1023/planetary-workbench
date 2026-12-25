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
    stereo_dom: "用两次不同观测生成 DEM，随后按新地形正射和镶嵌。可选双景相对平差。",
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
  let generation=0, inputTicket=0, historyTicket=0, planTicket=0, timer=null;
  let entries=[], chosen=[], loaded=false, checked=null, last=null, starting=false;
  let availablePage=0;
  const pageSize=40;
  let draft=null, reportedRun=null, needsReview=false;
  const drafts=new Map(), duplicateNames=new Set();
  const tuning={dark:"lronaccal.darkfiletype",delta:"lronacecho.delta",rows:"lronacecho.smoothingrows",bias:"shadowcamcal.biasavgtype"};
  const fields=["zone","size-m","map-m","mode","res","dem-res","ref-sun","ref-trace","blend","matching","crop-mode","margin","filter",...Object.keys(tuning)];
  const confirmations=["cal","ortho","spice"];
  const multi=()=>mode()==="dem"&&Array.isArray(draft?.solution?.batch);
  const group=()=>multi()?"multi":mode()==="mosaic"?"mosaic":isPair()?"pair":"images";
  const limit=()=>multi()?64:isPair()?2:240;
  const batchSize=()=>Number(el("batch-size").value||12);
  function updateBatches(){
    const size=batchSize(), candidates=entries.filter(i=>eligible(i)&&i.selected).length;
    const offer=candidates>12&&candidates<=limit()&&candidates!==chosen.length;
    el("batches").hidden=isPair()||(!offer&&chosen.length<2);
    el("batch-load").hidden=!offer;
    el("batch-load").textContent="分批载入 "+candidates+" 景";
    el("batch-size").disabled=mode()==="mosaic";
    el("batch-note").textContent=mode()==="mosaic"?"统一按 512 × 512 像元分块镶嵌":
      !Number.isInteger(size)||size<1||size>12?"每批请填 1–12 景":
      chosen.length?"按当前顺序处理 "+Math.ceil(chosen.length/size)+" 批"+(mode()==="dom"?"，最后统一镶嵌":""):"";
  }
  const fileKey=i=>JSON.stringify([i.id,i.path,i.size,i.mtime_ns]);
  const label=i=>duplicateNames.has(basename(i.path))?
    basename(i.path)+" · "+(i.path.slice(0,i.path.lastIndexOf("/"))||"/"):basename(i.path);
  const images=new Set();
  const pendingControls=new Map();
  const runPhase=run=>active(run.status)&&run.request==="pause"?"已请求暂停":
    active(run.status)&&run.request==="cancel"?"正在取消":states[run.status]||"待核对";
  let historyOptions="";
  const networkBox=node("div"),networkInfo=node("p",undefined,"prod-note");
  networkBox.id="prod-network"; networkBox.hidden=true;
  networkBox.append(networkInfo,button("解除控制网绑定",()=>{
    detachNetwork();
    applyMode();
    feedback("已解除控制网绑定，已恢复之前的平差和匹配范围设置。");
  }));
  el("crop").append(networkBox);

  const solutionBox=node("div",undefined,"notice"),solutionInfo=node("p");
  solutionBox.id="prod-solution";solutionBox.hidden=true;
  solutionBox.append(solutionInfo,button("解除相机绑定",()=>{
    const grouping=multi();
    if(grouping&&draft.solution.batch.length&&!confirm("解除版本绑定将清空本次像对分组，已有运行保留。继续吗？"))return;
    detachSolution();applyMode();feedback(grouping?"已解除多像对绑定，请重新选择输入。":"已切回本地原件，请重新检查处理方案。");
  }));
  el("tune").before(solutionBox);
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
    delete draft.network;
    showCropFields();
    invalidate("已解除控制网绑定");
  }
  function showNetwork() {
    const binding=draft?.network;
    networkBox.hidden=!binding;
    el("crop-mode").disabled=!!binding||multi();
    el("bundle").disabled=!!binding||!!draft?.solution;
    el("bundle").parentElement.hidden=!!draft?.solution;
    el("bundle").parentElement.nextElementSibling.hidden=!!draft?.solution;
    el("mode").querySelector('option[value="dem"]').textContent=multi()?"多像对立体 DEM":"双景立体 DEM";
    el("tune").hidden=mode()==="mosaic"||!!binding||!!draft?.solution;
    solutionBox.hidden=!draft?.solution;
    if(draft?.solution){
      el("bundle").checked=false;
      solutionInfo.textContent="已绑定联合平差相机 "+draft.solution.ref.id.slice(0,8)+" · 使用相机副本，跳过重复改正。";
      if(draft.solution.change)solutionInfo.textContent+=" 由运行 "+draft.solution.change.source.slice(0,8)+" 更换相机，另建运行。";
    }
    if (!binding) return;
    const {run_id,version}=binding.ref;
    networkInfo.textContent=`已绑定控制网 ${run_id.slice(0,8)} · 版本 ${version.slice(0,8)}。全幅平差仅使用该版本的同名点，之后仍会进行稠密立体匹配。`;
    networkInfo.title=run_id+" / "+version;
  }

  function feedback(message, error=false, history=false) {
    const area=el(history?"message":"hint");
    area.textContent=message; area.classList.toggle("error",error);
    if(error&&!history&&chosen.length){
      const suspects=chosen.filter(item=>String(message).includes(basename(item.path)));
      const match=suspects.length===1?suspects[0]:chosen.length===1?chosen[0]:null;
      if(match){
        const tid=current.id;
        area.append(" ",button("查看输入详情",async()=>{
          try{
            const record=await api("tasks/"+tid+"/products/"+match.id);
            if(current?.id===tid)showProduct(record);
          }catch(err){if(current?.id===tid)fail(err);}
        }));
      }else area.append(" ",button("核对本地输入",()=>window.workbenchView.show("input-panel")));
    }
  }
  const tileBox=node("div"),tileBar=node("div",undefined,"prod-line"),tileState=node("span",undefined,"prod-note");
  const tilePreview=node("div"),tileSuggest=button("沿用有效区分区设置",previewTiles);
  tileBox.id="prod-tile-settings";
  tilePreview.setAttribute("aria-live","polite");
  tileSuggest.id="prod-tile-suggest";
  tileBar.append(tileSuggest,tileState);
  tileBox.append(tileBar,tilePreview);
  el("grid-help").before(tileBox);
  let tileTicket=0;
  const tileKey=()=>JSON.stringify([current?.id,current?.revision,mode(),el("res").value,
    mode()==="stereo_dom"&&el("dem-res").value,
    ...(["dom","ortho"].includes(mode())?[el("ref-sun").value,el("ref-trace").value]:[])]);
  const tileEdge=()=>draft?.tileChoice?.edge||8192;
  function updateTiles(){
    ++tileTicket;
    tilePreview.replaceChildren();
    tileSuggest.disabled=false;
    tileBox.hidden=["calibrate","camera","mosaic"].includes(mode());
    if(draft?.tileChoice&&draft.tileChoice.key!==tileKey()){
      delete draft.tileChoice;
      el("tiling").checked=false;
      tilePreview.append(node("p","网格已变化，原分块建议已取消。请重新换算。","prod-warning"));
    }
    tileState.textContent=el("tiling").checked?"当前分块边长 "+fmt(tileEdge())+" 像元":"未启用分块";
  }
  async function previewTiles(){
    const ticket=++tileTicket,key=tileKey();
    const fresh=()=>ticket===tileTicket&&key===tileKey();
    tileSuggest.disabled=true;
    tilePreview.textContent="正在核对研究区和生产格距…";
    try{
      if(dirty||saving)throw Error("请先保存任务更改，再换算分块。");
      const opts={mode:mode(),resolution_m:Number(el("res").value),...localChecks(true)};
      if(mode()==="stereo_dom")opts.dem_resolution_m=Number(el("dem-res").value);
      const r=await api(url()+"/tiling","POST",opts);
      if(!fresh())return;
      if(r.revision!==current.revision)throw Error("任务已变更，请重新打开后换算。");
      tilePreview.replaceChildren(node("p",r.source));
      if(r.edits)tilePreview.append(node("p","生产仅支持统一边长。下方建议按初始分区换算，不含手动合并和细分。","prod-warning"));
      if(r.warning)tilePreview.append(node("p",r.warning,"prod-warning"));
      for(const g of r.grids){
        const support=g.support&&(g.support.rows!==g.rows||g.support.cols!==g.cols)?
          ` · 地形含邻域 ${g.support.rows} 行 × ${g.support.cols} 列`:"";
        tilePreview.append(node("p",`${g.kind==="dem"?"DEM":"影像"} · ${fmt(g.resolution_m)} 米/像元 · ${g.rows} 行 × ${g.cols} 列 · 每块最大边长 ${fmt(g.max_length_m)} 米${support}`));
      }
      tilePreview.append(node("p","仅换算为生产像元块，边界和块数可能不同。保留原格距、邻域和合并方式，按整个研究区处理。","prod-note"));
      const apply=button(`应用 ${fmt(r.tile_size)} 像元分块`,()=>{
        if(!fresh()||dirty||saving||starting)return;
        draft.tileChoice={key,edge:r.tile_size};
        el("tiling").checked=true;
        invalidate("分块已更新");
        feedback("已应用分块建议，格距保持不变。请检查方案。");
        el("plan").focus();
      });
      apply.classList.toggle("primary",true);
      const actions=node("div",undefined,"button-row");
      actions.append(apply,button("取消",updateTiles));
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
        el("tiling").checked=true;
        invalidate("已启用分块");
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
    actions.append(button("调整研究区",()=>window.workbenchView.show("study-panel")));
    help.append(actions);
    help.hidden=false;
    help.scrollIntoView({block:"nearest"});
    feedback(`输出网格超限，请查看「${field}」下方的调整建议。`,true);
  }
  function invalidate(reason="设置已更改") {
    clearGridHelp();
    updateTiles();
    needsReview=!!reason&&(needsReview||!!checked||el("plan").disabled&&!starting);
    ++planTicket; checked=null;
    el("queue").disabled=el("start").disabled=true;
    el("plan-body").replaceChildren();
    el("plan").disabled=starting;
    feedback(dirty?"先保存任务更改，再检查方案。":needsReview?reason+"，请重新检查方案。":"");
  }
  function releaseImages() {
    for (const link of images) URL.revokeObjectURL(link);
    images.clear();
  }
  function close() {
    ++generation; ++inputTicket; ++historyTicket; ++planTicket; ++tileTicket;
    clearTimeout(timer); releaseImages();
    window.cameraReview?.close();
    window.cameraChange?.close();
    window.heightCheckUI?.close();
    window.derivedTools?.close();
    window.resultView?.close();
  }
  function reset(task) {
    // 仅保留本窗口内的表单草稿。切换任务或保存版本后，必须重新向服务端检查方案。
    if (draft) {
      draft.batchSize=el("batch-size").value;
      draft.trials=window.trialsUI.values();
      for (const name of fields) draft[name]=el(name).value;
      for (const name of [...confirmations,"bundle","tiling"]) draft[name]=el(name).checked;
      draft.resEdited=!!el("res").dataset.edited;
      if (el("runs").value) draft.runId=el("runs").value;
    }
    close();
    entries=[]; chosen=[]; loaded=false; last=null; starting=false; reportedRun=null; availablePage=0;
    duplicateNames.clear();
    draft=drafts.get(task.id);
    const restored=!!draft;
    if (!draft) {
      draft={orders:{},windows:new Map(),"dem-res":"5",blend:"mean",filter:"",
        zone:"area","size-m":"600","map-m":"2",matching:"asp_bm","crop-mode":"auto",margin:"1024"};
      drafts.set(task.id,draft);
    }
    if (!draft.modeEdited) {
      draft.mode=({stereo_dem:"dem",reference_ortho:"ortho",dom:"dom"})[task.goal]||"calibrate";
      if (!draft.resEdited) draft.res=draft.mode==="dem"?"5":"2";
    }
    for (const name of fields) el(name).value=draft[name]??"";
    el("batch-size").value=draft.batchSize||"12";
    window.trialsUI.restore(draft.trials);
    for (const name of [...confirmations,"bundle","tiling"]) el(name).checked=!!draft[name];
    if (draft.resEdited) el("res").dataset.edited="1";
    else delete el("res").dataset.edited;
    historyOptions=""; pendingControls.clear();
    el("running").hidden=true;el("running").replaceChildren();
    window.productionProgress.reset();
    el("runs").replaceChildren(); el("detail").hidden=true; el("empty").hidden=false;
    el("results").replaceChildren(); feedback("",false,true);
    el("history-issues").hidden=true;el("history-issues").textContent="";
    invalidate(null);
    if (restored&&!dirty) feedback("已恢复本次设置，请重新检查方案。");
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
    localChecks();invalidate();
  };
  for(const key of ["res","ref-trace","ref-sun"])el(key).addEventListener("input",()=>localChecks());
  function applyMode() {
    localChecks();
    updateTiles();
    const selected=mode(), projecting=!["calibrate","camera"].includes(selected);
    el("help").textContent=multi()?"同一版平差相机按传感器分别重建，每对输出点云、DEM 和交会误差图。":help[selected]+(selected==="dem"&&!draft?.solution?" 处理多对时，请在「控制网 → 联合平差」的结果中选「使用此版本处理影像 → 多像对 DEM」。":"");
    for(const key of ["smart","pairs","terrain","aux"])el(key).hidden=selected==="mosaic";
    el("res-field").hidden=!projecting;
    el("tiling-field").hidden=!projecting;
    el("res-title").textContent=selected==="dem"?"DEM 米/像元":"影像米/像元";
    el("dem-field").hidden=selected!=="stereo_dom";
    el("blend-field").hidden=!["mosaic","dom","stereo_dom"].includes(selected);
    el("crop").hidden=!isPair(); showCropFields();
    el("ortho-field").hidden=selected!=="mosaic";
    const parts=[];
    if (projecting) parts.push(current.region?"按已保存的研究区裁切，使用月球米制投影。":"请先在「研究区」设置并保存范围。");
    window.trialsUI.update(isPair(),!!draft?.network||multi());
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
  function eligible(item, stage=mode()) {
    if (item.id===current.reference_dem?.product_id) return false;
    if (stage!=="mosaic") return /\.(img|cub)$/i.test(item.path);
    // 没有 WORKBENCH_PRODUCT 的外部正射影像仍须允许用户选择，运行前再核验栅格。
    return /\.tiff?$/i.test(item.path)&&(!item.workbench_product||["ortho","mosaic"].includes(item.workbench_product));
  }
  function setChosen(next) {
    // 匹配窗口跟随影像。输入级别和联网许可只对同一组文件有效，交换顺序无需重新勾选。
    const keys=next.map(fileKey);
    const dem=needsReference()&&entries.find(i=>i.id===current.reference_dem?.product_id);
    const reference=dem?fileKey(dem):null;
    if (draft.files) {
      const changed=keys.length!==draft.files.length||keys.some(key=>!draft.files.includes(key));
      if (changed) {
        for (const name of confirmations) el(name).checked=false;
        invalidate("输入影像或文件属性已变化");
      } else if (keys.some((key,i)=>key!==draft.files[i])) invalidate("输入影像顺序已调整");
      else if (reference!==draft.reference) invalidate("参考地形已变化");
    }
    draft.files=keys; draft.reference=reference; chosen=next;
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
    drawInputs();
  }
  $("results-commands").onclick=()=>{window.workbenchView.show("commands-panel");$("cmd-runs").click();};
  $("results-audit").onclick=()=>$("audit-open").click();
  function mosaicMode(){
    if(mode()!=="mosaic"){
      if((multi()||draft.solution||draft.network||chosen.length&&draft.modeEdited)&&
        !confirm("切换到已有正射镶嵌？本次输入将按 TIFF 类型重新选择，可能解除当前相机或控制网绑定。已保存成果保留。"))return;
      el("mode").value="mosaic";el("mode").dispatchEvent(new Event("change"));
    }
    window.workbenchView.show("production-panel");
  }
  function drawInputs() {
    showNetwork();
    const ordered=el("chosen"), available=el("available");
    for(const part of [el("sync"),el("clear"),ordered,available,el("filter").parentElement,el("order-note")])
      part.hidden=multi();
    window.pairBatchUI.edit(multi()?draft.solution:null,invalidate);
    ordered.replaceChildren(); available.replaceChildren();
    const origin=$("prod-source-info"),marked=entries.filter(i=>i.selected),fits=marked.filter(i=>eligible(i)).length;
    origin.replaceChildren();
    if(!multi()){
      origin.append("本地勾选 "+marked.length+" 景 · 当前类型适用 "+fits+" 景 · 本次调整不改变目录勾选");
      if(fits<marked.length){
        origin.append(node("div",mode()==="mosaic"?"镶嵌需要正射 GeoTIFF。":"当前目标需要 IMG 或 CUB。"));
        if(mode()!=="mosaic"&&marked.some(i=>eligible(i,"mosaic")))origin.append(button("切换至已有正射镶嵌",mosaicMode));
        origin.append(button("核对本地输入",()=>window.workbenchView.show("input-panel")));
      }
    }
    el("number").textContent=`· 已选 ${chosen.length} 景 · ${isPair()?"需左右各 1 景":"单次最多 "+limit()+" 景"}`;
    updateBatches();
    ["left","right"].forEach((side,i)=>{
      const record=isPair()&&chosen[i];
      el(side).disabled=!record;
      el(side).value=record?draft.windows.get(fileKey(record))||"":"";
      el(side).title=record?record.path:"请先选取对应的影像";
    });
    if(!multi())chosen.forEach((record,i)=>{
      const row=node("li"), text=node("span",`${isPair()?(i?"右片":"左片"):i+1}　${label(record)}`);
      text.title=record.path; row.append(text);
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
    el("all").disabled=!records.length||!loaded;
    el("conditions").disabled=!loaded||!entries.some(i=>eligible(i));
    el("all").title="跨页追加 "+records.length+" 景可用影像，单次最多 "+limit()+" 景";
    el("all").onclick=()=>{
      if(chosen.length+records.length>limit()){
        feedback("已有 "+chosen.length+" 景，匹配 "+records.length+" 景，当前目标最多 "+limit()+" 景。请点「按条件选择」缩小范围，或分批添加。",true);
        return;
      }
      changeChoice([...chosen,...records]);
    };
    el("conditions").onclick=()=>{
      const pool=entries,stage=mode(),previous=chosen;
      const same=(a,b)=>a===b||a.length===b.length&&a.every((file,i)=>fileKey(file)===fileKey(b[i]));
      window.imagePicker.inputs({title:"按条件选择处理输入",items:pool.filter(i=>eligible(i)),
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
    el("pages").hidden=pages<2&&!excluded;
    el("page-count").textContent=(pages>1?`第 ${availablePage+1} / ${pages} 页 · `:"")+`可选 ${records.length} 景`+
      (excluded?` · 已排除 ${excluded} 个参考地形或非正射产品`:"");
    el("prev").hidden=el("next").hidden=pages<2;
    el("prev").disabled=!availablePage;
    el("next").disabled=availablePage+1>=pages;
    for (const item of records.slice(begin,begin+pageSize)) {
      const add=button("",()=>changeChoice([...chosen,item]));
      add.disabled=chosen.length>=limit();
      add.title=item.path;
      add.append(node("span","+  "+label(item)),node("small",bytes(item.size)));
      available.append(add);
    }
    if (!records.length) available.append(node("p",!loaded?"正在载入本地输入…":!entries.length?"请先在「本地输入」添加影像。":
      filter?"没有匹配此搜索的可用影像。":chosen.length?"已无其他匹配的输入。":"没有符合当前类型的本地文件。","prod-note"));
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
    const initial=order?order.map(id=>entries.find(i=>i.id===id)).filter(i=>i&&eligible(i)):
      entries.filter(i=>eligible(i)&&i.selected);
    const overflow=initial.length>limit();
    setChosen(overflow?[]:initial);
    if (overflow) feedback(`${order?"上个模式已选":"目录中已勾选"} ${initial.length} 幅，请在这里选取${isPair()?"左右两片":"最多 "+limit()+" 幅影像，余下部分另开一次处理"}。`,true);
  }
  async function reloadInputs() {
    const ticket=++inputTicket;
    try {
      const values=await api(url()+"/inputs");
      if (ticket!==inputTicket) return;
      entries=values; loaded=true;
      window.renderReferenceDem?.();
      const names=new Set();
      duplicateNames.clear();
      for (const item of entries) {
        const name=basename(item.path);
        if (names.has(name)) duplicateNames.add(name);
        names.add(name);
      }
      pickSelected(); applyMode();
      return true;
    } catch (e) {
      if (ticket===inputTicket) feedback(e.message,true);
    }
  }
  async function useCatalogSelection(navigate, replaceBatch=false, fresh=false) {
    if (selectionPending||starting) return;
    if(multi()){
      if(!navigate||!confirm("载入目录勾选将退出多像对编组并解除相机绑定，继续吗？"))return;
      detachSolution();applyMode();
    }
    const stage=mode(), previous=draft.orders[group()]??null;
    if (navigate) {
      invalidate(null);
      feedback("正在载入本地勾选的影像…");
      window.workbenchView.show("production-panel");
    }
    if ((!fresh&&!await reloadInputs())||stage!==mode()||previous!==draft.orders[group()]) return;
    const marked=entries.filter(item=>item.selected), next=marked.filter(item=>eligible(item));
    const skipped=marked.length-next.length;
    if (!next.length||next.length>limit()) {
      const required=mode()==="mosaic"?"月球正射 GeoTIFF":"IMG 或 CUB 影像";
      const problem=!marked.length?"本地输入中尚未勾选影像。":!next.length?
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
    if (!same&&chosen.length) {
      const warning=draft.network?"更换影像会解除当前控制网绑定。":"";
      if (!confirm(`用本地勾选的 ${next.length} 景替换本次处理的 ${chosen.length} 景？${warning}原文件保留。`)) {
        feedback("已保留本次处理的输入和顺序。");
        return;
      }
    }
    if (!same) {
      draft.orders[group()]=null;
      setChosen(next);
      drawInputs();
    }
    feedback(`已载入本地勾选的 ${next.length} 景。`+
      (skipped?`另有 ${skipped} 项不适用于当前目标，未载入。`:"")+
      (isPair()&&next.length<2?"请补选右片。":isPair()?"请核对左右片顺序。":""));
  }
  $("catalog-process").addEventListener("click",()=>useCatalogSelection(true));
  el("mode").addEventListener("change",()=>{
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
    if (mode()==="dem"&&!el("res").dataset.edited) el("res").value="5";
    else if (!el("res").dataset.edited) el("res").value="2";
    window.targetsUI?.useGrid();
    const other=group()==="pair"?"images":"pair";
    if (group()!=="mosaic"&&!(group() in draft.orders)&&draft.orders[other])
      draft.orders[group()]=draft.orders[other].slice();
    if (loaded) pickSelected();
    applyMode();
  });
  el("filter").addEventListener("input",()=>turnPage(0));
  el("res").addEventListener("input",()=>{el("res").dataset.edited="1";});
  el("clear").addEventListener("click",()=>changeChoice([]));
  el("reload").addEventListener("click",()=>reloadInputs());
  el("sync").addEventListener("click",()=>useCatalogSelection(false));
  el("batch-load").addEventListener("click",()=>useCatalogSelection(false,true));
  el("batch-size").addEventListener("input",()=>{invalidate();updateBatches();});
  el("tiling").addEventListener("input",()=>{
    delete draft.tileChoice;
    invalidate();
  });
  function showCropFields() {
    el("windows").hidden=el("crop-mode").value!=="manual";
    el("auto").hidden=el("crop-mode").value!=="auto";
  }
  window.trialsUI.onChange(()=>{invalidate();applyMode();});
  el("crop-mode").addEventListener("change",()=>{showCropFields(); invalidate();});
  el("defaults").addEventListener("click",()=>{
    for(const name of Object.keys(tuning))el(name).value="";
    invalidate("已恢复默认定标参数");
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
    Object.assign(opts,localChecks(true));
    if (!el("res-field").hidden&&el("tiling").checked)opts.tile_size=tileEdge();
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
    const target=el("plan-body"), s=plan.snapshot;
    const stages=node("ol",undefined,"prod-steps");
    for (const step of s.steps) {
      const row=node("li",step.label.replace(/^\d+ · /,""));
      row.title=step.tools.map(t=>t==="python"?"GDAL":t).join(" → "); stages.append(row);
    }
    if(s.steps.length>18){
      const details=node("details");
      details.append(node("summary",`共 ${s.steps.length} 步 · 展开查看每批处理顺序`),stages);
      target.replaceChildren(details);
    }else target.replaceChildren(stages);
    window.targetsUI?.drawPlan(target,s);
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
      target.append(tools);
    }
    if (s.options.trial) target.append(node("p","仅试匹配 · "+s.options.trial.methods.map(window.trialsUI.name).join("、")));
    else if (s.options.matching) target.append(node("p","立体匹配 · "+s.options.matching.toUpperCase().replace("_"," ")));
    if(s.camera_solution){
      const correction=s.camera_solution.updated.some(c=>c.correction==="asp_translation")?"ASP 月固平移":"内嵌姿态已改正";
      target.append(node("p","联合平差相机版本 "+s.camera_solution.binding.id.slice(0,8)+" · "+correction+" · "+s.camera_solution.surface.name));
    }
    if(s.camera_review)window.cameraReview.describe(target,s.camera_review);
    if(s.options.pairs){
      const n=s.options.pairs.length,b=s.options.pairs.filter(p=>p.backup_for!=null).length;
      target.append(node("p",`${s.images.length} 景 · ${n-b} 主对 · ${b} 备用对。每对独立保存，覆盖率按研究区统计。`));
    }
    if (s.control_network) target.append(node("p",
      `全幅相对平差 · 控制网版本 ${s.control_network.version.slice(0,8)} · ${fmt(s.control_network.matches.length)} 对同名点`));
    for(const [key,value] of Object.entries(s.options.isis||{}))target.append(node("p",key+" = "+value));
    for (const [key,g] of Object.entries(s.grids)) {
      const name={Moon_North_Polar:"北极立体投影",Moon_South_Polar:"南极立体投影",
        Moon_Equidistant_Cylindrical:"等距圆柱投影"}[g.name];
      const kind=key==="dem"||s.options.mode==="dem"?"DEM":"影像";
      target.append(node("p",`${kind} · ${name} · ${g.width} × ${g.height} 像元 · ${g.resolution_m} 米/像元`));
      if(g.tiling)target.append(node("p",s.options.mode==="mosaic"?"按 512 × 512 像元镶嵌，统一输出":
        `分块 ${g.tiling.rows} 行 × ${g.tiling.cols} 列 · 最大边长 ${fmt(g.tiling.edge)} 像元，完成后合并`));
    }
    const review=node("details");
    review.append(node("summary",`输入与工具 · 任务版本 ${s.revision} · 预估空间 ${bytes(s.budget.estimated_bytes)} · 可用 ${bytes(plan.free_bytes)}`));
    for (const image of s.images) {
      const level={edr:"原始 EDR",cdr:"定标 CDR · I/F",calibrated:"已定标",ortho:"用户确认的正射影像"}[image.level];
      const parts=[level,image.attached_camera?"已附加相机表":"",image.instrument,image.start,image.path].filter(Boolean);
      review.append(node("p",parts.join(" · ")));
      for (const file of Object.values(image.fallback||{})) review.append(node("p","备用核文件 "+file.path));
      for (const file of Object.values(image.lro_archive||{})) review.append(node("p",file.name+" · "+bytes(file.size)));
    }
    if (s.reference) review.append(node("p","参考 DEM · "+s.reference.path));
    review.append(node("p",s.environment.prefix+" · "+Object.keys(s.environment.tools).join("、")));
    target.append(review);
    if (s.budget.lro_bytes) {
      review.open=true;
      target.append(node("p","LRO 归档核文件合计 "+bytes(s.budget.lro_bytes)+"，已校验的缓存无需重复下载。","prod-warning"));
    }
    for (const warning of [...(plan.extent_warnings||[]),...s.warnings]) target.append(node("p",warning,"prod-warning"));
    for (const error of plan.blockers) target.append(node("p",error,"error"));
    feedback(plan.runnable?`${s.steps.length} 步 · 预计需 ${bytes(s.budget.estimated_bytes)} · 关闭窗口后可继续`:"请先处理以下缺项。",!plan.runnable);
    el("queue").disabled=el("start").disabled=!plan.runnable;
  }

  el("plan").addEventListener("click",async()=>{
    invalidate(null);
    if (needsReference()&&!current.reference_dem) {
      feedback("当前处理需要参考 DEM。请选择本地 DEM 或检索 LOLA DEM，确认高程后绑定。",true);
      el("reference").scrollIntoView({block:"nearest"});
      el("local-dem").focus();
      return;
    }
    const ticket=++planTicket; el("plan").disabled=true;
    try {
      feedback("正在检查标签、工具和磁盘空间…");
      const opts=readOptions();
      const result=await api(url()+"/plan","POST",opts);
      if (ticket!==planTicket) return;
      if (result.snapshot.revision!==current.revision) throw Error("配置已由其他窗口更新，请重开任务。");
      drawPlan(result);
      if (result.runnable) checked={options:opts,hash:result.hash};
    } catch (e) {
      if (ticket===planTicket) {
        if (e.message.includes("请确认该 ShadowCam")) {
          el("cal-field").hidden=false;
          el("cal-field").scrollIntoView({block:"center"});
          el("cal").focus({preventScroll:true});
        }
        if (e.grid_issue) showGridHelp(e.grid_issue);
        else feedback(e.message,true);
      }
    } finally {
      if (ticket===planTicket) el("plan").disabled=false;
    }
  });

  el("queue").onclick=()=>{
    try{
      if(starting||!checked||JSON.stringify(readOptions())!==JSON.stringify(checked.options))throw Error("请先按当前设置检查方案。");
      window.computeUI.add("production",checked);
    }catch(e){feedback(e.message,true);}
  };
  el("start").addEventListener("click",async()=>{
    const ticket=generation;
    if (starting||!checked) return;
    try {
      if (JSON.stringify(readOptions())!==JSON.stringify(checked.options)) throw Error("设置已更改，请重新检查。");
      starting=true;
      const payload=checked;
      invalidate(null); feedback("正在创建独立的后台运行…");
      const started=await api(url(),"POST",payload);
      if (ticket!==generation) return;
      feedback("已启动。可在「运行与成果」查看进度。");
      window.workbenchView?.showResults?.();
      await refresh(started.id);
    } catch (e) {
      if (ticket===generation) { invalidate(); feedback(e.message,true); }
    } finally {
      if (ticket===generation) {starting=false; el("plan").disabled=false;}
    }
  });

  async function preview(run,step,img) {
    try {
      const response=await fetch(`/api/${url()}/${run.id}/${step.id}/preview.png`,
        {headers:{Authorization:"Bearer "+sessionStorage.getItem("workbench-token")}});
      if (!response.ok) throw Error("预览不可用");
      const blob=await response.blob();
      if (!img.isConnected || run.task_id!==current.id || el("runs").value!==run.id) return;
      const link=URL.createObjectURL(blob); images.add(link); img.src=link;
    } catch (_) {
      img.alt="预览不可用，请检查成果文件";
    }
  }
  const cameras=run=>run.completed.filter(step=>step.kind==="camera"&&!run.invalid_steps?.[step.id]);
  el("register-network").addEventListener("click",()=>openNetwork(false));
  el("ground-network").addEventListener("click",()=>openNetwork(true));
  async function openNetwork(guided){
    const run=last,ticket=generation,btn=el(guided?"ground-network":"register-network");
    const valid=()=>run&&ticket===generation&&run.id===el("runs").value&&run.task_id===current?.id;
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
    b.textContent="已登记";
    if (el("runs").value===run.id) {
      const tip=step.kind==="dem"?"请在「更多操作」选择「设为参考地形」，检查覆盖范围，确认高程约定后绑定并保存。":
        step.kind==="geometry"?"这是球面投影影像，未消除地形位移。":"新引用默认未勾选。";
      feedback("已登记到本地输入。"+tip,false,true);
      const path=run.directory+"/"+step.id+"/"+step.files.find(f=>f.role==="product").name;
      el("message").append(button("在本地输入查看",()=>{
        window.workbenchView?.show("input-panel");
        // 目录检索限 200 字符。长路径保留运行编号、步骤和文件名所在的末尾。
        catalogConditions={};$("catalog-search").value=path.slice(-200);
        $("catalog-search-form").requestSubmit();
      }));
    }
    try {
      await loadCatalog();
    } catch (error) {
      if (ticket===generation&&el("runs").value===run.id)
        el("message").append(node("span","目录刷新失败，请稍后重试。"+error.message,"error"));
    }
  }
  function resultCard(run,step) {
    if(step.kind==="trial"||step.kind==="trial_site")return window.trialsUI.card(run,step);
    const card=node("article",undefined,"prod-result");
    card.id="prod-result-"+step.id;card.tabIndex=-1;
    const r=step.result, stats=r.raster||r.cloud, file=step.files.find(f=>f.role==="product");
    const thumbnail=step.files.find(f=>f.role==="preview");
    const invalid=run.invalid_steps?.[step.id];
    if (thumbnail&&!invalid) {
      const img=node("img"); img.alt=step.label+" 拉伸预览";
      img.title="按 2%–98% 分位拉伸，黑色为无数据。点击放大。";
      const zoom=button("",()=>{
        $("prod-large-img").src=img.src; $("prod-large-img").alt=img.alt;
        el("large-label").textContent=img.alt; el("large").showModal();
      });
      zoom.className="prod-zoom"; zoom.append(img); card.append(zoom);
      preview(run,step,img);
    }
    const body=node("div");
    if((run.pair_results&&["dem","stereo"].includes(step.kind))||r.screening||r.fusion)body.append(node("div",step.label,"prod-note"));
    body.append(node("strong",file.name));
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
      body.append(node("p",statsText.join(" · ")));
      body.append(node("p",`${r.validation?"有检验值的格网":r.cloud?"有效点":r.display?"显示像元":"有效像元"} ${fmt(stats.valid_pixels)} / ${fmt(stats.area_pixels)} · ${fmt(stats.coverage_percent)}%`));
    }
    if(r.display)window.domFusionUI.report(body,r.display,run,step,invalid);
    if(r.fusion||r.screening)window.terrainFusionUI.report(body,r,run,step,invalid);
    if(r.terrain_support)window.derivedTools.support(body,r,run,step,invalid);
    if(r.validation)window.heightCheckUI.report(body,r.validation,run.snapshot.laser,card);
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
    for (const item of step.files.filter(f=>f.role!=="preview"))
      info.append(node("pre",`${run.directory}/${step.id}/${item.name}\n${item.sha256}`));
    body.append(info);
    if(!invalid)window.resultView?.action(run,step,body);
    if(!invalid&&r.fusion)window.derivedTools.ortho(body,run,step,active(run.status));
    if(r.candidate&&step.kind==="dem")body.append(node("p","这是含外扩的临时候选，仅供复核。请用下方重新融合后的 DEM 登记或检查精度。","hint"));
    if(!invalid&&!r.candidate&&step.kind==="dem")window.heightCheckUI.action(body,run,step,active(run.status));
    if (!invalid&&!r.candidate&&!["reference","stereo","bundle","terrain_pair","height_check","dom_fusion"].includes(step.kind)&&(!r.fusion||stats.valid_pixels)) {
      const b=button(r.camera_method==="asp_translation"?"仅登记未改正的底片":"登记到本地输入",()=>register(run,step,b));
      if(run.registered_steps?.includes(step.id)){b.disabled=true;b.textContent="已登记";}
      b.dataset.register=step.id; body.append(b);
    }
    card.append(body);
    return card;
  }
  function drawRun(run) {
    window.targetsUI?.drawReport(run.target_report);
    el("detail").hidden=false; el("empty").hidden=true;
    const busy=active(run.status);
    const skipped=new Set(run.standby||[]), damaged=Object.keys(run.invalid_steps||{});
    const applicable=run.count-skipped.size;
    const phase=runPhase(run), pending=pendingControls.get(run.id);
    const headline=`${phase} · ${run.completed.length}/${applicable} 步 · 版本 ${run.revision} · ${run.snapshot.options.mode==="height_check"?"绝对精度待核验":"精度未评估"}`;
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
    el("resume").hidden=busy||(run.status==="succeeded"&&!recheck&&!(run.pair_results&&damaged.length));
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
    const issue=busy&&run.recheck_pending?"正在复核文件内容，完成前暂不能使用原成果。":
      recheck?`${run.recheck_count} 景文件状态时间变化，路径、大小和内容修改时间一致。可复核 SHA-256 和已完成步骤，核对通过后复用原成果。`:
      invalid.length?`有 ${invalid.length} 个步骤的输入或成果已变化。下方保留运行时统计，请核对文件并重新运行。`:"";
    el("error").textContent=[run.error,issue].filter(Boolean).join(" ");
    if (invalid.length&&!run.pair_results&&!recheck) el("resume").disabled=true;
    window.pairBatchUI.results(run,busy,control);
    window.cameraChange.actions(run,busy);
    window.terrainFusionUI.actions(run,busy);
    window.domFusionUI.actions(run,busy);
    window.resultRefresh?.actions(run,busy);
    window.trialsUI.compare(run,busy,applyTrial);
    window.productionProgress.draw(run,busy,waitFor);
    if (!last||last.id!==run.id||active(last.status)!==busy||last.completed.length!==run.completed.length||
        JSON.stringify(run.invalid_steps)!==JSON.stringify(last.invalid_steps)) {
      releaseImages();
      el("results").replaceChildren(...run.completed.slice().reverse().map(step=>resultCard(run,step)));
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
    const stamp=JSON.stringify(items.map(s=>[s.id,s.title,s.created_at,s.status,s.request]));
    if(historyOptions!==stamp){
      select.replaceChildren(...items.map(row=>{
        const when=new Date(row.created_at).toLocaleString("zh-CN");
        const opt=new Option(row.title+" · "+runPhase(row)+" · "+when,row.id);
        opt.dataset.title=row.title;opt.dataset.status=row.status;
        return opt;
      }));
      historyOptions=stamp;
    }
    select.disabled=!items.length;
    if(select.value!==(id||""))select.value=id||"";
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
    const ticket=++historyTicket;
    const requested=preferred||el("runs").value||draft.runId;
    if(requested&&last&&last.id!==requested){
      // Do not leave the previous history entry's action buttons usable
      // while the next list and its detail are loading.
      last=null;releaseImages();
      el("detail").hidden=el("empty").hidden=true;
      el("register-network").disabled=el("ground-network").disabled=false;
    }
    try {
      const {items,issues=[]}=await api(url());
      if (ticket!==historyTicket) return;
      const id=items.find(s=>s.id===requested)?.id||(!requested&&items[0]?.id);
      el("history-issues").textContent=issues.join("。");
      el("history-issues").hidden=!issues.length;
      history(items,id);
      if(!id||last?.id!==id){
        last=null;releaseImages();el("detail").hidden=true;
        el("empty").hidden=!!(requested||items.length||issues.length);
      }
      if(requested&&!id)throw Error("指定的运行记录缺失或无法核对，请从上方重新选择。");
      const record=id?await api(url()+"/"+id):null;
      if (ticket!==historyTicket) return;
      if(record&&(record.id!==id||record.task_id!==current?.id))throw Error("运行与所选任务不符，请重新查看。");
      // 查看历史记录时，侧栏依然显示正在后台执行的运行。
      const running=items.find(row=>active(row.status));
      const tracked=running||items.find(row=>row.id===reportedRun?.id&&active(reportedRun.status))||items[0];
      const run=tracked?.id===record?.id?record:tracked;
      if (run&&(run.id!==reportedRun?.id||run.status!==reportedRun.status)) {
        reportedRun={id:run.id,status:run.status};
        document.dispatchEvent(new CustomEvent("workbench-run",{detail:{taskId:current.id,status:run.status}}));
      }
      if(record)drawRun(record);
      if (items.some(row=>active(row.status))) timer=setTimeout(()=>refresh(),1800);
      return record;
    } catch (e) {
      if (ticket!==historyTicket) return;
      feedback(e.message,true,true);
      el("detail").hidden=true;
      if(last&&active(last.status))timer=setTimeout(()=>refresh(requested),4000);
    }
  }

  async function control(action,trigger) {
    if (!last||el("runs").value!==last.id||pendingControls.has(last.id)) return;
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
  el("runs").addEventListener("change",()=>{feedback("",false,true); refresh();});
  el("refresh").addEventListener("click",()=>{feedback("",false,true); refresh();});
  el("open").addEventListener("click",event=>{
    if (event.isTrusted&&last?.task_id===current.id&&el("runs").value===last.id)
      window.webkit?.messageHandlers?.openResults?.postMessage(current.id+"/"+last.id);
  });
  el("export").addEventListener("click",()=>{
    if (!last||el("runs").value!==last.id) return;
    const link=URL.createObjectURL(new Blob([JSON.stringify(last,null,2)],{type:"application/json"}));
    const a=node("a"); a.href=link; a.download="production-report.json";
    document.body.append(a); a.click(); a.remove();
    setTimeout(()=>URL.revokeObjectURL(link),60000);
  });
  async function applyTrial(run,key,retry){
    if(run.task_id!==current?.id||dirty||run.revision!==current.revision||Object.keys(run.invalid_steps).length)
      throw Error("任务或输入已经变化，请先按当前版本重新检查。");
    const o=run.snapshot.options;
    if(mode()!==o.mode){
      el("mode").value=o.mode;el("mode").dispatchEvent(new Event("change"));
    }
    if(o.camera_solution)await useSolution(o.image_ids,o.mode,o.camera_solution);
    else await selectPair(o.image_ids,null);
    el("res").value=o.resolution_m;el("res").dataset.edited="1";
    if(o.dem_resolution_m)el("dem-res").value=o.dem_resolution_m;
    if(o.blend)el("blend").value=o.blend;
    el("matching").value=key;
    el("bundle").checked=o.bundle;
    el("tiling").checked=!!o.tile_size;
    draft.tileChoice=o.tile_size?{key:tileKey(),edge:o.tile_size}:null;
    el("zone").value=o.trial.zone;
    el("size-m").value=o.trial.width_m||600;
    el("map-m").value=o.map_spacing_m||2;
    el("crop-mode").value=o.windows?"manual":"auto";
    if(o.windows){
      for(const [i,side] of ["left","right"].entries()){
        el(side).value=o.windows[i].join(", ");
        draft.windows.set(fileKey(chosen[i]),el(side).value);
      }
    }else el("margin").value=o.auto_margin;
    for(const [name,option] of Object.entries(tuning))el(name).value=o.isis?.[option]??"";
    window.trialsUI.restore({trial:retry,methods:retry?[key]:o.trial.methods,custom:o.custom_match});
    el("cal").checked=false;el("spice").checked=false;
    invalidate(null);applyMode();
    feedback((retry?"已载入重试设置":"已载入正式生产参数，按完整研究区输出")+"。请核对定标、联网和范围后重新检查方案。");
    el("crop").scrollIntoView({block:"nearest"});
  }

  async function selectPair(ids,network) {
    const task=current.id;
    if (starting||!await reloadInputs()||task!==current?.id) throw new Error("处理输入暂时不可用，请稍后再试");
    const next=ids.map(id=>entries.find(item=>item.id===id));
    if(next.length!==2||next.some(item=>!item||item.id===current.reference_dem?.product_id||!/[.](cub|img)$/i.test(item.path)))
      throw new Error("所选影像已不在本地输入中，请重新筛选");
    if(network&&(new Set(ids).size!==2||next.some(item=>!/[.]cub$/i.test(item.path))))
      throw new Error("控制网相对平差需要两景已定标且已附加相机表的 CUB。");
    detachSolution();detachNetwork();
    if (!isPair()) {
      el("mode").value="dem";
      el("mode").dispatchEvent(new Event("change"));
    }
    changeChoice(next);
    if(network){
      el("trial").checked=false;
      draft.network={ref:network,files:next.map(fileKey),
        previous:{scope:el("crop-mode").value,bundle:el("bundle").checked}};
      draft.modeEdited=true;
      el("bundle").checked=true; el("crop-mode").value="full";
      el("cal").checked=false;
      invalidate("已绑定控制网");
    }
    applyMode();
    window.workbenchView.show("production-panel");
  }
  async function useNetwork(ids,ref) {
    if(!Array.isArray(ids)||ids.length!==2||![ref?.run_id,ref?.version].every(s=>typeof s==="string"&&/^[a-f0-9]{32}$/.test(s)))
      throw Error("请选择已经保存的控制网版本和像对。");
    return selectPair(ids,{run_id:ref.run_id,version:ref.version});
  }
  async function useSelection(ids,kind,previewResolution=null) {
    if(kind==="dem")return selectPair(ids,null);
    const task=current.id;
    if(starting||!await reloadInputs()||task!==current?.id)throw Error("暂时无法载入选片，请稍后再试");
    const next=ids.map(id=>entries.find(v=>v.id===id));
    if(!next.length||next.length>240||next.some(i=>!i||i.id===current.reference_dem?.product_id))
      throw Error("本地输入已变化或超过 240 景，请重新核对");
    detachSolution();detachNetwork();
    el("mode").value=kind;
    el("mode").dispatchEvent(new Event("change"));
    if(next.some(i=>!eligible(i)))throw Error("部分影像与当前处理模式不兼容，请检查文件类型");
    changeChoice(next);
    window.workbenchView.show("production-panel");
    if(previewResolution){
      el("res").value=previewResolution;
      el("res").dispatchEvent(new Event("input",{bubbles:true}));
      feedback("已载入 "+next.length+" 景，按预览网格建议 "+previewResolution+" m。运行后登记单景投影，返回在线检索复核有效区。");
    }else feedback("已按推荐顺序载入 "+next.length+" 景。请核对参数后检查方案。");
  }
  async function useSolution(ids,kind,ref,cameras=[],change=null,expectedVersion=null){
    const task=current.id;
    if(starting||!await reloadInputs()||task!==current?.id)throw Error("暂时无法载入相机版本，请稍后再试。");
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
      if(task!==current?.id||starting)throw Error("当前任务已切换，请重新载入。");
      auto=window.pairBatchUI.automatic(plan,cameras);
      if(expectedVersion&&(plan.version!==expectedVersion||!auto.added.length))
        throw Error("方案已更换或无法完整匹配，请重新核对组片。");
      auto.version=plan.version;
    }
    detachSolution();detachNetwork();
    el("mode").value=batch?"dem":kind;draft.modeEdited=true;
    el("mode").dispatchEvent(new Event("change"));
    draft.solution={ref,files:next.map(fileKey),previousBundle:el("bundle").checked};
    if(batch){
      Object.assign(draft.solution,{cameras,batch:auto?.added||[],previousScope:el("crop-mode").value});
      el("crop-mode").value="auto";
    }
    if(change){
      const o=change.options;
      draft.solution.change=change.reference;
      if(batch){
        draft.solution.batch=o.pairs.map(r=>({...r}));
        draft.solution.requireReview=!!change.impact.previous_review;
        if(change.review)draft.solution.preferences={revision:current.revision,options:change.review};
      }
    }
    changeChoice(next);
    el("bundle").checked=false;el("cal").checked=false;el("trial").checked=false;el("spice").checked=false;
    if(change){
      const o=change.options;
      if(o.resolution_m){el("res").value=o.resolution_m;el("res").dataset.edited="1";}
      if(o.dem_resolution_m)el("dem-res").value=o.dem_resolution_m;
      if(o.blend)el("blend").value=o.blend;
      if(["dom","ortho"].includes(o.mode)){
        el("ref-sun").value=o.sun_m??"";el("ref-trace").value=o.trace_m??"";localChecks();
      }
      if(o.matching){
        el("matching").value=o.matching;
        el("map-m").value=o.map_spacing_m||2;
        el("crop-mode").value=batch||o.auto_margin||change.manual_window?"auto":"full";
        el("margin").value=o.auto_margin||192;
        window.trialsUI.restore({trial:false,custom:o.custom_match});
      }
      el("tiling").checked=!!o.tile_size;
      draft.tileChoice=o.tile_size?{key:tileKey(),edge:o.tile_size}:null;
      el("batch-size").value=o.batch_size||12;
    }
    invalidate(null);applyMode();
    window.workbenchView.show("production-panel");
    feedback(batch?"可按改正相机智能选片，也可手动选择主像对和备用对，再检查方案。":"已载入 "+next.length+" 景改正相机，请核对输入级别和处理目标。");
    if(auto?.added.length)feedback("已载入组片方案 v"+auto.version+" · 主对 "+(auto.added.length-auto.backup)+" · 备用 "+auto.backup+"。请核对启用门槛与分辨率，检查方案后运行。");
    else if(auto?.reason)feedback(auto.reason,true);
    if(change)feedback(draft.solution.requireReview?"已载入原像对。请用新相机重新复核，再检查方案。":"已更换本次输入的相机版本。请核对输入与参数，再检查方案。");
  }
  async function prepareWorkflow(stage,ids,live) {
    if(!["ortho","dom","dem","stereo_dom","camera","mosaic"].includes(stage)||!live())return;
    if(starting||selectionPending||!await reloadInputs()||!live())return;
    const incoming=entries.filter(i=>i.selected&&i.id!==current.reference_dem?.product_id);
    const expected=new Set(ids);
    if(incoming.length!==expected.size||incoming.some(i=>!expected.has(i.id)))
      throw Error("本地勾选在查看期间发生变化，请刷新处理规划。");
    if(!incoming.length||incoming.some(i=>!eligible(i,stage)))
      throw Error("请到本地输入核对已勾选的文件类型。当前路线需要 "+(stage==="mosaic"?"正射 TIFF。":"IMG 或 CUB。"));
    const pair=["dem","stereo_dom"].includes(stage);
    if(pair&&incoming.length!==2)throw Error("这条路线需要两景。多像对需先在控制网中选定同一版相机解。");
    if(stage!==mode()){
      if((multi()||draft.solution||draft.network||chosen.length&&draft.modeEdited)&&
         !confirm("切换处理目标会更新当前处理草稿，并可能解除原有相机或控制网绑定。已保存版本和成果保留。继续吗？"))return;
      el("mode").value=stage;el("mode").dispatchEvent(new Event("change"));
    }
    if(live())await useCatalogSelection(true,false,true);
  }
  window.productionUI={mosaicMode,reset,close,invalidate,prepareWorkflow,useSolution,useSelection,usePair:ids=>selectPair(ids,null),useNetwork,load:()=>Promise.all([reloadInputs(),refresh()]),
    showRun:async id=>{window.workbenchView.showResults();feedback("",false,true);return refresh(id);},
    inputPath:id=>entries.find(item=>item.id===id)?.path,
    auxiliaryInputs:()=>({ids:chosen.map(i=>i.id),mode:mode()}),
    catalogChanged:()=>{if(loaded)return reloadInputs();}};
})();
