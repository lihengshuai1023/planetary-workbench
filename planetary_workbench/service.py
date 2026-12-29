"""应用服务边界。月球后台作业与参考依赖图独立。"""

import importlib.util
import json

from . import __version__
from .auditstate import atomic_json
from .domain import GOALS, ValidationError
from .store import TaskStore
from .catalog import Catalog
from .basemap import BasemapManager
from .callisto import Callisto
from .workflow import plan
from .jobs import JobManager
from .dependencies import DependencyManager
from .lunar_tiles import LunarTiles
from .online_search import OnlineSearch
from .download_manifest import DownloadPlanning
from .transfers import TransferManager
from .local_files import LocalFiles
from .lola_download import LolaDownloads
from .laser import Laser
from .production import Production
from .production_registration import register_started
from .compute_queue import ComputeQueue
from .result_view import ResultView
from .data_inventory import DataInventory
from .data_cleanup import DataCleanup
from .auxiliary import Auxiliary
from .stereo_pairs import PairReview
from .effective_coverage import EffectiveAnalysis
from .smart_selection import SmartSelection
from .command_jobs import CommandJobs
from .control_network import ControlNetworks
from .joint_adjustment import JointAdjustment
from .task_delete import TaskDelete
from .data_kernel_trash import KernelTrash


ADVANCED_PANELS = frozenset({"prod-tune", "cn-ground-more", "cn-initial-options"})


class WorkbenchService:
    def __init__(self, data_dir, tool_bins=()):
        self.store = TaskStore(data_dir)
        self.callisto = Callisto(self.store.data_dir)
        self.tool_bins = tuple(tool_bins)
        self.searches=OnlineSearch(self.store)
        self.catalog = Catalog(self.store,self.searches)
        self.jobs = JobManager(self.store,self.catalog)
        self.basemaps = BasemapManager(self.store.data_dir/"cache"/"basemaps")
        self.dependencies = DependencyManager(self.store.data_dir,self.tool_bins)
        self.tiles=LunarTiles(self.store.data_dir/"cache"/"lunar-tiles")
        self.downloads=DownloadPlanning(self.searches)
        self.transfers=TransferManager(self.downloads)
        self.local_files=LocalFiles(self.downloads, self.catalog)
        self.production=Production(self.catalog, self.dependencies,
                                   on_started=lambda run, state: register_started(self, run, state))
        self.results=ResultView(self.production)
        self.inventory = DataInventory(self.store, self.dependencies)
        self.cleanup = DataCleanup(self.inventory)
        self.auxiliary = Auxiliary(self)
        self.pairs = PairReview(self)
        self.effective = EffectiveAnalysis(self)
        self.smart = SmartSelection(self)
        self.commands = CommandJobs(self)
        self.control = ControlNetworks(self)
        self.adjustments = JointAdjustment(self)
        self.lola = LolaDownloads(self)
        self.laser = Laser(self)
        self.compute = ComputeQueue(self)
        self.task_delete = TaskDelete(self)
        self.kernel_trash = KernelTrash(self)

    _nav_options = frozenset(("professional", "control-panel", "compute-panel", "commands-panel", "data-center"))

    def navigation_preferences(self):
        try:
            saved = json.loads((self.store.data_dir / "navigation.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return []
        return sorted(key for key in self._nav_options if key in saved) if isinstance(saved, list) else []

    def save_navigation_preferences(self, options):
        if not isinstance(options, list) or any(
            not isinstance(key, str) or key not in self._nav_options for key in options
        ):
            raise ValidationError("请仅提交导航模式和固定模块")
        keys = sorted(set(options))
        atomic_json(self.store.data_dir / "navigation.json", keys)
        return keys

    def panel_preferences(self):
        try:
            saved = json.loads((self.store.data_dir / "advanced-panels.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return []
        if not isinstance(saved, list):
            return []
        return sorted(key for key in ADVANCED_PANELS if key in saved)

    def save_panel_preferences(self, expanded):
        if not isinstance(expanded, list) or any(
            not isinstance(key, str) or key not in ADVANCED_PANELS for key in expanded
        ):
            raise ValidationError("请仅提交高级设置面板的展开状态")
        keys = sorted(set(expanded))
        atomic_json(self.store.data_dir / "advanced-panels.json", keys)
        return keys

    def capabilities(self):
        return {"version": __version__, "goals": GOALS,
                "features": {"persistent_tasks": True, "environment_probe": True,
                             "basic_setup": True, "crater_extensions": True, "lola_dem":True,"lola_points":True,
                             "callisto_catalog": True,
                             "moon_rectangle": True, "basemap":any(item["available"] for item in self.basemaps.catalog()), "execution": True,
                             "compute_queue":True, "lunar_production": True, "full_workflow_execution": False,
                             "pds4_labels":True, "polar_polygons":True, "continuous_longitudes":True,
                             "stereo_pairs":True, "effective_coverage":True,"smart_selection":True, "terrain_visibility":True, "production_checkpoints":True,
                             "command_library":True, "command_presets":True,
                             "control_network":True,
                             "local_inventory": True, "scene_auxiliary": True, "cleanup_preview": True,
                             "polygon_editing": True, "local_catalog": True,"online_lunar_search":True,"search_outline_relations":True,"download_manifest":True,
                             "archive_downloads":True, "local_file_matching":True, "polar_coverage":importlib.util.find_spec('shapely') is not None,
                             "batch_file_selection":True, "shadowcam_camera_sampling":True,
                             "task_history":True,"workflow_planning":True,"input_file_audit":True,
                             "file_availability":True,"product_metadata_details":True,"audit_resume":True,"basemap_prepare":True,
                             "pds3_isis_labels":True,"shapefile_regions":all(importlib.util.find_spec(name) for name in ('shapefile','pyproj')),
                             'complex_regions':importlib.util.find_spec('shapely') is not None}}

    def environment(self):
        return self.dependencies.report()

    def configuration(self):
        from .basic_setup import current_setup
        report = self.environment()
        if "fingerprint" in report:
            report["setup"] = current_setup(report)
            if getattr(self, "setup_started", False):
                report["setup"]["auto_started"] = True
                self.setup_started = False
            if getattr(self, "setup_error", None):
                report["setup"]["startup_issue"] = self.setup_error
                report["setup"]["summary"] = self.setup_error
                self.setup_error = None
        return report

    def workflow(self, task_id, target=None):
        from .raster_metadata import reference_status
        task=self.store.get_task(task_id);product=None
        if task.get('reference_dem'):
            try:product=self.catalog.detail(task_id,task['reference_dem']['product_id'])
            except KeyError:pass
        return plan(task,self.catalog.references(task_id),self.environment(),target,reference_status(task,product))
