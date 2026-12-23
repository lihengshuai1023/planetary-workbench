"use strict";
// 模板只记录处理方法。输入和已检查的计划只属于本任务，任何改动都要重新核对。
window.createPipelineEditor=({request,button,option,formatArgs,getInputs,activate,refreshInputs,started})=>{
  const el=k=>$("pipeline-"+k),visible=()=>!el("editor").hidden;
  const clone=o=>JSON.parse(JSON.stringify(o));
  const blank=()=>({title:"",steps:[]});
  let task,available=[],templates=[],recipe=blank(),definitions=[],id="",version=0;
  let index=-1,preview=null,modified=false,busy=false,ticket=0;
  const editor=el("editor"),review=el("review");
  const files=window.createPipelineInputs({root:el("inputs"),request,button,changed:()=>change(false),refreshInputs,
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
    read:()=>({recipe,definitions,index,modified,n:files.ids().length}),
    restore:(original,i,defs,dirty)=>{
      recipe=original;index=i;definitions=defs;modified=dirty;
      change(false);redraw();
    },
    select:i=>{index=i;redraw();},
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
  function controls(){
    const disabled=busy||files.busy();
    editor.inert=disabled;diagram.lock(disabled);
    el("graph").disabled=disabled;
    files.setQuickAllowed(!!id&&!modified&&recipe.steps.every((s,i)=>definitions[i]?.runnable));
    el("new").disabled=disabled;
    el("save").disabled=disabled||!recipe.steps.length;
    el("copy").hidden=el("delete").hidden=!id;
    el("add").disabled=busy||!el("command").value||recipe.steps.length>=32;
    el("preview").disabled=disabled||files.pending()||!recipe.steps.length;
    el("queue").disabled=el("start").disabled=disabled||files.pending()||!preview;
    el("up").disabled=index<=0;
    el("down").disabled=index===recipe.steps.length-1;
    el("save").textContent=modified&&id?"保存更改":"保存流程";
  }
  function lock(value){
    busy=value;files.setBusy(value);controls();
  }
  function change(structure=true){
    if(structure&&!modified){modified=true;list();}
    preview=null;review.hidden=true;review.querySelector("div").replaceChildren();
    const uses=kind=>s=>Object.values(s.bindings).some(b=>b.kind===kind);
    const each=recipe.steps.some(uses("each")),group=recipe.steps.findIndex(uses("group"));
    const count=files.ids().length,n=recipe.steps.length;
    const scope=!count&&each?"请导入或选择影像 · "+n+" 步":group>0?
      count+" 景 × "+group+" 步，再整组执行 "+(n-group)+" 步":each?"逐景执行 · "+count+" 景 × "+n+" 步":"整组执行 · "+count+" 景 · "+n+" 步";
    note(files.pending()?"请先确认或取消输入选择，再检查流程。":n?scope+
      (modified?" · 流程未保存":""):"请先添加处理命令");
    controls();
    if(diagram.active())diagram.refresh();
  }
  function hide(){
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
    const item=(name,caption,active,fn)=>{
      const b=button("",fn);
      b.append(node("strong",name),node("small",caption));
      b.title=name;b.setAttribute("aria-current",String(active));root.append(b);
    };
    if(modified)item(recipe.title||"新建流程","继续编辑 · 尚未保存",visible(),()=>resume());
    for(const t of templates){
      const steps=t.recipe.steps;
      item(t.recipe.title,steps.length+" 步 · "+steps.map(s=>s.name).join(" → "),
        visible()&&id===t.id&&!modified,()=>{if(t.id!==id||!visible()||modified)open(t);});
    }
    if(!root.children.length)root.append(node("p","保存后可在不同任务中复用。","muted"));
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
      const b=button("",()=>{index=i;redraw();});
      b.append(node("span",String(i+1)),node("strong",step.name));
      b.title=definitions[i]?.title||step.name;
      b.setAttribute("aria-pressed",String(i===index));
      el("steps").append(b);
    });
    const def=definitions[index],s=steps[index];
    el("current").hidden=!s;el("steps").hidden=!s;
    el("fields").replaceChildren();
    if(s){
      el("heading").textContent="第 "+(index+1)+" 步 · "+s.name;
      el("description").textContent=def?.title||def?.brief||"";
      window.drawPipelineFields({root:el("fields"),definition:def,step:s,index,steps,definitions,button,option,
        changed:()=>change()});
    }
    list();controls();diagram.refresh(true);
  }
  function selectOrder(order,next){
    // 重排时按原步骤身份更新引用，不能将连接静默指向另一个命令。
    const positions=new Map(order.map((n,i)=>[n,i]));
    let lost=false;
    for(const i of order){
      for(const b of Object.values(recipe.steps[i].bindings)){
        if(b.step==null)continue;
        if(!positions.has(b.step))lost=true;
        else if(positions.get(b.step)>=positions.get(i)){
          note("这一步依赖前面的成果，请先修改输入来源再移动。",true);return;
        }
      }
    }
    if(lost&&!confirm("后续步骤使用了这一步的成果。移除后需要重新选择这些输入，继续移除？"))return;
    recipe.steps=order.map(i=>recipe.steps[i]);definitions=order.map(i=>definitions[i]);
    for(const s of recipe.steps)for(const [key,b] of Object.entries(s.bindings)){
      if(b.step==null)continue;
      if(positions.has(b.step))b.step=positions.get(b.step);
      else delete s.bindings[key];
    }
    index=next;change();redraw();
    if(lost)note("已清除对原步骤的引用，请重新设置后续步骤的输入。",true);
    return true;
  }
  function move(delta){
    const order=recipe.steps.map((_,i)=>i),next=index+delta;
    if(next>=0&&next<order.length){
      order.splice(next,0,...order.splice(index,1));selectOrder(order,next);
    }
  }
  function enter(){
    activate();editor.hidden=el("bar").hidden=false;
    el("title").value=recipe.title;el("search").value="";
    commands();change(false);redraw();
  }
  function resume(){
    if(!busy&&!files.busy())enter();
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
      definitions=recipe.steps.map(s=>loaded.get(s.name));
      redraw();change(false);
      const missing=recipe.steps.filter((s,i)=>!definitions[i]?.runnable);
      if(missing.length)note("请在基础配置中检查或移除不可用命令 · "+missing.map(s=>s.name).join("、"),true);
    }finally{if(valid(t))lock(false);}
  }
  async function open(row=null,ids=[]){
    if(busy||files.busy()||modified&&!confirm("放弃当前未保存的流程更改？"))return;
    recipe=row?clone(row.recipe):blank();id=row?.id||"";version=row?.version||0;
    modified=!!row&&!id;
    definitions=[];index=recipe.steps.length?0:-1;
    files.reset(getInputs(),ids);enter();
    if(!row){el("title").focus();return;}
    await readDefinitions();
  }
  function insert(def,params={}){
    if(recipe.steps.length>=32){note("一个流程最多 32 步。",true);return;}
    const pos=recipe.steps.length;
    const s=window.newPipelineStep(def,pos,recipe.steps,definitions);
    for(const p of def.parameters){
      if(!p.blocked&&["value","output","file","directory"].includes(p.mode)&&params[p.name])s.params[p.name]=params[p.name];
    }
    if(s.params.CSV_DIR)delete s.bindings.DETECTIONS;
    recipe.steps.push(s);definitions.push(def);index=pos;
    change();redraw();
  }
  function locateError(message){
    if(/流程名称|同名流程/.test(message)){el("title").focus();return;}
    const match=message.match(/^第\s*(\d+)\s*步\s*·|^(?:第\s*\d+\s*景\s*·\s*|整组\s*·\s*)?(\d+)\.\s*[a-z][a-z0-9_]*\s*·/);
    if(!match)return;
    const i=Number(match[1]||match[2])-1;
    if(!recipe.steps[i])return;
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
    if(busy||files.busy())return;
    const t=ticket;lock(true);
    try{await fn(()=>valid(t));}
    catch(error){
      if(valid(t)){
        lock(false);change(false);locateError(error.message);note(error.message,true);
      }
    }
    finally{if(valid(t))lock(false);}
  }
  function save(){
    action(async live=>{
      note("正在保存流程…");
      const row=await request("pipelines/save",{id,version,recipe});
      if(!live())return;
      id=row.id;version=row.version;modified=false;
      recipe.title=el("title").value=row.recipe.title;
      templates=[row,...templates.filter(r=>r.id!==id)];
      list();change(false);note("流程已保存 · 可换一批输入再次运行");
    });
  }
  function reviewPlan(data){
    const box=review.querySelector("div");
    box.replaceChildren();
    for(const [i,s] of data.steps.entries()){
      const d=node("details");d.open=data.steps.length===1;
      d.append(node("summary",(i+1)+" / "+data.steps.length+"　"+s.label));
      d.append(node("pre",[...s.sources.map(f=>f.local+" ← "+f.source),
        ...s.argvs.map(formatArgs),"输出 · "+(s.outputs.join("、")||"修改后的副本或命令日志")].join("\n")));
      box.append(d);
    }
    review.hidden=false;review.open=true;box.scrollTop=0;
  }
  function run(start,automatic=false){
    if(files.pending())return;
    action(async live=>{
      const body={recipe,ids:files.ids()},snapshot=JSON.stringify(body);
      if(!start||automatic){
        note("正在检查命令和输入…");
        const result=await request("pipelines/preview",body);
        if(!live())return;
        preview={snapshot,token:result.token};reviewPlan(result);
        note("共 "+result.steps.length+" 步 · 输入 "+humanBytes(result.bytes)+" · 依次执行，全部成功后保存各步成果");
        if(!start||$("cmd-browser").hidden)return;
      }
      if(preview?.snapshot!==snapshot)throw Error("输入或流程已更改，请重新检查。");
      note("正在提交流程…");
      const job=await request("pipelines/start",{...body,token:preview.token});
      if(!live())return;
      change(false);started(job);
    });
  }
  el("graph").onclick=()=>diagram.open();
  el("new").onclick=()=>open();
  el("search").oninput=commands;
  el("search").onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing)el("add").click();};
  el("title").oninput=()=>{recipe.title=el("title").value;change();list();};
  el("add").onclick=()=>action(async live=>{
    const name=el("command").value;
    if(!name)return;
    note("正在读取 "+name+" 的参数…");
    const def=await request("detail/"+encodeURIComponent(name));
    if(!live())return;
    if(!def.runnable)throw Error(def.reason||"此命令暂不可用");
    insert(def);
  });
  el("up").onclick=()=>move(-1);el("down").onclick=()=>move(1);
  el("remove").onclick=()=>selectOrder(recipe.steps.map((_,i)=>i).filter(i=>i!==index),Math.min(index,recipe.steps.length-2));
  el("save").onclick=save;
  function copyTitle(title){
    const base=title.slice(0,54).trimEnd()+" 副本";
    let n=1,next=base;
    while(templates.some(t=>t.recipe.title===next))next=base+" "+(++n);
    return next;
  }
  el("copy").onclick=()=>{
    id="";version=0;
    recipe.title=el("title").value=copyTitle(recipe.title);
    change();list();el("title").select();note("请确认副本名称，点击「保存流程」完成另存。");
  };
  el("delete").onclick=()=>action(async live=>{
    const title=templates.find(t=>t.id===id)?.recipe.title||recipe.title;
    if(!confirm("删除流程模板「"+title+"」？历史记录、输入文件与已生成成果都会保留。"))return;
    await request("pipelines/remove",{id,version});
    if(!live())return;
    templates=templates.filter(t=>t.id!==id);id="";version=0;modified=false;
    recipe=blank();definitions=[];index=-1;files.reset(getInputs());enter();note("已删除流程模板");
  });
  el("queue").onclick=()=>{
    const body={recipe,ids:files.ids()};
    if(!preview||JSON.stringify(body)!==preview.snapshot){note("请按当前输入和步骤重新检查流程。",true);return;}
    window.computeUI.add("pipeline",{...body,token:preview.token});
  };
  el("preview").onclick=()=>run(false);el("start").onclick=()=>run(true);
  function refreshFiles(){
    files.reset(getInputs(),files.ids());change(false);
  }
  return {visible,hide,refreshFiles,unsaved:()=>modified&&task===current?.id,
    reopen(){
      enter();
      if(recipe.steps.length)readDefinitions();
    },
    reset(owner,items,saved){
      diagram.close(true,true);
      if(task!==owner){
        recipe=blank();id="";version=0;index=-1;modified=false;definitions=[];
        files.reset(getInputs());
      }else refreshFiles();
      task=owner;available=items.filter(o=>o.runnable&&o.engine!=="workflow");templates=saved;list();
    },
    reuse(run){
      const recipe=clone(run.recipe);
      if(templates.some(t=>t.recipe.title===recipe.title))recipe.title=copyTitle(recipe.title);
      return open({recipe},run.input_ids);
    },
    append(def,params){
      enter();insert(def,params);
      note("已加入 "+def.name+"。请核对输入来源并添加本次数据。");
    }
  };
};
