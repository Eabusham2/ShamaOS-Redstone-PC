"""Exhaustive bit-parallel truth tables for the local AIG compactor."""
from collections import Counter
from copy import deepcopy
from functools import lru_cache
from itertools import product
import random

import pytest

from shamaos.compact_aig import compact_aig


def gate(kind, output, a, b=None):
    pins = {'A': [a], 'Y': [output]}
    if b is not None:
        pins['B'] = [b]
    return {'type': f'$_{kind}_', 'parameters': {}, 'attributes': {'src': 'fixture.sv:1'},
            'hide_name': 1, 'connections': pins,
            'port_directions': {p: 'output' if p == 'Y' else 'input' for p in pins}}


def module(*gates, outputs=(12,)):
    return {
        'attributes': {'top': '1', 'src': 'fixture.sv:1'},
        'ports': {'args': {'direction': 'input', 'bits': [2, 3, 4, 5]},
                  'result': {'direction': 'output', 'bits': list(outputs)}},
        'cells': {f"$g{g['connections']['Y'][0]}": g for g in gates},
        'netnames': {f"$bit{g['connections']['Y'][0]}": {
            'hide_name': 1, 'bits': g['connections']['Y'], 'attributes': {}} for g in gates},
    }


def truth_table(m):
    """Pack every input combination into an integer. Q is a free state bit."""
    gates = {}
    inputs = [b for p in m['ports'].values() if p['direction'] == 'input' for b in p['bits']]
    for c in m['cells'].values():
        pins = c['connections']
        if 'Q' in pins:
            inputs.extend(pins['Q'])
        else:
            gates[pins['Y'][0]] = c
    width = 1 << len(inputs)
    mask = (1 << width) - 1
    values = {'0': 0, '1': mask}
    for lane, bit in enumerate(inputs):
        values[bit] = sum(((i >> lane) & 1) << i for i in range(width))

    @lru_cache(None)
    def visit(bit):
        if bit in values:
            return values[bit], 0, 0
        cell = gates[bit]
        kind = cell['type'].strip('$_')
        pins = cell['connections']
        a, depth, delay = visit(pins['A'][0])
        if kind == 'NOT':
            return mask ^ a, depth+1, delay+2
        if kind == 'BUF':
            return a, depth+1, delay+1
        b, other, ticks = visit(pins['B'][0])
        result = {'AND': a & b, 'NOR': mask ^ (a | b), 'NAND': mask ^ (a & b)}[kind]
        return result, 1+max(depth, other), (5 if kind == 'AND' else 3)+max(delay, ticks)

    return {bit: visit(bit) for bit in (*values, *gates)}


def loads(m):
    counts = Counter(b for p in m['ports'].values() if p['direction'] == 'output' for b in p['bits'])
    for c in m['cells'].values():
        for pin, bits in c['connections'].items():
            if pin not in ('Y', 'Q'):
                counts.update(bits)
    return counts


def compare(m):
    original = deepcopy(m)
    result, report = compact_aig(m)
    assert m == original and result is not m and result['cells'] is not m['cells']
    assert result['ports'] == m['ports'] and result['attributes'] == m['attributes']
    assert report['cells_before'] == len(m['cells'])
    assert report['cells_after'] == len(result['cells'])
    assert report['removed_cells'] == len(m['cells']) - len(result['cells'])
    assert report['removed_netnames'] == len(m['netnames']) - len(result['netnames'])
    before, after = truth_table(m), truth_table(result)
    old_loads, new_loads = loads(m), loads(result)
    assert new_loads.keys() <= after.keys()
    for bit, (table, depth, ticks) in after.items():
        old_table, old_depth, old_ticks = before[bit]
        assert table == old_table and depth <= old_depth and ticks <= old_ticks
        assert old_loads[bit] == new_loads[bit]
    for name, c in result['cells'].items():
        old = m['cells'][name]
        assert c.get('attributes') == old.get('attributes')
        if 'Q' in c['connections']:
            assert c == old
        else:
            assert c['connections']['Y'] == old['connections']['Y']
    for name, net in result['netnames'].items():
        assert net == m['netnames'][name]
        assert all(bit in after for bit in net['bits'])
    again, second = compact_aig(result)
    assert again == result and second['removed_cells'] == 0
    return result, report


