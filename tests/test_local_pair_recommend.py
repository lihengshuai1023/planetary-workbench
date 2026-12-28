"""Local selection and joint preview use the same scene masks and candidate indices."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import pair_coverage as coverage
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.stereo_pairs import PairReview


def pair(a, b, score=85, angle=17):
    def scene(name):
        return dict(id="file-" + name, scene=name, sensor="ShadowCam")
    return dict(left=scene(a), right=scene(b), angle=angle, ratio=1.1, score=score)


class Recommendation(unittest.TestCase):
    def setUp(self):
        # Four independent cells. AB can be verified. BC only adds the two right cells.
        self.task = {"revision": 3}
        self.review = PairReview(SimpleNamespace(searches=None,
                                                 store=SimpleNamespace(get_task=lambda _: self.task)))
        self.result = dict(source="local", region={}, effective_key="grid", revision=3,
                           items=[pair("B", "C", 95), pair("A", "B"), pair("A", "C"), pair("B", "D", 99)])
        self.outlines = dict(A=3, B=15, C=15, D=15)
        self.review.last_preview = ("task", "token", self.result, self.outlines)
        self.grid = SimpleNamespace(key="grid", inside=15, percent=lambda bits: 25 * bits.bit_count())
        self.records = {k: dict(mask=v, texture=v) for k, v in dict(A=3, B=15, D=0).items()}
        self.enterContext(patch.object(coverage.ec, "active_grid", return_value=self.grid))
        self.enterContext(patch.object(coverage.ec, "read", return_value=self.records))

    def choose(self, **changes):
        body = dict(token="token", mask="texture", indices=[0, 1, 2, 3], recommend=True)
        return self.review.coverage("task", body | changes)

    def test_verified_first_then_only_uncovered_pending(self):
        result = self.choose()
        self.assertEqual(result["indices"], [1, 0])
        self.assertIn("50.00%，另有 50.00% 待核验", result["message"])
        self.assertEqual(self.choose(indices=[2, 1])["indices"], [1])
        self.records.clear()
        result = self.choose()
        self.assertEqual(result["indices"], [3])
        self.assertIn(" 0.00%，另有 100.00% 待核验", result["message"])

    def test_invalid_geometry_and_stale_previews_are_rejected(self):
        self.result["items"][0]["angle"] = 0
        for indices in ([0], [3], [1, 1], [True], [200], []):
            with self.assertRaises(ValidationError):
                self.choose(indices=indices)
        self.result["source"] = "online"
        with self.assertRaises(ValidationError):
            self.choose()
        self.result["source"] = "local"
        self.grid.key = "different"
        with self.assertRaises(ConflictError):
            self.choose()
        self.grid.key = "grid"
        with patch.object(coverage.ec, "read", side_effect=lambda *a, **kw: self.task.update(revision=4) or {}):
            with self.assertRaises(ConflictError):
                self.choose()

    def test_weak_geometry_only_supplements_comparable_evidence(self):
        self.records.clear()
        for values in [dict(angle=1), dict(angle=None), dict(ratio=6)]:
            with self.subTest(values=values):
                self.result["items"][0] = pair("B", "C", 99) | values
                rec = self.choose(indices=[0, 1])
                self.assertEqual(rec["indices"], [1, 0])
                self.assertIn("1 对交会角或分辨率比", rec["message"])
                self.assertEqual(self.choose(indices=[0, 3])["indices"], [3])

    def test_shared_image_and_cap(self):
        self.records.clear()
        self.result["items"] = [pair("A", str(i)) for i in range(64)]
        self.grid.inside = self.outlines["A"] = (1 << 64) - 1
        self.grid.percent = lambda bits: 100 * bits.bit_count() / 64
        self.outlines.update({str(i): 1 << i for i in range(64)})
        result = self.choose(indices=list(reversed(range(64))))
        self.assertEqual(result["indices"], list(range(63)))
        self.assertIn("64 景上限", result["message"])
