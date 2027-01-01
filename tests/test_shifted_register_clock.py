"""Keep register-bank lead delays through the final device alignment."""
from shamaos.bounded_system import BoundedShell, BoundedSystemLogic
from shamaos.hardware.external_router import ExternalNet
from shamaos.hardware.fabric_routes import FabricRoutes, _bounds
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.register_leads import RegisterEscape, RegisterShellTile
from shamaos.hardware.route_timing import delay_reader
from shamaos.hardware.shell_clock import _program_shell
from shamaos.model import Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from shamaos.system_compaction import _shift_logic


def test_translated_register_leads_replay_the_same_matched_clock():
    source = Vec3(48,5,128)
    sinks = Vec3(146,8,128), Vec3(264,9,128)

    class Receiver:
        input_ports = {"clk":sinks}
        def input_clock_loads(self):
            return {("clk",0):(0,3), ("clk",1):(10,7)}

    points = source, *sinks
    endpoints = tuple(Endpoint(f"macro:r[{i}]","clk",p,i==0) for i,p in enumerate(points))
    net = RoutedNet(5,endpoints[0],endpoints[1:],0)
    physical = PhysicalNetlist("probe",Vec3(0,2,0),{},{},{},{},(net,),(),
                               routing_branch_y=36,routing_trunk_y=40,minimum_build_y=2)
    arms = {p:RegisterEscape(p,138+8*i,x) for i,(p,x) in enumerate(zip(points,(6,224,350),strict=True))}
    wires = (ExternalNet("shell-bit-5",source,sinks),)
    rows = (12,)
    plan = FabricRoutes(wires,"register",36,40,4,rows,arms,_bounds(arms,rows,36,40))
    original = _program_shell(physical,{"receiver":Receiver()},plan)
    assert original.tile.overrides
    routing = RoutingInterfaces(dict.fromkeys(points,("south",)),(),{},(),2)
    board = BoundedSystemLogic(BoundedShell(physical,routing,{},319,None,original),())
    delta = Vec3(876,0,-2304)
    moved = _shift_logic(board,delta).shell.wiring
    assert isinstance(moved.tile,RegisterShellTile)
    assert moved.timing == original.timing
    def delays(tile):
        return [x.ticks for x in delay_reader(tile)(tile.physical.nets[0])]
    assert delays(original.tile) == delays(moved.tile)
    expected = {p.offset(delta.x,0,delta.z):state for p,state in
                _literal_states(original.iter_placements("test")).items()}
    assert _literal_states(moved.iter_placements("test")) == expected
