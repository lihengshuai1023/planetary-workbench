(async()=>{
  const state=window.archiveTest={},q=s=>document.querySelector(s);
  function check(value,message){if(!value)throw Error(message)}
  const wait=ms=>new Promise(done=>setTimeout(done,ms));
  async function until(ready,step){
    for(let n=0;n<180;n++){
      if(state.error)throw Error(state.error);
      if(ready())return;
      await wait(50);
    }
    throw Error(step+" · "+$("status").textContent+" "+($("ca-error")?.textContent||""));
  }
  function click(selector){
    const el=q(selector);
    check(el?.getClientRects().length&&!el.disabled,"控件不可用 "+selector);
    el.click();
  }
  function input(id,value){
    const field=$(id);
    field.value=value;
    for(const type of ["input","change"])field.dispatchEvent(new Event(type,{bubbles:true}));
  }
  const ca=action=>'[data-ca="'+action+'"]';
  const body=async name=>{
    input("celestial-body",name);
    await until(()=>!$("celestial-body").disabled&&document.body.dataset.body===name,"切换天体 "+name);
  };
  const read=()=>q("#moon-stage .pg-readout")?.textContent||"";
  window.addEventListener("error",event=>{state.error=event.message});
  try{
    await openTask(archiveFixture.moon,{startAt:"study"});
    check($("map-panel").dataset.scene==="flat","已有月球任务应保留二维入口");
    click("#moon-globe");
    await until(()=>read().includes("°"),"三维月球初始化");
    if($("moon-locator").hidden)click("#moon-locate");
    input("moon-lon","271.324");input("moon-lat","-");click("#moon-grid");
    input("moon-longitude","W");
    check($("moon-lon").value==="88.676"&&$("moon-lat").value==="-","经度切换影响草稿");
    click("#moon-submit");check(!$("moon-invalid").hidden,"未提示非法纬度");
    input("moon-lat","-87.27");click("#moon-submit");
    await until(()=>read().includes("87.27°S"),"定位南极");
    click("#moon-flat");
    check(editor.viewKey==="south"&&$("map-view").value==="south","极区联动");
    input("moon-lon","181");input("moon-lat","8.5");click("#moon-submit");
    check(editor.viewKey==="seam"&&$("map-panel").dataset.scene==="flat","跨经线二维定位");
    click("#moon-globe");
    await until(()=>read().includes("181°W"),"球面未定位背面");
    click("#moon-stage .pg-zoom button");
    await until(()=>q("#moon-stage .pg-scale").textContent==="1.30×","球面倍率");
    click("#moon-compare");
    await until(()=>q("#moon-stage .pg-notice").hidden,"同尺度对比");
    click("#moon-back");input("moon-lat","-6.");
    await body("Callisto");
    check($("moon-workspace").hidden&&current.id===archiveFixture.moon,"切换影响月球任务");
    click(ca("tab")+'[data-value="ssi"]');
    input("ca-source","VG1");input("ca-q","c1642211");
    check($("ca-results").textContent.includes("1 景 / 2 个文件")&&$("ca-info").textContent.includes("NAIF"),"旅行者号相机足迹和标签");
    click(ca("clear"));input("ca-scale","10");
    check($("ca-results").textContent.includes("1 景 / 1 个文件"),"10 米档位");
    input("ca-scale","100");
    check($("ca-results").textContent.includes("47 景 / 79 个文件"),"SSI 像元间距筛选");
    click(ca("stereo"));click(ca("pairs"));
    await until(()=>q(ca("pickpair"))&&!$("callisto-workspace").inert,"等待立体候选");
    check($("ca-results").textContent.includes("5 对")&&$("ca-info").textContent.includes("30C0020"),"按几何重叠筛选");
    click(ca("thresholds"));input("ca-minOverlap","95");click("#ca-dialog-body button[type=submit]");
    check($("ca-results").textContent.includes("3 对"),"收紧重叠率");
    click(ca("pickpair"));
    check($("ca-selected").textContent.includes("2 景 / 4 个文件"),"像对带齐各分段");
    click(ca("pairs"));await until(()=>q(ca("pickpage"))&&!$("callisto-workspace").inert,"返回单景");
    click(ca("pickpage"));
    check($("ca-selected").textContent.includes("7 景 / 13 个文件"),"按景保留全部分段");
    click(ca("save"));await until(()=>$("ca-name"),"木卫四任务选择");
    input("ca-name","木卫四分段验证");click("#ca-dialog-body button[type=submit]");
    await until(()=>$("ca-manifest")&&!$("callisto-workspace").inert,"保存清单");
    check($("ca-network").value==="direct"&&$("transfer-network").value==="direct","新下载应默认直连");
    click(ca("start"));
    check($("ca-dialog-body").textContent.includes("13 个文件"),"下载前缺少确认");
    check($("ca-dialog-body").textContent.includes("直连（不走 VPN）"),"确认时未说明直连");
    click(ca("dismiss"));
    input("ca-network","system");
    click(ca("start"));
    check($("ca-dialog-body").textContent.includes("跟随系统（可能走 VPN）"),"未提醒系统线路可能消耗 VPN 流量");
    click(ca("dismiss"));
    await body("Moon");
    check($("transfer-network").value==="direct","木卫四选项影响了月球下载");
    await until(()=>read().includes("181°W"),"恢复月球视心");
    check(q("#moon-stage .pg-scale").textContent==="1.30×"&&$("moon-lat").value==="-6.","倍率或草稿丢失");
    check(!dirty&&!regionDraft&&current.id===archiveFixture.moon,"标记改变了研究区");
    click("#moon-discard");click("#moon-flat");click('[data-mode="rectangle"]');
    check(editor.mode==="rectangle"&&$("moon-locator").hidden,"标记与边界绘制冲突");
    click('[data-mode="pan"]');
    await body("Callisto");
    check($("ca-manifest")?.getClientRects().length,"木卫四清单没有恢复");
    check($("ca-network").value==="system","木卫四线路草稿没有恢复");
    state.ok=true;
  }catch(e){state.error=e.message;state.stack=e.stack}
  finally{state.done=true}
})();void 0;
