// Run control.js with local responses only. No files, servers, time-consuming matches or camera jobs.
"use strict";
const assert=require("node:assert/strict");
const elements=new Map();
class Element{
  constructor(tag,text=""){
    Object.assign(this,{tag,textContent:text,children:[],dataset:{},value:"",classList:{toggle(){},add(){}},files:[]});
  }
  set id(k){elements.set(k,this);}
  get options(){return this.children;}
  get length(){return this.children.length;}
  get childElementCount(){return this.children.length;}
  get parentElement(){return this;}
  append(...kids){
    if(this.tag==="select"&&!this.length&&kids.length)this.value=kids[0].value;
    this.children.push(...kids);
  }
  prepend(...kids){this.children.unshift(...kids);}
  replaceChildren(...kids){this.children=[];this.textContent="";if(this.tag==="select")this.value="";this.append(...kids);}
  querySelectorAll(query){
    return this.children.flatMap(c=>c instanceof Element?[...(query.split(",").includes(c.tag)?[c]:[]),...c.querySelectorAll(query)]:[]);
  }
  closest(){return this;}
  querySelector(query){return this.querySelectorAll(query)[0];}
  addEventListener(){} setAttribute(k,v){this[k]=v;} setCustomValidity(){} close(){this.open=false;} reset(){} remove(){}
  focus(){document.activeElement=this;}
  showModal(){this.open=true;$("jnt-close").focus();}
  createTHead(){return this;} createTBody(){return this;} insertRow(){return this;} insertCell(){return this;}
  reportValidity(){return true;} scrollIntoView(){}
}
global.node=(tag,text)=>new Element(tag,text);
global.$=k=>{
  if(!elements.has(k))elements.set(k,node(k==="cn-history"?"select":"div"));
  return elements.get(k);
};
const cn=k=>$("cn-"+k),noop=()=>{};
global.ResizeObserver=class{disconnect(){}observe(){}};
global.requestAnimationFrame=noop;
global.current={id:"A"};$("workspace").dataset.view="control-panel";
let opening,cancel=false;
global.window={
  createGroundCraters:()=>({sync:noop,reset:noop}),
  workbenchView:{show(){if(!cancel)opening=window.controlUI.open();}},
  measurementUI:{close:noop,changed:()=>false},jointUI:{showOffer:noop,close:noop},
  cameraReplay:{close:noop},connectivityUI:{close:noop},controlSupport:{close:noop}
};
const inputs="abcd".split("").map(id=>({id,name:id,path:id,eligible:true}));
const stop={id:"pause",inputs:[inputs[0],inputs[3]],status:"interrupted",resumable:true,message:"中断",versions:[]};
const saved={id:"net",inputs,status:"succeeded",versions:["new","old"].map(id=>({id,summary:{points:10}}))};
const result=version=>({run_id:"net",version,images:[],pairs:[],points:[],filters:{},summary:{
  points:version==="old"?10:20,measures:0,kept:0,components:[],warnings:[]}});
