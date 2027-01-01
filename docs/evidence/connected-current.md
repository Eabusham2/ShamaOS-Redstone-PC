# Connected ShamaOS computer

**896 × 414 chunks** enclose 237,912 occupied chunks. The footprint covers 64.14% of this rectangle.

[Interactive map](connected-board.html) · [Component data](connected-sizes.csv) · [Measurements](connected-comparison.json) · [Clock calculator](performance.html)

These are routed X/Z footprints from the generator. Each measured chunk contains at least one circuit position. Terrain, glass casing and the walking platform are outside the count. Full-world generation, readback and gameplay remain unverified.

## Selection

| Layout | Chunks X × Z | Occupied | Empty | Minimum ticks | Turbo ticks | Capture ticks |
|---|---:|---:|---:|---:|---:|---:|
| Reference | 2,540 × 1,162 | 1,565,906 | 1,385,574 | 97,656 | 143,360 | 4,480 |
| **Stacked control and input · 42 RT** | 896 × 414 | 237,912 | 133,032 | 20,155 | 21,504 | 1,344 |

The selected design uses the `tight-bus-graphics-array-reflow-through` layout. Its 42-tick oscillator drives divider tap 8. Normal takes 43,008 ticks. Turbo leaves 1,349 ticks of static timing margin. At a sustained 10 redstone ticks per second, one Turbo cycle would take 35.84 minutes.

## Footprint

| Chunk contents | Chunks | Share of enclosing area |
|---|---:|---:|
| Components alone | 65,967 | 17.78% |
| Components and connections | 85,479 | 23.04% |
| Connections alone | 86,466 | 23.31% |
| Empty inside component bounds | 12,478 | 3.36% |
| Empty elsewhere | 120,554 | 32.50% |

## Component measurements

Each row counts all chunks occupied by that layer. Overlapping layers count once in the total. Empty counts are relative to that layer’s own bounds. Timing columns distinguish local circuit limits from clock periods and the repeater delay along a single wire.

| Component | Chunks X × Z | Occupied | Empty | Redstone ticks | Measurement |
|---|---:|---:|---:|---:|---|
| CPU + SHA | 763 × 96 | 65,627 | 7,621 | 8,485 | local minimum |
| CPU register bank | 10 × 4 | 31 | 9 | 24 | local minimum |
| Call stack | 99 × 14 | 1,371 | 15 | 7,361 | local minimum |
| Data stack | 99 × 14 | 1,371 | 15 | 4,763 | local minimum |
| GPU | 614 × 83 | 44,421 | 6,541 | 8,348 | local minimum |
| GPU command bank 1 | 99 × 14 | 1,369 | 17 | 2,223 | local minimum |
| GPU command bank 2 | 99 × 14 | 1,369 | 17 | 2,755 | local minimum |
| GPU command bank 3 | 99 × 14 | 1,369 | 17 | 2,516 | local minimum |
| GPU command bank 4 | 99 × 14 | 1,369 | 17 | 2,775 | local minimum |
| Display bridge | 95 × 18 | 1,252 | 458 | 480 | local minimum |
| 320 × 180 display | 84 × 2 | 108 | 60 | 327 | latch minimum |
| VRAM controller | 47 × 11 | 467 | 50 | 349 | local minimum |
| 32 KiB VRAM | 387 × 11 | 4,247 | 10 | 3,034 | transaction minimum |
| RAM controller | 52 × 9 | 438 | 30 | 507 | local minimum |
| 128 KiB RAM | 388 × 20 | 7,722 | 38 | 3,098 | transaction minimum |
| Cache controller | 37 × 8 | 280 | 16 | 269 | local minimum |
| 8 KiB cache | 387 × 11 | 4,246 | 11 | 2,932 | transaction minimum |
| Flash controller | 45 × 12 | 457 | 83 | 397 | local minimum |
| 256 KiB flash | 389 × 30 | 11,583 | 87 | 3,255 | transaction minimum |
| Input queue | 48 × 232 | 8,782 | 2,354 | 4,706 | local minimum |
| Input capture | 11 × 79 | 860 | 9 | 1,344 | capture period |
| Panel sampler | 11 × 2 | 22 | 0 | 24 | local minimum |
| Input latches | 2 × 1 | 2 | 0 | 1,344 | capture period |
| Keyboard and controller | 14 × 9 | 47 | 79 | 930 | input feedback |
| Bus logic | 201 × 21 | 3,139 | 1,082 | 1,560 | local minimum |
| Clock controller | 16 × 16 | 244 | 12 | 42 | raw period |
| Oscillator | 7 × 4 | 17 | 11 | 42 | raw period |
| Debug panel | 9 × 1 | 9 | 0 | Passive | passive output |
| Motherboard wiring | 859 × 306 | 145,599 | 117,255 | 2,581 | longest wire |
| Device wiring | 662 × 331 | 43,703 | 175,419 | 1,122 | longest wire |

## Wiring and storage

These distances count intervening blocks between the component bounds along X, Y and Z. A wire can travel farther to reach its actual contact. The timing table above includes internal circuits and the matched delivery paths.

| Neighbors | Blocks between bounds |
|---|---:|
| CPU + SHA and 8 KiB cache | 5 |
| CPU + SHA and 128 KiB RAM | 5 |
| GPU and 32 KiB VRAM | 5 |
| CPU + SHA and 256 KiB flash | 337 |
| GPU and GPU command bank 1 | 5 |

On 1,498 data nets, longer straight runs removed 244,784 repeaters. The longest path between registers across component boundaries fell from 21,836 to 20,155 ticks. The tightest checked hold margin is 292 ticks. The separate clock limits still apply.

Matched controller-to-bank repeater delays in redstone ticks include both local and exterior wiring. Each column measures one phase of a memory transaction.

| Memory | Address | Read enable | Data return | Write data | Commit |
|---|---:|---:|---:|---:|---:|
| 8 KiB cache | 1,122 | 1,122 | 311 | 1,122 | 1,122 |
| 128 KiB RAM | 1,067 | 1,067 | 353 | 1,067 | 1,067 |
| 256 KiB flash | 560 | 560 | 1,094 | 560 | 560 |
| 32 KiB VRAM | 418 | 418 | 1,077 | 418 | 418 |

Motherboard wiring spans 14,697,213 horizontal steps on 2,730 nets. Device wiring adds 4,828,498 steps. The two totals count every trunk once, including shared fanout, and include stair treads. 568 motherboard connections use opposing ends of the same column. 992 device connections use direct columns.

All 106 banks store 4 KiB each. The coordinates below are the first bank origins, in blocks. The Y interval gives the lowest and highest cell layers in that group.

| Stack | Store | Capacity | X | Z | Cell Y |
|---:|---|---:|---:|---:|---:|
| 1 | Flash | 88 KiB | 5,421 | -3,962 | -53 to 199 |
| 2 | Flash | 88 KiB | 5,405 | -3,802 | -53 to 199 |
| 3 | Flash | 80 KiB | 5,389 | -3,642 | -53 to 175 |
| 4 | RAM | 64 KiB | 5,373 | -3,470 | 47 to 227 |
| 5 | VRAM | 32 KiB | 5,373 | -4,716 | -53 to 31 |
| 6 | Cache | 8 KiB | 5,357 | -3,310 | -53 to -41 |
| 6 | RAM | 64 KiB | 5,357 | -3,310 | 47 to 227 |

## Check coverage

The mapped controller and device interfaces connect 1,436 external bits to 1,665 device contacts. 0 bits are unwired. Clock matching covers 6,557 receivers.
