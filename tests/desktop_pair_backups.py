"""Short, offline WebKit test using a synthetic three-camera survey and a disposable task."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
from unittest.mock import patch
from desktop_archive import run_window
from test_pair_survey import REGION, NativeSamples, survey, geometry, WorkbenchService


def check(folder):
    case=NativeSamples()
    case.setUp()
    svc=WorkbenchService(folder/"app")
    tid=svc.store.create_task({"name":"三景备用对联动"})["id"]
    svc.store.update_task(tid,{"revision":1,"task":{"name":"三景备用对联动"},"region":REGION})
    task=svc.store.get_task(tid)
    svc.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
    initial=case.run_solution()
    group=initial["groups"][0]
    alt=initial["alternatives"][0]["alternatives"][0]
    prior=dict(groups=[group],coverage=100.,version=3,options=dict(mode="stereo"),
               backups=[dict(primary=group["key"],scenes=alt["scenes"],below=76.5)])
    from test_production import shadow
    derived=[]
    prior.update(pending=[],items=[])
    for image in case.images:
        scene=image["scene"]
        ids=[]
        path=shadow(folder/(scene+"-camera.cub"),product=scene+"E")
        svc.catalog.import_path(tid,str(path),imported_ids=ids)
        derived.append(dict(image_id=ids[0],product_id=scene+"E",group=0,sensor="shadowcam"))
        prior["items"].append(dict(scene=scene,local=dict(id="raw-"+scene,available=True)))
    source=dict(task=task,solution={"binding":{}},index="sample",images=case.images,goals=None,
                surface=dict(kind="height",height_m=0),grid=case.grid,provenance=dict(test=True))
    def inputs(service,task_id,body,*_):
        assert tid==task_id
        return dict(source,opts=geometry.options(body["settings"]))
    destination=folder/"sample.json"
    with (patch.object(survey,"_read_inputs",side_effect=inputs),
          patch.object(survey,"_sample",return_value=(case.cells,case.xyz,dict(support=case.n,min_m=0,max_m=0),case.records)),
          patch.object(survey,"_check"),patch.object(survey.pair_initial,"previous",return_value=None),
          patch.object(survey,"_file",return_value=destination),
          patch("planetary_workbench.selection_apply.saved",return_value=prior),
          patch.object(svc.production,"start",side_effect=AssertionError("不应启动生产")) as prod):
        result=run_window(svc,dict(task=tid,derived=derived,cameras=[dict(image_id=i["id"]) for i in case.images],
                         opts=initial["options"]),script_name="desktop_pair_backups.js",timeout=25)
        prod.assert_not_called()
        saved=json.loads(destination.read_text())
        assert saved["pairs"]==result["pairs"]
        assert len(saved["report"]["groups"])==1 and len(saved["report"]["backups"])==1
        print("三景合成射线回归",result)


if __name__=="__main__":
    with TemporaryDirectory(prefix="lunar-standby-") as root,patch.dict(os.environ,HOME=root,WORKBENCH_RENDERER="software",ISISDATA=""):
        check(Path(root))
