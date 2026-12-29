"use strict";
// Coordinates entering this view are planetocentric, east-positive degrees.
// The preview texture and selection overlays share a projection. Neither is a DEM.
(() => {
  const rad=Math.PI/180, tau=2*Math.PI, cap=Math.tan(15*rad);
  const clamp=(x,a,b)=>Math.max(a,Math.min(b,x));
  const wrap=x=>((x%360)+360)%360;
  const signed=x=>wrap(x+180)-180;
  const valid=p=>Array.isArray(p)&&p.length>=2&&Number.isFinite(p[0])&&Number.isFinite(p[1])&&Math.abs(p[1])<=90;
  const initial={Moon:{az:0,tilt:0},Callisto:{az:246,tilt:12}};
  const projections={center:"全球 0° 居中",seam:"全球 180° 居中",north:"北极 60°N–90°N",south:"南极 60°S–90°S"};
  function locationText([e,b],lon){
    if(Math.abs(b)>89.999999)return b>0?"北极 90°N":"南极 90°S";
    return Number(wrap(lon==="W"?-e:e).toFixed(3))%360+"°"+lon+"　"+Number(Math.abs(b).toFixed(3))+"°"+(b<0?"S":"N");
  }

  // A single instance describes the canvas in CSS pixels, independent of the
  // reduced resolution used while dragging. Zoom and hit tests use this same frame.
  class Projection {
    constructor(view,w,h){
      this.w=w;this.h=h;this.cx=w/2;this.cy=h/2;
      this.scene=view.scene;this.az=view.az;
      this.sb=Math.sin(view.tilt*rad);this.cb=Math.cos(view.tilt*rad);
      this.pole=view.proj==="north"?1:view.proj==="south"?-1:0;
      this.left=view.proj==="seam"?0:-180;
      this.span=Math.min(w,h*2);
      this.r=view.scene==="flat"?Math.min(w/2-42,h/2-19):Math.min(w*.434,h*.454)*view.mag;
      this.r=Math.max(this.r,1);
    }
    project([e,b]){
      const {cx,cy,r,span,pole}=this;
      if(this.scene==="flat"){
        if(!pole)return [cx+span*(wrap(e-this.left)/360-.5),cy-span*b/360];
        if(pole*b<60-1e-8)return null;
        const d=r*Math.tan((90-pole*b)*rad/2)/cap;
        return [cx+d*Math.sin(e*rad),cy+pole*d*Math.cos(e*rad)];
      }
      const l=(e-this.az)*rad,u=Math.cos(b*rad),v=u*Math.cos(l),t=Math.sin(b*rad);
      if(t*this.sb+v*this.cb < -1e-10)return null;
      return [cx+r*u*Math.sin(l),cy-r*(t*this.cb-v*this.sb)];
    }
    unproject([px,py]){
      const {cx,cy,r,span,pole}=this;
      const x=(px-cx)/r,y=(cy-py)/r;
      if(this.scene==="flat"){
        if(!pole){
          if(Math.abs(px-cx)>span/2||Math.abs(py-cy)>span/4)return null;
          return [wrap(this.left+180+360*(px-cx)/span),360*(cy-py)/span];
        }
        const d=Math.hypot(x,y);
        if(d>1+1e-9)return null;
        return [d?wrap(Math.atan2(x,-pole*y)/rad):0,pole*(90-2*Math.atan(d*cap)/rad)];
      }
      const d=1-x*x-y*y;
      if(d< -1e-9)return null;
      const z=Math.sqrt(Math.max(0,d));
      return [wrap(this.az+Math.atan2(x,z*this.cb-y*this.sb)/rad),Math.asin(clamp(y*this.cb+z*this.sb,-1,1))/rad];
    }
    // Solve for the centre which keeps the old surface point under the new
    // pointer. Near a pole there may be two solutions, so choose the closer one.
    anchor(view,[e,lat],[px,py]){
      const x=(px-this.cx)/this.r,y=(this.cy-py)/this.r;
      const phi=lat*rad,z2=1-x*x-y*y,t2=Math.cos(phi)**2-x*x;
      if(z2<=0||t2< -1e-10)return;
      const a=Math.atan2(y,Math.sqrt(z2)),t=Math.sqrt(Math.max(0,t2));
      const old={az:view.az,tilt:view.tilt};
      let best=Infinity;
      for(const v of [t,-t]){
        const b=signed((Math.atan2(Math.sin(phi),v)-a)/rad);
        if(Math.abs(b)>90.00001)continue;
        const l=wrap(e-Math.atan2(x,v)/rad);
        const score=Math.abs(b-old.tilt)+Math.abs(signed(l-old.az));
        if(score<best){best=score;view.az=l;view.tilt=clamp(b,-90,90)}
      }
    }
    rectangle(a,b){
      const {cx,cy,span,left}=this;
      const x=p=>clamp((p[0]-cx)/span+.5,0,1)*360+left;
      const y=p=>clamp((cy-p[1])/span*360,-90,90);
      const west=Math.min(x(a),x(b)),east=Math.max(x(a),x(b));
      const south=Math.min(y(a),y(b)),north=Math.max(y(a),y(b));
      if(west===east||north===south)return null;
      if(east-west>=360-1e-9)return {west:-180,east:180,south,north};
      return {west:signed(west),east:east===180?180:signed(east),south,north};
    }
  }

  // Moon pixels start at 180°E and Callisto pixels at 0°E. Both images run
  // eastward. Decode once even when several task panels have their own view.
  const textures=new Map();
  function image(body){
    return new Promise((resolve,reject)=>{
      const img=new Image();
      img.onload=()=>resolve(img);img.onerror=reject;
      img.src=body==="Moon"?"/assets/moon-2025-2k.jpg":"/assets/callisto-1440.jpg";
    });
  }
  async function texture(body){
    const lunar=body==="Moon";
    const [img,mask]=await Promise.all([image(body),lunar?null:fetch("/assets/callisto-mask.json").then(r=>r.json())]);
    const w=img.naturalWidth,h=img.naturalHeight;
    if(!w||w!==2*h||w>4096||(!lunar&&(mask.width!==w||mask.height!==h)))throw Error("底图尺寸不一致");
    const c=document.createElement("canvas");c.width=w;c.height=h;
    const ctx=c.getContext("2d");ctx.drawImage(img,0,0);
    const pixels=ctx.getImageData(0,0,w,h).data;
    const missing=mask&&new Uint8Array(w*h);
    if(mask)for(const [y,x] of mask.runs)for(let i=0;i<x.length;i+=2)missing.fill(1,y*w+x[i],y*w+x[i+1]);
    return {w,h,pixels,missing,offset:lunar ? .5:0};
  }
  function load(body){
    if(!textures.has(body))textures.set(body,texture(body).catch(err=>{textures.delete(body);throw err}));
    return textures.get(body);
  }

  // Inverse orthographic / polar projection. The nodata mask is sampled
  // separately so JPEG compression cannot fill gaps or remove dark terrain.
  function drawSurface(ctx,tex,geo,px,view){
    const {w,h,pixels,missing,offset}=tex;
    const {pole,span,sb,cb}=geo;
    const globe=view.scene!=="flat",rect=!globe&&!pole;
    const cx=geo.cx*px,cy=geo.cy*px,R=geo.r*px;
    const rx=rect?span*px/2:R,ry=rect?rx/2:R;
    const x0=Math.max(0,Math.round(cx-rx)),x1=Math.min(ctx.canvas.width,Math.round(cx+rx));
    const y0=Math.max(0,Math.round(cy-ry)),y1=Math.min(ctx.canvas.height,Math.round(cy+ry));
    if(x0>=x1||y0>=y1)return;
    const frame=ctx.createImageData(x1-x0,y1-y0),out=frame.data;
    for(let i=y0;i<y1;i++){
      const y=(cy-i-.5)/ry;
      for(let j=x0;j<x1;j++){
        const x=(j+.5-cx)/rx;
        let lon,lat,light=1,edge=1;
        if(rect){
          lon=(x+1)*.5+geo.left/360;lat=y*.5;
        }else{
          const d=1-y*y-x*x;
          if(d<0)continue;
          edge=Math.min(1,d*R*.7);
          if(globe){
            const z=Math.sqrt(d);
            lat=Math.asin(clamp(y*cb+z*sb,-1,1))/Math.PI;
            lon=geo.az/360+Math.atan2(x,z*cb-y*sb)/tau;
            light=missing ? .53+.66*Math.sqrt(z)+.14*(y-x):.47+.56*Math.sqrt(z)+.105*(y-x);
          }else{
            lat=pole*(.5-2*Math.atan(Math.sqrt(1-d)*cap)/Math.PI);
            lon=Math.atan2(x,-pole*y)/tau;
          }
        }
        const u=((lon+offset+2)*w-.5)%w,v=clamp((.5-lat)*h-.5,0,h-1.001);
        const a=Math.floor(u),b=Math.floor(v),du=u-a,dv=v-b;
        const p=(b*w+a)*4,q=a===w-1?b*w*4:p+4;
        const at=((i-y0)*frame.width+j-x0)*4;
        if(missing&&missing[Math.round(v)*w+Math.round(u)%w]){
          const stripe=view.mask&&((i+j)/px)%10<2;
          out[at]=stripe?239:17;out[at+1]=stripe?189:24;out[at+2]=stripe?93:36;
        }else{
          const n=missing?1:3;
          for(let k=0;k<n;k++){
            const top=pixels[p+k]*(1-du)+pixels[q+k]*du;
            const bottom=pixels[p+4*w+k]*(1-du)+pixels[q+4*w+k]*du;
            out[at+k]=(top*(1-dv)+bottom*dv)*light;
          }
          if(missing)out[at+1]=out[at+2]=out[at];
        }
        out[at+3]=edge*255;
      }
    }
    ctx.putImageData(frame,x0,y0);
    if(!rect){
      ctx.beginPath();ctx.arc(cx,cy,R,0,tau);
      ctx.strokeStyle="rgba(196,213,229,.38)";ctx.lineWidth=.9*px;ctx.stroke();
    }
  }

  // Split at the limb and the active cylindrical seam. Interpolate edges in
  // lon/lat before projection so even a full longitude band follows the sphere.
  function line(ctx,geo,path,unwrap=true){
    let prev=null;
    function vertex(e,b){
      const p=geo.project([e,b]);
      if(p){
        if(prev&&geo.scene==="flat"&&!geo.pole&&Math.abs(p[0]-prev[0])>geo.span/2){
          const dir=p[0]<prev[0]?1:-1,edge=geo.cx+dir*geo.span/2;
          const f=(edge-prev[0])/(p[0]+dir*geo.span-prev[0]||1);
          const y=prev[1]+f*(p[1]-prev[1]);
          ctx.lineTo(edge,y);ctx.moveTo(edge-dir*geo.span,y);
        }
        if(prev)ctx.lineTo(...p);else ctx.moveTo(...p);
      }
      prev=p;
    }
    if(!path.length)return;
    vertex(...path[0]);
    for(let i=1;i<path.length;i++){
      const [e,b]=path[i-1],de=unwrap?signed(path[i][0]-e):path[i][0]-e,db=path[i][1]-b;
      const n=Math.max(1,Math.ceil(Math.max(Math.abs(de),Math.abs(db))));
      for(let j=1;j<=n;j++)vertex(e+de*j/n,b+db*j/n);
    }
  }
  function graticule(ctx,geo,grid,lon){
    const polar=geo.scene==="flat"&&geo.pole;
    if(grid){
      ctx.beginPath();
      for(let e=0;e<360;e+=30)line(ctx,geo,[[e,-90],[e,90]]);
      for(let b=-60;b<=60;b+=30)line(ctx,geo,[[0,b],[360,b]],false);
      if(polar)for(const lat of [70,80])line(ctx,geo,[[0,lat*polar],[360,lat*polar]],false);
      ctx.strokeStyle="rgba(211,233,255,.45)";ctx.lineWidth=.8;ctx.stroke();
    }
    if(polar){
      ctx.fillStyle="#dceaff";ctx.font="12px system-ui";ctx.textAlign="center";
      ctx.fillText("0°",geo.cx,geo.cy+polar*(geo.r+9)+4);
      ctx.fillText("180°",geo.cx,geo.cy-polar*(geo.r+9)+4);
      for(const side of [-1,1])ctx.fillText((side===(lon==="E"?1:-1)?90:270)+"°"+lon,geo.cx+side*(geo.r+22),geo.cy+4);
    }
  }
  function box(ctx,geo,bounds,color){
    if(!bounds)return;
    const {west:w,south:s,north:n,east}=bounds,e=east<w?east+360:east;
    if(!valid([w,s])||!valid([e,n])||e-w>360)return;
    ctx.beginPath();
    if(e-w>=360-1e-8){
      line(ctx,geo,[[w,s],[e,s]],false);line(ctx,geo,[[w,n],[e,n]],false);
    }else line(ctx,geo,[[w,s],[e,s],[e,n],[w,n],[w,s]],false);
    ctx.strokeStyle="#081829";ctx.lineWidth=3;ctx.stroke();
    ctx.strokeStyle=color;ctx.lineWidth=1.7;ctx.stroke();
  }
  function outline(ctx,geo,{geometry,color,fill}){
    if(!geometry)return;
    const {type,coordinates:c}=geometry;
    const paths=type==="LineString"?[c]:type==="MultiPolygon"?c.flat():type==="MultiLineString"||type==="Polygon"?c:[];
    ctx.beginPath();
    for(const path of paths)if(path.every(valid))line(ctx,geo,path);
    // Only fill complete rings. A path cut by the limb or the map seam
    // would otherwise be closed by an artificial straight line.
    if(fill&&geo.scene==="globe"&&paths.every(ring=>ring.every(p=>valid(p)&&geo.project(p)))){
      ctx.fillStyle=fill;ctx.fill("evenodd");
    }
    ctx.strokeStyle=color||"#2ce6ff";ctx.lineWidth=1.6;ctx.stroke();
  }

  /** One independent viewer per panel. set() is silent, view() returns a snapshot.
   * onChange runs after a gesture, wheel step, internal button or explicit center().
   * onPoint uses east longitude 0..360. onBox emits west/east limits in -180..180.
   */
  class PlanetGlobe {
    constructor(host,options={}){
      const body=options.body;
      if(body!=="Moon"&&body!=="Callisto")throw Error("请选择月球或木卫四");
      this.body=body;this.events=options;
      this.state={scene:"globe",...initial[body],mag:1,proj:"center",grid:false,lon:"E",mask:true};
      this.pointers=new Map();this.hot=[];this.markers=[];this.outlines=[];
      this.assets={};this.failed=new Set();this.pending=new Set();
      this.root=document.createElement("div");
      this.root.className="pg-viewer";
      this.root.innerHTML=
        '<canvas tabindex="0"></canvas>'+
        '<span class="pg-help"></span><span class="pg-hover" hidden></span>'+
        '<span class="pg-readout"></span><span class="pg-source"></span><span class="pg-scale"></span>'+
        '<div class="pg-zoom"><button type="button" aria-label="放大球体">＋</button>'+
        '<button type="button" aria-label="缩小球体">−</button><button type="button" aria-label="恢复球体全景">全景</button></div>'+
        '<div class="pg-compare" hidden><div>木卫四的直径约为月球的 1.39 倍</div>'+
        '<span><strong>木卫四</strong>直径 4,821 km</span><span><strong>月球</strong>直径 3,475 km</span></div>'+
        '<div class="pg-group" hidden><span></span><select aria-label="选择附近的中心点"></select><button type="button">收起</button></div>'+
        '<div class="pg-notice" role="status"><span>正在加载本地浏览图</span><button type="button" hidden>重试</button></div>';
      this.canvas=this.root.querySelector("canvas");
      this.ctx=this.canvas.getContext("2d");
      this.base=document.createElement("canvas");
      for(const k of ["help","hover","readout","source","scale","zoom","compare","group","notice"])
        this[k]=this.root.querySelector(".pg-"+k);
      const [plus,minus,reset]=this.zoom.children;
      plus.onclick=()=>this.magnify(this.state.mag*1.3);
      minus.onclick=()=>this.magnify(this.state.mag/1.3);
      reset.onclick=()=>{this.set({...initial[this.body],mag:1});this.commit()};
      this.notice.lastElementChild.onclick=()=>{this.failed.clear();this.resize()};
      this.group.lastElementChild.onclick=()=>{this.group.hidden=true;this.canvas.focus()};
      this.group.children[1].onchange=e=>this.events.onPick?.(e.target.value);
      this.canvas.addEventListener("pointerdown",e=>this.down(e));
      this.canvas.addEventListener("pointermove",e=>this.move(e));
      for(const type of ["pointerup","pointercancel","lostpointercapture"])
        this.canvas.addEventListener(type,e=>this.up(e));
      this.canvas.addEventListener("pointerleave",()=>{this.hover.hidden=true});
      this.canvas.addEventListener("wheel",e=>this.wheel(e),{passive:false});
      this.canvas.addEventListener("keydown",e=>this.key(e));
      host.replaceChildren(this.root);
      this.observer=new ResizeObserver(()=>this.resize());
      this.observer.observe(this.root);
      this.set(options);
    }
    // 高分辨率 SSI 回传窗口可能仅跨几千米。放大的是相机边界，底图仍为浏览图。
    get maxZoom(){return this.body==="Callisto"?600:5}
    view(){return {...this.state}}
    set(update){
      if(this.closed)return;
      const v=this.state,prev=this.view(),mode=this.drawBox;
      if(["globe","flat","size"].includes(update.scene))v.scene=update.scene;
      if(Object.hasOwn(projections,update.proj))v.proj=update.proj;
      if(["E","W"].includes(update.lon))v.lon=update.lon;
      if(Number.isFinite(update.az))v.az=wrap(update.az);
      if(Number.isFinite(update.tilt))v.tilt=clamp(update.tilt,-90,90);
      if(Number.isFinite(update.mag))v.mag=clamp(update.mag,.7,this.maxZoom);
      for(const key of ["grid","mask"])if(typeof update[key]==="boolean")v[key]=update[key];
      if("drawBox" in update)this.drawBox=!!update.drawBox;
      if("bounds" in update)this.bounds=update.bounds;
      if("point" in update)this.point=valid(update.point)?update.point:null;
      if("outlines" in update)this.outlines=update.outlines||[];
      if("markers" in update){
        this.markers=(update.markers||[]).filter(m=>valid(m.xy)).sort((a,b)=>Number(!!a.active)-Number(!!b.active));
        if(!this.group.hidden){
          const select=this.group.children[1],active=this.markers.find(m=>m.active);
          if(!active||![...select.options].some(o=>o.value===active.id)
              ||[...select.options].some(o=>!this.markers.some(m=>m.id===o.value)))this.group.hidden=true;
          else select.value=active.id;
        }
      }
      if(mode!==this.drawBox||prev.scene!==v.scene||prev.proj!==v.proj){
        this.cancel();this.group.hidden=true;
      }
      const globe=v.scene==="globe",compare=v.scene==="size",moon=this.body==="Moon";
      this.root.dataset.scene=v.scene;
      this.root.classList.toggle("pg-box-mode",this.boxMode());
      this.canvas.tabIndex=compare?-1:0;
      this.canvas.setAttribute("aria-label",compare?"木卫四和月球按平均直径同比例显示":
        (moon?"月球":"木卫四")+(globe?"球体，拖动或方向键旋转，滚轮缩放":"二维图，"+projections[v.proj]));
      if(!this.pointers.size)this.canvas.style.cursor="";
      this.compare.hidden=!compare;
      this.help.hidden=this.readout.hidden=this.source.hidden=compare;
      this.scale.hidden=this.zoom.hidden=!globe;
      this.help.textContent=this.boxMode()?"拖动框选区域":globe?(moon?"拖动旋转　单击标记":"拖动旋转　点击中心点"):projections[v.proj];
      this.source.textContent=globe?"参考球贴图，未加载 DEM":moon?"NASA SVS":"USGS　Voyager / Galileo";
      this.hover.hidden=true;
      this.resize();
    }
    boxMode(){
      const v=this.state;
      return !!this.drawBox&&v.scene==="flat"&&(v.proj==="center"||v.proj==="seam");
    }
    center(point,notify=true){
      if(!valid(point)||this.closed)return;
      const [az,tilt]=point;
      if(this.state.scene==="flat"){
        const proj=Math.abs(tilt)>73?(tilt>0?"north":"south"):Math.abs(wrap(az)-180)<20?"seam":"center";
        this.set({proj,az,tilt});
      }else this.set({az,tilt,scene:"globe"});
      if(notify)this.commit();
    }
    commit(){
      clearTimeout(this.idle);
      this.resize();
      this.events.onChange?.(this.view());
    }
    resize(fast=false){
      if(this.closed)return;
      this.fast=fast;
      if(!this.frame)this.frame=requestAnimationFrame(()=>{this.frame=0;this.paint()});
    }
    cancel(){
      this.pointers.clear();this.tap=this.pinch=this.selection=null;
      this.hot=[];this.hover.hidden=true;this.canvas.style.cursor="";
      clearTimeout(this.idle);
    }
    destroy(){
      this.closed=true;
      this.cancel();this.observer.disconnect();cancelAnimationFrame(this.frame);
      this.root.remove();this.assets={};this.base.width=this.canvas.width=0;
    }
    projection(){return new Projection(this.state,this.canvas.clientWidth,this.canvas.clientHeight)}
    ensure(body){
      if(this.assets[body]||this.pending.has(body)||this.failed.has(body))return;
      this.pending.add(body);
      load(body).then(texture=>{
        if(!this.closed)this.assets[body]=texture;
      },()=>{
        this.failed.add(body);
        if(!this.closed&&(this.state.scene==="size"||this.body===body))
          this.events.onError?.((body==="Moon"?"月球":"木卫四")+"本地浏览图无法加载，请检查安装文件。");
      }).finally(()=>{this.pending.delete(body);this.resize()});
    }
    paint(){
      const geo=this.projection(),v=this.state,{w,h}=geo,compare=v.scene==="size";
      if(this.closed||!w||!h)return;
      const required=compare?["Callisto","Moon"]:[this.body];
      for(const b of required)this.ensure(b);
      const failure=required.some(b=>this.failed.has(b));
      this.notice.hidden=required.every(b=>this.assets[b]);
      if(!this.notice.hidden){
        this.notice.firstElementChild.textContent=failure?"无法读取本地浏览图。请检查安装文件。":"正在加载本地浏览图";
        this.notice.lastElementChild.hidden=!failure;
        this.events.onStatus?.({...v,loading:!failure,off:false,centered:false});
        return;
      }
      // Bound pixel count in software WebKit even on tall, high-DPI displays.
      const px=Math.min(this.fast?1:Math.min(window.devicePixelRatio||1,1.8),(this.fast?460:1420)/Math.max(w,h));
      const width=Math.max(1,Math.round(w*px)),height=Math.max(1,Math.round(h*px));
      const key=[v.scene,v.az,v.tilt,v.mag,v.proj,v.mask,w,h,px].join("/");
      if(this.baseKey!==key){
        this.base.width=width;this.base.height=height;
        const ctx=this.base.getContext("2d");
        if(compare){
          // Physical mean radii, independent of the legacy map's reference sphere.
          const radius=Math.max(1,Math.min(w*.229,h*.33,h*.48-48));
          for(const b of required){
            const lunar=b==="Moon";
            const p=new Projection({...(this.body===b?v:initial[b]),scene:"globe",mag:1},w,h);
            p.cx=w*(lunar ? .76:.27);p.cy=h*.48;
            p.r=radius*(lunar?1737.4/2410.3:1);
            drawSurface(ctx,this.assets[b],p,px,{scene:"globe",mask:false});
          }
        }else drawSurface(ctx,this.assets[this.body],geo,px,v);
        this.baseKey=key;
      }
      if(this.canvas.width!==width||this.canvas.height!==height){
        this.canvas.width=width;this.canvas.height=height;
      }
      const ctx=this.ctx;
      ctx.setTransform(1,0,0,1,0,0);ctx.clearRect(0,0,width,height);ctx.drawImage(this.base,0,0);
      ctx.setTransform(px,0,0,px,0,0);
      this.hot=[];
      const point=this.point||this.markers.find(m=>m.active)?.xy;
      const xy=point&&!compare?geo.project(point):null;
      const centered=!!(xy&&v.scene==="globe"&&Math.hypot(xy[0]-geo.cx,xy[1]-geo.cy)<.0001);
      const off=!!(point&&!compare&&(!xy||xy[0]<0||xy[1]<0||xy[0]>w||xy[1]>h));
      if(!compare){
        graticule(ctx,geo,v.grid,v.lon);
        for(const item of this.outlines)outline(ctx,geo,item);
        box(ctx,geo,this.selection||this.bounds,this.selection?"#fff":this.body==="Moon"?"#397af0":"#ffce68");
        if(this.body==="Moon"&&v.scene==="globe"&&!centered){
          const {cx:x,cy:y}=geo;
          ctx.beginPath();
          ctx.moveTo(x-9,y);ctx.lineTo(x+9,y);ctx.moveTo(x,y-9);ctx.lineTo(x,y+9);
          ctx.strokeStyle="#0d1827";ctx.lineWidth=3;ctx.stroke();
          ctx.strokeStyle="#fff";ctx.lineWidth=1;ctx.stroke();
        }
        for(const m of this.markers)this.mark(geo,m);
        if(this.point)this.mark(geo,{xy:this.point,label:"定位点",active:true});
        const [plus,minus,reset]=this.zoom.children;
        plus.disabled=v.mag>=this.maxZoom;minus.disabled=v.mag<=.7;
        reset.disabled=v.mag===1&&v.az===initial[this.body].az&&v.tilt===initial[this.body].tilt;
        this.scale.textContent=v.mag.toFixed(2)+"×";
        this.readout.textContent=v.scene==="globe"?"视心　"+locationText([v.az,v.tilt],v.lon):
          point&&!off?locationText(point,v.lon):off?"选中点在投影外":this.hot.length+" 个中心点";
      }
      this.events.onStatus?.({...v,centered,off,loading:false});
    }
    mark(geo,{id,label,xy,active}){
      const uv=geo.project(xy);if(!uv)return;
      const [x,y]=uv,{w,h}=geo,ctx=this.ctx;
      if(x<0||x>w||y<0||y>h)return;
      ctx.beginPath();ctx.arc(x,y,active?5:label?4:2.8,0,tau);
      ctx.fillStyle=active?"#ffce68":"#92d9ff";ctx.strokeStyle="#101e32";ctx.lineWidth=1.2;ctx.fill();ctx.stroke();
      if(active){ctx.beginPath();ctx.arc(x,y,8,0,tau);ctx.lineWidth=1.6;ctx.strokeStyle="#fff";ctx.stroke()}
      const hit={id,x,y};
      if(id!=null)this.hot.push(hit);
      if(!label)return;
      ctx.font="12px system-ui";ctx.textAlign="left";
      const width=ctx.measureText(label).width+12;
      const lower=label==="Har",left=clamp(x+(lower?-width-9:10),3,w-width-3);
      const top=clamp(y+(lower?9:-29),4,h-23);
      hit.label=[left,top,width];
      ctx.fillStyle="#0d1929ef";ctx.fillRect(left,top,width,20);
      ctx.strokeStyle=active?"#ffce68":"#9ca7bd";ctx.lineWidth=1;ctx.strokeRect(left,top,width,20);
      ctx.fillStyle=active?"#ffce68":"#fff";ctx.fillText(label,left+6,top+14);
    }

    // Buttons and keyboard zoom are centred; wheel and pinch use the old and
    // new pointer centres so zooming doesn't push a chosen feature off screen.
    magnify(k,start,end=start){
      const xy=start&&this.projection().unproject(start);
      this.state.mag=clamp(k,.7,this.maxZoom);
      if(xy)this.projection().anchor(this.state,xy,end);
      this.hover.hidden=true;this.group.hidden=true;
      if(!start){this.commit();return}
      this.resize(true);
      clearTimeout(this.idle);
      if(!this.pointers.size){
        // A task or view switch can happen before the high-resolution repaint.
        this.events.onChange?.(this.view());
        this.idle=setTimeout(()=>this.resize(),160);
      }
    }
    pinchData(){
      const [a,b]=this.pointers.values();
      return {mid:[(a[0]+b[0])/2,(a[1]+b[1])/2],d:Math.hypot(a[0]-b[0],a[1]-b[1])};
    }
    pixel(e){
      const r=this.canvas.getBoundingClientRect();
      return [(e.clientX-r.left)*this.canvas.clientWidth/r.width,(e.clientY-r.top)*this.canvas.clientHeight/r.height];
    }
    hits([x,y],radius){
      const matches=[];
      for(const m of this.hot){
        if(m.label){
          const [l,t,w]=m.label;
          if(x>=l&&x<=l+w&&y>=t&&y<=t+20)return [m.id];
        }
        const d=Math.hypot(x-m.x,y-m.y);
        if(d<=radius)matches.push({id:m.id,d});
      }
      return matches.sort((a,b)=>a.d-b.d).map(m=>m.id);
    }
    pick(ids){
      if(ids.length>1){
        this.group.hidden=false;
        const [count,select]=this.group.children;
        count.textContent="此处有 "+ids.length+" 个中心点";
        select.replaceChildren(...ids.map(k=>new Option(k,k)));
      }
      this.events.onPick?.(ids[0]);
    }
    down(e){
      if(this.state.scene==="size"||e.button!==0||this.pointers.size>=2)return;
      const pt=this.pixel(e);
      if(this.boxMode()&&(this.pointers.size||!this.projection().unproject(pt)))return;
      this.pointers.set(e.pointerId,pt);this.canvas.setPointerCapture(e.pointerId);
      this.tap=this.pointers.size===1?{pt,slop:e.pointerType==="touch"?8:5}:null;
      this.pinch=this.pointers.size===2?this.pinchData():null;
      this.group.hidden=true;this.hover.hidden=true;
    }
    move(e){
      if(this.state.scene==="size")return;
      const pt=this.pixel(e),old=this.pointers.get(e.pointerId),geo=this.projection();
      if(!old){
        if(this.pointers.size||e.pointerType==="touch")return;
        const xy=geo.unproject(pt);
        this.canvas.style.cursor=!this.boxMode()&&this.hits(pt,11).length?"pointer":"";
        this.hover.hidden=!xy;
        if(xy)this.hover.textContent="指针　"+locationText(xy,this.state.lon);
        return;
      }
      this.pointers.set(e.pointerId,pt);
      if(this.boxMode()){
        this.selection=geo.rectangle(this.tap.pt,pt);
        this.resize();return;
      }
      if(this.pointers.size===2){
        const next=this.pinchData();
        if(this.state.scene==="globe"&&this.pinch?.d>2&&next.d>2)
          this.magnify(this.state.mag*next.d/this.pinch.d,this.pinch.mid,next.mid);
        this.pinch=next;return;
      }
      const prev=this.tap?.pt||old,dx=pt[0]-prev[0],dy=pt[1]-prev[1];
      if(this.tap&&Math.hypot(dx,dy)<=this.tap.slop)return;
      this.tap=null;
      if(this.state.scene!=="globe")return;
      this.state.az=wrap(this.state.az-dx/geo.r/rad);
      this.state.tilt=clamp(this.state.tilt+dy/geo.r/rad,-90,90);
      this.canvas.style.cursor="grabbing";this.resize(true);
    }
    up(e){
      if(!this.pointers.delete(e.pointerId))return;
      const pt=this.pixel(e),tap=this.tap;
      this.tap=null;this.pinch=null;
      if(this.pointers.size)return;
      this.canvas.style.cursor="";
      if(this.boxMode()){
        this.selection=null;this.resize();
        if(e.type==="pointerup"&&tap&&Math.abs(tap.pt[0]-pt[0])>=2&&Math.abs(tap.pt[1]-pt[1])>=2){
          const b=this.projection().rectangle(tap.pt,pt);
          if(b)this.events.onBox?.(b);
        }
        return;
      }
      if(tap&&e.type==="pointerup"&&Math.hypot(pt[0]-tap.pt[0],pt[1]-tap.pt[1])<=tap.slop){
        const ids=this.hits(pt,e.pointerType==="touch"?18:11);
        if(ids.length&&this.events.onPick){this.pick(ids);return}
        const xy=this.projection().unproject(pt);
        if(xy)this.events.onPoint?.(xy);
      }else if(this.state.scene==="globe")this.commit();
    }
    wheel(e){
      if(this.state.scene!=="globe"||e.ctrlKey||!e.deltaY||this.pointers.size)return;
      const pt=this.pixel(e);
      if(!this.projection().unproject(pt))return;
      const delta=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?250:1);
      const next=clamp(this.state.mag*Math.exp(-clamp(delta,-180,180)*.002),.7,this.maxZoom);
      if(next===this.state.mag)return;
      e.preventDefault();this.magnify(next,pt);
    }
    key(e){
      if(this.state.scene!=="globe"||e.ctrlKey||e.metaKey||e.altKey)return;
      const dir={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,1],ArrowDown:[0,-1]}[e.key];
      if(!dir&&!["+","=","-","Home","Enter"].includes(e.key))return;
      e.preventDefault();e.stopPropagation();
      const v=this.state;
      if(dir){
        v.az=wrap(v.az+dir[0]*10/v.mag);v.tilt=clamp(v.tilt+dir[1]*10/v.mag,-90,90);
        this.hover.hidden=this.group.hidden=true;this.commit();
      }else if(e.key==="Enter")this.events.onPoint?.([v.az,v.tilt]);
      else if(e.key==="Home")this.zoom.lastElementChild.click();
      else this.magnify(v.mag*(e.key==="-"?1/1.3:1.3));
    }
  }

  if(typeof module!=="undefined"&&module.exports)module.exports={Projection,PlanetGlobe,drawSurface,line};
  else window.PlanetGlobe=PlanetGlobe;
})();
