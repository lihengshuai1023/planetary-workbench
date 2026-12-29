"use strict";
// 模板只记录处理方法。输入和已检查的计划只属于本任务，任何改动都要重新核对。
window.createPipelineEditor=({request,button,option,formatArgs,getInputs,getRuns,register,activate,refreshInputs,started,notice})=>{
  const el=k=>$("pipeline-"+k),visible=()=>!el("editor").hidden;
  const clone=o=>JSON.parse(JSON.stringify(o));
  const blank=()=>({title:"",steps:[]});
  let task,available=[],templates=[],recipe=blank(),definitions=[],id="",version=0;
  let index=-1,preview=null,modified=false,busy=false,ticket=0,editVersion=0;
  let lastRemoval=null,writing=null;
  let origin=null,items=[];
  const editor=el("editor"),review=el("review");
  const manage=el("manage"),actions=el("actions"),defaultHelp=el("help").textContent;
  function templateActions(open){
    actions.hidden=!open;
    manage.setAttribute("aria-expanded",String(open));
  }
  manage.onclick=()=>templateActions(actions.hidden);
  editor.addEventListener("keydown",e=>{
    if(e.key!=="Escape"||actions.hidden||e.isComposing)return;
    e.preventDefault();templateActions(false);manage.focus();
  });
  actions.addEventListener("click",e=>{
    if(!e.target.closest("button"))return;
    templateActions(false);manage.focus({preventScroll:true});
  },true);
  const files=window.createPipelineInputs({root:el("inputs"),request,button,changed:()=>{
    change(false);scope.history(getRuns());
  },refreshInputs,
    quickRun:()=>{if(valid(ticket)&&id&&!modified&&!$("cmd-browser").hidden)run(true,true);}});
  function focusField(key){
    const field=el("param-"+key);
    if(!field)return false;
    const search=el("fields").querySelector('.pf-search input');
    if(search?.value){search.value="";search.oninput();}
    const group=field.closest("details");
    if(group)group.open=true;
    field.focus();field.scrollIntoView({block:"center",inline:"nearest"});
    return true;
  }
  const diagram=window.createPipelineDiagram({button,option,focusField,
    read:()=>({recipe,definitions,index,modified,n:files.ids().length,scope:scope.snapshot()}),
    restore:(original,i,defs,dirty,selection)=>{
      recipe=original;index=i;definitions=defs;modified=dirty;
      restoreSelection(selection);
    },
    select:i=>{index=i;scope.switchIndex();redraw();},
    order:selectOrder,
    bind:(i,key,source)=>{
      index=i;
      const step=recipe.steps[i];
      if(step.name==="matchcrater"&&key==="DETECTIONS")delete step.params.CSV_DIR;
      delete step.params[key];step.bindings[key]=source;
      change();redraw();
    }
  });
  const valid=t=>t===ticket&&visible()&&current?.id===task;
  function note(text="",error=false){
    el("note").textContent=text;el("note").classList.toggle("error",error);
    if(diagram.active())diagram.showNote(text,error);
  }
  function dedicated(wanted){
    return definitions.findIndex((def,i)=>def?.controlOnly&&(!wanted||wanted.includes(i)));
  }
  function guidance(i){
    return "第 "+(i+1)+" 步 "+recipe.steps[i].name+" 需在「控制网」中单独核对";
  }
  const locked=()=>busy||!!writing||files.busy();
  const scope=window.createPipelineScope({
    read:()=>({steps:recipe.steps,index,definitions,ids:files.ids(),recipe}),
    changed:()=>change(false),
    check:i=>{index=i;change(false);redraw();run(false);}
  });
  function controls(){
    const disabled=locked();
    const blankCatalog=!available.length&&!recipe.steps.length;
    editor.inert=disabled;diagram.lock(disabled);
    el("list").inert=disabled;
    el("graph").disabled=disabled||blankCatalog;
    el("search").disabled=!available.length;
    el("command").disabled=!el("command").value;
    const wanted=scope.update();
    const quickIssue=blankCatalog?"未接入可运行命令，可先「导入并添加」文件。":
      !recipe.steps.length?"添加可运行的步骤后，才能导入并运行。":
      recipe.steps.some((s,i)=>!definitions[i]?.runnable)?"含不可用步骤，当前仅能导入并添加。":
      wanted?"要导入并运行，请将执行范围切回「全部步骤」。":"";
    files.setQuickAllowed(!quickIssue&&!!id&&!modified,quickIssue);
    el("new").disabled=disabled;
    const controlOnly=dedicated(null)>=0;
    el("save").disabled=disabled||!recipe.steps.length||controlOnly;
    el("help").textContent=blankCatalog?"暂无可运行命令。请在「基础配置」接入科研工具，或在「自定义」添加程序。":
      controlOnly?"含控制网专用步骤，不能保存为通用模板。可用「模板操作 → 导出流程」保留 JSON。":defaultHelp;
    el("copy").hidden=el("delete").hidden=!id;
    el("discard").hidden=!modified;
    manage.disabled=disabled||(!id&&!modified&&!recipe.steps.length);
    if(manage.disabled)templateActions(false);
    el("undo-remove").hidden=!lastRemoval;
    el("discard").textContent=id?"放弃更改":"丢弃草稿";
    el("state").textContent=modified?(id?"更改未保存":"未保存草稿"):id?"已保存":"新流程";
    el("add").disabled=disabled||!el("command").value||recipe.steps.length>=32;
    el("add").title=recipe.steps.length>=32?"一个流程最多 32 步":"将命令添加到流程末尾";
    el("insert").hidden=index<0||index===recipe.steps.length-1;
    el("insert").disabled=el("add").disabled;
    $("pwf-export").disabled=disabled||!recipe.steps.length;
    el("preview").disabled=disabled||files.pending()||!recipe.steps.length||wanted?.length===0;
    el("queue").disabled=el("start").disabled=disabled||files.pending()||!preview;
    el("up").disabled=index<=0;
    el("down").disabled=index===recipe.steps.length-1;
    el("save").textContent=modified&&id?"保存流程更改":"保存流程";
    const steps=recipe.steps.length,issue=files.issue();
    el("next").textContent=dedicated(wanted)>=0?(steps===1?"":"不依赖控制网的步骤可单独检查。"):
      blankCatalog?"也可以先查看内置模板，或导入已有流程文件。":
      !steps&&!el("command").value?"请修改或清空命令搜索。":
      !steps?"选择命令后点击「添加步骤」，也可以从命令库点击「加入流程」。":
      !recipe.title.trim()?"请填写流程名称。点击步骤可调参，点击 × 可移除。":
      wanted?.length===0?"请勾选步骤，或将执行范围切回「全部步骤」。":
      issue?issue:
      preview?"检查通过。可运行或加入计算队列，输出可在「运行记录」查看。":
      wanted?"仅执行所选步骤及必要的上游依赖。请先检查，核对复用与补跑清单。":
      files.pending()?"请确认本次输入，或关闭输入选择后继续。":
      "点击步骤调参，点击 × 移除。"+(files.ids().length?"核对输入和输出后点击「检查流程」。":"选择或导入影像后，点击「检查流程」再运行。");
    const cases=Object.keys(recipe.cases||{}).length,variables=Object.keys(recipe.variables||{}).length;
    const conditions=recipe.steps.filter(s=>s.when).length;
    $("pwf-variables").textContent="变量与条件"+(variables||cases||conditions?
      " · "+[variables&&variables+" 项",cases&&cases+" 景",conditions&&conditions+" 条件"].filter(Boolean).join(" / "):"");
  }
  function lock(value){
    busy=value;files.setBusy(value);controls();
  }
  function change(structure=true){
    editVersion++;
    if(structure){
      lastRemoval=null;
      const dirty=!!(id||recipe.title.trim()||recipe.steps.length||recipe.variables||recipe.cases);
      if(dirty!==modified){modified=dirty;list();}
    }
    preview=null;review.hidden=true;review.querySelector("div").replaceChildren();
    const uses=kind=>s=>Object.values(s.bindings).some(b=>b.kind===kind);
    const each=recipe.steps.some(uses("each")),group=recipe.steps.findIndex(uses("group"));
    const count=files.ids().length,n=recipe.steps.length,wanted=scope.indices();
    const models=window.pipelinePorts.modelInputs(recipe.steps,count).size;
    const batch=(count-models)+" 景"+(models?"（另 "+models+" 份半径模型）":"");
    const summary=wanted?"输入 "+batch+" · 已选 "+wanted.length+" / "+n+" 步，检查时核对上游":
      count===models&&each?"请导入或选择影像 · "+n+" 步":group>0?
      batch+" × "+group+" 步，再整组执行 "+(n-group)+" 步":each?"逐景执行 · "+batch+" × "+n+" 步":"整组执行 · "+batch+" · "+n+" 步";
    const special=dedicated(wanted);
    if(special>=0)note(guidance(special));
    else if(files.issue())note("本次输入待调整",true);
    else note(files.pending()?"请先确认或取消输入选择，再检查流程。":n?summary+
      (modified?" · 流程未保存":""):available.length?"请先添加处理命令":"0 步");
    controls();scope.display();
    if(diagram.active())diagram.refresh();
  }
  function hide(){
    lastRemoval=null;
    diagram.close(true,true);
    ticket++;
    if(visible()){
      if(files.busy())files.reset(getInputs(),files.ids());
      editor.hidden=el("bar").hidden=true;
      lock(false);preview=null;
    }
    list();
  }
  function list(){
    const root=el("list");root.replaceChildren();
    const item=(name,caption,active,fn,action,remove)=>{
      const row=node("div",undefined,"pipeline-entry");
      const b=button("",fn,"pipeline-open");
      b.append(node("strong",name),node("small",caption));
      b.title="编辑「"+name+"」 · "+caption;b.setAttribute("aria-current",String(active));
      row.append(b);
      if(!active){
        const clear=button(action,remove,"pipeline-clear");
        clear.title=action+"「"+name+"」";clear.setAttribute("aria-label",clear.title);
        row.append(clear);
      }
      root.append(row);
    };
    const summary=steps=>steps.length+" 步 · "+(steps.map(s=>s.name).join(" → ")||"尚未添加命令");
    if(modified)item(recipe.title.trim()||"未命名流程",(id?"修改未保存":"草稿")+" · "+summary(recipe.steps),
      visible(),resume,id?"放弃更改":"丢弃草稿",discard);
    for(const t of templates){
      if(modified&&t.id===id)continue;
      item(t.recipe.title,summary(t.recipe.steps),visible()&&id===t.id,
        ()=>{if(id===t.id)resume();else open(t);},"删除",()=>removeTemplate(t));
    }
    if(!root.children.length)root.append(node("p",available.length?"新建流程，或在可运行的命令中点击「加入流程」。":"暂无已保存的流程。","muted"));
  }
  function commands(){
    const q=el("search").value.trim().toLowerCase(),combo=el("command");
    const matches=available.filter(o=>[o.name,o.title,o.engine,o.brief,o.category].join(" ").toLowerCase().includes(q));
    const score=o=>o.name===q?0:o.name.startsWith(q)?1:o.name.includes(q)?2:3;
    matches.sort((a,b)=>score(a)-score(b));
    combo.replaceChildren(...matches.map(o=>option(o.name,(o.engine==="custom"?"自定义":o.engine||"ISIS")+" · "+o.name+(o.title?" · "+o.title:""))));
    if(!matches.length)combo.add(option("",available.length?"没有匹配的可运行命令":"请先接入可运行的命令"));
    controls();
  }
  function redraw(){
    const steps=recipe.steps;
    el("steps").replaceChildren();
    steps.forEach((step,i)=>{
      const chip=node("div",undefined,"pipeline-step");
      const b=button("",()=>{
        if(index!==i){index=i;scope.switchIndex();redraw();}
        el("heading").scrollIntoView({block:"nearest"});
      });
      b.append(node("span",String(i+1)),node("strong",step.name));
      b.title=definitions[i]?.title||step.name;
      b.setAttribute("aria-pressed",String(i===index));
      const remove=button("×",()=>removeStep(i),"pipeline-unlink");
      remove.title="移除第 "+(i+1)+" 步 · "+step.name;
      remove.setAttribute("aria-label",remove.title);
      chip.append(b,remove);scope.decorate(chip,i,step,definitions[i]);el("steps").append(chip);
    });
    const def=definitions[index],s=steps[index];
    el("current").hidden=!s;el("steps").hidden=!s;
    el("fields").replaceChildren();
    if(s){
      el("heading").textContent="第 "+(index+1)+" 步 · "+s.name;
      el("description").textContent=(def?.title||def?.brief||"")+(s.when?"　·　执行条件 "+s.when:"");
      if(!def?.controlOnly)window.drawPipelineFields({root:el("fields"),definition:def,step:s,index,steps,definitions,button,option,
        changed:()=>change()});
    }
    exchange.repair(s,def);
    list();controls();scope.display();diagram.refresh(true);
  }
  function selectOrder(order,next){
    // 重排时按原步骤身份更新引用，不能将连接静默指向另一个命令。
    const positions=new Map(order.map((n,i)=>[n,i]));
    const lost=[];
    for(const i of order){
      for(const [key,b] of Object.entries(recipe.steps[i].bindings)){
        if(b.step==null)continue;
        if(!positions.has(b.step))lost.push("第 "+(i+1)+" 步 "+recipe.steps[i].name+" · "+key);
        else if(positions.get(b.step)>=positions.get(i)){
          note("这一步依赖前面的成果，请先修改输入来源再移动。",true);return;
        }
      }
    }
    if(lost.length&&!confirm("移除后，以下步骤需要重新选择输入。\n"+lost.join("\n")+"\n\n仍要移除这一步吗？"))return;
    const cancelled=diagram.topologyChanged();scope.remap(order);
    recipe.steps=order.map(i=>recipe.steps[i]);definitions=order.map(i=>definitions[i]);
    for(const s of recipe.steps)for(const [key,b] of Object.entries(s.bindings)){
      if(b.step==null)continue;
      if(positions.has(b.step))b.step=positions.get(b.step);
      else delete s.bindings[key];
    }
    index=next;change();redraw();
    if(lost.length)note("已移除步骤。请重新设置下游输入，再检查流程。",true);
    if(cancelled)diagram.showNote(cancelled);
    return true;
  }
  function removeStep(i){
    if(locked()||!recipe.steps[i])return;
    const order=recipe.steps.map((_,j)=>j).filter(j=>j!==i);
    const next=i===index?Math.min(i,order.length-1):order.indexOf(index);
    // 流程图已有自己的撤销栈。列表只保留最近一次移除前的步骤和全部输入连线。
    const before=diagram.active()?null:{steps:clone(recipe.steps),definitions,index,modified,scope:scope.snapshot()};
    if(selectOrder(order,next)&&before){
      lastRemoval=before;
      el("undo-remove").title="恢复第 "+(i+1)+" 步 "+before.steps[i].name+"、参数和输入连接";
      controls();
    }
  }
  function restoreSelection(selection){
    scope.restore(selection);
    change(false);redraw();scope.history(getRuns());
  }
  el("undo-remove").onclick=()=>{
    if(!lastRemoval||locked())return;
    recipe.steps=lastRemoval.steps;
    ({definitions,index,modified}=lastRemoval);
    const selection=lastRemoval.scope;
    lastRemoval=null;restoreSelection(selection);
    note("已恢复步骤、参数和输入连接。运行前请重新检查流程。");
  };
  function move(delta){
    const order=recipe.steps.map((_,i)=>i),next=index+delta;
    if(next>=0&&next<order.length){
      order.splice(next,0,...order.splice(index,1));selectOrder(order,next);
    }
  }
  function enter(){
    templateActions(false);
    activate();editor.hidden=el("bar").hidden=false;
    el("title").value=recipe.title;el("search").value="";
    commands();change(false);redraw();
  }
  function resume(){
    if(locked()||visible())return;
    enter();
    if(recipe.steps.some((s,i)=>!definitions[i]))readDefinitions();
  }
  async function readDefinitions(){
    const t=ticket,loaded=new Map();
    lock(true);note("正在读取各步骤的参数…");
    try{
      for(const s of recipe.steps)if(!loaded.has(s.name)){
        if(!valid(t))return;
        loaded.set(s.name,await request("detail/"+encodeURIComponent(s.name)).catch(()=>null));
      }
      if(!valid(t))return;
      definitions=recipe.steps.map(s=>{
        const def=pipelineDefinition(loaded.get(s.name));
        if(def?.runnable||!exchange.controlOnly(s.name))return def;
        return {...def,name:s.name,runnable:false,parameters:[],controlOnly:true,
          reason:s.name==="jigsaw"?"联合平差需要已保存的量测版本。只能带入适用参数，不能在流程中直接运行。":
            "此步骤不能在流程中直接运行，请到控制网核对量测和版本。"};
      });
      redraw();change(false);
      const missing=recipe.steps.filter((s,i)=>!definitions[i]?.runnable&&!definitions[i]?.controlOnly);
      if(missing.length&&dedicated(scope.indices())<0)note("请在基础配置中检查或移除不可用命令 · "+missing.map(s=>s.name).join("、"),true);
    }finally{if(valid(t))lock(false);}
  }
  async function open(row=null,ids=[],confirmed=false,source=null,chosen=null){
    if(locked()||!confirmed&&modified&&!confirm("放弃当前未保存的流程更改？"))return false;
    origin=source;scope.reset(chosen);
    exchange.origin(origin);
    recipe=row?clone(row.recipe):blank();id=row?.id||"";version=row?.version||0;
    modified=!!row&&!id;
    definitions=[];index=recipe.steps.length?0:-1;
    files.reset(getInputs(),ids);enter();
    if(!row){el("title").focus();return true;}
    const t=ticket;
    await readDefinitions();
    if(!valid(t))return false;
    scope.history(getRuns());
    return true;
  }
  // 命令库的单次联网选择不能成为流程默认值。旧流程显式 WEB=no 仍可回看。
  function pipelineDefinition(def){
    if(!def?.parameters?.some(p=>p.single_command_only))return def;
    return {...def,parameters:def.parameters.map(p=>p.single_command_only?
      {...p,blocked:"流程仅使用本地 SPICE",disabled:true,offline_only:true}:p)};
  }
  function insert(def,params={},pos=recipe.steps.length){
    def=pipelineDefinition(def);
    if(recipe.steps.length>=32){note("一个流程最多 32 步。",true);return false;}
    const s=window.newPipelineStep(def,pos,recipe.steps.slice(0,pos),definitions.slice(0,pos));
    for(const p of def.parameters){
      if(!p.blocked&&["value","output","file","directory"].includes(p.mode)&&params[p.name])s.params[p.name]=params[p.name];
    }
    if(s.params.CSV_DIR)delete s.bindings.DETECTIONS;
    const middle=pos<recipe.steps.length;
    if(middle)for(const old of recipe.steps)for(const ref of Object.values(old.bindings)){
      if(ref.step>=pos)ref.step++;
    }
    const order=recipe.steps.map((_,i)=>i);order.splice(pos,0,-1);
    const cancelled=diagram.topologyChanged();scope.remap(order);
    recipe.steps.splice(pos,0,s);definitions.splice(pos,0,def);index=pos;
    change();redraw();
    if(middle)note("已插入第 "+(pos+1)+" 步，后续原有连线已保留。如需使用新输出，请在下一步或流程图中接入。");
    if(cancelled)diagram.showNote(cancelled);
    return true;
  }
  function locateError(message){
    if(/流程名称|同名流程/.test(message)){el("title").focus();return;}
    const match=message.match(/^第\s*(\d+)\s*步\s*·|^(?:第\s*\d+\s*景\s*·\s*|整组\s*·\s*)?(\d+)\.\s*[a-z][a-z0-9_]*\s*·/);
    if(!match)return;
    const i=Number(match[1]||match[2])-1;
    if(!recipe.steps[i])return;
    if(i!==index)scope.freezeSelection();
    index=i;redraw();
    const labels=new Set(message.slice(match[0].length).match(/[a-zA-Z_][a-zA-Z0-9_]*/g));
    const fields=definitions[i]?.parameters||[];
    for(const key of labels)if(focusField(key))return;
    if(message.includes("输出")){
      const out=fields.filter(p=>p.mode==="output"&&!p.blocked);
      if(out.length===1&&focusField(out[0].name))return;
    }
    el("heading").scrollIntoView({block:"nearest"});
  }
  async function action(fn){
    if(locked())return;
    const t=ticket;lock(true);
    try{await fn(()=>valid(t));}
    catch(error){
      if(valid(t)){
        lock(false);change(false);locateError(error.message);note(error.message,true);
      }
    }
    finally{if(valid(t))lock(false);}
  }
  function reconcile(rows,write){
    if(write?.removed)return rows.filter(r=>r.id!==write.removed);
    const row=write?.row;
    if(!row||rows.some(r=>r.id===row.id&&r.version>=row.version))return rows;
    return [row,...rows.filter(r=>r.id!==row.id)];
  }
  function save(){
    if(!visible()||task!==current?.id)return;
    action(async live=>{
      note("正在保存流程…");
      // 切换模块会结束预览，但同一任务的模板写入仍要接收编号和版本。
      const write=writing={};
      try{
        const row=await request("pipelines/save",{id,version,recipe});
        if(write!==writing||task!==current?.id)return;
        write.row=row;
        id=row.id;version=row.version;modified=false;lastRemoval=null;
        recipe.title=el("title").value=row.recipe.title;
        templates=reconcile(templates,write);
        list();change(false);note("流程已保存 · 可换一批输入再次运行");
      }catch(error){
        if(live())throw error;
        if(write===writing&&task===current?.id)status("流程未保存 · "+error.message,true);
      }finally{
        if(write===writing){writing=null;if(!live())controls();}
      }
    });
  }
  function reviewPlan(data){
    const box=review.querySelector("div");
    box.replaceChildren();
    if(data.model_inputs?.length)box.append(node("p","只作半径模型，不参与逐景处理及汇总 · "+
      data.model_inputs.map(i=>"第 "+(i+1)+" 份 "+data.inputs[i]).join("、"),"muted"));
    if(data.unused_inputs?.length)box.append(node("p","所选步骤未使用第 "+data.unused_inputs.map(i=>i+1).join("、")+" 份输入。","muted"));
    if(data.skipped?.length){
      const skipped=node("details");
      skipped.append(node("summary","按条件跳过 "+data.skipped.length+" 次，查看原因"),
        node("pre",data.skipped.map(s=>(data.per_scene&&s.batch?data.inputs[s.batch-1]:"整组")+
          " · 第 "+s.step_no+" 步 · 未满足 "+s.when).join("\n")));
      box.append(skipped);
    }
    const absent=Object.keys(recipe.cases||{}).filter(name=>!data.inputs.includes(name));
    if(absent.length)box.append(node("p","本批次未使用 "+absent.length+" 景的专用设置 · "+absent.slice(0,5).join("、"),"pwf-warning"));
    for(const [i,s] of data.steps.entries()){
      const d=node("details");d.open=data.steps.length===1;
      const role=s.role==="reuse"?"复用已核验成果":s.role==="dependency"?"需补跑上游":s.role==="selected"?"已选":"";
      d.append(node("summary",(i+1)+" / "+data.steps.length+"　"+s.label+(role?" · "+role:"")+
        (data.per_scene&&s.batch&&data.inputs[s.batch-1]?" · "+data.inputs[s.batch-1]:"")));
      if(s.reuse_run)d.append(node("p","来源运行 · "+s.reuse_run,"muted"));
      d.append(node("pre",[...s.sources.map(f=>f.local+" ← "+f.source),
        ...s.argvs.map(formatArgs),"输出 · "+(s.outputs.join("、")||"修改后的副本或命令日志")].join("\n")));
      box.append(d);
    }
    review.hidden=false;review.open=true;box.scrollTop=0;
  }
  function payload(){
    const body={recipe,ids:files.ids()},wanted=scope.indices();
    if(wanted)body.steps=wanted;
    return body;
  }
  function run(start,automatic=false){
    if(files.pending())return;
    const special=dedicated(scope.indices());
    if(!start&&!locked()&&special>=0){
      if(diagram.active())return note(guidance(special));
      if(index!==special){scope.freezeSelection();index=special;redraw();}
      note(guidance(index));exchange.focusRepair();return;
    }
    action(async live=>{
      const body=payload(),snapshot=JSON.stringify(body);
      if(automatic&&body.steps)return;
      if(body.steps&&!body.steps.length)throw Error("请选择要执行的步骤。");
      if(!start||automatic){
        note("正在检查命令和输入…");
        const checked=editVersion;
        const result=await request("pipelines/preview",body);
        if(!live())return;
        if(checked!==editVersion||files.pending()||snapshot!==JSON.stringify(payload())){
          change(false);note("输入或流程已变化，旧检查已失效。请核对输入后重新检查。",true);return;
        }
        const extra=result.steps.filter(r=>r.role==="dependency").length;
        const reuse=result.steps.filter(r=>r.role==="reuse").length;
        preview={snapshot,token:result.token,extra};reviewPlan(result);
        note("共 "+result.steps.length+" 次调用"+(result.skipped?.length?" · 条件跳过 "+result.skipped.length+" 次":"")+" · 输入 "+humanBytes(result.bytes)+
          (body.steps?" · 复用 "+reuse+" 次 · 需补跑 "+extra+" 次上游 · 选步运行不自动登记":
            " · 全部成功后保存各步成果，核实的最终影像自动加入本地输入，不改变勾选"));
        if(!start||$("cmd-browser").hidden)return;
      }
      if(preview?.snapshot!==snapshot)throw Error("输入或流程已更改，请重新检查。");
      if(!confirmExtra())return;
      note("正在提交流程…");
      const job=await request("pipelines/start",{...body,token:preview.token});
      if(!live())return;
      change(false);started(job);
    });
  }
  el("graph").onclick=()=>{lastRemoval=null;controls();diagram.open();};
  el("new").onclick=()=>open();
  el("search").oninput=commands;
  el("search").onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing)el("add").click();};
  el("title").oninput=()=>{recipe.title=el("title").value;change();list();};
  function addAt(pos){return action(async live=>{
    const name=el("command").value;
    if(!name)return;
    note("正在读取 "+name+" 的参数…");
    const def=await request("detail/"+encodeURIComponent(name));
    if(!live())return;
    if(!def.runnable)throw Error(def.reason||"此命令暂不可用");
    insert(def,{},pos);
  });}
  el("add").onclick=()=>addAt(recipe.steps.length);
  el("insert").onclick=()=>addAt(index+1);
  el("up").onclick=()=>move(-1);el("down").onclick=()=>move(1);
  el("save").onclick=save;
  function copyTitle(title,rows=templates){
    const base=title.slice(0,54).trimEnd()+" 副本";
    let n=1,next=base;
    while(rows.some(t=>t.recipe.title===next))next=base+" "+(++n);
    return next;
  }
  el("copy").onclick=()=>{
    id="";version=0;
    recipe.title=el("title").value=copyTitle(recipe.title);
    change();list();el("title").select();note("请确认副本名称，点击「保存流程」完成另存。");
  };
  function clearRecipe(){
    origin=null;exchange.origin(null);scope.reset();
    lastRemoval=null;
    recipe=blank();id="";version=0;modified=false;definitions=[];index=-1;
    files.reset(getInputs());
    el("title").value="";
    change(false);redraw();
  }
  function report(text,error=false){
    if(visible())note(text,error);
    else notice(text,error);
  }
  async function discard(){
    if(locked()||!modified)return;
    const saved=templates.find(t=>t.id===id);
    const title=recipe.title.trim()||"未命名流程";
    const prompt=saved?"放弃「"+title+"」的更改并恢复已保存的模板？":
      "丢弃草稿「"+title+"」和其中的 "+recipe.steps.length+" 个步骤？";
    if(!confirm(prompt+"\n输入文件、运行记录和已有成果都会保留。"))return;
    if(saved){
      await open(saved,files.ids(),true);
    }else{
      clearRecipe();report("已丢弃草稿，可以重新添加命令。");
    }
  }
  async function removeTemplate(row){
    if(!row||locked())return;
    const key=row.id,title=row.recipe.title,owner=task;
    const warning=key===id&&modified?"当前未保存的更改也会丢失。":"";
    if(!confirm("从所有任务的「我的流程」中删除模板「"+title+"」？\n"+warning+
                "输入文件、运行记录和已有成果都会保留。"))return;
    const write=writing={};controls();
    try{
      await request("pipelines/remove",{id:key,version:key===id?version:row.version});
      if(write!==writing||owner!==current?.id)return;
      write.removed=key;
      templates=reconcile(templates,write);
      // 从侧栏删除另一个模板时，正在编辑的草稿、输入顺序和已检查方案不受影响。
      if(key===id)clearRecipe();
      else list();
      report("已删除模板「"+title+"」");
    }catch(error){
      if(write===writing&&owner===current?.id)report(error.message,true);
    }finally{
      if(write===writing){writing=null;controls();}
    }
  }
  el("discard").onclick=discard;
  el("delete").onclick=()=>removeTemplate(templates.find(t=>t.id===id));
  const confirmExtra=()=>!preview?.extra||confirm("所选步骤还需要补跑 "+preview.extra+" 次上游调用。已列在检查结果中，确认一并执行吗？");
  el("queue").onclick=()=>{
    const body=payload();
    if(!preview||JSON.stringify(body)!==preview.snapshot){note("请按当前输入和步骤重新检查流程。",true);return;}
    if(confirmExtra())window.computeUI.add("pipeline",{...body,token:preview.token});
  };
  el("preview").onclick=()=>run(false);el("start").onclick=()=>run(true);
  function refreshFiles(){
    files.reset(getInputs(),files.ids());change(false);
  }
  function refreshTemplate(rows){
    if(!id||writing)return;
    const latest=rows.find(t=>t.id===id);
    if(latest?.version===version)return;
    // 模板跨任务共享。不能把旧参数标为已保存，也不能把本地选步和输入套在新版上。
    if(modified||files.ids().length||scope.indices()){
      origin={caption:(latest?"原模板已更新":"原模板已删除")+"，已保留当前配置为独立草稿。"};
      if(rows.some(t=>t.recipe.title===recipe.title))recipe.title=copyTitle(recipe.title,rows);
      id="";version=0;modified=true;
    }else{
      origin=null;scope.reset();definitions=[];
      recipe=latest?clone(latest.recipe):blank();id=latest?.id||"";version=latest?.version||0;
      index=recipe.steps.length?0:-1;
    }
    lastRemoval=null;exchange.origin(origin);el("title").value=recipe.title;
  }
  const exchange=window.createPipelineExchange({
    request,button,option,register,notice,locked,open,
    read:()=>({recipe,definitions,origin,items,index,task}),
    inputNames:()=>{
      const names=new Map(getInputs().map(r=>[r.id,r.path.split("/").pop()]));
      return files.ids().map(id=>names.get(id)).filter(Boolean);
    },
    applyVariables:updated=>{recipe=updated;change();redraw();},
    replace:step=>{
      recipe.steps[index]=step;definitions[index]=null;change();redraw();readDefinitions();
    }
  });
  return {visible,hide,refreshFiles,close:exchange.close,
    refreshAvailable:()=>files.refreshAvailable(getInputs()),
    inputIDs:()=>task===current?.id?files.available():[],
    history:runs=>{if(visible())scope.history(runs);},
    unsaved:()=>task===current?.id&&(modified||exchange.unsaved()),
    resumeCurrent({allowBlank=false}={}){
      if(task===current?.id&&(allowBlank||modified||id))resume();
    },
    reopen(){
      enter();
      if(recipe.steps.length)readDefinitions();
    },
    writing:()=>writing,
    reset(owner,catalog,saved,write){
      diagram.close(true,true);
      if(task!==owner){
        writing=null;
        scope.reset();origin=null;exchange.reset();
        recipe=blank();id="";version=0;index=-1;modified=false;definitions=[];
        files.reset(getInputs());
        el("title").value="";el("steps").replaceChildren();el("fields").replaceChildren();
        controls();
      }else{
        // 目录读取和写入并行时，旧目录不能覆盖刚收到的版本。
        saved=reconcile(saved,write);
        refreshTemplate(saved);refreshFiles();
      }
      task=owner;items=catalog;available=items.filter(o=>o.runnable&&o.engine!=="workflow");templates=saved;list();
    },
    reuse(run){
      const recipe=clone(run.recipe);
      if(templates.some(t=>t.recipe.title===recipe.title))recipe.title=copyTitle(recipe.title);
      return open({recipe},run.input_ids,false,null,run.requested_steps);
    },
    appendHint(){
      const title=recipe.title.trim()||"未命名流程";
      return (modified||id?"追加到「"+title+"」的第 "+(recipe.steps.length+1)+" 步":"用当前命令和参数新建流程")+
             "。可以继续添加步骤，检查后再运行。";
    },
    canAppend(){
      if(locked()){notice("请等待当前流程操作结束后再添加命令。",true);return false;}
      if(recipe.steps.length>=32){notice("当前流程已有 32 步，请移除步骤或新建流程。",true);return false;}
      return true;
    },
    append(def,params){
      enter();
      if(!insert(def,params))return;
      // 仅将首步唯一明确选择的影像带入本批次。后续步骤按绑定读取，不改写已有输入。
      const inputs=def.parameters.filter(p=>p.mode==="input"&&!p.blocked);
      const selected=inputs.length===1&&inputs[0].required&&params[inputs[0].name];
      if(!index&&def.name==="spiceinit"&&params.FROM&&!files.ids().length&&!files.pending()){
        const ids=[params.FROM];
        const step=recipe.steps[index];
        step.bindings.FROM={kind:"each"};
        if(params.MODEL&&params.MODEL!==params.FROM){
          ids.push(params.MODEL);
          step.bindings.MODEL={kind:"input",index:1};
        }
        files.reset(getInputs(),ids);change(false);redraw();
      }else if(!index&&selected&&!files.ids().length&&!files.pending()){
        files.reset(getInputs(),[].concat(selected));change(false);
      }
      const prior=Object.values(recipe.steps[index].bindings).some(b=>b.step!=null);
      const scope=files.ids().length?"本次输入 "+files.ids().length+" 景":"请选择本次输入";
      note("已添加第 "+(index+1)+" 步 "+def.name+" · "+(prior?"已关联前面步骤的输出，":"")+scope+"。检查流程后再运行。");
      if(!recipe.title.trim())el("title").focus();
    }
  };
};
