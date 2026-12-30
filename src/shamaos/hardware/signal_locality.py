"""Shorten real paths in an existing bounded circuit tree.

For a signal, the wire up from a subtree is present exactly when that
subtree contains at least one, but not every, endpoint. Moving one gate
therefore changes only two paths ending at their common ancestor. Preserve
ports, net identities, clocks and branching. The ordinary planner rebuilds
and audits the actual directed routes after choosing the tree.
"""
from __future__ import annotations

from collections import Counter
from functools import lru_cache


def refine(tree, incidence, population, *, cell_count, cell_budget, boundary_budget, sweeps=2):
    clusters, assignment, root = tree
    assignment = assignment.copy()
    members = [set(c["cell_ids"]) for c in clusters]
    counts = [Counter() for _ in clusters]
    boundary = [0]*len(clusters)
    paths = {}

    def visit(i, ancestors):
        node = clusters[i]
        if node["children"]:
            for child in node["children"]:
                visit(child, (i,*ancestors))
                counts[i].update(counts[child])
        else:
            paths[i] = (i,*ancestors)
            for entity in (*node["cell_ids"], *node["port_ids"]):
                counts[i].update(incidence[entity])
        boundary[i] = sum(n < population[b] for b,n in counts[i].items())
    visit(root, ())

    # A broadcast with hundreds of receivers must count in each cut but
    # must not make every register a candidate for every other register.
    peers = [[] if n <= 16 else None for n in population]
    for entity in range(cell_count):
        for b in incidence[entity]:
            if peers[b] is not None:
                peers[b].append(entity)

    @lru_cache(maxsize=16384)
    def split(a,b):
        left,right = paths[a],paths[b]
        common = 1
        while left[-common-1] == right[-common-1]:
            common += 1
        return left[:-common],right[:-common]

    def change(cut, bits, sign):
        total = weighted = first = 0
        for i in cut:
            row = counts[i]
            delta = 0
            for b in bits:
                n = row[b]
                if sign == 1:
                    delta += (n == 0) - (n+1 == population[b])
                else:
                    delta += (n == population[b]) - (n == 1)
            total += delta
            weighted += (2+clusters[i]["level"])*delta
            if i == cut[0]:
                first = delta
        return first, total, weighted

    def attempt(entity):
        here = assignment[entity]
        bits = incidence[entity]
        neighbors = Counter()
        for b in bits:
            if peers[b] is not None:
                for other in peers[b]:
                    there = assignment[other]
                    if there != here:
                        neighbors[there] += 256//(population[b]-1)
        if not neighbors:
            return False
        winner = rank = None
        for there in sorted(neighbors,key=lambda i:(-neighbors[i],i))[:4]:
            left,right = split(here,there)
            # Near-full groups can still trade gates. Test only peers
            # with a connection back across this exact boundary.
            back = set()
            if len(members[there]) == cell_budget or len(members[here]) == 1:
                for b in counts[here]:
                    if b not in counts[there] or peers[b] is None:
                        continue
                    for other in peers[b]:
                        if assignment[other] == there:
                            back.add(other)
                options = sorted(back, key=lambda i:(-sum(b in counts[here] for b in incidence[i]),i))[:3]
            else:
                options = [None]
            for other in options:
                added = incidence[other] if other is not None else ()
                outgoing = tuple(b for b in bits if b not in added)
                incoming = tuple(b for b in added if b not in bits)
                a,t,s = change(left,outgoing,-1)
                b,u,r = change(right,outgoing,1)
                if incoming:
                    c,v,q = change(left,incoming,1)
                    d,w,p = change(right,incoming,-1)
                    a += c
                    b += d
                    t += v+w
                    s += q+p
                # Moving a leaf crossing up the tree can remove two
                # parent pins. Count both load and path length explicitly.
                links = t+u
                pins = 2*links-a-b
                if (links >= 0 or pins > 0 or s+r > 0 or
                        boundary[here]+a > boundary_budget or boundary[there]+b > boundary_budget):
                    continue
                score = (s+r, pins, links, max(boundary[here]+a,boundary[there]+b), there)
                if rank is None or score < rank:
                    rank = score
                    winner = there,other,left,right,outgoing,incoming,a,b
        if winner is None:
            return False
        there,other,left,right,outgoing,incoming,a,b = winner
        members[here].remove(entity)
        members[there].add(entity)
        assignment[entity] = there
        if other is not None:
            members[there].remove(other)
            members[here].add(other)
            assignment[other] = here
        boundary[here] += a
        boundary[there] += b
        for cut,removed,added in ((left,outgoing,incoming),(right,incoming,outgoing)):
            for i in cut:
                row = counts[i]
                for b in removed:
                    row[b] -= 1
                    if not row[b]:
                        del row[b]
                row.update(added)
        return True

    any_move = False
    for turn in range(sweeps):
        order = range(cell_count)
        changed = sum(attempt(gate) for gate in (reversed(order) if turn%2 else order))
        if not changed:
            break
        any_move = True
    if not any_move:
        return tree
    return [dict(c,cell_ids=sorted(members[i])) for i,c in enumerate(clusters)], assignment, root
