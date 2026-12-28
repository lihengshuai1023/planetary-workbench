"use strict";
// 只模拟本地接口和控件。重开一份检索时绝不能自动读取影像。
const assert=require("node:assert/strict"),vm=require("node:vm"),fs=require("node:fs"),path=require("node:path");
const controls=new Map(),posts=[],started=[];
function node(tag,text){
  return {textContent:text,dataset:{},options:[{}],classList:{toggle(){},remove(){},add(){}},
    after(item){this.afterItem=item;},append(...items){this.children=items;}};
}
function $(id){
  if(!controls.has(id))controls.set(id,node());
  return controls.get(id);
}
const checkpoint={token:"check-2",ids:["scene1","scene2"],scope:"page",tiles:2,tile_ids:["R1C1","R1C2"],position:1,total:2,local_only:true};
const context={window:{dispatchEvent(){},searchWorkspace:{started:(data,scope,ids)=>started.push([scope,ids]),finished(){},progress(){}}},
  $,node,clearTimeout,CustomEvent:class{},confirm:()=>true,current:{},onlineSession:"s",onlinePage:{id:"s",items:[]},
  onlineBusy:false,onlineBase:()=>context.onlineSession,loadOnlinePage:async()=>{},
  async api(url,method,body){
    if(!method)return {running:false,checkpoint:url==="s/effective"?checkpoint:null};
    posts.push([url,JSON.stringify(body)]);
    return {running:false,resuming:true,id:"j",scope:"page",completed:2,total:2,known:2,failed:0,unknown:0};
  }};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../planetary_workbench/web/effective.js"),"utf8"),context);
