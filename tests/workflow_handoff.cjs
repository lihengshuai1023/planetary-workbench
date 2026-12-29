"use strict";
// Offline board exercise. No real jobs, file imports or background workers.
const assert=require("node:assert/strict");
const nodes=new Map(),calls=[];
const element=(type,text="")=>({
  type,textContent:text,dataset:{},children:[],isConnected:true,classList:{toggle(){},add(){}},
  focus(){document.activeElement=this;},
  set disabled(value){
    this.off=value;
    if(value&&document.activeElement===this)document.activeElement=document.body;
  },
  get disabled(){return !!this.off;},
  append(...kids){this.children.push(...kids);},replaceChildren(...kids){this.children=kids;},
  before(){},addEventListener(){},setAttribute(){},click(){return this.onclick();}
});
const byId=id=>{
  if(!nodes.has(id))nodes.set(id,element("div"));
  return nodes.get(id);
};
const find=(elem,key)=>elem.dataset.wf===key?elem:elem.children.map(e=>find(e,key)).find(Boolean);
const ids=["one","two","three"];
const base={task_id:"task",revision:1,has_region:true,route:"dem",goal_route:"dem",routes:{dem:"立体 DEM"},
  targets:{},runs:[],lineage:[],nodes:[],warnings:[],network:{total:0},label_review:{},historical_camera_sampling:{},
  acquisition:{searches:1,manifests:1},selected_inputs:3,catalog_count:3,selected_ids:ids};
const top={current:true,related:true,target_match:true,matches_selection:true,region:true,revision:1,status:"succeeded",
  id:"parent",hash:"h",title:"相机准备",mode:"camera",layers:[],preparation:true,camera_inputs:{total:3,guided:true,registered:0}};
