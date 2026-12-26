// Exercise every row/owner pair without walking the flash namespace for
// each operation. The reference uses the original indexed ownership writes.
module tb_compact_fs_handles;
    logic clk=0,rst=1,mount=0,cleanup=0;
    logic [3:0] cleanup_owner=0,req_owner=0,owner=0;
    logic [31:0] handle=0,recipient=0;
    logic release_request=0,transfer=0,grant=0,remove_file=0;
    logic [5:0] entry_index=0;
    wire allowed;
    logic [15:0] expected [0:63];
    integer file_no,app,edges=0;
    always #5 clk=~clk;
    shama_fs_handles dut(.*);

    task automatic check_edge;
        logic ok;
        begin
            #1;
            ok=handle>0 && handle<=64 && expected[handle-1][req_owner] &&
               (!transfer || recipient<=15);
            if(!rst && allowed!==ok)
                $fatal(1,"ownership mismatch handle=%h owner=%d recipient=%h",handle,req_owner,recipient);
            @(posedge clk);
            if(rst) begin
                for(integer i=0;i<64;i=i+1) expected[i]=0;
            end else if(cleanup) begin
                for(integer i=0;i<64;i=i+1) expected[i][cleanup_owner]=0;
            end else if(mount) begin
                for(integer i=0;i<64;i=i+1) expected[i]=0;
            end else if(release_request && ok) begin
                expected[handle-1][req_owner]=0;
                if(transfer) expected[handle-1][recipient]=1;
            end else if(grant) expected[entry_index][owner]=1;
            else if(remove_file) expected[entry_index]=0;
            #1;
            for(integer i=0;i<64;i=i+1)
                if(dut.owners[i]!==expected[i])
                    $fatal(1,"edge %0d row %0d expected %h got %h",edges,i,expected[i],dut.owners[i]);
            edges=edges+1;
        end
    endtask

    initial begin
        check_edge();rst=0;
        for(file_no=0;file_no<64;file_no=file_no+1) begin
            entry_index=file_no;
            for(app=0;app<16;app=app+1) begin
                handle=file_no+1;owner=app;req_owner=app;
                grant=1;check_edge();check_edge();grant=0;
                release_request=1;transfer=1;
                recipient=app;check_edge(); // Self-transfer retains ownership.
                recipient=16;check_edge();
                recipient=32'h80000000+app;check_edge();
                recipient=(app+1)%16;check_edge();
                transfer=0;check_edge(); // Former owner can no longer close.
                req_owner=(app+1)%16;check_edge();
                release_request=0;
            end
            // Populate every bit again to verify owner-wide cleanup and
            // transfer to an already active recipient.
            grant=1;
            for(app=0;app<16;app=app+1) begin owner=app;check_edge();end
            grant=0;release_request=1;transfer=1;
            handle=file_no+1;req_owner=15;recipient=0;check_edge();
            transfer=0;req_owner=0;
            handle=0;check_edge();handle=65;check_edge();
            handle=32'h80000001+file_no;check_edge();
            release_request=0;grant=1;owner=15;check_edge();grant=0;
        end
        for(app=0;app<16;app=app+1) begin
            // Cleanup wins over a pending request, including a new mount.
            cleanup=1;cleanup_owner=app;mount=1;check_edge();
            cleanup=0;mount=0;
            grant=1;owner=app;
            for(file_no=0;file_no<64;file_no=file_no+1) begin
                entry_index=file_no;check_edge();
            end
            grant=0;
        end
        remove_file=1;
        for(file_no=0;file_no<64;file_no=file_no+1) begin
            entry_index=file_no;check_edge();
        end
        remove_file=0;grant=1;check_edge();mount=1;check_edge();
        mount=0;check_edge();cleanup=1;rst=1;check_edge();
        $display("SHAMAFS 64 SLOTS 16 OWNERS PASS edges=%0d",edges);
        $finish;
    end
endmodule
