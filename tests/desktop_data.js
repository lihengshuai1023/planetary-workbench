(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function until(check,detail){
    for(let n=0;n<160;n++){if(check())return;await wait(50);}
    throw Error(detail+" "+$("dc-progress").textContent+" "+$("status").textContent+" "+$("aux-status").textContent);
  }
  async function capture(id){
    if(!fixture.snapshots)return;
    await wait(230);state.capture=id;await until(()=>!state.capture,"等待截图");
  }
  const click=id=>$(id).click();
  const q=s=>document.querySelector(s);
  const ready=()=>!$("dc-refresh").disabled;
  async function fillMissing(){
    const current=()=>q("#aux-sources .dc-source p")?.textContent;
    const status=()=>$("aux-status").textContent;
    const apply=$("aux-apply"),fill=$("aux-fill");
    const enabled=b=>ready()&&!b.hidden&&!b.disabled;
    const sourceButton=text=>[...document.querySelectorAll("#aux-sources button")].find(b=>b.textContent===text);
    const previous=window.confirm;
    try{
      // 先恢复未补齐的目录，取消登记临时数据源，保留此前的核验与清理测试。
      q("[data-dc=aux]").click();
      await until(()=>ready()&&sourceButton("切回上个目录")&&status().includes("已核验"),"缺少原目录");
      window.confirm=()=>true;
      sourceButton("切回上个目录").click();
      await until(()=>ready()&&current()===fixture.original,"未切回原辅助目录");
      sourceButton("取消登记").click();
      await until(()=>ready()&&!sourceButton("取消登记"),"仍在复用外部目录");
      click("aux-check");
      await until(()=>enabled(fill)&&fill.textContent==="联网补齐缺项","本地缺项缺少联网补齐入口");
      if(!apply.hidden||$("aux-online").checked)throw Error("本地缺项时不应直接下载");
      fill.click();
      await until(()=>enabled(apply)&&apply.textContent==="补齐可下载项","部分缺项应能仅缓存");
      if(!$("aux-online").checked||!enabled(fill)||!status().includes("可补齐 1 个"))
        throw Error("在线计划未正确区分可下载项及缺项");
      await capture("aux-partial");
      async function confirmPlan(explanation){
        let question="";
        window.confirm=text=>{question=text;return false;};
        apply.click();
        if(!question.includes(explanation)||!enabled(apply))throw Error("确认弹窗缺少影响说明，或取消后计划被清空");
        const state=await api("tasks/"+fixture.task+"/auxiliary");
        if(state.status!=="ready"||current()!==fixture.original)throw Error("取消确认后不应开始下载或切换目录");
        window.confirm=()=>true;
        apply.click();
      }
      await confirmPlan("仅缓存");
      await until(()=>enabled(fill)&&status().includes("已缓存 1 个文件"),"部分补齐未显示重新联网检查");
      if(!apply.hidden||current()!==fixture.original||!status().includes("未切换辅助目录"))
        throw Error("缺项残留时不能启用不完整的目录");
      fill.click();
      await until(()=>enabled(apply)&&apply.textContent==="下载补齐并启用","重新检查未生成完整计划");
      if(!fill.hidden||!status().includes("可补齐 "+(fixture.missing-1)+" 个"))
        throw Error("复查应复用刚才缓存的文件");
      await capture("aux-online");
      await confirmPlan("切换全工作台");
      await until(()=>ready()&&status().includes("已核验并启用")&&current()!==fixture.original,"补齐后没有启用新目录");
      if(!apply.hidden||!fill.hidden)throw Error("已成功启用的计划仍允许重复提交");
    }finally{window.confirm=previous;}
  }
  try{
    await openTask(fixture.task);
    q("[data-section=data-center]").click();
    await until(()=>q("#aux-sources .dc-source"),"未识别来源");
    $("aux-root").value=fixture.root;click("aux-add");
    await until(()=>ready()&&$("aux-sources").textContent.includes("新数据"),"登记失败");
    $("aux-stage").value="calibrate";click("aux-check");
    await until(()=>ready()&&!$("aux-apply").hidden,"定标计划");
    await capture("aux");
    // 模拟检查后到确认前变更输入范围，不能继续使用之前的计划。
    $("aux-stage").value="camera";click("aux-apply");
    if(!$("aux-job").hidden||!$("dc-progress").textContent.includes("输入已更改"))
      throw Error("检查后更改输入未提示重新检查");
    $("aux-stage").value="calibrate";click("aux-check");
    await until(()=>ready()&&!$("aux-apply").hidden,"重新核对定标计划");
    const old=window.confirm;window.confirm=()=>true;
    click("aux-apply");
    await until(()=>ready()&&$("aux-status").textContent.includes("已核验"),"未启用辅助数据");
    window.confirm=old;
    q("[data-dc=files]").click();
    await until(()=>ready()&&q("#dc-rows input"),"索引未更新");
    await capture("files");
    $("dc-q").value="M013142801";$("dc-filter").requestSubmit();
    await until(()=>ready()&&$("dc-rows").textContent.includes("M013142801SE.cub"),"筛选失败");
    click("dc-all");click("dc-lock");
    await until(()=>ready()&&$("dc-rows").textContent.includes("手动锁定"),"锁定失败");
    click("dc-preview");
    await until(()=>$("dc-dialog").open,"受保护数据预览");
    if(!$("dc-confirm").disabled)throw Error("受保护数据允许清理");
    click("dc-cancel");
    q("[data-dc=space]").click();
    await until(()=>ready()&&!!q("#dc-advice input"),"回收建议");
    click("dc-duplicates");await until(()=>ready()&&$("dc-groups").textContent.includes("1 组"),"重复检查");
    click("dc-pick");await capture("space");click("dc-review");
    await until(()=>$("dc-dialog").open&&!$("dc-confirm").disabled,"缓存预览");
    await capture("preview");click("dc-confirm");
    await until(()=>ready()&&$("dc-impact").textContent.includes("清理 1 项")&&q("#dc-log button"),"未写清理记录");
    click("dc-cancel");q("#dc-log button").click();
    await until(()=>$("dc-dialog").open&&$("dc-targets").textContent.includes("已清理"),"历史详情");
    q("#dc-dialog [data-close]").click();
    await until(()=>ready()&&!$("dc-scratch").hidden&&q("#dc-leftovers input"),"遗留的副本");
    if(q("#dc-leftovers input").checked||!$("dc-leftover-review").disabled)throw Error("不应默认勾选遗留的临时文件");
    click("dc-leftover-pick");
    $("dc-scratch").scrollIntoView({block:"center"});
    await capture("scratch");
    click("dc-leftover-review");
    await until(()=>$("dc-dialog").open&&!$("dc-confirm").disabled,"核对临时文件");
    if(!$("dc-targets").textContent.includes("保留作业")||!$("dc-targets").textContent.includes("input-001.cub"))
      throw Error("临时文件明细");
    click("dc-confirm");
    await until(()=>ready()&&$("dc-scratch").hidden&&$("dc-impact").textContent.includes("清理 1 项"),"清理遗留副本");
    click("dc-cancel");
    await fillMissing();
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  state.done=true;
})();
