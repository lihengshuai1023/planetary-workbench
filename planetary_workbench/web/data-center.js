"use strict";
(() => {
  const dc = key => $("dc-"+key), aux = key => $("aux-"+key);
  const post = (name, payload={}) => api("data/"+name, "POST", payload);
  const GiB = 1024**3;
  const kinds = {image:"本地影像",download:"下载文件",auxiliary:"辅助数据",spice:"SPICE",
                 intermediate:"中间文件",result:"最终成果",cache:"缓存",other:"其他"};
  const states = {present:"在本机",missing:"缺失",changed:"已变化",unavailable:"不可访问"};
  const bytes = n => {
    if (!Number.isFinite(n)) return "待核对";
    const i = Math.min(4,Math.floor(Math.log(Math.max(1,n))/Math.log(1024)));
    return Number((n/1024**i).toFixed(2))+" "+["B","KiB","MiB","GiB","TiB"][i];
  };
  const date = t => t ? new Date(t).toLocaleString("zh-CN",{hour12:false}) : "暂无记录";
  const btn = (name, callback) => {
    const b=node("button",name); b.type="button"; b.onclick=callback; return b;
  };
  function cell(main, note, cls) {
    const td = node("td", main, cls);
    if (note) td.append(node("small",note));
    return td;
  }
  function row(...cells) {
    const tr=node("tr");
    for (const c of cells) tr.append(c instanceof Node ? c : cell(c));
    return tr;
  }
  function table(headers, rows) {
    const div=node("div",undefined,"dc-table"), t=node("table"), h=t.createTHead().insertRow();
    for (const name of headers) h.append(node("th",name));
    t.createTBody().append(...rows); div.append(t); return div;
  }
  function planTable(headers, items, draw){
    const limit=80;
    if(items.length<=limit)return table(headers,items.map(draw));
    const block=node("div"), tools=node("div",undefined,"dc-line dc-tools"), title=node("span");
    let offset=0;
    const prev=btn("上一页",()=>render(offset-limit)),next=btn("下一页",()=>render(offset+limit));
    tools.append(title,prev,next);
    function render(start){
      offset=start;
      title.textContent=(offset+1)+"–"+Math.min(offset+limit,items.length)+" / "+items.length;
      prev.disabled=!offset;next.disabled=offset+limit>=items.length;
      block.replaceChildren(tools,table(headers,items.slice(offset,offset+limit).map(draw)));
    }
    render(0);return block;
  }
  function note(message="", bad=false) {
    dc("progress").textContent=message; dc("progress").hidden=!message;
    dc("progress").classList.toggle("error",bad);
  }
  let tab="aux", owner=null, generation=0, busy=false, timer=null, indexReady=false, page=null;
  let pendingLoad=null, pageKey="", sourceVersion=0, jobVersion=0, spaceTasks=[];
  const active=ticket=>ticket===generation&&owner===current?.id&&$("workspace").dataset.view==="data-center";
  const chosen=new Set(), dispositions=new Map(), advice=new Set(), leftovers=new Set();
  const cleanupLabels={cache:"可预览清理",kernel:"可回收按景核",locked:"手动锁定",protected:"受保护",companion:"配套记录"};
  let lastFailure="";
  function error(e){lastFailure=e.message;note(e.message,true);fail(e);}
  async function action(label, work){
    if(busy||!active(generation))return;
    const ticket=generation;
    busy=true;dc("refresh").disabled=true;note(label);updateControls();
    try {
      const result=await work(ticket);
      if(active(ticket)){
        note(result||"");
        if(lastFailure&&$("status").textContent===lastFailure)status("");
        lastFailure="";
      }
    }catch(e){if(active(ticket))error(e);}
    finally{
      if(active(ticket)){
        busy=false;dc("refresh").disabled=false;
        const next=pendingLoad;
        pendingLoad=null;
        if(next)reload(next.offset,next.refresh);else updateControls();
      }
    }
  }
  function renderSources(data){
    sourceVersion++;
    const list=aux("sources");list.replaceChildren();
    function line(title, entry, remove=false) {
      const r=node("div",undefined,"dc-source");
      const spaces=entry?.path?.match(/ +$/)?.[0].length;
      const suffix=spaces?"（末尾 "+spaces+" 个空格）":"";
      r.append(node("span",title),node("p",entry?.path?entry.path+suffix:"尚未配置"));
      if(entry?.path){
        const missions=entry.missions?.join(" · ");
        r.append(node("small",missions||"未识别数据组",missions?"":"dc-unknown"));
      }
      if(remove)r.append(btn("取消登记",()=>source("remove",entry.path)));
      list.append(r);
    }
    line("当前 ISISDATA",data.current);
    if(data.previous){
      list.lastChild.append(btn("切回上个目录",()=>{
        if(!confirm("所有任务将切回 "+data.previous+"。已准备的文件保留。确认切换？"))return;
        action("正在切换辅助目录…",async ticket=>{
          const restored=await post("restore",{current:data.current.path,previous:data.previous,confirm:true});
          if(!active(ticket))return;
          window.productionUI?.invalidate();sourceChanged(restored);
          return "已切回 "+restored.current.path;
        });
      }));
    }
    for(const entry of data.roots)line("已登记",entry,true);
    if(data.imports.missions.length)line("手动导入",data.imports);
    if(data.cache.missions.length)line("在线缓存",data.cache);
  }
  function resetPlan(){
    aux("job").hidden=aux("apply").hidden=aux("fill").hidden=aux("stop").hidden=aux("transfer").hidden=true;aux("detail").replaceChildren();
    delete aux("detail").dataset.plan;
    aux("status").textContent="";
  }
  function sourceChanged(data){
    jobVersion++;clearTimeout(timer);
    renderSources(data);resetPlan();jobBusy(false);indexReady=false;
  }
  function source(name,path){
    action("正在检查辅助来源…",async ticket=>{
      const body={path};
      if(name==="import")body.relative_path=aux("relative").value;
      const result=await post(name,body);
      if(!active(ticket))return;
      sourceChanged(result);
      if(name==="add"&&aux("root").value===path)aux("root").value="";
      if(name==="import"){
        if(aux("file").value===path)aux("file").value="";
        if(aux("relative").value===body.relative_path)aux("relative").value="";
      }
      return name==="import"?"已导入副本 · "+result.imported:name==="remove"?"已取消登记，原文件和已启用的目录保留":"已识别并登记本地目录";
    });
  }
  aux("add").onclick=()=>source("add",aux("root").value);
  aux("import").onclick=()=>source("import",aux("file").value);
  let lastStage=aux("stage").value;
  function pipelineIds(){
    if(!owner||owner!==current?.id)return [];
    const ids=window.commandsUI?.pipelineInputs?.();
    return Array.isArray(ids)?[...new Set(ids)]:[];
  }
  function backToPipeline(){
    if(window.commandsUI?.openPipeline)return window.commandsUI.openPipeline();
    window.workbenchView.show("commands-panel");
  }
  let entryTask=null,returnSource=null,failedRun=null,checkOnOpen=false;
  const originLinks={
    local:["workflow-panel","返回任务总览"],
    failed:["results-panel","返回失败记录"],
    production:["production-panel","返回影像处理"],
    pipeline:["commands-panel","返回流程编辑"]
  };
  function auxiliaryHint(){
    const source=aux("input").value,search=source==="online",pipeline=source==="pipeline";
    const failed=source==="failed",production=source==="production",explicit=production||pipeline||failed,locked=aux("input").disabled;
    if(search||failed)aux("stage").value="spice";
    aux("stage").disabled=search||failed||locked;
    const count=failed?failedRun?.snapshot.steps.filter(s=>s.kind==="camera"&&s.tools?.includes("spiceinit")).length:
      pipeline?pipelineIds().length:search?onlinePage?.selected_count:production?window.productionUI.auxiliaryInputs().ids.length:catalogPage?.selected;
    const total=search?onlinePage?.total_loaded:catalogPage?.total;
    const back=dc("aux").querySelector(".panel-heading [data-go]");
    const origin=originLinks[returnSource];
    back.hidden=!origin;
    if(origin){
      [back.dataset.go,back.textContent]=origin;
      back.onclick=returnSource==="pipeline"?backToPipeline:returnSource==="failed"?
        ()=>window.productionUI.showRun(failedRun.id):()=>window.workbenchView.show(origin[0]);
    }
    aux("check").disabled=locked||!count;
    aux("all").hidden=explicit||!total;
    aux("all").textContent="全选 "+(total||0)+" 景";
    aux("all").title="包含全部页，同步到"+(search?"当前检索":"本地输入")+"的勾选";
    aux("conditions").textContent=pipeline?"调整流程输入":production?"调整处理输入":total?"按条件选择":search?"去在线检索":"去本地输入";
    aux("conditions").hidden=failed||explicit&&returnSource===source;
    aux("conditions").disabled=locked;
    aux("all").disabled=explicit||aux("conditions").disabled||count===total;
    if(!count){
      aux("hint").textContent=pipeline?"当前任务没有流程输入。请回到命令库选择影像，再检查辅助数据。":
        production?"本次处理还没有输入。请在影像处理中添加影像，再检查辅助数据。":
        total?"还未勾选影像。可全选或按条件选择，勾选会同步到"+(search?"当前检索。":"本地输入。"):
        search?"请先在线检索并勾选影像，再按观测时间检查核文件。":"请先在本地输入导入并勾选影像，再检查辅助数据。";
      return;
    }
    aux("hint").textContent=(Number.isInteger(count)?"已选 "+count+" 景 · ":"")+
      (failed?"按运行 "+failedRun.id.slice(0,8)+" 中需要初始化的影像检查姿态与轨道，忽略当前目录勾选。":
        search?"按本次检索的观测时间准备核文件。定标需读取本地影像标签。":
        production&&aux("stage").value==="spice"?"可登记含 lro 或 kplo 的目录，或导入单个文件，再检查各景姿态与轨道。":
        "已定标影像跳过定标文件，已有相机表的影像跳过核文件。")+
      (aux("online").checked?" 仅查询缺项，确认后才下载。":" 当前只检查本地。")+
      (pipeline?" 仅检查流程输入，保留本地目录勾选。":production||failed?"":search?" 勾选与当前检索同步。":" 勾选与本地输入同步。");
  }
  function updatedSelection(){resetPlan();auxiliaryHint();}
  aux("conditions").onclick=()=>{
    if(aux("input").value==="pipeline")return backToPipeline();
    if(aux("input").value==="production")return window.workbenchView.show("production-panel");
    const search=aux("input").value==="online";
    if(!(search?onlinePage?.total_loaded:catalogPage?.total))
      return window.workbenchView.show(search?"online-search-panel":"input-panel");
    (search?openOnlineConditions:openCatalogConditions)(updatedSelection);
  };
  aux("all").onclick=async()=>{
    const source=aux("input").value;
    if(!["online","local"].includes(source)||current?.id!==owner)return;
    const ticket=generation;
    aux("all").disabled=aux("conditions").disabled=aux("check").disabled=aux("input").disabled=true;
    try{
      if(source==="online")await markOnlineMatches({},"add");
      else await changeCatalogSelection({all:true});
      if(ticket===generation&&current?.id===owner)resetPlan();
    }catch(e){fail(e);}
    finally{
      if(ticket===generation&&current?.id===owner){
        aux("check").disabled=aux("input").disabled=false;
        auxiliaryHint();
      }
    }
  };
  for(const key of ["input","stage","online"])aux(key).onchange=()=>{
    if(key==="stage")lastStage=aux("stage").value;
    if(key==="input"&&aux("input").value!=="online")aux("stage").value=lastStage;
    if(key==="input"&&(failedRun||aux("input").value==="pipeline"))aux("online").checked=false;
    resetPlan();auxiliaryHint();
  };
  function options(){
    if(current?.id!==owner)throw Error("任务已切换，请重新打开辅助数据");
    const opts={stage:aux("stage").value,online:aux("online").checked};
    if(aux("input").value==="online"){
      if(!onlineSession||onlineBusy)throw Error("请先完成在线检索并勾选需要的影像");
      opts.search_id=onlineSession;
    }else if(aux("input").value==="failed"){
      if(failedRun?.task_id!==owner||failedRun.revision!==current.revision)throw Error("运行版本已变化，请回到运行记录重新检查。");
      opts.run_id=failedRun.id;
    }else if(aux("input").value==="production")opts.image_ids=window.productionUI.auxiliaryInputs().ids;
    else if(aux("input").value==="pipeline"){
      opts.image_ids=pipelineIds();
      if(!opts.image_ids.length)throw Error("请先在命令库选择流程输入");
    }else if(selectionPending)throw Error("本地勾选正在保存，请稍后重试");
    return opts;
  }
  const jobURL = () => "tasks/"+owner+"/auxiliary";
  function sameInputs(plan){
    try{
      const now=options(),was=plan.options;
      return now.stage===was.stage&&now.online===was.online&&now.search_id===was.search_id&&now.run_id===was.run_id&&
        JSON.stringify(now.image_ids)===JSON.stringify(was.image_ids);
    }catch{return false;}
  }
  function jobBusy(running){
    for(const key of ["input","check","online","add","import"])aux(key).disabled=running;
    auxiliaryHint();
  }
  function planDetails(p,job){
    const downloaded=job.status==="done",completed=new Set(job.completed||[]),failed=new Set((job.failures||[]).map(v=>v.relative_path));
    const box=aux("detail");
    box.replaceChildren();
    if(job.failures?.length){
      box.append(node("h4","未完成的文件 · "+job.failures.length+" 个"),
        planTable(["失败文件","影响影像","原因"],job.failures,f=>row(f.relative_path,f.products.join("、"),f.reason)),
        node("p","已缓存的文件将自动复用。检查网络后点击「重新检查剩余项」，或在下方登记含缺项的本地目录。","muted"));
    }
    if(p.blockers.length){
      const notices=node("details");
      notices.open=p.blockers.length<=4;
      notices.append(node("summary","缺项明细 · "+p.blockers.length+" 条"));
      if(p.blockers.length>80)notices.append(planTable(["需处理的缺项"],p.blockers,m=>row(m)));
      else for(const m of p.blockers)notices.append(node("p",m,"warning"));
      box.append(notices);
    }
    for(const m of p.warnings)box.append(node("p",m,"warning"));
    if(p.scenes.length){
      const labels={verified:"覆盖通过",pending:"待核验",missing:"缺失"};
      const validated=downloaded&&!job.result?.cached;
      box.append(planTable(["影像","观测起止时间 UTC","核验结果"],p.scenes,s=>
        row(s.product_id,cell(s.start,s.stop),cell(validated?"覆盖通过":labels[s.status]||s.status,validated?"已核验 CK 与 SPK 完整观测时段":s.detail))));
    }
    if(p.files.length){
      const list=node("details");
      list.open=p.files.length<=10;
      list.append(node("summary","核对文件明细 · "+p.files.length+" 个"),
        planTable(["文件","来源","大小","关联影像"],p.files,f=>{
          const ids=cell(f.products.slice(0,3).join("、"),f.products.length>3?"共 "+f.products.length+" 景":"");
          if(f.products.length>3)ids.title=f.products.join("、");
          const state=f.path?"本地复用":failed.has(f.relative_path)?"失败":downloaded||completed.has(f.relative_path)?"已缓存":f.source==="naif"?"NAIF 下载":"ISIS 下载";
          return row(cell(f.relative_path,f.path,"dc-path"),state,cell(bytes(f.size),f.resumed&&!downloaded?"可续传 "+bytes(f.resumed):""),ids);
        }));
      box.append(list);
    }
  }
  async function poll(ticket,version,retry=false){
    const valid=()=>active(ticket)&&tab==="aux"&&version===jobVersion;
    if(!valid())return;
    const again=ms=>{
      timer=setTimeout(()=>poll(ticket,version,true).catch(e=>{if(valid())error(e);}),ms);
    };
    let job;
    try{job=await api(jobURL());}
    catch(e){
      if(!valid())return;
      if(!retry){jobBusy(false);throw e;}
      // Submitted jobs may still be running. Only retry the read, never the submission.
      aux("job").hidden=false;
      aux("status").textContent="暂时无法读取进度，正在重试。"+e.message;
      again(2500);return;
    }
    if(!valid())return;
    const p=job.plan, running=job.status==="running";
    jobBusy(running);aux("job").hidden=job.status==="idle";aux("apply").hidden=aux("fill").hidden=true;
    aux("status").classList.toggle("error",job.status==="failed");
    aux("status").textContent=job.message||"";
    aux("stop").hidden=!running||job.committing;
    aux("stop").disabled=!!job.stopping;
    aux("stop").textContent=job.stopping?"正在停止…":"停止本批";
    aux("stop").onclick=async()=>{
      if(!valid())return;
      aux("stop").disabled=true;
      try{await api(jobURL()+"/stop","POST",{id:job.run_id});}
      catch(e){if(valid())error(e);}
    };
    const transfer=job.progress;
    aux("transfer").hidden=!running||!transfer;
    if(transfer&&running){
      const meter=aux("progress");
      meter.max=transfer.size;meter.value=transfer.position;
      aux("amount").textContent="  "+bytes(transfer.position)+" / "+bytes(transfer.size)+" · 本批已缓存 "+job.completed.length+" 个";
    }
    if(running){
      again(800);return;
    }
    if(p&&!sameInputs(p)){resetPlan();return;}
    if(["failed","stopped"].includes(job.status)&&aux("online").checked){
      aux("fill").hidden=false;aux("fill").textContent=job.failures?.length?"重新检查剩余项":"重新联网检查";
    }
    if(!p)return;
    if(job.status==="ready"){
      const blocked=p.blockers.length>0,partial=blocked&&p.download_count>0;
      const summary=p.image_count+" 景 · 本地可复用 "+(p.files.length-p.download_count)+" 个文件";
      aux("status").textContent=summary+(p.resumed?" · 断点已保留 "+bytes(p.resumed):"")+(p.download_count?" · 可补齐 "+p.download_count+" 个（"+bytes(p.bytes)+"）":"")+
        (blocked?(p.options.online?" · 尚有无法自动补齐的缺项，可在下方导入本地文件":" · 本地有缺项，联网查询后确认下载"):"");
      aux("fill").hidden=!blocked;
      aux("fill").classList.toggle("primary",blocked&&!partial);
      aux("fill").textContent=p.options.online?"重新联网检查":"联网补齐缺项";
      aux("apply").hidden=blocked?!partial:!p.files.length;
      aux("apply").textContent=partial?"补齐可下载项":p.download_count?"下载补齐并启用":"核验并启用";
      const waiting=!!job.apply_blocked&&!aux("apply").hidden;
      aux("apply").disabled=waiting;
      if(waiting){
        aux("status").textContent+=" · "+job.apply_blocked;
        again(3500);
      }else if(job.retry_apply)aux("status").textContent+=" · "+job.message;
      aux("apply").onclick=()=>{
        if(!valid()||busy||aux("apply").hidden||aux("apply").disabled)return;
        if(!sameInputs(p)){resetPlan();auxiliaryHint();note("输入已更改，请重新检查所需文件。",true);return;}
        const impact=partial?"仍有缺项，仅缓存可下载文件，保留当前 ISISDATA。":"核验通过后可能切换全工作台的 ISISDATA，旧运行续算需恢复原目录。";
        if(!confirm("将准备 "+p.image_count+" 景所需文件，下载 "+p.download_count+" 个（"+bytes(p.bytes)+"）。"+impact+"确认继续？"))return;
        if(!partial)window.productionUI?.invalidate();
        start(partial?"cache":"apply",{id:p.id,confirm:true});
      };
    }
    if(job.status==="done"){
      indexReady=false;
      const data=await api("data/sources");
      if(!valid()||!sameInputs(p))return;
      renderSources(data);
      if((data.current?.path||null)!==job.result.current){resetPlan();return;}
      aux("status").textContent=job.message+(job.result.current?" · "+job.result.current:"");
      if(job.result.cached){aux("fill").hidden=false;aux("fill").textContent="重新联网检查";}
    }
    // 等候生产锁时只刷新状态，保留展开的核文件明细和页码。
    if(job.status==="ready"&&p.id&&aux("detail").dataset.plan===p.id)return;
    aux("detail").dataset.plan=job.status==="ready"&&p.id||"";
    planDetails(p,job);
    if(job.result?.previous)aux("detail").prepend(node("p","原目录保留，可在基础配置中切回 · "+job.result.previous,"muted"));
    if(job.status==="done"&&!job.result.cached&&p.options.run_id&&failedRun){
      const run=failedRun, line=node("div",undefined,"dc-line");
      line.append(node("strong","SPICE 已启用。请检查新方案，旧运行仍按原环境核验。"));
      if(run.snapshot.options.mode==="camera"){
        const load=btn("用原输入准备新方案",async()=>{
          if(!valid()||!sameInputs(p))return;
          load.disabled=true;
          try{await window.productionUI.restoreCamera(run);}
          catch(e){if(valid())error(e);}
          finally{load.disabled=false;}
        });
        load.classList.add("primary");line.append(load);
      }else line.append(btn("前往影像处理",()=>window.workbenchView.show("production-panel")));
      aux("detail").prepend(line);
    }
  }
  function start(name,body){
    if(current?.id!==owner||aux("check").disabled)return;
    action("正在提交…",async ticket=>{
      resetPlan();clearTimeout(timer);
      const payload=body||options(),version=++jobVersion;
      jobBusy(true);
      try{
        await api(jobURL()+"/"+name,"POST",payload);
        await poll(ticket,version,true);
      }catch(e){
        if(ticket===generation&&current?.id===owner)jobBusy(false);
        throw e;
      }
    });
  }
  aux("check").onclick=()=>start("plan");
  aux("fill").onclick=()=>{
    if(busy||aux("check").disabled)return;
    aux("online").checked=true;auxiliaryHint();start("plan");
  };
  function openInputs(source,stage){
    if(!current?.id)return;
    if(source!=="failed"&&failedRun){
      failedRun=null;aux("failed").hidden=true;aux("online").checked=false;
    }
    entryTask=current.id;tab="aux";aux("input").value=source;aux("stage").value=lastStage=stage;
    if(source==="pipeline")aux("online").checked=false;
    window.workbenchView.show("data-center");
  }
  $("prod-aux").onclick=()=>{
    const {mode}=window.productionUI.auxiliaryInputs();
    openInputs("production",mode==="calibrate"?"calibrate":"camera");
  };
  const filters={task_id:"task",kind:"kind",instrument:"instrument",category:"category",stage:"stage",status:"state",cleanup:"cleanup"};
  function moreFilters(show=!dc("extra").hidden){
    const selected=["instrument","category","stage","state"].map(dc).filter(input=>input.value);
    dc("extra").hidden=!show;
    dc("more").setAttribute("aria-expanded",String(show));
    dc("more").textContent=(show?"收起筛选":"更多筛选")+(selected.length?" · "+selected.length:"");
    dc("more").title=selected.map(input=>input.selectedOptions?.[0]?.textContent).join(" · ")||"仪器、产品类型、处理阶段、文件状态";
  }
  dc("more").onclick=()=>moreFilters(dc("extra").hidden);
  function query(offset){
    const model={q:dc("q").value.trim(),offset};
    for(const [key,id] of Object.entries(filters))model[key]=dc(id).value;
    return model;
  }
  function choices(id,label,entries){
    const s=dc(id), value=s.value;
    s.replaceChildren(new Option(label,""));
    for(const v of entries)s.add(new Option(v.name||kinds[v]||v,v.id||v));
    s.value=value;
    if(s.selectedIndex<0)s.selectedIndex=0;
  }
  function chart(container, entries, total){
    container.replaceChildren();
    for(const item of entries){
      const r=node("div",undefined,"dc-chart");
      const bar=node("div"), fill=node("i");
      fill.style.width=(total?100*item.bytes/total:0)+"%";bar.append(fill);
      const label=node("span",item.name||kinds[item.kind]||item.kind);
      label.title=label.textContent+" · "+item.count+" 个文件";
      r.append(label,bar,node("span",bytes(item.bytes))); container.append(r);
    }
    if(!entries.length)container.append(node("p","暂无文件","muted"));
  }
  function summary(s){
    const settings=s.settings;
    window.setupUI?.storage?.(s);
    dc("scanned").textContent="索引更新于 "+date(s.scanned_at);
    dc("refresh").title=dc("scanned").textContent;
    dc("metrics").replaceChildren();
    dc("metrics").classList.toggle("dc-inline",tab==="files");
    if(tab==="files"){
      const count=node("span","已索引 "+s.total.toLocaleString()+" 项"+(s.missing?" · 缺失 "+s.missing+" 项":""));
      const used=node("span","实际占用 "+bytes(s.allocated_bytes));
      used.title="共享文件只计一次。可在「空间与清理」查看明细及缓存上限。";
      dc("metrics").append(count,used,node("span","缓存 "+bytes(s.cache_bytes)),
        node("span","剩余 "+bytes(s.free_bytes)),node("span",dc("scanned").textContent));
    }else for(const [label,value] of [["已索引 · 缺失 "+s.missing+" 项",s.total.toLocaleString()+" 项"],
        ["实际占用 · 共享文件计一次",bytes(s.allocated_bytes)],
        ["缓存 / 容量上限",bytes(s.cache_bytes)+" / "+(settings.cache_limit_bytes?bytes(settings.cache_limit_bytes):"不限")],
        ["工作台磁盘剩余",bytes(s.free_bytes)]]){
      const box=node("div",label);box.append(node("strong",value)); dc("metrics").append(box);
    }
    dc("warnings").replaceChildren(...s.warnings.map(w=>node("p",w,"warning")));
    if(tab!=="space")return;
    chart(dc("kinds"),s.by_kind,s.total_bytes);
    chart(dc("tasks"),s.by_task,s.total_bytes);
    dc("limit").value=settings.cache_limit_bytes/GiB;
    dc("free").value=settings.min_free_bytes/GiB;
    dc("days").value=settings.idle_days;
  }
  const filterKey=()=>JSON.stringify(query(0));
  function updateControls(){
    if(tab==="files")checks();
    if(tab==="space")dc("space").inert=busy||!indexReady;
  }
  function checks(){
    moreFilters();
    const stale=!page||!indexReady||pageKey!==filterKey();
    const disabled=stale||busy;
    dc("rows").inert=disabled;
    for(const box of dc("rows").querySelectorAll("input"))box.disabled=disabled;
    for(const id of ["select-matches","add-matches","select-clean"])dc(id).disabled=busy||!indexReady;
    for(const id of ["preview","kernel","lock","unlock","clear-checked"])dc(id).disabled=disabled||!chosen.size;
    for(const id of ["add-matches","clear-checked"])dc(id).hidden=!chosen.size;
    if(!chosen.size)for(const id of ["kernel","unlock","preview","lock"])dc(id).hidden=true;
    dc("all").disabled=disabled||!page.items.length;
    dc("prev").disabled=disabled||!page.offset;
    dc("next").disabled=disabled||page.offset+page.limit>=page.matched;
    if(stale){
      dc("count").textContent="跨页已选 "+chosen.size;
      dc("select-matches").textContent="筛选并全选";
      dc("help").textContent=busy?"":!indexReady?"请先更新索引。":"请点击「筛选」更新列表，或点击「筛选并全选」。";
      return;
    }
    const counts={cache:0,kernel:0,locked:0,protected:0,companion:0};
    for(const key of chosen)counts[dispositions.get(key)||"protected"]++;
    const hasFilter=Object.entries(query(0)).some(([key,value])=>key!=="offset"&&value);
    dc("count").textContent="匹配 "+page.matched+" 项 · 跨页已选 "+chosen.size;
    dc("select-matches").textContent=hasFilter?"筛选并全选":"跨页全选";
    dc("lock").hidden=chosen.size===counts.locked;
    dc("unlock").hidden=!counts.locked;
    dc("unlock").disabled=busy||!counts.locked;
    dc("kernel").hidden=!counts.kernel;
    dc("kernel").textContent="回收按景核（"+counts.kernel+"）";
    dc("kernel").classList.toggle("primary",!!counts.kernel&&!counts.cache);
    dc("preview").hidden=counts.kernel===chosen.size;
    dc("select-clean").hidden=!page.cleanup_counts.cache;
    dc("see-clean").hidden=!!page.cleanup_counts.cache||!hasFilter;
    dc("preview").classList.toggle("primary",!!counts.cache);
    const totals=Object.entries(chosen.size?counts:page.cleanup_counts).filter(([,n])=>n)
      .map(([key,n])=>cleanupLabels[key]+" "+n+" 项").join(" · ");
    let hint="";
    if(chosen.size){
      if(counts.cache)hint="点击「预览清理」核对文件和可释放空间。";
      else if(counts.kernel)hint="请单独回收按景核，永久清除后才会释放空间。";
      else if(counts.locked)hint="解锁仅移除手动锁。任务和原片仍受保护。";
      else if(counts.companion)hint="配套记录随对应的 PNG 瓦片清理，请选择瓦片。";
      else hint="没有可直接清理的文件。点击「预览清理」查看保护原因和处理办法。";
      if(chosen.size>500)hint+=" 每批最多复核 500 项。";
    }else if(page.matched)hint="表头勾选本页，按条件全选会覆盖所有页。";
    const n=page.items.filter(i=>chosen.has(i.id)).length;
    const hidden=chosen.size-n;
    dc("help").textContent=[hidden?"含本页以外的 "+hidden+" 项":"",totals,hint].filter(Boolean).join("。");
    dc("all").checked=n>0&&n===page.items.length;
    dc("all").indeterminate=n>0&&n<page.items.length;
  }
  function checkbox(item,set,changed){
    const td=cell(), input=node("input");
    input.type="checkbox";input.checked=set.has(item.id);
    input.setAttribute("aria-label","勾选 "+item.path);
    input.onchange=()=>{
      if(input.checked)set.add(item.id);else set.delete(item.id);changed();
    };
    td.onclick=e=>{if(e.target===td)input.click();};
    td.append(input);return td;
  }
  async function inspectRun(link){
    try{
      if(current?.id!==link.task_id){
        if(hasDraft()){
          dc("help").textContent="当前任务有未保存的修改。请先保存，再查看"+link.label+"。";
          return;
        }
        if(!canLeave())return;
        await openTask(link.task_id);
      }
      if(current?.id===link.task_id)await window.productionUI.showRun(link.run_id);
    }catch(e){fail(e);}
  }
  function renderPage(result,key=pageKey){
    page=result;
    pageKey=key;
    const f=page.facets;
    choices("task","全部任务",[...f.tasks].sort((a,b)=>Number(!!a.deleted)-Number(!!b.deleted))
      .map(t=>({...t,name:t.name+" · "+t.id.slice(0,8)})));choices("kind","全部类别",f.kinds);
    choices("category","全部类型",f.categories);choices("instrument","全部仪器",f.instruments);
    choices("stage","全部阶段",f.stages);
    dc("task").title=dc("task").value?dc("task").selectedOptions[0].textContent:"全部任务，含共享与回收站";
    if(key!==filterKey()){reload();return;}
    dc("number").textContent=(Math.floor(page.offset/page.limit)+1)+" / "+Math.max(1,Math.ceil(page.matched/page.limit))+" 页";
    dc("pager").hidden=page.matched<=page.limit;
    const body=dc("rows");body.replaceChildren();
    for(const f of page.items){
      dispositions.set(f.id,f.cleanup);
      const taskNames=f.task_names.join("、")||"未关联",stage=cell(f.stage,kinds[f.kind]),size=cell(bytes(f.size));
      if(f.task_names.length)stage.append(node("small","任务 · "+taskNames,"dc-compact"));
      const usage=node("small",f.use_count+" 次","dc-compact");usage.title="最近使用 · "+date(f.last_used);size.append(usage);
      const explanation=f.cleanup_hint||f.reasons.join("、");
      const protection=cell(states[f.status]+" · "+cleanupLabels[f.cleanup],f.cleanup==="cache"?null:explanation);
      if(f.cleanup==="cache")protection.title=explanation;
      for(const link of f.resume_links||[]){
        const action=btn(f.resume_links.length===1?"查看占用运行":"查看运行 "+link.run_id.slice(0,8),()=>inspectRun(link));
        action.className="link";action.title=link.label;action.setAttribute("aria-label","查看"+link.label);
        protection.insertBefore(action,protection.querySelector("small"));
      }
      const file=cell(f.name,null,"dc-path");
      const path=btn([f.observation,f.path].filter(Boolean).join(" · "),()=>{
        path.setAttribute("aria-expanded",String(path.getAttribute("aria-expanded")!=="true"));
      });
      path.className="dc-file-path";
      path.setAttribute("aria-expanded","false");path.title="展开或收起路径 · "+f.path;
      file.append(path);
      const tid=current?.id,product=f.catalog_links?.[tid];
      if(product){
        const detail=btn("本任务输入详情",async()=>{
          const active=beginProductRead();
          detail.disabled=true;
          try{
            const record=await api("tasks/"+tid+"/products/"+product);
            if(active()&&detail.isConnected&&page===result)showProduct(record);
          }catch(e){if(active()&&detail.isConnected&&page===result)error(e);}
          finally{detail.disabled=false;}
        });
        detail.className="link";detail.setAttribute("aria-label","查看本任务输入详情 "+f.name);
        file.append(detail);
      }
      body.append(row(checkbox(f,chosen,checks),file,
        cell(f.instrument||"—",f.category),stage,taskNames,size,cell(date(f.last_used),f.use_count+" 次"),protection));
    }
    if(!page.items.length){
      const td=cell("未找到匹配的数据，可清空筛选条件或更新索引");td.colSpan=8;body.append(row(td));
    }
    checks();body.closest(".dc-table").scrollTop=0;
  }
  async function load(ticket,refresh=false,offset=0){
    if(!active(ticket))return;
    if(refresh||!indexReady){
      indexReady=false;
      await post("refresh");
      if(!active(ticket))return;
      indexReady=true;chosen.clear();dispositions.clear();dc("groups").replaceChildren();
    }
    if(pendingLoad)return;
    const key=filterKey();
    const currentPage=()=>active(ticket)&&!pendingLoad&&(tab!=="files"||key===filterKey());
    let result=await post("page",query(offset));
    if(!currentPage())return;
    if(offset&&!result.items.length){
      result=await post("page",query(0));
      if(!currentPage())return;
    }
    summary(result.summary);
    if(tab==="files")renderPage(result,key);
    else if(tab==="space"){
      const [list,history]=await Promise.all([post("recommendations"),api("data/history")]);
      if(!active(ticket))return;
      spaceTasks=result.facets?.tasks||[];
      suggestions(list);records(history);
      if(scrollToTrash){scrollToTrash=false;dc("records").open=true;dc("records").scrollIntoView({block:"center"});}
    }
  }
  function reload(offset=0,refresh=false){
    if(busy){
      // 只合并读取请求。清理、锁定等操作不能自动重放。
      pendingLoad={offset,refresh:refresh||pendingLoad?.refresh};
      return;
    }
    action(refresh||!indexReady?"正在更新本地索引…":"正在读取索引…",t=>load(t,refresh,offset));
  }
  dc("refresh").onclick=()=>reload(0,true);
  dc("filter").onsubmit=e=>{e.preventDefault();reload();};
  dc("q").oninput=checks;
  for(const id of Object.values(filters))dc(id).onchange=()=>reload();
  dc("clear").onclick=()=>{dc("filter").reset();moreFilters(false);reload();};
  dc("all").onchange=()=>{
    if(dc("all").disabled)return;
    const checked=dc("all").checked;
    for(const f of page.items) {
      if(!checked)chosen.delete(f.id);
      else chosen.add(f.id);
    }
    renderPage(page);
  };
  dc("clear-checked").onclick=()=>{chosen.clear();renderPage(page);};
  let scrollToTrash=false;
  dc("open-trash").onclick=()=>{scrollToTrash=true;show("space");};
  function seeClean(){
    dc("filter").reset();moreFilters(false);dc("cleanup").value="cache";
    chosen.clear();reload();
  }
  dc("see-clean").onclick=seeClean;
  dc("filter-clean").onclick=()=>{dc("dialog").close();seeClean();};
  for(const mode of ["select-matches","add-matches","select-clean"])dc(mode).onclick=()=>action("正在跨页核对筛选条件…",async ticket=>{
    const key=filterKey();
    const result=await post("page",{...query(0),include_ids:true});
    if(!active(ticket)||pendingLoad)return;
    if(key!==filterKey())return "筛选已更改，未改变勾选。";
    const matches=mode==="select-clean"?result.matches.filter(([,type])=>type==="cache"):result.matches;
    if(matches.length&&mode!=="add-matches")chosen.clear();
    for(const [key,type] of matches){chosen.add(key);dispositions.set(key,type);}
    summary(result.summary);renderPage(result,key);
    return matches.length?"已跨页选中 "+matches.length+" 项，合计勾选 "+chosen.size+" 项":"没有符合条件的项目，已保留原勾选";
  });
  async function syncChosen(ticket){
    if(!chosen.size)return;
    const result=await post("page",{include_ids:true,limit:1});
    if(ticket!==generation)return;
    dispositions.clear();
    for(const [key,type] of result.matches)if(chosen.has(key))dispositions.set(key,type);
    for(const key of chosen)if(!dispositions.has(key))chosen.delete(key);
  }
  dc("prev").onclick=()=>reload(Math.max(0,page.offset-page.limit));
  dc("next").onclick=()=>reload(page.offset+page.limit);
  for(const id of ["lock","unlock"])dc(id).onclick=()=>action("正在更新保护状态…",async ticket=>{
    const ids=[...chosen].filter(key=>id==="lock"||dispositions.get(key)==="locked");
    let count=0;
    try{
      for(let i=0;i<ids.length;i+=1000){
        if(ticket!==generation)return;
        const data=await post("lock",{ids:ids.slice(i,i+1000),locked:id==="lock"});
        count+=data.count;
      }
    }finally{
      if(ticket===generation){await syncChosen(ticket);await load(ticket,false,page.offset);}
    }
    return id==="lock"?"已锁定 "+count+" 项":"已解除手动锁定 "+count+" 项。原片、基础核和续算依赖仍受保护，详见「状态 / 保护原因」。";
  });
  dc("settings").onsubmit=e=>{
    e.preventDefault();
    action("正在保存…",async ticket=>{
      await post("settings",{idle_days:dc("days").valueAsNumber,cache_limit_bytes:Math.round(dc("limit").valueAsNumber*GiB),
                             min_free_bytes:Math.round(dc("free").valueAsNumber*GiB)});
      await load(ticket);return "已更新空间设置和回收建议";
    });
  };
  function scratchList(list){
    const items=list.scratch||[],count=list.scratch_count||0;
    leftovers.clear();
    dc("scratch").hidden=!count;
    const panel=dc("leftovers"),all=dc("leftover-pick"),review=dc("leftover-review");
    panel.replaceChildren();
    if(!count)return;
    dc("leftover-count").textContent=count+" 项"+(count>items.length?" · 显示体积最大的 "+items.length+" 项":"")+
      " · 本批预计可释放 "+bytes(list.scratch_bytes);
    const update=()=>{
      all.textContent=leftovers.size===items.length?"取消全选":"全选临时文件";
      review.disabled=!leftovers.size;
      review.textContent="预览清理"+(leftovers.size?"（"+leftovers.size+"）":"");
    };
    const draw=()=>{
      update();
      panel.replaceChildren(table(["选择","临时文件","所属任务","类型","写入时间","预计释放"],items.map(f=>
        row(checkbox(f,leftovers,update),cell(f.name,f.path,"dc-path"),f.task_names.join("、"),
          f.category,date(f.mtime_ns/1e6),bytes(f.estimated_bytes)))));
    };
    all.onclick=()=>{
      if(leftovers.size===items.length)leftovers.clear();else items.forEach(f=>leftovers.add(f.id));
      draw();
    };
    draw();
  }
  function suggestions(list){
    scratchList(list);
    const items=list.items;
    advice.clear();
    dc("suggest").textContent=list.count+" 项"+(list.count>items.length?" · 显示前 "+items.length+" 项":"")+" · 预计可释放 "+bytes(list.suggested_bytes);
    dc("pick").disabled=!items.length;
    function update(){
      dc("pick").textContent=advice.size===items.length&&items.length?"取消全选":"全选建议";
      dc("review").disabled=!advice.size;
      dc("review").textContent="预览清理"+(advice.size?"（"+advice.size+"）":"");
    }
    const show=()=>{
      update();
      dc("advice").replaceChildren(items.length?table(["选择","缓存文件","原因","最近使用","预计释放"],items.map(f=>
        row(checkbox(f,advice,update),cell(f.name,f.path,"dc-path"),cell(f.reason,"闲置 "+f.idle_days+" 天"),
            cell(date(f.last_used),f.use_count+" 次"),bytes(f.estimated_bytes)))):node("p","暂无可推荐的缓存","muted"));
    };
    dc("pick").onclick=()=>{
      if(advice.size===items.length)advice.clear();else items.forEach(f=>advice.add(f.id));show();
    };
    show();
  }
  dc("duplicates").onclick=()=>action("正在读取同等大小文件并校验内容…",async ticket=>{
    const result=await post("duplicates");
    if(ticket!==generation)return;
    const groups=dc("groups");
    groups.replaceChildren(node("p",result.count+" 组 · 重复内容 "+bytes(result.duplicate_bytes)+" · 跳过 "+result.skipped+
      " 项。重复内容中可能包含受保护文件。"+(result.truncated?"仅展示前 500 项。":"")));
    for(const g of result.groups){
      const detail=node("details");detail.append(node("summary",g.count+" 份 · 每份 "+bytes(g.size)+" · "+g.sha256.slice(0,16)+"…"));
      detail.append(table(["路径","所属任务","保护状态"],g.items.map(f=>row(cell(f.path,"","dc-path"),
        f.task_names.join("、")||"未关联",f.reasons.join("、")||"需预览核验"))));groups.append(detail);
    }
  });
  function records(history){
    dc("log").replaceChildren(history.length ? table(["时间","清理或回收","跳过","释放空间","操作"],history.map(record=>{
      const pending=record.operation==="kernel"&&record.status==="running";
      const td=cell();td.append(btn(pending?"核对并还原":record.trashed_count?"还原 / 永久清除":"查看记录",()=>action("正在读取记录…",async ticket=>{
        const data=await api("data/history/"+record.id);if(ticket===generation)dialog(data,false);
      })));
      const text=pending?"按景核操作中断":record.status==="running"?"上次操作未结束":record.operation==="kernel"?
        "回收站 "+record.trashed_count+" · 已还原 "+record.restored_count+" · 已清除 "+record.removed_count:record.removed_count;
      return row(date(record.created_at),text,record.skipped_count,bytes(record.released_bytes),td);
    })):node("p","尚无清理记录","muted"));
  }
  const limit=500;
  async function previewBatch(ids,kernel=false,fromFiles=true){
    const batch=ids.slice(0,limit);
    if(!batch.length||fromFiles&&(tab!=="files"||pageKey!==filterKey())||!fromFiles&&tab!=="space")return;
    return action("正在核对文件、来源和任务依赖…",async ticket=>{
      const plan=await post(kernel?"kernel-preview":"preview",{ids:batch});
      if(!active(ticket)||pendingLoad)return;
      if(fromFiles&&pageKey!==filterKey())return "筛选已更改，请重新预览。";
      dialog(plan,true,{batch,rest:ids.slice(batch.length),fromFiles});
    });
  }
  function dialog(data,preview,context={}){
    const ticket=generation;
    if(!active(ticket))return;
    const box=dc("dialog"),kernel=data.operation==="kernel",count=data.eligible_count||0;
    const {batch=[],rest=[],fromFiles=false}=context;
    const valid=()=>active(ticket)&&box.open&&(!preview||!fromFiles||pageKey===filterKey());
    box.oncancel=null;
    for(const button of box.querySelectorAll("button"))button.disabled=false;
    const remaining=rest.filter(id=>chosen.has(id));
    const inTrash=kernel&&!preview&&(data.trashed_count||data.status==="running");
    const reasonCounts=new Map();
    for(const i of data.items)if(!i.eligible)reasonCounts.set(i.reason,(reasonCounts.get(i.reason)||0)+1);
    dc("title").textContent=preview?(kernel?"回收本地按景核":"清理预览"):
      (kernel?"本地按景核回收记录":"清理记录")+" · "+date(data.created_at);
    dc("impact").textContent=preview?
      (kernel?"可移入回收站 ":"可清理 ")+count+" 项 · 受保护或跳过 "+data.protected_count+" 项 · "+
        (kernel?"磁盘占用 ":"预计释放 ")+bytes(data.estimated_bytes):
      (kernel?"回收站 "+data.trashed_count+" 项 · 已还原 "+data.restored_count+" 项 · ":"")+
        "清理 "+data.removed_count+" 项 · 跳过 "+data.skipped_count+" 项 · 释放 "+bytes(data.released_bytes);
    const guidance=[];
    if(kernel&&!preview&&data.status==="running")
      dc("impact").textContent="待核实 "+data.items.filter(i=>i.status==="pending").length+" 项 · "+dc("impact").textContent;
    if(remaining.length)guidance.push("本批复核 "+batch.length+" 项，另有 "+remaining.length+" 项需分批核对。");
    if(preview&&!count){
      guidance.push("本批无需执行清理。");
      const common=[...reasonCounts].sort((a,b)=>b[1]-a[1])[0];
      if(common)guidance.push(common[1]+" 项 · "+common[0]);
    }
    if(kernel&&preview&&count)guidance.push("文件大小按内容字节数计算，磁盘按块分配，两者可能不同。移入同盘回收站不会释放空间，核对后还需永久清除。原路径将不可用，请确认其他软件未在使用这些文件。");
    if(inTrash)guidance.push(data.status==="running"?"上次操作中断。请检查磁盘和原路径，再还原本批文件。同名文件不会被覆盖。":
      data.last_action==="restore"?"有文件尚未还原。请按下表提示检查原目录，处理后可重新还原。原目录中的同名文件不会被覆盖。":
      data.last_action==="purge"?"本批仍有文件留在回收站。请先查看下表中的原因，再决定还原或继续清除。":
      "文件仍占用磁盘。可还原到原目录，或稍后在「空间与清理」的回收站中处理。");
    dc("explain").textContent=guidance.join(" ");
    const labels={removed:"已清理",skipped:"已跳过",partial:"部分清理",pending:"待核实",trashed:"在回收站",restored:"已还原"};
    const tasks=tab==="space"?spaceTasks:page?.facets.tasks;
    dc("targets").replaceChildren(table(["文件与配套记录","涉及任务",kernel?"文件大小":"空间","处理结果"],data.items.map(i=>
      row(cell(i.path,i.related_paths?.join("、"),"dc-path"),i.task_ids?.map(k=>tasks?.find(t=>t.id===k)?.name||k).join("、")||"无",
          kernel&&preview&&i.eligible?cell(bytes(i.size),"占用 "+bytes(i.estimated_bytes)):
            bytes(kernel?i.size:preview?i.estimated_bytes:i.released_bytes),cell(preview?(i.eligible?(kernel?"可回收":"可清理"):"保留"):labels[i.status],i.reason))
    )).firstChild);
    dc("targets").scrollTop=0;
    dc("dialog-note").textContent=preview&&count?
      (kernel?"仅移动本批通过核验的本地按景核。":"只删除本批通过复核的临时文件、缓存及配套记录。")+"预览有效至 "+date(data.expires_at):"";
    dc("confirm").hidden=!preview||!count;
    dc("confirm").disabled=!preview||!count;
    dc("confirm").textContent=kernel?"确认移入回收站":"确认清理";
    dc("cancel").hidden=!preview;
    dc("repreview").hidden=true;
    dc("repreview").onclick=()=>{if(valid()){box.close();previewBatch([...batch,...remaining],kernel,fromFiles);}};
    dc("filter-clean").hidden=!preview||!!count||!fromFiles;
    dc("next-batch").hidden=!remaining.length||(preview&&!!count);
    dc("next-batch").textContent="预览下一批（余 "+remaining.length+" 项）";
    dc("next-batch").onclick=()=>{if(valid()&&!busy){box.close();previewBatch(remaining,kernel);}};
    dc("restore-kernels").hidden=!inTrash;
    dc("purge-kernels").hidden=!inTrash||data.status==="running";
    const perform=async(button,name,payload)=>{
      if(!valid()||button.disabled||button.hidden||busy)return;
      const controls=[...box.querySelectorAll("button:not(:disabled)")];
      controls.forEach(b=>b.disabled=true);
      box.oncancel=e=>e.preventDefault();
      dc("dialog-note").textContent="正在复核文件和任务依赖…";
      let report;
      try{
        report=await post(name,{...payload,confirm:true});
      }catch(e){
        if(!valid())return;
        box.oncancel=null;
        for(const b of controls)if(b!==dc("confirm"))b.disabled=false;
        dc("dialog-note").textContent=e.message;
        if(preview){
          dc("confirm").hidden=true;
          dc("repreview").hidden=false;
          dc("dialog-note").textContent+=" 请先核对记录，重新预览后再确认。";
        }
        fail(e);
        return;
      }
      if(!active(ticket))return;
      if(fromFiles)for(const item of report.items){
        if(item.status==="removed"||item.status==="trashed")chosen.delete(item.id);
      }
      dc("groups").replaceChildren();
      // 已执行的回执先落到界面。即使刷新列表失败，也不能退回可重复确认的预览。
      if(box.open)dialog(report,false,context);
      status(kernel?dc("impact").textContent:"已清理 "+report.removed_count+" 项 · 释放 "+bytes(report.released_bytes));
      const actions=["next-batch","restore-kernels","purge-kernels"].map(dc);
      actions.forEach(b=>b.disabled=true);
      await action("正在更新清理后的列表…",async()=>{
        try{
          if(report.refresh_warning)throw Error(report.refresh_warning);
          await syncChosen(ticket);
          await load(ticket);
          // A PNG in this batch may also remove a selected sidecar from a later batch.
          if(active(ticket)&&box.open&&fromFiles&&rest.some(id=>!chosen.has(id)))dialog(report,false,context);
          if(active(ticket)&&box.open&&fromFiles&&report.items.some(i=>i.status==="skipped"&&chosen.has(i.id)))
            dc("explain").textContent+=" 已保留跳过项的勾选，关闭后可继续处理。";
        }catch(e){
          if(!active(ticket))return;
          indexReady=false;
          const message="操作已完成，列表刷新失败。请更新索引后重新勾选。"+e.message;
          if(box.open){
            dc("dialog-note").textContent=message;
            dc("dialog-note").append(" ",btn("更新索引",()=>{
              if(!valid()||busy)return;
              box.close();reload(0,true);
            }));
          }
          throw new Error(message);
        }finally{
          if(active(ticket))actions.forEach(b=>b.disabled=!indexReady);
        }
      });
    };
    dc("confirm").onclick=()=>perform(dc("confirm"),kernel?"kernel-move":"execute",{token:data.token});
    dc("restore-kernels").onclick=()=>perform(dc("restore-kernels"),"kernel-restore",{id:data.id});
    dc("purge-kernels").onclick=()=>{
      if(valid()&&confirm("永久清除本批回收站中的 "+data.trashed_count+" 个按景核？清除后无法还原，后续可能需要重新下载。"))
        perform(dc("purge-kernels"),"kernel-purge",{id:data.id});
    };
    if(!box.open)box.showModal();
  }
  dc("cancel").onclick=()=>dc("dialog").close();
  dc("review").onclick=()=>previewBatch([...advice],false,false);
  dc("leftover-review").onclick=()=>previewBatch([...leftovers],false,false);
  dc("kernel").onclick=()=>previewBatch([...chosen].filter(key=>dispositions.get(key)==="kernel"),true);
  dc("preview").onclick=()=>{
    const ids=[...chosen];
    const weight=key=>({cache:0,companion:1,kernel:2,locked:3,protected:4}[dispositions.get(key)]??5);
    previewBatch(ids.sort((a,b)=>weight(a)-weight(b)));
  };
  const directoryPath=()=>`tasks/${owner}/searches/directory`;
  const inDirectory=ticket=>active(ticket)&&tab==="directory";
  let stoppingDirectory=null;
  function lockDirectory(value){
    for(const b of dc("directory-list").querySelectorAll("button"))b.disabled=value;
  }
  function hidePause(){
    const pause=dc("directory-pause");
    pause.hidden=true;pause.disabled=false;
    delete pause.dataset.request;delete pause.dataset.source;
  }
  const dirName=id=>id==="shadowcam"?"ShadowCam":"LROC NAC";
  const period=([a,b])=>a==="0001-01-01"&&b==="9999-12-31"?"全部日期":
    (a==="0001-01-01"?"最早":a)+" 至 "+(b==="9999-12-31"?"同步时":b);
  function renderDirectory(items){
    const list=dc("directory-list"),ticket=generation;
    list.replaceChildren();
    for(const item of items){
      const block=node("div","","dc-block"),actions=node("div","","dc-line");
      const update=action=>()=>inDirectory(ticket)&&syncDirectory(item,action);
      block.append(node("h3",dirName(item.source)+" · "+item.count.toLocaleString()+" 条产品 · "+bytes(item.bytes)),
        node("p",item.ranges.length?"已核对观测日期 · "+item.ranges.map(period).join("，"):"尚未建立目录"),
        node("p","最近同步 · "+date(item.updated)+"　最新观测 · "+(item.latest||"暂无记录"),"muted"));
      if(item.pending){
        block.append(node("p","待继续 · "+period([item.pending.start,item.pending.end])+" · 已保存 "+item.pending.count+" 条"));
        actions.append(btn("继续同步",update("resume"),"primary"));
      }else if(item.ranges.length){
        if(item.latest)actions.append(btn("增量更新",update("update"),"primary"));
        if(item.ranges.length!==1||item.ranges[0][0]!=="0001-01-01"||item.ranges[0][1]!=="9999-12-31")
          actions.append(btn("补齐缺少的日期",update("fill")));
      }
      actions.append(btn(item.ranges.length||item.pending?"全量重建":"建立完整目录",update("rebuild")));
      block.append(actions);
      list.append(block);
    }
  }
  function nextDirectoryPoll(ticket,posting,delay=900,retry=false){
    timer=setTimeout(()=>pollDirectory(ticket,posting,retry).catch(e=>{if(inDirectory(ticket))error(e);}),delay);
  }
  async function pollDirectory(ticket,posting=false,retry=false){
    if(!inDirectory(ticket))return;
    let progress;
    try{progress=await api(`tasks/${owner}/searches/progress`);}
    catch(e){
      if(!inDirectory(ticket))return;
      note("暂时无法读取目录进度，正在重试。"+e.message,true);
      nextDirectoryPoll(ticket,posting,900,true);
      return;
    }
    if(!inDirectory(ticket))return;
    const pause=dc("directory-pause");
    if(progress.running&&progress.directory_job){
      pause.hidden=false;
      pause.dataset.request=progress.request_id;
      pause.dataset.source=progress.source||"";
      pause.disabled=stoppingDirectory===progress.request_id;
      lockDirectory(true);
      const detail=progress.stage==="index"?"正在建立空间索引 · "+progress.processed+" / "+progress.total:
        (progress.time_batches?"响应较慢，已按日期分批同步":"正在同步元数据")+" · 第 "+progress.requests+" 批 · "+
          "已获取 "+progress.received+(progress.total==null?"":" / "+progress.total)+" 条";
      note(pause.disabled?"正在暂停，等待本批返回…":progress.source?dirName(progress.source)+" · "+detail:"正在连接影像目录…");
      nextDirectoryPoll(ticket,posting);
      return;
    }
    // 同步请求尚在等待回执时，空闲快照不能提前解锁另一批次。
    const {request,source}=pause.dataset;
    hidePause();
    if(posting){
      if(request||retry)note("正在核对目录状态…");
      nextDirectoryPoll(ticket,posting);
    }else if(request){
      // 重访后原请求的回执已失效，须从最新目录确认断点。
      note();
      await loadDirectory(ticket,request===stoppingDirectory?source:null);
    }else{
      if(retry)note();
      lockDirectory(false);
    }
  }
  async function loadDirectory(ticket,pausedSource=null){
    const items=await api(directoryPath());
    if(!inDirectory(ticket))return;
    renderDirectory(items);
    lockDirectory(true);
    if(pausedSource&&items.some(item=>item.source===pausedSource&&item.pending))
      note("已暂停，可点击“继续同步”恢复。");
    await pollDirectory(ticket);
  }
  async function syncDirectory(item,action){
    if(action==="fill"&&!confirm("将获取 "+dirName(item.source)+" 尚未同步的所有日期，可能耗时较久。继续吗？"))return;
    if(action==="rebuild"&&!confirm("将重新获取 "+dirName(item.source)+" 的全部日期元数据。可能耗时较久。"+
      (item.pending?"原同步断点将被替换。":"")+"不会下载影像或修改历史检索。继续吗？"))return;
    const ticket=++generation;
    clearTimeout(timer);
    note("正在连接 SER 目录…");
    lockDirectory(true);
    nextDirectoryPoll(ticket,true,350);
    let pausedSource=null;
    try{
      await api(directoryPath(),"POST",{source:item.source,action});
      if(!inDirectory(ticket))return;
      note(dirName(item.source)+" 目录同步完成。可返回在线检索，使用新目录查询。");
    }catch(e){
      if(!inDirectory(ticket))return;
      if(e.message.includes("已停止"))pausedSource=item.source;
      note(pausedSource?"已暂停。":e.message,!pausedSource);
    }finally{
      if(inDirectory(ticket)){
        clearTimeout(timer);hidePause();
        const next=++generation;
        await loadDirectory(next,pausedSource).catch(e=>{if(inDirectory(next))error(e);});
      }
    }
  }
  dc("directory-pause").onclick=async()=>{
    const b=dc("directory-pause"),ticket=generation,request=b.dataset.request;
    if(!inDirectory(ticket)||!request||b.hidden||b.disabled)return;
    stoppingDirectory=request;b.disabled=true;note("正在暂停，等待本批返回…");
    try{await api(`tasks/${owner}/searches/progress`,"POST",{stop:request});}
    catch(e){
      if(stoppingDirectory===request)stoppingDirectory=null;
      if(inDirectory(ticket)&&b.dataset.request===request){b.disabled=false;error(e);}
    }
  };
  let returnOrder=null,returnProduction=null;
  dc("return-order").onclick=()=>{
    const item=returnOrder;
    returnOrder=null;
    dc("return-order").hidden=true;
    if(item?.task===current?.id)window.computeUI.showOrder(item.id,item.run);
  };
  dc("return-production").onclick=()=>{
    const item=returnProduction;
    if(!item||item.task!==current?.id||!active(generation)||tab!=="space")return;
    returnProduction=null;
    dc("production-space").hidden=true;
    if(item.run)return window.productionUI.showRun(item.run);
    window.workbenchView.show("production-panel");
  };
  function close(){
    generation++;
    clearTimeout(timer);busy=false;pendingLoad=null;
    dc("refresh").disabled=false;
    const box=dc("dialog");
    if(box.open)box.close();
    box.oncancel=null;
    dc("confirm").disabled=true;
  }
  function show(next){
    close();
    if(next!=="space"||returnOrder?.task!==current?.id)returnOrder=null;
    dc("return-order").hidden=!returnOrder;
    if(next!=="space"||returnProduction?.task!==current?.id)returnProduction=null;
    dc("production-space").hidden=!returnProduction;
    if(returnProduction)dc("return-production").textContent=returnProduction.run?
      "返回运行与成果 · "+returnProduction.run.slice(0,8):"返回影像处理";
    tab=next;const ticket=generation;
    note();
    for(const b of document.querySelectorAll("[data-dc]"))b.setAttribute("aria-pressed",String(b.dataset.dc===next));
    for(const id of ["aux","files","space","directory"])dc(id).hidden=tab!==id;
    dc("storage").hidden=dc("refresh").hidden=tab==="aux"||tab==="directory";
    dc("scanned").hidden=tab!=="space";
    $("data-center").scrollTop=0;
    if(tab==="directory"){
      dc("directory-list").replaceChildren();hidePause();
      loadDirectory(ticket).catch(e=>{if(inDirectory(ticket))error(e);});return;
    }
    if(tab!=="aux"){reload();return;}
    resetPlan();jobBusy(false);
    const onError=e=>{if(active(ticket))error(e);};
    const before=sourceVersion,version=++jobVersion;
    api("data/sources").then(data=>{if(active(ticket)&&before===sourceVersion)renderSources(data);})
      .catch(e=>{if(before===sourceVersion)onError(e);});
    const check=checkOnOpen&&aux("input").value==="failed";
    checkOnOpen=false;
    if(check)jobBusy(true);
    poll(ticket,version).then(()=>{
      // 不覆盖正在执行的辅助作业，也不把一次查询许可带到其他来源。
      if(check&&active(ticket)&&version===jobVersion&&tab==="aux"&&!aux("check").disabled)start("plan");
    }).catch(e=>{if(version===jobVersion)onError(e);});
  }
  for(const button of document.querySelectorAll("[data-dc]"))button.onclick=()=>show(button.dataset.dc);
  window.dataCenter={close(){
    returnProduction=null;
    close();
  },openSpace(job){
    returnProduction=null;
    returnOrder={task:job.task_id,id:job.id,run:job.run_id};
    tab="space";window.workbenchView.show("data-center");
  },openProductionSpace(runId=null){
    if(!current?.id||runId!==null&&(typeof runId!=="string"||!runId))return;
    returnOrder=null;
    returnProduction={task:current.id,run:runId};
    scrollToTrash=false;
    // 新入口只读建议，不沿用上次的勾选。即使本次索引读取失败，也不能提交旧建议。
    advice.clear();leftovers.clear();spaceTasks=[];
    dc("advice").replaceChildren();dc("suggest").textContent="";
    dc("pick").textContent="全选建议";dc("review").textContent="预览清理";
    dc("scratch").hidden=dc("pick").disabled=dc("review").disabled=true;
    tab="space";window.workbenchView.show("data-center");
  },openDirectory(){
    tab="directory";window.workbenchView.show("data-center");
  },openCatalog(){
    openInputs("local","camera");
  },openProductionKernels(){
    // A blocked production plan is a new local check, never consent to networking.
    aux("online").checked=false;
    openInputs("production","spice");
  },openRunKernels(run,online){
    if(!run||run.task_id!==current?.id||run.status!=="failed"||run.revision!==current.revision)return;
    failedRun=run;
    aux("failed").hidden=false;
    aux("failed").textContent="失败运行 · "+run.id.slice(0,8);
    checkOnOpen=true;
    aux("online").checked=online===true;
    openInputs("failed","spice");
  },openPipeline(){
    openInputs("pipeline","camera");
  },open(){
    if(failedRun&&(failedRun.task_id!==current.id||failedRun.revision!==current.revision)){
      failedRun=null;checkOnOpen=false;aux("failed").hidden=true;
      if(aux("input").value==="failed"){aux("input").value="local";aux("online").checked=false;}
    }
    if(owner!==current.id){
      owner=current.id;chosen.clear();advice.clear();leftovers.clear();
      if(!checkOnOpen)aux("online").checked=false;
      page=null;pageKey="";dispositions.clear();
      dc("filter").reset();moreFilters(false);
      for(const id of ["rows","advice","leftovers","log","groups"])dc(id).replaceChildren();
      dc("all").indeterminate=dc("all").checked=false;
      dc("pager").hidden=true;
      if(entryTask!==owner){
        aux("input").value="local";aux("stage").value=lastStage="camera";
      }
    }
    returnSource=entryTask===owner?aux("input").value:null;
    entryTask=null;indexReady=false;show(tab);
  }};
})();
