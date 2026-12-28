"use strict";
(() => {
  const box=node("dialog"),el=k=>$("jobs-"+k);
  box.id="jobs-pair-dialog";box.setAttribute("aria-labelledby","jobs-title");
  box.innerHTML=`
    <header class="cn-row">
      <h2 id="jobs-title">核对原像量测</h2><span id="jobs-track"></span><span class="spacer"></span>
      <button id="jobs-close">关闭</button>
    </header>
    <div id="jobs-content">
      <div class="cn-row">
        <select id="jobs-variant" aria-label="重测方向" hidden></select>
        <select id="jobs-space" aria-label="量测影像">
          <option value="native">原相机影像</option>
          <option value="ground">构网正射 · 同一范围</option>
          <option value="centered">构网正射 · 各自居中</option>
        </select>
        <label for="jobs-size">窗口</label>
        <select id="jobs-size">
          <option value="33">33 像素</option><option value="65">65 像素</option>
          <option value="129" selected>129 像素</option><option value="257">257 像素</option>
          <option value="513">513 像素</option>
        </select>
        <label class="check"><input id="jobs-mark" type="checkbox" checked>显示量测标记</label>
        <span class="spacer"></span><span id="jobs-residual"></span>
      </div>
      <div id="jobs-adjust" class="cn-row" hidden>
        <span id="jobs-scale"></span>
        <span class="spacer"></span>
        <label id="jobs-blend" class="check">左图叠加右图
          <input type="range" min="0" max="100" value="0" step="1" id="jobs-opacity"/>
          <output id="jobs-percent" for="jobs-opacity">0%</output>
        </label>
      </div>
      <div id="jobs-hint" role="status"></div>
      <div id="jobs-frames"></div>
      <p id="jobs-note" class="muted"></p>
    </div>`;
  document.body.append(box);
  let review;
  const fmt=(v,n=3)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumFractionDigits:n,useGrouping:false}):"—";
  function mark(ctx,info,p,left,top,k,colour,ghost){
    ctx.save();ctx.translate(left+(info.x-p.left+.5)*k,top+(info.y-p.top+.5)*k);
    ctx.beginPath();
    if(ghost){
      ctx.setLineDash([8,6]);ctx.arc(0,0,27,0,Math.PI*2);
    }else{
      ctx.arc(0,0,20,0,Math.PI*2);
      for(let i=0;i<4;i++){ctx.moveTo(8,0);ctx.lineTo(43,0);ctx.rotate(Math.PI/2);}
    }
    ctx.strokeStyle="#06070acc";ctx.lineWidth=8;ctx.stroke();
    ctx.strokeStyle=colour;ctx.lineWidth=4;ctx.stroke();ctx.restore();
  }
  function paint(frame){
    const {canvas,image,info,colour}=frame,p=info.patch;
    const ctx=canvas.getContext("2d"),size=canvas.width;
    const k=size/Math.max(p.width,p.height);
    const left=(size-p.width*k)/2,top=(size-p.height*k)/2;
    ctx.fillStyle="#12151a";ctx.fillRect(0,0,size,size);ctx.imageSmoothingEnabled=false;
    ctx.drawImage(image,left,top,p.width*k,p.height*k);
    if(frame.overlay){
      ctx.save();ctx.globalAlpha=Number(el("opacity").value)/100;
      ctx.drawImage(frame.overlay,left,top,p.width*k,p.height*k);
      ctx.restore();
    }
    if(!el("mark").checked)return;
    if(frame.other)mark(ctx,frame.other.info,p,left,top,k,frame.other.colour,true);
    mark(ctx,info,p,left,top,k,colour,false);
  }
  async function decode(info,index,s,ground){
    const {patch:p}=info,blob=new Blob([Uint8Array.from(atob(p.png),c=>c.charCodeAt(0))],{type:"image/png"});
    const url=URL.createObjectURL(blob),image=new Image();
    try{
      image.src=url;
      await image.decode();
    }finally{URL.revokeObjectURL(url);}
    if(image.naturalWidth!==p.width||image.naturalHeight!==p.height)throw Error("原图小窗尺寸不符，请刷新");
    const panel=node("section"),canvas=node("canvas");
    canvas.width=canvas.height=1026;
    const sensor={nac:"NAC",shadowcam:"ShadowCam"}[info.sensor];
    const unit={iof:"I/F",radiance:"辐亮度"}[info.unit]||"物理量未核实";
    const name=[info.index+1,s.scenes[info.index],sensor,unit].filter(Boolean).join(" · ");
    canvas.setAttribute("aria-label",name+(ground?" 的正射量测位置":" 的原像量测位置"));
    const coords=s.marker.coords?.[index];
    const location=(ground?"正射":"")+"列 "+fmt(info.x+1)+" · 行 "+fmt(info.y+1);
    const raw=p.raw==null?"最近像元无值":"最近像元原值 "+Number(p.raw.toPrecision(8));
    const value=node("div",raw+" · 有效 "+fmt(100*p.valid_pixels/(p.width*p.height),1)+"%","muted");
    value.title="最近像元列 "+(p.sample+1)+" · 行 "+(p.line+1);
    const frame={panel,image,canvas,info,colour:index===0?"#44f8e5":"#ffbd57"};
    panel.append(node("strong",name),node("div",location),canvas,value);
    if(ground){
      const [x,y]=ground.xy[index];
      panel.append(node("div",(s.fine&&el("variant").value!=="original"?"重测格网位置 X ":"构网位置 X ")+fmt(x,2)+" · Y "+fmt(y,2)+" 米","muted"));
      return frame;
    }
    if(s.fine)return frame;
    if(s.marker.defect){
      panel.append(node("div",(s.marker.guided?"构网正射位置":"改正相机位置")+" · 经度 "+fmt(coords[0],6)+"° · 纬度 "+fmt(coords[1],6)+"°","muted"));
      return frame;
    }
    panel.append(node("div",coords?(s.marker.previous?s.marker.location+" 版位置 · ":"")+"经度 "+fmt(coords[0],6)+"° · 纬度 "+fmt(coords[1],6)+"°":
                   "距调参地物 "+s.marker.tune+" 的原像量测 "+fmt(s.marker.gaps[index],1)+" 像素","muted"));
    const extent=s.marker.extents?.[index];
    if(extent){
      const labels={within:"拟合凸包内",lateral:"行范围内，拟合凸包外",line_end:"超出拟合行范围",unknown:"没有足够的非共线拟合点"};
      const reach=extent.outside_px>0?" · 超出 "+fmt(extent.outside_px,1)+" 像素":"";
      const gap=Number.isFinite(extent.line_gap_px)?" · 距最近拟合行 "+fmt(extent.line_gap_px,1)+" 像素":"";
      panel.append(node("div",labels[extent.position]+reach+gap));
    }
    return frame;
  }
  async function load(s){
    const seq=++s.seq,live=()=>review===s&&seq===s.seq&&box.open&&current?.id===s.tid;
    const hint=el("hint"),origin=s.origin;
    const space=el("space").value,native=space==="native",shared=space==="ground";
    const variant=el("variant").value,finer=s.fine&&variant!=="original";
    const name=finer?"重测正射":"构网正射";
    el("title").textContent=native?"核对原像量测":"核对"+name;
    if(s.fine){
      const residual=s.marker.errors[variant];
      el("residual").textContent=Number.isFinite(residual)?"两端平面差 "+fmt(residual)+" 米":"两端平面差未核实";
      for(const option of el("space").options)if(option.value!=="native"){
        option.textContent=name+(option.value==="ground"?" · 同一范围":" · 各自居中");
        option.disabled=false;
      }
    }
    el("adjust").hidden=true;el("note").textContent="";
    hint.className="muted";hint.textContent=native?"正在按量测版本读取两景原图…":"正在核对版本并读取两景"+name+"…";
    el("frames").replaceChildren();s.frames=[];el("mark").disabled=true;
    const args={version:origin.version,network_sha256:origin.network_sha256,purpose:s.purpose,
                track:s.marker.track,edge:s.marker.edge,space,side:Number(el("size").value)};
    try{
      const data=finer?await s.fine.call({variant,space,side:args.side}):
        await api("tasks/"+s.tid+"/control/"+origin.run_id+"/pair-windows","POST",args);
      if(!live())return;
      if(data.version!==args.version||data.track!==args.track||data.purpose!==args.purpose||
          data.network_sha256!==args.network_sha256||data.space!==space||data.frames.length!==2||
          (!native&&!data.ground)||
          !data.frames.every((item,i)=>item.index===args.edge[i]))throw Error("量测点与相机版本不符，请重新打开记录");
      const frames=await Promise.all(data.frames.map((info,i)=>decode(info,i,s,data.ground)));
      if(!live())return;
      const {ground:g}=data;
      const unavailable=data.ground_reason||"";
      for(const opt of el("space").options)if(opt.value!=="native")opt.disabled=!data.ground_available;
      el("space").title=unavailable;
      if(shared){
        const [a,b]=frames;
        if(["width","height","left","top"].some(k=>a.info.patch[k]!==b.info.patch[k]))
          throw Error("两景窗口范围不一致，无法叠加，请重新打开该记录");
        const base=node("canvas");
        base.width=b.image.naturalWidth;base.height=b.image.naturalHeight;
        const ctx=base.getContext("2d");
        ctx.fillStyle="#12151a";ctx.fillRect(0,0,base.width,base.height);ctx.drawImage(b.image,0,0);
        a.overlay=base;a.other=b;b.other=a;
      }
      if(g){
        const [a,b]=g.xy;
        el("scale").textContent=fmt(g.resolution_m)+" 米/像素 · "+(finer?"重测格网":"构网时")+"两点相距 "+
          fmt(Math.hypot(a[0]-b[0],a[1]-b[1]),2)+" 米 · 正射 "+g.run.slice(0,8);
        el("adjust").hidden=false;el("blend").hidden=!shared;
      }
      el("note").textContent=(native?"原图方向和地面尺度各自独立。"+unavailable:
        (shared?"十字为本景，虚线圆为对景。":"两景按各自量测居中，显示范围不同。")+
        (s.marker.defect?"正射位置为构网时的原始量测。":finer?"位置来自较细正射，平面差来自同一版相机复核。":"构网位置来自原正射，平面差来自相机复核。"))+
        "列行从 1 起算。亮度各自拉伸，原值须按各自单位解读。";
      if(finer&&s.marker.first){
        const a=s.marker.first,b=s.marker.second;
        el("note").textContent+=" 小窗口最低相关 "+fmt(a.score)+"，与次峰差 "+fmt(a.gap)+"，往返差 "+
          fmt(a.closure)+" 米。"+(b?"大窗口往返差 "+fmt(b.closure)+" 米。":"大窗口无可核对结果。");
      }
      frames.forEach(paint);
      s.frames=frames;el("frames").replaceChildren(...frames.map(f=>f.panel));
      hint.textContent="";el("mark").disabled=false;
    }catch(error){
      if(!live())return;
      hint.className="error";hint.textContent=error.message+" ";
      const retry=node("button","重试");retry.onclick=()=>load(s);hint.append(retry);
    }
  }
  function clear(){review=null;el("frames").replaceChildren();el("hint").replaceChildren();}
  function close(){clear();if(box.open)box.close();}
  el("size").onchange=()=>{if(review)load(review);};
  function resetBlend(){el("opacity").value="0";el("percent").textContent="0%";}
  el("variant").onchange=el("space").onchange=()=>{resetBlend();if(review)load(review);};
  el("opacity").oninput=()=>{
    el("percent").textContent=el("opacity").value+"%";
    if(review?.frames[0]?.overlay)paint(review.frames[0]);
  };
  el("mark").onchange=()=>review?.frames.forEach(paint);
  el("close").onclick=close;
  box.onclose=()=>{if(!box.open)clear();};
  function open(reply,marker){
    close();
    const s=review={tid:current.id,origin:reply.origin,purpose:reply.options.purpose,fine:reply.fine,marker,scenes:reply.scenes,seq:0};
    const method={fit:"拟合",tune:"调参",check:"终检"}[s.purpose];
    el("track").textContent=method+" · "+marker.track+" · 版本 "+s.origin.version.slice(0,8);
    el("variant").replaceChildren();
    el("variant").hidden=!s.fine;
    if(s.fine){
      const names={forward:"左定右测",reverse:"右定左测",same:"原位置反投",original:"原量测"};
      for(const [key,label] of Object.entries(names)){
        if(key==="original"?!Number.isFinite(marker.errors.original):!marker.available.includes(key))continue;
        const item=node("option",label);item.value=key;el("variant").append(item);
      }
      if(s.fine.initial&&[...el("variant").options].some(o=>o.value===s.fine.initial))el("variant").value=s.fine.initial;
    }
    el("residual").textContent=marker.defect?marker.defect:s.fine?"":marker.tune?
      ("同对保留的直接拟合点 · "+(marker.inside?"两端均在":"至少一端在")+marker.radius+" 像素半径"+(marker.inside?"内":"外")):
      (marker.previous?"两端平面差　A "+fmt(Math.hypot(...marker.previous))+" 米 · B ":"两端平面差 ")+fmt(Math.hypot(...marker.adjusted))+" 米"+
      (marker.previous?" · 差 "+window.jointSupport.difference(marker.delta)+" 米":"");
    el("mark").checked=true;el("size").value="129";
    for(const opt of el("space").options){
      opt.disabled=!s.fine&&opt.value!=="native";
      if(opt.value!=="native")opt.textContent="构网正射"+(opt.value==="ground"?" · 同一范围":" · 各自居中");
    }
    el("space").value=s.fine&&s.marker.available.length?"ground":"native";
    resetBlend();
    box.showModal();el("content").scrollTop=0;load(s);
  }
  function openFit(reply,marker){
    const fit=marker.nearby,info=reply.nearby;
    if(!fit?.track||!info)return;
    // An older network may number this pair in the opposite order.
    const gaps=fit.edge.map(i=>fit.nearest_px[marker.edge.findIndex(j=>reply.scenes[j]===info.scenes[i])]);
    if(!gaps.every(Number.isFinite))throw Error("拟合影像与调参量测编号不符，请重新打开复核");
    open({origin:info.origin,scenes:info.scenes,options:{purpose:"fit"}},
         {track:fit.track,edge:fit.edge,tune:marker.track,gaps,radius:info.radius,inside:fit.count>0});
  }
  window.jointObservations={open,openFit,close};
})();
