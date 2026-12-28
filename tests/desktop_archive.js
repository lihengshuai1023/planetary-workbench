// 在工作台专属临时服务中由 tests/desktop_archive.py 执行。
(async()=>{
  const fixture=window.archiveFixture, state=window.archiveTest={stage:'等待启动'};
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function expect(check,stage){
    state.stage=stage;
    for(let i=0;i<240;i++){
      if(check())return;
      await delay(60);
    }
    throw new Error(stage+' / '+['status','online-status','batch-status','location-status','transfer-message','transfer-error']
      .map(id=>$(id).textContent).join(' / '));
  }
  function check(value,description){if(!value)throw new Error(description);}
  async function pickXml(button,selector){
    $(button).click();
    $('ip-format').value='XML';
    $('ip-format').dispatchEvent(new Event('change',{bubbles:true}));
    if(!$('ip-operation').hidden)$('ip-operation').value='replace';
    await expect(()=>!$('ip-apply').disabled&&$('ip-count').textContent.includes('匹配 1 个文件'),'按格式匹配 XML');
    $('ip-apply').click();
    await expect(()=>!$('image-picker'),'按文件格式勾选');
    const checked=document.querySelectorAll(selector+' input:checked');
    check(checked.length===1&&checked[0].closest('tr').textContent.toLowerCase().includes('.xml'),'勾选对应的 XML 文件');
  }
  function show(id){
    document.querySelector('[data-section="'+id+'"]').click();
    const area=id==='online-search-panel'&&!onlineSession?$('query-panel'):$(id);
    check($('workspace').dataset.view===id&&area.getClientRects().length>0,'未显示模块 '+id);
    check(document.documentElement.scrollHeight<=innerHeight+1&&
      document.querySelector('main').scrollHeight<=document.querySelector('main').clientHeight+1,'页面出现额外纵向滚动');
    check($('save').getBoundingClientRect().bottom<=$('workspace').getBoundingClientRect().top,'保存按钮被遮挡');
  }
  function action(name){
    const button=document.querySelector(`#transfer-actions [data-action="${name}"]`);
    check(!button.disabled&&!button.hidden,'批次操作不可用 '+name);button.click();
  }
  async function preview(id){
    if(!fixture.snapshots)return;
    await delay(250);
    state.capture=id;
    await expect(()=>!state.capture,'等待窗口截图 '+id);
  }
  const settled=status=>transferJob?.status===status&&!transferBusy;
  try{
    await expect(()=>document.body.dataset.ready==='true','等待界面就绪');
    await openTask(fixture.task);
    if(fixture.first){
      check(!onlinePage&&!downloadManifest&&!transferJob,'临时库应为空');
      check(!$('cn-initial-options').open,'高级选项应默认收起');
      $('cn-initial-options').querySelector('summary').click();
      show('transfer-panel');
      check($('transfer-history').hidden,'空任务不应显示空批次选择框');
      $('transfer-pending').click();
      check(!$('manifest-panel').hidden,'待下载清单入口失效');
      $('manifest-transfers').click();
      check(!$('transfer-panel').hidden,'无法返回后台下载');
      for(const id of ['study-panel','input-panel','production-panel','results-panel','workflow-panel','online-search-panel'])show(id);
      check(!$('table-splitter').getClientRects().length&&$('online-submit').getClientRects().length,'首次查询前应留出完整检索区');
      $('online-text').value='M013049982';$('online-region').value='study';
      $('online-form').requestSubmit($('online-submit'));
      await expect(()=>!onlineBusy&&onlinePage?.total_loaded===1,'等待样例观测');
      for(const [id,key] of [['side-splitter','ArrowLeft'],['table-splitter','ArrowUp']]){
        const bar=$(id),before=bar.getAttribute('aria-valuenow');
        check(bar.getClientRects().length,'出现结果后分隔条不可见 '+id);
        bar.dispatchEvent(new KeyboardEvent('keydown',{key}));
        check(before!==bar.getAttribute('aria-valuenow'),'分隔条未响应键盘 '+id);
        bar.dispatchEvent(new MouseEvent('dblclick'));
        check(before===bar.getAttribute('aria-valuenow'),'分隔条未恢复 '+id);
      }
      const pct=onlinePage.items[0].region_relation?.coverage_percent;
      check(Number.isFinite(pct)&&pct>0&&pct<100,'缺少极区覆盖率');
      $('online-coverage').value=(100+pct)/2;
      $('online-filter-apply').click();
      await expect(()=>onlinePage.matched===0,'较高覆盖率应筛除样例');
      $('online-coverage').value='0';$('online-order').value='coverage';$('online-filter-apply').click();
      await expect(()=>onlinePage.matched===1,'恢复覆盖率结果');
      const map=$('map').getBoundingClientRect(),row=$('online-results').children[0].getBoundingClientRect();
      check(map.height>130&&map.bottom<row.top&&row.bottom<=$('status').getBoundingClientRect().top,
        '地图与首条结果未同屏显示');
      const region=JSON.stringify(regionDraft);
      document.querySelector('#online-results [data-action=preview]').click();
      check(!onlinePage.selected_count&&editor.previewSource.getFeatures().length===1&&
        JSON.stringify(regionDraft)===region&&!dirty,'单独定位改变了研究区或勾选');
      $('preview-close').click();
      check(!editor.previewSource.getFeatures().length,'关闭后还有预览图层');
      $('online-select-page').click();
      await expect(()=>!onlineBusy&&onlinePage.selected_count===1,'跨页勾选');
      const revision=current.revision;
      document.dispatchEvent(new KeyboardEvent('keydown',{ctrlKey:true,key:'s'}));
      await expect(()=>!saving&&$('status').textContent.startsWith('已保存任务'),'快捷键保存');
      check(revision===current.revision&&onlinePage.selected_count===1&&$('online-order').value==='coverage'
        &&!$('online-search-panel').hidden,'原样保存修改版本或丢失检索状态');
      await preview('search');
      check($('batch-open').textContent.includes('保存至下载清单'),'检索页缺少保存至下载清单入口');
      $('batch-open').click();
      await expect(()=>$('batch-dialog').open&&!$('batch-start').disabled,'批量选择预览');
      $('batch-start').click();
      await expect(()=>!batchRunning&&downloadCart?.file_count===2,'批量选原始影像和标签');
      check(!downloadManifest,'仅加入文件选择时不应生成已保存清单');
      check($('batch-results').textContent.includes('M013049982SE.cub'),'批量选择不匹配');
      const primaryFile=downloadCart.files.find(f=>f.role==='raw');
      if(primaryFile.bytes==null)check(primaryFile.estimated_bytes===3144*83968&&downloadCart.known_bytes===0,
        '估算大小缺失或被当成已知大小');
      check($('batch-results').textContent.includes(primaryFile.bytes==null?'约 '+humanBytes(3144*83968):'kB'),
        '批量选择没有主文件大小');
      check($('batch-status').textContent.includes(downloadSizeSummary(downloadCart)),'未显示清单大小');
      check($('batch-dialog').open&&$('batch-close').textContent==='关闭'&&!$('batch-close').disabled
        &&$('batch-close').getClientRects().length&&$('batch-view').getClientRects().length,
        '加入待选后必须同时保留关闭和查看下载清单');
      await preview('batch');
      $('batch-close').click();
      check(!$('batch-dialog').open&&!$('online-search-panel').hidden&&$('manifest-panel').hidden
        &&downloadCart.file_count===2&&onlinePage.selected_count===1,'关闭待选窗口应保留勾选并停留在检索页');
      $('batch-open').click();
      await expect(()=>$('batch-dialog').open&&!$('batch-start').disabled,'重新打开待选列表');
      $('batch-start').click();
      await expect(()=>!batchRunning&&$('batch-status').textContent.includes('均已在待选列表中'),'重复加入应提示已存在');
      check($('batch-close').textContent==='关闭'&&!$('batch-close').disabled&&!$('batch-view').hidden
        &&!downloadManifest&&downloadCart.file_count===2,'重复加入不应替换关闭按钮或重复添加文件');
      $('batch-view').click();
      check(!$('batch-dialog').open&&!$('manifest-panel').hidden,'手动查看下载清单未生效');
      $('download-check').click();
      await expect(()=>!downloadBusy&&downloadCart?.unknown_size_count===0,'体积检查');
      const total=humanBytes(downloadCart.known_bytes);
      check(total.endsWith(' kB')&&$('download-cart-status').textContent.includes('合计 '+total),'清单缺少十进制合计');
      check(downloadCart.files.every(f=>$('download-cart-files').textContent.includes(humanBytes(f.bytes))),'清单缺少单文件大小');
      await pickXml('download-conditions','#download-cart-files');
      check($('download-select-all').indeterminate&&!$('download-remove').disabled,'部分勾选未同步清单操作');
      $('download-select-all').click();$('download-select-all').click();
      check($('download-remove').disabled,'未清空清单的勾选');
      const typeButton=type=>$('download-types').querySelector('button[data-type="'+type+'"]');
      for(const [type,name] of [['xml','XML'],['raw','EDR']]){
        const button=typeButton(type),label=button?.textContent+' '+button?.title;
        check(button&&!button.disabled&&label.includes(name)&&label.includes('1'),'缺少类型及文件数 '+name);
      }
      const originalConfirm=window.confirm,files=downloadCart.files;
      let prompts=0;
      try{
        window.confirm=()=>{prompts++;return false;};
        typeButton('raw').click();
        check(prompts===1&&!downloadBusy&&downloadCart.file_count===2,'取消移除 EDR 不应改变选择');
        window.confirm=()=>{prompts++;return true;};
        typeButton('xml').click();
        check(prompts===2,'按类型移除 XML 前应请求确认');
      }finally{window.confirm=originalConfirm;}
      await expect(()=>!downloadBusy&&downloadCart.file_count===1,'仅移除 XML');
      check(downloadCart.files[0].id===primaryFile.id&&onlinePage.selected_count===1&&!downloadManifest,
        '按类型移除标签不应改变原始影像、检索勾选或生成清单');
      show('online-search-panel');
      $('batch-open').click();
      await expect(()=>$('batch-dialog').open&&!$('batch-save').disabled,'再次预览并保存');
      check($('batch-labels').checked,'再次保存时应保留配套标签选项');
      $('batch-save').click();
      await expect(()=>!batchRunning&&!downloadBusy&&downloadManifest?.file_count===2&&localReport
        &&!$('batch-dialog').open,'补齐 XML 并保存清单');
      check(!$('online-search-panel').hidden&&$('manifest-panel').hidden&&onlinePage.selected_count===1
        &&$('online-order').value==='coverage'&&$('status').textContent.includes('已保存下载清单'),
        '保存后应留在原检索页并保持勾选和排序，提示保存成功');
      check($('download-receipt-open').getClientRects().length,'保存后缺少已保存清单的核对入口');
      $('download-receipt-open').click();
      check(!$('manifest-panel').hidden,'保存后应能通过查看清单手动进入');
      check($('manifest-current').classList.contains('read-only')&&!$('download-remove').getClientRects().length&&
        $('transfer-open').getClientRects().length,'核对普通清单时不应优先显示移除入口');
      $('cart-edit').click();
      check($('download-remove').getClientRects().length&&$('download-target').getClientRects().length,'编辑待选文件入口失效');
      show('online-search-panel');$('download-receipt-open').click();
      check($('manifest-current').classList.contains('read-only')&&!$('download-remove').getClientRects().length,
        '重新核对清单未退出待选编辑');
      $('cart-edit').click();
      check(downloadCart.file_count===2&&files.every(f=>downloadManifest.files.some(saved=>saved.id===f.id)),
        '再次保存应补回 XML 并对原始影像去重');
      check($('saved-manifest-summary').textContent.includes('合计 '+total),'已保存清单大小不正确');
      $('locations-panel').open=true;
      for(const [i,folder] of fixture.roots.entries()){
        $('location-path').value=folder;
        $('location-form').requestSubmit($('location-add'));
        await expect(()=>!$('location-add').disabled&&$('registered-locations').children.length===i+1,'登记目录');
      }
      check(localReport.status==='not_checked','登记时不应扫描');
      $('location-match').click();
      await expect(()=>localReport.status==='checked'&&!$('location-match').disabled,'核对多目录');
      const fid=downloadManifest.files.find(f=>f.role==='raw').id;
      check(localReport.candidates[fid].length===2,'应保留同名文件');
      const input=document.querySelector(`#location-results select[data-file="${fid}"]`);
      check(!input.dataset.suggested,'同名候选不应自动关联');
      input.value=localReport.candidates[fid].find(v=>v.path.startsWith(fixture.roots[1])).id;
      input.dispatchEvent(new Event('change'));$('location-bind').click();
      await expect(()=>localLink(fid)?.path.startsWith(fixture.roots[1]),'保存指定路径');
      $('locations-panel').scrollIntoView({block:'center'});
      await preview('locations');
      // 检索页直接保存时未设置目录，清单页单独填写本次目录应保留文件选择。
      $('download-target').value=fixture.target;
      $('download-target').dispatchEvent(new Event('input'));
      $('transfer-open').click();
      await expect(()=>$('transfer-dialog').open,'打开下载选择');
      check($('transfer-engine').value==='aria2-auto','新批次应默认智能加速');
      check($('transfer-network').value==='direct'&&$('transfer-network-hint').textContent.includes('直连出口'),'默认直连须显示出口说明');
      $('transfer-network').value='system';
      $('transfer-network').dispatchEvent(new Event('change'));
      check(!$('transfer-network-hint').textContent.includes('直连出口'),'跟随系统时提示应更新');
      $('transfer-network').value='direct';
      $('transfer-network').dispatchEvent(new Event('change'));
      check($('transfer-network-hint').textContent.includes('直连出口'),'没有说明直连范围');
      check($('transfer-target').value===fixture.target&&!downloadManifest.target_directory&&
        document.querySelectorAll('#transfer-choices input:checked').length===2,
        '仅填写目录不应回退到历史目录、改写快照或取消勾选');
      check($('transfer-selection').textContent.includes('合计 '+total),'下载前未显示合计');
      const directory=value=>{
        $('transfer-target').value=value;
        $('transfer-target').dispatchEvent(new Event('input'));
      };
      for(const bad of ['', ' ~/Downloads ', 'relative', '/', '/./', '/tmp/../home', '//not-local']){
        directory(bad);
        check($('transfer-start').disabled&&$('transfer-target-hint').textContent,'未说明目录问题 '+bad);
      }
      $('transfer-form').requestSubmit();
      check(!transferBusy&&$('transfer-dialog').open,'无效目标目录不应启动传输');
      directory(fixture.target);
      check(!$('transfer-start').disabled&&!$('transfer-target-hint').textContent,'修正目录后仍不能提交');
      $('transfer-none').click();
      check($('transfer-start').disabled&&$('transfer-target-hint').textContent.includes('文件'),'清空下载选择后没有下一步提示');
      $('transfer-all').click();
      await pickXml('transfer-conditions','#transfer-choices');
      check($('transfer-selection').textContent.includes(humanBytes(downloadManifest.files.find(f=>f.role==='label').bytes)),'条件勾选没有更新本次下载合计');
      $('transfer-all').click();
      $('transfer-unlinked').click();
      check(document.querySelectorAll('#transfer-choices input:checked').length===1,'未排除手选关联');
      check($('transfer-selection').textContent.includes('合计 '+humanBytes(downloadManifest.files.find(f=>f.role==='label').bytes)),
        '取消部分勾选后合计未更新');
      $('transfer-all').click();
      await preview('plan');
      $('transfer-start').click();
      await expect(()=>settled('running')&&transferJob.files.some(f=>f.role==='raw'&&f.downloaded_bytes>0),'开始后台下载');
      check($('transfer-history').selectedOptions[0].parentElement.label.includes('进行中'),'运行批次分组');
      check($('transfer-amount').textContent.includes(' / '+total),'后台下载未显示总大小');
      const currentJob=transferJob;
      renderTransfer({...currentJob,files:currentJob.files.map(f=>({...f,status:'downloading',aria_speed:1000000}))});
      check($('transfer-amount').textContent.includes('aria2 合计 '+humanBytes(2000000)+'/s'),'后台下载未汇总双路速度');
      check($('transfer-amount').textContent.includes('近期均速')&&$('transfer-amount').textContent.includes('整批约剩'),'未显示近期均速或整批预计耗时');
      renderTransfer({...currentJob,unknown_size_count:1,completed_count:1,downloaded_bytes:100,
        files:currentJob.files.map((f,i)=>i?{...f,status:'pending',total_bytes:null,estimated_bytes:9900,downloaded_bytes:0}:
          {...f,status:'completed',total_bytes:100,downloaded_bytes:100})});
      check(Math.abs($('transfer-meter').value-.01)<.001,'标签完成不能算作已下载一半数据');
      const retry=document.querySelector('#transfer-actions [data-action=retry-failed]');
      const switchRoute=document.querySelector('#transfer-actions [data-action=switch-network]');
      check(retry.hidden&&!switchRoute.hidden&&switchRoute.textContent.includes('系统'),'运行中线路操作或重试时机异常');
      const withIssue=(status,extra={})=>({...currentJob,failed_count:status==='failed'?1:0,
        files:currentJob.files.map((f,i)=>i?{...f,status,...extra}:f)});
      renderTransfer(withIssue('failed',{error:'传输中断'}));
      check(!retry.hidden&&retry.textContent.includes('重试失败文件（1）')&&
        $('transfer-message').textContent.includes('优先重试'),'部分失败时缺少立即重试入口');
      renderTransfer(withIssue('retry_queued'));
      check(retry.hidden&&$('transfer-files').textContent.includes('已排队重试'),'重复排队未禁用');
      renderTransfer(withIssue('reconnecting',{reconnect_at:Date.now()/1000+12,reconnect_attempt:2}));
      check(!retry.hidden&&retry.textContent.includes('立即重连')&&
        $('transfer-files').textContent.includes('第 2 次'),'重连中未提供立即重试或进度');
      renderTransfer({...currentJob,request:'switch:system'});
      check(switchRoute.hidden&&retry.hidden&&$('transfer-state').textContent.includes('切换线路'),'切换中的状态不清晰');
      renderTransfer(currentJob);
      check(!$('transfer-panel').hidden,'提交后未显示下载进度');
      check(transferJob.network==='direct'&&$('transfer-route-line').hidden,'运行中不应切换线路');
      action('pause');
      await expect(()=>settled('paused'),'暂停');
      check($('transfer-history').selectedOptions[0].parentElement.label.includes('需处理'),'暂停后应移至需处理');
      show('workflow-panel');
      const next=()=>document.querySelector('[data-wf=next]');
      await expect(()=>next()?.textContent==='继续上次工作 · 传输批次'&&$('workflow-nodes').textContent.includes('需处理 1'),'任务总览应指向已暂停的批次');
      check(!document.querySelector('[data-wf=resume]'),'同一批次不应给出两个继续入口');
      next().click();
      check(!$('transfer-panel').hidden&&settled('paused'),'查看下载批次不应自动续传');
      const file=transferJob.files.find(f=>f.role==='raw');
      check(file.downloaded_bytes>0&&file.downloaded_bytes<file.total_bytes,'应保留部分进度');
      check(!$('transfer-route-line').hidden&&$('transfer-resume-network').value==='direct','应显示已选线路');
      check(!$('transfer-speed-line').hidden&&$('transfer-resume-engine').value==='aria2-auto','应允许切换兼容的加速方式');
      $('transfer-resume-engine').value='aria2-6';
      $('transfer-resume-network').value='system';
      await preview('paused');
      action('resume');
      await expect(()=>settled('running')&&transferJob.attempts===2,'从断点继续');
      check(transferJob.network==='system'&&$('transfer-route-line').hidden,'未按新线路继续');
      check(transferJob.files.every(f=>f.engine==='aria2-6')&&$('transfer-speed-line').hidden,'未按选定的加速方式继续');
      try{
        let prompt='';
        window.confirm=text=>{prompt=text;return false;};
        action('switch-network');
        check(prompt.includes('直连')&&!transferBusy,'切换线路必须能取消');
        window.confirm=()=>true;
        action('switch-network');
      }finally{window.confirm=originalConfirm;}
      await expect(()=>!transferBusy&&transferJob.attempts===3&&transferJob.network==='direct','运行中切换线路并继续');
      check(transferJob.id===currentJob.id,'切换线路后批次变化');
      check(!dirty&&!products.length,'下载影响了任务配置或本地输入');
      state.job=transferJob.id;
    }else{
      check($('cn-initial-options').open&&!$('prod-tune').open,'重开未恢复独立面板展开偏好');
      show('transfer-panel');
      await expect(()=>settled('completed')&&localReport,'重开等待后台进程完成');
      check($('transfer-history').selectedOptions[0].parentElement.label.includes('已完成')&&
        $('manifest-transfers').textContent.includes('已完成 1'),'完成批次及清单入口未同步');
      check(transferJob.id===fixture.job&&transferJob.attempts===3,'未恢复同一下载批次');
      const file=transferJob.files.find(f=>f.role==='raw');
      check(file.resumed_bytes>0&&file.verification==='pds4_md5','续传校验依据异常');
      check(localLink(file.id)?.path.startsWith(fixture.roots[1]),'手选路径未恢复');
      action('verify');
      await expect(()=>settled('completed')&&transferJob.mode==='verify','离线复核');
      await preview('completed');
      action('import');
      await expect(()=>!transferBusy&&products.length===1,'登记下载结果');
      check(document.querySelector('#transfer-actions [data-action=import]').hidden&&!$('transfer-inputs').hidden,'已关联仍要求登记');
      check(!products[0].selected&&products[0].path.startsWith(fixture.target),'下载的影像应为未勾选');
      show('manifest-panel');
      $('locations-panel').open=true;$('location-import').click();
      await expect(()=>products.length===2,'登记手选文件');
      check(!products.some(p=>p.selected),'不应自动勾选本地文件');
      await openTask(fixture.other);
      check(!transferJob&&!downloadManifest&&!products.length&&!$('registered-locations').children.length,'任务隔离失败');
      await openTask(fixture.task);
      check(transferJob?.id===fixture.job&&products.length===2,'切换任务后未恢复');
      // 在另一份已保存清单里选择同一目录，复用上一批已完成的影像和标签。
      show('manifest-panel');
      const previousManifest=downloadManifest.id;
      $('download-target').value=fixture.target;
      $('download-target').dispatchEvent(new Event('input'));
      $('download-save').click();
      await expect(()=>!downloadBusy&&downloadManifest&&downloadManifest.id!==previousManifest,'另存下载清单');
      const latest=downloadManifest.id;
      $('download-history').value=previousManifest;
      $('download-history').dispatchEvent(new Event('change'));
      await expect(()=>downloadManifest?.id===previousManifest,'切换到先前无目录快照');
      $('transfer-open').click();
      check(!$('transfer-target').value&&!document.querySelectorAll('#transfer-choices input:checked').length&&
        $('transfer-start').disabled,'历史快照不应使用其他清单的目录或默认勾选');
      $('transfer-dialog').close();
      $('download-history').value=latest;
      $('download-history').dispatchEvent(new Event('change'));
      await expect(()=>downloadManifest?.id===latest,'切回最新清单');
      $('transfer-open').click();
      check($('transfer-target').value===fixture.target&&
        document.querySelectorAll('#transfer-choices input:checked').length===2,'新清单目标目录或勾选异常');
      $('transfer-start').click();
      await expect(()=>settled('completed')&&transferJob.id!==fixture.job,'自动核对重复项');
      check(transferJob.reused_count===2&&transferJob.files.every(f=>f.reused),'同一目录的已完成文件未复用');
      check(document.querySelector('#transfer-actions [data-action=import]').hidden,'复用影像重复登记');
      const reused=transferJob;
      const stereo={version:2,primary:1,backups:1,total:3,linked:3,pending:[],primary_missing:[],backup_missing:[],other_missing:[]};
      renderTransfer({...reused,stereo_plan:stereo});
      check($("transfer-stereo").textContent==="继续生产"&&$("transfer-message").textContent.includes("已关联 3/3")&&
        document.querySelector('#transfer-actions [data-action=import]').hidden,"组片齐备只提示继续生产");
      renderTransfer({...reused,stereo_plan:{...stereo,linked:2,pending:["B"],backup_missing:["B"]}});
      check($("transfer-message").textContent.includes("主对已齐，仅备用缺 1 景"),"备用缺项误报主对缺片");
      renderTransfer({...reused,stereo_plan:{...stereo,linked:2,pending:["A"],primary_missing:["A"]}});
      check($("transfer-message").textContent.includes("主对 1 景")&&$("transfer-stereo").textContent.includes("复核"),"主对缺项");
      renderTransfer(reused);
      check($('transfer-state').textContent.includes('复用 2 个')&&
        $('transfer-history').selectedOptions[0].textContent.includes('复用 2 个'),'批次摘要未标明复用数量');
      check([...$('transfer-files').children].every(row=>row.textContent.includes('跳过重复下载')),'文件行缺少复用标记');
      await preview('reused');
      check(document.documentElement.scrollWidth<=innerWidth+1,'工作区溢出窗口');
    }
    state.ok=true;
  }catch(error){state.error=error.message+' / '+error.stack;}
  state.done=true;
})();
