"""Linux 桌面宿主；WebKit 界面只通过本地接口访问应用服务。"""

import json
import re
import sys
import os
from pathlib import Path


# Only these publication links can leave the local Callisto workspace.
_CALLISTO_SOURCES = frozenset({
    "https://doi.org/10.6084/m9.figshare.25199435",
    "https://ntrs.nasa.gov/citations/20240015919",
    "https://fdp.astrogeology.usgs.gov/fdp/jupiter/",
    "https://www.hou.usra.edu/meetings/lpsc2026/pdf/1720.pdf",
    "https://meetingorganizer.copernicus.org/EPSC-DPS2025/EPSC-DPS2025-1093.html",
    "https://iopscience.iop.org/article/10.3847/PSJ/ad61dd",
    "https://doi.org/10.17189/4sq6-x165",
    "https://planetarydata.jpl.nasa.gov/img/data/go-j_jsa-ssi-2-redr-v1.0/go_0023/index/",
})


_EXPORT_NAMES = frozenset({
    "moon-region.json", "moon-region.zip", "online-search.csv", "task-catalog.csv",
    "download-manifest.json", "download-manifest.csv", "download-report.json",
    "shadowcam-sampling.json", "lunar-camera-sampling.json", "production-report.json",
    "stereo-pairs.json", "terrain-visibility.tif", "command-preset.json", "custom-command.json",
    "control-network.json", "control-network.csv", "control-measures-template.csv", "LOLA-points.csv", "lunar-profile.csv",
    "lunar-source-changes.csv", "lunar-seams.csv",
    "external-height.csv", "planar-measures.csv", "planar-check.csv", "planar-template.csv",
    "lunar-height-paired.csv", "lunar-common.json", "lunar-comparisons.csv", "lunar-comparisons.json",
    "lunar-difference.json", "lunar-difference-regions.csv",
})
_CAMERA_EXPORT = re.compile(
    r"(?:camera-contrast-[0-9a-f]{8}-[0-9a-f]{8}"
    r"|camera-(?:review|remeasurement|neighborhood)-[0-9a-f]{8}"
    r"|camera-[0-9a-f]{8}-(?:residuals|measurements|rays|height|predictions|ground)"
    r"|remeasure-neighborhood-[0-9a-f]{8}-(?:forward|reverse|same))\.csv"
)


def export_name(suggested):
    """Preserve the UI's product/version label without accepting arbitrary paths."""
    if isinstance(suggested, str) and (suggested in _EXPORT_NAMES or _CAMERA_EXPORT.fullmatch(suggested)):
        return suggested
    return "task-catalog.csv"


class DesktopUnavailable(RuntimeError):
    """无法创建本机窗口，可由发行版改用浏览器打开同一本地服务。"""


