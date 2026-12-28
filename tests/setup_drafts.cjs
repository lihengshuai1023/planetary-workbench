// Local setup.js regression. Mock the environment API, including delayed save and poll responses.
"use strict";
const assert=require("node:assert/strict"),vm=require("node:vm"),fs=require("node:fs");
class Element{
  constructor(text="",value=""){
    this.value=value;this.textContent=text;this.children=[];this.dataset={};this.open=this.hidden=false;
    this.classes=new Set();
    this.classList={toggle:(name,on)=>on?this.classes.add(name):this.classes.delete(name)};
  }
  setAttribute(k,v){this[k]=v;}
  addEventListener(k,fn){this["on"+k]=fn;}
  showModal(){this.open=true;}
  close(){this.open=false;this.onclose?.();}
  append(...kids){this.children.push(...kids);}
  replaceChildren(...kids){this.children=kids;}
  add(child){this.children.push(child);}
  get options(){return this.children;}
  querySelector(q){return q==="pre"?$("log"):null;}
  querySelectorAll(){return [];}
}
const items=new Map(),$=key=>{
  if(!items.has(key))items.set(key,new Element());
  return items.get(key);
};
let prefix="/A",data="/data",candidates=["/A","/B"],bindings={},directory="",active=null;
let pause="",resume,pollTick,failure="";
const report=()=>({selected_prefix:prefix,candidates:candidates.map(prefix=>({prefix,tools_found:1})),
  setup:{components:[],needs_setup:true,install:true,minimum_free_bytes:1},storage:{free_bytes:2},
  auxiliary:[{name:"ISISDATA",path:data}],tools:[],system:{},packages:[],support_tools:[],data_configuration:{},
  actions:[],notes:[],base_data:{},mission_data:{kplo:{}}});
