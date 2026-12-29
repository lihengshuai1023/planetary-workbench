"use strict";
(() => {
  const el=id=>$("rv-"+id),dialog=el("dialog");
  const runLabel=option=>option.text.includes(option.value.slice(0,8))?option.text:option.value.slice(0,8)+" · "+option.text;
  const fmt=(v,n=3)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumFractionDigits:n}):"—";
  const number=v=>Number.isFinite(v)?Number(v.toPrecision(8)).toString():"缺测";
  const unit=k=>({radiance:"辐亮度",iof:"I/F",display:"显示值",relative:"相对值",m:"m",px:"像元",
    count:"次",bits:"位标记",code:"编号",degree:"°",unknown:"单位未知",declared_ortho:"声明的正射值"}[k]||k);
  const press=(c,on)=>c.setAttribute("aria-pressed",on?"true":"false");
  let state=null;
  const valid=s=>s&&s===state&&current?.id===s.task&&dialog.open;
  const active=(s,t)=>valid(s)&&s.seq===t;
  function notify(text,error=false,field=""){
    el("message").textContent=text;el("message").classList.toggle("error",error);
    el("message").dataset.field=field;
  }
  function clearHint(field){
    if(el("message").dataset.field===field)notify("");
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
    // 关窗后旧查找的 finally 不再更新共用控件，此处同时恢复上一处和下一处。
    stopSeek(s);s.control.abort();
    s.terrain?.close();s.xy?.leave();s.cleanup?.();
    if(s.map){s.map.setTarget(null);s.map.dispose();}
    if(dialog.open)dialog.close();
  }
  const canClose=()=>!state?.xy||state.xy.canClose();
  el("close").onclick=()=>{if(canClose())close();};
  dialog.oncancel=event=>{if(!canClose())event.preventDefault();};
  // 显式关闭后，迟到的 close 事件不得再关闭刚从运行列表打开的独立交付窗口。
  dialog.onclose=()=>{if(state&&!dialog.open)close();};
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
    for(const frame of [bounds,s.impactWindow,s.meshWindow]){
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
    let drag=null;
    map.addInteraction(new ol.interaction.Pointer({
      handleDownEvent(ev){
        drag=ev.originalEvent.button===0&&s.drawingSeam&&s.seamDrag?.(ev.pixel,map);
        return !!drag;
      },
      handleDragEvent(ev){if(drag)drag(ev.coordinate,false);},
      handleUpEvent(ev){
        if(drag)drag(ev.coordinate,true,ev.originalEvent.type==="pointercancel");
        drag=null;return false;
      }
    }));
    map.on("singleclick",ev=>{if(s.drawingSeam||!s.spots?.click(ev))pick(s,ev.coordinate);});
    map.on("pointermove",ev=>{
      if(!valid(s)||!s.ready||!s.grid)return;
      const [x,y]=ev.coordinate,g=s.xy?.peer()?.grid||s.grid;
      const c=Math.floor((x-g.extent[0])/g.resolution_m),r=Math.floor((g.extent[3]-y)/g.resolution_m);
      el("coordinate").textContent=`X ${fmt(x,2)} · Y ${fmt(y,2)} m${c<0||r<0||c>=g.width||r>=g.height?" · 图幅外":" · 行 "+r+" 列 "+c}`;
    });
    map.on("moveend",()=>{if(valid(s)&&s.map===map){drawGuide(s);s.terrain?.moved();}});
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
    if(mode==="slope"){palette="heat";range=[0,90];}
    if(mode==="shade"){palette="grey";range=[0,255];}
    if(mode==="aspect"){palette="aspect";range=[0,360];}
    el("sunlight").hidden=mode!=="shade";
    const method=s.comparing&&s.second?el("method").value:null;
    el("split").hidden=el("divider").hidden=method!=="swipe";
    el("stretch").hidden=mode!=="values"||["category","flags"].includes(layer.type);
    el("style-label").hidden=s.comparing||layer.type!=="elevation";
    // 仅模拟阴影需要光照角。编辑中的空值或越界值不应阻止原图或对照图加载。
    const config={...base(s.book,layer,s.band),mode,palette,range};
    if(mode==="shade")Object.assign(config,s.light);
    else{
      el("az").value=s.light.azimuth;el("sun").value=s.light.sun;
      clearHint("light");
    }
    if(el("stretch").hidden)clearHint("range");
    const names=[productTitle(layer)];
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
      names.splice(0,1,"色带 · B 版格内平均高差（米）");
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
        const {background,backgroundRange}=s.flag;
        newTile(s,s.book,background,{...base(s.book,background),mode:"values",palette:"grey",range:backgroundRange});
        newTile(s,s.book,layer,config,false,true);
      }else newTile(s,s.book,layer,config);
      if(method){
        const p=s.second;
        const same=el("match").checked;
        const display={palette:same?palette:p.info.palette,range:same?range:p.info.range};
        const item=p.cross?
          newTile(s,s.book,layer,{...base(s.book,layer,s.band),mode:"mapped",peer:p.payload,...display},true):
          newTile(s,p.book,p.layer,{...base(p.book,p.layer),mode:"values",...display},true);
        const label=productTitle(p.layer);
        const equal=label===names[0];
        const [a,b]=equal?versionTags(s.book,p.book):[names[0],label];
        const caption=equal?names[0]+" · ":"";
        if(method==="blink"){
          const show=()=>caption+(item.getVisible()?"B "+b:"A "+a);
          names[0]=show();
          s.timer=setInterval(()=>{
            if(!valid(s))return;
            item.setVisible(!item.getVisible());
            el("map-label").replaceChildren(node("span",show()));
          },900);
        }else if(equal&&s.book.run===p.book.run)names[0]="A / B · "+label;
        else names[0]=caption+"A "+a+" / B "+b;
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
      el("min").textContent=config.flag_overlay?(layer.role==="contributors"?"镶嵌图":"判读图"):"未选中";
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
    if(a.kind==="mosaic")root.append(node("p",a.role==="contributors"?"每个波段最多列出 15 景。可筛选某景的贡献区域，点选会列出全部波段的实际来源。":s.book.layers.some(b=>b.step===a.step&&b.role==="contributors")?"点选查看实际参与镶嵌的影像及权重。覆盖景数包括有值但未采用的影像。":"这次运行只保存了覆盖景数，无法追溯每格来源。","muted"));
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
    root.replaceChildren(node("h3",s.comparing&&s.second?"A 版原值与来源":"原值与来源"));
    root.append(node("p",response.inside?infoText(top):"出图范围外","rv-value"),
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
    const tools=node("div",undefined,"rv-cell-actions");
    if(response.adjacent){
      const {row,column,delta_m}=response.adjacent;
      root.append(node("p",`相邻最大高差 ${fmt(Math.abs(delta_m),2)} m`));
      const other=node("button","查邻格");
      other.title=`第 ${row} 行第 ${column} 列 · 邻格减本格 ${fmt(delta_m,3)} m`;
      other.onclick=()=>pick(s,[s.grid.extent[0]+(column+.5)*s.grid.resolution_m,
        s.grid.extent[3]-(row+.5)*s.grid.resolution_m]);
      tools.append(other);
      if(Math.abs(delta_m)>3*s.grid.resolution_m)root.append(node("p","相邻起伏较大，建议核查原始落点和交会误差。","muted"));
    }
    if(!s.issues&&s.layer.kind==="dem"&&s.layer.role==="product"&&
       !s.comparing&&!rest.some(v=>v.role==="direct_count")){
      const locate=node("button","核查点云落点");
      locate.title="根据已保存的 ASP 点云复算格内落点数，并标出全图缺口和风险。";
      locate.onclick=()=>el("gaps").click();tools.append(locate);
    }
    if(tools.childElementCount)root.append(tools);
    const list=node("dl");
    if("slope" in response)list.append(node("dt","坡度"),node("dd",response.slope==null?"待核验":fmt(response.slope,2)+"°"),
      node("dt","坡向"),node("dd",response.aspect==null?"未定义":fmt(response.aspect,2)+"°"));
    for(const value of rest){
      if(value.role==="contributors"||(value.role==="weights"&&!value.value))continue;
      const dt=node("dt",value.role==="weights"?value.label:value.title),dd=node("dd",infoText(value));
      dt.title=value.id+" · "+value.sha256;
      list.append(dt,dd);
    }
    root.append(list);
    if(s.book.camera_ids?.length){
      const action=s.book.mode==="dom_fusion"?"检查接缝时可回到原正射组。":"逐对复核可回到原组。";
      root.append(node("p","分组相机版本 "+s.book.camera_ids.map(k=>k.slice(0,12)).join("、")+" · "+action,"muted"));
    }else if(s.book.camera?.id){
      root.append(node("p","相机版本 "+s.book.camera.id.slice(0,12),"muted"));
      if(window.cameraChange?.supported(s.run)){
        const change=node("button","更换相机 · 预演重算","rv-open");
        change.type="button";change.onclick=()=>window.cameraChange.open(s.run,true);
        root.append(change);
      }
    }
    if(s.layer.kind==="mosaic"){
      const m=response.mosaic;
      if(!m)root.append(node("p","这次运行只保存了覆盖景数，无法追溯每格来源。","muted"));
      else if(m.inputs.length){
        const rule=m.blend==="first"?"按顺序取首景":"等权均值";
        root.append(node("h3",`实际贡献 ${m.inputs.length} / ${m.available} 景 · ${rule}`));
        const names=node("dl");
        for(const src of m.inputs)names.append(node("dt",src.label),node("dd",fmt(src.weight*100,3)+"%"));
        root.append(names);
      }else root.append(node("p","该格没有可用输入。","muted"));
    }
    if(s.layer.kind==="dom_fusion")root.append(node("p",s.layer.role==="coarse"?"精修前的单景择优结果，按精修前来源查值。":"分源图保留各自单位。频带权重仅用于最终显示图。","muted"));
    if(s.layer.kind==="height_check")root.append(node("p","高差为 DEM 减参照点高程，来源和独立性见本次检验记录。","muted"));
    if(s.layer.type==="elevation")root.append(node("p","高程相对半径 1,737,400 米月球球面。坡向从当地真北顺时针计算。","muted"));
    if(s.layer.kind==="dom_fusion"&&s.layer.role==="weights")root.append(node("p","当前波段 "+top.label));
    if(s.comparing&&response.peerProblem){
      const card=el("compared-values");
      const text="B · "+response.peerProblem+"，此处无法做差。";
      card.append(node("p","A · "+infoText(top)),node("p",text));card.hidden=false;
      root.prepend(node("p",text));
    }else if(s.comparing&&response.b){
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
      if("aligned_b" in response){
        const text=response.delta==null?"该格缺少共同有效支撑，无法做差":
          "B 对齐至 A 格网 "+fmt(response.aligned_b,6)+" · B − A "+fmt(response.delta,6)+" "+unit(s.layer.unit);
        card.append(node("p",text));root.prepend(node("p",text));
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
    return a.href;
  }
  function orderDifferences(title,render){
    const sort=node("select");
    sort.setAttribute("aria-label",title+"排序");
    for(const [key,label] of Object.entries({default:"原顺序",lost:"失去覆盖最多",gained:"新增覆盖最多",peak:"绝对差最大",rmse:"RMSE 最大"})){
      sort.add(new Option(label,key));
    }
    sort.onchange=render;
    return sort;
  }
  function rankedDifferences(items,key,metric=x=>x){
    const score=item=>{
      const r=metric(item);
      if(key==="peak")return r.peak?Math.abs(r.peak.delta):-1;
      return r[key]??-1;
    };
    return key==="default"?items:[...items].sort((a,b)=>score(b)-score(a));
  }
  // Pin references rather than raster copies. Restoring a group never starts
  // a full-grid calculation; joint statistics require a separate click.
  const seriesKey=b=>JSON.stringify([b.run,b.layer,b.band]);
  const seriesRef=({run,layer,band,version,sha256})=>({run,layer,band,version,sha256});
  function productTitle(a){
    if(a.id==="dem/product"&&a.title==="DEM 与交会误差栅格")return "高程 DEM";
    if(a.id==="mosaic/product"&&a.title==="正射镶嵌与重叠统计")return "正射 DOM";
    return a.title;
  }
  function versionTags(a,b){
    const labels=[a,b].map(book=>Array.from($("prod-runs").options).find(o=>o.value===book.run)?.dataset);
    const methods=labels.map(o=>o?.method);
    if(methods.every(Boolean)){
      if(labels.every(o=>o.adjustment)&&labels[0].adjustment!==labels[1].adjustment)
        return labels.map(o=>o.method+" · "+o.adjustment);
      if(methods[0]!==methods[1])return methods;
    }
    return [a.run.slice(0,8),b.run.slice(0,8)];
  }
  function layerLabel(a){
    const step=a.step_title;
    if(!step||step===a.title||a.title.startsWith(step))return productTitle(a);
    return step.startsWith(a.title)?step:a.title+" · "+step;
  }
  function peerLabel(s,b){
    const book=b.run===s.book.run?s.book:s.other;
    const layer=book?.run===b.run&&book.version===b.version&&book.layers.find(a=>a.id===b.layer);
    const labels=s.differences.labels,key=seriesKey(b);
    if(layer)labels.set(key,layerLabel(layer));
    return b.run.slice(0,8)+" · "+(labels.get(key)||b.layer);
  }
  function seriesChanges(result,s,data,peers,jump){
    if(!data.pairs?.length)return;
    const u=unit(s.layer.unit);
    result.append(node("h4","每版相对 A 的变化"),node("p",
      "按 A 的出图范围 "+fmt(data.anchor_area)+" 个格心逐版比较，排除内环。B 范围外或重采样支撑不全时列作不可评估。"+
      (s.layer.type==="count"?"计数为零仍是有效数值。":"")+"各版样本可能不同。","muted"));
    for(const [i,t] of data.pairs.entries()){
      const b=peers[i],block=node("details");
      block.append(node("summary",`B${i+1} · ${peerLabel(s,b)} · 新增 ${fmt(t.gained)} · 失去 ${fmt(t.lost)}`));
      block.append(node("p",`双方有值 ${fmt(t.common)} 格 · 均缺测 ${fmt(t.neither)} · 不可评估 ${fmt(t.unassessed)}（B 范围外 ${fmt(t.outside_b)}，支撑不全 ${fmt(t.unsupported)}）`));
      const metric=(title,r)=>r.common?
        `${title} ${fmt(r.common)} 格 · B − A 均值 ${fmt(r.bias,5)} · RMSE ${fmt(r.rmse,5)} · MAE ${fmt(r.mae,5)} ${u}`:
        title+"无可计算差值的格子。";
      block.append(node("p",metric("本组共同有值",t)));
      if(t.sources){
        block.append(node("p",metric("双方确认未补缺",t.unfilled)));
        for(const [k,label] of [["a","A"],["b","B"],["gained","新增"],["lost","失去"]]){
          if((k==="lost"||k==="gained")&&!t[k])continue;
          const source=t.sources[k];
          const text=[["unfilled","未补缺"],["lola","LOLA 补缺"],["interpolation","插值"],
            ["reviewed","人工采纳"],["reference","参考面"],["unknown","来源未知"]]
            .filter(([key])=>source[key]).map(([key,name])=>name+" "+fmt(source[key])).join(" · ");
          if(text)block.append(node("p",label+" 有值格 · "+text));
        }
        block.append(node("p","补缺不增加立体实测支撑。重采样格可涉及多种来源，不能直接相加。","muted"));
      }
      for(const [k,label] of [["peak","最大绝对差"],["gained","新增"],["lost","失去"],["neither","均缺测"],
        ["unassessed","不可评估"],["lola_a","A 的 LOLA 补缺"],["lola_b","B 的 LOLA 补缺"]]){
        const site=k==="peak"?t.peak:t.sites?.[k];
        if(!site)continue;
        const btn=node("button","定位"+label+(k==="peak"?" "+fmt(Math.abs(site.delta),5)+" "+u:"示例"));
        btn.type="button";btn.title="A · 零基行 "+site.row+"，列 "+site.column;
        btn.onclick=()=>jump(b,site);
        block.append(btn);
      }
      result.append(block);
    }
  }
  function restorePanel(s){
    el("series-store")?.remove();
    if(!s.layer||s.layer.kind==="height_check"||!s.preset)return;
    const a=s.layer;
    if(!(["count","metric","residual","elevation"].includes(a.type)&&a.role!=="weights"||
         a.type==="image"&&["iof","radiance"].includes(a.unit)&&["nac","shadowcam"].includes(a.sensor)))return;
    const anchor={...base(s.book,s.layer,s.band),run:s.book.run,sha256:s.layer.sha256};
    const key=JSON.stringify(anchor);
    if(s.differences?.key!==key)s.differences={key,records:new Map(),labels:new Map(),sort:"default"};
    const state=s.differences;
    const box=node("details"),title=node("summary"),list=node("div"),result=node("div"),hint=node("p","","muted");
    box.id="rv-series-store";
    const restore=node("button","恢复对照组"),save=node("button","保存对照组"),calc=node("button","统计逐版变化与全组共同有值格");
    for(const b of [save,restore,calc])b.type="button";
    box.append(title,node("p","固定 A 图层，最多对照 12 项。计算后点保存可一并记录统计，重开时核对版本再恢复。","muted"),
      restore,save,list,calc,hint,result);
    el("change-info").before(box);
    const active=()=>valid(s)&&state===s.differences&&s.comparing&&box.isConnected;
    const refs=()=>[...state.records.values()].map(item=>seriesRef(item.b));
    const peersKey=()=>JSON.stringify(refs());
    function update(keepStats=false){
      if(!active())return;
      if(!keepStats){result.replaceChildren();hint.textContent="";}
      const n=state.records.size;
      title.textContent="保存与恢复对照组"+(n?" · "+n+" 项":"");
      save.textContent=n?"保存对照组":"清除本图层已存对照";
      calc.disabled=!n;
      list.replaceChildren();
      const remove=k=>{state.records.delete(k);update();state.redraw?.();};
      for(const [k,{b,cells}] of state.records){
        const row=node("div",undefined,"rv-summary-actions"),view=node("button",peerLabel(s,b)+
          (cells?"":" · 待重算")),drop=node("button","移出");
        view.title=b.run+" · "+b.layer;
        view.type=drop.type="button";
        view.onclick=()=>{
          el("run-b").value=b.run;
          if(!el("run-b").value){notify("找不到已存版本，请先核对运行记录。",true);return;}
          compareVersion(s,b);
        };
        drop.onclick=()=>remove(k);row.append(view,drop);list.append(row);
      }
    }
    state.update=update;
    async function act(op){
      if(!active())return;
      let peers=refs(),savedKey=peersKey();
      if(op==="save"&&!confirm(peers.length?"保存当前对照组并替换此 A 图层上次保存的组合？":"清除本图层保存的对照组？原始成果将保留。"))return;
      const args=base(s.book,s.layer,s.band);
      if(op!=="read")args.peers=peers;
      save.disabled=restore.disabled=calc.disabled=true;
      hint.textContent=op==="compare"?"正在按 A 格网逐块核对所有版本的共同有效区…":"正在核对记录…";
      hint.className="muted";if(op!=="save")result.replaceChildren();
      try{
        let data=await call(s,"series_"+op,args);
        if(!active())return;
        if(peersKey()!==savedKey){hint.textContent="操作时组合已变，请重新核对。";return;}
        if(op==="read"){
          if(!data.peers.length){hint.textContent="该任务的本版 A 图层尚无保存记录。";return;}
          if(peers.length&&!confirm("恢复将替换当前对照列表。继续吗？")){hint.textContent="已保留当前组合。";return;}
          const old=state.records;
          state.records=new Map(data.peers.map(b=>{
            const k=seriesKey(b),entry=old.get(k);
            return [k,!data.stale&&entry&&entry.b.sha256===b.sha256&&entry.b.version===b.version?entry:{b}];
          }));
          update();state.redraw?.();
          if(!data.result){
            hint.textContent=data.stale?"已恢复编号，但运行状态、样本或统计依据已变化。请核对原图层，移除失效版本后重新计算。":
              "已恢复编号，尚无保存的统计。点计算后可再次保存。";
            if(data.stale)hint.className="error";
            return;
          }
          peers=refs();savedKey=peersKey();
          data={...data.result,calculated:data.calculated};
        }
        if(op==="save")hint.textContent=peers.length?"已保存 "+peers.length+" 项"+(data.calculated?"及已算统计。":"的编号。若需保存统计，请计算后再次保存。")+
          "可在本步骤的质检交付中选择该对照组。":"本图层对照组已清除。";
        else{
          hint.textContent=(data.calculated?(op==="read"?"已恢复 ":"已按当前版本重算 ")+new Date(data.calculated).toLocaleString("zh-CN")+" 的统计。":"")+
            "出图范围交集 "+fmt(data.area)+" 格 · 全部有值 "+fmt(data.common)+" 格。"+
            (data.common?"全组 B − A 使用同一批格，差值不代表独立精度。":"全组没有共同样本，仍可逐版检查。");
          if(data.common)for(const [i,t] of data.results.entries()){
            const p=peers[i];
            result.append(node("p",p.run.slice(0,8)+" · "+p.layer+" · 均值 "+fmt(t.bias,5)+" · RMSE "+fmt(t.rmse,5)+" · MAE "+fmt(t.mae,5)+" "+unit(s.layer.unit)));
          }
          seriesChanges(result,s,data,peers,async(b,site)=>{
            const current=()=>active()&&savedKey===peersKey();
            const matches=()=>s.second?.book.run===b.run&&s.second.book.version===b.version&&
              s.second.layer.id===b.layer&&s.second.layer.sha256===b.sha256&&s.second.payload.band===b.band;
            if(!current())return;
            if(!matches()){
              el("run-b").value=b.run;
              if(!el("run-b").value)return notify("该对照版本已不可用，请重新选择。",true);
              await compareVersion(s,b);
            }
            if(!current()||!matches())return;
            tool(s,"point");
            s.map.getView().setCenter(site.point);
            s.map.getView().setResolution(s.grid.resolution_m/3);
            pick(s,site.point);
          });
          if(data.versions){
            const info=node("details"),weights=data.weights;
            const single=data.versions.every(v=>v.matching&&!v.weighting);
            info.append(node("summary",single?"匹配方法、相机与控制网":"相机、控制网与贡献变化"));
            if(!single)info.append(node("p","在共同有值格中，仅比较同格网且有逐对权重记录的版本。各版纯立体权重和均为 1 的共 "+
              fmt(weights.cells)+" 格，排除补缺和人工采纳。缺记录或需要重采样的版本不参与贡献比较。","muted"));
            for(const [i,v] of data.versions.entries()){
              const value=weights.contributions[i],w=v.weighting;
              const match=({asp_bm:"BM",asp_mgm:"MGM",map_bm:"预投影 BM",map_mgm:"预投影 MGM",local_mgm:"局部 MGM",custom:"自定义"})[v.matching];
              const method=w?({baseline:"默认权重",local:"局部调权",tune:"调参组先验与局部调权"})[w.mode]||"调权方式未知":
                match?match+" 匹配":"调权方式未知";
              info.append(node("strong",(i?"B"+i:"A")+" · "+v.run.slice(0,8)+" · "+method+
                (w?.enabled===false?"（已回退默认）":w?.enabled&&w?.prior!=null?" · NAC 先验 "+fmt(w.prior,4):"")));
              const short=id=>String(id??"").slice(0,10)||"未知";
              for(const c of v.cameras){
                const local=c.basis==="run_bundle";
                const control=local&&!c.run_id?"自动匹配":"控制网 "+short(c.run_id)+" · 版本 "+short(c.version);
                const line=node("p",(local?"本次平差":"相机 "+short(c.id))+" · "+control);
                const refs=local?[c.left_adjust_sha256,c.right_adjust_sha256]:[c.id];
                line.title=[...refs,c.run_id,c.version,c.network_sha256].filter(Boolean).join(" / ");info.append(line);
              }
              if(!v.cameras.length)info.append(node("p","相机与控制网版本未知"));
              if(single)continue;
              const delta=value?.nac_delta_vs_a;
              info.append(node("p",value?"平均贡献 · NAC "+fmt(value.nac*100,2)+"% · ShadowCam "+fmt(value.shadowcam*100,2)+"%"+
                (i&&delta!=null?" · NAC 较 A "+(delta>0?"+":"")+fmt(delta*100,2)+" 个百分点":""):"同格贡献未知"));
            }
            result.append(info);
          }
          const out=node("button","导出共同样本统计 JSON");out.type="button";
          out.onclick=()=>download(JSON.stringify({schema:"lunar-series-v1",anchor,peers,unit:s.layer.unit,
            difference:"B - A",...data},null,2),"lunar-common.json","application/json");
          result.append(out);
        }
      }catch(e){if(active()){hint.textContent=e.message;hint.className="error";}}
      finally{if(active()){save.disabled=restore.disabled=false;calc.disabled=!state.records.size;}}
    }
    restore.onclick=()=>act("read");save.onclick=()=>act("save");calc.onclick=()=>act("compare");
    update();
  }
  function differenceSeries(box,s,data){
    const state=s.differences,id=seriesKey(data.b);
    const prior=state?.records.get(id);
    if(!state)return;
    if(id===seriesKey(data.a))return;
    if(prior&&!prior.cells&&prior.b.version===data.b.version&&prior.b.sha256===data.b.sha256){
      state.records.set(id,data);state.update(true);
    }
    const add=node("button"),panel=node("details"),summary=node("summary"),list=node("div");
    const order=orderDifferences("多版对照",render),csv=node("button","导出对照表 CSV"),json=node("button","导出多版明细 JSON");
    add.className="rv-pin";panel.className="rv-series";order.value=state.sort;
    add.type=csv.type=json.type="button";
    panel.append(summary,node("p","下方仅列本次已计算的逐版结果。各版有效范围不同，可在上方保存组合、统一按共同有值格重新统计。","muted"),order,list,csv,json);
    add.onclick=()=>{
      if(!state.records.has(id)&&state.records.size>=12)return notify("每组最多 12 个对照，请先移出部分版本。",true);
      state.records.set(id,data);state.update();
      render();panel.open=true;
    };
    function render(){
      state.sort=order.value;
      const pinned=state.records.get(id);
      add.disabled=pinned?.b.sha256===data.b.sha256&&pinned?.b.version===data.b.version&&!!pinned;
      add.textContent=add.disabled?"已加入多版对照":pinned?"更新此版对照":"加入多版对照";
      const computed=[...state.records].filter(([,item])=>item.cells);
      panel.hidden=!computed.length;
      summary.textContent="多版对照 · "+computed.length+" 项";
      const entries=rankedDifferences(computed,state.sort,([,item])=>({
        lost:item.cells.a_only,gained:item.cells.b_only,peak:item.statistics?.greatest_absolute_difference_on_a,rmse:item.statistics?.rmse
      }));
      list.replaceChildren();
      const rows=[["run_a","layer_a","band_a","version_a","sha256_a","run_b","layer_b","band_b","version_b","sha256_b",
        "method_b_to_a","unit","region","both","only_b","only_a","neither","bias","rmse","mae","peak_delta"]];
      const identity=x=>[x.run,x.layer,x.band,x.version,x.sha256];
      for(const [k,item] of entries){
        const {a,b,cells:c,statistics:t}=item;
        const view=node("button",peerLabel(s,b)+(k===id?" · 当前 B":"")),remove=node("button","移出");
        view.type=remove.type="button";
        view.title=b.run+" · "+b.layer+" · "+b.sha256;
        view.disabled=add.disabled&&k===id;
        view.onclick=()=>{
          el("run-b").value=b.run;
          if(!el("run-b").value){notify("找不到该版本，请重新打开成果。",true);return;}
          compareVersion(s,b);
        };
        remove.onclick=()=>{state.records.delete(k);state.update();render();};
        const line=node("div",undefined,"rv-summary-actions");
        line.append(view,remove);
        list.append(line,node("p",`共同 ${fmt(c.both)} / ${fmt(c.region)} 格 · 新增 ${fmt(c.b_only)} · 失去 ${fmt(c.a_only)}`+
          (t?` · RMSE ${fmt(t.rmse,5)} · 最大绝对差 ${fmt(Math.abs(t.greatest_absolute_difference_on_a?.delta),5)} ${unit(item.unit)}`:" · 无共同有效格")));
        rows.push([...identity(a),...identity(b),item.method_b_to_a,item.unit,c.region,c.both,c.b_only,c.a_only,c.neither,t?.bias,t?.rmse,t?.mae,t?.greatest_absolute_difference_on_a?.delta]);
      }
      const field=x=>typeof x==="string"?'"'+x.replace(/^[=+@-]/,"'$&").replaceAll('"','""')+'"':x;
      csv.onclick=()=>download(rows.map(r=>r.map(field).join(",")).join("\r\n"),"lunar-comparisons.csv");
      json.onclick=()=>download(JSON.stringify({schema:"lunar-comparisons-v1",comparisons:entries.map(([,item])=>item)},null,2),"lunar-comparisons.json","application/json");
    }
    box.append(add,panel);
    state.redraw=render;render();
  }
  function exportDifference(box,s,other,layer,result){
    const source=(book,a,band)=>{
      const {resolution_m,extent,proj}=book.grids[a.grid];
      return {...base(book,a,band),run:book.run,unit:a.unit,sha256:a.sha256,resolution_m,extent,proj};
    };
    const {area,common,gained,lost,neither,bias,rmse,mae}=result;
    const data={schema:"lunar-difference-v1",a:source(s.book,s.layer,s.band),b:source(other,layer,1),
      method_b_to_a:result.alignment||"same_grid",difference:"B - A",unit:s.layer.unit,
      cells:{region:area,both:common,b_only:gained,a_only:lost,neither},
      regions:result.regions,region_bounds:"A: [col0,row0,col1,row1), zero based",
      statistics:common?{bias,rmse,mae,min:result.min,max:result.max,higher:result.higher,lower:result.lower,
        greatest_absolute_difference_on_a:result.peak}:null,
      note:"在两版出图范围的交集内按 A 格心统计。差值仅使用共同有值格，不能据此判定独立精度。"};
    const save=node("button","导出差分统计 JSON");
    save.type="button";
    save.onclick=()=>download(JSON.stringify(data,null,2),"lunar-difference.json","application/json");
    function jump(point){
      if(!valid(s)||s.stats!==result)return;
      tool(s,"point");
      s.map.getView().setCenter(point);
      s.map.getView().setResolution(s.grid.resolution_m/3);
      pick(s,point);
    }
    if(result.peak){
      box.append(node("p",`B 较大 ${fmt(result.higher)} 格 · 较小 ${fmt(result.lower)} 格 · 最大绝对差 ${fmt(Math.abs(result.peak.delta),6)} ${unit(s.layer.unit)}`));
      if(result.peak.delta){
        const button=node("button","定位最大差值");
        button.type="button";
        button.onclick=()=>jump(result.peak.point);
        box.append(button);
      }
    }
    box.append(save);
    if(result.regions?.length){
      const details=node("details"),csv=node("button","导出分区 CSV");
      details.append(node("summary","按分区复查差值与覆盖变化"),
        node("p","按 A 图幅划分最多 4 × 4 区，编号从左上角开始。点分区定位该区绝对差最大处。无共同有效格时仅列覆盖变化。","muted"));
      const rows=[["zone_row","zone_col","col0","row0","col_end_exclusive","row_end_exclusive",
        "both","only_b","only_a","neither","bias","rmse","mae","peak_delta","peak_column","peak_row","x_m","y_m",
        "unit","method_b_to_a","sha256_a","sha256_b"]];
      const list=node("div"),sort=orderDifferences("问题区",render);
      function render(){
        rows.length=1;
        list.replaceChildren();
        for(const r of rankedDifferences(result.regions,sort.value)){
          const text=`${r.row+1} 行 ${r.column+1} 列 · ${r.common} 格共同 · 新增 ${r.gained} · 失去 ${r.lost}`;
          if(r.peak){
            const button=node("button",text);
            button.type="button";button.onclick=()=>jump(r.peak.point);
            list.append(button,node("p",`RMSE ${fmt(r.rmse,5)} · 最大处 B − A ${fmt(r.peak.delta,5)} ${unit(s.layer.unit)}`));
          }else list.append(node("p",text));
          rows.push([r.row+1,r.column+1,...r.bounds,r.common,r.gained,r.lost,r.neither,r.bias,r.rmse,r.mae,r.peak?.delta,
            r.peak?.column,r.peak?.row,...(r.peak?.point||[null,null]),data.unit,data.method_b_to_a,data.a.sha256,data.b.sha256]);
        }
      }
      render();
      csv.type="button";csv.onclick=()=>download(rows.map(r=>r.join(",")).join("\r\n"),"lunar-difference-regions.csv","text/csv");
      details.append(sort,list,csv);box.append(details);
    }
    differenceSeries(box,s,data);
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
    if(!valid(s)||!s.ready||!s.layer||!s.map)return;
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
      const align=s.comparing&&s.second&&s.stats?.alignment;
      const response=await call(s,"probe",{...base(s.book,s.layer,s.band),point:xy,
        ...(align||s.comparing&&s.second?.cross?{peer:s.second.payload}:{})});
      if(!valid(s)||request!==s.query)return;
      const p=s.comparing&&s.second;
      if(p&&response.inside){
        const [x0,y0,x1,y1]=p.book.grids[p.layer.grid].extent;
        const point=p.cross?response.peer_point:[response.x,response.y];
        if(point&&point[0]>=x0&&point[0]<x1&&point[1]<=y1&&point[1]>y0){
          if(response.in_common_area===false)response.peerProblem="A 格心落在 B 出图范围外或孔洞内";
          else{
            const other=await call(s,"probe",{...base(p.book,p.layer),point},p.book);
            if(s.second!==p)return;
            if(!other.inside)response.peerProblem="B 对应原格中心在出图范围外";
            else{response.b=other.values[0];response.peerValues=other.values;}
          }
        }else response.peerProblem="此处在 B 图幅外";
      }
      if(!valid(s)||request!==s.query)return;
      showValues(s,response);
      if(s.comparing&&s.stats?.spot_warning)notify(s.stats.spot_warning,true);
      else notify(align?"按 A 格心定位 B 原格。定量差值仅在两图共同有效时计算。":"读数来自原始格网，缩放和配色不改变原值。");
      return response;
    }catch(e){if(valid(s)&&request===s.query)notify(e.message,true);}
  }


  function versionLabel(book){
    const labels={adaptive:"局部匀光与精修",multiscale:"多尺度融合",best:"单景择优"};
    if(book.mode==="height_check"&&book.parent){
      const o=Array.from($("prod-runs").options).find(item=>item.value===book.run);
      return [o?.dataset.heightDem||"DEM "+book.parent.slice(0,8),o?.dataset.heightMode||"取样未核实",
        "检验 "+book.run.slice(0,8)].join(" · ");
    }
    const label=book.mode==="dom_fusion"?labels[book.blend]:null;
    const meta=Array.from($("prod-runs").options).find(o=>o.value===book.run)?.dataset;
    return [book.run.slice(0,8),meta?.method,meta?.adjustment,label||book.title].filter(Boolean).join(" · ");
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
  async function second(s,initialSpots=false){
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
    const cross=g.proj!==s.grid.proj;
    const ready=()=>valid(s)&&s.comparing&&s.otherSeq===ticket;
    try{
      const info=await call(s,"inspect",base(book,layer),book);
      if(!ready())return;
      const peer={...base(book,layer),run:book.run};
      s.second={payload:peer,info,book,layer,cross};
      const same=layer.type===s.layer.type&&layer.unit===s.layer.unit&&layer.sensor===s.layer.sensor;
      el("match").disabled=!same;el("match").checked=same;
      const choices=el("method").options;
      choices[2].disabled=choices[3].disabled=true;
      el("method").disabled=false;
      draw(s);
      el("change-info").textContent=s.layer.kind==="height_check"&&layer.kind==="height_check"?"核对点集分组与共同有效样本…":"正在核对共同有效像元…";
      const result=await call(s,"compare",{...base(s.book,s.layer,s.band),peer});
      if(!ready())return;
      s.stats=result;
      if(s.point)pick(s,s.point);
      choices[2].disabled=false;choices[3].disabled=!result.numeric||!result.common;
      const box=el("change-info");box.replaceChildren();
      if(s.book.camera_ids?.length||book.camera_ids?.length){
        const ids=b=>b.camera_ids?.length?b.camera_ids:[b.camera?.id||"待核验"];
        for(const [k,v] of [["A",s.book],["B",book]])
          box.append(node("p",k+" 相机版本 · "+ids(v).map(i=>i.slice(0,12)).join("、"),"muted"));
      }
      if(result.spot_warning)box.append(node("p",result.spot_warning,"prod-gap"));
      if(result.seams||result.spots||result.spot_warning){
        const repeat=(result.spots||result.spot_warning)&&s.book.parent&&s.book.parent===book.parent&&s.book.run!==book.run;
        box.append(node("p","A · "+versionLabel(s.book)),node("p","B · "+(repeat?"同一 DEM 复检 · ":"")+versionLabel(book)));
        if(result.seams&&s.book.display_options&&book.display_options){
          const labels={source_review:"主景质量复核",guard_edges:"避让亮度突变",sun_guided:"光照择优",transition:"跨源过渡",halo_guard:"明暗带保护",seam_tone:"接缝引导",protect_peaks:"原有峰谷保护",seam_pairs:"接缝两景复核"};
          for(const [key,label] of Object.entries(labels)){
            const a=s.book.display_options[key],b=book.display_options[key];
            if(a!==b)box.append(node("p",label+" · "+(a?"A 开启，B 关闭":"A 关闭，B 开启")));
          }
        }
      }
      if(result.alignment){
        const label={average:"按面积加权平均",bilinear:"双线性插值",nearest:"最近邻，仅比较有值范围",
          projected_linear:"跨投影，按 A 格心双线性采样，未做面积平均",
          projected_nearest:"跨投影，按 A 格心取最近邻，仅比较有值范围"}[result.alignment];
        box.append(node("p",`B（${fmt(result.resolution_b,4)} m）→ A（${fmt(result.resolution_a,4)} m） · ${label}`),
          node("p","按两版出图范围的交集内的 A 格心统计。邻域不全或有缺测时不外推，格数变化也可能来自重采样。","muted"));
      }
      if(!result.spots)box.append(node("p",result.area?`共同 ${fmt(result.common)} · 仅 B ${fmt(result.gained)} · 仅 A ${fmt(result.lost)} · 均缺 ${fmt(result.neither)} 格`:"两版出图范围内没有共同格心。"));
      if(result.spot_warning){
        notify(result.spot_warning,true);
        return;
      }
      if(result.spots){
        const markers=s.spots.report(box,result.spots,result,initialSpots);
        if(initialSpots&&markers&&el("method").value==="swipe"){
          el("method").value="spots";draw(s);
        }
      }else if(result.seams){
        if(result.common&&result.switches){
          switchOption.disabled=switchOption.hidden=!result.switches.pairs.length;
          sourceReview(s,box,result.switches);
        }
        seamOption.disabled=seamOption.hidden=!result.seams.union.n;
        if(result.seams.union.n)seamReview(s,box,result.seams);
        else box.append(node("p","共同有效区内没有可对照的换源接缝。","muted"));
      }else if(result.numeric&&result.common)box.append(node("p",`B − A · 均值 ${fmt(result.bias,6)} · RMSE ${fmt(result.rmse,6)} · MAE ${fmt(result.mae,6)} ${unit(layer.unit)}`));
      else box.append(node("p",result.numeric?"无共同有效样本，不能做差。":"定量单位或类型不支持差分，可对比有值范围。","muted"));
      if(result.numeric&&!result.spots&&!result.seams)exportDifference(box,s,book,layer,result);
      if(result.spots)notify(initialSpots&&el("method").value==="spots"?
        "平差前 → 平差后。橙色圆点为变差，绿色菱形为改善。点击标记查看同一点的高差。":
        "逐点对照按同一观测组、同一位置核对。栅格差分使用各格平均高差。");
      else notify(result.seams?"仅比较显示亮度变化，原始辐射值和绝对定位精度需单独核验。":"差值只统计共同有值区。两版本的差异不能代替独立精度检验。");
    }catch(e){
      if(ready()){
        if(!s.second)notify(e.message,true);
        else el("change-info").textContent=e.message;
      }
    }
  }
  async function compareVersion(s,pinned=null,expected=null){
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
      const layers=book.layers.filter(k=>k.bands===1);
      for(const a of layers){
        const option=new Option(layerLabel(a)+(book.grids[a.grid].proj===s.grid.proj?"":" · 跨投影"),a.id);
        option.title=a.id;
        el("layer-b").add(option);
      }
      if(!layers.length){el("change-info").textContent="该版本没有可对比的标量图层。";return;}
      if(expected&&(book.version!==expected||!layers.some(a=>a.id===s.layer.id))){
        el("layer-b").selectedIndex=-1;
        el("change-info").textContent="对照检验已变化，请关闭地图后重新打开。";
        return;
      }
      const candidates=layers.filter(a=>rid!==s.book.run||a.id!==s.layer.id);
      const rank=a=>{
        const g=book.grids[a.grid];
        const same=g.proj===s.grid.proj&&g.width===s.grid.width&&g.height===s.grid.height&&g.resolution_m===s.grid.resolution_m&&
          g.extent.every((v,i)=>v===s.grid.extent[i]);
        return (same?3:0)+(a.type===s.layer.type?20:0)+(a.unit===s.layer.unit?10:0)+
          (a.id===s.layer.id?8:0)+(a.role===s.layer.role?4:0)+(a.sensor===s.layer.sensor?1:0);
      };
      const companion=rid===s.book.run&&s.layer.role==="unadjusted"&&
        candidates.find(a=>a.step===s.layer.step&&a.role==="product");
      const saved=pinned&&layers.find(a=>a.id===pinned.layer);
      if(pinned&&(!saved||saved.sha256!==pinned.sha256||book.version!==pinned.version)){
        el("change-info").textContent="版本或文件已变化，请重新选择图层并核对差分。";
        el("layer-b").selectedIndex=-1;
        return;
      }
      const other=(expected&&layers.find(a=>a.id===s.layer.id))||saved||companion||candidates.sort((a,b)=>rank(b)-rank(a))[0]||layers[0];
      el("layer-b").value=other.id;
      await second(s,!!expected);
    }catch(e){
      if(valid(s)&&key===s.otherSeq){
        el("change-info").textContent=e.message;
        notify(e.message,true);
      }
    }
  }
  function compare(s,on,expected=null){
    if(!s?.layer)return;
    s.xy?.leave();s.query++;s.otherSeq++;s.comparing=on;
    if(s.flag){stopSeek(s);el("flag-tools").hidden=on;}
    s.spots?.reset();
    resetReadings();el("compare").hidden=!on;
    press(el("versus"),on);
    if(on){
      s.terrain?.reset();s.hideIssues?.();
      sidebar("right",true);el("right").scrollTop=0;
      el("run-b").replaceChildren(...[...$("prod-runs").options].map(a=>new Option((a.value===s.book.run?"当前 · ":"")+runLabel(a),a.value)));
      el("run-b").value=s.initialPeer||s.book.run;
      if(!el("run-b").value&&s.initialPeer)el("run-b").add(new Option("父版 · "+s.initialPeer.slice(0,8),s.initialPeer,true,true));
      s.initialPeer=null;restorePanel(s);compareVersion(s,null,expected);
    }else{
      s.second=s.stats=null;draw(s);
      if(s.point)pick(s,s.point);
    }
  }
  el("versus").onclick=()=>compare(state,!state.comparing);
  el("method").onchange=()=>{
    draw(state);
    if(el("method").value==="spots")notify("标记显示分区内的变化极值。橙色圆点为变差，绿色菱形为改善。点选标记核对高差。");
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
      const title=productTitle(a);
      if(term&&![title,a.title,a.name,a.id,a.step_title].join(" ").toLowerCase().includes(term))continue;
      if(lastStep!==a.step){
        if(a.title!==a.step_title)root.append(node("h4",a.step_title));
        lastStep=a.step;
      }
      const choose=node("button",title);
      choose.title=a.name+" · "+unit(a.unit);choose.dataset.layer=a.id;
      choose.setAttribute("aria-current",String(a===s.layer));choose.onclick=()=>select(s,a);
      root.append(choose);
    }
    if(!root.children.length)root.append(node("p","无匹配图层。","muted"));
  }
  el("search").oninput=()=>{if(state?.book)layers(state);};
  function range(s,values){
    clearHint("range");
    s.range=values;el("low").value=values[0];el("high").value=values[1];draw(s);
  }
  el("apply").onclick=()=>{
    const bounds=[el("low").valueAsNumber,el("high").valueAsNumber];
    if(!bounds.every(Number.isFinite)||bounds[0]>=bounds[1])return notify("请输入有效范围，下限需小于上限。",true,"range");
    range(state,bounds);
  };
  el("auto").onclick=()=>range(state,state.preset.range);
  for(const key of ["style","az","sun"])el(key).onchange=()=>{
    if(!valid(state)||!state.ready)return;
    if(el("style").value==="shade"&&!state.comparing){
      if(!el("az").checkValidity()||!el("sun").checkValidity())
        return notify("方位需为 0–360°，高度需为 0–90°。仍显示上次有效光照。",true,"light");
      state.light={azimuth:el("az").valueAsNumber,sun:el("sun").valueAsNumber};
      notify("山体阴影仅模拟指定光源的明暗，不能用于实测光照判定。",false,"light");
    }
    draw(state);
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
  async function flagControls(s,a,seq){
    const menu=el("flag-filter");
    const mosaic=a.role==="contributors";
    menu.replaceChildren(new Option(mosaic?"本波段全部来源":"全部标记","0"));
    const entries=Object.entries(a.bits);
    const group=Number(a.attention||0);
    if(group&&!a.bits[group])menu.add(new Option("仅待复查位置",String(group)));
    for(const [bit,label] of entries){
      const count=a.bit_counts?.[bit];
      const item=new Option(label+(count!=null?" · "+fmt(count)+" 格":""),bit);
      item.disabled=count===0;
      menu.add(item);
    }
    const background=(a.kind==="dom_fusion"||a.role==="contributors")&&s.book.layers.find(b=>b.step===a.step&&b.grid===a.grid&&b.role==="product");
    // The quantitative mosaic can be negative or a small fraction. Match
    // the product's stretch, even for a constant raster without a preview.
    let backgroundRange=[0,255];
    if(mosaic&&background){
      const [lo,hi]=background.range||[];
      backgroundRange=Number.isFinite(lo)&&Number.isFinite(hi)&&lo<hi?[lo,hi]:
        (await call(s,"inspect",base(s.book,background))).range;
      if(!active(s,seq))return;
    }
    const flag=s.flag={background,backgroundRange,mask:group,index:null};
    menu.value=String(group);
    el("flag-overlay").checked=!!background;
    el("flag-over").replaceChildren(el("flag-overlay"),mosaic?"叠加在镶嵌图上":"叠加在判读图上");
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
    clearHint("location");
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
  async function locatePeak(s,id,expected){
    const layer=s.layer,cell=s.preset.peak;
    if(layer.id!==id||layer.kind!=="height_check"||layer.role!=="absolute"||layer.sha256!==expected.sha256){
      notify("检验图层已变化，未定位原最大高差。请刷新后重试。",true);return;
    }
    if(!cell||!Number.isInteger(cell.row)||cell.row<0||cell.row>=s.grid.height||
       !Number.isInteger(cell.column)||cell.column<0||cell.column>=s.grid.width||
       !Number.isFinite(cell.value)||!Number.isFinite(expected.magnitude)||
       Math.abs(cell.value-expected.magnitude)>2e-6*Math.max(1,expected.magnitude)){
      notify("无法核实最大高差位置，请用逐点高差表核对。",true);return;
    }
    const data=await locateCell(s,cell.row,cell.column);
    if(data?.inside&&valid(s)&&s.layer===layer)
      notify("已定位最大绝对高差所在格。同一格可能有多个点，可用逐点高差表核对。");
  }
  el("jump").onclick=()=>{
    if(state?.pickHook){notify(state.drawingSeam?"请先完成边界或取消绘制，再定位行列。":"请先取消框选，再定位行列。",true);return;}
    locationForm(true);
  };
  el("location").oninput=()=>clearHint("location");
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
        notify((id==="row"?"行":"列")+"号需填写 0 到 "+input.max+" 之间的整数。",true,"location");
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

  // 先撤下旧图层及其可导出内容。新运行的目录或图层核验失败时，仍允许手动选择可用层。
  function recovery(s,title,action,run){
    const seq=s.seq;
    el("recover-title").textContent=title;
    el("recover-action").textContent=action;
    el("recover-action").onclick=()=>{if(active(s,seq)&&!s.ready)run();};
    el("recover").hidden=false;
  }
  function layerReady(s,ready){
    s.ready=ready;
    el("map").inert=!ready;
    el("recover").hidden=true;
    el("recover-action").onclick=null;
    for(const k of ["fit","point","line","versus"])el(k).disabled=!ready;
    for(const k of ["settings","legend","scale"])el(k).hidden=!ready;
    el("compare").hidden=!ready||!s.comparing;
    if(ready)return;
    el("export").onclick=null;
    for(const k of ["export","gaps","jump","csv"])el(k).disabled=true;
    for(const k of ["xy","terrain","profile","split","flag-tools"])el(k).hidden=true;
    for(const k of ["change-info","readout","coordinate","map-label","grid"])el(k).replaceChildren();
    el("map").dataset.loaded="0";
    s.points=[];s.point=s.hover=s.profile=null;
    s.marks?.clear();
    resetReadings();
  }

  async function select(s,a,band=1){
    if(!valid(s))return;
    const seq=++s.seq;
    const xy=s.point;
    stopSeek(s);s.flag=null;
    locationForm(false);
    el("flag-filter").replaceChildren();el("map").setAttribute("aria-busy","true");
    s.spots?.reset();s.xy?.leave();s.terrain?.close();s.hideIssues?.();
    s.otherSeq++;s.query++;
    s.preset=s.second=s.stats=null;el("series-store")?.remove();
    releaseLayers(s);
    layerReady(s,false);
    const first=!s.grid||s.grid.proj!==s.book.grids[a.grid].proj;
    if(s.layer?.id!==a.id||s.band!==band)s.differences=null;
    s.layer=a;s.band=band;
    el("style").value="values";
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
      if(a.type==="flags"){
        await flagControls(s,a.role==="contributors"?{...a,bits:info.bits,bit_counts:info.bit_counts}:a,seq);
        if(!active(s,seq))return;
      }
      layerReady(s,true);
      tool(s,"point");range(s,info.range);
      if(first)fit(s);
      if(s.comparing){restorePanel(s);compareVersion(s);}
      if(xy&&!first&&ol.extent.containsCoordinate(s.grid.extent,xy))pick(s,xy);
      s.terrain?.attach(a);
      if(s.layerHook)s.layerHook(a);
      s.xy?.available(a);
      el("export").disabled=!s.book.layers.some(l=>l.step===a.step&&l.role==="product");
      el("export").onclick=()=>{if(active(s,seq)&&s.ready)window.resultDelivery.show(s.run,a.step,s.book);};
      return true;
    }catch(e){
      if(active(s,seq)){
        s.preset=null;layerReady(s,false);
        notify(e.message,true);
        recovery(s,"未能读取「"+a.title+"」","重试此图层",()=>select(s,a,band));
      }
    }
    finally{if(active(s,seq))el("map").setAttribute("aria-busy","false");}
  }
  async function show(run,id,issues=false,peer=null,spotVersions=null){
    if(!current?.id||run?.task_id!==current.id||!canClose())return;
    close();
    const s=state={run,task:run.task_id,seq:0,query:0,otherSeq:0,tileSeq:0,
      light:{azimuth:Number(el("az").defaultValue),sun:Number(el("sun").defaultValue)},
      control:new AbortController(),urls:new Set(),pending:new Set(),images:[],points:[],tool:"point",comparing:false};
    layerReady(s,false);
    for(const k of ["layers","map","flag-filter"])el(k).replaceChildren();
    locationForm(false);el("map").setAttribute("aria-busy","true");
    el("search").value="";
    el("run").textContent=`${run.title} · 版本 ${run.revision} · ${run.id.slice(0,8)}`;
    el("title").textContent="查看成果";
    for(const k of ["band-label","sunlight","issue-panel"])el(k).hidden=true;
    el("stretch").open=false;
    press(el("versus"),false);press(el("point"),true);press(el("line"),false);
    sidebar("left",true);sidebar("right",true);el("right").scrollTop=el("left").scrollTop=0;
    dialog.showModal();notify("正在核对本次运行…");
    try{
      const book=await call(s,"layers");
      if(!valid(s))return;
      if(book.run!==s.run.id)throw Error("运行记录不一致，请重新打开成果。");
      if(spotVersions&&book.version!==spotVersions.before)throw Error("当前检验已变化，请关闭地图后重新打开。");
      s.book=book;
      if(!book.layers.length)throw Error("该运行暂无已核验且可定位的月球栅格。");
      const tools={valid,call,base,el,notify,clearHint,press,draw,pick,select,sidebar,compare,tool,fmt,features,download};
      s.spots=window.resultSpots?.install(s,tools);
      s.terrain=window.resultTerrain?.install(s,tools);
      window.resultIssues?.install(s,tools);
      window.resultRework?.install(s,tools);
      s.xy=window.resultPlanar?.install(s,tools);
      layers(s);
      const initial=id==null?book.layers[0]:book.layers.find(l=>l.id===id);
      if(!initial){
        notify("指定图层已不可用，请从左侧选择其他图层。",true);
        recovery(s,"请选择其他可用图层","查看图层列表",()=>{
          sidebar("left",true);el("search").value="";layers(s);
          el("layers").querySelector("button")?.focus();
        });
        return;
      }
      if(!await select(s,initial)||!valid(s)||s.layer!==initial)return;
      el("layers").querySelector('[aria-current="true"]')?.scrollIntoView({block:"nearest"});
      if(issues&&valid(s)&&s.preset){
        if(typeof issues!=="object")el("gaps").click();
        else if(issues.heightPeak)await locatePeak(s,id,issues.heightPeak);
        else if(issues.version!==book.version||s.layer.id!==id)notify("成果版本或图层已变化，未套用原位置。",true);
        else if(issues.xy)await s.xy?.openReport(issues.xy);
        else await s.restoreIssue?.(issues);
      }
      if(peer&&valid(s)&&s.ready&&s.layer===initial){s.initialPeer=peer;compare(s,true,spotVersions?.after);}
    }catch(e){
      if(valid(s)){
        notify(e.message,true);
        if(!s.ready)recovery(s,"未能载入成果图层","重新读取",()=>show(run,id,issues,peer,spotVersions));
      }
    }
    finally{if(valid(s)&&!s.seq)el("map").setAttribute("aria-busy","false");}
  }
  function heightDifference(current,excluded,selectable){
    const reasons=new Set();
    let uncertain=false;
    for(const option of excluded){
      const peer=option.dataset;
      if(peer.heightSource==="conflict"){reasons.add("取样记录");continue;}
      const known=["heightPoints","heightUse","heightAlgorithm","heightDiameter"].every(k=>current[k]&&peer[k]);
      const different=key=>current[key]&&peer[key]&&current[key]!==peer[key];
      const changes=[];
      if(different("heightDiameter"))changes.push("取样直径");
      if(different("heightUse"))changes.push("检验用途");
      if(different("heightPoints")||different("heightKind"))changes.push("点集或观测分组");
      if(different("heightAlgorithm")&&!different("heightKind"))changes.push("检验算法版本");
      if(!changes.length||(!known&&!different("heightDiameter")))uncertain=true;
      for(const label of changes)reasons.add(label);
    }
    const prefix=selectable?"另有 "+excluded.length+" 份检验未列入，":"";
    const labels=[...reasons];
    if(!labels.length)return prefix+"检验条件不同，记录不足以确认具体差异，请核对原检验方案。";
    if(labels.length===1&&!uncertain){
      if(labels[0]==="检验算法版本")return prefix+"冻结点集和取样直径相同，检验算法版本不同，请用同一版本检验两版 DEM。";
      if(labels[0]==="取样直径"){
        const mode=current.heightDiameter==="0"?"中心取样":"直径 "+current.heightDiameter+" m";
        return prefix+"取样直径不同，请按当前设置（"+mode+"）检验另一版 DEM。";
      }
      if(labels[0]==="检验用途")return prefix+"检验用途不同，请选择同一用途的检验记录。";
      if(labels[0]==="取样记录")return prefix+"其他检验的取样记录与冻结方案不一致，请核对原检验记录。";
      return prefix+"点集或观测分组不同，请选择同一冻结点集和分组。";
    }
    return prefix+labels.join("、")+"存在差异，"+(uncertain?"部分记录待核实，":"")+"请用同一版本和相同条件检验两版 DEM。";
  }
  function heightPeers(id,title){
    const options=[...$("prod-runs").options];
    const currentOption=options.find(o=>o.value===id);
    const sampling=currentOption?.dataset.heightSampling;
    const name=title??currentOption?.dataset.title;
    const completed=options.filter(o=>o.value!==id&&o.dataset.status==="succeeded");
    const peers=completed.filter(o=>o.dataset.title===name&&o.dataset.heightSource!=="conflict");
    const conflict=currentOption?.dataset.heightSource==="conflict";
    const matches=peers.filter(o=>!conflict&&sampling&&o.dataset.heightSampling===sampling);
    const unverified=peers.filter(o=>!conflict&&(!sampling||!o.dataset.heightSampling));
    // 不同标题只能说明差异。菜单只提供线索，仍须在打开时核对两端。
    const excluded=completed.filter(o=>o.dataset.title===name&&o.dataset.heightSource==="conflict"||
      sampling&&o.dataset.heightSampling&&o.dataset.heightSampling!==sampling);
    return {currentOption,conflict,matches,unverified,excluded};
  }
  function hasHeightPeer(id,parent){
    const {currentOption,matches}=heightPeers(id);
    const d=currentOption?.dataset;
    return !!(d?.status==="succeeded"&&d.heightParent===parent&&d.title&&
      matches.some(o=>o.dataset.heightParent&&o.dataset.heightParent!==parent));
  }
  function heightChooser(run,step,source,matches,unverified,selectedPeer){
    const select=node("select"),compareSpots=node("button","同点对照","rv-open");
    const pending=new Set(unverified);
    const candidates=new Map([...matches,...unverified].map(o=>[o.value,o]));
    const parent=run.snapshot?.upstream?.id||source?.dataset.heightParent;
    const same=o=>parent&&o.dataset.heightParent===parent;
    // heightSampling already identifies the points, purpose and algorithm.
    // Their separate hints come and go as unrelated inspections are added.
    const identity=({value,dataset:d})=>[value,d.status,d.title,d.heightParent,
      d.heightSampling,d.heightSource,d.heightDiameter];
    const token=(a,b)=>JSON.stringify([run.task_id,run.id,parent,identity(a),identity(b)]);
    // During a history refresh the previous card is still mounted. A lone
    // default is not a user choice when a second match becomes available.
    const prior=selectedPeer?$("prod-results")?.querySelector?.(".rv-spot-revisions select"):null;
    const saved=candidates.get(selectedPeer);
    const validSaved=saved&&source&&(prior?prior.dataset.choice===token(source,saved):!pending.has(saved));
    const restore=validSaved&&(!prior?.dataset.automatic||matches.length===1);
    const changed=selectedPeer&&!validSaved;
    select.setAttribute("aria-label","相同检验用途的对照版本");
    if(matches.length!==1||changed||selectedPeer===""){
      const label=!candidates.size?"原对照检验已不可用":changed?"原选择已变化，请重新选择":
        !matches.length?"请选择待核对的检验":"请选择对照检验";
      select.add(new Option(label,""));
    }
    for(const o of candidates.values()){
      const title=[same(o)?"同一 DEM 复检":"",pending.has(o)?"待核对":"",o.dataset.heightDem||runLabel(o),
        o.dataset.heightMode||"取样未核实","检验 "+o.value.slice(0,8)].filter(Boolean).join(" · ");
      const item=new Option(title,o.value);item.title=runLabel(o);select.add(item);
    }
    if(restore)select.value=selectedPeer;
    select.disabled=!candidates.size;
    compareSpots.type="button";
    compareSpots.dataset.spots=step.id;
    function sync(automatic){
      const choice=candidates.get(select.value);
      select.dataset.automatic=automatic?"1":"";
      select.dataset.choice=choice&&source?token(source,choice):"";
      select.title=select.selectedOptions?.[0]?.textContent||"";
      compareSpots.disabled=!select.dataset.choice;
      compareSpots.title=compareSpots.disabled?"请先选择对照检验":same(choice)?
        "比较同一 DEM 的两次检验记录":"核对同一组检核点的两版高差";
    }
    sync(!restore||!!prior?.dataset.automatic);
    select.onchange=()=>sync(false);
    compareSpots.onclick=()=>{
      const menu=$("prod-runs");
      if(compareSpots.disabled||!select.value||menu.value!==run.id||select.isConnected===false)return;
      const live=[...menu.options],a=live.find(o=>o.value===run.id),b=live.find(o=>o.value===select.value);
      if(!a||!b||token(a,b)!==select.dataset.choice){
        select.replaceChildren(new Option("检验已变化，请刷新运行记录",""));
        select.disabled=compareSpots.disabled=true;
        return;
      }
      sync(false);
      show(run,step.id+"/product",false,select.value);
    };
    const tools=node("div",undefined,"rv-spot-revisions");
    if(parent)tools.append(node("span","当前 "+(source?.dataset.heightDem||"DEM "+parent.slice(0,8))));
    tools.append(node("span","对照版本"),select,compareSpots);
    return tools;
  }
  function action(run,step,root,selectedPeer){
    if(!["dem","ortho","geometry","mosaic","reference","terrain_pair","dom_fusion","height_check"].includes(step.kind))return;
    window.resultRework?.report(run,step,root);
    window.resultRefresh?.report(run,step,root);
    const b=node("button","查看成果","rv-open");
    b.dataset.view=step.id;b.onclick=()=>show(run,step.id+"/product");root.append(b);
    const q=node("button",step.kind==="height_check"?"定位未检区":"定位缺口","rv-open");
    q.dataset.issues=step.id;q.onclick=()=>show(run,step.id+"/product",true);root.append(q);
    if(step.kind==="height_check"){
      const worst=window.heightCheckUI?.peak?.(step.result?.validation,run.snapshot?.laser);
      const file=step.files?.find(f=>f.role==="absolute");
      if(file?.sha256&&worst?.magnitude>0){
        const raster=step.result.raster;
        const locate=raster?.height*raster?.width<=4*1024**2||
          step.files.some(f=>f.role==="spots"&&Number.isSafeInteger(f.size)&&f.size>0&&f.size<=16*1024**2);
        const button=node("button",locate?"定位最大高差":"查看绝对高差图","rv-open");
        button.dataset.peak=step.id;
        button.title=locate?"查看绝对高差最大的格子，相同最大值定位其中一格":"大图及逐点表较大，可用逐点高差表核对位置";
        button.onclick=()=>show(run,step.id+"/absolute",locate?{heightPeak:{...worst,sha256:file.sha256}}:false);
        root.append(button);
      }
      const {currentOption,conflict,matches,unverified,excluded}=heightPeers(run.id,run.title);
      const count=matches.length+unverified.length;
      if(excluded.length&&!conflict&&currentOption)
        root.append(node("p",heightDifference(currentOption.dataset,excluded,count),"muted"));
      if(currentOption&&!conflict&&(count||selectedPeer!=null))
        root.append(heightChooser(run,step,currentOption,matches,unverified,selectedPeer));
    }
    const exportQA=node("button","导出成果与质检","rv-open");
    exportQA.dataset.delivery=step.id;
    exportQA.onclick=()=>window.resultDelivery.show(run,step.id);root.append(exportQA);
  }
  window.resultView={action,show,close,canClose,hasHeightPeer,unsaved:()=>!!state?.xy?.unsaved(),
    exported:(uri,ok)=>state?.xy?.exported(uri,ok)};
})();
