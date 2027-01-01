from contextlib import nullcontext

import pytest

from shamaos import processor_refresh as refresh, processor_terraces


@pytest.mark.parametrize("name,options", [
    ("u_cpu", {"tiered": True, "fold_channels": True}),
    ("u_cpu", {"tiered": "on"}),
    ("u_shell_logic", {"tiered": True}),
])
def test_receipt_rejects_wrong_processor_or_mixed_passes(tmp_path, name, options):
    with pytest.raises(ValueError, match="separate CPU or GPU"):
        refresh.refresh({}, name, tmp_path/"chip", **options)


def test_tiered_selection_checks_input_and_never_publishes_a_rejection(tmp_path, monkeypatch):
    checked, seen = [], []
    src = tmp_path/"original"
    src.write_bytes(b"private geometry")
    spec = dict(top="shama_cpu", expected_sha256="geometry", mapped_sha256="mapping",
                graph_plan_sha256="plan", emitter_source_sha256="emitter", surface_y=-61, maximum_y=287,
                artifact=src, graph_plan=tmp_path/"plan", mapped=tmp_path/"mapping")
    monkeypatch.setattr(refresh.cp, "serial_lease", nullcontext)
    monkeypatch.setattr(refresh.cp, "verify_loaded_sources", lambda:None)
    monkeypatch.setattr(refresh.cp, "verify_producer", lambda s:checked.append(s))
    monkeypatch.setattr(refresh.cp, "verify_files", lambda files:checked.append(files[str(src)]))
    monkeypatch.setattr(refresh.restart, "load_plan", lambda *a:("graph","plan"))
    monkeypatch.setattr(refresh.restart, "_read", lambda *a:"private tree")
    monkeypatch.setattr(refresh.cp, "geometry_reader", lambda *a:None)
    from types import SimpleNamespace
    context = SimpleNamespace()
    monkeypatch.setattr(refresh.restart, "_routing_context", lambda *a,**k:context)

    def reject(*args):
        seen.append(args)
        raise refresh.PlacementError("layout rejected")

    monkeypatch.setattr(processor_terraces, "candidate", reject)
    destination = tmp_path/"candidate"
    with pytest.raises(refresh.PlacementError, match="layout rejected"):
        refresh.refresh(spec, "u_cpu", destination, tiered=True)
    assert checked == ["emitter", "geometry"]
    assert seen == [(context, "graph", "private tree", 287, "u_cpu")]
    assert src.read_bytes() == b"private geometry"
    assert not destination.exists()
