// Offline local pair picker. The only service calls allowed are screening and coverage.
"use strict";
const assert=require("node:assert/strict");
class Element{
  constructor(tag,text="",cls=""){
    Object.assign(this,{tag,textContent:text,cls,children:[],listeners:{},dataset:{},value:"",
      parentElement:{parentElement:{}},selectedOptions:[{textContent:"样例"}],classList:{add(){},remove(){},toggle(){}}});
  }
  append(...items){for(const child of items)if(child instanceof Element)child.parentElement=this;this.children.push(...items);}
  replaceChildren(...items){this.children=[];this.append(...items);}
  get rows(){return this.children;}
  get valueAsNumber(){return Number(this.value);}
  addEventListener(k,fn){this.listeners[k]=fn;}
  click(){if(!this.disabled)return this.onclick?.();}
  showModal(){this.open=true;}
  close(){this.open=false;this.listeners.close();}
  querySelectorAll(){return [];}
  querySelector(selector){
    if(selector.includes("value=")||selector.startsWith(":scope"))return $(selector);
    for(const child of this.children)if(child instanceof Element){
      if(selector==="."+child.cls)return child;
      const found=child.querySelector(selector);
      if(found)return found;
    }
    return null;
  }
  reset(){}
  closest(){return {};}
  getBoundingClientRect(){return {top:0,bottom:0};}
  scrollIntoView(){}
  setAttribute(name,value){this[name]=value;}
  removeAttribute(name){delete this[name];}
}
const elements=new Map();
function $(id){if(!elements.has(id))elements.set(id,new Element(id));return elements.get(id);}
const el=name=>$("an-"+name),dialog=$("analysis-dialog");
const change=(name,value)=>{el(name).value=value;el("filter").oninput({target:el(name)});};
const tick=()=>new Promise(setImmediate);
const side=(id,input_stage="camera")=>({id,scene:id,input_stage,product:id+"E",
  file_version:{path:"/mock/"+id+".cub",size:2,mtime_ns:"1234567890123456789"}});
const a=side("A"),b=side("B"),c=side("C"),d=side("D","calibrated");
const pair=(left,right)=>({left,right,issues:[]});
const selection={ids:["A","B"],images:["A","B"],all:4,selected:3,selectedIds:["A","B","C"],
  availableIds:["A","B","C","D"],stages:{A:"camera",B:"camera",C:"camera",D:"calibrated"}};
const sample={source:"local",selection_token:"frozen",region:{},matched_scenes:3,matched:102,limit:4,
  read:3,usable:3,selected_ids:selection.selectedIds,skipped:{},stage_counts:{camera:3},
  items:[pair(a,b),pair(b,c),pair(c,a),pair(b,a)]};
let candidates=sample,criteria,recRequest,preview,recommend={indices:[2,0],message:"推荐两对。"};
let response=false,sent=null,accept=false,confirmation,unexpected=[];
const filters=["min_overlap","min_coverage","min_effective"].map(name=>
  Object.assign(el(name),{name,validity:{valid:true}}));
el("filter").querySelectorAll=selector=>selector==="[name]"?filters:[];
Object.assign(globalThis,{$,node:(...args)=>new Element(...args),onlinePage:null,onlineSession:null,
  current:{id:"task",revision:1,region:{}},dirty:false,saving:false,selectionPending:false,
  onlineBusy:false,downloadBusy:false,catalogPage:null,observationUTC:()=>"",
  confirm:text=>{confirmation=text;return accept;},
  window:{addEventListener(){},effectiveUI:{makeMap:()=>({dispose(){}})},
    pairConditions:{recommended:{},mount:()=>({fields:filters,
      write(values){for(const f of filters)f.value=values[f.name]??"";},refresh(){},resetView(){}})},
    productionUI:{pairSources:()=>selection,inputPath:id=>id+".cub",
      async useLocalPairs(pairs,guard,control){sent={pairs,guard,control};return response;}}},
  api:async(path,method,body)=>{
    if(method==="POST"&&path==="tasks/task/analysis/pairs"){criteria=body;return candidates;}
    if(method==="POST"&&path==="tasks/task/analysis/pairs/coverage"){
      if(body.recommend){recRequest=body;return recommend;}
      preview=body;
      return {areas:{geometry:60,unknown:60,gap:40,dem:0},grid:{area_m2:20,sample_m:1},pending:[],contributions:[]};
    }
    unexpected.push(path);throw Error(path);
  }});
