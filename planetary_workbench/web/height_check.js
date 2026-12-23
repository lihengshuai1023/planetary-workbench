"use strict";
(() => {
  const e=k=>$("hc-"+k), dialog=e("dialog");
  const num=(n,d=2)=>Number.isFinite(n)?n.toLocaleString("zh-CN",{maximumFractionDigits:d}):"—";
  let session=null;
  const alive=s=>s===session&&current?.id===s.run.task_id&&dialog.open;
  function message(text,error=false){
    e("message").textContent=text;
    e("message").classList.toggle("error",error);
  }
  function selected(s){
    return s.collections.find(c=>c.id===e("data").value);
  }
  function reset(){
    const s=session;
    if(!s||s.busy)return;
    s.ticket++;s.ready=null;e("queue").disabled=e("start").disabled=true;
    e("checks").replaceChildren();
    const purpose=e("role").value,c=selected(s);
    e("confirm-row").hidden=purpose!=="check";
    const count=c?.core_by_role?.[purpose];
    e("count").textContent=c?`本组 ${num(count)} 个区内光斑 · 分组 ${c.frozen.slice(0,10)} · ${c.frame}`:"";
    e("check").disabled=!c||!count||(purpose==="check"&&!e("confirm").checked);
    message(!c?"请先获取本区激光点并冻结分组。":!count?"当前用途没有留出光斑，请切换用途或点集。":
      purpose==="check"&&!e("confirm").checked?"实际使用终检组之前，请确认已冻结成果。":"请检查研究区、基准和点集版本。");
  }
  function read(s){
    const data=selected(s);
    if(!data)throw Error("请选择冻结点集。");
    return {mode:"height_check",parent_id:s.run.id,step_id:s.step.id,collection:data.id,
      reviewed:data.frozen,purpose:e("role").value,confirm_final:e("confirm").checked,
      diameter_m:e("diameter").valueAsNumber,steep_deg:e("steep").valueAsNumber,
      alert_m:e("alert").value===""?null:e("alert").valueAsNumber};
  }
  function close(){
    session=null;
    if(dialog.open)dialog.close();
  }
  async function open(run,step){
    const s=session={run,step,path:`tasks/${run.task_id}`,collections:[],ticket:0};
    e("form").reset();e("data").replaceChildren();
    e("fields").disabled=e("check").disabled=e("queue").disabled=e("start").disabled=true;
    e("close").disabled=false;e("confirm-row").hidden=true;
    e("count").textContent="";e("checks").replaceChildren();
    const res=step.result.raster.resolution_m;
    e("diameter").max=String(Math.min(200,(res||12.5)*16));
    e("info").textContent=`${run.snapshot.title} · ${step.label} · ${num(res)} m 格距`;
    message("读取本任务的整轨分组…");dialog.showModal();dialog.scrollTop=0;
    try{
      const history=await api(s.path+"/laser/history");
      if(!alive(s))return;
      s.collections=history.collections.filter(c=>c.frozen&&!c.previous);
      for(const c of s.collections)e("data").add(new Option(`${c.name} · ${c.id.slice(0,8)}`,c.id));
      if(!s.collections.length)e("data").add(new Option("尚无本区冻结点集",""));
      reset();
    }catch(error){if(alive(s))message(error.message,true);}
    finally{if(alive(s))e("fields").disabled=false;}
  }
  e("fields").addEventListener("input",reset);
  e("fields").addEventListener("change",ev=>{
    if([e("role"),e("data")].includes(ev.target))e("confirm").checked=false;
    reset();
  });
  e("close").onclick=close;
  dialog.oncancel=ev=>{if(session?.busy)ev.preventDefault();};
  dialog.onclose=()=>{if(!dialog.open)session=null;};
  e("laser").onclick=()=>{close();window.laserUI.open();};
  e("form").onsubmit=async ev=>{
    ev.preventDefault();
    const s=session;
    if(!alive(s)||s.busy||e("check").disabled)return;
    reset();e("check").disabled=true;
    const ticket=s.ticket;
    try{
      const options=read(s);
      message("检查冻结轨道、高程单位与上游版本…");
      const plan=await api(s.path+"/production/plan","POST",options);
      if(!alive(s)||ticket!==s.ticket)return;
      const snap=plan.snapshot;
      for(const warning of snap.warnings)e("checks").append(node("p",warning));
      if(!plan.runnable)throw Error(plan.blockers.join("。"));
      s.ready={options,hash:plan.hash};
      e("queue").disabled=e("start").disabled=false;
      message(`${snap.layers.length} 份 DEM · ${snap.laser.orbits} 轨 ${num(snap.laser.n)} 点 · 预留 ${num(snap.budget.estimated_bytes/1024**3)} GiB`);
      e("checks").scrollIntoView({block:"nearest"});
    }catch(error){if(alive(s)&&ticket===s.ticket)message(error.message,true);}
    finally{if(alive(s)&&ticket===s.ticket)e("check").disabled=false;}
  };
  e("queue").onclick=()=>{
    const s=session;
    if(!s?.ready||s.busy)return;
    try{
      if(JSON.stringify(read(s))!==JSON.stringify(s.ready.options)){reset();return;}
      window.computeUI.add("production",s.ready,()=>dialog.close());
    }catch(e){message(e.message,true);}
  };
  e("start").onclick=async()=>{
    const s=session;
    if(!s?.ready||s.busy)return;
    if(JSON.stringify(read(s))!==JSON.stringify(s.ready.options)){reset();return;}
    s.busy=true;
    e("close").disabled=e("fields").disabled=e("check").disabled=e("queue").disabled=e("start").disabled=true;
    try{
      message("启动后台检验…");
      const job=await api(s.path+"/production","POST",s.ready);
      if(!alive(s))return;
      close();await window.productionUI.showRun(job.id);
    }catch(error){
      if(!alive(s))return;
      s.busy=false;e("close").disabled=e("fields").disabled=false;
      reset();message(error.message,true);
    }
  };
  function action(body,run,step,busy){
    const b=node("button","DEM 高程检验");
    b.className="hc-open";b.dataset.step=step.id;
    b.onclick=()=>open(run,step);b.disabled=busy;
    body.append(b);
  }


  const labels={stereo:"纯立体支撑",interpolation:"含局部插值",lola:"含 LOLA 补缺",mixed:"混合补缺",
    steep:"陡坡",gentle:"缓坡",unknown_slope:"坡度未知",sunward:"测高时入射角 < 90°",
    nightward:"测高时入射角 ≥ 90°",unknown_solar:"测高光照未知"};
  const status={not_evaluated:"无有效样本",tuning:"调参验证",reused:"终检轨道已复用",
    correlated:"整轨留出 · 存在同源影响",held_out:"整轨留出"};
  function table(root,rows){
    const scroll=node("div",undefined,"hc-scroll");
    const grid=node("table"),head=node("tr");
    for(const name of ["范围","有效点","轨道","偏差","RMSE","MAE","中位","NMAD","绝对 P90","绝对 P95","最小","最大","超限"])head.append(node("th",name));
    grid.append(head);
    for(const [label,q] of rows){
      const row=node("tr");
      row.append(node("td",label));
      for(const v of [q?.n??0,q?.orbits??0,q?.bias,q?.rmse,q?.mae,q?.median,q?.nmad,q?.p90,q?.p95,q?.minimum,q?.maximum,q?.exceeded])
        row.append(node("td",num(v)));
      grid.append(row);
    }
    scroll.append(grid);root.append(scroll);
  }
  function report(body,r,laser,card){
    card.classList.add("hc-report");
    const main=r.layers[0],q=main.stats;
    body.append(node("h3",status[r.status]+" · 独立绝对精度待核验"));
    if(q)body.append(node("strong",`高差 RMSE ${num(q.rmse)} m · 偏差 ${num(q.bias)} m · 绝对高差 P95 ${num(q.p95)} m`));
    body.append(node("p",`${num(main.valid)} / ${num(main.count)} 点有效（${num(main.coverage)}%） · ${q?.orbits??0} / ${laser.orbits} 轨 · ${r.coverage_cells} 个有检验值的分区`));
    const why=main.reasons;
    body.append(node("p",`格网外 ${num(why.outside)} · 边界 ${num(why.edge)} · 中心缺测 ${num(why.missing_cell)} · 邻域不全 ${num(why.missing_neighbour)}`));
    body.append(node("p",`DEM − LOLA · ${r.diameter_m?"直径 "+num(r.diameter_m)+" m，36 点平均":"光斑中心双线性取值"}${r.alert_m!=null?" · 逐点警戒值 ±"+num(r.alert_m)+" m":""} · 点覆盖率不代表面积覆盖率`));
    if(r.target_m!=null)body.append(node("p",`目标高程 RMSE ${num(r.target_m)} m · 暂无独立依据判定是否达标。`));
    for(const text of r.related)body.append(node("p",text,"prod-gap"));
    const all=node("details");
    all.append(node("summary","分源与同点对照 · 米"));
    table(all,r.layers.map(l=>[l.label,l.stats]));
    if(r.layers.length>1){
      all.append(node("p",`下表只比较所有成果都能取值的 ${num(r.n_common)} 个光斑。各组与最终成果的逐对同点比较见统计表。`));
      table(all,r.layers.map(l=>[l.label,l.all_common]));
    }
    const groups=node("details");
    groups.append(node("summary","分支撑来源、坡度和光照统计 · 米"),
      node("p",`陡坡 ≥ ${r.steep_deg}°。优先使用点表坡度，缺失时取该处 DEM 中心差分。测高时的太阳入射角不能推断成像时的阴影。`));
    table(groups,Object.entries(r.groups).map(([k,g])=>[labels[k],g.stats]));
    body.append(all,groups,node("p","成果目录含 spot-residuals.csv 逐点表、height-statistics.csv 统计表、检验位置及高差栅格。"));
  }
  window.heightCheckUI={action,report,close};
})();
