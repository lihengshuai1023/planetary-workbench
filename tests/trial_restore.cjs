// Exercise the production form, pair editor and trial history together, with no server or production worker.
"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const elements=new Map();
class Element{
  constructor(tag="",text=""){
    this.tag=tag;this.textContent=text;this.value="";this.disabled=this.checked=false;
    this.dataset={};this.listeners={};this.classList={toggle(){},add(){}};
    this.parentElement={nextElementSibling:{}};this.validity={badInput:false,valid:true};
  }
  get id(){return this._id;}
  set id(v){this._id=v;elements.set(v,this);}
  get textContent(){return this.text+this.children.map(c=>c.textContent??c).join("");}
  set textContent(t){this.text=t;this.children=[];}
  get valueAsNumber(){return this.value===""?NaN:Number(this.value);}
  get options(){return this.children;}
  get lastElementChild(){return this.children.at(-1);}
  get nested(){return this.children.flatMap(x=>x instanceof Element?[x,...x.nested]:[]);}
  querySelectorAll(q){return this.nested.filter(n=>q==="[data-key]"?n.dataset.key:q.split(",").includes(n.tag));}
  querySelector(q){return this.querySelectorAll(q)[0]||$(this.tag+" "+q);}
  contains(x){return this.nested.includes(x);}
  add(x){this.append(x);}
  append(...kids){this.children.push(...kids);}
  prepend(...kids){this.children.unshift(...kids);}
  replaceChildren(...kids){this.textContent="";this.append(...kids);if(this.tag==="select")this.value=kids[0]?.value??"";}
  addEventListener(k,f){(this.listeners[k]??=[]).push(f);}
  dispatchEvent(e){return Promise.all((this.listeners[e.type]||[]).map(f=>f(e)));}
  setAttribute(k,v){this[k]=v;}
  removeAttribute(k){delete this[k];}
  before(){}after(){}scrollIntoView(){}focus(){}
}
const node=(...args)=>new Element(...args);
function $(k){if(!elements.has(k))elements.set(k,node(k==="prod-custom-id"?"select":""));return elements.get(k);}
const el=k=>$("prod-"+k);
class Option extends Element{constructor(title,value){super("option",title);this.value=value;}}
for(const k of ["asp_bm","asp_mgm","local_mgm","map_mgm","map_bm","custom"])el("matching").add(new Option(k,k));
const ids=["0","1","2"],files=ids.map((id,i)=>({id,path:"/"+id+".cub",size:100,mtime_ns:"101",selected:i<2,
  sensor:"nac",product_id:"M24200123"+id+"LE"}));
files.push({id:"3",path:"/ref.tif",size:200,mtime_ns:"200"});
const cameras=files.slice(0,3).map(f=>({image_id:f.id,product_id:f.product_id,sensor:f.sensor,group:0}));
const binding={id:"1".repeat(32),version:"2".repeat(32),run_id:"3".repeat(32),solution_sha256:"4".repeat(64)};
const primary={left:"0",right:"1"},backup={left:"1",right:"2",backup_for:0,backup_below:76.5};
const forms=[],prompts=[],unexpected=[];
let run,accept,spec="a".repeat(64);
async function api(url,method="GET",body){
  if(url.endsWith("/draft"))return {version:0,form:null};
  if(url.endsWith("/commands/dense-matchers"))return [{name:"custom_sample",spec_id:spec,title:"测试方法",
    fields:[{name:"BLOCK",type:"integer",preset:"5"}]}];
  if(url.endsWith("/inputs"))return structuredClone(files);
  if(url.endsWith("/production")&&method==="GET")return {items:run?[structuredClone(run)]:[]};
  if(url.endsWith("/history"))return structuredClone(run);
  if(url.endsWith("/plan")&&method==="POST"){
    forms.push(structuredClone(body));
    const options=structuredClone(body);
    if(options.trial&&options.pairs)options.trial_pairs??=options.pairs.map((_,i)=>i);
    const images=options.image_ids.map(id=>{
      const {path,size,mtime_ns}=files.find(f=>f.id===id);
      const attrs=ctx.window.recordJSON.parse(`[8,23,${size},${mtime_ns},888]`);
      const original={id,path,size,attrs};
      return options.camera_solution?{id,original,path:"/updated/"+id+".cub",size:99,attrs:[9,10,99,101,102]}:original;
    });
    return {snapshot:{revision:1,options,steps:[],grids:{},budget:{estimated_bytes:1},images,
      environment:{prefix:"test",tools:{}},warnings:[]},hash:"checked",free_bytes:100,blockers:[],runnable:true};
  }
  unexpected.push(url);throw Error(url);
}
const ctx=vm.createContext({$,node,Option,api,current:null,dirty:false,saving:false,selectionPending:false,Event,
  confirm:msg=>{prompts.push(msg);return accept;},setTimeout:()=>1,clearTimeout(){},CustomEvent:class{},
  document:{dispatchEvent(){},createComment:()=>node(),createTextNode:s=>node("text",s)},
  window:{workbenchView:{showResults(){$("workspace").dataset.view="results-panel";},show(id){$("workspace").dataset.view=id;}},
    heightCheckUI:{close(){},action(){}},cameraChange:{close(){},actions(){}},terrainFusionUI:{actions(){}},domFusionUI:{actions(){}}}});
for(const script of ["record-json","production_progress","production_pairs","trials","production"])
  vm.runInContext(fs.readFileSync("planetary_workbench/web/"+script+".js","utf8"),ctx,{filename:script+".js"});
