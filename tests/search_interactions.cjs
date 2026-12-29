// Browser-independent interaction checks for online search and download preparation.
const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
class Element{
  constructor(tag,text=''){
    this.tag=tag;this.value='';this.checked=false;this.disabled=false;this.textContent=text;
    this.listeners={};this.children=[];this.dataset={};this.validity={valid:true};this.isConnected=true;
    const classes=new Set();
    this.classList={add:name=>classes.add(name),remove:name=>classes.delete(name),contains:name=>classes.has(name),
      toggle:(name,enabled)=>enabled?classes.add(name):classes.delete(name)};
  }
  addEventListener(name,fn){this.listeners[name]=fn;}
  get textContent(){
    return this.text+this.children.map(n=>n instanceof Element?n.textContent:String(n)).join("");
  }
  set textContent(value){this.text=String(value??"");this.children=[];}
  replaceChildren(...nodes){this.textContent="";this.append(...nodes);}
  append(...nodes){for(const node of nodes)if(node instanceof Element)node.parentElement=this;this.children.push(...nodes);}
  setAttribute(name,value){this[name]=value;}
  removeAttribute(name){delete this[name];}
  focus(){this.focused=true;}
  scrollIntoView(){this.visible=true;}
  closest(selector){return selector.split(', ').includes(this.tag)?this:this.parentElement?.closest(selector)||null;}
  click(){if(!this.disabled)return this.listeners.click?.({target:this});}
  showModal(){this.open=true;}
  close(){this.open=false;this.listeners.close?.();}
  add(option){if(!this.children.length)this.value=option.value;this.append(option);}
  querySelectorAll(){return [];}
  querySelector(selector){return selector.includes('value=')?new Element('option'):null;}
  reset(){}
  get elements(){return [];}
}
const elements=new Map(),el=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
const inputs=id=>el(id).children.map(row=>row.children[0].children[0]);
const rateButton=new Element('button'),rateCell=new Element('th');
rateButton.dataset.sort='scene_rate';rateCell.append(rateButton);
function querySelectorAll(selector){
  if(selector==='#online-table [data-sort]')return [rateButton];
  const match=selector.match(/^#(transfer-choices|file-options|download-cart-files) input(:checked)?$/);
  return match?inputs(match[1]).filter(input=>!match[2]||input.checked):[];
}
const item={id:'product',product_id:'M013049982SE',mission:'KPLO',instrument:'ShadowCam',size_estimates:{raw:260000000,calibrated:1040000000},footprint:{type:'Polygon'},selected:false};
const file={id:'raw',filename:'M013049982SE.cub',role:'raw',bytes:99,
  relative_path:'shadowcam/observation/2023/003/M013049982S/M013049982SE.cub'};
const created_at='2026-11-07T00:00:00Z',emptyCart={revision:0,file_count:0,known_bytes:0,unknown_size_count:0,groups:{},files:[]};
let postPayload,resolvePost,selectionWrites=0,preview,fit,section,cartCount,cart=emptyCart,history=[],lastRequest;
const context=vm.createContext({$:el,node:(tag,text)=>new Element(tag,text),current:{id:'task'},dirty:true,
  currentSearchRegion:()=>({kind:'rectangle',bounds:{west:-80,east:-77,south:-88,north:-87}}),
  editor:{setSearch(){},fitSearch:footprint=>fit=footprint},status:()=>{},fail:error=>{throw error;},
  window:{workbenchView:{previewFootprint:value=>preview=value,show:id=>section=id,cartChanged:n=>cartCount=n},addEventListener(){}},
  taskTicket:1,document:{querySelectorAll,querySelector:()=>null},URL,Blob,encodeURIComponent,setTimeout,confirm:()=>true,localLink:()=>null,showLocalManifest(){},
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
    return {id:path.split('?')[0].split('/').pop(),task_id:'task',criteria:{source:'shadowcam',text:'',use_region:true,start_date:'',end_date:'',max_resolution:null,product_type:''},
      region_source:'request_snapshot',items:[{...item}],footprints:[],created_at,revision:1,current_revision:1,
      total_reported:60,total_loaded:60,matched:60,spatial_review:{study_area_m2:100},selected_count:Number(item.selected),offset:Number(lastRequest.get('offset'))};
  }});
