"use strict";
// Exercise interleaved, out-of-order responses without a server, WebKit or download worker.
const fs=require("node:fs"),vm=require("node:vm"),assert=require("node:assert/strict"),test=require("node:test");
class Element{
  constructor(tag,text=""){
    this.tag=tag;this.textContent=text;this.value="";this.children=[];this.dataset={};
    this.classList={toggle(){}};this.disabled=false;
  }
  append(...args){this.children.push(...args);}
  replaceChildren(...args){this.children=args;}
  setAttribute(k,v){this[k]=v;}
  getAttribute(k){return this[k];}
  removeAttribute(k){delete this[k];}
  addEventListener(name,handler){this["on"+name]=handler;}
  querySelector(selector){return selector==="input"?this.children[0].children[0]:new Element("button");}
  get rows(){return this.children;}
  get cells(){return this.children;}
  querySelectorAll(){return [];}
  showModal(){this.open=true;}
  close(){this.open=false;this.onclose?.();}
}
function fixture(){
  const elements=new Map(),node=(...args)=>new Element(...args);
  function $(id){if(!elements.has(id))elements.set(id,node(id));return elements.get(id);}
  function show(id){$("workspace").dataset.view=id;}
  const actions=["resume","import","retry","verify","cancel"].map(action=>Object.assign(node("button"),{dataset:{action}}));
  function querySelectorAll(q){
    if(q==="#transfer-actions [data-action]")return actions;
    if(q.startsWith("#transfer-choices input"))return $("transfer-choices").children.map(tr=>tr.children[0].children[0])
      .filter(box=>!q.endsWith(":checked")||box.checked);
    if(q==="#location-results select")return $("location-results").children.map(tr=>tr.children[2].children[0]);
    return [];
  }
  const file={id:"file",role:"raw",filename:"raw.cub",bytes:100};
  const manifest={id:"saved",revision:1,task_id:"a",search_id:"s",target_directory:"/first",files:[file],
    file_count:1,known_bytes:100,unknown_size_count:0,groups:{},created_at:"2026-12-26"};
  const batch={...manifest,id:"batch",manifest_id:manifest.id,status:"completed",mode:"download",attempts:1,
    files:[{...file,total_bytes:100,downloaded_bytes:100,status:"completed",registration:"ready"}],
    completed_count:1,downloaded_bytes:100};
  const items=[batch,{...batch,id:"other"}],errors=[],catalog=[];
  const context=vm.createContext({$,node,manifest,items,current:{id:"a"},onlineSession:"s",taskTicket:1,
    onlinePage:{},onlineBusy:false,onlineBase:()=>"search",
    catalogConditions:{instrument:"LROC"},catalogQuery:"earlier",catalogOffset:10,
    loadCatalog:async()=>catalog.push(context.catalogQuery),
    document:{querySelectorAll,createDocumentFragment:()=>node("fragment")},
    window:{workbenchView:{show,cartChanged(){}},addEventListener(){}},
    status(){},fail:e=>errors.push(e.message),setTimeout(){},clearTimeout(){},
    api:async path=>{
      if(path.endsWith("?overview=1"))return items;
      const job=items.find(item=>path.endsWith("/"+item.id));
      if(job)return job;
      if(path.includes("local-files"))return {bindings:{file:{path:"/linked"}},candidates:{},revision:"seen"};
      throw Error("unexpected "+path);
    }});
  const run=src=>vm.runInContext(src,context);
  for(const script of ["files","transfers","locations"])run(fs.readFileSync("planetary_workbench/web/"+script+".js","utf8"));
  const option=node("option");option.value=manifest.id;$("download-history").append(option);
  $("download-history").value=manifest.id;$("download-target").value="/second";$("catalog-search").value=context.catalogQuery;
  run("downloadManifest=manifest; downloadCart=manifest; renderManifestStatus()");
  show("manifest-panel");
  function delay(predicate){
    const base=context.api;
    let resolve,reject;
    const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});
    context.api=(...args)=>predicate(...args)?promise:base(...args);
    return {resolve,reject};
  }
  return {$,run,show,context,manifest,batch,items,delay,errors,catalog,actions,querySelectorAll};
}
const indexed={linked:1,errors:[]};

