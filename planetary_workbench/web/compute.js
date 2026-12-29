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
  const summary=(r,request=null)=>{
    const value=(key,format)=>{
      const current=Number.isFinite(r[key])?format(r[key]):"待核对";
      return Number.isFinite(request?.[key])&&request[key]!==r[key]?current+"（申请 "+format(request[key])+"）":current;
    };
    const gpu=r.gpu?" · GPU "+(r.gpu_index??(request?"编号待核对":"自动分配"))+" · 显存 "+amounts(r.vram_mib||512):
      request?.gpu?(r.gpu===false?" · 申请 GPU，已改用 CPU":" · GPU 分配待核对"):"";
    return value("cpu",n=>n+" 核")+" · 内存 "+value("ram_mib",amounts)+" · 磁盘 "+value("scratch_mib",amounts)+gpu;
  };
  const running=j=>j.status==="running"||j.status==="starting";
  function resourceLine(job){
    // 已结束的记录可能保留上一次分配，不能计作当前占用。
    if(!running(job)||!Number.isFinite(job.assigned?.cpu))return "申请 "+summary(job.resources);
    const assigned={...job.assigned,gpu_index:job.gpu_index??job.assigned.gpu_index};
    return "已分配 "+summary(assigned,job.resources);
  }
  const duration=s=>s<60?Math.max(1,Math.round(s))+" 秒":s<3600?(s/60).toFixed(1)+" 分钟":(s/3600).toFixed(1)+" 小时";
  const forecast=e=>e?`相近规模 · ${e.cpu} 核${e.gpu?" + GPU":""} · ${e.count} 次本机完整作业 · 耗时中位 ${duration(e.elapsed_s)}`+
      (e.count>1?`（${duration(e.min_s)} 至 ${duration(e.max_s)}）`:"")+
      (e.peak_count?` · 采样峰值 P90 约 ${amounts(e.peak_mib)}（${e.peak_count} 次）`:" · 无峰值采样")+
      (e.count<3?" · 样本少，仅供参考":""):"暂无同类完整运行记录";
  const cards=h=>h?.gpus??(h?.gpu?[h.gpu]:[]);
  let owner="",serial=0,epoch=0,timer=0,last=null,submit=null,busy=null,modalTask="";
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
  let pendingLabel="",lockedFields=[];
  function lockSubmission(locked){
    dialog.setAttribute("aria-busy",String(locked));
    el("close").disabled=el("back").disabled=locked;
    el("pending").hidden=!locked;
    if(locked)el("pending").textContent="已提交，暂不能取消或关闭";
    else if(pendingLabel)el("back").textContent="取消";
    // 只恢复本次锁住的控件，保留作业本身的显卡和显存限制。
    if(locked)lockedFields=[...fields.querySelectorAll("input:enabled,select:enabled,button:enabled")];
    for(const field of lockedFields)field.disabled=locked;
    if(!locked)lockedFields=[];
  }
  function modal(title,description,button,fn,pending=""){
    ++epoch;
    modalTask=current.id;
    fields.classList.remove("cq-confirm");fields.replaceChildren();
    pendingLabel=pending;lockSubmission(false);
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
    if(pendingLabel)lockSubmission(false);
    if(dialog.open)dialog.close();
    submit=null;++epoch;
  }
  el("close").onclick=el("back").onclick=dismiss;
  dialog.oncancel=event=>{event.preventDefault();if(!el("back").disabled)dismiss();};
  el("form").onsubmit=async event=>{
    event.preventDefault();
    if(!submit||modalTask!==current?.id||el("ok").disabled)return;
    const stamp=epoch,button=el("ok").textContent;
    el("ok").disabled=true;el("alert").textContent="";
    let timeout;
    if(pendingLabel){
      lockSubmission(true);el("ok").textContent=pendingLabel;
      // A stalled local service must not trap the user in a modal indefinitely.
      timeout=setTimeout(()=>{
        if(stamp!==epoch)return;
        el("pending").textContent="尚未收到回执，关闭不会撤销提交。请稍后核对。";
        el("back").textContent="停止等待";
        el("back").disabled=el("close").disabled=false;
      },15000);
    }
    try{
      const text=await submit();
      if(stamp!==epoch||modalTask!==current?.id)return;
      if(text)status(text);
      dismiss();
      await refresh();
    }catch(error){
      if(stamp===epoch)el("alert").textContent=error.message;
    }finally{
      clearTimeout(timeout);
      if(stamp===epoch){
        if(pendingLabel){lockSubmission(false);el("ok").textContent=button;}
        el("ok").disabled=false;
      }
    }
  };
  function field(name,title,values,min,max){
    const label=node("label",title);
    const input=node(name==="priority"?"select":"input");
    input.id="cq-val-"+name;
    if(name==="priority"){
      priorityNames.forEach((name,i)=>input.append(new Option(name,String(i))));
      input.value=String(values[name]);
    }else if(name==="gpu"||name==="protect"||name==="adaptive"){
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
    ...(el("val-gpu").checked?{vram_mib:value("vram_mib"),
      ...(el("val-card").value?{gpu_index:el("val-card").value}:{})}:{})});
  function editFields(info,r,priority,host,estimate){
    field("priority","调度优先级",{priority});field("cpu","CPU 核数",r,1,4096);
    field("ram_mib","内存预留（MiB）",r,512,2**30);
    field("scratch_mib","磁盘预留（MiB）",r,info.minimum.scratch_mib,2**30);
    const gpu=field("gpu",info.auto_gpu?"优先使用 CUDA 显卡":"预留 CUDA 显卡",r);
    const label=node("label","设备"),card=node("select");
    card.id="cq-val-card";
    card.append(new Option("自动分配空闲显卡",""));
    for(const c of cards(host))card.append(new Option(`GPU ${c.index??0} · ${c.name} · 可用 ${amounts(c.available)}`+
      (c.load==null?"":" · 负载 "+c.load+"%")+(c.wait?" · "+c.wait:""),c.index??"0"));
    if(r.gpu_index&&!cards(host).some(c=>(c.index??"0")===r.gpu_index))card.append(new Option("GPU "+r.gpu_index+" · 当前不可见",r.gpu_index));
    card.value=r.gpu_index??"";
    label.append(card);fields.append(label);
    const memory=field("vram_mib","最低可用显存（MiB）",{vram_mib:r.vram_mib||info.minimum.vram_mib||512},1,2**30);
    gpu.disabled=info.minimum.gpu&&!info.auto_gpu;
    const notice=node("p","","cq-wide");
    notice.setAttribute("role","status");fields.append(notice);
    gpu.onchange=card.onchange=memory.oninput=()=>{
      notice.hidden=label.hidden=card.disabled=memory.parentNode.hidden=memory.disabled=!gpu.checked;
      const selected=cards(host).filter(c=>!card.value||(c.index??"0")===card.value);
      const free=selected.filter(c=>!c.wait&&c.available>=+memory.value);
      const reason=!selected.length?"未检测到所选设备":selected.every(c=>c.wait)?selected[0].wait:
        selected.every(c=>c.total<+memory.value)?"显存预留超过设备容量":"当前可用显存不足";
      notice.textContent=free.length?"当前满足显存预留且未被队列占用 · "+free.map(c=>"GPU "+(c.index??0)).join("、")+"。启动时重新检查。":
        reason+(info.auto_gpu&&!card.value?"，自动分配时可使用 CPU。":"，作业将等待。");
      notice.classList.toggle("cq-caution",!free.length);
    };
    gpu.onchange();
    el("detail").textContent=info.rationale+"。CPU 绑定到分配的核心，内存与磁盘预留用于决定何时启动。"+
      (info.auto_gpu?"自动分配时显卡不可用可改用 CPU，手动指定显卡时等待该卡释放。":"")+
      "\n调整前参考 · "+forecast(estimate);
  }
  function fusionPreview(fusion,info,payload){
    const c=fusion?.chain,p=c?.stages?.[0]?.settings,o=payload.options;
    if(!/^[a-f0-9]{64}$/.test(fusion?.hash)||info.token!==payload.hash||
        !o.camera_solution?.id||o.mode!=="dem"||o.trial||!Array.isArray(o.pairs)||o.pairs.length<2||
        c?.stages?.length!==1||c.stages[0].mode!=="terrain_fusion"||c.pause_before?.length||
        !Array.isArray(c.output_shape)||c.output_shape.length!==2||!c.output_shape.every(n=>Number.isInteger(n)&&n>0)||
        !Number.isFinite(c.estimated_mib)||!Number.isFinite(p?.conflict_m)||p.min_points!==1)
      throw Error("未能确认本次批量 DEM 与融合设置。请重新检查方案。");
    const standby=o.pairs.filter(row=>row.backup_for!=null).length;
    return "主对 "+(o.pairs.length-standby)+" · 备用 "+standby+" · 联合平差 "+o.camera_solution.id.slice(0,8)+
      (o.output_scope==="images"?" · 按影像范围输出":" · 按研究区输出")+
      (o.resolution_m?" · "+o.resolution_m+" m/像元":"")+" · "+c.output_shape.join(" × ")+" 像元\n"+
      "各对 DEM 单独保留，完成后自动融合。跳过未启用的备用对，分支失败时暂停接续。\n"+
      "每格至少 1 个筛后落点"+(p.min_angle?" · 交会角 ≥ "+p.min_angle+"°":"")+
      (p.maximum_sigma!=null?" · 模型高程标准差 ≤ "+p.maximum_sigma+" m":"")+
      " · 冲突阈值 "+p.conflict_m+" m · 不补洞\n"+
      "下方为批量重建预留，融合另预计 "+amounts(c.estimated_mib)+"。如需 DOM，启动前在队列「接续设置」中选到「DOM 择优融合」。";
  }
  async function add(kind,payload,onView,fused=false){
    const id=current.id;
    const body=JSON.parse(JSON.stringify({engine:kind,payload}));
    if(fused)body.fuse_dem=true;
    const title=fused?"批量 DEM → 融合为一幅":"加入计算队列";
    const stamp=modal(title,"正在检查版本、输入和资源…","",null);
    try{
      const {info,wait,available,host,estimate,fusion}=await request("quote",body,id);
      if(stamp!==epoch||id!==current?.id)return;
      const description=fused?fusionPreview(fusion,info,body.payload):info.title+" · "+info.steps+" 步\n"+(info.summary||"");
      modal(title,`${description}\n${info.task_name} · 版本 ${info.revision} · 加入后等待你确认启动。`,
        fused?"批量与融合一起入队":"加入待运行项",async()=>{
          const extra=fused?{fusion_hash:fusion.hash}:{};
          const added=await request("add",{...body,...extra,resources:spec(),priority:value("priority")},id);
          if(current?.id!==id||epoch!==stamp+1)return;
          if(fused){
            const confirmed=added?.id&&added.task_id===id&&added.status==="held"&&added.info?.token===body.payload.hash&&
              added.chain_approval&&JSON.stringify(added.chain)===JSON.stringify(fusion.chain);
            dismiss();el("filter").value="all";window.workbenchView.show("compute-panel");
            if(confirmed)locate=added.id;
            status(confirmed?"批量 DEM 与融合已入队。核对接续设置后，请启动这一项。":
              "未能确认批量 DEM 的融合设置，请先核对队列记录。",!confirmed);
            return;
          }
          modal("已加入计算队列",info.title+" 已保存，尚未运行。你可以继续添加任务，也可以到队列统一启动。","查看此队列项",async()=>{
            dismiss();onView?.();el("filter").value="all";window.workbenchView.show("compute-panel");
            locate=added.id;
          });
          status("已加入计算队列 · 等待确认启动");
          refresh();
        },"正在加入…");
      editFields(info,info.minimum,1,host,estimate);
      if(wait)el("alert").textContent="按建议预留和当前占用估算 · "+wait;
      else if(info.auto_gpu&&info.minimum.gpu&&!available.gpu)el("detail").textContent+=" 按当前占用预计使用 CPU。";
    }catch(error){if(stamp===epoch)el("description").textContent=error.message;}
  }
  async function readLimits(){
    if(!owner||owner!==current?.id)return;
    const id=owner,stamp=modal("本机资源设置","正在读取当前设置…","",null);
    try{
      const data=await request("limits",{},id);
      if(stamp===epoch&&owner===id&&current?.id===id)editLimits(id,data);
    }catch(error){
      if(stamp===epoch)modal("本机资源设置","读取失败 · "+error.message,"重新读取",readLimits);
    }
  }
  el("config").onclick=readLimits;
  function editLimits(id,{host:h,config:c},values=c){
    function show(config){
      if(last){last={...last,host:h,config};render(last);}
    }
    show(c);
    const stamp=modal("本机资源设置","适用于所有任务。正在运行的作业保留原配置。","保存设置",async()=>{
      const desired={parallel:value("parallel"),cpu:value("cpu"),ram_mib:value("ram_mib"),
        disk_keep_mib:value("disk_keep_mib"),ram_keep_mib:value("ram_keep_mib"),
        gpu:el("val-gpu").checked,protect:el("val-protect").checked,adaptive:el("val-adaptive").checked};
      const currentEditor=()=>stamp===epoch&&owner===id&&current?.id===id;
      let saved;
      try{
        saved=await request("configure",{...desired,expected:c},id);
      }catch(error){
        if(!currentEditor())return;
        // A lost reply does not mean the write failed. Verify before offering a retry.
        let latest;
        try{latest=await request("limits",{},id);}
        catch{throw Error("暂时无法确认是否保存。请重新打开设置核对，或稍后重试。");}
        if(!currentEditor())return;
        const keys=Object.keys(desired);
        if(keys.some(k=>latest.config[k]!==desired[k])){
          const changed=keys.filter(k=>latest.config[k]!==c[k]);
          if(!changed.length)throw Error("保存失败 · "+error.message);
          const merged={...latest.config};
          for(const key of keys)if(c[key]===latest.config[key])merged[key]=desired[key];
          editLimits(id,latest,merged);
          for(const key of changed)el("val-"+key).parentElement.classList.add("cq-changed");
          el("alert").textContent="本机设置已变化。已标出最新值，其余改动已保留，请核对后再保存。";
          return;
        }
        saved=latest.config;
      }
      if(currentEditor())show(saved);
      return "队列资源设置已保存";
    },"正在保存…");
    field("parallel","同时运行数（1–4）",values,1,4);field("cpu",`CPU 核数上限（共 ${h.cpu}）`,values,1,h.cpu);
    field("ram_mib","内存预算（MiB）",values,512,h.ram_mib);
    field("ram_keep_mib","系统内存保留（MiB）",values,512,Math.max(512,h.ram_mib-512));
    field("disk_keep_mib","任务盘保留（MiB）",values,512,h.disk_mib);
    field("gpu","允许调度使用 GPU 的作业",values);
    field("adaptive","根据核心、显卡负载和内存峰值动态调度",values).parentElement.classList.add("cq-wide");
    field("protect","内存或磁盘连续 5 秒低于保留量时，请求暂停本机影像处理",values).parentElement.classList.add("cq-wide");
    const note=node("details",undefined,"cq-wide cq-small");
    note.append(node("summary","动态调度和暂停保护如何生效？"),
      node("p","优先分配低负载核心和显卡，每块显卡同时只分配一项。已有作业时，负载低于 85% 的空闲核心不足会暂缓加开。内存按作业预留、采样峰值和相近历史峰值 P90（至少 3 次）中的最大值估算。"),
      node("p","内存或磁盘不足时，从低优先级作业开始，每次请求暂停一项。当前子步骤结束后暂停，需要手动继续。命令库和计算节点不自动暂停。"));
    fields.append(note);
  }
  const volume=n=>n>=1073741824?(n/1073741824).toFixed(2)+" GiB":n>=1048576?(n/1048576).toFixed(2)+" MiB":Math.ceil(n/1024)+" KiB";
  const orderGuard=job=>job.order_stamp?{order_stamp:job.order_stamp}:{};
  function routeText(r){
    if(!r)return "";
    const destination=r.transport==="ssh"?`SSH · ${r.alias||"主机待核对"}${r.identity?"（"+r.identity+"）":""}`:
      r.transport==="isolated"?"本机隔离节点":"原计算节点";
    if(!r.label||!Number.isFinite(r.files)||!Number.isFinite(r.volume))return destination+" · 传输范围待核对";
    const unique=r.wire_files<r.files&&Number.isFinite(r.wire_bytes)?` · 去重后发送 ${r.wire_files} 份，共 ${volume(r.wire_bytes)}`:"";
    return `${destination} · ${r.label} · ${r.files} 个栅格${r.estimate?"，预估上限 ":"，共 "}${volume(r.volume)}${unique}`+
      (r.retry_scope&&Number.isFinite(r.reuse_limit)?` · 允许中断保留（节点总上限 ${volume(r.reuse_limit)}）`:"");
  }
  function routeNote(j){
    const r=j.remote;
    if(!r)return "";
    return "\n"+routeText(r)+(r.transport==="ssh"?"\n调度时将发送上述栅格、研究区和处理参数。":"");
  }
  function destination(job,draft=null){
    const task=current.id;
    const previous=job.remote;
    const choice=node("select"),address=node("input");
    choice.id="cq-location";address.id="cq-alias";address.autocomplete="off";
    choice.add(new Option("本机计算","local"));
    if(job.info.node){
      choice.add(new Option("本机隔离节点（测试传输）","isolated"));
      choice.add(new Option("远程节点（SSH）","ssh"));
    }
    const transport=draft?.transport||previous?.transport;
    choice.value=job.info.node&&["isolated","ssh"].includes(transport)?transport:"local";
    const first=node("label","计算位置"),second=node("label","已配置的 SSH 主机名");
    const staging=node("label","允许发送分段摘要，并在上传中断时暂存已核验的整件和连续 1 MiB 分段，供本项重试","check cq-wide");
    const reuse=node("input");
    reuse.id="cq-node-reuse";reuse.type="checkbox";
    reuse.checked=draft?!!draft.reuse:!!previous?.retry_scope&&!job.node_review;
    staging.prepend(reuse);
    address.value=draft?.alias??previous?.alias??"";address.placeholder="如 lunar-lab";address.maxLength=64;
    first.append(choice);second.append(address);
    const scope=job.info.node?"仅适用于「"+job.info.node+"」。前置检查和自动接续的其他作业继续在本机计算。":
      "旧记录缺少可核对的节点范围。可以改回本机。如需使用节点，请重新检查原方案并加入队列。";
    const stamp=modal("选择计算位置",job.info.title+"\n"+scope,"保存",async()=>{
      if(choice.value==="local"){
        if(previous||job.order_stamp)await request("node_clear",{id:job.id,...orderGuard(job)},task);
        return "本次作业使用本机计算";
      }
      const data={id:job.id,...orderGuard(job),transport:choice.value,alias:choice.value==="ssh"?address.value.trim():""};
      if(choice.value==="ssh"&&reuse.checked)data.reuse=true;
      choice.disabled=address.disabled=reuse.disabled=true;
      el("detail").textContent="核对程序、数值库和可用空间…";
      try{
        const view=await request("node_check",data,task);
        if(task!==current?.id||stamp!==epoch)return;
        const where=view.route.transport==="ssh"?"确认远程传输范围":"确认隔离计算范围";
        const review=modal(where,routeText(view.route)+"\n"+view.layers+"。同时使用影像编号、月球投影网格、研究区边界和本步参数。","保存位置，暂不启动",async()=>{
          await request("node_set",{...data,approval:view.approval},task);
          return "计算位置已保存，启动作业时生效";
        },"正在保存…");
        fields.classList.add("cq-confirm");
        fields.append(node("p",`节点可用 ${volume(view.free)} · 预留至少 ${volume(view.required)} · 回传上限 ${volume(view.receiving_limit)}`));
        if(view.credit)fields.append(node("p","预留量已扣除同一清单中可复用的 "+volume(view.credit)+
          (view.prefix_credit?"，其中分段续传可省 "+volume(view.prefix_credit):"")+"，启动时将再次核实。"));
        const runtime=view.runtime;
        fields.append(node("p",`两端版本一致 · Python ${runtime.python} · GDAL ${runtime.gdal} · PROJ ${runtime.proj} · NumPy ${runtime.numpy} · SciPy ${runtime.scipy}\n协议 v${view.route.protocol} · 节点与环境摘要 ${view.route.signature.slice(0,16)}`));
        fields.append(node("pre",view.names.join("\n")));
        const revise=node("button","修改位置或重新检查");
        revise.type="button";revise.id="cq-node-recheck";
        revise.onclick=()=>{if(review===epoch&&task===current?.id&&!el("ok").disabled)destination(job,data);};
        fields.append(revise);
        el("detail").textContent=(data.transport==="ssh"?"仅使用你信任并获准接收数据的主机。":"全部数据保留在本机。")+
          "本步内相同内容只传一份，空间按完整副本预留。回传后在本机复核。"+
          (view.route.retry_scope?"仅上传中断时暂存，整件和连续 1 MiB 分段可在 24 小时内重试复用。未完成的尾段重传。超时后由下次节点作业或管理员清理。":"未开启中断保留，重试需重传。");
      }finally{
        if(stamp===epoch){choice.disabled=address.disabled=reuse.disabled=false;showHint();}
      }
    });
    function showHint(){
      const remote=choice.value==="ssh";
      pendingLabel=choice.value==="local"?"正在保存…":"";
      address.required=remote;second.hidden=staging.hidden=!remote;
      first.className=remote?"":"cq-wide";
      el("ok").textContent=choice.value==="local"?"使用本机":"检查节点";
      el("detail").textContent=remote?"请先由管理员配置专用节点并在系统中确认主机身份。检查时仅连接核对环境，不保存登录凭据。建立连接遇到临时网络故障时重试一次。":
        choice.value==="local"?"沿用本机环境和资源设置。":"在本机独立进程中走完节点传输和结果复核，额外占用临时空间。";
    }
    // A confirmed retention choice applies only to the same destination.
    address.oninput=()=>{reuse.checked=false;};
    choice.onchange=()=>{reuse.checked=false;showHint();el("alert").textContent="";};
    fields.append(first,second,staging);showHint();choice.focus();
  }
  function retryInfo(job){
    if(job.engine==="command"||!job.run_id)return {
      label:"从头重跑",detail:job.engine==="command"?"单条命令将新建运行，从头执行。":"尚无可接续的运行，将从第一步开始。"
    };
    return {label:"核验断点并继续",detail:job.completed?
      "已完成 "+job.completed+" 步，仅复用核验通过的结果。可在运行记录中查看各步详情。":
      "沿用原运行，核对断点后接续。暂无已完成的整步。"};
  }
  async function savedSteps(job,stamp){
    let detail;
    try{detail=await request("detail",{id:job.id});}
    catch{detail={step_warning:"暂时读不到断点，请在运行记录中核对。"};}
    if(stamp!==epoch||modalTask!==current?.id)return;
    if(detail.step_warning){el("alert").textContent=detail.step_warning;return;}
    if(!detail.saved_steps?.length||job.run_id!==detail.job.run_id)return;
    const steps=node("details",undefined,"cq-wide");
    steps.open=detail.saved_steps.length<=4;
    steps.append(node("summary","已保存步骤 · "+detail.saved_steps.length));
    for(const step of detail.saved_steps)
      steps.append(node("p",step.label+" · "+(step.issue?"已失效，"+step.issue:"启动时核验是否复用"),step.issue?"error":"cq-small"));
    fields.append(steps);
  }
  function action(job,op){
    if(busy||!owner||owner!==current?.id||job.task_id!==owner)return;
    if(op==="storage")return window.dataCenter.openSpace(job);
    const data={id:job.id,action:op,...orderGuard(job)},title=job.info.title;
    if((op==="pause"||op==="cancel")&&group[job.status]==="live")data.attempt=job.attempts;
    const run=async(extra={})=>{
      await request("update",{...data,...extra});
      return title+" · 已提交";
    };
    if((op==="start"||op==="retry")&&job.node_approval)data.node_approval=job.node_approval;
    if((op==="start"||op==="retry")&&job.chain_approval)data.chain_approval=job.chain_approval;
    if(op==="successor"){
      const next=last?.items.find(item=>item.id===job.successor&&item.precursor===job.id&&item.task_id===owner);
      if(!next)return message("未找到关联的下一步，请刷新队列或核对运行记录。",true);
      if(!visible(next))el("filter").value="all";
      locate=next.id;render(last);return;
    }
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
    }else if(op==="review-source"){
      window.productionUI.showRun(job.review_source).catch(fail);
    }else if(op==="output"){
      window.productionUI.showOutput(job.run_id).catch(fail);
    }else if(op==="open"){
      if(job.engine==="production")window.productionUI.showRun(job.run_id).catch(fail);
      else window.commandsUI.showRun(job.run_id);
    }else if(op==="edit"){
      modal("调整预留与优先级",title,"保存",()=>run({priority:value("priority"),resources:spec()}),"正在保存…");
      editFields(job.info,job.resources,job.priority,last?.host,job.remote?null:job.estimate);
    }else if(op==="remove")modal("移除队列记录",title+"\n运行记录、成果和输入文件均保留。","移除记录",run,"正在移除…");
    else if(op==="cancel"){
      const stop=["linking","blocked"].includes(job.status);
      modal(stop?"停止接续":"取消本次作业",title+window.computeChain.summary(job)+
        "\n已完成的步骤和原始文件将保留。"+(job.chain?"后续步骤将停止接续。":""),stop?"确认停止接续":"确认取消",run,"正在提交…");
    }else if(op==="continue"){
      const review=job.chain?.pause_before?.includes(job.chain.stages[0]?.mode);
      modal("核对并接续",title+"（已完成）"+window.computeChain.summary(job)+
        "\n将重新核对本阶段成果、版本和可用空间。"+(review?"通过后，下一步等待你单独复核启动。":"通过后，下一步将自动排队运行。"),
        "核对并接续",run,"正在提交…");
    }else if(op==="start"||op==="retry"){
      const mode=op==="start"?(job.manual_review?"已复核，启动本步":"确认启动"):retryInfo(job).label;
      modal(mode,title+" · "+job.info.steps+" 步"+window.computeChain.summary(job)+"\n"+(job.info.summary||"")+"\n"+summary(job.resources)+routeNote(job)+"\n启动前将核对输入、参数和环境版本。",mode,run,"正在提交…");
      if(op==="retry"){
        el("detail").textContent=retryInfo(job).detail;
        if(job.completed&&job.run_id&&job.engine!=="command")savedSteps(job,epoch);
      }
    }else direct(run);
  }
  async function direct(fn){
    const id=owner,token={};
    busy=token;
    const live=()=>busy===token&&owner===id&&current?.id===id;
    message("正在提交调度请求…");
    const timeout=setTimeout(()=>{
      if(!live())return;
      busy=null;message("暂未收到回执，请刷新队列核对作业状态。",true);
    },15000);
    try{
      const msg=await fn();
      if(live()){message(msg);await refresh();}
    }catch(e){if(live())message(e.message,true);}
    finally{clearTimeout(timeout);if(busy===token)busy=null;}
  }
  function row(job,byId){
    const {info,status:s}=job;
    const wrap=node("article",undefined,"cq-row");wrap.dataset.id=job.id;
    const about=node("div"),part=node("div"),buttons=node("div",undefined,"button-row");
    const mark=node("strong",s==="held"&&(job.manual_review||job.node_review)?"待单独复核":names[s]||s);mark.dataset.state=s;
    part.append(mark,node("span",` · ${job.completed} / ${info.steps} 步`,"cq-small"));
    const label=node("button",info.title,"cq-title-link");label.title="查看输入和完整参数";label.dataset.act="detail";label.onclick=()=>action(job,"detail");
    const heading=node("h4");heading.append(label);
    about.append(heading,node("p",info.summary||""),node("p",`${kinds[job.engine]} · 版本 ${info.revision} · ${priorityNames[job.priority]}优先级 · ${new Date(job.created_at).toLocaleString("zh-CN")}`,"cq-small"),
      node("p",resourceLine(job),"cq-small"));
    if(info.auto_gpu&&job.resources.gpu&&!job.resources.gpu_index&&["held","ready"].includes(s))
      about.append(node("p","显卡不可用时使用 CPU","cq-small"));
    if(job.estimate&&!job.remote)about.append(node("p",forecast(job.estimate),"cq-small"));
    if(job.elapsed_s&&group[s]!=="live")part.append(node("p","本次运行约 "+duration(job.elapsed_s),"cq-small"));
    if(job.remote)about.append(node("p",routeText(job.remote),"cq-next"));
    if(job.node_review&&["held","paused","interrupted","partial","failed"].includes(s))
      about.append(node("p",info.node?"协议已更新，请先在「计算位置」重新检查并确认传输范围。":
        "旧记录无法核对节点范围，请在「计算位置」改回本机。","cq-caution"));
    if(job.chain||job.precursor){
      const stopped=s==="cancelled"||(s==="succeeded"&&job.chain&&!job.successor);
      about.append(node("p",stopped?"已停止接续":(job.precursor?"承接上一步":"当前阶段")+window.computeChain.summary(job),"cq-next"));
    }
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
    if(s==="held"&&job.manual_review&&job.review_source)add("复核上一步成果","review-source");
    if(s==="held"&&!job.node_review)add(job.manual_review?"复核后启动":"启动","start",true);
    if(s==="held"&&info.follow?.length)add(job.chain?"接续设置":"接续生产","chain");
    if((info.node||job.remote)&&["held","paused","failed","partial","interrupted"].includes(s))add("计算位置","location",!!job.node_review);
    if(s==="blocked")add("核对并接续","continue");
    if(s==="linking")add("暂停接续","pause");
    if(s==="ready")add("暂缓","hold");
    if(!job.trial_finished&&["held","ready","paused","interrupted","partial","failed"].includes(s))add("调整","edit");
    if(["starting","running"].includes(s)&&job.engine!=="command")add(job.request==="pause"?"等待暂停":"暂停","pause");
    if(job.trial_finished){
      part.append(node("p","试匹配方法均已执行。请从「运行记录」更换试验窗口或方法。","cq-small"));
    }else if(["paused","interrupted","partial","failed"].includes(s)){
      const retry=retryInfo(job);
      part.append(node("p",retry.detail,"cq-small"));
      if(job.recovery?.wait)part.append(node("p","当前资源检查 · "+job.recovery.wait,"cq-caution"));
      else if(job.recovery&&job.pressure)part.append(node("p","当前资源预留可满足，继续时还会核对断点和输入。","cq-small"));
      if(!job.node_review)add(retry.label,"retry",true);
      if(job.recovery?.check_disk)add("核查任务盘","storage");
    }
    const next=byId.get(job.successor);
    if(next&&next.precursor===job.id&&next.task_id===job.task_id)
      add("转到下一步 · "+(next.status==="held"&&next.manual_review?"待复核":names[next.status]||next.status),"successor");
    if(job.run_id&&job.engine==="production"&&["succeeded","partial","blocked"].includes(s))add("查看成果","output",true);
    if(job.run_id)add("运行记录","open");
    if(s==="linking"||s==="blocked")add("停止接续","cancel");
    else if(group[s]==="live"||s==="ready")add("取消","cancel");
    if(group[s]!=="live"&&s!=="ready")add("移除记录","remove");
    wrap.append(about,part,buttons);
    return wrap;
  }
  let locate=null;
  const visible=job=>el("filter").value==="all"||group[job.status]===el("filter").value;
  const targets=(items,start)=>items.filter(j=>start?j.status==="held"&&!j.manual_review&&!j.node_review:j.status==="ready");
  function emptyQueue(filtered){
    const box=node("section"),tools=node("div",undefined,"button-row");
    box.id="cq-empty";
    if(filtered){
      const clear=node("button","显示全部作业");
      clear.id="cq-show-all";
      clear.onclick=()=>{
        el("filter").value="all";el("filter").onchange();el("filter").focus();
      };
      box.append(node("h3","当前筛选下没有作业"));
      tools.append(clear);
    }else{
      const hasRuns=$("prod-runs").options.length>0;
      const needsInput=!hasRuns&&typeof catalogPage!=="undefined"&&catalogPage?.total===0;
      const prepare=node("button",needsInput?"准备本地输入":"前往影像处理",hasRuns?"":"primary");
      const results=node("button","查看运行与成果",hasRuns?"primary":"");
      prepare.onclick=()=>{
        window.workbenchView.show(needsInput?"input-panel":"production-panel");
        if(needsInput)$("catalog-import").focus();
      };
      results.onclick=()=>window.workbenchView.showResults();
      results.id="cq-results";
      box.append(node("h3","当前任务还没有队列作业"),node("p",
        needsInput?"先导入本地影像，再到「影像处理」检查方案并选择「加入队列」。":
          "直接运行请看「运行与成果」。影像处理检查方案后可选择「加入队列」。"));
      tools.append(prepare,results);
    }
    box.append(tools);
    return box;
  }
  function render(data){
    const {host:h,config:c,items}=data;
    // active 仅含在算项。兼容省略状态或未记录分配量的回执。
    const active=data.active.filter(j=>!j.status||running(j)).map(j=>j.status?j:{...j,status:"running"});
    const sum=k=>active.every(j=>Number.isFinite(j.assigned?.[k]))?active.reduce((a,j)=>a+j.assigned[k],0):null;
    const reserved=n=>n===null?"预留量待核对":"预留 "+amounts(n);
    const cpu=sum("cpu"),gpu=active.every(j=>typeof j.assigned?.gpu==="boolean");
    el("host").replaceChildren(
      metric(c.adaptive?"队列运行数 · 动态":"队列运行数",active.length+" / "+c.parallel,(cpu===null?"已分配核数待核对":`已分配 ${cpu} / ${c.cpu} 核 CPU`)+(c.adaptive?(h.cpu_percent==null?" · 采样中":" · 负载 "+h.cpu_percent+"%"):"")),
      metric("可用内存",amounts(h.available_mib),`${reserved(sum("ram_mib"))} / ${amounts(c.ram_mib)} · 保留 ${amounts(c.ram_keep_mib)}`),
      metric("任务盘可用",amounts(h.free_mib),`${reserved(sum("scratch_mib"))} · 保留 ${amounts(c.disk_keep_mib)}`),
      metric("GPU",!c.gpu?"已停用":!cards(h).length?"未检测到 CUDA":!gpu?"预留量待核对":`${active.filter(j=>j.assigned.gpu).length} / ${cards(h).length} 已预留`,
        cards(h).map(card=>`#${card.index??0} ${card.name} · ${amounts(card.available)} 可用${card.load==null?"":" · 负载 "+card.load+"%"}`).join(" ／ ")||"CPU 作业可正常排队"));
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
    el("others").querySelector("div").replaceChildren(...others.map(j=>node("p",j.info.task_name+" · "+j.info.title+" · "+resourceLine(j)+routeNote(j))));
    const n=s=>items.filter(i=>i.status===s).length;
    const available=targets(items,true).length,ready=targets(items,false).length,checks=n("held")-available;
    el("run").disabled=!available;el("hold").disabled=!ready;
    el("hold").textContent=ready?`暂缓全部排队项（${ready}）`:"暂缓排队项";
    el("run").textContent=available?`启动全部待运行项（${available}）`:"启动待运行项";
    el("summary").textContent=`${available} 项待启动 · ${ready} 项排队 · ${n("paused")} 项暂停`+
      (n("blocked")?" · "+n("blocked")+" 项接续待核对":"")+(checks?" · "+checks+" 项待单独复核":"");
    const rows=items.filter(visible);
    const activeEl=document.activeElement,focused=activeEl.closest(".cq-row");
    el("toolbar").hidden=!items.length;
    if(rows.length){
      const byId=new Map(items.map(job=>[job.id,job]));
      el("list").replaceChildren(...rows.map(job=>row(job,byId)));
    }
    else if(!el("empty")||!!el("show-all")!==!!items.length)
      el("list").replaceChildren(emptyQueue(items.length));
    if(locate){
      const target=[...el("list").children].find(n=>n.dataset.id===locate);
      target?.querySelector("[data-act=detail]")?.focus({preventScroll:true});
      target?.scrollIntoView({block:"nearest"});
      locate=null;
    }else if(focused&&activeEl.dataset.act){
      const replacement=[...el("list").children].find(n=>n.dataset.id===focused.dataset.id);
      [...(replacement?.querySelectorAll("button")||[])].find(b=>b.dataset.act===activeEl.dataset.act)?.focus({preventScroll:true});
    }
  }
  function batch(start){
    if(!last||busy||owner!==current?.id)return;
    const jobs=targets(last.items,start),id=owner;
    if(!jobs.length)return;
    const hidden=jobs.filter(j=>!visible(j)).length;
    const fn=async()=>{
      const approvals=key=>Object.fromEntries(jobs.filter(j=>j[key]).map(j=>[j.id,j[key]]));
      await request("batch",{action:start?"start":"hold",ids:jobs.map(j=>j.id),
        ...(jobs.every(j=>j.order_stamp)?{orders:approvals("order_stamp")}:{}),
        nodes:approvals("node_approval"),chains:approvals("chain_approval")},id);
      return `已${start?"安排":"暂缓"} ${jobs.length} 项作业`;
    };
    if(!start&&!hidden){direct(fn);return;}
    const verb=start?"启动":"暂缓";
    const scope=start?"启动本任务的待运行作业，含暂缓项。需单独复核、已暂停和失败的作业不会启动。":
      "暂缓本任务的排队作业，不影响正在运行的作业。暂缓后可重新启动。";
    modal(`确认${verb} ${jobs.length} 项作业`,scope,`${verb} ${jobs.length} 项`,fn,"正在提交…");
    if(hidden)fields.append(node("div",`当前筛选隐藏了以下 ${hidden} 项作业`,"cq-caution"));
    for(const job of jobs){
      const title=job.info.title+" · "+priorityNames[job.priority]+"优先级";
      fields.append(node("p",title+(start?window.computeChain.summary(job):"")+
        (job.info.summary?"\n"+job.info.summary:"")+(start?"\n"+summary(job.resources)+routeNote(job):"")));
    }
    fields.classList.add("cq-confirm");
  }
  el("run").onclick=()=>batch(true);el("hold").onclick=()=>batch(false);
  el("filter").onchange=()=>{if(last)render(last);};
  el("refresh").onclick=()=>refresh();
  function setBadge(n,attention){
    el("count").textContent=n;el("count").hidden=!n;
    window.workbenchView?.queueAttention(n>0||attention);
    window.timelineUI?.queue(n,attention);
  }
  async function checkBadge(){
    const id=current?.id,stamp=serial;
    if(!id||owner)return;
    try{
      const r=await request("badge",{},id);
      if(id!==current?.id||stamp!==serial||owner)return;
      setBadge(r.count,!!r.attention);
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
      setBadge(next.items.filter(j=>["live","waiting"].includes(group[j.status])).length,
        next.items.some(j=>group[j.status]==="review"));
      if(owner===id){last=next;render(last);message("");}
      if(["running","ready","starting","linking"].some(s=>next.totals[s]))timer=owner===id?setTimeout(refresh,1750):setTimeout(checkBadge,5000);
    }catch(e){if(owner===id&&t===serial)message(e.message,true);}
  }
  function close(){
    locate=null;busy=null;
    ++serial;clearTimeout(timer);owner="";last=null;dismiss();window.computeChain.close();
    if(current?.id)timer=setTimeout(checkBadge,450);
  }
  let opening;
  function open(){
    resetView();clearTimeout(timer);owner=current.id;opening=refresh();
  }
  function resetView(){
    close();message("");
    el("host").replaceChildren();el("list").replaceChildren();el("others").hidden=el("pressure").hidden=true;
    el("summary").textContent="";el("toolbar").hidden=true;
    el("hold").textContent="暂缓排队项";el("run").textContent="启动待运行项";
    el("run").disabled=el("hold").disabled=true;
  }
  function reset(){
    resetView();setBadge(0,false);el("filter").value="all";
  }
  async function showOrder(id,runId){
    const task=current.id;
    el("filter").value="all";
    window.workbenchView.show("compute-panel");
    if(owner!==task)return;
    // 旧的已完成作业可能不在队列首页，此时仍可按编号查看原方案。
    const stamp=epoch;
    try{
      const [{job}]=await Promise.all([request("detail",{id},task),opening]);
      if(stamp!==epoch||owner!==task||current?.id!==task)return;
      if(job.task_id!==task||job.id!==id||job.run_id!==runId)
        throw Error("队列关联已变化，请刷新全部运行记录。");
      locate=id;
      if(last?.items.some(row=>row.id===id))render(last);
      else{locate=null;action(job,"detail");}
    }catch(error){
      if(owner===task&&stamp===epoch)message(error.message,true);
    }
  }
  window.computeUI={open,close,add,addFused:payload=>add("production",payload,null,true),reset,showOrder};
})();
