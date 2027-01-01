# Shared memory selection columns

The experimental `memory.column_decoder` option applies to the integrated processor
flash layout. It requires the three-block staggered cells, one binary decoder,
a 12-block layer pitch and the unchanged 106-bank geometry. Existing layouts
keep their original circuits. A new board must recalculate the actual memory
outlets, routes, clock match and timing. A stored route from the wider geometry
does not cover this option.

## Physical circuit

Ten binary address wires feed local direct or inverted mismatch taps. Each
row's descending wire ORs the mismatches. A single tower broadcasts the result
at the read and write levels in every installed layer. A diode supplies a
full-strength mismatch to the side of each subtract comparator. A mismatched
row therefore blocks both bank-qualified enables. A match passes the requested
enable to the existing active-high row terminal. The wall torches keep each
storage repeater locked and its readout masked by default.

The controller still sets up the address and data before it asserts a guarded
commit. It must hold both stable through the commit and relock phases.
Independent reads, partial-write merging, byte order, write protection and
the flash boundary at byte 248,832 are unchanged. Initial data goes into
the same locked repeaters in bank, word and little-endian bit order. Every
installed word remains directly addressable.

Each data column has taps at either odd or even Z. Repeaters occupy the other
parity, with 15 dust positions between them. For a short last bank, an end
refresh moves two blocks earlier to leave the terminal as dust. The two
enable spines and ten address rails use the same maximum spacing. A full
data or return column crosses 384 repeaters. An address or enable rail has 385.

## Geometry and measurements

One aligned 4 KiB tile includes all 1,024 × 32 literal storage cells, a 10-bit
decoder, the selectors and read return. Counts include repeated identical
placements at shared contacts.

| Local quantity | Staggered single decoder | Shared columns |
|---|---:|---:|
| Width × height × depth | 209 × 113 × 6,173 | 145 × 113 × 6,177 |
| Occupied horizontal chunks | 5,403 | 3,862 |
| Storage placements | 1,884,032 | 1,884,032 |
| Selector and return placements | 330,938 | 85,138 |
| Decoder placements | 712,824 | 618,936 |
| Total placements | 2,927,794 | 2,588,106 |
| Conservative local traversal allowance in ticks | 978 | 915 |

Four extra blocks in depth expose all ten address leads in front of the
selector keepout. Flash occupies three columns of 22, 22 and 20 banks.
RAM occupies two columns of 16. The independent two-bank cache and eight-bank
VRAM have 159-block-wide envelopes. Their decoder spines sit 20 blocks
farther west in the unrotated frame, clearing the upper RAM contacts.
Successive complete columns advance by 160 blocks.

In the integrated graphics fixture at cache offset (−1656, −1980) and VRAM
offset (−1640, −3341), the union of occupied memory, selector and decoder
chunks falls from 33,193 to 23,560. The placement count falls from
240,084,872 to 213,389,240. These counts cover all 3,473,408 stored bits.
The motherboard, controller routes, console and display have separate costs.

## Evidence and limits

`tests/test_column_memory.py` compares literal decoder and selector footprints
against periodic counts, checks both rotations and image readback, and routes
638 physical contacts to a standalone controller strip. All 20 bus families
use their individual matched delays.

The native tests use the in-memory MCHPRS runner. Three layers of eight
32-bit rows were driven with nine identical read and clear requests.
The last wrong-bit sample determines settling, including any transients.
The reference worst read and clear took 57 and 48 redstone ticks. The
normal column layout took 46 and 41. The inset lower address layout took
47 and 41. A separate 22-layer, two-row test observes every storage bit
while writing the first, middle and final layers. Full-depth probes exercise
both data-rail phases and all ten address rails with adjacent decoder windows
at the beginning, middle and end of the 1,024-row span.

The checks cover component behavior, routing arithmetic and in-memory image
serialization. Complete physical board timing, full-depth operation of every
cell, Java chunk reload and saved-world persistence are still unverified.
