"""Reject structural feedback before any physical partition placement.

The same check runs again on routed transfer graphs and actual pin delays.
Here a vertex is a pin or gate. A register D to Q path is never an edge.
"""
from __future__ import annotations

from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from .hardware.logic import template_for
from .hardware.partition_planner import Graph, load_mapped_module
from .hardware.bus_isolation import request_isolation


def transfers(graph):
    """List input pins that can affect each output without a clock edge."""
    order = TopologicalSorter()
    origins = []
    dependencies = [0]*len(graph.entities)
    clocked = set()
    for entity in graph.entities:
        i = entity["id"]
        if entity["kind"]=="cell":
            if template_for(entity["cell_type"]).edge_triggered:
                clocked.add(i)
        elif entity["direction"]=="input":
            dependencies[i] = 1 << len(origins)
            origins.append((entity["port_name"],entity["port_index"]))
    targets = defaultdict(list)
    for signal in graph.signals.values():
        for endpoint in signal.sinks:
            if endpoint.entity not in clocked:
                order.add(endpoint.entity,signal.source.entity)
                targets[signal.source.entity].append(endpoint.entity)
    for source in order.static_order():
        for sink in targets[source]:
            dependencies[sink] |= dependencies[source]
    for e in graph.entities:
        if e["kind"]=="port" and e["direction"]=="output":
            bits = dependencies[e["id"]]
            while bits:
                index = (bits & -bits).bit_length()-1
                yield origins[index], (e["port_name"],e["port_index"])
                bits &= bits-1


def _register_paths():
    """Use the bank's own exact transfer model, including all bypasses."""
    from .hardware.register_partition import place_register_bank
    from .through_timing import _network

    inputs,outputs,joins = defaultdict(set),set(),TopologicalSorter()
    def connect(a,b,ticks,internal):
        if a[1] is not None:
            inputs[a].add(a[1:])
        if b[1] is not None:
            outputs.add(b)
        joins.add(b,a)
        edges[a].append(b)
    edges = defaultdict(list)
    _network(connect,"u_registers",place_register_bank().register_timing())
    for start in joins.static_order():
        for end in edges[start]:
            inputs[end].update(inputs[start])
    for end in sorted(outputs):
        for source in sorted(inputs[end]):
            yield source,end[1:]


def _stack_paths(pins):
    # The decoder selects the stored word directly. The locked write
    # path is a storage boundary, with separate setup and hold checks.
    for i in range(len(pins["row_address"])):
        for j in range(len(pins["selected_word"])):
            yield ("row_address",i), ("selected_word",j)


def verify_shell(artifacts, shell, *, compounds=False):
    """Audit the production shell's data paths, before long placement jobs."""
    module,_ = load_mapped_module(shell,"shama_soc")
    catalog = {name:(top,path) for name,top,path in artifacts}
    order = TopologicalSorter()
    names = defaultdict(list)
    entries = 0
    for full,cell in module["cells"].items():
        name = full.lstrip("\\")
        pins = cell["connections"]
        kind = cell["type"].lstrip("\\")
        if name in ("u_clock_control","u_panel_pulse"):
            # Generated clock domains and acknowledged pulse storage
            # have their own phase checks in the bound shell.
            continue
        if name not in catalog:
            template = template_for(kind)
            if not template.edge_triggered:
                for pin in pins.keys()-{"Q","Y"}:
                    for out in pins.keys() & {"Q","Y"}:
                        src,dst = pins[pin][0],pins[out][0]
                        if type(src) is int and type(dst) is int:
                            order.add(dst,src)
            continue
        top,path = catalog[name]
        if top!=kind:
            raise ValueError("mapped data dependency has an incorrect owner")
        if top=="shama_register_bank":
            arcs = _register_paths()
        elif top=="shama_stack_bank":
            arcs = _stack_paths(pins)
        else:
            if compounds and top in ("shama_cpu","shama_gpu"):
                path = path.with_suffix(".compounds.json")
            graph = Graph.read(path,top)
            if name=="u_cpu":
                request_isolation(graph)
            arcs = transfers(graph)
        for (a,i),(b,j) in arcs:
            src,dst = pins[a][i],pins[b][j]
            if type(src) is not int or type(dst) is not int:
                continue
            names[dst].append(f"{name}.{b}[{j}]")
            order.add(dst,src)
            entries += 1
    try:
        order.prepare()
    except CycleError as cycle:
        steps = [names[k][0] if names[k] else f"net {k}" for k in cycle.args[1]]
        raise ValueError("combinational loop through "+" -> ".join(steps[:20])) from cycle
    return dict(checked_transfers=entries,compound_gates=compounds)
