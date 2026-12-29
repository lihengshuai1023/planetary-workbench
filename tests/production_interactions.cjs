// Exercise the real production form with synthetic catalog and run responses only.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
class Element {
  constructor(tag="",text="") {
    this.tag=tag; this.textContent=text; this.value=""; this.checked=false; this.disabled=false;
    this.dataset={}; this.listeners={}; this.classList={toggle(){},add(){}};
    this.parentElement={nextElementSibling:{}}; this.validity={badInput:false,valid:true};
  }
  set textContent(value){this.text=value; this.children=[];}
  get valueAsNumber(){return this.value===""?NaN:Number(this.value);}
  get textContent(){return this.text+this.children.map(c=>c.textContent).join("");}
  setAttribute(name,value){this[name]=value;}
  removeAttribute(name){delete this[name];}
  dispatchEvent(event){this.fire(event.type);}
  focus(){this.focused=true;}
  scrollIntoView(){this.scrolled=true;}
  append(...children){this.children.push(...children);}
  prepend(...children){this.children.unshift(...children);}
  before(child){this.sibling=child;}
  querySelector(name){
    // These fixtures have no compatible height peer and no mounted version selector.
    if(name===".rv-spot-revisions select")return null;
    return $(this.tag+" "+name);
  }
  replaceChildren(...children){this.textContent=""; this.append(...children); if(this.tag==="select")this.value="";}
  addEventListener(event,fn){(this.listeners[event]??=[]).push(fn);}
  fire(event){return Promise.all(this.listeners[event].map(fn=>fn({target:this})));}
  click(){assert.ok(!this.disabled,"disabled "+this.textContent); return this.fire("click");}
  requestSubmit(){this.submitted=true;}
}
const elements=new Map();
function $(id){
  if(!elements.has(id))elements.set(id,new Element(id==="prod-runs"?"select":""));
  return elements.get(id);
}
const el=name=>$("prod-"+name);
const input=(name,value,event="input")=>{
  el(name)[typeof value==="boolean"?"checked":"value"]=value;
  return el(name).fire(event);
};
const mode=value=>input("mode",value,"change");
const selected=()=>el("chosen").children.map(row=>row.children[0].title);
const add=path=>el("available").children.find(item=>item.title===path).click();
const remove=i=>el("chosen").children[i].children.at(-1).click();
const swap=()=>el("chosen").children[1].children[1].click();
const a="/night/image.cub",b="/day/image.cub",c="/third/raw.img",dem="/ref/terrain.tif";
const files=[a,b,c,dem].map((path,i)=>({id:String(i),path,size:1234,mtime_ns:"1000000000000000001",selected:i<2}));
const statuses=[],starts=[];
let lastOptions,delayPlan,run,view,gridIssue,delayTiles,rejectStart;
let otherRuns=[];
async function api(url,method,body) {
  if(url.endsWith("/draft"))return {version:0,form:null};
  if(url.endsWith("/analysis/smart-plan"))return {};
  if(url.endsWith("/inputs"))return structuredClone(files);
  if(url.endsWith("/tiling")){
    assert.equal(method,"POST");
    assert.equal(body.mode,"stereo_dom");
    assert.equal(body.resolution_m,8);
    assert.ok(body.dem_resolution_m>0&&!body.tile_size);
    if(delayTiles)await delayTiles;
    return {revision:ctx.current.revision,source:"有效区分区",tile_size:512,edits:1,grids:[
      {kind:"image",resolution_m:body.resolution_m,rows:2,cols:3,max_length_m:4096},
      {kind:"dem",resolution_m:body.dem_resolution_m,rows:3,cols:4,max_length_m:3584}
    ]};
  }
  if(url.endsWith("/plan")){
    lastOptions=structuredClone(body);
    if(gridIssue)throw Object.assign(new Error("网格超限"),{grid_issue:gridIssue});
    const images=body.image_ids.map(id=>structuredClone(files.find(f=>f.id===id)));
    const snapshot={revision:ctx.current.revision,options:body,steps:[],grids:{},budget:{estimated_bytes:5000},
      images,environment:{prefix:"test",tools:{}},warnings:[]};
    if(delayPlan)await delayPlan;
    return {snapshot,hash:"checked",free_bytes:9999,blockers:[],runnable:true};
  }
  if(url.endsWith("/register"))return {errors:[],product_id:url.split("/").at(-2)};
  if(url.endsWith("/production")&&method==="POST"){
    if(rejectStart)await rejectStart();
    starts.push(structuredClone(body));
    run={id:"run",task_id:ctx.current.id,status:"running",count:1,completed:[],directory:"/results",
      revision:ctx.current.revision,current_revision:ctx.current.revision,activity:"",snapshot:{options:structuredClone(body.options),steps:[],images:[],warnings:[]}};
    return {id:run.id};
  }
  if(url.endsWith("/production"))return {items:run?[structuredClone(run),...otherRuns]:[]};
  if(url.endsWith("/run"))return structuredClone(run);
  throw Error(url);
}
const ctx=vm.createContext({$,node:(...args)=>new Element(...args),api,current:null,taskTicket:1,dirty:false,saving:false,Event,
  Option:class extends Element {constructor(title,value){super("option",title);this.value=value;}},
  selectionPending:false,catalogConditions:{extension:"img"},loadCatalog:async()=>ui.catalogChanged(),setTimeout:()=>1,clearTimeout(){},
  window:{workbenchView:{showResults(){view="results-panel";},show(id){view=id;}},
    pairBatchUI:{edit(){},results(){},networkLinks(){return [];}},trialsUI:{name:k=>k,reference:()=>false,values:()=>({}),onChange(){},restore(){},update(){},options(){},compare(){}},
    heightCheckUI:{close(){},action(){}},cameraChange:{close(){},actions(){}},terrainFusionUI:{actions(){}},domFusionUI:{actions(){}}},
  CustomEvent:class {constructor(type,{detail}){this.type=type;this.detail=detail;}},
  document:{dispatchEvent(event){assert.equal(event.type,"workbench-run");statuses.push(structuredClone(event.detail));}}});
vm.runInContext(fs.readFileSync("planetary_workbench/web/record-json.js","utf8"),ctx);
vm.runInContext(fs.readFileSync("planetary_workbench/web/production_progress.js","utf8"),ctx);
vm.runInContext(fs.readFileSync("planetary_workbench/web/production.js","utf8"),ctx);
const ui=ctx.window.productionUI;
async function open(id,revision=1){
  ctx.current={id,revision,region:{},reference_dem:{product_id:"3"}};
  ui.reset(ctx.current); await ui.load();
}

