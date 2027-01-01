"""Place the original mapped capture gates on repeated 9-block levels.

A level has a gate face at Y, transverse rails at Y+3 and vertical bus
taps at Y+6. Twenty-six data lanes share the levels below and above the
controls. This module plans physical positions only. The companion walker
must check every actual driver, load and delay after emission.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from statistics import mean, median

from .logic import normalize_cell_type, template_for

DATA_LEVELS = (*range(13),*range(20,33))
CONTROLS = range(13,20)
SAMPLES = ("kb_rows","kb_cols","controller")
RESULTS = ("rows_out","cols_out","controller_out")
_CONTROL_X = {"clk":4,"queue_clk":8,"rst":12,"queue_reset":16,"input_busy":20,
              "capture_overflow":24,"feedback_reset":28}
_SLOT_NAMES = ("issued","received","ack_meta","ack_sync","token_meta","token_sync",
               "occupied","advance","offer","selected","unread")


@lru_cache(maxsize=32)
def template(kind):
    return template_for(kind,folded=True,packed=True)


@dataclass(frozen=True,slots=True)
class End:
    x: int
    gate: bool
    source: bool
    key: tuple
    tower: bool = False


class Rows:
    def __init__(self,module):
        self.module = module
        self.clocks = self.ids("clk")+self.ids("queue_clk")
        self.drivers = {}
        self.pins = {}
        self.sinks = defaultdict(list)
        for name,cell in module["cells"].items():
            kind = normalize_cell_type(cell["type"])
            out = "Q" if kind=="DFF" else "Y"
            bit, = cell["connections"][out]
            if bit in self.drivers or set(cell["connections"])!=template(kind).pins.keys():
                raise ValueError("ambiguous mapped capture cell")
            self.drivers[bit] = name,kind
            self.pins[bit] = {key:value[0] for key,value in cell["connections"].items() if key!=out}
            for pin,signal in self.pins[bit].items():
                self.sinks[signal].append((bit,pin))
        self.ports = {}
        for name,row in module["ports"].items():
            x = 4 if name in SAMPLES else 12 if name in RESULTS else 8 if name=="feedback" else _CONTROL_X[name]
            for index,bit in enumerate(row["bits"]):
                if bit in self.ports:
                    raise ValueError("aliased capture signal")
                self.ports[bit] = name,index,x,row["direction"]=="input"
        self.levels = self._layers()
        self.rows = [[b for b in self.drivers if self.levels[b]==row] for row in range(33)]
        self.width = {b:template(k).width+1 for b,(_,k) in self.drivers.items()}
        self.slot = self._slots()

    def ids(self,field):
        return self.module["netnames"][field]["bits"]

    def _select(self,i):
        payload = self.ids(f"payload[{i}]")[0]
        return self.pins[self.pins[payload]["D"]]["S"]

    def _layers(self):
        """Keep each payload feedback loop next to its own select and read logic."""
        layers = {}
        def assign(b,row):
            if layers.setdefault(b,row)!=row:
                raise ValueError("capture cell assigned to two levels")
        for i in range(26):
            for field in ("sampled","write_data","prior","presented","difference",
                          "next_sample","rising","falling"):
                assign(self.ids(field)[i],i)
            for j in range(32):
                b = self.ids(f"payload[{j}]")[i]
                assign(b,i)
                assign(self.pins[b]["D"],i)
            for bank in range(2):
                for b in self.ids(f"sample_bit[{i}].data_bank[{bank}].lanes"):
                    assign(b,i)
        for field,first in zip(SAMPLES,(0,8,16),strict=True):
            for i,b in enumerate(self.ids(field)):
                assign(b,i+first)
        for field in (*_CONTROL_X,"reset_pending","clear_seen","reply_seen","reply_meta","clear_meta",
                      "changed","valid","read_index","next_index","incremented","consume","keep_sample",
                      "load_sample","select_high","low_miss","delta","groups_changed","take_half","reset_history"):
            for b in self.ids(field):
                assign(b,32)
        for field in _SLOT_NAMES:
            for i,b in enumerate(self.ids(field)):
                assign(b,26+i//6)
        for i,b in enumerate(self.ids("retry")):
            assign(b,26+4*i//6)
        for i in range(32):
            assign(self._select(i),26+i//6)
        for i in range(26):
            def include(b):
                if b in layers:
                    if layers[b] not in (i,32) and b not in self.ids("selected"):
                        raise ValueError("cross-lane signal in data bank")
                    return
                for signal in self.pins[b].values():
                    include(signal)
                assign(b,i)
            include(self.pins[self.ids("prior")[i]]["D"])
            include(self.pins[self.ids("next_sample")[i]]["C"])

        # Pull the remaining gates into the level of their consumer.
        # A gate shared across levels stays with a connected consumer.
        while self.drivers.keys()-layers.keys():
            previous = len(layers)
            for b in self.drivers:
                if b in layers:
                    continue
                targets = {layers.get(t) for t,_ in self.sinks[b]}
                if len(targets)==1 and None not in targets:
                    assign(b,next(iter(targets)))
            if len(layers)==previous:
                for b in self.drivers:
                    if b not in layers:
                        known = [layers[t] for t,_ in self.sinks[b] if t in layers]
                        if known:
                            assign(b,max(known))
                            break
                else:
                    raise ValueError("disconnected capture gate")

        def localize(b):
            row = layers[b]
            if row!=32 or self.drivers.get(b,(None,None))[1]!="OR":
                return {row}
            sources = set.union(*(localize(s) for s in self.pins[b].values()))
            if 32 not in sources and (max(sources)<26 or min(sources)>=26):
                layers[b] = max(sources)
            return sources

        localize(self.ids("input_busy")[0])
        for bank in range(2):
            for j,b in enumerate(self.ids(f"authorize_bank[{bank}].lanes")):
                layers[b] = 26+(8*bank+j)*2//6
        order = (*DATA_LEVELS,13,14,15,17,18,19,16)
        return {b:order[v] for b,v in layers.items()}

    def _slots(self):
        """Cluster each acknowledgment pair around the register it controls."""
        groups = {}
        for field in _SLOT_NAMES:
            for i,b in enumerate(self.ids(field)):
                groups[b] = i
        for i,b in enumerate(self.ids("retry")):
            groups[b] = 4*i+1
        for i in range(2):
            for n,b in enumerate(self.ids(f"authorize_bank[{i}].lanes")):
                groups[b] = 16*i+2*n
        for i in range(32):
            groups[self._select(i)] = i
        for reverse,passes in ((True,12),(False,6)):
            for _ in range(passes):
                for b in self.drivers:
                    j = self.levels[b]
                    if j not in CONTROLS or b in groups or j==16:
                        continue
                    neighbors = (t for t,pin in self.sinks[b]) if reverse else self.pins[b].values()
                    values = [groups[t] for t in neighbors if t in groups and self.levels[t]==j]
                    if values:
                        groups[b] = int(median(values))
        return groups

    def _lane(self,i):
        memory = [self.ids(f"payload[{x}]")[i] for x in range(32)]
        writes = [self.pins[b]["D"] for b in memory]
        reads = [b for k in range(2) for b in self.ids(f"sample_bit[{i}].data_bank[{k}].lanes")]
        store = self.ids("next_sample")[i]
        data = self.pins[store]["C"]
        reductions = [self.pins[data][key] for key in ("A","B")]
        prior = self.ids("prior")[i]
        merge = self.pins[prior]["D"]
        order = [self.ids("sampled")[i],self.pins[merge]["A"],merge,prior,
                 self.ids("write_data")[i],self.ids("rising")[i],self.ids("falling")[i],
                 self.ids("difference")[i],self.ids("presented")[i],store,data]
        for p in range(16):
            if p in (4,12):
                order.append(reductions[p//8])
            order.extend((writes[2*p],memory[2*p],reads[p],writes[2*p+1],memory[2*p+1]))
        return [b for b in order if b in self.drivers]

    def _positions(self):
        positions = {}
        for i,row in enumerate(DATA_LEVELS):
            order = self._lane(i)
            extras = [b for b in self.rows[row] if b not in order]
            x = 38
            for b in order+extras:
                positions[b] = x
                x += self.width[b]
                # The fifth controller bit may have its OR absorbed.
                if b==self.ids("falling")[i] and self.ids("difference")[i] not in self.drivers:
                    x += 6
        for j in CONTROLS:
            x = 38
            for b in sorted(self.rows[j],key=lambda b:self.slot.get(b,0)):
                positions[b] = x
                x += self.width[b]
        return positions

    def _refine(self,pos,towers,n):
        for j in CONTROLS:
            group = self.rows[j]
            ranks = {b:pos[b]+self.width[b]//2 for b in group}
            for _ in range(n):
                targets = {}
                for b in group:
                    near = [ranks[t] for t in self.pins[b].values() if t in ranks
                            and t not in self.clocks and len(self.sinks[t])<9]
                    near.extend(ranks[t] for t,k in self.sinks[b] if t in ranks)
                    vertical = [towers[t][0] for t in self.pins[b].values()
                                if t in towers and t not in self.clocks and len(self.sinks[t])<=8]
                    if b in towers:
                        vertical.append(towers[b][0])
                    targets[b] = mean(near+[ranks[b]]*2+vertical)
                x = 38
                for b in sorted(group,key=lambda b:(self.slot.get(b,0),targets[b])):
                    pos[b] = x
                    ranks[b] = x+self.width[b]//2
                    x += self.width[b]

    def _connect(self,pos):
        edges = defaultdict(lambda:defaultdict(list))
        for b,(gate,kind) in self.drivers.items():
            for pin,p in template(kind).pins.items():
                signal = b if pin in ("Q","Y") else self.pins[b][pin]
                edges[signal][self.levels[b]].append(End(pos[b]+p.x,True,signal==b,(b,pin)))
        for b,(key,i,x,drive) in self.ports.items():
            edges[b][self.levels[b]].append(End(x,False,drive,(key,i)))
        towers = {}
        occupied = defaultdict(set)
        levels = {}
        columns = range(40,40+6*216,6)
        for b,rows in edges.items():
            if sum(p.source for row in rows.values() for p in row)!=1:
                raise ValueError("capture signal needs one physical driver")
            if len(rows)>1:
                levels[b] = range(min(rows),max(rows)+1)
            elif sum(map(len,rows.values()))<2:
                raise ValueError("unconnected capture signal")
        for b,span in sorted(levels.items(),key=lambda row:(row[0] not in self.clocks,-len(row[1]),row[0])):
            rows = edges[b]
            xs = [p.x for row in rows.values() for p in row]
            target = 620 if b in self.clocks else median(xs)
            choices = [x for x in columns if all(x not in occupied[j] for j in span)
                       and min(abs(x-v) for v in xs)>=2]
            if not choices:
                raise ValueError("no isolated vertical column for capture signal")
            x = min(choices,key=lambda v:abs(v-target))
            for j in span:
                occupied[j].add(x)
            towers[b] = x,self.levels[b],min(span),max(span)
            for j,ends in rows.items():
                ends.append(End(x,False,j!=self.levels[b],(b,"tower"),True))
        tracks = defaultdict(list)
        for b,rows in edges.items():
            for j,ends in rows.items():
                xs = sorted(p.x for p in ends)
                if min(n-m for m,n in zip(xs,xs[1:]))<2:
                    raise ValueError("adjacent input and delivery risers")
                tracks[j].append((xs[0],xs[-1],b,ends))

        rails = {}
        depth = 0
        for j,items in sorted(tracks.items()):
            used = []
            rails[j] = []
            for left,right,bit,ends in sorted(items):
                if bit in self.clocks:
                    continue
                number = next((i for i,last in enumerate(used) if left>=last+2),len(used))
                if number==len(used):
                    used.append(right)
                else:
                    used[number] = right
                rails[j].append((bit,number,ends))
            depth = max(depth,len(used))
        return edges,towers,rails,depth

    def positions(self):
        pos = self._positions()
        self._refine(pos,{},10)
        routed = self._connect(pos)
        for _ in range(3):
            self._refine(pos,routed[1],8)
            routed = self._connect(pos)
        return pos,routed
