"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const pending=[],dom=new Map(),exportsMade=[],shown=[];
class Element{
  constructor(tag,text=""){Object.assign(this,{tag,text,open:false,children:[],dataset:{},style:{setProperty(){}},
    clientWidth:600,clientHeight:500,isConnected:true,classList:{add(){},remove(){}}});}
  get textContent(){return this.text+this.children.map(k=>k.textContent).join("");}
  set textContent(s){this.text=s;this.children=[];}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;}
  addEventListener(name,fn){this["on"+name]=fn;}
  getContext(){return {beginPath(){},arc(){},stroke(){},fillRect(){}};}
  setAttribute(k,v){this[k]=v;}
  removeAttribute(k){delete this[k];}
  showModal(){this.open=true;}
  close(){this.open=false;}
  remove(){}
  after(item){this.note=item;}
  querySelector(){return null;}
  click(){if(!this.disabled)return this.onclick?.();}
}
const node=(tag,text)=>new Element(tag,text);
const $=id=>{if(!dom.has(id))dom.set(id,node("div"));return dom.get(id);};
const context=vm.createContext({node,$,window:{addEventListener(){}},Option:class extends Element{},
  document:{getElementById:$,body:node("body"),querySelector:()=>null},
  URL:{createObjectURL(b){exportsMade.push(b);return "#";},revokeObjectURL(){}},Blob,setTimeout(){},taskTicket:0,
  current:{id:"a"},api:(path)=>new Promise((resolve,reject)=>pending.push({path,resolve,reject})),
  loadCatalog:async()=>{},showProduct:r=>shown.push(r),beginProductRead:()=>()=>true,status(){}});
for(const key of ["record-json","sensor","camera"])
  vm.runInContext(fs.readFileSync("planetary_workbench/web/"+key+".js","utf8"),context);
const fields=["null","lrs","lis","his","hrs","other","noise","texture","column_delta"];
const cell=[0,0,0,65535,0,0,null,null,null];
const quality={width:256,height:256,edge:256,cols:1,rows:1,fields,cells:[cell],columns:null,
  special:Object.fromEntries(fields.slice(0,6).map((f,i)=>[f,cell[i]])),noise:null,texture:null,column_delta:null};
const display=()=>context.window.sensorUI.show("tasks/a/production/run/step/sensor-quality","nac.cub");
$("prod-runs").value="run";
const panel=$("sensor-dialog");
const sample={id:"record",status:"measured",label_fields:{instrument:"NACL",samples:1,lines:1},
  input_size:10,input_mtime_ns:200,checked_at:"2026-12-25T04:00:00Z",
  isis:{measured:1,requested:1,status:"measured",min_resolution_m:1,max_resolution_m:2,
    points:[{sample:1,line:1,latitude:-85,longitude:2,local_radius_m:1737400,sample_resolution_m:1,line_resolution_m:2}]},
  asp:{measured:1,status:"measured",max_error_px:0,rms_px:0,sample_step:1,points:[{x:0,y:0,max_error_px:0}]}};
const record={id:"pid",path:"/目录/相机.cub",size:10,mtime_ns:200,availability:"changed",metadata:{camera_sampling:sample}};
(async()=>{
  const open=async value=>{
    const request=display();
    pending.shift().resolve(value);await request;
  };
  await open(quality);
  const field=$("sensor-field"),rows=$("sensor-rows");
  assert.equal(field.value,"missing","无纹理样本时直接显示无效像元占比");
  assert.match(rows.textContent,/>99.99%>99.99%/);
  assert.match($("sensor-status").textContent,/仪器未记录/);
  field.value="texture";field.onchange();
  assert.match($("sensor-note").textContent,/单位未记录.*0 \/ 1/);
  panel.close();panel.onclose();
  await open({...quality,special:{...quality.special,his:0}});
  assert($("sensor-content").hidden);
  assert.match($("sensor-status").textContent,/全景统计与逐块计数不一致/);
  panel.close();panel.onclose();
  const old=display(),late=pending.shift();
  panel.close();
  // close 事件可能晚于下次打开。
  const current=display();panel.onclose();
  late.resolve(quality);await old;assert($("sensor-content").hidden);
  const partial={...quality,sensor:"nac",unit:"iof",width:257,cols:2,
    cells:[[0,0,0,0,0,0,0,0,null],[0,0,0,256,0,0,null,null,null]],special:{...quality.special,his:256}};
  pending.shift().resolve(partial);await current;
  assert(!$("sensor-content").hidden);
  assert.match($("sensor-position").textContent,/列 1–256/);
  assert.match($("sensor-note").textContent,/I\/F.*1 \/ 2/);
  assert.equal(rows.children[0].children[1].textContent,"0%");
  assert.notEqual(rows.children[0].children[2].textContent,"0%");
  for(const change of [()=>context.taskTicket++,()=>$("prod-runs").value="other"]){
    panel.close();panel.onclose();
    const request=display();change();
    pending.shift().resolve(quality);await request;
    assert(!panel.open&&$("sensor-content").hidden);
    $("prod-runs").value="run";
  }
  const root=node("section");
  context.showSampling(root,sample,record.id,record);
  assert.match(root.textContent,/历史采样与当前文件/);
  const button=root.children[0].children.at(-1);
  button.click();
  const snapshot=JSON.parse(await exportsMade[0].text());
  assert.equal(snapshot.id,sample.id);assert.equal(snapshot.export_context.task_id,"a");
  assert.equal(snapshot.export_context.catalog_path,record.path);assert(snapshot.export_context.stale);
  assert(!sample.export_context);
  context.taskTicket++;button.click();assert.equal(exportsMade.length,1);
  // 纳秒时间刚好相差 1，转成 Number 后却完全相等。
  const data=JSON.stringify({...record,availability:"attributes_match"})
    .replace('"mtime_ns":200','"mtime_ns":1762307601893712454')
    .replace('"input_mtime_ns":200','"input_mtime_ns":1762307601893712453');
  const precise=context.window.recordJSON.parse(data);
  assert.equal(precise.mtime_ns,precise.metadata.camera_sampling.input_mtime_ns);
  root.replaceChildren();
  context.showSampling(root,precise.metadata.camera_sampling,precise.id,precise);
  assert.match(root.textContent,/历史采样与当前文件/);
  root.children[0].children.at(-1).click();
  assert.match(await exportsMade.at(-1).text(),/"input_mtime_ns":\s*1762307601893712453\b/);
  root.replaceChildren();
  context.showSampling(root,{status:"measured",isis:{measured:1}},"pid");
  assert.match(root.textContent,/记录不完整/);assert.doesNotMatch(root.textContent,/采样完成/);
  const launch=()=>{
    const button=context.samplingButton(record,"a");button.parentElement=node("group");
    return button.click();
  };
  let run=launch();pending.shift().resolve({...record,id:"other"});await run;
  assert.equal(shown.length,0);
  run=launch();pending.shift().resolve(record);context.taskTicket++;await run;
  assert.equal(shown.length,0);
  context.catalogPage={items:[{...record,metadata:{camera_sampling:{id:"new"}}}]};
  run=launch();pending.shift().resolve(record);await run;
  assert.equal(shown.length,0);
  context.catalogPage.items=[record];
  run=launch();pending.shift().resolve(record);await run;
  assert.deepEqual(shown,[record]);
  const comparison=context.compareCameras("pid","record");
  run=comparison.children[0].click();context.taskTicket++;
  pending.shift().reject(Error("stale"));await run;
  assert.doesNotMatch(comparison.textContent,/stale/);
  console.log("Sensor totals, pending views, sampling history, export ownership and stale camera checks passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
