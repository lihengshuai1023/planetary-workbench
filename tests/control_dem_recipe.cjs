"use strict";
// Four synthetic files. Exercise the control handlers without a server, image IO or a solver.
const assert=require("node:assert/strict");
const noop=()=>{},tick=()=>new Promise(resolve=>setImmediate(resolve)),elements=new Map();
class Element {
  constructor(tag,text=""){
    Object.assign(this,{tag,textContent:text,children:[],dataset:{},files:[],open:false,value:"",
      classList:{add:noop,toggle:noop}});
  }
  set id(id){elements.set(id,this);}
  get parentElement(){return this;}
  get options(){return this.children;}
  get length(){return this.children.length;}
  get childElementCount(){return this.length;}
  append(...nodes){this.children.push(...nodes);}
  prepend(...nodes){this.children.unshift(...nodes);}
  replaceChildren(...nodes){this.children=nodes;this.textContent="";}
  querySelectorAll(q){
    return this.children.flatMap(o=>o instanceof Element?
      [...(q.split(",").includes(o.tag)?[o]:[]),...o.querySelectorAll(q)]:[]);
  }
  querySelector(q){return this.querySelectorAll(q)[0];}
  closest(){return this;}
  reportValidity(){return true;}
  reset(){cn("mode").value="auto";cn("import-file").files=[];}
  showModal(){this.open=true;}
  close(){this.open=false;}
  createTHead(){return this;} createTBody(){return this;} insertRow(){return this;} insertCell(){return this;}
  addEventListener(){} setAttribute(){} remove(){} setCustomValidity(){}
}
global.node=(...args)=>new Element(...args);
global.$=id=>{
  if(!elements.has(id))elements.set(id,node("div"));
  return elements.get(id);
};
const cn=k=>$("cn-"+k);
global.ResizeObserver=class{disconnect(){} observe(){}};
global.requestAnimationFrame=noop;
global.Image=class{};
global.sessionStorage={getItem:noop};
global.fetch=async()=>({ok:false,json:async()=>({error:"offline"})});
global.current={id:"task"};
$("workspace").dataset.view="control-panel";
cn("report").append(node("h2"));
let opening,cancel=false,confirmRelease=false;
global.confirm=()=>confirmRelease;
global.window={
  workbenchView:{show(){if(!cancel)opening=window.controlUI.open();}},
  createGroundCraters:()=>({sync:noop,reset:noop,read:async()=>[]}),jointUI:{showOffer:noop,close:noop},
  measurementUI:{close:noop,changed:()=>false},controlSupport:{close:noop},connectivityUI:{close:noop},cameraReplay:{close:noop}
};
const ids=["a","b","c"],files=ids.map(id=>({id,path:"/"+id+".cub",size:999,mtime_ns:"1800000000000000001"}));
const recipe={files,pairs:[{left:"c",right:"b",method:"asp_bm"},
  {left:"a",right:"b",backup_for:0,backup_below:73}],backup_limits:{min_direct:65}};
