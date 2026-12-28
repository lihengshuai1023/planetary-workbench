"use strict";
// Read only the selected page of the frozen input pairs. The fused pixel can
// be empty even when several component DEMs contain reliable measurements.
window.resultPairReview=(()=>{
  function button(text,fn){
    const b=node("button",text);b.type="button";b.onclick=fn;return b;
  }
  function card(s,tools,response,repair,review){
    const {call,base,fmt,valid}=tools;
    const snap=s.run.snapshot;
    if(s.comparing||s.layer.step!=="merged"||s.layer.role!=="product"||
       snap.options.mode!=="terrain_fusion"||!snap.groups?.length)return;
    const {row,column,x,y}=response;
    const result=s.run.completed.find(k=>k.id==="merged")?.result?.fusion;
    const value=(data,role,band=1)=>data.values.find(k=>k.role===role&&k.band===band)?.value;
    const quantity=(n,unit="",digits=2)=>Number.isFinite(n)?fmt(n,digits)+unit:"未记录";
    const area=s.issues?.data;
    const [l,t,w,h]=area?.window||[];
    const local=area?.summary.clipped&&column>=l&&column<l+w&&row>=t&&row<t+h;
    const u=64*Math.floor(column/64),v=64*Math.floor(row/64);
    const win=local?area.window.slice():[u,v,Math.min(64,s.grid.width-u),Math.min(64,s.grid.height-v)];
    const query=s.query,book=s.book,layer=s.layer;
    const wrap=node("details",undefined,"rv-pair-review");
    const current=()=>valid(s)&&wrap.isConnected&&query===s.query&&s.book===book&&layer===s.layer&&!s.comparing;
    wrap.id="rv-pair-review";
    wrap.append(node("summary","逐对复核 · "+snap.groups.length+" 对"));
    const delta=value(response,"difference");
    if(Number.isFinite(delta))wrap.append(node("p","NAC − ShadowCam 高差 "+quantity(delta," m")));
    const candidate=value(response,"candidate");
    if(Number.isFinite(candidate)){
      const decision=value(response,"decision"),source=value(response,"source");
      const sensor=decision===4?"nac":decision===5?"shadowcam":null;
      const title=sensor==="nac"?"NAC":sensor==="shadowcam"?"ShadowCam":"未知来源";
      const accepted=source===6||source===7;
      wrap.append(node("p",title+" 候选高程 "+quantity(candidate," m")+
        (accepted?"，已人工采纳至最终地形，未计入纯立体。":"，尚未采纳。"),"prod-gap"));
      if(review&&sensor){
        const b=button(accepted?"撤回本格采纳":"复核并采纳本格",()=>{
          if(current()&&!s.starting)review([column,row,1,1],title+" · 本格",false,
            {conflict:true,sensor,action:accepted?"revoke":"accept",point:[x,y]});
        });
        b.id="rv-review-cell";wrap.append(b);
      }
    }
    wrap.append(node("p","按原格逐对取样。贡献指纯立体融合权重，共享影像的像对存在相关性。高差和射线差不能证明哪一对出错。","muted"));
    if(snap.rework){
      wrap.append(node("p","逐对量测保存在原融合版。从本版重匹配可保留依据未变的修改，其他修改会列入复核。","muted"));
      if(repair)wrap.append(button("在本版预演重匹配",()=>{
        if(current()&&!s.starting)repair(win,local?"当前框选":"所在网格块",true,{point:[x,y],row,column});
      }));
      const link=s.originLink?.(win,[x,y]);
      if(link)wrap.append(link);
      return wrap;
    }
    const rows=node("div"),bar=node("div",undefined,"button-row");
    const limit=4;
    let first=0,serial=0,loaded=false;
    const prev=button("上一页",()=>show(first-limit)),next=button("下一页",()=>show(first+limit)),count=node("span");
    if(snap.groups.length>limit){bar.append(prev,count,next);wrap.append(bar);}
    wrap.append(rows);
    async function show(offset){
      if(!current()||offset<0||offset>=snap.groups.length)return;
      loaded=false;first=offset;const ticket=++serial;
      prev.disabled=!first;next.disabled=first+limit>=snap.groups.length;
      count.textContent=(1+Math.floor(first/limit))+" / "+Math.ceil(snap.groups.length/limit);
      rows.replaceChildren();
      for(let i=first;i<Math.min(first+limit,snap.groups.length);i++){
        const g=snap.groups[i],stage=snap.steps.find(k=>k.kind==="terrain_pair"&&k.group===i);
        const a=stage&&book.layers.find(j=>j.step===stage.id&&j.role==="product"&&j.grid===layer.grid);
        const item=node("div",undefined,"rv-pair-entry"),body=node("p","读取同格量测…","muted");
        const name=g.sensor==="nac"?"NAC":g.sensor==="shadowcam"?"ShadowCam":"仪器待核";
        item.append(node("strong","第 "+g.number+" 对 · "+name),
          node("p",g.indices.map(j=>snap.images[j].product_id).join(" ＋ "),"muted"),body);
        const control=s.controlLink?.(win,g,[x,y]),origin=s.groupLink?.(g);
        if(control)item.append(control);
        if(origin)item.append(origin);
        rows.append(item);
        try{
          if(!a)throw Error("未找到同网格的单对 DEM，请核查上游结果。");
          const data=await call(s,"probe",{...base(book,a),point:[x,y]});
          if(!current()||!wrap.open||ticket!==serial)return;
          if(data.row!==row||data.column!==column||!data.inside||data.values[0]?.id!==a.id)
            throw Error("像对与当前成果的格网或范围不一致。");
          const z=value(data,"product"),fit=result?.registration?.find(k=>k.id===g.id);
          const correction=fit?.correction_m;
          const band=result?.pairs?.find(k=>k.id===g.id)?.band;
          const weight=Number.isInteger(band)?value(response,"weights",band):null;
          const flags=data.values.find(k=>k.role==="risks");
          body.className="";
          const shifted=result?.cloud&&fit?.move_m;
          const projected=shifted?value(response,"cloud_heights",band):null;
          body.textContent=shifted?
            (Number.isFinite(projected)?"配准后 "+quantity(projected," m",3)+" · "+quantity(value(response,"cloud_counts",band))+" 个落点":"点云平移后本格无有效高程"):
            Number.isFinite(z)?"筛后 "+quantity(z," m",3)+
            (Number.isFinite(correction)?" · 改正 "+quantity(correction," m",3)+" → "+quantity(z+correction," m",3):" · 改正量待核实"):"该对在本格缺测";
          item.append(node("p",(shifted?"原格筛后落点 ":"筛后落点 ")+quantity(value(data,"accepted"))+" · 纯立体贡献 "+
            (Number.isFinite(weight)?quantity(100*weight,"%"):"待核实")));
          item.append(node("p",(shifted?"原格交会角 ":"交会角 ")+quantity(value(data,"angle"),"°")+" · 射线差 "+quantity(value(data,"mean-ray")," m",3)+
            " · 左右差 "+quantity(value(data,"mean-lr")," px"),"muted"));
          if(flags?.value)item.append(node("p",flags.flags?.join("、")||"风险码 "+flags.value,"prod-gap"));
          if(repair){
            const apply=button("选这对预演重匹配",()=>{
              if(current()&&ticket===serial)repair(win,local?"当前框选":"所在网格块",true,
                {pair:g.id,point:[x,y],row,column,hasValue:Number.isFinite(z)});
            });
            apply.title="带入第 "+g.number+" 对及 "+win[2]+" × "+win[3]+" 格范围，确认预演后才可运行";
            apply.dataset.pair=g.id;
            item.append(apply);
          }
        }catch(err){
          if(!current()||!wrap.open||ticket!==serial)return;
          body.className="error";body.textContent=err.message;
          item.append(button("重试本页",()=>show(offset)));
        }
      }
      loaded=true;
    }
    wrap.ontoggle=()=>{if(!wrap.open)serial++;else if(!loaded)show(first);};
    return wrap;
  }
  function conflictCard(s,tools,win,info,live){
    const {fmt,features}=tools;
    const box=node("div",undefined,"rv-conflict-detail"),mark=node("p",undefined,"muted");
    box.id="rv-conflict-detail";mark.setAttribute("role","status");
    const names={unresolved:"未决",candidate_nac:"NAC 候选",candidate_shadowcam:"ShadowCam 候选",
      review_nac:"复查 NAC",review_shadowcam:"复查 ShadowCam"};
    const delta=info.difference;
    box.append(node("p",delta?"NAC − ShadowCam · "+fmt(delta.count)+" 格有高差 · 中位数 "+fmt(delta.median,2)+
      " m · 绝对高差 P90 "+fmt(delta.p90_abs,2)+" m":"原版未记录可用的分源高差。"));
    function show(point,title){
      if(!live())return;
      const [x,,,y]=s.grid.extent,r=s.grid.resolution_m;
      const target=[x+(point.column+.5)*r,y-(point.row+.5)*r];
      const view=s.map.getView();
      view.cancelAnimations();view.setCenter(target);
      view.setResolution(Math.min(view.getResolution(),r*.25));
      s.reviewCursor=target;features(s);
      mark.textContent=title+" · 行 "+point.row+" 列 "+point.column+
        (Number.isFinite(point.delta)?" · 相差 "+fmt(point.delta,2)+" m（按绝对值最大）":" · 此类首格，高差未记录")+
        "。只移动地图，仍按原框预演。";
    }
    function entry(title,r){
      const b=button(title+" "+fmt(r.cells)+" 格",()=>show(r,title));
      b.title="定位到行 "+r.row+" 列 "+r.column+"，保留当前返工范围";
      if(r.kind)b.dataset.decision=r.kind;
      return b;
    }
    for(const r of info.decisions)box.append(entry(names[r.kind],r));
    if(info.unknown)box.append(node("p","缺少判定记录 "+fmt(info.unknown)+" 格","muted"));
    box.append(mark);
    for(const [key,label] of [["nac","NAC"],["shadowcam","ShadowCam"]]){
      const row=info.reasons[key];
      if(!row){box.append(node("p",label+" 未记录复核依据","muted"));continue;}
      const details=node("details");
      details.append(node("summary",label+" 复核依据 · "+row.items.length+" 类"+(row.unknown?" · "+fmt(row.unknown)+" 格待核":"")));
      for(const r of row.items)details.append(entry(r.title,r));
      details.append(node("p","各类可重叠。未触发标记仍需核对相机与观测条件。","muted"));
      box.append(details);
    }
    const reset=button("回到返工范围",()=>{
      if(!live())return;
      const [x,,,y]=s.grid.extent,r=s.grid.resolution_m,[l,t,w,h]=win;
      s.reviewCursor=null;features(s);mark.textContent="";
      s.map.getView().fit([x+l*r,y-(t+h)*r,x+(l+w)*r,y-t*r],{padding:[32,32,32,32]});
    });
    reset.id="rv-conflict-back";
    box.append(node("p","点分类可定位。候选和复查值均未写入 DEM。高差是两源相对差异，不能据此判定哪一方有误。","muted"),reset);
    return box;
  }
  // Compare every pair on the same pixels. An absent layer stays unknown.
  function windowCard(s,tools,win,step,action){
    const {valid,fmt,call}=tools,book=s.book,layer=s.layer;
    const groups=s.run.snapshot.groups;
    const panel=node("details",undefined,"rv-pair-review"),note=node("p","","muted");
    panel.id="rv-pair-window";
    const order=node("select"),list=node("div"),status=node("p");
    order.setAttribute("aria-label","框内像对排序");
    for(const [value,label] of [["number","按原像对顺序"],["indirect","无直接落点格多的在前"],
      ["missing","筛后缺测格多的在前"],["abnormal","异常格多的在前"],["weak","几何风险格多的在前"]])
      order.add(new Option(label,value));
    const evidence=node("div");
    panel.append(node("summary","对比框内像对 · "+groups.length+" 对"),status,evidence,order,list,note);
    note.textContent="异常包含尖峰、离散或互检异常。几何风险按本对交会角和预计高程误差标记。每类按格去重，可重叠。共用影像会引入相关性，不能据此判定哪一对出错。";
    let serial=0,pending=null;
    const cache=new Map();
    const names={cross:"跨源高差冲突",nac:"NAC 内部冲突",shadowcam:"ShadowCam 内部冲突"};
    const region=()=>Object.hasOwn(names,action.value)?action.value:"area";
    const live=()=>valid(s)&&s.book===book&&s.layer===layer&&panel.isConnected&&panel.open&&!panel.hidden;
    function render(data){
      list.replaceChildren();
      order.hidden=false;
      status.textContent="框内研究区 "+fmt(data.area)+" 格 · 对比"+(names[data.region]||"全部")+" "+fmt(data.total)+" 格。"+
        (action.value==="full"?"当前按原框查看，所选操作将重算整对。":"");
      if(data.conflicts&&evidence.dataset.region!==data.region){
        evidence.replaceChildren(conflictCard(s,tools,win,data.conflicts,live));
        evidence.dataset.region=data.region;
      }
      const byKey=new Map(data.pairs.map(q=>[q.id,q]));
      const rows=groups.map(g=>({g,q:byKey.get(g.id)})),key=order.value;
      if(key!=="number")rows.sort((a,b)=>(b.q[key]??-1)-(a.q[key]??-1)||a.g.number-b.g.number);
      const qty=n=>Number.isFinite(n)?fmt(n):"未记录";
      for(const {g,q} of rows){
        const row=node("div",undefined,"rv-pair-entry");
        const shared=groups.some(other=>other!==g&&other.indices.some(i=>g.indices.includes(i)));
        const sensor=g.sensor==="nac"?"NAC":g.sensor==="shadowcam"?"ShadowCam":"仪器待核";
        row.append(node("strong","第 "+g.number+" 对 · "+sensor+(shared?" · 共景":"")),
          node("p",g.indices.map(i=>s.run.snapshot.images[i].product_id).join(" ＋ "),"muted"),
          node("p","筛后有值 "+qty(q.valid)+" · 缺测 "+qty(q.missing)),
          node("p","其中有直接落点 "+qty(q.direct)+" · 无落点 "+qty(q.indirect),q.indirect>0?"prod-gap":""),
          node("p","原始无高程 "+qty(q.no_raster)+" · 几何风险 "+qty(q.weak)+" · 异常 "+qty(q.abnormal)));
        if(q.evidence_unknown||q.points_unknown||q.unknown_geometry)
          row.append(node("p","待核实 · 落点 "+qty(q.points_unknown)+" · 几何 "+qty(q.unknown_geometry)+" · 风险记录 "+qty(q.evidence_unknown),"muted"));
        const selected=step.value===g.id;
        const choose=button(selected?"已选第 "+g.number+" 对":"选第 "+g.number+" 对",()=>{
          if(!live())return;
          step.value=g.id;step.dispatchEvent(new Event("change",{bubbles:true}));
        });
        choose.disabled=selected||(["nac","shadowcam"].includes(data.region)&&g.sensor!==data.region);
        choose.setAttribute("aria-pressed",String(selected));choose.dataset.pick=g.id;
        if(choose.disabled&&!selected)choose.textContent="不同传感器 · 供对照";
        row.append(choose);
        const control=s.controlLink?.(win,g);
        if(control)row.append(control);
        list.append(row);
      }
    }
    async function refresh(){
      panel.hidden=action.value==="baseline";
      const clear=()=>{
        evidence.replaceChildren();delete evidence.dataset.region;
        if(valid(s)&&panel.isConnected&&s.reviewCursor){s.reviewCursor=null;tools.features(s);}
      };
      if(!live()){clear();serial++;pending=null;return;}
      if(evidence.dataset.region!==region())clear();
      const kind=region();
      if(pending===kind)return;
      const ticket=++serial;
      pending=null;
      if(cache.has(kind)){render(cache.get(kind));return;}
      pending=kind;
      order.hidden=true;list.replaceChildren();status.textContent="读取当前窗口的原始质检记录…";
      try{
        const data=await call(s,"pair_window",{version:book.version,layer:layer.id,window:win,region:kind});
        if(!live()||serial!==ticket)return;
        if(data.region!==kind||data.pairs.length!==groups.length||groups.some((g,i)=>data.pairs[i].id!==g.id))
          throw Error("质检版本或像对顺序已变化，请重新打开成果。");
        cache.set(kind,data);render(data);
      }catch(err){
        if(live()&&serial===ticket){
          status.textContent=err.message;list.replaceChildren(button("重试对比",refresh));
        }
      }finally{if(serial===ticket)pending=null;}
    }
    order.oninput=e=>e.stopPropagation();
    order.onchange=e=>{e.stopPropagation();refresh();};
    action.addEventListener("change",refresh);step.addEventListener("change",refresh);
    panel.ontoggle=refresh;
    return panel;
  }
  return {card,windowCard};
})();
