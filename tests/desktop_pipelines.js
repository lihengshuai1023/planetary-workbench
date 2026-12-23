// 在临时工作台中直接走流程的预览、保存、执行和登记路线。命令为测试目录内的假 crop。
(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const el=id=>$("pipeline-"+id),q=selector=>document.querySelector(selector);
  const rows=()=>document.querySelectorAll("#pipeline-input-list [data-id]");
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  const visible=element=>element?.getClientRects().length>0;
  const ready=id=>visible(el(id))&&!el(id).disabled&&!el(id).closest("[inert]");
  const click=id=>{check(ready(id),"不可点击 "+id);el(id).click();};
  function edit(id,value){
    const field=el(id);
    check(field&&!field.disabled,"无法填写 "+id);
    field.value=value;
    field.dispatchEvent(new Event("input",{bubbles:true}));
    field.dispatchEvent(new Event("change",{bubbles:true}));
  }
  async function until(test,stage){
    state.stage=stage;
    for(let i=0;i<150;i++){
      if(test())return;
      const failed=q("#cmd-history .cmd-tag.failed");
      if(failed)throw Error(failed.closest("article").textContent);
      await delay(65);
    }
    throw Error(stage);
  }
  async function capture(name){
    for(const panel of [$("cmd-right"),el("inputs"),el("bar"),$("cmd-history"),$("pg-dialog"),$("pg-chain"),$("pg-editor"),$("pg-add")]){
      if(visible(panel))check(panel.scrollWidth<=panel.clientWidth+1,name+" 横向溢出 "+panel.id);
    }
    if(!fixture.snapshots)return;
    await delay(250);
    state.capture=name;await until(()=>!state.capture,"等待截图 "+name);
  }
  async function addCrop(output,sample){
    edit("search","crop");
    await until(()=>ready("add")&&Array.from(el("command").options).some(item=>item.value==="crop"),"选择 crop");
    if(el("command").value!=="crop")edit("command","crop");
    const old=el("param-TO");
    click("add");
    await until(()=>el("param-TO")&&el("param-TO")!==old,"添加 crop 并载入参数");
    edit("param-TO",output);
    edit("param-SAMPLE",sample);
  }
  try{
    await openTask(fixture.task);
    q('[data-section="commands-panel"]').click();
    await until(()=>q('#cmd-list [data-command="crop"]'),"等待临时命令库");
    q('#cmd-engine [data-engine="workflow"]').click();
    await until(()=>ready("new"),"进入流程");
    click("new");
    await until(()=>ready("title"),"新建流程");
    edit("title",fixture.title);
    await addCrop("first.cub","2");
    await addCrop("result.cub","4");
    await capture("pipeline-editor");
    click("graph");
    const pg=k=>$("pg-"+k),at=(i,sel=".pg-select")=>q('#pg-nodes [data-position="'+i+'"] '+sel);
    await until(()=>pg("dialog").open&&pg("wires").children.length===2,"打开流程图和逐景连线");
    check(at(0).textContent.includes("逐景")&&at(1).textContent.includes("crop"),"流程图步骤摘要");
    await capture("pipeline-graph");
    click("up");
    check(pg("note").textContent.includes("依赖"),"阻止依赖逆序");
    at(-1,".pg-link").click();at(1,".pg-link").click();
    check(pg("channel")?.value==="0","原始输入连接");
    pg("apply").click();
    check(el("param-FROM").value==="each","将第二步改接原片");
    click("up");
    check(el("param-TO").value==="result.cub"&&el("heading").textContent.includes("第 1 步"),"重排图中命令");
    pg("undo").click();
    check(el("param-TO").value==="result.cub"&&el("heading").textContent.includes("第 2 步"),"撤销重排");
    pg("undo").click();
    check(el("param-FROM").value==="step:0","撤销连接");
    pg("redo").click();
    check(el("param-FROM").value==="each","重做连接");
    at(0,".pg-link").click();at(1,".pg-link").click();
    check(pg("channel").textContent.includes("first.cub"),"图中提供前步成果");
    await capture("pipeline-rewire");
    pg("apply").click();
    check(el("param-FROM").value==="step:0","恢复原流程来源");
    pg("done").click();
    check(!pg("dialog").open&&el("editor").contains(el("param-TO")),"编辑器未恢复");
    click("graph");at(0).click();edit("param-TO","aborted.cub");pg("cancel").click();
    check(el("param-TO").value==="result.cub","放弃图中更改应恢复选择");
    check(hasDraft(),"未保存流程应在切换任务和退出时提示");
    q('[data-section="study-panel"]').click();
    q('[data-section="commands-panel"]').click();
    await until(()=>ready("param-SAMPLE")&&el("param-SAMPLE").value==="4","离开后找回未保存的流程步骤和参数");
    edit("param-SAMPLE","2.5");
    el("steps").firstElementChild.click();
    click("save");
    await until(()=>ready("save")&&el("note").classList.contains("error"),"错误定位到第 2 步");
    check(el("heading").textContent.includes("第 2 步")&&document.activeElement===el("param-SAMPLE"),
      "应直接定位到错误的参数 · "+el("note").textContent+" · "+document.activeElement.id);
    edit("param-SAMPLE","4");
    click("save");
    await until(()=>ready("import-open")&&el("list").textContent.includes(fixture.title),"保存可复用流程");
    check(!hasDraft(),"流程已保存仍提示未保存");
    click("import-open");edit("path",fixture.folder);
    await capture("pipeline-import");
    click("import");
    await until(()=>rows().length===2&&ready("preview"),"导入两景");
    check(rows()[0].textContent.includes("A.cub"),"目录输入顺序异常");
    click("import-open");edit("path",fixture.folder);
    check(!ready("import-run"),"不应静默混合此前输入和本次自动运行");
    click("import-open");
    click("choose");
    check(!ready("preview")&&!ready("start"),"待选输入未确认，不应检查或执行");
    await capture("pipeline-choose");
    click("picker-conditions");
    $("ip-extension").value="cub";$("ip-extension").dispatchEvent(new Event("change",{bubbles:true}));
    $("ip-operation").value="replace";
    await until(()=>!$("ip-apply").disabled&&$("ip-count").textContent.includes("匹配 2 景"),"按格式匹配流程输入");
    $("ip-apply").click();
    await until(()=>!$("image-picker"),"选中全部匹配的流程输入");
    const choices=el("picker-list").querySelectorAll("input:checked");
    check(choices.length===2,"换选时未保留已导入文件");
    choices[1].click();click("picker-apply");check(rows().length===1,"勾选调整未生效");
    click("choose");el("picker-list").querySelector("input:not(:checked)").click();click("picker-apply");
    click("preview");
    await until(()=>ready("start"),"核对文件和参数");
    rows()[1].querySelector("button").click();
    check(!ready("start")&&rows()[0].textContent.includes("B.cub"),"调整顺序后应重新核对");
    click("preview");
    await until(()=>ready("start"),"按新顺序核对");
    await capture("pipeline-preview");
    if(fixture.queue){
      click("queue");
      await until(()=>$("cq-val-priority"),"选择队列优先级");
      $("cq-ok").click();
      await until(()=>$("cq-title").textContent==="已加入计算队列","确认排队");
      $("cq-ok").click();
      await until(()=>q(".cq-row [data-act=start]"),"流程待启动");
      q(".cq-row [data-act=start]").click();$("cq-ok").click();
      await until(()=>q(".cq-row [data-state=succeeded]"),"等待排队流程完成");
      q(".cq-row [data-act=open]").click();
    }else click("start");
    await until(()=>visible(q("#cmd-history .cmd-tag.succeeded")),"运行两景共四步");
    check($("cmd-history").textContent.includes(fixture.title),"运行记录缺少流程名称");
    const register=Array.from(document.querySelectorAll("#cmd-history button"))
      .filter(b=>b.textContent==="登记到本地输入");
    check(register.length===4,"中间文件或最终成果缺少登记入口");
    check(document.querySelectorAll("#cmd-history .cmd-final").length===2,"未分别标记每景的末步成果");
    await capture("pipeline-history");
    register[3].click();
    await until(()=>$("cmd-message").textContent.includes("已登记"),"登记产物");
    const reuse=Array.from(document.querySelectorAll("#cmd-history button")).find(b=>b.textContent==="复用流程");
    check(reuse&&!reuse.disabled,"运行记录缺少复用入口");
    reuse.click();
    await until(()=>ready("preview")&&el("steps").textContent.includes("crop"),"从历史记录复用流程");
    check(rows().length===2&&rows()[0].textContent.includes("B.cub")&&!ready("start"),
      "复用流程应保留输入顺序并重新预览");
    edit("search","automos");click("add");
    await until(()=>ready("param-FROMLIST"),"添加整组命令");
    check(el("param-FROMLIST").value==="group:1","整组输入未连接逐景输出");
    edit("param-TO","combined.cub");
    click("graph");
    check(pg("stats").textContent.includes("5 次")&&at(2).textContent.includes("汇总"),"展开步数或分组阶段错误");
    await capture("pipeline-group-graph");pg("done").click();
    click("preview");
    await until(()=>ready("start"),"检查两景汇总");
    check(el("review").querySelectorAll("details").length===5,"整组步骤不应重复执行");
    click("start");
    await until(()=>document.querySelectorAll("#cmd-history .cmd-tag.succeeded").length===2,"逐景后合并为一组执行");
    check(document.querySelectorAll("#cmd-history .cmd-final").length===3,"整组应只产出一个末步成果");
    $("cmd-browse").click();
    const confirmOld=window.confirm;
    window.confirm=()=>true;
    try{el("list").lastElementChild.click();}finally{window.confirm=confirmOld;}
    await until(()=>ready("import-open")&&!rows().length&&el("title").value===fixture.title,"重开已保存的模板");
    click("import-open");edit("path",fixture.folder);
    click("import-run");
    await until(()=>document.querySelectorAll("#cmd-history .cmd-tag.succeeded").length===3,"导入后自动检查、逐景执行");
    check(!hasDraft(),"自动运行不应修改已保存模板");
    state.ok=true;
  }catch(error){
    state.error=[String(error),error.stack,$("cmd-message").textContent,el("input-message")?.textContent,
      $("cmd-right").innerText.slice(-600),$("status").textContent].join(" / ");
  }finally{
    // 复用后的未保存副本只在本次临时服务里使用，避免自动退出等待人工确认。
    window.commandsUI.unsaved=()=>false;
    state.done=true;
  }
})();void 0;
