"use strict";
// 参考地形与左右影像独立选择。登记和下载都不会自动替换任务已绑定的 DEM。
(()=>{
  const el=key=>$("dem-"+key),dialog=el("dialog");
  let session=null, timer=null;
  const active=s=>session===s&&dialog.open&&current?.id===s.task;
  const url=(s,action="")=>"tasks/"+s.task+"/reference-dem"+action;
  const name=path=>path.split("/").pop();
  function note(text="",error=false){
    el("status").textContent=text;
    el("status").classList.toggle("error",error);
  }
  function controls(s){
    const waiting=s.busy||!!s.job;
    for(const id of ["local-tab","lola-tab","edit","save","check","path","history","directory","accept","download","query"])
      el(id).disabled=waiting;
    for(const button of dialog.querySelectorAll("[data-folder], input[type=radio]"))button.disabled=waiting;
    el("close").disabled=s.saving;
    el("save").hidden=!dirty;
    el("query").disabled=waiting||!current.region||dirty;
    el("download").disabled=el("query").disabled||!s.product;
    el("bind").disabled=waiting||!s.valid||!el("accept").checked||dirty;
    const region=current.region,bounds=region?.bounds;
    const area=bounds?`经度 ${bounds.west.toFixed(3)}° 至 ${bounds.east.toFixed(3)}° · 纬度 ${bounds.south.toFixed(3)}° 至 ${bounds.north.toFixed(3)}°`:"";
    el("area").textContent=dirty?"请先保存任务，再按最新研究区检索或绑定。":
      !region?"尚未设置研究区，请先绘制并保存范围。":`任务版本 ${current.revision} · ${area||"已保存研究区"}`;
    el("area").classList.toggle("error",dirty||!region);
  }
  async function action(s,fn){
    if(!active(s)||s.busy)return;
    s.busy=true;controls(s);note();
    try{await fn();}
    catch(error){if(active(s))note(error.message,true);}
    finally{if(active(s)){s.busy=false;controls(s);}}
  }
  function candidate(s,item){
    s.candidate=item;
    s.valid=item?.candidate&&item.coverage.status==="boundary_samples_inside";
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
      el("properties").textContent=[item.crs_name,spacing,`${item.width} × ${item.height} 像元`,item.band?.type,
        humanBytes(item.size)].filter(Boolean).join(" · ");
      el("coverage").textContent=item.blockers?.length?item.blockers.join("。"):item.coverage.detail;
      el("coverage").classList.toggle("error",!s.valid);
      el("confirm").hidden=!s.valid;
      el("replace").textContent=!s.valid?"请先解决上述问题。":item.bound?"当前任务已绑定此文件。":
        current.reference_dem?"会替换当前参考 DEM，原文件保留。":"仅用于参考地形，保留本次影像输入。";
    }
    controls(s);
  }
  function localHistory(s,list,choice){
    const select=el("history");
    select.replaceChildren(new Option("选择已检查的栅格",""));
    for(const item of list)select.add(new Option((item.bound?"已绑定 · ":"")+item.path,item.id));
    select.value=choice?.id||"";
    el("history-label").hidden=!list.length;
    select.onchange=()=>{
      if(!active(s))return;
      note();el("path").value="";
      candidate(s,list.find(item=>item.id===select.value));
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
    s.job=job.running?job:null;
    el("job").hidden=!s.job;
    if(s.job){
      const size=job.total?` · ${humanBytes(job.received)} / ${humanBytes(job.total)}`:"";
      el("stop").disabled=!!(job.stopping||job.finishing);
      el("stage").textContent=job.product_id+" · "+(job.stopping?"正在停止…":job.stage)+size;
      if(job.total){el("meter").max=job.total;el("meter").value=job.received;}
      else el("meter").removeAttribute("value");
      clearTimeout(timer);
      timer=setTimeout(()=>poll(s),900);
    }else if(job.candidate){
      if(job.revision===current.revision&&!dirty){
        note((job.reused?"已复用并检查":"已下载并检查")+" · "+job.path);
        candidate(s,job.candidate);
        el("candidate").scrollIntoView({block:"nearest"});
      }else note("研究区或任务已更改，请在「本地 GeoTIFF」中重新核对覆盖范围。",true);
      loadCatalog({notifyProduction:false}).catch(fail);
    }else note(job.error||job.stage||"已停止",!!job.error);
    controls(s);
  }
  async function poll(s){
    if(!active(s))return;
    try{
      const job=await api(url(s,"/download"));
      if(active(s))jobProgress(s,job);
    }catch(error){
      if(active(s)){note("更新地形进度失败，正在重试。"+error.message,true);timer=setTimeout(()=>poll(s),2500);}
    }
  }
  async function inspectLocal(s){
    candidate(s,null);note("正在检查单波段、月球坐标系与研究区覆盖…");
    const item=await api(url(s,"/import"),"POST",{path:el("path").value.trim()});
    if(current?.id===s.task)await loadCatalog();
    if(!active(s))return;
    const list=await api(url(s));
    if(active(s)){note();localHistory(s,list,item);}
  }
  function switchTo(s,online,requestedId){
    s.online=online;
    s.product=null;
    el("local").hidden=online;el("online").hidden=!online;
    el("local-tab").setAttribute("aria-pressed",String(!online));
    el("lola-tab").setAttribute("aria-pressed",String(online));
    el("products").hidden=el("job").hidden=true;
    el("stop").disabled=false;
    candidate(s,null);
    return action(s,async()=>{
      if(online){
        const job=await api(url(s,"/download"));
        if(!active(s))return;
        if(job.running)jobProgress(s,job);
        else if(job.candidate&&job.revision===current.revision&&!dirty){
          candidate(s,job.candidate);
          note("上次已下载 · "+job.path+"。可直接确认并绑定，或点击「按研究区检索」再次选取。");
        }
        else {
          await query(s);
          if(active(s)&&job.error)note("上次下载未完成。"+job.error,true);
        }
      }else{
        const list=await api(url(s));
        if(!active(s))return;
        const choice=list.find(item=>requestedId?item.id===requestedId:item.bound);
        if(requestedId&&!choice&&el("path").value)return inspectLocal(s);
        localHistory(s,list,choice);
      }
    });
  }
  function open(online,product){
    const s=session={task:current.id};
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
    el("history").value="";
    note();candidate(session,null);
  };
  el("import").onsubmit=event=>{
    event.preventDefault();
    const s=session;
    return action(s,()=>inspectLocal(s));
  };
  el("download").onclick=()=>{
    const s=session;
    if(!s.product||dirty)return;
    action(s,async()=>{
      note("正在核对 PDS 标签、可用空间和 GDAL 环境…");
      const job=await api(url(s,"/download"),"POST",{revision:current.revision,product_id:s.product.id,directory:el("directory").value.trim()});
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
    catch(error){if(active(s)){el("stop").disabled=false;note(error.message,true);}}
  };
  el("accept").onchange=()=>controls(session);
  el("bind").onclick=()=>{
    const s=session;
    if(!s.valid||!el("accept").checked||dirty||s.busy)return;
    action(s,async()=>{
      s.saving=true;controls(s);
      try{
        const items=await api(url(s));
        const item=items.find(x=>x.id===s.candidate.id);
        if(!item?.candidate||item.checked_at!==s.candidate.checked_at||item.coverage.status!=="boundary_samples_inside"){
          candidate(s,null);throw Error("地形或检查记录已更改，请重新导入并检查。");
        }
        referenceDemDraft={product_id:item.id,height_units:"m",height_reference:"sphere_1737400"};
      edited();renderReferenceDem(item);
        await saveTask();
        if(dirty||current.reference_dem?.product_id!==item.id)throw Error($("validation").textContent||"尚未保存，请重新检查任务。");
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
