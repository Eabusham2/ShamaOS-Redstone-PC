// The same compilation unit is used for the folded partitions, outer shell,
// and firmware scenarios. Flags are scoped so clocks and unrelated tests keep
// their own schedules. Both automatic pair-fill experiments stay separate.
`define SHAMA_CPU_BALANCED
`define SHAMA_PACKED_GPU
`include "shama_flash_machine.svh"
`undef SHAMA_PACKED_GPU
`undef SHAMA_CPU_BALANCED
