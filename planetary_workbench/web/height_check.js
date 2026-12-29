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
  // 普通双景也可能没有联合相机解。只转述固定提示，不改冻结快照、告警或检验判定。
  const missingLineage="旧运行没有联合相机解的完整溯源，无法排除相关性。";
  function notice(text){
    if(text===missingLineage)
      return "上游未记录联合相机解，无法确认 DEM 与测高点相互独立。";
    if(text==="仅作高程对照。区内高差只供比较，不参与平差或融合权重拟合，不能作为独立精度。")
      return "仅作高程对照，不参与平差、融合权重拟合或独立终检。";
    return text;
  }
  const trackLimit=n=>n===1?" · 单轨无法检验轨间差异":"";
  const external=()=>e("kind").value==="external";
  function selected(s){
    return (external()?s.surveys:s.collections).find(c=>c.id===e("data").value);
  }
  function actions(s) {
    const importing=external()&&e("survey").open;
    e("options").hidden=importing;
    e("freeze").hidden=e("clear").hidden=!importing;
    e("freeze").disabled=e("clear").disabled=!!s.busy;
    e("check").hidden=importing||!!s.ready;
    e("queue").hidden=e("start").hidden=!s.ready;
    e("queue").disabled=e("start").disabled=!s.ready||!!s.busy;
  }
  function populate(s,back){
    const ext=external(),choices=ext?s.surveys:s.collections;
    e("laser").hidden=e("diameter").parentNode.hidden=e("footprint").hidden=ext;
    e("survey").hidden=!ext;e("survey").open=ext&&(!choices.length||e("file").files.length>0);
    e("role").value=ext?"check":"tune";e("role").disabled=ext;
    if(!back)e("diameter").value="0";
    e("confirm").checked=false;
    e("data").replaceChildren();
    for(const c of choices)e("data").add(new Option((c.comparison_only?"仅对照 · ":"")+`${c.name} · ${c.id.slice(0,8)}`,c.id));
    const rule=s.run.snapshot?.laser_preflight;
    if(!ext&&rule?.compatible&&choices.some(c=>c.id===rule.collection&&c.frozen===rule.reviewed))
      e("data").value=rule.collection;
    if(!choices.length)e("data").add(new Option("尚无本区冻结点集",""));
    const candidate=back?.choice;
    const missing=candidate&&!choices.some(c=>c.id===candidate.id&&c.frozen===candidate.frozen);
    if(missing){
      e("data").add(new Option("请重新选择点集",""));
      e("data").value="";
    }else if(candidate)e("data").value=candidate.id;
    reset();
    if(missing)message("返回的点集或分组版本已变化，请重新选择。",true);
  }
  function reset(){
    const s=session;
    if(!s||s.busy)return;
    s.ticket++;s.ready=null;actions(s);
    e("checks").replaceChildren();
    const c=selected(s),compare=!external()&&c?.comparison_only===true;
    if(compare){e("role").value="tune";e("confirm").checked=false;}
    e("role").disabled=external()||compare;
    e("role").options[0].textContent=compare?"仅作高程对照":"调参验证";
    const purpose=e("role").value;
    const rule=s.run.snapshot?.laser_preflight;
    e("confirm-row").hidden=purpose!=="check";
    const count=c?.core_by_role?.[purpose],tracks=c?.core_orbits_by_role?.[purpose];
    e("count").textContent=!c?"":external()?
      `${num(count)} 个区内点 · ${num(c.outside)} 个区外点 · ${c.independent?"已声明独立，待核对记录":"仅作对照"} · 逐点双线性取样 · 版本 ${c.frozen.slice(0,10)}`:
      `本组区内 ${tracks==null?"":num(tracks)+" 轨 · "}${num(count)} 个光斑 · 分组 ${c.frozen.slice(0,10)} · ${c.frame}${trackLimit(tracks)}`;
    if(!external()&&rule&&(!rule.compatible||rule.collection!==c?.id||rule.reviewed!==c?.frozen)){
      e("check").disabled=true;
      return message(rule.message,true);
    }
    if(external()&&e("survey").open){
      e("confirm").checked=false;e("check").disabled=true;
      return message(e("file").files.length?"核实来源和基准后冻结点表，再检查方案。":
        s.surveys.length?"选择新点表，或收起导入区使用已冻结的点表。":"选择 CSV，核对基准后冻结点表。");
    }
    if(external()&&e("file").files.length){
      e("confirm").checked=false;e("check").disabled=true;
      return message("新点表尚未冻结。请展开导入区，冻结或清除新点表。");
    }
    if(!external()&&c?.frame==="unverified"){
      e("check").disabled=true;
      return message("点集坐标框架未核实。请核对点表资料，选择相符的坐标框架后重新导入并冻结分组。",true);
    }
    e("check").disabled=!c||!count||(purpose==="check"&&!e("confirm").checked);
    if(compare)return message(!count?"对照组在区内没有可用光斑，请更换点集。":
      "仅比较有光斑位置的 DEM 高差，不参与拟合或独立终检。核对基准后点击「检查方案」。");
    message(!c?(external()?"请按表头填写外部检核点并冻结。":"请先获取本区激光点并冻结分组，或切换到外部检核点 CSV。"):!count?"当前用途没有留出光斑，请切换用途或点集。":
      purpose==="check"&&!e("confirm").checked?"实际使用终检组之前，请确认已冻结成果。":"请检查出图范围、基准和点集版本。");
  }
  function read(s){
    const data=selected(s);
    if(!data)throw Error("请选择冻结点集。");
    return {mode:"height_check",parent_id:s.run.id,step_id:s.step.id,collection:data.id,
      reviewed:data.frozen,purpose:e("role").value,confirm_final:e("confirm").checked,...(external()?{external:true}:{}),
      diameter_m:e("diameter").valueAsNumber,steep_deg:e("steep").valueAsNumber,
      alert_m:e("alert").value===""?null:e("alert").valueAsNumber};
  }
  function close(){
    session=null;
    if(dialog.open)dialog.close();
  }
  async function open(run,step){
    const s=session={run,step,path:`tasks/${run.task_id}`,collections:[],surveys:[],ticket:0};
    if(run.snapshot?.output_scope==="images"){
      const file=step.files?.find(item=>item.role==="product");
      s.dem={run:run.id,hash:run.hash,step:step.id,sha256:file?.sha256};
    }
    e("form").reset();clearImport();e("data").replaceChildren();
    populate(s);
    e("fields").disabled=e("check").disabled=e("queue").disabled=e("start").disabled=true;
    e("close").disabled=false;e("confirm-row").hidden=true;
    e("count").textContent="";e("checks").replaceChildren();
    const res=step.result.raster.resolution_m;
    e("diameter").max=String(Math.min(200,(res||12.5)*16));
    e("info").textContent=[run.snapshot.title,run.id?.slice(0,8),step.label,`${num(res)} m 格距`,s.dem?"按影像出图范围取点":""].filter(Boolean).join(" · ");
    dialog.showModal();dialog.scrollTop=0;
    await loadData(s);
  }
  async function loadData(s,back){
    message("读取本任务的冻结点集…");e("fields").disabled=true;
    try{
      const history=s.dem?await api(s.path+"/laser/history","POST",{dem_scope:s.dem}):await api(s.path+"/laser/history");
      if(s.dem&&!Object.keys(s.dem).every(k=>s.dem[k]&&s.dem[k]===history.dem_scope?.[k]))
        throw Error("点集与本次 DEM 的出图范围无法核对，请重新打开检验。");
      if(!alive(s))return;
      const compatible=c=>s.dem?c.previous===false:!c.previous;
      s.collections=history.collections.filter(c=>c.frozen&&compatible(c));
      s.surveys=(history.surveys||[]).filter(compatible);
      populate(s,back);
    }catch(error){
      if(!alive(s))return;
      s.collections=[];s.surveys=[];populate(s,back);message(error.message,true);
    }finally{
      if(alive(s)){
        e("fields").disabled=false;
        if(back)e("data").focus?.();
      }
    }
  }
  e("fields").addEventListener("input",ev=>{
    if([e("source"),e("version")].includes(ev.target))e("independent").checked=false;
    reset();
  });
  e("survey").ontoggle=()=>{
    // 浏览器异步发送 toggle。已同步过的展开事件不能清除刚显示的点表错误。
    if(session&&dialog.open&&external()&&e("options").hidden!==e("survey").open)reset();
  };
  e("fields").addEventListener("change",ev=>{
    if(!session||session.busy)return;
    if(ev.target===e("kind"))return populate(session);
    if(ev.target===e("file")){
      if(session.hasFile)e("source").value=e("version").value="";
      session.hasFile=!!e("file").files.length;
      e("filename").textContent=e("file").files[0]?.name||"尚未选择";
      e("frame").checked=e("independent").checked=false;
    }
    if([e("role"),e("data")].includes(ev.target))e("confirm").checked=false;
    reset();
  });
  function clearImport(){
    if(session)session.hasFile=false;
    e("file").value=e("source").value=e("version").value="";
    e("filename").textContent="尚未选择";
    e("frame").checked=e("independent").checked=false;
  }
  e("choose").onclick=()=>e("file").click();
  e("clear").onclick=()=>{clearImport();reset();};
  e("template").onclick=()=>{
    const a=node("a");
    a.href=URL.createObjectURL(new Blob(["id,group,lon_deg,lat_deg,height_m,sigma_xy_m,sigma_h_m\r\n"],{type:"text/csv"}));
    a.download="external-height.csv";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),20000);
  };
  e("freeze").onclick=async()=>{
    const s=session,file=e("file").files[0];
    if(!s||!alive(s)||s.busy||!external()||!e("survey").open)return;
    if(!file||file.size>40000)return message("请选择 40,000 字节以内的外部检核点 CSV。",true);
    if(!file.size)return message("CSV 文件为空。请按表头填写检核点后重新选择。",true);
    if(!e("frame").checked)return message("请先核对点表和 DEM 的月固框架、高程基准和单位。",true);
    if(e("independent").checked){
      const missing=[e("source"),e("version")].find(input=>!input.value.trim()||input.value.trim()==="未提供");
      if(missing){
        missing.focus();
        return message("声明独立需填写来源和资料版本。只作对照时请取消独立声明。",true);
      }
    }
    reset();s.busy=e("close").disabled=e("fields").disabled=e("check").disabled=true;
    actions(s);message("核对检核点并冻结点表…");
    try{
      const info={source:e("source").value,version:e("version").value,revision:current.revision,
        frame:"MOON_ME_DE421",reference:"sphere_1737400",independent:e("independent").checked};
      const data=await file.arrayBuffer();
      try{info.csv=new TextDecoder("utf-8",{fatal:true}).decode(data);}
      catch{throw Error("点表编码有误。请将 CSV 另存为 UTF-8 后重新选择。");}
      if(!alive(s))return;
      if(s.dem)info.dem_scope=s.dem;
      const item=await api(s.path+"/laser/external","POST",info);
      if(!alive(s))return;
      if(s.dem&&item.previous!==false)throw Error("外部检核点与 DEM 出图范围无法核对，请重新读取。");
      s.surveys=[item,...s.surveys.filter(c=>c.id!==item.id)];
      s.busy=false;clearImport();populate(s);
    }catch(err){
      if(alive(s)){s.busy=false;reset();message(err.message,true);}
    }finally{if(alive(s))e("close").disabled=e("fields").disabled=false;}
  };
  e("close").onclick=close;
  dialog.oncancel=ev=>{if(session?.busy)ev.preventDefault();};
  dialog.onclose=()=>{if(!dialog.open)session=null;};
  e("laser").onclick=()=>{
    const s=session;
    if(!s||!alive(s)||s.busy||external()||e("fields").disabled)return;
    const old=selected(s);
    // 保留当前 DEM 和直径，取消原预检和终检确认。返回只重读分组，不触发取样。
    e("role").value="tune";e("confirm").checked=false;reset();
    const ticket=s.ticket;
    return window.laserUI.open({id:old?.id,dem:s.dem,region:s.run.snapshot?.region,resume(choice){
      if(!alive(s)||s.ticket!==ticket||external())return;
      return loadData(s,{choice:choice||old});
    }});
  };
  e("form").onsubmit=async ev=>{
    ev.preventDefault();
    const s=session;
    if(!s||!alive(s)||s.busy||e("check").disabled)return;
    reset();if(e("check").disabled)return;
    e("check").disabled=true;
    const ticket=s.ticket;
    try{
      const options=read(s);
      message("检查冻结点集、高程单位与上游版本…");
      const plan=await api(s.path+"/production/plan","POST",options);
      if(!alive(s)||ticket!==s.ticket)return;
      const snap=plan.snapshot;
      for(const warning of snap.warnings)e("checks").append(node("p",notice(warning)));
      if(!plan.runnable)throw Error(plan.blockers.join("。"));
      s.revision=current.revision;
      s.ready={options,hash:plan.hash};
      actions(s);
      message(`${snap.layers.length} 份 DEM · ${num(snap.laser.orbits,0)} ${external()?"组":"轨"} ${num(snap.laser.n)} 点 · 预留 ${num(snap.budget.estimated_bytes/1024**3)} GiB`);
      e("checks").scrollIntoView({block:"nearest"});
    }catch(error){if(alive(s)&&ticket===s.ticket)message(error.message,true);}
    finally{if(alive(s)&&ticket===s.ticket)e("check").disabled=false;}
  };
  function samePreview(s){
    if(!s?.ready||!alive(s)||s.revision!==current.revision)return false;
    try{return JSON.stringify(read(s))===JSON.stringify(s.ready.options);}
    catch{return false;}
  }
  e("queue").onclick=()=>{
    const s=session;
    if(!s?.ready||s.busy)return;
    try{
      if(!samePreview(s)){reset();return;}
      window.computeUI.add("production",s.ready,()=>{if(alive(s))close();});
    }catch(e){message(e.message,true);}
  };
  e("start").onclick=async()=>{
    const s=session;
    if(!s?.ready||s.busy)return;
    if(!samePreview(s)){reset();return;}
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
      if(error.status===409&&error.production_busy===true&&samePreview(s)){
        actions(s);
        message("已有任务运行中。本次未启动，已保留检查结果。可加入队列或稍后重试。");
      }else{
        reset();
        message(!error.status||error.status>=500?
          "未确认检验是否启动。请先查看运行记录，避免重复提交。":error.message,true);
      }
    }
  };
  function action(body,run,step,busy){
    const b=node("button","DEM 高程检验");
    b.className="hc-open";b.dataset.step=step.id;
    b.onclick=()=>open(run,step);b.disabled=busy;
    body.append(b);
  }


  const labels={stereo:"纯立体支撑",interpolation:"含局部插值",lola:"含 LOLA 补缺",mixed:"混合补缺",
    reviewed:"含人工采纳",reviewed_interpolation:"人工采纳与插值",reviewed_lola:"人工采纳与 LOLA",reviewed_mixed:"人工采纳与混合补缺",
    steep:"陡坡",gentle:"缓坡",unknown_slope:"坡度未知",sunward:"测高时入射角 < 90°",
    nightward:"测高时入射角 ≥ 90°",unknown_solar:"测高光照未知"};
  const status={not_evaluated:"无有效样本",tuning:"调参验证",reused:"终检轨道已复用",
    correlated:"整轨留出 · 未排除同源影响",held_out:"整轨留出",dependent:"相关性未排除"};
  function evidence(r){
    if(["external_samples","held_out"].includes(r.status)&&
       (r.comparison_only===true||r.purpose!=="check"||r.repeated!==false||!Array.isArray(r.related)||r.related.length||
        r.status==="external_samples"&&r.external?.independent!==true))return "dependent";
    return r.status;
  }
  // A historic report cannot override the original restrictions in its run snapshot.
  function frozenIssue(r,laser,options,frozen){
    if(!["held_out","external_samples"].includes(r.status))return "";
    const differs=(o,k,v)=>o!=null&&Object.hasOwn(o,k)&&o[k]!==v;
    const external=r.status==="external_samples";
    if(r.layers[0].valid===0||r.layers[0].count===0||laser?.n===0)
      return "原记录缺少有效检核点，无法核实样本结论。";
    if(laser?.comparison_only===true)return "冻结点集仅作高程对照，不能用于独立终检。";
    if(differs(laser,"comparison_only",false)||differs(laser,"purpose","check")||
       differs(options,"purpose","check")||differs(options,"confirm_final",true))
      return "冻结方案未确认使用终检组，请核对点集用途。";
    if(laser&&Object.hasOwn(laser,"kind")&&(laser.kind==="external")!==external||
       differs(options,"external",external)||!external&&r.external)
      return "检验报告与冻结点集的来源类型不一致，请核对点集版本。";
    if(external&&differs(laser,"independent",true))return "冻结点集未确认来源独立，高差仅供对照。";
    if(differs(frozen,"repeated",false))return "冻结记录显示终检样本可能已使用，请核对检验历史。";
    if(frozen&&Object.hasOwn(frozen,"related")&&(!Array.isArray(frozen.related)||frozen.related.length))
      return "冻结方案未排除同源影响，请核对控制、配准和补缺资料。";
    if(laser&&["collection","reviewed"].some(k=>Object.hasOwn(laser,k)&&differs(options,k,laser[k]))||
       ["assessment","target_m"].some(k=>Object.hasOwn(r,k)&&differs(frozen,k,r[k]))||
       r.external&&["max_sigma_m","max_sigma_xy_m","outside"].some(k=>Object.hasOwn(r.external,k)&&differs(laser,k,r.external[k])))
      return "检验依据与冻结记录不一致，请核对本次点集和方案版本。";
    return "";
  }
  function orbits(n,points){
    if(points===0)return 0;
    return Number.isSafeInteger(n)&&n>0&&(!Number.isSafeInteger(points)||n<=points)?n:null;
  }
  const count=n=>Number.isSafeInteger(n)&&n>=0?num(n):"未知";
  function table(root,rows,ext){
    const scroll=node("div",undefined,"hc-scroll");
    const grid=node("table"),head=node("tr");
    for(const name of ["范围","有效点",ext?"观测组":"轨道","偏差","RMSE","MAE","中位","NMAD","绝对 P90","绝对 P95","最小","最大","超限"])head.append(node("th",name));
    grid.append(head);
    for(const [label,q,n=q?.n] of rows){
      const row=node("tr");
      row.append(node("td",label),node("td",count(n)),node("td",count(orbits(q?.orbits,n))));
      for(const v of [q?.bias,q?.rmse,q?.mae,q?.median,q?.nmad,q?.p90,q?.p95,q?.minimum,q?.maximum,q?.exceeded])
        row.append(node("td",num(v)));
      grid.append(row);
    }
    scroll.append(grid);root.append(scroll);
  }
  const validDiameter=d=>Number.isFinite(d)&&d>=0&&d<=200;
  function sampling(d,source){
    if(source==="conflict")return "取样记录不一致";
    if(!validDiameter(d))return source?"取样未核实":"";
    return (d?"直径 "+d+" m":"中心取样")+(source==="snapshot"?"（据冻结方案）":"");
  }
  // Frozen runs arrive directly here. Match the conservative checks in result_report.
  function candidates(r,laser){
    return [laser?.orbits,r.external?.orbits].filter(v=>v!=null);
  }
  function countConflict(layer,limit,totals=[],expected){
    const {valid,stats,reasons}=layer;
    // The full layers share all candidates. Valid points and subsets can be smaller.
    if(expected!=null&&(!Number.isSafeInteger(expected)||expected<0||
       layer.count!=null&&layer.count!==expected))return true;
    const count=layer.count??expected;
    const counts=[valid,stats?.n,reasons?.valid].filter(v=>v!=null);
    const missing=["outside","edge","missing_cell","missing_neighbour"].map(k=>reasons?.[k]);
    if(layer.stats_conflict||new Set(counts).size>1||
        [count,...counts,...missing].some(v=>v!=null&&(!Number.isSafeInteger(v)||v<0)))return true;
    const n=counts[0],used=stats?.orbits;
    if([used,...totals].some(v=>v!=null&&(!Number.isSafeInteger(v)||v<0))||new Set(totals).size>1||
       (count!=null&&(totals[0]>count||totals[0]===0&&count>0))||
       (used!=null&&(used>n||used===0&&n>0||used>totals[0])))return true;
    if(Number.isSafeInteger(limit)&&n>limit)return true;
    if([n,count,limit].includes(0)&&Object.entries(stats||{}).some(([k,v])=>v!=null&&!["n","orbits","exceeded"].includes(k)))return true;
    if(count==null)return false;
    const accounted=missing.reduce((sum,v)=>v==null?sum:sum+v,0);
    if(n==null)return accounted>count;
    return n+accounted>count||missing.every(v=>v!=null)&&n+accounted!==count;
  }
  function referenceIssue(ext,target,group){
    if(!ext||!Number.isFinite(target)||target<=0)return "";
    if((Object.hasOwn(ext,"unknown_slope")&&ext.unknown_slope!==0)||group?.valid||group?.stats?.n)
      return "部分有效点的坡度影响未核实，目前只作对照。";
    for(const key of ["max_sigma_m","max_projected_sigma_m"]){
      if(!Object.hasOwn(ext,key))continue;
      const v=ext[key];
      if(!Number.isFinite(v)||v<0)return "参照高程误差待核对。";
      if(v>=target||key==="max_projected_sigma_m"&&target-v<=1e-12*target)
        return "参照高程误差达到或超过目标，请换用精度更高的独立点表。";
    }
    return "";
  }
  function peak(r,laser){
    const layer=r?.layers?.[0],q=layer?.stats;
    if(!q||countConflict(layer,undefined,candidates(r,laser),laser?.n)||!Number.isSafeInteger(q.n)||q.n<1||q.n!==layer.valid||
       ![q.minimum,q.maximum,q.rmse].every(Number.isFinite)||q.minimum>q.maximum||q.rmse<0)return null;
    const magnitude=Math.max(Math.abs(q.minimum),Math.abs(q.maximum));
    if(magnitude>=1e29||magnitude<q.rmse*(1-1e-10)||magnitude>q.rmse*Math.sqrt(q.n)*(1+1e-9))return null;
    if(!q.rmse)return magnitude?null:{magnitude,share:0};
    const share=(magnitude/q.rmse)**2/q.n;
    if(!Number.isFinite(share)||share>1+1e-8)return null;
    return {magnitude,share:Math.min(1,share)};
  }
  // A one-pixel return usually disappears in the downsampled raster. Mark
  // occupied sampling bins, never a continuous estimate of terrain coverage.
  function bins(report,laser){
    const rows=report?.cells,main=report?.layers?.[0];
    if(!main||!Array.isArray(rows)||!rows.length||rows.length>256||
       !Array.isArray(laser?.area)||laser.area.length>256||
       countConflict(main,undefined,candidates(report,laser),laser?.n))return null;
    const seen=new Set(),filled=[];
    let count=0,valid=0;
    for(const row of rows){
      if(!Array.isArray(row)||row.length!==4)return null;
      const [id,total,n,rmse]=row;
      if(![id,total,n].every(Number.isSafeInteger)||id<0||id>=256||seen.has(id)||n<0||n>total||
          (n?(!Number.isFinite(rmse)||rmse<0):rmse!==null))return null;
      seen.add(id);count+=total;valid+=n;
      if(n)filled.push(id);
    }
    if(count!==main.count||valid!==main.valid||valid<1||filled.length!==report.coverage_cells||
       laser.area.some(i=>!seen.has(i))||new Set(laser.area).size!==laser.area.length)return null;
    return {filled,seen};
  }
  function previewBins(button,report,laser){
    const map=bins(report,laser);
    if(!map||!document.createElementNS)return;
    const svg=tag=>document.createElementNS("http://www.w3.org/2000/svg",tag);
    const figure=svg("svg");
    figure.setAttribute("viewBox","0 0 128 128");
    figure.setAttribute("aria-hidden","true");
    // laser_geometry.Area.cell numbers from the south-west bounding corner.
    const squares=(ids,d,cls)=>{
      const path=svg("path"),inset=(8-d)/2;
      path.setAttribute("d",Array.from(ids,i=>"M"+(8*(i%16)+inset)+" "+(8*(15-Math.floor(i/16))+inset)+
        "h"+d+"v"+d+"h-"+d+"z").join(""));
      path.setAttribute("class",cls);
      figure.append(path);
    };
    squares(map.seen,4,"hc-region");
    squares(map.filled,7,"hc-filled");
    button.classList.add("hc-distribution");
    button.append(figure,node("span","有值分区 "+map.filled.length+"/"+map.seen.size));
    button.title="16 × 16 分区示意。大色块表示该分区至少一个点有高差，不表示全区有值。点击放大原始高差图。";
    button.setAttribute("aria-label","有检验值的分区 "+map.filled.length+" / "+map.seen.size+"，打开逐格高差预览");
  }
  function orbitTable(root,profile){
    const scroll=node("div",undefined,"hc-scroll"),grid=node("table"),head=node("tr");
    for(const label of ["轨道","有效/候选","平均高差","RMSE","最大绝对高差"])head.append(node("th",label));
    grid.append(head);
    for(const row of profile.rows){
      const tr=node("tr");
      tr.append(node("td",String(row.orbit)),node("td",num(row.valid)+"/"+num(row.count)));
      for(const v of [row.bias_m,row.rmse_m,row.peak_m])tr.append(node("td",num(v)));
      grid.append(tr);
    }
    scroll.append(grid);
    root.append(node("p","按轨道核对 · 高差为 DEM 减去激光高程（米）。总统计按有效点计算，采样位置和地形也会影响各轨结果。"),scroll);
  }
  function report(body,r,laser,card,options,tendency,profile,gridSummary,frozen){
    card.classList.add("hc-report");
    const diameter=options?.diameter_m;
    const recorded=Object.prototype.hasOwnProperty.call(r,"diameter_m");
    const wrongDiameter=!validDiameter(diameter)||(recorded&&diameter!==r.diameter_m);
    const wrongCount=Object.prototype.hasOwnProperty.call(r,"quadrature")&&r.quadrature!==(diameter===0?1:36);
    const source=!options||!Object.prototype.hasOwnProperty.call(options,"diameter_m")?"unknown":
      wrongDiameter||wrongCount?"conflict":recorded?"matched":"snapshot";
    const totals=candidates(r,laser);
    const main=r.layers[0],bad=r.layers.map(l=>countConflict(l,undefined,totals,laser?.n)),q=bad[0]?null:main.stats;
    const limit=Math.min(...r.layers.map(l=>l.valid).filter(Number.isSafeInteger));
    const commonBad=bad.some(Boolean)||r.layers.some(l=>countConflict({valid:r.n_common,stats:l.all_common},limit));
    const subsets=Object.entries(r.groups||{});
    const conflicts=r.stats_conflict||commonBad||subsets.some(([,g])=>countConflict(g,main.valid));
    const restriction=frozenIssue(r,laser,options,frozen);
    const level=(restriction||bad[0]||source==="conflict")&&["held_out","external_samples"].includes(r.status)?"dependent":evidence(r);
    const ext=r.external||(r.status==="external_samples"||laser?.kind==="external"?{}:null);
    const verdict=ext?({external_samples:"外部点样本 · 独立性由用户声明",correlated:"外部点对照 · 相关性未排除",reused:"重复使用外部点或观测组"})[level]:null;
    const compare=laser?.comparison_only===true&&["tuning","not_evaluated"].includes(level);
    const title=compare?"仅作高程对照"+(level==="not_evaluated"?" · 无有效样本":""):verdict||status[level]||"检验依据待核对";
    body.append(node("h3",title+" · 全域绝对精度待核验"));
    if(restriction)body.append(node("p",restriction,"prod-gap"));
    if(ext)body.append(node("p",`${laser?.name||"外部检核点"} · 排除区外点 ${num(ext.outside)} 个 · 参照高程 σ 最大 ${num(ext.max_sigma_m,3)} m，平面单轴 σ 最大 ${num(ext.max_sigma_xy_m,3)} m。高差包含参照误差及坡度影响。`));
    if(ext&&q)body.append(node("p",`假设平面两轴独立等方差，按 DEM 局部坡度折算，已知坡度处参照高程合成 σ 最大 ${num(ext.max_projected_sigma_m,3)} m，坡度未明 ${num(ext.unknown_slope)} 点。`));
    if(bad[0]&&laser?.n!=null&&main.count!=null&&main.count!==laser.n)
      body.append(node("p","冻结点集的候选点数（"+count(laser.n)+"）与统计记录不一致（"+count(main.count)+"）。已隐藏相关高差，请核对点集版本。","prod-gap"));
    else if(conflicts)body.append(node("p","点数、轨道或关联组数与统计记录不一致，已隐藏冲突的高差统计，请核对原始记录。","prod-gap"));
    const worst=peak(r,laser);
    const trend=q&&source!=="conflict"&&tendency?.bias===q.bias&&tendency?.title;
    if(q)body.append(node("strong",`高差 RMSE ${num(q.rmse)} m · ${trend||"偏差 "+num(q.bias)+" m"} · 绝对高差 P95 ${num(q.p95)} m`+
      (worst?` · 最大绝对高差 ${num(worst.magnitude)} m`:"")));
    if(worst?.share>=.5&&q.n>2)
      body.append(node("p",`一个点占高差平方和的 ${num(worst.share*100,1)}%，请核对该点和附近地形。`,"prod-gap"));
    if(trend)body.append(node("p",tendency.advice,"muted"));
    const used=orbits(q?.orbits,main.valid),total=new Set(totals).size>1?null:orbits(totals[0],main.count);
    if(!bad[0])body.append(node("p",`${num(main.valid)} / ${num(main.count)} 点有效（${num(main.coverage)}%） · ${count(used)} / ${count(total)} ${ext?"组":"轨"} · ${count(r.coverage_cells)} / ${count(r.cells?.length)} 个分区有检验值${ext?"":trackLimit(used)}`));
    if(gridSummary)body.append(node("p",gridSummary+" · 点覆盖率不代表面积覆盖率"));
    const byOrbit=!ext&&q&&!bad[0]&&["matched","snapshot"].includes(source)&&
      profile?.count===main.count&&profile?.valid===main.valid&&profile?.used===used&&
      Array.isArray(profile?.rows)&&profile.rows.length===total&&profile.rows.every(row=>row&&Number.isSafeInteger(row.orbit));
    if(byOrbit&&profile.note)body.append(node("p",profile.note,"muted"));
    const why=main.reasons||{};
    if(!q||main.valid!==main.count||[why.outside,why.edge,why.missing_cell,why.missing_neighbour].some(n=>n>0))
      body.append(node("p",`格网外 ${num(why.outside)} · 边界 ${num(why.edge)} · 中心缺测 ${num(why.missing_cell)} · 邻域不全 ${num(why.missing_neighbour)}`));
    const mask=main.mask_edge;
    if(mask&&[mask.centre,mask.neighbour,why.edge,main.count,main.valid].every(n=>Number.isSafeInteger(n)&&n>=0)&&
       mask.centre+mask.neighbour>0&&mask.centre+mask.neighbour<=why.edge&&why.edge<=main.count-main.valid){
      const parts=[mask.centre&&"所在格中心在区外 "+num(mask.centre)+" 点",
        mask.neighbour&&"插值邻格在出图范围外 "+num(mask.neighbour)+" 点"].filter(Boolean);
      body.append(node("p","边界项中，"+parts.join("，")+"。这些点计入候选数，无法取值。","muted"));
    }else if(!mask&&(why.missing_cell||why.missing_neighbour)){
      body.append(node("p","这份记录未区分区内缺测和边界裁切。请结合出图范围核对。","muted"));
    }
    let method=sampling(diameter,source);
    if(source==="matched")method=diameter?method+(r.quadrature===36?"，36 点平均":""):"中心双线性取值";
    body.append(node("p",`DEM − ${ext?"外部参照":"LOLA"} · ${method}${r.alert_m!=null?" · 逐点警戒值 ±"+num(r.alert_m)+" m":""}${gridSummary?"":" · 点覆盖率不代表面积覆盖率"}`));
    if(source==="conflict"){
      const issue=wrongDiameter?"报告与冻结方案的直径不一致":"报告的取样点数与冻结直径不符";
      body.append(node("p",issue+"，请核对原始记录。暂停同点对照。","prod-gap"));
    }
    if(r.target_m!=null){
      const issue=main.valid===0?"":referenceIssue(ext,r.target_m,r.groups?.unknown_slope);
      const supported=!issue&&source!=="conflict"&&level==="external_samples"&&Number.isSafeInteger(main.valid)&&main.valid>0&&
        Number.isSafeInteger(main.count)&&main.valid<=main.count&&q?.n===main.valid&&
        Number.isFinite(r.target_m)&&r.target_m>0&&Number.isFinite(q.rmse)&&q.rmse>=0&&
        r.meets_sample_target===(q.rmse<=r.target_m);
      const text=supported?(r.meets_sample_target?"仅该样本符合":"样本超限"):
        bad[0]?"统计待核对，未判定。":issue||"暂无独立依据判定是否达标。";
      body.append(node("p",`目标高程 RMSE ${num(r.target_m)} m · ${text}`));
    }
    if(!q&&!bad[0])body.append(node("p","请核对点位基准、出图范围和 DEM 缺测位置，另选有完整邻域的检核点。"));
    const all=node("details");
    all.append(node("summary",(r.layers.length>1?"检验依据、分源与同点对照":"检验依据与高差统计")+(byOrbit?" · 逐轨明细":"")));
    if(byOrbit)orbitTable(all,profile);
    if(q&&r.coverage_cells<r.cells?.length)all.append(node("p",compare?
      "未检分区没有高差结论。如需扩大对照范围，可补充覆盖这些分区的轨道。":
      `其余分区未检。请从原 DEM 的高程检验入口另选未使用的${ext?"观测组":"整轨"}补检。`));
    if(Array.isArray(r.related))for(const text of r.related){
      // Show restrictions on the card. Keep the routine provenance note
      // with the evidence for an explicitly comparison-only inspection.
      const background=compare&&(text===missingLineage||text==="仅作高程对照。区内高差只供比较，不参与平差或融合权重拟合，不能作为独立精度。");
      (background?all:body).append(node("p",notice(text),"prod-gap"));
    }
    if(r.target_m==null)all.append(node("p","原成果未记录目标高程 RMSE，仅报告样本统计。"));
    table(all,r.layers.map((l,i)=>[l.label,bad[i]?null:l.stats,l.valid]),ext);
    if(r.layers.length>1&&!commonBad){
      all.append(node("p",`下表只比较所有成果都能取值的 ${num(r.n_common)} 个点。各组与最终成果的逐对同点比较见统计表。`));
      table(all,r.layers.map(l=>[l.label,l.all_common,r.n_common]),ext);
    }
    const groups=node("details");
    const slopeNote=ext?.slope_method==="bilinear_max_gradient"?
      "按检查点处的 DEM 双线性插值面计算。格线处取相邻各侧的最大坡度，支撑不全时记为未知。":
      ext?"此版按附近格心的 DEM 中心差分估算坡度，尖脊或陡坎附近可能低估参照误差。":
      "优先使用点表坡度，缺失时取该处 DEM 中心差分。测高时的太阳入射角不能推断成像时的阴影。";
    groups.append(node("summary","按高程来源、坡度和光照分组"),
      node("p",`陡坡 ≥ ${num(r.steep_deg)}°。`+slopeNote));
    table(groups,subsets.map(([k,g])=>{
      const stats=bad[0]||countConflict(g,main.valid)?null:g.stats;
      return [labels[k]||k,stats,main.valid===0||g.count===0?0:g.valid??stats?.n];
    }),ext);
    all.append(node("p","成果目录含 spot-residuals.csv 逐点表、height-statistics.csv 统计表、检验位置及高差栅格。"));
    body.append(all,groups);
  }
  window.heightCheckUI={action,report,close,open,peak,sampling,previewBins};
})();
