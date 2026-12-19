"""Reduce shared routing demand by cutting the complete mapped connectivity graph."""

from collections import Counter, defaultdict
from math import gcd

from .partition_planner import PlanningError, signal_links


def maximum_prefixes(graph, tree, *, facade):
    """Count the terminals that each physical parent allocator will receive."""
    clusters, entity_leaf, _ = tree
    demand = [0] * len(clusters)
    for signal in graph.signals.values():
        driver = entity_leaf[signal.source.entity]
        sinks = {entity_leaf[endpoint.entity] for endpoint in signal.sinks}
        for source, sink in signal_links(driver, sinks, clusters):
            if clusters[source]["children"]:
                demand[source] += 1
            if clusters[sink]["children"]:
                demand[sink] += 1
    if facade:
        for entity in range(graph.cell_count, len(graph.entities)):
            parent = clusters[entity_leaf[entity]]["parent"]
            while parent is not None:
                demand[parent] += 2  # One child contact and one exterior contact.
                parent = clusters[parent]["parent"]
    return max(demand, default=0)


def _connections(graph):
    adjacent = [{} for _ in graph.entities]
    signal_bits = [set() for _ in graph.entities]
    populations = {}
    for bit in sorted(graph.signals):
        signal = graph.signals[bit]
        source = signal.source.entity
        entities = {source, *(sink.entity for sink in signal.sinks)}
        populations[bit] = len(entities)
        for entity in entities:
            signal_bits[entity].add(bit)
        # Limit the influence of broadcasts on spatial affinity. Every signal
        # still contributes to the boundary counts and physical routing plan.
        if 1 < len(entities) <= 64:
            weight = max(1, 16 // (len(entities) - 1))
            for neighbor in sorted(entities - {source}):
                adjacent[source][neighbor] = adjacent[source].get(neighbor, 0) + weight
                adjacent[neighbor][source] = adjacent[neighbor].get(source, 0) + weight
    return adjacent, signal_bits, populations


def _cut_tree(graph, connections, *, arity, cell_budget, boundary_budget, ports_at_root=False,
              port_budget=None):
    try:
        import kahip
    except ImportError as error:
        raise PlanningError("the default hierarchy exceeds the physical prefix budget; install kahip==3.30 to plan a bounded graph cut") from error

    adjacent, signal_bits, populations = connections
    clusters, entity_leaf = [], [-1] * len(graph.entities)

    def partition(members):
        if len(members) <= cell_budget:
            counts = Counter(bit for entity in members for bit in signal_bits[entity])
            boundary = sum(count < populations[bit] for bit, count in counts.items())
            if boundary <= boundary_budget:
                identity = len(clusters)
                for entity in members:
                    entity_leaf[entity] = identity
                clusters.append({"id": identity, "parent": None, "children": [], "level": 0,
                    "cell_ids": [entity for entity in members if entity < graph.cell_count],
                    "port_ids": [entity for entity in members if entity >= graph.cell_count]})
                return identity
            if len(members) == 1:
                raise PlanningError(f"entity {members[0]} needs {boundary} boundary terminals")
        indices = {entity: index for index, entity in enumerate(members)}
        offsets, neighbors, weights = [0], [], []
        for entity in members:
            for neighbor, weight in adjacent[entity].items():
                if neighbor in indices:
                    neighbors.append(indices[neighbor])
                    weights.append(weight)
            offsets.append(len(neighbors))
        parts = min(arity, len(members))
        groups = [[] for _ in range(parts)]
        if neighbors:
            # KaFFPa uses unit vertex weights and the symmetric edge weights
            # above. The fixed seed and sequential FAST mode keep cuts repeatable.
            _, labels = kahip.kaffpa([1] * len(members), offsets, weights, neighbors,
                                      parts, 0.03, True, 1, kahip.FAST)
            for entity, group in zip(members, labels, strict=True):
                groups[group].append(entity)
        if sum(bool(group) for group in groups) < 2:
            # An edgeless or undivided subgraph still needs to make progress.
            groups = [members[index * len(members) // parts:(index + 1) * len(members) // parts]
                      for index in range(parts)]
        children = [partition(group) for group in groups if group]
        identity = len(clusters)
        for child in children:
            clusters[child]["parent"] = identity
        clusters.append({"id": identity, "parent": None, "children": children,
            "level": 1 + max(clusters[child]["level"] for child in children),
            "cell_ids": [], "port_ids": []})
        return identity

    members = list(range(graph.cell_count if ports_at_root else len(graph.entities)))
    root = partition(members) if members else None
    if ports_at_root:
        ports = []
        group_size = min(cell_budget, boundary_budget) if port_budget is None else port_budget
        for start in range(graph.cell_count, len(graph.entities), group_size):
            identity = len(clusters)
            members = list(range(start, min(len(graph.entities), start + group_size)))
            clusters.append({"id": identity, "parent": None, "children": [], "level": 0,
                             "cell_ids": [], "port_ids": members})
            for entity in members:
                entity_leaf[entity] = identity
            ports.append(identity)

        def join(children):
            if len(children) == 1:
                return children[0]
            identity = len(clusters)
            for child in children:
                clusters[child]["parent"] = identity
            clusters.append({"id": identity, "parent": None, "children": children,
                "level": 1 + max(clusters[child]["level"] for child in children),
                "cell_ids": [], "port_ids": []})
            return identity

        while len(ports) > arity - (root is not None):
            ports = [join(ports[index:index + arity]) for index in range(0, len(ports), arity)]
        root = join(([root] if root is not None else []) + ports)
    return clusters, entity_leaf, root


def _exact_bank_assignment(counts, order, limit, bank_count):
    """Try each distinct bank load at a depth, backtracking without recursion."""
    assigned = [-1] * len(counts)
    loads = [0] * bank_count
    remaining = [0] * (len(order) + 1)
    units = [0] * (len(order) + 1)
    for depth in reversed(range(len(order))):
        size = counts[order[depth]]
        remaining[depth] = remaining[depth + 1] + size
        units[depth] = gcd(units[depth + 1], size)
    # A sorted set of bank loads has the same completions under any permutation.
    visited = set()
    choices = []
    depth = 0
    while depth < len(order):
        index = order[depth]
        if len(choices) == depth:
            # Banks with identical free space are interchangeable at this depth.
            state = (depth, tuple(sorted(loads)))
            options = []
            if state not in visited:
                visited.add(state)
                unit = units[depth]
                usable = sum((limit - load) // unit for load in loads) * unit
                if usable >= remaining[depth]:
                    by_load = {load: bank for bank, load in enumerate(loads) if load + counts[index] <= limit}
                    options = [by_load[load] for load in sorted(by_load, reverse=True)]
            choices.append(iter(options))
        bank = next(choices[depth], None)
        if bank is None:
            choices.pop()
            if depth == 0:
                return None
            depth -= 1
            previous = order[depth]
            loads[assigned[previous]] -= counts[previous]
        else:
            assigned[index] = bank
            loads[bank] += counts[index]
            depth += 1
    return assigned, loads


def pack_prefix_domains(counts, limit, banks=1):
    """Use the fewest whole-domain banks allowed. None requests automatic sizing."""
    counts = tuple(counts)
    if (type(limit) is not int or limit < 1 or (banks is not None and (type(banks) is not int or banks < 1))
            or (banks != 1 and limit > 4096)
            or any(type(count) is not int or not 0 < count <= limit for count in counts)):
        raise PlanningError("prefix banks require positive bounded whole-domain loads")
    total = sum(counts)
    if total <= limit:
        return [0] * len(counts), [total]
    order = sorted(range(len(counts)), key=lambda i: (-counts[i], i))
    # An indivisible domain granularity can leave unusable space in every bank.
    usable = limit - limit % gcd(*counts)
    first = (total + usable - 1) // usable
    for size in set(counts):
        slots = limit // size
        at_least_size = sum(count >= size for count in counts)
        first = max(first, (at_least_size + slots - 1) // slots)
    last = len(counts) if banks is None else min(banks, len(counts))
    for bank_count in range(first, last + 1):
        assignments, loads = [0] * len(counts), [0] * bank_count
        for index in order:
            bank = min(range(bank_count), key=lambda b: (loads[b], b))
            assignments[index] = bank
            loads[bank] += counts[index]
        if max(loads) <= limit:
            return assignments, loads
        if bank_count == 2:
            # Preserve the exact partition used by qualified two-bank layouts.
            reachable = {0: ()}
            for index, count in enumerate(counts):
                for occupied, selected in tuple(reachable.items()):
                    if occupied + count <= limit and occupied + count not in reachable:
                        reachable[occupied + count] = (*selected, index)
            candidates = [occupied for occupied in reachable if total - limit <= occupied <= limit]
            if candidates:
                selected = set(reachable[min(candidates, key=lambda used: (abs(total - 2 * used), used))])
                assignments = [int(index not in selected) for index in range(len(counts))]
                loads = [sum(count for count, bank in zip(counts, assignments) if bank == b) for b in range(2)]
                return assignments, loads
        else:
            exact = _exact_bank_assignment(counts, order, limit, bank_count)
            if exact is not None:
                return exact
    raise PlanningError("complete routing domains exceed the physical prefix banks")


def prefix_allocation(plan, *, limit, banks, facade):
    """Recount domain terminals and original-I/O delivery ends, without trusting summaries."""
    domains, port_counts = defaultdict(list), Counter()
    for domain in plan["routing_domains"]:
        domains[domain["cluster_id"]].append(domain)
    if facade:
        for entity in plan["entities"]:
            if entity["kind"] == "port":
                parent = plan["clusters"][plan["entity_leaf"][entity["id"]]]["parent"]
                while parent is not None:
                    port_counts[parent] += 1
                    parent = plan["clusters"][parent]["parent"]
    port_limit = plan["budgets"]["routing_terminals_per_domain"] // 2
    parents = []
    for cluster in plan["clusters"]:
        cid = cluster["id"]
        if not cluster["children"]:
            continue
        facade_counts = [2 * min(port_limit, port_counts[cid] - offset)
                         for offset in range(0, port_counts[cid], port_limit)]
        counts = [domain["terminal_count"] for domain in domains[cid]] + facade_counts
        assigned, loads = pack_prefix_domains(counts, limit, banks)
        parents.append({"cluster_id": cid,
            "domain_banks": [[domain["id"] for domain, bank in zip(domains[cid], assigned) if bank == index]
                             for index in range(len(loads))],
            "facade_banks": assigned[len(domains[cid]):], "terminal_counts": loads})
    maximum = banks if banks is not None else max(2, max((len(row["terminal_counts"]) for row in parents), default=1))
    return {"terminals_per_bank": limit, "maximum_banks": maximum, "facade": facade, "parents": parents}


def _tree_bank_count(graph, tree, *, domain_budget, limit, facade, banks):
    clusters, entity_leaf, _ = tree
    loads, port_counts = defaultdict(list), Counter()
    for signal in graph.signals.values():
        counts = Counter()
        for source, sink in signal_links(entity_leaf[signal.source.entity],
                {entity_leaf[endpoint.entity] for endpoint in signal.sinks}, clusters):
            for cid in (source, sink):
                if clusters[cid]["children"]:
                    counts[cid] += 1
        for cid, count in counts.items():
            if not loads[cid] or loads[cid][-1] + count > domain_budget:
                loads[cid].append(0)
            loads[cid][-1] += count
    if facade:
        for entity in range(graph.cell_count, len(graph.entities)):
            parent = clusters[entity_leaf[entity]]["parent"]
            while parent is not None:
                port_counts[parent] += 1
                parent = clusters[parent]["parent"]
    maximum = 1
    for cid in set(loads) | set(port_counts):
        count, port_limit = port_counts[cid], domain_budget // 2
        try:
            _, bank_loads = pack_prefix_domains(loads[cid] + [2 * min(port_limit, count - offset)
                                for offset in range(0, count, port_limit)], limit, banks)
        except PlanningError:
            return None
        maximum = max(maximum, len(bank_loads))
    return maximum


def fit_parent_prefixes(graph, tree, *, cell_budget, boundary_budget, arity, limit, facade,
                        ports_at_root=False, prefix_banks=1, domain_budget=256, port_budget=None):
    # Each signal-tree branch uses a subset of the original source/sink leaves.
    # A parent uses at most one terminal per incident tree edge of each signal.
    # This cheap bound lets small fixtures retain their original plan directly.
    upper_bound = sum(min(arity + 1, 1 + len(signal.sinks)) for signal in graph.signals.values())
    if facade:
        upper_bound += 2 * (len(graph.entities) - graph.cell_count)
    if upper_bound <= limit:
        return tree
    baseline = maximum_prefixes(graph, tree, facade=facade)
    if baseline <= limit:
        return tree
    connections = _connections(graph)
    candidates = [(baseline, tree)]
    counts = {"affinity": baseline}
    for branching in dict.fromkeys((arity, 2)):
        candidate = _cut_tree(graph, connections, arity=branching,
                              cell_budget=cell_budget, boundary_budget=boundary_budget,
                              ports_at_root=ports_at_root, port_budget=port_budget)
        count = maximum_prefixes(graph, candidate, facade=facade)
        if count <= limit:
            return candidate
        counts[f"cut-{branching}"] = count
        candidates.append((count, candidate))

    # Keep the first successful two-bank layout in its original selection order.
    if prefix_banks != 1:
        for count, candidate in candidates:
            if count <= 2 * limit and _tree_bank_count(graph, candidate, domain_budget=domain_budget,
                    limit=limit, facade=facade, banks=2) is not None:
                return candidate

    # Large parents can require additional real banks. Start with the smallest
    # lower bound and compare complete-domain packing only when it can improve.
    if prefix_banks is None or prefix_banks > 2:
        best_tree, best_banks = None, prefix_banks
        for count, candidate in sorted(candidates, key=lambda item: item[0]):
            maximum = best_banks - 1 if best_tree is not None else best_banks
            if maximum is not None and count > maximum * limit:
                break
            needed = _tree_bank_count(graph, candidate, domain_budget=domain_budget,
                                      limit=limit, facade=facade, banks=maximum)
            if needed is not None:
                best_tree, best_banks = candidate, needed
        if best_tree is not None:
            return best_tree
    raise PlanningError(f"no candidate hierarchy fits {limit} shared parent terminals: {counts}")
