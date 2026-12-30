"""One-hot strobes, routed bit identity and latch timing on the upright panel."""
from dataclasses import replace
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace as NS

import pytest

from shamaos import display_timing as timing
from shamaos.generator import load_config, geometry_from_config
from shamaos.hardware.display import iter_lamp_panel, panel_ports, LampPanelSpec
from shamaos.hardware.fabric_routes import FabricDelay
from shamaos.layout import default_origins
from shamaos.model import Vec3


def test_scanout_is_a_private_ordered_link_on_the_compact_shell(tmp_path):
    from copy import deepcopy
    import json
    from test_compact_ports import _ports

    shell = json.loads(_ports(tmp_path).read_bytes())["modules"]["shama_soc"]
    assert timing.verify_display_links(shell) == 510
    for fault in ("clock", "reset", "row", "column", "data", "valid", "drained", "ready",
                  "direction", "alias", "public", "index"):
        broken = deepcopy(shell)
        gpu = broken["cells"]["u_gpu"]
        dst = broken["cells"]["u_display_bridge"]["connections"]
        if fault in ("clock", "reset"):
            dst["clk" if fault == "clock" else "rst"] = ["0"]
        elif fault in ("row", "column", "data"):
            dst["pixel_"+fault].reverse()
        elif fault in ("valid", "drained", "ready"):
            dst["pixel_"+fault] = ["1"]
        elif fault == "direction":
            gpu.setdefault("port_directions", {})["disp_ready"] = "output"
        elif fault == "alias":
            dst["pixel_drained"] = gpu["connections"]["disp_drained"] = dst["pixel_ready"]
        elif fault == "public":
            broken["ports"]["leak"] = dict(direction="output", bits=dst["pixel_data"])
        else:
            dst["pixel_index"] = dst["pixel_row"]
        with pytest.raises(ValueError, match="scanout|core clock"):
            timing.verify_display_links(broken)


def test_upright_tower_and_row_refreshers_match_literal_placements():
    origin = Vec3(0,2,0)
    panel = LampPanelSpec(23,9,3,2,"upright")
    blocks = {p.pos:p.block.name for p in iter_lamp_panel(origin,spec=panel,backing=False)}
    ports = panel_ports(origin,panel)
    for row,driver in enumerate(ports.row_select):
        for col,root in enumerate(ports.data_in):
            up = driver.y
            data = sum(blocks[Vec3(root.x,y,7)]=="minecraft:redstone_torch"
                       for y in range(root.y+1,up+1))
            data += blocks[Vec3(root.x,up,6)]=="minecraft:repeater"
            lock = int(blocks[driver.offset(dz=-2)]=="minecraft:redstone_wall_torch")
            lock += sum(blocks[Vec3(x,up,11)]=="minecraft:repeater"
                        for x in range(root.x+2,driver.x))
            lock += sum(blocks[Vec3(root.x+2,up,z)]=="minecraft:repeater" for z in range(6,11))
            lock += blocks[Vec3(root.x+1,up,5)]=="minecraft:repeater"
            assert (data,lock) == timing._tails(panel.width,panel.height,row,col)


