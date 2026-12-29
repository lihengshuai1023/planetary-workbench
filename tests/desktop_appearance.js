// 只在 tests/desktop_appearance.py 的临时库使用。SER 回复和工具信息均由夹具提供。
(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture,q=selector=>document.querySelector(selector);
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms)),problems=[];
  const key=(el,key,ctrlKey=false)=>el.dispatchEvent(new KeyboardEvent("keydown",{key,ctrlKey,bubbles:true,cancelable:true}));
  function type(id,value){
    $(id).value=value;
    $(id).dispatchEvent(new Event("input",{bubbles:true}));
  }
  function check(ok,msg){if(!ok)throw Error(msg);}
  async function until(test,msg){
    for(let i=0;i<120;i++){if(test())return;await wait(50);}
    throw Error(msg+" / "+$("status").textContent+" / "+$("online-status").textContent);
  }
  function viewport(id){
    for(const root of [document.documentElement,q("main"),$("workspace")]){
      if(root.scrollWidth>root.clientWidth+1)problems.push(id+" 页横向溢出 "+root.tagName+" "+(root.scrollWidth-root.clientWidth));
      if(!$("workspace").hidden&&root.scrollHeight>root.clientHeight+1)
        problems.push(id+" 页纵向溢出 "+root.tagName+" "+(root.scrollHeight-root.clientHeight));
    }
    if(!$("workspace").hidden){
      const save=$("save").getBoundingClientRect();
      if(!save.width||save.right>innerWidth+1)problems.push(id+" 保存任务不可见");
      const brand=q(".brand strong").getBoundingClientRect(),toggle=$("toggle-tasks").getBoundingClientRect();
      if(brand.right>toggle.left)problems.push(id+" 导航按钮压住了标题");
      const title=$("task-title"),name=title.getBoundingClientRect();
      if(name.width<Math.min(current.name.length,5)*parseFloat(getComputedStyle(title).fontSize)-1||
         title.textContent!==current.name||title.title!==current.name||!$("switch-task").getAttribute("aria-label")?.includes(current.name))
        problems.push(id+" 任务名缺失或被遮挡");
      if($("task-home").getBoundingClientRect().right>$("usage-help").getBoundingClientRect().left)
        problems.push(id+" 任务库和帮助重叠");
      if(!$("sidebar").hidden&&q(".task-nav").scrollWidth>q(".task-nav").clientWidth+1)problems.push(id+" 导航横向溢出");
      if(!$("deck").hidden&&!$("deck").dataset.focus&&$("map").clientHeight<80)problems.push(id+" 地图高度不足");
    }
  }
  async function shot(name){
    await wait(f.snapshots?250:70);
    viewport(name);
    if(!f.snapshots)return;
    state.capture=name;
    await until(()=>!state.capture,"等待截图 "+name);
  }
  function show(id){
    const link=q('[data-section="'+id+'"]');
    if($("sidebar").hidden)$("toggle-tasks").click();
    if(link&&!link.getClientRects().length){
      if(id==="transfer-panel")$("nav-professional").click();
      else $("nav-more").click();
    }
    check(link&&!link.disabled&&link.getClientRects().length,"缺少导航 "+id);
    link.click();
    const main=id==="online-search-panel"&&!onlineSession?$("query-panel"):$(id);
    check(link.getAttribute("aria-current")==="page"&&main.getClientRects().length,"未打开 "+id);
    viewport(id);
    key(document,"F1");
    check($("usage-guide").open&&$("usage-module").textContent===$("current-module").textContent&&
      $("usage-tip").textContent&&q("#usage-links button"),"当前页帮助缺失 "+id);
    q('[data-close="usage-guide"]').click();
  }
  try{
    state.dark=matchMedia("(prefers-color-scheme: dark)").matches;
    state.size=[innerWidth,innerHeight];
    if(state.dark!==f.dark)problems.push("系统明暗模式未生效");
    const ids=[...document.querySelectorAll("[id]")].map(el=>el.id);
    check(new Set(ids).size===ids.length,"界面出现重复 ID");
    const tasks=await api("tasks");
    window.workbenchView.list([]);
    check(!$("welcome-tips").hidden&&$("filter-line").hidden,"首次启动状态错误");
    await shot("empty");
    const sameCode="区域复查立体测绘任务同名分块 B02";
    const similarlyNamed=[
      {...tasks[0],name:"最近更新",id:"aa189b02-1234-4321-bbbb-111111111111"},
      {...tasks[1],name:sameCode,id:"bb778899-1234-4321-bbbb-222222222222"}];
    window.workbenchView.list(similarlyNamed);
    type("task-filter","b02");
    const first=q("#tasks .task-open:not([hidden])");
    check(first.dataset.taskId===similarlyNamed[1].id&&first.querySelector("strong").textContent===sameCode&&
      first.querySelector(".task-suffix")?.textContent==="B02","任务名应排在编号片段之前并能辨认末尾代号");
    type("task-filter","");
    check(q("#tasks .task-open").dataset.taskId===similarlyNamed[0].id,"清空条件没有恢复原排序");
    window.workbenchView.list(tasks);
    await shot("welcome");
    type("task-filter","立体 DEM");
    check(q("#tasks button:not([hidden]) strong")?.textContent==="雨海盆地","未按生产目标筛选");
    type("task-filter","不存在的任务");
    check(!$("tasks-empty").hidden,"没有空结果提示");
    type("task-filter","");
    key($("task-filter"),"ArrowDown");
    check(document.activeElement===q("#tasks button"),"无法从搜索框进入任务列表");
    $("welcome-create").focus();
    check(document.activeElement===$("welcome-create"),"无法聚焦新建");
    $("welcome-create").click();
    check($("create-dialog").open&&document.activeElement===$("create-name"),"新建任务时焦点未进入名称框");
    await shot("create");
    type("create-name","   ");
    $("create-form").requestSubmit();
    check($("create-error").textContent&&$("create-dialog").open,"全空格名称没有即时反馈");
    $("cancel-create").click();
    check(!$("create-dialog").open&&document.activeElement===$("welcome-create"),"取消新建后焦点未返回");
    await openTask(f.task);
    // 同名前缀任务需能凭末尾编号区分，未保存与运行返回入口不能盖住任务名。
    const testName="南极研究区立体成图第一期复核 · 分区 A01";
    showTaskHeader({...current,name:testName});
    const dirtyMark=$("dirty-indicator"),back=$("timeline-back"),note=$("environment-note");
    const oldNote=note.textContent,hidden=note.hidden;
    dirtyMark.hidden=back.hidden=note.hidden=false;
    note.textContent="空间预警";
    const title=$("task-title"),tail=title.querySelector(".task-suffix");
    check(title.textContent===testName&&tail?.textContent==="A01"&&title.clientWidth>85&&
      tail.getBoundingClientRect().right<=title.getBoundingClientRect().right+1&&
      $("task-home").getBoundingClientRect().right<=$("usage-help").getBoundingClientRect().left,
      "窄窗口任务名称或末尾的分区号不可见");
    note.textContent=oldNote;note.hidden=hidden;back.hidden=true;
    showTaskHeader(current);
    show("study-panel");
    if(!$("nav-professional").checked){
      if($("sidebar").hidden)$("toggle-tasks").click();
      check(!$("nav-more").hidden&&q('[data-section="transfer-panel"]').hidden,"默认下载入口应合并");
      $("nav-more").click();
      const commands=q('[data-section="commands-panel"]'),pin=commands.nextElementSibling;
      pin.click();$("nav-more").click();
      check(commands.getClientRects().length,"固定模块不应收起");
      $("nav-more").click();pin.click();$("nav-more").click();
      check(!commands.getClientRects().length,"取消固定后应收起");
      $("nav-professional").click();
      check(!$("nav-more").getClientRects().length&&!q('[data-section="transfer-panel"]').hidden,"专业导航恢复原始入口");
      $("nav-professional").click();
    }
    await until(()=>$("map").querySelector("canvas"),"未绘制地图");
    editor.map.getView().adjustZoom(-1.4);
    await shot("study");
    const region=JSON.stringify(regionDraft),ticket=taskTicket;
    key(document,"k",true);
    check($("task-picker").open&&document.activeElement===$("task-filter"),"快捷键未打开任务切换");
    await shot("task-picker");
    type("task-filter","雨海");
    key($("task-filter"),"Enter");
    check(!$("task-picker").open&&ticket===taskTicket,"选择当前任务不应重新加载");
    const wasHidden=$("sidebar").hidden;
    $("toggle-tasks").click();
    check($("sidebar").hidden!==wasHidden,"无法切换侧栏");
    $("toggle-tasks").click();
    if($("sidebar").hidden)$("toggle-tasks").click();
    const study=q('[data-section="study-panel"]');
    key(study,"ArrowDown");
    check(document.activeElement===q('[data-section="online-search-panel"]'),"方向键导航失败");
    $("shortcut-help").click();
    check($("shortcuts").open,"快捷键说明未打开");
    q('[data-close="shortcuts"]').click();
    if(wasHidden)$("toggle-tasks").click();
    const mapWidth=$("map").clientWidth;
    key(document,"f");
    check($("map").clientWidth>mapWidth&&!$("study-panel").getClientRects().length,"未展开地图");
    key(document,"Escape");
    check($("map").clientWidth===mapWidth&&JSON.stringify(regionDraft)===region,"还原地图后区域变化");
    key($("name"),"f");
    check(!$("deck").dataset.focus,"在输入框内打字触发了地图快捷键");
    check($("basemap-button").getClientRects().length,"底图设置不可见");
    $("basemap-button").click();
    check(!$("basemap-controls").hidden,"未打开底图设置");
    check(q("#layer-switches input").getClientRects().length,"未显示图层选择");
    await shot("layers");
    document.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape"}));
    check($("basemap-controls").hidden,"Esc 未关闭底图设置");
    show("online-search-panel");
    check(!$("table-splitter").getClientRects().length&&!$("online-search-panel").getClientRects().length,
      "首次检索前不显示空表和分隔条");
    $("online-source").value="lroc_nac";
    $("online-form").requestSubmit($("online-submit"));
    await until(()=>!onlineBusy&&onlinePage?.items.length===9,"模拟检索失败");
    check($("table-splitter").getClientRects().length&&$("online-search-panel").getClientRects().length,
      "检索后未恢复结果表和分隔条");
    q("#online-results input").click();
    await until(()=>!onlineBusy&&onlinePage?.selected_count===1,"模拟勾选失败");
    await shot("search");
    const tableHeight=$("online-search-panel").clientHeight;
    $("online-focus").click();
    check($("online-search-panel").clientHeight>tableHeight&&!$("map").getClientRects().length,"列表未展开");
    key(document,"f",true);
    check(document.activeElement===$("online-filter"),"未聚焦本地筛选");
    q("#online-table [data-sort=resolution]").click();
    await until(()=>$("online-order").value==="resolution"&&q("#online-table [data-sort=resolution]").dataset.direction==="asc","按分辨率排序失败");
    type("online-filter","no-matches");
    key($("online-filter"),"Enter");
    await until(()=>onlinePage.matched===0&&$("online-empty-action").getClientRects().length,"未显示清除筛选");
    $("online-empty-action").click();
    await until(()=>onlinePage.matched===9&&q("#online-results input"),"未还原结果列表");
    check($("online-order").value==="resolution"&&onlinePage.selected_count===1,"清空筛选丢失排序或勾选");
    await shot("table");
    key(q("#online-results input"),"ArrowDown");
    check(document.activeElement===q("#online-results tr:nth-child(2) input"),"勾选项方向键失效");
    key(document.activeElement,"Enter");
    check($("map").clientHeight>0&&!!previewId&&Number.isFinite(editor.map.getView().getResolution()),"列表预览足迹未还原地图");
    check(JSON.stringify(regionDraft)===region&&!dirty,"足迹预览修改了草稿");
    for(const mode of ["dom","dem","local"]){
      $("online-order").value=mode;$("online-order").dispatchEvent(new Event("change"));
      await until(()=>onlinePage.rank_note&&$("sq-order-note").textContent===onlinePage.rank_note&&
        (mode==="dom"?onlinePage.rank_note.includes("局部对比度"):mode==="dem"?onlinePage.rank_note.includes("纹理覆盖"):onlinePage.rank_note.includes("登记")),
        "用途初筛缺说明 "+mode);
      check(onlinePage.selected_count===1&&onlinePage.items[0].rank_reason,"切换用途不得清空勾选或缺少理由");
    }
    for(const id of ["input-panel","manifest-panel","transfer-panel","production-panel","results-panel",
                     "control-panel","data-center","compute-panel","workflow-panel"]){
      show(id);
      if(id==="input-panel"){
        check(!$("status").textContent.includes("未改变勾选和研究区"),"在线检索提示残留在本地输入");
        $("catalog-focus").click();
        check(!$("map").getClientRects().length,"本地输入列表未展开");
        key(document,"Escape");
        check($("map").clientHeight>0,"未还原本地输入分栏");
      }
      if(id==="workflow-panel")await until(()=>q(".wf-next h3")?.textContent.includes("继续选片"),"总览应识别已有检索");
      if(id==="control-panel"){
        await until(()=>$("cn-add-images")?.getClientRects().length,"空控制网应直接提供导入");
        check(!$("cn-find").getClientRects().length&&$("cn-selected").disabled,"空控制网显示无效的选择操作");
      }
      if(["production-panel","control-panel","data-center","results-panel","workflow-panel"].includes(id))await shot(id.replace("-panel",""));
    }
    show("results-panel");
    const history=$("timeline-open");
    const queue=q("#results-panel [data-go=compute-panel]");
    if(innerWidth>=1024)check(history.getBoundingClientRect().top<queue.getBoundingClientRect().bottom,"成果页导航无故换行");
    history.click();
    await until(()=>$("timeline-dialog").open&&!$("timeline-refresh").disabled,"打开全部运行记录");
    for(const source of ["commands","audit"]){
      const select=$("timeline-source");
      select.value=source;select.dispatchEvent(new Event("change"));
      check(select.value===source,"缺少运行来源 "+source);
    }
    $("timeline-dialog").close();
    show("commands-panel");
    $("cmd-browse").click();
    await until(()=>q('[data-command="yolo_crater"]'),"未找到检测命令");
    q('#cmd-engine [data-engine="custom"]').click();
    q('[data-command="yolo_crater"]').click();
    await until(()=>$("cmd-param-CONF"),"未载入检测参数");
    await shot("commands");
    $("cmd-param-CONF").value="0.42";
    show("commands-panel");
    check($("cmd-param-CONF")?.value==="0.42","重复点击当前模块丢失调参内容");
    show("online-search-panel");
    check(onlinePage?.selected_count===1,"切换模块丢失勾选");
    check(!dirty,"切换模块修改了任务");
    fail(new Error("检索测试提示"));
    status("确认可回看上一条消息");
    $("status-recent").click();
    check($("status-history").open&&$("status-items").textContent.includes("检索测试提示")&&
      q("#status-items .error")?.textContent.includes("在线检索"),"错误被后续提示覆盖");
    q('[data-close="status-history"]').click();
    $("switch-task").click();
    type("task-filter","静海");
    key($("task-filter"),"Enter");
    await until(()=>current.name==="静海着陆区"&&$("status").textContent.includes("静海着陆区"),"切换任务失败");
    check(!$("task-picker").open&&$("workspace").dataset.view==="online-search-panel"&&
      $("query-panel").getClientRects().length&&!current.region&&!onlineSession,"切换无区空任务未返回检索条件");
    $("status-recent").click();
    check(!$("status-items").textContent.includes("检索测试提示"),"旧任务提示未清除");
    $("status-history").close();
    check(!problems.length,problems.join(" / "));
    state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;}
  finally{state.done=true;}
})();void 0;
