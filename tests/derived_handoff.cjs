"use strict";
// Offline UI checks. No queue or production writer is invoked.
const assert=require("node:assert/strict");
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const event={preventDefault(){}};
const nodes=new Map(),$=id=>nodes.get(id);
class Element {
  constructor(tag,text="",cls=""){
    this.tag=tag;this.textContent=text;this.className=cls;this.children=[];this.classList={toggle(){}};
    this.value="";this.disabled=false;
  }
  set id(id){nodes.set(id,this);this._id=id;}
  get id(){return this._id;}
  set value(v){this._value=String(v);}
  get value(){return this._value;}
  get valueAsNumber(){return this.value===""?NaN:Number(this.value);}
  append(...items){for(const item of items)if(item instanceof Element){item.parentElement=this;this.children.push(item);}}
  add(item){this.append(item);}
  prepend(item){this.children.unshift(item);item.parentElement=this;}
  replaceChildren(...items){this.children=[];this.value="";this.append(...items);}
  querySelectorAll(selector){
    const [tag,flag]=selector.split(":");
    const matches=c=>tag[0]==="#"?c.id===tag.slice(1):c.tag===tag&&(!flag||(flag==="checked"?c.checked:!c.disabled));
    return this.children.flatMap(c=>[...(matches(c)?[c]:[]),...c.querySelectorAll(selector)]);
  }
  querySelector(s){return this.querySelectorAll(s)[0];}
  showModal(){this.open=true;} close(){this.open=false;}
  addEventListener(k,handler){this["on"+k]=handler;}
  click(){if(!this.disabled)return this.onclick();}
  scrollIntoView(){} setAttribute(){}
}
const node=(...args)=>new Element(...args);
function controls(prefix,keys){
  for(const k of keys.split(" "))node("div").id=prefix+"-"+k;
  return key=>$(prefix+"-"+key);
}
const cc=controls("cc","dialog form hint stages track versions load presets source subtitle end save clear close check");
const dt=controls("dt","dialog form fields message title checks start check close queue");
Object.assign(global,{window:global,$,node,current:{id:"task",revision:7},status(){},Option:class extends Element {
  constructor(text,v){super("option",text);this.value=v;}
}});
require("../planetary_workbench/web/compute_chain.js");
require("../planetary_workbench/web/derived_tools.js");