let records=[saved,stop],pending,review=async v=>result(v);
global.api=async(path,method,body)=>{
  if(path==="tasks/A/control")return {inputs,prefix:"local",runs:records};
  if(path==="tasks/B/control")return {inputs:[],runs:[]};
  assert.equal(path,"tasks/A/control/net/review");return review(body.version);
};
require("../planetary_workbench/web/control.js");
const ui=window.controlUI,choice=()=>cn("choices").querySelectorAll("input");
const checked=()=>choice().filter(i=>i.checked).map(i=>i.value).join("");
const history=cn("history"),change=v=>{history.value=v;return history.onchange({target:history});};
const refresh=async()=>{cn("refresh").onclick();await new Promise(resolve=>setImmediate(resolve));};
const expectScope=(pool,ids)=>{
  assert.equal(choice().map(i=>i.value).join(""),pool);
  assert.equal(checked(),ids);
  assert.equal(cn("chosen").length,ids.length);
};
(async()=>{
  let partial=[{...inputs[2],eligible:false,reason:"格式不支持"}];
  const normal=global.api;
  global.api=async()=>({inputs:partial,runs:[]});
  await ui.open();
  const supplement=()=>cn("choices").querySelector("button");
  assert.match(supplement().textContent,/补充影像/);assert(!supplement().disabled);
  partial=[...partial,inputs[0]];ui.catalogAdded("A");await new Promise(resolve=>setImmediate(resolve));
  assert.match(supplement().textContent,/补充影像/);
  const single=choice()[1];single.checked=true;single.onchange();
  cn("find").value="不存在";cn("find").oninput();
  assert.equal(supplement().textContent,"清除搜索");global.document={};supplement().onclick();
  assert.equal(checked(),"a");assert.match(supplement().textContent,/补充影像/);
  partial=[...partial,inputs[1]];ui.catalogAdded("A");await new Promise(resolve=>setImmediate(resolve));
  assert.equal(supplement(),undefined);assert.equal(checked(),"a");
  cn("find").value="b";cn("find").oninput();assert.equal(supplement(),undefined);
  global.api=normal;
  ui.useInputs(["a","b","c"],[],{run:"base",version:"v"});await opening;
  assert.equal(history.value,"");assert.ok(cn("retry").hidden);expectScope("abc","abc");
  await refresh();assert.equal(history.value,"");expectScope("abc","abc");
  cn("find").value="b";cn("find").oninput();
  await change("pause");
  assert.equal(cn("find").value,"");assert.equal(cn("guided").checked,false);
  expectScope("abcd","ad");assert.match(cn("message").textContent,/直接构网/);
  await refresh();assert.equal(history.value,"pause");expectScope("abcd","ad");
  assert.ok(cn("inspect-tab").disabled);assert.equal(cn("retry").hidden,false);
  cn("guided").checked=true;cn("guided").onchange();expectScope("abc","a");
  assert.ok(cn("start").disabled);
  await refresh();assert.equal(history.value,"pause");expectScope("abc","a");
  // Hand-off cancelled by the receiving view may not be replayed during refresh.
  cancel=true;ui.useInputs(["b","c"]);cancel=false;await refresh();expectScope("abc","a");
  await change("net/old");assert.equal(cn("review").hidden,false);
  await refresh();assert.equal(history.value,"net/old");assert.equal(cn("review").hidden,false);
  cn("build-tab").onclick();await refresh();
  assert.equal(history.value,"net/old");assert.ok(cn("review").hidden);assert.equal(cn("inspect-tab").disabled,false);
  cn("inspect-tab").onclick();
  // Never display the old exportable result alongside a newer version in the selector.
  review=async()=>{throw Error("记录不可读");};
  await change("net/new");assert.ok(cn("review").hidden&&cn("inspect-tab").disabled);
  assert.equal(cn("message").textContent,"记录不可读");
  review=()=>new Promise(resolve=>{pending=resolve;});
  const delayed=change("net/old");await change("pause");pending(result("old"));await delayed;
  assert.equal(history.value,"pause");assert.ok(cn("review").hidden);expectScope("abcd","ad");
  records=[saved];await refresh();
  assert.equal(history.value,"");assert.ok(cn("retry").hidden&&cn("inspect-tab").disabled);
  assert.match(cn("message").textContent,/不可用/);
  const unfinished=change("net/new");current.id="B";await ui.open();pending(result("new"));await unfinished;
  assert.equal(history.value,"");assert.ok(cn("review").hidden&&cn("guided-box").hidden);expectScope("","");
  // A same-run transition from pending to complete may resolve to a version, but not another run.
  current.id="A";records=[saved,stop];ui.showRun("pause");await opening;
  assert.equal(history.value,"pause");expectScope("abcd","ad");
  records=[saved,{...stop,status:"succeeded",versions:[{id:"done",summary:{points:5}}]}];
  global.api=async path=>path==="tasks/A/control"?{inputs,runs:records,prefix:"local"}:{...result("done"),run_id:"pause"};
  await refresh();assert.equal(history.value,"pause/done");assert.equal(cn("review").hidden,false);
  await excludedLookup();
  await jointEntry();
  await guidedFlow();
  await jointGeometry();
  await jointForm();
  console.log("control history and camera scope checks passed");
})().catch(error=>{console.error(error);process.exitCode=1;});

