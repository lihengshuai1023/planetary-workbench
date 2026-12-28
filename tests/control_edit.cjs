// Isolated editor with synthetic image metadata, no pixel service.
"use strict";
const assert=require("node:assert/strict");
class E{
  constructor(tag="div",text=""){this.children=[];this.text=text;this.dataset={};this.fields={};this.value="";this.tag=tag;
    this.classList={toggle(){}};this.clientWidth=this.clientHeight=100;this.validity={valid:true};}
  set id(k){elements.set(k,this);}
  get textContent(){return this.text+this.children.map(child=>child.textContent).join("");}
  set textContent(value){this.text=value;this.children=[];}
  setAttribute(){}
  append(...kids){this.children.push(...kids);}
  replaceChildren(...kids){this.children=kids;}
  get valueAsNumber(){return this.value===""?NaN:Number(this.value);}
  getContext(){return {fillRect(){}};}
  showModal(){this.open=true;}
  close(){this.open=false;}
  querySelectorAll(){return [];}
  querySelector(q){const id=q.match(/data-field="(.+)"/)[1];return this.fields[id]??=new E();}
  click(){if(!this.disabled)return this.onclick?.();}
  focus(){}
}
const elements=new Map();
global.$=key=>{if(!elements.has(key))elements.set(key,new E());return elements.get(key);};
global.window={};global.node=(tag,text)=>new E(tag,text);
global.document={body:new E()};
global.clone=structuredClone;
global.ResizeObserver=class{observe(){}disconnect(){}};
let asks=0;
global.confirm=()=>{asks++;return false;};
require("../planetary_workbench/web/control_edit.js");
const ui=window.measurementUI,el=k=>$("cme-"+k),field=(i,k)=>el("panes").children[i].fields[k];
const summary={points:5,measures:15,components:[[0,1,2]]};
const network={images:[0,1,2].map(i=>({name:"v"+i,width:640,height:320})),summary,filters:{error:5}};
const track={track_id:"demo",purpose:"fit",locked:false,links:[[0,1],[1,2]],
  measures:[0,1,2].map(index=>({index,sample:index+10,line:20,initial:[index+10,20],active:true,source:"manual",locked:false,sigma_x:1,sigma_y:1,rho:0}))};
const requests=[];
function open(){ui.open(network,track,{left:0,right:1},async(k,r)=>{
  if(k==="patch")throw Error("synthetic");
  requests.push(structuredClone(r));
  return {summary,preview:"ok",track:{status:"fit"},metrics:[]};
},()=>{},()=>{});}
function input(i,k,v){const e=field(i,k);e.value=v;e.oninput();}
function swap(i,v){const e=field(i,"scene");e.value=String(v);e.onchange();}
function purpose(){el("purpose").value="tune";el("purpose").onchange();}
(async()=>{
  open();
  assert.ok(!ui.changed());
  input(0,"sample","32.8");
  assert.ok(ui.changed());
  assert.match(el("note").textContent,/1 景坐标待应用/);
  input(0,"sample","10");
  assert.ok(!ui.changed());
  assert.doesNotMatch(el("note").textContent,/待应用/);
  input(0,"sample","32.8");
  el("close").click();
  assert.equal(asks,1);
  assert.ok(el("dialog").open);
  swap(0,2);swap(0,0);
  assert.equal(field(0,"sample").value,"32.8");
  purpose();
  assert.equal(field(0,"sample").value,"32.8");
  swap(0,2);
  await el("review").click();
  assert.equal(requests.length,0);
  assert.match(el("result").textContent,/应用第 1 景/);
  assert.equal(field(1,"sample").value,"32.8");
  field(1,"confirm").click();
  await el("review").click();
  assert.equal(requests.length,1);
  assert.equal(requests[0].draft.purpose,"tune");
  assert.equal(requests[0].draft.measures[0].sample,32.8);
  assert.equal(requests[0].draft.measures[1].sample,11);
  assert.equal(requests[0].draft.measures[2].sample,12);
  assert.ok(!el("save").disabled);
  input(1,"line","-1");
  assert.ok(el("save").disabled);
  field(1,"confirm").click();
  assert.match(el("result").textContent,/行须在/);
  field(1,"line").onkeydown({key:"Escape",preventDefault(){},stopPropagation(){}});
  assert.equal(field(1,"line").value,"20");
  assert.ok(el("save").disabled);
  await el("review").click();
  await el("save").click();
  assert.equal(requests.length,3);
  assert.equal(requests.at(-1).preview,"ok");
  assert.ok(!el("dialog").open);
  assert.ok(!ui.changed());
  console.log("control point editor checks passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
