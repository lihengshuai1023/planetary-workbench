"use strict";
(() => {
  const el=k=>$("lx-"+k),dlg=el("dialog"),number=v=>v==null?"待核对":v.toLocaleString("zh-CN");
  const bytes=v=>v>=1e9?(v/1e9).toFixed(2)+" GB":v>=1e6?(v/1e6).toFixed(2)+" MB":number(v)+" B";
  const colors={control:"#25e1b4",tune:"#ffba51",check:"#ff82b4",omit:"#c7c7c7",unknown:"#edf2fc",pending:"#65c7ff",gap:"#ff6355"};
  const labels={control:"高程控制",tune:"调参验证",check:"最终检查",omit:"不使用",unknown:"轨号待核",pending:"未分组",gap:"无控制点格"};
  const roles=["control","tune","check","omit"],when=t=>new Date(t).toLocaleString("zh-CN",{hour12:false});
  const comparison=split=>split?.options?.comparison_only===true;
  const roleName=(s,role)=>comparison(s.split)&&role==="tune"?"高程对照":labels[role];
  const verifyFrame="坐标框架未核实，暂不能对照高程。请核对点表资料，在「按区取点」选择相符的坐标框架并重新导入。";
  const dot=role=>{const a=node("i",undefined,"lx-dot");a.style.background=colors[role];return a;};
  function call(s,key,body){
    if(s.dem&&key!=="status"&&key!=="stop")body={...body,dem_scope:s.dem};
    return api(`tasks/${s.tid}/laser/${key}`,body===undefined?"GET":"POST",body);
  }
  function matchesScope(s,record){
    const a=s.dem,b=record.dem_scope;
    return !a&&!b||!!a&&["run","hash","step","sha256"].every(k=>a[k]&&a[k]===b?.[k]);
  }
  let session;
  function alive(s){
    if(!s||session!==s||!dlg.open)return false;
    if(current?.id===s.tid&&taskTicket===s.ticket)return true;
    dlg.close();return false;
  }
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
    if(!alive(s)||mode==="split"&&!s.data)return;
    if(s.locating===s.seq)message(s,"已取消轨道定位。");
    s.seq++;el("retry").hidden=true;
    s.tab=mode;
    el("form").hidden=mode!=="source";el("groups").hidden=mode!=="split";
    for(const k of ["source","split"])el(k).setAttribute("aria-pressed",String(k===mode));
    el("tools").scrollTop=0;
    if(mode==="source"){
      showMap(s,s.dem?s.back.region:current.region);
      metrics([["当前任务",current.name],s.dem?["DEM 运行",s.dem.run.slice(0,8)]:["区域版本",current.revision],["已有点集",s.history?.length??0],["半径 / m","1737400"]]);
      el("note").textContent=s.dem?"按所选 DEM 的影像出图范围取点，不改任务研究区。":
        current.region?"按当前已保存研究区取点。下载后按每个光斑的位置裁剪，排除区域内孔洞。":"请先在研究区页面保存范围。";
    }else{
      showMap(s,s.data.region);
      const m=s.data.meta,t=m.stats;
      metrics([["读取光斑",number(t.read)],["区内光斑",number(t.core)],["外围缓冲",number(t.buffer)],["区内轨道",number(t.core_orbits)]]);
      draw(s);
    }
  }
  function metrics(values){
    el("metrics").replaceChildren(...values.map(([title,value])=>{
      const d=node("div",title);d.title=String(value);d.append(node("strong",String(value)));return d;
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
    el("fit").textContent=s.dem?"定位出图范围":s.tab==="split"&&s.data?.previous?"定位点集范围":"定位研究区";
    if(!region)return;
    const map=s.map=new MoonMap.PairMap(el("map"),editor,p=>{
      if(!alive(s)||s.map!==map)return;
      el("cursor").textContent="经度 "+p[0].toFixed(5)+"°　纬度 "+p[1].toFixed(5)+"°";
    });
    map.show([],fromStored(region),region);
    map.onTiles=(ok,failed)=>{
      if(!alive(s)||s.map!==map||!s.hd)return;
      el("trek").textContent=ok?"高清 · "+ok+" 块":failed?"高清不可用":"加载中";
    };
    const scale=()=>{
      if(!alive(s)||s.map!==map)return;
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
      if(!alive(s)||s.map!==map||s.busy||s.tab!=="split")return;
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
      label.append(c,dot(name),roleName(s,name));legend.append(label);
      map.points.push(layer);layer.setVisible(c.checked);map.map.addLayer(layer);
    };
    const gaps=s.split&&!comparison(s.split);
    if(gaps)visit("gap",gapCells(s));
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
      "。实心为区内，空心为外围。点击光斑查看本轨。"+(gaps?"红格按 16 × 16 网格中心统计，仅提示控制分布。":"");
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
    if(m.comparison_only)el("local-info").textContent+="整轨用途已冻结，仅作高程对照。";
  }
  function listLocal(s,result){
    // 重开时可能恢复了另一次取点的估算，不能配合本次查找的缓冲范围提交。
    if(s.estimate)estimate(s,null);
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
  el("local-source").onchange=()=>{
    const s=session;
    if(!alive(s)||!s.available)return;
    el("retry").hidden=true;describeLocal(s);
    message(s,el("local-tip").textContent);
  };
  el("reuse").onclick=()=>{
    const s=session,a=s.available,m=a?.items[el("local-source").selectedIndex];
    if(!m||a.buffer_m!==n("buffer")||a.revision!==current.revision){
      resetLocal(s);message(s,"范围或任务已改变，请重新查找本机点集。",true);return;
    }
    action(s,"reuse",{origin:m.origin,collection:m.collection,reviewed:m.reviewed,revision:a.revision,buffer_m:a.buffer_m});
  };
  function changeSource(s,kind){
    if(kind===s.kind)return;
    if(s.kind)s.sources[s.kind]={path:el("path").value,online:el("online").checked};
    const last=s.sources[kind];
    el("kind").value=s.kind=kind;
    el("path").value=last?.path||"";
    el("online").checked=last?.online??!["csv","xyzi"].includes(kind);
  }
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
    el("budget").disabled=el("cap-field").hidden;
    el("estimate").textContent=local?"检查点表和空间":"估算数量和下载量";
  }
  function gather(){
    const kind=el("kind").value,local=["csv","xyzi"].includes(kind),online=el("online").checked;
    return {revision:current.revision,kind,buffer_m:n("buffer"),margin_m:kind==="ode"?n("margin"):150,
      online_orbits:online,allow_unflagged:kind==="csv"&&el("unflagged").checked,
      path:local?el("path").value:"",frame:kind==="csv"?el("frame").value:"unverified",
      nrb:online?"":el("nrb").value,index:online?"":el("index").value,
      max_bytes:!el("cap-field").hidden&&n("budget")?n("budget")*1e6:0};
  }
  function estimate(s,p){
    s.estimate=p;el("estimated").hidden=!p;el("accept").checked=false;
    if(!p){el("acquire").disabled=true;return;}
    const v=p.options;
    // 回执会给未启用的字段补默认值，不能据此清空其他来源的路径、预算和余量。
    changeSource(s,v.kind);
    el("buffer").value=v.buffer_m;el("online").checked=v.online_orbits;
    if(v.kind==="ode")el("margin").value=v.margin_m;
    if(["csv","xyzi"].includes(v.kind))el("path").value=v.path;
    if(v.kind==="csv"){
      el("unflagged").checked=v.allow_unflagged;el("frame").value=v.frame;
    }
    if(!v.online_orbits){
      el("nrb").value=v.nrb||"";el("index").value=v.index||"";
      if(v.nrb||v.index)el("index-files").open=true;
    }
    setup();
    if(!el("budget").disabled)el("budget").value=v.max_bytes?v.max_bytes/1e6:"";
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
      const label=core?number(core)+"/"+number(total):"纯缓冲 "+number(total)+" 点";
      b.append(dot(role),"轨 "+orbit+(s.manual[orbit]?" · 手动":""),node("span",undefined,"spacer"),
        (!core&&comparison(s.split)?"":roleName(s,role)+" · ")+label);
      b.setAttribute("aria-pressed",String(s.orbit===orbit));
      b.onclick=()=>focus(s,orbit);
      box.append(b);
    }
    el("remaining").textContent=!shown&&filter?"没有匹配的轨道，可更换轨号或显示全部。":
      (shown>90?`显示前 90 / ${shown} 轨，可按轨号搜索。`:"")+"数量为区内 / 全部光斑。";
    el("manual").hidden=!!s.split.created||comparison(s.split)||!s.orbit;
    el("role").value=s.manual[s.orbit]||"";
  }
  async function focus(s,orbit){
    if(!alive(s)||s.busy||!s.data)return;
    // “显示全部”也会撤回尚未返回的单轨定位。
    const seq=++s.seq;
    if(s.orbit===orbit&&orbit!=null)return;
    if(changedRole(s))el("retry").hidden=true;
    // 读取新轨道期间不允许操作上一次定位的轨道。
    const hadFocus=!!s.focus;
    s.focus=null;s.orbit=null;
    trackList(s);
    if(hadFocus)draw(s);
    if(orbit==null){message(s,"显示全部轨道");return;}
    s.locating=seq;
    message(s,orbit?"正在定位第 "+orbit+" 轨。":"正在定位待核轨号的光斑。");
    try{
      const f=await call(s,"view",{collection:s.data.meta.id,orbit});
      if(!alive(s)||s.tab!=="split"||s.seq!==seq)return;
      s.focus=f;s.orbit=orbit;
      if(!String(orbit).includes(el("find").value.trim()))el("find").value="";
      s.hidden.delete(orbit?s.assignment.get(orbit)||"pending":"unknown");
      trackList(s);draw(s);
      message(s,(orbit?"第 "+orbit+" 轨":"待核轨号")+" · "+number(f.total)+" 点。"+(s.split?.created?"分组已冻结。":""));
    }catch(err){if(s.tab==="split"&&s.seq===seq)message(s,err.message,true);}
    finally{if(s.locating===seq)s.locating=null;}
  }
  function groupCounts(s,summary){
    // Old summaries count all tracks. The frozen rows separate core and buffer.
    const split=s.split,compare=comparison(split);
    const inside=Object.fromEntries(roles.map(k=>[k,[0,0]]));
    let bufferTracks=0,bufferPoints=0,mixedBuffer=0;
    for(const [,role,core,total] of split.groups){
      if(core>0){inside[role][0]++;inside[role][1]+=core;mixedBuffer+=total-core;}
      else{bufferTracks++;bufferPoints+=total;}
    }
    const row=(k,title,n,p)=>{
      const entry=node("div");
      if(k)entry.append(dot(k));else entry.className="lx-buffer";
      entry.append(title,node("span",undefined,"spacer"),node("strong",(n==null?"":number(n)+" 轨 · ")+number(p)+" 点"));
      summary.append(entry);
    };
    for(const k of roles){
      if(compare?k!=="tune":k==="omit"&&!split.summary.omit.orbits)continue;
      row(k,"区内"+roleName(s,k),...inside[k]);
    }
    if(bufferTracks)row(null,"纯缓冲轨",bufferTracks,bufferPoints);
    if(mixedBuffer)row(null,"跨界轨的缓冲点",null,mixedBuffer);
    if(s.data.meta.stats.unassigned){
      const {core,buffer}=s.data.meta.stats;
      const pending=core-roles.reduce((n,k)=>n+inside[k][1],0);
      if(pending)row("unknown","区内轨号待核",null,pending);
      if(buffer>bufferPoints+mixedBuffer)row(null,"缓冲区轨号待核",null,buffer-bufferPoints-mixedBuffer);
    }
    if(compare){
      const note=!inside.tune[0]?"区内没有可用于高程对照的光斑。":
        (inside.tune[0]===1?"只有一轨，仅能查看沿轨高差。":"仅反映有光斑位置的高差。")+
        (split.created?(s.back?"点「返回高程检验」可带回当前点集。":"在「运行与成果」选中 DEM，在「成图诊断」点「检验高程」或「新建高程检验」。"):"冻结后只能用于高差对照，不能改作控制或终检。");
      summary.append(node("p",note,"muted"));
    }else if(split.created)summary.append(node("p",`种子 ${split.options.seed} · 控制面只使用控制组，终检数据保持隔离。`,"muted"));
  }
  function groups(s,split){
    s.split=split;
    const m=s.data.meta,stats=m.stats,frozen=!!split?.created,compare=comparison(split);
    if(split&&!compare){
      const opts=split.options;
      for(const k of ["seed","tune","check"])el(k).value=opts[k];
      s.manual={...opts.manual};
    }
    s.assignment=new Map((split?.groups||[]).map(([id,role])=>[id,role]));
    el("badge").textContent=(s.data.previous?"其他范围 · ":"")+m.name+" · "+when(m.created)+(frozen?"　已冻结 · "+split.reviewed.slice(0,10):"");
    el("settings").hidden=frozen||s.data.previous||!stats.orbits;
    el("regular").hidden=compare;
    el("compare").textContent=compare?"返回常规分组":"仅作高程对照 · 预览";
    el("compare").disabled=!compare&&(stats.core_orbits===0||m.frame==="unverified");
    el("compare-note").hidden=compare;
    el("compare-note").textContent=m.frame==="unverified"?verifyFrame:
      "单轨也能对照 DEM 高差。只用区内有轨号的光斑，不参与拟合或终检。";
    el("lock-text").textContent=compare?"确认仅作高程对照。本点集冻结后不可改作控制、拟合或终检。":
      "确认固定各轨用途，终检点不参与建面、调参或补缺";
    el("freeze").textContent=compare?"冻结对照分组":"冻结本次分组";
    const summary=el("summary");summary.replaceChildren();
    if(split){
      groupCounts(s,summary);
    }else if(!stats.orbits)summary.append(node("p","缺少可核验的轨号。请在按区取点中启用在线轨号核对，或指定本地轨号表，再次导入。","warning"));
    else if(stats.core_orbits===0)summary.append(node("p","区内没有带轨号的光斑。纯缓冲轨不能用于高程对照。","warning"));
    if(m.parent)summary.prepend(node("p",`沿用 ${when(m.parent.frozen)} 冻结的用途 · 原点集 ${m.parent.collection.slice(0,10)} · 分组 ${m.parent.reviewed.slice(0,10)}。仅对范围重新统计。`,"muted"));
    if(stats.unassigned&&!split)summary.append(node("p",number(stats.unassigned)+" 点待核轨号","warning"));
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
    if(!alive(s))return;
    controls(s,true);s.seq++;
    const requested=s.requested={id};
    try{
      const d=await call(s,"view",{collection:id});
      if(!alive(s)||s.requested!==requested)return;
      if(d.meta.id!==id)throw Error("点集记录与所选来源不一致，请重新打开核对。");
      if(s.dem&&d.previous!==false)throw Error("该点集与 DEM 出图范围不符，请重新选择。");
      s.data=d;s.focus=null;s.orbit=null;s.split=s.regular=null;s.manual={};s.assignment=new Map();s.hidden.clear();
      el("history").value=id;el("find").value="";
      el("settings").reset();
      tab(s,"split");groups(s,d.frozen);
      if(!d.meta.stats.core)message(s,(s.dem?"出图范围":"研究区")+"内没有通过质量检查的光斑，请核对范围及「来源与检验限制」。",true);
      else message(s,d.previous?"历史点集保留原取点范围，不能直接用于当前范围的新分组。":
        comparison(d.frozen)?"已恢复仅作高程对照的分组，不能用于建面、拟合或终检。":
        d.frozen?"已恢复历史分组，轨号和点集摘要已核对。":
        d.meta.frame==="unverified"?verifyFrame:
        d.meta.stats.core_orbits===1?"区内只有一轨。查看沿轨高差请点「仅作高程对照 · 预览」，核对后再冻结。":
        "取点已完成。可检查光斑分布，按整轨划分用途，确认后再冻结。");
    }finally{
      if(alive(s)&&s.requested===requested){
        el("history").value=s.tab==="split"?s.data?.meta.id||"":"";
        controls(s,false);
      }
    }
  }
  async function refresh(s,restore=false){
    const h=await call(s,"history");
    if(!alive(s))return;
    if(!matchesScope(s,h))throw Error("点集范围与当前检验不一致，请重新打开。");
    s.history=s.dem?h.collections.filter(c=>c.previous===false):h.collections;
    el("history").replaceChildren(new Option("查看点集 · "+s.history.length,""),
      ...s.history.map(m=>new Option((m.previous?"其他范围 · ":"")+(m.comparison_only?"仅对照 · ":m.frozen?"已冻结 · ":"")+when(m.created)+" · "+m.stats.core+" 点",m.id)));
    if(restore)estimate(s,h.estimate);
    s.issues=h.issues;
  }
  async function action(s,op,data,existing){
    if(!alive(s)||s.busy||s.job)return;
    // 读取中断后，未改参数时再次点击主按钮也只恢复同一作业。
    if(!existing&&!el("retry").hidden&&s.resume?.op===op){
      if(op==="partition"&&(!s.resume.data||comparison(data)!==comparison(s.resume.data))){
        message(s,"上次分组预览的状态尚未确认，请先点「重试」恢复原预览，再切换用途。",true);
        return;
      }
      existing=s.resume.job;
    }
    s.resume=null;
    s.seq++;controls(s,true);
    let job=existing;
    try{
      if(!job)job=await call(s,op,data);
      if(!alive(s))return;
      if(!matchesScope(s,job)){job=data=null;throw Error("后台作业对应其他范围，请重新打开核对。");}
      const id=job.id;
      while(job.running){
        s.job=id;el("stop").hidden=false;el("stop").disabled=s.stopping===id;
        if(job.total){el("meter").max=job.total;el("meter").value=job.done;}
        message(s,s.stopping===id?"正在停止，保留已核对的分片。":
          job.stage+(job.received?" · 已接收 "+bytes(job.received):"")+(job.reused?" · 复用 "+job.reused+" 片":"")+(job.points?" · 已保留 "+number(job.points)+" 点":""));
        await new Promise(resolve=>setTimeout(resolve,520));
        if(!alive(s))return;
        const next=await call(s,"status");
        if(!alive(s))return;
        if(next.id!==id||!matchesScope(s,next)){job=data=null;throw new Error("后台任务已经切换，请重新打开核对。");}
        job=next;
      }
      s.job=null;s.stopping=null;
      if(job.error)throw new Error(job.error);
      if(op==="find-local")listLocal(s,job.result);
      else if(op==="estimate"){
        estimate(s,job.result);message(s,"估算完成。请核对数量和空间，确认后再获取光斑。");
        el("estimated").scrollIntoView({block:"nearest"});
      }else if(op==="acquire"||op==="reuse"){
        await refresh(s);if(alive(s))await openSet(s,job.result.id);
      }else{
        if(data&&(job.result.collection!==data.collection||comparison(job.result)!==comparison(data)||
          op==="freeze"&&(!job.result.created||job.result.reviewed!==data.reviewed))){
          job=data=null;
          throw new Error("分组回执与所选点集、用途或版本不符，请重新打开核对。");
        }
        if(s.data?.meta.id!==job.result.collection){
          await openSet(s,job.result.collection);
          if(!alive(s))return;
        }
        if(op==="freeze"){
          await refresh(s);if(!alive(s))return;
          el("history").value=s.data.meta.id;
          s.data.frozen=job.result;
        }
        groups(s,job.result);
        message(s,comparison(job.result)?(op==="freeze"?
          (s.back?"已冻结对照组。点「返回高程检验」继续核对当前 DEM。":"已冻结对照组。下一步做 DEM 高程检验，选取该组后可查看高差。"):
          "高程对照预览完成，尚未冻结。请核对区内轨数和点数，确认后再冻结。"):
          op==="freeze"?"已冻结整轨分组，终检与控制数据分开读取。":"分组预览完成。可点击光斑或轨号复核和调整用途。");
        el(el("lock").hidden?"summary":"lock").scrollIntoView({block:"nearest"});
      }
      controls(s,false);
    }catch(err){
      if(!alive(s))return;
      s.job=null;controls(s,false);message(s,err.message,true);
      // 状态读取或显示失败时保留原作业，只重读进度/结果，避免再发起整包下载或冻结。
      const resume=job&&!job.error?job:null;
      if(resume)s.resume={op,job,data};
      if(data||resume){
        el("retry").hidden=false;
        el("retry").onclick=()=>{if(!el("retry").hidden)return action(s,op,data,resume);};
      }
    }
  }
  async function open(fromHeight){
    if(!current){status("请先打开任务");return;}
    if(session)clearMap(session);
    const back=typeof fromHeight?.resume==="function"?fromHeight:null;
    const s=session={tid:current.id,ticket:taskTicket,hidden:new Set(),seq:0,sources:{},back,dem:back?.dem};
    el("close").textContent=back?"返回高程检验":"关闭";
    dlg.showModal();controls(s,true);message(s,"正在读取激光点历史");
    el("form").reset();s.kind=el("kind").value;
    resetLocal(s);el("history").replaceChildren();estimate(s,null);setup();tab(s,"source");
    try{
      await refresh(s,true);if(!alive(s))return;
      const job=await call(s,"status");
      if(!alive(s))return;
      if(job.running&&!matchesScope(s,job)){
        controls(s,false);
        return message(s,"此任务正在处理另一范围的激光点。请等它结束后再打开，原作业仍在继续。",true);
      }
      const resume=job.running&&["estimate","acquire","find-local","reuse"].includes(job.operation);
      const prior=back?.id&&s.history.find(c=>c.id===back.id&&!c.previous);
      const id=job.running?job.collection:prior?.id||s.history[0]?.id;
      controls(s,false);
      if(!resume&&id)await openSet(s,id);
      else if(s.dem)message(s,"按 DEM 出图范围获取光斑。可先查找本机点集，或导入本地光斑表。");
      else if(dirty)message(s,"当前有未保存的更改。按区取点使用最近一次保存的研究区。");
      else message(s,current.region?"按保存的研究区获取光斑。此处不下载或替换参考 DEM。":"请先保存研究区。");
      if(job.running)await action(s,job.operation,null,job);
      if(alive(s)&&s.issues.length)message(s,[el("status").textContent,...s.issues].join("　"),true);
    }catch(err){controls(s,false);message(s,err.message,true);}
  }
  el("form").oninput=ev=>{
    const s=session;
    if(!alive(s)||ev.target===el("local-source"))return;
    if(ev.target===el("buffer"))resetLocal(s);
    el("retry").hidden=true;
    if(ev.target===el("accept")){
      el("acquire").disabled=!s.estimate?.budget_ok||!ev.target.checked;
      return;
    }
    if(s.estimate)message(s,"来源或参数已更改，请重新检查。");
    estimate(s,null);
    if(ev.target===el("kind"))changeSource(s,el("kind").value);
    setup();
  };
  for(const k of ["path","nrb","index"])el(k).addEventListener("input",ev=>{if(!ev.bubbles)el("form").oninput(ev);});
  el("form").onsubmit=ev=>{ev.preventDefault();action(session,"estimate",gather());};
  el("acquire").onclick=()=>{
    const s=session;
    if(!alive(s)||!s.estimate?.budget_ok||el("acquire").disabled)return;
    return action(s,"acquire",{reviewed:s.estimate.reviewed,whole:el("accept").checked});
  };
  el("history").onchange=ev=>{
    const s=session,id=ev.target.value;
    if(!id){tab(s,"source");return;}
    openSet(s,id).catch(err=>{if(s.requested?.id===id)message(s,err.message,true);});
  };
  function partition(s,manual=s.manual){
    const options={seed:n("seed"),tune:n("tune"),check:n("check"),manual};
    action(s,"partition",{collection:s.data.meta.id,options});
  }
  el("settings").oninput=()=>{
    groups(session,null);el("retry").hidden=true;message(session,"比例或种子已更改，请重新预览。");
  };
  const changedRole=s=>s.split&&!comparison(s.split)&&s.orbit&&el("role").value!==(s.manual[s.orbit]||"");
  el("compare").onclick=()=>{
    const s=session;
    if(!alive(s)||s.busy||!s.data||s.data.previous||s.split?.created||el("settings").hidden||el("compare").disabled)return;
    if(!el("retry").hidden&&s.resume?.op==="freeze"){
      message(s,"冻结状态尚未确认，请先点「重试」核对原分组。",true);
      return;
    }
    if(comparison(s.split)){
      el("retry").hidden=true;
      groups(s,s.regular);
      message(s,s.regular?"已恢复常规分组预览，请重新确认后再冻结。":"已返回常规分组。请核对比例并重新预览。");
      return;
    }
    el("consent").checked=false;el("freeze").disabled=true;
    if(changedRole(s)||Object.keys(s.manual).length){
      message(s,"仍为常规分组。请先把人工指定的轨道改回「自动分组」并重算，避免把不使用的轨道纳入对照。",true);
      return;
    }
    s.regular=s.split;
    s.hidden.delete("tune");
    el("lock").hidden=true;
    return action(s,"partition",{collection:s.data.meta.id,options:{comparison_only:true}});
  };
  el("settings").onsubmit=ev=>{
    ev.preventDefault();
    if(comparison(session.split)||session.split?.created||session.data?.previous)return;
    if(changedRole(session)){message(session,"用途尚未更新。请点「指定并重算」后核对分组。");return;}
    partition(session);
  };
  el("role").onchange=()=>{
    const s=session;
    if(!alive(s)||!s.split||s.split.created||comparison(s.split))return;
    el("retry").hidden=true;el("consent").checked=false;el("freeze").disabled=true;
    el("lock").hidden=!!changedRole(s);
    message(s,changedRole(s)?"用途尚未更新。请点「指定并重算」后核对分组。":"已保留预览中的用途。");
  };
  el("assign").onclick=()=>{
    const s=session;
    if(!alive(s)||s.busy||!s.orbit||!s.split||s.split.created||comparison(s.split))return;
    const manual={...s.manual};
    if(el("role").value)manual[s.orbit]=el("role").value;
    else delete manual[s.orbit];
    el("consent").checked=false;el("freeze").disabled=true;
    el("lock").hidden=true;partition(s,manual);
  };
  el("find").oninput=()=>{
    const s=session;
    if(!alive(s)||s.busy)return;
    if(s.locating===s.seq)message(s,"已取消轨道定位。");
    s.seq++;
    if(s.orbit!=null&&!String(s.orbit).includes(el("find").value.trim()))focus(s,null);
    else{
      const pending=changedRole(s)?el("role").value:null;
      trackList(s);
      if(pending!=null)el("role").value=pending;
    }
  };
  el("consent").onchange=()=>{el("retry").hidden=true;el("freeze").disabled=!el("consent").checked;};
  el("freeze").onclick=()=>{
    const s=session;
    if(!alive(s)||!s.split||s.split.created||el("lock").hidden||changedRole(s)||!el("consent").checked)return;
    action(s,"freeze",{collection:s.data.meta.id,reviewed:s.split.reviewed,options:s.split.options});
  };
  el("template").onclick=()=>{
    const a=node("a");
    a.href=URL.createObjectURL(new Blob(["point_id,longitude,latitude,height_m,orbit,utc,channel,quality,product_id,version,solar_incidence_deg,slope_deg,sigma_h_m,sigma_xy_m\n"],{type:"text/csv"}));
    a.download="LOLA-points.csv";document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),20000);
  };
  el("stop").onclick=async()=>{
    const s=session,id=s?.job;
    if(!alive(s)||!id||s.stopping===id)return;
    s.stopping=id;
    el("stop").disabled=true;
    message(s,"正在停止，保留已核对的分片。");
    try{await call(s,"stop",{id});}
    catch(err){
      if(!alive(s)||s.stopping!==id)return;
      s.stopping=null;
      if(id===s.job){el("stop").disabled=false;message(s,err.message,true);}
    }
  };
  el("source").onclick=()=>{tab(session,"source");el("history").value="";};
  el("split").onclick=()=>{tab(session,"split");el("history").value=session.data.meta.id;};
  el("fit").onclick=()=>session.map.fit("region");
  el("all").onclick=()=>{el("find").value="";focus(session,null);};
  el("fit-track").onclick=()=>{
    const s=session,extent=ol.extent.createEmpty();
    for(const [,x,y] of s.focus.points)ol.extent.extendCoordinate(extent,s.map.fromGeo([x,y]));
    s.map.map.getView().fit(extent,{padding:[32,32,32,32],maxZoom:16});
  };
  el("close").onclick=()=>{
    const s=session;
    if(s?.back&&!s.busy&&s.tab==="split"&&s.split?.created&&!s.data.previous&&
       s.data.meta.id===el("history").value&&s.split.reviewed===s.data.frozen?.reviewed){
      s.chosen={id:s.data.meta.id,frozen:s.split.reviewed};
    }
    dlg.close();
  };
  dlg.onclose=()=>{
    if(dlg.open)return;
    const s=session;session=null;
    if(s)clearMap(s);
    if(s?.back&&current?.id===s.tid&&taskTicket===s.ticket)s.back.resume(s.chosen);
  };
  $("dc-laser").onclick=$("cn-laser").onclick=open;
  window.laserUI={open};
})();

