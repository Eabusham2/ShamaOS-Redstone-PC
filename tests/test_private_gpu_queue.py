"""Check the compact GPU's single-address bank protocol and rendered results."""
from functools import lru_cache
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.gpu import GPUOp as G
from test_gpu_execution import Scenario, run


RTL = Path(__file__).resolve().parents[1] / 'rtl'


@pytest.fixture(scope='module')
def private_gpu(tmp_path_factory):
    if not shutil.which('iverilog') or not shutil.which('vvp'):
        pytest.skip('private GPU tests require Icarus Verilog')
    directory = tmp_path_factory.mktemp('private-gpu')
    # Reuse the unchanged VRAM/display checks. Add only pins and the four
    # bank instances to a temporary copy of the wildcard-connected fixture.
    bench = directory / 'cases.sv'
    source = (RTL / 'tb_gpu_cases.sv').read_text()
    bench.write_text(source.replace('    shama_gpu #(', '''
    wire [7:0] queue_row_address;
    wire [127:0] queue_write_data,queue_selected_word;
    wire queue_write_commit;
    queue_test_banks banks(.*);
    shama_gpu #(''', 1))

    @lru_cache(None)
    def build(width, height, depth, bridge=False, *, packed=False):
        if width:
            top = 'tb_gpu_cases'
            params = [f'-P{top}.WIDTH={width}', f'-P{top}.HEIGHT={height}',
                      f'-P{top}.QUEUE_DEPTH={depth}', f'-P{top}.USE_UPRIGHT_BRIDGE={int(bridge)}']
        else:
            top = 'tb_private_gpu_queue'
            params = [f'-P{top}.DEPTH={depth}']
        path = directory / f'{top}-{width}-{height}-{depth}-{int(bridge)}-{int(packed)}.vvp'
        result = subprocess.run([
            'iverilog', '-g2012', '-I', RTL, '-DSHAMA_PRIVATE_GPU_QUEUE', '-DSHAMA_GUARDED_PANEL',
            *(['-DSHAMA_PACKED_GPU'] if packed else []),
            '-s', top, *params, '-o', path, RTL / 'shama_private_stacks.svh',
            RTL / 'shama_font5x7.sv', RTL / 'shama_gpu.sv', RTL / 'shama_display_bridge.sv',
            RTL / 'tb_private_gpu_queue.sv', bench,
        ], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
        return path

    return build


@pytest.fixture(scope='module')
def packed_gpu(private_gpu):
    from functools import partial
    return partial(private_gpu, packed=True)


@pytest.mark.parametrize('depth', [1, 3, 15, 16, 17, 31, 255, 256])
def test_private_bank_timing_contention_cancellation_and_reset(private_gpu, depth):
    result = subprocess.run(['vvp', private_gpu(None, None, depth)],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f'PRIVATE GPU QUEUE PASS depth={depth} ' in result.stdout


@pytest.mark.parametrize('depth', [1, 3, 256])
def test_backpressure_does_not_starve_raster_or_direct_staging(private_gpu, tmp_path, depth):
    s = Scenario(64, 9)
    s.command(G.LINE, -4096, 0, 4096, 0)
    for index in range(depth):
        s.command(G.SET_PIXEL, index % 64, 1 + index // 64)
    s.read(0, (depth << 4) | 1)
    clip = (0x80000000, 0xdeadbeef, 0x7fffffff, 0x6432abcd)
    s.command(G.SET_CLIP, *clip).command(G.CLEAR_PIXEL, 0, 1)
    s.resource(252, b'TEST').resource(1021, bytes([1, 0, 1]), sprite=True)
    for index, word in enumerate(clip):
        s.read(0x44 + 4 * index, word)
    s.command(G.DRAW_TEXT, 252, 4, 6, -1)
    s.command(G.BLIT, 1021, 63, 6, 1, 3).command(G.READ_PIXEL, 63, 8).check()
    s.read(0x2c, 1).read(0x18, 0)
    s.command(G.SWAP_BUFFER).command(G.FENCE).check().read(0x30, 1)
    s.read(0x4fc, int.from_bytes(b'TEST', 'little')).read(0xbfc, 0x01000100)
    run(private_gpu, tmp_path, s, depth=depth, queue_stall=True, direct_stall=True,
        bridge=True, drain_delay=17)


def test_fault_drops_only_abandoned_work_and_recovery_reads_fresh_rows(private_gpu, tmp_path):
    s = Scenario().seed_back(933)
    s.command(G.SWAP_BUFFER).check()
    s.command(G.FILL_RECT, 0, 0, 37, 23).command(G.DRAW_TEXT, 255, 2, 0, 0)
    # Both commands are already written to private banks when rejection occurs.
    s.records.append([0, int(G.CLEAR), 0] + [0] * 7)
    s.records.append([0, int(G.FENCE)] + [0] * 8)
    s.check().capacity_status(True, acknowledge=True)
    s.command(G.CLEAR_PIXEL, 7, 6).command(G.SWAP_BUFFER).command(G.FENCE).check()
    s.read(0x30, 1).capacity_status(False)
    run(private_gpu, tmp_path, s, depth=4)
