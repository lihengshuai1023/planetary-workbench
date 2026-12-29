// A rerender must keep source numbering and every local seam edit.
"use strict";
const assert=require("node:assert/strict");
global.window={};
global.$=()=>({addEventListener(){}});
require("../planetary_workbench/web/derived_tools.js");
require("../planetary_workbench/web/dom_fusion.js");
const {restore,orderedItems}=window.domFusionUI;
const first="ortho-1",sid="b".repeat(32),second=sid+":"+first;
const parent={id:"a".repeat(32),hash:"1",snapshot:{steps:[{id:first,index:0}],
  images:[{product_id:"A",sensor:"nac"}]},completed:[{id:first,kind:"ortho",
    result:{raster:{valid_pixels:10},unit:"iof"}}]};
parent.completed[0].files=[{role:"product",sha256:"ortho"},{role:"support",sha256:"mask"}];
const extra={id:sid,hash:"2",items:[{step:first,report:"current"}]};
const original={action:"lock",step:second,vertices:[[0,0],[0,1],[1,1]]};
const local={action:"exclude",step:first,vertices:[[0,0],[1,0],[1,1]]};
const snapshot={upstream:{id:parent.id,hash:parent.hash,
    files:parent.completed[0].files.map(f=>({id:first+"/"+f.role,sha256:f.sha256}))},
  additional_parents:[{id:sid,hash:"2",reports:{[first]:"current"}}],options:{
  ortho_ids:[second,first],ortho_runs:[{id:sid,hash:extra.hash}],rules:[original]},
  rework:{edits:[local]}};
const saved=JSON.stringify(snapshot);
const {initial,other}=restore(snapshot,parent,[extra]);
assert.deepEqual(initial.rules,[original,local]);
assert.deepEqual(other,[extra]);
assert.equal(JSON.stringify(snapshot),saved);
const available=[first,"ortho-2",second,"ortho-3"].map(id=>({id}));
assert.deepEqual(orderedItems(available,initial.ortho_ids).map(i=>i.id),[second,first,"ortho-2","ortho-3"]);
assert.equal(orderedItems(available,null),available);
assert.throws(()=>restore(snapshot,{...parent,hash:"old"},[extra]),/版本已变化/);
assert.throws(()=>restore(snapshot,{...parent,invalid_steps:{[first]:"bad"}},[extra]),/失效/);
assert.throws(()=>restore(snapshot,parent,[{...extra,items:[]}]),/失效/);
assert.throws(()=>restore(snapshot,parent,[{...extra,hash:"old"}]),/缺失/);
for(const change of [
  p=>p.completed[0].files[0].sha256="replaced",
  p=>p.completed[0].files.pop(),
  (p,e)=>e.items[0].report="replaced",
  (p,e)=>delete e.items[0].report
]){
  const [p,e]=structuredClone([parent,extra]);
  change(p,e);
  assert.throws(()=>restore(snapshot,p,[e]),/来源摘要/,"相同方案但重试已改变实际正射，不能沿用旧规则");
}
assert.deepEqual(restore(snapshot,parent,[{...extra,items:[...extra.items,{step:"ortho-2",report:"added"}]}]).initial.rules,
  [original,local],"未选的其他景重试不影响原组合");
const single={upstream:snapshot.upstream,options:{ortho_ids:[first]}};
assert.deepEqual(restore(single,parent,[]).initial.rules,[]);
const imageScope={output_scope:"images",task_region:null,region:{west:-20,east:30}};
const scene={...parent,snapshot:{...parent.snapshot,...imageScope}};
assert.deepEqual(restore({...single,...imageScope},scene,[]).initial.rules,[]);
for(const mismatch of [{region:imageScope.region},{...imageScope,task_region:{west:-1,east:1}},
  {...imageScope,region:{west:-1,east:1}}]){
  assert.throws(()=>restore({...single,...mismatch},scene,[]),/出图范围/);
}
