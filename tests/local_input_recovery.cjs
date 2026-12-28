// 离线检查异步导入、底图服务不可用和确认时空间下降。只运行实际界面脚本，不启动服务。
"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const source=name=>fs.readFileSync("planetary_workbench/web/"+name+".js","utf8");
const app=source("app");
function part(begin,end){
  const i=app.indexOf(begin),j=app.indexOf(end,i);
  assert(i>=0&&j>i,begin);
  return app.slice(i,j);
}
function fixture(){
  const items={};
  class Element{
    constructor(){
      this.dataset={};this.value=this.textContent="";
      this.open=this.hidden=this.disabled=this.readOnly=this.checked=false;
      this.classList={toggle(){}};
    }
    addEventListener(type,action){this[type]=action;}
    append(){} replaceChildren(){} setAttribute(){} removeAttribute(){}
    focus(){items.focus=this;}
    showModal(){this.open=true;}
    close(){this.open=false;}
    querySelector(selector){return $(selector);}
    querySelectorAll(selector){
      if(selector==="button")return [$("dependency-space"),$("dependency-execute")];
      return [$("submit"),$("file"),$("directory")];
    }
  }
  const $=id=>items[id]??=new Element();
  const ctx=vm.createContext({$,node:()=>new Element(),fail(){},status(){},window:{},humanBytes:n=>n+" B"});
  return {ctx,$,items};
}

async function copyExample(){
  const {ctx,$}=fixture(),jobs=[],selections=[];
  const dialog=$("catalog-dialog"),field=$("catalog-path"),copy=$("catalog-copy");
  const example=$("catalog-path-example").textContent="/data/月球南极/第一批 影像/map.tif";
  copy.getClientRects=()=>dialog.open?[{}]:[];
  for(const id of ["dem-path","location-path","lx-path","aux-file"])$(id).closest=()=>({after(){}});
  Object.assign(ctx,{current:{id:"A"},taskTicket:1,
    navigator:{clipboard:{writeText:text=>new Promise((ok,no)=>jobs.push({text,ok,no}))}},
    document:{createRange:()=>({selectNodeContents(code){this.text=code.textContent;}})}});
  ctx.window.getSelection=()=>({removeAllRanges(){},addRange(range){selections.push(range.text);}});
  vm.runInContext(part("function pathHint",'$("catalog-export").addEventListener'),ctx);
  function edit(path){
    field.value=path;field.oninput({});field.input?.({});
  }
  const open=()=>$("catalog-import").click();
  open();edit("/我的影像 A");
  const old=copy.onclick();dialog.close();open();
  jobs[0].ok();await old;
  assert.equal(copy.textContent,"复制示例","同一目录重开后不得显示旧成功回执");
  const late=copy.onclick();edit("/B");edit("/我的影像 A");
  jobs[1].no();await late;
  assert.deepEqual(selections,[],"即使输入改回原值也不选中旧示例");
  const first=copy.onclick(),second=copy.onclick();
  jobs[3].no();await second;assert.equal(copy.textContent,"请按 Ctrl+C");
  jobs[2].ok();await first;assert.equal(copy.textContent,"请按 Ctrl+C");
  assert.deepEqual(selections,[example]);
  edit("/输入 B");assert.equal(copy.textContent,"复制示例");
  const stale=copy.onclick(),fresh=copy.onclick();
  jobs[5].ok();await fresh;jobs[4].no();await stale;
  assert.equal(copy.textContent,"已复制");assert.deepEqual(selections,[example]);
  const closing=copy.onclick();dialog.close();jobs[6].no();await closing;
  assert.deepEqual(selections,[example],"关闭窗口后旧拒绝回调不得选中文字");
  open();const away=copy.onclick();ctx.taskTicket++;jobs[7].ok();await away;
  assert.equal(copy.textContent,"复制示例");
  ctx.window.getSelection=()=>null;
  const denied=copy.onclick();jobs[8].no();await denied;
  assert.match(copy.textContent,/手动复制/);
  assert.equal(field.value,"/输入 B");assert(jobs.every(job=>job.text===example));
}

