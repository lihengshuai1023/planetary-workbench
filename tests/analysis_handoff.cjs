// Run the analysis dialog against deferred, offline service responses.
"use strict";
const assert=require("node:assert/strict");
class Element{
  constructor(tag="",text="",cls=""){
    this.tag=tag;this.textContent=text;this.cls=cls;this.children=[];this.dataset={};this.listeners={};
    this.value="";this.hidden=false;this.disabled=false;this.parentElement={parentElement:{}};
    this.classList={add(){},remove(){},toggle(){}};
    this.selectedOptions=[{textContent:"候选"}];
  }
  addEventListener(k,f){this.listeners[k]=f;}
  showModal(){this.open=true;}
  close(){this.open=false;this.listeners.close?.();}
  reset(){
    if(this===$("an-trace"))for(const [id,value] of Object.entries({az:"90",el:"15",range:"2",step:"",view:"manual"}))
      $("an-"+id).value=value;
  }
  append(...items){for(const i of items)if(i instanceof Element)i.parentElement=this;this.children.push(...items);}
  add(option){if(!this.children.length)this.selectedIndex=0;this.append(option);}
  replaceChildren(...items){this.children=[];this.append(...items);}
  setAttribute(n,v){this[n]=v;}
  removeAttribute(n){delete this[n];}
  scrollIntoView(){}
  closest(){return {};}
  getBoundingClientRect(){return {top:0,bottom:0,height:0};}
  get valueAsNumber(){return Number(this.value);}
  get rows(){return this.children;}
  get cells(){return this.children;}
  querySelectorAll(){return [];}
  querySelector(q){
    if(q.startsWith(":scope"))return $("heading");
    if(q.includes("value="))return $(this.tag+q);
    for(const n of this.children)if(n instanceof Element){
      if(q==="."+n.cls)return n;
      const found=n.querySelector(q);
      if(found)return found;
    }
    return null;
  }
  reportValidity(){return true;}
  click(){if(!this.disabled)return this.onclick?.();}
}
const fields=new Map();
function $(id){if(!fields.has(id))fields.set(id,new Element(id));return fields.get(id);}
const tick=()=>new Promise(setImmediate);
const submit=name=>$("an-"+name).onsubmit({preventDefault(){}});
const report=(task_id,id)=>({id,task_id,revision:1,created_at:"2026-01-01T00:00:00Z",grid:{resolution_m:30},
  views:[{azimuth:75,elevation:12}],combined:{total:7,clear:4,blocked:1,unknown:2},individual:[{}],
  distance_m:100,path:"/"+task_id+"/"+id+".tif"});
const task=id=>({id,revision:1,region:{},reference_dem:{}});
let history=[],posted,postResult,selectedIds=["L","R"];
const page={id:"search",area_key:"area",selection_key:"ab",selected_count:2,total_loaded:2,matched:2};
const left={id:"a",scene:"A",observed_at:"2010-01-02T00:00:00.000001+01:00"};
const right={id:"b",scene:"B",observed_at:"2010-01-01T23:00:00.000002Z"};
const pairData={source:"online",search_id:"search",revision:1,matched:1,matched_scenes:2,skipped:{},read:2,usable:2,
  selection_token:"token",region:{},items:[{left,right,terrain_ready:true,issues:[]}]};
let pairResult=pairData,proposal;
const terrainPath=()=> "tasks/"+current.id+"/analysis/terrain";
Object.assign(globalThis,{$,node:(...args)=>new Element(...args),Option:class{constructor(text,value){this.value=value;}},
  current:task("first"),onlineSession:"search",onlinePage:page,catalogPage:null,onlineBusy:false,downloadBusy:false,
  dirty:false,saving:false,selectionPending:false,afterOnlineFilter:run=>run(),onlineBase:()=>"search",
  window:{addEventListener(){},effectiveUI:{makeMap:()=>({dispose(){}})},productionUI:{pairSources:()=>({images:[],ids:[],all:2,selected:2,selectedIds})},
    pairConditions:{recommended:{},mount:()=>({fields:[],write(){},refresh(){},resetView(){}})}},
  sessionStorage:{getItem(){}},fetch:async()=>({ok:true,blob:async()=>new Blob(["image"])}),
  api:async(path,method,body)=>{
    if(path===terrainPath()){
      if(method==="POST"){posted=body;if(postResult instanceof Error)throw postResult;return postResult;}
      if(history instanceof Error)throw history;
      return history;
    }
    if(path==="tasks/"+current.id+"/analysis/pairs"&&method==="POST"){
      posted=body;
      if(pairResult instanceof Error)throw pairResult;
      return pairResult;
    }
    if(path==="search/smart")return proposal;
    if(path.endsWith("/pairs/coverage"))return {areas:{geometry:70,dem:20,unknown:30,gap:50},
      contributions:[{index:0,coverage:20}],grid:{sample_m:30,area_m2:100},pending:[]};
    if(path.startsWith("search/selection?"))return {selection_key:onlinePage.selection_key,selected_ids:["a","b"],items:[left,right],offset:0};
    throw Error("unexpected "+path);
  }});