el("local-stage").options=[{value:""},{value:"camera"},{value:"calibrated"}];
require("../planetary_workbench/web/analysis.js");
async function screen(){
  el("filter").onsubmit({preventDefault(){}});
  await tick();
  assert(!el("results").hidden,el("message").textContent);
}
(async()=>{
  window.analysisUI.openLocalBatch();
  assert.equal(el("source").value,"local-selected");
  assert.match(el("local-stage").options[1].textContent,/3 项/);
  change("local-stage","camera");await screen();
  assert.deepEqual(criteria.selected_ids,selection.selectedIds);
  assert.equal(criteria.input_stage,"camera");
  assert(!("input_ids" in criteria));
  assert(!el("local-recommend").hidden&&el("select-all").hidden);
  assert.match(el("skipped").textContent,/已初始化 3/);
  assert.match(el("local-note").textContent,/前 4 对.*98 对/);
  assert.equal(el("list").querySelector(".an-stage").textContent,"已初始化");
  el("list").rows[1].querySelector(".an-combine").click();
  await el("local-add").click();
  assert.deepEqual(preview.indices,[1,0,2]); // retain the original first pair, omit its reverse and duplicates
  assert.match(el("local-note").textContent,/新增 2 对/);
  assert.match(el("local-send").textContent,/3 对 · 3 景/);
  assert(!el("preview-send").hidden&&el("combo-actions").hidden);
  await el("local-recommend").click();
  assert.match(confirmation,/替换当前 3 对/);
  assert.deepEqual(preview.indices,[1,0,2]);
  accept=true;await el("local-recommend").click();
  assert.deepEqual(recRequest,{token:"frozen",indices:[0,1,2,3],mask:"texture",recommend:true});
  assert.deepEqual(preview.indices,[2,0]);
  assert.equal(sent,null);
  await el("preview-send").click();
  assert(sent.guard()&&dialog.open);
  assert.deepEqual(sent.pairs,[{left:c,right:a},{left:a,right:b}]);
  assert.equal(sent.pairs[0].right.file_version,a.file_version);
  current.revision++;assert(!sent.guard());current.revision--;
  recommend={indices:[42]};await el("local-recommend").click();
  assert.match(el("message").textContent,/不一致/);
  assert.deepEqual(preview.indices,[2,0]);
  response=true;await el("local-send").click();
  assert(!dialog.open&&!sent.guard());
  selection.selected=1;selection.selectedIds=["B"];
  window.analysisUI.openLocalBatch();assert.equal(el("source").value,"local");
  candidates={...sample,items:[pair(c,d)],matched:1,stage_counts:{camera:1,calibrated:1}};
  await screen();assert(!("input_stage" in criteria));
  el("list").querySelector(".an-combine").click();
  await el("local-send").click();
  assert.deepEqual(sent.pairs,[{left:c,right:d}]);
  $("prod-pairs").click();assert.equal(el("source").value,"production");
  change("local-stage","raw");await screen();
  assert.deepEqual(criteria.input_ids,selection.images);
  assert.equal(criteria.input_stage,"raw");
  change("source","local");
  candidates={...sample,items:Array.from({length:64},(_,i)=>pair(a,side("X"+i)))};
  await screen();await el("local-add").click();
  assert.equal(preview.indices.length,64);
  assert.match(el("local-send").textContent,/65 景/);
  assert(el("local-send").disabled&&el("preview-send").disabled);
  assert.match(el("local-note").textContent,/超过 64 景/);
  el("reset-pairs").click();assert(el("preview-send").hidden&&el("local-send").disabled);
  let finish;
  recommend=new Promise(resolve=>finish=resolve);
  const late=el("local-recommend").click();
  dialog.close();window.analysisUI.openLocalBatch();await screen();
  finish({indices:[0]});await late;
  assert(el("local-send").disabled&&el("preview-send").hidden);
  dialog.close();
  const ids=["B","C","D"];
  window.analysisUI.openLocalBatch(ids);
  ids.pop();
  assert.equal(el("source").value,"processing-filter");
  assert.match(el("scope").textContent,/匹配 3 项/);
  candidates={...sample,items:[pair(b,c),pair(c,d)],matched:2};
  await screen();assert.deepEqual(criteria.input_ids,["B","C","D"]);
  await el("local-add").click();
  const changed={...b,file_version:{...b.file_version,mtime_ns:"1234567890123456790"}};
  candidates={...candidates,items:[pair(c,d),pair(changed,c)]};
  await screen();
  assert.deepEqual(preview.indices,[0]); // Same file ID at a different version is not restored.
  assert.match(el("message").textContent,/核对组合/);
  change("source","production");await screen();assert.deepEqual(criteria.input_ids,["A","B"]);
  change("source","processing-filter");await screen();assert.deepEqual(criteria.input_ids,["B","C","D"]);
  dialog.close();
  // Area-only conditions cannot silently filter out the full-frame candidate list.
  window.analysisUI.openLocalBatch();
  change("min_coverage","40");change("min_effective","0");change("min_overlap","12");
  change("order","coverage_desc");change("effective-status","known");
  dialog.close();
  current.region=null;
  candidates={...sample,output_scope:"images"};
  window.analysisUI.openLocalBatch();
  assert(el("min_coverage").disabled&&el("min_effective").disabled);
  assert(el("effective-status").parentElement.hidden);
  change("min_overlap","16");
  await screen();
  assert.equal(criteria.output_scope,"images");
  assert.equal(criteria.order,"score");
  assert.equal(criteria.effective_status,"all");
  assert.deepEqual(criteria.filters,{min_overlap:16});
  assert(!el("local-recommend").hidden);
  recommend={indices:[0,1]};
  await el("local-recommend").click();
  await el("local-control").click();
  assert.equal(sent.control,true);
  assert.deepEqual(sent.pairs,[{left:a,right:b},{left:b,right:c}]);
  assert(!dialog.open);
  // Keep an explicit block selection. Missing AOI must not silently clear it.
  window.productionUI.partitionScope=()=>({blocks:[1]});
  window.analysisUI.openLocalBatch();
  el("filter").onsubmit({preventDefault(){}});
  assert.match(el("message").textContent,/分块/);
  dialog.close();
  current.region={};
  window.analysisUI.openLocalBatch();
  await screen();
  assert(!("output_scope" in criteria));
  assert.deepEqual(criteria.filters,{min_overlap:16,min_coverage:40,min_effective:0});
  assert.equal(criteria.order,"coverage_desc");
  assert.equal(criteria.effective_status,"known");
  assert(!el("min_effective").disabled);
  dialog.close();
  assert.deepEqual(unexpected,[]);
  console.log("Local stage filter, recommendation, explicit batch handoff and stale picker checks passed");
})().catch(e=>{console.error(e);process.exitCode=1;});
