"use strict";
// A replay is attached to the measurement version, never to a production camera.
(() => {
  const dialog=node("dialog"), el=id=>$("cpr-"+id);
  dialog.id="cpr-dialog"; dialog.setAttribute("aria-labelledby","cpr-title");
  dialog.innerHTML=`
    <header class="cn-row">
      <h2 id="cpr-title">复核已有相机</h2><span class="muted" id="cpr-version"></span>
      <span class="spacer"></span><button id="cpr-close">关闭</button>
    </header>
    <div id="cpr-scroll">
      <p class="muted">用本版调参点对照原相机、两种平移和已保存的相机解。按每景各自的原图量测回读，不求解、不修改相机。终检点不参与。</p>
      <details id="cpr-fine"></details>
      <div class="cn-row cpr-actions">
        <label for="cpr-source">已有相机解</label><select id="cpr-source"></select>
        <button id="cpr-check">核对两网</button>
        <button id="cpr-start" class="primary" disabled>开始复核</button>
      </div>
      <div id="cpr-preview"></div>
      <div class="cn-row cpr-actions">
        <label for="cpr-history">本版复核记录</label><select id="cpr-history"></select>
        <button id="cpr-refresh">刷新</button>
        <button id="cpr-stop" hidden>停止复核</button>
        <button id="cpr-export" disabled>导出逐点 CSV</button>
      </div>
      <div id="cpr-running" hidden>
        <progress id="cpr-progress"></progress>
        <span class="muted">关闭后仍会继续复核，可返回此处查看结果。</span>
      </div>
      <div id="cpr-note" role="status"></div>
      <div id="cpr-results"></div>
    </div>`;
  document.body.append(dialog);
  window.fineReview.init(el("fine"));
  let session;
  const live=s=>session===s&&dialog.open&&current?.id===s.task;
  const short=id=>id.slice(0,8);
  const stamp=iso=>new Date(iso).toLocaleString("zh-CN",{hour12:false});
  const number=(v,digits=3)=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumFractionDigits:digits}):"—";
  const label={all:"全部",nac:"NAC",shadowcam:"ShadowCam",cross:"跨传感器",inside:"研究区内",outside:"研究区外",boundary:"边界",unknown:"位置待核"};
  const extents={both_within:"两端都在凸包内",one_beyond:"仅一端在凸包外",both_beyond:"两端都在凸包外",no_envelope:"支撑范围不明"};
  const sensors=["cross","nac","shadowcam"];
  const groupsForMap={all:label.all,...Object.fromEntries(sensors.map(k=>[k,label[k]])),...extents};
  for(const sensor of sensors)for(const [key,title] of Object.entries(extents))
    groupsForMap[sensor+"_"+key]=label[sensor]+" · "+title;
  const causes={used:"采用",missing_nominal:"原相机未定位",outside:"超出格网",boundary:"临近分区边界",other_group:"跨分组",near_fit:"临近原拟合点"};
  const status={running:"正在复核",queued:"准备中",succeeded:"已完成",interrupted:"中断",failed:"失败",cancelled:"已停止"};
  const active=r=>["running","queued"].includes(r?.status);
  function option(name,value){
    const o=node("option",name);o.value=value;return o;
  }
  function note(text="",error=false){
    el("note").textContent=text;el("note").classList.toggle("error",error);
  }
  function showPreview(text="",error=false){
    el("preview").textContent=text;
    el("preview").className=error?"error":"muted";
  }
  function selected(s){
    return s.sources.find(t=>t.source.id===el("source").value);
  }
  function controls(s){
    const source=selected(s), busy=s.busy||!!s.running;
    window.fineReview.controls(s,busy);
    el("source").disabled=busy||!source;
    el("check").disabled=busy||!source||!!source.reason;
    el("start").disabled=busy||!s.reviewed||!!source?.reason;
    el("history").disabled=busy||!s.jobs.length;
    el("refresh").disabled=s.busy;
    el("export").disabled=busy||!s.result;
    el("running").hidden=el("stop").hidden=!s.running;
    el("stop").disabled=s.busy||!!s.stopping;
  }
  function reset(s){
    s.reviewed=null;
    const currentSource=selected(s);
    showPreview(currentSource?.reason||(currentSource?"先核对同批原片、相机版本、研究区和调参分区。":
        "当前任务还没有已完成的相机解。先在原控制网中完成平差。"),!!currentSource?.reason);
    controls(s);
  }
  function saveCsv(blob,name){
    const a=node("a");a.href=URL.createObjectURL(blob);a.download=name;
    a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  }
  function comparison(s,data,box){
    const current=data.state,choices=s.jobs.filter(r=>r.status==="succeeded"&&
      r.version===current.version&&r.network_sha256===current.network_sha256&&r.source.id!==current.source.id);
    const panel=node("details"),caption=node("summary","同点对比 · 查看两版相机的变化");
    panel.id="cpr-contrast";panel.append(caption);box.append(panel);
    if(!choices.length){
      panel.append(node("p","在上方选择另一份相机解，用当前量测版本完成复核后，即可在此处对照同一批调参点。","muted"));
      return;
    }
    const select=node("select"),bar=node("div",undefined,"cn-row"),button=node("button","同点对比");
    const dest=node("div"),labelA=node("label","参照 A");
    select.id="cpr-first";button.id="cpr-compare";dest.id="cpr-changes";labelA.htmlFor=select.id;
    for(const r of choices)select.append(option("相机解 "+short(r.source.id)+" · "+stamp(r.created_at),r.id));
    bar.append(labelA,select,node("span","当前 B · "+short(current.source.id)),button);
    panel.append(node("p","只比较两版都通过空间隔离、原像量测一致且两端均可定位的调参对。误差为两端相对平面差，单位为米。","muted"),bar,dest);
    select.onchange=()=>dest.replaceChildren();
    button.onclick=()=>operate(s,async()=>{
      const other=choices.find(r=>r.id===select.value);
      if(!other||current.id!==s.result)return;
      button.disabled=select.disabled=true;
      dest.replaceChildren(node("p","正在核对版本、形状面和原图量测…"));
      try{
        const info=await s.call("/"+current.id+"/compare",{baseline:other.id,
          a_sha256:other.result_sha256,b_sha256:current.result_sha256});
        if(!live(s)||s.result!==current.id||select.value!==other.id)return;
        paintContrast(s,current,other,info,dest,data.result);
      }catch(err){
        if(live(s)&&s.result===current.id)dest.replaceChildren(node("p",err.message,"error"));
      }finally{select.disabled=button.disabled=false;}
    });
  }
  function paintContrast(s,current,other,info,dest,result){
    const g=info.groups.all,sign=window.jointSupport.difference;
    const exportBtn=node("button","导出对比 CSV"),bar=node("div",undefined,"cn-row cpr-actions");
    exportBtn.id="cpr-contrast-export";
    const saveNote=node("span",undefined,"muted");
    exportBtn.onclick=()=>operate(s,async()=>{
      exportBtn.disabled=true;saveNote.textContent="核对逐点表…";
      try{
        const blob=await s.download(current.id+"/compare/"+other.id+"/"+info.token+"/pairs.csv");
        if(!live(s)||current.id!==s.result||!dest.contains(exportBtn))return;
        saveCsv(blob,"camera-contrast-"+info.cameras.map(short).join("-")+".csv");
        saveNote.textContent="";
      }catch(err){saveNote.textContent=err.message;}
      finally{exportBtn.disabled=false;}
    });
    const map=node("button","地图对照"),groups=node("select");
    groups.id="cpr-contrast-group";map.id="cpr-contrast-map";
    groups.setAttribute("aria-label","地图对照样本");
    for(const k of ["all",...sensors]){
      if(info.groups[k]?.common)groups.append(option(label[k]+" · "+info.groups[k].common+" 对",k));
    }
    map.disabled=groups.hidden=!g.common;
    map.onclick=()=>{
      if(!live(s)||current.id!==s.result||s.busy)return;
      const group=groups.value,path="/"+current.id+"/compare/"+other.id+"/"+info.token;
      window.jointSupport.open({contrast:true,inspect:(body,where)=>s.call(path+"/"+where,body),table:s.table,
        title:"调参同点 · "+label[group]+" · A "+short(info.cameras[0])+" / B "+short(info.cameras[1]),
        revision:result.revision,region:result.region,
        options:{purpose:"tune",group,scope:"common",solution_sha256:info.token},
        scenes:info.products.map((p,i)=>(i+1)+" · "+p)});
    };
    bar.append(node("strong","共同 "+number(g.common)+" 对 · "+number(g.tracks)+" 个地物 · "+
      g.scenes+" 景 · "+g.pairs+" 个像对"),node("span",undefined,"spacer"),saveNote,groups,map,exportBtn);
    const row=(name,v)=>[name,v.common+" / "+v.total,number(v.first.rmse),number(v.second.rmse),
      sign(v.delta_rmse),number(v.first.p90),number(v.second.p90),v.shorter+" / "+v.longer];
    const table=rows=>s.table(["范围","共同 / 涉及","A RMSE","B RMSE","差 B−A","A P90","B P90","变小 / 变大"],rows);
    const title={...label,changed:"两版位置分区不同"};
    dest.replaceChildren(bar,node("p","仅 A 可用 "+g.only_first+" 对 · 仅 B 可用 "+g.only_second+
      " 对 · 两版均缺 "+g.neither+" 对 · 误差不变 "+g.unchanged+" 对"),
      table(["all",...sensors].filter(k=>info.groups[k]).map(k=>row(title[k],info.groups[k]))));
    if(!g.common)dest.append(node("p","两版没有共同有效的量测对。请核对分组、拟合点间距及相机定位情况。","warning"));
    dest.append(node("p","差值为 B 减 A，负值表示相对误差减小。变化不超过 0.000001 米计为不变。显示小数位只用于分辨计算差异，同一地物可形成多对，不能据此判定绝对精度。","muted"));
    if(info.sensitivity)dest.append(window.jointUI.sensitivity(s.table,info.sensitivity,"A","B",i=>(i+1)+" · "+info.products[i]));
    if(info.envelopes&&g.common){
      const detail=node("details"),names={inside_inside:"两版均在内",inside_outside:"仅 B 需外推",
        outside_inside:"仅 A 需外推",outside_outside:"两版均需外推",unknown:"一版或两版支撑不明"};
      const rows=Object.entries(names).filter(([key])=>info.envelopes[key]).map(([key,title])=>row(title,info.envelopes[key]));
      detail.append(node("summary","按两版原图拟合支撑对照"),
        node("p","两端都位于各自拟合点凸包内才算在内。任一端超出即属外推。这里只分组两版均可定位的调参对，凸包内也可能有局部空白。","muted"),table(rows));
      dest.append(detail);
    }
    const byScene=node("details"),items=info.scenes.map((v,i)=>row((i+1)+" · "+info.products[i],v));
    const zones=Object.entries(info.zones).map(([k,v])=>row(title[k]||k,v));
    byScene.append(node("summary","逐景、区域与未检范围"),node("p","每对分别计入两景。逐景数不能直接相加。位置分区仅统计共同量测，按两版各自的端点判断。","muted"),table([...items,...zones]));
    const descriptions={...causes,omitted:"未进入本版调参表",missing_adjusted:"改正后未定位"};
    for(let i=0;i<2;i++){
      const missing=Object.entries(info.exclusions[i]).map(([k,n])=>(descriptions[k]||k)+" "+n+" 对").join("、");
      byScene.append(node("p",(i?"B":"A")+" · 空间间隔 "+number(info.fit_gap_m[i])+" 米 · 边界留距 "+
        number(info.pad_m[i])+" 米 · 原像往返上限 "+number(info.roundtrip_px[i])+" px · 预先排除 "+
        info.omitted_tracks[i]+" 条重复轨迹"+(missing?"。其余未采用原因有 "+missing:"")));
    }
    dest.append(byScene);
    const source={origin:info.origin,scenes:info.products,options:{purpose:"tune"}};
    for(const [key,name] of [["longer","增大"],["shorter","减小"]]){
      if(!info[key].length)continue;
      const list=node("details");list.id="cpr-"+key;
      const examples=info[key].map(r=>{
        const open=node("button",r.track);open.title="核对两端原像";
        open.onclick=()=>{if(live(s)&&s.result===current.id)window.jointObservations.open(source,r);};
        return [open,r.edge.map(i=>i+1).join("、"),label[r.sensor],number(Math.hypot(...r.previous)),
          number(Math.hypot(...r.adjusted)),sign(r.delta)];
      });
      list.append(node("summary","误差"+name+"的量测 · 按变化量列前 "+examples.length+" 对"),
        s.table(["地物 · 查看原像","影像序号","类型","A","B","差 B−A"],examples));
      dest.append(list);
    }
  }
  const methodName=o=>o?.method==="asp_translation"||o?.translated?"月固平移":"Jigsaw";
  const modeName=o=>({joint:"整网",sensor:"按传感器分网",components:"按连通组分网"})[o?.mode]||"整网";
  function readbackText(o){
    if(!o)return "";
    return modeName(o)+" · "+methodName(o)+" · "+o.groups+" 组"+
      (o.isolated?" · "+o.isolated+" 景孤立，跳过相关轨迹 "+o.isolated_tracks+" 条":"")+
      (o.cross_edges?" · 排除 "+o.cross_edges+" 条跨组量测连接":"");
  }
  function render(s,data){
    const {plan:p,result:r}=data, box=el("results");
    const groups=r.screened.groups, total=groups.all, source=short(p.source.id);
    const heading=node("div",undefined,"cn-row");
    heading.append(node("h3","调参组相对平面误差 · 相机解 "+source),node("span",undefined,"spacer"));
    box.replaceChildren(heading);
    if(p.readback){
      box.append(node("p",readbackText(p.readback),"muted"));
      if(p.readback.method==="asp_translation")
        box.append(node("p","只在原相机上施加一次已核验的三维平移。这里比较平面相对偏差，高程精度需另用独立检查点检验。","muted"));
      if(r.subnetworks?.length>1){
        box.append(node("p","每组只比较组内的同点量测。汇总不包含组间偏移，不能据此判定各组已连通。"),
          s.table(["分网","共同 / 候选","原相机 RMSE / m","改正后 RMSE / m","改正后 P90 / m"],
            r.subnetworks.map(g=>["第 "+g.group+" 组",g.complete+" / "+g.total,number(g.common.before.rmse),
              number(g.common.adjusted.rmse),number(g.common.adjusted.p90)])));
      }
    }
    if(r.locations==="adjusted_endpoints"&&total){
      const choice=node("select"),button=node("button","查看量测分布");
      choice.id="cpr-group";choice.setAttribute("aria-label","复核分组");
      for(const [key,name] of Object.entries(groupsForMap)){
        if(groups[key])choice.append(option(name+" · "+groups[key].complete+"/"+groups[key].total,key));
      }
      button.id="cpr-support";
      button.onclick=()=>{
        const group=choice.value,id=data.state.id;
        if(!live(s)||s.busy||id!==s.result)return;
        window.jointSupport.open({inspect:body=>s.call("/"+id+"/support",body),table:s.table,canNearby:true,
          nearbyExport:async body=>s.download(id+"/nearby.csv",body),
          saveNearby:blob=>saveCsv(blob,"camera-neighborhood-"+short(id)+".csv"),
          title:"复核 · 调参 · "+groupsForMap[group]+" · "+source,revision:r.revision,region:r.region,
          options:{purpose:"tune",group,scope:groups[group].complete?"common":"all",solution_sha256:data.state.result_sha256},
          scenes:p.scene_map.map(x=>(x.target+1)+" · "+x.product)});
      };
      heading.append(choice,button);
    }else if(total)box.append(node("p","早期复核记录未保存两端位置。可重新复核以查看地图。","muted"));
    const info=node("p",p.scene_map.length+" 景 · "+number(p.measurements)+" 处量测 · 原相机有效 "+
       number(r.nominal_valid)+" 处 · 相机解有效 "+number(r.corrected_valid)+" 处","muted");
    box.append(info);
    if(p.same_version&&!r.remeasure)box.append(node("p","同一量测版本回读，仅复核计算能否复现。","muted"));
    if(total?.complete){
      const fields=["all","cross","nac","shadowcam","inside","outside","boundary","unknown"];
      const values=(g,key)=>number(g.common[key]?.rmse);
      const rows=fields.filter(key=>groups[key]).map(key=>{
        const g=groups[key];
        return [label[key],g.complete+" / "+g.total,...["before","shift","balanced","adjusted"].map(v=>values(g,v)),
          number(g.common.adjusted.median),number(g.common.adjusted.p90)];
      });
      box.append(node("p","每行仅比较四种方法都有结果的量测对。误差单位为米，各组可重叠。"),
        s.table(["分组","共同 / 候选","原相机 RMSE","平移 RMSE","均衡平移 RMSE","相机解 RMSE","相机解中位数","相机解 P90"],rows));
      const remarks=total.common.adjusted.rmse>Math.min(total.common.shift.rmse,total.common.balanced.rmse)?
        "当前样本上有平移对照优于相机解。平移只用于诊断，不能替代三维相机。":"平移只用于诊断，不能替代三维相机。";
      box.append(node("p",remarks+" 这些调参样本不能证明独立平面或高程精度。","muted"));
    }else box.append(node("p","没有四种方法共同可用的量测对。请检查取样范围、分区和相机回读状态。","error"));
    window.fineReview.render(s,data,box,live,saveCsv);
    comparison(s,data,box);
    if(r.envelopes&&total){
      const details=node("details"),filter=node("select"),table=node("div");
      details.id="cpr-envelope";filter.setAttribute("aria-label","按传感器查看量测支撑");
      const outside=(groups.one_beyond?.total||0)+(groups.both_beyond?.total||0);
      details.append(node("summary","原像拟合支撑 · "+number(outside)+" / "+number(total.total)+
                     " 对至少一端在凸包外"+(groups.no_envelope?" · "+number(groups.no_envelope.total)+" 对未判定":"")),
        node("p","每景只使用原平差保留且另一端也有直接量测的拟合点。凸包表示这些点的最小凸多边形。外部位置可能依赖外推，内部仍可能存在未检区域。","muted"));
      for(const key of ["all",...sensors])if(groups[key])filter.append(option(label[key],key));
      function draw(){
        const rows=[];
        for(const [key,title] of Object.entries(extents)){
          const group=filter.value==="all"?key:filter.value+"_"+key;
          const g=groups[group];
          if(!g)continue;
          const link=node("button",title,"link");
          link.onclick=()=>{
            el("group").value=group;el("support").click();
          };
          rows.push([r.locations?link:title,g.complete+" / "+g.total,...["before","shift","balanced","adjusted"].map(
            m=>number(g.common[m].rmse)),number(g.common.adjusted.p90)]);
        }
        table.replaceChildren(s.table(["点分布 · 查看位置","共同 / 候选","原相机 RMSE","平移 RMSE","均衡平移 RMSE","相机解 RMSE","相机解 P90"],rows));
      }
      filter.onchange=draw;draw();details.append(filter,table);box.append(details);
    }
    const reasons=Object.entries(r.track_status).map(([key,n])=>(causes[key]||key)+" "+number(n));
    if(p.omitted)reasons.push("与原拟合或终检量测重复 "+number(p.omitted));
    box.append(node("p","整条轨迹筛选 · "+reasons.join(" · ")));
    const missing=r.screened.untested.map(i=>p.scene_map[i].product);
    if(missing.length)box.append(node("p","无调参支撑 · "+missing.join("、"),"muted"));
    const details=node("details"), lines=p.scene_map.map((item,i)=>{
      const g=r.screened.scene[i];
      return [(i+1)+" · "+item.product, String(item.prior+1),g?number(g.n):"未覆盖",number(g?.rmse),
              number(g?.p90),number(g?.bias?.[0]),number(g?.bias?.[1])];
    });
    details.append(node("summary","逐景误差、支撑与版本依据"),
      node("p","原网 "+short(p.source.run_id)+" · 量测版 "+short(p.source.version)+" → 当前网 "+short(p.run_id)+
       " · 量测版 "+short(p.version)+"。调参分区边界隔离 "+number(p.pad_m)+" 米，原网拟合位置隔离 "+number(p.spacing_m)+" 米。"),
      node("p","以下统计只取相机解回读成功且通过分区筛选的量测对。偏差为对景位置减本景位置，按地图 X、Y 方向统计。","muted"),
      s.table(["当前序号及影像","原景序号","有效对","RMSE","P90","X 偏差","Y 偏差"],lines));
    box.append(details);
  }
  function dispose(){
    if(session){clearTimeout(session.timer);window.jointSupport.close();window.jointObservations.close();}
    session=null;
  }
  async function load(s,id){
    clearTimeout(s.timer);s.result=null;
    el("results").replaceChildren();
    const item=await s.call("/"+id);
    if(!live(s))return;
    const state=item.state;
    const wasRunning=!!s.running;
    s.running=active(state)?state:null;
    const job=s.jobs.find(j=>j.id===id);
    if(job&&job.status!==state.status){Object.assign(job,state);history(s,id);}
    if(s.running){
      el("source").value=state.source.id;
      const label=window.fineReview.monitor(s,state);
      showPreview("正在使用相机解 "+short(state.source.id)+" 回读量测版本 "+short(state.version)+"。"+label);
      el("progress").max=state.total;el("progress").value=state.completed;
      note(s.stopping?"正在停止，等待清理临时副本…":state.completed+" / "+state.total+" · "+state.message);
      s.timer=setTimeout(()=>operate(s,()=>load(s,id)),1400);
    }else{
      s.stopping=false;
      if(wasRunning){
        if(state.remeasure&&(!state.remeasure.request||el("radii").hidden)){
          el("finer").value="";el("finer").onchange();
        }
        reset(s);
      }
      const total=item.result?.screened.groups.all?.complete;
      const paired=item.result?.remeasure?.groups.all?.paired;
      note(paired!=null?"重测完成 · "+number(paired)+" 组量测可同时比较原位置和双向重测":
        total?"复核完成 · "+number(total)+" 组量测对可同时比较四种方法":state.message,["interrupted","failed"].includes(state.status));
      if(item.result){s.result=state.id;render(s,item);}
    }
  }
  function history(s,preferred){
    const list=s.jobs.map(j=>option(stamp(j.created_at)+" · "+status[j.status]+" · 相机解 "+short(j.source.id)+
      (j.remeasure?" · "+number(j.remeasure.resolution_m)+" 米重测":""),j.id));
    el("history").replaceChildren(...list);
    if(!list.length)el("history").append(option("暂无复核记录",""));
    else if(s.jobs.some(j=>j.id===preferred))el("history").value=preferred;
  }
  async function refresh(s,preferred){
    clearTimeout(s.timer);
    const data=await s.call();
    if(!live(s))return;
    const keep=el("source").value;
    s.sources=data.sources;
    window.fineReview.choose(s,data,()=>{if(live(s))reset(s);});
    s.jobs=data.history.filter(j=>j.version===s.data.version);
    el("source").replaceChildren(...s.sources.map(x=>option((x.reason?"分区或景数不符 · ":"")+stamp(x.created_at)+
       " · "+modeName(x)+" · "+methodName(x)+" · "+x.scenes+" 景 · "+number(x.resolution)+" 米 · "+short(x.source.id),x.source.id)));
    if(!s.sources.length)el("source").append(option("暂无相机解",""));
    const chosen=s.jobs.find(active)||s.jobs.find(j=>j.id===preferred)||s.jobs[0];
    const preferredSource=s.sources.find(x=>x.source.id===(keep||chosen?.source.id))||s.sources.find(x=>!x.reason&&x.source.version!==s.data.version)||s.sources.find(x=>!x.reason);
    if(preferredSource)el("source").value=preferredSource.source.id;
    reset(s);
    const activeJob=s.jobs.find(active);
    history(s,activeJob?.id||preferred);
    if(el("history").value)await load(s,el("history").value);
    else note("选择已有相机解，核对后即可开始复核。");
  }
  async function operate(s,fn){
    if(!live(s)||s.busy)return;
    s.busy=true;controls(s);
    try{await fn();}
    catch(err){if(live(s))note(err.message,true);}
    finally{if(live(s)){s.busy=false;controls(s);}}
  }
  el("source").onchange=()=>reset(session);
  el("history").onchange=()=>operate(session,()=>load(session,el("history").value));
  el("refresh").onclick=()=>operate(session,()=>refresh(session,el("history").value));
  el("check").onclick=()=>operate(session,async()=>{
    const s=session;
    s.reviewed=null;showPreview("正在核对原片、空间分区和调参量测…");
    const body={source:selected(s).source,version:s.data.version};
    try{
      window.fineReview.add(body);
      const p=await s.call("/preview",body);
      if(!live(s))return;
      s.reviewed={...body,reviewed:p.reviewed};
      showPreview((p.same_version?"原版自检 · ":"跨网复核 · ")+p.tested_scenes+" / "+p.scenes+" 景有调参量测 · "+
        number(p.tracks)+" 条轨迹 · "+number(p.measurements)+" 处量测 · 格宽 "+number(p.block_m)+" 米 · 拟合点隔离 "+
        number(p.spacing_m)+" 米 · 边界隔离 "+number(p.pad_m)+" 米 · 临时空间约 "+number(p.estimate_bytes/2**30,2)+" GiB"+
        (p.readback?" · "+readbackText(p.readback):"")+(p.omitted?" · 已排除 "+p.omitted+" 条重复轨迹":"")+
        (p.history_checks?" · 另核验 "+p.history_checks+" 景 CDR 的转换历史与实际数据":"")+window.fineReview.preview(p));
    }catch(err){if(live(s))showPreview(err.message,true);}
  });
  el("start").onclick=()=>operate(session,async()=>{
    const s=session,body=s.reviewed;
    if(!body)return;
    s.reviewed=null;
    const state=await s.call("",body);
    if(live(s))await refresh(s,state.id);
  });
  el("stop").onclick=()=>operate(session,async()=>{
    const s=session,id=s.running.id;
    clearTimeout(s.timer);
    try{await s.call("/"+id+"/cancel",{});s.stopping=true;}
    finally{if(live(s))await load(s,id);}
  });
  el("export").onclick=()=>operate(session,async()=>{
    const s=session,id=s.result;
    const blob=await s.download(id+"/tune.csv");
    if(!live(s)||id!==s.result)return;
    saveCsv(blob,"camera-review-"+short(id)+".csv");
  });
  el("close").onclick=()=>dialog.close();
  dialog.onclose=()=>{if(!dialog.open)dispose();};
  function open(data,call,download,table){
    dispose();
    const s=session={data,call,download,table,task:current.id,jobs:[],sources:[]};
    for(const id of ["source","results","history","preview"])el(id).replaceChildren();
    el("fine").open=false;
    window.fineReview.init(el("fine"));
    el("version").textContent=data.images.length+" 景 · 量测版本 "+short(data.version);
    note("正在查询同任务的相机解…");dialog.showModal();el("scroll").scrollTop=0;
    operate(s,()=>refresh(s));
  }
  window.cameraReplay={open,close(){dispose();if(dialog.open)dialog.close();}};
})();
