"""A state change is counted once, even for positions on shared contacts."""
import json
import os
from pathlib import Path

import pytest

from tools.measure_routing_activity import measure
from shamaos.hardware.logic import template_for
from shamaos.model import Vec3
from test_mchprs_runtime import run_case


def test_observing_activity_does_not_change_execution_or_count_initialization():
    cell = template_for("BUF")
    start = Vec3(32,32,32)
    blocks = list(cell.emitter(start,"buf"))
    pins = {k:start.offset(p.x,p.y,p.z) for k,p in cell.pins.items()}
    steps = [dict(drive={"A":v},ticks=10,expect={"Y":v}) for v in (True,False,True,False)]
    args = (blocks+blocks,{"A":pins["A"]},{"Y":pins["Y"]}, steps)
    normal = run_case(*args,capture_trace=True)
    observed = run_case(*args,capture_trace=True,measure_activity=True)
    activity = observed.pop("activity")
    assert observed == normal
    assert activity["positions"] == len({b.pos for b in blocks})
    assert activity["ticks"] == 40 and activity["scheduled_events"] > 0
    assert activity["end_of_tick_state_changes"] >= 4


def test_recorded_activity_includes_all_edges_and_original_clock_conditions():
    record = json.loads((Path(__file__).resolve().parents[1]/"docs/evidence/routing-activity.json").read_bytes())
    for circuit,label in [(record["gates"],"local"), (record["registered_mask"],"local"),
                          *((v,"shared") for v in record["clock"].values())]:
        a,b = circuit["reference"],circuit[label]
        assert a["ticks"]==b["ticks"]
        for metric in ("scheduled_events","end_of_tick_state_changes","positions"):
            assert 0 < b[metric] < a[metric]
    if os.environ.get("SHAMA_MCHPRS_RUNNER"):
        assert measure() == record
