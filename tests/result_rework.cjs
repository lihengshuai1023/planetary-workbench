// Run the real local edit form against small, synthetic API responses.
"use strict";
const assert=require("node:assert/strict");
class El {
  constructor(tag,text=""){
    Object.assign(this,{tag,text,children:[],disabled:false,isConnected:true,value:"",dataset:{}});
  }
  get textContent(){return this.text+this.children.map(c=>c.textContent).join("");}
  set textContent(text){this.text=text;this.children=[];}
  get lastElementChild(){return this.children.at(-1);}
  get options(){return this.children;}
  get validity(){return {valid:!this.required||!!this.value};}
  get valueAsNumber(){return Number(this.value);}
  get selectedOptions(){return this.children.filter(c=>c.value===this.value);}
  get elements(){return this.children.flatMap(c=>[c,...c.elements]);}
  find(id){return this.elements.find(c=>c.id==="rv-"+id);}
  add(option,i=this.children.length){
    this.children.splice(i,0,option);
    if(this.children.length===1)this.value=option.value;
  }
  append(...elements){for(const e of elements){e.parent=this;this.children.push(e);}}
  replaceChildren(...nodes){this.textContent="";this.append(...nodes);}
  dispatchEvent(e){this["on"+e.type]?.(e);if(e.bubbles)this.parent?.dispatchEvent(e);}
  focus(){}
  scrollIntoView(){}
}
global.window={resultSources:{windowCard:()=>new El("div")}};
global.Option=class extends El {constructor(text,value){super("option",text);this.value=value;}};
global.node=(...args)=>new El(...args);
require("../planetary_workbench/web/result_rework.js");

// A component from the second source must never use the first camera solution.
{
  const group={id:"b2",indices:[2,3],number:2,source_run:"B",source_pair:"b"};
  const components=[[0,1],[2,3]].map((indices,i)=>({indices,binding:{
    id:"camera"+i,run_id:"control"+i,version:"v"+i,solution_sha256:"s"+i}}));
  const snapshot={options:{mode:"terrain_fusion"},groups:[group],camera_solution:{components},
    images:["L1","R1","L2","R2"].map(id=>({id})),additional_parents:[{id:"B",hash:"plan"}]};
  const s={task:"test",book:{version:"frozen"},layer:{id:"merged/product"},grid:{extent:[0,0,10,10],resolution_m:1},
    run:{id:"merged",status:"succeeded",snapshot,completed:[]}};
  let target;
  window.resultView={canClose:()=>true,close:()=>{}};
  window.controlUI={showVersion:ref=>{target=ref;}};
  window.resultRework.install(s,{valid:()=>true,fmt:String});
  assert.equal(s.controlLink([1,2,3,4]),null);
  s.controlLink([1,2,3,4],group).onclick();
  assert.equal(target.run_id,"control1");
  assert.equal(target.version,"v1");
  assert.equal(target.adjustment.id,"camera1");
  assert.deepEqual(target.review.ids,["L2","R2"]);
  global.api=(url,method,params)=>({url,method,params});
  assert.deepEqual(target.review.nearby(),{url:"tasks/test/production/merged/view/control_near",method:"POST",
    params:{version:"frozen",layer:"merged/product",window:[1,2,3,4],group:"b2",steps:[]}});
  delete global.api;
}

