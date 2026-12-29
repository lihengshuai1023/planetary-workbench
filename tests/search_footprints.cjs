// Page through checked footprints independently of the 50-row results list.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const element=()=>({
  dataset:{},style:{},hidden:true,children:[],classList:{toggle(){}},querySelector(){return element();},
  append(...nodes){this.children.push(...nodes);},replaceChildren(...nodes){this.children=nodes;},
  addEventListener(){},setAttribute(){},parentElement:{addEventListener(){}}
});
const dom=new Map(),$=id=>{if(!dom.has(id))dom.set(id,element());return dom.get(id);};
const pending=[];
const editor={
  searchLayer:{getVisible:()=>true},
  setSearch(items,centers=[]){this.searchProducts=items;this.searchCenters=centers;},
  fitCenters(){this.located=this.searchCenters;},
  setAnalysis(){}
};
const scope=vm.createContext({
  document:{querySelectorAll:()=>[],addEventListener(){}},$,editor,
  window:{addEventListener(){},workbenchView:{syncLayers(){scope.window.searchWorkspace.legend();}}},
  node(tag,text){return {...element(),tag,text};},
  status(text){scope.note=text;},fail(error){throw error;},
  api(path){return new Promise((resolve,reject)=>pending.push({path,resolve,reject}));},
  onlineSession:"first",onlineBase:()=>"/"+scope.onlineSession
});
$("workspace").dataset.view="online-search-panel";
const search=fs.readFileSync("planetary_workbench/web/search.js","utf8");
vm.runInContext(search.slice(search.indexOf("function onlineScopeSupport("),search.indexOf("function sortControls(")),scope);
const free={criteria:{use_region:false}};
assert.deepEqual({...scope.onlineScopeSupport(free)},{geometry:false,analysis:false});
assert.deepEqual({...scope.onlineScopeSupport({...free,effective_key:"active"})},{geometry:false,analysis:true});
assert.deepEqual({...scope.onlineScopeSupport({...free,region_snapshot:{}})},{geometry:true,analysis:true});
vm.runInContext(fs.readFileSync("planetary_workbench/web/search_workspace.js","utf8"),scope);
const workspace=scope.window.searchWorkspace;
const flush=()=>new Promise(done=>setImmediate(done));
const page=(key,n=501,total=0)=>{
  const p=scope.onlinePage={id:scope.onlineSession,items:[],selected_count:n+total,
    footprint_summary:{key,total:n+total,available:n,center_total:total,centers:Math.min(total,500)}};
  workspace.page(p);
};
async function respond(key,offset,next_offset,n,centers=[]){
  const req=pending.shift();
  req.resolve({items:Array(n).fill({key}),centers,key,offset,next_offset});
  await flush();
}
(async()=>{
  page("a");
  page("a");
  assert.equal(pending.length,1);
  assert.equal(pending[0].path,"/first/footprints?offset=0&key=a");
  await respond("a",0,500,500);
  assert.equal(editor.searchProducts.length,0);
  assert.equal(pending[0].path,"/first/footprints?offset=500&key=a");
  await respond("a",500,null,1);
  assert.equal(editor.searchProducts.length,501);
  page("a");
  assert.equal(pending.length,0);
  const centers=Array.from({length:500},(_,i)=>({scene:"M"+i,xy:[1,-85]}));
  page("centers",0,501);
  await respond("centers",0,null,0,centers);
  assert.equal(editor.searchCenters.length,500);
  const locator=$("sq-legend").children.find(b=>b.title?.includes("不计入覆盖率"));
  assert.match(locator.children[0].children[1],/前 500 \/ 共 501/);
  locator.onclick();
  assert.match(scope.note,/已定位 前 500 \/ 共 501 景目录中心.*不计入覆盖率/);
  assert.equal(editor.located,editor.searchCenters);
  page("centers",0,501);
  assert.equal(pending.length,0);
  page("mixed",501,501);
  assert.equal(editor.searchCenters.length,0);
  await respond("mixed",0,500,500,centers);
  assert.equal(editor.searchCenters.length,0);
  await respond("mixed",500,null,1);
  assert.equal(editor.searchProducts.length,501);
  assert.equal(editor.searchCenters.length,500);
  page("missing",0,501);
  await respond("missing",0,null,0,centers.slice(1));
  assert($("sq-legend").children.some(b=>b.text?.includes("重试")));
  page("b",501,501);
  assert.equal(editor.searchProducts.length,0);
  scope.onlineSession="second";
  page("c",201);
  await respond("b",0,500,500,centers);
  assert.equal(pending.length,1);
  assert.equal(pending[0].path,"/second/footprints?offset=0&key=c");
  await respond("c",0,null,201);
  assert.equal(editor.searchProducts.length,201);
  assert.equal(editor.searchCenters.length,0);
  page("d");
  pending.shift().reject(Error("暂时不可用"));
  await flush();
  const retry=$("sq-legend").children.find(b=>b.text?.includes("重试"));
  assert(retry);
  retry.onclick();
  $("workspace").dataset.view="input-panel";
  workspace.view(false);
  await respond("d",0,500,500);
  assert.equal(pending.length,0);
  assert.equal(editor.searchProducts.length,0);
  // The same count does not make a different set of scenes safe to cache.
  Object.assign(scope,{
    current:{id:"task"},onlineBusy:false,downloadCart:{file_count:2},
    downloadManifest:{id:"saved",task_id:"task",search_id:"second"},
    manifestDifference:()=>"",smartScopeNote:()=>"",
    checkedScopeNote:(_,ids)=>ids?"":"尚未核对",
    loadOnlinePage:async()=>{scope.onlinePage={...scope.onlinePage,selection_key:"CD"};workspace.cart(2);}
  });
  scope.window.workbenchView.restoreSplit=()=>{};
  scope.onlinePage={id:"second",items:[],selected_count:2,selection_key:"AB"};
  $("workspace").dataset.view="manifest-panel";
  workspace.cart(2);
  const reply={selected_ids:["C","D"],selection_key:"CD",items:[{id:"C",scene:"C"}]};
  pending.shift().resolve(reply);await flush();
  assert.match($("manifest-scope-note").textContent,/勾选已变化/);
  assert.equal(pending.length,0,"冲突不应触发重复读取");
  await $("manifest-scope-note").children.at(-1).onclick();
  pending.shift().resolve(reply);await flush();
  assert.equal($("manifest-scope-note").hidden,true);
  $("workspace").dataset.view="online-search-panel";
  workspace.open("download");
  pending.shift().resolve({...reply,selection_key:"EF"});await flush();
  assert.equal($("sq-save").disabled,true);
  assert.equal($("sq-picks").children.at(-1).text,"刷新勾选");
  scope.onlinePage={...scope.onlinePage,selection_key:"EF",outside_selection:["E"]};
  $("sq-outside").checked=true;
  workspace.open("download");
  const outside=pending.shift();
  assert.equal(outside.path,"/second/selection-review");
  outside.reject(Object.assign(Error("勾选已变化"),{status:409}));await flush();
  assert.equal($("sq-picks").children.at(-1).text,"刷新勾选");
  console.log("Paged selection cache, selection changes, stale responses, retry and navigation passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
