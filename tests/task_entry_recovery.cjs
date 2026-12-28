// 只在内存中运行工作台的事件处理代码。延迟读取、删除及导出均不连接真实服务。
"use strict";
const assert=require("node:assert/strict"),vm=require("node:vm"),fs=require("node:fs");
const src=file=>fs.readFileSync("planetary_workbench/web/"+file+".js","utf8"),app=src("app");
function part(start,end,text=app){
  const i=text.indexOf(start),j=text.indexOf(end,i);
  assert(i>=0&&j>i,start);
  return text.slice(i,j);
}
function deferred(){
  let resolve,reject;
  const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});
  return {promise,resolve,reject};
}
const tick=()=>new Promise(r=>setImmediate(r)),noop=()=>{},task=id=>({id,name:id,revision:1,region:null});
function fixture(){
  const elements={},downloads=[];
  class Element{
    constructor(id){Object.assign(this,{id,value:"",textContent:"",classList:{toggle:noop},children:[],open:false,disabled:false});}
    addEventListener(type,action){this[type==="close"?"onclose":type]=action;}
    append(...items){this.children.push(...items);}
    querySelector(s){return s==="input:invalid"?null:$(s);}
    querySelectorAll(){return [];}
    replaceChildren(...items){this.children=items;} setAttribute(){} remove(){} focus(){} select(){} scrollIntoView(){}
    showModal(){this.open=true;}
    close(){this.open=false;this.onclose?.();}
    click(){downloads.push(this.download);}
  }
  const $=id=>elements[id]??=new Element(id);
  const ctx=vm.createContext({$,node:(tag,textContent="")=>Object.assign(new Element(tag),{textContent}),
    window:{workbenchView:{open:noop,finishOpen:noop,list:noop,studyActions:noop,afterStudySave:noop,refreshNav:noop,show:noop}},
    document:$("document"),current:task("A"),dirty:false,saving:false,selectionPending:false,taskTicket:1,taskListTicket:0,
    pendingTaskOpen:null,editCount:0,editor:{setCatalog:noop},clone:structuredClone,picker:$("task-picker"),coordKeys:[],
    catalogSelectionControls:noop,clearOnline:noop,resetTransfers:noop,renderReferenceDem:noop,setRegion:noop,fromStored:r=>r,
    loadCatalog:noop,loadRuns:noop,loadOnlineHistory:noop,refreshTransfers:noop,loadLocations:noop,goals:{},humanBytes:String,
    fail:e=>{throw e;},status:noop,regionForm:$("region-form"),regionDialog:$("region-dialog"),shapeUpload:null,
    regionUploadGeneration:1,geographicConfirmation:"经纬度",locateStudyRegion:noop,btoa,sessionStorage:{getItem:()=>null},
    URL:{createObjectURL:()=>"blob:mock"},setTimeout:noop,Blob,catalogRequest:0,catalogPage:{selection_key:"seen"},onlinePage:null,
    readRegion:()=>null,referenceDemDraft:null,updateOnlineRevision:noop});
  ctx.document.body=$("body");ctx.document.querySelector=()=>Object.values(elements).find(el=>el.open);
  vm.runInContext(part("function hasDraft()","function node(")+part("async function taskList()","function getBounds(")+
    part("function invalidVertex()","function readRegion()")+part("function select(id)","const filterTasks=",src("workbench"))+
    src("task_delete")+part("let regionExportVisit","function branchDialog(")+
    part("let catalogExportVisit","const regionForm=")+part("async function saveTask()","function currentSearchRegion()")+
    part("async function reloadLatest(",'for(const button of document.querySelectorAll("[data-close]")'),ctx);
  return {ctx,$,downloads};
}
async function auditExits(){
  const {ctx,$}=fixture();
  vm.runInContext(part("const auditLabels=","async function loadRuns()"),ctx);
  const list=$("audit-dialog"),report=$("run-dialog"),visible=()=>list.open;
  list.showModal();
  let gate=deferred();
  ctx.api=async path=>path.endsWith("/old/log")?gate.promise:
    path.endsWith("/log")?{text:"新日志"}:{status:"failed",error:path};
  const read=()=>ctx.showAuditReport("A","old",visible);
  const old=read();
  await ctx.showAuditReport("A","new",visible);
  assert(report.open);assert.match($("run-detail").textContent,/新日志/);
  report.close();gate.resolve({text:"旧日志"});await old;
  assert(!report.open,"关掉新报告后不应弹出迟到的旧报告");
  assert.doesNotMatch($("run-detail").textContent,/旧日志/);
  $("workspace").dataset={view:"input-panel"};
  ctx.document.activeElement=ctx.document.body;
  $("audit-open").getClientRects=()=>[];
  let restored=false;
  ctx.document.querySelector=selector=>selector==='[aria-controls="catalog-more"]'?{focus(){restored=true;}}:null;
  gate=deferred();const dismissed=read();list.close();
  assert(restored,"原入口已随菜单折叠，应回到更多按钮");
  list.showModal();
  gate.resolve({text:"旧日志"});await dismissed;
  assert(!report.open,"关闭再打开列表不应恢复未读完的报告");
  gate=deferred();const stale=read();list.close();gate.reject(Error("上次读取失败"));
  await stale;
  list.showModal();gate=deferred();const failed=read();gate.reject(Error("本次读取失败"));
  await assert.rejects(failed,/本次读取失败/);
  gate=deferred();const reopened=read();ctx.taskTicket++;
  gate.resolve({text:"旧日志"});await reopened;
  assert(!report.open,"同一任务重新载入后不应自动弹出旧报告");
}
async function switching(){
  const {ctx,$}=fixture(),posts=[];
  let gate=deferred(),prompts=0;
  ctx.confirm=()=>{prompts++;return true;};
  ctx.api=async path=>{
    if(path==="tasks")return [];
    if(path==="tasks/B")return gate.promise;
    posts.push(path);
    return {task_id:"B",categories:[],token:"stub"};
  };
  const opening=ctx.openTask("B");ctx.dirty=true;ctx.editCount++;gate.resolve(task("B"));await opening;
  assert(ctx.dirty&&ctx.current.id==="A");
  gate=deferred();ctx.select("B");ctx.select("A");gate.resolve(task("B"));await tick();
  assert.equal(ctx.current.id,"A");assert.equal(prompts,1);
  gate=deferred();const request=ctx.openTask("B");gate.reject(Error("读取失败"));
  await assert.rejects(request,/读取失败/);assert.equal(ctx.taskTicket,1);
  gate=deferred();ctx.select("B");gate.resolve(task("B"));await tick();
  assert.equal(ctx.current.id,"B");assert.equal(prompts,2);assert(!ctx.dirty);
  await ctx.openTask("B",{ifClean:true});assert.equal(ctx.taskTicket,3);
  ctx.current=task("A");gate=deferred();const late=ctx.openTask("B");
  const row=ctx.window.taskDeletion.row(ctx.node("button"),task("B"),false);
  await row.children[1].onclick();gate.resolve(task("B"));await late;
  assert.equal(ctx.current.id,"A");
  ctx.current=task("B");await $("task-delete-submit").onclick();
  assert.deepEqual(posts,["tasks/B/delete-preview"]);assert($("task-delete-submit").disabled);
}
async function projectedShape(){
  const {ctx,$}=fixture(),gate=deferred(),sent=[];
  ctx.api=async(path,method,body)=>{if(path.endsWith("/inspect"))return gate.promise;sent.push(body);return {};};
  ctx.regionDialog.showModal();
  const box=$("confirm-moon"),file=$("region-file"),submit=$("button[type=submit]");
  file.files=[{name:"projected.zip",size:2,arrayBuffer:async()=>new ArrayBuffer(2)}];
  const pending=file.change();await tick();
  assert(box.disabled&&submit.disabled);box.checked=true;
  gate.resolve({input_kind:"projected",input_coordinate_system:{projection:"from_prj"},features:[{index:2,eligible:true}]});
  await pending;assert(!box.checked&&!box.disabled&&!submit.disabled);
  assert.match($("confirm-moon-text").textContent,/PRJ/);
  await ctx.regionForm.submit({preventDefault:noop});assert(!sent.length);
  box.checked=true;await ctx.regionForm.submit({preventDefault:noop});
  assert.equal(sent[0].coordinate_system.projection,"from_prj");assert.equal(sent[0].feature_index,2);
}
async function exporting(){
  const {ctx,$,downloads}=fixture(),first=deferred(),last=deferred();
  ctx.current.region={};ctx.fetch=async()=>({ok:true,blob:()=>first.promise});
  $("export-region").click();$("region-export-format").value="json";
  const pending=$("region-download").click();await tick();$("region-export-dialog").close();
  ctx.current={id:"B",region:{}};ctx.fetch=async()=>({ok:true,blob:()=>last.promise});
  $("export-region").click();assert(!$("region-download").disabled);
  $("region-export-format").value="shp";const send=$("region-download").click();
  first.resolve({});await pending;
  assert($("region-export-dialog").open&&$("region-download").disabled&&!downloads.length);
  last.resolve({});await send;
  assert.deepEqual(downloads,["moon-region.zip"]);assert(!$("region-export-dialog").open);
}
async function savedVersions(){
  const {ctx,$}=fixture(),messages=[];
  ctx.status=msg=>messages.push(msg);
  ctx.fail=err=>messages.push(err.message);
  ctx.edited=()=>{ctx.dirty=true;};
  $("name").value="南极试验";$("goal").value="catalog";
  const saved={...task("A"),name:$("name").value,goal:"catalog",notes:"",revision:2};
  let writes=0;
  ctx.api=async(path,method)=>{
    if(method==="PUT"){writes++;throw Error("模拟回执丢失");}
    if(path==="tasks/A")return saved;
    if(path==="tasks")throw Error("列表读取失败");
    throw Error(path);
  };
  ctx.dirty=true;
  assert(await ctx.saveTask());
  assert.equal(writes,1);
  assert.equal(ctx.current,saved);
  assert.match(messages.at(-1),/已保存任务.*版本 2.*未能刷新任务列表/);
  const old=deferred();
  ctx.api=async()=>old.promise;
  const history=$("history").click();
  ctx.current={...saved,revision:3};
  old.resolve([saved]);await history;
  assert(!$("history-dialog").open,"旧版历史不应覆盖当前版");
  const pending=deferred();
  ctx.api=async(path,method)=>{
    if(method==="PUT")return pending.promise;
    if(path==="tasks/A")return {...saved,revision:4,notes:"本次提交"};
    return [];
  };
  $("notes").value="本次提交";ctx.dirty=true;
  const save=ctx.saveTask();
  $("notes").value="回执到达前的新修改";ctx.editCount++;
  pending.reject(Error("回执丢失"));
  assert.equal(await save,false);
  assert.equal(ctx.current.revision,4);
  assert.equal($("notes").value,"回执到达前的新修改");
  assert(ctx.dirty);
  ctx.api=async(path,method)=>{
    if(method==="PUT")throw Error("回执丢失");
    return {...saved,revision:5,notes:"另一窗口的内容"};
  };
  assert.equal(await ctx.saveTask(),false);
  assert.equal(ctx.current.revision,4);
  assert(ctx.dirty);
  assert.match(messages.at(-1),/无法确认保存结果/);
}
async function conflictDraft(){
  const {ctx,$}=fixture(),posts=[];
  ctx.fail=noop;ctx.confirm=()=>false;ctx.dirty=true;
  $("name").value="月区";$("goal").value="catalog";$("notes").value="本窗口";
  const conflict=Object.assign(Error("已保存到版本 2"),{status:409});
  ctx.api=async(path,method,data)=>{
    if(method==="PUT")throw conflict;
    if(path==="tasks")return [];
    if(path==="tasks/A/branch-draft"){posts.push(data);return {...task("B"),...data.draft};}
    throw Error("意外请求 "+path);
  };
  assert.equal(await ctx.saveTask(),false);
  assert(!$("task-conflict").hidden&&!$("task-save-copy").hidden);
  await $("task-reopen").onclick();assert(ctx.dirty);
  $("task-save-copy").onclick();ctx.editCount++;
  await $("branch-form").onsubmit({preventDefault:noop});
  assert.match($("branch-feedback").textContent,/配置已变化/);assert.equal(posts.length,0);
  $("branch-dialog").close();$("notes").value="保留新备注";
  $("task-save-copy").onclick();
  await $("branch-form").onsubmit({preventDefault:noop});
  assert.equal(posts.length,1);
  assert.equal(posts[0].revision,1);
  assert.equal(posts[0].draft.notes,"保留新备注");
  assert.equal(ctx.current.id,"B");assert(!ctx.dirty&&$("task-conflict").hidden);
}
async function reselect(){
  const {ctx}=fixture();let reads=0,revision=1;
  ctx.api=async path=>{
    if(path==="tasks")return [];
    assert.equal(path,"tasks/A");reads++;return {...task("A"),revision};
  };
  ctx.select("A");await tick();assert.equal(reads,1);assert.equal(ctx.taskTicket,1);
  revision=2;ctx.dirty=true;ctx.select("A");await tick();
  assert.equal(reads,1);assert.equal(ctx.current.revision,1);
  ctx.dirty=false;ctx.select("A");await tick();
  assert.equal(reads,2);assert.equal(ctx.current.revision,2);
}
async function versionedFiles(){
  const {ctx,$,downloads}=fixture(),gate=deferred();
  ctx.api=()=>gate.promise;
  const old=$("catalog-export").click();
  ctx.current=task("B");gate.resolve("任务 A");await old;
  assert.equal(downloads.length,0);
  ctx.current={...task("B"),region:{},revision:7};
  ctx.fail=noop;
  let sent;
  ctx.fetch=async(url,{headers})=>{
    sent={url,revision:headers["X-Task-Revision"]};
    return {ok:false,json:async()=>({error:"任务已更新至版本 8"})};
  };
  $("export-region").click();$("region-export-format").value="json";
  await $("region-download").click();
  assert.deepEqual(sent,{url:"/api/tasks/B/region.json",revision:"7"});
  assert.match($("region-export-note").textContent,/版本 8/);
  assert.equal(downloads.length,0);
}
async function historyBranch(){
  const {ctx,$}=fixture(),name="月".repeat(100),posts=[];
  ctx.current={...task("A"),name,revision:2};
  const snapshots=[3,2,1].map(revision=>({...task("A"),revision,name,updated_at:"2026-01-01T01:01:01Z",
    notes:revision===3?"最新版":"前一版",region:revision===1?null:{kind:"rectangle"}}));
  ctx.api=async(path,method,data)=>{
    if(path==="tasks/A/history")return snapshots;
    if(path==="tasks/A/branch"){posts.push(data);return task("C");}
    if(path==="tasks")return [];
    throw Error("意外请求 "+path);
  };
  await $("history").click();
  const [latest,shown]=$("history-list").children;
  assert.match(latest.children[0].textContent,/版本 3（最新）/);
  assert.match(shown.children[0].textContent,/版本 2（本窗口）/);
  assert.match(latest.children[0].children.at(-1).textContent,/备注/);
  assert.match(shown.children[0].children.at(-1).textContent,/研究区/);
  shown.children[1].onclick();
  assert.match($("branch-name").value,/版本 2 分支$/);
  assert.equal($("branch-name").value.length,100);
  await $("branch-form").onsubmit({preventDefault:noop});
  assert.equal(posts.length,1);
  assert.equal(posts[0].revision,2);
  assert.equal(ctx.current.id,"C");
}
async function delayedHistory(){
  const {ctx,$}=fixture();
  const history=deferred(),opening=deferred();
  ctx.api=async path=>path==="tasks/A/history"?history.promise:path==="tasks/B"?opening.promise:[];
  const read=$("history").click();
  ctx.select("B");
  history.resolve([task("A")]);await read;
  assert(!$("history-dialog").open,"旧任务历史在切换途中抢占弹窗");
  opening.resolve(task("B"));await tick();
  assert.equal(ctx.current.id,"B","迟到的配置历史取消了已选中的任务");
  const pending=$("history").click();
  ctx.picker.showModal();await pending;
  assert(!$("history-dialog").open&&ctx.picker.open,"迟到的历史盖住了任务选择器");
}
async function legacyHistory(){
  const {ctx,$}=fixture(),row=revision=>({...task("A"),revision,updated_at:"2026-01-01T01:01:01Z"});
  ctx.current=row(7);
  ctx.api=async()=>[{...row(8),history_ahead:true},row(7),
    {revision:4,history_error:"版本 4 的快照与任务不符，不能新建分支。"},row(3)];
  await $("history").click();
  const [prior,shown,broken,old]=$("history-list").children;
  assert($("history-latest").hidden,"超出当前任务的历史版本不能冒充可载入的最新版");
  assert.match(prior.children[0].textContent,/超出任务当前版本/);
  assert.match(shown.children[0].textContent,/版本 7（当前）/);
  assert.equal(shown.children[0].children.length,1,"不能拿损坏的历史行比较变更");
  assert.match(broken.children[0].textContent,/版本 4.*不符/);
  assert.equal(broken.children.length,1,"异常行不应有分支按钮");
  old.children[1].onclick();
  assert.match($("branch-name").value,/版本 3 分支$/);
  $("branch-dialog").close();$("history-dialog").close();
  ctx.current=row(null);
  ctx.api=async()=>[row(7),row(3)];
  await $("history").click();
  const [notice,priorVersion]=$("history-list").children;
  assert.match(notice.textContent,/版号待核对/);
  assert($("history-latest").hidden,"未知当前版本不可直接载入最高的历史记录");
  assert.doesNotMatch(priorVersion.children[0].textContent,/（最新）/);
  priorVersion.children[1].onclick();
  assert.match($("branch-name").value,/版本 7 分支$/);
}
async function restoreBatch(){
  const {ctx,$}=fixture(),deleted_at="2026-01-01T01:01:01Z";
  let requested;
  ctx.api=async(path,method,data)=>{
    if(path==="deleted-tasks")return [{task_id:"A",name:"早期任务",deleted_at,moved_count:1,purged_count:2}];
    if(path==="tasks")return [];
    requested={path,stamp:data.deleted_at};
    return {name:"早期任务",restored_count:1,purged_count:2};
  };
  $("task-trash-open").onclick();await tick();
  const button=$("task-trash-list").children[0].children[1].children[0];
  await button.onclick();
  assert.deepEqual(requested,{path:"tasks/A/restore-deleted",stamp:deleted_at});
  assert.match($("task-feedback").textContent,/还原 1 个文件.*永久清除的 2 个文件无法还原/);
}
(async()=>{
  await switching();await reselect();await projectedShape();await exporting();await savedVersions();
  await conflictDraft();await versionedFiles();await historyBranch();await delayedHistory();await legacyHistory();await restoreBatch();await auditExits();
  console.log("任务切换与保存回执、回收站批次、投影声明及区域版本导出通过");
})().catch(error=>{console.error(error);process.exitCode=1;});
