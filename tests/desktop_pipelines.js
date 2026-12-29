// 在临时工作台中直接走流程的预览、保存、执行和登记路线。命令为测试目录内的假 crop。
(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const el=id=>$("pipeline-"+id),q=selector=>document.querySelector(selector);
  const rows=()=>document.querySelectorAll("#pipeline-input-list [data-id]");
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  const visible=element=>element?.getClientRects().length>0;
  const ready=id=>visible(el(id))&&!el(id).disabled&&!el(id).closest("[inert]");
  const templateAction=id=>ready("manage")&&!el(id).hidden&&el("actions").contains(el(id));
  const click=id=>{
    if(el("actions").contains(el(id))&&el("actions").hidden)click("manage");
    check(ready(id),"不可点击 "+id);el(id).click();
  };
  const removeCurrent=()=>q('#pipeline-steps [aria-pressed=true]').closest(".pipeline-step").querySelector(".pipeline-unlink").click();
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
  function answer(yes,action){
    let question="";
    const old=window.confirm;
    window.confirm=text=>{question=text;return yes;};
    try{action();}finally{window.confirm=old;}
    return question;
  }
  async function checkDraft(){
    const engine=key=>q('#cmd-engine [data-engine="'+key+'"]').click();
    const crop=async()=>{
      q('#cmd-list [data-command="crop"]').click();
      await until(()=>$("cmd-param-SAMPLE")&&$("cmd-add-step"),"命令库调参后加入流程");
    };
    await crop();
    $("cmd-param-SAMPLE").value="7";
    $("cmd-add-step").click();
    await until(()=>templateAction("discard")&&el("param-SAMPLE")?.value==="7","首步参数与草稿");
    check(el("actions").hidden&&!visible(el("discard")),"丢弃草稿不应常驻工具栏");
    click("manage");check(visible(el("discard"))&&!el("discard").disabled&&el("manage").getAttribute("aria-expanded")==="true","模板操作打不开");
    await capture("pipeline-actions");
    el("discard").focus();
    el("discard").dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",bubbles:true,cancelable:true}));
    check(el("actions").hidden&&document.activeElement===el("manage"),"关闭模板操作后焦点丢失");
    edit("title","临时裁剪");
    engine("ISIS");engine("workflow");
    await until(()=>ready("title")&&el("title").value==="临时裁剪","返回流程应优先显示草稿");
    check(el("param-SAMPLE").value==="7"&&el("delete").hidden,"未保存草稿的操作");
    check(!q("#pipeline-list .pipeline-clear")&&!visible(q(".pf-search input")),"重复丢弃入口或参数查找未收起");
    q(".pf-search button").click();
    check(visible(q(".pf-search input")),"参数查找无法展开");
    $("cmd-reference").querySelector("summary").click();
    q('#cmd-list [data-command="gdal_mosaic"]').click();
    await until(()=>$("cmd-edit-pipeline"),"内置说明与自定义流程编辑入口");
    $("cmd-edit-pipeline").click();
    check(templateAction("discard")&&el("param-SAMPLE").value==="7","内置说明页返回原流程");
    engine("ISIS");await crop();$("cmd-add-step").click();
    await until(()=>el("steps").children.length===2&&el("param-FROM")?.value==="step:0","追加命令自动串接");
    await capture("pipeline-draft");
    const removeFirst=()=>q("#pipeline-steps .pipeline-unlink").click();
    const warning=answer(false,removeFirst);
    check(warning.includes("FROM")&&el("steps").children.length===2,"取消移除应保留依赖");
    answer(true,removeFirst);
    check(el("steps").children.length===1&&!el("param-FROM").value,"移除上游后禁止静默改接");
    click("undo-remove");
    check(el("steps").children.length===2&&el("param-FROM").value==="step:0","撤销应恢复下游输入");
    el("steps").querySelector("[aria-pressed]").click();
    check(el("param-SAMPLE").value==="7"&&!ready("undo-remove"),"撤销应恢复原参数且不能重复撤销");
    answer(true,removeFirst);
    removeCurrent();
    check(!ready("save")&&!ready("preview")&&templateAction("discard"),"清空步骤后仍应能丢弃草稿");
    answer(false,()=>click("discard"));
    check(el("title").value==="临时裁剪","取消丢弃应保留草稿");
    answer(true,()=>click("discard"));
    check(!hasDraft()&&!el("title").value&&!q("#pipeline-list .pipeline-entry")&&!ready("undo-remove"),"编辑器丢弃草稿");
  }
  try{
    await openTask(fixture.task);
    q('[data-section="commands-panel"]').click();
    await until(()=>q('#cmd-list [data-command="crop"]'),"等待临时命令库");
    await checkDraft();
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
    el("steps").querySelector("[aria-pressed]").click();
    click("save");
    await until(()=>ready("save")&&el("note").classList.contains("error"),"错误定位到第 2 步");
    check(el("heading").textContent.includes("第 2 步")&&document.activeElement===el("param-SAMPLE"),
      "应直接定位到错误的参数 · "+el("note").textContent+" · "+document.activeElement.id);
    edit("param-SAMPLE","4");
    const original=api;
    let finish;
    try{
      api=async(path,...rest)=>{
        const result=await original(path,...rest);
        if(path.endsWith("/pipelines/save"))await new Promise(resolve=>{finish=resolve;});
        return result;
      };
      click("save");
      q('[data-section="study-panel"]').click();
      await until(()=>finish,"离开编辑器后收到保存结果");finish();
      await until(()=>!hasDraft(),"隐藏的编辑器未接收流程保存回执");
    }finally{api=original;}
    q('[data-section="commands-panel"]').click();
    await until(()=>ready("import-open")&&el("list").textContent.includes(fixture.title),"保存可复用流程");
    check(el("list").children.length===1&&templateAction("copy"),"保存后出现重复草稿或未取得模板编号");
    check(!hasDraft(),"流程已保存仍提示未保存");
    removeCurrent();
    check(el("steps").children.length===1&&el("discard").textContent==="放弃更改","编辑已保存模板");
    click("undo-remove");
    check(!hasDraft()&&el("steps").children.length===2,"撤销移除后应恢复已保存状态");
    removeCurrent();
    answer(true,()=>click("discard"));
    await until(()=>templateAction("copy")&&el("steps").children.length===2&&!hasDraft(),"放弃更改恢复原模板");
    click("copy");edit("title","待删除副本");click("save");
    await until(()=>templateAction("copy")&&!hasDraft()&&el("list").children.length===2,"另存模板");
    click("new");edit("title","保留此草稿");
    const removeCopy=()=>[...el("list").children].find(b=>b.textContent.includes("待删除副本")).querySelector(".pipeline-clear").click();
    check(answer(false,removeCopy).includes("所有任务")&&el("list").children.length===3,"跨任务删除应提示并允许取消");
    answer(true,removeCopy);
    await until(()=>templateAction("discard")&&el("list").children.length===2,"只删除指定的模板");
    check(el("title").value==="保留此草稿"&&hasDraft(),"删除别的模板不影响当前草稿");
    answer(true,()=>click("discard"));
    el("list").querySelector(".pipeline-open").click();
    await until(()=>templateAction("copy")&&el("title").value===fixture.title,"重开保留的模板");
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
    await until(()=>document.querySelectorAll("#cmd-history [data-locate-input]").length===2&&
      !q("#cmd-history .cmd-output button:disabled"),"两景末步成果独立完成自动登记");
    const register=Array.from(document.querySelectorAll("#cmd-history button"))
      .filter(b=>b.textContent==="登记到本地输入");
    const finals=Array.from(document.querySelectorAll("#cmd-history .cmd-final"));
    check(finals.length===2&&finals.every(label=>label.closest(".cmd-output").querySelector("[data-locate-input]")),
      "每景末步成果应自动登记并可在本地输入查看");
    check(register.length===2&&register.every(b=>b.closest(".cmd-output").textContent.includes("中间成果")),
      "只有中间文件需要手动登记");
    await capture("pipeline-history");
    register[0].click();
    await until(()=>$("cmd-message").textContent.includes("已登记")&&document.querySelectorAll("#cmd-history [data-locate-input]").length===3,
      "手动登记中间成果后应直接查看");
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
    await until(()=>document.querySelectorAll("#cmd-history .cmd-tag.succeeded").length===2&&
      !q("#cmd-history .cmd-output button:disabled"),"逐景后合并为一组执行");
    check(document.querySelectorAll("#cmd-history .cmd-final").length===3,"整组应只产出一个末步成果");
    $("cmd-browse").click();
    const confirmOld=window.confirm;
    window.confirm=()=>true;
    try{el("list").lastElementChild.querySelector(".pipeline-open").click();}finally{window.confirm=confirmOld;}
    await until(()=>ready("import-open")&&!rows().length&&el("title").value===fixture.title,"重开已保存的模板");
    click("import-open");edit("path",fixture.folder);
    click("import-run");
    await until(()=>document.querySelectorAll("#cmd-history .cmd-tag.succeeded").length===3&&
      !q("#cmd-history .cmd-output button:disabled"),"导入后自动检查、逐景执行");
    check(!hasDraft(),"自动运行不应修改已保存模板");
    $("cmd-browse").click();
    click("new");
    q('#cmd-engine [data-engine="ISIS"]').click();
    q('#cmd-list [data-command="crop"]').click();
    await until(()=>$("cmd-param-FROM")&&$("cmd-add-step"),"从命令选择输入");
    $("cmd-param-FROM").click();
    q("#cmd-picker-list input").click();
    $("cmd-picker-apply").click();
    $("cmd-add-step").click();
    check(rows().length===1&&el("param-FROM").value==="each","第一步应带入命令页选中的影像");
    answer(true,()=>click("discard"));
    check(!rows().length&&!hasDraft(),"丢弃草稿后不应沿用本批输入");
    el("list").querySelector(".pipeline-open").click();
    await until(()=>templateAction("copy")&&el("steps").children.length===2,"重新打开模板");
    click("copy");click("save");
    await until(()=>templateAction("delete")&&el("list").children.length===2,"保存待删除的模板副本");
    answer(true,removeCurrent);
    check(answer(false,()=>click("delete")).includes("未保存")&&hasDraft(),"删除修改中的模板应提示未保存更改");
    answer(true,()=>click("delete"));
    await until(()=>ready("new")&&el("list").children.length===1&&!hasDraft(),"删除当前模板");
    check(!ready("undo-remove")&&!el("steps").children.length&&!el("title").value,"删除模板后清除编辑状态");
    $("cmd-runs").click();
    await until(()=>visible(q("#cmd-history .cmd-output [data-locate-input]")),"直接查看已登记的末步图像");
    const view=q("#cmd-history .cmd-output [data-locate-input]"),path=view.closest(".cmd-output").querySelector("span").title;
    view.click();
    await until(()=>!$("input-panel").hidden&&products.length===1&&products[0].path===path,
      "按本次运行与文件定位已登记的流程影像");
    check(!products[0].selected&&!catalogPage.selected,"直接查看不改变本地勾选");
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
