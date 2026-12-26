// One compilation unit keeps the private store interfaces identical across
// the CPU, drawing engine, assembler and outer hardware connections.
`define SHAMA_PRIVATE_GPU_QUEUE
`define SHAMA_PRIVATE_ASM_TABLE
`define SHAMA_BUFFERED_INPUT
`define SHAMA_COMPACT_ARITHMETIC
`define SHAMA_GUARDED_PANEL
`include "shama_panel_sample.sv"
`include "shama_input_capture.sv"
`include "shama_private_stacks.svh"
`include "shama_gpu.sv"
`include "shama_asm_accel.sv"
`undef SHAMA_PRIVATE_ASM_TABLE
`undef SHAMA_PRIVATE_GPU_QUEUE
`undef SHAMA_BUFFERED_INPUT
`undef SHAMA_COMPACT_ARITHMETIC
`undef SHAMA_GUARDED_PANEL
