"use strict";
(() => {
  const el=id=>$("cme-"+id);
  const fmt=n=>Number.isFinite(n)?Number(n.toFixed(4)).toString():"—";
  const stateName={fit:"拟合",tune:"调参",check:"终检",inactive:"已停用",split:"连接断开"};
  const fields=["index","sample","line","active","locked","sigma_x","sigma_y","rho"];
  const dialog=node("dialog");dialog.id="cme-dialog";dialog.setAttribute("aria-labelledby","cme-title");
  dialog.innerHTML=`
    <header class="cn-row"><h2 id="cme-title">原图量测</h2><span id="cme-code" class="muted"></span>
      <span class="spacer"></span><button id="cme-undo">撤销</button><button id="cme-redo">重做</button><button id="cme-close">关闭</button>
    </header>
    <div id="cme-scroll">
      <div class="cn-row cme-tools" id="cme-batch" hidden></div>
      <div class="cn-row cme-tools">
        <label>点用途<select id="cme-purpose"><option value="fit">拟合</option><option value="tune">调参留出</option><option value="check">最终检查留出</option></select></label>
        <label>地面依据<select id="cme-kind"><option value="tie">普通同名点</option><option value="horizontal">外部平面</option><option value="height">外部高程</option><option value="xyz">外部三维</option></select></label>
        <label class="check" title="仅限制编辑，不固定三维位置"><input type="checkbox" id="cme-lock">锁定编辑</label>
        <span class="spacer"></span>
        <label class="check"><input id="cme-sync" type="checkbox" checked>联动平移</label>
        <label>原图窗口<select id="cme-size"><option>33</option><option>65</option><option selected>129</option><option>257</option><option>513</option></select></label>
        <button id="cme-center">回到量测</button>
      </div>
      <section id="cme-ground" hidden>
        <div class="cme-survey">
          <label>地控编号<input required data-key="id" maxlength="72" placeholder="同一地物使用同一编号"></label>
          <label class="cme-source">资料来源及版本<input required data-key="source" maxlength="160" placeholder="填写可追溯的测量资料"></label>
          <label>东经 / °<input required data-key="lon_deg" type="number" min="-180" max="180" step="any"></label>
          <label>行星中心纬度 / °<input required data-key="lat_deg" type="number" min="-90" max="90" step="any"></label>
          <label>平面单轴标准差 / m<input required data-key="sigma_xy_m" type="number" min="0.001" max="10000" step="any"></label>
          <label>高程 / m<input required data-key="height_m" type="number" min="-25000" max="25000" step="any"></label>
          <label>高程标准差 / m<input required data-key="sigma_h_m" type="number" min="0.001" max="10000" step="any"></label>
        </div>
        <p class="muted">月固 ME / DE421，基准球 1,737,400 米。标准差越小权重越高。请量测同一地物，勿将激光点反投为原像量测。仅完整三维地控可保留单景。</p>
      </section>
      <div class="cn-row" id="cme-tracks"></div>
      <details id="cme-evidence" hidden><summary>查看匹配依据与原始反投位置</summary><div id="cme-provenance"></div></details>
      <div id="cme-panes"></div>
      <div class="cn-row cme-tools"><span id="cme-connection"></span><button id="cme-link">确认两景为同一地物</button></div>
      <p class="muted">全图点击定位，原图小窗点击量测、拖动平移、滚轮缩放。方向键微调 0.1 px，按住 Shift 每次 1 px。列和行从 0 起算。每景独立量测同一个细节。</p>
      <p class="muted" id="cme-help"></p>
    </div>
    <footer>
      <div role="status" id="cme-result"></div>
      <div class="cn-row"><span id="cme-note" class="muted"></span><span class="spacer"></span><button id="cme-review">检查修改</button><button id="cme-save" class="primary">另存新版本</button></div>
    </footer>`;
  document.body.append(dialog);
  let session=null;
  const changed=()=>!!session&&(session.coordinates.size>0||JSON.stringify(session.draft)!==session.initial);
  const alive=s=>session===s&&dialog.open;
  const find=(s,index)=>s.draft.measures.find(m=>m.index===index);
  const original=(s,index)=>s.track.measures.find(m=>m.index===index);
  const locked=(s,i)=>s.track.locked||original(s,i)?.locked;
  const msg=(text="",error=false)=>{el("result").textContent=text;el("result").classList.toggle("error",error);};
  const link=(a,b)=>[Math.min(a,b),Math.max(a,b)];
  const linked=(s,a,b)=>s.draft.links.some(([i,j])=>i===Math.min(a,b)&&j===Math.max(a,b));
  function edit(s,change){
    if(!alive(s)||s.pending)return;
    const before=clone(s.draft);
    change();
    if(JSON.stringify(before)===JSON.stringify(s.draft))return;
    s.undo.push(before);if(s.undo.length>100)s.undo.shift();
    s.redo=[];s.preview=null;msg();refresh(s);
  }
  function restore(back){
    const s=session,source=back?s.undo:s.redo;
    if(!source.length||s.pending)return;
    (back?s.redo:s.undo).push(s.draft);s.draft=source.pop();
    s.preview=null;msg();refresh(s);
  }
  function buttons(s){
    el("review").disabled=s.pending||!changed();
    el("save").disabled=s.pending||!s.preview||s.coordinates.size>0;
    el("undo").disabled=s.pending||!s.undo.length;
    el("redo").disabled=s.pending||!s.redo.length;
    el("close").disabled=s.pending;
    el("scroll").inert=s.pending;
    const rows=s.draft.measures,count=rows.filter(m=>m.active).length;
    el("note").textContent=`启用 ${count} / ${rows.length} 景 · `+(s.track.locked?"须先解锁另存":s.draft.purpose==="fit"?"保留原版本":"整点隔离，不参与拟合")+(s.track.spatial_role?" · 已按空间格固定用途":"");
    if(s.coordinates.size)el("note").textContent+=" · "+s.coordinates.size+" 景坐标待应用";
  }
  const surveyFields=[...el("ground").querySelectorAll("input")];
  const visible=(kind,key)=>["id","source"].includes(key)||kind==="xyz"||
    (kind==="height"?["height_m","sigma_h_m"].includes(key):["lon_deg","lat_deg","sigma_xy_m"].includes(key));
  function showSurvey(s){
    const g=s.draft.ground;
    el("kind").value=g?.kind||"tie";
    el("kind").disabled=s.track.locked;
    el("ground").hidden=!g;
    for(const input of surveyFields){
      const key=input.dataset.key;
      const hidden=!g||!visible(g.kind,key);
      input.parentElement.hidden=hidden;
      input.disabled=hidden||s.track.locked;
      input.value=g?.[key]??"";
    }
  }
  el("kind").onchange=()=>edit(session,()=>{
    const d=session.draft,kind=el("kind").value,prior=d.ground;
    d.ground=kind==="tie"?null:{kind,frame:"MOON_ME_DE421"};
    if(d.ground)for(const input of surveyFields){
      const key=input.dataset.key;
      if(visible(kind,key))d.ground[key]=prior?.[key]??(input.type==="number"?null:"");
    }
  });
  for(const field of surveyFields)field.onchange=()=>edit(session,()=>{
    session.draft.ground[field.dataset.key]=field.type==="number"?(field.value===""?null:field.valueAsNumber):field.value;
  });
  function refresh(s){
    showSurvey(s);
    buttons(s);
    el("lock").checked=s.draft.locked;
    el("purpose").value=s.draft.purpose;el("purpose").disabled=s.track.locked||!!s.track.spatial_role;
    el("purpose").title=s.track.spatial_role?"自动留出用途已按空间格固定":"";
    const rows=s.draft.measures;
    const count=rows.filter(m=>m.active).length;
    el("tracks").replaceChildren(...rows.map(m=>{
      const b=node("button",`${m.index+1} · ${m.active?"已量测":"已停用"}${m.locked?" · 锁定":""}`);
      b.type="button";b.title=s.network.images[m.index].name;
      b.setAttribute("aria-pressed",String(s.panes.some(p=>p.i===m.index)));
      b.onclick=()=>{
        const target=s.panes.find(p=>p.i===m.index)||s.panes[1];
        if(target.i!==m.index)swap(s,target,m.index);
        else locate(s,target);
      };
      return b;
    }));
    for(const p of s.panes){
      const m=find(s,p.i),origin=original(s,p.i),freeze=locked(s,p.i);
      for(const key of ["sample","line","sigma_x","sigma_y","rho"]){
        const input=p.field(key);
        input.value=m?(["sample","line"].includes(key)?fmt(m[key]):m[key]):"";
        input.dataset.saved=input.value;input.disabled=!!freeze||(!m&&!["sample","line"].includes(key));
        const typed=s.coordinates.get(p.i)?.[key];
        if(typed!==undefined)input.value=typed;
      }
      p.field("active").disabled=!m||freeze;p.field("active").checked=!!m?.active;
      p.field("locked").disabled=!m||s.track.locked;p.field("locked").checked=!!m?.locked;
      p.field("confirm").disabled=!!freeze;
      p.field("history").textContent=origin?`初始列 / 行　${fmt(origin.initial[0])} / ${fmt(origin.initial[1])}　·　${({auto:"自动",guided:"地形辅助",csv:"原像导入",edited:"已修订"})[origin.source]||"人工"}`:"尚未写入此版本";
      p.field("canvas").classList.toggle("readonly",!!freeze);
      draw(p,s);
    }
    const [a,b]=s.panes.map(p=>p.i),both=find(s,a)&&find(s,b),verified=linked(s,a,b);
    const single=s.draft.ground?.kind==="xyz"&&count===1;
    el("connection").textContent=single?"单景三维地控 · 不计为连接边":!both?"先在两幅原图分别量测，再确认连接":verified?"这两景有直接量测记录":"尚无直接连接，请核对两侧细节后确认";
    el("link").hidden=!!verified;el("link").disabled=!both||s.track.locked;
    el("help").textContent=s.track.locked?"编辑锁不改变求解参数。解锁后先另存版本，再修改量测。":
      "普通同名点、平面和高程控制须有两景及以上的直接量测。已人工复核的点在后续自动筛选中单独保留。留出点仅用于相应检查，不能证明独立绝对精度。";
  }
  function zoom(s,delta){
    const z=el("size"),n=Math.min(z.length-1,Math.max(0,z.selectedIndex+delta));
    if(n!==z.selectedIndex){z.selectedIndex=n;rescale(s);}
  }
  function rescale(s){
    for(const p of s.panes)if(!p.full)read(s,p,p.center);
  }
  function draw(p,s){
    const canvas=p.field("canvas");
    // Equal horizontal and vertical scale, including after a change in dialog size.
    const w=Math.max(1,canvas.clientWidth*2),h=Math.max(1,canvas.clientHeight*2);
    if(w!==canvas.width||h!==canvas.height){canvas.width=w;canvas.height=h;}
    const ctx=canvas.getContext("2d");
    ctx.fillStyle="#0d1117";ctx.fillRect(0,0,w,h);
    if(!p.picture||!p.bounds)return;
    const data=p.bounds;
    const scale=Math.min(w/data.width,h/data.height);
    const ox=(w-scale*data.width)/2,oy=(h-scale*data.height)/2;
    p.screen={scale,ox,oy};
    ctx.imageSmoothingEnabled=p.full;
    ctx.drawImage(p.picture,ox,oy,scale*data.width,scale*data.height);
    const m=find(s,p.i);
    if(!m)return;
    const x=ox+(m.sample-data.left+.5)*scale,y=oy+(m.line-data.top+.5)*scale;
    ctx.save();ctx.translate(x,y);
    ctx.beginPath();ctx.arc(0,0,16,0,Math.PI*2);
    for(let i=0;i<4;i++){ctx.moveTo(5,0);ctx.lineTo(32,0);ctx.rotate(Math.PI/2);}
    ctx.lineWidth=6;ctx.strokeStyle="#000a";ctx.stroke();
    ctx.lineWidth=3;ctx.strokeStyle=m.active?"#4df9df":"#ffac61";ctx.stroke();
    ctx.restore();
  }
  async function read(s,p,center){
    const seq=++p.seq,info=s.network.images[p.i],full=!center;
    const live=()=>alive(s)&&seq===p.seq;
    p.picture=null;p.bounds=null;p.screen=null;p.full=full;draw(p,s);
    p.field("loading").textContent=full?"正在读取全图…":"正在读取原图…";
    p.field("overview").textContent=full?"定位到量测":"全图定位";
    let url;
    try{
      let blob,data;
      if(full){
        blob=await s.overview(p.i,s.abort.signal);
        data={left:0,top:0,width:info.width,height:info.height};
      }else{
        p.center=[Math.max(0,Math.min(info.width-1,center[0])),Math.max(0,Math.min(info.height-1,center[1]))];
        data=await s.call("patch",{index:p.i,sample:p.center[0],line:p.center[1],side:Number(el("size").value)});
        if(!live())return;
        blob=new Blob([Uint8Array.from(atob(data.png),c=>c.charCodeAt(0))],{type:"image/png"});
      }
      if(!live())return;
      url=URL.createObjectURL(blob);
      const image=new Image();
      await new Promise((ok,fail)=>{image.onload=ok;image.onerror=()=>fail(Error("原图解码失败"));image.src=url;});
      if(!live())return;
      p.bounds=data;p.picture=image;draw(p,s);
      p.field("loading").textContent=full?"全图 · 点击定位后量测":
        `${data.width} × ${data.height} · 定位像元 [${data.sample}, ${data.line}] · ${data.raw===null?"无效":Number(data.raw.toPrecision(6))}`;
    }catch(e){if(live())p.field("loading").textContent=e.message;}
    finally{if(url)URL.revokeObjectURL(url);}
  }
  function locate(s,p){
    const m=find(s,p.i);
    read(s,p,m?[m.sample,m.line]:p.center);
  }
  function swap(s,p,i){
    const other=s.panes.find(q=>q!==p&&q.i===i),before=p.i;
    p.i=i;p.center=null;p.field("scene").value=i;
    if(other){other.i=before;other.center=null;other.field("scene").value=before;locate(s,other);}
    locate(s,p);refresh(s);
  }
  function setXY(s,p,x,y,apply=false){
    if(!alive(s)||s.pending)return;
    const info=s.network.images[p.i];
    if(locked(s,p.i))return msg("该量测已锁定，请先解锁另存。",true);
    if(!apply&&s.coordinates.has(p.i))return msg("请先应用输入的坐标，或在坐标框按 Esc 撤回输入。",true);
    if(!Number.isFinite(x)||!Number.isFinite(y)||x<0||x>info.width-1||y<0||y>info.height-1)
      return msg(`列须在 0–${info.width-1}，行须在 0–${info.height-1}。请核对第 ${p.i+1} 景。`,true);
    s.coordinates.delete(p.i);
    const prior=find(s,p.i);
    if(prior&&x===prior.sample&&y===prior.line){msg();refresh(s);return true;}
    edit(s,()=>{
      const m=find(s,p.i);
      if(m)Object.assign(m,{sample:x,line:y});
      else s.draft.measures.push({index:p.i,sample:x,line:y,sigma_x:1,sigma_y:1,rho:0,active:true,locked:false});
    });
    return true;
  }

  function pane(s,i){
    const box=node("section",undefined,"cme-pane");
    box.innerHTML=`
      <div class="cn-row"><select data-field="scene" aria-label="量测影像"></select><button data-field="overview">全图定位</button></div>
      <canvas data-field="canvas" width="720" height="520" tabindex="0" aria-label="原图量测窗口"></canvas>
      <div data-field="loading" class="muted"></div>
      <div class="cn-row cme-xy">
        <label>列<input data-field="sample" type="number" step="any"></label>
        <label>行<input data-field="line" type="number" step="any"></label>
        <button data-field="confirm">应用坐标</button>
      </div>
      <div class="cn-row cme-options">
        <label class="check"><input data-field="active" type="checkbox">启用</label>
        <label class="check"><input data-field="locked" type="checkbox">锁定</label>
        <span data-field="history" class="muted"></span>
      </div>
      <details><summary>量测标准差与相关性</summary><div class="cn-row cme-xy">
        <label>列 σ / px<input data-field="sigma_x" type="number" min=".001" max="1000" step="any"></label>
        <label>行 σ / px<input data-field="sigma_y" type="number" min=".001" max="1000" step="any"></label>
        <label>相关系数 ρ<input data-field="rho" type="number" min="-.999" max=".999" step="any"></label>
      </div><p class="muted">初值为 1 px 和零相关，仅记录权重假设，是否参与解算以运行报告为准。</p></details>`;
    const field=k=>box.querySelector(`[data-field="${k}"]`),p={box,i,field,seq:0,center:null};
    const picker=field("scene"),canvas=field("canvas");
    s.network.images.forEach((info,k)=>{
      const o=node("option",`${k+1} · ${info.name}${info.space==="map_raster"?" · 地图格网":""}`);o.value=k;picker.append(o);
    });
    picker.value=i;picker.onchange=()=>swap(s,p,Number(picker.value));
    field("overview").onclick=()=>p.full?locate(s,p):read(s,p,null);
    const apply=()=>{
      const value=k=>field(k).value===field(k).dataset.saved&&find(s,p.i)?find(s,p.i)[k]:field(k).valueAsNumber;
      if(setXY(s,p,value("sample"),value("line"),true))locate(s,p);
    };
    field("confirm").onclick=apply;
    for(const name of ["sample","line"]){
      field(name).onkeydown=e=>{
        if(e.key==="Enter"){e.preventDefault();apply();}
        if(e.key==="Escape"&&s.coordinates.delete(p.i)){
          e.preventDefault();e.stopPropagation();msg();refresh(s);
        }
      };
      field(name).oninput=()=>{
        // An unapplied input belongs to this scene, even if the panes swap.
        const raw={};
        for(const k of ["sample","line"]){
          const input=field(k);
          if(input.value!==input.dataset.saved||input.validity.badInput)raw[k]=input.value;
        }
        if(Object.keys(raw).length)s.coordinates.set(p.i,raw);else s.coordinates.delete(p.i);
        s.preview=null;buttons(s);
        msg(s.coordinates.size?"按回车或点击「应用坐标」确认输入，Esc 撤回本景输入。":"");
      };
    }
    for(const name of ["active","locked","sigma_x","sigma_y","rho"]){
      const input=field(name);
      input.onchange=()=>{
        if(!input.checkValidity()||input.value===""){refresh(s);return msg("请在规定范围内设置标准差和相关系数。",true);}
        edit(s,()=>find(s,p.i)[name]=input.type==="checkbox"?input.checked:input.valueAsNumber);
      };
    }
    const point=e=>{
      const rect=canvas.getBoundingClientRect();
      return [(e.clientX-rect.left)/rect.width*canvas.width,(e.clientY-rect.top)/rect.height*canvas.height];
    };
    let origin=null;
    canvas.onpointerdown=e=>{
      if(e.button!==0||!p.screen)return;
      canvas.focus();canvas.setPointerCapture(e.pointerId);origin=point(e);
    };
    canvas.onpointercancel=()=>origin=null;
    canvas.onpointerup=e=>{
      if(!origin||!p.screen)return;
      const [x,y]=point(e),dx=x-origin[0],dy=y-origin[1];origin=null;
      const {scale,ox,oy}=p.screen,{left,top,width,height}=p.bounds;
      if(!p.full&&Math.hypot(dx,dy)>5){
        for(const q of el("sync").checked?s.panes:[p])if(!q.full&&q.center)
          read(s,q,[q.center[0]-dx/scale,q.center[1]-dy/scale]);
        return;
      }
      const u=(x-ox)/scale,v=(y-oy)/scale;
      if(u<0||v<0||u>=width||v>=height)return;
      const sample=left+Math.min(width-1,Math.max(0,u-.5)),line=top+Math.min(height-1,Math.max(0,v-.5));
      if(p.full)read(s,p,[sample,line]);else setXY(s,p,sample,line);
    };
    canvas.onwheel=e=>{if(!p.full){e.preventDefault();zoom(s,e.deltaY<0?-1:1);}};
    canvas.onkeydown=e=>{
      const m=find(s,p.i),delta={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowDown:[0,1],ArrowUp:[0,-1]}[e.key];
      if(!m||!delta||p.full)return;
      e.preventDefault();const size=e.shiftKey?1:.1;
      setXY(s,p,m.sample+delta[0]*size,m.line+delta[1]*size);
    };
    return p;
  }
  async function submit(save){
    const s=session;
    if(s.pending||!changed()||(save&&!s.preview))return;
    if(s.coordinates.size){
      const i=s.coordinates.keys().next().value;
      const p=s.panes.find(q=>q.i===i)||s.panes[1];
      if(p.i!==i)swap(s,p,i);
      p.field(Object.keys(s.coordinates.get(i))[0]).focus();
      return msg("请先应用第 "+(i+1)+" 景的列、行坐标，或按 Esc 撤回输入。",true);
    }
    if(s.draft.ground&&surveyFields.some(input=>!input.reportValidity()))return msg("请填写完整地控资料及有效的标准差。",true);
    for(const p of s.panes){
      if(["sample","line"].some(k=>p.field(k).value!==p.field(k).dataset.saved))
        return msg("请先应用修改后的列、行坐标。",true);
    }
    s.pending=true;buttons(s);msg(save?"正在另存…":"正在复核原图像元和连接关系…");
    try{
      const data=await s.call("edit",{draft:s.draft,save,preview:s.preview});
      if(!alive(s))return;
      if(save){
        close();s.saved(data);return;
      }
      s.preview=data.preview;
      const b=s.network.summary,a=data.summary,track=data.track;
      const warn=track.status==="inactive"||track.status==="split"||a.components.length>b.components.length;
      const details=data.metrics.map(m=>`${m.left+1}–${m.right+1} ${m.error===null?"无模型":fmt(m.error)+" px"}`);
      const high=data.metrics.some(m=>m.error>s.network.filters.error);
      const note=track.status==="split"?"直接连接断开，整点暂停使用。":track.status==="inactive"?"启用量测不足，整点暂停使用。":
          high?"超出自动匹配偏差门槛，请复核后再保留。":"";
      msg(`${stateName[track.status]} · 拟合点 ${b.points} → ${a.points} · 量测 ${b.measures} → ${a.measures} · 连通组 ${b.components.length} → ${a.components.length}。 ${note}`+
        (details.length?" 对原二维模型的偏差　"+details.join("，"):""),warn||high);
    }catch(e){if(alive(s))msg(e.message,true);}
    finally{if(alive(s)){s.pending=false;buttons(s);}}
  }
  function close(){
    session?.abort.abort();session?.observer.disconnect();session=null;dialog.close();el("panes").replaceChildren();
  }
  function askClose(){
    if(session?.pending)return;
    if(!changed()||confirm("放弃未另存的量测修改？"))close();
  }
  function reviewBatch(s,pair){
    const bar=el("batch"),review=pair.review;
    bar.replaceChildren();bar.hidden=!review;
    if(!review)return;
    const {position,total,navigate,peer,rejected,length}=review;
    const label=`复核 ${position+1} / ${total} · 第 ${pair.left+1} 景 · ${rejected?"已剔除":"已采用"} · ${fmt(length)} px`;
    bar.append(node("strong",label));
    if(total>1){
      for(const delta of [-1,1]){
        const target=position+delta,button=node("button",delta===1?"下一条":"上一条");
        button.disabled=target<0||target>=total;
        button.onclick=()=>{
          if(!alive(s)||s.pending||changed()&&!confirm("放弃未另存的量测修改并切换到另一条？"))return;
          close();navigate(target);
        };
        bar.append(button);
      }
    }
    if(peer==null)bar.append(node("span","右窗无同组直接量测依据，仅供浏览。","muted"));
  }
  function open(network,track,pair,call,overview,saved){
    close();
    const draft={track_id:track.track_id,new:!track.measures.length,purpose:track.purpose,locked:track.locked,
      ground:clone(track.ground??null),measures:track.measures.map(m=>Object.fromEntries(fields.map(k=>[k,m[k]]))),links:clone(track.links)};
    const s=session={network,track,draft,call,overview,saved,initial:JSON.stringify(draft),
      abort:new AbortController(),undo:[],redo:[],preview:null,pending:false,coordinates:new Map()};
    el("title").textContent=draft.new?"新增同名点":"原图量测";
    reviewBatch(s,pair);
    el("code").textContent=draft.track_id;
    const g=track.evidence;
    el("evidence").hidden=!g;el("evidence").open=false;
    const body=el("provenance");body.replaceChildren();
    if(g){
      const algorithm={rootsift:"RootSIFT",kaze:"KAZE",phase:"相位相关",gradient:"方向梯度",crater:"MatchCrater 提名",landmark:"坑附近纹理"};
      for(const item of [g,...(track.edge_evidence||[])]){
        const g=item,scenes=g.scenes||track.links[0];
        body.append(node("p",`${algorithm[g.method]} · 正反相关 ${fmt(g.corr)} / ${fmt(g.reverse_corr)} · 主次峰差 ${fmt(g.gap)} · 双向误差 ${fmt(g.roundtrip)} 正射像素`));
        if(g.crater){
          const info=g.crater;
          const signal=({intensity:"亮度",directional:"方向梯度",agree:"双法一致"})[info.signal];
          body.append(node("p",`坑号 ${info.ids.join(" ↔ ")} · ${info.methods.map(m=>m==="vote"?"投票":"三角图").join(" + ")} · ${signal}精配。坑框只用于定位，采用其附近纹理的原像量测。`));
          info.transfer?.forEach((v,i)=>{
            if(v)body.append(node("p",`第 ${scenes[i]+1} 景 · 原检测框中心 ${v.original.map(fmt).join(", ")} · 转到当前图时局部位移 ${v.offset_px.map(fmt).join(", ")} px · 双向相关 ≥ ${fmt(v.correlation)} · 往返 ${fmt(v.roundtrip_px)} px`));
          });
        }
        g.native.forEach(([x,y,d,rt],i)=>body.append(node("p",`第 ${scenes[i]+1} 景 · 地图 XY ${g.xy[i].map(fmt).join(", ")} m · 原像 ${fmt(x)}, ${fmt(y)} · 往返 ${fmt(rt)} px / ${fmt(d)} m`)));
      }
      body.append(node("p","保留首次自动量测的证据。后续人工修改请重新核对相机与检验范围。","muted"));
    }
    const ids=draft.measures.map(m=>m.index);
    const indices=!pair.proposal&&!pair.review&&ids.length&&!([pair.left,pair.right].every(i=>ids.includes(i)))?ids.slice(0,2):[pair.left,pair.right];
    if(indices.length===1)indices.push(indices[0]===0?1:0);
    s.panes=indices.map(i=>pane(s,i));el("panes").replaceChildren(...s.panes.map(p=>p.box));
    s.observer=new ResizeObserver(()=>{if(alive(s))for(const p of s.panes)draw(p,s);});
    s.panes.forEach(p=>s.observer.observe(p.field("canvas")));
    el("size").value="129";el("scroll").scrollTop=0;
    msg();dialog.showModal();refresh(s);
    if(draft.new&&pair.center){
      s.panes[0].center=pair.center;
      if(pair.peerCenter)s.panes[1].center=pair.peerCenter;
      msg((pair.peerCenter?"右窗仅按直接拟合点插值估位，未新增量测。":"已定位到所选位置。")+
        "请在两景中独立量测同一地物，再建立连接。");
    }
    if(pair.proposal){
      const xy=pair.proposal.native;
      s.panes.forEach((p,i)=>{p.center=xy[i];});
      msg("隔离提名仅用于定位，未写入量测。原像列、行（0 基） "+xy.map(v=>v.map(fmt).join(", ")).join(" ↔ ")+
          "。已有量测优先居中，须人工核对对应地物。");
    }
    for(const p of s.panes)locate(s,p);
  }
  el("purpose").onchange=()=>edit(session,()=>session.draft.purpose=el("purpose").value);
  el("lock").onchange=()=>edit(session,()=>session.draft.locked=el("lock").checked);
  el("center").onclick=()=>session.panes.forEach(p=>locate(session,p));
  el("link").onclick=()=>edit(session,()=>session.draft.links.push(link(...session.panes.map(p=>p.i))));
  el("size").onchange=()=>rescale(session);
  el("undo").onclick=()=>restore(true);el("redo").onclick=()=>restore(false);
  el("review").onclick=()=>submit(false);el("save").onclick=()=>submit(true);
  el("close").onclick=askClose;dialog.oncancel=e=>{e.preventDefault();askClose();};
  window.measurementUI={open,close,changed,stateName};
})();