async function api(path,method,body){
  if(failure===path){failure="";throw Error("检测失败");}
  let result;
  if(path==="environment/active")result=active;
  else if(path==="environment/extensions"){
    if(method==="PUT"){
      directory=body.directory||"";
      bindings=body.reset?{}:directory?{yolo_python:"/bundle/python",yolo_dir:"/bundle/model"}:body;
    }
    result={bindings,directory,components:[],paths:{}};
  }else{
    assert(["environment","environment/profile","environment/verify"].includes(path));
    if(path==="environment/profile"){
      if(!body.prefix.startsWith("/"))throw Error("需要绝对路径");
      prefix=body.prefix;data=body.isisdata;
    }
    result=report();
  }
  if(pause===path){pause="";await new Promise(resolve=>{resume=resolve;});}
  return result;
}
const window={},dialog=$("environment-dialog"),feedback=$("setup-feedback");
vm.runInNewContext(fs.readFileSync("planetary_workbench/web/setup.js","utf8"),{
  window,$,Option:Element,node:(tag,text)=>new Element(text),current:null,api,
  fail(){},status(){},humanBytes:String,clearTimeout(){pollTick=null;},setTimeout(fn){pollTick=fn;return 1;}
});
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const edit=(key,value)=>{const field=$(key);field.value=value;field.oninput();};
const click=async id=>{$(id).onclick();await tick();};
const submit=async id=>{$(id).onsubmit({preventDefault(){}});await tick();};
const complete=async()=>{resume();await tick();assert.equal(dialog["aria-busy"],"false");};
const candidate=$("setup-candidate"),env=$("environment-prefix"),aux=$("environment-data");
(async()=>{
  // A full installation and its progress must not take focus away from the user's task.
  const note=$("environment-note"), ready=$("welcome-ready");
  active={plan:{kind:"setup",title:"准备环境"},state:{status:"running",stage:"处理中"},log:""};
  const first=report();first.setup.auto_started=true;
  await window.setupUI.start(first);
  assert(!dialog.open);assert(!note.hidden);assert.match(note.textContent,/补齐中/);
  assert.match(ready.textContent,/后台.*检索/);
  failure="environment/active";await pollTick();await tick();
  assert(!dialog.open&&pollTick,"进度暂时不可读时应重试");
  active.state.status="interrupted";
  await pollTick();await tick();
  assert.match(note.textContent,/需查看/);assert.match(ready.textContent,/基础配置/);
  assert(!dialog.open,"中断应提示，不打断用户");
  active=null;
  await window.setupUI.open();
  assert(note.hidden);dialog.close();
  await window.setupUI.start({...report(),setup:{...report().setup,startup_issue:"安装前空间不足"}});
  assert(!dialog.open);assert.match(note.textContent,/需查看/);
  await window.setupUI.open();assert.match(feedback.textContent,/安装前空间不足/);
  await click("setup-refresh");assert(feedback.hidden);dialog.close();
  // If setup has been opened in the meantime, its newer state wins.
  active={plan:{kind:"setup"},state:{status:"running"},log:""};
  pause="environment/active";const stale=window.setupUI.start(report());
  await tick();active=null;await window.setupUI.open();resume();await stale;
  assert(note.hidden&&!$("setup-fill").disabled);
  dialog.close();
  await window.setupUI.open();
  assert.equal(candidate.value,"/A");assert.equal(aux.value,"/data");assert(feedback.hidden);
  candidate.value="/B";candidate.onchange({target:candidate});assert.equal(env.value,"/B");
  edit("environment-prefix","relative");assert.equal(candidate.value,"");
  edit("environment-data","/next");await submit("setup-paths");
  assert.match(feedback.textContent,/绝对路径.*未保存/);assert(feedback.classes.has("error"));
  edit("environment-prefix","/B");assert.equal(candidate.value,"/B");
  await click("setup-extensions");edit("ext-yolo-dir","/draft");
  await click("setup-basic");assert.equal(env.value,"/B");assert.equal(aux.value,"/next");
  candidates=["/A"];await click("setup-refresh");
  assert.equal(candidate.value,"");assert.equal(env.value,"/B");assert.equal(aux.value,"/next");
  failure="environment";await click("setup-refresh");
  assert.match(feedback.textContent,/检测失败/);assert.equal(aux.value,"/next");
  candidates.push("/B");await click("setup-refresh");assert.equal(candidate.value,"/B");

  // Reverting a field to its old value during save is still a new edit.
  pause="environment/profile";await submit("setup-paths");
  assert.equal(dialog["aria-busy"],"true");edit("environment-data","/data");
  await complete();assert.equal(data,"/next");assert.equal(aux.value,"/data");
  assert.match(feedback.textContent,/已保存提交时.*未保存/);
  await click("setup-verify");assert.equal(aux.value,"/data");
  await submit("setup-paths");assert.equal(data,"/data");
  assert.doesNotMatch(feedback.textContent,/基础环境路径未保存/);
  edit("environment-data","");
  active={plan:{title:"准备环境"},state:{status:"running",stage:"处理中"},log:"进行中"};
  await click("setup-refresh");assert(!($("setup-job").hidden));assert.equal(aux.value,"");
  active=null;await pollTick();await tick();assert($("setup-job").hidden);
  assert.equal(aux.value,"");assert.match(feedback.textContent,/未保存/);

  // Bundle, manual paths and basic profile have separate acknowledgements.
  await click("setup-extensions");assert.equal($("ext-yolo-dir").value,"/draft");
  edit("ext-directory","/bundle");await submit("ext-bundle");
  assert.equal($("ext-directory").value,"/bundle");assert.equal($("ext-yolo-dir").value,"/draft");
  assert.equal($("ext-yolo-python").value,"/bundle/python");
  edit("ext-matchcrater","/match");await click("setup-refresh");assert.equal($("ext-matchcrater").value,"/match");
  pause="environment/extensions";await submit("ext-paths");edit("ext-matchcrater","/new");await complete();
  assert.equal(bindings.matchcrater,"/match");assert.equal($("ext-matchcrater").value,"/new");
  assert.match(feedback.textContent,/扩展组件路径未保存/);
  await click("ext-reset");assert.equal($("ext-matchcrater").value,"");assert.equal($("ext-yolo-dir").value,"");
  await click("setup-basic");assert.equal(aux.value,"");assert.match(feedback.textContent,/基础环境路径未保存/);

  // Closing discards only local edits. A late read cannot overwrite another opening.
  pause="environment";await click("setup-refresh");dialog.close();
  prefix="/A";data="/new-profile";await window.setupUI.open();
  assert.equal(aux.value,data);assert.equal(env.value,prefix);assert(feedback.hidden);
  edit("environment-data","/local-edit");await complete();
  assert.equal(aux.value,"/local-edit");assert.equal(candidate.value,"/A");
  dialog.close();await window.setupUI.open();assert.equal(aux.value,data);assert(feedback.hidden);
  const exact="/A  ";
  candidates.push(exact);await click("setup-refresh");
  edit("environment-prefix",exact);assert.equal(candidate.value,exact);
  edit("environment-data","/ISISDATA ");await submit("setup-paths");
  assert.equal(prefix,exact);assert.equal(data,"/ISISDATA ");
  await click("setup-extensions");edit("ext-directory","/科学 扩展  ");await submit("ext-bundle");
  assert.equal(directory,"/科学 扩展  ");
  edit("ext-matchcrater","/MatchCrater ");edit("ext-yolo-dir","/模型  ");await submit("ext-paths");
  assert.equal(bindings.matchcrater,"/MatchCrater ");assert.equal(bindings.yolo_dir,"/模型  ");
  console.log("setup paths, drafts, late responses and background refresh passed");
})().catch(error=>{console.error(error);process.exitCode=1;});

