"use strict";
// 各入口共用条件、数量预览和勾选操作。只在点确认时提交，不改动未确认的勾选。
window.imagePicker=(()=>{
  const button=(label,fn,cls)=>{
    const b=node("button",label,cls);b.type="button";b.onclick=fn;return b;
  };
  const range=(key,label,max)=>[
    ["min_"+key,label+" ≥","number",max],["max_"+key,label+" ≤","number",max]
  ];
  const keyword=["q","影像 ID 或文件路径","search",4096];
  const common=[
    ["sensor","仪器",{lroc_nac:"LROC NAC",shadowcam:"ShadowCam"}],
    ["start","观测开始日期 UTC","date"],["end","观测结束日期 UTC","date"],
    ...range("resolution","分辨率 m/px")
  ];
  const localFields=[keyword,...common,
    ["extension","文件格式",{img:"IMG",cub:"CUB",tif:"TIFF / GeoTIFF",jp2:"JP2",fits:"FITS"}],
    ["level","产品级别",{EDR:"EDR 原始影像",CDR:"CDR 定标影像"}],
    ["availability","文件状态",availabilityLabels],...range("size","大小 MiB")];
  function emptyDate(input){
    if(input.value!==""||input.validity.badInput)return false;
    // WebKit 清空日期后有时仍将字段标成 :invalid，阻止整个表单提交。
    // 仅刷新已经有效的空字段，保留半个日期、必填及自定义错误。
    if(input.validity.valid&&input.matches?.(":invalid"))input.setCustomValidity("");
    return true;
  }
  function readFields(form){
    const values={};
    for(const c of form.elements){
      if(!c.name||c.disabled||c.value.trim()==="")continue;
      values[c.name]=c.type==="number"?c.valueAsNumber:c.value.trim();
    }
    return values;
  }
  function open({title,fields,initial={},preview,apply,filterOnly,more,validate,unit="景",note="",valid=()=>true,selected=0,selectionKey,actionLabel}){
    const owner=current.id,dialog=node("dialog",undefined,"image-picker"),form=node("form");
    dialog.id="image-picker";dialog.setAttribute("aria-label",title);
    const head=node("div",undefined,"panel-heading"),grid=node("div",undefined,"ip-grid");
    const close=button("取消",()=>dialog.close()),reset=button("清空条件",()=>{
      for(const c of grid.querySelectorAll("input,select"))c.value="";
      schedule();
    });
    head.append(node("h2",title),close);
    let commonFields=grid,extra,moreFields,moreLabel;
    if(more){
      commonFields=node("div","","ip-common");
      extra=node("details");moreLabel=node("summary");
      moreFields=node("div","","ip-other");
      extra.append(moreLabel,moreFields);
      extra.ontoggle=()=>{
        if(extra.open&&dialog.open&&extra.contains(document.activeElement))
          extra.scrollIntoView({block:"nearest"});
      };
      grid.classList.add("ip-sections");
      grid.append(commonFields,extra);
    }
    for(const [name,label,kind,max] of fields){
      const field=node("label",label),options=typeof kind==="object";
      const input=node(options?"select":"input");
      input.name=name;input.id="ip-"+name;
      if(options){
        input.add(new Option("不限",""));
        for(const [value,text] of Object.entries(kind))if(value&&value!=="all")input.add(new Option(text,value));
      }else{
        input.type=kind;
        if(kind==="number"){
          input.min=0;input.step="any";if(max!=null)input.max=max;
          input.placeholder="不限";
        }else if(kind==="search"){input.maxLength=max??200;input.placeholder="输入关键词";field.className="ip-query";}
      }
      input.value=initial[name]??"";
      if(options&&input.selectedIndex<0)input.selectedIndex=0;
      input.dataset.label=label;
      if(kind==="date"){
        const date=node("span","","ip-date");
        date.append(input);field.append(date);
      }else field.append(input);
      if(more?.names.includes(name)){
        moreFields.append(field);
        if(input.value)extra.open=true;
      }else commonFields.append(field);
    }
    const count=node("strong"),line=node("div",undefined,"button-row ip-actions");
    count.id="ip-count";count.setAttribute("role","status");
    const operation=node("select");operation.id="ip-operation";operation.setAttribute("aria-label","如何处理原有勾选");
    operation.add(new Option("保留原勾选，追加匹配","add"));
    operation.add(new Option("仅选匹配，替换原勾选","replace"));
    operation.add(new Option("取消匹配项的勾选","remove"));
    operation.hidden=!selected;
    const submit=node("button","全选匹配",filterOnly?"":"primary");submit.id="ip-apply";submit.type="submit";
    const detail=node("p",(filterOnly?"":"多项条件同时满足才会选中。空白表示不限，缺少对应数据的影像会被排除。")+note,"muted");
    line.append(reset,node("span",undefined,"spacer"));
    let filter;
    if(filterOnly){
      // The first submit button is also the safe default for Enter in a field.
      filter=node("button","只筛选列表","primary");filter.id="ip-filter";filter.type="submit";
      filter.title="按条件筛选全部已加载结果，保留现有勾选";
      line.append(filter);
    }
    line.append(operation,submit);
    form.append(head,detail,grid,count,line);dialog.append(form);document.body.append(dialog);
    let ticket=0,timer,submitting=false,active=null;
    const live=()=>dialog.open&&current?.id===owner&&valid();
    function message(text,error=false){
      count.textContent=text;count.classList.toggle("error",error);
    }
    function controls(){
      const n=active?.data.matched||0;
      const label={replace:"仅选匹配",add:selected?"追加匹配":"全选匹配",remove:"取消匹配"}[operation.value];
      submit.textContent=(n&&actionLabel?.(active.data,operation.value))||label+(n?"（"+n+" "+unit+"）":"");
      submit.disabled=!n||submitting;
      if(filter)filter.disabled=submit.disabled;
    }
    function schedule(notice=""){
      if(submitting)return;
      active=null;controls();clearTimeout(timer);
      const id=++ticket;
      for(const input of grid.querySelectorAll("input[type=date]"))
        input.parentElement.classList.toggle("ip-empty",emptyDate(input));
      if(more){
        const applied=Array.from(moreFields.querySelectorAll("input,select")).filter(c=>c.value!=="").length;
        moreLabel.textContent=more.label+(applied?" · 已设 "+applied+" 项":"");
      }
      for(const c of grid.querySelectorAll("[aria-invalid]")){
        c.removeAttribute("aria-invalid");c.removeAttribute("aria-describedby");
      }
      const invalid=(c,text)=>{
        c.setAttribute("aria-invalid","true");c.setAttribute("aria-describedby",count.id);
        if(extra?.contains(c))extra.open=true;
        message(text,true);
      };
      for(const c of grid.querySelectorAll("input")){
        if(!c.validity.valid)return invalid(c,"请检查"+c.dataset.label+(c.type==="number"?
          (c.max?"，应在 "+c.min+" 到 "+c.max+" 之间":"，应为非负数"):"")+"。");
        const end=c.name==="start"?"end":c.name.startsWith("min_")?"max_"+c.name.slice(4):"";
        const other=end&&form.elements.namedItem(end);
        if(other&&c.value&&other.value&&c.valueAsNumber>other.valueAsNumber)
          return invalid(c,c.name==="start"?"观测开始日期不能晚于结束日期。":c.dataset.label.replace(/\s*≥$/,"")+" 的下限不能大于上限。");
      }
      const values=readFields(form);
      const issue=validate?.(values);
      if(issue)return invalid(form.elements.namedItem(issue.field),issue.message);
      message(notice+"正在统计匹配项…");
      timer=setTimeout(async()=>{
        try{
          if(!dialog.open||id!==ticket)return;
          if(!live())throw Error("当前任务或列表已切换，请关闭后重选。");
          const data=await preview(values);
          if(!dialog.open||id!==ticket)return;
          if(!live())throw Error("当前任务或列表已切换，请关闭后重选。");
          if(data.selection_key){
            if(!notice&&selectionKey&&selectionKey!==data.selection_key)notice="原勾选已变化，请核对。";
            selectionKey=data.selection_key;
            selected=data.selected_count;
            operation.hidden=!selected;
            if(!selected)operation.value="add";
          }
          active={values,data};
          // WebKit 的系统日期输入可能按月/日/年排列，确认前给出无歧义的实际 UTC 区间。
          const {start,end}=values;
          const period=start&&end?(start===end?start:start+" 至 "+end):start?start+" 起":end?"截至 "+end:"";
          message(notice+"匹配 "+data.matched+" "+unit+(period?" · UTC "+period:"")+(selected?" · 原已选 "+selected+" "+unit:"")+
            (!data.matched?" · 请放宽条件，原勾选保持不变":""));
          controls();
        }catch(e){if(dialog.open&&id===ticket)message(e.message,true);}
      },130);
    }
    grid.oninput=grid.onchange=()=>schedule();
    operation.onchange=controls;
    form.onsubmit=async e=>{
      e.preventDefault();
      if(!active||submitting||!active.data.matched)return;
      if(!live())return message("列表已变化，请关闭后重新选择。",true);
      if(JSON.stringify(readFields(form))!==JSON.stringify(active.values)){schedule();return;}
      const browsing=filterOnly&&(!e.submitter||e.submitter===filter);
      submitting=true;form.inert=true;controls();message(browsing?"正在筛选列表…":"正在更新勾选…");
      try{
        if(browsing)await filterOnly(active.values);
        else await apply(active.values,operation.value,active.data);
        dialog.close();
      }catch(err){
        // 冲突后留在原窗口，只重做预览。即使数量相同也必须再次确认。
        if(!browsing&&active.data.matched_key&&err.status===409&&live()){
          submitting=false;
          schedule(err.message+" ");
        }else message(err.message,true);
      }finally{submitting=false;form.inert=false;controls();}
    };
    dialog.oncancel=e=>{if(submitting)e.preventDefault();};
    dialog.onclose=()=>{clearTimeout(timer);ticket++;dialog.remove();};
    dialog.showModal();grid.querySelector("input,select")?.focus();schedule();
  }
  function localParams({q="",...conditions}){return {q,conditions};}
  function localPreview(values){
    return api("tasks/"+current.id+"/catalog-match","POST",{operation:"count",filters:localParams(values)});
  }
  function combine(previous,matches,operation,max){
    // “仅选匹配”改变集合，也要保留双方共有影像的左右片及处理顺序。
    const matched=operation==="replace"?new Set(matches):null;
    const ids=new Set(matched?previous.filter(id=>matched.has(id)):previous);
    for(const id of matches)operation==="remove"?ids.delete(id):ids.add(id);
    if(max&&ids.size>max)throw Error("本次会选中 "+ids.size+" 景，最多支持 "+max+" 景。请缩小范围或分批选择，原勾选已保留。");
    return [...ids];
  }
  // 处理、控制网、命令、流程的选择都只在本次列表生效，不覆盖本地目录。
  function inputs({title,items,chosen,change,max,query="",valid,note="",selectionLabel}){
    const previous=[...chosen];
    open({title,fields:localFields,initial:{q:query},selected:previous.length,valid,
      actionLabel:(data,op)=>{
        const n=combine(previous,data.ids,op).length;
        const next=selectionLabel?.(n);
        if(next)return next;
        if(!previous.length)return "";
        if(op==="replace")return "仅选匹配（"+n+" 景）";
        const delta=Math.abs(n-previous.length);
        if(!delta)return op==="add"?"已全部选中":"没有已选的匹配项";
        return (op==="add"?"追加 ":"移除 ")+delta+" 景 · 共 "+n+" 景";
      },
      note:" 仅调整本次输入，保留已选影像的相对顺序。"+(max?"单次最多 "+max+" 景。":"")+note,
      async preview(values){
        const set=new Set((await localPreview(values)).ids);
        const ids=items.filter(f=>set.has(f.id)).map(f=>f.id);
        return {matched:ids.length,ids};
      },
      apply:(_,op,data)=>change(combine(previous,data.ids,op,max))});
  }
  // 下载文件与成果列表已经完整载入，只比较各入口实际提供的字段。
  function checklist({title,items,changed,valid,unit="个文件"}){
    const rows=items.filter(r=>!r.box.disabled);
    const options=key=>Object.fromEntries([...new Set(rows.map(r=>r[key]).filter(Boolean))].sort().map(s=>[s,s]));
    const fields=[["q","文件名称或影像编号","search"]];
    for(const [key,label] of [["kind","类型"],["state","状态"],["format","文件格式"]]){
      if(rows.some(r=>r[key]))fields.push([key,label,options(key)]);
    }
    if(rows.some(r=>Number.isFinite(r.size)))fields.push(...range("size","大小 MiB"));
    if(rows.some(r=>Number.isFinite(r.coverage)))fields.push(...range("coverage","覆盖率 %",100));
    const previous=rows.filter(r=>r.box.checked);
    open({title,fields,unit,selected:previous.length,valid:()=>rows.every(r=>r.box.isConnected&&!r.box.disabled)&&(!valid||valid()),
      preview(v){
        const ids=rows.filter(r=>(!v.q||String(r.name||"").toLowerCase().includes(v.q.toLowerCase()))&&
          ["kind","state","format"].every(k=>!v[k]||v[k]===r[k])&&
          (v.min_size==null||Number.isFinite(r.size)&&r.size/1048576>=v.min_size)&&
          (v.max_size==null||Number.isFinite(r.size)&&r.size/1048576<=v.max_size)&&
          (v.min_coverage==null||Number.isFinite(r.coverage)&&r.coverage>=v.min_coverage)&&
          (v.max_coverage==null||Number.isFinite(r.coverage)&&r.coverage<=v.max_coverage));
        return {matched:ids.length,ids};
      },apply:(_,op,data)=>{
        const next=new Set(combine(previous,data.ids,op));
        for(const row of rows)row.box.checked=next.has(row);
        changed();
      }});
  }
  return {open,emptyDate,localFields,common,range,localParams,localPreview,combine,inputs,checklist};
})();
