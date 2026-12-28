"use strict";
(() => {
  function button(title,fn,key){
    const b=node("button",title);b.type="button";b.onclick=fn;
    if(key)b.id="rv-"+key;
    return b;
  }
  // Keep local experiments separate from the user's production/trial form.
  // Only the registry key, signed definition and editable values leave here.
  function methodInputs(s,form,matcher,radius,alive,reset){
    const title=node("span"),label=node("label"),spacing=node("input");
    label.append(title,radius);
    const map=node("label","预投影格距 / 米每像元");
    Object.assign(spacing,{id:"rv-match-spacing",type:"number",min:.1,max:1000,step:.0001,
      value:s.run.snapshot.rematch?.projection?.grid.resolution_m??1,required:true});
    map.append(spacing,node("small","使用任务已绑定的参考 DEM，不改变融合和补缺设置。预演时核对外扩后的格网。"));
    const custom=node("fieldset"),choice=node("select"),lr=node("input"),params=node("div"),hint=node("p",undefined,"muted");
    const select=node("label","命令库中的密集匹配程序"),threshold=node("label","往返差上限 / 像元");
    Object.assign(choice,{id:"rv-match-custom",required:true});
    Object.assign(lr,{id:"rv-match-lr",type:"number",min:.0001,max:20,step:"any",value:1,required:true});
    const reload=button("刷新程序",()=>{reset();load(capture());},"match-refresh");
    select.append(choice);threshold.append(lr);
    custom.append(select,reload,hint,params,threshold,node("small","交换左右片运行两次。每片最多 2500 万像元。"));
    form.append(label,map,custom);
    let registry=[],listed=false,serial=0;
    const currentDef=()=>registry.find(v=>v.name===choice.value);
    function fields(saved){
      params.replaceChildren();
      const d=currentDef();
      choice.setCustomValidity(d?.reason||"");
      if(!d){
        hint.textContent=saved?"原程序已修改或移除，请重新选择。":registry.length?
          "仅选择已核验的本地程序。":"请在命令库登记用于立体密集匹配的程序，再刷新。";
        return;
      }
      hint.textContent=d.reason||d.program;
      window.trialsUI.matcherFields(params,d,saved);
    }
    function capture(){
      const d=currentDef();
      if(!d||d.reason)return null;
      const entries=Array.from(params.querySelectorAll("[data-key]"),i=>[i.dataset.key,i.value]);
      return {name:d.name,spec_id:d.spec_id,params:Object.fromEntries(entries),lr_px:lr.valueAsNumber};
    }
    async function load(saved){
      const token=++serial;
      registry=[];listed=true;params.replaceChildren();
      choice.replaceChildren(new Option("正在读取…",""));choice.disabled=true;hint.textContent="";
      try{
        const list=await api("tasks/"+s.task+"/commands/dense-matchers");
        if(token!==serial||!alive())return;
        registry=list;
        choice.replaceChildren(new Option("选择已登记程序",""),...list.map(d=>new Option(d.title,d.name)));
        if(saved&&list.some(d=>d.name===saved.name&&d.spec_id===saved.spec_id))choice.value=saved.name;
        choice.disabled=false;
        fields(saved);
      }catch(e){
        if(token!==serial||!alive())return;
        choice.replaceChildren(new Option("读取失败，请刷新",""));
        hint.textContent=e.message;
      }
    }
    choice.onchange=()=>fields();
    function update(saved){
      const projected=!matcher.disabled&&matcher.value.startsWith("map_");
      title.textContent=projected?"预投影四周外扩 / 像元":"原像裁窗外扩 / 像元";
      spacing.disabled=map.hidden=!projected;
      custom.disabled=custom.hidden=matcher.disabled||matcher.value!=="custom";
      if(saved?.map_spacing_m!=null)spacing.value=saved.map_spacing_m;
      if(saved?.custom_match)lr.value=saved.custom_match.lr_px;
      if(!custom.hidden&&(!listed||saved?.custom_match))load(saved?.custom_match);
    }
    matcher.onchange=()=>update();
    return {update,read(){
      if(!map.hidden)return {map_spacing_m:spacing.valueAsNumber};
      if(!custom.hidden){
        const custom_match=capture();
        if(!custom_match)throw new Error("请等待命令库读取完毕，选择并核对已登记的密集匹配程序。");
        return {custom_match};
      }
      return {};
    }};
  }
  const editName=op=>({clear:"撤去补缺",lola:"LOLA 补缺",interpolate:"内洞插值 "+op.diameter_m+" m",
    accept:"采纳冲突",revoke:"撤回采纳"})[op.action]+(op.sensor==="nac"?" · NAC":op.sensor==="shadowcam"?" · ShadowCam":"");
  const editReason={2:"已有新立体量测",3:"新增冲突或风险",4:"本格量测或融合依据变化",
    5:"邻域依据变化",6:"孔洞边界或插值变化",7:"候选已改变",8:"参考高程不符"};
  function editReview(box,run,summary){
    const rows=run.snapshot.rematch.source.edits?.records;
    if(!rows||!summary)return;
    const section=node("details");
    section.open=!!summary.pending;
    section.append(node("summary","原修改复核 · 沿用 "+summary.kept+" 格，待复核 "+summary.pending+" 格"),
      node("p","按实际改值核对，重叠格以最后一次修改为准。待核格保留新立体量测，无实测时留空。"+
        "点原因定位首格，展开地图上的修改序号与复核图可查看其余位置。","muted"));
    for(const [i,row] of summary.rows.entries()){
      const op=rows[i];
      const entry=node("div",undefined,"rv-pair-entry");
      entry.append(node("strong","修改 "+(i+1)+" · "+editName(op)),
        node("p",row.kept||row.pending?"沿用 "+row.kept+" 格 · 待核 "+row.pending+" 格":"未实际改值或已被后续操作替代"));
      if(op.reason)entry.append(node("p","原依据 · "+op.reason,"muted"));
      for(const issue of row.issues){
        const [col,line]=issue.first;
        const title=editReason[issue.code]+" · "+issue.count+" 格";
        const locate=button(title,async()=>{
          if(!locate.isConnected||current?.id!==run.task_id||!window.resultView.canClose())return;
          locate.disabled=true;
          try{
            const book=await api("tasks/"+run.task_id+"/production/"+run.id+"/view/layers","POST",{});
            if(!locate.isConnected||current?.id!==run.task_id)return;
            if(book.run!==run.id||book.revision!==run.snapshot.revision||book.invalid.includes("merged"))
              throw Error("重匹配版本已失效，请重新核对成果。");
            const grid=run.snapshot.grids.output;
            const point=[grid.extent[0]+(col+.5)*grid.resolution_m,grid.extent[3]-(line+.5)*grid.resolution_m];
            await window.resultView.show(run,"merged/product",{version:book.version,window:issue.window,point,
              info:title+" · 行 "+line+"，列 "+col+"。范围为该类修改的外框，可能包含其他格。"});
          }catch(e){if(locate.isConnected)fail(e);}
          finally{locate.disabled=false;}
        });
        locate.title="首格行 "+line+"，列 "+col+" · 范围 "+issue.window[2]+" × "+issue.window[3]+" 格";
        entry.append(locate);
      }
      section.append(entry);
    }
    box.append(section);
  }
  function report(run,step,root){
    const redo=run.snapshot.rematch;
    if(redo){
      const r=step.result,d=r.rematched,summary=r.rematch_delta;
      if(d||summary){
        const box=node("div",undefined,"rv-evidence");
        box.append(node("strong",`第 ${run.snapshot.groups[redo.group].number} 对 · ${redo.name} · 重匹配 ${redo.generation} 版`));
        const delta=(title,c)=>box.append(node("p",`${title} · 新增 ${c.gained} 格，失去 ${c.lost} 格，变化共 ${c.changed} 格，其中范围外 ${c.changed_outside} 格。`));
        if(d){
          if(d.target?.source_window)box.append(node("p","已从 "+d.target.destination_pixels+" 个冲突格中反查本对参与的 "+
            d.target.supported_targets+" 格。实际替换原始量测 "+d.target.pixels+" 格，含框外 "+d.target.outside+
            " 格。替换后有值 "+d.delta.chosen_valid+" 格。"));
          else if(d.target)box.append(node("p","原风险格 "+d.target.pixels+" 个 · 原有值 "+d.target.valid+
            " 个 · 本次有值 "+d.delta.chosen_valid+" 个。只更新所选像对在风险掩膜内的量测。"));
          if(d.screened_points!=null)box.append(node("p","合并沿用量测后，本对实际保留 "+fmt(d.screened_points)+" 个落点。"));
          delta("本对筛选后",d.delta);
          box.append(node("p",`合并后直接落点支撑 ${d.direct} 格，沿用原版 ${d.delta.reused} 格。匹配版本图的数值对应重匹配代次，0 为原版。`));
        }else{
          delta("纯立体",summary.stereo);delta("最终高程",summary.product);
          editReview(box,run,r.rematch_edits);
          if(r.rematch_extent?.version===1){
            const layer=r.rematch_extent.roles.product,w=layer.window;
            const span=w?"最终高程的变化分布在 "+w[2]+" × "+w[3]+" 格的外接框内。":"最终高程逐格一致。";
            box.append(node("p","整幅复核 "+layer.inspected+" 格。"+span+
              "更新关联正射时还会计入风险、补缺标记和必要邻域。",summary.product.changed_outside?"prod-gap":"muted"));
          }
          const c=r.rematch_conflicts;
          if(c)box.append(node("p","所选冲突原有 "+c.original+" 格，仍有 "+c.remaining+" 格。标记消退后，"+
            c.with_stereo+" 格有纯立体值，"+c.without_stereo+" 格仍缺测。框内新增同类冲突 "+c.new_inside+
            " 格，框外新增 "+c.new_outside+" 格。标记消退也可能由一侧量测丢失引起。",c.new_outside?"prod-gap":"muted"));
          box.append(node("p","同位置高差用于比较版本，不代表独立精度。","muted"));
        }
        box.append(button("与父版对比",()=>window.resultView.show(run,step.id+"/product",false,redo.source.id)),
          button("回到父版",()=>window.productionUI.showRun(redo.source.id).catch(fail)));
        root.append(box);
      }else if(r.candidate)root.append(node("p","本图含外扩，仅用于重匹配候选检查。合并结果请查看融合 DEM。","prod-note"));
      else if(r.reused_from)root.append(node("p","已逐文件核对并沿用原版 · "+r.reused_from.slice(0,8),"prod-note"));
    }
    const change=step.result.rework;
    if(!change)return;
    const plan=run.snapshot.rework;
    const box=node("div",undefined,"rv-evidence");
    box.append(node("strong",`局部返工 · 第 ${plan.generation} 版 · 核验 ${change.verified}/${change.blocks} 块`));
    const previous=step.result.rematch_edits;
    if(previous?.inherited_from){
      box.append(node("p","上次重匹配时沿用 "+fmt(previous.kept)+" 格，待复核 "+fmt(previous.pending)+
        " 格。后续返工未更新这份历史统计。","muted"),
        button("回看上次重匹配的修改复核",()=>{
          if(run.task_id===current?.id)window.productionUI.showRun(previous.inherited_from).catch(fail);
        }));
    }
    box.append(node("p",`计算 ${change.recomputed} 块 · 原值完全相同 ${change.unchanged_tiles} 块。主产品新增 ${change.gained} 格，失去 ${change.lost} 格，共同有值但变化 ${change.changed} 格。`));
    if(plan.fill_preview){
      const f=plan.fill_preview;
      box.append(node("p","预演新增 "+f.gained+" 格，撤去 "+f.lost+" 格，改值 "+f.changed+
        " 格。核验通过，纯立体覆盖不变。已补缺位置中有 "+f.retagged+" 格改换了补缺方式。","muted"));
    }
    if(change.conflict_edit){
      const edit=change.conflict_edit;
      box.append(node("strong",(edit.action==="accept"?"采纳 ":"撤回 ")+(edit.sensor==="nac"?"NAC":"ShadowCam")+" · "+edit.change+" 格"),
        node("p","复核依据 · "+run.snapshot.options.rework.reason),
        node("p","仅更新最终地形和来源标记，保留原冲突与纯立体统计。使用新版地形须重新正射和检验。","muted"));
    }
    if(change.seam_edit){
      const edit=change.seam_edit,region=edit.selected;
      box.append(node("strong",(plan.vertices?"手绘区":"矩形选区")+" · "+
        (edit.action==="lock"?"锁定":"排除")+" "+edit.product));
      for(const [name,n] of [["选区内",region],["周边",edit.surrounding]])
        box.append(node("p",name+" · 新增 "+n.gained+" 格，失去 "+n.lost+" 格，显示值改变 "+n.changed+" 格，主景切换 "+n.switched+" 格。"));
      box.append(node("p","选区内该景作为主来源 "+region.primary_before+" → "+region.primary_after+" 格。"+
        (plan.support?.loss!=null?"预演预计至少失去 "+plan.support.loss+" 格，实际失去 "+region.lost+" 格。":"")+
        "主景切换和显示值变化可重叠。",region.lost?"prod-gap":"muted"));
      if(plan.support?.weights){
        const w=plan.support.weights;
        box.append(node("p","原版参与判读图合成 "+w.contributing+" 格，其中仅作辅助来源 "+w.secondary+" 格。","muted"));
      }
    }
    if(!Object.keys(change.changed_layers).length)
      box.append(node("p","没有可变化的像元。请检查原始支撑、选区或补缺限制。","prod-gap"));
    box.append(button("与父版对比",()=>window.resultView.show(run,step.id+"/product",false,plan.source.id)),
       button("回到父版 "+plan.source.id.slice(0,8),()=>window.productionUI.showRun(plan.source.id).catch(fail)));
    box.append(node("p","打开父版可从该版继续生产。旧版的下游成果和检验结论不会转到新版。","muted"));
    root.append(box);
  }
  function install(s,tools){
    const {el,valid,fmt,features,notify,sidebar}=tools;
    const snap=s.run.snapshot,opts={...snap.options};
    delete opts.refresh;delete opts.rematch;delete opts.rework;
    const dem=opts.mode==="terrain_fusion",dom=opts.mode==="dom_fusion";
    const can=()=>s.run.status==="succeeded"&&s.layer.role==="product"&&
      ((dem&&s.layer.step==="merged")||(dom&&s.layer.kind==="dom_fusion"));
    const blocks=win=>`列 ${win[0]}，行 ${win[1]}，宽 ${fmt(win[2])} × 高 ${fmt(win[3])} 格`;
    const fusion=dem&&s.run.completed.find(a=>a.id==="merged")?.result?.fusion;
    const reviewable=()=>can()&&!s.comparing&&fusion?.weighting?.enabled&&
      ["nac","shadowcam"].some(k=>fusion.weighting.counts["candidate_"+k]>0);
    const multiple=!!snap.additional_parents?.length||snap.groups?.some(g=>g.source_run);
    const camera=snap.camera_solution;
    const binding=group=>camera?.binding||snap.binding||opts.control_network||
      (group&&camera?.components?.find(c=>group.indices.every(i=>c.indices.includes(i)))?.binding);
    function location(win,position=s.point){
      return {version:s.book.version,window:win?.slice(),category:s.issues?.category,point:position?.slice()};
    }
    // Use original image IDs, never a scene's position in the current input list.
    function fromNetwork(win,group=null,position=s.point,scenes=[],caption=null){
      const cameraIds=new Set(scenes.map(a=>a.camera_id).filter(Boolean));
      if(cameraIds.size>1)return null;
      const ref=binding(group)||snap.ortho_bindings?.find(a=>cameraIds.has(a.id));
      if(!ref?.run_id||!ref?.version)return null;
      return button(caption||(group?"查本对控制网":"核对原控制网"),()=>{
        if(!valid(s)||s.starting)return;
        const images=(group?.indices||[]).map(i=>snap.images[i]);
        const key=s.layer.id,task=s.task,parent=s.run,where=location(win,position);
        const [left,,,top]=s.grid.extent,r=s.grid.resolution_m;
        const [x,y,w,h]=win||[];
        const p=win?[left+(x+w/2)*r,top-(y+h/2)*r]:position;
        const label="成果 "+parent.id.slice(0,8)+" · "+(group?"第 "+group.number+" 对 · ":"")+
          (win?blocks(win)+" · ":"")+(p?"X "+fmt(p[0],2)+" / Y "+fmt(p[1],2)+" m":"");
        const locationRequest=win&&{version:s.book.version,layer:key,window:win.slice(),
          group:group?.id??null,steps:scenes.map(a=>a.step)};
        if(!window.resultView.canClose())return;
        window.resultView.close();
        window.controlUI.showVersion({run_id:ref.run_id,version:ref.version,
          adjustment:ref.solution_sha256?{id:ref.id,sha256:ref.solution_sha256}:null,
          review:{ids:images.map(i=>i.id),label,projection:s.grid.proj,
            nearby:locationRequest?()=>api("tasks/"+task+"/production/"+parent.id+"/view/control_near","POST",locationRequest):null,
            async back(){
              if(task!==current?.id||!window.controlUI.canLeave())return;
              const run=await window.productionUI.showRun(parent.id);
              if(!run||task!==current?.id||$("results-panel").hidden)return;
              if(run.hash!==parent.hash){fail(Error("原始运行已改变，请重新选择成果。"));return;}
              await window.resultView.show(run,key,where);
            }}});
      });
    }
    s.controlLink=fromNetwork;
    s.originLink=(win,point=s.point)=>{
      if(!dem||!snap.rework||!win)return null;
      const open=button("带入原融合版核对像对",async()=>{
        const where=location(win,point),key=s.query,layer=s.layer;
        const still=()=>valid(s)&&key===s.query&&s.layer===layer&&!s.starting&&open.isConnected;
        if(!still())return;
        open.disabled=true;
        try{
          const origin=await tools.call(s,"rematch_origin",{version:s.book.version});
          if(!still())return;
          const run=await api("tasks/"+s.task+"/production/"+origin.run);
          if(!still())return;
          if(run.hash!==origin.hash||run.task_id!==s.task||run.id!==origin.run)throw Error("来源版本已变，请重新打开成果。");
          await window.resultView.show(run,"merged/product",{...where,version:origin.version,
            info:"已回到保留逐对量测的融合版。此后 "+origin.edits+" 次局部编辑未带入，请在重匹配后重新核对补缺和人工采纳。"});
        }catch(e){if(still())notify(e.message,true);}
        finally{open.disabled=false;}
      });
      open.title="逐版核对原格网、相机与像对，保留当前范围。不会自动运行重匹配。";
      return open;
    };
    s.groupLink=g=>!g?.source_run?null:button("回查原组 · "+g.source_run.slice(0,8),async()=>{
      if(!valid(s)||s.starting||!window.resultView.canClose())return;
      const task=s.task;
      window.resultView.close();
      const run=await window.productionUI.showRun(g.source_run).catch(fail);
      if(!run||run.id!==g.source_run||current?.id!==task||$("results-panel").hidden||!g.source_pair)return;
      const source=[snap.upstream,...(snap.additional_parents||[])].find(a=>a?.id===g.source_run);
      if(!source||source.hash!==run.hash)return fail(Error("原组的方案版本已变化，不能沿用本次量测。"));
      const row=run.pair_results?.find(p=>p.id===g.source_pair);
      if(!row)return fail(Error("原组没有对应的像对，请核对运行记录。"));
      const link=$("prod-result-"+row.dem);
      if(!link)return fail(Error("该对的原始 DEM 暂不可用，请核对本组运行状态。"));
      link.scrollIntoView({block:"center"});link.focus({preventScroll:true});
    });
    if(dem)s.pairReview=response=>window.resultPairReview?.card(s,tools,response,can()?repair:null,
      reviewable()?repair:null);
    if(dom)s.seamReview=response=>{
      if(s.comparing||s.layer.role!=="product"||!response.seam_neighbours?.length)return;
      const ref=s.run.completed.find(a=>a.id===s.layer.step)?.result?.display?.sources;
      const at=n=>{
        const record=ref?.find(a=>a.id===n),scene=snap.scenes?.[n-1];
        return scene&&record&&record.product===scene.product?scene:null;
      };
      const {column:x,row:y}=response;
      const query=s.query;
      const active=()=>valid(s)&&!s.comparing&&query===s.query&&!s.starting;
      const card=node("div",undefined,"rv-source-card");
      card.id="rv-seam-review";
      card.append(node("strong","接缝两侧 · 显示灰阶 0–255"));
      const main=at(response.seam_neighbours[0].primary);
      const control=fromNetwork([x,y,1,1],null,[response.x,response.y],main?[main]:[]);
      if(control)card.append(control);
      card.append(node("p","本格 · "+(main?.product||"主景未核实")+" · "+fmt(response.values[0].value,2)));
      for(const q of response.seam_neighbours){
        const other=at(q.other),dx=q.column-x,dy=q.row-y;
        const side=dx<0?"左":dx>0?"右":dy<0?"上":"下";
        card.append(node("p",side+"邻 · "+(other?.product||"主景未核实")+" · "+fmt(q.value,2)));
        card.append(node("p","邻格减本格 "+fmt(q.delta,2)+(Number.isFinite(q.before)?
          " · 显示过渡前 "+fmt(q.before,2):" · 无过渡前记录"),"muted"));
        const actions=node("div",undefined,"button-row");
        if(main&&other){
          const different=main.camera_id&&other.camera_id&&main.camera_id!==other.camera_id;
          const check=fromNetwork([Math.min(x,q.column),Math.min(y,q.row),1+Math.abs(dx),1+Math.abs(dy)],
            null,[response.x,response.y],different?[other]:[main,other],different?"查邻景原网":"查接缝两景同名点");
          if(check)actions.append(check);
          if(different)actions.append(node("span","两侧相机版本不同，分别核对。","muted"));
        }
        actions.append(button("查"+side+"邻格",()=>{
          if(active())tools.pick(s,[s.grid.extent[0]+(q.column+.5)*s.grid.resolution_m,
            s.grid.extent[3]-(q.row+.5)*s.grid.resolution_m]);
        }));
        if(can()&&main&&other){
          const area=s.issues?.data;
          const [l,t,w,h]=area?.window||[];
          const contains=(col,row)=>col>=l&&row>=t&&col<l+w&&row<t+h;
          const clipped=area?.summary.clipped;
          if(!clipped||contains(x,y)){
            const left=Math.max(0,x-8),top=Math.max(0,y-8);
            const win=clipped?area.window.slice():[left,top,Math.min(16,s.grid.width-left),Math.min(16,s.grid.height-top)];
            const bring=button("选"+side+"邻景返工",()=>{
              if(active())repair(win,clipped?"当前框选":"接缝附近",false,
                {seam:true,step:other.step,point:[response.x,response.y],scenes:[main,other],side});
            });
            bring.dataset.seamStep=other.step;
            bring.title="带入 "+other.product+"，需选择锁定或排除并预演。"+blocks(win);
            actions.append(bring);
            if(Math.abs(dx)+Math.abs(dy)===1){
              const nudge=button("从此段改缝",()=>{
                if(!active())return;
                // Seed from the actual one-pixel main/neighbor boundary.
                const vertices=[[x,y],[x+1,y],[x+1,y+1],[x,y+1]];
                drawSeam(vertices,{step:other.step,side,scenes:[main,other],dx,dy});
              });
              nudge.title="从本格与"+side+"邻景之间的接缝开始，拖动边界后复核来源。";
              actions.append(nudge);
            }
          }
        }
        card.append(actions);
      }
      card.append(node("p","只列主景不同的相邻格，按灰阶差绝对值降序排列。亮度变化也可能来自真实阴影，不能据此判定错位。","muted"));
      return card;
    };
    function links(box,win,info){
      const go=fn=>{if(valid(s)&&window.resultView.canClose()){window.resultView.close();fn();}};
      const actions=node("div",undefined,"button-row");
      if(snap.upstream&&!multiple){
        actions.append(button(dom?"回查原正射":dem?"回查像对":"回查上游",()=>go(()=>
          window.productionUI.showRun(snap.upstream.id).catch(fail))));
      }
      const origin=s.originLink(win);
      if(origin)actions.append(origin);
      if(dem&&multiple)box.append(node("p","可直接重匹配原组中的一对。只更新该对原分区内的量测，保留其他像对，再对全区重新融合。","muted"));
      if(dem&&s.run.status==="succeeded"&&
         (s.layer.kind==="terrain_pair"||s.layer.step==="merged")&&(s.issues.data.summary.clipped||info?.hit?.bounds)){
        actions.append(button("重匹配像对",()=>repair(win,"按原 DEM 网格选择范围",true),"rematch"));
      }
      if(s.layer.kind==="terrain_pair"){
        const row=snap.steps.find(k=>k.id===s.layer.step),group=snap.groups[row.group];
        box.append(node("p","该对 · "+group.indices.map(i=>snap.images[i].product_id).join(" ＋ ")));
      }
      const flags=s.issues.data.reasons;
      if(!info||info.hit_bits&(flags.conflict.bit|flags.spike.bit|flags.registration.bit|flags.seam.bit|flags.over.bit)){
        const row=snap.steps?.find(k=>k.id===s.layer.step);
        const group=snap.groups?.[row?.group];
        const direct=fromNetwork(win,group);
        if(direct)actions.append(direct);
        else if(!multiple)actions.append(button("控制网 · 未绑定版本",()=>go(()=>window.workbenchView.show("control-panel"))));
        const back=s.groupLink(group);
        if(back)actions.append(back);
      }
      if(win&&s.layer.kind!=="height_check"){
        const missing=!!info?.hit||!!s.issues?.data.summary.missing;
        const issues=s.issues,d=issues.data,mode=s.layer.type==="elevation"?"stereo":"single";
        const terrain=["centre","neighbour","outside"];
        function send(target,title){
          if(s.issues!==issues)return;
          const ref={run:s.run.id,step:s.layer.step,window:win,hash:s.run.hash,voids:target?false:missing};
          if(target)ref.diagnosis={window:d.window,token:d.token,...target};
          const surface=target?.terrain||terrain.includes(target?.reason);
          go(()=>{
            window.workbenchView.show("online-search-panel");
            window.selectionUI?.repair?.(ref,surface?"stereo":mode,title);
          });
        }
        if(info?.hit){
          const title="缺口 #"+info.hit.id;
          if(mode==="single"&&terrain.some(k=>info.hit.bits&flags[k].bit)){
            box.append(node("p","此缺口有受地形阻塞的格子。先检查中心高程和插值邻域，补景后仍需重新正射。","prod-gap"));
            actions.append(button("按地形阻塞位置补选像对",()=>send({gap:info.hit.id,terrain:true},title+" · 地形阻塞位置")));
          }
          const b=button("仅补选此缺口",()=>send({gap:info.hit.id},title));
          b.title="仅计算 "+title+" 所属的 "+info.hit.pixels+" 个原格，不含外框内其他缺口";
          actions.append(b);
        }else if(!info){
          const b=button("",()=>send({reason:b.dataset.reason},b.dataset.name),"target-repair");
          const guidance=node("p",undefined,"muted");
          issues.updateTarget=()=>{
            const reason=issues.category||Object.keys(flags).find(k=>flags[k].bit===issues.filter);
            b.hidden=guidance.hidden=!reason||["unverified","over","untested","spot_failed"].includes(reason);
            if(b.hidden)return;
            const label=issues.category?d.summary.review[reason]:flags[reason];
            b.dataset.reason=reason;b.dataset.name=label.title;
            const route=terrain.includes(reason);
            b.textContent=(route?"补选地形像对 · ":"仅补选")+label.title+" · "+(label.pixels??d.summary.totals[reason])+" 格";
            guidance.textContent=route?"先补足地形和邻域。按受阻位置找像对，实际所需地形可能超出当前范围。":
              ["cross","nac","shadowcam","conflict"].includes(reason)?"先核对分源高差和原像对，必要时重匹配。补选只比较新组合，不解除冲突。":
              ["registration","seam","display"].includes(reason)?"先复核配准和逐景原值，配准通过后再预演改缝。存在新影像不代表错位消除。":
              ["screened","rejected","spike"].includes(reason)?"先查落点和筛除依据。真实陡坡也可能触发标记，必要时局部重匹配。":
              reason==="weak"?"优先找互补观测方向，复核交会角和共景相关性。重复匹配原对无法改变视向。":
              flags[reason]?.advice||"请先核查实际缺测原因。";
            b.title="只统计这类问题对应的格子，包括有数值的风险格。仍需回查实际原因。";
          };
          issues.updateTarget();box.append(guidance);actions.append(b);
        }
        actions.append(button("补选影像",()=>send()));
      }
      if(actions.children.length)box.append(actions);
    }
    if(dom&&s.run.status==="succeeded"&&opts.source_review){
      s.editSource=(req,data,query,action,win,counts)=>{
        if(!valid(s)||s.comparing||s.query!==query||s.layer?.kind!=="dom_fusion"||
           s.book.version!==req.version||data.row!==req.row||data.column!==req.column||
           data.resolution_m!==s.grid.resolution_m||s.starting)
          return "成果或定位位置已改变，请关闭后重新点选。";
        const ids=[req.primary,req.alternative],scenes=ids.map(n=>snap.scenes[n-1]);
        if(scenes.some((a,i)=>!a||a.product!==data.sources[i]?.product||
              a.sensor!==data.sources[i]?.sensor||data.sources[i].index!==ids[i]||
              !opts.ortho_ids.includes(a.step)))
          return "两景原始正射与当前融合记录不一致，请重新打开成果。";
        const chosen=scenes[action==="lock"?1:0];
        const point=s.point?.slice();
        repair(win,"正射对照框选",false,{action,step:chosen.step,point,scenes,counts});
        notify("请核对框选、处理方式和影像，再预演影响范围。");
        return null;
      };
    }
    function drawSeam(vertices=[],seed=null){
      if(!valid(s)||!can()||!dom||s.comparing||s.starting)return;
      tools.tool(s,"point");
      const issue=s.issues,root=el("readout"),panel=node("div",undefined,"rv-rework");
      const points=s.seamShape=vertices.map(p=>p.slice()),grid=s.grid;
      const count=node("p"),bar=node("div",undefined,"button-row");
      const alive=()=>valid(s)&&issue===s.issues&&panel.isConnected&&s.seamShape===points;
      const undoStack=[],redoStack=[];
      const clone=()=>points.map(p=>p.slice());
      function checkpoint(before=clone()){
        if(undoStack.length===64)undoStack.shift();
        undoStack.push(before);redoStack.length=0;
      }
      function restore(from,to){
        if(!alive()||!from.length)return;
        to.push(clone());points.splice(0,points.length,...from.pop());update();
      }
      const undo=button("撤销",()=>restore(undoStack,redoStack),"seam-undo");
      const redo=button("重做",()=>restore(redoStack,undoStack),"seam-redo");
      const finish=button("完成边界",()=>{
        if(!alive()||points.length<3)return;
        const cols=points.map(p=>p[0]),rows=points.map(p=>p[1]),l=Math.min(...cols),t=Math.min(...rows);
        const w=Math.max(...cols)-l,h=Math.max(...rows)-t;
        if(!w||!h){notify("边界需要围出有面积的区域。",true);return;}
        s.pickHook=null;s.drawingSeam=false;s.seamDrag=null;
        repair([l,t,w,h],"手绘接缝区 · "+points.length+" 点外框",false,{vertices:clone(),seed});
      },"seam-finish");
      finish.className="primary";
      bar.append(undo,redo,button("取消绘制",()=>tools.tool(s,"point"),"seam-cancel"),finish);
      panel.append(node("h3",seed?"调整接缝 · "+seed.side+"邻景 "+seed.scenes[1].product:"手绘接缝区"),
        node("p","拖动顶点或边线调整范围，按像元边界吸附。点击空白处追加点。至少 3 点，按 Esc 取消。"),count,bar);
      if(seed){
        panel.append(node("p","当前以接缝内侧一格为改动区。可向本景拓宽，完成边界后再确认锁定或排除。","muted"));
        const controls=node("div",undefined,"button-row");
        for(const n of [1,4,8])controls.append(button("向内扩 "+n+" 格",()=>{
          if(!alive())return;
          const {dx,dy}=seed,axis=dx?0:1,dir=dx||dy;
          const bounds=points.map(p=>p[axis]);
          const side=dir>0?Math.min(...bounds):Math.max(...bounds);
          const move=side-dir*n;
          if(move<0||move>(axis?grid.height:grid.width))return notify("已到图幅边界。",true);
          checkpoint();
          for(const p of points)if(p[axis]===side)p[axis]=move;
          update();
        }));
        panel.append(controls);
      }
      root.replaceChildren(panel);sidebar("right",true);el("right").scrollTop=0;
      function update(){
        count.textContent="已绘 "+points.length+" / 512 点"+(points.length?" · 末点列边 "+points.at(-1)[0]+"，行边 "+points.at(-1)[1]:"");
        undo.disabled=!undoStack.length;redo.disabled=!redoStack.length;finish.disabled=points.length<3;
        features(s);
      }
      s.drawingSeam=true;
      s.seamDrag=(pixel,map)=>{
        if(!alive()||!points.length)return;
        const before=clone(),r=grid.resolution_m;
        const display=points.map(([x,y])=>map.getPixelFromCoordinate([grid.extent[0]+x*r,grid.extent[3]-y*r]));
        const start=map.getCoordinateFromPixel(pixel);
        let ids=[],best=9;
        for(const [i,[x,y]] of display.entries()){
          const distance=Math.hypot(pixel[0]-x,pixel[1]-y);
          if(distance<best){ids=[i];best=distance;}
        }
        if(!ids.length)for(const [i,[x,y]] of display.entries()){
          const j=(i+1)%display.length,dx=display[j][0]-x,dy=display[j][1]-y;
          const u=((pixel[0]-x)*dx+(pixel[1]-y)*dy)/(dx*dx+dy*dy);
          if(!(u>0&&u<1))continue;
          const distance=Math.hypot(pixel[0]-x-dx*u,pixel[1]-y-dy*u);
          if(distance<best){ids=[i,j];best=distance;}
        }
        if(!ids.length)return;
        return (xy,finish,cancel)=>{
          if(!alive()||!s.drawingSeam)return;
          const dx=Math.round((xy[0]-start[0])/r),dy=Math.round((start[1]-xy[1])/r);
          if(ids.every(i=>before[i][0]+dx>=0&&before[i][0]+dx<=grid.width&&before[i][1]+dy>=0&&before[i][1]+dy<=grid.height))
            for(const i of ids)points[i]=[before[i][0]+dx,before[i][1]+dy];
          if(finish){
            if(cancel||new Set(points.map(p=>p.join())).size!==points.length){
              points.splice(0,points.length,...before);
              if(!cancel)notify("顶点重合，已还原本段。",true);
            }else if(ids.some(i=>before[i].join()!==points[i].join()))checkpoint(before);
          }
          update();
        };
      };
      s.pickHook=xy=>{
        if(!alive()){s.pickHook=null;s.drawingSeam=false;return false;}
        const col=(xy[0]-grid.extent[0])/grid.resolution_m,row=(grid.extent[3]-xy[1])/grid.resolution_m;
        const x=Math.round(col),y=Math.round(row);
        if(col<0||row<0||col>grid.width||row>grid.height)notify("请在成果图幅内点击。",true);
        else if(points.length>=512)notify("顶点已达上限，请完成边界或减少顶点。",true);
        else if(points.some(p=>p[0]===x&&p[1]===y))notify("该顶点已存在，点击「完成边界」即可闭合。",true);
        else {checkpoint();points.push([x,y]);update();notify("继续选点，或点击「完成边界」核对影像。");}
        return true;
      };
      update();notify("绘制接缝区时，点击地图可添加顶点。");
    }
    function repair(win,what,rematch=false,preset=null){
      const data=s.issues;
      s.clearIssueBox?.();
      if(s.drawingSeam){s.drawingSeam=false;s.pickHook=null;}
      s.seamShape=preset?.vertices||null;
      const scope=el("readout");
      s.query++;s.reviewCursor=null;s.revisionWindow=win;features(s);
      sidebar("right",true);el("right").scrollTop=0;
      const form=node("form",undefined,"rv-rework");
      scope.replaceChildren(form);
      const alive=()=>valid(s)&&s.issues===data&&form.isConnected;
      const conflict=!!preset?.conflict;
      form.append(node("h3",rematch?"重匹配像对":conflict?"人工复核高差冲突":"局部返工"),node("p",what+" · "+blocks(win)),
                  node("p","按原图行列，从 0 开始。原运行保留，预演后再确认执行。","muted"));
      const action=node("select");action.id="rv-fix-mode";
      const add=(k,title)=>action.add(new Option(title,k));
      const field=(title,input)=>{
        const label=node("label",title);
        label.append(input);form.append(label);return label;
      };
      const step=node("select"),radius=node("input"),matcher=node("select"),reason=node("input");
      let method;
      if(conflict){
        if(["nac","shadowcam"].some(k=>fusion.weighting.counts["candidate_"+k]>(fusion.reviewed?.[k]||0)))
          add("accept","采纳所选来源的强候选");
        if(fusion.reviewed?.nac||fusion.reviewed?.shadowcam)add("revoke","撤回所选来源的人工采纳");
        if(preset.action)action.value=preset.action;
        field("处理方式",action);
        step.id="rv-review-sensor";step.required=true;
        field("核实来源",step);
        action.onchange=()=>{
          const prior=step.value;
          step.replaceChildren(new Option("请选择已核实的来源",""));
          for(const [key,title] of [["nac","NAC"],["shadowcam","ShadowCam"]]){
            const accepted=fusion.reviewed?.[key]||0;
            const n=action.value==="accept"?fusion.weighting.counts["candidate_"+key]-accepted:accepted;
            if(n>0)step.add(new Option(title+" · 全图 "+fmt(n)+" 格",key));
          }
          if(Array.from(step.options).some(o=>o.value===prior))step.value=prior;
          reason.value="";
        };
        action.onchange();
        if(preset.sensor)step.value=preset.sensor;
        step.onchange=()=>{reason.value="";};
        Object.assign(reason,{id:"rv-review-reason",required:true,maxLength:180,placeholder:"请说明核对过的像对、落点或撤回原因"});
        field("复核依据 · 仅在本地记录",reason);
        form.append(node("p","只处理框内与所选来源一致的强候选。复查格、未决格和其他来源保持原状。原始冲突、支撑、权重和模型误差保留。"));
        form.append(node("p","人工采纳只计最终完整率。请勿根据终检光斑决定取舍。","prod-gap"));
      }else if(rematch){
        step.id="rv-match-pair";matcher.id="rv-match-method";radius.id="rv-match-margin";
        const sensors={nac:"NAC",shadowcam:"ShadowCam"};
        for(const g of snap.groups){
          const opt=new Option(`第 ${g.number} 对 · ${sensors[g.sensor]||"仪器待核"} · ${g.indices.map(i=>snap.images[i].product_id).join(" ＋ ")}`,g.id);
          opt.dataset.sensor=g.sensor;step.add(opt);
          if(g.source_run)opt.textContent+=" · 原组 "+g.source_run.slice(0,8)+" 第 "+g.source_number+" 对";
        }
        const preselected=snap.steps.find(k=>k.id===s.layer.step)?.group;
        if(preset?.pair)step.value=preset.pair;
        else if(Number.isInteger(preselected))step.value=snap.groups[preselected].id;
        else if(snap.groups.length>1){
          step.add(new Option("请选择需要复核的像对",""),0);step.value="";
        }
        step.required=true;
        const names=node("p",undefined,"muted");
        function label(){
          const g=snap.groups.find(k=>k.id===step.value);
          if(!g){names.textContent="可先在地图点选一个位置，展开「逐对复核」比较各对量测。";return;}
          names.textContent=g.indices.map(i=>snap.images[i].product_id).join(" ＋ ")+" · 相机解 "+(binding(g)?.id?.slice(0,8)||"待核对");
        }
        field("选择同源像对",step);step.onchange=label;label();form.append(names);
        for(const [k,v] of [["asp_bm","BM · 仿射极线"],["asp_mgm","MGM · 仿射极线"],["local_mgm","MGM · 局部极线"],
            ["map_bm","BM · 参考地形预投影"],["map_mgm","MGM · 参考地形预投影"],["custom","自定义密集匹配"]])
          matcher.add(new Option(v,k));
        field("匹配方法",matcher);
        Object.assign(radius,{type:"number",min:64,max:8192,step:1,value:192,required:true});
        method=methodInputs(s,form,matcher,radius,alive,reset);
        add("holes","只补本对原有缺测");
        const flags=s.run.completed.find(v=>v.id==="merged")?.result?.fusion?.flags;
        const riskTitle={cross:"跨传感器冲突格",nac:"NAC 内部冲突格",shadowcam:"ShadowCam 内部冲突格",
          weak:"本对交会角或高程模型风险格",outliers:"本对尖峰、离散或互检异常格"};
        for(const key of ["cross","nac","shadowcam"]){
          if(flags?.[key+"_conflict"]&&snap.groups.some(g=>key==="cross"||g.sensor===key))
            add(key,"仅替换"+riskTitle[key]);
        }
        add("weak","仅替换"+riskTitle.weak);add("outliers","仅替换"+riskTitle.outliers);
        add("replace","替换框内本对量测");add("full","重算并替换整对");
        const category=data?.category;
        if(["cross","nac","shadowcam"].includes(category)&&data.data.window.every((n,i)=>n===win[i])&&
            Array.from(action.options).some(o=>o.value===category))action.value=category;
        if(!snap.rematch&&!snap.rework)add("baseline","用当前算法重建融合对照");
        field("更新方式",action);
        const caution=node("p",undefined,"muted");
        caution.setAttribute("role","status");
        action.onchange=()=>{
          const base=action.value==="baseline";
          for(const input of [step,matcher,radius])input.disabled=base;
          method.update();
          caution.textContent=base?(opts.weight_base?
            "复用已登记的基线质检图，按当前算法重新融合全区。本次不做局部匹配，原版保留。":
            "沿用上游已登记的原像对和相机，重算全部像对质检与融合，另存新版供后续重匹配。"):
            "原格网取样，裁窗外扩不计入替换范围。全区重新配准和融合，框外也可能变化。替换方式可能移除旧量测。";
          if(!base&&opts.align==="xyz"){
            caution.textContent=(["nac","shadowcam","cross"].includes(action.value)?
              "按融合后的冲突格反查本对原始量测。点云发生平移时，可能需要整格替换框边相邻量测，请先检查预演。":
              "按配准前的量测格定位，与平移后的点云位置可能相差一格。")+" 全区重新配准和融合，原版保留。";
          }
        };
        const explain=action.onchange;
        const update=()=>{
          explain();
          const required=sensors[action.value],sensor=step.selectedOptions[0]?.dataset.sensor;
          const mismatch=required&&step.value&&sensor!==action.value;
          const error=mismatch?"已保留「"+action.selectedOptions[0].textContent+"」。当前是"+(sensors[sensor]||"其他仪器")+
            "像对，请改选 "+required+" 像对，或更改更新方式。":"";
          step.setCustomValidity(error);
          step.setAttribute("aria-invalid",String(!!mismatch));
          caution.className=mismatch?"error":"muted";
          if(mismatch){caution.textContent=error;return;}
          if(riskTitle[action.value]){
            const source=["weak","outliers"].includes(action.value)?"父版本对质检":"父版融合风险图";
            caution.textContent="按"+source+"仅更新框内的"+riskTitle[action.value]+
              "。其他格保留本对原量测。重测无值时不沿用旧量测，整幅重新融合，框外也可能变化。";
          }
          if(preset?.pair===step.value&&action.value!=="baseline"){
            const hint="复核位置 · 行 "+preset.row+" 列 "+preset.column+"。";
            caution.textContent=hint+(preset.hasValue&&action.value==="holes"?
              "该对在此格有值，只补缺测不会替换它。如需重新判断原量测，请先核对「替换框内本对量测」的影响。":"")+caution.textContent;
          }
        };
        action.onchange=update;step.onchange=()=>{label();update();};
        update();form.append(caution);
        const evidence=!snap.rework&&window.resultPairReview?.windowCard(s,tools,win,step,action);
        if(evidence)form.append(evidence);
        if(snap.rework){
          form.append(node("p","预演将追溯最近的逐对量测，逐项列出本版补缺、冲突复核及撤回。原量测版仅用于查阅。","muted"));
          const original=s.originLink(win);
          if(original)form.append(original);
        }
      }else if(dom){
        if(preset?.seam||preset?.vertices){add("","请选择处理方式");action.required=true;}
        add("lock","只用指定影像");add("exclude","排除指定影像");
        field("接缝处理",action);
        for(const a of snap.scenes)step.add(new Option(a.product+" · "+a.step,a.step));
        step.id="rv-fix-source";
        if((!preset||preset.vertices)&&snap.scenes.length>1){
          step.add(new Option("请选择锁定或排除的影像",""),0);step.value="";step.required=true;
        }
        if(preset?.vertices){
          form.append(node("p","沿黄色多边形按像元中心应用。外扩仅供重新评估接缝与邻域。"),
            button("修改边界",()=>drawSeam(preset.vertices,preset.seed),"seam-edit"));
          if(preset.seed)step.value=preset.seed.step;
        }else if(preset?.seam){
          step.value=preset.step;step.required=true;
          form.append(node("p","本格主景 "+preset.scenes[0].product+"，"+preset.side+"邻主景 "+preset.scenes[1].product+
            "。相邻格有值不保证框内也可用。请核对整个窗口及两景原值，必要时缩小范围。","prod-gap"));
        }else if(preset){
          action.value=preset.action;step.value=preset.step;
          form.append(node("p","对照中心的主景为 "+preset.scenes[0].product+"，备选为 "+preset.scenes[1].product+
            "。框内各格原主景可能不同，所选规则将作用于整个框选范围。","muted"));
        }
        field("选择来源",step);
        form.append(window.resultSources.windowCard(s,tools,win,preset?.vertices,step));
        if(preset?.counts){
          const evidence=node("p");evidence.id="rv-fix-evidence";
          const explain=()=>{
            const {counts,scenes}=preset;
            const locked=action.value==="lock"&&step.value===scenes[1].step;
            const loss=locked?counts.loss:0;
            evidence.className=loss?"prod-gap":"muted";
            evidence.textContent=locked?
              "原成果有值 "+counts.displayed+" 格。"+(loss?"备选缺测，锁定后至少丢失 "+loss+" 格。":"这些格均有备选原值。")+
              "遮挡与质量筛选仍可能带来缺测。":
              "当前规则下缺测量待核实，原对照的备选有值数不代表新版覆盖。";
          };
          action.onchange=step.onchange=explain;explain();
          form.append(evidence);
        }
        form.append(node("p","选区内锁定影像缺测时保留空值。涉及的同源原值、来源与频带权重会一同更新。"));
      }else{
        const fills=snap.targets?.settings?.fills;
        if(!fills||fills.includes("interpolate"))add("interpolate","只插值可靠的小内洞");
        if(snap.reference&&(!fills||fills.includes("lola")))add("lola","使用当前 LOLA 补缺");
        add("clear","撤去插值与 LOLA 补缺");
        field("补缺方式",action);
        const max=Math.min(2000,64*s.grid.resolution_m);
        Object.assign(radius,{type:"number",min:.01,max,step:"any",value:Math.min(max,opts.interpolate_m||s.grid.resolution_m*3)});
        const label=field("内洞最大直径 / m",radius);
        action.onchange=()=>{label.hidden=radius.disabled=action.value!=="interpolate";};
        action.onchange();
        form.append(node("p","只改纯立体缺测格。冲突区或无支撑处不会自动补洞。可用方式受已冻结目标、原参考地形限制。"));
      }
      const result=node("div"),controls=node("div",undefined,"button-row");
      const plan=button("预演",null,"fix-plan"),start=button("确认另存并运行",null,"fix-start");
      plan.type="submit";start.disabled=true;start.className="primary";
      const comparison=node("details"),history=new Map();
      comparison.hidden=true;comparison.id="rv-fix-history";
      form.append(plan,result,comparison,controls);
      controls.append(start,button("取消",()=>{
        tools.tool(s,"point");
        if(preset?.point&&valid(s))tools.pick(s,preset.point);
      },"fix-cancel"));
      const selectionRequired=()=>!step.disabled&&!step.validity.valid||action.required&&!action.value;
      plan.disabled=selectionRequired();
      let ticket=0,ready;
      function reset(){
        ticket++;ready=null;result.replaceChildren();start.disabled=true;plan.disabled=selectionRequired();
        s.impactWindow=null;features(s);
      }
      const read=()=>rematch?(action.value==="baseline"?opts:{...opts,rematch:{id:s.run.id,hash:s.run.hash,
        window:win,pair:step.value,method:matcher.value,margin:radius.valueAsNumber,strategy:action.value,...method.read()}}):({...opts,rework:{id:s.run.id,hash:s.run.hash,window:win,action:action.value,
        ...(conflict?{sensor:step.value,reason:reason.value.trim()}:dom?{step:step.value,...(preset?.vertices?{vertices:preset.vertices}:{})}:action.value==="interpolate"?{diameter_m:radius.valueAsNumber}:{})}});
      const path=`tasks/${s.task}/production`;
      // Retain only presentation data and editable controls for this exact
      // parent, window and polygon. A restored row never restores a plan hash.
      function remember(p,r){
        const base=action.value==="baseline",details=[action.selectedOptions[0].textContent];
        const setting={mode:action.value};
        if(!base&&(dom||rematch||conflict)){
          setting.source=step.value;details.push(step.selectedOptions[0].textContent);
        }
        if(rematch&&!base){
          setting.method=matcher.value;setting.radius=radius.value;
          Object.assign(setting,method.read());
          details.push(matcher.selectedOptions[0].textContent,"外扩 "+radius.value+" px");
          if(r.projection)details.push(setting.map_spacing_m+" m/px");
          if(p.matcher)details.push(p.matcher.title,"往返差 ≤ "+p.matcher.lr_px+" px");
        }else if(action.value==="interpolate"){
          setting.radius=radius.value;details.push(radius.value+" m");
        }
        const f=r?.fill_preview,c=r?.conflict_edit,a=r?.support,t=r?.target;
        let impact="";
        if(f)impact="新增 "+fmt(f.gained)+" 格，撤去 "+fmt(f.lost)+" 格，改值 "+fmt(f.changed)+" 格，改换补缺方式 "+fmt(f.retagged)+" 格";
        else if(c)impact=(c.action==="accept"?"人工新增 ":"恢复缺测 ")+fmt(c.change)+" 格";
        else if(a)impact="原值覆盖 "+fmt(a.available)+" / "+fmt(a.area)+" 格，"+(a.loss==null?"显示损失未知":"至少损失 "+fmt(a.loss)+" 个显示格");
        else if(rematch)impact=(t?.source_window?"反查 "+fmt(t.pixels)+" 个量测格（框外 "+fmt(t.outside)+" 格） · ":
          t?"目标 "+fmt(t.pixels)+" 格，原有值 "+fmt(t.valid)+" 格 · ":"")+
          (base?"只做融合对照":("重匹配 · "+blocks(r.core)))+"，全区重新融合，实际增减待计算";
        else impact="格数增减待核实";
        const cost=[fmt(p.budget.estimated_bytes/1024**3,2)+" GiB"];
        if(r?.blocks)cost.unshift("重算 "+fmt(r.recompute)+" / "+fmt(r.blocks)+" 块","约 "+fmt(r.estimated_seconds,1)+" 秒");
        const key=JSON.stringify(setting);
        history.delete(key);
        history.set(key,{setting,title:details.join(" · "),impact,cost:cost.join(" · ")});
        if(history.size>6)history.delete(history.keys().next().value);
        comparison.hidden=history.size<2;
        if(comparison.hidden)return;
        comparison.replaceChildren(node("summary","对比本区预演 · "+history.size+" 组参数"),
          node("p","仅保留同一父版和选区最近 6 组可执行预演。恢复参数后须重新预演。","muted"));
        for(const entry of Array.from(history.values()).reverse()){
          const row=node("div",undefined,"rv-evidence");
          row.append(node("strong",entry.title),node("p",entry.impact),node("p",entry.cost,"muted"),
            button("恢复参数",()=>{
              if(!alive()||s.starting)return;
              const old=entry.setting;
              action.value=old.mode;action.dispatchEvent(new Event("change",{bubbles:true}));
              if(old.source){
                step.value=old.source;step.dispatchEvent(new Event("change",{bubbles:true}));
              }
              if(old.method){matcher.value=old.method;method.update(old);}
              if(old.radius)radius.value=old.radius;
              reset();
              if(conflict){reason.value="";reason.focus();}
              else plan.focus();
              notify(conflict?"请重新填写复核依据并预演。":"已恢复参数，请重新预演并核对影响范围。");
            }));
          comparison.append(row);
        }
      }
      form.oninput=form.onchange=reset;
      form.onsubmit=async e=>{
        e.preventDefault();
        reset();
        if(selectionRequired()){(action.required&&!action.value?action:step).focus();return;}
        const id=ticket;
        plan.disabled=true;
        result.textContent="复核父版、范围和可复用文件…";
        try{
          const options=read();
          const q=await api(path+"/plan","POST",options);
          if(!alive()||id!==ticket)return;
          const p=q.snapshot,r=p.rework||p.rematch;
          s.impactWindow=r?.affected||[0,0,s.grid.width,s.grid.height];features(s);
          if(rematch){
            result.replaceChildren(node("h4",p.title),
              node("p",`预留 ${fmt(p.budget.estimated_bytes/1024**3,2)} GiB · 另存新版本`));
            if(!r)result.append(node("p","本次仅重建全区融合对照，沿用 "+snap.groups.length+" 对原像对。不会启动立体匹配。","prod-gap"));
            if(r?.target?.source_window){
              const t=r.target;
              result.append(node("p","已平移的点云 · "+fmt(t.destination_pixels)+" 个冲突格中，本对参与 "+fmt(t.supported_targets)+
                " 格。反查后会整格替换 "+fmt(t.pixels)+" 个原始量测格，含原框外 "+fmt(t.outside)+" 格。同格的其他点也会更新。","prod-gap"),
                node("p","原量测外框 · "+blocks(t.source_window)));
            }else if(r?.target)result.append(node("p",action.selectedOptions[0].textContent+" · "+fmt(r.target.pixels)+
              " 格，其中本对原有值 "+fmt(r.target.valid)+" 格、原缺测 "+fmt(r.target.missing)+" 格。","prod-gap"));
            if(r)result.append(node("p",(r.target?"风险掩膜外框 · ":"本对替换范围 · ")+blocks(r.core)),node("p","定位范围 · "+blocks(r.locate)),
              node("p",`${r.projection?"预投影":"原像"}另扩 ${r.margin} 像元 · 沿用其余 ${r.reused.length} 对，重算整幅融合。`),
              node("p",`原对匹配和格网化耗时 ${fmt(r.previous_seconds,1)} 秒。新方法和裁窗会改变用时。`,"muted"));
            if(r?.projection){
              const {reference,grid}=r.projection;
              result.append(node("p","预投影地形 · "+reference.name+" · "+grid.resolution_m+
                " m/px · 含外扩 "+fmt(grid.width)+" × "+fmt(grid.height)+" 格。仅在框内替换时，外扩不计入替换范围。"),
                node("p",reference.path,"muted"));
            }
            if(p.matcher)result.append(node("strong",p.matcher.title+" · 双向运行 · 往返差 ≤ "+p.matcher.lr_px+" px"),
              node("p",p.matcher.argv.map(v=>JSON.stringify(v)).join(" "),"muted"),
              node("p","请核对路径和参数，只确认运行可信的本地程序。","prod-gap"));
            if(r?.edit_preview){
              const list=node("details"),rows=r.source.edits.records;
              const intersect=r.edit_preview.filter(v=>v.overlap).length;
              list.open=rows.length<=5;
              list.append(node("summary","核对 "+rows.length+" 次历史修改 · 与本对范围或支撑邻域相交 "+intersect+" 次"));
              rows.forEach((op,i)=>{
                const meta=r.edit_preview[i],previous=r.source.edits.prior[i];
                const inspect=button("修改 "+(i+1)+" · "+editName(op),()=>{
                  if(!alive()||id!==ticket)return;
                  const g=s.grid,[x,y,w,h]=op.window,[left,,,top]=g.extent,d=g.resolution_m;
                  s.map.getView().fit([left+x*d,top-(y+h)*d,left+(x+w)*d,top-y*d],{padding:[32,32,32,32],minResolution:d*.15});
                  notify("定位到历史修改 "+(i+1)+" · 本次替换窗口未变。");
                });
                list.append(inspect,node("p",(meta.overlap?"相交":"框外")+" · "+blocks(op.window)+" · 核对周围 "+meta.halo+
                  " 格"+(previous?" · 上次待核 "+previous.pending+" 格":""),meta.overlap?"prod-gap":"muted"));
                if(op.reason)list.append(node("p","原依据 · "+op.reason,"muted"));
              });
              result.append(node("p","仅沿用依据未变且仍有效的修改。框外也可能因配准变化而失效。待核格优先保留新立体量测，否则留空。","prod-gap"),list);
            }
          }else{
          result.replaceChildren(node("h4",p.title),
            ...(dom?[node("p",action.selectedOptions[0].textContent+" · "+step.selectedOptions[0].textContent)]:[]),
            node("p","可能变化 · "+blocks(r.affected)),node("p","支撑外扩 "+fmt(r.halo)+" 格"),
            node("p",`重算 ${r.recompute} / ${r.blocks} 块 · 预留 ${fmt(p.budget.estimated_bytes/1024**3,2)} GiB`),
            node("p",`处理步骤约 ${fmt(r.estimated_seconds,1)} 秒。按父版步骤及重算比例粗估，另需复核原始输入。`,"muted"));
          if(r.conflict_edit){
            const c=r.conflict_edit,m=c.maximum;
            result.append(node("p","框内跨源冲突 "+fmt(c.conflicts)+" 格，其中 "+(c.sensor==="nac"?"NAC":"ShadowCam")+
              " 强候选 "+fmt(c.nominated)+" 格，已采纳 "+fmt(c.accepted)+" 格。"),
              node("strong",(c.action==="accept"?"最终地形新增 ":"撤回后恢复缺测 ")+fmt(c.change)+" 格"),
              node("p","最大绝对高差处 · 行 "+m.row+" 列 "+m.column+"，所选高程 "+fmt(m.height_m,3)+
                " m，所选减另一源 "+fmt(m.difference_m,3)+" m。","prod-gap"),
              node("p","纯立体覆盖率不变。下游正射与检验不自动更新。","muted"));
          }
          if(r.fill_preview){
            const f=r.fill_preview;
            result.append(node("p","选区内 "+fmt(f.area)+" 格 · 纯立体缺测 "+fmt(f.void)+" 格 · 已补缺 "+fmt(f.previous_fill)+" 格。"),
              node("strong","预计新增 "+fmt(f.gained)+" 格，撤去 "+fmt(f.lost)+" 格，改值 "+fmt(f.changed)+" 格。"),
              node("p","预计改换补缺方式 "+fmt(f.retagged)+" 格，可与改值重叠。风险或人工复核保护 "+fmt(f.protected)+
                " 格。纯立体覆盖不变。","muted"));
            if(!f.gained&&!f.lost&&!f.changed&&!f.retagged)
              result.append(node("p","当前方法预计无变化。请核查选区、孔洞边界与冲突，必要时补片或重匹配。","prod-gap"));
          }else if(dem&&!conflict){
            result.append(node("p","本次未逐格预演。请确认科研环境可用并缩小到 12 个重算块内，再核查增减。","prod-gap"));
          }
          if(r.support){
            const a=r.support;
            result.append(node("p","区域内 "+fmt(a.area)+" 格 · 原显示 "+fmt(a.displayed)+" 格 · 所选景原值覆盖 "+fmt(a.available)+" 格"+
              (a.primary==null?"":" · 原主景为该景 "+fmt(a.primary)+" 格")),
              node("p",(a.loss==null?"旧版支撑不足，潜在损失未知。":"按现有原值，预计至少损失 "+fmt(a.loss)+" 个显示格。")+
                "遮挡、配准和质量筛选仍可能增加缺测。",a.loss?"prod-gap":"muted"));
            if(a.weights){
              const w=a.weights;
              result.append(node("p","原版参与判读图合成 "+fmt(w.contributing)+" 格，其中仅作辅助来源 "+fmt(w.secondary)+" 格。"+
                "低频 "+fmt(w.base)+" · 中频 "+fmt(w.mid)+" · 细节 "+fmt(w.detail)+" 格，按非零权重计，可重叠。"+
                (w.unknown?"另有 "+fmt(w.unknown)+" 格权重待核对。":"")));
            }else result.append(node("p","旧版无可核对的频带权重，无法确认该景是否还参与了混合。","muted"));
          }else if(preset?.counts&&action.value==="lock"&&step.value===preset.scenes[1].step&&preset.counts.loss)
            result.append(node("p","锁定后预计至少丢失 "+preset.counts.loss+" 格。可取消后缩小范围。","prod-gap"));
          if(snap.groups)result.append(node("p","沿用 "+snap.groups.length+" 对的立体结果及相机，不重跑密集匹配。"));
          }
          const notes=node("details");notes.append(node("summary","影响说明与核验限制"));
          for(const warning of p.warnings)notes.append(node("p",warning,"muted"));
          if(r?.full_replay)result.append(node("p","旧版需要复算全图。范围外有变化时将停止提交。","prod-gap"));
          result.append(notes);
          if(!q.runnable){
            result.append(node("p","暂不能执行。"+q.blockers.join("。"),"error"));
            result.lastElementChild.scrollIntoView({block:"nearest"});
            return;
          }
          remember(p,r);
          ready={hash:q.hash,options};start.disabled=false;
          notify("黄色虚线为用户范围，粉色为可能影响范围。请核对方法后再确认。");
          controls.scrollIntoView({block:"nearest"});
        }catch(err){
          if(!alive()||id!==ticket)return;
          result.replaceChildren(node("p",err.message,"error"));
          if(rematch&&!snap.rematch&&!snap.rework&&action.value!=="baseline"&&err.rematch_issue?.baseline){
            result.append(button("预演新版融合对照",()=>{
              if(!alive()||id!==ticket)return;
              action.value="baseline";
              action.dispatchEvent(new Event("change",{bubbles:true}));
              plan.click();
            },"baseline-preview"));
          }
        }
        finally{if(alive()&&id===ticket)plan.disabled=false;}
      };
      start.onclick=async()=>{
        if(!ready||!alive()||s.starting)return;
        if(JSON.stringify(ready.options)!==JSON.stringify(read())){reset();return;}
        if(!window.resultView.canClose())return;
        const enabled=Array.from(form.elements).filter(e=>!e.disabled);
        for(const e of enabled)e.disabled=true;
        s.starting=true;
        try{
          const run=await api(path,"POST",ready);
          if(valid(s))window.resultView.close();
          if(current?.id===s.task)await window.productionUI.showRun(run.id);
        }catch(e){
          if(alive()){for(const e of enabled)e.disabled=false;reset();result.textContent=e.message;}
          else if(current?.id===s.task)fail(e);
        }finally{s.starting=false;}
      };
    }
    s.clearRepair=()=>{
      if(!s.revisionWindow&&!s.impactWindow&&!s.seamShape)return;
      if(s.drawingSeam){s.drawingSeam=false;s.pickHook=null;}
      s.seamShape=null;s.seamDrag=null;
      s.reviewCursor=s.revisionWindow=s.impactWindow=null;
      if(valid(s))features(s);
    };
    s.repairHook=(info,root)=>{
      const data=s.issues?.data;
      if(!data)return;
      if(!info&&can()&&dom)root.append(button("手绘接缝区",()=>drawSeam(),"seam-draw"));
      const clipped=data.summary.clipped;
      const win=clipped?data.window:info?.hit?.bounds;
      if(!win){
        if(can()&&!info)root.append(node("p","先在左侧框选返工范围，或从列表选一个缺口。","muted"));
        if(info){
          // A risk on valid data has no gap bounds. Never relaunch selection for the entire image.
          root.append(node("p","该格有值。请先框选需要处理的局部范围，或在「定位风险区域」中选择框选。","muted"));
          links(root,null,info);
        }
        return;
      }
      const onlyConflicts=dem&&data.summary.missing>0&&data.summary.missing===data.summary.missing_conflicts;
      if(reviewable()&&(data.summary.review?.cross?.pixels||data.summary.missing_conflicts||data.summary.totals?.conflict)){
        const label=clipped?"当前框选":"缺口 #"+info.hit.id+" 外接矩形";
        root.append(button("复核框内冲突候选",()=>repair(win,label,false,{conflict:true}),info?null:"fix-conflict"));
      }
      if(can()&&onlyConflicts){
        root.append(node("p","缺测格都涉及高差冲突，不能靠补洞解除。请展开「逐对复核」，再选择重匹配或回查控制网。","prod-gap"));
      }else if(can()){
        const what=clipped?"当前框选":"缺口 #"+info.hit.id+" 外接矩形";
        const b=button(clipped?"框内返工":"按缺口外框返工",()=>repair(win,what),info?null:"fix");
        b.className="rv-fix";root.append(b);
      }
      if(info||clipped)links(root,win,info);
    };
  }
  window.resultRework={install,report};
})();
