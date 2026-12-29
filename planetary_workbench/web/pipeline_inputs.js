"use strict";

// 一份有序的本次输入，独立于本地目录勾选。流程模板不保存原始文件引用。
window.createPipelineInputs=({root,request,button,changed,refreshInputs,quickRun})=>{
  const named=(element,id)=>{element.id="pipeline-"+id;return element;};
  const bar=()=>node("div",undefined,"cmd-line");
  const pageSize=50,maxInputs=256;
  let rows=[],byId=new Map(),ids=[],page=0,checked=new Set(),matches=[],pickPage=0;
  const available=()=>ids.filter(id=>byId.has(id));
  const issue=()=>{
    if(ids.length>maxInputs)return "已超出 "+maxInputs+" 景上限，请在「选择本地输入」中分批勾选。";
    const first=ids.findIndex(id=>!byId.has(id));
    return first<0?"":"第 "+(first+1)+" 份输入已移除。请移除缺位或重新选择，并核对输入顺序。";
  };
  let generation=0,locked=false,importing=false;
  root.classList.add("pi-root");

  const head=bar(),summary=named(node("span","","muted"),"input-summary");
  const load=named(button("载入勾选",()=>{
    append(rows.filter(row=>row.selected).map(row=>row.id),"已载入本地勾选。");
  }),"load-selected");
  const choose=named(button("选择本地输入",()=>editPanel(picker)),"choose");
  const browse=named(button("导入文件 / 目录",()=>editPanel(importer)),"import-open");
  const clear=named(button("清空",()=>commit([])),"clear-inputs");
  clear.title="清空本次输入，保留本地文件和目录勾选";
  head.append(node("strong","流程输入"),summary,node("span",undefined,"spacer"),load,choose,browse,clear);

  const importer=node("div",undefined,"pi-box"),paths=bar(),options=bar();
  const path=named(node("input"),"path");
  path.placeholder="输入影像、PDS4 XML 或目录的绝对路径";
  path.setAttribute("aria-label","要导入的本机文件或目录");
  paths.append(path);
  const native=window.webkit?.messageHandlers?.chooseDirectory;
  if(native){
    for(const [label,target] of [["选择文件","pipeline-file"],["选择目录","pipeline-path"]]){
      paths.append(button(label,event=>{if(event.isTrusted)native.postMessage(target);}));
    }
  }
  const recursive=named(node("input"),"recursive"),label=node("label",undefined,"check");
  recursive.type="checkbox";
  label.append(recursive,node("span","包含子目录"));
  const add=named(button("导入并添加",()=>importFiles(false),"primary"),"import");
  const run=named(button("导入并运行",()=>importFiles(true)),"import-run");
  const runHint=node("small",undefined,"muted");
  let quickAllowed=false;
  options.append(label,node("span","按路径顺序追加，自动去重","muted"),node("span",undefined,"spacer"),
    button("取消",()=>editPanel()),add,run);
  importer.append(paths,options,runHint);
  path.oninput=()=>{
    add.disabled=!path.value.trim()||locked||importing;
    run.disabled=add.disabled||!quickAllowed||!!ids.length;
  };
  function setQuickAllowed(value,issue=""){
    quickAllowed=value;
    runHint.textContent=issue||(ids.length?"已有本次输入。若只运行新导入的文件，请先清空本次输入。":
      !value?"先保存流程，之后可直接导入并运行。":"「导入并运行」将按路径顺序自动检查和执行。如需调整左右片顺序，请选「导入并添加」。");
    path.oninput();
  }
  path.onkeydown=event=>{
    if(event.key==="Enter"){event.preventDefault();if(!event.isComposing)add.click();}
  };

  const picker=node("div",undefined,"pi-box"),filters=bar(),controls=bar();
  const query=named(node("input"),"picker-search");
  query.type="search";
  query.placeholder="按文件名或路径筛选";
  query.setAttribute("aria-label","筛选本地输入");
  query.oninput=()=>{pickPage=0;renderPicker();};
  query.onkeydown=event=>{if(event.key==="Enter")event.preventDefault();};
  const choices=named(node("div",undefined,"pi-scroll"),"picker-list");
  const all=button("全选匹配",()=>{
    for(const item of matches)checked.add(item.id);
    renderPicker();
  });
  const none=button("取消匹配勾选",()=>{
    for(const item of matches)checked.delete(item.id);
    renderPicker();
  });
  const pageAll=button("勾选本页",()=>{
    for(const item of matches.slice(pickPage*pageSize,(pickPage+1)*pageSize))checked.add(item.id);
    renderPicker();
  });
  const clearPicks=button("取消全选",()=>{checked.clear();renderPicker();});
  all.title="包括其他页符合筛选的文件";
  none.title="取消所有符合筛选的文件，保留筛选外的勾选";
  const conditional=named(button("按条件选择",()=>{
    const source=rows;
    window.imagePicker.inputs({title:"按条件选择流程输入",items:rows,chosen:checked,query:query.value,
      max:maxInputs,valid:()=>source===rows&&!picker.hidden&&!locked&&!importing,
      change:ids=>{checked=new Set(ids);pickPage=0;renderPicker();}});
  }),"picker-conditions");
  filters.append(query,pageAll,all,conditional,none,clearPicks);
  const pageText=node("span","","muted");
  const previous=button("上一页",()=>{pickPage--;renderPicker();});
  const next=button("下一页",()=>{pickPage++;renderPicker();});
  const apply=named(button("确认选择",()=>commit([...checked]),"primary"),"picker-apply");
  controls.append(pageText,previous,next,node("span",undefined,"spacer"),button("取消",()=>editPanel()),apply);
  picker.append(filters,choices,controls);

  const note=named(node("div","","muted"),"input-message");
  note.setAttribute("role","status");
  const limit=node("div",undefined,"warning");
  const list=named(node("div",undefined,"pi-scroll"),"input-list"),pager=bar();
  const earlier=button("上一页",()=>{page--;renderOrder();});
  const later=button("下一页",()=>{page++;renderOrder();});
  const orderText=node("span","","muted");
  pager.append(orderText,earlier,later);
  root.replaceChildren(head,importer,picker,note,limit,list,pager);

  function notify(text="",warn=false){
    note.textContent=text;note.hidden=!text;
    note.classList.toggle("error",warn);
  }
  function toggle(box){
    notify();
    importer.hidden=box!==importer||!importer.hidden;
    picker.hidden=box!==picker||!picker.hidden;
    browse.setAttribute("aria-expanded",String(!importer.hidden));
    choose.setAttribute("aria-expanded",String(!picker.hidden));
    if(!picker.hidden){
      checked=new Set(available());pickPage=0;query.value="";
      renderPicker();
      query.focus();
    }else if(!importer.hidden)path.focus();
    update();
  }
  function editPanel(box){
    const back=box?null:importer.hidden?choose:browse;
    toggle(box);
    changed();
    back?.focus();
  }
  function update(){
    root.inert=locked||importing;
    load.disabled=!rows.some(row=>row.selected);
    load.title=load.disabled?"本任务暂无勾选影像":"将本地已勾选的影像追加到流程输入";
    choose.disabled=!rows.length;
    clear.hidden=!ids.length;
    list.hidden=!picker.hidden;
    pager.hidden=list.hidden||ids.length<=pageSize;
    checkLimit(picker.hidden?ids.length:checked.size);
    path.oninput();
  }
  function checkLimit(count){
    limit.hidden=count<=maxInputs;
    limit.textContent=limit.hidden?"":"已选 "+count+" 景，单次流程最多 "+maxInputs+" 景。"+
      (picker.hidden?"请点「选择本地输入」分批勾选。":"可先「取消全选」，再按页勾选。");
  }
  function updatePicks(){
    apply.textContent="确认选择（"+checked.size+" 景）";
    apply.disabled=checked.size>maxInputs;
    clearPicks.disabled=!checked.size;
    checkLimit(checked.size);
  }
  function renderPicker(){
    const search=query.value.trim().toLocaleLowerCase();
    matches=rows.filter(item=>item.path.toLocaleLowerCase().includes(search));
    const start=pickPage*pageSize,count=matches.length;
    choices.replaceChildren();
    all.disabled=none.disabled=!count;
    pageAll.hidden=count<=pageSize;
    none.hidden=!search;
    if(!count)choices.append(node("div","没有匹配的本地影像。","muted"));
    for(const row of matches.slice(start,start+pageSize)){
      const label=node("label"),check=node("input");
      check.type="checkbox";check.checked=checked.has(row.id);
      check.onchange=()=>{
        if(check.checked)checked.add(row.id);else checked.delete(row.id);
        updatePicks();
      };
      label.append(check,node("span",row.path),node("small",humanBytes(row.size),"muted"));
      if(row.selected)label.append(node("small","本地已选","cmd-tag"));
      choices.append(label);
    }
    choices.scrollTop=0;
    pageText.textContent="匹配 "+count+" 景"+(count>pageSize?" · "+(pickPage+1)+" / "+Math.ceil(count/pageSize)+" 页":"");
    previous.hidden=next.hidden=count<=pageSize;
    previous.disabled=!start;next.disabled=start+pageSize>=count;
    updatePicks();
  }
  function move(index,target){
    const order=[...ids];
    order.splice(target,0,...order.splice(index,1));
    commit(order,target);
  }
  function renderOrder(focus){
    const count=ids.length;
    const valid=available();
    summary.textContent=count?(valid.length===count?count+" 景":"可用 "+valid.length+" / "+count+" 份")+" · "+
      humanBytes(valid.reduce((n,id)=>n+byId.get(id).size,0)):"";
    list.replaceChildren();
    if(!count)list.append(node("div","请选择本地输入，或直接导入影像。此处调整不会改变本地勾选。","muted"));
    const start=page*pageSize,fragment=document.createDocumentFragment();
    ids.slice(start,start+pageSize).forEach((id,offset)=>{
      const item=byId.get(id),index=start+offset,row=bar();
      row.dataset.id=id;
      const name=node("span",item?item.path.split("/").pop():"原输入已移除",item?"pi-filename":"pi-filename error");
      name.title=item?.path||"保留原序号，避免后续影像自动前移";name.dir="auto";
      const up=button("上移",()=>move(index,index-1)),down=button("下移",()=>move(index,index+1));
      up.disabled=!index;down.disabled=index===count-1;
      const remove=button("移除",()=>commit(ids.filter(other=>other!==id),Math.min(index,count-2)));
      for(const b of [up,down,remove])b.setAttribute("aria-label",b.textContent+"输入 "+(index+1)+" "+name.textContent);
      row.append(node("span",String(index+1),"muted"),name,node("small",item?humanBytes(item.size):"","muted"),up,down,remove);
      fragment.append(row);
    });
    list.append(fragment);
    orderText.textContent="第 "+(page+1)+" / "+Math.ceil(count/pageSize)+" 页";
    earlier.disabled=!page;later.disabled=start+pageSize>=count;
    if(focus>=0)list.children[focus-start]?.scrollIntoView({block:"nearest"});
    else list.scrollTop=0;
    update();
  }
  function commit(order,focus){
    ids=order;page=focus>=0?Math.floor(focus/pageSize):0;
    toggle();renderOrder(focus);changed();
  }
  function append(extra,message,warning=""){
    const before=ids.length,order=[...new Set([...ids,...extra])];
    commit(order,order.length>before?before:undefined);
    notify(message+" 新增 "+(order.length-before)+" 景到本次流程。"+warning,!!warning);
  }
  function setInputs(inputs){
    rows=inputs.slice();
    byId=new Map(rows.map(row=>[row.id,row]));
  }
  async function importFiles(auto){
    if(locked||importing||!path.value.trim()||(auto&&run.disabled))return;
    const ticket=generation;
    let ready=false;
    importing=true;update();changed();
    notify("正在登记影像…");
    try{
      const result=await request("pipelines/import",{path:path.value,recursive:recursive.checked});
      if(ticket!==generation||!root.isConnected)return;
      setInputs(result.inputs);
      refreshInputs(result.inputs);
      if(result.ids.length){
        path.value="";
        append(result.ids,result.message,result.warning);
        ready=auto&&!result.warning&&ids.length<=maxInputs;
        if(auto&&!ready)notify("导入未完整通过，未启动流程。"+(result.warning||limit.textContent),true);
      }else{renderOrder();notify(result.warning||result.message,true);}
    }catch(error){
      if(ticket===generation)notify(error.message,true);
    }finally{
      if(ticket===generation){
        importing=false;update();changed();
      }
    }
    if(ticket===generation&&ready&&quickAllowed)quickRun();
  }
  function reset(inputs,selected=[]){
    generation++;importing=false;
    setInputs(inputs);
    // 固定影像、半径模型和逐景成果都按原位置绑定。缺项由用户明确移除或重新选片。
    ids=[...new Set(selected)];
    page=0;path.value="";recursive.checked=false;
    toggle();renderOrder();
    if(ids.length<selected.length)notify("已合并重复输入，请核对本次文件与顺序。",true);
  }
  function refreshAvailable(inputs){
    // 命令执行完毕时，用户可能还在挑选下一批文件，保留过滤、待选和导入状态。
    const previous=issue();
    setInputs(inputs);
    if(!picker.hidden)renderPicker();
    if(previous!==issue()){renderOrder();changed();}
    else update();
  }
  reset([]);
  return {
    reset,refreshAvailable,setQuickAllowed,ids:()=>ids.slice(),setBusy(value){locked=!!value;update();},
    available,issue,busy:()=>importing,pending:()=>!picker.hidden||!importer.hidden||!!issue()
  };
};