async function imports(){
  const {ctx,$,items}=fixture(),jobs=[],updates=[];
  Object.assign(ctx,{current:{id:"A"},catalogQuery:"",catalogConditions:{},catalogOffset:0,catalogPage:{total:1},
    api:(path,method,body)=>new Promise((resolve,reject)=>jobs.push({path,method,body,resolve,reject})),
    loadCatalog:async()=>updates.push("refresh "+ctx.current.id)});
  ctx.window.controlUI={catalogAdded:id=>updates.push("added "+id),focusCatalog:id=>updates.push("focused "+id)};
  vm.runInContext(part("function pathHint","function offerPathExample")+
    part("function catalogReply",'$("catalog-export").addEventListener'),ctx);
  const dialog=$("catalog-dialog"),field=$("catalog-path"),result=$("catalog-result");
  const open=()=>$("catalog-import").click(),submit=()=>$("catalog-form").submit({preventDefault(){}});
  const success={added:1,linked:1,updated:0,unchanged:0,examined:1,errors:[]};
  const busy=value=>{
    for(const el of [$("submit"),$("file"),$("directory"),$("catalog-recursive")])assert.equal(el.disabled,value);
    assert.equal(field.readOnly,value);
  };
  $("workspace").dataset.view="input-panel";
  open();field.value="/a";$("catalog-recursive").checked=true;
  const a=submit();busy(true);dialog.close();
  ctx.current={id:"B"};field.value="";$("catalog-recursive").checked=false;
  open();busy(false);assert.equal(result.textContent,"");
  field.value="/b";const b=submit();
  jobs[0].resolve(success);await a;
  busy(true);assert.deepEqual(updates,[]);assert.equal(field.value,"/b");
  assert.match(result.textContent,/正在建立索引/);
  jobs[1].reject(Error("路径不存在"));await b;
  busy(false);assert(dialog.open);assert.match(result.textContent,/路径不存在/);
  const pending=submit();dialog.close();
  ctx.catalogQuery="new";ctx.catalogOffset=100;ctx.catalogConditions={instrument:"NAC"};
  $("catalog-search").value="new";open();busy(true);await submit();
  assert.equal(jobs.length,3);assert.match(result.textContent,/正在建立索引/);
  items.focus=null;jobs[2].resolve(success);await pending;
  assert(dialog.open);busy(false);assert.equal(items.focus,null);
  assert.equal(ctx.catalogOffset,100);assert.equal(ctx.catalogQuery,"new");
  assert.equal(ctx.catalogConditions.instrument,"NAC");assert.match(result.textContent,/已添加/);
  assert.deepEqual(updates,["added B","refresh B"]);
  // 旧导入确认完成后可继续操作。控制网只在原窗口成功关闭后接收焦点。
  $("workspace").dataset.view="control-panel";
  const next=submit();jobs[3].resolve(success);await next;
  assert(!dialog.open);assert.equal(ctx.catalogOffset,0);assert.equal(ctx.catalogQuery,"");
  assert.deepEqual(updates.slice(-3),["added B","refresh B","focused B"]);
  $("workspace").dataset.view="input-panel";
  open();field.value="/c";const first=submit();jobs[4].resolve(success);await first;
  assert.equal(items.focus,$("input:not(:checked)"));
  open();
  const exact="/本机/   '甲' \"乙\" 100%  ";
  // 异常粘贴、拖放和合法的首尾空格由 input_guard.cjs 覆盖。
  field.value=exact;
  const partial=submit();
  assert.equal(jobs[5].body.path,exact);
  jobs[5].resolve({...success,error_count:23,examined:24,errors:Array(20).fill("坏数据")});
  await partial;
  assert(dialog.open);assert.match(result.textContent,/异常 23 项/);assert.match(result.textContent,/仅列前 20 项/);
}

async function startup(){
  for(const failing of ["basemaps/preferences","basemaps","lunar-tiles/config","environment",null]){
    const {ctx,$}=fixture(),buttons=[$("welcome-create"),$("welcome-local"),$("welcome-search")];
    buttons.forEach(button=>button.disabled=true);
    const responses={capabilities:{version:"test",features:{},goals:{catalog:"整理"}},
      "lunar-tiles/config":{layers:[]},"basemaps/preferences":{source:"trek",opacity:1,show_grid:false},
      basemaps:[],environment:{storage:{}}};
    let loaded=false;
    Object.assign(ctx,{document:{querySelectorAll:()=>buttons,body:$("body")},basemapPoll:null,basemapCatalog:[],
      MoonMap:{Editor:class{setTrek(){} setOpacity(){} setBasemap(){} gridLayer={setVisible(){}};}},
      taskList:async()=>{loaded=true;},restoreAdvancedPanels:async()=>{},
      api:async path=>{if(path===failing)throw Error(path);return responses[path];}});
    let issue="";
    ctx.window={workbenchView:{loadNav:async()=>{}},setupUI:{async start(){},unavailable(msg){issue=msg;}}};
    vm.runInContext(part("function applyBasemap","async function saveMapDisplay")+
      part("async function initializeBasemap",'window.addEventListener("DOMContentLoaded"'),ctx);
    await ctx.start();
    assert(loaded&&buttons.every(button=>!button.disabled));
    assert.equal($("body").dataset.ready,"true");
    const mapFailed=!!failing&&failing!=="environment";
    assert.equal($("basemap-select").value,mapFailed?"none":"trek");
    assert.equal($("basemap-grid").checked,mapFailed);
    assert.equal(/重新检测环境/.test(issue),failing==="environment");
  }
}

