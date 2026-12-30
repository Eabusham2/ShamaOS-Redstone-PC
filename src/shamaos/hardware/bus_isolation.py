"""Reject combinational CPU bus feedback directly on the lowered gate map.

An instruction may decode a word or form write data from a response.
Its request, address, write select and byte enables must be independent
of both returned data and READY until a real register captures them.
"""
from collections import defaultdict, deque

from .logic import template_for
from .partition_planner import Graph


def request_isolation(graph):
    """Follow every connected input, including enables on masked logic."""
    inputs = {"mem_ready":1, "mem_rdata":32}
    outputs = {"mem_addr":32, "mem_valid":1, "mem_we":1, "mem_wstrb":4}
    terminals = {}
    registers = set()
    for node in graph.entities:
        if node["kind"] == "port":
            terminals[node["port_name"],node["port_index"],node["direction"]] = node["id"]
        elif template_for(node["cell_type"]).edge_triggered:
            registers.add(node["id"])
    def select(bank,direction):
        try:
            return {terminals[name,i,direction] for name,width in bank.items() for i in range(width)}
        except KeyError as missing:
            raise ValueError(f"missing CPU bus contact {missing}") from missing

    roots = select(inputs,"input")
    targets = select(outputs,"output")
    edges = defaultdict(list)
    for wire in graph.signals.values():
        for sink in wire.sinks:
            if sink.entity not in registers:
                edges[wire.source.entity].append(sink.entity)
    before = dict.fromkeys(roots)
    pending = deque(sorted(roots))
    while pending:
        source = pending.popleft()
        for sink in edges[source]:
            if sink in before:
                continue
            before[sink] = source
            if sink in targets:
                start = sink
                while before[start] is not None:
                    start = before[start]
                raise ValueError("combinational CPU request feedback from "
                                 + graph.entities[start]["name"] + " to " + graph.entities[sink]["name"])
            pending.append(sink)
    return dict(response_bits=len(roots),request_bits=len(targets),registers=len(registers))


def check_cpu_map(path):
    """Verify the selected contact path on new and cached CPU maps."""
    return request_isolation(Graph.read(path, "shama_cpu"))
