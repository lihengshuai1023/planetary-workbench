"""Per-cell observation matching for stereo selection.

Only unsaturated cells need their active edge set. Keep masks packed, split
when an additional edge is valid in part of a set, and discard the graph as
soon as the requested cardinality is reached. Never replace a full graph by
one greedy matching: an edge with zero immediate gain may enable a later
augmenting path.
"""
from functools import lru_cache

from .domain import ValidationError
from .terrain_model import independent_pairs


@lru_cache(maxsize=4096)
def _cached_rank(graph):
    return independent_pairs(graph)


def _rank(graph):
    if len(graph)<=64:
        return _cached_rank(graph)
    # A star can include thousands of observations but has only one vote.
    # Avoid quadratic augmenting-path searches and retaining a succession of
    # large, almost identical frozensets in the shared cache.
    a,b=next(iter(graph))
    if all(a in edge for edge in graph) or all(b in edge for edge in graph):
        return 1
    return independent_pairs(graph)


class Matching:
    def __init__(self, repeat, poll=lambda:None):
        self.layers = [0]*repeat
        self.groups = {}
        self.poll = poll

    def add(self, entry, masks, *, commit=True):
        from .selection_solver import exposure
        edge = tuple(sorted(exposure(s) for s in entry.scenes))
        if len(edge)!=2 or edge[0]==edge[1]:
            return 0
        bits = entry.bits(masks) & ~self.layers[-1]
        if not bits:
            return 0
        new = gain = bits & ~self.layers[0]
        if not commit and new == bits:
            return gain
        updates = {}
        for i,(graph,area) in enumerate(self.groups.items()):
            if i and not i%256:
                self.poll()
            common = bits & area
            if not common or edge in graph:
                continue
            size = _rank(graph)
            after = graph | {edge}
            k = _rank(after)
            if k>size:
                gain |= common
                if commit:
                    self.layers[size] |= common
            if commit:
                updates[graph] = area & ~common
                if k<len(self.layers):
                    updates[after] = updates.get(after,self.groups.get(after,0)) | common
        if commit:
            self.layers[0] |= new
            if new and len(self.layers)>1:
                graph=frozenset((edge,))
                updates[graph]=updates.get(graph,self.groups.get(graph,0)) | new
            self.groups.update(updates)
            self.groups={g:v for g,v in self.groups.items() if v}
            # A very fragmented AOI can have many unique graphs. Bound both
            # memory and cancellation latency rather than truncate candidates.
            if (len(self.groups)>8192 or sum(map(len,self.groups))>512_000
                    or len(self.groups)*self.layers[0].bit_length()>8*48*1024**2):
                raise ValidationError("无共景覆盖组合过多。请缩小研究区或按日期、分辨率缩小候选范围后重试。")
        return gain

    @classmethod
    def build(cls, entries, masks, repeat, poll=lambda:None):
        coverage=cls(repeat,poll)
        for i,e in enumerate(entries):
            if i%128==0:
                poll()
            coverage.add(e,masks)
        return coverage
