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
    cancelled:"已取消", failed:"运行失败", succeeded:"运行完成"};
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
  const fields=["mode","res","dem-res","blend","matching","crop-mode","margin","filter",...Object.keys(tuning)];
  const confirmations=["cal","ortho","spice"];
  const group=()=>mode()==="mosaic"?"mosaic":isPair()?"pair":"images";
  const limit=()=>isPair()?2:12;
  const fileKey=i=>JSON.stringify([i.id,i.path,i.size,i.mtime_ns]);
  const label=i=>duplicateNames.has(basename(i.path))?
    basename(i.path)+" · "+(i.path.slice(0,i.path.lastIndexOf("/"))||"/"):basename(i.path);
  const images=new Set();
  const networkBox=node("div"),networkInfo=node("p",undefined,"prod-note");
  networkBox.id="prod-network"; networkBox.hidden=true;
  networkBox.append(networkInfo,button("解除控制网绑定",()=>{
    detachNetwork();
    applyMode();
    feedback("已解除控制网绑定，已恢复之前的平差和匹配范围设置。");
  }));
  el("crop").append(networkBox);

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
    el("bundle").disabled=el("crop-mode").disabled=!!binding;
    el("tune").hidden=mode()==="mosaic"||!!binding;
    if (!binding) return;
    const {run_id,version}=binding.ref;
    networkInfo.textContent=`已绑定控制网 ${run_id.slice(0,8)} · 版本 ${version.slice(0,8)}。全幅平差仅使用该版本的同名点，之后仍会进行稠密立体匹配。`;
    networkInfo.title=run_id+" / "+version;
  }

  function feedback(message, error=false, history=false) {
    const area=el(history?"message":"hint");
    area.textContent=message; area.classList.toggle("error",error);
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
    needsReview=!!reason&&(needsReview||!!checked||el("plan").disabled&&!starting);
    ++planTicket; checked=null;
    el("start").disabled=true;
    el("plan-body").replaceChildren();
    el("plan").disabled=starting;
    feedback(dirty?"先保存任务更改，再检查方案。":needsReview?reason+"，请重新检查方案。":"");
  }
  function releaseImages() {
    for (const link of images) URL.revokeObjectURL(link);
    images.clear();
  }
  function close() {
    ++generation; ++inputTicket; ++historyTicket; ++planTicket;
    clearTimeout(timer); releaseImages();
  }
  function reset(task) {
    // 仅保留本窗口内的表单草稿。切换任务或保存版本后，必须重新向服务端检查方案。
    if (draft) {
      for (const name of fields) draft[name]=el(name).value;
      for (const name of [...confirmations,"bundle"]) draft[name]=el(name).checked;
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
        matching:"asp_bm","crop-mode":"auto",margin:"1024"};
      drafts.set(task.id,draft);
    }
    if (!draft.modeEdited) {
      draft.mode=({stereo_dem:"dem",reference_ortho:"ortho",dom:"dom"})[task.goal]||"calibrate";
      if (!draft.resEdited) draft.res=draft.mode==="dem"?"5":"2";
    }
    for (const name of fields) el(name).value=draft[name]??"";
    for (const name of [...confirmations,"bundle"]) el(name).checked=!!draft[name];
    if (draft.resEdited) el("res").dataset.edited="1";
    else delete el("res").dataset.edited;
    el("runs").replaceChildren(); el("detail").hidden=true; el("empty").hidden=false;
    el("results").replaceChildren(); feedback("",false,true);
    invalidate(null);
    if (restored&&!dirty) feedback("已恢复本次设置，请重新检查方案。");
    applyMode();
  }
  function applyMode() {
    const selected=mode(), projecting=!["calibrate","camera"].includes(selected);
    el("help").textContent=help[selected];
    el("res-field").hidden=!projecting;
    el("res-title").textContent=selected==="dem"?"DEM 米/像元":"影像米/像元";
    el("dem-field").hidden=selected!=="stereo_dom";
    el("blend-field").hidden=!["mosaic","dom","stereo_dom"].includes(selected);
    el("crop").hidden=!isPair(); showCropFields();
    el("ortho-field").hidden=selected!=="mosaic";
    const parts=[];
    if (projecting) parts.push(current.region?"按已保存的研究区裁切，使用月球米制投影。":"请先在「研究区」设置并保存范围。");
    el("reference").hidden=selected!=="ortho"&&selected!=="dom";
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
  function eligible(item) {
    if (item.id===current.reference_dem?.product_id) return false;
    if (mode()!=="mosaic") return /\.(img|cub)$/i.test(item.path);
    // 没有 WORKBENCH_PRODUCT 的外部正射影像仍须允许用户选择，运行前再核验栅格。
    return /\.tiff?$/i.test(item.path)&&(!item.workbench_product||["ortho","mosaic"].includes(item.workbench_product));
  }
  function setChosen(next) {
    // 匹配窗口跟随影像。输入级别和联网许可只对同一组文件有效，交换顺序无需重新勾选。
    const keys=next.map(fileKey);
    const dem=["ortho","dom"].includes(mode())&&entries.find(i=>i.id===current.reference_dem?.product_id);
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
  function drawInputs() {
    showNetwork();
    const ordered=el("chosen"), available=el("available");
    ordered.replaceChildren(); available.replaceChildren();
    el("number").textContent=`· 已选 ${chosen.length} 景 · ${isPair()?"需左右各 1 景":"单次最多 "+limit()+" 景"}`;
    ["left","right"].forEach((side,i)=>{
      const record=isPair()&&chosen[i];
      el(side).disabled=!record;
      el(side).value=record?draft.windows.get(fileKey(record))||"":"";
      el(side).title=record?record.path:"请先选取对应的影像";
    });
    chosen.forEach((record,i)=>{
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
    el("cal-field").hidden=mode()==="calibrate"||mode()==="mosaic"||!chosen.some(i=>
      /\.cub$/i.test(i.path)&&!/^M\d{9,10}[LR][EC][_.-]/i.test(basename(i.path)));
    el("spice-field").hidden=!!draft.network||mode()==="calibrate"||mode()==="mosaic"||!chosen.some(i=>
      /\.img$/i.test(i.path)||!/^M\d{9}S[EC][_.-]/i.test(basename(i.path)));
    const filter=el("filter").value.trim().toLowerCase(), ids=new Set(chosen.map(r=>r.id));
    const records=entries.filter(i=>eligible(i)&&!ids.has(i.id)&&i.path.toLowerCase().includes(filter));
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
    if (overflow) feedback(`${order?"上个模式已选":"目录中已勾选"} ${initial.length} 幅，请在这里选取${isPair()?"左右两片":"最多 12 幅影像"}。`);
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
  async function useCatalogSelection(navigate) {
    if (selectionPending||starting) return;
    const stage=mode(), previous=draft.orders[group()]??null;
    if (navigate) {
      invalidate(null);
      feedback("正在载入本地勾选的影像…");
      window.workbenchView.show("production-panel");
    }
    if (!await reloadInputs()||stage!==mode()||previous!==draft.orders[group()]) return;
    const marked=entries.filter(item=>item.selected), next=marked.filter(eligible);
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
    draft.modeEdited=true;
    availablePage=0;
    invalidate("目标成果已更改");
    for (const name of confirmations) el(name).checked=false;
    if (mode()==="dem"&&!el("res").dataset.edited) el("res").value="5";
    else if (!el("res").dataset.edited) el("res").value="2";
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
  function showCropFields() {
    el("windows").hidden=el("crop-mode").value!=="manual";
    el("auto").hidden=el("crop-mode").value!=="auto";
  }
  el("crop-mode").addEventListener("change",()=>{showCropFields(); invalidate();});
  el("defaults").addEventListener("click",()=>{
    for(const name of Object.keys(tuning))el(name).value="";
    invalidate("已恢复默认定标参数");
  });
  for (const name of ["res","dem-res","blend","cal","ortho","spice","matching","bundle","margin",...Object.keys(tuning)])
    el(name).addEventListener("input",()=>invalidate());
  ["left","right"].forEach((side,i)=>el(side).addEventListener("input",()=>{
    if (chosen[i]) draft.windows.set(fileKey(chosen[i]),el(side).value);
    invalidate("匹配窗口已更改");
  }));

  function readOptions() {
    if (dirty || saving || selectionPending) throw Error("请先保存任务配置和目录更改。");
    if (!loaded) throw Error("尚未载入本地输入，请稍候或刷新。");
    const opts={mode:mode(),image_ids:chosen.map(i=>i.id)};
    if(mode()!=="mosaic"&&!draft.network)for(const [name,key] of Object.entries(tuning)){
      const input=el(name);
      if(input.validity&&!input.validity.valid)throw Error("请检查 ISIS 定标参数 "+key);
      if(input.value)(opts.isis??={})[key]=["delta","rows"].includes(name)?Number(input.value):input.value;
    }
    if (!chosen.length) throw Error("请先添加本次输入。");
    if (isPair() && chosen.length!==2) throw Error("请按左右片顺序选取两次不同观测的影像。");
    if (!el("res-field").hidden) opts.resolution_m=Number(el("res").value);
    if (!el("dem-field").hidden) opts.dem_resolution_m=Number(el("dem-res").value);
    if (!el("blend-field").hidden) opts.blend=el("blend").value;
    if (mode()==="mosaic") opts.confirm_ortho=el("ortho").checked;
    else if (mode()!=="calibrate") opts.confirm_calibrated=el("cal").checked;
    if (!el("spice-field").hidden) opts.nac_spice=el("spice").checked;
    if (isPair()) {
      opts.matching=el("matching").value;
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
    target.replaceChildren(stages);
    const names=new Set(s.steps.flatMap(step=>step.tools.filter(t=>t!=="python")));
    if(s.steps.some(step=>step.kind==="mosaic"))names.add("gdal_mosaic");
    if(names.size){
      const tools=node("div",undefined,"button-row prod-command-links");
      tools.append(node("span","查看命令","muted"));
      for(const name of names)tools.append(button(name,()=>window.commandsUI.show(name)));
      target.append(tools);
    }
    if (s.options.matching) target.append(node("p","立体匹配 · "+s.options.matching.toUpperCase().replace("_"," ")));
    if (s.control_network) target.append(node("p",
      `全幅相对平差 · 控制网版本 ${s.control_network.version.slice(0,8)} · ${fmt(s.control_network.matches.length)} 对同名点`));
    for(const [key,value] of Object.entries(s.options.isis||{}))target.append(node("p",key+" = "+value));
    for (const [key,g] of Object.entries(s.grids)) {
      const name={Moon_North_Polar:"北极立体投影",Moon_South_Polar:"南极立体投影",
        Moon_Equidistant_Cylindrical:"等距圆柱投影"}[g.name];
      const kind=key==="dem"||s.options.mode==="dem"?"DEM":"影像";
      target.append(node("p",`${kind} · ${name} · ${g.width} × ${g.height} 像元 · ${g.resolution_m} 米/像元`));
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
    for (const warning of s.warnings) target.append(node("p",warning,"prod-warning"));
    for (const error of plan.blockers) target.append(node("p",error,"error"));
    feedback(plan.runnable?`${s.steps.length} 步 · 预计需 ${bytes(s.budget.estimated_bytes)} · 关闭窗口后可继续`:"请先处理以下缺项。",!plan.runnable);
    el("start").disabled=!plan.runnable;
  }

  el("plan").addEventListener("click",async()=>{
    invalidate(null);
    if (["ortho","dom"].includes(mode())&&!current.reference_dem) {
      feedback("正射处理需要参考 DEM。请选择本地 DEM 或检索 LOLA DEM，确认高程后绑定。",true);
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
        if (e.message.includes("请确认该 ShadowCam")) el("cal-field").hidden=false;
        if (e.grid_issue) showGridHelp(e.grid_issue);
        else feedback(e.message,true);
      }
    } finally {
      if (ticket===planTicket) el("plan").disabled=false;
    }
  });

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
  el("register-network").addEventListener("click",async()=>{
    const run=last,ticket=generation,btn=el("register-network");
    const valid=()=>run&&ticket===generation&&run.id===el("runs").value&&run.task_id===current?.id;
    if(!valid()||active(run.status)||btn.disabled)return;
    const steps=cameras(run),ids=[];
    if(steps.length<2||steps.length!==run.snapshot.images.length)return;
    btn.disabled=true;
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
      if(valid()&&$("workspace").dataset.view==="results-panel")window.controlUI.useInputs(ids);
    } catch(error) {
      if(valid())feedback(`已登记 ${ids.length} / ${steps.length} 景。${error.message}`,true,true);
    } finally {
      btn.disabled=false;
      btn.textContent=label;
    }
  });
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
        $("catalog-search").value=path.slice(-200);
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
    const card=node("article",undefined,"prod-result");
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
    body.append(node("strong",file.name));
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
      const units={radiance:"辐亮度",iof:"I/F",m:"米",declared_ortho:"已声明的正射像元"};
      const statsText=[`${stats.width} × ${stats.height}`,bytes(file.size),units[r.unit],
        stats.resolution_m?`${stats.resolution_m} 米/像元`:null].filter(Boolean);
      body.append(node("p",statsText.join(" · ")));
      body.append(node("p",`${r.cloud?"有效点":"有效像元"} ${fmt(stats.valid_pixels)} / ${fmt(stats.area_pixels)} · ${fmt(stats.coverage_percent)}%`));
    }
    if (r.sampling) body.append(node("p",`相机采样 ${r.sampling.measured} / ${r.sampling.requested} · ${{attached:"已有相机表",spiceinit:"本地核索引",explicit_kplo:"显式指定 KPLO 核",explicit_lro:"NASA LRO 归档核"}[r.camera_method]}`));
    if (r.cloud) body.append(node("p",`${r.algorithm.toUpperCase().replace("_"," ")} · 平均交会误差 ${fmt(r.cloud.mean_intersection_error_m)} 米`));
    if (r.cloud?.inside_points!=null) {
      body.append(node("p",`研究区内 ${fmt(r.cloud.inside_points)} 点 · 直接落点的 DEM 像元 ${fmt(r.cloud.occupied_cells)} / ${fmt(r.cloud.region_cells)}`,r.cloud.inside_points?"":"prod-invalid"));
    }
    if (["dem","ortho","geometry","mosaic"].includes(step.kind)&&stats.valid_pixels<stats.area_pixels)
      body.append(node("p",`研究区有 ${fmt(stats.area_pixels-stats.valid_pixels)} 个像元缺测，已保留为 NoData。`,"prod-gap"));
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
    if (!invalid&&!["reference","stereo","bundle"].includes(step.kind)) {
      const b=button("登记到本地输入",()=>register(run,step,b));
      b.dataset.register=step.id; body.append(b);
    }
    card.append(body);
    return card;
  }
  function drawRun(run) {
    el("detail").hidden=false; el("empty").hidden=true;
    const busy=active(run.status);
    el("state").textContent=`${states[run.status]} · ${run.completed.length}/${run.count} 步 · 版本 ${run.revision} · 精度未评估`;
    const cp=run.checkpoint, kind=run.snapshot.steps.find(step=>step.id===run.active_step)?.kind;
    const waitFor=kind==="stereo"?"当前立体子阶段":kind==="mosaic"?"当前分块":
      run.activity?.startsWith("下载 LRO 核文件")?"当前下载块":"本步";
    el("register-network").hidden=busy||run.snapshot.images.length<2||cameras(run).length!==run.snapshot.images.length;
    el("progress").max=run.count;
    el("progress").value=run.completed.length+(cp?Math.min(.99,cp.completed/cp.total):0);
    el("pause").textContent=waitFor+"完成后暂停";
    el("pause").hidden=el("cancel").hidden=!busy;
    el("pause").disabled=!!run.request;
    el("cancel").disabled=run.request==="cancel";
    el("resume").hidden=busy||run.status==="succeeded";
    el("resume").disabled=run.revision!==run.current_revision;
    el("resume").textContent=run.status==="paused"?"继续运行":"核验并重试";
    el("open").hidden=!window.webkit?.messageHandlers?.openResults;
    const activity=run.request==="cancel"?"正在取消…":run.request==="pause"?waitFor+"完成后暂停。"+run.activity:run.activity;
    const saved=cp?` · 已保存 ${cp.label} ${cp.completed}/${cp.total}（${bytes(cp.bytes)}）`+(cp.reused?` · 已复用 ${cp.reused}`:""):"";
    const elapsed=busy&&run.command_started_at?Math.max(0,Math.floor((Date.now()-Date.parse(run.command_started_at))/1000)):0;
    const duration=elapsed>=5?` · 已运行 ${Math.floor(elapsed/60)} 分 ${elapsed%60} 秒`:"";
    el("activity").textContent=activity+duration+saved+(run.revision!==run.current_revision?" · 当前为历史配置，请按新版本重新检查方案。":"");
    const invalid=Object.keys(run.invalid_steps||{});
    const issue=invalid.length?`有 ${invalid.length} 个步骤的输入或成果已变化。下方保留运行时统计，请核对文件并重新运行。`:"";
    el("error").textContent=[run.error,issue].filter(Boolean).join(" ");
    if (invalid.length) el("resume").disabled=true;
    el("timeline").replaceChildren();
    for (const [i,step] of run.snapshot.steps.entries()) {
      const finished=i<run.completed.length;
      const error=run.invalid_steps?.[step.id];
      const value=node("span",(error?"! ":finished?"✓ ":`${i+1} · `)+step.label.split(" · ").at(step.index===null?0:1));
      value.dataset.state=error?"invalid":finished?"finished":step.id===run.active_step?"current":"pending";
      value.title=error||step.label; el("timeline").append(value);
    }
    if (!last||last.id!==run.id||last.completed.length!==run.completed.length||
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

  async function refresh(preferred) {
    clearTimeout(timer);
    const ticket=++historyTicket;
    const requested=preferred||el("runs").value||draft.runId;
    try {
      const {items}=await api(url());
      if (ticket!==historyTicket) return;
      const id=items.find(s=>s.id===requested)?.id||items[0]?.id;
      const record=id?await api(url()+"/"+id):null;
      if (ticket!==historyTicket) return;
      // 查看历史记录时，侧栏依然显示正在后台执行的运行。
      const running=items.find(row=>active(row.status));
      const tracked=running||items.find(row=>row.id===reportedRun?.id&&active(reportedRun.status))||items[0];
      const run=tracked?.id===record?.id?record:tracked;
      if (run&&(run.id!==reportedRun?.id||run.status!==reportedRun.status)) {
        reportedRun={id:run.id,status:run.status};
        document.dispatchEvent(new CustomEvent("workbench-run",{detail:{taskId:current.id,status:run.status}}));
      }
      el("runs").replaceChildren();
      for (const row of items) {
        const when=new Date(row.created_at).toLocaleString("zh-CN");
        const opt=node("option",`${row.title} · ${states[row.status]} · ${when}`);
        opt.value=row.id; el("runs").append(opt);
      }
      el("runs").disabled=!id;
      if (record) {
        el("runs").value=id; drawRun(record);
      } else {
        el("empty").hidden=false; el("detail").hidden=true;
      }
      if (items.some(row=>active(row.status))) timer=setTimeout(()=>refresh(),1800);
    } catch (e) {
      if (ticket!==historyTicket) return;
      feedback(e.message,true,true);
      if (last&&active(last.status)) timer=setTimeout(()=>refresh(),4000);
    }
  }

  async function control(action) {
    if (!last||el("runs").value!==last.id) return;
    if (action==="resume"&&dirty) return feedback("当前有未保存的更改，请先保存任务。",true,true);
    if (action==="cancel"&&!confirm("取消这次后台运行？当前步骤会终止，已完成的成果保留。")) return;
    const id=last.id, ticket=generation;
    el(action).disabled=true;
    try {
      await api(`${url()}/${id}/${action}`,"POST",{});
      if (ticket===generation) feedback("",false,true);
    } catch (e) {
      if (ticket===generation) feedback(e.message,true,true);
    } finally {
      if (ticket===generation) await refresh();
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
  async function selectPair(ids,network) {
    const task=current.id;
    if (starting||!await reloadInputs()||task!==current?.id) throw new Error("处理输入暂时不可用，请稍后再试");
    const next=ids.map(id=>entries.find(item=>item.id===id));
    if(next.length!==2||next.some(item=>!item||item.id===current.reference_dem?.product_id||!/[.](cub|img)$/i.test(item.path)))
      throw new Error("所选影像已不在本地输入中，请重新筛选");
    if(network&&(new Set(ids).size!==2||next.some(item=>!/[.]cub$/i.test(item.path))))
      throw new Error("控制网相对平差需要两景已定标且已附加相机表的 CUB。");
    detachNetwork();
    if (!isPair()) {
      el("mode").value="dem";
      el("mode").dispatchEvent(new Event("change"));
    }
    changeChoice(next);
    if(network){
      draft.network={ref:network,files:next.map(fileKey),
        previous:{scope:el("crop-mode").value,bundle:el("bundle").checked}};
      draft.modeEdited=true;
      el("bundle").checked=true; el("crop-mode").value="full";
      el("cal").checked=false;
      invalidate("已绑定控制网");
      applyMode();
    }
    window.workbenchView.show("production-panel");
  }
  async function useNetwork(ids,ref) {
    if(!Array.isArray(ids)||ids.length!==2||![ref?.run_id,ref?.version].every(s=>typeof s==="string"&&/^[a-f0-9]{32}$/.test(s)))
      throw Error("请选择已经保存的控制网版本和像对。");
    return selectPair(ids,{run_id:ref.run_id,version:ref.version});
  }
  window.productionUI={reset,close,invalidate,usePair:ids=>selectPair(ids,null),useNetwork,load:()=>Promise.all([reloadInputs(),refresh()]),
    inputPath:id=>entries.find(item=>item.id===id)?.path,
    auxiliaryInputs:()=>({ids:chosen.map(i=>i.id),mode:mode()}),
    catalogChanged:()=>{if(loaded)return reloadInputs();}};
})();
