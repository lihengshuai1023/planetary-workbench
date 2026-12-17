// 仅在临时服务上测试。每次 checkpoint 都由 Python 核实任务状态、原文件及回收站文件内容。
(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const q=selector=>document.querySelector(selector);
  const row=()=>Array.from(document.querySelectorAll("#tasks .task-row"))
    .find(item=>item.querySelector(".task-open").title===fixture.name);
  const choice=name=>q('#task-delete-options input[value="'+name+'"]');
  const restore=()=>q("#task-trash-list .task-restore");
  const purge=()=>q("#task-trash-list .task-purge");
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const check=(value,message)=>{if(!value)throw new Error(message);};
  const ready=button=>button&&button.getClientRects().length&&!button.disabled&&!button.closest("[inert]");
  function click(button){
    check(ready(button),"操作不可用 "+(button?.id||button?.className));
    button.click();
  }
  async function until(test,stage){
    state.stage=stage;
    for(let i=0;i<140;i++){
      if(test())return;
      await wait(65);
    }
    throw new Error(stage);
  }
  async function checkpoint(name){
    await wait(240);
    state.capture=name;
    await until(()=>!state.capture,"核对磁盘和界面 "+name);
  }
  async function preview(context=false){
    await until(()=>ready(row()?.querySelector(".task-remove")),"等待任务行");
    if(context){
      const button=row().querySelector(".task-open"),box=button.getBoundingClientRect();
      button.dispatchEvent(new MouseEvent("contextmenu",{button:2,bubbles:true,cancelable:true,
        clientX:box.left+20,clientY:box.top+20}));
      await until(()=>$("task-menu").open,"右键显示任务菜单");
      click($("task-menu-delete"));
    }else click(row().querySelector(".task-remove"));
    await until(()=>$("task-delete").open&&ready($("task-delete-submit")),"载入可删除分类");
    check($("task-delete-description").textContent.includes("编号 ")&&$("task-delete-description").textContent.includes("版本 "),"缺少同名任务的识别信息");
    check(choice("dem")?.disabled,"没有参考地形的任务应显示禁用的 DEM 选项");
    check(ready(choice("downloads"))&&ready(choice("spice")),"缺少下载影像或核文件分类");
    check(!q("#task-delete-options input:checked"),"初次打开不应预选任何数据");
    check(choice("local")?.disabled,"本地导入原件必须受保护");
    check(choice("spice").closest("section").textContent.includes("其他任务"),"未说明共享核文件受保护");
  }
  async function remove(){
    click($("task-delete-submit"));
    await until(()=>!$("task-delete").open&&!row()&&ready($("task-trash-open")),"移除任务后刷新列表");
    check(!$("task-feedback").hidden&&$("task-feedback").textContent.trim(),"缺少删除结果反馈");
    click($("task-trash-open"));
    await until(()=>$("task-trash").open&&ready(restore())&&$("task-trash-list").textContent.includes(fixture.name),
      "在回收站中找到已删除任务");
  }
  async function recover(){
    click(restore());
    await until(()=>row()&&(!$("task-trash").open||!restore()),"还原后重新显示任务");
    if($("task-trash").open)click(q('[data-close="task-trash"]'));
  }
  try{
    await checkpoint("task-home");
    await preview(true);
    click(choice("downloads"));
    click(choice("spice"));
    check($("task-delete-info").textContent.includes("3 个文件"),"分类汇总中应只计入可移动文件");
    await checkpoint("task-options");
    click(q('[data-close="task-delete"]'));
    check(!!row(),"取消后任务应仍在列表中");
    await preview();
    await remove();
    check(!ready(purge()),"只删除任务时不应允许清除文件");
    await checkpoint("task-default");
    await recover();
    await preview();
    click(choice("downloads"));
    click(choice("spice"));
    await remove();
    await until(()=>ready(purge()),"分类移入后显示清除入口");
    await checkpoint("task-moved");
    await recover();
    await checkpoint("task-restored");
    await preview();
    click(choice("downloads"));
    await remove();
    await until(()=>ready(purge()),"只对本次移入的下载文件清空");
    click(purge());
    await until(()=>$("task-purge").open,"永久清除需二次确认");
    click(q('[data-close="task-purge"]'));
    check(!$("task-purge").open&&ready(purge()),"取消清除后应回到任务回收站");
    click(purge());
    await checkpoint("task-confirm");
    click($("task-purge-submit"));
    await until(()=>!$("task-purge").open&&ready(restore())&&!ready(purge()),"清除后仅保留任务恢复入口");
    await checkpoint("task-purged");
    click(q('[data-close="task-trash"]'));
    click(q("#tasks .task-open"));
    await until(()=>q("#tasks .task-open[aria-current]")&&ready($("switch-task")),"打开保留的任务");
    click($("switch-task"));
    check(q("#tasks .task-remove")?.disabled,"切换任务时不能删除正在编辑的任务");
    click(q('[data-close="task-picker"]'));
    state.ok=true;
  }catch(error){
    state.error=[String(error),error.stack,...["task-delete-info","task-feedback","task-trash-status","status"]
      .map(id=>$(id)?.textContent)].join(" / ");
  }finally{state.done=true;}
})();void 0;
