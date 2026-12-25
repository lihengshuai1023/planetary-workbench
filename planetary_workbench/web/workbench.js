"use strict";
// Layout state belongs to this window. Switching views never submits forms or reloads a task.
(() => {
  const icons={
    compute:"M9 5h12M9 12h12M9 19h12M3 4h2v2H3zM3 11h2v2H3zM3 18h2v2H3z",
    health:"M2 12h5l3-8 4 16 3-8h5",
    switch:"M6 9l6-6 6 6M6 15l6 6 6-6",
    keyboard:"M4 5h16q2 0 2 2v10q0 2-2 2H4q-2 0-2-2V7q0-2 2-2M6 9h.2M10 9h.2M14 9h.2M18 9h.2M6 12h.2M10 12h.2M14 12h.2M18 12h.2M8 15h8",
    expand:"M4 10V4h6m4 0h6v6m0 4v6h-6m-4 0H4v-6",
    shrink:"M10 4v6H4m16 0h-6V4m0 16v-6h6M4 14h6v6",
    close:"M6 6l12 12M6 18 18 6",
    drive:"M3 14l2-9h14l2 9M4 13h16q1 0 1 1v4q0 1-1 1H4q-1 0-1-1v-4q0-1 1-1M16 16h1",
    mountains:"M2 19 10 4l5 9 3-5 5 11zM7 10l3 2 3-2",
    globe:"M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20M2 12h20M12 2q-9 10 0 20 9-10 0-20",
    control:"M10 5a2 2 0 1 0 4 0 2 2 0 1 0-4 0M2 18a2 2 0 1 0 4 0 2 2 0 1 0-4 0M18 18a2 2 0 1 0 4 0 2 2 0 1 0-4 0M10.8 6.7l-5.7 9.5m8.1-9.5 5.7 9.5M6 18h12M12 9v5m-2.5-2.5h5",
    terminal:"M3 4h18v16H3zM7 9l3 3-3 3m6 0h4",
    database:"M3 6a9 3 0 1 0 18 0 9 3 0 1 0-18 0M3 6v12c0 4 18 4 18 0V6M3 12c0 4 18 4 18 0",
    sidebar:"M3 4h18v16H3zM9 4v16", plus:"M5 12h14M12 5v14",
    search:"M17 17l5 5M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0",
    region:"M5 6l11-2m3 3 1 9m-3 3L6 17m-2-2V8M2 4h4v4H2zM16 2h4v4h-4zM18 16h4v4h-4zM2 15h4v4H2z",
    list:"M4 3h16v18H4zM8 8h8m-8 4h8m-8 4h5",
    folder:"M2 6V4h8l2 3h10v13H2zM2 10h20",
    process:"M3 6h4m4 0h10M3 12h11m4 0h3M3 18h5m4 0h9M7 4h4v4H7zM14 10h4v4h-4zM8 16h4v4H8z",
    results:"M3 20V4m0 16h18M8 15V9m5 6V4m5 11v-4",
    flow:"M9 3h6v5H9zM3 16h6v5H3zM15 16h6v5h-6zM12 8v4m-6 4v-4h12v4",
    history:"M3 11a9 9 0 1 1 2 7m-2-7V5m0 6h5m4-4v5l4 2",
    download:"M12 3v12m-5-5 5 5 5-5M3 15v5h18v-5",
    import:"M3 12h12m-5-5 5 5-5 5M14 3h7v18h-7",
    pan:"M3 12h18M12 3v18M9 6l3-3 3 3M9 18l3 3 3-3M6 9l-3 3 3 3m12-6 3 3-3 3",
    rectangle:"M3 5h18v14H3z",edit:"M4 15l12-12 5 5L9 20l-6 1zM14 5l5 5",
    layers:"M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",
    locate:"M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0M12 1v6m0 10v6M1 12h6m10 0h6",
    undo:"M9 5l-6 6 6 6M3 11h11q7 0 7 8",redo:"M15 5l6 6-6 6m6-6H10q-7 0-7 8",
    prev:"M15 5l-7 7 7 7",next:"M9 5l7 7-7 7"
  };
  function icon(name){
    const ns="http://www.w3.org/2000/svg",svg=document.createElementNS(ns,"svg"),path=document.createElementNS(ns,"path");
    path.setAttribute("d",icons[name]);
    svg.setAttribute("viewBox","0 0 24 24");svg.setAttribute("aria-hidden","true");
    svg.append(path);return svg;
  }
  for(const element of document.querySelectorAll("[data-icon]"))element.prepend(icon(element.dataset.icon));
  for(const dialog of document.querySelectorAll("dialog:not([aria-labelledby]):not([aria-label])")){
    const title=dialog.querySelector("h2");
    if(!title)continue;
    if(!title.id)title.id=dialog.id+"-title";
    dialog.setAttribute("aria-labelledby",title.id);
  }
  const workspace=$("workspace"),deck=$("deck"),nav=[...document.querySelectorAll("[data-section]")];
  const moduleNames=new Map(nav.map(b=>[b.dataset.section,b.textContent.trim()]));
  // Keep a short, window-only record so transient feedback can be read again.
  const messages=[];
  function rememberStatus(text,error){
    if(!text)return;
    const section=current?moduleNames.get(workspace.dataset.view):"任务列表";
    const last=messages[0];
    if(last?.text===text&&last.error===error&&last.section===section)messages.shift();
    messages.unshift({text,error,section:current?section+" · "+current.name+" · "+current.id.slice(0,8):section,time:new Date().toLocaleTimeString("zh-CN",{hour12:false})});
    if(messages.length>30)messages.pop();
    $("status-recent").disabled=false;
  }
  $("status-recent").onclick=()=>{
    $("status-items").replaceChildren(...messages.map(({time,section,text,error})=>{
      const row=node("li");
      row.append(node("small",[time,section,error?"错误":""].filter(Boolean).join(" · "),error?"error":"muted"),
        node("div",text));
      return row;
    }));
    $("status-history").showModal();
    $("status-items").scrollTop=0;
  };
  const compact=matchMedia("(max-width: 1120px)");
  const states={queued:"等待处理",running:"处理中",paused:"已暂停",interrupted:"已中断",
    failed:"处理失败",cancelled:"已取消",succeeded:"处理完成"};
  let pinned=true;
  function sidebar(open,focus=false){
    open=!!current&&open;
    $("sidebar").hidden=!open;
    $("toggle-tasks").setAttribute("aria-expanded",String(open));
    if(focus)(open?nav.find(b=>b.hasAttribute("aria-current")):$("toggle-tasks"))?.focus();
  }
  compact.addEventListener("change",()=>sidebar(!compact.matches&&pinned));
  $("toggle-tasks").onclick=()=>{
    if(!compact.matches)pinned=$("sidebar").hidden;
    sidebar($("sidebar").hidden,true);
  };
  $("shortcut-help").onclick=()=>$("shortcuts").showModal();
  const picker=$("task-picker"),filter=$("task-filter");
  function findTask(){
    if(current&&!picker.open){
      if(compact.matches)sidebar(false);
      filter.value="";filterTasks();
      picker.showModal();
      $("tasks").querySelector(".selected")?.scrollIntoView({block:"nearest"});
    }
    filter.focus();filter.select();
  }
  $("switch-task").onclick=findTask;
  $("usage-help").onclick=()=>$("usage-guide").showModal();
  $("task-home").onclick=()=>{
    if(!canLeave())return;
    window.removeEventListener("beforeunload",protectDraft);
    location.reload();
  };
  function select(id){
    if(id!==current?.id&&!canLeave())return;
    if(picker.open)picker.close();
    if(id!==current?.id)openTask(id).catch(fail);
  }
  const filterTasks=()=>{
    const term=filter.value.trim().toLowerCase();
    let count=0;
    for(const row of $("tasks").children){
      const button=row.querySelector(".task-open");
      row.hidden=button.hidden=!button.dataset.search.includes(term);
      if(!row.hidden)count++;
    }
    $("task-count").textContent=count+" 个任务";
    $("tasks-empty").hidden=count!==0||!term;
  };
  filter.oninput=filterTasks;
  function moveFocus(event,items){
    if(event.isComposing||event.altKey||event.metaKey||event.ctrlKey||!items.length)return;
    const index=items.indexOf(event.target);
    const positions={ArrowDown:index+1,ArrowUp:index<0?items.length-1:index-1,Home:0,End:items.length-1};
    if(!Object.hasOwn(positions,event.key)||index<0&&!event.key.startsWith("Arrow"))return;
    event.preventDefault();
    items[(positions[event.key]+items.length)%items.length].focus();
  }
  $("task-browser").onkeydown=event=>{
    const rows=[...$("tasks").querySelectorAll(".task-open:not([hidden])")];
    if(event.target===filter&&!event.isComposing&&event.key==="Enter"){
      event.preventDefault();rows[0]?.click();
    }else moveFocus(event,rows);
  };
  document.querySelector(".task-nav").onkeydown=e=>moveFocus(e,nav);
  let runStatus="";
  function updateRun(){
    const label=document.querySelector("#tasks .selected .task-state");
    if(!label)return;
    label.textContent=states[runStatus]||"";
    label.dataset.state=runStatus||"";
  }
  document.addEventListener("workbench-run",({detail})=>{
    if(detail.taskId===current?.id){runStatus=detail.status;updateRun();}
  });
  function list(tasks){
    const root=$("tasks");
    root.replaceChildren();
    $("filter-line").hidden=$("task-count").hidden=!tasks.length;
    $("welcome-tips").hidden=!!tasks.length;
    $("continue-task").hidden=!tasks.length;
    $("welcome-title").textContent=current?"切换任务":tasks.length?"我的任务":"开始使用";
    if(tasks.length){
      $("continue-task").onclick=()=>select(tasks[0].id);
      $("continue-task").title=tasks[0].name;
    }
    const symbols={stereo_dem:"mountains",reference_ortho:"layers",dom:"globe",catalog:"list"};
    for(const task of tasks){
      const button=node("button"),label=node("span",undefined,"task-label"),badge=node("span",undefined,"goal-symbol");
      const date=new Date(task.updated_at),selected=task.id===current?.id;
      button.title=task.name;button.classList.toggle("selected",selected);
      button.dataset.search=(task.name+" "+goals[task.goal]+" "+task.id).toLowerCase();
      button.dataset.goal=task.goal;
      badge.dataset.icon=symbols[task.goal]||"folder";badge.append(icon(badge.dataset.icon));
      label.append(node("strong",task.name),node("small",goals[task.goal]+" · "+task.id.slice(0,8)));
      const time=node("time",selected?"当前任务":date.toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}));
      time.title="更新于 "+date.toLocaleString("zh-CN");
      if(selected){
        button.setAttribute("aria-current","true");
        label.append(node("span","","task-state"),node("small","返回「任务库」后可删除"));
      }
      const arrow=node("span");arrow.dataset.icon="next";arrow.append(icon("next"));
      button.append(badge,label,time,arrow);
      button.classList.add("task-open");
      button.onclick=()=>select(task.id);
      root.append(window.taskDeletion.row(button,task,selected));
    }
    updateRun();filterTasks();
    if(picker.open)root.querySelector(".selected")?.scrollIntoView({block:"nearest"});
  }

  const hints={pan:"拖动平移 · 滚轮缩放",rectangle:"点击两个对角点绘制矩形",
    polygon:"逐点绘制 · 双击完成",edit:"拖动或插入顶点 · Alt + 点击删除"};
  function setMode(mode){
    if(mode==="edit"&&MoonMap.wideCap(regionDraft)){
      setMode("pan");
      $("west").focus();
      status("请在研究区的经纬度栏调整高纬宽扇区，保留跨经线的完整范围。");
      return;
    }
    if(mode==="edit"&&editor.viewKey!==editor.editView())editor.fit();
    if(editor.mode!==mode)editor.setMode(mode);
    for(const b of document.querySelectorAll("[data-mode]"))b.setAttribute("aria-pressed",String(b.dataset.mode===mode));
    if(mode!=="pan"){
      editor.layer.setVisible(true);
      document.querySelector('[data-layer="layer"]').checked=true;
    }
    $("mode-hint").textContent=mode==="edit"&&regionDraft?.kind==="polar_rectangle"?"拖动角点调整矩形 · 对角保持固定":hints[mode];
  }
  for(const button of document.querySelectorAll("[data-mode]"))button.onclick=()=>setMode(button.dataset.mode);
  // 复用同一张底图。开关只记录用户的选择，实际可见性还要受所在页面约束。
  const layerSwitches=document.querySelectorAll("[data-layer]");
  function syncLayers(){
    const local=workspace.dataset.view==="input-panel",online=workspace.dataset.view==="online-search-panel";
    for(const box of layerSwitches){
      const key=box.dataset.layer,allowed=key==="layer"||(key==="searchLayer"?online:local);
      box.closest("label").hidden=!allowed;
      editor[key].setVisible(allowed&&box.checked);
    }
    editor.previewLayer.setVisible(online);
    window.searchWorkspace?.legend();
    $("fit-selected").hidden=online ? !editor.searchLayer.getVisible()||!(editor.searchProducts?.length||editor.searchCenters?.length) :
      !local||!editor.catalogLayer.getVisible()||!editor.products?.length;
  }
  for(const box of layerSwitches){
    box.onchange=()=>{
      syncLayers();
      if(!box.checked&&box.dataset.layer==="layer")setMode("pan");
    };
  }
  function fold(buttonId,open){
    const button=$(buttonId);
    $(button.getAttribute("aria-controls")).hidden=!open;
    button.setAttribute("aria-expanded",String(open));
  }
  for(const id of ["basemap-button","query-history"]){
    $(id).onclick=()=>fold(id,$(id).getAttribute("aria-expanded")!=="true");
  }
  // A larger map or table is a view of the same deck. The split sizes and selections are retained.
  let preferLocalList=false;
  const expansion=[[$("map-focus"),"map","地图"],[$("online-focus"),"list","列表"],[$("catalog-focus"),"list","列表"]];
  function expand(view=""){
    deck.dataset.focus=view;
    if(workspace.dataset.view==="input-panel")preferLocalList=view==="list";
    for(const [button,target,label] of expansion){
      const on=target===view;
      const title=on?"还原分栏":"展开"+label;
      button.setAttribute("aria-label",title);
      button.setAttribute("aria-pressed",String(on));
      button.title=title+(target==="map"?" (F)":"");
      button.querySelector("path").setAttribute("d",icons[on?"shrink":"expand"]);
    }
    if($("catalog-no-map"))$("catalog-no-map").textContent=$("catalog-focus").title;
    fold("basemap-button",false);
    layout();
  }
  for(const [button,target] of expansion)button.onclick=()=>expand(deck.dataset.focus===target?"":target);
  document.addEventListener("pointerdown",event=>{
    if(!event.target.closest("#basemap-controls,#basemap-button"))fold("basemap-button",false);
    if(compact.matches&&!event.target.closest("#sidebar,#toggle-tasks"))sidebar(false);
  });
  document.addEventListener("keydown",event=>{
    if(event.defaultPrevented||event.isComposing||document.querySelector("dialog[open]"))return;
    const key=event.key.toLowerCase(),ctrl=(event.ctrlKey||event.metaKey)&&!event.altKey;
    const typing=event.target.closest?.("input,textarea,select,[contenteditable=true]");
    if(event.key==="Escape"){
      if(!$("basemap-controls").hidden){
        fold("basemap-button",false);$("basemap-button").focus();
      }else if(compact.matches&&!$("sidebar").hidden)sidebar(false,true);
      else if(current&&editor.mode!=="pan")setMode("pan");
      else if(deck.dataset.focus)expand();
      else if(!$("preview-close").hidden)closePreview();
      return;
    }
    if(ctrl&&!event.shiftKey&&key==="k"){
      event.preventDefault();
      if(current||!filter.closest("[hidden]"))findTask();
    }else if(ctrl&&!event.shiftKey&&key==="n"){
      event.preventDefault();
      if(!event.repeat)$("new-task").click();
    }else if(ctrl&&!event.shiftKey&&key==="\\"&&current){
      event.preventDefault();$("toggle-tasks").click();
    }else if(ctrl&&!event.shiftKey&&key==="f"){
      const search={"online-search-panel":"online-filter","input-panel":"catalog-search","commands-panel":$("pipeline-editor").hidden?"cmd-search":"pipeline-search",
                    "production-panel":"prod-filter","data-center":"dc-q","control-panel":"cn-id"};
      if(deck.dataset.focus==="map"&&search[workspace.dataset.view])expand();
      const field=current?$(search[workspace.dataset.view]):filter;
      if(field?.getClientRects().length&&!field.disabled){
        event.preventDefault();field.focus();field.select();
      }
    }else if(!typing&&current&&ctrl&&workspace.dataset.view==="study-panel"&&(key==="z"||key==="y")){
      event.preventDefault();$(key==="y"||event.shiftKey?"redo":"undo").click();
    }else if(!typing&&!ctrl&&!event.altKey&&!event.repeat&&key==="f"&&current&&!deck.hidden){
      event.preventDefault();$("map-focus").click();$("map-focus").focus();
    }else if(ctrl&&!event.shiftKey&&key==="s"){
      event.preventDefault();
      // Coordinate edits commit on change, including the currently focused vertex.
      if(document.activeElement?.closest("#vertices,#bounds,#polar-bounds"))document.activeElement.blur();
      if($("pipeline-editor").getClientRects().length)$("pipeline-save").click();
      else if(current)saveTask();
    }
  });
  function previewFootprint(item){
    const bounds=item&&footprintBounds(item);
    editor.setPreview(bounds?null:item?.footprint);
    $("preview-close").hidden=!item;
    if(!item)window.searchWorkspace?.dismiss();
    const label=bounds?"仅定位范围":item?.footprint_audit?.status==="estimated"?"估算足迹":"预览";
    $("preview-title").textContent=item?label+"  "+(item.scene_id||item.product_id):"";
    $("pole-detail").hidden=["global","seam"].includes(editor.viewKey);
  }
  function closePreview(){
    previewId=null;
    previewFootprint(null);
    document.querySelector("#online-results tr.is-preview")?.classList.remove("is-preview");
  }
  $("preview-close").onclick=closePreview;
  $("map-view").addEventListener("change",()=>{
    if(editor.mode==="edit")setMode("pan");
    closePreview();
  });
  $("fit-region").addEventListener("click",closePreview);
  $("fit-selected").onclick=()=>{
    try{
      if(workspace.dataset.view==="online-search-panel"){
        editor.fitChecked();
        window.searchWorkspace?.legend();
        const n=editor.searchProducts.length,missing=onlinePage.selected_count-n;
        const centers=editor.searchCenters?.length||0;
        status([n?n+" 景勾选足迹":"",centers?centers+" 景仅显示目录中心，足迹待核验":"",
          missing>centers?(missing-centers)+" 景无法定位":""].filter(Boolean).join(" · ")+
          (editor.estimatedCount?" · 含 "+editor.estimatedCount+" 景估算足迹":"")+
          (editor.searchDistribution?" · 颜色表示足迹叠加次数，放大查看轮廓":""));
      }else editor.fitCatalog();
      $("pole-detail").hidden=["global","seam"].includes(editor.viewKey);
    }catch(error){fail(error);}
  };
  $("audit-open").onclick=()=>{
    $("audit-dialog").showModal();
    loadRuns().catch(fail);
  };
  function cartChanged(count){
    $("cart-count").hidden=$("cart-shortcut").hidden=!count;
    $("cart-count").textContent=count;
    window.searchWorkspace?.cart(count);
  }

  // 窄窗口折叠低频操作，保留跨页选择、筛选和清单入口。
  for(const toggle of document.querySelectorAll(".list-more")){
    const panel=$(toggle.getAttribute("aria-controls"));
    const close=()=>toggle.setAttribute("aria-expanded","false");
    toggle.onclick=()=>toggle.setAttribute("aria-expanded",String(toggle.getAttribute("aria-expanded")!=="true"));
    document.addEventListener("click",event=>{if(!toggle.contains(event.target))close();});
    document.addEventListener("focusin",event=>{if(!panel.contains(event.target)&&event.target!==toggle)close();});
    toggle.parentElement.addEventListener("keydown",event=>{
      if(event.key==="Escape"&&toggle.getAttribute("aria-expanded")==="true"){
        event.stopPropagation();close();toggle.focus();
      }
    });
  }
  // Keep the minimum map and table heights independent of the user's custom split.
  function splitter(id,vertical,measure){
    const bar=$(id);
    let start=null,requested=null;
    const value=()=>vertical?deck.clientWidth-bar.offsetLeft-bar.offsetWidth:deck.clientHeight-bar.offsetTop-bar.offsetHeight;
    const coord=e=>vertical?e.clientX:e.clientY;
    function resize(size){
      const {min,max,initial}=measure();
      const clamped=Math.max(min,Math.min(max,size??initial));
      if(vertical)deck.toggleAttribute("data-wide",deck.clientWidth-clamped>=1010);
      deck.style.setProperty(vertical?"--inspector":"--results",clamped+"px");
      bar.setAttribute("aria-valuenow",String(Math.round(clamped)));
      bar.setAttribute("aria-valuemin",String(min));bar.setAttribute("aria-valuemax",String(max));
    }
    bar.onpointerdown=e=>{
      if(e.button!==0)return;
      start=coord(e)+value();
      bar.setPointerCapture(e.pointerId);
    };
    bar.onpointermove=e=>{
      if(start!==null)resize(requested=start-coord(e));
    };
    bar.onlostpointercapture=()=>{start=null;};
    bar.ondblclick=()=>resize(requested=null);
    bar.onkeydown=e=>{
      const keys=vertical?["ArrowLeft","ArrowRight"]:["ArrowUp","ArrowDown"];
      if(!keys.includes(e.key))return;
      e.preventDefault();
      const n=Number(bar.getAttribute("aria-valuenow"))+(e.key===keys[0]?20:-20);
      resize(requested=Math.max(+bar.getAttribute("aria-valuemin"),Math.min(+bar.getAttribute("aria-valuemax"),n)));
    };
    return ()=>resize(requested);
  }
  const side=splitter("side-splitter",true,()=>({min:292,max:Math.max(292,deck.clientWidth-440),
    initial:Math.min(378,Math.max(310,deck.clientWidth*0.31))}));
  const lower=splitter("table-splitter",false,()=>({min:195,max:Math.max(195,deck.clientHeight-235),
    initial:deck.clientHeight*0.4}));
  function layout(){
    if(deck.hidden||!deck.clientWidth)return;
    side();lower();
    if(deck.dataset.focus!=="list")editor.map.updateSize();
  }
  new ResizeObserver(layout).observe(deck);
  function show(id){
    if(!current||!nav.some(b=>b.dataset.section===id))return;
    const study=id==="study-panel",query=id==="online-search-panel",local=id==="input-panel";
    const previous=workspace.dataset.view;
    if(previous==="control-panel"&&!window.controlUI.canLeave())return;
    if(previous!==id&&$("status").classList.contains("error")){
      $("status").classList.remove("error");$("status").textContent="";
    }
    workspace.dataset.view=id;
    if(id==="workflow-panel")window.workflowUI?.open();
    else if(previous==="workflow-panel")window.workflowUI?.close();
    if(id==="compute-panel")window.computeUI?.open();
    else if(previous==="compute-panel")window.computeUI?.close();
    if(id==="data-center")window.dataCenter?.open();
    if(id==="commands-panel")window.commandsUI?.open();
    else if(previous==="commands-panel")window.commandsUI?.close();
    if(id==="control-panel")window.controlUI?.open();
    else if(previous==="control-panel")window.controlUI?.close();
    for(const b of nav){
      const selected=b.dataset.section===id;
      $(b.dataset.section).hidden=!selected;
      if(selected){
        b.setAttribute("aria-current","page");
        $("current-module").textContent=moduleNames.get(id);
        $("toggle-tasks").setAttribute("aria-label","显示或隐藏导航栏，当前模块为"+$("current-module").textContent);
      }
      else b.removeAttribute("aria-current");
    }
    deck.hidden=$("layer-switches").hidden=!(study||query||local);
    $("query-panel").hidden=!query;
    $("side-splitter").hidden=local;
    $("table-splitter").hidden=study;
    $("edit-tools").hidden=!study;$("edit-region").hidden=study;
    fold("basemap-button",false);
    if(!study&&editor.mode!=="pan")setMode("pan");
    window.searchWorkspace?.view(query);
    if(!query)closePreview();
    syncLayers();
    if(local)searchLoaded();
    if(compact.matches&&!$("sidebar").hidden)sidebar(false,$("sidebar").contains(document.activeElement));
    if(local&&preferLocalList)expand("list");
    else if(deck.dataset.focus)expand();
    else layout();
    // 检索列表会压缩地图高度，避免原来完整可见的框被表格截掉。
    if(query&&previous==="study-panel"&&regionDraft&&(editor.viewKey===regionDraft.pole||editor.viewKey==="seam")){
      const visible=editor.map.getView().calculateExtent(editor.map.getSize());
      if(!ol.extent.containsExtent(visible,editor.source.getExtent()))editor.fit();
    }
  }
  for(const button of document.querySelectorAll("[data-section],[data-go]")){
    button.onclick=()=>{
      if(button.dataset.section===workspace.dataset.view){
        if(compact.matches)sidebar(false,true);
        if(deck.dataset.focus)expand();
      }else show(button.dataset.section||button.dataset.go);
    };
  }
  let activeTask=null;
  function open(task){
    $("task-heading").hidden=$("task-actions").hidden=false;
    $("toggle-tasks").hidden=$("new-task").hidden=false;
    if(!picker.contains($("task-browser"))){
      picker.append($("task-browser"));
      sidebar(!compact.matches&&pinned);
    }
    if(activeTask===task.id){show(workspace.dataset.view);return;}
    activeTask=task.id;runStatus="";
    messages.length=0;
    $("status-items").replaceChildren();
    $("status-recent").disabled=true;
    $("status").textContent="";
    $("status").classList.remove("error");
    $("task-filter").value="";
    for(const box of layerSwitches)box.checked=true;
    $("ref-box").open=!!task.reference_dem;$("notes-box").open=false;
    fold("query-history",false);setMode("pan");show("study-panel");
    for(const root of document.querySelectorAll(".inspector-body,#workspace>.panel,.prod-setup,.prod-setup>div,.prod-review,.data-panel .table-wrap"))root.scrollTop=0;
    $("map-view").value=task.region?.pole||(task.region?.wraps?"seam":"global");
    editor.setView($("map-view").value);
    if(task.region)editor.fit();
    $("pole-detail").hidden=["global","seam"].includes(editor.viewKey);
  }
  function revealMap(){
    if(deck.dataset.focus==="list")expand();
  }
  function searchLoaded(){
    if(workspace.dataset.view==="online-search-panel")syncLayers();
    if(workspace.dataset.view==="input-panel"&&catalogPage&&catalogFootprintSession!==onlineSession)
      loadCatalogFootprints().catch(fail);
  }
  window.workbenchView={show,open,list,icon,rememberStatus,closePreview,restoreSplit:()=>{if(deck.dataset.focus)expand();},cartChanged,previewFootprint,revealMap,syncLayers,searchLoaded,showResults:()=>show("results-panel")};

  // Orthographic rendering of the bundled NASA browse map for the welcome screen.
  const texture=new Image();
  texture.onload=()=>{
    if(current)return;
    const source=document.createElement("canvas");
    source.width=texture.width;source.height=texture.height;
    const input=source.getContext("2d");
    input.drawImage(texture,0,0);
    const pixels=input.getImageData(0,0,source.width,source.height).data;
    const globe=$("lunar-globe"),ctx=globe.getContext("2d"),size=globe.width;
    const output=ctx.createImageData(size,size);
    for(let j=0;j<size;j++)for(let i=0;i<size;i++){
      const x=(i+.5)*2/size-1,y=(j+.5)*2/size-1,r2=x*x+y*y;
      if(r2>1)continue;
      const z=Math.sqrt(1-r2),u=.5+Math.atan2(x,z)/(2*Math.PI),v=.5+Math.asin(y)/Math.PI;
      const p=4*(Math.floor(v*source.height)*source.width+Math.floor(u*source.width)),o=4*(j*size+i);
      const light=.11+Math.pow(Math.max(0,.56*z-.74*x-.36*y),.62);
      for(let c=0;c<3;c++)output.data[o+c]=pixels[p+c]*light*(1.06+.08*c)+c*5;
      output.data[o+3]=255;
    }
    ctx.putImageData(output,0,0);
  };
  texture.src="/assets/moon-2025-2k.jpg";
})();
