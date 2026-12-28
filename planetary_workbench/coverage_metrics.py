"""按四邻域统计研究区内最大的连续缺口。仅保存相邻两行。

外缘未覆盖区同样属于缺口。掩膜内的孔不参与统计。大图可分条送入。
"""
import numpy as np


class GapCounter:
    def __init__(self):
        self.largest = 0
        self.pixels = 0
        self.previous = []
        self.active = {}
        self.width = None

    def feed(self, gap, track=None):
        """Optionally report row runs, merged labels and live sizes to a sparse sampler."""
        if gap.ndim != 2 or self.width not in (None,gap.shape[1]):
            raise ValueError("请按行顺序提供同宽的缺口掩膜")
        self.width=gap.shape[1]
        self.pixels+=int(np.count_nonzero(gap))
        for row in gap:
            if not row.any():
                self.previous=[]
                self.active={}
                if track is not None:
                    track([],{},self.active)
                continue
            changes=np.flatnonzero(np.diff(row.astype(bool),prepend=False,append=False)).tolist()
            parents={k:k for k in self.active}
            def root(i):
                while parents[i]!=i:
                    parents[i]=parents[parents[i]]
                    i=parents[i]
                return i
            current=[]
            first=0
            sizes=self.active
            index=max(sizes,default=-1)+1
            for left,right in zip(changes[::2],changes[1::2]):
                # 每段区间左闭右开。斜角接触不合并，先前多段已连通时仅累计一次。
                while first<len(self.previous) and self.previous[first][1]<=left:
                    first+=1
                adjacent=set()
                for j in range(first,len(self.previous)):
                    x,_,label=self.previous[j]
                    if x>=right:
                        break
                    adjacent.add(root(label))
                if adjacent:
                    label=min(adjacent)
                    for other in adjacent-{label}:
                        parents[other]=label
                        sizes[label]+=sizes.pop(other)
                else:
                    label=index
                    index+=1
                    parents[label]=label
                    sizes[label]=0
                sizes[label]+=right-left
                self.largest=max(self.largest,sizes[label])
                current.append((left,right,label))
            self.previous=[(a,b,root(k)) for a,b,k in current]
            self.active={k:sizes[k] for a,b,k in self.previous}
            if track is not None:
                track(self.previous,{k:root(k) for k in parents if parents[k]!=k},self.active)

    def report(self, step):
        return dict(missing_pixels=self.pixels,largest_gap_pixels=self.largest,
                    largest_gap_m2=round(self.largest*step**2,6))



def largest_components(mask, limit=5):
    """Four-connected sites for the small selection grid. Ties follow row order."""
    import heapq
    from array import array
    from .coverage_grid import MAX_SIDE
    if mask.ndim != 2 or mask.size > MAX_SIDE**2 or not 1 <= limit <= 32:
        raise ValueError("请使用选片采样格网定位连续缺口")
    padded = np.pad(mask.astype(bool, copy=False), 1)
    stride = padded.shape[1]
    pending = bytearray(np.ascontiguousarray(padded,dtype=np.uint8))
    biggest = []
    count = 0
    # 避免为 1536² 格生成数百万个 Python 整数。字节搜索按行顺序取下一个缺口。
    start = -1
    while (start := pending.find(b"\x01",start+1)) >= 0:
        count += 1
        pending[start] = 0
        component = array("I",[start])
        for i in component:
            for j in (i-1, i+1, i-stride, i+stride):
                if pending[j]:
                    pending[j] = 0
                    component.append(j)
        item = (len(component), -start, component)
        if len(biggest) < limit:
            heapq.heappush(biggest, item)
        elif item[:2] > biggest[0][:2]:
            heapq.heapreplace(biggest, item)
    sites = []
    for _, _, component in sorted(biggest, reverse=True):
        site = np.zeros_like(padded)
        site.flat[component] = True
        sites.append(site[1:-1,1:-1])
    return count, sites
