//! JSON harness around the actual MCHPRS redstone simulator. No logic-cell
//! functions are implemented here: generated Minecraft blocks drive all work.
use mchprs_blocks::blocks::Block;
use mchprs_blocks::{BlockFace, BlockPos};
use mchprs_world::{testing::TestWorld, World};
use serde::Deserialize;
use std::collections::HashMap;
use std::io::{self, BufReader};
#[cfg(feature = "owned_compiler")]
use mchprs_redpiler::{Compiler, CompilerOptions};

#[derive(Deserialize)]
struct JsonPlacement {
    pos: [i32; 3],
    name: String,
    properties: HashMap<String, String>,
}

#[derive(Deserialize)]
#[serde(from = "JsonPlacement")]
struct Placement {
    pos: [i32; 3],
    block: Block,
}

impl From<JsonPlacement> for Placement {
    fn from(placement: JsonPlacement) -> Self {
        // Resolve the actual engine block state while reading each JSON
        // object. Do not retain millions of identical names and property
        // HashMaps alongside the initialized world.
        let mut block = Block::from_name(&placement.name)
            .unwrap_or_else(|| panic!("MCHPRS does not implement {}", placement.name));
        block.set_properties(placement.properties.iter().map(|(k, v)| (k.as_str(), v.as_str())).collect());
        Self { pos: placement.pos, block }
    }
}

#[derive(Deserialize)]
struct Step {
    #[serde(default)]
    drive: HashMap<String, bool>,
    #[serde(default)]
    use_blocks: Vec<[i32; 3]>,
    ticks: usize,
    #[serde(default)]
    expect: HashMap<String, bool>,
    #[serde(default)]
    continuous: bool,
}

#[derive(Deserialize)]
struct Case {
    #[serde(default)]
    backend: Backend,
    blocks: Vec<Placement>,
    #[serde(default)]
    inputs: HashMap<String, [i32; 3]>,
    outputs: HashMap<String, [i32; 3]>,
    #[serde(default = "default_initial_ticks")]
    initial_ticks: usize,
    #[serde(default)]
    capture_trace: bool,
    #[serde(default)]
    measure_activity: bool,
    steps: Vec<Step>,
}

fn default_initial_ticks() -> usize { 32 }
fn pos(p: [i32; 3]) -> BlockPos { BlockPos::new(p[0], p[1], p[2]) }

#[derive(Clone, Copy, Default, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Backend {
    #[default]
    Interpreted,
    Compiled,
}

enum Runtime {
    Interpreted,
    #[cfg(feature = "owned_compiler")]
    Compiled {
        compiler: Box<Compiler>,
        bounds: (BlockPos, BlockPos),
        observations_dirty: bool,
    },
}

impl Runtime {
    fn new(world: &mut TestWorld, backend: Backend) -> Self {
        Self::new_with_provenance(world, backend, option_env!("SHAMA_COMPILER_PATCH_SHA256"))
    }

    fn new_with_provenance(_world: &mut TestWorld, backend: Backend, _provenance: Option<&str>) -> Self {
        match backend {
            Backend::Interpreted => Self::Interpreted,
            Backend::Compiled => {
                #[cfg(feature = "owned_compiler")]
                {
                    let patch = _provenance.expect("owned compiler patch provenance is required");
                    assert!(patch.len() == 64 && patch.bytes().all(|byte| byte.is_ascii_hexdigit()),
                        "invalid owned compiler patch provenance");
                    let world = _world;
                    let mut compiler = Box::<Compiler>::default();
                    let bounds = (BlockPos::new(0, 0, 0), BlockPos::new(
                        world.x_size * 16 - 1, world.y_size * 16 - 1, world.z_size * 16 - 1));
                    // Transfer the actual initialization queue exactly once.
                    // Only the selected backend owns scheduled ticks thereafter.
                    let pending = std::mem::take(&mut world.to_be_ticked);
                    // Keep optimization off so every wire state remains observable.
                    compiler.compile(world, bounds, CompilerOptions::default(), pending, Default::default());
                    assert!(compiler.is_active(), "native Direct graph compilation did not complete");
                    compiler.flush(world);
                    Self::Compiled { compiler, bounds, observations_dirty: false }
                }
                #[cfg(not(feature = "owned_compiler"))]
                panic!("compiled backend requires a prepared owned engine (--features owned_compiler)")
            }
        }
    }