async function excludedLookup(){
  const id="c1a4beef"+"1".repeat(24),other="dcba9876"+"2".repeat(24),code="P0123456789ABCDEF";
  const list=[{...saved,versions:[id,other].map(id=>({id,summary:{points:1}}))}];
  global.Image=class{};
  global.sessionStorage={getItem:noop};
  global.fetch=async()=>({ok:false,json:async()=>({error:"离线预览"})});
  global.api=async(path,method,body)=>{
    if(path==="tasks/A/control")return {inputs,runs:list,prefix:"local"};
    assert.equal(path,"tasks/A/control/net/review");
    const row=[10,20,30,40,.5,1.23,null,"手动排除"];
    return {...result(body.version),images:inputs.slice(0,2),points:[{id:"kept"}],
      pairs:[{left:0,right:1,total:2,kept:1,matches:[[1,2,3,4,.5,1,"kept",""],row]}],
      excluded_labels:body.version===id?{"2":code}:{}};
  };
  await ui.open();await change("net/"+id);
  assert.deepEqual(history.options.filter(o=>o.value).map(o=>o.textContent.slice(0,8)),["c1a4beef","dcba9876"]);
  const lookup=text=>{cn("id").value=text;cn("id").oninput();return cn("point").querySelector("strong")?.textContent;};
  assert.equal(lookup(code),undefined);
  cn("state").value="rejected";cn("state").onchange();
  for(const text of [code.toLowerCase(),"候选 2"]){
    assert.equal(lookup(text),code);
    assert.match(cn("point").querySelector("p").textContent,/手动排除.*候选 2/);
    assert(!cn("point").querySelectorAll("button").some(b=>/标记剔除|原图量测/.test(b.textContent)));
    assert(!ui.unsaved()&&cn("save").disabled);
  }
  await change("net/"+other);cn("state").value="rejected";cn("state").onchange();
  assert.equal(lookup(code),undefined);
  assert.equal(lookup("候选 2"),"候选 2");
  // The one visible row in a remote page still has its full-network ordinal.
  const original=global.api;
  global.api=async(...args)=>{
    const data=await original(...args),pair=data.pairs[0];
    pair.matches=[[...pair.matches[1],24008]];
    return {...data,excluded_labels:{"24008":code},window:{
      pair:0,text:code,state:"rejected",total:1,offset:0,limit:6000}};
  };
  await change("net/"+id);
  assert.equal(cn("point").querySelector("strong").textContent,code);
  assert.match(cn("point").querySelector("p").textContent,/候选 24008/);
  global.api=original;
}

