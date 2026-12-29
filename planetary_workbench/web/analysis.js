"use strict";
(() => {
  const el=name=>$("an-"+name), dialog=$("analysis-dialog");
  const fmt=(n,s="")=>Number.isFinite(n)?n.toLocaleString("zh-CN",{maximumFractionDigits:2})+s:"—";
  let results=null, pair=null, busy=false, generation=0, reports=[], preview=null, request=0, task;
  let selected=new Set(), selectionPage=null, footprintMap=null, previewRow=null;
  let openedSearch,openedArea,openedRevision,shownSelection,traceSelection,session=0;
  // 处理页打开时只读核对实际输入，不跟随目录勾选，也不把核对结果写回目录。
  let inputs=null,localCounts=null,matchedFiles=null;
  const fixedIds=source=>source==="processing-filter"?matchedFiles:source==="production"?inputs.images:null;
  const stages={camera:"已初始化",calibrated:"已定标",cdr:"归档定标 CDR",raw:"原片 EDR",unknown:"状态待确认"};
  function stageOptions(source){
    const counts=inputs||localCounts;
    const ids=fixedIds(source)??(source==="local-selected"?counts?.selectedIds:counts?.availableIds);
    for(const option of el("local-stage").options||[]){
      if(!option.value)continue;
      const n=ids&&counts?.stages?ids.filter(id=>counts.stages[id]===option.value).length:null;
      option.textContent=stages[option.value]+(n==null?"":" · "+n+" 项");
    }
  }
  const fromProcessing=()=>!!inputs&&el("source").value!=="online";
  function candidateCount(all=false){
    const source=el("source").value;
    if(source==="online")return (el("selected").checked&&!all?onlinePage?.selected_count:onlinePage?.total_loaded)??0;
    if(!all&&fixedIds(source))return fixedIds(source).length;
    const counts=inputs||localCounts;
    if(source==="local-selected"&&!all)return counts?.selected??catalogPage?.selected??0;
    return counts?.all??catalogPage?.total??0;
  }
  const fullLocal=()=>!window.productionUI?.partitionScope?.()&&(!current?.region||!!window.productionUI?.imageScope?.());
  const wholePairs=()=>el("source").value!=="online"&&fullLocal();
  const needsArea=name=>name==="min_coverage"||name==="min_effective";
  const tooFew=()=>candidateCount()<2;
  const url=()=>`tasks/${task}/analysis/`;
  function message(text="",error=false){
    el("message").hidden=!text;
    el("message").classList.toggle("error",error);
    el("message").textContent=text;
    if(error&&dialog.open&&results?.source==="local")el("message").scrollIntoView({block:"nearest"});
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
    for(const name of ["pairs-tab","terrain-tab","close","review","defaults","clear-limits","select-all","clear-all","run","history","download","save"])el(name).disabled=value;
    for(const field of dialog.querySelectorAll("input, select, #an-tables button")) field.disabled=value||field.dataset.missing==="1";
    if(el("view").value!=="manual")el("az").disabled=el("el").disabled=true;
    selectionControls();
    if(results)syncCombination();
  }
  async function action(fn){
    if(busy)return;
    const owner=session,live=()=>owner===session&&dialog.open&&sameSearch();
    lock(true);
    message();
    try{
      await fn(live);
      if(owner===session&&dialog.open&&!sameSearch())message("任务版本或检索已切换，请返回并重新打开分析。",true);
    }
    catch(e){if(owner===session&&dialog.open)message(e.message,true);}
    finally{if(owner===session)lock(false);}
  }
  function sameSearch(){
    return task===current?.id&&openedRevision===current?.revision&&openedSearch===onlineSession&&(!openedSearch||openedSearch===onlinePage?.id)&&
      openedArea===onlinePage?.area_key;
  }
  function contextIssue(){
    if(!sameSearch())return "任务、检索或研究区已切换，请返回后重新打开立体像对。";
    if(el("source").value!=="online"&&!current.region&&window.productionUI?.partitionScope?.())
      return "处理草稿仍指定了研究区分块。请恢复原研究区或在影像处理中解除选块后再筛选。";
    if(el("source").value==="online"&&el("selected").checked&&shownSelection!==onlinePage?.selection_key){
      scope();
      return "勾选已变化，已刷新候选范围。请核对后重新筛选。";
    }
    return "";
  }
  function check(terrain=false){
    const issue=terrain?(sameSearch()?"":"任务或检索已变化，请重新打开地形分析。"):contextIssue();
    if(issue)throw Error(issue);
    if(dirty||saving)throw new Error("请先保存当前任务，再按已保存的研究区分析");
    if(onlineBusy||selectionPending)throw new Error("正在更新影像或检索结果，请稍后再试");
  }
  function selectionControls(){
    const count=onlinePage?.selected_count||0,showing=!el("selection").hidden;
    autoControls();
    const online=el("source").value==="online",empty=!results&&tooFew();
    el("stage-field").hidden=online;
    el("pairs-tab").textContent=online?"手动配对":"立体配对";
    el("smart").hidden=fromSmart||!online||el("pairs").hidden||!onlineSession;
    el("selected").parentElement.hidden=!online||candidateCount(true)<2;
    el("intro").hidden=busy||!!results||showing;
    const review=el("review"),slot=el("intro").hidden?el("repeat"):el("intro");
    if(review.parentElement!==slot)slot.append(review);
    review.hidden=el("compare").hidden=el("help").hidden=el("limits").hidden=empty;
    const whole=wholePairs();
    el("order").parentElement.hidden=el("effective-status").parentElement.hidden=empty||whole;
    el("effective-sort").disabled=busy||whole;
    for(const input of numeric)if(needsArea(input.name)){
      input.parentElement.hidden=whole;
      input.disabled=busy||whole;
    }
    el("empty").hidden=!empty;
    const expand=candidateCount(true)>=2;
    el("use-all").hidden=!expand;
    el("use-all").textContent="使用"+(online?"本次检索":"本地")+"全部 "+candidateCount(true)+" 景";
    el("search").classList.toggle("primary",online&&!expand);
    el("import").classList.toggle("primary",!online&&!expand);
    const two=candidateCount()===2;
    el("objective").textContent=empty?"先准备两景不同观测的影像":two?
      "检查这两景能否配对":"先找出能配对的影像";
    el("compare").textContent=two&&!numeric.some(input=>input.value!=="")?
      "先检查唯一的组合，不设数值门槛。请特别留意交会角和共同有效覆盖。":
      "先按条件筛选同一仪器的不同次观测，再检查两景能否看清相同地物。";
    el("how").textContent=empty?(expand?"可切换到全部影像，也可以保留当前范围，返回补选。":
      "选择覆盖同一区域、观测角度不同的影像。已有 IMG 或 CUB 文件可以直接导入。"):online?
      "筛选后可预览单对 DEM，也可点「加入组合」查看多对联合覆盖。":
      "可一次加入表内像对，或推荐互补组合。逐对出图可直接带入批量 DEM，合成一幅请按组合建控制网。";
    el("review").disabled=busy||tooFew();
    el("smart").disabled=busy||!onlineSession;
    el("online-actions").hidden=el("pairs").hidden||el("source").value!=="online"||(!count&&!showing);
    const toggle=el("selection-toggle");
    toggle.textContent=showing?"返回像对列表":`已勾选 ${count} 景`;
    toggle.setAttribute("aria-expanded",String(showing));
    toggle.disabled=busy||(!count&&!showing);
    el("to-manifest").textContent="保存已勾选 "+count+" 景";
    el("to-manifest").hidden=!showing;
    el("to-manifest").title="使用跨页勾选的影像，不会按手动组合组片";
    el("to-manifest").disabled=busy||!count||$("batch-open").disabled;
    const old=online&&onlinePage?.effective_current===false;
    el("combo-save").disabled=busy||downloadBusy||old;
    el("combo-save").title=old?"旧范围仅供预览。请按已保存的研究区重新检索后再保存。":"";
    el("prev").disabled=busy||!selectionPage?.offset;
    el("next").disabled=busy||!selectionPage?.has_more;
  }
  function updateScope(){
    const source=el("source").value,online=source==="online";
    if(!online)stageOptions(source);
    shownSelection=onlinePage?.selection_key;
    let note;
    if(tooFew()){
      const span=online?(el("selected").checked?"已勾选":"当前检索"):el("source").selectedOptions[0].textContent+" · IMG / CUB";
      el("scope").textContent=(online&&!onlinePage?"当前任务还没有检索记录。":span+" "+candidateCount()+" 景。")+
        (candidateCount(true)>=2||source==="production"?"需要两次不同观测，请补选影像或切换候选来源。":"");
      selectionControls();
      return;
    }
    if(online){
      note=(onlinePage?`当前检索已载入 ${onlinePage.total_loaded} 景，勾选 ${onlinePage.selected_count} 景。`:"请先检索影像或打开历史检索。")+
        (el("selected").checked?"跨页使用已勾选影像。":"分析全部记录，忽略列表临时筛选。");
    }else if(fixedIds(source)){
      const ids=fixedIds(source),n=ids.length;
      note=(source==="processing-filter"?"处理页筛选匹配 "+n+" 项，包含所有匹配页。":`本次输入 ${inputs.ids.length} 项，其中 IMG / CUB ${n} 景。`)+
        (n<=2&&n?ids.map(id=>window.productionUI.inputPath(id)?.split("/").pop()).join("、")+"。":"");
    }else{
      const only=source==="local-selected";
      const count=candidateCount(),marked=(inputs||localCounts)?.selected||0;
      note=(only?"本地勾选":"本地全部")+" · IMG / CUB "+count+" 景。";
      if(only&&marked<candidateCount(true))note+="切换「本地全部」可比较 "+candidateCount(true)+" 景。";
      else if(!only&&marked>0&&marked<count)note+=marked===1?"只勾选了 1 景，当前包含未勾选影像。":"切换「本地勾选」只比较 "+marked+" 景。";
      note+="忽略列表临时筛选。";
    }
    if(online&&!el("selected").checked&&onlinePage?.matched!==onlinePage?.total_loaded&&onlinePage){
      note="本次按检索全部 "+onlinePage.total_loaded+" 景配对，列表筛出的 "+onlinePage.matched+" 景不作为限制。已勾选 "+onlinePage.selected_count+" 景。";
    }
    el("scope").textContent=note+(fromProcessing()?"筛选不更改目录勾选或处理输入。":"")+
      (!online?"状态数量按目录估算，同景多版本筛选后只取一份。":"")+
      (!online&&fullLocal()?"按整幅足迹筛选，不套用研究区覆盖门槛。预估以表内像对重叠范围为准，出图按最终组合。":(online&&onlinePage?.region_snapshot)?"按本次检索的研究区快照计算。":current.region?"按已保存的研究区计算共同覆盖率。":"未保存研究区，仅比较足迹重叠，限首景附近半球。");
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
    localNotice="";
    pendingRestore=null;
    pair=null;
    if(el("view").value==="pair")el("view").value="manual";
    el("view").querySelector('[value="pair"]').hidden=true;
    el("bulk").open=false;
    limits.refresh();
    results=null;
    el("list").replaceChildren();
    showSelection(false);
    updateScope();
    message();
  }
  function direction(){
    const source=el("view").value;
    traceSelection={};
    for(const name of ["az","el"]){
      const manual=source==="manual";
      el(name).parentElement.hidden=!manual;
      el(name).required=manual;
      el(name).disabled=busy||!manual;
    }
    let target=source==="pair"&&pair?pair.label+" · ":"";
    if(source==="online"){
      target="检索勾选 "+(onlinePage?.selected_count??0)+" 景 · ";
      if(onlinePage?.selection_key)traceSelection.selection_key=onlinePage.selection_key;
    }else if(source==="local"){
      const counts=window.productionUI.pairSources();
      target="本地勾选 "+counts.selected+" 景 · ";
      if(counts.selectedIds)traceSelection.selected_ids=counts.selectedIds;
      if(counts.selectedIds?.length&&counts.selectedIds.length<=2){
        const names=counts.selectedIds.map(id=>window.productionUI.inputPath?.(id)?.split("/").pop());
        if(names.every(Boolean))target+=names.join(" ＋ ")+" · ";
      }
    }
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
      clearReports();
      action(async live=>{
        const items=await api(url()+"terrain");
        if(live())await historyList(items);
      });
    }
  }
  // 保留用户在同一检索下亲自调整的参数，固定输入或两景核对不套用自动门槛。
  const presets=new Map();
  const limits=window.pairConditions.mount("an"),numeric=limits.fields;
  let fromSmart=false,handoff=null,unsavedLimits=false;
  const prefKey=()=>[task,el("source").value,el("source").value==="online"?openedSearch:""].join("/");
  const smartDraft=()=>fromSmart&&handoff?.key===prefKey()?handoff.draft:null;
  const defaultLimits=()=>el("source").value==="online"&&
    !(el("selected").checked&&onlinePage?.selected_count===2)&&onlinePage?.total_loaded!==2?window.pairConditions.recommended:{};
  function remember(name,value){
    const key=prefKey(),stored=presets.get(key)||{};
    stored[name]=value;presets.set(key,stored);
    const draft=smartDraft();
    if(draft)draft[name]=value;
  }
  function rememberLimits(){
    unsavedLimits=numeric.some(field=>!field.validity.valid);
    if(!unsavedLimits){
      const whole=wholePairs(),previous=presets.get(prefKey())?.limits;
      remember("limits",Object.fromEntries(numeric.map(field=>[field.name,
        whole&&needsArea(field.name)?previous?.[field.name]??"":field.value])));
    }
  }
  // 手动放宽到整个目录只沿用到本次勾选。等量换景后也回到勾选范围。
  let catalogEntry=false,allForSelection=null;
  const localSelectionKey=()=>JSON.stringify([task,localCounts.all,localCounts.selectedIds]);
  function restoreSource(onlyPair=false,opening=false){
    if(el("source").value!=="online"&&!inputs){
      localCounts=window.productionUI.pairSources();
      if(catalogEntry){
        if(opening){
          if(allForSelection!==localSelectionKey())allForSelection=null;
          if(localCounts.selected>=2&&!allForSelection)el("source").value="local-selected";
        }else{
          allForSelection=el("source").value==="local"&&localCounts.selected>=2?localSelectionKey():null;
        }
      }
    }
    const stored=presets.get(prefKey())||{},draft=smartDraft();
    if(el("source").value==="online"){
      const autoOnly=onlinePage?.selected_count>=2;
      el("selected").checked=onlyPair||(draft?.only??stored.only??autoOnly);
      if(!draft&&stored.only==null&&stored.lastDefault!=null&&stored.lastDefault!==autoOnly)
        stored.notice=autoOnly?"已勾选至少 2 景，默认仅使用勾选影像。":"勾选不足 2 景，默认从整次检索筛选。";
      stored.lastDefault=autoOnly;
      presets.set(prefKey(),stored);
    }else el("selected").checked=false;
    unsavedLimits=false;
    const whole=wholePairs(),values=draft?.limits??stored.limits??defaultLimits();
    el("effective-status").value=whole?"all":stored.status??"all";
    limits.write(whole?{...values,min_coverage:"",min_effective:""}:values);
    el("quality").value=draft?.quality??stored.quality??"texture";
    el("goal").value=window.targetsUI?.saved()?.settings.coverage??draft?.target??stored.target??100;
    el("order").value=whole?"score":stored.order??"score";
  }
  function changeLimits(values,partial=false){
    limits.write(values,partial);rememberLimits();scope();
  }
  el("defaults").onclick=()=>changeLimits(window.pairConditions.recommended,true);
  el("clear-limits").onclick=()=>changeLimits({});
  el("goal").addEventListener("change",()=>{
    if(!el("goal").readOnly&&el("goal").checkValidity())remember("target",el("goal").value);
  });
  el("quality").addEventListener("change",()=>remember("quality",el("quality").value));
  function open(source,terrain,smart=false,onlyPair=false,batch=false,matched=null){
    if(!current||dialog.open||source==="online"&&onlineBusy)return;
    session++;generation++;
    if(busy)lock(false);
    if(task!==current.id)el("trace").reset();
    task=current.id;
    openedRevision=current.revision;
    openedSearch=onlineSession;openedArea=onlinePage?.area_key;
    fromSmart=smart;
    el("close").textContent=smart?"返回智能选片":"返回";
    limits.resetView();
    selected.clear();selectionPage=null;
    el("view").value="manual";
    clearReports();
    el("stop").hidden=el("pause").hidden=el("progress").hidden=true;
    el("filter").reset();
    catalogEntry=source==="local";
    inputs=source==="production"?window.productionUI.pairSources():null;
    matchedFiles=matched;
    el("source").querySelector('[value="production"]').hidden=!inputs;
    el("source").querySelector('[value="processing-filter"]').hidden=!matched;
    el("source").value=matched?"processing-filter":batch?(inputs.selected>=2?"local-selected":"local"):source;
    el("local-stage").value="";
    if(smart){
      // 智能带入值只属于本次工作。切换到本地再回来时保留手动草稿，
      // 同一智能窗口重新进入时，只有上游参数改变才重新带入。
      const draft={only:$("sm-only").checked,target:$("sm-target").value};
      if($("sm-mode").value!=="single"){
        draft.quality=$("sm-mask").value;
        draft.limits=Object.fromEntries(numeric.map(f=>[f.name,$("sm-"+f.name).value]));
      }
      const key=prefKey(),signature=JSON.stringify(draft);
      if(handoff?.key!==key||handoff.signature!==signature)handoff={key,signature,draft};
    }
    restoreSource(onlyPair,true);
    scope();tab(terrain);
    showDefaultNotice();
    dialog.showModal();dialog.scrollTop=0;
  }
  function showDefaultNotice(){
    const stored=presets.get(prefKey());
    if(stored?.notice){message(stored.notice);delete stored.notice;}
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
    if(!el("combo-actions").hidden)combinationScope();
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
      const utc=observationUTC(scene.observed_at);
      const when=node("td",utc?utc.replace("T"," ").slice(0,19):"—");
      when.title=utc||"观测时间未知";
      row.append(node("td",scene.scene),when,buttons);
      return row;
    }));
  }
  async function readSelection(offset=0){
    const search=openedSearch,owner=session;
    if(!search||!sameSearch()||results?.source==="online"&&results.search_id!==search)throw new Error("检索已切换，请重新筛选");
    const page=await api(onlineBase(task,search)+"/selection?offset="+offset);
    if(owner!==session||!sameSearch())throw new Error("检索已切换，请重新筛选");
    // 筛选响应和勾选列表是两次读取，不能把不同批次的成员拼成同一次筛选。
    if(page.selection_key!==onlinePage?.selection_key){
      await loadOnlinePage();
      if(owner!==session||!sameSearch())throw Error("检索已切换，请重新筛选");
      if(el("selected").checked){
        scope();
        throw Error("勾选已变化，已刷新候选范围。请核对后重新筛选。");
      }
      // 全范围的手动组合独立于勾选，单纯更新勾选标记不清空组合。
      updateScope();
      if(page.selection_key!==onlinePage.selection_key)throw Error("勾选仍在变化，请重新核对。");
    }
    if(offset&&!page.items.length)return readSelection(Math.max(0,offset-50));
    selectionPage=page;
    selected=new Set(page.selected_ids);
    markPairs();
  }
  function changeSelection(scenes,checked,row){
    return action(async live=>{
      try{
        check();
        if(results?.source==="local"){
          const id=scenes[0].id;
          await api("tasks/"+task+"/selection","POST",{id,selected:checked});
          if(!live())return;
          checked?selected.add(id):selected.delete(id);
          await loadCatalog();
          if(!live())return;
          localCounts=window.productionUI.pairSources();
          return;
        }
        if(!onlineSession||results&&results.search_id!==onlineSession)throw new Error("检索已切换，请重新筛选");
        const ids=scenes.map(s=>s.id);
        await selectOnline(ids,checked);
        if(!live())return;
        for(const id of ids)checked?selected.add(id):selected.delete(id);
        if(!el("selection").hidden){
          closeFootprints();
          await readSelection(selectionPage.offset);
          renderSelection();
        }else if(checked)locate(scenes,row);
      }finally{if(live()){markPairs();updateScope();}}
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
    if(data!==results||!sameSearch())return;
    if(data.source==="online"){
      await loadOnlinePage();
      if(data!==results||!sameSearch())return;
      await readSelection();
    }else{
      for(const p of data.items)for(const scene of [p.left,p.right])
        checked?selected.add(scene.id):selected.delete(scene.id);
      await loadCatalog();
      if(data!==results||!sameSearch())return;
      localCounts=window.productionUI.pairSources();
      markPairs();
    }
    updateScope();
    message((checked?"已勾选":"已取消勾选")+data.matched+" 对涉及的 "+data.matched_scenes+
      " 景"+(data.source==="local"?"本地影像":"检索影像")+"，已按影像去重，保留其他勾选。");
  }
  el("select-all").onclick=()=>action(()=>markMatched(true));
  el("clear-all").onclick=()=>action(()=>markMatched(false));
  $("batch-dialog").addEventListener("manifest-saved",event=>{
    if(dialog.open){
      message(event.detail);
      const open=node("button","核对此清单");
      const manifest=downloadManifest;
      open.onclick=()=>{
        if(manifest!==downloadManifest||busy)return;
        leavePicker();
        viewSavedManifest();
      };
      el("message").append(" ",open);
    }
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
  let localNotice="";
  const localReady=()=>results?.source==="local"&&!!results.items.length;
  const localPairKey=i=>{
    const {left,right}=results.items[i];
    return JSON.stringify([left.id,right.id].sort());
  };
  const localSceneCount=()=>new Set([...combination].flatMap(i=>{
    const {left,right}=results.items[i];
    return [left.id,right.id];
  })).size;
  function localControls(){
    const local=localReady();
    for(const name of ["local-add","local-recommend","local-send","local-control","local-note"])el(name).hidden=!local;
    el("combination-title").textContent=local?"批量 DEM":"手动组合";
    if(!local)return;
    const n=combination.size,scenes=localSceneCount(),shown=results.items.length;
    el("local-control").hidden=el("local-send").hidden=!n;
    const ready=[...combination].every(i=>[results.items[i].left,results.items[i].right].every(s=>s.input_stage==="camera"));
    for(const name of ["local-control","preview-control"]){
      el(name).disabled=busy||!n||scenes>64;
      el(name).textContent=ready?"按组合建控制网":"先准备相机再构网";
      el(name).title="保留 "+n+" 对、"+scenes+" 景。构网并联合平差后，可按原组合生成 DEM，再融合成一幅。";
    }
    el("local-add").textContent="加入表内 "+shown+" 对";
    el("local-add").disabled=busy||n===shown;
    el("local-recommend").hidden=!results.region;
    el("local-recommend").disabled=busy||!results.region;
    el("local-recommend").classList.toggle("primary",!n);
    for(const name of ["local-send","preview-send"]){
      el(name).disabled=busy||!n||scenes>64;
      el(name).textContent=n?"带入批量 DEM（"+n+" 对 · "+scenes+" 景）":"带入批量 DEM";
    }
    const limit=results.matched>shown?"仅对当前排序前 "+shown+" 对推荐或批量加入，其余 "+(results.matched-shown)+" 对未纳入。":"";
    el("local-note").classList.toggle("warning",scenes>64||!!limit);
    el("local-note").textContent=limit+(results.scope_warning?"暂不能预估覆盖。"+results.scope_warning+"。":"")+localNotice+(scenes>64?
      "组合超过 64 景，请移出部分像对或用推荐组合。":
      n?"要融合成一幅，请先构网并联合平差。直接带入批量 DEM 可逐对独立出图。":results.region?"可推荐互补覆盖，也可手动加入像对。推荐只用于初筛。":"可手动添加或加入表内像对。");
  }
  function closeDem(){
    demTicket++;
    demMap?.dispose();demMap=null;
    displayed=[];
    el("dem-pane").hidden=true;
    el("combo-actions").hidden=true;
    el("preview-control").hidden=el("preview-send").hidden=true;
    el("dem-visual").hidden=true;
    el("list").querySelector(".an-current")?.classList.remove("an-current");
  }
  function syncCombination(){
    el("dem-tools").hidden=!combination.size&&!localReady();
    localControls();
    el("combined").textContent="查看组合（"+combination.size+" 对）";
    el("reset-pairs").hidden=!combination.size;
    el("combined").hidden=!combination.size||!results?.region;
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
    localNotice="";
    combinedInfo=null;
    if(combination.has(i))combination.delete(i);
    else if(localReady()&&[...combination].some(j=>localPairKey(j)===localPairKey(i)))
      localNotice="该像对已加入。";
    else combination.add(i);
    syncCombination();
    if(combination.size)previewDem([...combination],true);
    else closeFootprints();
  }
  el("local-add").onclick=()=>action(()=>{
    check();
    if(!localReady())return;
    const before=combination.size,seen=new Set([...combination].map(localPairKey));
    for(const i of results.items.keys()){
      const key=localPairKey(i);
      if(!seen.has(key)){seen.add(key);combination.add(i);}
    }
    const added=combination.size-before;
    localNotice="新增 "+added+" 对，跳过已加入或重复的 "+(results.items.length-added)+" 对。";
    syncCombination();
    previewDem([...combination],true);
  });
  el("local-recommend").onclick=()=>action(async live=>{
    check();
    if(!localReady())return;
    const data=results,mask=el("quality").value;
    el("local-note").textContent="正在比较 "+data.items.length+" 对可补充的覆盖范围…";
    const rec=await api(url()+"pairs/coverage","POST",{
      token:data.selection_token,indices:[...data.items.keys()],mask,recommend:true
    });
    if(!live()||results!==data||el("quality").value!==mask)return;
    check();
    const next=rec.indices;
    if(!Array.isArray(next)||next.some(i=>!Number.isInteger(i)||!data.items[i])||
       new Set(next.map(localPairKey)).size!==next.length)throw Error("推荐像对与列表不一致，请重新筛选。");
    if(!next.length){
      localNotice=(rec.message||"未找到合适的互补像对。")+(combination.size?"已保留原组合。":"");
      return;
    }
    const old=[...combination];
    if(old.length&&(old.length!==next.length||next.some((i,j)=>old[j]!==i))&&
       !confirm("用推荐的 "+next.length+" 对替换当前 "+old.length+" 对组合？目录勾选和本次处理输入不变。"))return;
    combination.clear();
    for(const i of next)combination.add(i);
    localNotice=rec.message||"已推荐 "+next.length+" 对，请核对覆盖范围。";
    syncCombination();
    previewDem(next,true);
  });
  const sendCombination=control=>action(async live=>{
    check();
    if(!localReady()||!combination.size||localSceneCount()>64)return;
    const data=results,guard=()=>live()&&results===data&&!dirty&&!saving;
    const pairs=[...combination].map(i=>{
      const {left,right}=data.items[i];
      return {left,right};
    });
    if(await window.productionUI.useLocalPairs(pairs,guard,control)&&live())leavePicker();
  });
  el("local-send").onclick=el("preview-send").onclick=()=>sendCombination(false);
  el("local-control").onclick=el("preview-control").onclick=()=>sendCombination(true);
  const pairKey=p=>[p.left.scene,p.right.scene].join("+");
  // 同一目录 ID 对应的文件发生变化后，重排不能把新文件自动放回旧组合。
  const pairIds=p=>JSON.stringify([p.left,p.right].map(side=>[
    side.id,side.input_stage,side.file_version?.path,side.file_version?.size,side.file_version?.mtime_ns
  ]));
  function combinationScope(){
    const ids=new Set(displayed.flatMap(i=>[results.items[i].left.id,results.items[i].right.id]));
    const outside=[...selected].filter(id=>!ids.has(id)).length;
    const extra=ids.size-(selected.size-outside);
    const summary=el("combo-difference");
    const within=extra?"（含 "+extra+" 景未勾选影像）":"";
    const scope=outside?"组合外 "+outside+" 景不加入。":extra?"组合外 0 景":"与勾选影像一致。";
    summary.textContent=displayed.length+" 对共 "+ids.size+" 景"+within+" · "+scope;
    summary.classList.toggle("warning",!!(outside||extra));
  }
  const combo=el("combo-dialog");
  let writing=false,proposal=null,comboRequest=0;
  function comboStatus(text,error=false){
    el("combo-status").textContent=text;
    el("combo-status").classList.toggle("error",error);
  }
  async function prepareCombination(){
    const ticket=++comboRequest,data=results,indices=[...displayed];
    const owns=()=>ticket===comboRequest&&combo.open&&dialog.open&&results===data;
    const valid=()=>owns()&&sameSearch()&&onlineSession===data.search_id;
    proposal=null;
    el("combo-list").replaceChildren();
    el("combo-apply").disabled=true;
    comboStatus("正在核对本地影像与组合内缺项…");
    try{
      check();
      const base=onlineBase(task,data.search_id);
      const result=await api(base+"/smart","POST",{
        target:el("goal").valueAsNumber,variant:el("combo-kind").value,
        combination:{token:data.selection_token,indices,mask:el("quality").value}
      });
      if(!owns())return;
      if(!valid())throw Error("任务或检索已切换，请重新筛选。");
      const plan=result.plans[0];
      if(plan.groups.length!==indices.length||indices.some((n,i)=>plan.groups[i].key!==pairKey(data.items[n])))
        throw Error("预览组合已变化，请重新筛选。");
      for(const item of plan.items){
        const row=node("tr"),refs=plan.groups.flatMap((g,i)=>g.scenes.includes(item.scene)?[i+1]:[]);
        const label=item.local.available?"复用本地文件":item.local.state==="label"?"仅补标签":"加入清单";
        row.append(node("td",item.scene),node("td",refs.join("、")),node("td",label));
        row.title=item.local.path||item.local.reason||"";
        el("combo-list").append(row);
      }
      const issues=plan.groups.filter(g=>g.reason||!g.coverage).length;
      comboStatus("预计覆盖 "+percent(plan.coverage)+"，"+(plan.satisfied?"达到":"未达到")+"目标 "+result.options.target+"%。"+
        "复用本地 "+(plan.count-plan.downloads)+" 景，待补 "+plan.downloads+" 景。"+
        (issues?issues+" 对仍待核验或缺少共同覆盖，请核对后保存。":"")+
        (plan.downloads?"仅将缺项和配套标签存为独立清单，不会开始下载。":"全部已在本地，无需生成下载清单。"));
      proposal={base,valid,token:result.token};
      el("combo-apply").textContent=plan.downloads?"保存方案并加入清单":"保存并关联本地影像";
      el("combo-apply").disabled=false;
    }catch(e){if(owns())comboStatus(e.message,true);}
  }
  el("combo-save").onclick=()=>{
    if(busy||writing||downloadBusy||!joint||!displayed.length||results?.search_id!==onlineSession)return;
    if(!el("goal").reportValidity())return;
    el("combo-kind").disabled=false;
    el("combo-apply").hidden=false;
    el("combo-view").hidden=el("combo-plan").hidden=true;
    el("combo-info").textContent=el("combo-difference").textContent+" 保留像对关系，不改动检索勾选和普通待选文件。";
    combo.showModal();
    prepareCombination();
  };
  el("combo-kind").onchange=prepareCombination;
  el("combo-close").onclick=()=>combo.close();
  combo.addEventListener("cancel",e=>{if(writing)e.preventDefault();});
  el("combo-apply").onclick=async()=>{
    if(writing||!proposal)return;
    if(!proposal.valid())return comboStatus("任务或检索已切换，请重新筛选。",true);
    const {base,valid,token}=proposal;
    writing=true;
    el("combo-close").disabled=el("combo-apply").disabled=el("combo-kind").disabled=true;
    comboStatus("正在复核本地文件并保存组合…");
    try{
      check();
      const plan=await window.selectionUI.saveProposal(base,token,"manual",[],el("combo-stop"),valid,comboStatus);
      if(!valid())return;
      proposal=null;
      el("combo-apply").hidden=true;
      const text="已保存方案 "+plan.version+" · "+plan.groups.length+" 对 · "+plan.items.length+" 景 · "+
        (plan.manifest_id?"清单 "+plan.manifest_files+" 个文件，未开始下载。":"已全部关联本地影像。");
      comboStatus(text);message(text);
      el("combo-plan").hidden=false;
      el("combo-plan").onclick=()=>{
        if(!valid())return comboStatus("任务或检索已切换，请重新打开已保存方案。",true);
        combo.close();returnToSmart();window.selectionUI.openCombination(plan);
      };
      try{
        await Promise.all([loadCatalog(),...(plan.manifest_id?[loadDownloadPreparation(plan.manifest_id)]:[])]);
        if(!valid())return;
        el("combo-view").hidden=!plan.manifest_id||downloadManifest?.id!==plan.manifest_id;
        el("combo-view").onclick=()=>{
          if(!valid()||downloadManifest?.id!==plan.manifest_id)return comboStatus("当前清单已切换，请从已保存方案打开。",true);
          combo.close();leavePicker();viewSavedManifest();
        };
      }catch(e){if(valid())comboStatus(text+" 刷新失败，请重新打开清单。"+e.message,true);}
    }catch(e){if(valid())comboStatus(e.message,true);}
    finally{
      writing=false;el("combo-close").disabled=false;
      if(proposal?.valid())el("combo-apply").disabled=el("combo-kind").disabled=false;
    }
  };
  const percent=n=>n>0&&n<.01?"<0.01%":n<100&&n>99.99?">99.99%":fmt(n,"%");
  function revealDem(){
    const pane=el("dem-pane"),tools=el("auto");
    pane.scrollIntoView({block:"nearest"});
    // 固定标题会因窗口宽度和勾选数换行。能放下时将参数与预览一起留在标题下方。
    const top=dialog.querySelector(":scope > .panel-heading").getBoundingClientRect().bottom+6;
    const box=pane.getBoundingClientRect(),bottom=dialog.getBoundingClientRect().bottom-4;
    const start=tools.getBoundingClientRect().top;
    const showTools=!tools.hidden&&box.bottom-start<=bottom-top;
    const clipped=top-(showTools?start:box.top);
    if(clipped>0)dialog.scrollTop-=Math.ceil(clipped);
  }
  async function previewDem(indices,combined){
    closeFootprints();
    if(!results?.region)return;
    const ticket=demTicket,data=results;
    if(combined)combinedInfo=null;
    displayed=indices;joint=combined;
    dialog.classList.add("with-footprints");
    el("dem-pane").hidden=false;
    el("preview-control").hidden=el("preview-send").hidden=!combined||!localReady();
    el("dem-title").textContent=combined?"联合预估 · "+indices.length+" 对":"单对预估 · 第 "+(indices[0]+1)+" 对";
    if(!combined)el("list").rows[indices[0]]?.classList.add("an-current");
    el("dem-status").textContent="正在计算共同覆盖…";
    try{
      const mask=el("quality").value;
      const info=await api(url()+"pairs/coverage","POST",{token:data.selection_token,indices,mask});
      if(ticket!==demTicket||data!==results||!dialog.open)return;
      if(!sameSearch())throw Error("任务或检索已切换，请重新筛选。");
      const a=info.areas,stats=el("dem-summary"),members=el("dem-members");
      if(combined)combinedInfo=info.contributions;
      if(combined&&data.source==="online"){
        combinationScope();
        el("combo-actions").hidden=false;
      }
      const label=el("quality").selectedOptions[0].textContent;
      const valid=combined?null:data.items[indices[0]].effective?.coverage;
      el("dem-status").textContent=(data.output_scope==="images"?"以表内像对重叠范围为准 · ":"")+"几何交集覆盖 "+percent(a.geometry)+
        (Number.isFinite(valid)?" · 共同有效 "+percent(valid):"")+" · 按"+label+"预估";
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
      const old=data.source==="online"&&onlinePage?.effective_current===false;
      el("dem-analyze").textContent=(old?"核验旧区 ":"补分析 ")+ids.length+" 景"+(info.pending.length>50?"（首批）":"");
      el("dem-analyze").title="优先使用本地数据，必要时读取官方预览。完成后按原组合刷新。";
      el("dem-analyze").onclick=()=>{
        if(busy||ticket!==demTicket||data!==results||data.search_id!==onlineSession)return;
        automatic(false,null,ids);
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
        (a.redundant?"蓝色区域有至少两对重复覆盖，共用影像的像对可能相关。":"")+
        (old?"旧范围仅供预览。请按已保存的研究区重新检索后再保存组合。":
         info.pending.length&&data.source==="online"?"先补分析有效区，再智能补缺。":"")+
        "未校验地形遮挡与密集匹配，实际 DEM 以重建结果为准。";
      revealDem();
    }catch(e){
      if(ticket===demTicket){el("dem-visual").hidden=true;el("dem-status").textContent=e.message;}
    }
  }
  el("dem-close").onclick=closeFootprints;
  el("dem-fit").onclick=()=>demMap?.map.fit("region");
  el("combined").onclick=()=>previewDem([...combination],true);
  el("quality").onchange=()=>{
    combinedInfo=null;autoControls();updateVerification();
    if(localReady()){localNotice=combination.size?"已更新预估，保留原组合。":"";localControls();}
    if(displayed.length)previewDem(displayed,joint);
  };
  el("reset-pairs").onclick=()=>{combination.clear();combinedInfo=null;localNotice="";syncCombination();closeFootprints();};
  function leavePicker(){
    if(fromSmart)$("smart-dialog").close();
    dialog.close();
  }
  el("search").onclick=()=>{
    leavePicker();
    window.workbenchView.show("online-search-panel");
    window.searchWorkspace.open("query");
  };
  el("import").onclick=()=>{
    leavePicker();
    window.workbenchView.show("input-panel");
    $("catalog-import").click();
  };
  el("use-all").onclick=()=>{
    if(el("source").value==="online"){el("selected").click();return;}
    el("source").value="local";
    el("source").dispatchEvent(new Event("input",{bubbles:true}));
  };
  function returnToSmart(){
    if(fromSmart)dialog.close();
  }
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
      revealDem();
      return;
    }
    if(!el("filter").reportValidity()||!el("goal").reportValidity())return;
    const issue=contextIssue();
    if(issue)return message(issue,true);
    returnToSmart();
    window.selectionUI.fromPairs(criteria(),el("quality").value,el("goal").valueAsNumber,
      {keys:[...combination].map(i=>pairKey(results.items[i]))});
  };
  const layerName=()=>({mask:"有效区",signal:"对比度",texture:"纹理"})[el("quality").value];
  function verifyCell(item,index,cell,job=null,only=null){
    const data=results,mask=el("quality").value,scenes=[item.left,item.right];
    const state=s=>data.verification_states?.[s.scene]||{status:"pending",ready:[]};
    const missing=scenes.filter(s=>!state(s).ready.includes(mask));
    const known=Number.isFinite(item.effective?.coverage);
    cell.replaceChildren();
    if(!data.verification_states){
      cell.textContent=data.output_scope==="images"?"整幅未核验":"未设研究区";
      return;
    }
    if(known){
      window.effectiveUI.pairCell(item,cell);
      for(const [key,label] of [["texture","共同纹理候选"],["signal","共同对比度"]]){
        if((key==="signal"&&mask!=="signal")||!Number.isFinite(item.effective[key]))continue;
        const detail=node("small",label+" "+fmt(item.effective[key],"%"),"an-check-note");
        detail.title="两景"+label+"占研究区面积的比例，未进行实际立体匹配";
        cell.append(detail);
      }
    }
    if(!missing.length)return;
    const relevant=missing.filter(s=>!only||only.has(s.id));
    if(job&&relevant.length){
      const checked=job.checked||{};
      const done=relevant.filter(s=>checked[s.id]);
      const failed=done.some(s=>checked[s.id]!=="known");
      const running=relevant.some(s=>job.active_id===s.id);
      const label=running?"核验中":done.length===relevant.length?(failed?"需复核":relevant.length===missing.length?"计算交集…":"已核一景"):"排队中";
      const line=node("span",label,"an-work");
      line.dataset.failed=String(failed);
      cell.append(line,node("small",layerName()+" · "+(done.length+2-missing.length)+"/2 景","an-check-note"));
      return;
    }
    const issues=missing.map(s=>state(s));
    const retry=issues.some(m=>["unknown","failed"].includes(m.status));
    const partial=issues.some(m=>m.status==="partial");
    const check=node("button",retry?"重试此对":partial?"继续核验":known?"补核"+layerName():"核验此对","an-check");
    if(onlinePage?.effective_current===false)check.textContent="核验旧区";
    check.type="button";check.disabled=busy;
    check.title=missing.map(s=>s.scene+" · "+(state(s).reason||"缺少"+layerName()+"结果")).join("\n")+"\n优先本地，必要时分段读取官方预览。";
    check.onclick=()=>automatic(false,index);
    cell.append(check);
    if(!known){
      const reason=issues.some(m=>m.status==="failed")?"核验失败":retry?"缺少依据":partial?"部分完成":missing.length===1?"缺 1 景":"未分析";
      const detail=node("button",reason+" ›","an-check-detail");
      detail.disabled=busy;
      detail.title="查看两景的状态、来源和原因";
      detail.onclick=()=>window.effectiveUI.show(scenes.map(s=>s.id),false);
      cell.append(detail);
    }
  }
  function updateVerification(job=null,only=null){
    if(results?.source!=="online")return;
    results.items.forEach((item,i)=>verifyCell(item,i,el("list").rows[i].cells[3],job,only));
  }
  function backToSearch(){
    leavePicker();
    window.workbenchView.show("online-search-panel");
    window.searchWorkspace.open("filter");
  }
  function renderExclusions(data){
    const root=el("exclusions"),reasons=data.exclusions||[];
    root.replaceChildren();
    root.hidden=!reasons.length;
    if(!reasons.length)return;
    const rows=node("div"),conditions=window.pairConditions;
    const status=el("effective-status").selectedOptions[0].textContent;
    const total=reasons.reduce((sum,r)=>sum+r.count,0);
    for(const entry of reasons){
      const line=node("div",conditions.describeExclusion(entry,data.filters,status));
      const key=entry.key;
      if(conditions.keys.includes(key)||key==="effective_status"){
        const adjust=node("button",key==="effective_status"?"调整状态":"调整条件","link");
        adjust.onclick=()=>key==="effective_status"?el("effective-status").focus():limits.focus(key);
        adjust.setAttribute("aria-label",adjust.textContent+" · "+line.textContent);
        line.append(" ",adjust);
      }
      rows.append(line);
    }
    if(!data.matched&&data.source==="online"&&!rows.querySelector("button")){
      const back=node("button","返回补选","link");
      back.onclick=backToSearch;rows.firstChild.append(" ",back);
    }
    if(data.matched||reasons.length>1){
      const more=node("details");
      more.open=!data.matched;
      more.append(node("summary",total+" 对未入选"+(reasons.length>1?" · 每对只计一个原因":"")),rows);
      root.append(more);
    }else root.append(rows);
  }
  function renderPairs(data){
    results=data;
    el("select-all").textContent="全选匹配影像（"+data.matched_scenes+" 景）";
    for(const id of ["select-all","clear-all"]){
      el(id).hidden=fromProcessing()||!data.matched_scenes;
      el(id).title="应用到上次筛选的全部 "+data.matched+" 对，包含未展示的像对";
    }
    el("effective-sort").textContent=data.output_scope==="images"?"共同有效":"共同有效 "+({effective_desc:"↓",effective_asc:"↑"}[data.order]||"↕");
    const online=data.source==="online";
    el("results").hidden=false;
    el("count").textContent=`读取 ${data.read} 景 · 可用 ${data.usable} 景 · 符合 ${data.matched} 对`+
      (data.matched>data.limit?` · 按当前排序展示前 ${data.limit} 对`:"");
    const missingOutline=!online&&data.usable<2&&data.skipped["缺少足迹"]>0;
    const twoLocal=missingOutline&&data.read===2&&data.distinct_observations;
    const source=el("source").value;
    const selectedPairHere=twoLocal&&catalogEntry&&source==="local-selected"&&catalogPage?.selected===2;
    const currentPair=twoLocal&&source==="production"&&inputs?.ids.length===2;
    if(missingOutline)el("count").textContent=`读取 ${data.read} 景 · 可计算重叠 ${data.usable} 景 · 暂无法配对`;
    const notes=Object.entries(data.skipped).map(([reason,count])=>reason+" "+count+" 景");
    if(!online&&data.stage_counts){
      const summary=Object.entries(data.stage_counts).filter(([,n])=>n>0)
        .map(([key,n])=>(stages[key]||key)+" "+n+" 景");
      if(summary.length)notes.unshift("可用："+summary.join("、"));
      if(el("local-stage").value&&!data.read)notes.push("所选范围没有此状态的影像，请切换数据状态或候选来源。");
    }
    if(data.source_issues)notes.push(...data.source_issues);
    if(data.supplemented)notes.push("同景资料补充 "+data.supplemented+" 景");
    if(!online&&data.items.some(p=>p.left.sampled_outline||p.right.sampled_outline))
      notes.push("部分足迹取自相机采样轮廓，交会角按观测资料估算。");
    if(missingOutline){
      let advice=data.missing_window_footprints?
        "裁片不能套用整景的地理边界，请提供裁片本身的足迹。":
        "缺少地理边界，无法判断重叠。请补充足迹，或在当前任务中检索同景。";
      if(data.distinct_observations===false)advice+="请核对是否同一传感器的两次不同观测。";
      if(selectedPairHere||currentPair)advice+="若已确认两景覆盖同一区域，可先检查处理方案。";
      notes.push(advice);
    }else if(data.exclusion)notes.push(window.pairConditions.explain(data.exclusion,data.filters));
    else if(!data.matched&&!data.exclusions?.length)notes.push(data.usable<2?"可用影像不足两景，请先补选不同次观测。":"未找到符合条件的不同次观测，请核对足迹或调整门槛。");
    if(data.read===2&&data.items.length===1){
      const {angle,effective}=data.items[0],defaults=window.pairConditions.recommended;
      const texture=Number.isFinite(effective?.texture)&&effective.texture<effective.coverage?
        "，其中有共同纹理的候选区占研究区 "+fmt(effective.texture,"%"):"";
      const shared=Number.isFinite(effective?.coverage)?"共同有效覆盖 "+fmt(effective.coverage,"%")+texture+"。":"共同有效覆盖待核验。";
      const reason=!Number.isFinite(angle)?"观测方向缺失，请先核对交会角。":
        angle<=0||angle>=90?"，不适合立体重建，请另选观测角度。":
        angle<defaults.min_angle?"，低于推荐下限 "+defaults.min_angle+"°，高差可能难以分辨。":
        angle>defaults.max_angle?"，高于推荐上限 "+defaults.max_angle+"°，请检查地形遮挡。":
        effective?.coverage===0?"，但两景没有共同有效区。":effective?.texture===0?"，但未识别出共同纹理候选。":
        "。还需检查"+(texture?"实际匹配。":"共同纹理和实际匹配。");
      notes.push(shared+(Number.isFinite(angle)?"交会角约 "+fmt(angle,"°"):"")+reason);
    }
    el("skipped").textContent=notes.join(" · ");
    renderExclusions(data);
    const selectedPair=online&&data.read===2&&el("selected").checked;
    const otherScene=["same_observation","different_sensors","no_common_area"].includes(data.exclusion?.key);
    if(selectedPairHere||currentPair){
      const back=node("button",currentPair?"返回影像处理":"用勾选的两景去处理","link");
      back.type="button";
      back.onclick=()=>{
        if(busy||data!==results)return;
        try{check();}catch(e){message(e.message,true);return;}
        const now=window.productionUI.pairSources();
        if(currentPair){
          if(JSON.stringify(now.ids)!==JSON.stringify(inputs.ids)){
            message("本次输入已变化，请返回影像处理重新核对。",true);return;
          }
          leavePicker();$("prod-plan").focus();
          return;
        }
        if(readingCatalog||catalogPage?.selected!==2||$("catalog-process").disabled||
          now.selectedIds.length!==2||!now.selectedIds.every(id=>screenedIds?.has(id))){
          message("勾选已变化，请返回本地输入重新核对。",true);return;
        }
        leavePicker();$("catalog-process").click();
      };
      el("skipped").append(" ",back);
    }else if(online&&!data.matched&&(data.usable<2||otherScene)){
      const back=node("button","返回补选","link");
      back.onclick=backToSearch;
      el("skipped").append(" ",back);
    }else if(data.exclusion?.key==="effective_status"){
      const status=node("button","调整共同有效状态","link");
      status.onclick=()=>el("effective-status").focus();
      el("skipped").append(" ",status);
    }else if(!data.matched&&!data.exclusions?.length&&data.usable>=2&&(!data.exclusion||window.pairConditions.keys.includes(data.exclusion.key))&&numeric.some(field=>field.value!=="")){
      if(selectedPair&&data.exclusion?.key==="min_effective"&&data.exclusion.value==null&&onlinePage?.effective_key){
        const view=node("button","查看两景有效区","link");
        view.onclick=()=>{
          if($("ef-scope").disabled||onlineBusy||onlinePage?.selected_count!==2){
            message("当前范围正在更新，请核对勾选后重试。");
            return;
          }
          leavePicker();
          window.workbenchView.show("online-search-panel");
          window.searchWorkspace.open("analysis",{selected:true});
          $("ef-scope").focus();
        };
        el("skipped").append(" ",view);
      }
      const adjust=node("button","调整像对条件","link");
      adjust.onclick=()=>limits.focus(data.exclusion?.key);
      el("skipped").append(" ",adjust);
    }
    const list=el("list");
    list.replaceChildren();
    list.parentElement.parentElement.hidden=!data.items.length;
    el("intro").hidden=true;
    el("complete").hidden=!online;
    el("complete").textContent=online&&onlinePage?.effective_current===false?"智能补缺预览":"智能补缺";
    for(const [index,item] of data.items.entries()){
      const row=node("tr"), names=node("td"), coverage=node("td",fmt(item.overlap,"%"));
      coverage.append(node("small",fmt(item.coverage,"%")+" · "+fmt(item.common_m2/1e6," km²")));
      const scenes=[item.left,item.right],ids=scenes.map(scene=>scene.id);
      const times=scenes.map(scene=>observationUTC(scene.observed_at));
      const sameDay=times[0].slice(0,10)===times[1].slice(0,10);
      for(const [i,scene] of scenes.entries()){
        const line=node(fromProcessing()?"div":"label",undefined,"an-scene");
        if(!fromProcessing()){
          const box=node("input");
          box.type="checkbox";box.value=scene.id;
          box.setAttribute("aria-label","勾选影像 "+scene.scene);
          box.onchange=()=>changeSelection([scene],box.checked,row);
          line.append(box);
        }
        const when=node("time",times[i].replace("T"," ").slice(0,sameDay?19:10)||"—");
        when.title=times[i]||"观测时间未知";
        line.append(node("span",scene.scene));
        if(!online&&scene.input_stage)line.append(node("small",stages[scene.input_stage]||scene.input_stage,"an-stage"));
        line.append(when);
        line.title=scene.product+" · "+fmt(scene.resolution," m/px")+(scene.supplemented?" · 同景资料补充":"")+
          (scene.sampled_outline?" · 相机采样轮廓":"");
        if(!online&&scene.file_version?.path)line.title+="\n"+scene.file_version.path;
        names.append(line);
      }
      const apply=node("button",online?"勾选两景":"用于立体处理",online?"an-pick":"an-use");
      if(online)apply.onclick=()=>changeSelection(scenes,true,row);
      else apply.onclick=()=>action(async live=>{
        check();
        const before=window.productionUI.pairSources();
        if(before.pair&&before.ids.length===2&&ids.every((id,i)=>id===before.ids[i])){
          leavePicker();
          window.workbenchView.show("production-panel");
          status("当前左右片与所选像对一致，保留原处理参数和绑定。");
          return;
        }
        if((inputs||before.binding||before.manual&&before.ids.length)&&!confirm(
          "将 "+item.left.scene+" 用作左片，"+item.right.scene+" 用作右片，替换本次处理的 "+before.ids.length+" 项输入。"+
          (before.binding?"将解除本次"+before.binding+"绑定，已保存版本保留。":"")+"目录勾选不变。确认用于立体处理？"))return;
        await window.productionUI.usePair(ids);
        if(!live())return;
        leavePicker();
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
        one.onclick=()=>previewDem([index],false);
        controls.append(one);
      }
      if(data.region||data.source==="local"){
        const add=node("button","加入组合","an-combine");
        add.onclick=()=>togglePair(index);
        controls.append(add);
      }
      const extra=node("details","","an-more");
      extra.append(node("summary","更多"));
      if(online)extra.append(apply);
      else controls.append(apply);
      extra.append(position,view);
      controls.append(extra);
      if(data.source==="local"){
        const network=node("button","构建控制网");
        network.onclick=()=>action(async()=>{
          check();leavePicker();window.controlUI.useInputs(ids);
        });
        extra.append(network);
      }
      const risks=node("td",item.issues.join("、")||"—");
      risks.title="太阳方向差 "+fmt(item.sun_angle,"°");
      const interval=Number.isFinite(item.days)&&item.days<1?
        (item.days<1/1440?fmt(item.days*86400," 秒"):fmt(Math.round(item.days*1440)," 分钟")):fmt(item.days," 天");
      const metrics=node("small",`交会 ${fmt(item.angle,"°")} · 分辨率比 ${fmt(item.ratio)} · 入射差 ${fmt(item.incidence_delta,"°")} · 间隔 ${interval}`,"an-compact");
      if(item.issues.length)metrics.append(node("span"," · "+item.issues.join("、")));
      names.append(metrics);
      const effective=node("td");
      if(online)verifyCell(item,index,effective);
      else effective.textContent=fmt(item.effective?.coverage,"%");
      row.append(node("td",fmt(item.score)),names,coverage,effective,node("td",fmt(item.angle,"°")),node("td",fmt(item.ratio)),
        node("td",fmt(item.incidence_delta,"°")),node("td",interval),risks,controls);
      list.append(row);
    }
    syncCombination();
    markPairs();
    list.closest(".table-wrap").scrollTop=0;
    if(data.items.length)el("limits").open=false;
  }
  async function watch(ticket){
    if(ticket!==generation)return;
    try{
      const info=await api(url()+"pairs");
      if(info.running&&ticket===generation&&sameSearch()){
        el("stop").hidden=false;
        el("stop").disabled=!!info.stopping;
        el("stop").dataset.id=info.id;
        message(info.stopping?"正在停止…":info.stage+(info.completed!=null?
          ` · ${info.completed} / ${info.usable} 景 · 符合 ${info.matched} 对`:info.read?` · ${info.read} 景`:""));
      }
    }catch{}
    if(ticket===generation)setTimeout(()=>watch(ticket),800);
  }
  let screenedIds=null,pendingRestore=null;
  function snapshotPairs(){
    if(!results)return pendingRestore;
    return {keys:[...combination].map(i=>pairIds(results.items[i])),
      visible:displayed.map(i=>pairIds(results.items[i])),wasJoint:joint,search:results.search_id};
  }
  function criteria(){
    const filters={};
    for(const input of el("filter").querySelectorAll("[name]"))if(input.value)filters[input.name]=input.valueAsNumber;
    const kind=el("source").value,online=kind==="online";
    return {source:online?"online":"local",search_id:openedSearch,selected:online?el("selected").checked:kind==="local-selected",filters,
      ...(!online&&fullLocal()?{output_scope:"images"}:{}),
      ...(online&&openedArea?{expected_area_key:openedArea}:{}),
      ...(online&&el("selected").checked&&shownSelection?{selection_key:shownSelection}:{}),
      ...(kind==="local-selected"&&(inputs||localCounts)?.selectedIds?{selected_ids:(inputs||localCounts).selectedIds}:{}),
      ...(fixedIds(kind)?{input_ids:fixedIds(kind)}:{}),
      ...(!online&&el("local-stage").value?{input_stage:el("local-stage").value}:{}),
      order:el("order").value,effective_status:el("effective-status").value};
  }
  async function screen(body,restore=null){
      check();
      scope();
      // 重排或刷新被停止后，再次筛选只恢复仍能按景号准确匹配的组合。
      pendingRestore=restore;
      message("正在整理观测记录…");
      const ticket=++generation;
      setTimeout(()=>watch(ticket),500);
      try{
        const result=await api(url()+"pairs","POST",body);
        if(ticket!==generation)return;
        if(body.source==="online")await readSelection();
        else selected=new Set(result.selected_ids);
        if(ticket!==generation)return;
        check();
        pendingRestore=null;
        screenedIds=body.selected?new Set(selected):null;
        message();renderPairs(result);
        autoControls();
        if(restore&&restore.search===result.search_id){
          const byKey=new Map(result.items.map((p,i)=>[pairIds(p),i]));
          for(const k of restore.keys)if(byKey.has(k))combination.add(byKey.get(k));
          syncCombination();
          const indices=restore.visible.filter(k=>byKey.has(k)).map(k=>byKey.get(k));
          if(indices.length)previewDem(indices,restore.wasJoint);
          if(combination.size<restore.keys.length)message("部分原像对已移出当前筛选列表，请核对组合。");
        }
      }catch(error){
        if(ticket!==generation)return;
        if(error.status===409&&body.selected_ids&&sameSearch()){
          await loadCatalog();
          if(ticket!==generation||!sameSearch())return;
          localCounts=window.productionUI.pairSources();
          if(inputs)inputs={...inputs,selected:localCounts.selected,selectedIds:localCounts.selectedIds,all:localCounts.all};
          scope();
        }
        if(error.status===409&&body.source==="online"&&sameSearch()){
          await loadOnlinePage();
          if(ticket!==generation)return;
          if(!sameSearch())throw Error("研究区或检索已切换，请返回后重新打开立体像对。");
          scope();
          if(body.selected&&body.selection_key!==onlinePage.selection_key)
            throw Error("勾选已变化，已刷新候选范围。请核对后重新筛选。");
        }
        throw error;
      }finally{
        if(ticket===generation){generation++;el("stop").hidden=true;}
      }
  }
  el("filter").onsubmit=event=>{
    event.preventDefault();
    const issue=contextIssue();
    if(issue)return message(issue,true);
    if(tooFew())return;
    action(()=>screen(criteria(),snapshotPairs()));
  };
  function sameScreen(){
    return !!results?.pending_counts&&results.search_id===onlineSession&&(!results.selected||
      (screenedIds?.size===selected.size&&[...selected].every(id=>screenedIds.has(id))));
  }
  function syncPairGoal(){
    const target=window.targetsUI?.saved(),goal=target?.settings;
    if(goal)el("goal").value=goal.coverage;
    el("goal").readOnly=!!goal;
    el("goal").title=goal?"生产与验收指标 v"+target.version+" 已锁定覆盖率，请在「生产与验收指标」中修改。":"推荐组合应达到的研究区覆盖率";
  }
  function autoControls(){
    const online=el("source").value==="online";
    el("auto").hidden=(!results&&tooFew())||(online?!(onlinePage?.region_snapshot||current?.region):!current?.region&&!results?.items?.length);
    el("goal-label").hidden=!online;
    syncPairGoal();
    const n=sameScreen()?results?.pending_counts?.[el("quality").value]:null;
    el("verify").hidden=!online||!n;
    el("plan").hidden=!online||!n||onlinePage?.effective_current===false;
    el("verify").textContent=n==null?"筛选并核验":n?(onlinePage?.effective_current===false?"核验旧区缺项 ":"核验全部缺项 ")+n+" 景":
      results.verification_count?"已核验":"无待核验影像";
    el("verify").disabled=busy||!onlineSession||n===0;
    el("plan").disabled=busy||!onlineSession;
    el("plan").textContent="按目标核验并组片";
    el("plan").title="先用目录和已有结果选片。需要时分批读取预览，达到预计目标即暂停。";
    if(!busy){
      el("auto-note").textContent=!online?"":onlinePage?.effective_current===false?
        "本次检索范围与已保存研究区不同。先核对研究区，避免在旧范围重复核验。":
        n==null?"":
        !results.verification_count?"":
        n?"还缺 "+n+" 景"+layerName()+"依据。核验可能读取官方预览，含未展示的候选。":
        "已取得 "+results.verification_count+" 景"+layerName()+"依据。可逐对预览，或加入组合查看联合覆盖。";
    }
  }
  function automatic(plan,index=null,subset=null){
    if(!el("filter").reportValidity()||plan&&!el("goal").reportValidity())return;
    const body=criteria(),mask=el("quality").value,target=el("goal").valueAsNumber;
    action(async live=>{
      check();
      if(plan){returnToSmart();window.selectionUI.fromPairs(body,mask,target,{start:true});return;}
      if(!sameScreen()){
        if(index!==null||subset)throw Error("已勾选的范围发生变化，请重新筛选像对。");
        await screen(body,snapshotPairs());
        if(!live())return;
      }
      if(!results.verification_count)throw Error("没有通过几何筛选的像对，请检查足迹或放宽几何条件。");
      const one=index===null?null:results.items[index];
      const only=one?new Set([one.left.id,one.right.id]):subset?new Set(subset):null;
      const count=only?.size??results.pending_counts[mask];
      const historical=onlinePage?.effective_current===false;
      if(count&&(historical||count>50)&&!confirm((historical?"将按历史检索的旧研究区核验。":"")+
         "本次涉及 "+count+" 景。优先复用本地数据，必要时分批读取官方预览，每景最多 8 MiB。可以随时停止，保留已完成的结果。继续吗？"))return;
      if(count){
        const restore=snapshotPairs();
        el("auto-note").textContent="正在准备核验…";
        let job;
        try{
          const payload={scope:"pairs",token:results.selection_token,mask};
          if(one)payload.index=index;
          if(subset)payload.ids=subset;
          job=await window.effectiveUI.verify(payload,info=>{
            if(!live())return;
            el("pause").hidden=!info.running;
            el("progress").hidden=!info.running;
            el("progress").max=info.total||1;el("progress").value=info.completed;
            el("auto-note").textContent=(one?"核验此对":"批量核验")+" · 已处理 "+info.completed+" / "+(info.total||"…")+" 景 · "+
              (info.running?(info.product||info.stage):"正在更新像对列表")+" · 复用 "+info.cached+" 景 · 缺少依据 "+info.unknown+" 景 · 失败 "+info.failed+" 景";
            updateVerification(info,only);
          });
        }finally{if(live()){el("pause").hidden=el("progress").hidden=true;updateVerification();}}
        if(!live()||onlineSession!==body.search_id)return;
        await screen(body,restore);
        if(!live())return;
        if(job.error||job.stopped){
          message(job.error||"已停止核验，已处理 "+job.completed+" 景。已更新列表，可继续核验缺项。",!!job.error);
          return;
        }
        message("已处理 "+job.completed+" 景，复用 "+job.cached+" 景。全部候选仍缺"+layerName()+" "+results.pending_counts[mask]+" 景。"+
          (job.last_failure?"最近一项 · "+job.last_failure+"。点表中状态查看原因。":""));
      }
    });
  }
  el("pause").onclick=()=>$("ef-stop").click();
  el("verify").onclick=()=>automatic(false);
  el("plan").onclick=()=>automatic(true);
  // 从智能结果打开手动比较时保持原图和草稿，返回不丢失方案。
  $("sm-manual").onclick=()=>{
    if($("smart-saved").disabled)return;
    if(dialog.open){$("smart-close").click();return;}
    if(!$("sm-target").reportValidity())return;
    if($("sm-mode").value!=="single"){
      for(const field of $("sm-pair-fields").querySelectorAll("input"))if(!field.reportValidity())return;
    }
    open("online",false,true);
  };
  $("sm-tab").onclick=()=>$("sm-mode").focus();
  el("smart").onclick=()=>{
    if(fromSmart){dialog.close();return;}
    const issue=contextIssue();
    if(issue)return message(issue,true);
    if(el("filter").reportValidity()&&el("goal").reportValidity())
      window.selectionUI.fromPairs(criteria(),el("quality").value,el("goal").valueAsNumber);
  };
  el("effective-sort").onclick=()=>{
    if(busy)return;
    const desc=el("order").value!=="effective_desc";
    el("order").value=desc?"effective_desc":"effective_asc";
    el("filter").requestSubmit();
  };
  el("order").onchange=el("effective-status").onchange=event=>{
    if(event.target===el("effective-status")){
      const bad=limits.refresh();
      if(bad){
        if(results)scope();
        limits.focus(bad);
        return;
      }
      if(unsavedLimits)rememberLimits();
    }
    if(results&&!busy)el("filter").requestSubmit();
  };
  // 智能选片分批更新时，等回到像对表再刷新一次，避免每批后台重筛整张表。
  let pendingScreen=null;
  $("smart-dialog").addEventListener("close",()=>{
    if(!$("smart-dialog").open)handoff=null;
    const previous=pendingScreen;
    pendingScreen=null;
    if(dialog.open)syncPairGoal();
    if(previous&&previous===results&&dialog.open&&!busy&&el("source").value==="online"&&
        previous.search_id===onlineSession)action(()=>screen(criteria(),snapshotPairs()));
  });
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
    if(!fromSmart&&results&&$("smart-dialog").open){pendingScreen=results;return;}
    if(results)action(()=>screen(criteria(),snapshotPairs()));
  });
  el("stop").onclick=async()=>{
    const ticket=generation,button=el("stop"),id=button.dataset.id;
    button.disabled=true;
    try{
      await api(url()+"pairs/stop","POST",{id});
      if(ticket===generation)message("正在停止…");
    }catch(error){
      if(ticket===generation){button.disabled=false;message(error.message,true);}
    }
  };
  el("save").onclick=()=>{
    if(!results||!sameSearch())return message("任务版本或检索已切换，请重新筛选后导出。",true);
    download(new Blob([JSON.stringify(results,null,2)],{type:"application/json"}),"stereo-pairs.json");
  };
  async function file(report,name){
    if(!report||report.task_id!==task||task!==current?.id)throw Error("任务或分析记录已切换，请重新打开地形分析。");
    const res=await fetch("/api/"+url()+"terrain/"+report.id+"/"+name,{headers:{Authorization:"Bearer "+sessionStorage.getItem("workbench-token")}});
    if(!res.ok)throw new Error((await res.json()).error||"分析成果不可用");
    return res.blob();
  }
  const title=r=>r.views.map(v=>v.product||`方位 ${v.azimuth}° · 仰角 ${v.elevation}°`).join(" ＋ ");
  async function showReport(report){
    resetPreview();
    const ticket=request;
    const blob=await file(report,"preview.png");
    if(ticket!==request||!dialog.open||!sameSearch())return;
    preview=URL.createObjectURL(blob);
    el("preview").src=preview;
    el("map").hidden=false;
    el("caption").textContent="已保存结果 · "+title(report);
    el("history").title=el("history").selectedOptions[0]?.textContent||"";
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
  function clearReports(){
    reports=[];
    el("history").replaceChildren();
    el("archive").hidden=true;
    resetPreview();
  }
  async function historyList(items){
    const seen=new Set();
    reports=items.filter(r=>r.task_id===task&&!seen.has(r.id)&&seen.add(r.id)).slice(0,50);
    const list=el("history");
    list.replaceChildren();
    el("archive-label").textContent="历史结果";
    el("archive").hidden=!reports.length;
    for(const r of reports)list.add(new Option(new Date(r.created_at).toLocaleString("zh-CN")+" · "+title(r)+
      " · 间距 "+r.grid.resolution_m+" m · 距离 "+r.distance_m/1000+" km",r.id));
    if(reports.length)await showReport(reports[0]);
    else resetPreview();
  }
  el("trace").onsubmit=event=>{
    event.preventDefault();
    action(async live=>{
      check(true);
      const view=el("view").value;
      const body={revision:current.revision,distance_m:el("range").valueAsNumber*1000,
        resolution_m:el("step").value?el("step").valueAsNumber:null,source:view};
      if(view==="manual")Object.assign(body,{azimuth:el("az").valueAsNumber,elevation:el("el").valueAsNumber});
      else if(view==="pair"){
        if(!pair)throw Error("请从像对列表重新选择要分析的两景。");
        Object.assign(body,{ids:pair.ids,source:pair.source,search_id:pair.search_id});
      }else{
        if(view==="online"&&!openedSearch)throw Error("请先打开一次检索并勾选一至两景。");
        Object.assign(body,{search_id:openedSearch},traceSelection);
      }
      message("正在沿观测方向检查地形…");
      let report;
      try{report=await api(url()+"terrain","POST",body);}
      catch(error){
        if(error.status===409&&live()&&(view==="online"||view==="local")){
          if(view==="online")await loadOnlinePage();else await loadCatalog();
          if(live())direction();
        }
        throw error;
      }
      if(!live())return;
      if(report.task_id!==task||report.revision!==openedRevision)throw Error("分析结果不属于当前任务版本，请重新打开地形分析。");
      message("分析完成，分类栅格已保存。");
      await historyList([report,...reports]);
    });
  };
  el("history").onchange=()=>action(()=>showReport(reports[el("history").selectedIndex]));
  el("download").onclick=()=>action(async live=>{
    const report=reports[el("history").selectedIndex];
    const blob=await file(report,"visibility.tif");
    if(live()&&report===reports[el("history").selectedIndex])download(blob,"terrain-visibility.tif");
  });
  el("trace").oninput=()=>{
    if(busy||!dialog.open||!sameSearch())return;
    message();
    if(reports.length)el("archive-label").textContent="历史结果（未重算）";
  };
  el("view").onchange=direction;
  el("filter").oninput=event=>{
    if(event.target===el("source")){el("local-stage").value="";restoreSource();}
    else if(numeric.includes(event.target))rememberLimits();
    else if(event.target===el("selected")){
      remember("only",el("selected").checked);
      if(!fromSmart&&!presets.get(prefKey())?.limits)limits.write(defaultLimits());
    }
    else if(event.target===el("order"))remember("order",el("order").value);
    else if(event.target===el("effective-status"))remember("status",el("effective-status").value);
    if(event.target!==el("order")&&event.target!==el("effective-status"))scope();
    if(event.target===el("source"))showDefaultNotice();
  };
  el("bulk").addEventListener("click",e=>{if(e.target.closest("button"))el("bulk").open=false;});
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
    session++;generation++;
    if(fromSmart)window.selectionUI.selectionChanged(onlinePage);
    closeFootprints();clearReports();
    results=null;selectionPage=null;selected.clear();
    if(busy)lock(false);
    el("list").replaceChildren();el("selection-list").replaceChildren();
  });
  $("prod-terrain").onclick=()=>open("production",true);
  $("online-pairs").onclick=()=>afterOnlineFilter(()=>open("online",false));
  // A one-off check from the selected coverage summary must not rewrite the saved candidate scope.
  $("sq-overview").addEventListener("click",event=>{
    if(!event.target.closest("#sq-check-pair")||busy||onlineBusy||onlinePage?.selected_count!==2)return;
    open("online",false,false,true);
    if(!dialog.open)return;
    if(dirty||saving)message("请先保存当前任务，再检查这两景。");
    else if(selectionPending)message("正在更新勾选，请稍后点「筛选像对」。");
    else el("filter").requestSubmit();
  });
  $("prod-pairs").onclick=()=>open("production",false);
  window.analysisUI={openLocalBatch(ids){
    if(selectionPending){status("正在保存本地勾选，请稍后再打开立体像对。");return;}
    if(ids!==undefined&&(!Array.isArray(ids)||ids.some(id=>typeof id!=="string"||!id))){
      status("处理页匹配的文件记录不完整，请重新筛选。",true);return;
    }
    open("production",false,false,false,true,ids===undefined?null:[...new Set(ids)]);
  }};
  $("local-pairs").onclick=()=>{
    if(selectionPending){status("正在保存本地勾选，请稍后再打开立体像对。");return;}
    open("local",false);
  };
})();
