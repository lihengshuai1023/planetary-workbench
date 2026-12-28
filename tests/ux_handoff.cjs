// No browser, network, or worker. Exercise the two views against in-memory responses.
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
class Element {
  constructor(tag,text=""){
    this.textContent=text;this.value="";this.children=[];this.dataset={};
    this.classList={add(){},remove(){},toggle(){}};this.scrollTop=0;
  }
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;this.scrollTop=0;}
  setAttribute(key,v){this[key]=v;}
  removeAttribute(key){delete this[key];}
  addEventListener(name,fn){this["on"+name]=fn;}
  scrollIntoView(){this.scrolled=true;}
  focus(){this.focused=true;}
  showModal(){this.open=true;}
  close(){this.open=false;this.onclose?.();}
}
const els=new Map(),el=id=>{
  if(!els.has(id))els.set(id,new Element());
  return els.get(id);
};
const current={id:"task",name:"test"};
const show=id=>{el("workspace").dataset.view=id;};
const context=vm.createContext({
  $:el,node:(tag,text)=>new Element(tag,text),current,onlineSession:"search",taskTicket:1,
  downloadBusy:false,onlineBusy:false,manifestPlans:new Map(),
  document:{querySelectorAll:()=>[]},window:{addEventListener(){},
    workbenchView:{show,showResults:()=>show("results-panel")}},
  fail:e=>{throw e;},MutationObserver:class{observe(){}},clearTimeout,setTimeout
});
const run=code=>vm.runInContext(code,context);
const load=name=>run(fs.readFileSync("planetary_workbench/web/"+name+".js","utf8"));
const tick=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  load("transfers");
  const key="luna_lroc_pds_nac_edrcdr:M101500739";
  context.snapshot={groups:{[key+"RE"]:{},[key+"RC"]:{}}};
  assert.equal(run('checkedScopeNote(snapshot,["'+key+'RC"])'),"");
  const different=run('checkedScopeNote(snapshot,["'+key+'LE"])');
  assert.match(different,/1 景未在清单/);
  assert.match(different,/1 景未勾选/);
  assert.match(run("checkedScopeNote(snapshot,[])"),/未勾选影像/);
  assert.match(run("checkedScopeNote(snapshot,null)"),/跨页勾选尚未核对/);
  const m=context.downloadManifest={task_id:"task",search_id:"search",id:"manual",manual_pairs:true,
    smart_selection:true,files:[{role:"raw"},{role:"raw"},{role:"label"},{role:"label"}],file_count:4};
  context.manifestPlans.set(m.id,{version:4,scenes:3,pairs:2,mode:"stereo"});
  const download={task_id:m.task_id,search_id:m.search_id,manifest_id:m.id,id:"paused",status:"paused"};
  context.jobs=[download,{...download,id:"other",task_id:"other"},{...download,search_id:"other"},
    {...download,manifest_id:"other"}];
  run("transferOverview=jobs;renderReceipt()");
  assert.match(el("download-receipt-title").textContent,/手动像对组合 · 方案 4 · 2 对 · 3 景 · 4 个文件（影像 2、标签 2）/);
  assert.match(el("download-receipt-state").textContent,/已暂停/);
  assert.equal(el("manifest-job-list").children.length,1);
  let requested;
  context.handle=(id,options)=>requested=[id,options.exact];
  run("refreshTransfers=handle");
  el("manifest-job-open").onclick();
  assert.deepEqual(requested,["paused",true]);
  assert.equal(el("workspace").dataset.view,"transfer-panel");
  // Return from the older of two batches for this manifest, even if a different one was selected.
  context.jobs.unshift({...download,id:"newer",status:"running"});
  run("transferOverview=jobs;transferJob=jobs[1];renderReceipt()");
  el("manifest-job-list").value="newer";
  await el("transfer-origin").onclick();
  assert.equal(el("workspace").dataset.view,"manifest-panel");
  assert.equal(el("manifest-job-list").value,"paused");
  requested=null;
  el("manifest-job-open").onclick();
  assert.deepEqual(requested,["paused",true]);
  await el("transfer-origin").onclick();
  let reopened;
  const active={...download,version:4,historical:false,pending:[]};
  const archived={...active,historical:true,pending:["raw"]};
  const apiCalls=[];
  context.api=path=>{
    apiCalls.push(path);
    return active;
  };
  context.window.selectionUI={openCombination:data=>reopened=data};
  await el("manifest-origin").onclick();
  assert.deepEqual(apiCalls,["tasks/task/analysis/smart-plan"]);
  assert.equal(reopened,active);
  show("manifest-panel");
  reopened=null;
  context.api=path=>{
    if(path.endsWith("/smart-plan"))return {...active,version:5};
    assert.equal(path,"tasks/task/analysis/smart-history/4");
    return archived;
  };
  await el("manifest-origin").onclick();
  assert.equal(reopened,archived);
  show("manifest-panel");
  reopened=null;
  context.api=path=>path.endsWith("/smart-plan")?{}:{...archived,search_id:"other"};
  await assert.rejects(el("manifest-origin").onclick(),/原选片记录已变化/);
  assert.equal(reopened,null);
  run("transferOverview=[];renderReceipt()");
  assert.match(el("download-receipt-state").textContent,/等待确认下载/);
  assert.equal(el("manifest-job-open").hidden,true);
  context.current={id:"different"};
  run("renderReceipt()");
  assert.equal(el("download-receipt").hidden,true);
  context.current=current;
  // A prior ordinary selection remains in the cart but is outside this smart manifest.
  const a={role:"raw",id:"a"},b={role:"raw",id:"b"};
  context.downloadCart={file_count:2,revision:3,files:[a,b]};
  const scoped=context.downloadManifest={...m,id:"scoped",revision:3,manual_pairs:false,files:[b],file_count:1};
  el("download-history").children=[{value:scoped.id}];
  context.ordinary={...scoped,smart_selection:false};
  assert.match(run("manifestDifference(ordinary)"),/不一致/);
  el("download-target").value="/selected";
  context.localLink=()=>null;
  context.fileRoles={raw:"影像"};
  run("renderManifestStatus()");
  assert.match(el("saved-manifest-summary").textContent,/1 个待选文件未纳入/);
  assert.equal(el("transfer-open").textContent,"确认下载待补文件…");
  el("transfer-open").onclick();
  assert.match(el("transfer-plan").textContent,/1 个待选文件未纳入/);
  assert.equal(el("transfer-target").value,"/selected");
  const choices=el("transfer-choices").children;
  assert.equal(choices.length,1);
  const checkbox=choices[0].children[0].children[0];
  assert.equal(checkbox.value,"b");
  assert.equal(checkbox.checked,true);
  context.downloadCart={file_count:1,revision:3,files:[b]};
  run("renderManifestStatus()");
  assert.equal(el("transfer-open").textContent,"确认下载文件…");
  context.downloadCart.files=[a];
  run("renderManifestStatus()");
  assert.match(el("transfer-open").textContent,/历史清单/);
  el("transfer-open").onclick();
  assert.equal(el("transfer-choices").children[0].children[0].children[0].checked,false);
  const t=name=>el("timeline-"+name);
  t("source").options=[{value:"commands",textContent:"命令与流程"}];
  let queue;
  context.window.computeUI={showOrder:(id,run)=>{queue=[id,run];show("compute-panel");}};
  context.api=async path=>{
    assert.equal(path,"tasks/task/timeline");
    return {task_id:"task",issues:["下载记录不可用"],items:Array.from({length:34},(_,i)=>({
      id:"job-"+i,created_at:"2026-01-01",title:"test",note:"",summary:"",source:"commands",
      status:"succeeded",queue_ids:["order-"+i]
    }))};
  };
  el("prod-empty").hidden=false;
  show("results-panel");
  load("timeline");
  t("open").onclick();await tick();
  assert.match(t("issues").textContent,/下载记录不可用/);
  assert.equal(t("shortcuts").children[0].textContent,"命令与流程 34 条");
  t("dialog").close();t("shortcuts").children[0].onclick();await tick();
  assert.equal(t("source").value,"commands");
  t("next").onclick();t("rows").scrollTop=70;
  await t("rows").children[0].children[2].children[1].onclick();
  assert.deepEqual(queue,["order-30","job-30"]);
  assert.equal(t("back").hidden,false);
  t("back").onclick();await tick();
  assert.equal(t("source").value,"commands");
  assert.equal(t("rows").children[0].dataset.run,"job-30");
  assert.equal(t("rows").scrollTop,70);
  // A single source can be unavailable while the rest of the timeline still loads.
  const working=context.api;
  context.api=async()=>({task_id:"task",issues:["命令与流程记录读取失败"],items:[
    {id:"other-source",source:"control",created_at:"2026-01-01",status:"failed",title:"构网",summary:"",note:""}
  ]});
  t("refresh").onclick();await tick();
  assert.match(t("rows").children[0].textContent,/读取不完整/);
  t("rows").scrollTop=0;
  context.api=working;
  t("refresh").onclick();await tick();
  assert.equal(t("rows").children[0].dataset.run,"job-30");
  assert.equal(t("rows").scrollTop,70);
  // A new run can move the previously opened row to another page.
  t("prev").onclick();
  await t("rows").children[29].children[2].children[1].onclick();
  const updated=await working("tasks/task/timeline");
  updated.items.unshift({...updated.items[0],id:"new"});
  updated.items[30].queue_ids.unshift("a-different-order");
  context.api=async()=>updated;
  t("back").onclick();await tick();
  const original=t("rows").children[0];
  assert.equal(original.dataset.run,"job-29");
  assert.match(t("count").textContent,/第 2 \/ 2 页/);
  const sameLink=original.children[2].children[2];
  assert(sameLink.focused&&sameLink.scrolled,"返回后应定位原队列作业，不能停留在新加入的同名任务上");
  await sameLink.onclick();
  assert.deepEqual(queue,["order-29","job-29"]);
  updated.items[30].queue_ids=[];
  t("back").onclick();await tick();
  assert(t("rows").children[0].children[2].children[0].focused,"队列项移除后可回到原运行日志");
  // 查看报告期间改变条件，已经离开的行不能再弹出。
  context.api=async()=>({task_id:"task",issues:[],items:[
    {id:"old",source:"audit",created_at:"2026-01-01",status:"failed",title:"文件审计"}
  ]});
  let visible;
  let focused;
  context.showAuditReport=(owner,id,valid)=>{visible=valid;focused=!opener.disabled;};
  t("clear").onclick();t("refresh").onclick();await tick();
  const opener=t("rows").children[0].children[2].children[0];
  await opener.onclick();
  assert(focused,"打开报告前禁用了入口，关闭时焦点无法返回");
  assert(visible());
  t("status").value="done";t("status").onchange();
  assert(!visible(),"用户已筛掉该审计记录，仍允许打开旧报告");
  console.log("Receipt scope, exact return, timeline sources, queue links and pagination passed");
})().catch(e=>{console.error(e);process.exitCode=1;});