async function jointEntry(){
  global.document={body:node("body")};
  const j=k=>$("jnt-"+k),bar=cn("pwf"),box=j("pwf"),alerts=[];
  for(const row of [bar,box])row.append(node("span"),node("button"));
  const message=()=>bar.children[0].textContent;
  global.alert=t=>alerts.push(t);global.confirm=()=>true;
  Object.assign(j("max_iterations"),{type:"number",min:"2",max:"200",step:"1",value:"50"});
  Object.assign(j("tolerance"),{type:"number",min:"1e-12",max:"0.01",step:"any"});
  Object.assign(j("twist"),{type:"checkbox",checked:true});
  require("../planetary_workbench/web/control_bundle.js");
  const joint=window.jointUI;
  const offer=params=>joint.offer({step:"jigsaw",params});
  const readJobs=async()=>{await new Promise(resolve=>setImmediate(resolve));};
  let jobs=[];
  global.api=async(path,method,payload)=>{
    if(path==="tasks/A/control")return {inputs:records.length?inputs:[],runs:records,prefix:"local"};
    if(path==="tasks/A/control/net/review")return result(payload.version);
    if(path==="tasks/A/control/net/solutions")return jobs;
    if(path==="tasks/B/control")return {inputs:[],runs:[]};
    throw Error("不允许提交 "+path);
  };
  records=[];assert(offer({MAXITS:"25",TWIST:"no",FROM:"排除原文件.cub"}));
  await ui.open();
  assert.match(message(),/尚无|暂无/);assert.match(message(),/导入/);
  assert.doesNotMatch(message(),/选择.*已保存/);
  assert.equal(bar.children[0].role,"status");
  bar.children[1].onclick();assert(bar.hidden&&box.hidden);
  assert.equal(document.activeElement,cn("add-images"));
  assert(!offer({MAXITS:"-1"}));assert.match(alerts.pop(),/MAXITS/);
  assert(!offer({CAMSOLVE:"all"}));assert.match(alerts.pop(),/CAMSOLVE/);
  assert(offer({MAXITS:"",FROM:"旧.cub"}));await ui.open();assert(bar.hidden&&box.hidden);
  assert(offer({MAXITS:"25",TWIST:"no",SIGMA0:"",FROM:"旧.cub"}));
  global.confirm=()=>false;
  assert(!offer({MAXITS:"26"}));assert(!offer({MAXITS:""}));
  records=[stop,saved];await ui.open();
  assert.match(message(),/选择/);assert.doesNotMatch(message(),/暂无/);
  const get=global.api;
  global.api=async()=>{throw Error("不存在的版本");};
  await change("net/new");assert.match(message(),/刷新/);
  global.api=get;
  await change("net/old");
  assert.match(message(),/old/);assert.match(message(),/联合平差/);
  assert.match(box.children[0].textContent,/MAXITS=25/);
  assert.doesNotMatch(box.children[0].textContent,/FROM|SIGMA0|旧.cub|26/);
  jobs=[{version:"old",id:"prior",status:"succeeded",options:{mode:"joint"}}];
  cn("bundle").onclick();await readJobs();
  assert.equal(j("form").hidden,false,"普通入口应先显示待核对参数");
  assert.equal(j("records").disabled,false);assert.equal(document.activeElement,box.children[1]);
  box.children[1].onclick();assert.equal(j("max_iterations").value,"50");assert(!bar.hidden);
  global.confirm=()=>true;box.children[1].onclick();
  assert.equal(Number(j("max_iterations").value),25);assert.equal(j("twist").checked,false);
  assert(bar.hidden&&box.hidden&&j("advanced").open);assert.equal(document.activeElement,j("anchors"));
  assert(j("start").disabled);joint.close();
  // 从总览定位指定相机版本时应优先查看该记录。来源变化时也不能应用新参数。
  jobs[0].status="failed";
  assert(offer({MAXITS:"25"}));
  ui.showVersion({run_id:"net",version:"old",adjustment:{id:"prior"}});await opening;await readJobs();
  assert.equal(j("history").value,"prior");assert(!j("detail").hidden&&j("form").hidden);
  joint.close();
  global.api=async(path,...args)=>path.endsWith("/review")?{...result("old"),stale:true}:get(path,...args);
  await ui.open();assert.match(message(),/变化/);cn("bundle").onclick();await readJobs();
  assert(j("form").hidden&&box.children[1].disabled);joint.close();global.api=get;
  current.id="B";await ui.open();
  assert(bar.hidden&&box.hidden);
  current.id="A";await ui.open();assert(bar.hidden&&box.hidden);
}

