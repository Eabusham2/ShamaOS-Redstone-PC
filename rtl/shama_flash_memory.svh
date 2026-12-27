// The compact flash machine selects banks on the SoC and addresses
// a word within the selected device. Byte selection stays on req_wstrb.
`define SHAMA_WORD_LINKS
`include "shama_compact_memory.svh"
`undef SHAMA_WORD_LINKS