def test_full_width_receiver_bounds_cover_all_bits_and_lamps():
    cfg = load_config("configs/default.toml")
    cfg["generator"]["compact_regular_layout"] = True
    g = geometry_from_config(cfg)
    panel = LampPanelSpec(320,180,3,2,"upright")
    contacts = panel_ports(default_origins(g).display,panel)
    wires, arrivals, ports = [], {}, {}
    for short, points in (("row_select",contacts.row_select), ("row_data",contacts.data_in)):
        pins = ports["display_"+short] = []
        for i,point in enumerate(points):
            key = "u_display_bridge",short,i
            p = Vec3(4*len(wires),-59,-2000)
            pins.append(p)
            arrivals[p] = {(88,False):(205,287,key,key)}
            wires.append(FabricDelay(f"display_{short}[{i}]",p,point,78+i))
    clocks = dict(domains=[dict(bit=88,pin="core_clk",arrivals={"u_display_bridge.clk[0]":151})])
    logic = NS(shell=NS(wiring=NS(timing=clocks)),output_ports=ports)
    prepared = NS(logic=logic, fabric_routes=NS(iter_delays=lambda:iter(wires)))
    def check():
        return timing.display_timing(prepared,g,arrivals,period=2000)
    result = check()
    assert result["pixels"] == 57600 and result["phase_ok"]
    assert result["worst"]["data_setup"]["row"] == 0
    assert result["worst"]["data_hold"]["column"] == 0
    saved = wires[-1]
    wires[-1] = replace(saved,ticks=5000)
    assert check()["worst"]["data_setup"]["margin_ticks"] < 0
    wires[-1] = replace(saved,sink=wires[-2].sink)
    with pytest.raises(ValueError,match="incorrect screen tap"):
        check()
    wires.pop()
    with pytest.raises(ValueError,match="missing"):
        check()


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),reason="Icarus required")
def test_all_180_physical_rows_keep_data_on_both_sides_of_the_unlock(tmp_path):
    rtl = Path(__file__).resolve().parents[1]/"rtl"
    bench = tmp_path/"guarded.sv"
    bench.write_text(BENCH)
    executable = tmp_path/"display.vvp"
    compile = subprocess.run(["iverilog","-g2012","-I",rtl,"-s","guarded","-o",executable,
                              rtl/"shama_compact_display.svh",bench],capture_output=True,text=True,timeout=15)
    assert compile.returncode == 0, compile.stderr[:1600]
    result = subprocess.run(["vvp",executable],capture_output=True,text=True,timeout=15)
    assert result.returncode == 0 and "ALL PIXELS PASS" in result.stdout, result.stdout+result.stderr


BENCH = r"""
module guarded;
    reg clk=0,rst=1,row_ready=0,pixel_valid=0;
    reg [15:0] pixel_index=0;
    wire [7:0] pixel_row=pixel_index/320;
    wire [3:0] pixel_column=(pixel_index/32)%10;
    reg [31:0] pixel_data;
    wire [319:0] row_data;
    wire [179:0] row_select;
    wire [7:0] row_index;
    wire pixel_drained,pixel_ready,row_commit;
    shama_display_bridge dut(.*);
    task tick;
        begin #3; clk=1; #3; clk=0; #3; end
    endtask
    integer i,r;
    reg [319:0] expected;
    initial begin
        tick(); rst=0;
        for (r=0;r<180;r=r+1) begin
            row_ready=0;
            for (i=0;i<10;i=i+1) begin
                if (!pixel_ready || row_select!==0) $fatal(1,"unexpected row enable");
                pixel_valid=1; pixel_index=r*320+i*32;
                pixel_data=32'hbd81f40a ^ (r*24649+i*10251);
                expected[i*32+:32]=r[0] ? ~pixel_data : pixel_data;
                tick();
            end
            if (pixel_ready || row_select!==0 || row_data!==expected || row_index!==r)
                $fatal(1,"row changed or missing setup");
            pixel_data=~pixel_data; pixel_index=319;
            repeat (r%4) begin
                tick();
                if (row_data!==expected || row_select!==0 || pixel_ready || pixel_drained)
                    $fatal(1,"unready panel lost row");
            end
            row_ready=1; tick();
            if (row_select!==(180'b1<<r) || !row_commit || pixel_ready || pixel_drained || row_data!==expected)
                $fatal(1,"wrong one-hot row");
            tick();
            if (row_commit || row_select!==0 || row_data!==expected || !pixel_ready || !pixel_drained)
                $fatal(1,"closing edge must not take a new beat");
        end
        // An unused input encoding may never unlock any physical row.
        pixel_index=180*320+288; tick(); tick();
        if(row_select!==0) $fatal(1,"invalid address wrapped");
        rst=1; tick();
        if(row_data!==0 || row_commit || row_select!==0) $fatal(1,"reset leak");
        $display("ALL PIXELS PASS");
        $finish;
    end
endmodule
"""
