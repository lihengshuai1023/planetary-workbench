"""Optional isolated system PyQGIS adapter. Build and reopen only our own project."""
import gc
import json
import math
import os
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0,"/usr/share/qgis/python")
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtGui import QColor
from qgis.core import (Qgis,QgsApplication,QgsProject,QgsRasterLayer,QgsVectorLayer,
    QgsPointXY,QgsReferencedRectangle,QgsMapSettings,QgsMapRendererSequentialJob,QgsContrastEnhancement,
    QgsSingleBandGrayRenderer,QgsFillSymbol,QgsLineSymbol,QgsMarkerSymbol)
from osgeo import gdal


VECTOR_NAMES=dict(aoi="出图范围",gaps="缺口编号",contours="等高线",review="高差复核点",review_sites="风险复核位置",planar="平面检验量测点")


def styling(layer,role):
    if role=="contours":
        symbol=QgsLineSymbol.createSimple(dict(color="#daae6e",width="0.26"))
    elif role=="planar":
        symbol=QgsMarkerSymbol.createSimple(dict(name="diamond",color="#53c8c4",outline_color="#103b49",size="2.5"))
    elif role=="review_sites":
        symbol=QgsMarkerSymbol.createSimple(dict(name="diamond",color="#fb8363",outline_color="#612c1e",size="2.5"))
    elif role=="review":
        symbol=QgsMarkerSymbol.createSimple(dict(name="circle",color="#ffbd45",outline_color="#9e511c",size="2"))
    elif role=="aoi":
        symbol=QgsFillSymbol.createSimple(dict(style="no",outline_color="#54c2ef",outline_width="0.48"))
    else:
        symbol=QgsFillSymbol.createSimple(dict(color="227,75,55,135",outline_color="#c33228",outline_width="0.15"))
    layer.renderer().setSymbol(symbol)


PAIR_GROUP="DEM 与 DOM · 勾选切换"


