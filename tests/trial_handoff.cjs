// Standalone trials UI, synthetic task switches and run records only.
"use strict";
const assert=require("node:assert/strict");
const elements=new Map();
class E{
  constructor(kind,text=""){this.tag=kind;this.children=[];this.text=text;this.value="";this.disabled=false;this.checked=false;this.dataset={};}
  get textContent(){return this.text+this.children.map(x=>x.textContent).join("");}
  set textContent(t){this.text=t;this.children=[];}
  get options(){return this.children;}
  get nested(){return this.children.flatMap(x=>[x,...x.nested]);}
  get id(){return this._id;}
  set id(v){this._id=v;elements.set(v,this);}
  append(...kids){this.children.push(...kids);}
  add(opt){this.append(opt);}
  replaceChildren(...kids){this.children=kids;}
  before(){}setAttribute(){}
  addEventListener(type,callback){this["on"+type]=callback;}
  click(){if(!this.disabled)return this.onclick?.();}
  contains(v){return this.nested.includes(v);}
  querySelector(sel){return this.nested.find(x=>x.tag===sel||(x.tag==="option"&&sel.includes(x.value)));}
  querySelectorAll(sel){return this.nested.filter(x=>sel.split(",").includes(x.tag));}
}
global.node=(tag,text)=>new E(tag,text);
global.Option=class extends E{constructor(text,value){super("option",text);this.value=value;}};
global.document={createTextNode:x=>node("text",x)};
global.window={};
global.$=id=>{if(!elements.has(id))elements.set(id,node("div"));return elements.get(id);};
const el=k=>$("prod-"+k);
global.current={id:"A",revision:1};
for(const k of ["asp_bm","asp_mgm","local_mgm","map_mgm","map_bm","custom"])el("matching").add(new Option(k,k));
el("pilot").append(node("p"));
el("zone").add(new Option("当前研究区","area"));
el("zone").value="center";el("size-m").value="600";el("matching").value="asp_bm";
require("../planetary_workbench/web/trials.js");
const ui=window.trialsUI;
const s={batch:[{left:"a",right:"b"},{left:"a",right:"c"},{left:"a",right:"d"}]};
const run={id:"run",task_id:"A",revision:1,current_revision:1,status:"partial",invalid_steps:{},completed:[],
  snapshot:{options:{trial:{methods:["asp_mgm","asp_bm"]},pairs:s.batch},images:[{product_id:"left"},{product_id:"right"}]},
  trial_comparison:{groups:[{method:"asp_bm",ranking:[{method:"asp_bm"},{method:"asp_mgm"}],records:[],errors:[],
    pair:{number:1,indices:[0,1]}},{method:null,ranking:[],records:[],errors:["missing"],pair:{number:2,indices:[0,1]}}]}};
