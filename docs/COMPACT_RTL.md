# Compact hardware simulation

The compact RTL booted the installed firmware, reached Desktop, processed keyboard and controller input, and ran a program entered in Editor. The test also exercised a paused shutdown and verified that the saved document could be opened after the power cycle.

[Open the nine-screen viewer](evidence/compact-rtl/screens.html) locally or browse the individual PNGs below. [Raw frame counts and digests](evidence/compact-rtl/session.json) are recorded alongside the 180 rows of 320 bits per capture. Each screen is decoded from the actual row data, index and one-hot row strobe. The decoder reverses the alternating panel polarity. It draws no additional letters or controls.

Both sessions ran again with the [smaller processor and input logic](COMPACT_WIRING.md#folded-clock-and-shorter-buses).
All 16 screen records match [052d279](https://github.com/Eabusham2/ShamaOS-Redstone-PC/commit/052d279ced8beb183fceff48450fa2111469e803)
byte for byte in the captured row files and PNG images. The app IDs,
program counters, row counts, core-edge counts and final memory write
totals also match. The two session reports bind the new hardware source
digest to the unchanged 200 KiB flash image. These runs cover the RTL
before gate folding or wire placement.

## What the bench checked

* The OS loaded from the installed flash image. The first Desktop frame reached the event loop after **326,135 simulated core edges**.
* Pause held the CPU counter still and a single STEP delivered exactly one clock.
* The Editor control opened the app. Key signals created `X.TXT` with the three bytes `ABC`. The bench checked the dirty flag, requested Home and verified that the work buffer was cleared.
* Power was turned off while paused. The system completed shutdown, released the clock hold and cleared cache. After restart, File Explorer located `X.TXT` and transferred it back to Editor. The original bytes survived in the simulated flash.
* Key signals entered `LDI R1 42` and `HLT`, each followed by Enter. Editor kept both instructions visible with the cursor on the final blank row. The assembler produced separate 14-byte source and 12-byte executable files. The bench checked both directory entries, all saved bytes and **R1 = 42** in the halted CPU. Home exited the halted program and cleared its staging area.

| Captured display | Simulated core edges since startup | Row commits |
| --- | ---: | ---: |
| [Desktop](evidence/compact-rtl/desktop.png) | 326,135 | 220 |
| [Editor](evidence/compact-rtl/editor.png) | 545,336 | 400 |
| [Typed ABC](evidence/compact-rtl/typed.png) | 1,142,139 | 1,550 |
| [Restarted Desktop](evidence/compact-rtl/reboot.png) | 2,017,757 | 1,990 |
| [File Explorer](evidence/compact-rtl/files.png) | 2,612,620 | 2,500 |
| [Reopened document](evidence/compact-rtl/reopened.png) | 2,850,406 | 2,697 |
| [Assembly source](evidence/compact-rtl/source.png) | 5,388,321 | 6,626 |
| [Assemble and run](evidence/compact-rtl/assemble.png) | 5,958,464 | 7,748 |
| [Home after HLT](evidence/compact-rtl/home.png) | 6,597,188 | 7,968 |

The [visible text checks](evidence/compact-rtl/pixels.json) compare 38,185 foreground and background pixels across these frames with the resident font, titles, filenames, typed source and memory figures. The [controller log](evidence/compact-rtl/checks.txt) records the program result and final write counts.

## Additional application checks

[Open the second screen viewer](evidence/flash-apps/screens.html) to see
the other six apps. This session starts from a second copy of the same
flash image and uses the same hardware. Both reports include the complete
image digest, hardware source digest and `os.sys` metadata.
[Session records](evidence/flash-apps/session.json) and
[controller assertions](evidence/flash-apps/checks.txt) accompany the
[34,199 pixel checks](evidence/flash-apps/pixels.json).

* Miner ran both hash modes and compared all eight result words. The screen
  check reads both digest rows, both target rows and all three memory meters.
* Monitor displayed the CPU counters. Terminal launched Calculator after
  receiving `CALC` and Enter. Calculator evaluated `6 * 7` and displayed 42.
* Settings saved the single-pixel cursor to flash. Paint restored that
  setting. Moving the cursor after drawing preserved the original pixel on
  the panel and in the selected front buffer.

| Captured display | Simulated core edges since startup | Row commits |
| --- | ---: | ---: |
| [Desktop](evidence/flash-apps/desktop.png) | 326,135 | 220 |
| [Bitcoin Miner](evidence/flash-apps/miner.png) | 1,299,698 | 1,132 |
| [System Monitor](evidence/flash-apps/monitor.png) | 2,011,542 | 2,192 |
| [Terminal](evidence/flash-apps/terminal.png) | 3,214,954 | 4,220 |
| [Calculator](evidence/flash-apps/calculator.png) | 3,792,474 | 5,155 |
| [Settings](evidence/flash-apps/settings.png) | 5,169,092 | 7,470 |
| [Paint](evidence/flash-apps/paint.png) | 6,281,967 | 9,206 |

## Limits

The generated design specifies a 32-bit CPU with 16 registers, two 256-word
stacks, a 256-command GPU queue, 96 KiB RAM, 4 KiB cache, 16 KiB VRAM and
200 KiB flash. The two sessions exercised all nine installed applications
and one new user program. They cover the workflows listed above.

The simulation uses the real memory controllers and passive storage models. It sets the test divider to bit 0 for speed. The physical generator retains divider bit 17. Core-edge counts describe this bench and cannot predict Minecraft wall time. The test does not build a world, measure the full machine's physical size, test actual chunk loading, or prove that redstone, saves and reloads work in the game.

## Reproduce

To check the hardware source at the physical divider setting, run this from the checkout with Yosys 0.33 and the project dependencies installed.

```sh
python tools/check_compact_rtl.py
```

This checks the full source hierarchy for conflicting drivers, undriven signals and logic loops. It verifies 11 RTL instances and the interfaces to six private storage banks and one input latch bank. It also checks the control, display and memory connections. The command uses temporary files and stops before technology mapping or physical placement. A passing result leaves physical timing and Minecraft behavior unverified.

The [standalone clock test](../tests/rtl/compact_clock.sv) runs the production 64-bit counter, startup, reset, STEP logic and bus-owner receipt at divider bit 17. It checks both halves of a normal 262,144-pulse period, pauses mid-pulse, holds Step across two periods, powers off while paused, restarts with an old shutdown acknowledgment and asserts reset. The run admitted six operating edges in 1,835,040 raw pulses including the paused and reset intervals. It uses ideal signal connections.

```sh
python -m pytest -q tests/test_compact_handoff.py::test_production_divider_pause_step_receipt_shutdown_and_reset
```

Use Python with the project dependencies and Icarus Verilog from the source checkout. The extended test is separate from routine CI.

```sh
python tools/compact_screen.py --output build/rtl-session --session --program
python tools/check_rtl_pixels.py build/rtl-session > build/rtl-session/pixels.json
python tools/rtl_gallery.py build/rtl-session --output build/rtl-session/screens.html

python tools/compact_screen.py --output build/rtl-apps --apps
python tools/check_rtl_pixels.py build/rtl-apps > build/rtl-apps/pixels.json
python tools/rtl_gallery.py build/rtl-apps --output build/rtl-apps/screens.html
```

The [test harness](../tests/rtl/compact_session.sv) drives the control pins and reads the exported buses. The [capture tool](../tools/compact_screen.py) checks the simulator result and rejects incomplete rows. The [viewer](../tools/rtl_gallery.py) verifies the row digests and PNG data before embedding them in a single offline file.