@pytest.mark.parametrize('source,sink', [('AND', 'NAND'), ('NAND', 'AND')])
def test_output_inverter_preserves_public_result_and_removes_private_aliases(source, sink):
    m = module(gate(source, 10, 2, 3), gate('NOT', 12, 10))
    m['netnames']['result'] = {'hide_name': 0, 'bits': [12], 'attributes': {}}
    m['netnames']['$temporary'] = {'hide_name': 1, 'bits': [10, 3], 'attributes': {}}
    new, counts = compare(m)
    assert new['cells'] == {'$g12': gate(sink, 12, 2, 3)}
    assert counts['removed_netnames'] == 2 and 'result' in new['netnames']


@pytest.mark.parametrize('root,outer,final,removed', [
    ('AND', False, 'NOR', 2), ('NOR', False, 'AND', 2),
    ('AND', True, 'NOT', 2), ('NOR', True, 'NAND', 3), ('NAND', True, 'NOR', 3),
])
def test_inverted_pair_and_cascading_polarities(root, outer, final, removed):
    cells = [gate('NOT', 10, 2), gate('NOT', 11, 3), gate(root, 12, 10, 11)]
    if outer:
        cells.append(gate('NOT', 13, 12))
    result, counts = compare(module(*reversed(cells), outputs=(12+outer,)))
    assert counts['removed_cells'] == removed
    assert result['cells'][f'$g{12+outer}']['type'] == f'$_{final}_'


def test_all_small_gate_compositions():
    for a, b, root, outer in product(('AND', 'NAND', 'NOR', 'NOT', 'BUF'), repeat=4):
        if root in ('NOT', 'BUF') or outer not in ('NOT', 'BUF'):
            continue
        compare(module(gate(a, 10, 2, None if a in ('NOT', 'BUF') else 3),
                       gate(b, 11, 4, None if b in ('NOT', 'BUF') else 5),
                       gate(root, 12, 10, 11), gate(outer, 13, 12), outputs=(13,)))


def test_random_reconvergent_logic_in_shuffled_cell_order():
    rng = random.Random(83291)
    saved = 0
    for _ in range(64):
        wires = [2, 3, 4, 5, '0', '1']
        cells = []
        for y in range(10, 74):
            kind = rng.choice(('AND', 'AND', 'NOT', 'NOT', 'NAND', 'NOR'))
            a = wires[-1] if rng.randrange(3) == 0 else rng.choice(wires)
            cells.append(gate(kind, y, a, None if kind == 'NOT' else rng.choice(wires)))
            wires.append(y)
        rng.shuffle(cells)
        m = module(*cells, outputs=(42, 57, 73))
        new, counts = compare(m)
        saved += counts['removed_cells']
        m['cells'] = dict(reversed(m['cells'].items()))
        assert compact_aig(m) == (new, counts)
    assert saved > 100


def test_shared_and_repeated_input_pins_must_not_duplicate_sources():
    for m in [
        module(gate('AND', 10, 2, 3), gate('NOT', 12, 10), gate('BUF', 13, 10), outputs=(12, 13)),
        module(gate('AND', 10, 2, 3), gate('NOT', 12, 10), outputs=(10, 12)),
        module(gate('NOT', 10, 2), gate('AND', 12, 10, 10)),
        module(gate('NOT', 10, 2), gate('NOT', 11, 3), gate('AND', 12, 10, 11), outputs=(11, 12)),
    ]:
        assert compare(m)[0] == m


@pytest.mark.parametrize('place', ['cell', 'net'])
@pytest.mark.parametrize('attribute', ['public', 'init', 'keep', 'dont_touch', 'mark_debug'])
def test_do_not_remove_protected_cells_or_nets(place, attribute):
    m = module(gate('AND', 10, 2, 3), gate('NOT', 12, 10))
    record = m['cells']['$g10'] if place == 'cell' else m['netnames']['$bit10']
    if attribute == 'public':
        record['hide_name'] = 0
    else:
        record['attributes'][attribute] = '0' if attribute == 'init' else '1'
    assert compare(m)[0] == m


def test_preserve_sequential_controls_and_optimize_only_data():
    gates = []
    for i in range(4):
        gates.extend([gate('AND', 10+2*i, 2, 3), gate('NOT', 11+2*i, 10+2*i)])
    m = module(*gates, outputs=(20,))
    m['cells']['ff'] = {'type': '$_SDFFE_PP0P_', 'connections': {
        'C': [11], 'R': [13], 'E': [15], 'D': [17], 'Q': [20]}}
    m['netnames']['state'] = {'hide_name': 0, 'attributes': {'init': '0'}, 'bits': [20]}
    new, counts = compare(m)
    assert counts['removed_cells'] == 1
    assert new['cells']['$g17'] == gate('NAND', 17, 2, 3)
    assert new['netnames']['state'] == m['netnames']['state']


