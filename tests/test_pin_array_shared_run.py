"""In-memory electrical check of sparse original port groups and driver fanout."""
from shamaos.hardware.pin_array import connect
from shamaos.model import Vec3
from test_mchprs_runtime import run_case
from test_pin_array import _chain, _checked


def test_shifted_data_reaches_every_shared_pin_and_preserves_both_constants(tmp_path):
    part, ctx = _chain(tmp_path, shared=True)
    candidate = connect(ctx, part.placed, 55, "u_cpu")
    routed = _checked(part, candidate)
    origin = routed.bounds.min
    unit = routed.translated(Vec3(16-origin.x, 16-origin.y, 16-origin.z))
    inputs = {f"{k}{i}": p for k, pins in unit.input_ports.items() for i, p in enumerate(pins)}
    outputs = {f"q{i}": p for i, p in enumerate(unit.output_ports["q"])}
    ticks = unit.input_clock_loads()["clk", 0][0]+384
    steps = []
    word = 0
    # Send more than one complete 32-bit register load. Four original
    # outputs tap bit six. The last output traverses all 32 stages.
    for bit in "10111000110100101001100010101010100111010":
        word = ((word << 1) | int(bit)) & 0xffffffff
        lanes = [bool(word & (1 << i)) for i in range(20)]+[False, True, bool(word >> 31)]
        lanes[7:10] = [lanes[6]] * 3
        steps.append(dict(ticks=ticks, drive={"d0": bit == "1"}))
        steps.append(dict(ticks=ticks, drive={"clk0": True}))
        steps.append(dict(ticks=ticks, drive={"clk0": False},
                          expect={f"q{i}": value for i, value in enumerate(lanes)}))
    result = run_case(unit.iter_placements(), inputs, outputs, steps, initial_ticks=2*ticks)
    assert not result["has_pending_ticks_after_scenario"]
