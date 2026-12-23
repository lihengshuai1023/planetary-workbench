"use strict";
(() => {
  const el=id=>$("cq-"+id),panel=$("compute-panel"),dialog=el("dialog"),fields=el("fields");
  const names={linking:"核对上游",blocked:"接续待核对",held:"待启动",ready:"排队中",starting:"准备中",running:"运行中",paused:"已暂停",
    interrupted:"已中断",partial:"部分完成",failed:"失败",stale:"需重新检查",cancelled:"已取消",succeeded:"已完成"};
  const kinds={production:"影像处理",command:"单条命令",pipeline:"自定义流程"};
  const priorityNames=["低","普通","高"];
  const group={linking:"live",blocked:"review",ready:"waiting",held:"waiting",running:"live",starting:"live",paused:"review",failed:"review",
    interrupted:"review",partial:"review",stale:"review",cancelled:"done",succeeded:"done"};
  const amounts=n=>n<1024?n+" MiB":(n/1024).toLocaleString("zh-CN",{maximumFractionDigits:2})+" GiB";
  const summary=r=>`${r.cpu} 核 · 内存 ${amounts(r.ram_mib)} · 磁盘 ${amounts(r.scratch_mib)}${r.gpu?" · 显存 "+amounts(r.vram_mib||512):""}`;
  let owner="",serial=0,epoch=0,timer=0,last=null,submit=null,busy=false,modalTask="";
  function request(action,body,id=current.id){
    return api("tasks/"+id+"/compute"+(action?"/"+action:""),body?"POST":"GET",body);
  }
  function message(text,bad=false){
    el("message").textContent=text;el("message").classList.toggle("error",bad);
  }
  function metric(label,value,hint){
    const box=node("div");
    box.append(node("span",label),node("strong",value),node("span",hint));
    return box;
  }
  function modal(title,description,button,fn){
    ++epoch;
    modalTask=current.id;
    fields.classList.remove("cq-confirm");fields.replaceChildren();
    el("title").textContent=title;el("description").textContent=description;
    el("detail").textContent=el("alert").textContent="";
    submit=fn;
    el("ok").textContent=button;el("ok").disabled=!fn;
    el("ok").hidden=!button;el("back").textContent=button?"取消":"完成";
    if(!dialog.open)dialog.showModal();
    dialog.scrollTop=0;
    return epoch;
  }
  function dismiss(){
    if(dialog.open)dialog.close();
    submit=null;++epoch;
  }
  el("close").onclick=el("back").onclick=dismiss;
  dialog.oncancel=event=>{event.preventDefault();dismiss();};
  el("form").onsubmit=async event=>{
    event.preventDefault();
    if(!submit||modalTask!==current?.id||el("ok").disabled)return;
    const stamp=epoch;
    el("ok").disabled=true;el("alert").textContent="";
    try{
      const text=await submit();
      if(stamp!==epoch||modalTask!==current?.id)return;
      if(text)status(text);
      dismiss();
      await refresh();
    }catch(error){
      if(stamp===epoch)el("alert").textContent=error.message;
    }finally{if(stamp===epoch)el("ok").disabled=false;}
  };
  function field(name,title,values,min,max){
    const label=node("label",title);
    const input=node(name==="priority"?"select":"input");
    input.id="cq-val-"+name;
    if(name==="priority"){
      priorityNames.forEach((name,i)=>input.append(new Option(name,String(i))));
      input.value=String(values[name]);
    }else if(name==="gpu"||name==="protect"){
      label.className="check";input.type="checkbox";input.checked=values[name];label.prepend(input);
    }else{
      input.type="number";input.value=values[name];input.min=min;input.max=max;input.step=1;input.required=true;
      input.oninput=()=>{if(input.isConnected&&input.parentNode.lastElementChild?.tagName==="SMALL"){
        input.parentNode.lastElementChild.textContent=input.value?amounts(+input.value):"";
      }};
    }
    if(input.type!=="checkbox")label.append(input);
    if(name.endsWith("_mib"))label.append(node("small",amounts(+input.value)));
    fields.append(label);
    return input;
  }
  const value=key=>+el("val-"+key).value;
  const spec=()=>({cpu:value("cpu"),ram_mib:value("ram_mib"),scratch_mib:value("scratch_mib"),gpu:el("val-gpu").checked,
    ...(el("val-gpu").checked?{vram_mib:value("vram_mib")}:{})});
  function editFields(info,r,priority){
    field("priority","调度优先级",{priority});field("cpu","CPU 核数",r,1,4096);
    field("ram_mib","内存预留（MiB）",r,512,2**30);
    field("scratch_mib","磁盘预留（MiB）",r,info.minimum.scratch_mib,2**30);
    const gpu=field("gpu",info.auto_gpu?"优先使用 CUDA 显卡":"预留首块 CUDA 显卡",r);
    const memory=field("vram_mib","最低可用显存（MiB）",{vram_mib:r.vram_mib||info.minimum.vram_mib||512},1,2**30);
    gpu.disabled=info.minimum.gpu&&!info.auto_gpu;
    gpu.onchange=()=>{memory.parentNode.hidden=!gpu.checked;memory.disabled=!gpu.checked;};
    gpu.onchange();
    el("detail").textContent=info.rationale+"。CPU 绑定到分配的核心，内存与磁盘预留用于决定何时启动。"+
      (info.auto_gpu?"设备选择为自动。显卡忙、不可用或可用显存不足时，将交给 CPU。":"");
  }
  async function add(kind,payload,onView){
    const id=current.id;
    const body=JSON.parse(JSON.stringify({engine:kind,payload}));
    const stamp=modal("加入计算队列","正在检查版本、输入和资源…","",null);
    try{
      const {info,wait,available}=await request("quote",body,id);
      if(stamp!==epoch||id!==current?.id)return;
      modal("加入计算队列",`${info.title} · ${info.steps} 步\n${info.summary||""}\n${info.task_name} · 版本 ${info.revision} · 加入后等待你确认启动。`,
        "加入待运行项",async()=>{
          await request("add",{...body,resources:spec(),priority:value("priority")},id);
          if(current?.id!==id||epoch!==stamp+1)return;
          modal("已加入计算队列",info.title+" 已保存，尚未运行。你可以继续添加任务，也可以到队列统一启动。","查看队列",async()=>{
            dismiss();onView?.();window.workbenchView.show("compute-panel");
          });
          status("已加入计算队列 · 等待确认启动");
          refresh();
        });
      editFields(info,info.minimum,1);
      if(wait)el("alert").textContent="按建议预留和当前占用估算 · "+wait;
      else if(info.auto_gpu&&info.minimum.gpu&&!available.gpu)el("detail").textContent+=" 按当前占用预计使用 CPU。";
    }catch(error){if(stamp===epoch)el("description").textContent=error.message;}
  }
  el("config").onclick=()=>{
    if(!last)return;
    const {host:h,config:c}=last;
    modal("本机资源设置","设置适用于所有任务的新调度，已运行项继续使用原预留。","保存设置",async()=>{
      await request("configure",{parallel:value("parallel"),cpu:value("cpu"),ram_mib:value("ram_mib"),
        disk_keep_mib:value("disk_keep_mib"),ram_keep_mib:value("ram_keep_mib"),
        gpu:el("val-gpu").checked,protect:el("val-protect").checked});
      return "队列资源设置已保存";
    });
    field("parallel","同时运行数（1–4）",c,1,4);field("cpu",`CPU 核数上限（共 ${h.cpu}）`,c,1,h.cpu);
    field("ram_mib","内存预算（MiB）",c,512,h.ram_mib);
    field("ram_keep_mib","系统内存保留（MiB）",c,512,Math.max(512,h.ram_mib-512));
    field("disk_keep_mib","任务盘保留（MiB）",c,512,h.disk_mib);
    field("gpu","允许调度使用 GPU 的作业",c);
    field("protect","持续低于保留量时，请求暂停本机影像处理",c).parentElement.classList.add("cq-wide");
    el("detail").textContent="启动前会为系统留出内存与磁盘。勾选后，可用量连续 5 秒低于保留值时，优先请求暂停低优先级作业，每次一项。当前子步骤结束后暂停，请手动继续。命令库和计算节点不自动暂停。外部程序仍可能超出预估。";
  };
  const volume=n=>n>=1073741824?(n/1073741824).toFixed(2)+" GiB":n>=1048576?(n/1048576).toFixed(2)+" MiB":Math.ceil(n/1024)+" KiB";
  function routeText(r){
    if(!r)return "";
    const destination=r.transport==="ssh"?`SSH · ${r.alias}（${r.identity}）`:"本机隔离节点";
    return `${destination} · ${r.label} · ${r.files} 个栅格${r.estimate?"，预估上限 ":"，共 "}${volume(r.volume)}`;
  }
  function routeNote(j){
    const r=j.remote;
    if(!r)return "";
    return "\n"+routeText(r)+(r.transport==="ssh"?"\n调度时将发送上述栅格、研究区和处理参数。":"");
  }
  function destination(job){
    const task=current.id;
    const previous=job.remote;
    const choice=node("select"),address=node("input");
    choice.id="cq-location";address.id="cq-alias";address.autocomplete="off";
    choice.add(new Option("本机计算","local"));
    choice.add(new Option("本机隔离节点（测试传输）","isolated"));
    choice.add(new Option("远程节点（SSH）","ssh"));
    choice.value=previous?.transport||"local";
    const first=node("label","计算位置"),second=node("label","已配置的 SSH 主机名");
    address.value=previous?.alias||"";address.placeholder="如 lunar-lab";address.maxLength=64;
    first.append(choice);second.append(address);
    const stamp=modal("选择计算位置",job.info.title+"\n仅适用于「"+job.info.node+"」。前置检查和自动接续的其他作业继续在本机计算。","保存",async()=>{
      if(choice.value==="local"){
        if(previous)await request("node_clear",{id:job.id},task);
        return "本次作业使用本机计算";
      }
      const data={id:job.id,transport:choice.value,alias:choice.value==="ssh"?address.value.trim():""};
      el("detail").textContent="核对程序、数值库和可用空间…";
      try{
        const view=await request("node_check",data,task);
        if(task!==current?.id||stamp!==epoch)return;
        const where=view.route.transport==="ssh"?"确认远程传输范围":"确认隔离计算范围";
        modal(where,routeText(view.route)+"\n"+view.layers+"。同时使用影像编号、月球投影网格、研究区边界和本步参数。","保存位置，暂不启动",async()=>{
          await request("node_set",{...data,approval:view.approval},task);
          return "计算位置已保存，启动作业时生效";
        });
        fields.classList.add("cq-confirm");
        fields.append(node("p",`节点可用 ${volume(view.free)} · 预留至少 ${volume(view.required)}\nGDAL ${view.runtime.gdal} · PROJ ${view.runtime.proj} · NumPy ${view.runtime.numpy}`));
        fields.append(node("pre",view.names.join("\n")));
        el("detail").textContent=(data.transport==="ssh"?"仅使用你信任并获准接收数据的主机。":"全部数据保留在本机。")+
          "节点按临时副本计算，回传后在本机复核。中断后需重新发送这一步的数据。";
      }finally{
        if(stamp===epoch)showHint();
      }
    });
    function showHint(){
      const remote=choice.value==="ssh";
      address.required=remote;second.hidden=!remote;
      first.className=remote?"":"cq-wide";
      el("ok").textContent=choice.value==="local"?"使用本机":"检查节点";
      el("detail").textContent=remote?"请先由管理员配置专用节点并在系统中确认主机身份。检查时仅连接核对环境，工作台不保存登录凭据。":
        choice.value==="local"?"沿用本机环境和资源设置。":"在本机独立进程中走完节点传输和结果复核，额外占用临时空间。";
    }
    choice.onchange=()=>{showHint();el("alert").textContent="";};
    fields.append(first,second);showHint();choice.focus();
  }
  function action(job,op){
    if(busy)return;
    const data={id:job.id,action:op},title=job.info.title;
    const run=async(extra={})=>{
      await request("update",{...data,...extra});
      return title+" · 已提交";
    };
    if((op==="start"||op==="retry")&&job.node_approval)data.node_approval=job.node_approval;
    if(op==="location")return destination(job);
    if(op==="chain"){
      window.computeChain.open(job,request,refresh);
    }else if(op==="detail"){
      const stamp=modal("排队方案",title+" · 正在读取参数…","",null);
      request("detail",{id:job.id}).then(result=>{
        if(stamp!==epoch)return;
        el("description").textContent=title+" · 版本 "+job.info.revision+" · "+job.info.token.slice(0,12)+"\n"+(job.info.summary||"")+routeNote(job);
        fields.classList.add("cq-confirm");
        fields.append(node("pre",JSON.stringify(result.settings,null,2)));
        el("detail").textContent="按加入队列时的配置显示。若需改动，请回到原功能检查新方案。";
      }).catch(error=>{if(stamp===epoch)el("alert").textContent=error.message;});
    }else if(op==="open"){
      if(job.engine==="production")window.productionUI.showRun(job.run_id).catch(fail);
      else window.commandsUI.showRun(job.run_id);
    }else if(op==="edit"){
      modal("调整预留与优先级",title,"保存",()=>run({priority:value("priority"),resources:spec()}));
      editFields(job.info,job.resources,job.priority);
    }else if(op==="remove")modal("移除队列记录",title+"\n运行记录、成果和输入文件均保留。","移除记录",run);
    else if(op==="cancel")modal("取消本次作业",title+"\n已完成的步骤和原始文件将保留。","确认取消",run);
    else if(op==="start"||op==="retry"||op==="continue"){
      const mode=op==="continue"?"核对并接续":op==="start"?"确认启动":job.engine==="command"?"重新运行":"继续运行";
      modal(mode,title+" · "+job.info.steps+" 步"+window.computeChain.summary(job)+"\n"+(job.info.summary||"")+"\n"+summary(job.resources)+(op==="continue"?"":routeNote(job))+"\n启动前将核对输入、参数和环境版本。",mode,run);
    }else direct(run);
  }
  async function direct(fn){
    busy=true;
    const id=current.id;
    try{
      const msg=await fn();
      if(id===current?.id){message(msg);await refresh();}
    }catch(e){if(id===current?.id)message(e.message,true);}
    finally{busy=false;}
  }
  function row(job){
    const {info,status:s}=job;
    const wrap=node("article",undefined,"cq-row");wrap.dataset.id=job.id;
    const about=node("div"),part=node("div"),buttons=node("div",undefined,"button-row");
    const mark=node("strong",names[s]||s);mark.dataset.state=s;
    part.append(mark,node("span",` · ${job.completed} / ${info.steps} 步`,"cq-small"));
    const label=node("button",info.title,"cq-title-link");label.title="查看输入和完整参数";label.dataset.act="detail";label.onclick=()=>action(job,"detail");
    const heading=node("h4");heading.append(label);
    about.append(heading,node("p",info.summary||""),node("p",`${kinds[job.engine]} · 版本 ${info.revision} · ${priorityNames[job.priority]}优先级 · ${new Date(job.created_at).toLocaleString("zh-CN")}`,"cq-small"),
      node("p",summary(job.resources),"cq-small"));
    if(info.auto_gpu&&job.resources.gpu)about.append(node("p",job.assigned?
      job.assigned.gpu?"已分配显卡，实际设备见运行记录":"按自动设置使用 CPU":"显卡不可用时使用 CPU","cq-small"));
    if(job.remote)about.append(node("p",routeText(job.remote),"cq-next"));
    if(job.chain||job.precursor)about.append(node("p",(job.precursor?"承接上一步":"当前阶段")+window.computeChain.summary(job),"cq-next"));
    if(group[s]==="live"){
      const progress=node("progress");progress.max=info.steps;if(job.completed)progress.value=job.completed;
      progress.setAttribute("aria-label",info.title);part.append(node("br"),progress);
    }
    part.append(node("p",job.message));
    if(job.pressure?.shortage&&["running","paused","blocked","interrupted","failed"].includes(s)){
      const label={memory:"内存",disk:"任务盘"};
      const reasons=Object.entries(job.pressure.shortage).map(([k,r])=>label[k]+"可用 "+amounts(r.available)+"，保留 "+amounts(r.minimum));
      part.append(node("p","触发资源保护时 · "+reasons.join(" · "),"cq-caution"));
    }
    if(job.guard&&["running","starting"].includes(s)){
      about.append(node("p","已启用暂停保护 · 保留内存 "+amounts(job.guard.memory)+" / 磁盘 "+amounts(job.guard.disk),"cq-small"));
    }
    if(job.peak_mib>job.resources.ram_mib){
      part.append(node("p","采样峰值超过预留 "+amounts(job.peak_mib-job.resources.ram_mib)+"。再次运行可调高内存预留。","cq-caution"));
    }
    if(job.peak_mib)part.append(node("p",(job.rss_mib?"当前约 "+amounts(job.rss_mib)+" · ":"")+"采样内存峰值约 "+amounts(job.peak_mib),"cq-small"));
    function add(label,op,primary=false){
      const b=node("button",label,primary?"primary":"");
      b.dataset.act=op;b.onclick=()=>action(job,op);b.disabled=!!job.request&&op!=="open"&&!(op==="cancel"&&job.request==="pause");
      buttons.append(b);
    }
    if(s==="held")add("启动","start",true);
    if(s==="held"&&info.follow?.length)add(job.chain?"接续设置":"接续生产","chain");
    if(info.node&&["held","paused","failed","partial","interrupted"].includes(s))add("计算位置","location");
    if(s==="blocked")add("核对并接续","continue");
    if(s==="ready")add("暂缓","hold");
    if(["held","ready","paused","interrupted","partial","failed"].includes(s))add("调整","edit");
    if(["starting","running"].includes(s)&&job.engine!=="command")add(job.request==="pause"?"等待暂停":"暂停","pause");
    if(["paused","interrupted","partial","failed"].includes(s))add(s==="paused"?"继续":"重试","retry",true);
    if(job.run_id)add("运行记录","open");
    if(group[s]==="live"||s==="ready")add("取消","cancel");
    else add("移除记录","remove");
    wrap.append(about,part,buttons);
    return wrap;
  }
  function render(data){
    const {host:h,config:c,active,items}=data;
    const sum=k=>active.reduce((a,b)=>a+b.resources[k],0);
    el("host").replaceChildren(
      metric("队列运行数",active.length+" / "+c.parallel,`已分配 ${sum("cpu")} / ${c.cpu} 核 CPU`),
      metric("可用内存",amounts(h.available_mib),`预留 ${amounts(sum("ram_mib"))} / ${amounts(c.ram_mib)} · 保留 ${amounts(c.ram_keep_mib)}`),
      metric("任务盘可用",amounts(h.free_mib),`预留 ${amounts(sum("scratch_mib"))} · 保留 ${amounts(c.disk_keep_mib)}`),
      metric("GPU",!c.gpu?"已停用":!h.gpu?"未检测到 CUDA":active.some(j=>(j.assigned||j.resources).gpu)?"已预留":"可分配",
        h.gpu?h.gpu.name+" · 可用 "+amounts(h.gpu.available):"CPU 作业可正常排队"));
    const short=[];
    if(h.ram_mib>0&&h.available_mib<c.ram_keep_mib)short.push("系统内存");
    if(h.disk_mib>0&&h.free_mib<c.disk_keep_mib)short.push("任务盘空间");
    const guard=el("pressure");
    guard.hidden=!short.length&&!c.protect;
    guard.textContent=short.length?short.join("、")+"低于保留值，新作业将等待。请释放资源后再继续。":
      "本机影像处理已启用暂停保护。已启动的作业按各自启动时的配置执行。";
    guard.classList.toggle("cq-caution",!!short.length);
    const others=active.filter(j=>j.task_id!==owner);
    el("others").hidden=!others.length;
    el("others").querySelector("div").replaceChildren(...others.map(j=>node("p",j.info.task_name+" · "+j.info.title+" · "+summary(j.resources)+routeNote(j))));
    const n=s=>items.filter(i=>i.status===s).length;
    el("run").disabled=!n("held");el("hold").disabled=!n("ready");
    el("run").textContent="启动待运行项"+(n("held")?"（"+n("held")+"）":"");
    el("summary").textContent=`${n("held")} 项待启动 · ${n("ready")} 项排队 · ${n("paused")} 项暂停`;
    const rows=items.filter(j=>el("filter").value==="all"||group[j.status]===el("filter").value);
    const activeEl=document.activeElement,focused=activeEl.closest(".cq-row");
    el("list").replaceChildren(...(rows.length?rows.map(row):[node("p",items.length?"当前筛选下没有作业。":"还没有加入计算队列的作业。")]));
    if(focused&&activeEl.dataset.act){
      const replacement=[...el("list").children].find(n=>n.dataset.id===focused.dataset.id);
      [...(replacement?.querySelectorAll("button")||[])].find(b=>b.dataset.act===activeEl.dataset.act)?.focus({preventScroll:true});
    }
  }
  function batch(start){
    if(!last||busy)return;
    const jobs=last.items.filter(j=>j.status===(start?"held":"ready"));
    if(!jobs.length)return;
    const fn=async()=>{
      await request("batch",{action:start?"start":"hold",ids:jobs.map(j=>j.id),nodes:Object.fromEntries(jobs.filter(j=>j.node_approval).map(j=>[j.id,j.node_approval]))});
      return `已${start?"安排":"暂缓"} ${jobs.length} 项作业`;
    };
    if(!start){direct(fn);return;}
    modal(`确认启动 ${jobs.length} 项作业`,"范围包含本任务下所有待启动项。已暂停、失败或其他任务的作业不在本次范围内。","启动调度",fn);
    fields.replaceChildren(...jobs.map(j=>node("p",j.info.title+" · "+priorityNames[j.priority]+"优先级"+window.computeChain.summary(j)+"\n"+(j.info.summary||"")+"\n"+summary(j.resources)+routeNote(j))));
    fields.classList.add("cq-confirm");
  }
  el("run").onclick=()=>batch(true);el("hold").onclick=()=>batch(false);
  el("filter").onchange=()=>{if(last)render(last);};
  el("refresh").onclick=()=>refresh();
  function badge(items){
    const n=items.filter(j=>["live","waiting"].includes(group[j.status])).length;
    el("count").textContent=n;el("count").hidden=!n;
  }
  async function checkBadge(){
    const id=current?.id,stamp=serial;
    if(!id||owner)return;
    try{
      const r=await request("badge",{},id);
      if(id!==current?.id||stamp!==serial||owner)return;
      el("count").textContent=r.count;el("count").hidden=!r.count;
      if(r.active)timer=setTimeout(checkBadge,5000);
    }catch{ /* Switching tasks must not interrupt the new view. */ }
  }
  async function refresh(){
    if(!current)return;
    const id=current.id,t=++serial;
    clearTimeout(timer);
    try{
      const next=await request("",undefined,id);
      if(id!==current?.id||t!==serial)return;
      badge(next.items);
      if(owner===id){last=next;render(last);message("");}
      if(["running","ready","starting","linking"].some(s=>next.totals[s]))timer=owner===id?setTimeout(refresh,1750):setTimeout(checkBadge,5000);
    }catch(e){if(owner===id&&t===serial)message(e.message,true);}
  }
  function close(){
    ++serial;clearTimeout(timer);owner="";last=null;dismiss();window.computeChain.close();
    if(current?.id)timer=setTimeout(checkBadge,450);
  }
  function open(){
    close();clearTimeout(timer);owner=current.id;message("");el("list").replaceChildren();refresh();
  }
  function reset(){
    close();el("count").hidden=true;el("filter").value="all";
    el("host").replaceChildren();el("list").replaceChildren();el("others").hidden=true;
    el("run").disabled=el("hold").disabled=true;
  }
  window.computeUI={open,close,add,reset};
})();
