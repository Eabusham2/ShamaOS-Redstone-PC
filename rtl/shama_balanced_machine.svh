// The same compilation unit is used for the folded partitions, outer shell,
// and firmware scenarios. The CPU selects the grouped SHA carry lanes.
// Both automatic pair-fill experiments and the extra SHA selectors stay separate.
`define SHAMA_CPU_BALANCED
`define SHAMA_PACKED_GPU
`define SHAMA_GPU_SELECTIVE_COPY
`include "shama_flash_machine.svh"
`undef SHAMA_GPU_SELECTIVE_COPY
`undef SHAMA_PACKED_GPU
`undef SHAMA_CPU_BALANCED
