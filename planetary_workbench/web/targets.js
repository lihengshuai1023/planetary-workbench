"use strict";
(() => {
  const el=k=>$("tg-"+k),dialog=$("targets-dialog"),form=$("targets-form");
  const fields=["dem_m","dom_m","vertical_m","horizontal_m","repeat","coverage","max_gap_m2","budget","seconds_per_mpx"];
  const fills=["lola","interpolate"];
  const tips={
    trial:"先用粗格网核对流程和产物，建议限制试算范围。",
    standard:"适合常规生产。按影像与项目要求调整格距和误差。",
    precise:"提高重复覆盖要求。请填写项目精度，另行准备独立检查数据。",
    joint:"为阴影区与多源选片保留冗余。同源像对负责立体，跨源连接用于控制。",
    reference:"使用已有参考地形时主要检查 DOM。请在影像处理中绑定 DEM。",
    repair:"先把研究区改为待补范围，再检查弱覆盖和连续缺口。"
  };
  let task=null,record=null,scope=0,busy=false,opening=false,loading=null;
  const shared=["target","repeat","budget","rmse","spacing"];
  let manual=null;
  const fmt=n=>Number(n.toFixed(4)).toLocaleString("zh-CN",{maximumFractionDigits:4});
  const area=n=>n==null?"未统计":n>=1e6?fmt(n/1e6)+" km²":fmt(n)+" m²";
  const saved=()=>current&&task===current.id&&record?.settings?record:null;
  function summary(r,withVersion=true){
    const s=r.settings;
    return (withVersion?"生产与验收指标 v"+r.version+" · ":"")+"DEM "+s.dem_m+" m · DOM "+s.dom_m+" m · "+s.coverage+"% / 至少 "+s.repeat+" 次"+
      (s.repeat_basis==="disjoint"?"（DEM 要求互不共景）":"")+
      (s.budget==null?"":s.budget===0?" · 选片仅用本地影像":" · 选片新增预算 "+s.budget/1e6+" MB")+
      (s.max_gap_m2!=null?" · 最大缺口 "+area(s.max_gap_m2):"")+
      (s.vertical_m!=null?" · 高程 RMSE ≤ "+s.vertical_m+" m":"")+
      (s.horizontal_m!=null?" · 平面 RMSE ≤ "+s.horizontal_m+" m":"");
  }
  function syncSelection(reset=false){
    const s=saved()?.settings;
    const search=typeof onlineSession==="undefined"?null:onlineSession;
    const same=manual&&manual.task===task&&manual.search===search;
    const lola=$("sm-lola");
    // 启用后只锁定指标控制的字段。停用时恢复本次检索的手填值，不能把零预算或补缺许可带往其他任务。
    if(s&&!same)manual={task,search,values:Object.fromEntries(shared.map(k=>[k,$("sm-"+k).value])),lola:lola.checked};
    for(const name of shared){
      const input=$("sm-"+name);
      input.readOnly=!!s;input.title=s?"在「生产与验收指标」中修改":"";
      if(!s&&(manual||reset))input.value=same&&!reset?manual.values[name]:input.defaultValue;
    }
    lola.disabled=!!s;
    if(!s){
      if(manual||reset)lola.checked=same&&!reset?manual.lola:lola.defaultChecked;
      manual=null;return;
    }
    $("sm-target").value=s.coverage;$("sm-repeat").value=s.repeat;
    $("sm-budget").value=s.budget==null?"":s.budget/1e6;
    $("sm-spacing").value=s.dem_m;$("sm-rmse").value=s.vertical_m??"";
    lola.checked=s.fills.includes("lola");
  }
  function refresh(apply=false,applyTargets=false,changed=true){
    const active=saved();
    for(const button of document.querySelectorAll("[data-tg]")){
      button.textContent="生产与验收指标"+(active?" v"+active.version:"");
      button.title=active?summary(active):"设置本任务共享的格距、精度、覆盖和预算";
    }
    $("prod-target-note").hidden=!active;
    $("prod-target-note").textContent=active?summary(active,false):"";
    if(apply){
      window.productionUI?.syncGrid(applyTargets);
      window.productionUI?.invalidate("生产与验收指标已更新");
      syncSelection();
      if(changed&&$("smart-dialog").open)window.selectionUI?.goalsChanged();
    }
  }
  function lock(value){
    busy=value;
    for(const control of form.querySelectorAll("input,select,button"))control.disabled=value;
  }
  async function load(id){
    const ticket=++scope,reset=task!==null&&task!==id,wasActive=!reset&&!!record?.settings;
    task=id;record=null;opening=false;
    if(busy)lock(false);
    if(dialog.open)dialog.close();
    syncSelection(reset);refresh();
    try{
      loading=api("tasks/"+id+"/analysis/targets");
      const result=await loading;
      if(ticket!==scope||current?.id!==id)return;
      record=result;
      refresh(wasActive||!!record.settings);
    }finally{if(ticket===scope)loading=null;}
  }
  function fill(s){
    el("preset").value=s.preset;el("tip").textContent=tips[s.preset];
    el("disjoint").checked=s.repeat_basis==="disjoint";
    for(const k of fields)el(k).value=s[k]==null?"":k==="budget"?s[k]/1e6:s[k];
    for(const k of fills)el(k).checked=s.fills.includes(k);
    el("time").open=s.seconds_per_mpx!=null;
    el("error").textContent="";
  }
  async function open(event){
    if(!current||dialog.open||busy||opening)return;
    const owner=current.id,ticket=scope;
    const entry=event?.currentTarget,parent=entry?.closest("dialog");
    const live=()=>owner===current?.id&&ticket===scope&&(!parent||parent.open)&&
      (!entry||entry.isConnected&&!entry.closest("[hidden]"));
    opening=true;
    try{
      const fresh=await (loading||api("tasks/"+owner+"/analysis/targets"));
      if(!live()||dialog.open)return;
      const changed=record?.version!==fresh.version;
      record=fresh;task=owner;refresh(changed);
      el("preset").replaceChildren(...Object.entries(record.presets).map(([k,v])=>new Option(v.title,k)));
      el("disable").hidden=!record.settings;
      el("version").textContent=record.settings?"当前 v"+record.version:"尚未启用";
      fill(record.settings||record.presets.standard.values);
      dialog.showModal();
      dialog.querySelector(".tg-content").scrollTop=0;
    }catch(e){if(live())fail(e);}
    finally{if(ticket===scope)opening=false;}
  }
  function values(){
    const s={preset:el("preset").value,fills:fills.filter(k=>el(k).checked)};
    if(el("disjoint").checked)s.repeat_basis="disjoint";
    for(const k of fields)s[k]=el(k).value===""?null:el(k).valueAsNumber;
    if(s.budget!=null)s.budget=Math.round(s.budget*1e6);
    return s;
  }
  async function save(settings){
    if(busy||!record||!dialog.open||!current||current.id!==task)return;
    const ticket=scope;
    lock(true);el("error").textContent="";
    try{
      const data=await api("tasks/"+task+"/analysis/targets","POST",{settings,version:record.version});
      if(scope!==ticket||current?.id!==task)return;
      const changed=record.version!==data.version;
      record=data;refresh(true,true,changed);dialog.close();
      status(settings?"已应用生产与验收指标 v"+record.version+"。已完成的运行保留原指标。":"本任务已停用生产与验收指标，保留历史版本");
    }catch(e){if(ticket===scope&&current?.id===task)el("error").textContent=e.message;}
    finally{if(ticket===scope)lock(false);}
  }
  form.addEventListener("invalid",event=>{
    if(event.target===el("seconds_per_mpx"))el("time").open=true;
  },true);
  form.onsubmit=e=>{e.preventDefault();if(form.reportValidity())save(values());};
  el("preset").onchange=()=>{
    // 预设只调整生产与验收指标，保留用户对开销和数据补缺的选择。
    const key=el("preset").value,preset=record.presets[key].values;
    for(const field of ["dem_m","dom_m","coverage","repeat"])el(field).value=preset[field];
    el("tip").textContent=tips[key];el("error").textContent="";
  };
  el("disable").onclick=()=>save(null);
  dialog.oncancel=e=>{if(busy)e.preventDefault();};
  el("close").onclick=()=>dialog.close();
  for(const b of document.querySelectorAll("[data-tg]"))b.addEventListener("click",open);
  function drawPlan(target,s,timing=s.budget){
    if(!s.targets?.settings)return;
    const seconds=timing.estimated_seconds;
    target.append(node("p",summary(s.targets)));
    const ids=s.grids?.output?.partition_scope?.tile_ids;
    if(s.output_scope==="images")target.append(node("p","覆盖目标按影像出图范围核对，原任务研究区需另行验收。","tg-miss"));
    if(ids)target.append(node("p","仅核验所选 "+ids.length+" 个分区的范围。全研究区需另行验收。","tg-miss"));
    if(s.options.trial){
      target.append(node("p","仅比较小窗匹配结果。全区耗时、覆盖率与精度待正式生产后检查。","prod-note"));
      return;
    }
    const repeat=s.targets.settings.repeat;
    if(repeat>1&&["geometry","ortho"].includes(s.options.mode)){
      target.append(node("p","本次按单景分别输出，每份成果最多覆盖 1 次。要核验 "+repeat+
        " 次覆盖，请使用多景正射镶嵌并核对独立观测。","prod-warning"));
    }
    const duration=seconds<60?seconds+" 秒":fmt(seconds/60)+" 分钟";
    target.append(node("p",seconds!=null?"按原幅输入 "+timing.input_mpx+" MP 和本机同工序速率估计约 "+duration+"，未计下载。":
        s.targets.settings.seconds_per_mpx!=null?"已填写实测速率。本方案缺少可比的输入像元统计，暂不估时。":
        "预计耗时待核验。可在「生产与验收指标」填写本机同工序实测速率。","prod-note"));
  }
  function heightRuns(run){
    if(!run.completed.some(s=>s.kind==="dem"))return [];
    return Array.from($("prod-runs").options||[]).filter(o=>o.dataset.heightParent===run.id&&o.dataset.status==="succeeded");
  }
  function heightStamp(run){
    return JSON.stringify(heightRuns(run).map(o=>[o.value,o.dataset.heightSampling,o.dataset.heightSource,o.dataset.heightAlgorithm]));
  }
  function singlePoint(row){
    return !row.stats_conflict&&row.n>2&&row.peak?.share>=.5&&row.peak.share<=1;
  }
  function heightNotes(row,algorithm){
    if(row.stats_conflict)return [];
    const groups=Number.isSafeInteger(row.orbits)&&row.orbits>0&&row.orbits<=row.n?
      row.orbits+(row.external?" 个关联组":" 轨"):row.n>0?(row.external?"组数待核实":"轨数待核实"):"";
    let signal=row.tendency?.title;
    if(singlePoint(row)){
      const percent=row.peak.share*100;
      signal="单点占高差平方和 "+(percent<100&&percent>=99.95?">99.9":Number(percent.toFixed(1)))+"%";
    }
    return [groups,signal,algorithm?"算法标识 "+algorithm.slice(0,8):""];
  }
  // A viewer may save a planar check. A manual refresh may find changed files
  // even when the parent run timestamp and its successful children are unchanged.
  let review=null;
  function clearReview(){
    if(!review)return;
    const {area,check}=review;review=null;
    area.replaceChildren();check.disabled=false;check.textContent="查看本版全部检验";
  }
  $("prod-refresh").addEventListener("click",clearReview);
  $("rv-dialog").addEventListener("close",()=>{if(!$("rv-dialog").open)clearReview();});
  function inspection(box,run,report){
    const partial=run?.status==="partial";
    if(!partial&&run?.status!=="succeeded")return;
    // Partial products may have existing DEM inspections. Only offer review here.
    const eligible=run.completed.filter(k=>!run.invalid_steps?.[k.id]&&!k.result?.candidate&&
      (partial?k.kind==="dem":["dem","ortho","geometry","mosaic","dom_fusion"].includes(k.kind)));
    if(!eligible.length)return;
    if(report?.results){
      const missing=eligible.filter(step=>!report.results.some(item=>item.id===step.id));
      if(missing.length)box.append(node("p",missing.length+" 项成果缺少有效覆盖统计，暂不能判定是否达到指标。","tg-miss"));
    }
    const button=(title,fn)=>{
      const b=node("button",title);b.type="button";b.onclick=fn;return b;
    };
    const types={tuning:"调参验证",reused:"重复使用检查组",correlated:"相关检核",held_out:"留出组",
      not_evaluated:"未检验",external_samples:"外部样本 · 独立性经用户声明",no_evidence:"无有效点",
      dependent:"相关或模拟对照",tune:"开发复核",relative:"相对配准"};
    const area=node("div"),check=button("查看本版全部检验",async()=>{
      check.disabled=true;
      const request=review={area,check};
      const alive=()=>review===request&&check.isConnected&&current?.id===run.task_id&&$("prod-runs").value===run.id;
      const focus=check.dataset.step;
      area.replaceChildren(node("p","按运行、步骤和文件摘要核对…"));
      try{
        const data=await api("tasks/"+run.task_id+"/production/"+run.id+"/view/quality","POST",{hash:run.hash});
        if(!alive())return;
        area.replaceChildren();
        const unavailable=data.unavailable_vertical||[];
        const planarIssues=partial?[]:data.unavailable_planar||[];
        const algorithms=new Map(heightRuns(run).map(o=>[o.value,o.dataset.heightAlgorithm]));
        const versions=new Set(data.vertical.map(r=>algorithms.get(r.id)).filter(Boolean));
        const lines=[];
        for(const [key,title] of [["vertical","高程"],["planar","平面"]]){
          if(partial&&key==="planar")continue;
          for(const row of data[key]){
            const z=key==="vertical";
            const line=node("div",undefined,"button-row tg-inspection");
            const purpose=row.comparison_only===true?({tuning:"仅作高程对照",not_evaluated:"仅作高程对照 · 无有效样本"})[row.status]:null;
            const kind=z&&row.status==="dependent"?"相关性未排除":types[row.status];
            const mode=z?window.heightCheckUI?.sampling?.(row.diameter_m,row.sampling_source):"";
            const notes=z?heightNotes(row,versions.size>1&&algorithms.get(row.id)):[];
            const simple=z&&!row.stats_conflict&&eligible.filter(s=>s.kind==="dem").length===1;
            const text=[simple?"高程检验":title+" · "+row.label,z?row.id?.slice(0,8):"",mode,purpose||kind||"依据待核对",
              row.date].filter(Boolean).join(" · ");
            const measures=[row.n+"/"+row.total+" 点",notes[0],
              row.rmse==null||row.stats_conflict?"":"RMSE "+fmt(row.rmse)+" m",
              row.peak&&!row.stats_conflict?"最大绝对高差 "+fmt(row.peak.magnitude)+" m":""].filter(Boolean);
            const show=()=>z?window.productionUI.showRun(row.id).catch(fail):
              window.resultView.show(run,row.step+"/product",{version:data.version,xy:row.id});
            const report=()=>window.resultDelivery.show(run,row.step,null,z?{check:row.id}:{xy:row.id});
            const risk=z&&(singlePoint(row)||row.stats_conflict);
            const desc=node("p",text,row.stats_conflict?"tg-miss":undefined);
            desc.append(node("span",measures.join(" · "),"muted"));
            if(notes[1]||notes[2])desc.append(node("span",notes.slice(1).filter(Boolean).join(" · "),risk?"tg-miss":"muted"));
            line.append(desc,button("查看检验",show));
            if(!partial&&!row.stats_conflict)line.append(button("带入质检报告",report));
            lines.push({line,step:row.step,risk});
          }
        }
        const count=lines.length;
        for(const row of unavailable){
          const line=node("div",undefined,"button-row");
          line.append(node("p","高程检验 "+row.id.slice(0,8)+" · 文件或检验依据未能核实，已排除。","tg-miss"),
            button("查看运行",()=>window.productionUI.showRun(row.id).catch(fail)));
          lines.push({line,step:row.step,risk:true});
        }
        for(const row of planarIssues){
          const reason=row.count==null?"记录索引无法读取":row.count+" 份记录未能核实，已排除";
          const line=node("p","平面检验 · "+row.label+" · "+reason+"。请核对任务目录后刷新。","tg-miss");
          lines.push({line,step:row.step,risk:true});
        }
        // Keep the selected product and its warnings visible. Never rank by RMSE.
        const order=r=>(focus&&r.step!==focus?2:0)+(r.risk?0:1);
        lines.sort((a,b)=>order(a)-order(b));
        area.append(...lines.slice(0,4).map(r=>r.line));
        if(lines.length>4){
          const rest=node("details");
          rest.append(node("summary","展开其余 "+(lines.length-4)+(planarIssues.length?" 项":" 份检验")),...lines.slice(4).map(r=>r.line));
          area.append(rest);
        }
        check.textContent="刷新本版检验";
        const pending=planarIssues.length?"，部分记录待核实":unavailable.length?"，另 "+unavailable.length+" 份待核实":"";
        area.prepend(node("p",count?"本版关联 "+count+" 份检验"+pending+"。样本误差仅描述有依据的位置，不能推断全区精度。":
          lines.length?"关联的检验暂不可用，请核对运行和原始文件。":
          "本版尚无匹配且有效的检验记录。父版与其他图层的结论不会自动继承。","muted"));
        // A focused review should not immediately offer an unrelated image or height check.
        if(partial||focus)return;
        const covered=new Set([...data.vertical,...data.planar].filter(row=>!row.stats_conflict).map(row=>row.step));
        for(const row of planarIssues)covered.add(row.step);
        const missing=eligible.filter(step=>!covered.has(step.id));
        if(missing.length){
          const steps=node("select"),row=node("div",undefined,"button-row");
          steps.setAttribute("aria-label","选择本版尚未检验的成果");
          for(const step of missing)steps.add(new Option(step.label,step.id));
          steps.selectedIndex=0;
          const start=button("",()=>{
            const step=missing[steps.selectedIndex];
            if(step.kind==="dem")window.heightCheckUI.open(run,step);
            else window.resultView.show(run,step.id+"/product",{version:data.version,xy:"new"});
          });
          steps.onchange=()=>{start.textContent=missing[steps.selectedIndex].kind==="dem"?"检查高程":"检查平面位置";};
          steps.onchange();row.append(steps,start);area.append(row);
        }
      }catch(e){if(alive())area.replaceChildren(node("p",e.message,"error"));}
      finally{if(alive())check.disabled=false;}
    });
    check.id="tg-review";
    box.hidden=false;box.append(check,area);
  }
  function drawReport(r,run){
    // Background status polling for another run must not reset an open list.
    const token=["succeeded","partial"].includes(run?.status)?
      JSON.stringify([run.task_id,run.id,run.hash,run.status,run.updated_at,run.invalid_steps,heightStamp(run)]):"";
    if(token&&el("report").dataset.review===token&&el("review"))return;
    review=null;
    el("report").dataset.review=token;
    const box=el("report");box.replaceChildren();box.hidden=!r?.results?.length;
    if(box.hidden){inspection(box,run,r);return;}
    box.append(node("strong",summary(r)));
    if(r.output_scope==="images")box.append(node("p","以下覆盖率和缺口仅代表影像出图范围，不能据此判断原研究区是否达标。","tg-miss"));
    if(r.partition_ids)box.append(node("p","仅报告本次 "+r.partition_ids.length+" 个分区，不能据此判断全研究区是否达标。","tg-miss"));
    const wrap=node("details");
    wrap.append(node("summary","逐景正射检查"));
    for(const item of r.results){
      const repeat=r.settings.repeat;
      const pct=value=>value==null?"待核验":value<r.settings.coverage&&Number(value.toFixed(4))>=r.settings.coverage?
        "<"+r.settings.coverage+"%":fmt(value)+"%";
      const title=item.label+" · "+item.spacing+" m"+(item.spacing_ok?"":"（比目标粗）")+(item.basis==="stereo"?" · 纯立体 ":item.basis==="usable"?" · 影像可用 ":" · 有值 ")+pct(item.coverage);
      const strict=item.repeat_basis==="disjoint";
      const multi=repeat>1&&item.basis!=="stereo"?" · ≥ "+repeat+" 次覆盖 "+pct(item.repeat_coverage):"";
      const gap=" · 最大无值缺口 "+area(item.largest_gap_m2)+
        (repeat>1?" · 最大连续支撑缺口（含次数不足） "+(item.largest_support_gap_m2==null?"待核验":area(item.largest_support_gap_m2)):"")+
        (item.basis==="usable"?" · 显示完整率 "+pct(item.completeness):item.basis==="stereo"?
        " · ≥ "+repeat+" 对覆盖 "+pct(strict?item.pair_coverage:item.repeat_coverage)+(strict?"":"（验收）")+
        " · ≥ "+repeat+" 对无共景覆盖 "+pct(item.disjoint_coverage)+(strict?"（验收）":"")+" · 最终完整率 "+pct(item.completeness):"");
      const missed=item.coverage_ok===false||item.gap_ok===false||!item.spacing_ok;
      const line=node("p",title+multi+gap+(item.coverage_ok===false?" · 覆盖不足":item.coverage_ok==null?" · 覆盖待核验":"")+
          (item.gap_ok===false?" · 缺口超限":item.gap_ok==null&&r.settings.max_gap_m2!=null?" · 缺口待核验":""),missed?"tg-miss":undefined);
      if(item.kind==="ortho"&&r.results.some(k=>k.kind==="mosaic"))wrap.append(line);
      else box.append(line);
    }
    if(wrap.childElementCount>1)box.append(wrap);
    box.append(node("p","按成果投影格网和四邻域统计覆盖与缺口。精度需另看同版本的检验记录。","muted"));
    inspection(box,run,r);
  }
  window.targetsUI={load,saved,syncSelection,drawPlan,drawReport,area,heightStamp};
})();
