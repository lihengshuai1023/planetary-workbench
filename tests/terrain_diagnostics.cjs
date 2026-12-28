// Offline fixture for relative DEM diagnostics and the two map links.
"use strict";
const assert=require("node:assert/strict");
class Element {
  constructor(text=""){this.text=text;this.children=[];}
  append(...items){this.children.push(...items);}
  addEventListener(){}
  get all(){return [this,...this.children.flatMap(c=>c.all)];}
  get content(){return this.all.map(c=>c.text).join(" ");}
}
global.$=()=>new Element();
global.node=(_,text)=>new Element(text);
const viewed=[];
global.window={resultView:{show:(_,key)=>viewed.push(key)}};
require("../planetary_workbench/web/terrain_fusion.js");
const run={snapshot:{groups:[{id:"A",indices:[0,1]}],images:[{product_id:"N1"},{product_id:"N2"}]}};
const step={id:"merged",files:[{role:"difference"},{role:"risks"}]};
const fit={id:"A",status:"horizontal_review",dx_m:8,dy_m:-4,samples:80,anchor:"lola",
  common:{median:0,nmad:2},correction_m:0};
const result={raster:{valid_pixels:8},fusion:{stereo:{area_pixels:10,valid_pixels:8},direct:6,
  fill:{interpolation:0,lola:0},risks:{shared:3},by_sensor:{},conflicts:1,registration:[fit],
  pairs:[{id:"A",number:2,band:1,pixels:6}],histogram:{pairs:[2,8],observations:[2,0,8],disjoint:[2,8]}}};
const report=(invalid=false)=>{
  const root=new Element();
  window.terrainFusionUI.report(root,result,run,step,invalid);
  return root;
};
const body=report();
assert.match(body.content,/第 2 对 · 水平错位/);
assert.match(body.content,/先核对控制点和相机版本/);
assert.match(body.content,/X 8 m，Y -4 m/);
assert.match(body.content,/N1 ＋ N2/);
for(const item of body.all)item.onclick?.();
assert.deepEqual(viewed,["merged/difference","merged/risks"]);
assert.ok(!report(true).all.some(item=>item.onclick));
Object.assign(fit,{status:"reported",horizontal:"flat",dx_m:null,dy_m:null});
assert.doesNotMatch(report().content,/配准复核/);
assert.match(report().content,/平地缺少可估坡度/);