@pytest.mark.parametrize('name', ['clk', 'core_clock', 'rst', 'rst_n', 'reset_button', 'startup', 'boot_valid'])
def test_control_fanin_and_fanout_are_protected(name):
    m = module(gate('AND', 10, 2, 3), gate('NOT', 11, 10),
               gate('AND', 12, 11, 4), gate('NOT', 13, 12), outputs=(13,))
    for bit in (2, 11, 13):
        m['netnames'][name] = {'hide_name': 0, 'bits': [bit]}
        assert compare(m)[0] == m


def test_guard_and_its_input_cone_are_opaque():
    m = module(gate('AND', 10, 2, 3), gate('NOT', 11, 10), outputs=(12,))
    m['cells']['guard'] = {'type': 'WRITE_GUARD', 'connections': {'A': [11], 'B': [4], 'Y': [12]}}
    assert compact_aig(m)[0] == m


def test_reject_multiple_drivers_undriven_bits_and_cycles():
    m = module(gate('AND', 10, 2, 3), gate('NOT', 12, 10))
    m['cells']['duplicate'] = gate('NOR', 10, 4, 5)
    with pytest.raises(ValueError, match='multiple drivers'):
        compact_aig(m)
    for source, reason in [(77, 'undriven'), (12, 'loop')]:
        with pytest.raises(ValueError, match=reason):
            compact_aig(module(gate('AND', 10, source, 3), gate('NOT', 12, 10)))


def test_unnamed_clock_guard_output_and_its_fanout_stay_intact():
    m = module(gate('AND', 10, 2, 3), gate('NOT', 11, 10),
               gate('AND', 13, 12, 4), gate('NOT', 14, 13), outputs=(14,))
    m['cells']['macro'] = {'type': 'CLOCK_GUARD', 'connections': {'A': [11], 'B': [5], 'Y': [12]}}
    assert compact_aig(m)[0] == m


def test_deep_reverse_order_has_no_recursion_or_extra_inverters():
    cells = []
    previous = 2
    for i in range(1100):
        bit = 10 + 2*i
        cells.extend((gate('AND', bit, previous, 3), gate('NOT', bit+1, bit)))
        previous = bit + 1
    m = module(*reversed(cells), outputs=(previous,))
    result, counts = compact_aig(m)
    assert counts['and_not_to_nand'] == counts['removed_cells'] == 1100
    assert len(result['cells']) == 1100
    for i in range(1100):
        bit = 11 + 2*i
        assert result['cells'][f'$g{bit}'] == gate('NAND', bit, bit-2 if i else 2, 3)


def test_public_sink_and_module_level_keep_are_preserved():
    m = module(gate('AND', 10, 2, 3), gate('NOT', 12, 10))
    m['cells']['$g12']['hide_name'] = 0
    assert compare(m)[0] == m
    m['cells']['$g12']['hide_name'] = 1
    m['attributes']['keep'] = '1'
    assert compare(m)[0] == m


@pytest.mark.parametrize("top", ["shama_fs_accel", "shama_asm_accel"])
def test_receipt_binds_the_actual_mapped_artifact(tmp_path,top):
    import json
    from shamaos.machine_build import _compact_gates
    from shamaos.bounded_checkpoint import sha
    from shamaos.hardware.partition_planner import Graph
    m = module(gate("AND",10,2,3),gate("NOT",12,10))
    path = tmp_path/"temporary.json"
    path.write_text(json.dumps({"modules":{top:m}}))
    original = sha(path)
    assert _compact_gates(top,path)["removed_cells"] == 1
    record = json.loads(path.with_suffix(".folds.json").read_bytes())
    assert record["original_sha256"] == original
    assert record["compact_sha256"] == sha(path) != original
    assert record["cells_after"] == Graph.read(path,top).cell_count == 1
    old = truth_table(m)[12]
    new = truth_table(json.loads(path.read_bytes())["modules"][top])[12]
    assert new[0] == old[0] and new[1] < old[1] and new[2] < old[2]
    with pytest.raises(ValueError,match="only the two"):
        _compact_gates("shama_clock_control",path)
