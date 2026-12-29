"use strict";
const $=id=>document.getElementById(id), clone=value=>JSON.parse(JSON.stringify(value));
const fragment=new URLSearchParams(location.hash.slice(1));
if(fragment.has("token")){sessionStorage.setItem("workbench-token",fragment.get("token"));history.replaceState(null,"","/");}
let current=null,dirty=false,saving=false,goals={},regionDraft=null,products=[],editor=null,undo=[],redo=[];
let runTimer=null,runListTicket=0;
let taskTicket=0,taskListTicket=0,pendingTaskOpen=null;
let catalogOffset=0,catalogPage=null,selectionPending=false,catalogConditions={},catalogQuery="";
let catalogRequest=0,catalogFootprintRequest=0,catalogFootprintSession;
let readingCatalog=false,checkingCatalog=null;
let basemapCatalog=[],basemapPoll=null,trekConfig=null;
let displaySave=Promise.resolve();
let shapeUpload=null,regionUploadGeneration=0;
let referenceDemDraft=null;
let regionPart=0,regionRing=0;
let degreeEntry=false,rectangleChoice=null;
const geographicConfirmation='我确认文件 X/Y 为月球经度/纬度，行星中心纬度、东经角度坐标，半径 1737400 m';
const coordKeys=["west","east","south","north"];
const polarKeys=["polar-x0","polar-y0","polar-x1","polar-y1"];
const defaultBounds={west:-15,east:15,south:-85,north:-75};
const availabilityLabels={not_checked:"尚未检查",attributes_match:"检查时属性符合",changed:"文件已变化",metadata_changed:"伴随元数据已变化",missing:"位置不可见",not_file:"不是普通文件",inaccessible:"无法访问"};
async function api(path,method="GET",body){
  const response=await fetch(`/api/${path}`,{method,headers:{Authorization:`Bearer ${sessionStorage.getItem("workbench-token")||""}`,"Content-Type":"application/json"},body:body===undefined?undefined:JSON.stringify(body)});
  if(!response.ok){
    const error=await response.json();
    throw Object.assign(new Error(error.error||`请求失败 (${response.status})`),{
      status:response.status,production_busy:error.production_busy===true,grid_issue:error.grid_issue,extent_issue:error.extent_issue,
      surface_sources:error.surface_sources,
      sight_issue:error.sight_issue,rematch_issue:error.rematch_issue,space_issue:error.space_issue});
  }
  if(response.headers.get("Content-Type").startsWith("text/csv"))return response.text();
  if(window.recordJSON.detail.test(path))return window.recordJSON.parse(await response.text());
  return response.json();
}
function status(message,isError=false){
  const bar=$("status");
  bar.textContent=message;
  bar.classList.toggle("error",isError===true);
  window.workbenchView?.rememberStatus?.(bar.textContent,isError===true);
}
function fail(error){status(error.message||String(error),true);}
let editCount=0;
function edited(){
  editCount++;dirty=true;window.productionUI?.invalidate();
  let areaChanged=false;
  if(current)try{
    areaChanged=taskFieldValue(readRegion())!==taskFieldValue(fromStored(current.region));
    dirty=areaChanged||["name","goal","notes"].some(k=>$(k).value!==current[k])||
      taskFieldValue(referenceDemDraft)!==taskFieldValue(current.reference_dem);
  }catch{dirty=areaChanged=true;}
  studyLabels(areaChanged);
  $("task-save-copy").hidden=!dirty;
  $("dirty-indicator").hidden=!dirty;$("save").textContent=dirty?"保存更改":"保存任务";
}
function studyLabels(areaChanged){
  $("task-goal-text").textContent=goals[$("goal").value]||"";
  $("search-area-label").textContent=!$("has-region").checked?"前往在线检索":
    areaChanged?"按未保存的范围检索":"按当前区域检索";
}
function hasDraft(){return dirty||!!editor?.sketching||!!invalidVertex()||!!window.controlUI?.unsaved()||!!window.commandsUI?.unsaved()||
  !!window.productionUI?.unsaved()||!!window.resultView?.unsaved();}