(async()=>{
  const existing=files.splice(0);
  await open("empty");el("prepare").onclick();
  assert.equal(view,"input-panel");assert.ok($("catalog-import").focused);
  files.push({...existing[0],path:"/demo.fits"});
  await open("unusable");el("prepare").onclick();
  assert.equal(view,"input-panel");assert.match(el("empty-note").textContent,/IMG.*CUB/);
  files[0]={...existing[0],availability:"missing"};
  await open("missing");el("prepare").onclick();assert.equal(view,"input-panel");
  files[0]={...existing[0],path:"/ortho.tif"};
  await open("mosaic");el("prepare").onclick();assert.equal(view,"production-panel");
  await testInputStages();
  files.splice(0,files.length,...existing);
  await open("moon");
  assert.deepEqual(selected(),[a,b]);
  assert.match(el("chosen").textContent,/night.*day/);
  await input("batch-size","");
  assert.match(el("batch-note").textContent,/默认每批 12 景/);
  await el("batch-size").fire("blur");
  assert.equal(el("batch-size").value,"12");
  el("batch-size").validity.badInput=true;
  await input("batch-size","");
  assert.match(el("batch-note").textContent,/每批请填/);
  await el("batch-size").fire("blur");
  assert.equal(el("batch-size").value,"");
  el("batch-size").validity.badInput=false;
  await input("batch-size","12");
  await add(c); await mode("dem");
  assert.deepEqual(selected(),[]);
  assert.match(el("hint").textContent,/3 幅/);
  await add(a); await add(b);
  assert.ok(el("available").children[0].disabled);
  await input("crop-mode","manual","change");
  const left="1,2,301,302",right="3,4,303,304";
  await input("left",left); await input("right",right); await input("cal",true);
  await swap();
  assert.deepEqual(selected(),[b,a]);
  assert.deepEqual([el("left").value,el("right").value],[right,left]);
  assert.ok(el("cal").checked);
  await remove(0); await add(c);
  assert.deepEqual([el("left").value,el("right").value],[left,""]);
  assert.ok(!el("cal").checked);
  await el("plan").click();
  assert.match(el("hint").textContent,/匹配窗口/);
  assert.ok(el("start").disabled);
  await remove(1); await add(b); await swap();
  await input("bundle",true); await input("cal",true); await input("res","8"); await input("filter","third");
  await el("plan").click();
  assert.deepEqual(lastOptions.image_ids,["1","0"]);
  assert.deepEqual(lastOptions.windows,[[3,4,303,304],[1,2,301,302]]);
  assert.ok(!el("start").disabled);
  files[2].selected=true;
  await ui.catalogChanged();
  assert.ok(!el("start").disabled,"unrelated catalog changes must preserve the plan");
  await open("moon",2); // saving reopens the task
  assert.ok(el("start").disabled);
  assert.deepEqual(selected(),[b,a]);
  await open("other");
  assert.equal(el("filter").value,"");
  assert.equal(el("mode").value,"calibrate");
  assert.ok(!el("bundle").checked);
  await open("moon",2);
  assert.equal(el("filter").value,"third");
  assert.equal(el("res").value,"8");
  assert.ok(el("bundle").checked&&!el("cal").checked,"恢复参数时须重新确认定标");
  await input("cal",true);
  assert.deepEqual([el("left").value,el("right").value],[right,left]);
  await el("plan").click();
  files[1].mtime_ns="1000000000000000002";
  await ui.catalogChanged();
  assert.ok(el("start").disabled&&!el("cal").checked);
  assert.match(el("hint").textContent,/输入.*重新检查/);
  assert.deepEqual([el("left").value,el("right").value],["",left]);
  await input("left",right);
  let resolve;
  delayPlan=new Promise(done=>resolve=done);
  const pending=el("plan").click();
  await swap();
  resolve(); await pending; delayPlan=null;
  assert.ok(el("start").disabled,"a stale plan cannot re-enable starting");
  await mode("ortho");
  assert.equal(el("res").value,"2","首次影像格距使用独立默认值");
  await input("res","7.5");
  await mode("stereo_dom");
  assert.equal(el("res").value,"7.5");
  assert.equal(el("dem-res").value,"8","双景 DEM 的手动值应进入立体 DOM 的 DEM 框");
  await input("dem-res","15");
  await mode("ortho");
  assert.equal(el("res").value,"7.5");
  assert.deepEqual(selected(),[a,b,c]);
  await el("plan").click();
  files[3].size++;
  await ui.catalogChanged();
  assert.ok(el("start").disabled,"reference DEM changed");
  await mode("dem"); await el("plan").click();
  assert.deepEqual(selected(),[a,b]);
  assert.equal(lastOptions.resolution_m,15,"检查方案采用独立的 DEM 格距");
  const occupied=Object.assign(new Error("占用"),{status:409,production_busy:true});
  rejectStart=async()=>{throw occupied;};
  await el("start").click();
  assert.ok(!el("queue").disabled&&!el("start").disabled&&!el("queue").hidden);
  assert.match(el("hint").textContent,/加入队列/);
  assert.doesNotMatch(el("hint").textContent,/本地输入/);
  let quoted;
  ctx.window.computeUI={add:(kind,body)=>{quoted=structuredClone({kind,body});}};
  el("queue").onclick();
  assert.deepEqual(quoted,{kind:"production",body:{options:lastOptions,hash:"checked"}});
  rejectStart=async()=>{assert.ok(el("start").disabled&&el("queue").disabled);await input("margin","384");throw occupied;};
  await el("start").click();
  assert.ok(el("start").disabled&&el("queue").disabled&&el("queue").hidden,"busy response cannot restore an edited plan");
  await el("plan").click();
  rejectStart=async()=>{throw Object.assign(new Error("版本已变化"),{status:409});};
  await el("start").click();
  assert.ok(el("queue").hidden&&el("start").disabled);
  assert.match(el("hint").textContent,/版本已变化/);
  rejectStart=async()=>{throw new Error("网络连接断开");};
  await el("plan").click();await el("start").click();
  assert.ok(el("queue").hidden&&el("start").disabled);
  assert.match(el("hint").textContent,/避免重复/);
  rejectStart=null;
  await el("plan").click();await el("start").click();
  assert.deepEqual(starts,[{options:lastOptions,hash:"checked"}]);
  assert.equal(view,"results-panel");
  run.active_step="stereo";
  run.snapshot.steps=[{id:"stereo",kind:"stereo",label:"立体匹配",index:null}];
  run.checkpoint={kind:"stereo",label:"密集匹配",completed:2,total:5,bytes:2000,reused:1};
  await ui.load();
  assert.equal(el("pause").textContent,"当前立体子阶段完成后暂停");
  assert.match(el("activity").textContent,/已保存 密集匹配 2\/5.*已复用 1/);
  assert.equal(el("progress").value,0.4);
  run.active_step="mosaic";
  run.snapshot.steps=[{id:"mosaic",kind:"mosaic",label:"正射镶嵌",index:null}];
  run.checkpoint={kind:"mosaic",label:"镶嵌分块",completed:3,total:4,bytes:4000,reused:0};
  await ui.load();
  assert.equal(el("pause").textContent,"当前分块完成后暂停");
  run.active_step=null;
  run.status="paused"; await ui.load();
  assert.match(el("activity").textContent,/已保存 镶嵌分块 3\/4/);
  assert.match(el("boundary").textContent,/从第 1 步.*正射镶嵌.*镶嵌分块/);
  run.checkpoint=null;
  run.snapshot.steps=[];
  run.status="succeeded";
  run.directory="/results/月面 复核/"+("2026-12-26_".repeat(20));
  run.completed=[{id:"dem",kind:"dem",result:{raster:{width:1,height:1,valid_pixels:1,area_pixels:1,coverage_percent:100}},
    files:[{role:"product",name:"DEM.tif",size:64}]}];
  await ui.load();
  assert.deepEqual(statuses,["running","paused","succeeded"].map(status=>({taskId:"moon",status})));
  const register=el("results").children[0].children[0].children.at(-1);
  await register.click();
  assert.match(el("message").textContent,/已加入本地输入.*设为参考地形.*绑定并保存/);
  assert.equal(register.dataset.locateInput,"dem");
  assert.equal(register.dataset.register,undefined);
  await register.click();
  assert.equal(view,"input-panel");
  assert.equal($("catalog-search").value,run.directory+"/dem/DEM.tif");
  assert.equal(Object.keys(ctx.catalogConditions).length,0);
  assert.ok($("catalog-search-form").submitted);
  assert.ok(el("register-network").hidden);
  run.snapshot.images=[{id:"left"},{id:"right"}];
  run.snapshot.steps=["camera-01","camera-02"].map((id,index)=>({id,index,kind:"camera"}));
  run.completed=run.snapshot.steps.map(step=>({...step,result:run.completed[0].result,
    files:[{name:step.id+".cub",role:"product",size:64,attrs:[1,2,64,1]}]})).reverse();
  const prepared=run.snapshot.steps.map(({id})=>({id,input_stage:"camera",source_run:run.id,source_step:id,
    path:run.directory+"/"+id+"/"+id+".cub",size:64,mtime_ns:"1"}));
  files.push(...prepared);
  $("workspace").dataset.view="results-panel";
  let transferred;
  ctx.window.controlUI={useInputs:ids=>{transferred=Array.from(ids);}};
  await ui.load();
  assert.ok(!el("register-network").hidden);
  ctx.dirty=true;
  await el("register-network").click();
  assert.match(el("message").textContent,/请保存/);
  assert.equal(transferred,undefined);
  ctx.dirty=false;
  const originalRequest=ctx.api,attempts=[];
  ctx.api=async(path,...args)=>{
    attempts.push(path);ctx.taskTicket++;
    return originalRequest(path,...args);
  };
  await el("register-network").click();
  assert.equal(attempts.length,1);
  assert.equal(transferred,undefined);
  ctx.api=originalRequest;
  await el("register-network").click();
  assert.deepEqual(transferred,["camera-01","camera-02"]);
  const oldRegion=ctx.current.region;
  ctx.current.region=null;
  ctx.api=async(path,...args)=>{
    assert.ok(!path.endsWith("/register")&&!path.endsWith("/analysis/smart-plan"),"已加入的相机无需重复登记或按区选片");
    return originalRequest(path,...args);
  };
  transferred=null;
  await el("register-network").click();
  assert.deepEqual(transferred,["camera-01","camera-02"],"无选区仍按原顺序带入相机");
  transferred=null;prepared[0].mtime_ns="2";
  await el("register-network").click();
  assert.equal(transferred,null);
  assert.match(el("message").textContent,/已变化/);
  ctx.current.region=oldRegion;ctx.api=originalRequest;files.splice(-2);
  run.invalid_steps={"camera-02":"影像已变化"};
  await ui.load();
  assert.ok(el("register-network").hidden);
  await testPreparedCameras();
  await testRegisterProducts();
  await testAutoRegistration();
  await testBatchProgress();
  await testSpiceRecovery();
  run=null;
  await open("network"); await mode("dem");
  const network={run_id:"a".repeat(32),version:"b".repeat(32)};
  await assert.rejects(ui.useNetwork(["0","2"],network),/CUB/);
  await assert.rejects(ui.useNetwork(["0","1"],{run_id:network.run_id}),/已.保存/);
  await ui.useNetwork(["0","1"],network);
  const note=el("crop").children.find(n=>n.id==="prod-network");
  assert.equal(view,"production-panel");
  assert.ok(!note.hidden&&el("bundle").checked&&el("bundle").disabled&&el("crop-mode").disabled);
  assert.equal(el("crop-mode").value,"full");
  await el("plan").click();
  assert.deepEqual(lastOptions.control_network,network);
  assert.ok(lastOptions.bundle&&!lastOptions.windows&&!lastOptions.auto_margin);
  await note.children[1].click();
  assert.ok(note.hidden&&!el("bundle").disabled&&!el("crop-mode").disabled&&el("start").disabled);
  assert.equal(el("crop-mode").value,"auto");
  await ui.useNetwork(["0","1"],network);
  await swap(); await el("plan").click();
  assert.ok(!lastOptions.control_network&&note.hidden);
  ctx.confirm=()=>false;
  assert.equal(await ui.useNetwork(["0","1"],network),false);
  assert.deepEqual(selected(),[b,a],"取消后保留已交换的顺序");
  ctx.confirm=()=>true;
  assert.equal(await ui.useNetwork(["0","1"],network),true);
  files[0].size++; await ui.catalogChanged();
  assert.ok(note.hidden&&!el("bundle").disabled);
  await ui.useNetwork(["0","1"],network);
  await open("different"); assert.ok(note.hidden);
  await open("network"); assert.ok(!note.hidden);
  await mode("camera"); assert.ok(note.hidden);
  files[2].selected=false;
  await testVersionTransfer(network);
  await open("limits");
  assert.ok(ui.imageScope(),"新方案默认按影像，无需先选研究区");
  await input("output-scope","task","change");
  const gridHelp=el("grid-help");
  const actions=()=>gridHelp.children.at(-1).children;
  for(const [stage,kind,target] of [["geometry","image","res"],["dem","dem","res"],["stereo_dom","dem","dem-res"]]){
    await mode(stage);
    await input("res",target==="dem-res"?"8":"2");
    await input("dem-res","2");
    gridIssue={kind,width:40062,height:27004,resolution_m:2,max_edge:32768,max_pixels:100000000,
      suggestion:{resolution_m:6.6,width:12140,height:8184}};
    await el("plan").click();
    assert.equal(el(target).value,"2");
    assert.equal(el(target)["aria-invalid"],"true");
    assert.ok(el("start").disabled&&!gridHelp.hidden&&gridHelp.scrolled);
    assert.ok(gridHelp.textContent.includes(kind==="dem"?"DEM 米/像元":"影像米/像元"));
    assert.match(gridHelp.textContent,/6\.6 米\/像元.*缩小研究区/);
    await actions()[0].click();
    assert.equal(el(target).value,"6.6");
    if(target==="dem-res")assert.equal(el("res").value,"8");
    assert.ok(gridHelp.hidden&&el("start").disabled&&el(target).focused);
    assert.match(el("hint").textContent,/重新检查方案/);
    assert.equal(starts.length,1,"filling a recommendation must not start processing");
    gridIssue=null;
    await el("plan").click();
    assert.ok(!el("start").disabled);
  }
  await input("output-scope","images","change");
  assert.equal(el("hint").textContent,"出图范围已更新，请重新检查方案。");
  assert.ok(el("start").disabled&&el("queue").disabled);
  await input("output-scope","task","change");
  gridIssue={kind:"dem",width:40062,height:27004,resolution_m:2,max_edge:32768,max_pixels:100000000,suggestion:null};
  await input("dem-res","2");
  await el("plan").click();
  assert.equal(actions().length,1);
  await actions()[0].click();
  assert.equal(view,"study-panel");
  gridIssue=null;
  await input("dem-res","7");
  assert.ok(gridHelp.hidden&&!el("dem-res")["aria-invalid"]);
  // 改格距后过期建议作废，预览不改变原方案，明确确认才传入生产参数。
  const [bar,tilePreview]=gridHelp.sibling.children;
  const suggest=bar.children[0];
  delayTiles=new Promise(done=>resolve=done);
  const staleTiles=suggest.click();
  await input("dem-res","9");
  resolve();await staleTiles;delayTiles=null;
  assert.equal(tilePreview.children.length,0);
  await input("dem-res","7");
  await suggest.click();
  assert.match(tilePreview.textContent,/不含手动合并和细分.*影像.*DEM.*应用 512/);
  assert.ok(!el("tiling").checked);
  await tilePreview.children.at(-1).children[0].click();
  assert.ok(el("tiling").checked&&el("start").disabled);
  await el("plan").click();
  assert.equal(lastOptions.tile_size,512);
  assert.equal(lastOptions.dem_resolution_m,7);
  await input("dem-res","6");
  assert.ok(!el("tiling").checked&&el("start").disabled);
  await input("tiling",true);
  const policy=bar.children[1];
  assert.equal(policy.value,"0");
  await el("plan").click();
  assert.equal(lastOptions.tile_size,512);
  assert.match(tilePreview.textContent,/本次方案已固定/);
  await input("dem-res","5");
  assert.ok(el("tiling").checked&&el("start").disabled);
  await el("plan").click();
  assert.equal(lastOptions.dem_resolution_m,5);
  assert.equal(lastOptions.tile_size,512);
  policy.value="1024";await policy.fire("change");
  await el("plan").click();
  assert.equal(lastOptions.tile_size,1024);
  assert.equal(starts.length,1);
  const subset={grid_key:"e".repeat(64),options:{mode:"grid",rows:2,cols:2},tile_ids:["R1C2"]};
  ctx.confirm=()=>false;
  ui.usePartition(subset);
  await el("plan").click();
  assert.equal(lastOptions.partition_scope,undefined);
  ctx.confirm=()=>true;
  ui.usePartition(subset);
  subset.tile_ids[0]="R1C1";
  await el("plan").click();
  assert.deepEqual(lastOptions.partition_scope.tile_ids,["R1C2"]);
  assert.equal(starts.length,1);
  const scopeBox=el("tiling-field").sibling;
  assert.match(scopeBox.textContent,/仅生产所选.*R1C2/);
  await scopeBox.children.at(-1).click();
  await el("plan").click();
  assert.equal(lastOptions.partition_scope,undefined);
  // 普通刷新保留处理页草稿。「去处理」和「载入目录勾选」才显式同步。
  await open("handoff");
  await swap();
  let accepted=false, confirmations=0;
  ctx.confirm=()=>{confirmations++;return accepted;};
  await $("catalog-process").click();
  assert.equal(view,"production-panel");
  assert.deepEqual(selected(),[b,a],"same pair keeps its order");
  assert.equal(confirmations,0);
  files[1].selected=false; files[2].selected=true;
  await ui.catalogChanged();assert.deepEqual(selected(),[b,a]);
  assert.match(el("source-info").textContent,/本地勾选与本次输入不同/,"相同数量但不同景也应提示");
  await $("catalog-process").click();
  assert.deepEqual(selected(),[b,a],"declining preserves the manual inputs");
  assert.equal(confirmations,1);
  accepted=true;
  await $("catalog-process").click();
  assert.deepEqual(selected(),[a,c]);
  assert.doesNotMatch(el("source-info").textContent,/本地勾选与本次输入不同/);
  assert.equal(confirmations,2);
  await swap();
  files[0].selected=false;files[2].selected=false;
  await el("sync").click();
  assert.deepEqual(selected(),[c,a]);
  assert.match(el("hint").textContent,/尚未勾选.*保留/);
  const many=Array.from({length:82},(_,i)=>({id:"more-"+i,path:"/extra/"+i+".IMG",size:40,selected:true}));
  files.push(...many);
  await $("catalog-process").click();
  assert.match(el("hint").textContent,/82 景.*最多 12 景.*保留/);
  assert.deepEqual(selected(),[c,a]);
  assert.ok(!el("pages").hidden);
  await el("next").click();await el("next").click();
  assert.ok(el("next").disabled);
  await add(many.at(-1).path);
  assert.deepEqual(selected(),[c,a,many.at(-1).path]);
  await input("filter","extra/2.");
  assert.ok(el("pages").hidden&&el("prev").disabled);
  await add(many[2].path);
  await input("filter","");
  assert.ok(el("prev").disabled);
  for(const file of files)file.selected=false;
  const known=["count","dem","reference","error","terrain_visibility","geometry","mosaic","ortho"];
  for(const kind of known)files.push({id:kind,path:"/"+kind+".tif",selected:true,workbench_product:kind});
  files.push({id:"external",path:"/user/dem.tiff",selected:true,workbench_product:null});
  files.push({id:"legacy-count",path:"/old/count.tif",selected:true,workbench_product:"",non_ortho:true});
  await mode("mosaic");
  assert.doesNotMatch(el("hint").textContent,/文件属性已变化/);
  await $("catalog-process").click();
  assert.deepEqual(selected(),["/mosaic.tif","/ortho.tif","/user/dem.tiff"]);
  assert.match(el("hint").textContent,/7 项不适用/);
  assert.match(el("page-count").textContent,/排除 8 个/);
  const app=fs.readFileSync("planetary_workbench/web/app.js","utf8");
  const folders=vm.runInContext("("+app.match(/^function catalogFolderHints[\s\S]+?^}/m)[0]+")",ctx);
  const names=["/tmp/import/A/layers/01/dem.tif","/tmp/import/B/layers/01/dem.tif",
    "/layers/01/dem.tif","/only.tif","/count.tif","/tmp/other/count.tif"];
  const hints=folders(names.map(path=>({path})));
  assert.equal(hints.get(names[0]),"…/A/layers/01");
  assert.equal(hints.get(names[1]),"…/B/layers/01");
  assert.equal(hints.get(names[2]),"/layers/01");
  assert.equal(hints.has(names[3]),false);
  assert.equal(hints.get(names[4]),"/");
  assert.equal(hints.get(names[5]),"…/other");
  const supports=vm.runInContext("("+app.match(/^function supportsCameraSampling[\s\S]+?^}/m)[0]+")",ctx);
  const shadow={instrument:"ShadowCam",target:"Moon"};
  assert.equal(supports({}),false);
  assert.equal(supports({...shadow}),false,"filename or sidecar alone is not a camera label");
  assert.equal(supports({label_metadata:{fields:shadow}}),true);
  assert.equal(supports({camera_diagnostic:{label_fields:shadow}}),true);
  assert.equal(supports({label_metadata:{fields:{...shadow,target:"Mars"}}}),false);
  assert.equal(supports({label_metadata:{fields:shadow},camera_diagnostic:{label_fields:{instrument:"NAC",target:"Moon"}}}),false);
  const renderDem=vm.runInContext("("+app.match(/^function renderReferenceDem[\s\S]+?^}/m)[0]+")",ctx);
  ctx.products=files.slice(0,2);ctx.referenceDemDraft=ctx.current.reference_dem;
  renderDem();
  assert.equal($("reference-dem-selected").textContent,dem,"filtering the catalog must not hide the bound DEM name");
  ctx.products=[];renderDem();
  assert.equal($("reference-dem-selected").textContent,dem);
  // 从本地输入打开同一 DEM 面板，预选点击的文件而非当前已绑定的文件。
  const ref=name=>$("dem-"+name), dialog=ref("dialog");
  dialog.showModal=()=>{dialog.open=true;};
  dialog.close=()=>{dialog.open=false;dialog.fire("close");};
  dialog.querySelectorAll=()=>[];
  ref("history").add=option=>ref("history").append(option);
  const item=(id,path,inside)=>({id,path,candidate:true,checked_at:"fixture",size:100,blockers:[],
    coverage:{status:inside?"boundary_samples_inside":"boundary_samples_outside",detail:inside?"覆盖":"超出参考 DEM"}});
  const original={...item("3",dem,true),bound:true},outside=item("bad","/outside.tif",false);
  const nextDem=item("new","/new.tif",true);
  const candidates=[original,outside];
  const priorOption=ctx.Option;
  Object.assign(ctx,{Option:Element,renderReferenceDem:renderDem,status(){},humanBytes:String,
    edited(){ctx.dirty=true;},loadCatalog:async()=>{},
    saveTask:async()=>{ctx.current.reference_dem=ctx.referenceDemDraft;ctx.dirty=false;return true;},
    api:async(url,method,body)=>{
      if(url.endsWith("/import")){
        assert.equal(body.path,nextDem.path);candidates.push(nextDem);return nextDem;
      }
      assert.ok(url.endsWith("/reference-dem"));return candidates;
    }});
  vm.runInContext(fs.readFileSync("planetary_workbench/web/reference.js","utf8"),ctx);
  await ctx.window.referenceDemUI.openLocal(outside);
  assert.ok(dialog.open&&ref("bind").disabled&&ref("confirm").hidden);
  assert.equal(ref("filename").textContent,"outside.tif");
  assert.equal(ctx.referenceDemDraft.product_id,"3");
  dialog.close();
  await ctx.window.referenceDemUI.openLocal({id:nextDem.id,path:nextDem.path});
  assert.ok(dialog.open&&ref("bind").disabled&&!ref("confirm").hidden);
  assert.equal(ref("filename").textContent,"new.tif");
  assert.equal(ctx.referenceDemDraft.product_id,"3");
  ref("accept").checked=true;ref("accept").onchange();
  assert.ok(!ref("bind").disabled);
  ref("bind").onclick();await new Promise(setImmediate);
  assert.ok(!dialog.open);
  assert.equal(ctx.current.reference_dem.product_id,nextDem.id);
  assert.equal($("reference-dem-selected").textContent,nextDem.path);
  ctx.Option=priorOption;
  await testReloadAndHistory();
  console.log("Production drafts, input changes, plan checks and result navigation passed");
})().catch(error=>{console.error(error);process.exitCode=1;});

