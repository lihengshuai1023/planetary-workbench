"use strict";
// This panel never adopts a result, writes a measurement or starts a production job.
(()=>{
  const panel=$("prod-assessment"),page=$("results-panel");
  const kinds=["dem","dom_fusion","mosaic","ortho","geometry"];
  const label={dem:"DEM",mosaic:"DOM 镶嵌",dom_fusion:"DOM 判读图",ortho:"单景正射",geometry:"球面投影"};
  const fmt=(n,d=2)=>Number.isFinite(n)?n.toLocaleString("zh-CN",{maximumFractionDigits:d}):"未知";
  const pct=(n,total)=>{
    if(!Number.isSafeInteger(n)||!Number.isSafeInteger(total)||total<1||n<0||n>total)return "未知";
    const ratio=100*n/total;
    return ratio>=99.995&&n<total?">99.99%":ratio<.005&&n>0?"<0.01%":fmt(ratio)+"%";
  };
  const button=(title,action,cls)=>{
    const b=node("button",title,cls);b.type="button";b.onclick=action;return b;
  };
  let currentRun=null,stamp=null,seq=0,active=null;
  function clear(){
    ++seq;currentRun=active=stamp=null;
    panel.hidden=true;panel.replaceChildren();
  }
  function visible(run){
    return run&&current?.id===run.task_id&&!page.hidden&&!$("prod-detail").hidden&&$("prod-runs").value===run.id;
  }
  const peerLimit=4;
  function counterparts(run,limit=peerLimit){
    const options=[...($("prod-runs").options||[])],source=options.find(o=>o.value===run.id);
    const [key,grid]=(source?.dataset.stereoPair||"").split(":");
    if(!key||run.status!=="succeeded"||!["true","false"].includes(source.dataset.stereoBundle))return [];
    // Keep menu order within each group. Only the server can verify a candidate.
    const exact=[],legacy=[],opposite=String(source.dataset.stereoBundle!=="true");
    for(const o of options){
      if(o.value===run.id||o.dataset.status!=="succeeded"||o.dataset.stereoBundle!==opposite||
         !/^[0-9a-f]{32}$/.test(o.value))continue;
      const [other,spacing]=(o.dataset.stereoPair||"").split(":");
      if(other!==key||grid&&spacing&&grid!==spacing)continue;
      const bucket=grid&&spacing?exact:legacy;
      if(bucket.length<limit)bucket.push(o.value);
      if(exact.length===limit||!grid&&legacy.length===limit)break;
    }
    return exact.concat(legacy).slice(0,limit);
  }
  function currentPeer(run,id){
    return active?.peers?.includes(id)&&counterparts(run).includes(id);
  }
  function draw(run){
    const opts=run.snapshot?.options;
    if(!opts||["running","queued"].includes(run.status)||opts.trial||opts.trial_pairs){
      clear();return;
    }
    const products=run.completed.filter(s=>kinds.includes(s.kind)&&s.result&&!s.result.candidate);
    if(!products.length){clear();return;}
    const key=JSON.stringify([run.task_id,run.id,run.hash,run.status,run.revision,run.current_revision,run.attempt,
      run.updated_at,run.invalid_steps,products.map(s=>[s.id,s.files?.find(f=>f.role==="product")?.sha256])]);
    if(key!==stamp){clear();stamp=key;}
    currentRun=run;
    if(!visible(run))return;
    // A second inspection can finish without changing the original DEM or its timestamps.
    const checks=JSON.stringify([window.targetsUI?.heightStamp?.(run),counterparts(run,peerLimit+1).map(id=>
      [id,window.targetsUI?.heightStamp?.({id,completed:run.completed})])]);
    if(active){
      if(active.checks!==checks){active.checks=checks;load(active);}
      return;
    }
    const bad=products.filter(s=>run.invalid_steps?.[s.id]!=null);
    const choices=products.filter(s=>!bad.includes(s)).sort((a,b)=>kinds.indexOf(a.kind)-kinds.indexOf(b.kind));
    const head=node("div",undefined,"qa-head");
    const scope=[];
    if(run.revision!==run.current_revision&&run.current_revision!=null)scope.push("历史配置 "+run.revision);
    if(run.status!=="succeeded")scope.push("仅已完成部分");
    if(bad.length)scope.push(bad.length+" 项成果失效，已排除");
    const state=node("span",scope.join(" · "),"muted");
    state.setAttribute("role","status");
    head.append(node("strong","成图诊断"),state);
    const session=active={run,checks,groups:[],content:node("div"),state,scope:state.textContent,loading:false};
    panel.replaceChildren(head,session.content);panel.hidden=false;
    if(!choices.length){
      state.textContent="成果或上游文件已失效。请核对下方步骤的文件位置，再刷新记录。";
      return;
    }
    for(const dem of [true,false]){
      const items=choices.filter(s=>(s.kind==="dem")===dem);
      if(!items.length)continue;
      const group={items,index:0,slot:node("div")};session.groups.push(group);
      const row=node("div",undefined,"qa-group");
      row.append(group.slot);session.content.append(row);
      if(items.length===1)continue;
      const sel=node("select");
      sel.setAttribute("aria-label",dem?"诊断哪一幅 DEM":"诊断哪一幅影像");
      for(const s of items){
        const description=s.kind==="mosaic"&&s.label==="正射镶嵌与重叠统计"?"":s.label||s.id;
        sel.add(new Option([label[s.kind],description].filter(Boolean).join(" · "),s.id));
      }
      const picker=node("label",dem?"高程模型":"正射影像","qa-picker");
      picker.append(sel);row.prepend(picker);
      sel.onchange=()=>{
        if(active!==session||sel.selectedIndex<0)return;
        group.index=sel.selectedIndex;load(session);
      };
    }
    load(session);
  }

  function check(run,rows,v){
    if(!v||v.task_id!==run.task_id||v.run!==run.id||v.hash!==run.hash||v.status!==run.status||
       v.revision!==run.revision||v.attempt!==(run.attempt??null)||v.updated_at!==(run.updated_at??null)||
       !/^[0-9a-f]{64}$/.test(v.version)||!Array.isArray(v.products)||v.products.length!==rows.length)return false;
    return rows.every((s,i)=>{
      const p=v.products[i],sha=s.files?.find(f=>f.role==="product")?.sha256;
      return p&&p.id===s.id&&p.kind===s.kind&&p.sha256===sha&&/^[0-9a-f]{64}$/.test(sha)&&p.inspection&&p.basis;
    });
  }
  async function load(session){
    const {run,content,state}=session;
    if(!visible(run)||active!==session||!session.groups.length)return;
    const ticket=++seq,alive=()=>ticket===seq&&session===active&&visible(run);
    const rows=session.groups.map(g=>g.items[g.index]);
    const opened=new Set([...content.querySelectorAll("details[open]")].map(d=>d.dataset.step));
    const before=document.activeElement,buttons=".qa-product :is(button,summary)";
    const focus=[...content.querySelectorAll(buttons)].indexOf(before);
    session.loading=true;
    state.textContent="正在核对本版覆盖、缺口和检验记录…";
    // Keep the picker beside the group it controls. Clear stale measurements
    // immediately without dropping keyboard focus while the new evidence loads.
    for(const group of session.groups)group.slot.replaceChildren();
    content.setAttribute("aria-busy","true");
    try{
      const request={hash:run.hash,assessment:{attempt:run.attempt??null,status:run.status,updated_at:run.updated_at??null,
        steps:rows.map(s=>s.id)}};
      const menu=rows.some(s=>s.kind==="dem")?counterparts(run,peerLimit+1):[];
      const peers=menu.slice(0,peerLimit);
      session.truncated=menu.length>peerLimit;
      session.peers=peers;
      if(peers.length)request.assessment.stereo_peer=peers.length===1?peers[0]:peers;
      let data;
      // A previous run can still own the spatial index when the user changes
      // the selection. Wait briefly, without competing with a manual diagnosis.
      for(const delay of [0,350,1000,2000,3500]){
        if(delay){
          state.textContent="上一项空间诊断还在进行，稍后自动核对本版…";
          await new Promise(resolve=>setTimeout(resolve,delay));
          if(!alive())return;
        }
        data=await api("tasks/"+run.task_id+"/production/"+run.id+"/view/quality","POST",request);
        if(!alive())return;
        if(!check(run,rows,data))throw Error("成果版本、步骤或文件标识已变化，请刷新记录。");
        if(!data.products.some(p=>p.origin==="busy"))break;
      }
      const cards=data.products.map((p,i)=>card(run,rows[i],p,data.version,alive,opened.has(p.id),data.adjustment));
      state.textContent=session.scope;
      if(data.products.some(p=>p.origin==="busy")){
        state.append(button("重新核对空间诊断",()=>{if(alive())load(session);}));
      }
      cards.forEach((item,i)=>session.groups[i].slot.replaceChildren(item));
      if(focus>=0&&document.activeElement===document.body){
        const button=content.querySelectorAll(buttons)[focus];
        if(button?.textContent===before.textContent)button.focus({preventScroll:true});
      }
    }catch(e){
      if(!alive())return;
      state.textContent="诊断未完成";
      session.groups[0].slot.replaceChildren(node("span",e.message||"未能取得本版证据。","prod-gap"),
        button("刷新记录",()=>{if(alive())$("prod-refresh").click();}));
    }finally{
      if(alive()){session.loading=false;content.removeAttribute("aria-busy");}
    }
  }
  function precision(p,detail){
    const axis=p.kind==="dem"?"高程":"平面";
    const q=p.inspection,s=q.sample;
    const types={held_out:"整轨留出",tuning:"调参验证",reused:"重复使用的终检组",correlated:"相关检核",
      external_samples:"外部检查点（独立性依赖声明）",dependent:"相关对照",relative:"相对配准",tune:"调参对照"};
    if(q.incomplete)detail.append(node("p",q.stats_conflict?"有效点数、轨道或关联组数与统计记录不一致，已隐藏冲突的高差统计，请核对原始记录。":
      "部分检验记录无法核实，请刷新记录并检查原始文件。","prod-gap"));
    if(s){
      const result=s.sample_target==null?"":("。仅本组样本"+(s.sample_target?"达到":"超出")+"目标 "+fmt(s.target_m,4)+" m");
      const groups=s.groups==null?"":"，来自 "+fmt(s.groups)+(s.grouped?" 个关联组":" 条轨道");
      const purpose=s.status==="tuning"&&s.comparison_only===true?"仅作高程对照":types[s.status];
      detail.append(node("p",(purpose||"证据待核对")+" · "+fmt(s.n)+"/"+fmt(s.total)+
        " 点有值"+groups+(p.kind==="dem"&&!s.grouped?" · "+(window.heightCheckUI?.sampling?.(s.diameter_m,s.sampling_source)||"取样未核实"):"")+
        " · "+axis+" RMSE "+fmt(s.rmse,4)+" m"+
        (s.peak?" · 最大绝对高差 "+fmt(s.peak.magnitude,3)+" m":"")+result+"。"));
      if(!q.incomplete&&s.tendency)detail.append(node("p",s.tendency.title+"。"+s.tendency.advice));
      if(s.target_note)detail.append(node("p","目标未判定。"+s.target_note,"prod-gap"));
    }else if(q.usable){
      const usages=[q.comparisons&&q.comparisons+" 份仅作高程对照",q.external&&q.external+" 份外部检查",
        q.held&&q.held+" 份整轨留出"].filter(Boolean);
      const trend=q.trends&&!q.incomplete?q.trends+" 份有平均高差提示。":"";
      detail.append(node("p",fmt(q.usable)+" 份检验有样本"+(usages.length?"，其中 "+usages.join("、"):"")+"。"+
        (q.exceeded?fmt(q.exceeded)+" 份外部样本误差超出目标。":"")+trend+
        (p.kind==="dem"?"不同记录可能复用同一批点，请逐份查看。":"请分别查看其样本范围。")));
    }else if(!q.incomplete)detail.append(node("p",q.empty_comparison?"仅作高程对照 · 无有效样本":
      q.records?"本版记录未提供可用的检查样本。":"本版未找到匹配的"+axis+"检验记录。"));
    if(q.concentrated)detail.append(node("p",s?.peak?
      "一个点占高差平方和的 "+fmt(s.peak.share*100,1)+"%。请在检验记录中核对最大高差。":
      "检验记录中已标出单点占高差平方和至少一半的样本。","prod-gap"));
    if(q.single_track)detail.append(node("p",(q.usable===1?"本次":"至少一份")+"检验的有效点全部来自同一条轨道，不能作为多轨独立检核。","prod-gap"));
    if(q.single_group)detail.append(node("p",(q.usable===1?"本次":"至少一份")+"外部检验仅含一个有效关联组，无法检查组间偏差。","prod-gap"));
    if(q.unknown_groups)detail.append(node("p","可用轨道或关联组数量未核实，不能据此认定具有多组独立支持。","prod-gap"));
    detail.append(node("p","检查点只支持取样位置。格距、覆盖率、相对平差残差都不能证明全区精度。","muted"));
    if(q.incomplete)return axis+"检验待核对";
    if(q.empty_comparison)return "仅作高程对照 · 无有效样本";
    if(q.single_track)return q.usable===1?"高程仅单轨 · 全区未证实":"含单轨检验 · 全区未证实";
    if(q.single_group)return "含单组检验 · 全区未证实";
    if(q.external)return axis+"有外部样本 · 全区未证实";
    if(q.held)return axis+"有留出样本 · 全区未证实";
    if(q.usable)return axis+"仅有对照 · 独立精度未检";
    return axis+"精度未检验";
  }
  function coverage(p,detail){
    const n=p.counts,b=p.basis,scope=p.output_scope==="images"?"影像出图范围":p.partitioned?"所选分块":"研究区";
    if(!n)return scope+"覆盖未知";
    const rate=v=>pct(v,n.area);
    let summary=scope+"有值 "+rate(n.valid);
    if(b.type==="stereo"){
      summary="纯立体 "+rate(b.valid)+" · 最终 "+rate(n.valid);
      if(b.interpolation!=null)detail.append(node("p","局部插值 "+fmt(b.interpolation)+" 格 · LOLA 补缺 "+
        fmt(b.lola)+" 格 · 人工采纳 "+fmt(b.reviewed)+" 格。三者只计入最终完整率。"+
        (b.direct!=null?"纯立体范围内有直接落点 "+fmt(b.direct)+" 格。":"")));
    }else if(b.type==="usable"){
      summary="可用影像 "+rate(b.valid)+" · 显示有值 "+rate(n.valid);
      detail.append(node("p","低质量回退 "+fmt(b.fallback)+" 格，仅供判读。需要量测时请查看分源正射原值。"));
    }
    if((p.partitioned||p.output_scope==="images")&&b.type!=="raster")summary=scope+" · "+summary;
    const g=p.spatial;
    detail.prepend(node("p",p.label+" · 格距 "+fmt(p.spacing,4)+" m · "+scope+"内 "+fmt(n.area)+" 格，有值 "+
      fmt(n.valid)+" 格，缺测 "+fmt(n.missing)+" 格。"));
    if(g){
      if(n.missing)detail.append(node("p","内洞 "+fmt(g.interior)+" 处（"+fmt(g.interior_cells)+" 格），触边缺口 "+fmt(g.edge)+
        " 处（"+fmt(g.edge_cells)+" 格）。最大连续缺口 "+fmt(g.largest)+" 格。"));
      if(g.flagged)detail.append(node("p","另有 "+fmt(g.flagged)+" 个有值格带复核标记，可在地图查看。"));
    }else{
      detail.append(node("p",(p.origin==="busy"?"其他诊断正在进行。":p.origin==="unavailable"?"空间证据暂时无法读取。":
        "本次只读取已有统计。")+"点「"+(n.missing?"定位缺口":"核查空间风险")+"」可按需核对全图，图幅过大时请在图上框选。","muted"));
    }
    if(n.missing)summary+=" · 共缺 "+fmt(n.missing)+" 格";
    return summary+(g?(n.missing?" · 内洞 "+fmt(g.interior)+" 处 · 触边 "+fmt(g.edge)+" 处":" · 未见缺口"):
      n.missing?" · 缺口未分型":" · 空间风险未核对");
  }

  function targets(p,detail){
    const g=p.goal;
    if(!g)return;
    if(g.repeat){
      const unit=p.kind!=="dem"?"景":g.repeat_basis==="disjoint"?"对互不共景":g.repeat_basis==="observations"?"次观测":"对";
      const measured=g.measured==null?"待核验":g.measured<g.coverage&&Number(g.measured.toFixed(4))>=g.coverage?
        "<"+fmt(g.coverage,4)+"%":fmt(g.measured,4)+"%";
      detail.append(node("p","本版目标 · 格距 ≤ "+fmt(g.spacing,4)+" m，至少 "+g.repeat+" "+unit+
        "的覆盖 ≥ "+fmt(g.coverage)+"%，测得 "+measured+"。"+
        (g.gap_m2!=null?"连续缺口上限 "+fmt(g.gap_m2)+" m²。":"")));
    }
    if(g.below?.length){
      const names={spacing_ok:"格距",coverage_ok:"覆盖",gap_ok:"连续缺口"};
      detail.append(node("p",g.below.map(k=>names[k]).join("、")+"未达到本次设定。","prod-gap"));
    }
    if(g.unknown)detail.append(node("p","部分目标缺少可比数据，请查看下方指标。","prod-gap"));
  }
  function measurements(p,detail,adjustment){
    const m=p.measurements;
    if(m){
      if(m.occupied!=null)detail.append(node("p","有原始落点 "+fmt(m.occupied)+" 格。格内有点，仍可能没有高程。"));
      if(m.with_points!=null){
        if(p.counts.missing)detail.append(node("p","缺高程的格子中，有落点 "+fmt(m.with_points)+" 格，无直接落点 "+
          fmt(m.without_points)+" 格，落点未知 "+fmt(m.unknown)+" 格。"));
        if(m.indirect)detail.append(node("p",fmt(m.indirect)+" 格虽有高程却无直接落点，请核对格网化邻域。"));
      }else if(p.counts.missing)detail.append(node("p","尚未逐格对照原始落点，不能把缺高程直接归因于匹配失败。"));
      const gap=m.ungridded_ray_m,cut=m.triangulation_cutoff_m;
      if(gap){
        const range=gap.minimum===gap.maximum?fmt(gap.minimum,4):fmt(gap.minimum,4)+"–"+fmt(gap.maximum,4);
        const compare=cut!=null?"本次格网化的单点筛选上限为 "+fmt(cut,6)+" m。":"";
        detail.append(node("p","有落点但缺高程的格子中，"+fmt(gap.n)+" 格可查到平均交会误差，为 "+range+" m。"+
          compare+(m.can_screen?"":"请结合逐点误差和邻域复核，格内均值不能确定哪些点被剔除。")));
      }
      const ray=[];
      if(m.point_mean_m!=null)ray.push("区内原始点平均交会误差 "+fmt(m.point_mean_m,4)+" m");
      if(m.grid_mean_m!=null)ray.push("成果交会误差图均值 "+fmt(m.grid_mean_m,4)+" m");
      if(ray.length)detail.append(node("p",ray.join(" · ")+"。交会误差仅反映内部几何，不能作为外部高程精度。"));
    }
    if(adjustment){
      const values=adjustment.pairs.map(v=>fmt(v.before,3)+" → "+fmt(v.after,3)+" 像元（"+fmt(v.old_n)+" → "+fmt(v.n)+" 点）");
      detail.append(node("p","本次双景相对平差"+(adjustment.network?" · 控制网版本 "+String(adjustment.network).slice(0,8):"")+
        (values.length?"。两景重投影误差中位数分别为 "+values.join("、")+"。同名点可能经过筛选。":"。")));
    }
  }
  // Always show the same direction, whichever version the user is inspecting.
  function heightComparison(run,p,peer,alive,line,detail){
    const g=p.geometry,h=g.heights,q=p.inspection;
    if(!h||q.records!==1||q.incomplete||!q.sample?.comparison_only||
       q.sample.id!==(g.adjusted?h.after?.id:h.before?.id)||q.sample.total!==h.count||q.sample.diameter_m!==h.diameter_m||
       ![h.before,h.after].every(r=>/^[0-9a-f]{32}$/.test(r?.id)&&
         [r.version,r.plan,r.table].every(v=>/^[0-9a-f]{64}$/.test(v)))||h.before.id===h.after.id||
       ![h.common,h.count,h.orbits,h.better,h.worse].every(n=>Number.isSafeInteger(n)&&n>=0)||
       h.common<2||h.common>h.count||h.common>q.sample.n||h.orbits<1||h.orbits>h.common||
       h.better+h.worse>h.common||![h.before_m,h.after_m].every(n=>Number.isFinite(n)&&n>=0))return false;
    const before=g.adjusted?peer.id:run.id,after=g.adjusted?run.id:peer.id;
    function linked(){
      const options=[...$("prod-runs").options];
      const [a,b]=[h.before.id,h.after.id].map(id=>options.find(o=>o.value===id)?.dataset);
      return currentPeer(run,peer.id)&&a?.heightParent===before&&b?.heightParent===after&&
        a.title===b.title&&a.heightSampling&&a.heightSampling===b.heightSampling&&
        [a,b].every(s=>s.status==="succeeded"&&["matched","snapshot"].includes(s.heightSource)&&
            s.heightDiameter===String(h.diameter_m));
    }
    if(!linked())return false;
    const score=fmt(h.before_m,3)+" → "+fmt(h.after_m,3)+" m";
    const delta=fmt(h.before_m,3)===fmt(h.after_m,3)?"在显示精度下相同":h.before_m<h.after_m?"升高":"降低";
    const open=button("查看同点高差",async()=>{
      if(!alive()||open.disabled)return;
      open.disabled=true;
      try{
        const pair=await Promise.all([h.before.id,h.after.id].map(id=>api("tasks/"+run.task_id+"/production/"+id)));
        if(!alive()||document.querySelector("dialog[open]"))return;
        const matches=(s,i)=>{
          const source=i?h.after:h.before;
          const step=s?.completed?.find(r=>r.kind==="height_check"&&r.id==="residuals");
          return s?.id===source.id&&s.task_id===run.task_id&&s.hash===source.plan&&s.status==="succeeded"&&
            s.snapshot?.options?.parent_id===(i?after:before)&&s.snapshot?.options?.step_id===p.id&&
            s.snapshot?.laser?.comparison_only===true&&s.invalid_steps?.residuals==null&&
            step?.files?.find(f=>f.role==="spots")?.sha256===source.table;
        };
        if(!linked()||!pair.every(matches))
          throw Error("两版检验已变化，请刷新记录后重试。");
        open.disabled=false;
        open.focus({preventScroll:true});
        await window.resultView.show(pair[0],"residuals/product",false,h.after.id,
          {before:h.before.version,after:h.after.version});
      }catch(e){if(alive())fail(e);}
      finally{open.disabled=false;}
    },"qa-same-shots");
    open.title="同一组光斑，未追加平差 "+h.before.id.slice(0,8)+" → 双景平差 "+h.after.id.slice(0,8);
    line.append(node("span","平差前后 · 对照版 "+peer.id.slice(0,8)+" · "+(h.orbits===1?"单轨":"")+"同点高差 RMSE "+score),open);
    if(!g.review)line.classList.add("qa-pair-only");
    const sampling=window.heightCheckUI?.sampling?.(h.diameter_m,q.sample.sampling_source);
    detail.append(node("p","高程对照 · 未追加平差 → 双景平差。"+(sampling?sampling+"，":"")+
      fmt(h.count)+" 个候选光斑中，两版共同取到 "+fmt(h.common)+" 个，涉及 "+fmt(h.orbits)+
      " 轨。"+(h.orbits===1?"共同样本仅来自单轨。":"")+"高差 RMSE "+delta+"，绝对高差减小 "+fmt(h.better)+" 个、增加 "+fmt(h.worse)+
      " 个、不变 "+fmt(h.common-h.better-h.worse)+" 个。仅作样本对照，不能据此认定整图精度。"));
    return true;
  }
  function rayEvidence(run,p,alive,line,geometry){
    const g=p.geometry;
    if(p.kind!=="dem"||!g||g.adjusted!==run.snapshot.options.bundle||
        (g.matching&&g.matching!==run.snapshot.options.matching)||!Number.isFinite(g.median_m)||
        !Number.isFinite(g.pixel_m)||g.pixel_m<=0||!Number.isSafeInteger(g.count)||g.count<1)return "";
    const m=x=>x>0&&x<.0005?"<0.001 m":fmt(x,3)+" m";
    const peer=g.peer?.id&&currentPeer(run,g.peer.id)&&g.peer.adjusted===!g.adjusted&&
      Number.isFinite(g.peer.median_m)?g.peer:null;
    const method=g.matching&&window.trialsUI?.name?.(g.matching);
    geometry.append(node("p",(method?method+" · ":"")+"区内 "+fmt(g.count)+" 个原始点的射线间距中位数约 "+m(g.median_m)+
      "。两景各抽样 25 处，地面像元最大约 "+m(g.pixel_m)+"。"));
    if(g.review)line.append(node("strong","射线间距偏大 · 中位数约 "+m(g.median_m),"prod-gap"));
    const q=p.inspection;
    let paired=false;
    if(peer){
      const pair=g.adjusted?[peer,g]:[g,peer];
      const version=(peer.adjusted?"平差版 ":"未平差版 ")+peer.id.slice(0,8);
      geometry.append(node("p","同方法对照 · "+version+" · 未追加平差 "+m(pair[0].median_m)+" → 双景平差 "+m(pair[1].median_m)+
        "（射线间距中位数）。两次各自匹配，点位可能不同。请用同一组独立点核验高程。"));
      const go=button(g.adjusted?"查看未平差版":"查看平差版",()=>{
        if(alive()&&currentPeer(run,peer.id))window.productionUI.showRun(peer.id).catch(fail);
      });
      go.title="查看同一任务的另一版 "+peer.id.slice(0,8)+"，不采用成果";
      paired=heightComparison(run,p,peer,alive,line,geometry);
      if(g.review){
        if(!paired)line.append(node("span",(peer.adjusted?"平差版":"未平差版")+"约 "+m(peer.median_m)+" · "+peer.id.slice(0,8)+
          (q.records||q.incomplete?"。":"，射线间距不能代替高程检验。")));
        line.append(go);
      }else geometry.append(go);
    }
    const limited=active?.truncated&&(!peer||!paired&&q.sample?.comparison_only);
    const manual=!paired&&p.counts?.valid>0&&q.records>0&&(peer||limited||q.records>1)&&!!$("tg-review");
    if(limited)line.append(node("span","仅核对前 "+peerLimit+" 个候选版本，其余请在运行记录中查看。"));
    if(manual)line.append(node("span",(q.records>1?"本版有多份检验。":"")+
      "请打开「查看检验记录」→「查看检验」，确认能否使用「同点对照」。"));
    if(!g.review){
      if(manual||limited)line.classList.add("qa-pair-only");
      return manual;
    }
    geometry.append(node("p","至少 30 点且平均值和近似中位数都达到上述像元尺寸的两倍时提醒。请复核相机相对位置，不能据此判定高程超差。"));
    if(peer||limited)return manual;
    if(g.adjusted){
      line.append(node("span","平差后仍偏大，请复查原像量测和相机。"));
      return manual;
    }
    line.append(node("span","先做小范围平差试验，核对两景的相对位置。"));
    if(run.revision===current?.revision&&window.productionUI?.prepareBundleTrial){
      const prepare=button("准备平差试验",async()=>{
        if(!alive()||prepare.disabled)return;
        prepare.disabled=true;
        try{await window.productionUI.prepareBundleTrial(run);}
        catch(e){if(alive())fail(e);}
        finally{prepare.disabled=false;}
      });
      line.append(prepare);
    }
    return manual;
  }
  function screenPoints(run,p,version,alive,detail,text){
    const m=p.measurements;
    if(!m?.can_screen||!m.with_points||p.kind!=="dem")return;
    const summary=detail.querySelector("summary");
    const size=m.screen_bytes?"（约 "+Math.ceil(m.screen_bytes/1048576)+" MiB）":"";
    summary.textContent="依据与说明 · 展开核对落点"+size;
    const answer=node("p","","qa-screen");
    answer.setAttribute("role","status");
    text.prepend(answer);
    let started=false;
    detail.addEventListener("toggle",async()=>{
      if(started||!detail.open||!alive())return;
      started=true;
      summary.textContent="依据与说明 · 正在核对落点…";
      answer.textContent="正在核对缺高程格中的原始落点和交会误差…";
      const screening={step:p.id,version,sha256:p.sha256,updated_at:run.updated_at??null,attempt:run.attempt??null};
      try{
        const data=await api("tasks/"+run.task_id+"/production/"+run.id+"/view/quality","POST",{hash:run.hash,screening});
        if(!alive()||!answer.isConnected)return;
        const z=data?.evidence;
        if(data?.run!==run.id||data.hash!==run.hash||Object.keys(screening).some(k=>data[k]!==screening[k])||
           !z||z.cutoff!==(m.triangulation_cutoff_m??null)||z.cells!==m.with_points||
           ![z.cells,z.points].every(n=>Number.isSafeInteger(n)&&n>0)||z.cells>z.points||
           !Number.isFinite(z.minimum)||!Number.isFinite(z.maximum)||z.minimum<0||z.maximum<z.minimum)
          throw Error("成果或落点记录已变化，请刷新。");
        if(z.cutoff===null){
          if([z.above,z.near,z.all_above].some(n=>n!==null))throw Error("筛选上限记录不一致。");
          const range=fmt(z.minimum,4)+(z.maximum===z.minimum?"":"–"+fmt(z.maximum,4));
          answer.textContent=fmt(z.cells)+" 个缺高程格中有 "+fmt(z.points)+" 个直接落点，交会误差 "+range+
            " m。本版未登记筛选上限，无法判断有多少点超限。";
          summary.textContent="依据与说明 · 缺高程格内 "+fmt(z.points)+" 个落点，筛选上限未登记";
          answer.dataset.checked="range";
          return;
        }
        if(![z.above,z.near,z.all_above].every(n=>Number.isSafeInteger(n)&&n>=0)||
           z.above+z.near>z.points||z.all_above>z.cells||z.all_above>z.above||
           z.points-z.above<z.cells-z.all_above||(z.above===z.points)!==(z.all_above===z.cells))
          throw Error("筛选计数不一致，请刷新。");
        const uncertain=z.near?"另有 "+fmt(z.near)+" 点接近日志精度，未计入明确超限。":"";
        const finding=z.points===z.above?
          fmt(z.cells)+" 个缺高程格中的 "+fmt(z.points)+" 个直接落点全部超过筛选上限。":
          fmt(z.cells)+" 个缺高程格中，"+fmt(z.above)+" / "+fmt(z.points)+" 个直接落点超限。"+
            (z.all_above?"其中 "+fmt(z.all_above)+" 格的直接落点全部超限。":"");
        answer.textContent=finding+uncertain+(z.all_above?"可用较大格距试算，比较两版高程和缺口。":"请继续核对格网化邻域。");
        answer.dataset.checked="yes";
        summary.textContent="依据与说明 · 缺高程格内 "+fmt(z.above)+" / "+fmt(z.points)+" 个直接落点超限";
      }catch(e){
        if(alive()&&answer.isConnected){
          summary.textContent="依据与说明 · 未完成，重新展开可重试";
          answer.textContent="未完成逐点核对。"+e.message+" 请勿用格内均值推断筛选结果。";
          started=false;
        }
      }
    });
  }
  function card(run,step,p,version,alive,open,adjustment){
    const section=node("div",undefined,"qa-product"),heading=node("div",undefined,"qa-main");
    section.dataset.step=p.id;
    const detail=node("details"),text=node("div",undefined,"qa-evidence");
    detail.dataset.step=p.id;detail.open=open;
    detail.append(node("summary","依据与说明"),text);
    const caveat=p.warnings.length||p.counts?.missing||p.findings.length||!p.counts||p.goal?.below?.length||
      p.inspection.concentrated||p.inspection.exceeded||p.inspection.incomplete||p.basis.valid!==p.counts?.valid||p.kind==="geometry";
    const plain=p.status==="统计范围内均有值";
    const problem=p.findings.find(r=>r.title===p.status);
    const unknown=p.findings.find(r=>r.code==="unknown");
    const partial=problem&&["centre","neighbour","outside","no_points","rejected"].includes(problem.code);
    let status=p.status;
    const indirect=status==="来源需复核"&&p.findings.length===1&&p.findings[0].code==="indirect";
    if(indirect)status=fmt(p.findings[0].pixels)+" 格有高程但无直接落点";
    if(partial)status=fmt(problem.pixels)+" 格"+status+(unknown?" · "+fmt(unknown.pixels)+" 格待核对":"");
    const q=p.inspection,peak="高差受单点影响较大";
    const impact=q.usable>1?q.concentrated+"/"+q.usable+" 份检验受单点影响较大":peak;
    if(status===peak)status=impact;
    const title=node("strong",plain?p.name:p.name+" · "+status,caveat?"prod-gap":"qa-title");
    const coverageBox=node("div"),accuracyBox=node("div"),geometryBox=node("div");
    const cov=coverage(p,coverageBox);
    const evidence=precision(p,accuracyBox);
    coverageBox.prepend(node("strong","覆盖与缺口"));accuracyBox.prepend(node("strong","精度依据"));
    text.append(coverageBox,accuracyBox);
    const trend=!p.inspection.incomplete&&p.inspection.sample?.tendency;
    heading.append(title,node("span",cov),node("span",trend?trend.title+" · "+evidence:evidence,"muted"));
    if(q.concentrated&&p.status!==peak)heading.append(node("span",impact,"prod-gap"));
    if(p.goal?.below?.length&&!["格距偏大","覆盖不足","连续缺口过大"].includes(p.status)){
      heading.append(node("span","有成图指标未达标","prod-gap"));
    }
    targets(p,coverageBox);
    measurements(p,geometryBox,adjustment);
    screenPoints(run,p,version,alive,detail,geometryBox);
    const line=node("div",undefined,"qa-rays");
    const manual=rayEvidence(run,p,alive,line,geometryBox);
    if(geometryBox.childElementCount){
      geometryBox.className="qa-geometry";
      geometryBox.prepend(node("strong",p.kind==="dem"?"格网与相机":"相机与投影"));
      text.append(geometryBox);
    }
    const actions=node("div",undefined,"qa-actions");
    const first=p.findings[0];
    const show=(params={})=>{
      if(alive())window.resultView.show(run,p.id+"/product",{version,...params});
    };
    const issue=p.counts?.missing||p.findings.length||!p.spatial;
    const risk=first?.mapped&&first.code!=="unknown";
    const locate=button(risk?"定位风险":p.counts?.missing?"定位缺口":p.spatial?"查看风险":"核查空间风险",
      ()=>show({full:true,category:first?.category,reason:risk?first.code:null}),"qa-locate");
    const view=button("查看成果",()=>show(),"qa-view");
    if(issue)actions.append(locate);
    const layer=p.basis.type==="usable"?"fallback":"source";
    if(p.counts&&p.basis.valid!=null&&p.counts.valid>p.basis.valid&&step.files.some(f=>f.role===layer)){
      actions.append(button(layer==="fallback"?"查看回退位置":"查看高程来源",()=>{
        if(alive())window.resultView.show(run,p.id+"/"+layer,{version});
      }));
    }
    actions.append(view);
    if(p.counts?.valid){
      const check=button(step.kind==="dem"?"检验高程":"检验平面位置",()=>{
        if(!alive())return;
        if(step.kind==="dem"){
          // A legacy raster can have an intact frozen grid but no statistics.
          // Use the grid for the footprint-size control without editing the run.
          const raster={...step.result.raster,resolution_m:p.spacing};
          window.heightCheckUI.open(run,{...step,result:{...step.result,raster}}).catch(fail);
        }else show({xy:"new"});
      },"qa-check");
      const records=$("tg-review");
      if(!q.records&&!(p.kind==="dem"&&q.incomplete&&records))actions.append(check);
      else{
        const sample=q.sample;
        if(!manual&&sample?.id&&!q.incomplete&&(p.kind!=="dem"||q.records===1)){
          const compare=p.kind==="dem"&&window.resultView?.hasHeightPeer?.(sample.id,run.id);
          actions.append(button(compare?"查看检验与对照":"查看本图检验",()=>{
            if(!alive())return;
            if(p.kind!=="dem"){show({xy:sample.id});return;}
            window.productionUI.showRun(sample.id).then(target=>{
              if(!compare||target?.id!==sample.id||target.task_id!==run.task_id||!visible(target)||
                  !window.resultView?.hasHeightPeer?.(sample.id,run.id))return;
              const entry=$("prod-results")?.querySelector(".rv-spot-revisions");
              if(!entry)return;
              entry.scrollIntoView({block:"center"});
              entry.querySelector("select")?.focus({preventScroll:true});
            }).catch(fail);
          }));
        }
        else if(records)actions.append(button("查看检验记录",()=>{
          if(!alive())return;
          const b=$("tg-review");
          if(b){
            b.scrollIntoView({block:"center"});b.focus();
            if(b.disabled)return;
            b.dataset.step=p.id;b.click();delete b.dataset.step;
          }
        }));
        check.textContent=p.kind==="dem"?"新建高程检验":"新建平面检验";
        // Rechecking a DEM must not require expanding the optional point-cloud scan.
        (p.kind==="dem"?actions:accuracyBox).append(check);
      }
    }
    if(p.findings.length>1||p.findings.length&&!risk){
      const row=node("div",undefined,"qa-actions");
      for(const r of p.findings){
        const name=r.title+" "+fmt(r.pixels)+" 格";
        const chip=r.mapped?button(name,()=>show({full:true,category:r.category,reason:r.code})):node("span",name+"（登记统计）");
        chip.title=r.advice;row.append(chip);
      }
      coverageBox.append(row);
      if(p.findings.length>1)coverageBox.append(node("p","同一格可有多项标记，各项不能直接相加。","muted"));
    }
    for(const warning of p.warnings)coverageBox.append(node("p",warning,"prod-gap"));
    if(p.counts?.missing)coverageBox.append(node("p","上下或左右相连的空格算一处。接触边界（含内环）算触边，其余算内洞。","muted"));
    const foot=node("div",undefined,"qa-foot");
    let advice=p.advice;
    if(problem?.code==="rejected"&&p.measurements?.can_screen)
      advice=p.measurements.triangulation_cutoff_m!=null?
        "先核对直接落点是否超过筛选上限，再看格距和邻域。":
        "筛选上限未登记，可核对原始落点的交会误差和邻域。";
    if(partial&&unknown&&["centre","neighbour","outside"].includes(problem.code))
      advice="先定位已知的地形缺口，其余位置请核对原片和插值邻域。";
    if(indirect)advice="定位这些格子，查看周围是否有立体点。";
    foot.append(node("span",advice),actions);
    section.append(heading);
    if(line.childElementCount)section.append(line);
    section.append(foot,detail);
    return section;
  }

  // A task can load while a different page is visible. Only diagnose the run
  // the user actually opens. Cancel stale responses even for the same run ID.
  new MutationObserver(()=>{
    if(page.hidden){
      ++seq;active=null;panel.hidden=true;panel.replaceChildren();
    }else if(currentRun)draw(currentRun);
  }).observe(page,{attributes:true,attributeFilter:["hidden"]});
  $("prod-refresh").addEventListener("click",clear);
  $("rv-dialog").addEventListener("close",()=>{
    if(active&&!active.loading&&!$("rv-dialog").open)load(active);
  });
  window.resultAssessment={draw,clear};
})();
