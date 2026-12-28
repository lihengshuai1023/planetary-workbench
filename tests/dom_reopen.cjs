// A rerender must keep source numbering and every local seam edit.
"use strict";
const assert=require("node:assert/strict");
global.window={derivedTools:{}};
require("../planetary_workbench/web/dom_fusion.js");
const {restore,orderedItems}=window.domFusionUI;
const first="ortho-1",sid="b".repeat(32),second=sid+":"+first;
const parent={id:"a".repeat(32),hash:"1",snapshot:{steps:[{id:first,index:0}],
  images:[{product_id:"A",sensor:"nac"}]},completed:[{id:first,kind:"ortho",
    result:{raster:{valid_pixels:10},unit:"iof"}}]};
const extra={id:sid,hash:"2",items:[{step:first}]};
const original={action:"lock",step:second,vertices:[[0,0],[0,1],[1,1]]};
const local={action:"exclude",step:first,vertices:[[0,0],[1,0],[1,1]]};
const snapshot={upstream:{id:parent.id,hash:parent.hash},options:{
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
const single={upstream:snapshot.upstream,options:{ortho_ids:[first]}};
assert.deepEqual(restore(single,parent,[]).initial.rules,[]);
