"use strict";
// Real shortcut listeners, with a small DOM stand-in. No desktop, tasks or filesystem writes.
const test=require("node:test"),assert=require("node:assert/strict");
const listeners=[],captures={},nodes=new Map(),matches={matches:true,addEventListener(){}};
function byId(id){
  if(!nodes.has(id))nodes.set(id,{id,dataset:{},attrs:{},children:[],addEventListener(){},
    classList:{contains(){return false;}},querySelectorAll(){return [];},
    hasAttribute(k){return k in this.attrs;},setAttribute(k,v){this.attrs[k]=v;},
    closest(s){return s.includes("input")&&this.input||s.includes("#bounds")&&this.coords?this:null;},
    contains(e){return e===this||this.children.includes(e);},
    getClientRects(){return this.hidden?[]:[{}];},select(){},click(){this.onclick?.();},
    focus(){document.activeElement=this;},blur(){document.activeElement=document.body;}});
  return nodes.get(id);
}
const view=byId("workspace"),side=byId("sidebar"),study=byId("study"),filter=byId("task-filter");
study.dataset.section="study-panel";study.textContent="研究区";study.setAttribute("aria-current","page");
side.children=[study];filter.input=true;byId("pipeline-editor").hidden=true;
byId("tasks").querySelectorAll=()=>[byId("first-task")];
let modal=false;
Object.assign(global,{window:global,$:byId,current:{id:"one"},taskTicket:1,saveTask:async()=>{},
  document:{body:byId("body"),querySelector:s=>s==="dialog[open]"?(modal||null):byId(s),
    querySelectorAll:s=>s==="[data-section]"?[study]:[],
    addEventListener(type,fn,opts){
      if(opts===true||opts?.capture)(captures[type]??=[]).push(fn);
      else if(type==="keydown")listeners.push(fn);
    }},addEventListener(){},
  matchMedia:()=>matches,ResizeObserver:class{observe(){}},Image:class{}});
