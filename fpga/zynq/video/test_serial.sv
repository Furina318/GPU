`timescale 1ps/1ps
// Sample the differential pins after each DDR transition. Use a full
// clock-lane symbol to find word boundaries, then decode a color-bar line.
module test_serial;
    bit clk, resetn;
    wire [3:0] p, n;
    always #16667 clk = !clk;
    tiny_hdmi dut(clk,resetn,1'b0,1'b0,1'b0,32'b0,32'b0,4'b0,p,n);

    function automatic [7:0] decode(input [9:0] d);
        logic [7:0] q;
        q = d[7:0] ^ {8{d[9]}};
        decode = {q[7:1] ^ q[6:0] ^ {7{!d[8]}},q[0]};
    endfunction
    reg [9:0] lane[0:3];
    integer x=-1, ticks=0;
    bit blanked;
    initial begin
        #500000 resetn = 1;
        #200000000 $fatal(1,"timeout waiting for HDMI");
    end
    initial begin
        wait (dut.locked === 1 && dut.reset === 0);
        repeat (20) @(posedge dut.pixel);
        forever begin
            @(dut.fast);
            #1800;
            if (n !== ~p || $isunknown(p)) $fatal(1,"invalid differential pair");
            for (int j=0;j<4;j++) lane[j]={p[j],lane[j][9:1]};
            ticks++;
            if (lane[3] === 10'b0000011111) begin
                if (x>=0 && ticks!=10) $fatal(1,"bad clock lane");
                ticks=0;
                if (x < 0) begin
                    if (lane[1]==10'b1101010100) blanked=1;
                    else if (blanked) x=0;
                end
                if (x >= 0) begin
                    if (x<640) begin
                        if ({decode(lane[2]),decode(lane[1]),decode(lane[0])} !==
                             {{8{x[8]}},{8{x[7]}},{8{x[6]}}})
                            $fatal(1,"bad pixel %d: %h %h %h",x,lane[2],lane[1],lane[0]);
                    end else begin
                        if (lane[1] !== 10'b1101010100 || lane[2] !== 10'b1101010100 ||
                            lane[0] !== ((x>=656 && x<752) ? 10'b0101010100 : 10'b1010101011))
                            $fatal(1,"bad blanking %d",x);
                    end
                    if (x==799) begin
                        $display("PASS TMDS pins 800 symbols per lane");
                        $finish;
                    end
                    x++;
                end
            end
        end
    end
endmodule
