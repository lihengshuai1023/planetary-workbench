"use strict";
(() => {
  const el=id=>$("cns-"+id),dialog=node("dialog");
  dialog.id="cns-dialog";
  dialog.setAttribute("aria-labelledby","cns-title");
  dialog.innerHTML=`
    <header class="cn-row">
      <h2 id="cns-title">原图量测分布</h2><span class="muted" id="cns-version"></span>
      <span class="spacer"></span><button id="cns-close">关闭</button>
    </header>
    <div class="cn-row cns-toolbar">
      <select id="cns-image" aria-label="要检查的影像"></select>
      <select id="cns-peer" aria-label="限制直接连接"></select>
      <select id="cns-divisions" aria-label="按原图分格">
        <option value="8">8 × 8</option><option value="16" selected>16 × 16</option><option value="32">32 × 32</option>
      </select>
      <button id="cns-zoom" aria-pressed="false">放大量测区</button>
    </div>
    <div id="cns-message" role="status"></div>
    <div id="cns-body" hidden>
      <div class="cns-figure">
        <div id="cns-field"><canvas id="cns-view" tabindex="0" aria-label="分布图。按方向键移动选格，回车查看量测"></canvas></div>
        <div class="cn-row cns-legend">
          <span><i></i><span id="cns-kind"></span></span>
          <span id="cns-before"><i></i>原范围</span>
          <span id="cns-rejected"><i></i>未支撑</span>
          <span id="cns-cut"><i></i>唯一连接地物</span>
          <label class="check"><input id="cns-background" type="checkbox" checked>原图预览</label>
        </div>
        <div id="cns-location" aria-live="polite"></div>
      </div>
      <div id="cns-inspector">
        <div id="cns-info"></div>
        <details class="cns-explain"><summary>凸包外需外推，范围内也可能缺点</summary><div id="cns-note" class="muted"></div></details>
        <div class="cn-row cns-page">
          <strong id="cns-total"></strong><span class="spacer"></span>
          <button id="cns-all">全部格</button><button id="cns-add">在此补点</button>
        </div>
        <div id="cns-list"></div>
        <div id="cns-more" class="cn-row">
          <span class="muted" id="cns-page"></span><span class="spacer"></span>
          <button id="cns-prev">上一页</button><button id="cns-next">下一页</button>
        </div>
      </div>
    </div>`;
  document.body.append(dialog);
  let session;
  const live=s=>s&&session===s&&dialog.open&&s.task===current?.id;
  const option=(label,value)=>{const o=node("option",label);o.value=value;return o;};
  const fmt=(v,n=1)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumFractionDigits:n}):"—";
  const inside=v=>v<.001&&v>0?"<0.001%":fmt(v,3)+"%";
  const retained=k=>k==="fit"||k==="retained";
  const status={rejected:"本景剔除",retained:"有支撑",unpaired:"对端未参与",unused:"未提交",fit:"拟合"};
  const where=(cell,d)=>`第 ${Math.floor(cell/d)+1} 行 · 第 ${cell%d+1} 格`;
  const clamp=(v,m)=>Math.max(0,Math.min(m,v));
  function close(){
    session?.controller?.abort();
    session=null;
    if(dialog.open)dialog.close();
    for(const id of ["list","info","image","peer"])el(id).replaceChildren();
  }
  el("close").onclick=close;
  dialog.onclose=()=>{if(!dialog.open)close();};

  // Each axis spans its own image dimension. Pixel centre (0,0) is one
  // half-pixel from the upper left edge on both the preview and the plot.
  function extent(s){
    const r=s.data;
    const full=[0,0,r.width,r.height];
    const points=(r.original||r.support).hull;
    if(!s.zoom||!points.length)return full;
    function axis(i,size){
      let low=size,high=0;
      for(const p of points){low=Math.min(low,p[i]+.5);high=Math.max(high,p[i]+.5);}
      const span=Math.min(size,Math.max(8,(high-low)*1.2,size*.025));
      return [clamp((low+high-span)/2,size-span),span];
    }
    const [x,w]=axis(0,r.width),[y,h]=axis(1,r.height);
    return [x,y,w,h];
  }
  function draw(){
    const s=session;
    if(!live(s)||!s.data||el("body").hidden)return;
    const canvas=el("view"),r=s.data,d=r.options.divisions;
    const cw=canvas.clientWidth,ch=canvas.clientHeight,scale=window.devicePixelRatio||1;
    if(cw<80||ch<88)return;
    canvas.width=cw*scale;canvas.height=ch*scale;
    const c=canvas.getContext("2d");c.scale(scale,scale);
    const [x0,y0,w,h]=extent(s);
    const dx=62,dy=20,W=cw-dx-18,H=ch-dy-34;
    const X=x=>dx+(x-x0)*W/w,Y=y=>dy+(y-y0)*H/h;
    s.transform={x0,y0,w,h,dx,dy,W,H};
    c.save();c.beginPath();c.rect(dx,dy,W,H);c.clip();
    c.fillStyle="#252c37";c.fillRect(dx,dy,W,H);
    if(s.picture&&el("background").checked){
      c.globalAlpha=.62;
      const {naturalWidth:a,naturalHeight:b}=s.picture;
      c.drawImage(s.picture,x0*a/r.width,y0*b/r.height,w*a/r.width,h*b/r.height,dx,dy,W,H);
      c.globalAlpha=1;
    }
    const bins=r.support.bins,max=Math.max(1,...bins);
    function area(i){
      const x=i%d*r.width/d,y=Math.floor(i/d)*r.height/d;
      return [X(x),Y(y),r.width*W/(d*w),r.height*H/(d*h)];
    }
    for(const [i,n] of bins.entries()){
      const rect=area(i);
      c.fillStyle=n?`rgba(0,217,192,${.17+.32*Math.sqrt(n/max)})`:"rgba(19,23,30,.17)";
      c.fillRect(...rect);c.lineWidth=.6;c.strokeStyle="#edf3ff44";c.strokeRect(...rect);
    }
    if(s.gap){
      const g=r.support[s.gap],rows=s.gap==="line_gap";
      const rect=rows?[X(0),Y(g.start),r.width*W/w,g.count*H/h]:[X(g.start),Y(0),g.count*W/w,r.height*H/h];
      c.fillStyle="rgba(255,166,64,.22)";c.fillRect(...rect);
      c.strokeStyle="#ffb56c";c.lineWidth=1.5;c.strokeRect(...rect);
      const cx=X(s.center[0]+.5),cy=Y(s.center[1]+.5);
      c.beginPath();c.moveTo(cx-7,cy);c.lineTo(cx+7,cy);c.moveTo(cx,cy-7);c.lineTo(cx,cy+7);c.stroke();
    }
    function outline(points,color,dash){
      if(points.length<2)return;
      c.beginPath();
      for(const [x,y] of points)c.lineTo(X(x+.5),Y(y+.5));
      c.closePath();c.lineWidth=1.7;c.setLineDash(dash);c.strokeStyle=color;c.stroke();c.setLineDash([]);
    }
    if(r.original)outline(r.original.hull,"#ffbd70",[6,4]);
    outline(r.support.hull,"#5bffdf",[]);
    for(const [u,v,kind,single] of r.markers){
      const x=X(u+.5),y=Y(v+.5);
      c.beginPath();c.arc(x,y,r.markers.length>1500?1.7:3.2,0,2*Math.PI);
      c.lineWidth=1;c.fillStyle=retained(kind)?"#73ffe8":"#ff9074";
      c.strokeStyle="#08161f";c.fill();c.stroke();
      if(single){c.strokeStyle="#ffd961";c.lineWidth=1.5;c.strokeRect(x-5,y-5,10,10);}
    }
    c.lineWidth=2;
    if(s.active!=null){c.strokeStyle="#fff";c.strokeRect(...area(s.active));}
    if(r.options.cell!=null){c.strokeStyle="#66c7ff";c.strokeRect(...area(r.options.cell));}
    if(s.selected){
      c.beginPath();c.arc(X(s.selected.sample+.5),Y(s.selected.line+.5),10,0,2*Math.PI);
      c.strokeStyle="#fff";c.stroke();
    }
    c.restore();
    c.lineWidth=1;c.strokeStyle="#adc0d47d";c.strokeRect(dx,dy,W,H);
    c.font="11px system-ui";c.fillStyle="#c7d4e0";c.textAlign="right";
    for(const t of [0,.25,.5,.75,1])c.fillText(fmt(Math.round(y0+(h-1)*t),0),dx-8,dy+H*t+4);
    c.textAlign="center";c.fillText("列",dx+W/2,ch-10);
    c.textAlign="left";c.fillText("行",8,dy+H*.375+4);
    c.fillText(fmt(Math.round(x0),0),dx,ch-10);
    c.textAlign="right";c.fillText(fmt(Math.round(x0+w-1),0),dx+W,ch-10);
  }
  new ResizeObserver(draw).observe(el("field"));
  function identify(s,i){
    s.active=i;
    const r=s.data,d=r.options.divisions;
    const location=el("location");
    location.textContent=i==null?"点击网格查看量测。列、行分别缩放，坐标从 0 开始。":
      where(i,d)+" · "+r.support.bins[i]+" 个支撑点"+(r.original?" · 原有 "+r.original.bins[i]+" 点":"");
    if(s.gap){
      const g=r.support[s.gap],axis=s.gap==="line_gap"?"行":"列";
      location.textContent="橙色空段 · 原图"+axis+" "+fmt(g.start)+"–"+fmt(g.end)+
        "（从 0 起算） · "+location.textContent;
    }
    draw();
  }
  function pixel(event){
    const s=session;
    if(!live(s)||!s.data||s.pending||!s.transform)return null;
    const {x0,y0,w,h,dx,dy,W,H}=s.transform;
    const x=(event.offsetX-dx)/W,y=(event.offsetY-dy)/H;
    if(x<0||x>=1||y<0||y>=1)return null;
    const a=x0+x*w,b=y0+y*h,r=s.data,d=r.options.divisions;
    return {cell:Math.floor(b*d/r.height)*d+Math.floor(a*d/r.width),
      position:[clamp(a-.5,r.width-1),clamp(b-.5,r.height-1)]};
  }
  el("view").onpointermove=event=>{
    const p=pixel(event);
    if(p&&session.active!==p.cell)identify(session,p.cell);
  };
  el("view").onpointerleave=()=>{if(session?.data)identify(session,session.data.options.cell);};
  el("view").onclick=event=>{
    const p=pixel(event);if(p)load(session,{cell:p.cell,center:p.position});
  };
  el("view").onkeydown=e=>{
    const s=session;
    if(!s?.data||s.pending)return;
    const r=s.data,d=r.options.divisions,i=s.active??r.options.cell??0;
    if(e.key==="Enter"){
      e.preventDefault();
      load(s,{cell:i,center:[(i%d+.5)*r.width/d-.5,(Math.floor(i/d)+.5)*r.height/d-.5]});
      return;
    }
    const jump={ArrowLeft:-1,ArrowRight:1,ArrowUp:-d,ArrowDown:d}[e.key];
    if(jump){e.preventDefault();identify(s,clamp(i+jump,d*d-1));}
  };
  el("background").onchange=draw;
  el("zoom").onclick=()=>{
    const s=session;s.zoom=!s.zoom;
    el("zoom").textContent=s.zoom?"查看全图":"放大量测区";
    el("zoom").setAttribute("aria-pressed",String(s.zoom));draw();
  };
  function report(s){
    const r=s.data,c=r.counts,f=r.support,o=r.original,d=r.options.divisions;
    const info=el("info"),help=el("note"),anchor=r.anchor;
    const label=[fmt(r.width)+" × "+fmt(r.height)+" px"];
    if(o)label.push(anchor==null?"本景未入网":anchor===r.options.index?"本景为锚景":"锚景 "+(anchor+1));
    info.replaceChildren(node("strong",label.join(" · ")));
    function line(title,value){
      const item=node("div",undefined,"cn-row");item.append(node("span",title,"muted"),value instanceof Node?value:node("strong",value));info.append(item);
    }
    function both(fn){return (o?fn(o)+" → ":"")+fn(f);}
    line(o?"拟合 → 有支撑":"拟合地物",both(v=>fmt(v.total)));
    line("有量测的格子",both(v=>fmt(v.occupied))+" / "+d*d);
    line("量测凸包占原图",both(v=>inside(100-v.outside_pct)));
    if(f.interior){
      const {count,distance,cell}=f.interior;
      const action=node("button",`定位最远空格 · ${distance} 格`,"link");
      action.title="从格心在凸包内的空格中，定位与最近支撑格相隔最远的一格。行、列各走一步或斜走一步均算一格。";
      action.onclick=()=>focusGap(s,{cell});
      line("凸包内 "+count+" 个空格",action);
    }
    if(r.suggestions?.length){
      const review=node("details");
      review.open=r.options.cell!=null||!!s.checked;
      review.append(node("summary","建议补点窗口 · "+r.suggestions.length+" 处"),
        node("p","优先看两景直接拟合点包围的空格，再参考构网时的整对重叠与共同纹理。候选位置的通视、纹理和对应关系仍待核实。","muted"));
      if(r.can_probe&&!r.stale&&!s.checked){
        const check=node("button","核对两景原图有效像元");
        check.onclick=()=>probe(s,check);
        review.append(check);
      }
      for(const v of r.suggestions){
        const locate=node("button",where(v.cell,d)+" · 距支撑 "+v.distance+" 格","link");
        locate.onclick=()=>focusGap(s,v);
        const item=node("div"),note=[];
        if(v.lost)note.push(v.lost+" 点未保留");
        if(v.peer!=null){
          note.push("第 "+(v.peer+1)+" 景",v.peer_center?"直接量测包围，可估位":"仅有邻近连接");
          if(v.nearby)note.push("附近 "+v.nearby+" 格有连接");
          if(v.overlap!=null)note.push(v.overlap?"足迹重叠 "+fmt(v.overlap,2)+"%":"足迹重叠为零，需复核");
          if(v.common_texture!=null)note.push("整对共同纹理采样 "+v.common_texture);
          if(v.centres_valid!=null)note.push(v.centres_valid?"两窗中心均有值":"存在无值中心",
            "小窗有效占比较低者 "+fmt(v.min_valid_pct,1)+"%");
          else note.push("窗口有效性未知");
        }else note.push("可用对景未知，请先核实重叠范围");
        item.append(locate,node("div",note.join(" · "),v.centres_valid===false||v.overlap===0?"warning":"muted"));
        review.append(item);
      }
      info.append(review);
    }
    for(const [axis,key] of [["连续空行","line_gap"],["连续空列","column_gap"]]){
      const g=f[key];
      if(!g){line("最长"+axis,"无");continue;}
      const action=node("button",`${fmt(g.start)}–${fmt(g.end)}（${fmt(g.pct)}%）`,"link");
      action.title="定位到这段空白的中间位置";
      action.onclick=()=>focusGap(s,{gap:key,start:g.start,end:g.end});
      line("最长"+axis,action);
    }
    if(o){
      line("本景剔除 / 未提交 / 缺对端",[c.rejected||0,c.unused||0,c.unpaired||0].join(" / "));
      if(r.residuals.n)line("拟合残差 RMSE",fmt(r.residuals.rmse,3)+" px");
    }
    if(!f.total||!f.hull.length)info.append(node("p",s.network.images.length===2?
      "当前范围没有拟合支撑。请核对两景的重叠区和量测用途，检查能否补点。":"当前范围没有拟合支撑。请核对重叠区，检查是否需要桥接影像。","warning"));
    else if(f.hull.length<3)info.append(node("p","点位不足或共线。请在不同位置补充同名点。","warning"));
    if(o&&anchor===r.options.index)info.append(node("p","本景为锚景，残差受固定条件影响。","muted"));
    if(r.stale)info.append(node("p","来源已变化。仅可查看存档，不能编辑量测。","warning"));
    el("cut").hidden=!r.unique_links;
    const notes=["每个地物在本景计一次。只看直接连接时，两端须有该量测。未用调参和终检点。"];
    if(f.interior)notes.push("凸包内空格按格心归属。到最近支撑格的距离按行列格数较大者计，含斜向，不能换算为月面距离。");
    if(o)notes.push("平差后仅统计同组内双方均保留的直接连接和单景三维地控。拟合残差不能代表独立精度。");
    if(r.unique_links)notes.push("黄色框标出"+(o?"平差后":"原网中")+"承担唯一连接的地物，建议在其他位置再补连接。");
    if((o||f).total>r.markers.length)notes.push("图上抽样显示 "+fmt(r.markers.length)+" 点。统计、分格和列表包含全部点。");
    if(s.failed)notes.push("预览暂不可用，仍可查看量测分布。");
    notes.push("空行空列按最近像元统计。分布没有区分地物可见性和重叠条件，不能仅据空白判定需要补点。");
    help.textContent=notes.join("");
    const off=r.options.offset,cell=r.options.cell;
    el("all").hidden=cell==null;
    el("add").hidden=cell==null||r.stale;
    el("total").textContent=(cell==null?"全部量测":where(cell,d))+" · "+fmt(r.total);
    el("prev").disabled=off===0;
    el("next").disabled=off+r.page_size>=r.total;
    el("more").hidden=r.total<=r.page_size;
    el("page").textContent=`${fmt(off+1)}–${fmt(off+r.rows.length)} / ${fmt(r.total)}`;
    const list=el("list");list.replaceChildren();
    if(!r.rows.length)list.append(node("p","此处没有用于拟合的量测。","muted"));
    for(const row of r.rows){
      const item=node("div",undefined,"cns-row"),b=node("button"),open=node("button","原图量测");
      b.append(node("strong",row.id),node("span",Number(row.sample.toFixed(2))+" / "+Number(row.line.toFixed(2))));
      const note=[status[row.status]];
      if(row.delta)note.push(fmt(Math.hypot(...row.delta),3)+" px");
      if(row.single)note.push("唯一连接");
      if(row.kind!=="tie")note.push(({xyz:"三维地控",horizontal:"平面地控",height:"高程地控"})[row.kind]||row.kind);
      const text=node("small",note.join(" · "),retained(row.status)?"muted":"cns-caution");
      b.append(text);
      b.title="列 "+row.sample+" · 行 "+row.line+(row.direct.length?" · 直接连接 "+row.direct.map(i=>i+1).join("、"):"");
      b.onclick=()=>{
        s.selected=row;
        for(const other of list.children)other.removeAttribute("aria-current");
        item.setAttribute("aria-current","true");identify(s,row.cell);
      };
      open.disabled=r.stale;
      open.onclick=()=>edit(s,row);
      item.append(b,open);list.append(item);
    }
    el("inspector").scrollTop=0;
  }

  function edit(s,row){
    if(!live(s)||s.pending||s.data.stale)return;
    const {index,peer}=s.data.options;
    const candidate=!row&&s.data.suggestions?.find(v=>v.cell===s.data.options.cell&&v.peer!=null);
    const pair={left:index,right:peer??row?.used?.[0]??row?.direct[0]??candidate?.peer??s.data.partners[0]?.[0]??(index?0:1)};
    if(!row){
      pair.center=s.center;
      if(candidate?.peer_center&&pair.right===candidate.peer&&!s.gap){
        const {width,height,options:{divisions:d}}=s.data;
        const center=[(candidate.cell%d+.5)*width/d-.5,(Math.floor(candidate.cell/d)+.5)*height/d-.5];
        // An explicit click elsewhere in this cell takes priority over the window estimate.
        if(center.every((x,i)=>x===s.center?.[i]))pair.peerCenter=candidate.peer_center;
      }
    }
    close();s.edit(row?.id??null,pair);
  }
  async function preview(s,i){
    s.controller?.abort();
    const controller=s.controller=new AbortController();
    s.picture=null;s.failed=false;
    let url;
    try{
      const blob=await s.overview(i,controller.signal);
      if(!live(s)||controller.signal.aborted)return;
      url=URL.createObjectURL(blob);
      const image=new Image();
      await new Promise((ok,fail)=>{image.onload=ok;image.onerror=fail;image.src=url;});
      if(live(s)&&!controller.signal.aborted){s.picture=image;draw();}
    }catch{
      if(live(s)&&!controller.signal.aborted){
        s.failed=true;
        if(s.data)el("note").append("预览暂不可用，仍可查看量测分布。");
      }
    }finally{if(url)URL.revokeObjectURL(url);}
  }
  function focusGap(s,{gap,start,end,cell}){
    if(s.zoom)el("zoom").click();
    const {width,height}=s.network.images[Number(el("image").value)],d=Number(el("divisions").value);
    if(cell!=null){
      const center=[clamp((cell%d+.5)*width/d-.5,width-1),clamp((Math.floor(cell/d)+.5)*height/d-.5,height-1)];
      return load(s,{cell,center});
    }
    const x=gap==="column_gap"?(start+end)/2:(width-1)/2;
    const y=gap==="line_gap"?(start+end)/2:(height-1)/2;
    load(s,{cell:Math.floor((y+.5)*d/height)*d+Math.floor((x+.5)*d/width),center:[x,y],gap});
  }
  async function probe(s,button){
    const before=s.data;
    button.disabled=true;button.textContent="正在读取两景原图…";
    try{
      const data=await s.inspect({...before.options,probe:true});
      if(!live(s)||s.data!==before)return;
      s.checked=data.stale?null:data.suggestions;
      s.data=data;report(s);identify(s,data.options.cell);
    }catch(e){
      if(!live(s)||s.data!==before)return;
      button.disabled=false;button.textContent="重新核对原图";
      button.after(node("p",e.message,"warning"));
    }
  }
  async function load(s,{cell=null,center=null,offset=0,gap=null}={}){
    if(!live(s))return;
    const index=Number(el("image").value),seq=++s.seq;
    const peer=el("peer").value===""?null:Number(el("peer").value);
    const scope=[index,peer,el("divisions").value].join("/");
    if(s.checkedScope!==scope){s.checked=null;s.checkedScope=scope;}
    if(index!==s.shown){
      s.shown=index;s.zoom=false;
      el("zoom").setAttribute("aria-pressed","false");el("zoom").textContent="放大量测区";
      preview(s,index);
    }
    s.pending=true;s.data=null;
    el("message").hidden=false;el("message").textContent="正在核对原图量测…";
    el("body").hidden=true;
    try{
      const data=await s.inspect({index,peer,divisions:Number(el("divisions").value),cell,offset});
      if(!live(s)||s.seq!==seq)return;
      if(data.stale)s.checked=null;
      if(s.checked)data.suggestions=s.checked;
      if(gap){
        const g=data.support[gap],mid=center[gap==="line_gap"?1:0];
        if(!g||(g.start+g.end)/2!==mid)throw Error("拟合支撑范围已改变，请重新打开连接图。");
      }
      s.pending=false;s.data=data;s.selected=null;s.center=center;s.gap=gap;
      const counts=new Map(data.partners);
      el("peer").replaceChildren(option("全部拟合点",""));
      s.network.images.forEach((img,i)=>{
        if(i!==index)el("peer").append(option(`与第 ${i+1} 景连接 · ${counts.get(i)||0} 点 · ${img.name}`,i));
      });
      el("peer").value=peer??"";
      el("zoom").disabled=!(data.original||data.support).total;
      el("message").hidden=true;el("body").hidden=false;
      report(s);identify(s,cell);
    }catch(e){
      if(live(s)&&seq===s.seq){s.pending=false;el("message").textContent=e.message;}
    }
  }
  function page(step){
    const {options,page_size}=session.data;
    load(session,{cell:options.cell,center:session.center,offset:options.offset+step*page_size,gap:session.gap});
  }
  el("all").onclick=()=>load(session);
  el("prev").onclick=()=>page(-1);
  el("next").onclick=()=>page(1);
  el("add").onclick=()=>edit(session,null);
  el("image").onchange=()=>{el("peer").value="";load(session);};
  el("peer").onchange=el("divisions").onchange=()=>load(session);
  function open(input){
    close();
    const s=session={...input,task:current.id,seq:0};
    el("image").replaceChildren(...s.network.images.map((f,i)=>option((i+1)+" · "+f.name,i)));
    el("image").value=s.index;
    el("peer").replaceChildren(option("全部拟合点",""));
    if(s.peer!=null){el("peer").append(option("连接",s.peer));el("peer").value=s.peer;}
    el("version").textContent="网 "+s.network.version.slice(0,8)+(s.binding?" · 相机 "+s.binding.id.slice(0,8):"");
    el("inspector").querySelector("details").open=false;
    el("kind").textContent=s.binding?"平差后支撑":"拟合点与凸包";
    el("before").hidden=el("rejected").hidden=!s.binding;
    el("body").hidden=true;
    dialog.showModal();
    if(s.focusGap?.cell!=null)el("divisions").value="16";
    if(s.focusGap)focusGap(s,s.focusGap);else load(s);
  }
  window.controlSupport={open,close};
})();
