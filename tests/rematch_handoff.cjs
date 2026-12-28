// Result-map handoff into the real rematch form. Requests never launch a worker.
"use strict";
const assert=require("node:assert/strict");
const fields=new Map();
class Item {
  constructor(name,text=""){Object.assign(this,{name,text,children:[],value:"",dataset:{},isConnected:true,disabled:false});}
  set id(v){fields.set(v,this);}
  get textContent(){return this.text+this.children.map(v=>v.textContent).join("");}
  set textContent(v){this.text=v;this.children=[];}
  get options(){return this.children;}
  get selectedOptions(){return this.children.filter(o=>o.value===this.value);}
  get validity(){return {valid:!this.error&&(!this.required||!!this.value)};}
  get valueAsNumber(){return Number(this.value);}
  get nested(){return this.children.flatMap(c=>[c,...c.nested]);}
  setCustomValidity(text){this.error=text;}
  add(o){this.append(o);}
  append(...items){
    if(this.name==="select"&&!this.children.length)this.value=items[0]?.value||"";
    this.children.push(...items);
  }
  replaceChildren(...items){this.children=[];this.append(...items);}
  querySelectorAll(key){return key==="[data-key]"?this.nested.filter(o=>o.dataset.key):[];}
  setAttribute(){}scrollIntoView(){}focus(){}before(){}
  dispatchEvent(e){this["on"+e.type]?.();}
}
global.node=(tag,text)=>new Item(tag,text);
global.Option=class extends Item{constructor(text,value){super("option",text);this.value=value;}};
global.document={createTextNode:text=>node("text",text)};
global.$=id=>{if(!fields.has(id))fields.set(id,node("section"));return fields.get(id);};
global.window={resultPairReview:{windowCard:()=>null,card:(s,t,data,repair)=>repair([1,2,3,4],"测试位置",true)}};
require("../planetary_workbench/web/trials.js");
require("../planetary_workbench/web/result_rework.js");
const el=k=>$("rv-"+k);
const noop=()=>{};
const tools={valid:()=>true,el,fmt:String,sidebar:noop,notify:noop,features:noop};
const snap={groups:[{indices:[0,1],sensor:"shadowcam",number:1,id:"p"}],images:[{product_id:"a"},{product_id:"b"}],
            options:{mode:"terrain_fusion"},steps:[]};
const s={task:"a",layer:{role:"product",step:"merged"},run:{id:"run",status:"succeeded",completed:[],snapshot:snap},
         grid:{width:32,height:32},issues:{},query:0};
const def={name:"custom_matcher",spec_id:"v1",title:"program",program:"/local/demo",fields:[{name:"B",type:"integer",preset:5}]};
const requests=[];
const edits={records:[{id:"op",window:[1,2,3,4],action:"revoke",sensor:"shadowcam",reason:"本地理由"}],prior:[]};
global.api=async(path,verb,opts)=>{
  if(path.endsWith("/view/layers"))return {run:"next",version:"verified",revision:3,invalid:[]};
  if(path.endsWith("/dense-matchers"))return [def];
  assert.equal(path,"tasks/a/production/plan");
  requests.push(opts);
  const r=opts.rematch,q={budget:{estimated_bytes:1024},warnings:[]};
  if(r){
    q.rematch={core:r.window,locate:r.window,reused:[]};
    if(r.id==="fixed")Object.assign(q.rematch,{source:{edits},edit_preview:[{overlap:true,halo:6}]});
    if(r.map_spacing_m)q.rematch.projection={grid:{width:4,height:4,resolution_m:r.map_spacing_m},reference:{name:"fixture"}};
    if(r.custom_match)q.matcher={title:def.title,lr_px:r.custom_match.lr_px,argv:["demo","A","B"]};
  }
  return {snapshot:q,runnable:true};
};
(async()=>{
  window.resultRework.install(s,tools);
  s.pairReview({});
  const form=el("readout").children[0],method=el("match-method"),action=el("fix-mode");
  const change=(input,value)=>{input.value=value;input.onchange?.();form.onchange();};
  const submit=async()=>{
    await form.onsubmit({preventDefault:noop});
    assert.ok(!el("fix-start").disabled,form.textContent);
    return requests.at(-1);
  };
  change(method,"map_bm");
  el("match-spacing").value=1.5;
  assert.equal((await submit()).rematch.map_spacing_m,1.5);
  assert.match(form.textContent,/fixture/);
  change(method,"custom");
  assert.ok(el("fix-start").disabled&&el("match-spacing").disabled);
  await Promise.resolve();
  change(el("match-custom"),def.name);
  el("match-lr").value=1.75;
  const param=form.querySelectorAll("[data-key]")[0];param.value="7";
  const custom=(await submit()).rematch;
  assert.deepEqual(custom.custom_match,{name:def.name,spec_id:"v1",lr_px:1.75,params:{B:"7"}});
  assert.equal(custom.map_spacing_m,undefined);
  assert.match(form.textContent,/可信的本地程序/);
  change(action,"baseline");
  assert.ok(method.disabled);
  assert.equal((await submit()).rematch,undefined);
  change(action,"holes");change(method,"local_mgm");
  assert.equal((await submit()).rematch.custom_match,undefined);
  def.spec_id="v2";
  const row=el("fix-history").children.find(item=>item.textContent.includes("program"));
  row.nested.find(i=>i.textContent==="恢复参数").onclick();
  await Promise.resolve();
  assert.ok(el("fix-start").disabled);
  assert.equal(el("match-custom").value,"");
  assert.match(form.textContent,/原程序已修改/);

  // The edited parent, never its unedited ancestor, is the map comparison
  // and the source of the new rematch. Carry no rework options to the plan.
  const fixed={...s,book:{version:"origin"},run:{...s.run,id:"fixed",snapshot:{...snap,
    rework:{},options:{mode:"terrain_fusion",rework:{action:"revoke"}}}}};
  window.resultRework.install(fixed,tools);
  fixed.pairReview({});
  const revised=el("readout").children[0];
  await revised.onsubmit({preventDefault:noop});
  assert.equal(requests.at(-1).rematch.id,"fixed");
  assert.equal(requests.at(-1).rework,undefined);
  assert.match(revised.textContent,/本地理由/);
  assert.match(revised.textContent,/与本对范围或支撑邻域相交 1 次/);
  assert.equal(el("fix-mode").options.some(o=>o.value==="baseline"),false);

  global.current={id:"a"};
  let shown;
  window.resultView={canClose:()=>true,show:(...args)=>{shown=args;}};
  const box=node("div"),grid={extent:[-10,-10,22,22],resolution_m:1};
  const next={id:"next",task_id:"a",snapshot:{...snap,revision:3,grids:{output:grid},
    rematch:{group:0,name:"BM",generation:1,source:{id:"fixed",edits}}}};
  const result={rematch_delta:{stereo:{},product:{}},rematch_edits:{pending:2,kept:1,
    rows:[{id:"op",pending:2,kept:1,issues:[{code:5,first:[2,3],count:2,window:[2,3,1,2]}]}]}};
  window.resultRework.report(next,{id:"merged",result},box);
  const locate=box.nested.find(a=>a.name==="button"&&a.textContent.includes("邻域依据变化"));
  await locate.onclick();
  assert.equal(shown[1],"merged/product");
  assert.equal(shown[2].version,"verified");
  assert.deepEqual(shown[2].window,[2,3,1,2]);
  assert.deepEqual(shown[2].point,[-7.5,18.5]);
  console.log("rematch handoff checks passed");
})().catch(e=>{console.error(e);process.exitCode=1;});