async function testInputStages(){
  const data=(id,input_stage,source_run="",selected=false)=>({
    id,path:"/"+id+".cub",size:1234,mtime_ns:"1000000000000000001",input_stage,source_run,selected
  });
  const original=data("original","raw","",true),prior=data("prev","calibrated","old",true);
  const batch=Array.from({length:41},(_,i)=>data("done-"+i,"calibrated","new",i===40));
  const bad={...data("changed","calibrated","new"),availability:"changed"};
  const saved=ctx.confirm,originalApi=ctx.api;
  files.splice(0,files.length,original,prior,...batch,bad,data("unknown","unknown"));
  await open("stages");await mode("camera");
  const choose=(key)=>input("input-stage",key,"change"),source=(id)=>input("input-run",id,"change");
  const initial=selected();
  await choose("calibrated");
  assert.equal(el("input-run").hidden,false);
  assert.match(el("match-note").textContent,/2 次运行/);
  await source("new");
  assert.match(el("only").textContent,/41 景/);
  assert.match(el("all").textContent,/40 景/);
  assert.deepEqual(selected(),initial);
  ctx.confirm=()=>false;el("only").onclick();assert.deepEqual(selected(),initial);
  ctx.confirm=()=>true;el("only").onclick();
  assert.deepEqual(selected(),[batch[40].path,...batch.slice(0,40).map(i=>i.path)]);
  assert.equal(files.filter(i=>i.selected).length,3);
  await input("filter","done-12");
  el("only").onclick();assert.deepEqual(selected(),[batch[12].path]);
  let dialog;
  ctx.window.imagePicker={inputs(o){dialog=o;}};
  el("conditions").onclick();
  assert.equal(dialog.items.length,41);
  assert.ok(dialog.items.every(i=>i.source_run==="new"));
  await choose("raw");assert.equal(dialog.valid(),false);
  delete ctx.window.imagePicker;
  await input("filter","");el("all").onclick();
  assert.deepEqual(selected(),[batch[12].path,original.path]);
  el("only").onclick();assert.deepEqual(selected(),[original.path]);
  await choose("calibrated");await source("old");files.splice(1,1);
  await ui.catalogChanged();
  assert.equal(el("input-run").value,"old");
  assert.ok(el("only").disabled&&el("all").disabled);
  await mode("dem");await choose("calibrated");el("only").onclick();
  assert.deepEqual(selected(),[original.path]);assert.match(el("hint").textContent,/最多 2 景/);

  // 顺序按快照而非文件名或完成次序。先登记过的项、停止、失败、重试和版本变更。
  const directory="/results",steps=["calibrate-01","cdr-02"].map((id,index)=>({
    id,index,label:id,kind:index?"cdr":"calibrate",result:{raster:{width:2,height:2,valid_pixels:4}},tools:[],
    files:[{role:"product",name:id+".cub",size:1234,attrs:[0,1,1234,original.mtime_ns]}]
  }));
  const outputs=steps.map(s=>({...data(s.id,"calibrated","run"),source_step:s.id,
    path:directory+"/"+s.id+"/"+s.files[0].name}));
  files.splice(0,files.length,original,outputs[1]);
  run={id:"run",task_id:"stages-next",revision:1,current_revision:1,status:"succeeded",
    attempt:1,count:2,directory,hash:"hash",completed:[...steps].reverse(),registered_steps:[steps[1].id],
    snapshot:{steps,images:[{},{}],warnings:[],options:{mode:"calibrate",batch_size:2}}};
  const actions=[],launches=starts.length;
  let fail=true;
  ctx.api=async(path,...args)=>{
    if(!path.endsWith("/register"))return originalApi(path,...args);
    actions.push(path.split("/").at(-2));
    if(fail)return {errors:["试验文件已变化"]};
    files.push(outputs[0]);run.registered_steps.push(steps[0].id);
    await el("register-stop").click();
    return {product_id:steps[0].id,errors:[]};
  };
  $("workspace").dataset.view="results-panel";await open("stages-next");
  const proceed=el("register-next");
  assert.ok(!proceed.hidden);assert.match(proceed.textContent,/加入并转到相机初始化/);
  ctx.confirm=()=>false;await proceed.click();assert.deepEqual(actions,[]);
  ctx.confirm=()=>true;await proceed.click();
  assert.match(el("register-reasons").textContent,/试验文件已变化/);
  assert.deepEqual(selected(),[original.path]);
  fail=false;await proceed.click();
  assert.match(el("register-note").textContent,/已停止/);
  assert.deepEqual(selected(),[original.path]);
  outputs[0].mtime_ns="1000000000000000002";await proceed.click();
  assert.match(el("register-note").textContent,/未带入/);
  assert.deepEqual(selected(),[original.path]);
  outputs[0].mtime_ns=original.mtime_ns;await proceed.click();
  assert.deepEqual(actions,[steps[0].id,steps[0].id]);
  assert.deepEqual(selected(),outputs.map(i=>i.path));
  assert.equal(el("mode").value,"camera");
  assert.equal(el("input-stage").value,"calibrated");
  assert.equal(el("input-run").value,"run");
  assert.equal(el("batch-size").value,"2");
  assert.ok(!el("web").checked&&!el("cal").checked);
  assert.equal(view,"production-panel");assert.equal(starts.length,launches);
  assert.deepEqual(files.filter(i=>i.selected),[original]);
  run.invalid_steps={[steps[0].id]:"已变化"};await ui.load();
  assert.ok(el("registration").hidden||proceed.hidden);
  // A late registration receipt must not replace a draft in another task.
  run.invalid_steps={};run.registered_steps=[steps[1].id];
  files.splice(files.indexOf(outputs[0]),1);
  run.task_id="fresh-batch";await open(run.task_id);
  let release;
  ctx.api=async(path,...args)=>{
    if(!path.endsWith("/register"))return originalApi(path,...args);
    await new Promise(resolve=>{release=resolve;});
    return {product_id:steps[0].id,errors:[]};
  };
  const pending=proceed.click(),priorRun=run;
  run=null;await open("unrelated");
  release();await pending;
  assert.deepEqual(selected(),[original.path]);
  assert.equal(el("mode").value,"calibrate");
  assert.equal(el("input-stage").value,"");
  // A normal mixed registration should transition directly without a second click.
  run=priorRun;
  ctx.api=async(path,...args)=>{
    if(!path.endsWith("/register"))return originalApi(path,...args);
    assert.ok(path.endsWith("/"+steps[0].id+"/register"));
    files.push(outputs[0]);run.registered_steps.push(steps[0].id);
    return {product_id:steps[0].id,errors:[]};
  };
  await open(run.task_id);await proceed.click();
  assert.deepEqual(selected(),outputs.map(i=>i.path));
  assert.equal(el("mode").value,"camera");
  assert.equal(starts.length,launches);
  ctx.confirm=saved;ctx.api=originalApi;run=null;statuses.length=0;
}

