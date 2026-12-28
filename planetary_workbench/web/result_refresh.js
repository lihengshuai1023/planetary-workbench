"use strict";
(() => {
  const {open,button,field}=window.derivedTools;
  const num=n=>n.toLocaleString("zh-CN");
  function rect(g,w){
    const [x,y,a,b]=w;
    const [l,,,t]=g.extent,r=g.resolution_m;
    return [l+x*r,t-y*r,a*r,b*r];
  }
  function impact(snap,root){
    const m=snap.refresh;
    if(!m)return;
    const g=snap.grids.output;
    const [left,bottom,right,top]=g.extent;
    const w=right-left,h=top-bottom;
    const panel=node("div",undefined,"dt-impact");
    function graphic(tag,attrs){
      const v=document.createElementNS("http://www.w3.org/2000/svg",tag);
      for(const [k,val] of Object.entries(attrs))v.setAttribute(k,String(val));
      return v;
    }
    const svg=graphic("svg",{viewBox:`0 0 ${w} ${h}`,role:"img","aria-label":"上游改动、影响边界与计算分块"});
    const line=Math.max(w,h)/130;
    const shape=g.mask.coordinates.flat().map(ring=>"M"+ring.map(p=>[p[0]-left,top-p[1]].join(",")).join("L")+"Z");
    svg.append(graphic("rect",{width:w,height:h,fill:"var(--tone)"}),
       graphic("path",{d:shape.join(" "),"fill-rule":"evenodd",fill:"#819bb4","fill-opacity":.21,
                        stroke:"#74899f","stroke-width":line*.6}));
    for(const [grid,box,color,alpha] of [
      [g,m.tiled,"#65778d",.07],[g,m.affected,"#dc9224",.13],[snap.grids.dem||g,m.window,"#1682fe",.32]]){
      const [x,y,width,height]=rect(grid,box);
      svg.append(graphic("rect",{x:x-left,y:top-y,width,height,fill:color,stroke:color,
                                 "stroke-width":line,"fill-opacity":alpha}));
    }
    const text=node("div");
    const count=`${num(m.recompute)} / ${num(m.blocks)} 块${m.steps>1?" × "+num(m.steps)+" 景":""}`;
    text.append(node("strong",(m.full_replay?"整幅更新":"局部更新")+" · "+count));
    const span=q=>`${num(q[2])} × ${num(q[3])} 格`;
    if(m.reasons?.length)text.append(node("p",m.reasons.join("。")+"。","dt-reason"));
    text.append(node("p",`按旧版估算约 ${num(Math.ceil(m.estimated_seconds))} 秒，另需核验输入`));
    const basis=m.measured?(m.measured.window?"整幅对照后的变化范围":"地形和标记均相同，复查重匹配区"):"上游改动";
    text.append(node("p",`蓝框 · ${basis} ${span(m.window)}`),
        node("p",`橙框 · ${m.full_replay?"本次更新":"预计影响"} ${span(m.affected)}`));
    if(m.tiled.some((n,i)=>n!==m.affected[i]))text.append(node("p",`灰框 · 分块运算范围 ${span(m.tiled)}`));
    text.append(node("small",`按 ${g.resolution_m} 米/像元另存新版，原版保留。`,"muted"));
    panel.append(svg,text);root.append(panel);
    const detail=node("details");
    detail.append(node("summary","计算范围、参数和核验说明"),...snap.warnings.map(t=>node("p",t)));
    root.append(node("p","新版需重新检验。已用过的最终检查点不能再用于独立验收。","prod-note"),detail);
  }
  const labels={pending:"待更新",waiting:"缺上游",blocked:"需核对",unaffected:"不受影响",done:"已更新",
    queued:"已入队",running:"执行中",retry:"未完成"};
  const short=id=>id.slice(0,8);
  const stage=r=>r.mode==="final_ortho"?"正射":"DOM";
  function scopeText(row){
    const v=row.scope;
    if(!v)return row.scope_reason||"";
    const [x,y,w,h]=v.affected;
    const reason=v.reasons.length?" · "+v.reasons.join("。"):"";
    return (v.estimated?"预估":"记录")+" · "+(v.full?"整幅":"局部")+
      ` · ${num(v.recompute)} / ${num(v.blocks)} 块 · 从列 ${num(x)}、行 ${num(y)} 起，${num(w)} × ${num(h)} 格`+reason;
  }
  function overview(run,root,data,select){
    const v=data.overview,top=node("section"),list=node("div"),filters=node("div",undefined,"prod-line");
    top.id="dt-overview";root.append(top);
    const counts=Object.entries(labels).filter(([key])=>v.counts[key]).map(([key,name])=>name+" "+v.counts[key]);
    top.append(node("strong","地形 "+short(v.terrain.id)+" · 任务版本 "+v.terrain.revision+" · "+(counts.join(" / ")||"暂无关联")),
      node("p","当前任务版本 "+v.revision+"。按上游记录与相机组核对来源。检查方案时再核定输入、算法和范围。每次单独确认，旧版可回看。","prod-note"));
    if(v.target_version!=null){
      const saved=window.targetsUI?.saved()?.version;
      if(saved!=null&&saved!==v.target_version)
        top.append(node("p",`当前目标为第 ${saved} 版。关联更新将沿用原地形的第 ${v.target_version} 版目标。`,"warning"));
    }
    if(!v.current)top.append(node("p","当前研究区已变，暂不能沿用原范围更新。","warning"));
    for(const reason of [...v.issues,...v.missing])top.append(node("p",reason,"warning"));
    if(!v.rows.length)return;
    function choose(label,values){
      const menu=node("select");menu.setAttribute("aria-label",label);
      menu.style.width="auto";
      for(const [id,title] of [["",label],...values])menu.add(new Option(title,id));
      menu.oninput=e=>e.stopPropagation();
      menu.onchange=e=>{e.stopPropagation();draw();};
      filters.append(menu);return menu;
    }
    const state=choose("全部状态",Object.entries(labels).filter(([k])=>v.counts[k]));
    const kind=choose("两类成果",[["final_ortho","正射"],["dom_fusion","DOM"]]);
    const versions=[...new Set(v.rows.map(r=>String(r.revision)))];
    const rev=choose("全部任务版本",versions.map(k=>[k,"任务版本 "+k]));
    rev.hidden=versions.length<2;
    const cameras=[...new Set(v.rows.flatMap(r=>r.cameras))];
    const camera=choose("全部相机组",cameras.map(k=>[k,"相机 "+short(k)]));
    camera.hidden=cameras.length<2;
    const valid=()=>top.isConnected&&$("dt-dialog").open&&current?.id===run.task_id&&current.revision===v.revision;
    const again=button("重新核对清单",async()=>{
      if(!valid())return fail(Error("任务版本已变化，请重新打开关联清单。"));
      again.disabled=true;
      try{await show(run,null,again,valid);}
      catch(e){if(valid())$("dt-message").textContent=e.message;}
      finally{again.disabled=false;}
    });
    again.title="重新核查上游和队列状态，重新选择要更新的原版。";
    filters.append(again);
    async function visit(ref,prior){
      if(!valid())return fail(Error("任务版本已变化，请重新打开关联清单。"));
      window.derivedTools.close();
      const target=await window.productionUI.showRun(ref.id);
      if(!target||current?.id!==run.task_id)return;
      if(target.id!==ref.id||target.task_id!==run.task_id||target.hash!==ref.hash||target.revision!==ref.revision)
        return fail(Error("关联版本已变化，请从当前成果重新核对。"));
      if(prior){
        if(target.status!=="succeeded"||Object.keys(target.invalid_steps||{}).length||current.revision!==v.revision)
          return fail(Error("此上游的版本或文件已变化，请重新核对。"));
        await show(target,prior);
      }
    }
    function draw(){
      const rows=v.rows.filter(r=>(!state.value||r.state===state.value)&&(!kind.value||r.mode===kind.value)&&
        (!rev.value||String(r.revision)===rev.value)&&(!camera.value||r.cameras.includes(camera.value)));
      list.replaceChildren();
      if(!rows.length)list.append(node("p","没有符合条件的关联版本。","muted"));
      for(const r of rows){
        const box=node("div",undefined,"rv-evidence"),actions=node("div",undefined,"prod-line");
        const cameras=r.cameras.map(short).join(" / ")||"待核对";
        box.append(node("strong",labels[r.state]+" · "+stage(r)+" "+short(r.id)+" · 任务版本 "+r.revision),
          node("p",r.title+" · 相机 "+cameras+" · 原上游 "+r.parents.map(short).join("、"),"muted"));
        if(r.reason)box.append(node("p",r.reason,r.state==="blocked"?"warning":"prod-note"));
        if(r.generations>1)box.append(node("p","已经过 "+r.generations+" 代关联更新，以下为最后一次的范围。","muted"));
        if(r.invalid)box.append(node("p","曾更新至 "+short(r.invalid.id)+"，现有记录或文件已变化，需复核。","warning"));
        if(r.basis_changed)box.append(node("p","发现相同编号的更新记录，但依据已变，未将该记录计作本版更新。","warning"));
        if(r.missing?.length)box.append(node("p","还缺原正射组 "+r.missing.map(short).join("、"),"prod-note"));
        if(scopeText(r))box.append(node("p",scopeText(r),"prod-note"));
        if(r.result){
          const label=r.state==="retry"?"查看续跑记录":"查看新版";
          actions.append(button(label+" "+short(r.result.id),()=>visit(r.result).catch(fail)));
        }
        if(r.order)actions.append(button("查看队列 "+short(r.order.id),()=>{
          if(!valid())return;
          window.derivedTools.close();window.computeUI.showOrder(r.order.id,null).catch(fail);
        }));
        if(r.state==="pending"){
          actions.append(button("核对更新"+stage(r),()=>{
            if(!valid())return fail(Error("任务版本已变化，请重新打开关联清单。"));
            if(r.anchor.id===run.id)select(r.id);
            else visit(r.anchor,r.id).catch(fail);
          }));
        }
        if(r.state==="waiting"){
          for(const key of r.missing){
            const parent=v.rows.find(m=>m.id===key);
            if(parent?.state==="pending")actions.append(button("先核对正射 "+short(key),()=>{
              if(parent.anchor.id===run.id)select(key);
              else visit(parent.anchor,key).catch(fail);
            }));
          }
        }
        actions.append(button("回看原版",()=>visit(r).catch(fail)));
        box.append(actions);list.append(box);
      }
    }
    list.style.maxHeight="min(35vh,300px)";list.style.overflow="auto";
    top.append(filters,list);draw();
  }
  function build(run,root,data,ortho,prior){
    const items=data.items;
    const select=id=>{
      if(!items.some(o=>o.id===id))return;
      pick.value=id;window.derivedTools.reset();pick.focus();pick.scrollIntoView({block:"center"});
    };
    overview(run,root,data,select);
    if(!items.length)return {ids:()=>[],opened(){
      $("dt-check").hidden=true;
      $("dt-message").textContent="请先核对清单或进入相应上游。未启动任何更新。";
    }};
    const intro=node("p",ortho?"更新已使用旧地形的正射。同版相机的地形更新可传递到正射。仅更改补缺时，纯立体地形不受影响。":
      "更新已使用旧正射的 DOM。依原版本保留影像顺序、融合参数和手工规则。","prod-note");
    root.append(intro);
    const choices=items.map(o=>[o.id,`${labels[o.state]} · ${o.title} · ${short(o.id)} · ${new Date(o.time).toLocaleString("zh-CN")}`]);
    const initial=prior||items.find(o=>o.state==="pending")?.id||"";
    if(!initial)choices.unshift(["","已有关联记录。需另行对照时再选原版"]);
    const pick=field(root,"prior","选择要更新的版本",choices,initial);
    const selected=()=>items.find(i=>i.id===pick.value);
    const detail=node("p",undefined,"muted");
    root.append(detail);
    const policies=[["auto","按影响范围，必要时整幅更新"],["whole","整幅重算并逐块对比"]];
    if(!ortho)policies.splice(1,0,["retain","沿用原版匀光和噪声尺度，重新核对配准"]);
    const policy=field(root,"policy","更新范围",policies,"auto");
    const ids=()=>!selected()?[]:ortho?selected().options.image_ids:selected().options.ortho_ids;
    const list=node("details");
    const names=node("p",undefined,"muted");
    list.append(node("summary","涉及影像与设置"),names);root.append(list);
    return {ids,changed(){
        if(!selected()){
          detail.textContent="已有更新或续跑记录，可直接从清单查看。";names.textContent="";
          $("dt-message").textContent="未默认重复更新。需另行对照时请手动选择原版。";return;
        }
        const o=selected().options;
        const q=ortho?`地形正射 ${o.resolution_m} 米/像元 · ${o.trace_m?"通视检查 "+o.trace_m+" 米":"未启用通视检查"}${o.sun_m?" · 太阳方向 "+o.sun_m+" 米":""}`:
          `${o.blend==="best"?"单景择优":"多尺度融合"} · ${o.balance?"匀光":"不匀光"} · ${o.rules.length} 条接缝规则`;
        const updates=selected().updates;
        const origin=updates?`已匹配 ${updates.length} 组同版正射`:`上游 ${selected().parent.slice(0,8)} → ${run.id.slice(0,8)}`;
        detail.textContent=(selected().state==="pending"?"":"已有更新记录。若需重新对照请另行确认。")+`${origin} · ${ids().length} 景 · ${q}`;
        names.textContent=(updates?updates.map(([a,b])=>a.slice(0,8)+" → "+b.slice(0,8)).join("、")+"。":"")+
          (selected().products||ids().map(id=>ortho?run.snapshot.images.find(i=>i.id===id)?.product_id||id:
          run.snapshot.images[run.snapshot.steps.find(j=>j.id===id)?.index]?.product_id||id)).join("、");
      },read(){
        const {options,id,hash}=selected();
        return {...options,refresh:{id,hash,policy:policy.value}};
      }};
  }
  async function show(run,prior,button,valid){
    const revision=current?.revision;
    const data=await api(`tasks/${run.task_id}/production/${run.id}/view/downstream`,"POST",{hash:run.hash,overview:true});
    if((button&&!button.isConnected)||(valid&&!valid())||current?.id!==run.task_id||
       $("results-panel").hidden||($("prod-runs").value&&$("prod-runs").value!==run.id))return;
    const v=data.overview,ortho=run.snapshot.options.mode==="terrain_fusion";
    if(revision!==current.revision||v?.revision!==revision||v.source?.id!==run.id||v.source.hash!==run.hash||
      v.source.revision!==run.revision||data.mode!==(ortho?"final_ortho":"dom_fusion")||
      prior&&!data.items.some(o=>o.id===prior&&o.state==="pending"))
      throw Error("任务或关联记录已变化，请重新核对清单。");
    open(run,"关联正射与 DOM · 更新清单","开始更新",(r,root)=>build(r,root,data,ortho,prior));
  }
  function actions(run,busy){
    const s=run.snapshot,ortho=s.options.mode==="terrain_fusion"&&(s.rework||s.rematch);
    if(!ortho&&!(s.options.mode==="final_ortho"&&s.refresh))return;
    if(busy||run.status!=="succeeded"||Object.keys(run.invalid_steps).length)return;
    const root=$("tf-actions");
    const title=ortho?"更新关联正射 · 查看 DOM 影响":"更新关联 DOM · 查看正射组";
    const note=node("div","","muted");
    const btn=button(title,async()=>{
      btn.disabled=true;
      note.textContent="正在查找关联版本…";
      try{
        await show(run,null,btn);
        note.textContent="";
      }catch(e){if(btn.isConnected)note.textContent=e.message;}
      finally{btn.disabled=false;}
    },"dt-refresh");
    root.prepend(btn,note);root.hidden=false;
  }
  function report(run,step,root){
    const info=step.result.refresh;
    if(!info)return;
    const prior=run.snapshot.refresh.source.id;
    const box=node("div",undefined,"rv-evidence");
    box.append(node("strong",`${info.full_replay?"整幅":"局部"}更新 · 已核验 ${num(info.verified)} / ${num(info.blocks)} 块`),
      node("p",`主图重算 ${num(info.recomputed)} 块 · 全部图层原值相同 ${num(info.unchanged_tiles)} 块。主图新增 ${num(info.gained)} 格，失去 ${num(info.lost)} 格，值有变 ${num(info.changed)} 格。`));
    if(info.retained_transfer)box.append(node("p","沿用原版匀光、显示与噪声参数，配准已复核。"));
    if(info.reasons.length)box.append(node("p",info.reasons.join("。"),"prod-gap"));
    box.append(button("与更新前对比",()=>window.resultView.show(run,step.id+"/product",false,prior)),
      button("回到旧版 "+prior.slice(0,8),()=>window.productionUI.showRun(prior).catch(fail)));
    root.append(box);
  }
  window.resultRefresh={actions,report,impact};
})();
