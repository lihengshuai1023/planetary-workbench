"use strict";
// Offline interaction tests. Only draft and reference controls use this small DOM.
const assert=require("node:assert/strict");
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const elements=new Map();
const el=id=>{
  if(!elements.has(id))elements.set(id,{
    value:"",options:[],classList:{add(){},remove(){},toggle(){}},
    get valueAsNumber(){return Number(this.value);},
    click(){if(!this.disabled)return this.onclick?.();},
    replaceChildren(...options){this.textContent="";this.options=options;this.value=options[0]?.value??"";},
    add(option){this.options.push(option);},focus(){}
  });
  return elements.get(id);
};
const x=k=>el("xy-"+k),noop=()=>{};
global.window={};
global.$=el;
global.Option=class{constructor(text,value){this.text=text;this.value=String(value);}};
for(const key of ["column","row","lon_deg","lat_deg","sigma_xy_m"])x(key).type="number";
const set=(key,value)=>{x(key).value=String(value);x(key).oninput();};
const change=(key,value)=>{x(key).value=value;return x(key).onchange();};
const frame=()=>{x("frame").checked=true;x("frame").onchange();};
const load=async text=>{
  x("file").files=[{arrayBuffer:async()=>Buffer.from(text),size:Buffer.byteLength(text)}];
  await x("file").onchange();
};
const grid={proj:"moon",extent:[0,0,30,30],resolution_m:10};
const layers=["A","B","C"].map(id=>({id,grid:"g",kind:"ortho",type:"image",sha256:id}));
const s={task:"task",book:{version:"v1",run:"run",layers,grids:{g:grid}},preset:{},map:{updateSize(){}},grid,layer:layers[0]};
let csv,parsed,accept=false,owner=s.task;
const posts=[];
global.confirm=()=>accept;
require("../planetary_workbench/web/result_planar.js");
const ui=window.resultPlanar.install(s,{
  el,valid:s=>owner===s.task,press:noop,draw:noop,sidebar:noop,tool:noop,notify:noop,features:noop,
  base:(book,l)=>({version:book.version,layer:l.id,band:1}),download:text=>csv=text,
  async call(s,op,data){
    if(op==="xy_setup")return {history:[],max_rows:1000};
    if(op==="inspect")return {};
    if(op==="xy_parse")return parsed;
    if(op==="xy_run"){posts.push(data);throw Error("模拟中断");}
    throw Error("非预期请求 "+op);
  }
});
(async()=>{
  await el("xy").click();
  assert.equal(ui.unsaved(),false);
  change("mode","check");set("source",'来源,"A"');set("source-version","V1");
  set("limit","0");set("id","P1");set("lon_deg","0");set("column","0");
  frame();x("check").checked=true;
  x("draft").click();
  assert.match(csv,/planar_draft_v1/);
  const draft=JSON.parse(csv.match(/"(\{.*\})"$/)[1].replaceAll('""','"'));
  assert.equal(draft.source,'来源,"A"');assert.equal(draft.limit_m,0);
  assert.ok(!("confirm" in draft)&&!("frame" in draft));
  assert.equal(ui.unsaved(),true);
  ui.exported(csv,false);
  assert.equal(ui.canClose(),false);
  x("draft").click();
  ui.exported("older",true);
  assert.equal(ui.canClose(),false);
  ui.exported(csv,true);
  assert.equal(ui.unsaved(),false);
  set("id","current");
  x("draft").click();
  set("id","newer");
  ui.exported(csv,true);
  assert.equal(ui.canClose(),false);
  await load(Buffer.from([0xff,0xfe,0x01]));
  assert.match(x("note").textContent,/UTF-8/);assert.equal(x("id").value,"newer");
  parsed={rows:[{id:"P1",column:0,row:null,lon_deg:0,light:"unknown"}],draft};
  set("id","retain");await load(csv);
  assert.equal(x("id").value,"retain");
  accept=true;
  await load(csv);
  assert.equal(x("id").value,"P1");assert.equal(x("column").value,0);
  assert.equal(x("clear").disabled,false);
  assert.equal(ui.unsaved(),false);
  assert.equal(x("check").checked,false);assert.equal(x("frame").checked,false);
  await x("save").click();assert.match(x("note").textContent,/米/);
  set("limit","2");frame();x("check").checked=true;
  await x("save").click();assert.match(x("note").textContent,/没有量测点/);
  set("lat_deg",0);set("sigma_xy_m",.25);ui.pick([5,25]);
  assert.equal(x("check").checked,false);
  set("source-version","");x("check").checked=true;accept=false;
  await x("save").click();assert.equal(posts.length,0);
  set("source-version","V2");x("check").checked=true;
  await x("save").click();assert.equal(posts.length,1);
  assert.deepEqual([posts[0].rows[0].column,posts[0].rows[0].row,posts[0].limit_m],[0,0,2]);
  change("mode","relative");await tick();
  set("column",0);await x("save").click();assert.match(x("note").textContent,/A 缺行/);
  assert.equal(posts.length,1);
  set("id","AB");ui.pick([5,25]);x("b").click();ui.pick([15,5]);
  set("column","");await x("save").click();assert.match(x("note").textContent,/B 缺列/);
  assert.equal(x("row").value,2);set("column",1);
  await change("layer","C");
  assert.equal(ui.peer().layer.id,"B");
  assert.equal(x("layer").value,"B");assert.equal(x("row").value,2);
  accept=true;await change("layer","C");x("b").click();assert.equal(x("row").value,"");
  x("a").click();assert.equal(x("column").value,0);
  parsed={...parsed,draft:{...draft,purpose:"relative",peer:{run:"run",layer:"B",version:"v1"}}};
  await load(csv);assert.match(x("note").textContent,/参照图 B 不符/);
  assert.equal(x("id").value,"AB");
  // A-only work can be restored even before a compatible reference is available.
  ui.leave();s.book.layers=layers.slice(0,1);await el("xy").click();
  parsed={draft:{...draft,purpose:"relative",peer:null},rows:[{id:"A-only",column:0,row:0,light:"unknown"}]};
  await load(csv);assert.equal(x("id").value,"A-only");assert.ok(x("save").disabled);
  let finish;
  parsed=new Promise(resolve=>{finish=resolve;});
  const late=load(csv);await tick();
  ui.leave();owner="other";x("id").value="other-task";
  finish({rows:[{id:"late"}]});await late;
  assert.equal(x("id").value,"other-task");
  console.log("平面量测、草稿、终检确认与参照图切换离线检查通过");
})().catch(e=>{console.error(e);process.exitCode=1;});