    fn tick(&mut self, world: &mut TestWorld) {
        match self {
            Self::Interpreted => tick(world),
            #[cfg(feature = "owned_compiler")]
            Self::Compiled { compiler, observations_dirty, .. } => {
                compiler.tick();
                compiler.flush(world);
                *observations_dirty = true;
            }
        }
    }

    fn use_block(&mut self, world: &mut TestWorld, p: BlockPos) {
        match self {
            Self::Interpreted => use_block(world, p),
            #[cfg(feature = "owned_compiler")]
            Self::Compiled { compiler, observations_dirty, .. } => {
                assert!(matches!(world.get_block(p), Block::Lever { .. } | Block::StoneButton { .. }),
                    "compiled use_blocks requires a lever or stone button: {p:?}");
                compiler.on_use_block(p);
                compiler.flush(world);
                *observations_dirty = true;
            }
        }
    }

    fn publish_observations(&mut self, _world: &mut TestWorld, _needs_block_entities: bool) {
        #[cfg(feature = "owned_compiler")]
        if let Self::Compiled { compiler, bounds, observations_dirty } = self {
            if !_needs_block_entities || !*observations_dirty {
                return;
            }
            let world = _world;
            assert!(world.to_be_ticked.is_empty(), "interpreted tick queue acquired ticks during compiled execution");
            // The pinned Direct backend flushes block states, but publishes
            // live comparator strengths only on reset. Use that native path;
            // recomputing from current inputs would skip pending tick delays.
            // Reset/recompile preserves the same bounds, state and remaining
            // tick delays without advancing time. Publish once for all outputs.
            compiler.reset(world, *bounds);
            let pending = std::mem::take(&mut world.to_be_ticked);
            compiler.compile(world, *bounds, CompilerOptions::default(), pending, Default::default());
            assert!(compiler.is_active(), "native Direct graph recompilation did not complete");
            compiler.flush(world);
            *observations_dirty = false;
        }
    }

    fn has_pending_ticks(&mut self, world: &TestWorld) -> bool {
        match self {
            Self::Interpreted => !world.to_be_ticked.is_empty(),
            #[cfg(feature = "owned_compiler")]
            Self::Compiled { compiler, .. } => {
                assert!(world.to_be_ticked.is_empty(), "interpreted tick queue acquired ticks during compiled execution");
                let pending=compiler.has_pending_ticks();
                assert_eq!(pending,compiler.pending_tick_count()!=0,"owned compiler queue API mismatch");
                pending
            }
        }
    }

    fn name(&self) -> &'static str {
        match self {
            Self::Interpreted => "interpreted",
            #[cfg(feature = "owned_compiler")]
            Self::Compiled { .. } => "compiled_direct",
        }
    }
}

fn validate_backend(case: &Case, world: &TestWorld) {
    if case.backend == Backend::Compiled {
        assert!(!case.measure_activity, "activity requires the interpreted tick queue");
        assert!(cfg!(feature = "owned_compiler"), "compiled backend requires a prepared owned engine (--features owned_compiler)");
        for step in &case.steps {
            assert!(step.drive.is_empty(), "compiled backend does not support drive topology changes; use actual lever/button blocks");
            for point in &step.use_blocks {
                assert!(matches!(world.get_block(pos(*point)), Block::Lever { .. } | Block::StoneButton { .. }),
                    "compiled use_blocks requires a lever or stone button: {point:?}");
            }
        }
    }
}

fn tick(world: &mut TestWorld) {
    tick_events(world);
}