test("分份清单在整套含标签预算核对后才能继续，取消不会提交，确认只带当前核算凭据",async()=>{
  const {$,context,manifest,run}=fixture();
  manifest.smart_selection=true;
  const original=JSON.stringify(manifest),requests=[],questions=[];
  const unknown={budget:200,known_bytes:200,file_count:4,parts:2,label_count:2,unknown_size_count:2,unknown_labels:2,
    checkable:2,requires_confirmation:true,files:{file:{bytes:100,state:"pending"}},token:"before"};
  const result={...unknown,token:"after",known_bytes:226,unknown_size_count:0,unknown_labels:0,checkable:0,
    label_bytes:26,over_bytes:26,checked_this_time:2};
  context.api=async(path,method,body)=>{
    if(path==="search/manifest-budget?id=saved")return method==="POST"?result:unknown;
    requests.push(body);throw Error("离线拦截");
  };
  let yes=false;
  context.confirm=msg=>{questions.push(msg);return yes;};
  $("transfer-open").onclick();
  assert.ok($("transfer-start").disabled);
  await new Promise(resolve=>setImmediate(resolve));
  assert.match($("transfer-budget").children[0].textContent,/含标签 2/);
  const submit=()=>$("transfer-form").onsubmit({preventDefault(){}});
  await submit();
  assert.equal(requests.length,0);assert.match(questions[0],/2 个文件未核实/);
  await run("refreshSelectionBudget(downloadManifest,true)");
  assert.match($("transfer-budget").children[0].textContent,/超出 26 B/);
  await submit();
  assert.equal(requests.length,0);assert.match(questions[1],/整套方案 2 份清单/);
  yes=true;await submit();
  assert.equal(requests.length,1);assert.equal(requests[0].budget_confirmation,"after");
  assert.equal(JSON.stringify(manifest),original);
});

test("预算读取失败停在原确认页，切换方案时旧核对结果不得解除新方案的确认",async()=>{
  const {$,run,manifest,context,delay}=fixture();
  manifest.smart_selection=true;
  context.api=async()=>{throw Error("读取中断");};
  $("transfer-open").onclick();
  await new Promise(resolve=>setImmediate(resolve));
  assert.ok($("transfer-start").disabled);
  assert.match($("transfer-budget").children[0].textContent,/读取中断/);
  const pending=delay(()=>true),old=run("refreshSelectionBudget(downloadManifest)");
  run('downloadManifest={...manifest,id:"next"}');
  context.api=async()=>({budget:1,token:"new",known_bytes:50,parts:1,over_bytes:49,files:{file:{bytes:50}},
    file_count:1,requires_confirmation:true});
  await run("refreshSelectionBudget(downloadManifest)");
  pending.resolve({token:"old",files:{}});await old;
  assert.equal(run("budgetRead.report.token"),"new");
  assert.match($("manifest-budget").children[0].textContent,/超出 49 B/);
});

test("续传时再次确认整套预算，未设预算时只显示提示",async()=>{
  const {$,run,batch,context,actions,show}=fixture(),api=context.api,requests=[];
  const b={token:"retry",budget:100,known_bytes:100,unknown_size_count:2,file_count:3,label_count:2,parts:2,
    files:{file:{bytes:100}},requires_confirmation:true};
  Object.assign(batch,{status:"failed",download_budget:b});
  batch.files[0].status="failed";
  show("transfer-panel");await run("refreshTransfers()");
  context.api=(url,method,body)=>{if(method==="POST"){requests.push(body);return batch;}return api(url);};
  context.confirm=()=>false;
  await actions[2].onclick();assert.equal(requests.length,0);
  context.confirm=()=>true;
  await actions[2].onclick();assert.equal(requests[0].budget_confirmation,"retry");
  b.budget=null;context.confirm=()=>{throw Error("未设预算不需要再次确认");};
  await actions[2].onclick();assert.equal(requests.length,2);
  assert.equal(requests[1].budget_confirmation,undefined);
});

