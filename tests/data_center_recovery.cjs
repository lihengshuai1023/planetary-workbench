// Drive actual data-centre buttons with delayed local API responses and a controlled timer.
"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const code=fs.readFileSync("planetary_workbench/web/data-center.js","utf8");
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const defer=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};
const sources={roots:[],imports:{missions:[]},cache:{missions:[]}};
const ready={status:"ready",plan:{options:{stage:"camera",online:false},files:[],blockers:[],warnings:[],
  scenes:[],image_count:1,download_count:0}};
function ui(api){
  const nodes={},timers=new Set(),failures=[];
  class Element{
    constructor(text="",value=""){
      this.value=value;this.textContent=text;this.children=[];this.classList={toggle(){},add(){}};
      this.dataset={};this.checked=this.disabled=this.hidden=this.open=false;
    }
    append(...items){this.children.push(...items);}
    add(item){this.append(item);}
    replaceChildren(...items){this.children=items;}
    get firstChild(){return this.children[0];}
    get lastChild(){return this.children.at(-1);}
    prepend(item){this.children.unshift(item);}
    querySelector(){return new Element();}
    querySelectorAll(){return [];}
    createTHead(){return this;}
    createTBody(){return this;}
    insertRow(){return this;}
    closest(){return this;}
    showModal(){this.open=true;}
    close(){this.open=false;}
    reset(){} setAttribute(){}
  }
  const $=key=>nodes[key]??=new Element(),dc=id=>$("dc-"+id),aux=id=>$("aux-"+id);
  $("workspace").dataset.view="data-center";
  const files=$("files");files.dataset.dc="files";
  const ctx={$,window:{},api,current:{id:"task"},catalogPage:{selected:1,total:1},selectionPending:false,
    document:{querySelectorAll:()=>[files]},Node:Element,Option:Element,node:(tag,text)=>new Element(text),
    fail:e=>failures.push(e.message),status(){},setTimeout(fn){timers.add(fn);return fn;},clearTimeout:fn=>timers.delete(fn)};
  vm.runInNewContext(code,ctx);
  const tick=async()=>{const fn=timers.values().next().value;assert.ok(fn,"pending progress read");timers.delete(fn);fn();await flush();};
  ctx.window.dataCenter.open();
  return {dc,aux,files,ctx,tick,timers,failures};
}

async function productionKernels(){
  const {aux,ctx,failures}=ui(async path=>path==="data/sources"?sources:{status:"idle"});
  await flush();
  const input={ids:["image-A","image-B"],mode:"stereo_dom"};
  ctx.window.productionUI={auxiliaryInputs:()=>input};
  ctx.window.workbenchView={show:page=>{
    assert.equal(page,"data-center");
    ctx.window.dataCenter.open();
  }};
  aux("online").checked=true;
  ctx.window.dataCenter.openProductionKernels();
  await flush();
  assert.equal(aux("input").value,"production");
  assert.equal(aux("stage").value,"spice");
  assert(!aux("online").checked&&!aux("check").disabled);
  assert.match(aux("hint").textContent,/已选 2 景.*只检查本地/);
  assert.deepEqual(failures,[]);
}

async function productionSpace(){
  const events=[],previews=[],late=defer();
  let delay=false;
  const item={id:"cache",name:"a",path:"/cache/a",estimated_bytes:20};
  const listing={items:[item],count:1,suggested_bytes:20,scratch_count:1,
    scratch:[{...item,id:"temp",name:"b",path:"/tmp/b",task_names:["其他任务"]}]};
  const {dc,ctx,failures}=ui(async(path,method,body)=>{
    switch(path){
      case "data/sources": return sources;
      case "tasks/task/auxiliary": return {status:"idle"};
      case "data/refresh": return {};
      case "data/history": return [];
      case "data/page": return {summary:{settings:{},warnings:[],total:2,by_kind:[],by_task:[]},
        facets:{tasks:[{id:"other",name:"其他任务"}]}};
      case "data/recommendations": return delay?late.promise:listing;
      case "data/preview":
        previews.push(Array.from(body.ids));
        return {eligible_count:1,protected_count:0,items:[{id:body.ids[0],eligible:true,task_ids:["other"]}]};
      default: events.push(["unexpected",path]);throw Error(path);
    }
  });
  await flush();
  const {window,$}=ctx,center=window.dataCenter;
  window.workbenchView={show(page){
    $("workspace").dataset.view=page;
    if(page==="data-center")center.open();
    else {center.close();events.push(["view",page]);}
  }};
  window.productionUI={showRun:run=>events.push(["run",run])};
  window.computeUI={showOrder:(id,run)=>events.push(["order",id,run])};
  const job={task_id:"task",id:"queue",run_id:"queued"};
  center.openSpace(job);await flush();
  assert(!dc("return-order").hidden&&dc("production-space").hidden);
  center.openProductionSpace(null);await flush();
  assert(dc("return-order").hidden&&!dc("production-space").hidden&&!dc("space").hidden);
  assert.equal(dc("return-production").textContent,"返回影像处理");
  assert(dc("review").disabled&&dc("leftover-review").disabled);
  assert.deepEqual(previews,[]);
  dc("pick").onclick();await dc("review").onclick();
  assert(dc("dialog").open);dc("cancel").onclick();
  dc("leftover-pick").onclick();await dc("leftover-review").onclick();
  assert.match(JSON.stringify(dc("targets").children),/其他任务/);
  assert.deepEqual(previews,[["cache"],["temp"]]);
  dc("cancel").onclick();
  dc("return-production").onclick();assert.deepEqual(events,[["view","production-panel"]]);
  center.openProductionSpace("123456789");await flush();
  assert.match(dc("return-production").textContent,/返回运行与成果.*12345678/);
  assert(dc("review").disabled&&dc("leftover-review").disabled);
  dc("return-production").onclick();
  center.openProductionSpace("another-run");await flush();
  center.openSpace(job);await flush();
  assert(dc("production-space").hidden);
  dc("return-production").onclick();dc("return-order").onclick();
  delay=true;center.openProductionSpace("stale");
  await flush();
  ctx.current.id="changed";dc("return-production").onclick();
  delay=false;center.open();await flush();
  late.resolve({...listing,count:9});await flush();
  assert(dc("production-space").hidden&&dc("return-order").hidden);
  assert.match(dc("suggest").textContent,/^1 项/);
  assert.deepEqual(events,[["view","production-panel"],["run","123456789"],["order","queue","queued"]]);
  assert.deepEqual(failures,[]);
}