fn tick_events(world: &mut TestWorld) -> usize {
    let mut count = 0;
    world.to_be_ticked.sort_by_key(|entry| (entry.ticks_left, entry.tick_priority));
    for entry in &mut world.to_be_ticked {
        entry.ticks_left = entry.ticks_left.saturating_sub(1);
    }
    while world.to_be_ticked.first().is_some_and(|entry| entry.ticks_left == 0) {
        let entry = world.to_be_ticked.remove(0);
        mchprs_redstone::tick(world.get_block(entry.pos), world, entry.pos);
        count += 1;
    }
    count
}

fn use_block(world: &mut TestWorld, p: BlockPos) {
    assert!(mchprs_redstone::on_use(world.get_block(p), world, p),
        "use_blocks must address an actual supported actuator: {p:?}");
}

fn powered(world: &TestWorld, p: BlockPos) -> bool {
    match world.get_block(p) {
        Block::RedstoneWire(wire) => wire.power > 0,
        Block::Repeater(rep) => rep.powered,
        Block::RedstoneLamp { lit } => lit,
        Block::RedstoneTorch { lit } | Block::RedstoneWallTorch { lit, .. } => lit,
        block => mchprs_redstone::get_redstone_power(block, world, p, BlockFace::Top) > 0,
    }
}

fn verify(world: &TestWorld, case: &Case, expected: &HashMap<String, bool>, index: usize, tick: usize) {
    for (name, value) in expected {
        let p = pos(*case.outputs.get(name).expect("unknown output name"));
        assert_eq!(powered(world, p), *value,
            "step={index} tick={tick} output={name} block={:?}", world.get_block(p));
    }
}

fn main() {
    // Streaming input avoids retaining a second full-sized JSON copy during
    // world construction. Placement order and every block property remain
    // unchanged, including repeated writes to the same position.
    let mut case: Case = serde_json::from_reader(BufReader::new(io::stdin().lock())).expect("case JSON");
    assert!(!case.blocks.is_empty());
    let max_x = case.blocks.iter().map(|b| b.pos[0]).max().unwrap() + 32;
    let max_y = case.blocks.iter().map(|b| b.pos[1]).max().unwrap() + 32;
    let max_z = case.blocks.iter().map(|b| b.pos[2]).max().unwrap() + 32;
    let mut world = TestWorld::new(max_x / 16 + 1, max_y / 16 + 1, max_z / 16 + 1);
    for placement in &case.blocks {
        assert!(placement.pos.iter().all(|coordinate| *coordinate >= 0), "negative fixture coordinate");
        world.set_block(pos(placement.pos), placement.block);
    }
    validate_backend(&case, &world);
    // A complete neighbor-update pass starts preplaced clocks/torches and
    // normalizes wire states, followed by the simulator's scheduled tick queue.
    for placement in &case.blocks {
        let p = pos(placement.pos);
        mchprs_redstone::update(world.get_block(p), &mut world, p);
        mchprs_redstone::update_surrounding_blocks(&mut world, p);
    }
    // Solid-block power queries can read adjacent comparator block entities.
    // State-backed observations keep the ordinary cheap flush-only path.
    let needs_block_entities = case.blocks.iter().any(|placement| matches!(placement.block, Block::Comparator(_)))
        && case.outputs.values().any(|point| world.get_block(pos(*point)).is_solid());
    // Sample each original position once, even across shared gate contacts.
    // Driver blocks in the test harness do not belong to the circuit.
    let mut sampled = Vec::new();
    if case.measure_activity {
        let mut points: Vec<_> = case.blocks.iter().map(|b| b.pos).collect();
        points.sort_unstable();
        points.dedup();
        sampled.extend(points.into_iter().map(|p| (pos(p), Block::Air)));
    }
    case.blocks.clear();
    case.blocks.shrink_to_fit();
    let mut runtime = Runtime::new(&mut world, case.backend);
    for _ in 0..case.initial_ticks { runtime.tick(&mut world); }
    let mut total_ticks = case.initial_ticks;
    for (p, previous) in &mut sampled {
        *previous = world.get_block(*p);
    }
    let mut events = 0_u64;
    let mut changes = 0_u64;
    let mut peak_changes = 0_u64;
    let mut traces: HashMap<String, Vec<bool>> = case.outputs.keys().map(|name| (name.clone(), Vec::new())).collect();
    for (index, step) in case.steps.iter().enumerate() {
        for (name, value) in &step.drive {
            let pin = pos(*case.inputs.get(name).expect("unknown input name"));
            let driver = pin.offset(BlockFace::South);
            world.set_block(driver, if *value { Block::RedstoneBlock } else { Block::Air });
            mchprs_redstone::update_surrounding_blocks(&mut world, driver);
        }
        for point in &step.use_blocks {
            runtime.use_block(&mut world, pos(*point));
        }
        for offset in 0..step.ticks {
            if case.measure_activity {
                events += tick_events(&mut world) as u64;
                let mut changed = 0_u64;
                for (p, previous) in &mut sampled {
                    let current = world.get_block(*p);
                    if current != *previous {
                        changed += 1;
                        *previous = current;
                    }
                }
                changes += changed;
                peak_changes = peak_changes.max(changed);
            } else {
                runtime.tick(&mut world);
            }
            total_ticks += 1;
            if case.capture_trace || step.continuous {
                runtime.publish_observations(&mut world, needs_block_entities);
            }
            if case.capture_trace {
                for (name, point) in &case.outputs {
                    traces.get_mut(name).unwrap().push(powered(&world, pos(*point)));
                }
            }
            if step.continuous { verify(&world, &case, &step.expect, index, offset); }
        }
        if !step.expect.is_empty() {
            runtime.publish_observations(&mut world, needs_block_entities);
        }
        verify(&world, &case, &step.expect, index, step.ticks);
    }
    let mut report = serde_json::json!({
        "runtime": "MCHPRS redstone", "revision": "f9e10d2572116bf5dcb9a36a305f28e40641a61a",
        "steps": case.steps.len(), "ticks": total_ticks, "status": "passed", "traces": traces,
        "owned_compiler_patch_sha256":if cfg!(feature="owned_compiler") {option_env!("SHAMA_COMPILER_PATCH_SHA256")} else {None},
        "backend": runtime.name(), "has_pending_ticks_after_scenario": runtime.has_pending_ticks(&world),
    });
    if case.measure_activity {
        report["activity"] = serde_json::json!({
            "positions": sampled.len(), "ticks": total_ticks - case.initial_ticks,
            "scheduled_events": events, "end_of_tick_state_changes": changes,
            "peak_state_changes": peak_changes,
        });
    }
    println!("{report}");
}

