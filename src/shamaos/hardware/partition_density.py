"""Group a bounded netlist by the signals crossing each level of its tree."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import combinations


@dataclass(frozen=True)
class _Cost:
    links: int
    terminals: int
    peak: int
    depth: int

    def improves(self, other):
        return (self.depth <= other.depth and self.links <= other.links
                and self.terminals <= other.terminals
                and (self.links, self.terminals, self.peak) <
                    (other.links, other.terminals, other.peak))


def _incidence(graph):
    """Use one incidence per entity on a net, including tied input pins."""
    incidence = [[] for _ in graph.entities]
    population = []
    for signal in graph.signals.values():
        bit = len(population)
        source = incidence[signal.source.entity]
        source.append(bit)
        owners = 1
        for endpoint in signal.sinks:
            # Incidence is built in signal order. The last entry marks any
            # previous use by this same gate, even for nonconsecutive pins.
            seen = incidence[endpoint.entity]
            if not seen or seen[-1] != bit:
                seen.append(bit)
                owners += 1
        if owners > 1:
            population.append(owners)
        else:
            source.pop()
    return incidence, population


def _profile(tree, incidence, population, facade):
    """Count each edge of every signal's minimal tree, without routing it.

    A branch crosses the parent edge iff the node contains some, but
    not all, entities on that signal. A port needs an additional inward
    and outward contact at each parent between its leaf and the exterior.
    """
    clusters, _, root = tree
    links = terminals = peak = 0

    def visit(index):
        nonlocal links, terminals, peak
        node = clusters[index]
        children = node["children"]
        ports, demand = len(node["port_ids"]), 0
        inside = Counter()
        if children:
            for child in children:
                boundary, count = visit(child)
                ports += count
                demand += len(boundary)
                inside.update(boundary)
        else:
            for entity in (*node["cell_ids"], *node["port_ids"]):
                inside.update(incidence[entity])
        boundary = {bit: count for bit, count in inside.items() if count < population[bit]}
        links += len(boundary)
        if children:
            demand += len(boundary) + (2 * ports if facade else 0)
            terminals += demand
            peak = max(peak, demand)
        return boundary, ports

    visit(root)
    return _Cost(links, terminals, peak, clusters[root]["level"])


def _batches(nodes, coverage, population, capacity, *, boundary_budget=None):
    """Grow groups through a sparse frontier. All nets count against the cut.

    Limit neighborhood expansion on shared clocks and broadcasts. A net
    receives a bounded total pull regardless of the number of sinks.
    """
    owners = defaultdict(list)
    for i in nodes:
        for bit in coverage[i]:
            if len(owners[bit]) < 17:
                owners[bit].append(i)
    used = bytearray(len(nodes) if isinstance(nodes, range) else max(nodes, default=-1) + 1)
    seed = assigned = 0
    while assigned < len(nodes):
        members, frontier, strengths = [], [], Counter()
        inside = Counter()
        while len(members) < capacity and assigned < len(nodes):
            while frontier:
                score, i = heappop(frontier)
                if not used[i] and strengths[i] == -score:
                    break
            else:
                while used[nodes[seed]]:
                    seed += 1
                i = nodes[seed]
            # The first level has one vote per incident entity. Higher
            # levels use counts inherited from the contracted groups.
            incident = coverage[i]
            if boundary_budget is not None:
                projected = len(inside)
                for bit in incident:
                    if bit not in inside:
                        projected += 1
                    elif inside[bit] + 1 == population[bit]:
                        projected -= 1
                if projected > boundary_budget:
                    if not members:
                        return
                    break
            used[i] = 1
            assigned += 1
            members.append(i)
            inside.update(incident)
            for bit in incident:
                if inside[bit] == population[bit]:
                    del inside[bit]
                    continue
                neighbors = owners[bit]
                if not 2 <= len(neighbors) <= 16:
                    continue
                weight = 256 // (len(neighbors) - 1)
                for other in neighbors:
                    if not used[other]:
                        strengths[other] += weight
                        heappush(frontier, (-strengths[other], other))
        yield members, inside


def _root_subset(cells, clusters, coverage, population, arity, direct_bus=False):
    """Leave room beside one port group without burying every logic leaf.

    With four or five leaves under a four-way root, just one pair or
    triple has to share a parent. Each signal crossing that extra edge
    needs two contacts. Each port in the group also needs two contacts.
    Compare the actual cuts with the normal batch before moving a leaf.
    """
    if arity != 4 or len(cells) not in (4, 5):
        return None

    def cost(group):
        boundary = Counter()
        for i in group:
            boundary.update(coverage[i])
        links = sum(n < population[bit] for bit, n in boundary.items())
        return links, links + sum(len(clusters[i]["port_ids"]) for i in group)

    batch, _ = next(_batches(cells, coverage, population, arity))
    old = cost(batch)
    if direct_bus and len(cells) == 4:
        # A wide video bus can use a whole landing instead of two
        # competing stair fans. Keep its busiest leaf directly at root.
        widest = max(cells, key=lambda i: len(coverage[i]))
        others = tuple(i for i in cells if i != widest)
        if cost(others)[1] < old[1]:
            return others
    # At most ten subsets. Do not trade fewer wires for more terminals.
    choices = ((cost(group), group) for group in combinations(cells, len(cells) - 2))
    return min(((score, group) for score, group in choices
                if score < old and score[1] <= old[1]), default=(old, None))[1]


def _whole_cones(incidence, population, cell_count, cell_budget, boundary_budget):
    """Keep repeated independent operations and their registers in one leaf.

    Grow through exactly the same local nets as the sparse frontier. A
    broadcast does not merge every lane into a giant group. It still counts
    in the full cut. Stop early on the first component too large for a leaf.
    """
    roots = [-1]*cell_count
    def root(i):
        while roots[i] >= 0:
            if roots[roots[i]] >= 0:
                roots[i] = roots[roots[i]]
            i = roots[i]
        return i

    first = {}
    for i in range(cell_count):
        for bit in incidence[i]:
            if population[bit] > 16:
                continue
            a, b = root(first.setdefault(bit, i)), root(i)
            if a == b:
                continue
            if roots[a] > roots[b]:
                a, b = b, a
            roots[a] += roots[b]
            if -roots[a] > cell_budget:
                return None
            roots[b] = a
    cones = defaultdict(list)
    for i in range(cell_count):
        cones[root(i)].append(i)
    if len(cones) == cell_count:
        return None
    # Assign whole lanes to the least full leaf. Keep the original minimum
    # leaf count and break ties by entity identity in both passes.
    count = (cell_count+cell_budget-1)//cell_budget
    heap = [(0,i) for i in range(count)]
    batches = [[] for _ in range(count)]
    for lane in sorted(cones.values(),key=lambda g:(-len(g),g[0])):
        size,i = heappop(heap)
        size += len(lane)
        if size > cell_budget:
            return None
        batches[i].extend(lane)
        heappush(heap,(size,i))
    result = []
    for cells in batches:
        uses = Counter(b for i in cells for b in incidence[i])
        boundary = Counter({b:n for b,n in uses.items() if n < population[b]})
        if len(boundary) > boundary_budget:
            return None
        result.append((cells, boundary))
    return result


def _tree(incidence, population, *, cell_count, cell_budget, boundary_budget,
          arity, ports_at_root, port_budget, inline_ports=False, direct_bus=False,
          groups=None):
    """Coarsen actual remaining cuts after each level, keeping receivers intact."""
    clusters, coverage = [], {}
    leaves = [-1] * len(incidence)

    def add(cells, ports, children, boundary):
        index = len(clusters)
        for i in (*cells, *ports):
            leaves[i] = index
        for i in children:
            clusters[i]["parent"] = index
            del coverage[i]
        level = max((clusters[i]["level"] + 1 for i in children), default=0)
        clusters.append(dict(id=index, parent=None, children=children, level=level,
                             cell_ids=cells, port_ids=ports))
        coverage[index] = boundary
        return index

    # Do not leave a tiny spill group at the end of a wide datapath.
    # The hard cut and cell budgets still apply to each balanced group.
    if inline_ports and groups is None and cell_count > cell_budget:
        count = (cell_count+cell_budget-1)//cell_budget
        cell_budget = (cell_count+count-1)//count
    cells = []
    if groups is None:
        groups = _batches(range(cell_count), incidence, population, cell_budget,
                          boundary_budget=boundary_budget)
    for group, boundary in groups:
        cells.append(add(sorted(group), [], [], boundary))
    if leaves.count(-1) > len(leaves) - cell_count:
        return None

    # One remaining owner outside a native group can be its own port.
    # This includes a clock or enable driving several gates in that group.
    # Keep shared inputs and through signals on the ordinary shallow tree.
    anchors = {}
    if inline_ports or not ports_at_root:
        for i in cells:
            for bit,n in coverage[i].items():
                if population[bit] == (n+1 if inline_ports else 2):
                    anchors[bit] = i
    loose = []
    for port in range(cell_count, len(leaves)):
        bits = incidence[port]
        peer = anchors.get(bits[0]) if len(bits) == 1 else None
        if (peer is not None and len(clusters[peer]["port_ids"]) < port_budget
                and len(coverage[peer]) + len(clusters[peer]["port_ids"]) <= boundary_budget):
            clusters[peer]["port_ids"].append(port)
            leaves[port] = peer
            del coverage[peer][bits[0]]
        else:
            loose.append(port)

    pins = []
    for start in range(0, len(loose), port_budget):
        group = loose[start:start+port_budget]
        counts = Counter(bit for i in group for bit in incidence[i])
        boundary = Counter({b: n for b, n in counts.items() if n < population[b]})
        pins.append(add([], group, [], boundary))

    def reduce(nodes):
        result = []
        for children, boundary in _batches(nodes, coverage, population, arity):
            if len(children) == 1:
                result.append(children[0])
            else:
                result.append(add([], [], children, boundary))
        return result

    if ports_at_root:
        while len(pins) > arity - bool(cells):
            pins = reduce(pins)
        # Use spare root positions for logic. This can remove a whole
        # routing level without increasing the arity or moving any port down.
        if inline_ports and len(pins) == 1:
            subset = _root_subset(cells, clusters, coverage, population, arity, direct_bus)
            if subset:
                cells = reduce(subset) + [i for i in cells if i not in subset]
        while len(cells) > arity - len(pins):
            cells = reduce(cells)
    active = cells + pins
    while len(active) > 1:
        active = reduce(active)
    return clusters, leaves, active[0]


def choose_tree(graph, original, *, cell_budget, boundary_budget, domain_budget, arity,
                port_budget, ports_at_root, facade, shared_prefix_budget, prefix_banks, inline_ports=False,
                direct_bus=False, localize=False):
    """Prefer a shorter audited tree only when it fits the same prefix banks."""
    incidence, population = _incidence(graph)
    for inline in ((False,True) if inline_ports else (False,)):
        candidate = _tree(incidence,population,cell_count=graph.cell_count,cell_budget=cell_budget,
                          boundary_budget=boundary_budget,arity=arity,ports_at_root=ports_at_root,
                          port_budget=port_budget,inline_ports=inline,direct_bus=direct_bus)
        original = _prefer(graph,original,candidate,incidence,population,domain_budget=domain_budget,
                           facade=facade,shared_prefix_budget=shared_prefix_budget,prefix_banks=prefix_banks)
    if localize and graph.cell_count > cell_budget:
        from .signal_locality import refine
        if inline_ports:
            groups = _whole_cones(incidence, population, graph.cell_count, cell_budget, boundary_budget)
            if groups:
                whole = _tree(incidence, population, cell_count=graph.cell_count, cell_budget=cell_budget,
                              boundary_budget=boundary_budget, arity=arity, ports_at_root=ports_at_root,
                              port_budget=port_budget, inline_ports=True, direct_bus=direct_bus, groups=groups)
                original = _prefer(graph, original, whole, incidence, population, domain_budget=domain_budget,
                                   facade=facade, shared_prefix_budget=shared_prefix_budget,
                                   prefix_banks=prefix_banks, fewer_links=True)
        trial = refine(original, incidence, population, cell_count=graph.cell_count,
                       cell_budget=cell_budget, boundary_budget=boundary_budget)
        if trial is not original and _profile(trial,incidence,population,facade).peak <= _profile(
                original,incidence,population,facade).peak:
            original = _prefer(graph,original,trial,incidence,population,domain_budget=domain_budget,
                               facade=facade,shared_prefix_budget=shared_prefix_budget,prefix_banks=prefix_banks)
    return original


def _prefer(graph,original,candidate,incidence,population,*,domain_budget,facade,
            shared_prefix_budget,prefix_banks,fewer_links=False):
    if candidate is None:
        return original
    current = _profile(original, incidence, population, facade)
    trial = _profile(candidate, incidence, population, facade)
    del incidence, population
    if not trial.improves(current) or (fewer_links and (trial.links >= current.links or trial.peak > current.peak)):
        return original
    if shared_prefix_budget is not None and trial.peak > shared_prefix_budget:
        if prefix_banks == 1 or current.peak <= shared_prefix_budget:
            return original
        # Avoid reconstructing millions of directed paths when ordinary
        # least-loaded packing is guaranteed to fit. To overflow on a domain
        # of size d, every bank must already contain at least limit - d + 1.
        minimum = (current.peak + shared_prefix_budget - 1) // shared_prefix_budget
        if (domain_budget <= shared_prefix_budget
                and trial.peak < minimum * (shared_prefix_budget - domain_budget + 1) + domain_budget):
            return candidate
        from .partition_cuts import _tree_bank_count

        # An indivisible routing domain can require an additional bank
        # even with fewer total terminals. Recount the actual assignment.
        def banks(tree):
            return _tree_bank_count(graph, tree, domain_budget=domain_budget, limit=shared_prefix_budget,
                                    facade=facade, banks=prefix_banks)
        count = banks(candidate)
        if count is None:
            return original
        previous = banks(original)
        if previous is None or count > previous:
            return original
    return candidate
