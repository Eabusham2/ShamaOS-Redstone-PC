"""A returned data bit must never select its own address."""
import json

import pytest

from shamaos.hardware.bus_isolation import check_cpu_map


def _mapped(tmp_path, *, tap="mem_rdata", target="mem_addr", clocked=False):
    inputs = {"clk":1,"enable":1,"mem_ready":1,"mem_rdata":32,"word":32}
    outputs = {"mem_addr":32,"mem_we":1,"mem_valid":1,"mem_wstrb":4,"mem_wdata":32}
    ports = {}
    start = 2
    for name,width in inputs.items():
        ports[name] = dict(direction="input",bits=list(range(start,start+width)))
        start += width
    for name,width in outputs.items():
        ports[name] = dict(direction="output",bits=list(ports["word"]["bits"][:width]))
    def bit(name,index=0):
        return [ports[name]["bits"][index]]
    cells = {
        "mask":dict(type="AND",connections=dict(A=bit(tap,-1),B=bit("enable"),Y=[80])),
        "compare":dict(type="XOR",connections=dict(A=bit("word"),B=[80],Y=[81]))
    }
    if clocked:
        cells["counter"] = dict(type="DFF",connections=dict(C=bit("clk"),D=[81],Q=[82]))
    ports[target]["bits"][-1] = 82 if clocked else 81
    path = tmp_path/"mapped.json"
    path.write_text(json.dumps(dict(modules=dict(shama_cpu=dict(ports=ports,cells=cells)))))
    return path


@pytest.mark.parametrize("tap", ["mem_rdata","mem_ready"])
@pytest.mark.parametrize("target", ["mem_addr","mem_valid","mem_we","mem_wstrb"])
def test_masking_a_response_with_an_enable_still_closes_the_path(tmp_path,tap,target):
    with pytest.raises(ValueError,match="combinational CPU request feedback.*"+tap+".*"+target):
        check_cpu_map(_mapped(tmp_path,tap=tap,target=target))


def test_real_latch_boundary_and_write_data_are_allowed(tmp_path):
    assert check_cpu_map(_mapped(tmp_path,clocked=True)) == dict(response_bits=33,request_bits=38,registers=1)
    assert check_cpu_map(_mapped(tmp_path,target="mem_wdata"))["registers"] == 0


@pytest.mark.parametrize("registered", [False, True])
def test_feedback_between_two_modules_stops_at_a_real_register(tmp_path,registered):
    from shamaos.bus_dependencies import verify_shell
    artifacts = []
    top = {}
    for label,src,dst in (("address",10,11),("response",11,10)):
        ports = {"a":{"direction":"input","bits":[2]}, "q":{"direction":"output","bits":[3]}}
        cells = {"copy":dict(type="BUF",connections={"A":[2],"Y":[3]})}
        links = {"a":[src],"q":[dst]}
        if label=="response" and registered:
            ports["clock"] = dict(direction="input",bits=[4])
            links["clock"] = [12]
            cells = {"ff":dict(type="DFF",connections=dict(D=[2],C=[4],Q=[3]))}
        module = tmp_path/(label+".json")
        module.write_text(json.dumps({"modules":{label:dict(ports=ports,cells=cells)}}))
        artifacts.append((label,label,module))
        top[label] = dict(type=label,connections=links)
    shell = tmp_path/"shell.json"
    shell.write_text(json.dumps({"modules":{"shama_soc":dict(ports={},cells=top)}}))
    if registered:
        assert verify_shell(artifacts,shell)["checked_transfers"]==1
    else:
        with pytest.raises(ValueError,match="combinational loop through .*q"):
            verify_shell(artifacts,shell)


def test_regression_path_is_measured_before_a_cpu_map_can_be_reused(tmp_path):
    from shamaos.hardware import bus_isolation
    from shamaos.hardware.partition_planner import Graph
    graph = Graph.read(_mapped(tmp_path,target="mem_wdata"),"shama_cpu")
    # A write source is allowed, but a genuinely live request must
    # still fail even when a previous successful audit exists.
    assert bus_isolation.request_isolation(graph)["registers"]==0
    wire = next(k for k in graph.entities if k["name"]=="port:mem_wdata[31]")
    high = next(k for k in graph.entities if k["name"]=="port:mem_addr[31]")
    wire["port_name"],high["port_name"] = high["port_name"],wire["port_name"]
    with pytest.raises(ValueError,match="combinational CPU request feedback"):
        bus_isolation.request_isolation(graph)
