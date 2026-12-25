"use strict";
(() => {
  const el=name=>$("sm-"+name),dlg=$("smart-dialog"),form=$("smart-form");
  const {makeMap,fmt}=window.effectiveUI;
  const pct=n=>fmt(n,"%"), size=n=>!Number.isFinite(n)?"未知":n>=1e9?fmt(n/1e9," GB"):fmt(n/1e6," MB");
  const strategies={local:"本地优先",fewest:"少用影像",volume:"少下载数据量",compute:"减少处理像元",quality:"优先质量与预计精度",stability:"优先稳定性与连通"};
  const states={ready:"可直接使用",preprocess:"需预处理",download:"待下载",invalid:"本地未通过",label:"只补配套标签"};
  const sensor=s=>s.endsWith("S")?"ShadowCam":"NAC";
  let task,session,base,context,result,choice,map,saved,busy=false,watchId=0,activeJob,lastInputs=[];
  const pending=new Map(),reserves=new WeakMap();
  let scope=null,inheritedFilters={};
  const currentScope=()=>task===current?.id&&session===onlineSession&&dlg.open;
  const names={min_overlap:"重叠 ≥ %",min_coverage:"几何 ≥ %",min_effective:"共同有效 ≥ %",max_ratio:"分辨率比 ≤",
    min_angle:"交会角 ≥ °",max_angle:"交会角 ≤ °",max_incidence:"入射角差 ≤ °",max_sun:"太阳方向差 ≤ °",max_days:"相隔 ≤ 天"};
  for(const [key,name] of Object.entries(names)){
    const label=node("label",name),input=node("input");
    input.id="sm-"+key;input.type="number";input.step="any";input.min=key==="max_ratio"?"1":"0";input.placeholder="不限";
    label.append(input);el("pair-fields").append(label);
  }
  el("relation").replaceChildren(...Array.from($("online-relation").options).map(o=>o.cloneNode(true)));
  const scalar={geo:"min_coverage",effective:"min_effective","scene-rate":"min_scene_rate",resolution:"max_resolution",
    light0:"min_light",light1:"max_light",emission:"max_emission"};
  const bindingKey=v=>v==="none"?"none":v?v.run_id+"/"+v.version:"";
  function restore(opts,repairTitle){
    form.reset();
    inheritedFilters={};
    setFocus(opts.repair,repairTitle);
    const key=bindingKey(opts.control);
    if(key&&![...el("network").options].some(o=>o.value===key))
      el("network").append(new Option("原控制网 · "+key.slice(-8),key));
    el("network").value=key;
    for(const key of ["mode","mask","variant","visibility","target","repeat","relation","compare"])
      if(opts[key]!=null)el(key).value=opts[key];
    el("rim").value=opts.rim_m||0;el("text").value=opts.q||"";
    el("only").checked=opts.selected;el("auto").checked=opts.auto_bridge;
    el("budget").value=opts.budget==null?"":opts.budget/1e6;
    for(const [field,key] of Object.entries(scalar))el(field).value=opts[key]??"";
    for(const [field,key] of Object.entries({lock:"locked",anchors:"anchors",exclude:"excluded"}))
      el(field).value=(opts[key]||[]).join(", ");
    for(const key of Object.keys(names))el(key).value=opts.filters?.[key]??"";
    for(const key of ["spacing","rmse","disparity","pose","sampling"])
      if(opts.precision?.[key]!=null)el(key).value=opts.precision[key];
    el("lola").checked=!!opts.precision?.allow_lola;mode();sourceLabel();
  }
  async function networks(){
    const owner=task,scene=session;
    try{
      const runs=await api("tasks/"+owner+"/control/runs");
      if(owner!==task||scene!==session||!currentScope())return;
      const select=el("network"),key=select.value;
      select.replaceChildren(new Option("自动选择一个匹配版本",""),new Option("不使用已有控制网","none"));
      for(const run of runs)for(const v of run.versions){
        select.append(new Option(new Date(v.created_at).toLocaleString("zh-CN")+" · "+run.inputs.length+" 景 · "+
          v.summary.points+" 点 · "+v.id.slice(0,8),run.id+"/"+v.id));
      }
      if(key&&![...select.options].some(o=>o.value===key))select.append(new Option("原版本不可用",key));
      select.value=key;
    }catch(e){if(currentScope())feedback("控制网历史暂时不可用 · "+e.message,true);}
  }
  async function versions(){
    const owner=task;
    try{
      const rows=await api("tasks/"+owner+"/analysis/smart-history");
      if(owner!==task||!currentScope())return;
      const box=el("history");
      box.replaceChildren(new Option("选片历史",""));
      for(const r of rows){
        const name={single:"DOM",stereo:"立体",precision:"精度"}[r.mode];
        box.append(new Option("方案 "+r.version+" · "+name+" · "+r.count+" 景 · "+pct(r.coverage),r.version));
      }
      box.hidden=!rows.length;box.disabled=busy;
    }catch(e){if(currentScope())feedback("读取选片历史失败 · "+e.message,true);}
  }
  el("history").onchange=()=>{if(el("history").value)loadSaved(false,el("history").value);};
  function feedback(text,bad=false){
    el("feedback").textContent=text;
    el("feedback").classList.toggle("ef-error",bad);
    if(bad)el("results").scrollTop=0;
  }
  // 始终把前置条件和可执行操作放在同一处，避免把覆盖达标误读成已应用。
  function nextStep(){
    const fix=el("fix"),apply=el("apply"),hint=el("next"),region=el("region");
    const selected=onlinePage?.selected_count||0;
    const previewOnly=!!session&&!saved&&(dirty||(result?!result.same_region:onlinePage?.effective_current===false));
    el("run").textContent=previewOnly?"计算预览":saved?"按此条件重新计算":result?"重新计算":"计算推荐方案";
    el("checked").textContent="（"+selected+" 景）";
    el("conditions").disabled=busy||!session||!onlinePage?.total_loaded;
    el("all").disabled=el("conditions").disabled||selected===onlinePage?.total_loaded;
    const guide=(text,label,fn,inspect=false)=>{
      hint.textContent=text;
      hint.classList.toggle("warning",!!label);
      fix.hidden=!label;fix.textContent=label||"";fix.onclick=fn||null;
      el("run").classList.toggle("primary",!label&&!choice?.count&&!saved);
      region.hidden=!inspect;
      apply.hidden=true;apply.disabled=true;
    };
    if(busy)return guide(el("feedback").textContent||"正在处理，请稍候…");
    if(saved&&el("current").hidden===false){
      if(saved.stale)return guide("研究区已改变，原方案只供核对。请按当前范围选片。","核对研究区",inspectRegion);
      if(saved.historical)return guide("这是历史版本。要沿用这些条件，请重新计算。","重新计算",()=>form.requestSubmit());
      if(saved.options.mode!=="single"&&saved.manifest_id&&saved.pending.length)
        return guide("打开方案下载清单，确认目录并下载。完成后自动关联，点击「复核组片与缺项」或「继续批量 DEM 生产」。");
      if(saved.options.mode!=="single"&&!saved.pending.length)
        return guide("按方案批量准备相机，在运行与成果中登记到控制网。联合平差后选择「多像对 DEM」，自动载入主对和备用对。");
      if(saved.pending.length&&saved.manifest_id)return guide("方案已保存。打开下载清单，核对目录后确认下载，完成后登记到本地输入。");
      if(saved.pending.length)return guide("仍有缺项。登记影像后，点击「复核本地与新下载影像」。");
      return guide(!el("process").hidden?"影像已就绪。载入处理输入后，检查方案再运行。":"请在上方选择一组可用影像，载入处理或带入控制网。");
    }
    if(!session)return guide("先检索影像或打开历史检索，再计算推荐方案。","前往在线检索",()=>leave("online-search-panel"));
    if(saving)return guide("任务正在保存。保存完成后请核对范围。","核对保存状态",nextStep);
    if(!$("has-region").checked)return guide("任务尚未指定研究区。请绘制或导入区域，然后保存任务。","设置研究区",inspectRegion);
    if(dirty)return guide(result&&!result.same_region?
      "本次检索与已保存的研究区不同。先保存当前修改，系统会核对范围。":
      "当前任务有未保存的修改。保存后将核对研究区，再计算推荐方案。","保存任务并核对范围",saveAndCheck,true);
    if(!current.region)return guide("请先绘制并保存研究区。","设置研究区",inspectRegion);
    if(result?!result.same_region:onlinePage?.effective_current===false)
      return guide("本次检索与已保存的研究区不同。当前覆盖率仅供预览，请按已保存范围重新检索。","按已保存区域重新检索",searchAgain,true);
    if(el("only").checked&&!selected)
      return guide("当前只分析已勾选的影像，但还没有勾选。请按条件选择，或取消「仅已勾选影像」。","按条件选择",selectCandidates);
    if(result&&!choice)return guide("选片条件或有效区已变化。请重新计算，再应用新方案。","重新计算",()=>form.requestSubmit());
    if(!choice)return guide("设置选片条件后，点击左下角「"+el("run").textContent+"」。未分析的影像可先分析有效区。");
    if(!choice.count){
      if(result.unknown&&!result.eligible_images)return guide("当前没有可用影像，仍有候选未核验。先分析有效区，再计算方案。","分析有效区",()=>analyze(false));
      return guide("当前条件下没有可选组合。请放宽成像、像对或预算条件，再重新计算。","调整条件",()=>{el("target").scrollIntoView({block:"center"});el("target").focus();});
    }
    const full=reserveSummary(choice);
    if(full.error)return guide(full.error,"调整备用",()=>{const d=el("reserves");d.open=true;d.scrollIntoView({block:"start"});});
    apply.textContent=full.downloads?"保存方案并加入下载清单":"应用本地方案";
    guide((choice.satisfied?"":"仍有覆盖或质量缺口，可调整条件或保留部分方案。")+
      (full.downloads?"保存时将逐景核对缺项的官方产品页，可在写入前停止。下载需另行确认。":"核对推荐影像后，应用本地方案即可选择处理输入。"));
    apply.hidden=false;apply.disabled=false;
  }
  function leave(section){
    dlg.close();$("analysis-dialog").close();window.workbenchView.show(section);
  }
  function inspectRegion(){leave("study-panel");}
  el("region").onclick=inspectRegion;
  async function saveAndCheck(){
    if(busy||saving||!currentScope())return;
    feedback("正在保存任务并核对检索范围…");lock(true);
    let recalculate=false;
    try{
      const ok=await saveTask();
      if(!currentScope())return;
      if(!ok){inspectRegion();return;}
      clear();
      await loadOnlinePage();
      if(!currentScope())return;
      if(!onlinePage?.effective_current){
        feedback("任务已保存。请按已保存区域重新检索，原记录仍在历史检索中。",true);return;
      }
      recalculate=true;
    }catch(e){feedback(e.message,true);}
    finally{lock(false);}
    if(recalculate)form.requestSubmit();
  }
  async function searchAgain(){
    if(busy||dirty||onlineBusy||!currentScope())return;
    const kind=el("mode").value,owner=task,previous=session,opts=option();
    fillOnlineCriteria({...onlinePage.criteria,query_bounds:undefined,use_region:true});
    leave("online-search-panel");
    await submitOnlineSearch();
    if(current?.id!==owner||!onlinePage||onlineSession===previous||!onlinePage.effective_current||
       $("online-search-panel").hidden||dlg.open||!onlinePage.total_loaded)return;
    open(kind);
    restore({...opts,selected:false});
    feedback("已按保存范围重新检索。旧勾选留在原记录，请核对选片条件、分析有效区后重新计算。");
    nextStep();
  }
  const button=(text,fn)=>{
    const b=node("button",text);b.type="button";b.onclick=fn;return b;
  };
  const note=text=>node("p",text,"muted");
  function section(title,open=false){
    const d=node("details");d.open=open;d.append(node("summary",title));return d;
  }
  function lock(value,stoppable=false){
    busy=value;
    for(const field of form.querySelectorAll("input,select,button"))field.disabled=value;
    $("smart-saved").disabled=el("history").disabled=value;
    el("stop").hidden=!value||!stoppable;el("stop").disabled=false;
    el("process").disabled=el("cart").disabled=value;
    if(!value){mode();window.targetsUI?.syncSelection();}
    nextStep();
  }
  function mode(){
    const kind=el("mode").value;
    el("stereo").hidden=kind==="single";el("precision").hidden=kind!=="precision";
    if(kind==="precision"&&el("mask").value!=="texture"){
      el("mask").value="texture";sourceLabel();
    }
    el("mask").disabled=busy||kind==="precision";
    el("run").disabled=busy||!session;
    el("analyze").disabled=el("local").disabled=busy||!session;
    if(el("stereo").hidden)el("stereo").disabled=true;else el("stereo").disabled=false;
    el("precision").disabled=el("precision").hidden;
  }
  function clear(){
    if(map)map.dispose();map=null;
    choice=result=saved=null;
    el("review").hidden=el("current").hidden=true;el("initial").hidden=false;
    el("cart").hidden=el("process").hidden=true;el("apply").disabled=true;el("apply").hidden=false;
    el("summary").textContent="不会自动下载或启动生产";
    feedback("");
  }
  function repairDetails(parent,repair,opts){
    if(!repair)return;
    const ids=repair.previous||[],single=opts.mode==="single";
    const head="局部补选"+(repair.target?" · "+repair.target:"");
    if(!ids.length){
      parent.append(node("strong",head+(opts.repair?.avoid?" · 无可识别的原组合":" · 允许复用原组合")));
      return;
    }
    const details=node("details");
    details.append(node("summary",head+" · 已跳过 "+ids.length+(single?" 景":" 对")));
    if(!single)details.append(note("原像对中的任一景仍可与其他观测重新配对。"));
    for(const key of ids)details.append(node("div",key.replace("+"," ＋ ")));
    parent.append(details);
  }
  function setFocus(p,title){
    scope=p||null;
    el("focus").hidden=!scope;
    if(!p)return;
    const [x,y,w,h]=p.window;
    el("origin").textContent=`父版 ${p.run.slice(0,8)} · ${p.step} · 列 ${x}，行 ${y}，${w} × ${h} 格`;
    const range=el("repair-scope");
    range.querySelector('[value="diagnosis"]')?.remove();
    if(p.diagnosis){
      const name=title||(p.diagnosis.gap?"缺口 #"+p.diagnosis.gap:"原诊断所选风险格");
      range.prepend(new Option("仅"+name,"diagnosis"));
    }
    range.value=p.diagnosis?"diagnosis":p.voids?"voids":"area";
    el("avoid").checked=p.avoid;
  }
  function queueStatus(){
    const p=pending.get(current?.id),bar=el("pending");
    bar.replaceChildren();bar.hidden=!p;
    if(!p)return;
    bar.append(node("strong","补选范围 · "+p.ref.run.slice(0,8)+(p.title?" · "+p.title:"")),
      note("使用与成果一致的研究区检索并分析有效区，再计算框内方案。"),
      button("打开补选",()=>begin(p)),button("取消",()=>{pending.delete(current.id);queueStatus();}));
  }
  function begin(p){
    if(!onlineSession){
      $("online-status").textContent="已记录补选范围。请先检索并分析有效区，再点击「打开补选」。";
      el("pending").scrollIntoView({block:"nearest"});
      return;
    }
    open(p.kind,false,p.ref,p.title);
    el("geo").value=el("effective").value=el("scene-rate").value=el("text").value=el("min_coverage").value=el("min_effective").value="";
    el("only").checked=false;
    el("relation").value="all";
    el("lock").value=el("anchors").value=el("exclude").value="";
    if(p.kind==="stereo")el("mask").value="texture";
    el("focus").scrollIntoView({block:"nearest"});
  }
  function repair(ref,kind,title){
    if(!current)return;
    const item={ref:{avoid:true,...ref},kind,title};
    pending.set(current.id,item);queueStatus();begin(item);
  }
  el("remove").onclick=()=>{setFocus();pending.delete(current.id);queueStatus();dirtyOptions();};
  function sourceLabel(){
    $("smart-source").textContent=onlinePage?((el("only").checked?"仅从已勾选 "+onlinePage.selected_count+" 景中选择":"跨页选片")+
      " · 检索共 "+onlinePage.total_loaded+" 景 · "+el("mask").selectedOptions[0].textContent):"请打开检索记录";
  }
  for(const id of ["only","mask"])el(id).addEventListener("change",sourceLabel);
  function open(kind="single",previous=false,focus=null,title=""){
    if(!current||busy)return;
    task=current.id;session=onlineSession;base=onlineBase();
    if(!dlg.open)dlg.showModal();
    clear();
    if(context!==base){
      form.reset();context=base;
      el("rim").value=onlinePage?.criteria?.rim_m||0;
      el("anchors").value=el("lock").value=el("exclude").value="";
    }
    for(const k of Object.keys(names)){
      const from=$("an-filter").querySelector('[name="'+k+'"]');
      el(k).value=(kind==="stereo"&&from?.value)||({min_overlap:20,min_angle:10,max_angle:60,max_ratio:3}[k]??"");
    }
    setFocus(focus,title);
    el("history").hidden=true;versions();networks();
    el("text").value=$("online-filter").value;el("relation").value=$("online-relation").value;
    el("geo").value=$("online-coverage").value;el("effective").value=$("online-effective").value;
    el("scene-rate").value=$("online-scene-rate").value;
    inheritedFilters=Object.fromEntries(["text","relation","geo","effective","scene-rate"].map(key=>[key,el(key).value]));
    el("mode").value=kind;el("only").checked=kind==="stereo"&&$("an-selected").checked;
    if(kind==="stereo")el("mask").value=$("an-quality").value;
    sourceLabel();
    lock(false);
    if(previous)loadSaved();
  }
  function autoPairs(mask,target){
    if(!current||busy)return;
    open("stereo");
    // 自动方案只使用本次像对条件与生产目标，不继承隐藏的单景筛选或旧锁定组合。
    const overrides={mask,target,repeat:1,budget:"",compare:"fewest",visibility:"available",
      text:"",relation:"all",geo:"",effective:"","scene-rate":"",resolution:"",emission:"",
      light0:"",light1:"",lock:"",exclude:"",anchors:"",network:"",rim:onlinePage?.criteria?.rim_m||0};
    const before=Object.fromEntries(Object.keys(overrides).map(k=>[k,el(k).value]));
    const bridge=el("auto").checked;
    for(const [key,value] of Object.entries(overrides))el(key).value=value;
    inheritedFilters={};
    el("auto").checked=false;
    window.targetsUI?.syncSelection();
    dlg.addEventListener("close",()=>{
      for(const [key,value] of Object.entries(before))el(key).value=value;
      el("auto").checked=bridge;
    },{once:true});
    $("smart-source").textContent="自动组片 · "+(el("only").checked?"仅勾选 "+onlinePage.selected_count+" 景":"整次检索")+" · "+el("mask").selectedOptions[0].textContent+" · 目标 "+el("target").value+"%";
    form.requestSubmit();
  }
  function completePairs(keys,mask){
    if(busy||!keys.length)return;
    open("stereo");
    const priorLock=el("lock").value,priorMask=el("mask").value;
    el("mask").value=mask;sourceLabel();
    el("lock").value=keys.join(",");
    dlg.addEventListener("close",()=>{
      el("lock").value=priorLock;el("mask").value=priorMask;
    },{once:true});
    // 按像对窗口的候选范围查缺，避免主表临时筛选隐藏已锁定的影像。
    for(const key of ["text","geo","effective","scene-rate"])el(key).value="";
    el("relation").value="all";
    inheritedFilters={};
    for(const [key,value] of Object.entries({min_angle:0,max_angle:90,min_overlap:0,max_ratio:1000})){
      if(!$("an-filter").querySelector('[name="'+key+'"]').value)el(key).value=value;
    }
    feedback("已锁定 "+keys.length+" 对。调整目标覆盖率后点「计算推荐方案」，从"+(el("only").checked?"勾选影像":"整次检索")+"补缺。未分析的影像需先补分析有效区。");
    nextStep();
  }
  function items(field){
    return el(field).value.trim().toUpperCase().split(/[\s,，、]+/).filter(Boolean);
  }
  function option(){
    const opts={mode:el("mode").value,compare:el("compare").value,target:el("target").valueAsNumber,repeat:el("repeat").valueAsNumber,
      mask:el("mask").value,variant:el("variant").value,selected:el("only").checked,visibility:el("visibility").value,
      locked:items("lock"),excluded:items("exclude"),anchors:items("anchors"),auto_bridge:el("auto").checked,
      rim_m:el("rim").valueAsNumber||0,q:el("text").value,relation:el("relation").value||"all",filters:{}};
    if(scope){
      const mode=el("repair-scope").value;
      opts.repair={...scope,voids:mode==="voids",avoid:el("avoid").checked};
      if(mode!=="diagnosis")delete opts.repair.diagnosis;
    }
    if(el("network").value){
      const [run_id,version]=el("network").value.split("/");
      opts.control=run_id==="none"?"none":{run_id,version};
    }
    for(const [k,name] of Object.entries(scalar))if(el(k).value)opts[name]=el(k).valueAsNumber;
    if(el("budget").value)opts.budget=Math.round(el("budget").valueAsNumber*1e6);
    if(opts.mode!=="single")for(const key of Object.keys(names))if(el(key).value)opts.filters[key]=el(key).valueAsNumber;
    if(opts.mode==="precision"){
      opts.precision={allow_lola:el("lola").checked,metric:"rmse"};
      for(const k of ["spacing","rmse","disparity","pose","sampling"])if(el(k).value)opts.precision[k]=el(k).valueAsNumber;
    }
    const settings=window.targetsUI?.saved();
    if(settings)opts.target_version=settings.version;
    return opts;
  }
  function dirtyOptions(){
    if(!result&&!saved){nextStep();return;}
    el("apply").disabled=true;
    el("process").hidden=true;
    el("current").querySelectorAll("button[data-process]").forEach(b=>b.disabled=true);
    el("options").querySelectorAll("button").forEach(b=>b.disabled=true);
    el("reasons").querySelectorAll("#sm-additions button,#sm-additions select").forEach(b=>b.disabled=true);
    el("picks").querySelectorAll("#sm-reserves input,#sm-reserves button[data-change]").forEach(b=>b.disabled=true);
    map?.highlight(null);map?.focusSite(null,false);
    feedback("条件已变化，重新计算后可应用新方案。");
    choice=null;
    if(saved){saved=null;el("cart").hidden=true;el("current").hidden=true;el("initial").hidden=false;}
    el("summary").textContent="上次结果尚未按新条件更新";
    nextStep();
  }
  function useCandidates(report){
    if(!report||!currentScope())return;
    el("only").checked=true;sourceLabel();
    // Do not reapply inherited search filters to a new selection. Keep edits made in this form.
    for(const [key,value] of Object.entries(inheritedFilters)){
      if(el(key).value===value)el(key).value=key==="relation"?"all":"";
    }
    inheritedFilters={};
    dirtyOptions();
    feedback(report.selected_count?"已同步在线勾选 "+report.selected_count+" 景。请核对选片条件后计算推荐方案。":"已取消勾选，请重新选择候选影像。");
    window.dispatchEvent(new Event("smart-candidates-changed"));
  }
  function selectCandidates(){openOnlineConditions(useCandidates);}
  el("conditions").onclick=selectCandidates;
  el("all").onclick=async()=>{
    if(!currentScope()||busy)return;
    lock(true);
    try{useCandidates(await markOnlineMatches({},"add"));}
    catch(e){feedback(e.message,true);}
    finally{lock(false);}
  };
  function pin(field,key){
    const selected=new Set(items(field));
    if(selected.has(key))selected.delete(key);else selected.add(key);
    el(field).value=[...selected].join(", ");
    for(const other of ["lock","anchors","exclude"])if(field!==other)
      el(other).value=items(other).filter(k=>k!==key).join(", ");
    dirtyOptions();
    el(field).scrollIntoView({block:"nearest"});
    if(!busy)form.requestSubmit();
  }
  async function watch(ticket){
    if(ticket!==watchId||!currentScope())return;
    try{
      const p=await api(base+"/smart");
      if(ticket!==watchId||!currentScope())return;
      if(p.running){
        activeJob=p.id;
        feedback(p.stopping?"正在停止…":(p.stage||"正在计算")+((p.completed!=null&&p.usable)?" · "+p.completed+" / "+p.usable:""));
      }
    }catch{}
    if(ticket===watchId)setTimeout(()=>watch(ticket),750);
  }
  async function run(evt){
    evt?.preventDefault();
    if(busy||!currentScope()||!session)return;
    if(el("only").checked&&!onlinePage?.selected_count){selectCandidates();return;}
    const opts=option(),ticket=++watchId;
    activeJob=null;
    clear();el("initial").hidden=true;
    lock(true,true);feedback("正在核对本机登记文件和整次检索的有效区…");
    setTimeout(()=>watch(ticket),150);
    try{
      const data=await api(base+"/smart","POST",opts);
      if(!currentScope())return;
      result=data;review(0);
    }catch(e){if(currentScope()){feedback(e.message,true);el("initial").hidden=false;}}
    finally{watchId++;lock(false);}
  }
  function statsText(p){
    return p.count+" 景"+(p.pairs?" · "+p.pairs+(p.backups?.length?" 组主对":" 对"):"")+" · 新增 "+p.downloads+" 景 · 约 "+size(p.bytes)+
           (p.unknown_sizes?" ＋ "+p.unknown_sizes+" 景大小未知":"");
  }
  function gapLayers(data){
    if(!data.layers.fillable)return data;
    const {gap,...layers}=data.layers;
    return {...data,layers};
  }
  function gapText(areas){
    return "本次候选可补 "+pct(areas.fillable)+" · 现有条件下候选不足 "+pct(areas.exhausted)+" · 待核验 "+pct(areas.unknown);
  }
  function gapLocator(parent,p,visual,show=()=>{}){
    const sites=p.gap?.sites;
    if(!sites?.length)return;
    const label=node("label","定位连续缺口","sm-gap-locator"),select=node("select"),detail=note("");
    detail.setAttribute("role","status");
    select.add(new Option("选区全貌 · 共 "+fmt(p.gap.components)+" 处",""));
    for(const site of sites)
      select.add(new Option("#"+site.index+" · "+targetsUI.area(site.area_m2)+" · "+fmt(site.cells)+" 格",site.index));
    const describe=site=>{
      detail.textContent=site?"白色为缺口 #"+site.index+" · 现有候选可补 "+fmt(site.fillable)+" 格 · 候选不足 "+
         fmt(site.exhausted)+" 格 · 待核验 "+fmt(site.unknown)+" 格。":
        "按四邻域和等面积采样格统计。"+(p.gap.components>sites.length?"可定位面积最大的 "+sites.length+" 处，覆盖计算包含全部缺口。":"");
    };
    select.oninput=e=>e.stopPropagation();
    select.onchange=e=>{
      e.stopPropagation();
      if(busy||!map)return;
      const site=sites.find(s=>s.index===Number(select.value));
      map.focusSite(site);describe(site);show(site);
      visual.scrollIntoView({block:"nearest"});
    };
    describe(null);label.append(select);parent.append(label,detail);
  }
  function supplements(target,p){
    if(p.areas.fillable==null)return;
    const d=section("补齐覆盖缺口 · "+gapText(p.areas),!p.satisfied);
    d.id="sm-additions";
    const contributions=[],list=node("div"),order=note("");
    gapLocator(d,p,el("map"),site=>{
      const ranked=contributions.map(({row,line,entry})=>{
        const n=site&&entry.sites?.find(r=>r.index===site.index);
        line.textContent=n?"缺口 #"+site.index+" 中新增一次覆盖 "+fmt(n.support)+" 格，其中 "+fmt(n.complete)+" 格达到要求。":"";
        return {row,within:entry.within_budget,...n};
      });
      if(site){
        ranked.sort((a,b)=>Number(b.support>0)-Number(a.support>0)||Number(b.within)-Number(a.within)||
          b.complete-a.complete||b.support-a.support);
        order.textContent=site.fillable?"优先列出能补此缺口、预算允许的候选，再按局部达到次数要求的格数排序。":
          "本次候选无法补此缺口，下面的组合可用于其他区域。";
      }else order.textContent="";
      order.hidden=!site;
      list.replaceChildren(...ranked.map(item=>item.row));
    });
    if(p.areas.exhausted>0)d.append(note("红色区域用完当前合格候选仍达不到要求。可扩大检索范围或复查筛选条件。"));
    if(p.areas.unknown>0)d.append(note("紫色区域缺少有效区、视向或检索证据，先补分析和核对来源。"));
    if(p.supplements?.length){
      d.append(note("橙色区是加入其他候选后可达到次数要求的上限，暂不扣预算。以下逐项比较，保留现有组合，同次曝光不重复计数。"));
      order.hidden=true;d.append(order,list);
      const tags=[];
      let showing=null;
      for(const entry of p.supplements){
        const row=node("div",undefined,"sm-row");
        const words=["增加 "+fmt(entry.gain," 个百分点")+"，组合后 "+pct(entry.coverage),
          entry.gain<entry.support?"可增加一次覆盖的面积占 "+pct(entry.support):"",
          entry.shared.length?"共用曝光 "+entry.shared.join("、"):"",
          entry.angle!=null?"交会 "+fmt(entry.angle,"°"):"",
          entry.sigma_m!=null?"预计高程误差中位数 "+fmt(entry.sigma_m," m"):"",
          entry.local.length?"可复用本地 "+entry.local.length+" 景":"",
          entry.new_downloads.length?"需再下载 "+entry.new_downloads.length+" 景 · "+size(entry.bytes)+(entry.unknown_sizes?" ＋ "+entry.unknown_sizes+" 景大小未知":""):"无需新增下载",
          "合计 "+size(entry.total_bytes)+(entry.total_unknown?" ＋ "+entry.total_unknown+" 景大小未知":""),
          !entry.within_budget?(entry.total_unknown?"预算待核实，先核对文件大小":"超出预算，需调整预算或替换已有组合"):""];
        const preview=button("看补缺范围",()=>{
          if(p!==choice||busy)return;
          showing=showing===entry?null:entry;
          map.highlight(showing?.highlight);
          for(const [b,r] of tags){
            b.setAttribute("aria-pressed",String(r===showing));
            b.textContent=r===showing?"隐藏黄色范围":"看补缺范围";
          }
          el("map").scrollIntoView({block:"nearest"});
        });
        preview.setAttribute("aria-pressed","false");tags.push([preview,entry]);
        const add=button("保留组合并补选",()=>{
          if(!entry.within_budget||busy||p!==choice)return;
          const keys=new Set([...items("lock"),...p.groups.map(row=>row.key),entry.key]);
          if(keys.size>1000)return feedback("保留后的锁定项超过 1000 组，请分区补选。",true);
          el("lock").value=[...keys].join(", ");
          dirtyOptions();
          form.requestSubmit();
        });
        add.disabled=!entry.within_budget;
        const summary=node("span",words.filter(Boolean).join(" · ")),detail=node("small");
        summary.append(detail);contributions.push({row,line:detail,entry});
        row.append(button(entry.scenes.join(" ＋ "),()=>window.effectiveUI.show(entry.ids,false)),
          summary,preview,add);
        list.append(row);
      }
      d.append(note("黄色表示所选候选在可补区内增加一次覆盖的位置。补选只锁定组合并重新计算，桥接和预算会复核，应用方案后才更新清单。"));
    }
    target.append(d);
  }
  function reserveSummary(p){
    const selected=reserves.get(p),backups=[],extra=new Set();
    let downloads=p.downloads,bytes=p.bytes,unknown=p.unknown_sizes,error="";
    if(selected?.size){
      const main=new Set(p.items.map(i=>i.scene)),budget=result.options.budget;
      for(const [pair,{primary,alt,below}] of selected){
        if(!Number.isFinite(below)||below<0||below>100)error="请把备用启用门槛设为 0–100%。";
        backups.push({primary,pair,below});
        for(const scene of alt.scenes)if(!main.has(scene))extra.add(scene);
      }
      for(const scene of extra){
        const item=p.reserve_items[scene];
        if(!item.local.available){
          downloads++;
          if(item.size==null)unknown++;else bytes+=item.size;
        }
      }
      if(p.groups.length+backups.length>128||main.size+extra.size>64)error="主对与备用合计超过 128 对或 64 景，请减少备用或分区。";
      if(budget!=null&&(unknown||bytes>budget))error=unknown?"备用加入后含未知大小，请先核实大小或调整预算。":"加入备用会超出下载预算，请减少备用或调整预算。";
    }
    return {count:p.count+extra.size,pairs:p.pairs,backups,extra,downloads,bytes,unknown_sizes:unknown,error};
  }
  function outageDetails(row,alt){
    if(!alt.outages?.length)return;
    const risk=node("details",undefined,"sm-outage");
    const blocked=alt.outages.filter(o=>o.blocked).map(o=>o.exposure);
    risk.append(node("summary","整次曝光不可用时"+(blocked.length?" · "+blocked.join("、")+" 失效会同时失去此备用":" · 查看两端影响")));
    for(const o of alt.outages){
      risk.append(note(o.exposure+" 不可用，影响 "+o.affected+" 个主对，预计覆盖率下降 "+fmt(o.loss," 个百分点")+
        (o.blocked?"。备用也用到这次曝光，无法补救。":"。单独启用此备用后，原达标区仍损失 "+fmt(o.remaining," 个百分点")+"。")));
    }
    risk.append(note("按当前选区与最低覆盖次数估算。NAC 同次左右条带一起移除，计入其他受影响主对，不叠加其他备用或新增范围。"));
    row.append(risk);
  }
  function alternatives(target,p,canChange){
    if(!p.alternatives?.length){
      if(p.groups?.some(g=>g.scenes.length===2))
        target.append(note("没有可补回原覆盖的合格备用对。请扩大检索范围或核对未分析的影像。"));
      return;
    }
    const d=section("备用像对 · 可替换 "+p.alternatives.length+" 组");
    d.append(note("按本次筛选条件查找，优先保住次数不足的风险区。只在应用新方案时更新清单，已保存文件不自动删除。"));
    const choose=canChange&&p.reserve_items&&p===choice;
    const selected=reserves.get(p)||new Map(),rows=[],summary=node("p"),local=node("div");
    if(choose){
      reserves.set(p,selected);d.id="sm-reserves";
      d.append(note("勾选备用会保留主对，还会把备用的缺项加入清单。备用不增加预计覆盖率。门槛 0 表示仅在主对失败时启用，其他值按主对实际 DEM 有值比例判断。"),summary,local);
      summary.id="sm-reserve-summary";summary.setAttribute("role","status");
    }
    function refresh(){
      for(const {primary,alt,input,below,field} of rows){
        const v=selected.get(alt.key);
        input.checked=v?.primary===primary;
        input.disabled=!!v&&!input.checked;
        field.hidden=!input.checked;
        below.disabled=!input.checked;
      }
      const full=reserveSummary(p);
      summary.className=full.error?"warning":"muted";
      summary.textContent="已保留 "+full.backups.length+" 对备用 · 含备用共 "+statsText(full)+(full.error?" · "+full.error:"");
      local.replaceChildren();
      for(const scene of full.extra){
        const v=p.reserve_items[scene];
        local.append(note(scene+" · "+states[v.local.state]+(v.local.available?"":" · "+size(v.size))+" · "+v.local.reason));
      }
      if(p===choice){
        el("summary").textContent=(full.backups.length?"含 "+full.backups.length+" 对备用 · ":"")+statsText(full);
        nextStep();
      }
    }
    for(const item of p.alternatives){
      d.append(node("strong",item.key+" · 独立贡献 "+pct(item.critical_percent)));
      for(const alt of item.alternatives){
        const r=node("div",undefined,"sm-row");
        const noteText=["仅此对失效时，可补回"+(item.critical_percent?"独占范围 ":"原覆盖范围 ")+pct(alt.replace_percent)+" · 仍损失选区 "+pct(alt.remaining_loss),
          alt.shared.length?"共用 "+alt.shared.join("、"):"无共享景",alt.new_downloads.length?"新增 "+alt.new_downloads.length+" 景":"沿用已有计划或本地",
          "替换后总计 "+size(alt.bytes)+(alt.unknown_sizes?" + "+alt.unknown_sizes+" 项未知":""),
          !alt.within_budget?"预算超限或大小未知":""];
        r.append(button(alt.scenes.join(" ＋ "),()=>window.effectiveUI.show(alt.ids,false)),node("span",noteText.filter(Boolean).join(" · ")));
        if(choose){
          const label=node("label",undefined,"check"),input=node("input");
          input.type="checkbox";input.dataset.reserve=alt.key;
          input.setAttribute("aria-label","将 "+alt.scenes.join(" ＋ ")+" 留作 "+item.key+" 的备用");
          label.append(input,"留作备用");
          const field=node("label","主对低于 %"),below=node("input");
          const retained=selected.get(alt.key);
          Object.assign(below,{type:"number",min:0,max:100,step:"any",value:retained?.primary===item.key?retained.below:0});
          field.className="sm-standby";field.append(below);r.append(label,field);
          rows.push({primary:item.key,alt,input,below,field});
          input.onchange=below.oninput=()=>{
            if(busy||choice!==p)return;
            if(input.checked)selected.set(alt.key,{primary:item.key,alt,below:below.valueAsNumber});
            else selected.delete(alt.key);
            refresh();
          };
        }
        if(canChange){
          const replace=button("替换并重算",()=>{
            if(busy||choose&&choice!==p)return;
            if(selected.size&&!confirm("替换会重新选片，需重新选择备用对。继续吗？"))return;
            el("lock").value=[...new Set([...items("lock").filter(k=>k!==item.key),alt.key])].join(", ");
            el("exclude").value=[...new Set([...items("exclude"),item.key])].join(", ");
            dirtyOptions();form.requestSubmit();
          });
          replace.dataset.change="replace";replace.disabled=!alt.within_budget;
          r.append(replace);
        }
        outageDetails(r,alt);
        d.append(r);
      }
    }
    target.append(d);
    if(choose)refresh();
  }
  function review(index){
    if(!result)return;
    const p=choice=result.plans[index];
    if(map)map.dispose();map=null;
    el("review").hidden=false;el("initial").hidden=true;
    const lines=[result.records+" 景候选",result.eligible_images+" 景可用于成图",result.eligible+" 个合格组合",result.unknown+" 景未知",
      result.truncated?"检索不完整，缺口不可视为无可用数据":"",result.same_region?"":"以下为检索时研究区的预览"];
    feedback(lines.filter(Boolean).join(" · "));
    const cards=el("options");cards.replaceChildren();
    result.plans.forEach((item,i)=>{
      const b=button("",()=>{if(!busy)review(i);});b.setAttribute("aria-pressed",String(i===index));
      b.append(node("strong",strategies[item.strategy]+" · "+pct(item.coverage)),node("span",statsText(item)));
      cards.append(b);
    });
    const layers=el("layers"),picker=el("dem-pair"),caption=el("dem-label");
    const combined=gapLayers(p).layers,back=el("dem-all"),versionMap=Symbol();
    picker.previewVersion=versionMap;
    const stereo=result.options.mode!=="single"&&p.groups.length>0;
    el("dem-switch").hidden=!stereo;
    picker.replaceChildren(new Option("联合覆盖 · "+p.groups.length+" 对",""));
    if(stereo)for(const group of p.groups)picker.add(new Option(group.scenes.join(" ＋ "),group.key));
    function draw(overlay,group){
      map?.dispose();
      map=makeMap(el("map"),layers,{layers:overlay,region:result.region,grid:result.grid,items:[]},[],
        group?["dem","gap"]:["existing","added","unknown","gap","fillable","exhausted"]);
      layers.append(button("定位研究区",()=>map.map.fit("region")));
      const slider=node("input");slider.type="range";slider.max=100;slider.value=85;slider.setAttribute("aria-label","图层不透明度");
      slider.oninput=()=>map.setOpacity(Number(slider.value)/100);layers.append(slider);
      back.hidden=!group;
      el("stats").hidden=el("reasons").hidden=!!group;
      caption.textContent=group?"单对预计 "+pct(group.coverage)+" · 剩余 "+pct(100-group.coverage)+" · 应用时保留整个方案":
        "联合预计 "+pct(p.coverage)+" · 已知缺口 "+pct(p.areas.gap)+" · 待核验 "+pct(p.areas.unknown);
    }
    draw(combined);
    let ticket=0;
    picker.onchange=async()=>{
      const version=++ticket,group=p.groups.find(g=>g.key===picker.value);
      if(!group){draw(combined);return;}
      caption.textContent="正在读取单对覆盖…";back.hidden=false;
      try{
        const overlay=await api(base+"/smart-pair-map","POST",{token:result.token,key:group.key});
        if(version===ticket&&picker.previewVersion===versionMap&&choice===p&&currentScope())draw(overlay,group);
      }catch(e){
        if(version===ticket&&picker.previewVersion===versionMap&&choice===p&&currentScope()){picker.value="";draw(combined);feedback(e.message,true);}
      }
    };
    back.onclick=()=>{picker.value="";picker.onchange();};
    const stats=el("stats");stats.replaceChildren();
    const label=(result.grid.repair?"补测区":"")+(result.precision?"预计达标":({texture:"纹理候选覆盖",signal:"对比度覆盖",mask:"有效像元覆盖"}[result.options.mask]||"预计覆盖"));
    for(const [name,value] of [["选中本地覆盖",p.areas.existing],[label,p.coverage],["可达上限¹",p.reachable],
      ["缺口",p.areas.gap],["未知",p.areas.unknown],["仅 NAC",p.areas.nac],["仅 ShadowCam",p.areas.shadowcam],["共有",p.areas.both]]){
      const box=node("div");box.append(node("span",name),node("strong",pct(value)));stats.append(box);
    }
    const notice=el("reasons");notice.replaceChildren();
    repairDetails(notice,result.grid.repair,result.options);
    notice.append(note("¹ 选用全部合格组合且不设下载预算时的覆盖率。"+result.label));
    if(p.gap){
      const limit=result.targets?.settings?.max_gap_m2;
      notice.append(note("预计最大连续缺口 "+targetsUI.area(p.gap.largest_gap_m2)+"（含未知与次数不足） · 排除未知后 "+targetsUI.area(p.gap.known_gap_m2)+
        (limit!=null?" · 上限 "+targetsUI.area(limit)+(p.gap.largest_gap_m2>limit?"，当前组合仍有超限区域":""):"")));
    }
    const causes={...result.reasons,...result.precision?.reasons};
    const diag=section("估算依据与未入选原因",!p.satisfied);
    diag.append(note("全部本地合格组合可覆盖 "+pct(p.local_potential)+"。月球等面积网格 · "+fmt(result.grid.sample_m," m")+" · "+p.locally_checked+" 景已在本地原始像元抽样。每个合格像对只计一次。"));
    if(p.workload){
      const mp=n=>n==null?"未知":fmt(n," MP");
      diag.append(note("去重输入 "+mp(p.workload.input_mpx)+" · 逐对立体 "+mp(p.workload.stereo_mpx)+"。按全幅像元比较处理规模，未计裁窗和算法差异。"+
        (p.workload.missing_dimensions?"另有 "+p.workload.missing_dimensions+" 景缺少尺寸。":"")));
      if(p.strategy==="stability")diag.append(note("按已有同名点连接与质量评分排序，并降低共用同一景的优先级。"));
      if(p.strategy==="quality")diag.append(note("优先质量与新增覆盖；精度模式还使用各对预计高程误差。"));
    }
    if(result.precision)diag.append(note(result.precision.caveat+" 分块约 "+fmt(result.precision.block_m," m")));
    if(result.options.rim_m>result.rim_searched)diag.append(note("外围范围超过当前检索窗口，建议点击“按外扩范围重新检索”。"));
    for(const [reason,n] of Object.entries(causes))diag.append(note(reason+" · "+n));
    notice.append(diag);
    if(result.unknown){
      notice.append(button("补分析全部候选",()=>analyze(false)));
    }
    supplements(notice,p);
    const cardsByScene=new Map(p.items.map(v=>[v.scene,v]));
    const table=el("picks");table.replaceChildren();
    if(p.groups.length){
      const d=section(result.options.mode==="single"?"逐景新增贡献":"立体组合及共同有效贡献",result.options.mode!=="single");
      for(const group of p.groups){
        const r=node("div",undefined,"sm-row");
        const where=button(group.scenes.join(" ＋ "),()=>window.effectiveUI.show(group.scenes.map(k=>cardsByScene.get(k).id)));
        const lines=["覆盖 "+pct(group.coverage),"新增达标 "+pct(group.gain),"独立贡献 "+pct(group.exclusive),group.angle!=null?"交会 "+fmt(group.angle,"°"):"",
          group.sigma_m!=null?"预计高程误差中位数 "+fmt(group.sigma_m," m"):"",group.visibility||"",group.shared?.length?"共用 "+group.shared.join("、")+"，误差可能相关":""];
        r.append(where,node("span",lines.filter(Boolean).join(" · ")),button(group.locked?"解除":"锁定",()=>pin("lock",group.key)),button("排除",()=>pin("exclude",group.key)));
        if(stereo)r.append(button("预览 DEM",()=>{
          picker.value=group.key;picker.onchange();el("dem-switch").scrollIntoView({block:"start"});
        }));
        d.append(r);
      }
      table.append(d);
    }
    alternatives(table,p,true);
    const list=section("逐景核对 · "+statsText(p),true);
    for(const item of p.items)list.append(sceneLine(item,true));
    table.append(list);
    const graph=p.bridges.measured;
    const outer=section("控制网 · "+p.bridges.with_controls.count+" 个实测分量 · "+p.bridges.possibilities.length+" 景桥接候选");
    outer.append(sourceLine(p.bridges.source));
    outer.append(note("实测 "+graph.edges+" 条连接 · 单点薄弱处 "+(graph.articulations.join("、")||"无")+" · 薄弱边 "+graph.weak_edges.length+" 条。未匹配影像按孤立节点计算。"));
    outer.append(note("计入桥接与锚定后实测分量 "+p.bridges.with_controls.count+" 个。仅有足迹重叠的连接仍需验证。"));
    for(const c of p.bridges.possibilities){
      const r=node("div",undefined,"sm-row");
      r.append(button(c.scene,()=>window.effectiveUI.show([c.id],false)),node("span",(c.confirmed?"已实测":"潜在连接")+" · "+c.components+
        " 组 · 外扩至少 "+fmt(c.required_m," m")+" · "+(c.local?"本地已有":size(c.bytes))+" · "+c.links.join("、")),
        button(c.locked?"解除锚定":"设为锚景",()=>pin("anchors",c.scene)),button("排除",()=>pin("exclude",c.scene)));
      outer.append(r);
    }
    el("bridges").replaceChildren(outer);
    const invalid=el("rejects");invalid.replaceChildren();
    const bad=Object.entries(result.rejected);
    if(bad.length){
      const d=section("本地未通过的影像 · "+bad.length+" 景");
      for(const [scene,rows] of bad)for(const v of rows)d.append(note(scene+" · "+v.path+" · "+v.reason));
      invalid.append(d);
    }
    el("results").scrollTop=0;
    el("summary").textContent=(!result.same_region||dirty?"预览方案":p.satisfied?"达到预计目标":p.count?"未达到目标":"没有匹配组合")+" · "+statsText(p);
    const full=reserveSummary(p);
    if(full.backups.length)el("summary").textContent="含 "+full.backups.length+" 对备用 · "+statsText(full);
    nextStep();
  }
  function sceneLine(item,editable){
    const r=node("div",undefined,"sm-row");
    const where=button(item.scene,()=>window.effectiveUI.show([item.id],false));
    where.title=item.local.path||item.product;
    const text=node("span",sensor(item.scene)+" · "+item.roles.join(" / ")+" · "+states[item.local.state]+
      (item.local.available?"":" · "+size(item.size))+" · 独立贡献 "+pct(item.exclusive)+" · "+item.local.reason);
    if(item.local.path)text.append(node("small",item.local.path));
    r.append(where,text);
    if(editable)r.append(button(items("lock").includes(item.scene)?"解锁":"锁定",()=>pin("lock",item.scene)),
                        button("排除",()=>pin("exclude",item.scene)));
    return r;
  }
  async function apply(){
    if(!choice?.count||!result?.same_region||busy||!currentScope())return;
    if(dirty||saving){feedback("请先保存任务，再按保存的范围复核方案。",true);return;}
    if(!choice.satisfied&&!confirm("这套方案未达到目标，仍要保留当前组合和缺口记录吗？"))return;
    const {backups,error}=reserveSummary(choice);
    if(error)return feedback(error,true);
    lock(true);feedback("正在复核本地文件，保存期间请保持窗口打开。");
    const stop=el("save-stop"),token=result.token,started=Date.now(),endpoint=base+"/smart-saving";
    let savingPlan=true,timer;
    function showProgress(job){
      if(!savingPlan||!currentScope()||job.token!==token)return;
      stop.hidden=false;
      stop.disabled=job.committing||job.stopping;
      const label=job.committing?"正在写入方案和清单，暂不能停止":job.stopping?"正在停止，等待当前请求结束":
        job.scene?(job.cached?"复用清单记录":"读取产品页")+" · 第 "+(job.completed+1)+" / "+job.total+" 景 · "+job.scene:"复核本地文件";
      const progress=label+" · 已用 "+Math.floor((Date.now()-started)/1000)+" 秒";
      feedback(progress);
      el("next").textContent=progress;
    }
    async function pollSave(){
      try{showProgress(await api(endpoint));}catch{/* 主请求返回最终保存状态 */}
      if(savingPlan)timer=setTimeout(pollSave,750);
    }
    stop.onclick=async()=>{
      stop.disabled=true;
      try{showProgress(await api(endpoint,"POST",{stop:token}));}
      catch(err){if(savingPlan){feedback(err.message,true);stop.disabled=false;}}
    };
    const finish=()=>{savingPlan=false;clearTimeout(timer);stop.hidden=true;stop.onclick=null;};
    timer=setTimeout(pollSave,350);
    try{
      const plan=await api(base+"/smart-apply","POST",{token,strategy:choice.strategy,backups});
      finish();
      if(!currentScope())return;
      await Promise.all([loadCatalog(),loadOnlinePage(),loadDownloadPreparation(plan.manifest_id)]);
      showSaved(plan);versions();
      window.dispatchEvent(new CustomEvent("effective-updated"));
    }catch(e){feedback(e.message,true);}
    finally{finish();lock(false);}
  }
  async function loadSaved(refresh=false,version="",manifest=null){
    if(busy||!currentScope())return;
    clear();lock(true);feedback("正在读取任务选片记录…");
    try{
      const data=await api("tasks/"+task+"/analysis/"+(version?"smart-history/"+version:"smart-plan"),refresh?"POST":"GET",refresh?{}:undefined);
      if(!currentScope())return;
      if(!data.items){feedback("本任务还没有应用过选片方案。");return;}
      if(manifest&&data.manifest_id!==manifest)throw Error("当前方案已更换，请刷新下载批次并核对最新组片。");
      if(data.search_id!==session){
        await loadOnlineHistory(data.search_id);
        if(!dlg.open||task!==current?.id)return;
        session=onlineSession;base=context=onlineBase();
        if(session!==data.search_id)throw Error("原检索已不可用，请重新检索。");
        sourceLabel();
      }
      if(refresh)await loadCatalog();
      showSaved(data);
    }catch(e){feedback(e.message,true);}
    finally{lock(false);}
  }
  function blocks(plan){
    const groups=[];
    if(plan.options.mode!=="single"){
      for(const group of plan.groups){
        const items=group.scenes.map(s=>plan.items.find(v=>v.scene===s));
        if(items.every(v=>v.local.available))groups.push({label:group.scenes.join(" ＋ "),kind:"dem",keys:group.scenes});
      }
    }else{
      const grouped=new Map();
      for(const item of plan.items){
        if(!item.local.available||!item.roles.some(role=>["主覆盖","补缺"].includes(role)))continue;
        const kind=item.local.level==="ortho"?"mosaic":"dom";
        const key=sensor(item.scene)+" · "+(item.local.unit||"影像")+" · "+(kind==="mosaic"?"正射镶嵌":"参考 DEM 正射");
        if(!grouped.has(key))grouped.set(key,{label:key,kind,keys:[]});
        grouped.get(key).keys.push(item.scene);
      }
      groups.push(...grouped.values());
    }
    return groups;
  }
  async function process(group){
    if(!group||busy)return;
    lock(true);
    try{
      const plan=await api(base+"/smart-plan","POST",{});
      if(!currentScope())return;
      if(!plan.items||plan.version!==saved?.version)throw Error("组片方案已变化，请重新打开已应用方案。");
      const inputs=group.keys.map(k=>plan.items.find(v=>v.scene===k)?.local);
      if(!inputs.every(v=>v?.available))throw Error("该组仍有未核实的影像，请在下载完成后复核。");
      await window.productionUI.useSelection(inputs.map(v=>v.id),group.kind);
      dlg.close();$("analysis-dialog").close();
    }catch(e){feedback(e.message,true);}
    finally{lock(false);}
  }
  function sourceLine(source){
    if(!source)return note("没有采用已有控制网，候选连接需要实测。");
    const label=note(`依据版本 ${source.version.slice(0,8)} · ${source.matched} 景输入一致 · 每对至少 ${source.min_pair} 个不同地物。`);
    label.append(button("打开此版本",()=>{if(!busy){dlg.close();window.controlUI.showVersion(source);}}));
    return label;
  }
  async function buildNetwork(){
    if(busy)return;
    lock(true);
    try{
      const plan=await api(base+"/smart-plan","POST",{});
      if(!currentScope())return;
      const use=plan.items.filter(x=>x.local.available&&x.local.id);
      if(use.length<2||use.length>64)throw Error("请确认本地可用的选片结果在 2–64 景之间。");
      const list=use.map(v=>v.scene),forced=new Set();
      function pair(a,b){
        const i=list.indexOf(a),j=list.indexOf(b);
        if(i>=0&&j>=0&&i!==j)forced.add([Math.min(i,j)+1,Math.max(i,j)+1].join("-"));
      }
      for(const group of [...plan.groups,...(plan.backups||[])])if(group.scenes.length===2)pair(...group.scenes);
      for(const bridge of plan.snapshot?.bridges?.possibilities||[])
        if(use.some(v=>v.scene===bridge.scene&&v.roles.some(r=>["桥接","锚定"].includes(r))))
          for(const k of bridge.links)pair(bridge.scene,k);
      dlg.close();window.controlUI.useInputs(use.map(v=>v.local.id),[...forced]);
    }catch(e){feedback(e.message,true);}
    finally{lock(false);}
  }
  function showSaved(plan){
    saved=plan;restore(plan.options,plan.snapshot?.grid?.repair?.target);
    el("initial").hidden=el("review").hidden=true;
    el("current").hidden=false;el("apply").hidden=true;el("cart").hidden=!plan.manifest_id;
    const d=el("current");
    const metric=plan.options.mode==="precision"?"预计达标":
      ({texture:"纹理候选覆盖",signal:"对比度覆盖",mask:"有效像元覆盖"}[plan.options.mask]||"预计覆盖");
    d.replaceChildren(node("h3",(plan.historical?"历史方案 ":"已保存方案 ")+(plan.version||"")+" · "+strategies[plan.strategy]+" · "+metric+" "+pct(plan.coverage)));
    repairDetails(d,plan.snapshot?.grid?.repair,plan.options);
    if(plan.options.mode!=="single"){
      d.append(note("主像对 "+plan.groups.length+" 对 · 备用 "+(plan.backups?.length||0)+" 对 · 去重后 "+plan.items.length+" 景 · 已关联 "+plan.input_ids.length+" 景"));
      if(plan.pending.length){
        d.append(note("待关联 "+plan.pending.join("、")));
        if(!plan.historical&&!plan.stale&&plan.manifest_id){
          const download=button("确认下载组片清单…",async()=>{
            if(busy||!currentScope()||saved!==plan)return;
            lock(true);
            try{
              await loadDownloadPreparation(plan.manifest_id);
              if(!currentScope())return;
              if(downloadManifest?.id!==plan.manifest_id||$("transfer-open").disabled)
                throw Error("原组片清单未就绪，请刷新后核对清单。");
              $("transfer-open").click();
              if($("transfer-dialog").open){dlg.close();$("analysis-dialog").close();}
            }catch(e){feedback(e.message,true);}
            finally{lock(false);}
          });
          download.classList.add("primary");download.id="sm-download-pairs";d.append(download);
        }
      }
      if(!plan.historical&&!plan.stale&&!plan.pending.length){
        if(plan.items.length<=64&&plan.groups.length+(plan.backups?.length||0)<=128){
          const prepare=button("批量准备相机（"+plan.items.length+" 景）",()=>process({keys:plan.items.map(i=>i.scene),kind:"camera"}));
          prepare.classList.add("primary");prepare.id="sm-prepare-network";
          d.append(prepare,note("定标与相机初始化完成后，在「运行与成果」登记并带入控制网。联合平差后选择「多像对 DEM」。"));
        }else d.append(note("单次控制网最多 64 景，批量 DEM 最多 128 对。请按区域拆分方案。"));
      }
    }else d.append(note("保留 "+plan.items.length+" 景的引用和 "+plan.groups.length+" 组关系，不会自动下载或运行。下载并登记后，点击下方复核。"));
    if(plan.backups?.length){
      const backups=section("已保留备用像对 · "+plan.backups.length+" 对",true);
      backups.id="sm-saved-backups";
      backups.append(note("选用同版相机后，多像对 DEM 自动载入匹配的完整方案。备用不计入主方案的覆盖估算。"));
      for(const b of plan.backups){
        const list=b.scenes.map(k=>plan.items.find(i=>i.scene===k));
        const row=node("div",undefined,"sm-row");
        row.append(button(b.scenes.join(" ＋ "),()=>window.effectiveUI.show(list.map(i=>i.id),false)),
          note("主对 "+b.primary+" 失败"+(b.below?"或 DEM 有值比例低于 "+b.below+"%":"")+" 时启用 · "+
            (list.every(i=>i.local.available)?"本地齐备":"等待输入")+(b.shared.length?" · 共用 "+b.shared.join("、"):"")));
        outageDetails(row,b);
        backups.append(row);
      }
      d.append(backups);
    }
    if(plan.targets)d.append(note("选片时生产目标 v"+plan.targets.version+
       (plan.targets.version!==targetsUI.saved()?.version?" · 当前任务目标已更改，建议重新计算":"")));
    const editable=!plan.stale&&!plan.historical;
    if(editable)d.append(button("复核本地与新下载影像",()=>loadSaved(true)));
    const grid=editable?blocks(plan):[];
    if(editable&&plan.input_ids.length>=2&&plan.input_ids.length<=64)
      d.append(button("带入控制网（"+plan.input_ids.length+" 景）",buildNetwork));
    const snap=plan.snapshot;
    if(snap?.bridges?.source)d.append(sourceLine(snap.bridges.source));
    if(snap){
      const view=section("保存时的覆盖图与缺口 · "+pct(snap.areas.gap)+" 缺口 · "+pct(snap.areas.unknown)+" 未知");
      const visual=node("div",undefined,"sm-visual"),target=node("div",undefined,"ef-map"),layers=node("div",undefined,"sm-saved-layers");
      visual.append(target,layers);view.append(visual,note(snap.label));
      view.append(note("预计可达 "+pct(snap.reachable)+" · "+fmt(snap.grid.sample_m," m")+" 采样 · "+snap.locally_checked+" 景为本地像元抽样。显示保存时的分析，后续变更请重新计算。"));
      if(snap.areas.fillable!=null)view.append(note(gapText(snap.areas)));
      const locator=node("div");view.append(locator);
      if(snap.precision)view.append(note(snap.precision.caveat));
      view.ontoggle=()=>{
        if(view.open&&saved===plan){
          if(map)map.dispose();
          map=makeMap(target,layers,{...gapLayers(snap),items:[]},[],["existing","added","gap","unknown","fillable","exhausted"]);
          locator.replaceChildren();gapLocator(locator,snap,target);
        }
      };
      d.append(view);
    }
    alternatives(d,plan,editable);
    const use=group=>{
      const b=button(group.label+"（"+group.keys.length+" 景）",()=>process(group));
      b.dataset.process="1";return b;
    };
    lastInputs=grid;
    if(plan.options.mode!=="single"){
      for(const group of plan.groups){
        const line=node("div",undefined,"sm-row");
        const found=grid.find(g=>g.keys.join("+")===group.key);
        line.append(button(group.scenes.join(" ＋ "),()=>window.effectiveUI.show(group.scenes.map(s=>plan.items.find(i=>i.scene===s).id),false)),
          note("覆盖 "+pct(group.coverage)+" · 交会角 "+fmt(group.angle,"°")+(group.shared?.length?" · 共用 "+group.shared.join("、"):"")));
        if(found){const b=use(found);b.textContent="载入此对";line.append(b);}else if(editable)line.append(note("等待输入"));
        d.append(line);
      }
    }else for(const group of grid)d.append(use(group));
    for(const item of plan.items)d.append(sceneLine(item,false));
    el("process").hidden=plan.stale||!grid.length||grid.length>1||!!plan.backups?.length;
    el("cart").classList.toggle("primary",!!plan.pending.length&&!plan.stale&&!plan.historical);
    el("process").classList.toggle("primary",!plan.pending.length&&!plan.stale&&!plan.historical);
    el("results").scrollTop=0;
    feedback(plan.stale?"研究区已改变，请重新计算方案。":plan.historical?"历史版本只读，沿用此方案请重新计算并应用。":"已应用选片方案 · 已关联 "+plan.input_ids.length+" 景 · 待补 "+plan.pending.length+" 景",plan.stale);
    el("summary").textContent="方案 "+plan.items.length+" 景 · 已关联 "+plan.input_ids.length+" 景 · "+
      (!plan.pending.length?"已全部关联，请检查处理输入":(plan.manifest_files?"清单 "+plan.manifest_files+" 个文件 · ":"")+"待补 "+plan.pending.length+" 景，补齐后再处理")+
      "。当前检索勾选 "+(onlinePage?.selected_count||0)+" 景，与方案分开统计。";
  }
  async function analyze(local){
    try{
      await window.effectiveUI.start(el("only").checked?"selected":"all",[],local,local);
      feedback("已提交分析，可关闭本窗口查看进度。");
    }catch(e){feedback(e.message,true);}
  }
  window.addEventListener("mask-progress",e=>{if(dlg.open&&!busy)feedback(e.detail);});
  window.addEventListener("effective-updated",event=>{
    if(event.detail?.checked&&(!event.detail.changed||!el("only").checked))return;
    if(dlg.open&&!busy&&result&&!saved)dirtyOptions();
  });
  $("smart-open").onclick=$("smart-list").onclick=()=>open();
  $("prod-smart").onclick=()=>open("single",true);
  el("mode").onchange=mode;
  form.oninput=dirtyOptions;form.onsubmit=run;
  dlg.oncancel=e=>{if(busy){e.preventDefault();feedback("正在操作，请先停止计算或等待保存完成。");}};
  $("smart-close").onclick=()=>{if(!busy)dlg.close();else feedback("正在操作，请先停止计算或等待保存完成。");};dlg.onclose=()=>{watchId++;clear();};
  el("stop").onclick=async()=>{
    if(!activeJob){feedback("正在获取任务编号，请稍候。");return;}
    try{await api(base+"/smart","POST",{stop:activeJob});}catch(e){feedback(e.message,true);}
  };
  el("analyze").onclick=()=>analyze(false);el("local").onclick=()=>analyze(true);
  el("apply").onclick=apply;el("process").onclick=()=>process(lastInputs[0]);
  $("smart-saved").onclick=()=>loadSaved(false);
  el("cart").onclick=async()=>{
    if(!saved)return;
    const id=saved.manifest_id;
    await loadDownloadPreparation(id);
    if(!currentScope()||downloadManifest?.id!==id)return feedback("原组片清单未就绪，请刷新后核对清单。",true);
    dlg.close();$("analysis-dialog").close();window.workbenchView.show("manifest-panel");
  };
  el("expand").onclick=()=>{
    if(!session||busy)return;
    const rim=el("rim").valueAsNumber;
    if(!Number.isFinite(rim)||rim<0||rim>100000){feedback("外扩范围应为 0 至 100000 米",true);return;}
    fillOnlineCriteria({...onlinePage.criteria,query_bounds:undefined,use_region:true,rim_m:rim});
    dlg.close();$("analysis-dialog").close();window.workbenchView.show("online-search-panel");submitOnlineSearch().catch(fail);
  };
  function resumeStereo(manifest){
    if(!current||busy)return;
    open("stereo");
    return loadSaved(true,"",manifest);
  }
  window.selectionUI={open,resumeStereo,autoPairs,completePairs,goalsChanged:dirtyOptions,repair,queueStatus,outageDetails};
})();
