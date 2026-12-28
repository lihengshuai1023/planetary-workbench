"use strict";
// 流程只保存参数和来源关系，实际命令、文件名和参数约束由后端预览复核。
(()=>{
  const runSources={
    ADJUSTMENTS:["bundle_adjust","parallel_bundle_adjust"],
    DETECTIONS:["yolo_crater"],
    FEATURES:["ipfind"]
  };
  const inPlace=new Set(["spiceinit","spicefit","footprintinit","editlab"]);
  function stages(steps){
    const kinds=steps.map(s=>Object.values(s.bindings).map(b=>b.kind));
    const split=kinds.findIndex(row=>row.includes("group"));
    return {split,first:kinds.findIndex(row=>row.includes("each"))};
  }
  // 和 Flow.compile 一致，原输入序号保留，逐景及汇总跳过半径模型。
  function modelInputs(steps,n=256){
    const models=new Set();
    for(const step of steps){
      const b=step.name==="spiceinit"&&step.bindings.MODEL;
      if(b?.kind==="input"&&Number.isInteger(b.index)&&b.index>=0&&b.index<n)models.add(b.index);
    }
    return models;
  }
  function sceneIndex(steps,index){
    for(const pos of [...modelInputs(steps)].sort((a,b)=>a-b))if(pos<=index)index++;
    return index;
  }
  const preset=p=>String(p.preset??"");
  const suffixes=p=>p.suffixes?.length?p.suffixes:p.type==="cube"?[".cub"]:
    (p.filter||"").match(/\.[a-z0-9_]+/ig)||[];
  function accepts(p,file){
    if(p.mode==="input"&&!/\.(cub|img|tiff?|jp2|fits?)$/i.test(file))return false;
    const types=p.multiple&&!p.suffixes?.length?[]:suffixes(p);
    return !types.length||types.some(ext=>file.toLowerCase().endsWith(ext.toLowerCase()));
  }

  // 只建议能根据参数明确推导的文件。特殊工具也可由用户填写产物的确切名称。
  function outputNames(step,definition){
    const names=[],v=step.params;
    if(inPlace.has(step.name))names.push("input-001.cub");
    for(const p of definition?.parameters||[]){
      if(p.mode!=="output"||p.blocked)continue;
      const raw=v[p.name]||preset(p);
      const base=p.type==="cube"?raw.replace(/(\.cub)\+(?:real(?:\+tile)?|tile)$/i,"$1"):raw;
      if(!base)continue;
      if(!p.prefix){
        const ext=(p.suffixes?.[0]||(p.type==="cube"?".cub":""));
        names.push(base.includes(".")?base:base+ext);
        continue;
      }
      switch(step.name){
        case "stereo": case "parallel_stereo":
          names.push(base+(v.CORRELATOR_MODE==="true"?"-F.tif":"-PC.tif"));break;
        case "point2dem":{
          const stem=base+(v.FILTER&&v.FILTER!=="weighted_average"?"-"+v.FILTER:"");
          names.push(stem+"-DEM.tif");
          if(v.ERRORIMAGE==="true")names.push(stem+"-IntersectionErr.tif");
          if(step.bindings.TEXTURES)names.push(stem+"-DRG.tif");
          break;
        }
        case "sfs": names.push(base+"-DEM-final.tif");break;
        case "geodiff": names.push(base+"-diff.tif");break;
        case "corr_eval": names.push(base+"-"+(v.METRIC||"ncc")+".tif");break;
        case "disparitydebug":
          if(v.SAVE_NORM_DIFF==="true")names.push(base+"-norm-diff.tif");
          else if(v.SAVE_NORM==="true")names.push(base+"-norm.tif");
          else names.push(base+"-H.tif",base+"-V.tif");
          break;
        case "pc_align":
          names.push(base+"-transform.txt",base+"-inverse-transform.txt");
          if(v.SAVE_SOURCE==="true")names.push(base+"-trans_source.tif");
          if(v.SAVE_REFERENCE==="true")names.push(base+"-trans_reference.tif");
          break;
        case "point2las": names.push(base+(v.COMPRESSED==="true"?".laz":".las"));break;
        case "point2mesh": names.push(base+".obj",base+".mtl",base+".png");break;
        case "yolo_crater": names.push(base+"-summary.csv");break;
        case "matchcrater": names.push(base+"-summary.csv",base+"-matches.csv",base+"-config.cfg");break;
      }
    }
    return names;
  }
  function outputDefault(definition,p,index){
    if(p.placeholder&&/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(p.placeholder))return p.placeholder;
    const stem="step"+(index+1)+"_"+(p.name==="TO"?definition.name:p.name.toLowerCase());
    return p.prefix?stem:stem+(suffixes(p)[0]||"");
  }
  function connect(step,steps,previous){
    const i=steps.length-1,prior=steps[i],images=prior?.bindings.IMAGES;
    if(!prior)return;
    const bindings=step.bindings;
    // 多景成果按原影像 ID 匹配。前一步使用逐景成果时，下一步也沿用它们。
    if(images&&["all","group"].includes(images.kind)){
      const run={kind:"run",step:i};
      if(["stereo","parallel_stereo"].includes(step.name)&&runSources.ADJUSTMENTS.includes(prior.name)){
        const scene=i=>({...(images.kind==="group"?images:{kind:"input"}),index:sceneIndex(steps,i)});
        bindings.LEFT=scene(0);bindings.RIGHT=scene(1);bindings.ADJUSTMENTS=run;
      }
      if(step.name==="ipmatch"&&prior.name==="ipfind"){
        bindings.IMAGES={...images};bindings.FEATURES=run;
      }
      if(step.name==="matchcrater"&&prior.name==="yolo_crater"){
        bindings.IMAGES={...images};bindings.DETECTIONS=run;
      }
    }
    if(["mapproject","mapproject_single"].includes(step.name)&&prior.name==="point2dem"){
      const clouds=prior.bindings.CLOUDS,stereo=clouds?.kind==="step"?steps[clouds.step]:null;
      const dem=previous.find(file=>file.endsWith("-DEM.tif"));
      if(dem&&["stereo","parallel_stereo"].includes(stereo?.name)&&stereo.bindings.LEFT){
        bindings.IMAGE={...stereo.bindings.LEFT};
        bindings.DEM={kind:"step",step:i,output:dem};
        if(stereo.bindings.ADJUSTMENTS)bindings.ADJUSTMENTS={...stereo.bindings.ADJUSTMENTS};
      }
    }
  }
  window.pipelinePorts={stages,outputNames,accepts,runSources,modelInputs};
  window.newPipelineStep=(definition,index,steps,definitions)=>{
    const step={name:definition.name,params:{},bindings:{}};
    const fields=definition.parameters.filter(p=>!p.blocked);
    for(const p of fields){
      if(p.mode==="value"||p.mode==="output"){
        if(preset(p))step.params[p.name]=preset(p);
        else if(p.required&&p.mode==="output")step.params[p.name]=outputDefault(definition,p,index);
      }
    }
    const inputs=fields.filter(p=>p.mode==="input"&&p.required);
    const previous=index?outputNames(steps[index-1],definitions[index-1]):[];
    const {first,split}=stages(steps);
    const perImage=first>=0&&split<0;
    const pair=inputs.length===2&&inputs.every(p=>!p.multiple&&previous.some(file=>accepts(p,file)));
    for(const [i,p] of inputs.entries()){
      const output=previous.find(file=>accepts(p,file));
      if(p.persistent)continue;
      if(perImage&&output&&(p.multiple||pair)){
        step.bindings[p.name]={kind:"group",step:index-1,output};
        if(!p.multiple)step.bindings[p.name].index=sceneIndex(steps,i);
      }else if(inputs.length===1&&output&&!(p.min_items>1))
        step.bindings[p.name]={kind:"step",step:index-1,output};
      else if(p.multiple)step.bindings[p.name]={kind:"all"};
      else if(inputs.length===1&&split<0)step.bindings[p.name]={kind:"each"};
      else step.bindings[p.name]={kind:"input",index:sceneIndex(steps,i)};
    }
    connect(step,steps,previous);
    return step;
  };

  window.drawPipelineFields=({root,definition,step,index,steps,definitions,changed,button,option})=>{
    root.classList.add("pipeline-fields");
    root.replaceChildren();
    if(!definition){
      root.append(node("p","找不到这一步的命令定义，请检查基础配置或重新选择命令。","error"));
      return;
    }
    const fields=definition.parameters.filter(p=>!p.blocked||p.offline_only&&step.params[p.name]!=null);
    const {first,split}=stages(steps);
    const sources=steps.slice(0,index).map((s,i)=>({
      name:s.name,label:"第 "+(i+1)+" 步 · "+s.name,outputs:outputNames(s,definitions[i])
    }));
    const {bindings,params}=step;
    const result=node("div",undefined,"pf-outputs");
    const refreshOutputs=()=>{
      const files=outputNames(step,definition);
      result.hidden=!files.length;
      result.textContent=files.length?"可供后续步骤选择 · "+files.join("、"):"";
    };
    const clearedOutputs=new Map();
    function setValue(p,raw){
      const value=p.mode==="file"||p.mode==="directory"?raw:raw.trim();
      const old=clearedOutputs.get(p.name)||outputNames(step,definition);
      // 在键入新文件名前先清空输入框时，也保留原有的下游引用。
      if(!value&&p.mode==="output")clearedOutputs.set(p.name,old);
      else clearedOutputs.delete(p.name);
      if(value)params[p.name]=value;
      else delete params[p.name];
      const files=outputNames(step,definition);
      if(old.length===files.length){
        for(const next of steps.slice(index+1)){
          for(const bind of Object.values(next.bindings)){
            if(!["step","group"].includes(bind.kind)||bind.step!==index)continue;
            const match=old.indexOf(bind.output);
            if(match>=0)bind.output=files[match];
          }
        }
      }
      refreshOutputs();
      changed();
    }
    function localPath(p,box){
      const input=node("input"),directory=p.mode==="directory";
      input.dataset.localPath="true";
      input.placeholder=directory?"留空自动查找，或填写目录":"本机配套文件绝对路径";
      input.value=params[p.name]||"";
      input.setAttribute("aria-label",p.name+" 路径");
      input.oninput=()=>setValue(p,input.value);
      const row=node("div",undefined,"cmd-line");
      row.append(input);box.append(row);
      const chooser=window.webkit?.messageHandlers?.chooseDirectory;
      if(chooser){
        const target=$(directory?"cmd-custom-directory":"cmd-custom-aux");
        row.append(button(directory?"选择目录":"选择文件",event=>{
          if(!event.isTrusted)return;
          target.oninput=()=>{
            target.oninput=null;
            if(input.isConnected){input.value=target.value;input.oninput();}
            target.value="";
          };
          chooser.postMessage(target.id);
        }));
      }
      return input;
    }
    function bindingControl(p,box){
      const select=node("select"),extra=node("div",undefined,"pf-detail");
      const name=p.name,runs=runSources[name]||[],attachment=p.mode==="file",run=p.mode==="run";
      select.append(option("",p.required?"请选择输入来源":"未设置"));
      if(attachment)select.append(option("file","本地配套文件"));
      if(p.mode==="input"){
        if(p.multiple)select.append(option("all","全部输入 · 一次传入列表"));
        if(!(p.min_items>1)){
          if(!p.persistent&&(split<0||index<=split))select.append(option("each","逐景处理 · 每次取一景"));
          select.append(option("input","按顺序指定第几景"));
        }
      }
      for(let i=index-1;i>=0&&!p.persistent;i--){
        const source=sources[i];
        if(!run&&first>=0&&i>=first&&(split<0||i<split))
          select.append(option("group:"+i,source.label+(p.multiple?" · 汇总各景成果":" · 指定第几景的成果")));
        if(split>=0&&index>split&&i<split)continue;
        if(p.mode==="input"&&p.min_items>1)continue;
        if(run&&!runs.includes(source.name))continue;
        const perImage=first>=0&&i>=first&&(split<0||i<split);
        select.append(option((run?"run:":"step:")+i,source.label+(perImage?" · 同一景":"")));
      }
      const initial=bindings[name];
      select.value=initial?.step!=null?initial.kind+":"+initial.step:initial?.kind||(attachment&&params[name]?"file":"");
      box.append(select,extra);
      function draw(reset){
        extra.replaceChildren();
        const [kind,number]=select.value.split(":"),i=Number(number);
        const bind=bindings[name];
        if(reset){
          delete bindings[name]; delete params[name];
          if(kind&&kind!=="file")bindings[name]={kind};
        }
        if(kind==="input"||kind==="group"&&!p.multiple){
          const pos=node("input");
          pos.type="number";pos.step="1";pos.min="1";pos.max="256";
          const position=kind==="group"?"成果对应的输入序号":"输入序号";
          if(reset)bindings[name].index=kind==="group"?sceneIndex(steps,0):0;
          pos.value=String(bindings[name].index+1);
          pos.setAttribute("aria-label",name+" "+position);
          const row=node("div",undefined,"pf-position");
          row.append(node("span",position),pos);extra.append(row);
          pos.oninput=()=>{bindings[name].index=Number(pos.value)-1;changed();};
        }
        if(kind==="file")localPath(p,extra);
        else if(kind==="step"||kind==="group"||kind==="run"){
          if(reset)bindings[name].step=i;
          if(kind!=="run"){
            const choices=sources[i].outputs.filter(file=>accepts(p,file));
            const current=bindings[name];
            if(reset)current.output=choices[0]||"";
            const target=node("input");
            target.setAttribute("aria-label",name+" 上游文件名");
            target.placeholder="输入该步骤实际生成的文件名";
            target.maxLength=128;target.value=current.output;
            target.oninput=()=>{current.output=target.value.trim();changed();};
            if(choices.length){
              const pick=node("select");
              pick.setAttribute("aria-label",name+" 选取输出文件");
              for(const file of choices)pick.append(option(file,file));
              pick.append(option("","手动填写文件名"));
              pick.value=choices.includes(current.output)?current.output:"";
              pick.onchange=()=>{
                target.hidden=!!pick.value;
                current.output=target.value=pick.value;
                if(!target.hidden)target.focus();
                changed();
              };
              target.hidden=!!pick.value;
              extra.append(pick);
            }
            extra.append(target);
          }
        }else if(run&&select.options.length===1){
          extra.append(node("small","需在前面添加 "+runs.join(" 或 ")+" 才可选用该成果。","muted"));
        }else if(!reset&&bind&&!kind){
          extra.append(node("small","已选来源不可用，请重新选择。","error"));
        }
        if(reset){refreshOutputs();changed();}
      }
      select.onchange=()=>draw(true);
      draw(false);
      return select;
    }
    function valueControl(p,box,expression=params[p.name]?.includes("${")){
      const choices=p.options?.length?p.options:p.type==="boolean"?["true","false"]:[];
      const numeric=["integer","double","float","real"].includes(p.type);
      const fallback=preset(p)?"建议 · "+p.preset:p.default?"默认 · "+p.default:p.internal_default||(p.required?"请填写":"自动 / 未设置");
      const input=node(choices.length&&!expression?"select":"input");
      const value=params[p.name]||"";
      if(p.offline_only){
        input.replaceChildren(option(value,value+" · 仅限离线"));input.value=value;input.disabled=true;
        box.append(input);return input;
      }
      if(choices.length&&!expression){
        input.append(option("",fallback));
        const labels=new Map((p.option_details||[]).map(o=>[o.value,o.brief]));
        for(const c of choices){
          const hint=p.type==="boolean"?(c==="true"?"是":"否"):labels.get(c);
          input.append(option(c,hint?c+" · "+hint:c));
        }
        if(value&&!choices.includes(value))input.append(option(value,value+" · 选项已变化，请重新选择"));
        input.onchange=()=>setValue(p,input.value);
      }else{
        if(numeric&&!expression){
          input.type="number";input.step=p.type==="integer"?"1":"any";
          if(p.minimum!=null)input.min=p.minimum;
          if(p.maximum!=null)input.max=p.maximum;
        }
        input.placeholder=expression?"例如 ${START} 或 ${END-START+1}":p.placeholder||(p.count?p.count+" 个数，用空格分隔":fallback);
        if(p.mode==="output")input.maxLength=p.prefix?64:128;
        input.oninput=()=>setValue(p,input.value);
      }
      input.value=value;
      box.append(input);
      if(choices.length||numeric){
        const row=node("div",undefined,"cmd-line pf-expression");
        const toggle=button(expression?"固定值":"变量",()=>{
          if(expression&&params[p.name]?.includes("${")){
            if(!confirm("切回固定值将清空此参数的变量表达式，继续吗？"))return;
            setValue(p,"");
          }
          box.replaceChildren();
          const fresh=valueControl(p,box,!expression);
          fresh.id=input.id;fresh.dataset.pipelineParam=p.name;
          if(p.required)fresh.setAttribute("aria-required","true");
          fresh.focus();if(fresh.select)fresh.select();
        });
        toggle.title=expression?"改用固定值":"用 ${变量名} 或整数表达式逐景填值";
        row.append(input,toggle);box.append(row);
      }
      if(p.cube_attributes?.length)box.append(node("small","CUB 可追加 "+p.cube_attributes.join("、")+"，后续连接只用 .cub 文件名。","muted"));
      return input;
    }

    const groups=new Map(),search=node("input"),count=node("span",undefined,"muted");
    const bar=node("div",undefined,"cmd-line pf-search");
    search.type="search";search.placeholder="查找参数名、命令行选项或说明";
    search.setAttribute("aria-label","查找本步参数");
    search.onkeydown=event=>{if(event.key==="Enter")event.preventDefault();};
    const find=button("查找参数",()=>{
      search.hidden=!search.hidden;
      if(search.hidden){search.value="";filter();}
      else search.focus();
      find.setAttribute("aria-expanded",String(!search.hidden));
      find.textContent=search.hidden?"查找参数":"收起查找";
    });
    search.hidden=true;
    find.setAttribute("aria-expanded","false");
    bar.append(find,search,count);
    root.append(bar);
    const files=p=>p.mode!=="value";
    for(const p of [...fields].sort((a,b)=>Number(files(b))-Number(files(a)))){
      const group=files(p)?p.mode==="input"&&!p.required?"可选输入":"输入与输出":p.group||"处理参数";
      if(!groups.has(group)){
        const box=node("details",undefined,"cmd-group"),summary=node("summary",group);
        const number=node("span",undefined,"cmd-group-count");
        summary.append(number);box.append(summary);root.append(box);
        groups.set(group,{box,number,rows:[]});
      }
      const {box,rows}=groups.get(group);
      const row=node("div",undefined,"cmd-field"),label=node("label"),heading=node("span",p.name,"cmd-label");
      if(p.required)heading.append(node("span","*","cmd-required"));
      const hint=p.mode==="output"?(p.prefix?"输出前缀":"输出文件名"):p.multiple&&p.mode==="input"?"输入列表":"";
      if(hint)heading.append(node("small",hint));
      if(suffixes(p).length)heading.append(node("small",suffixes(p).join(" / ")));
      label.append(heading);
      if(p.flag&&p.flag!==p.name)label.append(node("code",p.flag,"cmd-flag"));
      const description=p.mode==="run"?"使用流程中较早的 "+(runSources[p.name]||[]).join(" 或 ")+" 成果，按影像逐一匹配。":p.brief;
      if(description)label.append(node("span",description,"muted"));
      const control=node("div",undefined,"pf-control");
      const input=["input","file","run"].includes(p.mode)?bindingControl(p,control):
        p.mode==="directory"?localPath(p,control):valueControl(p,control);
      input.id="pipeline-param-"+p.name;
      input.dataset.pipelineParam=p.name;
      if(p.required)input.setAttribute("aria-required","true");
      label.htmlFor=input.id;
      row.append(label,control);
      const details=window.commandParameterDocs?.(p);
      if(details)row.append(details);
      box.append(row);
      rows.push({row,text:[p.name,p.flag,p.brief,p.description,p.group,p.options?.join(" ")].join(" ").toLowerCase()});
      if(fields.length<=10||p.required||group==="输入与输出"||params[p.name]||bindings[p.name])box.open=true;
    }
    const empty=node("p","未找到相关参数。","muted");
    root.append(empty,result);
    refreshOutputs();
    if(!fields.length){bar.hidden=true;empty.textContent="这一步没有可调整的参数。";return;}
    const expand=button("展开全部",()=>{
      const anyClosed=[...groups.values()].some(g=>!g.box.hidden&&!g.box.open);
      for(const g of groups.values())if(!g.box.hidden)g.box.open=anyClosed;
    });
    bar.append(expand);
    function update(){
      expand.textContent=[...groups.values()].some(g=>!g.box.hidden&&!g.box.open)?"展开全部":"收起全部";
    }
    function filter(){
      const words=search.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
      let hits=0;
      for(const g of groups.values()){
        let visible=0;
        for(const {row,text} of g.rows){
          row.hidden=words.some(word=>!text.includes(word));
          if(!row.hidden)visible++;
        }
        if(words.length&&!g.filtering)g.open=g.box.open;
        if(words.length)g.box.open=true;
        else if(g.filtering)g.box.open=g.open;
        g.filtering=!!words.length;
        g.box.hidden=!visible;
        g.number.textContent=String(visible);
        hits+=visible;
      }
      count.textContent=hits+" / "+fields.length+" 项";
      empty.hidden=hits>0;
      expand.hidden=!hits;update();
    }
    for(const g of groups.values())g.box.ontoggle=update;
    search.oninput=filter;filter();
  };
})();
