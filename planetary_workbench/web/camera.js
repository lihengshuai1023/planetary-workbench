"use strict";
function samplingTitle(report){
  return {measured:'采样完成',partial:'部分结果可用',failed:'采样失败'}[report.status]||'尚未检查';
}
function samplingTable(title,headers,rows){
  const details=node('details'),table=node('table'),head=node('thead'),line=node('tr'),body=node('tbody');
  for(const header of headers)line.append(node('th',header));
  head.append(line);
  for(const cells of rows){
    const tr=node('tr');
    for(const value of cells)tr.append(node('td',String(value)));
    body.append(tr);
  }
  table.append(head,body);
  const wrap=node('div',undefined,'table-wrap');wrap.append(table);
  details.append(node('summary',title),wrap);
  return details;
}
function showSampling(root,report,productId,record){
  const isis=report.isis||{},asp=report.asp||{},fields=report.label_fields||{};
  const task=current?.id,ticket=taskTicket;
  const stale=record&&((record.availability&&!["not_checked","attributes_match"].includes(record.availability))||
    report.input_path&&record.path!==report.input_path||
    report.input_size!=null&&!window.recordJSON.equal(record,"size",report,"input_size")||
    report.input_mtime_ns!=null&&!window.recordJSON.equal(record,"mtime_ns",report,"input_mtime_ns"));
  const geometry=Array.isArray(isis.points)?isis.points:[],residuals=Array.isArray(asp.points)?asp.points:[];
  const validPoint=p=>p&&!p.error&&[p.sample,p.line,p.longitude,p.latitude,p.local_radius_m,
    p.sample_resolution_m,p.line_resolution_m].every(Number.isFinite);
  const validResidual=p=>p&&[p.x,p.y,p.max_error_px].every(Number.isFinite);
  const grid=isis.measured>0&&isis.measured===geometry.filter(validPoint).length&&geometry.length===isis.requested&&
    [isis.min_resolution_m,isis.max_resolution_m].every(Number.isFinite);
  const round=asp.measured>0&&asp.measured===residuals.length&&residuals.every(validResidual)&&
    [asp.max_error_px,asp.rms_px,asp.sample_step].every(Number.isFinite);
  const complete=grid&&round&&isis.measured===isis.requested&&
    [fields.samples,fields.lines].every(n=>Number.isSafeInteger(n)&&n>0)&&
    [isis,asp].every(check=>!check.error&&(!check.status||check.status==="measured"));
  const incomplete=(report.status==="measured"&&!complete)||(report.status==="partial"&&!grid&&!round)||
    (isis.measured>0&&!grid)||(asp.measured>0&&!round);
  const block=node('section',undefined,'sampling-result');
  block.append(node('h3',(fields.instrument||"月球影像")+(stale?' 历史相机采样 · ':' 相机采样 · ')+
    (incomplete?"记录不完整":samplingTitle(report))));
  if(stale)block.append(node("p","历史采样与当前文件或标签状态不一致，请重新导入并检查。","error"));
  if(incomplete)block.append(node("p","历史汇总与逐点记录不符，请重新执行多点检查。","error"));
  const small=fields.lines===1||fields.samples===1;
  const time=Number.isFinite(Date.parse(report.checked_at))?new Date(report.checked_at).toLocaleString('zh-CN'):"时间未记录";
  block.append(node('p',`${time} · ${fields.samples??"—"} 列 × ${fields.lines??"—"} 行${small?' · 单行或单列样例，不能验证二维覆盖':''}`,'muted'));
  if(grid){
    block.append(node('p',`ISIS 月面几何 · ${isis.measured} / ${isis.requested} 个点有结果 · 分辨率 ${isis.min_resolution_m.toFixed(5)} 至 ${isis.max_resolution_m.toFixed(5)} 米/像元`));
  }
  if(report.trace)block.append(cameraTrace(report.trace));
  if(grid&&!stale&&!incomplete&&report.trace?.grid_id&&productId)block.append(compareCameras(productId,report.id));
  if(isis.error)block.append(node('p',isis.error,'error'));
  if(geometry.length){
    block.append(samplingTable('逐点查看月面位置（列、行从 1 开始）',
      ['列','行','东经（°）','纬度（°）','局部半径（m）','列 / 行分辨率（m/px）'],
      geometry.map(p=>!validPoint(p)?[p?.sample??"—",p?.line??"—",'—','—','—',p?.error||"记录不完整"]:
        [p.sample,p.line,p.longitude.toFixed(7),p.latitude.toFixed(7),p.local_radius_m.toFixed(3),
          p.sample_resolution_m.toFixed(5)+' / '+p.line_resolution_m.toFixed(5)])));
  }
  if(round){
    block.append(node('p',`ASP 同相机往返 · ${asp.measured} 个点 · 最大偏差 ${asp.max_error_px.toPrecision(5)} 像素 · 均方根 ${asp.rms_px.toPrecision(5)} 像素`));
    block.append(samplingTable(`逐点查看偏差（列、行从 0 开始，步长 ${asp.sample_step}）`,
      ['列','行','双向偏差较大值（像素）'],asp.points.map(p=>[p.x,p.y,p.max_error_px.toPrecision(7)])));
  }
  if(asp.error)block.append(node('p',asp.error,'error'));
  block.append(node('p',report.notice||"采样仅反映局部几何与同相机往返情况，未验证整景和绝对定位精度。",'muted'));
  const button=node('button',stale||incomplete?'导出历史记录 JSON':'导出采样记录 JSON');
  button.dataset.exportSampling=report.id;
  button.title='包含输入路径、工具信息和诊断日志';
  button.addEventListener('click',()=>{
    if(ticket!==taskTicket||task!==current?.id||!button.isConnected)return;
    // 同一文件可由多个任务登记。标明导出时所在任务，不冒充最初执行检查的任务。
    const snapshot=window.recordJSON.stringify(report,{export_context:{task_id:task,catalog_id:productId,
      catalog_path:record?.path,availability:record?.availability,stale:!!stale,incomplete:!!incomplete}});
    const url=URL.createObjectURL(new Blob([snapshot],{type:'application/json'}));
    const link=node('a');link.href=url;link.download='lunar-camera-sampling.json';
    document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
  });
  block.append(button);root.append(block);
}
function samplingButton(product,task){
  const button=node('button','相机多点检查');
  button.dataset.cameraSampling=product.id;
  button.title='只读检查月球 NAC 或 ShadowCam 相机 CUB，调用 ISIS campt 和 ASP cam_test，不写入影像。';
  const previous=product.metadata.camera_sampling;
  if(previous)button.append(node('small','上次'+samplingTitle(previous)));
  button.addEventListener('click',async()=>{
    const ticket=taskTicket,active=beginProductRead();
    const note=button.parentElement.querySelector('.sampling-note')||node('small',undefined,'sampling-note');
    note.setAttribute('role','status');
    button.after(note);
    note.classList.remove('error');
    note.textContent='正在进行月面几何采样和相机往返检查…';
    button.disabled=true;
    try{
      const record=await api(`tasks/${task}/products/${product.id}/camera-sampling`,'POST',{});
      if(!active()||ticket!==taskTicket||task!==current?.id||!button.isConnected)return;
      if(record?.id!==product.id||record.path!==product.path||!record.metadata?.camera_sampling?.id)
        throw Error("返回记录与本次相机检查不符，请重新打开影像详情");
      await loadCatalog();
      if(!active()||ticket!==taskTicket||task!==current?.id)return;
      if($('input-panel').hidden)return;
      if(!catalogPage?.items.some(p=>p.id===product.id&&
          p.metadata?.camera_sampling?.id===record.metadata.camera_sampling.id))return;
      if(!document.querySelector('dialog[open]'))showProduct(record);
      status('月球相机 · '+samplingTitle(record.metadata.camera_sampling)+'，可在产品详情中查看记录');
    }catch(error){
      if(active()&&ticket===taskTicket&&task===current?.id){note.textContent=error.message;note.classList.add('error');}
    }
    finally{button.disabled=false;if(!active()&&button.isConnected)note.textContent="";}
  });
  return button;
}

