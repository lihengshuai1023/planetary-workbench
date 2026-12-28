// Exercises the same paste/drop handlers as WebKit, without touching the clipboard.
"use strict";
const test=require("node:test"),assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const source=fs.readFileSync("planetary_workbench/web/input_guard.js","utf8");
function editor(type="number",id="budget"){
  const on={},capture={},notes=[],changes=[];
  const target={id,type,value:"32",closest(){return null;},getBoundingClientRect:()=>({top:132,bottom:165,left:18,width:70}),
    matches:s=>s.startsWith("input[type=")?s.includes('"'+target.type+'"'):s==="input[data-local-path]"&&target.path};
  const document={activeElement:target,body:{append(){}},addEventListener(k,f){capture[k]=f;},
    createElement:()=>({style:{},offsetWidth:110,offsetHeight:40,setAttribute(){},remove(){}}),
    execCommand(action,_,text){assert.equal(action,"insertText");changes.push(text);return true;}};
  const window={addEventListener(k,f){on[k]=f;},workbenchView:{rememberStatus(message){notes.push(message);}}};
  vm.runInNewContext(source,{window,document,innerWidth:800,innerHeight:600,setTimeout(){},clearTimeout(){}});
  function send(text,name="paste",types=["text/plain"],defaultPrevented=false){
    const payload={types,getData:t=>t==="text/plain"?text:""};
    const e={type:name,defaultPrevented,target,clipboardData:payload,dataTransfer:payload,preventDefault(){this.defaultPrevented=true;}};
    on[name](e);
    return e.defaultPrevented;
  }
  return {target,notes,changes,send,capture};
}
test("坐标、单位、表格多列和指数异常不能静默变成别的数字",()=>{
  const {send,notes,changes,target}=editor();
  for(const v of ["12.5°E, -11.5°N","10²","20%","2,000","1 2","12\t34","1\n2","-","  ","2.1e500","1e-600","-.0001e-999"]){
    assert(send(v),v);assert.match(notes.at(-1),/未粘贴.*保留原值/);
    assert(send(v,"drop"),v);assert.match(notes.at(-1),/未拖入/);
  }
  assert.equal(target.value,"32");assert.deepEqual(changes,[]);
});
test("明示 0、科学计数、全角数字和负号，保持原生编辑事件",()=>{
  const {send,notes,changes}=editor();
  for(const v of ["-1.2e-1","0","0.0e-999","1.2E+8","00.2",".125","+12.25","-0"])assert(!send(v),v);
  for(const v of ["−12.25","　－１２．２５ ","＋１Ｅ２","\n 0\t"])assert(send(v));
  assert.deepEqual(changes,["-12.25","-12.25","+1E2","0"]);
  assert(!send("4.25","drop"));assert.deepEqual(notes,[]);
});
test("路径保留中文、空格和百分号，粘贴或拖放多行不会把两条路径拼起来",()=>{
  const {send,notes,target}=editor("text","catalog-path");
  const original=target.value="/本地/ 月球 '甲' %20  ";
  for(const id of ["catalog-path","location-path","download-target","transfer-target","dem-directory","lx-path",
    "aux-root","environment-prefix","cmd-custom-program","pipeline-path","rv-output","pwf-destination"]){
    target.id=id;
    for(const k of ["paste","drop"]){
      assert(!send(original,k));assert(send("/第一\r\n/第二",k));
      assert.equal(target.value,original);assert.match(notes.at(-1),/换行/);
    }
  }
  target.id="";target.path=true;assert(send("/甲\n乙"));assert(!send(original));
  target.path=false;assert(!send("普通备注\n第二行"));
});
test("保留文件框与步骤重排的已有行为，页面空白处拖入文件给出指引",()=>{
  const {target,send,notes}=editor("file");
  for(const k of ["dragover","drop"])assert(!send("",k,["Files"]));
  target.type="text";
  assert(send("1","drop",["text/plain"],true));assert.deepEqual(notes,[]);
  assert(send("","dragover",["Files"]));assert(send("","drop",["Files"]));
  assert.match(notes.at(-1),/导入按钮/);
});
