"use strict";
// Drive the real controls with synthetic snapshots, a manual polling clock and delayed replies.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function pending(){
  let resolve,reject;
  const promise=new Promise((ok,no)=>{resolve=ok;reject=no;});
  return {promise,resolve,reject};
}
function ui(file,api){
  const nodes=new Map(),timers=new Set(),errors=[];
  function element(tag,textContent=""){
    return {tag,textContent,children:[],dataset:{},options:[],classList:{toggle(){}},value:"",
      append(...items){this.children.push(...items);},replaceChildren(...items){this.children=items;},
      querySelector(){return this.inner??=element("div");},
      querySelectorAll(type){return this.children.flatMap(c=>c.tag===type?[c]:c.querySelectorAll(type));},
      reset(){},setAttribute(){},closest(){return null;},get lastChild(){return this.children.at(-1);}
    };
  }
  const $=key=>{if(!nodes.has(key))nodes.set(key,element("div"));return nodes.get(key);};
  const tabs=["aux","directory"].map(id=>{const e=$(id);e.dataset.dc=id;return e;});
  $("workspace").dataset.view="data-center";$("cq-filter").value="all";
  const ctx={$,window:{computeChain:{close(){}}},current:{id:"A"},node:element,api,
    catalogPage:{selected:1,total:1},selectionPending:false,confirm:()=>true,fail:e=>errors.push(e.message),
    document:{querySelectorAll:()=>tabs,activeElement:element("body")},
    setTimeout(fn){timers.add(fn);return fn;},clearTimeout:fn=>timers.delete(fn)};
  vm.runInNewContext(fs.readFileSync("planetary_workbench/web/"+file+".js","utf8"),ctx);
  async function tick(){
    assert.equal(timers.size,1,"exactly one pending poll");
    const [f]=timers;timers.delete(f);f();await flush();
  }
  return {$,ctx,tick,timers,errors};
}
const contents=e=>[e.textContent,...e.children.map(contents)].join(" ");
const running=id=>({running:true,directory_job:true,source:"shadowcam",stage:"fetch",requests:3,
  received:2,total:7,request_id:id});
const idle={running:false};
function directory(){
  const range=["0001-01-01","9999-12-31"];
  const state={progress:idle,stops:[],posts:[],count:2};
  const view=ui("data-center",async(path,method,body)=>{
    if(path==="data/sources")return {roots:[],imports:{missions:[]},cache:{missions:[]}};
    if(path.endsWith("/auxiliary"))return {status:"idle"};
    if(path.endsWith("/progress")){
      if(method!=="POST")return state.progress;
      state.stops.push([path,body.stop]);return state.stop;
    }
    assert.ok(path.endsWith("/directory"));
    if(method==="POST"){state.posts.push(body.action);return state.post;}
    const entry=(source,n)=>({source,bytes:30,count:n?1:7,ranges:[range],latest:"2026-10-01",
      pending:n?{start:range[0],end:range[1],count:n}:null});
    return [entry("shadowcam",state.count),entry("lroc_nac",11)];
  });
  const {$,ctx}=view,dc=ctx.window.dataCenter,list=$("dc-directory-list"),pause=$("dc-directory-pause");
  ctx.window.workbenchView={show(){dc.open();}};
  const note=()=>$("dc-progress").textContent;
  const resume=()=>list.querySelectorAll("button").find(b=>b.textContent==="继续同步");
  const visit=async tab=>{$(tab).onclick();await flush();};
  const open=async()=>{dc.openDirectory();await flush();};
  return {...view,state,list,pause,note,resume,visit,open};
}

async function rejoin(){
  const {state,open,visit,tick,pause,note,list,resume,timers,errors}=directory();
  await open();
  const request=pending(),stop=pending();
  state.post=request.promise;
  const done=resume().onclick();
  await tick(); // Request sent but not yet visible to progress.
  assert.ok(resume().disabled);
  state.progress=running("first");await tick();
  assert.equal(pause.dataset.request,"first");
  await visit("aux");await visit("directory");
  assert.equal(pause.dataset.request,"first");
  assert.match(note(),/已获取 2/);
  state.stop=stop.promise;
  const sent=pause.onclick();await pause.onclick();
  assert.deepEqual(state.stops,[["tasks/A/searches/progress","first"]]);
  await tick();assert.ok(pause.disabled);assert.match(note(),/正在暂停/);
  state.count=3;state.progress=idle;await tick();
  assert.match(note(),/已暂停/);assert.doesNotMatch(note(),/正在|已获取/);
  assert.match(contents(list),/已保存 3 条/);
  assert.ok(!resume().disabled&&pause.hidden&&!pause.dataset.request);
  assert.equal(timers.size,0);

  const next=pending();state.post=next.promise;
  const again=resume().onclick();
  state.progress=running("second");await tick();
  request.reject(Error("已停止本次检索"));stop.reject(Error("迟到的停止错误"));
  await Promise.all([done,sent]);
  assert.ok(!pause.disabled&&pause.dataset.request==="second"&&resume().disabled);
  assert.match(note(),/正在同步/);assert.deepEqual(errors,[]);
  const late=pending();state.progress=late.promise;await tick();
  state.count=0;state.progress=idle;next.resolve([]);await again;
  late.resolve(running("second"));await flush();
  assert.ok(pause.hidden&&!pause.dataset.request);assert.match(note(),/同步完成/);
  assert.equal(timers.size,0);assert.deepEqual(state.posts,["resume","resume"]);
}

