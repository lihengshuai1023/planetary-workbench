"""Offer a coarse local radius surface only after an explicit Jigsaw preview."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from planetary_workbench import camera_native, joint_adjustment as joint, joint_model
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError


class JointLocalSurface(unittest.TestCase):
    def test_existing_options_unchanged_and_explicit_alternative_is_exclusive(self):
        self.assertEqual(joint_model.options({}, 2),joint_model.DEFAULTS)
        chosen={"surface_model":"lola128"}
        self.assertEqual(joint_model.options(chosen,2),dict(joint_model.DEFAULTS,**chosen))
        for other in ({"surface_index":0},{"surface_index":1},{"height":{}},
                      {"surface_model":"data.cub"},{"surface_model":None},{"surface_model":True}):
            with self.subTest(other=other),self.assertRaises(ValidationError):
                joint_model.options(chosen|other,2)

    def test_optional_hint_cannot_change_reviewed_plan_or_trigger_a_solve(self):
        j=joint.JointAdjustment(None)
        plan=dict(groups=[],excluded=[],tracks={},warnings=[],estimate_bytes=1,cameras=[{"shape":"Null"}],
                  options=joint_model.options({},2),surface={"kind":"ellipsoid"},runtime={"data":"data"})
        expected=fingerprint(plan)
        with patch.object(j,'plan',return_value=plan),patch.object(camera_native,'local_lola') as local:
            local.side_effect=ValidationError("未找到")
            view=j.preview("t","r",{})
            self.assertFalse(view["lola128_available"])
            self.assertEqual(view["reviewed"],expected)
            local.side_effect=None
            view=j.preview("t","r",{})
            self.assertTrue(view["lola128_available"])
            self.assertEqual(view["reviewed"],expected)
            self.assertEqual(view["surface"],{"kind":"ellipsoid"})
            local.reset_mock()
            plan["options"]["height"]={}
            self.assertFalse(j.preview("t","r",{})["lola128_available"])
            del plan["options"]["height"]
            plan["surface"]={"kind":"radius_cube"}
            self.assertFalse(j.preview("t","r",{})["lola128_available"])
            local.assert_not_called()

    def test_only_supported_local_radius_products_are_candidates(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaises(ValidationError):
                camera_native.local_lola(tmp)
            root=Path(tmp)
            folder=root/"base"/"dems"
            folder.mkdir(parents=True)
            p=folder/camera_native.LOLA128
            label="""Object = IsisCube
 Object = Core
 Group = Dimensions
 Samples = 46082
 Lines = 23042
 Bands = 1
 End_Group
 Group = Pixels
 Type = SignedWord
 Base = 1737400.0
 Multiplier = 0.5
 End_Group
 End_Object
 Group = Archive
 ProductId = LDEM_128
 InstrumentId = LOLA
 End_Group
 Group = Mapping
 ProjectionName = SimpleCylindrical
 TargetName = Moon
 EquatorialRadius = 1737400.0 <meters>
 PolarRadius = 1737400.0 <meters>
 LatitudeType = Planetocentric
 LongitudeDirection = PositiveEast
 End_Group
 End_Object
End
"""
            p.write_text(label)
            # Header alone is insufficient.
            with self.assertRaises(ValidationError):
                camera_native.local_lola(tmp)
            for old,new in [("",""),("Base = 1737400.0","Base = 0.0"),("LDEM_128","other"),
                            ("23042","2304"),("0.5","-0.5"),("LOLA","OTHER"),("SimpleCylindrical","Equirectangular")]:
                p.write_text(label.replace(old,new))
                desc=camera_native.surface("$base/dems/"+p.name,tmp)
                desc.update(size=2141164162)
                with patch.object(camera_native,"surface",return_value=desc):
                    if old:
                        with self.subTest(old=old),self.assertRaises(ValidationError):
                            camera_native.local_lola(tmp)
                    else:
                        self.assertEqual(camera_native.local_lola(tmp)["attrs"],attrs(p.stat()))
                        p.write_text(label+"\n")
                        with self.assertRaises(ValidationError):
                            camera_native.local_lola(tmp)

    def test_installed_known_cube_if_available(self):
        data=os.environ.get("PLANETARY_TEST_ISISDATA")
        if not data or not (Path(data)/"base"/"dems"/camera_native.LOLA128).is_file():
            self.skipTest("未提供本机 LDEM_128")
        info=camera_native.local_lola(data)
        self.assertEqual(info["kind"],"radius_cube")
        joint.verify_terrain(info)

