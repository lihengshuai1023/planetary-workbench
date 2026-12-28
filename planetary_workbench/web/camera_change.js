/* Opening this comparison never starts a camera survey or a production job. */
"use strict";
(() => {
  const {button}=window.derivedTools;
  const short=id=>id.slice(0,8), number=(n,d=2)=>Number.isFinite(n)?n.toLocaleString("zh-CN",{maximumFractionDigits:d}):"—";
  const modes={terrain_fusion:"地形融合",height_check:"高程检验",final_ortho:"重正射",dom_fusion:"DOM 融合"};
  const changes={pointing:"指向表",translation:"平移改正",shape:"形状面"};
  const dialog=node("dialog");dialog.id="cam-change-dialog";dialog.setAttribute("aria-labelledby","cam-change-title");
  const head=node("div",undefined,"prod-line"),title=node("h3","更换相机 · 预演重算");
  title.id="cam-change-title";
  const dismiss=button("关闭",close,"cam-change-close");
  head.append(title,dismiss);
  const body=node("div",undefined,"cam-change-body"),foot=node("div",undefined,"prod-line");
  const note=node("p",undefined,"prod-note");note.setAttribute("role","status");
  const use=button("载入新方案",apply,"cam-change-apply");use.className="primary";
  foot.append(note,use);dialog.append(head,body,foot);document.body.append(dialog);
  let session;
  function live(s){
    if(s!==session||!dialog.open)return false;
    if(current?.id===s.task&&current.revision===s.revision)return true;
    s.plan=null;use.disabled=true;
    if(s.select)s.select.disabled=true;
    status("任务或版本已切换，请关闭后从当前运行重新打开。",true);
    return false;
  }
  const history=s=>`tasks/${s.task}/production/${s.run.id}/camera-change`;
  function close(){
    session=null;
    if(dialog.open)dialog.close();
  }
  dialog.oncancel=()=>{session=null;};
  function status(text,error=false){
    note.classList.toggle("error",error);note.textContent=text;
  }
  function matches(s,p){
    const r=s.request;
    return p.reference?.source===r.source&&p.reference.hash===r.hash&&p.reference.proof&&
      p.impact?.revision===r.revision&&Object.keys(r.binding).every(k=>p.impact.binding?.[k]===r.binding[k]);
  }
  function table(labels,rows){
    const wrap=node("div",undefined,"table-wrap"),t=node("table");
    const head=t.createTHead(),tr=head.insertRow();
    for(const label of labels)tr.append(node("th",label));
    const body=t.createTBody();
    for(const row of rows){
      const r=body.insertRow();
      for(const value of row)r.insertCell().textContent=value;
    }
    wrap.append(t);return wrap;
  }
  function derived(d){
    const section=node("details");
    section.id="cam-change-branches";
    section.append(node("summary",`下游版本 ${d.runs.length} 份 · ${Object.entries(d.counts).map(([k,n])=>(modes[k]||k)+" "+n).join(" / ")||"无后续运行"}`));
    if(d.runs.length)section.append(node("p","以下是按原批次派生的历史记录。改用新版时需另算所需产品，所有原记录保持原样。检验点若用于选参，需另留独立检验数据。","muted"),
      table(["版本","处理","直接上游","保存时间"],d.runs.map(r=>[short(r.id),modes[r.mode]||r.title,short(r.parent),new Date(r.created).toLocaleString("zh-CN",{hour12:false})])));
    return section;
  }
  function describe(s,p){
    const m=p.impact,o=p.options,n=m.cameras.filter(c=>c.changed).length,a=m.pairs.filter(t=>t.changed).length;
    const box=s.info;
    box.replaceChildren(node("h4",`${short(m.previous.id)} → ${short(m.binding.id)} · ${n} / ${m.cameras.length} 景的相机或形状面发生变化`));
    const why=m.pairs.length?`${a} 对有直接变化。按新版本重做 ${m.pairs.length} 对的相机检查、裁窗、立体匹配和 DEM，备用对仍按启用条件执行。`:
      "按新版本重新检查全部相机并计算所选产品。";
    box.append(node("p",why+"同一批使用同版相机，原断点、匹配结果和检验结论不会带入。"));
    if(s.data.descendants.runs.some(r=>r.status==="succeeded"&&r.mode!=="height_check"))
      box.append(node("p","要按原设置重建后续成果，请检查新方案后加入计算队列，在“设置接续生产”中载入兼容版本的参数。","muted"));
    const budget=p.budget?.estimated_bytes;
    if(budget)box.append(node("p",`原运行预计占用 ${number(budget/1024**3)} GiB。新方案需另留空间，请在检查方案时核对实际预算。`,"muted"));
    if(p.review)box.append(node("p",`原像对和复核设置将带入草稿。请在「平差后智能选片」重新验证覆盖、交会角及遮挡后应用，原复核不再适用。`,"notice"));
    if(p.manual_window)box.append(node("p","原手工匹配窗口已解除，请在新方案中复核自动裁窗。","warning"));
    if(p.source_revision!==s.revision||o.target_version!==(window.targetsUI?.saved()?.version??undefined))
      box.append(node("p","任务版本或生产与验收指标已变。按当前保存的目标检查，原匹配参数请重新核对。","warning"));
    if(m.pairs.length){
      const rows=m.pairs.map(t=>[t.number,t.left+" ＋ "+t.right,
        t.backup==null?"主对":`第 ${t.backup+1} 对的备用，门槛 ${number(t.threshold)}%`,
        t.changed?"相机或形状面变动":"整批按新版重算"]);
      box.append(table(["原顺序","影像","分组","重算原因"],rows));
    }
    const detail=node("details");
    detail.append(node("summary","逐景改正对照"),node("p","平移差为两版相机月固平移向量之差的长度。仅改姿态时平移按零计。此值不能代表地面误差。","muted"),
      table(["影像","新版方式","检测到的变化","平移差 / 米"],m.cameras.map(c=>[c.name,c.method==="asp_translation"?"外部平移":"内嵌姿态",
      c.reasons.map(r=>changes[r]).join("、")||"所查字段一致",number(c.delta_m,4)])));
    box.append(detail);
    status("仅替换影像处理草稿。请核对后手动运行。");
    use.disabled=false;
  }
  async function preview(s){
    if(!live(s)||s.applying)return;
    const token=++s.seq;
    s.plan=null;use.disabled=true;s.info.replaceChildren();
    if(!s.select.value)return status("请选择另一版相机。");
    const c=s.data.candidates[Number(s.select.value)];
    const {source,hash}=s.data;
    s.request={source,hash,revision:s.revision,binding:c.binding,origin:s.run.hash};
    status("正在核对原片、相机版本与求解组…");
    try{
      const plan=await api(history(s),"POST",s.request);
      if(!live(s)||s.seq!==token)return;
      if(!matches(s,plan))throw Error("相机版本与所选运行不符，请重新打开。");
      describe(s,plan);
      s.plan=plan;
    }catch(e){if(live(s)&&s.seq===token)status(e.message,true);}
  }
  async function apply(){
    const s=session;
    if(!s||!live(s)||!s.plan||s.applying)return;
    if(dirty||saving||selectionPending)return status("请先保存任务和本地勾选，再重新预演。",true);
    if(s.viewer&&!window.resultView.canClose())return;
    const p=s.plan,o=p.options;
    s.applying=true;use.disabled=s.select.disabled=true;
    status("正在复核任务和相机版本…");
    try{
      // Another window may have changed the task or the camera files since preview.
      const verified=await api(history(s),"POST",s.request);
      if(!live(s)||s.plan!==p)return;
      if(!matches(s,verified)||verified.reference.proof!==p.reference.proof)
        throw Error("任务、原片或相机版本发生变化，请重新预演。");
      await window.productionUI.useSolution(o.image_ids,o.pairs?"multi":o.mode,p.impact.binding,p.images,
        {...p,live:()=>live(s)&&s.plan===p});
      if(!live(s)||s.plan!==p)return;
      close();
      if(s.viewer)window.resultView.close();
      const action=$(p.review?"prod-pair-review":"prod-plan");
      action?.scrollIntoView({block:"nearest"});action?.focus({preventScroll:true});
    }catch(e){
      if(live(s)){
        s.plan=null;s.select.value="";s.info.replaceChildren();
        status(e.message,true);
      }
    }finally{if(live(s)){use.disabled=!s.plan;s.select.disabled=s.applying=false;}}
  }
  async function open(run,viewer=false){
    if(run.task_id!==current?.id)return;
    close();
    const s=session={run,viewer,task:current.id,revision:current.revision,seq:0};
    use.disabled=true;body.replaceChildren();dialog.showModal();status("正在追溯原始生产批次…");
    try{
      const data=s.data=await api(history(s),"GET");
      if(!live(s))return;
      if(data.revision!==s.revision)throw Error("任务已变，请重新打开。");
      const form=node("label","新相机版本"),select=s.select=node("select");
      select.id="cam-change-select";select.add(new Option("选择候选相机版本",""));
      const names={joint:"联合",sensor:"分传感器",components:"按连通组"};
      data.candidates.forEach(({binding:b,method,created,mode,same_network},i)=>{
        select.add(new Option(`${short(b.id)} · ${method} · ${names[mode]} · ${same_network?"同一控制网":"其他控制网"} · ${new Date(created).toLocaleString("zh-CN",{hour12:false})}`,String(i)));
      });
      form.append(select);select.onchange=()=>preview(s);
      body.append(node("p",`原运行 ${short(data.source)} · ${data.title} · 相机 ${short(data.binding.id)}`,"muted"),form);
      s.info=node("section");s.info.id="cam-change-impact";
      body.append(s.info,derived(data.descendants));
      const reasons={coverage:"原片不全",groups:"分属不同求解组",source:"来源或相机已变或无法读取"};
      const skipped=Object.entries(data.excluded||{}).map(([k,n])=>reasons[k]+" "+n+" 份");
      if(skipped.length)body.append(node("p","已排除不适用的版本 · "+skipped.join("，"),"muted"));
      const bad=data.descendants.unreadable.length;
      if(bad||data.issues.length)body.append(node("p",[bad?bad+" 份下游记录无法核实。":"",
        ...data.issues.slice(0,3),data.issues.length>3?"另有 "+(data.issues.length-3)+" 项记录异常。":""].join(" "),"warning"));
      body.scrollTop=0;
      if(!data.candidates.length){
        select.disabled=true;return status("暂无可替换的版本。请在控制网核对原片，并确保全部原片在同一求解组内。");
      }
      status("选择相机后将自动预演，要求底片一致且属于同一求解组。");
    }catch(e){if(live(s))status(e.message,true);}
  }
  function supported(run){
    const snap=run.snapshot;
    return !["running","queued","paused"].includes(run.status)&&!snap.options.trial&&!snap.additional_parents?.length&&
      !!(snap.camera_solution||snap.binding||snap.options.mode==="height_check"&&(snap.validation?.camera||run.selection_evidence));
  }
  function actions(run,busy){
    const root=$("prod-camera-change");
    root.hidden=busy||!supported(run);root.replaceChildren();
    if(!busy&&run.snapshot.additional_parents?.length){
      root.hidden=false;
      root.append(node("span","更换相机请先打开对应的原组，核对重算影响后再融合。","prod-note"));
      for(const link of [run.snapshot.upstream,...run.snapshot.additional_parents]){
        root.append(button("原组 "+short(link.id),()=>window.productionUI.showRun(link.id).catch(fail)));
      }
      return;
    }
    if(root.hidden)return;
    root.append(button("更换相机 · 预演重算",()=>open(run),"cam-change-open"));
    const change=run.snapshot.camera_change;
    if(change)root.append(node("span",`源运行 ${short(change.source)} · 相机 ${short(change.previous.id)} → ${short(change.binding.id)} · 旧版保留`,"prod-note"));
  }
  window.cameraChange={open,actions,close,supported};
})();