def write(base,config,project):
    project.clear()
    project.setTitle("月球测绘成果")
    project.setFilePathStorage(Qgis.FilePathType.Relative)
    products=config.get("products",{})
    main=PAIR_GROUP if products else "当前成果"
    groups={name:project.layerTreeRoot().addGroup(name) for name in ("出图范围与质检",main,"来源与附图")}
    target=next((role for name,role in products.items() if config["items"][name]["primary"]),"")
    for name,info in config["items"].items():
        path=str(base/name)
        title=info["title"]
        if name in products:
            label={"DEM":"数字高程 DEM","DOM":"正射影像 DOM"}[products[name]]
            title=label+" · "+config["run"][:8]
        elif target and name in ("quality/labels.tif","quality/bits.tif"):
            title=target+" "+title
        layer=QgsRasterLayer(path,title,"gdal")
        if not layer.isValid() or not layer.crs().isValid():
            raise ValueError("QGIS 无法读取月球栅格 "+name)
        if info["primary"]:
            project.setCrs(layer.crs())
            project.viewSettings().setDefaultViewExtent(QgsReferencedRectangle(layer.extent(),layer.crs()))
        renderer=QgsSingleBandGrayRenderer(layer.dataProvider(),1)
        if info.get("range"):
            percent=QgsContrastEnhancement(layer.dataProvider().dataType(1))
            percent.setContrastEnhancementAlgorithm(QgsContrastEnhancement.StretchToMinimumMaximum)
            percent.setMinimumValue(float(info["range"][0]))
            percent.setMaximumValue(float(info["range"][1]))
            renderer.setContrastEnhancement(percent)
            layer.setRenderer(renderer)
        project.addMapLayer(layer,False)
        if info["primary"]:
            groups[main].insertLayer(0,layer).setItemVisibilityChecked(True)
        else:
            group=groups[main if name in products else "来源与附图"]
            group.addLayer(layer).setItemVisibilityChecked(False)
    if products:
        groups[main].setIsMutuallyExclusive(True,0)
    for key in reversed(list(config["vectors"])):
        title=VECTOR_NAMES[key]
        if target and key in ("gaps","contours"):
            title=(target if key=="gaps" else "DEM")+" "+title
        layer=QgsVectorLayer(str(base/"quality/quality.gpkg")+"|layername="+key,title,"ogr")
        if not layer.isValid():
            raise ValueError("QGIS 无法读取 "+VECTOR_NAMES[key])
        styling(layer,key)
        project.addMapLayer(layer,False)
        # A gap in the primary product need not be a gap in its companion.
        visible=key=="aoi" or (key=="gaps" and not products)
        groups["出图范围与质检"].insertLayer(0,layer).setItemVisibilityChecked(visible)
    meta=project.metadata()
    meta.setAuthor("Planetary Workbench")
    project.setMetadata(meta)
    # A new project can contain one internal styles database. No input
    # project is loaded, and no plugin or external styles are imported.
    if not project.write(str(base/"Moon.qgs")):
        raise ValueError("无法写入 QGIS 工程")
    project.clear()
    xml=(base/"Moon.qgs").read_text("utf-8")
    xml=re.sub(r' (lastSaveUser|lastSaveUserFull|saveUser|saveUserFull)="[^"]*"','',xml)
    if str(base) in xml or re.search(r"(?:/home/|/tmp/|/root/|/var/tmp/)",xml):
        raise ValueError("工程包含未解析的本机目录，已停止")
    tree=ET.fromstring(xml)
    for node in tree.findall(".//maplayer/datasource"):
        path=(node.text or "").split("|")[0]
        if not path.startswith("./") or ".." in Path(path).parts or not (base/path).is_file():
            raise ValueError("QGIS 工程需要可移动的相对路径")
    with zipfile.ZipFile(base/"Moon.qgz","x",zipfile.ZIP_DEFLATED) as z:
        z.writestr("Moon.qgs",xml)
        attachments=base/"Moon_attachments.zip"
        if attachments.is_file():
            with zipfile.ZipFile(attachments) as a:
                for name in a.namelist():
                    if not re.fullmatch("[A-Za-z0-9_-]+_styles[.]db",name):
                        raise ValueError("QGIS 创建了未登记的工程附件")
                    data=a.read(name)
                    if os.fsencode(base) in data or b"/home/" in data or b"/tmp/" in data:
                        raise ValueError("工程样式引用了本机目录")
                    z.writestr(name,data)
    (base/"Moon.qgs").unlink()
    (base/"Moon_attachments.zip").unlink(missing_ok=True)


