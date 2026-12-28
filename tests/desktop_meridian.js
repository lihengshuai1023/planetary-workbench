(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const check=(ok,message)=>{if(!ok)throw Error(message+" / "+$("status").textContent);};
  const change=(id,value)=>{$(id).value=value;$(id).dispatchEvent(new Event('change'));};
  const mode=key=>document.querySelector('[data-mode="'+key+'"]').click();
  const draw=ring=>editor.draw.dispatchEvent({type:"drawend",feature:new ol.Feature(new ol.geom.Polygon([[...ring,ring[0]]]))});
  const shape=()=>editor.source.getFeatures()[0]?.getGeometry();
  const openRectangle=async()=>{
    $("region-rectangle").click();
    for(let n=0;n<120&&$("rectangle-fields").disabled;n++)await new Promise(resolve=>setTimeout(resolve,25));
    check($("rectangle-dialog").open&&!$("rectangle-fields").disabled&&!$("rectangle-error").textContent,
      "经纬度矩形可编辑 "+$("rectangle-error").textContent);
  };
  const closeRectangle=()=>document.querySelector('[data-close="rectangle-dialog"]').click();
  const near=(a,b)=>Math.abs(a-b)<1e-7;
  async function until(condition,label){
    for(let i=0;i<160;i++){if(condition())return;await new Promise(resolve=>setTimeout(resolve,30));}
    check(false,label+" / "+$("region-result").textContent);
  }
  async function exportAndReopen(bounds,format){
    await openRectangle();
    for(const [key,value] of Object.entries(bounds))$("rect-"+key).value=value;
    $("rectangle-apply").click();
    await saveTask();
    check(!dirty&&MoonMap.wideCap(current.region),"应为高纬宽扇区");
    $("export-region").click();
    check($("region-export-note").textContent.includes("180°"),"未说明长弧");
    let file;
    // 直接保留浏览器为下载生成的文件。桌面 CSP 不允许 fetch(blob:)。
    const create=URL.createObjectURL,files=new Map();
    URL.createObjectURL=blob=>{
      const url=create.call(URL,blob);
      files.set(url,blob);
      return url;
    };
    const receive=event=>{
      const a=event.target.closest("a[download]");
      if(!a)return;
      event.preventDefault();
      const blob=files.get(a.href);
      if(blob?.size)file=new File([blob],a.download,{type:blob.type});
    };
    document.addEventListener("click",receive,true);
    try{
      $("region-export-format").value=format;$("region-download").click();
      await until(()=>file&&!$("region-export-dialog").open,"未返回研究区文件");
    }finally{
      URL.createObjectURL=create;
      document.removeEventListener("click",receive,true);
    }
    check(file.name===(format==="json"?"moon-region.json":"moon-region.zip"),"文件名与格式不一致");
    const transfer=new DataTransfer();transfer.items.add(file);
    $("has-region").click();
    $("import-region").click();
    $("region-file").files=transfer.files;$("region-file").dispatchEvent(new Event("change"));
    if(format==="shp"){
      check($("confirm-moon").disabled,"不应在检查 PRJ 前确认");
      await until(()=>!$("confirm-moon").disabled&&!$("shapefile-options").hidden,"未识别 SHP");
    }
    $("confirm-moon").click();
    $("region-form").requestSubmit();
    await until(()=>!$("region-dialog").open,"重新导入区域");
    check(regionDraft.kind==="rectangle"&&MoonMap.wideCap(regionDraft),"长弧被误读为短弧");
    await saveTask();
    await openTask(fixture.other);
    check(!dirty&&Object.keys(bounds).every(key=>regionDraft.bounds[key]===bounds[key]),"长弧重开后四界变化");
  }
  try{
    await openTask(fixture.task);
    check($("bounds").hidden&&!$("region-rectangle").hidden,"空任务直接输入经纬度");
    await openRectangle();
    check(!$("rect-west").value,"空任务不沿用其他任务的边界");
    closeRectangle();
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
    await openRectangle();
    check(+$("rect-west").value===179&&+$("rect-east").value===-178,"跨缝外接范围使用短弧");
    closeRectangle();
    check(!dirty&&regionDraft.kind==="polygon","取消后保留原图形");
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
      const original=JSON.stringify(regionDraft),history=undo.length;
      $("region-degrees").click();
      check(!dirty&&undo.length===history&&JSON.stringify(readRegion())===original,"切换顶点单位保留原几何");
      const lon=$("vertices").querySelector("input"),lat=lon.nextElementSibling;
      const coordsDeg=ol.proj.transform([-1000,-1000],"MOON:"+pole,MoonMap.GEO);
      check(near(+lon.value,coordsDeg[0])&&near(+lon.nextElementSibling.value,coordsDeg[1]),"投影顶点转经纬度");
      lon.value=181;lon.dispatchEvent(new Event("change"));
      check(!dirty&&$("validation").textContent.includes("经度"),"错误经度不修改原点");
      lon.value=coordsDeg[0]+2;lon.dispatchEvent(new Event("change"));
      const expected=ol.proj.transform([coordsDeg[0]+2,coordsDeg[1]],MoonMap.GEO,"MOON:"+pole);
      check(dirty&&regionDraft.parts[0].vertices[0].every((v,i)=>near(v,expected[i])),"经纬度编辑顶点回写投影坐标");
      check(lat.isConnected&&lon.isConnected,"连续编辑保留输入框");
      lat.value=pole==="north"?89.96:-89.96;lat.dispatchEvent(new Event("change"));
      check(near(+lon.value,coordsDeg[0]+2)&&near(Math.abs(+lat.value),89.96),"连续编辑纬度保留刚设定的经度");
      $("undo").click();
      $("undo").click();
      check(!dirty&&JSON.stringify(regionDraft)===original,"撤销顶点编辑");
      await openRectangle();
      check(+$("rect-west").value===-180&&+$("rect-east").value===180&&
        Math.abs(+$("rect-"+pole).value)===90,"包极使用全周外接范围");
      closeRectangle();
      $("region-metres").click();
      check(!dirty&&$("vertex-units").textContent.includes("米"),"恢复米制输入");
    }
    await openTask(fixture.task);
    check(editor.viewKey==="seam"&&regionDraft.vertices.length===4&&shape().getExtent()[2]===182,"跨缝重开");
    await openTask(fixture.other);
    check(editor.viewKey==="north"&&regionDraft.parts[0].vertices[2][1]===1700,"包极重开");
    const withHole=clone(regionDraft);
    withHole.parts[0].holes.push([[-50,-50],[-50,50],[50,50],[50,-50]]);
    setRegion(withHole);change("region-ring","1");$("region-degrees").click();
    const holeLon=$("vertices").querySelector("input");
    holeLon.value=+holeLon.value+1;holeLon.dispatchEvent(new Event("change"));
    check(JSON.stringify(regionDraft.parts[0].vertices)===JSON.stringify(withHole.parts[0].vertices)&&
      regionDraft.parts[0].holes[0][0][0]!==-50,"编辑内环不改变外环");
    $("undo").click();$("undo").click();
    check(!dirty,"撤销内环修改和插入");
    change("map-view","south");mode("rectangle");
    draw([[180,-180],[360, -180],[360,180],[180,180]]);
    await saveTask();
    const box=JSON.stringify(regionDraft);
    $("region-degrees").click();
    check(!dirty&&JSON.stringify(readRegion())===box&&near(+$("polar-x0").value,135),"米制矩形按对角点切换单位");
    change("polar-x0","130");
    check(dirty&&regionDraft.extent[2]===360&&regionDraft.extent[3]===180&&near(+$("polar-x0").value,130),"仅编辑一个角点");
    $("undo").click();
    $("region-metres").click();
    check(!dirty&&JSON.stringify(readRegion())===box,"撤销后米制原值保留");
    change("polar-x0",999);$("region-degrees").click();
    check(!dirty&&$("validation").textContent.includes("上一次")&&JSON.stringify(readRegion())===box,"非法输入不阻断单位切换");
    await openRectangle();
    check(near(+$("rect-west").value,45)&&near(+$("rect-east").value,135)&&
      near(+$("rect-south").value,MoonMap.polarDegrees([180,0],"south")[1]),"外接纬度包含边中点");
    $("rectangle-apply").click();
    check(regionDraft.kind==="rectangle"&&!$("bounds").hidden&&dirty,"显式转换成四界");
    $("undo").click();
    check(!dirty&&JSON.stringify(regionDraft)===box,"撤销转换恢复投影矩形");
    $("has-region").click();
    check(!$("has-region").checked&&$("bounds").hidden&&!$("region-rectangle").hidden,"取消勾选时仍可重新输入");
    $("has-region").click();
    check(!dirty&&JSON.stringify(regionDraft)===box,"重新启用恢复原区域");
    $("has-region").click();
    await openRectangle();
    $("rect-west").value=12;$("rect-east").value=12;
    $("rectangle-apply").click();
    check($("rectangle-dialog").open&&!!$("rectangle-error").textContent&&!regionDraft,"无效四界就地纠错");
    $("rect-east").value=16;$("rect-south").value=-88;$("rect-north").value=-87;
    $("rectangle-apply").click();
    check($("has-region").checked&&!$("bounds").hidden&&!$("west").matches(":disabled")&&+$("west").value===12,"应用后自动启用可编辑四界");
    change("west",11);await saveTask();await openTask(fixture.other);
    check(!dirty&&regionDraft.kind==="rectangle"&&regionDraft.bounds.west===11,"四界保存重开");
    await exportAndReopen({west:-180,east:15,south:-90,north:-75},"json");
    await exportAndReopen({west:-10,east:-30,south:75,north:85},"shp");
    state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;if(dirty)await saveTask();}
  state.done=true;
})();void 0;