function drawingNotice(){
  return (editor.mode==="rectangle"?"请点选另一个对角":"请双击完成多边形")+"，或按 Esc 取消绘制。";
}
function drawingPending(){
  if(!editor?.sketching)return false;
  status(drawingNotice(),true);
  return true;
}
function canDiscardDrawing(){
  if(!editor?.sketching)return true;
  if(!confirm("研究区尚未画完，放弃本次绘制吗？取消可继续绘制。"))return false;
  editor.draw.abortDrawing();
  return true;
}
function canLeave(){if(selectionPending){status("正在保存输入选择，请稍候");return false;}return !saving&&(!hasDraft()||confirm("有尚未保存的更改，确定放弃并切换任务吗？"));}
async function readJsonFile(file){
  const bytes=await file.arrayBuffer();
  let text;
  try{text=new TextDecoder("utf-8",{fatal:true}).decode(bytes);}
  catch{throw Error("文件编码有误，请另存为 UTF-8 后重新选择。");}
  try{return JSON.parse(text);}
  catch{throw Error("无法解析 JSON，请核对文件是否完整，以及引号、逗号和括号的位置。");}
}
function node(tag,text,className){const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;}
for(const input of document.querySelectorAll(".file-choice input")){
  const label=input.nextElementSibling;
  input.onchange=()=>{
    const names=Array.from(input.files,f=>f.name);
    const main=names.find(name=>/\.shp$/i.test(name))||names[0];
    label.textContent=names.length>1?main+" 等 "+names.length+" 个文件":main||"";
    input.title=names.join("\n");
  };
  input.form?.addEventListener("reset",()=>queueMicrotask(()=>input.onchange()));
}
function updateHistoryButtons(){
  $("undo").disabled=!editor?.sketching&&!undo.length;
  $("undo").title=editor?.sketching?"撤销上一个点 (Ctrl+Z)":"撤销 (Ctrl+Z)";
  $("redo").disabled=!!editor?.sketching||!redo.length;
}
function renderReferenceDem(candidate){
  $('ref-indicator').textContent=referenceDemDraft?'已指定':'';
  const id=referenceDemDraft?.product_id;
  const path=id&&((candidate?.id===id&&candidate.path)||products.find(item=>item.id===id)?.path||
    window.productionUI?.inputPath(id));
  $('reference-dem-selected').textContent=id?(path||'请在参考 DEM 面板中核对已绑定的文件。'):'尚未指定。可导入月球 GeoTIFF 或按研究区检索 LOLA 高程数据。';
  $('reference-height').disabled=!referenceDemDraft;$('reference-height').value=referenceDemDraft?.height_reference||'unknown';
  $('clear-reference-dem').disabled=!referenceDemDraft;
}
$('reference-height').addEventListener('change',()=>{
  if(!referenceDemDraft)return;
  const declared=$('reference-height').value==='sphere_1737400';
  referenceDemDraft.height_reference=declared?'sphere_1737400':'unknown';
  referenceDemDraft.height_units=declared?'m':'unknown';
  edited();
  status(!dirty?"已恢复保存的高程约定":declared?"高程约定已修改，保存后生效":"高程约定待确认，暂不能用于需要参考地形的处理");
});
$('clear-reference-dem').addEventListener('click',()=>{
  referenceDemDraft=null;renderReferenceDem();edited();
  status("已清除参考地形绑定，保存后生效。保留本地文件和输入记录。");
});
function polarCornerFields({extent,pole}){
  const values=degreeEntry?[0,2].flatMap(i=>MoonMap.polarDegrees(extent.slice(i,i+2),pole)):extent;
  return values.map(String);
}
function renderRegionFields(){
  const isPolygon=['polygon','multipolygon','polar_polygon'].includes(regionDraft?.kind);
  const polar=regionDraft?.kind==="polar_rectangle";
  const polarPolygon=regionDraft?.kind==="polar_polygon";
  $("region-units").hidden=!(polar||polarPolygon);
  $("region-degrees").setAttribute("aria-pressed",String(degreeEntry));
  $("region-metres").setAttribute("aria-pressed",String(!degreeEntry));
  $("region-inactive").hidden=!!regionDraft;
  $("region-example").hidden=!!current?.region||regionDraft?.kind!=="rectangle"||
    !coordKeys.every(key=>regionDraft.bounds[key]===defaultBounds[key]);
  $("region-toggle-label").textContent=regionDraft?"使用当前范围":undo.at(-1)?"恢复上次范围":"试用南极示例范围";
  $("region-rectangle").hidden=regionDraft?.kind==="rectangle";
  $("region-rectangle").textContent=regionDraft?"改用经纬度矩形":"输入经纬度矩形";
  $("bounds").hidden=regionDraft?.kind!=="rectangle";
  $("vertex-editor").hidden=!isPolygon;
  $("polar-bounds").hidden=!polar;
  if(polar){
    const {extent,pole}=regionDraft,[x0,y0,x1,y1]=extent;
    $("polar-title").textContent=(pole==="north"?"北极":"南极")+(degreeEntry?"投影矩形 · 对角点经纬度（°）":"立体投影 · 米");
    $("polar-bounds").classList.toggle("degrees",degreeEntry);
    const labels=degreeEntry?["左下角经度","左下角纬度","右上角经度","右上角纬度"]:["左 X","下 Y","右 X","上 Y"];
    const values=polarCornerFields(regionDraft);
    polarKeys.forEach((id,i)=>{
      $(id).previousElementSibling.textContent=labels[i];
      $(id).title=$(id).value=values[i];
    });
    // 每行一个角点；米制输入则按左右、上下排列。Tab 顺序与显示一致。
    const grid=$("polar-bounds").querySelector(".coordinates");
    const second=$(degreeEntry?"polar-y0":"polar-x1").parentElement;
    if(grid.children[1]!==second)grid.insertBefore(second,grid.children[1]);
    const contains=x0<=0&&x1>=0&&y0<=0&&y1>=0;
    const length=m=>m>=1000?(m/1000).toFixed(2)+" km":m.toFixed(2)+" m";
    $("polar-size").textContent=length(x1-x0)+" × "+length(y1-y0)+(contains?" · 包含极点":"");
  }else if(regionDraft&&!isPolygon)for(const key of coordKeys)$(key).value=regionDraft.bounds[key];
  $("vertex-units").textContent=polarPolygon&&!degreeEntry?
    (regionDraft.pole==="north"?"北极":"南极")+"立体投影 · X / Y（米）":"顶点坐标 · 经度 / 纬度（°）";
  renderVertices();
}
function setRegion(region,record=true,refreshFields=renderRegionFields){
  if(record){undo.push(clone(regionDraft));if(undo.length>100)undo.shift();redo=[];}
  if(region?.kind!==regionDraft?.kind||region?.pole!==regionDraft?.pole)degreeEntry=false;
  regionDraft=region?clone(region):null;$("has-region").checked=!!regionDraft;
  if(MoonMap.wideCap(regionDraft)&&editor?.mode==="edit")document.querySelector('[data-mode="pan"]').click();
  refreshFields();
  if(record)edited();
  else studyLabels(false);
  editor?.setRegion(regionDraft);$("validation").textContent=invalidVertex()?.validationMessage||"";updateHistoryButtons();
  $("fit-region").disabled=!regionDraft;
  if($("online-region").dataset.automatic==="true"){
    $("online-region").value=regionDraft?"study":"free";
    updateSearchScope();
  }
  $("region-actions").hidden=!regionDraft;
  window.workbenchView?.studyActions();
  $("region-source").disabled=!regionDraft;$("export-region").disabled=!regionDraft;
}
function fromStored(region){
  if(!region)return null;
  if(region.kind==="polar_rectangle"){
    const {kind,pole,extent,source,source_coordinate_system,import_provenance}=region;
    return {kind,pole,extent,source,source_coordinate_system,import_provenance};
  }
  if(region.kind==="polar_polygon"){
    const {kind,pole,parts,source,source_coordinate_system,import_provenance}=region;
    return {kind,pole,parts,source,source_coordinate_system,import_provenance};
  }
  if(['polygon','multipolygon'].includes(region.kind)){
    const polys=region.geometry.type==='MultiPolygon'?region.geometry.coordinates:[region.geometry.coordinates];
    const parts=region.parts||polys.map(rings=>({vertices:rings[0].slice(0,-1),holes:rings.slice(1).map(ring=>ring.slice(0,-1))}));
    return {...(region.kind==='multipolygon'?{kind:'multipolygon',parts}:{kind:'polygon',...parts[0]}),source:region.source,...(region.source_coordinate_system?{source_coordinate_system:region.source_coordinate_system}:{}),...(region.import_provenance?{import_provenance:region.import_provenance}:{})};
  }
  const {bounds,source,source_coordinate_system,import_provenance}=region;
  return {kind:"rectangle",bounds,source,source_coordinate_system,import_provenance};
}
async function taskList(){
  const ticket=++taskListTicket,tasks=await api("tasks");
  if(ticket===taskListTicket)window.workbenchView.list(tasks);
  return tasks;
}
async function taskViewFailures(requests){
  // A failed secondary read cannot undo a completed task save or creation.
  const results=await Promise.allSettled(Object.values(requests));
  return Object.keys(requests).filter((_,i)=>results[i].status==="rejected");
}
function taskFieldValue(value){
  // Object key order is not a configuration change. Vertex order is.
  return JSON.stringify(value??null,(_,obj)=>obj&&typeof obj==="object"&&!Array.isArray(obj)?
    Object.fromEntries(Object.keys(obj).sort().map(k=>[k,obj[k]])):obj);
}
// 同名前缀的分区和分支常靠末尾编号区分。顶栏和列表使用相同的缩略规则。
const taskGraphemes=typeof Intl.Segmenter==="function"?new Intl.Segmenter("zh-CN"):null;
function showTaskName(title,name){
  const parts=name.length<=6?null:taskGraphemes?
    Array.from(taskGraphemes.segment(name),part=>part.segment):Array.from(name);
  if(parts?.length>6){
    title.replaceChildren(node("span",parts.slice(0,-3).join(""),"task-prefix"),
      node("span",parts.slice(-3).join(""),"task-suffix"));
  }else title.textContent=name;
  title.title=name;
}
function showTaskHeader(task){
  $("task-conflict").hidden=true;
  $("validation").textContent=invalidVertex()?.title||"";
  showTaskName($("task-title"),task.name);
  $("switch-task").setAttribute("aria-label","切换任务，当前任务为"+task.name);
  $("task-meta").textContent=Number.isInteger(task.revision)&&task.revision>0?"版本 "+task.revision:"版本待核对";
  $("task-meta").title=new Date(task.updated_at).toLocaleString("zh-CN")+" · 质量未评估"+
    (task.origin?" · 分支自 "+task.origin.task_id.slice(0,8)+" / 版本 "+task.origin.revision:"");
  $("dirty-indicator").hidden=true;$("save").textContent="保存任务";
}
// 请求返回前，仍由当前任务接收编辑；只有真正切换时才让旧模块的请求失效。
function cancelTaskOpen(){
  if(!pendingTaskOpen)return;
  pendingTaskOpen=null;
  status("已取消切换任务，当前内容保留。");
}
document.addEventListener("input",event=>{if(event.isTrusted)cancelTaskOpen();},true);
async function openTask(id,{ifClean=false,startAt=null,created=null,newerOnly=false}={}){
  const owner=current,stamp=editCount,hadDraft=hasDraft(),modal=document.querySelector("dialog[open]");
  const request=pendingTaskOpen={id};
  status("正在打开任务…");
  let task;
  // 新建和分支的回执已是完整任务，直接使用，避免创建成功后再次读取失败。
  try{task=created?.id===id?created:await api(`tasks/${id}`);}
  catch(error){
    if(request!==pendingTaskOpen)return false;
    pendingTaskOpen=null;
    throw error;
  }
  if(request!==pendingTaskOpen)return false;
  const popup=document.querySelector("dialog[open]");
  if(owner!==current||stamp!==editCount||saving||selectionPending||(!hadDraft&&hasDraft())||(popup&&popup!==modal)){
    cancelTaskOpen();
    return false;
  }
  pendingTaskOpen=null;
  if(ifClean&&(dirty||editor?.sketching||invalidVertex()||current?.id!==id))return false;
  if(newerOnly&&task.revision===current?.revision){
    status("已是最新配置 · 版本 "+task.revision);
    return false;
  }
  const ticket=++taskTicket;
  if(current?.id!==id){
    for(const dialog of [regionDialog,$("region-export-dialog"),$("rectangle-dialog"),$("history-dialog")]){
      if(dialog.open)dialog.close();
    }
    window.commandsUI?.resetTask();
    window.timelineUI?.reset();
    $("catalog-search").value=catalogQuery="";catalogConditions={};catalogOffset=0;regionPart=0;regionRing=0;
    products=[];catalogPage=null;$("products").replaceChildren();editor.setCatalog([]);
    catalogSelectionControls();
    $("catalog-summary").textContent="正在读取本地输入…";
    if($("catalog-dialog").open)$("catalog-dialog").close();
    $("catalog-path").value="";$("catalog-recursive").checked=false;
    $("catalog-path").title=$("catalog-filename").textContent="";
    $("catalog-recursive-field").hidden=false;$("catalog-filename").hidden=true;
  }
  editor.draw?.abortDrawing();
  current=task;dirty=false;undo=[];redo=[];degreeEntry=false;
  clearOnline();resetTransfers();window.computeUI?.reset(task);window.productionUI?.reset(task);
  $("welcome").hidden=true;$("workspace").hidden=false;
  showTaskHeader(task);
  for(const key of ["name","goal","notes"])$(key).value=task[key];
  referenceDemDraft=clone(task.reference_dem||null);renderReferenceDem();
  if(!task.region)for(const key of coordKeys)$(key).value=defaultBounds[key];
  setRegion(fromStored(task.region),false);window.workflowUI?.reset();
  const landing=window.workbenchView.open(task);
  const targets=window.targetsUI?.load(id);
  const failed=await taskViewFailures({"任务列表":taskList(),"本地输入":loadCatalog({notifyProduction:false}),
    "文件审计":loadRuns(),"历史检索":loadOnlineHistory(),"后台下载":refreshTransfers(),"文件位置":loadLocations(),
    "生产目标":targets,"影像处理":window.productionUI?.load(targets)});
  if(ticket!==taskTicket||current!==task)return false;
  // 切换模块会清空旧状态，打开目标页后再显示任务名及部分加载失败的提示。
  window.workbenchView.finishOpen(landing,startAt);
  status("任务已打开 · "+task.name+(failed.length?"。未能加载"+failed.join("、")+"，请重新打开任务核对。":""),!!failed.length);
}
// WebKit 会在失焦时把 1e-600 之类的非零输入重新显示为 0，须在 input 时识别。
function coordinateUnderflow(field){
  return field.valueAsNumber===0&&/[1-9]/.test(String(field.value).split(/[eE]/)[0]);
}
function coordinateInput({currentTarget:field}){
  if(!coordinateUnderflow(field))return;
  field.value="";
  $(field.id?.startsWith("rect-")?"rectangle-error":"validation").textContent="坐标数值过小，未按 0 录入。请核对指数。";
}
function coordinateValue(field){
  if(field.validity.badInput||!Number.isFinite(field.valueAsNumber)||coordinateUnderflow(field))return NaN;
  return Number(field.value);
}
function checkHemisphere(x,y){
  if(Math.hypot(x,y)>=2*MoonMap.R)throw Error("投影范围超出所选月球半球，请核对坐标");
}
function getBounds(prefix=""){
  const b=Object.fromEntries(coordKeys.map(k=>[k,coordinateValue($(prefix+k))]));
  if(!Object.values(b).every(Number.isFinite))throw new Error("请填写四项有效坐标");
  if(b.west< -180||b.east>180||b.west>180||b.east< -180||b.south< -90||b.north>90||b.south>90||b.north< -90)throw new Error("坐标超出月球经纬度范围");
  if(b.west===b.east||b.east+360===b.west)throw new Error("矩形经度跨度须大于 0°");
  if(b.west>b.east&&b.east+360-b.west>180&&!(b.south>=60||b.north<=-60))throw new Error("非极区跨缝矩形的经度跨度不能超过 180°");
  if(b.south>=b.north)throw new Error("南界应小于北界");return b;
}
function invalidVertex(){
  return $("vertices").querySelector("input:invalid");
}
function readRegion(){
  if(!$("has-region").checked)return null;
  if(regionDraft?.kind==="polar_rectangle"){
    const displayed=polarCornerFields(regionDraft);
    const extent=[0,2].flatMap(i=>{
      const original=regionDraft.extent.slice(i,i+2);
      const values=degreeEntry?MoonMap.polarDegrees(original,regionDraft.pole):original.slice();
      let changed=false;
      for(const axis of [0,1]){
        const value=coordinateValue($(polarKeys[i+axis]));
        if(!Number.isFinite(value))throw new Error("请填写两个角点的有效坐标");
        // 切换单位时不要将未编辑的投影点来回换算。
        if(value!==Number(displayed[i+axis])){values[axis]=value;changed=true;}
      }
      if(!changed)return original;
      if(degreeEntry&&!original[0]&&!original[1]&&Math.abs(values[1])===90)
        throw Error("极点经度不唯一，请先修改纬度");
      return degreeEntry?MoonMap.polarMetres(values,regionDraft.pole):values;
    });
    if(extent[0]>=extent[2]||extent[1]>=extent[3])throw new Error(degreeEntry?
      "投影后须保持左下、右上顺序，请调整角点或改用经纬度矩形":"矩形左界须小于右界，下界须小于上界");
    // 与后端一致，最远点可能是没有直接输入的另一个角。
    checkHemisphere(Math.max(Math.abs(extent[0]),Math.abs(extent[2])),Math.max(Math.abs(extent[1]),Math.abs(extent[3])));
    const changed=extent.some((v,i)=>v!==regionDraft.extent[i]);
    return {...clone(regionDraft),extent,source:changed&&regionDraft.source_coordinate_system?"edited_import":regionDraft.source};
  }
  if(["polygon","multipolygon","polar_polygon"].includes(regionDraft?.kind)){
    const invalid=invalidVertex();
    if(invalid)throw Error(invalid.title||"请填写有效的顶点坐标");
    return clone(regionDraft);
  }
  const bounds=getBounds(),draft=regionDraft?.kind==="rectangle"?clone(regionDraft):{kind:"rectangle"};
  if(draft.source_coordinate_system&&coordKeys.some(k=>bounds[k]!==draft.bounds[k]))draft.source="edited_import";
  return {...draft,bounds};
}
async function saveTask(){
  if(!current||saving)return;
  if(drawingPending())return false;
  try{
    if(!$("name").value.trim())throw Error("请填写任务名称");
    const region=readRegion();
    saving=true;$("save").disabled=true;window.workbenchView.studyActions();
    const task=Object.fromEntries(["name","goal","notes"].map(k=>[k,$(k).value]));task.reference_dem=clone(referenceDemDraft);
    const requestedAt=editCount,previous=current,previouslyDirty=dirty;
    const path=`tasks/${previous.id}`;
    let saved;
    try{
      saved=await api(path,"PUT",{revision:previous.revision,task,region});
    }catch(error){
      if(error.status&&error.status<500)throw error;
      // A missing reply can follow a successful write. Read back once and
      // accept only the exact submitted configuration. Never replay a PUT.
      const latest=await api(path).catch(()=>null);
      const area=region?{...region,source:region.source||(
        region.kind.startsWith("polar_")?"map_edit":region.kind==="rectangle"?"manual_coordinates":"manual_vertices")}:null;
      if(latest?.id!==previous.id||![previous.revision,previous.revision+1].includes(latest.revision)||
         latest.name!==task.name.trim()||latest.goal!==task.goal||latest.notes!==task.notes||
         taskFieldValue(latest.reference_dem)!==taskFieldValue(task.reference_dem)||taskFieldValue(fromStored(latest.region))!==taskFieldValue(area))
        throw Error("无法确认保存结果，当前修改已保留。请核对配置历史。"+error.message);
      saved=latest;
    }
    if(current!==previous)return;
    // 保存只更新任务配置，保留检索、勾选、地图视野和边保存边输入的新内容。
    current=saved;showTaskHeader(saved);window.workbenchView.refreshNav();
    if(requestedAt===editCount){
      dirty=false;
      $("name").value=saved.name;
      setRegion(fromStored(saved.region),false);
    }else edited();
    const changed=previous.revision!==saved.revision;
    const failed=[];
    if(changed){
      updateOnlineRevision(saved.revision);
      if(onlinePage&&taskFieldValue(previous.region)!==taskFieldValue(saved.region)){
        try{await loadOnlinePage();}
        catch{failed.push("检索结果");}
        if(current!==saved)return;
      }
    }
    if(changed||previouslyDirty){
      window.workflowUI?.saved();
      window.productionUI?.reset(saved);
      failed.push(...await taskViewFailures({"任务列表":taskList(),"文件审计":loadRuns(),"影像处理":window.productionUI?.load()}));
    }
    if(current!==saved)return false;
    if(!dirty&&!editor.sketching)window.workbenchView.afterStudySave();
    status("已保存任务 · 配置版本 "+saved.revision+(changed?"":"（无变更）")+
      (editor.sketching?" · 新绘制尚未完成":dirty?" · 仍有新更改待保存":"")+
      (failed.length?"。未能刷新"+failed.join("、")+"，请重新打开任务核对。":""),!!failed.length);
    return !dirty&&!editor.sketching;
  }catch(error){
    if(error.status===409&&current){
      $("task-conflict").hidden=false;
      $("task-save-copy").hidden=!dirty;
      $("task-save-copy").onclick=()=>{
        if(saving||selectionPending||!dirty||drawingPending())return;
        try{
          const draft={goal:$("goal").value,notes:$("notes").value,region:readRegion(),reference_dem:clone(referenceDemDraft)};
          branchDialog(current.id,{name:$("name").value.trim()||current.name,revision:current.revision},draft);
        }catch(e){$("validation").textContent=e.message;fail(e);}
      };
      $("task-reopen").onclick=()=>reloadLatest(current);
    }
    $("validation").textContent=error.message;fail(error);
    window.workbenchView.show("study-panel");
    if(!$("name").value.trim()){$("task-fields").open=true;$("name").focus();}
    else if(invalidVertex())invalidVertex().focus();
    else $("validation").scrollIntoView({block:"nearest"});
    return false;
  }finally{saving=false;$("save").disabled=false;window.workbenchView.studyActions();}
}
function currentSearchRegion(){
  if(!$('has-region').checked||!regionDraft)throw new Error('请先绘制或导入研究区，再按当前区域检索');
  return readRegion();
}
function activePart(region=regionDraft){return region?.parts?region.parts[regionPart]:region;}
function activeVertices(region=regionDraft){const part=activePart(region);return regionRing===0?part.vertices:part.holes[regionRing-1];}
function renderVertices(){
  $("vertices").replaceChildren();if(!['polygon','multipolygon','polar_polygon'].includes(regionDraft?.kind))return;
  const parts=regionDraft.parts||[regionDraft],polar=regionDraft.kind==="polar_polygon";
  const commit=(next,refresh)=>{if(next.source_coordinate_system)next.source="edited_import";setRegion(next,true,refresh);};
  regionPart=Math.min(regionPart,parts.length-1);regionRing=Math.min(regionRing,(parts[regionPart].holes||[]).length);
  const select=$('region-part'),ring=$('region-ring');select.replaceChildren();ring.replaceChildren();
  parts.forEach((part,index)=>{const option=node('option',`部分 ${index+1} · ${1+(part.holes||[]).length} 环`);option.value=index;select.append(option);});select.value=regionPart;
  for(let index=0;index<=((parts[regionPart].holes||[]).length);index++){const option=node('option',index===0?'外环':`空洞 ${index}`);option.value=index;ring.append(option);}ring.value=regionRing;
  editor?.setActiveRing(regionPart,regionRing);
  activeVertices().forEach((_,index)=>{const row=node("div",undefined,"vertex-row");row.dataset.vertex=index;row.append(node("span",index+1));
    const convert=polar&&degreeEntry;
    const coordinates=()=>{
      const point=activeVertices()[index];
      return convert?MoonMap.polarDegrees(point,regionDraft.pole):point.slice();
    };
    const fields=[node("input"),node("input")];
    // 坐标提交时只更新本行，保留下一输入框的焦点和长列表滚动位置。
    const refresh=()=>coordinates().forEach((value,axis)=>{
      if(!fields[axis].hasAttribute("aria-invalid"))fields[axis].value=value;
    });
    fields.forEach((input,axis)=>{
      input.type="number";input.step="any";input.required=true;
      input.setAttribute("aria-label",`顶点${index+1}${polar&&!convert?["X（米）","Y（米）"][axis]:axis===0?"经度":"纬度"}`);
      const clearError=()=>{
        input.setCustomValidity("");input.removeAttribute("aria-invalid");input.title="";
        $("validation").textContent=invalidVertex()?.title||"";
      };
      input.addEventListener("keydown",event=>{
        if(event.key!=="Escape"||event.isComposing||input.validity.valid&&coordinateValue(input)===coordinates()[axis])return;
        event.preventDefault();clearError();refresh();
      });
      input.addEventListener("input",coordinateInput);
      input.addEventListener("input",()=>{editCount++;});
      input.addEventListener("change",()=>{
        try{
          clearError();
          const number=coordinateValue(input);
          if(!Number.isFinite(number))throw Error("请填写有效的顶点坐标");
          if(!polar&&Math.abs(number)>(axis===0?180:90))throw Error(axis===0?"经度应在 −180…180°":"纬度应在 −90…90°");
          const pair=coordinates();
          if(number===pair[axis])return;
          if(convert&&axis===0&&Math.abs(pair[1])===90)throw Error("极点经度不唯一，请先修改纬度");
          const next=clone(regionDraft);
          pair[axis]=number;
          const point=convert?MoonMap.polarMetres(pair,regionDraft.pole):pair;
          if(polar)checkHemisphere(...point);
          activeVertices(next)[index]=point;
          commit(next,refresh);
        }catch(error){
          input.title="顶点 "+(index+1)+" · "+error.message+"。请修正或按 Esc 恢复原坐标。";
          input.setCustomValidity(input.title);input.setAttribute("aria-invalid","true");
          $("validation").textContent=input.title;
        }
      });
      row.append(input);
    });
    refresh();
    const insert=node("button","＋");insert.title="在此点之后插入中点";insert.setAttribute("aria-label",`在顶点 ${index+1} 后插入中点`);insert.addEventListener("click",()=>{
      const next=clone(regionDraft),points=activeVertices(next),point=points[index],b=points[(index+1)%points.length];
      const mid=point.map((v,a)=>(v+b[a])/2);
      if(!polar&&Math.abs(point[0]-b[0])>180)mid[0]+=mid[0]>0?-180:180;
      points.splice(index+1,0,mid);commit(next);
    });
    const remove=node("button","−");remove.title="删除顶点";remove.setAttribute("aria-label",`删除顶点 ${index+1}`);remove.disabled=activeVertices().length<=3;remove.addEventListener("click",()=>{const next=clone(regionDraft);activeVertices(next).splice(index,1);commit(next);});row.append(insert,remove);$("vertices").append(row);
  });
}
$('region-part').addEventListener('change',()=>{regionPart=Number($('region-part').value);regionRing=0;renderVertices();});
$('region-ring').addEventListener('change',()=>{regionRing=Number($('region-ring').value);renderVertices();});
document.addEventListener("moon-vertex",event=>{const detail=typeof event.detail==='number'?{index:event.detail,part:regionPart,ring:regionRing}:event.detail;regionPart=detail.part;regionRing=detail.ring;renderVertices();for(const row of $("vertices").children)row.classList.toggle("active",Number(row.dataset.vertex)===detail.index);$("vertices").children[detail.index]?.querySelector("input")?.focus();});
$("undo").addEventListener("click",()=>{
  if(editor?.sketching){
    cancelTaskOpen();
    if(editor.mode==="rectangle")editor.draw.abortDrawing();
    else editor.draw.removeLastPoint();
    return;
  }
  if(!undo.length)return;
  redo.push(clone(regionDraft));setRegion(undo.pop(),false);edited();updateHistoryButtons();
});
$("redo").addEventListener("click",()=>{if(!redo.length)return;undo.push(clone(regionDraft));setRegion(redo.pop(),false);edited();updateHistoryButtons();});
for(const key of ["name","goal","notes"])$(key).addEventListener("input",edited);
function locateStudyRegion(){
  editor.fit();
  $("pole-detail").hidden=["global","seam"].includes(editor.viewKey);
}
let pendingBoundsFit=null;
for(const key of coordKeys)$("rect-"+key).addEventListener("input",coordinateInput);
for(const key of [...coordKeys,...polarKeys]){
  $(key).addEventListener("input",coordinateInput);
  $(key).addEventListener("input",edited);
  $(key).addEventListener("keydown",event=>{
    if(event.key!=="Escape"||event.isComposing||!regionDraft)return;
    const original=coordKeys.includes(key)?regionDraft.bounds[key]:polarCornerFields(regionDraft)[polarKeys.indexOf(key)];
    if(coordinateValue($(key))===Number(original))return;
    event.preventDefault();
    pendingBoundsFit=null;
    $(key).value=original;
    try{readRegion();$("validation").textContent="";}
    catch(error){$("validation").textContent=error.message;}
    edited();
  });
  $(key).addEventListener("change",()=>{
    pendingBoundsFit=null;
    try{
      const next=readRegion();
      if(taskFieldValue(next)===taskFieldValue(regionDraft)){
        $("validation").textContent="";
        return;
      }
      setRegion(next);
      pendingBoundsFit=regionDraft;
    }catch(error){$("validation").textContent=error.message;}
  });
}
// 在同一组坐标间移动时保留视野，整组填写完再定位。无效范围不移动地图。
for(const id of ["bounds","polar-bounds"])$(id).addEventListener("focusout",event=>{
  if($(id).contains(event.relatedTarget))return;
  const next=pendingBoundsFit;
  pendingBoundsFit=null;
  if(next&&next===regionDraft&&!$("validation").textContent)locateStudyRegion();
});
for(const id of ["region-metres","region-degrees"])$(id).addEventListener("click",()=>{
  const degrees=id==="region-degrees";
  if(degrees===degreeEntry)return;
  // 单位只影响输入和显示，保留原投影边、精度、历史与地图视野。
  let restored=!!invalidVertex();
  if(regionDraft.kind==="polar_rectangle")try{readRegion();}catch{restored=true;}
  degreeEntry=degrees;
  renderRegionFields();
  if(restored)edited();
  $("validation").textContent=restored?"坐标无效，已按上一次有效范围切换。":"";
});
$("region-rectangle").addEventListener("click",async()=>{
  const dialog=$("rectangle-dialog"),original=regionDraft||undo.at(-1);
  const choice=rectangleChoice={task:current.id,draft:regionDraft,original};
  $("rectangle-form").reset();
  $("rectangle-error").textContent="";
  $("rectangle-note").textContent="正在计算经纬度范围…";
  $("rectangle-fields").disabled=$("rectangle-apply").disabled=true;
  dialog.showModal();
  let bounds=original?.bounds,warning="";
  if(original&&original.kind!=="rectangle"){
    try{bounds=await api("regions/bounds","POST",original);}
    catch(error){warning="无法预填原范围，请手动输入四界。"+error.message;}
  }
  if(rectangleChoice!==choice||!dialog.open||current?.id!==choice.task)return;
  $("rectangle-fields").disabled=$("rectangle-apply").disabled=false;
  for(const key of coordKeys)$("rect-"+key).value=bounds?.[key]??"";
  const replaces=original&&original.kind!=="rectangle";
  const prefill=replaces&&bounds?"已填入原区域的经纬度外接矩形。":"";
  $("rectangle-note").textContent=prefill+(replaces?
    "应用会替换原边界，不保留分区和空洞。可撤销。":"应用后自动启用研究区，保存任务后生效。");
  $("rectangle-error").textContent=warning;
  $("rect-west").focus();
});
$("rectangle-form").addEventListener("submit",event=>{
  event.preventDefault();
  try{
    const {task,draft,original}=rectangleChoice;
    if(current?.id!==task||regionDraft!==draft)throw Error("研究区已变更，请关闭后重新打开");
    const next={kind:"rectangle",bounds:getBounds("rect-")};
    if(original?.source_coordinate_system){
      next.source="edited_import";
      next.source_coordinate_system=original.source_coordinate_system;
      next.import_provenance=original.import_provenance;
    }
    if(editor.mode!=="pan")document.querySelector('[data-mode="pan"]').click();
    setRegion(next);
    $("rectangle-dialog").close();
    locateStudyRegion();
    $("west").focus();
  }catch(error){$("rectangle-error").textContent=error.message;}
});
$("has-region").addEventListener("change",()=>{
  try{
    const last=undo.at(-1);
    setRegion($("has-region").checked?(last||{kind:"rectangle",bounds:defaultBounds}):null);
    if(regionDraft)locateStudyRegion();
  }catch(error){$("has-region").checked=!!regionDraft;$("validation").textContent=error.message;}
});
$("save").addEventListener("click",saveTask);
$("map-view").addEventListener("change",event=>{
  if(!canDiscardDrawing()){
    $("map-view").value=editor.viewKey;
    event.stopImmediatePropagation();
    return;
  }
  editor.setView($("map-view").value);
});
// 未闭合的草图不属于上一次提交的研究区，不能通过其它入口误用上一次的范围。
for(const id of ["search-current-region","export-region","import-region","region-rectangle","has-region","fit-region"]){
  $(id).addEventListener("click",event=>{
    if(!drawingPending())return;
    event.preventDefault();event.stopImmediatePropagation();
  },true);
}
$("fit-region").addEventListener("click",locateStudyRegion);
function applyBasemap(){
  const key=$("basemap-select").value,item=basemapCatalog.find(entry=>entry.key===key);
  const grid=$("basemap-grid").checked;
  const canSwitch=key==="trek"?editor.tileErrors&&!editor.tileLoaded:
    key==="4k"&&["failed","interrupted","invalid"].includes(item?.state);
  $("offline-map").hidden=!canSwitch||!availableOfflineMap();
  $("basemap-strength").hidden=$("basemap-info").hidden=key==="none";
  applyBasemapOpacity();editor.gridLayer.setVisible(grid);
  const note=$("map-note");if(key!=="trek")editor.setTrek(null,false);
  if(key==="trek"){
    editor.setBasemap(null,false);
    if(!editor.trekConfig)editor.setTrek(trekConfig,true);
    note.textContent=editor.tileLoaded?`LROC 高清 · 已载入 ${editor.tileLoaded} 块${editor.tileErrors?" · 部分瓦片不可用":""}`:"NASA LROC 高清瓦片 · 放大按需加载";
    note.dataset.state=editor.tileErrors?"partial":editor.tileLoaded?"ready":"loading";
    $("basemap-progress").textContent="全球 WAC约100m；|纬度|≥85.5°叠加NAC，末级瓦片约4.2m。阴影/无数据区域不代表有影像细节。";
  }
  else if(key==="none"){editor.setBasemap(null,false);note.textContent="无底图 · 坐标编辑";note.dataset.state="disabled";$("basemap-progress").textContent="";}
  else if(item?.available){
    editor.setBasemap(item.metadata,true);note.textContent=`NASA ${key.toUpperCase()} · 仅供浏览`;
    if(note.dataset.source!==item.metadata.url)note.dataset.state="loading";
    note.dataset.source=item.metadata.url;
    $("basemap-progress").textContent=`离线缓存可用 · ${item.metadata.width} × ${item.metadata.height} · NASA SVS / LRO / LROC / LOLA`;
  }else{
    editor.setBasemap(null,false);note.textContent="底图尚不可用 · "+(grid?"显示坐标网格":"可在图层中切换");note.dataset.state="unavailable";
    const states={not_prepared:"尚未准备",queued:"排队准备",downloading:"下载中",processing:"生成浏览副本",failed:"准备失败",interrupted:"准备已中断",invalid:"缓存无效"};
    const bytes=item?.downloaded_bytes??0,total=item?.total_bytes;
    const progress=bytes?" · "+mapSize(bytes)+(total?" / "+mapSize(total):""):
      item?.estimated_bytes?" · 预计下载 "+mapSize(item.estimated_bytes):"";
    $("basemap-progress").textContent=(states[item?.state]||"不可用")+progress+(item?.error?" · "+item.error:"");
  }
  const prepare=$("basemap-prepare");
  prepare.hidden=["trek","none"].includes(key)||!!item?.available;
  prepare.disabled=prepare.hidden||basemapBusy.has(key)||(mapPreparing(item)&&!basemapRefreshFailed);
  prepare.textContent=basemapRefreshFailed?"刷新状态":mapPreparing(item)?"准备中…":
    ["failed","interrupted","invalid"].includes(item?.state)?"重新准备":"下载底图";
}
function mapSize(bytes){return (bytes/1024**2).toFixed(1)+" MiB";}
function mapPreparing(item){return ["queued","downloading","processing"].includes(item?.state);}
function availableOfflineMap(){return basemapCatalog.some(item=>item.key==="2k"&&item.available);}
function applyBasemapOpacity(){
  const input=$("basemap-opacity");
  $("basemap-level").textContent=input.value+"%";
  input.setAttribute("aria-valuetext",input.value+"%");
  editor.setOpacity(Number(input.value)/100);
}
const basemapBusy=new Set();
let basemapVisit=0,basemapRefreshFailed=false;
async function refreshBasemaps(){
  const ticket=++basemapVisit;
  if(basemapPoll)clearTimeout(basemapPoll);
  let items;
  try{items=await api("basemaps");}
  catch(error){
    if(ticket!==basemapVisit)return;
    basemapRefreshFailed=true;applyBasemap();
    throw error;
  }
  if(ticket!==basemapVisit)return;
  const before=basemapCatalog;
  basemapCatalog=items;basemapRefreshFailed=false;applyBasemap();
  const key=$("basemap-select").value,item=items.find(entry=>entry.key===key);
  if(item&&!mapPreparing(item)&&mapPreparing(before.find(entry=>entry.key===key))&&
      !$("map-panel").hidden)basemapResult(item);
  if(items.some(mapPreparing))basemapPoll=setTimeout(()=>refreshBasemaps().catch(fail),1500);
}
function basemapResult(item){
  if(item.available)status("NASA "+item.key.toUpperCase()+" 底图已就绪，可离线浏览。");
  else if(mapPreparing(item))status("底图正在准备，关闭窗口后下载仍可继续。");
  else status("底图未就绪。"+(item.error||"请在「图层」中重试。"),true);
}
async function saveMapDisplay(){
  applyBasemap();const value={source:$("basemap-select").value,opacity:Number($("basemap-opacity").value)/100,show_grid:$("basemap-grid").checked};
  displaySave=displaySave.catch(()=>{}).then(()=>api("basemaps/preferences","PUT",value));await displaySave;
}
$("basemap-select").addEventListener("change",()=>saveMapDisplay().catch(fail));
$("basemap-opacity").addEventListener("input",applyBasemapOpacity);
$("basemap-opacity").addEventListener("change",()=>saveMapDisplay().catch(fail));
$("basemap-grid").addEventListener("change",()=>saveMapDisplay().catch(fail));
$("basemap-prepare").addEventListener("click",async()=>{
  const key=$("basemap-select").value;
  if(!["2k","4k"].includes(key)||basemapBusy.has(key))return;
  basemapBusy.add(key);$("basemap-prepare").disabled=true;
  try{
    if(!basemapRefreshFailed)await api("basemaps/"+key+"/prepare","POST",{});
    await refreshBasemaps();
    const item=basemapCatalog.find(entry=>entry.key===key);
    if(item&&key===$("basemap-select").value)basemapResult(item);
  }catch(error){fail(error);}
  finally{basemapBusy.delete(key);applyBasemap();}
});
$("basemap-info").addEventListener("click",()=>{
  const key=$("basemap-select").value,item=basemapCatalog.find(entry=>entry.key===key);
  const box=$("basemap-summary"),meta=item?.metadata,trek=key==="trek";
  const add=(name,value)=>{if(value)box.append(node("dt",name),node("dd",value));};
  box.replaceChildren();
  add("底图",trek?"LROC 高清瓦片":item?.title);
  add("来源",trek?trekConfig?.credit:meta?.credit||"NASA SVS / LRO / LROC / LOLA");
  if(trek){
    add("可用范围","按视图联网加载，已缓存的瓦片可离线浏览。");
    add("分辨率",trekConfig?.notice);
    add("缓存目录",trekConfig?.cache);
  }else if(item?.available){
    add("离线使用","可用 · "+meta.width+" × "+meta.height+" 像素");
    add("文件大小",(meta.source_bytes?"原文件 "+mapSize(meta.source_bytes)+" · ":"")+"浏览图 "+mapSize(meta.bytes));
    add("校验","浏览图与本地记录一致");
  }else add("当前状态",$("basemap-progress").textContent);
  add("资源页",trek?trekConfig?.source_url:item?.source_page);
  $("basemap-record").open=false;
  $("basemap-detail").textContent=JSON.stringify(trek?trekConfig:item||{notice:"当前未选择底图"},null,2);
  $("basemap-dialog").showModal();
});
document.addEventListener("moon-basemap-state",event=>{
  if(event.detail.state==="loading")$("map-note").dataset.state="loading";
  if(event.detail.state==="error"){$("map-note").textContent="底图加载失败 · 坐标编辑仍可使用";$("map-note").dataset.state="error";}
  else if(event.detail.state==="ready"){$("map-note").dataset.state="ready";}
});
// 共用一个详情框。切走、改看其他影像或打开其他对话框后，旧请求只保留已写入的记录。
let productVisit=0;
function invalidateProductRead(){productVisit++;}
function beginProductRead(){
  const visit=++productVisit,task=current?.id,opened=taskTicket;
  const modal=document.querySelector("dialog[open]");
  return ()=>visit===productVisit&&task===current?.id&&opened===taskTicket&&
    document.querySelector("dialog[open]")===modal;
}
function openProductSummary(record){
  invalidateProductRead();
  const dialog=$("product-dialog"),raw=$("product-detail");
  raw.closest("details").open=false;
  raw.textContent=window.recordJSON.stringify(record);
  dialog.showModal();
  dialog.scrollTop=0;
}
function showProduct(record){
  const root=$('product-summary');root.replaceChildren();const meta=record.metadata,label=meta.label_metadata;
  const name=record.path?.split("/").pop();
  const identity=node("strong",[name,meta.product_id].filter((v,i,a)=>v&&a.indexOf(v)===i).join(" · "));
  identity.title=record.path||"";
  root.append(identity);
  if(meta.camera_sampling)showSampling(root,meta.camera_sampling,record.id,record);
  if(meta.camera_diagnostic){const camera=meta.camera_diagnostic;root.append(node('h3',camera.status==='passed_single_point'?'历史中心点相机诊断成功 · 不是全景质量验证':'历史中心点相机诊断失败'));
    root.append(node('p',`检查时间：${new Date(camera.checked_at).toLocaleString('zh-CN')}`,'muted'));
    if(camera.point)root.append(node('p',`像元 (${camera.point.sample}, ${camera.point.line}) · 纬度 ${camera.point.latitude}° · 东经 ${camera.point.longitude}° · 样本分辨率 ${camera.point.sample_resolution_m} m/像元`));
    if(camera.error)root.append(node('p',camera.error,'error'));
    if(camera.missing_kernel){
      root.append(node('p',`${camera.missing_kernel.relative_path||''} · ${camera.missing_kernel.detail}`,'muted'));
      if(camera.missing_kernel.supported){const repair=node('button','生成隔离辅助数据修复计划');
        repair.addEventListener('click',async()=>{
          const active=beginProductRead();
          repair.disabled=true;
          try{
            const plan=await api(`tasks/${current.id}/products/${record.id}/camera-repair-plan`,'POST',{});
            if(active()&&repair.isConnected)window.setupUI.reviewPlan(plan);
          }catch(error){if(active()&&repair.isConnected)fail(error);}
          finally{repair.disabled=false;}
        });
        root.append(repair);}
    }
    if(!camera.moon_target_declared)root.append(node('p','标签未声明 Moon；不能据此进入当前月球流程','error'));
    root.append(node('p',camera.notice,'muted'));
  }
  if(meta.raster_failure)root.append(node("p","栅格检查失败 · "+new Date(meta.raster_failure.checked_at).toLocaleString("zh-CN")+" · "+meta.raster_failure.detail,"error"));
  const source=meta.production_source||record.inferred_source;
  if(source)root.append(node("p","工作台成果 · "+source.title+" · 版本 "+source.revision+" · 运行 "+source.run_id+
    (source.width?" · "+source.width+" × "+source.height:"")+(record.inferred_source?" · 根据原运行记录识别":"")+" · 科学质量待核验"));
  if(meta.raster_metadata&&!meta.raster_failure){const raster=meta.raster_metadata;root.append(node('h3','栅格空间信息 · 仅头部检查'));
    root.append(node('p',`${raster.width} × ${raster.height} · ${raster.band_count} 波段 · ${raster.crs_name||'坐标定义未通过检查'}`));
    if(record.id===referenceDemDraft?.product_id){
    for(const check of raster.checks)root.append(node('p',`${check.status==='passed'?'✓':'待处理'} ${check.detail}`,check.status==='passed'?'muted':'error'));
    root.append(node('p',raster.notice,'muted'));
    }else root.append(node("p","已读取头部 · "+new Date(raster.checked_at).toLocaleString("zh-CN")+" · 仿射参数 "+(raster.geotransform?.join(", ")||"未知")+"。未检查有效像元和科学精度。","muted"));
  }
  root.append(node('h3',label?'标签声明 · 科学状态未验证':'尚未读取影像标签'));
  if(label){
    const fields=label.fields,table=node('table');
    const rows=[['格式',label.format.toUpperCase()],['来源',label.source_path],['产品 ID',fields.product_id],['任务 / 平台',[fields.mission,fields.platform].filter(Boolean).join(' / ')||null],['仪器',fields.instrument],['天体',fields.target],['观测开始',fields.observed_at],['观测结束',fields.stop_time],['尺寸',fields.samples&&fields.lines?`${fields.samples} × ${fields.lines}${fields.bands?' × '+fields.bands+' 波段':''}`:null],['像元存储',fields.pixel_type|| (fields.sample_bits?fields.sample_bits+' bit':null)]];
    if(label.pds4){
      rows.push(['逻辑标识',fields.logical_identifier],['归档版本',fields.version_id],
        ['处理级别',[fields.level,fields.processing_level].filter(Boolean).join(' / ')||null],
        ['轨道号',fields.orbit_number],['分辨率 (m/px)',fields.resolution_m],
        ['入射角 / 出射角 / 相位角 (°)',[fields.incidence_deg,fields.emission_deg,fields.phase_deg].map(v=>v??'—').join(' / ')],
        ['足迹',fields.footprint?'已读取月球边界':'未获得可用边界'],
        ['关联文件',label.pds4.file_name],['声明字节数',label.pds4.file_size],['声明 MD5（未核验）',label.pds4.md5_checksum]);
      for(const [name,key] of [['中心','center'],['星下点','sub_spacecraft'],['太阳直射点','sub_solar']]){
        const lon=fields[key+'_longitude'],lat=fields[key+'_latitude'];
        if(lon!=null&&lat!=null)rows.push([name+'经纬度 (°)',lon+' / '+lat]);
      }
    }
    for(const [title,value] of rows){
      const row=node('tr');row.append(node('td',title),node('td',value??'未声明 / 未识别'));table.append(row);
    }
    root.append(table);
    if(meta.label_conflicts?.length)root.append(node('p','来源字段不一致：'+meta.label_conflicts.join('、')+'。原始值均已保留，请核对来源。','error'));
    for(const warning of label.warnings)root.append(node('p',warning,'error'));
    root.append(node('p',label.notice,'muted'));
    if(label.pds4){
      const original=node('details');
      original.append(node('summary','完整 PDS4 XML 标签'),node('pre',label.raw_label));
      root.append(original);
    }
  }else root.append(node('p','可在这行的「更多操作」中读取影像标签。导入目录时不会自动读取内嵌标签。','muted'));
  openProductSummary(record);
}
function reflectStart(){
  const start=$("create-form").elements.start.value;
  $("create-submit").textContent=({study:"创建并划定区域",search:"创建并去检索",local:"创建并选择文件"})[start];
  const intro={
    catalog:start==="local"?"先整理和勾选文件。已有正射 TIFF 可在导入后选择镶嵌。":"先找影像、比较覆盖范围并准备下载清单。之后仍可做影像处理。",
    reference_ortho:"用已有高程模型（DEM）逐景校正原始影像，生成正射影像。",
    stereo_dem:"用不同角度拍摄的两景影像，重建数字高程模型（DEM）。",
    dom:"用已有高程模型（DEM）校正原片，拼成数字正射影像图（DOM）。"
  };
  const scope=start==="study"?" 区域用于选片，出图时可另选范围。":start==="search"?" 可按日期、编号或分辨率查找，无需先画区域。":"";
  $("goal-hint").textContent=(intro[$("create-goal").value]||"可在影像处理时另选成果。")+scope;
}
function showCreate(event){
  const form=$("create-form");
  if(saving||form.getAttribute("aria-busy")==="true"||$("create-dialog").open)return;
  form.reset();
  $("create-goal").value="catalog";
  form.elements.start.value=event?.currentTarget?.dataset.createStart||"search";
  reflectStart();
  $("create-error").textContent="";
  $("create-dialog").showModal();
  $("create-name").focus();
}
$("create-form").addEventListener("change",reflectStart);
$("create-name").addEventListener("input",()=>{$("create-error").textContent="";});
for(const button of document.querySelectorAll("#new-task,[data-create-start]"))button.addEventListener("click",showCreate);
$("cancel-create").addEventListener("click",()=>$("create-dialog").close());
$("create-dialog").addEventListener("cancel",event=>{
  if($("create-form").getAttribute("aria-busy")==="true")event.preventDefault();
});
$("create-form").addEventListener("submit",async event=>{
  event.preventDefault();
  const form=event.currentTarget,submit=$("create-submit");
  if(submit.disabled)return;
  const name=$("create-name").value.trim();
  if(!name){
    $("create-error").textContent="请输入任务名称";
    $("create-name").focus();
    return;
  }
  if(!canLeave())return;
  const startAt=form.elements.start.value;
  form.setAttribute("aria-busy","true");
  const fields=Array.from(form.elements).filter(item=>!item.disabled);
  for(const field of fields)field.disabled=true;
  submit.textContent="正在创建…";
  try{
    const task=await api("tasks","POST",{name,goal:$("create-goal").value});
    $("create-dialog").close();
    await openTask(task.id,{startAt,created:task});
  }catch(error){
    if($("create-dialog").open)$("create-error").textContent=error.message;
    else fail(error);
  }finally{
    form.removeAttribute("aria-busy");
    for(const field of fields)field.disabled=false;
    reflectStart();
  }
});
// 搜索框可暂存新词。刷新、翻页和勾选完成时只读取已经提交的条件。
function catalogBulkControls(){
  const {selected=0,total=0,matched=0}=catalogPage||{};
  const pending=!!catalogPage&&($("catalog-search").value!==catalogPage.applied.q||
    catalogQuery!==catalogPage.applied.q||catalogConditions!==catalogPage.conditions);
  const submit=$("catalog-search-submit");
  submit.textContent=pending?"按新条件搜索":"搜索";
  submit.classList.toggle("primary",pending);
  const busy=selectionPending||pending||readingCatalog;
  $("catalog-unlink").disabled=busy||!selected;
  $("catalog-select-all").disabled=busy||selected===total;
  $("catalog-clear-all").disabled=busy||!selected;
  $("catalog-conditions").disabled=busy||!total;
  const allMatched=matched===catalogPage?.items.length&&catalogPage.items.every(i=>i.selected);
  $("catalog-select-matches").disabled=busy||!matched||selected===total||allMatched;
  $("catalog-export").disabled=selectionPending||!selected;
  $("catalog-export").title=selected?"导出所有已勾选的 "+selected+" 项，含筛选外的勾选":"请先勾选需要导出的影像";
  $("check-page").disabled=readingCatalog||!products.length||checkingCatalog===catalogPage;
  const prev=$("catalog-prev"),next=$("catalog-next");
  prev.hidden=next.hidden=!catalogPage?.offset&&!catalogPage?.has_more;
  prev.disabled=readingCatalog||!catalogPage?.offset;
  next.disabled=readingCatalog||!catalogPage?.has_more;
}
$("catalog-search").addEventListener("input",catalogBulkControls);
function catalogSelectionControls(){
  const {selected=0,total=0,matched=0}=catalogPage||{};
  catalogBulkControls();
  $("catalog-process").disabled=selectionPending||!selected;
  $("catalog-process").classList.toggle("primary",!!selected);
  $("catalog-import").classList.toggle("primary",!total);
  $("catalog-unlink").textContent=`从本任务移除 ${selected} 项`;
  $("catalog-unlink").title=`解除跨页勾选的 ${selected} 项任务引用，包含筛选范围外的勾选，磁盘文件保留`;
  $("local-camera").disabled=selectionPending||!catalogPage||!!$("local-camera").dataset.busy;
  $("local-camera-hint").hidden=true;
  const filtered=!!catalogPage?.applied?.q?.trim()||!!Object.keys(catalogConditions).length;
  const panel=$("input-panel"),all=$("catalog-select-all"),matches=$("catalog-select-matches");
  panel.classList.toggle("no-inputs",!!catalogPage&&!total);
  $("catalog-empty").textContent=total?
    `没有匹配的文件。可修改条件或点「重置筛选」查看全部 ${total} 项，已有勾选保留。`:
    "导入本地影像后，勾选要处理的文件。原文件保留在原位置。";
  const slot=$(filtered?"catalog-more":"catalog-select-slot");
  if(all.parentElement!==slot)slot.prepend(all);
  $("catalog-select-slot").hidden=filtered;
  all.textContent=filtered?`全选本任务 ${total} 项`:`全选 ${total} 项`;
  all.title=matched<total?`含筛选外的 ${total-matched} 项`:"跨页全选本任务全部本地输入";
  matches.hidden=!filtered;
  matches.textContent=`全选匹配 ${matched} 项`;
  const count=Object.keys(catalogConditions).length;
  $("catalog-conditions").textContent=count?"按条件选择 · "+count:"按条件选择";
  $("catalog-conditions").toggleAttribute("data-active",!!count);
  $("catalog-reset").disabled=selectionPending||!catalogPage;
  for(const box of $("products").querySelectorAll("input[type=checkbox]"))box.disabled=selectionPending;
}
async function changeCatalogSelection(payload,check){
  if(selectionPending||!catalogPage)return;
  const taskId=current.id,bulk="all" in payload;
  selectionPending=true;catalogSelectionControls();
  let saved=false;
  try{
    const result=await api(`tasks/${taskId}/selection`,bulk?"PUT":"POST",payload);
    saved=true;
    if(current?.id!==taskId)return;
    await loadCatalog();
    if(bulk&&current?.id===taskId)status(payload.all?`已勾选全部 ${result.selected} 个本地输入`:"已取消全部勾选，任务引用和磁盘文件均保留");
  }catch(error){
    if(!saved&&check)check.checked=!payload.selected;
    if(current?.id===taskId)fail(saved?new Error("选择已保存，刷新本地输入失败。"+error.message):error);
  }finally{
    selectionPending=false;catalogSelectionControls();
  }
}
$("catalog-select-all").onclick=()=>{
  if(!catalogPage)return;
  const {matched,total}=catalogPage;
  if(matched<total&&!confirm(`勾选本任务的全部 ${total} 项？其中 ${total-matched} 项在当前筛选范围之外。`))return;
  changeCatalogSelection({all:true});
};
async function unlinkCatalog(single){
  if(selectionPending||!catalogPage)return;
  const owner=current.id,page=catalogPage,request=catalogRequest;
  selectionPending=true;catalogSelectionControls();
  try{
    const [ids,match]=single?[[single.id],null]:await Promise.all([
      api("tasks/"+owner+"/catalog-selected"),window.imagePicker.localPreview(page.applied)
    ]);
    if(current?.id!==owner)return;
    if(request!==catalogRequest||page!==catalogPage)throw Error("列表已更新，请重新核对要移除的文件。");
    let scope=single?"文件 "+single.path:"";
    if(!single){
      const selected=new Set(ids),pages=new Set();
      const visible=page.items.filter(row=>selected.has(row.id)).length;
      if(ids.length!==page.selected||match.ids.length!==page.matched||
         page.items.some((row,i)=>row.id!==match.ids[page.offset+i]||row.selected!==selected.has(row.id))){
        await loadCatalog();
        throw Error("勾选或筛选结果已变，已刷新列表。请核对后再移除。");
      }
      if(!ids.length)return;
      if(ids.length>20000)throw Error("每次最多移除 20000 项任务引用，请分批勾选。");
      let inside=0;
      match.ids.forEach((id,i)=>{if(selected.has(id)){inside++;pages.add(Math.floor(i/page.limit));}});
      scope=`筛选内 ${inside} 项（涉及 ${pages.size} 页），本页 ${visible} 项，其他页 ${inside-visible} 项。\n`+
        `本次范围还包含筛选外 ${ids.length-inside} 项。`;
    }
    const protectedIds=new Set([referenceDemDraft?.product_id,current.reference_dem?.product_id]);
    const protectedCount=ids.filter(id=>protectedIds.has(id)).length;
    if(protectedCount){
      const warning=`受保护的参考 DEM 有 ${protectedCount} 项，本次未移除任何引用。\n${scope}\n`+
        (single?"请先解除绑定并保存任务。":"请先取消勾选参考 DEM，或解除绑定并保存任务。");
      alert(warning);throw Error(warning);
    }
    if(!confirm(`从本任务移除 ${ids.length} 项引用？\n${scope}\n受保护项 0 项。磁盘原文件、其他任务的引用和历史运行记录均保留。需要时可重新导入。`))return;
    const result=await api("tasks/"+owner+"/catalog-unlink","POST",{ids,require_selected:!single});
    if(current?.id!==owner)return;
    await loadCatalog();await loadRuns();
    status("已移除 "+result.removed+" 项任务引用，磁盘文件保留");
  }catch(e){
    if(current?.id===owner){
      if(e.message.includes("勾选已变化"))await loadCatalog().catch(fail);
      fail(e);
    }
  }finally{selectionPending=false;catalogSelectionControls();}
}
$("catalog-unlink").onclick=()=>unlinkCatalog();
$("catalog-clear-all").onclick=()=>changeCatalogSelection({all:false});
async function markCatalogMatches(values,operation){
  if(selectionPending||!catalogPage)throw Error("本地输入正在更新，请稍后再选。");
  const owner=current.id,filters=window.imagePicker.localParams(values),input=$("catalog-search").value;
  const query=catalogQuery,conditions=catalogConditions;
  selectionPending=true;catalogSelectionControls();
  try{
    const r=await api("tasks/"+owner+"/catalog-match","POST",{operation,filters});
    if(current?.id!==owner)return;
    if(r.matched&&query===catalogQuery&&conditions===catalogConditions){
      if($("catalog-search").value===input)$("catalog-search").value=filters.q;
      catalogQuery=filters.q;catalogConditions=filters.conditions;catalogOffset=0;
    }
    await loadCatalog();
    if(current?.id===owner){
      status(r.matched?"跨页匹配 "+r.matched+" 景 · 本地勾选 "+r.selected+" 景":"没有匹配的本地输入，原勾选已保留");
      return r;
    }
  }finally{selectionPending=false;catalogSelectionControls();}
}
const catalogValues=()=>({q:catalogQuery,...catalogConditions});
$("catalog-select-matches").onclick=()=>markCatalogMatches(catalogPage.applied,"add").catch(fail);
$("catalog-reset").onclick=()=>{
  catalogConditions={};$("catalog-search").value=catalogQuery="";readCatalogPage(0);
};
function openCatalogConditions(after){
  const picker=window.imagePicker;
  picker.open({title:"按条件选择本地影像",fields:picker.localFields,initial:catalogValues(),
    note:" 只读取本任务索引。勾选后同步筛选列表。",selected:catalogPage.selected,
    valid:()=>!selectionPending,preview:picker.localPreview,apply:async(values,op)=>{
      const report=await markCatalogMatches(values,op);
      if(report?.matched)await after?.(report);
    }});
}
$("catalog-conditions").onclick=()=>openCatalogConditions();
// 文件同名时只显示足以区分目录的尾部。完整路径保留在标题中，文件身份始终使用原 ID。
function catalogFolderHints(items){
  const groups=new Map(),hints=new Map();
  for(const {path} of items){
    const name=path.slice(path.lastIndexOf("/")+1);
    if(!groups.has(name))groups.set(name,[]);
    groups.get(name).push(path);
  }
  for(const paths of groups.values()){
    if(paths.length<2)continue;
    const folders=paths.map(p=>p.split("/").slice(0,-1).reverse());
    const counts=new Map();
    for(const parts of folders){
      let suffix="";
      for(const part of parts){
        suffix=part+"/"+suffix;
        counts.set(suffix,(counts.get(suffix)||0)+1);
      }
    }
    folders.forEach((parts,i)=>{
      let suffix="";
      for(const part of parts){
        suffix=part+"/"+suffix;
        if(counts.get(suffix)===1)break;
      }
      hints.set(paths[i],suffix==="/"?"/":(suffix.startsWith("/")?"":"…/")+suffix.slice(0,-1));
    });
  }
  return hints;
}

