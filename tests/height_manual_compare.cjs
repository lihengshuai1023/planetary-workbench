"use strict";
// Offline menu only. The previous card is mounted until production.js replaces it.
const assert=require("node:assert/strict");
class Element {
  constructor(tag,text=""){Object.assign(this,{tag,text,value:"",dataset:{},children:[],options:[]});}
  addEventListener(){}
  setAttribute(){}
  append(...items){this.children.push(...items);}
  add(option){if(!this.options.length)this.value=option.value;this.options.push(option);}
  replaceChildren(...options){this.options=[];for(const o of options)this.add(o);}
}
const menu=new Element("select"),other=new Element("div");
let previous=null;
const results={querySelector:()=>previous};
global.$=id=>id==="prod-results"?results:id==="prod-runs"?menu:other;
global.window={};
global.ol={};
global.node=(...args)=>new Element(...args);
global.Option=class extends Element{constructor(text,value){super("option",text);this.value=value;}};
global.fetch=()=>assert.fail("选版测试不能向工作台发请求");
require("../planetary_workbench/web/result_view.js");

const run={id:"a2",task_id:"test",title:"DEM 高程检验 · 仅作高程对照",snapshot:{upstream:{id:"a"}}};
const row=(value,parent,changes={})=>({value,text:"检验 "+value,dataset:{
  title:run.title,status:"succeeded",heightParent:parent,heightSampling:"same",heightDiameter:"0",
  heightSource:"matched",heightMode:"中心取样",...changes}});
const main=row("a2","a"),repeat=row("a1","a"),b=row("b1","b"),c=row("c1","c");
const legacy=row("b1","b",{heightSampling:undefined,heightSource:undefined});
function render(options,selected=previous?.value){
  menu.options=[main,...options];menu.value=run.id;
  const root=new Element("div");
  window.resultView.action(run,{id:"residuals",kind:"height_check",files:[]},root,selected);
  const tools=root.children.find(o=>o.tag==="div");
  const select=previous=tools?.children.find(o=>o.tag==="select");
  const button=tools?.children.find(o=>o.tag==="button");
  return {select,button,choose(value){select.value=value;select.onchange();}};
}
function pending(card){
  assert.equal(card.select.value,"");
  assert.equal(card.button.disabled,true);
  assert.equal(card.select.options[0].value,"");
}
// A single compatible run may be suggested, never silently promoted to a
// confirmed choice when another compatible result finishes in the background.
for(const [options,expected]of [
  [[b],true], [[b,c],true], [[repeat],false], [[legacy],false], [[row("x","b",{status:"running"})],false],
  [[row("x","b",{heightSource:"conflict"})],false], [[row("x","b",{heightSampling:"different"})],false],
  [[row("x","b",{title:"另一用途"})],false]
]){
  menu.options=[main,...options];
  assert.equal(window.resultView.hasHeightPeer("a2","a"),expected);
  assert.equal(window.resultView.hasHeightPeer("a2","other"),false);
}
let card=render([b]);
assert.equal(card.select.value,"b1");
assert.equal(card.button.disabled,false);
card=render([repeat,b]);
pending(card);
assert.match(card.select.options.find(o=>o.value==="a1").text,/同一 DEM 复检/);
assert.doesNotMatch(card.select.options.find(o=>o.value==="b1").text,/复检/);
card.choose("a1");assert.match(card.button.title,/同一 DEM/);
card.choose("b1");assert.equal(card.button.disabled,false);
card=render([c,b,repeat]);
assert.equal(card.select.value,"b1");
assert.equal(card.button.disabled,false);
// The history only supplies explanatory fields when another sampling method exists.
card=render([row("b1","b",{heightPoints:"points",heightAlgorithm:"v1"}),c,
             row("different","c",{heightSampling:"different",heightDiameter:"5"})]);
assert.equal(card.select.value,"b1");
assert.equal(card.button.disabled,false);
assert.ok(!card.select.options.some(o=>o.value==="different"));
// A dropped choice, a newly unverified record and a conflicting record all
// require a fresh decision, even if only one confirmed candidate remains.
card=render([c]);pending(card);assert.match(card.select.options[0].text,/重新选择/);
card=render([b,c]);pending(card);
card.choose("b1");card=render([c,legacy]);pending(card);
card.choose("b1");assert.equal(card.button.disabled,false);
assert.equal(render([legacy,c]).select.value,"b1");
card=render([row("b1","b",{heightSource:"conflict"}),c]);pending(card);
assert.ok(!card.select.options.some(o=>o.value==="b1"));
card.choose("c1");card=render([]);pending(card);assert.equal(card.select.disabled,true);
card=render([b]);pending(card);card.choose("b1");
card=render([row("b1","d")]);pending(card);
// Unknown parents must never be labelled as the same DEM just because
// their titles match. Legacy checks remain available for explicit review.
previous=null;
card=render([row("b1",undefined,{heightSampling:undefined,heightSource:undefined})]);
pending(card);
assert.match(card.select.options[1].text,/待核对/);
assert.doesNotMatch(card.select.options[1].text,/复检/);
card.choose("b1");
card=render([row("b1",undefined,{heightSampling:undefined,heightSource:undefined,heightDiameter:"5"})]);
pending(card);
// A remembered id alone must not silently switch to the only remaining match.
previous=null;
pending(render([c,legacy],"b1"));
previous=null;
pending(render([c],"deleted"));
previous=null;
card=render([b,c]);card.choose("b1");card.choose("");pending(card);
pending(render([c]));
// A delayed click after the history changed must not open another inspection.
previous=null;
card=render([b,c]);card.choose("b1");
menu.options=[main,c];card.button.onclick();
assert.ok(card.button.disabled&&card.select.disabled);
assert.match(card.select.options[0].text,/刷新运行记录/);
console.log("手动同点对照的复检标记、选择保留和失效保护通过");
