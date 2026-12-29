"use strict";
(() => {
  // Only rows from completed inspections are used. Opening a comparison never
  // evaluates another DEM or exposes a new set of check orbits.
  const roleNames={product:"主产品",stereo:"纯立体",nac:"仅 NAC",shadowcam:"仅 ShadowCam"};
  const supportNames={pure:"均为纯立体",same_fill:"补缺类型相同",changed:"支撑类型有变化"};
  const series=["bias","rmse","mae","median","nmad","p90","p95","minimum","maximum"];
  const kinds={worst:"变差",best:"改善"};
  const groups={
    tune:["调参组","用于调参比较，独立绝对精度待检验。"],
    check:["已使用的终检组","终检已使用。同点对比不能恢复盲检资格。"],
    comparison_only:["仅作高程对照","不参与平差或融合权重拟合，不能作为独立精度检验。"]
  };
  function install(s,{el,fmt,download,draw,pick,tool,notify}){
    let mode="worst",both=false,layer=null,focus=null;
    const option=el("method").querySelector('[value="spots"]');
    function clear(){
      if(layer){s.map.removeLayer(layer);layer=null;}
      focus=null;delete el("map").dataset.spots;
    }
    function reset(){
      clear();both=false;option.disabled=option.hidden=true;
    }
    function locate(cell,jump,kind=mode){
      const p=cell[kind];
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
      const mark=s.map.forEachFeatureAtPixel(event.pixel,f=>f,
        {layerFilter:v=>v===layer,hitTolerance:4});
      if(!mark)return false;
      locate(mark.get("spotCell"),false,mark.get("direction"));return true;
    }
    function marks(active){
      clear();
      if(!active||!s.stats?.spots)return;
      const features=[];
      const paint=(color,radius)=>({radius,fill:new ol.style.Fill({color}),
        stroke:new ol.style.Stroke({color:"#102132",width:1.3})});
      const styles={
        worst:new ol.style.Style({image:new ol.style.Circle(paint("#ff865e",4.5))}),
        best:new ol.style.Style({image:new ol.style.RegularShape({...paint("#34e4bf",5.4),points:4})})
      };
      for(const cell of s.stats.spots.cells){
        for(const direction of both?["worst","best"]:[mode]){
          const point=cell[direction];
          if(point)features.push(new ol.Feature({geometry:new ol.geom.Point([point.x,point.y]),spotCell:cell,direction}));
        }
      }
      const style=feature=>styles[feature.get("direction")];
      layer=new ol.layer.Vector({source:new ol.source.Vector({features,wrapX:false}),style,zIndex:8});
      s.map.addLayer(layer);
      el("map").dataset.spots=String(features.length);
    }
    function readout(root){
      if(!focus||s.point!==focus.xy)return;
      const {cell,p}=focus;
      const d=node("div",undefined,"rv-spot-point");
      d.append(node("strong",s.stats.spots.external?`外部点 · 观测组序号 ${p.orbit}`:`光斑 · 轨道 ${p.orbit}`),
        node("p",p.spot,"muted"),
        node("p",`高差 ${fmt(p.a,3)} → ${fmt(p.b,3)} m`),
        node("p",`绝对高差${p.delta>0?"增加":"减小"} ${fmt(Math.abs(p.delta),3)} m`),
        node("p",`分区 ${cell.cell} · 同点 ${fmt(cell.n)} 个 · RMSE ${fmt(cell.rmse_a)} → ${fmt(cell.rmse_b)} m`),
        node("p","下方栅格值是格内有效检核点的平均高差。","muted"));
      const back=node("button","返回同点对照");
      back.onclick=()=>el("paired-spots")?.scrollIntoView({block:"start"});
      d.append(back);
      root.prepend(d);root.scrollIntoView({block:"nearest"});
    }
    function exportLayers(data,usage){
      const fields=["common","gained","lost","neither","better","worse","orbits","orbit_better","orbit_worse","orbit_rmse_a","orbit_rmse_b"];
      const out=[["run_a","run_b","group","footprint_diameter_m","role",...fields.map(k=>data.external?k.replace("orbit","observation_group"):k),
        ...["a","b"].flatMap(key=>series.map(k=>key+"_"+k+"_m"))]];
      for(const l of data.layers)out.push([s.book.run,s.second.book.run,usage,data.diameter,l.role,
        ...fields.map(k=>l[k]),...["a","b"].flatMap(key=>series.map(k=>l[key]?.[k]))]);
      download(out.map(row=>row.join(",")).join("\r\n"),"lunar-height-paired.csv");
    }
    // All rows refer to the same common points as the primary RMSE above.
    function groupProfile(main){
      const rows=main.orbit_rows;
      if(!Number.isSafeInteger(main.common)||!Array.isArray(rows)||rows.length!==main.orbits||rows.length<2||rows.length>64||
          rows.some(r=>!r||!Number.isSafeInteger(r.orbit)||!Number.isSafeInteger(r.common)||r.common<1||
            ![r.bias_a,r.bias_b,r.rmse_a,r.rmse_b].every(Number.isFinite)||r.rmse_a<0||r.rmse_b<0)||
          new Set(rows.map(r=>r.orbit)).size!==rows.length||
          rows.reduce((n,r)=>n+r.common,0)!==main.common)return;
      const counts=rows.map(r=>r.common).sort((a,b)=>b-a);
      const top=counts[0]*2>main.common?1:rows.length>=4&&(counts[0]+counts[1])*5>=4*main.common?2:0;
      const share=top?fmt(top===1?counts[0]:counts[0]+counts[1])+"/"+fmt(main.common):"";
      return {rows,top,share,sparse:counts.filter(n=>n===1).length};
    }
    function groupBreakdown(parent,profile,external,pair){
      if(!profile)return;
      const {rows,top,share,sparse}=profile,group=external?"组":"轨",parts=[];
      const unit=external?" 个观测组":" 条轨道";
      if(top)parts.push("点数最多的 "+top+unit+"占 "+share+" 个共同点");
      if(sparse)parts.push(fmt(sparse)+unit+"只有 1 个点");
      const body=node("div",undefined,"rv-common-groups");
      for(const row of rows){
        const item=node("div");
        item.append(node("strong",(external?"观测组 ":"轨道 ")+row.orbit+" · "+fmt(row.common)+" 点"),
          node("p","平均高差 "+pair(row.bias_a,row.bias_b)),
          node("p","RMSE "+pair(row.rmse_a,row.rmse_b)));
        body.append(item);
      }
      if(parts.length)parent.append(node("p",parts.join("，")+"。按"+group+"等权时，每"+group+"的权重相同。","muted"));
      if(rows.length>5){
        const sub=node("details");
        sub.append(node("summary","展开 "+fmt(rows.length)+" "+group+"的同点明细"),body);
        parent.append(sub);
      }else parent.append(body);
    }
    function report(box,data,grid,initialSpots=false){
      both=initialSpots;
      const {comparison_only:only=false,external=false,purpose}=data;
      if(typeof only!=="boolean"||typeof external!=="boolean"||!["tune","check"].includes(purpose)||
        (only&&purpose!=="tune")||(external&&purpose!=="check")){
        reset();box.append(node("p","无法核对两版点集的用途，请重新打开检验记录。","muted"));return;
      }
      const usage=only?"comparison_only":purpose;
      const [title,note]=groups[usage];
      const main=data.layers[0],pair=(v,w)=>`${fmt(v)} → ${fmt(w)} m`,group=data.external?"组":"轨";
      const profile=groupProfile(main);
      const share=profile?.top?`（${profile.top===1?"一":"两"}${group}占 ${profile.share}）`:"";
      const root=node("div",undefined,"rv-seams");
      root.id="rv-paired-spots";
      root.append(node("strong","同点对照 · "+title),
        node("p",`${fmt(main.common)} 个共同${data.external?"外部点":"光斑"} · ${fmt(main.orbits)} ${group}${share} · ${window.heightCheckUI?.sampling?.(data.diameter,data.sampling_source)||(data.diameter?data.diameter+" m 直径":"中心取样")}`),
        node("p",`新增 ${fmt(main.gained)} · 失去 ${fmt(main.lost)} · 两版均缺 ${fmt(main.neither)} 个`,"muted"));
      const line=node("div",undefined,"button-row");
      if(main.common){
        root.append(node("strong","RMSE "+pair(main.a.rmse,main.b.rmse)),
          node("p","偏差 "+pair(main.a.bias,main.b.bias)),
          node("p",`绝对高差减小 ${fmt(main.better)} 个，增加 ${fmt(main.worse)} 个，不变 ${fmt(main.common-main.better-main.worse)} 个。`));
        // 点数与均方根可能给出相反的印象。只在用户能看见的数值有差别时解释。
        const a=main.a.rmse,b=main.b.rmse;
        if(Number.isFinite(a)&&Number.isFinite(b)&&a>=0&&b>=0&&fmt(a)!==fmt(b)&&
           main.better>0&&main.worse>0&&main.better+main.worse<=main.common){
          if(main.better>main.worse&&b>a)
            root.append(node("p","改善点更多，RMSE 却升高。RMSE 对大高差更敏感，可先定位变差点。","prod-note"));
          if(main.worse>main.better&&b<a)
            root.append(node("p","变差点更多，RMSE 却降低。RMSE 对大高差更敏感，可先定位改善点。","prod-note"));
        }
        const groupA=main.orbit_rmse_a,groupB=main.orbit_rmse_b;
        if(main.orbits>1&&[a,b,groupA,groupB].every(Number.isFinite)&&(b-a)*(groupB-groupA)<0&&
           fmt(a)!==fmt(b)&&fmt(groupA)!==fmt(groupB)){
          root.append(node("p","按点和按"+group+"等权的 RMSE 变化方向相反。展开明细核对各"+group+"点数。","prod-gap"));
        }
        const buttons={};
        for(const [key,title] of Object.entries(kinds)){
          const candidates=data.cells.filter(c=>c[key]).sort((c,d)=>Math.abs(d[key].delta)-Math.abs(c[key].delta));
          if(!candidates.length)continue;
          const go=buttons[key]=node("button","定位"+title+"点");
          go.dataset.spot=key;
          go.onclick=()=>{
            mode=key;el("method").value="spots";draw(s);
            locate(candidates[0],true);
            notify("已定位绝对高差变化最大的点。点击其他标记复核，缩放至全图查看分布。");
          };
          line.append(go);
        }
        mode=buttons.worst?"worst":"best";
        option.disabled=option.hidden=!buttons[mode];
      }
      const csv=node("button","导出 CSV");
      csv.onclick=()=>exportLayers(data,usage);line.append(csv);
      root.append(line);
      if(main.common&&(main.better||main.worse))root.append(node("p",
        (both?"每区各标出一个变化最大的改善点和变差点。":"每区只标出所选方向变化最大的点。")+
        "橙色圆点为变差，绿色菱形为改善。","muted"));
      const more=node("details");
      more.append(node("summary",data.external?"检验格、观测组与支撑类型":"检验格、轨道与支撑类型"));
      if(grid){
        more.append(node("strong","检验格覆盖"),
          node("p",grid.area?"共同有高差 "+fmt(grid.common)+" 格 · 仅 B "+fmt(grid.gained)+
            " 格 · 仅 A "+fmt(grid.lost)+" 格 · 两版都无检验值 "+fmt(grid.neither)+" 格":"两版出图范围内没有共同格心。"),
          node("p","一格可能有多个检核点。没有检验值可能因为没有样本或取值失败，不能直接判为 DEM 缺口。","muted"));
      }
      if(main.common){
        more.append(node("p",`按${group}等权 RMSE ${pair(main.orbit_rmse_a,main.orbit_rmse_b)}`),
          node("p",`逐${group} RMSE 降低 ${fmt(main.orbit_better)} ${group}，升高 ${fmt(main.orbit_worse)} ${group}。每${group}先求均方，再按${group}等权汇总开方。`,"muted"));
        groupBreakdown(more,profile,external,pair);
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
      more.append(node("p","图上按 16 × 16 分区显示。每个图层单独取两版共同有值的点。不同图层的样本范围可能不同。支撑类型仅统计主产品。","muted"));
      root.append(more,node("p",note,"muted"));
      box.append(root);
      if(line.getBoundingClientRect().bottom>el("right").getBoundingClientRect().bottom)box.scrollIntoView({block:"start"});
      return main.common>0&&!option.disabled;
    }
    return {report,marks,readout,click,reset};
  }
  window.resultSpots={install};
})();
