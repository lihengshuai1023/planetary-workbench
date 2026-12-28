"use strict";
(() => {
  const el=name=>$("sm-"+name),dlg=$("smart-dialog"),form=$("smart-form");
  const {makeMap,fmt}=window.effectiveUI;
  const pct=n=>fmt(n,"%"), size=n=>!Number.isFinite(n)?"未知":n>=1e9?fmt(n/1e9," GB"):fmt(n/1e6," MB");
  const strategies={manual:"手动组合",local:"本地优先",fewest:"少用影像",volume:"少下载数据量",compute:"减少处理像元",quality:"质量优先",stability:"优先稳定性与连通"};
  const strategyLabel=(key,kind)=>key==="quality"&&kind==="precision"?"优先质量与预计精度":strategies[key];
  const states={ready:"可直接使用",preprocess:"需预处理",download:"待下载",invalid:"本地未通过",label:"只补配套标签"};
  const sensor=s=>s.endsWith("S")?"ShadowCam":"NAC";
  let task,session,base,context,result,choice,map,saved,busy=false,watchId=0,activeJob,lastInputs=[];
  const pending=new Map(),reserves=new WeakMap();
  let partition=null;
  const selectedPartition=()=>el("use-partition").checked?partition:null;
  let scope=null,inheritedFilters={},restoreCriteria=null,pairFilters=null;
  let verifying=null,stopRequested=false,roundNote="";
  const currentScope=()=>task===current?.id&&session===onlineSession&&dlg.open;
  const refining=()=>el("policy").value==="refine";
  const {recommended,keys:pairKeys}=window.pairConditions,limits=window.pairConditions.mount("sm");
  const searchPreferences=new Map();
  let hasSavedPlan=false;
  function syncSavedPlan(available=hasSavedPlan){
    hasSavedPlan=available;
    $("prod-smart").hidden=!hasSavedPlan||$("prod-mode").value==="mosaic";
  }
  let direct=null,historyTicket=0,networkTicket=0;
  el("relation").replaceChildren(...Array.from($("online-relation").options).map(o=>o.cloneNode(true)));
  const scalar={geo:"min_coverage",effective:"min_effective","scene-rate":"min_scene_rate",resolution:"max_resolution",
    light0:"min_light",light1:"max_light",emission:"max_emission"};
  const bindingKey=v=>v==="none"?"none":v?v.run_id+"/"+v.version:"";
  function restore(opts,repairTitle){
    form.reset();
    direct=null;
    pairFilters=null;
    inheritedFilters={};
    setFocus(opts.repair,repairTitle);
    setPartition(opts.partition_scope);
    const key=bindingKey(opts.control);
    if(key&&![...el("network").options].some(o=>o.value===key))
      el("network").append(new Option("原控制网 · "+key.slice(-8),key));
    el("network").value=key;
    for(const key of ["mode","mask","variant","visibility","target","repeat","relation","compare"])
      if(opts[key]!=null)el(key).value=opts[key];
    if(opts.batch_settings){
      const {policy,size,rounds}=opts.batch_settings;
      el("policy").value=policy;
      el("batch").value=size;
      el("rounds").value=rounds;
    }
    el("rim").value=opts.rim_m||0;el("text").value=opts.q||"";
    el("only").checked=opts.selected;el("auto").checked=opts.auto_bridge;
    el("budget").value=opts.budget==null?"":opts.budget/1e6;
    for(const [field,key] of Object.entries(scalar))el(field).value=opts[key]??"";
    for(const [field,key] of Object.entries({lock:"locked",anchors:"anchors",exclude:"excluded"}))
      el(field).value=(opts[key]||[]).join(", ");
    limits.write(opts.filters||{});
    for(const key of ["spacing","rmse","disparity","pose","sampling"])
      if(opts.precision?.[key]!=null)el(key).value=opts.precision[key];
    el("lola").checked=!!opts.precision?.allow_lola;mode();
  }
  async function networks(){
    const owner=task,scene=session,ticket=++networkTicket;
    try{
      const runs=await api("tasks/"+owner+"/control/runs");
      if(ticket!==networkTicket||owner!==task||scene!==session||!currentScope())return;
      const select=el("network"),key=select.value;
      select.replaceChildren(new Option("自动选择一个匹配版本",""),new Option("不使用已有控制网","none"));
      for(const run of runs)for(const v of run.versions){
        select.append(new Option(new Date(v.created_at).toLocaleString("zh-CN")+" · "+run.inputs.length+" 景 · "+
          v.summary.points+" 点 · "+v.id.slice(0,8),run.id+"/"+v.id));
      }
      if(key&&![...select.options].some(o=>o.value===key))select.append(new Option("原版本不可用",key));
      select.value=key;
    }catch(e){if(ticket===networkTicket&&currentScope())feedback("控制网历史暂时不可用 · "+e.message,true);}
  }
  function syncVersion(){
    const box=el("history");
    box.value=saved?.version?String(saved.version):"";
  }
  async function versions(){
    const owner=task,ticket=++historyTicket;
    try{
      const rows=await api("tasks/"+owner+"/analysis/smart-history");
      if(ticket!==historyTicket||owner!==task||!currentScope())return;
      const box=el("history");
      const placeholder=new Option("选片历史","");
      placeholder.disabled=true;
      box.replaceChildren(placeholder);
      for(const r of rows){
        const name={single:"DOM",stereo:"立体",precision:"精度"}[r.mode];
        box.append(new Option("方案 "+r.version+" · "+name+" · "+r.count+" 景 · "+pct(r.coverage),r.version));
      }
      syncVersion();
      box.hidden=rows.length<2;box.disabled=busy;
      if(rows.length||saved)syncSavedPlan(true);
      $("smart-saved").hidden=!hasSavedPlan;
    }catch(e){
      if(ticket!==historyTicket||!currentScope())return;
      $("smart-saved").hidden=false;
      feedback("读取选片历史失败 · "+e.message,true);
    }
  }
  el("history").onchange=()=>{if(el("history").value)loadSaved(false,el("history").value);else syncVersion();};
  function feedback(text,bad=false){
    el("feedback").textContent=text;
    el("feedback").classList.toggle("ef-error",bad);
    if(bad)el("results").scrollTop=0;
    if(busy)el("next").textContent=text||"正在处理…";
  }
  function summarizeSettings(){
    const field=(id,parts)=>{
      el(id).textContent=parts.filter(Boolean).join(" · ");
    };
    const length=(key,title)=>activeItems(key).length?title+" "+activeItems(key).length:"";
    el("lock-hint").hidden=el("mode").value!=="single"||
      ![...items("lock"),...items("exclude")].some(key=>key.includes("+"));
    field("limit-summary",[el("batch").value+" 景 × "+el("rounds").value+" 批",
      refining()?"质量择优":strategyLabel(el("compare").value,el("mode").value)]);
    limits.refresh();
    const quality=Object.keys(scalar).filter(k=>el(k).value!=="").length;
    field("scene-summary",[el("text").value&&"编号",el("relation").value!=="all"&&el("relation").selectedOptions[0]?.textContent,
      quality&&quality+" 项门槛",el("visibility").value!=="available"&&el("visibility").selectedOptions[0]?.textContent]);
    field("lock-summary",[length("lock","锁定"),length("exclude","排除")]);
    field("control-summary",[+el("rim").value&&el("rim").value+" m",el("auto").checked&&"自动桥接",
      el("network").value&&(el("network").value==="none"?"不使用已有网":"指定版本"),length("anchors","锚定")]);
  }
  const missingPair=()=>!scope&&onlinePage?.total_loaded===1&&el("mode").value!=="single";
  // 已保存的任务范围和本次检索快照都可供初筛，未保存的新范围仍可预览。
  const missingArea=()=>!!session&&!current?.region&&!onlinePage?.effective_key;
  el("alternative").onclick=()=>{
    if(busy||!session)return;
    if(missingPair()){
      const kind=el("mode");
      kind.value="single";
      kind.dispatchEvent(new Event("input",{bubbles:true}));
      kind.dispatchEvent(new Event("change",{bubbles:true}));
    }else if(el("only").checked)el("only").click();
    if(!el("alternative").hidden)el("alternative").focus();
    else el("run").focus();
  };
  // 始终把前置条件和可执行操作放在同一处，避免把覆盖达标误读成已应用。
  // 初次进入时把唯一的初筛按钮放在说明下方，出结果后放回参数栏。
  function arrangeActions(){
    const first=!el("initial").hidden&&!busy;
    const run=el("run"),slot=first?el("first-run"):form.querySelector(".sm-submit");
    if(run.parentElement!==slot)slot.append(run);
    const extra=el("other"),destination=first?el("initial"):form.querySelector(".smart-config");
    if(extra.parentElement!==destination){
      extra.open=false;
      destination.append(extra);
    }
    const kind=el("mode").value;
    const needArea=first&&missingArea();
    const needPair=first&&!!session&&!needArea&&missingPair();
    el("guide").hidden=kind==="single";
    const expand=first&&!!session&&!scope&&el("only").checked&&onlinePage?.selected_count<(kind==="single"?1:2)&&onlinePage?.total_loaded>0;
    $("smart-layout").classList.toggle("needs-pair",needPair);
    $("smart-layout").classList.toggle("needs-region",needArea);
    run.hidden=el("intro-note").hidden=extra.hidden=needArea||needPair||expand;
    run.disabled=busy||!session||run.hidden;
    el("alternative").hidden=needArea||!run.hidden;
    el("alternative").textContent=needPair?"改选正射影像":"使用本次检索全部 "+(onlinePage?.total_loaded||0)+" 景";
    el("objective").textContent=needArea?"先确定要覆盖的范围":needPair?"再找一景覆盖同一区域的影像":expand?"当前勾选不足，换个范围试试":kind==="single"?"找出能覆盖研究区的正射影像":kind==="precision"?
      "按精度要求比较高程方案":"推荐一组立体像对";
    el("explain").textContent=needArea?"智能选片要按研究区计算覆盖率和缺口。当前勾选会保留。"+(el("manual").hidden?"":"只想比较两景的重叠和交会角，可直接切到「手动配对」。"):
      needPair?"要制作高程模型，请放宽编号或日期限制，寻找另一观测角度的影像。只需要正射影像时，可以切换本次选片目标，任务类型保持不变。":
      expand?"可以补选影像，也可以从本次检索的全部影像中筛选。切换范围会保留原勾选。":
      kind==="single"?"按已有成像范围组合影像，比较覆盖缺口和新增下载量。":
      kind==="precision"?"先核对左侧格距和误差依据，未提供的测量值保留为待核验。":
      "按像对计算覆盖。两景都要看清同一地物，拍摄角度也要合适。"+(el("manual").hidden?"":"想逐对比较，可切到「手动配对」。");
    el("schedule-summary").textContent=[
      el("policy").value==="refine"?"质量择优":"快速达标",
      el("batch").value+" × "+el("rounds").value,
      el("variant").value==="calibrated"?"CDR":"EDR",
      el("budget").value!==""?el("budget").value+" MB":""
    ].filter(Boolean).join(" · ");
  }
  function focusCondition(key){
    const field=el(key),group=field.closest("details");
    if(group)group.open=true;
    field.scrollIntoView({block:"center"});field.focus();
  }
  function sceneProblem(){
    if(el("light0").valueAsNumber>el("light1").valueAsNumber)
      return ["light1","入射角下限不能大于上限。请核对两个数值。"];
    if(!session||selectedPartition()||onlinePage?.spatial_review?.study_area_m2)return;
    const area=el("geo").value!=="",relation=["intersects","touches","disjoint"].includes(el("relation").value);
    if(onlinePage?.criteria?.use_region===false&&(area||relation))
      return [relation?"relation":"geo","本次检索没有研究区快照。请取消轮廓关系和几何覆盖限制，或按研究区重新检索。"];
    if(area&&onlinePage?.criteria?.use_region)
      return ["geo","本次检索缺少几何覆盖率。请先在检索页复核覆盖，或清空几何覆盖门槛。"];
  }
  // 地图和入选明细在同一滚动区。用原来的阶段栏往返，不重复渲染名单。
  function reviewTarget(){
    return !busy&&!saved&&choice?.count&&!el("review").hidden?el("picks").querySelector("[data-picked]"):null;
  }
  function nearPicks(target){
    const box=el("results");
    return box.scrollTop>0&&target.getBoundingClientRect().top<box.getBoundingClientRect().bottom-56;
  }
  function jumpLabel(){
    const jump=el("jump");
    if(jump.hidden)return;
    const target=reviewTarget();
    if(!target)return;
    const label=nearPicks(target)?"返回覆盖图":target.dataset.picked;
    if(jump.textContent!==label)jump.textContent=label;
  }
  el("results").addEventListener("scroll",jumpLabel,{passive:true});
  el("jump").onclick=()=>{
    const target=reviewTarget(),box=el("results");
    if(!target)return;
    if(nearPicks(target)){
      box.scrollTop=0;
      el("jump").focus({preventScroll:true});
    }else{
      target.open=true;
      box.scrollTop+=target.getBoundingClientRect().top-box.getBoundingClientRect().top-10;
      target.querySelector("summary").focus({preventScroll:true});
    }
    jumpLabel();
  };
  function nextStep(){
    arrangeActions();
    el("actions").hidden=false;
    el("stage").hidden=!!reviewTarget();
    el("jump").hidden=!el("stage").hidden;
    jumpLabel();
    sourceLabel();
    summarizeSettings();
    const fix=el("fix"),apply=el("apply"),hint=el("next"),region=el("region");
    const selected=onlinePage?.selected_count||0;
    const previewOnly=!!session&&!saved&&(dirty||(result?!result.same_region:onlinePage?.effective_current===false));
    const advance=el("advance");
    advance.hidden=true;
    apply.classList.add("primary");
    const stage=choice?(choice.count?"核对方案":"尚无方案"):"初筛候选";
    el("stage").textContent=busy?"处理中":saved?.historical?"历史只读":saved?"准备处理":previewOnly||!current?.region?"核对范围":stage;
    el("run").textContent=saved?.strategy==="manual"?"锁定组合并智能补缺":previewOnly?"计算预览":saved?"按此条件重新计算":result?"重新计算":"用已有信息初筛";
    el("analyze").disabled=el("local").disabled=busy||!session||el("run").hidden||previewOnly||!current?.region||!$("has-region").checked;
    const refine=refining(),cap=+el("batch").value*+el("rounds").value;
    el("compare-field").hidden=refine;
    el("policy-note").textContent=(refine?
      "优先补缺口。达标后继续比较质量、本地复用、下载成本和可替代的像对，同时保留本地优先方案。":
      "优先补缺口。达到预计目标就暂停，需要时可再比较一批。")+
      "连续两批无改善或到达上限会暂停。本轮最多 "+cap+" 景。";
    el("analyze").textContent=(refine?"分批择优":"按目标核验")+" · 最多 "+cap+" 景";
    el("local").textContent=el("only").checked?"仅复核勾选的本地影像":"仅复核本地";
    el("checked").textContent="（"+selected+" 景）";
    el("conditions").disabled=busy||!session||!onlinePage?.total_loaded;
    el("all").disabled=el("conditions").disabled||selected===onlinePage?.total_loaded;
    const guide=(text,label,fn,inspect=false)=>{
      hint.textContent=text;
      hint.classList.toggle("warning",!!label);
      fix.hidden=!label;fix.textContent=label||"";fix.onclick=fn||null;
      el("run").classList.toggle("primary",!label&&advance.hidden&&!choice?.count&&!saved);
      region.hidden=!inspect;
      apply.hidden=true;apply.disabled=true;
    };
    if(busy)return guide(el("feedback").textContent||"正在处理，请稍候…");
    if(saved&&el("current").hidden===false){
      if(saved.stale)return guide("研究区已改变，原方案只供核对。请按当前范围选片。","核对研究区",inspectRegion);
      if(saved.historical)return guide("这是历史版本。要沿用这些条件，请重新计算。","重新计算",()=>form.requestSubmit());
      if(el("retry-files"))return guide("部分影像还没有确定下载产品。可单独重试异常景，已保存的清单和下载批次保留。","定位异常项",()=>el("retry-files").focus());
      if(saved.pending.length&&saved.download_budget?.requires_confirmation)
        return guide("整套方案"+(saved.download_budget.over_bytes?"已超预算":"仍有大小未核实")+"。请核对含标签的总额，再决定是否下载。","核对预算",()=>el("cost").scrollIntoView({block:"center"}));
      if(saved.manifests?.length>1&&saved.pending.length)return guide("已按景拆成 "+saved.manifests.length+" 份清单。逐份核对待关联影像和下载状态，完成后复核本地。","查看分份清单",()=>el("parts").scrollIntoView({block:"start"}));
      if(saved.options.mode!=="single"){
        if(el("current").querySelector("[data-production-group]:not(:disabled)"))
          return guide("可先准备已到位的组。按组登记相机并平差，再到「多像对 DEM」核对组号和备用对。");
        if(saved.pending.length&&el("current").querySelector("#sm-prepare-network"))
          return guide("主对和连接景已齐。可先准备相机，也可先补备用景。带入处理时请确认是否使用备用对。");
      }
      if(saved.options.mode!=="single"&&saved.manifest_id&&saved.pending.length)
        return guide("打开方案清单，核对目录和缺项后确认下载。完成后登记影像，再点「复核本地与新下载影像」。");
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
    if(result?!result.same_region:onlinePage?.effective_current===false){
      el("summary").textContent="重新检索会沿用预览参数，原勾选保留在历史检索中。";
      return guide("研究区已变化，旧范围仅供预览。核验前请重新检索。","按已保存区域重新检索",searchAgain,true);
    }
    if(missingPair()){
      el("run").disabled=el("analyze").disabled=el("local").disabled=true;
      el("stage").textContent="补充影像";
      return guide("本次检索只有 1 景，立体配对需要两次不同观测。","调整检索条件",adjustSearch);
    }
    if(el("only").checked&&!selected)
      return guide("当前只分析已勾选的影像，但还没有勾选。请按条件选择，或取消「仅已勾选影像」。","按条件选择",selectCandidates);
    if(el("only").checked&&selected<2&&el("mode").value!=="single")
      return guide("仅勾选 1 景，立体配对至少需要两次不同观测。请补选，或取消「仅已勾选影像」。","补选影像",selectCandidates);
    const problem=sceneProblem();
    if(problem){
      el("run").disabled=el("analyze").disabled=true;
      return guide(problem[1],"检查单景条件",()=>focusCondition(problem[0]));
    }
    if(result&&!choice)return guide("条件或有效区已变化。请重新计算，再应用新方案。");
    if(!choice){
      guide("");
      el("actions").hidden=true;
      return;
    }
    const verify=result.verification,more=verify?.batch>0&&result.same_region;
    if(more){
      const n=Math.min(verify.batch,+el("batch").value);
      const retry=verify.retry_only;
      advance.hidden=false;
      advance.textContent=retry?"重试一批":refine?"继续择优":choice.satisfied?"再比较一批":"核验下一批";
      advance.title="下一批最多 "+n+" 景，缺少本地数据时按需读取官方预览。"+
        (retry||!refine?"只核验这一批并更新方案。":"本轮最多 "+cap+" 景，可随时暂停。");
      advance.classList.toggle("primary",!choice.satisfied);
      apply.classList.toggle("primary",!!choice.satisfied);
      if(!choice.satisfied)el("stage").textContent="补核影像";
    }
    const target="预计 "+pct(choice.coverage)+" / 目标 "+pct(result.options.target);
    const nextBatch=more?(verify.retry_only?"剩余候选缺少所需数据，请核对原因后重试。":
      "还有 "+verify.count+" 景可核验。优先核验能补缺的候选，每批后重算。"):"";
    if(!choice.count){
      if(result.records===2&&result.exclusion?.key==="different_sensors"){
        const reason=window.pairConditions.explain(result.exclusion,result.options.filters);
        if(onlinePage?.total_loaded===2)return guide(reason,"调整检索条件",adjustSearch);
        if(el("only").checked&&selected===2&&onlinePage?.total_loaded>2)
          return guide(reason+"扩大范围会保留原勾选。","取消仅勾选限制",()=>{
            if(el("only").checked)el("only").click();
            el("run").focus();
          });
        return guide(reason,"调整影像范围",selectCandidates);
      }
      if(result.source_issues?.length&&result.options.mode!=="single"&&result.records<2)
        return guide(result.source_issues.join("。")+"。请补选另一次观测。","补选影像",selectCandidates);
      if(result.options.visibility==="required"&&result.reasons?.["遮挡或通视待核验"])
        return guide("当前要求已核验通视。请先做地形遮挡分析，或核对通视要求。","检查地形要求",()=>focusCondition("visibility"));
      if(more)return guide("尚无可用组合。"+nextBatch);
      if(result.budget_blocked||verify?.over_budget){
        const reason=result.budget_blocked?(result.options.budget===0?
          "新增预算为 0 MB，只能用本地文件。现有材料不足以组成方案。":
          "所有合格组合都超出新增预算，或缺少文件大小。"):
          "有 "+verify.over_budget+" 景单独入选就超预算或大小未知。";
        if(el("budget").readOnly)return guide(reason,"调整验收指标",()=>el("targets").click());
        return guide(reason,"调整预算",()=>{
          el("schedule").open=true;
          el("budget").scrollIntoView({block:"center"});el("budget").focus();
        });
      }
      if(verify?.unlocated&&verify.unlocated===result.unknown)
        return guide("剩余 "+verify.unlocated+" 景缺可靠足迹，先在在线检索补齐足迹，再重新计算。","前往在线检索",()=>leave("online-search-panel"));
      if(result.options.mode!=="single"&&!result.eligible&&result.eligible_images>=2){
        if(result.exclusion){
          const reason=window.pairConditions.explain(result.exclusion,result.options.filters);
          if(pairKeys.includes(result.exclusion.key))
            return guide(reason,"调整像对条件",()=>limits.focus(result.exclusion.key));
          return guide(reason,"调整影像范围",selectCandidates);
        }
        const cause=result.reasons?.["两景有效区不相交"]?"请先核对两景是否有共同的成像区域。":
          "先检查交会角、重叠率和共同有效覆盖。";
        return guide("没有合格像对。"+cause,"调整像对条件",()=>limits.focus());
      }
      return guide("当前条件下没有可选组合。请放宽成像、像对或预算条件，再重新计算。","调整条件",()=>{el("target").scrollIntoView({block:"center"});el("target").focus();});
    }
    const full=reserveSummary(choice);
    if(full.error)return guide(full.error,"调整备用",()=>{const d=el("reserves");d.open=true;d.scrollIntoView({block:"start"});});
    apply.textContent=full.downloads?"保存方案并加入下载清单":"应用本地方案";
    apply.title=full.downloads?"清单每份最多 1,000 个文件，超出时自动拆分。异常景单独重试。":"";
    guide(target+"。"+(choice.satisfied?(more?"可继续比较备选。":""):
      nextBatch||"仍有缺口，可调整条件或保留部分方案。")+
      (full.downloads?"保存后不会自动下载。":"应用后可载入处理。"));
    apply.hidden=false;apply.disabled=false;
  }
  function leave(section){
    dlg.close();$("analysis-dialog").close();window.workbenchView.show(section);
  }
  function adjustSearch(){
    leave("online-search-panel");
    window.searchWorkspace.open("query");
    $("online-text").focus();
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
    restore({...opts,selected:false,partition_scope:null});
    feedback("已按保存范围重新检索。旧勾选留在原记录，当前使用新范围的候选。可先按条件选择，或直接按目标分批核验。");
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
    el("manual").disabled=value||!session;
    el("stop").hidden=!value||!stoppable;el("stop").disabled=false;
    el("process").disabled=el("cart").disabled=value;
    if(!value){mode();window.targetsUI?.syncSelection();}
    nextStep();
  }
  function mode(){
    const kind=el("mode").value;
    el("repeat-label").textContent=kind==="single"?"最低覆盖景数":"最低覆盖对数";
    el("repeat").title=kind==="single"?"同一位置至少由几景影像覆盖":"同一位置至少由几对合格像对覆盖。两景合成一对，只算 1 次。";
    el("compare").querySelector('[value="quality"]').textContent=strategyLabel("quality",kind);
    el("stereo").hidden=kind==="single";el("precision").hidden=kind!=="precision";
    if(kind==="precision")el("mask").value="texture";
    sourceLabel();
    el("mask").disabled=busy||kind==="precision";
    el("run").disabled=busy||!session;
    el("analyze").disabled=el("local").disabled=busy||!session;
    if(el("stereo").hidden)el("stereo").disabled=true;else el("stereo").disabled=false;
    el("precision").disabled=el("precision").hidden;
  }
  function clear(){
    if(map)map.dispose();map=null;
    choice=result=saved=null;roundNote="";
    syncVersion();
    el("review").hidden=el("current").hidden=true;el("initial").hidden=false;
    el("cart").hidden=el("process").hidden=true;el("apply").disabled=true;el("apply").hidden=false;
    el("summary").textContent="不会自动下载或启动生产";
    feedback("");
  }
  function repairDetails(parent,repair,opts,outlook){
    if(!repair)return;
    const ids=repair.previous||[],single=opts.mode==="single";
    const head="局部补选"+(repair.target?" · "+repair.target:"");
    if(outlook){
      const q=outlook;
      parent.append(node("strong",head+" · 预计覆盖 "+fmt(q.covered)+" / "+fmt(q.total)+" 个目标原格"));
      parent.append(note("其中仅靠入选本地组合 "+fmt(q.local)+" 格，加入待下载影像再增 "+fmt(q.added)+" 格。"+
        "可另选组合 "+fmt(q.recoverable)+" 格，现有条件不足 "+fmt(q.insufficient)+" 格，证据不足 "+fmt(q.unknown)+" 格，未映射 "+fmt(q.unmapped)+" 格。"));
      const d=section("原格估算与修复依据",!!repair.causes?.length);
      if(repair.terrain)d.append(note((single?"当前单景方案只能补影像。若需立体测高，请切换为像对。":"")+
        "这是正射受阻位置。实际地形支撑还需补齐插值邻域和边界，重做正射后才可核实恢复量。"));
      if(repair.causes?.length){
        for(const c of repair.causes.slice(0,4))d.append(note(c.title+" · "+fmt(c.pixels)+" 格。"+c.action+"。"));
        d.append(note("按所选目标格统计，多个原因可重叠。"));
      }
      d.append(note("每个原格中心映射到一个选片格，达到所需次数时只计一次。选片仍按等面积覆盖率判断，原格预计覆盖不保证填补空洞或修复已有异常。"));
      if(q.enumerated)d.append(note("按当前主选条件和预算比对了 "+fmt(q.enumerated)+" 个组合，下载按不同影像计。未另计自动桥接或备用。"));
      if(opts.repair){
        const {run,hash,step,window:bounds}=opts.repair;
        d.append(note("原版 "+run.slice(0,8)+" · "+step+" · 列 "+bounds[0]+"，行 "+bounds[1]+"，"+bounds[2]+" × "+bounds[3]+" 格"));
        d.append(button("回查原成果",async()=>{
          if(busy||task!==current?.id)return;
          const id=current.id;dlg.close();
          try{
            const previous=await window.productionUI.showRun(run);
            if(current?.id!==id)return;
            if(previous?.id!==run||previous.hash!==hash)throw Error("原成果已更改，请从运行记录重新选择。");
            await window.resultView.show(previous,step+"/product");
          }catch(e){if(current?.id===id)fail(e);}
        }));
      }
      parent.append(d);
    }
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
  function setPartition(value,selected=!!value){
    partition=value||null;
    el("partition").hidden=!partition;
    el("use-partition").checked=selected;
    if(partition){
      const ids=partition.tile_ids;
      el("partition-name").textContent="仅按所选 "+ids.length+" 块 · "+ids.slice(0,3).join("、")+(ids.length>3?" 等":"");
      el("partition-name").title=ids.join("、");
    }
  }
  function forPartition(value){
    if(!current||busy||!value)return;
    open();
    setPartition(value);
    nextStep();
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
    sourceLabel();
    el("focus").scrollIntoView({block:"nearest"});
  }
  function repair(ref,kind,title){
    if(!current)return;
    const item={ref:{avoid:true,...ref},kind,title};
    pending.set(current.id,item);queueStatus();begin(item);
  }
  el("remove").onclick=()=>{setFocus();pending.delete(current.id);queueStatus();dirtyOptions();};
  function sourceLabel(){
    const label=$("smart-source"),goal=window.targetsUI?.saved();
    label.title=goal?"生产与验收指标 v"+goal.version+" 已锁定覆盖率，请在「生产与验收指标」中修改。":"";
    if(!onlinePage){label.textContent="请打开检索记录";return;}
    const parts=[el("only").checked?"仅从已勾选 "+onlinePage.selected_count+" 景中选择":
      "从全部 "+onlinePage.total_loaded+" 景筛选",el("mask").selectedOptions[0].textContent];
    if(selectedPartition())parts.unshift("所选 "+partition.tile_ids.length+" 块");
    if(pairFilters||goal||direct){
      const target=el("target");
      parts.push((target.value&&target.validity.valid?"目标 "+target.value+"%":"请填写有效目标")+
        (goal?"（生产与验收指标 v"+goal.version+" · 已锁定）":""));
    }
    if(goal?.settings?.repeat_basis==="disjoint"&&el("mode").value!=="single")
      parts.push("至少 "+goal.settings.repeat+" 对互不共景");
    if((pairFilters||direct)&&el("mode").value!=="single"){
      const active=pairKeys.filter(k=>el(k).value!=="");
      const same=values=>active.length===Object.keys(values).length&&active.every(k=>values[k]===el(k).valueAsNumber);
      if(direct&&same(recommended))parts.push("推荐门槛：重叠 ≥20%，交会角 10–60°，分辨率比 ≤3");
      else parts.push(active.length?(pairFilters&&same(pairFilters)?"沿用 ":"当前 ")+active.length+" 项像对条件":"像对门槛不限");
    }
    label.textContent=parts.join(" · ");
  }
  for(const id of ["only","mask"])el(id).addEventListener("change",sourceLabel);
  function directLimits(){
    // 只有两景时先检查唯一可能的组合。显式设过的 0 或空值优先于推荐值。
    const singlePair=(el("only").checked?onlinePage?.selected_count:onlinePage?.total_loaded)===2;
    limits.write(direct.filters??(singlePair?{}:recommended));
  }
  function rememberLimits(){
    if(direct&&pairKeys.every(k=>el(k).validity.valid))
      direct.filters=Object.fromEntries(pairKeys.map(k=>[k,el(k).value]));
  }
  // 只记本次检索手动改过的条件。自动带入的列表条件、局部范围和历史方案仍按入口加载。
  const editable=new Set(["text","relation",...Object.keys(scalar),"repeat","policy","variant","budget",
    "batch","rounds","compare","spacing","rmse","disparity","pose","sampling","lola",
    "visibility","rim","network","auto","anchors","lock","exclude"]);
  function rememberInput({target}){
    if(!direct)return;
    if(target===el("mask"))direct.masks[el("mode").value]=target.value;
    if(target===el("target")&&!target.readOnly&&target.validity.valid)direct.target=target.value;
    if(target.closest("#sm-pair-fields"))rememberLimits();
    const key=target.id.slice(3);
    if(!editable.has(key)||target.readOnly||target.disabled||!target.validity.valid)return;
    const value=target.type==="checkbox"?target.checked:target.value;
    if(value===inheritedFilters[key])delete direct.edits[key];
    else direct.edits[key]=value;
  }
  function restoreEdits(){
    for(const [key,value] of Object.entries(direct.edits)){
      const field=el(key);
      if(key==="network"&&value&&![...field.options].some(o=>o.value===value))
        field.append(new Option("正在核对原控制网",value));
      if(field.type==="checkbox")field.checked=value;
      else field.value=value;
    }
  }
  form.addEventListener("input",rememberInput);
  form.addEventListener("change",rememberInput);
  // 只带入已应用的列表条件。切换范围时，不覆盖用户在选片页另行编辑的条件。
  function inheritListFilters(first=false,only=direct&&el("only").checked){
    const applied=onlinePage?.filters||(onlinePage?.filterKey?JSON.parse(onlinePage.filterKey):{});
    const fields={text:"q",relation:"relation",geo:"min_coverage",effective:"min_effective","scene-rate":"min_scene_rate"};
    for(const [field,name] of Object.entries(fields)){
      if(!first&&el(field).value!==inheritedFilters[field])continue;
      el(field).value=(!only?applied[name]:null)??(field==="relation"?"all":"");
      inheritedFilters[field]=el(field).value;
    }
    if(direct&&!only&&(onlinePage?.unknownReturn||applied.effective_status&&applied.effective_status!=="all"||Object.keys(applied.conditions||{}).length))
      feedback("按整次检索和左侧单景条件选片，不限于当前列表的分析状态、临时未知或高级条件。可先勾选所需影像。");
  }
  el("only").addEventListener("change",()=>{
    if(!direct)return;
    direct.only=el("only").checked;
    directLimits();
    if(!result)feedback("");
    inheritListFilters();
    nextStep();
  });
  function open(kind=null,previous=false,focus=null,title="",pairEntry=false){
    if(!current||busy)return;
    // 原生 close 事件是异步的，连续切换入口时要在填入新条件之前恢复。
    restoreCriteria?.();
    pairFilters=null;
    task=current.id;session=onlineSession;base=onlineBase();
    direct=null;
    if(!kind){
      if(!searchPreferences.has(base))searchPreferences.set(base,{masks:{},edits:{}});
      direct=searchPreferences.get(base);
      kind=direct.mode||(current.goal==="stereo_dem"?"stereo":"single");
    }
    // 只在进入时判断上一层。手动配对也可能是从当前窗口打开的子窗口。
    el("manual").hidden=$("analysis-dialog").open;
    $("smart-close").textContent=el("manual").hidden?"返回手动配对":"返回";
    if(!dlg.open)dlg.showModal();
    clear();
    limits.resetView();
    form.querySelector(".smart-config").scrollTop=0;
    el("results").scrollTop=0;
    if(context!==base||direct){
      form.reset();context=base;
      el("network").replaceChildren(new Option("自动选择一个匹配版本",""),new Option("不使用已有控制网","none"));
      el("rim").value=onlinePage?.criteria?.rim_m||0;
      el("anchors").value=el("lock").value=el("exclude").value="";
    }
    if(pairEntry)keepCriteria();
    setFocus(focus,title);
    setPartition(direct&&!focus?window.partitionUI?.productionScope():null,false);
    el("history").hidden=$("smart-saved").hidden=true;versions();networks();
    el("mode").value=kind;
    const autoOnly=onlinePage?.selected_count>=2;
    el("only").checked=direct?direct.only??autoOnly:kind==="stereo"&&$("an-selected").checked;
    inheritListFilters(true);
    if(direct){
      if(direct.only==null&&direct.lastDefault!=null&&direct.lastDefault!==autoOnly)
        feedback((autoOnly?"已勾选至少 2 景，默认仅使用勾选影像。":"勾选不足 2 景，默认从整次检索筛选。")+el("feedback").textContent);
      direct.lastDefault=autoOnly;
      el("target").value=direct.target??el("target").defaultValue;
      el("mask").value=direct.masks[kind]??(kind==="single"?"mask":"texture");
      restoreEdits();
      directLimits();
    }else{
      limits.write(recommended);
      if(kind==="stereo")el("mask").value=$("an-quality").value;
    }
    lock(false);
    if(previous)loadSaved();
  }
  // 从组合或下载批次进入时，退出后恢复普通选片的约束和锁定项。
  function keepCriteria(){
    const sessionAtOpen=onlineSession;
    const prior=Array.from(form.querySelectorAll("input,select"),field=>{
      const key=field.type==="checkbox"?"checked":"value";
      return [field,key,field[key]];
    });
    restoreCriteria=()=>{
      restoreCriteria=null;
      if(sessionAtOpen!==onlineSession)return;
      for(const [field,key,value] of prior)field[key]=value;
    };
  }
  function openCombination(plan){
    if(busy||!current||plan.task_id!==current.id||plan.search_id!==onlineSession)return;
    open("stereo");
    keepCriteria();
    showSaved(plan);
    lock(false);
  }
  function fromPairs(body,mask,target,{start=false,keys=[]}={}){
    if(!current||busy||body.source!=="online"||body.search_id!==onlineSession)return;
    open("stereo",false,null,"",true);
    // 普通入口、自动组片和补缺都以像对窗口为准，返回时保留之前的独立方案。
    const overrides={mask,target,repeat:1,budget:"",compare:"fewest",policy:"quick",visibility:"available",
      text:"",relation:"all",geo:"",effective:"","scene-rate":"",resolution:"",emission:"",
      light0:"",light1:"",lock:keys.join(","),exclude:"",anchors:"",network:"",rim:onlinePage?.criteria?.rim_m||0};
    for(const [key,value] of Object.entries(overrides))el(key).value=value;
    limits.write(body.filters);
    pairFilters={...body.filters};
    inheritedFilters={};
    el("only").checked=body.selected;
    el("auto").checked=false;
    window.targetsUI?.syncSelection();
    nextStep();
    if(start){startBatches();return;}
    feedback((keys.length?"已锁定 "+keys.length+" 对，可按当前条件补缺。":"沿用像对门槛，未锁定手动组合。")+
      (body.effective_status&&body.effective_status!=="all"?"不限制列表的共同有效状态。":"")+
      "点击「"+el("run").textContent+"」查看候选。");
  }
  el("recommend").onclick=()=>{
    limits.write(recommended,true);
    rememberLimits();
    dirtyOptions();
  };
  el("clear-pairs").onclick=()=>{limits.write({});rememberLimits();dirtyOptions();};
  function items(field){
    // 检索表和导出文件展示的是产品号。EDR/CDR 共享景号，保留 NAC 左右机标记。
    const scene=id=>id.replace(/^(?:LUNA_(?:LROC_PDS_NAC_EDRCDR|SHADOWCAM_PDS):)?(M\d{9,10}[LRS])[EC]?$/,"$1");
    return el(field).value.trim().toUpperCase().replace(/\s*[＋+]\s*/g,"+")
      .split(/[\s,，、]+/).filter(Boolean).map(key=>key.split("+").map(scene).join("+"));
  }
  function activeItems(field){
    const keys=items(field);
    return field!=="anchors"&&el("mode").value==="single"?keys.filter(key=>!key.includes("+")):keys;
  }
  function option(){
    const opts={mode:el("mode").value,compare:refining()?"quality":el("compare").value,target:el("target").valueAsNumber,repeat:el("repeat").valueAsNumber,
      batch_settings:{policy:el("policy").value,size:+el("batch").value,rounds:+el("rounds").value},
      mask:el("mask").value,variant:el("variant").value,selected:el("only").checked,visibility:el("visibility").value,
      locked:activeItems("lock"),excluded:activeItems("exclude"),anchors:items("anchors"),auto_bridge:el("auto").checked,
      rim_m:el("rim").valueAsNumber||0,q:el("text").value,relation:el("relation").value||"all",filters:{}};
    if(selectedPartition())opts.partition_scope=partition;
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
    if(opts.mode!=="single"){
      opts.explicit_filters=true;
      for(const key of pairKeys)if(el(key).value!=="")opts.filters[key]=el(key).valueAsNumber;
    }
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
    el("review").hidden=true;el("initial").hidden=false;
    feedback(result?(result.same_region?"":"当前是旧范围的结果，已隐藏旧覆盖图。"):"选片条件已改变，请按新条件重新计算。");
    choice=null;
    if(saved){saved=null;syncVersion();el("cart").hidden=true;el("current").hidden=true;el("initial").hidden=false;}
    el("summary").textContent="";
    nextStep();
  }
  function discardProposal(){
    if(direct&&el("only").checked)direct.only=true;
    clear();
    feedback("检索勾选已变化，旧推荐已失效。保留了选片参数，请核对候选范围后重新初筛。",true);
    nextStep();
  }
  function selectionChanged(page){
    if(!currentScope()||busy||page?.id!==session||saved)return false;
    if(result?.selection_key&&page.selection_key!==result.selection_key){
      discardProposal();
      return true;
    }
    nextStep();
    return false;
  }
  async function staleSelection(error){
    if(!currentScope()||!error.message?.includes("检索勾选已变化"))return false;
    discardProposal();
    try{await loadOnlinePage();}
    catch(e){feedback("旧推荐已失效，请刷新勾选后再试。"+e.message,true);}
    return true;
  }
  function useCandidates(report){
    if(!report||!currentScope())return;
    el("only").checked=true;
    inheritListFilters(false,true);
    if(direct){
      direct.only=true;
      directLimits();
    }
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
    pinMany(field,[key]);
  }
  function pinMany(field,keys){
    const selected=new Set(items(field));
    const remove=keys.every(key=>selected.has(key));
    for(const key of keys)if(remove)selected.delete(key);else selected.add(key);
    el(field).value=[...selected].join(", ");
    for(const other of ["lock","anchors","exclude"])if(field!==other)
      el(other).value=items(other).filter(k=>!keys.includes(k)).join(", ");
    for(const key of ["lock","anchors","exclude"])rememberInput({target:el(key)});
    dirtyOptions();
    el(field).closest("details").open=true;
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
  function startBatches(){
    if(!form.reportValidity())return;
    if(dirty||saving||onlinePage?.effective_current===false||!current?.region){nextStep();return;}
    const once=choice&&(!refining()||result?.verification?.retry_only);
    return run(null,once?1:+el("rounds").value);
  }
  async function calculate(opts){
    activeJob=null;
    const ticket=++watchId;
    setTimeout(()=>watch(ticket),150);
    try{return await api(base+"/smart","POST",opts);}
    finally{watchId++;activeJob=null;}
  }
  function batchPreview(data,p){
    map?.dispose();map=null;
    el("running").hidden=false;
    el("baseline").textContent=(p.count?strategyLabel(p.strategy,data.options.mode)+" · "+statsText(p):"尚未选出符合条件的组合")+
      " · 证据不足 "+pct(p.areas.unknown);
    const keys=["existing","added","gap","unknown","fillable","exhausted"];
    const layers=Object.fromEntries(Object.entries(gapLayers(p).layers).filter(([key])=>keys.includes(key)));
    map=makeMap(el("live-map"),el("live-layers"),{grid:data.grid,region:data.region,layers},[],keys);
  }
  // 用组合覆盖面积加权，分数只在同一组条件下比较。备用对不计入主覆盖。
  function merit(p){
    let weight=0,score=0;
    for(const g of p.groups){
      weight+=g.coverage;
      score+=g.coverage*g.quality;
    }
    const backups=(p.alternatives||[]).filter(row=>row.alternatives.some(a=>
      a.within_budget&&!a.shared.length&&a.replace_percent>=99.999999)).length;
    return {score:weight?Math.round(score/weight*100)/100:null,backups};
  }
  function comparison(p){
    const {score,backups}=merit(p);
    return score==null?"尚无评分":"加权评分 "+fmt(score)+(p.pairs?" · "+backups+"/"+p.pairs+" 对有不共用影像的备用对":"");
  }
  function improvement(a,b,refine){
    const gains=[];
    if(b.satisfied&&!a.satisfied)gains.push("达到目标");
    if(b.coverage>a.coverage)gains.push("覆盖提高");
    else if(b.progress_coverage>a.progress_coverage)gains.push("多重覆盖增加");
    if(b.gap?.largest_gap_m2<a.gap?.largest_gap_m2)gains.push("最大缺口缩小");
    if(!refine||a.satisfied&&!b.satisfied||a.coverage>b.coverage&&!b.satisfied)return gains;
    const before=merit(a),after=merit(b);
    if(after.score!=null&&(before.score==null||after.score>before.score))gains.push("评分提高");
    if(after.backups>before.backups)gains.push("可替代主对增加");
    if(b.count&&b.downloads<a.downloads)gains.push("少下载 "+(a.downloads-b.downloads)+" 景");
    else if(b.count&&!b.unknown_sizes&&!a.unknown_sizes&&b.bytes<a.bytes)gains.push("下载量减少");
    return gains;
  }
  async function run(evt,rounds=0){
    evt?.preventDefault();
    if(busy||!currentScope()||!session)return;
    if(missingArea()||missingPair()||sceneProblem()){nextStep();return;}
    if(el("only").checked&&onlinePage?.selected_count<(el("mode").value==="single"?1:2)){selectCandidates();return;}
    const opts=option(),limit=+el("batch").value;
    if(onlinePage?.selection_key)opts.selection_key=onlinePage.selection_key;
    const prior=rounds&&choice?result:null,compareMore=!!prior&&choice.satisfied;
    const retry=prior?.verification?.retry_only;
    const refine=refining(),preferred=choice?.strategy||(refine?"quality":null);
    stopRequested=false;
    clear();el("initial").hidden=true;
    lock(true,true);feedback("正在用目录和已有核验结果初筛，不读取远程影像…");
    el("results").scrollTop=0;
    el("stop").textContent=rounds?"暂停核验":"停止";
    el("feedback").hidden=true;
    let data,done=0,flat=0,lastIssue="";
    const pick=r=>r.plans.find(p=>p.strategy===preferred)||r.plans[0];
    try{
      data=prior||await calculate(opts);
      for(let round=1;round<=rounds&&currentScope()&&!stopRequested;round++){
        const dataBefore=data,v=data.verification,previous=pick(data);
        if(!data.same_region||dirty||saving)break;
        if(previous.satisfied&&!compareMore&&!refine){roundNote="已达到预计目标，已暂停核验。";break;}
        if(!v?.batch){roundNote+="当前条件下没有更多可自动核验的候选。";break;}
        if(v.retry_only&&!retry){roundNote+="剩余候选缺少所需数据，已暂停。可核对来源后重试。";break;}
        el("stage").textContent="第 "+round+" / "+rounds+" 批";
        const before=pct(previous.coverage)+" / 目标 "+pct(data.options.target);
        el("summary").textContent="本批开始前预计覆盖 "+before+" · 还有 "+v.count+" 景可核验";
        el("progress").value=0;
        batchPreview(data,previous);
        const job=await window.effectiveUI.verify({scope:"smart",token:data.token,limit},info=>{
          verifying=info.id;
          el("progress").max=info.total||1;el("progress").value=info.completed;
          if(stopRequested&&info.running)window.effectiveUI.stop(info.id).catch(fail);
          feedback((stopRequested?"正在暂停":info.stage)+" · 本批 "+info.completed+" / "+(info.total||Math.min(limit,v.batch))+" 景"+
            (info.product?" · "+info.product:"")+" · 全区已查 "+info.known+" 景"+
            (info.partial?" · 部分分块已查 "+info.partial+" 景":"")+" · 缺少依据 "+info.unknown+" 景 · 失败 "+info.failed+" 景");
        });
        verifying=null;
        if(!currentScope())return;
        done+=job.completed;
        if(job.last_failure)lastIssue="最近未取得结果 · "+job.last_failure;
        feedback("已处理 "+done+" 景，正在重新计算预计覆盖和备选方案…");
        data=await calculate(opts);
        const updated=pick(data);
        const delta=updated.coverage-previous.coverage;
        const gains=improvement(previous,updated,refine);
        if(refine){
          const other=previous.strategy==="local"?1:0;
          if(!gains.length&&improvement(dataBefore.plans[other],data.plans[other],true).length)
            gains.push(strategyLabel(data.plans[other].strategy,data.options.mode)+"方案改善");
        }
        flat=gains.length?0:flat+1;
        roundNote="本轮已处理 "+done+" 景 · 本批覆盖变化 "+(delta>0?"+":"")+fmt(delta)+" 个百分点。";
        if(refine)roundNote+=(gains.length?gains.join("、"):"连续 "+flat+" 批无改善")+"。";
        if(job.stopped||stopRequested||job.error){roundNote+=job.error||"已暂停，保留已完成结果。";break;}
        if(updated.satisfied&&!refine){roundNote+="已达到预计目标，已暂停核验。";break;}
        if(!job.known&&!(opts.partition_scope&&job.partial)){roundNote+="本批未取得有效区，已暂停，请核对来源。";break;}
        if(flat>=2){roundNote+=(refine?"已暂停择优。":"连续两批覆盖未改善，已暂停。")+"可调整条件或继续比较。";break;}
        if(round===rounds)roundNote+="已达本轮上限，未自动继续。";
      }
      if(!currentScope())return;
      if(prior&&done&&pick(prior).count){
        const from=pick(prior),to=pick(data);
        const before=new Set(from.items.map(v=>v.scene));
        const added=to.items.filter(v=>!before.has(v.scene)).length;
        const removed=before.size+added-to.count;
        const changed=added||removed?"新选 "+added+" 景，移出 "+removed+" 景":"入选影像未变";
        roundNote+="\n"+strategyLabel(to.strategy,data.options.mode)+"与上轮相比 · "+changed+" · 预计覆盖 "+pct(from.coverage)+" → "+pct(to.coverage)+
          " · 需下载 "+from.downloads+" → "+to.downloads+" 景";
      }
      if(lastIssue)roundNote+="\n"+lastIssue;
      if(data.selection_key&&onlinePage?.selection_key!==data.selection_key){discardProposal();return;}
      result=data;review(data.plans.indexOf(pick(data)));
    }catch(e){
      if(currentScope()&&!await staleSelection(e)){
        map?.dispose();map=null;
        feedback(e.message,true);el("initial").hidden=false;
        el("summary").textContent="已完成的核验会保留，可用已有信息重新初筛。";
      }
    }finally{
      el("running").hidden=true;el("feedback").hidden=false;
      verifying=null;watchId++;lock(false);
    }
  }
  function exchangeDetails(parent,change){
    if(!change)return;
    const swap=node("details");
    if(change.limit===0){
      parent.append(note("当前组合与格网较大，单次换组已超过试算预算。保留全体候选的初选和去重结果。可缩小选块范围再比较替换方案。"));
      return;
    }
    swap.append(node("summary","组合微调 · 检查 "+change.checked+" 种换法 · "+(change.rounds?"已调整 "+change.rounds+" 轮":"保留初选")));
    if(change.rounds){
      const cost=i=>size(change.bytes[i])+(change.unknown[i]?" ＋ "+change.unknown[i]+" 景未知":"");
      swap.append(note("预计覆盖 "+change.coverage.map(pct).join(" → ")+" · 新增下载 "+change.downloads.join(" → ")+" 景 · 预计下载量 "+cost(0)+" → "+cost(1)),
        note("移出 "+(change.removed.join("、")||"无")+"。加入 "+(change.added.join("、")||"无")+"。"));
    }
    swap.append(note((change.bounded?"大方案按新增成本和质量挑选候选，逐项试换。":"每次最多换出、换入各两项。")+"按不同影像及已查到的配套标签估算，锁定项保留，锚定景与后续桥接另计。仅比较有限候选。"));
    parent.append(swap);
  }
  function statsText(p){
    const pending=p.pending_labels??p.items?.filter(i=>i.local?.label_bytes===null).length;
    return p.count+" 景"+(p.pairs?" · "+p.pairs+(p.backups?.length?" 组主对":" 对"):"")+" · 新增 "+p.downloads+" 景 · 约 "+size(p.bytes)+
           (p.unknown_sizes?" ＋ "+p.unknown_sizes+" 景大小未知":"")+(pending?" · "+pending+" 景标签待核":"");
  }
  function gapLayers(data){
    if(!data.layers.fillable)return data;
    const {gap,...layers}=data.layers;
    return {...data,layers};
  }
  // 保留当前着色的图例，将默认未叠加的来源和次数图层收在一起。
  function groupOptionalLayers(layers){
    const rows=[...layers.querySelectorAll(".ef-toggle")].filter(row=>!row.querySelector("input").checked);
    if(!rows.length)return;
    const more=section("更多图层"),title=more.querySelector("summary");
    more.className="sm-extra-layers";
    more.append(...rows);
    more.onchange=()=>{
      const n=more.querySelectorAll("input:checked").length;
      title.textContent=n?"更多图层 · 已开 "+n+" 项":"更多图层";
    };
    layers.append(more);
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
          rememberInput({target:el("lock")});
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
    let downloads=p.downloads,bytes=p.bytes,unknown=p.unknown_sizes,error="",parts=1;
    let pending_labels=p.items.filter(i=>i.local?.label_bytes===null).length;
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
          if(item.local.label_bytes===null)pending_labels++;
          if(item.size==null)unknown++;else bytes+=item.size;
        }
      }
      if(backups.length>128)error="每份方案最多保留 128 对备用，请减少备用或分区。";
      else if(p.groups.length+backups.length>128||main.size+extra.size>64){
        // Preview the same groups the saved plan will offer. Do not send
        // client-supplied scene identities as part of the backup request.
        const preview={groups:p.groups,items:[...p.items,...[...extra].map(s=>p.reserve_items[s])],
          backups:[...selected.values()].map(({primary,alt})=>({primary,scenes:alt.scenes}))};
        try{parts=window.pairBatchUI.batches(preview).length;}
        catch(e){error=e.message;}
      }
      if(budget!=null&&(unknown||bytes>budget))error=unknown?"备用加入后含未知大小，请先核实大小或调整预算。":"加入备用会超出下载预算，请减少备用或调整预算。";
    }
    return {count:p.count+extra.size,pairs:p.pairs,backups,extra,downloads,bytes,unknown_sizes:unknown,pending_labels,error,parts};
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
      summary.textContent="已保留 "+full.backups.length+" 对备用 · 含备用共 "+statsText(full)+
        (full.error?" · "+full.error:full.parts>1?" · 将拆为 "+full.parts+" 个生产组，主备同组":"");
      local.replaceChildren();
      for(const scene of full.extra){
        const v=p.reserve_items[scene];
        local.append(note(scene+" · "+states[v.local.state]+(v.local.available?"":" · "+size(v.size))+
          (v.local.label_bytes===null?" · 标签待核":"")+" · "+v.local.reason));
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
            for(const key of ["lock","exclude"])rememberInput({target:el(key)});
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
    const paired=result.options.mode!=="single";
    const lines=[!paired&&result.eligible?result.eligible+" 景可选":"",
      result.truncated?"检索不完整，缺口不可视为无可用数据":"",
      result.geometry_reused?"已复用像对几何并复核有效区":""];
    feedback([roundNote,lines.filter(Boolean).join(" · ")].filter(Boolean).join("\n"));
    const countBoxes=node("div","","sm-counts"),e=result.evidence||{},v=result.verification;
    function count(title,reason){
      const box=node("details");
      box.append(node("summary",title),node("p",reason,"muted"));
      countBoxes.append(box);
    }
    count((onlinePage.unknownReturn?"临时查看未知 ":"结果列表 ")+onlinePage.matched+" 景",onlinePage.unknownReturn?
      "这里只统计原门槛排除的未知影像。选片范围仍由左侧选片条件决定。":
      "按当前列表的筛选条件跨页统计。门槛排除的未知影像仍可能在初筛范围内。");
    const skipped=Object.entries(result.source_exclusions||{}).map(([reason,n])=>reason+" "+n+" 条");
    count("选片候选 "+result.records+" 景",(result.options.selected?"从跨页勾选":"从本次检索全部影像")+
      "出发，应用选片条件并按观测去重。"+(skipped.length?"未纳入的记录按首个原因计数，"+skipped.join("、")+"。":""));
    count("其中 "+(e.known||0)+" 景有依据","已有当前要求的成像数据。其中 "+result.eligible_images+" 景满足单景成像条件，最终入选还要考虑组合、覆盖和预算。");
    const checks=[e.missing_mask&&"缺少所需成像数据 "+e.missing_mask+" 景",e.missing_rate&&"缺整景成像率 "+e.missing_rate+" 景"];
    const schedule=v?[v.count&&"其中 "+v.count+" 景可安排核验",v.outside&&"区外或未过几何门槛 "+v.outside,
      v.unlocated&&"缺可靠足迹 "+v.unlocated,v.over_budget&&"超预算或大小未知 "+v.over_budget,
      v.unscheduled&&"暂无可用组合 "+v.unscheduled].filter(Boolean):[];
    count(result.unknown+" 景待核验",result.unknown?
      checks.filter(Boolean).join("、")+"。保留足迹用于安排核验，未核验部分不计入有效覆盖。"+
      (result.options.repeat>1?"按抽样缺口优先核验能补足 "+result.options.repeat+" 次"+
        (result.options.repeat_basis==="disjoint"?"无共景像对":"有效")+"覆盖的候选。":"")+
      (schedule.length?"按调度状态分组，"+schedule.join(" · ")+"。":"")+
      (v?.retry?"可安排核验中有 "+v.retry+" 景需重试。":""):"候选的成像信息已核对。");
    if(e.peripheral)count(e.peripheral+" 景外围候选","不符合成图轮廓关系，仅保留为外围连接候选。");
    if(paired){
      const quality={texture:"可匹配纹理候选",signal:"局部对比度",mask:"有效像元"}[result.options.mask];
      count("合格 "+result.eligible+" 对 · 本方案选用 "+p.pairs+" 对",
        "手动配对按列表条件计数。智能选片要求观测几何可用，且两景在同一片区域内都有"+quality+"。"+
        (result.options.mode==="precision"?"这里还要满足精度要求。":"")+
        "本方案按覆盖目标、选片策略和预算从合格像对中选取。同一景可以参与多对。");
    }
    el("feedback").prepend(countBoxes);
    const cards=el("options");cards.replaceChildren();
    cards.hidden=!result.plans.some(plan=>plan.count);
    // 只有实际影像和组合都相同才收起第二策略。仅覆盖数字相等并不足以合并。
    const signature=plan=>JSON.stringify([
      plan.items.map(x=>x.scene).sort(),plan.groups.map(x=>x.key).sort(),plan.coverage,
      plan.downloads,plan.bytes,plan.unknown_sizes
    ]);
    const same=result.plans.length===2&&p.count>0&&signature(result.plans[0])===signature(result.plans[1]);
    const fold=same&&(!refining()||comparison(result.plans[0])===comparison(result.plans[1]));
    cards.classList.toggle("same-picks",fold);
    const choices=fold?section("两种策略选片相同 · 当前"+strategyLabel(p.strategy,result.options.mode)+
      (refining()?" · "+comparison(p):"")+(result.same_region&&!dirty?"":" · "+statsText(p))+" · 查看另一策略"):cards;
    if(fold)cards.append(choices);
    result.plans.forEach((item,i)=>{
      const b=button("",()=>{if(!busy)review(i);});b.setAttribute("aria-pressed",String(i===index));
      b.append(node("strong",strategyLabel(item.strategy,result.options.mode)+" · "+pct(item.coverage)),node("span",statsText(item)));
      if(refining())b.append(node("span",comparison(item)));
      choices.append(b);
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
      groupOptionalLayers(layers);
      layers.append(button("定位研究区",()=>map.map.fit("region")));
      const slider=node("input");slider.type="range";slider.max=100;slider.value=85;slider.setAttribute("aria-label","图层不透明度");
      slider.oninput=()=>map.setOpacity(Number(slider.value)/100);layers.append(slider);
      back.hidden=!group;
      el("stats").hidden=el("reasons").hidden=!!group;
      caption.textContent=group?"单对预计 "+pct(group.coverage)+" · 剩余 "+pct(100-group.coverage)+" · 应用时保留整个方案":
      "联合预计 "+pct(p.coverage)+" · 已知缺口 "+pct(p.areas.gap)+" · 证据不足 "+pct(p.areas.unknown);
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
    const stats=el("metrics");stats.replaceChildren();
    el("stats").open=false;
    el("stats-title").textContent="覆盖明细 · "+(stereo?"本地像对覆盖 ":"已选本地覆盖 ")+pct(p.areas.existing)+
      " · 不限预算可达 "+pct(p.reachable);
    const label=(result.grid.repair?"补测区":result.options.partition_scope?"所选分区":"")+(result.precision?"预计达标":({texture:"纹理候选覆盖",signal:"对比度覆盖",mask:"有效像元覆盖"}[result.options.mask]||"预计覆盖"));
    for(const [name,value] of [["选中本地覆盖",p.areas.existing],[label,p.coverage],["不限预算可达¹",p.reachable],
      ["已知缺口",p.areas.gap],["证据不足",p.areas.unknown],["仅 NAC",p.areas.nac],["仅 ShadowCam",p.areas.shadowcam],["共有",p.areas.both]]){
      const box=node("div");box.append(node("span",name),node("strong",pct(value)));stats.append(box);
    }
    const notice=el("reasons");notice.replaceChildren();
    repairDetails(notice,result.grid.repair,result.options,p.repair_outlook);
    const needsOriginals=stereo&&p.items.some(i=>!i.local.available&&["ortho","asp_ortho","geometry"].includes(i.effective?.product_kind));
    const basis="本地正射或粗投影可核验覆盖，立体处理还需要原片和相机数据。";
    if(needsOriginals)notice.append(note("为什么还要下载？"+basis));
    el("reach-note").textContent=(stereo&&!needsOriginals?basis:"")+
      "¹ 按已核验的合格候选估算，不限制新增预算。实际方案的覆盖还要看预算与最终入选影像。";
    if(result.label)notice.append(note(result.label));
    if(p.gap){
      const limit=result.targets?.settings?.max_gap_m2;
      const {largest_gap_m2:largest,known_gap_m2:known}=p.gap;
      const gapSize=n=>targetsUI.area(limit==null&&n>=100&&n<1e6?Math.round(n):n);
      const detail=largest!==known?"（含未知与次数不足） · 排除未知后 "+gapSize(known):"";
      notice.append(note("预计最大连续缺口 "+gapSize(largest)+detail+
        (limit!=null?" · 上限 "+targetsUI.area(limit)+(p.gap.largest_gap_m2>limit?"，当前组合仍有超限区域":""):"")));
    }
    const causes={...result.reasons,...result.precision?.reasons};
    const diag=section("估算依据与未入选原因",!p.satisfied);
    if(p.downloads)diag.append(note("按主影像和已查到大小的配套 XML 或 LBL 估算。待核标签未计入，仅补 XML 时按已查大小或预留 4 MiB 计算。保存后按整套清单复核。"));
    if(p.groups.some(g=>g.local_quality))diag.append(note("按尚缺覆盖的格子比较局部对比度、纹理和噪声或方向性风险。像对取两景共同的有利条件和任一景的风险。光照仅使用同景正射的地形分析，有依据时优先直射区的 NAC 和阴影区的 ShadowCam。无光照证据时不调权。局部评分只影响推荐顺序。"));
    if(refining())diag.append(note("按每景或每对的覆盖面积加权，重叠区域可参与多次评分。单景参考纹理、分辨率与本地核验，像对参考几何、光照与控制连接。评分用于同条件比较，不代表实测精度。完整替代要求不共用曝光、符合预算且可补回该主对的全部必要覆盖。"));
    diag.append(note("全部本地合格组合可覆盖 "+pct(p.local_potential)+"。月球等面积网格 · "+fmt(result.grid.sample_m," m")+" · "+p.locally_checked+" 景已按本地栅格的原分辨率抽样。"+(result.options.mode==="single"?"":result.options.repeat_basis==="disjoint"?"逐格只计互不共景的最多像对数，仍可能有共同系统误差。":"每个合格像对只计一次。")));
    exchangeDetails(diag,p.exchange);
    if(p.workload){
      const mp=n=>n==null?"未知":fmt(n," MP");
      diag.append(note("去重输入 "+mp(p.workload.input_mpx)+(result.options.mode==="single"?"":" · 逐对立体 "+mp(p.workload.stereo_mpx))+"。按全幅像元比较处理规模，未计裁窗和算法差异。"+
        (p.workload.missing_dimensions?"另有 "+p.workload.missing_dimensions+" 景缺少尺寸。":"")));
      if(p.strategy==="stability")diag.append(note("按已有同名点连接与质量评分排序，并降低共用同一景的优先级。"));
      if(p.strategy==="quality")diag.append(note(result.options.mode==="precision"?
        "优先考虑质量、新增覆盖和各像对的预计高程误差。":"优先考虑质量与新增覆盖。"));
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
      const d=section(result.options.mode==="single"?"逐景新增贡献":"入选像对 · "+p.groups.length+" 对",stereo);
      d.classList.add("sm-contributions");
      for(const group of p.groups){
        const r=node("div",undefined,"sm-row");
        const where=button(group.scenes.join(" ＋ "),()=>window.effectiveUI.show(group.scenes.map(k=>cardsByScene.get(k).id),false));
        const lines=["覆盖 "+pct(group.coverage),"新增达标 "+pct(group.gain),"独立贡献 "+pct(group.exclusive),group.angle!=null?"交会 "+fmt(group.angle,"°"):"",
          group.sigma_m!=null?"预计高程误差中位数 "+fmt(group.sigma_m," m"):"",group.visibility||"",group.shared?.length?"共用 "+group.shared.join("、")+"，误差可能相关":""];
        if(group.target_pixels!=null)lines.unshift("预计涉及 "+fmt(group.target_pixels)+" 个目标原格，按选择顺序新增满足次数 "+fmt(group.gain_pixels)+" 格");
        const q=group.local_quality;
        if(q){
          const terms=[["signal","有对比度"],["texture","纹理候选"],["risk","有风险"],
            ["light","光照已查"],["preferred","光照与传感器相宜"]].filter(([key])=>q[key]!=null).map(([key,label])=>label+" "+pct(q[key]*100));
          if(q.light==null)terms.push("光照未知");
          lines.push((q.new_area?"新增支撑区":"所覆盖区域")+(q.sampled?"抽样":"")+" "+q.samples+" 格，"+terms.join("、"));
        }
        r.append(where,node("span",lines.filter(Boolean).join(" · ")),button(group.locked?"解除":"锁定",()=>pin("lock",group.key)),button("排除",()=>pin("exclude",group.key)));
        if(stereo)r.append(button("预览 DEM",()=>{
          picker.value=group.key;picker.onchange();el("dem-switch").scrollIntoView({block:"start"});
        }));
        d.append(r);
      }
      if(stereo)d.dataset.picked="查看入选像对";
      table.append(d);
    }
    alternatives(table,p,true);
    const list=section("逐景核对 · "+statsText(p),true);
    list.classList.add("sm-scenes");
    for(const item of p.items)list.append(sceneLine(item,true));
    if(stereo)table.append(list);
    else{
      list.dataset.picked="查看入选影像";
      table.prepend(list);
    }
    const graph=p.bridges.measured,connection=p.bridges.connection;
    const chains=p.bridges.chains||[];
    const outer=section("控制网 · "+p.bridges.with_controls.count+" 个实测分量 · "+
      (connection?connection.pending+" 条待匹配"+(connection.remaining?" · 仍缺至少 "+connection.remaining+" 条连接":""):
        p.bridges.possibilities.length+" 景桥接候选"+(chains.length?" · "+chains.length+" 条多景路线":"")),
      !!connection?.remaining);
    outer.append(sourceLine(p.bridges.source));
    outer.append(note("成图景实测 "+graph.edges+" 条连接 · 单点薄弱处 "+(graph.articulations.join("、")||"无")+" · 薄弱边 "+graph.weak_edges.length+" 条。未匹配影像按孤立节点计算。"));
    if(connection)outer.append(bridgeSummary(p.bridges));
    else outer.append(note("计入桥接与锚定后实测分量 "+p.bridges.with_controls.count+" 个。仅有足迹重叠的连接仍需验证。"));
    if(!connection&&p.bridges.recommended?.length){
      const bypass=p.bridges.recommended.length===1&&p.bridges.possibilities.find(c=>c.scene===p.bridges.recommended[0])?.bypass;
      outer.append(note((bypass?"已加入网内加固候选 ":"已加入桥接景 ")+p.bridges.recommended.join("、")+"。不增加成图覆盖。"));
    }else if(!connection&&p.bridges.recommended&&p.images>=2){
      const connected=graph.count===1&&!graph.weak_edges.length&&!graph.articulations.length;
      outer.append(note(connected?"当前成图景已连通，未发现单景或单边断开风险。":
        graph.count===1?"未找到预算内可绕开薄弱连接的候选。可扩大外围范围或补测同名点。":
        "未找到预算内的完整连接路线。可检查外围范围、候选和大小未知的文件。"));
    }
    for(const route of chains){
      const r=node("div",undefined,"sm-row");
      r.append(node("span",route.path.join(" → ")+" · "+(route.confirmed?"已实测":route.unverified+" 条连接待匹配")+
        " · 外扩至少 "+fmt(route.required_m," m")+" · "+(route.downloads?"新增 "+route.downloads+" 景，"+size(route.bytes):"本地已有")),
        button(route.locked?"解除整条锚定":"锚定中间各景",()=>pinMany("anchors",route.scenes)));
      route.scenes.forEach((s,i)=>r.append(button("查看 "+s,()=>window.effectiveUI.show([route.ids[i]],false)),
        button("排除 "+s,()=>pin("exclude",s))));
      outer.append(r);
    }
    if(p.bridges.chains_limited)outer.append(note("仅列出部分路线。最多经过 8 景，按范围检查至多 3 万条候选边，优先保留通向不同分量的路线。"));
    for(const c of p.bridges.possibilities){
      const r=node("div",undefined,"sm-row");
      const role=c.bypass?"网内加固 · "+[c.bypass.cuts.length&&"绕开单景 "+c.bypass.cuts.join("、"),
        c.bypass.edges.length&&"绕开薄弱边 "+c.bypass.edges.map(e=>e.join("–")).join("、")].filter(Boolean).join(" · "):
        c.components>1?"连接 "+c.components+" 个分量":"组内锚景";
      r.append(button(c.scene,()=>window.effectiveUI.show([c.id],false)),node("span",(c.confirmed?"已实测":"待匹配")+" · "+role+
        " · 外扩至少 "+fmt(c.required_m," m")+" · "+(c.local?"本地已有":size(c.bytes))+" · "+c.links.join("、")),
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
    el("summary").textContent=p.count?
      (!result.same_region||dirty?"预览方案":p.satisfied?"达到预计目标":"未达到目标")+" · "+statsText(p):"";
    const full=reserveSummary(p);
    if(full.backups.length)el("summary").textContent="含 "+full.backups.length+" 对备用 · "+statsText(full);
    nextStep();
  }
  function sceneLine(item,editable){
    const r=node("div",undefined,"sm-row");
    const where=button(item.scene,()=>window.effectiveUI.show([item.id],false));
    where.title=item.local.path||item.product;
    const text=node("span",sensor(item.scene)+" · "+item.roles.join(" / ")+" · "+states[item.local.state]+
      (item.local.available?"":" · "+size(item.size))+(item.local.label_bytes===null?" · 标签待核":"")+
      " · 独立贡献 "+pct(item.exclusive)+" · "+item.local.reason);
    if(item.local.path)text.append(node("small",item.local.path));
    r.append(where,text);
    if(editable){
      const anchor=item.roles.some(role=>["桥接","锚定"].includes(role));
      const label=anchor?(items("anchors").includes(item.scene)?"解除锚定":"设为锚景"):(items("lock").includes(item.scene)?"解锁":"锁定");
      r.append(button(label,()=>pin(anchor?"anchors":"lock",item.scene)),button("排除",()=>pin("exclude",item.scene)));
    }
    return r;
  }
  async function apply(){
    if(!choice?.count||!result?.same_region||busy||!currentScope())return;
    if(selectionChanged(onlinePage))return;
    if(dirty||saving){feedback("请先保存任务，再按保存的范围复核方案。",true);return;}
    if(!choice.satisfied&&!confirm("这套方案未达到目标，仍要保留当前组合和缺口记录吗？"))return;
    const {backups,error}=reserveSummary(choice);
    if(error)return feedback(error,true);
    lock(true);feedback("正在复核本地文件，保存期间请保持窗口打开。");
    try{
      const plan=await saveProposal(base,result.token,choice.strategy,backups,el("save-stop"),currentScope,(text,error)=>{
        feedback(text,error);el("next").textContent=text;
      });
      if(!currentScope())return;
      await Promise.all([loadCatalog(),loadOnlinePage(),loadDownloadPreparation(plan.manifest_id)]);
      showSaved(plan);versions();
      window.dispatchEvent(new CustomEvent("effective-updated"));
    }catch(e){if(!await staleSelection(e))feedback(e.message,true);}
    finally{lock(false);}
  }
  async function saveProposal(base,token,strategy,backups,stop,valid,report,retry=null){
    const started=Date.now(),endpoint=base+"/smart-saving";
    let savingPlan=true,timer;
    function showProgress(job){
      if(!savingPlan||!valid()||job.token!==token)return;
      stop.hidden=false;
      stop.disabled=job.committing||job.stopping;
      const label=job.committing?"正在写入方案和清单，暂不能停止":job.stopping?"正在停止，等待当前请求结束":
        job.scene?(job.cached?"复用清单记录":"读取产品页")+" · 第 "+(job.completed+1)+" / "+job.total+" 景 · "+job.scene:"复核本地文件";
      const progress=label+" · 已用 "+Math.floor((Date.now()-started)/1000)+" 秒";
      report(progress);
    }
    async function pollSave(){
      try{showProgress(await api(endpoint));}catch{/* 主请求返回最终保存状态 */}
      if(savingPlan)timer=setTimeout(pollSave,750);
    }
    stop.onclick=async()=>{
      stop.disabled=true;
      try{showProgress(await api(endpoint,"POST",{stop:token}));}
      catch(err){if(savingPlan){report(err.message,true);stop.disabled=false;}}
    };
    const finish=()=>{savingPlan=false;clearTimeout(timer);stop.hidden=true;stop.onclick=null;};
    timer=setTimeout(pollSave,350);
    const request=retry?{token,retry}:{token,strategy,backups,isolate:strategy!=="manual"};
    if(!retry&&strategy!=="manual")request.batch_settings={policy:el("policy").value,size:+el("batch").value,rounds:+el("rounds").value};
    try{
      const plan=await api(base+"/smart-apply","POST",request);
      if(plan.task_id===current?.id)syncSavedPlan(true);
      return plan;
    }
    finally{finish();}
  }
  async function loadSaved(refresh=false,version="",manifest=null,part=null){
    if(busy||!currentScope())return;
    clear();lock(true);feedback("正在读取任务选片记录…");
    try{
      const body=manifest?{manifest_id:manifest}:{};
      const endpoint="tasks/"+task+"/analysis/";
      let data=await api(endpoint+"smart-plan",refresh?"POST":"GET",refresh?body:undefined);
      if(!currentScope())return;
      if(part&&(data.version!==part.version||data.stale))
        throw Error("任务范围或已应用方案已变化，请返回任务总览刷新检查。");
      // 最新版本仍可复核，只有已被替换的方案才读取历史快照。
      if(version&&data.version!==Number(version)){
        data=await api(endpoint+"smart-history/"+version);
        if(!currentScope())return;
        if(data.version!==Number(version))throw Error("指定版本不可用，请重新打开选片历史。");
      }
      if(manifest&&!(data.manifest_ids||[data.manifest_id]).includes(manifest))throw Error("当前方案已更换，请刷新下载批次并核对最新组片。");
      if(!data.items){feedback("本任务还没有应用过选片方案。");return;}
      if(data.search_id!==session){
        await loadOnlineHistory(data.search_id);
        if(!dlg.open||task!==current?.id)return;
        session=onlineSession;base=context=onlineBase();
        if(session!==data.search_id)throw Error("原检索已不可用，请重新检索。");
        sourceLabel();
      }
      if(refresh)await loadCatalog();
      showSaved(data);
      if(part){
        const next=el("current").querySelector('[data-production-group="'+part.number+'"]')||
          (part.number===1?$("sm-prepare-network"):null);
        if(next){
          next.scrollIntoView({block:"center"});
          if(!next.disabled)next.focus({preventScroll:true});
        }
      }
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
      for(const group of grouped.values()){
        const count=Math.ceil(group.keys.length/240);
        for(let n=0;n<count;n++)groups.push({...group,keys:group.keys.slice(n*240,(n+1)*240),
          label:group.label+(count>1?" · 第 "+(n+1)+"/"+count+" 组":"")});
      }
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
      await window.productionUI.useSelection(inputs.map(v=>v.id),group.kind,null,plan.options.partition_scope||null);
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
  function bridgeSummary(b){
    const net=b.connection,actual=b.with_controls,change=b.exchange;
    const summary=node("div");
    const status=net.before===0?"没有可连接的成图景或锚景。":
      net.remaining?"即使候选全部匹配，仍缺至少 "+net.remaining+" 条跨网连接。":
      net.pending?"候选全部匹配后预计可连通，当前仍待核验。":
      actual.components[0]?.length===1?"只有一景，无需跨景连接。":"实测连接已覆盖全部入选景。";
    summary.append(note("成图景和锚景所在的实测分量 "+net.before+" → "+net.measured+"，计入待匹配边后预计 "+net.predicted.count+" 个。"+status));
    summary.append(note("含桥接景的实测网络共 "+actual.edges+" 条边 · 单点薄弱处 "+(actual.articulations.join("、")||"无")+" · 薄弱边 "+actual.weak_edges.length+" 条。外围仅用于控制连接，不增加核心覆盖。"));
    if(net.blocked.length){
      const why={budget:"下载预算不足",unknown_size:"新增文件大小未核实",capacity:"单组相机容量不足"};
      summary.append(note("未纳入部分路线 · "+net.blocked.map(key=>why[key]).join("、")+"。"));
    }else if(net.remaining)summary.append(note("在本次候选和外扩范围内未找到更多完整路线。可扩大范围重新检索，或补测同名点。"));
    if(net.limited)summary.append(note("桥接搜索已限制候选数量或路径长度，可能还有可用路线。"));
    if(change?.rounds){
      const print=x=>x.measured+" 个实测分量，"+x.pending+" 条待匹配，预计缺 "+x.remaining+" 条连接，新增 "+x.downloads+" 景";
      summary.append(note("主项调整 · "+change.removed.join("、")+" → "+change.added.join("、")+
        "。保留原先各次覆盖范围。调整前后分别为 "+print(change.before)+" → "+print(change.after)+"。"));
    }
    if(change?.checked)summary.append(note("在有限候选内复核了 "+change.checked+" 次主项替换，比较了 "+change.trials+" 套连接方案。"));
    else if(change?.locked)summary.append(note("主项已锁定，仅比较桥接路线。"));
    else if(change?.bounded)summary.append(note("当前方案或掩膜规模较大，本次只比较桥接路线。"));
    if(net.compared)summary.append(note("按预算检查了 "+net.compared+" 种路线组合，共用景只计一次。"));
    if(net.routes.length){
      const detail=section("已选 "+net.routes.length+" 条路线 · 加入 "+b.recommended.length+" 景桥接"+
        (net.pending?" · 待匹配边需外扩至少 "+fmt(net.required_m," m"):""));
      const labels={direct:"现有景间直接匹配",bridge:"单景桥接",chain:"多景桥接",bypass:"网内加固"};
      for(const route of net.routes){
        const cost=route.downloads?"新增 "+route.downloads+" 景 · "+size(route.bytes)+(route.unknown_sizes?" + "+route.unknown_sizes+" 项未知":""):"无新增下载";
        detail.append(node("strong",labels[route.kind]+" · 预计分量 "+route.before+" → "+route.after+" · "+cost));
        for(const [a,b,tracks] of route.links)detail.append(note(a+" — "+b+" · "+(tracks==null?"足迹重叠，待匹配":"实测 "+tracks+" 个地物")));
      }
      summary.append(detail);
    }
    return summary;
  }
  async function buildNetwork(keys=null){
    if(busy)return;
    lock(true);
    try{
      const plan=await api(base+"/smart-plan","POST",{});
      if(!currentScope())return;
      if(!plan.items||plan.version!==saved?.version)throw Error("组片方案已变化，请重新打开已应用方案。");
      const use=plan.items.filter(x=>x.local.available&&x.local.id&&(!keys||keys.includes(x.scene)));
      if(keys&&keys.length!==use.length)throw Error("本组的本地输入已变化，请先复核缺项。");
      if(use.length<2||use.length>64)throw Error("请确认本地可用的选片结果在 2–64 景之间。");
      const list=use.map(v=>v.scene),forced=new Set();
      function pair(a,b){
        const i=list.indexOf(a),j=list.indexOf(b);
        if(i>=0&&j>=0&&i!==j)forced.add([Math.min(i,j)+1,Math.max(i,j)+1].join("-"));
      }
      for(const group of [...plan.groups,...(plan.backups||[])])if(group.scenes.length===2)pair(...group.scenes);
      const bridges=plan.snapshot?.bridges;
      if(bridges?.connection){
        for(const route of bridges.connection.routes)for(const [a,b] of route.links)pair(a,b);
        // Keep one spanning forest of the measured subnets. A bridge can
        // only serve its intended role if those endpoints stay connected.
        const component=new Map(list.map(s=>[s,s]));
        const measured=[...(bridges.source?.counts||[])].sort((a,b)=>b[2]-a[2]);
        for(const [a,b] of measured){
          const left=component.get(a),right=component.get(b);
          if(!left||!right||left===right)continue;
          pair(a,b);
          for(const s of list)if(component.get(s)===right)component.set(s,left);
        }
      }else{
        for(const bridge of bridges?.possibilities||[])
          if(use.some(v=>v.scene===bridge.scene&&v.roles.some(r=>["桥接","锚定"].includes(r))))
            for(const k of bridge.links)pair(bridge.scene,k);
        for(const route of bridges?.chains||[])
          if(route.scenes.every(s=>use.some(v=>v.scene===s&&v.roles.some(r=>["桥接","锚定"].includes(r)))))
            route.path.slice(1).forEach((k,i)=>pair(route.path[i],k));
      }
      dlg.close();window.controlUI.useInputs(use.map(v=>v.local.id),[...forced]);
    }catch(e){feedback(e.message,true);}
    finally{lock(false);}
  }
  async function supplementFiles(plan){
    if(busy||!currentScope()||saved!==plan)return;
    lock(true);feedback("只复核异常景的产品页，保留已保存清单…");
    try{
      const out=await saveProposal(base,"retry-"+plan.version+"-"+Date.now(),null,null,el("save-stop"),currentScope,feedback,plan.version);
      if(!currentScope())return;
      showSaved(out);versions();
      if(out.manifest_id)await loadDownloadPreparation(out.manifest_id);
    }catch(e){if(currentScope())feedback(e.message,true);}
    finally{lock(false);}
  }
  async function viewPart(part){
    if(!saved||busy)return;
    lock(true);
    try{
      await loadDownloadPreparation(part);
      if(!currentScope())return;
      if(downloadManifest?.id!==part)throw Error("原组片清单未就绪，请刷新后核对清单。");
      selectSeries(downloadManifest);
      dlg.close();$("analysis-dialog").close();viewSavedManifest();
    }catch(error){feedback(error.message,true);}
    finally{lock(false);}
  }
  function manifestDetails(d,plan){
    const pending=new Set(plan.pending);
    const errors=plan.manifest_errors?.filter(e=>pending.has(e.scene))||[];
    const cost=plan.download_budget;
    if(cost&&(cost.file_count||cost.unresolved_scenes)){
      const box=node("div");box.id="sm-cost";
      box.append(node("strong",(plan.historical?"保存时 · ":"")+budgetText(cost),cost.requires_confirmation?"warning":""),
        note(budgetDetails(cost)));
      if(!plan.historical&&!plan.stale&&pending.size&&cost.requires_confirmation){
        box.append(note("尚未自动下载。可从任一份清单检查整套方案大小，或调整预算后重新计算。"));
        box.append(button("调整下载预算",()=>{
          if(el("budget").readOnly)return el("targets").click();
          el("schedule").open=true;el("budget").scrollIntoView({block:"center"});el("budget").focus();
        }));
      }
      d.append(box);
    }
    if(errors.length){
      const box=section(errors.length+" 景未能确定产品，未加入下载清单",true);
      if(!plan.historical&&!plan.stale){
        const retry=button("仅重试异常 "+errors.length+" 景",()=>supplementFiles(plan));
        retry.id="sm-retry-files";
        box.append(retry);
      }
      for(const e of errors.slice(0,10))box.append(note(e.scene+" · "+e.message));
      if(errors.length>10){
        const more=section("查看其余 "+(errors.length-10)+" 景");
        more.ontoggle=()=>{
          if(more.open&&more.children.length===1)
            for(const e of errors.slice(10))more.append(note(e.scene+" · "+e.message));
        };
        box.append(more);
      }
      d.append(box);
    }
    if(!(plan.manifests?.length>1))return;
    const parts=section("分份清单 · "+plan.manifests.length+" 份 · "+plan.manifest_files+" 个文件",true);
    parts.id="sm-parts";
    parts.append(note("每份独立确认下载。主备关系随整套方案保留，共用影像只列一次。"));
    plan.manifests.forEach((part,i)=>{
      const line=node("div",undefined,"sm-row");
      const unresolved=part.scenes.filter(s=>pending.has(s));
      const status=unresolved.length?"待关联 "+unresolved.length+" 景":"已全部关联";
      const job=jobsFor({task_id:plan.task_id,search_id:plan.search_id,id:part.id})[0];
      line.append(button("查看第 "+(i+1)+" 份",()=>viewPart(part.id)),
        note(part.scenes.length+" 景 · "+part.files+" 个文件 · "+status+(job?" · 最近批次"+(transferLabels[job.status]||"待核对"):"")));
      line.title=(unresolved.length?unresolved:part.scenes).join("、");
      parts.append(line);
    });
    d.append(parts);
  }
  function showSaved(plan){
    syncSavedPlan(true);
    $("smart-saved").hidden=false;
    saved=plan;restore(plan.options,plan.snapshot?.grid?.repair?.target);
    syncVersion();
    el("initial").hidden=el("review").hidden=true;
    el("current").hidden=false;el("apply").hidden=true;el("cart").hidden=!plan.manifest_id;
    const d=el("current");
    const metric=plan.options.mode==="precision"?"预计达标":
      ({texture:"纹理候选覆盖",signal:"对比度覆盖",mask:"有效像元覆盖"}[plan.options.mask]||"预计覆盖");
    d.replaceChildren(node("h3",(plan.historical?"历史方案 ":"已保存方案 ")+(plan.version||"")+" · "+strategyLabel(plan.strategy,plan.options.mode)+" · "+metric+" "+pct(plan.coverage)));
    manifestDetails(d,plan);
    if(plan.options.repeat_basis==="disjoint")d.append(note("本方案要求每格至少 "+plan.options.repeat+" 对互不共景。"));
    else if(plan.strategy==="manual")d.append(note("手动组合预览按至少 1 对计覆盖。多次或互不共景目标请在智能选片或相机复核中检查。"));
    exchangeDetails(d,plan.snapshot?.exchange);
    repairDetails(d,plan.snapshot?.grid?.repair,plan.options,plan.snapshot?.repair_outlook);
    if(plan.snapshot?.repair_outlook&&plan.groups.some(g=>g.target_pixels!=null)){
      const list=section("补选时各组预计增量 · "+plan.groups.length+" 组");
      for(const group of plan.groups)if(group.target_pixels!=null){
        list.append(note(group.scenes.join(" ＋ ")+" · 涉及 "+fmt(group.target_pixels)+
          " 个目标原格，按原顺序新增满足次数 "+fmt(group.gain_pixels)+" 格。"));
      }
      d.append(list);
    }
    if(plan.options.mode!=="single"){
      d.append(note("主像对 "+plan.groups.length+" 对 · 备用 "+(plan.backups?.length||0)+" 对 · 去重后 "+plan.items.length+" 景 · 已关联 "+plan.input_ids.length+" 景"));
      const primary=new Set(plan.groups.flatMap(g=>g.scenes));
      const backup=new Set((plan.backups||[]).flatMap(g=>g.scenes));
      for(const item of plan.items)if(item.roles?.some(r=>["桥接","锚定"].includes(r)))backup.delete(item.scene);
      const onlyBackup=plan.pending.length&&plan.pending.every(k=>backup.has(k)&&!primary.has(k));
      if(plan.pending.length){
        d.append(note((onlyBackup?"主对已齐，仅备用待关联 ":"待关联 ")+plan.pending.join("、")));
        if(!plan.historical&&!plan.stale&&plan.manifest_id&&!(plan.manifests?.length>1)){
          const download=button("确认下载组片清单…",async()=>{
            if(busy||!currentScope()||saved!==plan)return;
            lock(true);
            try{
              await loadDownloadPreparation(plan.manifest_id);
              if(!currentScope())return;
              if(downloadManifest?.id!==plan.manifest_id||$("transfer-open").disabled)
                throw Error("原组片清单未就绪，请刷新后核对清单。");
              selectSeries(downloadManifest);
              $("transfer-open").click();
              if($("transfer-dialog").open){dlg.close();$("analysis-dialog").close();}
            }catch(e){feedback(e.message,true);}
            finally{lock(false);}
          });
          download.classList.add("primary");download.id="sm-download-pairs";d.append(download);
        }
      }
      const splitPlan=window.pairBatchUI.oversized(plan);
      if(!plan.historical&&!plan.stale&&(!plan.pending.length||onlyBackup||splitPlan)){
        const keys=plan.items.map(i=>i.scene).filter(k=>!onlyBackup||primary.has(k)||!backup.has(k));
        if(!splitPlan){
          const prepare=button((onlyBackup?"先准备主对及连接景相机":"批量准备相机")+"（"+keys.length+" 景）",()=>process({keys,kind:"camera"}));
          prepare.classList.add("primary");prepare.id="sm-prepare-network";
          d.append(prepare,note("定标与相机初始化完成后，在「运行与成果」登记并带入控制网。联合平差后选择「多像对 DEM」。"));
        }else{
          try{
            const parts=window.pairBatchUI.batches(plan);
            const block=section("自动拆为 "+parts.length+" 个生产组",true);
            block.append(note("每组最多 64 景、128 对。主备像对在同一组，保留桥接和锚景。跨组共用影像不重复加入清单。各组单独平差，合并前需检查相机版本与相对偏移。"));
            for(const part of parts){
              const line=node("div",undefined,"sm-row");
              const {group,missing,skipped}=window.pairBatchUI.readyGroup(window.pairBatchUI.forBatch(plan,part));
              const available=group?.items.map(i=>i.scene)||[];
              const prepare=button("第 "+part.number+" 组 · "+(group?"准备相机（"+available.length+" 景）":"待关联 "+missing.length+" 景"),()=>process({keys:available,kind:"camera"}));
              prepare.disabled=!group;
              prepare.dataset.productionGroup=part.number;
              const desc=section(part.groups.length+" 主对 · "+part.backups.length+" 备用 · 与前组共用 "+part.shared.length+" 景");
              desc.append(note("共用 "+(part.shared.join("、")||"无")));
              for(const pair of part.groups)desc.append(note(pair.scenes.join(" ＋ ")+part.backups.filter(b=>b.primary===pair.key).map(b=>" · 备用 "+b.scenes.join(" ＋ ")).join("")));
              if(!group)desc.append(note("请先补齐主对或连接景 "+missing.join("、")));
              if(skipped)desc.append(note("备用景未齐，可先准备主对及连接景。平差后在「多像对 DEM」点击「导入已选像对」，确认暂不带入备用对。"));
              if(group)desc.append(button("仅带入这组到控制网",()=>buildNetwork(available)));
              line.append(prepare,desc);block.append(line);
            }
            d.append(block);
          }catch(e){d.append(note(e.message));}
        }
      }
    }else d.append(note("保留 "+plan.items.length+" 景的引用和 "+plan.groups.length+" 组关系，不会自动下载或运行。"+
      (!plan.historical&&!plan.stale&&plan.pending.length?"下载并登记后，点击下方复核。":"")));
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
    if(plan.targets)d.append(note("选片时生产与验收指标 v"+plan.targets.version+
       (plan.targets.version!==targetsUI.saved()?.version?" · 当前指标已更改，建议重新计算":"")));
    const editable=!plan.stale&&!plan.historical;
    if(editable)d.append(button("复核本地与新下载影像",()=>loadSaved(true)));
    const grid=editable?blocks(plan):[];
    if(editable&&plan.input_ids.length>=2&&plan.input_ids.length<=64&&
        (plan.options.mode==="single"||!window.pairBatchUI.oversized(plan)))
      d.append(button("带入控制网（"+plan.input_ids.length+" 景）",()=>buildNetwork()));
    const snap=plan.snapshot;
    if(snap?.bridges?.source)d.append(sourceLine(snap.bridges.source));
    if(snap?.bridges?.connection){
      const summary=section("保存时的控制连接 · "+snap.bridges.with_controls.count+" 个实测分量");
      summary.append(bridgeSummary(snap.bridges));d.append(summary);
    }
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
          note((group.reason||"覆盖 "+pct(group.coverage))+" · 交会角 "+fmt(group.angle,"°")+(group.shared?.length?" · 共用 "+group.shared.join("、"):"")));
        if(found){const b=use(found);b.textContent="载入此对";line.append(b);}else if(editable)line.append(note("等待输入"));
        d.append(line);
      }
    }else for(const group of grid)d.append(use(group));
    for(const item of plan.items)d.append(sceneLine(item,false));
    el("process").hidden=plan.stale||!grid.length||grid.length>1||!!plan.backups?.length;
    el("cart").textContent=plan.manifests?.length>1?"查看分份清单":"查看下载清单";
    el("cart").classList.toggle("primary",!!plan.pending.length&&!plan.stale&&!plan.historical);
    el("process").classList.toggle("primary",!plan.pending.length&&!plan.stale&&!plan.historical);
    el("results").scrollTop=0;
    feedback(plan.stale?"研究区已改变，请重新计算方案。":plan.historical?"历史版本只读，沿用此方案请重新计算并应用。":"已应用选片方案 · 已关联 "+plan.input_ids.length+" 景 · 待补 "+plan.pending.length+" 景",plan.stale);
    el("summary").textContent="方案 "+plan.version+" · "+plan.items.length+" 景 · 已关联 "+plan.input_ids.length+" 景 · "+
      (!editable?"保存时待补 "+plan.pending.length+" 景":!plan.pending.length?"已全部关联，请检查处理输入":(plan.manifest_files?"清单 "+plan.manifest_files+" 个文件 · ":"")+"待补 "+plan.pending.length+" 景，补齐后再处理")+
      "。当前检索勾选 "+(onlinePage?.selected_count||0)+" 景，与方案分开统计。";
  }
  async function analyze(local){
    try{
      if(await window.effectiveUI.start(el("only").checked?"selected":"all",[],local,local,{partition:selectedPartition()})===false)return;
      feedback("已提交分析，可关闭本窗口查看进度。");
    }catch(e){feedback(e.message,true);}
  }
  window.addEventListener("mask-progress",e=>{if(dlg.open&&!busy)feedback(e.detail);});
  window.addEventListener("effective-updated",event=>{
    if(event.detail?.checked&&(!event.detail.changed||!el("only").checked))return;
    if(dlg.open&&!busy&&result&&!saved)dirtyOptions();
  });
  $("smart-list").onclick=()=>afterOnlineFilter(()=>open());
  $("prod-smart").onclick=()=>open("single",true);
  el("mode").onchange=()=>{
    if(direct){
      const kind=direct.mode=el("mode").value;
      el("mask").value=direct.masks[kind]??(kind==="single"?"mask":"texture");
    }
    mode();nextStep();
  };
  form.addEventListener("invalid",e=>{
    const group=e.target.closest("details");
    if(group)group.open=true;
  },true);
  form.oninput=event=>{
    if(event.target.closest("#sm-limits")){nextStep();return;}
    dirtyOptions();
  };
  form.onsubmit=run;
  dlg.oncancel=e=>{if(busy){e.preventDefault();feedback("正在操作，请先停止计算或等待保存完成。");}};
  $("smart-close").onclick=()=>{if(!busy)dlg.close();else feedback("正在操作，请先停止计算或等待保存完成。");};
  dlg.onclose=()=>{
    if(dlg.open)return;
    el("manual").disabled=true;
    historyTicket++;watchId++;clear();restoreCriteria?.();
  };
  el("stop").onclick=async()=>{
    stopRequested=true;
    if(verifying){
      feedback("正在暂停核验，保留已完成的结果…");
      try{await window.effectiveUI.stop(verifying);}catch(e){feedback(e.message,true);}
      return;
    }
    if(!activeJob){feedback("正在获取任务编号，请稍候。");return;}
    try{await api(base+"/smart","POST",{stop:activeJob});}catch(e){feedback(e.message,true);}
  };
  el("analyze").onclick=el("advance").onclick=startBatches;el("local").onclick=()=>analyze(true);
  el("apply").onclick=apply;el("process").onclick=()=>process(lastInputs[0]);
  $("smart-saved").onclick=()=>loadSaved(false);
  el("cart").onclick=async()=>{
    if(!saved)return;
    if(saved.manifests?.length>1){
      el("parts").open=true;
      el("parts").scrollIntoView({block:"start"});
      return;
    }
    await viewPart(saved.manifest_id);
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
    keepCriteria();
    return loadSaved(!!manifest,"",manifest);
  }
  function resumeRegistered(manifest,stereo){
    if(!current||busy)return;
    open(stereo?"stereo":"single");
    keepCriteria();
    return loadSaved(false,"",manifest);
  }
  function resumeGroup(version,number){
    if(!current||busy)return;
    open("stereo");keepCriteria();
    return loadSaved(false,"",null,{version,number});
  }
  window.selectionUI={open,forPartition,openCombination,saveProposal,resumeStereo,resumeRegistered,resumeGroup,fromPairs,selectionChanged,goalsChanged:dirtyOptions,repair,queueStatus,outageDetails,recommended,syncSavedPlan};
})();
