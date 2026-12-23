// In a scratch library, verify the displayed source mask against the original grid.
(async()=>{
  const s=window.archiveTest={},f=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const check=(ok,label)=>{if(!ok)throw Error(label+" | "+$("rv-message").textContent);};
  const until=async(fn,label)=>{for(let i=0;i<300;i++){if(fn())return;await wait(100);}check(false,label);};
  const snap=async name=>{if(f.snapshots){await wait(350);s.capture=name;await until(()=>!s.capture,name);}};
  try{
    await openTask(f.task);
    await window.productionUI.showRun(f.sourceReview);
    await until(()=>$("df-source-map"),"主景质量复核入口");
    $("df-source-map").click();
    await until(()=>$("rv-dialog").open&&!$("rv-jump").disabled&&$("rv-map").getAttribute("aria-busy")==="false","等待可定位的格网");
    const [row,col,side,loss,kept]=f.sourceSite;
    const locate=()=>{
      $("rv-jump").click();
      $("rv-row").value=row;$("rv-column").value=col;
    };
    locate();
    $("rv-column").value=Number($("rv-column").max)+1;
    $("rv-go").click();
    check(!$("rv-location").hidden&&$("rv-message").textContent.includes("列号"),"放过了图幅外列号");
    $("rv-column").value=col;$("rv-row").value=row+.25;$("rv-go").click();
    check(!$("rv-location").hidden&&$("rv-message").textContent.includes("行号"),"放过了非整数行号");
    $("rv-row").value=row;$("rv-row").dispatchEvent(new Event("input",{bubbles:true}));
    check(!$("rv-message").classList.contains("error"),"已修正但仍显示行列错误");
    await snap("source-coordinates");
    $("rv-go").click();
    await until(()=>$("rv-source-compare"),"未回到指定的两景对照点");
    const original=$("rv-readout").textContent;
    $("rv-jump").click();
    check(+$("rv-row").value===row&&+$("rv-column").value===col,"回填行列不符");
    $("rv-abort-jump").click();
    const crop=()=>$("rv-source-crop"),risk=()=>$("rv-source-risk"),range=()=>$("rv-source-range").textContent;
    const box=async()=>{
      $("rv-source-compare").click();
      await until(()=>$("rv-sources")?.getAttribute("aria-busy")==="false"&&$("rv-sources").querySelector("canvas"),"打开原始正射");
      const canvas=$("rv-sources").querySelectorAll("canvas")[1],b=canvas.getBoundingClientRect();
      for(const [type,k] of [["pointerdown",1],["pointermove",-1],["pointerup",-1]]){
        const t=.5+k*(side-1)/(2*canvas.width);
        canvas.dispatchEvent(new PointerEvent(type,{pointerId:5,pointerType:"mouse",button:0,isPrimary:true,
          clientX:b.left+b.width*t,clientY:b.top+b.height*t,bubbles:true}));
      }
      check(range().startsWith(side+" × "+side+" 格")&&!crop().hidden,"框选不准确 "+range());
      check(!risk().hidden&&risk().textContent.includes("至少丢失 "+loss+" 格"),"风险不符 "+risk().textContent);
    };
    await box();
    const before=range();
    await snap("source-missing");
    const canvas=$("rv-sources").querySelector("canvas");
    const marked=canvas.toDataURL();
    $("rv-source-mark-loss").click();
    check(marked!==canvas.toDataURL()&&range()===before,"隐藏标红区后，底图或统计出错");
    $("rv-source-mark-loss").click();
    check(marked===canvas.toDataURL(),"重新显示缺测位置后不同");
    $("rv-sources").querySelectorAll("select")[1].value="swipe";
    $("rv-sources").querySelectorAll("select")[1].dispatchEvent(new Event("change"));
    check(!risk().hidden&&range()===before,"卷帘丢失原框和风险");
    await snap("source-swipe-risk");
    crop().click();
    check(risk().hidden&&crop().textContent==="恢复原框"&&range().endsWith(kept+" / "+kept),"缩框错误 "+range());
    await snap("source-cropped");
    crop().click();
    check(!risk().hidden&&range()===before,"恢复原框时丢失覆盖提醒");
    $("rv-source-lock").click();
    await until(()=>$("rv-fix-evidence"),"锁定原框");
    check($("rv-fix-evidence").textContent.includes("至少丢失 "+loss+" 格"),"预演前风险提示未保留");
    $("rv-fix-cancel").click();
    await until(()=>$("rv-source-compare"),"撤销后返回对照");
    check($("rv-readout").textContent===original,"撤销后位置漂移");
    await box();crop().click();s.after=range();
    $("rv-source-lock").click();
    await until(()=>$("rv-fix-evidence"),"锁定缩框");
    check($("rv-fix-evidence").textContent.includes("均有备选原值")&&$("rv-fix-start").disabled,"误用了整框状态");
    $("rv-fix-plan").click();
    await until(()=>!$("rv-fix-plan").disabled,"预演局部返工");
    check(!$("rv-fix-start").disabled,"缩框后未通过检查 "+$("rv-readout").textContent.slice(-200));
    await snap("source-preflight");
    $("rv-fix-cancel").click();
    $("rv-close").click();s.before=before;s.ok=true;
  }catch(e){s.error=String(e)+" "+e.stack;}finally{s.done=true;}
})();void 0;
