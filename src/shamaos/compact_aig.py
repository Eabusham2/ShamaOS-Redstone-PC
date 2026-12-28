"""Optional local polarity folds for mapped filesystem and assembler modules.

Each rewrite consumes private wires with exactly one *pin* as their load.
The replacement drives the original result bit and reuses every boundary
input once. This preserves fanout even for reconvergent logic. The maximum
native gate delay of a substituted path never increases (AND 5, NAND/NOR 3,
NOT 2 redstone ticks). Routing and register hold times need separate checks.
"""
from __future__ import annotations

from collections import Counter
import re


_GATES = {g: g for g in ('AND', 'NAND', 'NOR', 'NOT', 'BUF')}
_GATES.update({f'$_{g}_': g for g in tuple(_GATES)})
_INVERT_OUTPUT = {'AND': 'NAND', 'NAND': 'AND'}
_INVERT_INPUTS = {'AND': 'NOR', 'NOR': 'AND'}
_CONTROL = re.compile(r'boot|startup|reset|clock|clk|(?:^|[^a-z0-9])'
                      r'(?:[ans]?rstn?[0-9]*|power|step|por)(?:$|[^a-z0-9])', re.I)
_KEEP_MODULE = {'keep', 'keep_hierarchy', 'dont_touch', 'blackbox', 'whitebox'}
_LITERALS = ('0', '1', 'x', 'z')


def _protected(record):
    # Unknown attributes may carry constraints or initialization information.
    return any(key != 'src' for key in record.get('attributes', ()))


def _inputs(cell):
    return tuple(bits[0] for pin, bits in sorted(cell['connections'].items()) if pin != 'Y')


def _graph(module, *, data=False):
    if data:
        from .hardware.logic import normalize_cell_type, template_for
        from .hardware.register_timing import _GATE
    cells = module['cells']
    drivers, loads, kinds = {}, Counter(), {}
    exposed, controls, roots, frozen = set(), set(), set(), set()
    keep_module = not _KEEP_MODULE.isdisjoint(module.get('attributes', {}))

    def connect(bits, owner, drives):
        if not isinstance(bits, list):
            raise ValueError('expected a mapped pin vector')
        for bit in bits:
            if not drives and bit in _LITERALS:
                continue
            if type(bit) is not int or bit < 0:
                raise ValueError('invalid mapped bit identity')
            if drives:
                if bit in drivers:
                    raise ValueError(f'multiple drivers for signal {bit}')
                drivers[bit] = owner
            else:
                loads[bit] += 1

    for name, port in module['ports'].items():
        if port['direction'] not in ('input', 'output'):
            raise ValueError('expected unidirectional mapped ports')
        connect(port['bits'], None, port['direction'] == 'input')
        exposed.update(port['bits'])
        if _CONTROL.search(name):
            controls.update(b for b in port['bits'] if type(b) is int)
    guarded = set()
    for name, net in module.get('netnames', {}).items():
        if not net.get('hide_name', name.startswith('$')):
            exposed.update(net['bits'])
        if _protected(net):
            guarded.update(net['bits'])
        if _CONTROL.search(name):
            controls.update(b for b in net['bits'] if type(b) is int)

    for name, cell in cells.items():
        pins = cell['connections']
        directions = cell.get('port_directions', {})
        raw = cell['type'].lstrip('\\')
        kind = _GATES.get(raw)
        if data:
            # Trace *every* input of selectors and compound cells when
            # protecting clock/reset cones. Guards remain opaque boundaries.
            kind = normalize_cell_type(raw)
            if kind not in _GATE or kind in ('WRITE_GUARD', 'CLOCK_OR'):
                kind = None
        if kind:
            expected = (template_for(kind).pins if data else
                        ('A', 'Y') if kind in ('NOT', 'BUF') else ('A', 'B', 'Y'))
            if (set(pins) != set(expected) or set(directions) - pins.keys() or
                    any(len(bits) != 1 for bits in pins.values()) or
                    any(value != ('output' if pin == 'Y' else 'input')
                        for pin, value in directions.items())):
                raise ValueError(f'invalid scalar gate {name}')
            kinds[name] = kind
            output = pins['Y'][0]
            if (not cell.get('hide_name', name.startswith('$')) or cell.get('parameters')
                    or _protected(cell) or output in guarded or keep_module):
                frozen.add(name)
            if _CONTROL.search(name):
                controls.add(output)
        # Opaque cells are boundaries. Only the D input of a plain register
        # may have its combinational cone optimized. Keep all clock, enable,
        # reset, guard, startup and unknown macro input cones intact.
        plain_ff = raw == 'DFF' or raw.startswith(('$_DFF_', '$_SDFF_', '$_DFFE_', '$_SDFFE_', '$_SDFFCE_'))
        startup = not kind and (_CONTROL.search(name) or _CONTROL.search(raw)
                                or any(b in controls for b in pins.get('Q', ())))
        for pin, bits in pins.items():
            direction = directions.get(pin, 'output' if pin in ('Y', 'Q') else 'input')
            if direction not in ('input', 'output'):
                raise ValueError(f'ambiguous direction on {name}.{pin}')
            drives = direction == 'output'
            connect(bits, name if kind else None, drives)
            if drives and not kind and (startup or _CONTROL.search(pin)):
                controls.update(bits)
            if not drives and not kind and (not plain_ff or pin != 'D' or startup):
                roots.update(b for b in bits if type(b) is int)
    if loads.keys() - drivers.keys():
        raise ValueError('undriven mapped signal')

    # Explicit DFS avoids recursion limits on long arithmetic paths. Walk
    # through kept/public gates as well, since they can sit on control cones.
    order, visiting, done = [], set(), set()
    for first in kinds:
        if first in done:
            continue
        stack = [(first, False)]
        while stack:
            name, ready = stack.pop()
            if name in done:
                continue
            if ready:
                visiting.remove(name)
                order.append(name)
                done.add(name)
            else:
                if name in visiting:
                    raise ValueError('combinational loop in mapped gates')
                visiting.add(name)
                stack.append((name, True))
                for bit in _inputs(cells[name]):
                    source = drivers.get(bit)
                    if source is not None and source not in done:
                        stack.append((source, False))

    roots.update(controls)
    for name in reversed(order):
        if cells[name]['connections']['Y'][0] in roots:
            frozen.add(name)
            roots.update(_inputs(cells[name]))
    for name in order:
        if any(bit in controls for bit in _inputs(cells[name])):
            controls.add(cells[name]['connections']['Y'][0])
            frozen.add(name)
    # Retain only exclusive, deletable drivers for pattern matching.
    for bit, name in drivers.items():
        if name in frozen or bit in exposed or loads[bit] != 1:
            drivers[bit] = None
    return order, kinds, drivers, frozen


