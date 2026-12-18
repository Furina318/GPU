`include "defines.vh"

// ============================================================================
//  gfx2d_regs —— 2D 引擎的只写寄存器组(GFX.md §3)
//
//  唯一写入路径是 2D_SET_REG(0x13), 不暴露 MMIO 读口。这里只做"值是否合法"
//  的寄存器级校验: 偏移/保留位/字段宽度/stride 对齐与最小行宽。命令级校验
//  (几何、帧缓冲格式、ROI 越界)在 gfx2d_cmd 里完成。
//
//  说明: v0 只实现 FILL 需要的 FB_WIDTH/HEIGHT/STRIDE/FORMAT/SCISSOR 和
//  BLEND_MODE; TEX_* 接受写入但引擎暂不使用(BLIT/DRAW 后续实现)。
// ============================================================================

module gfx2d_regs (
    input  wire        clk,
    input  wire        rst,

    input  wire        wr_en,
    input  wire [15:0] wr_off,
    input  wire [31:0] wr_val,
    output logic       wr_ok,
    output logic [3:0] wr_err,

    output logic [15:0] fb_width,
    output logic [15:0] fb_height,
    output logic [15:0] fb_stride,
    output logic [7:0]  fb_format,

    output logic [15:0] scissor_x,
    output logic [15:0] scissor_y,
    output logic [15:0] scissor_w,
    output logic [15:0] scissor_h,

    output logic [1:0]  blend_mode,
    output logic [31:0] colkey,
    output logic        colkey_en,

    output logic [31:0] tex_base,
    output logic [7:0]  tex_format,
    output logic        tex_filter
);

    localparam logic [3:0] ERR_BAD_FORMAT = `GFXERR_BAD_FORMAT;
    localparam logic [3:0] ERR_BAD_REG    = `GFXERR_BAD_REG;

    localparam logic [15:0] REG_FB_WIDTH   = `GFX_REG_FB_WIDTH;
    localparam logic [15:0] REG_FB_HEIGHT  = `GFX_REG_FB_HEIGHT;
    localparam logic [15:0] REG_FB_STRIDE  = `GFX_REG_FB_STRIDE;
    localparam logic [15:0] REG_FB_FORMAT  = `GFX_REG_FB_FORMAT;
    localparam logic [15:0] REG_SCISSOR_X  = `GFX_REG_SCISSOR_X;
    localparam logic [15:0] REG_SCISSOR_Y  = `GFX_REG_SCISSOR_Y;
    localparam logic [15:0] REG_SCISSOR_W  = `GFX_REG_SCISSOR_W;
    localparam logic [15:0] REG_SCISSOR_H  = `GFX_REG_SCISSOR_H;
    localparam logic [15:0] REG_BLEND_MODE = `GFX_REG_BLEND_MODE;
    localparam logic [15:0] REG_COLKEY     = `GFX_REG_COLKEY;
    localparam logic [15:0] REG_COLKEY_EN  = `GFX_REG_COLKEY_EN;
    localparam logic [15:0] REG_TEX_BASE   = `GFX_REG_TEX_BASE;
    localparam logic [15:0] REG_TEX_FORMAT = `GFX_REG_TEX_FORMAT;
    localparam logic [15:0] REG_TEX_FILTER = `GFX_REG_TEX_FILTER;

    // 目标格式的像素字节数; 只在 FILL 前要求 FORMAT 合法。
    function automatic logic [31:0] bpp_of(input logic [7:0] fmt);
        bpp_of = (fmt == 8'd1) ? 32'd2 : 32'd4;
    endfunction

    logic [31:0] row_bytes;

    always_comb begin
        row_bytes = {16'h0, fb_width} * bpp_of(fb_format);
    end

    // 寄存器级校验是组合的: gfx2d_cmd 在 SET_REG 状态只拉高一拍 wr_en,
    // 同拍用 wr_ok/wr_err 决定"完成"还是"报错"。
    always_comb begin
        wr_ok  = 1'b0;
        wr_err = 4'd0;

        if (wr_off[1:0] != 2'b00) begin
            wr_err = ERR_BAD_REG;
        end else begin
            unique case (wr_off)
                REG_FB_WIDTH: begin
                    if (wr_val[31:16] != 16'h0 || wr_val[15:0] == 16'h0 ||
                        wr_val[15:0] > 16'd4096) wr_err = ERR_BAD_REG;
                    else wr_ok = 1'b1;
                end
                REG_FB_HEIGHT: begin
                    if (wr_val[31:16] != 16'h0 || wr_val[15:0] == 16'h0 ||
                        wr_val[15:0] > 16'd4096) wr_err = ERR_BAD_REG;
                    else wr_ok = 1'b1;
                end
                REG_FB_STRIDE: begin
                    if (wr_val[31:16] != 16'h0 || wr_val[1:0] != 2'b00)
                        wr_err = ERR_BAD_REG;
                    else if (wr_val[15:0] != 16'h0 && fb_width != 16'h0 &&
                             {16'h0, wr_val[15:0]} < row_bytes)
                        wr_err = ERR_BAD_REG;
                    else wr_ok = 1'b1;
                end
                REG_FB_FORMAT: begin
                    if (wr_val[31:8] != 24'h0 || wr_val[7:0] > 8'd1)
                        wr_err = ERR_BAD_FORMAT;
                    else wr_ok = 1'b1;
                end
                REG_SCISSOR_X: begin
                    if (wr_val[31:16] != 16'h0) wr_err = ERR_BAD_REG;
                    else wr_ok = 1'b1;
                end
                REG_SCISSOR_Y: begin
                    if (wr_val[31:16] != 16'h0) wr_err = ERR_BAD_REG;
                    else wr_ok = 1'b1;
                end
                REG_SCISSOR_W: begin
                    if (wr_val[31:16] != 16'h0) wr_err = ERR_BAD_REG;
                    else wr_ok = 1'b1;
                end
                REG_SCISSOR_H: begin
                    if (wr_val[31:16] != 16'h0) wr_err = ERR_BAD_REG;
                    else wr_ok = 1'b1;
                end
                REG_BLEND_MODE: begin
                    // GFX §6.2: 0/1/2 合法, 3 保留。v0 只执行 0; 命令层对 1/2
                    // 报 BAD_REG, 避免"接受了却悄悄按 NONE 画"。
                    if (wr_val[31:2] != 30'h0 || wr_val[1:0] == 2'd3)
                        wr_err = ERR_BAD_REG;
                    else wr_ok = 1'b1;
                end
                REG_COLKEY: begin
                    wr_ok = 1'b1;
                end
                REG_COLKEY_EN: begin
                    if (wr_val[31:1] != 31'h0) wr_err = ERR_BAD_REG;
                    else wr_ok = 1'b1;
                end
                REG_TEX_BASE: begin
                    wr_ok = 1'b1;
                end
                REG_TEX_FORMAT: begin
                    if (wr_val[31:8] != 24'h0) wr_err = ERR_BAD_REG;
                    else wr_ok = 1'b1;
                end
                REG_TEX_FILTER: begin
                    if (wr_val[31:1] != 31'h0) wr_err = ERR_BAD_REG;
                    else wr_ok = 1'b1;
                end
                default: begin
                    // 0x38..0x3f 以及 0x35..0x37 都未定义
                    wr_err = ERR_BAD_REG;
                end
            endcase
        end
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            fb_width   <= 16'h0;
            fb_height  <= 16'h0;
            fb_stride  <= 16'h0;
            fb_format  <= 8'h0;
            scissor_x  <= 16'h0;
            scissor_y  <= 16'h0;
            scissor_w  <= 16'h0;
            scissor_h  <= 16'h0;
            blend_mode <= 2'h0;
            colkey     <= 32'h0;
            colkey_en  <= 1'b0;
            tex_base   <= 32'h0;
            tex_format <= 8'h0;
            tex_filter <= 1'b0;
        end else if (wr_en && wr_ok) begin
            unique case (wr_off)
                REG_FB_WIDTH:   fb_width   <= wr_val[15:0];
                REG_FB_HEIGHT:  fb_height  <= wr_val[15:0];
                REG_FB_STRIDE:  fb_stride  <= wr_val[15:0];
                REG_FB_FORMAT:  fb_format  <= wr_val[7:0];
                REG_SCISSOR_X:  scissor_x  <= wr_val[15:0];
                REG_SCISSOR_Y:  scissor_y  <= wr_val[15:0];
                REG_SCISSOR_W:  scissor_w  <= wr_val[15:0];
                REG_SCISSOR_H:  scissor_h  <= wr_val[15:0];
                REG_BLEND_MODE: blend_mode <= wr_val[1:0];
                REG_COLKEY:     colkey     <= wr_val;
                REG_COLKEY_EN:  colkey_en  <= wr_val[0];
                REG_TEX_BASE:   tex_base   <= wr_val;
                REG_TEX_FORMAT: tex_format <= wr_val[7:0];
                REG_TEX_FILTER: tex_filter <= wr_val[0];
                default: ;
            endcase
        end
    end

endmodule
