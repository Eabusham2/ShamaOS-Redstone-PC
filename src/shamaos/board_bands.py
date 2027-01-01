"""Shorten the main buses with a floorplan built around the CPU contact groups.

The processor has a long electrically quiet span between the execution
ports at one end and status/stack ports at the other. Put the low clock
counter in this span, then face the GPU and input contacts toward the
device strip. Keep the two-sided stack decoders outside the CPU ramps.
These are routing proposals, never a shortcut around the component,
timing, keepout or final device checks.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import combinations

from .compact_placement import _translate
from .hardware.clock_control import ClockControlPartition
from .hardware.stack_bank import StackBank
from .model import Vec3


_REQUIRED = frozenset("u_" + name for name in (
    "cpu", "gpu", "call_stack", "data_stack", "input", "input_capture",
    "gpu_queue_0", "gpu_queue_1", "gpu_queue_2", "gpu_queue_3", "panel_pulse",
    "display_bridge", "vram", "ram", "flash", "cache", "clock_control",
    "shell_logic", "panel_sample"))


# Measured block offsets from the native bus center. The last value is
# the first clearance to try past the frontmost device. It includes
# occupied stair runs. A longer one still triggers an explicit rebind.
# (CPU X, register X/Z, VRAM controller X/Z, first front clearance)
_ELEVATED = {
    "tight-bus-near": (-12000, -6900, 1530, -6450, 1250, 3504),
    "tight-bus-wide": (-9570, -7900, 1300, -5700, 1050, 2160),
    "tight-bus-west": (-11520, -7200, 1450, -5100, 950, 2944),
    "tight-bus-center": (-11520, -7200, 1450, -5100, 950, 1704),
}

# A pair of two-row processors leaves room alongside the CPU for all
# three read ports. Move the command banks to the GPU's new output edge.
# The final clearance is only a starting point for the real stair checks.
_FOLDED = {
    "tight-bus-folded": (False,3,-900,3816),
    "tight-bus-tower": (True,3,-900,3556),
    "tight-bus-narrow": (True,2,-885,3180),
    "tight-bus-levels": (True,2,-885,2216),
    "tight-bus-cache": (True,2,-900,2448),
    "tight-bus-cache-wide": (True,3,-900,2448),
}


_INLINE = {
    # GPU contact face, clock contact face, stack face, first connector clearance.
    "tight-bus-inline": (-4280,-2770,-4280,2972),
    "tight-bus-inline-short": (-3970,-2710,-3800,2972),
}

_TIERED = {
    # Parallel register taps fit in the approach to the controller row.
    # The GPU bank face stays below the adjacent elevated VRAM decoder.
    "tight-bus-tiered": (-3360,1960,350),
}

@dataclass(frozen=True)
class _Local:
    """Block coordinates of a full processor and embedded-memory band."""
    gpu_z: int
    adapters_z: int
    timer: tuple[int,int]
    gap: int
    stack: tuple[int,int] = (-8870,-240)
    lift: int = 0
    side: bool = False


# The adapters can stand at ground level in front of the separate
# memory rows, or above a shared column with the two decoders staggered.
# These are candidates only. Each must be aligned with the physical
# outlets and reconnected before it participates in a comparison.
_ONBOARD = {
    "tight-bus-local": _Local(-3220,-2340,(-8100,-2160),460),
    "tight-bus-local-stacked": _Local(-2549,-2210,(-8030,-1940),150,(-8620,-230),145),
    "tight-bus-local-side": _Local(-2549,-2210,(-8030,-1940),80,(-8620,-230),145,True),
}


@dataclass(frozen=True)
class _ProcessorBand:
    """Contacts around the two RAM towers, with a bay inside the clock."""
    registers: tuple[int,int]
    bridge: tuple[int,int]
    flash_z: int
    front: int
    input_z: int
    capture_z: int
    ram: tuple[int,int] = (350,178)
    gpu_z: int = -3100
    east: bool = False
    storage: bool = False
    gpu_x: int = -3490
    queue_offset: int = 0
    logic: tuple[int,int] = (-6970,416)
    # The transverse command array grows in Y and Z from this corner.
    queue: tuple[int,int,int,int] | None = None
    clock: tuple[int,int] = (-8280,-2025)
    sampler: tuple[int,int,int] = (5880,6140,-680)
    panel: tuple[int,int] = (7450,6630)
    cpu_x: int = -8274
    video: tuple[int,int,int] = (5550,-3000,118)
    program: tuple[int,int] = (6320,136)
    direct: bool = False
    paired_controllers: bool = False
    central_control: bool = False
    latch_y: int | None = None
    storage_span: int | None = None
    cache_z: int = -2250
    ram_z: int = -2260
    # Lower north-west corner of the two transverse stack planes.
    processor_stacks: tuple[int,int] | None = None

    def against_cpu(self, edge):
        """Move both sides of a storage bay from the actual processor edge."""
        if self.storage_span is None:
            return self
        gpu = edge-self.storage_span
        x,y,_,pitch = self.queue
        return replace(self, gpu_z=gpu, queue=(x,y,gpu+6,pitch),
                       clock=self.clock if self.processor_stacks else (self.clock[0],edge-175),
                       cache_z=edge-400,ram_z=edge-410,
                       video=(self.video[0],gpu+180,self.video[2]),flash_z=edge+self.flash_z)


_ADJACENT = _ProcessorBand((-5400,750),(-350,418),-2590,1140,991,1090,
    ram=(-3770,125),gpu_x=-3873,gpu_z=-3640,storage=True,queue=(2430,75,-3570,16),
    direct=True,cpu_x=-8120,clock=(-8130,-2025),panel=(6960,6040),sampler=(5490,5740,-680),
    video=(5530,-3460,175),program=(5540,160))

# Keep the panel-side pins fixed as the input and bridge bodies get
# shallower. The shortest connector must still clear every vertical rise.
_FLUSH = replace(_ADJACENT,clock=(-8230,-2025),front=1055,capture_z=1016,bridge=(-350,374))
_PARALLEL = replace(_FLUSH,queue=(2430,58,-3634,16),video=(5475,-3460,175),
                    program=(5475,160),panel=(6646,6040),paired_controllers=True)
# The high part of the four queue approaches now passes over the far
# flash column. The last pass verifies every actual stair in both bundles.
_CROSSING = replace(_PARALLEL,clock=(-8200,-1925),panel=(6648,6040),
                    storage_span=1576,flash_z=-740)
_HUB = replace(_CROSSING,logic=(-3612,416),sampler=(5310,5535,-1230),central_control=True)


# Keep the two processor fronts on the original contact sides. A pair
# of low, staggered stack planes sits six blocks off the CPU under the
# higher operand buses. Clock control is just beyond its eastern end.
_SHELVES = replace(_HUB, cpu_x=-6921, gpu_x=-3041, latch_y=116,
                   clock=(2580,812), processor_stacks=(1560,-74),
                   input_z=1120, capture_z=1116, front=1155)

_PROCESSOR_BANDS = {
    "tight-bus-graphics-shelves": _SHELVES,
    "tight-bus-graphics-array": replace(_SHELVES,panel=(6648,5900),capture_z=630),
    "tight-bus-core": _ProcessorBand((-5480,735),(-350,640),310,991,952,930),
    "tight-bus-core-short": _ProcessorBand((-5220,727),(-350,542),278,971,910,867,(-280,160)),
    "tight-bus-core-east": _ProcessorBand((-5520,760),(-520,750),348,1070,1040,1030,east=True),
    "tight-bus-storage": _ProcessorBand((-5400,749),(-350,645),-2450,1140,1020,1090,
        ram=(-3770,125),gpu_x=-3890,gpu_z=-3440,queue_offset=-40,storage=True),
    "tight-bus-graphics": _ProcessorBand((-5370,749),(420,418),-2450,1140,1020,1090,
        ram=(-3770,125),gpu_x=-3873,gpu_z=-3800,storage=True,queue=(2430,75,-3730,16)),
    "tight-bus-graphics-flat": _ProcessorBand((-5370,749),(420,418),-2450,1140,1020,1090,
        ram=(-3770,125),gpu_x=-3873,gpu_z=-3800,storage=True,queue=(2600,76,-3300,16)),
    "tight-bus-graphics-row": _ProcessorBand((-5400,750),(-350,418),-2450,1140,1020,1090,
        ram=(-3770,125),gpu_x=-3873,gpu_z=-3640,storage=True,queue=(2430,75,-3570,16),direct=True),
    "tight-bus-graphics-close": _ADJACENT,
    "tight-bus-graphics-return": replace(_ADJACENT,clock=(-8280,-2025),cpu_x=-8274),
    "tight-bus-graphics-inset": replace(_FLUSH,front=1100,capture_z=1040,bridge=(-350,418)),
    "tight-bus-graphics-flush": _FLUSH,
    "tight-bus-graphics-stack": replace(_FLUSH,queue=(2430,58,-3634,16)),
    "tight-bus-graphics-stack-east": replace(_FLUSH,queue=(2490,58,-3634,16)),
    "tight-bus-graphics-parallel": _PARALLEL,
    "tight-bus-graphics-parallel-east": replace(_PARALLEL,clock=(-8200,-2025),panel=(6648,6040)),
    "tight-bus-graphics-overpass": _CROSSING,
    "tight-bus-graphics-inward": replace(_CROSSING,storage_span=1566,flash_z=-720),
    "tight-bus-graphics-hub": _HUB,
    "tight-bus-graphics-hub-front": replace(_HUB,front=1150),
    "tight-bus-graphics-layers": replace(_HUB,latch_y=50),
    "tight-bus-graphics-layers-high": replace(_HUB,latch_y=116),
}


def wiring_options(label,center):
    if label in _PROCESSOR_BANDS:
        band = _PROCESSOR_BANDS[label]
        kind = "graphics-row" if band.queue else "processor-storage" if band.storage else "processor-ram"
        if band.direct:
            kind = "direct-rows"
        if band.paired_controllers:
            kind = "parallel-rows"
        if band.central_control:
            kind = "central-rows"
        return dict(west_front=True,column_center=center-2930,column_pitch=2,height_buses=kind)
    if label in _ONBOARD:
        return dict(west_front=True,column_center=center-2930,column_pitch=2,height_buses="local-banks")
    if label in _TIERED:
        return dict(west_front=True,column_center=center-2930,column_pitch=2,height_buses="tiers")
    if label in _INLINE:
        return dict(west_front=True,column_center=center-1580,column_pitch=2,height_buses="ordered")
    if label in _FOLDED:
        _,pitch,dx,_ = _FOLDED[label]
        return dict(west_front=True,column_center=center+dx,column_pitch=pitch,
                    height_buses=label in ("tight-bus-levels","tight-bus-cache","tight-bus-cache-wide"))
    return dict(west_front=label in ("tight-bus-west","tight-bus-center"),
                column_center=center-900 if label=="tight-bus-center" else None)


def initial_clearance(label):
    if label in _PROCESSOR_BANDS:
        band = _PROCESSOR_BANDS[label]
        return band.front-max(band.input_z,band.capture_z,band.bridge[1],band.registers[1])
    if label in _ONBOARD:
        return _ONBOARD[label].gap
    if label in _TIERED:
        return _TIERED[label][-1]
    if label in _INLINE:
        return _INLINE[label][-1]
    if label in _FOLDED:
        return _FOLDED[label][-1]
    if label in _ELEVATED:
        return _ELEVATED[label][-1]
    return 16


def _positions(parts, minimum_y, *, video_west=False, inset=False, elevated=None):
    """Block offsets relative to the bus center, with fronts specified at Z.

    These lane starts were selected with the complete mapped pin vectors.
    Tier heights, bank widths, rear clearance and the precise origin move
    with each template. A different cut can make a lane unusable.
    """
    poses = {}
    shared = "u_registers" in parts

    def place(label, x, z, lift=0):
        name = "u_" + label
        size = parts[name].bounds.size
        poses[name] = Vec3(x, minimum_y + lift, z - size.z + 1)
        return size

    def stack(first, second, x, z, lift=0):
        below = place(first, x, z, lift)
        above = place(second, x, z, lift+below.y+2)
        return x + max(below.x, above.x) + 4

    if elevated in _PROCESSOR_BANDS:
        band = _PROCESSOR_BANDS[elevated]
        place("cpu",band.cpu_x if band.queue else -8320,-80 if band.queue else -40)
        band = band.against_cpu(poses["u_cpu"].z)
        place("registers",*band.registers)
        cx,cz = band.clock
        clock = place("clock_control",cx,cz)
        # Interleave the data and call stack decoders in the upper
        # opening. Their storage cells and control towers stay separate.
        start,lower,step = (3075,237,16) if band.east else (328,233,17)
        start_z = 245 if getattr(parts["u_clock_control"],"return_clock",False) else 574
        for i,key in enumerate(("call_stack","data_stack")):
            depth = parts["u_"+key].bounds.size.z
            if band.processor_stacks:
                x,z = band.processor_stacks
                place(key,x,z+depth-1+16*i,16*i)
            else:
                place(key,cx+start+16*i,cz-clock.z+start_z+depth,lower+step*i)
        gpu = place("gpu",band.gpu_x,band.gpu_z)
        if band.queue:
            qx,y,qz,rise = band.queue
            for i in range(4):
                key = f"gpu_queue_{i}"
                depth = parts["u_"+key].bounds.size.z
                place(key,qx,qz+16*i+depth-1,y-minimum_y+rise*i)
        else:
            qx = band.gpu_x+gpu.x+25
            qz = band.gpu_z+band.queue_offset
            second = stack("gpu_queue_0","gpu_queue_1",qx,qz)
            stack("gpu_queue_2","gpu_queue_3",second,qz)
        place("cache",-2890,band.cache_z,140)
        if band.storage:
            # The stores occupy the gap between processors. Addresses
            # and data enter from opposite ends, with independent rises.
            place("ram",band.ram[0],band.ram_z,band.ram[1])
            place("vram",*(band.video if band.queue else (5550,-2420,118)))
            place("flash",band.program[0],band.flash_z,band.program[1])
            place("input",band.panel[0],band.input_z)
            place("input_capture",band.panel[1],band.capture_z,19)
            sample,pulse,edge = band.sampler
            place("panel_sample",sample,edge,135)
            lift = 84 if band.latch_y is None else band.latch_y-minimum_y
            place("panel_pulse",pulse,edge,lift)
        else:
            place("ram",band.ram[0],-2680,band.ram[1])
            place("vram",5180,-2250,118)
            place("input",7350,band.input_z)
            place("input_capture",6650,band.capture_z,19)
            place("panel_sample",6050,-620,135)
            place("panel_pulse",6310,-620,84)
            place("flash",-1440,band.flash_z,6)
        place("shell_logic",*band.logic,4)
        place("display_bridge",*band.bridge)
        return poses

    if elevated in _TIERED or elevated in _ONBOARD:
        local = _ONBOARD.get(elevated)
        if local:
            gpu_z = local.gpu_z
            timer_x,timer_z = local.timer
            reg_x,register_z,screen_x,screen_z = -5220,1960,-520,860
        else:
            gpu_z,register_z,_ = _TIERED[elevated]
            timer_x,timer_z,reg_x,screen_x,screen_z = -11220,-2710,-5220,2000,880
        place("cpu",-8320,-40)
        place("registers",reg_x,register_z)
        place("clock_control",timer_x,timer_z)
        gpu = place("gpu",-3490,gpu_z)
        qx = -3490+gpu.x+25
        middle = stack("gpu_queue_0","gpu_queue_1",qx,gpu_z)
        stack("gpu_queue_2","gpu_queue_3",middle,gpu_z)
        if local:
            place("cache",-1970,local.adapters_z,local.lift)
            place("vram",2240,local.adapters_z,local.lift)
        else:
            lift = sum(parts["u_gpu_queue_"+str(i)].bounds.size.y+2 for i in (0,1))
            place("vram",qx,gpu_z,lift)
            place("cache",-3300,300,6)
        stack("call_stack","data_stack",*(local.stack if local else (-8870,-240)))
        if local and local.side:
            # Preserve a side channel for acknowledgement and sampling.
            # The two narrow sides expose all 177 pins at original Y.
            place("input",7350,2030)
            place("input_capture",6650,1080,19)
            place("panel_sample",6050,-620,135)
            place("panel_pulse",6310,-620,84)
        else:
            place("input",5520,-780)
            place("input_capture",5520,-80,19)
            place("panel_sample",5305,-80,135)
            place("panel_pulse",5498,-80,84)
        # Lift adjacent controller outlets to avoid broadside dust
        # contact with the vertical screen decoder and processor leads.
        place("shell_logic",-6970,416,4)
        place("ram",-2290,475,6)
        place("flash",-1440,475,6)
        place("display_bridge",screen_x,screen_z)
        return poses
    if elevated in _INLINE:
        gpu_z, clock_z, stack_z, _ = _INLINE[elevated]
        # The CPU faces the external program banks. Its memory pins
        # emerge on the west of the new frame, next to the cache decoder.
        # The three-tier counter fits alongside the graphics processor.
        place("cpu",-8800,-40)
        place("registers",-10400,-1190)
        place("clock_control",-11220,clock_z)
        gpu = place("gpu",-3490,gpu_z)
        qx = -3490+gpu.x+25
        middle = stack("gpu_queue_0","gpu_queue_1",qx,gpu_z)
        stack("gpu_queue_2","gpu_queue_3",middle,gpu_z)
        lift = sum(parts["u_gpu_queue_"+str(i)].bounds.size.y+2 for i in (0,1))
        place("vram",qx,gpu_z,lift)
        stack("call_stack","data_stack",8110,stack_z)
        place("input",5020,-1060)
        place("input_capture",5020,-80)
        place("panel_sample",4805,-80,135)
        place("panel_pulse",4998,-80,84)
        place("shell_logic",-7220,640)
        place("cache",-7890,280)
        place("ram",-3310,610)
        place("flash",-2460,610)
        place("display_bridge",920,820)
        return poses
    if elevated in ("tight-bus-cache","tight-bus-cache-wide"):
        # Put the processor's fetch and load/store contacts at the front
        # edge, close to the execution cache. The GPU queue and controller
        # move with the GPU. Complete circuits keep their original ports.
        place("cpu",-9120,-40)
        place("registers",-10780,-1260)
        place("clock_control",-11700,-2630)
        gpu = place("gpu",-4860,-4900)
        qx = -4860+gpu.x+24
        middle = stack("gpu_queue_0","gpu_queue_1",qx,-4900,65)
        stack("gpu_queue_2","gpu_queue_3",middle,-4900,65)
        lift = 65+sum(parts["u_gpu_queue_"+str(i)].bounds.size.y+2 for i in (0,1))
        place("vram",qx,-4900,lift)
        stack("call_stack","data_stack",7310,-4900,65)
        place("input",5670,-1060)
        place("input_capture",5670,-80)
        place("panel_sample",5438,-80,135)
        place("panel_pulse",5630,-80,84)
        place("shell_logic",-4750,740)
        place("cache",-740,320)
        place("ram",-50,380)
        place("flash",800,380)
        place("display_bridge",3072,750)
        return poses
    if elevated in _FOLDED:
        tower = _FOLDED[elevated][0]
        clock = place("clock_control",-11700,-2610)
        cpu_x = -6710 if elevated=="tight-bus-levels" else -7200
        place("cpu",cpu_x,-2610-clock.z+1-128)
        gpu = place("gpu",-4390,-40)
        qx = -4390+gpu.x+23
        middle = stack("gpu_queue_0","gpu_queue_1",qx,-40)
        stack("gpu_queue_2","gpu_queue_3",middle,-40)
        place("input",-10900,-1050)
        place("input_capture",-10900,-80)
        place("panel_sample",-11120,-80,135)
        place("panel_pulse",-10920,-80,84)
        place("shell_logic",-2600,800)
        place("display_bridge",-5060,745)
        if tower:
            place("registers",-8970,-5800)
            stack("call_stack","data_stack",7450,-410)
            height = sum(parts["u_gpu_queue_"+str(i)].bounds.size.y+2 for i in (0,1))
            place("vram",qx,-40,height)
            level = 0
            for controller in ("flash","ram","cache"):
                level += place(controller,7830,0,level).y+2
        else:
            place("registers",-7200,1220)
            stack("call_stack","data_stack",7300,-730)
            place("vram",5500,440)
            for controller,x in (("cache",7460),("ram",8060),("flash",8910)):
                place(controller,x,0)
        return poses

    # Narrow, independently routed front bank. The position of the GPU
    # determines the location of its four private command banks.
    gpu_x = -8030 if video_west else -4096
    gpu = place("gpu", gpu_x, -40)
    queue_x = gpu_x - (592 if video_west else 614)
    middle = stack("gpu_queue_0", "gpu_queue_1", queue_x, -40)
    stack("gpu_queue_2", "gpu_queue_3", middle, -40)
    if video_west:
        stack("call_stack", "data_stack", gpu_x-1290, -476)
    elif shared:
        stack("call_stack", "data_stack", max(gpu_x + gpu.x + 19, 9110), -800)
    else:
        stack("call_stack", "data_stack", -16800, 0)

    # Avoid sending controller and keyboard return leads across the command banks.
    fifo_x = gpu_x + gpu.x + 47 if video_west else -11720
    place("input", fifo_x, -1100)
    capture = place("input_capture", fifo_x, -144)
    place("panel_sample", fifo_x + 1020, -144, capture.y + 2)
    place("panel_pulse", fifo_x + 4660, -144, 84)
    place("display_bridge", 5930 if video_west else 4660, 840 if video_west else 730)
    place("shell_logic", -120 if inset else 0, 780)
    if video_west:
        place("vram", -4700, 1340)
    elif inset:
        place("vram", -6950, 900)
    else:
        place("vram", -6450, 1250 if shared else 1420)
    place("cache", -14900, 0)
    place("ram", -14300, 0)
    place("flash", -13450, 0)
    if shared:
        if video_west:
            place("registers", -11280, 800)
        elif inset:
            place("registers", -9100, 1070)
        else:
            place("registers", -9700, 1350)

    # The tall western clock tower stays beside the FIFO. The eastern arm
    # needs only the counter's own low outlet and feedback keepouts.
    clock_front = min(-3060, -40 - gpu.z - 114)
    clock = place("clock_control", -11700, clock_front)
    clearance = (940 if inset else 160) if shared else 2100
    place("cpu", -16000 if shared else -19700, clock_front-clock.z+1-clearance)
    if elevated:
        x,bank,bank_z,video,video_z,_ = _ELEVATED[elevated]
        # The new processor's data ports face east. Its debug/bypass
        # signals and the front of the command FIFO remain on the west.
        place("cpu", x, clock_front-clock.z+1-clearance)
        place("registers",bank,bank_z)
        place("panel_pulse",fifo_x-24,-144,84)
        place("vram",video,video_z)
        place("cache",7700,0)
        place("ram",8300,0)
        place("flash",9150,0)
    return poses


def controller_bands(parts, *, center, minimum_y, roof, layouts=None):
    from .hardware.plate_clock import PlateClock
    if (set(parts) - {"u_registers"} != _REQUIRED
            or type(parts["u_clock_control"]) not in (ClockControlPartition,PlateClock)):
        return
    base = dict(parts)
    plate = type(parts["u_clock_control"]) is PlateClock
    if plate:
        if "u_registers" not in parts:
            return
        designs = [(k,dict(elevated=k)) for k,v in _PROCESSOR_BANDS.items() if v.processor_stacks]
    else:
        base["u_clock_control"] = replace(parts["u_clock_control"], share_counter_space=True)
        designs = [("tight-bus", {})]
    if not plate and "u_registers" in parts:
        cpu = parts["u_cpu"]
        raised = all(p.y >= minimum_y+300 for bank in (cpu.input_ports,cpu.output_ports)
                     for pins in bank.values() for p in pins)
        if raised:
            designs = [(name,dict(elevated=name)) for name in _ELEVATED]
            if (cpu.bounds.size.x<20000 and parts["u_gpu"].bounds.size.z<=2180
                    and parts["u_input"].bounds.size.x<=6400):
                designs = [(name,dict(elevated=name)) for name in _FOLDED] + designs
                if parts["u_clock_control"].narrow_clock:
                    designs = [(name,dict(elevated=name)) for name in _INLINE] + designs
        if ((parts["u_clock_control"].narrow_clock or parts["u_clock_control"].tall_clock)
                and cpu.bounds.size.x<=13569
                and parts["u_gpu"].bounds.size.x<=10725
                and parts["u_shell_logic"].bounds.size.y<=260
                and parts["u_display_bridge"].bounds.size.y<=287
                and parts["u_input_capture"].bounds.size.z<=658):
            fits = (_PROCESSOR_BANDS|_ONBOARD) if parts["u_clock_control"].tall_clock else _TIERED
            designs = [(name,dict(elevated=name)) for name in fits] + designs
        else:
            designs.extend((("tight-bus-inset", dict(inset=True)), ("tight-bus-video", dict(video_west=True))))
    for label, options in designs:
        if layouts is not None and label not in layouts:
            continue
        active = base
        inner = _PROCESSOR_BANDS.get(label)
        if inner and bool(inner.processor_stacks)!=plate:
            continue
        if inner or label in _ONBOARD and _ONBOARD[label].side:
            from .hardware.side_ports import SidePorts
            from .hardware.capture_matrix import CaptureMatrix
            capture = base["u_input_capture"]
            active = dict(base,u_input=SidePorts(base["u_input"],1),
                          u_input_capture=(capture.turned(1) if type(capture) is CaptureMatrix
                                           else SidePorts(capture,1)))
        if inner:
            if inner.latch_y is not None:
                from .hardware.input_latch_bank import COMPACT_PITCH,InputLatchBank
                latch = base["u_panel_pulse"]
                if not isinstance(latch,InputLatchBank):
                    continue
                active["u_panel_pulse"] = replace(latch,pitch=COMPACT_PITCH)
            if inner.processor_stacks:
                from .hardware.command_banks import QueueBank
                active.update({key:QueueBank(base[key]) for key in ("u_call_stack","u_data_stack")})
            else:
                active["u_clock_control"] = replace(base["u_clock_control"],stack_bay=True,
                                                    east_stack_bay=inner.east)
            if inner.queue:
                from .hardware.command_banks import QUEUES,QueueBank
                active.update({key:QueueBank(base[key]) for key in QUEUES})
        targets = _positions(active, minimum_y, **options)
        if any(targets[k].y + p.bounds.size.y - 1 > min(roof, p.maximum_y)
               for k, p in active.items()):
            continue
        shifts = {k: Vec3(center.x + pos.x - active[k].bounds.min.x,
                          pos.y - active[k].bounds.min.y, center.z + pos.z - active[k].bounds.min.z)
                  for k, pos in targets.items()}
        if label in ("tight-bus-cache","tight-bus-cache-wide"):
            active = dict(base,u_clock_control=replace(base["u_clock_control"],
                          counter_underpass=True,counter_shelf=True))
        group = _translate(active, shifts)
        def boxes(part):
            return part.collision_boxes if part is group["u_clock_control"] else (part.bounds,)
        def overlaps(left,right):
            from .hardware.command_banks import QueueBank
            if type(left) is type(right) and type(left) in (StackBank,QueueBank):
                return not left.isolated_from(right)
            return any(a.intersects(b) for a in boxes(left) for b in boxes(right))
        if not any(overlaps(a,b) for a,b in combinations(group.values(), 2)):
            yield label, group
