"""The selected oscillator uses the actual control hardware and receiver apertures."""
from hashlib import sha256
import json
from pathlib import Path

import pytest

from shamaos.hardware.logic import template_for
from tools.check_board_start import check_register, _scenario
from tools.check_counter_publication import REVISION


EVIDENCE = Path(__file__).resolve().parents[1]/"docs/evidence/raw-clock"


def test_56_tick_counter_startup_and_release_proofs_cover_the_same_circuit():
    from shamaos.hardware import clock_control as clock,raw_counter as raw
    root = EVIDENCE/"56"
    record = json.loads((root/"qualification-56.json").read_bytes())
    assert record["engine"]==REVISION
    assert record["complete_machine_runtime_verified"] is record["world_generated"] is False
    for name,digest in record["source_sha256"].items():
        assert sha256((root/(name+".json")).read_bytes()).hexdigest()==digest
    circuits = record["controller"]
    assert (circuits["controller"],circuits["counter"],circuits["release"])==(
        clock.RETURN_SHA,raw.TALL_56_SHA,raw.RELEASE_56_SHA)
    assert record["oscillator"]["start_ticks"]==143
    assert record["oscillator"]["stop_phases"]==record["oscillator"]["hold_phases"]==56
    assert record["raw"]["captures"]==3169 and record["raw"]["registers"]==337
    assert record["complementary_publication"]["assertions"]==256
    assert record["complementary_publication"]["static"]["skew_ticks"]==0
    assert set(record["startup"])=={"power","94","119"}
    assert all(case["phases"]==56 for case in record["startup"].values())
    dff = template_for("DFF")
    for trial in (record["raw"],record["release"],record["joined"],*record["startup"].values()):
        assert trial["high"]["ticks"]==trial["low"]["ticks"]==28
        assert trial["setup"]["ticks"]>=dff.setup_ticks
        assert trial["hold"]["ticks"]>=dff.hold_ticks
    replay = json.loads((root/"power-686.json").read_bytes())
    assert replay["controller"]==dict(circuits["rate"],counter_sha256=circuits["counter"],
        release_sha256=circuits["release"],return_routing_sha256=circuits["controller"])
    assert replay["power_lead_ticks"]==686 and replay["settled"] and replay["signals"]==78
    assert replay["registers"]["ackticket"]==record["corrected_ticket"]
    assert replay["captures"]==5545 and replay["engine"]==REVISION


def test_shorter_ring_replays_full_counter_and_both_reset_pulse_widths():
    root = EVIDENCE/"58"
    record = json.loads((root/"qualification-58.json").read_bytes())
    assert record["engine"]==REVISION
    assert record["full_machine_verified"] is record["world_generated"] is False
    assert record["first_edge"]==145
    for key,digest in record["source_sha256"].items():
        assert sha256((root/(key+".json")).read_bytes()).hexdigest()==digest
    assert record["complete_counter"]["captures"]==3169
    assert record["controller_reply"]["captures"]==5561
    assert record["complete_counter"]["registers"]==337
    dff = template_for("DFF")
    for group in ("complete_counter","controller_reply","low_digit"):
        sample = record[group]
        assert sample["setup"]["ticks"]>=dff.setup_ticks
        assert sample["hold"]["ticks"]>=dff.hold_ticks
        assert sample["high"]["ticks"]==sample["low"]["ticks"]==29
    assert record["publication_assertions"]==256
    assert record["raw_period"]==58 and record["pulse_width"]==29
    assert set(record["receiver"]["reset"])=={"94","119"}
    for phases in (record["receiver"]["power"],*record["receiver"]["reset"].values()):
        assert phases["phases"]==58
        assert phases["setup"]["ticks"]>=dff.setup_ticks
        assert phases["hold"]["ticks"]>=dff.hold_ticks
    failed = record["exclusive_retimer_56_rejected"]
    assert failed["setup"]<dff.setup_ticks==failed["required"]


def test_raw_evidence_includes_power_and_the_two_clock_receipt_paths():
    summary = json.loads((EVIDENCE/"qualification.json").read_bytes())
    assert summary["engine"]==REVISION
    assert summary["whole_machine_qualified"] is summary["world_generated"] is False
    for key,digest in summary["evidence"].items():
        blob = (EVIDENCE/(key+".json")).read_bytes()
        assert sha256(blob).hexdigest()==digest
    assert summary["complete_counter"]["registers"]==337
    assert summary["complete_counter"]["edges"]==3169
    assert summary["complete_counter"]["physical_bits"]==64
    publication = json.loads((EVIDENCE/"parallel-64.json").read_bytes())
    assert publication["signals"]==128 and publication["assertions"]==256
    assert publication["settled"] and publication["static"]["skew_ticks"]==0


@pytest.mark.parametrize("lead",[1190,1416])
def test_measured_power_lead_reaches_all_controller_captures(lead):
    record = json.loads((EVIDENCE/f"join-32-0-770-{lead}.json").read_bytes())
    assert record["lead"]==lead and record["button_width"]==94
    assert record["settled"] and record["pins"]==78
    assert record["samples"]==sum(s["ticks"] for s in _scenario(lead))
    assert record["half"]==32 and record["cycles"]==770
    regs = record["ff"]
    assert len(regs)==11 and regs["u_startup/clock_hold"]["setup"]==lead+22
    dff = template_for("DFF")
    for item in regs.values():
        assert item["count"]>0 and not item["wrong"]
        assert item["setup"]>=dff.setup_ticks and item["hold"]>=dff.hold_ticks
        for phase in (item["low"],item["high"]):
            assert phase is None or phase>=dff.minimum_clock_half_period
    assert min(r["setup"] for r in regs.values())==8
    assert min(r["hold"] for r in regs.values())==7
    assert len(record["edges"]["main.rst"])==3
    assert record["edges"]["main.step_issue_ticket"]


def test_capture_verifier_checks_every_edge_even_if_q_is_correct():
    c = [10<=i<28 or 42<=i<61 for i in range(80)]
    d = [2<=i<23 for i in range(80)]
    q = [17<=i<49 for i in range(80)]
    assert check_register(c,d,q)==dict(captures=2,minimum_setup=8,minimum_hold=13,minimum_phase=14)
    with pytest.raises(ValueError,match="insufficient"):
        check_register(c,[3<=i<23 for i in range(80)],q)
    with pytest.raises(ValueError,match="insufficient"):
        check_register(c,[2<=i<11 for i in range(80)],q)
    with pytest.raises(ValueError,match="clock-to-Q"):
        check_register(c,d,[18<=i<49 for i in range(80)])
    with pytest.raises(ValueError,match="incomplete"):
        check_register([False]*80,d,q)
    with pytest.raises(ValueError,match="divider"):
        _scenario(-1)