const ui=ctx.window.productionUI;
const change=(key,value)=>{const field=el(key);field[typeof value==="boolean"?"checked":"value"]=value;return field.dispatchEvent(new Event("change"));};
async function plan(){
  const count=forms.length;
  await el("plan").dispatchEvent(new Event("click"));
  assert.equal(forms.length,count+1,el("hint").textContent);
  assert.equal(el("start").disabled,false,el("hint").textContent);
  return forms.at(-1);
}
async function open(id){
  run=null;accept=true;
  ctx.current={id,revision:1,region:{},reference_dem:{product_id:"3",height_units:"m"}};
  ui.reset(ctx.current);await ui.load();
  prompts.length=0;
}
async function batch(rows=[primary,backup],ref=binding){
  await ui.useSolution(ids,"multi",ref,cameras,{live:()=>true,impact:{revision:1},
    options:{mode:"dem",image_ids:ids,matching:"asp_bm",resolution_m:7,auto_margin:288,camera_solution:ref,
      pairs:rows,backup_limits:{min_direct:60}}});
}
function setMethod(i,value){
  const pick=el("pair-batch").querySelectorAll("select").find(s=>s["aria-label"]==="第 "+i+" 对正式匹配算法");
  pick.value=value;pick.onchange();
}
async function trial(zone="weak",failedBackup=false){
  await change("trial",true);await change("zone","many");
  await change("try-zone-weak",zone==="weak");await change("try-zone-steep",zone==="steep");
  if(!el("pair-batch").hidden)el("trial-pairs").value=failedBackup?"1,2":"1";
  const options=await plan();
  const windows=options.trial.zones.map(zone=>({zone,status:"ready",eligible:2,method:"asp_mgm",records:[]}));
  const group={method:"asp_mgm",ranking:[{method:"asp_mgm",complete:true}],windows,usable:2,comparable:2,records:[],errors:[]};
  const snapshot={images:files.slice(0,options.image_ids.length),options,steps:[],warnings:[]};
  if(options.map_spacing_m||zone==="steep")snapshot.reference=structuredClone(files[3]);
  let comparison;
  if(options.pairs){
    if(options.camera_solution)snapshot.camera_solution={updated:cameras};
    comparison={groups:[{...group,pair:{number:1,indices:[0,1]}}]};
    if(failedBackup)comparison.groups.push({pair:{number:2,indices:[1,2]},method:null,ranking:[],
      windows:windows.map(w=>({zone:w.zone,status:"failed",records:[]})),usable:0,comparable:0,
      reason:"没有落点",records:[],errors:[]});
  }else{
    comparison={...group,method:null,ranking:[],reason:"试窗没有落点",usable:0,comparable:0,
      windows:windows.map(w=>({zone:w.zone,status:"failed",records:[]}))};
  }
  run={id:"history",task_id:ctx.current.id,revision:1,current_revision:1,invalid_steps:{},title:"试验",activity:"",
    status:options.pairs?"partial":"failed",count:0,completed:[],snapshot,trial_comparison:comparison};
  assert.ok(await ui.showRun(run.id),el("message").textContent);
  assert.equal(options.pair_methods,undefined);
  return options;
}
async function click(pattern,blocked=false){
  const button=el("compare").querySelectorAll("button").find(b=>pattern.test(b.textContent));
  assert.ok(button&&!button.disabled,String(pattern));
  await button.onclick();
  if(blocked)assert.match(el("error").textContent,blocked instanceof RegExp?blocked:/输入、页面或处理设置已变化/);
  else assert.equal(el("error").textContent,"");
}
async function catalogPair(){
  await open("group-to-pair");
  await ui.usePair(["0","2"]); // An older manual pair must not trigger a second prompt.
  const selection={version:4,items:ids.map(id=>({scene:id,local:{id,available:true}})),
    groups:[{key:"p",scenes:["0","1"]}],backups:[{primary:"p",scenes:["1","2"],below:76.5}]};
  ctx.api=async(path,...args)=>path.endsWith("/analysis/smart-plan")?selection:api(path,...args);
  await ui.useSolution(ids,"multi",binding,cameras);
  ctx.api=api;
  setMethod(1,"asp_mgm");
  el("pair-min_direct").value="64";el("pair-min_direct").oninput();
  const original=await plan(),menu=el("pair-left");
  assert.deepEqual(original.pairs,[primary,backup]);
  assert.equal(original.selection_version,4);
  const load=()=>$("catalog-process").dispatchEvent(new Event("click"));
  const kept=async()=>{
    assert.equal($("workspace").dataset.view,"input-panel");
    assert.ok(!el("pair-batch").hidden&&!el("start").disabled);
    assert.equal(el("pair-left"),menu);
    assert.deepEqual(await plan(),original);
  };
  let notice="";
  ctx.status=text=>{notice=text;};
  $("workspace").dataset.view="input-panel";
  prompts.length=0;
  files[2].selected=true;
  await load();assert.match(notice,/3 景.*保留/);await kept();
  files[2].selected=false;files[0].selected=false;
  await load();assert.match(notice,/1 景.*保留/);await kept();
  files[0].selected=true;files[0].availability="missing";
  await load();assert.match(notice,/异常.*保留/);delete files[0].availability;await kept();
  ctx.api=async(path,...args)=>{if(path.endsWith("/inputs"))throw Error("目录暂不可用");return api(path,...args);};
  await load();assert.match(notice,/目录暂不可用.*保留/);ctx.api=api;await kept();
  assert.equal(prompts.length,0);
  accept=false;await load();
  assert.equal(prompts.length,1);assert.match(notice,/取消.*保留/);await kept();
  $("workspace").dataset.view="workflow-panel";
  await ui.prepareWorkflow("dem",["0","1"],()=>true);
  assert.equal(prompts.length,2);assert.equal($("workspace").dataset.view,"workflow-panel");
  $("workspace").dataset.view="input-panel";await kept();
  accept=true;prompts.length=0;
  let release;
  ctx.api=async(path,...args)=>{
    if(path.endsWith("/inputs"))await new Promise(resolve=>{release=resolve;});
    return api(path,...args);
  };
  const stale=load();
  $("workspace").dataset.view="control-panel";
  release();await stale;ctx.api=api;
  assert.equal(prompts.length,0);assert.equal($("workspace").dataset.view,"control-panel");
  $("workspace").dataset.view="input-panel";await kept();
  await load();
  assert.equal(prompts.length,1);assert.match(prompts[0],/解除.*清空/);
  assert.equal($("workspace").dataset.view,"production-panel");
  assert.ok(el("pair-batch").hidden&&el("start").disabled&&el("queue").disabled);
  assert.match(el("hint").textContent,/退出编组.*解除.*原件/);
  const result=await plan();
  assert.deepEqual(result.image_ids,["0","1"]);
  for(const key of ["pairs","camera_solution","pair_methods","selection_version","backup_limits"])
    assert.equal(result[key],undefined);
}
async function localBatch(){
  await open("local");
  await change("mode","dem");
  let picked;
  ctx.window.analysisUI={openLocalBatch:keys=>{picked=Array.from(keys);}};
  el("all").onclick();
  assert.deepEqual(picked,ids);
  const sides=files.slice(0,3).map((f,i)=>({id:f.id,product:f.product_id,scene:f.product_id.slice(0,-1),
    input_stage:i===2?"calibrated":"camera",sensor:"LROC NAC",file_version:{path:f.path,size:f.size,mtime_ns:f.mtime_ns}}));
  const pairs=[{left:sides[0],right:sides[1]},{left:sides[1],right:sides[2]}];
  const send=()=>ui.useLocalPairs(pairs,()=>true);
  await change("bundle",true);
  await change("trial",true);
  el("web").checked=true;
  accept=false;
  assert.equal(await send(),false);
  assert.ok(el("trial").checked&&el("web").checked);
  accept=true;
  sides[2].file_version.mtime_ns="102";
  await assert.rejects(send(),/文件已变更/);
  assert.ok(el("trial").checked&&el("web").checked);
  sides[2].file_version.mtime_ns="101";
  assert.ok(await send());
  assert.ok(!el("trial").checked&&!el("web").checked&&!el("pair-batch").hidden);
  assert.equal(el("bundle").disabled,false);
  assert.match(el("pair-batch").textContent,/已初始化.*已定标/);
  assert.doesNotMatch(el("pair-batch").textContent,/平差后智能选片/);
  assert.ok(el("start").disabled);
  assert.equal(forms.length,0);
  const initial=await plan();
  assert.deepEqual(initial.image_ids,ids);
  assert.deepEqual(initial.pairs,[primary,{left:"1",right:"2"}]);
  assert.equal(initial.pair_mode,"local");
  assert.ok(initial.bundle&&initial.output_scope==="images"&&!initial.auto_margin&&!initial.camera_solution&&!initial.spice_web);
  setMethod(2,"local_mgm");
  const pilot=await trial();
  assert.equal(run.snapshot.camera_solution,undefined);
  assert.deepEqual(pilot.trial_pairs,[0]);
  await click(/带入逐对参数/);
  const formal=await plan();
  assert.deepEqual(formal.pairs,initial.pairs);
  assert.deepEqual(formal.pair_methods,["asp_mgm","local_mgm"]);
  assert.ok(formal.pair_mode==="local"&&formal.bundle&&!formal.trial&&!formal.camera_solution);
  let saved;
  ctx.api=async(path,method,body)=>{
    if(!path.endsWith("/draft"))return api(path,method,body);
    if(method==="PUT"){saved=structuredClone(body.form);return {version:1,saved_at:0};}
    return {version:1,revision:1,invalid:[],form:saved};
  };
  await ui.flushDraft();
  assert.deepEqual(saved.order.map(row=>row[0]),ids);
  assert.deepEqual(saved.local_batch.products,files.slice(0,3).map(f=>f.product_id));
  assert.equal(saved.local_batch.trial_picks,"1");
  await open("local-reopened");
  ctx.api=api;
  assert.deepEqual(await plan(),formal);
  await change("trial",true);
  assert.deepEqual((await plan()).trial_pairs,[0]);
  delete ctx.window.analysisUI;
}
async function recipeFlow(){
  const inputs=files.slice(0,3),calls=[];
  const paths=inputs.map(f=>f.path);
  for(const f of inputs)f.path="/"+f.id+"/camera.cub";
  for(const file of inputs)file.input_stage="camera";
  ctx.window.controlUI={useInputs:(...args)=>calls.push(structuredClone(args))};
  const sides=inputs.map(f=>({id:f.id,product:f.product_id,scene:f.product_id.slice(0,-1),
    input_stage:f.input_stage,sensor:"LROC NAC",file_version:{path:f.path,size:f.size,mtime_ns:f.mtime_ns}}));
  const pairs=[{left:sides[0],right:sides[1]},{left:sides[1],right:sides[2]}];
  const direct=()=>ui.useLocalPairs(pairs,()=>true,true);
  await open("from-selection");
  const handoff=ctx.window.controlUI.useInputs;
  ctx.window.controlUI.useInputs=()=>false;
  assert.equal(await direct(),false,"取消切页时应保留选片工作区");
  ctx.window.controlUI.useInputs=handoff;
  assert.ok(await direct());
  const [keys,links,ground,recipe]=calls[0];
  assert.deepEqual(keys,ids);
  assert.deepEqual(links,["1-2","2-3"]);assert.equal(ground,null);
  assert.deepEqual(recipe.files,inputs.map(({id,path,size,mtime_ns})=>({id,path,size,mtime_ns})));
  assert.deepEqual(recipe.pairs,[primary,{left:"1",right:"2"}]);
  await ui.useLocalPairs(pairs,()=>true);
  setMethod(1,"asp_mgm");
  await el("pair-control").onclick();
  assert.equal(calls[1][3].pairs[0].method,"asp_mgm");
  const dem_recipe={...recipe,pairs:[{...primary,method:"asp_mgm"},backup],backup_limits:{min_direct:60}};
  const adjusted={dem_recipe,binding,cameras:[{image_id:"bridge",group:0},...cameras].reverse()};
  const use=(data=adjusted)=>ui.useDemRecipe(data,()=>true);
  await assert.rejects(use({...adjusted,cameras:cameras.slice(0,2)}),/缺少改正相机/);
  await assert.rejects(use({...adjusted,cameras:[...cameras.slice(0,2),{...cameras[2],group:1}]}),/不同分网/);
  await assert.rejects(use({...adjusted,stale:true}),/相机版本不可用/);
  [files[0].path,files[1].path]=[files[1].path,files[0].path];
  await assert.rejects(use(),/已变化/);
  [files[0].path,files[1].path]=[files[1].path,files[0].path];
  files[0].mtime_ns="102";
  await assert.rejects(use(),/已变化/);
  files[0].mtime_ns="101";
  accept=false;
  assert.equal(await use(),false);
  assert.equal((await plan()).pair_mode,"local");
  accept=true;
  assert.ok(await use());
  await change("output-scope","task");
  const opts=await plan();
  assert.deepEqual(opts.image_ids,ids);
  assert.deepEqual(opts.pairs,[primary,backup]);
  assert.deepEqual(opts.pair_methods,["asp_mgm",null]);
  assert.deepEqual(opts.backup_limits,{min_direct:60});
  assert.deepEqual(opts.camera_solution,binding);
  assert.ok(!opts.bundle&&!opts.trial&&!opts.pair_mode);
  assert.ok(!opts.output_scope&&opts.auto_margin&&!el("fuse").hidden);
  await change("output-scope","images");
  assert.ok(el("fuse").hidden&&ui.imageScope());
  const all=await plan();
  assert.deepEqual(all.pairs,opts.pairs);
  assert.equal(all.output_scope,"images");
  assert.ok(!all.auto_margin&&!all.windows&&!el("fuse").disabled&&!el("fuse").hidden);
  let fused;
  ctx.window.computeUI={addFused:checked=>{fused=checked;}};
  el("fuse").onclick();
  assert.deepEqual(JSON.parse(JSON.stringify(fused.options.pairs)),all.pairs);
  assert.equal(fused.options.output_scope,"images");
  await change("output-scope","task");
  assert.deepEqual(await plan(),opts);
  // Do not replace an explicit partition with an image extent on handoff.
  const part={tile_ids:["R1C2"]};
  ui.usePartition(part);
  assert.ok(await use());
  assert.match(el("hint").textContent,/选定分区/);
  const clipped=await plan();
  assert.deepEqual(clipped.partition_scope,part);
  assert.ok(!clipped.output_scope);
  // No saved area or online search. Both handoffs must work solely from
  // catalogued cameras, including a manual joint solution without a recipe.
  await open("no-area");
  ctx.current.region=null;
  assert.ok(await ui.useLocalPairs(pairs,()=>true));
  const local=await plan();
  assert.equal(local.output_scope,"images");
  assert.ok(!local.auto_margin&&!local.partition_scope);
  assert.ok(await ui.useSolution(ids,"multi",binding,cameras));
  assert.ok(ui.imageScope());
  assert.ok(await use());
  assert.match(el("hint").textContent,/影像范围/);
  const unbounded=await plan();
  assert.equal(unbounded.output_scope,"images");
  assert.deepEqual(unbounded.pairs,opts.pairs);
  assert.deepEqual(unbounded.camera_solution,binding);
  assert.ok(!unbounded.partition_scope&&!unbounded.auto_margin&&!el("fuse").hidden);
  el("fuse").onclick();
  assert.equal(fused.options.output_scope,"images");
  files[1].input_stage="calibrated";
  await open("camera-first");
  accept=false;
  assert.equal(await direct(),false);
  accept=true;
  assert.ok(await direct());
  const prep=await plan();
  assert.equal(prep.mode,"camera");
  assert.deepEqual(prep.camera_pairs,{inputs:inputs.map(f=>[f.id,f.size,f.mtime_ns]),pairs:recipe.pairs});
  assert.ok(!prep.pairs&&!prep.camera_solution&&!prep.spice_web);
  // The IDs alone do not identify a pending recipe. A second grouping of
  // those same files must still ask before discarding the camera handoff.
  accept=false;
  const regrouped=[pairs[0],{left:sides[0],right:sides[2]}];
  assert.equal(await ui.useLocalPairs(regrouped,()=>true),false);
  assert.match(prompts.at(-1),/待构网/);
  assert.deepEqual((await plan()).camera_pairs,prep.camera_pairs);
  assert.equal(await use(),false);
  assert.match(prompts.at(-1),/待构网/);
  assert.deepEqual((await plan()).camera_pairs,prep.camera_pairs);
  // A cancelled transfer is read-only even if an unrelated input was updated
  // in the catalog while the old production form was out of view.
  files[2].mtime_ns="102";
  const smaller={...adjusted,dem_recipe:{files:recipe.files.slice(0,2),pairs:[primary]}};
  assert.equal(await use(smaller),false);
  files[2].mtime_ns="101";
  assert.deepEqual((await plan()).camera_pairs,prep.camera_pairs);
  accept=true;
  await change("mode","calibrate");
  assert.ok(!(await plan()).camera_pairs);
  for(const [i,file] of inputs.entries()){delete file.input_stage;file.path=paths[i];}
  delete ctx.window.controlUI;
}
(async()=>{
  await localBatch();
  await recipeFlow();
  await catalogPair();
  // A partial or sole single-window result must not displace a formal per-pair choice.
  for(const status of ["paused","failed-method","only","tied"]){
    await open("single-"+status);await batch();setMethod(1,"local_mgm");
    await change("trial",true);await change("zone","center");
    if(status==="only")await change("try-asp_mgm",false);
    el("trial-pairs").value="1";
    const options=await plan();
    const completed=options.trial.methods.filter((_,i)=>!i||status!=="paused").map((method,i)=>({
      id:method,kind:"trial",files:[],result:{trial:{method,success:!i||status!=="failed-method",
        failure:i&&status==="failed-method"?"匹配失败":null,cloud:{direct_percent:80,disparity:{}},seconds:3}}}));
    const ranking=completed.filter(r=>r.result.trial.success).map(r=>({method:r.id}));
    const group={pair:{number:1,indices:[0,1]},records:completed.map(r=>r.id),ranking,errors:[],
      method:status==="tied"?null:"asp_bm",eligible:ranking.length,tied:status==="tied"};
    run={id:"history",task_id:ctx.current.id,revision:1,current_revision:1,invalid_steps:{},
      title:"单窗",status:status==="paused"?"paused":"succeeded",count:options.trial.methods.length,completed,
      snapshot:{images:files.slice(0,3),options,steps:[],warnings:[],camera_solution:{updated:cameras}},
      trial_comparison:{groups:[group]}};
    assert.ok(await ui.showRun(run.id),el("message").textContent);
    const box=el("compare"),pick=box.querySelector("select");
    assert.equal(pick.value,"keep");
    assert.ok(box.querySelector("button").disabled);
    assert.doesNotMatch(box.textContent,/推荐 · asp_bm/);
    assert.equal(pick.disabled,status==="paused");
    if(status==="paused"){
      assert.match(box.textContent,/未完成/);
      await change("trial",false);
      assert.deepEqual((await plan()).pair_methods,["local_mgm",null]);
    }else{
      assert.match(box.textContent,status==="tied"?/并列/:/仅一种/);
      pick.value="asp_bm";pick.onchange();
      await ui.showRun(run.id);
      assert.equal(box.querySelector("select").value,"asp_bm");
      await click(/带入逐对参数/);
      assert.deepEqual((await plan()).pair_methods,["asp_bm",null]);
    }
  }

  // Applying a completed pair must keep the original method on a paused backup.
  await open("single-mixed");await batch();setMethod(2,"local_mgm");
  await change("trial",true);await change("zone","center");
  await change("try-local_mgm",true);
  const singleOpts={...await plan(),trial_pairs:[0,1]};
  const groups=[0,1].map(i=>({pair:{number:i+1,indices:[i,i+1]},records:[],errors:[],
    ranking:(i?["asp_mgm","asp_bm"]:["asp_mgm","asp_bm","local_mgm"]).map(method=>({method})),
    eligible:i?2:3,method:i?null:"asp_mgm",pending:!!i}));
  run={id:"history",task_id:ctx.current.id,revision:1,current_revision:1,invalid_steps:{},
    title:"单窗",status:"paused",count:5,completed:[],
    snapshot:{images:files.slice(0,3),options:singleOpts,steps:[],warnings:[],camera_solution:{updated:cameras}},
    trial_comparison:{groups}};
  assert.ok(await ui.showRun(run.id),el("message").textContent);
  const held=el("compare").querySelectorAll("select")[1];
  assert.ok(held.disabled);assert.equal(held.value,"keep");
  await click(/带入逐对参数/);
  assert.deepEqual((await plan()).pair_methods,["asp_mgm","local_mgm"]);

  // A formal draft uses the whole group, but re-opening the pilot must not
  // start testing the untried backup as well.
  await open("subset");await batch();await trial();
  assert.match(el("compare").textContent,/改正相机 11111111/);
  await click(/带入逐对参数/);
  assert.match(el("hint").textContent,/试验只选了 1 对，正式方案包含全部 2 对/);
  assert.ok(el("start").disabled&&el("queue").disabled);
  assert.equal((await plan()).trial_pairs,undefined);
  await change("trial",true);
  assert.deepEqual((await plan()).trial_pairs,[0]);
  assert.equal(el("trial-pairs").value,"1");
  const swap=n=>el("pair-batch").querySelectorAll("button").find(b=>b["aria-label"]==="交换第 "+n+" 对").onclick();
  const setPicks=value=>{el("trial-pairs").value=value;el("trial-pairs").oninput();};
  swap(2);
  assert.deepEqual((await plan()).trial_pairs,[0],"an unrelated pair changed");
  swap(1);
  assert.equal(el("trial-all").hidden,false);
  const plans=forms.length;
  await el("plan").dispatchEvent(new Event("click"));
  assert.equal(forms.length,plans,"a changed subset cannot silently become the entire batch");
  assert.match(el("hint").textContent,/重新填写/);
  await change("trial",false);await change("trial",true);
  assert.equal(el("trial-all").hidden,false);
  el("trial-all").onclick();
  assert.equal((await plan()).trial_pairs,undefined);
  assert.ok(el("trial-all").hidden);
  swap(2);
  assert.ok(el("trial-all").hidden);
  assert.equal((await plan()).trial_pairs,undefined,"empty still means all");
  setPicks("2");
  swap(1);
  assert.equal(el("trial-all").hidden,false,"a backup is bound to its original primary");
  setPicks("1");
  assert.ok(el("trial-all").hidden);
  assert.deepEqual((await plan()).trial_pairs,[0]);
  setPicks("");
  assert.equal((await plan()).trial_pairs,undefined);

  await open("shift");
  await batch([{left:"0",right:"2"},primary,{...backup,backup_for:1}]);
  await change("trial",true);setPicks("3");
  el("pair-batch").querySelectorAll("button").find(b=>b["aria-label"]==="移除第 1 对").onclick();
  assert.equal(el("trial-pairs").value,"2");
  assert.deepEqual((await plan()).trial_pairs,[1]);
  el("pair-batch").querySelectorAll("button").find(b=>b.textContent==="转为主对").onclick();
  assert.equal(el("trial-all").hidden,false,"promotion changes the trial target");
  await batch();
  assert.ok(el("trial-all").hidden);
  assert.equal(el("trial-pairs").value,"","a new group must not inherit the old index");

  for(const retry of [true,false]){
    await open("batch-"+retry);await batch();
    setMethod(1,"map_bm");setMethod(2,"local_mgm");await change("map-m","7.5");
    const before=await plan();
    assert.deepEqual(before.pair_methods,["map_bm","local_mgm"]);
    const sample=await trial();
    assert.equal(sample.map_spacing_m,undefined);
    await click(retry?/只重试第 1 对/:/带入逐对参数/);
    assert.equal(prompts.length,0);
    if(retry){
      assert.deepEqual(await plan(),sample);
      await change("trial",false);
    }
    const after=await plan();
    assert.deepEqual(after.pair_methods,[retry?"map_bm":"asp_mgm","local_mgm"]);
    assert.deepEqual(after.pairs,before.pairs);
    assert.deepEqual(after.backup_limits,before.backup_limits);
    assert.equal(after.map_spacing_m,retry?7.5:undefined);
  }

  for(const retry of [true,false]){
    await open("spacing-"+retry);await batch();
    await change("matching","map_mgm");await change("map-m","7.5");
    const sample=await trial();
    assert.equal(sample.map_spacing_m,undefined);
    await click(retry?/只重试/:/带入逐对参数/);
    if(retry)await change("trial",false);
    const after=await plan();
    assert.equal(after.map_spacing_m,7.5);
    assert.equal(after.matching,"map_mgm");
    assert.deepEqual(after.pair_methods,retry?undefined:["asp_mgm",null]);
  }
  for(const zone of ["steep","weak"]){
    await open(zone);await ui.usePair(ids.slice(0,2));await change("matching","local_mgm");
    const sample=await trial(zone);
    await click(/载入多窗试验设置/);
    assert.equal(prompts.length,0);
    assert.deepEqual(await plan(),sample);
    await change("trial",false);
    assert.equal((await plan()).matching,"local_mgm");
  }
  for(const changed of [1,3]){
    await open("changed-"+changed);await ui.usePair(ids.slice(0,2));await change("matching","local_mgm");
    await trial("steep");
    files[changed].mtime_ns+="0";
    await click(/载入多窗试验设置/,changed===1?/原版影像/:true);
    assert.ok(el("trial").checked&&el("start").disabled);
    assert.equal(el("matching").value,"local_mgm");
  }

  // A hidden DEM may become required by the untried backup on return to formal processing.
  await open("changed-hidden");await batch();setMethod(2,"map_bm");await change("map-m","6.5");
  await trial();files[3].size++;
  await click(/带入逐对参数/,true);
  assert.equal(el("trial").checked,true);
  assert.equal(Number(el("map-m").value),6.5);

  await open("unused-dem");await ui.usePair(ids.slice(0,2));await trial();
  files[3].size++;
  await click(/载入多窗试验设置/);
  assert.equal(el("trial").checked,true);

  await open("late");await batch();await trial();
  let release;
  ctx.api=async (path,...rest)=>{
    if(path.endsWith("/inputs"))await new Promise(resolve=>{release=resolve;});
    return api(path,...rest);
  };
  const transfer=click(/带入逐对参数/,true);
  run={...run,attempt:2};
  await ui.showRun("history");release();await transfer;ctx.api=api;
  assert.ok(el("trial").checked,"a later attempt with the same ID invalidates pending adoption");

  await open("return-method");await ui.usePair(ids.slice(0,2));await change("bundle",true);await trial();
  run.status="succeeded";
  run.trial_comparison={method:"asp_mgm",ranking:[{method:"asp_mgm",complete:true,successes:2},
    {method:"asp_bm",complete:true,successes:2}],windows:["center","weak"].map(zone=>(
      {zone,status:"ready",eligible:2,method:"asp_mgm",records:[]})),usable:2,comparable:2};
  await ui.showRun("history");await click(/采用推荐/);
  assert.match(el("hint").textContent,/多窗推荐.*正式范围内重新平差/);
  assert.equal((await plan()).matching,"asp_mgm");
  await click(/手动采用/);
  assert.match(el("hint").textContent,/手动选用/);
  assert.equal((await plan()).matching,"asp_bm");

  await open("geometry");await ui.usePair(ids.slice(0,2));
  await change("matching","asp_bm");await change("bundle",false);
  const direct=await plan();
  const saved={id:"history",task_id:ctx.current.id,revision:1,current_revision:1,invalid_steps:{},status:"succeeded",
    title:"双景",activity:"",completed:[],count:0,attempt:1,hash:"same",
    snapshot:{images:files.slice(0,2),options:direct,steps:[],warnings:[]}};
  run=saved;await ui.showRun(run.id);
  accept=false;await ui.prepareBundleTrial(saved);
  assert.equal(el("trial").checked,false);assert.equal(el("bundle").checked,false);
  assert.match(prompts.at(-1),/中心 256 米.*不会启动计算/);
  accept=true;
  await assert.rejects(ui.prepareBundleTrial({...saved,attempt:0}),/输入已经变化/);
  await assert.rejects(ui.prepareBundleTrial({...saved,snapshot:{...saved.snapshot,
    options:{...direct,target_version:1}}}),/目标已变化/);
  await ui.prepareBundleTrial(saved);
  assert.equal(el("start").disabled,true);
  const probe=await plan();
  assert.deepEqual(probe.image_ids,direct.image_ids);
  assert.equal(probe.bundle,true);
  assert.equal(probe.trial.zone,"center");assert.equal(probe.trial.width_m,256);
  assert.deepEqual(probe.trial.methods,["asp_bm"]);
  assert.equal(probe.resolution_m,direct.resolution_m);
  assert.equal(probe.output_scope,"images");assert.equal(direct.output_scope,"images");
  assert.equal(probe.auto_margin,1024);assert.equal(direct.auto_margin,undefined);
  assert.equal(saved.snapshot.options.trial,undefined);assert.equal(saved.snapshot.options.bundle,false);

  await open("geometry-local-mgm");await ui.usePair(ids.slice(0,2));
  await change("matching","local_mgm");await change("bundle",false);
  const localDraft=await plan();
  run={...saved,task_id:ctx.current.id,snapshot:{...saved.snapshot,options:localDraft}};
  const localRun=await ui.showRun(run.id);
  await ui.prepareBundleTrial(localRun);
  assert.equal(el("start").disabled,true);
  const localProbe=await plan();
  assert.deepEqual(localProbe.trial.methods,["local_mgm"]);
  assert.equal(localProbe.matching,"local_mgm");assert.equal(localProbe.bundle,true);
  assert.equal(localRun.snapshot.options.bundle,false);

  // The centre option cannot be combined with manual windows or a full-frame pair.
  for(const crop of ["manual","full"]){
    await open("geometry-"+crop);await ui.usePair(ids.slice(0,2));
    await change("crop-mode",crop);await change("margin","72");
    await change("left","16,20,190,192");await change("right","60,90,193,195");
    const source=await plan();
    run={...saved,task_id:ctx.current.id,snapshot:{...saved.snapshot,options:source}};
    const record=await ui.showRun(run.id);
    accept=false;await ui.prepareBundleTrial(record);
    assert.match(prompts.at(-1),/原版用.*自动定位.*1024.*正式方案.*不能与原版/);
    assert.deepEqual(await plan(),source,"declining does not change the crop");
    accept=true;await ui.prepareBundleTrial(record);
    const converted=await plan();
    assert.equal(converted.windows,undefined);assert.equal(converted.auto_margin,1024);
    assert.equal(converted.trial.zone,"center");assert.equal(converted.bundle,true);
    assert.deepEqual(record.snapshot.options,source);
  }

  // Reimporting a file may keep its ID. Do not replace another draft with a
  // different file, including one differing by only 1 ns on a large timestamp.
  const stamp=files[0].mtime_ns;
  files[0].mtime_ns="1770000000000000001";
  await open("probe-roundtrip");await ui.usePair(ids.slice(0,2));
  await change("output-scope","task"); // 有意核对研究区裁切与手填外扩量。
  await change("mode","stereo_dom");await change("matching","asp_mgm");await change("margin","316");
  await change("res","2.75");await change("dem-res","6");await change("blend","first");
  const source=await plan();
  // A directory refresh explicitly accepts the new local version.
  files[0].size++;
  await el("plan").dispatchEvent(new Event("click"));
  assert.ok(el("start").disabled&&el("queue").disabled);
  await el("reload").dispatchEvent(new Event("click"));assert.deepEqual(await plan(),source);
  files[0].size--;await el("reload").dispatchEvent(new Event("click"));
  const images=files.slice(0,2).map(({id,path,size,mtime_ns})=>({id,path,size,attrs:[8,23,size,mtime_ns,888]}));
  const originalJson=JSON.stringify(images).replace(/"(\d+)",888/g,"$1,888");
  const history=async (path,...rest)=>{
    const data=await api(path,...rest);
    if(path.endsWith("/history"))data.snapshot.images=ctx.window.recordJSON.parse(originalJson);
    return data;
  };
  ctx.api=history;
  run={...saved,task_id:ctx.current.id,snapshot:{...saved.snapshot,options:source}};
  await ui.usePair(["2","1"]);await change("matching","local_mgm");
  const previous=await plan(),record=await ui.showRun(run.id);
  const unchanged=async()=>{
    assert.equal($("workspace").dataset.view,"results-panel");
    assert.deepEqual(await plan(),previous);
  };
  for(const edit of [{size:files[0].size+1},{path:"/other.cub"},{availability:"missing"},
      {mtime_ns:"1770000000000000002"}]){
    const prior=files[0];files[0]={...prior,...edit};
    await assert.rejects(ui.prepareBundleTrial(record),/原版影像/);
    await unchanged();files[0]=prior;
  }
  ctx.api=async (path,...rest)=>{
    if(path.endsWith("/inputs"))await new Promise(resolve=>{release=resolve;});
    if(path.endsWith("/production"))return {items:[run,{...run,id:"other"}]};
    if(path.endsWith("/other"))return {...run,id:"other"};
    return history(path,...rest);
  };
  const abandoned=ui.prepareBundleTrial(record);
  const confirmations=prompts.length;
  accept=false;await ui.prepareBundleTrial(record);accept=true;
  assert.equal(prompts.length,confirmations,"a second click must not re-open confirmation while waiting for inputs");
  await ui.showRun("other");await ui.showRun(run.id);release();
  await assert.rejects(abandoned,/未带入/);await unchanged();
  const pending=ui.prepareBundleTrial(record);
  ctx.window.targetsUI={saved:()=>({version:2})};release();
  await assert.rejects(pending,/未带入/);
  delete ctx.window.targetsUI;ctx.api=history;await unchanged();
  await ui.prepareBundleTrial(record);
  assert.ok(el("start").disabled&&el("queue").disabled);
  const ready=await plan();
  assert.deepEqual(ready,{...source,bundle:true,trial:{zone:"center",width_m:256,methods:["asp_mgm"]}});
  const stalePlan=async()=>{
    await el("plan").dispatchEvent(new Event("click"));
    assert.ok(el("start").disabled&&el("queue").disabled);
    assert.match(el("hint").textContent,/核对影像版本和顺序/);
  };
  // A second window re-indexed the very same IDs *after* the transfer.
  assert.ok(ctx.window.recordJSON.detail.test("tasks/probe-roundtrip/production/plan"));
  files[0].mtime_ns="1770000000000000002";await stalePlan();
  files[0].mtime_ns="1770000000000000001";
  assert.deepEqual(await plan(),ready);
  run={...run,hash:"probe",snapshot:{...run.snapshot,options:ready},count:1,
    trial_comparison:{eligible:1,method:"asp_mgm",metrics:[]},
    completed:[{id:"mgm",kind:"trial",files:[],result:{trial:{method:"asp_mgm",success:true,
      seconds:5,cloud:{disparity:{retained_percent:88},direct_percent:50}}}}]};
  assert.ok(await ui.showRun(run.id),el("message").textContent);
  const adopt=()=>el("compare").querySelectorAll("button").find(b=>b.textContent==="带入正式方案")
    .dispatchEvent(new Event("click"));
  files[0].mtime_ns="1770000000000000002";await adopt();
  assert.match(el("error").textContent,/原版影像/);
  assert.equal(el("trial").checked,true);
  files[0].mtime_ns="1770000000000000001";await adopt();
  assert.ok(el("start").disabled&&el("queue").disabled);
  assert.deepEqual(await plan(),{...source,bundle:true});
  files[0].size++;await stalePlan();files[0].size--;
  ctx.api=async (path,...rest)=>{
    const data=await history(path,...rest);
    if(path.endsWith("/plan"))data.snapshot.images.reverse();
    return data;
  };
  await stalePlan();
  ctx.api=history;
  await ui.useSolution(["0","1"],"dem",binding);
  assert.deepEqual((await plan()).camera_solution,binding,"match the original input behind an adjusted camera");
  files[0].mtime_ns="1770000000000000002";await stalePlan();
  ctx.api=api;files[0].mtime_ns=stamp;

  await open("reset");await batch();
  setMethod(1,"local_mgm");setMethod(2,"asp_mgm");await trial();
  const pick=el("compare").querySelector("select");
  pick.value="keep";pick.onchange();
  assert.ok(el("compare").querySelector("button").disabled);
  pick.value="";pick.onchange();
  await ui.showRun(run.id);
  assert.equal(el("compare").querySelector("select").value,"");
  await click(/带入逐对参数/);
  assert.deepEqual((await plan()).pair_methods,[null,"asp_mgm"]);

  const alt={left:"0",right:"2"};
  const reorder=[alt,primary,{...backup,backup_for:1}];
  for(const [label,rows,ref,expected] of [
    ["reorder",reorder,binding,"local_mgm"],
    ["reverse",[primary,{...backup,left:"2",right:"1"}],binding,null],
    ["role",[primary,{left:"1",right:"2"}],binding,null],
    ["parent",[alt,backup],binding,null],
    ["camera",[primary,backup],{...binding,solution_sha256:"5".repeat(64)},null]
  ]){
    await open(label);await batch();await trial();
    await batch(rows,ref);setMethod(rows.length,"local_mgm");
    const before=await plan();
    accept=false;await click(/带入逐对参数/);
    assert.equal(prompts.length,1);assert.deepEqual(await plan(),before);
    accept=true;await click(/带入逐对参数/);
    const after=await plan();
    assert.deepEqual(after.camera_solution,binding);
    assert.deepEqual(after.pairs,[primary,backup]);
    assert.deepEqual(after.pair_methods,["asp_mgm",expected],label);
  }

  await open("frozen-spacing");await batch();
  setMethod(2,"map_bm");await change("map-m","6.25");await change("try-map_bm",true);
  assert.equal((await trial()).map_spacing_m,6.25);
  await change("map-m","7.5");
  accept=false;await click(/带入逐对参数/);
  assert.equal(prompts.length,1);assert.equal((await plan()).map_spacing_m,7.5);
  accept=true;await click(/带入逐对参数/);
  assert.equal((await plan()).map_spacing_m,6.25);

  await open("partial");await batch();setMethod(2,"local_mgm");await trial("weak",true);
  assert.equal(el("compare").querySelectorAll("select")[1].value,"keep");
  await click(/带入逐对参数/);
  assert.deepEqual((await plan()).pair_methods,["asp_mgm","local_mgm"]);

  await open("retry-backup");await batch();
  setMethod(1,"local_mgm");setMethod(2,"map_mgm");await change("map-m","8.25");
  const formal=await plan();
  await trial("weak",true);
  await click(/只重试第 2 对/);
  assert.match(el("hint").textContent,/第 2 对的重试设置/);
  const retry=await plan();
  assert.deepEqual(retry.trial_pairs,[1]);
  assert.equal(retry.pair_methods,undefined);
  await change("trial",false);
  assert.deepEqual(await plan(),formal);

  await open("pending-before-retry");await batch();setMethod(1,"local_mgm");
  await trial("weak",true);
  const group=run.trial_comparison.groups[0];
  group.ranking.push({method:"asp_bm",complete:true});
  await ui.showRun("history");
  const overridden=el("compare").querySelector("select");
  overridden.value="asp_bm";overridden.onchange();
  assert.match(el("compare").textContent,/重试不.*采用/);
  const first=structuredClone(run);
  await click(/只重试第 2 对/);
  const retried=await plan();
  assert.deepEqual(retried.trial_pairs,[1]);
  ctx.api=async (path,...rest)=>path.endsWith("/retry")?structuredClone(run):api(path,...rest);
  run={...run,id:"retry",snapshot:{...run.snapshot,options:retried},
    trial_comparison:{groups:[{...group,pair:{number:2,indices:[1,2]}}]}};
  await ui.showRun("retry");
  assert.equal(el("compare").querySelector("select").value,"asp_mgm");
  await click(/带入逐对参数/);
  assert.deepEqual((await plan()).pair_methods,["local_mgm","asp_mgm"]);
  await change("trial",true);
  assert.deepEqual((await plan()).trial_pairs,[1]);
  ctx.api=api;run=first;await ui.showRun("history");
  assert.equal(el("compare").querySelector("select").value,"asp_bm","return to unchanged results");
  await click(/带入逐对参数/);
  assert.deepEqual((await plan()).pair_methods,["asp_bm","asp_mgm"]);
  run.attempt=2;await ui.showRun("history");
  assert.equal(el("compare").querySelector("select").value,"asp_mgm","a new attempt uses a fresh recommendation");

  await open("custom");await batch();
  setMethod(2,"custom");await new Promise(setImmediate);
  el("custom-id").value="custom_sample";el("custom-id").onchange();
  el("custom-fields").querySelectorAll("[data-key]")[0].value="9";el("custom-fields").oninput();
  el("custom-lr").value="0.6";el("custom-lr").oninput();
  const original=await plan();
  assert.equal(original.custom_match.params.BLOCK,"9");
  assert.equal((await trial()).custom_match,undefined);
  await click(/带入逐对参数/);
  const applied=await plan();
  assert.deepEqual(applied.pair_methods,["asp_mgm","custom"]);
  assert.deepEqual(applied.custom_match,original.custom_match);
  // The same name must not silently select a modified matcher when the registry is reloaded.
  spec="b".repeat(64);
  await click(/带入逐对参数/);
  await new Promise(setImmediate);
  assert.equal(el("custom-id").value,"");
  assert.match(el("custom-hint").textContent,/更改或移除/);
  const count=forms.length;
  await el("plan").dispatchEvent(new Event("click"));
  assert.equal(forms.length,count);

  assert.deepEqual(unexpected,[]);
  console.log("trial restore checks passed");
})().catch(e=>{console.error(e);process.exitCode=1;});
