"""Local preflight is advisory. Only a separate, versioned survey can drive production."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import pair_initial as initial, pair_survey, pair_geometry, production_inputs
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError, ConflictError
from planetary_workbench.service import WorkbenchService
from test_production import shadow
from test_production_rasters import REGION


class Preflight(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root=Path(root.name)
        self.app=WorkbenchService(self.root/"app")
        self.addCleanup(self.app.downloads.close)
        self.tid=self.app.store.create_task(dict(name="原始相机预检"))["id"]
        self.task=self.app.store.update_task(self.tid,dict(revision=1,task=dict(name="原始相机预检"),region=REGION))
        self.files=[]
        self.ids=[]
        for k in range(2):
            name=f"M01314280{k+1}SE"
            file=shadow(self.root/(name+".cub"),product=name,raw=False)
            original=file.read_bytes()
            label=original[:4096].rstrip().removesuffix(b"End")
            label+=b"".join(f"Object=Table\nName={t}\nEnd_Object\n".encode()
                           for t in ("InstrumentPosition","InstrumentPointing","SunPosition","BodyRotation"))
            file.write_bytes((label+b"End\n").ljust(4096,b" ")+original[4096:])
            self.app.catalog.import_path(self.tid,str(file))
            self.files.append(file)
            self.ids.append(next(q["id"] for q in self.app.catalog.references(self.tid) if q["path"]==str(file)))
        self.body=dict(ids=self.ids,revision=self.task["revision"])
        self.surface=dict(kind="radius_cube",attrs=[1,2,3,4,5],path="shape")
        self.options=pair_geometry.options(dict(step=8))

    def test_local_inspection_and_rejection(self):
        for ids in ([],self.ids[:1],self.ids*2,[1,2],["z",""],["1"]*65):
            with self.subTest(ids=ids),self.assertRaises(ValidationError):
                initial.inspect(self.app,self.tid,dict(self.body,ids=ids))
        with self.assertRaises(ConflictError):
            initial.inspect(self.app,self.tid,dict(self.body,revision=1))
        with self.assertRaises(ValidationError):
            initial.inspect(self.app,self.tid,dict(self.body,path="other.cub"))
        self.app.catalog.select(self.tid,[])
        with self.assertRaises(ValidationError):
            initial.inspect(self.app,self.tid,dict(revision=2))
        self.app.catalog.select(self.tid,self.ids)
        status=initial.inspect(self.app,self.tid,dict(revision=2))
        self.assertTrue(status["confirm"],status)
        self.assertEqual(len(status["cameras"]),2,status)
        self.files[1].unlink()
        status=initial.inspect(self.app,self.tid,dict(self.body,ids=self.ids+["absent"]))
        self.assertEqual(len(status["issues"]),2,status)
        with self.assertRaises(ValidationError):
            pair_survey._read_inputs(self.app,self.tid,dict(self.body,initial=True,binding={}))

    def test_file_reuse_and_confirmation(self):
        cache={}
        def read(flag):
            return initial.images(self.app,self.task,self.ids,flag,"height",{},lambda **info:None,cache)
        with self.assertRaisesRegex(ValidationError,"定标"):
            read(False)
        with self.assertRaises(ValidationError):
            read(1)
        with patch.object(initial,"digest",wraps=initial.digest) as sha:
            a,sol=read(True)
            self.assertIsNone(sol["binding"])
            self.assertEqual(read(True)[0],a)
            self.assertEqual(sha.call_count,2)
            self.files[0].write_bytes(self.files[0].read_bytes()[:-1]+b"1")
            with self.assertRaises(ValidationError):
                production_inputs.check_source(a[0])
            with self.assertRaises((ValidationError,ConflictError)):
                read(True)

    def record(self,**kwargs):
        data=initial._records(self.app,self.task,self.ids,True)
        source=dict(initial=True,task=self.tid,revision=2,area="area",surface=fingerprint(self.surface),
                    sources=[[im["id"],"input"+im["id"],im["attrs"]] for im in data])
        row=dict(left=self.ids[0],right=self.ids[1],expected=21.,scenes=["A","B"])
        return dict(schema=1,provenance=source,report=dict(details=[row],options=self.options,target_version=None,
                    coverage=23.,surface=dict(label="local"),groups=[dict(key="A+B")])|kwargs)

    def test_history_not_production_and_corruption(self):
        def saved(ids):
            return self.app.smart.cameras.saved(self.tid,dict(self.body,ids=ids,initial=True))
        record=self.record()
        key=initial.save(self.app,self.tid,record)
        self.assertEqual(key,initial.save(self.app,self.tid,record))
        self.assertTrue(saved(self.ids)["items"][0]["current"])
        self.assertEqual(len(saved(self.ids)["items"]),1)
        self.assertFalse(saved(self.ids[::-1])["items"][0]["current"])
        self.assertEqual(saved(self.ids)["items"][0]["hash"],key)
        with self.app.store.connection() as db:
            db.execute("UPDATE camera_preflight SET record='{}' WHERE task_id=?",(self.tid,))
        self.assertEqual(len(saved(self.ids)["issues"]),1)
        self.assertFalse(saved(self.ids)["items"])
        with self.assertRaises(ConflictError):
            initial.save(self.app,self.tid,record)
        self.app.store.update_task(self.tid,dict(revision=2,task=dict(name="变更"),region=REGION))
        with self.assertRaises(ConflictError):
            initial.save(self.app,self.tid,self.record(coverage=10))
        self.assertFalse(self.app.production.list(self.tid)['items'])

    def test_previous_uses_same_native_sources_terrain_and_settings(self):
        key=initial.save(self.app,self.tid,self.record())
        other=initial.save(self.app,self.tid,self.record(options=dict(self.options,step=16)))
        with self.app.store.connection() as db:
            db.execute("UPDATE camera_preflight SET created_ms=created_ms+2000 WHERE digest=?",(other,))
        surface=dict(self.surface,sha256="verified")
        inputs=[dict(image_id=i,input_sha256="input"+i) for i in reversed(self.ids)]
        src=dict(solution=dict(updated=inputs),surface=surface,grid=SimpleNamespace(key="area"),
                 provenance=dict(surface=fingerprint(surface)),task=self.task)
        result=dict(candidates=[dict(left=self.ids[1],right=self.ids[0],expected=33,chosen=True)],options=self.options)
        prev=initial.previous(self.app,src,result)
        self.assertEqual(prev["hash"],key)
        self.assertEqual(prev["pairs"][0]["current"],33)
        self.assertTrue(prev["settings_equal"] and prev["terrain_equal"])
        surface["attrs"]=[1,2,3,4,6]
        src["provenance"]["surface"]=fingerprint(surface)
        self.assertFalse(initial.previous(self.app,src,result)["terrain_equal"])
        inputs[0]["input_sha256"]="different"
        self.assertIsNone(initial.previous(self.app,src,result))
        inputs[0]["input_sha256"]="input"+inputs[0]["image_id"]
        src["grid"].key="different"
        self.assertIsNone(initial.previous(self.app,src,result))
