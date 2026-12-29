"use strict";
const {test}=require("node:test");
const assert=require("node:assert/strict");
const {readFileSync}=require("node:fs");
const {createHash}=require("node:crypto");
const {join}=require("node:path");
const {Projection,PlanetGlobe,drawSurface,line}=require("../planetary_workbench/web/globe.js");
const mask=require("../planetary_workbench/web/assets/callisto-mask.json");

const view={scene:"globe",mag:1,az:264,tilt:10,proj:"center"};
const flat=proj=>new Projection({...view,scene:"flat",proj},720,360);
function near(actual,expected){
  assert(Math.abs(actual-expected)<1e-5,actual+" ≠ "+expected);
}

test("orthographic picking round trips, culls the far side and excludes the background",()=>{
  for(const tilt of [-90,-45,0,45,90]){
    const geo=new Projection({...view,tilt},500,370);
    assert.equal(geo.project([84,-tilt]),null);
    assert.equal(geo.unproject([0,0]),null);
    for(let x=100;x<400;x+=8)for(let y=36;y<340;y+=15){
      const p=geo.unproject([x,y]);
      if(!p)continue;
      const uv=geo.project(p);
      near(uv[0],x);near(uv[1],y);
    }
  }
});

test("a surface point stays under the cursor or the moving pinch midpoint",()=>{
  for(const tilt of [-63,-27,0,42,75]){
    const v={...view,tilt,az:359};
    const before=new Projection(v,720,360);
    const target=before.unproject([416,156]);
    for(const [x,y] of [[416,156],[422,166]]){
      const next={...v,mag:2};
      new Projection(next,720,360).anchor(next,target,[x,y]);
      const [u,w]=new Projection(next,720,360).project(target);
      near(u,x);near(w,y);
    }
  }
});

test("cylindrical seams, signed box coordinates, and the 60° cap boundary",()=>{
  const seam=flat("seam"),center=flat("center");
  assert.deepEqual(center.project([0,0]),[360,180]);
  assert.deepEqual(seam.project([180,0]),[360,180]);
  const b=seam.rectangle([380,200],[340,160]);
  near(b.west,170);near(b.east,-170);near(b.north,10);near(b.south,-10);
  assert.deepEqual(seam.rectangle([0,0],[740,400]),{west:-180,east:180,north:90,south:-90});
  assert.equal(center.rectangle([0,0],[0,320]),null);
  for(const pole of [-1,1]){
    const geo=flat(pole===1?"north":"south");
    assert.equal(geo.project([0,59*pole]),null);
    assert.equal(geo.unproject([0,180]),null);
    assert.deepEqual(geo.unproject([360,180]),[0,90*pole]);
    for(const lon of [0,90,179,270,355])for(const lat of [60,75,89]){
      const [e,b]=geo.unproject(geo.project([lon,pole*lat]));
      near(e,lon);near(b,lat*pole);
    }
  }
});

test("footprints follow the short path through the date line and break at the limb",()=>{
  let starts=0,last;
  const ctx={moveTo:x=>{starts++;last=x},lineTo:x=>{assert(Math.abs(last-x)<4);last=x}};
  line(ctx,flat("center"),[[178,30],[-178,30]]);
  assert.equal(starts,2);
  starts=0;
  line(ctx,new Projection({...view,az:0,tilt:0},500,370),[[85,0],[180,0],[275,0]]);
  assert.equal(starts,2);
});

test("browse image checksum, native orientation and half-open nodata runs",()=>{
  const img=readFileSync(join(__dirname,"../planetary_workbench/web/assets",mask.image));
  assert.equal(createHash("sha256").update(img).digest("hex"),mask.sha256);
  assert.deepEqual(mask.coordinate_system.longitude_range,[0,360]);
  assert.equal(mask.coordinate_system.longitude_direction,"east");
  assert.equal(mask.width,mask.height*2);
  assert(mask.runs.length>0);
  let last=-1;
  for(const [y,runs] of mask.runs){
    assert(Number.isInteger(y)&&last<y&&y<mask.height);last=y;
    assert.equal(runs.length%2,0);
    for(let i=0;i<runs.length;i++){
      assert(Number.isInteger(runs[i])&&runs[i]>=0&&runs[i]<=mask.width);
      if(i)assert(runs[i]>runs[i-1]);
    }
  }
});

test("the preview renderer uses each body's own zero meridian and preserves missing pixels",()=>{
  const w=8,h=4,pixels=new Uint8ClampedArray(4*w*h);
  for(let i=0;i<w*h;i++)pixels[4*i]=30+i;
  const ctx={
    canvas:{width:w,height:h},
    createImageData:(width,height)=>({width,height,data:new Uint8ClampedArray(width*height*4)}),
    putImageData:f=>{ctx.frame=f.data}
  };
  const v={...view,scene:"flat",proj:"seam",mask:true};
  const tex={w,h,pixels,offset:0,missing:new Uint8Array(w*h)};
  function render(){drawSurface(ctx,tex,new Projection(v,w,h),1,v);return ctx.frame}
  assert.equal(render()[0],30);
  assert.equal(render()[7*4],37);
  tex.missing[0]=1;
  assert.deepEqual([...render().slice(0,4)],[239,189,93,255]);
  v.mask=false;
  assert.deepEqual([...render().slice(0,4)],[17,24,36,255]);
  v.proj="center";
  assert.equal(render()[0],34);
  tex.missing=null;tex.offset=.5;
  assert.equal(render()[0],30);
});

test("tap tolerance, drag, pinch, selection cancellation and marker hits stay distinct",()=>{
  const points=[],boxes=[],changes=[];
  const g=Object.assign(Object.create(PlanetGlobe.prototype),{
    state:{...view},canvas:{clientWidth:720,clientHeight:360,style:{},setPointerCapture(){},
      getBoundingClientRect:()=>({left:0,top:0,width:720,height:360})},
    events:{onPoint:p=>points.push(p),onBox:b=>boxes.push(b),onChange:v=>changes.push(v)},
    hot:[],pointers:new Map(),group:{},hover:{},resize(){}
  });
  const event=(clientX,clientY,pointerId=1,type="pointerup")=>({clientX,clientY,pointerId,type,button:0});
  g.down(event(360,180));g.move(event(363,180));g.up(event(363,180));
  assert.equal(points.length,1);assert.equal(g.state.az,view.az);
  g.down(event(360,180));g.move(event(390,180));g.up(event(390,180));
  assert.equal(changes.length,1);assert(g.state.az<view.az);
  g.down(event(320,180));g.down(event(400,180,2));g.move(event(440,180,2));
  g.up(event(440,180,2));g.up(event(320,180));
  assert.equal(points.length,1);assert.equal(changes.length,2);near(g.state.mag,1.5);
  g.drawBox=true;g.state.scene="flat";g.state.proj="seam";
  g.down(event(340,160));g.move(event(380,200));g.up(event(380,200,1,"pointercancel"));
  assert.equal(boxes.length,0);assert.equal(g.selection,null);
  g.down(event(340,160));g.move(event(380,200));g.up(event(380,200));
  assert.equal(boxes.length,1);near(boxes[0].west,170);near(boxes[0].east,-170);
  g.hot=[{id:"A",x:30,y:10},{id:"B",x:36,y:10,label:[46,18,36]}];
  assert.deepEqual(g.hits([35,12],11),["B","A"]);
  assert.deepEqual(g.hits([47,20],11),["B"]);
});