const wait=()=>new Promise(resolve=>setImmediate(resolve));
async function open(id){
  context.onlinePage.id=context.onlineSession=id;
  context.window.effectiveUI.controls();
  await wait();
}
(async()=>{
  await wait();
  const panel=$("ef-status").afterItem,[message,resume,discard]=panel.children;
  assert.equal(panel.hidden,false);
  assert.match(message.textContent,/第 1 景.*2 块.*R1C1、R1C2.*仅本地/);
  context.confirm=()=>false;
  assert.equal(await context.window.effectiveUI.start("page",["scene3"],true,true),false);
  assert.equal(posts.length,0,"取消替换不能开始重算");
  assert.equal(panel.hidden,false);
  context.confirm=()=>true;
  $("ef-force").checked=true;
  await open("other");
  assert.equal(panel.hidden,true);
  assert.equal($("ef-force").checked,false,"切换检索时恢复缓存复用");
  await open("s");
  assert.equal(posts.length,0);
  const prompts=[];
  context.confirm=message=>{prompts.push(message);return false;};
  Object.assign(context.onlinePage,{revision:3,effective_current:false,selected_count:50,total_loaded:1419});
  context.window.effectiveUI.controls();
  assert.equal($("ef-region").hidden,false);
  assert.match($("ef-region-label").textContent,/版本 3/);
  for(const args of [["selected",[],false],["page",["one"],true],["retry_selected",[],false],["all",[],false]]){
    assert.equal(await context.window.effectiveUI.start(...args),false);
  }
  resume.onclick();
  assert.equal(prompts.length,5,"旧区和大范围读取共用一次确认");
  assert(prompts.every(text=>text.includes("旧研究区")&&text.includes("版本 3")));
  assert.match(prompts[0],/已勾选 50 景.*[\s\S]*官方产品页/);
  assert.match(prompts[1],/仅读取本地/);
  assert.match(prompts[4],/断点/);
  assert.equal(posts.length,0,"取消旧区核验或续算不能读取影像");
  context.onlinePage.effective_current=true;
  context.window.effectiveUI.controls();
  assert.equal($("ef-region").hidden,true);
  context.confirm=()=>true;
  resume.onclick();
  await wait();
  assert.deepEqual(posts,[["s/effective",'{"resume":"check-2"}']]);
  assert.deepEqual(started,[["page",checkpoint.ids]]);
  assert.equal(panel.hidden,true);
  await open("other");await open("s");
  await discard.onclick();
  assert.deepEqual(posts[1],["s/effective",'{"discard":"check-2"}']);
  assert.equal(panel.hidden,true);
  Object.assign(context.onlinePage,{area_key:"region-v4",selection_key:"a-b"});
  for(const scope of ["selected","retry_selected","all"]){
    await context.window.effectiveUI.start(scope,[],true,false);
    const body=JSON.parse(posts.at(-1)[1]);
    assert.equal(body.expected_area_key,"region-v4");
    assert.equal(body.expected_selection_key,scope==="all"?undefined:"a-b");
  }
  // 当前页的可见编号只属于列表。两种重试均使用所选核心块，保留参数，不扩大到全区。
  const plan={tile_ids:["R1C1"],options:{mode:"grid",rows:2,cols:2,sample_m:5},ids:["page-only"]};
  context.window.partitionUI={busy(){},submission:()=>plan};
  Object.assign(context.onlinePage,{selected_count:2,total_loaded:5});
  $("ef-local").checked=false;
  const warnings=[];
  context.confirm=text=>{warnings.push(text);return true;};
  for(const [id,kind] of [["ef-retry-selected","retry_selected"],["ef-retry","retry"]]){
    await $(id).onclick();
    const body=JSON.parse(posts.at(-1)[1]);
    assert.equal(body.scope,kind);
    assert.deepEqual(body.ids,[]);
    assert.deepEqual(body.options,plan.options);
    assert.deepEqual(body.tile_ids,plan.tile_ids);
    assert.equal(body.expected_selection_key,kind==="retry_selected"?"a-b":undefined);
  }
  assert.equal(warnings.length,0);
  context.onlinePage.total_loaded=100;
  await $("ef-retry").onclick();
  assert.equal(warnings.length,1);
  assert.match(warnings[0],/全部候选 100 景.*所选 1 块/);
  const before=posts.length;
  context.window.partitionUI.submission=()=>{throw Error("请重新预览");};
  await $("ef-retry-selected").onclick();
  assert.equal(posts.length,before);
  assert.match($("ef-status").textContent,/重新预览/);
  delete context.window.partitionUI;
  context.api=async()=>({id:"failed",running:false,scope:"selected",total:2,completed:2,
    known:1,failed:1,unknown:0,fallback:1,last_failure:"离线读取失败"});
  await context.window.effectiveUI.start("selected",[],true,true);
  assert.equal($("ef-status").dataset.retained,"true","有旧缓存时也要让概览保留失败提示");
  assert.match($("ef-status").textContent,/1 景失败.*离线读取失败.*仍显示旧结果/);
  let refresh=0;
  context.loadOnlinePage=async()=>{refresh++;};
  context.api=async()=>{throw Object.assign(Error("范围已变"),{status:409});};
  await assert.rejects(context.window.effectiveUI.start("selected",[],true,false),/范围已变/);
  assert.equal(refresh,1,"其他窗口切换勾选后应刷新列表");
  let projections=0,projection;
  Object.assign(context,{dirty:false,saving:false,productionUI:{useSelection(){projections++;}},
    loadCatalog:async()=>{},api:async(url,method,body)=>{
      projection=[url,JSON.parse(JSON.stringify(body))];
      throw Object.assign(Error("勾选范围已变化"),{status:409});
    }});
  $("ef-status").hidden=true;
  await $("ef-project-selected").onclick();
  assert.deepEqual(projection,["s/effective-projection",{ids:[],expected_area_key:"region-v4",expected_selection_key:"a-b"}]);
  assert.equal(refresh,2);
  assert.equal($("ef-status").hidden,false);
  assert.match($("ef-status").textContent,/勾选范围已变化/);
  context.api=async()=>({ids:["input-a","input-b"],mode:"geometry",resolution_m:5});
  context.loadCatalog=async()=>{context.onlinePage.selection_key="c-d";};
  await $("ef-project-selected").onclick();
  assert.equal(projections,0,"等待目录时换景不能覆盖投影草稿");
  await $("ef-project-selected").onclick();
  assert.equal(projections,1);
  // 从未知项将仅本地偏好临时改为允许预览。提交等待、后台运行和结束三个时段分别核对。
  let accept,finish;
  context.api=(url,method)=>new Promise(resolve=>{if(method)accept=resolve;else finish=resolve;});
  $("ef-local").checked=true;
  const task=context.window.effectiveUI.start("page",["scene3"],false,false);
  const locked=()=>["scope","local","force"].every(k=>$("ef-"+k).disabled);
  assert.ok(locked(),"等待提交应答时锁定参数");
  assert.equal($("ef-local").checked,false);
  const info={id:"j2",scope:"page",local_only:false,force:false,running:true,total:1};
  accept(info);
  await task;
  assert.ok(locked(),"运行期间保持锁定");
  assert.equal($("ef-local").checked,false);
  finish({...info,running:false,completed:1});
  await wait();
  assert.equal($("ef-local").checked,true,"任务结束恢复原偏好");
  assert.equal($("ef-local").disabled,false);
  context.api=async()=>{throw Error("拒绝提交");};
  await assert.rejects(context.window.effectiveUI.start("page",["scene3"],false,true),/拒绝提交/);
  assert.equal($("ef-local").checked,true,"提交失败也应恢复偏好");
  assert.equal($("ef-force").checked,false);
  console.log("离线检查通过，断点按检索隔离，需手动继续，可单独清除。");
})().catch(error=>{console.error(error);process.exitCode=1;});
