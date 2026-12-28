// Offline adoption and restoration notices in the real product controls.
"use strict";
const assert=require("node:assert/strict");
class Node {
  constructor(tag){
    this.tag=tag;this.text="";this.children=[];this.classList={toggle(){}};
  }
  get textContent(){return this.text+this.children.map(c=>c.textContent).join("");}
  set textContent(text){this.text=text;this.children=[];}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;}
  setAttribute(name,value){this[name]=value;}
  focus(){document.activeElement=this;}
  all(){return [this,...this.children.flatMap(n=>n.all())];}
  querySelectorAll(){return this.all().filter(n=>n.tag==="button");}
  click(){assert(!this.disabled);return this.onclick({currentTarget:this});}
}
const root=new Node("div"),select=new Node("select");
global.document={createElement:tag=>new Node(tag)};
global.window={};global.current={id:"task",revision:1};global.dirty=global.saving=false;
global.$=key=>key==="prod-product"?root:key==="prod-runs"?select:root.all().find(n=>n.id===key);
require("../planetary_workbench/web/workflow_product.js");
function product(x,mode){
  const ids=mode==="dem"?["dem"]:["dem","mosaic"];
  return {id:x.repeat(32),title:x,mode,revision:1,hash:x.repeat(64),signature:x.repeat(64),
    attempt:1,sources:[],outputs:ids.map(id=>({id,size:8,sha256:x.repeat(64)}))};
}
const old=product("a","dem"),next=product("b","stereo_dom");
const run=v=>({...v,task_id:"task",snapshot:{options:{mode:v.mode}},status:"succeeded",
  completed:v.outputs.map(o=>({id:o.id,kind:o.id,result:{raster:{valid_pixels:1}},
    files:[{...o,role:"product",name:o.id+".tif"}]}))});
const records=[run(old),run(next)];
select.options=records.map((p,i)=>({value:p.id,dataset:{method:i?"MGM":"BM"}}));
const affected=[{id:"c".repeat(32),title:"原检验",mode:"height_check"}];
const ui=window.workflowProduct;
async function check(restore,rows){
  const before=restore?next:old,after=restore?old:next;
  const version=restore?2:1;
  const active=restore?records[0]:records[1];
  select.value=active.id;
  const versions={task_id:"task",version,ready:true,product:before,history:restore?[{version:1,...old}]:[]};
  ui.clear();ui.show(active,versions,records,()=>assert.fail("仅预览"));
  global.api=async(url,method,body)=>{
    assert.equal(body.action,"preview");
    assert.equal(body.restore,restore);
    return {receipt:"d".repeat(64),task_id:"task",revision:1,base_version:version,
      product:after,old:before,restore,affected:rows};
  };
  const trigger=restore?root.all().find(n=>n.textContent==="恢复 v1"):$("prod-product-adopt");
  await trigger.click();
  const confirm=$("prod-product-confirm");
  assert.equal(document.activeElement,confirm);
  assert.match(root.textContent,restore?/MGM · b · b+ → BM · a · a+/:/BM · a · a+ → MGM · b · b+/);
  if(rows[0].mode){
    const warn=$(confirm["aria-describedby"]);
    assert.match(warn.textContent,/旧高程检验只对应原版 DEM/);
  }else{
    assert(!confirm["aria-describedby"]);
    assert(!root.textContent.includes("旧高程检验"));
  }
  $("prod-product-back").click();
  assert(!root.textContent.includes("旧高程检验"));
  assert.equal(document.activeElement,trigger);
}
(async()=>{
  await check(null,affected);
  await check(1,affected);
  await check(null,[{id:"c".repeat(32),title:"旧格式的普通关联运行"}]);
  ui.clear();
  ui.show(records[1],{task_id:"task",version:2,ready:true,product:next,affected},records,()=>{});
  assert.match(root.textContent,/旧高程检验只对应原版 DEM/);
})().catch(e=>{console.error(e);process.exitCode=1;});
