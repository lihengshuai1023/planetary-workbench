"use strict";
// In-memory queue. Inject delayed replies without a browser or a live compute node.
const assert=require("node:assert/strict");
const els=new Map(),calls=[],timers=new Map();
const element=(tag,textContent="")=>({
  tag,textContent,children:[],dataset:{},classList:{toggle(){},remove(){},add(){}},
  set id(v){els.set(v,this);},setAttribute(k,v){this[k]=v;},focus(){},closest(){return null;},
  scrollIntoView(){this.scrolled=true;},
  append(...kids){this.children.push(...kids);},prepend(...kids){this.children.unshift(...kids);},
  replaceChildren(...kids){this.children=kids;},add(k){this.children.push(k);},
  querySelector(){return this.inner||=element("div");},querySelectorAll(){return [];},
  showModal(){this.open=true;},close(){this.open=false;},click(){if(!this.disabled)return this.onclick();}
});
const el=id=>els.get(id);
for(const key of ["cq-dialog","cq-fields","cq-close","cq-back","cq-form","cq-config","cq-run","cq-hold","cq-filter",
  "cq-refresh","cq-message","cq-host","cq-list","cq-others","cq-pressure","cq-summary","cq-toolbar","cq-count",
  "cq-title","cq-description","cq-detail","cq-alert","cq-pending","cq-ok","compute-panel","cc-dialog","cc-close",
  "cc-clear","cc-save","cc-form","cc-presets","cc-load","cc-versions","cc-subtitle","cc-track","cc-end","cc-stages",
  "cc-hint","cc-check"])els.set(key,element("div"));
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const pending=()=>{
  let resolve,reject;
  const promise=new Promise((res,rej)=>{resolve=res;reject=rej;});
  return {resolve,reject,promise};
};
const action=(name,box=el("cq-list"))=>box.dataset.act===name?box:box.children.map(v=>action(name,v)).find(Boolean);
const visible=()=>el("cq-dialog").open;
const submit=()=>el("cq-form").onsubmit({preventDefault(){}});
const pause={west:pending(),east:pending(),slow:pending(),link:pending()};
const route={transport:"ssh",alias:"lab",identity:"test",retry_scope:"approved",reuse_limit:9000,
  label:"融合",files:1,volume:8000,signature:"abc",protocol:10};
const runtime={python:"p",gdal:"g",proj:"s",numpy:"n",scipy:"r"};
const recipe={stages:[{mode:"dom_fusion",settings:{}}],output_shape:[1,2],estimated_mib:2};
const fusion={hash:"f".repeat(64),chain:{stages:[{mode:"terrain_fusion",settings:{
  min_points:1,conflict_m:15,min_angle:12,maximum_sigma:8}}],output_shape:[40,50],estimated_mib:120}};
let quoted=fusion,submitted;
const config={parallel:2,cpu:4,ram_mib:4096,ram_keep_mib:4096,disk_keep_mib:4096};
const job=id=>({id:"job-"+id,task_id:id,status:id==="node"?"held":"running",attempts:4,engine:"production",order_stamp:"stamp-"+id,
  info:{title:id,token:"token",summary:"test",steps:5,node:"融合",revision:1,follow:["dom_fusion"]},
  created_at:"2026-12-21",completed:0,priority:1,resources:{cpu:2,ram_mib:2048,scratch_mib:2048},remote:id==="node"?route:null,
  ...(id==="link"?{status:"linking",chain:recipe}:{}),
  ...(id==="legacy"?{status:"held",remote:{protocol:3},node_review:true,
    info:{title:id,token:"token",summary:"test",steps:5,revision:1}}:{})});
