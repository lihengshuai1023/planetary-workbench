// Exercise the real production form with synthetic catalog and run responses only.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
class Element {
  constructor(tag="",text="") {
    this.tag=tag; this.textContent=text; this.value=""; this.checked=false; this.disabled=false;
    this.dataset={}; this.listeners={}; this.classList={toggle(){}};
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
  before(child){this.sibling=child;}
  querySelector(name){return $(this.tag+" "+name);}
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
let lastOptions,delayPlan,run,view,gridIssue,delayTiles;
let otherRuns=[];
async function api(url,method,body) {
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
    const snapshot={revision:ctx.current.revision,options:body,steps:[],grids:{},budget:{estimated_bytes:5000},
      images:[],environment:{prefix:"test",tools:{}},warnings:[]};
    if(delayPlan)await delayPlan;
    return {snapshot,hash:"checked",free_bytes:9999,blockers:[],runnable:true};
  }
  if(url.endsWith("/register"))return {errors:[],product_id:url.split("/").at(-2)};
  if(url.endsWith("/production")&&method==="POST"){
    starts.push(structuredClone(body));
    run={id:"run",task_id:ctx.current.id,status:"running",count:1,completed:[],directory:"/results",
      revision:ctx.current.revision,current_revision:ctx.current.revision,activity:"",snapshot:{options:structuredClone(body.options),steps:[],images:[],warnings:[]}};
    return {id:run.id};
  }
  if(url.endsWith("/production"))return {items:run?[structuredClone(run),...otherRuns]:[]};
  if(url.endsWith("/run"))return structuredClone(run);
  throw Error(url);
}
const ctx=vm.createContext({$,node:(...args)=>new Element(...args),api,current:null,dirty:false,saving:false,Event,
  Option:class extends Element {constructor(title,value){super("option",title);this.value=value;}},
  selectionPending:false,catalogConditions:{extension:"img"},loadCatalog:async()=>ui.catalogChanged(),setTimeout:()=>1,clearTimeout(){},
  window:{workbenchView:{showResults(){view="results-panel";},show(id){view=id;}},
    pairBatchUI:{edit(){},results(){}},trialsUI:{reference:()=>false,values:()=>({}),onChange(){},restore(){},update(){},options(){},compare(){}},
    heightCheckUI:{close(){},action(){}},cameraChange:{close(){},actions(){}},terrainFusionUI:{actions(){}},domFusionUI:{actions(){}}},
  CustomEvent:class {constructor(type,{detail}){this.type=type;this.detail=detail;}},
  document:{dispatchEvent(event){assert.equal(event.type,"workbench-run");statuses.push(structuredClone(event.detail));}}});
vm.runInContext(fs.readFileSync("planetary_workbench/web/production_progress.js","utf8"),ctx);
vm.runInContext(fs.readFileSync("planetary_workbench/web/production.js","utf8"),ctx);
const ui=ctx.window.productionUI;
async function open(id,revision=1){
  ctx.current={id,revision,region:{},reference_dem:{product_id:"3"}};
  ui.reset(ctx.current); await ui.load();
}

(async()=>{
  await open("moon");
  assert.deepEqual(selected(),[a,b]);
  assert.match(el("chosen").textContent,/night.*day/);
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
  assert.ok(el("bundle").checked&&el("cal").checked);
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
  assert.deepEqual(selected(),[a,b,c]);
  await el("plan").click();
  files[3].size++;
  await ui.catalogChanged();
  assert.ok(el("start").disabled,"reference DEM changed");
  await mode("dem"); await el("plan").click();
  assert.deepEqual(selected(),[a,b]);
  await el("start").click();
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
  run.completed=[{id:"dem",kind:"dem",result:{raster:{width:1,height:1,valid_pixels:1,area_pixels:1,coverage_percent:100}},
    files:[{role:"product",name:"DEM.tif",size:64}]}];
  await ui.load();
  assert.deepEqual(statuses,["running","paused","succeeded"].map(status=>({taskId:"moon",status})));
  await el("results").children[0].children[0].children.at(-1).click();
  assert.match(el("message").textContent,/已登记.*设为参考地形.*绑定并保存/);
  await el("message").children[0].click();
  assert.equal(view,"input-panel");
  assert.equal($("catalog-search").value,"/results/dem/DEM.tif");
  assert.equal(Object.keys(ctx.catalogConditions).length,0);
  assert.ok($("catalog-search-form").submitted);
  assert.ok(el("register-network").hidden);
  run.snapshot.images=[{},{}];
  run.completed=["camera-01","camera-02"].map(id=>({...run.completed[0],id,kind:"camera"}));
  $("workspace").dataset.view="results-panel";
  let transferred;
  ctx.window.controlUI={useInputs:ids=>{transferred=Array.from(ids);}};
  await ui.load();
  assert.ok(!el("register-network").hidden);
  await el("register-network").click();
  assert.deepEqual(transferred,["camera-01","camera-02"]);
  run.invalid_steps={"camera-02":"影像已变化"};
  await ui.load();
  assert.ok(el("register-network").hidden);
  await testBatchProgress();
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
  await ui.useNetwork(["0","1"],network);
  files[0].size++; await ui.catalogChanged();
  assert.ok(note.hidden&&!el("bundle").disabled);
  await ui.useNetwork(["0","1"],network);
  await open("different"); assert.ok(note.hidden);
  await open("network"); assert.ok(!note.hidden);
  await mode("camera"); assert.ok(note.hidden);
  files[2].selected=false;
  await open("limits");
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
  gridIssue={kind:"dem",width:40062,height:27004,resolution_m:2,max_edge:32768,max_pixels:100000000,suggestion:null};
  await input("dem-res","2");
  await el("plan").click();
  assert.equal(actions().length,1);
  await actions()[0].click();
  assert.equal(view,"study-panel");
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
  assert.equal(starts.length,1);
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
  await $("catalog-process").click();
  assert.deepEqual(selected(),[b,a],"declining preserves the manual inputs");
  assert.equal(confirmations,1);
  accepted=true;
  await $("catalog-process").click();
  assert.deepEqual(selected(),[a,c]);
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
  await mode("mosaic");
  await $("catalog-process").click();
  assert.deepEqual(selected(),["/mosaic.tif","/ortho.tif","/user/dem.tiff"]);
  assert.match(el("hint").textContent,/6 项不适用/);
  assert.match(el("page-count").textContent,/排除 7 个/);
  const app=fs.readFileSync("planetary_workbench/web/app.js","utf8");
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
  Object.assign(ctx,{Option:Element,renderReferenceDem:renderDem,status(){},humanBytes:String,
    edited(){ctx.dirty=true;},loadCatalog:async()=>{},
    saveTask:async()=>{ctx.current.reference_dem=ctx.referenceDemDraft;ctx.dirty=false;},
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
  console.log("Production drafts, input changes, plan checks and result navigation passed");
})().catch(error=>{console.error(error);process.exitCode=1;});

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
  otherRuns=[];
  run.invalid_steps={"camera-13":"输入已变更","ortho-13":"相机失效"};
  await ui.load();
  assert.equal(el("boundary").hidden,true);
  assert.equal(el("resume").disabled,true);
  await input("step-filter","invalid","change");
  assert.equal(el("timeline").children.length,2);
  assert.match(el("stage-totals").textContent,/相机检查 23\/35 景.*地形正射 13\/35 景/);
  run.invalid_steps={};
  run.status="interrupted";run.current_revision++;
  await ui.load();
  assert.ok(el("boundary").hidden&&el("resume").disabled);
  run.current_revision--;run.pair_results=[];
  await ui.load();
  assert.match(el("boundary").textContent,/逐对/);
}
