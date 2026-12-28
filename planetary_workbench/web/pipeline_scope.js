"use strict";
// 选步只属于本次运行。编辑拓扑、切换模板后不沿用旧序号。
window.createPipelineScope=({read,changed,check})=>{
  const mode=$("ps-mode"),picks=new Set();
  let lastRun=null;
  const sameSettings=(a,b)=>["variables","cases"].every(k=>JSON.stringify(a?.[k]||{})===JSON.stringify(b?.[k]||{}));
  const range=(steps,index)=>{
    if(mode.value==="all")return null;
    return steps.map((_,i)=>i).filter(i=>mode.value==="one"?i===index:
      mode.value==="from"?i>=index:mode.value==="to"?i<=index:picks.has(i));
  };
  function reset(chosen=null){
    mode.value=chosen?.length?"picked":"all";picks.clear();
    for(const i of chosen||[])picks.add(i);
    lastRun=null;
  }
  function update(){
    const {steps,index}=read(),wanted=range(steps,index);
    $("ps-toolbar").hidden=!steps.length;
    $("ps-clear").hidden=!picks.size;
    $("ps-tally").textContent=(wanted?wanted.length+" / ":"")+steps.length+" 步"+
      (lastRun?" · 上次运行状态":"");
    const root=$("pipeline-steps");
    Array.from(root.children).forEach((chip,i)=>{
      chip.querySelector("input").checked=picks.has(i);
      chip.classList.toggle("ps-picked",!!wanted?.includes(i));
    });
    const label=!wanted?"全部步骤":wanted.length===1?"第 "+(wanted[0]+1)+" 步":
      wanted.length?"所选 "+wanted.length+" 步":"请勾选步骤";
    $("pipeline-preview").textContent=wanted?"检查"+(wanted.length?label:"所选步骤"):"检查流程";
    $("pipeline-start").textContent=wanted?"运行"+(wanted.length?label:"所选步骤"):"运行流程";
    return wanted;
  }
  function resetSelection(){
    // 与逐项取消最后一个勾选一致，恢复全部应由用户明确切换范围。
    picks.clear();mode.value="picked";changed();
  }
  mode.onchange=()=>{
    if(mode.value!=="picked")picks.clear();
    changed();
  };
  $("ps-clear").onclick=resetSelection;
  function decorate(chip,i,step,def){
    const pick=node("input");pick.type="checkbox";
    pick.setAttribute("aria-label","勾选第 "+(i+1)+" 步 "+step.name);
    pick.onchange=()=>{
      if(pick.checked)picks.add(i);else picks.delete(i);
      mode.value="picked";changed();
    };
    const main=chip.firstElementChild;
    const title=node("small",step.when?"条件 · "+step.when:def?.title||def?.brief||"","muted");
    if(step.when)main.title+=" · "+step.when;
    main.append(title);
    const upstream=Array.from(new Set(Object.values(step.bindings).filter(b=>b.step!=null).map(b=>b.step+1)));
    const hint=upstream.length?"来自第 "+upstream.join("、")+" 步":
      Object.values(step.bindings).some(b=>b.kind==="each")?"逐景输入":"本次输入";
    const single=node("button","单步","ps-one");
    single.title="仅检查第 "+(i+1)+" 步及必要上游，核对后再运行";
    single.setAttribute("aria-label",single.title);
    single.onclick=()=>{mode.value="one";picks.clear();check(i);};
    const state=node("span","","ps-status");
    chip.prepend(pick);
    chip.insertBefore(node("small",hint,"ps-from muted"),chip.lastChild);
    chip.insertBefore(state,chip.lastChild);
    chip.insertBefore(single,chip.lastChild);
  }
  // 状态来自上次匹配的运行记录。只用作显示，运行前仍由后端核验文件和上游指纹。
  function display(){
    const {steps,ids,definitions,recipe}=read(),run=lastRun;
    const stale=new Set(),stats=steps.map(()=>({n:0,ok:0,reused:0}));
    if(run){
      const done=run.status==="succeeded"?run.step_count:(run.completed_steps??Math.max(0,run.step-1));
      const inputsChanged=JSON.stringify(ids)!==JSON.stringify(run.input_ids)||!sameSettings(recipe,run.recipe);
      for(const row of run.skipped||[]){
        const stat=stats[row.step_no-1];
        if(stat)stat.skipped=(stat.skipped||0)+1;
      }
      const numbered=run.step_numbers||run.step_names.map(n=>Number(n.match(/(\d+)\. /)?.[1]));
      for(const [k,num] of numbered.entries()){
        const item=stats[num-1];
        if(!item)continue;
        ++item.n;
        if(k<done){
          ++item.ok;
          if(k<(run.reused_steps||0)||run.step_roles?.[k]==="reuse")++item.reused;
        }else if(k+1===run.step)item.status=run.status;
      }
      for(const [i,s] of steps.entries()){
        if(inputsChanged||JSON.stringify(s)!==JSON.stringify(run.recipe.steps[i])||
           Object.values(s.bindings).some(b=>stale.has(b.step)))stale.add(i);
      }
    }
    $("pipeline-steps").querySelectorAll(".ps-status").forEach((badge,i)=>{
      const stat=stats[i],def=definitions[i];
      if(!stat)return;
      let value="未执行",kind="";
      if(def?.controlOnly){value="转控制网";kind="warn";}
      else if(!def?.runnable){value="待接入";kind="warn";}
      else if(stale.has(i)){value="需重查";kind="warn";}
      else if(stat.skipped&&!stat.n){value="按条件跳过";}
      else if(stat.n&&stat.n===stat.ok){
        value=stat.reused===stat.n?"已复用":"已完成";kind="ok";
      }else if(stat.status==="running"){value="执行中";kind="live";}
      else if(stat.status==="failed"){value="执行失败";kind="error";}
      else if(["interrupted","cancelled","paused"].includes(stat.status)){value="已停止";kind="warn";}
      else if(stat.ok){value="部分完成";kind="warn";}
      else if(run&&stat.n&&["queued","running"].includes(run.status)){value="等待执行";}
      badge.className="ps-status "+kind;
      badge.textContent=value+(stat.n>1&&!stale.has(i)?" "+stat.ok+"/"+stat.n:"");
      if(stat.n&&stat.skipped&&!stale.has(i))badge.textContent+=" · 跳过 "+stat.skipped;
      badge.title=def?.reason||((run?.id?"运行 "+run.id+" · ":"")+badge.textContent);
    });
    update();
  }
  return {
    update,decorate,reset,display,
    remap(order){
      // 只保留原先选中的步骤，新增步骤不自动加入。移除最后一个选中项后仍为空选。
      const {steps,index}=read(),wanted=range(steps,index);
      reset();
      if(wanted&&order.length){
        mode.value="picked";
        order.forEach((old,i)=>{if(wanted.includes(old))picks.add(i);});
      }
    },
    // 撤销会还原原来的拓扑，空勾选和相对当前位置的范围也要原样恢复。
    snapshot:()=>({mode:mode.value,picks:[...picks]}),
    restore(saved){
      reset(saved.picks);
      mode.value=saved.mode;
    },
    freezeSelection(){
      if(!["one","from","to"].includes(mode.value))return;
      const {steps,index}=read(),wanted=range(steps,index);
      picks.clear();
      for(const i of wanted)picks.add(i);
      mode.value="picked";
    },
    indices(){const {steps,index}=read();return range(steps,index);},
    switchIndex(){if(["one","from","to"].includes(mode.value))changed();},
    history(runs){
      const {steps,ids,recipe}=read();
      const match=runs.find(r=>r.engine==="pipeline"&&r.recipe&&
        sameSettings(recipe,r.recipe)&&
        JSON.stringify(ids)===JSON.stringify(r.input_ids)&&
        JSON.stringify(steps)===JSON.stringify(r.recipe.steps));
      if(match)lastRun=match;
      else if(lastRun)lastRun=runs.find(r=>r.id===lastRun.id)||null;
      display();
    }
  };
};