// 几何检查与生产相机步骤共享同一份姿轨解释。
function cameraTrace(trace){
  const box=node("details",undefined,"camera-trace");
  box.append(node("summary","沿轨姿态与轨道版本"+(trace.table_id?" · "+trace.table_id.slice(0,10):"")));
  if(trace.reason)box.append(node("p",trace.reason,"muted"));
  const fmt=v=>Number.isFinite(v)?Number(v.toPrecision(5)).toString():"—";
  for(const [key,title] of [["INSTRUMENTPOINTING","姿态 CK"],["INSTRUMENTPOSITION","轨道 SPK"]]){
    const entry=trace.tables?.[key];if(!entry)continue;
    const quality=!entry.quality||entry.quality.toLowerCase()==="unknown"?"未知":entry.quality;
    box.append(node("strong",title+" · "+(entry.id?.slice(0,10)||"版本未记录")+" · 标注质量 "+quality));
    if(entry.records)box.append(node("p",entry.records+" 个结点 · 间隔中位 "+fmt(entry.median_dt_s)+" 秒 · 最大 "+fmt(entry.max_dt_s)+" 秒"));
    box.append(node("p",entry.kernels?.join("、")||"没有记录核文件名","muted"));
    const d=entry.deviation;
    if(!d||!Array.isArray(d.bins))continue;
    box.append(node("p","沿轨局部姿态偏差（微弧度） · 中位 "+fmt(d.p50_urad)+" · P95 "+fmt(d.p95_urad)+" · 最大 "+fmt(d.max_urad)));
    const graph=node("div",undefined,"camera-trace-plot");
    graph.setAttribute("role","img");graph.setAttribute("aria-label","按时间段显示姿态偏差峰值");
    const span=entry.end_et-entry.start_et;
    d.bins.forEach((v,i)=>{
      const bar=node("span");
      bar.style.height=v===null?"100%":Math.max(1,100*v/(d.max_urad||1))+"%";
      if(v==null)bar.className="camera-trace-empty";
      bar.title=fmt(i*span/d.bins.length)+" 至 "+fmt((i+1)*span/d.bins.length)+" 秒 · "+(v==null?"无样本":fmt(v)+" 微弧度");
      graph.append(bar);
    });
    box.append(graph);
    box.append(node("p","自姿态表起点 "+fmt(d.peak_offset_s)+" 秒处峰值最高，两侧结点相隔 "+fmt(d.peak_span_s)+" 秒。灰色段无样本。","muted"));
    box.append(node("p","按时间用两侧姿态插值，与中间结点比较。转向、缓存抽稀及结点间隔都会影响曲线，不能单凭峰值认定抖动或定位误差。","muted"));
  }
  for(const issue of trace.warnings||[])box.append(node("p",issue,"muted"));
  if(trace.table_id)box.append(node("p","四张内嵌表的版本摘要 "+trace.table_id,"muted"));
  return box;
}
function compareCameras(productId,sampleId){
  const group=node("div"), button=node("button","对比本任务同景相机"), result=node("div");
  group.append(button,result);
  const task=current.id,ticket=taskTicket;
  const live=()=>current?.id===task&&ticket===taskTicket&&group.isConnected;
  const change=v=>v===true?"有变化":v===false?"相同":"未核实";
  const meters=v=>Number.isFinite(v)?Number(v.toPrecision(5))+" m":"—";
  button.addEventListener("click",async()=>{
    button.disabled=true;result.textContent="正在核对…";
    try{
      const data=await api("tasks/"+task+"/products/"+productId+"/camera-versions");
      if(!live())return;
      if(data.sample_id!==sampleId)throw Error("检查记录已更新，请重新打开详情");
      result.replaceChildren();
      if(!data.records.length)
        result.append(node("p","尚无可比版本。将同一观测的另一份相机 CUB 登记到本地输入，读取标签后，分别执行「相机多点检查」。两份影像需保持相同裁窗及行列尺寸。"));
      for(const row of data.records){
        result.append(node("strong",row.path));
        result.append(node("p","CK "+change(row.changed.INSTRUMENTPOINTING)+" · SPK "+change(row.changed.INSTRUMENTPOSITION)+" · 形状面声明"+change(row.shape_changed)+" · 相机环境记录"+change(row.model_changed)));
        result.append(node("p","共同点 "+row.common+"/"+row.total+" · 球面位移中位 "+meters(row.median_m)+" · 均方根 "+meters(row.rms_m)+" · 最大 "+meters(row.max_m)));
      }
      if(data.stale)result.append(node("p",data.stale+" 份记录的文件已变化或缺失，请重新导入检查。","error"));
      if(data.records.length)result.append(node("p","比较已保存的同位置原像采样，按月球半径 1,737,400 米计算水平位移。环境、形状面和姿轨均可能影响差异，未判定哪个版本更准。","muted"));
    } catch(e){if(live())result.textContent=e.message;}
    finally{button.disabled=false;}
  });
  return group;
}
