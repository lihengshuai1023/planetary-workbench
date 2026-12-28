import copy
import io
import json
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import download_manifest as planning
from planetary_workbench import online_search
from planetary_workbench.domain import ValidationError,ConflictError
from planetary_workbench.service import WorkbenchService
from planetary_workbench.server import LocalServer

FIXTURES=Path(__file__).parent/'fixtures'
HTML=(FIXTURES/'file_links_shadowcam.html').read_text()
RESPONSE=json.loads((FIXTURES/'ser_shadowcam.json').read_text())
PRODUCT={'product_id':'M013049982SE','instrument':'ShadowCam','source_url':'https://data.im-ldi.com/mds/shadowcam_published/978'}


class FileSourceTests(unittest.TestCase):
    def test_page_timeout_has_one_retry_but_limits_and_wrong_sources_stop(self):
        response=io.BytesIO(HTML.encode())
        response.geturl=lambda:PRODUCT['source_url']
        with patch.object(planning,'request',side_effect=[urllib.error.URLError(TimeoutError()),response]) as get:
            self.assertTrue(planning.discover(PRODUCT)['files'])
            self.assertEqual(get.call_count,2)
        for error,attempts in [(TimeoutError(),2),(ValidationError('来源不符'),1),
                               (urllib.error.HTTPError(PRODUCT['source_url'],429,'busy',{},None),1)]:
            with patch.object(planning,'request',side_effect=error) as get:
                with self.assertRaises(ValidationError):
                    planning.discover(PRODUCT)
                self.assertEqual(get.call_count,attempts)

    def test_real_shadowcam_links_distinguish_raw_calibrated_maps_browse_and_labels(self):
        files=planning.parse_files(HTML,PRODUCT['source_url'],PRODUCT);by_name={v['filename']:v for v in files}
        self.assertEqual(len(files),28)
        for name,role in [('M013049982SE.cub','raw'),('M013049982SC.cub','calibrated'),('M013049982S_map_raw.tif','map_projected'),('M013049982S_map_stretched.tif','browse')]:
            self.assertEqual(by_name[name]['role'],role);self.assertIsNotNone(by_name[name]['label_id'])
        self.assertTrue(by_name['M013049982S_map_stretched.tif']['display_only'])
        self.assertTrue(all(v['bytes'] is None and v['local_status']=='not_checked' for v in files))

    def test_lroc_protocol_relative_links_types_and_lossy_browse(self):
        product={'product_id':'M117027072RC','instrument':'LROC NAC'}
        files=planning.parse_files((FIXTURES/'file_links_lroc.html').read_text(),'https://data.lroc.im-ldi.com/lroc/view_lroc/LRO-L-LROC-3-CDR-V1.0/M117027072RC',product)
        self.assertEqual([v['role'] for v in files],['raw','calibrated','browse'])
        self.assertTrue(files[2]['display_only']);self.assertIsNone(files[0]['label_id'])
        self.assertTrue(all(v['url'].startswith('https://pds.lroc.im-ldi.com/') for v in files))

    def test_unlisted_labels_foreign_observations_escape_and_external_hosts_are_not_invented(self):
        url='https://pds.shadowcam.im-ldi.com/observation/2023/003/M013049982S/M013049982SE.cub'
        html=f'<a href="{url}">Raw</a><a href="{url}">duplicate</a>'
        for bad in (url.replace('M013049982','M999999999'),url.replace('/observation/','/observation/../'),url.replace('pds.shadowcam.im-ldi.com','evil.test'),url+'?next=1','file:///tmp/a.cub'):
            html+=f'<a href="{bad}">bad</a>'
        files=planning.parse_files(html,PRODUCT['source_url'],PRODUCT)
        self.assertEqual(len(files),1);self.assertIsNone(files[0]['label_id'])

    def test_bounded_html_discovery_does_not_fetch_scientific_files(self):
        response=io.BytesIO(HTML.encode());response.geturl=lambda:PRODUCT['source_url']
        with patch.object(planning,'request',return_value=response) as request:
            result=planning.discover(PRODUCT)
        request.assert_called_once_with(PRODUCT['source_url'],canonical_url='https://data.im-ldi.com/mds/shadowcam_published/M013049982S');self.assertEqual(len(result['files']),28)
        self.assertEqual(len(result['page_sha256']),64)
        response=io.BytesIO(b'xx');response.geturl=lambda:PRODUCT['source_url']
        with patch.object(planning,'PAGE_LIMIT',1),patch.object(planning,'request',return_value=response),self.assertRaises(ValidationError):planning.discover(PRODUCT)
        with self.assertRaises(ValidationError):planning.discover({**PRODUCT,'source_url':'https://evil.test'})
        with self.assertRaises(ValidationError):planning.NoRedirect().redirect_request(None,None,None,None,None,None)

    def test_head_checks_only_metadata_and_preserves_unknown_or_failed_status(self):
        class HeadResponse(io.BytesIO):
            headers={'Content-Length':'1000','ETag':'test-etag','Content-Type':'image/tiff'}
            def read(self,*args):raise AssertionError('HEAD 检查不能读取正文')
        with patch.object(planning,'request',return_value=HeadResponse()) as request:
            result=planning.check_file({'url':'https://example.invalid/fixture.tif'})
        request.assert_called_once_with('https://example.invalid/fixture.tif',method='HEAD',timeout=8,asset_url='https://example.invalid/fixture.tif')
        self.assertEqual(result['bytes'],1000);self.assertEqual(result['remote_status'],'reachable_not_verified')
        response=HeadResponse();response.headers={'Content-Type':'text/html'}
        with patch.object(planning,'request',return_value=response):result=planning.check_file({'url':'fixture'})
        self.assertIsNone(result['bytes']);self.assertEqual(result['remote_status'],'check_failed')
        with patch.object(planning,'request',side_effect=urllib.error.URLError('offline')):
            self.assertEqual(planning.check_file({'url':'fixture'})['remote_status'],'check_failed')

    def test_only_one_known_observation_canonical_redirect_is_allowed(self):
        canonical='https://data.im-ldi.com/mds/shadowcam_published/M013049982S'
        handler=planning.NoRedirect(canonical);req=urllib.request.Request(PRODUCT['source_url'])
        redirected=handler.redirect_request(req,None,303,'See Other',{},canonical)
        self.assertEqual(redirected.full_url,canonical)
        with self.assertRaises(ValidationError):handler.redirect_request(req,None,303,'See Other',{},canonical)
        with self.assertRaises(ValidationError):planning.NoRedirect(canonical).redirect_request(req,None,303,'See Other',{},canonical.replace('M013049982','M999999999'))

    def test_verified_lroc_archive_migration_keeps_head_and_same_file_identity(self):
        old='https://pds.lroc.im-ldi.com/data/LRO-L-LROC-3-CDR-V1.0/LROLRC_1002/DATA/MAP/2010001/NAC/M117027072RC.IMG'
        new='https://pds.mcp.nasa.gov/data/store/img/lunar_reconnaissance_orbiter/pds4/lroc/lro-l-lroc-3-cdr/LROLRC_1002/DATA/MAP/2010001/NAC/M117027072RC.IMG'
        request=urllib.request.Request(old,method='HEAD')
        redirected=planning.NoRedirect(asset_url=old).redirect_request(request,None,302,'Found',{},new)
        self.assertEqual(redirected.get_method(),'HEAD');self.assertEqual(redirected.full_url,new)
        for bad in (new.replace('M117027072RC','M999999999RC'),new.replace('pds.mcp.nasa.gov','evil.test'),new+'?x=1'):
            with self.assertRaises(ValidationError):planning.NoRedirect(asset_url=old).redirect_request(request,None,302,'Found',{},bad)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.service=WorkbenchService(self.tmp.name);self.task=self.service.store.create_task({'name':'No local inventory'})
        response=copy.deepcopy(RESPONSE);response[0]['data'].append({**response[0]['data'][0],'identifier':'M013049982SC'});response[0]['total_count']=2
        with patch.object(online_search,'fetch',return_value=(response,'response-sha')):self.search=self.service.searches.search(self.task['id'],{'text':'M013049982','use_region':False})
        self.client=self.service.downloads

    def catalog(self,index=0):
        document={'source_url':PRODUCT['source_url'],'page_sha256':'source-sha','discovered_at':'fixture-time','files':planning.parse_files(HTML,PRODUCT['source_url'],PRODUCT)}
        with patch.object(planning,'discover',return_value=document):return self.client.catalog(self.task['id'],self.search['id'],self.search['items'][index]['id'])

    def select(self,catalog,names,include_labels=True):
        revision=self.client.cart(self.task['id'],self.search['id'])['revision']
        return self.client.select(self.task['id'],self.search['id'],{'catalog_id':catalog['id'],'file_ids':[v['id'] for v in catalog['files'] if v['filename'] in names],'include_labels':include_labels,'expected_revision':revision})

    def create(self,target=''):
        return self.client.create(self.task['id'],self.search['id'],{'target_directory':target,'expected_revision':self.client.cart(self.task['id'],self.search['id'])['revision']})

    def test_no_local_catalog_and_no_target_directory_are_valid_for_manifest(self):
        catalog=self.catalog();cart=self.select(catalog,['M013049982SE.cub'])
        self.assertEqual(cart['file_count'],2);self.assertEqual(cart['unknown_size_count'],2)
        manifest=self.create();self.assertIsNone(manifest['target_directory'])
        self.assertEqual(manifest['local_status'],'not_checked');self.assertEqual(manifest['execution_status'],'not_started')
        self.assertEqual(self.service.catalog.list(self.task['id']),[])
        self.assertEqual({v['role'] for v in manifest['files']},{'raw','label'})

    def test_multiple_products_deduplicate_files_but_keep_all_source_provenance(self):
        a=self.catalog(0);b=self.catalog(1)
        self.select(a,['M013049982SC.cub'],False);cart=self.select(b,['M013049982SC.cub'],False)
        self.assertEqual(cart['file_count'],1);self.assertEqual(len(cart['files'][0]['origins']),2)
        self.select(a,[],False);self.assertEqual(self.client.cart(self.task['id'],self.search['id'])['file_count'],1)

    def test_manifest_is_immutable_and_can_be_read_and_exported_offline(self):
        catalog=self.catalog();self.select(catalog,['M013049982SE_browse.png'])
        target=str(Path(self.tmp.name)/'not-created'/'moon')
        manifest=self.create(target);self.assertFalse(Path(target).exists())
        self.select(catalog,[],False)
        with patch.object(planning,'request',side_effect=AssertionError('离线导出不能联网')):
            restored=planning.DownloadPlanning(self.service.searches).get(self.task['id'],self.search['id'],manifest['id'])
            csv=self.client.export_csv(self.task['id'],self.search['id'],manifest['id'])
        self.assertEqual(restored,manifest);self.assertIn('M013049982SE_browse.png',csv)
        self.assertEqual(len(self.client.history(self.task['id'],self.search['id'])),1)

    def test_stale_selection_and_manifest_revision_cannot_overwrite_new_choices(self):
        catalog=self.catalog();self.select(catalog,['M013049982SE.cub'])
        with self.assertRaises(ConflictError):self.client.select(self.task['id'],self.search['id'],{'catalog_id':catalog['id'],'file_ids':[],'include_labels':False,'expected_revision':0})
        with self.assertRaises(ConflictError):self.client.create(self.task['id'],self.search['id'],{'target_directory':'','expected_revision':0})
        self.assertEqual(self.client.cart(self.task['id'],self.search['id'])['file_count'],2)

    def test_invalid_file_ids_target_and_cross_task_access_are_rejected(self):
        catalog=self.catalog();self.select(catalog,['M013049982SE.cub'])
        with self.assertRaises(ValidationError):self.client.select(self.task['id'],self.search['id'],{'catalog_id':catalog['id'],'file_ids':['forged-url'],'include_labels':False,'expected_revision':1})
        for target in ('relative/path','/tmp/../other','/tmp/new\nline','/','/.','//data','/'+'影'*1400):
            with self.assertRaises(ValidationError):self.create(target)
        other=self.service.store.create_task({'name':'other'})
        with self.assertRaises(KeyError):self.client.cart(other['id'],self.search['id'])
        with self.assertRaises(KeyError):self.client.get(other['id'],self.search['id'],self.create()['id'])

    def test_head_results_are_historical_not_local_existence_or_content_verification(self):
        catalog=self.catalog();self.select(catalog,['M013049982SE.cub'])
        with patch.object(planning,'check_file',return_value={'checked_at':'fixture-time','bytes':500,'remote_status':'reachable_not_verified'}):
            cart=self.client.check(self.task['id'],self.search['id'])
        self.assertEqual(cart['known_bytes'],1000);self.assertEqual(cart['checked_this_time'],2)
        self.assertEqual(cart['local_status'],'not_checked')
        self.assertTrue(all(v['quality_status']=='not_evaluated' for v in cart['files']))

    def test_check_does_not_clobber_concurrent_file_selection(self):
        catalog=self.catalog();self.select(catalog,['M013049982SE.cub'],False)
        def checking(file):
            self.select(catalog,[],False)
            return {'bytes':500,'remote_status':'reachable_not_verified'}
        with patch.object(planning,'check_file',side_effect=checking),self.assertRaises(ConflictError):self.client.check(self.task['id'],self.search['id'])
        self.assertEqual(self.client.cart(self.task['id'],self.search['id'])['file_count'],0)

    def test_remote_check_limit_can_progress_to_previously_unchecked_files(self):
        catalog=self.catalog();self.select(catalog,[v['filename'] for v in catalog['files']],False)
        with patch.object(planning,'check_file',return_value={'checked_at':'time','bytes':1,'remote_status':'reachable_not_verified'}):
            a=self.client.check(self.task['id'],self.search['id']);b=self.client.check(self.task['id'],self.search['id'])
        self.assertEqual(a['checked_this_time'],20);self.assertEqual(a['unknown_size_count'],8)
        self.assertEqual(b['unknown_size_count'],0)


