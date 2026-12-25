// Browser-independent interaction checks for online search and download preparation.
const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
class Element{
  constructor(tag,text=''){
    this.tag=tag;this.value='';this.checked=false;this.disabled=false;this.textContent=text;
    this.listeners={};this.children=[];this.dataset={};
    const classes=new Set();
    this.classList={add:name=>classes.add(name),remove:name=>classes.delete(name),contains:name=>classes.has(name),
      toggle:(name,enabled)=>enabled?classes.add(name):classes.delete(name)};
  }
  addEventListener(name,fn){this.listeners[name]=fn;}
  replaceChildren(...nodes){this.children=nodes;}
  append(...nodes){for(const node of nodes)if(node instanceof Element)node.parentElement=this;this.children.push(...nodes);}
  setAttribute(name,value){this[name]=value;}
  focus(){this.focused=true;}
  closest(selector){return selector.split(', ').includes(this.tag)?this:this.parentElement?.closest(selector)||null;}
  click(){if(!this.disabled)return this.listeners.click?.({target:this});}
  showModal(){this.open=true;}
  close(){this.open=false;this.listeners.close?.();}
}
const elements=new Map(),el=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
const inputs=id=>el(id).children.map(row=>row.children[0].children[0]);
function querySelectorAll(selector){
  const match=selector.match(/^#(transfer-choices|file-options|download-cart-files) input(:checked)?$/);
  return match?inputs(match[1]).filter(input=>!match[2]||input.checked):[];
}
const item={id:'product',product_id:'M013049982SE',mission:'KPLO',instrument:'ShadowCam',size_estimates:{raw:260000000,calibrated:1040000000},footprint:{type:'Polygon'},selected:false};
const file={id:'raw',filename:'raw.cub',role:'raw',bytes:99};
const created_at='2026-11-07T00:00:00Z',emptyCart={revision:0,file_count:0,known_bytes:0,unknown_size_count:0,groups:{},files:[]};
let postPayload,resolvePost,selectionWrites=0,preview,fit,section,cartCount,cart=emptyCart,history=[],lastRequest;
const context=vm.createContext({$:el,node:(tag,text)=>new Element(tag,text),current:{id:'task'},dirty:true,
  currentSearchRegion:()=>({kind:'rectangle',bounds:{west:-80,east:-77,south:-88,north:-87}}),
  editor:{setSearch(){},fitSearch:footprint=>fit=footprint},status:()=>{},fail:error=>{throw error;},
  window:{workbenchView:{previewFootprint:value=>preview=value,show:id=>section=id,cartChanged:n=>cartCount=n},addEventListener(){}},
  document:{querySelectorAll},URL,Blob,encodeURIComponent,setTimeout,confirm:()=>true,localLink:()=>null,showLocalManifest(){},
  api:async(path,method,body)=>{
    if(path.endsWith('/file-sizes')&&body.product_id){
      assert.equal(method,'POST');assert.equal(body.product_id,item.id);
      return {files:[{id:'raw',filename:'M013049982SE.cub',role:'raw',bytes:260123456},
        {id:'cal',filename:'M013049982SC.cub',role:'calibrated',bytes:1040065536}]};
    }
    if(path.endsWith('/files'))return {id:'catalog',product_id:item.id,search_product_id:item.product_id,files:[file]};
    if(path.endsWith('/download-cart')&&method==='PUT'){
      assert.equal(body.file_ids[0],file.id);assert.equal(body.expected_revision,cart.revision);
      return cart={...emptyCart,revision:cart.revision+1,file_count:1,known_bytes:99,files:[file]};
    }
    if(path.endsWith('/clear-cart'))return cart={...emptyCart,revision:cart.revision+1};
    if(path.endsWith('/remove-files')){
      assert.equal(method,'POST');assert.equal(body.expected_revision,cart.revision);
      assert.deepEqual(Array.from(body.file_ids),cart.files.slice(1).map(f=>f.id));
      return cart={...cart,revision:cart.revision+1,file_count:1,files:cart.files.slice(0,1)};
    }
    if(path.endsWith('/download-cart'))return cart;
    if(path.endsWith('/manifests')&&method==='POST'){
      assert.equal(body.expected_revision,cart.revision);
      history.unshift({...cart,id:'saved',task_id:'task',search_id:'previous',created_at,target_directory:body.target_directory});
      return history[0];
    }
    if(path.endsWith('/manifests'))return history;
    if(path.includes('/manifest?id='))return history.find(row=>path.endsWith(row.id));
    if(path.endsWith('/selection')){selectionWrites++;item.selected=body.selected;return;}
    if(method==='POST'){postPayload=body;return new Promise(resolve=>resolvePost=resolve);}
    if(path==='tasks/other/searches')return [];
    if(path==='tasks/task/searches')return ['new','previous'].map(id=>({id,revision:1,created_at}));
    lastRequest=new URL(path,'https://example.org').searchParams;
    return {criteria:{source:'shadowcam',text:'',use_region:true,start_date:'',end_date:'',max_resolution:null,product_type:''},
      region_source:'request_snapshot',items:[{...item}],footprints:[],created_at,revision:1,current_revision:1,
      total_reported:60,total_loaded:60,matched:60,spatial_review:{study_area_m2:100},selected_count:Number(item.selected),offset:Number(lastRequest.get('offset'))};
  }});
const run=code=>vm.runInContext(code,context);
for(const file of ['search','files','batch','transfers'])run(fs.readFileSync('planetary_workbench/web/'+file+'.js','utf8'));
async function openTask(id){
  context.current={id};
  run('clearOnline()');await run('loadOnlineHistory()');
}
(async()=>{
  run('clearOnline()');
  el('online-filter-apply').click();
  assert.match(el('online-status').textContent,/尚无检索结果/);
  el('has-region').checked=true;
  el('online-rim').value='100000';
  el('online-rim').listeners.input();
  assert.match(el('online-scope-hint').textContent,/100 公里/);
  el('online-region').value='custom';el('online-region').listeners.change();
  assert.equal(el('online-west').value,-80);
  el('online-west').value='-120';
  const custom=run('readOnlineCriteria()');
  assert(custom.use_region&&custom.query_bounds.west===-120&&!('rim_m' in custom));
  el('online-region').value='free';el('online-region').listeners.change();
  assert(el('online-rim').disabled&&el('online-west').disabled);
  await run('submitOnlineSearch()');
  assert.equal(postPayload,undefined);
  assert.match(el('online-status').textContent,/研究区及外围/);
  context.customDraft=custom;
  run('fillOnlineCriteria(customDraft)');
  assert.equal(el('online-region').value,'custom');
  assert.equal(el('online-west').value,-120);
  run('fillOnlineCriteria({use_region:true,rim_m:100000})');
  el('has-region').checked=false;
  const work=run('submitOnlineSearch()');
  assert.equal(postPayload.rim_m,100000);
  assert.equal(postPayload.region.bounds.west,-80); // dirty draft must reach backend
  el('online-text').value='next request';
  const ticket=run('onlineTicket');
  el('online-filter-apply').listeners.click();
  assert.equal(run('onlineTicket'),ticket); // pending POST must not be discarded
  assert.match(el('online-status').textContent,/正在检索/);
  resolvePost({id:'new'});await work;
  assert.equal(run('onlineSession'),'new');
  assert.equal(el('online-text').value,'next request');
  assert.equal(el('online-submit').disabled,false);
  assert.match(el('online-status').textContent,/本次区域快照/);
  const reviewWork=el('online-review').click();
  assert.equal(el('online-submit').disabled,true);
  resolvePost({});await reviewWork;
  assert.equal(el('online-submit').disabled,false);
  assert.equal(el('online-filter-apply').disabled,false);

  const row=el('online-results').children[0];
  const size=row.children[6].children[0];
  assert.equal(size.textContent,'约 260 MB–1.04 GB');
  await size.click();
  assert.equal(size.textContent,'260.12 MB–1.04 GB');
  assert.match(size.title,/260,123,456 字节/);
  assert.equal(run("onlineSizeCell({id:'none'}).children[0].textContent"),'查询大小');
  assert.equal(run("onlineSizeCell({size_estimates:{raw:10000000,calibrated:20000000}}).children[0].textContent"),'约 10–20 MB');
  assert.equal(selectionWrites,0);
  row.children.at(-1).children.find(button=>button.dataset.action==='preview').click();
  assert.equal(fit,item.footprint);assert.equal(preview.id,item.id);
  assert(row.classList.contains('is-preview'));assert(!row.classList.contains('is-selected'));
  fit=null;row.listeners.click({target:row.children[2]});assert.equal(fit,item.footprint);
  assert.equal(selectionWrites,0);
  const box=inputs('online-results')[0];box.checked=true;await box.listeners.change();
  assert.equal(selectionWrites,1);
  assert(el('online-results').children[0].classList.contains('is-selected'));

  // Simulate app.js opening another task, then reopening and saving the original task.
  el('online-history').value='previous';await el('online-history').listeners.change();
  el('online-source').value='lroc_nac';
  el('online-text').value='NAC draft';el('online-start').value='2025-01-01';el('online-region').value='free';
  el('online-filter').value='M01';el('online-coverage').value='25';el('online-order').value='coverage';
  el('online-scene-rate').value='0';el('online-effective').value='12.5';el('online-effective-status').value='scene_known';
  el('online-relation').value='intersects';el('download-target').value='/task-1';
  await run('loadOnlinePage(false,50)');
  await openTask('other');
  assert.equal(run('onlineSession'),null);assert.equal(preview,null);
  for(const id of ['online-text','online-start','online-filter','online-coverage','online-effective','online-scene-rate','download-target'])assert.equal(el(id).value,'');
  assert.equal(el('online-effective-status').value,'all');
  assert.equal(el('online-order').value,'source');assert.equal(el('online-region').value,'study');
  assert.equal(el('online-source').value,'shadowcam');
  el('online-text').value='Second draft';
  for(let pass=0;pass<2;pass++){
    await openTask('task');
    assert.equal(run('onlineSession'),'previous');
    assert.equal(el('online-text').value,'NAC draft');assert.equal(el('online-source').value,'lroc_nac');
    assert.equal(el('online-region').value,'free');
    assert.equal(el('download-target').value,'/task-1');
    assert.deepEqual(Object.fromEntries(lastRequest),{offset:'50',q:'M01',relation:'intersects',order:'coverage',min_coverage:'25',
      min_effective:'12.5',min_scene_rate:'0',effective_status:'scene_known'});
  }
  assert(el('online-order').children.some(o=>o.value==='scene_rate_asc'));
  assert.equal(run("nextDirection('scene_rate')"),'desc');
  const bulk=run('onlineMatchFilters(onlineMatchValues())');
  assert.equal(bulk.min_scene_rate,0);
  assert.equal(bulk.min_effective,12.5);
  assert.equal(bulk.effective_status,'scene_known');
  assert.deepEqual(Object.keys(bulk.conditions),[]);
  el('online-scene-rate').value='101';
  const beforeFilter=lastRequest;
  await run('loadOnlinePage()');
  assert.equal(lastRequest,beforeFilter);
  assert.match(el('online-status').textContent,/整景有效成像率.*100/);
  assert.throws(()=>run('onlineMatchValues()'),/整景有效成像率/);
  el('online-scene-rate').value='0';
  const pending=run('submitOnlineSearch()');
  assert.equal(postPayload.source,'lroc_nac');assert(!('product_type' in postPayload));
  await openTask('other');assert.equal(el('online-text').value,'Second draft');
  const previousResponse=resolvePost;
  el('search-current-region').click();assert.equal(section,'online-search-panel');
  assert(el('online-region').value==='free'&&el('online-text').focused&&!run('onlineBusy'));
  el('has-region').checked=true;el('search-current-region').click();
  assert.equal(el('online-region').value,'study');
  previousResponse({id:'new'});await pending;
  assert.equal(run('onlineSession'),null);assert.equal(run('onlineBusy'),true);
  await openTask('task');resolvePost({id:'new'});
  assert.equal(run('onlineSession'),'previous');

  // Staging one observation keeps the user in search. Saving a manifest is explicit.
  await run('openFileCatalog(onlinePage.items[0])');
  await el('file-apply').click();assert(el('file-dialog').open);assert.equal(cartCount,0);
  inputs('file-options')[0].checked=true;
  await el('file-apply').click();assert.equal(section,'online-search-panel');assert.equal(cartCount,1);
  assert(!el('file-dialog').open);
  context.window.workbenchView.show('manifest-panel');
  assert(el('transfer-open').disabled);assert(!el('download-save').disabled);
  await el('download-save').click();assert.equal(history.length,1);assert(!el('transfer-dialog').open);
  // A saved snapshot remains downloadable after edits, but only by explicit selection.
  el('transfer-open').click();assert(inputs('transfer-choices')[0].checked);
  assert(!el('transfer-start').disabled);el('transfer-dialog').close();
  el('download-target').value='/changed';el('download-target').listeners.input();
  assert.match(el('saved-manifest-summary').textContent,/目标目录已变更/);
  assert.doesNotMatch(el('transfer-open').textContent,/历史清单/);
  el('transfer-open').click();
  assert.equal(el('transfer-target').value,'/changed');
  assert.equal(history[0].target_directory,'/task-1');
  assert(inputs('transfer-choices')[0].checked&&!el('transfer-start').disabled);
  el('transfer-dialog').close();
  await el('download-clear').click();assert.equal(cartCount,0);
  assert.match(el('saved-manifest-summary').textContent,/当前未选文件/);
  assert.match(el('transfer-open').textContent,/历史清单/);
  el('transfer-open').click();assert.equal(el('transfer-target').value,'/task-1');
  assert.match(el('transfer-plan').textContent,/历史清单/);assert(el('transfer-start').disabled);
  assert(!inputs('transfer-choices')[0].checked);
  el('transfer-all').click();assert(!el('transfer-start').disabled);
  el('transfer-dialog').close();
  // Every file up to the cart limit must be visible and independently removable.
  cart={...emptyCart,revision:9,file_count:1000,files:Array.from({length:1000},(_,i)=>({...file,id:String(i)}))};
  context.cartFixture=cart;run('renderDownloadCart(cartFixture)');
  el('transfer-open').click();
  assert.equal(el('transfer-target').value,'/task-1');
  assert(!inputs('transfer-choices')[0].checked&&el('transfer-start').disabled);
  el('transfer-dialog').close();
  const all=el('download-select-all'),remove=el('download-remove'),marks=inputs('download-cart-files');
  assert.equal(marks.length,1000);assert(remove.disabled);
  all.checked=true;all.listeners.change({target:all});
  assert(marks.every(m=>m.checked));
  marks[0].checked=false;marks[0].listeners.change();
  assert(all.indeterminate&&!all.checked);assert.match(remove.textContent,/999/);
  await remove.click();
  assert.equal(cartCount,1);assert.equal(inputs('download-cart-files')[0].value,'0');
  assert(remove.disabled&&!all.indeterminate&&!all.checked);

  // Decimal archive sizes. Unknown files are never mistaken for empty files.
  for(const [amount,expected] of [[null,'未知'],[0,'0 B'],[1000,'1 kB'],[132236232,'132.24 MB'],[1250000000,'1.25 GB']]){
    assert.equal(run(`humanBytes(${amount})`),expected);
  }
  assert.equal(run('selectionSizeSummary([{bytes:null},{bytes:null}])'),'2 个文件大小未知');
  assert.equal(run('selectionSizeSummary([{bytes:1000000},{}])'),'已知 1 MB · 1 个文件大小未知');
  assert.equal(run('selectionSizeSummary([{estimated_bytes:1000000000},{bytes:250000000}])'),'合计约 1.25 GB');
  assert.equal(run('selectionSizeSummary([{estimated_bytes:1000000000},{bytes:null}])'),'小计约 1 GB · 另有 1 个文件大小未知');
  assert.equal(run('downloadSizeText({estimated_bytes:1000000000,total_bytes:501000000})'),'501 MB');
  assert.equal(run('downloadSizeSummary({known_bytes:12000000,file_count:2,unknown_size_count:1,files:[{total_bytes:12000000,estimated_bytes:13000000},{total_bytes:null,estimated_bytes:4000000}]})'),'合计约 16 MB');
  const request=context.api,checks=[];
  context.api=(path,method,body)=>{
    if(path.endsWith('/files'))return Promise.resolve({id:'large',product_id:item.id,search_product_id:item.product_id,
      files:[{...file,bytes:null,label_id:'label'},{id:'label',filename:'raw.xml',role:'label',bytes:null}]});
    if(path.endsWith('/file-sizes')){
      assert.equal(body.catalog_id,'large');return new Promise(resolve=>checks.push(resolve));
    }
    return request(path,method,body);
  };
  el('file-labels').checked=true;
  await run('openFileCatalog(onlinePage.items[0])');
  assert.equal(checks.length,1);assert.equal(el('file-apply').disabled,false);
  // The first reply must not update the second dialog.
  el('file-dialog').close();
  await run('openFileCatalog(onlinePage.items[0])');
  const options=inputs('file-options');
  options[0].checked=true;el('file-options').listeners.change();
  checks[0]({files:[{id:'raw',bytes:12}]});await new Promise(setImmediate);
  assert.equal(el('file-options').children[0].children[2].textContent,'未知');
  checks[1]({files:[{id:'raw',bytes:132236232},{id:'label',bytes:1000000}]});await new Promise(setImmediate);
  assert.equal(el('file-options').children[0].children[2].textContent,'132.24 MB');
  assert.match(el('file-status').textContent,/含 1 个配套标签.*合计 133\.24 MB/);
  options[1].checked=true;el('file-options').listeners.change();
  assert.match(el('file-status').textContent,/合计 133\.24 MB/);
  options[1].checked=false;el('file-labels').checked=false;el('file-labels').listeners.change();
  assert.match(el('file-status').textContent,/合计 132\.24 MB/);
  el('file-dialog').close();

  // Rechecking a historical snapshot does not submit the draft or mutate old selections.
  const audit={checked:5,excluded:1,calibration:0,earth:1,star:0,recovered:1,estimated:1,
    remaining:1,bounds_only:1,outside:1,errors:1,deselected:1,original_search_id:'previous'};
  const bounds={west:172.5,east:-175,south:-88.4,north:-87};
  const audited=[
    {...item,footprint_audit:{status:'recovered',source:'官方记录'}},
    {...item,id:'estimate',footprint_audit:{status:'estimated',source:'姿态估算'},region_relation:{coverage_percent:19}},
    {...item,id:'pending',footprint:null,footprint_audit:{status:'pending',reason:'与中心矛盾',bounds}}
  ];
  let outcome='stop',rejectVerify,stopped;
  context.api=async(path,method,body)=>{
    if(path.endsWith('/verify-footprints')){
      assert.equal(path,'tasks/task/searches/previous/verify-footprints');
      assert.equal(method,'POST');assert.equal(JSON.stringify(body),'{}');
      if(outcome==='stop')return new Promise((resolve,reject)=>rejectVerify=reject);
      if(outcome==='error')throw Error('模拟归档错误');
      return {id:'verified',footprint_audit:audit};
    }
    if(path.endsWith('/progress')){
      if(method==='POST'){
        stopped=body.stop;
        rejectVerify(Error('已停止本次检索'));
        return {};
      }
      return {running:true,stage:'verify_footprints',request_id:'job',processed:3,total:5};
    }
    const response=await request(path,method,body);
    if(path==='tasks/task/searches')return [{id:'verified',source:'shadowcam',footprint_audit:audit,revision:1,created_at},...response];
    if(path.includes('/verified?')){
      const relation=lastRequest.get('relation');
      const items=audited.filter(row=>relation==='all'||'footprint_'+row.footprint_audit.status===relation);
      return {...response,id:'verified',footprint_audit:audit,items,matched:items.length,total_loaded:3};
    }
    return response;
  };
  const checking=el('online-history-verify').click();
  assert(el('online-verify').disabled&&el('online-history').disabled);
  await run("watchSearch('task',onlineTicket)");
  assert.match(el('online-status').textContent,/足迹.*3 \/ 5 景/);
  assert(!el('online-stop').hidden&&el('online-stop').textContent==='停止核验');
  await el('online-stop').click();await checking;
  assert.equal(stopped,'job');
  assert.match(el('online-status').textContent,/已停止足迹核验/);
  assert.equal(run('onlineSession'),'previous');
  outcome='error';await el('online-verify').click();
  assert.match(el('online-status').textContent,/可重试.*模拟归档错误/);
  assert.equal(run('onlineSession'),'previous');
  outcome='ok';await el('online-verify').click();
  assert.equal(run('onlineSession'),'verified');
  assert.equal(el('online-text').value,'NAC draft');
  assert.match(el('online-audit-info').textContent,/地球 1.*补齐 1.*核验出错 1.*未沿用/);
  assert.match(el('online-history').children[0].textContent,/足迹核验版.*足迹待核验 1.*估算 1/);
  assert.match(el('online-results').children[1].children[5].children[0].textContent,/估算 19.00%/);
  el('online-coverage').value='25';
  el('online-pending').click();await new Promise(setImmediate);
  assert.equal(lastRequest.get('relation'),'footprint_pending');
  assert.equal(lastRequest.get('min_coverage'),'');
  const bounded=el('online-results').children[0];
  assert(bounded.children[1].children.some(node=>node.textContent==='与中心矛盾'));
  context.editor.fitSearchBounds=value=>fit=value;
  bounded.children[1].children[0].click();
  assert.equal(fit,bounds);
  assert.equal(preview.footprint,null);
  await bounded.children.at(-1).children[0].click();
  assert(el('product-summary').children.some(node=>node.textContent.includes('不计入覆盖')));
  assert(el('product-summary').children.some(node=>node.textContent.includes('172.5° 至 -175°')));
  el('online-estimated').click();await new Promise(setImmediate);
  assert.equal(lastRequest.get('relation'),'footprint_estimated');
  el('online-results').children[0].children[1].children[0].click();assert.equal(fit,item.footprint);
  assert.equal(history.length,1);assert.equal(selectionWrites,1);
  console.log('Footprint verification, stop, retry, audit labels, filters and bounds passed');
  console.log('Search, preview, task isolation, and download preparation checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
