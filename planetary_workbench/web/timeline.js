"use strict";
(()=>{
  const el=name=>$("timeline-"+name);
  const dialog=el("dialog"),list=el("rows"),back=el("back"),size=30;
  const filters=[el("source"),el("status"),el("query")];
  const sources=new Map([...el("source").options].map(v=>[v.value,v.textContent]));
  const states={queued:["排队中","active"],running:["运行中","active"],completed:["已完成","done"],
    succeeded:["已完成","done"],partial:["部分完成","partial"],failed:["失败","problem"],
    paused:["已暂停","paused"],cancelled:["已取消","cancelled"],interrupted:["已中断","problem"]};
  const state=entry=>states[entry.status]||["待核对","unknown"];
  let items=[],page=0,ticket=0,owner=null,scroll=0,destination="",stamp="",origin=null;
  const warning=text=>{
    el("warning").textContent=text;
    el("warning").hidden=!text;
  };
  // 仅在查看无影像记录的成果页时汇总其他来源。保持专业模块独立查询。
  let overviewTicket=0,knownEmpty=false;
  function queue(count,attention){
    const queued=!!(count||attention),note=$("prod-queue-note");
    note.hidden=$("prod-queue-pending").hidden=!queued;
    note.textContent=count?`计算队列有 ${count} 项作业尚未结束。待启动的作业需要在队列中确认。`:
      attention?"计算队列有暂停或需要核对的作业。":"";
    emptyActions();
  }
  function emptyActions(){
    const records=el("shortcuts").childElementCount>0,pending=!$("prod-queue-note").hidden;
    $("prod-empty-note").hidden=records||pending;
    $("prod-prepare").classList.toggle("primary",!records&&!pending);
  }
  function summary(data){
    knownEmpty=!!data.task_id&&!data.items.length&&!data.issues.length;
    const counts=new Map();
    for(const row of data.items){
      if(row.source!=="production")counts.set(row.source,(counts.get(row.source)||0)+1);
    }
    const links=el("shortcuts");
    links.replaceChildren();
    for(const [source,n] of counts){
      const link=node("button",sources.get(source)+" "+n+" 条");
      link.onclick=()=>open(source);
      link.setAttribute("aria-haspopup","dialog");
      links.append(link);
    }
    el("issues").textContent=data.issues.join("。");
    el("issues").hidden=!data.issues.length;
    el("overview").hidden=!(counts.size||data.issues.length);
    $("prod-empty-title").textContent=counts.size?
      "暂无影像处理成果，另有 "+[...counts.values()].reduce((a,b)=>a+b,0)+" 条运行记录":"还没有影像处理记录";
    emptyActions();
  }
  const isEmpty=()=>current&&$("workspace").dataset.view==="results-panel"&&!$("prod-empty").hidden;
  async function overview(){
    const seq=++overviewTicket;
    if(!isEmpty()||dialog.open)return;
    const task=current.id;
    const valid=()=>seq===overviewTicket&&current?.id===task&&isEmpty();
    try{
      const data=await api("tasks/"+task+"/timeline");
      if(valid()&&data.task_id===task)summary(data);
    }catch(error){
      if(valid())summary({items:[],issues:["其他运行记录暂不可用，请在「全部运行记录」中刷新。"+error.message]});
    }
  }
  const emptyObserver=new MutationObserver(overview);
  emptyObserver.observe($("workspace"),{attributes:true,attributeFilter:["data-view"]});
  emptyObserver.observe($("prod-empty"),{attributes:true,attributeFilter:["hidden"]});
  function reset(){
    ++overviewTicket;
    summary({items:[],issues:[]});
    ++ticket;
    if(dialog.open&&$("run-dialog").open)$("run-dialog").close();
    if(dialog.open)dialog.close();
    back.hidden=true;
    owner=null;destination="";items=[];page=scroll=0;origin=null;
    filters.forEach(filter=>filter.value="");
    list.replaceChildren();
  }
  function checkDestination(){
    if(current?.id!==owner||$("workspace").dataset.view!==destination)back.hidden=true;
  }
  new MutationObserver(checkDestination).observe($("workspace"),{attributes:true,attributeFilter:["data-view"]});

  function action(parent,label,row,output=false,order=null){
    const button=node("button",label);
    let pending=false;
    button.onclick=async()=>{
      if(pending||!dialog.open||current?.id!==owner)return;
      const request=ticket,task=owner;
      pending=true;
      // 审计报告在本列表上方打开。保留入口焦点，关闭报告时可继续浏览原行。
      if(row.source==="audit")button.setAttribute("aria-busy","true");
      else button.disabled=true;
      try{await show(row,output,order);}
      catch(error){
        if(current?.id!==task||owner!==task)return;
        if(dialog.open){if(ticket===request)warning(error.message);}
        else if(row.source!=="audit")fail(error);
      }finally{pending=false;button.removeAttribute("aria-busy");button.disabled=false;}
    };
    parent.append(button);
    return button;
  }
  function show(row,output,order){
    const id=row.id;
    if(row.source==="audit"){
      const request=ticket;
      return showAuditReport(owner,id,()=>ticket===request&&dialog.open);
    }
    scroll=list.scrollTop;
    origin={source:row.source,id,output,order};
    dialog.close();
    if(order){
      destination="compute-panel";
      back.hidden=false;
      return window.computeUI.showOrder(order,id);
    }
    let pending;
    if(row.source==="production"){
      $("results-panel").scrollTop=0;
      pending=output?window.productionUI.showOutput(id):window.productionUI.showRun(id);
    }
    if(row.source==="commands")window.commandsUI.showRun(id);
    if(row.source==="control")window.controlUI.showRun(id);
    if(row.source==="transfers"){
      window.workbenchView.show("transfer-panel");
      pending=refreshTransfers(id,{exact:true});
    }
    destination=$("workspace").dataset.view;
    back.hidden=false;
    return pending;
  }

  function card(row,restore){
    const entry=node("article"),left=node("div"),data=node("div"),buttons=node("div",undefined,"button-row");
    entry.dataset.source=row.source;
    entry.dataset.run=row.id;
    const date=new Date(row.created_at);
    const when=node("time",Number.isFinite(+date)?date.toLocaleString("zh-CN",{hour12:false}):"时间未知");
    when.dateTime=row.created_at;
    const [label,group]=state(row);
    left.append(when,node("span",sources.get(row.source)),node("b",label,group));
    const key=node("small",row.id.slice(0,8));
    key.title=row.id;
    data.append(node("strong",row.title),key);
    if(row.summary)data.append(node("div",row.summary,"muted"));
    if(row.note){
      const note=node("div",row.note,"timeline-note"+(group==="problem"?" error":""));
      note.title=row.note;data.append(note);
    }
    const labels={production:"运行详情",commands:"命令与日志",control:"查看构网",transfers:"查看批次",audit:"报告与日志"};
    const output=row.source==="production"&&["done","partial"].includes(group)&&action(buttons,"查看成果",row,true);
    const detail=action(buttons,labels[row.source],row);
    if(restore)restore.button=(restore.output&&output)||detail;
    for(const order of row.queue_ids||[]){
      const button=action(buttons,"队列项 "+order.slice(0,8),row,false,order);
      if(restore?.order===order)restore.button=button;
    }
    entry.append(left,data,buttons);
    return entry;
  }
  function draw(){
    ++ticket; // 翻页、筛选会替换列表，之前点击的报告不能在新列表上弹出。
    const [source,status,text]=filters.map(f=>f.value.trim().toLowerCase());
    const matched=[];
    let target;
    for(const row of items){
      if((source&&row.source!==source)||(status&&state(row)[1]!==status)||
         (text&&![row.id,row.title,row.summary,row.note,...(row.queue_ids||[])].some(s=>s.toLowerCase().includes(text))))continue;
      // 新记录可能把原入口挤到另一页。在已有筛选中定位，不另读各页或日志。
      if(origin&&origin.source===row.source&&origin.id===row.id){
        page=Math.floor(matched.length/size);
        target=row;
      }
      matched.push(row);
    }
    const pages=Math.max(1,Math.ceil(matched.length/size));
    // 短时读取失败后再次刷新，保留原来的分页位置。
    if(matched.length||el("warning").hidden)page=Math.min(page,pages-1);
    list.replaceChildren(...matched.slice(page*size,(page+1)*size).map(row=>card(row,row===target?origin:null)));
    if(!matched.length){
      const text=!el("warning").hidden?
        (items.length?"记录读取不完整，暂未找到匹配项，请查看上方提示并刷新。":"暂未读到记录，请查看上方提示。"):
        items.length?"没有匹配记录，请修改或清除筛选。":
          "此任务尚无运行记录。已执行的影像处理、命令与流程、控制网构建、下载和文件审计将列在这里。";
      list.append(node("p",text,"muted"));
    }
    list.scrollTop=scroll;
    el("clear").disabled=!source&&!status&&!text;
    el("prev").disabled=page===0;
    el("next").disabled=page+1>=pages;
    el("prev").hidden=el("next").hidden=pages===1;
    el("count").textContent="匹配 "+matched.length+" / "+items.length+" 条 · 按开始时间倒序"+
      (pages>1?" · 第 "+(page+1)+" / "+pages+" 页":"")+(stamp?" · "+stamp+" 更新":"");
    if(target){
      origin.button.focus({preventScroll:true});
      origin.button.scrollIntoView({block:"nearest"});
      origin=null;
    }else if(origin&&el("warning").hidden){
      el("count").textContent+=" · 原运行已不在当前列表中";
      origin=null;
    }
  }
  async function refresh(){
    const request=++ticket,task=owner;
    const valid=()=>request===ticket&&dialog.open&&current?.id===task;
    el("refresh").disabled=true;
    warning("");
    list.setAttribute("aria-busy","true");
    list.replaceChildren();
    filters.forEach(f=>f.disabled=true);
    el("clear").disabled=el("prev").disabled=el("next").disabled=true;
    el("count").textContent="正在汇总此任务的运行记录…";
    try{
      const data=await api("tasks/"+task+"/timeline");
      if(!valid())return;
      if(data.task_id!==task)throw Error("记录与当前任务不符，请刷新。");
      items=data.items;
      if(isEmpty())summary(data);
      warning(data.issues.join("。"));
      stamp=new Date().toLocaleTimeString("zh-CN",{hour12:false});
    }catch(error){
      if(!valid())return;
      items=[];stamp="";
      warning("运行记录读取失败，请点击刷新重试。"+error.message);
      if(isEmpty())summary({items:[],issues:[el("warning").textContent]});
    }finally{
      if(valid()){
        list.removeAttribute("aria-busy");
        filters.forEach(f=>f.disabled=false);
        el("refresh").disabled=false;
        draw();
      }
    }
  }
  function open(source="",returning=false){
    if(!current||dialog.open)return;
    if(owner!==current.id)reset();
    if(!returning)origin=null;
    owner=current.id;
    ++overviewTicket;
    back.hidden=true;
    if(source){
      filters.forEach(f=>f.value="");
      el("source").value=source;
      page=scroll=0;
    }
    el("name").textContent=current.name;
    list.replaceChildren();
    dialog.showModal();
    refresh();
  }
  back.onclick=()=>{
    if(current?.id!==owner)return;
    window.workbenchView.showResults();
    if($("workspace").dataset.view==="results-panel")open("",true);
  };
  el("open").onclick=()=>open();
  el("refresh").onclick=()=>{if(list.children[0]?.dataset.run)scroll=list.scrollTop;refresh();};
  function goPage(value){origin=null;page=value;scroll=0;draw();}
  el("prev").onclick=()=>goPage(page-1);
  el("next").onclick=()=>goPage(page+1);
  filters.forEach(f=>f.addEventListener(f.type==="search"?"input":"change",()=>goPage(0)));
  el("clear").onclick=()=>{filters.forEach(f=>f.value="");goPage(0);};
  dialog.onclose=()=>{if(!dialog.open)++ticket;};
  window.timelineUI={reset,queue,isKnownEmpty:()=>knownEmpty};
})();
