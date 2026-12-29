"use strict";
const assert=require("node:assert/strict"),path=require("node:path"),vm=require("node:vm"),fs=require("node:fs");
const win={window:{},$:()=>({before(){}}),document:{createComment(){return {after(){}};}}};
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
const {automatic,networkLinks}=win.window.pairBatchUI;
{
  const {batches,forBatch}=win.window.pairBatchUI;
  const large={...plan,items:plan.items.map(i=>({...i,roles:i.scene==="G"?["桥接"]:[]})),
    groups:[...groups,{key:"D+F",scenes:["D","F"]},{key:"F+E",scenes:["F","E"]}]};
  const parts=batches(large,5,3);
  assert.equal(parts.length,2);
  assert.deepEqual([...parts[0].keys],["A","B","C","D","G"]);
  assert.deepEqual([...parts[1].shared],["D","G"]);
  assert.equal(forBatch(large,parts[0]).backups[0].below,78.5);
  assert.equal(parts[1].groups[0].key,"D+F");
  assert.throws(()=>batches(large,4,3),/超过容量/);
}
const scenes=["M117027072R","M117027073R","M117027074L"];
const saved={options:{mode:"stereo"},pending:[],groups:[{key:"main",scenes:scenes.slice(0,2)}],
  backups:[{primary:"main",scenes:scenes.slice(1),below:71.25}],
  items:scenes.map((scene,id)=>({scene,local:{id:id+1,available:true}}))};
const derived=scenes.map((scene,i)=>({sensor:"nac",group:0,product_id:scene+"E",image_id:30+i})).reverse();
const auto=automatic(saved,derived);
{
  const {readyGroup}=win.window.pairBatchUI;
  const primary=readyGroup({...saved,pending:[scenes[2]]});
  assert.equal(primary.skipped,1);
  assert.deepEqual(primary.group.items.map(i=>i.scene),scenes.slice(0,2));
  assert.equal(primary.group.backups.length,0);
  assert.equal(readyGroup(saved,derived.slice(1)).skipped,1);
  assert.equal(readyGroup(saved,derived).skipped,0);
  const pinned={...saved,items:saved.items.map(i=>({...i,roles:["锚定"]}))};
  assert.equal(readyGroup(pinned,derived.slice(1)).group,undefined);
  assert.equal(readyGroup({...saved,pending:[scenes[0]]}).group,undefined);
  assert.equal(saved.backups.length,1);
}
assert.deepEqual(JSON.parse(JSON.stringify(auto.added)),[
  {left:30,right:31},{left:31,right:32,backup_for:0,backup_below:71.25}]);
