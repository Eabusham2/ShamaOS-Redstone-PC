# Compact hardware simulation

The compact RTL booted the installed firmware, reached Desktop, processed keyboard and controller input, and ran a program entered in Editor. The test also exercised a paused shutdown and verified that the saved document could be opened after the power cycle.

[Open the nine-screen viewer](evidence/compact-rtl/screens.html) locally or browse the individual PNGs below. [Raw frame counts and digests](evidence/compact-rtl/session.json) are recorded alongside the 180 rows of 320 bits per capture. Each screen is decoded from the actual row data, index and one-hot row strobe. The decoder reverses the alternating panel polarity. It draws no additional letters or controls.

The paired runs use the same 256 KiB image and input sequence. The
[reference schedule](evidence/processor-reference.json) took 1,712,198 core
cycles for the editing and programming session. The balanced schedule
took **1,430,490**. The separate foreground session fell from 2,154,344
to **1,653,431**. All static pixels matched. Only the displayed Miner
cycle count and Monitor activity values and bars changed.
The [shared-write register variant](evidence/register-file.json) also
completed both sessions. It matched every captured pixel, register result
and cycle count in the balanced trace, including the dynamic counters.
See [performance and clock selection](PERFORMANCE.md) for the limits.

## What the bench checked

* The OS loaded from the installed flash image. The first Desktop frame reached the event loop after **167,088 simulated core edges**.
* Pause held the CPU counter still and a single STEP delivered exactly one clock.
* The Editor control opened the app at 6,216 bytes of live RAM. Opening a small document added one 4,096-byte page. Key signals created `X.TXT` with the three bytes `ABC`. The letters took 1,921, 1,911 and 1,911 core cycles. Each committed ten rows, including the cursor. The bench checked the dirty flag, requested Home and verified that the work buffer was cleared.
* Power was turned off while paused. The system completed shutdown, released the clock hold and cleared cache. After restart, File Explorer located `X.TXT` and transferred it back to Editor. The original bytes survived in the simulated flash.
* Key signals entered `LDI R1 42` and `HLT`, each followed by Enter. Editor kept both instructions visible with the cursor on the final blank row. The assembler produced separate 14-byte source and 12-byte executable files. The bench checked both directory entries, all saved bytes and **R1 = 42** in the halted CPU. Home exited the halted program and cleared its staging area.

| Captured display | Simulated core edges since startup | Row commits |
| --- | ---: | ---: |
| [Desktop](evidence/compact-rtl/desktop.png) | 167,088 | 180 |
| [Editor](evidence/compact-rtl/editor.png) | 252,274 | 360 |
| [Typed ABC](evidence/compact-rtl/typed.png) | 321,208 | 437 |
| [Restarted Desktop](evidence/compact-rtl/reboot.png) | 611,648 | 797 |
| [File Explorer](evidence/compact-rtl/files.png) | 810,268 | 991 |
| [Reopened document](evidence/compact-rtl/reopened.png) | 938,994 | 1,171 |
| [Assembly source](evidence/compact-rtl/source.png) | 1,204,530 | 1,715 |
| [Assemble and run](evidence/compact-rtl/assemble.png) | 1,252,990 | 1,823 |
| [Home after HLT](evidence/compact-rtl/home.png) | 1,430,490 | 2,003 |

The [visible text checks](evidence/compact-rtl/pixels.json) compare 38,185 foreground and background pixels across these frames with the resident font, titles, filenames, typed source and memory figures. The [controller log](evidence/compact-rtl/checks.txt) records the program result and final write counts.

## Additional application checks

[Open the second screen viewer](evidence/flash-apps/screens.html) to see
the other six apps. This session starts from a second copy of the same
flash image and uses the same hardware. Both reports include the complete
image digest, hardware source digest and `os.sys` metadata.
[Session records](evidence/flash-apps/session.json) and
[controller assertions](evidence/flash-apps/checks.txt) accompany the
[58,489 pixel checks](evidence/flash-apps/pixels.json).

* Miner ran both hash modes and compared all eight result words. The screen
  check reads both digest rows, both target rows and all three memory meters.
  The comparison took 361 native and 78,073 software cycles. The bench
  verified the history record in flash after Home.
* Monitor retained the Desktop, Miner and Desktop samples, including
  a nonzero SHA interval under 1%. Pressing Left displayed live allocations.
  The screen check compares the directory totals against the flashed files.
  The [running Miner screen](evidence/miner-live/live.png) is a separate
  prepared interval with an all-zero target.
