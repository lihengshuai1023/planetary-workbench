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
  const basicPaths=["environment-prefix","environment-data"],manualPaths=Object.values(extFields);
  const extensionPaths=["ext-directory",...manualPaths],savedPaths=new Map();
  const edited=id=>savedPaths.has(id)&&$(id).value!==savedPaths.get(id);
  // 普通复查只填未编辑的字段。保存回执只接管本次提交后未再修改的字段。
  function renderPath(id,value,submitted){
    const before=submitted?.has(id)?submitted:savedPaths;
    if(!before.has(id)||$(id).value===before.get(id))$(id).value=value||"";
    savedPaths.set(id,value||"");
  }
  function syncCandidate(){
    const picker=$("setup-candidate"),path=$("environment-prefix").value;
    picker.value=[...picker.options].some(o=>o.value===path)?path:"";
  }
  const feedback=(message="",error=false)=>{
    const box=$("setup-feedback");
    const pending=[basicPaths.some(edited)&&"基础环境",extensionPaths.some(edited)&&"扩展组件"].filter(Boolean);
    const hint=pending.length?pending.join("、")+"路径未保存。检测沿用原配置，关闭窗口将丢弃修改。":"";
    box.hidden=!message&&!hint;box.textContent=[message,hint].filter(Boolean).join(" ");box.classList.toggle("error",error);
    if(error)fail(new Error(message));
  };
  // 只消费现有环境、栅格和方案检查结果。全局工具启动检查相互独立，
  // 例如未安装 ASP 不能据此阻止读取已有正射影像。
  let environment=null, inspectedPlan=null, setupIssue="", startupIssue="";
  const welcome=$("welcome-ready"),defaultHint=welcome.textContent;
  function storageBadge(warning){
    const hint=running?"正在后台准备摄影测量环境，可先检索或导入影像。":
      setupIssue?"请在「基础配置」查看环境状态。仍可检索和下载影像。":defaultHint;
    if(welcome.textContent!==hint)welcome.textContent=hint;
    $("environment").title=[running?"查看补齐进度":setupIssue,warning].filter(Boolean).join(" · ")||"查看环境、工具验证与辅助数据";
    const label=running?"补齐中":setupIssue?"需查看":warning?"空间预警":"";
    $("environment-note").textContent=label;
    $("environment-note").hidden=!label;
  }
  function unavailable(message){
    if(dialog.open)return;
    startupIssue=setupIssue=message;
    storageBadge(environment?.storage?.warning);
  }
  function progress(active,setup){
    running=["queued","running"].includes(active?.state.status);
    const failed=["interrupted","failed"].includes(active?.state.status);
    setupIssue=failed&&active.plan?.kind==="setup"&&setup?.needs_setup?
      active.state.error||"上次补齐未完成，请查看基础配置。":"";
    storageBadge(environment?.storage?.warning);
  }
  async function start(report){
    if(dialog.open)return;
    badge(report);
    if(report.setup?.startup_issue)return unavailable(report.setup.startup_issue);
    // 任务库可立即操作。重新打开时也跟进上次尚未结束的安装。
    const ticket=generation;
    try{
      const active=await api("environment/active");
      if(ticket!==generation||dialog.open)return;
      progress(active,report.setup);
      if(running)poll(ticket);
      else if(report.setup?.auto_started&&active?.state.status==="completed"){
        const updated=await api("environment");
        if(ticket===generation)badge(updated);
      }
    }catch(error){
      if(ticket===generation)unavailable("无法读取环境进度。"+error.message);
    }
  }
  function storage(summary){
    if(!Number.isFinite(summary.free_bytes))return;
    const warning=summary.storage_warning;
    if(environment?.storage)Object.assign(environment.storage,{warning,free_bytes:summary.free_bytes});
    if(!running)storageBadge(warning);
  }
  function badge(report){
    if(environment?.fingerprint!==report.fingerprint)inspectedPlan=null;
    environment=report;
    if(!report.setup?.needs_setup)setupIssue="";
    storageBadge(report.storage?.warning);
    requirements(inspectedPlan);
  }
  function requirements(plan=null,issue=""){
    const mode=$("prod-mode").value;
    inspectedPlan=plan;
    const summary=$("prod-requirements"),detail=$("prod-requirements-detail");
    const snapshot=plan?.snapshot, env=environment;
    const mosaic=mode==="mosaic",stereo=["dem","stereo_dom"].includes(mode);
    const projection=["geometry","ortho","dom","stereo_dom"].includes(mode);
    const basic=["GDAL / NumPy"];
    if(!mosaic)basic.push("ISIS","ISISDATA");
    if(stereo||projection)basic.push("ASP");
    const errors=[],notes=[];
    if(snapshot){
      // 方案列出本次实际使用的可执行文件，按文件存在性检查，不能称为运行成功。
      const required=new Set(snapshot.steps.flatMap(s=>s.tools));
      for(const name of Object.keys(snapshot.environment.tools))required.add(name);
      if(mosaic)notes.push("本次方案已用 GDAL 读取所选栅格头部。");
      notes.push("本次方案所需工具 · "+[...required].join("、")+"。");
      for(const reason of plan.blockers||[])if(/科研环境|基础配置|定标数据|kernels|ISISDATA|GDAL/.test(reason))errors.push(reason);
      notes.push("方案检查不验证全部工具能否运行。");
    }else{
      const science=env?.setup?.components?.find(c=>c.id==="science");
      if(env&&!env.selected_prefix)errors.push("尚未定位处理环境");
      else if(env){
        const missing=["python","GDAL","NumPy"].filter(t=>science?.missing?.includes(t));
        if(missing.length)errors.push("未找到 "+missing.join("、"));
        if(env.validation?.science_status==="passed")notes.push("当前环境的 GDAL、NumPy 联合启动检查通过。");
        if(env.validation?.science_status==="failed")notes.push("科研模块联合检查未通过，无法单独判定 GDAL。");
        if(!mosaic){
          if(!env.auxiliary?.some(a=>a.name==="ISISDATA"&&a.exists))errors.push("未接入 ISISDATA");
          const tools=new Set();
          if(mode!=="calibrate")tools.add("campt");
          if(projection)tools.add("mapproject_single");
          if(stereo){
            tools.add("point2dem");
            if($("prod-bundle").checked)tools.add("bundle_adjust");
          }
          for(const name of tools){
            if(env.setup?.components?.some(c=>c.missing?.includes(name)))errors.push("缺少 "+name);
            else if(env.tools?.some(t=>t.name===name&&t.runtime_status==="failed"))errors.push(name+" 启动验证失败");
          }
        }
      }
      notes.push(mosaic?"检查方案时读取 GeoTIFF 头部并核对投影和范围。":
        mode==="calibrate"?"定标或转换工具按原片类型检查。":"定标、相机工具和辅助数据按所选影像检查。");
      if(issue&&/GDAL|处理环境|科研环境|ISISDATA|未发现 .*定标数据/.test(issue))errors.push(issue);
    }
    const state=errors.length?"需核对":snapshot?(mosaic?"GDAL 头部读取通过":"已检查所需工具"):
      mosaic&&env?.validation?.science_status==="passed"?"模块验证通过，输入待检查":"待检查";
    const kernelsOnly=errors.length&&errors.every(t=>t.includes("缺少 lro/kernels"));
    summary.textContent=kernelsOnly?"处理环境 · 需补充 NAC 姿态或轨道文件":basic.join(" · ")+" · "+state;
    summary.classList.toggle("error",!!errors.length);
    detail.textContent=[...new Set(errors)].map(t=>t+"。").join("")+notes.join("");
    summary.title=detail.textContent;
    if(errors.length&&issue)$("prod-dependencies").open=true;
  }
  $("prod-environment").onclick=()=>open();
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
  function renderSummary(report){
    const setup=report.setup;
    const need=setup.needs_setup;
    const pending=need&&!setup.install&&!setup.data_bytes;
    $("setup-summary").textContent=(pending?"待验证 · ":"")+setup.summary;
    const shortfall=Math.max(0,setup.minimum_free_bytes-report.storage.free_bytes);
    $("setup-fill").textContent=shortfall?"查看补齐方案":setup.install||setup.data_bytes?"一键补齐":"接入并验证";
    $("setup-fill").hidden=!need;
    $("setup-verify").hidden=!report.selected_prefix||need&&!setup.install&&!setup.data_bytes;
    $("setup-verify").classList.toggle("primary",!need);
    const note=[];
    if(need){
      note.push(!setup.install&&!setup.data_bytes?"沿用本机已有组件，无需下载":setup.offline?"使用随包离线资源":"仅检索和下载影像可暂不安装");
      if(setup.estimated_bytes>0)note.push("预计下载 "+humanBytes(setup.estimated_bytes));
      if(setup.minimum_free_bytes>0)note.push("需预留 "+humanBytes(setup.minimum_free_bytes));
      if(shortfall)note.push("还差约 "+humanBytes(shortfall)+"，可在下方接入已有环境");
    }else note.push("观测时段所需的 SPICE 文件可在「数据管理」中按景检查。");
    $("setup-note").textContent=note.join(" · ");
    const low=!running&&need&&shortfall>0;
    const warning=low?"补齐前请先释放空间":report.storage.warning;
    $("setup-storage").textContent=(warning?warning+" · ":"")+"可用空间 "+humanBytes(report.storage.free_bytes);
    $("setup-storage").classList.toggle("error",!!warning);
    $("setup-time").textContent="检测时间 "+new Date(report.checked_at).toLocaleString("zh-CN");
  }
  function renderBasic(report,submitted){
    const setup=report.setup;
    badge(report);
    renderSummary(report);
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
    renderPath("environment-prefix",report.selected_prefix,submitted);
    renderPath("environment-data",report.auxiliary.find(item=>item.name==="ISISDATA")?.path,submitted);
    const candidates=report.candidates||[],picker=$("setup-candidate");
    $("setup-candidate-label").hidden=!candidates.length;
    picker.replaceChildren(new Option("选择本机已有环境",""));
    for(const entry of candidates){
      const spaces=entry.prefix.match(/ +$/)?.[0].length;
      const suffix=spaces?"（末尾 "+spaces+" 个空格）":"";
      picker.add(new Option(entry.prefix+suffix+" · "+entry.tools_found+" 个核心工具",entry.prefix));
    }
    syncCandidate();
    diagnostics(report);
  }
  function renderExtensions(info,submitted){
    $("ext-reset").hidden=!(info.configured||info.error);
    renderPath("ext-directory",info.directory,submitted);
    $("ext-warning").textContent=info.error||"";
    $("ext-intro").textContent="这里只检查文件，不会运行模型。"+(current?"可在命令库中调参并运行。":"打开任务后可在命令库中调参并运行。");
    for(const [key,id] of Object.entries(extFields)){
      renderPath(id,info.bindings[key],submitted);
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
    progress(active,setup||environment?.setup);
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
    const retry=["failed","interrupted"].includes(state.status);
    const problem=staleSetup(plan,setup)||active.retry_issue;
    $("setup-retry").hidden=!retry||!!problem;
    if(retry&&problem)$("setup-job-note").textContent+=($("setup-job-note").textContent?" · ":"")+problem;
    $("setup-retry").onclick=()=>reviewPlan(plan);
  }
  function staleSetup(plan,setup){
    if(plan.kind!=="setup"||!setup)return "";
    if(!setup.needs_setup)return "当前配置已就绪，无需重试旧任务。";
    const changed=["install","offline","source_key","setup_key","fingerprint"].some(
      key=>plan[key]!==undefined&&setup[key]!==undefined&&plan[key]!==setup[key]);
    return changed?"环境或安装来源已变化，请重新生成补齐方案。":"";
  }
  function poll(ticket,retry=true){
    if(!running)return;
    timer=setTimeout(async()=>{
      try{
        const active=await api("environment/active");
        if(ticket!==generation)return;
        const foreground=dialog.open&&page==="basic";
        if(foreground)job(active);
        else progress(active,environment?.setup);
        if(running)poll(ticket);
        else if(foreground)refresh("basic");
        else{
          const report=await api("environment");
          if(ticket===generation)badge(report);
        }
      }catch(error){
        if(ticket!==generation)return;
        if(retry&&running){poll(ticket,false);return;}
        const message=error.message+"，请重新检测以更新进度。";
        if(dialog.open)feedback(message,true);
        else{running=false;unavailable(message);}
      }
    },dialog.open&&page==="basic"?1500:5000);
  }
  async function refresh(target=page,message="",submit=null,submitted=null){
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
        renderExtensions(info,submitted);
      }else{
        // 读取当前任务时服务端会识别失联的安装进程。先恢复状态，再估算剩余空间。
        const active=await api("environment/active");
        if(ticket!==generation)return;
        const report=saved?.setup&&active?.state.status!=="interrupted"?saved:await api("environment");
        if(ticket!==generation)return;
        job(active,report.setup);renderBasic(report,submitted);
        if(running){
          $("setup-summary").textContent="正在准备摄影测量环境";
          $("setup-note").textContent="可关闭此窗口，补齐任务会在后台继续。";
          $("setup-fill").hidden=$("setup-verify").hidden=true;
        }
      }
      poll(ticket);
      base.hidden=ext;extensions.hidden=!ext;
      feedback(ext?"":startupIssue);
      if(!ext)startupIssue="";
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
  function planSpace(value,free){
    const short=Number.isFinite(free)&&free<value.minimum_free_bytes;
    $("dependency-space").hidden=!short;
    $("dependency-execute").hidden=short;
    $("dependency-error").textContent=short?"可用 "+humanBytes(free)+"，还差约 "+
      humanBytes(value.minimum_free_bytes-free)+"。请释放空间后重新检测，或取消并接入已有环境。":"";
    const bulk=["prepare_base","prepare_kplo"].includes(value.kind)&&!value.repair;
    $("dependency-note").textContent=[bulk&&"整组下载体积可能较大。",value.size_note,value.notice].filter(Boolean).join(" ");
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
    $("dependency-plan").textContent=JSON.stringify(value,null,2);
    $("dependency-raw").open=false;
    planSpace(value,environment?.storage?.free_bytes);
    $("dependency-execute").dataset.planId=value.id;
    confirmDialog.showModal();
    confirmDialog.scrollTop=0;
  }
  function open(target="basic"){
    if(!dialog.open){
      savedPaths.clear();
      base.hidden=extensions.hidden=true;
      for(const details of dialog.querySelectorAll("details"))details.open=false;
      dialog.showModal();$("setup-scroll").scrollTop=0;
    }
    return refresh(target);
  }
  async function change(message,success,submit,fields=[]){
    if(loading||!dialog.open||running&&page==="basic")return;
    const submitted=new Map(fields.map(id=>[id,$(id).value]));
    if(await refresh(page,message,submit,submitted)){
      if(fields.some(edited))success="已保存提交时的路径。";
      feedback(success);status(success);
      if($("workspace").dataset.view==="commands-panel")window.commandsUI.open();
    }
  }
  function saveExtensions(payload,message){
    const fields=payload.reset?extensionPaths:"directory" in payload?["ext-directory"]:manualPaths;
    return change("正在检查扩展文件…",message,()=>api("environment/extensions","PUT",payload),fields);
  }
  $("ext-reset").onclick=()=>saveExtensions({reset:true},"扩展组件已恢复自动识别，原文件保留。");
  $("ext-bundle").onsubmit=event=>{
    event.preventDefault();
    saveExtensions({directory:$("ext-directory").value},"已保存扩展包路径，请查看文件状态。");
  };
  $("ext-paths").onsubmit=event=>{
    event.preventDefault();
    const payload=Object.fromEntries(Object.entries(extFields).map(([key,id])=>[key,$(id).value]));
    saveExtensions(payload,"已保存扩展路径，请查看文件状态。");
  };
  for(const id of [...basicPaths,...extensionPaths])$(id).oninput=()=>{
    if(id==="environment-prefix")syncCandidate();
    if(!loading)feedback();
  };
  $("setup-candidate").onchange=event=>{
    if(event.target.value)$("environment-prefix").value=event.target.value;
    $("environment-prefix").oninput();
  };
  $("setup-paths").onsubmit=event=>{
    event.preventDefault();
    const payload={prefix:$("environment-prefix").value,isisdata:$("environment-data").value||null};
    change("正在检查路径…","处理环境配置已保存，原有环境保留。",()=>api("environment/profile","PUT",payload),basicPaths);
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
  $("dependency-space").onclick=async()=>{
    const plan=lastPlan,button=$("dependency-space");
    button.disabled=true;
    try{
      const report=await api("environment");
      if(!confirmDialog.open||plan!==lastPlan)return;
      let problem=staleSetup(plan,report.setup);
      if(!problem&&plan.reuse_environment){
        const latest=await api("environment/jobs/"+plan.id);
        if(!confirmDialog.open||plan!==lastPlan)return;
        if(latest.retry_issue||!latest.plan.reuse_environment||!["failed","interrupted"].includes(latest.state.status))
          problem=latest.retry_issue||"原任务或科研环境已变化，请重新检测后核对方案。";
      }
      badge(report);
      if(dialog.open&&!running)renderSummary(report);
      if(problem){
        $("dependency-execute").hidden=button.hidden=true;
        $("dependency-error").textContent=problem;
        $("dependency-note").textContent="请取消当前方案，回到基础配置重新检测。";
        $("setup-retry").hidden=true;
        $("dependency-cancel").focus();
        return;
      }
      planSpace(plan,report.storage.free_bytes);
      if(button.hidden){
        $("dependency-note").textContent+=" 可用空间已足够，请核对计划后确认。";
        $("dependency-execute").focus();
      }
    }catch(error){
      if(confirmDialog.open&&plan===lastPlan)$("dependency-error").textContent="重新检测失败。"+error.message;
    }finally{button.disabled=false;}
  };
  confirmDialog.addEventListener("cancel",event=>{if($("dependency-execute").disabled)event.preventDefault();});
  $("dependency-execute").onclick=async()=>{
    if(!lastPlan||$("dependency-execute").hidden)return;
    const buttons=confirmDialog.querySelectorAll("button");
    for(const button of buttons)button.disabled=true;
    $("dependency-error").textContent="";
    try{
      await api("environment/jobs/"+lastPlan.id+"/start","POST",lastPlan.reuse_environment?{require_existing:true}:{});
      confirmDialog.close();
      if($("product-dialog").open)$("product-dialog").close();
      await open();
      $("setup-scroll").scrollTop=0;
      status("补齐任务已启动，完成验证后才切换配置。");
    }catch(error){
      // 确认时后端再次核对磁盘，可用空间可能已低于预览时的值。
      const free=error.space_issue?.free_bytes;
      if(Number.isFinite(free)&&free<lastPlan.minimum_free_bytes){
        if(environment?.storage)environment.storage.free_bytes=free;
        if(dialog.open&&!running&&environment?.setup)renderSummary(environment);
        planSpace(lastPlan,free);
        $("dependency-error").textContent="未开始安装。"+$("dependency-error").textContent;
      }else $("dependency-error").textContent=error.message;
      fail(error);
    }finally{
      for(const button of buttons)button.disabled=false;
      if(confirmDialog.open&&!$("dependency-space").hidden)$("dependency-space").focus();
    }
  };
  window.setupUI={open,stop,badge,reviewPlan,requirements,storage,start,unavailable};
})();
