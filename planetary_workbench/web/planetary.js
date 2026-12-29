"use strict";

// One living lunar workspace. Body changes do not unload a task, its drawing or downloads.
window.PlanetaryView=(()=>{
  const body=$("celestial-body"),callisto=$("callisto-workspace"),panel=$("map-panel");
  const locate=$("moon-locator"),lon=$("moon-lon"),lat=$("moon-lat"),direction=$("moon-longitude");
  const presets={near:[0,0],far:[180,0],north:[0,90],south:[0,-90]};
  const wrap=e=>((e%360)+360)%360;
  const signed=e=>wrap(e+180)-180;
  const fmt=n=>String(Number(n.toFixed(6)));
  const tasks=new Map();
  let map,globe,pins,task,renderFrame,transition=false;
  const inCallisto=()=>!callisto.hidden;
  function notify(message,error=false){
    if(!inCallisto())return;
    $("callisto-status").textContent=message;
    $("callisto-status").classList.toggle("error",error);
  }
  function selectWorkspace(next){
    document.body.dataset.body=next;
    const extension=next==="Callisto";
    $("moon-workspace").hidden=extension;
    callisto.hidden=$("callisto-status").hidden=!extension;
    body.value=next;
  }
  body.addEventListener("change",async()=>{
    if(transition)return;
    const next=body.value,previous=inCallisto()?"Callisto":"Moon";
    if(next===previous)return;
    transition=body.disabled=true;
    try{
      if(next==="Callisto"){
        cancelTaskOpen();
        if(!window.CallistoWorkspace)throw Error("木卫四扩展未加载，请重新打开工作台。");
        selectWorkspace(next);
        notify(hasDraft()?"月球任务的草稿已保留在本窗口。":"木卫四 · 数据筛选与清单");
        await window.CallistoWorkspace.open(callisto);
      }else{
        if(await window.CallistoWorkspace.close()===false){body.value=previous;return;}
        selectWorkspace(next);
        requestAnimationFrame(()=>{
          map.map.updateSize();
          if(task){renderScene();refresh();}
        });
      }
    }catch(error){
      selectWorkspace(previous);
      if(previous==="Moon")fail(error);else notify(error.message,true);
    }finally{
      transition=body.disabled=false;
    }
  });

  // Retain the exact form strings, including a trailing decimal and an unfinished minus sign.
  function pointFields(){
    if(!task.point)return ["",""];
    const [e,b]=task.point;
    return [fmt(wrap(task.lon==="E"?e:-e)),fmt(b)];
  }
  function pointText(p){
    if(Math.abs(p[1])===90)return p[1]>0?"北极 90°N":"南极 90°S";
    const x=task.lon==="E"?p[0]:-p[0];
    return Number(wrap(x).toFixed(4))%360+"°"+task.lon+"　"+Number(Math.abs(p[1]).toFixed(4))+"°"+(p[1]<0?"S":"N");
  }
  function formButtons(){
    $("moon-submit").disabled=!task.draft;
    $("moon-discard").hidden=!task.draft;
    $("moon-submit").parentElement.hidden=!!task.point&&!task.draft;
  }
  function clearError(){
    $("moon-invalid").hidden=true;
    for(const field of [lon,lat])field.removeAttribute("aria-invalid");
  }
  function readout(){
    const point=task.point;
    $("moon-mark").textContent=point?pointText(point):
      task.scene==="globe"?"单击月面，或标记当前视心":"平移模式下单击地图添加标记";
    $("moon-mark-actions").hidden=!point;
    $("moon-recenter").hidden=false;
    $("moon-locate").textContent=point&&!task.locator?"查看标记":"坐标定位";
    direction.value=task.lon;
    const [x,y]=task.draft||pointFields();
    if(lon.value!==x)lon.value=x;
    if(lat.value!==y)lat.value=y;
    formButtons();
  }
  const projection=([e,b])=>Math.abs(b)>73?(b>0?"north":"south"):Math.abs(signed(e))>160?"seam":"global";
  function updatePin(){
    pins.clear();
    if(!task?.point)return;
    const [e,b]=task.point;
    if(map.viewKey==="north"&&b<60||map.viewKey==="south"&&b> -60)return;
    const xy=map.fromGeo([signed(e),b]);
    if(xy.every(Number.isFinite))pins.addFeature(new ol.Feature(new ol.geom.Point(xy)));
  }
  function aimFlat(){
    const key=projection(task.point);
    if(map.viewKey!==key){
      $("map-view").value=key;
      map.setView(key);
      $("pole-detail").hidden=key==="global"||key==="seam";
    }
    map.map.updateSize();
    updatePin();
    const feature=pins.getFeatures()[0];
    if(feature)map.map.getView().setCenter(feature.getGeometry().getCoordinates());
    task.followFlat=false;
  }
  function mark([east,north],center=false){
    if(!Number.isFinite(east)||!Number.isFinite(north)||Math.abs(north)>90)return;
    task.point=[wrap(east),north];
    task.followFlat=task.scene==="globe";
    task.followGlobe=task.scene==="flat";
    if(center){
      if(task.scene==="flat")aimFlat();
      else [task.az,task.tilt]=task.point;
    }
    // A tap must not resize the viewport underneath the pointer.
    if(center)task.locator=true;
    updatePin();
    renderScene();
  }
  function unmark(){
    task.point=null;task.followFlat=task.followGlobe=false;
    updatePin();renderScene();
  }
  function number(field){
    const value=field.value.trim().replace("−","-");
    return /^[+-]?(?:[0-9]+[.]?[0-9]*|[.][0-9]+)$/.test(value)?Number(value):NaN;
  }
  function invalid(field){
    $("moon-invalid").textContent=field===lon?"经度须在 0 至 360° 之间。":"纬度须在 −90 至 90° 之间。";
    $("moon-invalid").hidden=false;
    field.setAttribute("aria-invalid","true");field.focus();
  }
  for(const field of [lon,lat])field.oninput=()=>{
    clearError();task.draft=[lon.value,lat.value];formButtons();
  };
  direction.onchange=()=>{
    if(task.draft&&lon.value.trim()){
      const x=number(lon);
      if(!Number.isFinite(x)||x<0||x>360){direction.value=task.lon;invalid(lon);return;}
      task.draft[0]=String(Number((360-x).toFixed(12))%360)+(lon.value.trim().endsWith(".")?".":"");
    }
    task.lon=direction.value;
    readout();if(task.scene==="globe")globe.set({lon:task.lon});
  };
  $("moon-coordinates").onsubmit=event=>{
    event.preventDefault();
    if(!task.draft)return;
    const x=number(lon),y=number(lat);
    if(!Number.isFinite(x)||x<0||x>360)return invalid(lon);
    if(!Number.isFinite(y)||Math.abs(y)>90)return invalid(lat);
    clearError();task.draft=null;
    mark([task.lon==="W"?-x:x,y],true);
  };
  $("moon-discard").onclick=()=>{
    task.draft=null;clearError();readout();lon.focus();
  };
  $("moon-clear").onclick=unmark;
  $("moon-recenter").onclick=()=>mark(task.point,true);
  $("moon-center").onclick=()=>{
    const {az,tilt}=globe.view();mark([az,tilt]);
  };

  // A polar region's vertices are in metres. Other polygons can cross the date line.
  function regionCenter(){
    const r=map.region;
    if(!r)return null;
    if(r.kind==="rectangle"){
      const {west,east,north,south}=r.bounds;
      return [wrap((west+east+(west>east?360:0))/2),(north+south)/2];
    }
    const points=map.parts().flatMap(p=>p.vertices);
    if(r.pole){
      const extent=r.extent||ol.extent.boundingExtent(points);
      return MoonMap.polarDegrees(ol.extent.getCenter(extent),r.pole);
    }
    if(!points.length)return null;
    const normal=ol.extent.boundingExtent(points);
    const seam=ol.extent.boundingExtent(points.map(([x,y])=>[wrap(x),y]));
    return ol.extent.getCenter(ol.extent.getWidth(normal)<=ol.extent.getWidth(seam)?normal:seam);
  }
  function viewState({az,tilt,mag}){
    return {az,tilt,mag};
  }
  function syncStatus({az,tilt,centered,off}){
    if(!task||task.scene!=="globe"||inCallisto())return;
    const exact=Object.keys(presets).find(k=>Math.abs(presets[k][1]-tilt)<.0001&&
      (Math.abs(tilt)>89.9999||Math.abs(signed(az-presets[k][0]))<.0001));
    $("moon-preset").value=exact||"custom";
    $("moon-center").disabled=!!task.point&&!!centered;
    $("moon-recenter").hidden=!!centered;
    if(task.point){
      const text=pointText(task.point)+(off?" · 视野外":"");
      if($("moon-mark").textContent!==text)$("moon-mark").textContent=text;
    }
  }
  function ensureGlobe(){
    if(globe)return;
    globe=new window.PlanetGlobe($("moon-stage"),{
      body:"Moon",onPoint:p=>{if(task.scene==="globe")mark(p);},
      onPick:id=>{
        const center=map.searchCenters?.find(c=>c.scene===id);
        if(center)aimGlobe(center.xy);
      },
      onChange:v=>{if(task?.scene==="globe")Object.assign(task,viewState(v));},
      onStatus:syncStatus,onError:message=>status(message,true)
    });
  }
  function aimGlobe([az,tilt],mag=task.mag){
    Object.assign(task,{az:wrap(az),tilt,mag});
    globe.set({az:task.az,tilt,mag});
  }
  function trackMap(){
    if(!task||task.scene!=="globe"||inCallisto())return;
    const center=map.map.getView().getCenter();
    if(!center)return;
    const p=map.toGeo(center);
    if(p.every(Number.isFinite))aimGlobe(p);
  }
  function refresh(){
    if(renderFrame)return;
    renderFrame=requestAnimationFrame(()=>{
      renderFrame=0;
      if(!task||task.scene!=="globe"||inCallisto()||$("deck").hidden)return;
      $("moon-region").hidden=!map.region;
      $("moon-selection").hidden=$("fit-selected").hidden;
      globe.set(map.globeLayers());
    });
  }
  function renderScene(){
    const flat=task.scene==="flat",size=task.scene==="size",sphere=!flat&&!size;
    panel.dataset.scene=task.scene;
    $("moon-flat").setAttribute("aria-pressed",String(flat));
    $("moon-globe").setAttribute("aria-pressed",String(sphere));
    $("moon-tools").hidden=!sphere;
    $("moon-stage").hidden=flat;
    $("moon-back").hidden=!size;
    $("moon-back").textContent=task.previous==="flat"?"← 返回二维地图":"← 返回三维球体";
    $("moon-grid").checked=task.grid;
    $("moon-region").hidden=!map.region;
    $("moon-selection").hidden=$("fit-selected").hidden;
    $("map").inert=!flat;
    locate.hidden=size||!task.locator;
    // Keep OpenLayers' geometry stable during comparison and rotation.
    if(flat)panel.classList.toggle("moon-map-inset",task.locator);
    $("moon-locate").setAttribute("aria-expanded",String(!locate.hidden));
    if(!size)readout();
    if(flat){
      map.map.updateSize();
      if(task.followFlat&&task.point)aimFlat();
      else updatePin();
    }else{
      ensureGlobe();
      if(sphere&&task.followGlobe&&task.point){
        [task.az,task.tilt]=task.point;task.followGlobe=false;
      }
      globe.set({...viewState(task),scene:task.scene,grid:task.grid,lon:task.lon,point:task.point,
        ...(sphere?map.globeLayers():{})});
      globe.resize();
    }
  }
  function changeScene(scene){
    if(!task||scene===task.scene||drawingPending())return;
    if(scene==="globe"&&map.mode!=="pan")document.querySelector('[data-mode="pan"]').click();
    if(task.scene==="globe")Object.assign(task,viewState(globe.view()));
    if(scene==="size")task.previous=task.scene;
    if(scene==="globe"&&!task.visited){
      task.visited=true;
      const location=regionCenter()||map.toGeo(map.map.getView().getCenter());
      if(location?.every(Number.isFinite)) [task.az,task.tilt]=location;
      if(!task.point&&!task.draft)task.locator=panel.clientWidth>=700;
    }
    if(!$("basemap-controls").hidden)$("basemap-button").click();
    task.scene=scene;
    renderScene();
    if(scene==="size")$("moon-back").focus();
  }
  $("moon-flat").onclick=()=>changeScene("flat");
  $("moon-globe").onclick=()=>changeScene("globe");
  $("moon-compare").onclick=()=>changeScene("size");
  $("moon-back").onclick=()=>{changeScene(task.previous);$("moon-compare").focus();};
  $("moon-region").onclick=()=>{const position=regionCenter();if(position)aimGlobe(position);};
  $("moon-selection").onclick=()=>$("fit-selected").click();
  $("moon-preset").onchange=event=>{
    const xy=presets[event.target.value];if(xy)aimGlobe(xy,1);
  };
  $("moon-grid").onchange=()=>{task.grid=$("moon-grid").checked;globe.set({grid:task.grid});};
  $("moon-locate").onclick=()=>{
    if(drawingPending())return;
    if(task.scene==="flat"&&map.mode!=="pan")document.querySelector('[data-mode="pan"]').click();
    task.locator=!task.locator;renderScene();
  };
  $("moon-dismiss").onclick=()=>{task.locator=false;renderScene();$("moon-locate").focus();};
  function handleKey(event){
    if(inCallisto())return true;
    if(!task||$("workspace").hidden||$("deck").hidden||event.key!=="Escape")return false;
    if(task.scene==="size")$("moon-back").click();
    else if(task.draft&&locate.contains(event.target))$("moon-discard").click();
    else if(!locate.hidden&&!map.sketching)$("moon-dismiss").click();
    else return false;
    event.preventDefault();return true;
  }
  function beforeDrawing(){
    if(!task)return;
    task.locator=false;
    if(task.scene!=="flat")changeScene("flat");
    else if(!locate.hidden)renderScene();
  }
  function attach(editorMap){
    map=editorMap;
    pins=new ol.source.Vector({wrapX:false});
    map.map.addLayer(new ol.layer.Vector({source:pins,style:new ol.style.Style({
      image:new ol.style.Circle({radius:6,fill:new ol.style.Fill({color:"#ffbd40"}),
        stroke:new ol.style.Stroke({color:"#172134",width:2})})
    })}));
    map.onGlobeUpdate=refresh;
    map.map.on("change:view",()=>{if(task)updatePin();});
    map.map.on("singleclick",event=>{
      if(inCallisto()||task?.scene!=="flat"||locate.hidden||map.mode!=="pan"||map.sketching)return;
      const xy=map.toGeo(event.coordinate);
      if((map.viewKey==="north"&&xy[1]<60)||(map.viewKey==="south"&&xy[1]> -60))return;
      mark(xy);
    });
  }
  function openTask(id){
    if(!tasks.has(id))tasks.set(id,{scene:"flat",previous:"flat",lon:"E",grid:false,point:null,
      az:0,tilt:0,mag:1,visited:false,locator:false,draft:null});
    task=tasks.get(id);
    clearError();renderScene();
  }
  return {attach,openTask,handleKey,beforeDrawing,notify,refresh,trackMap};
})();
