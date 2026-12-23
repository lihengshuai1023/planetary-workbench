"use strict";
window.resultSources=(()=>{
  let opened=null;
  const sensors={nac:"NAC",shadowcam:"ShadowCam"};
  const value=n=>Number.isFinite(n)?String(+n.toPrecision(7)):"未核实";
  function stop(){
    if(!opened)return;
    const {dialog,controller}=opened;
    opened=null;
    controller?.abort();
    if(dialog.open)dialog.close();
    dialog.remove();
  }
  async function decode(source){
    const bytes=Uint8Array.from(atob(source.png),ch=>ch.charCodeAt(0));
    const image=new Image();
    image.alt=source.product+" 原始正射窗口";
    const url=URL.createObjectURL(new Blob([bytes],{type:"image/png"}));
    try{image.src=url;await image.decode();return image;}
    finally{URL.revokeObjectURL(url);}
  }
  function lossMap(side,codes){
    const layer=node("canvas");
    layer.width=layer.height=side;
    const ctx=layer.getContext("2d"),rgba=ctx.createImageData(side,side);
    for(let i=0;i<codes.length;i++)if((codes[i]&6)===4){
      rgba.data[4*i]=255;rgba.data[4*i+1]=57;rgba.data[4*i+2]=77;rgba.data[4*i+3]=175;
    }
    ctx.putImageData(rgba,0,0);
    return layer;
  }
  function center(canvas,box){
    const ctx=canvas.getContext("2d");
    const axis=canvas.width/2,gap=Math.max(2,Math.round(canvas.width/48));
    ctx.imageSmoothingEnabled=false;
    ctx.clearRect(0,0,canvas.width,canvas.height);
    for(const [index,image] of box.images.entries()){
      ctx.save();
      if(index){
        const edge=Math.round(canvas.width*box.percent/100);
        ctx.clearRect(edge,0,canvas.width-edge,canvas.height);
        ctx.beginPath();ctx.rect(edge,0,canvas.width-edge,canvas.height);ctx.clip();
      }
      ctx.drawImage(image,0,0);
      ctx.restore();
    }
    if(box.loss&&box.rect){
      ctx.drawImage(box.loss,...box.rect,...box.rect);
    }
    if(box.images.length===2){
      ctx.fillStyle="#fff";
      ctx.fillRect(Math.round(canvas.width*box.percent/100),0,1,canvas.height);
    }
    if(box.mark){
      ctx.strokeStyle="#ffab36";ctx.lineWidth=1;
      ctx.beginPath();
      for(const sign of [-1,1]){
        ctx.moveTo(axis,axis+sign*gap);ctx.lineTo(axis,axis+sign*gap*3);
        ctx.moveTo(axis+sign*gap,axis);ctx.lineTo(axis+sign*gap*3,axis);
      }
      ctx.stroke();
    }
    if(box.rect){
      const [x,y,w,h]=box.rect;
      ctx.strokeStyle="#162030";ctx.lineWidth=2;
      ctx.strokeRect(x,y,w,h);
      ctx.strokeStyle="#ffdc5e";ctx.lineWidth=1;
      ctx.strokeRect(x,y,w,h);
    }
  }
  // Coordinates in the two chips are native grid cells. The padded part
  // outside a raster cannot belong to a rework window.
  function rectangle(s,data,from,to){
    const radius=(data.side-1)/2,ox=data.column-radius,oy=data.row-radius;
    const l=Math.max(-ox,Math.min(from[0],to[0])),r=Math.min(s.grid.width-ox-1,Math.max(from[0],to[0]));
    const t=Math.max(-oy,Math.min(from[1],to[1])),b=Math.min(s.grid.height-oy-1,Math.max(from[1],to[1]));
    return r<l||b<t?null:{chip:[l,t,r-l+1,b-t+1],win:[ox+l,oy+t,r-l+1,b-t+1]};
  }
  function supportIn(data,[x,y,w,h]){
    let primary=0,alternate=0,displayed=0,loss=0;
    for(let j=y;j<y+h;j++)for(let i=x;i<x+w;i++){
      const v=data.codes[j*data.side+i];
      if(v&1)primary++;
      if(v&2)alternate++;
      if(v&4)displayed++;
      if((v&6)===4)loss++;
    }
    return {primary,alternate,displayed,loss};
  }
  // Largest all-valid alternate rectangle inside the user's selection.
  // If the compared point is in their box, it must remain in the result.
  function contained(data,[x,y,w,h]){
    const heights=new Uint16Array(w+1);
    const mid=(data.side-1)/2,anchor=mid>=x&&mid<x+w&&mid>=y&&mid<y+h;
    let best=0,rect=null;
    for(let j=y;j<y+h;j++){
      const stack=[];
      for(let i=0;i<=w;i++){
        heights[i]=i<w&&(data.codes[j*data.side+x+i]&2)?heights[i]+1:0;
        while(stack.length&&heights[stack.at(-1)]>heights[i]){
          const height=heights[stack.pop()],left=x+(stack.length?stack.at(-1)+1:0);
          const right=x+i-1,top=j-height+1;
          if(anchor&&(left>mid||right<mid||top>mid||j<mid))continue;
          const area=height*(right-left+1);
          if(area>best){best=area;rect=[[left,top],[right,j]];}
        }
        stack.push(i);
      }
    }
    return rect;
  }
  function bindDraw(canvas,select){
    let down=null;
    const at=e=>{
      const bounds=canvas.getBoundingClientRect();
      const index=v=>Math.min(canvas.width-1,Math.max(0,Math.floor(v*canvas.width)));
      return [index((e.clientX-bounds.left)/bounds.width),index((e.clientY-bounds.top)/bounds.height)];
    };
    canvas.onpointerdown=e=>{
      if(!e.isPrimary||e.button!==0||down)return;
      e.preventDefault();
      down={id:e.pointerId,point:at(e)};
      if(e.isTrusted)canvas.setPointerCapture?.(e.pointerId);
      select(down.point,down.point,false);
    };
    canvas.onpointermove=e=>{
      if(down?.id===e.pointerId)select(down.point,at(e),false);
    };
    canvas.onpointerup=e=>{
      if(down?.id!==e.pointerId)return;
      select(down.point,at(e),true);
      down=null;
    };
    canvas.onlostpointercapture=canvas.onpointercancel=()=>{
      if(down){down=null;select(null);}
    };
  }
  function show(s,call,req){
    stop();
    const dialog=node("dialog"),title=node("h2","同位置正射对照"),close=node("button","关闭");
    dialog.id="rv-sources";title.id="rv-sources-title";
    dialog.setAttribute("aria-labelledby",title.id);
    close.onclick=stop;
    const header=node("div",undefined,"rv-source-tools"),controls=node("div",undefined,"rv-source-tools");
    header.append(title,close);
    const size=node("select"),mode=node("select"),marker=node("label","中心标记","check"),tick=node("input");
    tick.type="checkbox";tick.checked=true;marker.prepend(tick);
    size.setAttribute("aria-label","原图窗口边长");mode.setAttribute("aria-label","对照方式");
    for(const n of [32,64,128])size.add(new Option((n*2+1)+" 像素",n,n===64,n===64));
    mode.add(new Option("并排","both"));mode.add(new Option("卷帘","swipe"));
    controls.append(node("span","行 "+req.row+" · 列 "+req.column+"（零基）"),size,mode,marker);
    const main=node("div"),message=node("p","", "muted"),slider=node("input");
    message.setAttribute("role","status");
    slider.type="range";slider.min="0";slider.max="100";slider.value="50";
    slider.setAttribute("aria-label","卷帘位置");slider.hidden=true;
    const tools=node("div",undefined,"rv-source-tools rv-source-edit"),hint=node("span");
    const entire=node("button","选整个窗口"),reset=node("button","清除框选");
    const use=node("button","锁定备选…"),exclude=node("button","排除主景…");
    tools.hidden=!s.editSource;tools.id="rv-source-tools";
    use.id="rv-source-lock";exclude.id="rv-source-exclude";
    hint.id="rv-source-range";hint.setAttribute("role","status");
    use.title="带入局部返工预演，缺少备选影像的位置将留空";
    exclude.title="带入局部返工预演，排除当前主景后重新选择";
    const crop=node("button","缩到备选有值区"),risk=node("div"),warning=node("span"),shade=node("input");
    const mask=node("label","标红缺测位置","check");
    shade.type="checkbox";shade.checked=true;shade.id="rv-source-mark-loss";
    mask.prepend(shade);risk.append(warning,mask);shade.onchange=draw;
    crop.id="rv-source-crop";risk.id="rv-source-risk";risk.setAttribute("role","status");
    crop.title="在框内选取备选景原正射连续有值的最大矩形，原框包含对照点时保留该点";
    tools.append(hint,entire,reset,crop,exclude,use,risk);
    dialog.append(header,controls,message,main,slider,tools,node("p",
      "两景分别按窗口原值拉伸。透明处为缺测或研究区外。有值不保证适合换景，锁定备选的缺测处会留空。框选和预演不会改变原成果。","muted"));
    document.body.append(dialog);
    const current=opened={dialog};
    dialog.addEventListener("close",()=>{if(opened===current)stop();});
    dialog.showModal();
    let data=null,images=[],scope=null,restore=null;
    const query=s.query;
    function draw(){
      const swipe=mode.value==="swipe";
      [...main.querySelectorAll("canvas")].forEach((canvas,i)=>
        center(canvas,{images:swipe?images:[images[i]],percent:+slider.value,mark:tick.checked,rect:scope?.chip,
          loss:shade.checked&&scope?.counts?.loss?data.loss:null}));
    }
    function select(from,to,done=true,prior=null){
      restore=prior;
      crop.textContent=restore?"恢复原框":"缩到备选有值区";
      risk.hidden=crop.hidden=true;
      scope=data&&from?rectangle(s,data,from,to):null;
      reset.disabled=!scope;
      entire.disabled=!data;
      use.disabled=exclude.disabled=true;
      hint.textContent=from&&!scope?"框选范围在图幅外":"在图中拖动框选，预演后再确认运行。";
      if(scope){
        const [,,w,h]=scope.win;
        hint.textContent=w+" × "+h+" 格";
        if(done){
          scope.counts=supportIn(data,scope.chip);
          const {primary:a,alternate:b,displayed,loss}=scope.counts;
          hint.textContent+=" · 原正射有值　主景 "+a+"　备选 "+b+" / "+w*h;
          use.disabled=!b;exclude.disabled=!a;
          crop.hidden=!restore&&(!b||b===w*h);
          if(loss){
            warning.textContent="框内原成果有值 "+displayed+" 格。锁定备选将至少丢失 "+loss+" 格，这些位置缺少备选原值。";
            risk.hidden=false;
          }
        }
      }
      draw();
    }
    function edit(action){
      if(!scope||!data||opened!==current||!s.editSource)return;
      const result=s.editSource(req,data,query,action,scope.win,scope.counts);
      if(result){hint.textContent=result;return;}
      stop();
    }
    entire.onclick=()=>{if(data)select([0,0],[data.side-1,data.side-1]);};
    reset.onclick=()=>select(null);
    crop.onclick=()=>{
      if(!scope||!data)return;
      if(restore){select(...restore);return;}
      const box=contained(data,scope.chip);
      if(!box)return;
      const [x,y,w,h]=scope.chip;
      select(...box,true,[[x,y],[x+w-1,y+h-1]]);
    };
    use.onclick=()=>edit("lock");exclude.onclick=()=>edit("exclude");
    function render(){
      main.replaceChildren();slider.hidden=true;
      if(!data)return;
      const swipe=mode.value==="swipe";
      const labels=node("div",undefined,"rv-source-grid");
      const pair=node("div",undefined,swipe?"rv-source-swipe":"rv-source-grid");
      for(const [i,a] of data.sources.entries()){
        const label=node("div");
        label.append(node("strong",(i?"备选":"主景")+" · "+sensors[a.sensor]+" · "+a.product),
          node("p","中心原值 "+value(a.value)+(a.unit==="iof"?" I/F":" 辐亮度")),
          node("p","拉伸 "+value(a.stretch[0])+" 至 "+value(a.stretch[1]),"muted"));
        label.title="SHA-256 "+a.sha256;
        labels.append(label);
        if(i&&swipe)continue;
        const canvas=node("canvas");
        canvas.width=canvas.height=data.side;
        canvas.setAttribute("aria-label",swipe?"左侧主景与右侧备选卷帘对照":images[i].alt);
        if(s.editSource)bindDraw(canvas,select);
        pair.append(canvas);
      }
      main.append(labels,pair);
      slider.hidden=!swipe;
      draw();
    }
    async function load(){
      current.controller?.abort();
      const controller=current.controller=new AbortController();
      const ready=()=>opened===current&&dialog.open&&!controller.signal.aborted;
      data=null;images=[];render();select(null);dialog.setAttribute("aria-busy","true");
      message.className="muted";message.textContent="正在核对两景原始正射与主来源编号…";
      try{
        const result=await call(s,"source_pair",{...req,radius:+size.value},s.book,controller.signal);
        if(!ready())return;
        const chips=await Promise.all(result.sources.map(decode));
        if(!ready())return;
        const codes=Uint8Array.from(atob(result.support),ch=>ch.charCodeAt(0));
        if(codes.length!==result.side**2)throw Error("原正射有效范围不完整，请重新打开对照。");
        data={...result,codes,loss:lossMap(result.side,codes)};images=chips;render();select(null);
        message.textContent=result.resolution_m+" m/像元 · 窗口宽 "+value(result.resolution_m*result.side)+" m · 原分辨率取样";
      }catch(e){
        if(ready()){message.textContent=e.message;message.className="error";}
      }finally{if(ready())dialog.setAttribute("aria-busy","false");}
    }
    size.onchange=load;mode.onchange=render;tick.onchange=draw;
    slider.oninput=draw;
    load();
  }
  function panel(s,response,call){
    if(s.layer.kind!=="dom_fusion"||s.comparing)return null;
    const find=role=>response.values.find(v=>v.role===role);
    const review=find("source_review"),primary=find("source");
    if(!primary?.value||review?.value==null)return null;
    const alternative=find("alternative_source"),signal=find("source_signal");
    const card=node("div",undefined,"rv-source-card");
    card.append(node("p","主景 · "+primary.meaning));
    if(alternative?.value)card.append(node("p","异源备选 · "+alternative.meaning));
    if(s.layer.role!=="source_signal")card.append(node("p","主景邻域信号比 · "+value(signal?.value),"muted"));
    if(alternative?.value){
      const button=node("button","对照两景正射","rv-open");
      button.id="rv-source-compare";button.type="button";
      button.onclick=()=>show(s,call,{version:s.book.version,layer:review.id,row:response.row,
        column:response.column,primary:primary.value,alternative:alternative.value});
      card.append(button);
    }
    return card;
  }
  function windowCard(s,tools,win,vertices,step){
    const {book,layer}=s,{call,valid,fmt}=tools,scenes=s.run.snapshot.scenes;
    const panel=node("details",undefined,"rv-pair-review"),list=node("div"),order=node("select");
    const status=node("p"),units=n=>Number.isFinite(n)?fmt(n)+" 格":"未记录";
    panel.id="rv-scene-window";
    panel.append(node("summary","对比选区内影像 · "+scenes.length+" 景"),status,order,list,
      node("p","按原图像元中心统计。锁定时缺少原值、排除时失去唯一来源，都会造成缺测。下列损失是下限，遮挡和质量筛选还可能减少覆盖。","muted"));
    order.setAttribute("aria-label","选区影像排序");
    for(const [k,label] of [["available","原值覆盖多的在前"],["primary","原主景范围大的在前"],
        ["contributing","已参与合成多的在前"],["lock_loss","锁定损失少的在前"],["exclude_loss","排除损失少的在前"]])
      order.add(new Option(label,k));
    let data=null,busy=false;
    const live=()=>valid(s)&&s.book===book&&s.layer===layer&&panel.isConnected;
    function render(){
      if(!live()||!data||!panel.open)return;
      order.hidden=false;
      const {items}=data,k=order.value,direction=k.endsWith("_loss")?1:-1;
      const score=q=>(k==="contributing"?q.weights?.contributing:q[k])??(direction*Infinity);
      const rows=items.map((q,i)=>({q,scene:scenes[i],i})).sort((a,b)=>direction*(score(a.q)-score(b.q))||a.i-b.i);
      status.textContent=(vertices?"手绘区":"框选区")+"内研究区 "+units(items[0].area)+" · 原判读图有值 "+units(items[0].displayed);
      list.replaceChildren();
      for(const {scene,q,i} of rows){
        const row=node("div",undefined,"rv-pair-entry"),w=q.weights;
        row.append(node("strong","第 "+(i+1)+" 景 · "+(sensors[scene.sensor]||"仪器待核")+" · "+scene.product),
          node("p","原值覆盖 "+units(q.available)+" · 主景 "+units(q.primary)),
          node("p",w?"参与合成 "+units(w.contributing)+" · 仅作辅助 "+units(w.secondary)+
            (w.unknown?" · 权重待核 "+units(w.unknown):""):"原版未记录分频带贡献","muted"),
          node("p","锁定至少损失 "+units(q.lock_loss)+" · 排除至少损失 "+units(q.exclude_loss)));
        const selected=step.value===scene.step;
        const choose=node("button",selected?"已选此景":q.available?"选第 "+(i+1)+" 景":"区内无原值");
        choose.type="button";choose.dataset.scene=scene.step;choose.disabled=selected||!q.available;
        choose.setAttribute("aria-pressed",String(selected));
        choose.onclick=()=>{
          if(!live())return;
          step.value=scene.step;step.dispatchEvent(new Event("change",{bubbles:true}));
        };
        row.append(choose);list.append(row);
      }
    }
    async function load(){
      if(!live()||!panel.open||busy)return;
      if(data)return render();
      busy=true;order.hidden=true;status.textContent="核对原正射影像和分频带贡献…";list.replaceChildren();
      try{
        const result=await call(s,"source_window",{version:book.version,layer:layer.id,window:win,...(vertices?{vertices}:{})});
        if(!live())return;
        if(result.items.length!==scenes.length||result.items.some((q,i)=>q.step!==scenes[i].step))
          throw Error("原景顺序与当前版本不一致，请重新打开成果。");
        data=result;render();
      }catch(e){
        if(!live())return;
        status.textContent=e.message;
        const retry=node("button","重新核对");retry.type="button";retry.onclick=load;list.append(retry);
      }finally{busy=false;}
    }
    order.oninput=e=>e.stopPropagation();
    order.onchange=e=>{e.stopPropagation();render();};
    step.addEventListener("change",render);
    panel.ontoggle=load;
    return panel;
  }
  return {panel,stop,rectangle,supportIn,contained,windowCard};
})();