async function check(dom){
  const root=new El("div"),readout=new El("div"),mode=dom?"dom_fusion":"terrain_fusion";
  const snapshot={options:{mode},scenes:[{step:"o1",product:"A"},{step:"o2",product:"B"}]};
  const run={id:"frozen",status:"succeeded",completed:[],snapshot,hash:"parent"};
  const s={task:"test",run,layer:{kind:dom?mode:"dem",step:dom?"display":"merged",role:"product"},
    query:0,grid:{width:45,height:32,resolution_m:10},
    issues:{data:{summary:{clipped:true,missing:4},window:[5,6,8,3],reasons:{}}}};
  const noop=()=>{};
  window.resultRework.install(s,{el:()=>readout,valid:()=>true,fmt:String,features:noop,notify:noop,sidebar:noop});
  s.repairHook(null,root);
  root.find("fix").onclick();
  const form=readout.children[0];
  const change=(id,val)=>{
    const el=readout.find(id);el.value=val;el.dispatchEvent(new Event("change",{bubbles:true}));
  };
  let blocked=false,delayed;
  global.api=async(path,method,body)=>{
    assert.ok(path.endsWith("/plan"),"must never start production on restore");
    const op=body.rework;
    assert.deepEqual(op.window,[5,6,8,3]);
    assert.equal(op.hash,"parent");
    if(delayed)await delayed;
    const rework={affected:op.window,halo:5,recompute:1,blocks:8,estimated_seconds:42};
    if(dom)rework.support={area:24,available:17,displayed:20,loss:op.action==="lock"?3:1};
    else rework.fill_preview={area:24,void:4,protected:1,previous_fill:1,
      gained:op.action==="clear"?0:2,lost:op.action==="clear"?1:0,changed:0,retagged:0};
    return {snapshot:{title:"preview",rework,budget:{estimated_bytes:500},warnings:[]},
            runnable:!blocked,blockers:blocked?["空间不足"]:[],hash:"frozen"};
  };
  const preview=()=>form.onsubmit({preventDefault:noop});
  const start=readout.find("fix-start"),history=readout.find("fix-history");
  if(dom)change("fix-source","o2");
  await preview();
  assert.ok(!start.disabled&&history.hidden);
  change("fix-mode",dom?"exclude":"clear");
  if(dom)change("fix-source","o1");
  assert.ok(start.disabled);
  await preview();
  assert.ok(!start.disabled&&!history.hidden);
  assert.match(history.textContent,dom?/至少损失 1 .*至少损失 3 /:/撤去 1 .*新增 2 /);
  history.elements.filter(e=>e.tag==="button").at(-1).onclick();
  assert.ok(start.disabled);
  assert.equal(readout.find("fix-mode").value,dom?"lock":"interpolate");
  if(dom)assert.equal(readout.find("fix-source").value,"o2");
  blocked=true;
  await preview();
  assert.ok(start.disabled);
  assert.match(form.textContent,dom?/所选景原值覆盖.*空间不足/:/预计新增.*空间不足/);
  blocked=false;
  let release;
  delayed=new Promise(done=>{release=done;});
  const pending=preview();
  change("fix-mode",dom?"exclude":"clear");
  release();await pending;
  assert.ok(start.disabled&&!readout.find("fix-plan").disabled);
  if(dom){
    const names=["centre","neighbour","outside","conflict","spike","registration","seam","over"];
    const d=s.issues.data;
    d.reasons=Object.fromEntries(names.map((key,i)=>[key,{bit:1<<i}]));
    d.token="diagnosis";
    const gap=new El("div"),requests=[];
    window.resultView={canClose:()=>true,close:noop};
    window.workbenchView={show:noop};
    window.selectionUI={repair:(ref,mode)=>requests.push({ref,mode})};
    s.repairHook({hit:{bits:2,id:11,pixels:2},hit_bits:2},gap);
    for(const b of gap.elements.filter(e=>e.tag==="button"&&e.text.includes("补选")))b.onclick();
    assert.deepEqual(requests.map(q=>q.mode),["stereo","single","single"]);
    assert.deepEqual(requests[0].ref.diagnosis,{gap:11,terrain:true,window:d.window,token:d.token});
    assert.equal(requests[0].ref.voids,false);
    assert.ok(!requests[1].ref.diagnosis.terrain);
    assert.ok(!requests[2].ref.diagnosis&&requests[2].ref.voids);
  }
}
check(false).then(()=>check(true)).catch(e=>{console.error(e);process.exitCode=1;});

// A seam can be edited from a point without a prior issue diagnosis.
{
  const readout=new El("div"),noop=()=>{};
  const scenes=[{step:"o1",product:"A"},{step:"o2",product:"B"}];
  const s={task:"test",query:1,grid:{width:45,height:32,resolution_m:10,extent:[0,0,450,320]},
    layer:{kind:"dom_fusion",step:"display",role:"product"},
    run:{id:"frozen",status:"succeeded",snapshot:{options:{mode:"dom_fusion"},scenes},
      completed:[{id:"display",result:{display:{sources:[{product:"A",id:1},{product:"B",id:2}]}}}]}};
  window.resultRework.install(s,{el:()=>readout,valid:()=>true,fmt:String,features:noop,notify:noop,sidebar:noop,tool:noop});
  const card=s.seamReview({column:4,row:4,x:45,y:275,values:[{value:50}],
    seam_neighbours:[{column:5,row:4,primary:1,other:2,value:53,delta:3}]});
  card.elements.find(e=>e.text==="从此段改缝").onclick();
  const map={getPixelFromCoordinate:p=>p.map(x=>x*4),getCoordinateFromPixel:p=>p.map(x=>x/4)};
  const drag=s.seamDrag([160,1100],map);
  drag([30,275],true);
  assert.deepEqual(s.seamShape,[[3,4],[5,4],[5,5],[3,5]]);
  readout.find("seam-undo").onclick();
  assert.equal(s.seamShape[0][0],4);
  readout.find("seam-redo").onclick();
  s.seamDrag([120,1120],map)([10,270],true,true);
  assert.deepEqual(s.seamShape,[[3,4],[5,4],[5,5],[3,5]]);
  readout.find("seam-finish").onclick();
  assert.deepEqual(s.revisionWindow,[3,4,2,1]);
  assert.equal(readout.find("fix-source").value,"o2");
  assert.ok(readout.find("fix-start").disabled);
  s.clearRepair();
  assert.equal(s.seamShape,null);
}
