// ============================================================================
//  gfx2d_blend —— 2D 像素混合(组合)
//
//  参考模型按 FP32 计算, 但 8/5/6 位颜色在 [0,1] 上的线性混合可以化成
//  整数有理数, 且分母为 255/65025 时不存在精确的 .5 舍入点。这里用整数
//  公式得到与 gfx2d.cpp 的 round-half-up 完全一致的结果:
//    SRC_OVER: out = (src*a + dst*(255-a)) / 255
//    ADD:      out = min(src + dst, 255)
//  RGB565 目标的 5/6 位输出用 65025 分母, 避免先扩 8 位再量化带来的偏差。
// ============================================================================

module gfx2d_blend (
    input  wire [1:0]  mode,         // 0=NONE, 1=SRC_OVER, 2=ADD
    input  wire [7:0]  src_r,
    input  wire [7:0]  src_g,
    input  wire [7:0]  src_b,
    input  wire [7:0]  src_a,
    input  wire [31:0] dst_word,     // 目标 32b 字(已按行/字对齐)
    input  wire        dst_upper,    // RGB565: 1=取高半字
    output logic [31:0] pix_8888,
    output logic [15:0] pix_565
);

    function automatic logic [7:0] div255r(input logic [31:0] n);
        div255r = 8'((n + 32'd127) / 32'd255);
    endfunction

    function automatic logic [7:0] div65025r(input logic [31:0] n);
        div65025r = 8'((n + 32'd32512) / 32'd65025);
    endfunction

    logic [15:0] d16;
    logic [7:0]  dr8, dg8, db8, da8;
    logic [4:0]  dr5, db5;
    logic [5:0]  dg6;
    logic [7:0]  or8, og8, ob8, oa8;
    logic [4:0]  or5, ob5;
    logic [5:0]  og6;
    logic [31:0] nr, ng, nb, na;

    assign d16 = dst_upper ? dst_word[31:16] : dst_word[15:0];

    // 目标展开到 8 位(ARGB)或保留 5/6 位(RGB565)
    assign dr8 = dst_word[23:16];
    assign dg8 = dst_word[15:8];
    assign db8 = dst_word[7:0];
    assign da8 = dst_word[31:24];
    assign dr5 = d16[15:11];
    assign dg6 = d16[10:5];
    assign db5 = d16[4:0];

    always_comb begin
        nr = 32'h0;
        ng = 32'h0;
        nb = 32'h0;
        na = 32'h0;
        or8 = src_r;
        og8 = src_g;
        ob8 = src_b;
        oa8 = src_a;
        or5 = 5'((int'(src_r) * 31 + 127) / 255);
        og6 = 6'((int'(src_g) * 63 + 127) / 255);
        ob5 = 5'((int'(src_b) * 31 + 127) / 255);

        if (mode == 2'd1) begin
            // ARGB8888 目标: 8 位分量
            nr = {24'h0, src_r} * {24'h0, src_a} +
                 {24'h0, dr8} * {24'h0, (8'd255 - src_a)};
            ng = {24'h0, src_g} * {24'h0, src_a} +
                 {24'h0, dg8} * {24'h0, (8'd255 - src_a)};
            nb = {24'h0, src_b} * {24'h0, src_a} +
                 {24'h0, db8} * {24'h0, (8'd255 - src_a)};
            na = {24'h0, src_a} * {24'h0, src_a} +
                 {24'h0, da8} * {24'h0, (8'd255 - src_a)};
            or8 = div255r(nr);
            og8 = div255r(ng);
            ob8 = div255r(nb);
            oa8 = div255r(na);

            // RGB565 目标: 直接在 5/6 位域混合
            or5 = 5'(div65025r({24'h0, src_r} * {24'h0, src_a} * 32'd31 +
                               {24'h0, dr5} * {24'h0, (8'd255 - src_a)} * 32'd255));
            og6 = 6'(div65025r({24'h0, src_g} * {24'h0, src_a} * 32'd63 +
                               {24'h0, dg6} * {24'h0, (8'd255 - src_a)} * 32'd255));
            ob5 = 5'(div65025r({24'h0, src_b} * {24'h0, src_a} * 32'd31 +
                               {24'h0, db5} * {24'h0, (8'd255 - src_a)} * 32'd255));
        end else if (mode == 2'd2) begin
            or8 = (int'(src_r) + int'(dr8) > 255) ? 8'd255 : 8'(int'(src_r) + int'(dr8));
            og8 = (int'(src_g) + int'(dg8) > 255) ? 8'd255 : 8'(int'(src_g) + int'(dg8));
            ob8 = (int'(src_b) + int'(db8) > 255) ? 8'd255 : 8'(int'(src_b) + int'(db8));
            oa8 = (int'(src_a) + int'(da8) > 255) ? 8'd255 : 8'(int'(src_a) + int'(da8));
            or5 = (div255r({24'h0, src_r} * 32'd31 + {24'h0, dr5} * 32'd255) > 8'd31)
                ? 5'd31 : 5'(div255r({24'h0, src_r} * 32'd31 + {24'h0, dr5} * 32'd255));
            og6 = (div255r({24'h0, src_g} * 32'd63 + {24'h0, dg6} * 32'd255) > 8'd63)
                ? 6'd63 : 6'(div255r({24'h0, src_g} * 32'd63 + {24'h0, dg6} * 32'd255));
            ob5 = (div255r({24'h0, src_b} * 32'd31 + {24'h0, db5} * 32'd255) > 8'd31)
                ? 5'd31 : 5'(div255r({24'h0, src_b} * 32'd31 + {24'h0, db5} * 32'd255));
        end
    end

    assign pix_8888 = {oa8, or8, og8, ob8};
    assign pix_565  = {or5, og6, ob5};

endmodule