async function testVersionTransfer(network){
  const trial=ctx.window.trialsUI,previous={...trial};
  let accept,restored;
  Object.assign(trial,{
    restore(saved){el("trial").checked=!!saved?.trial;restored=saved;},
    canTryBundle(o){return !o.bundle&&!o.camera_solution;},
    compare(record,_busy,action){if(record?.id==="run")accept=(...args)=>action(record,...args);}
  });
  const inputIds=["0","1"],base=ctx.api;
  let release;
  const pause=()=>{ctx.api=async(path,...args)=>{
    if(path.endsWith("/inputs"))await new Promise(ready=>{release=ready;});
    return base(path,...args);
  };};
  await open("transfer");await mode("dem");
  assert.equal(el("zone").value,"center");
  assert.equal(el("size-m").value,"256");
  await input("crop-mode","manual","change");
  await input("left","5,6,321,300");
  el("trial").checked=true;
  const prompts=[];ctx.confirm=msg=>{prompts.push(msg);return true;};
  await ui.useNetwork(inputIds,network,()=>true);
  assert.match(prompts[0],/全幅.*关闭试匹配/);
  assert.ok(el("adjust").hidden&&!el("trial").checked);
  const binding=el("crop").children.find(n=>n.id==="prod-network");
  assert.match(binding.textContent,/版本 bbbbbbbb.*不能试匹配/);
  await binding.children[1].click();
  assert.ok(el("trial").checked&&!el("adjust").hidden);
  assert.equal(el("crop-mode").value,"manual");
  assert.equal(el("left").value,"5,6,321,300");
  pause();
  let active=true;
  let late=ui.useNetwork(inputIds,network,()=>active);
  active=false;release();await assert.rejects(late,/未带入/);
  assert.ok(binding.hidden);
  late=ui.useNetwork(inputIds,network,()=>true);
  await input("res","11");release();await assert.rejects(late,/未带入/);
  assert.equal(el("res").value,"11");
  late=ui.useSolution(inputIds,"dem",{id:"old"},[],null,null,()=>true);
  $("workspace").dataset.view="input-panel";release();
  await assert.rejects(late,/未载入/);
  assert.equal(ui.pairSources().binding,"");
  ctx.api=base;ctx.confirm=()=>false;
  assert.equal(await ui.useSolution(inputIds,"dem",{id:"old"},[],null,null,()=>true),false);
  assert.equal(ui.pairSources().binding,"");
  run={id:"run",task_id:"transfer",revision:1,current_revision:1,status:"succeeded",
    title:"试验",activity:"",count:0,completed:[],invalid_steps:{},snapshot:{images:structuredClone(files.slice(0,2)),steps:[],warnings:[],
      options:{mode:"stereo_dom",image_ids:inputIds,matching:"asp_bm",bundle:false,auto_margin:384,
        resolution_m:2,dem_resolution_m:4,trial:{zone:"center",methods:["asp_bm","asp_mgm"],width_m:288}}}};
  await ui.showRun("run");
  await accept("asp_mgm","formal");
  assert.equal(el("mode").value,"dem","不同草稿取消后不能改目标");
  ctx.confirm=()=>true;pause();
  late=accept("asp_mgm","formal");
  await input("res","12");release();await assert.rejects(late,/未带入/);
  assert.equal(el("res").value,"12");
  assert.equal(el("mode").value,"dem");
  late=accept("asp_mgm","formal");
  el("runs").value="changed";release();await assert.rejects(late,/未带入/);
  assert.equal(el("left").value,"5,6,321,300");
  el("runs").value="run";ctx.api=base;
  await accept("asp_mgm","formal");
  assert.equal(el("mode").value,"stereo_dom");
  assert.equal(el("matching").value,"asp_mgm");
  assert.equal(el("size-m").value,288);
  assert.ok(el("start").disabled&&el("queue").disabled&&!el("trial").checked);
  assert.match(el("hint").textContent,/正式生产参数.*完整研究区/);
  assert.deepEqual(selected(),[a,b]);
  assert.equal(starts.length,1);
  ctx.confirm=msg=>{assert.match(msg,/勾选双景相对平差.*不会启动计算/);return false;};
  await accept("asp_bm","adjust");
  assert.ok(!el("trial").checked&&!el("bundle").checked);
  ctx.confirm=()=>true;
  await accept("asp_bm","adjust");
  assert.ok(el("start").disabled&&el("queue").disabled&&el("trial").checked&&el("bundle").checked);
  assert.deepEqual([...restored.methods],["asp_bm","asp_mgm"]);
  assert.equal(el("size-m").value,288);
  assert.equal(el("zone").value,"center");
  assert.equal(el("margin").value,384);
  assert.equal(Number(el("res").value),2);
  assert.equal(Number(el("dem-res").value),4);
  assert.equal(el("cal").checked,false);
  assert.equal(el("spice").checked,false);
  assert.match(el("hint").textContent,/已保留试验位置和方法.*平差/);
  assert.doesNotMatch(el("hint").textContent,/查询授权/);
  assert.equal(starts.length,1);
  await accept("asp_mgm","formal");
  assert.ok(!el("trial").checked&&!el("bundle").checked);
  run.snapshot.options.camera_solution={id:"solution"};
  await ui.showRun("run");
  await assert.rejects(accept("asp_bm","adjust"),/不支持/);
  Object.assign(trial,previous);run=null;
}