#[cfg(test)]
mod tests {
    use super::*;
    use mchprs_blocks::BlockDirection;
    use mchprs_blocks::blocks::LeverFace;

    fn backends() -> Vec<Backend> {
        let mut backends = vec![Backend::Interpreted];
        if cfg!(feature = "owned_compiler") {
            backends.push(Backend::Compiled);
        }
        backends
    }

    fn mounted_world(p: BlockPos, face: LeverFace, facing: BlockDirection) -> TestWorld {
        let mut world = TestWorld::new(3, 3, 3);
        let support = match face {
            LeverFace::Floor => p.offset(BlockFace::Bottom),
            LeverFace::Ceiling => p.offset(BlockFace::Top),
            LeverFace::Wall => p.offset(facing.opposite().block_face()),
        };
        world.set_block(support, Block::Stone);
        world
    }

    #[cfg(not(feature = "owned_compiler"))]
    #[test]
    #[should_panic(expected = "compiled backend requires a prepared owned engine (--features owned_compiler)")]
    fn compiled_backend_requires_the_explicit_cargo_feature() {
        let mut world = TestWorld::new(3, 3, 3);
        Runtime::new(&mut world, Backend::Compiled);
    }

    #[test]
    fn native_lever_uses_preserve_mount_facing_and_identity() {
        let p = BlockPos::new(16, 16, 16);
        for backend in backends() {
            for face in [LeverFace::Floor, LeverFace::Wall, LeverFace::Ceiling] {
                for facing in [
                    BlockDirection::North,
                    BlockDirection::East,
                    BlockDirection::South,
                    BlockDirection::West,
                ] {
                    let mut world = mounted_world(p, face, facing);
                    let off = Block::Lever {
                        face,
                        facing,
                        powered: false,
                    };
                    let on = Block::Lever {
                        face,
                        facing,
                        powered: true,
                    };
                    world.set_block(p, off);
                    let mut runtime = Runtime::new(&mut world, backend);
                    runtime.use_block(&mut world, p);
                    assert_eq!(world.get_block(p), on);
                    for _ in 0..20 {
                        runtime.tick(&mut world);
                    }
                    assert_eq!(world.get_block(p), on);
                    runtime.use_block(&mut world, p);
                    assert_eq!(world.get_block(p), off);
                    assert!(!runtime.has_pending_ticks(&world));
                }
            }
        }
    }