async function jointGeometry(){
  const j=k=>$("jnt-"+k),tick=()=>new Promise(resolve=>setImmediate(resolve));
  const options={mode:"joint"},products=["A","B"];
  const cameras=products.map((product_id,index)=>({product_id,index,group:0,sensor:"nac",sha256:"fake",
    angles_deg:{RA:0,DEC:0,TWIST:0},correction:"embedded_jigsaw"}));
  const network={images:products.map(id=>({name:id+".cub"})),version:"new",summary:{kept:4}};
  const geometry={products,n:3,total:4,rejected:1,degenerate:0,unmatched:0,before_gap_median_m:8,
    after_gap_median_m:.2,height_change_median_m:240,abs_height_change_median_m:240};
  const stats={n:4,rmse:.1},methods={before:stats,adjusted:stats,shift:stats,balanced:stats};
  const fit={groups:{all:{total:4,complete:4,scenes:[0,1],pairs:1,all:methods,common:methods}}};
  const details={cameras,groups:[{anchor:0}],options,surface:{name:"测试地形",kind:"radius_cube"},
    tracks:{fit:4},warnings:[],benchmark:[],exports:{}};
  const versions={sample:geometry,old:undefined,wrong:{...geometry,products:["A","C"]},
    missing:{...geometry,after_gap_median_m:null},invalid:{...geometry,n:0,degenerate:2,unmatched:1},
    changed:{...geometry,height_change_median_m:-4.5}};
  const jobs=Object.keys(versions).map(id=>({id,status:"succeeded",version:"new",
    options:id==="old"?{...options,surface_model:"lola128",anchors:[1]}:options}));
  const calls=[];
  const read=async path=>{
    calls.push(path);
    if(!path)return jobs;
    const id=path.slice(1);
    const diagnostics={fit_residuals_px:id==="changed"?{n:4,rmse:4.3,p95:5}:stats,projection:{mode:"south"},
      relative:{fit,tune:{groups:{}},check:{groups:{}}},fit_geometry:versions[id]};
    if(["sample","wrong"].includes(id)){
      diagnostics.relative.tune=fit;
      diagnostics.tune_geometry={...versions[id],rejected:0,n:4,height_change_median_m:-8.9,abs_height_change_median_m:8.9};
    }
    return {...details,id,tracks:{fit:4,tune:diagnostics.tune_geometry?4:0},binding:{id,solution_sha256:id},diagnostics};
  };
  const content=e=>typeof e==="string"?e:e.textContent+e.children.map(content).join("");
  const inspect=async id=>{
    if(id){j("history").value=id;j("history").onchange();}
    await tick();
    assert(j("detail").children.includes(j("metrics")),j("hint").textContent);
    return content(j("detail"));
  };
  window.jointUI.open(network,read,noop,()=>node("table"),null,null,{id:"sample"});
  const text=await inspect();
  assert.match(text,/双景拟合点 3 \/ 4 可比.*量测剔除 1.*8 → 0.2 米.*交会高程变化中位数 \+240 米.*独立高程点/);
  assert.match(text,/调参留出点 4 \/ 4 可比.*中位数 -8.9 米.*内部对照/);
  assert.equal(j("other").value,"wrong");
  j("comparison").append("旧结果");
  j("other").value="old";j("other").onchange();
  assert.equal(content(j("comparison")),"");
  assert.match(j("run-compare").textContent,/核对设置/);
  assert.match(j("other").title,/LOLA 地形.*锚景 2/);
  j("scope").value="all";j("scope").onchange();
  assert.doesNotMatch(content(j("metrics")),/交会高程变化/);
  j("scope").value="common";j("scope").onchange();
  assert.match(content(j("metrics")),/调参留出点/);
  j("purpose").value="fit";j("purpose").onchange();
  assert.doesNotMatch(content(j("metrics")),/交会高程变化/);
  for(const id of ["old","wrong","missing"]){
    assert.doesNotMatch(await inspect(id),/双景拟合点|交会高程变化/);
    if(id==="old")assert.equal(j("run-compare").textContent,"核对设置");
  }
  const empty=await inspect("invalid");
  assert.match(empty,/0 \/ 4 可比.*交会无效 2.*无法比较/);
  assert.doesNotMatch(empty,/间距中位数/);
  assert.match(await inspect("changed"),/中位数 -4.5 米.*建议先复核原像/s);
  assert.deepEqual(calls.map(path=>path||""),["",...Object.keys(versions).map(id=>"/"+id)]);
  window.jointUI.close();j("dialog").onclose();
}