async function testSpiceRecovery(){
  const previous=ctx.confirm,path=files[0].path;
  ctx.confirm=()=>true;
  files[0].path="/cal/M103570195SE-calibrated.cub";
  const camera={kind:"camera",tools:["spiceinit","campt"],id:"camera-01",index:0,label:"相机初始化"};
  const image={...files[0],product_id:"M103570195SE",attached_camera:false};
  run={id:"run",task_id:"spice",status:"failed",count:1,completed:[],active_step:camera.id,
    revision:1,current_revision:1,attempt:1,error:"spiceinit **ERROR** No Camera Kernels found for the image",
    snapshot:{images:[image],steps:[camera],warnings:[],options:{mode:"camera",image_ids:[image.id],confirm_calibrated:true}}};
  const calls=[];
  ctx.window.dataCenter={openRunKernels:(run,online)=>calls.push([run.id,online])};
  await open("spice");
  const panel=el("spice-assist");
  assert.ok(!panel.hidden);assert.match(panel.textContent,/M103570195SE.*本地未匹配/);
  const [local,lookup,web]=panel.children.at(-1).children;
  await local.click();await lookup.click();
  assert.deepEqual(calls,[["run",false],["run",true]]);
  await web.click();
  assert.equal(view,"production-panel");
  assert.equal(el("mode").value,"camera");
  assert.deepEqual(selected(),[image.path]);
  assert.ok(el("spice-field").hidden&&!el("web-field").hidden&&el("web").checked&&el("cal").checked);
  assert.equal(starts.length,1,"changing WEB must not launch a job");
  await el("plan").click();
  assert.equal(lastOptions.spice_web,true);assert(!lastOptions.nac_spice);
  await input("web",false);assert(el("start").disabled);
  await el("plan").click();assert.equal(lastOptions.spice_web,undefined);
  await add(c);await input("spice",true);await input("web",true);
  assert(el("spice").disabled&&!el("spice").checked);
  await remove(1);assert(!el("web").checked);
  await ui.restoreCamera(run);
  assert(!el("web").checked);
  const original=files[0].mtime_ns;
  files[0].mtime_ns="1000000000000000002";
  await assert.rejects(ui.restoreCamera(run,true),/影像.*变化/);
  assert(!el("web").checked);
  files[0].mtime_ns=original;files[0].path=path;
  run.error="campt returned an invalid sample";await ui.showRun(run.id);
  assert.ok(panel.hidden);
  ctx.confirm=previous;delete ctx.window.dataCenter;
}

