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
  const more=$("nav-more"),pro=$("nav-professional"),special=new Map();
  let pins=new Set(),expanded=false,queueIssue=false,pending=[],navigationSave=Promise.resolve(),visit=0;
  for(const button of nav){
    const id=button.dataset.section;
    if(!["control-panel","compute-panel","commands-panel","data-center"].includes(id))continue;
    const row=node("div","","nav-extra"),pin=node("button","固定","nav-pin");
    button.before(row);row.append(button,pin);
    special.set(id,{row,pin});
    pin.onclick=()=>{
      if(pins.has(id))pins.delete(id);else pins.add(id);
      refreshNav();saveNav();
    };
  }
  function refreshNav(){
    const all=pro.checked,view=workspace.dataset.view;
    more.hidden=all;more.setAttribute("aria-expanded",String(expanded));
    more.lastChild.textContent=expanded?"收起更多工具":"更多工具";
    const label=all?"下载清单":"下载管理";
    moduleNames.set("manifest-panel",label);
    moduleNames.set("transfer-panel",all?"后台下载":"传输批次");
    if($("nav-download").textContent!==label)$("nav-download").textContent=label;
    const counts=all?$("nav-transfer-counts"):$("cart-count").parentElement;
    if($("transfer-count").parentElement!==counts)counts.append($("transfer-count"));
    if(view==="manifest-panel"||view==="transfer-panel"){
      $("current-module").textContent=moduleNames.get(view);
      $("toggle-tasks").setAttribute("aria-label","显示或隐藏导航栏，当前模块为"+moduleNames.get(view));
    }
    for(const b of nav){
      const id=b.dataset.section;
      if(id==="transfer-panel")b.hidden=!all;
      if(view==="transfer-panel"&&["transfer-panel","manifest-panel"].includes(id)){
        if(id===(all?"transfer-panel":"manifest-panel"))b.setAttribute("aria-current","page");
        else b.removeAttribute("aria-current");
      }
      if(!special.has(id))continue;
      const {row,pin}=special.get(id);
      const needed=id==="compute-panel"&&queueIssue||id==="control-panel"&&current?.goal==="stereo_dem";
      row.hidden=!(all||expanded||needed||pins.has(id)||view===id);
      pin.hidden=all||!expanded;
      pin.textContent=pins.has(id)?"取消固定":"固定";
      pin.setAttribute("aria-label",pin.textContent+moduleNames.get(id));
      pin.setAttribute("aria-pressed",String(pins.has(id)));
    }
    $("nav-tool-heading").hidden=["commands-panel","data-center"].every(id=>special.get(id).row.hidden);
  }
  function saveNav(){
    const values=[...pins,...(pro.checked?["professional"]:[])];
    navigationSave=navigationSave.then(()=>api("navigation","PUT",values))
      .catch(()=>status("导航偏好未保存，本次窗口中仍可使用。",true));
  }
  async function loadNav(){
    try{
      pins=new Set(await api("navigation"));pro.checked=pins.delete("professional");
    }catch{ /* 偏好不可用时，所有模块仍可从更多工具进入。 */ }
    refreshNav();
  }
  function queueAttention(value){queueIssue=value;refreshNav();}
  function pendingTransfers(list){
    pending=list.filter(v=>["paused","failed","interrupted"].includes(v.status));
    $("transfer-count").hidden=!pending.length;
    $("transfer-count").textContent=pending.length?"待处理 "+pending.length+" 批":"";
  }
  more.onclick=()=>{
    expanded=!expanded;
    refreshNav();
    if(expanded)[...special.values()].find(({row})=>!row.hidden)?.row.querySelector("button").focus();
    else more.scrollIntoView({block:"nearest"});
  };
  pro.onchange=()=>{expanded=false;refreshNav();saveNav();};
  function inspectPending(){
    const job=pending[0]?.id;
    show("transfer-panel");
    if(job&&workspace.dataset.view==="transfer-panel")refreshTransfers(job,{exact:true});
  }
  function rememberView(id){
    if(id==="workflow-panel")return;
    try{sessionStorage.setItem("last-module:"+current.id,id);}catch{}
  }
  function continuation(data){
    const draft=window.productionUI?.hasDraft(),runs=$("prod-runs").options.length;
    let last;
    try{last=sessionStorage.getItem("last-module:"+current.id);}catch{}
    if(!moduleNames.has(last)||last==="workflow-panel")last=null;
    if(last==="compute-panel"&&data.queue&&!Object.values(data.queue).some(Boolean))last=null;
    if(last==="results-panel"&&!runs&&window.timelineUI?.isKnownEmpty())last=null;
    const fallback=draft?"production-panel":pending.length?"transfer-panel":data.queue?.held?"compute-panel":
      runs?"results-panel":catalogPage?.selected?"input-panel":null;
    const id=last||fallback;
    if(!id)return null;
    const reason=id==="transfer-panel"&&pending.length?pending.length+" 个批次暂停或需检查":
      id==="production-panel"&&draft?"有处理草稿，运行前需重新核对确认项":
      id==="results-panel"&&runs?"已有 "+runs+" 条处理记录，可核对运行快照和成果":
      id==="input-panel"&&catalogPage?.selected?"已勾选 "+catalogPage.selected+" 项输入":"上次打开的模块";
    const run=!last&&id==="results-panel"&&data.lineage[0]?.id;
    return {id,reason,previous:!!last,label:moduleNames.get(id),action:()=>{
      if(id==="transfer-panel")inspectPending();
      else if(run)window.productionUI.showRun(run).catch(fail);
      else show(id);
    }};
  }
  function openSearchForm(){
    show("online-search-panel");
    window.searchWorkspace.open("query");
    $("online-text").focus();
  }
  function finishOpen(stamp,startAt){
    // 返回任务库会重新载入页面。只在本窗口记住成功打开的任务，不改任务版本或更新时间。
    try{sessionStorage.setItem("last-open-task",current.id);}catch{}
    // 页面数据异步加载期间，用户已操作过地图、编辑器或导航时不再抢回焦点。
    if(stamp!==visit||workspace.dataset.view!=="study-panel"||dirty||document.querySelector("dialog[open]"))return;
    if(startAt==="local"){
      show("input-panel");
      $("catalog-import").click();
    }else if(startAt==="search")openSearchForm();
    else if(pending.length||window.productionUI?.hasDraft()||$("prod-runs").options.length)show("workflow-panel");
    else if(!startAt&&!current.region){
      // 重开无区任务，沿用已有的影像来源。只有主动选了画区才先进入地图编辑。
      if(onlineSession){
        show("online-search-panel");
        window.searchWorkspace.open(onlinePage?.total_loaded?"filter":"query");
      }else if(catalogPage?.total)show("input-panel");
      else openSearchForm();
    }
  }
  let keyboard=false;
  for(const type of ["keydown","pointerdown","wheel"])document.addEventListener(type,()=>{
    visit++;keyboard=type==="keydown";
  },{capture:true,passive:true});
  // Keep a short, window-only record so transient feedback can be read again.
  const messages=[];
  function rememberStatus(text,error){
    if(!text)return;
    const section=current?moduleNames.get(workspace.dataset.view)+" · "+current.name+" · "+current.id.slice(0,8):"任务列表";
    const last=messages[0];
    if(last?.text===text&&last.error===error&&last.section===section)messages.shift();
    messages.unshift({text,error,section,time:new Date().toLocaleTimeString("zh-CN",{hour12:false})});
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
  function focusModule(){
    // 键盘打开任务、从帮助切页时，原控件可能已隐藏。保留仍然可见的焦点。
    const active=document.activeElement;
    if(!keyboard||active!==document.body&&active.getClientRects().length||document.querySelector("dialog[open]"))return;
    ($("sidebar").hidden?$("toggle-tasks"):nav.find(b=>b.hasAttribute("aria-current")))?.focus();
  }
  compact.addEventListener("change",()=>sidebar(!compact.matches&&pinned));
  $("toggle-tasks").onclick=()=>{
    if(!compact.matches)pinned=$("sidebar").hidden;
    sidebar($("sidebar").hidden,true);
  };
  $("shortcut-help").onclick=()=>$("shortcuts").showModal();
  const picker=$("task-picker"),filter=$("task-filter");
  function findTask(){
    cancelTaskOpen();
    if(current&&!picker.open){
      if(compact.matches)sidebar(false,$("sidebar").contains(document.activeElement));
      filter.value="";filterTasks();
      picker.showModal();
      $("tasks").querySelector(".selected")?.scrollIntoView({block:"nearest"});
      const owner=current;
      taskList().catch(error=>{
        if(picker.open&&current===owner)status("任务列表未刷新。"+error.message,true);
      });
    }
    filter.focus();filter.select();
  }
  $("switch-task").onclick=findTask;
  const tips={
    "workflow-panel":["按任务类型查看下一步。预览其他路线只改变这里的说明。已有影像可直接导入，也可按编号、日期、分辨率或区域检索。","study-panel","input-panel"],
    "study-panel":["区域用于检索和覆盖分析。可直接跳过，在影像处理时单独选择出图范围。要改名称、类型或备注，请展开「任务设置」。","online-search-panel","input-panel"],
    "online-search-panel":["按编号、日期、分辨率或区域检索。在筛选结果中按回车筛选编号，或打开「日期、分辨率与更多条件」。只筛选列表会保留跨页勾选。智能选片按目标推荐，立体像对用于手动比较。到下载准备核对勾选。","manifest-panel","study-panel"],
    "manifest-panel":["核对产品类型和配套标签。生成并保存清单后，指定目录并确认下载。移除清单中的文件不会删除本地数据。","transfer-panel","online-search-panel"],
    "transfer-panel":["先看批次状态。中断时继续下载，完成后核对已关联数量，只补登记缺项。普通影像在本地输入勾选，组片方案可直接继续生产。","input-panel","production-panel"],
    "input-panel":["导入只登记文件。勾选本次要用的影像后去处理。已有本次输入时，先核对顺序再载入新的勾选。参考地形在影像处理中单独绑定。","production-panel","data-center"],
    "production-panel":["先选成果并核对输入顺序。默认按影像范围出图。需裁切时选择「按研究区裁切」。检查通过后可开始运行或加入队列。重开草稿时请重新核对授权和相机。","results-panel","compute-panel"],
    "control-panel":["先选同一研究区的相机影像，预览后构网。检查弱连接和异常量测，保存修改并核对平差结果后再使用改正相机。","input-panel","production-panel"],
    "results-panel":["可用主成果会自动加入本地输入，保留原勾选。选一次运行查看快照、成果和诊断。找不到记录时，打开全部运行记录按来源、时间或错误排查。待执行的作业在计算队列。","compute-panel","production-panel"],
    "compute-panel":["筛选只改变显示。批量操作按本任务的作业数执行，本机资源设置则对全部任务生效。直接运行的处理可在全部运行记录中查找。","results-panel"],
    "commands-panel":["单条命令先填输入和参数，再预览。多步操作可在流程中使用模板，保存流程和保存任务分别生效。","results-panel","data-center"],
    "data-center":["辅助数据按已选影像检查，可联网查询缺项。清理前先看预览和引用关系，保留仍在使用的文件。","input-panel","production-panel"]
  };
  function usage(){
    const view=workspace.dataset.view,tip=current&&tips[view],dialog=$("usage-guide");
    $("usage-context").hidden=!!current&&!tip;
    $("usage-overview").open=!!current&&!tip;
    if(!current){
      $("usage-module").textContent="从哪里开始";
      $("usage-tip").textContent=$("welcome-tips").hidden?
        "可打开已有任务，或新建任务后从研究区、在线检索、本地导入中选一个起点。只做检索和下载无需配置摄影测量组件。":
        "已知范围可选「划定研究区」，知道编号可选「直接检索影像」，已有文件可选「导入本地影像」。填好任务名称就可以开始。";
      const action=node("button","新建任务","primary");
      action.onclick=()=>{dialog.close();$("welcome-create").click();};
      $("usage-links").replaceChildren(action);
    }
    if(tip){
      $("usage-module").textContent=moduleNames.get(view);
      $("usage-tip").textContent=tip[0];
      const links=$("usage-links");
      links.replaceChildren();
      for(const id of tip.slice(1)){
        const action=node("button","前往"+moduleNames.get(id));
        action.onclick=()=>{dialog.close();show(id);focusModule();};
        links.append(action);
      }
      if(view==="results-panel"){
        const records=node("button","全部运行记录");
        records.onclick=()=>{dialog.close();$("timeline-open").click();};
        links.prepend(records);
      }
    }
    dialog.showModal();
    dialog.scrollTop=0;
  }
  $("usage-help").onclick=usage;
  $("task-home").onclick=()=>{
    if(!canLeave())return;
    window.removeEventListener("beforeunload",protectDraft);
    location.reload();
  };
  function select(id){
    if(id===current?.id){
      if(picker.open)picker.close();
      if(pendingTaskOpen){cancelTaskOpen();return;}
      if(saving||selectionPending)return;
      if(hasDraft()){status("本窗口有未保存的修改，已保留。可在「配置历史」核对版本。");return;}
      openTask(id,{ifClean:true,newerOnly:true}).catch(fail);
      return;
    }
    if(!canLeave())return;
    if(picker.open)picker.close();
    openTask(id).catch(fail);
  }
  let taskRows=[];
  const filterTasks=()=>{
    const term=filter.value.trim().toLowerCase(),root=$("tasks");
    // 回车和方向键按列表顺序操作，任务名中的编号应排在随机 ID 片段之前。
    // 每次从原顺序开始，同级仍按更新时间排列，清空可还原。
    const ranked=[[],[],[],[],[]];
    for(const {row,button,name,id,search} of taskRows){
      const rank=!term||name===term?0:id===term||id.slice(0,8)===term?1:
        name.includes(term)?2:search.includes(term)?3:4;
      row.hidden=button.hidden=rank===4;
      ranked[rank].push(row);
    }
    const order=ranked.flat(),count=order.length-ranked[4].length;
    if(order.some((row,i)=>row!==root.children[i]))root.replaceChildren(...order);
    $("task-count").textContent=count+" 个任务";
    $("tasks-empty").hidden=count!==0||!term;
  };
  filter.oninput=()=>{filterTasks();$("tasks").scrollTop=0;};
  const plainKey=e=>!e.defaultPrevented&&!e.isComposing&&!e.altKey&&!e.metaKey&&!e.ctrlKey&&!e.shiftKey;
  function moveFocus(event,items){
    if(!plainKey(event)||!items.length)return;
    const index=items.indexOf(event.target);
    const positions={ArrowDown:index+1,ArrowUp:index<0?items.length-1:index-1,Home:0,End:items.length-1};
    if(!Object.hasOwn(positions,event.key)||index<0&&!event.key.startsWith("Arrow"))return;
    event.preventDefault();
    items[(positions[event.key]+items.length)%items.length].focus();
  }
  $("task-browser").onkeydown=event=>{
    const rows=[...$("tasks").querySelectorAll(".task-open:not([hidden])")];
    if(event.target===filter&&plainKey(event)&&event.key==="Enter"){
      event.preventDefault();if(!event.repeat)rows[0]?.click();
    }else moveFocus(event,rows);
  };
  document.querySelector(".task-nav").onkeydown=e=>moveFocus(e,[...e.currentTarget.querySelectorAll("button")].filter(b=>!b.closest("[hidden]")));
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
  let listedVersions="";
  function list(tasks){
    const root=$("tasks");
    const stamp=JSON.stringify([current?.id,current?.revision,hasDraft(),tasks.map(t=>[t.id,t.revision,t.updated_at])]);
    if(picker.open&&listedVersions===stamp)return;
    listedVersions=stamp;taskRows=[];
    const focusTask=picker.open&&document.activeElement?.dataset.taskId;
    root.replaceChildren();
    $("filter-line").hidden=$("task-count").hidden=!tasks.length;
    $("welcome-tips").hidden=!!tasks.length;
    $("continue-task").hidden=!tasks.length;
    $("welcome-title").textContent=current?"切换任务":tasks.length?"我的任务":"新建任务";
    const create=$("welcome-create"),slot=tasks.length?$("welcome-actions"):$("welcome-tips");
    if(create.parentElement!==slot){
      if(tasks.length)slot.prepend(create);
      else $("welcome-search").after(create);
    }
    create.dataset.createStart=tasks.length?"search":"study";
    create.classList.toggle("primary",!!tasks.length);
    create.title=tasks.length?"新建任务 (Ctrl+N)":"创建后按区域检索";
    $("welcome-actions").hidden=!tasks.length;
    $("welcome-ready").hidden=!!tasks.length;
    if(tasks.length){
      let lastId;
      try{lastId=sessionStorage.getItem("last-open-task");}catch{}
      const last=tasks.find(t=>t.id===lastId),target=last||tasks[0];
      const action=last?"继续上次任务":"打开最近更新";
      $("continue-label").textContent=action;
      showTaskName($("continue-name"),target.name);
      $("continue-task").onclick=()=>select(target.id);
      $("continue-task").title=target.name;
      $("continue-task").setAttribute("aria-label",action+" · "+target.name);
    }
    const symbols={stereo_dem:"mountains",reference_ortho:"layers",dom:"globe",catalog:"list"};
    for(const task of tasks){
      const button=node("button"),label=node("span",undefined,"task-label"),badge=node("span",undefined,"goal-symbol");
      const date=new Date(task.updated_at),selected=task.id===current?.id;
      button.dataset.taskId=task.id;
      button.title=task.name;button.classList.toggle("selected",selected);
      button.dataset.goal=task.goal;
      badge.dataset.icon=symbols[task.goal]||"folder";badge.append(icon(badge.dataset.icon));
      const title=node("strong");
      showTaskName(title,task.name);
      label.append(title,node("small",goals[task.goal]+" · "+task.id.slice(0,8)));
      const time=node("time",selected?"当前任务":date.toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}));
      time.title="更新于 "+date.toLocaleString("zh-CN");
      if(selected){
        if(task.revision>current.revision){
          time.textContent="新版 "+task.revision;
          button.title+=" · 点击载入新版";
        }
        button.setAttribute("aria-current","true");
        label.append(node("span","","task-state"),node("small",
          task.revision>current.revision?(hasDraft()?"有未保存修改，可到配置历史核对":"点击载入最新配置"):"返回「任务库」后可删除"));
      }
      const arrow=node("span");arrow.dataset.icon="next";arrow.append(icon("next"));
      button.append(badge,label,time,arrow);
      button.classList.add("task-open");
      button.onclick=()=>select(task.id);
      const row=window.taskDeletion.row(button,task,selected);
      taskRows.push({row,button,name:task.name.toLowerCase(),id:task.id,
        search:(task.name+" "+goals[task.goal]+" "+task.id).toLowerCase()});
      root.append(row);
    }
    updateRun();filterTasks();
    if(picker.open){
      const buttons=[...root.querySelectorAll(".task-open")];
      const focus=focusTask&&buttons.find(button=>button.dataset.taskId===focusTask&&!button.hidden);
      if(focus)focus.focus();
      else if(focusTask)filter.focus();
      else root.querySelector(".selected")?.scrollIntoView({block:"nearest"});
    }
  }

  const hints={pan:"拖动平移 · 滚轮缩放",rectangle:"点击两个对角点绘制矩形",
    polygon:"逐点绘制 · 双击完成",edit:"拖动或插入顶点 · Alt + 点击删除"};
  function modeHint(){
    const mode=editor.mode;
    $("mode-hint").textContent=editor.sketching?
      (mode==="rectangle"?"点选对角 · Esc 取消":"双击完成 · Ctrl+Z 退一点 · Esc 取消"):
      mode==="edit"&&regionDraft?.kind==="polar_rectangle"?"拖动角点调整矩形 · 对角保持固定":hints[mode];
  }
  function setMode(mode){
    if(mode!=="pan")window.PlanetaryView?.beforeDrawing();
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
    modeHint();
  }
  for(const button of document.querySelectorAll("[data-mode]"))button.onclick=()=>{
    if(editor.mode===button.dataset.mode||canDiscardDrawing())setMode(button.dataset.mode);
  };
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
    window.PlanetaryView?.refresh();
    window.searchWorkspace?.legend();
    $("fit-selected").hidden=online ? !editor.searchLayer.getVisible()||!(editor.searchProducts?.length||editor.searchCenters?.length) :
      !local||!editor.catalogLayer.getVisible()||!editor.products?.length;
  }
  for(const box of layerSwitches){
    box.onchange=()=>{
      if(!box.checked&&box.dataset.layer==="layer"){
        if(!canDiscardDrawing()){box.checked=true;return;}
        setMode("pan");
      }
      syncLayers();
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
  // 只在用户还没选过布局时自动切换。已有勾选足迹再恢复地图，不能让刷新覆盖手动设置。
  let preferLocalList=null;
  function localLayout(){
    if(workspace.dataset.view!=="input-panel"||deck.dataset.focus==="map")return;
    const list=preferLocalList??(catalogPage?.total>0&&catalogPage.hasFootprints===false);
    expand(list?"list":"",false);
  }
  const expansion=[[$("map-focus"),"map","地图"],[$("online-focus"),"list","列表"],[$("catalog-focus"),"list","列表"]];
  function expand(view="",remember=true){
    deck.dataset.focus=view;
    if(remember&&workspace.dataset.view==="input-panel")preferLocalList=view==="list";
    for(const [button,target,label] of expansion){
      const on=target===view;
      const title=on?(button.id==="catalog-focus"?"显示地图":"还原分栏"):"展开"+label;
      if(button.id==="catalog-focus")button.querySelector("span").textContent=title;
      button.setAttribute("aria-label",title);
      button.setAttribute("aria-pressed",String(on));
      button.title=title+(target==="map"?" (F)":"");
      button.querySelector("path").setAttribute("d",icons[on?"shrink":"expand"]);
    }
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
    if(window.PlanetaryView?.handleKey(event))return;
    const key=event.key.toLowerCase(),ctrl=(event.ctrlKey||event.metaKey)&&!event.altKey;
    const typing=event.target.closest?.("input,textarea,select,[contenteditable=true]");
    if(event.key==="F1"&&!ctrl&&!event.altKey&&!event.shiftKey){
      event.preventDefault();
      if(!event.repeat)usage();
      return;
    }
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
      event.preventDefault();if(!event.repeat)$("toggle-tasks").click();
    }else if(ctrl&&!event.shiftKey&&key==="f"){
      const noResults=$("online-search-panel").classList.contains("no-candidates");
      if(current&&noResults&&workspace.dataset.view==="online-search-panel")window.searchWorkspace.open("query");
      const search={"online-search-panel":[noResults?"online-text":"online-filter"],"input-panel":["catalog-search"],
        "commands-panel":["pipeline-search","cmd-search","cmd-param-search"],"production-panel":["prod-filter"],
        "data-center":["dc-q"],"control-panel":["cn-find","cn-id","cn-edit-search"],"results-panel":["prod-step-query"]};
      const ids=search[workspace.dataset.view];
      if(deck.dataset.focus==="map"&&ids)expand();
      const available=e=>e?.getClientRects().length&&!e.disabled;
      const field=current?ids?.map(id=>$(id)).find(available):filter;
      if(available(field)){
        event.preventDefault();
        if(compact.matches&&!$("sidebar").hidden)sidebar(false);
        field.focus();field.select();
      }
    }else if(!typing&&current&&ctrl&&workspace.dataset.view==="study-panel"&&(key==="z"||key==="y")){
      event.preventDefault();
      if(!event.repeat)$(key==="y"||event.shiftKey?"redo":"undo").click();
    }else if(!typing&&!ctrl&&!event.altKey&&!event.repeat&&key==="f"&&current&&!deck.hidden){
      event.preventDefault();$("map-focus").click();$("map-focus").focus();
    }else if(ctrl&&!event.shiftKey&&key==="s"){
      event.preventDefault();
      if(event.repeat)return;
      if($("pipeline-editor").getClientRects().length)return $("pipeline-save").click();
      if(!current)return;
      const field=document.activeElement,group=field?.closest("#vertices,#bounds,#polar-bounds");
      if(!group)return saveTask();
      // 顶点和矩形坐标在 change 时提交，保存后顶点输入还会随列表重建。
      const index=group===$("vertices")?[...group.querySelectorAll("input")].indexOf(field):-1;
      const stamp=visit;
      field.blur();
      if(document.activeElement===document.body)field.focus({preventScroll:true});
      saveTask().then(ok=>{
        if(ok&&index>=0&&stamp===visit&&document.activeElement===document.body)
          group.querySelectorAll("input")[index]?.focus();
      });
    }
  });
  function previewFootprint(item){
    const bounds=item&&footprintBounds(item);
    editor.setPreview(bounds?null:item?.footprint);
    if(item)window.PlanetaryView?.trackMap();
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
        const total=onlinePage.footprint_summary?.center_total??centers;
        status([n?"已定位 "+n+" 景勾选足迹":"",
          centers?(n?"可单独定位 ":"已定位 ")+(total>centers?"前 "+centers+" / 共 "+total:centers)+" 景目录中心，足迹待核验":"",
          missing>total?(missing-total)+" 景无法定位":""].filter(Boolean).join(" · ")+
          (editor.estimatedCount?" · 含 "+editor.estimatedCount+" 景估算足迹":"")+
          (editor.searchDistribution?" · 颜色表示足迹叠加次数，放大查看轮廓":""));
      }else editor.fitCatalog();
      window.PlanetaryView?.trackMap();
      $("pole-detail").hidden=["global","seam"].includes(editor.viewKey);
    }catch(error){fail(error);}
  };
  $("audit-open").onclick=()=>{
    $("audit-dialog").showModal();
    loadRuns().catch(fail);
  };
  function cartChanged(count){
    $("cart-count").hidden=$("cart-shortcut").hidden=!count;
    $("cart-count").textContent=count?"待选 "+count+" 文件":"";
    window.searchWorkspace?.cart(count);
  }
  // 仅普通清单与待选文件逐项相同时共用一张表。方案、历史与分批清单保持独立。
  let shownManifest=null;
  function manifestLayout(id,count){
    const list=$("manifest-current"),saved=$("saved-manifest"),edit=$("cart-edit");
    if(shownManifest!==id){
      shownManifest=id;
      edit.setAttribute("aria-expanded","false");
      if(id)list.before(saved);
      else list.after(saved);
    }
    const readOnly=!!id&&edit.getAttribute("aria-expanded")!=="true";
    edit.hidden=!id;
    edit.textContent=readOnly?"编辑待选文件":"返回清单文件";
    list.classList.toggle("read-only",readOnly);
    $("cart-readonly-label").hidden=!readOnly;
    $("cart-count").textContent=count?(id?"清单 ":"待选 ")+count+" 文件":"";
    $("cart-count").title=id?"已保存的清单文件数，传输进度请查看批次":"当前检索的待选文件";
  }
  $("cart-edit").onclick=()=>{
    if(!shownManifest)return;
    const edit=$("cart-edit");
    edit.setAttribute("aria-expanded",String(edit.getAttribute("aria-expanded")!=="true"));
    manifestLayout(shownManifest,downloadCart.file_count);
    edit.scrollIntoView({block:"nearest"});
  };

  // 窄窗口或存在筛选时折叠低频操作，保留跨页选择、筛选和清单入口。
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
  function resultsLayout(empty){
    const panel=$("online-search-panel");
    if(panel.classList.contains("no-session")===empty)return;
    // 首次检索出现表格时地图会缩小。只保护原来完整可见的边界，保留用户放大的局部和投影视图。
    const visible=workspace.dataset.view==="online-search-panel"&&!deck.dataset.focus&&editor;
    const map=visible&&editor.map,view=map&&map.getView();
    const extent=map&&!empty&&regionDraft&&editor.source.getFeatures().length&&editor.source.getExtent();
    const fit=extent&&ol.extent.containsExtent(view.calculateExtent(map.getSize()),extent);
    panel.classList.toggle("no-session",empty);
    if(!map)return;
    map.updateSize();
    if(fit&&!ol.extent.containsExtent(view.calculateExtent(map.getSize()),extent)){
      const pad=Math.min(40,Math.floor(map.getSize()[1]/6));
      view.fit(extent,{padding:[pad,pad,pad,pad],maxZoom:14});
    }
  }
  // 只接回从处理方案主动进入的一次区域编辑，切换页面或任务即取消。
  let regionForProduction=null;
  function studyActions(){
    const returning=!!regionForProduction&&regionForProduction===current?.id;
    $("search-current-region").hidden=returning;
    $("resume-production").hidden=!returning||!regionDraft;
    $("resume-production").disabled=saving;
    $("back-to-production").hidden=!returning||!!regionDraft;
    $("back-to-production").disabled=saving;
  }
  function editForProduction(){
    if(!current||workspace.dataset.view!=="production-panel")return;
    window.workflowUI?.clearIntent();
    regionForProduction=current.id;
    show("study-panel");
    studyActions();
    $("study-panel").querySelector(".inspector-body").scrollTop=0;
    $(regionDraft?"resume-production":"region-rectangle").focus({preventScroll:true});
    status("设置输出范围后保存，即可返回影像处理。");
  }
  function afterStudySave(){
    if(regionForProduction===current?.id&&current.region&&workspace.dataset.view==="study-panel"){
      show("production-panel");
      const confirmOrtho=!$("prod-ortho-field").hidden&&!$("prod-ortho").checked;
      $(confirmOrtho?"prod-ortho":"prod-plan").focus();
    }
  }
  $("resume-production").onclick=saveTask;
  $("back-to-production").onclick=()=>show("production-panel");
  function show(id,opening=false){
    if(!current||!nav.some(b=>b.dataset.section===id))return;
    const study=id==="study-panel",query=id==="online-search-panel",local=id==="input-panel";
    const previous=workspace.dataset.view;
    if(previous==="study-panel"&&!study&&!canDiscardDrawing())return;
    if(previous==="control-panel"&&!window.controlUI.canLeave())return;
    if(!study&&regionForProduction){regionForProduction=null;studyActions();}
    if(previous==="online-search-panel"&&!query)clearQueryError();
    if(previous!==id){
      invalidateProductRead();
      $("status").classList.remove("error");$("status").textContent="";
    }
    visit++;
    if(!opening)rememberView(id);
    workspace.dataset.view=id;
    if(id==="workflow-panel")window.workflowUI?.open();
    else if(previous==="workflow-panel")window.workflowUI?.close();
    if(id==="compute-panel")window.computeUI?.open();
    else if(previous==="compute-panel")window.computeUI?.close();
    if(id==="data-center")window.dataCenter?.open();
    else if(previous==="data-center")window.dataCenter?.close();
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
    refreshNav();
    deck.hidden=$("layer-switches").hidden=!(study||query||local);
    $("query-panel").hidden=!query;
    $("side-splitter").hidden=local;
    $("table-splitter").hidden=study;
    $("edit-tools").hidden=!study;$("edit-region").hidden=study;
    fold("basemap-button",false);
    if(!study&&editor.mode!=="pan")setMode("pan");
    window.searchWorkspace?.view(query);
    if(query)window.effectiveUI?.controls();
    if(!query)closePreview();
    syncLayers();
    if(local)searchLoaded();
    if(compact.matches&&!$("sidebar").hidden)sidebar(false,$("sidebar").contains(document.activeElement));
    if(local){deck.dataset.focus="";localLayout();}
    else if(deck.dataset.focus)expand("",false);
    else layout();
    // 检索列表会压缩地图高度，避免原来完整可见的框被表格截掉。
    if(query&&previous==="study-panel"&&regionDraft&&(editor.viewKey===regionDraft.pole||editor.viewKey==="seam")){
      const visible=editor.map.getView().calculateExtent(editor.map.getSize());
      if(!ol.extent.containsExtent(visible,editor.source.getExtent()))editor.fit();
    }
  }
  for(const button of document.querySelectorAll("[data-section],[data-go]")){
    button.onclick=()=>{
      if(button.hasAttribute("aria-current")||button.dataset.section===workspace.dataset.view){
        if(compact.matches)sidebar(false,true);
        if(deck.dataset.focus)expand();
      }else show(button.dataset.section||button.dataset.go);
    };
  }
  let activeTask=null;
  function open(task){
    regionForProduction=null;studyActions();
    $("task-heading").hidden=$("task-actions").hidden=false;
    $("toggle-tasks").hidden=$("new-task").hidden=false;
    if(!picker.contains($("task-browser"))){
      picker.append($("task-browser"));
      sidebar(!compact.matches&&pinned);
    }
    if(activeTask===task.id){show(workspace.dataset.view);return;}
    activeTask=task.id;runStatus="";pending=[];queueIssue=expanded=false;
    messages.length=0;
    $("status-items").replaceChildren();
    $("status-recent").disabled=true;
    $("status").textContent="";
    $("status").classList.remove("error");
    $("task-filter").value="";
    for(const box of layerSwitches)box.checked=true;
    $("ref-box").open=!!task.reference_dem;$("region-info").open=$("task-fields").open=false;
    fold("query-history",false);setMode("pan");show("study-panel",true);
    for(const root of document.querySelectorAll(".inspector-body,#workspace>.panel,.prod-setup,.prod-setup>div,.prod-review,.data-panel .table-wrap"))root.scrollTop=0;
    $("map-view").value=task.region?.pole||(task.region?.wraps?"seam":"global");
    editor.setView($("map-view").value);
    if(task.region)editor.fit();
    window.PlanetaryView?.openTask(task.id);
    $("pole-detail").hidden=["global","seam"].includes(editor.viewKey);
    focusModule();
    return visit;
  }
  function revealMap(){
    if(deck.dataset.focus==="list")expand();
  }
  function locateOnlyResult(){
    if(workspace.dataset.view!=="online-search-panel"||deck.dataset.focus==="list"||
       $("fit-selected").hidden||!editor.searchProducts?.length)return;
    const view=editor.map.getView(),extent=editor.searchSource.getExtent();
    if(!ol.extent.isEmpty(extent)&&ol.extent.containsExtent(view.calculateExtent(editor.map.getSize()),extent)
        &&Math.max(ol.extent.getWidth(extent),ol.extent.getHeight(extent))>=80*view.getResolution())return;
    $("fit-selected").click();
  }
  function searchLoaded(){
    if(workspace.dataset.view==="online-search-panel")syncLayers();
    if(workspace.dataset.view==="input-panel"&&catalogPage&&catalogFootprintSession!==onlineSession)
      loadCatalogFootprints().catch(fail);
  }
  window.workbenchView={
    get activity(){return visit;},
    refreshNav,inspectPending,loadNav,queueAttention,pendingTransfers,finishOpen,openSearchForm,continuation,show,open,list,icon,
    localLayout,rememberStatus,closePreview,restoreSplit:()=>{if(deck.dataset.focus)expand();},
    cartChanged,manifestLayout,previewFootprint,revealMap,locateOnlyResult,syncLayers,searchLoaded,resultsLayout,
    studyActions,afterStudySave,editForProduction,modeHint,showResults:()=>show("results-panel")
  };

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
