"use strict";
(() => {
  const el=id=>document.getElementById("sensor-"+id);
  const panel=el("dialog"),map=el("map"),zoom=el("zoom"),field=el("field");
  let ticket=0, report=null, x=0, y=0;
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
  function paint(){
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
    const frame=el("frame"), pane=el("scroll");
    const h=Math.min(Math.max(pane.clientHeight-38,100),Math.max((pane.clientWidth-40)/2,50)*r.height/r.width)*Number(zoom.value);
    const w=h*r.width/r.height;
    for(const element of [map,el("thumb")]){
      element.style.width=w+"px";
      element.style.height=h+"px";
    }
    const scale=Math.min(window.devicePixelRatio||1,6000/Math.max(w,h),Math.sqrt(6e6/(w*h)));
    map.width=Math.max(1,Math.round(w*scale));
    map.height=Math.max(1,Math.round(h*scale));
    const sx=map.width/r.width,sy=map.height/r.height,ctx=map.getContext("2d");
    const px=i=>Math.round(i*r.edge*sx),py=i=>Math.round(i*r.edge*sy);
    const colors=Array.from({length:256},(_,i)=>{
      const a=i<128?[21,58,119]:[43,184,158],b=i<128?[43,184,158]:[255,215,90];
      return "rgb("+a.map((v,j)=>Math.round(v+(b[j]-v)*(i%128)/127)).join(",")+")";
    });
    values.forEach((v,i)=>{
      const col=i%r.cols, line=Math.floor(i/r.cols);
      ctx.fillStyle=v==null?"#59606b":colors[Math.round(255*Math.min(1,v/(limit||1)))];
      ctx.fillRect(px(col),py(line),px(col+1)-px(col),py(line+1)-py(line));
    });
    const cx=(px(x)+Math.min(map.width,px(x+1)))/2,cy=(py(y)+Math.min(map.height,py(y+1)))/2;
    ctx.beginPath();ctx.arc(cx,cy,Math.max(4*scale,(px(1)+py(1))*.32),0,Math.PI*2);
    ctx.strokeStyle="#111";ctx.lineWidth=3*scale;ctx.stroke();
    ctx.strokeStyle="white";ctx.lineWidth=1.5*scale;ctx.stroke();
    frame.style.setProperty("--sensor-ratio",cy/map.height);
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
  function center(){
    const pane=el("scroll"),r=report,rect=map.getBoundingClientRect(),box=pane.getBoundingClientRect();
    pane.scrollTop+=rect.top-box.top+rect.height*(y+.5)*r.edge/r.height-pane.clientHeight/2;
    if(pane.scrollWidth>pane.clientWidth)pane.scrollLeft+=rect.left-box.left+rect.width*(x+.5)*r.edge/r.width-pane.clientWidth/2;
  }
  for(const src of [map,el("thumb")])src.addEventListener("click",e=>{
    if(!report)return;
    const rect=src.getBoundingClientRect(),r=report;
    x=Math.min(r.cols-1,Math.max(0,Math.floor((e.clientX-rect.left)/rect.width*r.width/r.edge)));
    y=Math.min(r.rows-1,Math.max(0,Math.floor((e.clientY-rect.top)/rect.height*r.height/r.edge)));
    paint(); map.focus({preventScroll:true});
  });
  map.addEventListener("keydown",e=>{
    if(!report||!["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"].includes(e.key))return;
    e.preventDefault();e.stopPropagation();
    x=Math.max(0,Math.min(report.cols-1,x+(e.key==="ArrowLeft"?-1:e.key==="ArrowRight"?1:0)));
    y=Math.max(0,Math.min(report.rows-1,y+(e.key==="ArrowUp"?-1:e.key==="ArrowDown"?1:0)));
    paint();center();
  });
  field.onchange=()=>{if(report)paint();};
  zoom.onchange=()=>{if(report){paint();center();}};
  panel.addEventListener("close",()=>{
    if(panel.open)return;
    ticket++;report=null;el("thumb").removeAttribute("src");
  });
  window.addEventListener("resize",()=>{if(report&&panel.open){paint();center();}});
  async function show(url,filename,image){
    const owner=current?.id,opened=taskTicket;
    const same=()=>opened===taskTicket&&owner===current?.id&&
      url.startsWith("tasks/"+owner+"/production/"+$("prod-runs").value+"/");
    if(!owner||!same())return;
    const id=++ticket;
    report=null;el("content").hidden=true;el("status").textContent="正在核对原像质量图…";
    el("thumb").removeAttribute("src");
    el("title").textContent="原像质量图 · "+filename;
    panel.showModal();
    try {
      const r=await api(url);
      if(id!==ticket||!panel.open)return;
      if(!same()){panel.close();return;}
      validate(r);
      report=r;x=Math.floor(r.width/(2*r.edge));y=Math.floor(r.height/(2*r.edge));zoom.value="1";
      field.replaceChildren(...["missing",...r.fields].filter(name).map(f=>new Option(name(f),f)));
      const texture=r.fields.indexOf("texture");
      field.value=texture>=0&&r.cells.some(row=>row[texture]!=null)?"texture":"missing";
      el("status").textContent=(({nac:"LROC NAC",shadowcam:"ShadowCam"})[r.sensor]||"仪器未记录")+" · "+count(r.width)+" × "+count(r.height)+
        " 像元 · 每格 "+r.edge+" × "+r.edge+" 像元，边缘按实际尺寸计算";
      el("photo").hidden=!image?.src;
      if(image?.src)el("thumb").src=image.src;
      el("content").hidden=false;
      paint();el("scroll").scrollTop=0;el("scroll").scrollLeft=0;
    } catch(err){
      if(ticket!==id||!panel.open)return;
      if(!same()){panel.close();return;}
      report=null;el("content").hidden=true;el("status").textContent="质量图加载失败。"+err.message;
    }
  }
  window.sensorUI={show};
})();
