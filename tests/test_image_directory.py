"""离线模拟 SER，目录数据只写临时目录。"""
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import footprint_labels, online_search as search
from planetary_workbench.domain import ValidationError
from planetary_workbench.search_window import Window
from planetary_workbench.store import TaskStore
from test_polar_repair import CAP, DAY, image
from test_search_batches import Portal
from test_search_window import quad


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=TaskStore(tmp.name)
        self.task=self.store.create_task({"name":"目录"})["id"]
        self.client=search.OnlineSearch(self.store)
        self.payload=dict(use_region=False,query_bounds=CAP,directory_mode="auto")
        self.enterContext(patch.object(search,"metadata_request",side_effect=AssertionError("禁止真实网络请求")))
        self.enterContext(patch.object(footprint_labels,"lookup",side_effect=AssertionError("禁止访问标签")))

    def run_query(self,rows,limit=5000,**changes):
        with patch.object(search,"fetch",side_effect=Portal(rows,limit=limit)):
            return self.client.search(self.task,self.payload | changes)

    def test_cross_task_reuse_spherical_prefilter_and_filters(self):
        rows=[image(1,1,-83),image(2,27,55),image(3,178,-82),
              image(5,47,-80)|dict(pgg_search=None),image(6,-20,-85)|
              quad((104.995128,-87.496954),(100.894012,-87.553049),
                   (-108.404145,-87.252163),(-112.138243,-87.201602))]
        rows[0]['resolution']=1.5
        page=self.run_query(rows,limit=2)
        self.assertGreater(page["batch_count"],1)
        self.assertLess(page["directory"][0]["checked"],len(rows))
        self.client.select(self.task,page["id"],dict(ids=[page["items"][0]["id"]],selected=True))
        task=self.store.create_task({"name":"第二任务"})["id"]
        new=search.OnlineSearch(self.store)
        with patch.object(search,"fetch",side_effect=AssertionError("不应再次获取目录")):
            repeat=new.search(task,self.payload)
            self.assertEqual(repeat["batch_count"],0)
            self.assertEqual(repeat["selected_count"],0)
            self.assertGreater(repeat["footprint_audit"]["reused"],0)
            for w,e,s,n in [(126,132,-89.01,-88.92),(177,-176,-86,-80),(-180,180,-90,-80),(0,40,45,67)]:
                bounds=dict(west=w,east=e,south=s,north=n)
                query=self.payload | dict(query_bounds=bounds)
                result=new.search(task,query)
                expected={r["identifier"] for r in rows if Window(bounds).intersects(r) is not False}
                self.assertEqual({v["product_id"] for v in result["items"]},expected)
            self.assertEqual(new.search(task,self.payload|DAY|dict(max_resolution=2))["total_loaded"],1)
            self.assertEqual(new.search(task,self.payload|dict(directory_mode="offline",text="00001SE"))["total_loaded"],1)

    def test_combined_shares_directory_and_keeps_nac_variants(self):
        rows=[image(1,0,-82)]
        self.run_query(rows)
        nac=Portal([image(2,12,-80,"LE"),image(2,12,-80,"LC"),image(2,11,-80,"RE")])
        with patch.object(search,"fetch",side_effect=nac):
            page=self.client.search(self.task,self.payload|dict(source="combined"))
        self.assertEqual(len(nac.queries),1)
        self.assertEqual(page["source_counts"],dict(shadowcam=1,lroc_nac=3))
        self.assertEqual(page["total_loaded"],3)
        self.assertEqual(self.client.search(self.task,self.payload|dict(source="lroc_nac"))["total_loaded"],2)

    def test_missing_intervals_offline_and_incremental(self):
        rows=[image(1,0,-82),image(3,3,-81)|dict(start_time="2024-04-06T02:00:00Z")]
        self.run_query(rows,**DAY)
        with self.assertRaisesRegex(ValidationError,"未覆盖"):
            self.client.search(self.task,self.payload|dict(directory_mode="offline"))
        portal=Portal(rows)
        with patch.object(search,"fetch",side_effect=portal):
            result=self.client.search(self.task,self.payload|dict(start_date="2024-04-05",end_date="2024-04-06"))
        self.assertEqual(result["total_loaded"],2)
        self.assertEqual(len(portal.queries),1)
        self.assertIn("rng,2024-04-06",next(iter(portal.queries[0].values())))
        self.assertEqual(self.client.directory(self.task)[0]["ranges"],[["2024-04-05","2024-04-06"]])
        update=Portal(rows[1:]+[image(4,8,-89)])
        with patch.object(search,"fetch",side_effect=update):
            state=self.client.directory(self.task,dict(source="shadowcam",action="update"))
        self.assertEqual(state[0]["count"],2)
        self.assertEqual(self.client.search(self.task,self.payload|DAY)["items"][0]["product_id"],image(4,8,-89)["identifier"])
        self.assertEqual(self.client.page(self.task,result["id"])["total_loaded"],2)

    def test_pause_resume_and_atomic_rebuild(self):
        rows=[image(i,3,-85) for i in range(1,8)]
        self.run_query(rows[:1])
        portal=Portal(rows,limit=2)
        def interrupted(url):
            if portal.queries:
                self.client.progress(self.task,self.client.progress(self.task)["request_id"])
            return portal(url)
        with patch.object(search,"fetch",side_effect=interrupted),self.assertRaisesRegex(ValidationError,"已停止"):
            self.client.directory(self.task,dict(source="shadowcam",action="rebuild"))
        state=self.client.directory(self.task)[0]
        self.assertGreaterEqual(state["pending"]["count"],2)
        self.assertEqual(state["count"],1)
        self.assertEqual(self.client.search(self.task,self.payload|dict(directory_mode="offline"))["total_loaded"],1)
        with patch.object(search,"fetch",side_effect=portal):
            info=self.client.directory(self.task,dict(source="shadowcam",action="resume"))[0]
        self.assertEqual(portal.queries.count(portal.queries[0]),1)
        self.assertIsNone(info["pending"])
        self.assertEqual(info["count"],len(rows))
        self.assertEqual(self.client.search(self.task,self.payload)["total_loaded"],len(rows))

    def test_incomplete_never_marks_range_complete(self):
        rows=[image(i,0,-85) for i in range(3)]
        with patch.object(search,"fetch",side_effect=Portal(rows,limit=1,unavailable=True)),self.assertRaises(ValidationError):
            self.client.search(self.task,self.payload)
        self.assertFalse(self.client.directory(self.task)[0]["ranges"])
        with self.assertRaisesRegex(ValidationError,"未覆盖"):
            self.client.search(self.task,self.payload|dict(directory_mode="offline"))
        self.assertEqual(self.run_query(rows)["total_loaded"],3)

    def test_official_outline_cache_is_rechecked_for_new_window(self):
        from test_footprint_audit import row,STRIP
        from planetary_workbench.search_spatial import raw_outline
        xml=dict(geometry=raw_outline(STRIP),version="6.0",url="https://example.invalid/outline.xml")
        with patch.object(footprint_labels,"lookup",return_value=xml) as lookup:
            first=self.run_query([row(1)])
            lookup.assert_called_once()
        self.assertEqual(first["total_loaded"],1)
        other=CAP|dict(west=20,east=50)
        page=self.client.search(self.task,self.payload|dict(query_bounds=other,directory_mode="offline"))
        self.assertEqual(page["total_loaded"],0)
        self.assertEqual(page["footprint_audit"]["outside"],1)
        self.assertEqual(page["footprint_audit"]["reused"],1)

    def test_full_catalog_fill_uses_only_missing_periods(self):
        rows=[image(1,0,-82),image(2,5,-83)|dict(start_time="2024-06-01T01:00:00Z")]
        self.run_query(rows,**DAY)
        portal=Portal(rows)
        with patch.object(search,"fetch",side_effect=portal):
            state=self.client.directory(self.task,dict(source="shadowcam",action="fill"))[0]
        self.assertEqual(len(portal.queries),2)
        self.assertEqual(state["ranges"],[["0001-01-01","9999-12-31"]])
        self.assertEqual(self.client.search(self.task,self.payload)["total_loaded"],2)