async function failedRunKernels(){
  const sent=[];
  let job={status:"idle"};
  const {aux,ctx,failures}=ui(async(path,method,body)=>{
    if(path==="data/sources")return {...sources,current:{path:"/new"}};
    if(method==="POST"){
      sent.push([path,{...body}]);
      if(path.endsWith("/plan"))job={status:"ready",plan:{...ready.plan,id:"test",options:body,
        image_count:2,files:[{relative_path:"kplo/ck",products:["A"],size:10}],download_count:1,bytes:10}};
      else job={...job,status:"done",message:"已核验并启用",result:{current:"/new",changed:true}};
    }
    return job;
  });
  await flush();
  const {window}=ctx;
  const run={task_id:"task",id:"failed01",revision:1,status:"failed",snapshot:{options:{mode:"camera"},
    steps:[["spiceinit"],["campt"],["spiceinit"]].map(tools=>({kind:"camera",tools}))}};
  ctx.current.revision=1;
  let loaded,confirmed=false;
  ctx.confirm=()=>confirmed;
  window.productionUI={auxiliaryInputs:()=>({ids:["unrelated"]}),invalidate(){},restoreCamera:r=>{loaded=r;}};
  window.workbenchView={show:page=>{assert.equal(page,"data-center");window.dataCenter.open();}};
  window.dataCenter.openRunKernels(run,true);await flush();
  assert.equal(aux("input").value,"failed");assert.equal(aux("stage").value,"spice");
  assert(aux("stage").disabled&&aux("online").checked&&!aux("apply").hidden);
  assert.match(aux("hint").textContent,/已选 2 景.*failed01/);
  assert.deepEqual(sent,[["tasks/task/auxiliary/plan",{stage:"spice",online:true,run_id:"failed01"}]]);
  aux("apply").onclick();assert.equal(sent.length,1);
  confirmed=true;aux("apply").onclick();await flush();
  assert.deepEqual(sent[1],["tasks/task/auxiliary/apply",{id:"test",confirm:true}]);
  await aux("detail").firstChild.lastChild.onclick();
  assert.equal(loaded,run);
  window.dataCenter.openRunKernels(run,false);await flush();
  assert.equal(sent[2][1].online,false);
  aux("input").value="production";aux("input").onchange();
  assert.ok(aux("job").hidden&&!aux("online").checked);
  ctx.current.id="another";window.dataCenter.open();await flush();
  assert.ok(aux("failed").hidden&&aux("job").hidden);
  assert.deepEqual(failures,[]);
}

async function delayedImport(){
  const first=defer(),job=defer(),copy=defer();
  const {aux,failures}=ui(async path=>path==="data/sources"?first.promise:path==="data/import"?copy.promise:job.promise);
  aux("file").value="/one.csv";aux("relative").value="kplo/calibration/one.csv";
  aux("import").onclick();
  aux("file").value="/two.csv";aux("relative").value="kplo/calibration/two.csv";
  copy.resolve({...sources,imports:{path:"/imports",missions:["kplo"]},imported:"/imports/one.csv"});
  await flush();
  const result={file:aux("file").value,relative:aux("relative").value};
  first.resolve(sources);job.resolve(ready);await flush();
  assert.deepEqual({...result,lines:aux("sources").children.length,hidden:aux("job").hidden},
                   {file:"/two.csv",relative:"kplo/calibration/two.csv",lines:2,hidden:true});
  assert.deepEqual(failures,[]);
}

