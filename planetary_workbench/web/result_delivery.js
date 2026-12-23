"use strict";
(() => {
  const el=k=>$("rv-"+k),dialog=el("export-dialog"),field=el("export-options");
  const names={terrain_fusion:"融合 DEM",dom_fusion:"融合 DOM",dem:"立体重建",ortho:"参考正射",stereo_dom:"立体与正射",
    geometry:"球面校正",mosaic:"镶嵌",final_ortho:"最终地形正射",height_check:"高程检验"};
  const labels={tuning:"调参验证",reused:"重复使用",correlated:"相关检核",held_out:"留出组",not_evaluated:"未检验"};
  const keys=["inputs","clouds","spots","xy_points"];
  let state=null;
  const active=s=>s===state&&s.task===current?.id&&dialog.open;
  const rows=()=>[...el("groups").querySelectorAll("[data-item]")];
  const extra=()=>keys.some(k=>el(k).checked);
  const call=(s,name,data={})=>api(`tasks/${s.task}/production/${s.run.id}/view/${name==="layers"?name:"delivery_"+name}`,"POST",data);
  function note(message,error=false){
    const p=el("export-note");
    p.classList.toggle("error",error);p.textContent=message;
    p.scrollIntoView({block:"nearest"});
  }
  function close(){
    clearTimeout(state?.timer);state=null;
    if(dialog.open)dialog.close();
  }
  el("export-close").onclick=close;
  dialog.onclose=()=>{if(!dialog.open)close();};
  function lock(s,on){
    field.disabled=on;
    el("preview-export").disabled=on;
    el("export-go").disabled=on||!s.preview;
  }
  function options(s){
    const opts={check:el("exam").value||null,xy:el("planar").value||null,format:el("format").value,
      contour_m:!el("contour-opt").hidden&&el("contour-m").value?el("contour-m").valueAsNumber:null};
    for(const key of ["qgis","gpkg","diagnose","pdf","extras_ack",...keys])opts[key]=el(key).checked;
    const groups=s.data.runs.map(group=>({run:group.run,version:group.version,layers:
      rows().filter(a=>a.checked&&a.dataset.group===group.run&&opts.format!=="none").map(a=>a.dataset.item)}));
    return {groups,layer:s.layer,version:s.data.version,directory:el("output").value.trim(),options:opts};
  }
  function refresh(s){
    if(!active(s)||!s.data||s.running)return;
    s.preview=null;s.seq++;
    el("export-go").disabled=true;
    const raster=el("format").value!=="none";
    el("groups").hidden=!raster;
    el("qgis").disabled=!raster||!s.data.capabilities.qgis;
    if(el("qgis").disabled)el("qgis").checked=false;
    el("contour-opt").hidden=!el("gpkg").checked||s.type!=="elevation";
    el("spots").disabled=!el("exam").value&&s.data.runs[0].mode!=="height_check";
    if(el("spots").disabled)el("spots").checked=false;
    el("xy_points").disabled=!el("planar").value;
    if(el("xy_points").disabled)el("xy_points").checked=false;
    el("disclose").hidden=!extra();
    if(!extra())el("extras_ack").checked=false;
    for(const h of el("groups").querySelectorAll("summary")){
      const items=[...h.parentElement.querySelectorAll("input")];
      h.textContent=h.dataset.label+" · "+items.filter(b=>b.checked).length+" / "+items.length;
    }
    el("export-note").replaceChildren();
  }
  field.oninput=e=>{
    if(keys.map(el).includes(e.target)||e.target===el("planar")||e.target===el("exam"))el("extras_ack").checked=false;
    if(state)refresh(state);
  };
  field.onchange=field.oninput;
  const native=window.webkit?.messageHandlers;
  el("browse").hidden=!native?.chooseDirectory;
  el("browse").onclick=e=>{if(e.isTrusted)native?.chooseDirectory?.postMessage("rv-output");};
  function group(s,q,i){
    const body=node("details"),title=node("summary");
    title.dataset.label=(i?"上游 · ":"")+(names[q.mode]||q.mode)+" "+q.run.slice(0,8);
    body.open=!i;
    const actions=node("div",undefined,"button-row");
    const select=node("button","按条件选择");
    select.type="button";
    const items=[];
    select.onclick=()=>window.imagePicker.checklist({title:"按条件选择导出成果",items,
      valid:()=>active(s)&&!field.disabled,changed:()=>refresh(s)});
    actions.append(select);
    for(const [text,fn] of [["全选",()=>true],["主产品",a=>a.dataset.role==="product"],["取消可选",()=>false]]){
      const button=node("button",text);
      button.type="button";
      button.onclick=()=>{
        for(const a of body.querySelectorAll("[data-item]"))if(!a.disabled)a.checked=fn(a);
        refresh(s);
      };
      actions.append(button);
    }
    body.append(title,actions);
    for(const row of q.items){
      const label=node("label",undefined,"check");
      const input=node("input");input.type="checkbox";
      input.dataset.group=q.run;input.dataset.item=row.id;input.dataset.role=row.role;
      input.checked=!i&&row.step===s.step;
      input.disabled=!i&&row.id===s.layer;
      items.push({box:input,name:row.title+" "+row.id,kind:row.role==="product"?"主产品":"配套成果",
                  state:row.type,size:row.size});
      const text=node("span",row.title+(input.disabled?" · 主图":""));
      text.title=row.id+" · "+row.sha256;
      label.append(input,text,node("small",humanBytes(row.size),"muted"));
      body.append(label);
    }
    select.disabled=!items.some(row=>!row.box.disabled);
    return body;
  }
  function choices(s){
    const d=s.data;
    const primary=d.runs[0].items.find(a=>a.id===s.layer);
    s.type=primary.type;
    el("export-about").textContent=primary.title+" · 运行 "+s.run.id.slice(0,8)+" · 按冻结研究区导出";
    el("format").value=d.defaults.format;
    el("groups").replaceChildren(...d.runs.map((g,i)=>group(s,g,i)));
    el("exam").replaceChildren(new Option("不附加其他检验",""),...d.checks.map(c=>new Option(
      `${c.label} · ${labels[c.status]||c.status} · ${c.id.slice(0,8)}`,c.id)));
    el("exam-label").hidden=!d.checks.length;
    const meaning={external_samples:"外部样本",no_evidence:"无有效点",dependent:"相关或模拟",tune:"开发复核",relative:"相对配准"};
    el("planar").replaceChildren(new Option("不附加平面检验",""),...d.planar.map(p=>
      new Option(meaning[p.evidence]+" · "+p.n+"/"+p.total+" 点 · "+new Date(p.created).toLocaleString("zh-CN"),p.id)));
    el("planar-label").hidden=!d.planar.length;
    el("more").open=false;el("contour-m").value="";
    for(const k of ["pdf","gpkg","qgis","diagnose","extras_ack",...keys])el(k).checked=!!d.defaults[k];
    el("pdf").disabled=!d.capabilities.pdf;
    if(el("pdf").disabled)el("pdf").checked=false;
    const messages=[];
    if(!d.capabilities.pdf)messages.push("PDF 需中文字体与 PyCairo。");
    if(!d.capabilities.qgis)messages.push("QGIS 工程需安装系统 PyQGIS。");
    el("cap").textContent=messages.join(" ");
    el("cap").hidden=!messages.length;
    el("clouds").disabled=!d.runs.some(g=>["dem","stereo_dom"].includes(g.mode));
    refresh(s);
  }
  function resume(s,job){
    const c=job.choices;
    if(!c||c.version!==s.data.version||c.layer!==s.layer)return;
    const selected=new Set();
    for(const group of s.data.runs){
      const original=c.groups.find(a=>a.run===group.run&&a.version===group.version);
      if(!original)return;
      for(const layer of original.layers)selected.add(group.run+"/"+layer);
    }
    const opts=c.options;
    el("output").value=c.directory;
    el("format").value=opts.format;
    if(opts.format!=="none")for(const a of rows())if(!a.disabled)a.checked=selected.has(a.dataset.group+"/"+a.dataset.item);
    el("exam").value=opts.check||"";
    el("planar").value=opts.xy||"";
    el("contour-m").value=opts.contour_m??"";
    for(const k of ["pdf","gpkg","qgis","diagnose",...keys])el(k).checked=!!opts[k];
    el("extras_ack").checked=false;
    el("more").open=extra();
    refresh(s);
  }
  function render(s,job){
    const running=job.status==="running",done=job.status==="succeeded";
    s.running=running;s.job=job;
    lock(s,running);
    const stop=el("stop-export"),folder=el("export-open"),last=el("export-last");
    stop.hidden=!running;stop.disabled=!job.cancellable;
    folder.hidden=!done||!native?.openResults;
    last.hidden=false;last.replaceChildren();
    if(job.choices?.layer!==s.layer)last.append(node("strong","同次运行的其他导出 · "+job.choices?.title));
    if(running){
      const progress=node("progress");progress.max=100;progress.value=job.percent;
      last.append(node("strong",job.percent+"% · "+job.activity),progress,
        node("p","关闭此窗口后继续导出。请保持工作台运行。","muted"));
    }else if(done){
      last.append(node("strong",`已核验 ${job.count} 个文件 · ${humanBytes(job.bytes)}`),
        node("p",job.facts?.title+" · "+job.path));
      if(job.proof?.qgis)last.append(node("p",`QGIS 已在临时移动后重开 · ${job.proof.qgis.layers} 层 · 抽查 ${job.proof.qgis.values} 个有值像元`));
      last.append(node("p","报告与图层需保留在同一目录。独立精度结论见检验依据。","muted"));
    }else last.append(node("p",job.activity,job.status==="failed"?"error":"muted"));
    last.scrollIntoView({block:"nearest"});
  }
  function watch(s,job){
    if(!active(s)||job.status==="none")return;
    render(s,job);
    clearTimeout(s.timer);
    if(s.running)s.timer=setTimeout(async()=>{
      try{watch(s,await call(s,"status"));}
      catch(e){
        if(active(s)){lock(s,false);note("无法读取任务状态，请关闭并重新打开交付窗口。"+e.message,true);}
      }
    },500);
  }
  el("preview-export").onclick=async()=>{
    const s=state;if(!s?.data||s.running)return;
    if(!el("output").value.trim()){el("output").focus();return note("请选择已有目录。程序会新建文件夹并保留原文件。",true);}
    if(!el("contour-opt").hidden&&!el("contour-m").reportValidity())return;
    if(extra()&&!el("extras_ack").checked){el("more").open=true;el("extras_ack").focus();return note("请先确认所选附件范围。",true);}
    const plan=options(s),version=++s.seq;
    s.preview=null;lock(s,true);note("正在核对关联版本、图层与磁盘空间…");
    try{
      const d=await call(s,"plan",plan);
      if(!active(s)||version!==s.seq)return;
      s.preview={hash:d.hash,plan};
      const msg=[`将导出 ${d.files} 个成果图层，另附 ${d.assets} 个文件（${humanBytes(d.asset_bytes)}）。`,
          `估计峰值需预留 ${humanBytes(d.peak_bytes)}，当前可用 ${humanBytes(d.available_bytes)}。`,
          plan.options.xy_points?"包括平面量测点号、坐标和逐点偏差。":plan.options.xy?"附平面检验统计，不附逐点坐标。":"",
          d.broken.length?`已排除 ${d.broken.length} 个失效步骤。`:"",
          "将在所选目录新建 Moon 子目录。"].join("");
      el("export-last").hidden=true;el("export-open").hidden=true;
      note(msg);el("export-go").focus();
    }catch(e){if(active(s))note(e.message,true);}
    finally{if(active(s))lock(s,false);}
  };
  el("export-go").onclick=async()=>{
    const s=state;
    if(!s?.preview||s.running)return;
    if(JSON.stringify(options(s))!==JSON.stringify(s.preview.plan)){
      refresh(s);return note("交付内容有变化，请重新检查。",true);
    }
    const request=s.preview;s.preview=null;
    el("extras_ack").checked=false;
    lock(s,true);el("export-note").replaceChildren();
    try{watch(s,await call(s,"start",request));}
    catch(e){if(active(s)){lock(s,false);note(e.message,true);}}
  };
  el("stop-export").onclick=async()=>{
    const s=state;
    if(!s?.job?.cancellable)return;
    try{watch(s,await call(s,"cancel",{id:s.job.id}));}
    catch(e){if(active(s))note(e.message,true);}
  };
  el("export-open").onclick=e=>{
    const s=state;
    if(e.isTrusted&&s?.job?.status==="succeeded")
      native?.openResults?.postMessage(["delivery",s.task,s.run.id,s.job.id].join("/"));
  };
  async function show(run,step,book){
    close();
    const s=state={run,step,layer:step+"/product",task:run.task_id,seq:0,running:false};
    field.hidden=true;lock(s,true);
    el("output").value="";
    el("export-about").textContent="正在核验版本…";
    for(const k of ["stop-export","export-open","export-last"])el(k).hidden=true;
    el("export-note").replaceChildren();
    dialog.showModal();
    try{
      const b=book||await call(s,"layers");
      if(!active(s))return;
      const [info,previous]=await Promise.all([call(s,"setup",{version:b.version,layer:s.layer}),call(s,"status")]);
      if(!active(s))return;
      s.data=info;field.hidden=false;
      choices(s);resume(s,previous);lock(s,false);
      dialog.querySelector(".rv-export-body").scrollTop=0;
      watch(s,previous);
    }catch(e){if(active(s)){el("export-about").textContent="当前成果暂不可用";note(e.message,true);}}
  }
  window.resultDelivery={show,close};
})();
