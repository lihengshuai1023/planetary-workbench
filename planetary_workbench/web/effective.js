"use strict";
(() => {
  const el=id=>$("ef-"+id), dialog=$("effective-dialog");
  const fmt=(value,unit="")=>Number.isFinite(value)?value.toLocaleString("zh-CN",{maximumFractionDigits:2})+unit:"待核验";
  const titles={pending:"未分析",failed:"分析失败",unknown:"待核验",partial:"部分分区"};
  const legend={dem:"预计可重建",redundant:"多对重复覆盖",geometry:"双景几何交集",valid:"有效像元",left:"左景有效",right:"右景有效",common:"共同有效",
    invalid:"无效 / 原因未知",unknown:"尚未核验",signal:"局部对比度",texture:"纹理候选",
    existing:"本地可用",added:"推荐新增",gap:"覆盖缺口",fillable:"当前候选可补",exhausted:"已知候选不足",nac:"仅 NAC",shadowcam:"仅 ShadowCam",both:"双源共有",
    noisy:"高频噪声风险",directional:"梯度方向单一",boundary:"外沿或内环无值",
    sharedRisk:"次数依赖共景",usablePair:"通过像对条件",poor:"成像条件不足",thin:"覆盖次数不足",blocked:"局部遮挡",rejected:"低于单对面积门槛",
    counts:"覆盖次数 · 1 蓝、2 绿、3 黄、4+ 紫",expected:"本格预计达标",weak:"测高条件弱"};
  const color={dem:"#26d295",redundant:"#319bff",geometry:"#ffcc46",valid:"#17cd8f",left:"#40a8ff",right:"#f99632",common:"#ffdc3a",unknown:"#af8fce",
    noisy:"#f78a32",directional:"#eb76cf",boundary:"#ffd525",signal:"#41b2ff",texture:"#29e8eb",invalid:"#fa6342",existing:"#25bf99",added:"#4b9afe",
    sharedRisk:"#f77198",usablePair:"#38c57f",poor:"#dfbd61",thin:"#49aafa",blocked:"#d255dc",rejected:"#9c9878",
    gap:"#fa564b",fillable:"#ffb120",exhausted:"#ed4640",nac:"#ffb53b",shadowcam:"#3ad4f6",both:"#a478f9",expected:"#38c57f",weak:"#f28e25"};
  const blob=raw=>URL.createObjectURL(new Blob([Uint8Array.from(atob(raw),ch=>ch.charCodeAt(0))],{type:"image/png"}));
  let scope="",job=null,timer,frame,ids=[],request=0,busy=false,checkpoint=null;
  let preferences=null;
  // 未知项、重试、像对、智能选片和断点都可能带入独立于分析页的读取设置。
  function displaySettings(info){
    if(info){
      preferences??={local:el("local").checked,force:el("force").checked};
      el("local").checked=!!info.local_only;
      el("force").checked=!!info.force;
    }else if(preferences){
      el("local").checked=preferences.local;
      el("force").checked=preferences.force;
      preferences=null;
    }
  }
  const recovery=node("div","","ef-row"),note=node("span","","muted");
  const resume=node("button","继续上次重算","primary"),discard=node("button","清除断点");
  resume.type=discard.type="button";
  resume.id="ef-resume";discard.id="ef-discard";
  recovery.hidden=true;
  recovery.append(note,resume,discard);
  el("status").after(recovery);
  function restore(saved){
    checkpoint=saved;
    recovery.hidden=!saved;
    el("run").dataset.checkpoint=String(!!saved);
    if(!saved)return;
    const label={page:"原列表范围",all:"全部候选",selected:"已勾选",retry:"异常项",retry_selected:"已勾选异常项"};
    note.textContent=["上次 · 重算未完成",label[saved.scope]+" "+saved.total+" 景",
      saved.position?"上次处理到第 "+saved.position+" 景":"",saved.tiles?"所选 "+saved.tiles+" 块"+(saved.tile_ids?.length?"（"+saved.tile_ids.slice(0,3).join("、")+(saved.tiles>3?" 等":"")+"）":""):"全区",
      saved.sample_m?saved.sample_m+" m 采样":"自动采样",saved.local_only?"仅本地":"允许分段读取官方预览"]
      .filter(Boolean).join(" · ")+"。继续时使用上次参数，跳过本轮已核验的影像。";
    resume.disabled=discard.disabled=busy||onlineBusy;
  }
  const active=()=>onlineSession&&current&&onlinePage?.id===onlineSession;
  function historicalArea(page){
    if(window.matchesDraftSearch?.(page))return "本次检索的未保存范围";
    return page.revision!=null?"旧研究区 · 版本 "+page.revision:"旧研究区";
  }
  el("current-region").onclick=()=>{
    if(onlineBusy||busy)return;
    if(window.matchesDraftSearch?.(onlinePage)){
      el("current-region").disabled=true;
      return saveTask().finally(controls);
    }
    if(!$("has-region").checked){
      window.workbenchView.show("study-panel");return;
    }
    window.searchWorkspace.open("query");
    $("online-region").value="study";
    $("online-rim").value="";
    updateSearchScope();
    $("online-region").focus();
    status("已切至当前研究区。核对条件后点击「检索影像」。");
  };
  function describe(meta={}){
    if(meta.coverage>0 && meta.coverage<.01)return "<0.01%";
    if(meta.coverage>99.99 && meta.coverage<100)return ">99.99%";
    return Number.isFinite(meta.coverage)?fmt(meta.coverage,"%"):titles[meta.status||"pending"];
  }
  // 研究区掩膜和整景足迹独立采样，任一项都可能单独缺失。
  function sceneRate(meta={}){
    const info=meta.scene_rate_info||{},known=Number.isFinite(meta.scene_rate);
    const pending=!known&&!info.reason&&(!meta.status||meta.status==="pending")&&!Number.isFinite(meta.coverage);
    const value=known?describe({coverage:meta.scene_rate}):pending?"未分析":"待核验";
    const label=known?(info.estimated===false?"已核验":"估算"):"";
    const cells=Number.isInteger(info.valid_cells)&&info.total_cells>0?
      "有效采样格 "+fmt(info.valid_cells)+" / "+fmt(info.total_cells):"";
    const reason=known?info.reason:info.reason||meta.reason||(pending?"分析有效区时一并估算整景。":
      "缺少整景分析结果，可重新分析。研究区内的局部结果无法推算整景。");
    const method=info.method==="overview"?(info.level>0?"第 "+info.level+" 层概览抽样":"概览抽样"):
      info.method==="native"?"原像元抽样":info.method;
    const area=n=>(n/1e6).toLocaleString("zh-CN",{maximumSignificantDigits:6})+" km²";
    const detail=[label,info.source,method,
      Number.isFinite(info.valid_area_m2)?"有效面积 "+area(info.valid_area_m2):"",
      Number.isFinite(info.area_m2)?"整景足迹 "+area(info.area_m2):"",
      info.source_m>0?"读取层格距 "+fmt(info.source_m," m"):"",
      info.sample_m>0?"等面积采样间距 "+fmt(info.sample_m," m"):"",cells,
      info.source_pixels>0&&info.source_pixels<info.total_cells?"对应不同源像元 "+fmt(info.source_pixels)+" 个":"",reason,
      !known&&info.requires_source?"补齐资料后请重新分析有效区。重试不会补齐整景资料。":""]
      .filter(Boolean).join(" · ");
    return {known,pending,value,label,detail};
  }
  function sceneSummary(meta){
    const rate=sceneRate(meta);
    const line=node("div",undefined,"ef-scene-rate");
    line.append(node("strong","整景有效成像率 · "+rate.value),node("p",rate.detail,"muted"));
    return line;
  }
  function sceneCell(item,td){
    const rate=sceneRate(item.effective),b=node("button",rate.value,"ef-value");
    b.type="button";
    b.dataset.status=rate.known?"known":rate.pending?"pending":"unknown";
    b.title=rate.pending?"查看整景有效成像率详情。可在详情中分析此景。":
      "整景有效面积 ÷ 完整足迹面积 · "+rate.detail;
    b.setAttribute("aria-label","整景有效成像率 "+rate.label+rate.value+"，查看详情");
    b.onclick=()=>show([item.id],false);
    td.append(b);
    if(rate.known)td.append(node("small",rate.label));
  }
  function details(meta={}){
    if(!Number.isFinite(meta.coverage))return meta.reason||"尚未取得成像依据。点击分析时先核对本地影像。";
    return [meta.native_check?"本地原始像元抽样":"概览或投影估算",meta.source,
      "来源 "+fmt(meta.source_m," m/px"),"采样 "+fmt(meta.sample_m," m"),
      meta.level>0?"第 "+meta.level+" 层概览":"",meta.bytes?fmt(meta.bytes/1e6," MB"):""].filter(Boolean).join(" · ");
  }
  function makeMap(target,container,data,footprints,defaults,opacity=.85,position=null){
    container.replaceChildren();
    const map=new MoonMap.PairMap(target,editor,position);
    const list=[],urls=[];
    function toggle(label,tint,on,callback){
      const control=node("label",undefined,"check ef-toggle"),box=node("input"),dot=node("span",undefined,"ef-dot");
      box.type="checkbox";box.checked=on;
      dot.style.background=tint||"var(--dim)";
      box.onchange=()=>callback(box.checked);
      control.append(box,dot,node("span",label));
      container.append(control);
    }
    function put(label,tint,base,on,alpha){
      const url=blob(base);urls.push(url);
      const layer=map.overlay(data.grid,url,alpha*opacity);
      layer.setVisible(on);
      list.push({layer,alpha});
      toggle(label,tint,on,checked=>layer.setVisible(checked));
    }
    let background=null,backgroundURL=null,highlightLayer=null,highlightURL=null;
    function highlight(image){
      if(highlightLayer)map.map.removeLayer(highlightLayer);
      if(highlightURL)URL.revokeObjectURL(highlightURL);
      highlightLayer=highlightURL=null;
      if(image){
        highlightURL=blob(image);
        highlightLayer=map.overlay(data.grid,highlightURL,opacity);
      }
    }
    let siteLayer=null,siteURL=null;
    function focusSite(site,fit=true){
      if(siteLayer)map.map.removeLayer(siteLayer);
      if(siteURL)URL.revokeObjectURL(siteURL);
      siteLayer=siteURL=null;
      if(site){
        siteURL=blob(site.highlight);
        siteLayer=map.overlay(data.grid,siteURL,opacity*.84);
        // Keep a candidate's yellow contribution visible over the white site.
        if(highlightLayer){
          const stack=map.map.getLayers();
          stack.remove(highlightLayer);stack.insertAt(stack.getLength()-3,highlightLayer);
        }
        if(fit)map.fitCells(data.grid,site.window);
      }else if(fit)map.fit("region");
    }
    function picture(image,opacity=1){
      if(background)map.map.removeLayer(background);
      if(backgroundURL)URL.revokeObjectURL(backgroundURL);
      background=backgroundURL=null;
      if(image){
        backgroundURL=blob(image);
        background=map.overlay(data.grid,backgroundURL,opacity,true);
      }
    }
    function dispose(){
      picture(null);
      highlight(null);
      focusSite(null,false);
      map.dispose();urls.forEach(url=>URL.revokeObjectURL(url));
    }
    try{
      map.show(footprints,fromStored(data.region),data.region);
      for(const [i,item] of (data.items||[]).entries()){
        if(item.image&&item.meta.registered)put(item.scene+" · 实际预览","#aab2bc",item.image,i===0,1);
      }
      for(const [i,outline] of footprints.entries()){
        toggle((data.items||[]).find(v=>v.footprint===outline)?.scene+" · 原始足迹",i?"#ff963d":"#00ddec",true,
          checked=>map.scenes[i].setVisible(checked));
      }
      for(const [key,image] of Object.entries(data.layers)){
        const label=key.replace(/[0-9]+$/,""),index=Number(key.slice(label.length));
        const prefix=key!==label&&data.items?.length>1?(index?"右景 · ":"左景 · "):"";
        put(prefix+legend[label],color[label],image,defaults.includes(key)||defaults.includes(label),1);
      }
      return {map,dispose,picture,highlight,focusSite,setPictureOpacity:value=>background?.setOpacity(value),
        setOpacity:value=>{
          opacity=value;
          highlightLayer?.setOpacity(value);
          siteLayer?.setOpacity(value*.84);
          list.forEach(({layer,alpha})=>layer.setOpacity(alpha*value));
        }};
    }catch(e){dispose();throw e;}
  }
  function controls(){
    const next=active()?onlineBase():"";
    if(scope!==next){
      scope=next;job=null;clearTimeout(timer);
      displaySettings(null);
      el("force").checked=false;
      restore(null);
      if(dialog.open)dialog.close();
      el("status").classList.remove("ef-error");
      delete el("status").dataset.paused;
      delete el("status").dataset.retained;
      el("status").textContent="";
      if(scope)watch(scope);
    }
    const running=!!job?.running;
    const historical=active()&&onlinePage.effective_current===false;
    el("region").hidden=!historical;
    const draft=historical&&window.matchesDraftSearch?.(onlinePage);
    el("region-label").textContent=draft?"研究区未保存":historical?historicalArea(onlinePage):"";
    el("current-region").textContent=draft?"保存任务":$("has-region").checked?"去当前区检索":"设置研究区";
    el("current-region").disabled=busy||onlineBusy||running;
    resume.disabled=discard.disabled=busy||onlineBusy||running;
    el("project").disabled=busy||!active()||onlineBusy||running;
    el("project-selected").disabled=el("project").disabled||!onlinePage?.selected_count;
    el("conditions").disabled=busy||!onlinePage?.total_loaded||onlineBusy||running;
    const count=running&&job.scope==="selected"&&job.total?job.total:onlinePage?.selected_count||0;
    el("scope").options[0].textContent="已勾选（"+count+" 景）";
    el("run").disabled=el("recheck").disabled=busy||!active()||onlineBusy||running;
    el("choose").disabled=!active()||onlineBusy;
    $("smart-list").disabled=!active()||!onlinePage?.total_loaded||onlineBusy&&!onlineFilterRefresh;
    $("smart-list").title=onlinePage?.total_loaded?"按目标推荐一组影像，预估覆盖与下载量":"先检索影像或打开有结果的历史检索";
    el("progress").hidden=el("stop").hidden=!running;
    el("run").hidden=running;
    el("scope").disabled=el("local").disabled=el("force").disabled=busy||running;
    el("scope").hidden=running&&!["page","all","selected"].includes(job.scope);
    if(running)el("recheck").textContent="正在分析 "+job.completed+" / "+job.total;
    window.partitionUI?.busy(busy||!active()||onlineBusy||running,job);
  }
  function report(info){
    job=info;
    displaySettings(info.running?info:null);
    restore(info.checkpoint);
    if(info.force&&info.checkpoint)el("force").checked=false;
    el("status").dataset.paused=String(!!info.stopped);
    el("status").dataset.retained=String(!!(info.retained||info.fallback));
    window.searchWorkspace?.progress(info);
    const kind={retry:"全部异常项",retry_selected:"已勾选异常项",pairs:"像对核验",smart:"智能选片核验"}[info.scope];
    el("status").textContent=info.error||[kind,info.stage,info.force?(info.resuming?"从断点继续重算":"强制重算"):"",info.total?"本次进度 "+info.completed+" / "+info.total+" 景":"",
      info.selected_tiles?"所选 "+info.selected_tiles+" 块":"",
      !info.running?(info.local_only?"本次仅本地":"本次允许官方预览"):"",
      info.batch_count>1&&info.batch?"第 "+info.batch+" / "+info.batch_count+" 批":"",
      info.product,info.tile_count>1?"本景 "+info.tiles_done+" / "+info.tile_count+" 块":"",
      info.running?info.tile_id:"","研究区完整 "+info.known+" 景",info.partial?info.partial+" 景部分完成":"",
      info.unknown+" 景待核验",info.failed+" 景失败","整景成像率已知 "+(info.scene_known||0)+" 景",
      info.cached?"复用 "+info.cached+" 景":"",info.bytes?fmt(info.bytes/1e6," MB"):"",
      !info.running&&info.last_failure?"最近提示 · "+info.last_failure:"",
      info.fallback?info.fallback+" 景本次未取得完整结果，仍显示旧结果":"",
      info.retained?"其中 "+info.retained+" 景保留原全区结果。要重新核验，请清除分块选择后重算全区。":""].filter(Boolean).join(" · ");
    el("status").classList.toggle("ef-error",!!info.error);
    el("progress").max=Math.max(1,info.total);el("progress").value=info.completed;
    controls();
    window.dispatchEvent(new CustomEvent("mask-progress",{detail:el("status").textContent}));
  }
  async function finished(base,data){
    if(base!==scope||job?.id!==data.id)return;
    if(onlineBusy){
      timer=setTimeout(()=>finished(base,data).catch(reportError),200);
      return;
    }
    try{await loadOnlinePage();}catch(error){
      if(base===scope)reportError(error);
    }
    if(base!==scope||job?.id!==data.id)return;
    if(dialog.open)await show(ids,false);
    if(base!==scope)return;
    window.searchWorkspace?.finished(data);
    window.dispatchEvent(new CustomEvent("effective-updated"));
  }
  async function watch(base){
    clearTimeout(timer);
    const previous=job;
    try{
      const data=await api(base+"/effective");
      if(base!==scope||previous!==job)return;
      if(!data.id){restore(data.checkpoint);window.partitionUI?.busy(busy||onlineBusy,job);return;}
      const wasRunning=job?.running;
      report(data);
      if(data.running){
        timer=setTimeout(()=>watch(base),850);
      }else if(wasRunning){
        await finished(base,data);
      }
    }catch(e){
      if(base===scope&&previous===job){
        el("status").textContent=e.message;
        if(job?.running)timer=setTimeout(()=>watch(base),2000);
      }
    }
  }
  // 同一次分析只确认一次。旧检索即使仅核验一景或只用本地资料，也要核对研究区。
  function approved(page,warning,local,total,extra="",confirmedPage=null){
    const historical=page.effective_current===false&&page!==confirmedPage;
    if(!historical&&!extra&&(local||total<=50))return true;
    const lines=[historical?(window.matchesDraftSearch?.(page)?"将按本次检索的未保存范围核验，不会保存任务。":
      "将按"+historicalArea(page)+" 核验，范围与当前任务不同。"):"",
      warning,extra,local?"仅读取本地影像。":"优先读取本地影像，缺少时读取官方产品页和预览，每景影像数据最多 8 MiB。",
      "继续分析？"];
    return confirm(lines.filter(Boolean).join("\n"))&&page===onlinePage&&active()&&!onlineBusy;
  }
  function checkedScope(payload,selected=["selected","retry_selected"].includes(payload.scope)){
    const request={...payload};
    if(onlinePage.area_key)request.expected_area_key=onlinePage.area_key;
    if(selected&&onlinePage.selection_key)
      request.expected_selection_key=onlinePage.selection_key;
    return request;
  }
  async function start(kind,subset=[],local=el("local").checked,force=el("force").checked,
                       {configure=false,confirmedPage=null,partition=null}={}){
    if(!active())throw Error("请先打开一次检索");
    if(job?.running||busy)throw Error("分析正在进行，可以停止后再试");
    const base=scope;
    const retry=kind==="retry"||kind==="retry_selected";
    const config=partition?{tile_ids:partition.tile_ids,options:partition.options}:
      configure||retry?window.partitionUI?.submission():null;
    const selected=kind==="page"?(config?.ids||(subset.length?subset:onlinePage.items.map(v=>v.id))):[];
    if(kind==="page"&&!selected.length)throw Error("当前页没有影像");
    const total=kind==="all"||kind==="retry"?onlinePage.total_loaded:["selected","retry_selected"].includes(kind)?onlinePage.selected_count:selected.length;
    const target=kind==="selected"?"已勾选":kind==="all"?"全部候选":subset.length?"指定影像":"列表范围";
    const scenes=retry?"只重试"+(kind==="retry"?"全部候选":"已勾选")+" "+total+" 景中的异常项":target+" "+total+" 景";
    const warning=scenes+(config?.tile_ids?.length?" · 所选 "+config.tile_ids.length+" 块":" · 全区")+(force?" · 忽略缓存重算":"");
    const extra=force&&checkpoint?"已有未完成的强制重算。范围或参数不同将替换旧断点，已保存的有效区结果会保留。":"";
    if(!approved(onlinePage,warning,local,total,extra,confirmedPage))return false;
    const replace=force&&checkpoint?{replace_checkpoint:checkpoint.token}:{};
    // 分块限制空间范围。重试只取异常景，不能混入当前列表的 ids。
    return submit(base,kind,selected,{...config,scope:kind,ids:selected,local_only:local,force,...replace});
  }
  async function submit(base,kind,selected,payload){
    displaySettings(payload.resume?{...checkpoint,force:true}:payload);
    busy=true;controls();
    try{
      const data=await api(base+"/effective","POST",checkedScope(payload));
      if(base!==scope)return;
      window.searchWorkspace?.started(data,kind,selected);
      report(data);
      if(data.running)watch(base);
      else await finished(base,data);
    }catch(error){
      if(base!==scope)return;
      if(error.status===409&&!onlineBusy)await loadOnlinePage().catch(()=>{});
      if(base===scope)throw error;
    }finally{
      if(!job?.running)displaySettings(null);
      busy=false;controls();
    }
  }
  resume.onclick=()=>{
    if(!checkpoint||!active()||busy||job?.running||onlineBusy)return;
    const {token,scope:kind,ids:original,total,local_only:local}=checkpoint;
    if(!approved(onlinePage,"按断点中的范围继续核验 "+total+" 景，跳过本轮已有结果。",local,total)||token!==checkpoint?.token)return;
    submit(scope,kind,original,{resume:token}).catch(reportError);
  };
  discard.onclick=async()=>{
    if(!checkpoint||!active()||busy||job?.running||onlineBusy)return;
    if(!confirm("清除本次重算的断点？已保存的有效区结果会保留。"))return;
    const base=scope;
    busy=true;controls();
    try{
      await api(base+"/effective","POST",{discard:checkpoint.token});
      if(base!==scope)return;
      restore(null);job=null;
      el("status").classList.remove("ef-error");
      el("status").textContent="已清除断点，保留已有分析结果。";
    }catch(e){if(base===scope)reportError(e);}
    finally{busy=false;controls();}
  };
  // 由像对窗口等待本次任务结束，避免对每个像对发请求或重复触发整表刷新。
  async function verify(payload,progress){
    if(!active()||job?.running||busy)throw Error("请先等待当前有效区分析完成，或停止后再试");
    const base=scope;
    displaySettings(payload);
    busy=true;controls();
    try{
      let data=await api(base+"/effective","POST",checkedScope(payload));
      if(base!==scope)throw Error("检索已切换，请重新筛选");
      const id=data.id;
      window.searchWorkspace?.started(data,payload.scope,[]);
      while(true){
        if(base!==scope||data.id!==id)throw Error("核验任务已切换，请重新筛选");
        report(data);progress(data,el("status").textContent);
        if(!data.running)break;
        await new Promise(resolve=>setTimeout(resolve,650));
        data=await api(base+"/effective");
      }
      await finished(base,data);
      return data;
    }finally{
      if(!job?.running)displaySettings(null);
      busy=false;controls();
      if(job?.running&&base===scope)watch(base);
    }
  }
  el("conditions").onclick=()=>openOnlineConditions(report=>{
    el("status").hidden=false;
    el("scope").value="selected";
    el("scope").dispatchEvent(new Event("change"));
    el("status").textContent=report.selected_count?
      "已选 "+report.selected_count+" 景。点击「"+el("run").textContent+"」开始。":"当前没有勾选影像，请重新选择分析范围。";
  });
  function reportError(e){
    el("status").hidden=false;
    el("status").classList.add("ef-error");
    el("status").textContent=e.message;
  }
  el("run").onclick=()=>start(el("scope").value,[],undefined,undefined,{configure:true}).catch(reportError);
  el("retry-selected").onclick=()=>start("retry_selected").catch(reportError);
  el("retry").onclick=()=>start("retry").catch(reportError);
  async function stop(id){
    if(!job?.running||job.id!==id)return;
    await api(scope+"/effective","POST",{stop:id});
  }
  el("stop").onclick=async()=>{
    if(!job?.running)return;
    try{
      await stop(job.id);
      el("status").textContent="正在暂停，保留已保存的分区结果…";
    }catch(e){el("status").textContent=e.message;}
  };
  function clear(){
    frame?.dispose();frame=null;
    el("unlocated").querySelectorAll("img").forEach(img=>URL.revokeObjectURL(img.src));
    el("unlocated").replaceChildren();el("layers").replaceChildren();
  }
  async function show(keys,auto=false){
    const ticket=++request,base=scope;
    ids=keys;clear();
    el("title").textContent=keys.length>1?"像对共同有效区域":"有效成像区域";
    el("choose").textContent=keys.length>1?"勾选两景":"勾选影像";
    el("review").textContent="读取研究区与已分析结果…";
    el("project-note").textContent="从原片或相机准备投影。已绑定 DEM 时生成正射，否则使用球体粗投影。";
    el("recheck").textContent=keys.length>1?"分析这两景":"分析此景";
    el("recheck").title=el("local").checked?"仅读取本地影像":"优先本地，必要时读取官方预览";
    el("recheck").dataset.force="false";
    if(!dialog.open)dialog.showModal();
    try{
      const data=await api(base+"/effective-view","POST",{ids:keys});
      if(ticket!==request||!dialog.open||base!==scope)return;
      const review=el("review");
      review.replaceChildren();
      if(keys.length===2)review.append(node("strong","共同有效 · "+fmt(data.common,"%")));
      for(const item of data.items){
        const line=node("section");
        line.append(node("strong",item.scene+" · 研究区有效覆盖 "+describe(item.meta)),
          node("p",details(item.meta),"muted"),sceneSummary(item.meta));
        if(Number.isFinite(item.meta.signal))
          line.append(node("p","局部对比度 "+fmt(item.meta.signal,"%")+" · 纹理候选 "+fmt(item.meta.texture,"%"),"muted"));
        if(item.meta.missing_boundary>0)line.append(node("p","研究区边界一圈有 "+fmt(item.meta.missing_boundary,"%")+" 无值。不同网格的像元中心可能落在裁切线两侧，建议对照原投影。","muted"));
        if(Number.isFinite(item.meta.noisy))line.append(node("p","高频噪声风险 "+fmt(item.meta.noisy,"%")+" · 梯度单向 "+fmt(item.meta.directional,"%")+"。预览判读，保留有效像元。","muted"));
        if(item.meta.local_note)line.append(node("p",item.meta.local_note,"muted"));
        if(item.image&&!item.meta.registered){
          const img=node("img");img.src=blob(item.image);img.alt=item.scene+" 未定位浏览图";
          el("unlocated").append(node("p",item.scene+" · 未定位，仅供查看"),img);
        }
        review.append(line);
      }
      const footprints=data.items.map(v=>v.footprint).filter(Boolean);
      el("fit-all").disabled=!footprints.length;
      frame=makeMap(el("map"),el("layers"),data,footprints,
          keys.length>1?["common","unknown"]:["valid","invalid","unknown"],el("alpha").value/100,
          xy=>el("coordinates").textContent=xy.map(v=>v.toFixed(5)+"°").join(" · "));
      const needs=data.items.filter(v=>v.meta.status==="pending");
      if(auto&&needs.length&&!job?.running)await start("page",needs.map(v=>v.id));
      el("recheck").dataset.force=String(!needs.length);
      if(!needs.length&&!job?.running)el("recheck").textContent="重新分析";
    }catch(e){if(ticket===request)el("review").textContent=e.message;}
  }
  dialog.onclose=()=>{request++;ids=[];clear();};
  el("close").onclick=()=>dialog.close();
  el("fit").onclick=()=>frame?.map.fit("region");
  el("fit-all").onclick=()=>frame?.map.fit("all");
  el("alpha").oninput=()=>frame?.setOpacity(el("alpha").value/100);
  el("recheck").onclick=()=>start("page",ids,el("local").checked,el("recheck").dataset.force==="true").catch(e=>el("review").textContent=e.message);
  async function prepare(selected){
    const note=el(selected?"status":"project-note"),base=scope,owner=current?.id,ticket=request;
    if(selected)note.hidden=false;
    if(dirty||saving){note.textContent="请先保存研究区与任务更改。";return;}
    const payload=checkedScope({ids:selected?[]:ids},selected);
    busy=true;controls();note.textContent="核对本地影像与相机…";
    const stale=()=>base!==scope||owner!==current?.id||(!selected&&(!dialog.open||ticket!==request));
    const changed=()=>(payload.expected_area_key&&payload.expected_area_key!==onlinePage?.area_key)||
      (payload.expected_selection_key&&payload.expected_selection_key!==onlinePage?.selection_key);
    try{
      const inputs=await api(base+"/effective-projection","POST",payload);
      if(stale())return;
      await loadCatalog();
      if(stale())return;
      if(changed())throw Error("范围已变化，请核对后重新准备投影。");
      await productionUI.useSelection(inputs.ids,inputs.mode,inputs.resolution_m);
      for(const popup of [dialog,$("smart-dialog"),$("analysis-dialog")])if(popup.open)popup.close();
      note.textContent="已载入，投影完成后请登记结果再复核。";
    }catch(e){
      if(!stale()&&e.status===409&&!onlineBusy)await loadOnlinePage().catch(()=>{});
      if(!stale()){
        if(selected)reportError(e);
        else note.textContent=e.message;
      }
    }
    finally{busy=false;controls();}
  }
  el("project-selected").onclick=()=>prepare(true);
  el("project").onclick=()=>prepare(false);
  el("choose").onclick=async()=>{
    const keys=ids.slice(),ticket=request,base=scope,before=onlinePage?.selected_count;
    if(!base||!keys.length)return;
    try{
      await selectOnline(keys,true);
      if(scope!==base)return;
      if(ticket===request)el("choose").textContent="已勾选 ✓";
      window.dispatchEvent(new CustomEvent("effective-updated",{detail:{
        checked:keys,changed:before!==onlinePage?.selected_count,search:onlineSession}}));
    }catch(e){if(ticket===request)el("review").textContent=e.message;}
  };
  function button(keys,meta,td){
    const b=node("button",describe(meta),"ef-value");
    b.type="button";
    b.dataset.status=meta?.status||"pending";
    b.title=meta?.status==="pending"||!meta?"查看研究区有效覆盖详情，可在详情中分析此景":details(meta);
    b.setAttribute("aria-label",describe(meta)+"，查看有效区详情");
    b.onclick=()=>show(keys,false);
    td.append(b);
    if(Number.isFinite(meta?.coverage))td.append(node("small",meta.native_check?"本地抽样":"估算"));
  }
  window.effectiveUI={controls,start,verify,stop,show,makeMap,fmt,sceneCell,sceneSummary,sceneRate,
    cell:(item,td)=>button([item.id],item.effective,td),
    pairCell:(item,td)=>button([item.left.id,item.right.id],item.effective,td)};
  controls();
})();
