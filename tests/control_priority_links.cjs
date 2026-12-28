"use strict";
// Exercise the real control panel handlers with three in-memory images.
// Neither the camera review nor the control planner contacts a service.
const assert=require("node:assert/strict");
const noop=()=>{},tick=()=>new Promise(resolve=>setImmediate(resolve));
const elements=new Map();
class Element {
  constructor(tag,text=""){
    Object.assign(this,{tag,textContent:text,children:[],dataset:{},files:[],open:false,value:"",
      classList:{add:noop,toggle:noop},validationMessage:""});
  }
  set id(id){elements.set(id,this);}
  get parentElement(){return this;}
  get options(){return this.children;}
  get length(){return this.children.length;}
  get childElementCount(){return this.length;}
  append(...nodes){this.children.push(...nodes);}
  prepend(...nodes){this.children.unshift(...nodes);}
  replaceChildren(...nodes){this.children=nodes;}
  querySelectorAll(q){
    return this.children.flatMap(o=>o instanceof Element?
      [...(q.split(",").includes(o.tag)?[o]:[]),...o.querySelectorAll(q)]:[]);
  }
  querySelector(q){return this.querySelectorAll(q)[0];}
  closest(){return this;}
  setCustomValidity(message){this.validationMessage=message;}
  reportValidity(){return !cn("mode").validationMessage&&!cn("direct").validationMessage;}
  reset(){cn("mode").value="auto";cn("import-file").files=[];}
  showModal(){this.open=true;}
  close(){this.open=false;}
  createTHead(){return this;} createTBody(){return this;} insertRow(){return this;} insertCell(){return this;}
  addEventListener(){} setAttribute(){} remove(){}
}
global.node=(...args)=>new Element(...args);
global.$=id=>{
  if(!elements.has(id))elements.set(id,node("div"));
  return elements.get(id);
};
const cn=k=>$("cn-"+k);
global.ResizeObserver=class{disconnect(){}};
global.current={id:"test"};
$("workspace").dataset.view="control-panel";
cn("report").append(node("h2"));
let opening,receipt,limit=3;
const ids=["a","b","c"],inputs=ids.map(id=>({id,name:id+".cub",eligible:true}));
const plans=[],submitted=[];
global.window={
  workbenchView:{show(){opening=window.controlUI.open();}},
  cameraReview:{async initial(selected,done){receipt=(links,ids=selected)=>done({ids,links});}},
  createGroundCraters:()=>({sync:noop,reset:noop,read:async()=>[]}),jointUI:{showOffer:noop,close:noop},
  measurementUI:{close:noop},controlSupport:{close:noop},connectivityUI:{close:noop},cameraReplay:{close:noop}
};
global.fetch=()=>assert.fail("unexpected network request");
global.api=async(path,method,body)=>{
  const base="tasks/"+current.id+"/control";
  if(method==="GET"&&path===base)return {prefix:"offline",inputs,runs:[],max_edges:limit};
  if(method==="POST"&&path===base+"/plan"){
    plans.push(body);
    const pairs=[[0,1],[0,2],[1,2]].map(([left,right])=>{
      const planned=body.connections.links.some(pair=>pair.includes(left)&&pair.includes(right));
      return {left,right,planned,reason:planned?"manual":"disjoint"};
    });
    return {reviewed:"ok",schedule:{count:body.connections.links.length,total:3,
      possible:{count:1},unlocated:[],pairs,max_matches:10}};
  }
  if(method==="POST"&&path===base){
    submitted.push(body);
    return {id:"test",inputs,versions:[],status:"interrupted"};
  }
  throw Error("unexpected "+method+" "+path);
};
require("../planetary_workbench/web/control.js");
const ui=window.controlUI,direct=cn("direct"),links=cn("links"),message=()=>cn("message").textContent;
async function handOff(pairs,order=ids){
  ui.useInputs(order,pairs);await opening;
  assert.equal(cn("chosen").length,order.length,message());
}
function edit(id,value){
  const target=cn(id);target.value=value;cn("setup").oninput({target});
}
function remove(id){
  const box=cn("choices").querySelectorAll("input").find(i=>i.value===id);
  box.checked=false;box.onchange();
}
async function review(pairs){
  receipt=null;await cn("preflight").onclick();
  assert.ok(receipt,message());receipt(pairs);
}
async function preview(){
  const before=plans.length;
  cn("plan").onclick();await tick();
  assert.equal(plans.length,before+1,message());
  assert.ok(cn("report").open,message());
  cn("report").close();return plans.at(-1).connections;
}
async function submit(){
  const before=submitted.length;
  cn("setup").onsubmit({preventDefault:noop});await tick();
  assert.equal(submitted.length,before+1,message());return submitted.at(-1);
}
(async()=>{
  await handOff(["2-1","1-2","1 - 3"]);
  assert.equal(direct.value,"2-1, 1-3");
  assert.equal(cn("mode").value,"auto");
  assert.equal(links.open,false);
  assert.equal(cn("strategy").open,false);
  assert.doesNotMatch(cn("build-note").textContent,/重新预览/);
  assert.match(message(),/3 景.*优先 2 对.*自动补充.*预览匹配范围.*实际匹配/);
  assert.match(cn("strategy-state").textContent,/优先 2 对/);
  assert.equal(plans.length+submitted.length,0);
  const typed="03 - １，１＋３、2 — 1；1-2 2 - 1";
  edit("direct",typed);
  assert.equal(direct.value,typed);
  assert.equal(cn("link-count").textContent,"2 对");
  assert.match(cn("link-info").textContent,/重复/);
  const planned=await preview();
  assert.deepEqual(planned,{mode:"auto",links:[[2,0],[1,0]]});
  assert.match(cn("build-note").textContent,/计划尝试 2 \/ 3 对/);
  assert.ok(cn("report-body").querySelectorAll("p").some(p=>/手动指定.*选片带入.*计划/.test(p.textContent)));
  await review(["1-2","3-1","1-3"]);
  assert.equal(direct.value,typed);assert.equal(links.open,false);
  assert.match(message(),/已包含/);assert.doesNotMatch(message(),/新增/);
  const same=await submit();
  assert.equal(same.reviewed,"ok");assert.deepEqual(same.connections,planned);
  await preview();await review(["1-2","2-3","3-2"]);
  assert.equal(direct.value,"3-1, 2-1, 2-3");
  assert.match(message(),/新增 1 对.*优先 3 对/);assert.equal(links.open,false);
  const changed=await submit();
  assert.equal(changed.reviewed,undefined);assert.deepEqual(changed.connections.links,[[2,0],[1,0],[1,2]]);

  edit("direct","1 - 2");edit("mode","all");
  await review(["3-1","1-3"]);
  assert.match(message(),/全部组合.*3 对.*已包含.*1 对/);
  assert.doesNotMatch(message(),/新增|带入.*优先匹配/);
  assert.equal(cn("mode").value,"all");assert.ok(links.hidden&&direct.disabled);
  assert.equal(direct.value,"1 - 2");
  assert.deepEqual((await submit()).connections,{mode:"all",links:[]});
  await handOff(["1-3"]);
  assert.equal(cn("mode").value,"all");assert.equal(direct.value,"1 - 2");
  edit("mode","manual");assert.ok(links.open&&!links.hidden);
  edit("direct","");assert.match(direct.validationMessage,/至少指定/);
  await review(["3-1","1-3"]);
  assert.match(message(),/指定 1 对.*仅尝试指定/);
  assert.doesNotMatch(message(),/自动补充/);
  assert.deepEqual(await preview(),{mode:"manual",links:[[2,0]]});

  for(const bad of ["1-1","0-2","1-4","1--2","错"]){
    links.open=false;
    const draft="2-1，"+bad;
    edit("direct",draft);
    assert.ok(links.open&&cn("strategy").open&&direct.validationMessage.includes(bad));
    await review(["2-3"]);
    assert.equal(direct.value,draft);assert.match(message(),/未合并.*保留/);
    assert.equal(cn("link-count").textContent,"1 对");
    const prior=plans.length+submitted.length;
    cn("plan").onclick();cn("setup").onsubmit({preventDefault:noop});await tick();
    assert.equal(plans.length+submitted.length,prior);
  }
  edit("mode","all");assert.equal(direct.validationMessage,"");
  edit("mode","auto");assert.ok(direct.validationMessage&&links.open);
  edit("direct","2-3, 3-2, 2-1");
  await cn("preflight").onclick();
  assert.throws(()=>receipt(["1-3"],["c","a","b"]),/顺序已变化/);
  assert.equal(direct.value,"2-3, 3-2, 2-1");
  await handOff(["3-1"],["b","a","c"]);
  assert.equal(direct.value,"1-3, 1-2");
  await handOff(["1-7"],["b","a","c"]);
  assert.equal(direct.value,"1-3, 1-2");assert.match(message(),/未合并/);
  await cn("preflight").onclick();
  remove("a");
  assert.equal(direct.value,"1-2");assert.match(cn("link-update").textContent,/移除 1/);
  assert.throws(()=>receipt(["1-2"]),/顺序已变化/);

  // Editing a draft or exceeding the connection budget must never leave a
  // partial selection that looks as though all recommendations were added.
  current.id="limited";limit=2;
  await handOff(["2-1","1-3","2-3"]);
  assert.ok(links.open&&direct.validationMessage.includes("最多 2"));
  edit("direct","2-1、1-2");
  await review(["2-3","1-3"]);
  assert.match(message(),/超过上限 2/);assert.equal(direct.value,"2-1、1-2");
  await review(["2-3","3-2"]);
  assert.equal(direct.value,"2-1, 2-3");
  edit("mode","all");await review(["1-3"]);
  assert.ok(cn("plan").disabled&&cn("start").disabled);assert.match(message(),/超过上限/);
  edit("mode","auto");edit("direct","3-1, 错, 1-2, 2-1");
  remove("b");
  assert.equal(direct.value,"2-1, 错");assert.match(direct.validationMessage,/错/);
  assert.match(cn("link-update").textContent,/移除 1/);

  // Adding a missing pair in the plan is idempotent, including a table redraw.
  current.id="plan";limit=3;
  await handOff(["1-2"]);
  await preview();
  const body=cn("report-body");
  const add=()=>body.querySelectorAll("span").find(o=>o.textContent==="2-3").querySelector("button");
  add().onclick();
  assert.equal(direct.value,"1-2, 2-3");
  body.querySelector("select").onchange();
  assert.ok(add().disabled);assert.equal(add().textContent,"已加入");
  assert.deepEqual((await submit()).connections.links,[[0,1],[1,2]]);
  edit("direct","1-2");await preview();
  remove("a");add().onclick();
  assert.equal(direct.value,"");assert.ok(add().disabled);
  assert.ok(body.querySelectorAll("span").some(o=>/重新预览/.test(o.textContent)));
  // Switching between projected and direct planning preserves explicit
  // preferences but never submits a hidden or irrelevant neighbour limit.
  current.id="empty";
  await handOff([]);
  edit("mode","overlap");edit("direct","");
  await preview();
  const noSubmit=submitted.length;
  assert.ok(cn("start").disabled&&!cn("plan").disabled);
  assert.match(cn("build-note").textContent,/没有可尝试的像对/);
  assert.ok(cn("report-body").querySelectorAll("p").some(p=>/没有可尝试/.test(p.textContent)));
  cn("setup").onsubmit({preventDefault:noop});await tick();
  assert.equal(submitted.length,noSubmit);
  add().onclick();
  assert.ok(!cn("start").disabled);
  assert.deepEqual((await preview()).links,[[1,2]]);
  assert.equal((await submit()).reviewed,"ok");

  current.id="terrain";
  ui.useInputs(ids,["1-2"],{run:"ground-1",version:"v1"});await opening;
  const neighbors=cn("neighbors");
  assert.ok(cn("guided").checked);
  assert.equal(neighbors.placeholder,"自动 · 6");
  neighbors.valueAsNumber=4;edit("neighbors","4");
  assert.equal((await preview()).neighbors,4);
  edit("mode","overlap");
  assert.ok(neighbors.disabled&&neighbors.hidden);
  assert.match(cn("mode-note").textContent,/共同采样/);
  assert.deepEqual(await preview(),{mode:"overlap",links:[[0,1]]});
  assert.equal(plans.at(-1).guided.run,"ground-1");
  edit("mode","bypass");
  assert.ok(!neighbors.disabled&&!neighbors.hidden);
  assert.equal(neighbors.value,"4");
  assert.equal((await preview()).neighbors,4);
  edit("mode","manual");
  const file=cn("ground-file");
  file.files=[{name:"matches.csv",size:24}];
  file.onchange=()=>{if(!file.value)file.files=[];};
  edit("ground-file","matches.csv");
  assert.match(cn("mode-note").textContent,/匹配表/);
  assert.match(cn("strategy-state").textContent,/匹配表/);
  assert.match(cn("link-info").textContent,/匹配表/);
  await review(["1-2"]);assert.match(message(),/匹配表.*合并/);
  cn("ground-remove").onclick();
  assert.doesNotMatch(cn("mode-note").textContent,/匹配表/);
  assert.doesNotMatch(cn("strategy-state").textContent,/匹配表/);
  assert.doesNotMatch(message(),/合并去重/);
  assert.match(cn("build-note").textContent,/已移除/);
  edit("mode","overlap");
  cn("guided").checked=false;cn("guided").onchange();
  assert.ok(!neighbors.hidden&&!neighbors.disabled);
  assert.equal(neighbors.placeholder,"自动 · 不限");
  assert.match(cn("mode-note").textContent,/已知共区.*指定/);
  assert.deepEqual(await preview(),{mode:"overlap",links:[[0,1]],neighbors:4});
  assert.equal(plans.at(-1).guided,undefined);
  ui.close();
  console.log("控制网优先连接与同组复核通过");
})().catch(e=>{console.error(e);process.exitCode=1;});
