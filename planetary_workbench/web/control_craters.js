"use strict";
// Never associate an orthophoto with a camera by the order of two file pickers.
window.createGroundCraters=({request,context,changed,prepare})=>{
  const box=$("cn-craters"),el=name=>$("cn-crater-"+name);
  box.innerHTML=`
    <summary>用撞击坑定位同名点 · 可选</summary>
    <p class="muted">选用同一正射版本的检测表。每个坑最多提名一个纹理点，匹配后逐景反投原像。坑框自身不进入平差。</p>
    <div class="cn-row">
      <button type="button" id="cn-crater-load">读取检测记录</button>
      <button type="button" id="cn-crater-detect">去命令库检测</button>
      <button type="button" id="cn-crater-clear" hidden>全部取消</button>
    </div>
    <p id="cn-crater-status" role="status"></p>
    <div id="cn-crater-list" hidden>
      <div class="cn-row">
        <button type="button" id="cn-crater-latest">为未选影像补入最新记录</button>
      </div>
      <div id="cn-crater-files"></div>
      <label class="check" id="cn-crater-confirm-row" hidden><input type="checkbox" id="cn-crater-confirm">
        我已核对每景的检测底图和 CSV。框中心从该图左上像元的左上角起算，单位为像素。</label>
      <details id="cn-crater-help"><summary>旧版正射图与表头要求</summary>
        <p>当前图检测表可直接导入。若同一景曾重新正射或裁切，请在本地输入登记当时的单波段 GeoTIFF，每景选择原检测图。需同投影、同分辨率、北向上。先双向核对局部纹理，再用当前影像构网。无可靠位置的坑将被跳过。</p>
        <p>UTF-8 表头为 id,x,y,w,h,conf,r，或 id,image_id,x_px,y_px,width_px,height_px,diameter_proxy_px,score,x_m,y_m,saturation_proxy_fraction,location_definition。地图位置必须对应检测底图。所有文件合计最多 6 MiB。</p>
      </details>
      <p class="muted" id="cn-crater-total"></p>
    </div>
    <div id="cn-crater-settings" hidden>
      <div class="cn-row">
        <label class="check"><input type="checkbox" id="cn-crater-vote" checked>位置投票</label>
        <label class="check"><input type="checkbox" id="cn-crater-graph" checked>三角图匹配</label>
      </div>
      <label>局部精配<select id="cn-crater-signal">
        <option value="directional">方向梯度 · 光照差异大</option>
        <option value="intensity">局部亮度 · 光照接近</option>
        <option value="agree">两种方法均通过且位置一致</option>
      </select></label>
      <div class="cn-fields" id="cn-crater-common"></div>
      <details id="cn-crater-more"><summary>候选分布与几何参数</summary>
        <label>分区配额<select id="cn-crater-allocation">
          <option value="balance">优先分散，剩余名额轮流补充</option><option value="cap">每格独立限制</option>
        </select></label>
        <div class="cn-fields" id="cn-crater-advanced"></div>
        <p class="muted">直径按检测框宽高乘积开方。检测表未注明饱和风险时保留未知。搜索半径和相关性检查与上方设置共用。</p>
      </details>
    </div>`;
  const numeric=[
    ["confidence","最低置信度",.45,0,1],["minimum","最少一致坑数",4,3,64,true],
    ["min_diameter","最小直径 / px",8,1,4096],["max_diameter","最大直径 / px",512,2,32768],
    ["gate","位移容差 / px",6,.2,50],["ratio","最大直径比",2,1.01,4],
    ["cell","格宽 / px",384,128,1024,true],["cap","每格名额",12,1,60,true],
    ["neighbors","近邻坑数",7,2,10,true],["shape","边长比容差",.04,.002,.15],
    ["min_side","最短边 / px",16,1,512],["max_side","最长边 / px",700,2,4096],
    ["distortion","顶点偏差 / px",18,1,128],["max_saturation","饱和风险上限","",.001,1]
  ];
  for(const [i,[id,name,value,min,max,integer]] of numeric.entries()){
    const label=node("label",name),input=node("input");
    Object.assign(input,{type:"number",id:"cn-crater-"+id,defaultValue:String(value),min,max,
      step:integer?"1":"any",required:value!=="",placeholder:"不限"});
    label.append(input);
    el(i<6?"common":"advanced").append(label);
  }
  let stamp="",scope="",serial=0,revision=0,files=[],loading=false,blocked=false;
  let retained=new Map();
  function remember(){
    for(const f of files)retained.set(f.camera,{sha:f.sha256,file:f.file,choice:f.select.value,original:f.original.value});
    return retained;
  }
  const status=(text,error=false)=>{
    el("status").className=error?"error":"muted";
    el("status").textContent=text;
  };
  function controls(){
    const disabled=blocked||loading;
    el("clear").hidden=![...retained.values()].some(r=>r.choice||r.file.files.length);
    for(const i of box.querySelectorAll("button,select,input"))i.disabled=disabled;
    if(!disabled){
      el("latest").disabled=!files.some(f=>f.jobs.length&&!f.select.value);
      el("load").textContent=files.length?"刷新检测记录":"读取检测记录";
      if(el("settings").hidden)for(const i of el("settings").querySelectorAll("input,select"))i.disabled=true;
    }
  }
  function count(){
    revision++;
    remember();
    const manual=files.filter(f=>f.select.value==="manual");
    const n=files.filter(f=>f.select.value).length;
    el("total").textContent=`已选 ${n} / ${files.length} 景 · ${manual.length} 景手动导入`+
      (n===1?"。还需至少一景，或取消已选记录。":"");
    el("settings").hidden=n===0;
    el("confirm-row").hidden=!manual.length;
    el("confirm").checked=false;
    for(const r of files){
      r.source.hidden=r.row.hidden=r.select.value!=="manual";
      const name=r.file.files[0]?.name;
      r.caption.textContent=name||"未选择检测表";
      r.caption.title=name||"";
      r.pick.textContent=name?"更换 CSV":"选择 CSV";
    }
    controls();changed();
  }
  function draw(items,previous){
    remember();
    let dropped=0;
    const root=el("files");
    root.replaceChildren();
    files=items.map((r,i)=>{
      const entry=node("div"),title=node("label",(i+1)+" · "+r.name);
      const before=retained.get(r.camera),saved=before?.sha===r.sha256?before:null;
      const select=node("select"),file=saved?.file||node("input");
      const source=node("label","当时用于检测的正射图"),original=node("select");
      const selectedImage=node("small",undefined,"cn-original-name");
      original.add(new Option("当前正射图",""));
      for(const old of previous){
        const name=old.name.length>23?old.name.slice(0,15)+"…"+old.name.slice(-7):old.name;
        const choice=new Option(name+" · "+old.id.slice(0,8),old.id);
        choice.title=old.path;original.add(choice);
      }
      const showName=()=>{
        const chosen=previous.find(old=>old.id===original.value);
        original.title=selectedImage.title=chosen?.path||"";
        selectedImage.hidden=!chosen;
        selectedImage.textContent=chosen?.name||"";
      };
      original.onchange=()=>{showName();count();};
      source.append(original,selectedImage);
      title.title=r.name+" · SHA-256 "+r.sha256;
      select.add(new Option(r.jobs.length?"不使用":"无同版检测记录",""));
      for(const job of r.jobs){
        select.add(new Option(new Date(job.created_at).toLocaleString("zh-CN",{hour12:false})+
          " · "+job.count+" 个 · "+job.id.slice(0,8),job.id));
      }
      select.add(new Option("导入这景的 CSV…","manual"));
      select.onchange=count;
      file.type="file";file.accept=".csv,text/csv";
      file.setAttribute("aria-label","导入 "+r.name+" 的检测表");
      file.onchange=count;
      if(saved){
        select.value=saved.choice;original.value=saved.original;
        if(select.selectedIndex<0||saved.choice==="manual"&&original.selectedIndex<0){
          select.value="";original.value="";file.value="";dropped++;
        }else if(original.selectedIndex<0){
          // Losing a former CSV's base map does not invalidate a command job.
          original.value="";file.value="";
        }
      }else if(before?.choice)dropped++;
      showName();
      const row=node("div",undefined,"cn-table-name"),pick=node("button"),caption=node("span");
      pick.type="button";pick.setAttribute("aria-label","选择 "+r.name+" 的检测表");
      pick.onclick=()=>file.click();
      caption.setAttribute("aria-live","polite");
      file.hidden=true;
      row.append(pick,caption,file);
      title.append(select);entry.append(title,row,source);root.append(entry);
      return {...r,select,file,source,original,row,pick,caption,showName};
    });
    el("list").hidden=false;
    count();
    return dropped;
  }
  const key=()=>{const c=context();return c?JSON.stringify([c.run,c.version,c.ids,c.task]):"";};
  function sync(disabled){
    blocked=disabled;
    const c=context(),next=c?JSON.stringify([c.task,c.run,c.version]):"";
    if(key()!==stamp){
      if(scope!==next)retained.clear();
      else remember();
      scope=next;
      serial++;stamp=key();files=[];loading=false;
      el("confirm").checked=false;
      el("files").replaceChildren();el("list").hidden=el("settings").hidden=true;
      status(c?.ids.some(id=>retained.get(id)?.choice)?"所选相机已变。请重新读取记录，核对保留的检测表。":
        "先选相机，再读取同版正射的 YOLO 结果或导入每景 CSV。");
    }
    controls();
  }
  async function load(detect=false){
    const ctx=context();
    if(!ctx||ctx.ids.length<2){status("请先选择至少两景相机。",true);return;}
    const seq=++serial,valid=()=>seq===serial&&key()===stamp;
    loading=true;controls();status("正在核对相机、正射图和检测记录…");
    try{
      const data=await request("/crater-inputs",{ids:ctx.ids,run:ctx.run});
      if(!valid())return;
      if(data.hash!==ctx.version)throw Error("正射版本已改变，请从运行与成果重新带入。");
      if(detect){
        await prepare(data.items,{...ctx,saved:new Map(remember())},valid,status);
        return;
      }
      const dropped=draw(data.items,data.previous||[]);
      const notices=[...(data.issues||[])];
      if(dropped)notices.push(dropped+" 景旧记录或原图已失效，请重新选择");
      const found="找到 "+files.filter(f=>f.jobs.length).length+" 景有同版检测记录。";
      status(found+(notices.length?notices.join("。")+"。":"手动 CSV 需核对原图和格网，合计最多 6 MiB。"),!!notices.length);
    }catch(error){if(valid())status(error.message,true);}
    finally{if(valid()){loading=false;controls();}}
  }
  async function read(){
    if(loading)throw Error("正在核对正射版本，请稍候。");
    if(stamp!==key()||(!files.length&&context()?.ids.some(id=>retained.get(id)?.choice))){
      box.open=true;
      throw Error("所选相机已变，先读取检测记录并核对，或点击「全部取消」。");
    }
    const selected=files.filter(f=>f.select.value);
    if(!selected.length)return;
    if(selected.length<2)throw Error("请为至少两景选择检测记录或 CSV，或点「全部取消」。");
    const seq=serial,rev=revision;
    const params={signal:el("signal").value,allocation:el("allocation").value,
      methods:["vote","graph"].filter(id=>el(id).checked)};
    for(const [id] of numeric)params[id]=el(id).value?el(id).valueAsNumber:null;
    const catalogues={},confirmed=el("confirm").checked;
    if(confirmed)status("已核对手动导入来源。方案预览会列出检测表和影像摘要。");
    let size=0;
    for(const item of selected){
      const record=catalogues[item.camera]={image_sha256:item.sha256};
      if(item.select.value!=="manual"){
        record.job=item.select.value;
      }else{
        if(item.original.value)record.original=item.original.value;
        const file=item.file.files[0];
        if(!file?.size)throw Error("请为 "+item.name+" 选择非空检测表。");
        if(!confirmed)throw Error("请核对每景的检测表来源和坐标，勾选确认后再继续。");
        if((size+=file.size)>6*1024**2)throw Error("检测表合计超过 6 MiB，建议使用本任务检测记录。");
        try{record.text=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());}
        catch{throw Error("无法读取 "+item.name+" 的检测表，请使用 UTF-8 编码的 CSV。");}
        if(seq!==serial||rev!==revision||stamp!==key())throw Error("所选相机或检测设置已变，请重新核对检测表。");
      }
    }
    return {catalogues,confirmed,params};
  }
  box.addEventListener("input",()=>{revision++;changed();});
  box.addEventListener("invalid",e=>{
    box.open=true;
    if(el("more").contains(e.target))el("more").open=true;
  },true);
  el("detect").onclick=()=>load(true);
  el("load").onclick=()=>load(false);
  for(const id of ["latest","clear"])el(id).onclick=()=>{
    if(id==="clear")retained.clear();
    for(const f of files){
      if(id==="clear"){
        f.select.value="";f.file.value=f.original.value="";f.showName();
      }else if(f.jobs.length&&!f.select.value)f.select.value=f.jobs[0].id;
    }
    count();
    if(id==="clear")status("已取消所有撞击坑检测表。");
  };
  function reset(){
    scope=stamp="";retained=new Map();serial++;files=[];loading=false;box.open=false;
    el("files").replaceChildren();el("list").hidden=el("settings").hidden=true;
  }
  async function resume(saved){
    if(saved)retained=saved;
    box.open=true;
    await load();
    if(box.open)box.scrollIntoView({block:"center"});
  }
  return {sync,read,reset,resume};
};