function supportsCameraSampling(metadata){
  // 相机诊断使用内嵌标签。只有读取过标签或完成诊断后才提供多点检查。
  const fields=metadata.camera_diagnostic?.label_fields||metadata.camera_sampling?.label_fields||metadata.label_metadata?.fields;
  return ["SHADOWCAM","NACL","NACR"].includes(fields?.instrument?.toUpperCase())&&fields?.target?.toUpperCase()==="MOON";
}
function catalogFileSize(bytes){
  if(bytes<1024)return bytes+" B";
  if(bytes<1024**2)return (bytes/1024).toFixed(1)+" KiB";
  return (bytes/1024**2).toFixed(2)+" MiB";
}
function bindProductRead(button,task,product,action=""){
  button.addEventListener("click",async()=>{
    const active=beginProductRead();
    const url=`tasks/${task}/products/${product.id}`;
    const request=catalogRequest;
    button.disabled=true;
    let record;
    try{
      record=await (action?api(url+"/"+action,"POST",{}):api(url));
      if(!active()||request!==catalogRequest||!button.isConnected)return;
      if(record?.id!==product.id||record.path!==product.path)throw Error("返回记录与所选文件不符，请重新打开影像详情");
      if(action){
        await loadCatalog();
        if(!active()||!catalogPage?.items.some(item=>item.id===record.id&&item.path===record.path))return;
      }
      if(action==="label")status("标签已读取 · "+record.metadata.label_metadata.format+" · 仅标签声明，科学状态未验证");
      if(action==="camera")status(record.metadata.camera_diagnostic.status==="passed_single_point"?
        "中心点诊断成功，全景覆盖与科学质量尚未验证":"相机诊断失败，具体缺项和原始日志已保留");
      if(action==="raster")status("栅格头部已读取，像元内容和覆盖仍待核验");
      showProduct(record);
    }catch(error){
      if(!active())return;
      if(!record&&request!==catalogRequest)return;
      fail(error);
      if(!record&&action==="raster"){
        try{await loadCatalog();}catch(refresh){if(active())fail(refresh);}
      }
    }finally{button.disabled=false;}
  });
}
async function loadCatalog({notifyProduction=true,announce=false}={}){
  readingCatalog=true;catalogBulkControls();
  const extra=Object.keys(catalogConditions).length?"&conditions="+encodeURIComponent(JSON.stringify(catalogConditions)):"";
  const applied=catalogValues();
  const ticket=++catalogRequest,taskId=current.id;
  const active=()=>current?.id===taskId&&ticket===catalogRequest;
  let page;
  try{
    page=await api(`tasks/${taskId}/catalog-page?q=${encodeURIComponent(applied.q)}&offset=${catalogOffset}${extra}`);
  }catch(error){
    if(!active())return;
    // 保留当前已显示的范围。未成功的新搜索词仍在输入框里，可直接重试。
    catalogOffset=catalogPage?.offset||0;
    if(catalogPage){catalogQuery=catalogPage.applied.q;catalogConditions=catalogPage.conditions;}
    readingCatalog=false;catalogBulkControls();
    throw error;
  }
  if(!active())return;
  if(catalogOffset&&!page.items.length){catalogOffset=0;return loadCatalog({notifyProduction,announce});}
  readingCatalog=false;
  const wrapper=$("products").closest(".table-wrap");
  const scrollTop=catalogPage?.offset===page.offset?wrapper.scrollTop:0;
  const expanded=new Set([...$("products").querySelectorAll("details[open]")].map(item=>item.dataset.id));
  catalogPage=page;page.applied=applied;page.conditions=catalogConditions;products=page.items;$("products").replaceChildren();
  for(const product of products){const tr=node("tr"),check=node("input");check.type="checkbox";check.checked=product.selected;check.disabled=selectionPending;check.setAttribute("aria-label",`选择 ${product.metadata.product_id}`);
    check.addEventListener("change",()=>changeCatalogSelection({id:product.id,selected:check.checked},check));
    const td=node("td");td.append(check);tr.append(td);const metadata=product.metadata;
    const metadataLabels={filename_only_unverified:'仅文件名，未验证',user_sidecar_unverified:'用户伴随元数据，未验证',label_fields_unverified:metadata.label_metadata?.format==='pds4'?'PDS4 标签，科学状态未验证':'已读取标签声明，科学状态未验证',label_conflict_unverified:'来源字段不一致'};
    for(const text of [`${metadata.product_id} / ${metadata.instrument||"仪器未知"}${metadata.target?' / '+metadata.target:''}`,product.path,catalogFileSize(product.size),`${metadataLabels[metadata.metadata_status]||'元数据待核验'} / 校验未计算`])tr.append(node("td",text));
    tr.children[2].style.whiteSpace="break-spaces";
    tr.children[2].title=product.path;
    tr.children[3].title=product.size.toLocaleString("zh-CN")+" 字节";
    const state=node("td"),label=node("span",availabilityLabels[product.availability]||"尚未检查");
    label.title=[product.availability_checked_at?new Date(product.availability_checked_at).toLocaleString("zh-CN"):"",product.availability_detail||""].join(" · ");
    if(["changed","metadata_changed","missing","not_file","inaccessible"].includes(product.availability))label.className="error";
    const detail=node("button","查看详情");bindProductRead(detail,taskId,product);
    const readLabel=node('button','读取影像标签');readLabel.dataset.readLabel=product.id;
    readLabel.title='读取 PDS4 XML（最多 4 MiB）或 PDS3/ISIS 标签（最多 256 KiB），不解码像元';
    bindProductRead(readLabel,taskId,product,"label");
    const more=node("details"),actions=node("div",undefined,"button-row");
    more.dataset.id=product.id;more.open=expanded.has(product.id);
    actions.append(readLabel);more.append(node("summary","更多操作"),actions);
    state.append(label,detail,more);tr.classList.toggle("is-selected",product.selected);
    if(/\.cub$/i.test(product.path)){
      const camera=node('button','中心点相机诊断');camera.dataset.cameraDiagnostic=product.id;
      camera.title='只读计算几何，可能读取该像元；不初始化或写回 CUB，不验证全景覆盖或科学精度';
      bindProductRead(camera,taskId,product,"camera");
      actions.append(camera);
      if(supportsCameraSampling(metadata))actions.append(samplingButton(product,taskId));
      else if(!metadata.label_metadata)readLabel.title+="。读取后可确认此影像支持的相机检查。";
    }
    const src=metadata.production_source||product.inferred_source;
    if(/\.tiff?$/i.test(product.path)){
      const inspect=node('button','检查栅格空间信息');inspect.dataset.inspectRaster=product.id;
      bindProductRead(inspect,taskId,product,"raster");
      actions.append(inspect);
      const raster=metadata.raster_metadata,kind=raster?.workbench_product||src?.role;
      if((!kind||["dem","reference"].includes(kind))&&
          !raster?.checks?.some(c=>c.id==="terrain_kind"&&c.status==="blocked")){
        const choose=node('button','设为参考地形');choose.dataset.referenceDem=product.id;
        choose.disabled=['changed','metadata_changed','missing','inaccessible','not_file'].includes(product.availability);
        choose.title=choose.disabled?'请先重新导入有效文件':'检查地形文件，确认高程约定后绑定。检查方案时核对出图范围';
        choose.addEventListener('click',()=>window.referenceDemUI.openLocal(product));
        actions.append(choose);
      }
    }
    const unlink=node("button","从本任务移除");
    unlink.onclick=()=>unlinkCatalog(product);actions.append(unlink);
    if(src)tr.children[4].textContent=src.title+" · 版本 "+src.revision+" · 运行 "+src.run_id.slice(0,8)+" · 科学质量待核验";
    const issue=metadata.raster_failure,r=metadata.raster_metadata;
    if(issue||r){
      const stale=["changed","metadata_changed","missing","not_file","inaccessible"].includes(product.availability);
      const note=node("div",stale?"栅格检查已过期":issue?(issue.read_error?"栅格不可读 · ":"检查未完成 · ")+issue.detail:
        "头部已读 · "+r.width+" × "+r.height+" · "+r.band_count+" 波段",issue||stale?"error":"muted");
      note.title=new Date((issue||r).checked_at).toLocaleString("zh-CN");
      label.after(note);
    }
    tr.append(state);$("products").append(tr);}
  wrapper.scrollTop=scrollTop;
  renderReferenceDem();
  const inputRefresh=notifyProduction?window.productionUI?.catalogChanged():null;
  catalogSelectionControls();
  if(announce&&$("workspace").dataset.view==="input-panel")status(page.matched?
    `本页第 ${page.offset+1}–${page.offset+page.items.length} 项，共匹配 ${page.matched} 项`:"没有匹配的本地输入，已有勾选保持不变");
  await Promise.all([loadCatalogFootprints(),inputRefresh]);
}
async function loadCatalogFootprints(){
  // 本地选择跨页生效。同景检索记录只能补充已勾选的本地文件，切换检索后重新匹配。
  const ticket=++catalogFootprintRequest,taskId=current.id,session=onlineSession,page=catalogPage;
  const stale=()=>ticket!==catalogFootprintRequest||current?.id!==taskId||page!==catalogPage;
  catalogFootprintSession=session;
  for(const notice of $("products").querySelectorAll(".footprint-note"))notice.remove();
  editor.setCatalog([]);window.workbenchView.syncLayers();
  const summary=$("catalog-summary");
  const paging=page.offset||page.has_more;
  const base=(page.matched===page.total?`共 ${page.total} 项`:`匹配 ${page.matched} / ${page.total}`)+
    (paging?` · 第 ${Math.floor(page.offset/page.limit)+1}/${Math.ceil(page.matched/page.limit)} 页`:"")+
    (page.selected?` · ${paging||page.matched<page.total?"跨页":""}勾选 ${page.selected} 项`:page.matched?" · 请勾选要处理的文件":"");
  summary.textContent=base;
  summary.title="文件状态对应最后检查时间。黄色显示最多 200 幅勾选足迹。";
  if(!page.selected){
    page.hasFootprints=false;
    window.workbenchView.localLayout();
    return;
  }
  summary.textContent+=" · 读取足迹…";
  let footprints;
  try{
    footprints=await api(`tasks/${taskId}/footprints`+(session?"?search_id="+encodeURIComponent(session):""));
  }catch(error){
    if(stale())return;
    catalogFootprintSession=undefined;
    page.hasFootprints=false;
    window.workbenchView.localLayout();
    summary.textContent=base+" · 足迹读取失败";
    summary.title=error.message;
    return;
  }
  if(stale())return;
  if(session!==onlineSession)return loadCatalogFootprints();
  editor.setCatalog(footprints);window.workbenchView.syncLayers();
  const count=footprints.length,fromSearch=footprints.filter(item=>item.metadata.footprint_source==="search").length;
  const limited=count===200&&page.selected>count;
  const byId=new Map(footprints.map(item=>[item.id,item.metadata.footprint_source]));
  page.items.forEach((item,index)=>{
    if(!item.selected||!count)return;
    const note=byId.has(item.id)?(byId.get(item.id)==="search"?"足迹来自同景检索":""):
      limited?"未列入前 200 幅足迹":"暂无可用足迹";
    if(note)$("products").rows[index].cells[1].append(node("small",note,"footprint-note"));
  });
  summary.textContent=!count?base+" · 暂无可用足迹":base+` · 足迹 ${count}`+(fromSearch?` · 检索补充 ${fromSearch}`:"")+
    (limited?"（已达显示上限）":page.selected>count?` · 缺足迹 ${page.selected-count}`:"");
  page.hasFootprints=count>0;
  window.workbenchView.localLayout();
  if(fromSearch)summary.title+=`其中 ${fromSearch} 个按同一任务内相同景号的检索记录定位。`;
  if(!limited&&page.selected>count)summary.title+="缺少足迹的输入未绘制，可尝试读取影像标签或导入伴随元数据。";
}
$("check-page").addEventListener("click",async()=>{
  const page=catalogPage,opened=taskTicket,owner=current?.id;
  if(!page?.items.length||checkingCatalog===page||readingCatalog)return;
  checkingCatalog=page;catalogBulkControls();
  let request=catalogRequest;
  const active=()=>opened===taskTicket&&request===catalogRequest&&checkingCatalog===page;
  try{
    const result=await api(`tasks/${owner}/availability`,"POST",{ids:page.items.map(p=>p.id)});
    if(!active())return;
    const refresh=loadCatalog();
    request=catalogRequest;
    await refresh;
    if(active()&&$("workspace").dataset.view==="input-panel")status(`本页文件检查完成：${result.checked}/${result.requested} · 未读取影像内容${result.truncated?" · 已达时间限制，请继续检查":""}`);
  }catch(error){if(active())fail(error);}
  finally{if(checkingCatalog===page){checkingCatalog=null;catalogBulkControls();}}
});
function readCatalogPage(offset){
  catalogOffset=offset;
  loadCatalog({announce:true}).catch(fail);
}
$("catalog-search-form").addEventListener("submit",event=>{
  event.preventDefault();
  const search=$("catalog-search");
  search.value=catalogQuery=search.value.trim();
  readCatalogPage(0);
});
$("catalog-prev").addEventListener("click",()=>readCatalogPage(Math.max(0,catalogPage.offset-catalogPage.limit)));
$("catalog-next").addEventListener("click",()=>readCatalogPage(catalogPage.offset+catalogPage.limit));
function pathHint(value){
  if(!value.trim())return "请填写后台主机上的文件或目录路径。";
  if(/^["'“‘]/.test(value.trimStart()))return "请去掉路径外层的引号。保留文件名中的空格和中文。";
  if(!value.startsWith("/"))return "请粘贴以 / 开头的绝对路径。不能使用 ~、相对路径或 file:// 地址。";
  return "";
}
function offerPathExample(button,code,field,visit=()=>null){
  let request=0;
  const reset=()=>{++request;button.textContent="复制示例";};
  field.addEventListener("input",reset);
  button.onclick=async()=>{
    // 复制权限可能在改路径或重开窗口后才返回。旧请求也不能抢占当前选区。
    reset();
    const ticket=request,task=taskTicket,opened=visit(),path=field.value;
    const active=()=>ticket===request&&task===taskTicket&&opened===visit()&&
      field.value===path&&button.getClientRects().length;
    try{
      await navigator.clipboard.writeText(code.textContent);
      if(active())button.textContent="已复制";
    }catch{
      if(!active())return;
      try{
        const range=document.createRange(),selection=window.getSelection();
        range.selectNodeContents(code);selection.removeAllRanges();selection.addRange(range);
        button.textContent="请按 Ctrl+C";
      }catch{button.textContent="请手动复制示例";}
    }
  };
}
if(!window.webkit?.messageHandlers?.chooseDirectory){
  $("catalog-path-help").hidden=false;
  offerPathExample($("catalog-copy"),$("catalog-path-example"),$("catalog-path"),()=>catalogDialogVisit);
  // 仅为需输入本机路径的导入框提供示例，保留原生文件选择器和浏览器上传的独立行为。
  for(const [id,example] of [["dem-path","/data/月球南极/参考 DEM.tif"],["location-path","/data/影像 A"],
      ["lx-path","/data/测高/光斑 01.csv"],["aux-file","/data/lro/kernels/ik/lro_instruments_v12.ti"]]){
    const field=$(id),help=node("details",undefined,"path-example"),code=node("code",example);
    const copy=node("button","复制示例");copy.type="button";offerPathExample(copy,code,field);
    help.append(node("summary","后台主机路径示例"),node("p","请填写工作台后台所在电脑的绝对路径，保留中文和空格，不加引号。浏览器不上传文件。"),code," ",copy);
    field.closest(".path-field,.dc-line").after(help);
  }
}
function catalogReply(text,bad=false){
  const message=$("catalog-result");
  message.textContent=text;
  message.classList.toggle("error",bad);
  message.classList.toggle("muted",!bad);
}
// 索引请求按任务串行。关闭窗口不取消索引，重新打开也不接管旧窗口的关闭和聚焦动作。
const catalogImports=new Map();
let catalogDialogVisit=0;
function catalogImportBusy(busy){
  $("catalog-path").readOnly=busy;
  $("catalog-recursive").disabled=busy;
  for(const button of $("catalog-form").querySelectorAll('[type="submit"],[data-folder]'))button.disabled=busy;
  if(busy)catalogReply("正在建立索引，不读取影像像元。关闭窗口后仍会继续。");
}
$("catalog-path").oninput=event=>{
  const field=$("catalog-path"),single=event.detail?.singleFile===true;
  field.removeAttribute("aria-invalid");field.title=field.value;
  $("catalog-recursive-field").hidden=single;
  const trailing=field.value.length-field.value.trimEnd().length;
  $("catalog-filename").hidden=!single&&!trailing;
  $("catalog-filename").textContent=[
    single?"所选文件 · "+field.value.split("/").pop():"",
    trailing?"路径末尾有 "+trailing+" 个空白字符，按原样查找。":""
  ].filter(Boolean).join(" · ");
  if(single)$("catalog-recursive").checked=false;
  catalogReply("");
};
$("catalog-import").addEventListener("click",()=>{
  if(!current||$("catalog-dialog").open)return;
  ++catalogDialogVisit;
  const pending=catalogImports.get(current.id);
  $("catalog-path").removeAttribute("aria-invalid");
  $("catalog-copy").textContent="复制示例";
  catalogReply("");
  if(pending){
    $("catalog-path").value=pending.path;
    $("catalog-recursive").checked=pending.recursive;
  }
  catalogImportBusy(!!pending);
  $("catalog-dialog").showModal();
  $("catalog-path").focus();
});
$("catalog-form").addEventListener("submit",async event=>{
  event.preventDefault();
  const dialog=$("catalog-dialog"),field=$("catalog-path"),taskId=current.id;
  if(!dialog.open||catalogImports.has(taskId))return;
  const path=field.value,recursive=!$("catalog-recursive-field").hidden&&$("catalog-recursive").checked;
  const visit=catalogDialogVisit,original=()=>dialog.open&&catalogDialogVisit===visit&&field.value===path;
  const reply=(text,bad=false)=>dialog.open?catalogReply(text,bad):status(text,bad);
  const invalid=text=>{
    reply(text,true);
    if(!original())return;
    field.setAttribute("aria-invalid","true");
    field.focus();
  };
  const hint=pathHint(path);
  if(hint)return invalid(hint);
  catalogImports.set(taskId,{path,recursive});
  catalogImportBusy(true);
  let saved=false;
  try{
    const result=await api(`tasks/${taskId}/catalog`,"POST",{path,recursive});
    if(current?.id!==taskId)return;
    saved=true;
    if((result.added||result.linked)&&original()&&$("catalog-search").value===catalogQuery){
      $("catalog-search").value=catalogQuery="";catalogConditions={};catalogOffset=0;
    }
    if(result.linked)window.controlUI?.catalogAdded?.(taskId);
    await loadCatalog();
    if(current?.id!==taskId)return;
    const count=result.error_count??result.errors.length;
    const errors=count?"异常 "+count+" 项"+(count>result.errors.length?"（仅列前 "+result.errors.length+" 项）":""):"";
    const text=[
      result.linked?"已添加 "+result.linked+" 项":"",
      result.updated?"已更新 "+result.updated+" 项":"",
      result.unchanged?"索引未变化 "+result.unchanged+" 项":"",
      result.pds4?"PDS4 "+result.pds4+" 景":result.isis_label?"已读取 CUB 标签":"",
      errors
    ].filter(Boolean).join(" · ")+(result.truncated?"。扫描已达限制，请缩小目录。":"");
    const allFailed=count&&!result.linked&&!result.updated&&!result.unchanged&&!result.truncated;
    if(!result.truncated&&!count){
      if(result.examined===0)return reply("没有找到支持的影像。"+
        (recursive?"请核对目录和文件格式。":"请核对目录，影像在下级目录时勾选「包含子目录」后重试。"),true);
      if(result.linked){
        const done=`已添加 ${result.linked} 项，新文件未勾选。`+(result.updated?`已更新 ${result.updated} 项。`:"")+
          (result.pds4?`已读取 ${result.pds4} 景 PDS4 标签。`:result.isis_label?"已读取 CUB 标签，科学状态待核验。":"");
        if(!original())return reply(done);
        catalogReply(done);dialog.close();status(done);
        const view=$("workspace").dataset.view;
        if(view==="control-panel")window.controlUI?.focusCatalog?.(taskId);
        if(view==="input-panel"&&catalogPage?.total===result.linked)$("products").querySelector("input:not(:checked)")?.focus();
        return;
      }
    }
    if(allFailed)invalid(text);
    else reply(text+(result.linked?"。已保留原勾选，新文件未勾选。":""),!!result.truncated);
    if(count&&dialog.open&&result.errors.length){
      const message=$("catalog-result");
      message.append(node("div",result.errors[0],"error"));
      if(result.errors.length>1){
        const more=node("details");
        more.append(node("summary","其余 "+(result.errors.length-1)+" 项原因"));
        for(const issue of result.errors.slice(1))more.append(node("div",issue,"error"));
        message.append(more);
      }
    }
  }catch(error){
    if(current?.id!==taskId)return;
    if(!saved&&/路径|权限|目录|符号链接/.test(error.message))invalid(error.message);
    else reply((saved?"索引已保存，无法刷新列表。":"")+error.message,true);
    if(dialog.open)fail(error);
  }finally{
    catalogImports.delete(taskId);
    if(current?.id===taskId)catalogImportBusy(false);
  }
});
let catalogExportVisit=0;
$("catalog-export").addEventListener("click",async()=>{
  if(!current)return;
  if(selectionPending){status("正在保存输入选择，请稍后再导出");return;}
  const owner=current,visit=++catalogExportVisit,request=catalogRequest,selection=catalogPage?.selection_key;
  const active=()=>current===owner&&visit===catalogExportVisit;
  try{
    const csv=await api(`tasks/${owner.id}/export.csv?selection_key=${encodeURIComponent(selection)}`);
    if(!active())return;
    if(selectionPending||request!==catalogRequest){status("输入列表已更新，请核对勾选后重新导出");return;}
    const url=URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"})),a=node("a");
    a.href=url;a.download="task-catalog.csv";document.body.append(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),30000);
    status("已生成所选产品清单，请选择保存位置");
  }catch(error){
    if(!active())return;
    if(error.status!==409||request!==catalogRequest||selectionPending){fail(error);return;}
    try{
      await loadCatalog();
      if(active())status("其他窗口已更新勾选，未生成清单。已刷新本地输入，请核对后重新导出。",true);
    }catch(refreshError){
      if(active())status("勾选已变化，未生成清单。刷新失败，请重新查询本地输入。"+refreshError.message,true);
    }
  }
});
const regionForm=$("region-form"),regionDialog=$("region-dialog");
function clearRegionImport(){
  ++regionUploadGeneration;
  regionForm.reset();shapeUpload=null;
  regionForm.querySelector("details").open=false;
  regionForm.querySelector("button[type=submit]").disabled=false;
  $("region-file").disabled=$("region-longitudes").disabled=$("confirm-moon").disabled=false;
  $("confirm-moon-text").textContent=geographicConfirmation;
  $("shapefile-feature").replaceChildren();$("shapefile-feature").disabled=true;
  $("region-geo-warning").hidden=$("shapefile-options").hidden=true;
  $("shapefile-summary").textContent=$("region-result").textContent="";
}
$("import-region").addEventListener("click",()=>{clearRegionImport();regionDialog.showModal();});
regionDialog.addEventListener("close",()=>{if(!regionDialog.open)clearRegionImport();});
$("region-source").addEventListener("click",()=>{
  if(!regionDraft)return;
  const {source,kind,source_coordinate_system:crs,import_provenance:record}=regionDraft;
  const labels={manual_coordinates:"手工输入",manual_vertices:"手工绘制",map_edit:"地图绘制",
    import_geojson_explicit_crs:"GeoJSON 导入",import_shapefile_explicit_crs:"SHP 导入",edited_import:"导入后修改"};
  const types={rectangle:"经纬度矩形",polar_rectangle:"极区矩形",polygon:"多边形",multipolygon:"多部分区域",polar_polygon:"极区多边形"};
  const dialog=$("region-source-dialog");
  $("region-origin").textContent=[labels[source]||"手工设置",types[kind],record?.crs_name,
    Number.isInteger(record?.feature_index)?"要素 "+(record.feature_index+1):""].filter(Boolean).join(" · ");
  $("region-convention").textContent=crs?.projection==="from_prj"?"来源采用 PRJ 声明的月球投影，单位为米。":
    Array.isArray(crs?.longitude_range)?"来源经度 "+crs.longitude_range.join(" 至 ")+"°，行星中心纬度，东经为正。":
    regionDraft.pole?"月球"+(regionDraft.pole==="north"?"北极":"南极")+"立体投影，单位为米。":"月球经纬度，行星中心纬度，东经为正。";
  $("region-source-detail").textContent=JSON.stringify({source:source||"手工设置",coordinate_system:crs||"当前月球坐标约定",import_provenance:record||null,unsaved_changes:dirty},null,2);
  dialog.querySelector("details").open=false;dialog.showModal();
});
let regionExportVisit=0,regionExportTask=null;
$('export-region').addEventListener('click',()=>{
  if(dirty||invalidVertex()||!current?.region){status('请先保存当前研究区，再导出');return;}
  ++regionExportVisit;regionExportTask=current;
  $("region-reopen").hidden=true;
  $("region-download").hidden=false;
  const area=current.region;
  const note=$("region-export-note");
  note.classList.toggle("error",false);
  note.textContent=current.name+" · 版本 "+current.revision+"。"+(area.pole?
    "保留极地立体投影的米制边界。JSON 中的经纬度轮廓只用于显示。":
    area.kind==="rectangle"&&MoonMap.wideCap(area)?
    "保留超过 180° 的经度范围。跨缝时会在 ±180° 分成两块，重新导入时自动合并。":
    area.wraps?"JSON 保留跨缝前的坐标和切开的轮廓。SHP 采用 0…360° 连续东经。":
    "按保存的月球经纬度导出，东经为正。");
  $('region-download').disabled=$('region-export-format').disabled=false;
  $('region-export-dialog').showModal();
});
$('region-download').addEventListener('click',async()=>{
  const button=$('region-download'),format=$('region-export-format'),dialog=$('region-export-dialog');
  if(button.disabled||!dialog.open)return;
  if(current!==regionExportTask){dialog.close();status("任务已更新，请核对研究区后重新导出。",true);return;}
  const owner=regionExportTask,visit=regionExportVisit;
  const active=()=>dialog.open&&visit===regionExportVisit&&current===owner;
  button.disabled=format.disabled=true;
  try{
    if(dirty||invalidVertex()||!current?.region)throw new Error('请先保存当前研究区，再导出');
    const isJson=format.value==='json';
    const response=await fetch(`/api/tasks/${owner.id}/region.${isJson?'json':'zip'}`,{headers:{
      Authorization:`Bearer ${sessionStorage.getItem('workbench-token')||''}`,"X-Task-Revision":String(owner.revision)}});
    if(!response.ok)throw Object.assign(new Error((await response.json()).error),{status:response.status});
    const blob=await response.blob();
    if(!active())return;
    const url=URL.createObjectURL(blob),a=node('a');a.href=url;a.download=isJson?'moon-region.json':'moon-region.zip';
    document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
    dialog.close();status('已生成月球研究区，请选择保存位置');
  }catch(error){
    if(active()){
      $("region-export-note").textContent=error.message;
      $("region-export-note").classList.toggle("error",true);
      if(error.status===409){
        button.hidden=true;format.disabled=true;
        $("region-reopen").hidden=false;
        $("region-reopen").onclick=()=>reloadLatest(owner,dialog);
      }
      fail(error);
    }
  }
  finally{if(visit===regionExportVisit){button.disabled=false;format.disabled=button.hidden;}}
});
const regionFilesKey=files=>Array.from(files).map(file=>[file.name,file.size,file.lastModified].join(':')).join('|');
const jsonRegionFiles=files=>files.length===1&&/\.(geojson|json)$/i.test(files[0].name);
for(const id of ["region-longitudes","shapefile-feature"])$(id).addEventListener("change",()=>{
  $("confirm-moon").checked=false;
  if(id==="shapefile-feature"&&shapeUpload?.longitude)
    $("region-longitudes").value=String(shapeUpload.longitude[$(id).value]||180);
  if(!$("confirm-moon").disabled)$("region-result").textContent="";
});
$("confirm-moon").addEventListener("change",()=>{
  if($("confirm-moon").checked)$("region-result").textContent="";
});
$("region-file").addEventListener('change',async()=>{
  const generation=++regionUploadGeneration,files=Array.from($('region-file').files);shapeUpload=null;
  const submit=regionForm.querySelector("button[type=submit]"),confirmation=$('confirm-moon');
  confirmation.checked=false;
  submit.disabled=confirmation.disabled=!!files.length&&!jsonRegionFiles(files);
  $("region-geo-warning").hidden=!jsonRegionFiles(files);
  $('region-longitudes').disabled=false;$('region-longitudes').value="180";$('confirm-moon-text').textContent=geographicConfirmation;
  $('region-result').textContent='';$('shapefile-options').hidden=true;$('shapefile-feature').disabled=true;
  if(!files.length||jsonRegionFiles(files))return;
  try{
    if(files.length>5||files.reduce((sum,file)=>sum+file.size,0)>4*1024**2)throw new Error('请选择一套配套文件或 ZIP，总计不超过 4 MiB');
    $('region-result').textContent='正在检查配套文件及坐标定义…';
    const uploaded=[];
    for(const file of files){const bytes=new Uint8Array(await file.arrayBuffer());let binary='';for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));uploaded.push({name:file.name,data:btoa(binary)});}
    if(generation!==regionUploadGeneration||!regionDialog.open)return;
    const preview=await api('regions/shapefile/inspect','POST',{files:uploaded});
    if(generation!==regionUploadGeneration||!regionDialog.open)return;
    shapeUpload={files:uploaded,key:regionFilesKey(files),input_kind:preview.input_kind,input_coordinate_system:preview.input_coordinate_system};
    if(preview.input_kind==='projected'){$('region-longitudes').disabled=true;$('confirm-moon-text').textContent='我确认 X/Y 为 PRJ 所声明的月球米制投影坐标。工作台极区图形保留原始米制边界，其他区域按需加密后转换为月球经纬度。';}
    const skipped=preview.features.filter(f=>!f.eligible),total=preview.features.length;
    const summary=`${preview.crs_name} · ${total-skipped.length} / ${total} 个要素可选。`;
    const reason=f=>(f.reason||"当前不支持").replace(/^要素\s*\d+\s*的?\s*/,"");
    const warning=skipped.length&&skipped.length<total?
      `已跳过 ${skipped.length} 个要素。要素 ${skipped[0].index+1} · ${reason(skipped[0])}。`:"";
    $('shapefile-summary').textContent=summary+warning;
    $('shapefile-summary').title=preview.notice||"";
    const select=$('shapefile-feature');select.replaceChildren();
    for(const feature of preview.features){
      const fields=feature.attributes||{},values=Object.values(fields).filter(v=>v!=null&&v!=="");
      const brief=fields.PW_KIND?fields.NAME:values.join(" / ");
      const info=feature.eligible?[`${feature.points} 点 / ${feature.parts} 环`,brief].filter(Boolean).join(" · "):
        reason(feature);
      const option=node("option",`要素 ${feature.index+1} · ${info}`);
      option.value=feature.index;option.disabled=!feature.eligible;select.append(option);
    }
    const first=preview.features.find(feature=>feature.eligible);select.value=first?String(first.index):'';select.disabled=!first;
    shapeUpload.longitude=Object.fromEntries(preview.features.map(f=>[f.index,f.longitude_range_end]));
    if(first?.longitude_range_end)$('region-longitudes').value=String(first.longitude_range_end);
    confirmation.checked=false;
    submit.disabled=confirmation.disabled=!first;
    $('shapefile-options').hidden=!first;
    $('region-result').textContent=first?'':preview.features.find(f=>f.reason)?.reason||
      '没有通过结构检查的要素，请核对拓扑、环方向或整体 2048 顶点/32 环上限';
  }catch(error){if(generation===regionUploadGeneration)$('region-result').textContent=error.message;}
});
regionForm.addEventListener("submit",async event=>{
  event.preventDefault();
  const submit=regionForm.querySelector("button[type=submit]");
  if(submit.disabled||!regionDialog.open||$("confirm-moon").disabled||!$("confirm-moon").checked)return;
  const owner=current?.id,generation=regionUploadGeneration;
  const active=()=>generation===regionUploadGeneration&&regionDialog.open&&current?.id===owner;
  const fields=[submit,...regionForm.querySelectorAll("input:enabled,select:enabled")];
  for(const field of fields)field.disabled=true;
  try{
    const files=$('region-file').files;
    if(!files.length)throw new Error('请选择区域文件');
    const coordinate_system={body:"Moon",radius_m:1737400,latitude_type:"planetocentric",longitude_direction:"east",
      longitude_range:$("region-longitudes").value==="360"?[0,360]:[-180,180],projection:"equirectangular",units:"degree"};
    let region;
    if(jsonRegionFiles(files)){
      if(files[0].size>768*1024)throw new Error('GeoJSON 形状文件不得超过 768 KiB');
      const document=await readJsonFile(files[0]);
      if(!active())return;
      region=await api('regions/import','POST',{document,coordinate_system});
    }else{
      if(!shapeUpload||shapeUpload.key!==regionFilesKey(files))throw new Error('请先完成配套文件与坐标检查');
      region=await api('regions/shapefile/import','POST',{files:shapeUpload.files,feature_index:Number($('shapefile-feature').value),
        coordinate_system:shapeUpload.input_kind==='projected'?shapeUpload.input_coordinate_system:coordinate_system});
    }
    if(!active())return;
    setRegion(fromStored(region));regionDialog.close();locateStudyRegion();
    status("区域已通过验证并载入，请保存任务");
  }catch(error){if(active())$("region-result").textContent=error instanceof SyntaxError?"文件无法解析，请选择有效的 GeoJSON 区域文件。":error.message;}
  finally{if(generation===regionUploadGeneration)for(const field of fields)field.disabled=false;}
});
regionForm.addEventListener('invalid',event=>{
  $('region-result').textContent=event.target.id==='confirm-moon'?'请勾选坐标来源确认后再载入区域':event.target.id==='region-file'?'请选择区域文件；桌面选一份 SHP 会自动查找配套文件':'请选择一个可导入的区域要素';
},true);
async function reloadLatest(task,dialog=null){
  if(current!==task||saving||selectionPending)return;
  if(hasDraft()&&!confirm("载入最新版会放弃本窗口未保存的修改。要继续吗？"))return;
  if(dialog?.open)dialog.close();
  try{await openTask(task.id,{startAt:"study-panel"});}
  catch(error){fail(error);}
}
function branchDialog(owner,snapshot,draft=null){
  const dialog=$("branch-dialog"),field=$("branch-name"),note=$("branch-feedback");
  const submit=$("branch-submit"),cancel=$("branch-cancel");
  const original=current,stamp=editCount;
  $("branch-title").textContent=draft?"将本窗口的修改另存为分支":"从版本 "+snapshot.revision+" 新建分支";
  const suffix=" · 版本 "+snapshot.revision+" 分支";
  field.value=snapshot.name.slice(0,100-suffix.length).replace(/[\uD800-\uDBFF]$/,"")+suffix;
  const validate=()=>{
    const n=Array.from(field.value.trim()).length;
    note.textContent=n?n+" / 100 字 · "+(draft?"保留本次配置和研究区，不复制影像和成果。原任务不变。":"只复制任务配置和区域"):"请填写新任务名称";
    note.classList.toggle("error",!n);
    submit.disabled=!n;
  };
  field.oninput=validate;
  validate();
  dialog.oncancel=event=>{if(cancel.disabled)event.preventDefault();};
  $("branch-form").onsubmit=async event=>{
    event.preventDefault();
    if(submit.disabled||current!==original||current?.id!==owner||selectionPending||saving)return;
    if(draft){
      if(editCount!==stamp){note.textContent="配置已变化，请取消并重新另存。";return;}
      if((window.controlUI?.unsaved()||window.commandsUI?.unsaved()||window.productionUI?.unsaved())&&
          !confirm("其他模块的未保存修改不会进入分支。确定放弃这些修改并打开新分支吗？"))return;
    }else if(!canLeave())return;
    submit.disabled=cancel.disabled=field.disabled=true;
    try{
      const data={revision:snapshot.revision,name:field.value.trim()};
      if(draft)data.draft=draft;
      const task=await api("tasks/"+owner+(draft?"/branch-draft":"/branch"),"POST",data);
      if(current!==original)return;
      dialog.close();$("history-dialog").close();
      if(editCount!==stamp){
        status("分支已创建，当前窗口仍有新修改。可在任务库打开分支。");
        return;
      }
      await openTask(task.id,{created:task});
    }catch(error){
      if(dialog.open){note.textContent=error.message;note.classList.add("error");}
      else fail(error);
    }finally{submit.disabled=cancel.disabled=field.disabled=false;}
  };
  dialog.showModal();field.select();
}
let historyVisit=0;
$("history").addEventListener("click",async()=>{
  if(!current)return;
  if(saving){status("任务正在保存，请稍后查看配置历史。");return;}
  const task=current,owner=task.id,visit=++historyVisit;
  // 迟到的历史弹窗会盖住任务选择器，甚至使已选择的任务因弹窗变化而取消打开。
  const active=()=>current===task&&visit===historyVisit&&!saving&&!pendingTaskOpen&&!document.querySelector("dialog[open]");
  try{
    const history=await api("tasks/"+owner+"/history");
    if(!active())return;
    $("history-list").replaceChildren();
    const known=Number.isInteger(task.revision)&&task.revision>0;
    const latest=known&&history.find(snapshot=>!snapshot.history_ahead);
    if(!known)$("history-list").append(node("p",history.length?
      "任务版号待核对，无法判定最新版。可从下方有效记录新建分支。":
      "任务版号待核对，未找到历史配置，请核对任务库备份。","error"));
    $("history-latest").hidden=!latest||latest.revision===current.revision;
    $("history-latest").onclick=()=>reloadLatest(task,$("history-dialog"));
    for(const [i,snapshot] of history.entries()){
      const row=node("div",undefined,"history-row");
      if(snapshot.history_error){
        row.append(node("span",snapshot.history_error,"error"));
        $("history-list").append(row);
        continue;
      }
      const branch=node("button","从此版本新建分支");
      const here=snapshot.revision===current.revision;
      const mark=snapshot.history_ahead?"（超出任务当前版本）":
        here?(snapshot!==latest?"（本窗口）":dirty?"（当前已保存）":"（当前）"):snapshot===latest?"（最新）":"";
      const label=node("span","版本 "+snapshot.revision+mark+" · "+new Date(snapshot.updated_at).toLocaleString("zh-CN"));
      const name=node("span",snapshot.name,"history-name");
      name.title=snapshot.name;label.append(name);
      const before=history[i+1];
      if(before&&!before.history_error){
        const changed=[];
        for(const [key,title] of [["name","名称"],["goal","任务类型"],["notes","备注"],["region","研究区"],["reference_dem","参考 DEM"]]){
          const value=task=>key==="region"?fromStored(task.region):task[key];
          if(taskFieldValue(value(snapshot))!==taskFieldValue(value(before)))changed.push(title);
        }
        if(changed.length)label.append(node("small","与版本 "+before.revision+" 相比，变更了"+changed.join("、"),"muted"));
      }
      row.append(label,branch);
      branch.onclick=()=>branchDialog(owner,snapshot);
      $("history-list").append(row);
    }
    $("history-dialog").showModal();
  }catch(error){if(active())fail(error);}
});
for(const button of document.querySelectorAll("[data-close]"))button.addEventListener("click",()=>$(button.dataset.close).close());
const auditLabels={queued:"排队",running:"运行中",completed:"文件属性审计完成",failed:"失败",cancelled:"已取消",interrupted:"已中断"};
let auditReportVisit=0;
$("audit-dialog").addEventListener("close",()=>{
  ++auditReportVisit;
  if(document.activeElement===document.body&&$("workspace").dataset.view==="input-panel"&&!$("audit-dialog").open){
    const entry=$("audit-open");
    (entry.getClientRects().length?entry:document.querySelector('[aria-controls="catalog-more"]'))?.focus();
  }
});
async function showAuditReport(taskId,runId,visible){
  const path=`tasks/${taskId}/runs/${runId}`;
  const request=++auditReportVisit,opened=taskTicket;
  const valid=()=>request===auditReportVisit&&opened===taskTicket&&current?.id===taskId&&visible()&&!$("run-dialog").open;
  let detail,log;
  try{[detail,log]=await Promise.all([api(path),api(path+"/log")]);}
  catch(error){if(valid())throw error;return;}
  if(!valid())return;
  const report=detail.report;$("run-detail").textContent=`状态：${auditLabels[detail.status]||detail.status}\n质量：未评估\n报告文件完整性：${detail.output_valid===true?"已验证":detail.output_valid===false?"缺失或已变化":detail.report?"尚未验证":"尚无报告"}\n当前配置：${detail.configuration_current?"与冻结配置一致":"已变更，此报告属于历史配置"}\n${detail.error||""}\n${detail.output_error||""}\n${report?JSON.stringify(report,null,2):"后台尚未生成报告"}\n\n运行日志：\n${log.text}`;
  $("run-dialog").showModal();
}
async function loadRuns(){
  if(runTimer)clearTimeout(runTimer);if(!current)return;
  const taskId=current.id,ticket=++runListTicket,runs=await api(`tasks/${taskId}/runs`);
  if(ticket!==runListTicket||current?.id!==taskId)return;
  $("runs").replaceChildren();
  for(const run of runs){const row=node("div",undefined,"history-row");row.append(node("span",`${new Date(run.created_at).toLocaleString("zh-CN")} · ${auditLabels[run.status]||run.status}${run.progress?` · 已检查 ${run.progress.checked}/${run.progress.total}`:""}${run.resumed_from?" · 恢复运行":""}${run.configuration_current?"":" · 当前配置已变更"}`));
    const controls=node("div",undefined,"button-row"),details=node("button","报告 / 日志");details.addEventListener("click",()=>showAuditReport(taskId,run.id,()=>$("audit-dialog").open).catch(fail));controls.append(details);
    if(["queued","running"].includes(run.status)){const cancel=node("button","取消");cancel.addEventListener("click",async()=>{try{const answer=await api(`tasks/${taskId}/runs/${run.id}/cancel`,"POST",{});status(answer.message);await loadRuns();}catch(error){fail(error);}});controls.append(cancel);}
    if(["failed","cancelled","interrupted"].includes(run.status)&&run.configuration_current){const resume=node("button","恢复为新运行");resume.addEventListener("click",async()=>{try{if(dirty||selectionPending)throw new Error("请先保存当前更改");resume.disabled=true;await api(`tasks/${taskId}/runs/${run.id}/resume`,"POST",{});await loadRuns();status("已创建恢复运行；检查点结果会先复核文件属性");}catch(error){fail(error);resume.disabled=false;}});controls.append(resume);}
    row.append(controls);$("runs").append(row);
  }
  if(!runs.length)$("runs").append(node("p","尚无运行记录","section-note"));
  if(runs.some(r=>["queued","running"].includes(r.status)))runTimer=setTimeout(()=>loadRuns().catch(fail),1500);
  window.workflowUI?.auditUpdated(taskId,runs[0]);
}
$("refresh-runs").addEventListener("click",()=>loadRuns().catch(fail));
$("start-audit").addEventListener("click",async()=>{try{
  if(dirty||selectionPending)throw new Error("请先保存任务配置和输入选择，再启动冻结输入审计");
  $("start-audit").disabled=true;await api(`tasks/${current.id}/runs`,"POST",{});status("文件审计已交给独立后台；不会启动科学处理");await loadRuns();
}catch(error){fail(error);}finally{$("start-audit").disabled=false;}});
function protectDraft(event){if(hasDraft()){event.preventDefault();event.returnValue="";}}
window.addEventListener("beforeunload",protectDraft);
window.prepareDesktopClose=()=>{
  window.removeEventListener("beforeunload",protectDraft);
  window.setupUI.stop();
  for(const timer of [runTimer,basemapPoll,transferTimer])clearTimeout(timer);
  ++transferTicket;batchStop=true;window.computeUI?.close();window.productionUI?.close();window.controlUI?.close();
  window.dataCenter?.close();
  editor?.map.dispose();
};
async function restoreAdvancedPanels(){
  const expanded=new Set(await api("panels/expanded"));
  let pending=Promise.resolve();
  for(const panel of document.querySelectorAll("details[data-remember]")){
    panel.open=expanded.has(panel.id);
    // 只记用户点击或键盘切换。校验错误自动展开时不覆盖用户偏好。
    panel.querySelector("summary").addEventListener("click",()=>setTimeout(()=>{
      if(panel.open)expanded.add(panel.id);
      else expanded.delete(panel.id);
      const snapshot=[...expanded];
      pending=pending.then(()=>api("panels/expanded","PUT",snapshot))
        .catch(()=>status("暂时无法保存高级设置的展开状态。",true));
    },0));
  }
}
async function initializeBasemap(){
  const picker=$("basemap-select");
  try{
    trekConfig=await api("lunar-tiles/config").catch(()=>null);
    picker.querySelector('option[value="trek"]').disabled=!trekConfig;
    const preferences=await api("basemaps/preferences");
    const gridOnly=!trekConfig&&preferences.source==="trek";
    picker.value=gridOnly?"none":preferences.source;
    $("basemap-opacity").value=preferences.opacity*100;
    $("basemap-grid").checked=gridOnly||preferences.show_grid;
    await refreshBasemaps();
    if(!trekConfig)return "高清瓦片配置不可用，可使用离线底图或坐标网格";
  }catch(error){
    // 启动时降级只对当前窗口生效，保留用户已保存的偏好。
    basemapCatalog=[];
    picker.value="none";
    $("basemap-grid").checked=true;
    applyBasemap();
    return "底图设置读取失败，已切到坐标网格。"+error.message;
  }
}
async function start(){
  editor=new MoonMap.Editor(region=>{try{setRegion(region);}catch(error){fail(error);}},p=>{$("cursor").textContent=`经度 ${p[0].toFixed(4)}°　纬度 ${p[1].toFixed(4)}°`;},fail);
  window.PlanetaryView?.attach(editor);
  editor.onSketch=()=>{
    if(editor.sketching)cancelTaskOpen();
    else if($("status").textContent===drawingNotice())status("");
    updateHistoryButtons();
    window.workbenchView.modeHint();
    $("bounds").disabled=$("polar-bounds").disabled=editor.sketching;
    $("vertex-editor").inert=$("region-units").inert=editor.sketching;
  };
  $("map").addEventListener("pointerdown",()=>{if(editor.sketching)cancelTaskOpen();},true);
  for(const [key,label] of [["in","放大地图"],["out","缩小地图"]]){
    const button=$("map").querySelector(".ol-zoom-"+key);
    if(button){button.title=label;button.setAttribute("aria-label",label);}
  }
  const capabilities=await api("capabilities");goals=capabilities.goals;
  const development=capabilities.version.includes('.dev');
  $('app-version').textContent=`LINUX · ${capabilities.version}${development?' 开发版':''}`;
  $('region-export-format').querySelector('option[value="shp"]').disabled=!capabilities.features.shapefile_regions;
  const [mapIssue]=await Promise.all([initializeBasemap(),window.workbenchView.loadNav(),restoreAdvancedPanels().catch(()=>{})]);
  for(const id of ["goal","create-goal"])for(const[key,label]of Object.entries(goals)){const option=node("option",label);option.value=key;$(id).append(option);}
  for(const button of document.querySelectorAll("#new-task,[data-create-start]"))button.disabled=false;
  await taskList();
  let warning="";
  try{
    const environment=await api("environment");
    warning=environment.storage?.warning;
    window.setupUI.start(environment).catch(fail);
  }catch(error){
    warning="请在「基础配置」重新检测环境。"+error.message;
    window.setupUI.unavailable(warning);
  }
  status([mapIssue,warning].filter(Boolean).join(" · ")||"本地后台已连接 · 可创建或重开任务");
  document.body.dataset.ready="true";
  window.softwareUpdates?.start();
  $("celestial-body").disabled=false;
}
window.addEventListener("DOMContentLoaded",()=>start().catch(fail),{once:true});

$("pole-detail").addEventListener("click",()=>{if(["global","seam"].includes(editor.viewKey)){status("请先切换到南极或北极视图");return;}editor.map.getView().setCenter([0,0]);editor.map.getView().setResolution(8);status(editor.trekConfig?"已定位极点。按可用范围加载 NAC 瓦片。":"已定位极点。可在「图层」切换到 LROC 高清瓦片查看细节。");});
$("offline-map").addEventListener("click",()=>{
  $("basemap-select").value="2k";
  saveMapDisplay().then(()=>{
    if($("basemap-select").value==="2k")status("已切换到 NASA 2K 离线浏览底图。");
  }).catch(fail);
});
document.addEventListener("moon-tile-state",event=>{
  if($("basemap-select").value!=="trek")return;
  const {loaded,errors}=event.detail;
  $("offline-map").hidden=!!loaded||!errors||!availableOfflineMap();
  $("map-note").textContent=loaded?`LROC 高清 · 已载入 ${loaded} 块${errors?" · 部分瓦片不可用":""}`:"LROC 瓦片暂不可用 · 可切换底图";
  $("map-note").dataset.state=errors?"partial":"ready";
});
