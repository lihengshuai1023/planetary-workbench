"""在临时目录检查程序文件和离线文档，不构建运行环境。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
import unittest

from planetary_workbench import __version__
from scripts.build_release import ROOT, application, check_doc_links, documentation


class ReleaseDocsTests(unittest.TestCase):
    def test_both_editions_include_camera_sources(self):
        # 两种版本共用 application，不能只测源码目录中的相机组件。
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            application(folder)
            for name in ("native_camera.cpp", "height_camera.cpp"):
                rel = Path("planetary_workbench") / name
                self.assertEqual((folder / rel).read_bytes(), (ROOT / rel).read_bytes())

    def test_version_matches_project(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        self.assertEqual(project["version"], __version__)

    def test_offline_references(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            documentation(folder)
            if ".dev" in __version__:
                intro = (folder / "开始使用.md").read_text()
                self.assertIn("开发版", intro)
                self.assertNotIn(f"/releases/download/v{__version__}", intro)
            docs = folder / "docs"
            for name in ("PRODUCTION_CHECK.md", "DATA_FORMATS.md", "custom-image-sha256.json"):
                self.assertTrue((docs / name).is_file())
            self.assertEqual((docs / "custom-image-sha256.json").read_bytes(),
                             (ROOT / "docs/custom-image-sha256.json").read_bytes())
            self.assertIn("tests/lunar_pixels.py", (docs / "LUNAR_PRODUCTION.md").read_text())
            for name in ("OBSERVATION_ANALYSIS.md", "WORKBENCH_UI.md"):
                self.assertIn("LUNAR_PRODUCTION.md#绑定参考地形", (docs / name).read_text())
            self.assertIn("### 绑定参考地形", (docs / "LUNAR_PRODUCTION.md").read_text())
            with (docs / "CONTROL_NETWORK.md").open("a") as stream:
                stream.write("\n[缺失的示例](missing.json#record)\n")
            with self.assertRaisesRegex(ValueError, "missing.json"):
                check_doc_links(folder)
