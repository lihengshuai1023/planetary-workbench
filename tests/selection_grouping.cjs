// Metadata only. The same split group must survive both camera lookups.
"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
const script=name=>fs.readFileSync(path.join(__dirname,"../planetary_workbench/web/"+name+".js"),"utf8");
const ctx=vm.createContext({window:{},$:()=>({before(){}}),document:{createComment(){}}});
vm.runInContext(script("production_pairs"),ctx);
const ui=ctx.window.pairBatchUI;
const item=(scene,role)=>({scene,roles:[role],local:{id:scene,available:true}});
const controls=Array.from({length:61},(_,i)=>item("p"+i,i?"桥接":"锚定"));
const main={groups:[{key:"A+B",scenes:["A","B"]},{key:"C+D",scenes:["C","D"]}],
  items:[...controls,...Array.from("ABCD",s=>item(s,"主覆盖"))],count:65,pairs:2,
  reserve_items:{E:item("E","备用")},downloads:0,bytes:0,unknown_sizes:0};
const entry={primary:"A+B",alt:{scenes:["A","E"]},below:76.5};
ctx.reserves=new Map([[main,new Map([["A+E",entry]])]]);
ctx.result={options:{}};
const summary=vm.runInContext("("+script("selection").match(/^  function reserveSummary\(p\)\{[\s\S]*?^  \}/m)[0]+")",ctx)(main);
assert.equal(summary.error,"");
assert.equal(summary.parts,2);
assert.equal(summary.backups[0].scenes,undefined);
const plan={...main,items:[...main.items,main.reserve_items.E],version:4,pending:[],
  backups:[{primary:"A+B",scenes:["A","E"],below:76.5}]};
const cameras=ui.batches(plan)[0].keys.map((image_id,index)=>({
  image_id,sensor:"nac",group:0,index,product_id:"M"+index+"LE"}));
const btns=new Map();
const node=()=>({children:[],append(...elements){this.children.push(...elements);},setAttribute(){}});
const history={value:"solution-A"},record={cameras,binding:{id:history.value}};
const session={tid:"t",results:true,result:record,table:node};
let called=0,closed=0,requests=0;
Object.assign(ctx,{node,option:node,name:()=>"",btn:(text,fn)=>btns.set(text,fn),current:{id:"t"},
  dialog:{close(){closed++;}},el:key=>{assert.equal(key,"history");return history;},
  live:s=>s===session,api:async path=>{requests++;assert.equal(path,"tasks/t/analysis/smart-plan");return plan;},
  hint:assert.fail,action:(_,fn)=>fn()});
ctx.window.productionUI={useSolution:async(ids,kind,binding,selected,change,version,valid)=>{
  called++;
  assert.equal(binding,record.binding);
  assert.ok(valid());
  assert.equal(version,4);
  assert.equal(kind,"multi");
  assert.equal(ids.length,64);
  const again=ui.automatic(plan,selected);
  assert.equal(again.added.length,2);
  const opts={image_ids:ids};
  ui.read({batch:again.added},opts);
  assert.deepEqual([...opts.image_ids],["A","B","E"]);
  assert.equal(opts.pairs[1].backup_for,0);
  assert.equal(opts.pairs[1].backup_below,76.5);
}};
const downstream=vm.runInContext("("+script("control_bundle").match(/^  function downstream\(s,data\)\{[\s\S]*?^  \}/m)[0]+")",ctx);
downstream(session,record);
(async()=>{
  const send=btns.get("按已保存组片批量生产 DEM");
  // Neither a tab change nor a version change during lookup may apply the old group.
  session.results=false;await send();assert.equal(requests,0);
  session.results=true;
  const old=send();history.value="solution-B";await old;
  assert.equal(requests,1);assert.equal(called,0);assert.equal(closed,0);
  history.value="solution-A";await send();
  assert.equal(requests,2);assert.equal(called,1);assert.equal(closed,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
