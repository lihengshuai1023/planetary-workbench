"""Small metadata fixtures. No archive or camera processing."""
import unittest
from unittest.mock import patch

from planetary_workbench import control_graph, production_pairs
from planetary_workbench.domain import ValidationError
from planetary_workbench.selection_alternatives import with_backups


def proposal():
    def item(k,role="主覆盖"):
        return dict(scene=k,roles=[role],local=dict(available=k!="E"),size=80)
    alt=dict(key="A+E",scenes=["A","E"],shared=["A"],replace_percent=70,remaining_loss=10)
    return dict(groups=[dict(key="A+B",scenes=["A","B"]),dict(key="C+D",scenes=["C","D"])],
                items=[item(k) for k in "ABCD"]+[item("F","桥接"),item("G","锚定")],
                reserve_items={"E":item("E","备用")},
                alternatives=[dict(key="A+B",alternatives=[alt])])


@patch.object(control_graph,"MAX_IMAGES",5)
@patch.object(production_pairs,"MAX_PAIRS",2)
class SelectionGrouping(unittest.TestCase):
    request=dict(primary="A+B",pair="A+E",below=76.5)

    def test_limits_belong_to_execution_group_not_all_primary_pairs(self):
        plan=proposal()
        saved=with_backups(plan,[self.request],80)
        self.assertEqual(len(saved["items"]),7)
        self.assertEqual((saved["downloads"],saved["bytes"]),(1,80))
        self.assertEqual(saved["backups"][0]["below"],76.5)
        self.assertEqual(saved["groups"],plan["groups"])
        self.assertEqual(len(plan["items"]),6)
        with self.assertRaisesRegex(ValidationError,"预算"):
            with_backups(plan,[self.request],79)

    def test_oversized_atomic_group_and_request_still_rejected(self):
        plan=proposal()
        plan["items"][2]["roles"].append("桥接")
        with self.assertRaisesRegex(ValidationError,"单组"):
            with_backups(plan,[self.request],None)
        with self.assertRaisesRegex(ValidationError,"每份方案"):
            with_backups(plan,[self.request]*3,None)
        plan=proposal()
        plan["alternatives"][0]["alternatives"].append(
            dict(plan["alternatives"][0]["alternatives"][0],key="B+E",scenes=["B","E"]))
        with self.assertRaisesRegex(ValidationError,"单组"):
            with_backups(plan,[self.request,dict(self.request,pair="B+E")],None)
