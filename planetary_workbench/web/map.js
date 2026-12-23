"use strict";
// 明确指定月球球体；从不使用 OpenLayers 的地球默认底图或默认经纬转换。
const MoonMap = (() => {
  const R = 1737400, GEO = "MOON:GEO";
  proj4.defs(GEO, `+proj=longlat +datum=none +R=${R} +no_defs`);
  for (const [key, latitude] of [["north",90],["south",-90]]) {
    proj4.defs(`MOON:${key}`, `+proj=stere +lat_0=${latitude} +lat_ts=${latitude} +lon_0=0 +k=1 +datum=none +R=${R} +units=m +no_defs`);
  }
  const cap = 2*R*Math.tan(Math.PI/12);
  // OpenLayers 的默认角度单位和点分辨率采用地球尺度，必须在注册前显式覆盖。
  ol.proj.addProjection(new ol.proj.Projection({code:GEO,units:"degrees",metersPerUnit:R*Math.PI/180,
    extent:[-180,-90,180,90],worldExtent:[-180,-90,180,90],global:true,
    getPointResolution:(resolution,point)=>resolution*(1+Math.cos(point[1]*Math.PI/180))/2}));
  for(const key of ["north","south"])ol.proj.addProjection(new ol.proj.Projection({
    code:`MOON:${key}`,units:"m",metersPerUnit:1,extent:[-2*R,-2*R,2*R,2*R],
    getPointResolution:(resolution,point)=>resolution/(1+(point[0]**2+point[1]**2)/(4*R**2))}));
  ol.proj.proj4.register(proj4);
  ol.proj.get(GEO).setExtent([-180,-90,180,90]);
  ol.proj.get(GEO).setWorldExtent([-180,-90,180,90]);
  ol.proj.get(GEO).setGlobal(true); // 栅格重投影需要经度周期；编辑图层仍全部 wrapX:false。
  for (const key of ["north","south"]) ol.proj.get(`MOON:${key}`).setExtent([-2*R,-2*R,2*R,2*R]);

  // 在与后台一致的月球心射平面上细分源边，再变回经纬度供当前地图投影显示。
  function polarRing(ring,pole){
    const sign=pole==='north'?1:-1;
    const projected=ring.map(([lon,lat])=>{
      const rho=Math.tan((90-sign*lat)*Math.PI/180),angle=lon*Math.PI/180;
      return [rho*Math.sin(angle),rho*Math.cos(angle)];
    });
    const points=[];
    for(let i=1;i<projected.length;i++){
      const [x,y]=projected[i-1],dx=projected[i][0]-x,dy=projected[i][1]-y;
      const steps=Math.min(128,Math.max(1,Math.ceil(Math.hypot(dx,dy)*R/4000)));
      points.push(ring[i-1]);
      for(let j=1;j<steps;j++){
        const a=x+dx*j/steps,b=y+dy*j/steps;
        points.push([Math.atan2(a,b)*180/Math.PI,sign*(90-Math.atan(Math.hypot(a,b))*180/Math.PI)]);
      }
    }
    points.push(ring[ring.length-1]);
    return points;
  }

  // 全球视图只画分段轮廓。接缝两侧分别截断，避免多边形从地图中间横穿。
  function splitOutline(ring){
    const lines=[];
    let line=[ring[0]];
    for(let i=1;i<ring.length;i++){
      const a=ring[i-1],b=ring[i];
      if(Math.abs(b[0]-a[0])>180){
        const edge=a[0]>0?180:-180,span=b[0]+2*edge-a[0];
        const lat=span?a[1]+(b[1]-a[1])*(edge-a[0])/span:a[1];
        line.push([edge,lat]);lines.push(line);line=[[-edge,lat]];
      }
      line.push(b);
    }
    lines.push(line);
    return lines;
  }

  function boxCorners([x0,y0,x1,y1]){
    return [[x0,y0],[x1,y0],[x1,y1],[x0,y1],[x0,y0]];
  }
  const geographic=view=>view==="global"||view==="seam";
  const seamLon=lon=>lon<0?lon+360:lon;
  const crosses=ring=>ring.some((p,i)=>Math.abs(p[0]-ring[(i+1)%ring.length][0])>180);
  function outlines(rings,view){
    if(view==="global")return new ol.geom.MultiLineString(rings.flatMap(splitOutline));
    const lines=rings.flatMap(ring=>splitOutline(ring.map(([lon,lat])=>[seamLon(lon)-180,lat])));
    return new ol.geom.MultiLineString(lines.map(line=>line.map(([x,y])=>[x+180,y])));
  }
  function polarGeometry(region,view){
    const parts=region.kind==="polar_rectangle"?[[boxCorners(region.extent)]]:
      region.parts.map(p=>[p.vertices,...(p.holes||[])].map(r=>[...r,r[0]]));
    if(view===region.pole)return parts.length===1?new ol.geom.Polygon(parts[0]):new ol.geom.MultiPolygon(parts);
    if(!geographic(view))return null;
    // 经纬视图只显示投影直边的轮廓，接缝两侧分别绘制，绝不穿过整张地图。
    return outlines(parts.flat().map(ring=>{
      const points=[],steps=Math.min(128,Math.max(4,Math.ceil(2048/ring.length)));
      for(let i=0;i<ring.length-1;i++){
        const a=ring[i],b=ring[i+1];
        for(let k=0;k<=steps;k++){
          const xy=a.map((v,j)=>v+(b[j]-v)*k/steps);
          const p=ol.proj.transform(xy,"MOON:"+region.pole,GEO);
          if(!xy[0]&&!xy[1]){
            for(const q of [a,b])if(q[0]||q[1])points.push([ol.proj.transform(q,"MOON:"+region.pole,GEO)[0],p[1]]);
          }else points.push(p);
        }
      }
      return points;
    }),view);
  }

  // 主地图和像对预览只共享投影、几何和本地底图逻辑，各自拥有独立的视图与图层。
  class MoonView {
    constructor(){
      this.region=null;
      this.projection=GEO;
      this.source=new ol.source.Vector({wrapX:false});
      this.imageLayer=new ol.layer.Image();
    }
    fromGeo(p) { return this.viewKey==="seam"?[seamLon(p[0]),p[1]]:ol.proj.transform(p,GEO,this.projection); }
    toGeo(p) {
      const c=ol.proj.transform(p,this.projection,GEO);
      if(this.viewKey==="seam"&&c[0]>180)c[0]-=360;
      // 只消除浮点投影误差，不静默修正真正的非法纬度。
      return [Math.max(-180,Math.min(180,c[0])), Math.abs(Math.abs(c[1])-90)<1e-8 ? Math.sign(c[1])*90 : c[1]];
    }
    parts(){
      if(!this.region||this.region.kind==="polar_rectangle")return [];
      if(this.region.parts)return this.region.parts;
      if(!this.region.vertices&&["polygon","multipolygon"].includes(this.region.kind)&&this.region.geometry){
        const g=this.region.geometry,polygons=g.type==="Polygon"?[g.coordinates]:g.coordinates;
        return polygons.map(([outer,...holes])=>({vertices:outer.slice(0,-1),holes:holes.map(ring=>ring.slice(0,-1))}));
      }
      if(this.region.kind==='polygon')return [this.region];
      const b=this.region.bounds;
      return [{vertices:[[b.west,b.south],[b.east,b.south],[b.east,b.north],[b.west,b.north]],holes:[]}];
    }
    editView(){
      if(!this.region)return this.viewKey;
      if(this.region?.pole)return this.region.pole;
      const b=this.region?.bounds,parts=this.parts();
      if(b?b.west>b.east:parts.some(part=>[part.vertices,...(part.holes||[])].some(crosses)))return "seam";
      if(parts.length>1){
        const xs=parts.flatMap(p=>p.vertices.map(v=>v[0])),shifted=xs.map(seamLon);
        if(Math.max(...xs)-Math.min(...xs)>180&&Math.max(...shifted)-Math.min(...shifted)<=180)return "seam";
      }
      return this.viewKey==="seam"?"global":this.viewKey;
    }
    renderRegion() {
      this.source.clear();
      if(this.region?.pole){
        const geometry=polarGeometry(this.region,this.viewKey);
        if(geometry){
          const feature=new ol.Feature(geometry);
          if(this.mode==="edit"&&this.region.kind==="polar_rectangle"&&this.viewKey===this.region.pole){
            const handles=new ol.style.Style({
              geometry:f=>new ol.geom.MultiPoint(f.getGeometry().getCoordinates()[0].slice(0,4)),
              image:new ol.style.Circle({radius:5,fill:new ol.style.Fill({color:"#fff"}),
                stroke:new ol.style.Stroke({color:"#397af0",width:2})})
            });
            feature.setStyle([this.layer.getStyle(),handles]);
          }
          this.source.addFeature(feature);
        }
        return;
      }
      const parts=this.parts();if(!parts.length)return;
      const wrapped=this.editView()==="seam";
      const rings=parts.flatMap(part=>[part.vertices,...(part.holes||[])]);
      if((wrapped&&this.viewKey==="global")||(this.viewKey==="seam"&&!wrapped&&rings.some(r=>crosses(r.map(p=>this.fromGeo(p)))))){
        this.source.addFeature(new ol.Feature(outlines(rings.map(r=>[...r,r[0]]),this.viewKey)));
        return;
      }
      // 极区将经纬直线边细分后投影；顶点编辑仍使用原始顶点，视图切换不改变领域几何。
      const coordinates=parts.map(part=>[part.vertices,...(part.holes||[])].map(points=>{
        const dense=[],closed=[...points,points[0]].map(([x,y])=>[wrapped?seamLon(x):x,y]);
        for(let i=0;i<points.length;i++){
          const a=closed[i],b=closed[i+1],n=this.mode==='edit'?1:Math.max(1,Math.ceil(Math.max(Math.abs(a[0]-b[0]),Math.abs(a[1]-b[1]))/2));
          for(let k=0;k<n;k++)dense.push(this.fromGeo([a[0]+(b[0]-a[0])*k/n,a[1]+(b[1]-a[1])*k/n]));
        }
        dense.push(dense[0]);return dense;
      }));
      if(coordinates.flat(3).some(value=>!Number.isFinite(value)))return;
      const geometry=coordinates.length===1?new ol.geom.Polygon(coordinates[0]):new ol.geom.MultiPolygon(coordinates);
      this.source.addFeature(new ol.Feature(geometry));
    }
    searchGeometry(footprint){
      const pole=footprint.pole;
      if(pole&&!geographic(this.viewKey)&&this.viewKey!==pole)return null;
      const polygons=footprint.type==='Polygon'?[footprint.coordinates]:footprint.coordinates;
      const sampled=pole?polygons.map(rings=>rings.map(ring=>polarRing(ring,pole))):polygons;
      const coordinates=sampled.map(rings=>rings.map(ring=>ring.map(p=>this.fromGeo(p))));
      if(geographic(this.viewKey)&&(pole||coordinates.flat().some(crosses)))return outlines(sampled.flat(),this.viewKey);
      if(!coordinates.flat(3).every(Number.isFinite))return null;
      return footprint.type==='Polygon'?new ol.geom.Polygon(coordinates[0]):new ol.geom.MultiPolygon(coordinates);
    }
    setTrek(config,enabled){
      const generation=this.tileGeneration=(this.tileGeneration||0)+1;
      this.tileGroup.getLayers().clear();this.trekConfig=enabled?config:null;this.tileLoaded=0;this.tileErrors=0;this.tileLayerStats={};
      if(!enabled||!config)return;
      const keys=geographic(this.viewKey)?['wac']:[`${this.viewKey}_wac`,`${this.viewKey}_nac`];
      for(const id of keys){const item=config.layers.find(layer=>layer.id===id);if(!item)continue;
        const grid=new ol.tilegrid.WMTS({extent:item.extent,origins:item.grids.map(g=>g.origin),resolutions:item.grids.map(g=>g.resolution),matrixIds:item.grids.map(g=>g.id),sizes:item.grids.map(g=>g.size),tileSize:256});
        const source=new ol.source.WMTS({url:`/lunar-tiles/${id}/{TileMatrix}/{TileRow}/{TileCol}.png`,requestEncoding:'REST',layer:id,style:'default',matrixSet:'default028mm',format:'image/png',projection:item.projection,tileGrid:grid,wrapX:id==='wac',transition:0});
        source.on('tileloadend',()=>{if(generation!==this.tileGeneration)return;this.tileLoaded++;this.tileLayerStats[id]=(this.tileLayerStats[id]||0)+1;this.notifyTiles();});
        source.on('tileloaderror',()=>{if(generation!==this.tileGeneration)return;this.tileErrors++;this.notifyTiles();});
        this.tileGroup.getLayers().push(new ol.layer.Tile({source,extent:id==='wac'?undefined:item.extent,maxResolution:id.endsWith('_nac')?2000:undefined}));
      }
    }
    setBasemap(metadata,enabled) {
      this.basemapMetadata=enabled?metadata:null;
      if(!enabled || !metadata){this.imageLayer.setSource(null);return;}
      const key=metadata.url+'|'+this.viewKey;
      if(this.basemapKey===key&&this.imageLayer.getSource())return;
      this.basemapKey=key;
      if(!geographic(this.viewKey)){this.setPolarBasemap(metadata,this.viewKey);return;}
      if(this.viewKey==='seam'){this.setSeamBasemap(metadata);return;}
      const source=new ol.source.ImageStatic({url:metadata.url,imageExtent:metadata.extent,projection:GEO,interpolate:true});
      const notify=state=>this.notifyBasemap?.(source,state,metadata.url);
      source.on("imageloadstart",()=>notify("loading"));source.on("imageloadend",()=>notify("ready"));source.on("imageloaderror",()=>notify("error"));
      this.imageLayer.setSource(source);
    }
    setSeamBasemap(metadata){
      const image=new Image();
      const source=new ol.source.ImageCanvas({projection:GEO,ratio:1,
        canvasFunction:(extent,resolution,pixelRatio,size)=>{
          const canvas=document.createElement('canvas');canvas.width=size[0];canvas.height=size[1];
          if(image.naturalWidth){
            const sx=size[0]/(extent[2]-extent[0]),sy=size[1]/(extent[3]-extent[1]);
            for(const x of [-180,180])canvas.getContext('2d').drawImage(image,(x-extent[0])*sx,(extent[3]-90)*sy,360*sx,180*sy);
          }
          return canvas;
        }});
      this.imageLayer.setSource(source);
      const notify=state=>this.notifyBasemap?.(source,state,metadata.url);
      image.onload=()=>{source.changed();notify("ready");};
      image.onerror=()=>notify("error");notify("loading");image.src=metadata.url;
    }
    setPolarBasemap(metadata,pole){
      // 在原生极区坐标下反算采样，避免全球图跨极三角重投影的半幅缺失。
      let raster=null;
      const source=new ol.source.ImageCanvas({projection:this.projection,ratio:1,
        canvasFunction:(extent,resolution,pixelRatio,size)=>{
          const output=document.createElement('canvas');output.width=size[0];output.height=size[1];
          if(raster){const scaleX=size[0]/(extent[2]-extent[0]),scaleY=size[1]/(extent[3]-extent[1]);
            output.getContext('2d').drawImage(raster,(-cap-extent[0])*scaleX,(extent[3]-cap)*scaleY,2*cap*scaleX,2*cap*scaleY);}
          return output;
        }});
      this.imageLayer.setSource(source);
      const notify=state=>this.notifyBasemap?.(source,state,metadata.url);
      const image=new Image();notify('loading');
      image.onload=()=>{
        if(this.imageLayer.getSource()!==source)return;
        try{
          const input=document.createElement('canvas');input.width=image.width;input.height=image.height;
          const context=input.getContext('2d',{willReadFrequently:true});context.drawImage(image,0,0);
          const original=context.getImageData(0,0,image.width,image.height).data;
          raster=document.createElement('canvas');const n=Math.min(2048,Math.floor(image.width/2));raster.width=n;raster.height=n;
          const target=raster.getContext('2d'),pixels=target.createImageData(n,n),sign=pole==='north'?1:-1;
          for(let row=0;row<n;row++)for(let col=0;col<n;col++){
            const x=((col+.5)/n*2-1)*cap,y=(1-(row+.5)/n*2)*cap;
            const lon=Math.atan2(x,-sign*y),lat=sign*(Math.PI/2-2*Math.atan(Math.hypot(x,y)/(2*R)));
            const sx=Math.min(image.width-1,Math.max(0,Math.floor((lon/(2*Math.PI)+.5)*image.width)));
            const sy=Math.min(image.height-1,Math.max(0,Math.floor((.5-lat/Math.PI)*image.height)));
            const a=4*(row*n+col),b=4*(sy*image.width+sx);
            pixels.data[a]=original[b];pixels.data[a+1]=original[b+1];pixels.data[a+2]=original[b+2];pixels.data[a+3]=255;
          }
          target.putImageData(pixels,0,0);source.changed();notify('ready');
        }catch(error){notify('error');}
      };
      image.onerror=()=>notify('error');image.src=metadata.url;
    }
  }

  class Editor extends MoonView {
    constructor(onChange, onPosition, onError) {
      super();
      this.onChange=onChange; this.onError=onError;
      this.gridSource=new ol.source.Vector({wrapX:false});
      this.catalogSource=new ol.source.Vector({wrapX:false});
      this.searchSource=new ol.source.Vector({wrapX:false});
      this.tileGroup=new ol.layer.Group({layers:[]});this.trekConfig=null;this.tileLoaded=0;this.tileErrors=0;
      this.gridLayer=new ol.layer.Vector({source:this.gridSource,style:new ol.style.Style({stroke:new ol.style.Stroke({color:"rgba(130,151,177,.45)",width:1})})});
      this.layer=new ol.layer.Vector({source:this.source,style:new ol.style.Style({
        fill:new ol.style.Fill({color:"rgba(68,125,246,.18)"}),stroke:new ol.style.Stroke({color:"#397af0",width:2}),
        image:new ol.style.Circle({radius:4,fill:new ol.style.Fill({color:"#fff"}),stroke:new ol.style.Stroke({color:"#397af0",width:2})})})});
      const outline=(source,color,fill,width=2)=>new ol.layer.Vector({source,style:new ol.style.Style({
        stroke:new ol.style.Stroke({color,width}),fill:new ol.style.Fill({color:fill})})});
      this.searchLayer=outline(this.searchSource,'#20c7d8','rgba(32,199,216,.08)');
      this.catalogLayer=outline(this.catalogSource,'#e1a93d','rgba(225,169,61,.06)',1.5);
      this.previewSource=new ol.source.Vector({wrapX:false});
      this.previewLayer=outline(this.previewSource,'#ff8445','rgba(255,132,69,.13)',3);
      this.map=new ol.Map({target:"map",layers:[this.imageLayer,this.tileGroup,this.gridLayer,
        this.searchLayer,this.catalogLayer,this.layer,this.previewLayer],
        view:new ol.View({projection:GEO,center:[0,0],resolution:.5,extent:[-180,-90,180,90],minResolution:.00001}),
        controls:ol.control.defaults.defaults({attribution:false,rotate:false})});
      this.map.on("pointermove", event => {
        const p=this.toGeo(event.coordinate); if(p?.every(Number.isFinite)) onPosition(p);
      });
      this.map.on("singleclick",event=>{
        if(this.mode!=="edit" || !this.region) return;
        let best=15,detail=null;
        this.parts().forEach((part,p)=>[part.vertices,...(part.holes||[])].forEach((ring,r)=>ring.forEach((point,index)=>{
          const xy=this.map.getPixelFromCoordinate(this.region.pole?point:this.fromGeo(point)),distance=Math.hypot(xy[0]-event.pixel[0],xy[1]-event.pixel[1]);
          if(distance<best){best=distance;detail={index,part:p,ring:r};}
        })));
        if(detail)document.dispatchEvent(new CustomEvent("moon-vertex",{detail}));
      });
      this.setMode("pan"); this.setView("global");
    }
    vertices() {
      const part=this.parts()[this.activePart||0];
      return part?(this.activeRing?part.holes?.[this.activeRing-1]:part.vertices)||[]:[];
    }
    setActiveRing(part,ring){this.activePart=part;this.activeRing=ring;}
    setRegion(region) {
      const changedModel=(region?.kind==="polar_rectangle")!==(this.region?.kind==="polar_rectangle");
      this.region=region ? JSON.parse(JSON.stringify(region)) : null;
      if(this.mode==="edit"&&this.editView()!==this.viewKey)this.fit();
      if(changedModel&&this.mode==="edit")this.setMode("edit");
      else this.renderRegion();
    }
    setView(key) {
      this.draw?.abortDrawing();
      this.viewKey=key;this.projection=geographic(key)?GEO:`MOON:${key}`;
      const extent=key==="seam"?[0,-90,360,90]:key==="global"?[-180,-90,180,90]:[-cap,-cap,cap,cap];
      this.map.setView(new ol.View({projection:this.projection,center:[key==="seam"?180:0,0],extent,
        resolution:(extent[2]-extent[0])/Math.max(500,this.map.getSize()?.[0]||500),minResolution:geographic(key)?.00001:.1}));
      const actualSize=this.map.getSize();
      this.map.getView().fit(extent,{size:actualSize?.[0]>0&&actualSize[1]>0?actualSize:[800,400],padding:[25,25,25,25]});
      this.renderRegion();this.renderGrid();this.setCatalog(this.products||[]);this.setSearch(this.searchProducts||[]);
      if(this.trekConfig)this.setTrek(this.trekConfig,true);
      if(this.basemapMetadata)this.setBasemap(this.basemapMetadata,true);
    }
    renderGrid() {
      this.gridSource.clear();const lines=[];
      const s=this.viewKey==="north"?60:-90,n=this.viewKey==="south"?-60:90;
      const start=this.viewKey==="seam"?0:-180;
      for(let lon=start;lon<=start+360;lon+=30) {
        const pts=[];for(let lat=s;lat<=n;lat+=1)pts.push(this.fromGeo([lon,lat])); lines.push(pts);
      }
      for(let lat=s;lat<=n;lat+=geographic(this.viewKey)?30:5) {
        const pts=[];for(let lon=start;lon<=start+360;lon+=2)pts.push(this.fromGeo([lon,lat]));lines.push(pts);
      }
      for(const points of lines) if(points.every(p=>p.every(Number.isFinite))) this.gridSource.addFeature(new ol.Feature(new ol.geom.LineString(points)));
    }
    // 拖动矩形的一个角时固定对角，编辑过程和提交时始终使用同一个投影矩形。
    polarResize(){
      let opposite=null,extent=null;
      return new ol.interaction.Pointer({
        handleDownEvent:event=>{
          if(this.viewKey!==this.region?.pole||!ol.events.condition.primaryAction(event))return false;
          const corners=boxCorners(this.region.extent);
          const index=corners.findIndex(point=>{
            const p=this.map.getPixelFromCoordinate(point);
            return Math.hypot(p[0]-event.pixel[0],p[1]-event.pixel[1])<=12;
          });
          if(index<0)return false;
          opposite=corners[(index+2)%4];extent=null;return true;
        },
        handleDragEvent:event=>{
          if(this.viewKey!==this.region?.pole)return;
          extent=ol.extent.boundingExtent([opposite,event.coordinate]);
          this.source.getFeatures()[0]?.getGeometry().setCoordinates([boxCorners(extent)]);
        },
        handleUpEvent:()=>{
          if(extent&&this.viewKey===this.region?.pole&&extent[0]<extent[2]&&extent[1]<extent[3]){
            this.onChange({...this.region,extent,source:this.region.source_coordinate_system?"edited_import":"map_edit"});
          }else this.renderRegion();
          opposite=extent=null;
          return false;
        }
      });
    }
    setMode(mode) {
      this.mode=mode;
      if(this.draw)this.map.removeInteraction(this.draw);
      if(this.modify)this.map.removeInteraction(this.modify);
      this.draw=null;this.modify=null;
      if(mode==="rectangle" || mode==="polygon") {
        this.draw=new ol.interaction.Draw({type:mode==="rectangle"?"Circle":"Polygon",maxPoints:512,
          geometryFunction:mode==="rectangle"?ol.interaction.Draw.createBox():undefined});
        this.draw.on("drawend",event=>{
          try {
            if(mode==="rectangle"&&this.projection!==GEO){
              const extent=event.feature.getGeometry().getExtent().slice();
              if(extent[0]>=extent[2]||extent[1]>=extent[3])throw new Error("请选择两个不同的对角点");
              this.onChange({kind:"polar_rectangle",pole:this.viewKey,extent,source:"map_edit"});
              return;
            }
            const vertices=event.feature.getGeometry().getCoordinates()[0].slice(0,-1);
            if(this.projection!==GEO){
              this.onChange({kind:"polar_polygon",pole:this.viewKey,parts:[{vertices,holes:[]}],source:"map_edit"});
              return;
            }
            if(mode==="rectangle" && this.projection===GEO) {
              const xs=vertices.map(p=>p[0]),ys=vertices.map(p=>p[1]);
              if(this.viewKey==="seam"&&Math.max(...xs)-Math.min(...xs)>180)throw new Error("跨缝矩形的经度跨度不能超过 180°");
              this.onChange({kind:"rectangle",bounds:{west:this.toGeo([Math.min(...xs),0])[0],east:this.toGeo([Math.max(...xs),0])[0],south:Math.min(...ys),north:Math.max(...ys)}});
            } else this.onChange({kind:"polygon",vertices:vertices.map(p=>this.toGeo(p)),source:"map_edit"});
          }catch(error){this.onError(error);}
        });
        this.map.addInteraction(this.draw);
      } else if(mode==="edit"&&this.region?.kind==="polar_rectangle"){
        this.modify=this.polarResize();
        this.map.addInteraction(this.modify);
      } else if(mode==="edit") {
        this.modify=new ol.interaction.Modify({source:this.source,deleteCondition:ol.events.condition.altKeyOnly});
        this.modify.on("modifyend",()=>{
          const feature=this.source.getFeatures()[0]; if(!feature)return;
          const geometry=feature.getGeometry(),polys=geometry.getType()==='MultiPolygon'?geometry.getCoordinates():[geometry.getCoordinates()];
          const pole=this.region?.pole;
          const read=ring=>ring.slice(0,-1).map(p=>pole?p:this.toGeo(p));
          const parts=polys.map(rings=>({vertices:read(rings[0]),holes:rings.slice(1).map(read)}));
          this.onChange({... (pole?{kind:"polar_polygon",parts,pole}:parts.length===1?{kind:'polygon',...parts[0]}:{kind:'multipolygon',parts}),source:this.region?.source_coordinate_system?"edited_import":"map_edit",
            ...(this.region?.import_provenance?{import_provenance:this.region.import_provenance}:{}),
            ...(this.region?.source_coordinate_system?{source_coordinate_system:this.region.source_coordinate_system}:{})});
        });
        this.map.addInteraction(this.modify);
      }
      if(this.source)this.renderRegion();
    }
    setCatalog(products) {
      this.products=products;this.catalogSource.clear();
      for(const product of products) {
        const footprint=product.metadata?.footprint;
        if(!product.selected||!footprint||!['Polygon','MultiPolygon'].includes(footprint.type))continue;
        const geometry=this.searchGeometry(footprint);
        if(geometry)this.catalogSource.addFeature(new ol.Feature(geometry));
      }
    }
    fitCatalog(){
      const footprints=this.products.filter(item=>item.selected&&item.metadata?.footprint).map(item=>item.metadata.footprint);
      if(!footprints.length)throw new Error("勾选的本地输入暂无可定位的足迹");
      const view=footprintView(footprints);
      if(view!==this.viewKey){
        document.getElementById("map-view").value=view;
        this.setView(view);
      }
      const extent=this.catalogSource.getExtent();
      if(ol.extent.isEmpty(extent))throw new Error("当前投影无法定位本地勾选足迹");
      this.map.updateSize();
      this.map.getView().fit(extent,{padding:[45,45,45,45],maxZoom:14});
    }
    setSearch(products){
      this.searchProducts=products;this.searchSource.clear();
      for(const product of products){
        const g=product.metadata?.footprint;if(!g)continue;
        const geometry=this.searchGeometry(g);
        if(geometry)this.searchSource.addFeature(new ol.Feature(geometry));
      }
    }
    setPreview(footprint){
      this.previewSource.clear();
      const geometry=footprint&&this.searchGeometry(footprint);
      if(geometry)this.previewSource.addFeature(new ol.Feature(geometry));
    }
    fitSearch(footprint){
      const rings=footprint.type==='Polygon'?footprint.coordinates:footprint.coordinates.flat();
      const view=footprint.pole||(rings.some(crosses)?"seam":this.viewKey==="seam"?"global":this.viewKey);
      if(view!==this.viewKey){
        document.getElementById('map-view').value=view;
        this.setView(view);
      }
      const geometry=this.searchGeometry(footprint);
      if(!geometry)throw new Error('当前投影无法定位该源足迹');
      this.map.updateSize();this.map.getView().fit(geometry.getExtent(),{padding:[50,50,50,50],maxZoom:14});
    }
    fit() {
      const view=this.editView();
      if(view!==this.viewKey){
        document.getElementById("map-view").value=view;
        this.setView(view);
      }
      this.map.updateSize(); const extent=this.source.getExtent();
      if(this.source.getFeatures().length)this.map.getView().fit(extent,{padding:[45,45,45,45],maxZoom:14});
    }
    notifyBasemap(source,state,url){
      if(this.imageLayer.getSource()===source)document.dispatchEvent(new CustomEvent("moon-basemap-state",{detail:{state,url}}));
    }
    notifyTiles(){document.dispatchEvent(new CustomEvent('moon-tile-state',{detail:{loaded:this.tileLoaded,errors:this.tileErrors}}));}
    setOpacity(value){this.imageLayer.setOpacity(value);this.tileGroup.setOpacity(value);}

  }
  // 检索没有限定区域或本地元数据没有 pole 时，也能从所有分片识别极区和跨缝足迹。
  function footprintView(footprints){
    const points=[];
    for(const g of footprints){
      if(!g||!["Polygon","MultiPolygon"].includes(g.type))throw new Error("影像缺少可用足迹");
      for(const point of g.coordinates.flat(g.type==="Polygon"?1:2))points.push(point);
    }
    return pointView(points,footprints);
  }
  function pointView(points,footprints=null){
    if(!points.length)return "global";
    const normal=ol.extent.createEmpty(),shifted=ol.extent.createEmpty();
    for(const point of points){
      ol.extent.extendCoordinate(normal,point);
      ol.extent.extendCoordinate(shifted,[seamLon(point[0]),point[1]]);
    }
    if(normal[1]>=60||normal[1]>0&&footprints?.every(g=>g.pole==="north"))return "north";
    if(normal[3]<=-60||normal[3]<0&&footprints?.every(g=>g.pole==="south"))return "south";
    const width=ol.extent.getWidth(normal);
    return width>180&&ol.extent.getWidth(shifted)<width?"seam":"global";
  }

  class PairMap extends MoonView {
    constructor(target,editor,onPosition,{measurementDetail=false}={}){
      super();
      this.measurementDetail=measurementDetail;
      // 高清图层在预览视野下可能下载新瓦片。只复用本地浏览图，地图状态不写回工作区。
      const local=editor?.basemapMetadata;
      this.background=["/basemap-cache/2k.jpg","/basemap-cache/4k.jpg"].includes(local?.url)
        ?local:{url:"/assets/moon-2025-2k.jpg",extent:[-180,-90,180,90]};
      const layer=(color,source=new ol.source.Vector({wrapX:false}),lineDash)=>new ol.layer.Vector({
        source,style:[
          new ol.style.Style({stroke:new ol.style.Stroke({color:"rgba(0,15,38,.65)",width:4.5,lineDash})}),
          new ol.style.Style({stroke:new ol.style.Stroke({color,width:2.5,lineDash}),
            fill:new ol.style.Fill({color:color+"30"})})
        ]
      });
      this.tileGroup=new ol.layer.Group({layers:[]});
      this.scenes=[layer("#00ddec"),layer("#ff963d",undefined,[9,8])];
      this.map=new ol.Map({target,view:new ol.View({projection:GEO,center:[0,0],resolution:1}),
        layers:[this.imageLayer,this.tileGroup,layer("#437dff",this.source),...this.scenes],
        controls:ol.control.defaults.defaults({attribution:false,rotate:false})});
      for(const [key,label] of [["in","放大足迹地图"],["out","缩小足迹地图"]]){
        const button=target.querySelector(".ol-zoom-"+key);
        if(button){button.title=label;button.setAttribute("aria-label",label);}
      }
      if(onPosition)this.map.on("pointermove",event=>{
        const p=this.toGeo(event.coordinate);
        if(p.every(Number.isFinite))onPosition(p);
      });
    }
    activate(key){
      if(key!==this.viewKey){
        this.viewKey=key;
        this.projection=geographic(key)?GEO:"MOON:"+key;
        const extent=key==="seam"?[0,-90,360,90]:ol.proj.get(this.projection).getExtent();
        this.map.setView(new ol.View({projection:this.projection,extent,constrainOnlyCenter:true,
          center:ol.extent.getCenter(extent),enableRotation:false,
          minResolution:this.measurementDetail?(geographic(key)?.001/(R*Math.PI/180):.001):(geographic(key)?.00001:.1)}));
        this.setBasemap(this.background,true);
      }
      for(const layer of this.scenes)layer.getSource().clear();
    }
    showPoints(points){
      this.activate(pointView(points));
      this.region=null;
      this.renderRegion();
      this.map.updateSize();
      if(points.length)this.fitPoints(points);
    }
    fitPoints(points,includeArea=false,detail=false){
      const bounds=ol.extent.createEmpty();
      for(const p of points){
        const xy=this.fromGeo(p);
        if(xy.every(Number.isFinite))ol.extent.extendCoordinate(bounds,xy);
      }
      if(includeArea)ol.extent.extend(bounds,this.source.getExtent());
      if(ol.extent.isEmpty(bounds))return;
      this.map.updateSize();
      const view=this.map.getView();
      view.cancelAnimations();
      if(detail&&this.measurementDetail){
        const [width,height]=this.map.getSize(),pad=Math.min(width,height)*.28;
        // 仅放大量测图形。正射与原片的像元尺度不变。
        view.fit(bounds,{padding:[pad,pad,pad,pad],minResolution:view.getMinResolution()});
      }else view.fit(bounds,{padding:[28,28,28,28],minResolution:geographic(this.viewKey)?.00002:.5});
    }
    show(footprints,region,area=null){
      if((!footprints?.length&&!area)||footprints.length>2)throw new Error("请选择一景或两景有足迹的影像");
      const key=area?.pole||footprintView(area?.geometry?[area.geometry]:footprints);
      this.activate(key);
      this.region=region;
      this.renderRegion();
      footprints.forEach((g,i)=>{
        const geometry=this.searchGeometry(g);
        if(!geometry)throw new Error("无法投影该影像足迹");
        this.scenes[i].getSource().addFeature(new ol.Feature(geometry));
      });
      this.fit(area?"region":"all");
      return {global:"全球经纬",seam:"跨 ±180°",south:"月球南极",north:"月球北极"}[key];
    }
    fit(which="all"){
      const bounds=ol.extent.createEmpty();
      if(which==="region")ol.extent.extend(bounds,this.source.getExtent());
      else this.scenes.forEach((layer,i)=>{
        if(which==="all"||which===i)ol.extent.extend(bounds,layer.getSource().getExtent());
      });
      if(!bounds.every(Number.isFinite)||ol.extent.isEmpty(bounds))throw new Error("当前投影下没有可定位的范围");
      this.map.updateSize();
      const view=this.map.getView();
      view.cancelAnimations();
      view.fit(bounds,{padding:[24,24,24,24]});
    }
    fitCells(grid,[x,y,w,h]){
      // Same registered LAEA transform as the coverage image. Use the full
      // cell edges, including a single-pixel gap or a window over the pole.
      const [left,bottom,right,top]=grid.extent;
      const dx=(right-left)/grid.width,dy=(top-bottom)/grid.height;
      const bounds=[left+x*dx,top-(y+h)*dy,left+(x+w)*dx,top-y*dy];
      const projection=ol.proj.get("MOON:LAEA:"+grid.key+":"+this.viewKey);
      const projected=ol.proj.transformExtent(bounds,projection,this.projection,24);
      if(!projected.every(Number.isFinite)||ol.extent.isEmpty(projected))return this.fit("region");
      this.map.updateSize();
      const view=this.map.getView();
      view.cancelAnimations();
      view.fit(projected,{padding:[28,28,28,28]});
    }
    overlay(grid,url,opacity=1,underMasks=false){
      // 保留等面积网格原始边界。与服务器使用完全相同的月球半径，按当前地图投影重投影。
      const code="MOON:LAEA:"+grid.key+":"+this.viewKey;
      let projection=ol.proj.get(code);
      if(!projection){
        projection=new ol.proj.Projection({code,units:"m",metersPerUnit:1,extent:grid.extent,
          getPointResolution:resolution=>resolution});
        ol.proj.addProjection(projection);
        const transformer=proj4(grid.proj+" +datum=none",this.projection);
        const seam=this.viewKey==="seam";
        ol.proj.addCoordinateTransforms(projection,this.projection,
          p=>{const q=transformer.forward(p);return seam?[seamLon(q[0]),q[1]]:q;},
          p=>transformer.inverse(seam&&p[0]>180?[p[0]-360,p[1]]:p));
      }
      const source=new ol.source.ImageStatic({url,projection,imageExtent:grid.extent,interpolate:false});
      const entry=new ol.layer.Image({source,opacity});
      const stack=this.map.getLayers();
      stack.insertAt(underMasks?stack.getArray().indexOf(this.tileGroup)+1:stack.getLength()-3,entry);
      return entry;
    }
    notifyTiles(){this.onTiles?.(this.tileLoaded,this.tileErrors);}
    dispose(){
      this.setTrek(null,false);
      this.imageLayer.setSource(null);
      this.map.dispose();
    }
  }
  return {Editor,PairMap,GEO,R};
})();
