import re
import shutil
import subprocess
from pathlib import Path, PureWindowsPath

import pytest

import shamaos.synthesis as synthesis


def test_windows_checkout_uses_the_same_source_keys_and_script_paths(monkeypatch):
    """Reproduce the Windows preflight bug even on the Linux push runner."""
    from shamaos import machine_build

    class WindowsPath(PureWindowsPath):
        def rglob(self, pattern):
            assert self.name == "rtl" and pattern == "*"
            yield self / "shama_soc.sv"
            yield self / "tb_soc.sv"

        def resolve(self):
            return self

    root = WindowsPath(r"D:\ShamaOS PC")
    monkeypatch.setattr(machine_build.cp, "sha", lambda p: p.name)
    assert machine_build._sources(root) == {
        "rtl/shama_soc.sv": "shama_soc.sv",
        "synth/redstone.ys": "redstone.ys",
        "synth/redstone_aig.ys": "redstone_aig.ys",
        "synth/redstone.lib": "redstone.lib",
    }
    monkeypatch.setattr(synthesis, "Path", WindowsPath)
    assert synthesis._quote_yosys(root / "rtl" / "shama_soc.sv") == '"D:/ShamaOS PC/rtl/shama_soc.sv"'


@pytest.mark.parametrize("help_text,expected", [("    -fast\n      fast mapping\n", True), ("    -g type\n", False)])
def test_mapping_uses_installed_abc_capabilities(tmp_path, monkeypatch, help_text, expected):
    synthesis._abc_supports_fast.cache_clear()
    monkeypatch.setattr(synthesis.shutil, "which", lambda _: "/fake/yosys")
    scripts = []

    def run(command, **kwargs):
        if "help abc" in command:
            return subprocess.CompletedProcess(command, 0, help_text)
        script = Path(command[-1]).read_text()
        scripts.append(script)
        path = re.search(r'^write_json "([^"]+)"', script, re.MULTILINE).group(1)
        Path(path).write_text('{"modules": {}}')
        return subprocess.CompletedProcess(command, 0, "")

    monkeypatch.setattr(synthesis.subprocess, "run", run)
    synthesis.synthesize_json([tmp_path / "input.sv"], top="tiny", output_json=tmp_path / "out.json")
    abc_line = next(line for line in scripts[0].splitlines() if line.startswith("abc "))
    assert ("-fast" in abc_line) is expected
    assert "-g NAND,NOR" in abc_line
    synthesis._abc_supports_fast.cache_clear()


@pytest.mark.parametrize("can_link",(True,False))
def test_real_binary_location_and_missing_techmap_are_checked(tmp_path,monkeypatch,can_link):
    from shamaos.machine_build import _tool
    real = tmp_path / "real folder" / "yosys"
    real.parent.mkdir()
    real.write_bytes(b"fixture")
    link = tmp_path / "yosys"
    try:
        if not can_link:
            raise PermissionError("fixture without link privileges")
        link.symlink_to(real)
    except OSError:
        # A Windows account without symbolic link privileges can still
        # exercise canonicalization using a parent-directory path.
        link = real.parent/".."/real.parent.name/real.name
    monkeypatch.setattr(synthesis.shutil,"which",lambda command:str(link))
    def execute(command,**kwargs):
        assert command[0]==str(real.resolve())
        if command[1:]==["-V"]:
            return subprocess.CompletedProcess(command,0,"Yosys 0.33 (fixture)\n")
        assert command[-1]=="read_verilog -lib +/techmap.v" and kwargs["check"]
        if not (Path(command[0]).parent/"share/techmap.v").exists():
            raise subprocess.CalledProcessError(1,command,stderr="missing techmap")
        return subprocess.CompletedProcess(command,0,"")
    monkeypatch.setattr(synthesis.subprocess,"run",execute)
    with pytest.raises(ValueError, match="cannot load"):
        _tool(link)
    (real.parent / "share").mkdir()
    (real.parent / "share/techmap.v").touch()
    assert _tool(link)["path"] == str(real.resolve())


def test_legacy_fast_script_is_normalized_for_old_yosys():
    assert synthesis._portable_mapping("abc -fast -g NAND,NOR\n", fast=False) == "abc -g NAND,NOR\n"


def test_failed_capability_probe_uses_portable_command(monkeypatch):
    synthesis._abc_supports_fast.cache_clear()
    monkeypatch.setattr(synthesis.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 1, "unknown option -Q"))
    assert synthesis._abc_supports_fast("old-yosys") is False
    synthesis._abc_supports_fast.cache_clear()


@pytest.mark.parametrize("portable", (True, False), ids=("portable", "detected"))
def test_real_abc_mapping_and_both_physical_backends(tmp_path, monkeypatch, portable):
    """Run the mapping script through ABC even when the probe omits -fast."""
    from shamaos.hardware.partition_planner import Graph, audit_plan, build_plan

    tool = shutil.which("yowasp-yosys") or shutil.which("yosys")
    if not tool:
        pytest.skip("Yosys is required to run the real ABC mapping")
    if portable:
        monkeypatch.setattr(synthesis, "_abc_supports_fast", lambda _: False)
    root = Path(__file__).resolve().parents[1]
    mapped = synthesis.synthesize_json(
        [root / "rtl/synth_smoke.sv"], top="synth_smoke", yosys=tool, repo_root=root,
        output_json=tmp_path / "directory with spaces" / "register.json",
    )
    flat = synthesis.build_physical_netlist(mapped, top="synth_smoke")
    graph = Graph.read(mapped, "synth_smoke")
    assert graph.cell_count == len(flat.cell_types) > 0
    assert flat.track_count and set(flat.output_ports) == {"q", "y"}
    assert audit_plan(graph, build_plan(graph))["status"] == "passed"
