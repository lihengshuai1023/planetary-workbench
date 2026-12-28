"use strict";
(() => {
  const el=id=>$("cng-"+id),dialog=node("dialog");
  dialog.id="cng-dialog";
  dialog.setAttribute("aria-labelledby","cng-title");
  dialog.innerHTML=`
    <header class="cn-row">
      <h2 id="cng-title">控制网连接图</h2><span class="muted" id="cng-version"></span>
      <span class="spacer"></span><button id="cng-close">关闭</button>
    </header>
    <div class="cn-row cng-tools">
      <select id="cng-stage" aria-label="连接阶段"><option value="original">原控制网</option><option value="adjusted">平差后</option></select>
      <select id="cng-scene" aria-label="按景定位"></select>
      <select id="cng-filter" aria-label="突出显示">
        <option value="all">全部实测连接</option><option value="weak">薄弱连接</option>
        <option value="cluster">单格集中 ≥ 半数</option>
        <option value="cross">跨传感器</option><option value="lost">平差后未采用</option>
        <option value="fit">按最大拟合残差</option>
        <option value="reduced">平差后点数减少</option>
      </select>
      <label id="cng-limit" hidden>最大残差 ≥ <input id="cng-px" type="number" min="0" step="any" placeholder="不限"> px</label>
      <button id="cng-spread" aria-controls="cng-table" aria-pressed="false">逐景支撑</button>
      <button id="cng-supplement">补试连接</button>
    </div>
    <p id="cng-message" role="status"></p>
    <div id="cng-body" hidden>
      <section id="cng-table" hidden>
        <p>空行和空列取原图最长空段，凸包外按整景面积计。内空格按 16 × 16 分格，统计格心位于凸包内却没有量测的格子。点击数字可定位空段或离支撑最远的空格。像元行列从 0 起算。</p>
        <p id="cng-fit-note" class="muted">仅统计有同组对端的采纳点和已采纳的单景三维地控。拟合均方根以像素计，独立精度需另行检验。</p>
        <table><thead id="cng-columns"></thead><tbody id="cng-rows"></tbody></table>
      </section>
      <section class="cng-figure" id="cng-figure">
        <div id="cng-map">
          <canvas id="cng-lines"></canvas><div id="cng-nodes"></div>
        </div>
        <div class="cn-row cng-key">
          <span id="cng-nac">NAC</span><span id="cng-shadow">ShadowCam</span><span id="cng-unknown">传感器未核实</span>
          <span id="cng-anchor">锚景</span><span id="cng-cut">关键中转景</span>
          <span id="cng-weak">无绕行路径</span><span id="cng-thin">少点或唯一地物</span><span id="cng-gone">未采用</span>
        </div>
        <div id="cng-guide" aria-live="polite">点击景号看相邻影像，点击连线查该对量测。位置仅表示连接关系。</div>
      </section>
      <section id="cng-inspector">
        <div id="cng-summary"></div>
        <div id="cng-focus"></div>
        <div class="cn-row cng-subhead"><strong id="cng-count"></strong><span class="spacer"></span><button id="cng-clear">取消定位</button></div>
        <div id="cng-list"></div>
        <div class="cn-row" id="cng-nav"><button id="cng-prev">上一页</button><span id="cng-page"></span><button id="cng-next">下一页</button></div>
      </section>
    </div>`;
  document.body.append(dialog);
  const label={nac:"NAC",shadowcam:"ShadowCam"};
  const option=(text,value)=>{const opt=node("option",text);opt.value=value;return opt;};
  const btn=(text,fn)=>{const b=node("button",text);b.onclick=fn;return b;};
  const live=s=>s&&s===session&&s.task===current?.id&&dialog.open;
  const fmt=v=>Number(v).toLocaleString("zh-CN");
  const key=e=>e.left+"-"+e.right;
  const weak=e=>e.bridge||e.critical||e.few||!!e.cluster;
  let session;

  // Divide the canvas between independent components before laying out any
  // edges. A small detached group should never land inside the main group.
  function place(groups,x,y,w,h,draw){
    if(groups.length===1){draw(groups[0],x,y,w,h);return;}
    const n=groups.reduce((a,g)=>a+g.length,0);
    let k=1,count=groups[0].length;
    while(k<groups.length-1&&Math.abs(count+groups[k].length-n/2)<Math.abs(count-n/2)){
      count+=groups[k++].length;
    }
    const fraction=count/n;
    if(w>h){
      const split=Math.max(44,Math.min(w-44,Math.round(w*fraction)));
      place(groups.slice(0,k),x,y,split,h,draw);place(groups.slice(k),x+split,y,w-split,h,draw);
    }else{
      const split=Math.max(44,Math.min(h-44,Math.round(h*fraction)));
      place(groups.slice(0,k),x,y,w,split,draw);place(groups.slice(k),x,y+split,w,h-split,draw);
    }
  }
  function layout(indices,edges,width,height){
    const points={},n=indices.length;
    const r=Math.min(15,Math.max(9,Math.min(width,height)/4));
    const margin=r+6;
    const w=Math.max(1,width-2*margin),h=Math.max(1,height-2*margin);
    const target=Math.sqrt(w*h/n)*.77;
    indices.forEach((i,k)=>{
      const a=Math.PI*2*k/n+(w>h?0:Math.PI/2);
      points[i]={x:w*(.5+.42*Math.cos(a)),y:h*(.5+.42*Math.sin(a)),r};
    });
    if(n===1){points[indices[0]]={x:w/2+margin,y:h/2+margin,r};return points;}
    // Deterministic repulsion and spring relaxation, bounded by the panel.
    const move=(p,q,d,v)=>{
      const a=(p.x-q.x)*v/d,b=(p.y-q.y)*v/d;
      p.dx+=a;p.dy+=b;q.dx-=a;q.dy-=b;
    };
    const nodes=Object.values(points);
    const links=edges.filter(e=>points[e.left]&&points[e.right]);
    for(let step=0;step<170;step++){
      for(const p of nodes){p.dx=(w/2-p.x)*.08;p.dy=(h/2-p.y)*.08;}
      for(let i=0;i<n;i++)for(let k=0;k<i;k++){
        const p=nodes[i],q=nodes[k],d=Math.max(.01,Math.hypot(p.x-q.x,p.y-q.y));
        move(p,q,d,target*target/d);
      }
      for(const edge of links){
        const p=points[edge.left],q=points[edge.right],d=Math.max(1,Math.hypot(p.x-q.x,p.y-q.y));
        move(p,q,d,-d*d/Math.max(target,1));
      }
      for(const p of nodes){
        const a=Math.min(.2,Math.max(.15,target*.22*(1-step/170))/Math.max(1,Math.hypot(p.dx,p.dy)));
        p.x=Math.max(0,Math.min(w,p.x+p.dx*a));p.y=Math.max(0,Math.min(h,p.y+p.dy*a));
      }
    }
    const sep=(a,b,lo,hi)=>Math.max(0,Math.min(hi,b+lo*a));
    for(let iter=0;iter<48;iter++)for(let i=0;i<n;i++)for(let k=0;k<i;k++){
      const p=nodes[i],q=nodes[k];
      let dx=p.x-q.x,dy=p.y-q.y;
      if(!dx&&!dy){dx=i%2?1:-1;dy=k%2?1:-1;}
      const d=Math.hypot(dx,dy),f=((2*r+9)/d-1)*.52;
      if(f<=0)continue;
      p.x=sep(dx,p.x,f,w);p.y=sep(dy,p.y,f,h);
      q.x=sep(dx,q.x,-f,w);q.y=sep(dy,q.y,-f,h);
    }
    for(const p of nodes){p.x+=margin;p.y+=margin;}
    return points;
  }

  function name(s,i){return (i+1)+" · "+s.network.images[i].name;}
  function relation(s,e){
    const a=s.reply.sensors[e.left],b=s.reply.sensors[e.right];
    return a&&b&&a!==b;
  }
  function included(s,e){
    if(s.index!=null&&e.left!==s.index&&e.right!==s.index)return false;
    switch(el("filter").value){
      case "weak":return !e.lost&&weak(e);
      case "cluster":return !!e.cluster;
      case "cross":return !e.lost&&relation(s,e);
      case "lost":return e.lost;
      case "fit":return e.fit&&el("px").validity.valid&&e.fit.max_px>=(el("px").valueAsNumber||0);
      case "reduced":return s.old.get(key(e))>e.points;
      default:return !e.lost;
    }
  }
  function render(){
    const s=session;
    if(!live(s)||!s.graph||el("body").hidden)return;
    const graph=s.graph,box=el("map"),canvas=el("lines");
    const w=box.clientWidth,h=box.clientHeight,dpr=window.devicePixelRatio||1;
    if(w<90||h<90)return;
    canvas.width=w*dpr;canvas.height=h*dpr;
    const c=canvas.getContext("2d");c.scale(dpr,dpr);
    const pos=s.pos={};
    const groups=[...graph.components].sort((a,b)=>b.length-a.length);
    place(groups,0,0,w,h,(ids,x,y,a,b)=>{
      c.fillStyle=graph.scenes[ids[0]].component%2?"#192230":"#121923";
      c.fillRect(x+1,y+1,a-2,b-2);
      const points=layout(ids,graph.links,a,b);
      for(const i of ids)pos[i]={...points[i],x:x+points[i].x,y:y+points[i].y};
    });
    const active=new Set();
    for(const layer of [0,1,2]){
      for(const e of s.edges){
        const on=included(s,e);
        if((e.lost&&!on)||(on?(weak(e)||e.lost?2:1):0)!==layer)continue;
        if(on){active.add(e.left);active.add(e.right);}
        const a=pos[e.left],b=pos[e.right];
        c.strokeStyle=!on?"#8292a830":e.lost?"#ff9595":e.bridge?"#ff9a56":weak(e)?"#ebc774":relation(s,e)?"#8bdaff":"#a1b2cb";
        c.lineWidth=!on?1:e.bridge||e.critical?2.7:e.lost?1.1:Math.min(3,.9+Math.log2(e.points)/4);
        c.globalAlpha=on&&s.index==null&&layer===1?.55:1;
        c.setLineDash(on&&e.lost?[3,5]:on&&!e.bridge&&weak(e)?[5,4]:[]);
        c.beginPath();c.moveTo(a.x,a.y);c.lineTo(b.x,b.y);c.stroke();
      }
    }
    const pane=el("nodes");
    if(pane.childElementCount!==graph.scenes.length){
      pane.replaceChildren(...graph.scenes.map(({index:i})=>{
        const b=btn(i+1,()=>select(s.index===i?null:i));b.dataset.index=i;
        b.onpointerenter=()=>{el("guide").textContent=b.title;};
        b.onpointerleave=()=>guide();
        return b;
      }));
    }
    for(const item of graph.scenes){
      const i=item.index,p=pos[i],b=pane.children[i];
      b.style.left=p.x+"px";b.style.top=p.y+"px";b.style.width=b.style.height=2*p.r+"px";
      b.dataset.instrument=s.reply.sensors[i]||"unknown";
      b.setAttribute("aria-pressed",String(i===s.index));
      b.classList.toggle("cng-anchor",item.anchor);
      b.classList.toggle("cng-cut",item.cut);
      b.classList.toggle("cng-faded",i!==s.index&&!active.has(i)&&(s.index!=null||el("filter").value!=="all"));
      b.title=`${name(s,i)} · ${item.degree} 条连接 · ${item.points} 个地物${item.anchor?" · 锚景":""}${item.cut?" · 关键中转":""}`;
      b.setAttribute("aria-label",b.title);
    }
  }
  new ResizeObserver(render).observe(el("map"));
  function guide(){el("guide").textContent="点击景号看相邻影像，点击连线查该对量测。位置仅表示连接关系。";}
  el("lines").onclick=e=>{
    const s=session;
    if(!live(s)||!s.pos)return;
    const x=e.offsetX,y=e.offsetY;
    let distance=7,chosen=null;
    for(const edge of s.edges){
      if(!included(s,edge))continue;
      const a=s.pos[edge.left],b=s.pos[edge.right],dx=b.x-a.x,dy=b.y-a.y;
      const v=((x-a.x)*dx+(y-a.y)*dy)/(dx*dx+dy*dy);
      if(!(v>0&&v<1))continue;
      const d=Math.hypot(x-a.x-v*dx,y-a.y-v*dy);
      if(d<distance){distance=d;chosen=edge;}
    }
    if(chosen)s.original(chosen.left,chosen.right,el("stage").value==="adjusted");
    else select(null);
  };
  function routeButton(s,text,risk){
    const b=btn(text,()=>{
      if(!live(s))return;
      const route=window.controlRoutes(s.graph,risk);
      close();s.supplement(route);
    });
    b.className="cng-route";
    b.title="仅筛选可补试的像对，预览后再决定是否构网";
    return b;
  }
  function detail(s){
    const n=s.index,a=el("focus"),g=s.graph;
    a.replaceChildren();
    if(n==null){
      const isolated=g.scenes.filter(j=>!j.degree);
      if(isolated.length){
        const line=node("div",undefined,"cn-row");
        line.append(node("span","孤立景"));
        for(const j of isolated)line.append(btn(j.index+1,()=>select(j.index)));
        a.append(line);
      }
      if(g.articulations.length){
        const line=node("div",undefined,"cn-row");
        line.append(node("span","移除后会分网"));
        for(const i of g.articulations)line.append(btn(i+1,()=>select(i)));
        a.append(line);
      }
      const note=el("filter").value==="fit"?
        "每个保留地物取两端较大的拟合残差，按像对最大值降序。以原图像素计，只用于定位复核。":
        el("filter").value==="cluster"?"任一端的原图按 16 × 16 分格，若至少 2 点且占该连接一半以上（含一半）落在同一格，先检查这处支撑能否分散。":
        el("filter").value==="reduced"?"逐对比较拟合点数。未入组、分网求解与实际剔除分别列出。":
        el("filter").value==="lost"?
        "虚线表示原控制网中存在、平差后不再共同参与的连接。分网求解也会有这种情况。":
        "只计有直接量测的地物。连接点数不超过 "+s.reply.minimum+" 时提示复核，保留原连接。";
      a.append(node("p",note,"muted"));
      return;
    }
    const r=g.scenes[n];
    a.append(node("strong",name(s,n)));
    const info=[label[s.reply.sensors[n]]||"传感器未核实","第 "+(r.component+1)+" 组",r.anchor?"锚景":"","连接 "+r.degree+" 景",
                fmt(r.points)+" 个连接地物"].filter(Boolean);
    a.append(node("p",info.join(" · ")));
    const support=r.support;
    if(support){
      const counts=support.counts;
      if(counts)a.append(node("p","本景保留 "+support.total+" · 剔除 "+(counts.rejected||0)+
        " · 未参与 "+(counts.unused||0)+" · 未与同组对端配对 "+(counts.unpaired||0)));
      if(!support.total)a.append(node("p","当前阶段没有可用支撑，请复核量测用途和对端是否参与求解。","warning"));
      else{
        const range=(g,unit)=>g?fmt(g.start)+"–"+fmt(g.end)+unit+"（"+g.pct.toFixed(1)+"%）":"无";
        a.append(node("p","最长空段按 0 起算。行 "+range(support.line_gap," 行")+"，列 "+range(support.column_gap," 列")));
        if(support.outside_pct===100)a.append(node("p","点数不足或量测共线，建议在已有量测带外补点。","warning"));
        if(support.interior)a.append(btn("定位凸包内空格 · 距支撑 "+support.interior.distance+" 格",
          ()=>s.original(n,null,el("stage").value==="adjusted",{cell:support.interior.cell})));
      }
    }
    const action=btn("查看原图支撑",()=>s.original(n,null,el("stage").value==="adjusted"));
    if(!r.degree)a.append(node("p",el("stage").value==="adjusted"?"当前阶段为孤立景。请核对是否参与本组求解，再检查重叠区能否补点。":
      g.scenes.length===2?"两景未连通。请核对重叠范围和筛选条件，检查能否补点。":"原控制网中的孤立景。请检查重叠区能否补点或增加桥接影像。","warning"));
    else if(r.cut)a.append(node("p","缺少这景时会分网。请在它连接的影像间寻找替代路径。","warning"));
    a.append(action);
    if(s.supplement&&!s.reply.stale&&(r.cut||!r.degree))
      a.append(routeButton(s,r.cut?"找绕行像对":"找可连像对",{scene:r}));
  }
  const pageSize=40;
  function list(s,page=0){
    const all=s.edges.filter(e=>included(s,e)),box=el("list");
    if(el("filter").value==="fit")all.sort((a,b)=>b.fit.max_px-a.fit.max_px);
    if(el("filter").value==="cluster")all.sort((a,b)=>b.cluster.count/b.points-a.cluster.count/a.points);
    if(el("filter").value==="reduced")all.sort((a,b)=>(s.old.get(key(b))-b.points)-(s.old.get(key(a))-a.points));
    s.page=page;
    box.replaceChildren();
    el("count").textContent=`${fmt(all.length)} 条${el("filter").value==="lost"?"未采用":""}连接`;
    el("clear").hidden=s.index==null;
    el("nav").hidden=all.length<=pageSize;
    el("prev").disabled=!page;
    el("next").disabled=(page+1)*pageSize>=all.length;
    el("page").textContent=(page+1)+" / "+Math.ceil(all.length/pageSize);
    for(const e of all.slice(page*pageSize,(page+1)*pageSize)){
      const item=node("div",undefined,"cng-row"),line=node("div",undefined,"cn-row");
      const count=s.old.has(key(e))?s.old.get(key(e)):e.points;
      const total=el("stage").value==="adjusted"?fmt(count)+" → "+fmt(e.points):fmt(e.points);
      line.append(btn(`${e.left+1} ＋ ${e.right+1}`,()=>{
        close();s.pair(e.left,e.right);
      }),node("strong",total+" 点"),node("span",undefined,"spacer"),btn("逐点复核",()=>{
        const right=s.index===e.right;
        s.original(right?e.right:e.left,right?e.left:e.right,el("stage").value==="adjusted");
      }));
      line.firstChild.title=name(s,e.left)+" + "+name(s,e.right)+" · 打开原控制网像对";
      const notes=[relation(s,e)?"跨传感器":"",e.lost?"平差后无保留连接":"",
        e.bridge?"无绕行路径":"",e.critical?e.critical+" 个唯一连接地物":"",e.few?"点数偏少":""
      ].filter(Boolean);
      item.append(line);
      if(notes.length)item.append(node("small",notes.join(" · "),weak(e)||e.lost?"cng-risk":"muted"));
      if(e.cluster){
        const {index:i,count,cell}=e.cluster;
        item.append(node("small",`第 ${i+1} 景同一格有 ${count} 点，格外仅 ${e.points-count} 点。请核对共区并在其他位置补点。`,"cng-risk"),
          btn("检查集中位置",()=>s.original(i,i===e.left?e.right:e.left,el("stage").value==="adjusted",{cell})));
      }
      const reductions=[
        e.split_solve?"两景分组求解":e.absent?"影像未入组":"",
        e.rejected?"至少一端被剔除 "+fmt(e.rejected)+" 点":"",
        e.unused?"量测未提交 "+fmt(e.unused)+" 点":""
      ].filter(Boolean);
      if(reductions.length)item.append(node("small",reductions.join(" · "),"cng-risk"));
      if(e.split_sizes&&s.graph.scenes.length===2)
        item.append(e.sole_track?node("small","两景仅靠地物 "+e.sole_track+" 连接，请在其他位置补充同名点。","cng-risk"):
          node("small","双景只有一条连接，无需为此增加第三景。拟合偏差不能代替独立检验。","muted"));
      else if(e.split_sizes) item.append(node("small",(e.sole_track?"失去地物 "+e.sole_track:"失去这条连接")+
        " 后，该组将分为 "+e.split_sizes.join("、")+" 景。建议在其他位置补点或寻找绕行连接。","cng-risk"));
      if(e.split_sizes&&s.graph.scenes.length>2&&s.supplement&&!s.reply.stale)
        item.append(routeButton(s,"找绕行像对",{edge:e}));
      if(e.fit){
        const f=e.fit;
        item.append(node("small","拟合残差 · 中位 "+f.median_px.toFixed(3)+" · P90 "+f.p90_px.toFixed(3)+
          " · 最大 "+f.max_px.toFixed(3)+" px","muted"));
      }
      const track=e.fit?.track||e.sole_track;
      if(track&&s.measure&&!s.reply.stale){
        const first=e.fit?.index??e.left;
        const locate=btn(e.fit?"定位最大残差 · 第 "+(first+1)+" 景":"定位唯一地物",()=>{
          if(!live(s))return;
          close();s.measure(track,first,first===e.left?e.right:e.left);
        });
        locate.className="cng-measure";
        locate.title="打开原图地物 "+track+"，不会自动剔除量测";
        item.append(locate);
      }
      box.append(item);
    }
    if(!all.length)box.append(node("p",el("filter").value==="fit"&&!el("px").validity.valid?
      "请输入不小于 0 的像素残差，或清空数值。":"此范围没有符合条件的连接。","muted"));
    el("inspector").scrollTop=0;
  }
  function summaryTable(s){
    const adjusted=el("stage").value==="adjusted",rows=el("rows"),thead=el("columns");
    const columns=[
      ["index","影像",r=>r.index],
      ["n",adjusted?"保留":"拟合",r=>r.support.total],
      ["line","空行",r=>r.support.line_gap?.pct??0],
      ["col","空列",r=>r.support.column_gap?.pct??0],
      ["outside","凸包外",r=>r.support.outside_pct],
      ["interior","内空格",r=>r.support.outside_pct===100?null:r.support.interior?.count??0]
    ];
    if(adjusted)columns.push(
      ["lost","减少",r=>s.reply.original.scenes[r.index].support.total-r.support.total],
      ["rmse","RMSE",r=>r.support.residuals.rmse]);
    if(!columns.some(c=>c[0]===s.sort))s.sort="line",s.desc=true;
    el("fit-note").hidden=!adjusted;
    const tr=node("tr");
    for(const [id,title] of columns){
      const th=node("th"),active=id===s.sort;
      const b=btn(title+(active?s.desc?" ↓":" ↑":""),()=>{
        s.desc=id===s.sort?!s.desc:!["index","n"].includes(id);s.sort=id;
        summaryTable(s);el("table").scrollTop=0;
        thead.querySelector("[aria-sort] button").focus({preventScroll:true});
      });
      if(active)th.setAttribute("aria-sort",s.desc?"descending":"ascending");
      th.scope="col";b.dataset.sort=id;th.append(b);tr.append(th);
    }
    tr.append(node("th","量测"));thead.replaceChildren(tr);
    const value=columns.find(c=>c[0]===s.sort)[2];
    const items=[...s.graph.scenes].sort((a,b)=>{
      const x=value(a),y=value(b);
      return Number(x==null)-Number(y==null)||(x-y)*(s.desc?-1:1)||a.index-b.index;
    });
    rows.replaceChildren();
    for(const r of items){
      const line=node("tr"),i=r.index;
      line.dataset.index=i;
      const scene=btn(name(s,i),()=>select(i));
      scene.title=name(s,i);scene.setAttribute("aria-pressed",String(i===s.index));
      const cell=node("td");cell.append(scene);line.append(cell);
      for(const [id,,read] of columns.slice(1)){
        const v=read(r),percent=["line","col","outside"].includes(id);
        const gap=id==="line"?"line_gap":id==="col"?"column_gap":null;
        const text=v==null?"—":percent?(v>0&&v<.1?"<0.1":v.toFixed(1))+"%":id==="rmse"?v.toFixed(2):fmt(v);
        const td=node("td");
        if(id==="interior"&&r.support.interior){
          const {cell,distance}=r.support.interior;
          const open=btn(text,()=>s.original(i,null,adjusted,{cell}));
          open.dataset.gap=id;
          open.title="定位 "+name(s,i)+" 凸包内最远的空格，距支撑 "+distance+" 格";
          open.setAttribute("aria-label",open.title+" · 共 "+text+" 个空格");
          td.append(open);
        }else if(gap&&r.support[gap]){
          const {start,end}=r.support[gap],axis=id==="line"?"行":"列";
          const focus=btn(text,()=>s.original(i,null,adjusted,{gap,start,end}));
          focus.dataset.gap=gap;
          focus.title="定位 "+name(s,i)+" · 原图"+axis+" "+fmt(start)+"–"+fmt(end)+"（从 0 起算）";
          focus.setAttribute("aria-label",focus.title+" · "+text);
          td.append(focus);
        }else td.textContent=text;
        if(id==="lost"&&v>0||id==="n"&&!v)td.className="cng-risk";
        line.append(td);
      }
      const td=node("td"),open=btn("原图",()=>s.original(i,null,adjusted));
      open.setAttribute("aria-label","查看 "+name(s,i)+" 的原图支撑");td.append(open);line.append(td);
      rows.append(line);
    }
  }
  function toggleTable(s,on){
    el("spread").setAttribute("aria-pressed",String(on));
    el("spread").textContent=on?"返回连接图":"逐景支撑";
    el("figure").hidden=on;el("table").hidden=!on;
    if(on){summaryTable(s);el("table").scrollTop=0;}
    else if(s.graph)render();
  }
  el("spread").onclick=()=>toggleTable(session,el("table").hidden);
  function select(n){
    const s=session;
    if(!live(s)||!s.graph)return;
    s.index=n;el("scene").value=n??"";
    detail(s);list(s);guide();render();
    if(!el("table").hidden){
      for(const row of el("rows").children){
        const active=Number(row.dataset.index)===n;
        row.cells[0].firstChild.setAttribute("aria-pressed",String(active));
        if(active)row.scrollIntoView({block:"nearest"});
      }
      el("inspector").scrollTop=0;
    }
  }
  function stage(s){
    const data=s.reply,adjusted=el("stage").value==="adjusted";
    const g=s.graph=data[el("stage").value],all=data.original;
    const seen=new Set(g.links.map(key));
    s.old=new Map(all.links.map(e=>[key(e),e.points]));
    const lost=g.lost||all.links.filter(e=>!seen.has(key(e))).map(e=>({left:e.left,right:e.right,points:0,lost:true}));
    s.edges=[...g.links,...lost].sort((a,b)=>Number(!!b.bridge)-Number(!!a.bridge)||
      Number(!!b.critical)-Number(!!a.critical)||a.points-b.points||a.left-b.left||a.right-b.right);
    const missing=el("filter").querySelector('[value="lost"]');
    for(const id of ["fit","reduced"]){
      const opt=el("filter").querySelector('[value="'+id+'"]');
      if(!adjusted&&el("filter").value===id)el("filter").value="all";
      opt.hidden=opt.disabled=!adjusted;
    }
    missing.disabled=!lost.length;
    missing.textContent="平差后未采用"+(lost.length?" · "+lost.length:"");
    missing.hidden=!adjusted;
    if(!lost.length&&el("filter").value==="lost")el("filter").value="all";
    el("summary").replaceChildren();
    const counts=(fn)=>adjusted?fmt(fn(all))+" → "+fmt(fn(g)):fmt(fn(g));
    for(const [title,read] of [["连通组",g=>g.count],["实测连接",g=>g.edges],["无绕行路径",g=>g.weak_edges.length],["唯一连接地物",g=>g.critical]]){
      const p=node("div");p.append(node("span",title,"muted"),node("strong",counts(read)));el("summary").append(p);
    }
    el("nac").hidden=!data.sensors.includes("nac");el("shadow").hidden=!data.sensors.includes("shadowcam");
    el("unknown").hidden=data.sensors.every(id=>label[id]);
    const cross=el("filter").querySelector('[value="cross"]');
    cross.hidden=cross.disabled=el("nac").hidden||el("shadow").hidden;
    if(cross.disabled&&el("filter").value==="cross")el("filter").value="all";
    el("anchor").hidden=!adjusted;el("cut").hidden=!g.articulations.length;
    el("weak").hidden=!g.weak_edges.length;el("thin").hidden=!g.links.some(e=>e.few||e.critical||e.cluster);
    el("thin").textContent="少点、唯一地物或单格集中";
    legend();
    el("scene").replaceChildren(option("全部影像 · "+g.scenes.length+" 景",""),
      ...g.scenes.map(r=>option(name(s,r.index)+(r.anchor?" · 锚景":"")+(!r.degree?" · 孤立":""),r.index)));
    if(!el("table").hidden)summaryTable(s);
    select(s.index);
  }
  function close(){
    session=null;
    if(dialog.open)dialog.close();
    for(const id of ["nodes","list","summary","scene","focus","rows","columns"])el(id).replaceChildren();
  }
  el("close").onclick=close;
  dialog.onclose=()=>{if(!dialog.open)close();};
  el("stage").onchange=()=>stage(session);
  function legend(){
    el("gone").hidden=!["lost","reduced"].includes(el("filter").value);
    el("limit").hidden=el("filter").value!=="fit";
  }
  el("filter").onchange=()=>{legend();select(session.index);};
  el("px").oninput=()=>{if(live(session))select(session.index);};
  el("scene").onchange=()=>select(el("scene").value===""?null:Number(el("scene").value));
  el("clear").onclick=()=>select(null);
  el("prev").onclick=()=>list(session,session.page-1);
  el("next").onclick=()=>list(session,session.page+1);
  el("supplement").onclick=()=>{const s=session;close();s.supplement();};
  async function open(args){
    close();
    const s=session={...args,task:current.id,index:null};
    toggleTable(s,false);
    el("version").textContent="网 "+s.network.version.slice(0,8)+(s.binding?" · 相机 "+s.binding.id.slice(0,8):"");
    el("message").textContent="核对量测与直接连接…";el("message").hidden=false;
    el("stage").hidden=!s.binding;
    el("stage").value=s.binding?"adjusted":"original";el("filter").value="all";el("px").value="";
    el("body").hidden=true;dialog.querySelector(".cng-tools").hidden=true;
    dialog.showModal();
    try{
      const data=await s.inspect();
      if(!live(s))return;
      s.reply=data;
      el("message").hidden=!data.stale;
      el("message").textContent=data.stale?"来源已变化，只能查看保存的量测关系。":"";
      el("supplement").hidden=!s.supplement||data.stale;
      el("body").hidden=false;dialog.querySelector(".cng-tools").hidden=false;stage(s);
    }catch(e){
      if(live(s)){el("message").hidden=false;el("message").textContent=e.message;}
    }
  }
  window.connectivityUI={open,close};
})();
