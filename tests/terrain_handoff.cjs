"use strict";
// Exercise the real fusion dialog handlers against delayed, offline API responses.
const assert=require("node:assert/strict");
const flush=()=>new Promise(done=>setImmediate(done));
function gate(){
  let resolve,reject;
  const promise=new Promise((ok,bad)=>{resolve=ok;reject=bad;});
  return {resolve,reject,promise};
}
const dom=new Map();
class Element {
  constructor(tag,text=""){
    Object.assign(this,{tag,text,children:[],value:"",disabled:false,checked:false,dataset:{},
      listeners:{},classList:{add(){},toggle(){}}});
  }
  set id(id){this.name=id;dom.set(id,this);}
  get id(){return this.name;}
  get textContent(){return this.text+this.children.map(x=>x.textContent).join("");}
  set textContent(text){this.text=text;this.children=[];}
  get childElementCount(){return this.children.length;}
  get options(){return this.children;}
  get nested(){return this.children.flatMap(x=>[x,...x.nested]);}
  get validity(){return {valid:this.value===""?!this.required:+this.value>=this.min&&+this.value<=this.max};}
  querySelectorAll(key){
    return this.nested.filter(x=>key==="[data-run]"?x.dataset.run:
      key==="input:checked"?x.tag==="input"&&x.checked:key==="input:not(:disabled)"?x.tag==="input"&&!x.disabled:x.tag===key);
  }
  querySelector(key){return this.querySelectorAll(key)[0];}
  append(...nodes){for(const n of nodes){n.parentElement=this;this.children.push(n);}}
  add(n){this.append(n);if(this.children.length===1)this.value=n.value;}
  replaceChildren(...nodes){
    this.textContent="";this.append(...nodes);
    if(nodes[0]?.tag==="option")this.value=nodes[0].value;
  }
  click(){if(!this.disabled)return this.onclick?.({target:this});}
  change(){this.onchange?.();tf("fields").listeners.change({target:this});}
  reset(){
    for(const x of dom.values())if(x.tag==="input"){
      x.value=x.defaultValue??"";x.checked=!!x.defaultChecked;
    }
    tf("align").value="report";tf("weighting").value="";
  }
  showModal(){this.open=true;}
  close(){this.open=false;setImmediate(()=>this.onclose?.());}
  closest(key){return this.parentElement?.tag===key?this.parentElement:this.parentElement?.closest(key);}
  addEventListener(key,fn){this.listeners[key]=fn;}
  focus(){this.focused=true;}
  scrollIntoView(){this.scrolled=true;}
}
global.$=id=>{if(!dom.has(id))new Element("div").id=id;return dom.get(id);};
global.node=(tag,text)=>new Element(tag,text);
global.Option=class extends Element{constructor(text,value){super("option",text);this.value=value;}};
const tf=id=>$("tf-"+id);
for(const id of ["review","use","fill","point-fusion"])tf(id).tag="input";
tf("review").defaultChecked=true;
for(const id of ["model","reference"]){
  const detail=tf(id);detail.tag="details";detail.append(node("summary"));
  tf("form").append(detail);
}
tf("model").append(tf("geometry"));tf("reference").append(tf("interpolation"));
tf("weighting").replaceChildren(...["","local","tune"].map(v=>new Option(v,v)));
global.current={id:"task",revision:8};
global.dirty=global.saving=false;
let goal=null,conditions;
const started=[],shown=[],queued=[];
global.window={
  targetsUI:{saved:()=>goal},imagePicker:{checklist:opts=>{conditions=opts;}},
  productionUI:{showRun:async id=>{shown.push(id);}},
  computeUI:{add:(type,body,view)=>queued.push({type,body,view})}
};
const p="1".repeat(16),q="2".repeat(16);
function batch(name="a",mixed=false){
  const run={id:name.repeat(32),hash:name.repeat(64),revision:7,task_id:"task",status:"succeeded",
    snapshot:{grids:{output:{resolution_m:10}},camera_solution:{binding:{id:"cam"}},
      images:[{product_id:"A",sensor:"nac"},{product_id:"B",sensor:"nac"},
        {product_id:"C",sensor:mixed?"shadowcam":"nac"},{product_id:"D",sensor:mixed?"shadowcam":"nac"}]},
    pair_results:[{id:p,number:1,indices:[0,1],sensor:"nac",coverage:0,status:"succeeded"},
      {id:q,number:2,indices:[2,3],sensor:mixed?"shadowcam":"nac",coverage:91,status:"succeeded"},
      {id:"3".repeat(16),number:3,indices:[0,1],sensor:"nac",status:"failed"}]};
  return run;
}
function plan(options){
  const rid=options.parent_id;
  const extra=options.additional_runs||[],catalog=extra.length?extras():[];
  const groups=[options,...extra].flatMap((r,i)=>r.pair_ids.map(id=>{
    if(!extra.length)return {id};
    const info=i?catalog.find(c=>c.id===r.id):{solution:"cam",pairs:batch().pair_results};
    const pair=info.pairs.find(item=>item.id===id);
    return {id,source_run:i?r.id:rid,source_pair:id,source_number:pair.number,sensor:pair.sensor,camera_id:info.solution};
  }));
  return {hash:"d".repeat(64),runnable:true,blockers:[],snapshot:{task_id:current.id,revision:current.revision,options,groups,
    ...(extra.length?{additional_parents:extra.map(r=>({id:r.id,hash:r.hash,reports:{s:r.id,d:r.hash}})),
      camera_solution:{components:[...new Set(groups.map(g=>g.camera_id))].map(id=>({
        binding:{...(catalog.find(c=>c.solution===id)?.binding||{id})}}))}}:{}),
    upstream:{id:rid,hash:rid+rid,revision:7},
    warnings:["核验"],grids:{output:{resolution_m:10}},cell_pixels:16,budget:{estimated_bytes:1024}}};
}
let weights=()=>[],extras=()=>[],check=plan,start=()=>({id:"9".repeat(32),task_id:current.id,revision:current.revision});
global.api=async(path,method,body)=>{
  if(path.endsWith("/weight-sources"))return weights();
  if(path.endsWith("/group-sources"))return extras(path);
  if(path.endsWith("/plan"))return check(body);
  assert.ok(path.endsWith("/production")&&method==="POST");
  started.push(body);return start();
};
require("../planetary_workbench/web/terrain_fusion.js");
require("../planetary_workbench/web/derived_tools.js");
const ui=window.terrainFusionUI;
function open(run=batch()){
  $("prod-runs").value=run.id;
  ui.actions(run,false);tf("open").click();
  assert.ok(tf("dialog").open);
  return run;
}
const submit=()=>tf("form").onsubmit({preventDefault(){}});
const boxes=()=>tf("list").querySelectorAll("input");
const locked=()=>tf("start").disabled&&tf("queue").disabled;
async function adjustedPairs(){
  const a=batch("5"),solution=a.snapshot.camera_solution;
  solution.binding={id:"sample-camera",version:"v3",run_id:"sample-network",solution_sha256:"camera-hash"};
  solution.network_sha256="network-hash";
  a.status="partial";
  a.snapshot.options={mode:"dem"};
  a.pair_results.push(
    {...a.pair_results[1],number:4,id:"4".repeat(16),primary:1,status:"standby"},
    {...a.pair_results[0],number:5,id:"5".repeat(16),status:"invalid"},
    {...a.pair_results[1],number:6,id:"6".repeat(16),status:"pending"});
  ui.actions(a,true);
  assert.ok(tf("open").disabled,"活动运行不能直接开始融合");
  open(a);
  assert.match(tf("actions").textContent,/融合为一幅 DEM.*本次可用 2 对.*失败或失效 2 对.*未完成 1 对.*备用未启用 1 对/);
  assert.match(tf("title").textContent,/运行 55555555.*相机 sample-c/);
  assert.match(tf("list").textContent,/待重试.*备用未启用.*成果失效.*待处理/);
  assert.deepEqual(boxes().map(b=>[b.checked,b.disabled]),[[true,false],[true,false],
    [false,true],[false,true],[false,true],[false,true]]);
  assert.ok(locked()&&!tf("check").disabled);
  const preview=options=>{
    const result=plan(options);
    result.snapshot.camera_solution=structuredClone(solution);
    return result;
  };
  for(const change of [
    s=>s.groups[1].id=a.pair_results[3].id,
    s=>delete s.camera_solution,
    s=>s.camera_solution.binding.solution_sha256="other",
    s=>s.camera_solution.binding.version="v1",
    s=>s.camera_solution.network_sha256="other"
  ]){
    check=options=>{const result=preview(options);change(result.snapshot);return result;};
    await submit();
    assert.ok(locked(),"同名相机、同数像对或失效版本不可冒用");
  }
  check=preview;
  await submit();
  assert.match(tf("message").textContent,/2 对 → 1 幅 DEM/);
  assert.match(tf("checks").textContent,/本组未纳入.*备用未启用/);
  assert.ok(!locked());
  tf("queue").click();
  const opts=queued.pop().body.options;
  assert.deepEqual([opts.mode,opts.parent_id,opts.pair_ids,opts.additional_runs],["terrain_fusion",a.id,[p,q],undefined]);
  assert.equal(started.length,0);
  ui.close();
  a.pair_results=a.pair_results.slice(2);
  ui.actions(a,false);assert.ok(tf("open").disabled);
  a.snapshot.options.pair_mode="local";
  ui.actions(a,false);
  assert.ok(!tf("actions").children.includes(tf("open")),"未统一平差的独立 DEM 不可直接融合");
  a.snapshot.options={mode:"dem",trial:{zone:"center"}};
  ui.actions(a,false);assert.ok(tf("actions").hidden,"试匹配结果无融合入口");
  check=plan;
}
async function referenceAndActions(){
  open();
  assert.ok(tf("use").disabled&&tf("fill").disabled,"尚未绑定地形，不应让用户先勾选再被拒绝");
  assert.match(tf("reference-label").textContent,/影像处理.*绑定/);
  assert.ok(tf("start").hidden&&tf("queue").hidden&&!tf("check").hidden);
  tf("interpolate_m").value="8";tf("interpolate_m").change();
  await submit();
  assert.ok(!locked()&&!tf("start").hidden&&!tf("queue").hidden&&tf("check").hidden);
  assert.match(tf("reference").textContent,/内洞.*8/,"无参考时仍可处理内洞");
  tf("min_angle").value="5";tf("min_angle").change();
  assert.ok(locked()&&tf("start").hidden&&tf("queue").hidden&&!tf("check").hidden);
  ui.close();
  current.reference_dem={product_id:"test-dem"};
}
async function editAndReturn(){
  const a=batch();
  a.selection_evidence={hash:"original",settings:{min_angle:0,pixel_sigma:.25,position_sigma:0,rmse:null},pairs:[]};
  open(a);
  assert.ok(!tf("use").disabled&&tf("fill").disabled);
  assert.doesNotMatch(tf("reference-label").textContent,/请先/);
  assert.deepEqual(boxes().map(b=>b.checked),[true,true,false]);
  tf("conditions").click();
  assert.equal(conditions.items[0].coverage,0);
  assert.ok(conditions.valid());
  boxes()[1].checked=false;conditions.changed();
  tf("position_sigma").value="2";
  tf("maximum_sigma").value="5";
  tf("from-review").click();
  assert.equal(tf("position_sigma").value,"0");
  assert.equal(tf("min_angle").value,"0");
  assert.equal(tf("maximum_sigma").value,"5","无预估值时保留手填门槛");
  tf("min_angle").value="13";
  tf("review").checked=false;tf("review").change();
  tf("align").value="vertical";tf("align").change();
  tf("use").checked=true;tf("use").change();
  assert.equal(tf("fill").disabled,false);
  tf("fill").checked=true;tf("fill").change();
  assert.match(tf("reference").textContent,/LOLA 补缺/);
  tf("use").checked=false;tf("use").change();
  assert.ok(tf("fill").disabled&&!tf("fill").checked);
  tf("use").checked=true;tf("use").change();
  tf("fill").checked=true;tf("fill").change();
  await submit();assert.ok(!locked(),tf("message").textContent);
  tf("queue").click();
  const {body,view}=queued.pop();
  const o=body.options;
  assert.deepEqual([o.use_lola,o.fill_lola,o.align,o.local_review,o.pair_ids],[true,true,"vertical",false,[p]]);
  assert.deepEqual([o.position_sigma,o.min_points,o.maximum_lr,o.interpolate_m],[0,0,null,0]);
  tf("close").click();
  assert.equal(conditions.valid(),false);
  open(a);await flush();
  assert.deepEqual([tf("min_angle").value,tf("review").checked,tf("align").value],["13",false,"vertical"]);
  assert.deepEqual(boxes().map(b=>b.checked),[true,false,false]);
  assert.ok(locked()&&!tf("fill").checked&&!tf("use").checked&&tf("fill").disabled);
  view();assert.ok(tf("dialog").open,"迟到的旧队列回调不应关闭新窗口");
  await submit();
  assert.ok(!locked(),"上一次关闭事件不得清空重开的对话框");
  tf("none").click();assert.ok(tf("check").disabled&&locked());
  tf("all").click();assert.deepEqual(boxes().map(b=>b.checked),[true,true,false]);
  tf("maximum_lr").value="0";tf("maximum_lr").change();
  await submit();assert.ok(locked());
  assert.match(tf("message").textContent,/左右互检差/);
  ui.close();
  a.snapshot.camera_solution.binding.id="new";
  open(a);
  assert.equal(tf("min_angle").value,"0","不同相机版本不得沿用旧参数");
  ui.close();
}
async function expired(){
  const a=open();
  const first=gate();
  check=options=>{const result=plan(options);return first.promise.then(()=>result);};
  const pending=submit();
  current.revision++;first.resolve();await pending;
  assert.ok(locked()&&tf("check").disabled);
  current.revision--;ui.close();open(a);
  check=options=>{const result=plan(options);result.snapshot.upstream.hash="changed";return result;};
  await submit();assert.ok(locked(),"上游摘要不符");
  check=options=>plan({...options,pair_ids:[q,p]});
  await submit();assert.ok(locked(),"同数量但次序不同");
  check=options=>({...plan(options),hash:""});
  await submit();assert.ok(locked(),"无审批摘要");
  check=options=>{const result=plan(options);delete result.snapshot.budget;return result;};
  await submit();assert.ok(locked(),"摘要显示失败时不能提交");
  check=plan;await submit();
  assert.ok(!locked());
  dirty=true;await tf("start").click();dirty=false;
  assert.ok(locked()&&!tf("check").disabled,"启动校验失败后必须重新检查");
  assert.equal(started.length,0);
  await submit();goal={version:4};tf("queue").click();
  assert.equal(queued.length,0);assert.ok(locked());
  goal=null;
  const second=gate();
  check=options=>second.promise.then(()=>plan(options));
  const waiting=submit();
  goal={version:5};second.resolve();await waiting;
  assert.ok(locked(),"新指标不能使用旧审批");
  goal=null;
  for(const change of [run=>run.snapshot.camera_solution.binding.id="other",
      run=>run.selection_evidence={hash:"replacement"},run=>run.pair_results[0].status="invalid",
      run=>run.completed=[{id:"dem",files:[{sha256:"changed"}]}]]){
    const wait=gate();
    check=options=>wait.promise.then(()=>plan(options));
    const done=submit(),next=structuredClone(a);
    change(next);ui.actions(next,false);
    wait.resolve();await done;
    assert.ok(!tf("dialog").open&&locked());
    open(a);
  }
  const third=gate();
  check=options=>third.promise.then(()=>plan(options));
  const stale=submit();
  tf("min_points").value="3";tf("min_points").change();
  check=plan;await submit();third.resolve();await stale;
  tf("queue").click();assert.equal(queued.pop().body.options.min_points,3);
  ui.close();
  a.completed=[{id:"dem",files:[{role:"product",sha256:"original"}]}];open(a);
  let hash="retried";
  check=options=>{const result=plan(options);result.snapshot.upstream.files=[{id:"dem/product",sha256:hash}];return result;};
  await submit();assert.ok(locked(),"单对重试后同一运行摘要可能对应不同成果");
  hash="original";await submit();assert.ok(!locked(),tf("message").textContent);
  ui.close();check=plan;
}
async function otherSources(){
  const slow=gate();
  extras=weights=()=>slow.promise;
  open(batch("b",true));
  tf("extra").open=true;
  const waiting=tf("extra").ontoggle();
  ui.close();
  const single=open(batch("c"));
  slow.resolve([{id:"old"}]);await waiting;await flush();
  assert.ok(!tf("sources").children.length&&tf("weight-group").hidden);
  extras=()=>{throw Error("暂时不可用");};
  await tf("extra").ontoggle();
  assert.match(tf("sources").textContent,/可重试/);
  const extra={id:"a".repeat(32),hash:"b".repeat(64),solution:"m",binding:{id:"m",version:2,solution_sha256:"current"},spacing:10,blocks:[],
    created:"2026-01-02",counts:{succeeded:1},pairs:[{id:"9".repeat(16),number:3,primary:1,reports:{s:"a".repeat(32),d:"b".repeat(64)},
      sensor:"shadowcam",name:"r",coverage:23,status:"succeeded"}]};
  extras=()=>[extra];await tf("extra").ontoggle();
  assert.match(tf("sources").textContent,/第 3 对（第 1 对的备用）/);
  tf("group-"+extra.id).click();
  assert.ok(!tf("weight-group").hidden&&tf("weighting").options[2].disabled);
  tf("weighting").value="local";tf("weighting").change();
  for(const change of [s=>s.additional_parents[0].reports.d="retried",s=>s.additional_parents=[],
      s=>s.groups[2].source_pair=q,s=>s.groups[2].source_run=s.upstream.id,
      s=>s.groups[2].camera_id="cam",s=>s.groups[2].source_number=1,
      s=>s.camera_solution.components[0].network_sha256="old",
      s=>s.camera_solution.components[1].binding.solution_sha256="old"]){
    check=options=>{const result=plan(options);change(result.snapshot);return result;};
    await submit();assert.ok(locked(),"追加组备选、来源版本或相机变化必须重新选择");
  }
  check=plan;
  await submit();tf("queue").click();
  assert.equal(queued.pop().body.options.additional_runs[0].hash,extra.hash);
  tf("clear-"+extra.id).click();
  assert.ok(tf("weight-group").hidden&&locked()&&!tf("weighting").value);
  ui.close();open(single);assert.ok(!tf("sources").children.length);
  ui.close();
  const imageRun=batch("7");
  const area={output_scope:"images",task_region:null,region:{west:-10,east:20}};
  Object.assign(imageRun.snapshot,area);
  imageRun.selection_evidence={pairs:[{id:p,expected:50}]};
  let url;
  extras=path=>{url=path;return [extra];};
  open(imageRun);tf("extra").open=true;await tf("extra").ontoggle();
  assert.equal(url,"tasks/task/production/"+imageRun.id+"/group-sources");
  assert.match(tf("sources").textContent,/相同影像范围/);
  assert.match(tf("estimate").textContent,/不能直接比较/);
  assert.doesNotMatch(tf("estimate").textContent,/原研究区/);
  assert.match(tf("title").textContent,/影像范围/);
  await submit();assert.ok(locked(),"影像范围不能沿用未注明范围的旧回执");
  for(const corrupt of [s=>delete s.task_region,s=>s.task_region={west:-1,east:1},s=>s.region=null,
    s=>s.grids.output.partition_scope={tile_ids:["R1C1"]}]){
    check=options=>{const data=plan(options);Object.assign(data.snapshot,area);corrupt(data.snapshot);return data;};
    await submit();assert.ok(locked(),"影像范围回执不得换区或裁切");
  }
  check=options=>{const data=plan(options);Object.assign(data.snapshot,area);return data;};
  await submit();assert.ok(!locked(),tf("message").textContent);check=plan;
  ui.close();extras=()=>[];
  const entry={id:"b".repeat(32),created:"2026-01-02",options:{
    pair_ids:[p,q],align:"vertical",local_review:false,min_angle:10,use_lola:true,fill_lola:false,
    position_sigma:0,pixel_sigma:.5,min_points:0,interpolate_m:0,max_bias_m:10,cell_pixels:16,edge_pixels:6,conflict_m:15},
    trials:[{id:"c".repeat(32),created:"2026-02-02",orbits:4,n:18}]};
  weights=()=>[entry];
  const mixed=open(batch("d",true));await flush();
  tf("min_angle").value="8";
  tf("weighting").value="tune";tf("weighting").change();
  tf("weight-base").value=entry.id;tf("weight-base").change();
  assert.ok(tf("fixed").disabled);
  assert.equal(tf("min_angle").value,10);
  tf("tune-run").value=entry.trials[0].id;tf("tune-run").change();
  await submit();tf("queue").click();assert.equal(queued.pop().body.options.tune_run,entry.trials[0].id);
  ui.close();open(mixed);await flush();
  assert.ok(!tf("fixed").disabled&&!tf("weighting").value&&!tf("use").checked&&locked());
  assert.equal(tf("min_angle").value,"8","只恢复手动条件，不能误用基线锁定参数");
  ui.close();
}
async function groupWeights(){
  const run=batch("8"),a="a".repeat(32),b="b".repeat(32);
  const additional=[b,a].map(id=>({id,hash:id+id,pair_ids:["9".repeat(16)]}));
  extras=()=>[...additional].reverse().map(r=>({...r,solution:"cam",binding:{id:"cam"},spacing:10,blocks:[],created:"2026-03-01",
    counts:{succeeded:1},pairs:[{id:r.pair_ids[0],number:1,reports:{s:r.id,d:r.hash},
      sensor:"shadowcam",name:"SC",coverage:60,status:"succeeded"}]}));
  const trial={id:"7".repeat(32),created:"2026-03-02",orbits:3,n:12};
  const opts={pair_ids:[q,p],additional_runs:additional,align:"xyz",point_fusion:true,local_review:true,use_lola:false,
    fill_lola:false,min_angle:11,position_sigma:0,pixel_sigma:.5,min_points:0,interpolate_m:0,
    max_bias_m:10,cell_pixels:16,edge_pixels:6,conflict_m:15};
  const item={id:"6".repeat(32),parent_hash:run.hash,created:"2026-03-01",options:opts,trials:[trial]};
  const bad=[
    {...item,parent_hash:"stale"},
    {...item,options:{...opts,additional_runs:[]}},
    {...item,options:{...opts,pair_ids:[p]}},
    {...item,options:{...opts,additional_runs:[{...additional[0],hash:"stale"},additional[1]]}},
    {...item,options:{...opts,additional_runs:[{...additional[0],pair_ids:[p]},additional[1]]}}
  ];
  const wait=gate();
  weights=()=>wait.promise;
  open(run);tf("extra").open=true;await tf("extra").ontoggle();
  tf("group-"+a).click();tf("group-"+b).click();
  assert.ok(tf("weighting").options[2].disabled,"基线未核实时不能调参");
  wait.resolve([item,...bad]);await flush();
  assert.equal(tf("weighting").options[2].disabled,false,"追加另一种传感器后能选择同组基线");
  tf("clear-"+a).click();
  assert.ok(tf("weighting").options[2].disabled);
  tf("group-"+a).click();
  tf("min_angle").value="4";
  tf("weighting").value="tune";tf("weighting").change();
  assert.deepEqual(tf("weight-base").options.map(o=>o.value),["",item.id]);
  assert.match(tf("weight-base").options[1].textContent,/3 组 4 对/);
  tf("weight-base").value=item.id;tf("weight-base").change();
  assert.ok(tf("fixed").disabled&&!tf("weight-bases").hidden);
  tf("tune-run").value="stale";await submit();
  assert.ok(locked(),"不能沿用其他组合的调参记录");
  tf("tune-run").value=trial.id;tf("tune-run").change();
  const trialPlan=options=>{
    const result=plan(options);
    result.snapshot.weight_source={source:{id:item.id},tune:{source:{id:trial.id}}};
    return result;
  };
  check=options=>{const result=trialPlan(options);result.snapshot.weight_source.tune.source.id="other";return result;};
  await submit();assert.ok(locked(),"调参回执不匹配");
  check=trialPlan;
  await submit();assert.ok(!locked(),tf("message").textContent);
  tf("queue").click();
  const sent=queued.pop().body.options;
  assert.deepEqual([sent.weight_base,sent.tune_run,sent.min_angle],[item.id,trial.id,11]);
  assert.deepEqual([sent.point_fusion,sent.align],[true,"xyz"]);
  assert.deepEqual([sent.pair_ids,sent.additional_runs],[[q,p],additional],"按基线的原始顺序重放");
  tf("weighting").value="";tf("weighting").change();
  assert.ok(!tf("fixed").disabled&&locked());
  assert.equal(tf("point-fusion").checked,false);
  assert.equal(tf("min_angle").value,"4");
  assert.equal(tf("sources").querySelectorAll("input:checked").length,2,"退出调权保留手动组片");
  ui.close();check=plan;weights=extras=()=>[];
}
async function retry(){
  open();check=plan;await submit();
  start=()=>{throw Error("旧方案过期");};
  await tf("start").click();
  assert.ok(locked()&&!tf("check").disabled&&!tf("fields").disabled);
  assert.match(tf("message").textContent,/旧方案过期/);
  await submit();
  const wait=gate();
  start=()=>wait.promise;
  const busy=tf("start").click();tf("start").click();
  assert.equal(started.length,2);
  current={id:"different",revision:1};
  wait.resolve({id:"old",task_id:"task",revision:8});await busy;
  assert.deepEqual(shown,[]);assert.ok(locked());
  ui.close();current={id:"task",revision:8};
  open();await submit();
  const receipt={id:"9".repeat(32),task_id:"task",revision:8,status:"queued",hash:"d".repeat(64)};
  for(const mismatch of [{id:"a".repeat(32)},{hash:"old"},{status:"cancelled"}]){
    start=()=>({...receipt,...mismatch});
    await tf("start").click();assert.ok(locked());assert.deepEqual(shown,[]);await submit();
  }
  start=()=>receipt;
  await tf("start").click();
  assert.deepEqual(shown,[receipt.id]);assert.ok(!tf("dialog").open);
}
function reviewAction(){
  const review=tf("review"),source=batch();
  const fusion={stereo:{area_pixels:2,valid_pixels:1},direct:1,fill:{interpolation:0,lola:0},risks:{shared:0},
    by_sensor:{},conflicts:1,registration:[],pairs:[],histogram:{pairs:[],observations:[],disjoint:[]},
    weighting:{enabled:true,counts:{candidate_nac:1,candidate_shadowcam:0,review_nac:0,review_shadowcam:0}}};
  ui.report(node("div"),{fusion,raster:{valid_pixels:1}},source,{id:"merged"},false);
  assert.equal(tf("review"),review);
  assert.equal(tf("review-candidates").tag,"button");
}
function coverageReport(){
  const fusion={stereo:{area_pixels:10,valid_pixels:8},direct:7,fill:{interpolation:1,lola:0},risks:{shared:4},
    by_sensor:{},conflicts:0,registration:[],pairs:[],
    histogram:{pairs:[2,2,3,3],observations:[2,0,2,3,2,0,1],disjoint:[2,5,3,0]}};
  const body=node("div");
  ui.report(body,{fusion,raster:{valid_pixels:9}},batch(),{id:"merged"},false);
  assert.match(body.textContent,/至少 2 对覆盖 60%.*至少 2 对互不共景 30%/,"至少两对必须包含三对及以上，共景风险数不能直接相减");
  assert.match(body.textContent,/共用观测 B/);
  assert.match(body.textContent,/最终完整率 90%/);
}
async function originalNetwork(){
  global.taskTicket=4;
  const run=batch("a",true),opened=[],requests=[];
  const binding=n=>({run_id:"net"+n,version:"version"+n,id:"cam"+n,solution_sha256:"digest"+n});
  const fusion={stereo:{area_pixels:10,valid_pixels:8},direct:7,fill:{interpolation:0,lola:0},risks:{shared:4},
    by_sensor:{},conflicts:0,registration:[{id:p,status:"anchor"},{id:q,status:"horizontal_review"}],
    pairs:[{id:p,number:1},{id:q,number:2,camera_id:"cam2"}],
    histogram:{pairs:[2,2,6],observations:[2,0,8],disjoint:[2,5,3]}};
  const step={id:"merged",files:[{role:"product",sha256:"one"}],result:{fusion,raster:{valid_pixels:8}}};
  run.completed=[step];
  const snap=run.snapshot;
  snap.images.forEach(im=>im.id="original-"+im.product_id);
  snap.groups=[{id:p,number:1,indices:[0,1],camera_id:"cam1"},{id:q,number:2,indices:[3,2],camera_id:"cam2"}];
  snap.camera_solution={components:[{indices:[0,1],binding:binding(1)},{indices:[2,3],binding:binding(2)}],
    updated:snap.images.map(im=>({image_id:im.id}))};
  window.controlUI={showVersion:v=>opened.push(v),canLeave:()=>true};
  $("prod-runs").value=run.id;
  function render(record=run,bad=false){
    const body=node("div"),merged=record.completed[0];
    ui.report(body,merged.result,record,merged,bad);
    const links=body.nested.filter(b=>b.tag==="button"&&b.textContent.includes("原控制网"));
    for(const link of links)link.isConnected=true;
    return links;
  }
  const changed=fn=>{const copy=structuredClone(run);fn(copy.snapshot,copy);return copy;};
  for(const stale of [s=>s.groups[1].camera_id="cam1",s=>s.groups[1].indices=[2,1],
      s=>s.camera_solution.components[0].indices.push(2),s=>s.camera_solution.updated[2].image_id="other",
      s=>delete s.camera_solution.components[1].binding.solution_sha256,
      (_,r)=>r.invalid_steps={merged:"过期"},(_,r)=>r.recheck_pending=true]){
    assert.equal(render(changed(stale)).length,0,"不能猜测相机组或使用失效成果");
  }
  assert.equal(render(run,true).length,0);
  const [single]=render(changed(s=>{
    s.camera_solution={binding:binding(2)};
    delete s.groups[1].camera_id;
  }));
  single.click();
  assert.equal(opened.pop().run_id,"net2");
  const links=render(),link=links[0];
  assert.equal(links.length,1,"无问题的基准对不加入口");
  $("prod-runs").value="another";link.click();$("prod-runs").value=run.id;
  current.id="other";link.click();current.id="task";
  assert.equal(opened.length,0);
  link.click();
  const handoff=opened.pop();
  assert.deepEqual([handoff.run_id,handoff.version,handoff.adjustment],["net2","version2",{id:"cam2",sha256:"digest2"}]);
  assert.deepEqual(handoff.review.ids,["original-D","original-C"]);
  assert.match(handoff.review.label,/第 2 对.*水平错位/);
  let target;
  window.productionUI.showRun=async id=>{requests.push(id);[target]=render();return structuredClone(run);};
  window.controlUI.canLeave=()=>false;
  await handoff.review.back();assert.equal(requests.length,0);
  window.controlUI.canLeave=()=>true;
  await handoff.review.back();
  assert.deepEqual(requests,[run.id]);
  assert.ok(target.focused&&target.scrolled&&!link.focused,"重绘后应定位新按钮");
  for(const stale of [(_,r)=>r.hash="new",s=>s.camera_solution.components[1].binding.version="new",
      (_,r)=>r.completed[0].result.fusion.registration[1].status="adjusted",
      (_,r)=>r.completed[0].files[0].sha256="new",(_,r)=>r.invalid_steps={merged:"失效"}]){
    window.productionUI.showRun=async()=>changed(stale);
    await assert.rejects(handoff.review.back(),/已变更/);
  }
  const late=gate();target.focused=false;
  window.productionUI.showRun=()=>late.promise;
  const back=handoff.review.back();taskTicket++;late.resolve(run);await back;
  link.click();assert.equal(opened.length,0);assert.equal(target.focused,false);
}
(async()=>{await adjustedPairs();await referenceAndActions();await editAndReturn();await expired();await otherSources();await groupWeights();await retry();reviewAction();coverageReport();await originalNetwork();})()
  .catch(error=>{console.error(error);process.exitCode=1;});
