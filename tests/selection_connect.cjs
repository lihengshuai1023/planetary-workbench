// A frozen selection can be reopened without silently adding alternatives.
"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
const source=fs.readFileSync(path.join(__dirname,"../planetary_workbench/web/selection.js"),"utf8");
const node=(tag,text="")=>({tag,text,children:[],append(...parts){this.children.push(...parts);},
  get textContent(){return [this.text,...this.children.map(child=>child.textContent)].join(" ");}});
const plan={version:1,items:Array.from("ABCDX",scene=>({scene,local:{available:true,id:scene},roles:[]})),
  groups:[],snapshot:{bridges:{recommended:["X"],source:{counts:[["A","B",9],["B","C",16],["A","C",7]]},
    with_controls:{components:[["A","B","C"],["D"],["X"]],edges:3,articulations:[],weak_edges:[]},
    connection:{before:2,measured:2,pending:2,predicted:{count:1},blocked:[],remaining:0,required_m:50,
      routes:[{kind:"bridge",before:2,after:1,links:[["C","X",null],["D","X",null]],downloads:0}]},
    possibilities:[{scene:"X",links:["A","D"]}]}}};
const handoffs=[];
const ctx=vm.createContext({node,note:text=>node("p",text),section:title=>node("details",title),
  fmt:(n,unit)=>n+unit,busy:false,lock(){},api:async()=>plan,currentScope:()=>true,base:"",saved:plan,
  dlg:{close(){}},feedback:assert.fail,window:{controlUI:{useInputs:(ids,links)=>handoffs.push([...links].sort())}}});
const summary=vm.runInContext("("+source.match(/^  function bridgeSummary\(b\)\{[\s\S]*?^  \}/m)[0]+")",ctx);
const build=vm.runInContext("("+source.match(/^  async function buildNetwork\(keys=null\)\{[\s\S]*?^  \}/m)[0]+")",ctx);
assert.match(summary(plan.snapshot.bridges).textContent,/仍待核验/);
assert.match(summary(plan.snapshot.bridges).textContent,/C — X · 足迹重叠，待匹配/);
{
  const priced=(scene,label_bytes)=>({scene,local:{available:false,label_bytes},size:100+(label_bytes||0)});
  const main={items:[priced("A",7),priced("B",null)],groups:[{}],count:2,downloads:2,bytes:207,pairs:1,
    unknown_sizes:0,reserve_items:{Y:priced("Y",null)}};
  const reserves=new Map([[main,new Map([["BY",{primary:"AB",alt:{scenes:["B","Y"]},below:70}]])]]);
  const sandbox=vm.createContext({size:n=>String(n),reserves,result:{options:{budget:307}}});
  const stats=vm.runInContext("("+source.match(/^  function statsText\(p\)\{[\s\S]*?^  \}/m)[0]+")",sandbox);
  const reserve=vm.runInContext("("+source.match(/^  function reserveSummary\(p\)\{[\s\S]*?^  \}/m)[0]+")",sandbox);
  assert.match(stats(main),/207 · 1 景标签待核/);
  assert.match(stats(reserve(main)),/307 · 2 景标签待核/);
  assert.equal(reserve(main).error,"");
  sandbox.result.options.budget=306;
  assert.match(reserve(main).error,/超出下载预算/);
}
(async()=>{
  await build();
  assert.deepEqual(handoffs[0],["1-2","2-3","3-5","4-5"]);
  await build(["C","D","X"]);
  assert.deepEqual(handoffs[1],["1-3","2-3"]);
  delete plan.snapshot.bridges.connection;
  plan.items.at(-1).roles=["桥接"];
  await build();
  assert.deepEqual(handoffs[2],["1-5","4-5"]);
})().catch(e=>{console.error(e);process.exitCode=1;});
