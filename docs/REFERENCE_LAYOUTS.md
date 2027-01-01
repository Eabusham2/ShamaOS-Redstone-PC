# Reference circuit layouts

The useful comparison is how often a device can be repeated, how far it
has to drive a signal and which side its neighbors use for their pins.
The same technique can land at a different pitch when a component needs
multiple independent reads or a protected, persistent write.

## What is actually in the two public downloads

The [IRIS documentary](https://www.youtube.com/watch?v=lcdZg3ylYGY) and
[AMOGUS hardware tour](https://www.youtube.com/watch?v=-BP7DhHTU-I)
show the overall groupings. The following counts come from reading the
block states in the creators' downloads, with no world execution.

| Quantity | [IRIS layout](https://drive.google.com/file/d/1ty4R3TPPf4gbtWCKj2QRdHJr5MXafZWi/view) | [AMOGUS layout](https://www.mediafire.com/file/fbkuwo2aqg8gigj/3D+Minecraft+in+Minecraft.zip/file) |
|---|---:|---:|
| Active extent in blocks, X × Z | 496 × 441 | 252 × 247 |
| Vertical extent, Y | 374 | 212 |
| Chunk rectangle, X × Z | 31 × 28 | 16 × 17 |
| Chunks containing an active part | 615 | 270 |
| Active blocks | 4,118,541 | 1,193,496 |
| Redstone dust | 3,226,985 | 605,318 |
| Repeaters | 333,124 | 357,319 |
| Repeaters with a matching repeater two blocks above | 251,994 (75.6%) | 299,522 (83.8%) |
| Matching runs of 64 repeaters at pitch two | 24 | 2,203 |
| Matching runs of 96 comparators at pitch two | 430 | 0 |

A matching run has the same block type, direction, X and Z at every
second Y. Delay, strength, and signal ownership can differ within it.
A repeated column alone does not identify a circuit's function. An entry
sign in the IRIS download identifies this release as nonfunctional.
Use it for geometry comparisons only. A photograph can hide millions
of wire blocks inside a tightly packed circuit.

The count includes wire, repeater, comparator, redstone torch and wall
torch, redstone block, lamp, target, observer, both pistons and iron
trapdoor positions. The main ShamaOS footprint includes supports and
all connected devices. Compare the categories and capacity before
making a speed or density comparison. ShamaOS has 3,473,408 writable
primary storage bits and 57,600 lamp pixels before any control logic.

## What changed in the generator

| Reference and circuit principle | Implementation in ShamaOS |
|---|---|
| [IRIS](https://www.youtube.com/watch?v=lcdZg3ylYGY&t=1112s) places repeated columns around a controller. | [Shared memory columns](COLUMN_MEMORY.md) place one mismatch signal beside the row gates of multiple banks. A selected layer uses its private read or write control. |
| [AMOGUS](https://www.youtube.com/watch?v=xIMkqHb2-KM) and its [architecture diagram](https://app.diagrams.net/#G1N6vI3FKNE_7gGZ7UYLBA_hEovbQwERaI) put graphics work near its own storage. | The graphics side has VRAM under four interleaved command banks. Their footprints can overlap at different heights. GPU control and memory paths are checked together, including every command incline. |
| [CHUNGUS 2](https://www.youtube.com/watch?v=FDiapbD0Xfg&t=94s) groups control and execution around short buses. | The two CPU stacks can turn across the CPU face. [Tiered CPU and GPU groups](../src/shamaos/processor_terraces.py) share X positions when their height and wiring permit it. |
| [BatPU-2](https://github.com/mattbatwings/BatPU-2), the [register lesson](https://www.youtube.com/watch?v=LUQZR8i_t-0&t=525s) and [memory lesson](https://www.youtube.com/watch?v=KWkGW0lS2-0&t=257s) combine repeated slices, local taps and shared controls. | The three-read file retains its shared write towers. Direct Q taps power 512 indicators. The readable lanes stay open, and unused readout columns can carry other signals. |
| [CraftGPT](https://github.com/sammyuri/craftgpt) repeats physical units in three dimensions. | The [binary clock](../src/shamaos/hardware/binary_counter.py) repeats one bit circuit 64 times. The first side counts up the cabinet and the reflected side returns down it. Output delays are matched across the two sides. |
| [Building a Redstone Computer](https://www.youtube.com/playlist?list=PL5LiOvrbVo8nPTtdXAdSmDWzu85zzdgRT) places control, logic and data contacts together. | [Short local connections](../src/shamaos/hardware/planar_buses.py) run three blocks above the gate contacts. [Hold budgets](../src/shamaos/hardware/hold_budget.py) limit the shortening of paths that feed a clocked receiver. |

The indicator and control rows use two-block spacing only where the
neighbor checks pass. Powering a neighboring cell would corrupt writes.
The [connected report](evidence/connected-current.md) and the
[physical placement map](evidence/connected-board.html) show what was
selected for the whole computer.

## Repeat the layout counts

With the project dependencies installed, supply the two original ZIP
archives without unpacking them.

```sh
python -m tools.measure_reference_layouts --iris IRIS.zip --amogus AMOGUS.zip --output counts.json
```

The reader checks the exact archives, decodes the overworld region
palettes in memory and emits counts and inclusive coordinates. See
[the archive digests and run histograms](evidence/reference-layouts.json).
No third-party world or schematic is included. Additional background
appears in the [original reference notes](REFERENCE_VIDEOS.md).