async function testPreparedCameras(){
  const saved=run,request=ctx.api,control=ctx.window.controlUI;
  const images=["a","b","c"].map(id=>({id})),calls=[],posts=[];
  const steps=images.map(({id},index)=>({id:"cam-"+id,label:id,kind:"camera",index}));
  const completed=steps.map(s=>({...s,result:{raster:{width:1,height:1,valid_pixels:1,area_pixels:1}},
    files:[{name:s.id+".cub",role:"product",size:1234,attrs:[1,2,1234,1]}]})).reverse();
  const recipe={pairs:[{left:"c",right:"a",method:"asp_mgm"},
    {left:"b",right:"a",backup_for:0,backup_below:80}],backup_limits:{min_direct:60}};
  const fresh=steps.map(({id})=>({id,input_stage:"camera",source_run:saved.id,source_step:id,
    path:saved.directory+"/"+id+"/"+id+".cub",size:1234,mtime_ns:"1"}));
  files.push(...fresh);
  run={...saved,completed,count:3,registered_steps:["cam-b"],invalid_steps:{},
    snapshot:{...saved.snapshot,steps,images,options:{mode:"camera",camera_pairs:recipe}}};
  ctx.api=async(path,...args)=>{
    if(path.endsWith("/register"))posts.push(path.split("/").at(-2));
    assert.ok(!path.endsWith("/analysis/smart-plan"));
    return request(path,...args);
  };
  ctx.window.controlUI={useInputs:(...args)=>calls.push(structuredClone(args))};
  try{
    const button=el("register-network");
    await ui.load();
    assert.match(button.textContent,/按原组合.*2 对/);
    await button.click();
    assert.deepEqual(posts,["cam-c","cam-a"]);
    assert.equal(calls.length,1,el("message").textContent);
    const [ids,links,ground,received]=calls[0];
    assert.deepEqual(ids,["cam-a","cam-b","cam-c"]);
    assert.deepEqual(links,["3-1","2-1"]);
    assert.equal(ground,null);
    assert.deepEqual(received.pairs,[{left:"cam-c",right:"cam-a",method:"asp_mgm"},
      {left:"cam-b",right:"cam-a",backup_for:0,backup_below:80}]);
    assert.deepEqual(received.backup_limits,recipe.backup_limits);
    fresh[1].mtime_ns="2";
    await button.click();
    assert.equal(calls.length,1);
    assert.match(el("message").textContent,/已变化/);
  }finally{
    run=saved;ctx.api=request;ctx.window.controlUI=control;files.splice(-3);
  }
}
async function testRegisterProducts(){
  const saved=run,request=ctx.api,load=ctx.loadCatalog;
  const item=(id,kind="calibrate",result={})=>({id,kind,label:id,
    result:{raster:{width:1,height:1,valid_pixels:1,area_pixels:1},...result},
    files:[{name:id+".cub",role:"product",size:12}]});
  const completed=[item("before"),item("first"),item("second"),item("third"),item("last","ortho"),
    item("zero","ortho",{raster:{valid_pixels:0}}),item("bad"),item("reference","reference"),
    item("base","camera",{camera_method:"asp_translation",translation_m:[0,0,0]}),
    item("candidate","dem",{candidate:true})];
  run={...saved,completed,count:completed.length,registered_steps:["before"],invalid_steps:{bad:"文件已变化"},
    snapshot:{...saved.snapshot,steps:completed,images:[],options:{mode:"ortho"}}};
  const calls=[],submit=el("register-batch"),stop=el("register-stop");
  const action=id=>el("results").children.find(c=>c.id==="prod-result-"+id).children[0].children.at(-1);
  let loads=0,release,fail=true,hold=true;
  ctx.loadCatalog=async()=>{loads++;};
  ctx.api=async(path,...args)=>{
    if(!path.endsWith("/register"))return request(path,...args);
    assert.equal(args[1]?.handoff,true,"批量操作不得恢复主动移除的成果");
    const id=path.split("/").at(-2);
    calls.push(id);
    const owner=run;
    if(hold)await new Promise(resolve=>{release=resolve;});
    if(fail&&id==="second")return {errors:["校验失败"]};
    owner.registered_steps.push(id);
    if(id==="last")throw Error("登记完成后回执丢失");
    return {product_id:id,errors:[]};
  };
  await ui.showRun(run.id);
  assert.equal(el("registration").hidden,false);
  assert.match(el("register-count").textContent,/1 \/ 5/);
  assert.match(action("base").textContent,/未改正/);
  assert.equal(action("zero").dataset.register,undefined);
  await input("register-kind","calibrate","change");
  assert.match(submit.textContent,/3 项/);
  const first=submit.click();
  assert.deepEqual(calls,["first"]);
  assert.ok(action("second").disabled&&submit.disabled&&el("register-network").disabled&&!stop.hidden);
  await submit.fire("click");
  await ui.showRun(run.id); // A poll returns a fresh object while the POST is in flight.
  assert.ok(action("second").disabled&&!stop.hidden);
  await stop.click();release();await first;
  assert.deepEqual(calls,["first"]);
  assert.equal(loads,1);
  assert.match(el("register-note").textContent,/已停止/);
  assert.match(submit.textContent,/2 项/);
  hold=false;
  await submit.click();
  assert.deepEqual(calls,["first","second","third"]);
  assert.equal(action("third").dataset.locateInput,"third");
  assert.equal(action("second").dataset.register,"second");
  assert.match(el("register-reasons").textContent,/second.cub.*校验失败/);
  assert.match(submit.textContent,/重试未加入项.*1 项/);
  assert.equal(loads,2);
  fail=false;
  await submit.click();
  assert.ok(submit.hidden&&el("register-errors").hidden);
  await input("register-kind","","change");
  await submit.click();
  assert.deepEqual(calls,["first","second","third","second","last"]);
  assert.equal(loads,4);
  assert.ok(submit.hidden&&el("register-errors").hidden);
  assert.equal(action("last").dataset.locateInput,"last");
  assert.ok(!el("register-view").hidden);
  await el("register-view").click();
  assert.equal(view,"input-panel");
  assert.equal($("catalog-search").value,run.directory+"/");
  $("workspace").dataset.view="results-panel";
  // A new task may even have the same run/step IDs. Ignore the old response.
  run.registered_steps=[];
  await ui.showRun(run.id);
  hold=true;
  const pending=submit.click();
  run={...run,task_id:"other",registered_steps:[]};
  await open("other");
  release();await pending;
  assert.equal(loads,4);
  assert.equal(calls.length,6);
  assert.equal(action("before").dataset.register,"before");
  assert.ok(!submit.disabled&&!submit.hidden);
  assert.match(el("register-count").textContent,/0 \/ 5/);
  ctx.api=request;ctx.loadCatalog=load;run=saved;
}

async function testAutoRegistration(){
  const saved=run,previous={api:ctx.api,loadCatalog:ctx.loadCatalog,setTimeout:ctx.setTimeout,clearTimeout:ctx.clearTimeout};
  const timers=new Set(),sync=new Set(),posts=[],catalog=[],tick=()=>new Promise(setImmediate);
  ctx.setTimeout=(fn,ms)=>{if(ms===1800||ms===4000)timers.add(fn);if(ms===600)sync.add(fn);return fn;};
  ctx.clearTimeout=fn=>{timers.delete(fn);sync.delete(fn);};
  const poll=async(pending=timers)=>{
    assert.equal(pending.size,1);
    const [fn]=pending;pending.delete(fn);await fn();await tick();
  };
  const steps=["camera-01","camera-02","camera-03"].map((id,index)=>({id,index,kind:"camera",label:id}));
  const record=step=>({...step,files:[{role:"product",name:step.id+".cub",size:1234}],
    result:{raster:{width:1,height:1,valid_pixels:1,area_pixels:1}}});
  const active={active:true,status:"waiting",receipt:"one",processed:0,added:0,failed:0,message:"等待保存",errors:[]};
  run={id:"run",task_id:"auto",revision:1,current_revision:1,hash:"a".repeat(64),attempt:2,
    status:"running",count:3,completed:[],registered_steps:[],invalid_steps:{},directory:"/results",
    snapshot:{steps,images:[{},{},{}],options:{mode:"camera"},warnings:[]}};
  const single={...run,id:"older",status:"succeeded",count:1,registered_steps:[],completed:[record(steps[0])],
    snapshot:{...run.snapshot,images:[{}],steps:[steps[0]]}};
  otherRuns=[single];
  let release,hold=false;
  ctx.loadCatalog=async()=>{catalog.push(ctx.current.id);};
  ctx.api=async(path,method,body)=>{
    if(method==="POST"){
      posts.push([path,structuredClone(body)]);
      if(!path.endsWith("/auto-register"))throw Error("自动登记不得发送实算、逐项登记或更改勾选请求");
      const target=path.endsWith("/older/auto-register")?single:run;
      if(hold)await new Promise(done=>{release=done;});
      target.auto_register=body.enabled?{...active,receipt:body.prior?"two":"one"}:
        {...target.auto_register,active:false,status:"cancelled",message:"已停止自动登记"};
      return structuredClone(target.auto_register);
    }
    if(path.endsWith("/older"))return structuredClone(run.id==="older"?run:single);
    return previous.api(path,method,body);
  };
  const toggle=el("auto-register"),change=async enabled=>{await input("auto-register",enabled,"change");await tick();};
  const action=()=>el("results").children[0].children[0].children.at(-1);
  await open("auto");await swap();
  const manual=selected(),marked=ui.pairSources().selected;
  assert.deepEqual(manual.slice(0,2),[b,a]);
  assert.equal(el("auto-registration").hidden,false,"第一景尚未保存也能开启");
  assert.ok(!toggle.disabled&&!toggle.checked);
  run.completed.push(record(steps[0]));await poll();
  await change(true);
  assert.deepEqual(posts[0],["tasks/auto/production/run/auto-register",{enabled:true,hash:run.hash,attempt:2,prior:null}]);
  assert.ok(toggle.checked&&action().disabled);
  assert.ok(!el("pause").disabled&&!el("cancel").disabled,"登记中仍可暂停或取消实算");
  await change(false);
  assert.ok(!toggle.checked&&!action().disabled);
  await change(true);
  assert.deepEqual(posts.slice(1).map(([,p])=>[p.enabled,p.prior]),[[false,"one"],[true,"one"]]);
  const first=action(),output={id:"camera-ready",path:"/results/camera-01/camera-01.cub",size:1234,selected:false,
    mtime_ns:"1",input_stage:"camera",source_run:run.id,source_step:steps[0].id};
  files.push(output);
  run.registered_steps.push(steps[0].id);
  Object.assign(run.auto_register,{added:1,processed:1});
  ctx.selectionPending=true;
  await poll();await poll();
  assert.equal(catalog.length,0,"勾选请求未完成时不借自动登记刷新目录");
  ctx.selectionPending=false;
  await poll(sync);await poll();
  assert.deepEqual(catalog,["auto"],"首次补登后只刷新一次目录");
  assert.equal(ui.inputPath(output.id),output.path);
  assert.deepEqual(selected(),manual);
  assert.equal(ui.pairSources().selected,marked);
  assert.equal(first.dataset.locateInput,steps[0].id);
  assert.ok(!first.disabled);
  // Compute has finished. The separate registration job still needs to report its last item.
  run.completed.push(...steps.slice(1).map(record));
  run.status="succeeded";run.auto_register.status="registering";
  await poll();
  assert.ok(toggle.checked&&el("register-next").disabled&&el("register-batch").disabled);
  await ui.showRun(single.id);
  assert.ok(!el("auto-registration").hidden&&!toggle.checked&&!toggle.disabled);
  await poll();
  assert.equal(el("runs").value,single.id);
  const second={...output,id:"camera-ready-2",source_step:steps[1].id,path:"/results/camera-02/camera-02.cub"};
  files.push(second);
  run.registered_steps.push(steps[1].id);
  Object.assign(run.auto_register,{active:false,status:"done",added:2,processed:3,failed:1,message:"一项登记失败",
    errors:[{step:steps[2].id,error:"摘要未通过"}]});
  await poll();
  assert.equal(timers.size+sync.size,0);
  assert.equal(el("runs").value,single.id);
  assert.equal(ui.inputPath(second.id),second.path,"查看另一条历史时仍需同步后台登记的最后一项");
  assert.deepEqual(selected(),manual);
  await ui.showRun(run.id);
  assert.match(el("state").textContent,/运行完成/);
  assert.equal(el("error").textContent,"");
  assert.ok(!toggle.checked&&!action().disabled&&!el("auto-errors").hidden);
  assert.match(el("auto-reasons").textContent,/摘要未通过/);
  assert.ok(!el("register-batch").disabled);
  assert.deepEqual(catalog,["auto","auto"]);
  assert.equal(posts.length,3);
  const terminal=run.auto_register;
  run.auto_register={...terminal,status:"cancelled",failed:0,errors:[],message:"已关闭"};
  await ui.showRun(run.id);
  assert.ok(el("auto-registration").hidden&&!el("register-batch").hidden&&!el("register-batch").disabled,
    "已主动关闭的成功运行只保留按需加入，不再重复询问");
  assert.equal(posts.length,3);
  run.removed_steps=[steps[2].id];
  await ui.showRun(run.id);
  assert.ok(el("register-batch").hidden&&el("register-next").hidden&&el("register-network").hidden);
  assert.ok(el("auto-registration").hidden&&!el("register-find").hidden);
  assert.match(el("register-count").textContent,/2 \/ 3/);
  assert.equal(action().textContent,"恢复到本地输入");
  assert.equal(posts.length,3);
  run.removed_steps=[];
  run.registered_steps.push(steps[2].id);
  await ui.showRun(run.id);
  assert.ok(el("register-find").hidden&&!el("register-network").hidden);
  assert.equal(el("register-network").textContent,"转到控制网");
  run.registered_steps.pop();
  run.auto_register=terminal;
  // A delayed acknowledgement for another task with the same IDs cannot enable this run.
  hold=true;
  await ui.showRun(single.id);
  const pending=change(true);await tick();
  assert.equal(posts.at(-1)[0],"tasks/auto/production/older/auto-register");
  run={...single,task_id:"new-auto"};
  otherRuns=[];
  await open("new-auto");
  release();await pending;
  assert.ok(!el("detail").hidden&&!toggle.checked&&!toggle.disabled);
  run.snapshot={...run.snapshot,options:{mode:"dem",trial:{}}};
  await ui.showRun(run.id);
  assert.equal(el("auto-registration").hidden,true,"试匹配产生的中间步骤不提供自动登记");
  assert.equal(timers.size,0);
  assert.deepEqual(catalog,["auto","auto"]);
  files.splice(-2);run=saved;Object.assign(ctx,previous);
}