def compact_aig(module: dict) -> tuple[dict, dict[str, int]]:
    """Return a new mapped Yosys module and integer rewrite counts.

    The input is never changed. Unmodified JSON records are shared to keep
    memory bounded on large maps. Callers should treat them as immutable.
    """
    order, kinds, drivers, frozen = _graph(module)
    cells = module['cells'].copy()
    removed = set()
    counts = dict(cells_before=len(cells), and_not_to_nand=0, nand_not_to_and=0,
                  inverted_and_to_nor=0, inverted_nor_to_and=0)

    def replace(name, kind, left, right, consumed):
        old = cells[name]
        pins = {'A': [left], 'B': [right], 'Y': old['connections']['Y']}
        new_type = f'$_{kind}_' if old['type'].lstrip('\\').startswith('$_') else kind
        cells[name] = dict(old, type=new_type, connections=pins,
                           port_directions={'A': 'input', 'B': 'input', 'Y': 'output'})
        kinds[name] = kind
        for inner in consumed:
            removed.add(cells.pop(inner)['connections']['Y'][0])
            del kinds[inner]

    def fold_inputs(name):
        while kinds.get(name) in _INVERT_INPUTS:
            left, right = (drivers.get(b) for b in _inputs(cells[name]))
            if kinds.get(left) != 'NOT' or kinds.get(right) != 'NOT':
                return
            kind = kinds[name]
            replace(name, _INVERT_INPUTS[kind], cells[left]['connections']['A'][0],
                    cells[right]['connections']['A'][0], (left, right))
            counts['inverted_and_to_nor' if kind == 'AND' else 'inverted_nor_to_and'] += 1

    # Prefer saving two input inverters to saving only one output inverter.
    # The second traversal can expose another input pair after NOT(NAND).
    for name in order:
        if name not in frozen:
            fold_inputs(name)
    for name in order:
        if name in frozen or kinds.get(name) != 'NOT':
            continue
        source = drivers.get(cells[name]['connections']['A'][0])
        kind = kinds.get(source)
        if kind in _INVERT_OUTPUT:
            replace(name, _INVERT_OUTPUT[kind], *_inputs(cells[source]), (source,))
            counts['and_not_to_nand' if kind == 'AND' else 'nand_not_to_and'] += 1
            fold_inputs(name)

    return _finish(module, cells, removed, counts)


def _finish(module, cells, removed, counts):
    result = dict(module, cells=cells)
    dropped = 0
    if 'netnames' in module:
        # A hidden alias can span several bits. Drop the whole private name
        # rather than renumber any surviving lane of a vector.
        aliases = module['netnames']
        result['netnames'] = {key: net for key, net in aliases.items()
                              if removed.isdisjoint(net['bits'])}
        dropped = len(aliases) - len(result['netnames'])
    counts.update(cells_after=len(cells), removed_cells=len(removed), removed_netnames=dropped)
    return result, counts
