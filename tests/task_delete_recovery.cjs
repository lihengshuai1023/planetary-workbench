// 临时内存任务库。核对失败回执、过期对话框和跨窗口移除后的按钮。
"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const source=fs.readFileSync("planetary_workbench/web/task_delete.js","utf8");
class Element{
  constructor(text=""){this.textContent=text;this.children=[];this.classList={toggle(){}};}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;}
  addEventListener(){}
  setAttribute(){}
  querySelector(){return new Element();}
  querySelectorAll(){return [];}
  showModal(){this.open=true;}
  close(){this.open=false;}
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const currentItem={name:"同名",task_id:"abcd1234-other",moved_count:2,moved_bytes:5,
                   deleted_at:"2026-12-26T01:02:03Z",can_purge:true,state:"ready"};
const {name,task_id:id}=currentItem;
function setup(api){
  const els={},$=id=>els[id]??=new Element(),node=(tag,text)=>new Element(text);
  const ctx={$,node,api,window:{},current:null,goals:{},cancelTaskOpen(){},humanBytes:String,status(){},
             taskList:()=>api("tasks")};
  vm.runInNewContext(source,ctx);
  return {$,openTrash:async()=>{$("task-trash-open").onclick();await tick();},
    row:ctx.window.taskDeletion.row(new Element(),{id,name},false)};
}
async function reopening(){
  let reject,first=true;
  const {$,openTrash}=setup(()=>{
    if(!first)return [];
    first=false;
    return new Promise((_,fail)=>{reject=fail;});
  });
  await openTrash();
  $("task-trash").close();
  await openTrash();
  reject(Error("上次列表已过时"));await tick();
  assert.match($("task-trash-status").textContent,/回收站是空的/);
}
async function afterError(action){
  let old=true;
  const {$,openTrash}=setup(async(path,method,data)=>{
    if(path==="tasks")return [];
    if(path==="deleted-tasks")return old?[currentItem]:[];
    assert.equal(data.deleted_at,currentItem.deleted_at);
    old=false;
    throw Object.assign(Error("另一窗口已还原"),{status:404});
  });
  await openTrash();
  const buttons=$("task-trash-list").children[0].children[1].children;
  if(action==="purge"){
    buttons[0].onclick();
    await $("task-purge-submit").onclick();
  }else await buttons[1].onclick();
  assert(!$("task-purge").open);
  assert.equal($("task-trash-list").children.length,0,"过期操作应在本次返回时撤下");
  assert.match($("task-trash-status").textContent,/另一窗口/);
}
async function lostReply(){
  const {$,row}=setup(async path=>{
    if(path==="tasks")return [];
    if(path.endsWith("/delete-preview"))return {categories:[],task_id:id,name};
    throw Error("未能确认移动状态");
  });
  await row.children[1].onclick();
  await $("task-delete-submit").onclick();
  assert(!$("task-delete").open,"已不在任务列表的任务不能反复要求重新预览");
  assert.match($("task-feedback").textContent,/abcd1234.*回收站/);
}
(async()=>{
  await reopening();
  await afterError("purge");
  await afterError("restore");
  await lostReply();
  console.log("回收站迟到回执、跨窗口恢复和任务移动中断检查通过");
})().catch(error=>{console.error(error);process.exitCode=1;});
