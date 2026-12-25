"use strict";
(() => {
  const el=id=>$("jnt-"+id);
  const dialog=node("dialog");
  dialog.id="jnt-dialog";dialog.setAttribute("aria-labelledby","jnt-title");
  dialog.innerHTML=`
    <header class="cn-row"><h2 id="jnt-title">联合平差</h2><span class="muted" id="jnt-version"></span>
      <span class="spacer"></span><button id="jnt-close">关闭</button></header>
    <div class="cn-row jnt-tools">
      <div class="cn-segment" role="group" aria-label="联合平差">
        <button id="jnt-setup">新建方案</button><button id="jnt-records">相机版本</button>
      </div>
      <select id="jnt-history" aria-label="该控制网版本的相机解" hidden></select>
    </div>
    <div id="jnt-scroll">
      <form id="jnt-form">
        <div id="jnt-pwf" class="cn-row" hidden><span></span><button type="button">应用这组参数</button></div>
        <div class="jnt-grid">
          <label>相机模型<select id="jnt-solver"><option value="jigsaw">Jigsaw · 姿态</option>
            <option value="height">月固平移 · 高程或外部地控</option></select></label>
          <label>解算方式<select id="jnt-mode"><option value="joint">整网联合</option>
            <option value="sensor">按传感器分网</option><option value="components">按连通组分别解算</option></select></label>
          <label>共同形状面<select id="jnt-surface"></select></label>
          <label>锚景序号<input id="jnt-anchors" placeholder="留空按组自动选，分网可填 1, 5"></label>
          <label>平面误差投影<select id="jnt-projection"><option value="auto">按拟合区自动选择</option>
            <option value="south">月球南极</option><option value="north">月球北极</option>
            <option value="local">局部立体投影</option></select></label>
        </div>
        <p class="muted">每组固定一景。自动选择拟合点最多的影像，也可在影像表中指定。拟合仅用原幅 CUB 上独立量得的位置，调参与终检轨迹单独计分。</p>
        <section id="jnt-vertical" hidden>
          <div class="cn-row jnt-line">
            <h3>地面控制</h3><span class="spacer"></span>
            <button type="button" id="jnt-laser">获取光斑与分组</button>
            <button type="button" id="jnt-reload">刷新</button>
          </div>
          <div class="jnt-grid">
            <label>约束来源<select id="jnt-controls"><option value="laser">LOLA 光斑 · 仅高程</option><option value="external">外部地控</option><option value="combined">外部地控与 LOLA 光斑</option></select></label>
            <label>整轨冻结版本<select required id="jnt-collection"></select></label>
            <label>下游相机<select id="jnt-apply">
              <option value="constrained">有约束解</option><option value="unconstrained">无附加约束对照</option></select></label>
            <label>每景平移分量<select id="jnt-motion">
              <option value="xyz">月固 XYZ · 3 个</option><option value="transverse">视线垂面 · 2 个</option></select></label>
            <label>起算位置<select id="jnt-seed">
              <option value="rays">原像射线交会</option><option value="shape">形状面交点与均衡平移</option></select></label>
          </div>
          <p id="jnt-start-note" class="muted"></p>
          <p id="jnt-laser-note" class="muted"></p>
          <p id="jnt-ground-note"></p>
          <p>固定锚相机及各景姿态，联解其他相机的月固平移和地物 XYZ。LOLA 仅在多轨支撑范围内约束高程，外部地控按各点的类型与标准差加权。</p>
          <label class="check"><input id="jnt-frame" type="checkbox" required>已核对点源与相机月固框架，使用相对 1,737,400 米球面的高程</label>
          <details><summary>邻域、误差假设与改正限值</summary>
            <p class="muted">缺省值仅作估算，点表中的有效误差及单独设置的量测协方差优先。增大误差会降低相应观测的权重。</p>
            <div id="jnt-weights" class="jnt-grid"></div>
          </details>
        </section>
        <details><summary>影像序号与锚景</summary><div id="jnt-scenes"></div></details>
        <details id="jnt-advanced"><summary>姿态参数与检核阈值</summary>
          <div class="jnt-grid">
            <label>角度先验 σ / °<input type="number" required step="any" min="0.0000001" max="10" id="jnt-angles_sigma" value="0.01"></label>
            <label>最大迭代次数<input type="number" required min="2" max="200" id="jnt-max_iterations" value="50"></label>
            <label>收敛阈值<input type="number" required step="any" min="1e-12" max="0.01" id="jnt-tolerance" value="0.000001"></label>
            <label>原像往返上限 / px<input type="number" required step="any" min="0.0001" max="1" id="jnt-roundtrip_px" value="0.25"></label>
            <label>剔除倍数<input type="number" required step="any" min="1" max="50" id="jnt-rejection_multiplier" value="3"></label>
            <label>平移对照 Huber 尺度 / m<input type="number" required step="any" min="0.001" max="100000" id="jnt-huber_m" value="2.5"></label>
            <label class="check"><input id="jnt-reject" type="checkbox" checked>迭代剔除异常量测</label>
            <label class="check"><input id="jnt-twist" type="checkbox">同时解算扭转角</label>
          </div>
        </details>
        <section id="jnt-review"></section>
      </form>
      <div id="jnt-detail" hidden></div>
    </div>
    <footer>
      <div id="jnt-activity" hidden><progress id="jnt-progress" aria-label="联合平差进度"></progress></div>
      <div class="cn-row">
        <div id="jnt-hint" role="status"></div><span class="spacer"></span>
        <button id="jnt-cancel" hidden>停止平差</button>
        <button id="jnt-preview">检查方案</button><button id="jnt-start" class="primary" disabled>运行平差</button>
      </div>
    </footer>`;
  document.body.append(dialog);
  const modes={joint:"整网联合",sensor:"传感器分网",components:"连通组解算"};
  const states={queued:"已排队",running:"计算中",succeeded:"已完成",cancelled:"已停止",failed:"失败",interrupted:"中断"};
  const active=s=>s&&["queued","running"].includes(s.status);
  const fmt=(x,d=3)=>Number.isFinite(x)?x.toLocaleString("zh-CN",{maximumFractionDigits:d}):"—";
  const option=(label,value)=>{const o=node("option",label);o.value=value;return o;};
  function btn(title,action){
    const b=node("button",title);b.type="button";b.onclick=action;return b;
  }
  const IDs=list=>list.map(i=>i+1).join("、");
  const name=(s,i)=>(i+1)+" · "+s.data.images[i].name;
  const weights=[
    ["sigma_px","普通量测标准差 / px",1,.001,100],["huber","原像 Huber / σ",1.5,.1,20],
    ["ground_huber","外部地控 Huber / σ",2,.1,20],
    ["height_huber","高程 Huber / σ",2,.1,20],["sigma_laser_m","缺省测高标准差 / m",1,.001,5000],
    ["sigma_xy_m","缺省水平标准差 / m",10,.001,5000],["floor_m","地形代表性误差下限 / m",10,.01,5000],
    ["radius_m","邻域半径 / m",120,1,5000],["min_points","最少光斑",6,4,100,1],
    ["min_orbits","最少轨道",2,2,30,1],["neighbors","邻域光斑上限",48,6,256,1],
    ["max_slope_deg","坡度上限 / °",55,.1,89],["max_scatter_m","局部离散上限 / m",15,.001,5000],
    ["diff_m","数值差分步长 / m",.5,.01,10],["camera_limit_m","相机平移上限 / m",150,.01,2000],
    ["point_limit_m","地物移动上限 / m",400,.01,5000]
  ];
  for(const [key,title,value,min,max,step="any"] of weights){
    const label=node("label",title),input=node("input");
    Object.assign(input,{type:"number",min,max,step,defaultValue:String(value),id:"jnt-"+key,required:true});
    label.append(input);el("weights").append(label);
  }
  let session;
  function describeGroup(s){
    const item=s.lasers?.find(x=>x.id===el("collection").value);
    const frames={MOON_ME_DE421:"月球 ME / DE421",MOON_ME:"月球 ME",RDR_product:"依 RDR 产品标签核对"};
    el("laser-note").textContent=item?
      `${item.name} · ${frames[item.frame]||"框架待核"} · 研究区内 ${fmt(item.stats.core)} 个光斑 · 分组 ${item.frozen.slice(0,12)}`:
      "请先为当前研究区导入或获取光斑，并按整轨冻结分组。参考 DEM 不能代替控制组。";
  }
  async function loadGroups(s,preferred){
    const ticket=s.laserTicket=(s.laserTicket||0)+1;
    el("frame").checked=false;
    s.lasers=[];
    el("collection").replaceChildren(option("正在读取已冻结分组…",""));
    el("laser-note").textContent="";
    try{
      const result=await api(`tasks/${s.tid}/laser/history`,"GET");
      if(!live(s)||ticket!==s.laserTicket)return;
      s.lasers=result.collections.filter(x=>x.frozen&&!x.previous&&x.frame!=="unverified");
      el("collection").replaceChildren(option("选择已冻结的光斑点集",""),...s.lasers.map(x=>
        option(`${x.name} · ${fmt(x.stats.points)} 点 · ${x.frozen.slice(0,8)}`,x.id)));
      const found=s.lasers.find(x=>x.id===preferred?.collection&&x.frozen===preferred?.reviewed);
      if(found||(!preferred&&s.lasers.length===1))el("collection").value=(found||s.lasers[0]).id;
      describeGroup(s);
    }catch(error){if(live(s))el("laser-note").textContent=error.message;}
  }
  const sources={laser:"仅高程约束",external:"外部地控",combined:"外部地控与 LOLA"};
  function groundInfo(g){
    const f=g?.fit||{};
    return `外部地控拟合 · 平面 ${f.horizontal||0} 点 · 高程 ${f.height||0} 点 · 三维 ${f.xyz||0} 点`;
  }
  function controlSource(s,opts){
    const source=el("controls").value,external=source!=="laser",laser=source!=="external";
    el("frame").checked=false;
    el("ground-note").hidden=!external;
    el("ground-note").textContent=s.data.summary.ground?.fit?groundInfo(s.data.summary.ground):"没有可用的外部地控。请在原图量测中为拟合点添加地面依据，或导入带地控字段的 CSV。";
    el("collection").closest("label").hidden=!laser;
    el("collection").disabled=!laser;
    for(const k of ["laser","reload","laser-note"])el(k).hidden=!laser;
    for(const [k] of weights){
      const shown=k==="ground_huber"?external:laser||["sigma_px","huber","diff_m","camera_limit_m","point_limit_m"].includes(k);
      el(k).closest("label").hidden=!shown;
      el(k).disabled=!shown;
    }
    if(laser)loadGroups(s,opts);
    else s.laserTicket=(s.laserTicket||0)+1;
  }
  el("controls").onchange=()=>{controlSource(session);invalidate();};
  function describeStart(){
    const transverse=el("motion").value==="transverse",shape=el("seed").value==="shape";
    el("start-note").textContent=(transverse?"固定沿平均拟合视线的平移为零。仅在该方向缺少可靠支撑时考虑降参。":"解算三个方向。小范围、弱交会时，沿视线的平移可能不稳定。")+
      (shape?"两组都从各自原像与共同地形的交点估算初值。地物移动从该初值计算，相机仍按总改正限幅。请先确认形状面可靠。":"若交会初值远离地形，可核对原像、桥接和形状面后更换起算位置。");
  }
  for(const key of ["motion","seed"])el(key).onchange=()=>{describeStart();invalidate();};
  function solver(s,opts){
    const vertical=el("solver").value==="height";
    el("vertical").hidden=!vertical;
    for(const item of el("vertical").querySelectorAll("input,select,button"))item.disabled=!vertical;
    for(const key of ["angles_sigma","twist","reject","rejection_multiplier"]){
      el(key).disabled=vertical;el(key).closest("label").hidden=vertical;
    }
    if(vertical){
      for(const [k,,value] of weights)el(k).value=opts?.[k]??value;
      el("apply").value=opts?.apply??"constrained";
      el("motion").value=opts?.motion??"xyz";
      el("seed").value=opts?.seed??"rays";
      describeStart();
      el("controls").value=opts?.controls||(s.data.summary.ground?.fit?"external":"laser");
      controlSource(s,opts);
    }
  }
  el("solver").onchange=()=>{solver(session);invalidate();};
  el("collection").onchange=()=>{el("frame").checked=false;describeGroup(session);invalidate();};
  el("reload").onclick=()=>{invalidate();loadGroups(session);};
  el("laser").onclick=()=>{
    invalidate();
    const s=session,modal=$("lx-dialog");
    modal.addEventListener("close",()=>{if(live(s))loadGroups(s);},{once:true});
    window.laserUI.open();
  };
  const live=s=>session===s&&dialog.open;
  function hint(text="",error=false){el("hint").textContent=text;el("hint").classList.toggle("error",error);}
  function buttons(s){
    el("preview").hidden=el("start").hidden=s.results;
    el("preview").disabled=s.busy||s.data.stale;
    el("start").disabled=s.busy||!s.plan||!!s.running||s.data.stale;
    el("cancel").hidden=!s.running;el("cancel").disabled=s.busy||s.stopping;
    el("history").hidden=!s.results;
    el("records").disabled=!s.jobs.length;
    el("activity").hidden=!s.running;
    if(s.running){
      el("progress").max=s.running.total;
      el("progress").value=s.running.completed;
    }
  }
  function invalidate(){
    if(!session)return;
    session.plan=null;el("review").replaceChildren();buttons(session);
    if(!session.running)hint("方案有变动，请重新检查。");
  }
  function anchors(){
    const input=el("anchors").value.trim();
    if(!input)return [];
    return input.split(/[，,、\s]+/).map(v=>{
      if(!/^\d+$/.test(v))throw Error("请填写锚景序号，多组之间用逗号分隔。");
      return Number(v)-1;
    });
  }
  function settings(){
    const options={mode:el("mode").value,projection:el("projection").value,anchors:anchors(),
      surface_index:el("surface").value===""?null:Number(el("surface").value),
      reject:el("reject").checked,twist:el("twist").checked};
    for(const key of ["huber_m","rejection_multiplier","roundtrip_px","max_iterations","angles_sigma","tolerance"])
      if(!el(key).disabled)options[key]=el(key).valueAsNumber;
    if(el("solver").value==="height"){
      const controls=el("controls").value;
      const v=controls==="external"?null:session.lasers?.find(d=>d.id===el("collection").value);
      if(controls!=="external"&&!v)throw Error("请先选择一个已冻结的点集。");
      options.twist=false;
      options.reject=false;
      options.height={controls,collection:v?.id??null,reviewed:v?.frozen??null,apply:el("apply").value,frame_confirmed:el("frame").checked,
        motion:el("motion").value,seed:el("seed").value,
        ...Object.fromEntries(weights.filter(([key])=>!el(key).disabled).map(([key])=>[key,el(key).valueAsNumber]))};
    }
    return options;
  }
  function bindOptions(s,opts){
    el("form").reset();
    if(opts){
      for(const [k,v] of Object.entries(opts)){
        if(k==="anchors")el(k).value=v.map(i=>i+1).join(", ");
        else if(k==="surface_index")el("surface").value=v??"";
        else if(typeof v==="boolean")el(k).checked=v;
        else if(el(k))el(k).value=v;
      }
    }
    el("solver").value=opts?.height||(!opts&&s.data.summary.ground?.fit)?"height":"jigsaw";
    solver(s,opts?.height);
    el("scenes").replaceChildren(s.table(["编号 · 原像","拟合点","列 / 行跨度","指定锚景"],s.data.images.map((image,i)=>{
      const set=btn("选作锚景",()=>{
        const current=el("mode").value==="joint"?[]:el("anchors").value.split(/[，,、\s]+/).filter(Boolean);
        el("anchors").value=[...new Set([...current,String(i+1)])].join(", ");
        invalidate();
      });
      return [name(s,i),fmt(image.measures),image.span_pct?.map(v=>fmt(v)+"%").join(" / ")||"—",set];
    })));
  }
  function review(s,plan){
    const box=el("review");
    box.replaceChildren(node("h3","运行范围"),node("p",`${plan.surface.name} · 预留约 ${fmt(plan.estimate_bytes/1024**3,2)} GiB · 调参 ${plan.tracks.tune} 点 · 终检 ${plan.tracks.check} 点`));
    box.append(s.table(["组","输入序号","锚景","拟合点","直接连接"],plan.groups.map((g,n)=>
      [n+1,IDs(g.ids),name(s,g.anchor)+(g.automatic?"（自动）":""),fmt(g.count),g.edges])));
    if(plan.ground?.fit)box.append(node("p",groundInfo(plan.ground)));
    if(plan.laser){
      const c=plan.laser.control;
      box.append(node("p",`控制组 ${fmt(c.points)} 点 · ${fmt(c.orbits)} 轨 · 核心区 ${fmt(c.core)} 点。隔离终检光斑 ${fmt(plan.laser.check)} 点。`));
    }
    for(const w of plan.warnings)box.append(node("p",w,"muted"));
    const d=node("details");
    d.append(node("summary","各景原始形状面"),s.table(["影像","地形"],plan.shapes.map((v,i)=>[name(s,i),v])));
    box.append(d);
    el("scroll").scrollTop=el("scroll").scrollHeight;
  }
  async function action(s,fn){
    if(!live(s)||s.busy)return;
    s.busy=true;buttons(s);
    try{await fn();}
    catch(error){if(live(s))hint(error.message,true);}
    finally{if(live(s)){s.busy=false;buttons(s);}}
  }
  el("form").oninput=invalidate;
  el("form").onsubmit=e=>{e.preventDefault();el("preview").click();};
  el("form").addEventListener("invalid",e=>{const d=e.target.closest("details");if(d)d.open=true;},true);
  el("preview").onclick=()=>{
    const s=session;
    if(!el("form").reportValidity())return;
    action(s,async()=>{
      const body={version:s.data.version,options:settings()};
      s.plan=null;hint("核对内嵌相机、地形和网络连通性…");
      const plan=await s.call("/preview",body);
      if(!live(s)||JSON.stringify(body.options)!==JSON.stringify(settings()))return;
      s.plan={...body,reviewed:plan.reviewed};
      review(s,plan);hint("仅更新独立相机副本。运行后可关闭窗口。");
    });
  };
  el("start").onclick=()=>{
    const s=session;
    action(s,async()=>{
      if(!s.plan||JSON.stringify(s.plan.options)!==JSON.stringify(settings()))return invalidate();
      const job=await s.call("",s.plan);
      if(!live(s))return;
      s.plan=null;s.jobs.unshift(job);s.running=job;tab(s,true,job.id);refresh(s);
    });
  };
  el("cancel").onclick=()=>{
    const s=session;
    action(s,async()=>{
      await s.call("/"+s.running.id+"/cancel",{});
      if(live(s)){s.stopping=true;hint("正在停止平差，原图和历史版本保留。");}
    });
  };
  async function exportFile(s,job,filename){
    await action(s,async()=>{
      const file=await s.download(job.id+"/"+filename);
      if(!live(s))return;
      const a=node("a");a.href=URL.createObjectURL(file);a.download="camera-"+job.id.slice(0,8)+"-"+filename;a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),30000);
    });
  }

  function diagnostics(s,data,box){
    const r=data.diagnostics,projections={north:"月球北极",south:"月球南极",local:"局部立体投影"};
    const counts=data.tracks;
    const groups={tune:"调参留出",check:"终检留出",fit:"拟合样本"};
    const areas={all:"全部对应点",cross:"跨传感器",shadowcam:"ShadowCam 内部",nac:"NAC 内部",inside:"研究区内",outside:"研究区外",boundary:"两端跨界",unknown:"区域未核实"};
    const heading=node("div",undefined,"cn-row jnt-line"),purpose=node("select"),which=node("select"),scope=node("select");
    purpose.id="jnt-purpose";which.id="jnt-zone";scope.id="jnt-scope";
    purpose.setAttribute("aria-label","留出用途");which.setAttribute("aria-label","检验范围");scope.setAttribute("aria-label","样本口径");
    for(const [k,v] of Object.entries(groups))if(r.relative[k].groups.all)purpose.append(option(v+" · "+fmt(counts[k]),k));
    scope.append(option("同一批成功样本","common"),option("各自可用样本","all"));
    const results=node("div");results.id="jnt-metrics";
    const support=btn("查看量测分布",()=>{
      const group=which.value;
      window.jointSupport.open({
        inspect:body=>s.call("/"+data.id+"/support",body),table:s.table,
        title:groups[purpose.value]+" · "+areaName(group),
        options:{purpose:purpose.value,group,scope:scope.value,solution_sha256:data.binding.solution_sha256},
        scenes:s.data.images.map((_,i)=>name(s,i)),revision:data.revision,region:data.region
      });
    });
    support.id="jnt-support";
    support.hidden=!purpose.options.length;
    heading.append(purpose,which,scope,support);
    box.append(node("h3","相对平面差 · 米"),heading,results);
    const areaName=k=>k.split("_").map(q=>areas[q]).join(" · ");
    function draw(){
      const view=r.relative[purpose.value],m=view.groups[which.value];
      if(!m)return;
      const rows=[["before","原始相机"],["shift","逐景平移"],["balanced","均衡平移"],["adjusted",data.options?.height?"月固平移相机":"Jigsaw"]].map(([key,title])=>{
        const v=m[scope.value][key];
        return [title,v.n,fmt(v.rmse),fmt(v.median),fmt(v.p90),fmt(v.p95),v.bias?.map(x=>fmt(x)).join(" / ")||"—"];
      });
      results.replaceChildren(node("p",`对应 ${fmt(m.total)} 条 · 共同成功 ${fmt(m.complete)} 条 · ${m.scenes.length} 景 · ${m.pairs} 对 · ${projections[r.projection.mode]}`),
        s.table(["方法","样本","RMSE","中位数","P90","P95","平面偏差 X / Y"],rows));
      const stats=m.common;
      if(!m.complete)results.append(node("p","缺少共同成功样本，请切换各自可用样本查缺。","warning"));
      else if(stats.adjusted.rmse>Math.min(stats.before.rmse,stats.shift.rmse,stats.balanced.rmse)){
        results.append(node("p","本组相机解的相对误差高于其他对照，建议复核。二维平移仅供比较，不能代替三维相机。","warning"));
      }
      if(purpose.value==="fit")results.append(node("p","当前显示参与拟合的轨迹，含求解时剔除的量测。缺少独立检核时不能判定精度达标。","warning"));
      else{
        const tested=m.tested||(m.total===m.complete?m.scenes:null);
        const absent=tested?s.data.images.map((_,i)=>i).filter(i=>!tested.includes(i)):view.untested;
        if(absent.length)results.append(node("p",(tested?"本组":"本用途")+"没有有效留出量测的影像序号为 "+IDs(absent)+"。","muted"));
        if(which.value==="unknown"||!data.region)results.append(node("p","此版本未核实与研究区的位置关系，无法外推到未检范围。","muted"));
        if(r.shared_holdout_endpoints)results.append(node("p","调参或终检组内有 "+r.shared_holdout_endpoints+" 个原像位置用于多条对应，同一地物的多条对应不能重复计作独立观测。","muted"));
      }
      results.append(node("p","按对应点两端分别投影，计算后景减前景的平面差。仅代表有量测的位置。独立高程及绝对平面精度未检验。","muted"));
    }
    purpose.onchange=()=>{
      const opts=Object.keys(r.relative[purpose.value].groups);
      which.replaceChildren(...opts.map(k=>option(areaName(k),k)));
      draw();
    };
    which.onchange=scope.onchange=draw;purpose.onchange();
  }

  function comparison(s,job,box){
    const others=s.jobs.filter(j=>j.id!==job.id&&j.status==="succeeded"&&j.version===job.version);
    if(!others.length)return;
    const panel=node("details"),row=node("div",undefined,"cn-row jnt-line");
    const select=node("select"),out=node("div");
    panel.id="jnt-compare";out.id="jnt-comparison";select.id="jnt-other";
    select.setAttribute("aria-label","对照相机解");
    for(const j of others)select.append(option(label(j),j.id));
    const compare=btn("比较相同留出点",async()=>{
      const other=select.value;
      compare.disabled=select.disabled=true;
      out.replaceChildren(node("p","正在匹配留出轨迹与对应景…"));
      try{
        const result=await s.call("/"+job.id+"/compare",{other});
        if(!live(s)||!panel.isConnected||other!==select.value)return;
        if(!result.length){out.replaceChildren(node("p","当前版本无预留轨迹，不能比较外部残差。","warning"));return;}
        const sensors={all:"全部",cross:"跨源",shadowcam:"ShadowCam",nac:"NAC"};
        const table=s.table(["用途 / 范围","共同 / 总数","景 / 对","两版各缺","当前 RMSE","对照 RMSE","当前均衡平移"],result.map(r=>[
          (r.purpose==="check"?"终检":"调参")+" · "+sensors[r.sensor],fmt(r.common)+" / "+fmt(r.total),
          r.scenes+" / "+r.pairs,r.absent.join(" / "),fmt(r.first.rmse),fmt(r.second.rmse),
          r.baseline.n===r.common?fmt(r.baseline.rmse):"—"]));
        out.replaceChildren(node("p","相对平面差 · 米。各行仅用两个版本都能投影的同一批对应点。无共同点或平移对照不完整时显示 —。","muted"),table);
      }catch(error){out.replaceChildren(node("p",error.message,"warning"));}
      finally{compare.disabled=select.disabled=false;}
    });
    compare.id="jnt-run-compare";
    select.onchange=()=>out.replaceChildren();
    row.append(node("span","对照"),select,compare);
    panel.append(node("summary","对比其他相机版本"),row,out);
    box.append(panel);
  }
  function label(j){
    return new Date(j.created_at).toLocaleString("zh-CN",{hour12:false})+" · "+modes[j.options.mode]+(j.options.height?" · "+sources[j.options.height.controls||"laser"]:"")+" · "+states[j.status]+" · "+j.id.slice(0,8);
  }
  function downstream(s,data){
    const box=node("details"),mode=node("select"),tools=node("div",undefined,"cn-row jnt-line");
    box.id="jnt-next";box.append(node("summary","使用此版本处理影像"));
    mode.setAttribute("aria-label","处理目标");mode.id="jnt-target";
    for(const [key,title] of [["camera","复核相机"],["ortho","参考 DEM 正射"],["dom","同源正射与镶嵌"],["dem","同源立体 DEM"],["multi","多像对 DEM · 按传感器分组"],["stereo_dom","同源立体 DEM 与 DOM"]])
      mode.append(option(title,key));
    const checks=[],notice=node("p","","muted"),go=btn("带入影像处理",()=>{
      const selected=data.cameras.filter((c,i)=>checks[i].checked);
      if(new Set(selected.map(c=>c.group)).size>1)return hint("请从同一个解算组选择影像。",true);
      if(["dom","dem","stereo_dom"].includes(mode.value)&&new Set(selected.map(c=>c.sensor)).size>1)
        return hint("此目标需同源影像，跨传感器连接仅用于几何控制。",true);
      if(mode.value==="multi"&&!selected.some(a=>selected.some(b=>a.sensor===b.sensor&&a.product_id.replace(/[LRS][EC]$/,"")!==b.product_id.replace(/[LRS][EC]$/,""))))
        return hint("至少选择同一传感器的两次不同观测，再到影像处理分配像对。",true);
      if(["dem","stereo_dom"].includes(mode.value)){
        if(selected.length!==2)return hint("立体重建需要两幅同源、不同观测的影像。",true);
        if(selected[0].product_id.replace(/[LRS][EC]$/,"")===selected[1].product_id.replace(/[LRS][EC]$/,""))
          return hint("同次观测的不同产品或左右相机不能组成像对。",true);
      }
      action(s,async()=>{await window.productionUI.useSolution(selected.map(c=>c.image_id),mode.value,data.binding,selected);if(live(s))dialog.close();});
    });
    go.className="primary";go.id="jnt-use";
    function update(){
      const n=checks.filter(i=>i.checked).length;
      notice.textContent=mode.value==="multi"?"已选 "+n+" 景。下一步可按改正相机智能选片、手动组对或导入已有方案。仅用于控制的桥接景可不分配。":"已选 "+n+" 景，按表中顺序带入。可在影像处理调整左右片，不会自动运行。";
      go.disabled=n<(mode.value==="multi"?2:1);
    }
    mode.onchange=update;
    tools.append(mode,btn("全选",()=>{checks.forEach(i=>i.checked=true);update();}),
      btn("按条件选择",()=>window.imagePicker.checklist({title:"按条件选择平差影像",unit:"景",changed:update,
        items:data.cameras.map((c,i)=>({box:checks[i],name:name(s,c.index)+" "+c.product_id,
          kind:c.sensor==="nac"?"NAC":"ShadowCam",state:"解算组 "+(c.group+1)}))})),
      btn("清空",()=>{checks.forEach(i=>i.checked=false);update();}),go);
    tools.append(btn("按已保存组片批量生产 DEM",()=>action(s,async()=>{
      const plan=await api("tasks/"+current.id+"/analysis/smart-plan");
      if(!live(s))return;
      const result=window.pairBatchUI.automatic(plan,data.cameras);
      if(!result.added.length)return hint(result.reason||"请先保存立体组片方案。",true);
      const ids=new Set(result.added.flatMap(r=>[r.left,r.right]));
      const selected=data.cameras.filter(c=>ids.has(c.image_id));
      if(new Set(selected.map(c=>c.group)).size!==1)return hint("像对分属不同解算组，请分别处理。",true);
      await window.productionUI.useSolution(selected.map(c=>c.image_id),"multi",data.binding,selected,null,plan.version);
      if(live(s))dialog.close();
    })));
    box.append(tools,notice,s.table(["选择","影像","分组","传感器"],data.cameras.map(c=>{
      const check=node("input");check.type="checkbox";check.setAttribute("aria-label",name(s,c.index));
      checks.push(check);check.onchange=update;
      return [check,name(s,c.index),c.group+1,c.sensor==="nac"?"NAC":"ShadowCam"];
    })));
    update();return box;
  }
  function heightReport(s,job,data,box){
    const codes={converged:"收敛",stalled:"停滞",blocked:"触及边界",iteration_limit:"达到迭代上限"};
    const reasons={not_requested:"未用光斑",external_height:"外部高程",used:"有支撑",exterior:"超出支撑范围",degenerate:"几何退化",gap:"邻域空洞",outliers:"稳健筛选后支撑不足",
      rough:"地形离散",slope:"坡度过大",left_support:"迭代中失去支撑",sparse:"缺光斑",one_track:"跨轨不足"};
    const item=node("section");item.id="jnt-height-result";
    const l=data.laser;
    const method=data.options.height.apply==="unconstrained"?"无附加约束对照":sources[data.options.height.controls||"laser"];
    const reduced=data.options.height.motion==="transverse",shape=data.options.height.seed==="shape";
    item.append(node("h3",method+" · "+(reduced?"视线垂面平移":"月固三维平移")),
      node("p",(reduced?"拟合视线方向的平移固定为零。":"")+(shape?"用形状面交点与均衡平移起算，形状面可能与激光同源。":"从原像射线交会起算。"),"muted"));
    if(l)item.append(node("p",`${l.name} · 控制组 ${fmt(l.control.points)} 点，${fmt(l.control.orbits)} 轨。隔离终检光斑 ${fmt(l.check)} 点。分组 ${l.reviewed.slice(0,12)}。`,"muted"));
    for(const [i,g] of data.groups.entries()){
      const h=g.height;
      const sign=key=>key==="constrained"?"有约束":"无附加约束";
      const summary=node("div",undefined,"cn-row jnt-line");
      summary.append(node("strong",`第 ${i+1} 组 · 锚景 ${name(s,g.anchor)}`),
        node("span",Object.entries(h.supported).map(([k,v])=>`${reasons[k]||k} ${fmt(v)}`).join(" · "),"muted"));
      item.append(summary,s.table(["方案","状态","迭代","原像 RMSE / px","同点高差 RMS / m","平均高差 / m","降权量测"],
        ["unconstrained","constrained"].map(key=>{
          const fit=h[key],diff=h.common[key];
          return [sign(key),codes[fit.status]||fit.status,fit.iterations,fmt(fit.fit_pixel.rmse,5),fmt(diff.rmse),fmt(diff.bias),fit.downweighted];
        })));
      if(l)item.append(node("p",`高差比较仅限两解都有支撑的 ${fmt(h.common.constrained.n)} 个拟合地物。它反映与控制面的同源一致性，独立高程精度未检验。`,"muted"));
      if(h.unconstrained.status!=="converged"||!h.free_test.stable)
        item.append(node("p","无附加约束对照未通过稳定性或收敛检查。只显示诊断，不能据此判断精度改善。"+(h.unconstrained.diagnosis||""),"warning"));
      if(h.survey?.length){
        const ref=node("section");ref.className="jnt-survey";
        ref.append(node("h4","外部地控检核 · 三种方案共同有效样本"),
          s.table(["用途 / 总数","方案","平面 RMSE / m","高程 RMSE / m","单景投影 RMSE / px"],h.survey.flatMap(r=>
            ["nominal","unconstrained","constrained"].map(k=>[
              ({fit:"拟合",tune:"调参",check:"终检"})[r.purpose]+" / "+r.count,k==="nominal"?"原相机":sign(k),
              ...["planar","height","pixel"].map(col=>{const v=r[k][col].shared;return v.n?`${fmt(v.rmse,4)}（${v.n} 点）`:"—";})
            ]))));
        ref.append(node("p","平面按月面东西、南北分量合成。多景留出仅用独立原像量测交会，单景三维点仅验回投。拟合点及来源相关的留出结果不能作为全区独立精度。","muted"));
        item.append(ref);
      }
      const t=h.third_view;
      if(t.length){
        item.append(node("h4","第三景留出预测 · 共同有效轨迹"),
          s.table(["用途","像对 → 第三景","交会角中位数","共同 / 留出","原相机 px","无约束 px","有约束 px"],
            t.map(row=>[row.purpose==="check"?"终检":"调参",row.pair.map(k=>k+1).join(" + ")+" → "+(row.third+1),
              fmt(row.degrees.median)+"°",row.common+" / "+row.attempted,...["nominal","unconstrained","constrained"].map(k=>fmt(row[k].shared.rmse,5))])));
        item.append(node("p","用两条独立量测射线交会后预测第三景，表中为像素 RMSE。同一地物的不同方向不能累计为独立样本。","muted"));
      }else item.append(node("p","没有同一地物被三景同时观测的留出轨迹，无法检验第三景预测。","muted"));
      const extra=node("details");
      extra.append(node("summary","可观测性与数值稳定性"),
        s.table(["方案","差分步长 m","相机秩 / 列数","条件数","弱方向主景","最大地物条件数",...(reduced?["同点三维秩 / 列数","三维条件数"]:[])],
          ["unconstrained","constrained"].flatMap(key=>h[key==="constrained"?"height_test":"free_test"].steps.map(v=>[
            sign(key),fmt(v.diff_m),v.rank+" / "+v.columns,fmt(v.condition,1),g.ids[v.dominant_camera]+1,fmt(v.point_condition,1),
            ...(reduced?[v.xyz?v.xyz.rank+" / "+v.xyz.columns:"—",fmt(v.xyz?.condition,1)]:[])
          ]))));
      if(reduced)extra.append(node("p","三维秩和条件数按当前解的位置重新线性化，仅用于对比放开沿视线平移时的稳定性。","muted"));
      if(h.seed_to_nominal_m)extra.append(node("p",`初始地物位置与原射线交会的距离 · 中位数 ${fmt(h.seed_to_nominal_m.median)} m · 最大 ${fmt(h.seed_to_nominal_m.maximum)} m`,"muted"));
      if(h.removed?.length)extra.append(node("p",`支撑范围复核 ${h.removed.length} 轮 · 保留原像量测，移除 ${h.removed.flat().length} 个越出支撑范围的高程项。`,"muted"));
      for(const k of ["unconstrained","constrained"]){
        const q=h[k];
        const why=q.termination==="small_undamped_step"?"低阻尼探测步通过":q.termination==="linearized_tolerance"?"多步长线性化误差达到容差":"未通过收敛核验";
        extra.append(node("p",`${sign(k)} · ${why} · 目标函数 ${fmt(q.initial)} → ${fmt(q.objective)} · 最大地物移动 ${fmt(q.shift_max_m)} m`,"muted"));
      }
      item.append(extra);
    }
    const buttons=node("div",undefined,"cn-row jnt-line");
    if(l)buttons.append(btn("导出高程支撑",()=>exportFile(s,job,"height.csv")));
    if(data.exports?.["ground.csv"])buttons.append(btn("导出地控残差",()=>exportFile(s,job,"ground.csv")));
    buttons.append(btn("导出第三景预测",()=>exportFile(s,job,"predictions.csv")));
    item.append(buttons);box.append(item);
  }
  function display(s,job,data){
    const box=el("detail");box.replaceChildren();
    const summary=node("div",undefined,"cn-row jnt-line");
    summary.append(node("strong",data.cameras.length+" 景 · "+data.groups.length+" 组"),
      node("span",data.surface.name+" · 拟合残差 RMSE "+fmt(data.diagnostics.fit_residuals_px.rmse)+" px","muted"),
      node("span",undefined,"spacer"),btn("沿用参数",()=>{bindOptions(s,job.options);invalidate();tab(s,false);}));
    if(s.sceneSupport&&data.exports?.["measurements.csv"]){
      const locations=btn("原图支撑对比",()=>s.sceneSupport(data.cameras[0].index,data.binding));
      locations.id="jnt-original";summary.insertBefore(locations,summary.lastChild);
      const graph=btn("平差前后连接图",()=>s.connectivity(data.binding));
      graph.id="jnt-connectivity";summary.insertBefore(graph,locations);
    }
    box.append(summary);
    if(data.stale)box.append(node("p",data.stale+"，仅供查看。","warning"));
    if(!data.stale)box.append(downstream(s,data));
    if(data.options?.height)heightReport(s,job,data,box);
    diagnostics(s,data,box);
    comparison(s,job,box);
    const controls=node("div",undefined,"cn-row jnt-line");
    for(const [key,label] of [["residuals","逐点平面差"],["measurements","原像残差"],["rays","相机射线"]])
      controls.append(btn("导出"+label,()=>exportFile(s,job,key+".csv")));
    box.append(controls);
    const qa=node("details");qa.append(node("summary","求解诊断与薄弱连接"),s.table(
      ["组","锚景","迭代","σ₀","自由度","采用 / 剔除量测","割边","割点"],data.groups.map((g,i)=>[
        i+1,name(s,g.anchor),g.iterations,fmt(g.sigma0,6),g.dof??"—",g.accepted+" / "+g.rejected,
        g.support?(g.support.weak_edges.map(pair=>pair.map(j=>j+1).join("–")).join("、")||"无"):"未记录",
        g.support?(IDs(g.support.articulations)||"无"):"未记录"])));
    for(const warning of data.warnings)qa.append(node("p",warning,"muted"));
    for(const b of data.benchmark)for(const k of ["shift","balanced"])if(b[k].error)qa.append(node("p",b[k].error,"warning"));
    qa.append(node("p","相机版本 "+data.binding.solution_sha256+" · 形状面 "+(data.surface.sha256||data.surface.label),"muted"));
    const versions=node("details");
    versions.append(node("summary","逐景改正与留出支撑"),s.table(
      ["影像","组",data.options?.height?"月固平移 X / Y / Z（米）":"赤经 / 赤纬 / 扭转改正（度）","最大往返 px","终检量测",data.options?.height?"改正摘要":"相机摘要"],
      data.cameras.map(c=>[name(s,c.index),c.group+1,data.options?.height?c.adjustment.translation_m.map(v=>fmt(v,5)).join(" / "):["RA","DEC","TWIST"].map(k=>fmt(c.angles_deg[k],7)).join(" / "),
        fmt(c.max_roundtrip_px,5),c.check_measurements,(c.adjustment?.sha256||c.sha256).slice(0,12)])));
    box.append(qa,versions);
    s.result=data;
  }
  async function inspect(s){
    const id=el("history").value,job=s.jobs.find(j=>j.id===id),ticket=++s.ticket;
    s.result=null;
    if(!job||!s.results)return;
    const box=el("detail");
    box.replaceChildren(node("p",job.message));
    if(job.status!=="succeeded"){
      if(!active(job))box.append(btn("调整参数后另算",()=>{bindOptions(s,job.options);invalidate();tab(s,false);}));
      const h=job.options?.height;
      if(job.status==="failed"&&h&&(h.motion!=="transverse"||h.seed!=="shape")&&/未收敛|视线|秩亏|位移|改正.*超过/.test(job.message)){
        box.append(node("p","若共同形状面可靠、沿视线的平移缺少支撑，可试用下方设置。原版本和改正上限保留，需重新核对方案。","muted"),
          btn("试用视线垂面平移和形状面初值",()=>{
            bindOptions(s,{...job.options,height:{...h,motion:"transverse",seed:"shape"}});
            invalidate();tab(s,false);el("motion").focus();
          }));
      }
      if(s.running?.id===job.id)box.append(node("p","可关闭窗口继续使用其他功能。后台解算会继续运行，结束后可在相机版本中查看。","muted"));
      return;
    }
    try{
      const data=await s.call("/"+id);
      if(live(s)&&ticket===s.ticket&&s.results)display(s,job,data);
    }catch(error){if(live(s)&&ticket===s.ticket)hint(error.message,true);}
  }
  function tab(s,results,selected=null){
    s.results=results;
    el("form").hidden=results;el("detail").hidden=!results;
    el("setup").setAttribute("aria-pressed",String(!results));el("records").setAttribute("aria-pressed",String(results));
    if(results){
      el("history").replaceChildren(...s.jobs.map(j=>option(label(j),j.id)));
      if(selected)el("history").value=selected;
      inspect(s);
    }
    el("scroll").scrollTop=0;
    buttons(s);
    hint(s.running?s.running.message:results?"每次解算独立保存。仅成功且经核验的相机副本可用于后续处理。":s.data.stale?"原像已发生变化，请重新构网。":"从当前保存版本生成相机副本。");
  }
  async function refresh(s,initial=false){
    clearTimeout(s.timer);
    const seq=++s.seq;
    try{
      const jobs=await s.call();
      if(!live(s)||seq!==s.seq)return;
      const previous=s.running;
      s.jobs=jobs.filter(j=>j.version===s.data.version);
      s.running=s.jobs.find(active);
      const other=jobs.find(j=>active(j)&&j.version!==s.data.version);
      if(initial||previous&&!s.running){
        s.stopping=false;
        tab(s,s.jobs.length>0,s.running?.id||previous?.id);
        if(other)hint("本控制网的另一量测版本正在平差，请在历史中切换到对应版本。");
      }else if(s.running){
        if(!s.stopping)hint(s.running.message);
        if(s.results&&el("history").value===s.running.id)inspect(s);
        buttons(s);
      }
    }catch(error){if(live(s))hint(error.message,true);}
    if(live(s)&&seq===s.seq&&s.running)s.timer=setTimeout(()=>refresh(s),1200);
  }
  el("history").onchange=()=>inspect(session);
  el("records").onclick=()=>tab(session,true);
  el("setup").onclick=()=>tab(session,false);
  el("close").onclick=()=>dialog.close();
  dialog.onclose=()=>{window.jointSupport.close();window.controlSupport.close();window.connectivityUI.close();clearTimeout(session?.timer);session=null;};
  function open(data,call,download,table,sceneSupport,connectivity){
    const s=session={data,call,download,table,sceneSupport,connectivity,tid:current.id,jobs:[],timer:null,seq:0,ticket:0};
    el("version").textContent=data.images.length+" 景 · 量测版本 "+data.version.slice(0,8);
    el("surface").replaceChildren(option("检查各景地形一致性",""),...data.images.map((image,i)=>option("统一使用 "+name(s,i),i)));
    bindOptions(s,null);
    el("review").replaceChildren();el("detail").replaceChildren();
    for(const d of el("form").querySelectorAll("details"))d.open=false;
    showOffer(current.id);
    dialog.showModal();tab(s,false);refresh(s,true);
  }
  let pending=null;
  function showOffer(task){
    if(pending?.task!==task)pending=null;
    const bar=$("cn-pwf"),box=el("pwf");
    bar.hidden=box.hidden=!pending;
    if(!pending)return;
    bar.querySelector("span").textContent="流程 "+pending.step+" · 请选择并打开本任务已保存的控制网版本，再点「联合平差」核对参数。";
    bar.querySelector("button").onclick=()=>{pending=null;showOffer(task);};
    box.querySelector("span").textContent="来自 "+pending.step+" · "+pending.list+"。请另核对锚景、量测及形状面。";
    box.querySelector("button").onclick=()=>{
      if(!pending||pending.task!==current?.id||!live(session)||session.running)return;
      if(!confirm("应用到此量测版本的新建 Jigsaw 方案？将重置表单，未提供的值使用工作台默认设置。请重新选择锚景和形状面。"))return;
      bindOptions(session,pending.values);
      el("advanced").open=true;
      invalidate();pending=null;showOffer(task);
    };
  }
  function offer({step,params}){
    // 只映射专页可表达的姿态解算参数。新方案重新建立工作相机、关联地形及量测。
    const keys={MAXITS:"max_iterations",SIGMA0:"tolerance",CAMERA_ANGLES_SIGMA:"angles_sigma",
      REJECTION_MULTIPLIER:"rejection_multiplier",TWIST:"twist",OUTLIER_REJECTION:"reject"};
    const values={},list=[],skipped=[];
    const expected={CAMSOLVE:["angles"],SPSOLVE:["none"],OVEREXISTING:["yes","true"],RADIUS:["no","false"]};
    for(const [key,raw] of Object.entries(params)){
      const name=key.toUpperCase(),value=String(raw).trim(),field=Object.hasOwn(keys,name)&&keys[name];
      if(Object.hasOwn(expected,name)&&!expected[name].includes(value.toLowerCase())){
        alert(name+" 与当前姿态模型不符，未带入。请核对原始平差方法。");return false;
      }
      if(!field){skipped.push(key);continue;}
      const input=el(field);
      if(Object.hasOwn(values,field)||!["string","boolean","number"].includes(typeof raw)){
        alert(name+" 重复或类型不适用，未带入。");return false;
      }
      if(input.type==="checkbox"&&/^(yes|true|no|false)$/i.test(value))
        values[field]=/^(yes|true)$/i.test(value);
      else if(input.type==="number"&&/^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/.test(value)&&
          Number(value)>=Number(input.min)&&Number(value)<=Number(input.max)&&
          (input.step==="any"||Number.isInteger(Number(value))))values[field]=Number(value);
      else{alert(name+" 超出联合平差页面允许的范围，未带入。");return false;}
      list.push(name+"="+value);
    }
    const go="请使用已保存的控制网版本并另核对锚景。原包的文件、量测、相机和写入指令均不会传入。";
    if(!list.length){
      if(!confirm("没有能直接映射的姿态参数。"+go+"仍前往控制网吗？"))return false;
      pending=null;return true;
    }
    if(!confirm("准备带入 "+list.join("、")+(skipped.length?"\n未带入 "+skipped.join("、"):"")+"\n"+go+"继续吗？"))return false;
    pending={task:current.id,step,values,list:list.join("、")};
    return true;
  }
  window.jointUI={open,offer,showOffer,close(){if(dialog.open)dialog.close();}};
})();