require("../planetary_workbench/web/input_guard.js");
require("../planetary_workbench/web/workbench.js");
function capture(type,target,extra={}){
  const e={type,target,preventDefault(){this.defaultPrevented=true;},stopPropagation(){this.stopped=true;},...extra};
  for(const fn of captures[type]||[])fn(e);
  return e;
}
function send(target,key,more={}){
  const e=capture("keydown",target,{key,...more});
  if(!e.stopped&&target===filter)byId("task-browser").onkeydown(e);
  if(!e.stopped)for(const listener of listeners)listener(e);
  return !!e.defaultPrevented;
}
const ctrl={ctrlKey:true};
test("搜索任务时保留输入法、组合键和已消费事件，单独回车才打开首项",()=>{
  let opens=0;byId("first-task").onclick=()=>opens++;filter.focus();
  for(const flags of [ctrl,{isComposing:true},{defaultPrevented:true},{shiftKey:true},{altKey:true},{metaKey:true}]){
    send(filter,"Enter",flags);send(filter,"ArrowDown",flags);
    assert.equal(opens,0);assert.equal(document.activeElement,filter);
  }
  assert.ok(send(filter,"ArrowDown"));assert.equal(document.activeElement,byId("first-task"));
  filter.focus();assert.ok(send(filter,"Enter"));assert.equal(opens,1);
});
test("候选翻页、确认和快捷键只交给输入法，下一次普通回车立即可用",()=>{
  let opens=0,saves=0;
  byId("first-task").onclick=()=>opens++;
  global.saveTask=async()=>{saves++;};
  filter.focus();
  for(const flags of [{isComposing:true},{isComposing:false,keyCode:229}]){
    for(const key of ["Enter","ArrowDown","ArrowUp"])assert(!send(filter,key,flags));
    assert(!send(filter,"s",{...flags,ctrlKey:true}));
    assert.equal(document.activeElement,filter);
  }
  capture("compositionstart",filter);
  assert(!send(filter,"Enter"));assert(!send(filter,"ArrowDown"));
  assert.equal(document.activeElement,filter);
  assert.equal(opens+saves,0);
  capture("compositionend",filter);
  assert(!send(filter,"Enter",{keyCode:229}));
  assert.equal(opens,0);assert(send(filter,"Enter"));assert.equal(opens,1);
});
test("仅阻止同一输入框的候选期隐式提交与取消，保留上屏和正常按键",()=>{
  const field=byId("create-name"),form=byId("create-form"),dialog=byId("create-dialog");
  field.form=form;field.closest=selector=>selector.includes("dialog")?dialog:null;
  for(const finish of ["compositionend","focusout"]){
    field.focus();capture("compositionstart",field);
    for(const key of ["Enter","Escape","ArrowLeft","ArrowRight"," "]){
      const e=capture("keydown",field,{key});
      assert(e.stopped);
      assert.equal(!!e.defaultPrevented,key==="Escape");
    }
    assert(!capture("input",field,{isComposing:true}).stopped);
    for(const [type,target] of [["submit",form],["cancel",dialog]]){
      const e=capture(type,target);
      assert(e.stopped&&e.defaultPrevented);
      assert(!capture(type,byId("other-"+type)).stopped);
    }
    capture(finish,field);
    assert(capture("keydown",field,{key:"Escape",keyCode:229}).defaultPrevented);
    assert(!capture("keydown",filter,{key:"Escape",isComposing:true}).defaultPrevented);
    assert(!capture("input",field).stopped);
    assert(!capture("submit",form).stopped);assert(!capture("cancel",dialog).stopped);
    for(const key of ["Enter","Escape","ArrowDown"])assert(!capture("keydown",field,{key}).stopped);
  }
});
test("窄屏打开导航后查找本地输入，收回遮挡；长按只切换一次",()=>{
  view.dataset.view="input-panel";side.hidden=true;
  assert.ok(send(byId("toggle-tasks"),"\\",ctrl));assert.equal(document.activeElement,study);
  send(study,"\\",{...ctrl,repeat:true});assert.equal(side.hidden,false);
  assert.ok(send(study,"f",ctrl));assert.equal(document.activeElement,byId("catalog-search"));
  assert.equal(side.hidden,true);
  matches.matches=false;side.hidden=false;
  send(study,"f",ctrl);assert.equal(side.hidden,false);
});
test("输入框、弹窗和其他页面不会撤销研究区",()=>{
  view.dataset.view="study-panel";let undone=0;byId("undo").onclick=()=>undone++;
  send(filter,"z",ctrl);modal=true;send(study,"z",ctrl);modal=false;
  view.dataset.view="input-panel";send(study,"z",ctrl);
  assert.equal(undone,0);view.dataset.view="study-panel";send(study,"z",ctrl);
  assert.equal(undone,1);
});
test("保存后保留坐标输入焦点，切走时不抢回",async()=>{
  const west=byId("west");west.coords=west.input=true;
  let saves=0;global.saveTask=async()=>{saves++;};
  west.focus();send(west,"s",ctrl);await new Promise(setImmediate);
  assert.equal(document.activeElement,west);
  send(west,"s",{...ctrl,repeat:true});assert.equal(saves,1);
  send(west,"s",ctrl);filter.focus();await new Promise(setImmediate);
  assert.equal(document.activeElement,filter);
});
test("保存重建顶点后回到原坐标轴，期间有其他按键时放弃恢复",async()=>{
  const group=byId("vertices"),axis=byId("latitude");
  axis.closest=()=>group;let boxes=[byId("longitude"),axis],written;
  group.querySelectorAll=()=>boxes;
  global.saveTask=()=>new Promise(done=>{written=()=>{
    axis.blur();boxes=[byId("new-longitude"),byId("new-latitude")];done(true);
  };});
  axis.focus();send(axis,"s",ctrl);written();await new Promise(setImmediate);
  assert.equal(document.activeElement,boxes[1]);
  boxes=[byId("longitude"),axis];
  axis.focus();send(axis,"s",ctrl);send(axis,"Tab");written();await new Promise(setImmediate);
  assert.equal(document.activeElement,document.body);
});