test("保存清单、登记目录和提交确认保留末尾空格，不能指向相邻同名目录",async()=>{
  const {$,run,context,manifest}=fixture(),api=context.api,posted=[];
  const original="/挂载盘/ 月面  50% '甲' \"乙\"  ";
  context.api=(path,method,body)=>{
    if(method!=="POST")return api(path,method,body);
    posted.push(body);
    if(path==="search/manifests")return {...manifest,id:"exact",target_directory:body.target_directory};
    throw Error("拦截临时目录测试");
  };
  $("download-target").value=original;
  await run("saveDownloadManifest(1)");
  $("location-path").value=original;
  $("location-form").onsubmit({preventDefault(){}});
  $("transfer-open").onclick();
  assert.equal($("transfer-target").value,original);
  $("transfer-target").value="  ";
  await $("transfer-form").onsubmit({preventDefault(){}});
  assert($("transfer-start").disabled);
  $("transfer-target").value=original;
  await $("transfer-form").onsubmit({preventDefault(){}});
  assert.deepEqual(posted.map(p=>p.path??p.target_directory),[original,original,original]);
});

test("首次确认期间，早发晚到的空批次列表不能抹掉清单或重复开启提交",async()=>{
  const {$,run,delay,items}=fixture();
  items.length=0;
  const loading=run("refreshTransfers()");
  $("transfer-open").onclick();
  await loading;
  assert.equal(run("transferPlan?.id"),"saved");
  const post=delay((path,method)=>method==="POST");
  const operation=$("transfer-form").onsubmit({preventDefault(){}});
  await run("refreshTransfers()");
  assert.ok(run("transferBusy")&&$("transfer-start").disabled);
  post.reject(Error("磁盘离线"));await operation;
  assert.equal($("transfer-error").textContent,"磁盘离线");
  assert.ok(!run("transferBusy")&&!$("transfer-start").disabled&&$("transfer-dialog").open);
});

test("保存后直接确认本次回执，列表读失败时不再指向此前的目录",async()=>{
  const {$,run,context,manifest}=fixture();
  const api=context.api;
  context.api=(path,method,body)=>{
    if(path==="search/manifests"&&method==="POST")return {...manifest,id:"new",target_directory:body.target_directory};
    if(path.includes("/manifests")||path.endsWith("/download-cart"))throw Error("读取失败");
    return api(path,method,body);
  };
  await run("saveDownloadManifest(1)");
  assert.equal(run("downloadManifest.id"),"new");
  assert.deepEqual($("download-history").children.map(row=>row.value),["new","saved"]);
  $("transfer-open").onclick();
  assert.equal($("transfer-target").value,"/second");
});

test("切到另一批次时登记仍刷新目录，但不改变用户正在操作的页面及搜索词",async()=>{
  const {$,run,show,delay,actions,catalog}=fixture();
  show("transfer-panel");await run("refreshTransfers()");
  const post=delay(path=>path.endsWith("/import"));
  const operation=actions[1].onclick();
  $("transfer-history").value="other";await $("transfer-history").onchange();
  show("input-panel");$("catalog-search").value="未提交的新词";
  post.resolve(indexed);await operation;
  assert.equal(run("transferJob.id"),"other");assert.equal(catalog.length,1);
  assert.equal($("catalog-search").value,"未提交的新词");
  assert.equal(run("catalogConditions.instrument"),"LROC");
});

test("登记后进入本地输入时，文字与条件筛选一并重置",async()=>{
  const {$,run,show,delay,actions}=fixture();
  show("transfer-panel");await run("refreshTransfers()");
  const post=delay(path=>path.endsWith("/import"));
  const operation=actions[1].onclick();post.resolve(indexed);await operation;
  assert.equal($("workspace").dataset.view,"input-panel");
  assert.equal(run("Object.keys(catalogConditions).length"),0);
  assert.equal($("catalog-search").value,"");
});

test("复用文件不计入原断点，保留断点时标出查看位置",async()=>{
  const {$,run,batch}=fixture();
  batch.reused_count=1;
  Object.assign(batch.files[0],{reused:true,retained_bytes:45});
  await run("refreshTransfers()");
  assert.match($("transfer-message").textContent,/复用前断点/);
  assert.match($("transfer-amount").textContent,/100 B \/ 100 B/);
  delete batch.files[0].retained_bytes;
  await run("refreshTransfers()");
  assert.doesNotMatch($("transfer-message").textContent,/复用前断点/);
});

test("离线复核失败后，保留重检入口并说明在哪里补下载",async()=>{
  const {$,run,batch,actions}=fixture();
  Object.assign(batch,{status:"failed",mode:"verify",failed_count:1,completed_count:0});
  Object.assign(batch.files[0],{status:"failed",registration:undefined});
  await run("refreshTransfers()");
  assert.match($("transfer-message").textContent,/查看原清单/);
  assert.equal($("transfer-meter").value,0);
  assert.match($("transfer-amount").textContent,/复核通过 0 B \/ 100 B/);
  assert.equal(actions[2].textContent,"重新复核");
});

