"""Keep the short app measurements tied to the tested machine and image."""
from hashlib import sha256
import json
from pathlib import Path

from shamaos.machine_build import _sources, _digest
from shamaos.os_image import build_default_os_image
from shamaos.software_resources import software_resource_usage
from tools.measure_app_cycles import stimulus


ROOT=Path(__file__).resolve().parents[1]
EVIDENCE=ROOT/"docs/evidence"


def test_current_firmware_measurements_and_periodic_work():
    image=build_default_os_image()
    record=json.loads((EVIDENCE/"app-cycles.json").read_text())
    assert record["physical_runtime_verified"] is False
    assert record["rtl_source_digest"]==_digest(_sources(ROOT))
    assert record["firmware_sha256"]==sha256(image.image).hexdigest()
    assert [row["letter"] for row in record["key_samples"]]==list("ABC")
    for key in record["key_samples"]:
        assert 0<key["rows"]<180 and 0<key["core_cycles"]<10000
    assert set(record["miner"])=={"native","software"}
    for row in record["miner"].values():
        assert 0<row["refresh_rows"]<180
        assert 0<row["refresh_cycles"]<row["interval_cycles"]-262144
        assert row["cycles_per_attempt"]==row["interval_cycles"]/row["attempts"]
        assert row["first_attempt_cycles"]>0
    assert record["miner"]["native"]["cycles_per_attempt"]<2000
    bench=stimulus(image)
    assert "$fatal" in bench and "incoherent snapshot" in bench and "digest 7" in bench


def test_installed_usage_accounts_for_editor_growth_and_actual_free_pages():
    report=software_resource_usage()
    assert report==json.loads((EVIDENCE/"software-usage-current.json").read_text())
    editor=next(row for row in report["apps"] if row["app"]=="editor")
    assert editor["on_demand_document_bytes"]==65536
    assert editor["heap_bytes_at_peak_workspace"]+65536==editor["available_heap_bytes"]
    assert editor["ram_bytes"]+65536+editor["conditional_assembly_staging_bytes"]==editor["peak_ram_bytes_without_heap"]
    free=report["flash"]["remaining_before_write_limit_bytes"]
    for item in report["flash_details"]["programs"].values():
        assert item["source_allocated_bytes"]<=free


def test_live_miner_frame_matches_the_last_attempt_and_full_period_count(tmp_path):
    from tools.measure_app_cycles import check_dashboard
    from tools.compact_screen import screen_data, write_png
    import pytest

    folder=EVIDENCE/"miner-live"
    log=json.loads((folder/"live.json").read_text())
    sample=json.loads((EVIDENCE/"app-cycles.json").read_text())
    for key in ("firmware_sha256","rtl_source_digest","physical_runtime_verified"):
        assert log[key] == sample[key]
    for key in ("attempts","interval_cycles","refresh_cycles","refresh_rows"):
        assert log[key] == sample["miner"]["native"][key]
    path=folder/"live.hex"
    assert sha256(path.read_bytes()).hexdigest()==log["rows_sha256"]
    assert check_dashboard(path,log) == log["checked_pixels"] == 10500
    write_png(screen_data(path), tmp_path/"panel.png", scale=3)
    assert (tmp_path/"panel.png").read_bytes() == (folder/"live.png").read_bytes()
    with pytest.raises(ValueError, match="invalid nonce"):
        check_dashboard(path, {**log, "last_raw_periods":0})
    with pytest.raises(ValueError, match="changed pixel"):
        check_dashboard(path, {**log, "last_raw_periods":log["last_raw_periods"]+1})
