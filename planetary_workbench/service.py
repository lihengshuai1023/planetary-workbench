"""应用服务边界。月球后台作业与参考依赖图独立。"""

from . import __version__
from .domain import GOALS
from .store import TaskStore
from .catalog import Catalog
from .basemap import BasemapManager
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
import importlib.util


class WorkbenchService:
    def __init__(self, data_dir, tool_bins=()):
        self.store = TaskStore(data_dir)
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
        self.production=Production(self.catalog,self.dependencies)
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

    def capabilities(self):
        return {"version": __version__, "goals": GOALS,
                "features": {"persistent_tasks": True, "environment_probe": True,
                             "basic_setup": True, "crater_extensions": True, "lola_dem":True,"lola_points":True,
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
        from .basic_setup import describe
        report = self.environment()
        if "fingerprint" in report:
            report["setup"] = describe(report)
            if getattr(self, "setup_started", False):
                report["setup"]["auto_started"] = True
                self.setup_started = False
            if getattr(self, "setup_error", None):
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
