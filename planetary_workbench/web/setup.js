"use strict";
// 仅在确认计划后启动补充。轮询只更新作业区域，避免清除用户正在编辑的路径。
(() => {
  const dialog=$("environment-dialog"),confirmDialog=$("dependency-dialog");
  const base=$("environment-content"),extensions=$("extension-content");
  const names={ready:"已就绪",found:"已发现",missing:"待补齐",failed:"需修复",on_demand:"按景准备"};
  const jobs={queued:"已排队",running:"补齐中",failed:"补齐失败",completed:"已完成",interrupted:"已中断"};
  const tools={passed:"启动验证通过",failed:"启动验证失败",not_verified:"未验证启动"};
  const extFields={yolo_python:"ext-yolo-python",yolo_dir:"ext-yolo-dir",matchcrater:"ext-matchcrater"};
  let page="basic",timer=null,generation=0,lastPlan=null,running=false,loading=false;
  const feedback=(message="",error=false)=>{
    const box=$("setup-feedback");
    box.hidden=!message;box.textContent=message;box.classList.toggle("error",error);
    if(error)fail(new Error(message));
  };
  function badge(report){
    const warning=report.storage?.warning,needs=report.setup?.needs_setup;
    $("environment").title=warning||report.setup?.summary||"检测本机环境，按需补齐组件";
    $("environment-note").textContent=warning?"存储不足":needs?(report.setup.install||report.setup.data_bytes?"待补齐":"待验证"):"";
    $("environment-note").hidden=!(needs||warning);
  }
  function stop(){
    clearTimeout(timer);generation++;
  }
  function busy(value){
    loading=value;
    for(const button of dialog.querySelectorAll("button:not([data-close])")){
      button.disabled=value||running&&!!button.closest("#environment-content");
    }
    dialog.setAttribute("aria-busy",String(value));
  }
  function component(title,detail,kind,label){
    const row=node("div",undefined,"setup-item"),body=node("div",undefined,"setup-item-body");
    const tag=node("span",label||names[kind]||kind,"setup-tag");tag.dataset.state=kind;
    body.append(node("strong",title));
    if(detail)body.append(node("p",detail,"muted"));
    row.append(body,tag);
    return row;
  }
  function diagnostics(report){
    const root=$("setup-report");root.replaceChildren();
    const line=text=>root.append(node("p",text));
    const sys=report.system;
    line(sys.platform+" · Python "+sys.python+" · "+(sys.cpu_count??"未知")+" 个逻辑核");
    line("桌面解释器 · "+sys.python_path);
    line("处理环境 · "+(report.selected_prefix||"尚未定位"));
    line("工作台存储 · "+report.storage.path);
    for(const item of [...report.packages,...report.camera_model_packages||[]]){
      const name=({isis:"ISIS","stereo-pipeline":"ASP"})[item.name]||item.name;
      line([name,item.version||"版本未知",item.build,item.release_stage,item.conflict?"版本记录冲突":""].filter(Boolean).join(" · "));
    }
    const table=node("table");
    for(const tool of report.tools){
      const row=node("tr");
      row.append(node("td",tool.name),node("td",tool.path?[tool.version,tools[tool.runtime_status],tool.path].filter(Boolean).join(" · "):"缺少此工具"));
      table.append(row);
    }
    root.append(table);
    for(const failure of report.validation?.tools||[]){
      if(failure.status==="failed")line(failure.name+" · "+failure.detail);
    }
    line(report.support_tools.map(t=>t.name+" "+(t.present?"已发现":"缺失")).join("、"));
    line("辅助数据来源 · "+(report.data_configuration.path||"尚未配置"));
    for(const item of report.auxiliary){
      line([item.name,item.path||(item.required?"尚未定位":"可选测试数据"),item.path&&!item.exists?"路径不存在":"",item.source].filter(Boolean).join(" · "));
    }
    line(report.base_data.detail);
    line(report.mission_data.kplo.present?"已找到 ShadowCam / KPLO 目录，观测时段需按景检查。":"尚未发现 KPLO 目录，可在处理 ShadowCam 时按景补齐。");
    for(const note of report.notes)line(note);
    const extra=$("setup-advanced");extra.replaceChildren();
    const labels={install_software:"仅安装处理环境",prepare_base:"按组准备基础数据",prepare_kplo:"按组准备 KPLO 数据"};
    for(const action of report.actions){
      if(!action.enabled||!Object.hasOwn(labels,action.id))continue;
      const button=node("button",labels[action.id]);
      button.dataset.envAction=action.id;
      button.onclick=()=>plan(action.id);
      extra.append(button);
    }
    if(extra.querySelector('[data-env-action^=prepare_]'))extra.prepend(node("p","整组下载可能包含大型地形和轨道文件。仅处理选定影像时，可在「数据管理」中按景补齐。","muted"));
    extra.hidden=!extra.childElementCount;
  }
  function renderBasic(report){
    const setup=report.setup;
    badge(report);
    const need=setup.needs_setup;
    $("setup-summary").textContent=setup.summary;
    $("setup-fill").textContent=setup.install||setup.data_bytes?"一键补齐":"接入并验证";
    $("setup-fill").hidden=!need;
    $("setup-verify").hidden=!report.selected_prefix||need&&!setup.install&&!setup.data_bytes;
    $("setup-verify").classList.toggle("primary",!need);
    const note=[];
    if(need){
      note.push(!setup.install&&!setup.data_bytes?"沿用本机已有组件，无需下载":setup.offline?"使用随包离线资源":"仅检索和下载影像可暂不安装");
      if(setup.estimated_bytes>0)note.push("预计下载 "+humanBytes(setup.estimated_bytes));
      if(setup.minimum_free_bytes>0)note.push("需预留 "+humanBytes(setup.minimum_free_bytes));
    }else note.push("观测时段所需的 SPICE 文件可在「数据管理」中按景检查。");
    $("setup-note").textContent=note.join(" · ");
    const list=$("setup-components");
    list.replaceChildren(...setup.components.map(item=>{
      const title=[item.label,item.version].filter(Boolean).join("  ");
      const detail=item.detail.replace("启动验证通过","已通过启动检查");
      const fold=item.missing?.length>0;
      const row=component(title,fold?"":detail,item.status);
      if(fold){
        const panel=node("details",undefined,"setup-missing");
        const summary=node("summary",detail);
        summary.title="展开查看全部 "+item.missing.length+" 个缺项";
        const missing=node("ul");
        missing.append(...item.missing.map(file=>node("li",file)));
        panel.append(summary,missing);
        row.firstChild.append(panel);
      }
      row.dataset.component=item.id;
      return row;
    }));
    const low=!running&&need&&report.storage.free_bytes<setup.minimum_free_bytes;
    const warning=low?"补齐前请先释放空间":report.storage.warning;
    $("setup-storage").textContent=(warning?warning+" · ":"")+"可用空间 "+humanBytes(report.storage.free_bytes);
    $("setup-storage").classList.toggle("error",!!warning);
    $("setup-time").textContent="检测时间 "+new Date(report.checked_at).toLocaleString("zh-CN");
    $("environment-prefix").value=report.selected_prefix||"";
    $("environment-data").value=report.auxiliary.find(item=>item.name==="ISISDATA")?.path||"";
    const candidates=report.candidates||[],picker=$("setup-candidate");
    $("setup-candidate-label").hidden=!candidates.length;
    picker.replaceChildren(new Option("选择本机已有环境",""));
    for(const entry of candidates){
      picker.add(new Option(entry.prefix+" · "+entry.tools_found+" 个核心工具",entry.prefix));
    }
    picker.value=report.selected_prefix||"";
    diagnostics(report);
  }
  function renderExtensions(info){
    $("ext-reset").hidden=!(info.configured||info.error);
    $("ext-directory").value=info.directory||"";
    $("ext-warning").textContent=info.error||"";
    $("ext-intro").textContent="这里只检查文件，不会运行模型。"+(current?"可在命令库中调参并运行。":"打开任务后可在命令库中调参并运行。");
    for(const [key,id] of Object.entries(extFields)){
      $(id).value=info.bindings[key]||"";
      $(id).placeholder=info.paths[key]||"自动识别，或填写绝对路径";
    }
    $("ext-components").replaceChildren(...info.components.map(item=>{
      const missing=item.files.filter(file=>!file.present).map(file=>file.name).join("、");
      const purpose=item.id==="yolo_crater"?"从正射影像中检测撞击坑，生成匹配用的 CSV。":"从检测表中匹配多景影像的同名坑。";
      const row=component(item.title,missing?"缺少 "+missing:item.reason||purpose,item.ready?"found":"missing",item.ready?"已发现":"待配置");
      row.dataset.component=item.id;
      const files=node("details");
      files.append(node("summary","文件与位置"));
      for(const file of item.files){
        files.append(node("p",file.name+" · "+(file.path||"未找到")+(file.path&&!file.present?" · 不可用":""),file.present?"muted":"error"));
      }
      row.firstChild.append(files);
      if(current){
        const open=node("button",item.ready?"打开命令":"查看命令");
        open.dataset.commandLink=item.id;
        open.onclick=()=>{dialog.close();window.commandsUI.show(item.id);};
        row.append(open);
      }
      return row;
    }));
  }
  function job(active,setup){
    running=["queued","running"].includes(active?.state.status);
    $("setup-job").hidden=!active;
    if(!active)return;
    const {state,plan,log}=active;
    $("setup-job-title").textContent=plan.title;
    $("setup-job-state").textContent=jobs[state.status]||state.status;
    $("setup-job-state").classList.toggle("error",!!state.error);
    $("setup-job-note").textContent=[state.error,running&&state.stage,state.notice,state.warning].filter(Boolean).join(" · ");
    $("setup-progress").hidden=!running;
    const output=$("setup-logs").querySelector("pre");
    if(output.textContent!==log){
      const followed=output.scrollHeight-output.scrollTop-output.clientHeight<12;
      output.textContent=log;
      if(followed)output.scrollTop=output.scrollHeight;
    }
    $("setup-logs").hidden=!log;
    const stale=plan.kind==="setup"&&setup&&typeof plan.install==="boolean"&&
        (plan.install!==setup.install||plan.offline!==setup.offline||!setup.needs_setup);
    $("setup-retry").hidden=stale||!["failed","interrupted"].includes(state.status);
    $("setup-retry").onclick=()=>reviewPlan(plan);
  }
  function poll(ticket){
    if(!running)return;
    timer=setTimeout(async()=>{
      try{
        const active=await api("environment/active");
        if(ticket!==generation)return;
        const foreground=dialog.open&&page==="basic";
        if(foreground)job(active);
        else running=["queued","running"].includes(active?.state.status);
        if(running)poll(ticket);
        else if(foreground)refresh("basic");
        else{
          const report=await api("environment");
          if(ticket===generation)badge(report);
        }
      }catch(error){
        if(ticket===generation&&dialog.open)feedback(error.message+"，请重新检测以更新进度。",true);
      }
    },dialog.open&&page==="basic"?1500:5000);
  }
  async function refresh(target=page,message="",submit=null){
    stop();
    const ticket=generation,ext=target==="extensions";
    const changed=page!==target;
    page=target;
    $("setup-basic").setAttribute("aria-pressed",String(!ext));
    $("setup-extensions").setAttribute("aria-pressed",String(ext));
    if(changed){
      base.hidden=extensions.hidden=true;
      $("setup-scroll").scrollTop=0;
    }
    busy(true);feedback(message||"正在检测本机配置…");
    try{
      const saved=submit?await submit():null;
      if(ticket!==generation)return;
      if(ext){
        const info=saved?.components?saved:await api("environment/extensions");
        if(ticket!==generation)return;
        renderExtensions(info);
      }else{
        const [report,active]=await Promise.all([saved?.setup?saved:api("environment"),api("environment/active")]);
        if(ticket!==generation)return;
        job(active,report.setup);renderBasic(report);
        if(running){
          $("setup-summary").textContent="正在准备摄影测量环境";
          $("setup-note").textContent="可关闭此窗口，补齐任务会在后台继续。";
          $("setup-fill").hidden=$("setup-verify").hidden=true;
          $("environment-note").textContent="补齐中";$("environment-note").hidden=false;
        }
      }
      poll(ticket);
      base.hidden=ext;extensions.hidden=!ext;
      feedback();
      return true;
    }catch(error){
      if(ticket===generation)feedback(error.message,true);
    }finally{
      if(ticket===generation)busy(false);
    }
  }
  async function plan(kind){
    if(loading||running)return;
    busy(true);feedback("正在汇总缺项与安装位置…");
    const ticket=generation;
    try{
      const value=await api("environment/plan","POST",{kind});
      if(ticket===generation){feedback();reviewPlan(value);}
    }catch(error){
      if(ticket===generation)feedback(error.message,true);
    }finally{
      if(ticket===generation)busy(false);
    }
  }
  function reviewPlan(value){
    lastPlan=value;
    $("dependency-name").textContent=value.title;
    const steps=value.steps||[];
    $("dependency-steps").replaceChildren(...steps.map(text=>node("li",text)));
    $("dependency-steps").hidden=!steps.length;
    const rows=[
      ["来源",value.source],["预计下载",value.estimated_bytes===0?"无需下载":value.estimated_bytes?"约 "+humanBytes(value.estimated_bytes):"联网查询后确定"],
      ["需预留空间",humanBytes(value.minimum_free_bytes)],["安装位置",value.destination],
      ["缺少的文件",value.repair?.relative_missing],
    ];
    const list=$("dependency-summary");list.replaceChildren();
    for(const [name,text] of rows)if(text)list.append(node("dt",name),node("dd",text));
    const bulk=["prepare_base","prepare_kplo"].includes(value.kind)&&!value.repair;
    $("dependency-note").textContent=[bulk&&"整组下载体积可能较大。",value.size_note,value.notice].filter(Boolean).join(" ");
    $("dependency-plan").textContent=JSON.stringify(value,null,2);
    $("dependency-raw").open=false;
    $("dependency-error").textContent="";
    $("dependency-execute").dataset.planId=value.id;
    confirmDialog.showModal();
    confirmDialog.scrollTop=0;
  }
  function open(target="basic"){
    if(!dialog.open){
      base.hidden=extensions.hidden=true;
      for(const details of dialog.querySelectorAll("details"))details.open=false;
      dialog.showModal();$("setup-scroll").scrollTop=0;
    }
    return refresh(target);
  }
  async function change(message,success,submit){
    if(await refresh(page,message,submit)){
      feedback(success);status(success);
      if($("workspace").dataset.view==="commands-panel")window.commandsUI.open();
    }
  }
  function saveExtensions(payload,message){
    return change("正在检查扩展文件…",message,()=>api("environment/extensions","PUT",payload));
  }
  $("ext-reset").onclick=()=>saveExtensions({reset:true},"扩展组件已恢复自动识别，原文件保留。");
  $("ext-bundle").onsubmit=event=>{
    event.preventDefault();
    saveExtensions({directory:$("ext-directory").value.trim()},"已保存扩展包路径，请查看文件状态。");
  };
  $("ext-paths").onsubmit=event=>{
    event.preventDefault();
    const payload=Object.fromEntries(Object.entries(extFields).map(([key,id])=>[key,$(id).value.trim()]));
    saveExtensions(payload,"已保存扩展路径，请查看文件状态。");
  };
  $("setup-candidate").onchange=event=>{
    if(event.target.value)$("environment-prefix").value=event.target.value;
  };
  $("setup-paths").onsubmit=event=>{
    event.preventDefault();
    const payload={prefix:$("environment-prefix").value.trim(),isisdata:$("environment-data").value.trim()||null};
    change("正在检查路径…","处理环境配置已保存，原有环境保留。",()=>api("environment/profile","PUT",payload));
  };
  $("setup-verify").onclick=()=>change("正在验证工具能否启动，未运行影像处理…","工具启动验证已完成，请查看各工具结果。",()=>api("environment/verify","POST",{}));
  $("setup-fill").onclick=()=>plan("setup");
  $("setup-basic").onclick=()=>{if(page!=="basic")refresh("basic");};
  $("setup-extensions").onclick=()=>{if(page!=="extensions")refresh("extensions");};
  $("setup-refresh").onclick=()=>refresh();
  for(const id of ["setup-local","ext-manual"]){
    $(id).ontoggle=()=>{if($(id).open)$(id).scrollIntoView({block:"nearest"});};
  }
  $("environment").onclick=()=>open();
  dialog.addEventListener("close",()=>{
    if(dialog.open)return;
    stop();poll(generation);
  });
  confirmDialog.addEventListener("cancel",event=>{if($("dependency-execute").disabled)event.preventDefault();});
  $("dependency-execute").onclick=async()=>{
    if(!lastPlan)return;
    const buttons=confirmDialog.querySelectorAll("button");
    for(const button of buttons)button.disabled=true;
    $("dependency-error").textContent="";
    try{
      await api("environment/jobs/"+lastPlan.id+"/start","POST",{});
      confirmDialog.close();
      if($("product-dialog").open)$("product-dialog").close();
      await open();
      $("setup-scroll").scrollTop=0;
      status("补齐任务已启动，完成验证后才切换配置。");
    }catch(error){
      $("dependency-error").textContent=error.message;fail(error);
    }finally{
      for(const button of buttons)button.disabled=false;
    }
  };
  window.setupUI={open,stop,badge,reviewPlan};
})();
