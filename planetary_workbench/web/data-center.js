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
  const chosen=new Set(), advice=new Set();
  function error(e){note(e.message,true);fail(e);}
  async function action(label, work){
    if(busy)return;
    const ticket=generation;
    busy=true;dc("refresh").disabled=true;note(label);
    try {
      const result=await work(ticket);
      if(ticket===generation)note(result||"");
    }catch(e){if(ticket===generation)error(e);}
    finally{if(ticket===generation){busy=false;dc("refresh").disabled=false;}}
  }
  function renderSources(data){
    const list=aux("sources");list.replaceChildren();
    function line(title, entry, remove=false) {
      const r=node("div",undefined,"dc-source");
      r.append(node("span",title),node("p",entry?.path||"尚未配置"),node("small",entry?.missions.join(" · ")||"未识别"));
      if(remove)r.append(btn("取消登记",()=>source("remove",entry.path)));
      list.append(r);
    }
    line("当前 ISISDATA",data.current);
    if(data.previous){
      list.lastChild.append(btn("切回上个目录",()=>{
        if(!confirm("所有任务将切回 "+data.previous+"。已准备的文件保留。确认切换？"))return;
        action("正在切换辅助目录…",async ticket=>{
          const restored=await post("restore",{current:data.current.path,previous:data.previous,confirm:true});
          if(ticket!==generation)return;
          window.productionUI?.invalidate();renderSources(restored);resetPlan();indexReady=false;
          return "已切回 "+restored.current.path;
        });
      }));
    }
    for(const entry of data.roots)line("已登记",entry,true);
    if(data.imports.missions.length)line("手动导入",data.imports);
    if(data.cache.missions.length)line("在线缓存",data.cache);
  }
  function resetPlan(){
    aux("job").hidden=aux("apply").hidden=aux("fill").hidden=true;aux("detail").replaceChildren();
    aux("status").textContent="";
  }
  function source(name,path){
    action("正在检查辅助来源…",async ticket=>{
      const body={path};
      if(name==="import")body.relative_path=aux("relative").value.trim();
      const result=await post(name,body);
      if(ticket!==generation)return;
      renderSources(result);resetPlan();indexReady=false;
      if(name==="add")aux("root").value="";
      if(name==="import"){aux("file").value=aux("relative").value="";}
      return name==="import"?"已导入副本 · "+result.imported:name==="remove"?"已取消登记，原文件和已启用的目录保留":"已识别并登记本地目录";
    });
  }
  aux("add").onclick=()=>source("add",aux("root").value.trim());
  aux("import").onclick=()=>source("import",aux("file").value.trim());
  let lastStage=aux("stage").value;
  function auxiliaryHint(){
    const search=aux("input").value==="online";
    if(search)aux("stage").value="spice";
    aux("stage").disabled=search||aux("check").disabled;
    const count=search?onlinePage?.selected_count:aux("input").value==="production"?window.productionUI.auxiliaryInputs().ids.length:catalogPage?.selected;
    aux("hint").textContent=(Number.isInteger(count)?"已选 "+count+" 景 · ":"")+
      (search?"按本次检索的观测时间准备核文件。定标需读取本地影像标签。":"已定标影像跳过定标文件，已有相机表的影像跳过核文件。")+
      (aux("online").checked?" 仅查询缺项，确认后才下载。":" 当前只检查本地。");
  }
  for(const key of ["input","stage","online"])aux(key).onchange=()=>{
    if(key==="stage")lastStage=aux("stage").value;
    if(key==="input"&&aux("input").value!=="online")aux("stage").value=lastStage;
    resetPlan();auxiliaryHint();
  };
  function options(){
    const opts={stage:aux("stage").value,online:aux("online").checked};
    if(aux("input").value==="online"){
      if(!onlineSession||onlineBusy)throw Error("请先完成在线检索并勾选需要的影像");
      opts.search_id=onlineSession;
    }else if(aux("input").value==="production")opts.image_ids=window.productionUI.auxiliaryInputs().ids;
    else if(selectionPending)throw Error("本地勾选正在保存，请稍后重试");
    return opts;
  }
  const jobURL = () => "tasks/"+current.id+"/auxiliary";
  function jobBusy(running){
    for(const key of ["input","check","online","add","import"])aux(key).disabled=running;
    auxiliaryHint();
  }
  function planDetails(p,downloaded){
    const box=aux("detail");
    box.replaceChildren();
    if(p.blockers.length){
      const notices=node("details");
      notices.open=p.blockers.length<=4;
      notices.append(node("summary","缺项明细 · "+p.blockers.length+" 条"));
      for(const m of p.blockers)notices.append(node("p",m,"warning"));
      box.append(notices);
    }
    for(const m of p.warnings)box.append(node("p",m,"warning"));
    if(p.scenes.length){
      const labels={verified:"覆盖通过",pending:"待核验",missing:"缺失"};
      box.append(planTable(["影像","观测起止时间 UTC","核验结果"],p.scenes,s=>
        row(s.product_id,cell(s.start,s.stop),cell(labels[s.status]||s.status,s.detail))));
    }
    if(p.files.length){
      const list=node("details");
      list.open=p.files.length<=10;
      list.append(node("summary","核对文件明细 · "+p.files.length+" 个"),
        planTable(["文件","来源","大小","关联影像"],p.files,f=>{
          const ids=cell(f.products.slice(0,3).join("、"),f.products.length>3?"共 "+f.products.length+" 景":"");
          if(f.products.length>3)ids.title=f.products.join("、");
          return row(cell(f.relative_path,f.path,"dc-path"),f.path?"本地复用":downloaded?"已下载":f.source==="naif"?"NAIF 下载":"ISIS 下载",bytes(f.size),ids);
        }));
      box.append(list);
    }
  }
  async function poll(ticket){
    if(ticket!==generation||tab!=="aux"||current?.id!==owner)return;
    const job=await api(jobURL());
    if(ticket!==generation)return;
    const p=job.plan, running=job.status==="running";
    jobBusy(running);aux("job").hidden=job.status==="idle";aux("apply").hidden=aux("fill").hidden=true;
    aux("status").classList.toggle("error",job.status==="failed");
    aux("status").textContent=job.message||"";
    if(running){
      timer=setTimeout(()=>poll(ticket).catch(e=>{if(ticket===generation){jobBusy(false);error(e);}}),800);return;
    }
    if(p){
      let valid=false;
      try{valid=JSON.stringify(options())===JSON.stringify(p.options);}catch{}
      if(!valid){resetPlan();return;}
    }
    if(job.status==="failed"&&aux("online").checked){
      aux("fill").hidden=false;aux("fill").textContent="重新联网检查";
    }
    if(!p)return;
    if(job.status==="ready"){
      const blocked=p.blockers.length>0,partial=blocked&&p.download_count>0;
      const summary=p.image_count+" 景 · 本地可复用 "+(p.files.length-p.download_count)+" 个文件";
      aux("status").textContent=summary+(p.download_count?" · 可补齐 "+p.download_count+" 个（"+bytes(p.bytes)+"）":"")+
        (blocked?(p.options.online?" · 尚有无法自动补齐的缺项，可在下方导入本地文件":" · 本地有缺项，联网查询后确认下载"):"");
      aux("fill").hidden=!blocked;
      aux("fill").classList.toggle("primary",blocked&&!partial);
      aux("fill").textContent=p.options.online?"重新联网检查":"联网补齐缺项";
      aux("apply").hidden=blocked?!partial:!p.files.length;
      aux("apply").textContent=partial?"补齐可下载项":p.download_count?"下载补齐并启用":"核验并启用";
      aux("apply").onclick=()=>{
        const note=partial?"仍有缺项，仅缓存可下载文件，保留当前 ISISDATA。":"核验通过后可能切换全工作台的 ISISDATA，旧运行续算需恢复原目录。";
        if(!confirm("将准备 "+p.image_count+" 景所需文件，下载 "+p.download_count+" 个（"+bytes(p.bytes)+"）。"+note+"确认继续？"))return;
        if(!partial)window.productionUI?.invalidate();
        start(partial?"cache":"apply",{id:p.id,confirm:true});
      };
    }
    if(job.status==="done"){
      indexReady=false;
      const data=await api("data/sources");
      if(ticket!==generation)return;
      renderSources(data);
      if((data.current?.path||null)!==job.result.current){resetPlan();return;}
      aux("status").textContent=job.message+(job.result.current?" · "+job.result.current:"");
      if(job.result.cached){aux("fill").hidden=false;aux("fill").textContent="重新联网检查";}
    }
    planDetails(p,job.status==="done");
    if(job.result?.previous)aux("detail").prepend(node("p","原目录保留，可在基础配置中切回 · "+job.result.previous,"muted"));
  }
  function start(name,body){
    action("正在提交…",async ticket=>{
      resetPlan();clearTimeout(timer);
      await api(jobURL()+"/"+name,"POST",body||options());
      await poll(ticket);
    });
  }
  aux("check").onclick=()=>start("plan");
  aux("fill").onclick=()=>{
    if(busy||aux("check").disabled)return;
    aux("online").checked=true;auxiliaryHint();start("plan");
  };
  $("prod-aux").onclick=()=>{
    const {mode}=window.productionUI.auxiliaryInputs();
    tab="aux";aux("input").value="production";aux("stage").value=lastStage=mode==="calibrate"?"calibrate":"camera";
    window.workbenchView.show("data-center");
  };
  const filters={task_id:"task",kind:"kind",instrument:"instrument",category:"category",stage:"stage",status:"state"};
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
    dc("scanned").textContent="索引更新于 "+date(s.scanned_at);
    dc("metrics").replaceChildren();
    for(const [label,value] of [["已索引 · 缺失 "+s.missing+" 项",s.total.toLocaleString()+" 项"],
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
  function checks(){
    dc("count").textContent="匹配 "+page.matched+" 项 · 已勾选 "+chosen.size;
    for(const id of ["preview","lock","unlock","clear-checked"])dc(id).disabled=!chosen.size;
    const n=page.items.filter(i=>chosen.has(i.id)).length;
    dc("all").disabled=!page.items.length;
    dc("all").checked=n>0&&n===page.items.length;
    dc("all").indeterminate=n>0&&n<page.items.length;
  }
  function checkbox(item,set,changed){
    const td=cell(), input=node("input");
    input.type="checkbox";input.checked=set.has(item.id);
    input.setAttribute("aria-label","勾选 "+item.path);
    input.onchange=()=>{
      if(input.checked&&set.size>=500){input.checked=false;note("一次最多勾选 500 项",true);return;}
      if(input.checked)set.add(item.id);else set.delete(item.id);changed();
    };
    td.onclick=e=>{if(e.target===td)input.click();};
    td.append(input);return td;
  }
  function renderPage(result){
    page=result;
    const f=page.facets;
    choices("task","全部任务",f.tasks);choices("kind","全部类别",f.kinds);
    choices("category","全部类型",f.categories);choices("instrument","全部仪器",f.instruments);
    choices("stage","全部阶段",f.stages);
    dc("number").textContent=(Math.floor(page.offset/page.limit)+1)+" / "+Math.max(1,Math.ceil(page.matched/page.limit))+" 页";
    dc("prev").disabled=page.offset===0;dc("next").disabled=page.offset+page.limit>=page.matched;
    const body=dc("rows");body.replaceChildren();
    for(const f of page.items){
      body.append(row(checkbox(f,chosen,checks),cell(f.name,[f.observation,f.path].filter(Boolean).join(" · "),"dc-path"),
        cell(f.instrument||"—",f.category),cell(f.stage,kinds[f.kind]),f.task_names.join("、")||"未关联",
        bytes(f.size),cell(date(f.last_used),f.use_count+" 次"),cell(states[f.status],f.reasons.join("、")||"未锁定")));
    }
    if(!page.items.length){
      const td=cell("未找到匹配的数据，可清空筛选条件或更新索引");td.colSpan=8;body.append(row(td));
    }
    checks();body.closest(".dc-table").scrollTop=0;
  }
  async function load(ticket,refresh=false,offset=0){
    if(refresh||!indexReady){
      await post("refresh");
      if(ticket!==generation)return;
      indexReady=true;chosen.clear();dc("groups").replaceChildren();
    }
    let result=await post("page",query(offset));
    if(offset&&!result.items.length)result=await post("page",query(0));
    if(ticket!==generation)return;
    summary(result.summary);
    if(tab==="files")renderPage(result);
    else if(tab==="space"){
      const [list,history]=await Promise.all([post("recommendations"),api("data/history")]);
      if(ticket!==generation)return;
      suggestions(list);records(history);
    }
  }
  function reload(offset=0,refresh=false){
    action(refresh||!indexReady?"正在更新本地索引…":"正在读取索引…",t=>load(t,refresh,offset));
  }
  dc("refresh").onclick=()=>reload(0,true);
  dc("filter").onsubmit=e=>{e.preventDefault();reload();};
  for(const id of Object.values(filters))dc(id).onchange=()=>reload();
  dc("clear").onclick=()=>{dc("filter").reset();reload();};
  dc("all").onchange=()=>{
    const checked=dc("all").checked;
    for(const f of page.items) {
      if(!checked)chosen.delete(f.id);
      else if(chosen.size<500)chosen.add(f.id);
      else note("一次最多勾选 500 项",true);
    }
    renderPage(page);
  };
  dc("clear-checked").onclick=()=>{chosen.clear();renderPage(page);};
  dc("prev").onclick=()=>reload(Math.max(0,page.offset-page.limit));
  dc("next").onclick=()=>reload(page.offset+page.limit);
  for(const id of ["lock","unlock"])dc(id).onclick=()=>action("正在更新保护状态…",async ticket=>{
    const data=await post("lock",{ids:[...chosen],locked:id==="lock"});
    if(ticket!==generation)return;
    await load(ticket,false,page.offset);
    return (data.locked?"已锁定 ":"已解除手动锁定 ")+data.count+" 项，原片与任务保护仍生效";
  });
  dc("settings").onsubmit=e=>{
    e.preventDefault();
    action("正在保存…",async ticket=>{
      await post("settings",{idle_days:dc("days").valueAsNumber,cache_limit_bytes:Math.round(dc("limit").valueAsNumber*GiB),
                             min_free_bytes:Math.round(dc("free").valueAsNumber*GiB)});
      await load(ticket);return "已更新空间设置和回收建议";
    });
  };
  function suggestions(list){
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
    dc("log").replaceChildren(history.length ? table(["时间","已清理","跳过","释放空间","操作"],history.map(record=>{
      const td=cell();td.append(btn("查看记录",()=>action("正在读取记录…",async ticket=>{
        const data=await api("data/history/"+record.id);if(ticket===generation)dialog(data,false);
      })));
      return row(date(record.created_at),record.status==="running"?"未结束":record.removed_count,record.skipped_count,bytes(record.released_bytes),td);
    })):node("p","尚无清理记录","muted"));
  }
  function dialog(data,preview){
    const box=dc("dialog");
    dc("title").textContent=preview?"清理预览":"清理记录 · "+date(data.created_at);
    dc("impact").textContent=preview?
      "可清理 "+data.eligible_count+" 项 · 受保护或跳过 "+data.protected_count+" 项 · 预计释放 "+bytes(data.estimated_bytes):
      "清理 "+data.removed_count+" 项 · 跳过 "+data.skipped_count+" 项 · 释放 "+bytes(data.released_bytes);
    dc("targets").replaceChildren(table(["文件与配套记录","涉及任务","空间","处理结果"],data.items.map(i=>
      row(cell(i.path,i.related_paths?.join("、"),"dc-path"),i.task_ids?.map(k=>page?.facets.tasks.find(t=>t.id===k)?.name||k).join("、")||"无",
          bytes(preview?i.estimated_bytes:i.released_bytes),cell(preview?(i.eligible?"可清理":"保留"):({removed:"已清理",skipped:"已跳过",partial:"部分清理",pending:"待核实"}[i.status]),i.reason))
    )).firstChild);
    dc("dialog-note").textContent=preview?"只删除通过复核的缓存及配套记录。预览有效至 "+date(data.expires_at):"";
    dc("confirm").hidden=dc("cancel").hidden=!preview;
    dc("confirm").disabled=!data.eligible_count;
    dc("confirm").onclick=async()=>{
      dc("confirm").disabled=true;dc("dialog-note").textContent="正在逐项复核并清理…";
      try{
        const report=await post("execute",{token:data.token,confirm:true});
        indexReady=false;chosen.clear();
        if(box.open)dialog(report,false);
        reload(0);status("已清理 "+report.removed_count+" 项 · 释放 "+bytes(report.released_bytes));
      }catch(e){dc("dialog-note").textContent=e.message;fail(e);}
    };
    if(!box.open)box.showModal();
  }
  dc("cancel").onclick=()=>dc("dialog").close();
  for(const [id,set] of [["review",advice],["preview",chosen]])dc(id).onclick=()=>action("正在核对文件、来源和任务依赖…",async ticket=>{
    const plan=await post("preview",{ids:[...set]});if(ticket===generation)dialog(plan,true);
  });
  function show(next){
    tab=next;const ticket=++generation;
    clearTimeout(timer);busy=false;note();
    for(const b of document.querySelectorAll("[data-dc]"))b.setAttribute("aria-pressed",String(b.dataset.dc===next));
    for(const id of ["aux","files","space"])dc(id).hidden=tab!==id;
    dc("storage").hidden=dc("scanned").hidden=dc("refresh").hidden=tab==="aux";
    $("data-center").scrollTop=0;
    if(tab!=="aux"){reload();return;}
    resetPlan();auxiliaryHint();
    api("data/sources").then(data=>{if(generation===ticket)renderSources(data);}).catch(error);
    poll(ticket).catch(error);
  }
  for(const button of document.querySelectorAll("[data-dc]"))button.onclick=()=>show(button.dataset.dc);
  window.dataCenter={open(){
    if(owner!==current.id){
      owner=current.id;chosen.clear();advice.clear();aux("online").checked=false;
      if(aux("input").value!=="production"){
        aux("input").value="local";aux("stage").value=lastStage="camera";
      }
    }
    indexReady=false;show(tab);
  }};
})();