async function testBatchProgress(){
  // Mirror the order of a batched run using metadata only. No commands or files.
  const images=Array.from({length:35},(_,i)=>({product_id:"M"+(100+i)+"SE"}));
  const steps=[{id:"reference",label:"参考地形",kind:"reference",index:null}];
  for (let i=0;i<35;i+=12)for(const kind of ["camera","ortho"])
    images.forEach((image,index)=>{
      if(index<i||index>=i+12)return;
      const batch=1+Math.floor(i/12);
      const label="第 "+batch+"/3 批 · "+(index+1)+" · "+(kind==="camera"?"相机初始化与网格检查":"地形正射投影")+" · "+image.product_id;
      steps.push({kind,index,batch,id:kind+"-"+(index+1),label});
    });
  const record=step=>({...step,result:{},files:[{role:"product",name:step.id+".tif",size:64}]});
  Object.assign(run,{id:"run",task_id:"batch",count:steps.length,completed:steps.slice(0,37).map(record),status:"running",invalid_steps:{},
    active_step:"ortho-13",projection_steps:["ortho-13","ortho-14"],
    activity:"并行投影 · "+steps.slice(37,39).map(s=>s.label+" · mapproject_single").join(" ｜ "),
    snapshot:{...run.snapshot,options:{mode:"ortho"},steps,images}});
  await open("batch",run.revision);
  assert.match(el("boundary").textContent,/并行处理 2 景.*第 13 景.*M112SE.*第 14 景.*M113SE/);
  assert.match(el("stage-totals").textContent,/相机检查 24\/35 景.*地形正射 12\/35 景/);
  assert.match(el("activity").textContent,/第 13 景 · mapproject_single.*第 14 景 · mapproject_single/);
  assert.equal(el("step-index").open,false);
  el("step-index").open=true;
  await input("step-query","m112");
  assert.equal(el("timeline").children.length,2);
  await input("step-filter","current","change");
  assert.equal(el("timeline").children.length,1);
  assert.match(el("timeline").textContent,/进行中.*38 · 第 2 批 · 第 13 景 · 地形正射 · M112SE/);
  run.request="pause";
  await ui.load();
  assert.equal(el("pause").disabled,true);
  assert.match(el("state").textContent,/已请求暂停.*37\/71/);
  assert.match(el("boundary").textContent,/本组投影结束后暂停.*第 13 景.*第 14 景/);
  run.completed.push(...steps.slice(37,39).map(record));
  Object.assign(run,{status:"paused",request:null,activity:"已暂停"});
  await ui.load();
  assert.equal(el("pause").hidden,true);
  assert.equal(el("resume").hidden,false);
  assert.match(el("state").textContent,/已暂停.*39\/71/);
  assert.match(el("boundary").textContent,/从第 40 步.*第 15 景.*M114SE/);
  assert.equal(el("step-index").open,true);
  assert.equal(el("timeline").children.length,0);
  assert.equal(el("step-none").hidden,false);
  await input("step-filter","finished","change");
  assert.equal(el("timeline").children.length,2);
  await el("timeline").children[1].click();
  assert.ok($("prod-result-ortho-13").focused);
  await el("step-clear").click();
  assert.equal(el("timeline").children.length,71);
  otherRuns=[{id:"other",status:"running",title:"其他正射",request:"pause",finished:7}];
  await ui.load();
  const previous=el("runs").children[0];
  assert.match(el("running").textContent,/其他正射.*已请求暂停.*7 步/);
  await ui.load();
  assert.strictEqual(el("runs").children[0],previous);
  assert.equal(el("runs").value,"run");
  otherRuns=[
    {id:"a0000001",title:"双景立体 DEM",status:"succeeded",matching:"asp_bm",relative_adjustment:true},
    {id:"a0000002",title:"双景立体 DEM",status:"succeeded",matching:"asp_bm",relative_adjustment:false},
    {id:"a0000003",title:"高程检验",status:"succeeded",height_dem:"a0000001",height_matching:"asp_bm",height_adjustment:true}
  ];
  await ui.load();
  const runOption=k=>el("runs").children.find(o=>o.value===k);
  assert.match(runOption("a0000001").textContent,/BM · 双景平差 · a0000001/);
  assert.match(runOption("a0000002").textContent,/BM · 未追加平差 · a0000002/);
  assert.equal(runOption("a0000003").dataset.heightDem,"BM · 双景平差 · DEM a0000001");
  delete otherRuns[0].relative_adjustment;
  delete otherRuns[2].height_adjustment;
  await ui.load();
  assert(!runOption("a0000001").textContent.includes("平差"));
  assert.equal(runOption("a0000003").dataset.heightDem,"BM · DEM a0000001");
  otherRuns=[];
  steps.find(s=>s.id==="ortho-13").dependencies=["camera-13"];
  run.invalid_steps={"camera-13":"输入已变更","ortho-13":"相机失效"};
  await ui.load();
  assert.equal(el("boundary").hidden,true);
  assert.equal(el("resume").disabled,true);
  assert.match(el("error").textContent,/1 步需先检查，另有 1 步依赖.*原任务库.*刷新记录/);
  const locate=el("error").children.at(-1);
  assert.equal(locate.textContent,"查看第 26 步");
  await locate.click();
  assert.ok($("prod-result-camera-13").focused);
  assert.doesNotMatch(el("error").textContent,/请核对文件并重新运行/);
  await input("step-filter","invalid","change");
  assert.equal(el("timeline").children.length,2);
  assert.match(el("stage-totals").textContent,/相机检查 24\/35 景（1 景需检查）.*地形正射 14\/35 景（1 景需检查）/);
  run.invalid_steps={};
  run.status="interrupted";run.current_revision++;
  await ui.load();
  assert.equal(el("error").children.length,0);
  assert.ok(el("boundary").hidden&&el("resume").disabled);
  run.current_revision--;run.pair_results=[];
  await ui.load();
  assert.match(el("boundary").textContent,/逐对/);
  // 同一成图窗口保持打开，另一版检验完成或信息变化时，提示须与最新菜单一致。
  ctx.ol={};
  Object.defineProperty(el("runs"),"options",{get(){return this.children;}});
  vm.runInContext(fs.readFileSync("planetary_workbench/web/result_view.js","utf8"),ctx);
  const check={id:"residuals",kind:"height_check",label:"检验",result:{raster:{width:1,height:1}},
    files:[{name:"result.tif",role:"product",size:64}]};
  const basis={points:"sample",use:"comparison",algorithm:"v1"};
  Object.assign(run,{title:"DEM 高程检验",height_dem:"source",height_diameter:0,height_sampling:"one",
    height_basis:basis,status:"succeeded",count:1,completed:[check],snapshot:{options:{mode:"height_check"},
      steps:[check],images:[],warnings:[]}});
  otherRuns=[{id:"peer",title:run.title,status:"running",height_dem:"other",height_sampling:"two",
    height_diameter:0,height_basis:{...basis,algorithm:"v2"}}];
  await ui.load();
  assert.doesNotMatch(el("results").textContent,/算法版本不同/);
  otherRuns[0].status="succeeded";
  await ui.load();
  assert.match(el("results").textContent,/算法版本不同/);
  const stable=el("results").children[0];
  await ui.load();
  assert.equal(el("results").children[0],stable);
  delete otherRuns[0].height_basis;
  await ui.load();
  assert.doesNotMatch(el("results").textContent,/算法版本不同/);
  otherRuns=[];
  delete ctx.window.resultView;
}

