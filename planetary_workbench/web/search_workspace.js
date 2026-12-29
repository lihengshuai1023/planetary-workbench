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
  const checkedScenes = new WeakMap();
  let pane = "query", previous = "query", scene = null, pickOffset = 0;
  let request = 0, explicitScope = false, running = null, analysisPage = null;
  let layers = [], opacity = .86, priorMap = null, footprintOpacity = null;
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
      const items=[],centers=[];
      let offset=summary.available||summary.centers?0:null;
      while(offset!==null){
        const batch=await api(base+"/footprints?offset="+offset+"&key="+encodeURIComponent(entry.key));
        if(!live())return;
        if(batch.key!==entry.key||batch.offset!==offset||
           batch.next_offset!==null&&(!Number.isInteger(batch.next_offset)||batch.next_offset<=offset))
          throw Error("当前勾选已变化，请刷新后重试");
        items.push(...batch.items);
        centers.push(...(batch.centers||[]));
        entry.loaded=items.length+centers.length;
        offset=batch.next_offset;
        if(offset!==null)legend();
      }
      if(items.length!==summary.available||centers.length!==(summary.centers??0))
        throw Error("足迹或中心数量已变化，请刷新检索或重试");
      editor.setSearch(items,centers);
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
      box.append(node("span","加载勾选位置 "+info.loaded+" / "+(summary.available+(summary.centers||0))));
      return;
    }
    if(info?.error){
      const button=action("足迹加载失败 · 重试",()=>loadFootprints(onlinePage,true));
      button.title=info.error;box.append(button);return;
    }
    const n=editor.searchProducts?.length||0,missing=selected()-n;
    const data=editor.searchDistribution,estimated=editor.estimatedCount||0;
    const centers=editor.searchCenters?.length||0,total=summary?.center_total??centers;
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
      const scope=total>centers?"前 "+centers+" / 共 "+total:centers;
      const center=action("",()=>{
        try{
          editor.fitCenters();
          $("pole-detail").hidden=["global","seam"].includes(editor.viewKey);
          legend();
          status("已定位 "+scope+" 景目录中心 · 足迹待核验，中心点不计入覆盖率");
        }catch(error){fail(error);}
      });
      center.append(key("定位 "+scope+" 景目录中心（非足迹）","#ffbe48"));
      center.title=(total>centers?"按来源顺序限量显示。":"")+"中心可能在研究区外，不计入覆盖率";
      box.append(center);
    }
    if((centers||n)&&missing>total)box.append(node("span",(missing-total)+" 景无位置"));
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
    // 多景足迹叠加会盖住有效像元。仅在显示分析图层时淡化足迹。
    if(editor?.searchLayer){
      const showing=visible()&&opacity>0&&layers.some(id=>options.get(id))&&editor.analysisGroup.getVisible();
      if(showing&&footprintOpacity===null){
        footprintOpacity=editor.searchLayer.getOpacity();
        editor.searchLayer.setOpacity(footprintOpacity*.16);
      }else if(!showing&&footprintOpacity!==null){
        editor.searchLayer.setOpacity(footprintOpacity);
        footprintOpacity=null;
      }
    }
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
    if(pane==="detail"&&onlinePage.effective_current===false){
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
    fitColumns();
    for(const id of panes)$("sq-"+id).hidden = id!==pane;
    for(const b of tabs)b.setAttribute("aria-pressed",String(b.dataset.sqTab===(pane==="detail"?previous:pane)));
    inspector.scrollTop = 0;
  }
  function open(next,options={}){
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
      if(options.selected&&!running&&selected()){
        scope.value="selected";explicitScope=true;analysisPage=null;
      }else if(!explicitScope && !running)scope.value=selected()?"selected":"page";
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
    for(const id of ["sq-scene","sq-picks"])$(id).replaceChildren();
    clearOverview();
    clearMap();
  }
  function view(isOnline){
    ++request;
    if(!isOnline){
      if($("workspace").dataset.view==="manifest-panel")cart(downloadCart?.file_count||0);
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
  function updatePageScope(){
    const count=analysisPage?.length??onlinePage?.items.length??0;
    scope.options[1].textContent=(analysisPage?"本次分析":"当前页")+"（"+count+" 景）";
  }
  function adjustFilterScope(page){
    const {geometry,analysis}=onlineScopeSupport(page);
    const relation=$("online-relation"),sort=$("online-order");
    const name=geometry?"轮廓关系":"足迹状态";
    $("sq-relation-name").textContent=name;
    relation.setAttribute("aria-label",name);
    for(const option of relation.options){
      option.hidden=!geometry&&!option.selected&&option.value!=="all"&&!option.value.startsWith("footprint_");
    }
    for(const option of sort.options){
      const k=option.dataset.column,purpose=["dom","dem"].includes(option.value);
      if(purpose){
        option.dataset.originalLabel??=option.textContent;
        option.textContent=analysis?option.dataset.originalLabel:option.value.toUpperCase()+" 初筛 · 暂按分辨率";
      }
      option.hidden=!option.selected&&(!geometry&&["coverage","relation"].includes(k)||
        !analysis&&(purpose||["effective","scene_rate"].includes(k)));
    }
    $("online-review").hidden=!geometry;
    const show=(id,enabled,empty="")=>{
      const field=$(id);
      field.parentElement.hidden=!enabled&&field.value===empty;
    };
    show("online-coverage",geometry);
    show("online-effective",analysis);
    show("online-scene-rate",analysis);
    show("online-effective-status",analysis,"all");
    $("sq-rate-help").hidden=!analysis;
    const hint=$("sq-filter-scope");
    hint.hidden=geometry;
    if(!geometry)hint.textContent=missingOnlineAreaFilter(page)?"之前的区域条件仍在生效。可单独清除，保留其他筛选和勾选。":analysis?"本次未按研究区筛选。有效区分析使用已保存的研究区。":
      "可按日期、分辨率和观测角度筛选。需要比较覆盖时再设置研究区。";
    $("sq-filter").classList.toggle("no-analysis",!analysis);
  }
  function controls(){
    const p = onlinePage, n = selected(), here = p?.items || [];
    adjustFilterScope(p);
    $("sq-filter").classList.toggle("empty-search",!p?.total_loaded);
    $("sq-filter-query").hidden=!!p?.total_loaded;
    $("sq-filter-query").disabled=onlineBusy;
    $("sq-filter-query").textContent=p?"调整检索条件":"去检索影像";
    const recovery=$("sq-overview").querySelector(".sq-recover");
    if(recovery)recovery.disabled=onlineBusy;
    if($("sq-check-pair"))$("sq-check-pair").disabled=onlineBusy||n!==2;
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
    $("sq-clear").textContent = $("online-clear-all").textContent;
    $("sq-clear").title = $("online-clear-all").title;
    $("sq-query-next").hidden = !p?.total_loaded;
    $("sq-review").hidden = !p?.items.some(item=>item.footprint_status==="polar_preview_unverified");
    $("sq-review").disabled = $("online-review").disabled;
    $("sq-scene-known").disabled = $("sq-known").disabled = !p?.total_loaded || onlineBusy;
    if(!p && visible())$("fit-selected").hidden = true;
    updatePageScope();
    scope.options[2].textContent="全部候选（"+(p?.total_loaded||0)+" 景）";
    const filters=p?.filters||{},analysis=filters.effective_status||"all";
    const conflict=!p?.unknownReturn&&onlineThresholdConflict(filters);
    const thresholds=resultThresholds.filter(([key])=>filters[key]!=null).map(([key,,label])=>label+" "+filters[key]+"%");
    const conditions=[...thresholds];
    const labelOf=(id,value)=>Array.from($(id).options).find(o=>o.value===value)?.textContent;
    if(filters.q)conditions.push("编号含 "+filters.q);
    if(filters.relation&&filters.relation!=="all")conditions.push(labelOf("online-relation",filters.relation));
    if(analysis!=="all")conditions.push(labelOf("online-effective-status",analysis));
    const advanced=Object.keys(filters.conditions||{}).length;
    if(advanced)conditions.push("高级条件 "+advanced+" 项");
    const excluded=p?.excluded_by_threshold;
    $("sq-order-note").hidden=!p?.rank_note;
    $("sq-order-note").textContent=p?.rank_note||"";
    $("sq-filter-info").textContent = !p?.total_loaded?emptySearchNote():[
      p.unknownReturn?"临时查看 "+p.matched+" 景。以下门槛至少一项未知，同一景只列一次。":
        "匹配 "+p.matched+" / "+p.total_loaded+" 景 · 筛选保留原勾选",
      conditions.join(" · "),
      !p.unknownReturn&&!conflict&&thresholds.length&&excluded?"其余条件匹配后，指标未知 "+excluded.unknown+" 景，未达门槛 "+excluded.below+" 景。未知不按 0% 计。":"",
      outside?"仍有 "+outside+" 景勾选在筛选外，点击「已勾选」核对。":""
    ].filter(Boolean).join(" · ");
    $("sq-page").textContent = p?.matched?(Math.floor(p.offset/50)+1)+" / "+Math.ceil(p.matched/50):"—";
    const singlePage=!p||(!p.offset&&!p.has_more&&p.matched<=50);
    for(const id of ["online-prev","online-next","sq-page"])$(id).hidden=singlePage;
    badge("sq-filter-count",conditions.length+Math.max(0,advanced-1));
    cart(downloadCart?.file_count||0);
    for(const b of document.querySelectorAll("#sq-detail [data-mark],#sq-picks [data-mark]"))b.disabled=onlineBusy;
    const run = $("sq-run-one");
    if(run)run.disabled = onlineBusy || !!running;
  }
  function emptySearchNote(){
    return onlinePage?"本次检索没有找到影像。试试放宽编号、日期或范围。":"还没有检索记录。请先检索影像或打开历史检索。";
  }
  // 表格仅持有当前页。跨页时复用已勾选列表返回的完整编号，不能仅凭数量判定一致。
  function checkedIds(page){
    if(!page?.selected_count)return [];
    if(checkedScenes.has(page))return checkedScenes.get(page);
    const ids=page.items.filter(item=>item.selected).map(item=>item.id).concat(page.outside_selection||[]);
    if(ids.length!==page.selected_count)return null;
    checkedScenes.set(page,ids);
    return ids;
  }
  const checkingScenes=new WeakSet();
  const staleSelection=page=>checkedScenes.get(page)===null;
  function refreshSelectionButton(page){
    const button=action("刷新勾选",async()=>{
      if(onlineBusy||page!==onlinePage)return;
      button.disabled=true;
      try{await loadOnlinePage();}
      catch(error){fail(error);}
      finally{button.disabled=false;}
    });
    return button;
  }
  async function readCheckedIds(page){
    if(checkingScenes.has(page))return;
    checkingScenes.add(page);
    try{
      const data=await api(onlineBase()+"/selection?offset=0");
      if(page!==onlinePage||page.id!==onlineSession)return;
      // null 表示已确认列表过期；在刷新前不能把同数的另一批景号存进旧页。
      checkedScenes.set(page,data.selection_key===page.selection_key&&data.selected_ids.length===page.selected_count?
        data.selected_ids:null);
      cart(downloadCart?.file_count||0);
    }catch{
      // 编号未读全时保留跨页提示，不能把总数相等当成同一批影像。
    }finally{checkingScenes.delete(page);}
  }
  function cart(count){
    const p=onlinePage, n=selected(), outside=p?.outside_selection?.length||0;
    const saved=downloadManifest?.task_id===current?.id&&downloadManifest?.search_id===onlineSession?downloadManifest:null;
    const ordinary=saved&&!saved.smart_selection&&!saved.series&&!saved.manual_pairs&&!saved.independent;
    const difference=saved?manifestDifference(saved):"";
    const sameCart=ordinary&&!difference;
    window.workbenchView?.manifestLayout?.(sameCart?saved.id:null,count);
    const ids=ordinary?checkedIds(p):null;
    const stale=staleSelection(p);
    if(ordinary&&!ids&&!stale&&$("workspace").dataset.view==="manifest-panel")readCheckedIds(p);
    const note=ordinary?(stale?"勾选已变化，请刷新后核对清单。":checkedScopeNote(saved,ids)):"";
    $("manifest-scope-note").hidden=!note;
    $("manifest-scope-note").textContent=note;
    if(ordinary&&stale)$("manifest-scope-note").append(" ",refreshSelectionButton(p));
    const warning=difference?difference+"。":saved?smartScopeNote(saved):"";
    $("sq-scope-note").textContent=warning+(stale?"":note);
    $("sq-scope-note").hidden=!$("sq-scope-note").textContent;
    const pending=count&&!sameCart;
    const shortcut=$("cart-shortcut"),recover=$("sq-prepare");
    shortcut.hidden=!pending;
    shortcut.classList.toggle("primary",!!pending&&!n&&(!saved||!!difference));
    $("sq-pick-count").hidden=!n&&!pending;
    $("sq-pick-count").textContent = "勾选 "+n+" 景"+
      (outside?"（含筛选外 "+outside+" 景）":"")+(pending?" · 待选 "+count+" 个文件":"");
    $("sq-save").hidden=$("sq-picked-heading").hidden=!n;
    $("sq-save").disabled = stale||$("batch-open").disabled;
    $("sq-save").textContent=sameCart&&!note?"更换产品或另存清单":"保存至下载清单";
    const prepareFirst=!!n&&(!saved||!!note||!!difference);
    $("sq-save").classList.toggle("primary",prepareFirst);
    $("download-receipt-open").classList.toggle("primary",!prepareFirst&&!difference);
    $("sq-save-hint").textContent=n?
      (sameCart&&!note?"当前勾选与清单景号一致。可直接核对已保存文件。":
       count?"保存时合并待选文件。取消影像勾选不会移除待选文件。":"先核对产品和标签，保存清单后再确认下载。"):
      pending?"取消影像勾选不会移除待选文件。核对文件后可直接保存清单。":
      saved?"":!p?.total_loaded?emptySearchNote():!p.matched?"当前筛选没有匹配的影像，且尚未勾选。":
      "还没有勾选影像。请在结果表左侧勾选要下载的影像。";
    $("sq-save-hint").hidden=stale||!$("sq-save-hint").textContent;
    recover.hidden=!!(n||count||saved);
    recover.disabled=onlineBusy;
    recover.textContent=!p?.total_loaded?(p?"调整检索条件":"去检索影像"):!p.matched?"调整筛选条件":
      p.items.length===1?"勾选当前这 1 景":"去列表勾选";
  }
  $("sq-filter-query").onclick=()=>$("online-empty-action").click();
  $("sq-prepare").onclick=()=>{
    if(onlineBusy||selected())return;
    if(!onlinePage?.total_loaded){$("online-empty-action").click();return;}
    if(onlinePage.items.length===1){$("online-select-page").click();return;}
    open("filter");
    if(onlinePage.matched)$("online-results").querySelector('input[type="checkbox"]')?.focus();
  };
  function page(p){
    if(!active())return;
    fitColumns();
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
    const ticket = ++request, root = $("sq-picks"),page=onlinePage;
    cart(downloadCart?.file_count||0);
    $("sq-paging").hidden = true;
    const hiddenIds=onlinePage?.outside_selection||[];
    $("sq-outside-control").hidden=!hiddenIds.length;
    if(!hiddenIds.length)$("sq-outside").checked=false;
    const onlyOutside=$("sq-outside").checked;
    const total=onlyOutside?hiddenIds.length:selected();
    if(!active()||!selected()){
      root.replaceChildren();
      pickOffset = 0;
      return;
    }
    const changed=()=>{
      checkedScenes.set(page,null);
      cart(downloadCart?.file_count||0);
      root.replaceChildren(later("勾选已变化，请刷新后核对影像。"),refreshSelectionButton(page));
    };
    if(staleSelection(page))return changed();
    root.textContent = "正在读取勾选影像…";
    try{
      const data = onlyOutside?
        await api(onlineBase()+"/selection-review","POST",hiddenIds.slice(offset,offset+50)):
        await api(onlineBase()+"/selection?offset="+offset);
      if(ticket!==request||page!==onlinePage)return;
      if(data.selection_key!==page.selection_key||(!onlyOutside&&data.selected_ids?.length!==page.selected_count))
        return changed();
      if(!onlyOutside){
        checkedScenes.set(page,data.selected_ids);
        cart(downloadCart?.file_count||0);
      }
      if(!data.items.length && offset)return picks(0);
      pickOffset = offset;
      root.replaceChildren();
      const outside=new Set(onlinePage?.outside_selection);
      for(const item of data.items){
        const row = node("div","","sq-pick-row");
        const link = action(title(item),()=>locate({...item,selected:true}),"sq-pick-link");
        link.title = footprintBounds(item)?"定位外接范围":item.footprint?"定位并查看影像":"查看分析详情";
        const utc=observationUTC(item.observed_at);
        if(utc)link.title+=" · "+utc;
        link.append(node("small",[outside.has(item.id)?"筛选外":"",utc?utc.slice(0,10):"观测日期未知",footprintLabel(item)].filter(Boolean).join(" · ")));
        row.append(link,mark(item,false,"取消勾选"));
        root.append(row);
      }
      const more=onlyOutside?offset+50<total:data.has_more;
      $("sq-paging").hidden = !offset && !more;
      $("sq-prev").disabled = !offset;
      $("sq-next").disabled = !more;
      $("sq-slice").textContent = offset+1+" – "+(offset+data.items.length)+" / "+total;
    }catch(error){
      if(ticket!==request||page!==onlinePage)return;
      if(error.status===409)return changed();
      root.textContent=error.message;
    }
  }

  function stats(pairs){
    const box = node("div","","sq-metrics");
    for(const [name,value,detail] of pairs){
      const metric = node("div");
      metric.append(node("span",name),node("strong",pct(value)));
      if(detail)metric.append(node("small",detail));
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
    const utc=observationUTC(item.observed_at);
    const info = [item.instrument,utc&&utc.replace("T"," ").slice(0,19)+" UTC",
      item.resolution_m!=null?Number(item.resolution_m.toPrecision(5))+" m/px":""].filter(Boolean);
    if(info.length){
      const summary=later(info.join(" · "));
      if(utc)summary.title=utc;
      root.append(summary);
    }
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
  function clearOverview(){
    for(const id of ["sq-overview","sq-coverage-layers","sq-entries"])$(id).replaceChildren();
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
    const counts = ["研究区完整核验 "+known+" / "+total+" 景",partial&&partial+" 部分完成",pending&&pending+" 未分析",unknown&&unknown+" 待核验",failed&&failed+" 失败"];
    card.append(node("strong",counts.filter(Boolean).join(" · ")));
    if(known||partial){
      card.append(stats([[known<total?"已查有效覆盖下限":"合并有效覆盖",coverage,"至少一景有效"],
        [known<total?"重复覆盖下限":"重复覆盖",overlap,"至少两景有效"]]));
      if(known<total)card.append(later("两项只计已查区域，"+(total-known)+" 景未完整核验。"+(partial?"清除选块可补齐未查分区。":"")));
      const pair=scope.value==="selected"&&total===2&&selected()===2;
      const guide=action(pair?"重叠就能成图吗？":"有重复覆盖就能立体成图吗？",window.pairConditions.guide,"pc-guide");
      guide.setAttribute("aria-haspopup","dialog");
      const row=node("div","","sq-row");
      row.append(guide);
      if(pair){
        const review=node("button","检查这两景");
        review.type="button";review.id="sq-check-pair";review.disabled=onlineBusy;
        review.title="按当前像对条件比较勾选的两景，不改变列表勾选";
        review.setAttribute("aria-haspopup","dialog");
        row.append(review);
      }
      card.append(row,later("均占研究区面积 · "+Number(data.grid.sample_m.toPrecision(4))+" m 网格估算"));
    }else if(pending){
      card.append(later(pending>50?"只需一组影像时，可用「智能选片」分批核验。":"尚无覆盖结果。分析后地图将显示有效区域。"));
    }else if(failed||unknown){
      card.append(later("研究区有效覆盖率待核验。可查看下方单景原因，或展开「数据来源与重试」。"));
    }
    card.append(later("整景有效成像率已知 "+sceneKnown+" / "+total+" 景"));
    root.replaceChildren(card);
    if(known||partial)mapControls($("sq-coverage-layers"),data);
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
    $("sq-entries").append(list);
  }
  async function overview(){
    const root = $("sq-overview"), kind = scope.value, ticket=++request;
    clearOverview();
    $("sq-after").hidden = true;
    $("sq-about").hidden = false;
    $("ef-status").hidden = false;
    clearMap();
    const pageIds = onlinePage?.items.map(item=>item.id)||[];
    const ids = kind==="page" ? (analysisPage||pageIds) : [];
    updatePageScope();
    let note = "";
    if(!active()||!onlinePage.total_loaded)note=emptySearchNote();
    else if(!onlinePage.effective_key)note="分析有效覆盖需要研究区。筛选影像、保存清单和按影像范围出图都可以直接继续。";
    else if(kind==="selected" && !selected())note="请先勾选影像，或切换分析范围。";
    else if(kind==="page" && !ids.length)note="当前页没有候选影像，请调整筛选条件。";
    $("sq-analysis").classList.toggle("empty-search",!onlinePage?.total_loaded&&!running);
    $("sq-analysis").classList.toggle("empty-scope",!!note&&!running);
    $("sq-analysis").classList.toggle("no-area",!!onlinePage?.total_loaded&&!onlinePage.effective_key&&!running);
    window.partitionUI?.scope(kind,ids,note);
    if(note){
      root.replaceChildren(later(note));
      if(!running){
        let label,fn;
        if(!onlinePage?.total_loaded){
          label=onlinePage?"调整检索条件":"去检索影像";fn=()=>$("online-empty-action").click();
        }else if(!onlinePage.effective_key){
          label=$("has-region").checked?"去当前区检索":"设置研究区";fn=()=>$("ef-current-region").click();
        }else if(kind==="selected"&&pageIds.length){
          label="切换到当前页（"+pageIds.length+" 景）";
          fn=()=>{scope.value="page";scope.dispatchEvent(new Event("change",{bubbles:true}));};
        }else{
          label="调整筛选条件";fn=()=>open("filter");
        }
        const button=action(label,fn,"sq-recover primary");
        button.disabled=onlineBusy;
        root.append(button);
      }
      return;
    }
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
    $("sq-analysis").classList.remove("empty-search","empty-scope");
    running = {job:data.id,kind,ids};
    if(["all","page","selected"].includes(kind)){
      scope.value=kind;
      analysisPage=kind==="page"&&ids.length?ids:null;
      updatePageScope();
    }
    if(kind==="page"&&onlinePage?.unknownReturn&&pane==="filter"&&visible()){
      explicitScope=true;
      renderPane("analysis");
    }
    $("ef-status").hidden = false;
    $("sq-after").hidden = true;
    if(pane==="analysis" && visible()){
      ++request;
      clearMap();
      clearOverview();
    }
  }
  function progress(info){
    if(info.running || info.error || info.stopped || info.retained || info.fallback)$("ef-status").hidden = false;
    if(info.running){
      if(running?.job!==info.id)started(info,info.scope,info.page_ids||[]);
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
    if(kind==="retry")scope.value="all";
    if(["all","page","selected"].includes(kind))scope.value = kind;
    explicitScope = true;
    analysisPage = kind==="page" && ids.length ? ids : null;
    open("analysis");
  }

  // Only automatic mode follows the workspace. A manual choice stays put on page, sort and tab changes.
  const columnButton = $("sq-columns"), menu = $("sq-column-options");
  const table = $("online-table");
  const columns = {3:"观测时间",4:"分辨率",5:"入射 / 出射角",6:"关系 / 几何覆盖",7:"文件大小",8:"研究区有效覆盖",9:"整景有效成像率",10:"操作"};
  const presets={auto:"自动",coverage:"看覆盖",angles:"看角度",all:"全部"};
  const columnSettings=new Map(),choices=node("div","","sq-column-views"),note=node("small","","muted");
  let widthInRem=Infinity,viewMode="auto";
  function showColumn(index,sorted){
    if(viewMode==="all")return true;
    if(viewMode==="angles")return [3,4,5,6,10].includes(index);
    if(viewMode==="coverage")return [4,6,8,9,10].includes(index);
    if(index===sorted)return true;
    const support=onlineScopeSupport();
    if(!support.geometry){
      if(index===6)return false;
      if(index===8||index===9)return support.analysis;
      if(index===5)return !support.analysis||widthInRem>=82;
      if(index===7)return !support.analysis&&widthInRem>=57||widthInRem>=80||pane==="download";
    }
    if(widthInRem<66&&(sorted===5||sorted===7)&&(index===3||index===9))return false;
    if(index===5)return widthInRem>=100;
    if(index===7)return widthInRem>=86||(pane==="download"&&widthInRem>=66);
    return true;
  }
  function fitColumns(){
    const hidden=[],sorted=(table.querySelector("th[aria-sort]")?.cellIndex??-1)+1;
    for(const [index,check] of columnSettings){
      if(viewMode!=="custom")check.checked=showColumn(index,sorted);
      table.classList.toggle("sq-hide-"+index,!check.checked);
      if(!check.checked)hidden.push(columns[index]);
    }
    table.dataset.columns=viewMode;
    table.classList.toggle("sq-dense",widthInRem<96&&hidden.length===0);
    for(const choice of choices.children)choice.setAttribute("aria-pressed",String(choice.dataset.view===viewMode));
    const sortHidden=sorted&&columnSettings.get(sorted)?.checked===false;
    note.textContent=sortHidden?"仍按隐藏列排序 · "+$("online-order").selectedOptions[0].textContent:
      ({auto:"随窗口和当前步骤调整，可单独勾选列。",coverage:"几何看足迹，研究区和整景分别计算有效占比。",
        angles:"这是单景角度。两景的交会角请到「立体像对」查看。",all:"小窗口分行显示数值。横向滚动仍可看到编号。",custom:"自定义显示 · 选「自动」可恢复。"}[viewMode]);
    columnButton.title=(presets[viewMode]||"自定义")+(hidden.length?" · 已隐藏 "+hidden.join("、"):"")+(sortHidden?" · "+note.textContent:"");
    columnButton.classList.toggle("has-hidden",viewMode!=="auto");
    columnButton.classList.toggle("sort-hidden",!!sortHidden);
    if(!menu.hidden)positionColumns();
  }
  for(const [key,label] of Object.entries(presets)){
    const choice=action(label,()=>{
      viewMode=key;fitColumns();columnsOpen(false);columnButton.focus();
    });
    choice.dataset.view=key;
    choices.append(choice);
  }
  menu.append(choices,note);
  for(const [index,label] of Object.entries(columns)){
    const check=node("input"), wrap=node("label","","check");
    check.type="checkbox";check.dataset.column=index;check.checked=true;
    columnSettings.set(Number(index),check);
    check.onchange=()=>{viewMode="custom";fitColumns();};
    wrap.append(check,label);menu.append(wrap);
  }
  if(window.ResizeObserver){
    new ResizeObserver(([entry])=>{
      if(!entry.contentRect.width)return;
      widthInRem=entry.contentRect.width/parseFloat(getComputedStyle(document.documentElement).fontSize);
      fitColumns();
    }).observe($("online-search-panel"));
    const first=table.querySelector("th"),scroller=table.closest(".table-wrap");
    const layout=new ResizeObserver(()=>{
      if(first.offsetWidth)table.style.setProperty("--sq-check",first.offsetWidth+"px");
      scroller.classList.toggle("sq-horizontal",scroller.scrollWidth>scroller.clientWidth);
    });
    for(const part of [first,table,scroller])layout.observe(part);
  }
  // Short split views have too little room below the toolbar for all the choices.
  if(menu.showPopover)menu.setAttribute("popover","manual");
  function positionColumns(){
    if(!menu.showPopover||menu.hidden)return;
    const box=columnButton.getBoundingClientRect(),below=innerHeight-box.bottom-8;
    const up=below<menu.scrollHeight+4&&box.top>below;
    menu.style.maxHeight=Math.max(100,up?box.top-12:below-4)+"px";
    menu.style.left=Math.max(8,Math.min(innerWidth-menu.offsetWidth-8,box.left-(menu.offsetWidth-box.width)/2))+"px";
    menu.style.top=(up?box.top-menu.offsetHeight-4:box.bottom+4)+"px";
  }
  window.addEventListener("resize",positionColumns);
  function columnsOpen(on){
    if(!on&&!menu.hidden)menu.hidePopover?.();
    menu.hidden=!on;
    columnButton.setAttribute("aria-expanded",String(on));
    if(on){menu.showPopover?.();positionColumns();}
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
