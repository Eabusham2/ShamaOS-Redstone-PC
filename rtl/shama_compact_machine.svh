// One compilation unit keeps the private store interfaces identical across
// the CPU, drawing engine, assembler and outer hardware connections.
`define SHAMA_PRIVATE_GPU_QUEUE
`define SHAMA_PRIVATE_ASM_TABLE
`include "shama_private_stacks.svh"
`include "shama_gpu.sv"
`include "shama_asm_accel.sv"
`undef SHAMA_PRIVATE_ASM_TABLE
`undef SHAMA_PRIVATE_GPU_QUEUE
