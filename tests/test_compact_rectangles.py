"""Check clipped and wide fill/outline results against the software rasterizer."""
import re

import pytest

from shamaos.gpu import GPUOp as G
from test_gpu_execution import Scenario,run
from test_private_gpu_queue import private_gpu


@pytest.mark.parametrize("color",[0,1])
def test_entire_status_area_commits_one_write_per_word(private_gpu,tmp_path,color):
    s = Scenario(320,180).seed_back(812)
    s.command(G.SET_COLOR,color).check().mark_traffic()
    s.command(G.FILL_RECT,0,140,320,40).check().traffic_at_most(400)
    s.command(G.SWAP_BUFFER).check()
    stdout = run(private_gpu,tmp_path,s,depth=4,bridge=True)
    assert "GPU VRAM TRANSACTIONS actual=400 " in stdout


@pytest.mark.parametrize("op",[G.RECT,G.FILL_RECT])
@pytest.mark.parametrize("width",[63,64,96,320])
def test_signed_clip_partial_head_tail_and_maximum_offsets(private_gpu,tmp_path,width,op):
    s = Scenario(width,9).seed_back(width*447)
    for i,(x,y,w,h,clip) in enumerate((
            (0,0,32,9,(-2,-2,31,8)), (0,0,33,9,(0,0,30,8)),
            (-13,1,78,7,(2,1,67,6)), (-1,-1,4096,4096,(0,0,0x7fffffff,0x7fffffff)),
            (-4064,-4089,4096,4096,(0,1,31,8)),(-4065,-4090,4096,4096,(0,0,320,180)),
            (3,2,59,6,(0,1,-1,6)), (4,3,64,2,(31,3,63,3)),
            (32,0,31,1,(0,0,320,180)), (31,0,33,8,(29,1,62,5)),
            (0,0,4096,1,(0x80000000,0x80000000,0x7fffffff,0x7fffffff)),
            (0,0,0,4096,(0,0,320,180)),(0,0,4096,0,(0,0,320,180)))):
        s.command(G.SET_COLOR,i&1).command(G.SET_CLIP,*clip)
        s.command(op,x,y,w,h).check()
    s.command(G.RESET_CLIP).command(G.SWAP_BUFFER).command(G.FENCE).check()
    run(private_gpu,tmp_path,s,depth=3)


def test_preserve_border_only_when_left_or_top_are_clipped(private_gpu,tmp_path):
    s = Scenario(96,8).seed_back(5498)
    s.command(G.SET_COLOR,1).check().mark_traffic()
    s.command(G.RECT,0,0,96,8).check().traffic_at_most(30)
    s.command(G.SET_COLOR,0).command(G.RECT,-15,-1,111,8).check()
    output = run(private_gpu,tmp_path,s,depth=4)
    assert int(re.search("actual=([0-9]+)", output)[1])==30
