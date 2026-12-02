"""Reduce shared routing demand by cutting the complete mapped connectivity graph."""

from collections import Counter, defaultdict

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


def _cut_tree(graph, connections, *, arity, cell_budget, boundary_budget, ports_at_root=False):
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
        for start in range(graph.cell_count, len(graph.entities), min(cell_budget, boundary_budget)):
            identity = len(clusters)
            members = list(range(start, min(len(graph.entities), start + min(cell_budget, boundary_budget))))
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


def pack_prefix_domains(counts, limit, banks=1):
    """Keep every complete domain in one real, independently bounded prefix bank."""
    counts = tuple(counts)
    if (type(limit) is not int or limit < 1 or type(banks) is not int or banks not in (1, 2)
            or (banks > 1 and limit > 4096)
            or any(type(count) is not int or not 0 < count <= limit for count in counts)):
        raise PlanningError("prefix banks require positive bounded whole-domain loads")
    if sum(counts) <= limit:
        return [0] * len(counts), [sum(counts)]
    if banks == 1 or sum(counts) > banks * limit:
        raise PlanningError("complete routing domains exceed the physical prefix banks")
    assignments, loads = [0] * len(counts), [0, 0]
    for index in sorted(range(len(counts)), key=lambda index: (-counts[index], index)):
        bank = min(range(banks), key=lambda bank: (loads[bank], bank))
        assignments[index] = bank
        loads[bank] += counts[index]
    if max(loads) > limit:
        # Exact bounded subset packing avoids rejecting an otherwise placeable
        # pair. The table has at most `limit + 1` entries, independent of graph size.
        reachable = {0: ()}
        for index, count in enumerate(counts):
            for total, selected in tuple(reachable.items()):
                if total + count <= limit and total + count not in reachable:
                    reachable[total + count] = (*selected, index)
        candidates = [total for total in reachable if sum(counts) - limit <= total <= limit]
        if not candidates:
            raise PlanningError("whole routing domains cannot fit in the physical prefix banks")
        selected = set(reachable[min(candidates, key=lambda total: (abs(sum(counts) - 2 * total), total))])
        assignments = [int(index not in selected) for index in range(len(counts))]
        loads = [sum(count for count, bank in zip(counts, assignments) if bank == index) for index in range(banks)]
    return assignments, loads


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
    return {"terminals_per_bank": limit, "maximum_banks": banks, "facade": facade, "parents": parents}


def _bankable(graph, tree, *, domain_budget, limit, facade, banks):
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
    for cid in set(loads) | set(port_counts):
        count, port_limit = port_counts[cid], domain_budget // 2
        try:
            pack_prefix_domains(loads[cid] + [2 * min(port_limit, count - offset)
                                for offset in range(0, count, port_limit)], limit, banks)
        except PlanningError:
            return False
    return True


def fit_parent_prefixes(graph, tree, *, cell_budget, boundary_budget, arity, limit, facade,
                        ports_at_root=False, prefix_banks=1, domain_budget=256):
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
    counts = {"affinity": baseline}
    banked = tree if prefix_banks > 1 and _bankable(graph, tree, domain_budget=domain_budget,
        limit=limit, facade=facade, banks=prefix_banks) else None
    for branching in dict.fromkeys((arity, 2)):
        candidate = _cut_tree(graph, connections, arity=branching,
                              cell_budget=cell_budget, boundary_budget=boundary_budget,
                              ports_at_root=ports_at_root)
        count = maximum_prefixes(graph, candidate, facade=facade)
        if count <= limit:
            return candidate
        counts[f"cut-{branching}"] = count
        if banked is None and prefix_banks > 1 and _bankable(graph, candidate,
                domain_budget=domain_budget, limit=limit, facade=facade, banks=prefix_banks):
            banked = candidate
    if banked is not None:
        return banked
    raise PlanningError(f"no candidate hierarchy fits {limit} shared parent terminals: {counts}")
