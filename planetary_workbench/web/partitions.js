"use strict";
// 分区预览只读本地统计。分区方案与影像范围分别管理，开始分析才启用新方案。
(() => {
  const el=id=>$("ep-"+id);
  const fields=[...el("panel").querySelectorAll("input")];
  const selected=new Set(), statusNames={pending:"待分析",running:"分析中",done:"完成",
    failed:"失败",unknown:"待核验",partial:"部分完成"};
  const colors={pending:"#9edaff",running:"#56b0ff",done:"#44e5b0",failed:"#ff6856",
    unknown:"#dbafff",partial:"#ffa450",selected:"#ffab55"};
  const pct=n=>!Number.isFinite(n)?"—":n>0&&n<.01?"<0.01%":n>99.99&&n<100?">99.99%":Number(n.toFixed(2))+"%";
  let context=null,plan=null,edits=[],job=null,sequence=0,estimate="";
  function describePlan(options,count,sample,workers,memory){
    const title=options?.edits?.length?"手动调整":({grid:"按行列",size:"按边长"})[options?.mode]||"自动分区";
    const sampling=options?.sample_m?"指定采样":"自动采样";
    return title+" · "+count+" 块 · "+sampling+" "+Number(sample.toPrecision(4))+" m · "+workers+" 并行 · 预计 "+memory+" MiB";
  }
  let dirty=false,blocked=false,loading=false,opened=false;
  let stale=false,planScope="";
  let loadedOptions=null,layoutCheck=null;
  const scopeName={page:"列表范围",selected:"已勾选",all:"全部候选"};
  const scopeCount=()=>context?.scope==="page"?context.ids.length:
    context?.scope==="selected"?onlinePage?.selected_count:onlinePage?.total_loaded;
  const scopeLabel=()=>scopeName[context.scope]+" "+scopeCount()+" 景";
  let layer=null,view=null,box=null,listeners=[],tiles=new Map(),legendState="";
  // Compare the original integer core windows. Read halos and corner contacts
  // do not join distinct regions. Grow each group from its top-left member.
  function clusters(items,limit){
    items=[...items].sort((a,b)=>a.window[1]-b.window[1]||a.window[0]-b.window[0]);
    const remaining=new Set(items);
    const groups=[];
    for(const seed of items){
      if(!remaining.delete(seed))continue;
      const queue=[seed];
      for(let i=0;i<queue.length&&(!limit||queue.length<limit);i++){
        const [x,y,w,h]=queue[i].window;
        for(const t of remaining){
          const [l,b,u,v]=t.window;
          const dx=Math.min(x+w,l+u)-Math.max(x,l),dy=Math.min(y+h,b+v)-Math.max(y,b);
          if((dx===0&&dy>0)||(dy===0&&dx>0)){
            remaining.delete(t);
            queue.push(t);
            if(queue.length===limit)break;
          }
        }
      }
      groups.push(queue.map(t=>t.id));
    }
    return groups;
  }
  let batch=null;
  function discardGroups(){
    batch=null;
    el("parts").hidden=true;
    el("part").replaceChildren();
    el("part-note").textContent="按共享边划分选块。选好一组后，可单独分析、选片或生产。不会自动启动。";
  }
  function describeGroup(){
    if(!batch)return;
    const i=+el("part").value,ids=batch.groups[i];
    const applied=ids.length===selected.size&&ids.every(id=>selected.has(id));
    const current=applied?"当前使用第 "+(i+1)+" 组（"+ids.length+" 块）。":
      "当前仍选 "+selected.size+" 块。第 "+(i+1)+" 组仅供预览，点击「仅选此组」才会替换选块。";
    el("part-note").textContent=batch.original.length+" 块分为 "+batch.groups.length+" 组。"+current+
      "各组共用格网。手动增减选块后需重新分组。";
  }
  function divide(){
    if(!plan||stale||blocked||loading)return;
    const original=batch?.original||[...selected];
    if(original.length<2)return;
    const wanted=new Set(original);
    const groups=clusters(plan.tiles.filter(t=>wanted.has(t.id)),Number(el("limit").value));
    batch={original,groups,grid:plan.grid.key,windows:original.map(id=>tiles.get(id).window.join())};
    el("part").replaceChildren(...groups.map((ids,i)=>new Option(`第 ${i+1} 组 · ${ids.length} 块 · ${ids[0]}`,i)));
    const match=groups.findIndex(ids=>ids.length===selected.size&&ids.every(id=>selected.has(id)));
    const nearby=groups.findIndex(ids=>ids.some(id=>selected.has(id)));
    el("part").value=String(match>=0?match:Math.max(0,nearby));
    el("parts").hidden=false;
    describeGroup();
  }
  function chooseGroup(restore){
    if(!batch||stale||blocked||loading||!plan)return;
    const ids=restore?batch.original:batch.groups[+el("part").value];
    if(!ids?.length||ids.some(id=>!tiles.has(id)))return;
    stopBox();
    selected.clear();
    for(const id of ids)selected.add(id);
    el("selection").hidden=true;
    el("pick").value=ids[0];
    if(restore)discardGroups();
    else describeGroup();
    refresh();
  }
  el("divide").onclick=divide;
  el("limit").onchange=divide;
  el("part").onchange=describeGroup;
  el("choose").onclick=()=>chooseGroup(false);
  el("revert").onclick=()=>chooseGroup(true);
  function note(text="",error=false){
    el("recover").hidden=!error;
    el("note").hidden=!text;
    el("note").textContent=text;
    el("note").classList.toggle("sq-error",error);
  }
  function updateFields(){
    el("grid").hidden=el("mode").value!=="grid";
    el("size").hidden=el("mode").value!=="size";
  }
  function load(options){
    loadedOptions=options;
    edits=options?.edits||[];
    el("mode").value=options?.mode||"auto";
    for(const input of fields)input.value=options?.[input.id.slice(3)]??input.defaultValue;
    updateFields();
  }
  function read(){
    if(!dirty)return undefined;
    const options={mode:el("mode").value,edits};
    for(const input of fields){
      if(input.closest(".ep-fields").hidden)continue;
      if(!input.checkValidity()){
        el("settings-panel").open=true;
        if(el("options").hidden&&el("options").contains(input))el("settings").click();
        input.reportValidity();
        throw Error("请核对"+input.parentElement.textContent.trim()+"的范围");
      }
      options[input.id.slice(3)]=input.valueAsNumber;
    }
    return options;
  }
  function status(tile){
    const current=job?.running&&job.scope===context?.scope&&job.tile_status?.[tile.id];
    return current||(tile.failed?"failed":tile.known===tile.total?"done":
      tile.known||tile.partial?"partial":tile.unknown?"unknown":"pending");
  }
  function updateInfo(){
    const tile=tiles.get(el("pick").value);
    if(!tile)return;
    el("toggle").textContent=selected.has(tile.id)?"取消":"选中";
    const counts=Object.entries({partial:"部分",pending:"未查",unknown:"待核验",failed:"失败"})
      .filter(([name])=>tile[name]).map(([name,label])=>tile[name]+" "+label);
    el("info").textContent="本块 · "+[tile.known+"/"+tile.total+" 景完整",...counts,
      Number.isFinite(tile.hits)&&tile.known+tile.partial?"有效贡献 "+tile.hits+" 景":"",
      Number.isFinite(tile.coverage)?(tile.known<tile.total?"已查下限 ":"有效 ")+pct(tile.coverage)+"，重复 "+pct(tile.overlap):""]
      .filter(Boolean).join(" · ");
  }
  function legend(){
    if(!layer?.getVisible())return [];
    const labels=[["分区",colors.pending]];
    if(selected.size)labels.push(["已选 "+selected.size+" 块",colors.selected]);
    return labels;
  }
  function updateLegend(){
    const state=JSON.stringify(legend());
    if(state===legendState)return;
    legendState=state;
    window.searchWorkspace?.legend();
  }
  function refresh(){
    const locked=blocked||loading;
    for(const input of fields)input.disabled=locked;
    el("mode").disabled=el("reset").disabled=el("recover").disabled=locked;
    el("preview").disabled=!context||loading||(!opened&&blocked&&!job?.running);
    el("preview").textContent=stale?"重新预览分区":opened?"收起分区":"预览分区";
    const showing=!!context&&opened&&!!plan&&!stale;
    el("preview").setAttribute("aria-expanded",String(showing));
    el("plan").hidden=!showing;
    el("contributors").disabled=locked||!showing||![...selected].some(id=>tiles.get(id)?.hits);
    const n=selected.size;
    el("islands").hidden=!showing||(!batch&&n<2);
    for(const id of ["divide","limit","choose","part","revert"])el(id).disabled=locked;
    el("smart").hidden=el("production").hidden=!showing||!n;
    el("smart").disabled=locked;
    el("smart").textContent="按选块智能选片（"+n+" 块）";
    el("production").disabled=locked;
    el("production").textContent="按选块生产（"+n+" 块）";
    const run=$("ef-run"),old=run.dataset.checkpoint==="true",force=$("ef-force").checked;
    const count=scopeCount()||0;
    run.disabled=locked||!context||!count||stale||!!layoutCheck;
    const extent=n?"所选 "+n+" 块":"全区";
    for(const [id,label,total] of [["ef-retry-selected","已勾选",onlinePage?.selected_count],
                                    ["ef-retry","全部",onlinePage?.total_loaded]]){
      $(id).disabled=locked||!context||!total||stale||!!layoutCheck;
      $(id).textContent="重试"+label+" "+(total||0)+" 景中的异常项 · "+extent;
      $(id).title="重试失败、研究区待核验、部分完成和整景采样中断的影像。整景足迹不全或投影已裁切时，请补齐资料后重新分析。";
    }
    const current=$("ef-current"),local=$("ef-local").checked;
    $("ef-source-note").textContent=local?"不读取官方预览，缺少依据时保留未知":"缺少本地影像时允许读取官方预览";
    current.hidden=!!job?.running||(!old&&!force)||!context;
    const blocks=n?extent+"（"+[...selected].slice(0,3).join("、")+(n>3?" 等":"")+"）":extent;
    current.textContent=!context?"":"当前 · "+scopeLabel()+" · "+blocks+
      (local?" · 仅本地":" · 允许官方预览")+(force?" · 强制重算":" · 复用缓存");
    const historical=onlinePage?.effective_current===false;
    const area=historical&&window.matchesDraftSearch?.(onlinePage)?"草稿范围":"旧区";
    run.textContent=force&&context?(historical?"重算"+area+" ":"忽略缓存重算 ")+count+" 景":
      historical?"分析"+area+(n&&context?" "+n+" 块":""):
      old?"按当前范围分析":n&&context?"分析所选 "+n+" 块":"分析有效区";
    el("estimate").textContent=!context||job?.running?"":layoutCheck?"预算或外扩已改，请先预览并核对自动分区。":stale?
      (loading?"分区统计更新中…":"分区统计更新失败，请展开「查看与调整分区」重新预览。"):(plan?
      describePlan(plan.options,plan.count,plan.grid.sample_m,plan.workers,plan.memory_mb_estimate):
      dirty?"分区已修改，请预览以更新资源估算":estimate)+(n?" · 仅分析"+blocks:"");
    if(!showing)return;
    el("toggle").disabled=el("box").disabled=locked;
    el("clear").disabled=locked||!n;
    el("split").disabled=locked||!n||n>256;
    el("merge").disabled=locked||n<2||n>256;
    el("undo").disabled=locked||!edits.length;
    el("contributors").hidden=!n||context?.scope==="selected";
    el("hint").textContent=view!==editor.viewKey?"已切换投影，点击「定位全区」恢复网格。":
      box?"在地图拖出矩形以追加分区，再点框选退出。":job?.running?"进度按本次分析更新，块内覆盖在结束后刷新。":
      n?"已选 "+n+" 块，清除后分析全区。"+(n>256?"每次最多编辑 256 块。":""):
      "点击地图可多选。未选块时分析整个研究区。";
    for(const option of el("pick").options){
      const tile=tiles.get(option.value);
      const label=(selected.has(tile.id)?"✓ ":"")+tile.id+" · "+statusNames[status(tile)]+
        (Number.isFinite(tile.coverage)?" "+(tile.known<tile.total?"已查 ":"")+pct(tile.coverage):"");
      if(option.textContent!==label)option.textContent=label;
    }
    updateInfo();
    updateLegend();
    layer?.changed();
  }

  function stopBox(){
    if(box)editor.map.removeInteraction(box);
    box=null;
    el("box").setAttribute("aria-pressed","false");
  }
  function removeLayer(){
    stopBox();
    for(const key of listeners)ol.Observable.unByKey(key);
    listeners=[];
    if(layer){
      editor.map.removeLayer(layer);
      layer.dispose();
      layer=null;
      updateLegend();
    }
  }
  function fit(id){
    if(!layer)return;
    if(editor.viewKey!==view){
      $("map-view").value=view;
      editor.setView(view);
      $("pole-detail").hidden=["global","seam"].includes(view);
    }
    const src=layer.getSource();
    const extent=id?src.getFeatureById(id).getGeometry().getExtent():src.getExtent();
    editor.map.updateSize();
    editor.map.getView().cancelAnimations();
    editor.map.getView().fit(extent,{padding:[26,26,26,26]});
  }
  function toggle(id){
    if(blocked||loading||stale||!opened)return;
    discardGroups();
    el("selection").hidden=true;
    if(selected.has(id))selected.delete(id);
    else selected.add(id);
    el("pick").value=id;
    refresh();
  }
  function draw(geometry,locate){
    removeLayer();
    view=geometry.view;
    const source=new ol.source.Vector({features:geometry.features,wrapX:false});
    const styles=new Map();
    layer=new ol.layer.Vector({source,properties:{name:"effective-partitions"},declutter:true,
      style:(feature,res)=>{
        const id=feature.getId(),s=status(tiles.get(id)),chosen=selected.has(id);
        const extent=feature.getGeometry().getExtent();
        const label=ol.extent.getWidth(extent)/res>id.length*8+8&&ol.extent.getHeight(extent)/res>18?id:"";
        const key=[s,chosen,label].join("/");
        if(!styles.has(key)){
          const color=chosen?colors.selected:colors[s];
          styles.set(key,new ol.style.Style({
            zIndex:chosen?1:0,
            stroke:new ol.style.Stroke({color:chosen?colors.selected:colors.pending,width:chosen||s==="running"?2.5:1.2}),
            fill:new ol.style.Fill({color:color+(chosen?"47":s==="running"?"32":"0c")}),
            text:label?new ol.style.Text({text:label,font:"600 12px sans-serif",
              fill:new ol.style.Fill({color}),stroke:new ol.style.Stroke({color:"#102034",width:3})}):undefined
          }));
        }
        return styles.get(key);
      }});
    editor.map.addLayer(layer);
    listeners.push(editor.map.on("singleclick",event=>{
      if(!layer.getVisible()||box||!el("settings-panel").open)return;
      const feature=source.getFeaturesAtCoordinate(event.coordinate)[0];
      if(feature)toggle(feature.getId());
    }),editor.map.on("change:view",()=>{
      stopBox();layer.setVisible(editor.viewKey===view);refresh();
    }));
    layer.setVisible(editor.viewKey===view);
    if(locate)fit();
  }
  el("box").onclick=()=>{
    if(box){stopBox();refresh();return;}
    if(view!==editor.viewKey)fit();
    box=new ol.interaction.DragBox({condition:e=>e.originalEvent.button===0});
    box.once("boxend",()=>{
      const before=selected.size;
      const extent=box.getGeometry().getExtent();
      layer.getSource().forEachFeatureIntersectingExtent(extent,feature=>{
        if(selected.has(feature.getId()))return;
        selected.add(feature.getId());
        el("pick").value=feature.getId();
      });
      if(selected.size>before){
        discardGroups();
        el("selection").hidden=true;
      }
      stopBox();refresh();
    });
    editor.map.addInteraction(box);
    el("box").setAttribute("aria-pressed","true");
    refresh();
  };

  function clear(keep=false){
    ++sequence;
    if(!keep)discardGroups();
    el("selection").hidden=true;
    loading=stale=false;plan=null;tiles.clear();
    if(!keep){selected.clear();layoutCheck=null;}
    removeLayer();
    note();
  }
  async function preview({locate=false,adjust=null}={}){
    if(!context)return;
    const ticket=++sequence;
    const reveal=opened||locate||!!adjust,source=scopeLabel();
    if(locate||adjust)el("settings-panel").open=true;
    stopBox();
    // 切换候选范围时立即撤下旧统计和地图。编辑失败时仍可在原范围纠正选块。
    if(plan&&!adjust){
      stale=true;
      removeLayer();
      el("selection").hidden=true;
    }
    try{
      // 切换影像范围只更新统计。另一窗口可能已启用不同的行列，块号必须随原方案一起保留。
      const pinned=!adjust&&selected.size>0&&plan!==null;
      const options=adjust?{...plan.options,edits:adjust}:pinned?plan.options:read();
      loading=true;
      note("正在计算本地分区…");
      refresh();
      // 自动分区可能受内存和外扩影响。已有拆并或选块必须对应原来的核心范围。
      if(layoutCheck&&!layoutCheck.grid){
        const previous=await api(onlineBase()+"/partitions","POST",{...context,options:layoutCheck.options});
        if(ticket!==sequence)return;
        layoutCheck=previous;
      }
      const data=await api(onlineBase()+"/partitions","POST",{...context,options});
      if(ticket!==sequence)return;
      if(layoutCheck&&(layoutCheck.grid.key!==data.grid.key||layoutCheck.rows!==data.rows||layoutCheck.cols!==data.cols))
        throw Error("新预算或外扩会改变自动分区，已暂停沿用原选块。请还原参数，或恢复自动并重新选块。");
      const nextTiles=new Map(data.tiles.map(tile=>[tile.id,tile]));
      if(batch&&!adjust&&(batch.grid!==data.grid.key||batch.original.some((id,i)=>
        nextTiles.get(id)?.window.join()!==batch.windows[i]))){
        stale=true;
        throw Error("核心分区已变化，原分组未应用。请还原分区参数，或恢复自动并重新选块。");
      }
      if(pinned&&(data.grid.key!==plan.grid.key||(batch?.original||[...selected]).some(id=>
        !nextTiles.has(id)||tiles.get(id)?.window.join()!==nextTiles.get(id).window.join())))
        throw Error("选块与当前网格不符，请重新设置分区。");
      const geometry=reveal?MoonMap.partitionGrid(data.grid,data.tiles):null;
      const focus=el("pick").value;
      if(adjust){discardGroups();selected.clear();el("selection").hidden=true;}
      layoutCheck=null;plan=data;tiles=nextTiles;
      dirty=!data.active;
      load(data.options);
      opened=reveal;
      el("summary").textContent=data.count+" 块 · "+Number(data.grid.sample_m.toPrecision(4))+" m 采样";
      el("budget").textContent="外扩 "+data.overlap_px+" 格 · "+data.workers+" 并行 · 预计 "+data.memory_mb_estimate+" MiB";
      el("pick").replaceChildren(...data.tiles.map(tile=>new Option(tile.id,tile.id)));
      if(tiles.has(focus))el("pick").value=focus;
      if(reveal)draw(geometry,locate);
      stale=false;planScope=source;
      note(data.active?"":"预览方案将在开始分析时启用。全区汇总仍为原方案。");
    }catch(error){
      if(ticket===sequence)note((stale?"上次统计（"+planScope+"）已隐藏。请重新预览当前范围。":"")+error.message,true);
    }finally{
      if(ticket===sequence){loading=false;refresh();}
    }
  }
  function change(event){
    const changed=event?.target?.id;
    const wasEdited=!!edits.length||!!selected.size;
    const keep=wasEdited&&["ep-workers","ep-batch_size","ep-memory_mb","ep-overlap_m"].includes(changed);
    if(keep&&el("mode").value==="auto"&&["ep-memory_mb","ep-overlap_m"].includes(changed))
      layoutCheck??=plan||{options:loadedOptions};
    clear(keep);dirty=true;opened=false;
    if(!keep)edits=[];
    updateFields();
    if(keep)note("已保留手动调整和选块。"+(layoutCheck?"请预览并核对自动分区。":"预览可更新资源估算。"));
    else if(wasEdited)note("分区方式或尺寸已变，已清除手动调整和选块，请重新预览。");
    refresh();
  }
  el("mode").onchange=change;
  for(const input of fields)input.oninput=change;
  el("settings").onclick=()=>{
    el("options").hidden=!el("options").hidden;
    el("settings").setAttribute("aria-expanded",String(!el("options").hidden));
  };
  el("preview").onclick=()=>{
    if(opened&&!stale){removeLayer();opened=false;refresh();}
    else preview({locate:true});
  };
  el("recover").onclick=el("reset").onclick=()=>{load(null);change();preview({locate:true});};
  el("toggle").onclick=()=>toggle(el("pick").value);
  el("pick").onchange=updateInfo;
  el("locate").onclick=()=>fit(el("pick").value);
  el("fit").onclick=()=>fit();
  el("clear").textContent="清除选块，分析全区";
  el("clear").onclick=()=>{stopBox();discardGroups();selected.clear();el("selection").hidden=true;refresh();};
  function productionScope(){
    if(!plan||!selected.size||stale||loading||onlinePage?.effective_current===false)return null;
    return {options:plan.options,tile_ids:[...selected],grid_key:plan.grid.key};
  }
  el("smart").onclick=()=>{
    const scope=productionScope();
    if(!context||blocked||loading)return;
    if(!scope)return note("请按已保存的研究区重新检索并预览分区。",true);
    window.selectionUI.forPartition(scope);
  };
  el("production").onclick=()=>{
    if(!context||blocked||loading)return;
    try{
      const scope=productionScope();
      if(!scope)throw Error("分区与当前任务范围不一致，请按已保存的研究区重新检索并预览。");
      window.productionUI.usePartition(scope);
    }catch(error){note(error.message,true);}
  };
  el("contributors").onclick=async()=>{
    if(!context||!plan||!opened||stale||!selected.size||blocked||loading||onlineBusy)return;
    const epoch=onlineEpoch,base=onlineBase();
    const payload={...context,options:plan.options,tile_ids:[...selected],grid_key:plan.grid.key};
    const message=el("selection");
    message.textContent="正在核对所选块内的有效像元…";
    message.hidden=false;
    onlineBusy=true;onlineControls();
    try{
      const result=await api(base+"/partition-selection","POST",payload);
      if(epoch!==onlineEpoch||base!==onlineBase())return;
      await loadOnlinePage();
      if(epoch!==onlineEpoch||base!==onlineBase())return;
      const tip="所选块内 "+result.matched+" 景有贡献"+(result.partial?"，其中 "+result.partial+" 景仅部分分析":"")+
        "。合计勾选 "+result.selected_count+" 景，可在「下载准备」核对。";
      message.textContent=tip;
      if(result.selected_count){
        const link=node("button","核对下载准备");
        link.type="button";
        link.onclick=()=>window.searchWorkspace.open("download");
        message.append(link);
      }
      onlineMessage(tip);
    }catch(error){
      if(epoch===onlineEpoch&&base===onlineBase())message.textContent=error.message;
    }finally{
      if(epoch===onlineEpoch){onlineBusy=false;onlineControls();}
    }
  };
  for(const action of ["split","merge"])el(action).onclick=()=>
    preview({adjust:[...edits,{action,ids:[...selected]}]});
  el("undo").onclick=()=>preview({adjust:edits.slice(0,-1)});
  $("ef-local").addEventListener("change",refresh);
  $("ef-force").addEventListener("change",refresh);

  function hide(){
    ++sequence;
    loading=false;context=null;removeLayer();
  }
  function reset(){
    hide();clear();
    dirty=opened=blocked=false;estimate="";
    el("settings-panel").open=false;
    job=null;
    el("options").hidden=true;
    el("settings").setAttribute("aria-expanded","false");
    load(null);
    refresh();
  }
  function scope(kind,ids,warning){
    if(warning){hide();note();refresh();return;}
    if(kind!==context?.scope)el("selection").hidden=true;
    context={scope:kind,ids};
    if(opened||selected.size)preview();
    else{plan=null;stale=false;refresh();}
  }
  function results(data){
    if(!dirty&&!loading&&!selected.size)load(data.partition_options);
    const a=data.partition_estimate;
    estimate=a?.error||(!a?"":describePlan(data.partition_options,a.count,data.grid.sample_m,a.workers,a.memory_mb));
    refresh();
  }
  el("settings-panel").ontoggle=()=>{if(!el("settings-panel").open)stopBox();};
  function busy(lock,info){
    blocked=lock;job=info;
    if(blocked)stopBox();
    refresh();
  }
  function submission(){
    if(loading)throw Error("分区方案正在更新，请稍候");
    if(!context||!scopeCount())throw Error("请先选择有影像的分析范围");
    if(layoutCheck)throw Error("预算或外扩已改，请先预览并核对自动分区。");
    if(stale)throw Error("分区统计未更新，请重新预览当前范围");
    return {options:plan?.options||read(),tile_ids:[...selected],ids:context.ids};
  }
  window.partitionUI={scope,results,busy,hide,reset,submission,legend,productionScope};
})();
