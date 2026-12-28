// Exercise retained camera and detection choices without opening the desktop.
"use strict";
const assert=require("node:assert/strict");
const elements=new Map();
class E{
  constructor(tag="div",text=""){this.tag=tag;this.children=[];this.textContent=text;this.options=[];this.files=[];this.value="";}
  set id(k){elements.set(k,this);}
  set value(v){this._value=v;if(this.type==="file"&&!v)this.files=[];}
  get value(){return this._value;}
  get selectedIndex(){return this.options.findIndex(o=>o.value===this.value);}
  append(...kids){this.children.push(...kids);}
  replaceChildren(...kids){this.children=kids;}
  add(opt){this.options.push(opt);}
  setAttribute(){}
  addEventListener(){}
  querySelectorAll(){return [];}
}
global.$=key=>{if(!elements.has(key))elements.set(key,new E());return elements.get(key);};
global.window={};global.node=(tag,text)=>new E(tag,text);
global.Option=class {constructor(text,value){this.value=value;}};
require("../planetary_workbench/web/control_craters.js");
const ctx={task:"t",run:"r",version:"v",ids:["a","b","c"]};
const el=k=>$("cn-crater-"+k),row=()=>el("files").children[0].children;
let fail=false,previous=[{name:"prior",id:"prior",path:"old.tif"}];
const form=window.createGroundCraters({context:()=>ctx,changed(){},request:async()=>{
  if(fail)throw Error("模拟刷新失败");
  return {hash:ctx.version,previous,issues:["有 1 批记录无法读取"],items:ctx.ids.map(camera=>({camera,sha256:camera,name:camera,
      jobs:[{id:"job"+camera,count:5,created_at:"2026-01-01"}]}))};
}});
(async()=>{
  form.sync(false);
  await el("load").onclick();
  assert.ok(el("clear").hidden);
  assert.match(el("status").textContent,/1 批记录/);
  el("latest").onclick();
  assert.deepEqual(Object.keys((await form.read()).catalogues),ctx.ids);
  ctx.ids=["a","b"];form.sync(false);
  fail=true;await el("load").onclick();
  await assert.rejects(form.read(),/所选相机/);
  const markup=$("cn-craters").innerHTML;
  assert.ok(el("list").hidden);
  assert.ok(markup.indexOf('id="cn-crater-clear"')<markup.indexOf('id="cn-crater-list"'));
  assert.ok(!el("clear").hidden);
  el("clear").onclick();assert.equal(await form.read(),undefined);
  assert.ok(el("clear").hidden);
  fail=false;await el("load").onclick();el("latest").onclick();
  const select=row()[0].children[0],source=row()[2].children[0];
  select.value="manual";select.onchange();source.value="prior";source.onchange();
  select.value="joba";select.onchange();
  previous=[];await el("load").onclick();
  assert.equal(row()[0].children[0].value,"joba");
  let release;
  const choice=row()[0].children[0],input=row()[1].children[2];
  choice.value="manual";choice.onchange();
  input.files=[{size:2,name:"cells.csv",arrayBuffer:()=>new Promise(r=>{release=r;})}];input.onchange();
  await el("load").onclick();
  assert.equal(row()[1].children[2],input);
  await assert.rejects(form.read(),/勾选确认/);
  el("confirm").checked=true;
  const pending=form.read();
  ctx.ids=["b","c"];form.sync(false);
  release(new Uint8Array([65,66]).buffer);
  await assert.rejects(pending,/相机或检测设置已变/);
  assert.ok(!el("confirm").checked);
  ctx.task="another";form.sync(false);
  assert.ok(el("clear").hidden);
  assert.equal(await form.read(),undefined);
  console.log("crater selection checks passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
