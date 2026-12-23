"use strict";
(() => {
  // Only rows from completed inspections are used. Opening a comparison never
  // evaluates another DEM or exposes a new set of check orbits.
  const roleNames={product:"主产品",stereo:"纯立体",nac:"仅 NAC",shadowcam:"仅 ShadowCam"};
  const supportNames={pure:"均为纯立体",same_fill:"补缺类型相同",changed:"支撑类型有变化"};
  const series=["bias","rmse","mae","median","nmad","p90","p95","minimum","maximum"];
  const kinds={worst:"变差",best:"改善"};
  function install(s,{el,fmt,download,draw,pick,tool,notify}){
    let mode="worst",layer=null,focus=null;
    const option=el("method").querySelector('[value="spots"]');
    function clear(){
      if(layer){s.map.removeLayer(layer);layer=null;}
      focus=null;delete el("map").dataset.spots;
    }
    function reset(){
      clear();option.disabled=option.hidden=true;
    }
    function locate(cell,jump){
      const p=cell[mode];
      if(!p||!s.stats?.spots)return;
      const xy=[p.x,p.y];
      tool(s,"point");
      if(jump){
        s.map.getView().setCenter(xy);
        s.map.getView().setResolution(s.grid.resolution_m/3);
      }
      focus={xy,cell,p};
      pick(s,xy);
    }
    function click(event){
      if(!layer||s.tool!=="point")return false;
      const cell=s.map.forEachFeatureAtPixel(event.pixel,f=>f.get("spotCell"),
        {layerFilter:v=>v===layer,hitTolerance:4});
      if(!cell)return false;
      locate(cell,false);return true;
    }
    function marks(active){
      clear();
      if(!active||!s.stats?.spots)return;
      const features=s.stats.spots.cells.filter(c=>c[mode]).map(c=>new ol.Feature({
        geometry:new ol.geom.Point([c[mode].x,c[mode].y]),spotCell:c
      }));
      const color=mode==="worst"?"#ff865e":"#34e4bf";
      const style=new ol.style.Style({image:new ol.style.Circle({radius:4.5,fill:new ol.style.Fill({color}),
        stroke:new ol.style.Stroke({color:"#102132",width:1.3})})});
      layer=new ol.layer.Vector({source:new ol.source.Vector({features,wrapX:false}),style,zIndex:8});
      s.map.addLayer(layer);
      el("map").dataset.spots=String(features.length);
    }
    function readout(root){
      if(!focus||s.point!==focus.xy)return;
      const {cell,p}=focus;
      const d=node("div",undefined,"rv-spot-point");
      d.append(node("strong",`光斑 · 轨道 ${p.orbit}`),
        node("p",p.spot,"muted"),
        node("p",`高差 ${fmt(p.a,3)} → ${fmt(p.b,3)} m`),
        node("p",`绝对高差${p.delta>0?"增加":"减小"} ${fmt(Math.abs(p.delta),3)} m`),
        node("p",`分区 ${cell.cell} · 同点 ${fmt(cell.n)} 个 · RMSE ${fmt(cell.rmse_a)} → ${fmt(cell.rmse_b)} m`),
        node("p","下方栅格值是格内有效光斑的平均高差。","muted"));
      const back=node("button","返回同点对照");
      back.onclick=()=>el("paired-spots")?.scrollIntoView({block:"start"});
      d.append(back);
      root.prepend(d);root.scrollIntoView({block:"nearest"});
    }
    function exportLayers(data){
      const fields=["common","gained","lost","neither","better","worse","orbits","orbit_better","orbit_worse","orbit_rmse_a","orbit_rmse_b"];
      const out=[["run_a","run_b","group","footprint_diameter_m","role",...fields,
        ...["a","b"].flatMap(key=>series.map(k=>key+"_"+k+"_m"))]];
      for(const l of data.layers)out.push([s.book.run,s.second.book.run,data.purpose,data.diameter,l.role,
        ...fields.map(k=>l[k]),...["a","b"].flatMap(key=>series.map(k=>l[key]?.[k]))]);
      download(out.map(row=>row.join(",")).join("\r\n"),"lunar-height-paired.csv");
    }
    function report(box,data){
      const main=data.layers[0],pair=(v,w)=>`${fmt(v)} → ${fmt(w)} m`;
      const root=node("div",undefined,"rv-seams");
      root.id="rv-paired-spots";
      root.append(node("strong",data.purpose==="tune"?"同点对照 · 调参组":"同点对照 · 已使用的终检组"),
        node("p",`${fmt(main.common)} 个共同光斑 · ${fmt(main.orbits)} 轨 · ${data.diameter?fmt(data.diameter)+" m 直径":"中心取样"}`),
        node("p",`新增 ${fmt(main.gained)} · 失去 ${fmt(main.lost)} · 两版均缺 ${fmt(main.neither)} 个`,"muted"));
      const line=node("div",undefined,"button-row");
      if(main.common){
        root.append(node("strong","RMSE "+pair(main.a.rmse,main.b.rmse)),
          node("p","偏差 "+pair(main.a.bias,main.b.bias)),
          node("p",`绝对高差减小 ${fmt(main.better)} 个，增加 ${fmt(main.worse)} 个，不变 ${fmt(main.common-main.better-main.worse)} 个。`));
        const buttons={};
        for(const [key,title] of Object.entries(kinds)){
          const candidates=data.cells.filter(c=>c[key]).sort((c,d)=>Math.abs(d[key].delta)-Math.abs(c[key].delta));
          if(!candidates.length)continue;
          const go=buttons[key]=node("button","定位"+title+"点");
          go.dataset.spot=key;
          go.onclick=()=>{
            mode=key;el("method").value="spots";draw(s);
            locate(candidates[0],true);
            notify("已定位绝对高差变化最大的光斑。点击其他标记复核，缩放至全图查看分布。");
          };
          line.append(go);
        }
        mode=buttons.worst?"worst":"best";
        option.disabled=option.hidden=!buttons[mode];
      }
      const csv=node("button","导出 CSV");
      csv.onclick=()=>exportLayers(data);line.append(csv);
      root.append(line);
      if(main.common)root.append(node("p","全区分为 16 × 16 格，每格只标出所选方向变化最大的光斑。橙色变差，绿色改善。","muted"));
      const more=node("details");
      more.append(node("summary","按轨道、分源与支撑类型对照"));
      if(main.common){
        more.append(node("p",`整轨等权 RMSE ${pair(main.orbit_rmse_a,main.orbit_rmse_b)}`),
          node("p",`逐轨 RMSE 降低 ${fmt(main.orbit_better)} 轨，升高 ${fmt(main.orbit_worse)} 轨。每轨先求均方，再按轨等权汇总开方。`,"muted"));
      }
      for(const l of data.layers){
        more.append(node("strong",`${roleNames[l.role]} · ${fmt(l.common)} 个同点`));
        if(!l.common)continue;
        more.append(node("p","RMSE "+pair(l.a.rmse,l.b.rmse)),
          node("p","绝对 P95 "+pair(l.a.p95,l.b.p95)));
      }
      for(const [key,q] of Object.entries(data.support)){
        if(q.n)more.append(node("strong",`${supportNames[key]} · ${fmt(q.n)} 个同点`),node("p","RMSE "+pair(q.rmse_a,q.rmse_b)));
      }
      more.append(node("p","每个图层单独取两版共同有值的光斑。不同图层的样本范围可能不同。支撑类型仅统计主产品。","muted"));
      root.append(more,node("p",data.purpose==="tune"?"用于调参比较，独立绝对精度待检验。":"终检已使用。同点对比不能恢复盲检资格。","muted"));
      box.append(root);
      if(line.getBoundingClientRect().bottom>el("right").getBoundingClientRect().bottom)box.scrollIntoView({block:"start"});
    }
    return {report,marks,readout,click,reset};
  }
  window.resultSpots={install};
})();
