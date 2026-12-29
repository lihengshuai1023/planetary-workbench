(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture,original=api;
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  const wait=async(fn,message)=>{
    for(let i=0;i<100;i++){if(fn())return;await new Promise(done=>setTimeout(done,45));}
    check(false,message);
  };
  const first="a".repeat(32),second="b".repeat(32);
  const camera=letter=>({binding:{id:letter.repeat(32),version:1,run_id:letter.repeat(32),solution_sha256:letter.repeat(64)},
    network_sha256:letter.repeat(64)});
  const left=camera("e"),right=camera("c");
  const extent={output_scope:"images",task_region:null,region:{bounds:{west:12,east:13,south:-5,north:-4}}};
  const reports={stereo:"8".repeat(64),dem:"9".repeat(64)};
  const group={id:second,hash:"d".repeat(64),created:new Date().toISOString(),solution:right.binding.id,...right,
    spacing:10,blocks:["R1C2"],counts:{succeeded:1,failed:1},scene_count:3,pair_count:2,problem:"第二对无交会",
    pairs:[{id:"2".repeat(16),number:1,reports,sensor:"shadowcam",name:"B + C",coverage:91,status:"succeeded"},{id:"3".repeat(16),name:"C + D",status:"failed"}]};
  let sent,stale=true;
  api=async(path,method,body)=>{
    if(path.endsWith("/production/"+first+"/group-sources"))return [group];
    if(path.endsWith("/production/"+first+"/weight-sources"))return [];
    if(path.endsWith("/production/plan")){
      sent=body;return {hash:"f".repeat(64),blockers:[],snapshot:{task_id:f.task,revision:current.revision,options:body,
        ...extent,upstream:{id:first,hash:"a".repeat(64),revision:current.revision},
        additional_parents:[{id:second,hash:group.hash,reports:stale?{...reports,dem:"0".repeat(64)}:{...reports}}],
        camera_solution:{components:[left,right]},groups:[
          {source_run:first,source_pair:"1".repeat(16),source_number:1,sensor:"nac",camera_id:left.binding.id},
          {source_run:second,source_pair:"2".repeat(16),source_number:1,sensor:"shadowcam",camera_id:right.binding.id}],
        grids:{output:{resolution_m:10}},cell_pixels:8,warnings:[],budget:{estimated_bytes:512}},runnable:true};
    }
    const data=await original(path,method,body);
    if(path.endsWith("/workflow-board")){
      data.runs.push({...group,title:"跨组记录",revision:1,current:true,mode:"pairs",status:"partial",group});
    }
    return data;
  };
  try{
    await openTask(f.task);
    window.workbenchView.show("workflow-panel");
    await wait(()=>document.querySelector(".wf-groups"),"缺少多组进度");
    check(document.querySelector(".wf-groups").textContent.includes("第二对无交会"),"未显示失败原因");
    const run={id:first,task_id:f.task,revision:current.revision,hash:"a".repeat(64),snapshot:{...extent,camera_solution:left,grids:{output:{resolution_m:10}},
      images:[{product_id:"A",sensor:"nac"},{product_id:"B",sensor:"nac"}]},
      pair_results:[{id:"1".repeat(16),number:1,sensor:"nac",status:"succeeded",indices:[0,1],coverage:90}]};
    window.terrainFusionUI.actions(run,false);
    $("tf-open").click();$("tf-extra").open=true;
    await wait(()=>$("tf-group-"+second),"来源选择未载入");
    $("tf-group-"+second).click();
    check($("tf-count").textContent.includes("另选 1 组 1 对"),"不应带入失败对");
    check(!$("tf-weight-group").hidden&&$("tf-weighting").options[2].disabled,"未按追加的跨源像对开放局部调权");
    $("tf-weighting").value="local";$("tf-weighting").dispatchEvent(new Event("change",{bubbles:true}));
    check($("tf-weight-bases").hidden,"不应套用单组基线");
    $("tf-check").click();
    await wait(()=>$("tf-message").textContent.includes("回执")&&!$("tf-check").disabled,"失效的 DEM 报告应拦截");
    check($("tf-start").disabled&&$("tf-queue").disabled,"来源不一致时仍可启动或入队");
    stale=false;$("tf-check").click();
    await wait(()=>!$("tf-start").disabled,"未能检查同范围、同版本的跨组方案");
    check(sent.parent_id===first&&sent.additional_runs[0].hash===group.hash&&sent.additional_runs[0].pair_ids[0]===group.pairs[0].id,"跨组引用丢失");
    check(sent.weighting==="local"&&!sent.weight_base,"跨组试验参数错误");
    $("tf-clear-"+second).click();
    check($("tf-weight-group").hidden&&!$("tf-weighting").value,"单源仍有调权参数");
    check($("tf-start").disabled&&$("tf-queue").disabled,"修改选择后仍能提交旧方案");
    $("tf-close").click();
    state.ok=true;
  }catch(e){state.error=String(e);state.stack=e.stack;}
  finally{api=original;state.done=true;}
})();