    #[test]
    fn native_button_uses_keep_properties_and_the_original_scheduled_release() {
        let p = BlockPos::new(16, 16, 16);
        for backend in backends() {
            for face in [LeverFace::Floor, LeverFace::Wall, LeverFace::Ceiling] {
                for facing in [
                    BlockDirection::North,
                    BlockDirection::East,
                    BlockDirection::South,
                    BlockDirection::West,
                ] {
                    let mut world = mounted_world(p, face, facing);
                    let off = Block::StoneButton {
                        face,
                        facing,
                        powered: false,
                    };
                    let on = Block::StoneButton {
                        face,
                        facing,
                        powered: true,
                    };
                    world.set_block(p, off);
                    let mut runtime = Runtime::new(&mut world, backend);
                    runtime.use_block(&mut world, p);
                    assert_eq!(world.get_block(p), on);
                    assert!(runtime.has_pending_ticks(&world));
                    if backend == Backend::Interpreted {
                        assert_eq!(world.to_be_ticked.len(), 1);
                        assert_eq!(world.to_be_ticked[0].pos, p);
                        assert_eq!(world.to_be_ticked[0].ticks_left, 10);
                    }
                    for _ in 0..4 {
                        runtime.tick(&mut world);
                    }
                    runtime.use_block(&mut world, p);
                    if backend == Backend::Interpreted {
                        assert_eq!(world.to_be_ticked.len(), 1);
                        assert_eq!(world.to_be_ticked[0].ticks_left, 6);
                    }
                    for _ in 0..5 {
                        runtime.tick(&mut world);
                    }
                    assert_eq!(world.get_block(p), on);
                    runtime.tick(&mut world);
                    assert_eq!(world.get_block(p), off);
                    assert!(!runtime.has_pending_ticks(&world));
                    runtime.use_block(&mut world, p);
                    runtime.use_block(&mut world, p);
                    if backend == Backend::Interpreted {
                        assert_eq!(world.to_be_ticked.len(), 1);
                    }
                    for _ in 0..10 {
                        runtime.tick(&mut world);
                    }
                    assert_eq!(world.get_block(p), off);
                    assert!(!runtime.has_pending_ticks(&world));
                }
            }
        }
    }

