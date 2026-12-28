"use strict";
(() => {
  const el=k=>$("rv-"+k),dialog=el("export-dialog"),field=el("export-options");
  const names={terrain_fusion:"融合 DEM",dom_fusion:"融合 DOM",dem:"立体重建",ortho:"参考正射",dom:"参考 DEM 正射与 DOM",stereo_dom:"立体与正射",
    geometry:"球面校正",mosaic:"镶嵌",final_ortho:"最终地形正射",height_check:"高程检验"};
  const labels={tuning:"调参验证",reused:"重复使用",correlated:"相关检核",dependent:"相关性未排除",held_out:"留出组",not_evaluated:"未检验",external_samples:"用户声明独立的外部点样本"};
  const keys=["inputs","clouds","joint_points","spots","xy_points"];
  const assets={inputs:["input","输入影像"],clouds:["cloud","原始点云"],
    joint_points:["joint-points","逐点联合表"],spots:["spots","逐点高差表"]};
  const sha=v=>typeof v==="string"&&/^[0-9a-f]{64}$/.test(v);
  let state=null;
  const active=s=>s&&s===state&&s.task===current?.id&&dialog.open;
  const rows=()=>[...el("groups").querySelectorAll("[data-item]")];
  const extra=()=>keys.some(k=>el(k).checked);
  const count=v=>Number.isSafeInteger(v)&&v>=0;
  const validFile=f=>typeof f?.id==="string"&&!!f.id&&typeof f.role==="string"&&!!f.role&&
    sha(f.sha256)&&count(f.size)&&f.size>0;
  const sameFile=(a,b)=>!!a&&!!b&&["id","size","role","sha256"].every(k=>a[k]===b[k]);
  function sources(data,check){
    const groups=data.runs.slice();
    if(check){
      const exam=data.checks.find(c=>c.id===check);
      if(exam)groups.push({...exam,run:exam.id,mode:"height_check"});
    }
    return groups;
  }
  function examPurpose(c){
    const only=c.comparison_only===true?({tuning:"仅作高程对照",not_evaluated:"仅作高程对照 · 无有效样本"})[c.status]:null;
    return only||labels[c.status]||"检验用途未核实";
  }
  const sampling=c=>window.heightCheckUI?.sampling?.(c.diameter_m,c.sampling_source);
  function primaryInspection(data){
    const [main,parent]=data.runs;
    if(main.mode!=="height_check")return "";
    const c=main.inspection||{};
    const dems=parent?.items.filter(row=>row.kind==="dem"&&row.role==="product")||[];
    const verified=c.parent&&parent?.run===c.parent&&dems.some(row=>row.step===c.step);
    const dem=verified?c.parent.slice(0,8)+(dems.length>1?"/"+c.step:""):"未核实";
    return [examPurpose(c),sampling(c)||"取样未核实","上游 DEM "+dem].join(" · ");
  }
  function examLabel(s,id,verified=true){
    const exam=verified&&s.data.checks.find(c=>c.id===id);
    return ["高程检验 "+id.slice(0,8),exam&&sampling(exam)].filter(Boolean).join(" · ");
  }
  function verifyPreview(s,plan,d){
    const directory="/"+plan.directory.split("/").filter(x=>x&&x!==".").join("/");
    const groups=sources(s.data,plan.options.check);
    const invalid=()=>{throw Error("交付预演不完整或与当前任务、版本、目录或选项不符，请重新检查。");};
    if(!sha(d?.hash)||d.task_id!==s.task||d.version!==plan.version||d.run!==s.run.id||
        d.layer!==s.layer||d.directory!==directory||!Array.isArray(d.broken)||
        ![d.files,d.source_bytes,d.assets,d.asset_bytes,d.peak_bytes,d.available_bytes].every(count)||
        d.peak_bytes<d.asset_bytes||d.available_bytes<d.peak_bytes||
        (d.files===0)!==(plan.options.format==="none")||
        Object.keys(plan.options).some(k=>d.formats?.[k]!==plan.options[k])||
        !Array.isArray(d.runs)||d.runs.length!==groups.length||
        new Set(groups.map(g=>g.run)).size!==groups.length||
        (plan.options.check&&groups.at(-1).run!==plan.options.check))invalid();
    const main=groups[0].items.find(a=>a.id===s.layer);
    if(!validFile(main)||d.current?.run!==s.run.id||!sameFile(d.current,main)||
       !Array.isArray(d.layers)||d.layers.length!==d.files)invalid();
    const layers=new Map();
    if(plan.options.format!=="none")for(const [i,g] of groups.entries()){
      const selected=i<plan.groups.length?new Set(plan.groups[i].layers):null;
      if(!Array.isArray(g.items))invalid();
      for(const row of g.items){
        if(selected&&!selected.delete(row.id))continue;
        const key=g.run+"/"+row.id;
        if(!validFile(row)||layers.has(key))invalid();
        layers.set(key,row);
      }
      if(selected?.size)invalid();
    }
    let sourceBytes=0;
    for(const file of d.layers){
      const key=file?.run+"/"+file?.id;
      if(!sameFile(file,layers.get(key)))invalid();
      layers.delete(key);sourceBytes+=file.size;
    }
    if(layers.size||d.source_bytes!==sourceBytes)invalid();
    const requested=new Set(Object.entries(assets).filter(([k])=>plan.options[k]).map(([,a])=>a[0]));
    const missing=()=>{throw Error("未能核实"+(plan.options.joint_points?"逐点联合表或其他":"")+"附件的来源、类别、份数或大小。请重新检查交付内容。");};
    const expected=new Map();
    for(const [i,g] of groups.entries()){
      const receipt=d.runs[i];
      if(receipt?.id!==g.run||receipt.mode!==g.mode||!sha(g.record)||receipt.record!==g.record||
          (i<s.data.runs.length?receipt.version!==g.version:
            receipt.snapshot!==g.version||receipt.version!==g.index_version))invalid();
      if(!Array.isArray(g.attachments)||Object.keys(assets).some(k=>plan.options[k]&&g.unavailable?.[k]))missing();
      if(plan.options.joint_points&&!!g.joint_points!==g.attachments.some(f=>f.role==="joint-points"))missing();
      const identities=new Set();
      for(const f of g.attachments){
        if(!requested.has(f.role))continue;
        const key=f.role+"/"+f.id;
        if(!validFile(f)||identities.has(key))missing();
        identities.add(key);
        const prior=expected.get(f.sha256);
        if(prior){
          if(prior.role!==f.role||prior.size!==f.size)missing();
        }else expected.set(f.sha256,{...f,run:g.run});
      }
    }
    // Repeated registered inputs share a file. Every distinct copy in the preview
    // must still match a selected role, the first owning run and its frozen size.
    if(!Array.isArray(d.attachments)||d.attachments.length!==d.assets||expected.size!==d.assets)missing();
    let total=0;
    const tables=[];
    for(const file of d.attachments){
      const row=expected.get(file?.sha256);
      if(!sameFile(file,row)||file.run!==row.run)missing();
      expected.delete(file.sha256);
      total+=file.size;requested.delete(file.role);
      if(file.role==="joint-points")tables.push(file);
    }
    if(requested.size||total!==d.asset_bytes||!count(total))missing();
    if(plan.options.joint_points){
      if(!Array.isArray(d.joint_points)||d.joint_points.length!==tables.length||
         tables.some((f,i)=>f.run!==d.joint_points[i]?.run||f.size!==d.joint_points[i]?.size))missing();
    }else if(d.joint_points!==undefined)missing();
    return tables;
  }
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
      series:el("comparison").value||null,
      contour_m:!el("contour-opt").hidden&&el("contour-m").value?el("contour-m").valueAsNumber:null};
    for(const key of ["qgis","gpkg","diagnose","pdf","extras_ack",...keys])opts[key]=el(key).checked;
    const groups=s.data.runs.map(group=>({run:group.run,version:group.version,record:group.record,layers:
      rows().filter(a=>a.checked&&a.dataset.group===group.run&&opts.format!=="none").map(a=>a.dataset.item)}));
    return {groups,layer:s.layer,version:s.data.version,directory:el("output").value,options:opts};
  }
  function refresh(s){
    if(!active(s)||!s.data||s.running)return;
    s.preview=null;s.seq++;
    el("export-go").disabled=true;
    if(s.job?.status==="succeeded"&&(s.job.choices.options?.check||"")!==el("exam").value){
      el("export-last").hidden=true;el("export-open").hidden=true;
    }
    const raster=el("format").value!=="none";
    el("groups").hidden=!raster;
    el("pdf").disabled=!s.data.capabilities.pdf;
    const groups=sources(s.data,el("exam").value);
    const messages=[...s.capabilities];
    for(const [key,[role]] of Object.entries(assets)){
      const origin=groups.find(g=>g.unavailable?.[key]);
      const unavailable=origin?.unavailable[key];
      el(key).disabled=!!unavailable||!groups.some(g=>g.attachments.some(f=>f.role===role));
      el(key).title=unavailable||(el(key).disabled?"当前来源中没有可附加的文件。":"");
      if(unavailable)messages.push("运行 "+origin.run.slice(0,8)+" 的"+assets[key][1]+"不可附加。"+unavailable+"。");
    }
    el("cap").textContent=messages.join(" ");
    el("cap").hidden=!messages.length;
    el("qgis").disabled=!raster||!s.data.capabilities.qgis;
    el("contour-opt").hidden=!el("gpkg").checked||s.type!=="elevation";
    el("xy_points").disabled=!el("planar").value;
    for(const key of ["pdf","qgis",...keys])if(el(key).disabled)el(key).checked=false;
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
    const shortcuts=[["全选",()=>true],["主产品",a=>a.dataset.role==="product"],["取消可选",()=>false]];
    const pair=["dem/product","mosaic/product"];
    if(!i&&q.mode==="stereo_dom"&&pair.includes(s.layer)&&
       pair.every(id=>q.items.some(a=>a.id===id&&a.role==="product"))){
      shortcuts.unshift(["只选 DEM 和 DOM",a=>pair.includes(a.dataset.item)]);
    }
    for(const [text,fn] of shortcuts){
      const button=node("button",text);
      button.type="button";
      button.onclick=()=>{
        for(const a of body.querySelectorAll("[data-item]"))if(!a.disabled)a.checked=fn(a);
        refresh(s);
      };
      actions.append(button);
    }
    actions.append(select);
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
    s.primaryInspection=primaryInspection(d);
    el("export-about").textContent=[primary.title,"运行 "+s.run.id.slice(0,8),s.primaryInspection,
      (s.run.snapshot?.output_scope==="images"?"按冻结影像范围导出":"按冻结研究区导出")].filter(Boolean).join(" · ");
    el("format").value=d.defaults.format;
    el("groups").replaceChildren(...d.runs.map((g,i)=>group(s,g,i)));
    el("groups").classList.toggle("rv-short-groups",d.runs.reduce((n,g)=>n+g.items.length,0)<=12);
    el("exam").replaceChildren(new Option("不附加其他检验",""),...d.checks.map(c=>
      new Option([c.label,examPurpose(c),sampling(c),c.id.slice(0,8)].filter(Boolean).join(" · "),c.id)));
    el("exam-label").hidden=!d.checks.length;
    const meaning={external_samples:"外部样本",no_evidence:"无有效点",dependent:"相关或模拟",tune:"开发复核",relative:"相对配准"};
    el("planar").replaceChildren(new Option("不附加平面检验",""),...d.planar.map(p=>
      new Option(meaning[p.evidence]+" · "+p.n+"/"+p.total+" 点 · "+new Date(p.created).toLocaleString("zh-CN"),p.id)));
    el("planar-label").hidden=!d.planar.length;
    const groups=d.series?.items||[],stale=d.series?.unavailable||0;
    el("comparison").replaceChildren(new Option("不附加对照组",""),...groups.map(x=>
      new Option(x.title+" · "+x.count+" 版 · "+x.runs.join(" / "),x.id)));
    el("comparison-label").hidden=!groups.length;
    el("comparison-note").hidden=!groups.length&&!stale;
    el("comparison-note").textContent=(groups.length?"重算逐版覆盖变化与全组共同样本差值，附统计、代表位置和版本信息。":"")+
      (stale?stale+" 组暂不可用，请回到成果对比核对原文件和版本。":"");
    el("more").open=false;el("contour-m").value="";
    for(const k of ["pdf","gpkg","qgis","diagnose","extras_ack",...keys])el(k).checked=!!d.defaults[k];
    const messages=[];
    if(d.unavailable_checks)messages.push(d.unavailable_checks+" 份高程检验的文件、取样或版本无法核对，已从选项中排除。请检查原运行记录。");
    if(!d.capabilities.pdf)messages.push("PDF 需中文字体与 PyCairo。");
    if(!d.capabilities.qgis)messages.push("QGIS 工程需安装系统 PyQGIS。");
    s.capabilities=messages;
    refresh(s);
  }
  function sameSources(s,c){
    if(!c?.options||!Array.isArray(c.groups))return false;
    const id=c.options.check,groups=sources(s.data,id);
    if(id!=null&&groups.length===s.data.runs.length)return false;
    return groups.length===c.groups.length&&groups.every((g,i)=>{
      const r=c.groups[i],version=i<s.data.runs.length?g.version:g.index_version;
      if(r?.run!==g.run||r.record!==g.record||r.version!==version||!Array.isArray(r.layers))return false;
      const available=new Set(g.items.map(item=>item.id));
      return r.layers.every(key=>available.delete(key));
    });
  }
  // A matching plan hash alone cannot tell the user which inspection the receipt describes.
  function sameChoices(a,b){
    if(!a?.options||!b?.options||a.version!==b.version||a.layer!==b.layer||a.directory!==b.directory||
       Object.keys(a.options).length!==Object.keys(b.options).length||
       Object.keys(b.options).some(k=>a.options[k]!==b.options[k])||
       !Array.isArray(a.groups)||!Array.isArray(b.groups)||a.groups.length!==b.groups.length)return false;
    return b.groups.every((g,i)=>{
      const r=a.groups[i];
      return r?.run===g.run&&r.record===g.record&&r.version===g.version&&
        Array.isArray(r.layers)&&Array.isArray(g.layers)&&r.layers.length===g.layers.length&&
        g.layers.every((key,j)=>r.layers[j]===key);
    });
  }
  function resume(s,job){
    const c=job.choices;
    if(!c||c.version!==s.data.version||c.layer!==s.layer)return;
    if(!sameSources(s,c)){
      s.skipped="关联运行或高程检验已变化，未沿用上次的交付选择。请重新核对目录、图层和附件。";
      return;
    }
    const selected=new Set();
    for(const [i,group] of s.data.runs.entries()){
      for(const layer of c.groups[i].layers)selected.add(group.run+"/"+layer);
    }
    const opts=c.options;
    el("output").value=c.directory;
    el("format").value=opts.format;
    if(opts.format!=="none")for(const a of rows())if(!a.disabled)a.checked=selected.has(a.dataset.group+"/"+a.dataset.item);
    const skipped=[];
    for(const [key,id,title] of [["exam",opts.check,"高程检验"],["planar",opts.xy,"平面检验"],["comparison",opts.series,"对照组"]]){
      const found=id&&[...el(key).options].some(o=>o.value===id);
      el(key).value=found?id:"";
      if(id&&!found)skipped.push(title);
    }
    el("contour-m").value=opts.contour_m??"";
    for(const k of ["pdf","gpkg","qgis","diagnose",...keys])el(k).checked=!!opts[k];
    el("extras_ack").checked=false;
    refresh(s);
    el("more").open=extra();
    for(const [key,title] of Object.entries({pdf:"PDF",qgis:"QGIS",inputs:"输入影像",clouds:"点云",joint_points:"逐点联合表",spots:"逐点检核表",xy_points:"平面量测点位"}))
      if(opts[key]&&!el(key).checked)skipped.push(title);
    if(skipped.length)s.skipped="上次选择的"+skipped.join("、")+"目前不可用，已取消勾选。请核对本次交付内容。";
  }
  // 首次查询可能中断，或上批交付尚未结束。状态确定后再带入本次指定的检验。
  function applyInspection(s){
    if(!s.inspection)return;
    const {check,xy}=s.inspection;
    s.inspection=null;
    const select=el(check?"exam":"planar"),id=check||xy;
    el("exam").value=el("planar").value="";
    el("xy_points").checked=el("spots").checked=el("extras_ack").checked=false;
    if(![...select.options].some(o=>o.value===id)){
      lock(s,true);
      return note("指定检验已不可用，请关闭并重新核对本版记录。",true);
    }
    select.value=id;refresh(s);
    note("已选中"+(check?examLabel(s,id):"平面检验 "+id.slice(0,8))+"，默认不附加原始点位。请核对交付内容后预演。");
  }
  function render(s,job){
    const running=job.status==="running",done=job.status==="succeeded";
    s.running=running;s.job=job;
    lock(s,running);
    const stop=el("stop-export"),folder=el("export-open"),last=el("export-last");
    stop.hidden=!running;stop.disabled=!job.cancellable;
    folder.hidden=!done||!native?.openResults;
    last.hidden=false;last.replaceChildren();
    const linked=job.choices.version===s.data.version&&job.choices.layer===s.layer&&sameSources(s,job.choices);
    const exam=job.choices.options?.check;
    if(job.choices&&job.choices.version!==s.data.version)last.append(node("strong","此前版本的导出 · "+job.choices.title));
    else if(job.choices&&job.choices.layer!==s.layer)last.append(node("strong","同次运行的其他导出 · "+job.choices.title));
    else if(!linked)last.append(node("strong","历史导出 · 关联依据已变化"));
    else if(!running&&s.expected?.hash!==job.plan_hash)last.append(node("strong","上次导出记录"));
    if(linked&&s.primaryInspection)last.append(node("p","高程检验 "+s.run.id.slice(0,8)+" · "+s.primaryInspection));
    if(typeof exam==="string"&&exam)last.append(node("p",examLabel(s,exam,linked)));
    if(running){
      const progress=node("progress");progress.max=100;progress.value=job.percent;
      last.append(node("strong",job.percent+"% · "+(job.activity||"正在导出")),progress,
        node("p","关闭此窗口后继续导出。请保持工作台运行。","muted"));
    }else if(done){
      last.append(node("strong",`已核验 ${job.count} 个文件 · ${humanBytes(job.bytes)}`),
        node("p",job.facts?.title+" · "+job.path));
      if(job.history_unavailable)last.append(node("p","已导出，但没能保存回执。请记下目录，重启后可能只显示较早的批次。","error"));
      if(job.assets)last.append(node("p",`其中附件 ${job.assets} 份 · ${humanBytes(job.asset_bytes)}`));
      const gis=job.proof?.qgis;
      if(gis)last.append(node("p","QGIS 已在临时移动后重开 · "+
        (count(gis.layers)?gis.layers+" 层":"图层数未记录")+" · "+
        (!count(gis.values)?"抽查数未记录":gis.values?`抽查 ${gis.values} 个有效波段值`:"无可抽查的有效值")));
      last.append(node("p","报告与图层需保留在同一目录。独立精度结论见检验依据。","muted"));
    }else if(job.status==="stale"){
      last.append(node("strong","历史交付 · 文件待复核","error"),node("p",job.activity),node("p",job.path,"muted"));
    }else last.append(node("p",job.activity,job.status==="failed"?"error":"muted"));
    last.scrollIntoView({block:"nearest"});
  }
  async function query(s,action="status",body={}){
    if(!active(s))return;
    clearTimeout(s.timer);
    const ticket=++s.seq,check=el("export-recheck");
    const latest=()=>active(s)&&ticket===s.seq;
    const previous=s.job?.id;
    s.running=true;s.preview=null;lock(s,true);
    check.disabled=true;el("stop-export").disabled=true;
    try{
      const job=await call(s,action,body);
      if(!latest())return;
      if(job?.status!=="none"&&s.expected&&s.expected.hash===job?.plan_hash&&!sameChoices(job.choices,s.expected.choices))
        throw Error("交付回执中的检验、来源版本或导出选项与本次预演不符。");
      if(!["running","succeeded","failed","cancelled","stale","none"].includes(job?.status)||
         (job.status==="none"?action!=="status"||!(Object.keys(job).length===1||
              Object.keys(job).length===2&&job.history_unavailable===true):!job.id||job.run!==s.run.id||job.task_id!==s.task||
            !sha(job.plan_hash)||!job.choices?.version||!job.choices.layer)||
         (previous&&previous===job.id&&(s.job.plan_hash!==job.plan_hash||!sameChoices(job.choices,s.job.choices)))||
         (job.status==="running"&&(!count(job.percent)||job.percent>100))||
         (job.status==="stale"&&(!job.path||!job.activity))||
         (job.status==="succeeded"&&(!count(job.count)||!job.count||!count(job.bytes)||!job.bytes||!job.path||!job.facts?.title||
            !count(job.assets)||!count(job.asset_bytes)||!!job.assets!==!!job.asset_bytes||
            job.assets>=job.count||job.asset_bytes>=job.bytes||
            (s.expected?.hash===job.plan_hash&&(job.assets!==s.expected.assets||job.asset_bytes!==s.expected.bytes))))||
         (action==="cancel"&&job.id!==body.id)||
         (action==="start"&&(job.plan_hash!==body.hash||job.id===s.previousExport||
            job.choices.version!==body.plan.version||job.choices.layer!==s.layer)))
        throw Error("未收到有效的交付状态。");
      check.hidden=job.status!=="stale";check.disabled=false;
      s.running=false;
      if(s.initial){
        s.initial=false;
        resume(s,job);
      }
      if(job.status==="none"){
        s.job=null;s.expected=null;lock(s,false);
        for(const k of ["stop-export","export-last","export-open"])el(k).hidden=true;
        note(job.history_unavailable?"上次交付记录无法核对。请先查看原导出目录，如需再次导出请重新选择并预演。":
          previous||s.unknown?"当前运行没有正在执行的导出。请核对已有目录，再重新检查交付内容。":"",!!job.history_unavailable);
        s.unknown=false;
        applyInspection(s);
        return;
      }
      if(s.unknown&&s.previousExport===job.id)
        s.replaced="未查到新批次。下方显示上一次导出的记录，请核对目录后再提交。";
      else if(previous&&previous!==job.id)s.replaced="批次已更换，以下为当前批次 "+job.id+" 的状态。";
      else if(s.expected&&s.expected.hash!==job.plan_hash)
        s.replaced="下方是其他交付方案的批次 "+job.id+"，本次提交尚未确认。请核对目录。";
      if(s.unknown||s.replaced)note(s.replaced||"已恢复查询 · 批次 "+job.id);
      s.unknown=false;
      render(s,job);
      if(s.running){
        if(s.inspection)note("上批导出结束后将带入指定检验。");
        s.timer=setTimeout(()=>query(s),500);
      }else if(s.inspection)applyInspection(s);
      else if(s.skipped){note(s.skipped);s.skipped="";}
    }catch(e){
      if(!latest())return;
      s.running=true;s.unknown=true;lock(s,true);
      for(const k of ["stop-export","export-last","export-open"])el(k).hidden=true;
      check.hidden=false;check.disabled=false;
      note((previous?"交付批次 "+previous:"当前导出")+" 状态待确认。请重新查询，确认后台状态前暂不能重复提交。"+e.message,true);
    }
  }
  el("export-recheck").onclick=()=>{
    if(state?.unknown||(state?.job?.status==="stale"&&!state.running)){
      el("extras_ack").checked=false;
      query(state);
    }
  };
  el("preview-export").onclick=async()=>{
    const s=state;if(!active(s)||!s.data||s.running||field.disabled)return;
    s.preview=null;el("export-go").disabled=true;
    if(!el("output").value.trim()){el("output").focus();return note("请选择已有目录。程序会新建文件夹并保留原文件。",true);}
    if(!el("contour-opt").hidden&&!el("contour-m").reportValidity())return;
    if(extra()&&!el("extras_ack").checked){el("more").open=true;el("extras_ack").focus();return note("请先确认所选附件范围。",true);}
    const plan=options(s),version=++s.seq;
    lock(s,true);note("正在核对关联版本、图层与磁盘空间…");
    try{
      const d=await call(s,"plan",plan);
      if(!active(s)||version!==s.seq)return;
      if(JSON.stringify(options(s))!==JSON.stringify(plan))throw Error("交付内容有变化，请重新检查。");
      const tables=verifyPreview(s,plan,d).map(p=>
        (p.run===d.run?"本次运行 ":"上游运行 ")+p.run.slice(0,8)+"（"+humanBytes(p.size)+"）").join("、");
      const breakdown=Object.values(assets).flatMap(([role,title])=>{
        const files=d.attachments.filter(f=>f.role===role);
        return files.length?[title+" "+files.length+" 份 · "+humanBytes(files.reduce((n,f)=>n+f.size,0))]:[];
      });
      const primary=plan.groups[0]?.layers||[];
      const pair=s.data.runs[0].mode==="stereo_dom"&&primary.includes("dem/product")&&primary.includes("mosaic/product");
      const extraLayers=plan.options.check?d.layers.filter(l=>l.run===plan.options.check).length:0;
      const msg=[plan.options.format==="none"?"导出质检资料，不含成果栅格。":
        `将导出 ${d.files} 个图层，已选 ${d.files-extraLayers} 个${pair?"（含 DEM 和 DOM）":""}${extraLayers?"，另附 "+extraLayers+" 个高程检验图层":""}。`,
          d.assets?`另附 ${d.assets} 个文件（${humanBytes(d.asset_bytes)}）。`+breakdown.join("，")+"。":"",
          tables?"其中逐点联合表 CSV 来自"+tables+"，含月面投影坐标、高程、贡献权重和来源。":"",
          `估计峰值需预留 ${humanBytes(d.peak_bytes)}，当前可用 ${humanBytes(d.available_bytes)}。`,
          s.primaryInspection?s.primaryInspection+"。":"",
          plan.options.check?"附"+examLabel(s,plan.options.check)+"。":"",
          plan.options.xy?"平面检验 "+plan.options.xy.slice(0,8)+"。":"",
          plan.options.xy_points?"包括平面量测点号、坐标和逐点偏差。":plan.options.xy?"附平面检验统计，不附逐点坐标。":"",
          plan.options.series?"附逐版变化、代表位置与共同样本统计，其他版本的文件不会随对照组复制。":"",
          d.broken.length?`已排除 ${d.broken.length} 个失效步骤。`:"",
          "将在所选目录新建 Moon 子目录。"].join("");
      el("export-last").hidden=true;el("export-open").hidden=true;
      // Include automatic inspection layers and the canonical output directory. The
      // server clears attachment consent in every receipt, including running jobs.
      const groups=d.runs.map(g=>({run:g.id,version:g.version,record:g.record,
        layers:d.layers.filter(l=>l.run===g.id).map(l=>l.id)}));
      const expected={...plan,directory:d.directory,options:{...plan.options,extras_ack:false},groups};
      note(msg);s.preview={hash:d.hash,plan,choices:expected,assets:d.assets,bytes:d.asset_bytes};
    }catch(e){if(active(s)&&version===s.seq)note(e.message,true);}
    finally{if(active(s))lock(s,false);}
    if(active(s)&&s.preview)el("export-go").focus();
  };
  el("export-go").onclick=async()=>{
    const s=state;
    if(!active(s)||!s.preview||s.running)return;
    if(JSON.stringify(options(s))!==JSON.stringify(s.preview.plan)){
      refresh(s);return note("交付内容有变化，请重新检查。",true);
    }
    const request=s.preview;s.preview=null;
    el("extras_ack").checked=false;
    s.expected=request;
    s.previousExport=s.job?.id;s.job=null;s.replaced="";el("export-note").replaceChildren();
    await query(s,"start",{hash:request.hash,plan:request.plan});
  };
  el("stop-export").onclick=async()=>{
    const s=state;
    if(!s?.job?.cancellable||s.unknown)return;
    await query(s,"cancel",{id:s.job.id});
  };
  el("export-open").onclick=e=>{
    const s=state;
    if(e.isTrusted&&active(s)&&s.job?.status==="succeeded")
      native?.openResults?.postMessage(["delivery",s.task,s.run.id,s.job.id].join("/"));
  };
  async function show(run,step,book,inspection=null){
    if(!current?.id||run?.task_id!==current.id)return;
    close();
    const s=state={run,step,layer:step+"/product",task:run.task_id,seq:0,running:false,initial:true,inspection};
    field.hidden=true;lock(s,true);
    el("output").value="";
    el("export-about").textContent="正在核验版本…";
    for(const k of ["stop-export","export-open","export-last","export-recheck"])el(k).hidden=true;
    el("export-note").replaceChildren();
    dialog.showModal();
    try{
      const b=book||await call(s,"layers");
      if(!active(s))return;
      if(b.run!==run.id)throw Error("运行记录不一致，请重新打开成果。");
      const info=await call(s,"setup",{version:b.version,layer:s.layer});
      if(!active(s))return;
      if(info?.task_id!==s.task||info.version!==b.version||info.selected!==s.layer||
         !Array.isArray(info.runs)||info.runs[0]?.run!==run.id||info.runs[0].version!==b.version||
         new Set(info.runs.map(g=>g.run)).size!==info.runs.length||
         info.runs.some(g=>!g.run||!g.version||!sha(g.record)||!Array.isArray(g.items)||!Array.isArray(g.attachments)||
           g.items.some(a=>a.run!==g.run||!validFile(a))||new Set(g.items.map(a=>a.id)).size!==g.items.length)||
         !Array.isArray(info.checks)||new Set(info.checks.map(c=>c.id)).size!==info.checks.length||
         info.checks.some(c=>!c.id||!sha(c.version)||!sha(c.index_version)||!sha(c.record)||info.runs.some(g=>g.run===c.id))||
         !info.runs[0].items.some(a=>a.id===s.layer&&a.step===step&&a.role==="product"))
        throw Error("交付版本或主图已变化，请重新打开成果。");
      s.data=info;field.hidden=false;
      choices(s);
      dialog.querySelector(".rv-export-body").scrollTop=0;
      await query(s);
    }catch(e){if(active(s)){el("export-about").textContent="当前成果暂不可用";note(e.message,true);}}
  }
  window.resultDelivery={show,close};
})();