el("runs").value=run.id;
(async()=>{
  let changed=0;
  el("crop-mode").value="auto";
  ui.restore({trial:true});
  ui.update(true,false);
  assert.deepEqual(ui.values().methods,["asp_bm","asp_mgm"]);
  const extras=el("variants").querySelector("details");
  assert.equal(extras.open,false);
  el("crop-mode").value="full";ui.update(true,false);
  assert.equal(el("trial-scope").hidden,false);
  assert.equal(ui.problem()[0],"trial-auto");
  assert.throws(()=>ui.options({}),/全幅/);
  el("crop-mode").value="manual";ui.update(true,false);
  assert.throws(()=>ui.options({}),/手动窗口/);
  el("zone").value="area";ui.update(true,false);
  const area={};ui.options(area);
  assert.equal(area.trial.width_m,undefined);
  assert.equal(el("trial-scope").hidden,true);
  el("zone").value="center";el("crop-mode").value="auto";
  ui.restore({trial:true,methods:["asp_bm","local_mgm","map_mgm"]});ui.update(true,false);
  assert.equal(extras.open,true);
  assert.equal(ui.reference(),true);
  for(const v of ["","0","31.9","10000.1","1e1000"]){
    el("size-m").value=v;
    assert.equal(ui.problem()[0],"size-m");
    assert.throws(()=>ui.options({}),/试验宽度/);
  }
  el("size-m").value="256";
  ui.update(true,true);assert.ok(el("trial-line").hidden&&el("pilot").hidden);
  const source={};ui.options(source);assert.equal(source.trial,undefined);
  ui.update(true,false);
  const trial={};ui.options(trial);
  assert.deepEqual(trial.trial,{zone:"center",width_m:256,methods:["asp_bm","local_mgm","map_mgm"]});
  assert.match(ui.describe(trial.trial),/仅试匹配.*区内中心.*256 米.*asp_bm.*local_mgm/);
  ui.restore({trial:true,methods:[]});ui.update(true,false);
  assert.throws(()=>ui.options({}),/至少勾选/);
  ui.restore({trial:true});
  ui.update(true,false,s);
  ui.onChange(()=>{changed++;ui.update(true,false,s);});
  const field=el("trial-pairs");
  function cycle(){
    const form=ui.values();
    current={id:"B"};ui.restore(null);ui.update(false,false,null);
    current={id:"A"};ui.restore(form);ui.update(true,false,s);
  }
  field.value="2";field.oninput();
  el("size-m").value="720";el("size-m").oninput();
  assert.equal(changed,2);
  cycle();
  const options={pairs:s.batch};
  ui.options(options);
  assert.deepEqual(options.trial_pairs,[1]);
  assert.equal(options.trial.width_m,720);
  field.value="2,2";field.oninput();cycle();
  assert.throws(()=>ui.options({pairs:s.batch}),/不同的像对/);
  ui.update(true,false,{...s,trialPicks:[0]});
  assert.equal(field.value,"1");

  el("zone").value="many";el("zone").onchange();
  assert.equal(el("trial-zones").hidden,false);
  el("try-zone-weak").checked=false;el("try-zone-weak").onchange();
  assert.throws(()=>ui.options({}),/至少两种/);
  el("try-zone-steep").checked=true;el("try-zone-steep").onchange();
  assert.equal(ui.reference(),true);
  const prefs=ui.values();
  ui.restore(null);ui.restore(prefs);
  const many={};ui.options(many);
  assert.deepEqual(many.trial.zones,["center","steep"]);
  assert.equal(many.trial.width_m,720);
  el("zone").value="weak";el("zone").onchange();
  assert.equal(el("trial-zones").hidden,true);
  assert.equal(ui.reference(),false);

  const box=el("compare"),sent=[];
  let release;
  const wait=new Promise(resolve=>{release=resolve;});
  const submit=async(row,params,action)=>{sent.push([params,action]);await wait;throw Error("旧任务失败");};
  ui.compare(run,false,submit);
  const old=box.querySelector("button"),edit=box.querySelector("select");
  edit.value="asp_mgm";edit.onchange();
  ui.compare(structuredClone(run),false,submit);
  await old.click();
  assert.equal(sent.length,0);
  const pick=box.querySelector("select");
  assert.equal(pick.value,"asp_mgm","history polling reset a chosen method");
  const apply=box.querySelector("button").click();
  assert.ok(pick.disabled);
  assert.ok(box.querySelectorAll("button").every(b=>b.disabled));
  pick.value="asp_bm";pick.onchange();
  ui.compare(structuredClone(run),false,submit);
  assert.ok(box.inert);
  await box.querySelectorAll("button")[1].click();
  assert.deepEqual(sent,[[["asp_mgm",null,null],"formal"]]);
  current={id:"C"};el("error").textContent="新任务提示";release();await apply;
  assert.equal(el("error").textContent,"新任务提示");
  assert.equal(box.inert,false);
  current={id:"A",revision:1};

  const record={id:"t",label:"BM",kind:"trial",files:[],
    result:{trial:{method:"asp_bm",success:false,failure:"预投影网格过大",measured_bytes:0,seconds:2}}};
  const single={...run,status:"failed",snapshot:{options:{trial:{methods:["asp_bm"]}}},
    trial_comparison:{method:null,eligible:0,metrics:[]},completed:[record]};
  const retried=[];
  const replay=(_row,...args)=>{retried.push(args);};
  for(const status of ["failed","succeeded"]){
    ui.compare({...single,status},false,replay);
    assert.match(box.textContent,/0 \/ 1/);
    assert.match(box.textContent,/换窗或换方法重试/);
    assert.doesNotMatch(box.textContent,/采用参数|本窗推荐|名次/);
    await box.querySelector("button").click();
    assert.deepEqual(retried.pop(),["asp_bm","retry"]);
  }
  assert.match(ui.card(single,record).textContent,/试匹配失败/);
  const affine=ui.card(single,{...record,label:"试匹配 · 低纹理 · BM · 仿射极线"});
  assert.ok(affine.textContent.startsWith("试匹配 · 低纹理 · "+ui.name("asp_bm")+" · 试匹配失败"));
  assert.match(affine.textContent,/处理记录 · 试匹配 · 低纹理 · BM · 仿射极线/);
  const ranking=[{method:"asp_bm",direct:100,p95:8.24,lr:.029,seconds:42},
                 {method:"asp_mgm",direct:100,p95:8.24,lr:.041,seconds:97}];
  const compared={...single,status:"succeeded",snapshot:{options:{trial:{methods:ranking.map(r=>r.method)}}},
    completed:ranking.map(r=>({kind:"trial",id:r.method,result:{trial:{method:r.method,success:true,seconds:r.seconds,
      cloud:{direct_percent:r.direct,disparity:{retained_percent:90,left_right_px:{mean:r.lr}},intersection_m:{p95:r.p95}}}}})),
    trial_comparison:{method:"asp_bm",eligible:2,metrics:["p95","lr"],ranking}};
  ui.compare(compared,false,replay);
  const primary=()=>box.querySelectorAll("button").filter(b=>b.className==="primary");
  assert.equal(primary().length,1);
  assert.equal(box.querySelector("thead").querySelectorAll("th")[1].textContent,"操作");
  assert.equal(box.querySelector("tbody").querySelector("tr").children[1].querySelector("button"),primary()[0]);
  assert.match(box.textContent,/左右差均值更小/);
  assert.match(box.textContent,/视差保留率.*不参与排序/);
  const rules=box.querySelector("details");
  assert.equal(rules.open,false);
  rules.open=true;
  ui.compare(structuredClone(compared),false,replay);
  assert.equal(box.querySelector("details").open,true);
  const trialOptions={trial:{zone:"center",width_m:256,methods:["asp_bm","asp_mgm"]},mode:"dem",
    bundle:false,image_ids:["L","R"],matching:"asp_bm"};
  const pairRun={...compared,snapshot:{options:trialOptions},completed:[
    {id:"site",kind:"trial_site",result:{site:{extent:[-130,600,130,860]}}},...compared.completed]};
  const adjust=()=>box.querySelectorAll("button").find(b=>b.textContent.includes("勾选平差"));
  ui.compare(pairRun,false,replay);
  assert.match(box.textContent,/本窗 260 × 260 米.*目标 256 米.*未做双景相对平差.*检查全区缺口和高程/);
  assert.match(box.textContent,/即使达到 100%.*仍可能有缺口/);
  {
    const before={...structuredClone(pairRun),id:"old",hash:"a",created_at:"2026-10-01",trial_context:"pair"};
    const after={...structuredClone(pairRun),id:"new",hash:"b",created_at:"2026-10-02",trial_context:"pair"};
    after.snapshot.options.bundle=true;
    ui.compare(after,false,replay);
    assert.match(box.textContent,/试窗单独做双景相对平差，正式处理时重新平差/);
    after.trial_comparison.ranking[0].p95=.22;
    const menu=[{...after,trial_window:"window",trial_bundle:true},{...before,trial_window:"window",trial_bundle:false}];
    const read=async (r,live=true)=>{
      ui.compare(after,false,replay);
      const seen=[];
      await ui.baseline(after,menu,async id=>{seen.push(id);if(!r)throw Error("missing");return r;},()=>live);
      assert.deepEqual(seen,["old"]);return box.textContent;
    };
    assert.match(await read(before),/平差前后.*8.24 → 0.22.*不能证明高程精度/);
    for(const change of [{id:"other"},{hash:"changed"},{task_id:"other"},{revision:20},{current_revision:2},
      {status:"failed"},{trial_context:null},{trial_context:"else"},{invalid_steps:{x:"lost"}},
      {snapshot:after.snapshot},{trial_comparison:{ranking:[{method:"asp_bm",p95:null}]}}]){
      assert.doesNotMatch(await read({...before,...change}),/平差前后/);
    }
    assert.doesNotMatch(await read(null),/平差前后/);
    assert.doesNotMatch(await read(before,false),/平差前后/);
    menu[1].trial_window="else";
    let calls=0;
    await ui.baseline(after,menu,async()=>{calls++;return before;},()=>true);
    assert.equal(calls,0);
    ui.compare(pairRun,false,replay);
  }
  assert.equal(box.querySelector("button").textContent,"带入正式方案");
  await adjust().click();
  assert.deepEqual(retried.pop(),["asp_bm","adjust"]);
  for(const option of [{bundle:true},{bundle:undefined},{pairs:[1]},{camera_solution:{}},{control_network:{}},
      {trial_pairs:[0]},{mode:"ortho"},{image_ids:["L"]},{trial:{...trialOptions.trial,zones:["center","dark"]}}]){
    ui.compare({...pairRun,snapshot:{options:{...trialOptions,...option}}},false,replay);
    assert.equal(adjust(),undefined);
  }
  ui.compare({...pairRun,current_revision:2},false,replay);
  assert.equal(adjust(),undefined);
  ui.compare(pairRun,true,replay);
  assert.equal(adjust(),undefined);
  ui.compare({...pairRun,trial_comparison:{...compared.trial_comparison,ranking:[
    {...ranking[0],p95:.22,rank:0,quality:1},{...ranking[1],p95:.18,rank:0,quality:1}]}},false,replay);
  assert.match(box.textContent,/左右差均值更小，交会 P95 更大。名次分和覆盖相同，按用时较短推荐/);
  ranking[1].lr=ranking[0].lr;
  ui.compare(compared,false,replay);
  assert.match(box.textContent,/用时更短/);
  ui.compare({...compared,invalid_steps:{asp_bm:"失效"}},false,replay);
  assert.doesNotMatch(box.textContent,/用时更短|本窗推荐/);
  ui.compare({...single,current_revision:2},false,replay);
  assert.ok(box.querySelector("button").disabled);
  ui.compare({...single,invalid_steps:{t:"文件变化"}},false,replay);
  assert.match(box.textContent,/已失效/);
  assert.ok(box.querySelector("button").disabled);
  ui.compare({...single,snapshot:{...single.snapshot,steps:[{id:"camera-01"},{id:"t",dependencies:["camera-01"]}]},
    invalid_steps:{"camera-01":"预览图有变化",t:"前置成果失效 · camera-01"}},false,replay);
  assert.match(box.textContent,/受第 1 步影响/);
  assert.doesNotMatch(box.textContent,/camera-01/);
  assert.ok(box.querySelector("button").disabled);
  const noResults={...single,completed:[],snapshot:{options:{trial:{methods:["asp_bm","asp_mgm"]}}}};
  ui.compare(noResults,true,replay);
  assert.match(box.textContent,/试匹配进度/);
  assert.equal(box.querySelector("button"),undefined);
  ui.compare(noResults,false,replay);
  assert.match(box.textContent,/试匹配未完成/);
  await box.querySelector("button").click();
  assert.deepEqual(retried.pop(),["asp_bm","restore"]);
  const good={id:"t2",kind:"trial",result:{trial:{success:true,method:"asp_mgm",seconds:1,
    cloud:{direct_percent:50,disparity:{retained_percent:50}}}}};
  ui.compare({...noResults,status:"paused",completed:[good],
    trial_comparison:{method:"asp_mgm",eligible:1,metrics:[],ranking:[{id:"t2",method:"asp_mgm"}]}},false,replay);
  assert.match(box.textContent,/未完成/);
  assert.ok(box.querySelector("button").disabled);
  assert.doesNotMatch(box.textContent,/本窗推荐/);
  const tied={...compared,trial_comparison:{...compared.trial_comparison,tied:true,method:null}};
  ui.compare(tied,false,replay);
  assert.equal(primary().length,0,"并列不突出某个方法");
  assert.match(box.textContent,/并列/);
  assert.doesNotMatch(box.textContent,/本窗推荐|未取得可用/);
  assert.equal(box.querySelectorAll("button").filter(b=>!b.disabled).length,2);
  ui.compare({...noResults,status:"succeeded",completed:[record,good],
    trial_comparison:{method:null,eligible:1,metrics:[],ranking:[{id:"t2",method:"asp_mgm"}]}},false,replay);
  assert.match(box.textContent,/取得区内落点 · asp_mgm/);
  assert.doesNotMatch(box.textContent,/本窗推荐/);
  assert.match(box.textContent,/换窗或换方法重试/);
  await box.querySelectorAll("button")[1].click();
  assert.deepEqual(retried.pop(),["asp_mgm","formal"]);
  const singleTrial={...trialOptions,trial:{...trialOptions.trial,methods:["asp_mgm"]}};
  const before={...pairRun,id:"before",hash:"prior",created_at:"2026-10-01",trial_context:"pair",
    trial_window:"one",trial_bundle:false,snapshot:{options:singleTrial},completed:[pairRun.completed[0],good],
    trial_comparison:{method:null,eligible:1,metrics:["p95"],ranking:[{id:"t2",method:"asp_mgm",p95:3}]}};
  const after={...before,id:"after",hash:"current",created_at:"2026-10-02",trial_bundle:true,
    snapshot:{options:{...singleTrial,bundle:true}}};
  ui.compare(after,false,replay);
  await ui.baseline(after,[after,before],async()=>before,()=>true);
  assert.match(box.textContent,/平差前后/);
  const summary={windows:[
    {zone:"center",records:["t2"],extent:[50,60,70,80],status:"ready",metrics:["p95"],method:"asp_mgm",eligible:2},
    {zone:"steep",records:[],status:"failed",reason:"相机未覆盖"}],
    ranking:[{method:"asp_mgm",successes:1,complete:true,min_direct:50,score:0}],usable:1,comparable:1,
    eligible:1,reason:"有直接落点的不同地面窗口不足两个",method:null};
  const one={...single,snapshot:{options:many},trial_comparison:summary,completed:[good]};
  const twoSites={...summary,windows:[summary.windows[0],{...summary.windows[0],zone:"weak",status:"partial"}],
    usable:2,comparable:2,reason:null,method:"asp_mgm",max_overlap:5/67.6,tie_break:"seconds",crop_overlap:[.95,.8],
    ranking:[{...summary.ranking[0],successes:2,seconds:12}]};
  const showOverlap=overrides=>{
    ui.compare({...one,trial_comparison:{...twoSites,...overrides}},false,replay);
    return box.children.filter(row=>row.tag==="div"&&row.textContent.includes("重叠")).map(row=>row.textContent);
  };
  assert.deepEqual(showOverlap({}),["地面最大重叠约 7.4% · 原片重叠（含外扩）左 95%、右 80% · 用时仅代表本次试窗"]);
  assert.deepEqual(primary().map(b=>b.textContent),["采用推荐 · asp_mgm"]);
  assert.ok(box.nested.indexOf(primary()[0])<box.nested.indexOf(box.querySelector("details")));
  assert.match(box.textContent,/不会自动运行/);
  for(const [opts,running] of [[{},true],[{current_revision:2},false],[{invalid_steps:{t2:"失效"}},false]]){
    ui.compare({...one,...opts,trial_comparison:twoSites},running,replay);
    assert.equal(primary().length,0);
    assert.ok(box.querySelectorAll("button").every(b=>b.disabled));
  }
  showOverlap({});
  assert.match(box.textContent,/按试匹配总用时较短推荐/);
  assert.match(box.textContent,/最大重叠约 7.4%/);
  assert.match(box.textContent,/左片 95%，右片 80%/);
  assert.match(box.textContent,/共 12 s/);
  assert.match(box.textContent,/查看推荐依据与重叠处理/);
  const [firstLine]=showOverlap({crop_overlap:[.97585,.97537]});
  assert.match(firstLine,/左 97.6%、右 97.5%/);
  assert.match(box.textContent,/左片 97.585%，右片 97.537%/);
  assert.match(showOverlap({max_overlap:0,crop_overlap:[0,.00005]})[0],/重叠0%.*左 0%、右 不足 0.1%/);
  for(const crop_overlap of [undefined,null,[.9],[1.1,.8],[null,.7],[.9,NaN]]){
    assert.match(showOverlap({max_overlap:null,crop_overlap})[0],/地面最大重叠未知.*原片重叠（含外扩）未知/);
    assert.doesNotMatch(box.textContent,/两窗原片裁片重叠/);
  }
  assert.deepEqual(showOverlap({windows:summary.windows}),[]);
  assert.doesNotMatch(showOverlap({usable:3,windows:[...twoSites.windows,{...summary.windows[0],zone:"flat"}]})[0],/原片/);
  showOverlap({windows:[...twoSites.windows,summary.windows[1]]});
  assert.equal(box.querySelectorAll("details").filter(d=>d.textContent.includes("两窗原片裁片重叠")).length,2);
  ui.compare({...one,snapshot:{options:{...many,bundle:true}}},false,replay);
  assert.match(box.textContent,/试窗单独做双景相对平差，正式处理时重新平差/);
  ui.compare({...one,snapshot:{options:{...many,camera_solution:{id:"abcd1234ef"}}}},false,replay);
  assert.match(box.textContent,/沿用改正相机 abcd1234/);
  ui.compare(one,false,replay);
  assert.match(box.textContent,/暂不推荐/);assert.match(box.textContent,/相机未覆盖/);
  assert.equal(primary().length,0);
  assert.doesNotMatch(box.textContent,/采用推荐/);
  await box.querySelector("button").click();
  assert.deepEqual(retried.pop(),["asp_mgm","formal"]);
  await box.querySelectorAll("button")[1].click();
  assert.deepEqual(retried.pop(),["asp_bm","restore"]);
  const multi={...run,snapshot:{...run.snapshot,options:{...run.snapshot.options,...many}},
    trial_comparison:{groups:[{...run.trial_comparison.groups[0],...summary}]}};
  ui.compare(multi,false,replay);
  assert.ok(box.querySelector("button").disabled,"insufficient data silently adopted a winner");
  assert.equal(primary().length,0);
  const manual=box.querySelector("select");
  assert.ok(!manual.disabled);manual.value="asp_mgm";manual.onchange();
  assert.deepEqual(primary().map(b=>b.textContent),["带入逐对参数 · 检查正式方案"]);
  await box.querySelector("button").click();
  assert.deepEqual(retried.pop(),[["asp_mgm",null,null],"formal"]);
  ui.compare(structuredClone(multi),false,replay);
  assert.equal(box.querySelector("select").value,"asp_mgm");
  for(const key of ["attempt","revision","method","camera","evidence","hash","task","invalid"]){
    const saved=current,derivative=structuredClone(multi);
    if(key==="attempt")derivative.attempt=2;
    if(key==="revision")derivative.current_revision=derivative.revision=2;
    if(key==="camera")derivative.snapshot.options.camera_solution={id:"other"};
    if(key==="evidence")derivative.trial_comparison.groups[0].records=["new"];
    if(key==="hash")derivative.hash="other";
    if(key==="method")derivative.trial_comparison.groups[0].ranking[0].min_direct=89;
    if(key==="task")current={id:"B",revision:1};
    if(key==="invalid")derivative.invalid_steps={t2:"missing"};
    ui.compare(derivative,false,replay);
    assert.equal(box.querySelector("select").value,"keep",key);
    current=saved;
    ui.compare(multi,false,replay);
    const again=box.querySelector("select");
    again.value="asp_mgm";again.onchange();
  }
  ui.compare({...one,invalid_steps:{t2:"失效"}},false,replay);
  assert.ok(box.querySelectorAll("button").every(b=>b.disabled));
  ui.compare({},false);
  assert.ok(box.hidden);
  assert.equal(box.querySelector("button"),undefined);
  let fail;
  global.api=()=>new Promise((resolve,reject)=>{fail=reject;});
  ui.restore({trial:true,methods:["custom"]});ui.update(true,false);
  current={id:"C"};el("custom-hint").textContent="新任务程序";
  fail(Error("旧任务程序读取失败"));
  await Promise.resolve();
  assert.equal(el("custom-hint").textContent,"新任务程序");
  console.log("trial handoff checks passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
