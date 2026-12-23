"use strict";
// 各入口共用条件、数量预览和勾选操作。只在点确认时提交，不改动未确认的勾选。
window.imagePicker=(()=>{
  const button=(label,fn,cls)=>{
    const b=node("button",label,cls);b.type="button";b.onclick=fn;return b;
  };
  const range=(key,label,max)=>[
    ["min_"+key,label+" ≥","number",max],["max_"+key,label+" ≤","number",max]
  ];
  const keyword=["q","影像 ID 或文件路径","search"];
  const common=[
    ["sensor","仪器",{lroc_nac:"LROC NAC",shadowcam:"ShadowCam"}],
    ["start","观测开始日期 UTC","date"],["end","观测结束日期 UTC","date"],
    ...range("resolution","分辨率 m/px")
  ];
  const localFields=[keyword,...common,
    ["extension","文件格式",{img:"IMG",cub:"CUB",tif:"TIFF / GeoTIFF",jp2:"JP2",fits:"FITS"}],
    ["level","产品级别",{EDR:"EDR 原始影像",CDR:"CDR 定标影像"}],
    ["availability","文件状态",availabilityLabels],...range("size","大小 MiB")];
  function readFields(form){
    const values={};
    for(const c of form.elements){
      if(!c.name||c.disabled||c.value.trim()==="")continue;
      values[c.name]=c.type==="number"?c.valueAsNumber:c.value.trim();
    }
    if(values.start&&values.end&&values.start>values.end)throw Error("开始日期不能晚于结束日期");
    for(const key of Object.keys(values)){
      if(key.startsWith("min_")&&values[key]>values["max_"+key.slice(4)])
        throw Error("下限不能大于上限，请检查数值范围");
    }
    return values;
  }
  function open({title,fields,initial={},preview,apply,unit="景",note="",valid=()=>true,selected=0}){
    const owner=current.id,dialog=node("dialog",undefined,"image-picker"),form=node("form");
    dialog.id="image-picker";dialog.setAttribute("aria-label",title);
    const head=node("div",undefined,"panel-heading"),grid=node("div",undefined,"ip-grid");
    const close=button("取消",()=>dialog.close()),reset=button("清空条件",()=>{
      for(const c of grid.querySelectorAll("input,select"))c.value="";
      schedule();
    });
    head.append(node("h2",title),close);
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
        }else if(kind==="search"){input.maxLength=200;input.placeholder="输入关键词";field.className="ip-query";}
      }
      input.value=initial[name]??"";
      if(options&&input.selectedIndex<0)input.selectedIndex=0;
      field.append(input);grid.append(field);
    }
    const count=node("strong"),line=node("div",undefined,"button-row ip-actions");
    count.id="ip-count";count.setAttribute("role","status");
    const operation=node("select");operation.id="ip-operation";operation.setAttribute("aria-label","如何处理原有勾选");
    operation.add(new Option("保留原勾选，追加匹配","add"));
    operation.add(new Option("仅选匹配，替换原勾选","replace"));
    operation.add(new Option("取消匹配项的勾选","remove"));
    operation.hidden=!selected;
    const submit=node("button","全选匹配","primary");submit.id="ip-apply";submit.type="submit";
    const detail=node("p","多项条件同时满足才会选中。空白表示不限，缺少对应数据的影像会被排除。"+note,"muted");
    line.append(reset,node("span",undefined,"spacer"),operation,submit);
    form.append(head,detail,grid,count,line);dialog.append(form);document.body.append(dialog);
    let ticket=0,timer,submitting=false,active=null;
    const live=()=>dialog.open&&current?.id===owner&&valid();
    function message(text,error=false){
      count.textContent=text;count.classList.toggle("error",error);
    }
    function controls(){
      const n=active?.data.matched||0;
      const label={replace:"仅选匹配",add:selected?"追加匹配":"全选匹配",remove:"取消匹配"}[operation.value];
      submit.textContent=label+(n?"（"+n+" "+unit+"）":"");
      submit.disabled=!n||submitting;
    }
    function schedule(){
      if(submitting)return;
      active=null;controls();clearTimeout(timer);
      const id=++ticket;
      if(!form.checkValidity()){message("请核对条件的数值范围和日期。",true);return;}
      let values;
      try{values=readFields(form);}catch(e){message(e.message,true);return;}
      message("正在统计匹配项…");
      timer=setTimeout(async()=>{
        try{
          const data=await preview(values);
          if(!dialog.open||id!==ticket)return;
          if(!live())throw Error("当前任务或列表已切换，请关闭后重选。");
          active={values,data};
          message("匹配 "+data.matched+" "+unit+(selected?" · 原已选 "+selected+" "+unit:"")+
            (!data.matched?" · 请放宽条件，原勾选保持不变":""));
          controls();
        }catch(e){if(dialog.open&&id===ticket)message(e.message,true);}
      },130);
    }
    grid.oninput=grid.onchange=schedule;
    operation.onchange=controls;
    form.onsubmit=async e=>{
      e.preventDefault();
      if(!active||submitting||!active.data.matched)return;
      if(!live())return message("列表已变化，请关闭后重新选择。",true);
      if(JSON.stringify(readFields(form))!==JSON.stringify(active.values)){schedule();return;}
      submitting=true;form.inert=true;controls();message("正在更新勾选…");
      try{
        await apply(active.values,operation.value,active.data);
        dialog.close();
      }catch(err){message(err.message,true);}
      finally{submitting=false;form.inert=false;controls();}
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
    const ids=new Set(operation==="replace"?[]:previous);
    for(const id of matches)operation==="remove"?ids.delete(id):ids.add(id);
    if(max&&ids.size>max)throw Error("本次会选中 "+ids.size+" 景，最多支持 "+max+" 景。请缩小范围或分批选择，原勾选已保留。");
    return [...ids];
  }
  // 处理、控制网、命令、流程的选择都只在本次列表生效，不覆盖本地目录。
  function inputs({title,items,chosen,change,max,query="",valid}){
    const previous=[...chosen];
    open({title,fields:localFields,initial:{q:query},selected:previous.length,valid,
      note:" 仅选择当前功能可用的输入，保留已有顺序。"+(max?"单次最多 "+max+" 景。":""),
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
  return {open,localFields,common,range,localParams,localPreview,combine,inputs,checklist};
})();
