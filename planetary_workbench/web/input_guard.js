"use strict";
// A number input may silently discard separators, units and even a second
// coordinate during paste. Check the source text before the browser edits it.
(()=>{
  // WebKit 在候选首尾可能只给出 229。让输入法自己处理按键，不取消默认上屏行为。
  let composing=null;
  document.addEventListener("compositionstart",e=>{composing=e.target;},true);
  for(const type of ["compositionend","focusout"])document.addEventListener(type,e=>{
    if(e.target===composing)composing=null;
  },true);
  document.addEventListener("keydown",e=>{
    if(!e.isComposing&&e.keyCode!==229&&e.target!==composing)return;
    e.stopPropagation();
    // WebKit 会将 Esc 的默认关窗排到 compositionend 之后，此时 cancel 已认不出候选态。
    if(e.key==="Escape"&&e.target.closest?.("dialog[open]"))e.preventDefault();
  },true);
  // 仅保护当前候选所在的表单或弹窗。上屏、取消选字或失焦后立即恢复。
  for(const type of ["submit","cancel"])document.addEventListener(type,e=>{
    if(!composing||e.target!==(type==="submit"?composing.form:composing.closest?.("dialog")))return;
    e.preventDefault();e.stopPropagation();
  },true);

  // A single-line path field removes line breaks before its input handler
  // runs. Joining two names could resolve to a different existing file.
  const pathFields=new Set([
    "ca-target","ca-path",
    "catalog-path","download-target","transfer-target","location-path","rv-output",
    "dem-path","dem-directory","lx-path","lx-nrb","lx-index","aux-root","aux-file","aux-relative",
    "environment-prefix","environment-data","ext-directory","ext-yolo-python","ext-yolo-dir","ext-matchcrater",
    "pipeline-path","pwf-source","pwf-extract-dir","pwf-directory","pwf-attachment","pwf-filename","pwf-destination",
    "cmd-custom-program","cmd-custom-python","cmd-custom-prefix",
  ]);
  function singleNumber(raw){
    const s=raw.trim().replace(/[０-９．＋－Ｅｅ]/g,c=>String.fromCharCode(c.charCodeAt(0)-0xfee0))
      .replaceAll("−","-");
    const parts=/^[+-]?(\d+\.?\d*|\.\d+)(?:[Ee][+-]?\d+)?$/.exec(s);
    if(!parts)return {reason:"请只填一个数，不带单位或分隔符。"};
    if(!Number.isFinite(Number(s))||Number(s)===0&&/[1-9]/.test(parts[1]))
      return {reason:"数值超出范围，请检查小数点或指数。"};
    return {text:s};
  }

  let note,timeout;
  function clear(){
    if(!note)return;
    clearTimeout(timeout);note.remove();note=null;
  }
  function explain(target,message){
    clear();
    window.workbenchView?.rememberStatus?.(message,true);
    note=document.createElement("div");note.id="input-note";note.setAttribute("role","alert");
    note.textContent=message;
    const dialog=target.closest("dialog[open]");
    (dialog||document.body).append(note);
    if(note.showPopover){
      note.setAttribute("popover","manual");note.showPopover();
    }
    const box=target.getBoundingClientRect();
    const x=box.left+box.width/2-note.offsetWidth/2;
    const below=box.bottom+6;
    const y=below+note.offsetHeight<innerHeight-8?below:box.top-note.offsetHeight-6;
    note.style.left=Math.max(8,Math.min(x,innerWidth-note.offsetWidth-8))+"px";
    note.style.top=Math.max(8,y)+"px";
    timeout=setTimeout(clear,5500);
  }
  for(const name of ["pointerdown","click","keydown","input","close"])document.addEventListener(name,clear,true);
  window.addEventListener("resize",clear);

  function files(data){
    return data?.files?.length||Array.from(data?.types||[]).includes("Files");
  }
  function fileBox(target){return target.matches('input[type="file"]:enabled');}
  window.addEventListener("dragover",event=>{
    if(!event.defaultPrevented&&files(event.dataTransfer)&&event.target?.matches&&!fileBox(event.target))event.preventDefault();
  });
  function inspect(event){
    if(event.defaultPrevented)return;
    const drop=event.type==="drop",field=event.target,data=drop?event.dataTransfer:event.clipboardData;
    if(!data||!field?.matches||fileBox(field))return;
    if(drop&&(files(data)||/^file:/im.test(data.getData("text/uri-list")))){
      event.preventDefault();
      const message=field.closest("#input-panel")?"未导入。请点「导入文件 / 目录」选择本地影像。":
        "此处不能直接拖入文件。请使用相应的文件选择或导入按钮。";
      explain(field,message);return;
    }
    if(pathFields.has(field.id)||field.matches("input[data-local-path]")){
      if(/[\r\n]/.test(data.getData("text/plain"))){
        event.preventDefault();
        explain(field,"路径含换行，已保留原值。请一次输入一条路径。");
      }
      return;
    }
    if(!field.matches('input[type="number"]:enabled:not([readonly])'))return;
    const raw=data.getData("text/plain"),{text,reason}=singleNumber(raw);
    if(text===raw)return;
    event.preventDefault();
    // Keep the native selection, editing history and input events. A drop
    // has no reliable insertion point until after browser default handling.
    if(text&&!drop&&document.activeElement===field&&document.execCommand("insertText",false,text))return;
    const action=drop?"未拖入":"未粘贴";
    explain(field,action+"，已保留原值。"+(reason||"请在输入框内粘贴数字。"));
  }
  window.addEventListener("paste",inspect);
  window.addEventListener("drop",inspect);
})();
