"use strict";
(() => {
  const el=id=>document.getElementById("sensor-"+id);
  const panel=el("dialog"),map=el("map"),zoom=el("zoom"),field=el("field");
  const frame=el("frame"),pane=el("scroll"),photo=el("photo"),quality=el("quality"),thumb=el("thumb");
  const clamp=(v,min,max)=>Math.max(min,Math.min(max,v));
  let ticket=0, report=null, x=0, y=0;
  let factor=1,width=0,height=0,centerX=.5,marginX=0,marginY=0,subpixelY=0;
  let fills=[],press=null,blockClick=false;
  const labels={
    missing:"无效像元占比",null:"缺测 NULL",lrs:"表示下限 LRS",lis:"仪器低饱和 LIS",
    his:"仪器高饱和 HIS",hrs:"表示上限 HRS",other:"其他无效值",noise:"高频残差",
    texture:"局部纹理"
  };
  const description={
    missing:"各类特殊像元与其他无效值的总占比。",texture:"间隔 4 个像元的水平、垂直灰度梯度幅值中位数。",
    noise:"2 × 2 对角高频残差的稳健尺度。阴影内的低值仍可包含有效细节。",
    column_delta:"图上显示差值的绝对值，表内保留区块差值的正负。"
  };
  const fmt=v=>v==null?"—":v===0?"0":v.toLocaleString("zh-CN",{maximumSignificantDigits:4});
  const count=v=>v.toLocaleString("zh-CN");
  const pc=p=>p>0&&p<.0001?"<0.01%":p<1&&p>.9999?">99.99%":fmt(p*100)+"%";
  const cells=()=>report.cells;
  const area=(i,r=report)=>Math.min(r.width-i%r.cols*r.edge,r.edge)*
      Math.min(r.height-Math.floor(i/r.cols)*r.edge,r.edge);
  const name=k=>k==="column_delta"?report.columns:labels[k];
  const missing=row=>row.slice(0,6).reduce((a,b)=>a+b,0);
  function validate(r){
    const counts=["null","lrs","lis","his","hrs","other"];
    if(![r?.width,r?.height,r?.edge].every(n=>Number.isSafeInteger(n)&&n>0)||
        r.cols!==Math.ceil(r.width/r.edge)||r.rows!==Math.ceil(r.height/r.edge)||
        !Array.isArray(r.cells)||r.cells.length!==r.cols*r.rows||!Array.isArray(r.fields)||
        !counts.every((f,i)=>f===r.fields[i]))throw Error("质量图缺少必要的尺寸、字段或区块");
    const sums=counts.map(()=>0);
    r.cells.forEach((row,i)=>{
      if(!Array.isArray(row)||row.length!==r.fields.length||row.some((v,j)=>j<6?
          !Number.isSafeInteger(v)||v<0:v!==null&&!Number.isFinite(v))||missing(row)>area(i,r))
        throw Error("质量图区块记录异常");
      counts.forEach((_,j)=>sums[j]+=row[j]);
    });
    if(counts.some((f,j)=>r.special?.[f]!==sums[j]))throw Error("全景统计与逐块计数不一致，请核对原像质量记录");
  }
  // Compute the color scale once per metric, never on a pan or a wheel tick.
  function metric(){
    const r=report, key=field.value, k=r.fields.indexOf(key);
    const values=cells().map((row,i)=>k<0?missing(row)/area(i):k<6?row[k]/area(i):row[k]==null?null:Math.abs(row[k]));
    const sorted=k>=6?values.filter(v=>v!=null).sort((a,b)=>a-b):[];
    const limit=k<6?1:sorted[Math.floor(.98*sorted.length)]||sorted.at(-1)||0;
    const unit=({iof:"I/F",radiance:"辐亮度"})[r.unit]||"单位未记录";
    el("min").textContent=k<6?"0%":"0";
    el("max").textContent=k<6?"100%":!sorted.length?"无样本":(limit?"≥ ":"")+fmt(limit);
    el("note").textContent=(description[key]||"图上显示该类像元占区块的比例，表内列出像元数。")+
      (key==="column_delta"?(r.sensor==="nac"?"偶数列相对相邻两列。":r.sensor==="shadowcam"?"仅在 512 列通道边界比较左右相邻列。":""):"")+
      (k>=6?" "+unit+" · "+count(sorted.length)+" / "+count(values.length)+" 格有样本。色标上限取第 98 百分位。":"");
    const colors=Array.from({length:256},(_,i)=>{
      const a=i<128?[21,58,119]:[43,184,158],b=i<128?[43,184,158]:[255,215,90];
      return "rgb("+a.map((v,j)=>Math.round(v+(b[j]-v)*(i%128)/127)).join(",")+")";
    });
    fills=values.map(v=>v==null?"#59606b":colors[Math.round(255*Math.min(1,v/(limit||1)))]);
  }
  function grid(redraw){
    // Whole canvas pixels per cell, cropped by the sheet at partial edge cells.
    // Bound the bitmap even when a long strip is magnified far beyond screen size.
    const r=report,unit=width*r.edge/r.width;
    const step=Math.max(1,Math.min(8,Math.ceil(unit*(window.devicePixelRatio||1)),
      Math.floor(6000/Math.max(r.cols,r.rows)),Math.floor(Math.sqrt(6e6/fills.length))));
    const w=Math.min(6000,r.cols*step),h=Math.min(6000,r.rows*step);
    if(!redraw&&map.width===w&&map.height===h)return;
    map.width=w;map.height=h;
    map.style.width=100*r.cols*r.edge/r.width+"%";
    map.style.height=100*r.rows*r.edge/r.height+"%";
    const ctx=map.getContext("2d"),px=i=>Math.round(i*w/r.cols),py=i=>Math.round(i*h/r.rows);
    fills.forEach((color,i)=>{
      const col=i%r.cols, line=Math.floor(i/r.cols);
      ctx.fillStyle=color;
      ctx.fillRect(px(col),py(line),px(col+1)-px(col),py(line+1)-py(line));
    });
  }
  const middle=(index,size)=>(index*report.edge+Math.min(size,(index+1)*report.edge))/(2*size);
  function inspect(){
    const r=report,key=field.value;
    frame.style.setProperty("--sensor-col",100*middle(x,r.width)+"%");
    frame.style.setProperty("--sensor-row",100*middle(y,r.height)+"%");
    const i=y*r.cols+x, row=cells()[i], base=area(i), total=r.width*r.height;
    el("position").textContent="列 "+count(x*r.edge+1)+"–"+count(Math.min((x+1)*r.edge,r.width))+
        " · 行 "+count(y*r.edge+1)+"–"+count(Math.min((y+1)*r.edge,r.height));
    const data=[["missing",pc(missing(row)/base),pc(missing(r.fields.slice(0,6).map(f=>r.special[f]))/total)]];
    r.fields.forEach((f,index)=>{
      if(index<6)data.push([f,count(row[index]),count(r.special[f])]);
      else if(name(f))data.push([f,fmt(row[index]),fmt(r[f])]);
    });
    el("rows").replaceChildren(...data.map(([f,a,b])=>{
      const tr=node("tr");if(f===key)tr.className="sensor-active";
      tr.append(node("td",name(f)),node("td",a),node("td",b));
      return tr;
    }));
  }
  // Shared image coordinates. A strip narrower than its pane may move all
  // the way across it, but at least half of the smaller extent stays visible.
  const centerY=()=>height?(pane.scrollTop+subpixelY-marginY)/height:.5;
  function pan(cx,cy){
    const left=clamp(width*cx,-marginX,width+marginX);
    centerX=left/width;
    // WebKit rounds scrollTop. Carry the fraction in the two sheet offsets so
    // small trackpad deltas do not accumulate into a different inspection row.
    const top=clamp(height*cy+marginY,0,height+2*marginY),scroll=Math.round(top);
    subpixelY=top-scroll;
    frame.style.setProperty("--sensor-pad",pane.clientHeight/2+marginY-subpixelY+"px");
    frame.style.setProperty("--sensor-pan",left+"px");
    pane.scrollTop=scroll;
  }
  function layout(level,cx,cy,redraw=false){
    factor=level;
    const w=quality.clientWidth,h=pane.clientHeight;
    const fit=Math.min(Math.max(1,w-12)/report.width,Math.max(1,h-12)/report.height);
    width=report.width*fit*level;height=report.height*fit*level;
    marginX=Math.max(0,(w-width)/2);marginY=Math.max(0,(h-height)/2);
    pane.style.overflowY=height>h?"auto":"hidden";
    frame.style.setProperty("--sensor-travel",height+2*marginY+"px");
    frame.style.setProperty("--sensor-width",width+"px");
    frame.style.setProperty("--sensor-height",height+"px");
    frame.style.setProperty("--sensor-ring",Math.max(8,Math.min(32,report.edge*fit*level*.64))+"px");
    zoom.value=String(level);
    if(!zoom.value){
      const custom=el("custom");
      custom.textContent=fmt(level)+" 倍";
      custom.value=String(level);zoom.value=custom.value;
    }
    grid(redraw);pan(cx,cy);
  }
  function reset(){
    if(report)layout(1,.5,.5);
  }
  function finish(cancel=false){
    if(!press)return;
    const {target,id,timer,dragging}=press;
    press=null;blockClick=cancel||dragging;
    clearTimeout(timer);
    pane.classList.remove("dragging");
    if(target.hasPointerCapture?.(id))target.releasePointerCapture(id);
  }
  function grab(){
    clearTimeout(press.timer);
    press.dragging=true;
    pane.classList.add("dragging");
  }
  pane.addEventListener("pointerdown",e=>{
    if(!report||press||e.button!==0)return;
    blockClick=false;
    press={target:e.target,id:e.pointerId,x:e.clientX,y:e.clientY,cx:centerX,cy:centerY(),
      timer:setTimeout(grab,250),dragging:false};
    if(e.isTrusted)e.target.setPointerCapture(e.pointerId);
  });
  function move(e){
    if(!press||press.id!==e.pointerId)return;
    const dx=e.clientX-press.x,dy=e.clientY-press.y;
    if(!press.dragging){
      if(Math.hypot(dx,dy)<4)return;
      grab();
    }
    pan(press.cx-dx/width,press.cy-dy/height);
  }
  pane.addEventListener("pointermove",move);
  pane.addEventListener("pointerup",e=>{
    if(press?.id!==e.pointerId)return;
    move(e);finish();
  });
  for(const type of ["pointercancel","lostpointercapture"])pane.addEventListener(type,e=>{
    if(press?.id===e.pointerId)finish(true);
  });
  window.addEventListener("blur",()=>finish(true));
  pane.addEventListener("wheel",e=>{
    if(!report||!e.deltaY)return;
    e.preventDefault();e.stopPropagation();
    finish(true);
    const pixels=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?pane.clientHeight:1);
    const next=clamp(factor*Math.exp(-clamp(pixels,-320,320)*.0025),1,128);
    if(next===1){reset();return;}
    if(next===factor)return;
    const box=(photo.contains(e.target)?photo:quality).getBoundingClientRect();
    const top=pane.getBoundingClientRect().top;
    const dx=e.clientX-box.left-box.width/2,dy=e.clientY-top-pane.clientHeight/2;
    const cy=centerY(),u=centerX+dx/width,v=cy+dy/height,k=1-factor/next;
    // Over a narrow strip's empty margin, zoom that axis about the view center.
    layout(next,centerX+(u>=0&&u<=1?k*dx/width:0),cy+(v>=0&&v<=1?k*dy/height:0));
  },{passive:false});
  for(const src of [map,thumb])src.addEventListener("click",e=>{
    if(blockClick){blockClick=false;return;}
    if(!report||e.button!==0)return;
    const rect=src.parentElement.getBoundingClientRect(),r=report;
    if(!rect.width||!rect.height)return;
    x=clamp(Math.floor((e.clientX-rect.left)/rect.width*r.width/r.edge),0,r.cols-1);
    y=clamp(Math.floor((e.clientY-rect.top)/rect.height*r.height/r.edge),0,r.rows-1);
    inspect();map.focus({preventScroll:true});
  });
  map.addEventListener("keydown",e=>{
    if(!report||!["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"].includes(e.key))return;
    e.preventDefault();e.stopPropagation();
    x=Math.max(0,Math.min(report.cols-1,x+(e.key==="ArrowLeft"?-1:e.key==="ArrowRight"?1:0)));
    y=Math.max(0,Math.min(report.rows-1,y+(e.key==="ArrowUp"?-1:e.key==="ArrowDown"?1:0)));
    inspect();pan(width>quality.clientWidth?middle(x,report.width):.5,
                  height>pane.clientHeight?middle(y,report.height):.5);
  });
  field.onchange=()=>{if(report){metric();grid(true);inspect();}};
  zoom.onchange=()=>{
    if(!report)return;
    const level=Number(zoom.value);
    if(level===1)reset();
    else layout(level,middle(x,report.width),middle(y,report.height));
  };
  el("reset").onclick=reset;
  panel.addEventListener("close",()=>{
    if(panel.open)return;
    finish(true);ticket++;report=null;fills=[];thumb.removeAttribute("src");
  });
  window.addEventListener("resize",()=>{
    if(report&&panel.open){finish(true);layout(factor,centerX,centerY());}
  });
  async function show(url,filename,image){
    const owner=current?.id,opened=taskTicket;
    const same=()=>opened===taskTicket&&owner===current?.id&&
      url.startsWith("tasks/"+owner+"/production/"+$("prod-runs").value+"/");
    if(!owner||!same())return;
    const id=++ticket;
    finish(true);blockClick=false;
    report=null;el("content").hidden=true;el("status").textContent="正在核对原像质量图…";
    thumb.removeAttribute("src");
    el("title").textContent="原像质量图 · "+filename;
    panel.showModal();
    try {
      const r=await api(url);
      if(id!==ticket||!panel.open)return;
      if(!same()){panel.close();return;}
      validate(r);
      report=r;x=Math.floor(r.width/(2*r.edge));y=Math.floor(r.height/(2*r.edge));
      field.replaceChildren(...["missing",...r.fields].filter(name).map(f=>new Option(name(f),f)));
      const texture=r.fields.indexOf("texture");
      field.value=texture>=0&&r.cells.some(row=>row[texture]!=null)?"texture":"missing";
      el("status").textContent=(({nac:"LROC NAC",shadowcam:"ShadowCam"})[r.sensor]||"仪器未记录")+" · "+count(r.width)+" × "+count(r.height)+
        " 像元 · 每格 "+r.edge+" × "+r.edge+" 像元，边缘按实际尺寸计算";
      photo.hidden=el("photo-label").hidden=!image?.src;
      if(image?.src)thumb.src=image.src;
      el("content").hidden=false;
      metric();inspect();layout(1,.5,.5,true);
    } catch(err){
      if(ticket!==id||!panel.open)return;
      if(!same()){panel.close();return;}
      report=null;el("content").hidden=true;el("status").textContent="质量图加载失败。"+err.message;
    }
  }
  window.sensorUI={show};
})();
