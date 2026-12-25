"use strict";
// The inspector is a view of the current search. Querying, checking rows and
// generating a manifest stay in their original controllers.
(() => {
  const tabs = [...document.querySelectorAll("#search-bar [data-sq-tab]")];
  const scope = $("ef-scope"), inspector = $("query-panel").querySelector(".inspector-body");
  const visible = () => $("workspace").dataset.view === "online-search-panel";
  const panes = ["query","filter","analysis","download","detail"];
  const active = () => !!(visible() && onlineSession && onlinePage?.id === onlineSession);
  const selected = () => onlinePage?.selected_count || 0;
  let pane = "query", previous = "query", scene = null, pickOffset = 0;
  let request = 0, explicitScope = false, running = null, analysisPage = null;
  let layers = [], opacity = .86, priorMap = null;
  const options = new Map();
  const pct = n => !Number.isFinite(n) ? "—" : n>0 && n<.01 ? "<0.01%" :
    n<100 && n>99.99 ? ">99.99%" : n.toLocaleString("zh-CN",{maximumFractionDigits:2})+"%";
  const title = item => item.scene_id || item.scene || item.product_id;
  const action = (text,handler,cls) => {
    const b = node("button",text,cls);
    b.type = "button"; b.onclick = handler;
    return b;
  };
  function badge(id,value){
    $(id).textContent = value || "";
    $(id).hidden = !value;
  }
  const tint = {valid:"#17cd8f",common:"#ffdc3a",invalid0:"#fa6342",unknown0:"#bf95f5",preview:"#b8bdc5"};
  const names = {valid:"有效区域",common:"重复覆盖",invalid0:"无效区域",unknown0:"待核验",preview:"影像预览"};
  function key(text,color,line=false){
    const swatch = node("i");
    swatch.style.backgroundColor = color;
    const tag = node("span","",line?"sq-outline":"");
    tag.append(swatch,text);
    return tag;
  }
  // 勾选跨分页、排序和结果筛选保持。只缓存本次任务/检索的一个完整版本，
  // 切换选择时先清旧图，过时响应不再接着请求下一批。
  let distribution=null;
  async function loadFootprints(p,retry=false){
    const summary=p?.footprint_summary;
    if(!summary){
      distribution=null;
      return;
    }
    const base=onlineBase();
    if(!retry&&distribution?.base===base&&distribution.key===summary.key&&
       (distribution.loading||distribution.items===editor.searchProducts||distribution.error))return;
    const entry=distribution={base,key:summary.key,loaded:0,loading:true};
    const live=()=>distribution===entry&&active()&&base===onlineBase()&&onlinePage.footprint_summary?.key===entry.key;
    editor.onSearchDisplay=()=>requestAnimationFrame(legend);
    editor.setSearch([]);
    window.workbenchView?.syncLayers();
    try{
      const items=[];
      let offset=summary.available===0?null:0;
      while(offset!==null){
        const batch=await api(base+"/footprints?offset="+offset+"&key="+encodeURIComponent(entry.key));
        if(!live())return;
        if(batch.key!==entry.key||batch.offset!==offset||
           batch.next_offset!==null&&(!Number.isInteger(batch.next_offset)||batch.next_offset<=offset))
          throw Error("当前勾选已变化，请刷新后重试");
        items.push(...batch.items);
        entry.loaded=items.length;
        offset=batch.next_offset;
        if(offset!==null)legend();
      }
      if(items.length!==summary.available)throw Error("足迹数量已变化，请刷新检索或重试");
      editor.setSearch(items);
      entry.items=items;
    }catch(error){
      if(!live())return;
      entry.error=error.message;
    }
    if(live()){
      entry.loading=false;
      window.workbenchView?.syncLayers();
    }
  }
  function footprintLegend(box){
    if(!editor.searchLayer.getVisible()||!selected())return;
    const summary=onlinePage.footprint_summary,info=summary?distribution:null;
    if(info?.loading){
      box.append(node("span","加载足迹 "+info.loaded+" / "+(summary.available??selected())));
      return;
    }
    if(info?.error){
      const button=action("足迹加载失败 · 重试",()=>loadFootprints(onlinePage,true));
      button.title=info.error;box.append(button);return;
    }
    const n=editor.searchProducts?.length||0,missing=selected()-n;
    const data=editor.searchDistribution,estimated=editor.estimatedCount||0;
    const centers=editor.searchCenters?.length||0;
    if(!n)box.append(node("span","已勾选 "+selected()+" 景，足迹待核验"));
    else if(data&&!data.shapes.length)box.append(node("span","当前投影无足迹，请点击「定位勾选」"));
    else if(data&&!data.detail){
      const density=node("span","足迹叠加 "+n+" 景","sq-density");
      density.title="按当前地图网格统计相交的勾选影像数量。放大查看逐景轮廓，实际成像范围请看有效区分析。";
      MoonMap.densityStops.forEach(([low,color],i,stops)=>{
        const next=stops[i+1]?.[0];
        density.append(key(!next?low+"+":low===next-1?String(low):low+"–"+(next-1),color));
      });
      box.append(density,node("span",(estimated?"含估算 "+estimated+" 景 · ":"")+"放大查看轮廓"));
    }else{
      if(n>estimated)box.append(key("勾选足迹 "+(n-estimated)+" 景","#00ddec",true));
      if(estimated)box.append(key("估算足迹 "+estimated+" 景（虚线）",MoonMap.estimateColor,true));
    }
    if(centers){
      const center=action("",()=>$("fit-selected").click());
      center.append(key("定位 "+centers+" 景目录中心（非足迹）","#ffbe48"));
      center.title="中心可能在研究区外，不计入覆盖率";
      box.append(center);
    }
    if(n&&missing>centers)box.append(node("span",(missing-centers)+" 景无足迹"));
    if(missing){
      if(onlinePage.region_snapshot||onlinePage.spatial_review?.checked_at){
        const filter=action("只看相交影像",()=>{
          if(!onlineIdle())return;
          $("online-relation").value="intersects";open("filter");refreshResultFilters();
        });
        filter.title="仅筛选列表，保留已有勾选";box.append(filter);
      }
      box.append(action("去核验足迹",()=>{
        open("query");
        const button=$("history-box").hidden?$("online-verify"):$("online-history-verify");
        button.scrollIntoView({block:"center"});button.focus();
      }));
    }
  }
  function legend(){
    const box = $("sq-legend");
    box.replaceChildren();
    if(visible() && editor){
      if(editor.layer?.getVisible() && $("has-region").checked)box.append(key("研究区","#629bff",true));
      footprintLegend(box);
      for(const [name,color] of window.partitionUI?.legend()||[])box.append(key(name,color,true));
      if(!$("preview-close").hidden&&scene&&!footprintBounds(scene))
        box.append(key(scene.footprint_audit?.status==="estimated"?"预览估算足迹":"当前预览","#ff963d",true));
      if(layers.length && !editor.analysisGroup.getVisible()){
        box.append(action("切换投影并定位有效区",fit));
      }else{
        for(const id of layers){
          const toggle=action("",()=>{
            const check=$("sq-"+pane).querySelector('[data-sq-layer="'+id+'"]');
            check?.click();
            box.querySelector('[data-toggle-layer="'+id+'"]')?.focus({preventScroll:true});
          });
          toggle.dataset.toggleLayer=id;
          toggle.title="显示或隐藏"+names[id];
          toggle.setAttribute("aria-pressed",String(options.get(id)));
          toggle.append(key(names[id],tint[id]));
          box.append(toggle);
        }
      }
    }
    box.hidden = !box.childElementCount;
  }
  function fit(){
    try{
      editor.fitAnalysis();
      $("pole-detail").hidden=["global","seam"].includes(editor.viewKey);
      legend();
    }catch(error){fail(error);}
  }
  function style(){
    editor.setAnalysisStyle(layers.filter(id=>options.get(id)),opacity);
    legend();
  }
  function clearMap(){
    layers = [];
    editor?.setAnalysis(null);
    legend();
  }
  function mapControls(root,data){
    layers = Object.keys(data.layers).filter(id=>names[id]);
    if(!layers.length)return;
    editor.setAnalysis(data.grid,Object.fromEntries(layers.map(id=>[id,data.layers[id]])));
    if(onlinePage.effective_current===false){
      root.append(later("分析使用检索时的研究区快照。点击「定位」可查看当时的范围。"));
    }
    const group = node("div","","sq-map-controls");
    const rows = node("div","","sq-layer-list");
    for(const id of layers){
      const check = node("input"), label = node("label","","check");
      check.type = "checkbox";check.dataset.sqLayer=id;
      if(!options.has(id))options.set(id,id!=="preview");
      check.checked = options.get(id);
      check.onchange = ()=>{ options.set(id,check.checked);style(); };
      label.append(check,key(names[id],tint[id]));
      rows.append(label);
    }
    const bar = node("label","","sq-alpha"), range = node("input");
    range.type = "range"; range.min = "0"; range.max = "100"; range.value = Math.round(opacity*100);
    const value = node("span",range.value+"%");
    range.oninput = ()=>{opacity = +range.value/100;value.textContent=range.value+"%";style();};
    bar.append("不透明度",range,value);
    const row = node("div","","sq-row");
    row.append(bar,action("定位",fit));
    group.append(rows,row);
    root.append(group);
    style();
  }
  function renderPane(next){
    if(next!=="analysis")window.partitionUI?.hide();
    pane = next;
    for(const id of panes)$("sq-"+id).hidden = id!==pane;
    for(const b of tabs)b.setAttribute("aria-pressed",String(b.dataset.sqTab===(pane==="detail"?previous:pane)));
    inspector.scrollTop = 0;
  }
  function open(next){
    if(!visible())return;
    window.workbenchView?.restoreSplit();
    if(scene || !$("preview-close").hidden){
      scene = null;
      window.workbenchView?.closePreview();
    }
    ++request;
    clearMap();
    renderPane(next);
    if(next==="analysis"){
      if(!explicitScope && !running)scope.value=selected()?"selected":"page";
      overview();
    }
    if(next==="download")picks();
  }
  for(const button of tabs)button.onclick = ()=>open(button.dataset.sqTab);
  document.querySelectorAll("[data-sq-go]").forEach(b=>b.onclick=()=>open(b.dataset.sqGo));
  function rememberMap(){
    if(!active() || pane==="detail")return;
    const v=editor.map.getView();
    priorMap={view:editor.viewKey,center:v.getCenter().slice(),resolution:v.getResolution(),top:inspector.scrollTop};
  }
  $("sq-back").onclick = ()=>{
    const saved=priorMap;
    if(saved){
      if(saved.view!==editor.viewKey){
        $("map-view").value=saved.view;
        editor.setView(saved.view);
      }
      const v=editor.map.getView();
      v.setResolution(saved.resolution);
      v.setCenter(saved.center);
    }
    open(previous);
    if(saved)inspector.scrollTop=saved.top;
  };
  function dismiss(){
    if(!scene){legend();return;}
    scene = null;
    if(visible())open(previous);
    else renderPane(previous);
  }
  function reset(){
    window.partitionUI?.reset();
    ++request;
    distribution=null;
    scene = running = analysisPage = priorMap = null;
    pickOffset = 0;
    $("sq-outside").checked=false;
    explicitScope = false;
    scope.value = "page";
    $("ef-status").hidden = false;
    $("sq-after").hidden = true;
    $("sq-about").hidden = false;
    badge("sq-job","");
    renderPane("query");
    for(const id of ["sq-scene","sq-picks","sq-results"])$(id).replaceChildren();
    clearMap();
  }
  function view(isOnline){
    ++request;
    if(!isOnline){
      window.partitionUI?.hide();
      if(distribution?.loading)distribution=null;
      columnsOpen(false);
      scene = null;
      if(pane==="detail")renderPane(previous);
      clearMap();
    }else{
      if(active())loadFootprints(onlinePage);
      if(pane==="analysis")overview();
      else if(pane==="download")picks();
    }
  }
  function controls(){
    const p = onlinePage, n = selected(), here = p?.items || [];
    badge("sq-count",n);
    const outside=p?.outside_selection?.length||0;
    $("sq-selected").textContent = "已勾选 "+n+" 景"+(outside?" · 筛选外 "+outside:"");
    const checked = here.filter(item=>item.selected).length;
    const check = $("sq-page-check");
    check.disabled = onlineBusy || !here.length;
    check.checked = !!checked && checked===here.length;
    check.indeterminate = checked>0 && checked<here.length;
    $("sq-conditions").disabled = $("online-conditions").disabled;
    $("sq-clear").disabled = $("online-clear-all").disabled;
    $("sq-save").disabled = $("batch-open").disabled;
    $("sq-query-next").hidden = !p?.total_loaded;
    $("sq-review").hidden = !p?.items.some(item=>item.footprint_status==="polar_preview_unverified");
    $("sq-review").disabled = $("online-review").disabled;
    $("sq-scene-known").disabled = $("sq-known").disabled = !p?.total_loaded || onlineBusy;
    if(!p && visible())$("fit-selected").hidden = true;
    scope.options[1].textContent="当前页（"+here.length+" 景）";
    scope.options[2].textContent="全部候选（"+(p?.total_loaded||0)+" 景）";
    const analysis=$("online-effective-status").value;
    const conflict=analysis==="scene_unknown"&&$("online-scene-rate").value!==""?"要查看整景成像率未知的影像，请清空整景成像率门槛。":
      analysis==="unknown"&&$("online-effective").value!==""?"要查看研究区覆盖未知的影像，请清空研究区有效覆盖门槛。":"";
    const thresholds=resultThresholds.filter(([,id])=>$(id).value!=="").map(([,id,label])=>label+" "+$(id).value+"%");
    const conditions=[...thresholds];
    if($("online-filter").value)conditions.push("编号含 "+$("online-filter").value);
    if($("online-relation").value!=="all")conditions.push($("online-relation").selectedOptions[0].textContent);
    if(analysis!=="all")conditions.push($("online-effective-status").selectedOptions[0].textContent);
    if(Object.keys(onlineConditions).length)conditions.push("高级条件 "+Object.keys(onlineConditions).length+" 项");
    const excluded=p?.excluded_by_threshold;
    $("sq-filter-info").textContent = p ? [
      "匹配 "+p.matched+" / "+p.total_loaded+" 景 · 筛选保留原勾选",
      conditions.join(" · "), conflict,
      thresholds.length&&excluded?"其余条件匹配后，指标未知 "+excluded.unknown+" 景，未达门槛 "+excluded.below+" 景。未知不按 0% 计。":"",
      outside?"仍有 "+outside+" 景勾选在筛选外，点击「已勾选」核对。":""
    ].filter(Boolean).join(" · ") : "请先检索影像或打开历史检索。";
    $("sq-page").textContent = p?.matched?(Math.floor(p.offset/50)+1)+" / "+Math.ceil(p.matched/50):"—";
    const count = Object.keys(onlineConditions).length+[$("online-filter").value,...resultThresholds.map(([,id])=>$(id).value),
      $("online-relation").value!=="all",analysis!=="all"].filter(Boolean).length;
    badge("sq-filter-count",count);
    cart(downloadCart?.file_count||0);
    for(const b of document.querySelectorAll("#sq-detail [data-mark],#sq-picks [data-mark]"))b.disabled=onlineBusy;
    const run = $("sq-run-one");
    if(run)run.disabled = onlineBusy || !!running;
  }
  function cart(count){
    const outside=onlinePage?.outside_selection?.length||0;
    $("sq-pick-count").textContent = "勾选 "+selected()+" 景 · 已选文件 "+count+" 个"+
      (outside?" · 含筛选外 "+outside+" 景，保存时一并纳入":"");
    $("sq-save").disabled = $("batch-open").disabled;
  }
  function page(p){
    if(!active())return;
    loadFootprints(p);
    legend();
    if(pane==="analysis" && !running){
      analysisPage = null;
      if(!explicitScope && !analysisPage)scope.value = selected()?"selected":"page";
      overview();
    }
    if(pane==="detail" && scene){
      const row = p.items.find(item=>item.id===scene.id);
      if(row)preview(row);
    }
    if(pane==="download")picks();
  }
  $("sq-page-check").onchange = e=>{
    const on = e.target.checked;
    controls();
    $("online-"+(on?"select":"clear")+"-page").click();
  };
  $("sq-review").onclick = ()=>$("online-review").click();
  function showKnown(status){
    open("filter");
    $("online-effective-status").value=status;
    refreshResultFilters();
  }
  $("sq-known").onclick = ()=>showKnown("known");
  $("sq-scene-known").onclick = ()=>showKnown("scene_known");
  $("sq-clear").onclick = ()=>$("online-clear-all").click();
  $("sq-save").onclick = ()=>$("batch-open").click();
  $("sq-conditions").onclick = ()=>$("online-conditions").click();
  $("map-view").addEventListener("change",()=>requestAnimationFrame(legend));
  $("sq-outside").onchange=()=>picks(0);
  $("sq-prev").onclick = ()=>picks(Math.max(0,pickOffset-50));
  $("sq-next").onclick = ()=>picks(pickOffset+50);

  function locate(item){
    const index = onlinePage.items.findIndex(row=>row.id===item.id);
    const target = onlinePage.items[index] || {...item,scene_id:title(item)};
    if(target.footprint||footprintBounds(target))previewOnlineFootprint(target,$("online-results").children[index]);
    else {rememberMap();preview(target);}
  }
  function mark(item,value,text){
    const b = action(text,async()=>{
      if(onlineBusy)return;
      try{await selectOnline([item.id],value);}catch(error){fail(error);}
    });
    b.dataset.mark = item.id;
    b.disabled = onlineBusy;
    b.setAttribute("aria-label",text+" "+title(item));
    return b;
  }
  async function picks(offset=pickOffset){
    const ticket = ++request, root = $("sq-picks");
    $("sq-paging").hidden = true;
    const hiddenIds=onlinePage?.outside_selection||[];
    $("sq-outside-control").hidden=!hiddenIds.length;
    if(!hiddenIds.length)$("sq-outside").checked=false;
    const onlyOutside=$("sq-outside").checked;
    const total=onlyOutside?hiddenIds.length:selected();
    if(!active()||!selected()){
      root.replaceChildren(node("p","勾选表格中的影像，或通过智能选片生成候选清单。","sq-hint"));
      pickOffset = 0;
      return;
    }
    root.textContent = "正在读取勾选影像…";
    try{
      const data = onlyOutside?
        await api(onlineBase()+"/selection-review","POST",hiddenIds.slice(offset,offset+50)):
        await api(onlineBase()+"/selection?offset="+offset);
      if(ticket!==request)return;
      if(!data.items.length && offset)return picks(0);
      pickOffset = offset;
      root.replaceChildren();
      const outside=new Set(onlinePage?.outside_selection);
      for(const item of data.items){
        const row = node("div","","sq-pick-row");
        const link = action(title(item),()=>locate({...item,selected:true}),"sq-pick-link");
        link.title = footprintBounds(item)?"定位外接范围":item.footprint?"定位并查看影像":"查看分析详情";
        link.append(node("small",[outside.has(item.id)?"筛选外":"",(item.observed_at||"观测日期未知").slice(0,10),footprintLabel(item)].filter(Boolean).join(" · ")));
        row.append(link,mark(item,false,"取消勾选"));
        root.append(row);
      }
      const more=onlyOutside?offset+50<total:data.has_more;
      $("sq-paging").hidden = !offset && !more;
      $("sq-prev").disabled = !offset;
      $("sq-next").disabled = !more;
      $("sq-slice").textContent = offset+1+" – "+(offset+data.items.length)+" / "+total;
    }catch(error){if(ticket===request)root.textContent=error.message;}
  }

  function stats(pairs){
    const box = node("div","","sq-metrics");
    for(const [name,value] of pairs){
      const metric = node("div");
      metric.append(node("span",name),node("strong",pct(value)));
      box.append(metric);
    }
    return box;
  }
  function later(text){return node("p",text,"sq-hint");}
  function describe(meta){
    if(Number.isFinite(meta.coverage))return pct(meta.coverage);
    return ({unknown:"待核验",failed:"分析失败",partial:"部分分区"})[meta.status] || "未分析";
  }
  function detailActions(item,root){
    const row = node("div","","sq-row");
    if(typeof item.selected==="boolean")row.append(mark(item,!item.selected,item.selected?"取消勾选":"勾选影像"));
    if(footprintBounds(item))row.append(action("定位范围",()=>{
      try{editor.fitSearchBounds(footprintBounds(item));legend();}catch(error){fail(error);}
    }));
    else if(item.footprint)row.append(action("定位足迹",()=>{
      try{editor.fitSearch(item.footprint);legend();}catch(error){fail(error);}
    }));
    root.append(row);
  }
  async function preview(item){
    if(!active())return;
    const ticket = ++request;
    if(pane!=="detail")previous = pane;
    scene = item;
    clearMap();
    renderPane("detail");
    const root = $("sq-scene"), geo = item.region_relation?.coverage_percent;
    root.replaceChildren(node("h2",title(item)));
    const info = [item.instrument,item.observed_at?.replace("T"," ").slice(0,19),
      item.resolution_m!=null?Number(item.resolution_m.toPrecision(5))+" m/px":""].filter(Boolean);
    if(info.length)root.append(later(info.join(" · ")));
    footprintEvidence(item,root);
    detailActions(item,root);
    if(footprintBounds(item))return;
    const section = node("div","读取本地分析结果…","sq-block");
    root.append(section);
    try{
      if(!onlinePage.effective_key)throw Error("检索记录没有研究区。请先保存研究区，再分析有效覆盖。");
      const data = await api(onlineBase()+"/effective-view","POST",{ids:[item.id]});
      if(ticket!==request || !active())return;
      const entry = data.items[0], meta = entry.meta;
      section.replaceChildren(stats([[item.footprint_audit?.status==="estimated"?"估算几何覆盖":"几何覆盖",geo],["研究区有效覆盖",meta.coverage]]));
      if(entry.image && meta.registered)data.layers.preview=entry.image;
      if(Number.isFinite(meta.coverage)){
        section.append(later([meta.native_check?"本地抽样":"估算",meta.source,
          "采样间距 "+Number(data.grid.sample_m.toPrecision(4))+" m"].filter(Boolean).join(" · ")));
      }else{
        section.append(later(describe(meta)+" · "+(meta.reason||"点击下方按钮，检查影像在研究区内的有效像元。")));
      }
      section.append(window.effectiveUI.sceneSummary(meta));
      mapControls(section,data);
      const row = node("div","","sq-row");
      const complete=Number.isFinite(meta.coverage),recheck=complete||meta.status==="unknown"||meta.status==="failed";
      if(!complete||!Number.isFinite(meta.scene_rate)){
        const run = action(recheck?"重新分析此景":meta.status==="partial"?"补齐此景分区":"分析此景",
          ()=>window.effectiveUI.start("page",[item.id],undefined,recheck||undefined).catch(fail),complete?"":"primary");
        if(recheck)run.title="忽略此景缓存，重新分析研究区与整景。缺少本地结果时会读取官方预览。";
        run.id="sq-run-one";run.disabled=onlineBusy||!!running;
        row.append(run);
      }
      row.append(action("查看分析大图",()=>window.effectiveUI.show([item.id],false),
        Number.isFinite(meta.coverage)?"primary":""));
      section.append(row);
      if(running)section.append(later("分析进行中，可在「有效区分析」查看进度。"));
    }catch(error){if(ticket===request)section.textContent=error.message;}
  }
  function displayOverview(root,data){
    const {known,total,failed,unknown,pending,partial=0,coverage,overlap} = data;
    const card = node("div","","sq-overview");
    const sceneKnown=data.scene_known||0;
    $("sq-after").hidden = !known&&!sceneKnown;
    $("sq-known").hidden = !known;
    $("sq-scene-known").hidden = !sceneKnown;
    $("sq-about").hidden = !!known||!!sceneKnown;
    const status=$("ef-status");
    status.hidden = !!known && known===total && !partial && !failed && !running && !status.classList.contains("ef-error") &&
      status.dataset.paused!=="true" && status.dataset.retained!=="true";
    const counts = ["研究区完整 "+known+" / "+total+" 景",partial&&partial+" 部分完成",pending&&pending+" 未分析",unknown&&unknown+" 待核验",failed&&failed+" 失败"];
    card.append(node("strong",counts.filter(Boolean).join(" · ")));
    if(total>pending)card.append(later("整景有效成像率已知 "+sceneKnown+" / "+total+" 景"));
    if(known||partial){
      card.append(stats([[known<total?"已查有效覆盖下限":"合并有效覆盖",coverage],["重复覆盖",overlap]]));
      if(known<total)card.append(later("仅统计已有结果。"+(total-known)+" 景未完整核验，未知部分未计入覆盖。"));
      if(partial)card.append(later("仅统计已分析分区，当前百分比为全区覆盖下限。清除选块后继续分析，可补齐未查分区。"));
      card.append(later("占研究区面积 · "+Number(data.grid.sample_m.toPrecision(4))+" m 网格估算。重复覆盖指至少两景有效，不代表可构成立体像对。"));
    }else if(pending){
      card.append(later("尚无研究区覆盖结果。点击「分析有效区」开始，完成后地图会显示有效区域。"));
    }else if(failed||unknown){
      card.append(later("研究区有效覆盖率待核验。可查看下方单景原因，或展开「数据来源与重试」。"));
    }
    root.replaceChildren(card);
    if(known||partial)mapControls(root,data);
    if(!data.items.length)return;
    const list = node("div","","sq-list");
    list.append(node("h3","逐景研究区覆盖"),node("span","点击查看整景成像率和有效区域","muted"));
    if(total-pending>data.items.length)list.append(later("列出前 "+data.items.length+" 景。全部结果可在下方表格按研究区有效覆盖或整景有效成像率排序、筛选。"));
    for(const item of data.items){
      const link = action("",()=>locate(item),"sq-entry");
      link.dataset.scene=item.scene;
      link.append(node("span",item.scene),node("small",Number.isFinite(item.meta.coverage)?
          item.meta.native_check?"本地抽样":"估算":""),node("strong",describe(item.meta)),node("span","›"));
      const rate=window.effectiveUI.sceneRate(item.meta);
      link.title=[item.meta.reason||item.meta.source,"整景有效成像率 "+rate.label+rate.value].filter(Boolean).join(" · ");
      list.append(link);
    }
    root.append(list);
  }
  async function overview(){
    const root = $("sq-results"), kind = scope.value, ticket=++request;
    $("sq-after").hidden = true;
    $("sq-about").hidden = false;
    $("ef-status").hidden = false;
    clearMap();
    const pageIds = onlinePage?.items.map(item=>item.id)||[];
    const ids = kind==="page" ? (analysisPage||pageIds) : [];
    let note = "";
    if(!active())note="请先检索影像或打开历史检索。";
    else if(!onlinePage.effective_key)note="缺少研究区。请保存研究区后再分析。";
    else if(kind==="selected" && !selected())note="请先勾选影像，或改为分析当前页。";
    else if(kind==="page" && !ids.length)note="当前页没有候选影像，请调整筛选条件。";
    window.partitionUI?.scope(kind,ids,note);
    if(note){root.replaceChildren(later(note));return;}
    root.textContent="读取本地分析结果…";
    try{
      const data=await api(onlineBase()+"/effective-view","POST",{overview:true,scope:kind,ids});
      if(ticket!==request||!active())return;
      window.partitionUI?.results(data);
      displayOverview(root,data);
      if(analysisPage && analysisPage.join()!==pageIds.join()){
        root.prepend(action("正在查看上次分析的影像 · 切回当前页",()=>{analysisPage=null;overview();}));
      }
    }catch(error){if(ticket===request)root.replaceChildren(node("p",error.message,"sq-error"));}
  }
  scope.addEventListener("change",()=>{
    explicitScope = true; analysisPage = null;
    if(pane==="analysis" && active())overview();
  });
  function started(data,kind,ids){
    running = {job:data.id,kind,ids};
    $("ef-status").hidden = false;
    $("sq-after").hidden = true;
    if(pane==="analysis" && visible()){
      ++request;
      clearMap();
      $("sq-results").replaceChildren();
    }
  }
  function progress(info){
    if(info.running || info.error || info.stopped || info.retained || info.fallback)$("ef-status").hidden = false;
    if(info.running){
      running ||= {job:info.id,kind:info.scope,ids:[]};
      badge("sq-job",info.total?info.completed+"/"+info.total:"分析中");
    }
    const run = $("sq-run-one");
    if(run)run.disabled = onlineBusy || info.running;
  }
  function finished(data){
    if(running?.job!==data.id)return;
    const {kind,ids} = running;
    running = null;
    badge("sq-job",data.error?"异常":data.stopped?"已暂停":data.total?"本次结束 · "+data.known+"/"+data.total+" 景完整":"无待分析项");
    if(!active())return;
    if(pane==="detail" && scene && ids.includes(scene.id)){
      preview(scene);
      return;
    }
    if(document.querySelector("dialog[open]") && pane!=="analysis")return;
    if(kind==="retry_selected")scope.value="selected";
    if(kind!=="retry"&&kind!=="retry_selected"&&kind!=="pairs")scope.value = kind;
    explicitScope = true;
    analysisPage = kind==="page" && ids.length ? ids : null;
    open("analysis");
  }

  // Keep column visibility through refreshes, paging and sorting.
  const columnButton = $("sq-columns"), menu = $("sq-column-options");
  const table = $("online-table");
  const columns = {3:"观测时间",4:"分辨率",5:"入射 / 出射",6:"几何覆盖",7:"文件大小",8:"研究区有效覆盖",9:"整景有效成像率",10:"操作"};
  for(const [index,label] of Object.entries(columns)){
    const check=node("input"), wrap=node("label","","check");
    check.type="checkbox";check.dataset.column=index;check.checked=true;
    check.onchange=()=>table.classList.toggle("sq-hide-"+index,!check.checked);
    wrap.append(check,label);menu.append(wrap);
  }
  function columnsOpen(on){
    menu.hidden=!on;
    columnButton.setAttribute("aria-expanded",String(on));
  }
  columnButton.onclick=()=>columnsOpen(menu.hidden);
  for(const type of ["click","focusin"])document.addEventListener(type,event=>{
    if(!menu.hidden&&!menu.contains(event.target)&&!columnButton.contains(event.target))columnsOpen(false);
  });
  columnButton.parentElement.addEventListener("keydown",event=>{
    if(menu.hidden)return;
    if(event.key==="Escape"){event.stopPropagation();columnsOpen(false);columnButton.focus();}
  });
  window.searchWorkspace={controls,reset,page,open,view,rememberMap,preview,dismiss,legend,cart,started,progress,finished};
})();