async function basemapRecovery(){
  const {ctx,$}=fixture(),events=[];
  const map=$("basemap-select"),pick=$("basemap-prepare");
  const available={key:"2k",available:true,metadata:{url:"offline",width:2048,height:1024}};
  const notReady={key:"4k",state:"not_prepared",available:false,estimated_bytes:59*1024**2};
  let entries=[available,notReady],posts=0,offline=false;
  Object.assign(ctx,{basemapCatalog:entries,basemapPoll:null,trekConfig:{},displaySave:Promise.resolve(),
    status:(msg,err)=>events.push([msg,err]),fail:error=>events.push([error.message,true]),
    api:async(path,method)=>{
      if(method==="POST"){posts++;return {};}
      assert.equal(path,"basemaps");
      if(offline)throw Error("服务暂不可用");
      return entries;
    },editor:{setTrek(){},setOpacity(){},setBasemap(){},gridLayer:{setVisible(){}}}});
  vm.runInContext(part("function applyBasemap",'document.addEventListener("moon-basemap-state"'),ctx);
  map.value="4k";ctx.applyBasemap();
  assert(!pick.disabled&&!pick.hidden);
  assert.match($("basemap-progress").textContent,/59\.0 MiB/);
  assert.doesNotMatch($("map-note").textContent,/显示坐标网格/);
  entries=[available,{...notReady,state:"failed",error:"缓存盘空间不足"}];
  await pick.click();assert.match(events.at(-1)[0],/空间不足/);
  assert(events.at(-1)[1]&&!pick.disabled&&!$("offline-map").hidden);
  offline=true;await pick.click();assert.match(pick.textContent,/刷新状态/);
  assert(!pick.disabled);
  offline=false;entries=[available,{...available,key:"4k"}];await pick.click();
  assert.equal(posts,2,"刷新时不重复提交下载");
  assert(pick.hidden&&$("offline-map").hidden);
  assert.match(events.at(-1)[0],/已就绪/);
  map.value="none";ctx.applyBasemap();
  assert(pick.hidden&&$("basemap-strength").hidden);
}

async function setup(){
  const {ctx,$}=fixture();
  let posts=0,free=0;
  const report=()=>({storage:{free_bytes:free}});
  ctx.sessionStorage={getItem:()=>null};
  ctx.fetch=async(url,options)=>{
    if(options.method==="GET")return {ok:true,headers:{get:()=>"application/json"},json:report};
    posts++;
    return {ok:false,status:400,json:async()=>({error:"补齐失败",space_issue:{free_bytes:free,minimum_free_bytes:1000}})};
  };
  vm.runInContext(source("record-json"),ctx);
  vm.runInContext(part("async function api(","function status(")+source("setup"),ctx);
  const ui=ctx.window.setupUI;
  ui.badge(report());
  ui.storage({free_bytes:1500,storage_warning:"低于预警值"});
  assert(!$("environment-note").hidden);
  ui.reviewPlan({id:"example",minimum_free_bytes:1000});
  const confirm=$("dependency-execute"),retry=$("dependency-space"),error=$("dependency-error");
  assert(!confirm.hidden&&retry.hidden); // 自定义预警值不能替代计划的硬门槛。
  await confirm.onclick();
  assert(confirm.hidden&&!retry.hidden);assert.match(error.textContent,/未开始安装.*还差约 1000 B/);
  await confirm.onclick();assert.equal(posts,1);
  free=700;await retry.onclick();assert.match(error.textContent,/还差约 300 B/);
  free=1200;await retry.onclick();
  assert(retry.hidden&&!confirm.hidden&&$("dependency-dialog").open);
  assert.equal(posts,1);assert(!error.textContent);
  free=600;await confirm.onclick();assert.equal(posts,2);
  assert.doesNotMatch($("dependency-note").textContent,/空间已足够/);
  ui.storage({free_bytes:600,storage_warning:null});assert($("environment-note").hidden);
  assert(confirm.hidden&&!retry.hidden);
}

function setupVersion(){
  const {ctx,$}=fixture(),code=source("setup");
  ctx.jobs={};ctx.reviewPlan=()=>{};
  vm.runInContext(code.slice(code.indexOf("let environment="),code.indexOf("function storage("))+
    code.slice(code.indexOf("function job("),code.indexOf("function poll(")),ctx);
  const plan={kind:"setup",install:true,offline:false,source_key:"old",setup_key:"steps",fingerprint:"tools"};
  const active={plan,state:{status:"failed",error:"补齐中断"},log:""};
  const current={...plan,needs_setup:true};
  ctx.job(active,current);assert(!$("setup-retry").hidden);
  ctx.job({...active,retry_issue:"缺少 stereo，请重新生成补齐计划。"},current);
  assert($("setup-retry").hidden);
  assert.match($("setup-job-note").textContent,/缺少 stereo/);
  for(const key of ["source_key","setup_key","fingerprint"]){
    ctx.job(active,{...current,[key]:"new"});
    assert($("setup-retry").hidden);
    assert.match($("setup-job-note").textContent,/补齐中断.*重新生成/);
  }
  ctx.job(active,{...current,needs_setup:false});
  assert($("setup-retry").hidden);
  assert.match($("setup-job-note").textContent,/已就绪/);
  delete plan.source_key;
  ctx.job(active,current);assert(!$("setup-retry").hidden);
}

(async()=>{
  setupVersion();
  await copyExample();await imports();await startup();await basemapRecovery();await setup();
  console.log("导入隔离、启动降级、空间预警及补齐重检通过");
})().catch(error=>{console.error(error);process.exitCode=1;});
