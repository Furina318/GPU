// Mirror accepted, aligned GPU port-A framebuffer writes into a dual-clock
// RGB888 scanout RAM. tiny_window accepts one AW before its first W beat.
module video_frame (
    input wire clk, resetn, aw, beat, last,
    input wire [31:0] addr, data,
    input wire [3:0] strb,
    input wire pixel, reset,
    output reg [23:0] rgb,
    output reg active, hs, vs
);
    localparam [31:0] BASE = 32'h10000000;
    reg [31:0] ptr;
    reg burst, seen;
    wire write = resetn && burst && beat && (&strb) &&
                 ptr >= BASE && ptr < BASE + 320*240*4;
    always @(posedge clk) begin
        if (!resetn) begin
            burst <= 0;
            seen <= 0;
            ptr <= 0;
        end else if (aw) begin
            burst <= 1;
            ptr <= addr;
        end else if (burst && beat) begin
            if (write) seen <= 1;
            ptr <= ptr + 4;
            burst <= !last;
        end
    end

    // 640x480p60, negative sync. Each 320x240 pixel covers a 2x2 square.
    reg [9:0] x, y;
    reg [16:0] row;
    wire [16:0] index = row + {8'b0,x[9:1]};
    (* ram_style = "block" *) reg [23:0] fb [0:76799];
    always @(posedge clk)
        if (write) fb[ptr[18:2]] <= data[23:0];
    reg [23:0] read_pixel;
    wire visible = x < 640 && y < 480;
    always @(posedge pixel)
        if (visible) read_pixel <= fb[index];

    (* ASYNC_REG = "TRUE" *) reg [1:0] ready;
    reg use_fb, show, h, v;
    reg [23:0] bars;
    always @(posedge pixel) begin
        if (reset) begin
            x <= 0; y <= 0; row <= 0;
            ready <= 0; use_fb <= 0;
            active <= 0; show <= 0;
            h <= 1; v <= 1; hs <= 1; vs <= 1;
        end else begin
            ready <= {ready[0], seen};
            if (x == 799) begin
                x <= 0;
                if (y == 524) begin
                    y <= 0;
                    row <= 0;
                    use_fb <= ready[1];
                end else begin
                    y <= y+1'b1;
                    if (y[0] && y < 479) row <= row + 320;
                end
            end else x <= x+1'b1;
            h <= !(x >= 656 && x < 752);
            v <= !(y >= 490 && y < 492);
            show <= visible;
            hs <= h; vs <= v; active <= show;
            bars <= {{8{x[8]}},{8{x[7]}},{8{x[6]}}};
            rgb <= use_fb ? read_pixel : bars;
        end
    end
endmodule

// DVI video symbols. Signed disparity counts transmitted ones minus zeros.
module video_tmds(
    input wire pixel, reset, active,
    input wire [1:0] ctl,
    input wire [7:0] data,
    output reg [9:0] symbol
);
    function [3:0] ones;
        input [7:0] bits;
        integer k;
        begin
            ones = 0;
            for (k=0;k<8;k=k+1) ones = ones + {3'b0,bits[k]};
        end
    endfunction
    wire [3:0] count = ones(data);
    wire xnor_mode = count > 4 || (count == 4 && !data[0]);
    reg [7:0] q;
    integer i;
    always @* begin
        q[0] = data[0];
        for (i=1;i<8;i=i+1) q[i] = q[i-1] ^ data[i] ^ xnor_mode;
    end
    reg signed [5:0] disparity;
    wire signed [5:0] balance = $signed({1'b0,ones(q),1'b0}) - 6'sd8;
    wire flip = (disparity == 0 || balance == 0) ? xnor_mode :
                (disparity[5] == balance[5]);
    always @(posedge pixel) begin
        if (reset || !active) begin
            disparity <= 0;
            case (ctl)
                2'd0: symbol <= 10'b1101010100;
                2'd1: symbol <= 10'b0010101011;
                2'd2: symbol <= 10'b0101010100;
                2'd3: symbol <= 10'b1010101011;
            endcase
        end else begin
            symbol <= {flip,!xnor_mode,q ^ {8{flip}}};
            disparity <= disparity + (flip ? -balance : balance)
                       + (flip ? 6'sd2 : 6'sd0) - (xnor_mode ? 6'sd2 : 6'sd0);
        end
    end
endmodule
