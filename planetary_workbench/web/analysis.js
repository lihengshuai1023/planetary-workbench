"use strict";
(() => {
  const el=name=>$("an-"+name), dialog=$("analysis-dialog");
  const fmt=(n,s="")=>Number.isFinite(n)?n.toLocaleString("zh-CN",{maximumFractionDigits:2})+s:"—";
  let results=null, pair=null, busy=false, generation=0, reports=[], preview=null, request=0, task;
  let selected=new Set(), selectionPage=null, footprintMap=null, previewRow=null;
  const url=()=>`tasks/${task}/analysis/`;
  function message(text="",error=false){
    el("message").hidden=!text;
    el("message").classList.toggle("error",error);
    el("message").textContent=text;
  }
  function resetPreview(){
    request++;
    if(preview)URL.revokeObjectURL(preview);
    preview=null;
    el("map").hidden=true;
    el("preview").removeAttribute("src");
  }
  function lock(value){
    busy=value;
    for(const name of ["pairs-tab","terrain-tab","close","review","review-select","select-all","clear-all","run","history","download","save"])el(name).disabled=value;
    for(const field of dialog.querySelectorAll("input, select, #an-tables button")) field.disabled=value||field.dataset.missing==="1";
    selectionControls();
    if(results)syncCombination();
  }
  async function action(fn){
    if(busy)return;
    lock(true);
    message();
    try{await fn();}
    catch(e){message(e.message,true);}
    finally{lock(false);}
  }
  function check(){
    if(current?.id!==task||dirty||saving)throw new Error("请先保存当前任务，再按已保存的研究区分析");
    if(onlineBusy||selectionPending)throw new Error("正在更新影像或检索结果，请稍后再试");
  }
  function selectionControls(){
    const count=onlinePage?.selected_count||0,showing=!el("selection").hidden;
    autoControls();
    el("smart").hidden=el("source").value!=="online";
    el("smart").disabled=busy||!onlineSession;
    el("online-actions").hidden=el("pairs").hidden||el("source").value!=="online";
    const toggle=el("selection-toggle");
    toggle.textContent=showing?"返回像对列表":`查看已勾选（${count} 景）`;
    toggle.setAttribute("aria-expanded",String(showing));
    toggle.disabled=busy||(!count&&!showing);
    el("to-manifest").disabled=busy||!count||$("batch-open").disabled;
    el("prev").disabled=busy||!selectionPage?.offset;
    el("next").disabled=busy||!selectionPage?.has_more;
  }
  function updateScope(){
    const local=el("source").value==="local", only=el("selected").checked;
    const note=local?"本地已勾选 "+(catalogPage?.selected||0)+" 景。检查 IMG / CUB。"+(onlineSession?"同景缺失字段可从当前检索补充。":""):
      (onlinePage?`当前检索已载入 ${onlinePage.total_loaded} 景，勾选 ${onlinePage.selected_count} 景。`:"请先检索影像或打开历史检索。");
    el("scope").textContent=note+(only?"跨页使用已勾选影像。":"分析全部记录，忽略列表临时筛选。")+
      ((!local&&onlinePage?.region_snapshot)?"按本次检索的研究区快照计算。":current.region?"按已保存的研究区计算共同覆盖率。":"未保存研究区，仅比较足迹重叠，限首景附近半球。");
    selectionControls();
  }
  function showSelection(show){
    closeFootprints();
    el("selection").hidden=!show;
    el("results").hidden=show||!results;
    selectionControls();
  }
  function scope(){
    combination.clear();combinedInfo=null;
    results=null;
    el("list").replaceChildren();
    showSelection(false);
    updateScope();
    message();
  }
  function direction(){
    const source=el("view").value;
    for(const name of ["az","el"]){
      const manual=source==="manual";
      el(name).parentElement.hidden=!manual;
      el(name).required=manual;
    }
    const target=source==="pair"?pair.label+" · ":"";
    el("direction").textContent=target+(source==="manual"?"方位角从当地真北顺时针计算，仰角从地平线向上。":"按星下点和轨道高度估算方向，仅分析研究区与所选影像的共同范围。")+
      "仅检查指定距离内的地形。高程缺失或射线超出 DEM 会标为未知。";
  }
  function tab(terrain){
    el("pairs").hidden=terrain; el("terrain").hidden=!terrain;
    el("pairs-tab").setAttribute("aria-pressed",String(!terrain));
    el("terrain-tab").setAttribute("aria-pressed",String(terrain));
    selectionControls();
    message();
    if(terrain){
      closeFootprints();
      el("dem").textContent=current.region&&current.reference_dem?
        `使用已保存的研究区和参考 DEM · 任务版本 ${current.revision}`:"请在「研究区 → 参考 DEM」导入本地高程栅格，或检索 LOLA DEM，确认高程后绑定。";
      direction();
      action(async()=>historyList(await api(url()+"terrain")));
    }
  }
  function open(source,terrain){
    if(!current||busy)return;
    task=current.id;
    selected.clear();selectionPage=null;
    pair=null;
    el("view").value="manual";
    el("view").querySelector('[value="pair"]').hidden=true;
    el("archive").hidden=true;
    el("filter").reset();
    el("source").value=source;
    el("selected").checked=source==="online"&&onlinePage?.selected_count>=2;
    el("goal").value=window.targetsUI?.saved()?.settings.coverage??100;
    scope(); tab(terrain);
    dialog.showModal();
  }
  function closeFootprints(){
    closeDem();
    footprintMap?.dispose();
    footprintMap=null;
    previewRow?.classList.remove("an-located");
    previewRow=null;
    el("preview-pane").hidden=true;
    dialog.classList.remove("with-footprints");
  }
  function fitFootprints(key){
    try{footprintMap?.fit(key);}
    catch(error){message(error.message,true);}
  }
  function locate(scenes,row){
    try{
      const shapes=scenes.map(scene=>scene.footprint||results?.footprints?.[scene.id]);
      if(shapes.some(shape=>!shape))throw new Error("缺少可定位的影像足迹。");
      closeDem();
      dialog.classList.add("with-footprints");
      el("preview-pane").hidden=false;
      el("position").textContent="";
      footprintMap??=new MoonMap.PairMap(el("footprint-map"),editor,([lon,lat])=>{
        el("position").textContent=`${lon.toFixed(4)}°，${lat.toFixed(4)}°`;
      });
      const area=results?.region||current.region;
      el("region").hidden=!area;
      el("projection").textContent=footprintMap.show(shapes,fromStored(area));
      el("legend").replaceChildren(...scenes.map((scene,i)=>{
        const button=node("button",scene.scene);
        button.title="定位 "+scene.scene;
        button.onclick=()=>fitFootprints(i);
        return button;
      }));
      previewRow?.classList.remove("an-located");
      previewRow=row;row.classList.add("an-located");
      el("preview-pane").scrollIntoView({block:"nearest"});
    }catch(error){closeFootprints();message(error.message,true);}
  }
  el("preview-close").onclick=closeFootprints;
  el("fit").onclick=()=>fitFootprints("all");
  el("region").onclick=()=>fitFootprints("region");
  function markPairs(){
    if(!results)return;
    for(const row of el("list").rows){
      let count=0;
      for(const box of row.querySelectorAll(".an-scene input")){
        box.checked=selected.has(box.value);
        box.parentElement.classList.toggle("is-selected",box.checked);
        if(box.checked)count++;
      }
      row.classList.toggle("is-selected",count===2);
      row.classList.toggle("is-partial",count===1);
      const pick=row.querySelector(".an-pick");
      if(!pick)continue;
      pick.textContent=["勾选两景","补选 1 景","已勾选两景"][count];
      pick.dataset.missing=count===2?"1":"0";
      pick.disabled=busy||count===2;
    }
  }
  function renderSelection(){
    const {items,offset,has_more}=selectionPage;
    el("selected-count").textContent=selected.size?`已勾选 ${selected.size} 景 · 跨页汇总`+
      (offset||has_more?` · 第 ${offset+1}–${offset+items.length} 景`:""):"暂无勾选影像";
    el("selection-pages").hidden=!offset&&!has_more;
    el("selection-list").replaceChildren(...items.map(scene=>{
      const row=node("tr"),buttons=node("td");
      const view=node("button",scene.footprint?"定位":"无足迹","an-locate");
      view.dataset.missing=scene.footprint?"0":"1";
      view.onclick=()=>locate([scene],row);
      const remove=node("button","取消勾选","an-remove");
      remove.setAttribute("aria-label","取消勾选 "+scene.scene);
      remove.onclick=()=>changeSelection([scene],false);
      buttons.append(view,remove);
      row.append(node("td",scene.scene),node("td",(scene.observed_at||"—").replace("T"," ").slice(0,19)),buttons);
      return row;
    }));
  }
  async function readSelection(offset=0){
    const search=onlineSession;
    if(!search||results?.source==="online"&&results.search_id!==search)throw new Error("检索已切换，请重新筛选");
    const page=await api(onlineBase(task,search)+"/selection?offset="+offset);
    if(current?.id!==task||search!==onlineSession)throw new Error("检索已切换，请重新筛选");
    if(offset&&!page.items.length)return readSelection(Math.max(0,offset-50));
    selectionPage=page;
    selected=new Set(page.selected_ids);
    markPairs();
  }
  function changeSelection(scenes,checked,row){
    return action(async()=>{
      try{
        check();
        if(results?.source==="local"){
          const id=scenes[0].id;
          await api("tasks/"+task+"/selection","POST",{id,selected:checked});
          checked?selected.add(id):selected.delete(id);
          await loadCatalog();
          return;
        }
        if(!onlineSession||results&&results.search_id!==onlineSession)throw new Error("检索已切换，请重新筛选");
        const ids=scenes.map(s=>s.id);
        await selectOnline(ids,checked);
        for(const id of ids)checked?selected.add(id):selected.delete(id);
        if(!el("selection").hidden){
          closeFootprints();
          await readSelection(selectionPage.offset);
          renderSelection();
        }else if(checked)locate(scenes,row);
      }finally{markPairs();updateScope();}
    });
  }
  async function openSelection(offset){
    await readSelection(offset);
    renderSelection();
    showSelection(true);
    el("selection-list").closest(".table-wrap").scrollTop=0;
  }
  el("selection-toggle").onclick=()=>{
    if(!el("selection").hidden)showSelection(false);
    else action(()=>openSelection(0));
  };
  el("prev").onclick=()=>action(()=>openSelection(Math.max(0,selectionPage.offset-50)));
  el("next").onclick=()=>action(()=>openSelection(selectionPage.offset+selectionPage.items.length));
  el("to-manifest").onclick=()=>$("batch-open").click();
  async function markMatched(checked){
    const data=results;
    if(!data?.matched_scenes)return;
    check();
    if(data.source==="online"&&onlineSession!==data.search_id)throw Error("检索已切换，请重新筛选。");
    await api(url()+"pairs/selection","POST",{token:data.selection_token,selected:checked});
    if(data.source==="online"){
      await loadOnlinePage();
      await readSelection();
    }else{
      for(const p of data.items)for(const scene of [p.left,p.right])
        checked?selected.add(scene.id):selected.delete(scene.id);
      await loadCatalog();
      markPairs();
    }
    updateScope();
    message((checked?"已勾选":"已取消勾选")+data.matched+" 对涉及的 "+data.matched_scenes+
      " 景"+(data.source==="local"?"本地影像":"检索影像")+"，已按影像去重，保留其他勾选。");
  }
  el("select-all").onclick=()=>action(()=>markMatched(true));
  el("clear-all").onclick=()=>action(()=>markMatched(false));
  $("batch-dialog").addEventListener("manifest-saved",event=>{
    if(dialog.open)message(event.detail);
  });
  function download(blob,name){
    const link=node("a");
    link.href=URL.createObjectURL(blob);
    link.download=name; link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),60000);
  }
  // 组合以明确的像对为单位，独立于下载所用的逐景勾选。
  const combination=new Set();
  let demMap=null,demTicket=0,displayed=[],joint=false,combinedInfo=null;
  function closeDem(){
    demTicket++;
    demMap?.dispose();demMap=null;
    displayed=[];
    el("dem-pane").hidden=true;
    el("dem-visual").hidden=true;
    el("list").querySelector(".an-current")?.classList.remove("an-current");
  }
  function syncCombination(){
    el("combined").textContent="查看组合（"+combination.size+" 对）";
    for(const name of ["combined","reset-pairs","complete"])el(name).disabled=busy||!combination.size;
    for(const [i,row] of Array.from(el("list").rows).entries()){
      const control=row.querySelector(".an-combine");
      if(!control)continue;
      const added=combination.has(i);
      control.setAttribute("aria-pressed",String(added));
      control.textContent=added?"移出组合":"加入组合";
    }
  }
  function togglePair(i){
    if(busy)return;
    combinedInfo=null;
    if(combination.has(i))combination.delete(i);else combination.add(i);
    syncCombination();
    if(combination.size)previewDem([...combination],true);
    else closeFootprints();
  }
  const pairKey=p=>[p.left.scene,p.right.scene].join("+");
  const percent=n=>n>0&&n<.01?"<0.01%":n<100&&n>99.99?">99.99%":fmt(n,"%");
  async function previewDem(indices,combined){
    closeFootprints();
    const ticket=demTicket,data=results;
    if(combined)combinedInfo=null;
    displayed=indices;joint=combined;
    dialog.classList.add("with-footprints");
    el("dem-pane").hidden=false;
    el("dem-title").textContent=combined?"联合预估 · "+indices.length+" 对":"单对预估 · 第 "+(indices[0]+1)+" 对";
    if(!combined)el("list").rows[indices[0]]?.classList.add("an-current");
    el("dem-status").textContent="正在计算研究区内的共同覆盖…";
    try{
      const mask=el("quality").value;
      const info=await api(url()+"pairs/coverage","POST",{token:data.selection_token,indices,mask});
      if(ticket!==demTicket||data!==results||!dialog.open)return;
      const a=info.areas,stats=el("dem-summary"),members=el("dem-members");
      if(combined)combinedInfo=info.contributions;
      const label=el("quality").selectedOptions[0].textContent;
      el("dem-status").textContent=label+" · 几何交集覆盖 "+percent(a.geometry);
      el("dem-visual").hidden=false;
      demMap=window.effectiveUI.makeMap(el("dem-map"),el("dem-layers"),info,[],["dem","redundant","unknown","gap"]);
      stats.replaceChildren();
      for(const [name,value] of [["预计可重建",a.dem],["待核验",a.unknown],["已知缺口",a.gap]]){
        const col=node("div");
        col.append(node("span",name),node("strong",percent(value)),node("small",fmt(info.grid.area_m2*value/1e8," km²")));
        stats.append(col);
      }
      const ids=info.pending.slice(0,50);
      el("dem-analyze").hidden=data.source!=="online"||!ids.length;
      el("dem-analyze").textContent="补分析 "+ids.length+" 景"+(info.pending.length>50?"（首批）":"");
      el("dem-analyze").title="优先使用本地数据，必要时读取官方预览。完成后按原组合刷新。";
      el("dem-analyze").onclick=async()=>{
        if(busy||data!==results||data.search_id!==onlineSession)return;
        try{
          await window.effectiveUI.start("page",ids,false,false);
          if(ticket===demTicket)el("dem-status").textContent="正在补分析有效区，完成后刷新预估…";
        }catch(e){if(ticket===demTicket)el("dem-status").textContent=e.message;}
      };
      members.replaceChildren();
      for(const entry of info.contributions){
        const i=entry.index,p=data.items[i],row=node("div"),name=node("button",pairKey(p).replace("+"," ＋ "));
        name.onclick=()=>previewDem([i],false);
        row.append(name,node("small",entry.reason||(combined?"新增 "+percent(entry.gain)+" · ":"")+"预计 "+percent(entry.coverage)));
        members.append(row);
      }
      el("dem-note").textContent="采样 "+fmt(info.grid.sample_m," m")+"。"+
        (a.unknown?"紫色为待核验范围，不计入预计覆盖。":"")+
        (a.redundant?"蓝色为重复覆盖，共景像对可能相关。":"")+
        (info.pending.length&&data.source==="online"?"先补分析有效区，再智能补缺。":"")+
        "未校验地形遮挡与密集匹配，实际 DEM 以重建结果为准。";
      el("dem-pane").scrollIntoView({block:"nearest"});
    }catch(e){
      if(ticket===demTicket){el("dem-visual").hidden=true;el("dem-status").textContent=e.message;}
    }
  }
  el("dem-close").onclick=closeFootprints;
  el("dem-fit").onclick=()=>demMap?.map.fit("region");
  el("combined").onclick=()=>previewDem([...combination],true);
  el("quality").onchange=()=>{combinedInfo=null;autoControls();if(displayed.length)previewDem(displayed,joint);};
  el("reset-pairs").onclick=()=>{combination.clear();combinedInfo=null;syncCombination();closeFootprints();};
  el("complete").onclick=async()=>{
    const data=results;
    if(!combinedInfo)await previewDem([...combination],true);
    if(data!==results||!combinedInfo||busy||!dialog.open)return;
    const unavailable=combinedInfo.filter(c=>c.reason||!c.coverage);
    if(unavailable.length){
      if(!joint)await previewDem([...combination],true);
      if(data!==results||!combinedInfo)return;
      el("dem-status").textContent="第 "+unavailable.map(c=>c.index+1).join("、")+" 对暂无可锁定的重建区域。"+
        (el("dem-analyze").hidden?"请核对交会角和成像要求，或移出该对后再补缺。":"请先补分析有效区，再智能补缺。");
      el("dem-pane").scrollIntoView({block:"nearest"});
      return;
    }
    window.selectionUI.completePairs([...combination].map(i=>pairKey(results.items[i])),el("quality").value);
  };
  function renderPairs(data){
    results=data;
    el("select-all").textContent="全选匹配影像（"+data.matched_scenes+" 景）";
    for(const id of ["select-all","clear-all"]){
      el(id).hidden=!data.matched_scenes;
      el(id).title="应用到上次筛选的全部 "+data.matched+" 对，包含未展示的像对";
    }
    el("effective-sort").textContent="共同有效 "+({effective_desc:"↓",effective_asc:"↑"}[data.order]||"↕");
    const online=data.source==="online";
    el("results").hidden=false;
    el("count").textContent=`读取 ${data.read} 景 · 可用 ${data.usable} 景 · 符合 ${data.matched} 对`+
      (data.matched>data.limit?` · 按当前排序展示前 ${data.limit} 对`:"");
    const notes=Object.entries(data.skipped).map(([reason,count])=>reason+" "+count+" 景");
    if(data.supplemented)notes.push("当前检索补充 "+data.supplemented+" 景");
    if(!data.matched)notes.push("未找到符合条件的不同次观测，请核对足迹或调整门槛");
    el("skipped").textContent=notes.join(" · ");
    const list=el("list");
    list.replaceChildren();
    list.parentElement.parentElement.hidden=!data.items.length;
    el("dem-tools").hidden=!data.region||!data.items.length;
    el("complete").hidden=!online;
    for(const [index,item] of data.items.entries()){
      const row=node("tr"), names=node("td"), coverage=node("td",fmt(item.overlap,"%"));
      coverage.append(node("small",fmt(item.coverage,"%")+" · "+fmt(item.common_m2/1e6," km²")));
      const ids=[item.left.id,item.right.id];
      for(const scene of [item.left,item.right]){
        const line=node("label",undefined,"an-scene");
        {
          const box=node("input");
          box.type="checkbox";box.value=scene.id;
          box.setAttribute("aria-label","勾选影像 "+scene.scene);
          box.onchange=()=>changeSelection([scene],box.checked,row);
          line.append(box);
        }
        line.append(node("span",scene.scene),node("time",(scene.observed_at||"").slice(0,10)));
        line.title=scene.product+" · "+fmt(scene.resolution," m/px")+(scene.supplemented?" · 当前检索补充":"");
        names.append(line);
      }
      const scenes=[item.left,item.right];
      const apply=node("button",online?"勾选两景":"用于立体处理",online?"an-pick":"an-use");
      if(online)apply.onclick=()=>changeSelection(scenes,true,row);
      else apply.onclick=()=>action(async()=>{
        check();
        await window.productionUI.usePair(ids);
        dialog.close();
        status("已按观测时间放入左、右片，请核对参数后检查处理方案");
      });
      const position=node("button","定位","an-locate");
      position.title="在地图上查看两景足迹，保留当前勾选";
      position.onclick=()=>locate(scenes,row);
      const view=node("button","查遮挡","an-view");
      view.disabled=!item.terrain_ready;
      view.dataset.missing=item.terrain_ready?"0":"1";
      view.title=item.terrain_ready?"在共同覆盖范围估算通视情况":"缺少星下点或轨道高度";
      view.onclick=()=>{
        pair={label:item.left.scene+" ＋ "+item.right.scene,ids,source:data.source,search_id:data.search_id};
        el("view").querySelector('[value="pair"]').hidden=false;
        el("view").value="pair"; tab(true);
      };
      const controls=node("td");
      if(data.region){
        const one=node("button","预览 DEM","an-single");
        const add=node("button","加入组合","an-combine");
        one.onclick=()=>previewDem([index],false);
        add.onclick=()=>togglePair(index);
        controls.append(one,add,node("br"));
      }
      controls.append(apply,position,view);
      if(data.source==="local"){
        const network=node("button","构建控制网");
        network.onclick=()=>action(async()=>{
          check();dialog.close();window.controlUI.useInputs(ids);
        });
        controls.append(network);
      }
      const risks=node("td",item.issues.join("、")||"—");
      risks.title="太阳方向差 "+fmt(item.sun_angle,"°");
      const metrics=node("small",`交会 ${fmt(item.angle,"°")} · 分辨率比 ${fmt(item.ratio)} · 入射差 ${fmt(item.incidence_delta,"°")} · ${fmt(item.days," 天")}`,"an-compact");
      if(item.issues.length)metrics.append(node("span"," · "+item.issues.join("、")));
      names.append(metrics);
      const effective=node("td");
      if(online)window.effectiveUI?.pairCell(item,effective);
      else effective.textContent=fmt(item.effective?.coverage,"%");
      row.append(node("td",fmt(item.score)),names,coverage,effective,node("td",fmt(item.angle,"°")),node("td",fmt(item.ratio)),
        node("td",fmt(item.incidence_delta,"°")),node("td",fmt(item.days," 天")),risks,controls);
      list.append(row);
    }
    syncCombination();
    markPairs();
    list.closest(".table-wrap").scrollTop=0;
  }
  async function watch(ticket){
    if(ticket!==generation)return;
    try{
      const info=await api(url()+"pairs");
      if(info.running&&ticket===generation){
        el("stop").hidden=false;
        el("stop").dataset.id=info.id;
        message(info.stopping?"正在停止…":info.stage+(info.completed!=null?
          ` · ${info.completed} / ${info.usable} 景 · 符合 ${info.matched} 对`:info.read?` · ${info.read} 景`:""));
      }
    }catch{}
    if(ticket===generation)setTimeout(()=>watch(ticket),800);
  }
  let screenedIds=null;
  function snapshotPairs(){
    if(!results)return null;
    return {keys:[...combination].map(i=>pairKey(results.items[i])),
      visible:displayed.map(i=>pairKey(results.items[i])),wasJoint:joint,search:results.search_id};
  }
  function criteria(){
    const filters={};
    for(const input of el("filter").querySelectorAll("[name]"))if(input.value)filters[input.name]=input.valueAsNumber;
    return {source:el("source").value,search_id:onlineSession,selected:el("selected").checked,filters,
      order:el("order").value,effective_status:el("effective-status").value};
  }
  async function screen(body,restore=null){
      check();
      scope();
      message("正在整理观测记录…");
      const ticket=++generation;
      setTimeout(()=>watch(ticket),500);
      try{
        const result=await api(url()+"pairs","POST",body);
        if(body.source==="online")await readSelection();
        else selected=new Set(result.selected_ids);
        screenedIds=body.selected?new Set(selected):null;
        message();renderPairs(result);
        autoControls();
        if(restore&&restore.search===result.search_id){
          const byKey=new Map(result.items.map((p,i)=>[pairKey(p),i]));
          for(const k of restore.keys)if(byKey.has(k))combination.add(byKey.get(k));
          syncCombination();
          const indices=restore.visible.filter(k=>byKey.has(k)).map(k=>byKey.get(k));
          if(indices.length)previewDem(indices,restore.wasJoint);
          if(combination.size<restore.keys.length)message("部分原像对已移出当前筛选列表，请核对组合。");
        }
      }finally{
        generation++;el("stop").hidden=true;
      }
  }
  el("filter").onsubmit=event=>{
    event.preventDefault();
    const body=criteria(),selectAll=event.submitter===el("review-select");
    action(async()=>{
      await screen(body);
      if(selectAll)await markMatched(true);
    });
  };
  function sameScreen(){
    return !!results?.pending_counts&&results.search_id===onlineSession&&(!results.selected||
      (screenedIds?.size===selected.size&&[...selected].every(id=>screenedIds.has(id))));
  }
  function autoControls(){
    const online=el("source").value==="online",goal=window.targetsUI?.saved()?.settings;
    el("auto").hidden=online?!(onlinePage?.region_snapshot||current?.region):!current?.region;
    for(const id of ["verify","plan","goal-label"])el(id).hidden=!online;
    if(goal)el("goal").value=goal.coverage;
    el("goal").readOnly=!!goal;
    el("goal").title=goal?"使用已保存的生产目标":"推荐组合应达到的研究区覆盖率";
    const n=sameScreen()?results?.pending_counts?.[el("quality").value]:null;
    el("verify").textContent=n==null?"自动核验":n?"自动核验 "+n+" 景":results.verification_count?"已核验":"无待核验影像";
    el("verify").disabled=busy||!onlineSession||n===0;
    el("plan").disabled=busy||!onlineSession;
    el("plan").title="在全部通过筛选的影像中推荐组合。未填写时，默认重叠率 ≥ 20%、交会角 10°–60°、分辨率比 ≤ 3。";
    if(!busy){
      el("auto-note").textContent=online?((n==null?"按全部通过几何筛选的影像去重":("当前列出 "+results.items.length+" 对。核验按几何条件去重，共 "+results.verification_count+" 景，待核验 "+n+" 景，含有效覆盖未知而未列出的影像"))+
        "。评分用于初筛，不能代表匹配成功率或测高精度。自动组片先核验再推荐，不限前 100 对。仅按需读取预览，不下载原片。"):"";
    }
  }
  function automatic(plan){
    if(!el("filter").reportValidity()||plan&&!el("goal").reportValidity())return;
    const body=criteria(),mask=el("quality").value,target=el("goal").valueAsNumber;
    action(async()=>{
      check();
      if(!sameScreen())await screen(body,snapshotPairs());
      if(!results.verification_count)throw Error("没有通过几何筛选的像对，请检查足迹或放宽几何条件。");
      const count=results.pending_counts[mask];
      if(count>50&&!confirm("按影像去重后还有 "+count+" 景待核验。优先复用本地数据，必要时分批读取官方预览，每景最多 8 MiB。可以随时停止，保留已完成的结果。继续吗？"))return;
      if(count){
        const restore=snapshotPairs();
        el("auto-note").textContent="正在准备核验…";
        let job;
        try{
          job=await window.effectiveUI.verifyPairs(results.selection_token,mask,(info,text)=>{
            el("pause").hidden=!info.running;
            el("auto-note").textContent=text;
          });
        }finally{el("pause").hidden=true;}
        if(!dialog.open||onlineSession!==body.search_id)return;
        if(job.error||job.stopped){
          screenedIds=null;
          results.pending_counts=null;
          message(job.error||"已停止核验，已完成 "+job.completed+" 景。再次点击自动核验可继续。",!!job.error);
          return;
        }
        await screen(body,restore);
        message("已核验 "+job.total+" 景，复用 "+job.cached+" 景。仍待核验 "+results.pending_counts[mask]+" 景。"+
          (job.failed?"失败 "+job.failed+" 景，可重试。":""));
      }
      if(plan&&dialog.open&&current.id===task&&body.search_id===onlineSession){
        window.selectionUI.autoPairs(mask,target);
      }
    });
  }
  el("pause").onclick=()=>$("ef-stop").click();
  el("verify").onclick=()=>automatic(false);
  el("plan").onclick=()=>automatic(true);
  el("smart").onclick=()=>window.selectionUI.open("stereo");
  el("effective-sort").onclick=()=>{
    if(busy)return;
    const desc=el("order").value!=="effective_desc";
    el("order").value=desc?"effective_desc":"effective_asc";
    el("filter").requestSubmit();
  };
  el("order").onchange=el("effective-status").onchange=()=>{if(results&&!busy)el("filter").requestSubmit();};
  window.addEventListener("effective-updated",event=>{
    if(!dialog.open||busy||el("source").value!=="online")return;
    const change=event.detail;
    if(change?.checked&&change.search===onlineSession&&(!results||results.search_id===onlineSession)){
      if(!change.changed||!el("selected").checked||!results){
        for(const id of change.checked)selected.add(id);
        markPairs();updateScope();
        if(!el("selection").hidden&&change.changed)action(()=>openSelection(selectionPage?.offset||0));
        return;
      }
    }
    if(results)action(()=>screen(criteria(),snapshotPairs()));
  });
  el("stop").onclick=()=>api(url()+"pairs/stop","POST",{id:el("stop").dataset.id}).catch(()=>{});
  el("save").onclick=()=>download(new Blob([JSON.stringify(results,null,2)],{type:"application/json"}),"stereo-pairs.json");
  async function file(report,name){
    const res=await fetch("/api/"+url()+"terrain/"+report.id+"/"+name,{headers:{Authorization:"Bearer "+sessionStorage.getItem("workbench-token")}});
    if(!res.ok)throw new Error((await res.json()).error||"分析成果不可用");
    return res.blob();
  }
  const title=r=>r.views.map(v=>v.product||`方位 ${v.azimuth}° · 仰角 ${v.elevation}°`).join(" ＋ ");
  async function showReport(report){
    resetPreview();
    const ticket=request;
    const blob=await file(report,"preview.png");
    if(ticket!==request)return;
    preview=URL.createObjectURL(blob);
    el("preview").src=preview;
    el("map").hidden=false;
    el("caption").textContent=title(report);
    const values=report.combined;
    el("stats").replaceChildren();
    for(const [key,label] of [["clear","范围内通视"],["blocked","地形遮挡"],["unknown","未知"]]){
      const line=node("p",label+"　"+fmt(100*values[key]/values.total,"%")+" · "+fmt(values[key]," 个像元"),"an-"+key);
      el("stats").append(line);
    }
    el("detail").textContent=`间距 ${report.grid.resolution_m} m · 距离 ${report.distance_m/1000} km · 版本 ${report.revision}`+
      (report.revision!==current.revision?"（历史配置）":"")+"。浅色范围外不计入统计。"+
      (report.individual.length>1?"两景均通视才计入共同通视。"+report.individual.map((v,i)=>report.views[i].product+" 通视 "+fmt(v.clear_percent,"%")).join("，"):"");
    el("location").textContent=report.path;
  }
  async function historyList(items){
    reports=items.slice(0,50);
    const list=el("history");
    list.replaceChildren();
    el("archive").hidden=!reports.length;
    for(const r of reports)list.add(new Option(new Date(r.created_at).toLocaleString("zh-CN")+" · "+title(r)+" · "+r.grid.resolution_m+" m",r.id));
    if(reports.length)await showReport(reports[0]);
    else resetPreview();
  }
  el("trace").onsubmit=event=>{
    event.preventDefault();
    action(async()=>{
      check();
      const view=el("view").value;
      const body={revision:current.revision,distance_m:el("range").valueAsNumber*1000,
        resolution_m:el("step").value?el("step").valueAsNumber:null,source:view};
      if(view==="manual")Object.assign(body,{azimuth:el("az").valueAsNumber,elevation:el("el").valueAsNumber});
      else if(view==="pair")Object.assign(body,{ids:pair.ids,source:pair.source,search_id:pair.search_id});
      else body.search_id=onlineSession;
      message("正在沿观测方向检查地形…");
      const report=await api(url()+"terrain","POST",body);
      message("分析完成，分类栅格已保存。");
      await historyList([report,...reports]);
    });
  };
  el("history").onchange=()=>action(()=>showReport(reports[el("history").selectedIndex]));
  el("download").onclick=()=>action(async()=>download(await file(reports[el("history").selectedIndex],"visibility.tif"),"terrain-visibility.tif"));
  el("view").onchange=direction;
  el("filter").oninput=scope;
  el("pairs-tab").onclick=()=>tab(false);
  el("terrain-tab").onclick=()=>tab(true);
  window.addEventListener("smart-candidates-changed",()=>{
    if(!dialog.open||el("source").value!=="online"||current?.id!==task)return;
    action(async()=>{
      await readSelection();
      if(!el("selection").hidden)renderSelection();
      updateScope();
    });
  });
  dialog.addEventListener("cancel",e=>{
    if(busy||footprintMap||!el("dem-pane").hidden)e.preventDefault();
    if(!busy)closeFootprints();
  });
  dialog.addEventListener("close",()=>{
    if(dialog.open)return;
    closeFootprints();resetPreview();
    results=null;selectionPage=null;selected.clear();
    el("list").replaceChildren();el("selection-list").replaceChildren();
  });
  $("prod-terrain").onclick=()=>open("local",true);
  $("online-pairs").onclick=()=>open("online",false);
  $("prod-pairs").onclick=$("local-pairs").onclick=()=>open("local",false);
})();