class ManifestApiTests(unittest.TestCase):
    def test_authenticated_file_discovery_cart_create_and_exports(self):
        with tempfile.TemporaryDirectory() as scratch:
            service=WorkbenchService(scratch);task=service.store.create_task({'name':'manifest api'})
            with patch.object(online_search,'fetch',return_value=(copy.deepcopy(RESPONSE),'sha')):record=service.searches.search(task['id'],{'text':'M013049982','use_region':False})
            server=LocalServer(service);server.start();base=f'/api/tasks/{task["id"]}/searches/{record["id"]}'
            def call(suffix,method='GET',body=None):
                request=urllib.request.Request(server.origin+base+suffix,method=method,data=None if body is None else json.dumps(body).encode(),headers={'Authorization':'Bearer '+server.token,'Content-Type':'application/json'})
                with urllib.request.urlopen(request) as response:return response.read()
            try:
                document={'source_url':PRODUCT['source_url'],'page_sha256':'sha','discovered_at':'time','files':planning.parse_files(HTML,PRODUCT['source_url'],PRODUCT)}
                with patch.object(planning,'discover',return_value=document):catalog=json.loads(call('/files','POST',{'product_id':record['items'][0]['id']}))
                file=next(v for v in catalog['files'] if v['filename']=='M013049982SE.cub')
                cart=json.loads(call('/download-cart','PUT',{'catalog_id':catalog['id'],'file_ids':[file['id']],'include_labels':True,'expected_revision':0}))
                manifest=json.loads(call('/manifests','POST',{'target_directory':'','expected_revision':cart['revision']}))
                self.assertEqual(json.loads(call('/manifest?id='+manifest['id']))['file_count'],2)
                self.assertIn(b'M013049982SE.cub',call('/manifest.csv?id='+manifest['id']))
                with self.assertRaises(urllib.error.HTTPError) as error:call('/files','POST',{'url':'https://evil.test'})
                self.assertEqual(error.exception.code,400);error.exception.close()
            finally:server.shutdown();server.server_close()


if __name__=='__main__':unittest.main()
