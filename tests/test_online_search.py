import copy
import csv
import io
import importlib.util
import json
import tempfile
import sys
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import online_search as search
from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService
from planetary_workbench.server import LocalServer

FIXTURE=json.loads((Path(__file__).parent/'fixtures/ser_shadowcam.json').read_text())


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.service=WorkbenchService(Path(self.tmp.name));self.task=self.service.store.create_task({'name':'lunar search'})
        self.client=self.service.searches
        self.payload={'source':'shadowcam','text':'M013049982','use_region':False}

    def create(self,response=None,payload=None):
        with patch.object(search,'fetch',return_value=(copy.deepcopy(response or FIXTURE),'test-sha')):
            return self.client.search(self.task['id'],payload or self.payload)

    def test_no_region_needed_for_non_spatial_queries(self):
        for field in (dict(text="M013049982"),dict(start_date="2023-01-03"),dict(end_date="2023-01-06"),
                      dict(max_resolution=2.5)):
            c = search.criteria(field, self.task)
            self.assertFalse(c["use_region"])
            self.assertIsNone(c["bounds"])
            q = json.loads(urllib.parse.parse_qs(urllib.parse.urlsplit(search.query_url(c)).query)["MDS_SEARCH"][0])
            self.assertNotIn("common-geography-pgg_search", q["query"])
        page = self.create(payload=dict(text="M013049982"))
        self.assertFalse(page["criteria"]["use_region"])
        self.assertIsNone(page.get("region_snapshot"))
        with self.assertRaises(ValidationError):
            search.criteria(dict(text="M013049982", use_region=True), self.task)

    def test_fixed_source_query_and_invalid_criteria_never_become_urls(self):
        for value in ({'source':'https://evil.test'},{'source':[]},{'url':'https://evil.test'},
                      {'use_region':False},{'use_region':True},{'use_region':'yes'},
                      {'use_region':False,'text':'a\n'}, {'use_region':False,'max_resolution':True},
                      {'use_region':False,'max_resolution':float('nan')},
                      {'start_date':'20230103','use_region':False},
                      {'start_date':'2023-02-30','use_region':False},
                      {'start_date':'2024-01-01','end_date':'2023-01-01','use_region':False},
                      {'text':'x','use_region':False,'product_type':'CDR'}):
            with self.subTest(value=value),self.assertRaises(ValidationError):search.criteria(value,self.task)
        c=search.criteria(self.payload,self.task);url=search.query_url(c)
        self.assertTrue(url.startswith(search.ENDPOINT+'?'))
        params=json.loads(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)['MDS_SEARCH'][0])
        self.assertEqual(params['datasets'],['luna_shadowcam_pds'])
        self.assertEqual(params['query']['common-tsvector-text_search'],'M013049982')

    def test_polar_expansion_and_independent_search_box(self):
        original=dict(west=-180,east=0,south=-90,north=-80)
        region={'kind':'rectangle','bounds':original}
        expanded=self.create(payload={'region':region,'use_region':True,'rim_m':100000})
        bounds=expanded['criteria']['bounds']
        self.assertEqual((bounds['west'],bounds['east'],bounds['south']),(-180,180,-90))
        self.assertAlmostEqual(bounds['north'],-76.7022,places=3)
        box=dict(west=-180,east=120,south=-90,north=-75)
        custom=self.create(payload={'region':region,'use_region':True,'query_bounds':box})
        self.assertEqual(custom['criteria']['bounds'],box)
        self.assertEqual(custom['criteria']['query_bounds'],box)
        self.assertEqual(custom['spatial_review']['study_area_m2'],expanded['spatial_review']['study_area_m2'])
        self.assertEqual(search.criteria({'use_region':False,'query_bounds':box},self.task)['bounds'],box)
        for invalid in (box | {'south':-91},box | {'north':-90},None):
            with self.assertRaises(ValidationError):
                search.criteria({'use_region':False,'query_bounds':invalid},self.task)
        with self.assertRaises(ValidationError):
            search.criteria({'query_bounds':box,'rim_m':100},self.task | {'region':region})

    def test_saved_region_snapshot_dates_resolution_and_lroc_product_type(self):
        from planetary_workbench.domain import rectangle
        region=rectangle({'west':-80,'east':-77,'south':-88,'north':-87})
        task={**self.task,'region':region}
        payload={'source':'lroc_nac','use_region':True,'start_date':'2023-01-03','end_date':'2023-01-04','max_resolution':3,'product_type':'CDR'}
        c=search.criteria(payload,task);params=json.loads(urllib.parse.parse_qs(urllib.parse.urlsplit(search.query_url(c)).query)['MDS_SEARCH'][0])
        self.assertEqual(params['query']['common-geography-pgg_search'],'-80.0,-77.0,-88.0,-87.0')
        self.assertEqual(params['query']['luna_lroc_pds_nac_edrcdr-selectval-edr_cdr_indicator'],'CDR')
        self.assertIn('rng,2023-01-03T00:00:00Z,2023-01-04',params['query']['luna_lroc_pds_nac_edrcdr-timestamptz-start_time'])

    def test_real_response_normalization_source_metadata_and_outline(self):
        page=self.create();self.assertEqual(page['total_loaded'],1);self.assertFalse(page['truncated'])
        item=page['items'][0];self.assertEqual(item['product_id'],'M013049982SE');self.assertEqual(item['resolution_m'],1.8327)
        self.assertEqual(item['quality_status'],'not_evaluated')
        self.assertEqual(item['source_url'],'https://data.im-ldi.com/mds/shadowcam_published/978')
        if item['footprint'] is not None:self.assertEqual(item['footprint']['type'],'Polygon')
        else:self.assertEqual(item['footprint_status'],'optional_dependency_missing')
        detail=self.client.detail(self.task['id'],page['id'],item['id']);self.assertEqual(detail['raw_metadata'],FIXTURE[0]['data'][0])
        self.assertNotIn('raw_metadata',item);self.assertEqual(self.service.catalog.list(self.task['id']),[])

    def test_scene_sizes_are_estimates_for_individual_science_files(self):
        lroc=json.loads((Path(__file__).parent/'fixtures/ser_lroc.json').read_text())
        page=self.create(lroc,{'source':'lroc_nac','use_region':False,'text':'M117027072'})
        self.assertEqual(len(page['items']),2)
        for item in page['items']:
            self.assertEqual(item['size_estimates'],dict(raw=132231168,calibrated=264462336))
        page=self.create()
        self.assertEqual(page['items'][0]['size_estimates'],dict(raw=3144*83968,calibrated=3072*83968*4))
        for bad in (None,0,True,-2,3.5,'NaN',1_000_001):
            row={'instrument':'ShadowCam','raw_metadata':{'line_samples':3144,'lines':bad}}
            self.assertEqual(search.image_size_estimates([row]),{})

    def test_sort_estimated_size_before_paging_missing_last(self):
        original=FIXTURE[0]['data'][0]
        rows=[{**original,'identifier':f'M{i:09d}SE','lines':i} for i in range(52)]
        page=self.create([{**FIXTURE[0],'data':rows,'total_count':len(rows)}])
        for order,first,last in [('size_desc',51,1),('size_asc',1,51)]:
            def query(offset):
                return self.client.page(self.task['id'],page['id'],offset,order=order)['items']
            self.assertEqual(query(0)[0]['size_estimates']['raw'],3144*first)
            tail=query(50)
            self.assertEqual([r['size_estimates'].get('raw') for r in tail],[3144*last,None])

    def test_invalid_remote_structures_and_external_links_are_not_trusted(self):
        for response in ({},[],[{}],[{'dataset':'other','data':[],'total_count':0}],
                         [{'dataset':'luna_shadowcam_pds','data':[{}],'total_count':1}]):
            with self.assertRaises(ValidationError):search.normalize(response,search.criteria(self.payload,self.task))
        response=copy.deepcopy(FIXTURE);response[0]['data'][0]['url']='https://evil.test';response[0]['data'][0]['resolution']='NaN'
        items,_,_,_=search.normalize(response,search.criteria(self.payload,self.task))
        self.assertIsNone(items[0]['source_url']);self.assertIsNone(items[0]['resolution_m'])
        self.assertEqual(search.footprint({'pgg_search':'not hex'})[1],'unsupported')

    def test_real_lroc_response_preserves_official_product_links_and_type(self):
        response=json.loads((Path(__file__).parent/'fixtures/ser_lroc.json').read_text())
        c=search.criteria({'source':'lroc_nac','text':'M117027072','use_region':False},self.task)
        items,total,_,_=search.normalize(response,c)
        self.assertGreater(total,0);self.assertEqual(items[0]['product_type'],'CDR')
        self.assertTrue(items[0]['source_url'].startswith('https://data.lroc.im-ldi.com/lroc/view_lroc/'))
        for url in ('javascript:alert(1)','https://data.im-ldi.com.evil/mds/a/1','https://data.lroc.im-ldi.com/lroc/view_lroc/../bad','https://user@data.im-ldi.com/mds/a/1'):
            self.assertFalse(search.safe_source_url(url))
        with patch.dict(sys.modules,{'shapely':None}):
            geometry,status=search.footprint(FIXTURE[0]['data'][0])
        self.assertIsNone(geometry);self.assertEqual(status,'optional_dependency_missing')

    def test_cross_page_selection_offline_reopen_dedup_filter_and_csv(self):
        response=copy.deepcopy(FIXTURE);response[0]['data']=[{**response[0]['data'][0],'identifier':f'M{i:09d}SE'} for i in range(110)]
        response[0]['data'].append(response[0]['data'][0]);response[0]['total_count']=111
        page=self.create(response);self.assertEqual(page['deduplicated'],1)
        ids=[page['items'][0]['id'],self.client.page(self.task['id'],page['id'],50)['items'][0]['id']]
        self.client.select(self.task['id'],page['id'],{'ids':ids,'selected':True})
        reopened=search.OnlineSearch(self.service.store)
        with patch.object(search,'fetch',side_effect=AssertionError('离线记录不应联网')):
            page2=reopened.page(self.task['id'],page['id'],50);self.assertEqual(page2['selected_count'],2)
            self.assertTrue(page2['items'][0]['selected'])
            if importlib.util.find_spec('shapely'):
                self.assertEqual(len(page2['footprints']),2)
            else:
                self.assertEqual(page2['footprints'],[])
                self.assertEqual(page2['items'][0]['footprint_status'],'optional_dependency_missing')
            filtered=reopened.page(self.task['id'],page['id'],0,'M000000050');self.assertEqual(filtered['matched'],1)
            chosen=reopened.selection(self.task['id'],page['id'])
            self.assertEqual(chosen['selected_ids'],ids)
            self.assertEqual([v['id'] for v in chosen['items']],ids)
            rows=list(csv.reader(io.StringIO(reopened.export(self.task['id'],page['id']).lstrip('\ufeff'))))
            self.assertEqual(len(rows),3);self.assertIn('M000000050SE',rows[2])

    def test_remote_truncation_is_explicit_and_empty_results_are_valid(self):
        response=copy.deepcopy(FIXTURE);response[0]['total_count']=6000
        self.assertTrue(self.create(response)['truncated'])
        response[0].update(data=[],total_count='0');page=self.create(response)
        self.assertEqual(page['items'],[]);self.assertFalse(page['has_more']);self.assertFalse(page['truncated'])

    def test_task_boundaries_selection_validation_and_missing_products(self):
        page=self.create();other=self.service.store.create_task({'name':'other'})
        with self.assertRaises(KeyError):self.client.page(other['id'],page['id'])
        with self.assertRaises(ValidationError):self.client.select(self.task['id'],page['id'],{'ids':['unknown'],'selected':True})
        with self.assertRaises(ValidationError):self.client.select(self.task['id'],page['id'],{'ids':[[]],'selected':True})
        with self.assertRaises(KeyError):self.client.detail(self.task['id'],page['id'],'unknown')
        self.assertEqual(self.client.history(other['id']),[])

    def test_failure_and_concurrent_queries_preserve_saved_history(self):
        page=self.create()
        with patch.object(search,'fetch',side_effect=ValidationError('network failed')):
            with self.assertRaises(ValidationError):self.client.search(self.task['id'],self.payload)
        self.client.lock.acquire()
        try:
            with self.assertRaises(ValidationError):self.client.search(self.task['id'],self.payload)
        finally:self.client.lock.release()
        self.assertEqual(self.client.history(self.task['id'])[0]['id'],page['id'])

    def test_task_revision_changes_during_request_preserve_frozen_provenance(self):
        def fetch(_):
            self.service.store.update_task(self.task['id'],{'revision':self.task['revision'],'task':{'name':'changed','goal':'catalog','notes':''},'region':None})
            return copy.deepcopy(FIXTURE),'sha'
        with patch.object(search,'fetch',side_effect=fetch):page=self.client.search(self.task['id'],self.payload)
        self.assertNotEqual(page['current_revision'],page['revision']);self.assertEqual(page['revision'],self.task['revision'])

    def test_unsaved_region_is_validated_and_frozen_without_saving_task(self):
        draft={'kind':'rectangle','bounds':{'west':-80,'east':-77,'south':-88,'north':-87}}
        page=self.create(payload={**self.payload,'use_region':True,'region':draft})
        self.assertEqual(page['region_source'],'request_snapshot')
        self.assertEqual(page['criteria']['bounds']['west'],-80)
        self.assertEqual(page['region_snapshot']['geometry']['type'],'Polygon')
        self.assertEqual(self.service.store.get_task(self.task['id']),self.task)
        restored=self.client.page(self.task['id'],page['id'])
        self.assertEqual(restored['region_snapshot'],page['region_snapshot'])
        with self.assertRaises(ValidationError):self.create(payload={**self.payload,'region':draft})
        draft['bounds']['north']=100
        with self.assertRaises(ValidationError):self.create(payload={**self.payload,'use_region':True,'region':draft})

    def test_csv_cells_cannot_start_spreadsheet_formulas(self):
        response=copy.deepcopy(FIXTURE);response[0]['data'][0]['start_time']='=HYPERLINK("bad")'
        page=self.create(response);self.client.select(self.task['id'],page['id'],{'ids':[page['items'][0]['id']],'selected':True})
        rows=list(csv.reader(io.StringIO(self.client.export(self.task['id'],page['id']))))
        self.assertTrue(rows[1][4].startswith("'="))

    def test_search_connection_errors_explain_recovery(self):
        cases = [
            (TimeoutError('timed out'), '响应超时'),
            (urllib.error.URLError(TimeoutError('timed out')), '响应超时'),
            (urllib.error.URLError('timed out'), '响应超时'),
            (urllib.error.URLError('offline'), '检查网络'),
            (urllib.error.HTTPError(search.ENDPOINT, 429, 'Too many requests', {}, None), '过于频繁'),
            (urllib.error.HTTPError(search.ENDPOINT, 503, 'Service unavailable', {}, None), 'HTTP 503'),
        ]
        for exc, reason in cases:
            with self.subTest(reason=reason), patch.object(search, 'metadata_request', side_effect=exc):
                with self.assertRaisesRegex(ValidationError, reason) as caught:
                    search.fetch(search.ENDPOINT)
                self.assertIs(caught.exception.__cause__, exc)
                self.assertNotIn('urlopen', str(caught.exception))

    def test_network_bounds_bad_json_redirect_and_nonfinite_values(self):
        with self.assertRaises(ValidationError):
            search.MetadataSource().redirect_request(None,None,302,'',{},'https://elsewhere.invalid')
        with self.assertRaises(ValidationError):
            search.metadata_request('https://other.invalid/')
        for content,url in ((b'NaN',search.ENDPOINT),(b'html',search.ENDPOINT),(b'[]','https://evil.test')):
            response=io.BytesIO(content);response.geturl=lambda:url
            with patch.object(search,'metadata_request',return_value=response),self.assertRaises(ValidationError):search.fetch(search.ENDPOINT)
        with patch.object(search,'MAX_BYTES',1),patch.object(search,'metadata_request') as opening:
            response=io.BytesIO(b'[]');response.geturl=lambda:search.ENDPOINT;opening.return_value=response
            with self.assertRaises(ValidationError):search.fetch(search.ENDPOINT)
        with patch.object(search,'metadata_request',side_effect=urllib.error.URLError('offline')),self.assertRaises(ValidationError):search.fetch(search.ENDPOINT)


