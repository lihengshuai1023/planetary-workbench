"use strict";
// 删除预览只在本次对话框内有效。后端再次核对归属及文件属性。
window.taskDeletion=(()=>{
  const menu=$("task-menu"),dialog=$("task-delete"),trash=$("task-trash"),purge=$("task-purge");
  const submit=$("task-delete-submit"),options=$("task-delete-options"),info=$("task-delete-info");
  const retry=$("task-delete-retry"),bin=$("task-trash-list"),binStatus=$("task-trash-status");
  const post=(task,action,data)=>api("tasks/"+task+"/"+action,"POST",data);
  let previewTicket=0,binTicket=0,working=false;
  function message(element,text,error=false){
    element.textContent=text;element.hidden=!text;element.classList.toggle("error",error);
  }
  function lock(flag){
    working=flag;
    for(const surface of [dialog,trash,purge]){
      for(const control of surface.querySelectorAll("button"))control.disabled=flag;
    }
    options.inert=flag;
  }
  for(const surface of [dialog,trash,purge]){
    surface.addEventListener("cancel",event=>{if(working)event.preventDefault();});
  }
  async function refresh(text,restored=false){
    if(restored)$("task-filter").value="";
    message($("task-feedback"),text);status(text);
    try{await taskList();}
    catch(error){message($("task-feedback"),text+" 任务列表刷新失败，请重新打开工作台。"+error.message,true);}
  }
  function showMenu(event,task,button){
    event.preventDefault();
    const bounds=button.getBoundingClientRect();
    const x=event.clientX||bounds.left+32,y=event.clientY||bounds.top+28;
    menu.showModal();
    menu.style.left=Math.max(5,Math.min(x,innerWidth-menu.offsetWidth-6))+"px";
    menu.style.top=Math.max(5,Math.min(y,innerHeight-menu.offsetHeight-6))+"px";
    $("task-menu-delete").onclick=()=>{menu.close();preview(task);};
  }
  menu.onclick=event=>{if(event.target===menu)menu.close();};
  function row(button,task,selected){
    const container=node("div",undefined,"task-row"),remove=node("button","删除","task-remove");
    remove.setAttribute("aria-label","删除任务 "+task.name+" · "+task.id.slice(0,8));
    remove.setAttribute("aria-haspopup","dialog");
    remove.title=selected?"请先切换到其他任务，或重新打开工作台后在启动页删除":"选择要随任务移除的数据";
    remove.disabled=selected;
    remove.onclick=()=>preview(task);
    button.querySelector("time").title+=" · 任务 "+task.id.slice(0,8);
    container.append(button,remove);
    if(!selected){
      container.oncontextmenu=event=>showMenu(event,task,button);
      button.onkeydown=event=>{
        if(event.key==="ContextMenu"||(event.shiftKey&&event.key==="F10"))showMenu(event,task,button);
        if(event.key==="Delete"){event.preventDefault();preview(task);}
      };
    }
    return container;
  }
  function draw(plan){
    $("task-delete-title").textContent="删除任务「"+plan.name+"」";
    $("task-delete-description").textContent=[goals[plan.goal]||plan.goal,"版本 "+plan.revision,
      "更新于 "+new Date(plan.updated_at).toLocaleString("zh-CN"),"编号 "+plan.task_id.slice(0,8)].join(" · ");
    const choices=new Map();
    const checked=()=>Array.from(choices).filter(([box])=>box.checked).map(([,item])=>item);
    function summarize(){
      const selected=checked();
      const n=selected.reduce((sum,c)=>sum+c.count,0),bytes=selected.reduce((sum,c)=>sum+c.bytes,0);
      message(info,n?"选中 "+n+" 个文件 · "+humanBytes(bytes)+"。未勾选的文件保留在原位置。":"未选择任何文件，全部数据保留在原位置。");
      submit.textContent=n?"任务和 "+n+" 个文件移入回收站":"只删除任务";
    }
    for(const item of plan.categories){
      const section=node("section"),label=node("label"),box=node("input");
      box.type="checkbox";box.value=item.id;box.disabled=!item.count;
      box.checked=false;box.onchange=summarize;
      if(item.count)choices.set(box,item);
      const count=item.count?item.count+" 个 · "+humanBytes(item.bytes):item.protected_count?"全部保留":"无文件";
      label.append(box,node("span",item.label),node("span",count,"muted"));section.append(label);
      if(item.protected_count){
        const preserve="保留 "+item.protected_count+" 个 · "+humanBytes(item.protected_bytes);
        section.append(node("small",preserve+(item.reasons.length?" · "+item.reasons.join("、"):""),"muted"));
      }
      if(item.examples.length){
        const detail=node("details");
        const total=item.count||item.protected_count;
        detail.append(node("summary","查看"+(item.examples.length<total?"部分":"")+(item.count?"可移入文件":"保留文件")+"路径"));
        for(const path of item.examples)detail.append(node("div",path,"muted"));
        section.append(detail);
      }
      options.append(section);
    }
    submit.disabled=false;summarize();
    submit.onclick=async()=>{
      if(working||!dialog.open)return;
      const categories=checked().map(item=>item.id);
      lock(true);message(info,"正在复核文件和任务状态…");
      try{
        const done=await post(plan.task_id,"delete",{token:plan.token,categories,confirm:true});
        const count=done.moved_count;
        await refresh("「"+done.name+"」已移入回收站，"+(count?"一并移入 "+count+" 个文件。":"所有文件均已保留。"));
        dialog.close();
      }catch(error){
        message(info,error.message,true);retry.hidden=false;
      }finally{
        lock(false);submit.disabled=true;
      }
    };
  }
  async function preview(task){
    if(working||task.id===current?.id)return;
    const ticket=++previewTicket;
    $("task-delete-title").textContent="删除任务「"+task.name+"」";
    $("task-delete-description").textContent="";
    submit.disabled=true;submit.textContent="只删除任务";retry.hidden=true;options.replaceChildren();
    retry.onclick=()=>preview(task);
    message(info,"正在检查影像、SPICE、DEM 和处理文件的归属…");
    if(!dialog.open)dialog.showModal();
    try{
      const plan=await post(task.id,"delete-preview",{});
      if(ticket!==previewTicket||!dialog.open)return;
      draw(plan);
    }catch(error){
      if(ticket!==previewTicket||!dialog.open)return;
      message(info,error.message,true);retry.hidden=false;
    }
  }
  async function restore(item){
    if(working)return;
    lock(true);message(binStatus,"正在还原…");
    try{
      const done=await post(item.task_id,"restore-deleted",{confirm:true});
      const result=done.restored_count?"，还原 "+done.restored_count+" 个文件，使用前请重新检查文件状态。":
        done.purged_count?"，此前永久清除的文件无法还原。":"。";
      await refresh("已还原任务「"+done.name+"」"+result,true);trash.close();
    }catch(error){message(binStatus,error.message,true);}
    finally{lock(false);}
  }
  function confirmPurge(item){
    $("task-purge-message").textContent="将永久清除「"+item.name+"」（编号 "+item.task_id.slice(0,8)+"）在回收站中的 "+item.moved_count+
      " 个文件（"+humanBytes(item.moved_bytes)+"）。此操作无法撤销。任务记录仍可还原。";
    purge.showModal();
    $("task-purge-submit").onclick=async()=>{
      if(working)return;
      lock(true);
      try{
        const done=await post(item.task_id,"purge-deleted",{confirm:true,deleted_at:item.deleted_at});
        purge.close();
        await historyList("已永久清除 "+done.purged_count+" 个文件 · "+humanBytes(done.purged_bytes));
      }catch(error){purge.close();message(binStatus,error.message,true);}
      finally{lock(false);}
    };
  }
  async function historyList(feedback=""){
    const ticket=++binTicket;
    bin.replaceChildren();message(binStatus,"正在读取回收站…");
    try{
      const items=await api("deleted-tasks");
      if(ticket!==binTicket||!trash.open)return;
      message(binStatus,feedback||(!items.length?"回收站是空的。":""));
      for(const item of items){
        const section=node("section"),label=node("div"),actions=node("div",undefined,"task-actions");
        const when=new Date(item.deleted_at).toLocaleString("zh-CN");
        const files=item.moved_count?item.moved_count+" 个文件 · "+humanBytes(item.moved_bytes):
          item.purged_count?"已永久清除 "+item.purged_count+" 个文件":"仅任务记录";
        label.append(node("strong",item.name),node("small","　编号 "+item.task_id.slice(0,8),"muted"),node("div",when+" · "+files,"muted"));
        if(item.state&&item.state!=="ready"){
          label.append(node("div",item.state==="purging"?"清除中断，可继续清除或还原剩余文件。":"文件移动中断，请先还原任务。","warning"));
        }
        if(item.can_purge&&item.moved_count){
          const erase=node("button","永久清除文件…","task-purge task-danger");
          erase.onclick=()=>confirmPurge(item);actions.append(erase);
        }
        const undo=node("button","还原任务","task-restore");undo.onclick=()=>restore(item);
        actions.append(undo);section.append(label,actions);bin.append(section);
      }
    }catch(error){message(binStatus,error.message,true);}
  }
  $("task-trash-open").onclick=()=>{trash.showModal();historyList();};
  return {row};
})();