const inputs=[...files,{...files[0],id:"d",path:"/d.cub"}].map(f=>({...f,name:f.path.slice(1),eligible:true}));
const history={id:"saved",inputs,status:"succeeded",versions:[{id:"v",summary:{points:20}}]};
let records=[],connected=true,results=[],plans=[];
global.api=async(path,method,body)=>{
  const base="tasks/"+current.id+"/control";
  if(method==="GET"&&path===base)return {prefix:"offline",inputs,runs:records,max_edges:128};
  if(method==="POST"&&path===base+"/plan"){
    plans.push(body);
    const pairs=[[0,1],[0,2],[1,2]].map(([left,right])=>({left,right,planned:true,reason:"manual"}));
    return {reviewed:"checked",schedule:{count:3,total:3,possible:{count:1},unlocated:[],pairs,max_matches:10}};
  }
  if(method==="POST"&&[base,base+"/import"].includes(path)){
    results.push(body);
    return {id:"new",inputs,versions:[],status:"interrupted",dem_pair_count:body.dem_recipe?.pairs.length};
  }
  if(path===base+"/saved/review")return {run_id:"saved",version:"v",images:inputs.slice(0,2),
    points:[],filters:{},pairs:[{left:0,right:1,kept:40,total:40,matches:[]}],
    summary:{kept:40,points:40,measures:80,components:[[0,1]],connected,warnings:[]}};
  throw Error("unexpected "+method+" "+path);
};
require("../planetary_workbench/web/control.js");
const ui=window.controlUI,guide=()=>cn("guide").querySelector("span")?.textContent||"";
const edit=(key,value)=>{const target=cn(key);target.value=value;cn("setup").oninput({target});};
function choose(id,checked){
  const option=cn("choices").querySelectorAll("input").find(v=>v.value===id);
  option.checked=checked;option.onchange();
}
async function preview(){
  const before=plans.length;
  cn("plan").onclick();await tick();assert.equal(plans.length,before+1,cn("message").textContent);
  cn("report").close();return plans.at(-1);
}
async function submit(){
  const before=results.length;
  cn("setup").onsubmit({preventDefault:noop});await tick();
  assert.equal(results.length,before+1,cn("message").textContent);return results.at(-1);
}
(async()=>{
  const mutable=structuredClone(recipe);
  ui.useInputs(ids,["2-3","1-2"],null,mutable);mutable.pairs.pop();await opening;
  assert.match(guide(),/原 DEM 组合 2 对.*3 景.*联合平差/);
  assert.equal(cn("direct").value,"3-2, 1-2");
  assert.equal(plans.length+results.length,0);
  const first=await preview();
  assert.deepEqual(first.dem_recipe,recipe);
  assert.match(cn("report-body").querySelectorAll("p").map(p=>p.textContent).join(" "),/未划研究区.*直接按影像构网/);
  assert.match(cn("report-body").querySelectorAll("p").map(p=>p.textContent).join(" "),/原 DEM 组合 2 对.*直接匹配其中 2 对/);
  assert.match(cn("report-body").querySelectorAll("span").map(p=>p.textContent).join(" "),/DEM 备用 2.*DEM 主对 1/);
  assert.deepEqual(first.connections.links,[[2,1],[0,1]]);
  ui.useInputs(["b","c","a"],["2-3"]);await opening;
  choose("d",true);
  const extra=await preview();
  assert.deepEqual(extra.connections.links,[[1,0],[2,0],[1,2]]);
  assert.deepEqual(extra.ids,["b","c","a","d"]);
  assert.deepEqual(extra.dem_recipe,recipe);
  edit("mode","all");
  const sent=await submit();
  assert.deepEqual(sent.connections,{mode:"all",links:[]});
  assert.deepEqual(sent.dem_recipe,recipe);
  assert.ok(cn("history").options.some(o=>/原 DEM 组合 2 对/.test(o.textContent)));

  // A new explicit recipe also preserves all mode. Later manual edits cannot change the DEM pairs.
  ui.useInputs(ids,[],null,recipe);await opening;
  assert.equal(cn("mode").value,"all");
  assert.equal(cn("direct").value,"3-2, 1-2");
  edit("mode","manual");edit("direct","1-3");
  assert.deepEqual((await preview()).dem_recipe,recipe);
  const manual=await submit();
  assert.equal(manual.reviewed,"checked");
  assert.deepEqual(manual.connections,{mode:"manual",links:[[0,2]]});
  assert.deepEqual(manual.dem_recipe,recipe);

  choose("a",false);assert.ok(cn("start").disabled&&cn("plan").disabled);
  assert.match(guide(),/还缺 1 景/);
  const count=results.length;
  cn("setup").onsubmit({preventDefault:noop});await tick();assert.equal(results.length,count);
  cn("dem-restore").onclick();
  assert.deepEqual((await preview()).dem_recipe,recipe);
  cn("dem-release").onclick();assert.match(guide(),/原 DEM 组合/);
  confirmRelease=true;cn("dem-release").onclick();
  assert.equal(guide(),"");
  const detached=await submit();assert.ok(!detached.dem_recipe&&!detached.reviewed);
  assert.deepEqual(detached.ids,["b","c","a"]);

  // Same path, same byte size, one nanosecond apart. JS Number cannot distinguish these.
  inputs[1].mtime_ns="1800000000000000002";
  ui.useInputs(ids,[],null,recipe);await opening;
  assert.match(guide(),/已变化/);assert.ok(cn("start").disabled&&cn("import").disabled);
  inputs[1].mtime_ns=files[1].mtime_ns;
  ui.useInputs(ids,[],null,recipe);await opening;
  inputs[3].name="extra.img";choose("d",true);
  assert.ok(cn("start").disabled);assert.match(guide(),/原幅 CUB/);
  choose("d",false);inputs[3].name="d.cub";
  await preview();
  inputs[2].eligible=false;
  ui.catalogAdded(current.id);await tick();
  assert.match(guide(),/不可用/);assert.ok(cn("start").disabled);
  inputs[2].eligible=true;
  ui.useInputs(ids,[],null,recipe);await opening;
  cn("import-file").files=[{name:"input.csv",size:1,arrayBuffer:async()=>new Uint8Array([65])}];
  await cn("import").onclick();assert.deepEqual(results.at(-1).dem_recipe,recipe);
  cn("import-file").files=[];
  ui.useInputs(ids,[],{run:"ground",version:"v"},recipe);await opening;
  const guided=await preview();assert.equal(guided.guided.run,"ground");assert.deepEqual(guided.dem_recipe,recipe);

  // A cancelled navigation cannot override an existing recipe or leak into another task.
  cancel=true;assert.equal(ui.useInputs(["c","d"]),false);cancel=false;
  await ui.open();assert.deepEqual((await preview()).dem_recipe,recipe);
  assert.equal(ui.useInputs(["a","c"]),true);await opening;
  assert.ok(!(await submit()).dem_recipe);
  ui.useInputs(ids,[],null,recipe);await opening;
  current.id="other";await ui.open();assert.equal(guide(),"");
  ui.useInputs(ids,["1-2"]);await opening;assert.ok(!(await preview()).dem_recipe);

  records=[{...history,dem_pair_count:1}];
  ui.showVersion({run_id:"saved",version:"v"});await opening;
  assert.match(cn("note").textContent,/原 DEM 组合 1 对.*联合平差/);
  connected=false;await ui.open();assert.match(cn("note").textContent,/同一解算组/);
  connected=true;records=[history];await ui.open();
  assert.match(cn("note").textContent,/双景平差/);assert.doesNotMatch(cn("note").textContent,/原 DEM/);
  console.log("控制网保留原 DEM 组合、桥接分离、历史引导与来源失效保护通过");
})().catch(error=>{console.error(error);process.exitCode=1;});
