// The only clock crossing in this data path is the token mailbox.
// FIFO admission, event reads and acknowledgments share the core clock.
`define SHAMA_CORE_ACK
`include "shama_input.sv"
`undef SHAMA_CORE_ACK