$("an-trace").reset();
// search.js provides this shared display helper before analysis.js loads in the app.
global.observationUTC=require("node:vm").runInNewContext(
  require("node:fs").readFileSync(require.resolve("../planetary_workbench/web/search.js"),"utf8")+"\nobservationUTC",
  {window:{addEventListener(){}},document:{querySelectorAll:()=>[]},$:()=>new Element(),node:global.node});
require("../planetary_workbench/web/analysis.js");
const dialog=$("analysis-dialog");
const options=()=>$("an-history").children.map(n=>n.value);
const direction=v=>{$("an-view").value=v;$("an-view").onchange();};
(async()=>{
  // A failed history read for a new task must not let its first successful run append another task's history.
  history=[report("first","a1")];
  $("prod-terrain").click();await tick();
  assert.deepEqual(options(),["a1"]);
  $("an-range").value="17";
  dialog.close();
  current=task("second");history=Error("不可用");
  $("prod-terrain").click();await tick();
  assert.deepEqual(options(),[]);
  assert.equal($("an-range").value,"2");
  $("an-az").value="400";
  direction("online");
  assert($("an-az").disabled&&$("an-el").disabled);
  postResult=report("second","b1");submit("trace");await tick();
  assert.deepEqual(options(),["b1"]);
  assert.equal(posted.selection_key,"ab");
  assert.equal(posted.distance_m,2000);
  assert.equal($("an-map").hidden,false);
  assert($("an-az").disabled);
  direction("manual");assert(!$("an-az").disabled);
  direction("local");
  submit("trace");await tick();
  assert.deepEqual(posted.selected_ids,["L","R"]);
  assert.deepEqual(options(),["b1"]);
  direction("online");
  postResult=Object.assign(Error("检索勾选已变化"),{status:409});
  let refresh=0;
  global.loadOnlinePage=async()=>{refresh++;onlinePage.selection_key="cd";};
  submit("trace");await tick();
  assert.equal(refresh,1);
  assert.equal(posted.selection_key,"ab");
  assert.match($("an-message").textContent,/检索勾选已变化/);
  $("an-trace").oninput();
  assert.equal($("an-message").textContent,"");
  assert.match($("an-archive-label").textContent,/未重算/);
  postResult=report("second","b2");
  submit("trace");await tick();
  assert.equal(posted.selection_key,"cd");
  assert.deepEqual(options(),["b2","b1"]);
  assert.equal($("an-archive-label").textContent,"历史结果");
  dialog.close();
  // A late response cannot overwrite a reopened dialog or unlock its newer request.
  let finishOld,finishNew;
  history=new Promise(resolve=>finishOld=resolve);
  $("prod-terrain").click();
  dialog.close();
  history=new Promise(resolve=>finishNew=resolve);
  $("prod-terrain").click();
  finishOld([report("second","stale")]);await tick();
  assert.deepEqual(options(),[]);assert($("an-run").disabled);
  finishNew([report("second","b2")]);await tick();
  assert.deepEqual(options(),["b2"]);assert(!$("an-run").disabled);
  dialog.close();
  history=[];$("online-pairs").click();submit("filter");await tick();
  assert.equal($("an-list").children.length,1,$("an-message").textContent);
  // A pair acquired on the same UTC day needs both clocks even if the raw dates differ.
  const stamps=$("an-list").rows[0].cells[1].children.slice(0,2).map(line=>line.children.at(-1));
  assert.deepEqual(stamps.map(t=>t.textContent),["2010-01-01 23:00:00","2010-01-01 23:00:00"]);
  assert.deepEqual(stamps.map(t=>t.title),["2010-01-01T23:00:00.000001Z","2010-01-01T23:00:00.000002Z"]);
  $("an-selection-toggle").click();await tick();
  const checked=$("an-selection-list").rows.map(row=>row.cells[1]);
  assert.deepEqual(checked.map(t=>t.title),stamps.map(t=>t.title));
  assert.deepEqual(checked.map(t=>t.textContent),stamps.map(t=>t.textContent));
  $("an-selection-toggle").click();
  $("an-list").querySelector(".an-view").click();await tick();
  assert.match($("an-direction").textContent,/A ＋ B/);
  submit("trace");await tick();
  assert.deepEqual(posted.ids,["a","b"]);
  assert(!("selection_key" in posted));
  const changeSource=source=>{
    $("an-source").value=source;$("an-filter").oninput({target:$("an-source")});
  };
  $("an-pairs-tab").click();changeSource("local-selected");
  pairResult={...pairData,source:"local",selected_ids:selectedIds};
  submit("filter");assert.deepEqual(posted.selected_ids,["L","R"]);await tick();
  pairResult=pairData;
  $("an-terrain-tab").click();await tick();
  assert.equal($("an-view").value,"manual");
  assert.doesNotMatch($("an-direction").textContent,/A ＋ B/);
  dialog.close();
  // Reordering is cancellable. Rebuild the saved combination only from still-present pair keys.
  $("online-pairs").click();submit("filter");await tick();
  $("an-list").querySelector(".an-combine").click();await tick();
  assert(!$("an-combo-actions").hidden);
  pairResult=Error("已停止本次筛选");
  submit("filter");await tick();
  assert.match($("an-message").textContent,/已停止/);
  pairResult=pairData;
  submit("filter");await tick();
  assert.equal($("an-list").querySelector(".an-combine").textContent,"移出组合");
  assert(!$("an-combo-actions").hidden);
  // A different product of the same scene must not silently rejoin the original combination.
  const original=pairData.items[0];
  pairResult={...pairData,items:[{...original,left:{...original.left,id:"other"}}]};
  submit("filter");await tick();
  assert.equal($("an-list").querySelector(".an-combine").textContent,"加入组合");
  assert.match($("an-message").textContent,/核对组合/);
  $("an-list").querySelector(".an-combine").click();await tick();
  pairResult=Error("已停止本次筛选");submit("filter");await tick();
  dialog.close();pairResult=pairData;
  $("online-pairs").click();submit("filter");await tick();
  assert.equal($("an-list").querySelector(".an-combine").textContent,"加入组合");
  $("an-list").querySelector(".an-combine").click();await tick();
  // A proposal is tied to the task revision and search that opened this dialog.
  const groups=[{key:"A+B",scenes:["A","B"],coverage:40}],items=["A","B"].map(scene=>({scene,local:{available:true}}));
  const plan={groups,items,coverage:40,downloads:0,count:2,version:1};
  let saves=0,opened=0;
  window.selectionUI={saveProposal:async()=>{saves++;return plan;},openCombination:()=>opened++};
  global.loadCatalog=async()=>{};
  proposal={plans:[plan],options:{target:100},token:"ok"};
  $("an-combo-save").click();await tick();
  assert(!$("an-combo-apply").disabled,$("an-combo-status").textContent);
  current.revision=2;
  await $("an-combo-apply").click();
  assert.equal(saves,0);
  assert.match($("an-combo-status").textContent,/重新筛选/);
  $("an-combo-close").click();
  current.revision=1;
  $("an-combo-save").click();await tick();
  await $("an-combo-apply").click();assert.equal(saves,1);
  onlineSession="replacement";
  $("an-combo-plan").click();assert.equal(opened,0);
  assert.match($("an-combo-status").textContent,/已切换/);
  $("an-combo-close").click();
  dialog.close();
  console.log("Pair scope, cancellation and terrain history handoff checks passed");
})().catch(e=>{console.error(e);process.exitCode=1;});
