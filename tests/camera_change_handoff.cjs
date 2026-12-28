// Exercise the version dialog against synthetic catalogue, preview and recheck replies.
"use strict";
const assert=require("node:assert/strict");
const elements=new Map();
class Element{
  constructor(text=""){this.children=[];this.text=text;this.classList={toggle(){}};}
  set id(id){elements.set(id,this);}
  setAttribute(k,v){if(k==="role")elements.set(v,this);}
  get textContent(){return this.text+this.children.map(k=>k.textContent).join("");}
  set textContent(s){this.text=s;this.children=[];}
  append(...xs){this.children.push(...xs);}
  replaceChildren(...xs){this.children=xs;}
  add(item){this.append(item);}
  part(){const part=new Element();this.append(part);return part;}
  createTHead(){return this.part();}
  createTBody(){return this.part();}
  insertRow(){return this.part();}
  insertCell(){return this.part();}
  showModal(){this.open=true;}
  close(){this.open=false;}
  click(){if(!this.disabled)return this.onclick();}
}
global.node=(tag,text)=>new Element(text);
global.$=id=>elements.get(id);
global.Option=class extends Element{constructor(title,value){super(title);this.value=value;}};
global.document={body:new Element()};
global.current={id:"task",revision:4};
global.dirty=global.saving=global.selectionPending=false;
const bind=id=>({id:id.repeat(32),run_id:"d".repeat(32),version:"b".repeat(32),solution_sha256:id.repeat(64)});
const run={task_id:"task",id:"c".repeat(32),hash:"4".repeat(64)};
const choices=[bind("1"),bind("2")];
const results={source:"e".repeat(32),hash:"f".repeat(64),binding:bind("0"),title:"立体",revision:4,
  candidates:choices.map(binding=>({binding,method:"Jigsaw",mode:"joint",same_network:true,created:"2026-12-27"})),
  issues:["坏记录"],excluded:{coverage:1},descendants:{unreadable:[],runs:[],counts:{}}};
const preview=(binding,proof="p")=>({reference:{source:results.source,hash:results.hash,proof},
  source_revision:4,impact:{cameras:[],pairs:[],revision:4,binding,previous:results.binding},options:{image_ids:["left","right"],mode:"dem"},images:[]});
let resolvePost,applied=[];
global.api=async(path,method,body)=>{
  assert.equal(path,"tasks/task/production/"+run.id+"/camera-change");
  if(method==="GET")return results;
  assert.equal(body.origin,run.hash);
  return new Promise(resolve=>{resolvePost=resolve;});
};
global.window={derivedTools:{button(text,onclick,id){const b=new Element(text);b.id=id;b.onclick=onclick;return b;}},
  productionUI:{async useSolution(ids,mode,binding,images,p){assert.ok(p.live());applied.push(binding);}}};
require("../planetary_workbench/web/camera_change.js");
const ui=window.cameraChange,el=k=>$("cam-change-"+k);
function choose(i){el("select").value=String(i);return el("select").onchange();}
(async()=>{
  await ui.open(run);
  assert.match(el("dialog").textContent,/原片不全/);
  assert.match(el("dialog").textContent,/坏记录/);
  const first=choose(0),late=resolvePost,second=choose(1);
  resolvePost(preview(choices[1]));await second;
  late(preview(choices[0]));await first;
  assert.match(el("impact").textContent,/22222222/);
  let applying=el("apply").click();
  assert.ok(el("apply").disabled&&el("select").disabled);
  resolvePost(preview(choices[1],"other"));await applying;
  assert.match($("status").textContent,/重新预演/);
  assert.equal(el("impact").textContent,"");
  assert.ok(el("apply").disabled&&!el("select").disabled);
  assert.deepEqual(applied,[]);
  const wrong=choose(1);resolvePost(preview(choices[0]));await wrong;
  assert.ok(el("apply").disabled);
  const choice=choose(0);resolvePost(preview(choices[0]));await choice;
  applying=el("apply").click();ui.close();
  resolvePost(preview(choices[0]));await applying;
  assert.deepEqual(applied,[]);
  await ui.open(run);
  const drift=choose(0);
  current.revision++;resolvePost(preview(choices[0]));await drift;
  assert.match($("status").textContent,/版本已切换/);
  assert.ok(el("select").disabled&&el("apply").disabled);
  current.revision--;await ui.open(run);
  const valid=choose(1);resolvePost(preview(choices[1]));await valid;
  applying=el("apply").click();resolvePost(preview(choices[1]));await applying;
  assert.deepEqual(applied,[choices[1]]);
  assert.equal(el("dialog").open,false);
  assert.ok(ui.supported({status:"succeeded",snapshot:{options:{mode:"height_check"},validation:{camera:bind("0")}}}));
  console.log("camera change handoff checks passed");
})().catch(e=>{console.error(e);process.exitCode=1;});