let data,accepted=false;
Object.assign(global,{
  window:global,document:{body:{}},$:byId,node:element,current:{goal:"stereo_dem",id:"task",revision:1},goals:{},dirty:false,saving:false,
  Option:class{},fail(e){throw e;},confirm:()=>accepted,downloadBusy:false,onlineBusy:false,transferBusy:false,
  onlineSession:"session",loadDownloadPreparation(id){calls.push(["manifest",id]);},
  downloadManifest:{id:"manifest",search_id:"session",task_id:"task",smart_selection:true},
  viewSavedManifest(){calls.push("showManifest");},
  api:async(url,method)=>{assert.equal(url,"tasks/task/workflow-board");assert.equal(method,"POST");return data;},
  workbenchView:{show(view){byId("workspace").dataset.view=view;},continuation(){return null;}},
  productionUI:{prepareWorkflow(stage,inputs,live){assert.ok(live());calls.push([stage,inputs]);},
    async showRun(id){calls.push(["run",id]);return top;}},
  computeUI:{showOrder(...a){calls.push(a);}},controlUI:{showVersion(v){calls.push(v);}},
  refreshTransfers(...a){calls.push(a);},selectionUI:{resumeStereo(id){calls.push(["stereo",id]);}}
});
byId("prod-ground-network").onclick=()=>calls.push("register");
require("../planetary_workbench/web/workflow.js");
async function check(changes={}){
  data={...base,...changes};
  calls.length=0;
  await byId("workflow-plan").onclick();
  assert.equal(byId("wf-hint").textContent,"");
  assert.deepEqual(calls,[]);
  return find(byId("workflow-nodes"),"next");
}
(async()=>{
  data=base;
  workflowUI.open();
  const refresh=byId("workflow-plan"),route=byId("wf-route");
  global.dirty=true;
  refresh.focus();await refresh.onclick();
  assert.equal(document.activeElement,refresh,"草稿状态也应保留刷新按钮焦点");
  assert.ok(route.disabled&&!refresh.disabled);
  global.dirty=false;
  for(const field of [refresh,route,byId("wf-focus")]){
    field.focus();await check();
    assert.equal(document.activeElement,field,"暂时禁用后应恢复原焦点");
  }
  refresh.focus();
  const delayedRefresh=check();
  route.focus();await delayedRefresh;
  assert.equal(document.activeElement,route,"用户已转向其他控件，不再抢回焦点");
  refresh.focus();
  const scrolled=check();
  workbenchView.activity=1;await scrolled;
  assert.equal(document.activeElement,document.body,"滚动页面后不应抢回焦点");
  await (await check()).click();
  assert.deepEqual(calls,[["dem",ids]]);
  const nonOrtho=await check({route:"mosaic",selected_tiffs:3,selected_non_ortho:2});
  assert.equal(nonOrtho.textContent,"核对本地输入");
  assert.deepEqual(calls,[]);
  await (await check({route:"stereo_dom"})).click();
  assert.deepEqual(calls,[["camera",ids]]);
  const local={...top,mode:"pairs",preparation:false,pairs:{succeeded:2},pair_mode:"local"};
  const viewLocal=await check({lineage:[local]});
  assert.equal(viewLocal.textContent,"查看成果");
  await viewLocal.click();
  assert.deepEqual(calls,[["run","parent"]]);
  assert.equal((await check({lineage:[{...local,pair_mode:undefined}]})).textContent,"准备 DEM 融合");
  byId("df-join").onclick=()=>calls.push("join");
  const finalOrtho={...top,mode:"final_ortho",preparation:false,other_orthos:2};
  const choose=await check({route:"stereo_dom",lineage:[finalOrtho]});
  assert.equal(choose.textContent,"选择跨组正射");
  await choose.click();
  assert.deepEqual(calls,[["run","parent"],"join"]);
  const single=await check({route:"stereo_dom",lineage:[{...finalOrtho,other_orthos:0}]});
  assert.equal(single.textContent,"准备 DOM 融合");
  const combined={...top,mode:"stereo_dom",preparation:false,layers:[
    {id:"dem",kind:"dem",valid:1,area:3,basis:"actual"},
    {id:"mosaic",kind:"mosaic",valid:3,area:3,basis:"actual"}]};
  assert.equal((await check({route:"dem",lineage:[combined]})).textContent,"定位缺口");
  assert.equal((await check({route:"stereo_dom",lineage:[combined]})).textContent,"查看成果");
  const older={...top,mode:"pairs",preparation:false,target_match:false};
  const updated={...combined,id:"recent",mode:"terrain_fusion",retargeted_inputs:[older.id],
    layers:[{id:"merged",kind:"dem",basis:"stereo",valid:3,area:3}]};
  assert.equal((await check({lineage:[updated,older]})).textContent,"查看成果");
  assert.equal((await check({lineage:[{...updated,retargeted_inputs:[]},older]})).textContent,"按当前输入规划");
  assert.equal((await check({lineage:[updated,{...older,current:false}]})).textContent,"按当前输入规划");
  for(const [override,expected] of [[{},"查看成果"],[{coverage_ok:false},"定位问题"],
      [{spacing_ok:false},"定位问题"],[{gap_ok:null},"定位问题"],[{coverage_ok:null},"定位问题"]]){
    const layer={id:"display",kind:"dom_fusion",basis:"usable",area:100,valid:100,final:100,
      target:{coverage_ok:true,spacing_ok:true,gap_ok:true,...override}};
    const row={...top,mode:"dom_fusion",preparation:false,layers:[layer]};
    const next=await check({lineage:[row],targets:{settings:{max_gap_m2:5}}});
    assert.equal(next.textContent,expected);
  }
  const selection={version:1,input_ids:ids,linked:3,count:4,manifest_id:"manifest",batch:{id:"batch",status:"failed"},
    stereo:{pending:["B"],primary_missing:["B"],backup_missing:[],other_missing:[],linked:3,total:4}};
  await (await check({acquisition:{selection}})).click();
  assert.deepEqual(calls,[["batch",{exact:true}]]);
  await (await check({acquisition:{selection:{...selection,search_id:"session",batch:null}}})).click();
  assert.deepEqual(calls,[["manifest","manifest"],"showManifest"]);
  selection.stereo.primary_missing=[];selection.stereo.backup_missing=["B"];
  await (await check({acquisition:{selection}})).click();
  assert.deepEqual(calls,[["stereo","manifest"]]);
  const cameras=await check({lineage:[top]});
  await cameras.click();assert.deepEqual(calls,[]);
  accepted=true;await cameras.click();assert.deepEqual(calls,[["run","parent"],"register"]);
  await (await check({lineage:[{...top,attempt:null}]})).click();
  assert.deepEqual(calls,[["run","parent"],"register"]);
  const network={matches:true,via_camera:true,current:true,id:"cn",version:"v",solution:"sol",solution_sha256:"digest"};
  await (await check({lineage:[top],network})).click();
  assert.deepEqual(calls,[{run_id:"cn",version:"v",adjustment:{id:"sol",sha256:"digest"}}]);
  const order={title:"接续",status:"blocked",message:"缺文件",id:"dispatch",run_id:"child",remaining:["最终正射"]};
  await (await check({lineage:[{...top,order}]})).click();
  assert.deepEqual(calls,[["dispatch","child"]]);
  await (await check({lineage:[{...top,order}],unverified_chain:true})).click();
  assert.deepEqual(calls,[["run","parent"]]);
  const handoff={id:top.id,key:"frozen",kind:"camera",pending:true,count:3};
  const startWatch=async()=>{
    await check({lineage:[{...top,active:true}],path:{stages:[],handoff}});
    return find(byId("workflow-nodes"),"follow");
  };
  const follow=await startWatch();
  await follow.click();
  assert.equal(follow.textContent,"停止等待");
  await follow.click();
  assert.deepEqual(calls,[]);
  const stale=await startWatch();
  data={...data,path:{stages:[],handoff:{...handoff,key:"changed",pending:false}}};
  await stale.click();
  assert.match(byId("wf-hint").textContent,/停止接续/);
  assert.deepEqual(calls,[]);
  global.taskTicket=1;
  const changing=await startWatch();
  data={...data,lineage:[top],path:{stages:[],handoff:{...handoff,pending:false}}};
  const old=changing.click();
  global.taskTicket++;
  await old;
  assert.deepEqual(calls,[]);
  const replacement=await startWatch(),originalTimeout=global.setTimeout,originalApi=global.api;
  let poll,resolvePoll;
  try{
    global.setTimeout=fn=>{poll=fn;return 0;};
    await replacement.click();
    global.api=()=>new Promise(resolve=>{resolvePoll=resolve;});
    const delayed=poll();
    await replacement.click();
    global.api=originalApi;
    await replacement.click();
    resolvePoll({...data,lineage:[top],path:{stages:[],handoff:{...handoff,pending:false}}});
    await delayed;
    assert.deepEqual(calls,[]);
    assert.equal(replacement.textContent,"停止等待");
    await replacement.click();
  }finally{global.api=originalApi;global.setTimeout=originalTimeout;}
  const approved=await startWatch();
  data={...data,lineage:[top],path:{stages:[],handoff:{...handoff,pending:false}}};
  await approved.click();
  assert.deepEqual(calls,[["run","parent"],"register"]);
  const pause=await check({lineage:[{...top,order:{...order,status:"held",manual_review:true}}]});
  assert.match(pause.textContent,/待复核/);
  await pause.click();
  assert.deepEqual(calls,[["dispatch","child"]]);
  const leave=await startWatch();
  const pending=leave.click();
  workflowUI.close();
  await pending;
  assert.deepEqual(calls,[]);
  workflowUI.open();
  await startWatch();
  const post=global.api;
  global.api=async (url,method,body)=>{
    if(!url.endsWith("/workflow-follow"))return post(url,method,body);
    assert.equal(method,"POST");
    if(body.action==="start"){
      assert.equal(body.confirm,true);assert.equal(body.prior,null);assert.equal(body.key,handoff.key);
      data.follow={active:true,receipt:"r1",source_id:top.id,kind:"camera",status:"waiting",revision:1,message:"等待"};
    }else{
      assert.deepEqual(body,{action:"cancel",receipt:"r1"});
      data.follow={...data.follow,active:false,status:"cancelled"};
    }
    return data.follow;
  };
  await find(byId("workflow-nodes"),"follow-persist").click();
  assert.ok(!find(byId("workflow-nodes"),"follow"));
  workflowUI.close();
  workflowUI.open();
  await byId("workflow-plan").onclick();
  await find(byId("workflow-nodes"),"follow-stop").click();
  assert.equal(data.follow.status,"cancelled");
  assert.ok(find(byId("workflow-nodes"),"follow"));
  global.api=post;
  const active={active:true,receipt:"r2",source_id:top.id,kind:"camera",status:"registering",revision:1,message:"登记中"};
  const fresh={...top,attempt:1},ready={lineage:[fresh],path:{stages:[],handoff:{...handoff,pending:false}}};
  // Starting a background wait and a page watch in quick succession must not
  // allow the user to authorize the same registration twice.
  const fast=await startWatch();
  let resolvePost;
  global.api=(path,...args)=>path.endsWith("/workflow-follow")?new Promise(resolve=>{resolvePost=resolve;}):post(path,...args);
  const posting=find(byId("workflow-nodes"),"follow-persist").click();
  data={...base,...ready};
  await fast.click();
  assert.match(byId("wf-hint").textContent,/正在提交/);
  assert.deepEqual(calls,[]);
  resolvePost(active);
  await posting;
  global.api=post;
  const occupied=await check({...ready,follow:active});
  assert.ok(!find(byId("workflow-nodes"),"cameras"));
  await occupied.click();
  assert.deepEqual(calls,[["run","parent"]]);
  global.fail=e=>calls.push(e.message);
  const otherWindow=await check(ready);
  data={...data,follow:active};
  await otherWindow.click();
  assert.match(calls[0],/后台接续/);
  assert.equal(calls.length,1);
  const staleWatch=await startWatch();
  data={...base,...ready,follow:{...active,status:"done",active:false}};
  await staleWatch.click();
  assert.match(byId("wf-hint").textContent,/后台接续/);
  assert.deepEqual(calls,[]);
  for(const [change,message] of [[{attempt:2},/重新执行/],[{current_revision:2},/版本/]]){
    const next=await check(ready);
    productionUI.showRun=async()=>({...fresh,...change});
    await next.click();
    assert.equal(calls.length,1);
    assert.match(calls[0],message);
  }
  // A catalogue read failure must not leave a completed registration displayed as active.
  try{
    global.setTimeout=fn=>{poll=fn;return 0;};
    await check({...ready,follow:active});
    data={...data,follow:{...active,status:"done",active:false}};
    global.api=(path,...args)=>path.endsWith("/workflow-follow")?data.follow:post(path,...args);
    global.loadCatalog=()=>{throw Error("模拟故障");};
    await poll();
    assert.ok(!find(byId("workflow-nodes"),"follow-stop"));
    assert.ok(find(byId("workflow-nodes"),"follow-dismiss"));
    assert.match(byId("wf-hint").textContent,/列表刷新失败/);
  }finally{global.api=post;global.setTimeout=originalTimeout;}
  // Finishing part 1 moves the board to part 2, but the review targets part 1.
  const part={...selection,search_id:"session",manifest_id:"part1",parts:[{id:"part1"},{id:"part2"}]};
  const batch={kind:"batch",id:"batch",key:"batchkey",pending:false,count:4};
  selectionUI.resumeRegistered=(m,s)=>calls.push(["resume",m,s]);
  for(const scenario of ["split","replaced","offline"]){
    await check({acquisition:{selection:part},path:{stages:[],handoff:batch}});
    global.loadCatalog=()=>{if(scenario==="offline")throw Error("模拟故障");};
    global.api=async (url,method,body)=>{
      if(!url.endsWith("/workflow-register"))return post(url,method,body);
      calls.push("import");
      const updated={...part,manifest_id:"part2",version:scenario==="replaced"?2:1};
      data={...data,acquisition:{selection:updated},path:{stages:[],handoff:null}};
      return {manifest:"part1",remaining:1,linked:3,stereo:true};
    };
    await find(byId("workflow-nodes"),"follow").click();
    assert.ok(!find(byId("workflow-nodes"),"follow"));
    assert.match(byId("wf-hint").textContent,/登记完成/);
    if(scenario==="split")assert.deepEqual(calls,["import",["resume","part1",true]]);
    else{
      assert.deepEqual(calls,["import"]);
      assert.match(byId("wf-hint").textContent,scenario==="offline"?/列表刷新失败/:/方案已变化/);
    }
  }
  console.log("任务总览离线接续检查通过");
})().catch(e=>{console.error(e);process.exitCode=1;});
