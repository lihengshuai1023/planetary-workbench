"""The desktop file chooser keeps application-issued names and no paths."""
import unittest

from planetary_workbench.desktop import export_name


class ExportNameTests(unittest.TestCase):
    def test_typed_exports(self):
        names = ["camera-review-deadb00f.csv", "lunar-camera-sampling.json", "LOLA-points.csv",
                 "lunar-seams.csv", "lunar-source-changes.csv", "lunar-profile.csv",
                 "download-manifest.json", "moon-region.zip", "online-search.csv"]
        names.extend(f"camera-7fbc1023-{kind}.csv" for kind in
                     ("ground", "measurements", "predictions", "rays", "residuals", "height"))
        for name in names:
            with self.subTest(name):
                self.assertEqual(export_name(name),name)

    def test_paths_unknown_types_and_incomplete_ids_still_use_default(self):
        for name in ("../LOLA-points.csv","/root/online-search.csv",None,"camera-review-2345017.csv",
                     "remeasure-neighborhood-01234567-other.csv","camera-remeasurement-fffffff.csv",
                     "camera-neighborhood-01234567/1.csv","../planar-template.csv","lunar-common.json.csv",
                     "camera-abaf8792-predictions.csv.exe","camera-review-abaf8792.csv\n","a.csv"):
            self.assertEqual(export_name(name),"task-catalog.csv")

    def test_analysis_templates_and_reports_keep_their_names_and_extensions(self):
        names = [
            "external-height.csv", "planar-measures.csv", "planar-check.csv", "planar-template.csv",
            "control-measures-template.csv",
            "lunar-height-paired.csv", "lunar-common.json", "lunar-comparisons.csv", "lunar-comparisons.json",
            "lunar-difference.json", "lunar-difference-regions.csv",
            "camera-remeasurement-9fe6a0d2.csv", "camera-neighborhood-9fe6a0d2.csv",
        ]
        names += [f"remeasure-neighborhood-9fe6a0d2-{method}.csv" for method in ("forward", "reverse", "same")]
        for name in names:
            with self.subTest(name):
                self.assertEqual(export_name(name), name)