    #[cfg(feature = "owned_compiler")]
    #[test]
    fn comparator_publication_preserves_strength_only_transitions_and_native_tick_delays() {
        use mchprs_blocks::block_entities::BlockEntity;

        fn strength(world: &TestWorld, point: BlockPos) -> u8 {
            match world.get_block_entity(point) {
                Some(BlockEntity::Comparator { output_strength }) => *output_strength,
                other => panic!("missing published comparator state: {other:?}"),
            }
        }

        let comparator = BlockPos::new(16, 16, 16);
        let strong = BlockPos::new(17, 16, 17);
        let button = BlockPos::new(20, 16, 20);
        let lever = Block::Lever { face: LeverFace::Floor, facing: BlockDirection::South, powered: false };
        for backend in backends() {
            let mut world = TestWorld::new(4, 3, 4);
            let mut comparator_block = Block::from_name("minecraft:comparator").unwrap();
            comparator_block.set_properties([("facing", "south")].into_iter().collect());
            let mut blocks = vec![
                (comparator, comparator_block), (comparator.offset(BlockFace::North), Block::Stone),
                (strong, lever),
                (button, Block::StoneButton { face: LeverFace::Floor, facing: BlockDirection::South, powered: false }),
                (BlockPos::new(16, 16, 26), Block::RedstoneBlock),
            ];
            // A permanent strength-seven rear input remains powered when the
            // adjacent lever stops overriding it with strength fifteen.
            for z in 17..=25 {
                blocks.push((BlockPos::new(16, 16, z), Block::RedstoneWire(Default::default())));
            }
            let mut repeaters = Vec::new();
            for delay in 1..=4 {
                let point = BlockPos::new(20 + delay * 4, 16, 24);
                let input = point.offset(BlockFace::South);
                let mut block = Block::from_name("minecraft:repeater").unwrap();
                let delay_string = delay.to_string();
                block.set_properties([("facing", "south"), ("delay", delay_string.as_str())].into_iter().collect());
                blocks.extend([(point, block), (input, lever)]);
                repeaters.push((point, input, delay));
            }
            let mut positions = Vec::new();
            for (point, block) in blocks {
                world.set_block(point, block);
                world.set_block(point.offset(BlockFace::Bottom), Block::Stone);
                positions.extend([point, point.offset(BlockFace::Bottom)]);
            }
            for point in positions {
                mchprs_redstone::update(world.get_block(point), &mut world, point);
                mchprs_redstone::update_surrounding_blocks(&mut world, point);
            }
            let mut runtime = Runtime::new(&mut world, backend);
            for _ in 0..2 { runtime.tick(&mut world); }
            runtime.publish_observations(&mut world, true);
            assert_eq!(strength(&world, comparator), 7);
            runtime.use_block(&mut world, strong);
            runtime.use_block(&mut world, button);
            for (_, input, _) in &repeaters { runtime.use_block(&mut world, *input); }
            runtime.publish_observations(&mut world, true);
            // Zero-tick observation must retain the old strength and every
            // comparator/repeater/button tick that is still pending.
            assert_eq!(strength(&world, comparator), 7);
            assert!(runtime.has_pending_ticks(&world));
            for elapsed in 1..=10 {
                runtime.tick(&mut world);
                runtime.publish_observations(&mut world, true);
                assert_eq!(strength(&world, comparator), if elapsed == 1 { 15 } else { 7 });
                assert!(powered(&world, comparator.offset(BlockFace::North)));
                for (point, _, delay) in &repeaters {
                    assert_eq!(powered(&world, *point), elapsed >= *delay);
                }
                assert_eq!(powered(&world, button), elapsed < 10);
                if elapsed == 1 {
                    runtime.use_block(&mut world, strong);
                    runtime.publish_observations(&mut world, true);
                    assert_eq!(strength(&world, comparator), 15);
                }
            }
            assert!(!runtime.has_pending_ticks(&world));
        }
    }

