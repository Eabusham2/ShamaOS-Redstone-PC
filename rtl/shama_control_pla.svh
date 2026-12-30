`ifndef SHAMA_CONTROL_PLA_SVH
`define SHAMA_CONTROL_PLA_SVH
`include "shama_native_cells.svh"

// One combinational control plane per active opcode. Decode the high
// nibble once for each instruction family. The low terms are shared
// across families. Unused controls on the fetch copy are pruned.
module shama_control_pla(
    input wire [7:0] opcode,
    output wire extended, stream, memory, branch, jump,
    output wire is_store, select_third, read_unary, test_pair, bump,
    output wire offset_alu, register_pair, subtract, with_carry,
    output wire shift_left, rotation, shift_one, shift_signed,
    output wire use_or, use_and, use_xor, invert_result, use_sum, use_shift, use_pop,
    output wire choose_op, majority_op, big0_op, big1_op, small0_op, small1_op,
    output wire read_pmc_word, write_flags, scalar
);
    wire [7:0] row;
    wire [15:0] col;
    for (genvar i=0; i<8; i++)
        assign row[i] = opcode[7:4]==i;
    for (genvar i=0; i<16; i++)
        assign col[i] = opcode[3:0]==i;

    wire low_pair = !opcode[3] && !opcode[2] && !opcode[1];
    wire first_four = !opcode[3] && !opcode[2];
    wire first_six = !opcode[3] && !(&opcode[2:1]);
    wire count = opcode[3:1]==4;
    wire short_math = opcode[3:1]==6;
    wire long_math = opcode[3:1]==5;
    wire long_logic = opcode[3:2]==3 && !col[15];
    wire short_logic = col[2] || col[3] || col[4];
    wire moves = row[0] && (col[2] || col[3] || col[4] || col[5]);
    wire integer_result = row[1] && (first_four || col[7] || count || long_math || short_math);
    wire address_result = row[5] && col[6];

    // A long instruction requires its own second fetch. CALL also
    // uses this line, but never the ordinary speculative stream enable.
    wire literal, target;
    AO22 arithmetic_literal(.A(row[1]),.B(long_math),.C(row[2]),.D(long_logic),.Y(literal));
    AO22 move_target(.A(row[0]),.B(col[3] || col[4]),
                     .C(row[4]),.D(low_pair || col[2]),.Y(target));
    assign extended = literal || target;
    assign jump = row[4] && (col[0] || col[6]);
    assign branch = row[4] && (col[1] || col[7]);
    assign memory = row[5] && first_six;
    assign is_store = row[5] && (col[3] || col[4] || col[5]);
    assign use_pop = row[4] && col[5];

    wire unary_pair, binary_pair;
    AO22 unary(.A(row[1]),.B(col[7]),.C(row[2]),.D(col[6]),.Y(unary_pair));
    AO21 move(.A(row[0]),.B(col[2]),.C(unary_pair),.Y(read_unary));
    AO22 binary(.A(row[1]),.B(first_four),.C(row[2]),.D(first_six),.Y(binary_pair));
    assign register_pair = binary_pair || majority_op;
    assign test_pair = row[3] && low_pair;
    assign bump = row[1] && count;
    assign offset_alu = row[5];
    // Keep the existing partial subtract decoder even for the unused
    // family-1 encoding 1f. HASHCMP selects its subtraction separately.
    wire minus = (opcode[0] && (opcode[3] || opcode[2])) || (opcode[1] && !opcode[3]);
    AO22 subtracting(.A(row[1]),.B(minus),.C(row[3]),.D(col[0]),.Y(subtract));
    assign with_carry = row[1] && first_four && opcode[0];

    assign shift_left = row[2] && (col[7] || col[10]);
    assign rotation = row[2] && long_math;
    assign shift_one = row[2] && col[15];
    assign shift_signed = row[2] && col[9];
    assign use_shift = row[2] && (col[7] || count || long_math || col[15]);

    wire or_pair;
    AO22 boolean_or(.A(row[2]),.B(col[1] || col[3] || col[6] || col[13]),
                    .C(row[3]),.D(col[3]),.Y(or_pair));
    AO22 boolean_and(.A(row[2]),.B(col[0] || col[4] || col[12]),
                     .C(row[3]),.D(col[1] || col[2]),.Y(use_and));
    AO22 boolean_xor(.A(row[2]),.B(col[2] || col[5] || col[14]),
                     .C(row[3]),.D(col[4]),.Y(use_xor));
    AO21 sum(.A(row[3]),.B(col[0]),.C(integer_result || address_result),.Y(use_sum));
    assign use_or = or_pair || moves;
    assign invert_result = row[2] && (col[3] || col[4] || col[5] || col[6]);

    assign choose_op = row[7] && col[0];
    assign majority_op = row[7] && col[1];
    assign big0_op = row[7] && col[2];
    assign big1_op = row[7] && col[3];
    assign small0_op = row[7] && col[4];
    assign small1_op = row[7] && col[5];
    assign read_pmc_word = row[6] && col[5];
    assign select_third = read_pmc_word || (row[7] && low_pair);

    // POP needs a nonempty user stack. The CPU combines its dynamic
    // permission with this static matrix after opcode selection.
    wire scalar_special, integer_flags;
    AO22 special(.A(row[6]),.B(col[4] || col[5]),.C(row[7]),.D(first_six),.Y(scalar_special));
    AO21 arithmetic_flags(.A(row[3]),.B(short_logic),.C(integer_result || row[2]),.Y(integer_flags));
    assign scalar = moves || integer_flags || address_result || scalar_special;
    assign write_flags = integer_flags || test_pair;
    assign stream = scalar || test_pair || jump || branch || (row[0] && col[0]);
endmodule

`endif