test("离线复核取消和暂停只涉及本地文件，普通下载保留断点提示",async()=>{
  const {$,run,batch,actions,context}=fixture();
  let prompt;
  context.confirm=msg=>{prompt=msg;return false;};
  for(const verify of [true,false]){
    Object.assign(batch,{status:"running",mode:verify?"verify":"download",request:null});
    await run("refreshTransfers()");
    await actions.at(-1).onclick();
    assert.match(prompt,verify?/取消.*离线复核.*保留/:/下载.*断点/);
    if(verify)assert.doesNotMatch(prompt,/断点/);
    for(const request of ["pause","cancel"]){
      batch.request=request;
      await run("refreshTransfers()");
      const message=$("transfer-message").textContent;
      assert.match(message,verify?/本地.*复核/:/进度/);
      if(verify)assert.doesNotMatch(message,/网络请求/);
    }
  }
});

test("已有文件解除关联尚未确认时不能登记旧路径，撤回后恢复",async()=>{
  const {$,run,querySelectorAll}=fixture();
  await run("showLocalManifest(manifest)");
  const [select]=querySelectorAll("#location-results select");
  assert.ok(!$("location-import").disabled);
  select.value="remove";select.onchange();
  assert.ok($("location-import").disabled&&!$("location-bind").disabled);
  select.value="";select.onchange();
  assert.ok(!$("location-import").disabled&&$("location-bind").disabled);
});

test("待确认的解除关联可撤回，取消重新匹配或切清单时原选择保留",async()=>{
  const {$,run,context,querySelectorAll}=fixture();
  await run("showLocalManifest(manifest)");
  const previous=run("localReport"),select=querySelectorAll("#location-results select")[0];
  select.value="remove";select.onchange();
  const questions=[];
  context.confirm=message=>{questions.push(message);return false;};
  context.api=async()=>{throw Error("取消后不能发起请求");};
  await $("location-match").onclick();
  $("download-history").value="earlier";
  await $("download-history").onchange();
  await $("download-refresh").onclick();
  await $("download-save").onclick();
  assert.equal(questions.length,4);
  assert.equal($("download-history").value,"saved");
  assert.equal(run("localReport"),previous);
  assert.equal(select.value,"remove");
  assert.ok(!$("location-reset-picks").hidden);
  $("location-reset-picks").onclick();
  assert.ok($("location-reset-picks").hidden&&$("location-bind").disabled);
  assert.ok(!$("location-import").disabled);
  assert.equal(querySelectorAll("#location-results select")[0].value,"");
});

test("重名候选以前置目录区分，保留绝对路径，检查失败细节可展开",async()=>{
  const {$,run,context,querySelectorAll}=fixture();
  const paths=["A盘","B盘"].map(name=>"/media/很长的目录/公共数据/"+name+"/同名/raw.cub");
  const candidates=paths.map((path,i)=>({path,id:"match"+i,attrs:[1,i+1,100],basis:"name_size"}));
  context.api=async()=>({revision:"new",status:"partial",bindings:{},candidates:{file:candidates},
    errors:["未能访问 "+paths[0]]});
  await run("showLocalManifest(manifest)");
  const [select]=querySelectorAll("#location-results select");
  assert.match(select.children[1].textContent,/^A盘/);
  assert.match(select.children[2].textContent,/^B盘/);
  assert.equal(select.children[2].title,paths[1]);
  select.value="match1";select.onchange();
  assert.equal($("location-results").children[0].children[2].children[1].textContent,paths[1]);
  assert.ok(!$("location-issues").hidden&&!$("location-issues").open);
  assert.match($("location-issues-list").children[0].textContent,/A盘/);
  assert.ok(!$("location-status").textContent.includes(paths[0]));
  await run("showLocalManifest(null)");
  assert.ok($("location-issues").hidden);
});
test("同名不同来源须用归档路径区分，不能把一个候选当成两份唯一匹配",async()=>{
  const {$,run,context,manifest,querySelectorAll}=fixture();
  const file=manifest.files[0];
  file.relative_path="archive/003/raw.cub";
  manifest.files.push({...file,id:"other",relative_path:"archive/004/raw.cub"});
  manifest.file_count=2;
  const candidate=path=>({id:path,path,attrs:[1,1,100],basis:"name_size"});
  const choices=[candidate("/a/raw.cub")];
  context.api=async()=>({revision:"new",status:"checked",bindings:{},candidates:{file:choices,other:choices}});
  await run("showLocalManifest(manifest)");
  const [one,two]=querySelectorAll("#location-results select");
  assert.ok(!one.dataset.suggested&&!two.dataset.suggested&&$("location-auto").hidden);
  assert.match(one.getAttribute("aria-label"),/003/);
  assert.match(two.getAttribute("aria-label"),/004/);
  one.value=two.value=choices[0].id;two.onchange();
  assert.ok($("location-bind").disabled&&!$("location-reset-picks").hidden);
  assert.match($("location-status").textContent,/同一份/);
  two.value="";two.onchange();
  assert.ok(!$("location-bind").disabled);
  assert.equal(one.value,choices[0].id);
  assert.doesNotMatch($("location-status").textContent,/同一份/);
});

