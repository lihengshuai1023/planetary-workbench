// Page through checked footprints independently of the 50-row results list.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const element=()=>({
  dataset:{},style:{},hidden:true,children:[],querySelector(){return element();},
  append(...nodes){this.children.push(...nodes);},replaceChildren(...nodes){this.children=nodes;},
  addEventListener(){},setAttribute(){},parentElement:{addEventListener(){}}
});
const dom=new Map(),$=id=>{if(!dom.has(id))dom.set(id,element());return dom.get(id);};
const pending=[];
const editor={
  searchLayer:{getVisible:()=>true},
  setSearch(items){this.searchProducts=items;},
  setAnalysis(){}
};
const scope=vm.createContext({
  document:{querySelectorAll:()=>[],addEventListener(){}},$,editor,
  window:{workbenchView:{syncLayers(){scope.window.searchWorkspace.legend();}}},
  node(tag,text){return {...element(),tag,text};},
  api(path){return new Promise((resolve,reject)=>pending.push({path,resolve,reject}));},
  onlineSession:"first",onlineBase:()=>"/"+scope.onlineSession
});
$("workspace").dataset.view="online-search-panel";
vm.runInContext(fs.readFileSync("planetary_workbench/web/search_workspace.js","utf8"),scope);
const workspace=scope.window.searchWorkspace;
const flush=()=>new Promise(done=>setImmediate(done));
const page=(key,n=501)=>{
  const p=scope.onlinePage={id:scope.onlineSession,items:[],selected_count:n,
    footprint_summary:{key,total:n,available:n}};
  workspace.page(p);
};
async function respond(key,offset,next_offset,n){
  const req=pending.shift();
  req.resolve({items:Array(n).fill({key}),key,offset,next_offset});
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
  page("b");
  assert.equal(editor.searchProducts.length,0);
  scope.onlineSession="second";
  page("c",201);
  await respond("b",0,500,500);
  assert.equal(pending.length,1);
  assert.equal(pending[0].path,"/second/footprints?offset=0&key=c");
  await respond("c",0,null,201);
  assert.equal(editor.searchProducts.length,201);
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
  console.log("Paged selection cache, selection changes, stale responses, retry and navigation passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
