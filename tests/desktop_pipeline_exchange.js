// 离线桌面测试。目录、命令、附件和输入均由 desktop_pipelines.py 在临时目录生成。
(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const q=sel=>document.querySelector(sel),all=sel=>Array.from(document.querySelectorAll(sel));
  const path=name=>fixture.directory+"/"+name;
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const ready=x=>x?.getClientRects().length&&!x.disabled&&!x.closest("[inert]");
  function click(id){
    if(id==="pwf-export"&&$("pipeline-actions").hidden)click("pipeline-manage");
    const b=id.startsWith("#")?q(id):$(id);
    check(ready(b),"按钮不可用 "+id);b.click();
  }
  function edit(id,value){
    const e=$(id);check(ready(e),"不可填写 "+id);
    e.value=value;check(e.value===value,"选项不存在 "+value);
    for(const type of ["input","change"])e.dispatchEvent(new Event(type,{bubbles:true}));
  }
  async function until(test,msg){
    state.stage=msg;
    for(let i=0;i<140;i++){
      if(test())return;
      if(q("#pwf-feedback.error:not([hidden]),#cmd-history .cmd-tag.failed"))throw Error(msg);
      await wait(55);
    }
    throw Error(msg);
  }
  async function capture(name){
    for(const id of ["pwf-dialog","pwf-panel","cmd-right","pipeline-bar","pipeline-steps"]){
      const e=$(id);if(e.getClientRects().length)check(e.scrollWidth<=e.clientWidth+1,"布局越界 "+id);
    }
    if(fixture.snapshots){
      await wait(180);state.capture=name;await until(()=>!state.capture,"等待截图");
    }
  }
  async function write(name){
    edit("pwf-directory",fixture.directory);edit("pwf-filename",name);click("pwf-write");
    await until(()=>$("pwf-feedback").textContent.includes("已导出")&&ready($("pwf-close")),"导出 "+name);
    click("pwf-close");
  }
  async function read(name){
    click("pwf-import");edit("pwf-source",path(name));click("pwf-read");
    await until(()=>ready($("pwf-content")),"读取 "+name);
  }
  const ok=()=>ready($("pipeline-preview"))&&!$("pwf-dialog").open;
  const status=i=>all(".ps-status")[i]?.textContent;
  const old=window.confirm;
  try{
    window.confirm=()=>!fixture.inspectPackage;
    await openTask(fixture.task);
    q('[data-section="commands-panel"]').click();
    await until(()=>ready(q('#cmd-list [data-command="crop"]')),"显示测试命令");
    click('#cmd-engine [data-engine="workflow"]');
    const replay=!$("pwf-guide").hidden;
    if(!replay)check(!ready($("pwf-guide"))&&!ready($("pwf-open-package")),"封存入口仍可见");
    if(fixture.inspectPackage){
      if(!replay){
        click("pwf-import");edit("pwf-source",fixture.inspectPackage);click("pwf-read");
        check($("pwf-feedback").textContent.includes("标准流程 JSON"),"封存后不应读取实验包");
        state.ok=true;return;
      }
      click("pwf-import");edit("pwf-source",fixture.inspectPackage);click("pwf-read");
      await until(()=>ready($("pwf-content")),"读取已有流程包");
      click("pwf-tab-draft");
      check(all("#pwf-content [data-step]").length===fixture.nSteps,"步骤不全");
      check($("pwf-dialog").textContent.includes("文件清单已核对"),"未核对文件清单");
      await capture("pwf-inspect");
      const related=q("#pwf-content [data-step] details");
      check(related,"未找到关联片段");
      related.open=true;
      await until(()=>ready(related.querySelector("[data-file]")),"定位关联片段");
      const id=related.closest("[data-step]").dataset.step;
      edit("pwf-draft-filter",id);
      const row=all("#pwf-content [data-step]").find(e=>e.dataset.step===id);
      row.querySelector("button").click();
      if($("pwf-inspect-interface")){
        click("pwf-inspect-interface");
        await until(()=>$("pwf-reference").textContent.includes("interface.json"),"查阅原始接口");
      }
      click("pwf-close");click("pwf-open-package");
      click("pwf-tab-files");check($("pwf-member").options.length===fixture.nFiles,"附件列表缺项");
      edit("pwf-member-filter","manifest.json");check($("pwf-member").value==="manifest.json","附件搜索");
      click("pwf-tab-recipes");
      check(all("#pwf-content [data-file]").length===fixture.nParts,"标准片段数不符");
      await capture("pwf-parts");
      click("#pwf-content [data-file]");await until(ok,"打开片段副本");
      check(all("#pipeline-steps .pipeline-step").length>0&&!ready($("pipeline-start")),"未检查不可直接启动");
      state.ok=true;return;
    }
    click("pwf-builtins");await until(()=>ready(q("[data-template]")),"内置模板");
    check(all("[data-template]").length>=9,"缺少内置模板");
    await capture("pwf-templates");
    click('#pwf-templates [data-template="nac-edr"]');
    await until(()=>ok()&&all("#pipeline-steps .pipeline-step").length===3,"复制未安装命令的模板");
    check(status(0)==="待接入"&&!$("pwf-repair").hidden,"缺命令待接入");
    click("pwf-diagnose");
    await until(()=>ready(q("#pwf-panel .pwf-card")),"检查缺项");
    check($("pwf-panel").textContent.includes("待处理"),"依赖提示缺失");
    click("pwf-close");
    if(replay){click("pwf-guide");await write("AI_GUIDE.md");
    click("pwf-guide");edit("pwf-format","kit");await write("AI.zip");}
    await read("example.json");
    click('#pwf-content [data-file="workflow.pwf.json"]');
    await until(()=>ok()&&$("pipeline-title").value==="逐景处理","标准流程载入");
    edit("pipeline-search","crop");click("pipeline-insert");
    await until(()=>ok()&&all(".ps-one").length===3,"插入中间步骤");
    click("#pipeline-steps .pipeline-step:last-child [aria-pressed]");
    check($("pipeline-param-FROM").value==="step:0","插入后不应改写下游原有连线");
    click("#pipeline-steps .pipeline-step:nth-child(2) .pipeline-unlink");
    click("pwf-export");await write("copy.json");
    click("pwf-export");
    if(!replay){check($("pwf-format").options.length===1&&$("pwf-format").value==="recipe","应仅导出标准流程");click("pwf-close");}
    else{edit("pwf-format","zip");
    edit("pwf-attachment",path("sample.py"));click("pwf-include");
    await write("copy.zip");}
    click("pipeline-import-open");edit("pipeline-path",fixture.folder);click("pipeline-import");
    await until(()=>window.commandsUI.pipelineInputs().length===2&&ok(),"载入两份合成输入");
    click("pwf-variables");click("pwf-add-common");edit("pwf-var-pwf-common-0","OFFSET");edit("pwf-val-pwf-common-0","1");
    edit("pwf-case","B.cub");click("pwf-add-case");edit("pwf-var-pwf-overrides-0","OFFSET");edit("pwf-val-pwf-overrides-0","2");
    edit("pwf-when-1","INDEX == 1");click("pwf-apply-vars");
    click("#pipeline-steps .pipeline-step:first-child [aria-pressed]");
    click('#pipeline-fields .pf-expression:has(#pipeline-param-SAMPLE) button');
    edit("pipeline-param-SAMPLE","${OFFSET+1}");
    click("pipeline-preview");await until(()=>ready($("pipeline-start")),"逐景变量与条件预览");
    check($("pipeline-review").textContent.includes("按条件跳过 1 次")&&
      $("pipeline-review").textContent.includes("SAMPLE=3"),"逐景值或跳过提示不正确");
    click("pwf-export");await write("dynamic.json");
    await read("dynamic.json");click('#pwf-content [data-file="workflow.pwf.json"]');
    await until(()=>ok()&&$("pipeline-param-SAMPLE").value==="${OFFSET+1}","变量导入与编辑");
    await read("example.json");click('#pwf-content [data-file="workflow.pwf.json"]');
    await until(()=>ok()&&$("pipeline-param-SAMPLE").value==="2","重新载入固定参数");
    if(ready($("pipeline-load-selected")))click("pipeline-load-selected");
    if(window.commandsUI.pipelineInputs().length!==2){
      click("pipeline-import-open");edit("pipeline-path",fixture.folder);click("pipeline-import");
      await until(()=>window.commandsUI.pipelineInputs().length===2&&ok(),"重新载入两份合成输入");
    }
    click("#pipeline-steps .pipeline-step:first-child [aria-pressed]");
    edit("pipeline-param-SAMPLE","2.5");
    click("#pipeline-steps .pipeline-step:last-child .ps-one");
    await until(()=>ok()&&$("pipeline-note").classList.contains("error"),"定位上游参数错误");
    check($("ps-mode").value==="picked"&&all("#pipeline-steps input")[1].checked,"定位上游改变了执行目标");
    edit("pipeline-param-SAMPLE","2");
    click("#pipeline-steps .pipeline-step:last-child .ps-one");
    await until(()=>ready($("pipeline-start")),"检查第二步的缺失上游");
    check($("pipeline-review").textContent.includes("需补跑上游"),"未标出额外调用");
    window.confirm=()=>false;click("pipeline-start");window.confirm=()=>true;
    await until(ok,"取消补跑后解锁");
    check(!$("cmd-browser").hidden,"取消补跑仍启动");
    click("#pipeline-steps .pipeline-step:first-child input");
    click("#pipeline-steps .pipeline-step:last-child input");
    check($("ps-mode").value==="picked","未切换勾选模式");
    click("pipeline-preview");await until(()=>ready($("pipeline-start")),"勾选两步");
    check(all("#pipeline-review details").length===4,"勾选范围错误");
    for(const i of [0,1]){
      all(".ps-one")[i].click();
      await until(()=>ready($("pipeline-start")),"单步预览 "+i);
      if(i)check($("pipeline-review").textContent.includes("复用已核验成果"),"未复用第一步");
      else check(all("#pipeline-review details").length===2,"多跑了未勾选步骤");
      await capture("pwf-scope-"+i);
      click("pipeline-start");
      await until(()=>all("#cmd-history .cmd-tag.succeeded").length===i+1,"单步完成 "+i);
      click("cmd-browse");
      check(status(i)?.includes("已完成"),"步骤状态 "+status(i));
    }
    check(status(0).includes("已复用"),"上游状态未更新");
    window.dataCenter.openPipeline();
    await until(()=>ready($("aux-input"))&&$("aux-input").value==="pipeline"&&
      $("aux-hint").textContent.includes("已选 2 景"),"辅助数据仅使用本次流程输入");
    check(!$("aux-online").checked,"流程检查不可自动联网");
    check($("aux-conditions").hidden&&q("#dc-aux [data-go]").textContent==="返回流程编辑","流程返回入口重复或去向错误");
    click("#dc-aux [data-go]");
    await until(()=>ok()&&status(0)?.includes("已复用"),"返回原流程并恢复历史状态");
    if(!replay){
      click("pwf-import");check(!$("pwf-dialog").innerText.includes("AI 编写指南"),"仍可导出指南");
      edit("pwf-source",path("example.zip"));click("pwf-read");await wait(100);
      check($("pwf-feedback").textContent.includes("标准流程 JSON"),"封存后不应读取实验包");
      state.ok=true;return;
    }
    await read("example.zip");
    await capture("pwf-mixed");
    click("pwf-tab-audit");
    await until(()=>ready(q("#pwf-content input[type=checkbox]")),"识别 Python 中的命令");
    click("#pwf-content input[type=checkbox]");click("pwf-extract-steps");
    await until(()=>ok()&&$("pipeline-param-SAMPLE")?.value==="5","从源码生成可编辑命令");
    check(!$("pipeline-param-FROM").value&&!ready($("pipeline-start")),"不得自行绑定或启动");
    click("pwf-open-package");
    await until(()=>ready($("pwf-tab-files")),"回到原流程包");
    click("pwf-tab-files");edit("pwf-member","scripts/sample.py");click("pwf-read-member");
    await until(()=>$("pwf-member-content").textContent.includes("never run"),"仅查看附件");
    edit("pwf-extract-dir",fixture.directory);click("pwf-extract-all");
    await until(()=>$("pwf-feedback").textContent.includes("已提取"),"提取到新目录");
    click("pwf-tab-draft");click('#pwf-content [data-step="s02"] button');
    click("pwf-inspect-source");await until(()=>$("pwf-reference").textContent.includes("never run"),"从步骤查看脚本");
    click("#pwf-panel .pwf-card button");
    check($("cmd-custom-dialog").open&&$("cmd-custom-name").value==="sample"&&
      $("cmd-custom-kind").value==="python"&&$("cmd-custom-program").value.endsWith("/scripts/sample.py"),"外部程序接口登记");
    check(all("#cmd-custom-fields .cmd-custom-row").length===1,"不应把历史配置直接登记为位置参数");
    edit("cmd-custom-python","/usr/bin/python3");
    click("cmd-custom-save");
    await until(()=>ready($("pwf-input-0"))&&q("#pwf-panel select")?.value==="custom_sample","登记后返回原步骤");
    edit("pwf-input-0","FROM");click("pwf-keep");
    click('#pwf-content [data-step="s01"] button');edit("pwf-notes","保留原始参数");click("pwf-keep");
    click("pwf-save-package");await write("revised.zip");
    click("pwf-open-package");click("pwf-select-draft");click("pwf-convert");
    await until(()=>ok()&&$("pipeline-title").value==="混合草稿","生成含登记命令的流程副本");
    check(all(".ps-one").length===2&&$("pipeline-param-SAMPLE").value==="2","转入的步骤不一致");
    click("#pipeline-steps .pipeline-step:last-child [aria-pressed]");
    check($("pipeline-heading").textContent.includes("custom_sample")&&$("pipeline-param-FROM").value==="step:0","自定义命令未正确连接");
    check(window.jointUI.offer({step:"J50",params:{CAMSOLVE:"angles",MAXITS:"25",SIGMA0:"0.000001",TWIST:"yes",UPDATE:"YES"}}),"平差参数交接失败");
    window.jointUI.showOffer(current.id);
    check(!$("cn-pwf").hidden&&$("jnt-pwf").textContent.includes("MAXITS=25")&&
      !$("jnt-pwf").textContent.includes("UPDATE")&&$("jnt-max_iterations").value==="50","平差参数必须单独确认，不能直接应用");
    $("cn-pwf").querySelector("button").click();
    check($("jnt-pwf").hidden&&$("cn-pwf").hidden,"未清除联合平差待核对参数");
    state.ok=true;
  }catch(e){
    state.error=[String(e),e.stack,$("pwf-feedback")?.textContent,$("pipeline-note")?.textContent,
      $("cmd-message").textContent,$("cmd-custom-error").textContent,$("pwf-panel")?.innerText?.slice(0,170)].join(" / ");
  }finally{window.confirm=old;window.commandsUI.unsaved=()=>false;state.done=true;}
})();void 0;
