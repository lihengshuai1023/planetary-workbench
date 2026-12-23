"use strict";
(() => {
  const el=k=>$("tg-"+k),dialog=$("targets-dialog"),form=$("targets-form");
  const fields=["dem_m","dom_m","vertical_m","horizontal_m","repeat","coverage","max_gap_m2","budget","seconds_per_mpx"];
  const fills=["lola","interpolate"];
  const tips={
    trial:"先用粗格网核对流程和产物，建议限制试算范围。",
    standard:"适合常规生产。按影像与项目要求调整格距和误差。",
    precise:"提高重复覆盖要求。请填写项目精度，另行准备独立检查数据。",
    joint:"为阴影区与多源选片保留冗余。同源像对负责立体，跨源连接用于控制。",
    reference:"使用已有参考地形时主要检查 DOM。请在影像处理中绑定 DEM。",
    repair:"先把研究区改为待补范围，再检查弱覆盖和连续缺口。"
  };
  let task=null,record=null,scope=0,busy=false;
  const fmt=n=>Number(n.toFixed(4)).toLocaleString("zh-CN",{maximumFractionDigits:4});
  const area=n=>n==null?"未统计":n>=1e6?fmt(n/1e6)+" km²":fmt(n)+" m²";
  const saved=()=>current&&task===current.id&&record?.settings?record:null;
  function summary(r){
    const s=r.settings;
    return "目标 v"+r.version+" · DEM "+s.dem_m+" m · DOM "+s.dom_m+" m · "+s.coverage+"% / 至少 "+s.repeat+" 次"+
      (s.max_gap_m2!=null?" · 最大缺口 "+area(s.max_gap_m2):"")+
      (s.vertical_m!=null?" · 高程 RMSE ≤ "+s.vertical_m+" m":"")+
      (s.horizontal_m!=null?" · 平面 RMSE ≤ "+s.horizontal_m+" m":"");
  }
  function useGrid(force=false){
    const s=saved()?.settings;if(!s)return;
    if(force)delete $("prod-res").dataset.edited;
    if(!$("prod-res").dataset.edited)$("prod-res").value=$("prod-mode").value==="dem"?s.dem_m:s.dom_m;
    if(force)$("prod-dem-res").value=s.dem_m;
  }
  function syncSelection(){
    const s=saved()?.settings;
    for(const name of ["target","repeat","budget","rmse","spacing"]){
      const input=$("sm-"+name);
      input.readOnly=!!s;input.title=s?"在「生产目标」中修改":"";
    }
    $("sm-lola").disabled=!!s;
    if(!s)return;
    $("sm-target").value=s.coverage;$("sm-repeat").value=s.repeat;
    $("sm-budget").value=s.budget==null?"":s.budget/1e6;
    $("sm-spacing").value=s.dem_m;$("sm-rmse").value=s.vertical_m??"";
    $("sm-lola").checked=s.fills.includes("lola");
  }
  function refresh(apply=false){
    const active=saved();
    for(const button of document.querySelectorAll("[data-tg]")){
      button.textContent="生产目标"+(active?" v"+active.version:"");
      button.title=active?summary(active):"给选片、影像处理与验收设置共同目标";
    }
    $("prod-target-note").hidden=!active;
    $("prod-target-note").textContent=active?summary(active):"";
    if(apply){
      useGrid(true);
      window.productionUI?.invalidate("生产目标已更新");
      syncSelection();
      if($("smart-dialog").open)window.selectionUI?.goalsChanged();
    }
  }
  async function load(id){
    const ticket=++scope;
    task=id;record=null;
    if(dialog.open)dialog.close();
    refresh();
    const result=await api("tasks/"+id+"/analysis/targets");
    if(ticket!==scope||current?.id!==id)return;
    record=result;
    refresh(!!record.settings);
  }
  function fill(s){
    el("preset").value=s.preset;el("tip").textContent=tips[s.preset];
    for(const k of fields)el(k).value=s[k]==null?"":k==="budget"?s[k]/1e6:s[k];
    for(const k of fills)el(k).checked=s.fills.includes(k);
    el("time").open=s.seconds_per_mpx!=null;
    el("error").textContent="";
  }
  async function open(){
    if(!current||dialog.open||busy)return;
    const owner=current.id,ticket=scope;
    try{
      const fresh=await api("tasks/"+owner+"/analysis/targets");
      if(owner!==current?.id||ticket!==scope||dialog.open)return;
      const changed=record?.version!==fresh.version;
      record=fresh;task=owner;refresh(changed);
      el("preset").replaceChildren(...Object.entries(record.presets).map(([k,v])=>new Option(v.title,k)));
      el("disable").hidden=!record.settings;
      el("version").textContent=record.settings?"当前 v"+record.version:"尚未启用";
      fill(record.settings||record.presets.standard.values);
      dialog.showModal();
      dialog.querySelector(".tg-content").scrollTop=0;
    }catch(e){fail(e);}
  }
  function values(){
    const s={preset:el("preset").value,fills:fills.filter(k=>el(k).checked)};
    for(const k of fields)s[k]=el(k).value===""?null:el(k).valueAsNumber;
    if(s.budget!=null)s.budget=Math.round(s.budget*1e6);
    return s;
  }
  async function save(settings){
    if(busy||!current||current.id!==task)return;
    const ticket=scope;
    busy=true;el("error").textContent="";
    const controls=Array.from(form.querySelectorAll("input,select,button"));
    controls.forEach(i=>i.disabled=true);
    try{
      const data=await api("tasks/"+task+"/analysis/targets","POST",{settings,version:record.version});
      if(scope!==ticket||current?.id!==task)return;
      record=data;refresh(true);dialog.close();
      status(settings?"已应用"+summary(record)+"。已完成的运行保留原目标。":"本任务已停用生产目标，保留历史版本");
    }catch(e){el("error").textContent=e.message;}
    finally{busy=false;controls.forEach(i=>i.disabled=false);}
  }
  form.onsubmit=e=>{e.preventDefault();save(values());};
  el("preset").onchange=()=>{
    // 预设只调整生产目标，保留用户对开销和数据补缺的选择。
    const {budget,fills,seconds_per_mpx,max_gap_m2,vertical_m,horizontal_m}=values();
    fill({...record.presets[el("preset").value].values,budget,fills,seconds_per_mpx,max_gap_m2,vertical_m,horizontal_m});
  };
  el("disable").onclick=()=>save(null);
  dialog.oncancel=e=>{if(busy)e.preventDefault();};
  el("close").onclick=()=>dialog.close();
  for(const b of document.querySelectorAll("[data-tg]"))b.addEventListener("click",open);
  function drawPlan(target,s){
    if(!s.targets)return;
    const seconds=s.budget.estimated_seconds;
    target.append(node("p",summary(s.targets)));
    if(s.options.trial){
      target.append(node("p","仅比较小窗匹配结果。全区耗时、覆盖率与精度待正式生产后检查。","prod-note"));
      return;
    }
    target.append(node("p",seconds!=null?"按原幅输入 "+s.budget.input_mpx+" MP 和本机同工序速率估计约 "+fmt(seconds/60)+" 分钟，未计下载。":
        "预计耗时待核验。可在「生产目标」填写本机同工序实测速率。","prod-note"));
  }
  function drawReport(r){
    const box=el("report");box.replaceChildren();box.hidden=!r?.results?.length;
    if(box.hidden)return;
    box.append(node("strong",summary(r)));
    const wrap=node("details");
    wrap.append(node("summary","逐景正射检查"));
    for(const item of r.results){
      const repeat=r.settings.repeat;
      const title=item.label+" · "+item.spacing+" m"+(item.spacing_ok?"":"（比目标粗）")+(item.basis==="stereo"?" · 纯立体 ":item.basis==="usable"?" · 影像可用 ":" · 有值 ")+fmt(item.coverage)+"%";
      const multi=repeat>1?" · ≥ "+repeat+" 次覆盖 "+(item.repeat_coverage==null?"待核验":fmt(item.repeat_coverage)+"%"):"";
      const gap=" · 最大缺口 "+area(item.largest_gap_m2)+(item.basis==="usable"?" · 显示完整率 "+fmt(item.completeness)+"%":item.basis==="stereo"?
        " · ≥ "+repeat+" 对无共景覆盖 "+fmt(item.disjoint_coverage)+"% · 最终完整率 "+fmt(item.completeness)+"%":"");
      const missed=item.coverage_ok===false||item.gap_ok===false||!item.spacing_ok;
      const line=node("p",title+multi+gap+(item.coverage_ok===false?" · 覆盖不足":"")+
          (item.gap_ok===false?" · 缺口超限":""),missed?"tg-miss":undefined);
      if(item.kind==="ortho"&&r.results.some(k=>k.kind==="mosaic"))wrap.append(line);
      else box.append(line);
    }
    if(wrap.childElementCount>1)box.append(wrap);
    box.append(node("p","按成果投影格网统计有效像元与四邻域无值区。独立平面与高程精度尚未检验。","muted"));
  }
  window.targetsUI={load,saved,useGrid,syncSelection,drawPlan,drawReport,area};
})();
