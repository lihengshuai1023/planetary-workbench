"use strict";
// Keep measurements on the native grid. Only the scene is simplified, lit
// and vertically exaggerated. The same triangles are used for either renderer.
(() => {
  const clamp=(a,b,c)=>Math.max(b,Math.min(c,a));
  const decode=(s,Type)=>{
    const b=atob(s),p=new Uint8Array(b.length);
    for(let i=0;i<b.length;i++)p[i]=b.charCodeAt(i);
    return new Type(p.buffer);
  };
  function accelerate(canvas){
    const gl=canvas.getContext("webgl2",{alpha:false,antialias:true});
    if(!gl)return null;
    const prog=gl.createProgram();
    for(const [kind,source] of [
      [gl.VERTEX_SHADER,`#version 300 es
        layout(location=0) in vec3 vertex;
        layout(location=1) in vec3 rgb;
        out vec3 c;
        void main(){gl_Position=vec4(vertex,1.);c=rgb;}`],
      [gl.FRAGMENT_SHADER,`#version 300 es
        precision highp float;
        in vec3 c;
        out vec4 color;
        void main(){color=vec4(c,1.);}`]
    ]){
      const shader=gl.createShader(kind);
      gl.shaderSource(shader,source);gl.compileShader(shader);
      gl.attachShader(prog,shader);gl.deleteShader(shader);
    }
    gl.linkProgram(prog);
    if(!gl.getProgramParameter(prog,gl.LINK_STATUS)){
      gl.deleteProgram(prog);throw Error("三维加速不可用");
    }
    gl.useProgram(prog);
    const buffer=gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
    for(let i=0;i<2;i++){
      gl.enableVertexAttribArray(i);gl.vertexAttribPointer(i,3,gl.FLOAT,false,24,i*12);
    }
    gl.enable(gl.DEPTH_TEST);
    gl.clearColor(16/255,22/255,30/255,1);
    let batch;
    return {
      close(){gl.deleteBuffer(buffer);gl.deleteProgram(prog);},
      draw(view,faces,colors,W,H,zMax){
        if(!batch||batch.length!==faces.length*6)batch=new Float32Array(faces.length*6);
        for(let i=0;i<faces.length;i++){
          const k=faces[i]*3,b=i*6,c=i-i%3;
          batch[b]=view[k]*2/W-1;batch[b+1]=1-view[k+1]*2/H;batch[b+2]=-view[k+2]/zMax;
          batch[b+3]=colors[c]/255;batch[b+4]=colors[c+1]/255;batch[b+5]=colors[c+2]/255;
        }
        gl.viewport(0,0,W,H);
        gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
        gl.bufferData(gl.ARRAY_BUFFER,batch,gl.DYNAMIC_DRAW);gl.drawArrays(gl.TRIANGLES,0,faces.length);
      }
    };
  }
  // Local desktop WebKit can disable WebGL. A bounded, exact depth buffer
  // still rejects occluded triangles and leaves gaps transparent.
  function software(canvas){
    const ctx=canvas.getContext("2d");
    let frame,depth;
    return {
      close(){frame=depth=null;},
      draw(view,faces,colors,W,H){
        if(frame?.width!==W||frame?.height!==H){
          frame=ctx.createImageData(W,H);depth=new Float32Array(W*H);
        }
        frame.data.fill(0);depth.fill(-Infinity);
        for(let t=0;t<faces.length;t+=3){
          const a=faces[t]*3,b=faces[t+1]*3,c=faces[t+2]*3;
          const x=view[a],y=view[a+1],dx=view[b]-x,dy=view[b+1]-y,ex=view[c]-x,ey=view[c+1]-y;
          const det=dx*ey-dy*ex;
          if(Math.abs(det)<1e-9)continue;
          const l=Math.max(0,Math.ceil(x+Math.min(0,dx,ex)-.5)),r=Math.min(W-1,Math.floor(x+Math.max(0,dx,ex)-.5));
          const top=Math.max(0,Math.ceil(y+Math.min(0,dy,ey)-.5)),end=Math.min(H-1,Math.floor(y+Math.max(0,dy,ey)-.5));
          const dz=view[b+2]-view[a+2],ez=view[c+2]-view[a+2];
          for(let j=top;j<=end;j++)for(let i=l;i<=r;i++){
            const u=((i+.5-x)*ey-(j+.5-y)*ex)/det;
            const v=(dx*(j+.5-y)-dy*(i+.5-x))/det;
            if(u< -1e-7||v< -1e-7||u+v>1.0000001)continue;
            const at=j*W+i,z=view[a+2]+u*dz+v*ez;
            if(depth[at]>=z)continue;
            depth[at]=z;
            const n=at*4;
            frame.data[n]=colors[t];frame.data[n+1]=colors[t+1];frame.data[n+2]=colors[t+2];frame.data[n+3]=255;
          }
        }
        ctx.putImageData(frame,0,0);
      }
    };
  }

  function interpolate(faces,from,stride,offset,to,outStride,outOffset,x,y,visible){
    let best=-Infinity,result=null;
    for(let j=0;j<faces.length;j+=3){
      const a=faces[j]*stride+offset,b=faces[j+1]*stride+offset,c=faces[j+2]*stride+offset;
      const dx=from[b]-from[a],dy=from[b+1]-from[a+1],ex=from[c]-from[a],ey=from[c+1]-from[a+1];
      const det=dx*ey-dy*ex;
      if(Math.abs(det)<1e-10)continue;
      const u=((x-from[a])*ey-(y-from[a+1])*ex)/det;
      const v=(dx*(y-from[a+1])-dy*(x-from[a]))/det;
      if(u< -1e-6||v< -1e-6||u+v>1.000001)continue;
      const w=1-u-v;
      const depth=visible?from[a+2]*w+from[b+2]*u+from[c+2]*v:0;
      if(depth<best)continue;
      best=depth;
      const i=faces[j]*outStride+outOffset,k=faces[j+1]*outStride+outOffset,m=faces[j+2]*outStride+outOffset;
      result=[to[i]*w+to[k]*u+to[m]*v,to[i+1]*w+to[k+1]*u+to[m+1]*v];
      if(!visible)break;
    }
    return result;
  }

  function scene(data,el,onPoint){
    const stride=9+data.channels.length,fill=data.channels.indexOf("fill"),v=decode(data.vertices,Float32Array);
    const faces=decode(data.indices,Uint32Array),n=data.vertices_n;
    const xyz=new Float32Array(n*3),screen=new Float32Array(n*3),colors=new Uint8ClampedArray(faces.length);
    const [lo,hi]=data.sample_range;
    const root=el("scene"),axis=el("axis"),ctx=axis.getContext("2d");
    let canvas=node("canvas"),hardware,renderer;
    try{hardware=accelerate(canvas);}catch{canvas=node("canvas");}
    renderer=hardware||software(canvas);
    canvas.tabIndex=0;
    canvas.setAttribute("aria-label","三维高程，拖动旋转，按住 Shift 拖动平移，滚轮缩放，点击回查原格");
    root.replaceChildren(canvas);root.dataset.engine=hardware?"WebGL":"本地";
    let yaw=-.37,pitch=.95,scale=1,ox=0,oy=0,amp=1,paint="height";
    let marker=null,value=null,pending,grab=null,ratio=1,closed=false,maxRadius=1,frame;
    const ramp=[[47,74,139],[51,149,177],[125,184,158],[217,198,139],[189,116,69],[154,89,94],[245,237,227]];
    function shade(){
      maxRadius=1;
      for(let i=0;i<n;i++){
        const a=i*stride,h=(v[a+6]-data.center_m)*(amp-1);
        const x=xyz[i*3]=v[a]+v[a+3]*h,y=xyz[i*3+1]=v[a+1]+v[a+4]*h,z=xyz[i*3+2]=v[a+2]+v[a+5]*h;
        maxRadius=Math.max(maxRadius,Math.sqrt(x*x+y*y+z*z));
      }
      for(let j=0;j<faces.length;j+=3){
        const a=3*faces[j],b=3*faces[j+1],c=3*faces[j+2];
        const u=xyz[b]-xyz[a],m=xyz[b+1]-xyz[a+1],p=xyz[b+2]-xyz[a+2];
        const d=xyz[c]-xyz[a],e=xyz[c+1]-xyz[a+1],f=xyz[c+2]-xyz[a+2];
        const nx=m*f-p*e,ny=p*d-u*f,nz=u*e-m*d;
        const diffuse=(-.43*nx+.35*ny+.83*nz)/Math.max(.0000001,Math.sqrt(nx*nx+ny*ny+nz*nz));
        const light=.44+.64*Math.max(0,diffuse);
        const A=stride*faces[j],B=stride*faces[j+1],C=stride*faces[j+2];
        if(paint==="height"){
          const t=clamp(((v[A+6]+v[B+6]+v[C+6])/3-lo)/(hi-lo||1),0,.999999)*6,k=Math.floor(t);
          for(let i=0;i<3;i++)colors[j+i]=(ramp[k][i]*(1-t+k)+ramp[k+1][i]*(t-k))*light;
        }else{
          let rgb=[209,216,226];
          if(paint==="fill"&&fill>=0){
            const a=v[A+9+fill],b=v[B+9+fill],c=v[C+9+fill];
            rgb=a!==b||a!==c?[255,255,255]:a===0?[57,163,193]:a===1?[255,191,79]:a===2?[211,129,249]:a===4?[246,103,62]:[121,127,138];
          }
          for(let i=0;i<3;i++)colors[j+i]=rgb[i]*light;
        }
      }
    }
    function draw(){
      pending=null;
      if(closed||!root.clientWidth||!root.clientHeight)return;
      ratio=Math.min(devicePixelRatio||1,hardware?2:1.35,(hardware?2200:1120)/Math.max(root.clientWidth,root.clientHeight));
      const w=Math.round(root.clientWidth*ratio),h=Math.round(root.clientHeight*ratio);
      if(w!==canvas.width||h!==canvas.height){
        canvas.width=axis.width=w;canvas.height=axis.height=h;
      }
      const ca=Math.cos(yaw),sa=Math.sin(yaw),cp=Math.cos(pitch),sp=Math.sin(pitch);
      let minX=Infinity,minY=Infinity,maxX=-Infinity,maxY=-Infinity;
      for(let i=0;i<xyz.length;i+=3){
        const x=ca*xyz[i]+sa*xyz[i+1],y=-sa*xyz[i]+ca*xyz[i+1],z=xyz[i+2];
        screen[i]=x;screen[i+1]=-sp*y-cp*z;screen[i+2]=sp*z-cp*y;
        minX=Math.min(x,minX);maxX=Math.max(x,maxX);
        minY=Math.min(screen[i+1],minY);maxY=Math.max(screen[i+1],maxY);
      }
      const size=scale*Math.min(w*.91/(maxX-minX||1),h*.77/(maxY-minY||1));
      const cx=(.5+ox)*w-(maxX+minX)*size*.5,cy=(.52+oy)*h-(maxY+minY)*size*.5;
      for(let i=0;i<screen.length;i+=3){
        screen[i]=screen[i]*size+cx;screen[i+1]=screen[i+1]*size+cy;
      }
      renderer.draw(screen,faces,colors,w,h,maxRadius*1.01);
      frame={ca,sa,sp,cp,w,h};
      overlay();
      el("camera").textContent=`${amp}× 高程 · 俯角 ${Math.round(pitch*180/Math.PI)}° · ${Math.round(scale*100)}%`;
      root.dataset.frame=String(Number(root.dataset.frame||0)+1);
    }
    function overlay(){
      if(closed||!frame)return;
      const {ca,sa,sp,w,h}=frame;
      ctx.clearRect(0,0,w,h);ctx.save();ctx.scale(ratio,ratio);
      ctx.font="bold 12px system-ui";ctx.textAlign="center";ctx.lineWidth=2;
      ctx.shadowColor="#111";ctx.shadowBlur=3;
      for(const [x,y,t,color] of [[sa,-ca*sp,"北","#f6bf79"],[ca,sa*sp,"东","#a1d3ff"]]){
        ctx.strokeStyle=ctx.fillStyle=color;ctx.beginPath();ctx.moveTo(40,44);
        ctx.lineTo(40+x*19,44+y*19);ctx.stroke();ctx.fillText(t,40+x*29,48+y*29);
      }
      if(marker){
        const hit=interpolate(faces,v,stride,7,screen,3,0,...marker,false);
        if(hit){
          ctx.beginPath();ctx.arc(hit[0]/ratio,hit[1]/ratio,5,0,2*Math.PI);
          ctx.fillStyle="#ffb421";ctx.fill();ctx.strokeStyle="#fff";ctx.stroke();
          if(value&&value.column===marker[0]&&value.row===marker[1]){
            const label=value.values[0]?.value?.toFixed(2)+" m";
            const width=ctx.measureText(label).width;
            const x=clamp(hit[0]/ratio,width/2+8,w/ratio-width/2-8),y=clamp(hit[1]/ratio-15,21,h/ratio-17);
            ctx.fillStyle="#121a26eb";ctx.fillRect(x-width/2-5,y-12,width+10,17);
            ctx.fillStyle="#fff";ctx.fillText(label,x,y);
          }
        }
      }
      ctx.restore();
    }
    function queue(){if(!closed&&!pending)pending=requestAnimationFrame(draw);}
    function zoom(factor){scale=clamp(scale*factor,.45,15);queue();}
    function reset(){yaw=-.37;pitch=.95;scale=1;ox=oy=0;queue();}
    canvas.onpointerdown=e=>{
      if(e.button!==0)return;
      const {offsetX:x,offsetY:y}=e;
      grab={x,y,yaw,pitch,ox,oy,pan:e.shiftKey,id:e.pointerId,moved:false};
      if(canvas.hasPointerCapture(e.pointerId)||e.isTrusted)canvas.setPointerCapture(e.pointerId);
    };
    canvas.onpointermove=e=>{
      if(!grab||grab.id!==e.pointerId)return;
      const x=e.offsetX-grab.x,y=e.offsetY-grab.y;
      if(!grab.moved&&Math.abs(x)+Math.abs(y)<3)return;
      grab.moved=true;
      if(grab.pan){ox=grab.ox+x/canvas.clientWidth;oy=grab.oy+y/canvas.clientHeight;}
      else{yaw=grab.yaw+x*.009;pitch=clamp(grab.pitch+y*.008,.08,Math.PI/2);}
      queue();
    };
    canvas.onpointerup=e=>{
      if(!grab||grab.id!==e.pointerId)return;
      const pick=!grab.moved;grab=null;
      if(pick&&frame)onPoint(interpolate(faces,screen,3,0,v,stride,7,e.offsetX*ratio,e.offsetY*ratio,true));
    };
    canvas.onlostpointercapture=canvas.onpointercancel=()=>{grab=null;};
    canvas.onwheel=e=>{e.preventDefault();zoom(Math.exp(-.0015*e.deltaY));};
    canvas.onkeydown=e=>{
      switch(e.key){
        case "ArrowRight":yaw+=.1;break;
        case "ArrowLeft":yaw-=.1;break;
        case "ArrowUp":pitch=Math.min(Math.PI/2,pitch+.08);break;
        case "ArrowDown":pitch=Math.max(.08,pitch-.08);break;
        case "+":case "=":zoom(1.2);break;
        case "-":zoom(.8);break;
        case "Home":reset();break;
        default:return;
      }
      e.preventDefault();queue();
    };
    const watch=new ResizeObserver(queue);watch.observe(root);
    shade();queue();
    return {
      angles(){return [yaw,pitch];},
      orient(a){[yaw,pitch]=a;queue();},
      reset,mark(p){marker=p;overlay();},reading(p){value=p;overlay();},
      style(a,c){amp=a;paint=c;shade();queue();},
      close(){
        closed=true;cancelAnimationFrame(pending);watch.disconnect();renderer.close();root.replaceChildren();
        delete root.dataset.engine;delete root.dataset.frame;
      }
    };
  }


  function centreWindow(grid,extent){
    const r=grid.resolution_m,[xmin,ymin,xmax,ymax]=grid.extent;
    const crop=(lo,hi,origin,end)=>{
      if(hi<=origin||lo>=end)return null;
      const first=Math.max(0,Math.floor((lo-origin)/r));
      const last=Math.min(Math.round((end-origin)/r),Math.ceil((hi-origin)/r));
      const count=Math.min(1024,last-first),start=Math.floor((first+last-count)/2);
      return count>=2?[origin+start*r,origin+(start+count)*r]:null;
    };
    const x=crop(extent[0],extent[2],xmin,xmax),y=crop(extent[1],extent[3],ymin,ymax);
    return x&&y?[x[0],y[0],x[1],y[1]]:null;
  }
  function install(s,tools){
    const {el,call,base,valid,notify,fmt,press,sidebar}=tools;
    const tasks={},stage=el("stage");
    let model=null,contour=null,interval=null,shown=false;
    let timer=0,loaded="",pendingWindow="";
    const follow=el("follow-mesh");
    follow.checked=false;
    const has=id=>el(id).getAttribute("aria-pressed")==="true";
    const opened=()=>valid(s)&&s.layer?.type==="elevation"&&shown;
    const range=()=>s.map.getView().calculateExtent(s.map.getSize());
    const normalize=b=>b.map((v,i)=>i<2?Math.max(v,s.grid.extent[i]):Math.min(v,s.grid.extent[i]));
    function layout(show,big=false){
      const map=s.map,view=map?.getView();
      const old=map?.getSize()?.every(v=>v>2)?normalize(range()):null;
      el("surface").hidden=el("view-controls").hidden=!show;
      stage.classList.toggle("dual",show&&!big);
      stage.classList.toggle("wide",show&&big);
      stage.classList.toggle("compact",stage.clientWidth<645);
      el("big").textContent=big?"并排":"展开";
      if(!valid(s)||!map)return;
      map.updateSize();
      if(old&&old[2]>old[0]&&old[3]>old[1]&&!big){
        view.fit(old,{size:map.getSize(),padding:[8,8,8,8]});
      }
    }
    const resize=new ResizeObserver(()=>{
      if(opened()&&stage.classList.contains("dual")){
        stage.classList.toggle("compact",stage.clientWidth<645);
        s.map?.updateSize();
      }
    });
    resize.observe(stage);
    function clearContour(){
      if(contour){s.map?.removeLayer(contour);contour.getSource().clear();contour.dispose();}
      contour=interval=null;
      el("isolines").textContent="";
    }
    function off(id){
      tasks[id]?.abort();tasks[id]=null;
      press(el(id),false);el(id).removeAttribute("aria-busy");
      if(id==="contours")clearContour();
      else{
        clearTimeout(timer);loaded=pendingWindow="";
        if(model||!el("surface").hidden){model?.close();model=null;layout(false);}
        if(s.meshWindow){s.meshWindow=null;if(valid(s))tools.features(s);}
      }
    }
    function reset(){
      shown=false;
      follow.checked=false;
      off("mesh");off("contours");
      el("topography").hidden=true;press(el("terrain"),false);
      el("paint").value="height";el("amplitude").value="1";
    }
    function close(){
      reset();el("terrain").hidden=true;
      if(!valid(s))resize.disconnect();
    }
    function attach(a){
      el("terrain").hidden=a.type!=="elevation";
      const d=Math.max(.01,(s.preset.range[1]-s.preset.range[0])/12);
      const k=10**Math.floor(Math.log10(d));
      el("interval").value=Number((k*[1,2,5,10].find(n=>n*k>=d)).toPrecision(6))||50;
    }
    function mark(last,hover){
      const p=hover||last;
      if(!model)return;
      const g=s.grid,r=g.resolution_m;
      model.mark(p?[Math.floor((p[0]-g.extent[0])/r),Math.floor((g.extent[3]-p[1])/r)]:null);
    }
    function setScene(data){
      const g=s.grid,r=g.resolution_m;
      const angles=follow.checked&&model?.angles();
      model?.close();model=null;
      el("mesh-details").textContent=`${fmt(data.triangles_n)} 个三角面 · ${data.spacing===1?"原格":"简化内区，保留空洞边界"}`;
      el("paint").options[2].disabled=!data.channels.includes("fill");
      if(el("paint").selectedOptions[0]?.disabled)el("paint").value="height";
      if(el("surface").hidden)layout(true);
      model=scene(data,el,pt=>{
        if(!opened())return;
        if(!pt){notify("该处没有可选地形。请点击三维地表，或在二维图上核查缺测。");return;}
        const xy=[g.extent[0]+(Math.round(pt[0])+.5)*r,g.extent[3]-(Math.round(pt[1])+.5)*r];
        if(!ol.extent.containsCoordinate(range(),xy))s.map.getView().setCenter(xy);
        tools.pick(s,xy);
      });
      if(angles)model.orient(angles);
      s.meshWindow=data.window;
      tools.features(s);
      const style=()=>{
        if(!model)return;
        const mode=el("paint").value;
        model.style(+el("amplitude").value,mode);
        el("tints").textContent=mode==="fill"?"青色为纯立体，黄色为局部插值，紫色为 LOLA，橙红为人工采纳，混合边界为白色。":
          mode==="neutral"?"明暗为模拟阴影，仅供判读。":`蓝低褐高 · ${data.sample_range.map(v=>fmt(v,1)).join(" 至 ")} m · 2%–98% 拉伸`;
      };
      el("amplitude").onchange=el("paint").onchange=style;
      style();mark(s.point||s.points.at(-1),s.hover);
      el("reset").onclick=()=>model?.reset();
      el("big").onclick=()=>layout(true,!stage.classList.contains("wide"));
    }
    function isolines(data){
      clearContour();
      const [left,top]=data.window,g=s.grid,r=g.resolution_m;
      interval=data.interval;
      const styles=new Map();
      const vector=new ol.source.Vector({wrapX:false});
      const groups=new Map();
      for(const [z,fill,points] of data.lines){
        const k=z+"-"+fill;
        if(!groups.has(k))groups.set(k,{z,fill,lines:[]});
        groups.get(k).lines.push(points.map(([c,y])=>[g.extent[0]+(c+left+.5)*r,g.extent[3]-(y+top+.5)*r]));
      }
      for(const [key,a] of groups){
        const color=a.fill?"#ff94ef":"#ffedb1",major=Math.round(a.z/interval)%5===0;
        const style=[new ol.style.Style({stroke:new ol.style.Stroke({color:"#151a24a8",width:major?2.65:1.52})}),
          new ol.style.Style({stroke:new ol.style.Stroke({color,width:major?1.42:.81,lineDash:a.fill?[5,3]:undefined}),
            text:ol.style.Text&&major?new ol.style.Text({text:fmt(a.z,2)+" m",placement:"line",repeat:240,
              font:"12px system-ui",fill:new ol.style.Fill({color}),stroke:new ol.style.Stroke({color:"#121a23",width:3})}):undefined})];
        styles.set(key,style);
        vector.addFeature(new ol.Feature({geometry:new ol.geom.MultiLineString(a.lines),key}));
      }
      contour=new ol.layer.Vector({source:vector,zIndex:6,declutter:true,style:f=>styles.get(f.get("key"))});
      s.map.addLayer(contour);
      el("isolines").textContent=`间距 ${fmt(interval)} m · ${fmt(data.lines.length)} 段`+(data.fill?" · 粉虚线涉及补缺或人工采纳":"")+
        (data.lines.length?"":"。请缩小等高距或选择起伏明显的区域。");
    }
    function moved(){
      clearTimeout(timer);
      if(!opened()||!follow.checked||!has("mesh")||stage.classList.contains("wide"))return;
      const bounds=centreWindow(s.grid,range()),key=bounds?.join(",")||"";
      if(tasks.mesh&&pendingWindow===key&&key)return;
      if(tasks.mesh){
        tasks.mesh.abort();tasks.mesh=null;pendingWindow="";
        el("mesh").removeAttribute("aria-busy");
      }
      if(!bounds){
        notify("当前视窗内不足 2 × 2 格，三维未更新。请移入成果范围或缩小地图。",true);
        return;
      }
      if(loaded!==key)timer=setTimeout(()=>{
        if(opened()&&follow.checked&&has("mesh")&&!stage.classList.contains("wide"))load("mesh",bounds);
      },350);
    }
    follow.onchange=()=>{
      clearTimeout(timer);
      if(!opened())return;
      if(follow.checked)load("mesh",range());
      else if(tasks.mesh){
        tasks.mesh.abort();tasks.mesh=null;pendingWindow="";
        el("mesh").removeAttribute("aria-busy");press(el("mesh"),!!model);
        notify("已停止跟随二维视窗。");
      }
    };
    async function load(id,box){
      if(!opened())return;
      if(id==="mesh"){
        clearTimeout(timer);
        if(follow.checked)box=centreWindow(s.grid,box);
        if(!box)return notify("当前视窗内不足 2 × 2 格，三维未更新。请移入成果范围或缩小地图。",true);
        pendingWindow=box.join(",");
      }
      const data={...base(s.book,s.layer,s.band),bounds:normalize(box)};
      // The reader rounds outwards. Keep exact pixel-edge requests inside
      // their cells even at fractional spacing and large projected origins.
      if(id==="mesh"&&follow.checked){
        const eps=s.grid.resolution_m*1e-6;
        data.bounds=data.bounds.map((v,i)=>v+(i<2?eps:-eps));
      }
      if(id==="contours"){
        if(!el("interval").reportValidity()||!el("interval").valueAsNumber)return notify("请输入 0.01 至 10000 米的等高距。",true);
        data.interval=el("interval").valueAsNumber;
      }
      tasks[id]?.abort();
      const task=tasks[id]=new AbortController(),seq=s.seq;
      const fresh=()=>opened()&&seq===s.seq&&tasks[id]===task;
      press(el(id),true);el(id).setAttribute("aria-busy","true");
      notify(id==="mesh"?"检查高程支撑，正在构建局部三维…":"正在从有值像元提取等高线…");
      try{
        const out=await call(s,id,data,s.book,task.signal);
        if(!fresh())return;
        if(id==="mesh"){setScene(out);loaded=pendingWindow;}else isolines(out);
        notify(model?"拖动旋转，按住 Shift 拖动平移，滚轮缩放。点击地表回查原值。夸张只影响显示。":"等高线来自当前窗口，等高距为 "+fmt(data.interval)+" m。");
      }catch(e){
        if(!fresh())return;
        if(id==="mesh"&&model&&follow.checked){
          notify(e.message+"。仍显示上次的三维范围，见二维图上的黄色虚线框。",true);return;
        }
        off(id);notify(e.message,true);
      }finally{
        if(fresh()){tasks[id]=null;el(id).removeAttribute("aria-busy");}
      }
    }
    el("terrain").onclick=()=>{
      if(!valid(s))return;
      if(shown){reset();notify("已关闭地形图层。");return;}
      if(s.comparing)tools.compare(s,false);
      shown=true;press(el("terrain"),true);
      sidebar("right",true);
      el("right").scrollTop=0;el("topography").hidden=false;
      notify("选择等高线或三维查看当前视窗。大图可先在地图上放大目标区。");
    };
    el("interval").onchange=()=>{if(has("contours"))load("contours",range());};
    for(const id of ["mesh","contours"])el(id).onclick=()=>{
      if(!opened())return;
      if(has(id)){off(id);notify("已关闭"+(id==="mesh"?"三维视图。":"等高线。"));}
      else load(id,range());
    };
    el("flat").onclick=()=>off("mesh");
    el("reload-shape").onclick=()=>{
      const selected=["contours","mesh"].filter(has);
      if(!selected.length)return notify("请先选择等高线或三维。");
      const box=range();
      for(const id of selected)load(id,box);
    };
    return {attach,mark,reset,close,moved,reading(p){model?.reading(p);}};
  }
  window.resultTerrain={install,centreWindow};
})();
