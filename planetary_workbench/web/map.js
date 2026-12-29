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
  // 与 polar_rectangle.lonlat 和 production_grid.polar_projection 相同。极点经度以 0 表示。
  function polarDegrees([x,y],pole){
    const sign=pole==="north"?1:-1;
    return [x||y?Math.atan2(x,-sign*y)*180/Math.PI:0,
      sign*(90-360/Math.PI*Math.atan(Math.hypot(x,y)/(2*R)))];
  }
  function polarMetres([lon,lat],pole){
    const sign=pole==="north"?1:-1;
    if(!Number.isFinite(lon)||Math.abs(lon)>180)throw Error("经度须在 −180° 到 180° 之间");
    if(!Number.isFinite(lat)||sign*lat<=0||sign*lat>90)
      throw Error(sign>0?"北极投影的纬度须大于 0° 且不超过 90°":"南极投影的纬度须小于 0° 且不低于 −90°");
    const r=2*R*Math.tan((90-sign*lat)*Math.PI/360),a=lon*Math.PI/180;
    return [lon%180===0?0:r*Math.sin(a),Math.abs(lon)===90?0:-sign*r*Math.cos(a)];
  }
  const geographic=view=>view==="global"||view==="seam";
  function wideCap(region){
    if(region?.kind!=="rectangle")return false;
    const b=region.bounds;
    return (b.south>=60||b.north<=-60)&&b.east-b.west+(b.east<b.west?360:0)>180;
  }
  const seamLon=lon=>lon<0?lon+360:lon;
  const crosses=ring=>ring.some((p,i)=>Math.abs(p[0]-ring[(i+1)%ring.length][0])>180);
  function outlines(rings,view){
    if(view==="global")return new ol.geom.MultiLineString(rings.flatMap(splitOutline));
    const lines=rings.flatMap(ring=>splitOutline(ring.map(([lon,lat])=>[seamLon(lon)-180,lat])));
    return new ol.geom.MultiLineString(lines.map(line=>line.map(([x,y])=>[x+180,y])));
  }

  // 主图与独立预览使用同一套月球等面积网格和变换。两种经纬视图的经度约定不同。
  function coverageProjection(grid,viewKey,target){
    const code="MOON:LAEA:"+grid.key+":"+viewKey;
    let projection=ol.proj.get(code);
    if(!projection){
      projection=new ol.proj.Projection({code,units:"m",metersPerUnit:1,extent:grid.extent,
        getPointResolution:resolution=>resolution});
      const transformer=proj4(grid.proj+" +datum=none",target);
      const seam=viewKey==="seam";
      ol.proj.addProjection(projection);
      ol.proj.addCoordinateTransforms(projection,target,
        p=>{const q=transformer.forward(p);return seam?[seamLon(q[0]),q[1]]:q;},
        p=>transformer.inverse(seam&&p[0]>180?[p[0]-360,p[1]]:p));
    }
    return projection;
  }

  // 限制重投影的目标范围。直接对整个视口三角化可能把小片掩膜拉向对极。
  function analysisBoundary(grid){
    const transform=proj4(grid.proj+" +datum=none",GEO);
    const corners=boxCorners(grid.extent),points=[];
    for(let i=1;i<corners.length;i++){
      const [x,y]=corners[i-1],[u,v]=corners[i];
      for(let j=0;j<64;j++)points.push(transform.forward([x+(u-x)*j/64,y+(v-y)*j/64]));
    }
    if(points.some(p=>!p.every(Number.isFinite)))throw Error("分析网格无法定位，请核对检索区域");
    const pole=[90,-90].find(lat=>ol.extent.containsCoordinate(grid.extent,transform.inverse([0,lat])));
    return {points,pole,view:pole?(pole>0?"north":"south"):pointView(points)};
  }

  // 沿分析网格的米制边界加密后投影。只绘制核心分区，外扩读取窗口不参与选取。
  function partitionGrid(grid,tiles){
    const {view}=analysisBoundary(grid);
    const transform=proj4(grid.proj+" +datum=none",geographic(view)?GEO:"MOON:"+view);
    const features=tiles.map(tile=>{
      const corners=boxCorners(tile.extent),ring=[];
      for(let i=1;i<corners.length;i++){
        const [x,y]=corners[i-1],[u,v]=corners[i];
        const n=Math.max(2,Math.min(64,Math.ceil(Math.hypot(u-x,v-y)/10000)));
        for(let j=0;j<n;j++){
          const p=transform.forward([x+(u-x)*j/n,y+(v-y)*j/n]);
          if(!p.every(Number.isFinite))throw Error("分区无法定位，请核对研究区");
          ring.push(view==="seam"?[seamLon(p[0]),p[1]]:p);
        }
      }
      const feature=new ol.Feature(new ol.geom.Polygon([[...ring,ring[0]]]));
      feature.setId(tile.id);
      return feature;
    });
    return {view,features};
  }

  function analysisClips({points,pole},editor){
    const key=editor.viewKey;
    if(!geographic(key)){
      const sign=key==="north"?1:-1;
      if(sign*pole<0||points.every(p=>sign*p[1]<0))return [];
    }
    const ring=points.map(p=>editor.fromGeo(p));
    const rect=ol.extent.boundingExtent(ring);
    // 仅裁剪渲染请求，留出曲边余量，影像本身始终定位到原始像元边界。
    const dx=ol.extent.getWidth(rect)*.005,dy=ol.extent.getHeight(rect)*.005;
    const padded=[rect[0]-dx,rect[1]-dy,rect[2]+dx,rect[3]+dy];
    if(!geographic(key)){
      const clip=ol.extent.getIntersection(padded,[-cap,-cap,cap,cap]);
      return ol.extent.isEmpty(clip)?[]:[clip];
    }
    const left=key==="seam"?0:-180,world=[left,-90,left+360,90];
    if(pole){
      padded[0]=left;padded[2]=left+360;
      padded[pole>0?3:1]=pole;
    }else if(crosses(ring)){
      // 跨当前视图边界时分别裁剪，不把两侧连成穿越整张地图的一条带。
      const shifted=ring.map(([x,y])=>[x<left+180?x+360:x,y]);
      if(!crosses(shifted)){
        const wrapped=ol.extent.boundingExtent(shifted);
        const margin=ol.extent.getWidth(wrapped)*.005;
        return [[left,padded[1],wrapped[2]-360+margin,padded[3]],
          [wrapped[0]-margin,padded[1],left+360,padded[3]]].map(b=>ol.extent.getIntersection(b,world));
      }
    }
    return [ol.extent.getIntersection(padded,world)];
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
      if(wideCap(this.region))return b.north<0?"south":"north";
      if(b?b.west>b.east:parts.some(part=>[part.vertices,...(part.holes||[])].some(crosses)))return "seam";
      if(parts.length>1){
        const xs=parts.flatMap(p=>p.vertices.map(v=>v[0])),shifted=xs.map(seamLon);
        if(Math.max(...xs)-Math.min(...xs)>180&&Math.max(...shifted)-Math.min(...shifted)<=180)return "seam";
      }
      // 手动切到另一极再定位时，目标可能完全落在当前投影可见范围之外。
      if(!geographic(this.viewKey)){
        const sign=this.viewKey==="north"?1:-1;
        if(parts.some(p=>p.vertices.some(([,lat])=>lat*sign<60)))return "global";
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
      // 全经度高纬区只有纬圈边界。沿 ±180° 回画两条径向线会盖住跨缝足迹。
      const b=this.region.bounds;
      if(this.mode!=="edit"&&this.region.kind==="rectangle"&&b.west===-180&&b.east===180&&
          ((this.viewKey==="south"&&b.north<=-60)||(this.viewKey==="north"&&b.south>=60))){
        const latitudes=this.viewKey==="south"?[b.north,b.south]:[b.south,b.north];
        const circles=latitudes.filter(lat=>Math.abs(lat)<90).map(lat=>{
          const ring=Array.from({length:360},(_,i)=>this.fromGeo([i-180,lat]));
          return [...ring,ring[0]];
        });
        if(circles.length)this.source.addFeature(new ol.Feature(new ol.geom.Polygon(circles)));
        return;
      }
      const span=b&&b.east-b.west+(b.east<b.west?360:0);
      if(this.mode!=="edit"&&wideCap(this.region)){
        // 宽扇区两端可能都在同一半球，经度逐点取模会误画成互补的窄扇区。
        if(geographic(this.viewKey)){
          const left=this.viewKey==="seam"?0:-180;
          for(const offset of [-360,0,360]){
            const x0=Math.max(left,b.west+offset),x1=Math.min(left+360,b.west+span+offset);
            if(x0<x1)this.source.addFeature(new ol.Feature(new ol.geom.Polygon([boxCorners([x0,b.south,x1,b.north])])));
          }
        }else if((this.viewKey==="south")===(b.north<0)){
          const n=Math.ceil(span);
          const arc=lat=>Math.abs(lat)===90?[[0,0]]:Array.from({length:n+1},(_,i)=>{
            const lon=b.west+span*i/n;
            return this.fromGeo([lon>180?lon-360:lon,lat]);
          });
          const ring=[...arc(b.south),...arc(b.north).reverse()];
          this.source.addFeature(new ol.Feature(new ol.geom.Polygon([[...ring,ring[0]]])));
        }
        return;
      }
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

  // 大批量足迹只保留当前投影的轮廓和包围盒。经纬视图展开连续经度，
  // 在接缝两侧分开画。包极环的闭合边只参与填充，不能当成影像边界。
  function projectFootprints(products,view){
    const geographicView=geographic(view),left=view==="seam"?0:-180;
    const world=geographicView?[left,-90,left+360,90]:[-cap,-cap,cap,cap];
    const extent=ol.extent.createEmpty(),shapes=[];
    for(const item of products){
      const g=item.metadata?.footprint;
      if(!g||!geographicView&&g.pole&&g.pole!==view)continue;
      const polygons=g.type==="Polygon"?[g.coordinates]:g.coordinates;
      const bounds=ol.extent.createEmpty(),rings=[];
      for(const polygon of polygons)for(const raw of polygon){
        const points=g.pole?polarRing(raw,g.pole):raw;
        const coords=new Float64Array(points.length*2+4);
        let lo=Infinity,hi=-Infinity,bottom=Infinity,top=-Infinity,n=0;
        for(const [lon,lat] of points){
          let x=lon,y=lat;
          if(geographicView){
            if(n)x+=360*Math.round((coords[n-2]-x)/360);
          }else{
            const sign=view==="north"?1:-1,angle=lon*Math.PI/180;
            const r=2*R*Math.tan((90-sign*lat)*Math.PI/360);
            x=r*Math.sin(angle);y=-sign*r*Math.cos(angle);
          }
          coords[n++]=x;coords[n++]=y;
          lo=Math.min(lo,x);hi=Math.max(hi,x);bottom=Math.min(bottom,y);top=Math.max(top,y);
        }
        const end=n;
        if(geographicView&&Math.abs(coords[n-2]-coords[0])>180){
          const pole=g.pole==="north"||!g.pole&&coords[1]>0?90:-90;
          coords[n]=coords[n-2];coords[n+1]=pole;
          coords[n+2]=coords[0];coords[n+3]=pole;n+=4;
          bottom=Math.min(bottom,pole);top=Math.max(top,pole);
        }
        const first=geographicView?Math.ceil((left-hi)/360):0;
        const last=geographicView?Math.floor((left+360-lo)/360):0;
        for(let k=first;k<=last;k++){
          const offset=360*k;
          const clip=ol.extent.getIntersection([lo+offset,bottom,hi+offset,top],world);
          if(clip[0]>=clip[2]||clip[1]>=clip[3])continue;
          ol.extent.extend(bounds,clip);
          rings.push({coords,end,n,offset,clip});
        }
      }
      if(rings.length){
        ol.extent.extend(extent,bounds);
        shapes.push({bounds,rings,estimated:!!item.metadata.footprint_estimated});
      }
    }
    return {extent,shapes,world};
  }

  // 扫描线内部用奇偶规则保留孔洞，另合入实际穿过像素的窄边，避免远景漏掉细长条带。
  // 先按景合并每行区间，再差分累计，避免同景多部分、接缝或多条边重复计数。
  function footprintCounts(shapes,extent,width,height){
    const sx=width/ol.extent.getWidth(extent),sy=height/ol.extent.getHeight(extent);
    const stride=width+1,delta=new Int32Array(stride*height);
    const rows=Array.from({length:height},()=>({hits:[],spans:[]}));
    const dirty=[],ascending=(a,b)=>a-b;
    function span(row,a,b){
      const x=Math.max(0,Math.floor(Math.min(a,b))),right=Math.min(width,Math.ceil(Math.max(a,b)));
      if(x<right)row.spans.push(x*stride+right);
    }
    for(const shape of shapes){
      for(const {clip,coords,end,n,offset} of shape.rings){
        if(!ol.extent.intersects(clip,extent))continue;
        const origin=extent[0]-offset;
        for(let i=0,j=n-2;i<n;j=i,i+=2){
          let ax=(coords[j]-origin)*sx,ay=(extent[3]-coords[j+1])*sy;
          let bx=(coords[i]-origin)*sx,by=(extent[3]-coords[i+1])*sy;
          if(ay>by){[ay,by]=[by,ay];[ax,bx]=[bx,ax];}
          if(ay===by){
            if(i<end&&j<end&&ay>=0&&ay<height&&!Number.isInteger(ay)){
              const y=Math.floor(ay),row=rows[y];
              if(!row.used){row.used=true;dirty.push(y);}
              span(row,ax,bx);
            }
            continue;
          }
          const slope=(bx-ax)/(by-ay),stop=Math.min(height,Math.ceil(by));
          for(let y=Math.max(0,Math.floor(ay));y<stop;y++){
            const row=rows[y];
            if(!row.used){row.used=true;dirty.push(y);}
            if(y+.5>=ay&&y+.5<by)row.hits.push(ax+(y+.5-ay)*slope);
            if(i<end&&j<end)span(row,ax+Math.max(0,y-ay)*slope,ax+Math.min(by-ay,y+1-ay)*slope);
          }
        }
      }
      for(const y of dirty){
        const row=rows[y],{hits,spans}=row;
        hits.sort(ascending);
        for(let i=1;i<hits.length;i+=2)span(row,hits[i-1],hits[i]);
        spans.sort(ascending);
        let last=0;
        for(const pair of spans){
          const x=Math.max(last,Math.floor(pair/stride)),right=pair%stride;
          if(right<=x)continue;
          delta[y*stride+x]++;delta[y*stride+right]--;last=right;
        }
        spans.length=hits.length=0;row.used=false;
      }
      dirty.length=0;
    }
    for(let y=0;y<height;y++)for(let i=y*stride+1;i<y*stride+width;i++)delta[i]+=delta[i-1];
    return delta;
  }

  const densityStops=[[1,"#1ce0e5"],[2,"#468cff"],[5,"#aa82ff"],[10,"#ffda50"],[50,"#ff8046"],[200,"#f34274"]];
  const estimateColor="#ffe070",estimateDash=[6,4];
  const estimateStyle=new ol.style.Style({stroke:new ol.style.Stroke({color:estimateColor,width:2,lineDash:estimateDash})});
  const densityColors=densityStops.map(([,hex])=>hex.slice(1).match(/../g).map(channel=>parseInt(channel,16)));
  function footprintCanvas(data,extent,size,detail){
    const canvas=document.createElement("canvas");
    const scale=detail?1:Math.min(1,Math.sqrt(1600000/(size[0]*size[1])));
    canvas.width=Math.max(1,Math.round(size[0]*scale));canvas.height=Math.max(1,Math.round(size[1]*scale));
    const context=canvas.getContext("2d"),{width,height}=canvas;
    const sx=width/ol.extent.getWidth(extent),sy=height/ol.extent.getHeight(extent);
    const visible=data.shapes.filter(s=>ol.extent.intersects(s.bounds,extent));
    const [x0,y0,x1,y1]=data.world;
    context.beginPath();
    context.rect((x0-extent[0])*sx,(extent[3]-y1)*sy,(x1-x0)*sx,(y1-y0)*sy);
    context.clip();
    if(detail){
      context.lineWidth=1.25;
      for(const estimated of [false,true]){
        if(estimated&&!visible.some(shape=>shape.estimated))break;
        context.strokeStyle=estimated?estimateColor:"#20d6e9";
        if(estimated)context.setLineDash(estimateDash);
        context.beginPath();
        for(const shape of visible){
          if(shape.estimated!==estimated)continue;
          for(const {coords,end,offset,clip} of shape.rings){
            if(!ol.extent.intersects(clip,extent))continue;
            const origin=extent[0]-offset;
            context.moveTo((coords[0]-origin)*sx,(extent[3]-coords[1])*sy);
            for(let i=2;i<end;i+=2)context.lineTo((coords[i]-origin)*sx,(extent[3]-coords[i+1])*sy);
          }
        }
        context.stroke();
      }
    }else if(visible.length){
      const counts=footprintCounts(visible,extent,width,height);
      const image=context.createImageData(width,height);
      // putImageData 不受 clip 限制，显式限制经纬视图的两端。
      const start=Math.max(0,Math.round((x0-extent[0])*sx)),stop=Math.min(width,Math.round((x1-extent[0])*sx));
      for(let y=0;y<height;y++)for(let x=start;x<stop;x++){
        const count=counts[y*(width+1)+x];
        if(!count)continue;
        let level=0;
        while(level+1<densityStops.length&&count>=densityStops[level+1][0])level++;
        const pixel=(y*width+x)*4;
        image.data.set(densityColors[level],pixel);
        image.data[pixel+3]=154+level*12;
      }
      context.putImageData(image,0,0);
    }
    if(scale===1)return canvas;
    // ImageCanvas 按视口像素尺寸定位，抽稀计数后恢复原尺寸。
    const full=document.createElement("canvas");
    full.width=size[0];full.height=size[1];
    const ctx=full.getContext("2d");
    ctx.imageSmoothingEnabled=false;ctx.drawImage(canvas,0,0,full.width,full.height);
    return full;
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
      this.searchImage=new ol.layer.Image();
      this.searchLayer=new ol.layer.Group({layers:[this.searchImage,
        outline(this.searchSource,'#20c7d8','rgba(32,199,216,.08)')]});
      this.catalogLayer=outline(this.catalogSource,'#e1a93d','rgba(225,169,61,.06)',1.5);
      this.previewSource=new ol.source.Vector({wrapX:false});
      this.previewLayer=outline(this.previewSource,'#ff8445','rgba(255,132,69,.13)',3);
      this.analysisGroup=new ol.layer.Group({layers:[]});
      this.map=new ol.Map({target:"map",layers:[this.imageLayer,this.tileGroup,this.analysisGroup,this.gridLayer,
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
      this.onGlobeUpdate?.();
    }
    // Use the source coordinates, including features outside the current 2D projection.
    globeLayers(){
      const outlines=[],markers=[];
      const region=this.layer.getVisible()?this.region:null;
      const bounds=region?.kind==="rectangle"?region.bounds:null;
      if(region&&!bounds){
        if(region.pole){
          const lines=polarGeometry(region,"global").getCoordinates();
          outlines.push({geometry:{type:"MultiLineString",coordinates:lines},color:"#397af0"});
        }else{
          const rings=this.parts().flatMap(p=>[p.vertices,...(p.holes||[])]).filter(r=>r.length)
            .map(r=>[...r,r[0]]);
          outlines.push({geometry:{type:"MultiLineString",coordinates:rings},color:"#397af0"});
        }
      }
      const add=(g,color)=>{
        if(!g||!["Polygon","MultiPolygon"].includes(g.type))return;
        const polygons=g.type==="Polygon"?[g.coordinates]:g.coordinates;
        const coordinates=g.pole?polygons.map(p=>p.map(ring=>polarRing(ring,g.pole))):polygons;
        outlines.push({geometry:{type:"MultiPolygon",coordinates},color});
      };
      if(this.catalogLayer.getVisible()){
        for(const item of this.products||[])if(item.selected)add(item.metadata?.footprint,"#e1a93d");
      }
      if(this.searchLayer.getVisible()){
        for(const item of this.searchProducts||[])add(item.metadata?.footprint,"#20c7d8");
        for(const {scene,xy} of this.searchCenters||[]){
          markers.push({id:scene||String(markers.length),xy,label:this.searchCenters.length<=4?scene:""});
        }
      }
      if(this.previewLayer.getVisible())add(this.previewFootprint,"#ff8445");
      return {bounds,outlines,markers};
    }
    setView(key) {
      this.draw?.abortDrawing();
      this.viewKey=key;this.projection=geographic(key)?GEO:`MOON:${key}`;
      const extent=key==="seam"?[0,-90,360,90]:key==="global"?[-180,-90,180,90]:[-cap,-cap,cap,cap];
      this.map.setView(new ol.View({projection:this.projection,center:[key==="seam"?180:0,0],extent,
        resolution:(extent[2]-extent[0])/Math.max(500,this.map.getSize()?.[0]||500),minResolution:geographic(key)?.00001:.1}));
      const actualSize=this.map.getSize();
      this.map.getView().fit(extent,{size:actualSize?.[0]>0&&actualSize[1]>0?actualSize:[800,400],padding:[25,25,25,25]});
      this.renderRegion();this.renderGrid();this.setCatalog(this.products||[]);this.setSearch(this.searchProducts||[],this.searchCenters);
      if(this.analysis)this.renderAnalysis();
      if(this.previewFootprint)this.setPreview(this.previewFootprint);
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
    // 地图留白也能收到点击。先校验原始点，避免用光标读数的截断值提交区域。
    checkPoint([x,y]){
      if(!Number.isFinite(x)||!Number.isFinite(y))throw Error("请在地图范围内绘制");
      if(geographic(this.viewKey)){
        const left=this.viewKey==="seam"?0:-180;
        if(x<left||x>left+360||Math.abs(y)>90)throw Error("点位超出经纬网范围，请在地图内绘制");
      }else if(Math.hypot(x,y)>=2*R)throw Error("点位超出当前半球，请在极区内绘制");
    }
    // 拖动矩形的一个角时固定对角，编辑过程和提交时始终使用同一个投影矩形。
    polarResize(){
      let opposite=null,extent=null,feature=null;
      return new ol.interaction.Pointer({
        handleDownEvent:event=>{
          if(this.viewKey!==this.region?.pole||!ol.events.condition.primaryAction(event))return false;
          const corners=boxCorners(this.region.extent);
          const index=corners.findIndex(point=>{
            const p=this.map.getPixelFromCoordinate(point);
            return Math.hypot(p[0]-event.pixel[0],p[1]-event.pixel[1])<=12;
          });
          if(index<0)return false;
          feature=this.source.getFeatures()[0];
          opposite=corners[(index+2)%4];extent=null;return !!feature;
        },
        handleDragEvent:event=>{
          if(feature!==this.source.getFeatures()[0]||this.viewKey!==this.region?.pole)return;
          extent=ol.extent.boundingExtent([opposite,event.coordinate]);
          feature.getGeometry().setCoordinates([boxCorners(extent)]);
        },
        handleUpEvent:()=>{
          if(feature!==this.source.getFeatures()[0])return false;
          if(extent&&this.viewKey===this.region?.pole&&extent[0]<extent[2]&&extent[1]<extent[3]){
            try{
              boxCorners(extent).forEach(p=>this.checkPoint(p));
              this.onChange({...this.region,extent,source:this.region.source_coordinate_system?"edited_import":"map_edit"});
            }catch(error){this.renderRegion();this.onError(error);}
          }else this.renderRegion();
          feature=opposite=extent=null;
          return false;
        }
      });
    }
    setMode(mode) {
      if(this.draw){this.draw.abortDrawing();this.map.removeInteraction(this.draw);}
      this.mode=mode;
      if(this.modify)this.map.removeInteraction(this.modify);
      this.draw=null;this.modify=null;
      if(mode==="rectangle" || mode==="polygon") {
        this.draw=new ol.interaction.Draw({type:mode==="rectangle"?"Circle":"Polygon",maxPoints:512,
          geometryFunction:mode==="rectangle"?ol.interaction.Draw.createBox():undefined});
        const draw=this.draw;
        const sketch=active=>{
          if(this.sketching===active)return;
          this.sketching=active;
          this.onSketch?.();
        };
        draw.on("drawstart",()=>{if(this.draw===draw)sketch(true);});
        draw.on("drawabort",()=>{if(this.draw===draw)sketch(false);});
        draw.on("drawend",event=>{
          if(this.draw!==draw)return;
          sketch(false);
          try {
            const geometry=event.feature.getGeometry(),vertices=geometry.getCoordinates()[0].slice(0,-1);
            vertices.forEach(p=>this.checkPoint(p));
            if(mode==="rectangle"){
              const extent=geometry.getExtent().slice();
              if(extent[0]>=extent[2]||extent[1]>=extent[3])throw new Error("请选择两个不同的对角点");
              if(this.projection!==GEO)this.onChange({kind:"polar_rectangle",pole:this.viewKey,extent,source:"map_edit"});
              else{
                const [x0,south,x1,north]=extent;
                if(this.viewKey==="seam"&&x1-x0>180&&!(south>=60||north<=-60))throw new Error("非极区跨缝矩形的经度跨度不能超过 180°");
                const [west,east]=x1-x0===360?[-180,180]:[this.toGeo([x0,0])[0],this.toGeo([x1,0])[0]];
                this.onChange({kind:"rectangle",bounds:{west,east,south,north}});
              }
              return;
            }
            if(this.projection!==GEO){
              this.onChange({kind:"polar_polygon",pole:this.viewKey,parts:[{vertices,holes:[]}],source:"map_edit"});
              return;
            }
            this.onChange({kind:"polygon",vertices:vertices.map(p=>this.toGeo(p)),source:"map_edit"});
          }catch(error){this.onError(error);}
        });
        this.map.addInteraction(this.draw);
      } else if(mode==="edit"&&this.region?.kind==="polar_rectangle"){
        this.modify=this.polarResize();
        this.map.addInteraction(this.modify);
      } else if(mode==="edit") {
        this.modify=new ol.interaction.Modify({source:this.source,deleteCondition:ol.events.condition.altKeyOnly});
        const modify=this.modify;
        modify.on("modifyend",event=>{
          // 拖动期间撤销或切换任务后，迟到的抬手事件不属于重绘的区域。
          const feature=this.source.getFeatures()[0];
          if(this.modify!==modify||!feature||event.features&&!event.features.getArray().includes(feature))return;
          const geometry=feature.getGeometry(),polys=geometry.getType()==='MultiPolygon'?geometry.getCoordinates():[geometry.getCoordinates()];
          const pole=this.region?.pole;
          try{for(const rings of polys)for(const ring of rings)for(const p of ring)this.checkPoint(p);}
          catch(error){this.renderRegion();this.onError(error);return;}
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
      this.onGlobeUpdate?.();
      for(const product of products) {
        const footprint=product.metadata?.footprint;
        if(!product.selected||!footprint||!['Polygon','MultiPolygon'].includes(footprint.type))continue;
        const geometry=this.searchGeometry(footprint);
        if(geometry)this.catalogSource.addFeature(new ol.Feature(geometry));
      }
    }
    fitCatalog(){
      this.fitFootprints(this.products.filter(item=>item.selected),this.catalogSource,"本地输入");
    }
    fitChecked(){
      if(!this.searchProducts?.length&&this.searchCenters?.length)return this.fitCenters();
      this.fitFootprints(this.searchProducts,this.searchSource,"在线影像");
    }
    fitCenters(){
      if(!this.searchCenters?.length)throw new Error("暂无可定位的目录中心");
      const view=pointView(this.searchCenters.map(c=>c.xy));
      if(view!==this.viewKey){
        document.getElementById("map-view").value=view;
        this.setView(view);
      }
      if(ol.extent.isEmpty(this.searchCenterExtent))throw new Error("当前投影无法定位目录中心");
      this.map.updateSize();
      this.map.getView().fit(this.searchCenterExtent,{padding:[45,45,45,45],maxZoom:14});
    }
    fitFootprints(items,source,label){
      const footprints=(items||[]).map(item=>item.metadata?.footprint).filter(Boolean);
      if(!footprints.length)throw new Error("勾选的"+label+"暂无可定位的足迹");
      const view=footprintView(footprints);
      if(view!==this.viewKey){
        document.getElementById("map-view").value=view;
        this.setView(view);
      }
      const extent=source===this.searchSource?(this.searchDistribution?.extent??this.searchOutlineExtent):source.getExtent();
      if(ol.extent.isEmpty(extent))throw new Error("当前投影无法定位勾选足迹");
      this.map.updateSize();
      this.map.getView().fit(extent,{padding:[45,45,45,45],maxZoom:14});
    }
    setSearch(products,centers=[]){
      this.searchProducts=products;this.searchSource.clear();
      this.searchCenters=centers;
      this.onGlobeUpdate?.();
      this.searchCenterExtent=ol.extent.createEmpty();
      this.searchOutlineExtent=ol.extent.createEmpty();
      const markerFor=(geometry,scene)=>{
        const marker=new ol.Feature(geometry);
        marker.setStyle(new ol.style.Style({zIndex:3,
          image:new ol.style.Circle({radius:6,fill:new ol.style.Fill({color:"#ffbe48"}),
            stroke:new ol.style.Stroke({color:"#231703",width:2})}),
          text:scene?new ol.style.Text({text:scene,offsetY:-16,
            fill:new ol.style.Fill({color:"#fff"}),stroke:new ol.style.Stroke({color:"#161310",width:3})}):undefined}));
        this.searchSource.addFeature(marker);
      };
      const points=[];
      for(const {scene,xy} of centers){
        const point=this.fromGeo(xy);
        if(!point.every(Number.isFinite))continue;
        ol.extent.extendCoordinate(this.searchCenterExtent,point);
        if(centers.length<=4)markerFor(new ol.geom.Point(point),scene);
        else points.push(point);
      }
      if(points.length)markerFor(new ol.geom.MultiPoint(points));
      this.estimatedCount=products.reduce((n,item)=>n+(item.metadata?.footprint_estimated?1:0),0);
      const old=this.searchImage.getSource();
      this.searchImage.setSource(null);
      old?.dispose();
      this.searchDistribution=null;
      if(products.length>200){
        const data=this.searchDistribution=projectFootprints(products,this.viewKey);
        if(!data.shapes.length)return;
        const source=new ol.source.ImageCanvas({projection:this.projection,ratio:1,interpolate:false,
          canvasFunction:(extent,resolution,pixelRatio,size)=>{
            // 全域显示分布，放大至覆盖范围的局部时改为当前视口内的逐景轮廓。
            const detail=ol.extent.getWidth(extent)<ol.extent.getWidth(data.extent)*.36||
              ol.extent.getHeight(extent)<ol.extent.getHeight(data.extent)*.36;
            if(data.detail!==detail){
              data.detail=detail;
              this.onSearchDisplay?.();
            }
            return footprintCanvas(data,extent,size,detail);
          }});
        this.searchImage.setSource(source);
        return;
      }
      for(const product of products){
        const g=product.metadata?.footprint;if(!g)continue;
        const geometry=this.searchGeometry(g);
        if(!geometry)continue;
        ol.extent.extend(this.searchOutlineExtent,geometry.getExtent());
        const feature=new ol.Feature(geometry);
        if(product.metadata.footprint_estimated)feature.setStyle(estimateStyle);
        this.searchSource.addFeature(feature);
      }
    }
    setPreview(footprint){
      this.previewFootprint=footprint;
      this.onGlobeUpdate?.();
      this.previewSource.clear();
      const geometry=footprint&&this.searchGeometry(footprint);
      if(geometry)this.previewSource.addFeature(new ol.Feature(geometry));
    }
    clearAnalysisLayers(){
      const stack=this.analysisGroup.getLayers();
      while(stack.getLength()){
        const layer=stack.pop();
        layer.getSource().dispose();
        layer.dispose();
      }
    }
    setAnalysis(grid,layers={}){
      this.clearAnalysisLayers();
      this.analysisGroup.setVisible(false);
      for(const url of this.analysis?.urls.values()||[])URL.revokeObjectURL(url);
      this.analysis=null;
      if(!grid)return;
      const urls=new Map();
      try{
        for(const [key,png] of Object.entries(layers)){
          if(!png)continue;
          const bytes=Uint8Array.from(atob(png),c=>c.charCodeAt(0));
          urls.set(key,URL.createObjectURL(new Blob([bytes],{type:"image/png"})));
        }
        this.analysis={grid,urls,boundary:analysisBoundary(grid),visible:new Set(urls.keys())};
        this.analysisGroup.setOpacity(1);
        this.renderAnalysis();
      }catch(error){
        this.clearAnalysisLayers();
        for(const url of urls.values())URL.revokeObjectURL(url);
        this.analysis=null;
        throw error;
      }
    }
    renderAnalysis(){
      this.clearAnalysisLayers();
      const {grid,urls,boundary,visible}=this.analysis;
      const clips=analysisClips(boundary,this);
      this.analysisGroup.setVisible(!!clips.length);
      if(!clips.length)return;
      const projection=coverageProjection(grid,this.viewKey,this.projection);
      const stack=this.analysisGroup.getLayers();
      for(const [key,url] of urls){
        for(const extent of clips){
          const source=new ol.source.ImageStatic({url,projection,imageExtent:grid.extent,interpolate:false});
          const layer=new ol.layer.Image({source,extent,visible:visible.has(key),properties:{analysisKey:key}});
          stack.insertAt(key==="preview"?0:stack.getLength(),layer);
        }
      }
    }
    setAnalysisStyle(visibleKeys,opacity){
      if(!this.analysis)return;
      const visible=this.analysis.visible=new Set(visibleKeys);
      this.analysisGroup.getLayers().forEach(layer=>layer.setVisible(visible.has(layer.get("analysisKey"))));
      if(Number.isFinite(opacity))this.analysisGroup.setOpacity(Math.max(0,Math.min(1,opacity)));
    }
    fitAnalysis(){
      if(!this.analysis)return;
      const {boundary}=this.analysis;
      if(this.viewKey!==boundary.view){
        document.getElementById("map-view").value=boundary.view;
        this.setView(boundary.view);
      }
      const bounds=ol.extent.createEmpty();
      for(const rect of analysisClips(boundary,this))ol.extent.extend(bounds,rect);
      if(!bounds.every(Number.isFinite)||ol.extent.isEmpty(bounds))throw Error("无法定位分析区域");
      this.map.updateSize();
      this.map.getView().cancelAnimations();
      this.map.getView().fit(bounds,{padding:[28,28,28,28]});
    }
    // 外接范围只决定视口，不能将矩形用作影像轮廓。极区纬圈的极值还可能出现在四条轴线上。
    fitSearchBounds({west,east,south,north}){
      if(![west,east,south,north].every(Number.isFinite)||Math.abs(west)>180||Math.abs(east)>180||
          south< -90||north>90||north<south)throw Error('无法定位该经纬度范围');
      const view=north<=-60?'south':south>=60?'north':west>east?'seam':'global';
      if(view!==this.viewKey){
        document.getElementById('map-view').value=view;
        this.setView(view);
      }
      let extent;
      if(geographic(view)){
        const start=view==='seam'?seamLon(west):west,end=view==='seam'?seamLon(east):east;
        extent=start>end?[0,south,360,north]:[start,south,end,north];
      }else{
        const inside=x=>west>east?x>=west||x<=east:x>=west&&x<=east;
        const longitudes=[west,east,...[-180,-90,0,90,180].filter(inside)];
        extent=ol.extent.boundingExtent(longitudes.flatMap(x=>[this.fromGeo([x,south]),this.fromGeo([x,north])]));
      }
      this.map.updateSize();
      this.map.getView().fit(extent,{padding:[45,45,45,45],maxZoom:14});
    }
    fitSearch(footprint){
      // 与「定位勾选」使用同一投影判断，不能沿用另一半球的极区视图。
      const view=footprint.pole||footprintView([footprint]);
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
      const projection=coverageProjection(grid,this.viewKey,this.projection);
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
  return {Editor,PairMap,GEO,R,densityStops,estimateColor,partitionGrid,wideCap,polarDegrees,polarMetres};
})();
