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
    text.append(node("strong",m.full_replay?"整幅更新":`计划重算 ${num(m.recompute)} / ${num(m.blocks)} 块${m.steps>1?" × "+num(m.steps)+" 景":""}`));
    const span=q=>`${num(q[2])} × ${num(q[3])} 格`;
    text.append(node("p",`主步骤约 ${num(Math.ceil(m.estimated_seconds))} 秒，另需核验输入`));
    text.append(node("p",`蓝框 · 上游改动 ${span(m.window)}`),
        node("p",`橙框 · 预计影响 ${span(m.affected)}`),
        node("p",`灰框 · 分块运算范围 ${span(m.tiled)}`),
        node("small",`新版本，按 ${g.resolution_m} 米/像元输出。范围含必要邻域。`,"muted"));
    panel.append(svg,text);root.prepend(panel);
  }
  function build(run,root,items,ortho){
    const intro=node("p",ortho?"更新已使用旧地形的正射。同版相机的地形更新可传递到正射。仅更改补缺时，纯立体地形不受影响。":
      "更新已使用旧正射的 DOM。依原版本保留影像顺序、融合参数和手工规则。","prod-note");
    root.append(intro);
    const choices=items.map(o=>[o.id,`${o.title} · ${o.id.slice(0,8)} · ${new Date(o.time).toLocaleString("zh-CN")}`]);
    const pick=field(root,"prior","选择要更新的版本",choices,items[0].id);
    const selected=()=>items.find(i=>i.id===pick.value);
    const detail=node("p",undefined,"muted");
    root.append(detail);
    const policies=[["auto","按影响范围，必要时整幅更新"],["whole","整幅重算并逐块对比"]];
    if(!ortho)policies.splice(1,0,["retain","沿用原版匀光和噪声尺度，重新核对配准"]);
    const policy=field(root,"policy","更新范围",policies,"auto");
    const ids=()=>ortho?selected().options.image_ids:selected().options.ortho_ids;
    const list=node("details");
    const names=node("p",undefined,"muted");
    list.append(node("summary","涉及影像与设置"),names);root.append(list);
    return {ids,changed(){
        const o=selected().options;
        const q=ortho?`地形正射 ${o.resolution_m} 米/像元 · ${o.trace_m?"通视检查 "+o.trace_m+" 米":"未启用通视检查"}${o.sun_m?" · 太阳方向 "+o.sun_m+" 米":""}`:
          `${o.blend==="best"?"单景择优":"多尺度融合"} · ${o.balance?"匀光":"不匀光"} · ${o.rules.length} 条接缝规则`;
        detail.textContent=`上游 ${selected().parent.slice(0,8)} → ${run.id.slice(0,8)} · ${ids().length} 景 · ${q}`;
        names.textContent=ids().map(id=>ortho?run.snapshot.images.find(i=>i.id===id)?.product_id||id:
          run.snapshot.images[run.snapshot.steps.find(j=>j.id===id)?.index]?.product_id||id).join("、");
      },read(){
        const {options,id,hash}=selected();
        return {...options,refresh:{id,hash,policy:policy.value}};
      }};
  }
  function actions(run,busy){
    const s=run.snapshot,ortho=s.options.mode==="terrain_fusion"&&(s.rework||s.rematch);
    if(!ortho&&!(s.options.mode==="final_ortho"&&s.refresh))return;
    if(busy||run.status!=="succeeded"||Object.keys(run.invalid_steps).length)return;
    const root=$("tf-actions");
    const title=ortho?"更新关联正射":"更新关联 DOM";
    const note=node("span","","muted");
    const btn=button(title,async()=>{
      btn.disabled=true;
      note.textContent="正在查找关联版本…";
      try{
        const d=await api(`tasks/${run.task_id}/production/${run.id}/view/downstream`,"POST",{hash:run.hash});
        if(!btn.isConnected||current?.id!==run.task_id)return;
        note.textContent="";
        if(!d.items.length){
          note.textContent=ortho?"旧地形尚无匹配的正射。请在融合结果下点击「用此地形重新正射」。":
                                  "旧正射没有匹配的融合记录。请使用「DOM 择优与融合」。";
          return;
        }
        open(run,title,"开始更新",(r,root)=>build(r,root,d.items,ortho));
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
