"use strict";
(() => {
  const el=k=>$("lx-"+k),dlg=el("dialog"),number=v=>v==null?"待核对":v.toLocaleString("zh-CN");
  const bytes=v=>v>=1e9?(v/1e9).toFixed(2)+" GB":v>=1e6?(v/1e6).toFixed(2)+" MB":number(v)+" B";
  const colors={control:"#25e1b4",tune:"#ffba51",check:"#ff82b4",omit:"#c7c7c7",unknown:"#edf2fc",pending:"#65c7ff",gap:"#ff6355"};
  const labels={control:"高程控制",tune:"调参验证",check:"最终检查",omit:"不使用",unknown:"轨号待核",pending:"未分组",gap:"无控制点格"};
  const roles=["control","tune","check","omit"],when=t=>new Date(t).toLocaleString("zh-CN",{hour12:false});
  const dot=role=>{const a=node("i",undefined,"lx-dot");a.style.background=colors[role];return a;};
  const call=(s,key,body)=>api(`tasks/${s.tid}/laser/${key}`,body===undefined?"GET":"POST",body);
  let session;
  const alive=s=>session===s&&current?.id===s.tid&&dlg.open;
  const n=k=>el(k).valueAsNumber;
  function message(s,text,bad=false){
    if(!alive(s))return;
    el("status").textContent=text;
    el("status").classList.toggle("error",bad);
  }
  function controls(s,busy){
    if(!alive(s))return;
    s.busy=busy;
    el("tools").inert=busy;
    el("tools").setAttribute("aria-busy",String(busy));
    for(const k of ["source","split","history"])el(k).disabled=busy||(k==="split"&&!s.data)||(k==="history"&&!s.history?.length);
    el("retry").hidden=true;
    el("stop").hidden=!busy||!s.job;
    el("meter").hidden=!busy;
    if(busy)el("meter").removeAttribute("value");
  }
  function tab(s,mode){
    if(mode==="split"&&!s.data)return;
    s.tab=mode;
    el("form").hidden=mode!=="source";el("groups").hidden=mode!=="split";
    for(const k of ["source","split"])el(k).setAttribute("aria-pressed",String(k===mode));
    el("tools").scrollTop=0;
    if(mode==="source"){
      showMap(s,current.region);
      metrics([["当前任务",current.name],["区域版本",current.revision],["已有点集",s.history?.length??0],["半径 / m","1737400"]]);
      el("note").textContent=current.region?"按当前已保存研究区取点。下载后按每个光斑的位置裁剪，排除区域内孔洞。":"请先在研究区页面保存范围。";
    }else{
      showMap(s,s.data.region);
      const m=s.data.meta,t=m.stats;
      metrics([["读取光斑",number(t.read)],["区内可用",number(t.core)],["外围缓冲",number(t.buffer)],["区内轨道",number(t.core_orbits)]]);
      draw(s);
    }
  }
  function metrics(values){
    el("metrics").replaceChildren(...values.map(([title,value])=>{
      const d=node("div",title);d.append(node("strong",String(value)));return d;
    }));
  }
  function clearMap(s){
    s.map?.dispose();
    el("scale").textContent="";el("scale").hidden=true;
    s.map=null;
    for(const k of ["map","legend","cursor"])el(k).replaceChildren();
    el("fit-track").hidden=true;
  }
  function showMap(s,region){
    clearMap(s);
    el("empty").hidden=!!region;el("mapbar").hidden=!region;
    if(!region)return;
    const map=s.map=new MoonMap.PairMap(el("map"),editor,p=>{
      el("cursor").textContent="经度 "+p[0].toFixed(5)+"°　纬度 "+p[1].toFixed(5)+"°";
    });
    map.show([],fromStored(region),region);
    map.onTiles=(ok,failed)=>{
      if(!alive(s)||s.map!==map||!s.hd)return;
      el("trek").textContent=ok?"高清 · "+ok+" 块":failed?"高清不可用":"加载中";
    };
    const scale=()=>{
      const view=map.map.getView(),c=view.getCenter(),res=view.getResolution();
      if(!c||!res)return;
      const [u,v]=map.toGeo([c[0]-50*res,c[1]]),[p,q]=map.toGeo([c[0]+50*res,c[1]]);
      const rad=Math.PI/180;
      const h=Math.sin((v-q)*rad*.5)**2+Math.cos(v*rad)*Math.cos(q*rad)*Math.sin((u-p)*rad*.5)**2;
      const m=2*1737400*Math.asin(Math.sqrt(Math.max(0,Math.min(1,h))));
      if(!Number.isFinite(m)||m<=0)return;
      const unit=10**Math.floor(Math.log10(m)),span=(m>=5*unit?5:m>=2*unit?2:1)*unit;
      el("scale").textContent=(span>=1000?span/1000+" km":span+" m");
      el("scale").style.width=100*span/m+"px";el("scale").hidden=false;
    };
    map.map.on("moveend",scale);scale();background(s);
    map.map.on("singleclick",evt=>{
      if(!alive(s)||s.busy||s.tab!=="split")return;
      const orbit=map.map.forEachFeatureAtPixel(evt.pixel,item=>item.get("orbit"),{hitTolerance:6});
      if(orbit!=null)focus(s,orbit);
    });
  }
  function background(s){
    el("trek").hidden=!trekConfig;
    el("trek").setAttribute("aria-pressed",String(!!s.hd));
    el("trek").textContent=s.hd?"高清加载中":"高清底图";
    s.map.setTrek(trekConfig,s.hd);
  }
  el("trek").onclick=()=>{session.hd=!session.hd;background(session);};
  function gapCells(s){
    const a=s.data.meta.area;
    const projected=proj4(a.proj+" +datum=none","+proj=longlat +R=1737400 +datum=none");
    const occupied=new Set(s.split.summary.control.cells);
    const missing=a.cells.filter(x=>!occupied.has(x));
    const regions=missing.flatMap(i=>(s.data.cells[i]||[]).map(poly=>{
      const rings=poly.map(ring=>ring.map(p=>s.map.fromGeo(projected.forward(p))));
      return new ol.Feature(new ol.geom.Polygon(rings));
    }));
    return new ol.layer.Vector({source:new ol.source.Vector({features:regions,wrapX:false}),
      style:new ol.style.Style({stroke:new ol.style.Stroke({color:"#ff635584",width:.6}),fill:new ol.style.Fill({color:"#ff635530"})})});
  }
  function draw(s){
    if(!s.map||s.tab!=="split")return;
    const map=s.map,legend=el("legend");legend.replaceChildren();
    for(const layer of map.points||[])map.map.removeLayer(layer);
    map.points=[];
    const visit=(name,layer)=>{
      const label=node("label"),c=node("input");
      c.type="checkbox";c.checked=!s.hidden.has(name);
      c.onchange=()=>{layer.setVisible(c.checked);if(c.checked)s.hidden.delete(name);else s.hidden.add(name);};
      label.append(c,dot(name),labels[name]);legend.append(label);
      map.points.push(layer);layer.setVisible(c.checked);map.map.addLayer(layer);
    };
    if(s.split)visit("gap",gapCells(s));
    const groups={};
    const data=s.focus||s.data;
    for(const [orbit,lon,lat,core] of data.points){
      const role=orbit==null?"unknown":s.assignment.get(orbit)||"pending";
      const xy=map.fromGeo([lon,lat]);
      const point=new ol.Feature({geometry:new ol.geom.Point(xy),orbit:orbit||0,core});
      (groups[role]??=[]).push(point);
    }
    for(const role of [...roles,"pending","unknown"]){
      const features=groups[role];if(!features)continue;
      const r=data.points.length>5000?2:4;
      const style=[false,true].map(core=>new ol.style.Style({image:new ol.style.Circle({radius:r,
        fill:new ol.style.Fill({color:core?colors[role]:"#1117"}),
        stroke:new ol.style.Stroke({color:core?"#101722cb":colors[role],width:core?1:1.5})})}));
      visit(role,new ol.layer.Vector({source:new ol.source.Vector({features,wrapX:false}),style:f=>style[f.get("core")]}));
    }
    el("fit-track").hidden=!s.focus?.points.length;
    const cursor=s.focus?(s.orbit?"第 "+s.orbit+" 轨":"轨号待核")+" · ":"";
    el("note").textContent=cursor+(data.total===data.points.length?"显示 "+number(data.total)+" 点":`抽样显示 ${number(data.points.length)} / ${number(data.total)} 点`)+
      "。实心为区内，空心为外围。点击光斑查看本轨。"+(s.split?"红格按 16 × 16 网格中心统计，仅提示控制分布。":"");
  }
  function resetLocal(s){
    s.available=null;
    el("local-choices").hidden=true;
    el("local-source").replaceChildren();
    el("local-tip").textContent="按下方缓冲范围查找，复用时保留原来的整轨分组。";
  }
  function describeLocal(s){
    const {items,buffer_m}=s.available;
    const m=items[el("local-source").selectedIndex];
    if(!m)return;
    el("local-info").textContent=`${m.task_name} · ${m.name} · ${when(m.frozen)} 冻结。原点集 ${number(m.points)} 点、${number(m.orbits)} 轨 · ${bytes(m.bytes)} · ${m.frame}。${m.existing?"已在本任务中。":("按当前区域及 "+buffer_m+" 米缓冲裁剪。")}${m.checked?"同源记录已做过终检，只能对比。":""}`;
    el("reuse").textContent=m.existing?"打开本任务点集":"裁剪并保留原分组";
  }
  function listLocal(s,result){
    s.available=result;
    const items=result.items;
    el("buffer").value=result.buffer_m;
    el("local-choices").hidden=!items.length;
    el("local-source").replaceChildren(...items.map((m,i)=>new Option(`${m.task_name} · ${m.name} · ${m.collection.slice(0,6)}`,String(i))));
    const note=(items.length?`找到 ${items.length} 个包含所选范围的点集，点数以裁剪后为准。`:"没有完整包含当前区域和缓冲的冻结点集。可减小缓冲或按区获取。")+
      (result.skipped?`另有 ${result.skipped} 份记录无法核验。`:"");
    el("local-tip").textContent=note;
    describeLocal(s);message(s,note);el("tools").scrollTop=0;
  }
  el("find-local").onclick=()=>{
    const s=session;
    if(!el("buffer").reportValidity())return;
    resetLocal(s);estimate(s,null);
    action(s,"find-local",{revision:current.revision,buffer_m:n("buffer")});
  };
  el("local-source").onchange=()=>describeLocal(session);
  el("reuse").onclick=()=>{
    const s=session,a=s.available,m=a?.items[el("local-source").selectedIndex];
    if(!m||a.buffer_m!==n("buffer")||a.revision!==current.revision){
      resetLocal(s);message(s,"范围或任务已改变，请重新查找本机点集。",true);return;
    }
    action(s,"reuse",{origin:m.origin,collection:m.collection,reviewed:m.reviewed,revision:a.revision,buffer_m:a.buffer_m});
  };
  function setup(){
    const kind=el("kind").value,local=["csv","xyzi"].includes(kind),whole=kind.startsWith("pgda");
    el("local").hidden=!local;el("custom").hidden=kind!=="csv";el("margin-field").hidden=kind!=="ode";
    el("margin").disabled=kind!=="ode";
    el("accept-field").hidden=!whole;
    el("about").textContent=kind==="ode"?"按经纬范围查询，显示预估数和大小。查询余量用于补齐跨越边界的观测帧，不增加使用范围。":
      kind==="csv"?"导入单点记录，不导入 DEM 栅格。":whole?"此点云没有按区索引。需整包下载后裁剪，空间有限时可选 ODE 按区取点。":
      "使用南极立体投影的 X、Y、高程和 RDR 编号，每点 4 个双精度数。";
    el("index-files").hidden=el("online").checked;
    el("index-note").textContent=el("online").checked?"首次约 37 MB。只向 NASA 读取索引，本地点表不会上传。":
      "可复用缓存或指定本地轨道表。无轨号的点仅供查看，XYZI 还需产品索引。";
    el("cap-field").hidden=local&&!el("online").checked;
    el("estimate").textContent=local?"检查点表和空间":"估算数量和下载量";
  }
  function gather(){
    const kind=el("kind").value,local=["csv","xyzi"].includes(kind),online=el("online").checked;
    return {revision:current.revision,kind,buffer_m:n("buffer"),margin_m:kind==="ode"?n("margin"):150,
      online_orbits:online,allow_unflagged:kind==="csv"&&el("unflagged").checked,
      path:local?el("path").value.trim():"",frame:kind==="csv"?el("frame").value:"unverified",
      nrb:online?"":el("nrb").value.trim(),index:online?"":el("index").value.trim(),
      max_bytes:!el("cap-field").hidden&&n("budget")?n("budget")*1e6:0};
  }
  function estimate(s,p){
    s.estimate=p;el("estimated").hidden=!p;el("accept").checked=false;
    if(!p)return;
    const v=p.options;
    for(const [k,key] of Object.entries({kind:"kind",margin:"margin_m",buffer:"buffer_m",path:"path",nrb:"nrb",index:"index"}))el(k).value=v[key];
    el("online").checked=v.online_orbits;el("unflagged").checked=v.allow_unflagged;
    el("budget").value=v.max_bytes?v.max_bytes/1e6:"";el("frame").value=v.kind==="csv"?v.frame:"unverified";setup();
    el("count").textContent=(p.local_bytes?"本地 "+bytes(p.local_bytes)+" · ":"")+(p.estimated!=null?"预估 "+number(p.estimated)+" 点":"导入时统计光斑")+
      (p.kind==="ode"?" · "+p.total+" 片 · 已缓存 "+p.cached+" 片":"");
    el("size").textContent=(p.local_bytes?"":"预计下载 "+bytes(p.download)+"。")+(p.orbit_bytes?"另预留 "+bytes(p.orbit_bytes)+" 核对轨道索引。":"")+
      (p.kind==="ode"?"按帧估算，含分片重叠，实取数和裁剪后数量可能不同。":"")+(p.budget_ok?"":"超过预算，请先调整参数。");
    el("acquire").textContent=p.local_bytes?"导入并核验光斑":p.cached===p.total?"复用并核验光斑":"获取并核验光斑";
    el("acquire").disabled=!p.budget_ok||!el("accept-field").hidden;
  }

  function trackList(s){
    const box=el("orbits"),filter=el("find").value.trim();
    box.replaceChildren();el("track-tools").hidden=!s.split;
    if(!s.split)return;
    let shown=0;
    for(const [orbit,role,core,total] of s.split.groups){
      if(filter&&!String(orbit).includes(filter))continue;
      if(++shown>90)continue;
      const b=node("button");b.type="button";
      b.append(dot(role),"轨 "+orbit+(s.manual[orbit]?" · 手动":""),node("span",undefined,"spacer"),labels[role]+" · "+core+"/"+total);
      b.setAttribute("aria-pressed",String(s.orbit===orbit));
      b.onclick=()=>focus(s,orbit);
      box.append(b);
    }
    el("remaining").textContent=(shown>90?`显示前 90 / ${shown} 轨，可按轨号搜索。`:"")+"数量为区内 / 全部光斑。";
    el("manual").hidden=!!s.split.created||!s.orbit;
    el("role").value=s.manual[s.orbit]||"";
  }
  async function focus(s,orbit){
    if(s.busy||!s.data)return;
    if(s.orbit===orbit)return;
    const seq=++s.seq;
    try{
      const f=orbit==null?null:await call(s,"view",{collection:s.data.meta.id,orbit});
      if(!alive(s)||s.tab!=="split"||s.seq!==seq)return;
      s.focus=f;s.orbit=orbit;
      if(orbit!=null)s.hidden.delete(orbit?s.assignment.get(orbit)||"pending":"unknown");
      trackList(s);draw(s);
      if(f)message(s,(orbit?"第 "+orbit+" 轨":"待核轨号")+" · "+number(f.total)+" 点。"+(s.split?.created?"分组已冻结。":""));
      else message(s,"显示全部轨道");
    }catch(err){message(s,err.message,true);}
  }
  function groups(s,split){
    s.split=split;
    const m=s.data.meta,stats=m.stats,frozen=!!split?.created;
    if(split){
      const opts=split.options;
      for(const k of ["seed","tune","check"])el(k).value=opts[k];
      s.manual={...opts.manual};
    }
    s.assignment=new Map((split?.groups||[]).map(([id,role])=>[id,role]));
    el("badge").textContent=(s.data.previous?"历史研究区 · ":"")+m.name+" · "+when(m.created)+(frozen?"　已冻结 · "+split.reviewed.slice(0,10):"");
    el("settings").hidden=frozen||s.data.previous||!stats.orbits;
    const summary=el("summary");summary.replaceChildren();
    if(split){
      for(const key of roles){
        const g=split.summary[key];
        if(key==="omit"&&!g.orbits)continue;
        const entry=node("div");entry.append(dot(key),labels[key],node("span",undefined,"spacer"),node("strong",`${g.orbits} 轨 · ${number(g.core)} 点`));
        summary.append(entry);
      }
      if(frozen)summary.append(node("p",`种子 ${split.options.seed} · 控制面只使用控制组，终检数据保持隔离。`,"muted"));
    }else if(!stats.orbits)summary.append(node("p","缺少可核验的轨号。请在按区取点中启用在线轨号核对，或指定本地轨号表，再次导入。","warning"));
    if(m.parent)summary.prepend(node("p",`沿用 ${when(m.parent.frozen)} 冻结的用途 · 原点集 ${m.parent.collection.slice(0,10)} · 分组 ${m.parent.reviewed.slice(0,10)}。仅对范围重新统计。`,"muted"));
    if(stats.unassigned)summary.append(node("p",number(stats.unassigned)+" 点待核轨号","warning"));
    el("issues").replaceChildren(node("p",`区外 ${number(stats.outside)} · 重复 ${number(stats.duplicates)} · 不通过 ${number(stats.bad_quality+stats.bad_value)} · 未核质量已排除 ${number(stats.unknown_quality)}`),
      node("p","坐标框架 "+m.frame+" · 半径 1737400 m · 使用缓冲 "+m.area.buffer_m+" m"),
      node("p","核对资料 "+(s.data.orbit_sources.join("、")||"未提供")),node("p","点集 SHA-256 "+m.sha256),
      ...(split?.warnings||m.warnings).map(t=>node("p",t)));
    el("lock").hidden=!split||frozen||s.data.previous;
    el("consent").checked=false;el("freeze").disabled=true;
    trackList(s);
    if(s.tab==="split")draw(s);
  }
  async function openSet(s,id){
    controls(s,true);s.seq++;
    try{
      const d=await call(s,"view",{collection:id});
      if(!alive(s))return;
      s.data=d;s.focus=null;s.orbit=null;s.split=null;s.manual={};s.assignment=new Map();s.hidden.clear();
      el("history").value=id;el("find").value="";
      el("settings").reset();
      tab(s,"split");groups(s,d.frozen);
      message(s,d.previous?"历史点集仍使用原研究区，不能用于当前研究区的新分组。":d.frozen?"已恢复历史分组，轨号和点集摘要已核对。":
        "取点已完成。可检查光斑分布，按整轨划分用途，确认后再冻结。");
    }finally{controls(s,false);}
  }
  async function refresh(s,restore=false){
    const h=await call(s,"history");
    if(!alive(s))return;
    s.history=h.collections;
    el("history").replaceChildren(new Option("查看点集 · "+h.collections.length,""),
      ...h.collections.map(m=>new Option((m.previous?"原区域 · ":"")+(m.frozen?"已冻结 · ":"")+when(m.created)+" · "+m.stats.core+" 点",m.id)));
    if(restore)estimate(s,h.estimate);
    if(h.issues.length)message(s,h.issues.join("　"),true);
  }
  async function action(s,op,data,existing){
    if(!alive(s)||s.job)return;
    s.seq++;controls(s,true);
    try{
      let job=existing||await call(s,op,data);
      if(!alive(s))return;
      const id=job.id;
      while(job.running){
        s.job=id;el("stop").hidden=false;el("stop").disabled=false;
        if(job.total){el("meter").max=job.total;el("meter").value=job.done;}
        message(s,job.stage+(job.received?" · 已接收 "+bytes(job.received):"")+(job.reused?" · 复用 "+job.reused+" 片":"")+(job.points?" · 已保留 "+number(job.points)+" 点":""));
        await new Promise(resolve=>setTimeout(resolve,520));
        if(!alive(s))return;
        job=await call(s,"status");
        if(!alive(s))return;
        if(job.id!==id)throw new Error("后台任务已经切换，请重新打开核对。");
      }
      s.job=null;
      if(job.error)throw new Error(job.error);
      if(op==="find-local")listLocal(s,job.result);
      else if(op==="estimate"){
        estimate(s,job.result);message(s,"估算完成。请核对数量和空间，确认后再获取光斑。");
        el("estimated").scrollIntoView({block:"nearest"});
      }else if(op==="acquire"||op==="reuse"){
        await refresh(s);if(alive(s))await openSet(s,job.result.id);
      }else{
        if(op==="freeze"){
          await refresh(s);if(!alive(s))return;
          el("history").value=s.data.meta.id;
          s.data.frozen=job.result;
        }
        groups(s,job.result);
        message(s,op==="freeze"?"已冻结整轨分组，终检与控制数据分开读取。":"分组预览完成。可点击光斑或轨号复核和调整用途。");
        el("summary").scrollIntoView({block:"nearest"});
      }
      controls(s,false);
    }catch(err){
      if(!alive(s))return;
      s.job=null;controls(s,false);message(s,err.message,true);
      if(data){
        el("retry").hidden=false;
        el("retry").onclick=()=>action(s,op,data);
      }
    }
  }
  async function open(){
    if(!current){status("请先打开任务");return;}
    const s=session={tid:current.id,hidden:new Set(),seq:0};
    dlg.showModal();controls(s,true);message(s,"正在读取激光点历史");
    el("form").reset();resetLocal(s);el("history").replaceChildren();estimate(s,null);setup();tab(s,"source");
    try{
      await refresh(s,true);if(!alive(s))return;
      const job=await call(s,"status");
      if(!alive(s))return;
      const resume=job.running&&["estimate","acquire","find-local","reuse"].includes(job.operation);
      const id=s.history[0]?.id;
      controls(s,false);
      if(!resume&&id)await openSet(s,id);
      else if(dirty)message(s,"当前有未保存的更改。按区取点使用最近一次保存的研究区。");
      else message(s,current.region?"按保存的研究区获取光斑。此处不下载或替换参考 DEM。":"请先保存研究区。");
      if(job.running)await action(s,job.operation,null,job);
    }catch(err){controls(s,false);message(s,err.message,true);}
  }
  el("form").oninput=ev=>{
    const s=session;
    if(ev.target===el("local-source"))return;
    if(ev.target===el("buffer"))resetLocal(s);
    if(ev.target===el("accept")){
      el("acquire").disabled=!s.estimate?.budget_ok||!ev.target.checked;
      return;
    }
    el("retry").hidden=true;estimate(s,null);
    if(ev.target===el("kind"))el("online").checked=!["csv","xyzi"].includes(el("kind").value);
    setup();
  };
  for(const k of ["path","nrb","index"])el(k).addEventListener("input",ev=>{if(!ev.bubbles)el("form").oninput(ev);});
  el("form").onsubmit=ev=>{ev.preventDefault();action(session,"estimate",gather());};
  el("acquire").onclick=()=>action(session,"acquire",{reviewed:session.estimate.reviewed,whole:el("accept").checked});
  el("history").onchange=ev=>{
    if(ev.target.value)openSet(session,ev.target.value).catch(err=>message(session,err.message,true));
  };
  function partition(s){
    const options={seed:n("seed"),tune:n("tune"),check:n("check"),manual:s.manual};
    action(s,"partition",{collection:s.data.meta.id,options});
  }
  el("settings").oninput=()=>{
    groups(session,null);el("retry").hidden=true;message(session,"比例或种子已更改，请重新预览。");
  };
  el("settings").onsubmit=ev=>{ev.preventDefault();partition(session);};
  el("assign").onclick=()=>{
    const s=session;
    if(!s.orbit||s.split?.created)return;
    if(el("role").value)s.manual[s.orbit]=el("role").value;
    else delete s.manual[s.orbit];
    el("lock").hidden=true;partition(s);
  };
  el("find").oninput=()=>trackList(session);
  el("consent").onchange=()=>{el("freeze").disabled=!el("consent").checked;};
  el("freeze").onclick=()=>{
    const s=session;
    if(s.split?.created||!el("consent").checked)return;
    action(s,"freeze",{collection:s.data.meta.id,reviewed:s.split.reviewed,options:s.split.options});
  };
  el("template").onclick=()=>{
    const a=node("a");
    a.href=URL.createObjectURL(new Blob(["point_id,longitude,latitude,height_m,orbit,utc,channel,quality,product_id,version,solar_incidence_deg,slope_deg,sigma_h_m,sigma_xy_m\n"],{type:"text/csv"}));
    a.download="LOLA-points.csv";document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),20000);
  };
  el("stop").onclick=async()=>{
    const s=session;
    el("stop").disabled=true;
    try{await call(s,"stop",{id:s.job});message(s,"正在停止，保留已核对的分片。");}
    catch(err){message(s,err.message,true);}
  };
  el("source").onclick=()=>{tab(session,"source");el("history").value="";};
  el("split").onclick=()=>{tab(session,"split");el("history").value=session.data.meta.id;};
  el("fit").onclick=()=>session.map.fit("region");
  el("all").onclick=()=>{el("find").value="";trackList(session);focus(session,null);};
  el("fit-track").onclick=()=>{
    const s=session,extent=ol.extent.createEmpty();
    for(const [,x,y] of s.focus.points)ol.extent.extendCoordinate(extent,s.map.fromGeo([x,y]));
    s.map.map.getView().fit(extent,{padding:[32,32,32,32],maxZoom:16});
  };
  el("close").onclick=()=>dlg.close();
  dlg.onclose=()=>{if(session)clearMap(session);session=null;};
  $("dc-laser").onclick=$("cn-laser").onclick=open;
  window.laserUI={open};
})();

