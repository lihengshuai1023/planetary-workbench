(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture,q=s=>document.querySelector(s);
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const dialog=$("environment-dialog"),plan=$("dependency-dialog");
  const loaded=()=>dialog.getAttribute("aria-busy")==="false";
  function check(cond,reason){
    if(!cond)throw Error([reason,$("setup-feedback").textContent,$("dependency-error").textContent,$("status").textContent].join(" · "));
  }
  async function until(test,reason){
    for(let i=0;i<160;i++){if(test())return;await wait(45);}
    check(false,reason);
  }
  async function capture(name){
    await wait(200);
    for(const el of [dialog,$("setup-scroll"),plan]){
      check(el.scrollWidth<=el.clientWidth+2,name+" 横向溢出 "+el.id);
    }
    if(f.snapshots){
      state.capture=name;
      await until(()=>!state.capture,"截图超时 "+name);
    }
  }
  const extReady=()=>loaded()&&!$("extension-content").hidden;
  const baseReady=()=>loaded()&&!$("environment-content").hidden;
  try{
    check($("environment").getClientRects().length,"首页缺少配置入口");
    if(f.auto){
      await until(()=>!$("environment-note").hidden&&$("environment-note").textContent.includes("补齐中"),"离线版启动时没有显示进度");
      check(!dialog.open&&!$("welcome-create").disabled,"离线版首次安装不应遮住任务库");
      $("welcome-create").click();
      await until(()=>$("create-name").getClientRects().length,"后台补齐时无法新建任务");
      $("cancel-create").click();
      $("environment").click();
      await until(()=>dialog.open&&baseReady()&&!$("setup-progress").hidden,"没有打开安装详情");
      check($("setup-fill").hidden&&$("setup-job-note").textContent.includes("独立科研环境"),"不能重复安装");
      await capture("automatic");
      $("close-environment").click();
      state.ok=true;
      return;
    }
    $("environment").click();
    await until(baseReady,"首次进入基础配置");
    check(!$("setup-fill").hidden&&$("setup-components").children.length,"未显示待补齐组件");
    const isis=q('[data-component="isis"] details'),moon=q('[data-component="moon"] details');
    check(isis&&isis.querySelectorAll("li").length>4&&moon&&moon.querySelectorAll("li").length>4,"缺项明细不完整");
    isis.querySelector("summary").click();
    check(isis.open&&isis.textContent.includes("lronaccal"),"ISIS 工具明细未展开");
    isis.querySelector("summary").click();
    check($("setup-job").hidden,"确认前启动了作业");
    await capture("setup");
    $("setup-fill").click();
    await until(()=>plan.open,"展示补齐计划");
    if(f.low_space){
      check($("setup-note").textContent.includes("还差")&&$("setup-fill").textContent.includes("方案"),"低空间时应先核对方案");
      check($("dependency-execute").hidden&&!$("dependency-space").hidden&&$("dependency-error").textContent.includes("还差"),"空间不足仍允许确认");
      await capture("shortage");
      $("dependency-space").click();
      await until(()=>$("dependency-space").hidden&&!$("dependency-execute").hidden,"释放空间后可继续");
      check(!$("setup-note").textContent.includes("还差"),"重新检测后仍提示空间不足");
      check(plan.open&&!await api("environment/active"),"复查空间不能自动启动补齐");
    }
    check($("dependency-steps").children.length===3&&$("dependency-summary").textContent.includes("200 MB"),"未显示计划详情");
    await capture("plan");
    $("dependency-cancel").click();
    check(!plan.open&&!await api("environment/active"),"取消后仍启动");
    $("setup-fill").click();
    await until(()=>plan.open,"重新生成补齐计划");
    $("dependency-execute").click();
    await until(()=>!plan.open&&$("setup-job-note").textContent==="核验文件","正在补齐");
    check($("setup-fill").disabled,"重复启动补齐");
    await until(()=>baseReady()&&$("setup-job-note").textContent==="测试中断","没有显示中断");
    check(!$("setup-retry").disabled&&!$("setup-logs").hidden,"不能重试或查看日志");
    $("setup-retry").click();
    await until(()=>plan.open,"重试确认");
    $("dependency-execute").click();
    await until(()=>baseReady()&&$("setup-job-note").textContent==="测试补齐完成","重试未完成");
    $("setup-local").open=true;
    $("environment-prefix").value="relative";
    $("setup-paths").requestSubmit();
    await until(()=>loaded()&&$("setup-feedback").classList.contains("error"),"路径错误未显示");
    $("environment-prefix").value=f.prefix;
    $("environment-data").value=f.data;
    $("setup-paths").requestSubmit();
    await until(()=>loaded()&&$("status").textContent.startsWith("处理环境配置已保存"),"指定路径未生效");
    check($("setup-candidate").value===f.prefix,"未显示候选环境");
    $("setup-verify").click();
    await until(()=>loaded()&&$("setup-report").textContent.split("启动验证通过").length===7,"工具验证没有更新");
    $("setup-extensions").click();
    await until(extReady,"未显示扩展组件");
    check(!q("[data-command-link]"),"未打开任务时不能跳转命令库");
    check(q('#ext-components [data-state="missing"]'),"临时 HOME 不应读取原有扩展配置");
    await capture("extensions");
    $("ext-directory").value=f.bundle;
    $("ext-bundle").requestSubmit();
    await until(()=>extReady()&&!$("ext-reset").hidden,"接入扩展包");
    check(!q('#ext-components [data-state="missing"]'),"扩展包未识别");
    $("ext-reset").click();
    await until(()=>extReady()&&$("ext-reset").hidden,"恢复自动识别");
    $("ext-manual").open=true;
    $("ext-yolo-python").value=f.bundle+"/yolo/bin/python";
    $("ext-yolo-dir").value=f.bundle+"/02_extract";
    $("ext-matchcrater").value=f.bundle+"/bin/MatchCrater";
    $("ext-paths").requestSubmit();
    await until(()=>extReady()&&!$("ext-reset").hidden,"单独配置扩展");
    $("close-environment").click();
    await openTask(f.task);
    $("environment").click();
    await until(baseReady,"任务中进入配置");
    $("setup-extensions").click();
    await until(extReady,"任务中进入扩展");
    check(!q('#ext-components [data-state="missing"]'),"未持久化单独配置的扩展");
    await capture("configured");
    q('[data-command-link="yolo_crater"]').click();
    await until(()=>!dialog.open&&$("cmd-param-CONF")&&!$("cmd-preview").disabled,"未进入检测命令");
    $("cmd-environment").click();
    await until(baseReady,"命令库重新打开配置");
    $("setup-extensions").click();
    await until(extReady,"从命令库配置扩展");
    q('[data-command-link="matchcrater"]').click();
    await until(()=>!dialog.open&&$("cmd-param-SEARCH_RANGE"),"未进入匹配命令");
    state.ok=true;
  }catch(error){
    state.error=String(error);state.stack=error.stack;
  }finally{state.done=true;}
})();
