# 木卫四影像目录与几何初选

本地索引 v1 的整理日期为 2026-12-29。工作台按档案编号生成清单，文件下载需要另行确认。检索时无需连接外部网站。

| 来源 | 条目 | 其中有相机足迹 | 交付内容 |
| --- | ---: | ---: | --- |
| Galileo SSI | 196 | 146 | 原始 REDR 的全部回传分段，共 280 个 IMG |
| Voyager 1 ISS | 488 | 388 | NAC / WAC 原片与 PDS 标签 |
| Voyager 2 ISS | 343 | 245 | NAC / WAC 原片与 PDS 标签 |
| Cassini ISS | 38 | 0 | 原片与 PDS 标签 |
| New Horizons LORRI | 9 | 0 | FIT 与 PDS 标签 |
| New Horizons MVIC | 4 | 0 | FIT 与 PDS 标签 |
| Galileo NIMS | 174 | 0 | 96 个 Tube 和 78 个 Mosaic 产品，按 QUB 文件计数 |
| JunoCam | 2 | 0 | 木星背景中可能包含木卫四的同框候选，IMG 与 PDS 标签 |

## 来源与统计口径

- [Galileo SSI 累计索引](https://planetarydata.jpl.nasa.gov/img/data/go-j_jsa-ssi-2-redr-v1.0/go_0023/index/)按 IMAGE_ID 分组。REDR 的时钟标识分段，文件名可重复。像元间距按横纵较大值限制。
- [NASA PDS RMS OPUS](https://opus.pds-rings.seti.org/opus/api/data.json?target=Callisto&limit=2000) 按目标 Callisto 取 Voyager ISS、Cassini ISS、LORRI 和 MVIC，保留 OPUS ID、卷号和文件层次。间距采用 OPUS 天体中心标称值，入射角和出射角范围按上限过滤。存在定位范围但无足迹时只显示范围中点。配套标签和原始文件分别核对 [PDS 卷校验值](https://pds-rings.seti.org/holdings/checksums-volumes/)。清单冻结时另行核对工作台内置目录，下载后回读 SHA-256。
- [NIMS 累计索引](https://planetarydata.jpl.nasa.gov/img/data/go-j-nims-3-tube-v1.0/go_1120/index/)按主目标 CALLISTO 取数据，间距取 MAP_SCALE。一个观测可能提供多个处理产品，TI/TR、CI/CR 分别为不同类型的 Tube 和 Mosaic。QUBE 校验产品标识、记录总长度和标签后数据区的 32 位字节和。该数据集与「研究资料」中的另行配准数据包分开。
- [JunoCam 第 20 卷](https://planetarydata.jpl.nasa.gov/img/data/juno/JNOJNC_0020/INDEX/)的 PJ38 第 12、15 帧标注的主目标为木星。根据[同框报道一](https://www.missionjuno.swri.edu/news/jupiter-with-io-and-callisto)和[同框报道二](https://www.missionjuno.swri.edu/news/nasa-s-juno-mission-spots-two-jovian-moons)的日期、高度、纬度或拍摄顺序匹配。尚未确认卫星在每帧内的像素位置，不参与空间筛选和配对。

## 足迹依据

1. SSI 读各分段 VICAR 中的 CUT_OUT_WINDOW、TLMFMT、拦截点经纬度、观测距离、星下点、出射角、太阳方向和北方向。按 [NAIF SSI 相机核](https://naif.jpl.nasa.gov/pub/naif/GLL/kernels/ik/gll36001.ti)反解径向畸变，按回传模式处理合并采样。视场边界与由归档距离和出射角还原的参考球相交。仅在各段窗口、中心截点及姿态检查通过后合并。保留不连续范围和空洞。
2. 旅行者号只使用有完整 800 × 800 行列、OPUS 观测位置及 [QMW 相机指向记录](https://naif.jpl.nasa.gov/pub/naif/VOYAGER/kernels/ck/)的影像。按快门关闭时间匹配离散指向，在光行时改正后的 IAU_CALLISTO 坐标系中用 [ISS 相机视场](https://naif.jpl.nasa.gov/pub/naif/VOYAGER/kernels/ik/)求球面交点。参考半径 2,410.3 km。QMW 保留原导航误差。
3. 视场先在天体中心方向的切平面上裁到视圆，再反投影到近侧球面。足迹以东经为正，在 ±180° 处拆分。工作台画的是相机预计覆盖范围，没有用经纬度极值矩形补齐缺失足迹。边界未经控制网平差，也未逐像元剔除阴影、数据丢失和坏线。

## 立体像对

将足迹加密后转到球面等积圆柱坐标计算交集。重叠率为交集面积与较小足迹面积之比。取最大公共分块的内部代表点，计算两条指向探测器的视线夹角以及两次观测的入射角差。候选范围为两景均不粗于 5 km/像元、尺度比不超过 8、重叠率至少 5%、交会角 2–75°，且代表点两侧出射角均不大于 80°、入射角小于 90°。目录包含 2,160 对，默认进一步限制重叠率至少 30%、交会角 5–60°，得到 1,231 对。

高重叠率可能只表示小窗口被大画幅覆盖。跨任务像对还需检查相机模型、基准、分辨率差、地形纹理及实际有效区。该模块没有执行像素匹配、误差评估或 DEM / DOM 生产。