test("已失效或重复关联不再计作可登记文件，也不排除下载，仍可改绑或解除",async()=>{
  for(const [conflict,label] of [["unavailable",/位置|移动/],["duplicate",/重复|多个来源/]]){
    const {$,run,context,querySelectorAll}=fixture();
    context.api=async()=>({revision:"new",bindings:{file:{path:"/old"}},candidates:{},
      binding_conflicts:{file:conflict}});
    await run("showLocalManifest(manifest)");
    assert.ok($("location-import").disabled);
    assert.ok(querySelectorAll("#location-results select")[0].children.some(v=>v.value==="remove"));
    assert.match($("location-status").textContent,label);
    assert.doesNotMatch($("location-status").textContent,/大小不符/);
    $("transfer-open").onclick();
    assert.ok($("transfer-unlinked").disabled);
    assert.equal(querySelectorAll("#transfer-choices input")[0].dataset.linked,"false");
    assert.match($("transfer-choices").children[0].children[3].textContent,label);
  }
});

test("另一个窗口更改目录时核对原版本，不覆盖刚编辑的内容",async()=>{
  const {$,run,context}=fixture();
  const seen={id:"disk",path:"/original",recursive:true,updated_at:"first"};
  context.seen=seen;
  run("renderLocations([seen])");
  $("location-path").focus=()=>{};
  $("registered-locations").children[0].children[1].onclick();
  $("location-path").value="/draft";
  let payload;
  context.api=async(path,method,data)=>{
    if(!method)return [{...seen,path:"/changed",updated_at:"second"}];
    payload=data;
    throw Object.assign(Error("位置已更新"),{status:409});
  };
  $("location-form").onsubmit({preventDefault(){}});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(payload.id,"disk");assert.equal(payload.expected_updated_at,"first");
  assert.equal($("location-path").value,"/draft");
  assert.match($("registered-locations").children[0].children[0].textContent,/changed/);
  assert.match($("location-error").textContent,/已更新/);
});

test("目录报错不覆盖匹配警告，选另一条路径时清除目录错误",async()=>{
  const {$,run,context}=fixture();
  await run("showLocalManifest(manifest)");
  const summary=$("location-status").textContent;
  context.api=async()=>{throw Error("无效的本机目录");};
  await run('changeLocation({path:"invalid",recursive:false})');
  assert.match($("location-error").textContent,/无效的本机目录/);
  assert.equal($("location-status").textContent,summary);
  $("location-path").oninput();
  assert.ok($("location-error").hidden&&!$("location-error").textContent);
});

test("重新打开同一任务和清单后，旧的本地关联登记请求不跳页、不改搜索",async()=>{
  const {$,run,delay,show,catalog}=fixture();
  await run("showLocalManifest(manifest)");
  const post=delay(path=>path.endsWith("/import-local"));
  const operation=$("location-import").onclick();
  run("++taskTicket;downloadManifest={...manifest}");
  await run("showLocalManifest(downloadManifest)");show("production-panel");
  post.resolve(indexed);await operation;
  assert.equal($("workspace").dataset.view,"production-panel");
  assert.equal(catalog.length,0);assert.equal($("catalog-search").value,"earlier");
});

