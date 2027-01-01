# Connected ShamaOS computer

**1,092 × 519 chunks** enclose 365,700 occupied chunks. The footprint covers 64.53% of this rectangle.

[Interactive map](connected-board.html) · [Component data](connected-sizes.csv) · [Measurements](connected-comparison.json) · [Clock calculator](performance.html)

These are routed X/Z footprints from the generator. Each measured chunk contains at least one circuit position. Terrain, glass casing and the walking platform are outside the count. Full-world generation, readback and gameplay remain unverified.

## Selection

| Layout | Chunks X × Z | Occupied | Empty | Minimum ticks | Turbo ticks | Capture ticks |
|---|---:|---:|---:|---:|---:|---:|
| Reference | 2,540 × 1,162 | 1,565,906 | 1,385,574 | 97,656 | 143,360 | 4,480 |
| Balanced | 2,760 × 1,118 | 1,462,299 | 1,623,381 | 109,572 | 143,360 | 4,480 |
| Shared registers | 1,938 × 857 | 1,000,778 | 660,088 | 52,510 | 143,360 | 4,480 |
| Tiered | 1,303 × 580 | 412,197 | 343,543 | 31,137 | 35,840 | 2,240 |
| Stacked · 64 RT | 1,152 × 519 | 365,130 | 232,758 | 29,101 | 32,768 | 2,048 |
| **Rotated · 64 RT** | 1,092 × 519 | 365,700 | 201,048 | 29,319 | 32,768 | 2,048 |

The selected design uses the `tight-bus-local-side-reflow-through` layout. Its 64-tick oscillator drives divider tap 8. Normal takes 65,536 ticks. Turbo leaves 3,449 ticks of static timing margin. At a sustained 10 redstone ticks per second, one Turbo cycle would take 54.61 minutes.

## Footprint

| Chunk contents | Chunks | Share of enclosing area |
|---|---:|---:|
| Components alone | 66,352 | 11.71% |
| Components and connections | 135,042 | 23.83% |
| Connections alone | 164,306 | 28.99% |
| Empty inside component bounds | 29,863 | 5.27% |
| Empty elsewhere | 171,185 | 30.20% |

## Component measurements

Each row counts all chunks occupied by that layer. Overlapping layers count once in the total. Empty counts are relative to that layer’s own bounds. Timing columns distinguish local circuit limits from clock periods and the repeater delay along a single wire.

| Component | Chunks X × Z | Occupied | Empty | Redstone ticks | Measurement |
|---|---:|---:|---:|---:|---|
| CPU + SHA | 849 × 114 | 83,442 | 13,344 | 9,619 | local minimum |
| CPU register bank | 10 × 3 | 29 | 1 | 24 | local minimum |
| Call stack | 14 × 99 | 1,368 | 18 | 10,354 | local minimum |
| Data stack | 14 × 99 | 1,368 | 18 | 6,850 | local minimum |
| GPU | 671 × 96 | 53,001 | 11,415 | 9,282 | local minimum |
| GPU command bank 1 | 14 × 99 | 1,369 | 17 | 3,149 | local minimum |
| GPU command bank 2 | 14 × 99 | 1,369 | 17 | 3,620 | local minimum |
| GPU command bank 3 | 14 × 99 | 1,368 | 18 | 3,169 | local minimum |
| GPU command bank 4 | 14 × 99 | 1,368 | 18 | 3,447 | local minimum |
| Display bridge | 94 × 19 | 1,361 | 425 | 486 | local minimum |
| 320 × 180 display | 84 × 2 | 108 | 60 | 597 | latch minimum |
| VRAM controller | 48 × 11 | 471 | 57 | 349 | local minimum |
| 32 KiB VRAM | 387 × 14 | 5,401 | 17 | 3,334 | transaction minimum |
| RAM controller | 53 × 9 | 432 | 45 | 507 | local minimum |
| 128 KiB RAM | 387 × 28 | 10,798 | 38 | 3,384 | transaction minimum |
| Cache controller | 37 × 8 | 286 | 10 | 269 | local minimum |
| 8 KiB cache | 387 × 15 | 5,786 | 19 | 3,208 | transaction minimum |
| Flash controller | 46 × 12 | 470 | 82 | 397 | local minimum |
| 256 KiB flash | 388 × 42 | 16,197 | 99 | 3,621 | transaction minimum |
| Input queue | 68 × 243 | 11,991 | 4,533 | 5,232 | local minimum |
| Input capture | 42 × 182 | 5,292 | 2,352 | 2,048 | capture period |
| Panel sampler | 11 × 2 | 22 | 0 | 24 | local minimum |
| Input latches | 1 × 1 | 1 | 0 | 2,048 | capture period |
| Keyboard and controller | 14 × 9 | 47 | 79 | 1,629 | input feedback |
| Bus logic | 201 × 23 | 3,520 | 1,103 | 1,594 | local minimum |
| Clock controller | 246 × 137 | 9,505 | 24,197 | 64 | raw period |
| Oscillator | 7 × 4 | 17 | 11 | 64 | raw period |
| Debug panel | 9 × 1 | 9 | 0 | Passive | passive output |
| Motherboard wiring | 1,075 × 409 | 266,631 | 173,044 | 2,910 | longest wire |
| Device wiring | 481 × 402 | 43,183 | 150,179 | 1,398 | longest wire |

## Wiring and storage

Motherboard wiring spans 32,601,150 horizontal steps on 3,138 nets. Device wiring adds 5,883,668 steps. The two totals count every trunk once, including shared fanout, and include stair treads. 340 motherboard connections use opposing ends of the same column. 1,504 device connections use direct columns.

All 106 banks store 4 KiB each. The coordinates below are the first bank origins, in blocks. The Y interval gives the lowest and highest cell layers in that group.

| Stack | Store | Capacity | X | Z | Cell Y |
|---:|---|---:|---:|---:|---:|
| 1 | Cache | 8 KiB | 4,260 | -5,322 | -53 to -41 |
| 1 | VRAM | 32 KiB | 4,260 | -5,322 | -25 to 59 |
| 2 | Flash | 108 KiB | 3,563 | -1,118 | -53 to 259 |
| 3 | Flash | 108 KiB | 3,547 | -894 | -53 to 259 |
| 4 | Flash | 40 KiB | 3,531 | -670 | -53 to 55 |
| 4 | RAM | 64 KiB | 3,531 | -670 | 71 to 251 |
| 5 | RAM | 64 KiB | 3,515 | -446 | 71 to 251 |

## Check coverage

The mapped controller and device interfaces connect 1,948 external bits to 2,177 device contacts. 0 bits are unwired. Clock matching covers 6,557 receivers.

The isolated interpreter replay covered 1,828,020 physical blocks, 332 signals and 1,201 samples per signal. It drove the exposed wire contacts directly. Whole-machine electrical behavior still requires a loaded-world test.
