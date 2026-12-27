// The compact computer boots real Shama code from os.sys in physical flash.
`define SHAMA_FLASH_OS
`define SHAMA_WORD_LINKS
`include "shama_flash_params.svh"
`include "shama_compact_machine.svh"
`undef SHAMA_WORD_LINKS
`undef SHAMA_FLASH_OS
