"use strict";
(() => {
  const el=id=>$("rv-"+id),dialog=el("dialog");
  const fmt=(v,n=3)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumFractionDigits:n}):"—";
  const number=v=>Number.isFinite(v)?Number(v.toPrecision(8)).toString():"缺测";
  const unit=k=>({radiance:"辐亮度",iof:"I/F",display:"显示值",relative:"相对值",m:"m",px:"像元",
    count:"次",bits:"位标记",code:"编号",degree:"°",unknown:"单位未知",declared_ortho:"声明的正射值"}[k]||k);
  const press=(c,on)=>c.setAttribute("aria-pressed",on?"true":"false");
  let state=null;
  const valid=s=>s&&s===state&&current?.id===s.task&&dialog.open;
  const active=(s,t)=>valid(s)&&s.seq===t;
  function notify(text,error=false){
    el("message").textContent=text;el("message").classList.toggle("error",error);
  }
  function base(book,a,band=1){return {version:book.version,layer:a.id,band};}
  async function call(s,action,data={},book=s.book,signal=s.control.signal){
    const rid=book?.run||s.run.id;
    const response=await fetch(`/api/tasks/${s.task}/production/${rid}/view/${action}`,
      {method:"POST",signal,headers:{"Content-Type":"application/json",Authorization:"Bearer "+sessionStorage.getItem("workbench-token")},
       body:JSON.stringify(data)});
    if(!response.ok)throw Error((await response.json()).error||"成果暂时不可用");
    return action==="tile"?response.blob():response.json();
  }
  function drawGuide(s){
    const {map,grid}=s;
    if(!map||!grid)return;
    const v=map.getView(),res=v.getResolution(),xy=v.getCenter();
    const k=grid.name.includes("Polar")?1+(xy[0]**2+xy[1]**2)/(4*1737400**2):1;
    const guess=res*74/k;
    const exp=10**Math.floor(Math.log10(guess));
    const m=([5,2,1].find(n=>n*exp<=guess)||1)*exp;
    el("scale").textContent=(k===1?"图上 ":"")+(m>=1000?fmt(m/1000)+" km":fmt(m)+" m");
    el("scale").style.setProperty("--scale-width",Math.round(m*k/res)+"px");
  }
  function fit(s){
    if(!s?.grid||!s.map)return;
    s.map.updateSize();s.map.getView().fit(s.grid.extent,{padding:[35,22,30,22]});
    drawGuide(s);
  }
  function sidebar(which,on){
    el(which).hidden=!on;dialog.classList.toggle("rv-no-"+which,!on);
    press(el(which==="left"?"list":"properties"),on);
    state?.map?.updateSize();
  }
  el("list").onclick=()=>sidebar("left",el("left").hidden);
  el("properties").onclick=()=>sidebar("right",el("right").hidden);
  el("fit").onclick=()=>fit(state);
  // The bundled OpenLayers build omits the TileState namespace. Marking
  // aborted loads EMPTY releases their positions in the map's shared queue.
  const tileStates=ol.TileState||{LOADING:1,ERROR:3,EMPTY:4};
  function releaseLayers(s){
    clearInterval(s.timer);s.timer=null;
    s.fetches?.abort();s.fetches=new AbortController();
    for(const tile of s.pending)if(tile.getState()===tileStates.LOADING)tile.setState(tileStates.EMPTY);
    s.pending.clear();
    for(const layer of s.images){
      s.map?.removeLayer(layer);layer.getSource().clear();layer.dispose();
    }
    s.images=[];s.tileSeq++;
    for(const url of s.urls)URL.revokeObjectURL(url);
    s.urls.clear();
  }
  function close(){
    window.resultDelivery?.close();
    window.resultSources?.stop();
    const s=state;state=null;
    if(!s)return;
    releaseLayers(s);
    s.control.abort();s.flag?.search?.abort();
    s.terrain?.close();s.xy?.leave();s.cleanup?.();
    if(s.map){s.map.setTarget(null);s.map.dispose();}
    if(dialog.open)dialog.close();
  }
  el("close").onclick=close;
  dialog.onclose=()=>{if(!dialog.open)close();};
  function features(s){
    const vector=s.marks;
    if(!vector)return;
    vector.clear();
    vector.addFeature(new ol.Feature({geometry:new ol.geom.MultiPolygon(s.grid.mask.coordinates),aoi:true}));
    s.xy?.mark(vector);
    const analysis=s.issues?.data;
    const bounds=s.seamShape?null:s.revisionWindow||(analysis?.summary.clipped&&analysis.window);
    if(s.seamShape?.length){
      const g=s.grid;
      const xy=s.seamShape.map(([i,j])=>[g.extent[0]+i*g.resolution_m,g.extent[3]-j*g.resolution_m]);
      if(xy.length>=3)vector.addFeature(new ol.Feature({geometry:new ol.geom.Polygon([[...xy,xy[0]]]),scope:"requested"}));
      else if(xy.length===2)vector.addFeature(new ol.Feature(new ol.geom.LineString(xy)));
      if(s.drawingSeam)for(const p of xy)vector.addFeature(new ol.Feature(new ol.geom.Point(p)));
    }
    for(const frame of [bounds,s.impactWindow]){
      if(!frame)continue;
      const [l,t,w,h]=frame,[x,,,y]=s.grid.extent,r=s.grid.resolution_m;
      const left=x+l*r,top=y-t*r,right=left+w*r,bottom=top-h*r;
      vector.addFeature(new ol.Feature({geometry:new ol.geom.Polygon([[[left,top],[left,bottom],[right,bottom],
         [right,top],[left,top]]]),scope:frame===s.impactWindow?"impact":"requested"}));
    }
    const pts=s.reviewCursor?[s.reviewCursor]:s.tool==="line"?s.points:s.point?[s.point]:[];
    if(pts.length>1){
      const path=s.profile?s.profile.x.map((x,i)=>[x,s.profile.y[i]]):pts;
      vector.addFeature(new ol.Feature(new ol.geom.LineString(path)));
    }
    s.terrain?.mark(pts.at(-1),s.hover);
    for(const xy of pts)vector.addFeature(new ol.Feature(new ol.geom.Point(xy)));
    if(s.hover)vector.addFeature(new ol.Feature(new ol.geom.Point(s.hover)));
  }
  function createMap(s,grid){
    const old=s.map;
    if(old&&s.grid.proj===grid.proj&&s.grid.extent.every((v,i)=>v===grid.extent[i])&&s.grid.resolution_m===grid.resolution_m){
      s.grid=grid;features(s);return;
    }
    if(old){old.setTarget(null);old.dispose();}
    s.grid=grid;
    const extent=grid.extent;
    const proj=s.projection=new ol.proj.Projection({code:"LUNAR-GRID:"+s.run.id+"-"+s.seq,
      units:"m",metersPerUnit:1,global:false,extent});
    const v=new ol.View({projection:proj,center:ol.extent.getCenter(extent),resolution:grid.resolution_m,
      maxResolution:Math.max(extent[2]-extent[0],extent[3]-extent[1])/20,
      minResolution:grid.resolution_m/24,enableRotation:false,constrainResolution:false});
    const outline=new ol.style.Style({stroke:new ol.style.Stroke({color:"#8ee8ff",width:1.3,lineDash:[6,4]})});
    const mark=new ol.style.Style({stroke:new ol.style.Stroke({color:"#fbd467",width:2}),
      image:new ol.style.Circle({radius:4.5,fill:new ol.style.Fill({color:"#ffb82d"}),stroke:new ol.style.Stroke({color:"black",width:1.5})})});
    const scopeLine=new ol.style.Style({stroke:new ol.style.Stroke({color:"#ffd467",width:1.5,lineDash:[3,2]})});
    const impact=new ol.style.Style({stroke:new ol.style.Stroke({color:"#ff7ab9",width:2.3,lineDash:[7,4]})});
    s.marks=new ol.source.Vector({wrapX:false});
    const vectors=new ol.layer.Vector({source:s.marks,zIndex:10,style:f=>f.get("aoi")?outline:f.get("scope")==="impact"?impact:f.get("scope")?scopeLine:mark});
    const map=s.map=new ol.Map({target:el("map"),layers:[vectors],view:v,pixelRatio:1,
      controls:[new ol.control.Zoom()],maxTilesLoading:5});
    map.on("singleclick",ev=>{if(!s.spots?.click(ev))pick(s,ev.coordinate);});
    map.on("pointermove",ev=>{
      if(!valid(s)||!s.grid)return;
      const [x,y]=ev.coordinate,g=s.xy?.peer()?.grid||s.grid;
      const c=Math.floor((x-g.extent[0])/g.resolution_m),r=Math.floor((g.extent[3]-y)/g.resolution_m);
      el("coordinate").textContent=`X ${fmt(x,2)} · Y ${fmt(y,2)} m${c<0||r<0||c>=g.width||r>=g.height?" · 图幅外":" · 行 "+r+" 列 "+c}`;
    });
    map.on("moveend",()=>{if(valid(s))drawGuide(s);});
    features(s);fit(s);
  }
  function newTile(s,book,layer,config,onRight=false,overlay=false){
    const grid=book.grids[layer.grid];
    const zmax=Math.max(0,Math.ceil(Math.log2(Math.max(grid.width,grid.height)/256)));
    const resolutions=Array.from({length:zmax+1},(_,i)=>grid.resolution_m*(2**(zmax-i)));
    const token=s.tileSeq,signal=s.fetches.signal;
    const ready=()=>valid(s)&&s.tileSeq===token&&!signal.aborted;
    const source=new ol.source.XYZ({projection:s.projection,wrapX:false,transition:0,interpolate:false,
      tileGrid:new ol.tilegrid.TileGrid({extent:grid.extent,origin:[grid.extent[0],grid.extent[3]],resolutions,tileSize:256}),
      tileUrlFunction:([z,x,y])=>[token,layer.id,overlay?2:onRight?1:0,z,x,y].join("/"),
      tileLoadFunction:async(tile,coords)=>{
        const [z,x,y]=coords.split("/").slice(-3).map(Number);
        if(!ready()){tile.setState(tileStates.EMPTY);return;}
        s.pending.add(tile);
        try{
          if(!ready())return;
          const blob=await call(s,"tile",{...config,tile:[x,y],scale:2**(zmax-z)},book,signal);
          if(!ready())return;
          const image=tile.getImage(),link=URL.createObjectURL(blob);s.urls.add(link);
          const cleanup=()=>{URL.revokeObjectURL(link);s.urls.delete(link);s.pending.delete(tile);};
          image.addEventListener("load",cleanup,{once:true});
          image.addEventListener("error",cleanup,{once:true});
          image.src=link;
        }catch(e){
          if(ready()){
            s.pending.delete(tile);tile.setState(tileStates.ERROR);
            notify(e.message,true);
          }
        }
      }});
    source.on("tileloadend",()=>{if(ready())el("map").dataset.loaded=String(++s.drawn);});
    const item=new ol.layer.Tile({source,zIndex:overlay?3:onRight?2:1,extent:grid.extent,opacity:overlay ? .7 : 1});
    if(onRight){
      item.on("prerender",event=>{
        const ctx=event.context,w=ctx.canvas.width,h=ctx.canvas.height,dx=el("method").value==="swipe"?w*+el("divider").value/100:0;
        ctx.save();ctx.beginPath();ctx.rect(dx,0,w-dx,h);ctx.clip();
        // Missing pixels in B must not reveal A underneath.
        ctx.fillStyle="#11151c";ctx.fillRect(dx,0,w-dx,h);
      });
      item.on("postrender",event=>event.context.restore());
    }
    s.images.push(item);s.map.addLayer(item);
    return item;
  }
  const colors={grey:[[10,13,17],[248,250,252]],heat:[[20,37,80],[23,115,162],[25,195,185],[246,214,82],[248,94,66]],
    aspect:[[249,91,77],[237,182,67],[159,213,65],[41,201,132],[30,189,223],[80,122,242],[186,98,229],[231,81,180],[249,91,77]],
    change:[[28,69,151],[65,160,225],[235,237,233],[255,165,70],[172,41,48]],risk:[[47,102,116],[255,125,56]]};
  function legend(palette,range,preset,layer){
    const ramp=colors[palette]||preset.colors;
    const codes=palette==="codes",risk=palette==="risk";
    el("min").textContent=codes?"分类":risk?"无":fmt(range[0],5);
    el("max").textContent=codes?"":risk?"有标记":fmt(range[1],5);
    const canvas=el("legend").querySelector("canvas"),ctx=canvas.getContext("2d");
    const fill=ctx.createLinearGradient(0,0,canvas.width,0);
    const swatches=codes?(preset.palette==="codes"?preset.colors.slice(0,
      Math.max(2,...Object.keys(layer?.codes||{}).map(n=>Number(n)+1))):
      [[45,59,80],[58,153,234],[21,191,151],[202,129,237],[247,183,72],[248,108,87]]):ramp;
    swatches.forEach((rgb,i)=>{
      const value="rgb("+rgb.join(",")+")";
      if(codes||risk){ctx.fillStyle=value;ctx.fillRect(i*canvas.width/swatches.length,0,canvas.width/swatches.length+1,canvas.height);}
      else fill.addColorStop(i/(swatches.length-1),value);
    });
    if(!codes&&!risk){ctx.fillStyle=fill;ctx.fillRect(0,0,canvas.width,canvas.height);}
  }
  function draw(s){
    if(!valid(s)||!s.preset)return;
    releaseLayers(s);s.drawn=0;el("map").dataset.loaded="0";
    const peer=s.xy?.peer();
    if(peer){
      const {book,layer,info}=peer;
      newTile(s,book,layer,{...base(book,layer),mode:"values",range:info.range,palette:info.palette});
      el("map-label").replaceChildren(node("span","量测 B · "+layer.title));
      legend(info.palette,info.range,info,layer);drawGuide(s);return;
    }
    const layer=s.layer,mode=s.comparing?"values":el("style").value;
    let palette=s.preset.palette,range=s.range;
    const azimuth=el("az").valueAsNumber,sun=el("sun").valueAsNumber;
    if(mode==="slope"){palette="heat";range=[0,90];}
    if(mode==="shade"){palette="grey";range=[0,255];}
    if(mode==="aspect"){palette="aspect";range=[0,360];}
    el("sunlight").hidden=mode!=="shade";
    const method=s.comparing&&s.second?el("method").value:null;
    el("split").hidden=el("divider").hidden=method!=="swipe";
    el("stretch").hidden=mode!=="values"||["category","flags"].includes(layer.type);
    el("style-label").hidden=s.comparing||layer.type!=="elevation";
    const config={...base(s.book,layer,s.band),mode,palette,range,azimuth,sun};
    const names=[layer.title];
    const flags=s.flag&&!s.comparing&&mode==="values";
    el("flag-tools").hidden=!flags;
    if(flags){
      config.flag_mask=s.flag.mask;
      config.flag_overlay=!!s.flag.background&&el("flag-overlay").checked;
      names.push(el("flag-filter").selectedOptions[0].textContent);
    }
    s.spots?.marks(method==="spots");
    if(method==="spots"&&s.stats?.spots){
      const p=s.second;
      if(!el("match").checked){palette=p.info.palette;range=p.info.range;}
      newTile(s,p.book,p.layer,{...base(p.book,p.layer),mode:"values",palette,range});
      names.splice(0,1,"B · 格内平均高差与光斑变化");
    }else if((method==="seams"||method==="switches")&&s.stats?.seams){
      const p=s.second;
      if(!el("match").checked){palette=p.info.palette;range=p.info.range;}
      newTile(s,p.book,p.layer,{...base(p.book,p.layer),mode:"values",palette,range});
      newTile(s,s.book,layer,{...config,mode:method,palette:"codes",range:[0,4],peer:p.payload},false,true);
      names.splice(0,1,method==="seams"?"B · 接缝变化":"B · 主来源变化");
    }else if(method==="changes"||method==="difference"){
      const p=s.second;
      const scale=Math.max(.0001,Math.abs(s.stats?.min||0),Math.abs(s.stats?.max||0));
      if(method==="changes"){palette="codes";range=[0,3];}
      else{palette="change";range=[-scale,scale];}
      newTile(s,s.book,layer,{...config,mode:method,palette,range,peer:p.payload});
      names.push(method==="changes"?"两图有值范围":"B − A");
    }else{
      if(config.flag_overlay){
        newTile(s,s.book,s.flag.background,{...base(s.book,s.flag.background),mode:"values",palette:"grey",range:[0,255]});
        newTile(s,s.book,layer,config,false,true);
      }else newTile(s,s.book,layer,config);
      if(method){
        const p=s.second;
        const same=el("match").checked;
        const item=newTile(s,p.book,p.layer,{...base(p.book,p.layer),mode:"values",palette:same?palette:p.info.palette,
          range:same?range:p.info.range},true);
        if(method==="blink")s.timer=setInterval(()=>{if(valid(s))item.setVisible(!item.getVisible());},900);
        if(layer.kind==="height_check"&&p.layer.title===layer.title)names[0]="A / B · "+layer.title;
        else names.push(p.layer.title);
      }
    }
    if(s.issues&&!method&&s.issues.visible){
      newTile(s,s.book,layer,{...config,mode:"issues",token:s.issues.data.token,issue_bit:s.issues.filter},false,true);
      const category=s.issues.data.summary.review?.[s.issues.category];
      names.push(category?.title||"缺口与风险");
    }
    el("map-label").replaceChildren(node("span",names.join(" / ")));
    legend(palette,range,s.preset,layer);
    if(flags){
      el("min").textContent=config.flag_overlay?"判读图":"未选中";
      el("max").textContent="选中标记";
      if(config.flag_overlay){
        const canvas=el("legend").querySelector("canvas"),ctx=canvas.getContext("2d");
        ctx.fillStyle="#888";ctx.fillRect(0,0,canvas.width/2,canvas.height);
      }
    }
    drawGuide(s);
  }


  function infoText(sample){
    if(sample.value==null)return "缺测";
    if(sample.meaning)return sample.meaning+"（"+sample.value+"）";
    if(sample.flags?.length)return sample.flags.join("、");
    if(sample.unit==="bits"&&sample.value===0)return "无标记";
    return number(sample.value)+(sample.unit==="code"?"":" "+unit(sample.unit));
  }
  function resetReadings(){
    const card=el("compared-values");
    card.hidden=true;card.replaceChildren();
  }
  function defaultSide(s){
    resetReadings();
    const a=s.layer;
    const root=el("readout");root.replaceChildren(node("h3","原值与来源"));
    root.append(node("p","点击地图查看原始像元。行列从 0 开始，位置取像元中心。"));
    if(a.role==="source_review")root.append(node("p","各项可重叠。点选查看主景、信号比和异源备选。备选仅供对照，未参与自动换景。","muted"));
    if(a.role==="alternative_source")root.append(node("p","仅在主景信号或纹理偏弱且有异源备选时显示编号。请先核对几何与光照。","muted"));
    if(a.role==="source_signal")root.append(node("p","原始正射邻域均值绝对值与该景噪声估计之比。低值不代表缺测，留空表示缺少证据或原图无值。","muted"));
    if(a.type==="flags")root.append(node("p","橙色表示选中的标记。缩略图汇总块内标记，点选显示原格全部标记。","muted"));
    if(a.type==="count")root.append(node("p","缩略图显示块内均值，点选显示实际次数。","muted"));
    if(a.type==="category"){
      const d=node("dl",undefined,"rv-code-list"),rgb=s.preset?.colors||[];
      for(const [n,name] of Object.entries(a.codes)){
        const dt=node("dt",n),color=rgb[n>0?1+(n-1)%(rgb.length-1):0];
        if(color){
          const chip=node("span",undefined,"rv-chip");
          chip.style.backgroundColor="rgb("+color.join(",")+")";
          dt.prepend(chip);
        }
        d.append(dt,node("dd",name));
      }
      root.append(d);
    }
    const source=node("details");source.append(node("summary","原文件与版本"),node("p",a.name),node("p","SHA-256 "+a.sha256));
    root.append(source);
  }
  function showValues(s,response){
    resetReadings();
    const root=el("readout"),[top,...rest]=response.values;
    root.replaceChildren(node("h3","原值与来源"));
    root.append(node("p",response.inside?infoText(top):"研究区外","rv-value"),
      node("p",`行 ${response.row} · 列 ${response.column}（零基）`),
      node("p",`经度 ${fmt(response.lon,6)}° · 纬度 ${fmt(response.lat,6)}°`,"muted"),
      node("p",`X ${fmt(response.x)} · Y ${fmt(response.y)} m`,"muted"));
    s.terrain?.reading(response);
    if(!response.inside)return;
    const seam=s.seamReview?.(response);
    if(seam)root.append(seam);
    const pairs=s.pairReview?.(response);
    if(pairs)root.append(pairs);
    const sources=window.resultSources?.panel(s,response,call);
    if(sources)root.insertBefore(sources,root.children[2]);
    if(response.adjacent){
      const {row,column,delta_m}=response.adjacent;
      const other=node("button",`相邻最大高差 ${fmt(Math.abs(delta_m),2)} m · 查邻格`);
      other.title=`第 ${row} 行第 ${column} 列 · 邻格减本格 ${fmt(delta_m,3)} m`;
      other.onclick=()=>pick(s,[s.grid.extent[0]+(column+.5)*s.grid.resolution_m,
        s.grid.extent[3]-(row+.5)*s.grid.resolution_m]);
      root.append(other);
      if(Math.abs(delta_m)>3*s.grid.resolution_m)root.append(node("p","相邻起伏较大，建议核查原始落点和交会误差。","muted"));
    }
    if(!s.issues&&s.layer.kind==="dem"&&s.layer.role==="product"&&
       !s.comparing&&!rest.some(v=>v.role==="direct_count")){
      const locate=node("button","从原始点云核查落点");
      locate.title="根据已保存的 ASP 点云复算格内落点数，并标出全图缺口和风险。";
      locate.onclick=()=>el("gaps").click();root.append(locate);
    }
    const list=node("dl");
    if("slope" in response)list.append(node("dt","坡度"),node("dd",response.slope==null?"待核验":fmt(response.slope,2)+"°"),
      node("dt","坡向"),node("dd",response.aspect==null?"未定义":fmt(response.aspect,2)+"°"));
    for(const value of rest){
      if(value.role==="weights"&&!value.value)continue;
      const dt=node("dt",value.role==="weights"?value.label:value.title),dd=node("dd",infoText(value));
      dt.title=value.id+" · "+value.sha256;
      list.append(dt,dd);
    }
    root.append(list);
    if(s.book.camera?.id){
      root.append(node("p","相机版本 "+s.book.camera.id.slice(0,12),"muted"));
      if(window.cameraChange?.supported(s.run)){
        const change=node("button","更换相机 · 预演重算","rv-open");
        change.type="button";change.onclick=()=>window.cameraChange.open(s.run,true);
        root.append(change);
      }
    }
    if(s.layer.kind==="mosaic")root.append(node("p","该镶嵌只记录景数，逐像元贡献来源待核验。","muted"));
    if(s.layer.kind==="dom_fusion")root.append(node("p",s.layer.role==="coarse"?"精修前的单景择优结果，按精修前来源查值。":"分源图保留各自单位。频带权重仅用于最终显示图。","muted"));
    if(s.layer.kind==="height_check")root.append(node("p","高差为 DEM 减 LOLA，独立性见本次检验记录。","muted"));
    if(s.layer.type==="elevation")root.append(node("p","高程相对半径 1,737,400 米月球球面。坡向从当地真北顺时针计算。","muted"));
    if(s.layer.kind==="dom_fusion"&&s.layer.role==="weights")root.append(node("p","当前波段 "+top.label));
    if(s.comparing&&response.b){
      const card=el("compared-values");
      let aSource="",bSource="";
      if(s.stats?.seams){
        const name=(items,layer)=>{
          const coarse=layer.role==="coarse";
          const id=items.find(k=>k.role===(coarse?"coarse_source":"source"))?.meaning||"无主来源";
          const light=!coarse&&items.find(k=>k.role==="illumination")?.meaning;
          return light?id+" · "+light:id;
        };
        aSource=name(response.values,s.layer);bSource=name(response.peerValues,s.second.layer);
        root.prepend(node("p","B · "+infoText(response.b)+" · "+bSource));
        root.prepend(node("p","A · "+infoText(top)+" · "+aSource));
      }else if(s.stats?.spots){
        root.prepend(node("p","B · "+infoText(response.b)));
        root.prepend(node("p","A · "+infoText(top)));
      }else root.prepend(node("p","B · "+infoText(response.b)));
      for(const [label,r,source] of [["A",top,aSource],["B",response.b,bSource]]){
        const row=node("p");
        row.append(node("strong",label+" · "+infoText(r)));
        if(source)row.append(node("br"),source);
        card.append(row);
      }
      const details=node("button","行 "+response.row+" · 列 "+response.column+" · 查看来源");
      details.onclick=()=>root.scrollIntoView({block:"start"});
      card.append(details);card.hidden=false;
    }
    if(s.probeHook)s.probeHook(response,root);
    if(!el("surface").hidden)root.scrollIntoView({block:"nearest"});
    else el("right").scrollTop=0;
    s.spots?.readout(root);
  }
  function profileChart(s){
    const p=s.profile;
    const root=el("profile"),chart=root.querySelector("canvas");
    chart.hidden=!p;el("csv").disabled=!p;
    el("undo").disabled=el("restart").disabled=!s.points.length;
    if(!p){
      el("length").textContent=s.points.length?"继续点击添加剖面点":"点击起点和终点，可继续加点";
      el("sample").textContent="";
      return;
    }
    const finite=p.values.filter(Number.isFinite);
    const lo=Math.min(...finite),hi=Math.max(...finite);
    chart.hidden=!finite.length;
    el("length").textContent=`${fmt(p.length_m,1)} m · 有值 ${p.valid} / ${p.values.length}${p.decimated?" · 抽样":""}`;
    el("sample").textContent=finite.length?(p.slope_length_m!=null?
      `相邻有值样点间水平距 ${fmt(p.supported_m,2)} m · 估算斜距 ${fmt(p.slope_length_m,2)} m`:"移动光标查看剖面原值"):"测线未覆盖有值像元";
    if(!finite.length)return;
    const d=window.devicePixelRatio||1;
    const w=chart.clientWidth,h=chart.clientHeight,ox=56,end=w-12;
    chart.width=Math.ceil(w*d);chart.height=Math.ceil(h*d);
    const ctx=chart.getContext("2d");
    ctx.scale(d,d);ctx.lineWidth=1.5;
    ctx.strokeStyle=getComputedStyle(dialog).getPropertyValue("--accent").trim();
    ctx.fillStyle=getComputedStyle(dialog).color;ctx.font="11px system-ui";
    ctx.fillText(fmt(hi,3),2,14);ctx.fillText(fmt(lo,3),2,h-18);
    ctx.fillText("0",ox,h-4);ctx.fillText(fmt(p.length_m,1)+" m",Math.max(ox,w-73),h-4);
    let connected=false;
    ctx.beginPath();
    p.values.forEach((z,i)=>{
      if(z==null){connected=false;return;}
      const x=ox+(end-ox)*p.distance[i]/p.length_m;
      const y=hi===lo?h*.45:8+(h-30)*(hi-z)/(hi-lo);
      if(connected&&!p.break_before?.[i])ctx.lineTo(x,y);else ctx.moveTo(x,y);
      ctx.fillRect(x-.65,y-.65,1.3,1.3);connected=true;
    });
    ctx.stroke();
    chart.onmousemove=ev=>{
      if(!valid(s)||p!==s.profile)return;
      const at=(ev.offsetX-ox)*p.length_m/(end-ox);
      let i=0;while(i+1<p.values.length&&Math.abs(p.distance[i+1]-at)<Math.abs(p.distance[i]-at))i++;
      s.hover=[p.x[i],p.y[i]];features(s);
      el("sample").textContent=`距起点 ${fmt(p.distance[i],2)} m · ${number(p.values[i])} ${unit(s.layer.unit)} · 行 ${p.rows[i]} 列 ${p.cols[i]}`;
    };
    chart.onmouseleave=()=>{s.hover=null;features(s);};
  }
  function download(text,name,type="text/csv;charset=utf-8"){
    const a=node("a");a.download=name;a.href=URL.createObjectURL(new Blob([text],{type}));a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  }
  el("csv").onclick=()=>{
    const s=state,p=s.profile;if(!p)return;
    const fields=["distance","x","y","lon","lat","rows","cols","values","break_before"];
    const related=Object.keys(p.context||{});
    const header=["distance_m","x_m","y_m","longitude_e","latitude","row0","column0","value","gap_before","unit","layer","sha256","band",...related];
    const data=p.distance.map((_,i)=>[...fields.map(k=>p[k][i]),s.layer.unit,s.layer.id,s.layer.sha256,s.band,
      ...related.map(k=>p.context[k][i])].join(","));
    download([header.join(","),...data].join("\r\n"),"lunar-profile.csv");
  };
  async function refreshProfile(s){
    const index=++s.query;
    s.hover=null;s.profile=null;features(s);profileChart(s);
    if(s.points.length<2)return;
    try{
      const p=await call(s,"profile",{...base(s.book,s.layer,s.band),points:s.points,limit:1800});
      if(!valid(s)||index!==s.query)return;
      s.profile=p;features(s);profileChart(s);s.map.updateSize();
      notify("按月球球面短弧累计水平距离，缺测位置断开。CSV 包含坐标、原值和可用来源。");
    }catch(e){if(valid(s)&&index===s.query)notify(e.message,true);}
  }
  function tool(s,name){
    if(!s?.layer)return;
    locationForm(false);el("jump").disabled=name!=="point";
    s.xy?.leave();s.clearIssueBox?.();s.clearRepair?.();s.query++;s.tool=name;s.points=[];s.hover=s.point=s.profile=null;
    for(const k of ["point","line"])press(el(k),name===k);
    el("profile").hidden=name!=="line";
    if(name==="line")profileChart(s);
    defaultSide(s);
    features(s);s.map?.updateSize();
    notify(name==="line"?"逐点绘制测线，按球面最短弧累计距离。":"拖动平移，滚轮缩放。点击地图查看原始像元。");
  }
  dialog.addEventListener("cancel",e=>{
    if(!valid(state)||!state.pickHook)return;
    e.preventDefault();
    const drawing=state.drawingSeam;
    tool(state,"point");
    notify(drawing?"已取消手绘接缝，点击地图可继续查值。":"已取消框选，原诊断范围保留。");
  });
  el("line").onclick=()=>tool(state,"line");el("point").onclick=()=>tool(state,"point");
  el("undo").onclick=()=>{state.points.pop();refreshProfile(state);};
  el("restart").onclick=()=>{state.points=[];refreshProfile(state);};
  async function pick(s,xy){
    if(!valid(s)||!s.layer||!s.map)return;
    if(s.xy?.pick(xy))return;
    if(s.pickHook&&s.pickHook(xy))return;
    const [l,b,r,t]=s.grid.extent;
    if(xy[0]<l||xy[0]>=r||xy[1]<=b||xy[1]>t){notify("请在成果图幅内选择位置。");return;}
    if(s.tool==="line"){
      if(s.points.length>=128){notify("单条剖面最多 128 个顶点。",true);return;}
      s.points.push(xy);await refreshProfile(s);return;
    }
    resetReadings();s.clearRepair?.();s.point=xy;features(s);sidebar("right",true);
    const request=++s.query;
    try{
      const response=await call(s,"probe",{...base(s.book,s.layer,s.band),point:xy});
      if(!valid(s)||request!==s.query)return;
      const p=s.comparing&&s.second;
      if(p){
        const [x0,y0,x1,y1]=p.book.grids[p.layer.grid].extent;
        if(xy[0]>=x0&&xy[0]<x1&&xy[1]<=y1&&xy[1]>y0){
          const other=await call(s,"probe",{...base(p.book,p.layer),point:xy},p.book);
          if(s.second!==p)return;
          response.b=other.values[0];response.peerValues=other.values;
        }
      }
      if(!valid(s)||request!==s.query)return;
      showValues(s,response);
      notify("读数来自原始格网，缩放和配色不改变原值。");
    }catch(e){if(valid(s)&&request===s.query)notify(e.message,true);}
  }


  function versionLabel(book){
    const labels={adaptive:"局部匀光与精修",multiscale:"多尺度融合",best:"单景择优"};
    if(book.mode==="height_check"&&book.parent)return "DEM "+book.parent.slice(0,8)+" · 检验 "+book.run.slice(0,8);
    const label=book.mode==="dom_fusion"?labels[book.blend]:null;
    return book.run.slice(0,8)+" · "+(label||book.title);
  }
  function goToCell(s,toggle,r){
    tool(s,"point");toggle.click();
    const g=s.grid,res=g.resolution_m;
    const center=[g.extent[0]+(r.col+.5)*res,g.extent[3]-(r.row+.5)*res];
    s.map.getView().setCenter(center);s.map.getView().setResolution(res/4);
    pick(s,center);
  }
  function sourceReview(s,box,{counts:c,pairs}){
    const names={within:"同传感器换景",unknown:"来源待核验",to_nac:"换为 NAC",to_shadowcam:"换为 ShadowCam"};
    const root=node("div",undefined,"rv-seams");
    root.id="rv-switches";
    const line=node("div",undefined,"button-row");
    const toggle=node("button","显示主来源变化"),csv=node("button","导出 CSV");
    toggle.onclick=()=>{el("method").value="switches";el("method").dispatchEvent(new Event("change"));};
    csv.onclick=()=>{
      const quote=x=>{
        const t=String(x??"");
        return '"'+(/^\s*[-=+@]/.test(t)?"'":"")+t.replaceAll('"','""')+'"';
      };
      const rows=[["run_a","layer_a","run_b","layer_b","id_a","sensor_a","product_a","id_b","sensor_b","product_b","change","cells","first_row0","first_col0"]];
      for(const p of pairs)rows.push([s.book.run,s.layer.id,s.second.book.run,s.second.layer.id,p.id_a,p.a?.[0],p.a?.[1],p.id_b,p.b?.[0],p.b?.[1],p.kind,p.count,p.row,p.col]);
      download(rows.map(row=>row.map(quote).join(",")).join("\r\n"),"lunar-source-changes.csv");
    };
    line.append(toggle,csv);
    root.append(node("p",`主来源相同 ${fmt(c.same)} 格 · 换景 ${fmt(c.within+c.to_nac+c.to_shadowcam)} 格 · 待核验 ${fmt(c.unknown)} 格`));
    if(pairs.length){
      root.append(line);
      const legend=node("div",undefined,"rv-switch-legend");
      for(const kind of ["to_nac","to_shadowcam","within","unknown"]){
        if(!c[kind])continue;
        const item=node("span",names[kind]+" "+fmt(c[kind]));
        item.dataset.kind=kind;legend.append(item);
      }
      root.append(legend);
      const details=node("details"),more=node("button","显示更多");
      details.append(node("summary",`查看换景和待核验位置（${fmt(pairs.length)} 组）`),more);
      let i=0;
      const next=()=>{
        for(const p of pairs.slice(i,i+10)){
          const a=p.a?.[1]||"编号 "+p.id_a,b=p.b?.[1]||"编号 "+p.id_b;
          const go=node("button",`${a} → ${b} · ${fmt(p.count)} 格`,"rv-switch-go");
          go.title=`${names[p.kind]} · 首格（零基）行 ${p.row} 列 ${p.col}`;
          go.onclick=()=>goToCell(s,toggle,p);
          more.before(go);i++;
        }
        more.hidden=i>=pairs.length;
      };
      details.ontoggle=()=>{if(details.open&&!i)next();};
      more.onclick=next;
      root.append(details);
    }
    root.append(node("p","仅按共同有值格的主传感器与产品 ID 对照。相机版本和混合权重的变化需另查。","muted"));
    box.append(root);
  }
  function seamReview(s,box,summary){
    const names={union:"接缝并集",interior:"非接缝",added:"新增",removed:"消失",retained:"保留",initial:"A 的接缝",final:"B 的接缝"};
    const root=node("div",undefined,"rv-seams");
    root.id="rv-seams";
    const toggle=node("button","显示接缝变化"),csv=node("button","导出 CSV");
    toggle.onclick=()=>{el("method").value="seams";el("method").dispatchEvent(new Event("change"));};
    const rows=[["run_a","layer_a","run_b","layer_b","edges","n","version","mean_jump","p90_jump","max_jump","row0","col0","neighbor"]];
    for(const [k,title] of Object.entries(names)){
      const item=summary[k];
      for(const key of ["a","b"]){
        const r=item[key];
        rows.push([s.book.run,s.layer.id,s.second.book.run,s.second.layer.id,k,item.n,key,r?.mean,r?.p90,r?.peak,r?.row,r?.col,r?.neighbor]);
      }
    }
    csv.onclick=()=>download(rows.map(row=>row.join(",")).join("\r\n"),"lunar-seams.csv");
    const line=node("div",undefined,"button-row");
    line.append(toggle,csv);
    root.append(line,node("p","蓝色消失 · 橙色新增 · 紫色保留。缩小时优先显示新增边。","muted"));
    const details=node("details");
    details.append(node("summary","分组、P90 与最大跳变位置"));
    for(const [k,title] of Object.entries(names)){
      const item=summary[k],first=k==="union"||k==="interior";
      if(!item.n)continue;
      const cell=node("p",`${title} · ${fmt(item.n)} 条`);
      cell.append(node("strong",`${fmt(item.a.mean,2)} → ${fmt(item.b.mean,2)}`));
      if(first)root.append(cell);
      details.append(node("p",`${title} · ${fmt(item.n)} 条`),
        node("p",`均值 ${fmt(item.a.mean,2)} → ${fmt(item.b.mean,2)} · P90 ${fmt(item.a.p90)} → ${fmt(item.b.p90)}`,"muted"));
      const peaks=node("div",undefined,"button-row");
      for(const key of ["a","b"]){
        const r=item[key];
        const go=node("button",key.toUpperCase()+" 峰值 "+fmt(r.peak,1));
        go.title=`第 ${r.row} 行第 ${r.col} 列与${r.neighbor==="left"?"左":"上"}邻格（零基）`;
        go.dataset.peak=key+"-"+k;
        go.onclick=()=>goToCell(s,toggle,r);
        peaks.append(go);
      }
      details.append(peaks);
    }
    root.append(node("p","比较共同有值的相邻格，数值为 A、B 各自的平均亮度跳变（0–255）。局部对比度和真实地形也会影响结果。","muted"),details);
    box.append(root);
  }
  async function second(s){
    s.spots?.reset();
    const ticket=++s.otherSeq;
    const book=s.other,layer=book?.layers.find(k=>k.id===el("layer-b").value);
    s.query++;
    s.second=null;s.stats=null;el("method").disabled=true;el("change-info").textContent="";
    if(s.point)defaultSide(s);
    const seamOption=el("method").querySelector('[value="seams"]');
    const switchOption=el("method").querySelector('[value="switches"]');
    switchOption.disabled=switchOption.hidden=true;
    seamOption.disabled=seamOption.hidden=true;
    el("method").value="swipe";draw(s);
    if(!book||!layer||!s.layer)return;
    const g=book.grids[layer.grid];
    if(g.proj!==s.grid.proj){notify("请在两个版本中选择相同月球投影的图层。",true);return;}
    const ready=()=>valid(s)&&s.comparing&&s.otherSeq===ticket;
    try{
      const info=await call(s,"inspect",base(book,layer),book);
      if(!ready())return;
      const peer={...base(book,layer),run:book.run};
      s.second={payload:peer,info,book,layer};
      const same=layer.type===s.layer.type&&layer.unit===s.layer.unit&&layer.sensor===s.layer.sensor;
      el("match").disabled=!same;el("match").checked=same;
      const choices=el("method").options;
      choices[2].disabled=choices[3].disabled=true;
      el("method").disabled=false;
      draw(s);
      el("change-info").textContent=s.layer.kind==="height_check"&&layer.kind==="height_check"?"核对光斑分组与共同有效样本…":"正在核对共同有效像元…";
      const result=await call(s,"compare",{...base(s.book,s.layer,s.band),peer});
      if(!ready())return;
      s.stats=result;
      if(s.point)pick(s,s.point);
      choices[2].disabled=false;choices[3].disabled=!result.numeric||!result.common;
      const box=el("change-info");box.replaceChildren();
      if(result.seams||result.spots){
        box.append(node("p","A · "+versionLabel(s.book)),node("p","B · "+versionLabel(book)));
        if(result.seams&&s.book.display_options&&book.display_options){
          const labels={source_review:"主景质量复核",guard_edges:"避让亮度突变",sun_guided:"光照择优",transition:"跨源过渡",halo_guard:"明暗带保护",seam_tone:"接缝引导",seam_pairs:"接缝两景复核"};
          for(const [key,label] of Object.entries(labels)){
            const a=s.book.display_options[key],b=book.display_options[key];
            if(a!==b)box.append(node("p",label+" · "+(a?"A 开启，B 关闭":"A 关闭，B 开启")));
          }
        }
      }
      box.append(node("p",`共同 ${fmt(result.common)} · 新增 ${fmt(result.gained)} · 失去 ${fmt(result.lost)} · 均缺 ${fmt(result.neither)} 格`));
      if(result.spots){
        s.spots.report(box,result.spots);
      }else if(result.spot_warning)box.append(node("p",result.spot_warning,"muted"));
      else if(result.seams){
        if(result.common&&result.switches){
          switchOption.disabled=switchOption.hidden=!result.switches.pairs.length;
          sourceReview(s,box,result.switches);
        }
        seamOption.disabled=seamOption.hidden=!result.seams.union.n;
        if(result.seams.union.n)seamReview(s,box,result.seams);
        else box.append(node("p","共同有效区内没有可对照的换源接缝。","muted"));
      }else if(result.numeric&&result.common)box.append(node("p",`B − A · 均值 ${fmt(result.bias,6)} · RMSE ${fmt(result.rmse,6)} ${unit(layer.unit)}`));
      else box.append(node("p",result.numeric?"无共同有效样本，不能做差。":"定量单位或类型不支持差分，可对比有值范围。","muted"));
      if(result.spot_warning)notify(result.spot_warning,true);
      else if(result.spots)notify("逐光斑对照按同轨、同一位置核对。栅格差分使用各格平均高差。");
      else notify(result.seams?"仅比较显示亮度变化，原始辐射值和绝对定位精度需单独核验。":"差值只统计共同有值区。两版本的差异不能代替独立精度检验。");
    }catch(e){
      if(ready()){
        if(!s.second)notify(e.message,true);
        else el("change-info").textContent=e.message;
      }
    }
  }
  async function compareVersion(s){
    s.spots?.reset();
    const key=++s.otherSeq,rid=el("run-b").value;
    s.second=s.other=s.stats=null;s.query++;
    el("method").disabled=true;
    if(s.point)defaultSide(s);
    el("layer-b").replaceChildren();
    el("change-info").textContent="读取所选版本…";
    draw(s);
    try{
      const book=rid===s.book.run?s.book:await call(s,"layers",{},{run:rid});
      if(!valid(s)||!s.comparing||key!==s.otherSeq)return;
      s.other=book;
      const selected=el("run-b").selectedOptions[0];
      if(selected&&["dom_fusion","height_check"].includes(book.mode)){
        const when=book.created?new Date(book.created).toLocaleString("zh-CN"):"";
        selected.textContent=versionLabel(book)+" · "+when;
      }
      const layers=book.layers.filter(k=>book.grids[k.grid].proj===s.grid.proj&&k.bands===1);
      for(const a of layers)el("layer-b").add(new Option((["dom_fusion","height_check"].includes(book.mode)?"":a.step+" · ")+a.title,a.id));
      if(!layers.length){el("change-info").textContent="该版本没有可对比的同投影标量图层。";return;}
      const candidates=layers.filter(a=>rid!==s.book.run||a.id!==s.layer.id);
      const rank=a=>{
        const g=book.grids[a.grid];
        const same=g.width===s.grid.width&&g.height===s.grid.height&&g.resolution_m===s.grid.resolution_m&&
          g.extent.every((v,i)=>v===s.grid.extent[i]);
        return (same?100:0)+(a.type===s.layer.type?20:0)+(a.unit===s.layer.unit?10:0)+
          (a.id===s.layer.id?8:0)+(a.role===s.layer.role?4:0)+(a.sensor===s.layer.sensor?1:0);
      };
      const companion=rid===s.book.run&&s.layer.role==="unadjusted"&&
        candidates.find(a=>a.step===s.layer.step&&a.role==="product");
      const other=companion||candidates.sort((a,b)=>rank(b)-rank(a))[0]||layers[0];
      el("layer-b").value=other.id;
      await second(s);
    }catch(e){if(valid(s)&&key===s.otherSeq)notify(e.message,true);}
  }
  function compare(s,on){
    if(!s?.layer)return;
    s.xy?.leave();s.query++;s.otherSeq++;s.comparing=on;
    if(s.flag){stopSeek(s);el("flag-tools").hidden=on;}
    s.spots?.reset();
    resetReadings();el("compare").hidden=!on;
    press(el("versus"),on);
    if(on){
      s.terrain?.reset();s.hideIssues?.();
      sidebar("right",true);el("right").scrollTop=0;
      el("run-b").replaceChildren(...[...$("prod-runs").options].map(a=>new Option((a.value===s.book.run?"当前 · ":"")+a.value.slice(0,8)+" · "+a.text,a.value)));
      el("run-b").value=s.initialPeer||s.book.run;
      if(!el("run-b").value&&s.initialPeer)el("run-b").add(new Option("父版 · "+s.initialPeer.slice(0,8),s.initialPeer,true,true));
      s.initialPeer=null;compareVersion(s);
    }else{
      s.second=s.stats=null;draw(s);
      if(s.point)pick(s,s.point);
    }
  }
  el("versus").onclick=()=>compare(state,!state.comparing);
  el("method").onchange=()=>{
    draw(state);
    if(el("method").value==="spots")notify("光斑标记显示各分区内所选方向的极值。点选标记查看同一光斑的两版高差。");
    else if(el("method").value==="switches")notify("橙色换为 NAC，紫色换为 ShadowCam，蓝色为同传感器换景，绿色待核验。缩小时优先显示跨传感器变化，点选可查原格。");
    else if(el("method").value==="seams")notify("蓝色为 A 独有，橙色为 B 新增，紫色为两版保留的接缝。点选可核对两版主来源。");
    if(el("method").value==="changes")notify("蓝色为 A 独有，绿色为 B 新增，紫色为共同有值，深色为均缺测。");
  };
  el("run-b").onchange=()=>compareVersion(state);el("layer-b").onchange=()=>second(state);
  el("match").onchange=()=>draw(state);
  el("divider").oninput=()=>{
    el("split").style.left=el("divider").value+"%";
    state?.images[1]?.changed();
  };
  function layers(s){
    const root=el("layers"),term=el("search").value.trim().toLowerCase();
    root.replaceChildren();
    let lastStep;
    for(const a of s.book.layers){
      if(term&&![a.title,a.name,a.id,a.step_title].join(" ").toLowerCase().includes(term))continue;
      if(lastStep!==a.step){
        if(a.title!==a.step_title)root.append(node("h4",a.step_title));
        lastStep=a.step;
      }
      const choose=node("button",a.title);
      choose.title=a.name+" · "+unit(a.unit);choose.dataset.layer=a.id;
      choose.setAttribute("aria-current",String(a===s.layer));choose.onclick=()=>select(s,a);
      root.append(choose);
    }
    if(!root.children.length)root.append(node("p","无匹配图层。","muted"));
  }
  el("search").oninput=()=>{if(state?.book)layers(state);};
  function range(s,values){
    s.range=values;el("low").value=values[0];el("high").value=values[1];draw(s);
  }
  el("apply").onclick=()=>{
    const bounds=[el("low").valueAsNumber,el("high").valueAsNumber];
    if(!bounds.every(Number.isFinite)||bounds[0]>=bounds[1])return notify("请输入有效范围，下限需小于上限。",true);
    range(state,bounds);
  };
  el("auto").onclick=()=>range(state,state.preset.range);
  for(const key of ["style","az","sun"])el(key).onchange=()=>{
    if(!el("az").checkValidity()||!el("sun").checkValidity())return notify("请核对光源方位与高度。",true);
    draw(state);
    if(el("style").value==="shade")notify("山体阴影仅模拟指定光源的明暗，不能用于实测光照判定。");
  };
  el("band").onchange=()=>select(state,state.layer,+el("band").value);
  function stopSeek(s){
    if(!s?.flag?.search)return;
    s.flag.search.abort();
    s.flag.search=null;
    el("flag-stop").hidden=true;
    el("flag-prev").disabled=el("flag-next").disabled=false;
    el("flag-found").textContent="已停止查找";
  }
  function flagControls(s,a){
    const menu=el("flag-filter");
    menu.replaceChildren(new Option("全部标记","0"));
    const entries=Object.entries(a.bits);
    const group=Number(a.attention||0);
    if(group&&!a.bits[group])menu.add(new Option("仅待复查位置",String(group)));
    for(const [bit,label] of entries){
      const count=a.bit_counts?.[bit];
      const item=new Option(label+(count!=null?" · "+fmt(count)+" 格":""),bit);
      item.disabled=count===0;
      menu.add(item);
    }
    const background=a.kind==="dom_fusion"&&s.book.layers.find(b=>b.step===a.step&&b.grid===a.grid&&b.role==="product");
    const flag=s.flag={background,mask:group,index:null};
    menu.value=String(group);
    el("flag-overlay").checked=!!background;
    el("flag-over").hidden=!background;
    el("flag-found").textContent=group?"已选需复查的位置，点「下一处」定位。":"按行列逐格定位，支持逆向查找。";
    menu.onchange=()=>{
      if(!valid(s)||s.flag!==flag)return;
      stopSeek(s);flag.index=null;flag.mask=+menu.value;
      el("flag-found").textContent="点「下一处」定位首个符合的像元。";
      tool(s,"point");draw(s);
    };
    el("flag-overlay").onchange=()=>{if(valid(s)&&s.flag===flag)draw(s);};
  }
  function locationForm(show){
    const s=state;
    if(show){
      if(!valid(s)||!s.grid||!s.preset)return;
      const g=s.grid,p=s.point;
      const coords=p?[Math.floor((g.extent[3]-p[1])/g.resolution_m),Math.floor((p[0]-g.extent[0])/g.resolution_m)]:[];
      for(const [i,id] of ["row","column"].entries()){
        const field=el(id),limit=(i?g.width:g.height)-1;
        field.max=String(limit);field.placeholder="0–"+limit;
        field.value=coords[i]??"";
      }
    }
    el("coordinate").hidden=el("jump").hidden=show;
    el("jump").setAttribute("aria-expanded",String(show));
    el("location").hidden=!show;
    s?.map?.updateSize();
    if(show){el("row").focus();el("row").select();}
  }
  function locateCell(s,row,column){
    const g=s.grid,res=g.resolution_m;
    const xy=[g.extent[0]+(column+.5)*res,g.extent[3]-(row+.5)*res];
    if(s.flag){
      s.flag.index=row*g.width+column;
      el("flag-found").textContent="第 "+fmt(row)+" 行 · 第 "+fmt(column)+" 列（从 0 起）";
    }
    const view=s.map.getView();view.setCenter(xy);
    view.setResolution(Math.min(view.getResolution(),res/4));
    return pick(s,xy);
  }
  el("jump").onclick=()=>{
    if(state?.pickHook){notify(state.drawingSeam?"请先完成边界或取消绘制，再定位行列。":"请先取消框选，再定位行列。",true);return;}
    locationForm(true);
  };
  el("location").oninput=()=>{
    if(el("message").classList.contains("error")&&/^[行列]号需填写/.test(el("message").textContent))notify("");
  };
  el("abort-jump").onclick=()=>{locationForm(false);el("jump").focus();};
  el("location").onkeydown=e=>{
    if(e.key==="Escape"){e.preventDefault();e.stopPropagation();el("abort-jump").click();}
  };
  el("location").onsubmit=e=>{
    e.preventDefault();
    const s=state;
    if(!valid(s)||!s.grid||!s.preset||el("location").hidden)return;
    if(s.pickHook){notify(s.drawingSeam?"请先完成边界或取消绘制，再定位行列。":"请先取消框选，再定位行列。",true);return;}
    for(const id of ["row","column"]){
      const input=el(id);
      if(!input.validity.valid||!Number.isInteger(input.valueAsNumber)){
        notify((id==="row"?"行":"列")+"号需填写 0 到 "+input.max+" 之间的整数。",true);
        input.focus();return;
      }
    }
    const row=el("row").valueAsNumber,column=el("column").valueAsNumber;
    stopSeek(s);locationForm(false);
    el("map").focus({preventScroll:true});
    locateCell(s,row,column);
  };
  async function flagSeek(reverse){
    const s=state,flag=s?.flag;
    if(!valid(s)||!flag||flag.search||s.comparing)return;
    tool(s,"point");
    const search=flag.search=new AbortController(),query=s.query;
    const current=()=>valid(s)&&flag===s.flag&&flag.search===search;
    const total=s.grid.width*s.grid.height,output=el("flag-found");
    let cursor=flag.index==null?(reverse?total-1:0):flag.index+(reverse?-1:1);
    el("flag-prev").disabled=el("flag-next").disabled=true;
    el("flag-stop").hidden=false;
    try{
      while(cursor>=0&&cursor<total){
        output.textContent="正在查找 · 第 "+fmt(Math.floor(cursor/s.grid.width))+" 行";
        const item=await call(s,"flag_seek",{...base(s.book,s.layer,s.band),flag_mask:flag.mask,reverse,cursor},s.book,search.signal);
        if(!current())return;
        if(query!==s.query){output.textContent="查找已停止";return;}
        if(item.column!=null){
          await locateCell(s,item.row,item.column);return;
        }
        if(item.cursor==null)break;
        cursor=item.cursor;
      }
      output.textContent=flag.index==null?"本图没有符合的标记。":"已到"+(reverse?"开头":"末尾")+"，再次点击从另一端查找。";
      flag.index=null;
    }catch(e){
      if(current()&&!search.signal.aborted)output.textContent=e.message;
    }finally{
      if(current()){
        flag.search=null;el("flag-stop").hidden=true;
        el("flag-prev").disabled=el("flag-next").disabled=false;
      }
    }
  }
  el("flag-next").onclick=()=>flagSeek(false);
  el("flag-prev").onclick=()=>flagSeek(true);
  el("flag-stop").onclick=()=>stopSeek(state);

  async function select(s,a,band=1){
    if(!valid(s))return;
    const seq=++s.seq;
    stopSeek(s);s.flag=null;el("flag-tools").hidden=true;
    locationForm(false);el("jump").disabled=true;
    el("flag-filter").replaceChildren();el("map").setAttribute("aria-busy","true");
    el("export").disabled=true;el("xy").hidden=true;
    s.spots?.reset();s.xy?.leave();s.terrain?.close();s.hideIssues?.();
    s.otherSeq++;s.query++;
    s.preset=s.second=s.stats=null;
    releaseLayers(s);
    const first=!s.grid||s.grid.proj!==s.book.grids[a.grid].proj;
    const xy=s.point;
    s.layer=a;s.band=band;
    el("map-label").textContent="";
    el("style").value="values";
    el("readout").replaceChildren();
    el("coordinate").textContent="";
    for(const button of el("layers").querySelectorAll("button"))button.setAttribute("aria-current",String(a.id===button.dataset.layer));
    notify("核对原始文件、月球坐标与网格…");
    try{
      const info=await call(s,"inspect",base(s.book,a,band));
      if(!active(s,seq))return;
      s.preset=info;s.range=info.range;
      createMap(s,s.book.grids[a.grid]);
      el("band-label").hidden=info.bands.length<2;
      el("band").replaceChildren(...info.bands.map((name,i)=>new Option(name,i+1)));
      el("band").value=band;
      el("grid").textContent=`${s.grid.width} × ${s.grid.height} · ${fmt(s.grid.resolution_m,4)} m/像元 · ${a.type==="elevation"?"高程 / m":unit(a.unit)} · ${s.grid.name.includes("North")?"月球北极":s.grid.name.includes("South")?"月球南极":"月球等距圆柱"}`;
      if(a.type==="flags")flagControls(s,a);
      tool(s,"point");range(s,info.range);
      if(first)fit(s);
      if(s.comparing)compareVersion(s);
      if(xy&&!first&&ol.extent.containsCoordinate(s.grid.extent,xy))pick(s,xy);
      s.terrain?.attach(a);
      if(s.layerHook)s.layerHook(a);
      s.xy?.available(a);
      el("export").disabled=!s.book.layers.some(l=>l.step===a.step&&l.role==="product");
      el("export").onclick=()=>window.resultDelivery.show(s.run,a.step,s.book);
    }catch(e){if(active(s,seq))notify(e.message,true);}
    finally{if(active(s,seq))el("map").setAttribute("aria-busy","false");}
  }
  async function show(run,id,issues=false,peer=null){
    close();
    const s=state={run,task:run.task_id,seq:0,query:0,otherSeq:0,tileSeq:0,
      control:new AbortController(),urls:new Set(),pending:new Set(),images:[],points:[],tool:"point",comparing:false};
    for(const k of ["layers","map","map-label","readout","grid","coordinate","change-info"])el(k).replaceChildren();
    locationForm(false);el("jump").disabled=true;
    el("flag-tools").hidden=true;el("flag-filter").replaceChildren();
    el("search").value="";
    el("run").textContent=`${run.title} · 版本 ${run.revision} · ${run.id.slice(0,8)}`;
    el("title").textContent="查看成果";
    for(const k of ["split","profile","compare","band-label","sunlight","issue-panel"])el(k).hidden=true;
    el("stretch").open=false;
    press(el("versus"),false);press(el("point"),true);press(el("line"),false);
    sidebar("left",true);sidebar("right",true);el("right").scrollTop=el("left").scrollTop=0;
    dialog.showModal();notify("正在核对本次运行…");
    try{
      const book=await call(s,"layers");
      if(!valid(s))return;
      s.book=book;
      if(!book.layers.length)throw Error("该运行暂无已核验且可定位的月球栅格。");
      const tools={valid,call,base,el,notify,press,draw,pick,select,sidebar,compare,tool,fmt,features,download};
      s.spots=window.resultSpots?.install(s,tools);
      s.terrain=window.resultTerrain?.install(s,tools);
      window.resultIssues?.install(s,tools);
      window.resultRework?.install(s,tools);
      s.xy=window.resultPlanar?.install(s,tools);
      layers(s);
      await select(s,book.layers.find(l=>l.id===id)||book.layers[0]);
      el("layers").querySelector('[aria-current="true"]')?.scrollIntoView({block:"nearest"});
      if(issues&&valid(s)&&s.preset)el("gaps").click();
      if(peer&&valid(s)&&s.preset){s.initialPeer=peer;compare(s,true);}
    }catch(e){if(valid(s))notify(e.message,true);}
  }
  function action(run,step,root){
    if(!["dem","ortho","geometry","mosaic","reference","terrain_pair","dom_fusion","height_check"].includes(step.kind))return;
    window.resultRework?.report(run,step,root);
    window.resultRefresh?.report(run,step,root);
    const b=node("button","查看成果","rv-open");
    b.dataset.view=step.id;b.onclick=()=>show(run,step.id+"/product");root.append(b);
    const q=node("button",step.kind==="height_check"?"定位未检区":"定位缺口","rv-open");
    q.dataset.issues=step.id;q.onclick=()=>show(run,step.id+"/product",true);root.append(q);
    if(step.kind==="height_check"){
      const others=[...$("prod-runs").options].filter(o=>o.value!==run.id&&o.dataset.title===run.title&&o.dataset.status==="succeeded");
      if(others.length){
        const select=node("select");
        select.setAttribute("aria-label","相同检验用途的对照版本");
        for(const o of others)select.add(new Option(o.value.slice(0,8)+" · "+o.text,o.value));
        const compareSpots=node("button","同点对照","rv-open");
        compareSpots.dataset.spots=step.id;
        compareSpots.title="核对同一组激光光斑的两版高差";
        compareSpots.onclick=()=>show(run,step.id+"/product",false,select.value);
        const tools=node("div",undefined,"rv-spot-revisions");
        if(run.snapshot.upstream?.id)tools.append(node("span","当前 DEM "+run.snapshot.upstream.id.slice(0,8)));
        tools.append(node("span","对照版本"),select,compareSpots);root.append(tools);
      }
    }
    const exportQA=node("button","导出质检","rv-open");
    exportQA.dataset.delivery=step.id;
    exportQA.onclick=()=>window.resultDelivery.show(run,step.id);root.append(exportQA);
  }
  window.resultView={action,show,close};
})();