async function branches(){
  const stages=(resolution,n=3)=>[
    {mode:"terrain_fusion",settings:{conflict_m:10}},
    {mode:"final_ortho",settings:{resolution_m:resolution,surface:"stereo",trace_m:0,sun_m:0,tile_size:512}},
    {mode:"dom_fusion",settings:{blend:"multiscale"}}
  ].slice(0,n);
  const answers={defaults:{stages:stages(4)},previous:{items:[
    {id:"long",created:"2026-10-18",stages:stages(2)},{id:"short",created:"2026-10-16",stages:stages(3,1)}]}};
  const calls=[];
  async function send(op,data){
    if(op==="chain_defaults")return answers;
    calls.push({op,data:JSON.parse(JSON.stringify(data))});
    return {hash:"approved",recipe:{...data.recipe,output_shape:[10,15],estimated_mib:1}};
  }
  const open=()=>computeChain.open({id:"item",info:{title:"重算",summary:"两对"}},send,()=>{});
  const select=value=>{cc("versions").value=value;cc("versions").onchange();};
  const load=value=>{select(value);cc("load").click();};
  const edit=value=>{cc("coverage").value=value;cc("form").oninput();};
  const check=async()=>{cc("form").onsubmit(event);await flush();};
  await open();
  cc("review-dom_fusion").checked=true;
  edit("");select("0");
  assert.match(cc("source").textContent,/待载入/);
  assert.equal(cc("resolution_m").value,"4");
  cc("load").click();assert.equal(cc("coverage").value,"");
  assert.ok(cc("coverage").required&&cc("save").disabled);
  assert.match(cc("hint").textContent,/最低纯立体覆盖率/);
  await check();assert.equal(calls.length,0,"不得把必填空值按 0 送检");
  load("1");await check();
  assert.equal(calls[0].data.recipe.stages.length,1);
  assert.equal(calls[0].data.recipe.coverage,0,"不接续正射时门槛不适用");
  load("0");assert.equal(cc("coverage").value,"");
  for(const invalid of ["-1","101"]){
    edit(invalid);load("0");await check();
    assert.equal(cc("coverage").value,invalid);assert.equal(calls.length,1);
  }
  for(const explicit of ["0","100","84.5"]){
    edit(explicit);load("1");load("0");await check();
    assert.equal(cc("coverage").value,explicit);
    assert.equal(calls.at(-1).data.recipe.coverage,+explicit);
    assert.deepEqual(calls.at(-1).data.recipe.pause_before,["dom_fusion"]);
  }
  const reviewed=cc("hint").textContent;
  select("1");
  assert.equal(cc("hint").textContent,reviewed);assert.equal(cc("save").disabled,false);
  assert.match(cc("save").textContent,/表单/);
  select("0");assert.doesNotMatch(cc("source").textContent,/待载入/);
  select("1");await cc("save").click();
  assert.equal(calls.at(-1).op,"chain_save");
  assert.equal(calls.at(-1).data.hash,"approved");
  assert.deepEqual(calls.at(-1).data.recipe,calls.at(-2).data.recipe,"未载入的候选不能进入保存内容");
  delete answers.previous;await open();
  assert.ok(cc("presets").hidden);assert.equal(cc("save").textContent,"保存接续设置");computeChain.close();
}
const source="a".repeat(32),hash="1".repeat(64),planHash="e".repeat(64);
const origin={id:source,hash,revision:3,task_id:"task",attempt:1,status:"succeeded",
  completed:[{id:"merged",files:["product","fill","risks"].map(role=>({role,sha256:hash}))}]};
