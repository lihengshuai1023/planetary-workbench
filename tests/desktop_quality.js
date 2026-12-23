(async()=>{
  const t=window.archiveTest={},fixture=window.archiveFixture;
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function wait(check,step){
    t.stage=step;
    for(let i=0;i<360;i++){if(check())return;await delay(60);}
    throw Error(step+" / "+$("sensor-status").textContent);
  }
  function assert(value,label){if(!value)throw Error(label);}
  try{
    await openTask(fixture.task);
    document.querySelector("[data-section=results-panel]").click();
    const links=()=>document.querySelectorAll("#prod-results [data-quality]");
    await wait(()=>links().length===fixture.count,"显示原像质量图入口");
    for(let i=0;i<fixture.count;i++){
      links()[i].click();
      const panel=$("sensor-dialog"),map=$("sensor-map");
      await wait(()=>panel.open&&!$("sensor-content").hidden&&$("sensor-thumb").naturalHeight,"加载质量图");
      assert(panel.scrollWidth<=panel.clientWidth+1,"弹窗横向溢出");
      const before=$("sensor-position").textContent;
      map.dispatchEvent(new KeyboardEvent("keydown",{key:"ArrowUp",bubbles:true}));
      assert($("sensor-position").textContent!==before,"移动检查区块");
      for(const field of ["missing","his","noise","texture"]){
        $("sensor-field").value=field;
        $("sensor-field").dispatchEvent(new Event("change"));
        assert($("sensor-rows").querySelector(".sensor-active"),"当前指标未高亮");
      }
      if(fixture.snapshots){
        await delay(300); t.capture="quality-"+i;
        await wait(()=>!t.capture,"界面截图");
      }
      const old=map.height;
      $("sensor-zoom").value="4"; $("sensor-zoom").dispatchEvent(new Event("change"));
      assert(map.height>old&&$("sensor-scroll").scrollTop>0,"放大未定位到当前行");
      panel.querySelector("[data-close]").click();
      await wait(()=>!panel.open,"关闭");
      await delay(70);
    }
    assert(document.querySelectorAll("#prod-results .camera-trace-plot").length===fixture.count,"相机表诊断曲线缺失");
    document.querySelector("[data-section=input-panel]").click();
    const group=$("product-dialog");
    for(const [input,clone] of fixture.pairs){
      for(const key of [input,clone]){
        const btn=document.querySelector('[data-camera-sampling="'+key+'"]');
        assert(btn,"缺少采样入口");
        btn.closest("details").open=true;
        btn.click();
        await wait(()=>group.open&&group.querySelector(".camera-trace-plot"),"采样"+key);
        if(key===clone){
          const compare=[...group.querySelectorAll("button")].find(b=>b.textContent.includes("对比本任务"));
          compare.click();
          await wait(()=>compare.parentElement.textContent.includes("共同点 25/25"),"核对同景版本");
          assert(compare.parentElement.textContent.includes("均方根 0 m"),"同相机出现不一致");
        }
        group.close();
      }
    }
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  t.done=true;
})();void 0;
