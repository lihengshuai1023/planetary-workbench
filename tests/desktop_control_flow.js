// User-facing controls in the real WebKit UI. Only network and camera data are simulated.
(async()=>{
  const f=window.archiveFixture,t=window.archiveTest={steps:[],submitted:[],size:[innerWidth,innerHeight]};
  const c=k=>$("cn-"+k),j=k=>$("jnt-"+k),q=s=>document.querySelector(s);
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const shown=e=>!!e?.getClientRects().length,ready=e=>shown(e)&&!e.disabled;
  const until=async(test,title)=>{
    for(let n=0;n<180;n++){if(test())return;await wait(45);}
    throw Error(title);
  };
  const focus=async e=>{
    check(ready(e),"不可操作 "+e?.id);
    e.scrollIntoView({block:"center",inline:"nearest",behavior:"instant"});e.focus({preventScroll:true});
    await wait(130);const r=e.getBoundingClientRect();
    check(e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)),"控件被遮挡 "+(e.id||e.textContent));
  };
  const click=async e=>{await focus(e);e.click();await wait(125);};
  const emit=e=>{for(const type of ["input","change"])e.dispatchEvent(new Event(type,{bubbles:true}));};
  const choose=async(e,value)=>{await focus(e);e.value=value;check(e.value===value,"缺少选项 "+value);emit(e);await wait(125);};
  async function shot(name){
    await wait(230);
    for(const e of [$("control-panel"),c("settings-scroll"),q(".cn-side"),j("dialog"),j("scroll")])
      if(shown(e)&&e.scrollWidth>e.clientWidth+2){
        const end=e.getBoundingClientRect().left+e.clientWidth-e.scrollLeft;
        const outside=[...e.querySelectorAll("*")].filter(n=>shown(n)&&n.getBoundingClientRect().right>end+1)
          .slice(0,10).map(n=>[n.id||n.className||n.tagName,Math.round(n.getBoundingClientRect().right-end)]);
        const overflow=[...e.querySelectorAll("*")].filter(n=>shown(n)&&n.scrollWidth>n.clientWidth+1)
          .slice(0,20).map(n=>[n.id||n.className||n.tagName,n.scrollWidth,n.clientWidth,Math.ceil(n.getBoundingClientRect().right)]);
        throw Error("横向溢出 "+(e.id||e.className)+" "+e.scrollWidth+"/"+e.clientWidth+" "+JSON.stringify([outside,overflow]));
      }
    const head=q(".cn-head").getBoundingClientRect();
    for(const e of [...q(".cn-head").children].filter(shown)){
      const r=e.getBoundingClientRect();
      check(r.left>=head.left-1&&r.right<=head.right+1&&r.top>=head.top-1&&r.bottom<=head.bottom+1,"顶栏控件被裁切 "+e.id);
    }
    const panel=j("dialog").open?j("dialog"):$("control-panel");
    t.steps.push({name,focus:document.activeElement.id,primary:[...panel.querySelectorAll("button.primary")].filter(ready).map(v=>v.id),
      note:(panel===j("dialog")?j("hint"):shown(c("review"))?c("note"):c("build-note")).innerText});
    if(f.snapshots){t.capture=name;await until(()=>!t.capture,"截图 "+name);}
  }
  const original=api,get=window.fetch,ask=window.confirm,bind=window.productionUI.useNetwork;
  const inputs=Array.from({length:13},(_,i)=>({id:"cube"+i,name:"演示相机-"+(i+1)+".cub",
    path:"演示/相机 "+(i+1)+".cub",selected:i<2,eligible:true}));
  const key="a".repeat(32),version="b".repeat(32),path="tasks/"+f.task+"/control";
  const state={inputs:[],runs:[],max_edges:768,prefix:null};
  const matches=Array.from({length:36},(_,i)=>[20+i%6*20,20+Math.floor(i/6)*20,22+i%6*20,
    21+Math.floor(i/6)*20,.6,.5,"P"+i,""]);
  const net={task_id:f.task,run_id:key,version,
    images:inputs.slice(0,2).map(row=>({...row,width:150,height:150,space:"unprojected_cube",measures:36,coverage:56.25})),
    filters:{ratio:.78,error:4,min_pair:12,min_views:2,cell_limit:20},
    summary:{points:36,measures:72,kept:36,connected:true,components:[[0,1]],warnings:[],candidates:36},
    points:matches.map(r=>({id:r[6],measures:[[0,...r.slice(0,2)],[1,...r.slice(2,4)]]})),
    pairs:[{left:0,right:1,model:"affine",total:36,kept:36,median_px:.5,p95_px:.5,coverage:56.25,matches}]};
  const now=new Date().toISOString(),saved={id:key,inputs:net.images,created_at:now,status:"succeeded",versions:[{id:version,summary:net.summary}]};
  const running={id:"c".repeat(32),inputs:net.images,created_at:now,status:"running",versions:[],total:7,completed:3,message:"正在匹配"};
  const job={id:"d".repeat(32),created_at:now,version,status:"running",completed:1,total:8,message:"正在求解",options:{mode:"joint"}};
  const old={...job,id:"e".repeat(32),status:"failed",message:"已中断的演示记录"};
  let jobs=[],fail=true,conflict=true;
  const guard=key=>{t.submitted.push(key);throw Error("不允许提交 "+key);};
  const copy=obj=>JSON.parse(JSON.stringify(obj));
  try{
    await openTask(f.task);
    const picture=document.createElement("canvas");picture.width=picture.height=150;
    const ctx=picture.getContext("2d");ctx.fillStyle="#505050";ctx.fillRect(0,0,150,150);
    ctx.fillStyle="#eee";ctx.fillText("模拟数据",6,14);
    const png=await new Promise(resolve=>picture.toBlob(resolve));
    window.fetch=(url,options)=>String(url).startsWith("/api/"+path+"/"+key+"/image/")?
      Promise.resolve(new Response(png)):get(url,options);
    window.confirm=msg=>guard("意外确认 "+msg);
    api=async(route,method="GET",body)=>{
      if(!route.startsWith(path))return original(route,method,body);
      if(route===path&&method==="GET")return copy(state);
      if(route===path+"/runs"&&method==="GET")return copy(state.runs);
      if(route===path+"/"+key+"/review"&&body.version===version)return copy(net);
      if(route===path+"/"+key+"/solutions"&&method==="GET"){
        if(fail)throw Error("模拟记录暂不可用");
        return copy(jobs);
      }
      if(route===path+"/"+key+"/solutions/preview"){
        if(conflict)throw Error("各景形状面不同，请选择共同地形");
        return {surface:{name:"相机椭球"},tracks:{tune:0,check:0},groups:[{ids:[0,1],anchor:0,automatic:true,
          count:36,edges:1}],shapes:["相机椭球","相机椭球"],estimate_bytes:2147483648,
          warnings:["未单独留出终检点。"],reviewed:"stub"};
      }
      return guard(route);
    };
    window.productionUI.useNetwork=async(ids,ref,valid)=>{
      check(valid()&&ids.join()==="cube0,cube1"&&ref.version===version&&ref.run_id===key,"双景带入错位");
      t.handOff=ids;return false;
    };
    const nav=q('[data-section="control-panel"]');
    if($("sidebar").hidden)await click($("toggle-tasks"));
    if(!shown(nav))await click($("nav-more"));
    await click(nav);
    await until(()=>ready(c("add-images")),"空任务导入入口");
    check(!shown(c("history"))&&!shown(c("strategy"))&&!shown(c("start")),"空任务显示不可用操作");
    await shot("cn-01-empty");
    state.inputs=inputs;await click(c("refresh"));
    await click(c("selected"));
    check(c("start").disabled&&ready(c("configure"))&&c("chosen").children.length===2,"依赖或勾选状态");
    await shot("cn-02-missing");
    state.prefix="fixture";await click(c("refresh"));
    check(ready(c("start"))&&ready(c("plan"))&&!c("strategy").open,"两景需要额外配置");
    await shot("cn-03-pair");
    await click(q("#cn-import-box > summary"));
    const files=new DataTransfer();files.items.add(new File(["id,file"],"导入测试.csv",{type:"text/csv"}));
    c("import-file").files=files.files;emit(c("import-file"));
    check(ready(c("import"))&&c("start").disabled&&!shown(c("start"))&&!shown(c("plan")),"选表后自动匹配仍可误触");
    await focus(c("import"));await shot("cn-04-measures");
    await click(c("import-clear"));
    check(ready(c("start"))&&!shown(c("import"))&&!c("import-file").files.length,"移除量测表未恢复");
    await click(q("#cn-import-box > summary"));await click(c("all"));
    check(c("chosen").children.length===13&&c("start").textContent.includes("预览")&&!shown(c("plan")),"多景预览入口");
    await click(q("#cn-strategy > summary"));await focus(c("neighbors"));await shot("cn-05-multi");
    state.runs=[saved,running];await click(c("refresh"));
    await choose(c("history"),key+"/"+version);
    await until(()=>ready(c("adjust")),"双景全网下的平差入口");
    check(!shown(c("pair-tools"))&&!shown(c("cancel"))&&ready(c("watch")),"历史页可误停其他构网");
    await focus(c("adjust"));await shot("cn-06-network");
    await click(c("adjust"));check(t.handOff&&c("message").textContent.includes("取消"),"取消带入未反馈");
    await click([...c("point").querySelectorAll("button")].find(b=>b.textContent==="标记剔除"));
    check(ready(c("save"))&&ready(c("reset"))&&!shown(c("adjust"))&&!shown(c("bundle")),"未保存量测可误用");
    check(document.activeElement===c("mark")&&c("mark").textContent==="撤销标记","剔除后焦点丢失");
    await shot("cn-07-unsaved");await click(c("reset"));check(!window.controlUI.unsaved(),"撤回标记失败");
    state.runs=[saved];await click(c("refresh"));await until(()=>ready(c("bundle")),"打开已保存版本");
    await click(c("bundle"));await until(()=>ready(j("read-again")),"相机记录重试入口");
    check(j("preview").disabled,"历史未知时不应提交");fail=false;await click(j("read-again"));
    await until(()=>ready(j("preview")),"检查方案");
    check(document.activeElement===j("preview"),"重新读取后焦点丢失");
    check(!shown(j("start"))&&!j("reference").open,"新方案未简化");await shot("cn-08-joint");
    await click(j("preview"));check(j("reference").open&&document.activeElement===j("surface"),"地形错误未定位");
    await shot("cn-09-surface");
    await choose(j("surface"),"0");conflict=false;await click(j("preview"));
    check(ready(j("start"))&&document.activeElement===j("review"),"未聚焦核对结果");await shot("cn-10-checked");
    await choose(j("anchors"),"1");check(j("start").disabled&&!shown(j("start")),"新参数沿用旧预览");
    await click(j("close"));jobs=[job,old];await click(c("bundle"));await until(()=>ready(j("cancel")),"恢复进度");
    await choose(j("history"),old.id);check(!shown(j("cancel")),"旧记录可误停当前运行");await shot("cn-11-historical");
    await click(j("records"));check(ready(j("cancel"))&&j("history").value===job.id,"找不到当前运行");
    await click(j("close"));jobs=[{...job,version:"f".repeat(32)}];await click(c("bundle"));
    check(j("preview").disabled&&!shown(j("cancel"))&&j("hint").textContent.includes("ffffffff"),"运行版本错位");
    await shot("cn-12-other");jobs=[];
    await until(()=>ready(j("preview")),"另一版完成后未恢复");await click(j("close"));
    check(!t.submitted.length,"试验误提交操作");t.ok=true;
  }catch(error){
    t.error=[error.message,c("message").textContent,j("hint").textContent,error.stack].join(" / ");
    if(f.snapshots){t.capture="cn-stop";await until(()=>!t.capture,"截图");}
  }finally{
    api=original;window.fetch=get;window.confirm=ask;window.productionUI.useNetwork=bind;t.done=true;
  }
})();void 0;
