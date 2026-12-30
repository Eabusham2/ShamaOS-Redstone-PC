// A bounded FIFO preserves short presses while the CPU is busy.  Simultaneous
// controls are queued in universal-control-first order. Overflow is sticky. One
// overflowing universal control per edge may displace the newest ordinary record.
module shama_input #(
    parameter integer FIFO_DEPTH = 16
)(
    input  logic       clk,
    input  logic       rst,
    input  logic [7:0] kb_rows,
    input  logic [7:0] kb_cols,
    input  logic [9:0] controller,
    output logic       event_valid,
    output logic [7:0] event_code,
    output logic [7:0] key_code,
    output logic [9:0] controller_latched,
    input  logic       event_ack,
    input  logic [25:0] event_ack_data,
    output logic       input_overflow,
    output logic [7:0] queued_count,
    output logic       keyboard_shift
);
    localparam [7:0]
        EVT_KEY=8'h01, EVT_UP=8'h10, EVT_DOWN=8'h11, EVT_LEFT=8'h12,
        EVT_RIGHT=8'h13, EVT_A=8'h14, EVT_B=8'h15, EVT_HOME=8'h16,
        EVT_EXIT=8'h17, EVT_EDITOR=8'h18, EVT_FILES=8'h19;
    localparam integer PTR_BITS = (FIFO_DEPTH <= 2) ? 1 : $clog2(FIFO_DEPTH);
`ifdef SHAMA_CORE_ACK
    // All matrix keys except the four arrows are seven-bit characters.
    // The arrows' low bits 0..3 and the controller codes 0x10..0x19
    // are disjoint from the keymap. Keep all ten snapshot bits alongside
    // this symbol. Only the selected record needs to expand onto the bus.
    localparam integer RECORD_BITS = 17;
    logic [16:0] compact_fifo [0:FIFO_DEPTH-1];
    function automatic [15:0] expand_symbol(input [6:0] symbol);
        // All ten controller codes have the same high nibble. Only
        // the low four bits need to pass from storage onto the bus.
        if (symbol[6:4]==3'b001 && (!symbol[3] || symbol[2:1]==0))
            expand_symbol={8'd0,4'h1,symbol[3:0]};
        else expand_symbol={symbol[6:2]==0,symbol,EVT_KEY};
    endfunction
    function automatic universal_symbol(input [6:0] symbol);
        // The four universal buttons are two adjacent code pairs,
        // 0x16/17 and 0x18/19. Bit zero chooses within a pair.
        universal_symbol=symbol[6:4]==3'b001 &&
            (symbol[3:1]==3'b011 || symbol[3:1]==3'b100);
    endfunction
`ifndef SYNTHESIS
    // Comparison traces observe the complete logical record in every slot.
    wire [25:0] fifo [0:FIFO_DEPTH-1];
`endif
`else
    localparam integer RECORD_BITS = 26;
    logic [25:0] fifo [0:FIFO_DEPTH-1];
    logic [PTR_BITS-1:0] selected_index;
`endif
    // One physical raw-clock epoch separates asynchronous pins from history
    // and admission. A kept press cannot update history before its event has
    // had a complete raw period to settle. ACK and all26 payload bits share
    // that epoch. Reset flushes the captured epoch as well as the queue.
`ifdef SHAMA_CORE_ACK
    // The CPU already registers the acknowledgment and its complete
    // payload on this clock. Consume them on the very next edge, before
    // a second request can see the same event.
    logic [25:0] capture_epoch;
    wire sampled_ack=event_ack;
    wire [25:0] sampled_ack_data=event_ack_data;