const upstream={id:source,hash,revision:3,files:origin.completed[0].files.map(f=>({id:"merged/"+f.role,sha256:f.sha256}))};
function ready(options){
  return {hash:planHash,runnable:true,blockers:[],snapshot:{task_id:"task",revision:7,
    upstream:structuredClone(upstream),options:structuredClone(options),
    steps:options.image_ids?.map((_,i)=>({id:"ortho-"+(i+1),kind:"ortho"})),images:options.image_ids?.map(id=>({id})),
    warnings:[],grids:{output:{width:8,height:8}},budget:{estimated_bytes:1024}}};
}
function approval(enabled){
  assert.equal(dt("check").hidden,enabled);
  for(const k of ["queue","start"]){
    assert.equal(dt(k).hidden,!enabled);
    assert.equal(dt(k).disabled,!enabled);
  }
}
async function groups(){
  const components=[[0,1],[2,3]].map((indices,n)=>({indices,binding:{id:"camera"+n}}));
  const run={...origin,snapshot:{grids:{output:{resolution_m:4}},camera_solution:{components},
    images:["A","B","C","D"].map(id=>({id,product_id:id}))}};
  const step={result:{raster:{valid_pixels:1},fusion:{stereo:{},fill:{}}}};
  let reply,chosen;
  global.api=(path,method,opts)=>new Promise(resolve=>{reply=()=>resolve(ready(opts));});
  global.computeUI={add:(kind,data)=>{chosen=data.options.image_ids;}};
  global.imagePicker={checklist({items,changed}){items[0].box.checked=false;changed();}};
  const currentIds=()=>dt("fields").querySelectorAll("input:checked").map(c=>c.value);
  const group=i=>{dt("component").value=i;dt("component").onchange();};
  derivedTools.ortho(node("div"),run,step,false);dt("ortho").click();
  assert.deepEqual(currentIds(),["A","B"]);dt("conditions").click();
  const first=dt("form").onsubmit(event);
  group(1);dt("none").click();reply();await first;approval(false);
  assert.ok(dt("check").disabled&&dt("queue").disabled&&dt("start").disabled);
  group(0);assert.deepEqual(currentIds(),["B"]);
  group(1);assert.deepEqual(currentIds(),[],"曾取消全选的组不能重新默认全选");
  dt("all").click();dt("conditions").click();group(0);
  const again=dt("form").onsubmit(event);reply();await again;approval(true);dt("queue").click();
  assert.deepEqual(chosen,["B"]);
  group(1);assert.deepEqual(currentIds(),["D"]);assert.ok(dt("queue").disabled&&dt("start").disabled);
  group(0);assert.deepEqual(currentIds(),["B"]);assert.ok(dt("queue").disabled);
  dt("close").click();dt("ortho").click();
  assert.deepEqual(currentIds(),["A","B"],"上次弹窗的选择不能覆盖新会话");dt("close").click();
}
async function receipts(){
  const inputs={mode:"final_ortho",parent_id:source,image_ids:["A","B"],surface:"product",
    resolution_m:4,sun_m:0,trace_m:0,follow_tiles:true};
  let options=structuredClone(inputs),plan,send,view,submitCount=0;
  const opened=[];
  const start={id:"2".repeat(32),task_id:"task",revision:7,status:"queued",hash:planHash};
  global.productionUI={showRun:id=>opened.push(id)};
  global.computeUI={add:(kind,data,onView)=>{view=onView;}};
  global.api=async path=>{
    if(path.endsWith("/plan"))return plan;
    submitCount++;
    return send;
  };
  const open=(run=origin)=>derivedTools.open(run,"重正射","开始",()=>({
    ids:()=>options.image_ids||options.ortho_ids,read:()=>options
  }));
  const check=()=>dt("form").onsubmit(event);
  const preview=async()=>{plan=ready(options);await check();approval(true);};
  const imageScope={region:{west:-12,east:22},task_region:null,output_scope:"images"};
  open({...origin,snapshot:imageScope});
  plan=ready(options);Object.assign(plan.snapshot,imageScope);await check();approval(true);
  derivedTools.reset();
  for(const change of [s=>delete s.task_region,s=>s.region={west:1,east:2},s=>s.task_region=imageScope.region,
    s=>delete s.output_scope,s=>s.grids.output.partition_scope={tile_ids:["R1C1"]}]){
    plan=ready(options);Object.assign(plan.snapshot,imageScope);change(plan.snapshot);
    await check();approval(false);
  }
  const partition_scope={tile_ids:["R1C1"]};
  open({...origin,snapshot:{grids:{output:{partition_scope}}}});
  plan=ready(options);await check();approval(false);
  plan.snapshot.grids.output.partition_scope=partition_scope;await check();approval(true);
  open();approval(false);
  for(const corrupt of [
    p=>delete p.hash,p=>delete p.runnable,p=>delete p.blockers,p=>p.blockers.push("未核验"),
    p=>delete p.snapshot.budget,p=>delete p.snapshot.grids.output,p=>p.snapshot.steps=[],
    p=>p.snapshot.steps.pop(),p=>delete p.snapshot.steps[0].kind,p=>p.snapshot.images[0]=null,
    p=>p.snapshot.task_id="other",p=>p.snapshot.revision=3,
    p=>p.snapshot.upstream.hash="0".repeat(64),p=>p.snapshot.upstream.files[0].sha256="wrong",
    p=>p.snapshot.images.reverse(),p=>p.snapshot.options.surface="stereo"
  ]){
    plan=ready(options);corrupt(plan);await check();approval(false);
    assert.match(dt("message").textContent,/回执/);
  }
  plan=ready(options);plan.runnable=false;plan.blockers.push("空间不足");await check();
  assert.match(dt("message").textContent,/空间不足/);approval(false);
  await preview();await dt("queue").click();const stale=view;
  derivedTools.reset();approval(false);await preview();stale();
  assert.ok(dt("dialog").open,"旧方案回调不能关闭本次复核");
  await dt("queue").click();open();view();
  assert.ok(dt("dialog").open,"旧弹窗的队列回调不能关闭新弹窗");
  await preview();options.image_ids[1]="C";await dt("start").click();approval(false);
  assert.equal(submitCount,0,"同数量换景也必须重新检查");options=structuredClone(inputs);
  const retry=structuredClone(origin);
  open(retry);await preview();retry.completed[0].files[0].sha256="4".repeat(64);
  await dt("start").click();approval(false);
  assert.equal(submitCount,0,"同一运行重试改写上游文件后不能继续旧审批");
  open();let resolve;
  plan=new Promise(r=>{resolve=r;});const oldCheck=check();
  current.revision=8;resolve(ready(options));await oldCheck;
  approval(false);assert.ok(dt("check").disabled);assert.ok(!dt("close").disabled);
  current.revision=7;open();await preview();current.revision++;view=null;await dt("queue").click();
  assert.equal(view,null);approval(false);current.revision=7;open();
  for(const wrong of [{id:source},{id:""},{task_id:"other"},{revision:3},{hash:"0".repeat(64)},{status:"failed"}]){
    await preview();send={...start,...wrong};await dt("start").click();
    approval(false);assert.match(dt("message").textContent,/启动回执/);
    assert.ok(dt("dialog").open&&!dt("fields").disabled&&!dt("close").disabled);
  }
  await preview();await dt("queue").click();
  send=new Promise(r=>{resolve=r;});const running=dt("start").click();view();
  assert.ok(dt("dialog").open,"开始后旧队列回调不可关窗");
  assert.ok(dt("close").disabled&&dt("fields").disabled&&dt("start").disabled);
  current.revision=8;resolve(start);await running;approval(false);
  assert.ok(dt("check").disabled&&!dt("close").disabled);
  current.revision=7;open();await preview();send=new Promise(r=>{resolve=r;});
  const late=dt("start").click();open();resolve(start);await late;
  assert.deepEqual(opened,[]);assert.ok(dt("dialog").open);
  await preview();send=start;await dt("start").click();
  assert.equal(dt("dialog").open,false);assert.deepEqual(opened,[start.id]);

  // A DOM refresh can be opened from an added group, not only from its primary parent.
  const secondary="b".repeat(32),file={role:"product",sha256:hash};
  const groupRun={...origin,id:secondary,completed:[{id:"ortho-1",files:[file]}]};
  const stage={id:"ortho-1/product",sha256:hash};
  const dom={mode:"dom_fusion",parent_id:source,ortho_ids:["ortho-1",secondary+":ortho-1"],
    ortho_runs:[{id:secondary,hash}],blend:"best",rules:[{step:"ortho-1",action:"lock",vertices:[[0,0],[1,0],[0,1]]}]};
  const primary={...origin,completed:groupRun.completed};
  for(const refresh of [false,true]){
    options=refresh?{...dom,refresh:{id:"c".repeat(32),hash,policy:"retain"}}:dom;
    open(refresh?groupRun:primary);
    plan=ready(options);
    plan.snapshot.options=Object.fromEntries(Object.entries(plan.snapshot.options).reverse());
    Object.assign(plan.snapshot,{images:[],scenes:options.ortho_ids.map(step=>({step})),
      upstream:{...upstream,files:[stage]},additional_parents:[{...upstream,id:secondary,files:[stage]}],
      steps:[{kind:"dom_fusion",id:"display"}]});
    if(refresh)plan.snapshot.refresh={source:{id:options.refresh.id,hash}};
    Object.assign(plan.snapshot,imageScope);await check();approval(false);
    open({...(refresh?groupRun:primary),snapshot:imageScope});
    await check();approval(true);
    send={...start,id:refresh?options.refresh.id:secondary};await dt("start").click();approval(false);
    assert.deepEqual(opened,[start.id],"关联更新和跨组来源本身不是新运行");
    plan.snapshot.additional_parents[0].hash="0".repeat(64);await check();approval(false);
    plan.snapshot.additional_parents[0].hash=hash;
    if(refresh)delete plan.snapshot.refresh;
    else plan.snapshot.options.rules[0].vertices[0][1]=.2;
    await check();approval(false);
  }
  dt("close").click();
}
(async()=>{
  await branches();await groups();await receipts();
  console.log("接续门槛、手动模板切换、分组子集和迟到审批检查通过");
})().catch(e=>{console.error(e);process.exitCode=1;});