let save=pending(),check=pending(),nodeSave=pending();
Object.assign(global,{
  window:global,current:{id:"west"},$:el,node:element,document:{activeElement:element("body")},Option:class{},
  setTimeout(fn,ms){timers.set(fn,ms);return fn;},clearTimeout(key){timers.delete(key);},
  status(s){calls.push({status:s});},
  async api(url,method,data){
    const [,id,,op]=url.split("/");
    calls.push({op,id,data});
    if(op==="quote")return {info:{title:"两对 DEM",revision:1,task_name:"test",steps:3,token:"dem",
      minimum:{cpu:1,ram_mib:1024,scratch_mib:1024,gpu:false}},host:{},fusion:quoted};
    if(op==="add")return submitted||{id:"queued",task_id:id,status:"held",info:{token:"dem"},
      chain:fusion.chain,chain_approval:"checked"};
    if(!op){
      const items=id==="empty"?[]:id==="linked"?[
        {...job(id),status:"succeeded",chain:recipe,successor:"child"},
        {...job(id),id:"child",status:"held",precursor:"job-linked",manual_review:true}
      ]:id==="blocked"?[{...job(id),status:"blocked",chain:recipe,run_id:"completed"}]:[job(id)];
      return {items,active:[],totals:{},config,host:{available_mib:9999,free_mib:9999}};
    }
    if(op==="update")return pause[id].promise;
    if(op==="node_check")return check.promise;
    if(op==="node_set")return nodeSave.promise;
    if(op==="node_clear")return {};
    if(op==="chain_defaults")return {defaults:recipe,current:recipe,prior:"before"};
    if(op==="chain_check")return {recipe,hash:"checked"};
    if(op==="chain_clear"||op==="chain_save")return save.promise;
    throw Error("unexpected "+url);
  }
});
require("../planetary_workbench/web/compute_chain.js");
require("../planetary_workbench/web/compute.js");
async function open(id){
  current.id=id;computeUI.reset();computeUI.open();await tick();
  assert.equal(el("cq-message").textContent,"");
}
const event={preventDefault(){}};
const updates=()=>calls.filter(r=>r.op==="update");
const expire=()=>{
  const timersToRun=[...timers].filter(([,delay])=>delay===15000);
  assert.equal(timersToRun.length,1);
  for(const [fn] of timersToRun){timers.delete(fn);fn();}
};
(async()=>{
  let destination,focused;
  global.workbenchView={show:id=>{destination=id;},showResults:()=>{destination="results-panel";},queueAttention(){}};
  global.catalogPage={total:0};
  els.set("prod-runs",{options:[]});
  els.set("catalog-import",{focus(){focused=true;}});
  await open("empty");
  const prepare=()=>el("cq-empty").children.at(-1).children[0];
  prepare().click();assert.equal(destination,"input-panel");assert.ok(focused);
  el("cq-results").click();assert.equal(destination,"results-panel");
  els.delete("cq-empty");catalogPage.total=2;await open("empty");
  prepare().click();assert.equal(destination,"production-panel");
  await open("west");
  const oldRow=action("pause");
  oldRow.click();oldRow.click();
  assert.equal(updates().length,1);
  assert.equal(updates()[0].data.attempt,4);
  await open("east");
  oldRow.click();
  action("pause").click();
  assert.deepEqual(updates().map(c=>c.id+"/"+c.data.id),["west/job-west","east/job-east"]);
  pause.west.reject(Error("西区旧回执"));await tick();
  action("pause").click();
  assert.equal(updates().length,2,"西区旧回执不应解锁东区的重复提交");
  assert.ok(!el("cq-message").textContent.includes("旧回执"));
  pause.east.resolve();await tick();
  await open("slow");
  action("pause").click();
  expire();
  assert.match(el("cq-message").textContent,/回执/);
  action("cancel").click();assert.ok(visible());
  assert.match(el("cq-title").textContent,/取消/);
  el("cq-back").click();
  pause.slow.resolve();await tick();
  assert.match(el("cq-message").textContent,/回执/);
  await open("link");
  assert.equal(action("pause").textContent,"暂停接续");
  action("cancel").click();
  assert.match(el("cq-title").textContent,/停止接续/);
  el("cq-back").click();
  action("pause").click();
  assert.deepEqual(updates().at(-1).data,{id:"job-link",action:"pause",attempt:4,order_stamp:"stamp-link"});
  pause.link.resolve();await tick();
  await open("blocked");
  assert.ok(action("output")&&action("cancel")&&action("continue"));
  action("continue").click();
  assert.match(el("cq-description").textContent,/自动排队运行/);
  el("cq-back").click();
  await open("linked");
  el("cq-filter").value="done";el("cq-filter").onchange();
  assert.match(action("successor").textContent,/待复核/);
  action("successor").click();
  assert.equal(el("cq-filter").value,"all");
  assert.ok(el("cq-list").children.find(x=>x.dataset.id==="child").scrolled);
  assert.ok(el("cq-run").disabled);
  await open("node");
  action("location").click();
  assert.equal(el("cq-node-reuse").checked,true);
  el("cq-alias").value="different";el("cq-alias").oninput();
  assert.equal(el("cq-node-reuse").checked,false,"换节点必须单独授权");
  el("cq-back").click();
  action("location").click();
  const request=submit();
  assert.equal(calls.at(-1).op,"node_check");
  assert.equal(calls.at(-1).data.reuse,true);
  check.resolve({route,required:8000,free:9999,receiving_limit:2000,credit:900,layers:"一层",names:["a.tif"],runtime,approval:"fresh"});
  await request;
  assert.equal(el("cq-title").textContent,"确认远程传输范围");
  const apply=submit();
  assert.equal(el("cq-back").disabled,true);
  assert.equal(calls.at(-1).op,"node_set");
  assert.equal(calls.at(-1).data.approval,"fresh");
  assert.equal(calls.at(-1).data.reuse,true);
  nodeSave.resolve();await apply;
  assert.ok(!visible());
  action("chain").click();await tick();
  assert.ok(!el("cc-clear").disabled);
  const clearing=el("cc-clear").click();
  el("cc-dialog").oncancel(event);
  assert.ok(el("cc-dialog").open&&el("cc-close").disabled);
  el("cc-form").onsubmit(event);
  assert.equal(calls.at(-1).op,"chain_clear");
  save.resolve();await clearing;
  assert.equal(calls.filter(c=>c.status==="已移除后续步骤").length,1);
  assert.equal(el("cc-dialog").open,false);
  save=pending();
  action("chain").click();await tick();
  el("cc-form").onsubmit(event);await tick();
  const saving=el("cc-save").click();
  assert.equal(calls.at(-1).op,"chain_save");
  assert.equal(calls.at(-1).data.hash,"checked");
  assert.ok(el("cc-close").disabled);
  save.reject(Error("模拟保存失败"));await saving;
  assert.ok(!el("cc-close").disabled&&el("cc-dialog").open);
  assert.match(el("cc-hint").textContent,/模拟保存失败/);
  save=pending();
  el("cc-form").onsubmit(event);await tick();
  const late=el("cc-save").click();
  expire();
  assert.equal(el("cc-close").textContent,"停止等待");
  el("cc-close").click();
  await open("west");
  const before=calls.length;
  save.resolve();await late;
  assert.equal(calls.length,before,"旧任务的延迟保存回执不应刷新当前页或显示成功");
  check=pending();
  await open("node");
  action("location").click();
  const old=submit();
  el("cq-back").click();await open("east");
  check.resolve({route});await old;
  assert.ok(!visible(),"旧节点检查不应在新任务弹出确认");
  assert.equal(calls.filter(c=>c.op==="node_set").length,1);
  await open("legacy");
  assert.ok(!action("start"));
  assert.ok(action("location"),"需要重新确认却缺少节点说明的旧作业必须可切回本机");
  const words=box=>box.textContent+box.children.map(words).join("");
  assert.doesNotMatch(words(el("cq-list")),/NaN|undefined/);
  action("location").click();
  assert.equal(el("cq-location").value,"local");
  assert.equal(el("cq-location").children.length,1);
  assert.doesNotMatch(el("cq-description").textContent,/undefined/);
  const saves=calls.filter(c=>c.op==="node_clear").length;
  el("cq-back").click();
  assert.equal(calls.filter(c=>c.op==="node_clear").length,saves);
  action("location").click();await submit();
  assert.deepEqual(calls.filter(c=>c.op==="node_clear").at(-1).data,{id:"job-legacy",order_stamp:"stamp-legacy"});
  for(const c of calls.filter(c=>["node_check","node_set","update"].includes(c.op)))
    assert.equal(c.data.order_stamp,"stamp-"+c.id);
  const screens=[];
  global.workbenchView={show:id=>screens.push(id),queueAttention(){}};
  const pair={hash:"dem",options:{mode:"dem",camera_solution:{id:"same-camera"},output_scope:"images",resolution_m:5,
    pairs:[{left:"a",right:"b"},{left:"c",right:"b",backup_for:0}]}};
  const enqueue=()=>computeUI.addFused(pair);
  const recorded=op=>calls.filter(c=>c.op===op);
  const previousUpdates=updates().length;
  quoted=undefined;
  await enqueue();
  assert.ok(el("cq-ok").hidden);
  assert.match(el("cq-description").textContent,/未能确认/);
  el("cq-back").click();quoted=fusion;
  await enqueue();
  assert.deepEqual(recorded("quote").at(-1).data,{engine:"production",payload:pair,fuse_dem:true});
  assert.match(el("cq-description").textContent,/主对 1 · 备用 1.*40 × 50/);
  assert.match(el("cq-description").textContent,/按影像范围输出 · 5 m\/像元/);
  assert.match(el("cq-description").textContent,/自动融合.*暂停接续/);
  assert.match(el("cq-description").textContent,/冲突阈值 15 m · 不补洞/);
  el("cq-back").click();assert.equal(recorded("add").length,0);
  await enqueue();await submit();
  assert.equal(recorded("add").length,1);
  assert.equal(recorded("add")[0].data.fusion_hash,fusion.hash);
  assert.equal(recorded("add")[0].data.fuse_dem,true);
  assert.deepEqual(screens,["compute-panel"]);
  assert.match(calls.at(-1).status,/融合已入队/);
  submitted={id:"other",task_id:"legacy",status:"held",info:{token:"dem"}};
  await enqueue();await submit();
  assert.match(calls.at(-1).status,/未能确认/);
  const lateAdd=pending();submitted=lateAdd.promise;
  await enqueue();
  const sent=submit();
  await open("east");
  lateAdd.resolve({id:"late"});await sent;
  assert.equal(screens.length,2,"迟到的入队回执不能切换新任务");
  assert.equal(updates().length,previousUpdates,"入队不能代替确认启动");
  console.log("Queue task isolation, pending confirmations and atomic DEM fusion preview passed");
})().catch(e=>{console.error(e);process.exitCode=1;});
