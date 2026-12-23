"use strict";
(() => {
  const el=id=>$("jsup-"+id),dialog=node("dialog");
  dialog.id="jsup-dialog";
  dialog.setAttribute("aria-labelledby","jsup-title");
  dialog.innerHTML=`
    <header class="cn-row">
      <h2 id="jsup-title">量测分布</h2><span id="jsup-purpose" class="muted"></span>
      <span class="spacer"></span><button id="jsup-close">关闭</button>
    </header>
    <div class="cn-row jsup-tools">
      <select aria-label="研究区版本" id="jsup-area"></select>
      <select aria-label="按影像查看" id="jsup-scene"></select>
      <select aria-label="统计网格" id="jsup-divisions">
        <option value="8">长边 8 格</option><option value="16" selected>长边 16 格</option><option value="32">长边 32 格</option>
      </select>
      <select aria-label="定位相机版本" id="jsup-location" hidden>
        <option value="A">参照 A 的位置</option><option value="B">当前 B 的位置</option>
      </select>
      <select aria-label="统计样本" id="jsup-scope"><option value="common">共同成功样本</option><option value="all">相机解可用样本</option></select>
      <button id="jsup-near" hidden aria-expanded="false" aria-controls="jsup-local">局部支撑</button>
      <button id="jsup-back" hidden>返回全部</button>
    </div>
    <form class="cn-row jsup-tools" id="jsup-local" hidden>
      <label for="jsup-radius">每端半径 · 原图像素</label>
      <input id="jsup-radius" type="number" min="1" max="65536" step="1" required value="1024">
      <button id="jsup-apply" type="submit">重算</button>
      <select id="jsup-coverage" aria-label="按原图拟合点支撑筛选"></select>
      <button id="jsup-near-csv" type="button" disabled>导出局部 CSV</button>
      <span id="jsup-near-hint" class="muted" role="status"></span>
    </form>
    <div id="jsup-message" role="status"></div>
    <div id="jsup-pane" hidden>
      <div class="jsup-view">
        <div id="jsup-map"></div>
        <div class="cn-row jsup-legend">
          <button id="jsup-fit">全部量测</button><button id="jsup-region">研究区</button><button id="jsup-cell-fit" hidden>定位本格</button>
          <label class="check"><input id="jsup-markers" type="checkbox" checked><i id="jsup-symbol"></i>量测</label>
          <span id="jsup-changes" hidden><i></i> 变小　<i></i> 变大　<i></i> 不变</span>
          <label class="check"><input id="jsup-sampled" type="checkbox" checked><i></i>有样本</label>
          <label class="check"><input id="jsup-untested" type="checkbox" checked><i></i>无样本</label>
        </div>
        <div id="jsup-picked" aria-live="polite"></div>
      </div>
      <div id="jsup-report">
        <div id="jsup-status"></div>
        <div class="cn-row">
          <h3>统计明细</h3><span class="spacer"></span>
          <select id="jsup-mode" aria-label="统计明细">
            <option value="edge">按像对</option><option value="camera">按影像</option><option value="point">按对应点</option><option value="cell">按网格</option>
          </select>
        </div>
        <div id="jsup-results"></div>
        <p class="muted" id="jsup-caution"></p>
      </div>
    </div>`;
  document.body.append(dialog);

  let session;
  const digits=(value,n=2)=>Number.isFinite(value)?value.toLocaleString("zh-CN",{maximumFractionDigits:n}):"—";
  function difference(value){
    if(!Number.isFinite(value))return "—";
    if(value===0)return "0";
    if(Math.abs(value)<=1e-6)return "≈0";
    return (value>0?"+":"")+digits(value,Math.abs(value)<.001?6:3);
  }
  const metric=(v,signed=false)=>{
    if(!Number.isFinite(v))return "—";
    const tag=node("span",signed?difference(v):digits(v,3));
    tag.dataset.numeric=v;
    return tag;
  };
  const zone={inside:"区内",outside:"两端均在区外",boundary:"两端跨界",unknown:"位置关系未核实"};
  const edgeLabel=ids=>ids.map(v=>v+1).join("–");
  const live=s=>s===session&&dialog.open&&current?.id===s.task;
  const selector=(title,fn)=>{
    const b=node("button",title,"link");b.onclick=fn;return b;
  };
  const pointStyle=(color,radius,stroke)=>new ol.style.Style({
    image:new ol.style.Circle({radius,fill:new ol.style.Fill({color}),stroke:new ol.style.Stroke({color:stroke,width:1.4})})
  });
  function release(s){
    window.jointObservations.close();
    if(!s)return;
    s.map?.dispose();s.map=null;
    for(const url of s.urls)URL.revokeObjectURL(url);
    s.urls=[];
    s.layers={};
    s.highlight=null;s.selected=null;s.detail=false;
    el("cell-fit").hidden=true;el("cell-fit").onclick=null;
    s.reply=null;
    for(const id of ["map","picked","status","results"])el(id).replaceChildren();
  }
  function close(){
    const s=session;
    session=null;
    if(dialog.open)dialog.close();
    release(s);
  }
  el("close").onclick=close;
  dialog.onclose=()=>{if(!dialog.open)close();};
  const nearbyNames={all:"全部支撑情况",direct:"同对有直接拟合点",separate:"两端各有点，无共同直接点",
                     single:"仅一端附近有点",empty:"两端附近均无点"};
  const pxList=pair=>pair.map(v=>v>0&&v<.001?"<0.001":digits(v,v<10?3:1)).join(" / ")+" 像素";
  const length=r=>Math.hypot(...r.adjusted);
  // 放大时只改变图形比例，不挪动任何一个量测端点。
  function endpointStyles(points){
    const numbered=(xy,label,background)=>new ol.style.Style({
      geometry:new ol.geom.Point(xy),zIndex:2,
      image:new ol.style.Circle({radius:label.length>1?14:10,
        fill:new ol.style.Fill({color:background}),stroke:new ol.style.Stroke({color:"#fff",width:2})}),
      text:new ol.style.Text({text:label,font:"bold 12px sans-serif",fill:new ol.style.Fill({color:"white"})})
    });
    const [a,b]=points,line=new ol.geom.LineString(points);
    const distance=Math.hypot(a[0]-b[0],a[1]-b[1]);
    const stroke=(color,width)=>new ol.style.Style({geometry:line,stroke:new ol.style.Stroke({color,width}),zIndex:1});
    const separate=[stroke("white",4),stroke("#172641",2),numbered(a,"1","#125d9c"),numbered(b,"2","#904500")];
    const together=numbered(a,"1·2","#233859");
    return (_,resolution)=>distance/resolution<23?together:separate;
  }
  function highlightRow(s){
    for(const b of el("results").querySelectorAll("button[data-marker]")){
      if(Number(b.dataset.marker)===s.selected)b.setAttribute("aria-current","true");
      else b.removeAttribute("aria-current");
    }
  }
  function pointLink(s,i,r){
    const b=selector(r.track,()=>pick(s,i,true));
    b.dataset.marker=i;
    b.setAttribute("aria-label",r.track+" · 像对 "+edgeLabel(r.edge));
    return b;
  }
  function mapScale(map){
    const scale=node("div");
    scale.id="jsup-scale";
    el("map").append(scale);
    const view=map.map.getView();
    function render(){
      const c=view.getCenter(),res=view.getResolution();
      if(!c||!Number.isFinite(res))return;
      // 经纬图的横向格距随纬度变化。极区投影使用月球点比例尺。
      const metres=map.projection===MoonMap.GEO?
        res*MoonMap.R*Math.PI/180*Math.cos(c[1]*Math.PI/180):
        ol.proj.getPointResolution(view.getProjection(),res,c);
      scale.textContent=metres<.000001?"图心横向尺度未定义":
        "图心横向约 "+(metres<1?digits(metres*100,2)+" 厘米":digits(metres,2)+" 米")+" / 屏幕像素";
      if(metres<1)scale.textContent+=" · 仅放大量测图形";
    }
    view.on(["change:resolution","change:center"],render);render();
  }
  function pick(s,i,zoom,detail=false){
    const r=s.reply.markers[i];
    if(!r)return;
    const points=r.coords.map(p=>s.map.fromGeo(p));
    s.highlight.clear();
    const marker=new ol.Feature(new ol.geom.MultiPoint(points));
    marker.setStyle(endpointStyles(points));
    s.highlight.addFeature(marker);
    s.selected=i;s.detail=detail;
    highlightRow(s);
    const locate=selector("定位两端",()=>{
      s.detail=true;
      s.map.fitPoints(r.coords,false,true);
    });
    locate.id="jsup-endpoints";
    locate.title="放大查看两个独立量测的月面位置。端点重叠时会合并标记。";
    const buttons=node("div",undefined,"cn-row");
    buttons.append(node("strong",r.track),node("span",zone[r.zone]),node("span",undefined,"spacer"),
      locate);
    if(s.reply.origin){
      const button=node("button","核对原像");
      button.id="jsup-original";
      if(s.viewMeasurement)button.textContent="核对重测位置";
      button.onclick=()=>s.viewMeasurement?s.viewMeasurement(r):window.jointObservations.open(s.reply,r);
      buttons.append(button);
    }
    if(r.nearby?.track){
      const link=node("button","查看最近拟合点");
      link.id="jsup-nearest";
      link.title="查看同一像对直接量测的拟合地物。按两端距离中的较大值选择最近者。";
      link.onclick=()=>window.jointObservations.openFit(s.reply,r);
      buttons.append(link);
    }
    const components=r.adjusted.map(v=>digits(v,3)).join(" / ");
    const coords=r.coords.map(([x,y],j)=>(j?"② ":"① ")+s.reply.scenes[r.edge[j]]+" ("+digits(x,7)+"°, "+digits(y,7)+"°)");
    const line=r.previous?r.location+" 版位置 · 两端平面差 A "+digits(Math.hypot(...r.previous),3)+
      " m · B "+digits(length(r),3)+" m · 差 "+difference(r.delta)+" m":
      "平面差 "+digits(length(r),3)+" m · ΔX / ΔY  "+components+" m";
    el("picked").replaceChildren(buttons,node("div",line),
      node("div",coords.join("  →  "),"muted"));
    if(r.nearby){
      const m=r.nearby;
      const text=(m.comparison?"A · ":"")+nearbyNames[m.group]+" · 两端最近拟合点距离 "+pxList(m.scene_px);
      const detail=m.track?"同对半径内 "+m.count+" / "+m.total+" 个 · 最近直接点 "+m.track+
        " 距两端 "+pxList(m.nearest_px):"两景间没有保留的直接拟合点";
      const message=m.center_m?
        "邻域 "+m.samples+" 个拟合点 · 中位 ΔX / ΔY "+m.center_m.map(v=>digits(v,2)).join(" / ")+
        " m · 中位离散 "+digits(m.dispersion_m,2)+" m · "+
        (m.comparison?"同一邻域偏离 A "+digits(m.departure_m,3)+" m / B "+digits(m.comparison.departure_m,3):
                      "本点偏离 "+digits(m.departure_m,2))+" m":
        "半径内有平面差的直接拟合点 "+m.samples+" 个，不足 3 个，不估计邻域偏移。";
      const row=node("div",message);
      row.id="jsup-departure";
      row.title="邻域中心为各分量中位数。中位离散为各拟合点到该中心的距离中位数，本点偏离为本次调参量测到该中心的距离。";
      buttons.after(node("div",text+"。"+detail),row);
      if(m.comparison){
        const b=m.comparison;
        const other=node("div","B 两端原像位移 "+pxList(b.displacement_px)+
          " · 若随 B 重算，有 "+b.count+" 个共同直接点（"+nearbyNames[b.group]+"）");
        other.id="jsup-fine-support";
        if(b.group!==m.group)other.className="warning";
        row.before(other);
      }
    }
    el("picked").scrollTop=0;
    if(zoom)s.map.fitPoints(r.coords,false,detail);
  }
  const cellName=(id,n)=>[Math.floor(id/n)+1,id%n+1].join(" / ");
  function selectCell(s,id){
    if(!live(s)||!s.reply?.spatial)return;
    s.cell=id;
    el("mode").value=id===null?"cell":"point";
    update(s);
  }
  function cellView(s,spatial,layer){
    const {grid,cell_m:size}=spatial,[x0,y0,x1,y1]=grid.extent;
    const gridProjection=layer.getSource().getProjection();
    const {divisions:n}=s.reply.options;
    const map=s.map;
    const view=map.map.getView();
    if(spatial.lines.length){
      const lines=spatial.lines.map(([a,b,c,d])=>{
        const points=[];
        const count=Math.ceil(Math.max(c-a,d-b)/8);
        for(let i=0;i<=count;i++){
          points.push([x0+(a+(c-a)*i/count)*size/spatial.step,y1-(b+(d-b)*i/count)*size/spatial.step]);
        }
        return points;
      });
      const geom=new ol.geom.MultiLineString(lines).transform(gridProjection,map.projection);
      const gridLines=new ol.layer.Vector({
        source:new ol.source.Vector({wrapX:false,features:[new ol.Feature(geom)]}),
        style:new ol.style.Style({stroke:new ol.style.Stroke({color:"rgba(20,49,90,.45)",width:1})})
      });
      map.map.getLayers().insertAt(map.map.getLayers().getArray().indexOf(s.layers.markers),gridLines);
      s.layers.grid=gridLines;
      gridLines.setVisible(s.cell!==null||el("mode").value==="cell");
    }
    const fit=()=>{
      const x=x0+s.cell%n*size,y=y1-Math.floor(s.cell/n)*size;
      const bounds=ol.proj.transformExtent([x,Math.max(y-size,y0),Math.min(x+size,x1),y],
        gridProjection,map.projection,8);
      if(bounds.every(Number.isFinite)&&!ol.extent.isEmpty(bounds)){
        view.cancelAnimations();
        view.fit(bounds,{padding:[32,32,32,32]});
      }
    };
    el("cell-fit").hidden=s.cell===null;
    map.map.updateSize();
    if(s.cell!==null)fit();
    el("cell-fit").onclick=fit;
    map.map.on("singleclick",e=>{
      if(!live(s)||s.map!==map||el("mode").value!=="cell")return;
      // Use the same projection and masked overlay as the visible AOI.
      const visible=["sampled","untested"].some(k=>{
        const l=s.layers[k];
        return l.getVisible()&&l.getData?.(e.pixel)?.[3]>0;
      });
      if(!visible)return;
      const [x,y]=ol.proj.transform(e.coordinate,map.projection,gridProjection);
      if(!(x>=x0&&x<x1&&y>y0&&y<=y1))return;
      const id=Math.floor((y1-y)/size)*n+Math.floor((x-x0)/size);
      if(spatial.metrics.some(c=>c.id===id))selectCell(s,id);
    });
  }
  function cellReport(s,entry){
    const name=cellName(entry.id,s.reply.options.divisions);
    const bar=node("div",undefined,"cn-row");
    const back=selector("返回网格",()=>selectCell(s,null));back.id="jsup-cell-back";
    bar.append(node("strong","行 / 列　"+name),node("span",undefined,"spacer"),back);
    const pane=el("status");
    pane.replaceChildren(bar);
    if(!entry.used){
      pane.append(node("p","这格没有两端同格的可用量测，无法评估本格误差。","warning"));
      return;
    }
    pane.append(node("p",entry.points+" 个地物 · "+entry.used+" 组量测 · "+entry.scenes+" 景 · "+entry.edges+" 个像对"));
    if(s.contrast){
      pane.append(node("p","相对平面 RMSE（米）　A "+digits(entry.previous,3)+"　B "+digits(entry.rmse,3)+
        "　差 "+difference(entry.delta)),node("p",s.reply.contrast+" 版位置分格 · 变小 "+entry.shorter+" · 变大 "+entry.longer+
        " · 不变 "+(entry.used-entry.shorter-entry.longer)));
    }else pane.append(node("p","相对平面差（米）　RMSE "+digits(entry.rmse,3)+"　P90 "+digits(entry.p90,3)));
    if(entry.points===1)pane.append(node("p","只有一个地物，多对量测可能共享同一地物。","warning"));
  }
  function showMap(s){
    const {markers,spatial,region}=s.reply;
    const all=markers.flatMap(m=>m.coords);
    const map=s.map=new MoonMap.PairMap(el("map"),editor,null,{measurementDetail:true});
    if(region)map.show([],fromStored(region),region);
    else map.showPoints(all);
    if(markers.length)map.fitPoints(all,!!region);
    mapScale(map);
    el("fit").disabled=!markers.length;
    el("fit").onclick=()=>{s.detail=false;map.fitPoints(all);};
    el("region").disabled=!region;
    el("region").onclick=()=>{s.detail=false;map.fit("region");};
    el("divisions").disabled=!region;
    for(const key of ["sampled","untested","selection"]){
      if(key!=="selection")el(key).parentNode.hidden=!spatial;
      if(!spatial?.[key])continue;
      const bytes=Uint8Array.from(atob(spatial[key]),c=>c.charCodeAt(0));
      const url=URL.createObjectURL(new Blob([bytes],{type:"image/png"}));
      s.urls.push(url);
      s.layers[key]=map.overlay(spatial.grid,url);
      s.layers[key].setVisible(key==="selection"||el(key).checked);
    }
    const points=new ol.source.Vector({wrapX:false});
    const features=markers.map((r,i)=>new ol.Feature({geometry:new ol.geom.MultiPoint(r.coords.map(p=>map.fromGeo(p))),index:i}));
    points.addFeatures(features);
    const cyan=pointStyle("#82e9ff",3.8,"#113459");
    const pink=pointStyle("#ff829a",4,"#502336"),neutral=pointStyle("#fafafa",3.8,"#484c52");
    const style=s.contrast?feature=>{
      const delta=markers[feature.get("index")].delta;
      return delta>1.e-6?pink:delta< -1.e-6?cyan:neutral;
    }:cyan;
    s.layers.markers=new ol.layer.Vector({source:points,style});
    s.layers.markers.setVisible(el("markers").checked);
    map.map.addLayer(s.layers.markers);
    s.highlight=new ol.source.Vector({wrapX:false});
    map.map.addLayer(new ol.layer.Vector({source:s.highlight}));
    if(spatial)cellView(s,spatial,s.layers.sampled);
    map.map.on("singleclick",e=>{
      if(!live(s)||s.map!==map||el("mode").value==="cell")return;
      const i=map.map.forEachFeatureAtPixel(e.pixel,f=>{
        const index=f.get("index");
        return Number.isInteger(index)?index+1:undefined;
      },{hitTolerance:5,layerFilter:l=>l===s.layers.markers});
      if(Number.isInteger(i))pick(s,i-1,false);
    });
    instructions(s);
  }
  function instructions(s){
    el("picked").textContent=el("mode").value==="cell"?
      "点击有色网格或右侧的行列号，查看本格的地物和量测。网格按等面积投影从左上角起算。":
      s.reply.markers.length?"点击地图上的量测查看两个原像对应位置和相对平面差。":"当前条件没有可定位的有效量测。";
  }
  for(const key of ["markers","sampled","untested"])el(key).onchange=()=>session?.layers[key]?.setVisible(el(key).checked);


  function stats(s){
    const {summary:r,spatial:g,by_scene:sc,markers,options:o}=s.reply;
    const {rmse,median,p90}=r.adjusted;
    const pane=el("status");
    const tested=sc.filter(v=>v.used).length;
    pane.replaceChildren(node("strong",`采用 ${r.used} / ${r.total} 条 · ${r.points} 个地物 · 涉及 ${tested} 景`),
      node("p",`相机解平面差（米）\nRMSE ${digits(rmse,3)}　中位 ${digits(median,3)}　P90 ${digits(p90,3)}`));
    if(s.contrast){
      pane.replaceChildren(node("strong",`共同 ${r.used} 对 · ${r.points} 个地物 · 涉及 ${tested} 景`),
        node("p",`相对平面 RMSE（米）　A ${digits(r.previous.rmse,3)}　B ${digits(r.adjusted.rmse,3)}`),
        node("p",`${s.reply.contrast} 版位置 · 变小 ${r.shorter} · 变大 ${r.longer} · 不变 ${r.used-r.shorter-r.longer}`));
    }
    if(s.fineDirection)pane.append(node("p","同版相机 · A 原量测 · B "+s.fineDirection+" · 全部筛选页","muted"));
    if(s.reply.nearby){
      const {group,summary,radius}=s.reply.nearby,g=summary[group];
      const n=summary.all.pairs-summary.direct.pairs;
      const inside=summary.all.inside_hulls-summary.direct.inside_hulls;
      const explain=node("details");
      pane.append(node("p","每端 "+radius+" 像素 · "+nearbyNames[group]+" · "+g.links+" 个像对"+
        (g.no_link?"。其中 "+g.no_link+" 组在对应像对上没有保留的直接拟合点。":"")));
      explain.append(node("summary","局部支撑、统计范围和偏移说明"),
        node("p",(n?"分组前有 "+n+" 组在两端邻域内找不到同一直接拟合点。":summary.all.pairs?"全部量测对在两端邻域内都有共同的直接拟合点。":"当前范围暂无可核对的拟合点。")+
          (inside?"其中 "+inside+" 组两端仍在各自拟合凸包内。":"")+
          "像素半径对应的月面距离因景而异。点数和局部偏差只用于复核。","muted"));
      if(s.reply.nearby.fixed_at==="original"){
        const info=s.reply.nearby;
        pane.append(node("p","按 A 原量测固定分组 · 随 B 重算后 "+info.changed_count+
          " 组点数变化，"+info.changed_group+" 组分类变化","muted"));
        explain.append(node("p","用 A 原量测选定拟合点，比较 A、B 到同一批拟合点偏移中心的距离。切换位置只改变地图和落格。表中的 B 点数按 B 的原像位置另算，点数相同也可能换了地物。"));
      }
      explain.append(
        node("p","以每一端原图量测为圆心，只数原平差保留、两端均在半径内的直接拟合地物。分别邻近不同地物或经第三景连接，均不算共同直接点。"),
        node("p","至少 3 个直接点有平面差时，以 ΔX 和 ΔY 的中位数作为邻域中心。中位离散表示这些点到中心的距离中位数，偏离表示本次调参量测到中心的距离。没有据此修改或剔除任何点。"));
      pane.append(explain);
    }
    if(r.rejected||r.missing||r.total!==r.used)pane.append(node("p",
      `剔除 ${r.rejected} 条 · 无解算位置 ${r.missing} 条。${o.scope==="common"?"只计四种方法均成功的对应。":""}剔除与缺测可重叠。`,"muted"));
    if(g){
      pane.append(node("p",`区内 ${r.inside} · 区外 ${r.outside} · 跨界 ${r.boundary} · 未核实 ${r.unknown}`),
        node("p",`有样本 ${g.tested} / ${g.cells} 格 · 格宽约 ${digits(g.cell_m,1)} 米 · 同格计入，跨格 ${r.straddling} 条。`));
      if(!g.tested)pane.append(node("p","研究区内没有同格样本，不能用外围量测推断区内精度。","warning"));
      if(o.area==="current")pane.append(node("p","按当前保存范围重新统计位置。样本沿用原分组，相机解保持不变。","muted"));
    }else pane.append(node("p","平差时未保存研究区。可选择当前保存的研究区对照量测位置。","muted"));
    if(g?.unrepresented)pane.append(node("p",g.unrepresented+" 条量测所在的小片区域未被采样网格表示，仅计入总体统计。","muted"));
    const cell=g?.metrics.find(v=>v.id===s.cell);
    if(cell)cellReport(s,cell);
    if((cell?.used??r.used)>markers.length)pane.append(node("p","统计用全部样本，地图仅显示"+(s.contrast?"变化量最大的 ":"平面差最大的 ")+markers.length+" 条。可按影像或像对缩小范围。","muted"));
    el("caution").textContent=(o.purpose==="check"?"终检留出仅作检验，请勿据此调参。":o.purpose==="fit"?
      "拟合统计已排除被求解器剔除的量测。":"调参样本不能充当独立检验。")+"样本只代表实际量测位置，同格其他位置仍未检验。平面差为后景减前景，不能代表绝对精度。";
  }
  function rows(s){
    const data=s.reply,box=el("results");
    if(!data)return;
    const mode=el("mode").value;
    const body=[],keys=[];
    const link=(ids,text,tooltip)=>{
      const b=selector(text,()=>focus(s,ids));
      b.title=tooltip;b.setAttribute("aria-label",tooltip);
      return b;
    };
    if(mode==="cell"){
      const n=data.options.divisions;
      keys.push("行 / 列（1 起）","地物","量测",...(s.contrast?["A RMSE","B RMSE"]:["RMSE m","P90 m"]));
      for(const c of data.spatial.metrics){
        const cell=selector(cellName(c.id,n),()=>selectCell(s,c.id));
        cell.dataset.cell=c.id;
        cell.title=c.used?c.scenes+" 景 · "+c.edges+" 个像对":"无同格样本";
        body.push([cell,c.points??0,c.used,metric(s.contrast?c.previous:c.rmse),metric(s.contrast?c.rmse:c.p90)]);
      }
    }else if(mode==="point"&&s.contrast){
      keys.push("地物","像对","A（米）","B（米）","差 B−A");
      for(const [i,r] of data.markers.entries()){
        body.push([pointLink(s,i,r),edgeLabel(r.edge),metric(Math.hypot(...r.previous)),
          metric(length(r)),metric(r.delta,true)]);
      }
    }else if(mode==="point"){
      keys.push("地物","像对",...(data.nearby?["同对近点","偏离 m"]:["位置"]),"平面差 m");
      for(const [i,r] of data.markers.entries()){
        body.push([pointLink(s,i,r),edgeLabel(r.edge),...(data.nearby?[r.nearby.count,metric(r.nearby.departure_m)]:[zone[r.zone]]),metric(length(r))]);
      }
    }else{
      const cam=mode==="camera";
      if(s.contrast)keys.push(cam?"影像":"像对","共同","区内","A RMSE","B RMSE");
      else keys.push(cam?"影像":"像对","采用 / 全部","区内","RMSE m","P90 m");
      for(const r of (cam?data.by_scene:data.edges)){
        if(cam&&data.options.focus.length&&!r.total)continue;
        const ids=cam?[r.index]:r.edge;
        const label=ids.map(id=>data.scenes[id]).join(" + ");
        if(s.contrast){
          body.push([link(ids,cam?edgeLabel(ids)+" · "+label:edgeLabel(ids),label),r.used,
            data.region?r.inside:"—",metric(r.previous.rmse),metric(r.adjusted.rmse)]);
          continue;
        }
        body.push([link(ids,cam?edgeLabel(ids)+" · "+label:edgeLabel(ids),label),r.used+" / "+r.total,
          data.region?r.inside:"—",metric(r.adjusted.rmse),metric(r.adjusted.p90)]);
      }
    }
    box.replaceChildren();
    if(!body.length){box.append(node("p","此范围暂无量测记录。","muted"));return;}
    let sort=mode==="point"?(s.contrast?4:3):1,descending=true;
    function draw(){
      const value=row=>typeof row[sort]==="object"?(row[sort].dataset.numeric??row[sort].textContent):String(row[sort]);
      const ordered=body.slice().sort((a,b)=>{
        const x=value(a),y=value(b);
        if(x==="—"||y==="—")return (x==="—")-(y==="—");
        const asNumber=t=>mode==="cell"&&sort===0?NaN:Number(t.replaceAll(",","").split(" / ")[0]);
        const vx=asNumber(x),vy=asNumber(y);
        return (descending?-1:1)*(Number.isFinite(vx)&&Number.isFinite(vy)?vx-vy:x.localeCompare(y,"zh-CN",{numeric:true}));
      });
      let n=150;
      function show(){
        const table=s.table(keys,ordered.slice(0,n));
        Array.from(table.tHead.rows[0].cells).forEach((th,i)=>{
          if(i===sort)th.setAttribute("aria-sort",descending?"descending":"ascending");
          th.replaceChildren(selector(keys[i]+(i===sort?(descending?" ↓":" ↑"):""),()=>{
            descending=i===sort?!descending:true;sort=i;draw();
          }));
        });
        box.replaceChildren(table);
        highlightRow(s);
        if(ordered.length>n)box.append(selector("再显示 "+Math.min(150,ordered.length-n)+" 条",()=>{n+=150;show();}));
      }
      show();
    }
    draw();
  }
  function focus(s,ids){
    s.focus=ids;s.cell=null;
    const sel=el("scene");
    sel.querySelector("option[value=pair]")?.remove();
    if(ids.length===2){
      sel.add(new Option("像对 "+edgeLabel(ids)+" · "+ids.map(i=>s.reply.scenes[i]).join(" + "),"pair"));
      sel.value="pair";
    }else sel.value=ids.length?String(ids[0]):"";
    el("mode").value=ids.length===2?"point":"edge";
    update(s);
  }
  function listCoverage(info){
    const filter=el("coverage");
    filter.replaceChildren();
    for(const [key,label] of Object.entries(nearbyNames)){
      const item=new Option(label+(info?" · "+digits(info.summary[key].pairs):""),key);
      filter.add(item);
    }
    filter.value=info?.group||"all";
    el("near-hint").textContent=info?"已按 "+info.radius+" 像素统计":"";
  }
  function changeNearby(){
    const s=session;
    if(!s?.canNearby||!live(s))return;
    if(!el("local").hidden){
      if(!el("radius").reportValidity())return;
      s.nearby={radius:el("radius").valueAsNumber,group:el("coverage").value};
    }else s.nearby=null;
    s.cell=null;
    update(s,true);
  }
  el("near").onclick=()=>{
    const active=el("local").hidden;
    el("local").hidden=!active;
    el("near").setAttribute("aria-expanded",String(active));
    el("near").textContent=active?"关闭局部支撑":"局部支撑";
    if(!active){el("radius").value="1024";listCoverage(null);}
    changeNearby();
  };
  el("local").onsubmit=e=>{e.preventDefault();changeNearby();};
  el("coverage").onchange=changeNearby;
  el("near-csv").onclick=async()=>{
    const s=session;
    if(!s?.reply?.nearby||!live(s)||!s.nearbyExport)return;
    const ticket=s.ticket,button=el("near-csv"),hint=el("near-hint");
    const current=()=>live(s)&&ticket===s.ticket;
    button.disabled=true;hint.textContent="核对完整分组…";
    try{
      const blob=await s.nearbyExport(s.request,s.reply.contrast);
      if(current()){
        s.saveNearby(blob);
        hint.textContent="已导出当前范围的全部可用调参量测";
      }
    }catch(e){if(current())hint.textContent=e.message;}
    finally{if(current())button.disabled=el("radius").valueAsNumber!==s.nearby.radius;}
  };
  el("radius").oninput=()=>{
    el("near-csv").disabled=true;
    const last=session?.nearby?.radius;
    el("near-hint").textContent="当前 "+last+" 像素 · 修改后请重算";
  };
  async function update(s,keepPoint=false){
    const previous=keepPoint&&s.reply?.markers[s.selected],detail=s.detail;
    const ticket=++s.ticket;
    el("near-csv").disabled=true;
    release(s);
    const msg=el("message");
    el("pane").hidden=true;
    el("back").hidden=!s.focus.length;
    msg.hidden=false;msg.className="muted";msg.textContent="核对相机版本及量测位置…";
    try{
      if(s.nearby){
        el("radius").value=s.nearby.radius;
        el("near-hint").textContent="核对原平差保留的量测…";
      }
      const request={...s.options,...(s.nearby?{nearby:s.nearby}:{}),scope:el("scope").value,revision:s.saved,
        area:el("area").value,focus:s.focus,cell:s.cell,divisions:Number(el("divisions").value)};
      const reply=await s.inspect(request,s.contrast?el("location").value:null);
      if(!live(s)||s.ticket!==ticket)return;
      s.reply=reply;
      if(reply.nearby){
        s.request=request;
        const dirty=el("radius").valueAsNumber!==reply.nearby.radius;
        listCoverage(reply.nearby);
        if(dirty)el("near-hint").textContent+=" · 修改后请重算";
        el("near-csv").disabled=dirty||!reply.markers.length;
      }
      msg.hidden=true;
      el("pane").hidden=false;
      el("mode").querySelector("option[value=cell]").disabled=!reply.spatial;
      if(el("mode").value==="cell"&&!reply.spatial)el("mode").value="edge";
      stats(s);rows(s);showMap(s);
      if(previous){
        const i=reply.markers.findIndex(m=>m.track===previous.track&&
          m.edge[0]===previous.edge[0]&&m.edge[1]===previous.edge[1]);
        if(i>=0)pick(s,i,true,detail);
      }
      el("report").scrollTop=0;
    }catch(err){
      if(!live(s)||s.ticket!==ticket)return;
      release(s);el("pane").hidden=true;
      el("near-hint").textContent="";
      msg.hidden=false;msg.className="error";msg.textContent=err.message;
      msg.append(" ",selector("重试",()=>update(s)));
    }
  }
  el("mode").onchange=()=>{
    const s=session;
    if(!s?.reply)return;
    if(s.cell!==null){s.cell=null;update(s);return;}
    s.highlight.clear();s.selected=null;s.detail=false;
    s.layers.grid?.setVisible(el("mode").value==="cell");
    rows(s);instructions(s);
  };
  el("scene").onchange=()=>{
    const id=el("scene").value;
    if(id!=="pair")focus(session,id===""?[]:[Number(id)]);
  };
  el("back").onclick=()=>focus(session,[]);
  for(const key of ["divisions","scope","area","location"])el(key).onchange=()=>{
    if(session.cell!==null&&key!=="location"){
      session.cell=null;
      el("mode").value="cell";
    }
    update(session,key==="location");
  };
  function open(params){
    close();
    const s=session={...params,task:current.id,saved:current.revision,focus:[],cell:null,urls:[],ticket:0};
    el("purpose").textContent=s.title+" · "+s.options.solution_sha256.slice(0,8);
    const area=el("area");
    area.replaceChildren(new Option(s.region?"解算范围 · 版本 "+s.revision:"解算时无研究区","frozen"));
    if(current.region&&(!s.region||current.revision!==s.revision))area.add(new Option("当前保存范围 · 版本 "+s.saved,"current"));
    area.disabled=area.length===1;
    el("scene").replaceChildren(new Option("全部影像",""),...s.scenes.map((v,i)=>new Option(v,i)));
    el("near").hidden=!s.canNearby;
    el("local").hidden=true;el("near").setAttribute("aria-expanded","false");
    el("near").textContent="局部支撑";el("radius").value="1024";listCoverage(null);
    el("location").hidden=el("changes").hidden=!s.contrast;
    el("location").options[0].textContent=s.fineDirection?"A 原量测位置":"参照 A 的位置";
    el("location").options[1].textContent=s.fineDirection?"B "+s.fineDirection+"位置":"当前 B 的位置";
    el("location").value="B";
    el("symbol").hidden=el("scope").hidden=!!s.contrast;
    el("scope").value=s.options.scope;
    el("mode").value="edge";el("divisions").value="16";
    for(const key of ["markers","sampled","untested"])el(key).checked=true;
    dialog.showModal();update(s);
  }
  window.jointSupport={open,close,difference};
})();
