// Alternate single-plane mapper. Keep foreground stacks and GPU storage
// local, and use the same CPU, flash supervisor and bus as the compact PC.
`define SHAMA_FLASH_OS
`include "shama_flash_params.svh"
`include "shama_cpu.sv"
`include "shama_soc.sv"
`undef SHAMA_FLASH_OS
