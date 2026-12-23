"use strict";
const assert=require("node:assert/strict"),path=require("node:path"),vm=require("node:vm"),fs=require("node:fs");
const win={window:{},$:()=>({before(){}}),document:{createComment(){}}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../planetary_workbench/web/production_pairs.js"),"utf8"),win);
const {importGroups,read}=win.window.pairBatchUI;
const cameras=["M11LE","M22RE","M33LE","M44RE","M11RE","M55LE","M66SE"].map((product_id,index)=>({
  product_id,image_id:index+1,group:index===5?"other":"same",sensor:index===6?"shadowcam":"nac"}));
const groups=[{key:"A+B",scenes:["A","B"]}];
const plan={groups,items:cameras.map((cam,i)=>({scene:"ABCDEFG"[i],local:{id:cam.image_id,available:true}})),
  backups:[{primary:"A+B",scenes:["B","C"],below:78.5},{primary:"A+B",scenes:["C","D"],below:0}]};
const existing=[{left:4,right:2},{left:2,right:1}];
const imported=importGroups(plan,cameras,existing);
assert.equal(imported.duplicate,1);assert.equal(imported.backup,2);
assert.equal(imported.reasons.length,0);assert.equal(existing.length,2);
assert.deepEqual(JSON.parse(JSON.stringify(imported.added)),[
  {left:2,right:3,backup_for:1,backup_below:78.5},{left:3,right:4,backup_for:1,backup_below:0}]);
const batch=[...existing,...imported.added];
const again=importGroups(plan,cameras,batch);
assert.equal(again.added.length,0);assert.equal(again.duplicate,3);
const opts={image_ids:[1,2,3,4,5,6,7]};
read({batch},opts);
assert.deepEqual(opts.image_ids,[1,2,3,4]);assert.equal(opts.pairs[2].backup_for,1);
plan.items[0].local.available=false;
const missing=importGroups(plan,cameras,[]);
assert.equal(missing.added.length,0);assert.equal(missing.reasons.length,3);
plan.items[0].local.available=true;
for(const other of ["E","F","G"]){
  const invalid=importGroups({...plan,backups:[{primary:"A+B",scenes:["A",other],below:0}]},cameras,[]);
  assert.equal(invalid.added.length,1);assert.equal(invalid.reasons.length,1);
}
const manual=importGroups(plan,cameras,[{left:2,right:3}]);
assert.equal(manual.backup,1);assert.equal(manual.reasons.length,1);
console.log("主备映射、共景去重、缺输入及不同相机版本等校验通过");
