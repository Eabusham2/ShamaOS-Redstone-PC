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
