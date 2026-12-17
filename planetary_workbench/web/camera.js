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
function showSampling(root,report){
  const {isis,asp,label_fields:fields}=report;
  const block=node('section',undefined,'sampling-result');
  block.append(node('h3','ShadowCam 相机采样 · '+samplingTitle(report)));
  const small=fields.lines===1||fields.samples===1;
  block.append(node('p',`${new Date(report.checked_at).toLocaleString('zh-CN')} · ${fields.samples} 列 × ${fields.lines} 行${small?' · 单行或单列样例，不能验证二维覆盖':''}`,'muted'));
  if(isis.measured){
    block.append(node('p',`ISIS 月面几何 · ${isis.measured} / ${isis.requested} 个点有结果 · 分辨率 ${isis.min_resolution_m.toFixed(5)} 至 ${isis.max_resolution_m.toFixed(5)} 米/像元`));
  }
  if(isis.error)block.append(node('p',isis.error,'error'));
  if(isis.points?.length){
    block.append(samplingTable('逐点查看月面位置（列、行从 1 开始）',
      ['列','行','东经（°）','纬度（°）','局部半径（m）','列 / 行分辨率（m/px）'],
      isis.points.map(p=>p.error?[p.sample,p.line,'—','—','—',p.error]:
        [p.sample,p.line,p.longitude.toFixed(7),p.latitude.toFixed(7),p.local_radius_m.toFixed(3),
          p.sample_resolution_m.toFixed(5)+' / '+p.line_resolution_m.toFixed(5)])));
  }
  if(asp.measured){
    block.append(node('p',`ASP 同相机往返 · ${asp.measured} 个点 · 最大偏差 ${asp.max_error_px.toPrecision(5)} 像素 · 均方根 ${asp.rms_px.toPrecision(5)} 像素`));
    block.append(samplingTable(`逐点查看偏差（列、行从 0 开始，步长 ${asp.sample_step}）`,
      ['列','行','双向偏差较大值（像素）'],asp.points.map(p=>[p.x,p.y,p.max_error_px.toPrecision(7)])));
  }
  if(asp.error)block.append(node('p',asp.error,'error'));
  block.append(node('p',report.notice,'muted'));
  const button=node('button','导出采样记录 JSON');
  button.title='包含输入路径、工具信息和诊断日志';
  button.addEventListener('click',()=>{
    const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}));
    const link=node('a');link.href=url;link.download='shadowcam-sampling.json';
    document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
  });
  block.append(button);root.append(block);
}
function samplingButton(product,task){
  const button=node('button','ShadowCam 多点检查');
  button.dataset.cameraSampling=product.id;
  button.title='只读检查月球 ShadowCam CUB，调用 ISIS campt 和 ASP cam_test，不写入影像。';
  const previous=product.metadata.camera_sampling;
  if(previous)button.append(node('small','上次'+samplingTitle(previous)));
  button.addEventListener('click',async()=>{
    const ticket=taskTicket;
    const note=button.parentElement.querySelector('.sampling-note')||node('small',undefined,'sampling-note');
    note.setAttribute('role','status');
    button.after(note);
    note.classList.remove('error');
    note.textContent='正在进行 ShadowCam 几何采样和相机往返检查…';
    button.disabled=true;
    try{
      const record=await api(`tasks/${task}/products/${product.id}/camera-sampling`,'POST',{});
      if(ticket!==taskTicket||task!==current?.id)return;
      await loadCatalog();
      if(ticket!==taskTicket||task!==current?.id)return;
      if($('input-panel').hidden)return;
      if(!document.querySelector('dialog[open]'))showProduct(record);
      status('ShadowCam · '+samplingTitle(record.metadata.camera_sampling)+'，可在产品详情中查看记录');
    }catch(error){
      if(ticket===taskTicket){note.textContent=error.message;note.classList.add('error');}
    }
    finally{button.disabled=false;}
  });
  return button;
}