test("切换再打开同一任务后，旧清单及导出失败不在新页报错",async()=>{
  const {$,run,delay,errors}=fixture();
  const reads=delay(path=>path.includes("/manifest"));
  const csv=$("download-csv").onclick();
  const detail=$("download-history").onchange();
  run("++downloadEpoch;++downloadTicket;++taskTicket;downloadManifest={...manifest}");
  reads.reject(Error("上一窗口的读取已失效"));await Promise.all([csv,detail]);
  assert.deepEqual(errors,[]);
});

test("已显示的本地文件被改绑后，提交旧版本会刷新关联并停留在核对页",async()=>{
  const {$,run,context,catalog}=fixture();
  await run("showLocalManifest(manifest)");
  const api=context.api;
  let revision;
  context.api=async(path,method,data)=>{
    if(path.endsWith("/import-local")){
      revision=data.expected_revision;
      throw Object.assign(Error("关联已变化"),{status:409});
    }
    if(path.includes("/local-files"))return {revision:"new",bindings:{},candidates:{}};
    return api(path,method,data);
  };
  await $("location-import").onclick();
  assert.equal(revision,"seen");assert.equal(catalog.length,0);
  assert.equal($("workspace").dataset.view,"manifest-panel");
  assert.equal($("location-status").textContent,"关联已变化");
  assert.ok($("location-import").disabled);assert.equal(run("localReport.revision"),"new");
});

test("旧关联大小不符时可见、可解除，不得直接登记或排除下载",async()=>{
  const {$,run,context,querySelectorAll}=fixture();
  context.api=async()=>({revision:"new",bindings:{file:{path:"/first"}},candidates:{},
    binding_conflicts:{file:"size_mismatch"}});
  await run("showLocalManifest(manifest)");
  assert.ok($("location-import").disabled);
  assert.ok(querySelectorAll("#location-results select")[0].children.some(v=>v.value==="remove"));
  assert.match($("location-status").textContent,/大小不符/);
  $("transfer-open").onclick();
  assert.ok($("transfer-unlinked").disabled);
  const [file]=querySelectorAll("#transfer-choices input");
  assert.equal(file.dataset.linked,"false");assert.ok(file.checked);
});

test("提交下载后关闭对话框不撤回请求，也不强制离开当前页面",async()=>{
  const {$,run,show,delay,batch}=fixture();
  $("transfer-open").onclick();
  const post=delay((path,method)=>method==="POST");
  const operation=$("transfer-form").onsubmit({preventDefault(){}});
  $("transfer-dialog").close();show("production-panel");
  post.resolve(batch);await operation;
  assert.equal($("workspace").dataset.view,"production-panel");
  assert.equal(run("transferJob.id"),"batch");
  assert.ok(!$("transfer-open").disabled);
});

test("继续下载期间换批次，保留新选择并同步上一批的状态",async()=>{
  const {$,run,show,delay,batch,actions}=fixture();
  batch.status="paused";show("transfer-panel");await run("refreshTransfers()");
  const post=delay(path=>path.endsWith("/resume"));
  const operation=actions[0].onclick();
  $("transfer-history").value="other";await $("transfer-history").onchange();
  assert.ok(actions[1].disabled);
  batch.status="running";post.resolve(batch);await operation;
  assert.equal(run("transferJob.id"),"other");
  assert.match($("manifest-transfers").textContent,/进行中 1/);
  assert.ok(!actions[1].disabled);
});

test("历史清单详情第一次读取失败后，刷新仍重试选定清单",async()=>{
  const {$,context,manifest,run}=fixture();
  const api=context.api;
  let first=true;
  const earlier={...manifest,id:"earlier",target_directory:"/earlier"};
  context.api=async(path,...args)=>{
    if(path==="search/manifests")return [manifest,earlier];
    if(path==="search/download-cart")return manifest;
    if(path==="search/manifest?id=earlier"){
      if(first){first=false;throw Error("读取中断");}
      return earlier;
    }
    if(path==="search/manifest?id=saved")return manifest;
    return api(path,...args);
  };
  $("download-history").value=earlier.id;
  await $("download-history").onchange();assert.equal(run("downloadManifest"),null);
  await $("download-refresh").onclick();
  assert.equal(run("downloadManifest.id"),"earlier");
  $("transfer-open").onclick();
  assert.equal($("transfer-target").value,"/earlier");
});
