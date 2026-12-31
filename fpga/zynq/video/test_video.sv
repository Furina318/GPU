// Full raster including blanking. Exercise burst stalls and both clock domains.
module test_video;
    bit clk, pixel, resetn, aw, beat, last;
    bit reset = 1;
    bit [31:0] addr, data;
    bit [3:0] strb = 15;
    wire [23:0] rgb;
    wire active, hs, vs;
    wire [9:0] symbol;
    always #5 clk = !clk;
    always #6 pixel = !pixel;
    video_frame frame(.*);
    video_tmds enc(pixel,reset,active,{vs,hs},rgb[7:0],symbol);

    function automatic [23:0] pattern(input integer n);
        pattern = 24'(n*107 + 13);
    endfunction
    task automatic start_burst(input integer n);
        @(negedge clk);
        addr = 32'h10000000 + 4*n;
        aw = 1;
        @(negedge clk);
        aw = 0;
    endtask
    task automatic put(input bit [23:0] color, input bit final_word);
        data = {8'hff,color};
        last = final_word;
        beat = 1;
        @(negedge clk);
        beat = 0;
        last = 0;
    endtask
    initial begin
        repeat (4) @(negedge clk);
        resetn = 1;
        start_burst(76800);
        put(24'hffffff,1);
        for (int i = 0; i < 76800; i+=8) begin
            start_burst(i);
            for (int k = 0; k < 8; k++) begin
                if (k == 3) @(negedge clk);
                put(pattern(i+k),k==7);
            end
        end
        start_burst(0);
        strb = 0;
        put(0,1);
    end

    function automatic [7:0] decode(input [9:0] code);
        logic [7:0] q;
        q = code[7:0] ^ {8{code[9]}};
        decode = {q[7:1] ^ q[6:0] ^ {7{!code[8]}},q[0]};
    endfunction
    function automatic [9:0] control(input [1:0] sync);
        case (sync)
            0: control=10'b1101010100;
            1: control=10'b0010101011;
            2: control=10'b0101010100;
            3: control=10'b1010101011;
        endcase
    endfunction
    integer balance;
    initial begin
        repeat (10) @(negedge pixel);
        reset = 0;
        repeat (2) @(negedge pixel);
        for (int f=0;f<2;f++)
            for (int y=0;y<525;y++)
                for (int x=0;x<800;x++) begin
                    if (active != (x<640 && y<480) ||
                        hs != !(x>=656 && x<752) || vs != !(y>=490 && y<492))
                        $fatal(1,"sync %d %d",x,y);
                    if (active && rgb != (f==0 ? {{8{x[8]}},{8{x[7]}},{8{x[6]}}} :
                                          pattern((y/2)*320+x/2)))
                        $fatal(1,"RGB %d %d %d %h",f,x,y,rgb);
                    @(posedge pixel);
                    begin
                        automatic logic [7:0] blue = rgb[7:0];
                        automatic bit de = active;
                        automatic bit [1:0] sync = {vs,hs};
                        @(negedge pixel);
                        if (de) begin
                            if (decode(symbol) != blue) $fatal(1,"TMDS");
                            balance = balance + 2*$countones(symbol) - 10;
                            if (balance < -8 || balance > 8) $fatal(1,"disparity %d",balance);
                        end else begin
                            balance = 0;
                            if (symbol != control(sync)) $fatal(1,"control symbol");
                        end
                    end
                end
        $display("PASS bars + framebuffer, 2 x 800 x 525, TMDS data/control/disparity");
        $finish;
    end
endmodule
