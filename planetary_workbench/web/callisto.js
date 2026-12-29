"use strict";
// 木卫四目录以一景为选择单位。保存的清单以完整归档路径为单位，由后台生成和核验。
(() => {
  const sites=[
    {id:"usgs",name:"USGS 全球影像镶嵌图",scale:"1 km",type:"GeoTIFF"},
    {id:"Doh",name:"Doh",scale:"85 m",e:218.6,y:30.6},
    {id:"Har",name:"Har",scale:"140 m",e:2,y:-3.5},
    {id:"Tindr",name:"Tindr",scale:"140 m",e:4.5,y:-2.3}
  ];
  const sources={
    classification:"https://fdp.astrogeology.usgs.gov/fdp/jupiter/",
    package:"https://doi.org/10.6084/m9.figshare.25199435",
    article:"https://ntrs.nasa.gov/citations/20240015919",
    models:"https://www.hou.usra.edu/meetings/lpsc2026/pdf/1720.pdf",
    terrain:"https://meetingorganizer.copernicus.org/EPSC-DPS2025/EPSC-DPS2025-1093.html",
    craters:"https://iopscience.iop.org/article/10.3847/PSJ/ad61dd",
    spectral:"https://doi.org/10.17189/4sq6-x165",
    archive:"https://planetarydata.jpl.nasa.gov/img/data/go-j_jsa-ssi-2-redr-v1.0/go_0023/index/"
  };
  const references=[
    ["全球形状与 Valhalla 地形","控制点与边缘轮廓模型，含区域立体地形图。未找到公开的全球连续 DEM 栅格。","LPSC 2026，1720","models"],
    ["Asgard 与暗色平原","Asgard 的明暗恢复地形缺少立体控制。暗色平原的高分辨率地形见会议图 1b。","EPSC 2025，1093","terrain"],
    ["撞击坑剖面","48 个坑的形态参数和典型高程剖面，可用于比较坑深。","Bray 与 Schenk，2024","craters"],
    ["局部 DEM 与配准影像","Doh、Har、Tindr 的光度测斜方法和影像尺度见论文表 1。","White 等，2025","article"],
    ["NIMS 高光谱图","伽利略号近红外多波段数据，包含配准和未配准版本。","NASA PDS 数据包","spectral"],
    ["Galileo SSI 原始影像","本地目录取自 PDS 的累计索引，目标名称为 CALLISTO。","PDS 索引与字段说明","archive"]
  ];
  const wrap=x=>((x%360)+360)%360;
  const located=r=>Number.isFinite(r?.e)&&Number.isFinite(r?.y);
  function inside(r,b){
    if(!located(r)||r.y<b.south||r.y>b.north)return false;
    const x=wrap(r.e+180)-180;
    const contains=v=>b.west>b.east?v>=b.west||v<=b.east:v>=b.west&&v<=b.east;
    return contains(x)||(x===-180&&contains(180));
  }
  const missions={SSI:"伽利略 SSI",VG1:"旅行者 1 号 ISS",VG2:"旅行者 2 号 ISS",CO:"卡西尼 ISS",
    LORRI:"新视野号 LORRI",MVIC:"新视野号 MVIC",NIMS:"伽利略 NIMS",JUNO:"朱诺号 JunoCam（同框候选）"};
  const pairDefaults={minOverlap:30,minAngle:5,maxAngle:60,maxRatio:8,maxLight:90};
  const defaults=()=>({source:"",spatial:"footprint",onlyFoot:false,maxInc:null,maxEm:null,maxPhase:null,
    filter:"",from:"",to:"",custom:null,pairs:false,pair:null,...pairDefaults});
  // 足迹及公共区域均是已按 ±180° 切开的 MultiPolygon。逐环处理窗口间空洞。
  function intersects(parts,b){
    if(!parts?.length)return false;
    const {west:w,east:e,south:y,north:z}=b;
    if(w>e)return intersects(parts,{...b,east:180})||intersects(parts,{...b,west:-180});
    return parts.some(poly=>{
      let inside=false;
      for(const ring of poly){
        for(let n=1;n<ring.length;n++){
          const [x1,y1]=ring[n-1],[x2,y2]=ring[n];
          if(x1>=w&&x1<=e&&y1>=y&&y1<=z)return true;
          if((y1>y)!==(y2>y)&&w<x1+(x2-x1)*(y-y1)/(y2-y1))inside=!inside;
          if(Math.max(x1,x2)<w||Math.min(x1,x2)>e||Math.max(y1,y2)<y||Math.min(y1,y2)>z)continue;
          if(x1===x2||y1===y2)return true;
          const a=(w-x1)/(x2-x1),c=(e-x1)/(x2-x1),d=(y-y1)/(y2-y1),f=(z-y1)/(y2-y1);
          if(Math.max(0,Math.min(a,c),Math.min(d,f))<=Math.min(1,Math.max(a,c),Math.max(d,f)))return true;
        }
      }
      return inside;
    });
  }
  function matches(r,q){
    return !q||[r.id,r.seq,r.camera,r.product,r.filter,missions[r.src],...r.files,...r.clocks]
      .some(value=>value?.toLowerCase().includes(q));
  }
  const below=(value,upper)=>upper==null||Number.isFinite(value)&&value<=upper;
  function filtered(rows,s){
    const key=s.q.trim().toLowerCase(),limit=s.custom||s.limit,b=s.bounds;
    return rows.filter(r=>(!s.source||s.source===r.src)&&(!s.onlyFoot||r.foot?.length)&&
      (!limit||Number.isFinite(r.x)&&Number.isFinite(r.z)&&Math.max(r.x,r.z)<=limit)&&
      below(r.imax??r.i,s.maxInc)&&below(r.omax??r.o,s.maxEm)&&below(r.a,s.maxPhase)&&
      (!s.filter||r.filter?.toLowerCase().includes(s.filter.toLowerCase()))&&
      (!s.from||r.time.slice(0,10)>=s.from)&&(!s.to||r.time.slice(0,10)<=s.to)&&
      (!b||(s.spatial==="footprint"?intersects(r.foot,b):inside(r,b)))&&matches(r,key));
  }
  function candidates(index,images,s){
    const rows=filtered(images,{...s,q:"",bounds:null,onlyFoot:true});
    const allowed=new Map(rows.map(r=>[r.id,r])),key=s.q.trim().toLowerCase();
    return index.filter(p=>allowed.has(p.left)&&allowed.has(p.right)&&
      p.overlap>=s.minOverlap&&p.angle>=s.minAngle&&p.angle<=s.maxAngle&&p.ratio<=s.maxRatio&&p.illum<=s.maxLight&&
      (!key||matches(allowed.get(p.left),key)||matches(allowed.get(p.right),key))&&
      (!s.bounds||intersects(p.common,s.bounds)));
  }
  const fileCount=rows=>rows.reduce((n,r)=>n+r.files.length,0);
  const viewDefaults=()=>({scene:"globe",az:246,tilt:12,mag:1,proj:"center",lon:"E",grid:false,mask:true});
  function workspace(){
    return {...defaults(),page:"data",tab:"product",product:"Doh",q:"",limit:0,bounds:null,focus:null,offset:0,picks:new Set(),
      camera:viewDefaults(),sync:null,manifest:null,job:null,transfer:false,network:"direct",directory:"",path:"",kind:"auto"};
  }
  const routes={direct:"直连（不走 VPN）",system:"跟随系统（可能走 VPN）"};
  const routeHints={
    direct:"使用 Wi-Fi 或有线网卡，归档站可见直连出口 IP。直连不可用时不会自动切换线路。",
    system:"若系统通过 VPN 访问归档站，本批下载会消耗 VPN 流量。"
  };
  function routeInfo(job){
    // 加入线路选项前的木卫四批次均跟随系统。
    const current=job.network==="direct"?"direct":"system";
    const devices=current==="direct"?[...new Set(job.files.filter(f=>!f.reused&&f.network_device).map(f=>f.network_device))]:[];
    const switching=job.request==="switch:direct"||job.request==="switch:system";
    const live=job.status==="running"&&job.live_controls&&!job.request&&job.mode==="download";
    const choose=["paused","cancelled","interrupted","failed"].includes(job.status)&&job.mode!=="verify";
    let text="下载线路 · "+routes[current];
    if(devices.length)text+=" · 网卡 "+devices.join("、");
    if(switching)text+=" · 正在切换至"+routes[job.request.slice(7)];
    return {current,text,switching,choose,switchTo:live?(current==="direct"?"system":"direct"):null};
  }
  const amount=n=>!Number.isFinite(n)?"未知":n<1024?n+" B":n<1048576?(n/1024).toFixed(1)+" KiB":(n/1048576).toFixed(1)+" MiB";
  function batchRate(job,samples,now=Date.now()){
    const live=job.status==="running"||job.status==="queued";
    if(!live||job.request||job.mode!=="download")samples.length=0;
    if(job.request||job.mode!=="download")return "";
    const files=job.files.filter(f=>!f.reused);
    const bytes=files.reduce((n,f)=>n+Math.max(0,f.downloaded_bytes-(f.resumed_bytes||0)),0);
    const speed=bps=>amount(Math.round(bps))+"/s";
    if(job.status==="completed"){
      // 暂停、手动重试后无法从批次起止时间得出实际下载时长。
      const elapsed=Date.parse(job.updated_at)-Date.parse(job.created_at);
      return job.attempts===1&&elapsed>0&&bytes>0&&!files.some(f=>f.resumed_bytes)?
        "批次均速 "+speed(bytes*1000/elapsed):"";
    }
    if(!live)return "";
    const active=files.filter(f=>f.status==="downloading");
    const items=[],range=active.find(f=>Number.isInteger(f.range_connections));
    if(range){
      // 分段落盘只记录连续前缀，使用下载器对所有分段的统计，避免突跳。
      samples.length=0;
      if(range.range_connections>1)items.push(range.range_connections+" 个连接");
      if(range.stream_speed>0&&Math.abs(now-range.stream_sampled_at*1000)<5000)
        items.push("分段均速 "+speed(range.stream_speed));
      return items.join(" · ");
    }
    // 小文件可能在相邻两次轮询之间传完。按整批新增字节采样，排除复用和续传前缀。
    const last=samples.at(-1);
    if(last&&(last.id!==job.id||last.attempts!==job.attempts||last.network!==job.network||bytes<last.bytes||now<last.time))samples.length=0;
    while(samples.length&&now-samples[0].time>6000)samples.shift();
    if(!samples.length||now-last.time>=800)samples.push({id:job.id,attempts:job.attempts,network:job.network,time:now,bytes});
    const first=samples[0],latest=samples.at(-1);
    if(job.status==="queued")return "";
    if(active.length>1)items.push("并行下载 "+active.length+" 个文件");
    if(latest.bytes>first.bytes&&(active.length||files.some(f=>f.status==="pending")))
      items.push("近期均速 "+speed((latest.bytes-first.bytes)*1000/(latest.time-first.time)));
    return items.join(" · ");
  }
  if(typeof module!=="undefined"&&module.exports){
    module.exports={filtered,inside,intersects,candidates,fileCount,workspace,batchRate,routeInfo};
    return;
  }
  const batchSize=10;
  const states={
    completed:"已完成",waiting:"等待中",queued:"排队中",running:"传输中",paused:"已暂停",failed:"失败",
    interrupted:"已中断",cancelled:"已取消",pending:"待传输",downloading:"下载中",
    checking:"核验中",publishing:"保存中",reconnecting:"等待重连",retry_queued:"等待重试",
    verified:"已核验",unverified:"待核验",missing:"缺失",changed:"已变化"
  };
  const kinds={auto:"自动识别",dem:"局部 DEM",mosaic:"影像镶嵌图",figshare:"Figshare 数据包",ssi:"Galileo SSI 原片",unknown:"未知类型"};
  const isRunning=job=>["queued","running"].includes(job.status);
  const date=s=>new Date(s).toLocaleString("zh-CN",{hour12:false});
  const angle=x=>Number.isFinite(x)?Number(x.toFixed(3))+"°":"—";
  const scale=x=>Number.isFinite(x)?Number(x.toFixed(3)):"—";
  const get=(path,payload)=>payload===undefined?api("callisto/"+path):api("callisto/"+path,"POST",payload);
  const sessions=new Map();
  let root,globe,catalog,live=false,locked=false,epoch=0,pollTimer,pollTicket=0;
  let task=null,s,scenes,shown=[],boxMode=false,returnScene=null,dialog,pending;
  let images=[],pairIndex,pairList=[],extension;
  const el=id=>root.querySelector("#ca-"+id);
  const visible=()=>live&&root&&!root.hidden;
  const tell=(text,error=false)=>{if(visible())window.PlanetaryView?.notify("木卫四"+(task?" · "+task.name:"")+"　"+text,error)};
  function problem(error){
    const message=error.message||String(error);
    if(dialog?.open){el("problem").textContent=message;return}
    el("error").textContent=message;
    tell(message,true);
  }
  function button(message,action,style="",value=""){
    const b=node("button",message,style);b.type="button";
    b.dataset.ca=action;
    if(value)b.dataset.value=value;
    return b;
  }
  function link(label,key){
    const a=node("a",label);a.href=sources[key];a.target="_blank";a.rel="noopener noreferrer";
    a.title="在浏览器中打开 "+a.href;
    return a;
  }
  function line(...items){
    const row=node("div",undefined,"ca-line");
    row.append(...items);return row;
  }
  function detail(title,children){
    const d=node("details");
    d.append(node("summary",title),...children);return d;
  }
  function facts(pairs){
    const dl=node("dl");
    for(const [label,value] of pairs)dl.append(node("dt",label),node("dd",String(value)));
    return dl;
  }
  function table(headers,items,describe){
    const wrap=node("div",undefined,"table-wrap");
    const t=node("table"),head=t.createTHead().insertRow(),body=t.createTBody();
    for(const text of headers)head.append(node("th",text));
    for(const item of items){
      const tr=body.insertRow();
      for(const v of describe(item,tr))tr.insertCell().append(v??"—");
    }
    wrap.append(t);return wrap;
  }
  function options(select,items,value){
    select.replaceChildren(...items.map(([key,name])=>new Option(name,key)));
    select.value=value;
  }
  function setup(container){
    root=container;
    root.classList.add("ca-workspace");
    root.innerHTML=`
      <nav class="task-nav ca-nav" aria-label="木卫四任务模块">
        <button type="button" data-ca="tasks" data-icon="switch" title="切换木卫四任务 (Ctrl+K)"><span id="ca-task"></span></button>
        <button type="button" data-ca="new" data-icon="plus" title="新建木卫四任务 (Ctrl+N)">新建任务</button>
        <h2>木卫四</h2>
        <button data-ca="page" data-value="home" data-icon="flow">任务总览</button>
        <button data-ca="page" data-value="data" data-icon="globe">木卫四数据</button>
        <button data-ca="page" data-value="download" data-icon="download">下载管理<span id="ca-count"></span></button>
        <button data-ca="page" data-value="local" data-icon="folder">本地输入</button>
      </nav>
      <div id="ca-main">
        <div id="ca-error" role="alert"></div>
        <section id="ca-data">
          <div class="ca-tabs" role="group" aria-label="木卫四数据">
            <button data-ca="tab" data-value="product">局部 DEM 与底图</button>
            <button data-ca="tab" data-value="ssi">影像检索</button>
            <button data-ca="tab" data-value="papers">研究资料</button>
            <small id="ca-version" class="muted"></small>
          </div>
          <div id="ca-filter" class="ca-line" hidden>
            <select id="ca-source" aria-label="探测器与载荷"></select>
            <input type="search" id="ca-q" maxlength="120" aria-label="检索影像" placeholder="影像编号、序列、文件名或时钟号">
            <select id="ca-scale" aria-label="像元间距上限"></select>
            <button data-ca="advanced" id="ca-advanced">更多条件</button>
            <button data-ca="stereo" title="按序列名称查询，不代表几何配对">C30 立体序列</button>
            <button data-ca="pairs" id="ca-pairs" aria-pressed="false">立体像对</button>
            <button data-ca="clear">清除筛选</button>
            <div id="ca-pair-settings" hidden></div>
          </div>
          <div id="ca-box-note" hidden></div>
          <div id="ca-split">
            <div id="ca-map">
              <div id="ca-tools" class="ca-line">
                <div class="ca-switch" role="group" aria-label="地图视图">
                  <button data-ca="scene" data-value="flat">二维地图</button>
                  <button data-ca="scene" data-value="globe">三维球体</button>
                </div>
                <button data-ca="compare">同尺度对比</button>
                <select id="ca-proj" aria-label="投影视图">
                  <option value="center">全球经纬度</option><option value="seam">跨 ±180°</option>
                  <option value="north">北极立体投影</option><option value="south">南极立体投影</option>
                </select>
                <label class="check"><input id="ca-grid" type="checkbox">经纬网</label>
                <label class="check" id="ca-masking" title="斜线标出无数据区"><input id="ca-mask" type="checkbox">无数据区</label>
                <select id="ca-lon" aria-label="经度读数"><option value="E">东经 0–360°</option><option value="W">西经 0–360°</option></select>
              </div>
              <div id="ca-back" class="ca-line" hidden><button data-ca="back">返回 (Esc)</button><strong>木卫四和月球同尺度对比</strong></div>
              <div id="ca-globe"></div>
              <div id="ca-mapbar" class="ca-line">
                <div id="ca-space" hidden>
                  <select id="ca-spatial" aria-label="空间筛选方式">
                    <option value="footprint">足迹相交</option><option value="point">定位点落入</option>
                  </select>
                  <button data-ca="box">框选</button>
                </div>
                <small class="muted" id="ca-legend"></small>
                <button data-ca="aim" id="ca-aim">显示选中点</button>
              </div>
            </div>
            <section id="ca-info" aria-live="polite"></section>
          </div>
          <div id="ca-results"></div>
        </section>
        <section id="ca-other" hidden></section>
      </div>
      <dialog id="ca-dialog" aria-labelledby="ca-title">
        <div class="panel-heading"><h2 id="ca-title"></h2><button data-ca="dismiss" type="button">取消</button></div>
        <p id="ca-problem" role="alert" class="error"></p><div id="ca-dialog-body"></div>
      </dialog>`;
    for(const b of root.querySelectorAll("[data-icon]"))b.prepend(window.workbenchView.icon(b.dataset.icon));
    options(el("scale"),[[0,"不限像元间距"],...[10,20,50,100,200,500,1000,2000,5000,10000].map(n=>[n,"≤ "+n+" m"])],0);
    options(el("source"),[["","全部探测器"],...Object.entries(missions)],"");
    dialog=el("dialog");
    dialog.addEventListener("cancel",ev=>{if(locked)ev.preventDefault()});
    dialog.addEventListener("close",()=>{if(!dialog.open)pending=null});
    root.addEventListener("click",click);
    root.addEventListener("input",input);
    root.addEventListener("change",change);
    document.addEventListener("keydown",shortcut);
    new ResizeObserver(()=>{
      if(visible()&&s?.page==="data"&&!returnScene)revealRow();
    }).observe(el("results"));
  }
  function refreshNav(){
    el("task").textContent=task?.name||"选择任务";
    el("task").title=task?.name||"未建立任务，可先浏览目录";
    const jobs=task?.downloads.filter(isRunning).length;
    el("count").textContent=jobs?"("+jobs+")":"";
    for(const b of root.querySelectorAll('[data-ca="page"]')){
      if(b.dataset.value===s.page)b.setAttribute("aria-current","page");
      else b.removeAttribute("aria-current");
    }
  }
  function render(){
    refreshNav();
    el("other").hidden=s.page==="data";
    el("data").hidden=s.page!=="data";
    if(s.page==="data")renderData();
    else if(s.page==="home")home();
    else if(s.page==="local")local();
    else downloads();
  }

  // 修改接口互斥，避免双击建任务或创建两次传输。轮询不得把前一个任务写回当前界面。
  function stopPolling(){clearTimeout(pollTimer);pollTicket++}
  function schedule(){
    stopPolling();
    if(!live||!task?.downloads.some(isRunning))return;
    const stamp=pollTicket,id=task.id;
    pollTimer=setTimeout(async()=>{
      try{
        const updated=await get("tasks/"+id);
        if(stamp!==pollTicket||!live)return;
        const finished=updated.downloads.find(d=>!isRunning(d)&&task.downloads.some(old=>old.id===d.id&&isRunning(old)));
        task=updated;
        refreshNav();
        if(s.page==="download"&&s.transfer)renderJob();
        if(s.page==="home")home();
        if(s.page==="local")localTable();
        if(finished)tell("传输批次 "+finished.id.slice(0,8)+" "+states[finished.status],finished.status==="failed");
      }catch(error){if(stamp===pollTicket)tell("更新传输状态失败，稍后重试。"+error.message,true)}
      if(stamp===pollTicket)schedule();
    },1600);
  }
  async function run(action){
    if(locked||!visible())return;
    stopPolling();
    locked=true;
    el("error").textContent=el("problem").textContent="";
    root.setAttribute("aria-busy","true");
    root.inert=true;
    try{await action()}
    catch(error){problem(error)}
    finally{
      root.inert=false;
      root.removeAttribute("aria-busy");
      locked=false;schedule();
    }
  }
  function applyTask(next,inherit=false){
    leaveComparison();
    const key=next?.id||"";
    if(inherit&&next&&!task){
      sessions.set(key,s);sessions.delete("");
    }
    task=next;
    if(!sessions.has(key))sessions.set(key,workspace());
    s=sessions.get(key);
    boxMode=false;
    if(task&&!s.directory)s.directory=task.default_directory||"";
    try{sessionStorage.setItem("callisto-task",key)}catch{}
    el("main").scrollTop=0;
    el("q").value=s.q;
    el("scale").value=String(s.limit);
    globe.set(s.camera);
    render();
  }
  async function open(container,taskId){
    const token=++epoch;
    live=true;
    if(!root)setup(container);
    if(!globe)globe=new PlanetGlobe(el("globe"),{
      body:"Callisto",onPick:selectMarker,onBox:boxSelected,
      onChange:v=>{if(visible()&&s){s.camera=v;tools()}},
      onError:message=>tell(message,true)
    });
    if(taskId===undefined){
      taskId=task?.id;
      if(!taskId)try{taskId=sessionStorage.getItem("callisto-task")}catch{}
    }
    el("data").hidden=el("other").hidden=true;
    el("error").textContent="";
    root.inert=true;
    try{
      catalog??=await get("catalog");
      if(!live||token!==epoch)return;
      try{extension??=await get("observations")}
      catch(e){problem(new Error("扩展影像索引不可用，仍可使用原 SSI 目录。"+e.message))}
      if(!live||token!==epoch)return;
      images=[...catalog.scenes.map(r=>({...r,src:"SSI"})),...(extension?.images||[])];
      for(const r of images)r.foot=extension?.footprints[r.id];
      scenes=new Map(images.map(r=>[r.id,r]));
      el("version").textContent=extension?"本地目录 · "+images.length+" 条 · "+Object.keys(extension.footprints).length+" 景有足迹":catalog.version;
      el("source").disabled=el("pairs").disabled=!extension;
      let currentTask=null,error=null;
      if(taskId){
        try{currentTask=await get("tasks/"+taskId)}
        catch(e){error=e}
      }
      if(!live||token!==epoch)return;
      applyTask(currentTask);
      if(error)problem(new Error("无法重开木卫四任务，已返回目录。"+error.message));
      else tell(task?"任务已打开":"可直接浏览目录，保存清单或登记时再选择任务");
      schedule();
    }catch(error){
      if(!live||token!==epoch)return;
      problem(error);
      el("other").hidden=false;
      el("other").replaceChildren(button("重新加载","reload"));
    }finally{if(token===epoch)root.inert=false}
  }
  function close(){
    if(locked||dialog?.open){tell("请先完成当前操作。");return false}
    stopPolling();live=false;epoch++;
    if(globe){
      leaveComparison();
      globe.destroy();globe=null;
    }
    return true;
  }
  function prompt(title,...items){
    el("problem").textContent="";
    el("title").textContent=title;
    el("dialog-body").replaceChildren(...items);
    dialog.showModal();
  }
  async function pickTask(create=false,action=null){
    if(locked||!visible()||dialog.open||!s)return;
    const token=epoch;
    pending=action;
    const form=node("form"),name=node("input");
    name.required=true;name.maxLength=100;name.id="ca-name";name.placeholder="例如 Valhalla 影像调查";
    const label=node("label","新建木卫四任务");label.htmlFor=name.id;
    const submit=node("button","创建任务","primary");submit.type="submit";
    form.append(label,line(name,submit));
    form.onsubmit=ev=>{
      ev.preventDefault();
      if(!name.value.trim()){el("problem").textContent="请输入任务名称";return}
      choose(null,name.value.trim());
    };
    const list=node("div",undefined,"ca-task-list");
    const hint=action?node("p",action.label,"muted"):node("p","新任务只用于木卫四数据筛选、下载与登记。","muted");
    prompt(create?"新建任务":"选择木卫四任务",hint,form);
    if(create){name.focus();return}
    const search=node("input");search.placeholder="查找任务名称或编号";search.type="search";
    search.setAttribute("aria-label","查找木卫四任务");
    el("dialog-body").prepend(search,list);
    search.focus();
    list.textContent="正在读取任务…";
    try{
      const tasks=await get("tasks");
      if(!dialog.open||token!==epoch||!list.isConnected)return;
      search.oninput=()=>{
        const key=search.value.trim().toLowerCase();
        const matches=tasks.filter(t=>(t.name+" "+t.id).toLowerCase().includes(key));
        list.replaceChildren(...matches.map(t=>{
          const b=button(t.name,"choose","",t.id);
          b.append(node("small",t.id===task?.id?"当前任务":t.id.slice(0,8)+"　"+date(t.updated_at)));return b;
        }));
        if(!matches.length)list.textContent=tasks.length?"没有匹配的任务":"尚无木卫四任务";
      };
      search.oninput();
      if(!tasks.length)name.focus();
    }catch(error){if(list.isConnected)list.textContent="任务列表读取失败。"+error.message}
  }
  function choose(id,name){
    run(async()=>{
      const action=pending;
      const next=id?await get("tasks/"+id):await get("tasks",{name});
      dialog.close();
      applyTask(next,!id);
      tell("已打开任务");
      if(action)await action.submit();
    });
  }
  function withTask(label,submit){
    if(task)run(submit);
    else pickTask(false,{label,submit});
  }

  // 有足迹的记录才参与空间相交，定位点单独显示。
  const active=()=>s.tab==="ssi"?scenes.get(s.focus):sites.find(p=>p.id===s.product);
  const locationText=r=>located(r)?angle(s.camera.lon==="W"?r.w??wrap(-r.e):r.e)+s.camera.lon+"　"+angle(Math.abs(r.y))+(r.y<0?"S":"N"):"未知";
  function tools(){
    const v=s.camera,flat=v.scene==="flat",compare=v.scene==="size";
    el("tools").hidden=compare;el("back").hidden=!compare;
    el("mapbar").hidden=compare;
    el("proj").hidden=el("masking").hidden=!flat;
    el("proj").value=v.proj;el("lon").value=v.lon;
    el("grid").checked=v.grid;el("mask").checked=v.mask;
    el("aim").disabled=!located(active());
    root.querySelectorAll('[data-ca="scene"]').forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.value===v.scene)));
    const isImage=s.tab==="ssi";
    el("space").hidden=!isImage;
    el("spatial").disabled=s.pairs;
    el("spatial").value=s.pairs?"footprint":s.spatial;
    root.querySelector('[data-ca="box"]').textContent=boxMode?"取消框选":"框选";
    el("legend").textContent=!isImage?"USGS 全球浏览图　坑区标记为坑中心":
      s.pairs?"橙色左景 · 青色右景 · 绿色重叠":active()?.foot?"橙色为相机足迹 · 青色为勾选足迹":"无足迹 · 点仅供定位";
    el("aim").textContent=isImage&&s.pairs?"放大重叠区":isImage&&active()?.foot?"放大足迹":"显示选中点";
  }
  const overlay=(coordinates,color,fill)=>({geometry:{type:"MultiPolygon",coordinates},color,fill});
  function draw(){
    const searching=s.tab==="ssi",pair=searching&&s.pairs?s.pair:null;
    const outlines=[];
    if(pair){
      outlines.push(overlay(pair.common,"#73f5a0","rgba(73,255,125,.36)"),
        overlay(scenes.get(pair.right).foot,"#42d9ff"),overlay(scenes.get(pair.left).foot,"#ffb83f"));
    }else if(searching){
      for(const r of shown)if(r.foot&&r!==active()&&s.picks.has(r.id))outlines.push(overlay(r.foot,"#42d9ff"));
      if(active()?.foot)outlines.push(overlay(active().foot,"#ffb83f","rgba(255,184,63,.12)"));
    }
    const markers=(searching?shown:sites).filter(located).map(r=>{
      const selected=r===active();
      return {id:r.id,xy:[r.e,r.y],active:selected,label:!searching||selected?r.id:""};
    });
    globe.set({...s.camera,markers:pair?[]:markers,outlines,bounds:searching?s.bounds:null,drawBox:boxMode});
    globe.resize();
    tools();
  }
  function aim(zoom=false){
    const r=active();
    if(!located(r)){
      if(s.camera.mag>5){globe.set({mag:1});s.camera=globe.view()}
      return;
    }
    if(zoom&&s.tab==="ssi"&&r.foot){
      const pair=s.pairs&&s.pair;
      const target=pair||r, polys=pair?(zoom==="common"?pair.common:[...scenes.get(pair.left).foot,...scenes.get(pair.right).foot]):r.foot;
      const points=polys.flat(2);
      const delta=points.reduce((m,[x,y])=>Math.max(m,Math.abs(y-target.y),
        Math.abs(wrap(x-target.e+180)-180)*Math.cos(target.y*Math.PI/180)),.002);
      globe.set({scene:"globe",mag:Math.max(1,Math.min(600,36/delta)),az:target.e,tilt:target.y});
    }else{if(s.camera.mag>5&&!r.foot)globe.set({mag:1});globe.center([r.e,r.y],false)}
    s.camera=globe.view();tools();
  }
  function selectMarker(id){
    if(!visible()||locked||returnScene||s.page!=="data")return;
    if(s.tab==="ssi"){
      const index=shown.findIndex(r=>r.id===id);if(index<0)return;
      s.focus=id;s.offset=Math.floor(index/batchSize)*batchSize;
    }else if(s.tab==="product")s.product=id;
    else return;
    s.sync=s.camera.scene;
    renderData();aim(s.tab==="ssi"&&s.camera.scene==="globe");
    el("info").scrollTop=0;
  }
  function revealRow(){
    const tr=el("results").querySelector(".is-selected");
    if(!tr)return;
    const pane=tr.closest(".table-wrap"),head=pane.querySelector("thead").offsetHeight;
    if(tr.offsetTop<pane.scrollTop+head||tr.offsetTop+tr.offsetHeight>pane.scrollTop+pane.clientHeight){
      pane.scrollTop=Math.max(0,tr.offsetTop-head);
    }
  }
  function scene(key){
    const drawing=boxMode;
    boxMode=false;
    const syncTarget=s.sync&&key!==s.sync;
    if(syncTarget)s.sync=null;
    s.camera.scene=key;
    if(drawing)renderData();else draw();
    if(syncTarget)aim();
  }
  function leaveComparison(){
    if(returnScene){s.camera=returnScene;returnScene=null}
  }
  function compare(start){
    if(start){
      boxMode=false;returnScene=globe.view();
      s.camera={...returnScene,scene:"size"};
    }else leaveComparison();
    renderData();
    (start?el("back").querySelector("button"):root.querySelector('[data-ca="compare"]')).focus();
  }
  function boxSelected(bounds){
    if(!boxMode||!visible()||s.tab!=="ssi")return;
    s.bounds=bounds;boxMode=false;s.offset=0;s.focus=null;renderData();
  }
  function renderData(){
    const isSSI=s.tab==="ssi",papers=s.tab==="papers";
    const compare=!!returnScene;
    el("data").classList.toggle("ca-compare",compare);
    el("data").classList.toggle("ca-ssi",isSSI&&!compare);
    for(const b of root.querySelectorAll('[data-ca="tab"]'))b.setAttribute("aria-pressed",String(s.tab===b.dataset.value));
    el("filter").hidden=!isSSI||compare;
    el("split").hidden=papers;
    el("results").hidden=el("info").hidden=compare;
    el("box-note").hidden=!isSSI||compare||(!s.bounds&&!boxMode);
    if(compare){draw();return}
    if(isSSI){
      if(el("q").value!==s.q)el("q").value=s.q;
      el("scale").value=String(s.limit);
      if(boxMode)el("box-note").textContent="在二维图上拖动矩形，"+(s.pairs?"筛选重叠区域相交的像对。":s.spatial==="footprint"?"只保留足迹相交的影像。":"筛选定位点落在框内的记录。")+"按 Esc 取消。";
      else if(s.bounds){
        const b=s.bounds;
        el("box-note").replaceChildren(
          node("span","东经为正　西界 "+angle(b.west)+"　东界 "+angle(b.east)+"　南界 "+angle(b.south)+"　北界 "+angle(b.north)),
          button("取消区域限制","unbox","ca-link"));
      }
      el("source").value=s.source;
      el("scale").options[0].textContent=s.custom?"≤ "+s.custom+" m（自定）":"不限像元间距";
      el("pairs").setAttribute("aria-pressed",String(s.pairs));
      el("pairs").textContent=s.pairs?"返回单景":"立体像对";
      el("advanced").textContent=advancedLabel();
      el("pair-settings").hidden=!s.pairs;
      if(s.pairs)pairResults();else results();
    }else if(papers){
      const panel=node("div",undefined,"ca-content");
      panel.append(node("h2","研究资料与数据来源"));
      for(const [name,desc,title,key] of references){
        const row=node("div",undefined,"ca-reference");
        row.append(node("h3",name),node("p",desc,"muted"),link(title,key));panel.append(row);
      }
      el("results").replaceChildren(panel);
    }else renderProducts();
    if(!papers){draw();revealRow()}
  }
  function renderProducts(){
    const p=active(),info=el("info"),global=p.id==="usgs";
    if(global){
      const manifest=task?.manifests.find(m=>m.ids.includes("usgs"));
      info.replaceChildren(node("h3",p.name),facts([
        ["栅格","15,138 × 7,569"],["输出间距","约 1 km/像元"],["GeoTIFF",amount(catalog.products.find(v=>v.id==="usgs").bytes)],
        ["参考球半径","2,409.3 km"],["中央经线","180°"]]),
        node("p","可直接下载全球影像镶嵌图。原始像元间距 0.4 至 60 km，未核实为 DOM。","muted"),
        link("USGS 产品说明","classification"),manifest?button("查看已有清单","existing","primary",manifest.id):button("加入下载清单","usgs","primary"));
    }else{
      info.replaceChildren(node("h3",p.name+" 撞击坑"),facts([["坑中心",locationText(p)],["源影像",p.scale+"/像元"],["DEM","光度测斜"],["配准影像","Cube 栅格"]]),
        node("p","三坑共用约 207 MB 的外部数据包。请在资料页下载后关联本地文件。配准影像未核实为 DOM。","muted"),
        line(link("Figshare 数据包","package"),link("论文表 1","article")),
        button("关联本地数据包","package"),button("查看附近 SSI 中心","near","primary"));
    }
    el("results").replaceChildren(table(["产品","范围或中心","影像尺度","内容","获取方式"],sites,(r,tr)=>{
      tr.dataset.site=r.id;tr.classList.toggle("is-selected",r===p);
      return [button(r.name,"focus","ca-link",r.id),located(r)?locationText(r):"全球",r.scale+"/像元",r.type||"DEM 与配准影像",r.type?"可直接下载":"外部数据包"];
    }));
  }
  const fields=[
    ["custom","像元间距上限 (m)",.001,1e7],["maxInc","最大入射角 (°)",0,180],
    ["maxEm","最大出射角 (°)",0,180],["maxPhase","最大相位角 (°)",0,180],
    ["from","观测起日 (UTC)","date"],["to","观测止日 (UTC)","date"],
    ["filter","滤光片或波段","text"],["onlyFoot","仅显示有相机足迹的记录","checkbox"]
  ];
  const thresholds=[
    ["minOverlap","最小重叠率 (%)",5,100],["minAngle","最小交会角 (°)",2,75],
    ["maxAngle","最大交会角 (°)",2,75],["maxRatio","最大尺度比",1,8],["maxLight","最大入射角差 (°)",0,90]
  ];
  function advancedLabel(){
    const n=fields.filter(([k])=>s[k]||s[k]===0).length;
    return n?"更多条件 · "+n:"更多条件";
  }
  function parameters(pairMode){
    const form=node("form"),grid=node("div",undefined,"ca-fields");
    const region=[["west","西界 (±180°)",-180,180],["east","东界 (±180°)",-180,180],
      ["south","南界 (±90°)",-90,90],["north","北界 (±90°)",-90,90]];
    const specs=pairMode?thresholds:[...fields,...region],controls={};
    for(const [k,title,lo,hi] of specs){
      const label=node("label",title),input=node("input");
      input.id="ca-"+k;controls[k]=input;
      if(typeof lo==="number"){
        input.type="number";input.min=lo;input.max=hi;input.step="any";input.required=pairMode;
        input.placeholder=pairMode?lo+" – "+hi:"不限";
      }else input.type=lo;
      if(lo==="checkbox")input.checked=s[k];else input.value=s[k]??s.bounds?.[k]??"";
      label.append(input);grid.append(label);
    }
    const submit=node("button","应用筛选","primary"),reset=node("button","恢复默认");
    submit.type="submit";reset.type="button";
    reset.onclick=()=>{
      const values=defaults();
      for(const [k,c] of Object.entries(controls))if(c.type==="checkbox")c.checked=false;else c.value=values[k]??"";
    };
    form.append(grid,node("p",pairMode?
      "初选范围为两景均 ≤ 5 km/像元、重叠 ≥ 5%、交会角 2–75°、尺度比 ≤ 8。重叠率以面积较小的足迹为分母。":
      "间距替代快捷档位，角度按上限筛选，缺项不参与。区域可全部留空，东经为正，西界大于东界时跨 ±180°。","muted"),line(reset,submit));
    form.onsubmit=ev=>{
      ev.preventDefault();
      const obj={};
      for(const [k,c] of Object.entries(controls))obj[k]=c.type==="checkbox"?c.checked:c.type==="number"?(c.value===""?null:c.valueAsNumber):c.value.trim();
      if(obj.from&&obj.to&&obj.from>obj.to){el("problem").textContent="起日不能晚于止日";return}
      if(obj.minAngle>obj.maxAngle){el("problem").textContent="最小交会角不能大于最大交会角";return}
      if(!pairMode){
        const {west,east,south,north}=obj;
        const defined=[west,east,south,north].filter(Number.isFinite).length;
        if(defined&&(defined!==4||west===east||west-east===360||south>=north)){
          el("problem").textContent="请填全四个边界或全部留空。南界须小于北界，经度跨度须大于零。";return;
        }
        s.bounds=defined?{west,east,south,north}:null;
        for(const [k] of region)delete obj[k];
      }
      Object.assign(s,obj,{offset:0,pair:null,focus:null});
      if(s.custom)s.limit=0;
      boxMode=false;dialog.close();renderData();
      if(s.focus&&(s.pairs||s.camera.scene==="globe"))aim(true);
    };
    prompt(pairMode?"立体像对筛选":"影像筛选条件",form);
  }
  const rangeText=(a,b)=>angle(a)+(Number.isFinite(b)&&b!==a?" – "+angle(b):"");
  const spacing=r=>r.src==="SSI"?scale(r.x)+" × "+scale(r.z):scale(r.x);
  function metadata(r){
    const archived=r.files.map((file,i)=>node("p",[r.clocks[i],file].filter(Boolean).join("　")));
    const meta=node("div",undefined,"ca-meta");
    const note=r.src==="JUNO"?"档案主目标为木星。按 PJ38 任务报道的高度和纬度匹配，尚未逐像素确认木卫四。":
      r.src==="NIMS"?"NIMS 归档数据立方体，间距为标签中的地图尺度。未载入像元几何。":
      r.src==="SSI"?(r.foot?"按 SSI 回传窗口投影。橙线标示已回传范围，定位点为归档参考点。":"未可靠重建回传窗口，仅显示归档定位点。"):
      (r.foot?"NAIF 相机视场投影，未做控制网平差。":"无相机足迹。")+
        "间距为 OPUS 天体中心标称值。"+(r.foot?"定位点位于足迹内。":located(r)?"定位点来自观测经纬度范围中点。":"");
    meta.append(facts([["探测器",missions[r.src]],["序列 / 产品",r.product||r.seq],["尺度 (m/像元)",spacing(r)],
        ["定位点",locationText(r)],["入射角",rangeText(r.i,r.imax)],["出射角",rangeText(r.o,r.omax)],
        ["相位角",angle(r.a)],["滤光片 / 波段",r.filter],["UTC",r.time.replace("T"," ").replace("Z","")]]),
        node("p",note,"muted"),detail("归档文件 ("+r.files.length+")",archived));
    return meta;
  }
  function pairResults(){
    pairList=candidates(pairIndex,images,s);
    s.offset=Math.min(s.offset,Math.max(0,Math.floor((pairList.length-1)/batchSize)*batchSize));
    const page=pairList.slice(s.offset,s.offset+batchSize);
    const p=page.includes(s.pair)?s.pair:page[0];
    s.pair=p;s.focus=p?.left;
    shown=[...new Set(pairList.flatMap(x=>[x.left,x.right]))].map(id=>scenes.get(id));
    el("pair-settings").replaceChildren(node("span","重叠 ≥ "+s.minOverlap+"%　交会角 "+s.minAngle+"–"+s.maxAngle+
      "°　尺度比 ≤ "+s.maxRatio+"　入射角差 ≤ "+s.maxLight+"°"),button("调整阈值","thresholds","ca-link"));
    const info=el("info");
    if(p){
      const left=scenes.get(p.left),right=scenes.get(p.right);
      const meta=node("div",undefined,"ca-meta");
      meta.append(node("strong","左 · "+p.left,"ca-left"),node("strong","右 · "+p.right,"ca-right"),
        facts([["重叠 / 较小足迹",p.overlap+"%"],["公共面积",p.area+" km²"],["交会角",angle(p.angle)],
          ["尺度比",scale(p.ratio)],["入射角差",angle(p.illum)],["左右尺度 (m)",scale(Math.max(left.x,left.z))+" / "+scale(Math.max(right.x,right.z))]]),
        node("p","按公共区域代表点计算视线夹角。几何候选仍需核实纹理、有效像元和配准。","muted"),
        detail("左景资料",[metadata(left)]),detail("右景资料",[metadata(right)]));
      info.replaceChildren(node("h3","立体候选"),meta,button("勾选两景","pickpair","primary"));
    }else info.replaceChildren(node("h3","暂无匹配像对"),node("p","仅伽利略 SSI 和旅行者 ISS 中具备相机足迹的测图影像参与配对。可放宽间距、角度或范围限制。"),
      button("调整阈值","thresholds"),button("返回单景","pairs"));
    const prev=button("上一页","prev"),next=button("下一页","next");
    prev.disabled=!s.offset;next.disabled=s.offset+page.length>=pairList.length;
    const grid=table(["左景","右景","重叠率","公共面积 km²","交会角","尺度比","入射角差"],page,(v,tr)=>{
      tr.dataset.pair=pairList.indexOf(v);tr.classList.toggle("is-selected",v===p);
      return [button(v.left,"pairrow","ca-link",tr.dataset.pair),v.right,v.overlap+"%",v.area,angle(v.angle),scale(v.ratio),angle(v.illum)];
    });
    const counts=node("span");counts.id="ca-selected";counts.setAttribute("aria-live","polite");
    const actions=line(counts,node("span",undefined,"spacer"),button("清空勾选","unpick"),button("保存至下载清单","save","primary"));
    actions.classList.add("ca-save");
    el("results").replaceChildren(line(node("strong",pairList.length+" 对 · "+shown.length+" 景"),node("span",undefined,"spacer"),prev,
      node("small",(s.offset/batchSize+1)+" / "+Math.max(1,Math.ceil(pairList.length/batchSize))),next),grid,actions);
    checks();
  }
  function togglePairs(){
    run(async()=>{
      if(!s.pairs)pairIndex??=await get("pairs");
      s.pairs=!s.pairs;s.offset=0;s.pair=null;boxMode=false;
      renderData();
      if(s.focus)aim(true);
    });
  }
  function results(){
    shown=filtered(images,s);
    s.offset=Math.min(s.offset,Math.max(0,Math.floor((shown.length-1)/batchSize)*batchSize));
    const page=shown.slice(s.offset,s.offset+batchSize);
    const r=page.find(row=>row.id===s.focus)||page[0];
    if(s.focus!==r?.id)s.sync=null;
    s.focus=r?.id;
    const info=el("info");
    if(r){
      info.replaceChildren(node("h3",r.id),metadata(r),button("勾选此景全部文件","pick","primary"));
    }else info.replaceChildren(node("h3","没有匹配的影像"),button("清除筛选","clear"));
    const prev=button("上一页","prev"),next=button("下一页","next"),all=button("勾选本页","pickpage");
    prev.disabled=!s.offset;next.disabled=s.offset+page.length>=shown.length;all.disabled=!r;
    const unit=shown.some(r=>r.src==="NIMS"||r.src==="JUNO")?" 条 / ":" 景 / ";
    const summary=node("strong",shown.length+unit+fileCount(shown)+" 个文件");
    summary.setAttribute("aria-live","polite");
    const top=line(summary,node("span",undefined,"spacer"),all,prev,
      node("small",(s.offset/batchSize+1)+" / "+Math.max(1,Math.ceil(shown.length/batchSize))),next);
    const grid=table(["选择","编号","探测器 / 载荷","间距 (m/像元)","几何","定位点","文件数"],page,(v,tr)=>{
      tr.dataset.site=v.id;tr.classList.toggle("is-selected",v===r);
      const cb=node("input");cb.type="checkbox";cb.dataset.scene=v.id;
      cb.setAttribute("aria-label","选择 "+v.id);
      return [cb,button(v.id,"focus","ca-link",v.id),missions[v.src],spacing(v),v.foot?"相机足迹":located(v)?"仅定位点":"无定位",locationText(v),v.files.length];
    });
    const counts=node("span");counts.id="ca-selected";counts.setAttribute("aria-live","polite");
    const actions=line(counts,node("span",undefined,"spacer"),button("清空勾选","unpick"),button("保存至下载清单","save","primary"));
    actions.classList.add("ca-save");
    el("results").replaceChildren(top,grid,actions);
    checks();
  }
  function checks(){
    const count=s.picks.size;
    const selected=[...s.picks].map(id=>scenes.get(id));
    const outside=count-shown.filter(r=>s.picks.has(r.id)).length;
    el("selected").textContent="已勾选 "+count+(selected.some(r=>r.src==="NIMS"||r.src==="JUNO")?" 条 / ":" 景 / ")+fileCount(selected)+" 个文件"+(outside?"（含筛选外 "+outside+" 景）":"");
    for(const cb of el("results").querySelectorAll("[data-scene]"))cb.checked=s.picks.has(cb.dataset.scene);
    const pick=el("info").querySelector('[data-ca="pick"]');
    const pairPick=el("info").querySelector('[data-ca="pickpair"]');
    if(pairPick)pairPick.textContent=s.picks.has(s.pair.left)&&s.picks.has(s.pair.right)?"取消勾选两景":"勾选两景";
    if(pick)pick.textContent=s.picks.has(s.focus)?"取消勾选此景":"勾选此景全部文件";
    for(const b of el("results").querySelectorAll('[data-ca="save"],[data-ca="unpick"]'))b.disabled=!count;
  }
  function search(key="",bounds=null){
    Object.assign(s,defaults(),{q:key,limit:0,bounds,offset:0,focus:null});
    if(key||bounds)s.source="SSI";
    if(bounds||!extension)s.spatial="point";
    if(!key&&!bounds&&s.camera.mag>5)s.camera.mag=1;
    boxMode=false;
    show("data","ssi");
  }
  function show(page,tab){
    leaveComparison();
    s.page=page;
    if(tab)s.tab=tab;
    if(s.tab==="product"&&s.camera.mag>5){s.camera.mag=1;globe.set({mag:1})}
    boxMode=false;
    el("main").scrollTop=0;render();
  }

  function home(){
    const missing=task?.local.filter(r=>["missing","changed"].includes(r.status)).length||0;
    el("other").replaceChildren(node("h2",task?.name||"浏览木卫四资料"),
      node("p",task?"数据筛选与清单":"可以先选片，保存清单或登记文件时再新建或选择木卫四任务。","muted"),
      line(button("新建任务","new"),button("切换任务","tasks")),
      facts([["内置目录",extension?.version||catalog.version],["影像与产品",scenes.size+" 条 / "+fileCount(images)+" 个文件"],
        ["已勾选",s.picks.size+" 景"],["下载清单",task?.manifests.length||0],["传输批次",task?.downloads.length||0],
        ["本地文件",task?.local.length||0],["缺失或变化",missing]]),
      line(button("浏览地形与底图","tab","","product"),button("多探测器影像检索","tab","primary","ssi"),
        button("查看清单","page","","download"),button("登记本地文件","page","","local")),
      node("p","本模块提供木卫四影像与地形资料的筛选、获取和登记。相机足迹和立体候选用于选片，暂不提供摄影测量生产。","muted"));
  }
  function pathField(id,placeholder,path){
    const input=node("input");input.id="ca-"+id;input.value=path;input.placeholder=placeholder;
    const row=line(input);
    if(window.webkit?.messageHandlers?.chooseDirectory)row.append(button(id==="path"?"选择文件":"选择目录","browse","",input.id));
    return row;
  }
  const labelFor=(id,text)=>{const l=node("label",text);l.htmlFor="ca-"+id;return l};
  const currentManifest=()=>task?.manifests.find(m=>m.id===s.manifest)||task?.manifests[0];
  const currentJob=()=>task?.downloads.find(j=>j.id===s.job)||task?.downloads[0];
  const sizeOf=manifest=>manifest.files.every(f=>Number.isFinite(f.bytes))?amount(manifest.files.reduce((n,r)=>n+r.bytes,0)):"文件大小待传输时确认";
  function saveManifest(ids){
    withTask("选择要保存这 "+ids.length+" 项的任务，保存后仍需单独确认下载。",async()=>{
      const same=m=>m.ids.length===ids.length&&ids.every(id=>m.ids.includes(id));
      const existing=task.manifests.find(same);
      if(!existing)task=await get("tasks/"+task.id+"/manifests",{ids});
      s.manifest=task.manifests.find(same).id;
      s.transfer=false;show("download");
      tell(existing?"已打开相同内容的清单":"清单已保存，尚未启动下载");
    });
  }
  function routeChoice(id,value){
    const select=node("select");select.id="ca-"+id;
    options(select,Object.entries(routes),value);
    const hint=node("small",routeHints[value],"muted");hint.id=select.id+"-hint";
    select.setAttribute("aria-describedby",hint.id);
    select.onchange=()=>{
      hint.textContent=routeHints[select.value];
      if(id==="network")s.network=select.value;
    };
    return [labelFor(id,id==="network"?"下载线路":"继续下载线路"),select,hint];
  }
  function downloads(){
    const tabs=line(button("下载清单","manifest-tab"),button("传输批次 ("+(task?.downloads.length||0)+")","job-tab"),
      node("span",undefined,"spacer"),button("刷新","refresh"));
    tabs.firstChild.setAttribute("aria-pressed",String(!s.transfer));
    tabs.children[1].setAttribute("aria-pressed",String(s.transfer));
    const body=node("div");body.id="ca-download";
    el("other").replaceChildren(node("h2","下载管理"),tabs,body);
    if(!task){body.append(node("p","选择已有木卫四任务，或在数据页勾选影像后保存清单。"),line(button("选择任务","tasks"),button("筛选影像","tab","primary","ssi")));return}
    if(s.transfer){
      if(!task.downloads.length){body.append(node("p","尚未启动传输，请先在下载清单中确认文件和目录。"));return}
      const select=node("select");select.id="ca-batch";
      const detail=node("div");detail.id="ca-progress";
      const summary=line(),route=node("p",undefined,"muted"),error=node("p",undefined,"error"),actions=line();
      summary.id="ca-summary";route.id="ca-route";error.id="ca-job-error";actions.id="ca-job-actions";
      detail.append(summary,route,error,actions,node("div",undefined,"table-wrap"));
      body.append(labelFor("batch","传输批次"),select,detail);
      renderJob();return;
    }
    const m=currentManifest();
    if(!m){
      body.append(node("p","暂无清单。可选择全球镶嵌图，或在影像检索中勾选影像和立体像对。"),
        line(button("查看底图","tab","","product"),button("筛选影像","tab","primary","ssi")));return;
    }
    const picker=node("select");picker.id="ca-manifest";
    options(picker,task.manifests.map(x=>[x.id,date(x.created_at)+"　"+x.file_count+" 个文件　"+x.id.slice(0,8)]),m.id);
    const job=task.downloads.find(v=>v.manifest_id===m.id);
    const files=table(["编号","归档相对路径","大小"],m.files,f=>[f.scene_id==="usgs"?"USGS":f.scene_id,f.relative_path,amount(f.bytes)]);
    const actions=line(button("继续选片","tab","","ssi"));
    if(job){
      actions.append(button("查看传输批次","see-job","primary",job.id));
    }else actions.append(button("移除清单","delete"));
    body.append(labelFor("manifest","已保存清单"),picker,
      line(node("strong",job?"已创建传输批次":"待确认"),node("span",m.file_count+" 个文件　"+sizeOf(m)),node("span",undefined,"spacer"),actions),
      files,labelFor("target","目标目录"),pathField("target","输入本机绝对路径",s.directory),
      node("p","按上表相对路径保存，保留所有归档分段。传输完成并核验后自动登记到本地输入。","muted"));
    if(!job||!isRunning(job))body.append(line(...routeChoice("network",s.network)),
      line(button(job?"另建传输批次…":"确认下载…","start","primary")));
  }
  const speedSamples=[];
  function renderJobActions(j,route){
    const actions=el("job-actions");
    // 同任务的其他批次也会触发轮询，保留当前按钮焦点和未提交的续传线路。
    const key=[j.id,j.attempts,j.status,j.mode,route.current,j.request,route.switchTo].join(":");
    if(actions.dataset.key===key)return;
    actions.dataset.key=key;
    actions.replaceChildren();
    if(isRunning(j)){
      if(j.request&&!route.switching){
        actions.append(node("span",j.request==="cancel"?"正在取消…":"正在暂停…"));
        return;
      }
      actions.append(button("暂停","pause"));
      if(route.switchTo)actions.append(button(route.switchTo==="direct"?"改用直连":"改用系统线路","switch-network"));
      actions.append(button("取消传输","cancel"));
    }else if(j.status==="completed")actions.append(button("查看本地输入","page","primary","local"));
    else{
      if(route.choose)actions.append(...routeChoice("job-network",route.current));
      actions.append(button(j.status==="failed"?"重试":"继续传输",j.status==="failed"?"retry":"resume","primary"));
      if(j.status==="paused")actions.append(button("取消传输","cancel"));
    }
  }
  function renderJob(){
    const j=currentJob();
    if(!j||!el("progress"))return;
    const label=v=>states[v.status]||v.status;
    const select=el("batch");
    if(select!==document.activeElement)options(select,task.downloads.map(v=>[v.id,label(v)+"　"+date(v.created_at)+"　"+v.files.length+" 个文件　"+v.id.slice(0,8)]),j.id);
    const grid=el("progress").querySelector(".table-wrap"),scroll=grid.scrollTop;
    const route=routeInfo(j);
    const progress=node("progress"),known=j.unknown_size_count===0&&j.known_bytes>0;
    progress.max=known?j.known_bytes:j.files.length;
    progress.value=known?j.downloaded_bytes:j.completed_count;
    progress.setAttribute("aria-label",known?"批次字节进度":"批次文件进度");
    const summary=el("summary");
    summary.replaceChildren(node("strong",route.switching?"正在切换线路":label(j)),node("span",j.completed_count+" / "+j.files.length+" 个文件"),progress);
    if(known)summary.append(node("span",amount(j.downloaded_bytes)+" / "+amount(j.known_bytes),"muted"));
    const rate=batchRate(j,speedSamples);
    if(rate)summary.append(node("span",rate));
    el("route").textContent=route.text+" · 目标目录 "+j.target_directory;
    el("job-error").textContent=j.error||"";
    renderJobActions(j,route);
    const manifest=task.manifests.find(m=>m.id===j.manifest_id);
    const paths=new Map(manifest.files.map(f=>[f.id,f.relative_path]));
    const files=table(["编号","文件","状态","已接收 / 总量","说明"],j.files,f=>[
      f.scene_id,paths.get(f.id)||f.filename,label(f),amount(f.downloaded_bytes)+" / "+amount(f.total_bytes),f.error||""]);
    grid.replaceWith(files);
    files.scrollTop=scroll;
  }
  function confirmAction(title,description,label,apply){
    const b=node("button",label,"primary");b.type="button";
    b.onclick=()=>run(async()=>{await apply();dialog.close()});
    prompt(title,node("p",description),line(b));
  }
  function launch(){
    const m=currentManifest(),path=s.directory,network=el("network").value;
    if(!path.trim()){problem(new Error("请填写目标目录的绝对路径。"));el("target").focus();return}
    const plan=task.name+" 中的 "+m.file_count+" 个文件将保存到 "+path+"，按归档路径分目录存放。"+sizeOf(m)+"。";
    confirmAction("确认启动下载",plan+"下载线路为"+routes[network]+"。"+routeHints[network],"启动下载",async()=>{
      const previous=new Set(task.downloads.map(job=>job.id));
      task=await get("tasks/"+task.id+"/downloads",{manifest_id:m.id,target_directory:path,network,confirm:true});
      s.job=task.downloads.find(job=>!previous.has(job.id)&&job.manifest_id===m.id)?.id;
      s.transfer=true;render();tell("已提交下载批次");
    });
  }
  function removeManifest(){
    const m=currentManifest();
    confirmAction("移除下载清单","移除清单 "+m.id.slice(0,8)+" 并取消其中影像的勾选。已登记的本地文件会保留。","移除清单",async()=>{
      task=await get("tasks/"+task.id+"/manifests/"+m.id+"/remove",{});
      for(const id of m.ids)s.picks.delete(id);
      s.manifest=null;render();tell("清单已移除");
    });
  }
  function jobAction(action){
    const job=currentJob(),id=job.id,route=routeInfo(job);
    const payload={};
    if(action==="switch-network"){
      if(!route.switchTo)return;
      payload.network=route.switchTo;
    }else if(route.choose&&(action==="resume"||action==="retry"))payload.network=el("job-network").value;
    const submit=async()=>{
      const latest=currentJob();
      if(action==="switch-network"&&(latest.id!==id||latest.attempts!==job.attempts||routeInfo(latest).switchTo!==payload.network))
        throw new Error("批次状态已变化，请关闭后重新确认线路。");
      task=await get("tasks/"+task.id+"/downloads/"+id+"/"+action,payload);
      s.job=id;render();
    };
    if(action==="cancel")confirmAction("取消传输","取消批次 "+id.slice(0,8)+" 后，已经完成的文件会保留。","取消传输",submit);
    else if(action==="switch-network")confirmAction("改用"+routes[payload.network]+"并继续下载？",
      "仅切换批次 "+id.slice(0,8)+"，不修改系统网络设置。下载会短暂停下，核对已有文件和断点后自动继续。"+routeHints[payload.network],
      "切换线路并继续",submit);
    else run(submit);
  }
  function local(){
    const select=node("select");select.id="ca-kind";
    options(select,Object.entries(kinds).filter(([id])=>id!=="unknown"),s.kind);
    const list=node("div");list.id="ca-local";
    el("other").replaceChildren(node("h2","本地输入"),
      node("p","登记单个 IMG、GeoTIFF、CUB 或 ZIP，保留原文件位置。局部 DEM 与影像请手动指定类型，高程基准需另行核实。","muted"),
      labelFor("path","本机文件路径"),pathField("path","输入文件绝对路径",s.path),
      line(labelFor("kind","文件类型"),select,button("登记文件","register","primary")),
      list);
    localTable();
  }
  function localTable(){
    const items=task?.local||[],panel=el("local");
    panel.replaceChildren(line(node("h3","已登记 "+items.length+" 个文件"),node("span",undefined,"spacer"),button("刷新状态","refresh")));
    if(!items.length){panel.append(node("p","尚无文件。也可在下载管理中查看传输进度。","muted"));return}
    panel.append(table(["本机文件","类别","编号","大小","状态","核验说明"],items,f=>[
      detail(f.filename,[node("p",f.path)]),missions[f.kind]||kinds[f.kind]||(f.kind==="label"?"PDS 标签":f.kind),f.scene_id||"—",amount(f.size),states[f.status]||f.status,f.note]));
  }
  function register(){
    const payload={path:s.path,kind:s.kind};
    if(!payload.path.trim()){problem(new Error("请选择本机文件，或填写绝对路径。"));el("path").focus();return}
    withTask("把 "+payload.path+" 登记到所选木卫四任务。",async()=>{
      s.path=payload.path;s.kind=payload.kind;
      show("local");
      task=await get("tasks/"+task.id+"/local",payload);
      s.path="";s.kind="auto";render();tell("已登记本地文件，请核对核验说明");
    });
  }

  function input({target}){
    if(!s||locked)return;
    if(target===el("q")){
      s.q=target.value;s.offset=0;boxMode=false;renderData();
      if(s.camera.scene==="globe"&&s.focus)aim(s.pairs||s.camera.mag>5);
    }else if(target===el("path"))s.path=target.value;
    else if(target===el("target"))s.directory=target.value;
  }
  function change({target}){
    if(!s||locked)return;
    if(target.dataset.scene&&target.type==="checkbox"){
      if(target.checked)s.picks.add(target.dataset.scene);else s.picks.delete(target.dataset.scene);
      checks();draw();return;
    }
    switch(target.id){
      case "ca-kind":s.kind=target.value;return;
      case "ca-manifest":s.manifest=target.value;downloads();return;
      case "ca-batch":s.job=target.value;renderJob();return;
      case "ca-proj":s.camera.proj=target.value;boxMode=false;break;
      case "ca-grid":s.camera.grid=target.checked;draw();return;
      case "ca-mask":s.camera.mask=target.checked;draw();return;
      case "ca-lon":s.camera.lon=target.value;break;
      case "ca-source":s.source=target.value;s.offset=0;s.pair=null;s.focus=null;break;
      case "ca-spatial":s.spatial=target.value;s.offset=0;break;
      case "ca-scale":s.limit=Number(target.value);s.custom=null;s.offset=0;break;
      default:return;
    }
    renderData();
    if(s.camera.scene==="globe"&&s.focus&&["ca-source","ca-scale"].includes(target.id))aim(s.pairs||s.camera.mag>5);
  }
  function click(ev){
    const b=ev.target.closest("button[data-ca]"),row=ev.target.closest("tr[data-site]");
    if(!b&&!row||locked||b?.disabled)return;
    if(ev.target.closest("input")||ev.target.closest('tr[data-site] td:first-child:has(input)'))return;
    const k=b?.dataset.ca,value=b?.dataset.value;
    el("error").textContent="";
    if(k==="reload"){open(root);return}
    if(!s)return;
    const pairRow=ev.target.closest("tr[data-pair]");
    if(pairRow){s.pair=pairList[Number(pairRow.dataset.pair)];renderData();aim(true);return}
    if(row){selectMarker(row.dataset.site);return}
    switch(k){
      case "new":pickTask(true);break;
      case "tasks":pickTask();break;
      case "choose":choose(value);break;
      case "dismiss":dialog.close();break;
      case "page":show(value);break;
      case "tab":show("data",value);break;
      case "scene":scene(value);break;
      case "compare":compare(true);break;
      case "back":compare(false);break;
      case "aim":boxMode=false;renderData();aim("common");break;
      case "near":{
        const r=active();
        search("",{west:wrap(r.e-5+180)-180,east:wrap(r.e+5+180)-180,north:r.y+5,south:r.y-5});
        if(s.focus)aim();
        break;
      }
      case "package":s.kind="figshare";show("local");break;
      case "stereo":search("30CSSTEREO");if(s.focus)aim(true);break;
      case "advanced":parameters(false);break;
      case "thresholds":parameters(true);break;
      case "pairs":togglePairs();break;
      case "pickpair":{
        const ids=[s.pair.left,s.pair.right],remove=ids.every(id=>s.picks.has(id));
        for(const id of ids)if(remove)s.picks.delete(id);else s.picks.add(id);
        checks();break;
      }
      case "clear":search();break;
      case "prev":case "next":s.offset+=k==="prev"?-batchSize:batchSize;renderData();if(s.pairs)aim(true);break;
      case "box":
        boxMode=!boxMode;
        if(boxMode){
          s.camera.scene="flat";
          if(!["seam","center"].includes(s.camera.proj))s.camera.proj="center";
        }
        renderData();break;
      case "unbox":s.bounds=null;s.offset=0;renderData();break;
      case "pick":
        if(s.picks.has(s.focus))s.picks.delete(s.focus);else s.picks.add(s.focus);
        checks();draw();break;
      case "pickpage":
        for(const item of shown.slice(s.offset,s.offset+batchSize))s.picks.add(item.id);
        checks();draw();break;
      case "unpick":s.picks.clear();checks();draw();break;
      case "save":saveManifest([...s.picks]);break;
      case "usgs":saveManifest(["usgs"]);break;
      case "existing":s.manifest=value;s.transfer=false;show("download");break;
      case "manifest-tab":case "job-tab":s.transfer=k==="job-tab";downloads();break;
      case "see-job":s.job=value;s.transfer=true;downloads();break;
      case "browse":
        if(ev.isTrusted)window.webkit.messageHandlers.chooseDirectory.postMessage(value);
        break;
      case "register":register();break;
      case "delete":removeManifest();break;
      case "start":launch();break;
      case "pause":case "cancel":case "resume":case "retry":case "switch-network":jobAction(k);break;
      case "refresh":
        if(!task){pickTask();break}
        run(async()=>{task=await get("tasks/"+task.id);render();tell("已刷新任务")});
        break;
    }
  }
  function shortcut(e){
    if(!visible()||!s||locked||e.defaultPrevented||e.isComposing||document.querySelector("dialog[open]"))return;
    if(e.key==="Escape"&&(returnScene||boxMode)){
      e.preventDefault();
      if(returnScene)compare(false);else{boxMode=false;renderData()}
      return;
    }
    if(!(e.ctrlKey||e.metaKey)||e.shiftKey||e.altKey)return;
    const key=e.key.toLowerCase();
    if(!["k","n","f"].includes(key))return;
    e.preventDefault();if(e.repeat)return;
    if(key==="f"){show("data","ssi");el("q").focus();el("q").select()}
    else pickTask(key==="n");
  }
  window.CallistoWorkspace={open,close,pickTask:()=>pickTask(),newTask:()=>pickTask(true)};
})();
