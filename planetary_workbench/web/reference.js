"use strict";
// 参考地形与左右影像独立选择。登记和下载都不会自动替换任务已绑定的 DEM。
(()=>{
  const el=key=>$("dem-"+key),dialog=el("dialog");
  let session=null, timer=null;
  function active(s){
    if(!s||session!==s||!dialog.open)return false;
    if(current?.id===s.task&&taskTicket===s.ticket)return true;
    dialog.close();return false;
  }
  const url=(s,action="")=>"tasks/"+s.task+"/reference-dem"+action;
  const name=path=>path.split("/").pop();
  const sameCheck=(a,b)=>a&&b&&a.id===b.id&&a.path===b.path&&a.checked_at===b.checked_at&&a.file_version===b.file_version;
  function note(text="",error=false){
    el("status").textContent=text;
    el("status").classList.toggle("error",error);
    if(text&&error)el("status").scrollIntoView({block:"nearest"});
  }
  function controls(s){
    const waiting=s.busy||!!s.job;
    for(const id of ["local-tab","lola-tab","edit","save","check","path","history","directory","accept","download","query"])
      el(id).disabled=waiting;
    for(const button of dialog.querySelectorAll("[data-folder], input[type=radio]"))button.disabled=waiting;
    const buffered=el("coverage").querySelector("button");
    if(buffered)buffered.disabled=waiting||dirty;
    el("close").disabled=s.saving;
    el("save").hidden=!dirty;
    el("query").disabled=waiting||!current.region||dirty;
    el("download").disabled=el("query").disabled||!s.product;
    el("bind").disabled=waiting||!s.valid||!el("accept").checked||dirty;
    const region=current.region,bounds=region?.bounds;
    const area=bounds?`经度 ${bounds.west.toFixed(3)}° 至 ${bounds.east.toFixed(3)}° · 纬度 ${bounds.south.toFixed(3)}° 至 ${bounds.north.toFixed(3)}°`:"";
    el("area").textContent=dirty?"请先保存任务，再检索或绑定参考 DEM。":
      region?`任务版本 ${current.revision} · ${area||"已保存研究区"}`:
      s.online?"在线查找 LOLA 地形需要研究区。也可直接导入本地 DEM。":"本地 DEM 无需画区。检查方案时核对影像和地形的交集。";
    el("area").classList.toggle("error",dirty||s.online&&!region);
    el("edit").textContent=region?"调整研究区":"设置研究区";
    el("edit").hidden=!region&&!s.online&&!dirty;
  }
  async function action(s,fn){
    if(!active(s)||s.busy)return;
    s.busy=true;controls(s);note();
    try{await fn();}
    catch(error){if(active(s))note(error.message,true);}
    finally{if(active(s)){s.busy=false;controls(s);}}
  }
  // 本地绑定记录文件与高程声明。实际覆盖由检查方案按本次出图范围核实。
  function bindingMode(s,item){
    if(!item?.candidate||item.blockers?.length)return "";
    const coverage=item.coverage?.status;
    if(coverage==="boundary_samples_inside")return "covered";
    if(s.online||!item.file_version||!item.checked_at)return "";
    if(coverage==="not_checked"||coverage==="boundary_samples_outside"&&current.region)return "images";
    return "";
  }
  function candidate(s,item){
    s.candidate=item;
    s.binding=bindingMode(s,item);
    s.valid=!!s.binding;
    el("candidate").hidden=!item;
    el("accept").checked=false;
    if(item){
      el("filename").textContent=name(item.path);
      el("filename").title=item.path;
      const grid=item.geotransform,unit=item.pixel_unit;
      let spacing="";
      if(unit&&grid){
        const x=Number(Math.abs(grid[1]).toPrecision(7)),y=Number(Math.abs(grid[5]).toPrecision(7));
        spacing=(x===y?x:x+" × "+y)+(unit==="degree"?" 度/像元":" 米/像元");
      }
      const values=[...new Set([item.band?.unit,item.pixel_values].map(v=>String(v||"").trim()).filter(Boolean))].join(" / ");
      const reference=item.height_reference;
      el("properties").textContent=[item.crs_name,spacing,`${item.width} × ${item.height} 像元`,item.band?.type,
        values?"像元值单位 "+values:"像元值单位未标注",
        reference&&reference!=="sphere_1737400"?"高程基准 "+reference:"",humanBytes(item.size)].filter(Boolean).join(" · ");
      const byImage=s.binding==="images";
      el("coverage").textContent=byImage?(current.region?
        item.coverage.detail+"。仍可绑定，按影像出图只取与地形重叠的范围。按研究区裁切需先核实完整覆盖。":
        "文件检查通过。按影像出图只取与地形重叠的范围，空值和实际高程仍需核验。"):
        item.blockers?.length?item.blockers.join("。"):item.coverage.detail;
      el("coverage").classList.toggle("prod-warning",byImage&&!!current.region);
      if(!s.online&&item.recheck_role){
        const again=node("button","重新检查这份 DEM","link");
        again.type="button";
        again.onclick=()=>{
          if(!active(s)||s.candidate!==item||s.busy)return;
          el("path").value=item.path;
          return action(s,()=>inspectLocal(s));
        };
        el("coverage").append(" ",again);
      }
      if(s.valid&&item.edge_warning)el("coverage").append(node("br"),node("span",item.edge_warning,"prod-warning"));
      if(s.valid&&!s.online&&item.buffer){
        const button=node("button","导入并检查带缓冲的 DEM","link");
        button.type="button";
        button.title="同一次立体成图保留的外围高程，检查后可自行选择是否绑定。"+item.buffer.path;
        button.onclick=()=>{
          if(!active(s)||s.candidate!==item||dirty||s.busy)return;
          return action(s,()=>inspectLocal(s,item));
        };
        el("coverage").append(" ",button);
      }
      el("coverage").classList.toggle("error",!s.valid);
      el("confirm").hidden=!s.valid;
      el("replace").textContent=!s.valid?"请先解决上述问题。":item.bound?"当前任务已绑定此文件。":
        current.reference_dem?"会替换当前参考 DEM，原文件保留。":"仅用于参考地形，保留本次影像输入。";
    }
    controls(s);
  }
  function localHistory(s,list,choice){
    const select=el("history");
    const listed=choice&&list.some(item=>item.id===choice.id);
    const hints=window.catalogFolderHints?.(list);
    select.replaceChildren(new Option(choice&&!listed?"改选已检查的 DEM":"选择已检查的栅格",""));
    for(const item of list){
      const file=name(item.path),folder=item.path.slice(0,-file.length);
      const label=file.length>36?file.slice(0,17)+"…"+file.slice(-16):file;
      const run=folder.match(/\/production\/[^/]+\/([a-f0-9]{32})\/results\/dem\/$/);
      const origin=run?"运行 "+run[1].slice(0,8):hints?.get(item.path)||folder;
      const option=new Option((item.bound?"已绑定 · ":"")+label+" · "+origin,item.id);
      option.title=item.path;
      select.add(option);
    }
    select.value=listed?choice.id:"";
    select.title=listed?choice.path:"";
    el("history-label").hidden=!list.length;
    select.onchange=()=>{
      if(!active(s))return;
      note();el("path").value="";
      s.historyId=select.value;
      const currentItem=list.find(item=>item.id===select.value);
      select.title=currentItem?.path||"";
      candidate(s,currentItem);
    };
    candidate(s,choice);
  }
  function renderProducts(s,data){
    el("rows").replaceChildren();
    s.product=null;
    el("space").textContent="";
    el("warnings").textContent=data.warnings.join(" ");
    el("products").hidden=!data.items.length;
    if(!data.items.length){
      note(["未查到覆盖整个研究区的 LOLA 整幅产品。",...data.warnings].join(" "),true);
      return;
    }
    for(const item of data.items){
      const row=node("tr"),pick=node("input"),cell=node("td"),label=node("label",undefined,"check");
      pick.type="radio";pick.name="lola-product";pick.value=item.id;
      pick.setAttribute("aria-label",item.id+" "+item.resolution_m.toFixed(2)+" 米/像元");
      const detail=item.ppd?"约 "+Math.round(item.resolution_m)+" 米/像元（赤道）":item.resolution_m+" 米/像元";
      label.append(pick,node("span",detail));cell.append(label);
      const product=node("td",item.id);
      if(item.ppd)product.append(node("small",item.ppd+" 像元/度"));
      row.append(cell,product,node("td",item.coverage),node("td",humanBytes(item.bytes)));
      pick.onchange=()=>{
        s.product=item;
        el("space").textContent="转换期间请预留约 "+humanBytes(3*item.bytes+128*1024**2)+" 空间";
        for(const r of el("rows").rows)r.classList.toggle("is-selected",r===row);
        note();candidate(s,null);
      };
      row.onclick=e=>{if(!e.target.closest("label"))pick.click();};
      el("rows").append(row);
    }
  }
  async function query(s){
    if(!current.region||dirty)return;
    s.product=null;el("products").hidden=true;candidate(s,null);
    note("正在读取 PDS 高程产品目录…");
    const data=await api(url(s,"/lola"),"POST",{revision:current.revision});
    if(!active(s))return;
    note();renderProducts(s,data);
  }
  function jobProgress(s,job){
    clearTimeout(timer);
    s.job=job.running?job:null;
    el("job").hidden=!s.job;
    // 等待期间无需滚过产品目录寻找停止按钮，结束后仍保留原选择。
    if(s.product)el("products").hidden=!!s.job;
    if(s.job){
      const size=job.total?` · ${humanBytes(job.received)} / ${humanBytes(job.total)}`:"";
      el("stop").disabled=!!(job.stopping||job.finishing);
      el("stage").textContent=job.product_id+" · "+(job.stopping?"正在停止…":job.stage)+size;
      if(job.total){el("meter").max=job.total;el("meter").value=job.received;}
      else el("meter").removeAttribute("value");
      timer=setTimeout(()=>poll(s),900);
    }else if(job.candidate){
      if(job.revision===current.revision&&!dirty){
        note((job.reused?"已复用并检查":"已下载并检查")+" · "+job.path+(job.cleanup_warning?"。"+job.cleanup_warning:""));
        candidate(s,job.candidate);
        el("candidate").scrollIntoView({block:"nearest"});
      }else note("研究区或任务已更改，请在「本地 GeoTIFF」中重新核对覆盖范围。",true);
      loadCatalog({notifyProduction:false}).catch(err=>{if(active(s))fail(err);});
    }else note(job.error||job.stage||"已停止",!!job.error);
    controls(s);
  }
  async function poll(s){
    if(!active(s)||!s.job)return;
    const previous=s.job;
    try{
      const job=await api(url(s,"/download"));
      if(!active(s)||s.job!==previous)return;
      if(job.id!==previous.id){
        jobProgress(s,{error:"后台下载记录已切换，请重新打开在线 LOLA DEM 核对。"});
        return;
      }
      note();jobProgress(s,job);
    }catch(error){
      if(active(s)&&s.job===previous){note("更新地形进度失败，正在重试。"+error.message,true);timer=setTimeout(()=>poll(s),2500);}
    }
  }
  async function inspectLocal(s,source=null){
    candidate(s,null);note(current.region?"正在检查单波段、月球坐标系与研究区覆盖…":"正在检查单波段、月球坐标系与文件版本…");
    const body=source?{path:source.path,buffer_token:source.buffer.token}:{path:el("path").value};
    const item=await api(url(s,"/import"),"POST",body);
    if(current?.id===s.task&&taskTicket===s.ticket)await loadCatalog();
    if(!active(s))return;
    const list=await api(url(s));
    if(!active(s))return;
    const checked=list.find(x=>x.id===item.id);
    if(item.candidate&&!sameCheck(checked,item)){
      localHistory(s,list,null);note("地形或检查记录已更改，请重新导入并检查。",true);
    }else if(source&&(source.buffer.path!==item.path||source.buffer.version!==item.file_version)){
      localHistory(s,list,null);note("带缓冲的 DEM 已变化，请重新检查原地形。",true);
    }else{
      if(source)el("path").value=item.path;
      note(source?"已检查同一次运行的带缓冲 DEM。原绑定仍保留，确认高程基准后可绑定此文件。":"");
      localHistory(s,list,checked||item);
    }
  }
  function switchTo(s,online,requestedId){
    if(!active(s)||s.busy||s.job)return;
    s.online=online;
    s.product=null;
    el("local").hidden=online;el("online").hidden=!online;
    el("local-tab").setAttribute("aria-pressed",String(!online));
    el("lola-tab").setAttribute("aria-pressed",String(online));
    el("products").hidden=el("job").hidden=true;
    el("history-label").hidden=true;
    el("stop").disabled=false;
    candidate(s,null);
    return action(s,async()=>{
      if(online){
        const job=await api(url(s,"/download"));
        if(!active(s))return;
        if(job.running)jobProgress(s,job);
        else if(job.candidate&&job.revision===current.revision&&!dirty){
          const list=await api(url(s));
          if(!active(s))return;
          const item=list.find(x=>sameCheck(x,job.candidate));
          if(item)candidate(s,item);
          if(s.valid)note("上次已下载 · "+job.path+"。可直接确认并绑定，或点击「按研究区检索」再次选取。");
          else note("上次下载的地形或检查记录已变更，请在「本地 GeoTIFF」中重新核对。",true);
        }
        else {
          await query(s);
          if(active(s)&&job.error)note("上次下载未完成。"+job.error,true);
        }
      }else{
        const list=await api(url(s));
        if(!active(s))return;
        const path=el("path").value;
        const selectedId=requestedId??s.historyId;
        const choice=list.find(item=>selectedId!==undefined?item.id===selectedId:path?item.path===path:item.bound);
        if(requestedId&&!choice&&el("path").value)return inspectLocal(s);
        localHistory(s,list,choice);
        if(selectedId&&!choice)note("上次选择的地形已不在检查记录中，请重新选择或导入。",true);
      }
    });
  }
  function open(online,product){
    const s=session={task:current.id,ticket:taskTicket};
    el("path").value=product?.path||"";el("directory").value="";
    el("history-label").hidden=true;
    dialog.showModal();
    return switchTo(s,online,product?.id);
  }
  window.referenceDemUI={openLocal:product=>open(false,product)};
  for(const prefix of ["prod","study"]){
    $(prefix+"-local-dem").onclick=()=>open(false);
    $(prefix+"-lola").onclick=()=>open(true);
  }
  el("local-tab").onclick=()=>switchTo(session,false);
  el("lola-tab").onclick=()=>switchTo(session,true);
  el("query").onclick=()=>action(session,()=>query(session));
  el("edit").onclick=()=>{dialog.close();window.workbenchView.show("study-panel");};
  el("save").onclick=async()=>{
    const s=session;
    s.saving=true;
    await action(s,saveTask);
    if(!active(s))return;
    s.saving=false;
    if(!dirty)switchTo(s,s.online,s.candidate?.id);
    else{controls(s);note($("validation").textContent||"请先保存当前更改。",true);}
  };
  el("path").oninput=()=>{
    if(!active(session))return;
    session.historyId=undefined;
    el("history").value="";el("history").title="";
    note();candidate(session,null);
  };
  el("directory").oninput=()=>{if(active(session)&&session.candidate){note();candidate(session,null);}};
  el("import").onsubmit=async event=>{
    event.preventDefault();
    const s=session,field=el("path"),hint=window.pathHint?.(field.value);
    if(hint){note(hint,true);field.focus();return;}
    await action(s,()=>inspectLocal(s));
    if(active(s)&&el("status").classList.contains("error")&&/路径|权限|挂载/.test(el("status").textContent))field.focus();
  };
  el("download").onclick=()=>{
    const s=session;
    if(!s.product||dirty)return;
    action(s,async()=>{
      candidate(s,null);
      note("正在核对 PDS 标签、可用空间和 GDAL 环境…");
      const request={revision:current.revision,product_id:s.product.id,directory:el("directory").value};
      let job;
      try{job=await api(url(s,"/download"),"POST",request);}
      catch(error){
        if(!active(s)||(error.status&&error.status<500&&error.status!==409))throw error;
        // 回执可能在任务已启动后丢失。只接回仍在运行的同一选择，不重发下载。
        job=await api(url(s,"/download")).catch(()=>null);
        const folder=request.directory.replace(/\/+$/,"");
        if(!job?.running||job.revision!==request.revision||job.product_id!==request.product_id||
            (folder&&job.path!==folder+"/"+request.product_id+".tif"))throw error;
      }
      if(active(s)){note();el("stop").disabled=false;jobProgress(s,job);}
    });
  };
  el("stop").onclick=async()=>{
    const s=session;
    if(!s.job)return;
    el("stop").disabled=true;
    try{
      const job=await api(url(s,"/stop"),"POST",{id:s.job.id});
      if(active(s)&&s.job?.id===job.id)jobProgress(s,job);
    }
    catch(error){if(active(s)&&s.job){el("stop").disabled=false;note(error.message,true);}}
  };
  el("accept").onchange=()=>controls(session);
  el("bind").onclick=()=>{
    const s=session;
    if(!active(s)||!s.valid||!el("accept").checked||dirty||s.busy)return;
    const selected=s.candidate,revision=current.revision;
    action(s,async()=>{
      s.saving=true;controls(s);
      try{
        const items=await api(url(s));
        if(!active(s))return;
        const item=items.find(x=>x.id===selected.id);
        if(dirty||current.revision!==revision||s.candidate!==selected||!item?.candidate||
            !sameCheck(item,selected)||bindingMode(s,item)!==s.binding||item.coverage.status!==selected.coverage.status){
          candidate(s,null);throw Error("地形或检查记录已更改，请重新导入并检查。");
        }
        const previous=referenceDemDraft,owner=current;
        const draft={product_id:item.id,height_units:"m",height_reference:"sphere_1737400"};
        referenceDemDraft=draft;
        edited();renderReferenceDem(item);
        let saved;
        try{saved=await saveTask();}
        finally{
          // 绑定失败时仍可在此重试，但不能让通用保存绕开文件和范围复查。
          if(!saved&&current===owner&&taskTicket===s.ticket&&referenceDemDraft===draft){
            referenceDemDraft=previous;
            edited();renderReferenceDem();
          }
        }
        if(!active(s))return;
        if(!saved||dirty||current.reference_dem?.product_id!==item.id)throw Error($("validation").textContent||"尚未保存，请重新检查任务。");
        dialog.close();
        status("参考 DEM 已绑定 · "+name(item.path)+" · 请重新检查处理方案");
      }finally{s.saving=false;}
    });
  };
  dialog.addEventListener("cancel",e=>{if(session?.saving)e.preventDefault();});
  dialog.addEventListener("close",()=>{
    if(dialog.open)return;
    clearTimeout(timer);session=null;
  });
})();
