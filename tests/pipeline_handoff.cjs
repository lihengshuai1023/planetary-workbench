"use strict";
// 联测真实流程组件。只替代 DOM、绘制表单和本地接口，不会提交运行或访问文件。
const assert=require("node:assert/strict");
const elements=new Map();
class Control {
  constructor(tagName="",textContent="",className=""){
    Object.assign(this,{tagName,textContent,className,children:[],value:"",dataset:{},hidden:false,open:false,isConnected:true});
    this.classList={add(){},toggle(){},remove(){}};
    this.style={setProperty(){}};
  }
  set id(name){this.key=name;elements.set(name,this);}
  get id(){return this.key;}
  get firstChild(){return this.children[0];}
  click(){if(!this.disabled)return this.onclick?.({});}
  get firstElementChild(){return this.children[0];}
  get lastChild(){return this.children.at(-1);}
  append(...kids){for(const k of kids)this.children.push(...(k?.tagName==="fragment"?k.children:[k]));}
  prepend(...kids){this.children.unshift(...kids);}
  insertBefore(kid,before){this.children.splice(this.children.indexOf(before),0,kid);}
  replaceChildren(...kids){this.children=[];this.append(...kids);}
  add(kid){this.append(kid);}
  addEventListener(){}
  focus(){document.activeElement=this;}
  setAttribute(){}
  scrollIntoView(){}
  showModal(){this.open=true;}
  close(){this.open=false;}
  querySelectorAll(q){return this.children.flatMap(k=>[...([k.tagName,"."+k.className.split(" ")[0]].includes(q)?[k]:[]),...k.querySelectorAll(q)]);}
  querySelector(q){return this.querySelectorAll(q)[0]||(["div",".pipeline-add-row"].includes(q)?new Control("div"):null);}
}
global.window={};
global.document={body:new Control("body"),createDocumentFragment:()=>new Control("fragment")};
global.ResizeObserver=class {observe(){}};
global.requestAnimationFrame=()=>1;
global.cancelAnimationFrame=()=>{};
global.node=(...args)=>new Control(...args);
global.humanBytes=String;
global.$=name=>{
  if(!elements.has(name))elements.set(name,new Control());
  return elements.get(name);
};
global.current={id:"task"};
global.confirm=()=>true;
const button=(label,fn,cls)=>Object.assign(node("button",label,cls),{onclick:fn});
const option=(value,label)=>Object.assign(node("option",label),{value});
for(const file of ["pipeline_inputs","pipeline_fields","pipeline_scope","pipeline_graph","pipeline_exchange","pipelines"])
  require("../planetary_workbench/web/"+file+".js");
const drawFields=window.drawPipelineFields;
window.drawPipelineFields=()=>{};
const recipe={title:"两步",steps:[1,2].map(i=>({name:"crop",bindings:{FROM:{kind:"each"}},params:{SAMPLE:String(i)}}))};
const def={name:"crop",runnable:true,parameters:[{name:"FROM",mode:"input",required:true},{name:"SAMPLE",mode:"value"}]};
const inputs=ids=>ids.map(id=>({id,size:1,path:"/"+id+".cub"}));
const previews=[],attemptedStarts=[];
let delayedPreview=null;
let library=inputs(["a","b","c"]);
let history=[];
let pendingDetail=null,saved=null,catalog=null;
let imported=recipe;
const paths=[];
async function request(url,body){
  if(body?.path)paths.push(body.path);
  if(url==="pipelines/write-file")return {path:body.path};
  if(url==="pipelines/save")return saved={...body,id:"saved",version:1,recipe:JSON.parse(JSON.stringify(body.recipe))};
  if(url==="pipelines/import")return catalog;
  if(url==="pipelines/read-file")return {source:{path:body.path,sha256:"sample"},files:[],warnings:[],fragments:[],recipe:imported};
  if(url==="detail/crop")return pendingDetail||def;
  if(url==="pipelines/start"){
    attemptedStarts.push(JSON.parse(JSON.stringify(body)));
    throw Error("测试拦截运行，不实际执行");
  }
  if(url==="pipelines/preview"){
    previews.push(JSON.parse(JSON.stringify(body)));
    if(delayedPreview)await delayedPreview;
    return {steps:[],token:"checked",inputs:body.ids,bytes:0};
  }
  throw Error("不允许的请求 "+url);
}
const editor=window.createPipelineEditor({request,button,option,getInputs:()=>library,getRuns:()=>history,
  activate(){editor.hide();},refreshInputs:rows=>{library=rows;}});