async function changingJob(){
  const {state,open,pause,tick,note,errors,ctx,timers}=directory();
  state.progress=running("old");await open();
  const stop=pending();state.stop=stop.promise;
  const sent=pause.onclick();
  state.progress={...running("new"),stage:"index",processed:3};await tick();
  stop.reject(Error("old"));await sent;
  assert.equal(pause.dataset.request,"new");assert.ok(!pause.disabled);
  assert.match(note(),/正在建立空间索引/);assert.deepEqual(errors,[]);
  state.stop=Promise.reject(Error("停止请求失败"));await pause.onclick();
  assert.deepEqual(errors,["停止请求失败"]);assert.ok(!pause.disabled);
  state.stop=idle;await pause.onclick();
  state.count=0;state.progress=idle;await tick();
  assert.equal(note(),"","另一个来源的断点不代表本次已暂停");
  const old=pending();state.progress=old.promise;await open();
  ctx.current.id="B";state.progress=running("B1");await open();
  old.resolve(running("A2"));await flush();
  assert.equal(pause.dataset.request,"B1");
  const late=pending();state.progress=late.promise;await tick();
  ctx.window.dataCenter.close();late.reject(Error("离开后返回"));await flush();
  assert.equal(timers.size,0);assert.deepEqual(errors,["停止请求失败"]);
}

async function transient(){
  const {state,open,tick,note,resume,timers}=directory();
  let read=0;
  state.progress={then(resolve,reject){read++;reject(Error("超时"));}};
  await open();assert.ok(resume().disabled);assert.match(note(),/重试/);
  state.progress=idle;await tick();
  assert.equal(read,1);assert.equal(note(),"");assert.ok(!resume().disabled);
  assert.equal(timers.size,0);
}
async function queue(){
  const resources={cpu:8,ram_mib:4096,scratch_mib:2048,gpu:true,vram_mib:1024};
  const assigned={...resources,cpu:3,gpu:false};
  const job={task_id:"B",status:"running",resources,assigned,info:{task_name:"任务 B",title:"投影",steps:3,auto_gpu:true}};
  const local={...job,task_id:"A",id:"1",engine:"production",completed:1};
  const data={active:[job],items:[],totals:{},config:{parallel:2,cpu:12,ram_mib:8192,
    disk_keep_mib:1024,ram_keep_mib:1024,gpu:true},host:{available_mib:16384,free_mib:8192,gpus:[{name:"test",available:2048}]}};
  const {$,ctx}=ui("compute",async()=>data);
  const host=()=>contents($("cq-host")),other=()=>contents($("cq-others").querySelector("div"));
  const own=()=>contents($("cq-list"));
  const refresh=async()=>{await $("cq-refresh").onclick();assert.equal($("cq-message").textContent,"");};
  ctx.window.computeUI.open();await flush();
  assert.match(host(),/已分配 3 \/ 12 核/);assert.match(other(),/任务 B · 投影 · 已分配 3 核（申请 8 核）/);
  assert.match(other(),/申请 GPU，已改用 CPU/);assert.match(host(),/0 \/ 1 已预留/);
  data.active=[{...job,status:undefined}];await refresh();assert.match(other(),/已分配 3 核/);
  data.active=[{...job,assigned:undefined}];await refresh();
  assert.match(other(),/申请 8 核/);assert.doesNotMatch(other(),/已分配/);
  assert.match(host(),/核数待核对/);assert.doesNotMatch(host(),/已分配 8|NaN/);
  data.active=[{...job,assigned:{cpu:3}}];await refresh();
  assert.match(other(),/已分配 3 核/);assert.match(other(),/内存 待核对/);
  assert.doesNotMatch(other(),/NaN|已改用 CPU/);
  data.active=[{...job,status:"paused"}];data.items=[{...local,status:"paused",assigned:resources}];await refresh();
  assert.ok($("cq-others").hidden);assert.match(host(),/已分配 0 \/ 12 核/);
  assert.match(own(),/申请 8 核/);assert.doesNotMatch(own(),/已分配|分配 GPU|已改用 CPU/);
  data.active=data.items=[{...local,status:"starting",assigned:resources,gpu_index:"2"}];await refresh();
  assert.ok($("cq-others").hidden);assert.match(own(),/已分配 8 核/);assert.match(own(),/GPU 2/);
  assert.doesNotMatch(own(),/GPU 自动分配|申请 8 核/);
}
(async()=>{
  await rejoin();await changingJob();await transient();await queue();
  console.log("目录重访、停止与迟到回执、队列实际分配及历史记录验证通过");
})().catch(e=>{console.error(e);process.exitCode=1;});