* Terminal launched Calculator after
  receiving `CALC` and Enter. Calculator evaluated `6 * 7` and displayed 42.
* Settings saved the single-pixel cursor to flash. Paint restored that
  setting. Moving the cursor after drawing preserved the original pixel on
  the panel and in the selected front buffer.

| Captured display | Simulated core edges since startup | Row commits |
| --- | ---: | ---: |
| [Desktop](evidence/flash-apps/desktop.png) | 167,088 | 180 |
| [Bitcoin Miner](evidence/flash-apps/miner.png) | 525,161 | 430 |
| [System Monitor](evidence/flash-apps/monitor.png) | 777,195 | 811 |
| [Allocation details](evidence/flash-apps/allocations.png) | 834,544 | 895 |
| [Terminal](evidence/flash-apps/terminal.png) | 1,048,316 | 1,311 |
| [Calculator](evidence/flash-apps/calculator.png) | 1,171,636 | 1,533 |
| [Settings](evidence/flash-apps/settings.png) | 1,429,436 | 1,971 |
| [Paint](evidence/flash-apps/paint.png) | 1,653,431 | 2,384 |

## Extra VRAM and program installation

An additional [sprite-page check](GPU.md#physical-vram-layout) boots a temporary
copy of the image with the 228-byte `PAGES.BIN` installed. Eight Down presses
select the new entry after Settings. A starts the program and Home returns
to Desktop. The checker verifies all 17 page contents and the full display.
This separate run leaves the normal image unchanged.

## Limits

The generated design specifies a 32-bit CPU with 16 registers, two 256-word
stacks, a 256-command GPU queue, 128 KiB RAM, 8 KiB cache, 32 KiB VRAM and
256 KiB flash. The two sessions exercised all nine installed applications
and one new user program. They cover the workflows listed above.

The simulation uses the real memory controllers and passive storage models. It sets the test divider to bit 0 for speed. The physical generator chooses a starting tap from measured local paths, then checks the complete connections, including storage, handoffs and clock controls. Core-edge counts describe this bench and cannot predict Minecraft wall time. The test does not build a world, measure the full machine's physical size, test actual chunk loading, or prove that redstone, saves and reloads work in the game.

## Reproduce

To check the hardware source at the physical divider setting, run this from the checkout with Yosys 0.33 and the project dependencies installed.

```sh
python tools/check_compact_rtl.py --balanced
```

This checks the full source hierarchy for conflicting drivers, undriven signals and logic loops. It verifies 11 RTL instances and the interfaces to six private storage banks and one input latch bank. It also checks the control, display and memory connections. The command uses temporary files and stops before technology mapping or physical placement. A passing result leaves physical timing and Minecraft behavior unverified.

The [standalone clock test](../tests/rtl/compact_clock.sv) runs the production 64-bit counter, startup, reset, STEP logic and bus-owner receipt at divider bit 17. It checks both halves of a 262,144-pulse Turbo period, pauses mid-pulse, holds Step across two periods, powers off while paused, restarts with an old shutdown acknowledgment and asserts reset. The run admitted six operating edges in 1,835,040 raw pulses including the paused and reset intervals. It uses ideal signal connections.

```sh
python -m pytest -q tests/test_compact_handoff.py::test_production_divider_pause_step_receipt_shutdown_and_reset
```

Use Python with the project dependencies and Icarus Verilog from the source checkout. The extended test is separate from routine CI.

```sh
python tools/compact_screen.py --balanced --output build/rtl-session --session --program
python tools/check_rtl_pixels.py build/rtl-session > build/rtl-session/pixels.json
python tools/rtl_gallery.py build/rtl-session --output build/rtl-session/screens.html

python tools/compact_screen.py --balanced --output build/rtl-apps --apps
python tools/check_rtl_pixels.py build/rtl-apps > build/rtl-apps/pixels.json
python tools/rtl_gallery.py build/rtl-apps --output build/rtl-apps/screens.html
```

The [test harness](../tests/rtl/compact_session.sv) drives the control pins and reads the exported buses. The [capture tool](../tools/compact_screen.py) checks the simulator result and rejects incomplete rows. The [viewer](../tools/rtl_gallery.py) verifies the row digests and PNG data before embedding them in a single offline file.
