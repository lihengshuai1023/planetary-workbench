(async()=>{
  const t=window.archiveTest={},fixture=window.archiveFixture;
  const sleep=ms=>new Promise(res=>setTimeout(res,ms));
  function assert(ok,label){if(!ok)throw Error(label);}
  async function wait(fn,label){
    t.stage=label;
    for(let i=0;i<140;i++){if(fn())return;await sleep(70);}
    throw Error(label+" · "+$("prod-error").textContent+" · "+$("prod-hint").textContent);
  }
  async function snap(name){
    if(!fixture.snapshots)return;
    await sleep(400); t.capture=name;await wait(()=>!t.capture,"截图");
  }
  function change(key,value){
    const element=$("prod-"+key);
    element.value=value;
    element.dispatchEvent(new Event("change",{bubbles:true}));
  }
  try{
    await openTask(fixture.task);
    document.querySelector("[data-section=results-panel]").click();
    const top=()=>$("prod-compare").querySelector(".trial-top button");
    await wait(()=>top()&&!top().disabled,"读取历史试验");
    await snap("methods");
    const custom=[...$("prod-compare").querySelectorAll("tbody tr")].find(row=>row.textContent.includes("SGBM"));
    (custom?.querySelector("button")||top()).click();
    await wait(()=>!$("production-panel").hidden&&$("prod-hint").textContent.includes("正式生产参数"),"采用参数");
    assert($("prod-start").disabled&&!$("prod-trial").checked,"不得直接运行或保留试验模式");
    assert($("prod-chosen").children.length===2,"左右片丢失");
    if(custom){
      await wait(()=>$("prod-custom-id").value==="custom_sgbm","还原自定义程序");
      assert($("prod-custom-fields").querySelector('[data-key="RADIUS"]').value==="32","自定义参数丢失");
      $("prod-custom-box").scrollIntoView({block:"center"});
      await snap("adopted-sgbm");
      if(innerWidth>=1000){
        const rect=$("prod-chosen").getBoundingClientRect();
        assert(rect.top>=0&&rect.top<innerHeight-80,"左栏滚动时左右片应仍可见");
      }
    }
    $("prod-plan").click();
    await wait(()=>!$("prod-start").disabled,"正式方案");
    if(custom){
      assert($("prod-plan-body").textContent.includes("--radius 32"),"检查方案应显示真实自定义参数");
      const field=$("prod-custom-fields").querySelector('[data-key="RADIUS"]');
      field.value="48";field.dispatchEvent(new Event("input",{bubbles:true}));
      assert($("prod-start").disabled,"改变自定义参数必须重新检查");
    }
    $("prod-trial").click();
    assert($("prod-start").disabled,"试验页继续复用正式计划");
    change("zone","weak");
    for (const key of ["asp_bm","local_mgm"]){
      if(!$("prod-try-"+key).checked)$("prod-try-"+key).click();
    }
    $("prod-plan").click();
    await wait(()=>!$("prod-start").disabled,"试验方案检查");
    assert($("prod-start").textContent==="开始试匹配","试验启动提示");
    assert($("prod-plan-body").textContent.includes("仅试匹配"),"试验范围未明示");
    $("prod-pilot").scrollIntoView({block:"center"});
    await snap("trial-plan");
    assert(document.documentElement.scrollWidth<=innerWidth+1,"全局横向滚动");
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  t.done=true;
})();void 0;
