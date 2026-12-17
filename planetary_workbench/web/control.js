"use strict";
(() => {
  const el=id=>$("cn-"+id);
  const stages={running:"匹配中",queued:"已排队",failed:"失败",interrupted:"中断",cancelled:"已取消",succeeded:"完成"};
  const active=r=>r&&["queued","running"].includes(r.status);
  const fmt=(n,unit="",digits=2)=>Number.isFinite(n)?n.toLocaleString("zh-CN",{maximumFractionDigits:digits})+unit:"—";
  const row=()=>node("div",undefined,"cn-row");
  const stamp=date=>new Date(date).toLocaleString("zh-CN",{hour12:false});
  const model=type=>({affine:"仿射变换",homography:"单应变换"})[type]||type;
  const fields=[
    ["ratio","近邻比上限",.1,.95,.78,"比值越低，对两个候选特征的区分要求越高。"],
    ["error","几何偏差上限 / 像素",.1,100,4,"按原图像素衡量像对拟合偏差，与相机重投影残差不同。"],
    ["min_pair","每对最少匹配数",4,500,12,"不足时整对剔除。"],
    ["min_views","每点最少影像数",2,12,2,"保留至少在指定景数可见的同名点。"],
    ["cell_limit","每格匹配上限",0,500,20,"按 8 × 8 网格控制点位密度，填 0 不限。"]
  ];
  let task,epoch=0,jobSeq=0,historySeq=0,timer,watchId,handOff,prefix;
  let runs=[],inputs=[],files=new Map(),chosen=new Set(),page=0,busy=false;
  let network=null,baseId=null,pairIndex=0,dual=false,focus=null,excluded=new Set();
  let refs=[],byImage=[],pointMap=new Map(),filtered=[],position=-1;
  let viewers=[],pictures=new Map(),imageRequest=null,frame=0;
  const root=()=>`tasks/${task}/control`;
  const request=(suffix="",body)=>api(root()+suffix,body===undefined?"GET":"POST",body);
  const live=id=>id===epoch&&task===current?.id&&$("workspace").dataset.view==="control-panel";
  const val=(id,value)=>el(id).setAttribute("aria-pressed",String(value));
  const unsaved=()=>!!network&&(!network.version||excluded.size>0);
  const leave=()=>!unsaved()||confirm("当前筛选或标记尚未另存。要放弃更改吗？");
  function btn(title,action){
    const b=node("button",title);b.type="button";b.onclick=action;return b;
  }
  function option(title,value){
    const o=node("option",title);o.value=value;return o;
  }
  function message(text="",error=false){
    el("message").hidden=!text;el("message").textContent=text;
    el("message").classList.toggle("error",error);
  }
  function filterFields(id){
    for(const [key,label,min,max,value,help] of fields){
      const l=node("label",label),i=node("input");
      i.type="number";i.id="cn-"+id+"-"+key;i.name=key;i.required=true;
      i.min=min;i.max=max;i.step=min<1?"any":1;i.value=i.defaultValue=value;
      l.title=help;l.append(i);el(id).append(l);
    }
  }
  filterFields("initial");filterFields("thresholds");
  function filters(id){
    return Object.fromEntries(fields.map(([k])=>[k,el(id+"-"+k).valueAsNumber]));
  }
  function restoreFilters(){
    if(!network)return;
    el("reset").textContent=network.version?"还原参数":"返回保存版";
    for(const [key] of fields)el("thresholds-"+key).value=network.filters[key];
    el("thresholds-min_views").max=network.images.length;
  }
  function tab(review){
    const inspect=review&&!!network;
    el("review").hidden=!inspect;el("build").hidden=inspect;
    val("build-tab",!inspect);val("inspect-tab",inspect);
    el("inspect-tab").disabled=!network;
    if(inspect)paint();
  }
  function side(filter){
    el("filter").hidden=!filter;el("points").hidden=filter;
    val("filter-tab",filter);val("points-tab",!filter);
  }
  function buttons(){
    const running=runs.find(active);
    el("start").disabled=busy||!!running||!prefix||chosen.size<2||chosen.size>12;
    el("history").disabled=busy||!runs.length;
    for(const key of ["refresh","cancel","apply","json","csv","save","adjust","reset"])el(key).disabled=busy;
    if(!network)return;
    const saved=network.version&&!excluded.size;
    el("json").disabled=el("csv").disabled=busy||!saved;
    el("save").disabled=busy||!!saved;
    el("apply").disabled=busy||!!excluded.size;
    el("apply").title=excluded.size?"先另存或取消手动剔除标记":"修改阈值后可再次筛选";
    const pair=network.pairs[pairIndex];
    const cub=pair&&[pair.left,pair.right].every(i=>/\.cub$/i.test(network.images[i].name));
    el("adjust").hidden=!(dual&&saved&&cub&&!network.stale&&pair.kept>=30);
    el("adjust").title="还需已定标并具备相机信息的两景 CUB";
    el("note").textContent=(network.stale?"来源影像已变化，仅供复查。":"")+
      (excluded.size?`已标记剔除 ${excluded.size} 个点，另存后重新计算连通性。`:
        !saved?"当前为筛选预览，另存后可导出。":dual&&cub?"平差需至少 30 条保留匹配和已定标相机影像。":"原图像素中心坐标在界面和 JSON 从 0 起算，CSV 从 1 起算。");
  }
  function setBusy(value){
    busy=value;buttons();
    for(const id of ["setup","filter"])for(const input of el(id).querySelectorAll("input,select"))input.disabled=value;
  }
  async function action(work){
    if(busy)return;
    const ticket=epoch;
    setBusy(true);message();
    try{await work(()=>live(ticket));}
    catch(error){if(live(ticket))message(error.message,true);}
    finally{if(live(ticket))setBusy(false);}
  }

  function showChosen(){
    for(const i of el("choices").querySelectorAll("input"))i.checked=chosen.has(i.value);
    el("ready").textContent="已选 "+chosen.size+" / 12 景";
    el("chosen").replaceChildren();
    for(const id of chosen){
      const file=files.get(id),r=row(),title=node("span",file.name);title.title=file.path;
      const remove=btn("移除",()=>{chosen.delete(id);showChosen();});
      r.append(title,remove);el("chosen").append(r);
    }
    el("initial-min_views").max=Math.max(2,chosen.size);
    el("clear").disabled=!chosen.size;
    el("build-note").textContent=prefix?
      (chosen.size>=2?"将匹配 "+(chosen.size*(chosen.size-1)/2)+" 对影像。":"")+"生成影像间同名点，不含地面控制点。":"未检测到可用的匹配环境，请先检查运行环境。";
    buttons();
  }
  function choices(){
    const query=el("find").value.trim().toLowerCase(),limit=60;
    const items=inputs.filter(f=>[f.name,f.path,f.product].join(" ").toLowerCase().includes(query));
    const list=el("choices");list.replaceChildren();
    for(const file of items.slice(page*limit,(page+1)*limit)){
      const label=node("label"),box=node("input"),text=node("span");
      box.type="checkbox";box.value=file.id;box.disabled=!file.eligible;box.checked=chosen.has(file.id);
      box.onchange=()=>{
        if(box.checked&&chosen.size>=12){box.checked=false;message("最多添加 12 景影像，请先移除不需要的影像。",true);return;}
        if(box.checked)chosen.add(file.id);else chosen.delete(file.id);
        message();showChosen();
      };
      label.title=file.path;
      text.append(node("strong",file.name),node("small",file.reason||file.path));
      label.append(box,text);
      if(file.selected)label.append(node("em","任务已选"));
      list.append(label);
    }
    if(!items.length)list.append(node("p",inputs.length?"未找到匹配的影像。":"请先从「本地输入」登记影像，返回后即可选择。","muted"));
    el("count").textContent=fmt(items.length)+" 个文件 · 第 "+(page+1)+" / "+Math.max(1,Math.ceil(items.length/limit))+" 页";
    el("prev-page").disabled=!page;el("next-page").disabled=(page+1)*limit>=items.length;
    list.scrollTop=0;
  }
  el("find").oninput=()=>{page=0;choices();};
  el("prev-page").onclick=()=>{page--;choices();};
  el("next-page").onclick=()=>{page++;choices();};
  el("clear").onclick=()=>{chosen.clear();showChosen();message();};
  el("selected").onclick=()=>{
    const selected=inputs.filter(f=>f.selected),valid=selected.filter(f=>f.eligible);
    if(!valid.length||valid.length>12){message(!valid.length?"请在本地输入中勾选可用影像。":"已勾选 "+valid.length+" 景可用影像，请手动选择其中 2–12 景。",true);return;}
    chosen=new Set(valid.map(f=>f.id));showChosen();
    message(selected.length>valid.length?"已跳过 "+(selected.length-valid.length)+" 个不可用文件。":"");
  };
  el("setup").addEventListener("invalid",e=>{if(e.target.closest("details"))e.target.closest("details").open=true;},true);
  el("setup").onsubmit=event=>{
    event.preventDefault();
    if(!leave())return;
    action(async valid=>{
      const run=await request("",{ids:[...chosen],options:{features:el("features").valueAsNumber,model:el("model").value,
        tolerance:el("tolerance").valueAsNumber},filters:filters("initial")});
      if(!valid())return;
      dropNetwork();watchId=run.id;tab(false);listRuns([run,...runs.filter(r=>r.id!==run.id)],run.id);
    });
  };
  function listRuns(records,select){
    runs=records;
    const history=el("history"),previous=history.value;
    history.replaceChildren();
    for(const run of records){
      const base=stamp(run.created_at)+" · "+run.inputs.length+" 景 · ";
      if(!run.versions.length)history.append(option(base+stages[run.status],run.id));
      run.versions.forEach((v,i)=>history.append(option(base+"筛选 "+(run.versions.length-i)+" · "+fmt(v.summary.points," 点"),run.id+"/"+v.id)));
    }
    if(!history.length)history.append(option("暂无控制网记录",""));
    const key=select||(network?network.run_id+"/"+baseId:previous);
    if([...history.options].some(o=>o.value===key))history.value=key;
    const running=runs.find(active);
    el("activity").hidden=!running;
    clearTimeout(timer);
    if(running){
      el("stage").textContent=running.message+(running.total?` · ${running.completed} / ${running.total}`:"");
      if(running.total){el("progress").max=running.total;el("progress").value=running.completed;}
      else el("progress").removeAttribute("value");
      timer=setTimeout(poll,1100);
    }
    buttons();
    if(watchId){
      const run=records.find(r=>r.id===watchId);
      if(run&&!active(run)){
        watchId=null;
        if(run.versions.length)loadNetwork(run.id,run.versions[0].id);
        else{tab(false);message(run.message||stages[run.status],run.status!=="cancelled");}
      }
    }
  }
  async function poll(){
    const owner=epoch,ticket=++historySeq;
    try{
      const records=await request("/runs");
      if(live(owner)&&historySeq===ticket)listRuns(records);
    }catch(error){
      if(live(owner)&&historySeq===ticket){message(error.message,true);timer=setTimeout(poll,3000);}
    }
  }
  el("cancel").onclick=()=>action(async valid=>{
    const running=runs.find(active);if(!running)return;
    const result=await request("/"+running.id+"/cancel",{});
    if(valid()){historySeq++;listRuns(runs.map(r=>r.id===result.id?result:r));}
  });
  function changeHistory(){
    const [id,version]=el("history").value.split("/");
    const run=runs.find(r=>r.id===id);if(!run)return;
    if(!leave()){el("history").value=network.run_id+"/"+baseId;return;}
    watchId=null;
    if(version)loadNetwork(id,version);
    else{
      dropNetwork();tab(false);message(active(run)?"":run.message,["failed","interrupted"].includes(run.status));
      chosen=new Set(run.inputs.filter(f=>files.get(f.id)?.eligible).map(f=>f.id));
      showChosen();
      if(active(run))watchId=id;
    }
  }
  el("history").onchange=changeHistory;
  async function loadNetwork(id,version){
    const owner=epoch,seq=++jobSeq;
    el("history").value=id+"/"+version;message("正在读取控制网…");
    try{
      const data=await request("/"+id+"/"+version);
      if(!live(owner)||jobSeq!==seq)return;
      message();setNetwork(data,version,true);
    }catch(error){if(live(owner)&&jobSeq===seq)message(error.message,true);}
  }
  function dropNetwork(){
    jobSeq++;network=null;excluded.clear();baseId=null;focus=null;refs=[];byImage=[];pointMap.clear();filtered=[];
    disconnect();discardPictures();
  }
  function setNetwork(data,version,reset=false){
    if(reset||network?.run_id!==data.run_id){
      discardPictures();pairIndex=0;dual=false;
    }
    network=data;baseId=version;excluded.clear();focus=null;
    pointMap=new Map(data.points.map(p=>[p.id,p]));
    // 一个候选匹配只保存一次，通过编号关联两景与像对。不同像对的同一条轨迹在全网列表中去重。
    refs=[];byImage=data.images.map(()=>[]);
    const listed=new Set();
    for(const pair of data.pairs){
      pair.first=refs.length;
      for(const match of pair.matches){
        const i=refs.length,track=match[6];
        refs.push({pair,match,listed:!track||!listed.has(track)});
        if(track)listed.add(track);
        byImage[pair.left].push(i);byImage[pair.right].push(i);
      }
    }
    const selector=el("pair-select");
    selector.replaceChildren(...data.pairs.map((p,i)=>option(
      `${p.left+1} ＋ ${p.right+1} · 保留 ${p.kept} / ${p.total} · ${data.images[p.left].name} ＋ ${data.images[p.right].name}`,i)));
    selector.value=pairIndex;
    el("id").value="";el("state").value=data.points.length?"kept":"";
    restoreFilters();summary();side(false);tab(true);showViews();buttons();
  }
  function refilter(save){
    if(!network)return;
    const source=network,base=baseId;
    const body={filters:save?network.filters:filters("thresholds"),save,base_version:base};
    if(excluded.size)body.excluded=[...excluded];
    action(async valid=>{
      const data=await request("/"+source.run_id+"/filter",body);
      if(!valid()||network!==source)return;
      setNetwork(data,save?data.version:base);
      if(save){
        message("已另存控制网，原版本保留在历史记录中。");
        await poll();
      }else message("已在原始候选中重新筛选。可继续调整，或另存当前结果。");
    });
  }
  el("filter").onsubmit=e=>{e.preventDefault();refilter(false);};
  el("reset").onclick=()=>{
    if(network.version)restoreFilters();
    else if(leave())loadNetwork(network.run_id,baseId);
  };
  el("save").onclick=()=>refilter(true);
  el("build-tab").onclick=()=>tab(false);
  el("inspect-tab").onclick=()=>tab(true);
  el("points-tab").onclick=()=>side(false);
  el("filter-tab").onclick=()=>side(true);

  function summary(){
    const s=network.summary,block=el("summary");block.replaceChildren();
    for(const [n,title] of [[network.images.length,"景"],[s.points,"同名点"],[s.measures,"量测"],[s.kept,"保留匹配"]]){
      const span=node("span");span.append(node("strong",fmt(n)),title);block.append(span);
    }
    block.append(node("span",s.connected?"全网连通":s.components.length+" 个连通组","cn-tag"+(s.connected?"":" cn-alert")));
    const singles=s.components.filter(c=>c.length===1).map(c=>c[0]+1);
    if(singles.length)block.append(node("span","孤立影像 "+singles.join("、"),"cn-tag cn-alert"));
    if(!network.version)block.append(node("span","预览","cn-tag cn-alert"));
    if(s.excluded)block.append(node("span","累计手动剔除 "+s.excluded,"muted"));
    block.append(node("span",undefined,"spacer"),btn("质量详情"+(s.warnings.length?" · "+s.warnings.length+" 条提示":""),quality));
  }
  function table(headers,rows){
    const t=node("table"),head=t.createTHead().insertRow(),body=t.createTBody();
    for(const title of headers)head.append(node("th",title));
    for(const cells of rows){
      const row=body.insertRow();
      for(const cell of cells)row.insertCell().append(cell);
    }
    return t;
  }
  const rejection=p=>Object.entries(p.rejected||{}).map(([reason,n])=>reason+" "+n).join(" · ");
  function quality(){
    const s=network.summary,b=el("report-body"),opts=network.options;
    b.replaceChildren(node("p",network.algorithm+" · "+model(opts.model)+" · 每景最多 "+opts.features+" 个特征 · 拟合容差 "+opts.tolerance+" px"));
    b.append(node("p","候选 "+fmt(s.candidates)+" 条 · 保留 "+fmt(s.kept)+" 条 · 连通组 "+s.components.map(group=>"["+group.map(i=>i+1).join("、")+"]").join("　")));
    for(const warning of s.warnings)b.append(node("p",warning,"warning"));
    b.append(node("p","占格率表示 8 × 8 网格中含量测的格子比例。像对取两景较低值。拟合偏差以原图像素计，无法据此判定相机重投影精度。","muted"));
    b.append(table(["序号","影像","尺寸","特征","量测","占格率"],network.images.map((f,i)=>
      [i+1,f.name,f.width+" × "+f.height,fmt(f.features),fmt(f.measures),fmt(f.coverage,"%")])));
    b.append(node("p","点击像对编号检查两景之间的匹配。","muted"));
    b.append(table(["像对","保留 / 候选","中位偏差","P95","占格率","剔除原因与说明"],network.pairs.map((p,i)=>
      [btn((p.left+1)+" ＋ "+(p.right+1),()=>{el("report").close();choosePair(i);}),
        p.kept+" / "+p.total,fmt(p.median_px),fmt(p.p95_px),fmt(p.coverage,"%"),[p.note,rejection(p)].filter(Boolean).join(" · ")||"—"])));
    el("report").showModal();
  }
  el("report-close").onclick=()=>el("report").close();
  async function artifact(suffix,signal){
    const response=await fetch("/api/"+root()+"/"+network.run_id+"/"+suffix,{signal,
      headers:{Authorization:"Bearer "+sessionStorage.getItem("workbench-token")}});
    if(!response.ok)throw Error((await response.json()).error||"读取文件失败");
    return response.blob();
  }
  for(const format of ["json","csv"])el(format).onclick=()=>action(async valid=>{
    const blob=await artifact(network.version+"/export."+format);
    if(!valid())return;
    const a=node("a");a.href=URL.createObjectURL(blob);a.download="control-network."+format;a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  });
  el("adjust").onclick=()=>action(async()=>{
    const p=network.pairs[pairIndex];
    await window.productionUI.useNetwork([p.left,p.right].map(i=>network.images[i].id),{run_id:network.run_id,version:network.version});
    status("已带入控制网与两景影像，请核对相机信息和双景平差方案。");
  });

  // 原图坐标从像素中心 0 开始；预览图和画布尺寸均不参与几何筛选。
  const measure=(ref,index)=>ref.match.slice(ref.pair.left===index?0:2,ref.pair.left===index?2:4);
  const labelFor=i=>refs[i].match[6]||"候选 "+(i+1);
  const qualityOf=ref=>ref.match[7]||"保留";
  function matchesFilter(ref,mode){
    return !mode||(mode==="kept")===!!ref.match[6];
  }
  function updateList(){
    const query=el("id").value.trim().toLowerCase(),mode=el("state").value,pair=network.pairs[pairIndex];
    const start=dual?pair.first:0,end=dual?start+pair.matches.length:refs.length;
    filtered=[];
    for(let i=start;i<end;i++){
      const ref=refs[i];
      if((dual||ref.listed)&&matchesFilter(ref,mode)&&(!query||labelFor(i).toLowerCase().includes(query)))filtered.push(i);
    }
    position=filtered.indexOf(focus);
    if(position<0&&focus!==null&&refs[focus].match[6])position=filtered.findIndex(i=>refs[i].match[6]===refs[focus].match[6]);
    if(position<0)position=filtered.length?0:-1;
    focus=filtered[position]??null;showPoint();paint();
  }
  function setFocus(index,center=false){
    focus=index;position=filtered.indexOf(index);
    if(position<0&&refs[index].match[6])position=filtered.findIndex(i=>refs[i].match[6]===refs[index].match[6]);
    if(position<0){el("id").value="";updateList();}
    side(false);showPoint();
    if(center)centerFocus(false);
    paint();
  }
  function focusedXY(image){
    if(focus===null)return null;
    const ref=refs[focus],point=pointMap.get(ref.match[6]);
    if(point)return point.measures.find(m=>m[0]===image)?.slice(1);
    return [ref.pair.left,ref.pair.right].includes(image)?measure(ref,image):null;
  }
  function centerFocus(zoom){
    el("overlay").checked=true;
    for(const view of viewers){
      const p=focusedXY(view.index);if(!p)continue;
      view.center=p;if(zoom)view.scale=Math.max(4,view.scale);
    }
    paint();
  }
  function showPoint(){
    el("prev").disabled=position<=0;el("next").disabled=position<0||position+1>=filtered.length;
    el("index").textContent=fmt(position+1)+" / "+fmt(filtered.length);
    const point=el("point"),list=el("point-list");point.replaceChildren();list.replaceChildren();
    if(focus===null){
      const pair=network.pairs[pairIndex];
      point.append(node("p",dual&&pair.note?pair.note:network.summary.candidates?"没有符合显示条件的点。":"没有候选匹配。请在质量详情中检查像对说明。","muted"));return;
    }
    const ref=refs[focus],p=ref.pair,match=ref.match,id=match[6],marked=excluded.has(id);
    point.append(node("span",marked?"待剔除":id?"保留":"剔除","cn-tag"+(!id||marked?" cn-alert":"")),node("strong",labelFor(focus)));
    if(!id)point.append(node("p",qualityOf(ref),"error"));
    point.append(node("p",`像对 ${p.left+1} ＋ ${p.right+1} · 近邻比 ${fmt(match[4],"",3)} · 偏差 ${fmt(match[5]," px")}`));
    const track=pointMap.get(id)?.measures||[[p.left,...match.slice(0,2)],[p.right,...match.slice(2,4)]];
    const d=node("details");d.open=true;
    d.append(node("summary",track.length+" 景量测 · 列 / 行（0 基）"));
    for(const [index,x,y] of track){
      const loc=node("p",(index+1)+"　"+fmt(x)+" / "+fmt(y),"muted");loc.title=network.images[index].name;d.append(loc);
    }
    point.append(d,btn("放大定位",()=>centerFocus(true)));
    if(!dual)point.append(btn("检查像对",()=>choosePair(network.pairs.indexOf(p),focus)));
    if(id&&network.version){
      const mark=btn(marked?"撤销标记":"标记剔除",()=>{
        if(busy)return;
        if(excluded.has(id))excluded.delete(id);else excluded.add(id);
        showPoint();buttons();paint();
      });
      mark.title="标记后另存筛选结果，原版本保持不变";point.append(mark);
    }
    // 只绘制当前位置附近的一页，长列表也能逐点查看。
    const begin=Math.floor(position/40)*40;
    for(let k=begin;k<Math.min(filtered.length,begin+40);k++){
      const i=filtered[k],r=refs[i],b=btn("",()=>setFocus(i,true));
      b.setAttribute("aria-current",String(k===position));
      const info=excluded.has(r.match[6])?"待剔除":r.match[6]?fmt(r.match[5]," px"):qualityOf(r);
      b.append(node("span",labelFor(i)),node("small",info));
      b.title=info;list.append(b);
    }
  }
  el("prev").onclick=()=>setFocus(filtered[position-1],true);
  el("next").onclick=()=>setFocus(filtered[position+1],true);
  el("id").oninput=el("state").onchange=updateList;

  function discardPictures(){
    imageRequest?.abort();imageRequest=null;pictures.clear();
  }
  function picture(index){
    if(pictures.has(index))return pictures.get(index);
    if(!imageRequest)imageRequest=new AbortController();
    const controller=imageRequest;
    const image=new Image();
    const info={image,ready:false};
    pictures.set(index,info);
    artifact("image/"+index,controller.signal).then(blob=>{
      if(controller.signal.aborted)return;
      const url=URL.createObjectURL(blob);
      image.onload=()=>{URL.revokeObjectURL(url);info.ready=true;paint();};
      image.onerror=()=>{URL.revokeObjectURL(url);info.error="预览图无法解码";paint();};
      image.src=url;
    }).catch(error=>{if(!controller.signal.aborted){info.error=error.message;paint();}});
    return info;
  }
  function paint(){
    if(frame)return;
    frame=requestAnimationFrame(()=>{
      frame=0;if(!network||el("review").hidden)return;
      for(const viewer of viewers)viewer.draw();
    });
  }
  const observer=new ResizeObserver(paint);
  function disconnect(){observer.disconnect();viewers=[];el("canvases").replaceChildren();}
  function changeZoom(view,factor,cursor=null){
    const scale=Math.max(1,Math.min(128,view.scale*factor));
    if(scale===1)view.reset();
    else if(cursor){
      const mult=(1-view.scale/scale)/view.unit;
      view.center=[view.center[0]+cursor[0]*mult,view.center[1]+cursor[1]*mult];
    }
    view.scale=scale;
  }
  const targets=view=>dual&&el("link").checked?viewers:[view];
  function moveZoom(view,factor,x,y){
    const w=view.canvas.clientWidth,h=view.canvas.clientHeight;
    for(const item of targets(view))changeZoom(item,factor,[x-w/2,y-h/2]);
    paint();
  }
  function addViewer(index,indices){
    const info=network.images[index],source=picture(index);
    const fig=node("figure",undefined,"cn-image"),head=row(),title=node("strong",(index+1)+" · "+info.name);
    title.title=info.path;head.append(title);
    if(!dual){
      head.append(btn("检查",()=>{
        const pairs=network.pairs.filter(p=>p.left===index||p.right===index);
        const best=pairs.sort((a,b)=>b.kept-a.kept||b.total-a.total)[0];
        choosePair(network.pairs.indexOf(best));
      }));
    }
    const canvas=node("canvas"),caption=node("figcaption");
    canvas.setAttribute("aria-label","影像 "+(index+1)+" 的灰度预览与匹配点");
    const plot=node("div",undefined,"cn-plot");plot.append(canvas);
    fig.append(head,plot,caption);el("canvases").append(fig);
    const view={index,canvas,unit:1,indices,reset(){
      this.scale=1;this.center=[(info.width-1)/2,(info.height-1)/2];
    },draw(){
      const w=canvas.clientWidth,h=canvas.clientHeight;if(!w||!h)return;
      const ratio=Math.min(devicePixelRatio||1,2);
      if(canvas.width!==Math.round(w*ratio))canvas.width=Math.round(w*ratio);
      if(canvas.height!==Math.round(h*ratio))canvas.height=Math.round(h*ratio);
      const ctx=canvas.getContext("2d");
      ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,w,h);
      const u=this.unit=Math.min(w/info.width,h/info.height)*this.scale;
      this.center=this.center.map((v,i)=>Math.max(0,Math.min(v,(i?info.height:info.width)-1)));
      const ox=this.ox=w/2-this.center[0]*u,oy=this.oy=h/2-this.center[1]*u;
      if(!source.ready){
        ctx.textAlign="center";ctx.font="13px sans-serif";ctx.fillStyle="#d9e5f5";
        ctx.fillText(source.error||"正在读取灰度预览…",w/2,h/2,w-14);return;
      }
      ctx.imageSmoothingEnabled=u<4;
      ctx.drawImage(source.image,ox-u/2,oy-u/2,info.width*u,info.height*u);
      caption.textContent=fmt(info.measures)+" 量测 · 占格 "+fmt(info.coverage,"%")+" · "+fmt(this.scale,"×",1);
      if(!el("overlay").checked)return;
      const state=el("state").value;
      const marks=[[],[],[]];
      for(const i of indices){
        const {pair,match:m}=refs[i],id=m[6];
        if(state&&(state==="kept")!==!!id)continue;
        const offset=pair.left===index?0:2,x=ox+m[offset]*u,y=oy+m[offset+1]*u;
        if(x>=-5&&y>=-5&&x<w+5&&y<h+5)marks[id?excluded.has(id)?2:1:0].push(x,y);
      }
      // 同一屏幕小格只绘一个同类符号，缩放后自动展开，点检索始终遍历原坐标。
      for(const [kind,coords] of marks.entries()){
        const small=this.scale<2&&coords.length>(dual?1000:300);
        const r=small?1.4:dual?3:2.2,cells=new Set();
        ctx.beginPath();
        for(let i=0;i<coords.length;i+=2){
          const x=coords[i],y=coords[i+1],cell=Math.floor(y/4)*65536+Math.floor(x/4);
          if(cells.has(cell))continue;cells.add(cell);
          if(kind===1){ctx.moveTo(x+r,y);ctx.arc(x,y,r,0,Math.PI*2);}
          else{ctx.moveTo(x-r,y-r);ctx.lineTo(x+r,y+r);ctx.moveTo(x+r,y-r);ctx.lineTo(x-r,y+r);}
        }
        ctx.lineWidth=small?2:2.8;ctx.strokeStyle="#061b2d99";ctx.stroke();
        ctx.lineWidth=small?1.1:1.45;ctx.strokeStyle=["#ff8a73","#2be3e0","#ffa420"][kind];ctx.stroke();
      }
      const selected=focusedXY(index);
      if(selected){
        const x=ox+selected[0]*u,y=oy+selected[1]*u;
        ctx.beginPath();ctx.arc(x,y,8,0,Math.PI*2);
        ctx.moveTo(x-12,y);ctx.lineTo(x+12,y);ctx.moveTo(x,y-12);ctx.lineTo(x,y+12);
        ctx.lineWidth=4;ctx.strokeStyle="#152339";ctx.stroke();
        ctx.lineWidth=2;ctx.strokeStyle="#ffda41";ctx.stroke();
      }
    }};
    view.reset();viewers.push(view);observer.observe(canvas);
    let drag=null;
    canvas.onwheel=e=>{e.preventDefault();moveZoom(view,e.deltaY>0?.8:1.25,e.offsetX,e.offsetY);};
    canvas.onpointerdown=e=>{
      if(e.button!==0)return;
      canvas.setPointerCapture(e.pointerId);drag={x:e.clientX,y:e.clientY,moved:false};
    };
    canvas.onpointermove=e=>{
      if(!drag)return;
      const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
      if(!drag.moved&&Math.hypot(dx,dy)<3)return;
      for(const target of targets(view)){
        target.center[0]-=dx/target.unit;target.center[1]-=dy/target.unit;
      }
      drag={x:e.clientX,y:e.clientY,moved:true};paint();
    };
    canvas.onpointercancel=()=>{drag=null;};
    canvas.onpointerup=e=>{
      const click=drag&&!drag.moved;drag=null;
      if(!click||!el("overlay").checked)return;
      let best=13,found=null;
      const mode=el("state").value;
      for(const i of indices){
        const ref=refs[i];if(!matchesFilter(ref,mode))continue;
        const [x,y]=measure(ref,index),distance=Math.hypot(x*view.unit+view.ox-e.offsetX,y*view.unit+view.oy-e.offsetY);
        if(distance<best){best=distance;found=i;}
      }
      if(found!==null)setFocus(found,dual&&el("link").checked&&view.scale>1);
    };
  }
  el("minus").onclick=()=>{for(const v of viewers)changeZoom(v,.5);paint();};
  el("plus").onclick=()=>{for(const v of viewers)changeZoom(v,2);paint();};
  el("fit").onclick=()=>{for(const v of viewers)v.reset();paint();};
  el("overlay").onchange=paint;
  function showViews(){
    disconnect();val("grid",!dual);val("pair",dual);
    el("pair-tools").hidden=el("pair-info").hidden=!dual;
    el("canvases").dataset.images=dual?"2":network.images.length;
    el("canvases").classList.toggle("cn-dual",dual);
    if(dual){
      const p=network.pairs[pairIndex],indices=p.matches.map((m,j)=>p.first+j);
      addViewer(p.left,indices);addViewer(p.right,indices);
      el("pair-info").textContent=[model(p.model),"中位偏差 "+fmt(p.median_px," px"),"P95 "+fmt(p.p95_px," px"),
        "占格 "+fmt(p.coverage,"%"),p.note,rejection(p)].filter(Boolean).join(" · ");
    }else byImage.forEach((indices,i)=>addViewer(i,indices));
    updateList();buttons();
  }
  function choosePair(index,selected=null){
    dual=true;pairIndex=index;el("pair-select").value=index;
    focus=selected;el("id").value="";showViews();
  }
  el("pair-select").onchange=()=>choosePair(Number(el("pair-select").value));
  el("pair").onclick=()=>choosePair(focus===null?pairIndex:network.pairs.indexOf(refs[focus].pair),focus);
  el("grid").onclick=()=>{dual=false;showViews();};

  async function open(){
    const changed=task!==current.id,requested=handOff;
    handOff=null;close();task=current.id;
    const owner=epoch;
    if(changed){
      chosen.clear();el("setup").reset();el("find").value="";el("overlay").checked=el("link").checked=true;page=0;
    }
    setBusy(true);tab(false);message("正在读取任务影像和控制网记录…");
    el("choices").replaceChildren();el("chosen").replaceChildren();el("history").replaceChildren();
    try{
      const data=await request();if(!live(owner))return;
      prefix=data.prefix;inputs=data.inputs;files=new Map(inputs.map(f=>[f.id,f]));
      chosen=new Set((requested||[...chosen]).filter(id=>files.get(id)?.eligible));
      message();page=0;choices();showChosen();
      listRuns(data.runs,data.runs[0]?.id);
      if(requested){
        if(chosen.size!==requested.length)message("有影像无法用于构网，请检查本地输入。",true);
        else message(`已带入 ${chosen.size} 景本地影像。请核对匹配设置后构建控制网。`);
      }else if(data.runs.length)changeHistory();
    }catch(error){if(live(owner))message(error.message,true);}
    finally{if(live(owner))setBusy(false);}
  }
  function close(){
    epoch++;historySeq++;watchId=null;clearTimeout(timer);el("report").close();
    runs=[];prefix=null;inputs=[];files.clear();dropNetwork();el("activity").hidden=true;
  }
  function useInputs(ids){handOff=ids;window.workbenchView.show("control-panel");}
  el("refresh").onclick=()=>{if(leave())open();};
  window.controlUI={open,close,useInputs,unsaved,canLeave:()=>task!==current?.id||leave()};
})();
