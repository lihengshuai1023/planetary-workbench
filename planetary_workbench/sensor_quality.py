"""定标 ISIS Float32 CUB 的像素域检查。随全幅读取逐块积累，不改像元。

特殊值按 ISIS SpecialPixel.h 的 32 位编码逐点区分。图像纹理、高频残差和
列向差异仅为诊断量，不能据此认定失真原因或推定可靠的绝对信噪比。
"""
import math

import numpy as np

SPECIAL = ("null", "lrs", "lis", "his", "hrs")
FIRST = 0xFF7FFFFB


def special_counts(values, valid):
    """IEEE 位模式必须精确相等，不对负辐亮度或普通暗像元设下限。"""
    rejected = values[~valid]
    if rejected.size == 0:
        return (0,)*6
    codes = rejected.astype("=f4", copy=False).view("=u4") if values.dtype.kind=="f" and values.dtype.itemsize==4 else ()
    counts = tuple(int(np.count_nonzero(codes == FIRST+i)) for i in range(5))
    return (*counts, int(rejected.size) - sum(counts))


def patch_values(a, valid):
    """邻近 2×2 对角高通与 4 px 梯度的稳健尺度。避开无值区和过窄边界。"""
    if min(a.shape)<8:
        return None,None
    y,x = slice(None,-4,4),slice(None,-4,4)
    y1,x1 = slice(1,-3,4),slice(1,-3,4)
    y4,x4 = slice(4,None,4),slice(4,None,4)
    good=(valid[y,x] & valid[y1,x] & valid[y,x1] & valid[y1,x1] & valid[y4,x] & valid[y,x4])
    if good.sum()<16:
        return None,None
    ref=a[y,x][good].astype("f8")
    high=ref+a[y1,x1][good]-a[y1,x][good]-a[y,x1][good]
    noise=np.median(np.abs(high-np.median(high)))*.5
    texture=np.median(np.hypot(ref-a[y4,x][good],ref-a[y,x4][good]))
    return float(f"{noise:.6g}"),float(f"{texture:.6g}")


def column_contrast(values, valid, first, sensor, width):
    """NAC 取奇偶列的稳健差，ShadowCam 仅对标准全幅记录相邻通道边界跳变。"""
    if values.shape[1]<3:
        return None
    if sensor=="nac" and width==5064:
        a,b=values[::4,1:-1:2],values[::4,:-2:2]
        c=values[::4,2::2]
        good=valid[::4,1:-1:2] & valid[::4,:-2:2] & valid[::4,2::2]
        if good.sum()<16:
            return None
        return float(np.median(a[good]-(b[good].astype(float)+c[good])*.5))
    if sensor=="shadowcam" and width==3072 and first and first%512==0:
        # 此时调用者附带前一块的末列。
        ok=valid[:,0]&valid[:,1]
        if ok.sum()>=8:
            return float(np.median(values[ok,1].astype(float)-values[ok,0]))
    return None


class CubeQuality:
    def __init__(self, width, height, sensor, unit):
        self.width, self.height = width, height
        self.sensor, self.unit = sensor, unit
        self.edge = 128 if width*height <= 900_000_000 else 256
        self.cols,self.rows = math.ceil(width/self.edge), math.ceil(height/self.edge)
        if self.cols*self.rows > 130_000:
            raise ValueError("影像长宽比超出质量网格可处理范围")
        self.counts = np.zeros(6, dtype="int64")
        self.cells = [None]*(self.rows*self.cols)
        self.last = None

    def feed(self, x, y, values, valid):
        if x%self.edge or y%self.edge or values.shape!=valid.shape:
            raise ValueError("检查分块未对齐定标像元")
        # 只按同一行相邻块传递最后一列，不跨行或跨景。
        prev = None
        if self.last and self.last[:2]==(x,y):
            prev = self.last[2:]
        self.last = (x+values.shape[1], y, values[:,-1:].copy(), valid[:,-1:].copy())
        for iy in range(0,values.shape[0],self.edge):
            ys = slice(iy,iy+self.edge)
            for ix in range(0,values.shape[1],self.edge):
                xs = slice(ix,ix+self.edge)
                a,v = values[ys,xs],valid[ys,xs]
                counts = special_counts(a,v)
                self.counts += counts
                noise,texture = patch_values(a,v)
                if self.sensor=="shadowcam" and (x+ix)%512==0 and (x+ix):
                    left = (values[ys,ix-1:ix],valid[ys,ix-1:ix]) if ix else (
                        (prev[0][ys],prev[1][ys]) if prev else None)
                    if left is not None:
                        a,v = np.hstack((left[0],a)),np.hstack((left[1],v))
                    else:
                        a,v = a[:,:0],v[:,:0]
                columns = column_contrast(a,v,x+ix,self.sensor,self.width)
                index = ((y+iy)//self.edge)*self.cols + (x+ix)//self.edge
                self.cells[index] = [*counts,noise,texture,float(f"{columns:.6g}") if columns is not None else None]

    def report(self):
        if any(v is None for v in self.cells):
            raise ValueError("定标质量网格不完整")
        counts=dict(zip((*SPECIAL,"other"),self.counts.tolist()))
        name=("NAC 奇偶列差" if self.sensor=="nac" and self.width==5064 else
              "ShadowCam 通道边界差" if self.sensor=="shadowcam" and self.width==3072 else None)
        summary = dict(width=self.width,height=self.height,sensor=self.sensor,unit=self.unit,
                       edge=self.edge,cols=self.cols,rows=self.rows,special=counts,columns=name)
        for i,field in enumerate(("noise","texture","column_delta"),6):
            valid=[abs(row[i]) for row in self.cells if row[i] is not None]
            summary[field] = None if not valid else float(np.median(valid))
        return summary,dict(summary,cells=self.cells,fields=[*counts,"noise","texture","column_delta"])
