"use strict";
// The diagram is an editor for the existing recipe. It never compiles or starts commands.
(()=>{
  const {stages,outputNames,accepts,runSources,modelInputs}=window.pipelinePorts;
  const inputs=p=>!p.blocked&&["input","file","run"].includes(p.mode);
  const via=(b,steps)=>{
    if(!b)return "未连接";
    if(b.kind==="each")return "原始输入 · 逐景";
    if(b.kind==="all")return "原始输入 · 全部";
    if(b.kind==="input")return "原始输入 · 第 "+(b.index+1)+" 景";
    const label=b.kind==="group"?(b.index==null?"汇总":"第 "+(b.index+1)+" 景"):b.kind==="run"?"按影像对应":"";
    return "第 "+(b.step+1)+" 步 · "+(b.output||steps[b.step]?.name||"未指定")+(label?" · "+label:"");
  };
  function model(steps,defs,n){
    const {split,first}=stages(steps);
    const models=modelInputs(steps,n),scenes=n-models.size;
    const per=first<0?0:split<0?steps.length:split;
    const rows=[],edges=[];
    let unbound=false;
    steps.forEach((s,i)=>{
      const def=defs[i],names=outputNames(s,def),errors=[],labels=[];
      if(!def?.runnable)errors.push({key:"",text:def?.reason||"此命令不可用，请检查基础配置。"});
      const fields=(def?.parameters||[]).filter(inputs);
      for(const p of def?.parameters||[]){
        if(p.mode==="output"&&p.required&&!p.blocked&&!p.preset&&!p.default&&!s.params[p.name])
          errors.push({key:p.name,text:p.name+" · 请填写输出名称"});
      }
      if(s.name==="matchcrater"&&s.bindings.DETECTIONS&&s.params.CSV_DIR)
        errors.push({key:"CSV_DIR",text:"已连接 YOLO 检测，请清空 CSV_DIR 或断开 DETECTIONS。"});
      for(const p of fields){
        const key=p.name,b=s.bindings[key];
        const fail=text=>errors.push({key,text:key+" · "+text});
        if(!b){
          if(p.mode==="file"&&s.params[key])labels.push(key+" ← 本地配套文件");
          else if(p.required)fail("请选择输入来源");
          continue;
        }
        const label=via(b,steps);
        labels.push(key+" ← "+label);
        const source=b.step??-1;
        edges.push({source,target:i,key,label});
        if(source<0)unbound=true;
        if(p.persistent&&b.kind!=="input")fail("请指定原始输入序号或本地文件");
        if(b.step!=null){
          if(!(source>=0&&source<i))fail("只能使用之前的步骤");
          else{
            if(b.kind==="group"&&(source>=split||!per||first>=split||source<first))fail("请从逐景步骤选取成果");
            if(split>=0&&i>=split&&source<split&&b.kind!=="group")fail("进入整组后需汇总或指定某景");
            if(b.kind==="run"){
              if(!(runSources[key]||[]).includes(steps[source].name))fail("来源命令类型不匹配");
            }else if(!b.output||!accepts(p,b.output))fail("请核对上游文件名与类型");
          }
        }
        if(b.kind==="each"&&split>=0&&i>=split)fail("整组阶段不能重新逐景执行");
        if(b.index!=null&&(!Number.isInteger(b.index)||b.index<0||(n&&b.index>=n)))
          fail("输入顺序超出本批范围");
        else if(b.kind==="group"&&models.has(b.index))fail("该输入为半径模型，没有逐景成果");
        if(p.min_items>1&&n>0&&["group","all"].includes(b.kind)&&scenes<p.min_items)
          fail("至少需要 "+p.min_items+" 景输入");
      }
      if(i<per&&(n>1||split>=0)&&!Object.values(s.bindings).some(b=>["each","step","run"].includes(b.kind)))
        errors.push({key:"",text:"这一步会重复处理固定输入，请改为逐景输入或先汇总。"});
      rows.push({name:s.name,outputs:names,errors,labels,
                 phase:i<per?(n?"逐景 × "+scenes:"逐景"):(split===i?"整组汇总":"整组")});
    });
    return {rows,edges,per,split,scenes,missing:unbound&&!n||!!per&&!scenes,calls:per*scenes+steps.length-per};
  }

  // Offer only outputs and source modes known to the same parameter editor.
  function wires(source,target,steps,defs){
    if(target<=source||target<0||!defs[target]?.runnable)return [];
    const known=source<0?[]:outputNames(steps[source],defs[source]),choices=[];
    for(const field of defs[target].parameters.filter(inputs)){
      const key=field.name;
      const add=(name,b,number=false)=>{
        if(field.persistent&&b.kind!=="input")return;
        const variant=steps.slice();
        const step=steps[target];
        variant[target]={...step,bindings:{...step.bindings,[key]:b}};
        const {split,first}=stages(variant);
        if(b.kind==="each"&&split>=0&&target>=split)return;
        if(b.kind==="group"&&(source>=split||first<0||source<first||first>=split))return;
        if(["step","run"].includes(b.kind)&&split>=0&&target>=split&&source<split)return;
        choices.push({key,b,number,label:key+" ← "+name});
      };
      if(source<0){
        if(field.mode!=="input")continue;
        if(field.multiple)add("全部原始输入",{kind:"all"});
        if(!(field.min_items>1)){
          add("逐景原始输入",{kind:"each"});
          add("按序号选原始输入",{kind:"input",index:0},true);
        }
      }else if(field.mode==="run"){
        if((runSources[key]||[]).includes(steps[source].name))
          add(steps[source].name+" 的对应成果",{kind:"run",step:source});
      }else{
        for(const file of known.filter(name=>accepts(field,name))){
          if(!(field.min_items>1))add(file,{kind:"step",step:source,output:file});
          if(field.multiple)add(file+" · 汇总各景",{kind:"group",step:source,output:file});
          else add(file+" · 指定某景",{kind:"group",step:source,output:file,index:0},true);
        }
      }
    }
    return choices;
  }
  window.pipelineDiagramModel={model,wires};

  window.createPipelineDiagram=({read,restore,select,order,bind,button,option,focusField})=>{
    const el=k=>$("pg-"+k),p=k=>$("pipeline-"+k);
    const dialog=el("dialog"),path=el("path"),box=el("nodes"),svg=el("wires");
    const commands=p("builder").querySelector(".pipeline-add-row"),inspector=p("current");
    const stackLimit=80;
    let initial=null,history=[],cursor=0,source=null,drag=null,busy=false,frame=0,lastField=null,lines=[];
    let relocating=false;
    const showNote=(text,error=false)=>{
      el("note").textContent=text;el("note").classList.toggle("error",error);
    };
    function snapshot(){
      const {recipe,index,definitions,modified,scope}=read();
      return {body:JSON.stringify(recipe),index,definitions:definitions.slice(),modified,scope};
    }
    function savePoint(){
      if(relocating||!dialog.open)return;
      const current=snapshot();
      const recent=history[cursor];
      if(!recent||recent.body!==current.body||JSON.stringify(recent.scope)!==JSON.stringify(current.scope)){
        const field=document.activeElement;
        const coalesce=field?.tagName==="INPUT"&&field.type!=="checkbox"&&inspector.contains(field);
        if(cursor>0&&coalesce&&field===lastField&&cursor===history.length-1)history[cursor]=current;
        else{
          history.splice(cursor+1);
          history.push(current);
          if(history.length>stackLimit)history.shift();
          cursor=history.length-1;
        }
        lastField=coalesce?field:null;
      }else{recent.index=current.index;recent.scope=current.scope;}
      el("undo").disabled=cursor===0;el("redo").disabled=cursor===history.length-1;
    }
    function backTo(record){
      relocating=true;lastField=null;source=null;
      try{restore(JSON.parse(record.body),record.index,record.definitions.slice(),record.modified,record.scope);}
      finally{relocating=false;}
    }
    function jump(delta){
      if(busy||!history[cursor+delta])return;
      cursor+=delta;backTo(history[cursor]);refresh(true);showNote(delta<0?"已撤销":"已重做");
    }
    el("undo").onclick=()=>jump(-1);el("redo").onclick=()=>jump(1);
    dialog.onkeydown=e=>{
      if((e.ctrlKey||e.metaKey)&&!e.altKey&&["z","y"].includes(e.key.toLowerCase())&&
         !/INPUT|TEXTAREA|SELECT/.test(e.target.tagName)){
        e.preventDefault();jump(e.shiftKey||e.key.toLowerCase()==="y"?1:-1);
      }
    };
    function open(){
      if(dialog.open||busy)return;
      initial=snapshot();history=[{...initial}];cursor=0;source=null;lastField=null;
      el("add").append(commands);
      el("parameters").append(inspector);
      dialog.showModal();
      refresh(true);
      showNote("点击步骤调参。点「连线」后选择下游步骤，也可拖动序号调整执行顺序。");
      if(!read().recipe.steps.length)p("search").focus();
    }
    function close(keep=true,forced=false){
      if(!dialog.open||busy&&!forced)return;
      if(!keep)backTo(initial);
      const dirty=read().modified;
      dialog.close();source=drag=null;history=[];initial=null;
      p("builder").prepend(commands);p("editor").append(inspector);
      if(frame)cancelAnimationFrame(frame);
      box.replaceChildren();svg.replaceChildren();el("wire").replaceChildren();
      if(!forced){
        p("graph").focus({preventScroll:true});
        p("note").classList.remove("error");
        p("note").textContent=(keep?"已返回流程编辑器":"已恢复打开流程图时的内容")+
          (dirty?" · 修改尚未保存，点击「"+p("save").textContent+"」后可复用。":"");
      }
    }
    el("close").onclick=el("done").onclick=()=>close();
    el("cancel").onclick=()=>close(false);
    dialog.oncancel=event=>{
      event.preventDefault();
      if(source!=null)stopLink();else close();
    };
    function choose(i){
      lastField=null;source=null;select(i);
      showNote("右侧可调整输入和参数。完成编辑后，仍需检查并保存流程。");
    }
    function stopLink(){
      source=null;refresh();showNote("已取消连线");
    }
    function topologyChanged(){
      if(source==null)return;
      source=null;return "步骤顺序已变化，已取消待确认的连线。请重新选择来源。";
    }
    function link(i){
      if(!read().recipe.steps.length){p("search").focus();return;}
      source=i;refresh();
      box.querySelector(".possible .pg-link")?.focus({preventScroll:true});
      showNote("选择标有「接入」的下游步骤，原有输入会在确认后替换。");
    }
    function destination(i){
      if(source==null||source>=i)return;
      select(i);
      showNote("核对输入端和成果后再确认连接。");
      el("wire").querySelector("select")?.focus();
    }

    function panel(steps,defs,index,n){
      const panel=el("wire");
      panel.hidden=source==null;panel.replaceChildren();
      if(panel.hidden)return;
      const title=node("div",undefined,"cmd-line");
      const label=source<0?"原始输入":"第 "+(source+1)+" 步 · "+steps[source].name;
      title.append(node("strong",label),node("span","","spacer"),button("取消连线",stopLink));
      panel.append(title);
      if(index<=source){
        panel.append(node("p","请选择它后面的步骤作为接收端。"));return;
      }
      const options=wires(source,index,steps,defs);
      if(!options.length){
        panel.append(node("p","无法为此步推导可用的输出名或类型。请核对上游输出参数，或在下方的输入来源中指定实际文件。"));
        return;
      }
      const choice=node("select"),number=node("input");
      choice.setAttribute("aria-label","选择连线的输入和成果");choice.id="pg-channel";
      options.forEach((r,i)=>choice.append(option(String(i),r.label)));
      number.type="number";number.step=1;number.min=1;number.max=n||256;number.value="1";
      number.setAttribute("aria-label","输入序号");
      const pos=node("label","从第几景取值");pos.append(number);
      const previous=node("p");
      const connect=button("确认连接",()=>{
        const target=options[+choice.value];
        if(!target||busy)return;
        const b={...target.b};
        if(target.number){
          if(!number.value||!number.reportValidity())return;
          b.index=Number(number.value)-1;
          if(b.kind==="group"&&modelInputs(steps).has(b.index)){
            showNote("该输入为半径模型，没有逐景成果。请选择影像序号。",true);return;
          }
        }
        const key=target.key;
        source=null;lastField=null;
        bind(index,key,b);
        showNote("已连接第 "+(index+1)+" 步的 "+key+"。可以撤销，运行前请重新检查。");
      },"primary");
      connect.id="pg-apply";
      function update(){
        const r=options[+choice.value],step=steps[index];
        pos.hidden=!r.number;
        previous.textContent="第 "+(index+1)+" 步 · "+r.key+" 当前来自 "+
          (r.key==="DETECTIONS"&&step.name==="matchcrater"&&step.params.CSV_DIR?
            "外部 CSV 目录，确认后将清空该目录参数":step.params[r.key]?"本地文件":via(step.bindings[r.key],steps));
        connect.textContent=step.bindings[r.key]||step.params[r.key]||r.key==="DETECTIONS"&&step.params.CSV_DIR?"替换此输入":"确认连接";
      }
      choice.onchange=update;
      panel.append(previous,choice,pos,connect);update();
    }
    function reorder(i,j){
      if(i===j||i<0||j<0||busy)return;
      const indices=read().recipe.steps.map((_,k)=>k);
      indices.splice(j,0,...indices.splice(i,1));
      source=null;lastField=null;
      if(order(indices,j)){
        showNote("执行顺序已更新，已有连线跟随原步骤。");
        refresh(true);
      }
    }
    function stage(i,row,selected,related,last){
      const raw=i===-1,active=source===i,target=source!==null&&i>source;
      const line=node("article",undefined,"pg-step");
      line.dataset.position=String(i);
      if(selected)line.classList.add("selected");
      if(related)line.classList.add("related");
      if(active)line.classList.add("wiring");
      if(target)line.classList.add("possible");
      if(row.errors?.length)line.classList.add("problem");
      const number=node("span",raw?"入":String(i+1),"pg-number");
      const labels=node("div",undefined,"pg-labels");
      labels.append(node("strong",row.name),node("small",row.phase));
      const pick=button("",()=>raw?link(-1):target?destination(i):choose(i),"pg-select");
      pick.setAttribute("aria-pressed",String(selected));
      pick.setAttribute("aria-label",raw?row.name:"第 "+(i+1)+" 步 "+row.name);
      pick.append(number,labels);
      line.append(pick);
      if(target||!last){
        const b=button(active?"取消":target?"接入":"连线",
          ()=>active?stopLink():target?destination(i):link(i),"pg-link");
        b.setAttribute("aria-label",b.textContent+" · "+(raw?"原始输入":"第 "+(i+1)+" 步 "+row.name));
        b.title=target?"将所选步骤的成果连接到这里":"选择此处作为输入来源";
        line.append(b);
      }
      if(row.labels?.length){
        const hint=node("div",row.labels.join("\n"),"pg-ports");
        hint.title=hint.textContent;line.append(hint);
      }
      if(row.outputs?.length){
        const text="产出 · "+row.outputs.join("、");
        const output=node("div",text,"pg-file");output.title=text;line.append(output);
      }
      if(row.errors?.length){
        const warn=node("div",row.errors[0].text,"pg-error");line.append(warn);
      }
      if(!raw){
        number.draggable=true;number.title="拖动步骤，或使用右侧的上移和下移";
        number.ondragstart=e=>{
          if(busy||source!=null){e.preventDefault();return;}
          drag=i;e.dataTransfer.effectAllowed="move";
          e.dataTransfer.setData("text/plain",String(i+1));line.classList.add("moving");
        };
        const clear=()=>{line.classList.remove("target","moving");};
        line.ondragover=e=>{
          if(drag==null||drag===i)return;
          e.preventDefault();e.dataTransfer.dropEffect="move";
          line.classList.add("target");
        };
        line.ondragleave=clear;
        line.ondrop=e=>{
          if(drag==null)return;
          e.preventDefault();clear();const from=drag;drag=null;reorder(from,i);
        };
        line.ondragend=()=>{clear();drag=null;};
      }
      return line;
    }
    function draw(){
      if(!dialog.open)return;
      const w=path.clientWidth,h=path.clientHeight;
      if(!w||!h)return;
      svg.setAttribute("viewBox","0 0 "+w+" "+h);
      svg.replaceChildren();
      const rect=path.getBoundingClientRect(),pos=[...box.children].map(item=>{
        const b=item.getBoundingClientRect();
        return {x:b.left-rect.left,y:b.top-rect.top+Math.min(b.height/2,27)};
      });
      const lanes=[];
      // Long connections occupy outer lanes. Short links to a neighbour stay next to the card.
      for(const line of lines){
        const start=pos[line.source+1],end=pos[line.target+1];
        if(!start||!end)continue;
        let lane=lanes.findIndex(prev=>prev<=line.source);
        if(lane<0)lane=lanes.length;
        lanes[lane]=line.target;
        const dx=Math.max(6,Math.min(start.x,end.x)-14-lane*8);
        const y1=start.y+5,y2=end.y-5;
        const p=document.createElementNS(svg.namespaceURI,"path");
        p.setAttribute("d",`M${start.x},${y1} H${dx+4} q-4,0 -4,4 V${y2-4} q0,4 4,4 H${end.x-2} m-4,-3 l4,3 -4,3`);
        p.setAttribute("class",line.active?"pg-live":"pg-dim");
        svg.append(p);
      }
    }
    function refresh(focus=false){
      if(!dialog.open||relocating)return;
      savePoint();
      const {recipe,definitions,index,n,scope}=read();
      const steps=recipe.steps,diagram=model(steps,definitions,n);
      if(source!=null&&source>=steps.length)source=null;
      el("name").textContent=recipe.title||"新建流程";
      const errors=diagram.rows.reduce((a,r)=>a+r.errors.length,0);
      const labels=[steps.length+" 条命令"];
      const estimate=scope.mode!=="all"||steps.some(step=>step.when);
      const overLimit=diagram.calls>512&&!estimate;
      if(diagram.missing)labels.push("等待选择输入");
      else if(steps.length)labels.push((estimate?"全流程最多 ":"预计执行 ")+diagram.calls+" 次");
      el("stats").textContent=labels.join(" · ");
      el("limit").textContent=overLimit?"超过 512 次，请分批":errors?errors+" 处待核对":"按编号顺序执行";
      el("limit").className=errors||overLimit?"pg-error":"";
      const linked=new Set(),drawn=new Map();
      for(const edge of diagram.edges){
        const active=edge.source===index||edge.target===index;
        if(active)linked.add(edge.source===index?edge.target:edge.source);
        drawn.set(edge.source+"-"+edge.target,{...edge,active});
      }
      lines=[...drawn.values()].sort((a,b)=>a.source-b.source||a.target-b.target);
      const branches=Math.max(0,...steps.map((_,i)=>lines.filter(l=>l.target>=i&&l.source<i).length));
      path.style.setProperty("--pg-offset",Math.min(88,16+8*branches)+"px");
      const phase=n?"已选 "+diagram.scenes+" 景"+(diagram.scenes<n?"，另 "+(n-diagram.scenes)+" 份半径模型":""):"在流程页导入或选择";
      box.replaceChildren(stage(-1,{name:"原始输入",phase},false,linked.has(-1),!steps.length));
      diagram.rows.forEach((r,i)=>box.append(stage(i,r,i===index,linked.has(i),i===steps.length-1)));
      const errorsHere=diagram.rows[index]?.errors||[];
      const issues=el("issues");
      issues.hidden=!errorsHere.length;
      issues.replaceChildren(...errorsHere.map(({text,key})=>
        key?button(text,()=>focusField(key)):node("p",text)));
      el("placeholder").hidden=steps.length>0;
      panel(steps,definitions,index,n);
      if(frame)cancelAnimationFrame(frame);
      frame=requestAnimationFrame(()=>{
        frame=0;draw();
        if(focus&&dialog.open){
          el("editor").scrollTop=0;
          box.querySelector(".selected")?.scrollIntoView({block:"nearest",inline:"nearest"});
        }
      });
      if(overLimit)showNote("预计超过 512 次命令调用，请在流程输入中减小本批景数。",true);
    }
    new ResizeObserver(draw).observe(path);
    function lock(flag){
      busy=flag;
      el("add").inert=el("chain").inert=el("editor").inert=busy;
      for(const k of ["close","cancel","done"])el(k).disabled=busy;
    }
    return {open,close,refresh,lock,showNote,topologyChanged,active:()=>dialog.open};
  };
})();