async function progress(){
  let reads=0,posts=0;
  const {aux,tick,timers,ctx}=ui(async(path,method)=>{
    if(path==="data/sources")return sources;
    if(method==="POST"){posts++;return {status:"running"};}
    reads++;
    if(reads===1)return {status:"idle"};
    if(reads===2)return {status:"running",run_id:"run"};
    if(reads===3||reads===5)throw Error("temporary error");
    return ready;
  });
  await flush();aux("check").onclick();await flush();
  await tick();
  assert.ok(aux("check").disabled&&timers.size===1,"retry only the progress read");
  await tick();
  assert.equal(posts,1);assert.equal(aux("check").disabled,false);
  assert.match(aux("status").textContent,/本地可复用/);
  aux("check").onclick();await flush();
  assert.ok(aux("check").disabled&&timers.size===1,"retry first status read after accepted submission");
  ctx.window.dataCenter.close();assert.equal(timers.size,0);
}

async function exactPaths(){
  const calls=[],pending=defer();
  const {aux}=ui(async(path,method,body)=>{
    if(method==="POST"){
      calls.push({...body});
      if(path==="data/import")return pending.promise;
      return sources;
    }
    return path==="data/sources"?sources:ready;
  });
  await flush();
  const file="/本地文件/辅助数据 50%.csv  ",relative="kplo/calibration/one.csv ";
  aux("root").value="/月面  ";aux("add").onclick();await flush();
  aux("file").value=file;aux("relative").value=relative;aux("import").onclick();
  aux("file").value=file.trim();aux("relative").value=relative.trim();
  pending.resolve({...sources,imported:"/imports/one.csv"});await flush();
  assert.deepEqual(calls,[{path:"/月面  "},{path:file,relative_path:relative}]);
  assert.equal(aux("file").value,file.trim());assert.equal(aux("relative").value,relative.trim());
}

async function filter(){
  const old=defer(),result={summary:{settings:{},warnings:[],total:2},
    facets:{tasks:[],kinds:[],categories:[],instruments:[],stages:[]},
    items:[],limit:50,offset:0,matched:1,cleanup_counts:{cache:1}};
  let ids=[];
  const {dc,files}=ui(async(path,method,body)=>{
    if(path==="data/sources")return sources;
    if(path==="data/page"){
      if(!body.include_ids)return result;
      return body.q==="old"?old.promise:{...result,matches:[["latest","cache"]]};
    }
    if(path==="data/preview"){
      ids=Array.from(body.ids);
      return {eligible_count:1,protected_count:0,items:[]};
    }
    return {status:"idle"};
  });
  files.onclick();await flush();
  dc("q").value="old";dc("q").oninput();dc("select-matches").onclick();
  dc("q").value="latest";dc("q").oninput();
  old.resolve({...result,matches:[["previous","cache"]]});await flush();
  assert.ok(dc("preview").disabled);assert.match(dc("count").textContent,/已选 0/);
  dc("select-matches").onclick();await flush();dc("preview").onclick();await flush();
  assert.deepEqual(ids,["latest"]);
}

async function batch(warning=false){
  let pending=Array.from({length:500},(_,n)=>["cache"+n,"cache"]);
  pending.push(["sidecar","companion"]);
  const summary={settings:{},warnings:[],total:501},facets={tasks:[],kinds:[],categories:[],instruments:[],stages:[]};
  let executed=0,previews=0;
  const {dc,files}=ui(async(path,method,body)=>{
    if(path==="data/sources")return sources;
    if(path==="data/page")return {summary,facets,offset:0,limit:50,matched:pending.length,items:[],
      matches:pending,cleanup_counts:{cache:pending.length?500:0}};
    if(path==="data/preview"){
      previews++;
      assert.equal(body.ids.length,500);
      return {eligible_count:500,protected_count:0,items:[],token:String(previews)};
    }
    if(path==="data/execute"){
      if(body.token==="1")throw Error("清理预览已失效");
      const items=pending.slice(0,500).map(([id])=>({id,status:"removed",eligible:true}));
      pending=[];executed++;
      return {items,removed_count:500,skipped_count:0,refresh_warning:warning?"索引不可用":undefined};
    }
    return {status:"idle"};
  });
  files.onclick();await flush();dc("select-matches").onclick();await flush();
  dc("preview").onclick();await flush();await dc("confirm").onclick();
  assert.equal(executed,0);assert.ok(dc("confirm").hidden&&!dc("repreview").hidden);
  dc("repreview").onclick();await flush();await dc("confirm").onclick();
  assert.equal(executed,1);assert.match(dc("title").textContent,/清理记录/);
  if(warning){
    assert.match(dc("dialog-note").textContent,/索引不可用/);
    dc("dialog-note").lastChild.onclick();await flush();
    assert.equal(executed,1);
  }else{
    assert.ok(dc("next-batch").hidden,"companion already removed with tile");
    assert.doesNotMatch(dc("explain").textContent,/另有/);
  }
}

(async()=>{
  for(const test of [productionSpace,productionKernels,failedRunKernels,delayedImport,exactPaths,progress,filter,batch,()=>batch(true)]){
    try{await test();}catch(error){console.error(error);process.exitCode=1;}
  }
  if(!process.exitCode)console.log("空间预览与返回、数据管理的导入、进度重试、筛选及分批清理验证通过");
})();