async function testReloadAndHistory(){
  const tick=()=>new Promise(setImmediate);
  const timers=new Set(),actions=[],opened=[],reports=[];
  ctx.setTimeout=(fn,ms)=>{if(ms===1800||ms===4000)timers.add(fn);return fn;};
  ctx.clearTimeout=fn=>timers.delete(fn);
  const poll=async()=>{
    assert.equal(timers.size,1);
    const [fn]=timers;timers.delete(fn);await fn();
  };
  ctx.confirm=()=>true;
  ctx.window.webkit={messageHandlers:{openResults:{postMessage:path=>opened.push(path)}}};
  ctx.Blob=Blob;
  ctx.URL={createObjectURL:blob=>{reports.push(blob);return "blob:local";},revokeObjectURL(){}};
  ctx.document.body={append(a){a.click=a.remove=()=>{};}};
  const openFolder=trusted=>el("open").listeners.click[0]({isTrusted:trusted});
  const steps=Array.from({length:12},(_,n)=>({id:"ortho-"+n,kind:"ortho",label:"地形正射 · "+n,batch:2,index:n}));
  const images=steps.map((_,n)=>({product_id:"CAM-"+n,path:"/CAM-"+n+".cub"}));
  const records=["a","b"].map(id=>({id,status:"paused",title:id,task_id:"large",attempt:1,count:steps.length,
    created_at:"2026-12-27T00:00:00Z",completed:[],invalid_steps:{},revision:1,current_revision:1,
    snapshot:{options:{mode:"ortho"},images,steps,warnings:[]},directory:"/out/"+id}));
  let releaseCheck, releaseControl, releaseDetail, releaseInputs, failInputs, failedRun, stale;
  const raster=[];
  ctx.api=async(path,method,...args)=>{
    if(path.endsWith("/inputs")&&failInputs)throw Error("目录读取失败");
    if(path.endsWith("/inputs")&&releaseInputs===true)await new Promise(done=>{releaseInputs=done;});
    if(path.endsWith("/raster")){
      raster.push(path.split("/").at(-2));
      if(raster.length===1)await new Promise(done=>{releaseCheck=done;});
      return {};
    }
    if(path.endsWith("/production")){
      const items=structuredClone(records);
      if(stale)items[0].status="paused";
      return {items};
    }
    if(method==="POST"){
      actions.push(path);
      return new Promise(done=>{releaseControl=done;});
    }
    const row=records.find(r=>path.endsWith("/"+r.id));
    if(row){
      if(failedRun===row.id)throw Error("进度读取失败");
      if(releaseDetail===true)await new Promise(done=>{releaseDetail=done;});
      return structuredClone(row);
    }
    return api(path,method,...args);
  };
  files.splice(0,files.length,...Array.from({length:83},(_,n)=>({
    id:"map-"+n,path:"/map/"+n+".tif",size:100,mtime_ns:"5",selected:n<3})));
  await open("large");
  ui.mosaicMode();
  await el("reload").click();
  releaseCheck();await tick();await tick();
  assert.deepEqual(raster,["map-0","map-1","map-2"],"刷新目录不能悄悄截断头部检查");
  await input("filter","map/");
  await el("next").click();
  assert.equal(el("available").children[0].title,"/map/43.tif");
  await el("prev").click();
  assert.equal(el("available").children[0].title,"/map/3.tif");
  await input("filter","map/23.tif");await add("/map/23.tif");
  assert.match(el("available").textContent,/已.*加入/);
  await el("clear").click();
  assert.deepEqual(selected(),[]);
  assert.equal(el("available").children[0].title,"/map/23.tif");
  assert.equal(files.filter(f=>f.selected).length,3);
  failInputs=true;await el("reload").click();assert.match(el("hint").textContent,/目录读取失败/);
  failInputs=false;await el("reload").click();assert.doesNotMatch(el("hint").textContent,/目录读取失败/);
  assert.deepEqual(selected(),[]);

  const [first,second]=records;
  const resuming=el("resume").click();
  await ui.showRun(second.id);
  first.status="running";releaseControl();await resuming;
  await poll();
  assert.equal(el("runs").value,second.id);
  assert.equal(el("running").hidden,false);
  stale=true;await ui.showRun(first.id);
  assert.match(el("runs").children[0].textContent,/运行中/);
  stale=false;failedRun=first.id;await poll();
  assert.match(el("message").textContent,/进度读取失败/);
  await el("export").click();openFolder(true);
  assert.equal(reports.length+opened.length,0,"读取失败时不能打开或导出旧详情");
  failedRun=null;await poll();
  assert.doesNotMatch(el("message").textContent,/进度读取失败/);
  assert.equal(el("detail").hidden,false);
  const pausing=el("pause").click();
  assert.ok(el("cancel").disabled&&el("pause").disabled);
  first.request="pause";releaseControl();await pausing;
  assert.ok(el("pause").disabled&&!el("cancel").disabled);
  ctx.confirm=()=>false;await el("cancel").click();
  assert.equal(actions.length,2);
  ctx.confirm=()=>true;
  const cancelling=el("cancel").click();
  first.request="cancel";releaseControl();await cancelling;
  assert.ok(el("pause").disabled&&el("cancel").disabled);
  assert.deepEqual(actions,["resume","pause","cancel"].map(k=>"tasks/large/production/a/"+k));
  releaseDetail=true;
  const opening=ui.showRun(second.id);await tick();
  await el("export").click();openFolder(true);
  assert.equal(reports.length+opened.length,0);
  releaseDetail();await opening;
  await el("export").click();openFolder(false);openFolder(true);
  assert.deepEqual(opened,["large/b"]);
  assert.equal(JSON.parse(await reports[0].text()).id,second.id);

  const record=(i,name)=>({...steps[i],result:{raster:{width:1,height:1,valid_pixels:1,area_pixels:1,coverage_percent:100}},
    files:[{name,role:"product",size:64}]});
  second.completed=[record(0,"old.tif")];await ui.showRun(second.id);
  second.attempt++;second.completed=[record(1,"fresh.tif")];await ui.showRun(second.id);
  assert.match(el("results").textContent,/fresh\.tif/);
  assert.doesNotMatch(el("results").textContent,/old\.tif/);
  // 下载成功不等于浏览器已能解码。两个阶段都不应打开空白大图。
  const zoom=()=>el("results").children[0].children[0];
  const image=()=>zoom().children[0];
  let releasePreview;
  ctx.sessionStorage={getItem:()=>"temp"};
  ctx.fetch=()=>new Promise(resolve=>{releasePreview=resolve;});
  el("large").showModal=()=>{el("large").open=true;};
  el("large").close=()=>{el("large").open=false;el("large").onclose?.();};
  second.completed[0].files.push({role:"preview",name:"fresh.png",sha256:"c".repeat(64)});
  second.attempt++;await ui.showRun(second.id);
  image().isConnected=true;
  assert(zoom().disabled,"不能在预览尚未返回时放大");
  releasePreview({ok:true,blob:async()=>new Blob()});await tick();
  assert(zoom().disabled,"图片未解码前不能放大");
  assert.equal(image().src,"blob:local");
  await image().fire("load");await zoom().click();
  assert(el("large").open);assert.equal(el("large-img").src,image().src);
  assert(el("large-label").textContent.includes(second.id.slice(0,8)));
  el("large").close();assert(!el("large-img").src);
  await zoom().click();assert(el("large").open);
  second.attempt++;await ui.showRun(second.id);
  assert(!el("large").open&&!el("large-img").src,"切换尝试版本时撤下旧预览");
  releasePreview({ok:false});await tick();
  assert(zoom().disabled);assert.match(image().alt,/不可用/);
  second.attempt++;await ui.showRun(second.id);
  image().isConnected=true;
  releasePreview({ok:true,blob:async()=>new Blob()});await tick();
  await image().fire("error");assert(zoom().disabled);assert.match(image().alt,/不可用/);
  second.completed[0].files.pop();
  second.attempt++;await ui.showRun(second.id);
  await input("step-query","第2批");assert.equal(el("timeline").children.length,12);
  await el("step-clear").click();
  const pair={number:2};
  const stereo={kind:"stereo",id:"stereo-p",pair,label:"第 2 对 · 立体匹配"};
  const dem={kind:"dem",id:"dem-p",pair,label:"第 2 对 · DEM",dependencies:[stereo.id]};
  second.snapshot.steps=[...steps.slice(0,10),stereo,dem];
  second.status="partial";
  second.branch_errors={[stereo.id]:"匹配失败",[dem.id]:"前置步骤未完成"};
  await ui.showRun(second.id);
  await input("step-filter","failed","change");
  assert.equal(el("timeline").children.length,1);
  assert.match(el("timeline").textContent,/失败.*立体匹配/);
  await input("step-filter","blocked","change");
  assert.match(el("timeline").textContent,/未执行.*DEM/);
  await el("step-clear").click();
  delete second.branch_errors;
  const site={kind:"trial_site",id:"trial-site-p",pair,label:"第 2 对 · 确认试验区"};
  const trial={kind:"trial",id:"trial-bm-p",method:"asp_bm",pair,label:"第 2 对 · 试匹配 · ASP BM"};
  second.snapshot.steps=[...steps.slice(0,10),site,trial];
  second.snapshot.options.trial={};
  second.status="failed";
  second.completed=[...steps.slice(0,10).map((_,i)=>record(i,"result-"+i)),
    {...site,result:{site:{}},files:[]},{...trial,result:{trial:{success:false,failure:"没有区内落点"}},files:[]}];
  ctx.window.trialsUI.card=()=>new Element("details");
  await ui.showRun(second.id);
  assert.doesNotMatch(el("timeline").textContent,/DEM/);
  assert.match(el("timeline").textContent,/确认试验区/);
  assert.ok(el("resume").hidden&&el("boundary").hidden);
  await input("step-filter","failed","change");
  assert.equal(el("timeline").children.length,1);
  assert.match(el("timeline").textContent,/试匹配/);
  const card=el("results").children[0];
  assert.equal(card.id,"prod-result-"+trial.id);elements.set(card.id,card);
  await el("timeline").children[0].click();assert.ok(card.open&&card.focused&&card.scrolled);
  let closed=0;
  ctx.window.terrainFusionUI.close=()=>{closed++;};
  releaseDetail=true;const late=ui.showRun(first.id);await tick();
  releaseInputs=true;const oldInputs=el("reload").click();await tick();
  assert.ok(closed>0);
  const before=closed;
  ctx.current={id:"another",revision:1};ui.reset(ctx.current);
  assert.ok(closed>before);
  releaseDetail();releaseInputs();await Promise.all([late,oldInputs]);
  assert.equal(el("filter").value,"");
  assert.equal(ui.inputPath("map-0"),undefined);
  assert.equal(el("detail").hidden,true);
  assert.equal(el("timeline").children.length,0);
  assert.equal(timers.size,0);
}