class SearchApiTests(unittest.TestCase):
    def test_authenticated_query_selection_detail_export_and_task_scope(self):
        with tempfile.TemporaryDirectory() as scratch:
            service=WorkbenchService(scratch);task=service.store.create_task({'name':'API search'});server=LocalServer(service);server.start()
            try:
                base=f'/api/tasks/{task["id"]}/searches'
                def call(path,method='GET',data=None,auth=True):
                    request=urllib.request.Request(server.origin+path,method=method,data=None if data is None else json.dumps(data).encode(),headers={'Content-Type':'application/json',**({'Authorization':'Bearer '+server.token} if auth else {})})
                    with urllib.request.urlopen(request) as response:return response.read()
                with self.assertRaises(urllib.error.HTTPError) as error:call(base,auth=False)
                self.assertEqual(error.exception.code,401)
                error.exception.close()
                self.assertEqual([x["count"] for x in json.loads(call(base+"/directory"))],[0,0])
                with patch.object(search,'fetch',return_value=(copy.deepcopy(FIXTURE),'sha')):
                    data=json.loads(call(base+"/directory","POST",{"source":"shadowcam","action":"rebuild"}))
                    self.assertEqual(data[0]["count"],1)
                    result=json.loads(call(base,'POST',{'text':'M013049982','use_region':False}))
                path=base+'/'+result['id'];item=result['items'][0]
                self.assertEqual(json.loads(call(path+'/selection','PUT',{'ids':[item['id']],'selected':True}))['selected_count'],1)
                chosen=json.loads(call(path+'/selection?q=ignore&offset=0'))
                self.assertEqual(chosen,dict(selected_ids=[item['id']],offset=0,has_more=False,
                    selection_key=search.fingerprint([item['id']]),
                    items=[dict(id=item['id'],scene='M013049982S',observed_at=item['observed_at'],footprint=item['footprint'])]))
                self.assertEqual(json.loads(call(path+'/selection?offset=50'))['items'],[])
                for bad in ('-1','1.5'):
                    with self.assertRaises(urllib.error.HTTPError) as error:call(path+'/selection?offset='+bad)
                    self.assertEqual(error.exception.code,400);error.exception.close()
                self.assertIn(b'M013049982SE',call(path+'/export.csv'))
                self.assertIn('raw_metadata',json.loads(call(path+'/detail?id='+urllib.parse.quote(item['id']))))
                self.assertEqual(json.loads(call(base))[0]['id'],result['id'])
                review=json.loads(call(path+'/review-region','POST',{}))
                self.assertEqual(review['spatial_review']['counts']['not_checked'],1)
                self.assertEqual(review['selected_count'],1)
                with patch.object(search, "fetch", side_effect=AssertionError("已有有效轮廓，禁止再次查询")):
                    verified=json.loads(call(path+'/verify-footprints','POST',{}))
                self.assertNotEqual(verified["id"],result["id"])
                self.assertEqual(verified["footprint_audit"]["original_search_id"],result["id"])
                self.assertEqual(verified["selected_count"],1)
                with self.assertRaises(urllib.error.HTTPError) as error:
                    call(path+'/verify-footprints','POST',{"url":"https://example.invalid"})
                self.assertEqual(error.exception.code,400)
                error.exception.close()
                self.assertEqual(json.loads(call(path+'?relation=not_checked'))['matched'],1)
                with self.assertRaises(urllib.error.HTTPError) as error:call(path+'/review-region','POST',{'region':{}})
                self.assertEqual(error.exception.code,400);error.exception.close()
                other=service.store.create_task({'name':'other'})
                with self.assertRaises(urllib.error.HTTPError) as error:call(f'/api/tasks/{other["id"]}/searches/'+result['id']+'/selection')
                self.assertEqual(error.exception.code,404);error.exception.close()
                with self.assertRaises(urllib.error.HTTPError) as error:call(f'/api/tasks/{other["id"]}/searches/'+result['id'])
                self.assertEqual(error.exception.code,404)
                error.exception.close()
            finally:server.shutdown();server.server_close()


if __name__=='__main__':unittest.main()
