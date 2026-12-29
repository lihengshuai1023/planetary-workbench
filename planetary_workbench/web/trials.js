"use strict";
(() => {
  const el=k=>$("prod-"+k);
  const keys=Array.from(el("matching").options,o=>o.value);
  const name=key=>Array.from(el("matching").options).find(o=>o.value===key)?.textContent.replace(/^ASP /,"")||key;
  const fmt=v=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumSignificantDigits:5}):"—";
  const size=v=>v>=1024**3?fmt(v/1024**3)+" GiB":fmt(v/1024**2)+" MiB";
  const percent=v=>v==null?"—":fmt(v)+"%";
  const checked=()=>keys.filter(k=>el("try-"+k).checked);
  const siteLabels={center:"区内中心",flat:"相对平缓",steep:"相对陡峭",dark:"低信号",weak:"低纹理"};
  const siteKeys=Object.keys(siteLabels);
  const many=()=>el("zone").value==="many";
  const zones=()=>many()?siteKeys.filter(k=>el("try-zone-"+k).checked):[el("zone").value];
  const trial=()=>el("trial").checked&&!el("trial").disabled;
  let batchRows=null;
  const methods=()=>trial()?checked():[el("matching").value,...(batchRows||[]).map(r=>r.method).filter(Boolean)];
  const projected=()=>methods().some(k=>k.startsWith("map_"));
  const reference=()=>projected()||trial()&&zones().some(k=>["flat","steep"].includes(k));
  for(const k of siteKeys){
    const lbl=node("label",undefined,"check"),input=node("input");
    input.type="checkbox";input.id="prod-try-zone-"+k;
    lbl.append(input,document.createTextNode(siteLabels[k]));el("trial-zones").append(lbl);
  }
  const defaults=["asp_bm","asp_mgm"];
  const advanced=node("details"),other=node("summary");
  advanced.append(other);
  for(const key of keys){
    const lbl=node("label",undefined,"check"), input=node("input");
    input.type="checkbox"; input.id="prod-try-"+key;lbl.append(input,document.createTextNode(name(key)));
    (defaults.includes(key)?el("variants"):advanced).append(lbl);
  }
  el("variants").append(advanced);
  const customUsed=()=>methods().includes("custom");
  const selected=node("input"),pick=node("label","试验像对序号（逗号分隔）");
  const allPairs=node("button","试全部主备对");
  allPairs.id="prod-trial-all";allPairs.type="button";allPairs.hidden=true;
  selected.id="prod-trial-pairs";
  pick.append(selected);pick.hidden=true;
  el("variants").before(pick,allPairs);
  let liveBatch=null,batchKeys=[];
  const batchSelections=new WeakMap(),needsPicks=new WeakSet();
  function pairKey(pair,rows){
    const parent=pair.backup_for==null?null:rows[pair.backup_for];
    return JSON.stringify([pair.left,pair.right,parent&&[parent.left,parent.right]]);
  }
  function picks(count){
    if(!selected.value.trim())return [];
    const indices=selected.value.trim().split(/[，,\s]+/).map(v=>Number(v)-1);
    if(indices.some(i=>!Number.isInteger(i)||i<0||i>=count)||new Set(indices).size!==indices.length)return null;
    return indices.sort((a,b)=>a-b);
  }
  function updatePicks(solution){
    const keys=(batchRows||[]).map(row=>pairKey(row,batchRows));
    if(solution!==liveBatch){
      // Keep even an invalid entry with its own draft. A blank means all pairs.
      if(liveBatch)batchSelections.set(liveBatch,selected.value);
      selected.value=batchSelections.get(solution)??solution?.trialPicks?.map(i=>i+1).join(",")??solution?.savedPicks??"";
      if(solution?.picksStale)needsPicks.add(solution);
      liveBatch=solution;
    }else if(solution&&selected.value.trim()&&
        (keys.length!==batchKeys.length||keys.some((k,i)=>k!==batchKeys[i]))){
      // Never let an old row number select a new pair, or silently drop a
      // removed member and submit a different subset.
      const next=picks(batchKeys.length)?.map(i=>keys.indexOf(batchKeys[i]));
      if(next?.every(i=>i>=0))selected.value=next.map(i=>i+1).join(",");
      else{selected.value="";needsPicks.add(solution);}
    }
    batchKeys=keys;
    pick.hidden=!batchRows;
    allPairs.hidden=!needsPicks.has(solution);
    selected.placeholder=allPairs.hidden?"留空试全部主备对，例如填 1,3":"像对已变，请重新填写序号";
    if(!batchRows)return "";
    const subset=picks(keys.length);
    return !allPairs.hidden?"请重新选择像对":!subset?"请核对序号":subset.length?
      "已选 "+subset.length+" / "+keys.length+" 对":"全部 "+keys.length+" 对";
  }
  const select=el("custom-id"),params=el("custom-fields"),hint=el("custom-hint");
  let registry=[],savedMatcher=null,loadTicket=0,listed=false,notifyChange=()=>{};
  const activeMatcher=()=>registry.find(r=>r.name===select.value);
  function capture(){
    const d=activeMatcher();
    if(!d)return savedMatcher;
    const p=Object.fromEntries([...params.querySelectorAll("[data-key]")].map(i=>[i.dataset.key,i.value]));
    return {name:d.name,spec_id:d.spec_id,params:p,lr_px:Number(el("custom-lr").value)};
  }
  function fieldsFor(saved){
    const d=activeMatcher();
    params.replaceChildren();
    if(!d){
      hint.textContent=saved?"程序定义已更改或移除，请重新选择并复核参数。":
        registry.length?"请选择已登记的可信程序。":"请进入「命令库 → 自定义 → 添加程序」，选择「用于立体密集匹配」或载入 SGBM 示例。保存后在此刷新。";
      return;
    }
    hint.textContent=d.reason||d.program;
    matcherFields(params,d,saved);
  }
  function matcherFields(parent,d,saved){
    for(const f of d.fields){
      const label=node("label",f.name+(f.required?" *":""));
      const choices=f.type==="boolean"?["true","false"]:f.options;
      const input=node(choices?.length?"select":"input");
      if(choices?.length){
        input.append(new Option("使用默认",""));
        for(const v of choices)input.append(new Option(v,v));
      }else if(["integer","double"].includes(f.type)){
        input.type="number";input.step=f.type==="integer"?"1":"any";
        if(f.minimum!=null)input.min=f.minimum;
        if(f.maximum!=null)input.max=f.maximum;
      }else input.maxLength=2048;
      input.value=saved?.params?.[f.name]??f.preset??"";
      input.dataset.key=f.name;
      label.append(input);if(f.brief)label.append(node("small",f.brief));
      parent.append(label);
    }
  }
  async function loadRegistry(saved){
    const ticket=++loadTicket,task=current?.id;
    listed=true;savedMatcher=saved;registry=[];params.replaceChildren();
    select.replaceChildren(new Option("正在读取命令库…",""));select.disabled=true;
    try{
      const list=await api("tasks/"+task+"/commands/dense-matchers");
      if(ticket!==loadTicket||current?.id!==task)return;
      registry=list;
      select.replaceChildren(new Option("选择已登记的程序",""),...list.map(d=>new Option(d.title,d.name)));
      const valid=saved&&list.find(m=>m.name===saved.name&&m.spec_id===saved.spec_id);
      if(valid)select.value=saved.name;
      select.disabled=false;
      fieldsFor(saved);
    }catch(e){if(ticket===loadTicket&&current?.id===task)hint.textContent=e.message;}
  }
  el("custom-refresh").onclick=()=>{const data=capture();notifyChange();loadRegistry(data);};
  select.onchange=()=>{savedMatcher=null;fieldsFor(null);notifyChange();};
  params.oninput=params.onchange=el("custom-lr").oninput=()=>notifyChange();
  function values(){return {trial:el("trial").checked,methods:checked(),custom:capture(),...(many()?{zones:zones()}:{})};}
  function restore(saved){
    loadTicket++;listed=false;registry=[];savedMatcher=saved?.custom||null;
    el("custom-lr").value=savedMatcher?.lr_px??1;
    el("trial").checked=!!saved?.trial;
    for(const k of keys)el("try-"+k).checked=(saved?.methods||defaults).includes(k);
    advanced.open=checked().some(k=>!defaults.includes(k));
    for(const k of siteKeys)el("try-zone-"+k).checked=(saved?.zones||["center","weak"]).includes(k);
  }
  function update(pair,bound,solution=null){
    batchRows=solution?.batch||null;
    const scope=updatePicks(solution);
    el("zone").querySelector('option[value="area"]').disabled=!!batchRows;
    if(batchRows&&el("zone").value==="area")el("zone").value="center";
    const zone=el("zone").value;
    el("trial").disabled=!pair||!!bound;
    el("trial-line").hidden=el("trial").disabled;
    el("pilot").querySelector("p").textContent=(scope?scope+" · 每对 ":"")+zones().length+
      " 个位置 × "+checked().length+" 种方法"+(batchRows?" · 正式逐对设置保留":"");
    const selectedExtra=checked().filter(k=>!defaults.includes(k));
    other.textContent=selectedExtra.length?"另选 · "+selectedExtra.map(name).join("、"):"更多方法 · 局部极线、预投影、自定义";
    el("pilot").hidden=!trial();
    el("method-field").hidden=trial();
    const descriptions={asp_bm:"BM 在仿射极线校正后做块匹配，可用来初查效果。",
      asp_mgm:"MGM 在仿射极线校正后沿多个方向匹配，需留足内存。",
      local_mgm:"按局部极线校正分块匹配，适合尝试改善大范围配准差异。",
      map_bm:"先用参考 DEM 投影，再做块匹配。",map_mgm:"先用参考 DEM 投影，再用 MGM 匹配。"};
    el("method-note").textContent=trial()?"":batchRows?"未单独指定方法的像对使用此设置。":descriptions[el("matching").value]||"";
    el("size-field").hidden=zone==="area";
    el("trial-zones").hidden=!many();
    el("map-field").hidden=!projected();
    el("custom-box").hidden=!pair||!customUsed();
    if(!el("custom-box").hidden&&!listed)loadRegistry(savedMatcher);
    el("start").textContent=pair&&trial()?"开始试匹配":"开始运行";
    const help={area:"按当前范围统计。大区可改选区内中心。",
      many:"至少选两种位置。坡度选窗需参考 DEM，重复范围只计一次。",
      center:"靠近区内中心取样，按 DEM 格距取整，只统计出图范围内的部分。",
      flat:"按已绑定地形粗筛平均坡度较小的窗口。",
      steep:"按已绑定地形粗筛平均坡度较大的窗口。",
      dark:"按两景球面粗投影的相对灰度，寻找共同低信号区。低信号未必是阴影。",
      weak:"按球面粗投影估算梯度，寻找至少一景纹理较弱的共区。"};
    el("scout-help").textContent=help[zone];
    const mismatch=trial()&&rangeIssue();
    el("trial-scope").hidden=!mismatch;
    el("trial-reason").textContent=mismatch||"";
    el("margin-help").textContent=el("crop-mode").value!=="auto"?"":trial()?
      "按试验位置定位，外扩仅留匹配余量。左右窗口每边最多 4096 像元。":
      "按出图范围定位，地形起伏大时可适当增加外扩量。";
  }
  function rangeIssue(){
    const scope=el("crop-mode").value;
    if(scope==="full")return "试匹配不使用两景全幅。";
    if(scope==="manual"&&el("zone").value!=="area")
      return "此位置需自动定位。要沿用手动窗口，请选「整个出图范围」。";
    return "";
  }
  function problem(){
    if(!trial())return;
    if(needsPicks.has(liveBatch))return ["trial-pairs","试验像对已变，请重新填写序号或点「试全部主备对」。"];
    if(!checked().length)return ["try-asp_bm","请至少勾选一种试匹配方法。"];
    if(many()&&zones().length<2)return ["try-zone-center","请选择至少两种区内位置，或切回单个试验位置。"];
    const w=Number(el("size-m").value);
    if(el("zone").value!=="area"&&!(w>=32&&w<=10000))return ["size-m","试验宽度应为 32–10000 米。"];
    if(rangeIssue())return ["trial-auto",rangeIssue()];
  }
  function describe(settings){
    const places=(settings.zones||[settings.zone]).map(k=>siteLabels[k]||"当前范围").join("、");
    return "仅试匹配 · "+places+(settings.width_m?" · 目标宽 "+settings.width_m+" 米":"")+
      " · "+settings.methods.map(name).join("、");
  }
  function options(opts){
    if(trial()){
      const issue=problem();
      if(issue)throw Error(issue[1]);
      const zone=el("zone").value;
      opts.trial={methods:checked(),zone};
      if(many()){
        opts.trial.zones=zones();
        opts.trial.zone=opts.trial.zones[0];
      }
      if(zone!=="area")opts.trial.width_m=Number(el("size-m").value);
      if(opts.pairs){
        delete opts.pair_methods;
        const indices=picks(opts.pairs.length);
        if(!indices)throw Error("请填写本次分组内不同的像对序号，范围 1–"+opts.pairs.length+"。");
        if(indices.length)opts.trial_pairs=indices;
      }
    }
    if(projected())opts.map_spacing_m=Number(el("map-m").value);
    if(customUsed()){
      const d=activeMatcher();
      if(!d||d.reason)throw Error(d?.reason||"请在密集匹配中选择命令库程序，或改选 ASP 方法。");
      opts.custom_match=capture();
    }
  }
  function onChange(callback){
    notifyChange=callback;
    selected.oninput=()=>{
      if(liveBatch){delete liveBatch.trialPicks;delete liveBatch.picksStale;needsPicks.delete(liveBatch);}
      callback();
    };
    allPairs.onclick=()=>{selected.value="";selected.oninput();selected.focus();};
    for(const item of ["trial","matching","zone","size-m","map-m",...keys.map(k=>"try-"+k),...siteKeys.map(k=>"try-zone-"+k)]){
      el(item).addEventListener("change",callback);
      if(["size-m","map-m"].includes(item))el(item).addEventListener("input",callback);
    }
  }
  function appendStats(root,c,detail){
    if(detail?.crosscheck){
      const a=detail.crosscheck;
      root.append(node("p",detail.custom_title+" · 提名 "+fmt(a.proposed)+" · 可往返 "+fmt(a.compared)+
        " · ≤ "+fmt(a.limit_px)+" 像元通过 "+fmt(a.accepted)));
    }
    const lr=c.disparity?.left_right_px;
    const tri=c.intersection_m;
    root.append(node("p","区内直接落点覆盖 "+percent(c.direct_percent)+" · "+fmt(c.points_per_m2)+" 点/投影平方米"));
    root.append(node("p","窗口有效视差保留率 "+percent(c.disparity?.retained_percent)+" · 左右差值均值 "+
      (lr?fmt(lr.mean)+" 像素（"+fmt(lr.count)+" 个可比，"+fmt(lr.above_one_px)+" 个超过 1 像素）":"未知")));
    if(tri)root.append(node("p","区内射线交会误差 · 中位约 "+fmt(tri.median)+" 米 · P95 约 "+fmt(tri.p95)+" 米"));
  }
  function card(run,step){
    const item=node("details",undefined,"trial-detail");
    const t=step.result.trial,site=step.result.site;
    // Keep the displayed method consistent with the form while retaining the frozen technical label.
    const affine=t&&["asp_bm","asp_mgm"].includes(t.method)&&/(?:BM|MGM) · 仿射极线$/.test(step.label);
    const label=affine?step.label.replace(/(?:BM|MGM) · 仿射极线$/,name(t.method)):step.label;
    item.append(node("summary",label+" · "+(site?"查看范围与依据":t.success?"查看匹配记录":t.cloud?"未取得区内落点":"试匹配失败")));
    if(run.invalid_steps[step.id])item.append(node("p",run.invalid_steps[step.id],"error"));
    if(site){
      item.append(node("p","月球投影范围（米，西、南、东、北） "+site.extent.join("，")));
      site.windows.forEach((w,i)=>item.append(node("p",(i?"右片":"左片")+" · 零基列、行、宽、高 "+w.join(", "))));
      if(site.score!=null)item.append(node("p","定位采样间距 "+fmt(site.scout_m)+" 米 · 有效样本 "+
        fmt(site.samples)+" · 窗内均值 "+fmt(site.score)+(site.unit==="degree"?"°":"（归一化值）")+"。仅用来选择相对位置。"));
    }else{
      if(affine)item.append(node("p","处理记录 · "+step.label,"prod-note"));
      if(t.failure)item.append(node("p",t.failure,"error"));
      if(t.cloud)appendStats(item,t.cloud,t);
      item.append(node("p","本方法用时 "+fmt(t.seconds)+" 秒 · 结束时工作目录 "+size(t.measured_bytes)));
    }
    item.append(node("pre",step.files.map(f=>run.directory+"/"+step.id+"/"+f.name+"\n"+f.sha256).join("\n")));
    return item;
  }
  const pending=new WeakSet();
  // Manual choices are local to the task and this finished attempt. A new
  // trial may replace the result panel, but cannot adopt those choices.
  const pairChoices=new WeakMap();
  function cameraNote(o){
    if(o.camera_solution)return "沿用改正相机"+(o.camera_solution.id?" "+o.camera_solution.id.slice(0,8):"");
    if(o.bundle)return "试窗单独做双景相对平差，正式处理时重新平差";
    return o.bundle===false?"未做双景相对平差":"";
  }
  // Explain the server's choice without computing a different ranking in the UI.
  function recommendation(comparison,title){
    const [a,b]=comparison.ranking||[];
    if(!a||!b||a.method!==comparison.method)return "";
    const metrics=["direct",...comparison.metrics];
    if(!metrics.every(k=>Number.isFinite(a[k])&&Number.isFinite(b[k])))return "";
    const labels={direct:"直接落点覆盖",p95:"交会 P95",lr:"左右差均值"};
    const diff=metrics.filter(k=>a[k]!==b[k]);
    const subject="与「"+title(b.method)+"」相比，";
    if(!diff.length){
      if(Number.isFinite(a.seconds)&&Number.isFinite(b.seconds)&&a.seconds<b.seconds)
        return subject+"可比指标相同，推荐方法用时更短。";
      return "前两种方法的可比指标相同，可按实际需要选择。";
    }
    const advantage=k=>k==="direct"?a[k]>b[k]:a[k]<b[k];
    const better=diff.filter(advantage);
    if(!better.length)return "";
    const same=metrics.filter(k=>!diff.includes(k));
    const metric=k=>labels[k]+(k==="p95"?" ":"");
    const why=better.map(k=>metric(k)+(k==="direct"?"更高":"更小")).join("、");
    const other=diff.filter(k=>!advantage(k));
    if(other.length){
      const trade=other.map(k=>metric(k)+(k==="direct"?"更低":"更大")).join("、");
      const tied=Number.isFinite(a.rank)&&Number.isFinite(b.rank)&&a.rank===b.rank&&
        Number.isFinite(a.quality)&&a.quality===b.quality;
      const reason=tied&&Number.isFinite(a.seconds)&&Number.isFinite(b.seconds)&&a.seconds<b.seconds?
        "名次分和覆盖相同，按用时较短推荐。":"请结合下表选择。";
      return subject+why+"，"+trade+"。"+reason;
    }
    return subject+(same.length?same.map(k=>labels[k]).join("和")+(same.at(-1)==="p95"?" 相同，":"相同，"):"")+why+
      "。";
  }
  function canTryBundle(o){
    return ["dem","stereo_dom"].includes(o.mode)&&o.bundle===false&&o.image_ids?.length===2&&
      !o.camera_solution&&!o.control_network&&!o.pairs&&!o.trial_pairs&&o.trial&&!o.trial.zones;
  }
  // 单独列出受影响的步骤，保留卡片里的完整诊断。
  function failureLabel(run,id){
    const cause=run.invalid_steps[id];
    if(!cause||!run.snapshot.steps)return cause;
    const steps=run.snapshot.steps, step=steps.find(s=>s.id===id);
    const inputs=step?.dependencies?.filter(key=>run.invalid_steps[key]);
    if(!inputs?.length)return cause;
    const numbers=inputs.map(key=>steps.findIndex(s=>s.id===key)+1);
    if(numbers.includes(0))return cause;
    const list=numbers.slice(0,3).join("、")+(numbers.length>3?" 等":"");
    return "受第 "+list+" 步影响，暂不可用";
  }

  function compare(run,busy,apply){
    const box=el("compare"),comparison=run.trial_comparison;
    const expanded=new Set([...box.querySelectorAll("details")].filter(d=>d.open).map(d=>d.dataset.windowKey));
    box.hidden=!comparison;
    box.replaceChildren();
    if(!comparison)return;
    const task=current,invalid=!!Object.keys(run.invalid_steps).length;
    const blocked=busy||invalid||run.current_revision!==run.revision;
    const same=()=>task===current&&current?.id===run.task_id&&el("runs").value===run.id;
    box.inert=pending.has(task);
    async function submit(button,choice,action){
      if(button.disabled||!box.contains(button)||!same()||pending.has(task))return;
      const controls=[...box.querySelectorAll("button,select")].filter(c=>!c.disabled);
      pending.add(task);box.inert=true;
      for(const c of controls)c.disabled=true;
      try{await apply(run,Array.isArray(choice)?choice.slice():choice,action);}
      catch(e){if(same())el("error").textContent=e.message;}
      finally{
        pending.delete(task);
        box.inert=pending.has(current);
        for(const c of controls)c.disabled=false;
      }
    }
    const title=k=>k==="custom"&&run.snapshot.matcher?run.snapshot.matcher.title:name(k);
    const records=new Map(run.completed.map(r=>[r.id,r]));
    const multiNote="试窗只比较匹配表现，正式成图后仍需检验高程。";
    function multiRules(){
      const rules=node("details",undefined,"trial-window");
      rules.dataset.windowKey=[run.task_id,run.id,"multi-metrics"].join("/");
      rules.open=expanded.has(rules.dataset.windowKey);
      rules.append(node("summary","查看推荐依据与重叠处理"),
        node("p","地面和原片重叠均按各自较小的窗口面积计算。去重只看地面范围，重叠超过一半时不同时计入。优先保留最多的可用范围，数量相同时依次优先中心、低纹理、低信号、平缓、陡坡。","prod-note"),
        node("p","至少两窗能比较方法，才推荐在所有计入窗口都有立体落点的方法。各窗先比较名次，直接落点覆盖计两份，射线交会 P95 和左右差各一份。缺少共同记录的指标不计，自定义与 ASP 的左右差不混排。","prod-note"),
        node("p","各窗名次归一后等权平均，分数越小越好。并列先看覆盖名次，再看试匹配总用时。直接落点覆盖 100% 也可能在生成 DEM 时被筛掉部分格子。","prod-note"));
      return rules;
    }
    function windows(root,g,index,actions){
      const headline=g.reason?"暂不推荐，"+g.reason:"综合推荐 · "+title(g.method);
      root.append(node("p",headline+"。计入 "+g.usable+" / "+g.windows.length+" 窗，其中 "+g.comparable+" 窗可比较方法。"));
      if(g.method&&g.tie_break==="seconds")
        root.append(node("p","得分和覆盖名次并列，按试匹配总用时较短推荐，不能据此判断高程更准。","prod-note"));
      if(g.method&&g.tie_break==="coverage")
        root.append(node("p","得分并列，按直接落点覆盖名次推荐。","prod-note"));
      if(actions)root.append(actions);
      const counted=g.windows.filter(w=>w.status==="ready"||w.status==="partial");
      const valid=v=>Number.isFinite(v)&&v>=0&&v<=1;
      const crops=g.usable===2&&counted.length===2&&Array.isArray(g.crop_overlap)&&
        g.crop_overlap.length===2&&valid(g.crop_overlap[0])&&valid(g.crop_overlap[1])?g.crop_overlap:null;
      if(g.usable>=2&&g.usable===counted.length){
        const share=v=>v===0?"0%":v<.001?"不足 0.1%":percent(Math.round(v*1000)/10);
        const ground=!valid(g.max_overlap)?"未知":(g.max_overlap>=.001?"约 ":"")+share(g.max_overlap);
        const parts=["地面最大重叠"+ground];
        if(g.usable===2)parts.push("原片重叠（含外扩）"+(crops?"左 "+share(crops[0])+"、右 "+share(crops[1]):"未知"));
        if(g.ranking.some(r=>Number.isFinite(r.seconds)))parts.push("用时仅代表本次试窗");
        root.append(node("div",parts.join(" · "),"prod-note"));
      }
      const statuses={pending:"未完成",invalid:"已失效",failed:"无可用结果",partial:"部分方法可用",ready:"有落点",duplicate:"范围重复"};
      for(const w of g.windows){
        const row=node("details",undefined,"trial-window"),s=siteLabels[w.zone]||w.zone;
        row.dataset.windowKey=[run.task_id,run.id,index,w.zone].join("/");
        row.open=expanded.has(row.dataset.windowKey);
        const repeated=w.status==="duplicate",matches=w.method&&w.eligible>1;
        const winner=repeated?" · 综合时不重复计分":w.eligible>1&&!matches?" · 本窗并列":
          matches?(w.time_decided?" · 同分，用时较短 ":" · 本窗首位 ")+title(w.method):"";
        const status=repeated?(w.duplicate_partial?"范围重叠，部分方法失败":"范围重叠"):statuses[w.status];
        row.append(node("summary",s+" · "+status+winner));
        if(w.reason)row.append(node("div",w.reason,["failed","invalid"].includes(w.status)?"error":"prod-note"));
        if(crops&&counted.includes(w)){
          const [left,right]=crops.map(v=>percent(v*100));
          row.append(node("div","两窗原片裁片重叠 · 左片 "+left+"，右片 "+right+
            "。按各自较小裁片计，含外扩。两窗可能处理相同像素，推荐只按地面范围去重。","prod-note"));
        }
        if(w.extent)row.append(node("div","月球投影范围（米，西、南、东、北） "+w.extent.join("，"),"prod-note"));
        if(w.metrics){
          const metrics=w.metrics.map(k=>k==="p95"?"交会 P95":"左右差");
          row.append(node("div","可比指标 · "+["直接落点覆盖",...metrics].join("、"),"prod-note"));
        }
        for(const key of w.records){
          const t=records.get(key)?.result?.trial;
          if(!t)continue;
          const c=t.cloud,error=failureLabel(run,key)||t.failure||(!Number.isFinite(c?.direct_percent)&&"缺少直接落点覆盖依据");
          row.append(node("div",title(t.method)+" · "+(error||
            "直接落点 "+percent(c.direct_percent)+" · 视差保留 "+percent(c.disparity?.retained_percent)+
            " · 交会 P95 "+fmt(c.intersection_m?.p95)+" m · 左右差 "+fmt(c.disparity?.left_right_px?.mean)+" px · "+fmt(t.seconds)+" s"),
            error?"error":"prod-note"));
        }
        root.append(row);
      }
    }
    const summary=r=>title(r.method)+" · "+r.successes+" 窗有落点 · 最低覆盖 "+percent(r.min_direct)+
      (r.score!=null?" · 平均名次分 "+fmt(r.score):r.complete?"":" · 未覆盖全部可用窗口")+
      (Number.isFinite(r.seconds)?" · 共 "+fmt(r.seconds)+" s":"");
    if(comparison.groups){
      const o=run.snapshot.options,multi=!!o.trial.zones;
      const groups=multi?comparison.groups:comparison.groups.map(g=>{
        // 旧摘要只给排序首位，可能仅完成了其中一种方法。
        const eligible=g.eligible??g.ranking.length;
        const done=g.records.filter(k=>records.get(k)?.kind==="trial").length;
        const pending=g.pending??(Math.max(done,eligible)<o.trial.methods.length);
        return {...g,eligible,pending,method:!pending&&!g.tied&&eligible>1&&!invalid?g.method:null};
      });
      if(!pairChoices.has(task))pairChoices.set(task,new Map());
      const history=pairChoices.get(task);
      const stamp=()=>JSON.stringify([run.task_id,run.revision,run.hash,run.attempt,run.status,run.updated_at,
        o.camera_solution,o.pairs,groups.map(g=>[g.pair,g.records,g.method,g.ranking,g.pending])]);
      if(blocked||history.has(run.id)&&history.get(run.id).stamp!==stamp())history.delete(run.id);
      const edits=history.get(run.id)?.edits||new Map();
      const choices=Array(o.pairs.length).fill(null);
      const selectedGroups=groups.filter(g=>g.method);
      const applyAll=node("button","带入逐对参数 · 检查正式方案");
      const reminder=node("p","重试不会采用下拉改选。本次结果保留改选，点「带入逐对参数」才会用于正式方案。","prod-note");
      const sync=()=>{
        applyAll.disabled=blocked||!choices.some(k=>k!==null);
        applyAll.className=applyAll.disabled?"":"primary";
        reminder.hidden=!edits.size;
      };
      applyAll.type="button";
      applyAll.onclick=()=>submit(applyAll,choices,"formal");
      const heading=`逐对试匹配 · ${selectedGroups.length} / ${groups.length} 对`+(multi?"有综合推荐":"有本窗推荐");
      box.append(node("h3",[heading,cameraNote(o)].filter(Boolean).join(" · ")),
        node("p",(multi?multiNote:"同一小窗内按直接落点覆盖、交会误差及可比左右差排序。窗口间不比较，结果不代表全区精度。")+
          "未试或未指定的像对保留同一相机版本、相同左右片和主备关系下的正式方法。没有原方法时沿用统一设置。","prod-note"),applyAll,reminder);
      if(!blocked&&groups.some(g=>!g.method&&(multi||!g.pending&&!g.eligible)))
        box.append(node("p","没有推荐的像对可单独载入设置，换窗或换方法重试。","prod-note"));
      if(multi)box.append(multiRules());
      for(const g of groups){
        const p=g.pair,idx=p.number-1,line=node("div",undefined,"trial-group"),pick=node("select");
        const items=g.records.map(k=>records.get(k)).filter(Boolean);
        const site=items.find(r=>r.kind==="trial_site")?.result.site;
        line.append(node("strong",`第 ${p.number} 对 · `+p.indices.map(i=>run.snapshot.images[i].product_id).join(" ＋ ")));
        if(multi)windows(line,g,idx);
        else{
          if(site)line.append(node("div","试验范围 m · "+site.extent.join("，"),"muted"));
          const note=g.pending?"试匹配未完成，保留原方法。":g.tied?"首位并列，可手动选择。":
            g.eligible===1?"仅一种方法可用，可手动选择。":"";
          if(note&&!invalid)line.append(node("div",note,"prod-note"));
        }
        pick.setAttribute("aria-label",`第 ${p.number} 对采用参数`);
        pick.add(new Option("保留原正式方法","keep"));
        pick.add(new Option("沿用统一设置",""));
        for(const t of g.ranking){
          if(multi)line.append(node("div",summary(t),"prod-note"));
          pick.add(new Option((g.method===t.method?"推荐 · ":"")+title(t.method)+
            (multi&&!t.complete?"（部分试窗）":""),t.method));
        }
        pick.disabled=blocked||!g.ranking.length||!!g.pending||!!g.windows?.some(w=>w.status==="pending");
        const edit=edits.get(idx);
        const keep=!pick.disabled&&(edit===null||edit===""||g.ranking.some(t=>t.method===edit));
        choices[idx]=keep?edit:g.method||null;
        pick.value=choices[idx]??"keep";
        pick.onchange=()=>{
          if(pick.disabled||!box.contains(pick)||!same()||pending.has(task))return;
          choices[idx]=pick.value==="keep"?null:pick.value;
          if(choices[idx]===(g.method||null))edits.delete(idx);else edits.set(idx,choices[idx]);
          if(edits.size)history.set(run.id,{stamp:stamp(),edits});else history.delete(run.id);
          sync();
        };
        line.append(pick);
        if(!multi)for(const row of items.filter(r=>r.kind==="trial")){
          const t=row.result.trial,c=t.cloud;
          line.append(node("div",title(t.method)+" · "+(failureLabel(run,row.id)||t.failure||
            `直接落点 ${percent(c?.direct_percent)} · 交会 P95 ${fmt(c?.intersection_m?.p95)} m · 左右差 ${fmt(c?.disparity?.left_right_px?.mean)} px · ${fmt(t.seconds)} s`),"prod-note"));
        }
        for(const msg of g.errors)line.append(node("div",msg,"error"));
        const retry=node("button","只重试第 "+p.number+" 对");
        retry.type="button";retry.disabled=blocked;
        retry.onclick=()=>submit(retry,[idx],"retry");
        line.append(retry);box.append(line);
      }
      sync();
      return;
    }
    if(comparison.windows){
      const g=comparison;
      box.append(node("h3","多窗试匹配 · "+(busy?"运行中":"逐窗对比")),
        node("p",[cameraNote(run.snapshot.options),multiNote].filter(Boolean).join("。"),"prod-note"));
      const actions=node("div",undefined,"button-row trial-actions");
      const locked=blocked||g.windows.some(w=>w.status==="pending");
      for(const r of g.ranking){
        const use=node("button",(r.method===g.method?"采用推荐 · ":"手动采用 · ")+title(r.method)+(r.complete?"":"（部分试窗）"));
        use.type="button";use.disabled=locked;
        if(!locked&&r.complete&&r.method===g.method)use.className="primary";
        use.title="带入正式方案，重新检查后才能开始计算";
        use.onclick=()=>submit(use,r.method,"formal");
        actions.append(use);
      }
      const retry=node("button","载入多窗试验设置");
      retry.type="button";retry.disabled=blocked;
      retry.title="只还原试匹配参数，便于更换试窗或方法";
      retry.onclick=()=>submit(retry,run.snapshot.options.trial.methods[0],"restore");
      actions.append(retry);
      if(!locked&&g.ranking.length)
        actions.append(node("span","采用后先检查正式方案，不会自动运行。","prod-note"));
      windows(box,g,0,actions);
      for(const r of g.ranking)box.append(node("div",summary(r),"prod-note"));
      box.append(multiRules());
      return;
    }
    const rows=run.completed.filter(r=>r.kind==="trial");
    const area=run.completed.find(r=>r.kind==="trial_site")?.result.site;
    const o=run.snapshot.options,methods=o.trial.methods,done=!comparison.pending&&rows.length===methods.length;
    const available=done&&!busy&&!invalid&&comparison.eligible>0;
    const selected=available&&comparison.eligible>1&&!comparison.tied?comparison.method:null;
    const sole=comparison.ranking?.[0]?.method||comparison.method;
    const heading=node("h3",invalid?"试匹配依据已失效，暂停采用参数":
      busy||!done?(busy?"试匹配进度":"试匹配未完成")+" · "+rows.length+" / "+methods.length:
      !available?"未取得可用试匹配结果 · 0 / "+methods.length:selected?"本窗推荐 · "+title(selected):
      comparison.eligible===1?"取得区内落点 · "+title(sole)+" · 仅一种可用，可手动带入":"本窗首位并列，可手动带入");
    box.append(heading);
    if(selected){
      const why=recommendation(comparison,title);
      if(why)box.append(node("p",why));
    }
    if(area){
      const [x,y,e,n]=area.extent,w=e-x,h=n-y,target=o.trial.width_m;
      const adjusted=target&&(Math.abs(w-target)>.001||Math.abs(h-target)>.001);
      const size="本窗 "+fmt(w)+" × "+fmt(h)+" 米"+(adjusted?"（目标 "+fmt(target)+" 米，按范围与格网调整）":"");
      box.append(node("p",[size,cameraNote(o),"仅代表本窗，成图后请检查全区缺口和高程"].filter(Boolean).join(" · "),"prod-note"));
    }
    const failed=(!done&&run.status==="failed")||rows.some(r=>!r.result.trial.success);
    if(!blocked&&failed){
      box.append(node("p",(!comparison.eligible?"本次没有可推荐的方法。":"")+"请核对失败原因，载入设置后换窗或换方法重试。","prod-note"));
      if(!done||!comparison.eligible&&methods.length>1){
        const load=node("button","载入试验设置");
        load.type="button";
        load.onclick=()=>submit(load,methods[0],"restore");
        box.append(load);
      }
    }
    if(!rows.length)return;
    const table=node("table"),header=node("tr"),body=node("tbody"),head=node("thead");
    for(const text of ["方法","操作","直接落点覆盖","视差保留率","左右差均值 / px","交会 P95 / m","用时 / s"])header.append(node("th",text));
    head.append(header);table.append(head,body);
    for(const row of rows){
      const t=row.result.trial,c=t.cloud;
      const ok=t.success&&!run.invalid_steps[row.id]&&comparison.eligible>0&&
        (comparison.ranking?comparison.ranking.some(r=>r.method===t.method&&(!r.id||r.id===row.id)):
          comparison.method===t.method);
      const tr=node("tr"),control=node("td");
      if(ok&&selected===t.method)tr.className="trial-top";
      tr.append(node("td",title(t.method)),control);
      if(!ok){
        const reason=node("td",failureLabel(run,row.id)||t.failure||"缺少可核对的区内直接落点","error");
        reason.colSpan=5;tr.append(reason);
      }else for(const text of [percent(c.direct_percent),percent(c.disparity?.retained_percent),fmt(c.disparity?.left_right_px?.mean),fmt(c.intersection_m?.p95),fmt(t.seconds)])tr.append(node("td",text));
      const action=node("button",ok?"带入正式方案":"载入重试设置");
      action.setAttribute("aria-label",title(t.method)+" · "+action.textContent);
      if(ok)action.title=done?"带入正式方案，重新检查后才能开始计算":"等本窗试匹配完成后再带入";
      action.disabled=blocked||ok&&!done;
      if(ok&&selected===t.method&&!action.disabled)action.className="primary";
      action.type="button";
      action.addEventListener("click",()=>submit(action,t.method,ok?"formal":"retry"));
      control.append(action);body.append(tr);
    }
    const wrapper=node("div",undefined,"table-wrap");wrapper.append(table);
    box.append(wrapper);
    if(available&&!blocked&&area&&canTryBundle(o)){
      const adjust=node("button","带入试验设置并勾选平差");
      adjust.type="button";
      adjust.title="保留试验位置和全部方法，先做双景相对平差。检查后才可启动试验";
      adjust.onclick=()=>submit(adjust,o.matching||methods[0],"adjust");
      const line=node("div",undefined,"button-row");
      line.append(adjust,node("span","可对照平差前后的交会误差，不启动计算。","prod-note"));
      box.append(line);
    }
    if(!comparison.eligible||invalid)return;
    if(rows.some(r=>r.result.trial.success&&r.result.trial.cloud?.disparity?.retained_percent==null))
      box.append(node("p","部分方法没有保留可核对的左片掩膜，视差保留率以 — 标示。","prod-note"));
    if(rows.some(r=>r.result.trial.method==="custom"))
      box.append(node("p","自定义程序的往返差在双向过滤后计算，与 ASP 记录阶段不同，仅展示，未计入共同排序。","prod-note"));
    const metric=comparison.metrics.map(k=>k==="p95"?"射线交会 P95":"左右差均值");
    const rules=node("details",undefined,"trial-window");
    rules.dataset.windowKey="single-metrics";
    rules.open=expanded.has(rules.dataset.windowKey);
    rules.append(node("summary","查看排序依据与指标含义"),
      node("p","直接落点覆盖表示有立体量测落点的格子占试验区的比例。即使达到 100%，格网化筛选后仍可能有缺口。左右差越小，双向匹配越一致。交会 P95 是射线交会误差的第 95 百分位，不能据此推算高程精度。","prod-note"),
      node("p","直接落点覆盖名次计两份，"+(metric.length?metric.join("、")+"名次各计一份。":"缺少共同误差记录。")+
        "同分先看覆盖，再看用时。视差保留率按各方法配准后的左图有效区统计，统计范围可能不同，不参与排序。","prod-note"));
    box.append(rules);
  }
  // 只回读同任务最近一次同窗候选。列表键只用于定位，必须再次核对两份详情。
  async function baseline(run,items,read,live){
    const o=run.snapshot.options, key=run.trial_context,c=run.trial_comparison;
    // 同窗平差对照只需有可核对的读数，不要求有推荐方法。
    const method=c?.method??(c?.eligible===1||c?.tied?c.ranking?.[0]?.method:null);
    if(!key||!o.bundle||run.status!=="succeeded"||run.revision!==run.current_revision||
        !method||c.pending||Object.keys(run.invalid_steps).length)return;
    const row=items.find(r=>r.id===run.id);
    if(!row?.trial_window||row.trial_bundle!==true||row.hash!==run.hash)return;
    const prior=items.find(r=>r.id!==run.id&&r.revision===run.revision&&r.task_id===run.task_id&&
      r.created_at<run.created_at&&r.status==="succeeded"&&r.trial_bundle===false&&r.trial_window===row.trial_window);
    if(!prior)return;
    const box=el("compare");
    try{
      const ref=await read(prior.id);
      if(!live()||ref.id!==prior.id||ref.hash!==prior.hash||ref.task_id!==run.task_id||
          ref.revision!==run.revision||ref.current_revision!==run.current_revision||
          ref.status!=="succeeded"||ref.trial_context!==key||ref.snapshot.options.bundle!==false||
          Object.keys(ref.invalid_steps).length)return;
      const old=ref.trial_comparison.ranking,now=run.trial_comparison.ranking;
      const rows=now.map(r=>[r,old.find(v=>v.method===r.method)]);
      const usable=n=>Number.isFinite(n)&&n>=0;
      if(!rows.length||rows.length!==o.trial.methods.length||rows.length!==old.length||
          rows.some(([r,p])=>!p||!usable(p.p95)||!usable(r.p95)))return;
      const [best,prev]=rows[0];
      if(best.method!==method)return;
      const pair=(p,r,format=fmt)=>format(p)+" → "+format(r);
      const note=node("details",undefined,"trial-window");
      note.dataset.windowKey="trial-before";note.open=box.dataset.beforeOpen===run.id;
      note.ontoggle=()=>{if(box.contains(note))box.dataset.beforeOpen=note.open?run.id:"";};
      note.append(node("summary","平差前后 · "+name(best.method)+" · 交会 P95（米） "+pair(prev.p95,best.p95)),
        node("p","未追加平差 "+ref.id.slice(0,8)+" → 本次 "+run.id.slice(0,8)+"。同一试窗，实际匹配点可能不同。交会误差反映内部几何，不能证明高程精度。","prod-note"));
      for(const [r,p] of rows)note.append(node("p",name(r.method)+" · 交会 P95 "+pair(p.p95,r.p95)+" 米 · 直接落点覆盖 "+
        pair(p.direct,r.direct,percent)+(usable(p.lr)&&usable(r.lr)?" · 左右差均值 "+pair(p.lr,r.lr)+" 像元":"")));
      box.append(note);
    }catch{ /* 旧试验不可读时保留本次完整结果。 */ }
  }
  const batchDraft=()=>({trial_picks:selected.value,picks_stale:needsPicks.has(liveBatch)});
  window.trialsUI={baseline,name,reference,restore,options,values,update,onChange,card,compare,appendStats,matcherFields,problem,describe,canTryBundle,pairKey,batchDraft};
})();
