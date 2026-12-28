// The overview can only open records and forms. It may not launch or enqueue work.
"use strict";
const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path"),assert=require("node:assert/strict");
const js=fs.readFileSync(path.join(__dirname,"../planetary_workbench/web/result_refresh.js"),"utf8");
const fields={};
const node=(tag,textContent="",cls="")=>({
  tag,textContent,cls,isConnected:true,children:[],style:{},value:"",
  add(option){this.children.push(option);},
  append(...items){this.children.push(...items);},
  prepend(...items){this.children.unshift(...items);},
  replaceChildren(...items){this.children=items;},
  focus(){},setAttribute(){},scrollIntoView(){}
});
const all=root=>[root,...(root.children||[]).flatMap(all)];
const byText=(root,text)=>all(root).find(el=>el.tag==="button"&&el.textContent===text);
const $=id=>fields[id]??=node("div");
const button=(text,click,id)=>Object.assign(id?$(id):node("button"),{tag:"button",textContent:text,click});
const state={id:"test",revision:10};
const record=(id,mode,revision)=>({task_id:state.id,id,hash:"hash"+id,revision,mode,time:"2026-12-01",
  snapshot:{options:{mode},images:[{id:"A",product_id:"p"}],steps:[{id:"ortho-1",index:0}]},
  status:"succeeded",invalid_steps:{},title:mode});
const terrain=record("terrain","terrain_fusion",4),ortho=record("ortho-new","final_ortho",5);
terrain.snapshot.rework={};ortho.snapshot.refresh={};
const previous=record("ortho-old","final_ortho",2),dom=record("dom-old","dom_fusion",3);
const make=(run,items,rows)=>({mode:run===terrain?"final_ortho":"dom_fusion",items,
  overview:{revision:10,source:run,terrain,current:true,issues:[],missing:[],counts:{done:1,pending:1},rows}});
const refreshed={...previous,cameras:["a"],state:"done",parents:["terrain-old"],result:ortho,
  scope:{estimated:false,full:true,reasons:["全部分块"],affected:[0,1,12,34],recompute:4,blocks:4}};
const eligible={...dom,state:"pending",parents:[previous.id],cameras:["a"],anchor:ortho};
const rows=[refreshed,eligible];
const responses=new Map([
  [terrain.id,make(terrain,[{...refreshed,parent:"t",options:{image_ids:["A"],resolution_m:5}}],rows)],
  [ortho.id,make(ortho,[{...eligible,parent:previous.id,options:{ortho_ids:["ortho-1"],rules:[],parent_id:ortho.id}}],rows)]
]);
const requests=[],visits=[],shown=[];
let session,root;
const window={
  derivedTools:{
    button,
    field(root,key,title,options,value){
      const input=Object.assign(node("select"),{value,options});
      fields["dt-"+key]=input;root.append(input);return input;
    },
    open(run,_title,_action,build){
      root=node("div");session=build(run,root);shown.push(run.id);session.changed?.();
      $("dt-dialog").open=true;session.opened?.();
    },
    close(){$("dt-dialog").open=false;},
    reset(){session.changed();}
  },
  productionUI:{async showRun(id){visits.push(id);return [terrain,ortho,previous,dom].find(r=>r.id===id);}}
};
const ctx=vm.createContext({window,$,node,Option:class{constructor(name,value){this.value=value;this.label=name;}},
  current:state,fail:assert.fail,api:async(url,verb,data)=>{
    const parts=url.split("/");
    assert.equal(parts.at(-1),"downstream");assert.equal(verb,"POST");assert.equal(data.overview,true);
    requests.push(parts[3]);return responses.get(parts[3]);
  }
});
vm.runInContext(js,ctx);
(async()=>{
  window.resultRefresh.actions(terrain,false);
  await $("dt-refresh").click();
  assert.deepEqual(shown,[terrain.id]);
  assert.equal(session.ids().length,0,"a completed item must not be selected automatically");
  assert.ok(all(root).some(r=>r.textContent?.includes("全部分块")));
  assert.ok(byText(root,"查看新版 ortho-ne"));
  byText(root,"核对更新DOM").click();await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(shown,[terrain.id,ortho.id]);
  assert.deepEqual(visits,[ortho.id]);
  assert.equal($("dt-prior").value,dom.id);
  assert.equal(session.read().refresh.id,dom.id);
  assert.equal(session.read().parent_id,ortho.id);
  assert.deepEqual(requests,[terrain.id,ortho.id]);
  responses.get(terrain.id).overview.revision--;
  await $("dt-refresh").click();
  assert.equal(shown.length,2,"an older response must not replace the open form");
  responses.set(terrain.id,make(terrain,[],[{...eligible,state:"blocked",reason:"原版已变化"}]));
  await $("dt-refresh").click();
  assert.equal($("dt-check").hidden,true);
  assert.equal(byText(root,"核对更新DOM"),undefined);
})().catch(e=>{console.error(e);process.exitCode=1;});
