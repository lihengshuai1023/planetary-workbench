// In-memory DOM with one ordinary pending file and two saved independent lists.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const elements=new Map();
function node(tag,textContent=""){
  return {tag,textContent,children:[],dataset:{},value:"",classList:{add(){},toggle(){},remove(){}},
    append(...items){this.children.push(...items);},replaceChildren(...items){this.children=items;},
    addEventListener(k,f){this["on"+k]=f;},setAttribute(k,v){this[k]=v;},
    focus(){this.focused=true;},showModal(){this.open=true;},close(){this.open=false;this.onclose?.();}};
}
function $(id){
  if(!elements.has(id))elements.set(id,node(id));
  return elements.get(id);
}
const file=id=>({filename:id+".cub",id,role:"raw",bytes:100});
const cart={files:[file("other")],revision:17,file_count:1,groups:{},known_bytes:100,unknown_size_count:0};
const manifests=["latest","earlier"].map((id,i)=>({...cart,id,files:[file(id)],created_at:"2026-12-23",
  task_id:"task",search_id:"session",series:{number:2-i,count:2,first:2-i,last:2-i,variant:"raw"}}));
async function api(url){
  if(url==="/download-cart")return structuredClone(cart);
  if(url==="/manifests")return manifests.map(({id,series})=>({id,part:series.number,parts:series.count}));
  const manifest=manifests.find(m=>url==="/manifest?id="+m.id);
  assert.ok(manifest,"Unexpected API call "+url);
  return structuredClone(manifest);
}
const choices=()=>$("transfer-choices").children.map(row=>row.children[0].children[0]);
const context=vm.createContext({$,node,api,current:{id:"task"},onlineSession:"session",onlinePage:{selected_count:2},
  onlineBase:()=>"",onlineBusy:false,localLink:()=>null,showLocalManifest(){},fail(e){throw e;},
  document:{querySelectorAll:q=>q==="#transfer-choices input:checked"?choices().filter(c=>c.checked):[]},
  window:{workbenchView:{cartChanged(){},show(){}},addEventListener(){}}});
const run=code=>vm.runInContext(code,context);
for(const file of ["files","batch","transfers"])run(fs.readFileSync("planetary_workbench/web/"+file+".js","utf8"));
function inspect(id,n,checked){
  $("transfer-target").focused=false;
  $("transfer-open").onclick();
  assert.match($("transfer-plan").textContent,new RegExp("分批 "+n+"/2 .*EDR"));
  assert.deepEqual(choices().map(b=>[b.value,b.checked]),[[id,checked]]);
  assert.equal($("transfer-start").disabled,!checked);
  assert.equal($("transfer-target").value,checked?"/working":"");
  assert.equal($("transfer-target").focused,!checked);
  $("transfer-dialog").close();
}
(async()=>{
  $("download-target").value="/working";
  await run("loadDownloadPreparation()");
  inspect("latest",2,false);
  $("batch-dialog").showModal();
  run('batchPlan={task:"task",search:"session",epoch:downloadEpoch};receiptButton(batchPlan,{id:"earlier",number:1})');
  await $("batch-receipts").children[0].onclick();
  inspect("earlier",1,true);
  await run('loadDownloadPreparation("earlier")');
  inspect("earlier",1,false);
  $("download-history").value="latest";
  await $("download-history").onchange();
  inspect("latest",2,true);
  run("renderDownloadCart({...downloadCart,revision:18})");
  inspect("latest",2,false);
  // Independent smart lists must not inherit selections on automatic recovery.
  Object.assign(manifests[0],{series:null,independent:true,smart_selection:true,scene_count:1});
  await run("loadDownloadManifest('latest')");
  assert.match(run('manifestDifference(downloadManifest)'),/独立选片/);
  run("selectSeries(downloadManifest)");
  assert.equal(run("manifestDifference(downloadManifest)"),"");
  assert.match(run("smartScopeNote(downloadManifest)"),/仅包含本份/);
  run("renderDownloadCart({...downloadCart,revision:19})");
  assert.match(run("manifestDifference(downloadManifest)"),/独立选片/);
  console.log("分批清单自动恢复、逐份打开、显式切换历史、智能独立清单和普通待选变化均通过");
})().catch(e=>{console.error(e);process.exitCode=1;});
