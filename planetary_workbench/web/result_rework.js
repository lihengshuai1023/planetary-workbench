"use strict";
(() => {
  function button(title,fn,key){
    const b=node("button",title);b.type="button";b.onclick=fn;
    if(key)b.id="rv-"+key;
    return b;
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
          if(d.target)box.append(node("p","原风险格 "+d.target.pixels+" 个 · 原有值 "+d.target.valid+
            " 个 · 本次有值 "+d.delta.chosen_valid+" 个。只更新所选像对在风险掩膜内的量测。"));
          delta("本对筛选后",d.delta);
          box.append(node("p",`合并后直接落点支撑 ${d.direct} 格，沿用原版 ${d.delta.reused} 格。匹配版本图的数值对应重匹配代次，0 为原版。`));
        }else{
          delta("纯立体",summary.stereo);delta("最终高程",summary.product);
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
    box.append(node("p",`计算 ${change.recomputed} 块 · 原值完全相同 ${change.unchanged_tiles} 块。主产品新增 ${change.gained} 格，失去 ${change.lost} 格，共同有值但变化 ${change.changed} 格。`));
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
    delete opts.refresh;delete opts.rematch;
    const dem=opts.mode==="terrain_fusion",dom=opts.mode==="dom_fusion";
    const can=()=>s.run.status==="succeeded"&&s.layer.role==="product"&&
      ((dem&&s.layer.step==="merged")||(dom&&s.layer.kind==="dom_fusion"));
    const blocks=win=>`列 ${win[0]}，行 ${win[1]}，宽 ${fmt(win[2])} × 高 ${fmt(win[3])} 格`;
    if(dem)s.pairReview=response=>window.resultPairReview?.card(s,tools,response,can()&&!snap.rework?repair:null);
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
      card.append(node("p","本格 · "+(main?.product||"主景未核实")+" · "+fmt(response.values[0].value,2)));
      for(const q of response.seam_neighbours){
        const other=at(q.other),dx=q.column-x,dy=q.row-y;
        const side=dx<0?"左":dx>0?"右":dy<0?"上":"下";
        card.append(node("p",side+"邻 · "+(other?.product||"主景未核实")+" · "+fmt(q.value,2)));
        card.append(node("p","邻格减本格 "+fmt(q.delta,2)+(Number.isFinite(q.before)?
          " · 显示过渡前 "+fmt(q.before,2):" · 无过渡前记录"),"muted"));
        const actions=node("div",undefined,"button-row");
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
          }
        }
        card.append(actions);
      }
      card.append(node("p","只列主景不同的相邻格，按灰阶差绝对值降序排列。亮度变化也可能来自真实阴影，不能据此判定错位。","muted"));
      return card;
    };
    function links(box,win,info){
      const go=fn=>{if(valid(s)){window.resultView.close();fn();}};
      const actions=node("div",undefined,"button-row");
      if(snap.upstream){
        actions.append(button(dom?"回查原正射":dem?"回查像对":"回查上游",()=>go(()=>
          window.productionUI.showRun(snap.upstream.id).catch(fail))));
      }
      if(dem&&!snap.rework&&s.run.status==="succeeded"&&
         (s.layer.kind==="terrain_pair"||s.layer.step==="merged")&&(s.issues.data.summary.clipped||info?.hit?.bounds)){
        actions.append(button("重匹配像对",()=>repair(win,"按原 DEM 网格选择范围",true),"rematch"));
      }
      if(s.layer.kind==="terrain_pair"){
        const row=snap.steps.find(k=>k.id===s.layer.step),group=snap.groups[row.group];
        box.append(node("p","该对 · "+group.indices.map(i=>snap.images[i].product_id).join(" ＋ ")));
      }
      const flags=s.issues.data.reasons;
      if(!info||info.hit_bits&(flags.conflict.bit|flags.spike.bit|flags.registration.bit|flags.seam.bit|flags.over.bit)){
        actions.append(button("核对控制网",()=>go(()=>window.workbenchView.show("control-panel"))));
      }
      if(win&&s.layer.kind!=="height_check"){
        const missing=!!info?.hit||!!s.issues?.data.summary.missing;
        const issues=s.issues,d=issues.data,mode=s.layer.type==="elevation"?"stereo":"single";
        function send(target,title){
          if(s.issues!==issues)return;
          const ref={run:s.run.id,step:s.layer.step,window:win,hash:s.run.hash,voids:target?false:missing};
          if(target)ref.diagnosis={window:d.window,token:d.token,...target};
          go(()=>{
            window.workbenchView.show("online-search-panel");
            window.selectionUI?.repair?.(ref,mode,title);
          });
        }
        if(info?.hit){
          const title="缺口 #"+info.hit.id;
          const b=button("仅补选此缺口",()=>send({gap:info.hit.id},title));
          b.title="仅计算 "+title+" 所属的 "+info.hit.pixels+" 个原格，不含外框内其他缺口";
          actions.append(b);
        }else if(!info){
          const b=button("",()=>send({reason:b.dataset.reason},b.dataset.name),"target-repair");
          issues.updateTarget=()=>{
            const reason=issues.category||Object.keys(flags).find(k=>flags[k].bit===issues.filter);
            b.hidden=!reason||["unverified","over","untested","spot_failed"].includes(reason);
            if(b.hidden)return;
            const label=issues.category?d.summary.review[reason]:flags[reason];
            b.dataset.reason=reason;b.dataset.name=label.title;
            b.textContent="仅补选"+label.title+" · "+(label.pixels??d.summary.totals[reason])+" 格";
            b.title="只统计这类问题对应的格子，包括有数值的风险格。仍需回查实际原因。";
          };
          issues.updateTarget();actions.append(b);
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
    function drawSeam(vertices=[]){
      if(!valid(s)||!can()||!dom||!s.issues||s.comparing||s.starting)return;
      tools.tool(s,"point");
      const issue=s.issues,root=el("readout"),panel=node("div",undefined,"rv-rework");
      const points=s.seamShape=vertices.map(p=>p.slice()),grid=s.grid;
      const count=node("p"),bar=node("div",undefined,"button-row");
      const alive=()=>valid(s)&&issue===s.issues&&panel.isConnected&&s.seamShape===points;
      const undo=button("撤销一点",()=>{points.pop();update();},"seam-undo");
      const finish=button("完成边界",()=>{
        if(!alive()||points.length<3)return;
        const cols=points.map(p=>p[0]),rows=points.map(p=>p[1]),l=Math.min(...cols),t=Math.min(...rows);
        const w=Math.max(...cols)-l,h=Math.max(...rows)-t;
        if(!w||!h){notify("边界需要围出有面积的区域。",true);return;}
        s.pickHook=null;s.drawingSeam=false;
        repair([l,t,w,h],"手绘接缝区 · "+points.length+" 点外框",false,{vertices:points});
      },"seam-finish");
      finish.className="primary";
      bar.append(undo,button("取消绘制",()=>tools.tool(s,"point"),"seam-cancel"),finish);
      panel.append(node("h3","手绘接缝区"),node("p","在地图上依次点击顶点，沿像元边界吸附。至少 3 点，无需重复点击起点。可拖动或缩放地图，按 Esc 取消绘制。"),count,bar);
      root.replaceChildren(panel);sidebar("right",true);el("right").scrollTop=0;
      function update(){
        count.textContent="已绘 "+points.length+" / 512 点"+(points.length?" · 末点列边 "+points.at(-1)[0]+"，行边 "+points.at(-1)[1]:"");
        undo.disabled=!points.length;finish.disabled=points.length<3;
        features(s);
      }
      s.drawingSeam=true;
      s.pickHook=xy=>{
        if(!alive()){s.pickHook=null;s.drawingSeam=false;return false;}
        const col=(xy[0]-grid.extent[0])/grid.resolution_m,row=(grid.extent[3]-xy[1])/grid.resolution_m;
        const x=Math.round(col),y=Math.round(row);
        if(col<0||row<0||col>grid.width||row>grid.height)notify("请在成果图幅内点击。",true);
        else if(points.length>=512)notify("顶点已达上限，请完成边界或减少顶点。",true);
        else if(points.some(p=>p[0]===x&&p[1]===y))notify("该顶点已存在，点击「完成边界」即可闭合。",true);
        else {points.push([x,y]);update();notify("继续选点，或点击「完成边界」核对影像。");}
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
      form.append(node("h3",rematch?"重匹配像对":"局部返工"),node("p",what+" · "+blocks(win)),
                  node("p","按原图行列，从 0 开始。原运行保留，预演后再确认执行。","muted"));
      const action=node("select");action.id="rv-fix-mode";
      const add=(k,title)=>action.add(new Option(title,k));
      const field=(title,input)=>{
        const label=node("label",title);
        label.append(input);form.append(label);return label;
      };
      const step=node("select"),radius=node("input"),matcher=node("select");
      if(rematch){
        step.id="rv-match-pair";matcher.id="rv-match-method";radius.id="rv-match-margin";
        const sensors={nac:"NAC",shadowcam:"ShadowCam"};
        for(const g of snap.groups){
          const opt=new Option(`第 ${g.number} 对 · ${sensors[g.sensor]||"仪器待核"} · ${g.indices.map(i=>snap.images[i].product_id).join(" ＋ ")}`,g.id);
          opt.dataset.sensor=g.sensor;step.add(opt);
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
          names.textContent=g.indices.map(i=>snap.images[i].product_id).join(" ＋ ")+" · 相机解 "+snap.camera_solution.binding.id.slice(0,8);
        }
        field("选择同源像对",step);step.onchange=label;label();form.append(names);
        for(const [k,v] of [["asp_bm","BM · 仿射极线"],["asp_mgm","MGM · 仿射极线"],["local_mgm","MGM · 局部极线"]])
          matcher.add(new Option(v,k));
        field("匹配方法",matcher);
        Object.assign(radius,{type:"number",min:64,max:8192,step:1,value:192,required:true});
        field("原像裁窗外扩 / 像元",radius);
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
        if(!snap.rematch)add("baseline","用当前算法重建融合对照");
        field("更新方式",action);
        const caution=node("p",undefined,"muted");
        caution.setAttribute("role","status");
        action.onchange=()=>{
          const base=action.value==="baseline";
          for(const input of [step,matcher,radius])input.disabled=base;
          caution.textContent=base?(opts.weight_base?
            "复用已登记的基线质检图，按当前算法重新融合全区。本次不做局部匹配，原版保留。":
            "沿用上游已登记的原像对和相机，重算全部像对质检与融合，另存新版供后续重匹配。"):
            "原格网取样，裁窗外扩不计入替换范围。全区重新配准和融合，框外也可能变化。替换方式可能移除旧量测。";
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
        const evidence=window.resultPairReview?.windowCard(s,tools,win,step,action);
        if(evidence)form.append(evidence);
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
            button("修改边界",()=>drawSeam(preset.vertices),"seam-edit"));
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
        add("clear","撤去补缺，恢复纯立体值");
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
      form.append(plan,result,controls);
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
        window:win,pair:step.value,method:matcher.value,margin:radius.valueAsNumber,strategy:action.value}}):({...opts,rework:{id:s.run.id,hash:s.run.hash,window:win,action:action.value,
        ...(dom?{step:step.value,...(preset?.vertices?{vertices:preset.vertices}:{})}:action.value==="interpolate"?{diameter_m:radius.valueAsNumber}:{})}});
      const path=`tasks/${s.task}/production`;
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
            if(r?.target)result.append(node("p",action.selectedOptions[0].textContent+" · "+fmt(r.target.pixels)+
              " 格，其中本对原有值 "+fmt(r.target.valid)+" 格、原缺测 "+fmt(r.target.missing)+" 格。","prod-gap"));
            if(r)result.append(node("p",(r.target?"风险掩膜外框 · ":"本对替换范围 · ")+blocks(r.core)),node("p","定位范围 · "+blocks(r.locate)),
              node("p",`原像另扩 ${r.margin} 像元 · 沿用其余 ${r.reused.length} 对，重算整幅融合。`),
              node("p",`原对匹配和格网化耗时 ${fmt(r.previous_seconds,1)} 秒。新方法和裁窗会改变用时。`,"muted"));
          }else{
          result.replaceChildren(node("h4",p.title),
            ...(dom?[node("p",action.selectedOptions[0].textContent+" · "+step.selectedOptions[0].textContent)]:[]),
            node("p","可能变化 · "+blocks(r.affected)),node("p","支撑外扩 "+fmt(r.halo)+" 格"),
            node("p",`重算 ${r.recompute} / ${r.blocks} 块 · 预留 ${fmt(p.budget.estimated_bytes/1024**3,2)} GiB`),
            node("p",`处理步骤约 ${fmt(r.estimated_seconds,1)} 秒。按父版步骤及重算比例粗估，另需复核原始输入。`,"muted"));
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
          if(!q.runnable)throw Error(q.blockers.join("。"));
          ready={hash:q.hash,options};start.disabled=false;
          notify("黄色虚线为用户范围，粉色为可能影响范围。请核对方法后再确认。");
          controls.scrollIntoView({block:"nearest"});
        }catch(err){
          if(!alive()||id!==ticket)return;
          result.replaceChildren(node("p",err.message,"error"));
          if(rematch&&!snap.rematch&&action.value!=="baseline"&&err.rematch_issue?.baseline){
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
        start.disabled=true;plan.disabled=true;s.starting=true;
        try{
          const run=await api(path,"POST",ready);
          if(valid(s))window.resultView.close();
          if(current?.id===s.task)await window.productionUI.showRun(run.id);
        }catch(e){
          if(alive()){reset();result.textContent=e.message;}
          else if(current?.id===s.task)fail(e);
        }finally{s.starting=false;}
      };
    }
    s.clearRepair=()=>{
      if(!s.revisionWindow&&!s.impactWindow&&!s.seamShape)return;
      if(s.drawingSeam){s.drawingSeam=false;s.pickHook=null;}
      s.seamShape=null;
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
