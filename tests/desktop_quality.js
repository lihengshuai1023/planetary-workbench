(async()=>{
  const t=window.archiveTest={},fixture=window.archiveFixture;
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function wait(check,step){
    t.stage=step;
    for(let i=0;i<360;i++){if(check())return;await delay(60);}
    throw Error(step+" / "+$("sensor-status").textContent);
  }
  function assert(value,label){if(!value)throw Error(label);}
  async function navigation(map){
    const thumb=$("sensor-thumb"),pane=$("sensor-scroll"),zoom=$("sensor-zoom");
    const box=src=>src.parentElement.getBoundingClientRect(),position=()=>$("sensor-position").textContent;
    const near=(a,b)=>Math.abs(a-b)<1;
    const photo=box(thumb),view=pane.getBoundingClientRect();
    const point={clientX:Math.round(photo.left+photo.width*.6),clientY:Math.round(view.top+view.height*.35)};
    const u=(point.clientX-photo.left)/photo.width,v=(point.clientY-photo.top)/photo.height;
    const before=position();
    for(let n=0;n<20;n++){
      const event=new WheelEvent("wheel",{...point,bubbles:true,cancelable:true,deltaY:-5});
      thumb.dispatchEvent(event);
      assert(event.defaultPrevented,"缩放滚轮不能同时滚动弹窗");
    }
    const scaled=box(thumb),quality=box(map);
    assert(+zoom.value>4&&+zoom.value<8&&scaled.width>photo.width,"滚轮连续缩放");
    assert(near(scaled.left+u*scaled.width,point.clientX)&&near(scaled.top+v*scaled.height,point.clientY),
      "连续缩放时指向的位置漂移");
    assert(near(scaled.top,quality.top)&&near(scaled.width,quality.width)&&near(scaled.height,quality.height),
      "预览与质量图应同步缩放");
    const pointer=(src,type,p)=>src.dispatchEvent(new PointerEvent(type,{...p,pointerId:7,pointerType:"mouse",
      isPrimary:true,button:0,buttons:type==="pointerup"?0:1,bubbles:true}));
    const start={clientX:Math.round(quality.left+u*quality.width),clientY:point.clientY};
    const end={clientX:start.clientX-6,clientY:start.clientY+24};
    pointer(map,"pointerdown",start);await delay(310);
    assert(pane.classList.contains("dragging"),"长按未进入拖动");
    pointer(map,"pointermove",end);pointer(map,"pointerup",end);
    map.dispatchEvent(new MouseEvent("click",{...end,bubbles:true}));
    assert(position()===before&&!pane.classList.contains("dragging"),"缩放或拖动误选了区块");
    assert(near(box(map).left,quality.left-6)&&near(box(map).top,quality.top+24)&&
      near(box(thumb).left,scaled.left-6)&&near(box(thumb).top,scaled.top+24),"拖动时两图没有同步平移");
    pointer(thumb,"pointerdown",point);pointer(thumb,"pointerup",point);
    thumb.dispatchEvent(new MouseEvent("click",{...point,bubbles:true}));
    assert(position()!==before&&document.activeElement===map,"拖动后点按预览应重新选择区块");
    const selected=position();
    $("sensor-reset").click();
    assert(zoom.value==="1"&&box(map).height<=pane.clientHeight&&position()===selected,"整景复位应保留点选结果");
  }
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
      const old=map.getBoundingClientRect().height;
      $("sensor-zoom").value="4"; $("sensor-zoom").dispatchEvent(new Event("change"));
      assert(map.getBoundingClientRect().height>old&&$("sensor-scroll").scrollTop>0,"放大未定位到当前行");
      await navigation(map);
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
