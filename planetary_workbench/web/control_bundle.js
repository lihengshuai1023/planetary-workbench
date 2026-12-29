"use strict";
(() => {
  const el=id=>$("jnt-"+id);
  const dialog=node("dialog");
  dialog.id="jnt-dialog";dialog.setAttribute("aria-labelledby","jnt-title");
  dialog.innerHTML=`
    <header class="cn-row"><h2 id="jnt-title">联合平差</h2><span class="muted" id="jnt-version"></span>
      <span class="spacer"></span><button id="jnt-close">关闭</button></header>
    <div id="jnt-tools" class="cn-row jnt-tools">
      <div class="cn-segment" role="group" aria-label="联合平差">
        <button id="jnt-setup">新建方案</button><button id="jnt-records">相机版本</button>
      </div>
      <select id="jnt-history" aria-label="该控制网版本的相机解" hidden></select>
    </div>
    <div id="jnt-scroll">
      <form id="jnt-form">
        <div id="jnt-pwf" class="cn-row" hidden><span id="jnt-pwf-note" role="status"></span><button type="button" aria-describedby="jnt-pwf-note">应用这组参数</button></div>
        <div class="jnt-grid">
          <label>调整对象<select id="jnt-solver"><option value="jigsaw">相机姿态 · Jigsaw</option>
            <option value="height">月固平移 · 高程或外部地控</option></select></label>
          <label>解算范围<select id="jnt-mode"><option value="joint">整网联合</option>
            <option value="sensor">按传感器分网</option><option value="components">按连通组分别解算</option></select></label>
        </div>
        <div class="cn-row"><p id="jnt-mode-note" class="muted"></p>
          <button type="button" id="jnt-by-group" hidden>改为按组解算</button></div>
        <div aria-live="polite">
          <p id="jnt-model-note"></p>
          <p id="jnt-model-warning" class="warning" hidden></p>
        </div>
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
          <p id="jnt-control-note"></p>
          <label class="check"><input id="jnt-frame" type="checkbox" required>已核对点源与相机月固框架，使用相对 1,737,400 米球面的高程</label>
          <details><summary>邻域、误差假设与改正限值</summary>
            <p class="muted">列、行标准差都为 1 px 且相关系数为 0 的量测按普通量测标准差计算。其他量测按各自协方差计算。增大标准差会降低权重。</p>
            <div id="jnt-weights" class="jnt-grid"></div>
          </details>
        </section>
        <details id="jnt-reference">
          <summary>基准影像、共同地形与投影 <span id="jnt-reference-state" class="muted"></span></summary>
          <p class="muted">每组固定一景作为基准，称为锚景。留空时选拟合点最多的一景，也可在下表指定。</p>
          <div class="jnt-grid">
            <label>锚景序号<input id="jnt-anchors" placeholder="按组自动选，分网可填 1, 5"></label>
            <label>共同地形（形状面）<select id="jnt-surface" aria-describedby="jnt-surface-note"></select></label>
            <label>平面误差投影<select id="jnt-projection"><option value="auto">按拟合区自动选择</option>
              <option value="south">月球南极</option><option value="north">月球北极</option>
              <option value="local">局部立体投影</option></select></label>
          </div>
          <div id="jnt-surface-note" hidden></div>
          <div id="jnt-scenes"></div>
        </details>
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
        <section id="jnt-review" tabindex="-1" aria-label="已检查的平差方案"></section>
      </form>
      <div id="jnt-detail" hidden></div>
    </div>
    <footer>
      <div id="jnt-activity" hidden><progress id="jnt-progress" aria-label="联合平差进度"></progress></div>
      <div class="cn-row">
        <div id="jnt-hint" role="status"></div><span class="spacer"></span>
        <button id="jnt-read-again" hidden>重新读取记录</button>
        <button id="jnt-cancel" hidden>停止平差</button>
        <button id="jnt-preview" class="primary">检查方案</button><button id="jnt-start" class="primary" hidden disabled>运行平差</button>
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
  function resetFrame(ready){
    el("frame").checked=false;
    el("frame").disabled=!ready;
  }
  function noGroupNote(result){
    const here=result.collections.filter(x=>!x.previous);
    if(here.some(x=>!x.frozen&&x.frame!=="unverified"))
      return "当前有未分组的点集。打开「获取光斑与分组」，按轨划分并冻结含控制组的常规分组。";
    if(here.some(x=>x.frozen&&x.comparison_only))
      return "“仅作高程对照”的点集不能参与平差。打开「获取光斑与分组」，选择另一个含控制组的常规分组。";
    if(here.some(x=>x.frame==="unverified"))
      return "点集的月固框架尚未核实。请先在「获取光斑与分组」核对原始点源和坐标框架。";
    if(result.issues?.length)return "有记录未能核实。请在「获取光斑与分组」检查来源与分组文件。";
    if(result.collections.length)return "已有点集对应其他研究区。请在「获取光斑与分组」核对当前研究区范围。";
    return "请先为当前研究区导入或获取光斑，并按整轨冻结分组。参考 DEM 不能代替控制组。";
  }
  function controlCount(item){
    const core=item.core_by_role?.control,orbits=item.core_orbits_by_role?.control;
    if(!Number.isSafeInteger(core)||core<0)return "区内共 "+fmt(item.stats.core)+" 个光斑";
    return "区内控制组 "+fmt(core)+" 点"+(Number.isSafeInteger(orbits)&&orbits>=0?" / "+fmt(orbits)+" 轨":"");
  }
  function describeGroup(s){
    const item=s.lasers?.find(x=>x.id===el("collection").value);
    resetFrame(!!item);
    if(item)s.groupChoice={id:item.id,frozen:item.frozen};
    const frames={MOON_ME_DE421:"月球 ME / DE421",MOON_ME:"月球 ME",RDR_product:"依 RDR 产品标签核对"};
    el("laser-note").textContent=item?
      `${item.name} · ${frames[item.frame]||"框架待核"} · ${controlCount(item)} · 分组 ${item.frozen.slice(0,12)}`:
      s.lasers?.length?"请选择并核对当前冻结的光斑点集。":s.missingGroup;
  }
  async function loadGroups(s){
    const ticket=++s.laserTicket,preferred=s.groupChoice;
    const fresh=()=>live(s)&&ticket===s.laserTicket;
    resetFrame(false);
    s.lasers=[];
    s.missingGroup="正在读取已冻结分组…";
    el("collection").replaceChildren(option(s.missingGroup,""));
    el("laser-note").textContent="";
    try{
      const result=await api(`tasks/${s.tid}/laser/history`,"GET");
      if(!fresh())return;
      s.lasers=result.collections.filter(x=>x.frozen&&!x.previous&&!x.comparison_only&&x.frame!=="unverified");
      s.missingGroup=s.lasers.length?"":noGroupNote(result);
      el("collection").replaceChildren(option(s.lasers.length?"选择已冻结的光斑点集":"暂无可用控制组",""),...s.lasers.map(x=>
        option(`${x.name} · ${fmt(x.stats.points)} 点 · ${x.frozen.slice(0,8)}`,x.id)));
      const found=s.lasers.find(x=>x.id===preferred?.id&&x.frozen===preferred?.frozen);
      if(found||(!preferred&&s.lasers.length===1))el("collection").value=(found||s.lasers[0]).id;
      describeGroup(s);
    }catch(error){
      if(!fresh())return;
      s.missingGroup="点集读取失败，请刷新";
      el("collection").replaceChildren(option(s.missingGroup,""));
      el("laser-note").textContent=error.message;
    }
  }
  const sources={laser:"仅高程约束",external:"外部地控",combined:"外部地控与 LOLA"};
  function groundInfo(g){
    const f=g?.fit||{};
    return `外部地控拟合 · 平面 ${f.horizontal||0} 点 · 高程 ${f.height||0} 点 · 三维 ${f.xyz||0} 点`;
  }
  function describeModel(s){
    const vertical=el("solver").value==="height",source=el("controls").value;
    const ground=s.data.summary.ground,fit=!!ground?.fit;
    const laser=vertical&&source!=="external",external=vertical&&source!=="laser";
    const baseline=vertical&&el("apply").value==="unconstrained";
    el("model-note").textContent=vertical?
      "固定各景姿态和锚相机，联解其余相机平移与地物 XYZ。原像按普通量测标准差或单独设置的协方差加权。":
      "Jigsaw 只调整姿态。像点统一加权，不使用自定义协方差、外部地控或 LOLA 光斑。";
    const rules=[];
    if(external)rules.push("外部拟合地控按点型和标准差约束平面、高程或三维位置，单景三维点仅参与有约束解。");
    if(laser)rules.push("仅用冻结控制组的 LOLA 光斑，在多轨支撑内按估算误差约束高程。"+
      (external?"已有外部高程的点不叠加光斑约束。":""));
    el("control-note").textContent=rules.join("")+(vertical?(baseline?
      "下游选用无附加约束对照，仅用多景同名点。":"下游选用有约束解。"):"");
    let warning="";
    if(fit&&!external)warning=groundInfo(ground)+"。请选择「月固平移」和「外部地控」或联合约束。";
    else if(!fit&&external)warning="本版无拟合地控。请在原图量测中补充，或改用已冻结的 LOLA 控制组。";
    else if(baseline&&ground?.fit?.xyz)warning="如含单景三维拟合点，请改选「有约束解」，单景点无法进入无附加约束对照。";
    el("model-warning").textContent=warning;
    el("model-warning").hidden=!warning;
  }
  function controlSource(s){
    const source=el("controls").value,external=source!=="laser",laser=source!=="external";
    el("ground-note").hidden=!external||!s.data.summary.ground?.fit;
    el("ground-note").textContent=groundInfo(s.data.summary.ground);
    describeModel(s);
    el("collection").closest("label").hidden=!laser;
    el("collection").disabled=!laser;
    for(const k of ["laser","reload","laser-note"])el(k).hidden=!laser;
    for(const [k] of weights){
      const shown=k==="ground_huber"?external:laser||["sigma_px","huber","diff_m","camera_limit_m","point_limit_m"].includes(k);
      el(k).closest("label").hidden=!shown;
      el(k).disabled=!shown;
    }
    if(laser)loadGroups(s);
    else{++s.laserTicket;resetFrame(true);}
  }
  el("controls").onchange=()=>{controlSource(session);invalidate();};
  el("apply").onchange=()=>{describeModel(session);invalidate();};
  function describeStart(){
    const transverse=el("motion").value==="transverse",shape=el("seed").value==="shape";
    el("start-note").textContent=(transverse?"固定沿平均拟合视线的平移为零。仅在该方向缺少可靠支撑时考虑降参。":"解算三个方向。小范围、弱交会时，沿视线的平移可能不稳定。")+
      (shape?"两组都从各自原像与共同地形的交点估算初值。地物移动从该初值计算，相机仍按总改正限幅。请先确认形状面可靠。":"若交会初值远离地形，可核对原像、桥接和形状面后更换起算位置。");
  }
  for(const key of ["motion","seed"])el(key).onchange=()=>{describeStart();invalidate();};
  function lolaOption(s){
    if(!s.lola){
      s.lola=option("本机 LOLA 全球地形 · 约 237 米/格","lola128");
      el("surface").append(s.lola);
    }
  }
  function solver(s){
    const mode=el("solver").value,vertical=mode==="height";
    const previous=el("surface").value;
    if(s.lola)s.lola.disabled=s.lola.hidden=vertical;
    if(s.solver){
      s.surfaces[s.solver]=previous;
      el("surface").value=s.surfaces[mode]??(previous==="lola128"?"":previous);
    }
    s.solver=mode;
    el("vertical").hidden=!vertical;
    for(const item of el("vertical").querySelectorAll("input,select,button"))item.disabled=!vertical;
    for(const key of ["angles_sigma","twist","reject","rejection_multiplier"]){
      el(key).disabled=vertical;el(key).closest("label").hidden=vertical;
    }
    if(vertical){
      describeStart();
      controlSource(s);
    }else{
      ++s.laserTicket;
      resetFrame(false);
      describeModel(s);
    }
  }
  el("solver").onchange=()=>{solver(session);invalidate();};
  el("collection").onchange=()=>{
    if(!el("collection").value)session.groupChoice={}; // 用户已清空，不再自动选择唯一项。
    describeGroup(session);invalidate();
  };
  el("reload").onclick=()=>{invalidate();loadGroups(session);};
  el("laser").onclick=()=>{
    invalidate();
    const s=session,modal=$("lx-dialog"),ticket=++s.laserTicket;
    resetFrame(false);
    modal.addEventListener("close",()=>{if(live(s)&&ticket===s.laserTicket)loadGroups(s);},{once:true});
    window.laserUI.open();
  };
  const live=s=>session===s&&dialog.open&&current?.id===s.tid;
  function hint(text="",error=false){el("hint").textContent=text;el("hint").classList.toggle("error",error);}
  function terrainSources(s,rows){
    const box=el("surface-note"),field=el("surface");
    const seen=new Set(),byIndex=new Map();
    const ok=Array.isArray(rows)&&rows.length>=2&&rows.length<=s.data.images.length&&rows.every(row=>{
      if(!row||!["ellipsoid","radius_cube"].includes(row.kind)||typeof row.name!=="string"||
          !row.name.trim()||!Array.isArray(row.ids)||!row.ids.length)return false;
      for(const i of row.ids){
        if(!Number.isInteger(i)||i<0||i>=s.data.images.length||seen.has(i))return false;
        seen.add(i);byIndex.set(i,row.name);
      }
      return true;
    });
    box.replaceChildren();box.hidden=!ok;
    for(let i=0;i<s.data.images.length;i++){
      const item=field.options[i+1];
      if(item)item.textContent=ok&&byIndex.has(i)?"第 "+(i+1)+" 景 · "+byIndex.get(i):"统一使用 "+name(s,i);
    }
    if(!ok)return;
    box.append(node("strong","各景原始地形"));
    for(const row of rows)box.append(node("div","第 "+IDs(row.ids)+" 景 · "+row.name));
    const ellipsoid=rows.some(row=>row.kind==="ellipsoid");
    box.append(node("div","请选择覆盖本组的地形。同一文件选其中一景即可。"+
      (ellipsoid?"相机椭球不包含地表起伏。":""),"muted"));
  }
  function scope(s){
    const summary=s.data.summary,groups=summary.components?.length;
    const selected=el("mode").value,anchor=el("anchors").value.trim(),surface=el("surface").value;
    const split=groups>1&&selected==="joint";
    const single=split?summary.components.filter(group=>group.length===1).flat():[];
    const canGroup=split&&summary.components.some(group=>group.length>1);
    el("by-group").hidden=!canGroup;
    el("mode-note").textContent=split?
      "影像分成 "+groups+" 组。"+
        (canGroup?(single.length?"按组解算将跳过孤立的第 "+IDs(single)+" 景。":"各组可独立解算。"):"请先补充连接点。"):
      selected==="sensor"?"按传感器分组。跨传感器的同名点不能替代组内连接。":
      selected==="components"?"各组独立调整，孤立景不参与。不同组的相机不能混作同一组使用。":
      (anchor?"每组使用一景作为基准。":"每组自动选一景作为基准。")+"调参点和终检点不参与拟合。";
    el("mode-note").classList.toggle("warning",!!split);
    const changed=[anchor?"锚景 "+anchor:"",surface==="lola128"?"本机 LOLA 全球地形":surface?"地形取第 "+(Number(surface)+1)+" 景":"",
      el("projection").value==="auto"?"":"指定投影"].filter(Boolean);
    el("reference-state").textContent=changed.join(" · ")||"自动";
  }
  function nextHint(s){
    if(s.readError)return hint(s.readError,true);
    if(s.other)return hint("量测版本 "+s.other.version.slice(0,8)+" 正在平差。请等候，或回控制网切换到该版本查看。");
    if(s.running)return hint(s.stopping?"正在停止平差，原图和历史版本保留。":
      "运行 "+s.running.id.slice(0,8)+" · "+s.running.message);
    if(s.results)return hint("先核对拟合和留出样本，再决定是否使用此版本。");
    if(s.data.stale)return hint("原像已发生变化，请重新构网。");
    if(s.unavailable)return hint(s.unavailable);
    if(!s.historyReady)return hint("正在核对本版平差记录…");
    if(!s.plan&&!el("by-group").hidden)return hint("若要整网联合，请先回控制网补充组间同名点。");
    hint(s.plan?"已检查。运行会生成独立的相机副本，保留原片。":"先检查相机、地形和连接。检查不会启动平差。");
  }
  function buttons(s){
    const waiting=!s.historyReady||!!s.busy||!!s.running||!!s.other||!!s.data.stale;
    el("pwf").querySelector("button").disabled=waiting;
    el("tools").hidden=!s.jobs.length;
    el("preview").hidden=s.results;
    el("preview").disabled=waiting||!!s.unavailable;
    el("by-group").disabled=waiting||!!s.unavailable;
    el("preview").textContent=s.plan?"重新检查":"检查方案";
    el("preview").classList.toggle("primary",!s.plan);
    el("start").hidden=s.results||!s.plan;
    el("start").disabled=waiting||!s.plan||s.results||!!s.unavailable;
    el("read-again").hidden=!s.readError;
    el("read-again").disabled=!!s.busy;
    el("cancel").hidden=!s.results||!s.running||el("history").value!==s.running.id;
    el("cancel").disabled=el("cancel").hidden||!!s.busy||!!s.stopping||!s.historyReady;
    el("history").hidden=!s.results;
    el("history").disabled=el("setup").disabled=!!s.busy;
    el("records").disabled=!s.jobs.length||!!s.busy;
    el("activity").hidden=!s.running;
    if(s.running){
      el("progress").max=s.running.total;
      el("progress").value=s.running.completed;
    }
  }
  function invalidate(){
    if(!session)return;
    session.inputs=(session.inputs||0)+1;
    session.plan=null;el("review").replaceChildren();scope(session);buttons(session);nextHint(session);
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
    const model=el("surface").value;
    const options={mode:el("mode").value,projection:el("projection").value,anchors:anchors(),
      surface_index:!model||model==="lola128"?null:Number(model),
      reject:el("reject").checked,twist:el("twist").checked};
    if(model==="lola128")options.surface_model="lola128";
    for(const key of ["huber_m","rejection_multiplier","roundtrip_px","max_iterations","angles_sigma","tolerance"])
      if(!el(key).disabled)options[key]=el(key).valueAsNumber;
    if(el("solver").value==="height"){
      const controls=el("controls").value;
      const v=controls==="external"?null:session.lasers?.find(d=>d.id===el("collection").value);
      if(controls!=="external"&&!v)throw Error(session.missingGroup||"请先选择一个已冻结的点集。");
      if(el("frame").disabled||!el("frame").checked)throw Error("请先核对点源、相机月固框架和高程基准。");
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
    terrainSources(s,null);
    if(opts){
      for(const [k,v] of Object.entries(opts)){
        if(k==="anchors")el(k).value=v.map(i=>i+1).join(", ");
        else if(k==="surface_index")el("surface").value=v??"";
        else if(typeof v==="boolean")el(k).checked=v;
        else if(el(k))el(k).value=v;
      }
    }
    if(opts?.surface_model==="lola128"){lolaOption(s);el("surface").value="lola128";}
    // 只在新建或明确载入方案时填入默认值。同窗切换解算方式保留手填参数，框架要重新核对。
    const h=opts?.height;
    s.surfaces={};s.solver=null;s.previousSurface="";
    s.groupChoice=h?.collection?{id:h.collection,frozen:h.reviewed}:null;
    for(const [k,,value] of weights)el(k).value=h?.[k]??value;
    el("apply").value=h?.apply??"constrained";
    el("motion").value=h?.motion??"xyz";
    el("seed").value=h?.seed??"rays";
    el("controls").value=h?.controls||(s.data.summary.ground?.fit?"external":"laser");
    el("solver").value=opts?.height||(!opts&&s.data.summary.ground?.fit)?"height":"jigsaw";
    solver(s);scope(s);
    el("scenes").replaceChildren(s.table(["编号 · 原像","拟合点","列 / 行跨度","拟合分布","指定锚景"],s.data.images.map((image,i)=>{
      const set=btn("选作锚景",()=>{
        const current=el("mode").value==="joint"?[]:el("anchors").value.split(/[，,、\s]+/).filter(Boolean);
        el("anchors").value=[...new Set([...current,String(i+1)])].join(", ");
        invalidate();
      });
      return [name(s,i),fmt(image.measures),image.span_pct?.map(v=>fmt(v)+"%").join(" / ")||"—",
        btn("查看支撑",()=>s.sceneSupport(i)),set];
    })));
  }
  function review(s,plan){
    const box=el("review");
    const local=el("surface").value==="lola128";
    const label=local?"本机 LOLA 全球地形":plan.surface.name;
    box.replaceChildren(node("h3","运行范围"),node("p",`${label} · 预留约 ${fmt(plan.estimate_bytes/1024**3,2)} GiB · 调参 ${plan.tracks.tune} 点 · 终检 ${plan.tracks.check} 点`));
    if(el("solver").value==="jigsaw"&&plan.surface.kind==="ellipsoid"){
      const alternative=s.data.images.length===2&&!$("cn-adjust").hidden&&!$("cn-adjust").disabled?
        "只做双景立体成图，可返回控制网选择「带入双景平差」。":"请先核对共同地形是否适合本区。";
      box.append(node("p","当前用椭球代替地形。Jigsaw 只调整姿态，实际高差可能影响相机改正。"+alternative,"warning"));
      if(plan.lola128_available===true){
        lolaOption(s);
        const previous=el("surface").value;
        box.append(btn("用本机 LOLA 地形重新检查",()=>{
          if(!live(s)||s.busy||s.results)return;
          s.previousSurface=previous;
          el("surface").value="lola128";invalidate();el("preview").click();
        }));
      }
    }else if(local){
      box.append(btn("改回相机地形并检查",()=>{
        if(!live(s)||s.busy||s.results)return;
        el("surface").value=s.previousSurface||"";invalidate();el("preview").click();
      }));
    }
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
    box.focus();box.scrollIntoView({block:"start"});
  }
  async function action(s,fn){
    if(!live(s)||s.busy)return;
    s.busy=true;buttons(s);
    try{await fn();}
    catch(error){if(live(s))hint(error.message,true);}
    finally{if(live(s)){s.busy=false;buttons(s);}}
  }
  el("by-group").onclick=()=>{
    if(!session||el("by-group").disabled||el("by-group").hidden)return;
    el("mode").value="components";
    invalidate();
    el("mode").focus();
  };
  el("form").oninput=invalidate;
  el("form").onsubmit=e=>{e.preventDefault();el("preview").click();};
  el("form").addEventListener("invalid",e=>{const d=e.target.closest("details");if(d)d.open=true;},true);
  el("preview").onclick=()=>{
    const s=session;
    if(!s||el("preview").disabled||s.results||!el("form").reportValidity())return;
    action(s,async()=>{
      s.plan=null;el("review").replaceChildren();
      hint("核对内嵌相机、地形和网络连通性…");
      const inputs=s.inputs;
      try{
        const body={version:s.data.version,options:settings()};
        const plan=await s.call("/preview",body);
        if(!live(s)||s.results||inputs!==s.inputs||JSON.stringify(body.options)!==JSON.stringify(settings()))return;
        terrainSources(s,null);
        review(s,plan);s.plan={...body,reviewed:plan.reviewed};nextHint(s);
      }catch(error){
        if(!live(s)||s.results||inputs!==s.inputs)return;
        terrainSources(s,error.surface_sources);
        const field=/锚景/.test(error.message)?"anchors":/形状面|共同地形/.test(error.message)?"surface":null;
        if(field){el("reference").open=true;el(field).focus();}
        else if(error.message.includes("连通组"))el("mode").focus();
        throw error;
      }
    });
  };
  el("start").onclick=()=>{
    const s=session;
    if(!s||el("start").disabled)return;
    action(s,async()=>{
      if(!s.plan||JSON.stringify(s.plan.options)!==JSON.stringify(settings()))return invalidate();
      const plan=s.plan;
      s.plan=null;el("review").replaceChildren();
      const job=await s.call("",plan);
      if(!live(s))return;
      s.jobs.unshift(job);s.running=job;tab(s,true,job.id);refresh(s);
    });
  };
  el("cancel").onclick=()=>{
    const s=session;
    if(!s||!s.running||el("cancel").disabled||!s.results||el("history").value!==s.running.id)return;
    const id=s.running.id;
    action(s,async()=>{
      await s.call("/"+id+"/cancel",{});
      if(live(s)&&s.running?.id===id){s.stopping=true;nextHint(s);}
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
    if(r.region_issue)box.append(node("p","研究区内外位置未核实，保留全部对应点的统计。"+r.region_issue,"warning"));
    const areaName=k=>k.split("_").map(q=>areas[q]).join(" · ");
    function draw(){
      const view=r.relative[purpose.value],m=view.groups[which.value];
      if(!m)return;
      const methods=[["before","原始相机"],["shift","逐景平移"],["balanced","均衡平移"],["adjusted",data.options?.height?"月固平移相机":"Jigsaw"]];
      const rows=methods.map(([key,title])=>{
        const v=m[scope.value][key];
        return [title,v.n,fmt(v.rmse),fmt(v.median),fmt(v.p90),fmt(v.p95),v.bias?.map(x=>fmt(x)).join(" / ")||"—"];
      });
      results.replaceChildren(node("p",`对应 ${fmt(m.total)} 条 · 共同成功 ${fmt(m.complete)} 条 · ${m.scenes.length} 景 · ${m.pairs} 对 · ${projections[r.projection.mode]}`),
        s.table(["方法","样本","RMSE","中位数","P90","P95","平面偏差 X / Y"],rows));
      const stats=m.common;
      if(!m.complete)results.append(node("p","缺少共同成功样本，请切换各自可用样本查缺。","warning"));
      else{
        const best=methods.slice(0,3).filter(([k])=>Number.isFinite(stats[k]?.rmse))
          .sort(([a],[b])=>stats[a].rmse-stats[b].rmse)[0];
        if(best&&Number.isFinite(stats.adjusted?.rmse)&&stats.adjusted.rmse>stats[best[0]].rmse){
          const diff=stats.adjusted.rmse-stats[best[0]].rmse;
          const extra=diff<.001?"不足 0.001":fmt(diff);
          const note=best[0]==="before"?"建议先复核选点和参考地形。":"二维平移仅供比较，不能代替三维相机。";
          results.append(node("p","按共同样本计算，"+methods[3][1]+" 的平面 RMSE 比"+best[1]+"高 "+extra+" 米。"+note,"warning"));
        }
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
      if(purpose.value==="tune"&&which.value==="all"&&scope.value==="common")rayGeometry(data,results,true);
    }
    purpose.onchange=()=>{
      const opts=Object.keys(r.relative[purpose.value].groups);
      which.replaceChildren(...opts.map(k=>option(areaName(k),k)));
      draw();
    };
    which.onchange=scope.onchange=draw;purpose.onchange();
  }

  function sensitivity(table,data,first,second,scene=String,group="全部"){
    const panel=node("details");
    const change=v=>Number.isFinite(v)?(v>0?"+":"")+fmt(v,6):"—";
    const reversed=data.reversed.map(scene);
    const note=reversed.length?" · "+reversed.length+" 景移除后优劣反转":!data.without.length?" · 无可移除的景":"";
    panel.append(node("summary","调参样本敏感性 · "+group+" · "+fmt(data.tracks)+" 个地物"+note,reversed.length?"warning":""));
    panel.append(node("p","每个地物先对其共同量测对取平均平方误差，再按地物等权计算 RMSE（米）。逐景排除涉及该景的整个地物重计，保持相机解不变。差为 "+second+" 减 "+first+"。"));
    if(reversed.length)panel.append(node("p","排除以下任一景的关联地物后，两版误差高低反转。请复核样本分布与局部支撑。"+reversed.join("、"),"warning"));
    if(data.no_sample.length)panel.append(node("p","排除以下任一景后没有剩余调参地物。"+data.no_sample.map(scene).join("、"),"muted"));
    const row=(name,v)=>[name,fmt(v.tracks),fmt(v.first),fmt(v.second),change(v.delta)];
    panel.append(table(["排除关联地物的景","剩余地物",first,second,"差值"],
      [row("未排除",data),...data.without.map(v=>row(scene(v.scene),v))]),
      node("p","仅检验相对平面差对调参样本构成的敏感性。未重做平差，也不能推断绝对精度。","muted"));
    return panel;
  }
  function solverLabel(opts){
    const h=opts.height;
    if(!h)return "Jigsaw"+(opts.twist?" · 含扭转":"");
    return (h.motion==="transverse"?"视线垂面":"月固 XYZ")+" · "+
      (h.apply==="unconstrained"?"无附加约束":sources[h.controls||"laser"]);
  }
  function solutionBasis(solution){
    const opts=solution.options,h=opts.height;
    const anchors=solution.groups.map(g=>(g.anchor+1)+(g.automatic?"（自动）":"（指定）")).join("、");
    const constraints=h?(h.apply==="unconstrained"?"不加高程或地控残差":
        sources[h.controls||"laser"]+(solution.laser?.reviewed?" · "+solution.laser.reviewed.slice(0,8):"")):
        "角度先验 "+fmt(opts.angles_sigma,7)+"° · "+(opts.reject?"剔除 "+fmt(opts.rejection_multiplier)+" 倍":"不剔除");
    const terrain=opts.surface_model==="lola128"?"LOLA 全球地形":solution.surface.name;
    return [solverLabel(opts),modes[opts.mode],anchors,terrain,constraints];
  }
  function referenceLabel(opts){
    const terrain=opts.surface_model==="lola128"?"LOLA 地形":
      Number.isInteger(opts.surface_index)?"第 "+(opts.surface_index+1)+" 景地形":"相机自带地形";
    const anchors=Array.isArray(opts.anchors)?opts.anchors:[];
    const anchor=anchors.length===1?"锚景 "+(anchors[0]+1):anchors.length?"指定 "+anchors.length+" 个锚景":"自动锚景";
    return terrain+" · "+anchor;
  }
  function comparison(s,job,data,box){
    const others=s.jobs.filter(j=>j.id!==job.id&&j.status==="succeeded"&&j.version===job.version);
    if(!others.length)return;
    const panel=node("details"),row=node("div",undefined,"cn-row jnt-line");
    const select=node("select"),out=node("div");
    panel.id="jnt-compare";out.id="jnt-comparison";select.id="jnt-other";
    select.setAttribute("aria-label","对照相机解");
    // History only records the input settings. The server checks the actual surface and projection.
    const sameSetup=j=>["surface_model","surface_index","projection"].every(k=>
      (j.options[k]??null)===(data.options[k]??null));
    others.sort((a,b)=>Number(sameSetup(b))-Number(sameSetup(a)));
    for(const j of others)select.append(option(label(j),j.id));
    const note=node("p","","muted");
    const held=!!(data.tracks?.tune||data.tracks?.check);
    const compare=btn("比较相同留出点",async()=>{
      const other=select.value;
      compare.disabled=select.disabled=true;
      out.replaceChildren(node("p","正在匹配留出轨迹与对应景…"));
      try{
        const otherData=await s.call("/"+other);
        if(!live(s)||!panel.isConnected||other!==select.value)return;
        note.hidden=true;
        const a=solutionBasis(data),b=solutionBasis(otherData);
        out.replaceChildren(s.table(["方案","模型","分组","各组锚景","形状面","约束"],[["当前",...a],["对照",...b]]));
        const anchors=x=>JSON.stringify(x.groups.map(g=>[g.anchor,g.ids]));
        if(anchors(data)!==anchors(otherData))out.append(node("p","锚景或分组设置不同。固定基准和组内约束可能影响结果，请同时核对两版共同地物的分布。","warning"));
        if(!!data.options.height!==!!otherData.options.height)
          out.append(node("p","月固平移固定锚相机和各景姿态，允许地面点移动。Jigsaw 姿态解固定锚景及其关联地面点。模型差异会影响误差，不能只归因于高程约束。","muted"));
        else if(data.options.height)
          out.append(node("p","两版都固定锚相机与姿态。请核对控制组、运动自由度、权重和初值，不能用控制组高差代替独立精度。","muted"));
        if(otherData.stale||data.stale)out.append(node("p","存在来源变化，本次仅比较冻结的历史记录。","warning"));
        if(!held)return;
        const result=await s.call("/"+job.id+"/compare",{other});
        if(!live(s)||!panel.isConnected||other!==select.value)return;
        if(!result.length){out.append(node("p","两版没有可比的留出点，仅能核对设置。","warning"));return;}
        const sensors={all:"全部",cross:"跨源",shadowcam:"ShadowCam",nac:"NAC"};
        const table=s.table(["用途 / 范围","共同 / 总数","景 / 对","两版各缺","当前 RMSE","对照 RMSE","当前均衡平移"],result.map(r=>[
          (r.purpose==="check"?"终检":"调参")+" · "+sensors[r.sensor],fmt(r.common)+" / "+fmt(r.total),
          r.scenes+" / "+r.pairs,r.absent.join(" / "),fmt(r.first.rmse),fmt(r.second.rmse),
          r.baseline.n===r.common?fmt(r.baseline.rmse):"—"]));
        out.append(node("p","相对平面差 · 米。各行仅用两个版本都能投影的同一批对应点。无共同点或平移对照不完整时显示 —。终检仅用于检验，不参与调参。","muted"),table);
        for(const r of result)if(r.sensitivity)
          out.append(sensitivity(s.table,r.sensitivity,"当前","对照",String,sensors[r.sensor]));
        if(!result.some(r=>r.sensitivity))out.append(node("p","没有两版均可定位的调参对，无法检查逐景排除后的变化。","muted"));
      }catch(error){
        if(live(s)&&panel.isConnected&&other===select.value){
          const mismatch=error.message.includes("投影或形状面版本有差异");
          out.append(node("p",mismatch?"投影或形状面版本有差异。可改选相同基准的版本，或点「沿用参数」后只改要对比的选项。":error.message,"warning"));
        }
      }finally{compare.disabled=select.disabled=false;}
    });
    compare.id="jnt-run-compare";
    select.onchange=()=>{
      out.replaceChildren();
      note.hidden=false;
      const chosen=others.find(j=>j.id===select.value);
      const same=chosen&&sameSetup(chosen);
      compare.textContent=!held?"核对设置":same?"比较相同留出点":"核对设置与可比性";
      note.textContent=!held?"本版没有留出点，可核对两版的锚景、地形和约束。":
        same?"优先列出地形与投影设置相同的版本，比较时会核对实际基准。":
        "两版的地形或投影设置不同。仅当实际地形和投影一致时，才比较留出点。";
      select.title=chosen?label(chosen):"";
    };
    select.onchange();
    row.append(node("span","对照"),select,compare);
    panel.append(node("summary","对比其他相机版本"),row,note,out);
    box.append(panel);
  }
  function label(j){
    return j.id.slice(0,8)+" · "+states[j.status]+" · "+referenceLabel(j.options)+" · "+
      modes[j.options.mode]+" · "+solverLabel(j.options)+" · "+new Date(j.created_at).toLocaleString("zh-CN",{hour12:false});
  }
  function originalPairs(s,data,box){
    if(data.dem_recipe_issue){
      box.append(node("p","无法按原组合继续。"+data.dem_recipe_issue,"warning"));
      return;
    }
    const recipe=data.dem_recipe;
    if(!recipe||s.data.stale||data.stale)return;
    const backups=recipe.pairs.filter(r=>r.backup_for!=null).length;
    const count=recipe.pairs.length;
    const liveVersion=()=>live(s)&&s.results&&s.result===data&&el("history").value===data.binding.id;
    const use=btn("按原组合批量生成 DEM（"+count+" 对）",()=>action(s,async()=>{
      if(!liveVersion())return;
      const refreshed=await s.call("/"+data.binding.id);
      if(!liveVersion())return;
      if(refreshed.stale||refreshed.dem_recipe_issue||!refreshed.dem_recipe||
         Object.keys(data.binding).some(k=>refreshed.binding?.[k]!==data.binding[k])||
         JSON.stringify(refreshed.dem_recipe)!==JSON.stringify(recipe))
        throw Error(refreshed.dem_recipe_issue||"原组合、相机或控制网版本已变化，请重新打开平差结果。");
      const used=await window.productionUI.useDemRecipe(refreshed,liveVersion);
      if(!live(s))return;
      if(used)dialog.close();
      else if(liveVersion())hint("已取消带入。原组合保留在本版控制网中。");
    }));
    use.id="jnt-use-recipe";use.className="primary";
    const line=node("div",undefined,"cn-row jnt-line");
    const area=window.productionUI.partitionScope?.()?"带入后核对已选分区":
      current.region?"带入后核对出图范围":"未划研究区，按影像范围出图";
    line.append(use,node("span",recipe.files.length+" 景 · 主对 "+(count-backups)+" · 备用 "+backups+
      "。"+area+(count>1?"，检查方案后可选「批量生成并融合」。":"，检查方案后运行。"),"muted"));
    box.append(line);
  }
  function downstream(s,data){
    const box=node("details"),mode=node("select"),tools=node("div",undefined,"cn-row jnt-line");
    const currentVersion=()=>live(s)&&s.results&&s.result===data&&el("history").value===data.binding.id;
    async function send(selected,target,version=null,valid=currentVersion){
      if(!valid())return;
      const used=await window.productionUI.useSolution(selected.map(c=>c.image_id),target,data.binding,selected,null,version,valid);
      if(!live(s))return;
      if(used!==false)dialog.close();
      else if(currentVersion())hint("已取消带入，本次选择已保留。");
    }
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
      const target=mode.value,chosen=checks.map(c=>c.checked);
      action(s,()=>send(selected,target,null,()=>currentVersion()&&target===mode.value&&checks.every((c,i)=>c.checked===chosen[i])));
    });
    go.className="primary";go.id="jnt-use";
    function update(){
      const n=checks.filter(i=>i.checked).length;
      const grouping=window.productionUI.partitionScope?.()?"本次处理已选分区，带入后请核对范围并组对。":
        current.region?"下一步可按改正相机智能选片、手动组对或导入已有方案。":
        "未划研究区，可带入影像处理组对，按影像范围出图。";
      notice.textContent=mode.value==="multi"?"已选 "+n+" 景。"+grouping+"仅用于控制的桥接景可不分配。":"已选 "+n+" 景，按表中顺序带入。可在影像处理调整左右片，不会自动运行。";
      go.disabled=n<(mode.value==="multi"?2:1);
    }
    mode.onchange=update;
    tools.append(mode,btn("全选",()=>{checks.forEach(i=>i.checked=true);update();}),
      btn("按条件选择",()=>window.imagePicker.checklist({title:"按条件选择平差影像",unit:"景",changed:update,
        items:data.cameras.map((c,i)=>({box:checks[i],name:name(s,c.index)+" "+c.product_id,
          kind:c.sensor==="nac"?"NAC":"ShadowCam",state:"解算组 "+(c.group+1)}))})),
      btn("清空",()=>{checks.forEach(i=>i.checked=false);update();}),go);
    const saved=btn("按已保存组片批量生产 DEM",()=>action(s,async()=>{
      if(!currentVersion())return;
      const plan=await api("tasks/"+s.tid+"/analysis/smart-plan");
      if(!currentVersion())return;
      const result=window.pairBatchUI.automatic(plan,data.cameras);
      if(!result.added.length)return hint(result.reason||"请先保存立体组片方案。",true);
      const ids=new Set(result.added.flatMap(r=>[r.left,r.right]));
      // A split plan was identified using this complete camera set, including
      // control-only bridges. Keep it for the second, version-bound lookup.
      const selected=window.pairBatchUI.oversized(plan)?data.cameras:data.cameras.filter(c=>ids.has(c.image_id));
      if(new Set(selected.map(c=>c.group)).size!==1)return hint("像对分属不同解算组，请分别处理。",true);
      await send(selected,"multi",plan.version);
    }));
    saved.hidden=!current.region;
    tools.append(saved);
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
  function measureLink(s,row,stale,reviewUI){
    const open=btn(row.track,()=>s.review.open(row,[row],reviewUI));
    open.disabled=!!(stale||s.data.stale);
    open.title="打开第 "+(row.index+1)+" 景的原始量测，修改须另存版本";
    return open;
  }
  function residualReview(s,data){
    const panel=node("details"),filter=node("select"),out=node("div"),controls=node("form",undefined,"cn-row jnt-line");
    panel.id="jnt-residual-review";
    filter.setAttribute("aria-label","复核影像");
    filter.append(option("全部入网影像",""),...data.cameras.map(c=>option(name(s,c.index),String(c.index))));
    const state=node("select"),minimum=node("input"),query=node("input"),apply=node("button","筛选");
    state.append(option("全部状态","all"),option("已剔除","rejected"),option("已采用","retained"));
    state.setAttribute("aria-label","量测状态");
    minimum.type="number";minimum.min="0";minimum.step="any";minimum.placeholder="最小长度 px";
    query.type="search";query.maxLength=128;query.placeholder="地物编号";
    for(const field of [minimum,query]){
      field.setAttribute("aria-label",field.placeholder);
      field.style.width="9em";
    }
    controls.append(filter,state,minimum,query,apply);
    panel.append(node("summary","定位被剔除或残差较大的量测"),controls,out);
    const selected=new Map(),key=r=>JSON.stringify([r.track,r.index]);
    let seq=0,offset=0,last="";
    async function load(start=0){
      if(!controls.reportValidity())return;
      const criteria={state:state.value,minimum:Number(minimum.value),query:query.value.trim()};
      const signature=JSON.stringify([filter.value,criteria]);
      if(last!==signature){selected.clear();start=0;last=signature;}
      offset=start;
      const ticket=++seq;
      const valid=()=>live(s)&&panel.isConnected&&ticket===seq;
      out.replaceChildren(node("p","正在核对原始量测、相机版本和残差表…"));
      try{
        const result=await s.review.load(data.binding,filter.value===""?null:Number(filter.value),{...criteria,offset});
        if(!valid())return;
        const stale=result.stale||data.stale||s.data.stale,checks=[],nav=node("div",undefined,"cn-row jnt-line");
        const move=target=>{load(target);controls.scrollIntoView({block:"nearest"});};
        const prev=btn("上一页",()=>move(offset-result.page_size)),next=btn("下一页",()=>move(offset+result.page_size));
        prev.disabled=!offset;next.disabled=offset+result.page_size>=result.total;
        const all=btn("选中本页",()=>{for(const r of result.rows)selected.set(key(r),r);sync();});
        const clear=btn("清空选择",()=>{selected.clear();sync();});
        const warning=node("p","","warning");warning.hidden=true;
        const reviewUI={live:valid,warn:text=>{warning.textContent=text;warning.hidden=false;warning.scrollIntoView({block:"nearest"});}};
        const open=btn("",()=>{
          const batch=Array.from(selected.values());
          if(valid()&&batch.length&&!stale)s.review.open(batch[0],batch,reviewUI);
        });
        function sync(){
          for(const [box,r] of checks)box.checked=selected.has(key(r));
          all.disabled=!!stale||!checks.some(([box])=>!box.checked);
          clear.disabled=!selected.size;
          open.disabled=!!stale||!selected.size;
          open.textContent="逐条复核 "+selected.size+" 条";
        }
        function choose(r){
          const box=node("input");box.type="checkbox";box.disabled=!!stale;
          box.setAttribute("aria-label","复核第 "+(r.index+1)+" 景的 "+r.track);
          box.onchange=()=>{if(box.checked)selected.set(key(r),r);else selected.delete(key(r));sync();};
          checks.push([box,r]);return box;
        }
        const range=result.total?`${offset+1}–${offset+result.rows.length} / ${result.total}`:"无匹配量测";
        nav.append(prev,node("span",range),next,node("span",undefined,"spacer"),all,clear,open);
        nav.append(warning);
        out.replaceChildren(node("p",`所选影像共剔除 ${result.rejected} 条，采用 ${result.retained} 条。先列剔除，各按残差长度降序。点击景号看支撑，点击地物看原像。可跨页勾选，切换筛选条件会清空选择。另存修改后请按新版本重新平差。`),nav);
        if(result.rows.length)out.append(s.table(["选择","景号","地物","状态","列 / 行残差（px）","长度（px）"],result.rows.map(r=>[
            choose(r),
            btn((r.index+1)+(r.anchor?" · 锚":""),()=>s.sceneSupport(r.index,data.binding)),
            measureLink(s,r,stale,reviewUI),r.rejected?"剔除":"采用",
            fmt(r.dx,5)+" / "+fmt(r.dy,5),fmt(r.length,5)])));
        sync();
      }catch(error){if(valid())out.replaceChildren(node("p",error.message,"warning"));}
    }
    panel.ontoggle=()=>{if(panel.open)load(offset);};
    controls.onsubmit=e=>{e.preventDefault();load();};
    filter.onchange=state.onchange=()=>load();
    return panel;
  }
  function rayGeometry(data,box,tune=false){
    const g=tune?data.diagnostics.tune_geometry:data.diagnostics.fit_geometry;
    // Old versions have no paired result. Do not infer it from residuals or other solutions.
    if(!g||!data.options||typeof data.options!=="object"||"height" in data.options||
       data.cameras.length!==2||data.groups.length!==1||!Array.isArray(g.products)||
       g.products.length!==2||g.products[0]===g.products[1]||!g.products.every((id,i)=>id&&
         data.cameras.some(c=>c.index===i&&c.group===0&&c.correction==="embedded_jigsaw"&&c.product_id===id)))return;
    const {n,total,rejected,unmatched,degenerate}=g;
    if(![n,total,rejected,unmatched,degenerate].every(v=>Number.isSafeInteger(v)&&v>=0)||
       !total||n+rejected+unmatched+degenerate!==total||
       (tune&&(!Number.isSafeInteger(data.tracks?.tune)||total>data.tracks.tune||rejected)))return;
    const exclusions=[rejected&&"量测剔除 "+fmt(rejected),unmatched&&"记录不全或不符 "+fmt(unmatched),
      degenerate&&"交会无效 "+fmt(degenerate)].filter(Boolean);
    const count=(tune?"双景调参留出点 ":"双景拟合点 ")+fmt(n)+" / "+fmt(total)+" 可比"+(exclusions.length?"（"+exclusions.join("，")+"）":"")+"。";
    const line=node("p",count,n?"":"warning");
    line.id=tune?"jnt-tune-geometry":"jnt-fit-geometry";
    if(n){
      const {before_gap_median_m:a,after_gap_median_m:b,height_change_median_m:dh,abs_height_change_median_m:abs}=g;
      if(![a,b,dh,abs].every(Number.isFinite)||a<0||b<0||abs<0)return;
      const delta=Math.abs(dh)<.0005?"0":(dh>0?"+":"")+fmt(dh);
      line.append("射线间距中位数 "+fmt(a)+" → "+fmt(b)+" 米。",
        node("strong","交会高程变化中位数 "+delta+" 米"),"（逐点计算平差后减平差前）。",
        fmt(Math.abs(dh))===fmt(abs)?"":"变化绝对值的中位数为 "+fmt(abs)+" 米。",
        tune?"这些点未参与本次平差，仅作内部对照。":"射线间距缩小也不能证明高程更准，请用独立高程点检验。");
    }else line.append("无法比较平差前后的交会高程，请复核原像量测和相机射线。");
    box.append(line);
  }
  function fitAdvice(data,box,residuals){
    rayGeometry(data,box);
    const d=data.diagnostics,fit=d.fit_residuals_px,byScene=d.fit_by_scene_px||{};
    const rows=data.cameras.map(c=>({index:c.index,fit:byScene[c.index],
      fixed:data.groups[c.group]?.anchor===c.index})).filter(c=>c.fit?.n>0);
    const peak=rows.reduce((top,c)=>!top||c.fit.rmse>top.fit.rmse?c:top,null);
    const ellipsoid=!data.options?.height&&data.surface.kind==="ellipsoid";
    // A pixel is a review cue only. It does not affect solver acceptance or product targets.
    const high=[fit,...rows.map(c=>c.fit)].some(x=>x?.rmse>1||x?.p95>1);
    if(!high&&!ellipsoid)return;
    const line=node("div",undefined,"cn-row jnt-line");
    line.id="jnt-fit-advice";
    const risk=high?"建议先复核原像。":"";
    const text=peak?"第 "+(peak.index+1)+" 景拟合残差最大，RMSE 为 "+fmt(peak.fit.rmse,2)+" 像元。":
      Number.isFinite(fit.p95)?"合并残差 P95 为 "+fmt(fit.p95,2)+" 像元。":"";
    const surface=ellipsoid?"锚景固定，椭球与真实地形的高差可能影响姿态。":"";
    const limit=high?"1 像元是复核提示值，成图精度需另行检验。":"";
    line.append(node("p",risk+text+surface+limit,high?"warning":"muted"));
    if(high&&residuals){
      const locate=btn("查看原像残差",()=>{
        residuals.open=true;
        residuals.querySelector("summary").focus();
        residuals.scrollIntoView({block:"start"});
      });
      locate.id="jnt-fit-locate";
      line.append(locate);
    }
    box.append(line);
  }
  function display(s,job,data){
    const box=el("detail");box.replaceChildren();
    const summary=node("div",undefined,"cn-row jnt-line");
    const reuse=btn("沿用参数",()=>{bindOptions(s,job.options);invalidate();tab(s,false);});
    reuse.hidden=!!s.data.stale;
    const surface=data.options?.surface_model==="lola128"?"LOLA 全球地形（约 237 米/格）":data.surface.name;
    const quality=node("span",surface+" · 拟合残差 RMSE "+fmt(data.diagnostics.fit_residuals_px.rmse)+" px","muted");
    quality.title=data.surface.name;
    summary.append(node("strong",data.cameras.length+" 景 · "+data.groups.length+" 组"),quality,
      node("span",undefined,"spacer"),reuse);
    if(s.sceneSupport&&data.exports?.["measurements.csv"]){
      const locations=btn("原图支撑对比",()=>s.sceneSupport(data.cameras[0].index,data.binding));
      locations.id="jnt-original";summary.insertBefore(locations,summary.lastChild);
      const graph=btn("平差前后连接图",()=>s.connectivity(data.binding));
      graph.id="jnt-connectivity";summary.insertBefore(graph,locations);
    }
    box.append(summary);
    if(s.data.stale_images?.length)box.append(window.controlUI.sourceReview(s.data));
    else if(data.stale||s.data.stale)box.append(node("p",(data.stale||"来源影像需要核对")+"，仅供查看。","warning"));
    const residuals=s.review&&data.exports?.["measurements.csv"]?residualReview(s,data):null;
    fitAdvice(data,box,residuals);
    originalPairs(s,data,box);
    if(!data.stale&&!s.data.stale)box.append(downstream(s,data));
    if(data.options?.height)heightReport(s,job,data,box);
    diagnostics(s,data,box);
    comparison(s,job,data,box);
    if(residuals)box.append(residuals);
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
    versions.append(node("summary","逐景改正与留出支撑"));
    if(data.diagnostics.fit_by_scene_px){
      versions.append(node("p","仅统计采用的拟合量测。P95 表示约 95% 的残差长度不超过该值，锚景也计入合并统计。","muted"),
        s.table(["影像","拟合量测","原像 RMSE / px","P95 / px"],data.cameras.map(c=>{
          const row=data.diagnostics.fit_by_scene_px[c.index];
          return [name(s,c.index)+(data.groups[c.group]?.anchor===c.index?"（锚景）":""),fmt(row?.n||0),
            fmt(row?.rmse),fmt(row?.p95)];
        })));
    }
    versions.append(s.table(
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
      if(job.review&&s.review){
        const links=node("div",undefined,"cn-row jnt-line");
        for(const i of job.review.scenes)links.append(btn("第 "+(i+1)+" 景支撑",()=>s.sceneSupport(i)));
        box.append(links);
        if(job.review.measures.length)box.append(node("p","定位失败时涉及的量测（最多 25 条）。仅供原图复核，未启用相机解。","muted"),
          s.table(["景号","地物"],job.review.measures.map(r=>[r.index+1,measureLink(s,r)])));
      }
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
      if(s.preferred?.id===id&&s.preferred.sha256&&s.preferred.sha256!==data.binding?.solution_sha256)
        throw Error("相机解与任务总览记录的版本不符，请刷新检查。");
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
    nextHint(s);
  }
  async function refresh(s,initial=false){
    if(!live(s))return;
    clearTimeout(s.timer);
    const seq=++s.seq;
    try{
      const jobs=await s.call();
      if(!live(s)||seq!==s.seq)return;
      const previous=s.running,otherBefore=s.other;
      s.historyReady=true;s.readError="";
      s.jobs=jobs.filter(j=>j.version===s.data.version);
      s.running=s.jobs.find(active);
      const other=s.other=jobs.find(j=>active(j)&&j.version!==s.data.version);
      if(initial||previous&&!s.running){
        s.stopping=false;
        const selected=initial?s.preferred?.id:s.results?el("history").value:null;
        const exact=selected&&s.jobs.find(j=>j.id===selected);
        if(selected&&(!exact||(initial&&s.preferred?.sha256&&s.preferred.sha256!==exact.solution_sha256))){
          tab(s,false);
          hint("指定的相机解已变化或不可用，请返回任务总览刷新检查。",true);
        }else{
          const review=initial&&!s.preferred&&!s.running&&!other&&!s.data.stale&&pending?.task===s.tid;
          tab(s,!review&&s.jobs.length>0,selected||s.running?.id||previous?.id);
          if(review&&document.activeElement===el("close"))el("pwf").querySelector("button").focus();
        }
      }else if(s.running){
        nextHint(s);
        if(s.results&&el("history").value===s.running.id)inspect(s);
        buttons(s);
      }else if(otherBefore||other){
        buttons(s);nextHint(s);
      }
    }catch(error){
      if(!live(s)||seq!==s.seq)return;
      s.historyReady=false;s.readError="平差记录未能刷新。"+error.message;
      buttons(s);nextHint(s);
    }
    if(live(s)&&seq===s.seq&&s.historyReady&&(s.running||s.other))s.timer=setTimeout(()=>refresh(s),1200);
  }
  el("read-again").onclick=()=>{
    const s=session;
    if(!s||s.busy||!s.readError)return;
    el("close").focus();
    s.readError="";buttons(s);nextHint(s);
    refresh(s,true).then(()=>{
      if(!live(s)||document.activeElement!==el("close"))return;
      const next=el(s.readError?"read-again":s.results?"history":"preview");
      (next.disabled?el("close"):next).focus();
    });
  };
  el("history").onchange=()=>{buttons(session);nextHint(session);inspect(session);};
  el("records").onclick=()=>tab(session,true,session.running?.id);
  el("setup").onclick=()=>tab(session,false);
  el("close").onclick=()=>dialog.close();
  dialog.onclose=()=>{
    if(dialog.open)return;
    window.jointSupport.close();window.controlSupport.close();window.connectivityUI.close();
    clearTimeout(session?.timer);session=null;
  };
  function open(data,call,download,table,sceneSupport,connectivity,preferred=null,review=null){
    const s=session={data,call,download,table,sceneSupport,connectivity,preferred,review,tid:current.id,jobs:[],timer:null,seq:0,ticket:0,laserTicket:0};
    if(data.images.some(image=>!/\.cub$/i.test(image.name)||image.space&&image.space!=="unprojected_cube"))
      s.unavailable="平差需要未投影的相机 CUB。请在影像处理初始化相机，用对应原像重新构网。";
    else if(!data.summary.kept)s.unavailable="请回控制网补充同名点，形成影像间的直接连接。";
    el("version").textContent=data.images.length+" 景 · 量测版本 "+data.version.slice(0,8);
    el("surface").replaceChildren(option("检查各景地形一致性",""),...data.images.map((image,i)=>option("统一使用 "+name(s,i),i)));
    bindOptions(s,null);
    el("review").replaceChildren();el("detail").replaceChildren();
    for(const d of el("form").querySelectorAll("details"))d.open=false;
    showOffer(current.id);
    dialog.showModal();tab(s,false);refresh(s,true);
  }
  let pending=null;
  function clearOffer(){
    pending=null;
    for(const box of [$("cn-pwf"),el("pwf")]){
      box.hidden=true;
      box.querySelector("span").textContent="";
      box.querySelector("button").onclick=null;
    }
  }
  function showOffer(task,describe){
    if(!pending)return;
    if(pending.task!==task)return clearOffer();
    const bar=$("cn-pwf"),box=el("pwf");
    if(describe||bar.hidden){
      const [hint,target]=describe?describe():["请到控制网核对量测版本。","history"];
      const note=bar.querySelector("span");
      note.tabIndex=-1;note.setAttribute("role","status");
      const text=pending.step+" · "+Object.keys(pending.values).length+" 项参数待核对。"+hint;
      if(note.textContent!==text)note.textContent=text;
      bar.querySelector("button").onclick=()=>{
        clearOffer();
        const next=$("cn-"+target);
        (next&&!next.disabled?next:$("cn-build-tab")).focus();
      };
    }
    bar.hidden=box.hidden=false;
    const detail="来自 "+pending.step+" · "+pending.list+"。请另核对锚景、量测及形状面。";
    if(box.querySelector("span").textContent!==detail)box.querySelector("span").textContent=detail;
    box.querySelector("button").onclick=()=>{
      if(!pending||pending.task!==current?.id||!session||session.tid!==current.id||
          !live(session)||session.results||box.querySelector("button").disabled)return;
      if(!confirm("应用到此量测版本的新建 Jigsaw 方案？将重置表单，未提供的值使用工作台默认设置。请重新选择锚景和形状面。"))return;
      bindOptions(session,pending.values);
      el("advanced").open=el("reference").open=true;
      invalidate();clearOffer();
      hint("已应用流程参数。请核对锚景、形状面和展开的姿态参数，再检查方案。");
      el("anchors").focus();
    };
  }
  const keys={MAXITS:"max_iterations",SIGMA0:"tolerance",CAMERA_ANGLES_SIGMA:"angles_sigma",
    REJECTION_MULTIPLIER:"rejection_multiplier",TWIST:"twist",OUTLIER_REJECTION:"reject"};
  const hasValues=params=>Object.entries(params).some(([key,raw])=>Object.hasOwn(keys,key.toUpperCase())&&String(raw??"").trim());
  function offer({step,params}){
    // 只映射专页可表达的姿态解算参数。新方案重新建立工作相机、关联地形及量测。
    const values={},list=[],skipped=[];
    const expected={CAMSOLVE:["angles"],SPSOLVE:["none"],OVEREXISTING:["yes","true"],RADIUS:["no","false"]};
    for(const [key,raw] of Object.entries(params)){
      const name=key.toUpperCase(),value=String(raw).trim(),field=Object.hasOwn(keys,name)&&keys[name];
      if(typeof raw==="string"&&!value){skipped.push(key);continue;}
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
    const go="文件、量测、相机和写入指令不会传入。";
    if(!list.length){
      if(!confirm("没有能直接映射的姿态参数。"+go+(pending?"将取消上次待核对参数。":"")+"仅前往控制网吗？"))return false;
      clearOffer();return true;
    }
    if(!confirm("准备带入 "+list.join("、")+(skipped.length?"\n未带入 "+skipped.join("、"):"")+"\n"+go+
        (pending?"将替换上次待核对参数。":"")+"到控制网核对后再应用，继续吗？"))return false;
    pending={task:current.id,step,values,list:list.join("、")};
    return true;
  }
  window.jointUI={open,offer,showOffer,hasValues,clearOffer,sensitivity,close(){if(dialog.open)dialog.close();}};
})();