const run=code=>vm.runInContext(code,context);
const app=fs.readFileSync('planetary_workbench/web/app.js','utf8');
run(app.slice(app.indexOf("let productVisit="),app.indexOf("function showProduct(")));
const raw=new Element('details');raw.append(el('product-detail'));raw.open=true;
context.availabilityLabels={};
for(const file of ['record-json','image-picker','search','files','batch','transfers'])run(fs.readFileSync('planetary_workbench/web/'+file+'.js','utf8'));
async function openTask(id){
  context.current={id};
  run('clearOnline()');await run('loadOnlineHistory()');
}
async function historyRecovery(){
  const base=context.api,fail=context.fail,errors=[];
  let broken,delay,release,ids=['new','previous'],key='original',onAdd;
  context.fail=error=>errors.push(error.message);
  context.api=async(path,method,body)=>{
    if(path==='tasks/task/searches')return ids.map(id=>({id,revision:1,created_at}));
    if(path.endsWith('/additions'))return onAdd(body);
    const prior=path.includes('/previous');
    if(path.endsWith('/download-cart')){
      if(prior&&broken==='cart')throw Error("待选异常");
      return {...emptyCart,revision:prior?8:7};
    }
    const ret=await base(path,method,body);
    if(!path.includes('?'))return ret;
    if(prior&&broken==='page')throw Error("历史异常");
    if(prior&&broken==='id')return {...ret,task_id:'foreign'};
    if(delay)await new Promise(resolve=>release=resolve);
    return {...ret,criteria:{...ret.criteria,source:prior?'lroc_nac':'shadowcam',text:ret.id},
      selection_key:key,selected_count:key==='original'?0:1,added_count:1};
  };
  const change=id=>{el('online-history').value=id;return el('online-history').listeners.change()};
  const state=()=>[run('onlineSession'),run('onlinePage?.id'),el('online-history').value,el('online-order').value,
    run('onlineOffset'),el('online-text').value,run('downloadCart?.revision'),el('download-target').value];
  try{
    await openTask('task');
    el('online-order').value='newest';el('download-target').value='target-A';
    await run('loadOnlinePage(false,50)');
    const original=state();
    for(broken of ['page','cart','id']){
      await change('previous');
      assert.deepEqual(state(),original);
      assert.match(el('online-status').textContent,/未切换/);
    }
    broken=null;
    await assert.rejects(run("loadOnlineHistory('missing')"),/未切换/);
    assert.deepEqual(state(),original);
    await run("loadOnlineHistory('previous')");
    assert.equal(el('online-source').value,'lroc_nac','返回原检索时恢复未编辑的查询条件');
    assert.equal(run('downloadCart.revision'),8);
    el('online-text').value='new draft';
    await run("loadOnlineHistory('new')");
    assert.equal(el('online-text').value,'new draft');
    delay=true;
    const move=change('previous');await new Promise(setImmediate);
    el('online-text').value='draft during switch';release();await move;delay=false;
    assert.equal(el('online-text').value,'draft during switch');
    el('online-filter').value='M01';el('online-order').value='newest';
    await run('refreshResultFilters()');
    onAdd=body=>{
      assert.equal(body.expected_selection_key,'original');
      key='second';throw Object.assign(Error('勾选已变化'),{status:409});
    };
    await el('online-additions').click();
    assert.deepEqual(errors,['勾选已变化']);
    assert.equal(el('online-filter').value,'M01');
    assert.equal(el('online-order').value,'newest');
    assert.equal(run('onlinePage.selection_key'),'second');
    onAdd=body=>{
      assert.equal(body.expected_selection_key,'second');
      return {selection_key:key='third',selected_count:1};
    };
    await el('online-additions').click();
    assert.equal(el('online-filter').value,'');
    assert.equal(el('online-order').value,'selected_desc');
    onAdd=()=>new Promise(resolve=>release=resolve);
    const pending=el('online-additions').click();await openTask('other');
    release({selection_key:'late',selected_count:1});await pending;
    assert.equal(run('onlineSession'),null);
    assert.equal(el('online-order').value,'source');
    ids=['new'];await openTask('task');
    assert.equal(run('onlineSession'),null,'原记录已移除时不能误开另一份检索');
    assert(!el('online-history').disabled);
    await change('new');
    assert.equal(run('onlineSession'),'new');
  }finally{
    context.api=base;context.fail=fail;
    run('onlineViews.clear();onlineOwner=null');
  }
}
async function tableScroll(){
  // Match the narrow desktop layout: two sticky columns, a 22px overlay and a long product ID.
  const rows=el('online-results'),replace=rows.replaceChildren,workspace=el('workspace');
  const wrap=Object.assign(new Element('.table-wrap'),{scrollLeft:162,scrollTop:2234,scrollHeight:2401,
    clientHeight:167,scrollWidth:1012,clientWidth:850,getBoundingClientRect:()=>({left:0})});
  const heading=new Element('tr');
  heading.cells=[null,{getBoundingClientRect:()=>({right:354})}];heading.append(rateCell);
  wrap.append(heading,rows);
  let x=811;
  rateCell.cellIndex=8;rateButton.getClientRects=()=>[{}];
  rateCell.getBoundingClientRect=()=>({left:x-wrap.scrollLeft,right:x+58-wrap.scrollLeft,width:58});
  // Removing all rows temporarily clamps both scroll offsets to zero in WebKit.
  rows.replaceChildren=function(){wrap.scrollTop=wrap.scrollLeft=0;replace.call(this);};
  const active=workspace.dataset.view;
  workspace.dataset.view='online-search-panel';
  await run('loadOnlinePage()');
  assert.deepEqual([wrap.scrollLeft,wrap.scrollTop],[162,2234]);
  const refreshing=run('loadOnlinePage()');
  wrap.scrollLeft=96;wrap.scrollTop=710;
  await refreshing;
  assert.deepEqual([wrap.scrollLeft,wrap.scrollTop],[96,710],"preserve a pan during refresh");

  const press=async()=>{
    context.document.activeElement=rateButton;rateButton.focused=false;
    rateButton.click();context.document.activeElement=context.document.body;
    await new Promise(setImmediate);
  };
  wrap.scrollLeft=0;
  await press();
  assert.equal(rateButton.dataset.direction,'desc');assert(rateButton.focused);
  assert.equal(rateCell.getBoundingClientRect().right,828,"header clear of the scrollbar");
  assert.equal(wrap.scrollTop,0);
  x=460;wrap.scrollLeft=162;await press();
  assert.equal(rateButton.dataset.direction,'asc');
  assert.equal(rateCell.getBoundingClientRect().left,356,"header clear of the sticky ID");
  wrap.scrollLeft=0;x=811;
  const pending=press();wrap.scrollLeft=21;await pending;
  assert.equal(wrap.scrollLeft,21,"do not override a later pan");
  const refocused=press();context.document.activeElement=el('online-filter');await refocused;
  assert(!rateButton.focused);assert.equal(wrap.scrollLeft,21);
  // Tab may focus a header even though its centre is still behind WebKit's overlay.
  let frame;
  context.requestAnimationFrame=fn=>frame=fn;
  const grid=el('online-table');grid.tag='#online-table';grid.append(heading);
  grid.parentElement=wrap;
  context.document.activeElement=rateButton;
  wrap.scrollLeft=0;grid.listeners.keydown({key:'Tab'});frame();
  assert.equal(rateCell.getBoundingClientRect().right,828);
  wrap.scrollLeft=0;grid.listeners.keydown({key:'Tab'});context.document.activeElement=el('online-filter');frame();
  assert.equal(wrap.scrollLeft,0,"do not pan after focus leaves the table");
  // The next page grows after a long ID appears. Follow a previously visible sort only.
  wrap.scrollLeft=0;x=670;
  const next=run('loadOnlinePage(false,50)');
  rows.replaceChildren=function(){x=811;wrap.scrollTop=wrap.scrollLeft=0;replace.call(this);};
  await next;
  assert.equal(rateCell.getBoundingClientRect().right,828);
  wrap.scrollLeft=0;
  await run('loadOnlinePage(false,0)');
  assert.equal(wrap.scrollLeft,0,"panning away from a sorted column is intentional");
  rows.replaceChildren=replace;rows.parentElement=null;rateCell.parentElement=null;
  workspace.dataset.view=active;context.document.activeElement=undefined;
  el('online-order').value='source';
  await run('loadOnlinePage(false,0,true)');
}
(async()=>{
  await historyRecovery();
  run('clearOnline()');
  el('online-filter-apply').click();
  assert.match(el('online-status').textContent,/尚无检索结果/);
  assert.equal(el('online-region').value,'free','未划区的新检索应可直接按编号、日期或分辨率筛选');
  el('has-region').checked=true;
  el('online-region').value='study';el('online-region').listeners.change();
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
  assert.match(el('online-validation').textContent,/不限区域/);
  assert(el('online-text').focused&&el('online-form').visible);
  // Clearing the date must repair stale WebKit validation without swallowing a real error.
  const emptyDate=context.window.imagePicker.emptyDate;
  let refreshed=0;
  const dateField={value:'',validity:{valid:true},matches:s=>s===':invalid',
    setCustomValidity:text=>{assert.equal(text,'');refreshed++;}};
  assert(emptyDate(dateField));assert.equal(refreshed,1);
  assert(!emptyDate({...dateField,validity:{valid:false,badInput:true}}));
  emptyDate({...dateField,validity:{valid:false,customError:true}});
  assert.equal(refreshed,1);
  el('online-start').value='2024-03-01';el('online-end').value='2024-02-29';
  await run('submitOnlineSearch()');
  assert.match(el('online-validation').textContent,/起始日期不能晚于/);
  assert.equal(postPayload,undefined);
  el('online-start').value='2024-02-29';el('online-end').value='';
  el('online-end').validity.badInput=true;
  await run('submitOnlineSearch()');
  assert.match(el('online-validation').textContent,/有效的 UTC 日期/);
  el('online-end').validity.badInput=false;
  run("onlinePage={criteria:{start_date:'2023-02-29',end_date:'2024-02-31'},truncated:true};searchIntegrity(onlinePage)");
  assert(el('online-complete').hidden);
  assert.match(el('online-integrity-info').textContent,/原记录日期无效/);
  run("searchIntegrity({criteria:{},truncated:true,batch_issue:'本批排除 2 条日期未知的记录。总数待核对。'})");
  assert.match(el('online-integrity-info').textContent,/排除 2 条/);
  run("searchIntegrity({criteria:{},truncated:true,batch_issue:'说明'.repeat(240)})");
  assert.match(el('online-integrity-info').textContent,/重试/);
  const confirm=context.confirm,questions=[];
  context.confirm=text=>{questions.push(text);return false;};
  await run('submitOnlineSearch()');
  assert.match(questions[0],/留空的日期不作限制/);
  assert.equal(postPayload,undefined);
  context.confirm=confirm;run('onlinePage=null');
  context.customDraft=custom;
  run('fillOnlineCriteria(customDraft)');
  assert.equal(el('online-region').value,'custom');
  assert.equal(el('online-west').value,-120);
  run('fillOnlineCriteria({use_region:true,rim_m:100000})');
  el('has-region').checked=false;
  const work=run('submitOnlineSearch()');
  assert(el('online-pairs').disabled);
  run('afterOnlineFilter(()=>{throw Error("检索未完成，不应打开上一次检索的像对")})');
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
  await tableScroll();

  // All three representations must keep the full name and distinguish the final character.
  const short=item.product_id,shape=item.footprint;
  for(const tag of ['button','a','strong']){
    item.footprint=tag==='button'?shape:null;
    item.source_url=tag==='strong'?null:'https://data.im-ldi.com/mds/lroc_published/1';
    for(const last of ['A','B']){
      const name='M'+'1'.repeat(198)+last;
      item.product_id=name;
      await run('loadOnlinePage()');
      const row=el('online-results').children[0];
      const id=row.children[1].children[0];
      assert.equal(id.tag,tag);assert.equal(id.textContent,name);assert(id.title.includes(name));
      assert.equal(id.children.at(-1).textContent,name.slice(-8));
      assert(row.children[0].children[0]['aria-label'].includes(name));
    }
  }
  item.product_id=short;item.footprint=shape;delete item.source_url;
  await run('loadOnlinePage()');
  assert.equal(el('online-results').children[0].children[1].children[0].children.length,0);

  // The UTC column must use the same day as the date filter even with a non-UTC system zone.
  for(const [raw,shown,full] of [
    ['2010-01-02T00:00:00.000001+01:00','2010-01-01 23:00:00','2010-01-01T23:00:00.000001Z'],
    ['2010-01-01T23:00:00.000002Z','2010-01-01 23:00:00','2010-01-01T23:00:00.000002Z'],
    ['2024-02-29 23:15:00.000300-0330','2024-03-01 02:45:00','2024-03-01T02:45:00.000300Z'],
    ['2025-01-01 00:01:02+08','2024-12-31 16:01:02','2024-12-31T16:01:02Z'],
    ['2025-01-01T00:00:00.123456','2025-01-01 00:00:00','2025-01-01T00:00:00.123456Z'],
    ['2024-02-29','2024-02-29','2024-02-29'],
    ['20250101T001234Z','2025-01-01 00:12:34','2025-01-01T00:12:34Z'],
    ['2024-03-01T00:59:59.999999999+01:00','2024-02-29 23:59:59','2024-02-29T23:59:59.999999999Z'],
    ['0001-01-01T00:00Z','0001-01-01 00:00:00','0001-01-01T00:00:00Z'],
    ...[null,{},'非法时间','2023-02-29T12:00:00Z','2024-01-01T01:2345Z','0001-01-01T00:00:00+01:00',
        '9999-12-31T23:00:01-0100','2024-03-01T00:15:00+00:60','2024-02-29X10:00:00Z',
        '2025-01-01T24:00:00Z','2025-01-01T00:00:00+25:00'].map(v=>[v,'—','未知'])
  ]){
    item.observed_at=raw;
    await run('loadOnlinePage()');
    const td=el('online-results').children[0].children[2];
    assert.equal(td.textContent,shown);
    assert.equal(td.title,full);
    assert.equal(td['aria-label'],full);
    assert.equal(run('onlinePage.items[0].observed_at'),raw);
  }
  delete item.observed_at;
  await run('loadOnlinePage()');
  const row=el('online-results').children[0];
  const size=row.children[6].children[0];
  assert.equal(size.textContent,'约 260 MB–1.04 GB');
  assert.deepEqual(size.children.map(n=>n.textContent),["约 260 MB","–1.04 GB"]);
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
  await run('refreshResultFilters()');
  await run('loadOnlinePage(false,50)');
  await openTask('other');
  assert.equal(run('onlineSession'),null);assert.equal(preview,null);
  for(const id of ['online-text','online-start','online-filter','online-coverage','online-effective','online-scene-rate','download-target'])assert.equal(el(id).value,'');
  assert.equal(el('online-effective-status').value,'all');
  assert.equal(el('online-order').value,'source');assert.equal(el('online-region').value,'free');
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
  await run('refreshResultFilters()');
  assert.equal(lastRequest,beforeFilter);
  assert.match(el('online-status').textContent,/整景有效成像率.*100/);
  assert.throws(()=>run('onlineMatchValues()'),/整景有效成像率/);
  assert.equal(el('online-scene-rate')['aria-invalid'],'true');
  assert.equal(el('online-scene-rate-error').hidden,false);
  assert(el('online-select-all').disabled);
  await run('loadOnlinePage()');
  assert.equal(lastRequest.get('min_scene_rate'),'0','刷新已生效条件不提交无效草稿');
  assert.equal(el('online-scene-rate').value,'101');
  el('online-scene-rate').value='0';
  el('online-filter').value='new draft';el('online-filter').listeners.input();
  assert.equal(el('online-scene-rate-error').hidden,true);
  assert.equal(el('online-filter-apply').textContent,'应用筛选');
  assert(el('online-select-all').disabled);
  await el('online-select-all').click();
  assert.equal(selectionWrites,1);
  await run('refreshResultFilters(true)');
  assert.equal(lastRequest.get('q'),'M01','排序不应用新编号');
  assert(el('online-select-all').disabled);
  await openTask('other');await openTask('task');
  assert.equal(el('online-filter').value,'new draft');
  assert.equal(lastRequest.get('q'),'M01','重开任务不应把输入中的编号当作已应用筛选');
  el('online-filter').value='M01';el('online-filter').listeners.input();
  assert(!el('online-select-all').disabled);
  // Replacing selected text with an IME candidate can briefly leave the search box empty.
  const appliedRequest=lastRequest;
  el('online-filter').value='';el('online-filter').listeners.input({isComposing:true});
  await new Promise(setImmediate);
  assert.equal(lastRequest,appliedRequest,"未确认的候选替换不应清除已应用的筛选");
  el('online-filter').value='月面';el('online-filter').listeners.input({isComposing:false});
  assert(el('online-select-all').disabled);
  el('online-filter').value='M01';el('online-filter').listeners.input();
  assert(!el('online-select-all').disabled);
  // Press Enter during a slow sort. Subsequent unsubmitted edits must not change the request.
  {
    const realApi=context.api,requests=[];
    let release;
    const hold=new Promise(resolve=>{release=resolve;});
    context.api=async (...args)=>{
      const response=await realApi(...args);
      requests.push(lastRequest.get('q'));
      if(requests.length===1)await hold;
      return response;
    };
    const sorting=run('refreshResultFilters(true)');
    for(const text of ['first','confirmed','later draft']){
      el('online-filter').value=text;el('online-filter').listeners.input();
      if(text!=='later draft')el('online-filter').listeners.keydown({key:'Enter',preventDefault(){}});
    }
    release();await sorting;
    assert.deepEqual(requests,['M01','confirmed']);
    assert.equal(run('onlinePage.filters.q'),'confirmed');
    assert.equal(el('online-filter').value,'later draft');
    assert(el('online-select-all').disabled);
    const clearing=run('refreshResultFilters(true)');
    el('online-filter').listeners.keydown({key:'Escape',preventDefault(){},stopPropagation(){}});
    await clearing;
    assert.equal(run('onlinePage.filters.q'),'');
    assert(!el('online-select-all').disabled);
    context.api=realApi;
    el('online-filter').value='M01';await run('refreshResultFilters()');
  }
  // Threshold review is local. The only analysis calls use a confirmed subset of this page.
  {
    const realApi=context.api,realConfirm=context.confirm,checks=[];
    context.availabilityLabels={};
    run(fs.readFileSync('planetary_workbench/web/image-picker.js','utf8'));
    context.window.effectiveUI={controls(){},cell(){},sceneCell(){},
      start:(kind,ids,local,force)=>checks.push([kind,Array.from(ids),local,force])};
    el('ef-stop').hidden=true;
    el('sq-unknown-local').parentElement=new Element('label');
    const review=Array.from({length:11},(_,i)=>({...item,id:'scene'+i,product_id:'P'+i,
      effective:i===1?{status:'failed'}:undefined}));
    context.api=async (path,method)=>{
      assert(!method);
      const page=await realApi(path);
      page.effective_key='region';
      page.excluded_by_threshold={unknown:11,below:0};
      if(lastRequest.get('threshold_view')==='unknown'){
        page.items=review;page.matched=review.length;
      }
      return page;
    };
    run("onlineConditions={start:'2025-01-01',min_incidence:0}");
    await run('refreshResultFilters()');
    const angle=el('sq-condition-list').children[1];
    assert.match(angle.textContent,/入射角 ≥ 0 °/);
    angle.click();await new Promise(resolve=>setImmediate(resolve));
    assert.deepEqual(JSON.parse(lastRequest.get('conditions')),{start:'2025-01-01'});
    await run('loadOnlinePage(false,50)');
    await el('sq-threshold-unknown').click();
    assert.equal(lastRequest.get('threshold_view'),'unknown');
    assert.equal(el('sq-condition-list').children[0].disabled,true);
    assert.equal(el('sq-unknown-preview').hidden,false);
    assert.match(el('sq-unknown-note').textContent,/官方产品页/);
    assert.equal(checks.length,0);
    context.confirm=msg=>{assert.match(msg,/8 景/);assert.match(msg,/P0、P2/);return false;};
    await el('sq-unknown-check').click();
    assert.equal(checks.length,0);
    el('sq-unknown-local').checked=true;
    el('sq-unknown-local').listeners.change();
    context.confirm=msg=>{assert.match(msg,/仅复核本地/);return true;};
    await el('sq-unknown-check').click();await el('sq-unknown-retry').click();
    assert.deepEqual(checks,[
      ['page',[0,2,3,4,5,6,7,8].map(i=>'scene'+i),true,false],
      ['page',['scene1'],true,false]
    ]);
    const getPage=context.api,submitted=[];
    run("onlinePage.matched_key='unknownIds';onlinePage.selection_key='originalSelection'");
    context.api=async(path,method,body)=>{
      if(!method)return getPage(path);
      assert(path.endsWith('/selection'));
      if(body.filters.threshold_view==='unknown'){
        assert.equal(body.expected_matched_key,'unknownIds');
        assert.equal(body.expected_selection_key,'originalSelection');
      }
      submitted.push(body.filters.threshold_view);
      return {matched:1,selected_count:1};
    };
    await el('online-select-all').click();
    await run("markOnlineMatches({},'add')");
    assert.deepEqual(submitted,['unknown',undefined]);
    el('online-order').value='product_asc';await run('loadOnlinePage()');
    await el('online-unknown-return').click();
    assert.equal(lastRequest.get('threshold_view'),null);
    assert.equal(lastRequest.get('offset'),'50');
    assert.equal(lastRequest.get('order'),'coverage');
    assert.equal(el('sq-unknown-preview').hidden,true);
    assert.equal(selectionWrites,1);
    context.api=realApi;context.confirm=realConfirm;
    delete context.window.effectiveUI;
    run('onlineConditions={}');await run('refreshResultFilters()');
  }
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
  el('transfer-engine').value='aria2-6';
  el('transfer-open').click();assert(inputs('transfer-choices')[0].checked);
  assert.match(el('transfer-selection').textContent,/缺少配套 XML/);
  // Older entries without a path still open without guessing the source archive.
  const path=history[0].files[0].relative_path;
  delete history[0].files[0].relative_path;
  run('updateTransferSelection()');
  assert.doesNotMatch(el('transfer-selection').textContent,/缺少配套 XML/);
  history[0].files[0].relative_path=path;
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
  assert(el('product-dialog').open&&!raw.open&&el("product-dialog").scrollTop===0);
  assert(el('product-summary').children.some(node=>node.textContent.includes('172.5° 至 -175°')));
  el('online-estimated').click();await new Promise(setImmediate);
  assert.equal(lastRequest.get('relation'),'footprint_estimated');
  el('online-results').children[0].children[1].children[0].click();assert.equal(fit,item.footprint);
  assert.equal(history.length,1);assert.equal(selectionWrites,1);
  await pairAndPickerScopes(context.api);
  console.log('Footprint verification, stop, retry, audit labels, filters and bounds passed');
  console.log('Search, preview, task isolation, and download preparation checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});

async function pairAndPickerScopes(request){
  context.dirty=context.saving=context.selectionPending=false;
  context.window.pairConditions={recommended:{},mount:()=>({fields:[],resetView(){},write(){},refresh(){}})};
  for(const id of ['selected','order','effective-status'])el('an-'+id).parentElement=new Element('label');
  run(fs.readFileSync('planetary_workbench/web/analysis.js','utf8'));
  const sent=[];
  context.api=async(path,method,body)=>{
    if(method==='POST'&&path.endsWith('/pairs')){sent.push(body);throw Error('停止在本地请求');}
    return request(path,method,body);
  };
  const submit=()=>el('an-filter').onsubmit({preventDefault(){}});
  run('Object.assign(onlinePage,{selection_key:"AB",selected_count:2,area_key:"region"})');
  run('onlineFilterRefresh={};onlineBusy=true;onlineControls()');
  assert(!el('online-pairs').disabled);
  el('online-pairs').onclick();
  assert(!el('analysis-dialog').open);
  const deferred=run('onlineFilterRefresh.open');
  run('onlineFilterRefresh=null;onlineBusy=false;onlineControls()');
  deferred();
  assert(el('analysis-dialog').open&&el('an-selected').checked);
  run('onlineSession="new";onlinePage.total_loaded=3209');
  submit();assert.match(el('an-message').textContent,/检索.*已切换/);
  run('onlineSession="verified";onlinePage.area_key="different"');
  submit();assert.match(el('an-message').textContent,/研究区已切换/);
  run('onlinePage.area_key="region";onlinePage.selection_key="CD"');
  submit();assert.match(el('an-message').textContent,/勾选已变化/);
  assert.equal(sent.length,0);
  submit();await new Promise(setImmediate);
  assert.equal(sent.length,1);
  assert.equal(sent[0].search_id,'verified');
  assert.equal(sent[0].selection_key,'CD');
  assert.equal(sent[0].expected_area_key,'region');
  context.api=async(path,method,body)=>{
    if(path.endsWith('/pairs')&&method==='POST')return {source:'online',search_id:'verified'};
    if(path.includes('/selection?'))return {selection_key:'EF',selected_ids:['E','F'],items:[]};
    const data=await request(path,method,body);
    return {...data,selected_count:2,selection_key:'EF',area_key:'region'};
  };
  submit();await new Promise(setImmediate);
  assert.match(el('an-message').textContent,/勾选已变化/);
  assert.equal(run('onlinePage.selection_key'),'EF');
  el('analysis-dialog').close();

  // Confirming stale results must refresh only the count. A second user action is required.
  let timer,previews=0;
  const writes=[];
  Object.assign(context,{availabilityLabels:{},clearTimeout(){},setTimeout:fn=>{timer=fn;},
    Option:class{constructor(label,value){this.value=value;}}});
  context.document.body=new Element('body');
  for(const id of ['online-relation','online-effective-status'])el(id).options=[];
  run(fs.readFileSync('planetary_workbench/web/image-picker.js','utf8'));
  context.api=async(path,method,body)=>{
    if(!path.endsWith('/selection'))return request(path,method,body);
    if(body.operation==='count'){
      assert(body.include_keys);
      return ++previews===1?{matched:2,selected_count:2,selection_key:'EF',matched_key:'XY'}:
        {matched:2,selected_count:3,selection_key:'EFG',matched_key:'XZ'};
    }
    writes.push(body);
    if(writes.length===1)throw Object.assign(Error('匹配影像已变化。'),{status:409});
    return {matched:2,selected_count:2};
  };
  run('openOnlineConditions()');
  const dialog=context.document.body.children[0],form=dialog.children[0];
  const buttons=form.children.at(-1).children,apply=buttons.at(-1),op=buttons.at(-2);
  await timer();op.value='replace';op.onchange();
  const confirm=()=>form.onsubmit({submitter:apply,preventDefault(){}});
  await confirm();
  assert(dialog.open&&apply.disabled);
  await timer();
  assert(dialog.open&&!apply.disabled);
  assert.equal(writes.length,1);
  assert.match(form.children.at(-2).textContent,/变化.*匹配 2 景.*原已选 3 景/);
  await confirm();
  assert.equal(dialog.open,false);
  assert.deepEqual(writes.map(b=>[b.operation,b.expected_matched,b.expected_selection_key,b.expected_matched_key]),
    [['replace',2,'EF','XY'],['replace',2,'EFG','XZ']]);
}
