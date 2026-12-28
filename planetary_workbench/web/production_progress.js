"use strict";
// 计划顺序、正在执行的并行组和已发布成果是三件事。只有落入 completed 的步骤才能定位成果。
(() => {
  const el = name => $("prod-"+name);
  const stages = {camera:"相机检查",ortho:"地形正射",geometry:"球体校正",calibrate:"辐射定标",cdr:"CDR 转换"};
  const outcomes = {current:"进行中",finished:"已保存",failed:"失败",blocked:"未执行",pending:"待处理",invalid:"需检查",skipped:"跳过"};
  let identity, rows=[], signature;
  function describe(run,busy) {
    const {steps,images}=run.snapshot, done=new Map(run.completed.map(r=>[r.id,r]));
    const inFlight=new Set(busy?[run.active_step,...(run.projection_steps||[])].filter(Boolean):[]);
    const standby=new Set(run.standby||[]);
    return steps.map((step,i)=>{
      const report=done.get(step.id);
      const invalid=run.invalid_steps?.[step.id],branch=run.branch_errors?.[step.id],trial=report?.result?.trial;
      const error=invalid||branch||trial?.failure;
      const blocked=branch&&step.dependencies?.some(id=>!done.has(id)||run.invalid_steps?.[id]);
      const failed=run.status==="failed";
      const culprit=!!branch||trial?.success===false||failed&&!report&&
        (run.active_step===step.id||(!run.active_step&&steps.length===1));
      const state=invalid?"invalid":blocked?"blocked":culprit?"failed":error?"invalid":report?"finished":standby.has(step.id)?"skipped":
        inFlight.has(step.id)?"current":failed||run.status==="cancelled"?"blocked":"pending";
      const image=Number.isInteger(step.index)&&images[step.index];
      let label=step.label;
      if (image&&stages[step.kind]) {
        const batch=step.batch?"第 "+step.batch+" 批 · ":"";
        label=batch+"第 "+(step.index+1)+" 景 · "+stages[step.kind]+" · "+image.product_id;
      } else if(step.pair&&["stereo","dem"].includes(step.kind))
        label="第 "+step.pair.number+" 对 · "+(step.kind==="stereo"?"立体匹配":"DEM");
      return {id:step.id, number:i+1, kind:step.kind, label, full:step.label, state, saved:!!report, error};
    });
  }

  function boundary(run,list,busy,waitFor) {
    const current=list.filter(r=>r.state==="current");
    const running=current.map(r=>r.label).join("  ｜  ");
    const checkpoint=run.checkpoint;
    if (busy) {
      if (run.request==="cancel") return "正在停止当前工作，已保存的步骤会保留。";
      if (run.request==="pause") return (current.length?waitFor+"结束后暂停，不再启动下一步。":"正在等待安全暂停。") + running;
      if (running) return (current.length>1?"并行处理 "+current.length+" 景":"第 "+current[0].number+" 步")+" · "+running;
      return "";
    }
    if(run.status==="succeeded"||run.status==="partial"||run.revision!==run.current_revision) return "";
    if(Object.keys(run.invalid_steps||{}).length) return "";
    if(run.snapshot.options.trial&&list.every(row=>row.saved))return "";
    if(run.pair_results) return "继续时逐对核对已保存成果。各对的状态和重试入口见下方。";
    const next=list.find(r=>!r.saved&&r.state!=="skipped");
    if(!next) return list.length?"步骤均已保存，继续后复核成果并确认完成。":"";
    const saved=checkpoint?.kind===next.kind && (!checkpoint.step_id||checkpoint.step_id===next.id);
    return "继续时先核对输入和已保存成果，从第 "+next.number+" 步接续 · "+next.label+
      (saved?" · 核对通过后复用已保存的"+checkpoint.label:"");
  }

  function navigate(row) {
    const card=$("prod-result-"+row.id);
    if (!card) return;
    if(row.kind==="trial"||row.kind==="trial_site")card.open=true;
    card.scrollIntoView({block:"center"});
    card.focus({preventScroll:true});
  }
  function issue(run) {
    const invalid=run.invalid_steps||{};
    const affected=run.snapshot.steps.filter(step=>invalid[step.id]);
    const roots=affected.filter(step=>!step.dependencies?.some(id=>invalid[id]));
    const first=roots[0]||affected[0];
    const count=affected.length-roots.length;
    const summary=roots.length&&count?
      roots.length+" 步需先检查，另有 "+count+" 步依赖这些结果。":
      Object.keys(invalid).length+" 步需检查。";
    const message=summary+"请先核对原任务库和文件，再点“刷新记录”。下方保留运行时统计。";
    const step=first&&run.completed.find(item=>item.id===first.id);
    return {message,number:step?run.snapshot.steps.indexOf(first)+1:0,open:()=>navigate(step)};
  }

  function update() {
    const compact=value=>value.toLowerCase().replace(/\s+/g,"");
    const filter=el("step-filter").value, term=compact(el("step-query").value);
    const match=rows.filter(row=>(!filter||filter===row.state)&&
      (!term||[row.label,row.full,row.id,"第 "+row.number+" 步"].some(v=>v&&compact(v).includes(term))));
    el("step-count").textContent=match.length+" / "+rows.length+" 步";
    el("step-clear").hidden=!filter&&!term;
    el("step-none").hidden=!!match.length;
    const timeline=el("timeline");
    const origin=timeline.scrollTop;
    const focused=document.activeElement;
    const previous=focused?.dataset?.resultStep;
    const links=match.map(row=>{
      const caption=row.number+" · "+row.label;
      const item=node(row.saved?"button":"div");
      const status=node("span",outcomes[row.state]);
      item.dataset.state=row.state;
      item.title=[row.full,row.error,row.saved?"定位到下方成果":""].filter(Boolean).join(" · ");
      item.append(status,node("span",caption));
      if(row.saved) {
        item.type="button";item.dataset.resultStep=row.id;
        item.setAttribute("aria-label",outcomes[row.state]+" · "+caption+" · 定位成果");
        item.addEventListener("click",()=>navigate(row));
      }
      return item;
    });
    timeline.replaceChildren(...links);
    timeline.scrollTop=origin;
    if(previous)links.find(item=>item.dataset.resultStep===previous)?.focus({preventScroll:true});
  }
  function reset() {
    identity=null;signature=null;rows=[];
    el("step-query").value=el("step-filter").value="";
    el("timeline").replaceChildren();
    el("timeline").scrollTop=0;
  }
  function draw(run,busy,waitFor) {
    const key=run.task_id+"/"+run.id;
    if(key!==identity) {
      reset();identity=key;
      el("step-index").open=run.snapshot.steps.length<=8;
    }
    rows=describe(run,busy);
    const lines=[];
    // Explain multi-image progress in the same order as the actual plan.
    for (const kind of new Set(rows.map(r=>r.kind))) {
      const stage=stages[kind];
      if (!stage)continue;
      const group=rows.filter(r=>r.kind===kind&&r.state!=="skipped");
      if(group.length>1){
        const saved=group.filter(r=>r.saved).length;
        const affected=group.filter(r=>r.saved&&r.state==="invalid").length;
        lines.push(stage+" "+saved+"/"+group.length+" 景"+(affected?"（"+affected+" 景需检查）":""));
      }
    }
    el("stage-totals").hidden=!lines.length||run.status==="succeeded"&&rows.every(r=>r.state==="finished"||r.state==="skipped");
    el("stage-totals").textContent=lines.length?"已保存 · "+lines.join("　"):"";
    const next=el("boundary"), message=boundary(run,rows,busy,waitFor);
    if(next.textContent!==message)next.textContent=message;
    next.hidden=!message;
    next.dataset.pending=busy&&!!run.request?"yes":"no";
    const stamp=JSON.stringify(rows);
    if(stamp===signature)return;
    el("step-index").hidden=!rows.length;
    el("step-tools").hidden=rows.length<=8;
    const issues=rows.filter(r=>["failed","invalid"].includes(r.state)).length;
    el("step-summary").textContent="处理步骤（"+rows.length+"）"+(issues?" · "+issues+" 步需检查":"")+
      (rows.some(r=>r.saved)?" · 点已保存的步骤查看成果":"");
    update();
    signature=stamp;
  }
  function filter() {
    el("timeline").scrollTop=0;
    update();
  }
  el("step-query").addEventListener("input",filter);
  el("step-filter").addEventListener("change",filter);
  el("step-clear").addEventListener("click",()=>{
    el("step-query").value=el("step-filter").value="";
    filter();el("step-query").focus();
  });
  window.productionProgress={draw,reset,issue};
})();