def run_desktop(server, smoke_test=False):
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("WebKit2", "4.1")
        from gi.repository import Gtk, GLib, WebKit2
    except (ImportError, ValueError, OSError) as exc:
        raise DesktopUnavailable("缺少 GTK 或 WebKitGTK 4.1。可使用 --browser 在本机浏览器中打开。") from exc
    if not Gtk.init_check()[0]:
        raise DesktopUnavailable("无法连接 Linux 桌面显示，请在图形会话启动；无显示环境可使用 --headless。")

    window = Gtk.Window(title="行星摄影测量工作台")
    # Headless Broadway can report -1 DPI. WebKit then computes a negative
    # devicePixelRatio and a zero-size map. Keep valid desktop scaling intact.
    if window.get_display().__gtype__.name == "GdkBroadwayDisplay" and window.get_screen().get_resolution() <= 0:
        Gtk.Settings.get_default().set_property("gtk-xft-dpi", 96 * 1024)
    window.set_default_size(1320, 900)
    window.set_size_request(850, 650)
    if smoke_test:
        window.set_focus_on_map(False)
    context = WebKit2.WebContext.new_ephemeral()
    view = WebKit2.WebView.new_with_context(context)
    view.get_settings().set_enable_developer_extras(False)
    # WebKitGTK 2.52 / Wayland 在加速绘图后退出会触发渲染子进程堆错误。
    # 仅对此组合默认使用软件绘图，其他版本沿用 WebKit 的选择。
    renderer = os.environ.get("WORKBENCH_RENDERER", "")
    affected = ((WebKit2.get_major_version(), WebKit2.get_minor_version()) == (2, 52)
                and window.get_display().__gtype__.name == "GdkWaylandDisplay")
    if renderer == "software" or (not renderer and affected):
        view.get_settings().set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.NEVER)
    window.add(view)
    result = {"code": 0, "started": False}
    completed_downloads=set()
    provided_region_path=os.environ.get('PLANETARY_TEST_REGION_FILE') if smoke_test else None
    provided_region_stamps={};provided_region_fixture=[]
    if provided_region_path:
        import base64
        import hashlib
        from .region_files import expand_region_files
        for filename in expand_region_files([provided_region_path]):
            p=Path(filename);provided_region_stamps[p]=(p.stat().st_mtime_ns,hashlib.sha256(p.read_bytes()).hexdigest())
            provided_region_fixture.append({'name':p.name,'data':base64.b64encode(p.read_bytes()).decode()})
    if smoke_test:
        if not os.environ.get('PLANETARY_TEST_TREK'):
            server.service.basemaps.save_preferences({'source':'2k','opacity':1.0,'show_grid':True})
        smoke_input=server.service.store.data_dir/"desktop-fixture.img"
        smoke_input.write_bytes(b'PDS_VERSION_ID = PDS3\nINSTRUMENT_ID = SHADOWCAM\nTARGET_NAME = MOON\nPRODUCT_ID = desktop-fixture\nOBJECT = IMAGE\nLINES = 2\nLINE_SAMPLES = 3\nEND_OBJECT = IMAGE\nEND\nsmall test fixture; not a scientific image')
        smoke_export=server.service.store.data_dir/"desktop-export.csv"
        smoke_region_json=server.service.store.data_dir/'desktop-region.json'
        smoke_region_zip=server.service.store.data_dir/'desktop-region.zip'
        smoke_online_csv=server.service.store.data_dir/'online-search.csv'
        smoke_manifest_json=server.service.store.data_dir/'download-manifest.json'
        smoke_manifest_csv=server.service.store.data_dir/'download-manifest.csv'
        smoke_sampling=server.service.store.data_dir/'shadowcam-sampling.json'
        if os.environ.get('PLANETARY_TEST_CAMERA_SAMPLING') and not os.environ.get('PLANETARY_TEST_CAMERA_MOON'):
            raise RuntimeError('相机采样验收需要明确启用月球公共样例')
        smoke_dem=None
        smoke_camera=None
        if os.environ.get('PLANETARY_TEST_CAMERA_MOON') and not os.environ.get('PLANETARY_TEST_CAMERA_EXAMPLE'):
            raise RuntimeError('月球相机验收必须明确提供独立公共样例')
        if os.environ.get('PLANETARY_TEST_CAMERA_EXAMPLE'):
            import shutil
            example=Path(os.environ['PLANETARY_TEST_CAMERA_EXAMPLE'])
            if not example.is_file() or example.stat().st_size>4*1024**2:raise RuntimeError('相机验收仅接受明确的小型独立公共示例')
            smoke_camera=server.service.store.data_dir/'desktop-camera-example.cub';shutil.copyfile(example,smoke_camera)
            if os.environ.get('PLANETARY_TEST_CAMERA_FAULT'):
                payload=smoke_camera.read_bytes();old=b'$mgs/kernels/spk/mgs_ab1.bsp';prefix=b'$kplo/kernels/spk/'
                replacement=prefix+b'z'*(len(old)-len(prefix)-4)+b'.bsp'
                if old not in payload[:65536] or len(replacement)!=len(old):raise RuntimeError('故障注入只支持已明确的独立 MGS 公共示例')
                smoke_camera.write_bytes(payload.replace(old,replacement,1))
        if os.environ.get('PLANETARY_TEST_DEM'):
            import subprocess
            from .dependencies import child_environment
            from .region_export import MOON_WKT
            prefix=server.service.environment()['selected_prefix']
            if not prefix:raise RuntimeError('DEM 桌面验收需要已接入含 GDAL 的处理环境')
            smoke_dem=server.service.store.data_dir/'desktop-dem-fixture.tif'
            fixture_script="from osgeo import gdal;import sys;gdal.UseExceptions();d=gdal.GetDriverByName('GTiff').Create(sys.argv[1],3,2,1,gdal.GDT_Float32);d.SetGeoTransform([10,.01,0,-80,0,-.01]);d.SetProjection(sys.argv[2]);d.GetRasterBand(1).SetNoDataValue(-9999);d=None"
            env=child_environment(prefix);env.update(HOME=str(server.service.store.data_dir),PYTHONDONTWRITEBYTECODE='1')
            subprocess.run([str(Path(prefix)/'bin/python'),'-B','-c',fixture_script,str(smoke_dem),MOON_WKT],cwd=server.service.store.data_dir,env=env,check=True,timeout=10)
        shape_fixture=None
        if server.service.capabilities()['features']['shapefile_regions']:
            import base64
            import io
            import shapefile
            streams={key:io.BytesIO() for key in ('shp','shx','dbf')}
            fixture_ring=[[340,-85],[350,-85],[345,-80],[340,-85]]
            fixture_wkt='GEOGCS["GCS_Moon_2000",DATUM["D_Moon_2000",SPHEROID["Moon_2000",1737400,0]],PRIMEM["Reference_Meridian",0],UNIT["Degree",0.0174532925199433]]'
            if os.environ.get('PLANETARY_TEST_PROJECTED'):
                from pyproj import CRS,Transformer
                from pyproj.crs import ProjectedCRS
                from pyproj.crs.coordinate_operation import PolarStereographicAConversion
                from pyproj.crs.coordinate_system import Cartesian2DCS
                base=CRS.from_wkt(fixture_wkt)
                projected=ProjectedCRS(name='Moon south test',geodetic_crs=base,cartesian_cs=Cartesian2DCS(),conversion=PolarStereographicAConversion(latitude_natural_origin=-90,longitude_natural_origin=0,scale_factor_natural_origin=1))
                transform=Transformer.from_crs(base,projected,always_xy=True)
                fixture_ring=[list(transform.transform(*point)) for point in [[-20,-85],[-19.99,-85],[-19.995,-84.99],[-20,-85]]]
                fixture_wkt=projected.to_wkt()
            with shapefile.Writer(**streams,shapeType=5) as writer:
                writer.field('NAME','C');writer.poly([fixture_ring]);writer.record('desktop region')
            components={f'area.{key}':stream.getvalue() for key,stream in streams.items()}
            components['area.prj']=fixture_wkt.encode()
            shape_fixture=[{'name':key,'data':base64.b64encode(value).decode()} for key,value in components.items()]

    closing = False
    checking_close = False

    def finish_close(*_):
        window.destroy()
        return False

    def begin_close():
        nonlocal closing
        if closing:
            return
        closing = True
        window.set_sensitive(False)

        def prepared(webview, pending, _data):
            try:
                webview.evaluate_javascript_finish(pending)
            except GLib.Error:
                pass  # 页面可能已经退出
            if not window.in_destruction() and Gtk.main_level():
                webview.try_close()

        # 用户已确认离开。先释放页面定时器与地图，再由 WebKit 发出 close。
        view.evaluate_javascript("window.prepareDesktopClose?.(); void 0", -1, None, None,
                                 None, prepared, None)
        GLib.timeout_add_seconds(3, finish_close)

    def close(_window, _event):
        nonlocal checking_close
        if closing or checking_close:
            return True
        checking_close = True
        # 与页面相同地保护尚未保存的配置。没有科学任务在窗口中执行。
        def checked(webview, pending, _data):
            nonlocal checking_close
            try:
                unsaved = webview.call_async_javascript_function_finish(pending).to_boolean()
            except GLib.Error:
                unsaved = True
            if unsaved:
                dialog = Gtk.MessageDialog(transient_for=window, modal=True,
                    message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.YES_NO,
                    text="有尚未保存的更改，确定退出吗？")
                answer = dialog.run()
                dialog.destroy()
                if answer != Gtk.ResponseType.YES:
                    checking_close = False
                    return
            begin_close()
        view.call_async_javascript_function(
            "await window.productionUI?.flushDraft(); return typeof hasDraft === 'function' && hasDraft();",
            -1, None, None, None, None, checked, None)
        return True

    def navigation(_view, decision, kind):
        from .online_search import safe_source_url
        if kind in (WebKit2.PolicyDecisionType.NAVIGATION_ACTION,WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION):
            action=decision.get_navigation_action();uri=action.get_request().get_uri()
            if not uri.startswith((server.origin + "/", "blob:"+server.origin+"/")):
                decision.ignore()
                if action.is_user_gesture() and (uri in _CALLISTO_SOURCES or safe_source_url(uri)
                        or uri == "https://github.com/lihengshuai1023/planetary-workbench/releases/latest"):
                    Gtk.show_uri_on_window(window,uri,0)
                return True
        return False

    view.connect("decide-policy", navigation)
    def region_file_chooser(_view,request):
        if not request.get_select_multiple() or list(request.get_mime_types() or ()) == ["application/json"]:
            return False
        from .region_files import expand_region_files
        chooser=Gtk.FileChooserDialog(title='选择月球区域（选择 SHP 会自动查找同名配套）',parent=window,action=Gtk.FileChooserAction.OPEN)
        chooser.add_buttons('取消',Gtk.ResponseType.CANCEL,'选择',Gtk.ResponseType.ACCEPT)
        chooser.set_select_multiple(request.get_select_multiple())
        supported=Gtk.FileFilter();supported.set_name('区域文件 / SHP 配套 / ZIP')
        for ext in ('shp','shx','dbf','prj','cpg','zip','json','geojson'):
            supported.add_pattern('*.'+ext);supported.add_pattern('*.'+ext.upper())
        chooser.add_filter(supported)
        try:
            if chooser.run()!=Gtk.ResponseType.ACCEPT:request.cancel();return True
            files=expand_region_files(chooser.get_filenames())
            request.select_files(files)
        except (OSError,ValidationError) as exc:
            request.cancel()
            error=Gtk.MessageDialog(transient_for=window,modal=True,message_type=Gtk.MessageType.ERROR,buttons=Gtk.ButtonsType.CLOSE,text='无法导入所选区域文件')
            error.format_secondary_text(str(exc));error.run();error.destroy()
        finally:chooser.destroy()
        return True
    from .domain import ValidationError
    view.connect('run-file-chooser',region_file_chooser)
    def choose_directory(_manager, message):
        target = message.get_js_value().to_string()
        file_titles = {
            'ca-path':'选择木卫四文件',
            'aux-file':'选择辅助文件', 'catalog-file':'选择影像或 PDS4 标签',
            'lx-path':'选择光斑表 CSV 或 PGDA 点云 XYZI', 'lx-nrb':'选择 NAIF 升交点轨号表 NRB',
            'lx-index':'选择 PDS 产品索引 rdrindex.tab',
            'dem-path':'选择月球参考 DEM（GeoTIFF）', 'pipeline-file':'选择流程影像或 PDS4 标签',
            'pwf-source':'导入标准流程、完整草稿或 ZIP 包', 'pwf-attachment':'选择要附带的源码或配置',
            'cmd-custom-program':'选择本机可执行文件或 Python 脚本',
            'cmd-custom-python':'选择 Python 解释器', 'cmd-custom-aux':'选择配套文件',
            'ext-yolo-python':'选择检测环境中的 Python 解释器', 'ext-matchcrater':'选择 MatchCrater 可执行文件',
        }
        if (closing or target not in ('rv-output', 'location-path', 'transfer-target', 'catalog-path', 'download-target', 'dem-directory',
                                      'ca-target', 'environment-prefix', 'environment-data', 'ext-directory', 'ext-yolo-dir',
                                      'aux-root', 'pipeline-path', 'pwf-directory', 'pwf-extract-dir',
                                      'cmd-custom-prefix', 'cmd-custom-directory', *file_titles)
                or not (view.get_uri() or '').startswith(server.origin+'/')):
            return
        single_file = target in file_titles
        title = file_titles.get(target,'选择本机目录')
        if target == 'catalog-file':
            target = 'catalog-path'
        elif target == 'pipeline-file':
            target = 'pipeline-path'
        chooser = Gtk.FileChooserDialog(title=title, parent=window,
                                        action=Gtk.FileChooserAction.OPEN if single_file else Gtk.FileChooserAction.SELECT_FOLDER)
        if target == 'dem-path':
            supported = Gtk.FileFilter()
            supported.set_name("GeoTIFF 高程栅格")
            supported.add_mime_type("image/tiff")
            for pattern in ("*.tif", "*.tiff", "*.TIF", "*.TIFF", "*.Tif", "*.Tiff"):
                supported.add_pattern(pattern)
            chooser.add_filter(supported)
        chooser.add_buttons('取消', Gtk.ResponseType.CANCEL, '选择文件' if single_file else '选择目录', Gtk.ResponseType.ACCEPT)
        try:
            if chooser.run() == Gtk.ResponseType.ACCEPT and (selected := chooser.get_filename()):
                # 单行输入框会静默去掉换行，可能误用同目录中的另一份文件。
                if "\n" in selected or "\r" in selected:
                    error = Gtk.MessageDialog(transient_for=chooser, modal=True,
                        message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE,
                        text="所选路径含换行，原输入未变")
                    error.format_secondary_text("请选择不含换行的路径，或先在文件管理器中重命名文件或目录。")
                    error.run()
                    error.destroy()
                    return
                path = json.dumps(selected)
                # 与手填路径一致，父表单也要收到变更，及时作废旧目录的空间预估和导出计划。
                event = ("new CustomEvent('input',{bubbles:true,detail:{singleFile:true}})"
                         if single_file and target == 'catalog-path' else "new Event('input',{bubbles:true})")
                view.evaluate_javascript(f"document.getElementById('{target}').value={path};"
                                         f"document.getElementById('{target}').dispatchEvent({event}); void 0",
                                         -1, None, None, None, None, None)
        finally:
            chooser.destroy()

    manager = view.get_user_content_manager()
    manager.connect('script-message-received::chooseDirectory', choose_directory)
    manager.register_script_message_handler('chooseDirectory')

    def open_results(_manager, message):
        if closing or smoke_test or not (view.get_uri() or '').startswith(server.origin+'/'):
            return
        try:
            requested=message.get_js_value().to_string()
            if requested.startswith('delivery/'):
                _,task_id,run_id,job_id=requested.split('/')
                record=server.service.results.delivery.request(task_id,run_id,'status',{})
                if record.get('status')!='succeeded' or record.get('id')!=job_id:
                    return
                folder=Path(record['path'])
            elif requested.startswith('commands/'):
                _,task_id,run_id=requested.split('/')
                folder=server.service.commands.results_directory(task_id,run_id)
            else:
                task_id,run_id=requested.split('/')
                record=server.service.production.detail(task_id,run_id)
                folder=Path(record['directory'])
            if folder.is_dir() and folder.resolve()==folder:
                Gtk.show_uri_on_window(window,folder.as_uri(),Gtk.get_current_event_time())
        except (ValueError,KeyError,OSError,GLib.Error) as exc:
            print('无法打开本次成果目录',exc,file=sys.stderr)
    manager.connect('script-message-received::openResults',open_results)
    manager.register_script_message_handler('openResults')
    def download_started(_context,download):
        def destination(_download,suggested):
            if smoke_test:
                target={'moon-region.json':smoke_region_json,'moon-region.zip':smoke_region_zip,'online-search.csv':smoke_online_csv,'download-manifest.json':smoke_manifest_json,'download-manifest.csv':smoke_manifest_csv,'shadowcam-sampling.json':smoke_sampling,'lunar-camera-sampling.json':smoke_sampling}.get(suggested,smoke_export)
                download.set_destination(target.as_uri())
                download.connect('finished',lambda *_:completed_downloads.add(target.name))
                return True
            chooser=Gtk.FileChooserDialog(title="保存导出文件",parent=window,action=Gtk.FileChooserAction.SAVE)
            chooser.add_buttons("取消",Gtk.ResponseType.CANCEL,"保存",Gtk.ResponseType.ACCEPT)
            chooser.set_current_name(export_name(suggested))
            chooser.set_do_overwrite_confirmation(True)
            answer=chooser.run()
            filename=chooser.get_filename()
            chooser.destroy()
            if suggested=="planar-measures.csv":
                # A "finished" signal is also sent after a failure. Only acknowledge
                # a completed file, and only to the viewer that requested this blob.
                uri=download.get_request().get_uri()
                failed=False
                def not_saved(*_):
                    nonlocal failed
                    failed=True
                def acknowledge(*_):
                    if closing or not (view.get_uri() or "").startswith(server.origin+"/"):
                        return
                    ok=not failed and bool(filename) and answer==Gtk.ResponseType.ACCEPT
                    view.evaluate_javascript(
                        f"window.resultView?.exported({json.dumps(uri)},{json.dumps(ok)});void 0",
                        -1, None, None, None, None, None)
                download.connect("failed",not_saved)
                download.connect("finished",acknowledge)
            if answer==Gtk.ResponseType.ACCEPT and filename:
                download.set_allow_overwrite(True)
                download.set_destination(Path(filename).as_uri())
            else:
                download.cancel()
            return True
        download.connect("decide-destination",destination)
    context.connect("download-started",download_started)
    view.connect("create", lambda *_: None)
    view.connect("close", lambda *_: GLib.idle_add(finish_close) if closing else None)
    window.connect("delete-event", close)
    window.connect("destroy", lambda *_: Gtk.main_quit())

    if smoke_test:
        # 真正加载 WebKit 和页面，通过界面创建、编辑、保存并读取检测结果。
        # 调用方必须提供临时 data_dir，避免把测试任务写入正常任务库。
        script = r"""
        (async () => {
          const until = async (check,attempts=100) => {
            for (let i=0;i<attempts;i++) {if(check()) return; await new Promise(r=>setTimeout(r,100));}
            const detail=document.querySelector('dialog[open] :is(#region-result,#catalog-result)')?.textContent;
            throw new Error('UI wait timeout · '+String(check).slice(0,180)+(detail?' · '+detail:''));
          };
          try {
            await until(()=>document.body.dataset.ready==='true');
            document.getElementById('new-task').click();
            document.getElementById('create-name').value='桌面验收任务';
            document.getElementById('create-form').requestSubmit(document.querySelector('#create-form button[type=submit]'));
            await until(()=>!document.getElementById('workspace').hidden);
            await until(()=>document.querySelector('#tasks button.selected'));
            const checkbox=document.getElementById('has-region');
            checkbox.checked=true; checkbox.dispatchEvent(new Event('change'));
            for (const [key,value] of Object.entries({west:10,east:20,south:-89,north:-80})) {
              const input=document.getElementById(key); input.value=value; input.dispatchEvent(new Event('input'));
            }
            document.getElementById('save').click();
            await until(()=>document.getElementById('status').textContent.startsWith('已保存任务'));
            const canonical=JSON.stringify(current.region);
            await until(()=>document.getElementById('map-note').dataset.state==='ready');
            if(document.getElementById('basemap-select').value==='trek')editor.imageLayer.setVisible(false);
            if(!(innerWidth>0&&innerHeight>0&&devicePixelRatio>0)){
              throw new Error('Invalid browser viewport: '+innerWidth+'×'+innerHeight+' @ '+devicePixelRatio);
            }
            const basemapPixels={};
            for(const projection of ['south','north','global']) {
              const rendered=new Promise(resolve=>editor.map.once('rendercomplete',resolve));
              const select=document.getElementById('map-view');select.value=projection;select.dispatchEvent(new Event('change'));
              if(document.getElementById('basemap-select').value!=='trek'){
                await until(()=>document.getElementById('map-note').dataset.state==='ready');
                editor.map.renderSync();
                await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
              }
              await Promise.race([rendered,new Promise((_,reject)=>setTimeout(()=>reject(new Error('Raster render timeout: '+projection)),20000))]);
              let best=0,bestQuadrants=[0,0,0,0];
              for(const canvas of document.querySelectorAll('#map canvas')){
                if(canvas.getClientRects().length===0)continue;
                const context=canvas.getContext('2d');if(!context||!canvas.width||!canvas.height)continue;
                const pixels=context.getImageData(0,0,canvas.width,canvas.height).data;
                let present=0,total=0;const quadrants=[0,0,0,0],counts=[0,0,0,0];
                for(let i=0;i<pixels.length;i+=4*97){const n=i/4,x=n%canvas.width,y=Math.floor(n/canvas.width),q=(x>=canvas.width/2?1:0)+(y>=canvas.height/2?2:0);counts[q]++;total++;if(pixels[i+3]>100&&(pixels[i]+pixels[i+1]+pixels[i+2])/3<220){present++;quadrants[q]++;}}
                if(present/total>best){best=present/total;bestQuadrants=quadrants.map((value,i)=>value/(counts[i]||1));}
              }
              basemapPixels[projection]=best;
              if(best<0.10)throw new Error('No actual basemap pixels rendered: '+projection+' '+best);
              if(bestQuadrants.some(value=>value<.10))throw new Error('Basemap missing a quadrant: '+projection+' '+JSON.stringify(bestQuadrants));
              if(document.getElementById('basemap-select').value==='trek'&&editor.tileLoaded===0)throw new Error('No high-resolution tiles loaded for '+projection);
            }
            if(JSON.stringify(current.region)!==canonical)throw new Error('View switch mutated canonical region');
            if(document.getElementById('basemap-select').value==='trek'){
              for(const pole of ['south','north']){
                const select=document.getElementById('map-view');select.value=pole;select.dispatchEvent(new Event('change'));
                document.getElementById('pole-detail').click();
                await until(()=>editor.tileLayerStats[pole+'_nac']>0);
              }
              document.getElementById('map-view').value='global';document.getElementById('map-view').dispatchEvent(new Event('change'));
            }
            document.getElementById('basemap-info').click();
            if(!document.getElementById('basemap-detail').textContent.includes('source_url'))throw new Error('Basemap provenance missing');
            document.querySelector('[data-close="basemap-dialog"]').click();
            document.getElementById('import-region').click();
            const transfer=new DataTransfer();
            transfer.items.add(new File([JSON.stringify({type:'Polygon',coordinates:[[[340,-85],[350,-85],[345,-80],[340,-85]]]})],'region.geojson',{type:'application/json'}));
            document.getElementById('region-file').files=transfer.files;
            document.getElementById('region-file').dispatchEvent(new Event('change'));
            document.getElementById('region-longitudes').value='360';
            document.getElementById('region-longitudes').dispatchEvent(new Event('change'));
            document.getElementById('confirm-moon').checked=true;
            document.getElementById('region-form').requestSubmit(document.querySelector('#region-form button[type=submit]'));
            await until(()=>!document.getElementById('region-dialog').open);
            if(__SHAPE_FIXTURE__){
              document.getElementById('import-region').click();
              const range=document.getElementById('region-longitudes');
              if(range.value!=='180'||document.getElementById('confirm-moon').checked||document.getElementById('region-file').files.length)
                throw new Error('Region import reused the previous file, longitude range or consent');
              const shapeTransfer=new DataTransfer();
              for(const item of __SHAPE_FIXTURE__){const bytes=Uint8Array.from(atob(item.data),char=>char.charCodeAt(0));shapeTransfer.items.add(new File([bytes],item.name));}
              document.getElementById('region-file').files=shapeTransfer.files;
              document.getElementById('region-file').dispatchEvent(new Event('change'));
              await until(()=>!document.getElementById('shapefile-options').hidden);
              // 本次地理坐标样例使用 340°–350° 东经，米制样例由 PRJ 决定。
              if(range.disabled!==__PROJECTED_MODE__)throw new Error('Shapefile coordinate controls do not match its CRS');
              if(!range.disabled){
                range.value='360';
                range.dispatchEvent(new Event('change'));
              }
              document.getElementById('confirm-moon').checked=true;
              document.getElementById('region-form').requestSubmit(document.querySelector('#region-form button[type=submit]'));
              await until(()=>!document.getElementById('region-dialog').open);
              if(regionDraft.import_provenance?.format!=='shapefile')throw new Error('SHP upload was not imported');
            }
            if(document.querySelectorAll('.vertex-row').length!==3)throw new Error('Polygon vertices missing');
            const input=document.querySelector('.vertex-row input');input.value=-19;input.dispatchEvent(new Event('change'));
            document.getElementById('undo').click();
            if(Math.abs(Number(document.querySelector('.vertex-row input').value)+20)>1e-7)throw new Error('Undo failed');
            document.getElementById('redo').click();
            if(Number(document.querySelector('.vertex-row input').value)!==-19)throw new Error('Redo failed');
            document.getElementById('goal').value='stereo_dem';document.getElementById('goal').dispatchEvent(new Event('input'));
            document.getElementById('save').click();
            await until(()=>document.getElementById('status').textContent.startsWith('已保存任务'));
            if(__PROJECTED_MODE__){if(current.region.source_coordinate_system.units!=='m'||!current.region.import_provenance?.conversion)throw new Error('Projected CRS lost');}
            else if(current.region.source_coordinate_system.longitude_range[0]!==0)throw new Error('Source CRS lost');
            if(__SHAPE_FIXTURE__&&!current.region.import_provenance?.geometry_edited)throw new Error('SHP edit provenance not persisted');
            if(__SHAPE_FIXTURE__){
              document.getElementById('region-source').click();
              if(!document.getElementById('region-source-detail').textContent.includes('geometry_sha256'))throw new Error('SHP provenance dialog missing');
              document.querySelector('[data-close="region-source-dialog"]').click();
            }
            for(const kind of (__COMPLEX_MODE__?[]:(__SHAPE_FIXTURE__?['json','shp']:['json']))){
              document.getElementById('export-region').click();
              document.getElementById('region-export-format').value=kind;
              document.getElementById('region-download').click();
              await until(()=>!document.getElementById('region-export-dialog').open);
            }
            window.workbenchView.show('input-panel');
            const catalogAction = id => {
              const button=document.getElementById(id);
              if(!button.getClientRects().length)document.querySelector('[aria-controls="catalog-more"]').click();
              if(!button.getClientRects().length||button.disabled)throw new Error('Catalog action unavailable: '+id);
              button.click();
            };
            const importFile = async path => {
              const previous=products.filter(p=>p.selected).map(p=>p.id);
              const total=catalogPage.total;
              catalogAction('catalog-import');
              const field=document.getElementById('catalog-path');
              field.value=path;
              field.dispatchEvent(new Event('input',{bubbles:true}));
              document.getElementById('catalog-form').requestSubmit(document.querySelector('#catalog-form button[type=submit]'));
              await until(()=>!document.getElementById('catalog-dialog').open&&catalogPage.total===total+1);
              if(!products.some(p=>p.path===path&&!p.selected)||catalogPage.selected!==previous.length||
                 !previous.every(id=>products.some(p=>p.id===id&&p.selected)))
                throw new Error('Expected a new unselected file and unchanged previous selection');
            };
            await importFile(__SMOKE_INPUT__);
            if(document.querySelectorAll('#products tr').length!==1)throw new Error('Catalog import failed');
            if(catalogPage.selected)throw new Error('New input was automatically selected');
            document.getElementById('catalog-select-all').click();
            await until(()=>!selectionPending&&catalogPage.selected===1);
            catalogAction('check-page');
            await until(()=>document.getElementById('status').textContent.startsWith('本页文件检查完成'));
            if(!document.getElementById('products').textContent.includes('检查时属性符合'))throw new Error('File availability state missing');
            document.querySelector('#products button').click();
            await until(()=>document.getElementById('product-dialog').open);
            if(!document.getElementById('product-detail').textContent.includes('attributes_match'))throw new Error('Metadata detail missing availability');
            document.querySelector('[data-close="product-dialog"]').click();
            document.querySelector('[data-read-label]').click();
            await until(()=>document.getElementById('product-dialog').open);
            const labelRecord=JSON.parse(document.getElementById('product-detail').textContent);
            if(labelRecord.metadata.label_metadata.fields.instrument!=='SHADOWCAM'||labelRecord.metadata.lines!==2)
              throw new Error('PDS label was not parsed through the UI');
            document.querySelector('[data-close="product-dialog"]').click();
            window.workbenchView.show('workflow-panel');
            await until(()=>document.querySelector('#workflow-nodes .wf-reference p strong'));
            window.workbenchView.show('input-panel');
            document.getElementById('history').click();
            await until(()=>document.getElementById('history-dialog').open);
            if(document.querySelectorAll('.history-row').length!==3)throw new Error('History snapshots missing');
            document.querySelector('[data-close="history-dialog"]').click();
            document.getElementById('environment').click();
            await until(()=>document.getElementById('environment-content').textContent.includes('检测时间'));
            if(__VERIFY_ENVIRONMENT__){
              document.querySelector('[data-env-action="configure"]').click();
              await until(()=>document.getElementById('status').textContent.startsWith('处理环境配置已保存'));
              document.querySelector('[data-env-action="verify"]').click();
              await until(()=>document.getElementById('status').textContent.startsWith('工具启动验证已完成'),600);
              if(document.querySelectorAll('#environment-content table tr').length!==6 ||
                 document.getElementById('environment-content').textContent.split('启动验证通过').length-1!==6)
                throw new Error('Native environment verification did not pass all six tools');
            }
            document.getElementById('close-environment').click();
            catalogAction('audit-open');
            await until(()=>document.getElementById('audit-dialog').open&&document.getElementById('runs').children.length);
            document.getElementById('start-audit').click();
            await until(()=>document.getElementById('runs').textContent.includes('文件属性审计完成'));
            document.querySelector('#runs button').click();
            await until(()=>document.getElementById('run-dialog').open);
            if(!document.getElementById('run-detail').textContent.includes('报告文件完整性：已验证'))throw new Error('Audit report integrity missing');
            document.querySelector('[data-close="run-dialog"]').click();
            // 仅测试：由 Python 宿主在临时数据库中准备“已中断”状态，验证恢复按钮。
            window.__workbenchSmoke={done:false,stage:'prepare_resume_fixture',taskId:current.id};
            await until(()=>window.__workbenchResumeReady===true);
            await loadRuns();
            const resumeButton=[...document.querySelectorAll('#runs button')].find(button=>button.textContent==='恢复为新运行');
            if(!resumeButton)throw new Error('Resume control missing');
            resumeButton.click();
            await until(()=>document.querySelector('#runs .history-row')?.textContent.includes('恢复运行')&&document.querySelector('#runs .history-row')?.textContent.includes('文件属性审计完成'));
            document.querySelector('[data-close="audit-dialog"]').click();
            catalogAction('catalog-export');
            if(__SMOKE_DEM__){
              await until(()=>document.getElementById('status').textContent.startsWith('已生成所选产品清单'));
              await importFile(__SMOKE_DEM__);
              document.querySelector('[data-inspect-raster]').click();
              await until(()=>document.getElementById('product-dialog').open);
              if(!JSON.parse(document.getElementById('product-detail').textContent).metadata.raster_metadata.candidate)throw new Error('Reference DEM header rejected');
              document.querySelector('[data-close="product-dialog"]').click();
              document.querySelector('[data-reference-dem]').click();
              await until(()=>document.getElementById('dem-dialog').open&&document.getElementById('dem-coverage').textContent.includes('超出参考 DEM'));
              if(!document.getElementById('dem-bind').disabled||current.reference_dem||referenceDemDraft)throw new Error('Out-of-area DEM must not be bound');
              document.getElementById('dem-close').click();
              document.getElementById('goal').value='dom';document.getElementById('goal').dispatchEvent(new Event('input'));
              document.getElementById('save').click();await until(()=>document.getElementById('status').textContent.startsWith('已保存任务'));
              window.workbenchView.show('workflow-panel');
              await until(()=>document.getElementById('workflow-nodes').textContent.includes('指定参考地形与高程约定检查'));
              if(document.getElementById('workflow-nodes').textContent.includes('立体处理'))throw new Error('External DEM DOM unexpectedly includes stereo generation');
              window.workbenchView.show('input-panel');
            }
            if(__SMOKE_CAMERA__){
              await until(()=>document.getElementById('status').textContent.startsWith('已生成所选产品清单')||document.getElementById('workflow-nodes').textContent.includes('指定参考地形与高程约定检查'));
              await importFile(__SMOKE_CAMERA__);
              document.querySelector('[data-camera-diagnostic]').click();
              await until(()=>document.getElementById('product-dialog').open,200);
              const diagnostic=JSON.parse(document.getElementById('product-detail').textContent).metadata.camera_diagnostic;
              if(!['failed','passed_single_point'].includes(diagnostic.status)||diagnostic.status==='failed'&&!diagnostic.error)throw new Error('Camera diagnostic result or failure detail missing');
              if(__CAMERA_MOON_MODE__ && (diagnostic.status!=='passed_single_point'||!diagnostic.moon_target_declared||diagnostic.label_fields?.instrument?.toUpperCase()!=='SHADOWCAM'))throw new Error('Real lunar ShadowCam camera diagnostic did not pass');
              if(__CAMERA_FAULT_MODE__){
                if(!diagnostic.missing_kernel?.supported)throw new Error('Explicit known-group missing kernel was not recognized');
                const repair=[...document.querySelectorAll('#product-summary button')].find(button=>button.textContent==='生成隔离辅助数据修复计划');
                if(!repair)throw new Error('Task dependency repair action missing');repair.click();
                await until(()=>document.getElementById('dependency-dialog').open);
                const plan=JSON.parse(document.getElementById('dependency-plan').textContent);
                if(!plan.repair?.relative_missing.startsWith('kplo/kernels/spk/')||plan.minimum_free_bytes!==64*1024**2)throw new Error('Repair plan is not scoped to exact missing file');
                // 故障注入样例只验收计划，不执行实际数据补充。
                document.querySelector('[data-close="dependency-dialog"]').click();
              }
              document.querySelector('[data-close="product-dialog"]').click();
              if(__CAMERA_SAMPLING__){
                document.querySelector('[data-camera-sampling]').click();
                await until(()=>document.getElementById('product-dialog').open,450);
                const metadata=JSON.parse(document.getElementById('product-detail').textContent).metadata;
                const sample=metadata.camera_sampling;
                if(sample?.status!=='measured'||!sample.isis.measured||!sample.asp.measured||
                   metadata.camera_diagnostic?.id!==diagnostic.id)throw new Error('Missing sampling result or previous center check');
                const section=document.querySelector('.sampling-result');
                if(section.querySelectorAll('tbody tr').length!==sample.isis.measured+sample.asp.measured)
                  throw new Error('Camera measurement rows missing');
                const exportSample=section.querySelector('[data-export-sampling]');
                if(!exportSample||exportSample.dataset.exportSampling!==sample.id)
                  throw new Error('Current camera sampling export is unavailable');
                exportSample.click();
                document.querySelector('[data-close="product-dialog"]').click();
              }
            }
            if(__COMPLEX_MODE__){
              const documentShape={type:'MultiPolygon',coordinates:[[[[340,-85],[350,-85],[350,-80],[340,-80],[340,-85]],[[342,-84],[343,-84],[343,-83],[342,-83],[342,-84]]],[[[355,-85],[358,-85],[358,-82],[355,-82],[355,-85]]]]};
              document.getElementById('import-region').click();const complexTransfer=new DataTransfer();complexTransfer.items.add(new File([JSON.stringify(documentShape)],'complex-region.geojson',{type:'application/json'}));
              document.getElementById('region-file').files=complexTransfer.files;document.getElementById('region-file').dispatchEvent(new Event('change'));
              document.getElementById('region-longitudes').value='360';document.getElementById('confirm-moon').checked=true;
              document.getElementById('region-form').requestSubmit(document.querySelector('#region-form button[type=submit]'));
              await until(()=>!document.getElementById('region-dialog').open);
              if(regionDraft.parts?.length!==2||regionDraft.parts[0].holes.length!==1)throw new Error('Complex polygon parts or hole lost');
              const untouched=JSON.stringify(regionDraft.parts[1]);
              document.getElementById('region-part').value='0';document.getElementById('region-part').dispatchEvent(new Event('change'));
              document.getElementById('region-ring').value='1';document.getElementById('region-ring').dispatchEvent(new Event('change'));
              const holeInput=document.querySelector('.vertex-row input');holeInput.value=-17.9;holeInput.dispatchEvent(new Event('change'));
              document.getElementById('undo').click();if(activeVertices()[0][0]!==-18)throw new Error('Hole undo failed');
              document.getElementById('redo').click();if(activeVertices()[0][0]!==-17.9)throw new Error('Hole redo failed');
              if(JSON.stringify(regionDraft.parts[1])!==untouched)throw new Error('Editing one ring changed another part');
              document.getElementById('save').click();await until(()=>document.getElementById('status').textContent.startsWith('已保存任务'));
              if(current.region.geometry.type!=='MultiPolygon'||current.region.geometry.coordinates[0].length!==2)throw new Error('Complex geometry not persisted');
              document.getElementById('map-view').value='global';document.getElementById('map-view').dispatchEvent(new Event('change'));
              if(Math.abs(editor.source.getFeatures()[0].getGeometry().getArea()-58.05)>1e-7)throw new Error('Map geometry lost hole area or a part');
              for(const kind of ['json','shp']){document.getElementById('export-region').click();document.getElementById('region-export-format').value=kind;document.getElementById('region-download').click();await until(()=>!document.getElementById('region-export-dialog').open);}
            }
            if(__SEARCH_MODE__){
              const searchTask=await api(`tasks/${current.id}`,'PUT',{revision:current.revision,task:{name:current.name,goal:current.goal,notes:current.notes},region:{kind:'rectangle',bounds:{west:-80,east:-77,south:-88,north:-87}}});
              await openTask(searchTask.id);
              document.getElementById('online-text').value='M013049982';document.getElementById('online-region').value='study';
              document.getElementById('online-start').value='2023-01-03';document.getElementById('online-end').value='2023-01-03';
              document.getElementById('online-resolution').value='2';
              document.getElementById('online-form').requestSubmit(document.getElementById('online-submit'));
              await until(()=>document.querySelector('#online-results input')&&!document.getElementById('online-submit').disabled,250);
              if(!document.getElementById('online-results').textContent.includes('M013049982SE'))throw new Error('Real ShadowCam result missing');
              if(!document.querySelector('#online-results [data-action=size]').textContent.includes('MB'))throw new Error('ShadowCam size estimate missing');
              if(onlinePage.spatial_review?.counts.intersects!==1)throw new Error('Saved-region source outline relation missing');
              document.getElementById('online-select-page').click();
              await until(()=>!document.getElementById('online-export').disabled);
              if(!editor.searchSource.getFeatures().length)throw new Error('Selected online footprint missing');
              const regionBeforeLocate=JSON.stringify(current.region);
              [...document.querySelectorAll('#online-results button')].find(v=>v.textContent==='查看足迹').click();
              await until(()=>document.getElementById('status').textContent==='已查看源足迹，未改变勾选和研究区');
              if(JSON.stringify(current.region)!==regionBeforeLocate)throw new Error('Locating search result changed canonical study region');
              document.getElementById('online-relation').value='disjoint';document.getElementById('online-relation').dispatchEvent(new Event('change'));
              await until(()=>onlinePage.matched===0);
              if(onlinePage.selected_count!==1)throw new Error('Filtering unexpectedly cleared selected search product');
              document.getElementById('online-relation').value='intersects';document.getElementById('online-relation').dispatchEvent(new Event('change'));
              await until(()=>onlinePage.matched===1);
              const regionHash=onlinePage.spatial_review.region_geometry_sha256;
              document.getElementById('online-review').click();
              await until(()=>document.getElementById('status').textContent.startsWith('已按检索记录保存的研究区检查'));
              if(onlinePage.spatial_review.region_geometry_sha256!==regionHash)throw new Error('Stored region comparison provenance changed');
              document.querySelector('#online-results [data-action=metadata]').click();await until(()=>document.getElementById('product-dialog').open);
              if(!document.getElementById('product-detail').textContent.includes('raw_metadata'))throw new Error('Online source metadata missing');
              document.querySelector('[data-close="product-dialog"]').click();document.getElementById('online-export').click();
              await until(()=>document.getElementById('status').textContent==='已生成勾选检索结果 CSV');
              const savedSession=onlineSession;await openTask(current.id);
              if(onlineSession!==savedSession||onlinePage.selected_count!==1)throw new Error('Online history or cross-page selection not restored');
              [...document.querySelectorAll('#online-results button')].find(v=>v.textContent==='选择下载产品').click();
              await until(()=>document.getElementById('file-dialog').open&&!document.getElementById('file-apply').disabled,450);
              const rawFile=downloadCatalog.files.find(v=>v.filename==='M013049982SE.cub');
              if(!rawFile||rawFile.role!=='raw'||!rawFile.label_id)throw new Error('Official raw product or companion label missing');
              document.querySelector(`#file-options input[value="${rawFile.id}"]`).checked=true;
              document.getElementById('file-apply').click();
              await until(()=>!document.getElementById('file-dialog').open&&downloadCart?.file_count===2);
              document.getElementById('download-check').click();
              await until(()=>!downloadBusy&&downloadCart.files.every(v=>v.checked_at),400);
              document.getElementById('download-target').value='';document.getElementById('download-save').click();
              await until(()=>downloadManifest?.file_count===2&&!downloadBusy);
              if(downloadManifest.target_directory!==null||downloadManifest.local_status!=='not_checked'||downloadManifest.execution_status!=='not_started')throw new Error('Manifest incorrectly requires or claims local data/download execution');
              const savedManifest=downloadManifest.id;
              document.getElementById('download-json').click();await until(()=>document.getElementById('status').textContent==='已生成下载清单 JSON');
              document.getElementById('download-csv').click();await until(()=>document.getElementById('status').textContent==='已生成下载清单 CSV');
              await openTask(current.id);
              if(downloadManifest?.id!==savedManifest||downloadCart?.file_count!==2)throw new Error('Download choices or manifest not restored');
            }
            if(__PROVIDED_REGION__){
              const savedRegionBefore=JSON.stringify(current.region);
              document.getElementById('import-region').click();
              const providedTransfer=new DataTransfer();
              for(const item of __PROVIDED_REGION_FILES__){const bytes=Uint8Array.from(atob(item.data),c=>c.charCodeAt(0));providedTransfer.items.add(new File([bytes],item.name));}
              document.getElementById('region-file').files=providedTransfer.files;
              document.getElementById('region-file').dispatchEvent(new Event('change'));
              await until(()=>shapeUpload&&[...document.getElementById('region-file').files].some(f=>f.name===__PROVIDED_REGION_NAME__)&&!document.getElementById('shapefile-options').hidden,200);
              if(document.getElementById('region-file').files.length!==5)throw new Error('Provided SHP companion discovery did not complete files');
              document.getElementById('confirm-moon').checked=true;
              document.getElementById('region-form').requestSubmit(document.querySelector('#region-form button[type=submit]'));
              await until(()=>!document.getElementById('region-dialog').open);
              if(regionDraft.kind!=='multipolygon'||regionDraft.parts.length!==4)throw new Error('Provided SHP did not preserve all four parts');
              const count=regionDraft.parts.reduce((n,p)=>n+p.vertices.length+(p.holes||[]).reduce((m,h)=>m+h.length,0),0);
              if(count!==646)throw new Error('Provided SHP vertex count differs from independent readonly check');
              document.getElementById('online-source').value='shadowcam';document.getElementById('online-text').value='';document.getElementById('online-start').value='';document.getElementById('online-end').value='';document.getElementById('online-resolution').value='';
              const previous=onlineSession;document.getElementById('search-current-region').click();
              // 空目录首次同步可能需要多个 UTC 批次，失败时立即报告界面上的具体原因。
              await until(()=>!onlineBusy,8400);
              if(!onlineSession||onlineSession===previous)throw new Error('Provided region search failed · '+document.getElementById('online-status').textContent);
              if(onlinePage.region_source!=='request_snapshot'||onlinePage.total_loaded<1)throw new Error('Provided draft region did not produce real candidate results');
              if(!dirty||JSON.stringify(current.region)!==savedRegionBefore)throw new Error('Draft search unexpectedly saved task configuration');
            }
            window.__workbenchSmoke={done:true,ok:true,basemap_pixels:basemapPixels,checks:['real_basemap_global_north_south','basemap_provenance','projection_views','polygon_import','vertex_edit','undo_redo','source_crs','catalog','file_availability','metadata_details','pds_label_read','workflow','history','environment','background_file_audit','resume_fixture','csv_download']};
            if(__SEARCH_MODE__)window.__workbenchSmoke.checks.push('real_shadowcam_search_select_footprint_detail_export_reopen');
            if(__SEARCH_MODE__)window.__workbenchSmoke.checks.push('stored_region_outline_filter_review_and_map_focus');
            if(__SEARCH_MODE__)window.__workbenchSmoke.checks.push('official_product_files_labels_head_manifest_export_reopen_without_local_inventory');
            if(__PROVIDED_REGION__)window.__workbenchSmoke.checks.push('provided_shp_companions_646_vertices_unsaved_region_search');
            if(__SHAPE_FIXTURE__)window.__workbenchSmoke.checks.push('shapefile_upload_preview_save_edit_provenance');
            if(__PROJECTED_MODE__)window.__workbenchSmoke.checks.push('projected_polar_shapefile_conversion');
            window.__workbenchSmoke.checks.push('moon_region_export_download');
            if(__SMOKE_DEM__)window.__workbenchSmoke.checks.push('geotiff_header_reference_dem_binding_dom_branch');
            if(__COMPLEX_MODE__)window.__workbenchSmoke.checks.push('multipart_holes_edit_undo_save_map_area_export');
            if(__SMOKE_CAMERA__)window.__workbenchSmoke.checks.push('public_example_camera_diagnostic_status');
            if(__CAMERA_MOON_MODE__)window.__workbenchSmoke.checks.push('real_lunar_shadowcam_single_point');
            if(__CAMERA_SAMPLING__)window.__workbenchSmoke.checks.push('real_shadowcam_isis_grid_asp_roundtrip_export');
            if(__CAMERA_FAULT_MODE__)window.__workbenchSmoke.checks.push('synthetic_missing_kernel_repair_plan_only');
          } catch(error) {window.__workbenchSmoke={done:true,ok:false,error:String(error),ui_status:document.getElementById('status')?.textContent,view:editor?.viewKey,resolution:editor?.map.getView().getResolution(),center:editor?.map.getView().getCenter(),layers:editor?.tileGroup.getLayers().getArray().map(layer=>({extent:layer.getExtent(),maxResolution:layer.getMaxResolution(),visible:layer.getVisible(),projection:layer.getSource().getProjection().getCode()})),tile_stats:editor?.tileLayerStats,tile_errors:editor?.tileErrors};}
        })();
        """
        script=script.replace("__SMOKE_INPUT__",json.dumps(str(smoke_input)))
        script=script.replace('__SHAPE_FIXTURE__',json.dumps(shape_fixture))
        script=script.replace('__PROJECTED_MODE__','true' if os.environ.get('PLANETARY_TEST_PROJECTED') else 'false')
        script=script.replace('__SMOKE_DEM__',json.dumps(str(smoke_dem) if smoke_dem else None))
        script=script.replace('__COMPLEX_MODE__','true' if os.environ.get('PLANETARY_TEST_COMPLEX') else 'false')
        script=script.replace('__SMOKE_CAMERA__',json.dumps(str(smoke_camera) if smoke_camera else None))
        script=script.replace('__SEARCH_MODE__',json.dumps(bool(os.environ.get('PLANETARY_TEST_SEARCH'))))
        script=script.replace('__PROVIDED_REGION__',json.dumps(bool(provided_region_path)))
        script=script.replace('__PROVIDED_REGION_NAME__',json.dumps(Path(provided_region_path).name if provided_region_path else ''))
        script=script.replace('__PROVIDED_REGION_FILES__',json.dumps(provided_region_fixture))
        script=script.replace('__CAMERA_MOON_MODE__',json.dumps(bool(os.environ.get('PLANETARY_TEST_CAMERA_MOON'))))
        script=script.replace('__CAMERA_SAMPLING__',json.dumps(bool(os.environ.get('PLANETARY_TEST_CAMERA_SAMPLING'))))
        script=script.replace('__CAMERA_FAULT_MODE__','true' if os.environ.get('PLANETARY_TEST_CAMERA_FAULT') else 'false')
        script=script.replace("__VERIFY_ENVIRONMENT__",'true' if os.environ.get('PLANETARY_TEST_ENVIRONMENT') else 'false')

        def evaluate_done(webview, pending, _data):
            if closing:
                return
            try:
                status = json.loads(webview.run_javascript_finish(pending).get_js_value().to_string())
                if status.get("stage")=="prepare_resume_fixture" and not result.get("resume_fixture_prepared"):
                    # 只操作 --smoke-test 专属临时库，不给正式程序添加模拟中断接口。
                    with server.service.store.connection() as db:
                        db.execute("UPDATE runs SET status='interrupted',error='桌面恢复验收的模拟中断夹具' WHERE task_id=? AND status='completed'",(status["taskId"],))
                    result["resume_fixture_prepared"]=True
                    webview.run_javascript("window.__workbenchResumeReady=true",None,None,None)
                if status.get("done"):
                    if status.get("ok"):
                        required={'desktop-export.csv','desktop-region.json'}|({'desktop-region.zip'} if shape_fixture else set())
                        if os.environ.get('PLANETARY_TEST_SEARCH'):required.update({'online-search.csv','download-manifest.json','download-manifest.csv'})
                        if os.environ.get('PLANETARY_TEST_CAMERA_SAMPLING'):required.add('shadowcam-sampling.json')
                        if not required<=completed_downloads:
                            result["pending_exports"]=sorted(required-completed_downloads)
                            return
                        if os.environ.get('PLANETARY_TEST_CAMERA_SAMPLING'):
                            sample=json.loads(smoke_sampling.read_text())
                            if sample['status']!='measured' or sample['quality_status']!='not_evaluated':
                                status={'done':True,'ok':False,'error':'Camera sampling report content invalid'}
                        if "desktop-fixture" not in smoke_export.read_text(encoding="utf-8-sig"):
                            status={"done":True,"ok":False,"error":"CSV download contents differ from selection"}
                        if os.environ.get('PLANETARY_TEST_SEARCH') and 'M013049982SE' not in smoke_online_csv.read_text(encoding='utf-8-sig'):
                            status={'done':True,'ok':False,'error':'Online search CSV contents differ from selection'}
                        if os.environ.get('PLANETARY_TEST_SEARCH'):
                            manifest=json.loads(smoke_manifest_json.read_text())
                            if manifest['file_count']!=2 or manifest['execution_status']!='not_started' or manifest['local_status']!='not_checked' or 'M013049982SE.cub' not in smoke_manifest_csv.read_text(encoding='utf-8-sig'):
                                status={'done':True,'ok':False,'error':'Download manifest export content invalid'}
                        document=json.loads(smoke_region_json.read_text())
                        if document['properties']['coordinate_system']['body']!='Moon':
                            status={'done':True,'ok':False,'error':'Exported region is missing Moon coordinates'}
                        if shape_fixture:
                            import zipfile
                            with zipfile.ZipFile(smoke_region_zip) as archive:
                                if archive.testzip() or 'Moon' not in archive.read('moon-region.prj').decode():
                                    status={'done':True,'ok':False,'error':'SHP export has invalid components or CRS'}
                    result["code"] = 0 if status.get("ok") else 1
                    print("DESKTOP_SMOKE", json.dumps(status, ensure_ascii=False), flush=True)
                    begin_close()
            except (GLib.Error, ValueError) as exc:
                print("DESKTOP_SMOKE_ERROR", str(exc), file=sys.stderr, flush=True)
                result["code"] = 1
                begin_close()

        def poll():
            if closing:
                return False
            if result["started"]:
                view.run_javascript("JSON.stringify(window.__workbenchSmoke || {})", None, evaluate_done, None)
            return Gtk.main_level() > 0

        def loaded(_view, event):
            if event == WebKit2.LoadEvent.FINISHED and not result["started"]:
                result["started"] = True
                view.run_javascript(script, None, None, None)

        def timeout():
            if closing:
                return False
            print("DESKTOP_SMOKE_TIMEOUT", "missing exports" if result.get("pending_exports") else "UI",
                  result.get("pending_exports", []), file=sys.stderr, flush=True)
            result["code"] = 1
            begin_close()
            return False

        view.connect("load-changed", loaded)
        GLib.timeout_add(300, poll)
        checks=('PLANETARY_TEST_TREK','PLANETARY_TEST_ENVIRONMENT','PLANETARY_TEST_DEM','PLANETARY_TEST_CAMERA_EXAMPLE','PLANETARY_TEST_SEARCH')
        seconds=900 if provided_region_path else (90 if any(os.environ.get(k) for k in checks) else 30)
        GLib.timeout_add_seconds(seconds, timeout)

    view.load_uri(server.launch_url)
    window.show_all()
    Gtk.main()
    if provided_region_stamps:
        for path,before in provided_region_stamps.items():
            if before!=(path.stat().st_mtime_ns,hashlib.sha256(path.read_bytes()).hexdigest()):
                raise RuntimeError('桌面验收过程中原区域文件发生变化：'+str(path))
    return result["code"]
