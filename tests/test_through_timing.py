"""Trace registered handoffs through real combinational timing graphs."""
import json
from types import SimpleNamespace as NS

import pytest

from shamaos import through_timing as through
from shamaos.hardware.register_timing import analyze_register_timing
from test_register_timing import _model


def _bridge(monkeypatch):
    plan = _model(monkeypatch, {"a":"NOT","b":"BUF","f":"NOR","c":"AND","q":"DFF"}, [
        ("in0","a.A",2), ("in0","b.A",8), ("a.Y","f.A",1), ("b.Y","f.B",2),
        ("f.Y","c.A",4), ("in1","c.B",10), ("c.Y","out0",6),
        ("clk0","q.C",12), ("in1","q.D",7), ("q.Q","out1",4), ("b.Y","out2",11)
    ], outputs=("out0","out1","out2"))
    return analyze_register_timing(plan,None,include_transfers=True)


def test_only_paths_crossing_a_gate_partition_survive(monkeypatch):
    report = _bridge(monkeypatch)
    assert report["transfer_graph"] == {
        "inputs":[["in",0],["in",1]], "joins":[[0,8,0,14],[2,9,1,15]],
        "outputs":[["out",0,3,6],["out",2,0,20]]}
    assert json.loads(json.dumps(report)) == report
    # q.Q has its own launch and must not propagate a path from in1.
    assert [row["index"] for row in report["register_to_output"]] == [1]


def _through(monkeypatch, *, cycle=False, capture_bit=4, malformed=False):
    report = _bridge(monkeypatch)
    if malformed:
        report["transfer_graph"]["outputs"].pop()
    rows = [
        (("source","q",0),("a","in",0),12),
        (("other","q",0),("a","in",1),14),
        (("a","out",0),("b","in",0),1),
        (("a","out",2),("b","in",1),9),
        (("b","out",0),("sink","d",0),6),
        (("b","out",2),("port:data[0]","data"),5)]
    if cycle:
        rows[0] = (("b","out",2),("a","in",0),12)
    def end(key):
        return NS(key=key,name=key[0],pin=key[1],pos="external")
    nets = [NS(source=end(src),sink=end(dst),ticks=ticks) for src,dst,ticks in rows]
    wiring = NS(tile=NS(physical=NS(nets=nets,cell_types={})))
    monkeypatch.setattr(through,"delay_reader", lambda tile:lambda net:[net])
    launches = {("source","q",0):((4,200),7,10), ("other","q",0):((5,250),3,1000)}
    captures = {("sink","d",0):((capture_bit,205),4,30)}
    return through.through_shell(wiring,{"a":report,"b":report},launches,captures,lambda end:end.key)


def test_early_and_late_combinational_handoffs_remain_on_their_clock(monkeypatch):
    report,outputs = _through(monkeypatch)
    row, = report["domains"]
    assert report["combinational_outputs"] == 4 and report["crossing_receivers"] == 1
    assert row["clock_bit"] == 4
    # out0 path 23..29, out2 path 20. Do not pair the latter with input0 in b.
    assert row["minimum_period_ticks"] == 200+10+12+29+1+29+6+30-205+8
    path = row["critical_path"]
    assert path["total_ticks"]==row["minimum_period_ticks"]
    assert path["clock_difference_ticks"]==-5
    assert (path["launch_ticks"],path["capture_ticks"],path["setup_ticks"])==(10,30,8)
    assert [s["ticks"] for s in path["steps"]]==[12,29,1,29,6]
    assert [s["internal"] for s in path["steps"]]==[False,True,False,True,False]
    assert path["steps"][0]["source"]==row["critical_setup"]["launch"]
    assert path["steps"][-1]["sink"]==row["critical_setup"]["capture"]
    assert all(a["sink"]==b["source"] for a,b in zip(path["steps"],path["steps"][1:]))
    assert row["minimum_hold_margin_ticks"] == 200+7+12+min(23+1+23,20+9+21)+6+4-205-2
    assert outputs["external"][4,True][:2] == (200+7+12+23+1+20+5,200+10+12+29+1+20+5)
    second,_ = _through(monkeypatch,capture_bit=5)
    other, = second["domains"]
    assert other["minimum_period_ticks"] == 250+1000+14+21+1+29+6+30-205+8
    assert other["critical_setup"]["launch"] == ["other","q",0]
    assert [s["ticks"] for s in other["critical_path"]["steps"]]==[14,21,1,29,6]


def test_malformed_graph_and_cross_component_combinational_loop_fail(monkeypatch):
    with pytest.raises(ValueError,match="loop"):
        _through(monkeypatch,cycle=True)
    with pytest.raises(ValueError,match="unrouted transfer"):
        _through(monkeypatch,malformed=True)
