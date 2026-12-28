"use strict";
// 仅读取本地 JS，复核同点对照卡片与导出摘要。下载内容保留在内存中。
const assert=require("node:assert/strict");
global.window={};
global.node=(tag,text="")=>({
  tag,text,dataset:{},parts:[],append(...items){this.parts.push(...items);},
  get textContent(){return this.text+this.parts.map(p=>p.textContent).join("");},
  get buttons(){return this.parts.flatMap(p=>p.tag==="button"?[p]:p.buttons);},
  getBoundingClientRect(){return {bottom:0};},querySelector(){return {};}
});
require("../planetary_workbench/web/result_spots.js");
const runs={book:{run:"A"},second:{book:{run:"B"}}};
const stats={rmse:1.5,bias:0,p95:3};
const layer={role:"product",common:6,gained:0,lost:0,neither:0,better:0,worse:0,orbits:2,a:stats,b:stats,
  orbit_better:0,orbit_worse:0,orbit_rmse_a:1.5,orbit_rmse_b:1.5};
const base={purpose:"tune",diameter:0,external:false,layers:[layer,{...layer,role:"stereo"}],cells:[],support:{}};
function display(changes,grid){
  const box=node("section"),saved=[];
  const ui=window.resultSpots.install(runs,{el:node,fmt:String,download:(text,name)=>saved.push({text,name})});
  ui.report(box,{...base,...changes},grid);
  return {box,saved};
}
for(const [changes,label,group] of [
  [{},/同点对照 · 调参组/,"tune"],
  [{comparison_only:false},/同点对照 · 调参组/,"tune"],
  [{comparison_only:true},/仅作高程对照/,"comparison_only"],
  [{purpose:"check"},/已使用的终检组/,"check"],
  [{purpose:"check",external:true},/已使用的终检组/,"check"]
]){
  const {box,saved}=display(changes);
  assert.match(box.textContent,label);
  if(changes.comparison_only){
    assert.doesNotMatch(box.textContent,/调参|终检组/);
    assert.match(box.textContent,/不参与.*拟合/);
    assert.match(box.textContent,/不能.*独立精度/);
  }
  box.buttons.find(b=>b.text==="导出 CSV").onclick();
  assert.equal(saved.length,1);
  assert.equal(saved[0].name,"lunar-height-paired.csv");
  const [head,...rows]=saved[0].text.split("\r\n").map(row=>row.split(","));
  assert.deepEqual(head.slice(0,5),["run_a","run_b","group","footprint_diameter_m","role"]);
  assert.equal(head.length,34);
  assert.equal(head[11],changes.external?"observation_groups":"orbits");
  assert.equal(rows.length,2);
  for(const row of rows){
    assert.equal(row.length,head.length);
    assert.equal(row[2],group);
    assert.equal(row[5],"6");
  }
}
for(const fault of [{comparison_only:1},{comparison_only:true,purpose:"check"},
  {comparison_only:true,external:true},{purpose:undefined}]){
  const {box}=display(fault);
  assert.doesNotMatch(box.textContent,/调参组|已使用的终检组|仅作高程对照/);
  assert.equal(box.buttons.length,0);
}
const mixed=(better,worse,rmse)=>display({layers:[{...layer,better,worse,b:{...stats,rmse}}]}).box.textContent;
assert.match(mixed(4,2,2.4),/改善点更多，RMSE 却升高.*定位变差点/);
assert.match(mixed(1,3,.4),/变差点更多，RMSE 却降低.*定位改善点/);
for(const sample of [mixed(3,3,2),mixed(5,1,1),mixed(1,4,3),mixed(1,2,1.5)])
  assert.doesNotMatch(sample,/RMSE 对大高差/);
const empty=display({comparison_only:true,layers:[{...layer,common:0,orbits:0,gained:6,a:null,b:null}]});
assert.match(empty.box.textContent,/仅作高程对照.*0 个共同光斑/);
assert.doesNotMatch(empty.box.textContent,/RMSE|调参组|终检组/);
const summary=display({comparison_only:true},{area:20850,common:6,gained:0,lost:0,neither:20844});
const extra=summary.box.parts[0].parts.find(p=>p.tag==="details");
assert.match(extra.textContent,/检验格覆盖.*共同有高差 6 格.*都无检验值 20844 格/);
assert.match(extra.textContent,/不能直接判为 DEM 缺口/);
const orbit_rows=[
  {orbit:7475,common:5,bias_a:1,bias_b:-2,rmse_a:2,rmse_b:3},
  {orbit:8170,common:1,bias_a:-5,bias_b:1,rmse_a:5,rmse_b:1}];