def sample(layer,path,samples=None):
    src=gdal.OpenEx(str(path),gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"])
    if not src or (layer.width(),layer.height(),layer.bandCount())!=(src.RasterXSize,src.RasterYSize,src.RasterCount):
        raise ValueError("QGIS 图幅尺寸或波段数与 GDAL 不一致")
    if samples is not None and len(samples)!=src.RasterCount:
        raise ValueError("栅格抽查记录与波段数不符")
    gt=src.GetGeoTransform()
    provider=layer.dataProvider()
    count=0
    for k in range(1,src.RasterCount+1):
        b=src.GetRasterBand(k)
        positions={(b.XSize*u//4,b.YSize*v//4) for u,v in ((1,1),(2,2),(3,3),(1,3),(3,1))}
        fallback=samples[k-1] if samples is not None else None
        points=sorted(positions)
        if fallback and tuple(fallback) not in positions:
            points.append(tuple(fallback))
        checked=0
        for i,(c,r) in enumerate(points):
            if i==len(positions) and checked:
                break
            x,y=gdal.ApplyGeoTransform(gt,c+.5,r+.5)
            valid=bool(b.GetMaskBand().ReadAsArray(c,r,1,1)[0,0])
            z=float(b.ReadAsArray(c,r,1,1)[0,0])
            measured,ok=provider.sample(QgsPointXY(x,y),k)
            if valid and math.isfinite(z) and abs(z)<1.e29 and z!=b.GetNoDataValue():
                if not ok or z!=float(measured):
                    raise ValueError("QGIS 原值回读与 GDAL 不一致")
                checked+=1
            elif ok and math.isfinite(measured) and measured!=z:
                raise ValueError("QGIS 缺测状态不一致")
        if samples is not None and bool(checked)!=(fallback is not None):
            raise ValueError("QGIS 有效像元回读与交付记录不符")
        count+=checked
    return count


def check(base,config,project):
    project.clear()
    if not project.read(str(base/"Moon.qgz")) or not project.crs().isValid():
        raise ValueError("未能在新位置重开 QGIS 工程")
    expected={k for k in config["items"]}
    vectors=set(config["vectors"])
    count=n=0
    for layer in project.mapLayers().values():
        if not layer.isValid() or not layer.crs().isValid():
            raise ValueError("QGIS 重开时图层失效")
        path=Path(layer.source().split("|")[0]).resolve()
        if not path.is_relative_to(base):
            raise ValueError("QGIS 图层引用了交付目录以外的内容")
        if isinstance(layer,QgsRasterLayer):
            name=str(path.relative_to(base))
            expected.remove(name)
            count+=sample(layer,path,config["items"][name].get("samples"))
        else:
            key=layer.source().split("layername=")[-1].split("|")[0]
            vectors.remove(key)
            if layer.featureCount()!=config["vectors"][key]:
                raise ValueError("QGIS 要素数与交付记录不符")
        if layer.extent().isEmpty():
            continue
        settings=QgsMapSettings()
        settings.setLayers([layer])
        settings.setDestinationCrs(layer.crs())
        settings.setExtent(layer.extent())
        settings.setOutputSize(QSize(168,168))
        settings.setBackgroundColor(QColor("#eef2f7"))
        job=QgsMapRendererSequentialJob(settings)
        job.start()
        job.waitForFinished()
        if job.renderedImage().isNull() or job.errors():
            raise ValueError("QGIS 单层渲染回读失败")
        n+=1
    if expected or vectors:
        raise ValueError("QGIS 工程有图层遗漏")
    if config.get("products"):
        group=project.layerTreeRoot().findGroup(PAIR_GROUP)
        nodes=group.findLayers() if group else []
        if len(nodes)!=2 or not group.isMutuallyExclusive():
            raise ValueError("重开工程后 DEM 与 DOM 无法切换")
        for node in nodes:
            path=Path(node.layer().source().split("|")[0]).resolve().relative_to(base)
            if str(path) not in config["products"] or node.isVisible()!=config["items"][str(path)]["primary"]:
                raise ValueError("QGIS 默认显示的成果与所选主图层不符")
        for node in reversed(nodes):
            node.setItemVisibilityChecked(True)
            if [n.layerId() for n in nodes if n.isVisible()]!=[node.layerId()]:
                raise ValueError("切换后两个主要成果仍相互遮挡")
    result=dict(version=Qgis.QGIS_VERSION,layers=len(project.mapLayers()),rendered=n,values=count)
    project.clear()
    return result


def run():
    gdal.UseExceptions()
    config=json.loads(Path("qgis.json").read_text("utf8"))
    folder=Path.cwd()/"product"
    relocated=Path.cwd()/"移动核验 月球"
    project=QgsProject.instance()
    write(folder,config,project)
    folder.rename(relocated)
    try:
        info=check(relocated,config,project)
        (Path.cwd()/"qgis-proof.json").write_text(json.dumps(info,ensure_ascii=False))
    finally:
        relocated.rename(folder)


if __name__=="__main__":
    try:
        QgsApplication.setPrefixPath("/usr",True)
        app=QgsApplication([],False)
        app.initQgis()
        run()
        gc.collect()
        app.exitQgis()
    except Exception as exc:
        print(json.dumps(dict(error=str(exc)[:350]),ensure_ascii=False),flush=True)
        raise SystemExit(1)
