"use strict";
(() => {
  const el=id=>$("ef-"+id), dialog=$("effective-dialog");
  const fmt=(value,unit="")=>Number.isFinite(value)?value.toLocaleString("zh-CN",{maximumFractionDigits:2})+unit:"待核验";
  const titles={pending:"未分析",failed:"分析失败",unknown:"待核验"};
  const legend={valid:"有效像元",left:"左景有效",right:"右景有效",common:"共同有效",
    invalid:"无效 / 原因未知",unknown:"尚未核验",signal:"局部对比度",texture:"纹理候选",
    existing:"本地可用",added:"推荐新增",gap:"覆盖缺口",fillable:"当前候选可补",exhausted:"已知候选不足",nac:"仅 NAC",shadowcam:"仅 ShadowCam",both:"双源共有",
    noisy:"高频噪声风险",directional:"梯度方向单一",boundary:"外沿或内环无值",
    sharedRisk:"次数依赖共景",usablePair:"通过像对条件",poor:"成像条件不足",thin:"覆盖次数不足",blocked:"局部遮挡",rejected:"低于单对面积门槛",
    counts:"覆盖次数 · 1 蓝、2 绿、3 黄、4+ 紫",expected:"预计达标",weak:"测高条件弱"};
  const color={valid:"#17cd8f",left:"#40a8ff",right:"#f99632",common:"#ffdc3a",unknown:"#af8fce",
    noisy:"#f78a32",directional:"#eb76cf",boundary:"#ffd525",signal:"#41b2ff",texture:"#29e8eb",invalid:"#fa6342",existing:"#25bf99",added:"#4b9afe",
    sharedRisk:"#f77198",usablePair:"#38c57f",poor:"#dfbd61",thin:"#49aafa",blocked:"#d255dc",rejected:"#9c9878",
    gap:"#fa564b",fillable:"#ffb120",exhausted:"#ed4640",nac:"#ffb53b",shadowcam:"#3ad4f6",both:"#a478f9",expected:"#38c57f",weak:"#f28e25"};
  const blob=raw=>URL.createObjectURL(new Blob([Uint8Array.from(atob(raw),ch=>ch.charCodeAt(0))],{type:"image/png"}));
  let scope="",job=null,timer,frame,ids=[],request=0,busy=false;
  const active=()=>onlineSession&&current&&onlinePage?.id===onlineSession;
  function describe(meta={}){
    return Number.isFinite(meta.coverage)?fmt(meta.coverage,"%"):titles[meta.status||"pending"];
  }
  function details(meta={}){
    if(!Number.isFinite(meta.coverage))return meta.reason||"点击读取研究区预览，先核对本地影像";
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
      if(dialog.open)dialog.close();
      el("status").textContent="优先本地正射影像，缺少时分段读取官方预览。";
      if(scope)watch(scope);
    }
    const running=!!job?.running;
    el("project-selected").disabled=el("project").disabled=busy||!active()||onlineBusy||running;
    el("conditions").disabled=busy||!onlinePage?.total_loaded||onlineBusy||running;
    el("scope").options[0].textContent="已勾选（"+(onlinePage?.selected_count||0)+" 景）";
    el("run").disabled=el("retry").disabled=el("recheck").disabled=busy||!active()||onlineBusy||running;
    el("choose").disabled=!active()||onlineBusy;
    $("smart-list").disabled=$("smart-open").disabled=!active()||onlineBusy;
    el("progress").hidden=el("stop").hidden=!running;
    el("run").hidden=running;
    el("scope").disabled=el("local").disabled=el("force").disabled=running;
    if(running)el("recheck").textContent="正在分析 "+job.completed+" / "+job.total;
  }
  function report(info){
    job=info;
    el("status").textContent=info.error||[info.stage,info.total?info.completed+" / "+info.total+" 景":"",
      info.product,info.known+" 景有结果",info.unknown+" 景待核验",info.failed+" 景失败",
      info.cached?"复用 "+info.cached+" 景":"",info.bytes?fmt(info.bytes/1e6," MB"):""].filter(Boolean).join(" · ");
    el("status").classList.toggle("ef-error",!!info.error);
    el("progress").max=Math.max(1,info.total);el("progress").value=info.completed;
    controls();
    window.dispatchEvent(new CustomEvent("mask-progress",{detail:el("status").textContent}));
  }
  async function watch(base){
    clearTimeout(timer);
    try{
      const data=await api(base+"/effective");
      if(base!==scope||!data.id)return;
      const wasRunning=job?.running;
      report(data);
      if(data.running){
        timer=setTimeout(()=>watch(base),850);
      }else if(wasRunning){
        if(!onlineBusy)await loadOnlinePage();
        if(dialog.open&&base===scope)await show(ids,false);
        window.dispatchEvent(new CustomEvent("effective-updated"));
      }
    }catch(e){
      if(base===scope){
        el("status").textContent=e.message;
        if(job?.running)timer=setTimeout(()=>watch(base),2000);
      }
    }
  }
  async function start(kind,subset=[],local=el("local").checked,force=el("force").checked){
    if(!active())throw Error("请先打开一次检索");
    if(job?.running||busy)throw Error("分析正在进行，可以停止后再试");
    const base=scope;
    const selected=kind==="page"?(subset.length?subset:onlinePage.items.map(v=>v.id)):[];
    if(kind==="page"&&!selected.length)throw Error("当前页没有影像");
    const total=kind==="all"?onlinePage.total_loaded:kind==="selected"?onlinePage.selected_count:selected.length;
    if(total>50&&!local&&!confirm("将分批检查 "+total+" 景。缺少本地结果时逐景读取官方产品页和预览分块，每景影像数据最多 8 MiB。可随时停止并复用结果。继续分析？"))return;
    busy=true;controls();
    try{
      const data=await api(base+"/effective","POST",{scope:kind,ids:selected,local_only:local,force});
      if(base!==scope)return;
      report(data);watch(base);
    }finally{busy=false;controls();}
  }
  el("conditions").onclick=()=>openOnlineConditions(report=>{
    el("scope").value="selected";
    el("status").textContent=report.selected_count?
      "已选 "+report.selected_count+" 景。点击「分析有效区」开始。":"当前没有勾选影像，请重新选择分析范围。";
  });
  el("run").onclick=()=>start(el("scope").value).catch(e=>el("status").textContent=e.message);
  el("retry").onclick=()=>start("retry").catch(e=>el("status").textContent=e.message);
  el("stop").onclick=async()=>{
    if(!job?.running)return;
    try{
      await api(scope+"/effective","POST",{stop:job.id});
      el("status").textContent="正在停止，保留已完成的结果…";
    }catch(e){el("status").textContent=e.message;}
  };
  function clear(){
    frame?.dispose();frame=null;
    el("unlocated").querySelectorAll("img").forEach(img=>URL.revokeObjectURL(img.src));
    el("unlocated").replaceChildren();el("layers").replaceChildren();
  }
  async function show(keys,auto=true){
    const ticket=++request,base=scope;
    ids=keys;clear();
    el("title").textContent=keys.length>1?"像对共同有效区域":"有效成像区域";
    el("choose").textContent=keys.length>1?"勾选两景":"勾选影像";
    el("review").textContent="读取研究区与已分析结果…";
    el("project-note").textContent="从原片或相机准备投影。已绑定 DEM 时生成正射，否则使用球体粗投影。";
    el("recheck").textContent=keys.length>1?"分析这两景":"分析此景";
    if(!dialog.open)dialog.showModal();
    try{
      const data=await api(base+"/effective-view","POST",{ids:keys});
      if(ticket!==request||!dialog.open||base!==scope)return;
      const review=el("review");
      review.replaceChildren();
      if(keys.length===2)review.append(node("strong","共同有效 · "+fmt(data.common,"%")));
      for(const item of data.items){
        const line=node("section");
        line.append(node("strong",item.scene+" · "+describe(item.meta)),node("p",details(item.meta),"muted"));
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
      if(!needs.length&&!job?.running)el("recheck").textContent="重新分析";
    }catch(e){if(ticket===request)el("review").textContent=e.message;}
  }
  dialog.onclose=()=>{request++;ids=[];clear();};
  el("close").onclick=()=>dialog.close();
  el("fit").onclick=()=>frame?.map.fit("region");
  el("fit-all").onclick=()=>frame?.map.fit("all");
  el("alpha").oninput=()=>frame?.setOpacity(el("alpha").value/100);
  el("recheck").onclick=()=>start("page",ids,el("local").checked,true).catch(e=>el("review").textContent=e.message);
  async function prepare(selected){
    const note=el(selected?"status":"project-note"),base=scope,owner=current?.id,ticket=request;
    if(dirty||saving){note.textContent="请先保存研究区与任务更改。";return;}
    busy=true;controls();note.textContent="核对本地影像与相机…";
    const stale=()=>base!==scope||owner!==current?.id||(!selected&&(!dialog.open||ticket!==request));
    try{
      const inputs=await api(base+"/effective-projection","POST",{ids:selected?[]:ids});
      if(stale())return;
      await loadCatalog();
      if(stale())return;
      await productionUI.useSelection(inputs.ids,inputs.mode,inputs.resolution_m);
      for(const popup of [dialog,$("smart-dialog"),$("analysis-dialog")])if(popup.open)popup.close();
      note.textContent="已载入，投影完成后请登记结果再复核。";
    }catch(e){if(!stale())note.textContent=e.message;}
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
  $("online-effective").onchange=$("online-effective-status").onchange=refreshResultFilters;
  $("online-effective").oninput=updateFilterReset;
  function button(keys,meta,td){
    const b=node("button",describe(meta),"ef-value");
    b.type="button";
    b.dataset.status=meta?.status||"pending";
    b.title=details(meta);
    b.onclick=()=>show(keys);
    td.append(b);
    if(Number.isFinite(meta?.coverage))td.append(node("small",meta.native_check?"本地抽样":"估算"));
  }
  window.effectiveUI={controls,start,show,makeMap,fmt,
    cell:(item,td)=>button([item.id],item.effective,td),
    pairCell:(item,td)=>button([item.left.id,item.right.id],item.effective,td)};
  controls();
})();
