"use strict";
(() => {
  const purposes={tune:"开发复核",relative:"相对配准",dependent:"同源或模拟对照",check:"外部终检"};
  const evidence={...purposes,external_samples:"外部点样本 · 独立性经用户声明",no_evidence:"无有效点 · 未检验",
    dependent:"相关或模拟对照 · 未验证独立精度"};
  const groups={sensor:"传感器",terrain:"地形支撑",light:"明暗区",quality:"显示质量"};
  const values={nac:"NAC",shadowcam:"ShadowCam",unknown:"未知",light:"光照",shadow:"阴影",
    lola:"LOLA 补缺",interpolation:"涉及插值",observed:"无补缺标记",fallback:"低质量回退",regular:"正常"};
  const cols=["column","row"],external=["id","lon_deg","lat_deg","sigma_xy_m",...cols,"light"],
    relative=["id","ref_column","ref_row",...cols,"light"];
  const enabled=a=>a&&["ortho","geometry","mosaic","dom_fusion"].includes(a.kind)&&["image","visual"].includes(a.type);
  const csv=rows=>rows.map(r=>r.map(x=>'"'+String(x??"").replaceAll('"','""')+'"').join(",")).join("\r\n");
  const blank=id=>({id:id||"",light:"unknown",column:null,row:null});
  function install(s,tools){
    const {valid,call,base,el,notify,press,draw,sidebar,compare,tool,fmt,features,download}=tools;
    const x=k=>el("xy-"+k),panel=x("panel"),drafts=new Map();
    let d=null,analysis=null,setup=null,highlight=null,active=false,seq=0,waiting=false;
    let peer=null,side="a",secondary=0;
    const alive=key=>valid(s)&&active&&seq===key;
    const rel=()=>d.mode==="relative";
    const getPeer=()=>active&&side==="b"?peer:null;
    const prefix=()=>side==="b"?"ref_":"";
    const grid=()=>getPeer()?.grid||s.grid;
    const row=()=>d.rows[d.i];
    const fields=()=>({version:s.book.version,layer:s.layer.id});
    const current=()=>d.rows.filter(v=>Number.isFinite(v.column)&&Number.isFinite(v.row)
      &&(!rel()||(Number.isFinite(v.ref_column)&&Number.isFinite(v.ref_row)))).length;
    function note(value="",bad=false){
      x("note").textContent=value;x("note").classList.toggle("error",bad);
      if(value)notify(value,bad);
    }
    function changed(){
      x("check").checked=false;
      x("note").replaceChildren();
      x("save").textContent=`计算并保存 · 已量测 ${current()} / ${d.rows.length} 点`;
      if(!waiting)x("save").disabled=rel()&&!peer;
    }
    function coords(v){
      const p=prefix(),c=v[p+"column"],r=v[p+"row"],g=grid();
      return Number.isFinite(c)&&Number.isFinite(r)?[g.extent[0]+(c+.5)*g.resolution_m,g.extent[3]-(r+.5)*g.resolution_m]:null;
    }
    function position(xy,res=.4){
      if(!xy||!ol.extent.containsCoordinate(grid().extent,xy)){note("该点没有可定位的图内量测。",true);return;}
      const v=s.map.getView();
      v.setCenter(xy);v.setResolution(Math.min(v.getResolution(),grid().resolution_m*res));features(s);
    }
    function drawRow(){
      x("index").replaceChildren(...d.rows.map((v,i)=>new Option(`${i+1} · ${v.id||"待填点号"}${coords(v)?" ✓":""}`,i)));
      x("index").value=d.i;
      for(const k of [...external.filter(k=>!cols.includes(k)),...cols])
        x(k).value=row()[(cols.includes(k)?prefix():"")+k]??"";
      x("next").disabled=d.rows.length<=1;
      x("add").disabled=d.rows.length>=setup.max_rows;
      x("locate").disabled=x("clear").disabled=!coords(row());
      features(s);
    }
    function switchSide(value){
      if(value==="b"&&!peer){note("请先选择可用的参照图 B。",true);return;}
      const prior=side;
      side=value;
      press(x("a"),value==="a");press(x("b"),value==="b");
      if(prior!==side)draw(s);
      drawRow();
      notify(`在图 ${value.toUpperCase()} 上点击地物量测，滚轮放大可定位到亚像元。`);
    }
    async function loadLayer(){
      const id=++secondary,token=seq,l=d.bBook?.layers.find(k=>k.id===x("layer").value);
      peer=null;switchSide("a");changed();x("b").disabled=true;
      if(!l)return;
      try{
        const book=d.bBook,payload={...base(book,l),run:book.run};
        const info=await call(s,"inspect",base(book,l),book);
        if(!alive(token)||id!==secondary)return;
        if(d.link&&(d.link.run!==book.run||d.link.layer!==l.id||d.link.version!==book.version)){
          for(const a of d.rows)a.ref_column=a.ref_row=null;
          note("参照图已变更，原图 B 的行列已清除，请重新量测。");
        }
        d.link=payload;
        peer={book,layer:l,grid:book.grids[l.grid],info};
        x("b").disabled=false;x("save").disabled=false;
        x("save").textContent=`计算并保存 · 已量测 ${current()} / ${d.rows.length} 点`;
      }catch(e){if(alive(token)&&id===secondary)note(e.message,true);}
    }
    async function loadBook(){
      const id=++secondary,token=seq,run=x("run").value;
      peer=null;switchSide("a");x("layer").replaceChildren();x("b").disabled=true;changed();
      try{
        const book=s.book.run===run?s.book:await call(s,"layers",{},{run});
        if(!alive(token)||id!==secondary)return;
        const layers=book.layers.filter(k=>enabled(k)&&k.sha256!==s.layer.sha256&&book.grids[k.grid].proj===s.grid.proj);
        if(!layers.length){note("该运行无其他同投影影像，请换一个参照运行。",true);return;}
        d.bBook=book;
        x("layer").replaceChildren(...layers.map(k=>new Option(k.step+" · "+k.title,k.id)));
        if(d.link?.run===book.run&&layers.some(l=>l.id===d.link.layer))x("layer").value=d.link.layer;
        await loadLayer();
      }catch(e){if(alive(token)&&id===secondary)note(e.message,true);}
    }
    function edit(mode){
      analysis=null;highlight=null;secondary++;peer=null;
      const key=s.layer.id+"."+mode;
      d=drafts.get(key)||{mode,i:0,rows:[blank()],source:"",frame:false,limit:null};
      drafts.set(key,d);
      x("mode").value=mode;x("source").value=d.source;x("frame").checked=d.frame;
      x("history").value="";x("result").hidden=true;
      x("edit").hidden=x("edit").disabled=false;
      x("ground").hidden=x("known").hidden=rel();
      x("limit").value=d.limit??"";
      x("peer").hidden=x("side").hidden=!rel();
      x("ack").hidden=mode!=="check";
      switchSide("a");changed();
      if(rel()){
        const runs=[...$("prod-runs").options].map(o=>new Option(o.text,o.value));
        x("run").replaceChildren(...runs);
        if(!runs.some(v=>v.value===s.book.run))x("run").add(new Option("当前运行",s.book.run));
        x("run").value=runs.some(v=>v.value===d.link?.run)?d.link.run:s.book.run;
        loadBook();
      }else if(mode==="check")note("请先冻结产品。终检使用记录会保留，调参请用其他点。");
      else notify("导入参照点表，或填写参照坐标后点击图上同一地物。检查前不会把参照位置当成量测。");
    }
    function pick(xy){
      if(!active)return false;
      if(waiting)return true;
      if(analysis){
        const best=analysis.rows.map((p,i)=>[i,p.image.xy||p.ref.xy]).filter(([,q])=>q)
          .map(([i,q])=>[Math.hypot(q[0]-xy[0],q[1]-xy[1]),i]).sort((a,b)=>a[0]-b[0])[0];
        if(best&&best[0]<=18*s.map.getView().getResolution())focus(best[1],false);
        else notify("点击有标记的检查点，或在右侧按点号定位。");
        return true;
      }
      const g=grid(),[l,b,r,t]=g.extent;
      if(xy[0]<l||xy[0]>=r||xy[1]<=b||xy[1]>t){note("请在当前图层的图幅内量测。",true);return true;}
      row()[prefix()+"column"]=+((xy[0]-l)/g.resolution_m-.5).toFixed(6);
      row()[prefix()+"row"]=+((t-xy[1])/g.resolution_m-.5).toFixed(6);
      drawRow();changed();
      notify(`已量测第 ${d.i+1} 点 · ${side.toUpperCase()} 图。${rel()?"请分别量测 A、B 图中的同一地物。":"再次点击可修正位置。"}`);
      return true;
    }

    function mark(vector){
      if(!active||!d)return;
      function add(geom,style){
        const f=new ol.Feature(geom);f.setStyle(style);vector.addFeature(f);
      }
      const stroke=new ol.style.Stroke({color:"#101618",width:1.5});
      function marker(xy,colour,r=4){
        if(!xy)return;
        add(new ol.geom.Point(xy),new ol.style.Style({image:new ol.style.Circle({
          radius:r,stroke,fill:new ol.style.Fill({color:colour})})}));
      }
      if(!analysis){
        marker(coords(row()),"#ffd04c",5);
        return;
      }
      analysis.rows.forEach((p,i)=>{
        const a=p.image.xy,b=p.ref.xy;
        const color=p.status!=="ok"?"#b1b1b1":analysis.limit_m!==null&&p.radial_m>analysis.limit_m?"#ff735d":"#55e5b3";
        const selected=i===highlight;
        if(a&&b&&p.status==="ok"){
          add(new ol.geom.LineString([b,a]),new ol.style.Style({stroke:new ol.style.Stroke({color,width:selected?3:1.8})}));
          if(selected)marker(b,"#65c4ff",5);
        }
        marker(a||b,color,selected?6:3.4);
      });
    }
    function exportPoints(report){
      const format=(report?report.purpose==="relative":rel())?relative:external;
      const list=report?.rows||d.rows;
      const extra=["status","east_m","north_m","radial_m","image_lon_deg","image_lat_deg","image_value",
        "sensor","product","terrain","quality","inspection_id","raster_sha256","purpose","source","frame"];
      const output=list.map(p=>[...format.map(k=>p[k]),...(report?[p.status,p.east_m,p.north_m,p.radial_m,
        ...(p.image.ll||[null,null]),p.image.value,p.sensor,p.product,p.terrain,p.quality,report.id,
        report.basis.sha256,report.purpose,report.source,report.frame]:[])]);
      if(!report&&d.rows.some(v=>/^[\s]*[=+@-]/.test(v.id))){note("点号不能以公式符号开头。",true);return;}
      download(csv([[...format,...(report?extra:[])],...output]),report?"planar-check.csv":"planar-measures.csv");
    }
    const summary=z=>`${z.n}/${z.total} 点 · RMSE ${fmt(z.radial.rmse)} m`;
    function label(o){return `${new Date(o.created).toLocaleString("zh-CN")} · ${purposes[o.kind]} · ${o.n}/${o.total} 点`;}
    function history(){
      x("history").replaceChildren(new Option("新建或接着量测",""),...setup.history
        .filter(h=>h.run===s.book.run&&h.layer===s.layer.id).map(h=>new Option(label(h),h.id)));
    }
    function focus(i,zoom=true){
      highlight=i;
      const r=analysis.rows[i],pos=r.image.xy||r.ref.xy;
      const target=x("result").querySelector(".xy-loc");
      target.replaceChildren(node("strong",r.id+" · "+setup.statuses[r.status]));
      if(r.status==="ok")target.append(node("p",`东 ${fmt(r.east_m)} · 北 ${fmt(r.north_m)} · 平面 ${fmt(r.radial_m)} m`));
      target.append(node("p",`列 ${fmt(r.column,4)} · 行 ${fmt(r.row,4)} · ${r.product||values[r.sensor]} · ${values[r.terrain]}`,"muted"));
      if(analysis.purpose==="relative")target.append(node("p",`B 图列 ${fmt(r.ref_column,4)} · 行 ${fmt(r.ref_row,4)}`));
      else target.append(node("p",`参照 ${fmt(r.lon_deg,7)}° / ${fmt(r.lat_deg,7)}° · 单轴 σ ${fmt(r.sigma_xy_m)} m`,"muted"));
      const buttons=x("result").querySelectorAll(".xy-list button");
      buttons.forEach((b,j)=>b.setAttribute("aria-current",i===j?"true":"false"));
      if(!zoom&&buttons[i])buttons[i].parentNode.scrollTop=buttons[i].offsetTop-buttons[i].parentNode.offsetTop-4;
      if(zoom&&pos)position(pos);
      features(s);
    }
    function comparison(root,r){
      const other=setup.history.filter(h=>h.id!==r.id&&(r.purpose==="relative")===(h.kind==="relative"));
      if(!other.length)return;
      const field=node("label","与其他检验的共同点比较"),select=node("select"),text=node("p");
      select.add(new Option("按相同点号、来源及坐标选择",""));
      for(const h of other)select.add(new Option(h.run.slice(0,7)+" · "+h.layer+" · "+label(h),h.id));
      field.append(select);root.append(field,text);
      select.onchange=async()=>{
        const previous=select.value,token=seq;
        if(!previous){text.textContent="";return;}
        text.textContent="正在核对共同点…";
        try{
          const data=await call(s,"xy_compare",{...fields(),id:r.id,previous});
          if(!alive(token)||previous!==select.value||analysis!==r)return;
          text.textContent=`共同有效 ${data.count} 点 · 参照值不符 ${data.mismatch} 点。`+(data.count?
            `同点 RMSE 从 ${fmt(data.previous.radial.rmse)} m 到 ${fmt(data.current.radial.rmse)} m。`:"");
        }catch(e){if(alive(token)&&previous===select.value)text.textContent=e.message;}
      };
    }
    function show(r){
      const root=x("result"),stats=r.stats;
      secondary++;analysis=r;highlight=null;
      if(side==="b"){side="a";draw(s);}
      peer=null;
      root.hidden=false;root.replaceChildren();
      x("history").value=r.id;x("edit").hidden=true;x("note").textContent="";
      root.append(node("strong",evidence[r.evidence]),node("p",summary(stats),"xy-kpi"));
      if(stats.n){
        root.append(node("p",`东向偏差 ${fmt(stats.east.mean)} m · 北向偏差 ${fmt(stats.north.mean)} m`),
          node("p",`平面 P90 ${fmt(stats.radial.p90)} m · P95 ${fmt(stats.radial.p95)} m`));
        if(r.limit_m!==null)root.append(node("p",`超过 ${fmt(r.limit_m)} m 的有 ${stats.over} 点`));
      }
      if(r.target_m!=null)root.append(node("p",`目标 RMSE ${fmt(r.target_m)} m · ${r.meets_sample_target==null?"未判定":r.meets_sample_target?"仅该样本符合":"样本超限"}`));
      for(const a of r.reasons)root.append(node("p",a,"error"));
      root.append(node("p",r.purpose==="relative"?"A − B · 参照 "+r.peer.layer+" · "+r.peer.run.slice(0,8):r.source,"muted"));
      const detail=node("details");detail.append(node("summary","分组、坐标与依据"));
      for(const k of ["east","north","radial"]){
        const t=stats[k];
        detail.append(node("p",`${{east:"东",north:"北",radial:"平面"}[k]} · ${t.n} 点 · RMSE ${fmt(t.rmse)} · MAE ${fmt(t.mae)} · NMAD ${fmt(t.nmad)} · 最大绝对值 ${fmt(t.max_abs)} m`));
      }
      for(const [name,g] of Object.entries(r.groups)){
        detail.append(node("strong",groups[name]));
        for(const [key,z] of Object.entries(g))detail.append(node("p",values[key]+" · "+summary(z)));
      }
      for(const n of r.notes)detail.append(node("p",n,"muted"));
      detail.append(node("p",r.frame+" · "+r.basis.sha256,"muted"));
      root.append(detail);
      const cells=node("div",undefined,"xy-cells");
      for(const n of r.cells)cells.append(node("span",String(n),n?"hit":""));
      root.append(cells,node("p","图幅 4 × 4 分区的有效检查点数。无点处精度未知。","muted"));
      const list=node("div",undefined,"xy-list");
      r.rows.forEach((v,i)=>{
        const b=node("button",v.id+" · "+(v.status==="ok"?fmt(v.radial_m)+" m":setup.statuses[v.status]));
        if(v.status==="ok"&&r.limit_m!==null&&v.radial_m>r.limit_m)b.classList.add("excess");
        b.onclick=()=>focus(i);list.append(b);
      });
      const heading=node("div",undefined,"button-row");
      const save=node("button","逐点 CSV"),newSet=node("button","继续量测");
      save.onclick=()=>exportPoints(r);newSet.onclick=()=>edit(x("mode").value);
      heading.append(save,newSet);root.append(heading,node("div",undefined,"xy-loc"),list);
      comparison(root,r);
      focus(0,false);el("right").scrollTop=0;
      notify("绿色为有效点，红色为超限，灰色为无有效对照。点选后蓝点为参照位置，线段按实际偏移显示。");
    }

    function busy(on){
      waiting=on;
      x("edit").disabled=x("history").disabled=on;
    }
    function leave(){
      if(!active)return;
      active=false;seq++;secondary++;
      panel.hidden=true;el("dialog").classList.remove("rv-checking");
      press(el("xy"),false);press(el("point"),true);
      d=analysis=peer=null;waiting=false;
      if(valid(s)){features(s);s.map?.updateSize();if(side==="b")draw(s);}
      side="a";
    }
    async function open(){
      if(!valid(s)||!enabled(s.layer)||!s.preset)return;
      if(active){tool(s,"point");return;}
      if(s.comparing)compare(s,false);
      s.hideIssues?.();s.terrain?.close();tool(s,"point");
      const token=++seq;
      active=true;setup=null;analysis=null;
      busy(true);
      el("dialog").classList.add("rv-checking");
      sidebar("right",true);
      if(el("dialog").clientWidth<1050)sidebar("left",false);
      panel.hidden=false;
      x("history").replaceChildren();x("edit").hidden=x("result").hidden=true;
      x("result").replaceChildren();el("right").scrollTop=0;
      s.map.updateSize();press(el("point"),false);press(el("xy"),true);
      note("正在核对本图层的量测版本…");
      try{
        const response=await call(s,"xy_setup",fields());
        if(!alive(token))return;
        setup=response;
        history();busy(false);edit(s.xyModes?.[s.layer.id]||"tune");
      }catch(e){if(alive(token))note(e.message,true);}
    }
    x("mode").onchange=()=>{
      s.xyModes??={};s.xyModes[s.layer.id]=x("mode").value;
      edit(x("mode").value);
    };
    x("run").onchange=loadBook;x("layer").onchange=loadLayer;
    x("a").onclick=()=>switchSide("a");x("b").onclick=()=>switchSide("b");
    x("back").onclick=()=>tool(s,"point");
    x("source").oninput=()=>{d.source=x("source").value;changed();};
    x("frame").onchange=()=>{d.frame=x("frame").checked;changed();};
    x("limit").oninput=()=>{d.limit=x("limit").value;changed();};
    x("index").onchange=()=>{d.i=Number(x("index").value);drawRow();};
    x("clear").onclick=()=>{for(const k of cols)row()[prefix()+k]=null;drawRow();changed();};
    x("next").onclick=()=>{d.i=(d.i+1)%d.rows.length;drawRow();};
    x("locate").onclick=()=>position(coords(row()));
    x("remove").onclick=()=>{
      d.rows.splice(d.i,1);
      if(!d.rows.length)d.rows.push(blank());
      d.i=Math.min(d.i,d.rows.length-1);drawRow();changed();
    };
    x("add").onclick=()=>{
      d.i=d.rows.length;d.rows.push(blank());drawRow();changed();x("id").focus();
    };
    for(const k of external){
      const field=x(k);
      const update=()=>{
        row()[(cols.includes(k)?prefix():"")+k]=field.type==="number"?(field.value===""?null:field.valueAsNumber):field.value;
        x("locate").disabled=x("clear").disabled=!coords(row());changed();
        x("index").options[d.i].text=`${d.i+1} · ${row().id||"待填点号"}${coords(row())?" ✓":""}`;
        features(s);
      };
      field.oninput=update;field.onchange=update;
    }
    x("template").onclick=()=>download((rel()?relative:external).join(",")+"\r\n","planar-template.csv");
    x("draft").onclick=()=>exportPoints(null);
    x("load").onclick=()=>x("file").click();
    x("file").onchange=async()=>{
      const file=x("file").files[0];x("file").value="";
      if(!file||!active)return;
      const token=seq;busy(true);
      try{
        if(file.size>220*1024)throw Error("单次点表请控制在 220 KiB 以内，或分组导入。");
        const raw=await file.text();
        if(!alive(token))return;
        const payload=await call(s,"xy_parse",{...fields(),rows:raw,relative:rel()});
        if(!alive(token))return;
        d.rows=payload.rows;d.i=0;drawRow();changed();
        note(`已载入 ${d.rows.length} 点，请核对参照来源及行列起点。`);
      }catch(e){if(alive(token))note(e.message,true);}
      finally{if(alive(token)){busy(false);x("save").disabled=rel()&&!peer;}}
    };
    x("history").onchange=async()=>{
      const id=x("history").value,token=seq;
      if(!id){edit(x("mode").value);return;}
      busy(true);
      try{
        const data=await call(s,"xy_read",{...fields(),id});
        if(alive(token))show(data);
      }catch(e){if(alive(token)){x("history").value=analysis?.id||"";note(e.message,true);}}
      finally{if(alive(token))busy(false);}
    };
    x("save").onclick=async()=>{
      const token=seq;
      if(!rel()&&(!d.frame||!d.source.trim())){note("请填写参照来源与版本，并核对月球框架。",true);return;}
      if(d.mode==="check"&&!x("check").checked){note("请先核实检查组的独立性。无法排除相关性时请选择同源对照。",true);return;}
      if(rel()&&!peer){note("请先选择参照图 B。",true);return;}
      const data={...fields(),rows:d.rows,purpose:d.mode,limit_m:d.limit?Number(d.limit):null};
      if(rel())data.peer=d.link;
      else Object.assign(data,{source:d.source,frame:"MOON_ME_DE421",confirm:d.mode==="check"});
      busy(true);note("正在核对文件摘要、逐点读值并冻结检验…");
      try{
        const result=await call(s,"xy_run",data);
        if(!alive(token))return;
        setup.history=(await call(s,"xy_setup",fields())).history;
        if(!alive(token))return;
        x("check").checked=false;history();show(result);
      }catch(e){if(alive(token))note(e.message,true);}
      finally{if(alive(token))busy(false);}
    };
    el("xy").onclick=open;panel.hidden=true;
    return {leave,pick,mark,peer:getPeer,available:a=>{el("xy").hidden=!enabled(a);}};
  }
  window.resultPlanar={install};
})();