    #[cfg(feature = "owned_compiler")]
    #[test]
    fn compiled_backend_transfers_a_native_scheduled_release_without_losing_or_double_ticking_it() {
        let p = BlockPos::new(16, 16, 16);
        let mut world = mounted_world(p, LeverFace::Floor, BlockDirection::West);
        let on = Block::StoneButton {
            face: LeverFace::Floor,
            facing: BlockDirection::West,
            powered: true,
        };
        let off = Block::StoneButton {
            face: LeverFace::Floor,
            facing: BlockDirection::West,
            powered: false,
        };
        world.set_block(p, on);
        world.schedule_tick(p, 10, mchprs_world::TickPriority::Normal);
        let mut runtime = Runtime::new(&mut world, Backend::Compiled);
        assert!(world.to_be_ticked.is_empty());
        assert!(runtime.has_pending_ticks(&world));
        for _ in 0..4 {
            runtime.tick(&mut world);
        }
        runtime.use_block(&mut world, p);
        for _ in 0..5 {
            runtime.tick(&mut world);
        }
        assert_eq!(world.get_block(p), on);
        assert!(runtime.has_pending_ticks(&world));
        runtime.tick(&mut world);
        assert_eq!(world.get_block(p), off);
        assert!(!runtime.has_pending_ticks(&world));
    }
    #[cfg(feature = "owned_compiler")]
    #[test]
    #[should_panic(expected="unmapped native scheduled tick")]
    fn owned_backend_rejects_unmapped_pending_work() {
        let mut world=TestWorld::new(2,2,2);
        world.schedule_tick(BlockPos::new(0,0,0),17,mchprs_world::TickPriority::Normal);
        Runtime::new(&mut world,Backend::Compiled);
    }
    #[cfg(feature = "owned_compiler")]
    #[test]
    fn owned_backend_native_button_delays_include_zero_sixteen_seventeen_and_u32_max() {
        let point=BlockPos::new(16,16,16);
        for delay in [0,1,16,17,u32::MAX] {
            let mut traces=Vec::new();
            for backend in backends() {
                let mut world=mounted_world(point,LeverFace::Floor,BlockDirection::West);
                world.set_block(point,Block::StoneButton{face:LeverFace::Floor,facing:BlockDirection::West,powered:true});
                world.schedule_tick(point,delay,mchprs_world::TickPriority::Normal);
                let mut runtime=Runtime::new(&mut world,backend);let mut trace=Vec::new();
                for _ in 0..18 {
                    runtime.tick(&mut world);runtime.publish_observations(&mut world,true);
                    trace.push((world.get_block(point),runtime.has_pending_ticks(&world)));
                }
                traces.push(trace);
            }
            assert_eq!(traces[0],traces[1],"native delay={delay}");
        }
    }

    #[cfg(feature = "owned_compiler")]
    #[test]
    fn compiled_provenance_rejection_precedes_queue_consumption_and_activation() {
        let mut world=TestWorld::new(1,1,1);
        let point=BlockPos::new(1,1,1);
        world.set_block(point,Block::StoneButton{face:LeverFace::Floor,facing:BlockDirection::West,powered:true});
        world.schedule_tick(point,17,mchprs_world::TickPriority::Normal);
        let original=world.to_be_ticked.clone();
        let nonhex="g".repeat(64);
        let short="a".repeat(63);
        let long="a".repeat(65);
        for provenance in [None,Some(""),Some("unknown"),Some(nonhex.as_str()),Some(short.as_str()),Some(long.as_str())] {
            let failure=std::panic::catch_unwind(std::panic::AssertUnwindSafe(||
                Runtime::new_with_provenance(&mut world,Backend::Compiled,provenance)))
                .err().expect("invalid provenance must reject compiled construction");
            let message=failure.downcast_ref::<String>().map(String::as_str)
                .or_else(||failure.downcast_ref::<&str>().copied()).expect("panic message");
            assert!(message.contains(if provenance.is_none() {"owned compiler patch provenance is required"}
                else {"invalid owned compiler patch provenance"}),"{message}");
            assert_eq!(world.to_be_ticked,original,"rejected provenance consumed native work");
            assert!(matches!(world.get_block(point),Block::StoneButton{powered:true,..}));
        }
    }

    #[cfg(feature = "owned_compiler")]
    #[test]
    fn compiled_provenance_accepts_current_bound_digest_and_valid_hex() {
        let current=option_env!("SHAMA_COMPILER_PATCH_SHA256").expect("current bound compiler digest");
        let uppercase=current.to_ascii_uppercase();
        for provenance in [current,uppercase.as_str()] {
            let mut world=TestWorld::new(1,1,1);
            let point=BlockPos::new(1,1,1);
            world.set_block(point,Block::StoneButton{face:LeverFace::Floor,facing:BlockDirection::West,powered:true});
            world.schedule_tick(point,17,mchprs_world::TickPriority::Normal);
            let mut runtime=Runtime::new_with_provenance(&mut world,Backend::Compiled,Some(provenance));
            assert_eq!(runtime.name(),"compiled_direct");
            assert!(world.to_be_ticked.is_empty());
            assert!(runtime.has_pending_ticks(&world));
        }
    }

}
