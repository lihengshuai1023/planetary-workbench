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
  let context=null,plan=null,edits=[],job=null,sequence=0;
  let dirty=false,blocked=false,loading=false,opened=false;
  let layer=null,view=null,box=null,listeners=[],tiles=new Map(),legendState="";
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
    el("info").textContent=[tile.known+"/"+tile.total+" 景完整",...counts,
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
    el("preview").textContent=opened?"收起分区":"预览分区";
    el("preview").setAttribute("aria-expanded",String(opened));
    el("plan").hidden=!opened||!plan;
    const n=selected.size;
    const resume=job?.stopped&&context?.scope===job.scope&&!dirty&&!!job.force===$("ef-force").checked&&!!job.local_only===$("ef-local").checked;
    $("ef-run").textContent=(resume?(job.force?"继续重算":"继续"):"分析")+(n?"所选 "+n+" 块":"有效区");
    if(!plan||!opened)return;
    el("toggle").disabled=el("box").disabled=locked;
    el("clear").disabled=locked||!n;
    el("split").disabled=locked||!n||n>256;
    el("merge").disabled=locked||n<2||n>256;
    el("undo").disabled=locked||!edits.length;
    el("contributors").hidden=!n||context?.scope==="selected";
    el("contributors").disabled=locked||![...selected].some(id=>tiles.get(id)?.hits);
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
    if(blocked||loading)return;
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
      if(!layer.getVisible()||box)return;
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
      el("selection").hidden=true;
      const extent=box.getGeometry().getExtent();
      layer.getSource().forEachFeatureIntersectingExtent(extent,feature=>{
        selected.add(feature.getId());
        el("pick").value=feature.getId();
      });
      stopBox();refresh();
    });
    editor.map.addInteraction(box);
    el("box").setAttribute("aria-pressed","true");
    refresh();
  };

  function clear(){
    ++sequence;
    el("selection").hidden=true;
    loading=false;plan=null;tiles.clear();selected.clear();
    removeLayer();
    note();
  }
  async function preview({locate=false,adjust=null}={}){
    if(!context)return;
    const ticket=++sequence;
    stopBox();
    loading=true;
    note("正在计算本地分区…");
    refresh();
    try{
      const options=adjust?{...plan.options,edits:adjust}:read();
      const data=await api(onlineBase()+"/partitions","POST",{...context,options});
      if(ticket!==sequence)return;
      const geometry=MoonMap.partitionGrid(data.grid,data.tiles);
      const focus=el("pick").value;
      if(adjust){selected.clear();el("selection").hidden=true;}
      plan=data;tiles=new Map(data.tiles.map(tile=>[tile.id,tile]));
      for(const id of selected)if(!tiles.has(id))selected.delete(id);
      dirty=!data.active;
      load(data.options);
      opened=true;
      el("summary").textContent=data.count+" 块 · "+Number(data.grid.sample_m.toPrecision(4))+" m 采样";
      el("budget").textContent="外扩 "+data.overlap_px+" 格 · "+data.workers+" 并行 · 预计 "+data.memory_mb_estimate+" MiB";
      el("pick").replaceChildren(...data.tiles.map(tile=>new Option(tile.id,tile.id)));
      if(tiles.has(focus))el("pick").value=focus;
      draw(geometry,locate);
      note(data.active?"":"预览方案将在开始分析时启用。全区汇总仍为原方案。");
    }catch(error){
      if(ticket===sequence)note(error.message,true);
    }finally{
      if(ticket===sequence){loading=false;refresh();}
    }
  }
  function change(){
    const wasEdited=!!edits.length;
    clear();dirty=true;opened=false;edits=[];
    updateFields();
    if(wasEdited)note("参数已改变，原来的手动分区已重置，请重新预览。");
    refresh();
  }
  el("mode").onchange=change;
  for(const input of fields)input.oninput=change;
  el("settings").onclick=()=>{
    el("options").hidden=!el("options").hidden;
    el("settings").setAttribute("aria-expanded",String(!el("options").hidden));
  };
  el("preview").onclick=()=>{
    if(opened){clear();opened=false;refresh();}
    else preview({locate:true});
  };
  el("recover").onclick=el("reset").onclick=()=>{load(null);change();preview({locate:true});};
  el("toggle").onclick=()=>toggle(el("pick").value);
  el("pick").onchange=updateInfo;
  el("locate").onclick=()=>fit(el("pick").value);
  el("fit").onclick=()=>fit();
  el("clear").onclick=()=>{stopBox();selected.clear();el("selection").hidden=true;refresh();};
  el("contributors").onclick=async()=>{
    if(!context||!plan||!selected.size||blocked||loading||onlineBusy)return;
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
    dirty=opened=blocked=false;
    job=null;
    el("options").hidden=true;
    el("settings").setAttribute("aria-expanded","false");
    load(null);
    refresh();
  }
  function scope(kind,ids,warning){
    if(warning){hide();clear();opened=false;refresh();return;}
    if(kind!==context?.scope)el("selection").hidden=true;
    context={scope:kind,ids};
    if(opened)preview();
    else refresh();
  }
  function results(data){
    if(!dirty&&!loading)load(data.partition_options);
  }
  function busy(lock,info){
    blocked=lock;job=info;
    if(blocked)stopBox();
    refresh();
  }
  function submission(){
    if(loading)throw Error("分区方案正在更新，请稍候");
    if(!context)throw Error("请先选择有影像的分析范围");
    return {options:plan?.options||read(),tile_ids:[...selected],ids:context.ids};
  }
  window.partitionUI={scope,results,busy,hide,reset,submission,legend};
})();
