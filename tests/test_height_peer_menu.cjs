"use strict";
const fs=require("node:fs"),vm=require("node:vm"),assert=require("node:assert/strict");
class Element {
  constructor(tag,text=""){Object.assign(this,{tag,text,value:"",dataset:{},options:[],children:[]});}
  addEventListener(){}
  setAttribute(){}
  append(...items){this.children.push(...items);}
  add(o){if(!this.options.length)this.value=o.value;this.options.push(o);}
  get textContent(){return this.text+this.children.map(c=>c.textContent).join("");}
}
const el=new Element("section");
const ctx=vm.createContext({window:{},ol:{},$:()=>el,node:(...args)=>new Element(...args),
  Option:class extends Element{constructor(text,id){super("option",text);this.value=id;}}});
vm.runInContext(fs.readFileSync("planetary_workbench/web/result_view.js","utf8"),ctx);
const base={title:"DEM · 仅作高程对照",status:"succeeded",heightSampling:"sample",heightSource:"matched",
  heightDiameter:"0",heightPoints:"points",heightUse:"comparison",heightAlgorithm:"v1"};
let selectedPeer;
function render(...others){
  const run={id:"main",title:base.title,snapshot:{}};
  el.options=[{value:"main",dataset:{...base}},...others.map((data,i)=>({text:"检验 "+i,value:"p"+i,
    dataset:{...base,heightSampling:"different",...data}}))];
  const root=new Element("div");
  ctx.window.resultView.action(run,{id:"check",kind:"height_check",files:[]},root,selectedPeer);
  const tools=root.children.find(node=>node.tag==="div");
  return {msg:root.textContent,select:tools?.children.find(c=>c.tag==="select"),
    button:tools?.children.find(c=>c.tag==="button")};
}
const version={heightAlgorithm:"v2"},diameter={heightDiameter:"4"},points={heightPoints:"other"};
const usage={title:"DEM · 调参",heightUse:"tune"};
const algorithm=render(version);
assert.match(algorithm.msg,/点集.*直径相同.*算法版本不同.*同一版本/);
assert.equal(algorithm.button,undefined);
assert.match(render(diameter).msg,/取样直径不同.*中心取样/);
assert.match(render(usage).msg,/用途.*不同/);
assert.match(render(points).msg,/点集.*分组.*不同/);
assert.match(render(version,diameter,points,usage).msg,/算法/);
assert.doesNotMatch(render(version,diameter).msg,/直径相同/);
assert.doesNotMatch(render({heightAlgorithm:undefined}).msg,/算法版本不同/);
assert.doesNotMatch(render({...version,status:"failed"}).msg,/算法/);
assert.match(render({heightSampling:undefined,heightSource:"conflict"}).msg,/取样记录.*不一致/);
const unknown={heightSampling:undefined,heightSource:undefined};
const pending=render(version,unknown);
assert.match(pending.msg,/算法版本/);
assert.equal(pending.select.value,"");assert.equal(pending.button.disabled,true);
pending.select.value="p1";pending.select.onchange();assert.equal(pending.button.disabled,false);
const mixed=render(version,unknown,usage,{heightSampling:"sample"},{heightSampling:"sample",title:"不同标题"});
assert.deepEqual(mixed.select.options.map(o=>o.value),["p3","p1"]);
assert.equal(mixed.select.value,"p3");assert.match(mixed.msg,/另有/);
selectedPeer="p1";
assert.equal(render({heightSampling:"sample"},{heightSampling:"sample"}).select.value,"p1");
// The former choice is no longer confirmed. A different run needs an explicit selection.
const stale=render({heightSampling:"sample"},unknown);
assert.equal(stale.select.value,"");
assert.equal(stale.button.disabled,true);
stale.select.value="p0";
stale.select.onchange();
assert.equal(stale.button.disabled,false);
assert.match(render(version,{}).msg,/部分记录待核实/);
console.log("同点对照提示与原有匹配、未核和冲突筛选通过");