async function jointForm(){
  const j=k=>$("jnt-"+k),tick=()=>new Promise(resolve=>setImmediate(resolve));
  const group={id:"A",frozen:"f1",name:"测高 A",stats:{core:20,points:40},frame:"MOON_ME"};
  const data={images:[{name:"a.cub"},{name:"b.cub"}],version:"v1",summary:{kept:40,components:[[0,1]]}};
  const history=collections=>async()=>({collections});
  let answer;
  const wait=()=>{global.api=()=>new Promise(resolve=>{answer=resolve;});};
  const change=(key,value)=>{j(key).value=value;j("form").oninput();j(key).onchange?.();};
  for(const k of ["collection","surface","history"])j(k).tag="select";
  j("frame").tag="input";
  j("vertical").append(j("frame"),j("collection"),j("weights"));
  for(const k of ["sigma_px","radius_m"])
    Object.defineProperty(j(k),"valueAsNumber",{get(){return Number(this.value);}});
  const previews=[];
  let jobs=[];
  const read=async(path,body)=>{
    if(!path)return jobs;
    assert.equal(path,"/preview");
    previews.push(body.options);
    return {surface:{kind:"ellipsoid",name:"相机椭球"},lola128_available:true,tracks:{check:0,tune:0},
      groups:[],warnings:[],shapes:[],reviewed:"checked"};
  };
  const show=async d=>{window.jointUI.open(d,read,noop,()=>node("table"));await tick();};
  const close=()=>{window.jointUI.close();j("dialog").onclose();};
  const preview=async()=>{j("preview").onclick();await tick();return previews.at(-1);};
  await show(data);
  assert.equal(j("solver").value,"jigsaw");
  await preview();j("preview").click=j("preview").onclick;
  j("review").querySelectorAll("button").find(b=>b.textContent.startsWith("用本机")).onclick();await tick();
  assert.equal(previews.at(-1).surface_model,"lola128");
  wait();change("solver","height");
  assert.ok(j("frame").disabled&&!j("frame").checked);
  j("frame").checked=true; // stale mark while a previous list is being replaced
  answer({collections:[group]});await tick();
  assert.equal(j("collection").value,group.id);
  assert.ok(!j("frame").disabled&&!j("frame").checked);
  const count=previews.length;
  await preview();assert.equal(previews.length,count);
  change("surface","1");change("motion","transverse");change("apply","unconstrained");
  change("seed","shape");change("radius_m","250");change("sigma_px","0.4");
  j("frame").checked=true;
  const first=await preview();
  assert.equal(first.height.reviewed,"f1");assert.equal(first.height.radius_m,250);
  change("solver","jigsaw");
  assert.equal(j("surface").value,"lola128");
  global.api=history([group,{...group,id:"B"}]);change("solver","height");await tick();
  assert.equal(j("surface").value,"1");assert.equal(j("collection").value,"A");
  assert.ok(!j("frame").checked&&j("start").disabled);
  j("frame").checked=true;assert.deepEqual(await preview(),first);
  // The same catalogue ID with a different frozen split needs a new choice.
  global.api=history([{...group,frozen:"f2"}]);j("reload").onclick();await tick();
  assert.equal(j("collection").value,"");assert.ok(j("frame").disabled&&!j("frame").checked);
  change("collection","A");assert.ok(!j("frame").disabled&&!j("frame").checked);
  j("frame").checked=true;assert.equal((await preview()).height.reviewed,"f2");
  wait();j("reload").onclick();close();
  current.id="B";
  await show({...data,version:"v2",summary:{...data.summary,ground:{fit:{xyz:2}}}});
  assert.equal(j("controls").value,"external");assert.equal(j("motion").value,"xyz");
  assert.ok(!j("frame").disabled&&!j("frame").checked);
  global.api=history([{...group,id:"C"}]);change("controls","combined");await tick();
  j("frame").checked=true;answer({collections:[group]});await tick();
  assert.equal(j("collection").value,"C");assert.ok(j("frame").checked);
  change("solver","jigsaw");change("solver","height");await tick();
  assert.equal(j("controls").value,"combined");assert.ok(!j("frame").checked);
  let fail;
  global.api=()=>new Promise((_,reject)=>{fail=reject;});
  j("reload").onclick();global.api=history([{...group,id:"C"}]);j("reload").onclick();await tick();
  j("frame").checked=true;fail(Error("迟到的旧读取错误"));await tick();
  assert.match(j("laser-note").textContent,/测高 A/);assert.ok(j("frame").checked);
  change("collection","");j("reload").onclick();await tick();
  assert.equal(j("collection").value,"");assert.ok(j("frame").disabled&&!j("frame").checked);
  for(const [list,note] of [
    [[{...group,comparison_only:true}],/仅作高程对照.*不能参与平差/],
    [[{...group,previous:true}],/其他研究区/],
    [[{...group,frozen:null},{...group,comparison_only:true}],/未分组/],
    [[{...group,frame:"unverified"}],/月固框架尚未核实/],
    [[],/导入或获取光斑/]
  ]){
    global.api=history(list);j("reload").onclick();await tick();
    assert.match(j("laser-note").textContent,note);
    assert.ok(j("frame").disabled&&!j("frame").checked);
    assert.equal(j("collection").value,"");
  }
  global.api=history([{...group,id:"B",core_by_role:{control:7},core_orbits_by_role:{control:3}}]);
  j("reload").onclick();await tick();change("collection","B");
  assert.match(j("laser-note").textContent,/区内控制组 7 点 \/ 3 轨/);
  assert.doesNotMatch(j("laser-note").textContent,/20 个光斑/);
  global.api=async()=>{throw Error("点集暂不可读");};
  j("reload").onclick();await tick();
  assert.match(j("laser-note").textContent,/暂不可读/);assert.ok(j("frame").disabled);
  close();
  // Reload a previous job with a named split. A newer split is not its replacement.
  jobs=[{id:"old",status:"failed",version:"v1",message:"测试",options:first}];
  global.api=history([{...group,frozen:"f3"}]);
  await show(data);
  j("detail").querySelectorAll("button").find(b=>b.textContent==="调整参数后另算").onclick();await tick();
  assert.equal(j("motion").value,"transverse");
  assert.equal(j("collection").value,"");assert.ok(j("frame").disabled&&!j("frame").checked);
  global.api=history([group]);j("reload").onclick();await tick();
  assert.equal(j("collection").value,"A");assert.ok(!j("frame").disabled&&!j("frame").checked);
  close();
}