const mode=value=>{$("ps-mode").value=value;$("ps-mode").onchange();};
async function check(expected){
  const before=previews.length;
  click("pipeline-preview");await flush();
  assert.equal(previews.length,before+1);
  assert.deepEqual(previews.at(-1).steps,expected);
}
function reopen(rows){
  editor.hide();editor.reset("task",[def],rows);editor.reopen();
  return flush();
}
const run={recipe,input_ids:["a","b","c"],requested_steps:[1]};
const click=id=>$(id).onclick();
const flush=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  const root=new Control("div"),step={name:"local",bindings:{},params:{AUX:"/配套文件 "}};
  const definition={parameters:[{name:"CSV_DIR",mode:"directory"},{name:"AUX",mode:"file"}]};
  drawFields({root,definition,step,index:0,steps:[step],definitions:[definition],button,option,changed(){}});
  const pathControls=root.querySelectorAll("input").filter(n=>n.dataset.localPath);
  assert.equal(pathControls.length,2);
  for(const input of pathControls){
    input.value=input.id?"/文件夹 ":"/配套文件名 ";input.oninput();
  }
  assert.deepEqual(step.params,{AUX:"/配套文件名 ",CSV_DIR:"/文件夹 "});
  const readOnly={...def,runnable:false};
  editor.reset("task",[readOnly],[]);await click("pipeline-new");
  assert.match($("pipeline-help").textContent,/基础配置.*自定义/);
  assert.doesNotMatch($("pipeline-next").textContent,/添加步骤/);
  assert($("pipeline-graph").disabled&&$("pipeline-search").disabled&&$("pipeline-add").disabled);
  click("pipeline-import-open");
  const hint=()=>$("pipeline-inputs").querySelector("small").textContent;
  assert.match(hint(),/接入可运行命令/);
  assert($("pipeline-import-run").disabled);
  const cancelInput=id=>{
    const cancel=$("pipeline-inputs").children.find(box=>!box.hidden&&box.className==="pi-box")
      .querySelectorAll("button").find(b=>b.textContent==="取消");
    cancel.focus();cancel.click();
    assert.equal(document.activeElement,$(id));
  };
  cancelInput("pipeline-import-open");
  click("pipeline-choose");cancelInput("pipeline-choose");
  pendingDetail=readOnly;await editor.reuse({recipe,input_ids:[]});pendingDetail=null;
  assert(!$("pipeline-graph").disabled);assert.match(hint(),/不可用步骤/);
  editor.hide();
  editor.reset("task",[def],[]);
  await click("pipeline-new");
  assert(!$("pipeline-search").disabled);
  $("pipeline-search").value="不存在";$("pipeline-search").oninput();
  assert.match($("pipeline-next").textContent,/清空命令搜索/);
  history=[{...run,engine:"pipeline",status:"failed",id:"failed",step_numbers:[1,2],step:2,completed_steps:1}];
  await editor.reuse(run);
  // 后台产物加入可选目录时，不重置当前筛选、待确认的勾选或流程输入。
  click("pipeline-choose");
  const filters=$("pipeline-picker-search"),choices=()=>$("pipeline-picker-list").querySelectorAll("input");
  choices()[1].checked=false;choices()[1].onchange();
  filters.value=".cub";filters.oninput();
  library=inputs(["a","b","c","new"]);
  editor.refreshAvailable();
  assert.equal(filters.value,".cub");
  assert.deepEqual(choices().map(c=>c.checked),[true,false,true,false]);
  assert.deepEqual(editor.inputIDs(),["a","b","c"]);
  cancelInput("pipeline-choose");
  click("pipeline-import-open");$("pipeline-path").value="/待导入";
  library=inputs(["a","b","c"]);editor.refreshAvailable();
  assert.equal($("pipeline-path").value,"/待导入");
  cancelInput("pipeline-import-open");
  // 失败记录复用后，流程图取消、撤销和列表撤销都要保持部分范围和断点状态。
  await check([1]);
  click("pipeline-graph");click("pg-cancel");
  await check([1]);
  assert.match($("pipeline-steps").querySelectorAll(".ps-status")[1].textContent,/执行失败/);
  click("pipeline-graph");click("pipeline-down");click("pg-undo");click("pg-done");
  await check([1]);
  $("pipeline-steps").children[0].lastChild.click();
  click("pipeline-undo-remove");await check([1]);
  click("ps-clear");assert.equal($("pipeline-preview").disabled,true);
  click("pipeline-graph");click("pg-cancel");
  assert.equal($("pipeline-preview").disabled,true);
  mode("to");click("pipeline-graph");click("pg-cancel");
  assert.equal($("ps-mode").value,"to");await check([0]);
  // A 正在连线时移到 B 后面，不能继续把原序号上的 B 接给 C。
  def.parameters.push({name:"TO",mode:"output",required:true,type:"cube"});
  const three=["A.cub","B.cub","C.cub"].map(TO=>({name:"crop",bindings:{FROM:{kind:"each"}},params:{TO}}));
  const link=i=>$("pg-nodes").children[i+1].querySelector(".pg-link").click();
  const picks=()=>$("pipeline-steps").children.flatMap((chip,i)=>chip.firstChild.checked?[i]:[]);
  await editor.reuse({...run,recipe:{title:"重排",steps:three}});
  await check([1]);
  click("pipeline-graph");link(0);click("pipeline-down");
  assert.equal($("pg-wire").hidden,true);assert.match($("pg-note").textContent,/取消.*连线/);
  assert.equal($("pipeline-start").disabled,true);assert.deepEqual(picks(),[0]);
  click("pg-undo");assert.deepEqual(picks(),[1]);
  click("pg-redo");assert.deepEqual(picks(),[0]);
  link(1);link(2);assert.match($("pg-channel").children[0].textContent,/A\.cub/);
  click("pg-apply");click("pg-done");await check([0]);
  assert.deepEqual(previews.at(-1).recipe.steps[2].bindings.FROM,{kind:"step",step:1,output:"A.cub"});
  $("pipeline-steps").children[0].lastChild.click();
  assert.equal($("ps-mode").value,"picked");
  assert.equal($("pipeline-preview").disabled,true,"移除唯一勾选的步骤不能自动扩大到全流程");
  click("pipeline-undo-remove");await check([0]);
  click("ps-clear");$("pipeline-steps").children[0].lastChild.click();
  assert.equal($("pipeline-steps").children.length,2);
  assert.equal($("pipeline-preview").disabled,true,"主动清空后编辑步骤不应扩大范围");
  click("pipeline-undo-remove");assert.deepEqual(picks(),[]);
  await editor.reuse({...run,recipe:{title:"相对选步",steps:three},requested_steps:null});
  mode("to");click("pipeline-down");await check([1]);
  assert.equal(previews.at(-1).recipe.steps[1].params.TO,"A.cub");
  await editor.reuse({...run,recipe:{title:"插入",steps:three}});
  $("pipeline-command").value="crop";await click("pipeline-insert");await check([2]);
  assert.equal(previews.at(-1).recipe.steps[2].params.TO,"B.cub");
  // 两个完全相同的步骤互换，只改了执行范围。此时仍须可以撤销。
  await editor.reuse({...run,recipe:{title:"同名",steps:[three[0],three[0]]}});
  click("pipeline-graph");click("pipeline-down");assert.deepEqual(picks(),[0]);
  click("pg-undo");assert.deepEqual(picks(),[1]);click("pg-done");
  def.parameters.pop();
  const unknown={...recipe.steps[0],params:{LEGACY:"old"}};
  await editor.reuse({...run,recipe:{...recipe,steps:[unknown,recipe.steps[1]]}});
  $("pwf-repair").querySelector("button").click();await flush();
  await check([1]);assert.deepEqual(previews.at(-1).recipe.steps[0].params,{});

  // 历史缺位、导入中目录变化，保留其余影像的位置。主动重选后才可检查。
  library=inputs(["c","b"]);
  const fixed={name:"crop",params:{},bindings:{FROM:{kind:"input",index:0}}};
  await editor.reuse({...run,recipe:{title:"固定输入",steps:[fixed]},requested_steps:[0]});
  const order=()=>$("pipeline-input-list").children.map(row=>row.dataset.id);
  assert.deepEqual(order(),["a","b","c"]);assert.deepEqual(editor.inputIDs(),["b","c"]);
  assert.match($("pipeline-next").textContent,/第 1 份输入已移除/);
  assert.equal($("pipeline-preview").disabled,true);
  const count=previews.length;
  click("pipeline-preview");await flush();assert.equal(previews.length,count);
  click("pipeline-choose");click("pipeline-picker-apply");await check([0]);
  assert.deepEqual(previews.at(-1).ids,["b","c"]);
  catalog={inputs:inputs(["c","d"]),ids:["d"],message:"已导入"};
  click("pipeline-import-open");$("pipeline-path").value="/不同的目录 ";await click("pipeline-import");
  assert.equal(paths.at(-1),"/不同的目录 ");
  assert.deepEqual(order(),["b","c","d"]);assert.equal($("pipeline-preview").disabled,true);
  assert.equal($("pipeline-queue").disabled,true);
  library=inputs(["b","c","d"]);editor.refreshFiles();
  await check([0]);assert.deepEqual(previews.at(-1).ids,["b","c","d"]);

  // 快速导入后，另一项登记回执刷新了本地目录。过期检查不得触发自动提交。
  await editor.reuse({...run,input_ids:[],requested_steps:null});
  click("pipeline-save");await flush();
  let release;
  delayedPreview=new Promise(resolve=>{release=resolve;});
  catalog={inputs:inputs(["quick"]),ids:["quick"],message:"已导入"};
  click("pipeline-import-open");$("pipeline-path").value="/synthetic.cub";$("pipeline-path").oninput();
  await click("pipeline-import-run");await flush();
  assert.deepEqual(previews.at(-1).ids,["quick"]);
  library=[];editor.refreshFiles();release();await flush();delayedPreview=null;
  assert.deepEqual(attemptedStarts,[]);
  assert.equal($("pipeline-start").disabled,true);assert.equal($("pipeline-queue").disabled,true);
  assert.match($("pipeline-note").textContent,/旧检查已失效/);
  library=inputs(["quick"]);editor.refreshFiles();await check(undefined);

  library=inputs(Array.from({length:257},(_,i)=>String(i))).map(item=>({...item,selected:true}));
  await editor.reuse({...run,input_ids:[]});click("pipeline-load-selected");
  assert.equal($("pipeline-preview").disabled,true);assert.match($("pipeline-next").textContent,/256/);
  click("pipeline-choose");$("pipeline-picker-list").children[0].firstChild.checked=false;
  $("pipeline-picker-list").children[0].firstChild.onchange();
  click("pipeline-picker-apply");await check([1]);assert.equal(previews.at(-1).ids.length,256);

  // 移除最后一步后，应用到流程的变量仍属于尚未保存的草稿。
  await click("pipeline-new");
  editor.append(def,{SAMPLE:"1"});assert.equal($("ps-toolbar").hidden,false);
  click("pwf-variables");click("pwf-add-common");
  for(const [id,value] of [["var","OFFSET"],["val","4"]]){
    const field=$("pwf-"+id+"-pwf-common-0");field.value=value;field.oninput();
  }
  click("pwf-apply-vars");$("pipeline-steps").children[0].lastChild.click();
  assert.equal(editor.unsaved(),true);
  global.confirm=()=>false;
  assert.equal(await click("pipeline-new"),false);
  global.confirm=()=>true;

  // 同一模板在别处更新，空闲时载入新版，有本地编辑、输入或选步时另存独立草稿。
  await editor.reuse({...run,input_ids:[],requested_steps:null});await click("pipeline-save");
  const v2={...saved,version:2,recipe:{title:"新版",steps:[fixed]}};
  await reopen([v2]);
  assert.equal($("pipeline-title").value,"新版");assert.equal(editor.unsaved(),false);
  await check(undefined);assert.deepEqual(previews.at(-1).recipe,v2.recipe);
  mode("one");
  const v3={...v2,version:3,recipe:{...recipe,title:"新版"}};
  await reopen([v3]);
  assert.equal(editor.unsaved(),true);assert.equal($("pipeline-list").children.length,2);
  await check([0]);assert.deepEqual(previews.at(-1).recipe.steps,[fixed]);
  $("pipeline-list").children[1].firstElementChild.click();await flush();await check(undefined);
  assert.deepEqual(previews.at(-1).recipe,v3.recipe);
  $("pipeline-title").value="本人修改";$("pipeline-title").oninput();
  await reopen([]);assert.equal(editor.unsaved(),true);assert.equal($("pipeline-title").value,"本人修改");

  // 标准流程中的专用求解器与一般缺环境、可执行的控制网文件命令要分开。
  let offered,cleared=false;
  window.jointUI={offer:ref=>{offered=ref;return false;},clearOffer:()=>{cleared=true;},hasValues:()=>true};
  const dedicated={name:"jigsaw",bindings:{},params:{MAXITS:"25",TWIST:"no"}};
  imported={title:"核对平差",steps:[dedicated]};
  click("pwf-import");$("pwf-source").value="/synthetic.json";await click("pwf-read");
  await $("pwf-content").querySelector("button").click();
  const route=$("pwf-repair").querySelector("button");
  assert.match($("pipeline-note").textContent,/控制网/);
  assert.doesNotMatch($("pipeline-note").textContent,/基础配置|移除/);
  assert.match($("pipeline-steps").querySelector(".ps-status").textContent,/控制网/);
  assert($("pipeline-save").disabled);assert.match($("pipeline-help").textContent,/导出流程/);
  assert(!$("pwf-export").disabled);
  assert.equal(document.activeElement,route);
  assert.match(route.textContent,/联合平差/);route.click();
  assert.deepEqual(offered.params,dedicated.params);
  assert(editor.visible()&&editor.unsaved());
  const before=previews.length;
  click("pipeline-preview");await flush();
  assert.equal(previews.length,before);assert.equal(document.activeElement,route);
  await editor.reuse({recipe:{title:"分步检查",steps:[fixed,dedicated]},input_ids:["0"],requested_steps:[0]});
  await check([0]);
  await editor.reuse({recipe:{title:"未安装",steps:[{...dedicated,name:"cnetcheck"}]},input_ids:[]});
  assert.doesNotMatch($("pipeline-note").textContent,/专用|联合平差/);
  assert(!$("pipeline-save").disabled);
  imported=recipe;

  click("pwf-export");$("pwf-directory").value="/导出 ";
  $("pwf-format").value="recipe";
  const pathCount=paths.length;
  for(const name of ["同名.json "," 同名.json","上级/同名.json"]){
    $("pwf-filename").value=name;await click("pwf-write");
    assert.equal(paths.length,pathCount,"不能改写或拼接文件名 "+name);
  }
  $("pwf-filename").value="试验 流程.json";await click("pwf-write");
  assert.equal(paths.at(-1),"/导出 /试验 流程.json");
  click("pwf-close");
  click("pwf-import");$("pwf-source").value="/同名.json ";await click("pwf-read");
  assert.equal(paths.length,pathCount+1,"不能打开去掉末尾空格的同名文件");
  click("pwf-close");

  // 旧任务的命令详情晚到，不能关掉新任务的导入窗口。
  click("pwf-import");$("pwf-source").value="/synthetic.json";await click("pwf-read");
  let finish;
  pendingDetail=new Promise(resolve=>{finish=resolve;});
  const loading=$("pwf-content").querySelector("button").click();
  editor.hide();editor.close();
  current.id="new";editor.reset("new",[def],[]);
  assert(cleared);
  click("pwf-import");$("pwf-source").value="/other.json";
  finish(def);await loading;
  assert.equal($("pwf-dialog").open,true);assert.equal($("pwf-source").value,"/other.json");
})().catch(error=>{console.error(error);process.exitCode=1;});
