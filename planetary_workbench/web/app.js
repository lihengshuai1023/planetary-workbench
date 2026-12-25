"use strict";
const $=id=>document.getElementById(id), clone=value=>JSON.parse(JSON.stringify(value));
const fragment=new URLSearchParams(location.hash.slice(1));
if(fragment.has("token")){sessionStorage.setItem("workbench-token",fragment.get("token"));history.replaceState(null,"","/");}
let current=null,dirty=false,saving=false,goals={},regionDraft=null,products=[],editor=null,undo=[],redo=[];
let runTimer=null;
let taskTicket=0;
let catalogOffset=0,catalogPage=null,selectionPending=false,catalogConditions={};
let catalogRequest=0,catalogFootprintRequest=0,catalogFootprintSession;
let basemapCatalog=[],basemapPoll=null,trekConfig=null;
let displaySave=Promise.resolve();
let shapeUpload=null,regionUploadGeneration=0;
let referenceDemDraft=null;
let regionPart=0,regionRing=0;
const geographicConfirmation='我确认文件 X/Y 为月球经度/纬度，行星中心纬度、东经角度坐标，半径 1737400 m';
const coordKeys=["west","east","south","north"];
const polarKeys=["polar-x0","polar-y0","polar-x1","polar-y1"];
const availabilityLabels={not_checked:"尚未检查",attributes_match:"检查时属性符合",changed:"文件已变化",metadata_changed:"伴随元数据已变化",missing:"位置不可见",not_file:"不是普通文件",inaccessible:"无法访问"};
async function api(path,method="GET",body){
  const response=await fetch(`/api/${path}`,{method,headers:{Authorization:`Bearer ${sessionStorage.getItem("workbench-token")||""}`,"Content-Type":"application/json"},body:body===undefined?undefined:JSON.stringify(body)});
  if(!response.ok){
    const error=await response.json();
    throw Object.assign(new Error(error.error||`请求失败 (${response.status})`),{grid_issue:error.grid_issue,sight_issue:error.sight_issue,rematch_issue:error.rematch_issue});
  }
  return response.headers.get("Content-Type").startsWith("text/csv")?response.text():response.json();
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
  if(current)try{
    dirty=["name","goal","notes"].some(k=>$(k).value!==current[k])||
      JSON.stringify(referenceDemDraft)!==JSON.stringify(current.reference_dem||null)||
      JSON.stringify(readRegion())!==JSON.stringify(fromStored(current.region));
  }catch{dirty=true;}
  $("dirty-indicator").hidden=!dirty;$("save").textContent=dirty?"保存更改":"保存任务";
}
function hasDraft(){return dirty||!!window.controlUI?.unsaved()||!!window.commandsUI?.unsaved();}
function canLeave(){if(selectionPending){status("正在保存输入选择，请稍候");return false;}return !saving&&(!hasDraft()||confirm("有尚未保存的更改，确定放弃并切换任务吗？"));}
function node(tag,text,className){const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;}
function updateHistoryButtons(){$("undo").disabled=!undo.length;$("redo").disabled=!redo.length;}
function renderReferenceDem(candidate){
  $('ref-indicator').textContent=referenceDemDraft?'已指定':'';
  const id=referenceDemDraft?.product_id;
  const path=id&&((candidate?.id===id&&candidate.path)||products.find(item=>item.id===id)?.path||
    window.productionUI?.inputPath(id));
  $('reference-dem-selected').textContent=id?(path||'请在参考 DEM 面板中核对已绑定的文件。'):'尚未指定。可导入月球 GeoTIFF 或按研究区检索 LOLA 高程数据。';
  $('reference-height').disabled=!referenceDemDraft;$('reference-height').value=referenceDemDraft?.height_reference||'unknown';
  $('clear-reference-dem').disabled=!referenceDemDraft;
}
$('reference-height').addEventListener('change',()=>{if(!referenceDemDraft)return;const declared=$('reference-height').value==='sphere_1737400';referenceDemDraft.height_reference=declared?'sphere_1737400':'unknown';referenceDemDraft.height_units=declared?'m':'unknown';edited();});
$('clear-reference-dem').addEventListener('click',()=>{referenceDemDraft=null;renderReferenceDem();edited();});
function setRegion(region,record=true){
  if(record){undo.push(clone(regionDraft));if(undo.length>100)undo.shift();redo=[];}
  regionDraft=region?clone(region):null;$("has-region").checked=!!regionDraft;
  const isPolygon=['polygon','multipolygon','polar_polygon'].includes(regionDraft?.kind);
  const polar=regionDraft?.kind==="polar_rectangle";
  if(MoonMap.wideCap(regionDraft)&&editor?.mode==="edit")document.querySelector('[data-mode="pan"]').click();
  $("bounds").hidden=isPolygon||polar;$("bounds").disabled=!regionDraft;$("vertex-editor").hidden=!isPolygon;
  $("polar-bounds").hidden=!polar;
  if(polar){
    const {extent,pole}=regionDraft,[x0,y0,x1,y1]=extent;
    $("polar-title").textContent=(pole==="north"?"北极":"南极")+"立体投影 · 米";
    polarKeys.forEach((id,i)=>$(id).value=extent[i].toFixed(3));
    const contains=x0<=0&&x1>=0&&y0<=0&&y1>=0;
    const length=m=>m>=1000?(m/1000).toFixed(2)+" km":m.toFixed(2)+" m";
    $("polar-size").textContent=length(x1-x0)+" × "+length(y1-y0)+(contains?" · 包含极点":"");
  }else if(regionDraft&&!isPolygon)for(const key of coordKeys)$(key).value=regionDraft.bounds[key];
  if(record)edited();
  renderVertices();editor?.setRegion(regionDraft);$("validation").textContent="";updateHistoryButtons();
  $("vertex-units").textContent=regionDraft?.kind==="polar_polygon"?
    (regionDraft.pole==="north"?"北极":"南极")+"立体投影 · X / Y（米）":"顶点坐标 · 经度 / 纬度（°）";
  $("fit-region").disabled=!regionDraft;
  if($("online-region").dataset.automatic==="true"){
    $("online-region").value=regionDraft?"study":"free";
    updateSearchScope();
  }
  $("search-area-label").textContent=regionDraft?"按当前区域检索":"前往在线检索";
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
  const tasks=await api("tasks");
  window.workbenchView.list(tasks);
  return tasks;
}
function showTaskHeader(task){
  $("task-title").textContent=task.name;$("task-title").title=task.name;
  $("task-meta").textContent="版本 "+task.revision;
  $("task-meta").title=new Date(task.updated_at).toLocaleString("zh-CN")+" · 质量未评估"+
    (task.origin?" · 分支自 "+task.origin.task_id.slice(0,8)+" / 版本 "+task.origin.revision:"");
  $("dirty-indicator").hidden=true;$("save").textContent="保存任务";
}
async function openTask(id){
  const ticket=++taskTicket,task=await api(`tasks/${id}`);
  if(ticket!==taskTicket)return;
  if(current?.id!==id){
    $("catalog-search").value="";catalogConditions={};catalogOffset=0;regionPart=0;regionRing=0;
    products=[];catalogPage=null;$("products").replaceChildren();editor.setCatalog([]);
    catalogSelectionControls();
    $("catalog-summary").textContent="正在读取本地输入…";
    $("catalog-path").value="";$("catalog-recursive").checked=false;
  }
  current=task;dirty=false;undo=[];redo=[];
  clearOnline();resetTransfers();window.computeUI?.reset(task);window.productionUI?.reset(task);
  $("welcome").hidden=true;$("workspace").hidden=false;
  showTaskHeader(task);
  for(const key of ["name","goal","notes"])$(key).value=task[key];
  referenceDemDraft=clone(task.reference_dem||null);renderReferenceDem();
  if(!task.region)for(const [key,value]of Object.entries({west:-15,east:15,south:-85,north:-75}))$(key).value=value;
  setRegion(fromStored(task.region),false);window.workflowUI?.reset();
  window.workbenchView.open(task);
  await Promise.all([taskList(),loadCatalog({notifyProduction:false}),loadRuns(),loadOnlineHistory(),refreshTransfers(),loadLocations(),window.targetsUI?.load(id),window.productionUI?.load()]);
  if(ticket!==taskTicket)return;
  status("任务已打开 · "+task.name);
}
function getBounds(){
  const b=Object.fromEntries(coordKeys.map(k=>[k,$(k).value.trim()===""?NaN:Number($(k).value)]));
  if(!Object.values(b).every(Number.isFinite))throw new Error("请填写四项有效坐标");
  if(b.west< -180||b.east>180||b.west>180||b.east< -180||b.south< -90||b.north>90||b.south>90||b.north< -90)throw new Error("坐标超出月球经纬度范围");
  if(b.west===b.east||b.east+360===b.west)throw new Error("矩形经度跨度须大于 0°");
  if(b.west>b.east&&b.east+360-b.west>180&&!(b.south>=60||b.north<=-60))throw new Error("非极区跨缝矩形的经度跨度不能超过 180°");
  if(b.south>=b.north)throw new Error("南界应小于北界");return b;
}
function readRegion(){
  if(!$("has-region").checked)return null;
  if(regionDraft?.kind==="polar_rectangle"){
    const extent=polarKeys.map((id,i)=>{
      const field=$(id),previous=regionDraft.extent[i];
      if(!field.value||!Number.isFinite(Number(field.value)))throw new Error("请填写有效的矩形米制坐标");
      // 仅显示三位小数。没有编辑的边不量化，原样保存也不会改变投影范围。
      return field.value===previous.toFixed(3)?previous:Number(field.value);
    });
    if(extent[0]>=extent[2]||extent[1]>=extent[3])throw new Error("矩形左界须小于右界，下界须小于上界");
    const changed=extent.some((v,i)=>v!==regionDraft.extent[i]);
    return {...clone(regionDraft),extent,source:changed&&regionDraft.source_coordinate_system?"edited_import":regionDraft.source};
  }
  if(["polygon","multipolygon","polar_polygon"].includes(regionDraft?.kind))return clone(regionDraft);
  const bounds=getBounds(),draft=regionDraft?.kind==="rectangle"?clone(regionDraft):{kind:"rectangle"};
  if(draft.source_coordinate_system&&coordKeys.some(k=>bounds[k]!==draft.bounds[k]))draft.source="edited_import";
  return {...draft,bounds};
}
async function saveTask(){
  if(!current||saving)return;
  try{const region=readRegion();
    saving=true;$("save").disabled=true;const task=Object.fromEntries(["name","goal","notes"].map(k=>[k,$(k).value]));task.reference_dem=referenceDemDraft;
    const requestedAt=editCount,previous=current,previouslyDirty=dirty;
    const saved=await api(`tasks/${current.id}`,"PUT",{revision:current.revision,task,region});
    if(current!==previous)return;
    // 保存只更新任务配置，保留检索、勾选、地图视野和边保存边输入的新内容。
    current=saved;showTaskHeader(saved);
    if(requestedAt===editCount){
      dirty=false;
      $("name").value=saved.name;
      setRegion(fromStored(saved.region),false);
    }else edited();
    const changed=previous.revision!==saved.revision;
    if(changed){
      updateOnlineRevision(saved.revision);
    }
    if(changed||previouslyDirty){
      window.workflowUI?.saved();
      window.productionUI?.reset(saved);
      await Promise.all([taskList(),loadRuns(),window.productionUI?.load()]);
    }
    status("已保存任务 · 配置版本 "+saved.revision+(changed?"":"（无变更）")+(dirty?" · 仍有新更改待保存":""));
    return !dirty;
  }catch(error){
    $("validation").textContent=error.message;fail(error);
    window.workbenchView.show("study-panel");$("validation").scrollIntoView({block:"nearest"});
    return false;
  }finally{saving=false;$("save").disabled=false;}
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
  const commit=next=>{if(next.source_coordinate_system)next.source="edited_import";setRegion(next);};
  regionPart=Math.min(regionPart,parts.length-1);regionRing=Math.min(regionRing,(parts[regionPart].holes||[]).length);
  const select=$('region-part'),ring=$('region-ring');select.replaceChildren();ring.replaceChildren();
  parts.forEach((part,index)=>{const option=node('option',`部分 ${index+1} · ${1+(part.holes||[]).length} 环`);option.value=index;select.append(option);});select.value=regionPart;
  for(let index=0;index<=((parts[regionPart].holes||[]).length);index++){const option=node('option',index===0?'外环':`空洞 ${index}`);option.value=index;ring.append(option);}ring.value=regionRing;
  editor?.setActiveRing(regionPart,regionRing);
  activeVertices().forEach((point,index)=>{const row=node("div",undefined,"vertex-row");row.dataset.vertex=index;row.append(node("span",index+1));
    point.forEach((value,axis)=>{const input=node("input");input.type="number";input.step="any";input.value=value;input.setAttribute("aria-label",`顶点${index+1}${polar?["X（米）","Y（米）"][axis]:axis===0?"经度":"纬度"}`);
      input.addEventListener("change",()=>{const next=clone(regionDraft);activeVertices(next)[index][axis]=Number(input.value);if(input.value.trim()===""||!Number.isFinite(activeVertices(next)[index][axis])){input.value=value;return;}commit(next);});row.append(input);});
    const insert=node("button","＋");insert.title="在此点之后插入中点";insert.setAttribute("aria-label",`在顶点 ${index+1} 后插入中点`);insert.addEventListener("click",()=>{
      const next=clone(regionDraft),points=activeVertices(next),b=points[(index+1)%points.length];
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
$("undo").addEventListener("click",()=>{if(!undo.length)return;redo.push(clone(regionDraft));setRegion(undo.pop(),false);edited();updateHistoryButtons();});
$("redo").addEventListener("click",()=>{if(!redo.length)return;undo.push(clone(regionDraft));setRegion(redo.pop(),false);edited();updateHistoryButtons();});
for(const key of ["name","goal","notes"])$(key).addEventListener("input",edited);
for(const key of coordKeys){
  $(key).addEventListener("input",edited);
  $(key).addEventListener("change",()=>{
    try{setRegion(readRegion());}
    catch(error){$("validation").textContent=error.message;}
  });
}
for(const key of polarKeys){
  $(key).addEventListener("input",edited);
  $(key).addEventListener("change",()=>{
    try{setRegion(readRegion());}catch(error){$("validation").textContent=error.message;}
  });
}
$("has-region").addEventListener("change",()=>{
  try{
    const last=undo.at(-1);
    setRegion($("has-region").checked?(last||{kind:"rectangle",bounds:getBounds()}):null);
  }catch(error){$("has-region").checked=!!regionDraft;$("validation").textContent=error.message;}
});
$("save").addEventListener("click",saveTask);
$("map-view").addEventListener("change",()=>editor.setView($("map-view").value));
$("fit-region").addEventListener("click",()=>editor.fit());
function applyBasemap(){
  const key=$("basemap-select").value,item=basemapCatalog.find(entry=>entry.key===key);
  $("offline-map").hidden=key!=="trek"||!editor.tileErrors||!!editor.tileLoaded;
  editor.setOpacity(Number($("basemap-opacity").value)/100);editor.gridLayer.setVisible($("basemap-grid").checked);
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
    editor.setBasemap(null,false);note.textContent="底图尚不可用 · 显示坐标网格";note.dataset.state="unavailable";
    const states={not_prepared:"尚未准备",queued:"排队准备",downloading:"下载中",processing:"生成浏览副本",failed:"准备失败",interrupted:"准备已中断",invalid:"缓存无效"};
    const bytes=item?.downloaded_bytes??0,total=item?.total_bytes;
    $("basemap-progress").textContent=`${states[item?.state]||"不可用"}${bytes?` · ${(bytes/1024**2).toFixed(1)} MiB${total?" / "+(total/1024**2).toFixed(1)+" MiB":""}`:""}${item?.error?" · "+item.error:""}`;
  }
  $("basemap-prepare").disabled=key==="trek"||key==="none"||!!item?.available||["queued","downloading","processing"].includes(item?.state);
  $("basemap-prepare").textContent=item?.available?"缓存已准备":"准备 / 重试";
}
async function refreshBasemaps(){
  if(basemapPoll)clearTimeout(basemapPoll);basemapCatalog=await api("basemaps");applyBasemap();
  if(basemapCatalog.some(item=>["queued","downloading","processing"].includes(item.state)))basemapPoll=setTimeout(()=>refreshBasemaps().catch(fail),1500);
}
async function saveMapDisplay(){
  applyBasemap();const value={source:$("basemap-select").value,opacity:Number($("basemap-opacity").value)/100,show_grid:$("basemap-grid").checked};
  displaySave=displaySave.catch(()=>{}).then(()=>api("basemaps/preferences","PUT",value));await displaySave;
}
$("basemap-select").addEventListener("change",()=>saveMapDisplay().catch(fail));
$("basemap-opacity").addEventListener("input",()=>editor.setOpacity(Number($("basemap-opacity").value)/100));
$("basemap-opacity").addEventListener("change",()=>saveMapDisplay().catch(fail));
$("basemap-grid").addEventListener("change",()=>saveMapDisplay().catch(fail));
$("basemap-prepare").addEventListener("click",async()=>{const key=$("basemap-select").value;if(key==="none")return;
  $("basemap-prepare").disabled=true;try{await api(`basemaps/${key}/prepare`,"POST",{});await refreshBasemaps();status("底图准备已提交；界面关闭后下载仍可继续");}catch(error){fail(error);$("basemap-prepare").disabled=false;}});
$("basemap-info").addEventListener("click",()=>{const item=basemapCatalog.find(entry=>entry.key===$("basemap-select").value);$("basemap-detail").textContent=JSON.stringify($("basemap-select").value==="trek"?trekConfig:item||{notice:"当前未选择底图"},null,2);$("basemap-dialog").showModal();});
document.addEventListener("moon-basemap-state",event=>{
  if(event.detail.state==="loading")$("map-note").dataset.state="loading";
  if(event.detail.state==="error"){$("map-note").textContent="底图加载失败 · 坐标编辑仍可使用";$("map-note").dataset.state="error";}
  else if(event.detail.state==="ready"){$("map-note").dataset.state="ready";}
});
function showProduct(record){
  const root=$('product-summary');root.replaceChildren();const meta=record.metadata,label=meta.label_metadata;
  if(meta.camera_sampling)showSampling(root,meta.camera_sampling,record.id);
  if(meta.camera_diagnostic){const camera=meta.camera_diagnostic;root.append(node('h3',camera.status==='passed_single_point'?'历史中心点相机诊断成功 · 不是全景质量验证':'历史中心点相机诊断失败'));
    root.append(node('p',`检查时间：${new Date(camera.checked_at).toLocaleString('zh-CN')}`,'muted'));
    if(camera.point)root.append(node('p',`像元 (${camera.point.sample}, ${camera.point.line}) · 纬度 ${camera.point.latitude}° · 东经 ${camera.point.longitude}° · 样本分辨率 ${camera.point.sample_resolution_m} m/像元`));
    if(camera.error)root.append(node('p',camera.error,'error'));
    if(camera.missing_kernel){
      root.append(node('p',`${camera.missing_kernel.relative_path||''} · ${camera.missing_kernel.detail}`,'muted'));
      if(camera.missing_kernel.supported){const repair=node('button','生成隔离辅助数据修复计划');
        repair.addEventListener('click',async()=>{repair.disabled=true;try{const plan=await api(`tasks/${current.id}/products/${record.id}/camera-repair-plan`,'POST',{});window.setupUI.reviewPlan(plan);}catch(error){fail(error);}finally{repair.disabled=false;}});root.append(repair);}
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
  }else root.append(node('p','关闭详情后可点击“读取影像标签”；目录导入不会自动打开影像头部。','muted'));
  $('product-detail').textContent=JSON.stringify(record,null,2);$('product-dialog').showModal();
}
function showCreate(){
  if(!canLeave())return;
  $("create-name").value="";
  $("create-error").textContent="";
  $("create-dialog").showModal();
  $("create-name").focus();
}
$("create-name").addEventListener("input",()=>{$("create-error").textContent="";});
$("new-task").addEventListener("click",showCreate);$("welcome-create").addEventListener("click",showCreate);$("cancel-create").addEventListener("click",()=>$("create-dialog").close());
$("create-form").addEventListener("submit",async event=>{
  event.preventDefault();
  const submit=event.currentTarget.querySelector('[type="submit"]');
  if(submit.disabled)return;
  const name=$("create-name").value.trim();
  if(!name){
    $("create-error").textContent="请输入任务名称";
    $("create-name").focus();
    return;
  }
  submit.disabled=true;
  try{
    const task=await api("tasks","POST",{name,goal:$("create-goal").value});
    $("create-dialog").close();
    await openTask(task.id);
  }catch(error){
    if($("create-dialog").open)$("create-error").textContent=error.message;
    else fail(error);
  }finally{submit.disabled=false;}
});
function catalogSelectionControls(){
  const {selected=0,total=0,matched=0}=catalogPage||{};
  $("catalog-unlink").disabled=$("catalog-process").disabled=selectionPending||!selected;
  $("local-camera").disabled=selectionPending||!catalogPage||!!$("local-camera").dataset.busy;
  $("local-camera-hint").hidden=true;
  $("catalog-select-all").textContent=matched<total?`全选 ${total} 项`:"全选";
  $("catalog-select-all").disabled=selectionPending||selected===total;
  $("catalog-clear-all").disabled=selectionPending||!selected;
  const count=Object.keys(catalogConditions).length;
  $("catalog-conditions").textContent=count?"按条件选择 · "+count:"按条件选择";
  $("catalog-conditions").toggleAttribute("data-active",!!count);
  $("catalog-conditions").disabled=selectionPending||!total;
  $("catalog-select-matches").disabled=selectionPending||!matched;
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
    if(bulk&&current?.id===taskId)status(payload.all?`已跨页勾选全部 ${result.selected} 个本地输入`:"已取消全部本地输入的勾选，文件仍保留");
  }catch(error){
    if(!saved&&check)check.checked=!payload.selected;
    if(current?.id===taskId)fail(saved?new Error("选择已保存，刷新本地输入失败。"+error.message):error);
  }finally{
    selectionPending=false;catalogSelectionControls();
  }
}
$("catalog-select-all").onclick=()=>changeCatalogSelection({all:true});
async function unlinkCatalog(single){
  if(selectionPending)return;
  const owner=current.id;
  selectionPending=true;catalogSelectionControls();
  try{
    const ids=single?[single.id]:await api("tasks/"+owner+"/catalog-selected");
    if(current?.id!==owner||!ids.length)return;
    if(ids.includes(referenceDemDraft?.product_id))throw Error("包含参考地形，请先取消该文件的勾选或解除绑定并保存。");
    const target=single?single.path:"跨页勾选的 "+ids.length+" 项（含筛选外输入）";
    if(!confirm("从本任务移除 "+target+"？磁盘原文件、其他任务和历史运行记录均保留。需要时可重新导入。"))return;
    const result=await api("tasks/"+owner+"/catalog-unlink","POST",{ids});
    if(current?.id!==owner)return;
    await loadCatalog();await loadRuns();
    status("已移除 "+result.removed+" 项任务引用，磁盘文件保留");
  }catch(e){fail(e);}finally{selectionPending=false;catalogSelectionControls();}
}
$("catalog-unlink").onclick=()=>unlinkCatalog();
$("catalog-clear-all").onclick=()=>changeCatalogSelection({all:false});
async function markCatalogMatches(values,operation){
  if(selectionPending||!catalogPage)throw Error("本地输入正在更新，请稍后再选。");
  const owner=current.id,filters=window.imagePicker.localParams(values);
  selectionPending=true;catalogSelectionControls();
  try{
    const r=await api("tasks/"+owner+"/catalog-match","POST",{operation,filters});
    if(current?.id!==owner)return;
    if(r.matched){
      $("catalog-search").value=filters.q;catalogConditions=filters.conditions;catalogOffset=0;
    }
    await loadCatalog();
    if(current?.id===owner){
      status(r.matched?"跨页匹配 "+r.matched+" 景 · 本地勾选 "+r.selected+" 景":"没有匹配的本地输入，原勾选已保留");
      return r;
    }
  }finally{selectionPending=false;catalogSelectionControls();}
}
const catalogValues=()=>({q:$("catalog-search").value,...catalogConditions});
$("catalog-select-matches").onclick=()=>markCatalogMatches(catalogValues(),"add").catch(fail);
$("catalog-reset").onclick=()=>{
  catalogConditions={};$("catalog-search").value="";catalogOffset=0;loadCatalog().catch(fail);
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
function supportsCameraSampling(metadata){
  // 相机诊断使用内嵌标签。只有读取过标签或完成诊断后才提供多点检查。
  const fields=metadata.camera_diagnostic?.label_fields||metadata.camera_sampling?.label_fields||metadata.label_metadata?.fields;
  return ["SHADOWCAM","NACL","NACR"].includes(fields?.instrument?.toUpperCase())&&fields?.target?.toUpperCase()==="MOON";
}
async function loadCatalog({notifyProduction=true}={}){
  const extra=Object.keys(catalogConditions).length?"&conditions="+encodeURIComponent(JSON.stringify(catalogConditions)):"";
  const ticket=++catalogRequest,taskId=current.id,page=await api(`tasks/${taskId}/catalog-page?q=${encodeURIComponent($("catalog-search").value)}&offset=${catalogOffset}${extra}`);
  if(current.id!==taskId||ticket!==catalogRequest)return;
  if(catalogOffset&&!page.items.length){catalogOffset=0;return loadCatalog({notifyProduction});}
  const wrapper=$("products").closest(".table-wrap");
  const scrollTop=catalogPage?.offset===page.offset?wrapper.scrollTop:0;
  const expanded=new Set([...$("products").querySelectorAll("details[open]")].map(item=>item.dataset.id));
  catalogPage=page;products=page.items;$("products").replaceChildren();
  for(const product of products){const tr=node("tr"),check=node("input");check.type="checkbox";check.checked=product.selected;check.disabled=selectionPending;check.setAttribute("aria-label",`选择 ${product.metadata.product_id}`);
    check.addEventListener("change",()=>changeCatalogSelection({id:product.id,selected:check.checked},check));
    const td=node("td");td.append(check);tr.append(td);const metadata=product.metadata;
    const metadataLabels={filename_only_unverified:'仅文件名，未验证',user_sidecar_unverified:'用户伴随元数据，未验证',label_fields_unverified:metadata.label_metadata?.format==='pds4'?'PDS4 标签，科学状态未验证':'已读取标签声明，科学状态未验证',label_conflict_unverified:'来源字段不一致'};
    for(const text of [`${metadata.product_id} / ${metadata.instrument||"仪器未知"}${metadata.target?' / '+metadata.target:''}`,product.path,`${(product.size/1024**2).toFixed(2)} MiB`,`${metadataLabels[metadata.metadata_status]||'元数据待核验'} / 校验未计算`])tr.append(node("td",text));
    const state=node("td"),label=node("span",availabilityLabels[product.availability]||"尚未检查");
    label.title=[product.availability_checked_at?new Date(product.availability_checked_at).toLocaleString("zh-CN"):"",product.availability_detail||""].join(" · ");
    if(["changed","metadata_changed","missing","not_file","inaccessible"].includes(product.availability))label.className="error";
    const detail=node("button","查看详情");detail.addEventListener("click",async()=>{try{const record=await api(`tasks/${taskId}/products/${product.id}`);if(current?.id===taskId)showProduct(record);}catch(error){fail(error);}});
    const readLabel=node('button','读取影像标签');readLabel.dataset.readLabel=product.id;
    readLabel.title='读取 PDS4 XML（最多 4 MiB）或 PDS3/ISIS 标签（最多 256 KiB），不解码像元';
    readLabel.addEventListener('click',async()=>{readLabel.disabled=true;try{
      const record=await api(`tasks/${taskId}/products/${product.id}/label`,'POST',{});
      if(current?.id!==taskId)return;
      await loadCatalog();showProduct(record);
      status('标签已读取：'+record.metadata.label_metadata.format+' · 仅标签声明，科学状态未验证');
    }catch(error){fail(error);}finally{readLabel.disabled=false;}});
    const more=node("details"),actions=node("div",undefined,"button-row");
    more.dataset.id=product.id;more.open=expanded.has(product.id);
    actions.append(readLabel);more.append(node("summary","更多操作"),actions);
    state.append(label,detail,more);tr.classList.toggle("is-selected",product.selected);
    if(/\.cub$/i.test(product.path)){
      const camera=node('button','中心点相机诊断');camera.dataset.cameraDiagnostic=product.id;
      camera.title='只读计算几何，可能读取该像元；不初始化或写回 CUB，不验证全景覆盖或科学精度';
      camera.addEventListener('click',async()=>{camera.disabled=true;try{const record=await api(`tasks/${taskId}/products/${product.id}/camera`,'POST',{});if(current?.id!==taskId)return;await loadCatalog();showProduct(record);status(record.metadata.camera_diagnostic.status==='passed_single_point'?'中心点诊断成功；全景覆盖与科学质量尚未验证':'相机诊断失败；具体缺项和原始日志已保留');}catch(error){fail(error);}finally{camera.disabled=false;}});
      actions.append(camera);
      if(supportsCameraSampling(metadata))actions.append(samplingButton(product,taskId));
      else if(!metadata.label_metadata)readLabel.title+="。读取后可确认此影像支持的相机检查。";
    }
    if(/\.tiff?$/i.test(product.path)){
      const inspect=node('button','检查栅格空间信息');inspect.dataset.inspectRaster=product.id;
      inspect.addEventListener('click',async()=>{inspect.disabled=true;try{const record=await api(`tasks/${taskId}/products/${product.id}/raster`,'POST',{});if(current?.id!==taskId)return;await loadCatalog();showProduct(record);status('栅格头部已读取，像元内容和覆盖仍待核验');}catch(error){if(current?.id===taskId){fail(error);await loadCatalog().catch(fail);}}finally{inspect.disabled=false;}});
      const choose=node('button','设为参考地形');choose.dataset.referenceDem=product.id;
      choose.disabled=['changed','metadata_changed','missing','inaccessible','not_file'].includes(product.availability);
      choose.title=choose.disabled?'请先重新导入有效文件':'检查 DEM 和研究区覆盖，确认高程约定后绑定并保存';
      choose.addEventListener('click',()=>window.referenceDemUI.openLocal(product));
      actions.append(inspect,choose);
    }
    const unlink=node("button","从本任务移除");
    unlink.onclick=()=>unlinkCatalog(product);actions.append(unlink);
    const src=metadata.production_source||product.inferred_source;
    if(src)tr.children[4].textContent=src.title+" · 版本 "+src.revision+" · 运行 "+src.run_id.slice(0,8)+" · 科学质量待核验";
    const issue=metadata.raster_failure,r=metadata.raster_metadata;
    if(issue||r){
      const stale=["changed","metadata_changed","missing","not_file","inaccessible"].includes(product.availability);
      const note=node("div",stale?"栅格检查已过期":issue?"栅格检查失败 · "+issue.detail:
        "头部已读 · "+r.width+" × "+r.height+" · "+r.band_count+" 波段",issue||stale?"error":"muted");
      note.title=new Date((issue||r).checked_at).toLocaleString("zh-CN");
      label.after(note);
    }
    tr.append(state);$("products").append(tr);}
  wrapper.scrollTop=scrollTop;
  renderReferenceDem();
  const inputRefresh=notifyProduction?window.productionUI?.catalogChanged():null;
  catalogSelectionControls();$("catalog-prev").disabled=page.offset===0;$("catalog-next").disabled=!page.has_more;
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
  const base=`匹配 ${page.matched} / ${page.total} · 跨页勾选 ${page.selected} · 第 ${Math.floor(page.offset/100)+1} 页`;
  summary.textContent=base;
  summary.title="文件状态对应最后检查时间。黄色显示最多 200 幅勾选足迹。";
  if(!page.selected)return;
  summary.textContent+=" · 读取足迹…";
  let footprints;
  try{
    footprints=await api(`tasks/${taskId}/footprints`+(session?"?search_id="+encodeURIComponent(session):""));
  }catch(error){
    if(stale())return;
    catalogFootprintSession=undefined;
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
    if(!item.selected)return;
    const note=byId.has(item.id)?(byId.get(item.id)==="search"?"足迹来自同景检索":""):
      limited?"未列入前 200 幅足迹":"暂无可用足迹";
    if(note)$("products").rows[index].cells[1].append(node("small",note,"footprint-note"));
  });
  summary.textContent=base+` · 足迹 ${count}`+(fromSearch?` · 检索补充 ${fromSearch}`:"")+
    (limited?"（已达显示上限）":page.selected>count?` · 缺足迹 ${page.selected-count}`:"");
  if(!count){
    const expand=node("button",$("catalog-focus").getAttribute("aria-pressed")==="true"?"还原分栏":"展开列表");
    expand.type="button";
    expand.onclick=()=>{$("catalog-focus").click();expand.textContent=$("catalog-focus").title;};
    expand.id="catalog-no-map";
    summary.append(" ",expand);
  }
  if(fromSearch)summary.title+=`其中 ${fromSearch} 个按同一任务内相同景号的检索记录定位。`;
  if(!limited&&page.selected>count)summary.title+="缺少足迹的输入未绘制，可尝试读取影像标签或导入伴随元数据。";
}
$("check-page").addEventListener("click",async()=>{const taskId=current?.id;if(!taskId)return;$("check-page").disabled=true;
  try{const result=await api(`tasks/${taskId}/availability`,"POST",{ids:products.map(p=>p.id)});if(current.id===taskId)await loadCatalog();status(`本页文件检查完成：${result.checked}/${result.requested} · 未读取影像内容${result.truncated?" · 已达时间限制，请继续检查":""}`);}catch(error){fail(error);}finally{$("check-page").disabled=false;}});
$("catalog-search-form").addEventListener("submit",event=>{event.preventDefault();catalogOffset=0;loadCatalog().catch(fail);});
$("catalog-prev").addEventListener("click",()=>{catalogOffset=Math.max(0,catalogOffset-100);loadCatalog().catch(fail);});
$("catalog-next").addEventListener("click",()=>{catalogOffset+=100;loadCatalog().catch(fail);});
$("catalog-import").addEventListener("click",()=>{$("catalog-result").textContent="";$("catalog-dialog").showModal();});
$("catalog-form").addEventListener("submit",async event=>{event.preventDefault();const button=event.submitter;button.disabled=true;$("catalog-result").textContent="正在建立索引，不读取影像像元…";
  const taskId=current.id;
  try{const result=await api(`tasks/${taskId}/catalog`,"POST",{path:$("catalog-path").value,recursive:$("catalog-recursive").checked});
    if(current?.id!==taskId)return;
    if(result.added){$("catalog-search").value="";catalogConditions={};catalogOffset=0;}
    await loadCatalog();
    $("catalog-result").textContent=`新增 ${result.added} · 更新 ${result.updated} · 未变化 ${result.unchanged}${result.pds4?' · 读取 PDS4 '+result.pds4+' 景':''} · ${result.truncated?"扫描已达限制，请缩小目录":"扫描完成"} · 新增文件未勾选，已保留原有勾选${result.errors.length?"；问题："+result.errors.join("；"):""}`;
  }catch(error){$("catalog-result").textContent=error.message;fail(error);}finally{button.disabled=false;}});
$("catalog-export").addEventListener("click",async()=>{try{const csv=await api(`tasks/${current.id}/export.csv`),url=URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"})),a=node("a");a.href=url;a.download="task-catalog.csv";document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);status("已生成所选产品清单，请选择保存位置");}catch(error){fail(error);}});
$("import-region").addEventListener("click",()=>{$("region-result").textContent="";$("region-dialog").showModal();});
$('region-source').addEventListener('click',()=>{$('region-source-detail').textContent=JSON.stringify({source:regionDraft?.source||'手工矩形 / 尚无区域',coordinate_system:regionDraft?.source_coordinate_system||'当前月球坐标约定',import_provenance:regionDraft?.import_provenance||null,unsaved_changes:dirty},null,2);$('region-source-dialog').showModal();});
$('export-region').addEventListener('click',()=>{if(dirty||!current?.region){status('请先保存当前研究区，再导出');return;}$('region-export-dialog').showModal();});
$('region-download').addEventListener('click',async()=>{
  const button=$('region-download');button.disabled=true;
  try{
    if(dirty||!current?.region)throw new Error('请先保存当前研究区，再导出');
    const kind=$('region-export-format').value,isJson=kind==='json';
    const response=await fetch(`/api/tasks/${current.id}/region.${isJson?'json':'zip'}`,{headers:{Authorization:`Bearer ${sessionStorage.getItem('workbench-token')||''}`}});
    if(!response.ok)throw new Error((await response.json()).error);
    const blob=await response.blob(),url=URL.createObjectURL(blob),a=node('a');a.href=url;a.download=isJson?'moon-region.json':'moon-region.zip';
    document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
    $('region-export-dialog').close();status('已生成月球研究区，请选择保存位置');
  }catch(error){fail(error);}finally{button.disabled=false;}
});
const regionFilesKey=files=>Array.from(files).map(file=>[file.name,file.size,file.lastModified].join(':')).join('|');
const jsonRegionFiles=files=>files.length===1&&/\.(geojson|json)$/i.test(files[0].name);
$("region-file").addEventListener('change',async()=>{
  const generation=++regionUploadGeneration,files=Array.from($('region-file').files);shapeUpload=null;
  $('confirm-moon').checked=false;
  $('region-longitudes').disabled=false;$('confirm-moon-text').textContent=geographicConfirmation;
  $('region-result').textContent='';$('shapefile-options').hidden=true;$('shapefile-feature').disabled=true;
  if(!files.length||jsonRegionFiles(files))return;
  try{
    if(files.length>5||files.reduce((sum,file)=>sum+file.size,0)>4*1024**2)throw new Error('请选择一套配套文件或 ZIP，总计不超过 4 MiB');
    $('region-result').textContent='正在检查配套文件及坐标定义…';
    const uploaded=[];
    for(const file of files){const bytes=new Uint8Array(await file.arrayBuffer());let binary='';for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));uploaded.push({name:file.name,data:btoa(binary)});}
    const preview=await api('regions/shapefile/inspect','POST',{files:uploaded});if(generation!==regionUploadGeneration)return;
    shapeUpload={files:uploaded,key:regionFilesKey(files),input_kind:preview.input_kind,input_coordinate_system:preview.input_coordinate_system};
    if(preview.input_kind==='projected'){$('region-longitudes').disabled=true;$('confirm-moon-text').textContent='我确认 X/Y 为 PRJ 所声明的月球米制投影坐标。工作台极区图形保留原始米制边界，其他区域按需加密后转换为月球经纬度。';}
    $('shapefile-summary').textContent=`${preview.crs_name} · ${preview.features.length} 个要素。${preview.notice}`;
    const select=$('shapefile-feature');select.replaceChildren();
    for(const feature of preview.features){const option=node('option',`要素 ${feature.index+1} · ${feature.points} 点 / ${feature.parts} 环 · ${Object.values(feature.attributes||{}).join(' / ')}${feature.eligible?'':' · 当前不支持'}`);option.value=feature.index;option.disabled=!feature.eligible;select.append(option);}
    const first=preview.features.find(feature=>feature.eligible);select.value=first?String(first.index):'';select.disabled=false;
    $('shapefile-options').hidden=false;$('region-result').textContent=first?'':'没有通过结构检查的要素，请核对拓扑、环方向或整体 2048 顶点/32 环上限';
  }catch(error){if(generation===regionUploadGeneration)$('region-result').textContent=error.message;}
});
$("region-form").addEventListener("submit",async event=>{event.preventDefault();const submit=event.submitter||$('region-form').querySelector('button[type="submit"]');submit.disabled=true;try{
  const files=$('region-file').files;if(!files.length)throw new Error('请选择区域文件');
  const coordinate_system={body:"Moon",radius_m:1737400,latitude_type:"planetocentric",longitude_direction:"east",longitude_range:$("region-longitudes").value==="360"?[0,360]:[-180,180],projection:"equirectangular",units:"degree"};
  let region;
  if(jsonRegionFiles(files)){if(files[0].size>768*1024)throw new Error('GeoJSON 形状文件不得超过 768 KiB');region=await api('regions/import','POST',{document:JSON.parse(await files[0].text()),coordinate_system});}
  else{if(!shapeUpload||shapeUpload.key!==regionFilesKey(files))throw new Error('请先完成配套文件与坐标检查');
    region=await api('regions/shapefile/import','POST',{files:shapeUpload.files,feature_index:Number($('shapefile-feature').value),coordinate_system:shapeUpload.input_kind==='projected'?shapeUpload.input_coordinate_system:coordinate_system});}
  setRegion(fromStored(region));$("region-dialog").close();editor.fit();$("pole-detail").hidden=["global","seam"].includes(editor.viewKey);
  status("区域已通过验证并载入，请保存任务");
}catch(error){$("region-result").textContent=error.message;}finally{submit.disabled=false;}});
const regionForm=$('region-form');
regionForm.addEventListener('invalid',event=>{
  $('region-result').textContent=event.target.id==='confirm-moon'?'请勾选坐标来源确认后再载入区域':event.target.id==='region-file'?'请选择区域文件；桌面选一份 SHP 会自动查找配套文件':'请选择一个可导入的区域要素';
},true);
function branchDialog(owner,snapshot){
  const dialog=$("branch-dialog"),field=$("branch-name"),note=$("branch-feedback");
  const submit=$("branch-submit"),cancel=$("branch-cancel");
  $("branch-title").textContent="从版本 "+snapshot.revision+" 新建分支";
  const suffix=" · 分支";
  field.value=snapshot.name.slice(0,100-suffix.length).replace(/[\uD800-\uDBFF]$/,"")+suffix;
  const validate=()=>{
    const n=Array.from(field.value.trim()).length;
    note.textContent=n?n+" / 100 字 · 只复制任务配置和区域":"请填写新任务名称";
    note.classList.toggle("error",!n);
    submit.disabled=!n;
  };
  field.oninput=validate;
  validate();
  dialog.oncancel=event=>{if(cancel.disabled)event.preventDefault();};
  $("branch-form").onsubmit=async event=>{
    event.preventDefault();
    if(submit.disabled||current?.id!==owner||!canLeave())return;
    submit.disabled=cancel.disabled=field.disabled=true;
    try{
      const task=await api("tasks/"+owner+"/branch","POST",{revision:snapshot.revision,name:field.value.trim()});
      dialog.close();$("history-dialog").close();
      await openTask(task.id);
    }catch(error){
      if(dialog.open){note.textContent=error.message;note.classList.add("error");}
      else fail(error);
    }finally{submit.disabled=cancel.disabled=field.disabled=false;}
  };
  dialog.showModal();field.select();
}
$("history").addEventListener("click",async()=>{
  const owner=current.id;
  try{
    const history=await api("tasks/"+owner+"/history");
    if(current?.id!==owner)return;
    $("history-list").replaceChildren();
    for(const snapshot of history){
      const row=node("div",undefined,"history-row"),branch=node("button","从此版本新建分支");
      const version=snapshot.revision+(snapshot.revision===current.revision?"（当前）":"");
      row.append(node("span","版本 "+version+" · "+new Date(snapshot.updated_at).toLocaleString("zh-CN")+" · "+snapshot.name),branch);
      branch.onclick=()=>branchDialog(owner,snapshot);
      $("history-list").append(row);
    }
    $("history-dialog").showModal();
  }catch(error){fail(error);}
});
for(const button of document.querySelectorAll("[data-close]"))button.addEventListener("click",()=>$(button.dataset.close).close());
async function loadRuns(){
  if(runTimer)clearTimeout(runTimer);if(!current)return;
  const taskId=current.id,runs=await api(`tasks/${taskId}/runs`);if(current.id!==taskId)return;
  $("runs").replaceChildren();
  const labels={queued:"排队",running:"运行中",completed:"文件属性审计完成",failed:"失败",cancelled:"已取消",interrupted:"已中断"};
  for(const run of runs){const row=node("div",undefined,"history-row");row.append(node("span",`${new Date(run.created_at).toLocaleString("zh-CN")} · ${labels[run.status]||run.status}${run.progress?` · 已检查 ${run.progress.checked}/${run.progress.total}`:""}${run.resumed_from?" · 恢复运行":""}${run.configuration_current?"":" · 当前配置已变更"}`));
    const controls=node("div",undefined,"button-row"),details=node("button","报告 / 日志");details.addEventListener("click",async()=>{try{
      const [detail,log]=await Promise.all([api(`tasks/${taskId}/runs/${run.id}`),api(`tasks/${taskId}/runs/${run.id}/log`)]);
      const report=detail.report;$("run-detail").textContent=`状态：${labels[detail.status]}\n质量：未评估\n报告文件完整性：${detail.output_valid===true?"已验证":detail.output_valid===false?"缺失或已变化":detail.report?"尚未验证":"尚无报告"}\n当前配置：${detail.configuration_current?"与冻结配置一致":"已变更，此报告属于历史配置"}\n${detail.error||""}\n${detail.output_error||""}\n${report?JSON.stringify(report,null,2):"后台尚未生成报告"}\n\n运行日志：\n${log.text}`;
      $("run-dialog").showModal();}catch(error){fail(error);}});controls.append(details);
    if(["queued","running"].includes(run.status)){const cancel=node("button","取消");cancel.addEventListener("click",async()=>{try{const answer=await api(`tasks/${taskId}/runs/${run.id}/cancel`,"POST",{});status(answer.message);await loadRuns();}catch(error){fail(error);}});controls.append(cancel);}
    if(["failed","cancelled","interrupted"].includes(run.status)&&run.configuration_current){const resume=node("button","恢复为新运行");resume.addEventListener("click",async()=>{try{if(dirty||selectionPending)throw new Error("请先保存当前更改");resume.disabled=true;await api(`tasks/${taskId}/runs/${run.id}/resume`,"POST",{});await loadRuns();status("已创建恢复运行；检查点结果会先复核文件属性");}catch(error){fail(error);resume.disabled=false;}});controls.append(resume);}
    row.append(controls);$("runs").append(row);
  }
  if(!runs.length)$("runs").append(node("p","尚无运行记录","section-note"));
  if(runs.some(r=>["queued","running"].includes(r.status)))runTimer=setTimeout(()=>loadRuns().catch(fail),1500);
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
  editor?.map.dispose();
};
async function start(){
  editor=new MoonMap.Editor(region=>{try{setRegion(region);}catch(error){fail(error);}},p=>{$("cursor").textContent=`经度 ${p[0].toFixed(4)}°　纬度 ${p[1].toFixed(4)}°`;},fail);
  for(const [key,label] of [["in","放大地图"],["out","缩小地图"]]){
    const button=$("map").querySelector(".ol-zoom-"+key);
    if(button){button.title=label;button.setAttribute("aria-label",label);}
  }
  const capabilities=await api("capabilities");goals=capabilities.goals;
  $('app-version').textContent=`LINUX · ${capabilities.version}`;
  $('region-export-format').querySelector('option[value="shp"]').disabled=!capabilities.features.shapefile_regions;
  trekConfig=await api("lunar-tiles/config");
  const preferences=await api("basemaps/preferences");$("basemap-select").value=preferences.source;$("basemap-opacity").value=preferences.opacity*100;$("basemap-grid").checked=preferences.show_grid;
  await refreshBasemaps();
  for(const id of ["goal","create-goal"])for(const[key,label]of Object.entries(goals)){const option=node("option",label);option.value=key;$(id).append(option);}
  $("new-task").disabled=$("welcome-create").disabled=false;
  await taskList();const environment=await api("environment");
  window.setupUI.badge(environment);
  status(environment.storage.warning||"本地后台已连接 · 可创建或重开任务");document.body.dataset.ready="true";
  if(environment.setup?.auto_started)window.setupUI.open();
}
window.addEventListener("DOMContentLoaded",()=>start().catch(fail),{once:true});

$("pole-detail").addEventListener("click",()=>{if(["global","seam"].includes(editor.viewKey)){status("请先切换到南极或北极视图");return;}editor.map.getView().setCenter([0,0]);editor.map.getView().setResolution(8);status("极点近景：按当前视图加载NAC瓦片；无数据处保留背景并明确标注");});
$("offline-map").addEventListener("click",()=>{
  $("basemap-select").value="2k";
  saveMapDisplay().catch(fail);
});
document.addEventListener("moon-tile-state",event=>{
  if($("basemap-select").value!=="trek")return;
  const {loaded,errors}=event.detail;
  $("offline-map").hidden=!!loaded||!errors||!basemapCatalog.some(item=>item.key==="2k"&&item.available);
  $("map-note").textContent=loaded?`LROC 高清 · 已载入 ${loaded} 块${errors?" · 部分瓦片不可用":""}`:"LROC 瓦片暂不可用 · 可切换底图";
  $("map-note").dataset.state=errors?"partial":"ready";
});