const example={...layer,orbit_rows,a:{...stats,rmse:Math.sqrt(7.5)},b:{...stats,rmse:Math.sqrt(46/6)},
  orbit_rmse_a:Math.sqrt(14.5),orbit_rmse_b:Math.sqrt(5)};
const profile=display({layers:[example]}).box.textContent;
assert.match(profile,/按点和按轨等权的 RMSE 变化方向相反/);
assert.match(profile,/5\/6 个共同点.*1 条轨道只有 1 个点/);
assert.match(profile,/轨道 7475 · 5 点.*平均高差 1 → -2 m.*RMSE 2 → 3 m/);
assert.match(profile,/轨道 8170 · 1 点.*RMSE 5 → 1 m/);
const grouped=display({layers:[example],external:true,purpose:"check"}).box.textContent;
assert.match(grouped,/观测组 8170 · 1 点/);
assert.doesNotMatch(grouped,/轨道 8170/);
// The collapsed summary and details use exactly the same validated denominator.
function firstLine(counts,external=false){
  const rows=counts.map((common,i)=>({orbit:i+1,common,bias_a:0,bias_b:0,rmse_a:1.5,rmse_b:1.5}));
  const sample={...layer,orbits:rows.length,common:counts.reduce((a,b)=>a+b,0),orbit_rows:rows};
  return display({layers:[sample],external,purpose:"check"}).box.parts[0].parts[1].textContent;
}
assert.match(firstLine([1,24,2,24]),/51 个共同光斑 · 4 轨（两轨占 48\/51） · 中心取样/);
assert.match(firstLine([5,1]),/2 轨（一轨占 5\/6）/);
assert.match(firstLine([4,4,1,1],true),/4 组（两组占 8\/10）/);
for(const counts of [[3,3],[4,4,1],[4,3,2,1],[5],[...Array(65).fill(1),70]])
  assert.doesNotMatch(firstLine(counts),/占/);
for(const fault of [[],[null,orbit_rows[1]],[orbit_rows[0],orbit_rows[0]],
     [orbit_rows[0],{...orbit_rows[1],common:2}],[orbit_rows[0],{...orbit_rows[1],bias_b:null}]]){
  assert.doesNotMatch(display({layers:[{...example,orbit_rows:fault}]}).box.textContent,/轨道 7475|轨占/);
}
// A shortcut shows both directions even when a cell has one of each.
// Manual comparison keeps its original one-direction behavior.
{
  class Shape { constructor(options){Object.assign(this,options);} }
  class Feature extends Shape { get(name){return this[name];} }
  class Dot extends Shape {}
  class Diamond extends Shape {}
  global.ol={Feature,geom:{Point:Shape},style:{Fill:Shape,Stroke:Shape,Style:Shape,Circle:Dot,RegularShape:Diamond},
    layer:{Vector:Shape},source:{Vector:Shape}};
  let current;
  const elts={method:node("select"),map:node("section"),right:node("aside")};
  const worst={x:5,y:3,a:-1,b:2,delta:1,spot:"left",orbit:45};
  const best={x:3,y:4,a:3,b:1,delta:-2,spot:"right",orbit:54};
  const spots={...base,comparison_only:true,layers:[{...layer,better:1,worse:1}],
    cells:[{worst,best,cell:1,n:2,rmse_a:1,rmse_b:1}]};
  const s={...runs,stats:{spots},tool:"point",map:{
    addLayer(layer){current=layer;},removeLayer(layer){assert.equal(layer,current);current=null;},
    forEachFeatureAtPixel(i,callback,options){
      assert.ok(options.layerFilter(current));
      return callback(current.source.features[i]);
    }
  }};
  const ui=window.resultSpots.install(s,{el:key=>elts[key],fmt:String,
    pick(state,point){state.point=point;},tool(state,mode){state.tool=mode;}});
  for(const direct of [true,false]){
    const box=node("section");
    assert.ok(ui.report(box,spots,null,direct));
    ui.marks(true);
    assert.equal(elts.map.dataset.spots,direct?"2":"1");
    for(const [i,pt] of (direct?[worst,best]:[worst]).entries()){
      assert.ok(current.style(current.source.features[i]).image instanceof (pt===worst?Dot:Diamond));
      assert.equal(ui.click({pixel:i}),true);
      assert.deepEqual(s.point,[pt.x,pt.y]);
      const out={prepend(n){this.value=n.textContent;},scrollIntoView(){}};
      ui.readout(out);
      assert.ok(out.value.includes(pt.spot));
      assert.ok(out.value.includes(pt===worst?"增加 1":"减小 2"));
    }
    ui.reset();
    assert.equal(current,null);
    assert.equal(ui.click({pixel:0}),false);
    assert.equal(elts.map.dataset.spots,undefined);
  }
}
console.log("同点比较用途和摘要 CSV 离线核对通过");