assert.deepEqual([...networkLinks(saved,[{id:2},{id:3},{id:1}])],["1-3","1-2"]);
assert.deepEqual([...networkLinks({...saved,pending:[scenes[2]]},[{id:2},{id:3},{id:1}])],["1-3"]);
assert.deepEqual([...networkLinks({...saved,historical:true},[{id:2},{id:1}])],[]);
assert.equal(automatic({...saved,stale:true},derived).added.length,0);
assert.equal(automatic({...saved,pending:[scenes[2]]},derived).added.length,0);
assert.equal(automatic(saved,derived.slice(1)).added.length,0);
assert.equal(automatic(saved,[...derived,{...derived[0],image_id:85}]).added.length,0);
assert.equal(automatic(saved,[{...derived[0],product_id:"M117027074RE"},...derived.slice(1)]).added.length,0);
assert.equal(automatic(saved,[{...derived[0],group:1},...derived.slice(1)]).added.length,0);
{
  const bound=derived.map((c,i)=>({...c,image_id:3-i}));
  assert.equal(automatic(saved,bound).added.length,2);
  // A reused file ID cannot override a different observation, sensor or NAC head.
  for(const change of [{product_id:"M117027074RE"},{sensor:"shadowcam"},{product_id:"M117027072LE"}]){
    const wrong=[bound[0],bound[1],{...bound[2],...change}];
    assert.equal(automatic(saved,wrong).added.length,0);
    assert.equal(importGroups(saved,wrong,[]).added.length,0);
  }
  assert.equal(importGroups({...saved,pending:[scenes[1]]},bound,[]).added.length,0);
  const cameraOnly={scene:"M117027076R",roles:["桥接"],local:{available:true,id:4}};
  assert.equal(automatic({...saved,items:[...saved.items,cameraOnly]},bound).added.length,2);
}
{
  const node=(_tag,text="")=>({text,children:[],append(...items){this.children.push(...items);},
    querySelector(){return null;},replaceChildren(...items){this.children=items;}});
  const root=node();
  win.$=()=>root;win.node=node;
  const focused={id:"retry",status:"pending",number:1,indices:[0,1],sensor:"nac"};
  const run={completed:[],pair_results:[focused],retry_pair:"retry",snapshot:{images:derived,options:{}}};
  win.window.pairBatchUI.results(run,false,()=>{});
  assert.match(root.children[1].text,/继续时只重试第 1 对/);
  run.retry_pair=null;
  win.window.pairBatchUI.results(run,false,()=>{});
  assert.doesNotMatch(root.children[1].text,/只重试/);
}
{
  const node=(_tag,text="")=>({textContent:text,value:"",children:[],classList:{toggle(){}},
    append(...items){for(const item of items){item.parentElement=this;this.children.push(item);}},
    get options(){return this.children;},get lastElementChild(){return this.children.at(-1);},
    replaceChildren(){this.children=[];},setAttribute(){},dispatchEvent(){}});
  const root=node(),all=item=>[item,...(item.children||[]).flatMap(all)];
  win.node=node;win.$=key=>key==="prod-pair-batch"?root:node();
  win.current={region:null};win.Event=class{};
  win.window.productionUI={imageScope:()=>true};
  const solution={batch:auto.added,cameras:derived},edit=()=>win.window.pairBatchUI.edit(solution,()=>{},()=>{});
  edit();
  const review=()=>all(root).find(item=>item.id==="prod-pair-review");
  assert(review().disabled);
  assert.match(review().textContent,/需研究区/);
  assert(all(root).some(el=>/原组合.*主对和备用对.*重叠范围/.test(el.textContent)));
  assert(!all(root).find(item=>item.id==="prod-pair-role").disabled);
  win.current.region={};
  edit();
  assert(!review().disabled);
}
{
  const {progress}=win.window.pairBatchUI;
  const p={layout:saved,version:4,stereo:{pending:[scenes[2]]}};
  assert.equal(progress(p,[])[0].missingSpare,1);
  const primary={scenes:[...saved.groups[0].scenes].reverse(),id:"one",status:"succeeded"};
  const b={...saved.backups[0],primary:primary.scenes,id:"two",status:"succeeded"};
  const run={id:"r",current:true,status:"succeeded",group:{counts:{succeeded:2},selected_version:4,members:[primary,b]}};
  const old={...run,id:"previous"};
  const merge={id:"merge",status:"succeeded",current:true,adopted:[["previous","one"],["r","two"]]};
  const g=progress(p,[merge,run,old]);
  assert.equal(g.length,1);assert.equal(g[0].attempts,2);assert.equal(g[0].status,"partial");
  assert.equal(g[0].differentBackups,false);
  merge.adopted.push(["r","one"]);
  assert.equal(progress(p,[merge,run])[0].status,"merged");
  assert.equal(progress(p,[{...merge,status:"failed"},run])[0].status,"done");
  assert.equal(progress({...p,blocks:[4]},[run])[0].status,"waiting");
  assert.equal(progress({...p,version:5},[run])[0].status,"waiting");
  assert.equal(progress({...p,stale:true},[run]).length,0);
  assert.ok(progress(p,[{...run,group:{...run.group,members:[primary]}}])[0].differentBackups);
}
console.log("主备映射、共享输入、缺片、重算与部分合并等校验通过");