`else
    logic [52:0] capture_epoch;
    wire sampled_ack=capture_epoch[26];
    wire [25:0] sampled_ack_data=capture_epoch[52:27];
`endif
    wire [7:0] sampled_rows=capture_epoch[7:0];
    wire [7:0] sampled_cols=capture_epoch[15:8];
    wire [9:0] sampled_controller=capture_epoch[25:16];

    // Occupancy stays decoded on the raw recurrence. The public binary count
    // is an observation; it does not feed another arithmetic/decode chain.
    // All literal DFFs load low: the complemented empty bit makes that native
    // cold state represent an empty queue without a high initialization.
    logic [FIFO_DEPTH:0] count_storage;
    wire [FIFO_DEPTH:0] count_state={count_storage[FIFO_DEPTH:1],!count_storage[0]};
    wire [PTR_BITS:0] count;
    wire [FIFO_DEPTH-1:0] occupied;
    for(genvar bit_index=0;bit_index<=PTR_BITS;bit_index=bit_index+1) begin : count_view
        wire [FIFO_DEPTH:0] terms;
        for(genvar occupancy=0;occupancy<=FIFO_DEPTH;occupancy=occupancy+1) begin : encoded_bit
            localparam [PTR_BITS:0] VALUE=occupancy;
            assign terms[occupancy]=count_state[occupancy] && VALUE[bit_index];
        end
        assign count[bit_index]=|terms;
    end
    for(genvar slot=0;slot<FIFO_DEPTH;slot=slot+1) begin : occupied_slot
        assign occupied[slot]=|count_state[FIFO_DEPTH:slot+1];
    end
    logic [7:0] prev_rows,prev_cols;
    logic [9:0] prev_controller;
    logic prev_event_ack;
    logic [7:0] pending_key;
    logic pending_key_valid,key_edge,shift_edge;
    logic [9:0] controller_edges;

    function automatic [7:0] keymap(input integer r,input integer c,input logic shifted);
        begin
            case(r)
                0: keymap = "A"+c;
                1: keymap = "I"+c;
                2: keymap = "Q"+c;
                3: case(c)
                    0:keymap="Y";1:keymap="Z";2:keymap="0";3:keymap="1";
                    4:keymap="2";5:keymap="3";6:keymap="4";default:keymap="5";
                endcase
                4: case(c)
                    0:keymap="6";1:keymap="7";2:keymap="8";3:keymap="9";
                    4:keymap=8'h20;5:keymap=8'h0d;6:keymap=8'h08;default:keymap=8'h09;
                endcase
                5: case(c)
                    0:keymap=".";1:keymap=",";2:keymap="-";3:keymap="_";
                    4:keymap="/";5:keymap="+";6:keymap="=";default:keymap=":";
                endcase
                6: case(c)
                    0:keymap="[";1:keymap="]";2:keymap="(";3:keymap=")";
                    4:keymap="!";5:keymap="?";6:keymap="*";default:keymap=";";
                endcase
                default: case(c)
                    0:keymap=8'h80; // up
                    1:keymap=8'h81; // down
                    2:keymap=8'h82; // left
                    3:keymap=8'h83; // right
                    4:keymap=8'h1b; // escape
                    5:keymap=8'h7f; // delete
                    6:keymap=" ";
                    default:keymap=8'h00; // Shift toggle is consumed locally.
                endcase
            endcase
            if(shifted) begin
                if(keymap>="A" && keymap<="Z") keymap=keymap+8'd32;
                // The alternate punctuation bank supplies every remaining
                // printable ASCII character without multi-key matrix chords.
                if(r==5) case(c)
                    0:keymap=8'h22;1:keymap=8'h27;2:keymap="<";3:keymap=">";
                    4:keymap=8'h5c;5:keymap="|";6:keymap="@";default:keymap=8'h60;
                endcase
                if(r==6) case(c)
                    0:keymap="{";1:keymap="}";2:keymap="#";3:keymap="$";
                    4:keymap="%";5:keymap="&";6:keymap="^";default:keymap="~";
                endcase
            end
        end
    endfunction

    // The physical matrix is one-hot. Decode its literal byte bits directly,
    // rather than priority-encoding two integers and then doing ASCII math.
    // Invalid chords are still rejected by the independent admission check.
    wire [7:0] plain_rows [0:7];
    wire [7:0] shifted_rows [0:7];
    wire [7:0] plain_key,shifted_key;
    for(genvar row=0;row<8;row=row+1) begin : matrix_row
        for(genvar bit_index=0;bit_index<8;bit_index=bit_index+1) begin : byte_bit
            wire [7:0] plain_columns,shifted_columns;
            for(genvar column=0;column<8;column=column+1) begin : matrix_column
                localparam [7:0] PLAIN=keymap(row,column,1'b0);
                localparam [7:0] SHIFTED=keymap(row,column,1'b1);
                assign plain_columns[column]=sampled_cols[column] && PLAIN[bit_index];
                assign shifted_columns[column]=sampled_cols[column] && SHIFTED[bit_index];
            end
            assign plain_rows[row][bit_index]=sampled_rows[row] && (|plain_columns);
            assign shifted_rows[row][bit_index]=sampled_rows[row] && (|shifted_columns);
        end
    end
    for(genvar bit_index=0;bit_index<8;bit_index=bit_index+1) begin : matrix_byte
        wire [7:0] plain_bits,shifted_bits;
        for(genvar row=0;row<8;row=row+1) begin : selected_row
            assign plain_bits[row]=plain_rows[row][bit_index];
            assign shifted_bits[row]=shifted_rows[row][bit_index];
        end
        assign plain_key[bit_index]=|plain_bits;
        assign shifted_key[bit_index]=|shifted_bits;
    end


    function automatic integer control_index(input integer priority_index);
        case(priority_index)
            0:control_index=8;
            1:control_index=9;
            2:control_index=7;
            3:control_index=6;
            default:control_index=priority_index-4;
        endcase
    endfunction

    function automatic [10:0] code_selection(input integer bit_index);
        integer k;
        begin
            for(k=0;k<10;k=k+1)
                code_selection[k]=((8'h10+control_index(k)) & (1<<bit_index))!=0;
            code_selection[10]=EVT_KEY[bit_index];
        end
    endfunction

`ifdef SHAMA_CORE_ACK
    // Read an entire record with one shared priority mask. Earlier ordinary
    // events stay queued when a later universal control takes precedence.
    wire [FIFO_DEPTH-1:0] universal,present;
    wire [16:0] selected_record;
    wire [25:0] presented_record={selected_record[16:7],expand_symbol(selected_record[6:0])};
    // Check the original 16-bit event and key fields as a pair before
    // comparing the shorter symbol. This rejects e.g. key 0 vs Up, a
    // controller ACK carrying nonzero key bits, or an invalid key code.
    // A valid key carries only event bit zero. A valid controller
    // carries zero key bits. Merge the disjoint fields, then require
    // the expanded symbol to match all sixteen original bits.
    wire [6:0] ack_symbol={sampled_ack_data[14:13],
                           sampled_ack_data[12:9] | sampled_ack_data[4:1],
                           sampled_ack_data[8] || (sampled_ack_data[4] && sampled_ack_data[0])};
    wire ack_valid=expand_symbol(ack_symbol)==sampled_ack_data[15:0];
    wire [16:0] ack_record={sampled_ack_data[25:16],ack_symbol};
    for(genvar slot=0;slot<FIFO_DEPTH;slot=slot+1) begin : priority_slot
`ifndef SYNTHESIS
        assign fifo[slot]=occupied[slot] ?
            {compact_fifo[slot][16:7],expand_symbol(compact_fifo[slot][6:0])} : 26'd0;
`endif
        assign universal[slot]=occupied[slot] && universal_symbol(compact_fifo[slot][6:0]);
        if(slot==0) assign present[slot]=universal[slot] || !(|universal);
        else assign present[slot]=universal[slot] && !(|universal[slot-1:0]);
    end
    for(genvar b=0;b<RECORD_BITS;b=b+1) begin : priority_bit
        // Select adjacent records locally before joining the read bus.
        wire [(FIFO_DEPTH+1)/2-1:0] candidates;
        for(genvar slot=0;slot<FIFO_DEPTH;slot=slot+2) begin : payload
            if(slot+1<FIFO_DEPTH)
                AO22 read_pair(.A(compact_fifo[slot][b]), .B(present[slot]),
                               .C(compact_fifo[slot+1][b]), .D(present[slot+1]), .Y(candidates[slot/2]));
            else assign candidates[slot/2]=present[slot] && compact_fifo[slot][b];
        end
        if (FIFO_DEPTH==16)
            OR8 combine(.A(candidates[0]),.B(candidates[1]),.C(candidates[2]),.D(candidates[3]),
                        .E(candidates[4]),.F(candidates[5]),.G(candidates[6]),.H(candidates[7]),
                        .Y(selected_record[b]));
        else assign selected_record[b]=|candidates;
    end
`endif

`ifdef SHAMA_CORE_ACK
    // A key needs exactly one active row and one active column. Fold
    // eight bits down to two while detecting collisions at each pairing.
    function automatic one_active(input [7:0] levels);
        reg [3:0] pairs;
        reg [1:0] halves;
        begin
            pairs=levels[7:4] | levels[3:0];
            halves=pairs[3:2] | pairs[1:0];
            one_active=!(|(levels[7:4] & levels[3:0])) &&
                       !(|(pairs[3:2] & pairs[1:0])) && (^halves);
        end
    endfunction
    wire single_key=one_active(sampled_rows) && one_active(sampled_cols);
`else
    wire [8:0] row_cardinality,col_cardinality;
    shama_input_cardinality #(.WIDTH(8)) valid_row(.bits(sampled_rows),.counts(row_cardinality));
    shama_input_cardinality #(.WIDTH(8)) valid_column(.bits(sampled_cols),.counts(col_cardinality));
    wire single_key=row_cardinality[1] && col_cardinality[1];
`endif
    always_comb begin
        // The keyboard matrix is single-key: reject ambiguous chords instead of
        // inventing the row/column intersection of two keys.
        pending_key_valid=single_key;
        pending_key=keyboard_shift ? shifted_key : plain_key;
        shift_edge=pending_key_valid && sampled_rows[7] && sampled_cols[7] &&
            (sampled_rows!=prev_rows || sampled_cols!=prev_cols);
        // Every valid matrix position except Shift maps to a nonzero byte.
        // Admission need not wait for the ASCII/punctuation data decoder.
        key_edge=pending_key_valid && !(sampled_rows[7] && sampled_cols[7]) &&
            (sampled_rows!=prev_rows || sampled_cols!=prev_cols);
        controller_edges=sampled_controller & ~prev_controller;
        event_valid=occupied[0];
`ifdef SHAMA_CORE_ACK
        {controller_latched,key_code,event_code}=event_valid ? presented_record : {sampled_controller,16'b0};
`else
        selected_index=0;
        // Universal buttons must remain usable behind unconsumed typing in a
        // halted/nonpolling program. Select the oldest queued universal event;
        // all other events retain their relative FIFO order.
        for(integer k=FIFO_DEPTH-1;k>=0;k=k-1)
            if(occupied[k] && fifo[k][7:0]>=EVT_HOME && fifo[k][7:0]<=EVT_FILES)
                selected_index=k;
        event_code=event_valid ? fifo[selected_index][7:0] : 8'h00;
        key_code=event_valid ? fifo[selected_index][15:8] : 8'h00;
        controller_latched=event_valid ? fifo[selected_index][25:16] : sampled_controller;
`endif
        queued_count=count;
    end

    // Work in the old FIFO's index space. An ACK removes exactly the first
    // occupied record with the captured payload. If more universal events
    // arrive than will fit, one may displace the newest surviving ordinary
    // record. Arriving universal records never enter the eviction scan.
    wire ack_rise=sampled_ack && !prev_event_ack;
    wire [FIFO_DEPTH-1:0] ack_matches,ordinary_survivor;
    wire [FIFO_DEPTH:0] ack_prefix,evict_prefix,ordinary_suffix;
    assign ack_prefix[0]=0;
    assign evict_prefix[0]=0;
    assign ordinary_suffix[FIFO_DEPTH]=0;
    wire pop=ack_prefix[FIFO_DEPTH];
    wire [10:0] arrivals;
    for(genvar arrival=0;arrival<10;arrival=arrival+1) begin : ordered_arrival
        assign arrivals[arrival]=controller_edges[control_index(arrival)];
    end
    assign arrivals[10]=key_edge;

    wire [RECORD_BITS-1:0] reset_record [0:FIFO_DEPTH-1];
`ifdef SHAMA_CORE_ACK
    // Rank arrivals in the original queue's position space, concurrently
    // with the full-payload ACK search. Retain the first two overflow
    // positions for an ACK credit and a possible urgent eviction.
    wire [FIFO_DEPTH+1:0] tail [0:11];
    wire [FIFO_DEPTH+1:0] append [0:10];
    wire [10:0] spill;
    assign tail[0]=rst ? '0 : {1'b0,count_state};
    for(genvar a=0;a<11;a=a+1) begin : admission
        for(genvar pos=0;pos<FIFO_DEPTH+2;pos++)
            WRITE_GUARD accepted(.A(tail[a][pos]),.B(!arrivals[a]),.Y(append[a][pos]));
        // Shift an arrival by feeding each qualified append directly
        // into its neighbor. A quiet control retains the current tail.
        assign tail[a+1][0]=tail[a][0] && !arrivals[a];
        for(genvar pos=1;pos<FIFO_DEPTH+2;pos++)
            CARRY_JOIN step(.A(tail[a][pos]),.B(arrivals[a]),.C(append[a][pos-1]),.Y(tail[a+1][pos]));
        assign spill[a]=pop ? append[a][FIFO_DEPTH+1] : append[a][FIFO_DEPTH];
    end
    wire [FIFO_DEPTH:0] credited=pop ? tail[11][FIFO_DEPTH+1:1] : tail[11][FIFO_DEPTH:0];
    wire [FIFO_DEPTH:0] next_count={credited[FIFO_DEPTH] || (|spill),credited[FIFO_DEPTH-1:0]};
    wire next_overflow=!rst && (input_overflow || (|spill));
    // If the first spill is universal, all accepted arrivals up to it
    // are universal too. Move that entire prefix one slot earlier after
    // evicting exactly the newest surviving ordinary record.
    wire evict_for_urgent=(|spill[3:0]) && ordinary_suffix[0];
    wire [(FIFO_DEPTH+3)/4-1:0] ack_credit;
    for(genvar group=0;group<(FIFO_DEPTH+3)/4;group++)
        BUF shift_group(.A(pop),.Y(ack_credit[group]));
    // All arrivals share the controller snapshot and key. Only the
    // control code and key-present flag need to move when credit arrives.
    wire [5:0] arrival_code [0:FIFO_DEPTH+1];
    for(genvar pos=0;pos<FIFO_DEPTH+2;pos++) begin : ranked_arrival
        wire [9:0] selected_control;
        for(genvar a=0;a<10;a++)
            assign selected_control[a]=append[a][pos];
        // Priority order is 8,9,7,6,0,1,2,3,4,5. The four encoded
        // bits also identify every controller except zero (slot 4).
        wire odd;
        OR4 low(.A(selected_control[1]),.B(selected_control[2]),
                .C(selected_control[5]),.D(selected_control[7]),.Y(odd));
        assign arrival_code[pos][0]=odd || selected_control[9];
        OR4 second(.A(selected_control[2]),.B(selected_control[3]),
                   .C(selected_control[6]),.D(selected_control[7]),.Y(arrival_code[pos][1]));
        OR4 third(.A(selected_control[2]),.B(selected_control[3]),
                  .C(selected_control[8]),.D(selected_control[9]),.Y(arrival_code[pos][2]));
        assign arrival_code[pos][3]=|selected_control[1:0];
        // Control bits 3:1 cover every button except codes 0 and 1.
        OR4 any_control(.A(arrival_code[pos][3]),.B(arrival_code[pos][2]),
                        .C(arrival_code[pos][1]),.D(|selected_control[5:4]),.Y(arrival_code[pos][4]));
        assign arrival_code[pos][5]=append[10][pos];
    end
`else
    // Work out the two possible ACK credits in parallel. An urgent eviction
    // can only happen after admission already overflows, so it never changes
    // the final occupancy or the sticky overflow decision.
    wire [FIFO_DEPTH:0] old_count=count_state;
    (* keep *) wire [10:0] prior_arrivals [0:10];
    for(genvar arrival=0;arrival<11;arrival=arrival+1) begin : arrival_rank
        if(arrival==0) assign prior_arrivals[arrival]=11'b1;
        else begin
            wire [arrival:0] cardinality;
            shama_input_cardinality #(.WIDTH(arrival)) rank(
                .bits(arrivals[arrival-1:0]),.counts(cardinality));
            assign prior_arrivals[arrival]={{(10-arrival){1'b0}},cardinality};
        end
    end
    (* keep *) wire [FIFO_DEPTH+10:0] population;
    for(genvar total=0;total<=FIFO_DEPTH+10;total=total+1) begin : occupied_plus_controls
        localparam integer FIRST=total>10 ? total-10 : 0;
        localparam integer LAST=total>FIFO_DEPTH ? FIFO_DEPTH : total;
        wire [LAST-FIRST:0] terms;
        for(genvar occupancy=FIRST;occupancy<=LAST;occupancy=occupancy+1) begin : prior_count
            WRITE_GUARD product(.A(prior_arrivals[10][total-occupancy]),
                .B(!old_count[occupancy]),.Y(terms[occupancy-FIRST]));
        end
        shama_input_any #(.WIDTH(LAST-FIRST+1)) combine(.bits(terms),.value(population[total]));
    end
    wire [FIFO_DEPTH:0] count_same,count_add,count_remove;
    wire same_loss,added_loss,removed_loss,full_with_key;
    for(genvar occupancy=0;occupancy<=FIFO_DEPTH;occupancy=occupancy+1) begin : count_outcome
        if(occupancy==FIFO_DEPTH) begin
            // Saturation is a threshold. Keep a full queue asserted while
            // exact-cardinality bits change between two full outcomes.
            assign count_same[occupancy]=added_loss;
            assign count_add[occupancy]=full_with_key;
            assign count_remove[occupancy]=same_loss;
        end else begin
            assign count_same[occupancy]=population[occupancy];
            if(occupancy>0) assign count_add[occupancy]=population[occupancy-1];
            else assign count_add[occupancy]=0;
            assign count_remove[occupancy]=population[occupancy+1];
        end
    end
    wire [FIFO_DEPTH:0] next_count = pop ? (key_edge ? count_same : count_remove) :
                                                     (key_edge ? count_add : count_same);
    // Overflow needs a capacity threshold, not the complete new occupancy.
    // In particular a full queue can report an uncredited arrival directly.
    wire [11:0] controller_at_least;
    assign controller_at_least[0]=1;
    assign controller_at_least[11]=0;
    for(genvar threshold=1;threshold<=10;threshold=threshold+1) begin : controller_threshold
        shama_input_at_least #(.WIDTH(10),.THRESHOLD(threshold)) threshold_met(
            .bits(arrivals[9:0]),.value(controller_at_least[threshold]));
    end
    wire [FIFO_DEPTH:0] unchanged_loss,extra_key_loss,credited_loss,full_key_terms;
    for(genvar occupancy=0;occupancy<=FIFO_DEPTH;occupancy=occupancy+1) begin : overflow_capacity
        localparam integer FREE=FIFO_DEPTH-occupancy;
        if(FREE<=1) assign full_key_terms[occupancy]=old_count[occupancy];
        else if(FREE<=11) begin
            WRITE_GUARD active_count(.A(controller_at_least[FREE-1]),
                .B(!old_count[occupancy]),.Y(full_key_terms[occupancy]));
        end else assign full_key_terms[occupancy]=0;
        if(FREE<=10) begin
            WRITE_GUARD active_count(.A(controller_at_least[FREE]),
                .B(!old_count[occupancy]),.Y(extra_key_loss[occupancy]));
        end else assign extra_key_loss[occupancy]=0;
        if(FREE<=9) begin
            WRITE_GUARD active_count(.A(controller_at_least[FREE+1]),
                .B(!old_count[occupancy]),.Y(unchanged_loss[occupancy]));
        end else assign unchanged_loss[occupancy]=0;
        if(FREE<=8) begin
            WRITE_GUARD active_count(.A(controller_at_least[FREE+2]),
                .B(!old_count[occupancy]),.Y(credited_loss[occupancy]));
        end else assign credited_loss[occupancy]=0;
    end
    localparam [FIFO_DEPTH:0] ADD_MASK={(FIFO_DEPTH+1){1'b1}} << (FIFO_DEPTH>10 ? FIFO_DEPTH-10 : 0);
    localparam [FIFO_DEPTH:0] SAME_MASK={(FIFO_DEPTH+1){1'b1}} << (FIFO_DEPTH>9 ? FIFO_DEPTH-9 : 0);
    localparam [FIFO_DEPTH:0] REMOVE_MASK={(FIFO_DEPTH+1){1'b1}} << (FIFO_DEPTH>8 ? FIFO_DEPTH-8 : 0);
    localparam [FIFO_DEPTH:0] KEY_FULL_MASK={(FIFO_DEPTH+1){1'b1}} << (FIFO_DEPTH>11 ? FIFO_DEPTH-11 : 0);
    shama_input_masked_any #(.WIDTH(FIFO_DEPTH+1),.MASK(KEY_FULL_MASK)) key_fills_queue(
        .bits(full_key_terms),.value(full_with_key));
    shama_input_masked_any #(.WIDTH(FIFO_DEPTH+1),.MASK(SAME_MASK)) unchanged_losses(
        .bits(unchanged_loss),.value(same_loss));
    shama_input_masked_any #(.WIDTH(FIFO_DEPTH+1),.MASK(ADD_MASK)) key_losses(
        .bits(extra_key_loss),.value(added_loss));
    shama_input_masked_any #(.WIDTH(FIFO_DEPTH+1),.MASK(REMOVE_MASK)) ack_losses(
        .bits(credited_loss),.value(removed_loss));
    wire [1:0] no_ack_key_choice,ack_key_choice;
    WRITE_GUARD no_key_no_ack(.A(same_loss),.B(key_edge),.Y(no_ack_key_choice[0]));
    WRITE_GUARD key_no_ack(.A(added_loss),.B(!key_edge),.Y(no_ack_key_choice[1]));
    WRITE_GUARD no_key_with_ack(.A(removed_loss),.B(key_edge),.Y(ack_key_choice[0]));
    WRITE_GUARD key_with_ack(.A(same_loss),.B(!key_edge),.Y(ack_key_choice[1]));
    wire without_ack,with_ack,uncredited,credited,lost_arrival;
    CLOCK_OR no_credit(.A(no_ack_key_choice[0]),.B(no_ack_key_choice[1]),.Y(without_ack));
    CLOCK_OR credit(.A(ack_key_choice[0]),.B(ack_key_choice[1]),.Y(with_ack));
    WRITE_GUARD no_ack(.A(without_ack),.B(pop),.Y(uncredited));
    WRITE_GUARD acked(.A(with_ack),.B(!pop),.Y(credited));
    CLOCK_OR any_loss(.A(uncredited),.B(credited),.Y(lost_arrival));
    wire sticky_overflow,next_overflow;
    CLOCK_OR preserve_overflow(.A(input_overflow),.B(lost_arrival),.Y(sticky_overflow));
    WRITE_GUARD clear_overflow(.A(sticky_overflow),.B(rst),.Y(next_overflow));

    wire [4:1] urgent_at_least;
    wire [3:0] urgent=controller_edges[9:6];
    for(genvar threshold=1;threshold<=4;threshold=threshold+1) begin : urgent_threshold
        shama_input_at_least #(.WIDTH(4),.THRESHOLD(threshold)) threshold_met(
            .bits(urgent),.value(urgent_at_least[threshold]));
    end
    wire [3:0] urgent_excess_without_ack,urgent_excess_with_ack;
    for(genvar free_slots=0;free_slots<4;free_slots=free_slots+1) begin : urgent_capacity
        if(free_slots<=FIFO_DEPTH) begin
            WRITE_GUARD no_credit(.A(urgent_at_least[free_slots+1]),
                .B(!old_count[FIFO_DEPTH-free_slots]),.Y(urgent_excess_without_ack[free_slots]));
            if(free_slots<3)
                WRITE_GUARD credit(.A(urgent_at_least[free_slots+2]),
                    .B(!old_count[FIFO_DEPTH-free_slots]),.Y(urgent_excess_with_ack[free_slots]));
            else assign urgent_excess_with_ack[free_slots]=0;
        end else begin
            assign urgent_excess_without_ack[free_slots]=0;
            assign urgent_excess_with_ack[free_slots]=0;
        end
    end
    wire urgent_without_ack,urgent_with_ack,uncredited_urgent,credited_urgent,urgent_excess;
    shama_input_any #(.WIDTH(4)) no_credit_capacity(
        .bits(urgent_excess_without_ack),.value(urgent_without_ack));
    shama_input_any #(.WIDTH(3)) credit_capacity(
        .bits(urgent_excess_with_ack[2:0]),.value(urgent_with_ack));
    WRITE_GUARD no_ack_urgent(.A(urgent_without_ack),.B(pop),.Y(uncredited_urgent));
    // Credited urgent overflow implies uncredited urgent overflow. Retaining
    // that consensus term avoids a gap while the ACK selection changes.
    assign credited_urgent=urgent_with_ack;
    CLOCK_OR any_urgent_excess(.A(uncredited_urgent),.B(credited_urgent),.Y(urgent_excess));
    wire evict_for_urgent;
    WRITE_GUARD urgent_eviction(.A(urgent_excess),.B(!ordinary_suffix[0]),.Y(evict_for_urgent));
    wire no_removal=!pop && !evict_for_urgent;
    wire one_removal=pop ^ evict_for_urgent;
    wire two_removals=pop && evict_for_urgent;
    wire [FIFO_DEPTH-1:0] shift_stored;
    wire [25:0] shifted_record [0:FIFO_DEPTH-1];
    wire [25:0] next_record [0:FIFO_DEPTH-1];
`endif
    for(genvar slot=0;slot<FIFO_DEPTH;slot=slot+1) begin : fifo_lane
`ifdef SHAMA_CORE_ACK
        // All 26 bits participate. The prefix consumes only the first
        // match, even if identical events straddle the chosen read slot.
        wire [16:0] difference = compact_fifo[slot]^ack_record;
        wire [1:0] mismatch;
        for (genvar half=0; half<2; half++) begin : ack_half
            wire [7:0] lanes=difference[half*8+:8];
            OR8 compare(.A(lanes[0]),.B(lanes[1]),.C(lanes[2]),.D(lanes[3]),
                        .E(lanes[4]),.F(lanes[5]),.G(lanes[6]),.H(lanes[7]),.Y(mismatch[half]));
        end
        assign ack_matches[slot]=occupied[slot] && !(|mismatch) && !difference[16];
        assign ack_prefix[slot+1]=ack_rise && ack_valid && (|ack_matches[slot:0]);
        wire consumed_here=ack_prefix[slot+1] && !ack_prefix[slot];
        assign ordinary_survivor[slot]=occupied[slot] && !consumed_here && !universal[slot];
`else
        wire [25:0] ack_difference=fifo[slot] ^ sampled_ack_data;
        wire ack_mismatch;
        shama_input_any #(.WIDTH(26)) compare_payload(.bits(ack_difference),.value(ack_mismatch));
        WRITE_GUARD occupied_match(.A(occupied[slot]),.B(ack_mismatch),.Y(ack_matches[slot]));
        wire any_ack_match;
        shama_input_any #(.WIDTH(slot+1)) match_prefix(.bits(ack_matches[slot:0]),.value(any_ack_match));
        WRITE_GUARD ack_epoch(.A(any_ack_match),.B(!ack_rise),.Y(ack_prefix[slot+1]));
        wire consumed_here=ack_rise && ack_matches[slot] && !ack_prefix[slot];
        assign ordinary_survivor[slot]=occupied[slot] && !consumed_here &&
            (fifo[slot][7:0]<EVT_HOME || fifo[slot][7:0]>EVT_FILES);
`endif
        assign ordinary_suffix[slot]=|ordinary_survivor[FIFO_DEPTH-1:slot];
        assign evict_prefix[slot+1]=evict_for_urgent && !ordinary_suffix[slot+1];

        // Compact both removals before appending anything. A destination
        // skips two old entries if both removals occur by its next slot.
        // Otherwise a removal at or before this slot advances it by one.
`ifdef SHAMA_CORE_ACK
        // Decode the source once per slot, outside the payload bits.
        // The old queue's unused suffix is zero. Reset disables all three
        // sources and all arrivals, including when a removal is in flight.
        wire shift=ack_prefix[slot+1] || evict_prefix[slot+1];
        wire skip_two;
        if(slot+1<FIFO_DEPTH) assign skip_two=ack_prefix[slot+2] && evict_prefix[slot+2];
        else assign skip_two=0;
        // Two removals affect distinct records. If both precede slot+2,
        // at least one precedes slot+1. Select both neighboring sources
        // directly, in parallel with retaining or appending a record.
        wire keep_slot = !rst && !shift;
        wire move_slot = !rst && shift;
        wire move_one = move_slot && !skip_two;
        wire move_two = move_slot && skip_two;
        wire [16:0] moved;
        if(slot+2<FIFO_DEPTH) begin : two_neighbors
            for(genvar b=0; b<RECORD_BITS; b=b+1) begin : select_lane
                AO22 shift_data(.A(compact_fifo[slot+1][b]), .B(move_one),
                                .C(compact_fifo[slot+2][b]), .D(move_two), .Y(moved[b]));
            end
        end else if(slot+1<FIFO_DEPTH) assign moved=compact_fifo[slot+1] & {17{move_one}};
        else assign moved=0;

        // An urgent eviction can shift only the final four arrivals.
        wire [5:0] incoming_code;
        wire use_credit=ack_credit[slot/4];
        if(slot+4>=FIFO_DEPTH) assign incoming_code =
            use_credit && evict_for_urgent ? arrival_code[slot+2] :
            use_credit || evict_for_urgent ? arrival_code[slot+1] : arrival_code[slot];
        else assign incoming_code = use_credit ? arrival_code[slot+1] : arrival_code[slot];
`else
        assign shift_stored[slot]=ack_prefix[slot+1] || evict_prefix[slot+1];
        if(slot+1==FIFO_DEPTH) begin
            assign shifted_record[slot]=0;
        end else begin
            wire skip_two=ack_prefix[slot+2] && evict_prefix[slot+2];
            if(slot+2==FIFO_DEPTH)
                assign shifted_record[slot]=skip_two ? 26'b0 : fifo[slot+1];
            else
                assign shifted_record[slot]=skip_two ? fifo[slot+2] : fifo[slot+1];
        end

        (* keep *) wire [10:0] write_arrival;
        for(genvar arrival=0;arrival<11;arrival=arrival+1) begin : append_choice
            wire without_credit,one_credit,selected;
            shama_input_destination #(.DEPTH(FIFO_DEPTH),.ARRIVALS(arrival),.POSITION(slot))
                ordinary(.occupancy(old_count),.rank(prior_arrivals[arrival][arrival:0]),.value(without_credit));
            shama_input_destination #(.DEPTH(FIFO_DEPTH),.ARRIVALS(arrival),.POSITION(slot+1))
                ack_credit(.occupancy(old_count),.rank(prior_arrivals[arrival][arrival:0]),.value(one_credit));
            if(arrival<4) begin : urgent_control
                wire two_credits;
                wire [2:0] choices;
                shama_input_destination #(.DEPTH(FIFO_DEPTH),.ARRIVALS(arrival),.POSITION(slot+2))
                    two_credits_case(.occupancy(old_count),.rank(prior_arrivals[arrival][arrival:0]),.value(two_credits));
                WRITE_GUARD unchanged(.A(without_credit),.B(!no_removal),.Y(choices[0]));
                WRITE_GUARD removed_one(.A(one_credit),.B(!one_removal),.Y(choices[1]));
                WRITE_GUARD removed_two(.A(two_credits),.B(!two_removals),.Y(choices[2]));
                // Two removals wait for both payload match and eviction.
                // Give that late case the shallow branch of the OR join.
                shama_input_any #(.WIDTH(3)) choose(.bits({choices[1:0],choices[2]}),.value(selected));
            end else begin : ordinary_control
                // Eviction is possible only after urgent arrivals exhaust
                // the available credits. It can never admit a later ordinary
                // control or key, so these destinations use ACK credit alone.
                wire [1:0] choices;
                WRITE_GUARD unchanged(.A(without_credit),.B(pop),.Y(choices[0]));
                WRITE_GUARD acked(.A(one_credit),.B(!pop),.Y(choices[1]));
                CLOCK_OR choose(.A(choices[0]),.B(choices[1]),.Y(selected));
            end
            WRITE_GUARD arriving(.A(selected),.B(!arrivals[arrival]),.Y(write_arrival[arrival]));
        end
`endif
`ifdef SHAMA_CORE_ACK
        // All new records share the same ten snapshot bits. The last
        // seven bits carry either a key symbol or a controller code.
        wire [4:0] appended_control = incoming_code[4:0];
        wire any_write = |incoming_code[5:4];
        wire [16:0] incoming={sampled_controller,pending_key[6:0]};
        wire [16:0] load={{10{any_write}},{7{incoming_code[5]}}};
        wire [16:0] local_record;
        for(genvar b=0; b<RECORD_BITS; b=b+1) begin : store_lane
            AO22 keep_or_write(.A(compact_fifo[slot][b]), .B(keep_slot),
                               .C(incoming[b]), .D(load[b]), .Y(local_record[b]));
        end
        // The old queue's unused suffix is zero, so no retained or
        // shifted payload can conflict with an append at this position.
        assign reset_record[slot]=local_record | moved | {12'b0,appended_control};
`else
        wire [25:0] appended_record;
        wire [7:0] appended_code;
        for(genvar bit_index=0;bit_index<8;bit_index=bit_index+1) begin : append_code
            shama_input_masked_any #(.WIDTH(11),.MASK(code_selection(bit_index))) code_bit(
                .bits(write_arrival),.value(appended_code[bit_index]));
        end
        wire any_write;
        shama_input_any #(.WIDTH(11)) written(.bits(write_arrival),.value(any_write));
        assign appended_record[7:0]=appended_code;
        for(genvar bit_index=0;bit_index<8;bit_index=bit_index+1) begin : key_bit
            WRITE_GUARD key_value(.A(pending_key[bit_index]),.B(!write_arrival[10]),.Y(appended_record[8+bit_index]));
        end
        for(genvar bit_index=0;bit_index<10;bit_index=bit_index+1) begin : snapshot_bit
            // Destination selection is the late factor. Keep it on A so a
            // completed admission does not wait for another inverter.
            WRITE_GUARD snapshot(.A(any_write),.B(!sampled_controller[bit_index]),
                                 .Y(appended_record[RECORD_BITS-10+bit_index]));
        end
        // Compaction leaves zero in every unoccupied lane. An appended record
        // therefore has no stored payload to override at its destination.
        wire [25:0] old_record=shift_stored[slot] ? shifted_record[slot] : fifo[slot];
        for(genvar bit_index=0;bit_index<26;bit_index=bit_index+1) begin : store_bit
            CLOCK_OR merge(.A(old_record[bit_index]),.B(appended_record[bit_index]),.Y(next_record[slot][bit_index]));
            WRITE_GUARD reset_kill(.A(next_record[slot][bit_index]),.B(rst),.Y(reset_record[slot][bit_index]));
        end
`endif
    end

`ifdef SHAMA_CORE_ACK
    wire clear_epoch;
    BUF epoch_reset(.A(rst),.Y(clear_epoch));
`endif
    always_ff @(posedge clk) begin : queue_update
`ifdef SHAMA_CORE_ACK
        capture_epoch<=clear_epoch ? 26'b0 : {controller,kb_cols,kb_rows};
        for(integer k=0;k<FIFO_DEPTH;k=k+1) compact_fifo[k]<=reset_record[k];
`else
        capture_epoch<=rst ? 53'b0 : {event_ack_data,event_ack,controller,kb_cols,kb_rows};
        for(integer k=0;k<FIFO_DEPTH;k=k+1) fifo[k]<=reset_record[k];
`endif
        input_overflow<=next_overflow;
        if(rst) begin
            count_storage<=0;keyboard_shift<=0;
            prev_rows<=0;prev_cols<=0;prev_controller<=0;prev_event_ack<=0;
        end else begin
            if(shift_edge) keyboard_shift<=!keyboard_shift;
            count_storage<={next_count[FIFO_DEPTH:1],!next_count[0]};
            prev_rows<=sampled_rows;prev_cols<=sampled_cols;prev_controller<=sampled_controller;
            prev_event_ack<=sampled_ack;
        end
    end
endmodule

// Native data reductions retain their measured two-tick, unpowered OR joins.
// Split only actual inputs; there are no padded constant-zero gate branches.
module shama_input_any #(parameter integer WIDTH=1)(input wire [WIDTH-1:0] bits,output wire value);
    if(WIDTH==1) assign value=bits[0];
    else begin : tree
        // Keep the early priority leaves on the shallow side when the width
        // is not a power of two. Both subtrees still fit the same maximum
        // depth, and every input appears exactly once.
        localparam integer RIGHT=1<<($clog2(WIDTH)-1);
        localparam integer LEFT=WIDTH-RIGHT;
        wire lower,upper;
        shama_input_any #(.WIDTH(LEFT)) low(.bits(bits[LEFT-1:0]),.value(lower));
        shama_input_any #(.WIDTH(WIDTH-LEFT)) high(.bits(bits[WIDTH-1:LEFT]),.value(upper));
        CLOCK_OR or_join(.A(lower),.B(upper),.Y(value));
    end
endmodule

module shama_input_masked_any #(parameter integer WIDTH=1,parameter [WIDTH-1:0] MASK=1)(
    input wire [WIDTH-1:0] bits,output wire value
);
    function automatic integer population(input [WIDTH-1:0] word);
        integer k;
        begin
            population=0;
            for(k=0;k<WIDTH;k=k+1) population=population+word[k];
        end
    endfunction
    localparam integer SELECTED=population(MASK);
    if(SELECTED==0) assign value=0;
    else begin : selected_bits
        wire [SELECTED-1:0] selected;
        for(genvar k=0;k<WIDTH;k=k+1) begin : input_bit
            if(MASK[k]) begin
                localparam integer INDEX=population(MASK & ((1<<k)-1));
                assign selected[INDEX]=bits[k];
            end
        end
        shama_input_any #(.WIDTH(SELECTED)) reduce_bits(.bits(selected),.value(value));
    end
endmodule

module shama_input_cardinality #(parameter integer WIDTH=1)(
    input wire [WIDTH-1:0] bits,output wire [WIDTH:0] counts
);
    if(WIDTH==1) assign counts={bits[0],!bits[0]};
    else begin : combine
        localparam integer LEFT=WIDTH/2,RIGHT=WIDTH-LEFT;
        wire [LEFT:0] lower;
        wire [RIGHT:0] upper;
        shama_input_cardinality #(.WIDTH(LEFT)) low(.bits(bits[LEFT-1:0]),.counts(lower));
        shama_input_cardinality #(.WIDTH(RIGHT)) high(.bits(bits[WIDTH-1:LEFT]),.counts(upper));
        for(genvar total=0;total<=WIDTH;total=total+1) begin : count_value
            localparam integer FIRST=total>RIGHT ? total-RIGHT : 0;
            localparam integer LAST=total>LEFT ? LEFT : total;
            wire [LAST-FIRST:0] terms;
            for(genvar a=FIRST;a<=LAST;a=a+1) begin : product_term
                WRITE_GUARD product(.A(lower[a]),.B(!upper[total-a]),.Y(terms[a-FIRST]));
            end
            shama_input_any #(.WIDTH(LAST-FIRST+1)) sum_terms(.bits(terms),.value(counts[total]));
        end
    end
endmodule

module shama_input_destination #(parameter integer DEPTH=16,ARRIVALS=1,POSITION=0)(
    input wire [DEPTH:0] occupancy,input wire [ARRIVALS:0] rank,output wire value
);
    localparam integer FIRST=POSITION>ARRIVALS ? POSITION-ARRIVALS : 0;
    localparam integer LAST=POSITION>DEPTH ? DEPTH : POSITION;
    if(FIRST>LAST) assign value=0;
    else if(ARRIVALS==0) assign value=occupancy[POSITION];
    else begin : candidates
        wire [LAST-FIRST:0] terms;
        for(genvar old_count=FIRST;old_count<=LAST;old_count=old_count+1) begin : count_case
            WRITE_GUARD product(.A(rank[POSITION-old_count]),.B(!occupancy[old_count]),.Y(terms[old_count-FIRST]));
        end
        shama_input_any #(.WIDTH(LAST-FIRST+1)) combine(.bits(terms),.value(value));
    end
endmodule

// Monotone controller thresholds avoid waiting for every exact cardinality
// bit to turn off when a capacity decision only needs "at least this many".
module shama_input_at_least #(parameter integer WIDTH=1,THRESHOLD=1)(
    input wire [WIDTH-1:0] bits,output wire value
);
    if(THRESHOLD<=0) assign value=1;
    else if(THRESHOLD>WIDTH) assign value=0;
    else if(THRESHOLD==1) begin
        shama_input_any #(.WIDTH(WIDTH)) any_input(.bits(bits),.value(value));
    end else begin : combine
        localparam integer LEFT=WIDTH/2,RIGHT=WIDTH-LEFT;
        localparam integer FIRST=THRESHOLD>RIGHT ? THRESHOLD-RIGHT : 0;
        localparam integer LAST=THRESHOLD>LEFT ? LEFT : THRESHOLD;
        wire [LAST-FIRST:0] terms;
        for(genvar a=FIRST;a<=LAST;a=a+1) begin : split_threshold
            wire lower,upper;
            shama_input_at_least #(.WIDTH(LEFT),.THRESHOLD(a)) low(.bits(bits[LEFT-1:0]),.value(lower));
            shama_input_at_least #(.WIDTH(RIGHT),.THRESHOLD(THRESHOLD-a)) high(.bits(bits[WIDTH-1:LEFT]),.value(upper));
            if(a==0) assign terms[a-FIRST]=upper;
            else if(a==THRESHOLD) assign terms[a-FIRST]=lower;
            else WRITE_GUARD product(.A(lower),.B(!upper),.Y(terms[a-FIRST]));
        end
        shama_input_any #(.WIDTH(LAST-FIRST+1)) any_split(.bits(terms),.value(value));
    end
endmodule

`include "shama_native_cells.svh"
`ifdef SHAMA_CORE_ACK
`include "shama_input_cells.svh"
`endif
