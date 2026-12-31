// 7-series 10:1 DDR serializer. D1 is sent first.
module video_lane(input wire pixel, fast, reset, input wire [9:0] word,
                  output wire p, n);
    wire s1, s2, serial;
    OSERDESE2 #(.DATA_WIDTH(10), .DATA_RATE_OQ("DDR"), .DATA_RATE_TQ("BUF"), .TRISTATE_WIDTH(1), .SERDES_MODE("SLAVE")) upper (
        .CLK(fast),.CLKDIV(pixel),.RST(reset),.OCE(1'b1),
        .D1(1'b0),.D2(1'b0),.D3(word[8]),.D4(word[9]),
        .D5(1'b0),.D6(1'b0),.D7(1'b0),.D8(1'b0),
        .SHIFTIN1(1'b0),.SHIFTIN2(1'b0),.SHIFTOUT1(s1),.SHIFTOUT2(s2),
        .T1(1'b0),.T2(1'b0),.T3(1'b0),.T4(1'b0),.TCE(1'b0),.TBYTEIN(1'b0));
    OSERDESE2 #(.DATA_WIDTH(10), .DATA_RATE_OQ("DDR"), .DATA_RATE_TQ("BUF"), .TRISTATE_WIDTH(1), .SERDES_MODE("MASTER")) lower (
        .CLK(fast),.CLKDIV(pixel),.RST(reset),.OCE(1'b1),
        .D1(word[0]),.D2(word[1]),.D3(word[2]),.D4(word[3]),
        .D5(word[4]),.D6(word[5]),.D7(word[6]),.D8(word[7]),
        .SHIFTIN1(s1),.SHIFTIN2(s2),.OQ(serial),
        .T1(1'b0),.T2(1'b0),.T3(1'b0),.T4(1'b0),.TCE(1'b0),.TBYTEIN(1'b0));
    OBUFDS #(.IOSTANDARD("TMDS_33")) pad(.I(serial),.O(p),.OB(n));
endmodule

module tiny_hdmi(
    input wire clk, resetn, aw, beat, last,
    input wire [31:0] addr, data,
    input wire [3:0] strb,
    output wire [3:0] video_p, video_n
);
    wire fb, fb_buf, raw_fast, raw_pixel, pixel, fast, locked;
    PLLE2_BASE #(.CLKIN1_PERIOD(33.333),.CLKFBOUT_MULT(42),.DIVCLK_DIVIDE(1),
                 .CLKOUT0_DIVIDE(10),.CLKOUT1_DIVIDE(50)) pll (
        .CLKIN1(clk),.CLKFBIN(fb_buf),.CLKFBOUT(fb),.RST(!resetn),.PWRDWN(1'b0),
        .CLKOUT0(raw_fast),.CLKOUT1(raw_pixel),.LOCKED(locked));
    BUFG b0(.I(fb),.O(fb_buf));
    BUFG b1(.I(raw_fast),.O(fast));
    BUFG b2(.I(raw_pixel),.O(pixel));
    (* ASYNC_REG = "TRUE" *) reg [3:0] syncing = 4'hf;
    always @(posedge pixel or negedge locked)
        if (!locked) syncing <= 4'hf;
        else syncing <= {syncing[2:0],1'b0};
    wire reset = syncing[3];
    wire [23:0] rgb;
    wire active, hs, vs;
    video_frame frame(clk,resetn,aw,beat,last,addr,data,strb,pixel,reset,rgb,active,hs,vs);
    genvar i;
    generate for (i=0;i<3;i=i+1) begin: channels
        wire [9:0] symbol;
        video_tmds encoder(pixel,reset,active,i==0 ? {vs,hs} : 2'b0,rgb[i*8+:8],symbol);
        video_lane lane(pixel,fast,reset,symbol,video_p[i],video_n[i]);
    end endgenerate
    video_lane clock_lane(pixel,fast,reset,10'b0000011111,video_p[3],video_n[3]);
endmodule