async function guidedFlow(){
  const j=k=>$("jnt-"+k),tick=()=>new Promise(resolve=>setImmediate(resolve));
  const images=inputs.slice(0,3).map(i=>({...i,name:i.id+".cub",space:"unprojected_cube"}));
  const network={
    ...result("new"),images:images.slice(0,2),points:[{id:"P1"}],task_id:"A",
    pairs:[{left:0,right:1,total:35,kept:30,matches:[[1,2,3,4,.5,1,"P1",""]]}],
    summary:{kept:30,points:30,components:[[0,1]],connected:true,measures:60,warnings:[]}
  };
  const run={...stop,id:"active",status:"running",total:1,completed:0};
  const old={id:"done",status:"failed",version:"new",options:{mode:"joint"},message:"已失败"};
  const job={...old,id:"pending",message:"正在平差",status:"running",completed:1,total:10};
  let data={inputs:[],runs:[]},jobs=[],failure=false,previewError=false,posted=[];
  global.api=async(path,method,body)=>{
    if(path==="tasks/A/control"&&method==="GET")return data;
    if(path.endsWith("/review"))return structuredClone(network);
    if(path.endsWith("/solutions")&&method==="GET"){
      if(failure)throw Error("读取失败");
      return jobs;
    }
    if(path.endsWith("/solutions/preview")){
      if(previewError)throw Object.assign(Error("各景形状面不同"),{surface_sources:[
        {ids:[0],name:"相机椭球",kind:"ellipsoid"},{ids:[1,2],name:"tile.cub",kind:"radius_cube"}]});
      return {surface:{name:"椭球"},tracks:{check:0,tune:0},groups:[],warnings:[],shapes:[],reviewed:"verified"};
    }
    posted.push(path);throw Error("意外启动操作 "+path);
  };
  await ui.open();
  assert(cn("start").hidden&&cn("import-box").hidden&&cn("strategy").hidden);
  data.inputs=images;
  ui.useInputs(["a","b"]);await opening;
  assert(cn("start").disabled&&!cn("environment").hidden&&cn("plan").hidden);
  data.prefix="mock";
  ui.useInputs(["a","b"]);await opening;
  assert(!cn("start").disabled&&!cn("start").hidden&&!cn("plan").hidden&&!cn("strategy").open);
  cn("import-file").files=[{name:"点位.csv",size:20}];
  cn("setup").oninput({target:cn("import-file")});
  assert(cn("start").disabled&&cn("start").hidden&&cn("plan").hidden);
  assert(!cn("import").hidden&&!cn("import-clear").hidden);
  cn("setup").onsubmit({preventDefault:noop});await tick();
  cn("import-file").files=[];cn("setup").oninput({target:cn("import-file")});
  assert(!cn("start").disabled&&cn("import").hidden&&!cn("start").hidden);
  data.runs=[saved,run];
  const show=async()=>{ui.showVersion({run_id:"net",version:"new"});await opening;};
  await show();
  assert(cn("cancel").hidden&&!cn("watch").hidden);await cn("cancel").onclick();
  cn("watch").onclick();assert.equal(history.value,"active");assert(!cn("cancel").hidden);
  data.runs=[saved];await show();
  assert(!cn("adjust").hidden&&cn("pair-tools").hidden&&cn("save").hidden);
  let active;
  window.productionUI={useNetwork:async(ids,ref,valid)=>{
    assert.deepEqual(ids,["a","b"]);assert.deepEqual(ref,{run_id:"net",version:"new"});
    active=valid;assert(valid());return false;
  }};
  await cn("adjust").onclick();assert.match(cn("message").textContent,/已取消/);
  cn("pair").onclick();assert(!active());
  cn("point").querySelectorAll("button").find(b=>b.textContent==="标记剔除").onclick();
  assert(cn("adjust").hidden&&cn("bundle").hidden&&!cn("save").hidden&&!cn("reset").hidden);
  cn("reset").onclick();
  assert(!ui.unsaved()&&cn("save").hidden&&!cn("adjust").hidden&&cn("reset").hidden);
  network.pairs[0].kept=29;await show();assert(cn("adjust").hidden&&cn("note").textContent.includes("30"));
  network.pairs[0].kept=30;network.summary.ground={fit:{xyz:1}};await show();assert(cn("adjust").hidden);
  delete network.summary.ground;
  network.images.push(images[2]);await show();assert(cn("adjust").hidden);
  cn("pair").onclick();assert(!cn("adjust").hidden);
  const open=async()=>{cn("bundle").onclick();await tick();};
  const close=()=>{window.jointUI.close();j("dialog").onclose();};
  window.jointSupport={close:noop};
  failure=true;await open();
  assert(j("preview").disabled&&!j("read-again").hidden);
  failure=false;j("read-again").onclick();await tick();
  assert(!j("preview").disabled&&j("start").hidden);
  previewError=true;j("preview").onclick();await tick();
  assert(j("reference").open&&document.activeElement===j("surface")&&j("start").hidden);
  assert(!j("surface-note").hidden&&j("surface-note").children.some(row=>row.textContent.includes("第 2、3 景 · tile.cub")));
  assert.equal(j("surface").value,"");assert.match(j("surface").options[1].textContent,/相机椭球/);
  previewError=false;j("preview").onclick();await tick();
  assert(!j("start").hidden&&!j("start").disabled&&document.activeElement===j("review"));
  j("form").oninput();assert(j("start").disabled&&j("start").hidden);close();
  network.summary.components=[[0],[1,2]];j("mode").value="joint";
  await show();await open();
  assert(!j("by-group").hidden&&!j("by-group").disabled&&j("surface-note").hidden);
  assert.match(j("mode-note").textContent,/第 1 景/);
  j("by-group").onclick();
  assert.equal(j("mode").value,"components");
  assert(j("by-group").hidden&&j("start").hidden&&j("start").disabled);
  assert.equal(document.activeElement,j("mode"));close();
  network.summary.components=[[0,1,2]];await show();
  jobs=[{...job,version:"prior-version"}];await open();
  assert(j("preview").disabled&&j("start").hidden&&j("cancel").hidden);
  assert.match(j("hint").textContent,/prior-ve/);close();
  jobs=[job,old];await open();assert(!j("cancel").hidden);
  j("history").value="done";j("history").onchange();
  assert(j("cancel").hidden&&j("cancel").disabled);j("cancel").onclick();await tick();
  j("records").onclick();assert.equal(j("history").value,"pending");assert(!j("cancel").hidden);
  close();ui.close();assert.deepEqual(posted,[]);
}

