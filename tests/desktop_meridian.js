(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const check=(ok,message)=>{if(!ok)throw Error(message+" / "+$("status").textContent);};
  const change=(id,value)=>{$(id).value=value;$(id).dispatchEvent(new Event('change'));};
  const mode=key=>document.querySelector('[data-mode="'+key+'"]').click();
  const draw=ring=>editor.draw.dispatchEvent({type:"drawend",feature:new ol.Feature(new ol.geom.Polygon([[...ring,ring[0]]]))});
  const shape=()=>editor.source.getFeatures()[0]?.getGeometry();
  try{
    await openTask(fixture.task);
    change("map-view","seam");mode("rectangle");
    draw([[178,0],[182,0],[182,1],[178,1]]);
    check(regionDraft.bounds.west===178&&regionDraft.bounds.east===-178,"跨缝矩形范围");
    await saveTask();check(!dirty&&current.region.wraps,"跨缝矩形保存");
    mode("polygon");draw([[179,0],[181,0],[181,1],[179,1]]);
    check(shape().getExtent()[2]===181,"连续经度绘制");
    $("vertices").querySelector("button").click();
    check(regionDraft.vertices[1][0]===180,"跨接缝插入中点");
    $("undo").click();
    change("map-view","global");
    check(shape().getType()==="MultiLineString","避免全球地图横跨折线");
    mode("edit");check(editor.viewKey==="seam"&&shape().getType()==="Polygon","切回跨缝编辑");
    const coords=shape().getCoordinates();coords[0][1][0]=182;shape().setCoordinates(coords);
    editor.modify.dispatchEvent({type:"modifyend"});
    check(regionDraft.vertices[1][0]===-178,"跨缝编辑提交");
    await saveTask();check(!dirty&&current.region.wraps&&current.region.geometry.type==="MultiPolygon","跨缝保存");
    await openTask(fixture.other);
    for(const pole of ["south","north"]){
      change("map-view",pole);mode("polygon");
      draw([[-1000,-1000],[1500,-1200],[700,1600],[-1800,900]]);
      check(regionDraft.kind==="polar_polygon"&&regionDraft.pole===pole&&shape().intersectsCoordinate([0,0]),"包极绘制");
      check($("vertex-units").textContent.includes("米"),"米制编辑");
      change("map-view","global");check(shape().getType()==="MultiLineString","全球投影");
      mode("edit");check(editor.viewKey===pole&&shape().intersectsCoordinate([0,0]),"回到原极区");
      const coords=shape().getCoordinates();coords[0][2][1]=1700;shape().setCoordinates(coords);
      editor.modify.dispatchEvent({type:"modifyend"});
      check(regionDraft.parts[0].vertices[2][1]===1700,"保留投影米制编辑");
      await saveTask();check(!dirty&&current.region.pole===pole,"环极保存");
    }
    await openTask(fixture.task);
    check(editor.viewKey==="seam"&&regionDraft.vertices.length===4&&shape().getExtent()[2]===182,"跨缝重开");
    await openTask(fixture.other);
    check(editor.viewKey==="north"&&regionDraft.parts[0].vertices[2][1]===1700,"包极重开");
    state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;if(dirty)await saveTask();}
  state.done=true;
})();void 0;
