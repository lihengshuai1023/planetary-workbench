"use strict";
// 编辑与运行使用不同的表单。程序定义只保存参数约束，输入文件和前次运行的取值不进入定义。
window.createCustomEditor = function({request, refresh, report, button, option}) {
  const el=id=>$("cmd-custom-"+id);
  const dialog=el("dialog"), fields=el("fields"), form=el("form");
  const types={input:"任务影像",file:"配套文件",output:"结果文件",integer:"整数",double:"数值",string:"文本 / 枚举",boolean:"开关"};
  let editing=null, owner=0, saving=false,afterSave=null,initial="",importTicket=0;
  let sourcePath="",sourceKind="",manualKind=false,suggested={};
  const cancelImport=()=>{importTicket++;};
  const showError=message=>{
    el("error").textContent=message;
    el("error").hidden=!message;
  };
  const rows=()=>[...fields.children];
  function snapshot(){
    const value=input=>input.type==="checkbox"?input.checked:input.value;
    return JSON.stringify([["name","program","title","kind","python","prefix","brief"].map(key=>el(key).value),
      el("stereo").checked,rows().map(row=>[...row.querySelectorAll("[data-key]")].map(value))]);
  }
  const unsaved=()=>dialog.open&&(saving||snapshot()!==initial);
  // 后端允许简写开关、带前导加号或尾随小数点的数值，HTML 控件不直接接受这些写法。
  function displayValue(type,value){
    const text=String(value??"").trim();
    if(type==="boolean"){
      if(/^(true|yes|1)$/i.test(text))return "true";
      if(/^(false|no|0)$/i.test(text))return "false";
    }
    if(type==="integer"||type==="double")return text.replace(/^\+/,"").replace(/(\d)\.(?=e|$)/i,"$1.0");
    return text;
  }
  const arrayText=text=>/^\[\s*(?:"|\])/.test(text);
  const parts=value=>value.split(/[,，]/).map(s=>s.trim()).filter(Boolean);
  const field=(name,value,placeholder,limit)=>{
    const input=node("input");
    input.dataset.key=name;
    input.value=value??"";
    input.placeholder=placeholder;
    input.maxLength=limit;
    return input;
  };
  function labeled(title,control){
    const label=node("label",title);
    label.append(control);
    return label;
  }
  function check(title,name,value){
    const label=node("label",undefined,"check");
    const control=node("input");control.type="checkbox";control.dataset.key=name;
    control.checked=!!value;label.append(control,title);
    return label;
  }
  function order(){
    rows().forEach((row,index)=>{
      row.querySelector("strong").textContent="参数 "+(index+1);
      row.querySelector("[data-up]").disabled=index===0;
      row.querySelector("[data-down]").disabled=index===fields.children.length-1;
    });
    for(const name of ["append","input","output"])el(name).disabled=fields.children.length>=64;
  }
  function append(spec={},focus=false){
    const row=node("article",undefined,"cmd-custom-row");
    const bar=node("div",undefined,"cmd-line"), body=node("div",undefined,"cmd-custom-row-fields");
    const name=field("name",spec.name,"例如 GAIN",64);
    name.required=true;name.pattern="[A-Z][A-Z0-9_]{0,63}";
    name.title="字母开头，仅限大写字母、数字和下划线";
    name.oninput=()=>{if(/[a-z]/.test(name.value)){const i=name.selectionStart;name.value=name.value.toUpperCase();name.setSelectionRange(i,i);}};
    const kind=node("select");kind.dataset.key="type";
    for(const [key,label] of Object.entries(types))kind.append(option(key,label));
    kind.value=spec.type||"double";
    const flag=field("flag",spec.flag,"留空按位置传值",128);
    const brief=node("textarea");brief.rows=1;brief.dataset.key="brief";
    brief.placeholder="在调参时显示用途和单位";brief.value=spec.brief||"";brief.maxLength=512;
    const required=check("必填","required",spec.required),multi=check("允许多选","multiple",spec.multiple);
    const moveUp=button("上移",()=>{row.previousElementSibling?.before(row);order();row.scrollIntoView({block:"nearest"});});
    moveUp.dataset.up="";
    const moveDown=button("下移",()=>{row.nextElementSibling?.after(row);order();row.scrollIntoView({block:"nearest"});});
    moveDown.dataset.down="";
    bar.append(node("strong"),required,multi,node("span",undefined,"spacer"),moveUp,moveDown,
      button("移除",()=>{row.remove();order();}));
    const defaults=node("div",undefined,"cmd-custom-values");
    const min=field("minimum",spec.minimum,"不限",64), max=field("maximum",spec.maximum,"不限",64);
    const preset=field("preset",displayValue(spec.type,spec.preset),"留空沿用程序设置",2048);
    const bool=node("select");bool.dataset.key="switch";
    bool.append(option("","不传选项"),option("true","开启"),option("false","关闭"));
    bool.value=spec.type==="boolean"?preset.value:"";
    const suffix=field("suffixes",spec.suffixes?.join(", "),"例如 .tif, .tiff",1024);
    const choices=field("options",spec.options?.join(", "),"留空可输入文本，枚举请用逗号分隔",17000);
    if(spec.options?.some(s=>/[,，]/.test(s))||arrayText(choices.value)){
      choices.value=JSON.stringify(spec.options);
      choices.title="请使用 JSON 字符串数组编辑这些选项。";
    }
    const flagLabel=labeled("命令行选项",flag);
    const sync=()=>{
      const input=kind.value==="input",boolean=kind.value==="boolean";
      multi.hidden=!input;required.hidden=boolean;
      flag.required=boolean;flag.placeholder=boolean?"例如 --verbose":"留空按位置传值";
      flagLabel.firstChild.textContent=boolean?"命令行选项 *":"命令行选项";
      const number=kind.value==="integer"||kind.value==="double";
      defaults.replaceChildren();
      if(number){
        for(const part of [min,max,preset]){
          part.type="number";part.step=kind.value==="integer"?"1":"any";
        }
        defaults.append(labeled("建议值",preset),labeled("最小值",min),labeled("最大值",max));
      }else if(boolean)defaults.append(labeled("默认开关",bool));
      else if(kind.value==="string"){
        preset.type="text";
        defaults.append(labeled("建议值",preset),labeled("枚举选项",choices));
      }else defaults.append(labeled("允许的扩展名",suffix));
    };
    kind.onchange=sync;
    body.append(labeled("参数名 *",name),labeled("类型",kind),flagLabel,labeled("参数介绍",brief));
    row.append(bar,body,defaults);fields.append(row);sync();order();
    if(focus){row.scrollIntoView({block:"nearest"});name.focus();name.select();}
    return row;
  }
  function readRow(row){
    const get=key=>row.querySelector('[data-key="'+key+'"]');
    const value=key=>get(key)?.value.trim()||"";
    const type=value("type");
    const result={name:value("name"),type,brief:value("brief"),flag:value("flag"),
      required:type!=="boolean"&&get("required").checked};
    if(["input","output","file"].includes(type)){
      result.suffixes=parts(value("suffixes")).map(s=>s.startsWith(".")?s:"."+s);
      if(type==="input")result.multiple=get("multiple").checked;
    }else{
      result.preset=value(type==="boolean"?"switch":"preset");
      if(type==="string"){
        const choices=value("options");
        result.options=arrayText(choices)?JSON.parse(choices):parts(choices);
      }
      for(const key of ["minimum","maximum"])if(value(key))result[key]=Number(value(key));
    }
    return result;
  }
  function syncKind(){
    const python=el("kind").value==="python";
    el("interpreter").hidden=!python;
    el("python").required=python;
  }
  function launch(spec={},edit=null,callback=null){
    cancelImport();
    afterSave=callback;
    owner++;editing=edit;
    el("heading").textContent=edit?"编辑自定义程序":spec.id?"核对导入的程序定义":"添加自定义程序";
    el("name").readOnly=!!edit;el("name").value=spec.id||"";
    for(const key of ["program","python","prefix","title","brief"])el(key).value=spec[key]||"";
    // 导入时沿用导出定义的启动方式。手动选择新脚本仍由 oninput 建议 Python。
    sourcePath=el("program").value;manualKind=false;suggested={};
    const script=spec.python||(callback&&spec.python===undefined&&/\.py$/i.test(sourcePath));
    el("kind").value=sourceKind=script?"python":"executable";
    el("stereo").checked=!!spec.stereo;el("sgbm").hidden=!!edit||!!callback;
    el("sgbm").disabled=false;
    el("contract").hidden=!spec.stereo;
    syncKind();showError("");fields.replaceChildren();
    for(const p of spec.parameters||[])append(p);
    order();initial=snapshot();
    if(!dialog.open)dialog.showModal();form.querySelector(".cmd-custom-body").scrollTop=0;
    el("program").focus();
  }
  function read(){
    const spec={id:el("name").value.trim(),parameters:rows().map(readRow)};
    for(const key of ["title","brief"])spec[key]=el(key).value.trim();
    for(const key of ["program","prefix"])spec[key]=el(key).value;
    spec.python=el("kind").value==="python"?el("python").value:"";
    if(el("stereo").checked)spec.stereo=true;
    return spec;
  }
  function working(busy){
    saving=busy;el("save").disabled=el("close").disabled=busy;
    el("save").textContent=busy?"保存中…":"保存程序";
    form.querySelector(".cmd-custom-body").inert=busy;
  }
  el("kind").onchange=()=>{manualKind=true;syncKind();};
  for(const key of ["name","title"])el(key).oninput=()=>delete suggested[key];
  function suggestName(){
    const base=el("program").value.split("/").pop().replace(/\.py$/i,"");
    const name=base.toLowerCase().replace(/[^a-z0-9_]+/g,"_").replace(/^[^a-z]+/,"").slice(0,40);
    for(const [key,text] of [["title",base.slice(0,80)],["name",name]]){
      if(!el(key).readOnly&&(!el(key).value||el(key).value===suggested[key]))el(key).value=suggested[key]=text;
    }
  }
  el("program").oninput=()=>{
    if(!manualKind){
      const path=el("program").value;
      el("kind").value=path===sourcePath?sourceKind:/\.py$/i.test(path)?"python":"executable";
      syncKind();
    }
    if(document.activeElement!==el("program"))suggestName();
  };
  el("program").onblur=suggestName;
  el("add").onclick=()=>launch();
  el("stereo").onchange=()=>el("contract").hidden=!el("stereo").checked;
  el("sgbm").onclick=async()=>{
    if(unsaved()||rows().length||["name","program","title","python","prefix","brief"].some(k=>el(k).value)){
      if(!confirm("用示例替换当前未保存的表单内容？"))return;
    }
    const ticket=owner,before=snapshot();
    const current=()=>dialog.open&&ticket===owner&&!saving;
    el("sgbm").disabled=true;
    try{
      const spec=await request("sgbm-example");
      if(!current())return;
      if(before!==snapshot())return showError("读取期间表单已修改，已保留输入。要替换内容请重新载入示例。");
      launch(spec);el("heading").textContent="核对 SGBM 示例与运行环境";
    }catch(e){if(current())showError(e.message);}
    finally{if(ticket===owner)el("sgbm").disabled=false;}
  };
  el("append").onclick=()=>append({},true);
  el("input").onclick=()=>append({type:"input",required:true},true);
  el("output").onclick=()=>append({type:"output",required:true},true);
  function close(){
    owner++;cancelImport();dialog.close();working(false);
    editing=afterSave=null;
  }
  el("close").onclick=()=>{
    if(!saving&&(!unsaved()||confirm("放弃尚未保存的程序定义修改？")))close();
  };
  dialog.oncancel=event=>{event.preventDefault();el("close").onclick();};
  function validImport(spec){
    const fields={id:"string",title:"string",program:"string",python:"string",prefix:"string",brief:"string",parameters:"list",stereo:"boolean"};
    const args={name:"string",type:"string",flag:"string",brief:"string",required:"boolean",multiple:"boolean",
      options:"strings",suffixes:"strings",minimum:"number",maximum:"number",preset:"string"};
    const object=(obj,keys)=>obj&&typeof obj==="object"&&!Array.isArray(obj)&&Object.entries(obj).every(([k,v])=>
      Object.hasOwn(keys,k)&&(keys[k]==="list"?Array.isArray(v):
        keys[k]==="strings"?Array.isArray(v)&&v.every(s=>typeof s==="string"):typeof v===keys[k]));
    const argsList=spec?.parameters??[];
    return object(spec,fields)&&spec.id&&spec.title&&spec.program&&argsList.length<=64&&
      argsList.every(p=>{
        if(!object(p,args)||!Object.hasOwn(types,p.type)||!p.name)return false;
        const numeric=["integer","double"].includes(p.type),file=["input","output","file"].includes(p.type);
        if(p.multiple&&p.type!=="input"||p.options?.length&&p.type!=="string"||
          p.suffixes?.length&&!file||p.preset&&file||p.type==="boolean"&&p.required)return false;
        if([p.minimum,p.maximum].some(v=>v!==undefined&&(!numeric||!Number.isFinite(v))))return false;
        if(!p.preset)return true;
        const value=displayValue(p.type,p.preset);
        if(!value)return false;
        if(p.type==="boolean")return ["true","false"].includes(value);
        if(numeric)return (p.type==="integer"?/^-?\d+$/:/^-?(?:\d+|\d*\.\d+)(?:e[+-]?\d+)?$/i).test(value)&&Number.isFinite(Number(value));
        return true;
      });
  }
  el("import").onclick=()=>{cancelImport();el("json").value="";el("json").click();};
  el("json").onchange=async()=>{
    const file=el("json").files[0],ticket=++importTicket;
    const current=()=>importTicket===ticket&&file===el("json").files[0]&&!dialog.open;
    if(!file||dialog.open)return;
    try{
      if(file.size>128*1024)throw Error("程序定义 JSON 请控制在 128 KiB 以内。");
      const spec=await readJsonFile(file);
      if(!current())return;
      if(!validImport(spec))
        throw Error("文件格式不符，请选择导出的程序定义 JSON。");
      launch(spec);
    }catch(error){if(current())report(error);}
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if(saving)return;
    const ticket=owner;
    showError("");working(true);
    try{
      const spec=read();
      const body={spec,replace:!!editing};
      if(editing)body.expected_revision=editing.definition_revision;
      if(new Blob([JSON.stringify(body)]).size>64*1024)
        throw Error("程序定义超过 64 KiB，请精简参数和说明。");
      const result=await request("custom",body);
      if(ticket!==owner)return;
      dialog.close();(afterSave||refresh)(result.name);
    }catch(error){
      if(owner!==ticket)return;
      if(!editing&&error.message?.includes("已有同名自定义程序")){
        showError("已有同名自定义程序。请更改命令名，或取消后选中原命令并点击「编辑程序」。");
        working(false);el("name").focus();
      }else showError(error.message||String(error));
    }
    finally{if(owner===ticket)working(false);}
  };
  function actions(head,info){
    if(!info.spec)return;
    const spec=info.spec;
    const edit=button("编辑程序",()=>launch(spec,info));
    const download=button("导出定义",()=>{
      const url=URL.createObjectURL(new Blob([JSON.stringify(spec,null,2)],{type:"application/json"}));
      const a=node("a");a.href=url;a.download="custom-command.json";
      document.body.append(a);a.click();a.remove();
      setTimeout(()=>URL.revokeObjectURL(url),30000);
    });
    download.title="导出 JSON，包含本机程序路径和参数设置";
    const remove=button("移除",async()=>{
      if(!confirm("移除「"+info.title+"」及其参数预设？所有任务都将移除此定义，本机程序与已有结果会保留。"))return;
      cancelImport();
      const ticket=owner;
      remove.disabled=edit.disabled=true;
      try{
        await request("remove-custom",{name:info.name,expected_revision:info.definition_revision});
        if(ticket===owner&&head.isConnected)refresh(null);
      }catch(error){if(ticket===owner)report(error);}
      finally{remove.disabled=edit.disabled=false;}
    });
    head.append(node("span",undefined,"spacer"),edit,download,remove);
  }
  return {actions,prepare:(spec,callback)=>launch(spec,false,callback),close,cancelImport,unsaved,displayValue};
};
